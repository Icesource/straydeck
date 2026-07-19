"""Non-blocking, disposable AI presentation for card-scoped resources.

The reader registry remains authoritative for identity, access and status.  This
module may only overlay human-friendly copy and can be deleted without losing a
single resource (DD-049).
"""
from __future__ import annotations

import html
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

PROMPT_VERSION = 1
MAX_BATCH = 12
MAX_ITEM_CHARS = 12 * 1024
MAX_PROMPT_CHARS = 96 * 1024
CATEGORIES = frozenset({
    "design", "guide", "research", "prototype", "result", "review",
    "delivery", "change", "reference",
})
IMPORTANCE = frozenset({"primary", "supporting", "reference"})
_SENSITIVE_NAMES = frozenset({
    ".env", ".env.local", ".env.production", "id_rsa", "id_ed25519",
    "credentials", "credentials.json", "cookies", "cookies.json",
})
_SENSITIVE_SUFFIXES = frozenset({".pem", ".key", ".p12", ".pfx", ".keystore"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cache_key(identity: str) -> str:
    import hashlib
    return hashlib.sha256(identity.encode()).hexdigest()[:32]


def _strip_html(text: str) -> str:
    text = re.sub(r"<(script|style)\b[^>]*>[\s\S]*?</\1\s*>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _json_object(raw: str) -> dict:
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I)
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", raw)
        if not match:
            raise ValueError("worker returned no JSON object")
        value = json.loads(match.group(0))
    if not isinstance(value, dict):
        raise ValueError("worker result must be a JSON object")
    return value


def validate_presentations(raw: str, identities: set[str]) -> dict[str, dict]:
    """Validate the AI envelope; facts and unknown identities are discarded."""
    value = _json_object(raw)
    rows = value.get("resources")
    if not isinstance(rows, list):
        raise ValueError("worker result.resources must be an array")
    out: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        identity = str(row.get("identity") or "")
        title = re.sub(r"\s+", " ", str(row.get("display_title") or "")).strip()
        summary = re.sub(r"\s+", " ", str(row.get("summary") or "")).strip()
        category = str(row.get("category") or "")
        importance = str(row.get("importance") or "")
        try:
            confidence = float(row.get("confidence"))
        except (TypeError, ValueError):
            continue
        if (identity not in identities or not title or len(title) > 36 or
                not summary or len(summary) > 90 or category not in CATEGORIES or
                importance not in IMPORTANCE or not 0 <= confidence <= 1):
            continue
        out[identity] = {
            "display_title": title, "summary": summary, "category": category,
            "importance": importance, "confidence": confidence,
        }
    return out


class ResourceEnricher:
    def __init__(self, cache_dir: str | Path, *, enabled: bool = True,
                 runner: Callable | None = None, worker_factory: Callable | None = None):
        self.cache_dir = Path(cache_dir)
        self.cache_file = self.cache_dir / "resource-enrichment.json"
        self.enabled = enabled
        self._runner = runner
        self._worker_factory = worker_factory
        self._lock = threading.Lock()
        self._pending_batches: set[str] = set()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="resource-ai")
        self._doc = self._load()

    def _load(self) -> dict:
        try:
            value = json.loads(self.cache_file.read_text())
            if isinstance(value, dict) and isinstance(value.get("items"), dict):
                return value
        except Exception:
            pass
        return {"version": 1, "items": {}}

    def _save_locked(self) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._doc, ensure_ascii=False, indent=2))
        os.replace(tmp, self.cache_file)

    @staticmethod
    def _overlay(resource: dict, record: dict | None, current_fingerprint: str) -> None:
        if not record:
            return
        for src, dest in (("display_title", "title"), ("summary", "summary"),
                          ("category", "category"), ("importance", "importance"),
                          ("confidence", "confidence")):
            if record.get(src) not in (None, ""):
                resource[dest] = record[src]
        same = record.get("fingerprint") == current_fingerprint
        state = record.get("state") or ""
        if same:
            resource["enrichment_state"] = state
        elif any(record.get(k) for k in ("display_title", "summary")):
            resource["enrichment_state"] = "updating"

    def overlay_and_schedule(self, card: dict, resources: list[dict], registry) -> list[dict]:
        """Return immediately with cached copy, then schedule one deduplicated batch."""
        if not resources:
            return resources
        # The Registry caches mechanical snapshots for frequent polling. Never
        # mutate that authoritative object with disposable presentation fields.
        resources = [dict(resource) for resource in resources]
        candidates: list[tuple[dict, dict, str, str]] = []
        now = time.time()
        with self._lock:
            for resource in resources:
                internal = registry.get(str(resource.get("id") or ""), str(card.get("id") or ""))
                if not internal:
                    continue
                identity = str(internal.get("identity") or "")
                fingerprint = str(resource.get("fingerprint") or internal.get("fingerprint") or
                                  resource.get("mtime") or "")
                record = self._doc["items"].get(_cache_key(identity))
                self._overlay(resource, record, fingerprint)
                if not self.enabled or not identity or not fingerprint:
                    continue
                retry_after = float((record or {}).get("retry_after") or 0)
                fresh = (record and record.get("fingerprint") == fingerprint and
                         record.get("prompt_version") == PROMPT_VERSION and
                         record.get("state") == "ready")
                if not fresh and retry_after <= now:
                    candidates.append((resource, internal, identity, fingerprint))

        if candidates:
            selected = candidates[:MAX_BATCH]
            batch_key = self._batch_key(card, selected)
            with self._lock:
                if batch_key not in self._pending_batches:
                    self._pending_batches.add(batch_key)
                    for resource, _internal, identity, fingerprint in selected:
                        key = _cache_key(identity)
                        previous = self._doc["items"].get(key) or {}
                        self._doc["items"][key] = {
                            **previous, "identity": identity, "fingerprint": fingerprint,
                            "prompt_version": PROMPT_VERSION, "state": "pending",
                            "updated_at": _utc_now(),
                        }
                        resource["enrichment_state"] = (
                            "updating" if previous.get("display_title") else "pending")
                    self._save_locked()
                    self._executor.submit(self._run_batch, batch_key, dict(card), selected, registry)
        return resources

    @staticmethod
    def _batch_key(card: dict, selected: list[tuple[dict, dict, str, str]]) -> str:
        import hashlib
        raw = json.dumps([card.get("id"), [(x[2], x[3]) for x in selected]],
                         ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()

    @staticmethod
    def _safe_file(path: Path) -> bool:
        name = path.name.lower()
        return name not in _SENSITIVE_NAMES and path.suffix.lower() not in _SENSITIVE_SUFFIXES

    def _candidate_payload(self, resource: dict, internal: dict, registry) -> dict:
        payload = {
            "identity": internal["identity"], "type": resource.get("type"),
            "kind": resource.get("kind"), "raw_title": resource.get("raw_title") or resource.get("title"),
            "deterministic_title": resource.get("title"), "locator": resource.get("locator") or resource.get("subtitle"),
            "status": resource.get("status") or "", "resource_type": resource.get("resource_type") or "",
        }
        excerpt = ""
        if internal.get("type") == "file":
            path = Path(internal.get("path") or "")
            if self._safe_file(path) and internal.get("kind") in {"markdown", "text", "html"}:
                try:
                    excerpt = path.read_bytes()[:MAX_ITEM_CHARS].decode("utf-8", errors="replace")
                    if internal.get("kind") == "html":
                        excerpt = _strip_html(excerpt)
                except OSError:
                    pass
        elif internal.get("type") == "diff":
            content = registry.content(resource["id"], str(resource.get("card_id") or "")) or {}
            excerpt = str(content.get("text") or "")[:MAX_ITEM_CHARS]
        if excerpt:
            payload["excerpt"] = excerpt
        return payload

    def _prompt(self, card: dict, selected: list[tuple[dict, dict, str, str]], registry) -> str:
        prompt_file = Path(__file__).resolve().parent.parent / "prompts" / "enrich-card-resources.md"
        instructions = prompt_file.read_text(encoding="utf-8")
        payloads = []
        size = len(instructions)
        per_item_budget = max(1024, (MAX_PROMPT_CHARS - size - 2048) // max(1, len(selected)))
        for resource, internal, _identity, _fingerprint in selected:
            payload = self._candidate_payload(resource, internal, registry)
            encoded = json.dumps(payload, ensure_ascii=False)
            if len(encoded) > per_item_budget and payload.get("excerpt"):
                payload["excerpt"] = payload["excerpt"][:max(0, per_item_budget - 768)]
                encoded = json.dumps(payload, ensure_ascii=False)
            payloads.append(payload)
            size += len(encoded)
        context = {"card": {"id": card.get("id"), "name": card.get("name"),
                            "progress": card.get("progress") or ""},
                   "resources": payloads}
        return instructions + "\n\n<card-resources>\n" + json.dumps(context, ensure_ascii=False) + "\n</card-resources>\n"

    def _call_worker(self, card: dict, prompt: str):
        if self._runner is not None:
            return self._runner(card, prompt)
        import _agent
        agent = (self._worker_factory(card) if self._worker_factory
                 else _agent.agent_for(card.get("agent")))
        envelope, text, rc, duration = _agent.run_worker(
            agent, prompt, timeout=120, budget="0.20")
        try:
            from _cost_log import log_cost
            log_cost(layer="resource-enrichment", envelope=envelope, duration_s=duration,
                     session_id=(card.get("sessions") or [None])[-1],
                     model=agent.worker_model(), ok=rc == 0)
        except Exception:
            pass
        return text, rc

    def _run_batch(self, batch_key: str, card: dict,
                   selected: list[tuple[dict, dict, str, str]], registry) -> None:
        identities = {item[2] for item in selected}
        parsed: dict[str, dict] = {}
        error = ""
        try:
            prompt = self._prompt(card, selected, registry)
            result = self._call_worker(card, prompt)
            if isinstance(result, tuple) and len(result) == 2:
                raw, rc = result
            else:
                raw, rc = str(result or ""), 0
            if rc != 0:
                raise RuntimeError(str(raw or f"worker exited {rc}")[:300])
            parsed = validate_presentations(str(raw or ""), identities)
            if not parsed:
                raise ValueError("worker returned no valid resource presentation")
        except Exception as exc:
            error = str(exc)[:300]

        with self._lock:
            now = time.time()
            for _resource, _internal, identity, fingerprint in selected:
                key = _cache_key(identity)
                previous = self._doc["items"].get(key) or {}
                if identity in parsed:
                    self._doc["items"][key] = {
                        "identity": identity, "fingerprint": fingerprint,
                        "prompt_version": PROMPT_VERSION, **parsed[identity],
                        "state": "ready", "generated_at": _utc_now(),
                    }
                else:
                    attempts = int(previous.get("attempts") or 0) + 1
                    self._doc["items"][key] = {
                        **previous, "identity": identity, "fingerprint": fingerprint,
                        "prompt_version": PROMPT_VERSION, "state": "error",
                        "error": error or "resource missing from worker output",
                        "attempts": attempts,
                        "retry_after": now + min(86400, 300 * (2 ** min(attempts - 1, 8))),
                        "updated_at": _utc_now(),
                    }
            self._save_locked()
            self._pending_batches.discard(batch_key)

    def wait_for_idle(self, timeout: float = 5) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                if not self._pending_batches:
                    return True
            time.sleep(0.01)
        return False

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

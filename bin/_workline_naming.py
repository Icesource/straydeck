"""Small asynchronous AI task for naming one user-created work line.

This is deliberately separate from DD-060's global Work Map.  A drag command
must commit immediately; one cheap, bounded worker then names only the newly
created group from the two (or few) Card-family facts supplied to it.
"""
from __future__ import annotations

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable


MAX_FACT_CHARS = 8 * 1024


def _clean(value, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def collect_family_facts(mindmap: dict | None, project_key: str,
                         family_ids: list[str]) -> list[dict]:
    """Collect a tiny stable fact packet in requested family order."""
    wanted = [str(value) for value in family_ids if value]
    workspace = next((item for item in (mindmap or {}).get("workspaces") or []
                      if str(item.get("name") or "") == project_key), {})
    cards = [item for item in workspace.get("initiatives") or []
             if isinstance(item, dict) and item.get("id")]
    by_parent: dict[str, list[dict]] = {}
    for card in cards:
        by_parent.setdefault(str(card.get("parent_id") or ""), []).append(card)
    by_id = {str(card["id"]): card for card in cards}
    result = []
    for family_id in wanted:
        root = by_id.get(family_id) or {"id": family_id, "name": family_id}
        queue = [root]
        seen: set[str] = set()
        family_cards = []
        while queue:
            card = queue.pop(0)
            card_id = str(card.get("id") or "")
            if not card_id or card_id in seen:
                continue
            seen.add(card_id)
            resources = []
            for artifact in (card.get("artifacts") or [])[:4]:
                if isinstance(artifact, dict):
                    text = _clean(artifact.get("title") or artifact.get("name"), 100)
                    if text:
                        resources.append(text)
            family_cards.append({
                "name": _clean(card.get("name"), 100) or card_id,
                "intent": _clean(card.get("summary") or card.get("subtitle"), 240),
                "progress": _clean(card.get("progress"), 240),
                "resources": resources,
            })
            queue.extend(by_parent.get(card_id, []))
        result.append({"family_id": family_id, "cards": family_cards})
    return result


def build_prompt(project_key: str, families: list[dict]) -> str:
    instructions = (Path(__file__).resolve().parent.parent / "prompts"
                    / "name-workline.md").read_text(encoding="utf-8")
    facts = json.dumps({
        "project_key": _clean(project_key, 160),
        "families": families,
    }, ensure_ascii=False, separators=(",", ":"))
    if len(facts) > MAX_FACT_CHARS:
        facts = facts[:MAX_FACT_CHARS]
    return instructions + "\n\n<workline-input>\n" + facts + "\n</workline-input>\n"


def parse_title(raw: str) -> str:
    value = str(raw or "").strip()
    if value.startswith("```"):
        value = re.sub(r"^```(?:json)?\s*|\s*```$", "", value, flags=re.I)
    try:
        parsed = json.loads(value)
        title = parsed.get("title") if isinstance(parsed, dict) else ""
    except json.JSONDecodeError:
        match = re.search(r'"title"\s*:\s*"([^"]+)"', value)
        title = match.group(1) if match else value.splitlines()[0]
    title = re.sub(r"\s+", " ", str(title or "")).strip(" \t\r\n。；;，,")
    if not 2 <= len(title) <= 32 or title == "新工作线":
        raise ValueError("worker returned an invalid work-line title")
    return title


class WorklineNamingService:
    """One-worker queue; scheduling never blocks the drag response."""

    def __init__(self, *, enabled: bool = True, runner: Callable | None = None,
                 worker_factory: Callable | None = None):
        self.enabled = bool(enabled)
        self._runner = runner
        self._worker_factory = worker_factory
        self._executor = ThreadPoolExecutor(max_workers=1,
                                            thread_name_prefix="workline-name")
        self._lock = threading.Lock()
        self._pending: set[str] = set()

    def schedule(self, *, token: str, project_key: str, group_id: str,
                 families: list[dict], callback: Callable) -> bool:
        if not self.enabled or not token or not group_id:
            return False
        with self._lock:
            if token in self._pending:
                return False
            self._pending.add(token)
        task = {"token": token, "project_key": project_key,
                "group_id": group_id, "families": families}
        self._executor.submit(self._run, task, callback)
        return True

    def _call_worker(self, prompt: str) -> tuple[str, int]:
        if self._runner is not None:
            return self._runner(prompt)
        import _agent
        agent = (self._worker_factory() if self._worker_factory
                 else _agent.default_worker())
        envelope, text, rc, duration = _agent.run_worker(
            agent, prompt, timeout=60, budget="0.08")
        try:
            from _cost_log import log_cost
            log_cost(layer="workline-name", envelope=envelope,
                     duration_s=duration, model=agent.worker_model(), ok=rc == 0)
        except Exception:
            pass
        return text, rc

    def _run(self, task: dict, callback: Callable) -> None:
        title = None
        error = None
        try:
            raw, rc = self._call_worker(build_prompt(
                task["project_key"], task["families"]))
            if rc != 0:
                raise RuntimeError(str(raw or f"worker exited {rc}")[:240])
            title = parse_title(raw)
        except Exception as exc:
            error = str(exc)[:240]
        finally:
            with self._lock:
                self._pending.discard(task["token"])
        callback(task, title, error)

    def close(self, *, wait: bool = True) -> None:
        self._executor.shutdown(wait=wait, cancel_futures=not wait)

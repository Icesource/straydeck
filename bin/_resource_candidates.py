"""Mechanical ResourceFact candidates shared by delivery presentation.

This module knows nothing about deliveries, phases, dependencies or UI layout.
It only deduplicates already-existing facts, preserves their Card evidence and
computes a structural revision that deliberately excludes live Provider state.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path


MAX_SOFT_CANDIDATES = 80
_STRENGTH = {"weak": 0, "medium": 1, "hard": 2}
_DELIVERY_SIGNAL_WINDOW_SECONDS = 10 * 60


def clean(value, limit: int = 120) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def resource_kind(resource: dict) -> str:
    if resource.get("type") == "url":
        kind = str(resource.get("resource_type") or "link").lower()
    elif resource.get("type") in {"diff", "commits"}:
        kind = "change"
    elif resource.get("type") == "file":
        label = " ".join(str(resource.get(key) or "") for key in (
            "title", "raw_title", "locator", "subtitle",
        )).lower()
        kind = (
            "report"
            if resource.get("category") == "result"
            or re.search(
                r"(?:report|test[-_ ]?result|validation[-_ ]?matrix|"
                r"报告|验证矩阵|测试结果)", label)
            else "doc"
        )
    else:
        kind = str(resource.get("type") or "link").lower()
    return {"deployment": "deploy", "file": "doc", "url": "link"}.get(
        kind, kind)


def repo_coordinate(resource: dict) -> str:
    direct = str(
        resource.get("repo_name")
        or resource.get("repo")
        or (resource.get("res_ctx") or {}).get("repo")
        or ""
    ).strip()
    if direct:
        return direct.rstrip("/")
    locator = str(resource.get("locator") or resource.get("subtitle") or "")
    if " · " not in locator:
        return ""
    first = locator.split(" · ", 1)[0].strip()
    if not first or first.startswith(("http://", "https://")):
        return ""
    return first.rstrip("/")


def repo_name(resource: dict) -> str:
    coordinate = repo_coordinate(resource)
    return coordinate.rsplit("/", 1)[-1] if coordinate else ""


def _canonical_key(resource: dict) -> str:
    kind = resource_kind(resource)
    if kind in {"doc", "report"}:
        repository_id = str(resource.get("repository_id") or "")
        logical_path = str(resource.get("logical_path") or "")
        if repository_id and logical_path:
            return f"material:{kind}:{repository_id}:{logical_path}"
        title = clean(resource.get("title") or resource.get("raw_title"), 120).lower()
        title = re.sub(r"[\s·:：/_-]+", "", title)
        if title and title not in {"readme", "说明", "文档", "报告"}:
            return f"material:{resource.get('card_id')}:{kind}:{title}"
    url = str(resource.get("url") or "").strip().rstrip("/")
    if url:
        return "url:" + url.lower()
    ref = str(resource.get("ref_id") or "").strip()
    repo = repo_name(resource).lower()
    if ref:
        return f"{kind}:{repo}:{ref}"
    return f"rid:{resource.get('card_id')}:{resource.get('id')}"


def _repo_matches_card(resource: dict, card: dict) -> bool:
    repo = repo_name(resource).lower()
    if not repo:
        return False
    paths = [card.get("worktree"), card.get("cwd")]
    paths.extend(card.get("linked_cwds") or [])
    names = {
        Path(str(path)).name.lower()
        for path in paths if str(path or "").strip()
    }
    return repo in names


def _near_delivery_signal(resource: dict, card: dict) -> bool:
    """Backfill evidence for projections written before provenance existed.

    Layer-1 emits ``resource_map_signal=refresh`` together with the summary
    which declares a new/changed delivery resource.  Older dashboard rows did
    not persist ``delivery_declaration`` on those artifacts.  Correlate only a
    resource mentioned in that same bounded summary window; an old transcript
    URL must not become hard merely because the Card once requested a refresh.
    """
    if str(card.get("resource_map_signal") or "none") != "refresh":
        return False
    mentioned = str(resource.get("last_mentioned_at") or "").strip()
    signaled = str(card.get("resource_map_signal_at") or "").strip()
    if not mentioned or not signaled:
        return False
    try:
        mentioned_at = datetime.fromisoformat(mentioned.replace("Z", "+00:00"))
        signaled_at = datetime.fromisoformat(signaled.replace("Z", "+00:00"))
        return abs((mentioned_at - signaled_at).total_seconds()) \
            <= _DELIVERY_SIGNAL_WINDOW_SECONDS
    except (TypeError, ValueError):
        return False


def evidence_strength(resource: dict, card: dict, root_id: str) -> str:
    kind = resource_kind(resource)
    if resource.get("type") in {"diff", "commits"}:
        return "hard"
    if kind in {"mr", "pr"}:
        provenance = set(resource.get("provenance") or [])
        if (_repo_matches_card(resource, card)
                or _near_delivery_signal(resource, card)
                or provenance & {
                    "user_input", "delivery_declaration", "provider_relation",
                    "opened", "edited",
                }):
            return "hard"
        return "weak"
    if kind in {"issue", "cr", "deploy", "doc", "report"}:
        return "medium"
    return "weak"


def _stable_resource_id(key: str, kind: str, raw_id: str) -> str:
    # A provider-independent id is safe only when repository + logical path
    # form the key. Title coalescing is useful for local/remote aliases inside
    # one Card, but a title alone must not replace the fact's authoritative id.
    if not key.startswith(f"material:{kind}:"):
        return raw_id
    return f"{kind}::{hashlib.sha256(key.encode()).hexdigest()[:20]}"


def _prefer_fact(current: dict, resource: dict) -> None:
    if (resource.get("enrichment_state") == "ready"
            and current["fact"].get("enrichment_state") != "ready"):
        current["fact"] = resource
        return
    if resource.get("url") and not current["fact"].get("url"):
        for field in (
            "url", "resource_type", "ref_id", "status", "status_source",
            "status_fetched_at", "status_error", "gates", "document",
        ):
            if resource.get(field) not in (None, ""):
                current["fact"][field] = resource[field]


def build_candidates(root: dict, cards: list[dict],
                     resources_by_card: dict[str, list[dict]]) -> list[dict]:
    """Deduplicate facts while retaining every evidence Card and raw alias."""
    root_id = str(root.get("id") or "")
    card_by_id = {str(card.get("id") or ""): card for card in cards}
    merged: dict[str, dict] = {}
    order: list[str] = []
    for card in cards:
        card_id = str(card.get("id") or "")
        for raw in resources_by_card.get(card_id) or []:
            resource = dict(raw)
            if _near_delivery_signal(resource, card):
                provenance = list(resource.get("provenance") or [])
                if "delivery_signal" not in provenance:
                    provenance.append("delivery_signal")
                resource["provenance"] = provenance
            raw_id = str(resource.get("id") or "")
            if not raw_id:
                continue
            key = _canonical_key(resource)
            kind = resource_kind(resource)
            strength = evidence_strength(resource, card, root_id)
            current = merged.get(key)
            if current is None:
                current = {
                    "resource_id": _stable_resource_id(key, kind, raw_id),
                    "alias_ids": [raw_id],
                    "kind": kind,
                    "evidence_strength": strength,
                    "evidence_card_ids": [card_id],
                    "fact": resource,
                    "provenance": list(dict.fromkeys(
                        resource.get("provenance")
                        or [resource.get("source") or "unknown"]
                    )),
                    "structural_parts": [],
                }
                merged[key] = current
                order.append(key)
            else:
                if raw_id not in current["alias_ids"]:
                    current["alias_ids"].append(raw_id)
                if card_id not in current["evidence_card_ids"]:
                    current["evidence_card_ids"].append(card_id)
                for provenance in (
                        resource.get("provenance")
                        or [resource.get("source") or "unknown"]):
                    if provenance not in current["provenance"]:
                        current["provenance"].append(provenance)
                if _STRENGTH[strength] > _STRENGTH[current["evidence_strength"]]:
                    current["evidence_strength"] = strength
                _prefer_fact(current, resource)
            structural = (
                str(resource.get("fingerprint") or resource.get("mtime") or "")
                if resource.get("type") != "url"
                else json.dumps([
                    key, resource.get("title"), resource.get("summary"),
                    resource.get("category"), resource.get("importance"),
                ], ensure_ascii=False, sort_keys=True)
            )
            current["structural_parts"].append(structural)

    ordered = [merged[key] for key in order]
    hard = [row for row in ordered if row["evidence_strength"] == "hard"]
    soft = [row for row in ordered if row["evidence_strength"] != "hard"]
    candidates = hard + soft[:MAX_SOFT_CANDIDATES]
    for candidate in candidates:
        candidate["structural_fingerprint"] = hashlib.sha256(
            "\0".join(sorted(candidate.pop("structural_parts", []))).encode()
        ).hexdigest()[:24]
        candidate["hard_inclusion"] = candidate["evidence_strength"] == "hard"
        candidate["owner_cards"] = [{
            "id": card_id,
            "name": clean(card_by_id.get(card_id, {}).get("name"), 60),
            "is_root": card_id == root_id,
        } for card_id in candidate["evidence_card_ids"]]
    return candidates


def candidate_revision(root: dict, cards: list[dict], candidates: list[dict]) -> str:
    """Revision for structure/copy only; Provider status must not reorder UI."""
    material = {
        "root": [root.get("id"), root.get("generation"), root.get("name"),
                 root.get("progress")],
        "cards": [[card.get("id"), card.get("generation"), card.get("name"),
                   card.get("progress")] for card in cards],
        "resources": [[
            row["resource_id"], row["kind"], row["evidence_strength"],
            row["structural_fingerprint"], row["fact"].get("title"),
            row["fact"].get("summary"),
        ] for row in candidates],
    }
    return hashlib.sha256(json.dumps(
        material, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def project_title(candidate: dict) -> str:
    fact = candidate["fact"]
    title = clean(fact.get("title") or fact.get("raw_title"), 90) or "未命名资源"
    kind = candidate["kind"]
    if kind not in {"mr", "pr"}:
        return title
    ref = re.escape(str(fact.get("ref_id") or ""))
    if ref:
        title = re.sub(
            rf"^(?:MR|PR)?\s*[!#]?{ref}\s*[-·:：]?\s*", "", title,
            flags=re.I,
        ).strip()
    repo = repo_name(fact)
    if repo and not title.lower().startswith(repo.lower()):
        return f"{repo} · {title}"
    return title

"""DD-053 Task Map: disposable structure over durable Card/resource facts.

The Reader registry and status providers own facts.  This module only decides
which already-known facts belong in the current root-card map, how they relate,
and how to explain them.  Snapshots therefore store opaque resource references
and AI copy, never live MR status.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable


SCHEMA_VERSION = 1
PROMPT_VERSION = 1
MAX_CANDIDATES = 80
MAX_PROMPT_CHARS = 96 * 1024
DISPOSITIONS = frozenset({
    "current_delivery", "process_history", "research_evidence", "excluded",
})
ROLES = frozenset({
    "requirement", "design_basis", "implementation", "validation",
    "release", "research_evidence", "incidental",
})
EDGE_TYPES = frozenset({"depends_on", "blocks", "implements", "validates", "documents"})
STATUS_TERMINAL = (
    "merged", "closed", "completed", "complete", "done", "passed", "success",
    "succeeded", "released", "deployed", "已合并", "已关闭", "已完成", "通过",
)
STATUS_BAD = (
    "failed", "failure", "error", "conflict", "blocked", "broken",
    "失败", "冲突", "阻塞", "异常",
)
STATUS_REVIEW = ("approved", "approval", "reviewed", "已评审", "已通过")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value, limit: int = 120) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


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


def _resource_kind(resource: dict) -> str:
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
            or re.search(r"(?:report|test[-_ ]?result|validation[-_ ]?matrix|报告|验证矩阵|测试结果)", label)
            else "doc"
        )
    else:
        kind = str(resource.get("type") or "link").lower()
    return {
        "deployment": "deploy", "file": "doc", "url": "link",
    }.get(kind, kind)


def _repo_name(resource: dict) -> str:
    if resource.get("type") == "file":
        return ""
    locator = str(resource.get("locator") or resource.get("subtitle") or "")
    if " · " not in locator:
        return ""
    first = locator.split(" · ", 1)[0].strip()
    if not first or first.startswith(("http://", "https://")):
        return ""
    return first.rsplit("/", 1)[-1]


def _canonical_key(resource: dict) -> str:
    kind = _resource_kind(resource)
    if kind in {"doc", "report"}:
        title = _clean(resource.get("title") or resource.get("raw_title"), 120).lower()
        title = re.sub(r"[\s·:：/_-]+", "", title)
        if title and title not in {"readme", "说明", "文档", "报告"}:
            return f"material:{resource.get('card_id')}:{kind}:{title}"
    url = str(resource.get("url") or "").strip().rstrip("/")
    if url:
        return "url:" + url.lower()
    ref = str(resource.get("ref_id") or "").strip()
    repo = _repo_name(resource).lower()
    if ref:
        return f"{kind}:{repo}:{ref}"
    return f"rid:{resource.get('card_id')}:{resource.get('id')}"


def _repo_matches_card(resource: dict, card: dict) -> bool:
    repo = _repo_name(resource).lower()
    if not repo:
        return False
    paths = [card.get("worktree"), card.get("cwd")]
    paths.extend(card.get("linked_cwds") or [])
    names = {
        Path(str(path)).name.lower()
        for path in paths if str(path or "").strip()
    }
    return repo in names


def _evidence_strength(resource: dict, card: dict, root_id: str) -> str:
    kind = _resource_kind(resource)
    is_child = str(card.get("id") or "") != root_id
    if resource.get("type") in {"diff", "commits"}:
        return "hard"
    if kind in {"mr", "pr"}:
        if is_child or _repo_matches_card(resource, card):
            return "hard"
        return "weak"
    if kind in {"issue", "cr", "deploy"}:
        return "hard" if is_child else "medium"
    if kind in {"doc", "report"}:
        return "medium"
    return "weak"


def _default_role(kind: str, resource: dict) -> str:
    if kind == "issue":
        return "requirement"
    if kind in {"cr", "deploy"}:
        return "release"
    if kind in {"mr", "pr", "change"}:
        return "implementation"
    if kind == "report" or resource.get("category") == "result":
        return "validation"
    if kind == "doc":
        return "design_basis"
    return "incidental"


def _default_disposition(candidate: dict) -> str:
    if candidate["evidence_strength"] == "hard":
        return "current_delivery"
    resource = candidate["fact"]
    kind = candidate["kind"]
    if resource.get("category") == "research":
        return "research_evidence"
    if candidate["evidence_strength"] == "medium":
        return "current_delivery"
    return "excluded"


def _candidate_revision(root: dict, cards: list[dict], candidates: list[dict]) -> str:
    material = {
        "root": [root.get("id"), root.get("generation"), root.get("name"),
                 root.get("progress"), root.get("next_step")],
        "cards": [[c.get("id"), c.get("generation"), c.get("name"),
                   c.get("progress"), c.get("next_step")] for c in cards],
        "resources": [[
            c["resource_id"], c["kind"], c["evidence_strength"],
            c["structural_fingerprint"], c["fact"].get("title"),
            c["fact"].get("summary"),
        ] for c in candidates],
    }
    raw = json.dumps(material, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def build_candidates(root: dict, cards: list[dict],
                     resources_by_card: dict[str, list[dict]]) -> list[dict]:
    """Deduplicate family facts while retaining every evidence Card."""
    root_id = str(root.get("id") or "")
    card_by_id = {str(card.get("id") or ""): card for card in cards}
    merged: dict[str, dict] = {}
    order: list[str] = []
    for card in cards:
        card_id = str(card.get("id") or "")
        for raw in resources_by_card.get(card_id) or []:
            resource = dict(raw)
            if not resource.get("id"):
                continue
            key = _canonical_key(resource)
            strength = _evidence_strength(resource, card, root_id)
            current = merged.get(key)
            if current is None:
                current = {
                    "resource_id": str(resource["id"]),
                    "alias_ids": [str(resource["id"])],
                    "kind": _resource_kind(resource),
                    "evidence_strength": strength,
                    "evidence_card_ids": [card_id],
                    "fact": resource,
                    "structural_parts": [],
                }
                merged[key] = current
                order.append(key)
            else:
                if str(resource["id"]) not in current["alias_ids"]:
                    current["alias_ids"].append(str(resource["id"]))
                if card_id not in current["evidence_card_ids"]:
                    current["evidence_card_ids"].append(card_id)
                if {"weak": 0, "medium": 1, "hard": 2}[strength] > {
                        "weak": 0, "medium": 1, "hard": 2
                }[current["evidence_strength"]]:
                    current["evidence_strength"] = strength
                # Prefer already-enriched copy without moving fact ownership.
                if (resource.get("enrichment_state") == "ready" and
                        current["fact"].get("enrichment_state") != "ready"):
                    current["resource_id"] = str(resource["id"])
                    current["fact"] = resource
                elif resource.get("url") and not current["fact"].get("url"):
                    # A local document and its shared URL are often the same
                    # semantic object. Preserve one row and both aliases while
                    # retaining the openable Provider target.
                    for field in (
                        "url", "resource_type", "ref_id", "status",
                        "status_source", "status_fetched_at", "status_error",
                    ):
                        if resource.get(field) not in (None, ""):
                            current["fact"][field] = resource[field]
            structural = (
                str(resource.get("fingerprint") or resource.get("mtime") or "")
                if resource.get("type") != "url"
                else json.dumps([
                    key, resource.get("title"), resource.get("summary"),
                    resource.get("category"), resource.get("importance"),
                ], ensure_ascii=False, sort_keys=True)
            )
            current["structural_parts"].append(structural)
    out = [merged[key] for key in order][:MAX_CANDIDATES]
    for candidate in out:
        candidate["structural_fingerprint"] = hashlib.sha256(
            "\0".join(sorted(candidate.pop("structural_parts", []))).encode()
        ).hexdigest()[:24]
        candidate["hard_inclusion"] = candidate["evidence_strength"] == "hard"
        candidate["owner_cards"] = [
            {
                "id": card_id,
                "name": _clean(card_by_id.get(card_id, {}).get("name"), 60),
                "is_root": card_id == root_id,
            }
            for card_id in candidate["evidence_card_ids"]
        ]
    return out


def fallback_snapshot(root: dict, cards: list[dict], candidates: list[dict],
                      revision: str) -> dict:
    refs = []
    for candidate in candidates:
        disposition = _default_disposition(candidate)
        refs.append({
            "resource_id": candidate["resource_id"],
            "disposition": disposition,
            "role": _default_role(candidate["kind"], candidate["fact"]),
            "reason": (
                "来自子卡实际交付或当前代码状态。"
                if candidate["evidence_strength"] == "hard"
                else "当前卡片明确打开或关联的任务资料。"
                if candidate["evidence_strength"] == "medium"
                else "仅在会话中出现，尚无独立交付证据。"
            ),
            "workstream_id": "current",
            "order_hint": None,
            "depends_on": [],
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "prompt_version": PROMPT_VERSION,
        "root_card_id": root.get("id"),
        "root_generation": root.get("generation"),
        "candidate_revision": revision,
        "generated_at": None,
        "title": _clean(root.get("name"), 60) or "资源总览",
        "summary": _clean(
            root.get("progress") or root.get("subtitle")
            or f"当前主卡与 {max(0, len(cards) - 1)} 张子卡的任务资源。",
            180,
        ),
        "focus": _clean(root.get("next_step") or root.get("awaiting_user"), 100),
        "workstreams": [{
            "id": "current", "title": "当前任务",
            "purpose": "当前主卡及其子卡正在推进的交付。",
            "card_ids": [str(card.get("id")) for card in cards if card.get("id")],
        }],
        "resource_refs": refs,
        "edges": [],
        "source": "deterministic",
    }


def validate_snapshot(raw: str, root: dict, cards: list[dict],
                      candidates: list[dict], revision: str) -> dict:
    value = _json_object(raw)
    known_resources = {row["resource_id"]: row for row in candidates}
    known_cards = {str(card.get("id") or "") for card in cards}
    title = _clean(value.get("title"), 60)
    summary = _clean(value.get("summary"), 220)
    focus = _clean(value.get("focus"), 120)
    if not title or not summary:
        raise ValueError("task map needs title and summary")

    workstreams = []
    known_workstreams = set()
    for raw_stream in value.get("workstreams") or []:
        if not isinstance(raw_stream, dict) or len(workstreams) >= 12:
            continue
        sid = re.sub(r"[^a-zA-Z0-9_-]", "-", str(raw_stream.get("id") or ""))[:40]
        stream_title = _clean(raw_stream.get("title"), 50)
        if not sid or not stream_title or sid in known_workstreams:
            continue
        card_ids = [
            str(card_id) for card_id in raw_stream.get("card_ids") or []
            if str(card_id) in known_cards
        ]
        workstreams.append({
            "id": sid, "title": stream_title,
            "purpose": _clean(raw_stream.get("purpose"), 140),
            "card_ids": list(dict.fromkeys(card_ids)),
        })
        known_workstreams.add(sid)
    if not workstreams:
        workstreams = [{
            "id": "current", "title": "当前任务",
            "purpose": "当前主卡及其子卡正在推进的交付。",
            "card_ids": sorted(known_cards),
        }]
        known_workstreams = {"current"}

    refs: list[dict] = []
    seen: set[str] = set()
    for row in value.get("resources") or value.get("resource_refs") or []:
        if not isinstance(row, dict):
            continue
        resource_id = str(row.get("resource_id") or "")
        disposition = str(row.get("disposition") or "")
        role = str(row.get("role") or "")
        candidate = known_resources.get(resource_id)
        if (not candidate or resource_id in seen or disposition not in DISPOSITIONS
                or role not in ROLES):
            continue
        if candidate["hard_inclusion"] and disposition == "excluded":
            continue
        if (candidate["evidence_strength"] == "weak"
                and disposition == "current_delivery"):
            continue
        if role == "incidental" and candidate["evidence_strength"] != "weak":
            continue
        stream_id = str(row.get("workstream_id") or "")
        if stream_id not in known_workstreams:
            stream_id = workstreams[0]["id"]
        try:
            order_hint = int(row["order_hint"]) if row.get("order_hint") is not None else None
        except (TypeError, ValueError):
            order_hint = None
        if order_hint is not None and not 1 <= order_hint <= 99:
            order_hint = None
        deps = [
            str(dep) for dep in row.get("depends_on") or []
            if str(dep) in known_resources and str(dep) != resource_id
        ][:12]
        refs.append({
            "resource_id": resource_id,
            "disposition": disposition,
            "role": role,
            "reason": _clean(row.get("reason"), 180) or "与当前任务存在稳定关系。",
            "workstream_id": stream_id,
            "order_hint": order_hint,
            "depends_on": list(dict.fromkeys(deps)),
        })
        seen.add(resource_id)

    hard = {row["resource_id"] for row in candidates if row["hard_inclusion"]}
    if not hard.issubset(seen):
        raise ValueError("worker omitted hard-inclusion resources")
    # Every unmentioned soft candidate remains explicitly excluded.  This is
    # bounded by MAX_CANDIDATES and makes omission deterministic, not magical.
    for candidate in candidates:
        if candidate["resource_id"] in seen:
            continue
        refs.append({
            "resource_id": candidate["resource_id"],
            "disposition": "excluded",
            "role": "incidental",
            "reason": "总结未发现足以进入当前任务地图的独立证据。",
            "workstream_id": workstreams[0]["id"],
            "order_hint": None,
            "depends_on": [],
        })

    edges = []
    for ref in refs:
        for dep in ref["depends_on"]:
            edges.append({
                "from": ref["resource_id"], "to": dep,
                "type": "depends_on",
                "reason": ref["reason"], "confirmed": False,
            })
    return {
        "schema_version": SCHEMA_VERSION,
        "prompt_version": PROMPT_VERSION,
        "root_card_id": root.get("id"),
        "root_generation": root.get("generation"),
        "candidate_revision": revision,
        "generated_at": _utc_now(),
        "title": title,
        "summary": summary,
        "focus": focus,
        "workstreams": workstreams,
        "resource_refs": refs,
        "edges": edges,
        "source": "ai",
    }


def _status_bucket(status: str) -> str:
    value = str(status or "").lower()
    if any(token in value for token in STATUS_BAD):
        return "bad"
    if any(token in value for token in STATUS_TERMINAL):
        return "done"
    if value:
        return "pending"
    return "unknown"


def _project_title(candidate: dict) -> str:
    fact = candidate["fact"]
    title = _clean(fact.get("title") or fact.get("raw_title"), 90) or "未命名资源"
    kind = candidate["kind"]
    if kind not in {"mr", "pr"}:
        return title
    ref = re.escape(str(fact.get("ref_id") or ""))
    title = re.sub(rf"^(?:MR|PR)?\s*[!#]?{ref}\s*[-·:：]?\s*", "", title,
                   flags=re.I).strip() if ref else title
    repo = _repo_name(fact)
    if repo and not title.lower().startswith(repo.lower()):
        return f"{repo} · {title}"
    return title


def _gate_projection(resource: dict) -> dict:
    """Only assert a gate when the current Provider fact actually says it."""
    status = str(resource.get("status") or "")
    lowered = status.lower()
    ci = "failed" if any(token in lowered for token in (
        "ci failed", "pipeline failed", "build failed", "ci 失败", "构建失败",
    )) else "unknown"
    review = "present" if any(token in lowered for token in STATUS_REVIEW) else "unknown"
    return {
        "comments": "unknown",
        "blocking_ci": ci,
        "review_evidence": review,
        "ready": False if ci == "failed" else None,
    }


def _group_label(kind: str) -> str:
    return {
        "mr": "MR", "pr": "PR", "issue": "ISSUE", "cr": "CR",
        "deploy": "DEPLOY", "doc": "DOC", "report": "REPORT",
        "change": "CHANGE", "link": "LINK",
    }.get(kind, kind.upper())


def project(snapshot: dict, root: dict, cards: list[dict],
            candidates: list[dict], state: str, error: str = "") -> dict:
    candidate_by_id = {row["resource_id"]: row for row in candidates}
    ref_by_id = {row["resource_id"]: row for row in snapshot.get("resource_refs") or []}
    card_by_id = {str(card.get("id") or ""): card for card in cards}
    resources = []
    for resource_id, ref in ref_by_id.items():
        candidate = candidate_by_id.get(resource_id)
        if not candidate:
            continue
        fact = dict(candidate["fact"])
        owner_cards = []
        for card_id in candidate["evidence_card_ids"]:
            card = card_by_id.get(card_id) or {}
            sessions = card.get("sessions") or []
            owner_cards.append({
                "id": card_id,
                "name": _clean(card.get("name"), 60) or "未命名子卡",
                "is_root": card_id == str(root.get("id") or ""),
                "session_id": card.get("current_session_id")
                or card.get("session") or (sessions[-1] if sessions else None),
            })
        resources.append({
            **{key: fact.get(key) for key in (
                "id", "card_id", "type", "kind", "resource_type", "ref_id",
                "url", "subtitle", "locator", "status", "status_source",
                "status_fetched_at", "status_error", "fingerprint", "mtime",
                "summary", "category", "importance", "enrichment_state",
            ) if fact.get(key) not in (None, "")},
            "id": resource_id,
            "alias_ids": candidate["alias_ids"],
            "map_type": _group_label(candidate["kind"]),
            "map_kind": candidate["kind"],
            "display_title": _project_title(candidate),
            "display_id": (
                f"{_group_label(candidate['kind'])} "
                f"{'!' if candidate['kind'] in {'mr', 'pr'} else '#'}{fact.get('ref_id')}"
                if fact.get("ref_id") else ""
            ),
            "repo": _repo_name(fact),
            "owners": owner_cards,
            "evidence_strength": candidate["evidence_strength"],
            "disposition": ref["disposition"],
            "role": ref["role"],
            "reason": ref["reason"],
            "workstream_id": ref["workstream_id"],
            "order_hint": ref.get("order_hint"),
            "depends_on": ref.get("depends_on") or [],
            "status_bucket": _status_bucket(str(fact.get("status") or "")),
            "merge_gate": (
                _gate_projection(fact)
                if candidate["kind"] in {"mr", "pr"} else None
            ),
        })

    current = [row for row in resources if row["disposition"] == "current_delivery"]
    current.sort(key=lambda row: (
        ["MR", "PR", "ISSUE", "CR", "DEPLOY", "DOC", "REPORT", "CHANGE", "LINK"]
        .index(row["map_type"])
        if row["map_type"] in
        ["MR", "PR", "ISSUE", "CR", "DEPLOY", "DOC", "REPORT", "CHANGE", "LINK"]
        else 99,
        {"bad": 0, "pending": 1, "unknown": 2, "done": 3}[row["status_bucket"]],
        row["display_title"],
    ))
    group_order = ["MR", "PR", "ISSUE", "CR", "DEPLOY", "DOC", "REPORT", "CHANGE", "LINK"]
    groups = []
    for label in group_order:
        rows = [row for row in current if row["map_type"] == label]
        if not rows:
            continue
        stats = {
            "bad": sum(row["status_bucket"] == "bad" for row in rows),
            "pending": sum(row["status_bucket"] == "pending" for row in rows),
            "done": sum(row["status_bucket"] == "done" for row in rows),
            "unknown": sum(row["status_bucket"] == "unknown" for row in rows),
        }
        groups.append({
            "type": label,
            "count": len(rows),
            "summary": next((
                row.get("reason") for row in rows if row.get("reason")
            ), ""),
            "stats": stats,
            "resource_ids": [row["id"] for row in rows],
        })

    mr_rows = [row for row in current if row["map_kind"] in {"mr", "pr"}]
    active_mrs = [row for row in mr_rows if row["status_bucket"] != "done"]
    completed_mrs = [row for row in mr_rows if row["status_bucket"] == "done"]
    ordered = sorted(active_mrs, key=lambda row: (
        row["order_hint"] is None, row["order_hint"] or 99, row["display_title"],
    ))
    merge_levels = []
    for hint in sorted({row["order_hint"] for row in ordered if row["order_hint"] is not None}):
        rows = [row for row in ordered if row["order_hint"] == hint]
        merge_levels.append({
            "label": str(hint),
            "resource_ids": [row["id"] for row in rows],
            "confirmed": False,
        })
    independent = [row["id"] for row in ordered if row["order_hint"] is None]

    attention = [
        row["id"] for row in current
        if row["status_bucket"] == "bad"
    ]
    stage_defs = [
        ("需求", {"ISSUE"}, "需求与验收边界"),
        ("实现", {"MR", "PR", "CHANGE"}, "代码实现与评审"),
        ("验证", {"REPORT"}, "验证证据与结果"),
        ("文档", {"DOC"}, "设计与交付说明"),
    ]
    stages = []
    for name, labels, description in stage_defs:
        rows = [row for row in current if row["map_type"] in labels]
        bad = sum(row["status_bucket"] == "bad" for row in rows)
        done = sum(row["status_bucket"] == "done" for row in rows)
        if not rows:
            status_text = "暂无资源"
            tone = "muted"
        elif bad:
            status_text = f"{bad} 项需要处理"
            tone = "bad"
        elif done == len(rows):
            status_text = "已完成"
            tone = "done"
        else:
            status_text = f"{len(rows) - done} 项推进中"
            tone = "pending"
        stages.append({
            "name": name, "description": description,
            "resource_types": sorted(labels), "count": len(rows),
            "status": status_text, "tone": tone,
        })

    card_rows = []
    root_id = str(root.get("id") or "")
    for card in cards:
        sessions = card.get("sessions") or []
        card_rows.append({
            "id": str(card.get("id") or ""),
            "name": _clean(card.get("name"), 60) or "未命名卡片",
            "is_root": str(card.get("id") or "") == root_id,
            "parent_id": card.get("parent_id"),
            "session_id": card.get("current_session_id")
            or card.get("session") or (sessions[-1] if sessions else None),
            "progress": _clean(card.get("progress") or card.get("subtitle"), 120),
            "next_step": _clean(card.get("next_step") or card.get("awaiting_user"), 120),
            "resource_count": sum(
                str(card.get("id") or "") in [owner["id"] for owner in row["owners"]]
                for row in current
            ),
        })

    return {
        "schema_version": SCHEMA_VERSION,
        "map_state": state,
        "map_error": error,
        "root_card": card_rows[0] if card_rows else {"id": root_id, "name": "资源总览"},
        "cards": card_rows,
        "title": snapshot.get("title") or root.get("name") or "资源总览",
        "summary": snapshot.get("summary") or "",
        "focus": snapshot.get("focus") or "",
        "generated_at": snapshot.get("generated_at"),
        "candidate_revision": snapshot.get("candidate_revision"),
        "workstreams": snapshot.get("workstreams") or [],
        "resources": current,
        "groups": groups,
        "attention_resource_ids": attention,
        "stages": stages,
        "merge_plan": {
            "levels": merge_levels,
            "independent_resource_ids": independent,
            "completed_resource_ids": [row["id"] for row in completed_mrs],
            "basis": "ai-proposed" if merge_levels else "insufficient-evidence",
        },
        "research_groups": [{
            "title": "研究证据",
            "resource_ids": [
                row["id"] for row in resources
                if row["disposition"] == "research_evidence"
            ],
        }] if any(row["disposition"] == "research_evidence" for row in resources) else [],
        "diagnostics": {
            "candidate_count": len(candidates),
            "current_count": len(current),
            "process_count": sum(
                row["disposition"] == "process_history" for row in resources
            ),
            "research_count": sum(
                row["disposition"] == "research_evidence" for row in resources
            ),
            "excluded_count": sum(
                row["disposition"] == "excluded" for row in resources
            ),
        },
    }


class TaskMapService:
    def __init__(self, cache_dir: str | Path, *, enabled: bool = True,
                 runner: Callable | None = None, worker_factory: Callable | None = None):
        self.cache_dir = Path(cache_dir) / "task-maps"
        self.enabled = enabled
        self._runner = runner
        self._worker_factory = worker_factory
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        self._errors: dict[str, str] = {}
        self._attempts: dict[str, int] = {}
        self._retry_after: dict[str, float] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="task-map-ai")

    @staticmethod
    def _key(root_id: str) -> str:
        return hashlib.sha256(root_id.encode()).hexdigest()[:32]

    def _path(self, root_id: str) -> Path:
        return self.cache_dir / f"{self._key(root_id)}.json"

    def _load(self, root_id: str) -> dict | None:
        try:
            value = json.loads(self._path(root_id).read_text())
            return value if isinstance(value, dict) else None
        except Exception:
            return None

    def _save(self, root_id: str, snapshot: dict) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        target = self._path(root_id)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2))
        os.replace(tmp, target)

    def assemble(self, root: dict, cards: list[dict],
                 resources_by_card: dict[str, list[dict]]) -> dict:
        cards = list(cards)
        if not cards or cards[0].get("id") != root.get("id"):
            cards = [root] + [
                card for card in cards if card.get("id") != root.get("id")
            ]
        candidates = build_candidates(root, cards, resources_by_card)
        revision = _candidate_revision(root, cards, candidates)
        root_id = str(root.get("id") or "")
        cached = self._load(root_id)
        fresh = bool(
            cached
            and cached.get("schema_version") == SCHEMA_VERSION
            and cached.get("prompt_version") == PROMPT_VERSION
            and cached.get("root_generation") == root.get("generation")
            and cached.get("candidate_revision") == revision
        )
        with self._lock:
            pending = root_id in self._pending
            error = self._errors.get(root_id, "")
            retry_after = self._retry_after.get(root_id, 0)
        if fresh:
            return project(cached, root, cards, candidates, "ready")
        snapshot = cached or fallback_snapshot(root, cards, candidates, revision)
        if self.enabled and candidates and not pending and time.time() >= retry_after:
            with self._lock:
                if root_id not in self._pending:
                    self._pending.add(root_id)
                    self._errors.pop(root_id, None)
                    self._executor.submit(
                        self._run, root_id, dict(root), [dict(card) for card in cards],
                        candidates, revision,
                    )
            pending = True
        state = (
            "updating" if cached and pending
            else "building" if pending
            else "stale" if cached
            else "deterministic"
        )
        return project(snapshot, root, cards, candidates, state, error)

    @staticmethod
    def _prompt_payload(root: dict, cards: list[dict], candidates: list[dict]) -> dict:
        return {
            "root_card": {
                "id": root.get("id"), "name": root.get("name"),
                "progress": root.get("progress") or root.get("subtitle") or "",
                "next_step": root.get("next_step") or root.get("awaiting_user") or "",
            },
            "cards": [{
                "id": card.get("id"), "name": card.get("name"),
                "parent_id": card.get("parent_id"),
                "progress": card.get("progress") or card.get("subtitle") or "",
                "next_step": card.get("next_step") or card.get("awaiting_user") or "",
            } for card in cards],
            "candidates": [{
                "resource_id": row["resource_id"],
                "kind": row["kind"],
                "title": row["fact"].get("title") or row["fact"].get("raw_title"),
                "summary": row["fact"].get("summary") or "",
                "locator": row["fact"].get("locator") or row["fact"].get("subtitle"),
                "status": row["fact"].get("status") or "",
                "category": row["fact"].get("category") or "",
                "importance": row["fact"].get("importance") or "",
                "evidence_strength": row["evidence_strength"],
                "hard_inclusion": row["hard_inclusion"],
                "evidence_card_ids": row["evidence_card_ids"],
            } for row in candidates],
        }

    def _prompt(self, root: dict, cards: list[dict], candidates: list[dict]) -> str:
        prompt_file = Path(__file__).resolve().parent.parent / "prompts" / "build-task-map.md"
        instructions = prompt_file.read_text(encoding="utf-8")
        payload = self._prompt_payload(root, cards, candidates)
        encoded = json.dumps(payload, ensure_ascii=False)
        if len(instructions) + len(encoded) > MAX_PROMPT_CHARS:
            for row in payload["candidates"]:
                row["summary"] = _clean(row.get("summary"), 90)
            encoded = json.dumps(payload, ensure_ascii=False)
        return (
            instructions + "\n\n<task-map-input>\n" + encoded
            + "\n</task-map-input>\n"
        )

    def _call_worker(self, root: dict, prompt: str):
        if self._runner is not None:
            return self._runner(root, prompt)
        import _agent
        agent = (
            self._worker_factory(root)
            if self._worker_factory else _agent.agent_for(root.get("agent"))
        )
        envelope, text, rc, duration = _agent.run_worker(
            agent, prompt, timeout=150, budget="0.30",
        )
        try:
            from _cost_log import log_cost
            log_cost(
                layer="task-map", envelope=envelope, duration_s=duration,
                session_id=(root.get("sessions") or [None])[-1],
                model=agent.worker_model(), ok=rc == 0,
            )
        except Exception:
            pass
        return text, rc

    def _run(self, root_id: str, root: dict, cards: list[dict],
             candidates: list[dict], revision: str) -> None:
        error = ""
        try:
            raw, rc = self._call_worker(root, self._prompt(root, cards, candidates))
            if rc != 0:
                raise RuntimeError(str(raw or f"worker exited {rc}")[:300])
            snapshot = validate_snapshot(str(raw or ""), root, cards, candidates, revision)
            # A newer request may already have entered the executor.  The file
            # remains harmless because assemble verifies its revision before use.
            self._save(root_id, snapshot)
        except Exception as exc:
            error = str(exc)[:300]
        with self._lock:
            if error:
                attempts = self._attempts.get(root_id, 0) + 1
                self._attempts[root_id] = attempts
                self._retry_after[root_id] = (
                    time.time() + min(86400, 300 * (2 ** min(attempts - 1, 8)))
                )
                self._errors[root_id] = error
            else:
                self._errors.pop(root_id, None)
                self._attempts.pop(root_id, None)
                self._retry_after.pop(root_id, None)
            self._pending.discard(root_id)

    def wait_for_idle(self, timeout: float = 5) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                if not self._pending:
                    return True
            time.sleep(0.01)
        return False

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

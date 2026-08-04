"""DD-055 Task Map: disposable structure over durable Card/resource facts.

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


SCHEMA_VERSION = 2
PROMPT_VERSION = 2
MAX_SOFT_CANDIDATES = 80
MAX_PROMPT_CHARS = 96 * 1024
PLACEMENTS = frozenset({"current", "history", "research", "excluded", "unresolved"})
ROLES = frozenset({
    "requirement", "design_basis", "implementation", "validation",
    "release", "research_evidence", "incidental",
})
PHASES = frozenset({"requirement", "implementation", "validation", "documentation", "release"})
CONFIDENCES = frozenset({"low", "medium", "high"})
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
    direct = str(
        resource.get("repo_name")
        or resource.get("repo")
        or (resource.get("res_ctx") or {}).get("repo")
        or ""
    ).strip()
    if direct:
        return direct.rstrip("/").rsplit("/", 1)[-1]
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
    if resource.get("type") in {"diff", "commits"}:
        return "hard"
    if kind in {"mr", "pr"}:
        provenance = set(resource.get("provenance") or [])
        if (_repo_matches_card(resource, card)
                or provenance & {
                    "user_input", "delivery_declaration", "provider_relation",
                    "opened", "edited",
                }):
            return "hard"
        return "weak"
    if kind in {"issue", "cr", "deploy"}:
        return "medium"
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


def _default_placement(candidate: dict) -> str:
    if candidate["evidence_strength"] == "hard":
        return "current"
    resource = candidate["fact"]
    if resource.get("category") == "research":
        return "research"
    if candidate["evidence_strength"] == "medium":
        return "current"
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
                    "provenance": list(dict.fromkeys(
                        resource.get("provenance") or [resource.get("source") or "unknown"]
                    )),
                    "structural_parts": [],
                }
                merged[key] = current
                order.append(key)
            else:
                if str(resource["id"]) not in current["alias_ids"]:
                    current["alias_ids"].append(str(resource["id"]))
                if card_id not in current["evidence_card_ids"]:
                    current["evidence_card_ids"].append(card_id)
                for provenance in resource.get("provenance") or [resource.get("source") or "unknown"]:
                    if provenance not in current["provenance"]:
                        current["provenance"].append(provenance)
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
    ordered = [merged[key] for key in order]
    # Hard evidence is never discarded by an input budget.  Only the weak and
    # medium candidate tail is bounded, otherwise a long research transcript
    # can crowd an actual child-worktree delivery out of the Builder input.
    hard = [row for row in ordered if row["evidence_strength"] == "hard"]
    soft = [row for row in ordered if row["evidence_strength"] != "hard"]
    out = hard + soft[:MAX_SOFT_CANDIDATES]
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
                      revision: str, previous: dict | None = None) -> dict:
    refs = []
    for candidate in candidates:
        placement = _default_placement(candidate)
        role = _default_role(candidate["kind"], candidate["fact"])
        refs.append({
            "resource_id": candidate["resource_id"],
            "placement": placement,
            "role": role,
            "phase": {
                "requirement": "requirement", "implementation": "implementation",
                "validation": "validation", "design_basis": "documentation",
                "release": "release",
            }.get(role, "requirement"),
            "reason": (
                "来自子卡实际交付或当前代码状态。"
                if candidate["evidence_strength"] == "hard"
                else "当前卡片明确打开或关联的任务资料。"
                if candidate["evidence_strength"] == "medium"
                else "仅在会话中出现，尚无独立交付证据。"
            ),
            "owner_card_ids": candidate["evidence_card_ids"],
            "replaces": [],
            "confidence": "high" if candidate["hard_inclusion"] else "medium",
        })
    old_epoch = (previous or {}).get("epoch") or {}
    epoch_id = str(old_epoch.get("id") or "") or (
        "epoch::" + hashlib.sha256(
            f"{root.get('id')}\0{root.get('generation')}".encode()
        ).hexdigest()[:12]
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "prompt_version": PROMPT_VERSION,
        "root_card_id": root.get("id"),
        "root_generation": root.get("generation"),
        "candidate_revision": revision,
        "generated_at": None,
        "epoch": {
            "id": epoch_id, "state": "active",
            "title": _clean(root.get("name"), 60) or "资源总览",
            "summary": _clean(
                root.get("progress") or root.get("subtitle")
                or f"当前主卡与 {max(0, len(cards) - 1)} 张子卡的任务资源。",
                180,
            ),
            "focus": _clean(root.get("next_step") or root.get("awaiting_user"), 100),
            "card_ids": [str(card.get("id")) for card in cards if card.get("id")],
        },
        "epoch_decision": {
            "action": "continue", "reason": "沿用当前任务阶段。",
            "confidence": "high",
        },
        "resources": refs,
        "relations": [],
        "merge_plan": {"levels": [], "reason": "当前没有可靠的合并依赖证据。"},
        "next_actions": [],
        "source": "deterministic",
    }


def validate_snapshot(raw: str, root: dict, cards: list[dict],
                      candidates: list[dict], revision: str, *,
                      previous: dict | None = None,
                      requested_signal: str = "refresh") -> dict:
    value = _json_object(raw)
    known_resources = {row["resource_id"]: row for row in candidates}
    known_cards = {str(card.get("id") or "") for card in cards}
    raw_epoch = value.get("epoch") if isinstance(value.get("epoch"), dict) else value
    title = _clean(raw_epoch.get("title"), 60)
    summary = _clean(raw_epoch.get("summary"), 220)
    focus = _clean(raw_epoch.get("focus"), 120)
    if not title or not summary:
        raise ValueError("task map needs title and summary")

    decision = value.get("epoch_decision") or {}
    confidence = str(decision.get("confidence") or "medium")
    if confidence not in CONFIDENCES:
        confidence = "medium"
    requested_action = str(decision.get("action") or "continue")
    previous_epoch = (previous or {}).get("epoch") or {}
    allow_new = (
        requested_action == "start_new"
        and requested_signal == "new_epoch"
        and confidence == "high"
    )
    if previous_epoch and not allow_new:
        epoch_id = str(previous_epoch.get("id") or "")
        action = "continue"
    else:
        epoch_id = re.sub(
            r"[^a-zA-Z0-9:_-]", "-", str(raw_epoch.get("id") or "")
        )[:80]
        if not epoch_id or (previous_epoch and epoch_id == previous_epoch.get("id")):
            epoch_id = "epoch::" + hashlib.sha256(
                f"{root.get('id')}\0{title}\0{revision}".encode()
            ).hexdigest()[:12]
        action = "start_new" if previous_epoch and allow_new else "continue"
    epoch_cards = [
        str(card_id) for card_id in raw_epoch.get("card_ids") or []
        if str(card_id) in known_cards
    ] or sorted(known_cards)

    refs: list[dict] = []
    seen: set[str] = set()
    for row in value.get("resources") or []:
        if not isinstance(row, dict):
            continue
        resource_id = str(row.get("resource_id") or "")
        placement = str(row.get("placement") or "")
        role = str(row.get("role") or "")
        phase = str(row.get("phase") or "")
        candidate = known_resources.get(resource_id)
        if (not candidate or resource_id in seen or placement not in PLACEMENTS
                or role not in ROLES or phase not in PHASES):
            continue
        if candidate["hard_inclusion"] and placement not in {
                "current", "history", "unresolved"}:
            placement = "unresolved"
        if (candidate["evidence_strength"] == "weak"
                and placement == "current"):
            placement = "excluded"
        if role == "incidental" and candidate["evidence_strength"] != "weak":
            role = _default_role(candidate["kind"], candidate["fact"])
        row_confidence = str(row.get("confidence") or "medium")
        if row_confidence not in CONFIDENCES:
            row_confidence = "medium"
        owners = [
            str(card_id) for card_id in row.get("owner_card_ids") or []
            if str(card_id) in known_cards
        ] or list(candidate["evidence_card_ids"])
        replaces = [
            str(other) for other in row.get("replaces") or []
            if str(other) in known_resources and str(other) != resource_id
        ][:12]
        refs.append({
            "resource_id": resource_id,
            "placement": placement,
            "role": role,
            "phase": phase,
            "reason": _clean(row.get("reason"), 180) or "与当前任务存在稳定关系。",
            "owner_card_ids": list(dict.fromkeys(owners)),
            "replaces": list(dict.fromkeys(replaces)),
            "confidence": row_confidence,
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
            "placement": "unresolved" if candidate["hard_inclusion"] else "excluded",
            "role": _default_role(candidate["kind"], candidate["fact"])
            if candidate["hard_inclusion"] else "incidental",
            "phase": "implementation" if candidate["kind"] in {"mr", "pr", "change"}
            else "requirement",
            "reason": "强证据资源尚未安全归类。" if candidate["hard_inclusion"]
            else "总结未发现足以进入当前任务地图的独立证据。",
            "owner_card_ids": candidate["evidence_card_ids"],
            "replaces": [],
            "confidence": "low",
        })

    previous_refs = {
        str(row.get("resource_id")): row
        for row in (previous or {}).get("resources") or []
    }
    for row in refs:
        old = previous_refs.get(row["resource_id"])
        candidate = known_resources[row["resource_id"]]
        terminal = _status_bucket(str(candidate["fact"].get("status") or "")) == "done"
        if (old and old.get("placement") == "current" and action == "continue"
                and row["placement"] in {"excluded", "research", "history"}
                and not terminal and not row.get("replaces")):
            row["placement"] = "current"
            row["reason"] = old.get("reason") or row["reason"]

    relations = []
    for row in value.get("relations") or []:
        if not isinstance(row, dict) or len(relations) >= 80:
            continue
        source = str(row.get("from") or "")
        target = str(row.get("to") or "")
        edge_type = str(row.get("type") or "")
        edge_confidence = str(row.get("confidence") or "medium")
        if (source not in known_resources or target not in known_resources
                or source == target or edge_type not in EDGE_TYPES
                or edge_confidence not in CONFIDENCES or edge_confidence == "low"):
            continue
        relations.append({
            "from": source, "to": target, "type": edge_type,
            "reason": _clean(row.get("reason"), 180) or "AI 根据任务上下文提出。",
            "confidence": edge_confidence,
        })

    dependency_graph: dict[str, list[str]] = {}
    for edge in relations:
        if edge["type"] == "depends_on":
            dependency_graph.setdefault(edge["from"], []).append(edge["to"])
        elif edge["type"] == "blocks":
            dependency_graph.setdefault(edge["to"], []).append(edge["from"])
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(resource_id: str) -> None:
        if resource_id in visiting:
            raise ValueError("task map dependency cycle")
        if resource_id in visited:
            return
        visiting.add(resource_id)
        for dependency in dependency_graph.get(resource_id, []):
            visit(dependency)
        visiting.remove(resource_id)
        visited.add(resource_id)

    for resource_id in dependency_graph:
        visit(resource_id)

    merge_levels = []
    merge_seen = set()
    raw_plan = value.get("merge_plan") or {}
    for raw_level in raw_plan.get("levels") or []:
        if not isinstance(raw_level, dict) or len(merge_levels) >= 30:
            continue
        try:
            order = int(raw_level.get("order"))
        except (TypeError, ValueError):
            continue
        if not 1 <= order <= 99:
            continue
        ids = []
        for resource_id in raw_level.get("resource_ids") or []:
            resource_id = str(resource_id)
            candidate = known_resources.get(resource_id)
            if (candidate and candidate["kind"] in {"mr", "pr"}
                    and resource_id not in merge_seen):
                ids.append(resource_id)
                merge_seen.add(resource_id)
        if ids:
            merge_levels.append({"order": order, "resource_ids": ids})

    next_actions = []
    for row in value.get("next_actions") or []:
        if not isinstance(row, dict) or len(next_actions) >= 12:
            continue
        resource_id = str(row.get("resource_id") or "")
        action_text = _clean(row.get("action"), 100)
        if resource_id in known_resources and action_text:
            next_actions.append({
                "resource_id": resource_id, "action": action_text,
                "reason": _clean(row.get("reason"), 140),
            })
    return {
        "schema_version": SCHEMA_VERSION,
        "prompt_version": PROMPT_VERSION,
        "root_card_id": root.get("id"),
        "root_generation": root.get("generation"),
        "candidate_revision": revision,
        "generated_at": _utc_now(),
        "epoch": {
            "id": epoch_id, "state": "active", "title": title,
            "summary": summary, "focus": focus,
            "card_ids": list(dict.fromkeys(epoch_cards)),
        },
        "epoch_decision": {
            "action": action,
            "reason": _clean(decision.get("reason"), 180) or "继续当前任务阶段。",
            "confidence": confidence,
        },
        "resources": refs,
        "relations": relations,
        "merge_plan": {
            "levels": sorted(merge_levels, key=lambda row: row["order"]),
            "reason": _clean(raw_plan.get("reason"), 180),
        },
        "next_actions": next_actions,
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
            candidates: list[dict], state: str, error: str = "",
            overrides: dict[str, dict] | None = None) -> dict:
    overrides = overrides or {}
    candidate_by_id = {row["resource_id"]: row for row in candidates}
    ref_by_id = {row["resource_id"]: row for row in snapshot.get("resources") or []}
    relations = snapshot.get("relations") or []
    plan_levels = (snapshot.get("merge_plan") or {}).get("levels") or []
    order_by_id = {
        resource_id: level.get("order")
        for level in plan_levels for resource_id in level.get("resource_ids") or []
    }
    card_by_id = {str(card.get("id") or ""): card for card in cards}
    resources = []
    for resource_id, ref in ref_by_id.items():
        candidate = candidate_by_id.get(resource_id)
        if not candidate:
            continue
        fact = dict(candidate["fact"])
        owner_cards = []
        for card_id in ref.get("owner_card_ids") or candidate["evidence_card_ids"]:
            card = card_by_id.get(card_id) or {}
            sessions = card.get("sessions") or []
            owner_cards.append({
                "id": card_id,
                "name": _clean(card.get("name"), 60) or "未命名子卡",
                "is_root": card_id == str(root.get("id") or ""),
                "session_id": card.get("current_session_id")
                or card.get("session") or (sessions[-1] if sessions else None),
            })
        overridden = any(
            (overrides.get(alias_id) or {}).get("map_excluded")
            for alias_id in candidate["alias_ids"]
        )
        placement = "excluded" if overridden else ref["placement"]
        depends_on = [
            str(edge.get("to")) for edge in relations
            if edge.get("from") == resource_id and edge.get("type") == "depends_on"
        ]
        depends_on.extend(
            str(edge.get("from")) for edge in relations
            if edge.get("to") == resource_id and edge.get("type") == "blocks"
        )
        resources.append({
            **{key: fact.get(key) for key in (
                "id", "card_id", "type", "kind", "resource_type", "ref_id",
                "url", "subtitle", "locator", "status", "status_source",
                "status_fetched_at", "status_error", "fingerprint", "mtime",
                "summary", "category", "importance", "enrichment_state",
                "provider_identity",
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
            "placement": placement,
            # Compatibility name retained for the already-accepted UI module;
            # the Snapshot authority uses the v2 placement vocabulary.
            "disposition": {
                "current": "current_delivery", "history": "process_history",
                "research": "research_evidence", "excluded": "excluded",
                "unresolved": "unresolved",
            }[placement],
            "role": ref["role"],
            "reason": ref["reason"],
            "phase": ref.get("phase"),
            "workstream_id": "current",
            "order_hint": order_by_id.get(resource_id),
            "depends_on": list(dict.fromkeys(depends_on)),
            "map_excluded": overridden,
            "status_bucket": _status_bucket(str(fact.get("status") or "")),
            "merge_gate": (
                _gate_projection(fact)
                if candidate["kind"] in {"mr", "pr"} else None
            ),
        })

    current = [row for row in resources if row["placement"] == "current"]
    removed = [row for row in resources if row.get("map_excluded")]
    history = [
        row for row in resources
        if row["placement"] == "history" and not row.get("map_excluded")
    ]
    research = [
        row for row in resources
        if row["placement"] == "research" and not row.get("map_excluded")
    ]
    unresolved = [
        row for row in resources
        if row["placement"] == "unresolved" and not row.get("map_excluded")
    ]
    current_ids = {row["id"] for row in current}
    projected_relations = [
        {
            "from": str(edge["from"]),
            "to": str(edge["to"]),
            "type": str(edge["type"]),
            "reason": str(edge.get("reason") or ""),
            "confidence": str(edge.get("confidence") or "medium"),
        }
        for edge in relations
        if str(edge.get("from") or "") in current_ids
        and str(edge.get("to") or "") in current_ids
    ]
    for row in current:
        row["relations_out"] = [
            {
                "resource_id": edge["to"], "type": edge["type"],
                "reason": edge["reason"], "confidence": edge["confidence"],
            }
            for edge in projected_relations if edge["from"] == row["id"]
        ]
        row["relations_in"] = [
            {
                "resource_id": edge["from"], "type": edge["type"],
                "reason": edge["reason"], "confidence": edge["confidence"],
            }
            for edge in projected_relations if edge["to"] == row["id"]
        ]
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

    suggested_actions = {
        str(row.get("resource_id")) for row in snapshot.get("next_actions") or []
    }
    attention = [
        row["id"] for row in current
        if row["status_bucket"] == "bad" or row["id"] in suggested_actions
    ]
    stage_defs = [
        ("需求", {"ISSUE"}, "需求与验收边界"),
        ("实现", {"MR", "PR", "CHANGE"}, "代码实现与评审"),
        ("验证", {"REPORT"}, "验证证据与结果"),
        ("文档", {"DOC"}, "设计与交付说明"),
        ("发布", {"CR", "DEPLOY"}, "变更与发布交付"),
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
        "title": (snapshot.get("epoch") or {}).get("title") or root.get("name") or "资源总览",
        "summary": (snapshot.get("epoch") or {}).get("summary") or "",
        "focus": (snapshot.get("epoch") or {}).get("focus") or "",
        "epoch": snapshot.get("epoch") or {},
        "generated_at": snapshot.get("generated_at"),
        "candidate_revision": snapshot.get("candidate_revision"),
        "workstreams": [],
        "resources": current,
        "relations": projected_relations,
        "removed_resources": removed,
        "history_resources": history,
        "research_resources": research,
        "unresolved_resources": unresolved,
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
                if row["placement"] == "research"
            ],
        }] if any(row["placement"] == "research" for row in resources) else [],
        "diagnostics": {
            "candidate_count": len(candidates),
            "current_count": len(current),
            "process_count": sum(
                row["placement"] == "history" for row in resources
            ),
            "research_count": sum(
                row["placement"] == "research" for row in resources
            ),
            "excluded_count": sum(
                row["placement"] == "excluded" for row in resources
            ),
            "unresolved_count": sum(
                row["placement"] == "unresolved" for row in resources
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

    def _provider_path(self, root_id: str) -> Path:
        return self.cache_dir / f"{self._key(root_id)}.providers.json"

    def _history_path(self, root_id: str, epoch_id: str) -> Path:
        safe_epoch = hashlib.sha256(epoch_id.encode()).hexdigest()[:20]
        return self.cache_dir / "history" / self._key(root_id) / f"{safe_epoch}.json"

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

    def _archive_epoch(self, root_id: str, snapshot: dict) -> None:
        epoch_id = str((snapshot.get("epoch") or {}).get("id") or "")
        if not epoch_id:
            return
        target = self._history_path(root_id, epoch_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2))
        os.replace(tmp, target)

    def _save_provider_index(self, root_id: str, projection: dict) -> None:
        identities = sorted({
            str(row.get("provider_identity")) for row in projection.get("resources") or []
            if row.get("provider_identity") and row.get("status_bucket") != "done"
        })
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        target = self._provider_path(root_id)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "root_card_id": root_id, "updated_at": _utc_now(),
            "identities": identities,
        }, ensure_ascii=False, indent=2))
        os.replace(tmp, target)

    def assemble(self, root: dict, cards: list[dict],
                 resources_by_card: dict[str, list[dict]], *,
                 overrides: dict[str, dict] | None = None) -> dict:
        cards = list(cards)
        if not cards or cards[0].get("id") != root.get("id"):
            cards = [root] + [
                card for card in cards if card.get("id") != root.get("id")
            ]
        candidates = build_candidates(root, cards, resources_by_card)
        revision = _candidate_revision(root, cards, candidates)
        root_id = str(root.get("id") or "")
        cached = self._load(root_id)
        usable = bool(
            cached
            and cached.get("schema_version") == SCHEMA_VERSION
            and cached.get("prompt_version") == PROMPT_VERSION
            and cached.get("root_generation") == root.get("generation")
        )
        fresh = bool(
            usable
            and cached.get("candidate_revision") == revision
        )
        with self._lock:
            pending = root_id in self._pending
            error = self._errors.get(root_id, "")
        snapshot = cached if usable else fallback_snapshot(
            root, cards, candidates, revision, cached if usable else None)
        state = (
            "ready" if fresh
            else "updating" if usable and pending
            else "building" if pending
            else "stale" if usable
            else "deterministic"
        )
        result = project(
            snapshot, root, cards, candidates, state, error, overrides=overrides)
        self._save_provider_index(root_id, result)
        return result

    def refresh(self, root: dict, cards: list[dict],
                resources_by_card: dict[str, list[dict]], *,
                signal: str = "refresh",
                overrides: dict[str, dict] | None = None) -> bool | None:
        """Schedule one Builder run.

        ``True`` means scheduled, ``False`` means temporarily deferred by the
        single-flight/backoff guard, and ``None`` means there are no candidates
        to summarize.  It is never called from the synchronous Agent hook.
        """
        if not self.enabled:
            return False
        cards = list(cards)
        if not cards or cards[0].get("id") != root.get("id"):
            cards = [root] + [card for card in cards if card.get("id") != root.get("id")]
        candidates = build_candidates(root, cards, resources_by_card)
        if not candidates:
            return None
        revision = _candidate_revision(root, cards, candidates)
        root_id = str(root.get("id") or "")
        previous = self._load(root_id)
        usable = bool(
            previous
            and previous.get("schema_version") == SCHEMA_VERSION
            and previous.get("prompt_version") == PROMPT_VERSION
            and previous.get("root_generation") == root.get("generation")
        )
        provider_snapshot = previous if usable else fallback_snapshot(
            root, cards, candidates, revision, previous if usable else None)
        self._save_provider_index(root_id, project(
            provider_snapshot, root, cards, candidates, "stale",
            overrides=overrides,
        ))
        with self._lock:
            if (root_id in self._pending
                    or time.time() < self._retry_after.get(root_id, 0)):
                return False
            self._pending.add(root_id)
            self._errors.pop(root_id, None)
        self._executor.submit(
            self._run, root_id, dict(root), [dict(card) for card in cards],
            candidates, revision, previous, signal,
            dict(overrides or {}),
        )
        return True

    @staticmethod
    def _prompt_payload(root: dict, cards: list[dict], candidates: list[dict], *,
                        previous: dict | None = None,
                        signal: str = "refresh",
                        overrides: dict[str, dict] | None = None) -> dict:
        return {
            "requested_signal": signal if signal in {"refresh", "new_epoch"} else "refresh",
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
                "provenance": row["provenance"],
            } for row in candidates],
            "previous_snapshot": previous if (
                previous and previous.get("schema_version") == SCHEMA_VERSION
            ) else None,
            "user_overrides": {
                resource_id: {"map_excluded": True}
                for resource_id, override in (overrides or {}).items()
                if override.get("map_excluded")
            },
        }

    def _prompt(self, root: dict, cards: list[dict], candidates: list[dict], *,
                previous: dict | None = None, signal: str = "refresh",
                overrides: dict[str, dict] | None = None) -> str:
        prompt_file = Path(__file__).resolve().parent.parent / "prompts" / "build-task-map.md"
        instructions = prompt_file.read_text(encoding="utf-8")
        payload = self._prompt_payload(
            root, cards, candidates, previous=previous,
            signal=signal, overrides=overrides)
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
             candidates: list[dict], revision: str,
             previous: dict | None, signal: str,
             overrides: dict[str, dict]) -> None:
        error = ""
        try:
            raw, rc = self._call_worker(root, self._prompt(
                root, cards, candidates, previous=previous,
                signal=signal, overrides=overrides))
            if rc != 0:
                raise RuntimeError(str(raw or f"worker exited {rc}")[:300])
            snapshot = validate_snapshot(
                str(raw or ""), root, cards, candidates, revision,
                previous=previous, requested_signal=signal)
            # A user exclusion is a projection override, not AI authority.
            # Preserve the underlying placement so "restore" is immediate and
            # cannot strand the resource outside both current and removed rows.
            previous_refs = {
                row.get("resource_id"): row
                for row in (previous or {}).get("resources") or []
            }
            for row in snapshot.get("resources") or []:
                if (overrides.get(str(row.get("resource_id"))) or {}).get(
                        "map_excluded") and row.get("resource_id") in previous_refs:
                    row["placement"] = previous_refs[row["resource_id"]].get(
                        "placement", row["placement"])
            if (previous and (snapshot.get("epoch_decision") or {}).get("action")
                    == "start_new"):
                self._archive_epoch(root_id, previous)
            # A newer request may already have entered the executor.  The file
            # remains harmless because assemble verifies its revision before use.
            self._save(root_id, snapshot)
            self._save_provider_index(root_id, project(
                snapshot, root, cards, candidates, "ready",
                overrides=overrides,
            ))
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


def current_provider_identities(
        cache_dir: str | Path, active_root_ids: set[str] | None = None) -> set[str]:
    """Return the derived allow-list for the cheap three-minute status sweep."""
    directory = Path(cache_dir) / "task-maps"
    identities: set[str] = set()
    for path in directory.glob("*.providers.json"):
        try:
            value = json.loads(path.read_text())
            if (active_root_ids is not None
                    and str(value.get("root_card_id") or "") not in active_root_ids):
                continue
            identities.update(str(item) for item in value.get("identities") or [] if item)
        except Exception:
            continue
    return identities

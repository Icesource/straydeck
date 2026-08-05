"""DD-057 delivery map: MR dependencies with shared resource attachments.

Resource facts remain owned by Reader/Provider.  This module stores only a
disposable Summary projection, validates it against the current facts and
mechanically derives merge waves.  Summary output can propose a dependency;
only a Provider fact or a revisioned user override can confirm one.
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

# Candidate collection is the one useful mechanical seam in the retired Task
# Map model.  No phase, epoch, generic relation or merge-plan state is imported.
from _task_map import build_candidates as _build_candidates
from _task_map import _candidate_revision as _legacy_candidate_revision
from _task_map import _project_title, _repo_name


SCHEMA_VERSION = 1
PROMPT_VERSION = 2
MAX_PROMPT_CHARS = 96 * 1024
RESOURCE_TYPES = frozenset({
    "MR", "ISSUE", "DOC", "DIFF", "CI", "REPORT", "DEPLOY", "LINK",
})
ATTACHMENT_ROLES = frozenset({
    "requirement", "design_basis", "implementation", "validation",
    "release", "reference",
})
DEPENDENCY_DECISIONS = frozenset({"confirmed", "rejected", "cleared"})
GATE_STATES = {
    "ci": frozenset({"unknown", "running", "passed", "failed", "waived"}),
    "review": frozenset({
        "unknown", "pending", "approved", "changes_requested", "waived",
    }),
    "comments": frozenset({"unknown", "open", "closed", "waived"}),
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value, limit: int = 160) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _json_object(raw: str) -> dict:
    raw = str(raw or "").strip()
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


def build_candidates(root: dict, cards: list[dict],
                     resources_by_card: dict[str, list[dict]]) -> list[dict]:
    """Return facts, coalescing the same repository document across Cards."""
    candidates = _build_candidates(root, cards, resources_by_card)
    grouped: dict[str, dict] = {}
    order: list[str] = []
    strength = {"weak": 0, "medium": 1, "hard": 2}
    for candidate in candidates:
        fact = candidate.get("fact") or {}
        repository_id = str(fact.get("repository_id") or "")
        logical_path = str(fact.get("logical_path") or "")
        if (_map_type(candidate) in {"DOC", "REPORT"}
                and repository_id and logical_path):
            key = f"material:{repository_id}:{logical_path}"
        else:
            key = "resource:" + str(candidate.get("resource_id") or "")
        current = grouped.get(key)
        if current is None:
            current = dict(candidate)
            if key.startswith("material:"):
                raw_id = str(current.get("resource_id") or "")
                current["resource_id"] = (
                    _map_type(current).lower() + "::"
                    + hashlib.sha256(key.encode()).hexdigest()[:20]
                )
                current["alias_ids"] = list(dict.fromkeys(
                    [raw_id] + (current.get("alias_ids") or [])
                ))
            grouped[key] = current
            order.append(key)
            continue
        current["alias_ids"] = list(dict.fromkeys(
            (current.get("alias_ids") or [])
            + [str(candidate.get("resource_id") or "")]
            + (candidate.get("alias_ids") or [])
        ))
        current["evidence_card_ids"] = list(dict.fromkeys(
            (current.get("evidence_card_ids") or [])
            + (candidate.get("evidence_card_ids") or [])
        ))
        current["provenance"] = list(dict.fromkeys(
            (current.get("provenance") or []) + (candidate.get("provenance") or [])
        ))
        owners = {
            str(row.get("id") or ""): row
            for row in (current.get("owner_cards") or [])
            if row.get("id")
        }
        owners.update({
            str(row.get("id") or ""): row
            for row in (candidate.get("owner_cards") or [])
            if row.get("id")
        })
        current["owner_cards"] = list(owners.values())
        if strength.get(candidate.get("evidence_strength"), 0) > strength.get(
                current.get("evidence_strength"), 0):
            current["evidence_strength"] = candidate.get("evidence_strength")
        current["hard_inclusion"] = bool(
            current.get("hard_inclusion") or candidate.get("hard_inclusion"))
        current["structural_fingerprint"] = hashlib.sha256(
            "\0".join(sorted({
                str(current.get("structural_fingerprint") or ""),
                str(candidate.get("structural_fingerprint") or ""),
            })).encode()
        ).hexdigest()[:24]
        if (candidate.get("fact", {}).get("enrichment_state") == "ready"
                and current.get("fact", {}).get("enrichment_state") != "ready"):
            current["fact"] = candidate["fact"]
    return [grouped[key] for key in order]


def candidate_revision(root: dict, cards: list[dict], candidates: list[dict]) -> str:
    """Structural revision deliberately excludes Provider status/gate changes."""
    return _legacy_candidate_revision(root, cards, candidates)


def _map_type(candidate: dict) -> str:
    kind = str(candidate.get("kind") or "").lower()
    fact = candidate.get("fact") or {}
    if kind in {"mr", "pr"}:
        return "MR"
    if kind == "issue":
        return "ISSUE"
    if kind == "doc":
        return "DOC"
    if kind in {"change", "diff", "commits"}:
        return "DIFF"
    if kind in {"ci", "pipeline", "build"}:
        return "CI"
    if kind == "report" or fact.get("category") == "result":
        return "REPORT"
    if kind in {"deploy", "deployment", "cr"}:
        return "DEPLOY"
    return "LINK"


def _stable_delivery_id(title: str, mr_ids: list[str]) -> str:
    raw = title + "\0" + "\0".join(sorted(mr_ids))
    return "delivery::" + hashlib.sha256(raw.encode()).hexdigest()[:12]


def _delivery_id(raw_id: str, title: str, mr_ids: list[str],
                 previous: dict | None, claimed: set[str]) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9:_-]", "-", str(raw_id or ""))[:90]
    previous_deliveries = (previous or {}).get("deliveries") or []
    previous_ids = {str(row.get("id") or "") for row in previous_deliveries}
    if cleaned and cleaned in previous_ids and cleaned not in claimed:
        return cleaned
    current = set(mr_ids)
    matches = sorted(
        (
            (len(current & set(row.get("mr_ids") or [])), str(row.get("id") or ""))
            for row in previous_deliveries
            if str(row.get("id") or "") not in claimed
        ),
        reverse=True,
    )
    if matches and matches[0][0] > 0:
        return matches[0][1]
    base = cleaned or _stable_delivery_id(title, mr_ids)
    if base not in claimed:
        return base
    suffix = 2
    while f"{base}-{suffix}" in claimed:
        suffix += 1
    return f"{base}-{suffix}"


def fallback_snapshot(root: dict, cards: list[dict], candidates: list[dict],
                      revision: str, previous: dict | None = None) -> dict:
    """Bounded truthful fallback: show known MRs, but invent no grouping/order."""
    mr_ids = [
        row["resource_id"] for row in candidates
        if _map_type(row) == "MR" and row.get("hard_inclusion")
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "prompt_version": PROMPT_VERSION,
        "root_card_id": str(root.get("id") or ""),
        "root_generation": root.get("generation"),
        "candidate_revision": revision,
        "generated_at": None,
        "summary": _clean(
            root.get("progress") or root.get("subtitle")
            or f"当前卡片族包含 {len(mr_ids)} 个已知 MR。",
            220,
        ),
        "deliveries": [],
        "unplaced_mr_ids": mr_ids,
        "source": "deterministic",
    }


def validate_snapshot(raw: str, root: dict, cards: list[dict],
                      candidates: list[dict], revision: str, *,
                      previous: dict | None = None) -> dict:
    """Validate Summary structure; every Summary edge remains only proposed."""
    value = _json_object(raw)
    known = {row["resource_id"]: row for row in candidates}
    eligible_mrs = {
        rid for rid, row in known.items()
        if _map_type(row) == "MR" and row.get("hard_inclusion")
    }
    summary = _clean(value.get("summary"), 240)
    if not summary:
        raise ValueError("delivery map needs a summary")

    deliveries = []
    assigned: set[str] = set()
    claimed_ids: set[str] = set()
    for raw_delivery in value.get("deliveries") or []:
        if not isinstance(raw_delivery, dict) or len(deliveries) >= 12:
            continue
        title = _clean(raw_delivery.get("title"), 70)
        delivery_summary = _clean(raw_delivery.get("summary"), 220)
        mr_ids = []
        for raw_id in raw_delivery.get("mr_ids") or []:
            resource_id = str(raw_id or "")
            if (resource_id in eligible_mrs and resource_id not in assigned
                    and resource_id not in mr_ids):
                mr_ids.append(resource_id)
        if not title or not delivery_summary or not mr_ids:
            continue
        delivery_id = _delivery_id(
            str(raw_delivery.get("id") or ""), title, mr_ids,
            previous, claimed_ids,
        )
        claimed_ids.add(delivery_id)
        assigned.update(mr_ids)

        edges = []
        seen_edges = set()
        for raw_edge in raw_delivery.get("dependency_edges") or []:
            if not isinstance(raw_edge, dict) or len(edges) >= 80:
                continue
            dependent = str(raw_edge.get("dependent") or "")
            prerequisite = str(raw_edge.get("prerequisite") or "")
            key = (dependent, prerequisite)
            if (dependent not in mr_ids or prerequisite not in mr_ids
                    or dependent == prerequisite or key in seen_edges):
                continue
            evidence_ids = [
                str(resource_id) for resource_id in
                (raw_edge.get("evidence_resource_ids") or [])
                if str(resource_id) in known
            ][:12]
            edges.append({
                "dependent": dependent,
                "prerequisite": prerequisite,
                "state": "proposed",
                "reason": _clean(raw_edge.get("reason"), 200)
                or "Summary 根据当前任务上下文提出。",
                "evidence_resource_ids": list(dict.fromkeys(evidence_ids)),
            })
            seen_edges.add(key)

        attachments = []
        seen_attachments = set()
        for raw_attachment in raw_delivery.get("attachments") or []:
            if not isinstance(raw_attachment, dict) or len(attachments) >= 120:
                continue
            resource_id = str(raw_attachment.get("resource_id") or "")
            role = str(raw_attachment.get("role") or "reference")
            if (resource_id not in known or _map_type(known[resource_id]) == "MR"
                    or resource_id in seen_attachments
                    or role not in ATTACHMENT_ROLES):
                continue
            raw_scope = raw_attachment.get("scope") or {}
            scope_kind = str(raw_scope.get("kind") or "")
            if scope_kind == "delivery":
                scope = {"kind": "delivery"}
            elif scope_kind == "mrs":
                scoped_mrs = [
                    str(resource_id) for resource_id in raw_scope.get("mr_ids") or []
                    if str(resource_id) in mr_ids
                ]
                scoped_mrs = list(dict.fromkeys(scoped_mrs))
                if not scoped_mrs:
                    continue
                scope = {"kind": "mrs", "mr_ids": scoped_mrs}
            else:
                continue
            attachments.append({
                "resource_id": resource_id, "role": role, "scope": scope,
                "note": _clean(raw_attachment.get("note"), 180),
            })
            seen_attachments.add(resource_id)

        deliveries.append({
            "id": delivery_id, "title": title, "summary": delivery_summary,
            "mr_ids": mr_ids,
            "dependency_coverage": (
                "confirmed"
                if raw_delivery.get("dependency_coverage") == "confirmed"
                else "partial"
            ),
            "dependency_edges": edges,
            "attachments": attachments,
        })

    unplaced = []
    for raw_id in value.get("unplaced_mr_ids") or []:
        resource_id = str(raw_id or "")
        if resource_id in eligible_mrs and resource_id not in assigned:
            unplaced.append(resource_id)
    unplaced.extend(sorted(eligible_mrs - assigned - set(unplaced)))
    return {
        "schema_version": SCHEMA_VERSION,
        "prompt_version": PROMPT_VERSION,
        "root_card_id": str(root.get("id") or ""),
        "root_generation": root.get("generation"),
        "candidate_revision": revision,
        "generated_at": _utc_now(),
        "summary": summary,
        "deliveries": deliveries,
        "unplaced_mr_ids": unplaced,
        "source": "ai",
    }


def topological_waves(mr_ids: list[str], edges: list[dict]) -> list[list[str]]:
    """Derive stable parallel waves from confirmed direct dependencies."""
    order = {resource_id: index for index, resource_id in enumerate(mr_ids)}
    prerequisites = {resource_id: set() for resource_id in mr_ids}
    dependents = {resource_id: set() for resource_id in mr_ids}
    for edge in edges:
        dependent = str(edge.get("dependent") or "")
        prerequisite = str(edge.get("prerequisite") or "")
        if dependent not in order or prerequisite not in order or dependent == prerequisite:
            raise ValueError("dependency endpoint is outside delivery")
        prerequisites[dependent].add(prerequisite)
        dependents[prerequisite].add(dependent)
    remaining = set(mr_ids)
    waves = []
    while remaining:
        wave = sorted(
            (resource_id for resource_id in remaining
             if not (prerequisites[resource_id] & remaining)),
            key=order.get,
        )
        if not wave:
            raise ValueError("dependency cycle")
        waves.append(wave)
        remaining.difference_update(wave)
    return waves


def _gate(resource: dict, key: str) -> dict:
    gates = resource.get("gates") if isinstance(resource.get("gates"), dict) else {}
    raw = gates.get(key) if isinstance(gates.get(key), dict) else {}
    state = str(raw.get("state") or "unknown")
    if state not in GATE_STATES[key]:
        state = "unknown"
    result = {"state": state}
    if raw.get("summary") not in (None, ""):
        result["summary"] = _clean(raw.get("summary"), 80)
    for field in ("resolved", "total"):
        try:
            number = int(raw.get(field))
        except (TypeError, ValueError):
            continue
        if number >= 0:
            result[field] = number
    if raw.get("url"):
        result["url"] = str(raw["url"])
    if raw.get("updated_at"):
        result["updated_at"] = str(raw["updated_at"])
    return result


def _own_gate_ready(gates: dict[str, dict]) -> bool | None:
    states = {key: row["state"] for key, row in gates.items()}
    if "unknown" in states.values():
        return None
    return (
        states["ci"] in {"passed", "waived"}
        and states["review"] in {"approved", "waived"}
        and states["comments"] in {"closed", "waived"}
    )


def _is_merged(resource: dict) -> bool:
    value = str(resource.get("status") or "").lower()
    return "merged" in value or "已合并" in value


def _tone(resource: dict, gates: dict[str, dict]) -> str:
    if _is_merged(resource):
        return "ok"
    states = {row["state"] for row in gates.values()}
    if states & {"failed", "changes_requested"}:
        return "bad"
    if states & {"running", "pending", "open"} or resource.get("status"):
        return "warn"
    return "muted"


def _resource_row(candidate: dict) -> dict:
    fact = dict(candidate.get("fact") or {})
    row = {
        "id": candidate["resource_id"],
        "alias_ids": list(candidate.get("alias_ids") or []),
        "owner_card_ids": list(candidate.get("evidence_card_ids") or []),
        "type": _map_type(candidate),
        "title": _project_title(candidate),
        "status": str(fact.get("status") or ""),
        "repo": _repo_name(fact),
        "ref": str(fact.get("ref_id") or ""),
        "url": str(fact.get("url") or ""),
        "locator": str(fact.get("locator") or fact.get("subtitle") or ""),
        "provider_identity": str(fact.get("provider_identity") or ""),
        "reader_resource_id": str(fact.get("id") or ""),
    }
    if isinstance(fact.get("document"), dict):
        row["document"] = fact["document"]
    row["open_target"] = resolve_open_target({
        **fact, "id": candidate["resource_id"],
        "reader_resource_id": str(fact.get("id") or ""),
    })
    return row


def _identity_index(candidates: list[dict]) -> dict[str, str]:
    out = {}
    for candidate in candidates:
        resource_id = candidate["resource_id"]
        out[resource_id] = resource_id
        for alias in candidate.get("alias_ids") or []:
            out[str(alias)] = resource_id
        identity = str((candidate.get("fact") or {}).get("provider_identity") or "")
        if identity:
            out[identity] = resource_id
    return out


def _provider_edges(delivery: dict, candidates_by_id: dict[str, dict],
                    identities: dict[str, str]) -> list[dict]:
    mr_ids = set(delivery.get("mr_ids") or [])
    edges = []
    seen = set()
    for dependent in delivery.get("mr_ids") or []:
        fact = (candidates_by_id.get(dependent) or {}).get("fact") or {}
        raw_relations = fact.get("dependency_relations") or []
        for raw in raw_relations:
            if not isinstance(raw, dict):
                continue
            if str(raw.get("state") or "") != "confirmed":
                continue
            raw_prerequisite = (
                raw.get("prerequisite_resource_id")
                or raw.get("prerequisite_id")
                or raw.get("provider_identity")
            )
            prerequisite = identities.get(str(raw_prerequisite or ""), "")
            key = (dependent, prerequisite)
            if prerequisite not in mr_ids or prerequisite == dependent or key in seen:
                continue
            edges.append({
                "dependent": dependent, "prerequisite": prerequisite,
                "state": "confirmed", "authority": "provider",
                "reason": _clean(raw.get("reason"), 200)
                or "代码平台提供了明确依赖关系。",
                "evidence_resource_ids": [],
            })
            seen.add(key)
    return edges


def _resolved_edges(delivery: dict, candidates_by_id: dict[str, dict],
                    identities: dict[str, str], dependency_overrides: list[dict]) -> list[dict]:
    edges = [dict(edge, authority="summary")
             for edge in delivery.get("dependency_edges") or []]
    by_key = {(edge["dependent"], edge["prerequisite"]): edge for edge in edges}
    provider = _provider_edges(delivery, candidates_by_id, identities)
    for edge in provider:
        by_key[(edge["dependent"], edge["prerequisite"])] = edge
    mr_ids = set(delivery.get("mr_ids") or [])
    for override in dependency_overrides:
        dependent = identities.get(str(override.get("dependent_resource_id") or ""), "")
        prerequisite = identities.get(
            str(override.get("prerequisite_resource_id") or ""), "")
        decision = str(override.get("decision") or "")
        if (dependent not in mr_ids or prerequisite not in mr_ids
                or dependent == prerequisite or decision not in DEPENDENCY_DECISIONS):
            continue
        key = (dependent, prerequisite)
        if decision == "rejected":
            by_key.pop(key, None)
        elif decision == "confirmed":
            previous = by_key.get(key) or {}
            by_key[key] = {
                "dependent": dependent, "prerequisite": prerequisite,
                "state": "confirmed", "authority": "user",
                "reason": _clean(override.get("reason"), 200)
                or previous.get("reason") or "用户确认了这条合并依赖。",
                "evidence_resource_ids": previous.get("evidence_resource_ids") or [],
            }
        # cleared deliberately restores the Summary/Provider projection.
    edge_order = {mr_id: index for index, mr_id in enumerate(delivery.get("mr_ids") or [])}
    return sorted(by_key.values(), key=lambda edge: (
        edge_order.get(edge["prerequisite"], 999),
        edge_order.get(edge["dependent"], 999),
    ))


def project(snapshot: dict, root: dict, cards: list[dict], candidates: list[dict],
            state: str, error: str = "", *,
            resource_overrides: dict[str, dict] | None = None,
            dependency_overrides: list[dict] | None = None) -> dict:
    resource_overrides = resource_overrides or {}
    dependency_overrides = dependency_overrides or []
    candidate_by_id = {row["resource_id"]: row for row in candidates}
    identities = _identity_index(candidates)
    excluded = {
        identities.get(str(resource_id), str(resource_id))
        for resource_id, override in resource_overrides.items()
        if override.get("map_excluded")
    }
    pinned = {
        identities.get(str(resource_id), str(resource_id))
        for resource_id, override in resource_overrides.items()
        if override.get("pinned")
    }
    referenced = set(snapshot.get("unplaced_mr_ids") or []) | pinned
    for delivery in snapshot.get("deliveries") or []:
        referenced.update(delivery.get("mr_ids") or [])
        referenced.update(
            str(row.get("resource_id") or "")
            for row in delivery.get("attachments") or []
        )
    resources = []
    for candidate in candidates:
        resource_id = candidate["resource_id"]
        if resource_id in excluded or resource_id not in referenced:
            continue
        row = _resource_row(candidate)
        row["pinned"] = resource_id in pinned
        resources.append(row)
    resource_by_id = {row["id"]: row for row in resources}

    projected_deliveries = []
    used_mrs = set()
    for delivery in snapshot.get("deliveries") or []:
        mr_ids = [
            resource_id for resource_id in delivery.get("mr_ids") or []
            if resource_id in resource_by_id and resource_by_id[resource_id]["type"] == "MR"
        ]
        if not mr_ids:
            continue
        projected_base = dict(delivery, mr_ids=mr_ids)
        edges = _resolved_edges(
            projected_base, candidate_by_id, identities, dependency_overrides,
        )
        confirmed_edges = [edge for edge in edges if edge.get("state") == "confirmed"]
        waves = topological_waves(mr_ids, confirmed_edges)
        all_suggestions_confirmed = all(
            edge.get("state") == "confirmed" for edge in edges
        )
        coverage = (
            "confirmed"
            if delivery.get("dependency_coverage") == "confirmed"
            and all_suggestions_confirmed
            else "partial"
        )
        attachments = [
            attachment for attachment in delivery.get("attachments") or []
            if attachment.get("resource_id") in resource_by_id
        ]
        # Summary owns attachment scope.  When it explicitly attaches one
        # document to MRs, their real MR URLs become review occurrences.  This
        # is a safe remote fallback (the MR remains an audit URL) while an
        # exact file anchor/canonical locator can still be supplied by Provider.
        for attachment in attachments:
            resource = resource_by_id.get(str(attachment.get("resource_id") or ""))
            scope = attachment.get("scope") or {}
            if (not resource or resource.get("type") != "DOC"
                    or scope.get("kind") != "mrs"):
                continue
            document = dict(resource.get("document") or {})
            occurrences = [
                dict(row) for row in document.get("occurrences") or []
                if isinstance(row, dict)
            ]
            known_occurrences = {
                str(row.get("mr_id") or "") for row in occurrences
            }
            for mr_id in scope.get("mr_ids") or []:
                if mr_id in known_occurrences or mr_id not in candidate_by_id:
                    continue
                mr_resource = resource_by_id.get(mr_id) or {}
                if not mr_resource.get("url"):
                    continue
                occurrences.append({
                    "mr_id": mr_id,
                    "review_url": mr_resource["url"],
                    "state": "merged" if _is_merged(
                        candidate_by_id[mr_id]["fact"]) else "open",
                    "precision": "mr",
                })
            if occurrences:
                document["occurrences"] = occurrences
                resource["document"] = document
                resource["open_target"] = resolve_open_target(resource)
        mr_rows = []
        for resource_id in mr_ids:
            resource = resource_by_id[resource_id]
            fact = candidate_by_id[resource_id]["fact"]
            gates = {key: _gate(fact, key) for key in ("ci", "review", "comments")}
            prerequisites = [
                edge["prerequisite"] for edge in confirmed_edges
                if edge["dependent"] == resource_id
            ]
            waiting_for = [
                prerequisite for prerequisite in prerequisites
                if not _is_merged(candidate_by_id[prerequisite]["fact"])
            ]
            resource_ids = []
            for attachment in attachments:
                scope = attachment.get("scope") or {}
                if (scope.get("kind") == "delivery"
                        or resource_id in (scope.get("mr_ids") or [])):
                    resource_ids.append(str(attachment["resource_id"]))
            own_ready = _own_gate_ready(gates)
            mr_rows.append({
                **resource,
                "merged": _is_merged(fact),
                "tone": _tone(fact, gates),
                "gates": gates,
                "own_gate_ready": own_ready,
                "prerequisites": prerequisites,
                "waiting_for": waiting_for,
                "mergeable_now": bool(own_ready is True and not waiting_for),
                "resource_ids": resource_ids,
            })
        projected_deliveries.append({
            "id": str(delivery.get("id") or ""),
            "title": str(delivery.get("title") or ""),
            "summary": str(delivery.get("summary") or ""),
            "coverage": coverage,
            "mrs": mr_rows,
            "edges": edges,
            "waves": waves,
            "attachments": attachments,
        })
        used_mrs.update(mr_ids)

    unplaced = []
    for resource_id in snapshot.get("unplaced_mr_ids") or []:
        if (resource_id in used_mrs or resource_id not in resource_by_id
                or resource_by_id[resource_id]["type"] != "MR"):
            continue
        fact = candidate_by_id[resource_id]["fact"]
        gates = {key: _gate(fact, key) for key in ("ci", "review", "comments")}
        unplaced.append({
            **resource_by_id[resource_id], "merged": _is_merged(fact),
            "tone": _tone(fact, gates), "gates": gates,
        })
    unplaced_ids = {row["id"] for row in unplaced}
    for resource_id in sorted(pinned - used_mrs - unplaced_ids):
        resource = resource_by_id.get(resource_id)
        if not resource or resource["type"] != "MR":
            continue
        fact = candidate_by_id[resource_id]["fact"]
        gates = {key: _gate(fact, key) for key in ("ci", "review", "comments")}
        unplaced.append({
            **resource, "merged": _is_merged(fact),
            "tone": _tone(fact, gates), "gates": gates,
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "root_card_id": str(root.get("id") or ""),
        "map_state": state,
        "map_error": error,
        "summary": str(snapshot.get("summary") or ""),
        "cards": [{
            "id": str(card.get("id") or ""),
            "name": _clean(card.get("name"), 70),
            "parent_id": card.get("parent_id"),
        } for card in cards],
        "generated_at": snapshot.get("generated_at"),
        "candidate_revision": snapshot.get("candidate_revision"),
        "deliveries": projected_deliveries,
        "resources": resources,
        "unplaced_mrs": unplaced,
        "kept_resource_ids": sorted(pinned & set(resource_by_id)),
        "diagnostics": {
            "candidate_count": len(candidates),
            "delivery_count": len(projected_deliveries),
            "mr_count": sum(len(row["mrs"]) for row in projected_deliveries),
            "unplaced_count": len(unplaced),
        },
    }


def resolve_open_target(resource: dict, mr_context: str = "") -> dict:
    """Resolve a current URL without making the document identity URL-shaped."""
    document = resource.get("document") if isinstance(resource.get("document"), dict) else None
    if not document:
        if resource.get("url"):
            return {"state": "ready", "kind": "remote", "url": str(resource["url"])}
        if resource.get("id"):
            return {"state": "ready", "kind": "reader",
                    "resource_id": str(
                        resource.get("reader_resource_id") or resource["id"])}
        return {"state": "error", "error": "resource has no open target"}
    occurrences = [
        row for row in document.get("occurrences") or [] if isinstance(row, dict)
    ]
    if mr_context:
        occurrence = next(
            (row for row in occurrences if str(row.get("mr_id") or "") == mr_context),
            None,
        )
        if occurrence and occurrence.get("review_url"):
            target = {"state": "ready", "kind": "review",
                      "url": str(occurrence["review_url"])}
            if occurrence.get("precision"):
                target["precision"] = str(occurrence["precision"])
            return target
    canonical = document.get("canonical_locator") or document.get("canonical") or {}
    if canonical.get("state") == "available" and canonical.get("url"):
        return {"state": "ready", "kind": "canonical",
                "url": str(canonical["url"])}
    active = [row for row in occurrences if row.get("state") == "open"]
    if len(active) == 1 and active[0].get("review_url"):
        target = {"state": "ready", "kind": "review",
                  "url": str(active[0]["review_url"])}
        if active[0].get("precision"):
            target["precision"] = str(active[0]["precision"])
        return target
    if len(active) > 1:
        return {"state": "choose", "kind": "document_occurrence",
                "options": [row for row in active if row.get("review_url")]}
    immutable = next(
        (row.get("immutable_url") for row in occurrences
         if row.get("immutable_url")), None,
    )
    if immutable:
        return {"state": "ready", "kind": "immutable", "url": str(immutable)}
    archived = [row for row in occurrences if row.get("review_url")]
    if len(archived) == 1:
        target = {"state": "ready", "kind": "review_archive",
                  "url": str(archived[0]["review_url"])}
        if archived[0].get("precision"):
            target["precision"] = str(archived[0]["precision"])
        return target
    if len(archived) > 1:
        return {"state": "choose", "kind": "document_occurrence",
                "options": archived}
    if resource.get("id"):
        return {"state": "ready", "kind": "reader",
                "resource_id": str(
                    resource.get("reader_resource_id") or resource["id"])}
    return {"state": "error", "error": "document target is unavailable"}


class DeliveryMapService:
    def __init__(self, cache_dir: str | Path, *, enabled: bool = True,
                 runner: Callable | None = None, worker_factory: Callable | None = None):
        self.cache_dir = Path(cache_dir) / "delivery-maps"
        self.enabled = enabled
        self._runner = runner
        self._worker_factory = worker_factory
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        self._errors: dict[str, str] = {}
        self._attempts: dict[str, int] = {}
        self._retry_after: dict[str, float] = {}
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="delivery-map-ai")

    @staticmethod
    def _key(root_id: str) -> str:
        return hashlib.sha256(root_id.encode()).hexdigest()[:32]

    def _path(self, root_id: str) -> Path:
        return self.cache_dir / f"{self._key(root_id)}.json"

    def _provider_path(self, root_id: str) -> Path:
        return self.cache_dir / f"{self._key(root_id)}.providers.json"

    def _load(self, root_id: str) -> dict | None:
        try:
            value = json.loads(self._path(root_id).read_text())
            return value if isinstance(value, dict) else None
        except Exception:
            return None

    def _save(self, root_id: str, snapshot: dict) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        target = self._path(root_id)
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2))
        os.replace(temporary, target)

    def _save_provider_index(self, root_id: str, candidates: list[dict]) -> None:
        identities = sorted({
            str((row.get("fact") or {}).get("provider_identity"))
            for row in candidates
            if _map_type(row) == "MR"
            and (row.get("fact") or {}).get("provider_identity")
            and not _is_merged(row.get("fact") or {})
        })
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        target = self._provider_path(root_id)
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps({
            "root_card_id": root_id, "updated_at": _utc_now(),
            "identities": identities,
        }, ensure_ascii=False, indent=2))
        os.replace(temporary, target)

    @staticmethod
    def _ordered_family(root: dict, cards: list[dict]) -> list[dict]:
        return [root] + [
            card for card in cards if card.get("id") != root.get("id")
        ]

    def assemble(self, root: dict, cards: list[dict],
                 resources_by_card: dict[str, list[dict]], *,
                 resource_overrides: dict[str, dict] | None = None,
                 dependency_overrides: list[dict] | None = None) -> dict:
        cards = self._ordered_family(root, list(cards))
        candidates = build_candidates(root, cards, resources_by_card)
        revision = candidate_revision(root, cards, candidates)
        root_id = str(root.get("id") or "")
        cached = self._load(root_id)
        usable = bool(
            cached and cached.get("schema_version") == SCHEMA_VERSION
            and cached.get("prompt_version") == PROMPT_VERSION
            and cached.get("root_generation") == root.get("generation")
        )
        fresh = bool(usable and cached.get("candidate_revision") == revision)
        with self._lock:
            pending = root_id in self._pending
            error = self._errors.get(root_id, "")
        snapshot = cached if usable else fallback_snapshot(
            root, cards, candidates, revision, cached if usable else None)
        state = (
            "ready" if fresh else "updating" if usable and pending
            else "building" if pending else "stale" if usable else "deterministic"
        )
        self._save_provider_index(root_id, candidates)
        return project(
            snapshot, root, cards, candidates, state, error,
            resource_overrides=resource_overrides,
            dependency_overrides=dependency_overrides,
        )

    @staticmethod
    def _prompt_payload(root: dict, cards: list[dict], candidates: list[dict], *,
                        previous: dict | None = None) -> dict:
        return {
            "root_card": {
                "id": root.get("id"), "name": root.get("name"),
                "progress": root.get("progress") or root.get("subtitle") or "",
            },
            "cards": [{
                "id": card.get("id"), "name": card.get("name"),
                "parent_id": card.get("parent_id"),
                "progress": card.get("progress") or card.get("subtitle") or "",
            } for card in cards],
            "candidates": [{
                "resource_id": row["resource_id"],
                "type": _map_type(row),
                "title": row["fact"].get("title") or row["fact"].get("raw_title"),
                "summary": row["fact"].get("summary") or "",
                "locator": row["fact"].get("locator") or row["fact"].get("subtitle"),
                "repo": _repo_name(row["fact"]),
                "ref_id": row["fact"].get("ref_id") or "",
                "evidence_strength": row["evidence_strength"],
                "hard_inclusion": row["hard_inclusion"],
                "evidence_card_ids": row["evidence_card_ids"],
                "provenance": row["provenance"],
            } for row in candidates],
            "previous_snapshot": previous if (
                previous and previous.get("schema_version") == SCHEMA_VERSION
            ) else None,
        }

    def _prompt(self, root: dict, cards: list[dict], candidates: list[dict], *,
                previous: dict | None = None) -> str:
        prompt_file = (
            Path(__file__).resolve().parent.parent
            / "prompts" / "build-delivery-map.md"
        )
        instructions = prompt_file.read_text(encoding="utf-8")
        payload = self._prompt_payload(
            root, cards, candidates, previous=previous)
        encoded = json.dumps(payload, ensure_ascii=False)
        if len(instructions) + len(encoded) > MAX_PROMPT_CHARS:
            for row in payload["candidates"]:
                row["summary"] = _clean(row.get("summary"), 80)
            encoded = json.dumps(payload, ensure_ascii=False)
        return (
            instructions + "\n\n<delivery-map-input>\n" + encoded
            + "\n</delivery-map-input>\n"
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
            agent, prompt, timeout=150, budget="0.30")
        try:
            from _cost_log import log_cost
            log_cost(
                layer="delivery-map", envelope=envelope, duration_s=duration,
                session_id=(root.get("sessions") or [None])[-1],
                model=agent.worker_model(), ok=rc == 0,
            )
        except Exception:
            pass
        return text, rc

    def refresh(self, root: dict, cards: list[dict],
                resources_by_card: dict[str, list[dict]], **_kwargs) -> bool | None:
        if not self.enabled:
            return False
        cards = self._ordered_family(root, list(cards))
        candidates = build_candidates(root, cards, resources_by_card)
        if not candidates:
            return None
        revision = candidate_revision(root, cards, candidates)
        root_id = str(root.get("id") or "")
        previous = self._load(root_id)
        with self._lock:
            if (root_id in self._pending
                    or time.time() < self._retry_after.get(root_id, 0)):
                return False
            self._pending.add(root_id)
            self._errors.pop(root_id, None)
        self._save_provider_index(root_id, candidates)
        self._executor.submit(
            self._run, root_id, dict(root), [dict(card) for card in cards],
            candidates, revision, previous,
        )
        return True

    def _run(self, root_id: str, root: dict, cards: list[dict],
             candidates: list[dict], revision: str, previous: dict | None) -> None:
        error = ""
        try:
            raw, rc = self._call_worker(
                root, self._prompt(root, cards, candidates, previous=previous))
            if rc != 0:
                raise RuntimeError(str(raw or f"worker exited {rc}")[:300])
            snapshot = validate_snapshot(
                str(raw or ""), root, cards, candidates, revision,
                previous=previous,
            )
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


def current_provider_identities(
        cache_dir: str | Path, active_root_ids: set[str] | None = None) -> set[str]:
    directory = Path(cache_dir) / "delivery-maps"
    identities: set[str] = set()
    for path in directory.glob("*.providers.json"):
        try:
            value = json.loads(path.read_text())
            if (active_root_ids is not None
                    and str(value.get("root_card_id") or "") not in active_root_ids):
                continue
            identities.update(
                str(item) for item in value.get("identities") or [] if item)
        except Exception:
            continue
    return identities

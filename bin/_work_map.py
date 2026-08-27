"""DD-060 global Work Map derived projection.

Card identity, hierarchy and lifecycle stay in DD-059's SQLite control plane.
This module receives the already joined board projection, builds one bounded
family-level AI input, validates the complete candidate, then atomically saves
one disposable snapshot.  The previous successful snapshot is the only memory
in the first implementation: it keeps labels, goals and order stable without
introducing a second state machine or a hidden long-running conversation.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
import uuid
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable


SCHEMA_VERSION = 1
PROMPT_VERSION = 5
MAX_PROMPT_CHARS = 96 * 1024
DIAGNOSIS_KINDS = frozenset({
    "advancing", "blocked", "awaiting_decision", "quiet", "wrapping_up",
    "uncertain",
})
PHASES = frozenset({
    "exploration", "review", "development", "testing", "release",
    "diagnosis", "maintenance", "wrapping_up", "uncertain",
})
RELATION_TYPES = frozenset({
    "depends_on", "blocks", "validates", "continues", "overlaps",
})


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _json_object(raw: str) -> dict:
    value = str(raw or "").strip()
    if value.startswith("```"):
        value = re.sub(r"^```(?:json)?\s*|\s*```$", "", value, flags=re.I)
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", value)
        if not match:
            raise ValueError("worker returned no JSON object")
        parsed = json.loads(match.group(0))
    if not isinstance(parsed, dict):
        raise ValueError("worker result must be a JSON object")
    return parsed


def _revision_digest(projects: list[dict]) -> str:
    """Digest semantic facts, but not volatile Workbench navigation.

    DD-059's ``card_revision`` protects identity/lifecycle freshness, while a
    summary or resource can change without a lifecycle command.  Hash both.
    Opening another tab during a long AI call is merely engagement evidence
    and must not make an otherwise valid result stale.
    """
    facts = []
    for project in projects:
        families = []
        for family in project["families"]:
            cards = []
            for card in family["cards"]:
                cards.append({
                    key: value for key, value in card.items()
                    if key not in {"in_workbench", "is_current"}
                })
            families.append({"family_id": family["family_id"], "cards": cards})
        facts.append({"project_key": project["project_key"], "families": families})
    encoded = json.dumps(facts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _topology_digest(projects: list[dict]) -> str:
    """Digest only the Card identities and their project/family ownership.

    A Work Map run is deliberately slow and low frequency.  Progress and
    lifecycle facts may advance while it is running without making the
    resulting organization unsafe: the next cooldown pass will converge that
    copy.  Identity, parentage or project movement cannot be tolerated because
    they could attach a valid AI phrase to the wrong Card family.
    """
    topology = [{
        "project_key": project["project_key"],
        "families": [{
            "family_id": family["family_id"],
            "cards": [{
                "card_id": card["card_id"],
                "parent_card_id": card.get("parent_card_id"),
            } for card in family["cards"]],
        } for family in project["families"]],
    } for project in projects]
    encoded = json.dumps(topology, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _structure_prompt_input(source: dict) -> dict:
    """Facts allowed to decide durable workline membership and naming."""
    projects = []
    for project in source.get("projects") or []:
        families = []
        for family in project.get("families") or []:
            cards = []
            for card in family.get("cards") or []:
                cards.append({
                    key: card.get(key) for key in (
                        "card_id", "parent_card_id", "name", "historical_delivery",
                        "work_state", "intent", "resources",
                    )
                })
            families.append({"family_id": family.get("family_id"), "cards": cards})
        projects.append({"project_key": project.get("project_key"), "families": families})
    return {
        "schema_version": source.get("schema_version"),
        "projects": projects,
        "previous_snapshot": source.get("previous_snapshot"),
    }


def _phase_prompt_input(source: dict) -> dict:
    """Fast-changing facts allowed to decide phase, copy and attention order."""
    projects = []
    for project in source.get("projects") or []:
        families = []
        for family in project.get("families") or []:
            cards = []
            for card in family.get("cards") or []:
                cards.append({
                    key: card.get(key) for key in (
                        "card_id", "parent_card_id", "work_state", "agent_activity",
                        "activity_reason", "progress", "next_step", "blockers",
                        "last_activity_at", "in_workbench", "is_current",
                    )
                })
            families.append({"family_id": family.get("family_id"), "cards": cards})
        projects.append({"project_key": project.get("project_key"), "families": families})
    return {
        "schema_version": source.get("schema_version"),
        "active_card_id": source.get("active_card_id"),
        "projects": projects,
    }


def build_input(mindmap: dict | None, *, workbench: dict | None = None,
                previous: dict | None = None) -> dict:
    """Build deterministic family facts from the canonical /api/data model."""
    workbench = workbench if isinstance(workbench, dict) else {}
    active_card_id = str(workbench.get("active_card_id") or "") or None
    open_card_ids = {
        str(card_id) for card_id in workbench.get("open_card_ids") or [] if card_id
    }
    projects = []
    seen_cards: set[str] = set()
    for workspace in (mindmap or {}).get("workspaces") or []:
        project_key = _clean(workspace.get("name"), 160)
        if not project_key:
            continue
        raw_cards = [card for card in workspace.get("initiatives") or []
                     if isinstance(card, dict) and card.get("id")
                     and not card.get("deleted_at")
                     and card.get("work_state") != "archived"]
        # Never promote an orphaned child into a new family.  A missing or
        # archived parent is a fact-quality issue, not permission for the AI
        # layer to reinterpret Card hierarchy.
        roots = [card for card in raw_cards if not card.get("parent_id")]
        families = []
        for root in roots:
            root_id = str(root["id"])
            cards = []
            queue = [root]
            family_seen = set()
            while queue:
                card = queue.pop(0)
                card_id = str(card["id"])
                if card_id in family_seen or card_id in seen_cards:
                    continue
                family_seen.add(card_id)
                seen_cards.add(card_id)
                resources = []
                for artifact in (card.get("artifacts") or [])[:8]:
                    if not isinstance(artifact, dict):
                        continue
                    resource = {
                        "resource_id": _clean(
                            artifact.get("resource_id") or artifact.get("id"), 180),
                        "type": _clean(
                            artifact.get("canonical_type") or artifact.get("type"), 50),
                        "title": _clean(artifact.get("title") or artifact.get("name"), 180),
                        "status": _clean(artifact.get("status"), 80),
                        "summary": _clean(
                            artifact.get("summary") or artifact.get("description"), 240),
                    }
                    if any(resource.values()):
                        resources.append(resource)
                cards.append({
                    "card_id": card_id,
                    "parent_card_id": str(card.get("parent_id") or "") or None,
                    "name": _clean(card.get("name"), 100),
                    "card_revision": int(card.get("card_revision") or 0),
                    # DD-019 sealed rows are frozen historical delivery
                    # records, not current Card work. Preserve that fact so
                    # the organizer cannot mistake several completed artifacts
                    # for an active workline called "delivery evidence".
                    "historical_delivery": bool(card.get("sealed")),
                    "work_state": str(card.get("work_state") or (
                        "historical" if card.get("sealed") else "active")),
                    "agent_activity": str(card.get("agent_activity") or "") or None,
                    "activity_reason": _clean(card.get("activity_reason"), 180),
                    # Workline membership reads the slower intent; phase and
                    # scan copy read the latest progress checkpoint.
                    "intent": _clean(
                        card.get("summary") or card.get("subtitle"), 320),
                    "progress": _clean(
                        card.get("progress") or card.get("summary")
                        or card.get("subtitle"), 420),
                    "next_step": _clean(card.get("next_step"), 220),
                    "blockers": [_clean(item, 180) for item in
                                 (card.get("blockers") or [])[:4] if _clean(item, 180)],
                    "resources": resources,
                    "last_activity_at": str(card.get("last_activity_at") or ""),
                    "in_workbench": card_id in open_card_ids,
                    "is_current": card_id == active_card_id,
                })
                queue.extend(child for child in raw_cards
                             if str(child.get("parent_id") or "") == card_id)
            if cards:
                families.append({"family_id": root_id, "cards": cards})
        if families:
            projects.append({"project_key": project_key, "families": families})
    result = {
        "schema_version": SCHEMA_VERSION,
        "generated_from": "canonical-card-projection",
        "active_card_id": active_card_id,
        "projects": projects,
        # Ordinary runs see the last accepted spatial memory. A prompt upgrade
        # is an explicit semantic rebuild: feeding the obsolete structure back
        # to the model would anchor it to the mistake the new prompt is meant
        # to repair. The caller still supplies ``previous`` to normalization
        # and validation for identity fallback and safe rollback.
        "previous_snapshot": previous if (
            isinstance(previous, dict)
            and previous.get("schema_version") == SCHEMA_VERSION
            and int(previous.get("prompt_version") or 0) == PROMPT_VERSION
        ) else None,
    }
    result["input_digest"] = _revision_digest(projects)
    result["topology_digest"] = _topology_digest(projects)
    return result


def without_project_memory(previous: dict | None,
                           project_keys: set[str] | list[str] | tuple[str, ...]) -> dict | None:
    """Remove only selected projects from the AI continuity snapshot.

    A user-requested full regroup must let the model reconsider that project's
    partition immediately while preserving every other project's stable names,
    ordering and memory.  Scrub all target-family hints, not just ``projects``,
    so the old grouping cannot leak back through ordering or relations.
    """
    if not isinstance(previous, dict):
        return previous
    keys = {str(value or "").strip() for value in project_keys if str(value or "").strip()}
    if not keys:
        return previous
    result = deepcopy(previous)
    removed_family_ids: set[str] = set()
    for project in result.get("projects") or []:
        if str(project.get("project_key") or "") not in keys:
            continue
        removed_family_ids.update(
            str(member.get("family_id") or "")
            for goal in project.get("goals") or []
            for member in goal.get("members") or []
            if member.get("family_id")
        )
        removed_family_ids.update(
            str(value) for value in project.get("independent_family_ids") or []
            if value
        )
    prior_ordering = (result.get("ordering") or {}).get(
        "family_ids_by_project") or {}
    for key in keys:
        removed_family_ids.update(
            str(value) for value in prior_ordering.get(key) or [] if value)
    result["projects"] = [
        project for project in result.get("projects") or []
        if str(project.get("project_key") or "") not in keys
    ]
    result["family_assessments"] = [
        item for item in result.get("family_assessments") or []
        if str(item.get("family_id") or "") not in removed_family_ids
    ]
    result["relations"] = [
        item for item in result.get("relations") or []
        if (str(item.get("from_family_id") or "") not in removed_family_ids
            and str(item.get("to_family_id") or "") not in removed_family_ids)
    ]
    proposals = dict(result.get("structure_proposals") or {})
    for key in keys:
        proposals.pop(key, None)
    if proposals:
        result["structure_proposals"] = proposals
    else:
        result.pop("structure_proposals", None)
    ordering = dict(result.get("ordering") or {})
    families_by_project = dict(ordering.get("family_ids_by_project") or {})
    for key in keys:
        families_by_project.pop(key, None)
    ordering["family_ids_by_project"] = families_by_project
    result["ordering"] = ordering
    return result


def _goal_id(project_key: str, title: str, member_ids: list[str]) -> str:
    raw = project_key + "\0" + title + "\0" + "\0".join(sorted(member_ids))
    return "goal::" + hashlib.sha256(raw.encode()).hexdigest()[:12]


def _previous_goal_id(previous: dict | None, project_key: str,
                      title: str, member_ids: list[str],
                      excluded: set[str] | None = None) -> str | None:
    wanted = set(member_ids)
    excluded = excluded or set()
    for project in (previous or {}).get("projects") or []:
        if str(project.get("project_key") or "") != project_key:
            continue
        scored = []
        for goal in project.get("goals") or []:
            old_members = {str(item.get("family_id") or "")
                           for item in goal.get("members") or []}
            overlap = len(wanted & old_members)
            goal_id = str(goal.get("goal_id") or "")
            if not goal_id or goal_id in excluded:
                continue
            scored.append((
                int(_clean(goal.get("title"), 70) == title), overlap,
                goal_id,
            ))
        scored.sort(reverse=True)
        if scored and (scored[0][0] or scored[0][1] >= 2) and scored[0][2]:
            return scored[0][2]
    return None


def _previous_project(previous: dict | None, project_key: str) -> dict:
    for project in (previous or {}).get("projects") or []:
        if str(project.get("project_key") or "") == project_key:
            return project if isinstance(project, dict) else {}
    return {}


def _structure_signature(goals: list[dict], independent: list[str]) -> str:
    """Hash only membership, never AI wording or attention order."""
    groups = sorted(
        sorted(str(member.get("family_id") or "")
               for member in goal.get("members") or [])
        for goal in goals
    )
    encoded = json.dumps({
        "groups": groups,
        "independent": sorted(str(item) for item in independent),
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _project_previous_structure(previous: dict | None, project_key: str,
                                family_order: list[str]) -> tuple[list[dict], list[str]]:
    """Project the last accepted structure onto today's family topology."""
    allowed = set(family_order)
    assigned: set[str] = set()
    goals = []
    for raw_goal in _previous_project(previous, project_key).get("goals") or []:
        members = []
        for raw_member in raw_goal.get("members") or []:
            family_id = str((raw_member or {}).get("family_id") or "")
            if family_id not in allowed or family_id in assigned:
                continue
            members.append({
                "family_id": family_id,
                "role": _clean((raw_member or {}).get("role"), 180),
            })
        if len(members) < 2:
            continue
        assigned.update(member["family_id"] for member in members)
        goals.append({
            "goal_id": str(raw_goal.get("goal_id") or ""),
            "title": _clean(raw_goal.get("title"), 70),
            "outcome": _clean(raw_goal.get("outcome"), 220),
            "assessment": _clean(raw_goal.get("assessment"), 260),
            "members": members,
        })
    return goals, [family_id for family_id in family_order
                   if family_id not in assigned]


def _freeze_workline_names(goals: list[dict], previous_goals: list[dict]) -> list[dict]:
    """A routine refresh may change membership/phase, not spatial labels."""
    frozen = []
    used: set[str] = set()
    for goal in goals:
        member_ids = {str(item.get("family_id") or "")
                      for item in goal.get("members") or []}
        matches = []
        for prior in previous_goals:
            prior_id = str(prior.get("goal_id") or "")
            if not prior_id or prior_id in used:
                continue
            prior_members = {str(item.get("family_id") or "")
                             for item in prior.get("members") or []}
            matches.append((
                int(prior_id == str(goal.get("goal_id") or "")),
                int(prior_members == member_ids),
                len(prior_members & member_ids),
                prior_id,
                prior,
            ))
        matches.sort(key=lambda item: item[:4], reverse=True)
        prior = (matches[0][4] if matches and (
            matches[0][0] or matches[0][1] or matches[0][2] >= 2
        ) else None)
        if prior:
            used.add(str(prior.get("goal_id") or ""))
        frozen.append({
            **goal,
            "goal_id": (str(prior.get("goal_id") or "") if prior
                        else str(goal.get("goal_id") or "")),
            "title": (_clean(prior.get("title"), 70) if prior
                      else _clean(goal.get("title"), 70)),
            "outcome": (_clean(prior.get("outcome"), 220) if prior
                        else _clean(goal.get("outcome"), 220)),
        })
    return frozen


def _stabilize_project_structure(project_key: str, family_order: list[str],
                                 goals: list[dict], independent: list[str],
                                 previous: dict | None) -> tuple[list[dict], list[str], dict | None]:
    """Require the same AI membership change twice before moving old Cards.

    A prompt-version upgrade is the explicit structural reset: it lets a new
    organizing model repair the current map once. Later routine refreshes keep
    the accepted spatial memory unless the next full candidate repeats the
    same partition on two consecutive runs.
    """
    previous_project = _previous_project(previous, project_key)
    if not previous_project:
        return goals, independent, None
    prior_goals, prior_independent = _project_previous_structure(
        previous, project_key, family_order)
    candidate_signature = _structure_signature(goals, independent)
    prior_signature = _structure_signature(prior_goals, prior_independent)
    prompt_upgraded = int((previous or {}).get("prompt_version") or 0) != PROMPT_VERSION
    if prompt_upgraded:
        # A version bump is the owned escape hatch for repairing a bad
        # organizing model.  Carrying the old title/outcome across that reset
        # would preserve exactly the semantic mistake the new prompt is meant
        # to correct.
        return goals, independent, None
    # There is no spatial workline memory to protect yet. Once the organizer
    # finally finds a useful first grouping, show it immediately instead of
    # making the user click twice because an earlier valid answer was overly
    # conservative and left every family independent.
    if goals and not prior_goals:
        return goals, independent, None
    if candidate_signature == prior_signature:
        return _freeze_workline_names(goals, prior_goals), independent, None

    pending = ((previous or {}).get("structure_proposals") or {}).get(project_key) or {}
    if (str(pending.get("signature") or "") == candidate_signature
            and int(pending.get("observations") or 0) >= 1):
        return _freeze_workline_names(goals, prior_goals), independent, None

    return prior_goals, prior_independent, {
        "signature": candidate_signature,
        "observations": 1,
        "observed_at": _utc_now(),
    }


def _grouped_family_order(family_order: list[str], goals: list[dict]) -> list[str]:
    """Keep every visible workline contiguous without inventing new priority."""
    member_to_goal = {}
    goal_members = []
    for index, goal in enumerate(goals):
        members = [str(item.get("family_id") or "")
                   for item in goal.get("members") or []]
        goal_members.append(members)
        for family_id in members:
            member_to_goal[family_id] = index
    result = []
    emitted = set()
    for family_id in family_order:
        goal_index = member_to_goal.get(family_id)
        if goal_index is None:
            result.append(family_id)
            continue
        if goal_index in emitted:
            continue
        emitted.add(goal_index)
        result.extend(item for item in family_order
                      if item in set(goal_members[goal_index]))
    return result


def _candidate_quality_issues(candidate: dict, source: dict) -> list[str]:
    """Find schema-valid answers which merit one bounded reconsideration.

    A mostly-independent answer can be honest for a small project. For a mature
    project it is also the model's common safe-but-useless failure mode. A
    phase-shaped title has the same problem: it will churn as work advances.
    This warning never invents a group or rejects a second conservative answer;
    it only gives the worker one explicit chance to compare all stable facts.
    """
    candidate_by_project = {
        str(project.get("project_key") or ""): project
        for project in candidate.get("projects") or []
        if isinstance(project, dict)
    }
    issues = []
    process_terms = re.compile(
        r"交付|门禁|发布|发版|发包|评审|开发|测试|验证|排查|收口|审批"
    )
    for project in candidate_by_project.values():
        for goal in project.get("goals") or []:
            title = _clean(goal.get("title"), 70)
            terms = set(process_terms.findall(title))
            if len(terms) >= 2:
                issues.append(
                    f"workline title {title!r} is a phase/process label; name the "
                    "durable product object or capability instead"
                )
    for source_project in source.get("projects") or []:
        project_key = str(source_project.get("project_key") or "")
        active_family_ids = []
        for family in source_project.get("families") or []:
            cards = family.get("cards") or []
            root = cards[0] if cards else {}
            if (not root.get("historical_delivery")
                    and str(root.get("work_state") or "active") == "active"):
                active_family_ids.append(str(family.get("family_id") or ""))
        if len(active_family_ids) < 6:
            continue
        project = candidate_by_project.get(project_key) or {}
        grouped_active = {
            str(member.get("family_id") or "")
            for goal in project.get("goals") or []
            for member in goal.get("members") or []
        } & set(active_family_ids)
        independent_count = len(active_family_ids) - len(grouped_active)
        if independent_count * 2 > len(active_family_ids):
            issues.append(
                f"project {project_key!r} leaves {independent_count} of "
                f"{len(active_family_ids)} active families independent; reconsider "
                "whether stable product directions were defined too narrowly"
            )
    return issues


def _confidence(value) -> float:
    try:
        return max(0.0, min(1.0, float(value or 0)))
    except (TypeError, ValueError):
        return 0.0


def _known_order(values, expected: list[str], *fallbacks) -> list[str]:
    """Keep an AI order where it is valid, then close its coverage mechanically."""
    allowed = set(expected)
    result = []
    for source in (values, *fallbacks, expected):
        for item in source or []:
            key = str(item or "")
            if key in allowed and key not in result:
                result.append(key)
    return result


def normalize_candidate(raw: str, source: dict, *, previous: dict | None = None) -> dict:
    """Repair coverage at the authoritative identity boundary.

    The worker owns labels, diagnoses and proposed order.  It does not own
    project/family/Card membership.  A large real snapshot occasionally makes
    the model omit one project, truncate one order list, or mention a family in
    the neighbouring project's goal.  Rejecting the whole answer leaves the UI
    permanently stale even though those mistakes are mechanically decidable.

    This pass keeps every valid semantic proposal, drops impossible membership,
    and appends omitted authoritative identities (preferring the last committed
    order).  ``validate_candidate`` remains strict and proves the normalized
    result before it can be committed.
    """
    value = _json_object(raw)
    source_projects = source.get("projects") or []
    expected_projects = [str(project["project_key"]) for project in source_projects]
    source_by_project = {
        str(project["project_key"]): project for project in source_projects
    }
    candidate_projects = value.get("projects")
    if not isinstance(candidate_projects, list):
        raise ValueError("projects must be a list")
    by_project = {}
    for project in candidate_projects:
        if not isinstance(project, dict):
            continue
        key = str(project.get("project_key") or "")
        if key in source_by_project and key not in by_project:
            by_project[key] = project
    if expected_projects and not by_project:
        raise ValueError("candidate contained no known project")

    previous_projects = {
        str(project.get("project_key") or ""): project
        for project in (previous or {}).get("projects") or []
        if isinstance(project, dict)
    }
    previous_ordering = (previous or {}).get("ordering") or {}
    previous_family_order = previous_ordering.get("family_ids_by_project") or {}
    previous_assessments = {
        str(item.get("family_id") or ""): item
        for item in (previous or {}).get("family_assessments") or []
        if isinstance(item, dict)
    }

    normalized_projects = []
    for project_index, project_key in enumerate(expected_projects):
        source_project = source_by_project[project_key]
        candidate = by_project.get(project_key) or {}
        prior_project = previous_projects.get(project_key) or {}
        families = source_project.get("families") or []
        expected_family_ids = [str(family["family_id"]) for family in families]
        family_by_id = {str(family["family_id"]): family for family in families}
        historical_ids = {
            family_id for family_id, family in family_by_id.items()
            if bool(((family.get("cards") or [{}])[0]).get("historical_delivery"))
        }
        family_order = _known_order(
            candidate.get("family_order"), expected_family_ids,
            previous_family_order.get(project_key),
        )

        candidate_assessments = {
            str(item.get("family_id") or ""): item
            for item in candidate.get("family_assessments") or []
            if isinstance(item, dict)
            and str(item.get("family_id") or "") in family_by_id
        }
        assessments = []
        seen_subjects = set()
        for family_id in family_order:
            item = candidate_assessments.get(family_id) or {}
            prior = previous_assessments.get(family_id) or {}
            family = family_by_id[family_id]
            cards = family.get("cards") or []
            root = cards[0] if cards else {}
            expected_children = [str(card["card_id"]) for card in cards[1:]]
            child_order = _known_order(
                item.get("child_order"), expected_children, prior.get("child_order"),
            )

            subject_candidates = (
                _clean(prior.get("subject_label"), 18),
                _clean(item.get("subject_label"), 18),
                _clean(root.get("name"), 18),
                "任务",
            )
            subject = next((text for text in subject_candidates
                            if text and text not in seen_subjects), "")
            if not subject:
                suffix = family_id[-4:] or str(len(seen_subjects) + 1)
                base = _clean(root.get("name"), 12) or "任务"
                subject = _clean(f"{base} {suffix}", 18)
                counter = 2
                while subject in seen_subjects:
                    subject = _clean(f"{base} {suffix}-{counter}", 18)
                    counter += 1
            seen_subjects.add(subject)

            action = (_clean(item.get("action_phrase"), 32)
                      or _clean(prior.get("action_phrase"), 32)
                      or _clean(root.get("next_step"), 32)
                      or _clean(root.get("progress"), 32)
                      or _clean(root.get("activity_reason"), 32)
                      or _clean(root.get("name"), 32)
                      or "梳理当前工作")
            diagnosis = item.get("diagnosis") if isinstance(
                item.get("diagnosis"), dict) else {}
            prior_diagnosis = prior.get("diagnosis") if isinstance(
                prior.get("diagnosis"), dict) else {}
            kind = str(diagnosis.get("kind") or prior_diagnosis.get("kind")
                       or "uncertain")
            if kind not in DIAGNOSIS_KINDS:
                kind = "uncertain"
            phase = str(item.get("phase") or prior.get("phase") or "uncertain")
            if phase not in PHASES:
                phase = "uncertain"
            assessments.append({
                "family_id": family_id,
                "subject_label": subject,
                "action_phrase": action,
                "phase": phase,
                "child_order": child_order,
                "contribution": (_clean(item.get("contribution"), 180)
                                 or _clean(prior.get("contribution"), 180)),
                "diagnosis": {
                    "kind": kind,
                    "text": (_clean(diagnosis.get("text"), 260)
                             or _clean(prior_diagnosis.get("text"), 260)
                             or _clean(root.get("progress"), 260)),
                    "confidence": _confidence(
                        diagnosis.get("confidence", prior_diagnosis.get("confidence"))),
                },
            })

        raw_goals = candidate.get("goals")
        if not isinstance(raw_goals, list) and not candidate:
            raw_goals = prior_project.get("goals") or []
        goals = []
        assigned = set()
        for goal in raw_goals or []:
            if not isinstance(goal, dict):
                continue
            members = []
            for member in goal.get("members") or []:
                if not isinstance(member, dict):
                    continue
                family_id = str(member.get("family_id") or "")
                role = _clean(member.get("role"), 180)
                if (family_id not in family_by_id or family_id in historical_ids
                        or family_id in assigned
                        or any(item["family_id"] == family_id for item in members)
                        or not role):
                    continue
                members.append({"family_id": family_id, "role": role})
            title = _clean(goal.get("title"), 70)
            outcome = _clean(goal.get("outcome"), 220)
            if len(members) < 2 or not title or not outcome:
                continue
            assigned.update(member["family_id"] for member in members)
            goals.append({
                "title": title,
                "outcome": outcome,
                "assessment": _clean(goal.get("assessment"), 260),
                "members": members,
            })

        display_name = (_clean(candidate.get("display_name"), 60)
                        or _clean(prior_project.get("display_name"), 60)
                        or _clean(project_key, 60))
        summary = (_clean(candidate.get("summary"), 180)
                   or _clean(prior_project.get("summary"), 180)
                   or _clean(f"{display_name} 的当前工作。", 180))
        tier = str(candidate.get("tier") or prior_project.get("tier") or "")
        if tier not in {"main", "side"}:
            tier = "main" if project_index == 0 else "side"
        normalized_projects.append({
            "project_key": project_key,
            "tier": tier,
            "display_name": display_name,
            "summary": summary,
            "family_order": family_order,
            "goals": goals,
            "independent_family_ids": [
                family_id for family_id in family_order if family_id not in assigned
            ],
            "family_assessments": assessments,
        })

    project_order = _known_order(
        value.get("project_order"), expected_projects,
        previous_ordering.get("project_keys"),
    )
    return {
        "project_order": project_order,
        "projects": normalized_projects,
        "relations": value.get("relations") if isinstance(
            value.get("relations"), list) else [],
    }


def validate_candidate(raw: str, source: dict, *, previous: dict | None = None,
                       ordering_revision: int = 1) -> dict:
    """Reject any candidate that loses/moves a family or Card identity."""
    value = _json_object(raw)
    source_projects = source.get("projects") or []
    expected_projects = [str(project["project_key"]) for project in source_projects]
    expected_families = {
        str(project["project_key"]): [str(family["family_id"])
                                      for family in project["families"]]
        for project in source_projects
    }
    source_child_ids = {
        str(family["family_id"]): [str(card["card_id"])
                                   for card in family["cards"][1:]]
        for project in source_projects for family in project["families"]
    }
    historical_family_ids = {
        str(family["family_id"])
        for project in source_projects for family in project["families"]
        if bool(((family.get("cards") or [{}])[0]).get("historical_delivery"))
    }
    candidate_projects = value.get("projects")
    if not isinstance(candidate_projects, list):
        raise ValueError("projects must be a list")
    by_project: dict[str, dict] = {}
    for project in candidate_projects:
        if not isinstance(project, dict):
            raise ValueError("project must be an object")
        key = str(project.get("project_key") or "")
        if key not in expected_families or key in by_project:
            raise ValueError("candidate changed project identity")
        by_project[key] = project
    if set(by_project) != set(expected_projects):
        raise ValueError("candidate must cover every project")

    projects = []
    assessments = []
    structure_proposals = {}
    ordered_by_project = {}
    all_family_ids = {item for values in expected_families.values() for item in values}
    for project_key in expected_projects:
        candidate = by_project[project_key]
        order = [str(item) for item in candidate.get("family_order") or []]
        if len(order) != len(set(order)) or set(order) != set(expected_families[project_key]):
            raise ValueError("family_order must cover one project exactly")
        assigned = set()
        goals = []
        used_goal_ids: set[str] = set()
        for raw_goal in candidate.get("goals") or []:
            if not isinstance(raw_goal, dict):
                continue
            title = _clean(raw_goal.get("title"), 70)
            outcome = _clean(raw_goal.get("outcome"), 220)
            assessment = _clean(raw_goal.get("assessment"), 260)
            members = []
            member_ids = []
            for raw_member in raw_goal.get("members") or []:
                family_id = str((raw_member or {}).get("family_id") or "")
                if (family_id not in order or family_id in assigned
                        or family_id in member_ids):
                    raise ValueError("goal member is outside its project")
                if family_id in historical_family_ids:
                    raise ValueError(
                        "historical delivery cannot define a current workline")
                member_ids.append(family_id)
                members.append({
                    "family_id": family_id,
                    "role": _clean((raw_member or {}).get("role"), 180),
                })
            # A one-family wrapper adds hierarchy without compressing anything.
            if not title or not outcome or len(member_ids) < 2:
                continue
            if any(not member["role"] for member in members):
                raise ValueError("every goal member needs a concrete role")
            assigned.update(member_ids)
            goal_id = _previous_goal_id(
                previous, project_key, title, member_ids, used_goal_ids)
            goal_id = goal_id or _goal_id(project_key, title, member_ids)
            if goal_id in used_goal_ids:
                goal_id = _goal_id(project_key, title, member_ids)
            used_goal_ids.add(goal_id)
            goals.append({
                "goal_id": goal_id,
                "title": title, "outcome": outcome,
                "assessment": assessment, "members": members,
            })
        independent = [str(item) for item in candidate.get("independent_family_ids") or []]
        if (len(independent) != len(set(independent))
                or set(independent) != set(order) - assigned):
            raise ValueError("independent families must cover every ungrouped family")
        goals, independent, proposal = _stabilize_project_structure(
            project_key, order, goals, independent, previous)
        if proposal:
            structure_proposals[project_key] = proposal
        order = _grouped_family_order(order, goals)
        ordered_by_project[project_key] = order
        summary = _clean(candidate.get("summary"), 180)
        if not summary:
            raise ValueError("project summary is required")
        tier = str(candidate.get("tier") or "")
        if tier not in {"main", "side"}:
            raise ValueError("project tier must be main or side")
        projects.append({
            "project_key": project_key,
            "tier": tier,
            "display_name": _clean(candidate.get("display_name"), 60),
            "summary": summary,
            "goals": goals, "independent_family_ids": independent,
        })

        seen_subjects = set()
        raw_assessments = candidate.get("family_assessments") or []
        if (not isinstance(raw_assessments, list)
                or len(raw_assessments) != len(order)):
            raise ValueError("every family needs exactly one assessment")
        project_assessments = {
            str(item.get("family_id") or ""): item
            for item in raw_assessments
            if isinstance(item, dict)
        }
        if set(project_assessments) != set(order):
            raise ValueError("every family needs one assessment")
        previous_assessments = {
            str(item.get("family_id") or ""): item
            for item in (previous or {}).get("family_assessments") or []
            if isinstance(item, dict)
        }
        for family_id in order:
            item = project_assessments[family_id]
            prior = previous_assessments.get(family_id) or {}
            # Identity anchors remain stable across ordinary re-runs.  The AI
            # may refresh the action phrase; renaming the subject needs a later
            # explicit correction command rather than a noisy global shuffle.
            subject = (_clean(prior.get("subject_label"), 18)
                       or _clean(item.get("subject_label"), 18))
            action = _clean(item.get("action_phrase"), 32)
            child_order = [str(card_id) for card_id in item.get("child_order") or []]
            if (len(child_order) != len(set(child_order))
                    or set(child_order) != set(source_child_ids[family_id])):
                raise ValueError("child_order must cover one family exactly")
            diagnosis = item.get("diagnosis") if isinstance(item.get("diagnosis"), dict) else {}
            kind = str(diagnosis.get("kind") or "uncertain")
            if kind not in DIAGNOSIS_KINDS:
                kind = "uncertain"
            phase = str(item.get("phase") or prior.get("phase") or "uncertain")
            if phase not in PHASES:
                phase = "uncertain"
            if not subject or not action or subject in seen_subjects:
                raise ValueError("family labels must be non-empty and distinct per project")
            seen_subjects.add(subject)
            assessments.append({
                "family_id": family_id,
                "subject_label": subject,
                "action_phrase": action,
                "phase": phase,
                "child_order": child_order,
                "contribution": _clean(item.get("contribution"), 180),
                "diagnosis": {
                    "kind": kind,
                    "text": _clean(diagnosis.get("text"), 260),
                    "confidence": _confidence(diagnosis.get("confidence")),
                },
            })

    relations = []
    seen_relations = set()
    for item in value.get("relations") or []:
        if not isinstance(item, dict) or len(relations) >= 40:
            continue
        start = str(item.get("from_family_id") or "")
        end = str(item.get("to_family_id") or "")
        kind = str(item.get("type") or "")
        key = (start, end, kind)
        if (start not in all_family_ids or end not in all_family_ids
                or start == end or kind not in RELATION_TYPES or key in seen_relations):
            continue
        # The first implementation keeps project boundaries hard.
        owner = {family_id: project for project, ids in expected_families.items()
                 for family_id in ids}
        if owner[start] != owner[end]:
            continue
        text = _clean(item.get("text"), 220)
        if not text:
            continue
        relations.append({
            "from_family_id": start, "to_family_id": end,
            "type": kind, "text": text,
            "confidence": _confidence(item.get("confidence")),
        })
        seen_relations.add(key)

    project_order = [str(item) for item in value.get("project_order") or []]
    if len(project_order) != len(set(project_order)) or set(project_order) != set(expected_projects):
        raise ValueError("project_order must cover every project exactly")
    return {
        "schema_version": SCHEMA_VERSION,
        "prompt_version": PROMPT_VERSION,
        "run_id": "work-map::" + str(uuid.uuid4()),
        "input_digest": source["input_digest"],
        "topology_digest": source["topology_digest"],
        "generated_at": _utc_now(),
        "state": "current",
        "memory_revision": int((previous or {}).get("memory_revision") or 0) + 1,
        "active_card_id": source.get("active_card_id"),
        "ordering": {
            "revision": max(1, int(ordering_revision)),
            "generated_at": _utc_now(),
            "project_keys": project_order,
            "family_ids_by_project": ordered_by_project,
            "child_ids_by_family": {
                item["family_id"]: item["child_order"] for item in assessments
            },
        },
        "projects": projects,
        "family_assessments": assessments,
        "relations": relations,
        "structure_proposals": structure_proposals,
        "portfolio_suggestions": [],
    }


class StaleWorkMapInput(RuntimeError):
    pass


def _latest_activity_epoch(source: dict) -> float | None:
    latest = None
    for project in source.get("projects") or []:
        for family in project.get("families") or []:
            for card in family.get("cards") or []:
                raw = str(card.get("last_activity_at") or "").strip()
                if not raw:
                    continue
                try:
                    value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                    if value.tzinfo is None:
                        value = value.replace(tzinfo=timezone.utc)
                    stamp = value.timestamp()
                except (TypeError, ValueError, OverflowError):
                    continue
                latest = stamp if latest is None else max(latest, stamp)
    return latest


class AutoRefreshGate:
    """Coalesce semantic Card activity into one low-frequency Work Map run.

    The input digest is the dirty signal.  Page reads and Workbench navigation
    are deliberately excluded from that digest, so an open cockpit cannot spend
    AI by itself.  A recent timestamp lets the first observation after serve
    startup recognize ongoing work; after that, any digest transition observed
    by this process is itself sufficient evidence of activity.
    """

    def __init__(self, *, cooldown_seconds: float = 300,
                 activity_grace_seconds: float = 360,
                 monotonic: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], float] = time.time):
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self.activity_grace_seconds = max(
            self.cooldown_seconds, float(activity_grace_seconds))
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self._last_scheduled_at = monotonic()
        self._observed_digest: str | None = None
        self._dirty_digest: str | None = None

    def due(self, source: dict, snapshot: dict | None) -> bool:
        digest = str(source.get("input_digest") or "")
        if not digest or not source.get("projects"):
            self._observed_digest = digest or None
            self._dirty_digest = None
            return False
        snapshot_digest = str((snapshot or {}).get("input_digest") or "")
        prompt_changed = bool(
            snapshot
            and int((snapshot or {}).get("prompt_version") or 0) != PROMPT_VERSION
        )
        if digest == snapshot_digest and not prompt_changed:
            self._observed_digest = digest
            self._dirty_digest = None
            return False

        changed_while_running = (
            self._observed_digest is not None
            and digest != self._observed_digest
        )
        latest = _latest_activity_epoch(source)
        recently_active = (
            latest is not None
            and self._wall_clock() - latest <= self.activity_grace_seconds
        )
        if prompt_changed or changed_while_running or recently_active:
            self._dirty_digest = digest
        self._observed_digest = digest
        return bool(
            self._dirty_digest == digest
            and self._monotonic() - self._last_scheduled_at
            >= self.cooldown_seconds
        )

    def mark_scheduled(self) -> None:
        self._last_scheduled_at = self._monotonic()

    def schedule_status(self, source: dict, snapshot: dict | None) -> dict:
        """Project the scheduler's small, non-authoritative UI status.

        The digest remains the only dirty signal.  This projection merely tells
        the cockpit whether that signal is waiting behind the five-minute
        cooldown; it never schedules work or creates another source of truth.
        """
        digest = str(source.get("input_digest") or "")
        snapshot_digest = str((snapshot or {}).get("input_digest") or "")
        prompt_changed = bool(
            snapshot
            and int((snapshot or {}).get("prompt_version") or 0) != PROMPT_VERSION
        )
        pending = bool(
            digest
            and source.get("projects")
            and (digest != snapshot_digest or prompt_changed)
            and self._dirty_digest == digest
        )
        if not pending:
            return {
                "activity_pending": False,
                "cooldown_seconds": int(self.cooldown_seconds),
                "next_refresh_at": None,
                "next_refresh_in_seconds": None,
            }
        remaining = max(
            0.0,
            self.cooldown_seconds
            - (self._monotonic() - self._last_scheduled_at),
        )
        seconds = int(remaining) if remaining.is_integer() else int(remaining) + 1
        next_at = datetime.fromtimestamp(
            self._wall_clock() + remaining, timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "activity_pending": True,
            "cooldown_seconds": int(self.cooldown_seconds),
            "next_refresh_at": next_at,
            "next_refresh_in_seconds": seconds,
        }


class WorkMapService:
    def __init__(self, cache_dir: str | Path, *, enabled: bool = True,
                 runner: Callable | None = None, worker_factory: Callable | None = None):
        self.path = Path(cache_dir) / "work-map.json"
        self.status_path = Path(cache_dir) / "work-map-status.json"
        self.enabled = enabled
        self._runner = runner
        self._worker_factory = worker_factory
        self._lock = threading.Lock()
        self._pending = False
        self._schedule = {
            "enabled": bool(enabled),
            "activity_pending": False,
            "cooldown_seconds": None,
            "next_refresh_at": None,
            "next_refresh_in_seconds": None,
        }
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="work-map-ai")

    def load(self) -> dict | None:
        try:
            value = json.loads(self.path.read_text())
            return value if isinstance(value, dict) and value.get("schema_version") == SCHEMA_VERSION else None
        except Exception:
            return None

    def status(self) -> dict:
        try:
            value = json.loads(self.status_path.read_text())
            value = value if isinstance(value, dict) else {"state": "idle"}
        except Exception:
            value = {"state": "idle"}
        with self._lock:
            schedule = dict(self._schedule)
            pending = self._pending
        if pending:
            value = {**value, "state": "running"}
        return {**value, **schedule}

    def update_schedule(self, value: dict | None) -> None:
        with self._lock:
            self._schedule = {
                **self._schedule,
                **(value or {}),
                "enabled": bool(self.enabled),
            }

    @staticmethod
    def _atomic_write(path: Path, value: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2))
        os.replace(temporary, path)

    def _set_status(self, state: str, **extra) -> None:
        self._atomic_write(self.status_path, {"state": state, "updated_at": _utc_now(), **extra})

    @staticmethod
    def _prompt(source: dict) -> str:
        instructions = (Path(__file__).resolve().parent.parent
                        / "prompts" / "build-work-map.md").read_text(encoding="utf-8")
        structure = json.dumps(_structure_prompt_input(source), ensure_ascii=False)
        phase = json.dumps(_phase_prompt_input(source), ensure_ascii=False)
        if len(instructions) + len(structure) + len(phase) > MAX_PROMPT_CHARS:
            raise ValueError("work map input is too large")
        return (
            instructions
            + "\n\n<workline-structure-input>\n" + structure
            + "\n</workline-structure-input>\n"
            + "<current-phase-input>\n" + phase
            + "\n</current-phase-input>\n"
        )

    def refresh(self, mindmap: dict | None, *, workbench: dict | None = None,
                latest_source: Callable[[], dict] | None = None,
                rebuild_project_keys: set[str] | None = None,
                on_commit: Callable[[dict], None] | None = None) -> bool:
        if not self.enabled:
            return False
        rebuild_project_keys = {
            str(value or "").strip() for value in (rebuild_project_keys or set())
            if str(value or "").strip()
        }
        previous = without_project_memory(self.load(), rebuild_project_keys)
        source = build_input(mindmap, workbench=workbench, previous=previous)
        if not source["projects"]:
            raise ValueError("no active Card families to organize")
        project_keys = {str(item.get("project_key") or "")
                        for item in source["projects"]}
        missing = rebuild_project_keys - project_keys
        if missing:
            raise ValueError("project not found: " + ", ".join(sorted(missing)))
        with self._lock:
            if self._pending:
                return False
            self._pending = True
        self._set_status(
            "running", input_digest=source["input_digest"],
            rebuild_project_keys=sorted(rebuild_project_keys),
        )
        self._executor.submit(
            self._run, source, previous, latest_source, on_commit)
        return True

    def _call_worker(self, prompt: str, *, quality_repair: bool = False):
        if self._runner is not None:
            return self._runner(prompt)
        import _agent
        agent = self._worker_factory() if self._worker_factory else _agent.default_worker()
        model = None
        if quality_repair:
            model = os.environ.get("STRAY_WORK_MAP_REPAIR_MODEL") or None
            if model is None and agent.name == "codex":
                # Normal organization stays on mini. Only a schema-valid but
                # semantically empty/phase-shaped answer earns one stronger
                # bounded pass.
                model = "gpt-5.4"
        envelope, text, rc, duration = _agent.run_worker(
            agent, prompt, timeout=240, budget="0.45", model=model)
        try:
            from _cost_log import log_cost
            log_cost(layer="work-map", envelope=envelope, duration_s=duration,
                     model=model or agent.worker_model(), ok=rc == 0)
        except Exception:
            pass
        return text, rc

    def _run(self, source: dict, previous: dict | None,
             latest_source: Callable[[], dict] | None,
             on_commit: Callable[[dict], None] | None = None) -> None:
        try:
            raw, rc = self._call_worker(self._prompt(source))
            if rc != 0:
                raise RuntimeError(str(raw or f"worker exited {rc}")[:300])
            latest_revision = int(((previous or {}).get("ordering") or {}).get("revision") or 0) + 1
            normalized = normalize_candidate(str(raw or ""), source, previous=previous)
            quality_issues = _candidate_quality_issues(normalized, source)
            quality_retried = False
            if quality_issues:
                # A weak mostly-independent or phase-shaped snapshot is not
                # useful structural memory. Drop it from this one repair prompt
                # so the model must reconsider stable facts instead of echoing
                # the old map.
                repair_source = {**source, "previous_snapshot": None}
                feedback = (
                    "\n<candidate-quality-feedback>\n"
                    "The previous JSON was identity-valid but did not provide a stable, "
                    "useful organization. Re-read workline-structure-input, compare every "
                    "active family, and return the complete JSON object again. Do not "
                    "group by phase and do not force unrelated work together.\n- "
                    + "\n- ".join(quality_issues)
                    + "\n</candidate-quality-feedback>\n"
                )
                repair_raw, repair_rc = self._call_worker(
                    self._prompt(repair_source) + feedback,
                    quality_repair=True)
                if repair_rc == 0:
                    try:
                        normalized = normalize_candidate(
                            str(repair_raw or ""), source, previous=previous)
                        quality_retried = True
                    except Exception as repair_exc:
                        print(
                            f"[work-map] quality repair ignored: {_clean(repair_exc, 300)}",
                            file=sys.stderr,
                        )
            snapshot = validate_candidate(json.dumps(normalized, ensure_ascii=False), source,
                                          previous=previous,
                                          ordering_revision=latest_revision)
            if quality_retried:
                snapshot["quality_review"] = {
                    "retried": True,
                    "initial_issues": quality_issues,
                }
            if latest_source is not None:
                current = latest_source()
                if current.get("topology_digest") != source.get("topology_digest"):
                    raise StaleWorkMapInput(
                        "Card topology changed while AI was organizing; previous snapshot retained")
            self._atomic_write(self.path, snapshot)
            if on_commit is not None:
                on_commit(snapshot)
            self._set_status("idle", run_id=snapshot["run_id"],
                             input_digest=snapshot["input_digest"],
                             rebuild_project_keys=[])
            # A committed snapshot consumed the digest which was waiting in
            # the cooldown. Clear the UI projection immediately instead of
            # showing a stale countdown until the next scheduler poll.
            self.update_schedule({
                "activity_pending": False,
                "next_refresh_at": None,
                "next_refresh_in_seconds": None,
            })
        except StaleWorkMapInput as exc:
            print(f"[work-map] stale result rejected: {_clean(exc, 300)}",
                  file=sys.stderr)
            self._set_status("stale", error=_clean(exc, 300),
                             input_digest=source.get("input_digest"))
        except Exception as exc:
            print(f"[work-map] refresh failed: {_clean(exc, 300)}",
                  file=sys.stderr)
            self._set_status("error", error=_clean(exc, 300))
        finally:
            with self._lock:
                self._pending = False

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

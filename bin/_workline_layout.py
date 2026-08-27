"""Pure reducer for DD-060's durable work-line structure.

The Work Map AI supplies the first useful grouping.  Once a user starts
arranging it, SQLite owns one small ordered structure: projects contain ordered
groups, groups contain ordered Card-family ids, and the remaining families are
ordered independent work.  Rendering state and browser drag state are never an
authority.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any


def _text(value: Any) -> str:
    return str(value or "").strip()


def _ids(values: Any) -> list[str]:
    result: list[str] = []
    for value in values if isinstance(values, list) else []:
        item = _text(value)
        if item and item not in result:
            result.append(item)
    return result


def empty_structure() -> dict[str, Any]:
    return {"version": 1, "projects": {}}


def seed_from_snapshot(snapshot: dict | None) -> dict[str, Any]:
    """Convert one validated AI snapshot into the editable ordered structure."""
    result = empty_structure()
    for project in (snapshot or {}).get("projects") or []:
        key = _text(project.get("project_key"))
        if not key:
            continue
        claimed: set[str] = set()
        groups = []
        for goal in project.get("goals") or []:
            family_ids = _ids([
                member.get("family_id") for member in goal.get("members") or []
                if isinstance(member, dict)
            ])
            family_ids = [value for value in family_ids if value not in claimed]
            if len(family_ids) < 2:
                continue
            claimed.update(family_ids)
            groups.append({
                "id": _text(goal.get("goal_id")),
                "title": _text(goal.get("title") or goal.get("outcome")) or "新工作线",
                "outcome": _text(goal.get("outcome")),
                "family_ids": family_ids,
            })
        independent = [
            value for value in _ids(project.get("independent_family_ids"))
            if value not in claimed
        ]
        ordered = (((snapshot or {}).get("ordering") or {})
                   .get("family_ids_by_project") or {}).get(key) or []
        for value in _ids(ordered):
            if value not in claimed and value not in independent:
                independent.append(value)
        result["projects"][key] = {
            "groups": groups,
            "independent_family_ids": independent,
        }
    return result


def normalize(structure: dict | None) -> dict[str, Any]:
    source = structure if isinstance(structure, dict) else {}
    result = empty_structure()
    for raw_key, raw_project in (source.get("projects") or {}).items():
        key = _text(raw_key)
        if not key or not isinstance(raw_project, dict):
            continue
        claimed: set[str] = set()
        groups = []
        seen_groups: set[str] = set()
        for raw_group in raw_project.get("groups") or []:
            if not isinstance(raw_group, dict):
                continue
            group_id = _text(raw_group.get("id"))
            if not group_id or group_id in seen_groups:
                continue
            seen_groups.add(group_id)
            family_ids = [
                value for value in _ids(raw_group.get("family_ids"))
                if value not in claimed
            ]
            claimed.update(family_ids)
            group = {
                "id": group_id,
                "title": _text(raw_group.get("title")) or "新工作线",
                "outcome": _text(raw_group.get("outcome")),
                "family_ids": family_ids,
            }
            naming_state = _text(raw_group.get("naming_state"))
            naming_token = _text(raw_group.get("naming_token"))
            if naming_state in {"pending", "error"}:
                group["naming_state"] = naming_state
            if naming_token:
                group["naming_token"] = naming_token
            groups.append(group)
        independent = [
            value for value in _ids(raw_project.get("independent_family_ids"))
            if value not in claimed
        ]
        result["projects"][key] = {
            "groups": groups,
            "independent_family_ids": independent,
        }
    return result


def _project(state: dict[str, Any], key: str) -> dict[str, Any]:
    projects = state.setdefault("projects", {})
    return projects.setdefault(key, {"groups": [], "independent_family_ids": []})


def _remove_family(project: dict[str, Any], family_id: str) -> None:
    for group in project["groups"]:
        group["family_ids"] = [value for value in group["family_ids"] if value != family_id]
    project["independent_family_ids"] = [
        value for value in project["independent_family_ids"] if value != family_id
    ]


def _group_for(project: dict[str, Any], family_id: str) -> dict[str, Any] | None:
    return next((group for group in project["groups"]
                 if family_id in group["family_ids"]), None)


def _insert(values: list[str], value: str, index: Any = None) -> None:
    values[:] = [item for item in values if item != value]
    try:
        target = max(0, min(int(index), len(values)))
    except (TypeError, ValueError):
        target = len(values)
    values.insert(target, value)


def apply_intent(structure: dict | None, intent: dict[str, Any]) -> dict[str, Any]:
    """Apply one user command and return a new normalized structure."""
    state = normalize(deepcopy(structure))
    action = _text(intent.get("action"))
    project_key = _text(intent.get("project_key"))
    if not project_key:
        raise ValueError("project_key is required")
    if action == "reset_project":
        state.setdefault("projects", {}).pop(project_key, None)
        return state
    project = _project(state, project_key)

    if action == "rename_group":
        group_id = _text(intent.get("group_id"))
        title = _text(intent.get("title"))
        group = next((item for item in project["groups"] if item["id"] == group_id), None)
        if group is None:
            raise ValueError("work line not found")
        if not title:
            raise ValueError("work line title is required")
        group["title"] = title[:80]
        group.pop("naming_state", None)
        group.pop("naming_token", None)
        return state

    if action in {"complete_group_naming", "fail_group_naming"}:
        group_id = _text(intent.get("group_id"))
        token = _text(intent.get("naming_token"))
        group = next((item for item in project["groups"] if item["id"] == group_id), None)
        if group is None:
            raise ValueError("work line not found")
        if (group.get("naming_state") != "pending"
                or _text(group.get("naming_token")) != token):
            raise ValueError("work line naming request is no longer current")
        if action == "complete_group_naming":
            title = _text(intent.get("title"))
            if not title:
                raise ValueError("work line title is required")
            group["title"] = title[:80]
            group.pop("naming_state", None)
            group.pop("naming_token", None)
        else:
            group["naming_state"] = "error"
            group.pop("naming_token", None)
        return state

    if action == "reorder_group":
        group_id = _text(intent.get("group_id"))
        found = next((item for item in project["groups"] if item["id"] == group_id), None)
        if found is None:
            raise ValueError("work line not found")
        source_index = project["groups"].index(found)
        project["groups"] = [item for item in project["groups"] if item["id"] != group_id]
        # The UI hides remembered work lines which currently have no active
        # family. A visible numeric index cannot address this full durable list
        # reliably. Prefer a stable neighbouring work-line id; keep index as a
        # compatibility fallback for older clients.
        before_group_id = _text(intent.get("before_group_id"))
        after_group_id = _text(intent.get("after_group_id"))
        before = next((item for item in project["groups"]
                       if item["id"] == before_group_id), None)
        after = next((item for item in project["groups"]
                      if item["id"] == after_group_id), None)
        if before is not None:
            index = project["groups"].index(before)
        elif after is not None:
            index = project["groups"].index(after) + 1
        else:
            try:
                requested = int(intent.get("index"))
                if source_index < requested:
                    requested -= 1
                index = max(0, min(requested, len(project["groups"])))
            except (TypeError, ValueError):
                index = len(project["groups"])
        project["groups"].insert(index, found)
        return state

    if action != "move_family":
        raise ValueError("unsupported work-line action")

    source_id = _text(intent.get("family_id"))
    if not source_id:
        raise ValueError("family_id is required")
    target_family_id = _text(intent.get("target_family_id"))
    target_group_id = _text(intent.get("target_group_id"))
    destination = _text(intent.get("destination"))
    if target_family_id == source_id:
        return state

    # Resolve the target before removing the source. Card-on-card always forms
    # a new pair; only an explicit target_group_id means "join this group".
    source_group = _group_for(project, source_id)
    source_independent = source_id in project["independent_family_ids"]
    source_index = (source_group["family_ids"].index(source_id) if source_group
                    else (project["independent_family_ids"].index(source_id)
                          if source_independent else -1))
    target_group = _group_for(project, target_family_id) if target_family_id else None
    if (target_family_id and source_group is not None
            and source_group is target_group
            and len(source_group["family_ids"]) == 2
            and set(source_group["family_ids"]) == {source_id, target_family_id}):
        # The pair already is exactly one work line. Recreating it would only
        # throw away its stable name/id and launch a redundant naming task.
        return state
    target_group_index = (project["groups"].index(target_group)
                          if target_group is not None else None)
    _remove_family(project, source_id)

    if destination == "independent":
        index = intent.get("index")
        if source_independent:
            try:
                index = int(index) - int(source_index < int(index))
            except (TypeError, ValueError):
                pass
        _insert(project["independent_family_ids"], source_id, index)
        return state

    if target_family_id:
        # Card-on-card always means "pair these Cards into a new flat group",
        # even when either Card currently belongs to another group. Dropping
        # onto the work-line header is the distinct "join this group" gesture.
        if (target_group is None
                and target_family_id not in project["independent_family_ids"]):
            raise ValueError("target family not found in project")
        _remove_family(project, target_family_id)
        group_id = _text(intent.get("new_group_id"))
        if not group_id:
            raise ValueError("new_group_id is required")
        target_group = {
            "id": group_id,
            "title": _text(intent.get("new_group_title")) or "新工作线",
            "outcome": "",
            "family_ids": [target_family_id],
        }
        naming_token = _text(intent.get("naming_token"))
        if naming_token:
            target_group["naming_state"] = "pending"
            target_group["naming_token"] = naming_token
        raw_group_index = intent.get("group_index")
        try:
            group_index = max(0, min(int(raw_group_index), len(project["groups"])))
        except (TypeError, ValueError):
            # Keep the new group near the target's former line. Empty source
            # groups remain durable memory but disappear from the UI.
            group_index = (min(target_group_index + 1, len(project["groups"]))
                           if target_group_index is not None
                           else len(project["groups"]))
        project["groups"].insert(group_index, target_group)
    elif not target_family_id and target_group_id:
        target_group = next((item for item in project["groups"]
                             if item["id"] == target_group_id), None)
        if target_group is None:
            raise ValueError("target work line not found")

    if target_group is None:
        raise ValueError("target family or work line is required")
    if target_family_id and target_family_id in target_group["family_ids"]:
        position = _text(intent.get("position"))
        target_index = target_group["family_ids"].index(target_family_id)
        if position != "before":
            target_index += 1
        _insert(target_group["family_ids"], source_id, target_index)
    else:
        index = intent.get("index")
        if source_group is target_group:
            try:
                index = int(index) - int(source_index < int(index))
            except (TypeError, ValueError):
                pass
        _insert(target_group["family_ids"], source_id, index)
    return state

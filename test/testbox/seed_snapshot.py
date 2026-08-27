#!/usr/bin/env python3
"""Build a sanitized visual fixture from a live Stray cache.

Usage:
    seed_snapshot.py <source_cache> <target_cache> <analysis_json> [lang]

The source is read as a diagnostic projection only.  The generated fixture
contains stable Card identity, hierarchy, mechanical activity, the existing
single-Card summaries and Workbench order.  It deliberately excludes Runtime,
Turn, terminal, resource, transcript and command ownership so it is safe to
open in the isolated Docker testbox.

``analysis_json`` supplies the AI-owned Work Map and optional logical project
assignment. It may be a raw ``work-map.json`` snapshot, or the richer shape:

    {
      "snapshot_label": "...",
      "main_projects": ["..."],
      "project_assignments": {"<family card id>": "<project key>"},
      "work_map_snapshot": {... DD-060 WorkMapSnapshot ...}
    }
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path


if len(sys.argv) not in (4, 5):
    raise SystemExit(
        "usage: seed_snapshot.py <source_cache> <target_cache> "
        "<analysis_json> [lang]"
    )

SOURCE = Path(sys.argv[1]).resolve()
TARGET = Path(sys.argv[2]).resolve()
ANALYSIS_PATH = Path(sys.argv[3]).resolve()
LANG = sys.argv[4] if len(sys.argv) == 5 else "zh-CN"
REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "bin"))

from _control_plane import Store  # noqa: E402


def fake_sid(card_id: str) -> str:
    digest = hashlib.sha256(card_id.encode("utf-8")).hexdigest()[:20]
    return f"visual-snapshot-{digest}"


def display_name(card: dict, meta: dict) -> str:
    return meta.get("name") or card.get("name") or "待命名 Card"


def read_source() -> tuple[list[dict], dict[str, dict], list[str], str | None, str]:
    database = SOURCE / "control-plane.sqlite"
    dashboard_path = SOURCE / "dashboard.json"
    if not database.is_file() or not dashboard_path.is_file():
        raise SystemExit(f"source cache is missing control-plane/dashboard: {SOURCE}")

    # A diagnostic WAL reader must be allowed to coordinate with existing WAL
    # sidecars, then made query-only.  mode=ro is not reliable when a sidecar is
    # being created and must not be mistaken for an empty source.
    connection = sqlite3.connect(str(database), timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    cards = [
        dict(row)
        for row in connection.execute(
            "SELECT id,name,agent,cwd,parent_id,work_state,runtime_policy,"
            "snoozed_until,archived_at,agent_activity,activity_reason,"
            "activity_since,created_at,updated_at,deleted_at "
            "FROM cards WHERE deleted_at IS NULL"
        )
    ]
    aliases = {
        row["raw_session_id"]: row["card_id"]
        for row in connection.execute(
            "SELECT raw_session_id,card_id FROM conversation_aliases"
        )
    }
    workbench = connection.execute(
        "SELECT open_card_ids,active_card_id FROM workbench_state "
        "WHERE profile='default'"
    ).fetchone()
    connection.close()

    open_ids = json.loads(workbench["open_card_ids"]) if workbench else []
    active_id = workbench["active_card_id"] if workbench else None
    dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))
    meta_by_card: dict[str, dict] = {}
    for workspace in dashboard.get("workspaces", []):
        for initiative in workspace.get("initiatives", []):
            initiative_id = initiative.get("id", "")
            raw_id = initiative_id[6:] if initiative_id.startswith("card::") else initiative_id
            stable_id = aliases.get(raw_id, initiative_id)
            candidate = {"source_workspace": workspace.get("name", ""), **initiative}
            previous = meta_by_card.get(stable_id)
            if not previous or candidate.get("last_activity_at", "") > previous.get(
                "last_activity_at", ""
            ):
                meta_by_card[stable_id] = candidate
    return cards, meta_by_card, open_ids, active_id, dashboard.get("generated_at", "")


def selected_cards(cards: list[dict]) -> list[dict]:
    by_id = {card["id"]: card for card in cards}
    # The current board shows active families, not active descendants of an
    # archived/snoozed root.  Those rows are a lifecycle-cleanup signal for the
    # AI, but reviving the ancestor in a visual fixture would falsify the user's
    # authoritative work_state.  Keep only cards whose whole ancestry is active.
    def has_active_ancestry(card: dict) -> bool:
        if card["work_state"] != "active":
            return False
        parent_id = card.get("parent_id")
        seen: set[str] = set()
        while parent_id and parent_id in by_id and parent_id not in seen:
            seen.add(parent_id)
            parent = by_id[parent_id]
            if parent["work_state"] != "active":
                return False
            parent_id = parent.get("parent_id")
        return True

    selected = {card["id"] for card in cards if has_active_ancestry(card)}

    def depth(card: dict) -> int:
        count = 0
        parent_id = card.get("parent_id")
        seen: set[str] = set()
        while parent_id and parent_id in by_id and parent_id not in seen:
            seen.add(parent_id)
            count += 1
            parent_id = by_id[parent_id].get("parent_id")
        return count

    return sorted(
        (by_id[card_id] for card_id in selected),
        key=lambda card: (depth(card), card.get("created_at", ""), card["id"]),
    )


def seed() -> None:
    if SOURCE == TARGET:
        raise SystemExit("source and target cache must be different")
    if (TARGET / "control-plane.sqlite").exists():
        raise SystemExit(f"target cache is not empty: {TARGET}")

    analysis = json.loads(ANALYSIS_PATH.read_text(encoding="utf-8"))
    if "work_map_snapshot" in analysis:
        work_map = analysis["work_map_snapshot"]
    else:
        work_map = analysis
        analysis = {"work_map_snapshot": work_map}
    work_map.setdefault("schema_version", 1)
    work_map.setdefault("prompt_version", 1)
    project_assignments = analysis.get("project_assignments", {})
    cards, meta_by_card, source_open_ids, source_active_id, source_generated_at = read_source()
    cards = selected_cards(cards)
    selected_ids = {card["id"] for card in cards}
    by_id = {card["id"]: card for card in cards}

    roots: dict[str, str] = {}
    for card in cards:
        root = card
        seen: set[str] = set()
        while root.get("parent_id") in by_id and root["parent_id"] not in seen:
            seen.add(root["parent_id"])
            root = by_id[root["parent_id"]]
        roots[card["id"]] = root["id"]

    workbench_ids = [card_id for card_id in source_open_ids if card_id in selected_ids]
    active_id = source_active_id if source_active_id in workbench_ids else (
        workbench_ids[0] if workbench_ids else None
    )
    work_map["focus_card_ids"] = workbench_ids
    work_map["active_card_id"] = active_id

    TARGET.mkdir(parents=True, exist_ok=True)
    (TARGET / "summaries").mkdir(exist_ok=True)
    config = {
        "lang": LANG,
        "version": 1,
        "default_agent": "codex",
        "main_workspaces": analysis.get("main_projects", []),
        "mock_scenario": True,
        "mock_label": analysis.get(
            "snapshot_label",
            f"隔离真实快照 · {len({roots[x] for x in roots})} family / {len(cards)} Card",
        ),
        "visual_snapshot": {
            "sanitized": True,
            "source_generated_at": source_generated_at,
            "excludes": [
                "runtime",
                "turn",
                "terminal",
                "transcript",
                "resource",
                "command authority",
            ],
        },
    }
    (TARGET / "config.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (TARGET / "work-map.json").write_text(
        json.dumps(work_map, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    rows_by_project: dict[str, list[dict]] = defaultdict(list)
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    for card in cards:
        meta = meta_by_card.get(card["id"], {})
        root_id = roots[card["id"]]
        source_workspace = meta.get("source_workspace") or Path(
            card.get("cwd", "").rstrip("/")
        ).name
        project = project_assignments.get(root_id, source_workspace or "待梳理")
        sid = fake_sid(card["id"])
        summary = meta.get("summary") or "当前没有可用的单卡摘要。"
        progress = meta.get("progress") or (
            "Card 仍为 active，但缺少足够的进展上下文。"
            if card["work_state"] == "active"
            else "父 Card 已归档；因仍有 active 子卡而保留在快照中。"
        )
        row = {
            "id": card["id"],
            "name": display_name(card, meta),
            "anchor_auto": display_name(card, meta),
            "status": meta.get("status") or "active",
            "work_state": card["work_state"],
            "runtime_policy": card["runtime_policy"],
            "agent": card["agent"],
            "agent_activity": card["agent_activity"],
            "activity_reason": card["activity_reason"],
            "activity_since": card["activity_since"],
            "attention_phase": card["agent_activity"],
            "attention_reason": card["activity_reason"],
            "attention_since": card["activity_since"],
            "summary": summary,
            "progress": progress,
            "subtitle": meta.get("subtitle") or "",
            "sessions": [sid],
            "current_session_id": sid,
            "linked_cwds": [card["cwd"]],
            "last_activity_at": card["activity_since"] or card["updated_at"],
            "level": "card",
            "level_set_at": card["created_at"],
            "tasks": meta.get("tasks") or [],
            # A visual snapshot must not smuggle external command/resource
            # capabilities into the isolated fixture.
            "artifacts": [],
            "blockers": [],
        }
        if meta.get("next_step"):
            row["next_step"] = meta["next_step"]
        if meta.get("awaiting_user"):
            row["awaiting_user"] = meta["awaiting_user"]
        if card.get("parent_id"):
            row["parent_id"] = card["parent_id"]
            row["parent_session_id"] = fake_sid(card["parent_id"])
        rows_by_project[project].append(row)
        (TARGET / "summaries" / f"{sid}.md").write_text(
            "---\n"
            f"session_id: {sid}\n"
            f"card_id: {card['id']}\n"
            f"cwd: {card['cwd']}\n"
            f"last_activity_at: {row['last_activity_at']}\n"
            f"title: {row['name']}\n"
            "visual_snapshot: true\n"
            "---\n\n"
            f"# 目标\n\n{summary}\n\n# 当前状态\n\n{progress}\n",
            encoding="utf-8",
        )

    project_order = [project["project_key"] for project in work_map.get("projects", [])]
    ordered_projects = project_order + sorted(set(rows_by_project) - set(project_order))
    dashboard = {
        "generated_at": now,
        "workspaces": [
            {
                "name": project,
                "cwd": f"/visual-snapshot/{hashlib.sha256(project.encode()).hexdigest()[:12]}",
                "initiatives": rows_by_project[project],
            }
            for project in ordered_projects
            if rows_by_project.get(project)
        ],
    }
    (TARGET / "dashboard.json").write_text(
        json.dumps(dashboard, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    store = Store(TARGET / "control-plane.sqlite")
    store.initialize()
    for card in cards:
        store.create_card(
            name=display_name(card, meta_by_card.get(card["id"], {})),
            agent=card["agent"],
            cwd=card["cwd"],
            parent_id=card.get("parent_id"),
            idempotency_key=f"visual-snapshot::{card['id']}",
            card_id=card["id"],
            launch_token=f"visual-snapshot-launch-{hashlib.sha256(card['id'].encode()).hexdigest()[:16]}",
            open_tab=False,
            created_at=card["created_at"],
        )
        store.bind_session(
            sid=fake_sid(card["id"]),
            agent=card["agent"],
            source="import",
            card_id=card["id"],
            expected_generation=1,
            started_at=card["created_at"],
            event_id=f"visual-snapshot-bind::{card['id']}",
        )

    with store.transaction() as connection:
        for card in cards:
            connection.execute(
                "UPDATE cards SET work_state=?,runtime_policy=?,snoozed_until=?,"
                "archived_at=?,agent_activity=?,activity_reason=?,activity_since=?,"
                "updated_at=?,revision=revision+1 WHERE id=?",
                (
                    card["work_state"],
                    card["runtime_policy"],
                    card["snoozed_until"],
                    card["archived_at"],
                    card["agent_activity"],
                    card["activity_reason"],
                    card["activity_since"],
                    card["updated_at"],
                    card["id"],
                ),
            )
            if card["work_state"] != "active" or not card["agent_activity"]:
                continue
            connection.execute(
                "INSERT INTO attention"
                "(card_id,sid,phase,reason,unread,phase_since,observed_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(card_id) DO UPDATE SET "
                "sid=excluded.sid,phase=excluded.phase,reason=excluded.reason,"
                "unread=excluded.unread,phase_since=excluded.phase_since,"
                "observed_at=excluded.observed_at,updated_at=excluded.updated_at",
                (
                    card["id"],
                    fake_sid(card["id"]),
                    card["agent_activity"],
                    card["activity_reason"],
                    int(card["agent_activity"] == "done_unread"),
                    card["activity_since"] or card["updated_at"],
                    card["updated_at"],
                    card["updated_at"],
                ),
            )

    store.replace_workbench(
        workbench_ids,
        active_id,
        event_id=f"visual-snapshot-workbench::{work_map.get('run_id', 'unknown')}",
    )
    audit = store.audit()
    if not audit["ok"]:
        raise RuntimeError(f"invalid visual snapshot fixture: {audit['errors']}")

    family_count = len({roots[card_id] for card_id in roots})
    print(
        f"seeded sanitized snapshot: {family_count} families / {len(cards)} Cards / "
        f"{len(workbench_ids)} Workbench Cards into {TARGET}"
    )


seed()

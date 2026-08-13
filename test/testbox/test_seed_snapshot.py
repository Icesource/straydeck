import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "bin"))

from _control_plane import Store  # noqa: E402


def test_snapshot_seed_sanitizes_runtime_and_preserves_visible_card_contract(tmp_path):
    source = tmp_path / "source"
    subprocess.run(
        [sys.executable, str(REPO / "test" / "testbox" / "seed.py"), str(source)],
        check=True,
    )
    config = json.loads((source / "config.json").read_text(encoding="utf-8"))
    source_work_map = json.loads(
        (source / "work-map.json").read_text(encoding="utf-8"))
    focus_card_ids = source_work_map["focus_card_ids"]
    active_card_id = source_work_map["active_card_id"]
    ordering = source_work_map["ordering"]
    assert ordering["project_keys"] == [
        "claude-stray",
        "desktop-shell",
        "control-plane",
        "个人效率",
        "兴趣实验",
    ]
    assert ordering["family_ids_by_project"]["claude-stray"][0] == "card::mock-unified-ux"
    assert ordering["child_ids_by_family"]["card::mock-unified-ux"][0] == "card::mock-ux-island"

    analysis = {
        "snapshot_label": "sanitized test",
        "main_projects": ["claude-stray"],
        "project_assignments": {},
        "work_map_snapshot": source_work_map,
    }
    analysis_path = tmp_path / "analysis.json"
    analysis_path.write_text(json.dumps(analysis), encoding="utf-8")
    target = tmp_path / "target"
    command = [
        sys.executable,
        str(REPO / "test" / "testbox" / "seed_snapshot.py"),
        str(source),
        str(target),
        str(analysis_path),
    ]
    completed = subprocess.run(command, capture_output=True, text=True, check=True)

    assert "12 families / 27 Cards / 5 Workbench Cards" in completed.stdout
    target_config = json.loads((target / "config.json").read_text(encoding="utf-8"))
    assert target_config["visual_snapshot"]["sanitized"] is True
    assert "work_map_snapshot" not in target_config
    target_work_map = json.loads((target / "work-map.json").read_text(encoding="utf-8"))
    assert target_work_map["focus_card_ids"] == focus_card_ids
    assert target_work_map["active_card_id"] == active_card_id
    assert target_work_map["ordering"] == ordering

    connection = sqlite3.connect(target / "control-plane.sqlite")
    try:
        assert connection.execute("SELECT count(*) FROM cards").fetchone()[0] == 27
        assert connection.execute("SELECT count(*) FROM runtimes").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM turns").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM terminal_runtime").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM resource_overrides").fetchone()[0] == 0
    finally:
        connection.close()

    target_dashboard = json.loads((target / "dashboard.json").read_text(encoding="utf-8"))
    rows = [
        row
        for workspace in target_dashboard["workspaces"]
        for row in workspace["initiatives"]
    ]
    assert len(rows) == 27
    assert all(not row["artifacts"] and not row["blockers"] for row in rows)
    assert all(row["sessions"][0].startswith("visual-snapshot-") for row in rows)


def test_snapshot_does_not_revive_active_child_of_archived_parent(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    store = Store(source / "control-plane.sqlite")
    store.initialize()
    store.create_card(
        name="archived root",
        agent="codex",
        cwd="/workspace/example",
        card_id="card::archived-root",
        launch_token="root-launch",
        idempotency_key="root",
        open_tab=False,
        created_at=now,
    )
    store.create_card(
        name="active child",
        agent="codex",
        cwd="/workspace/example",
        parent_id="card::archived-root",
        card_id="card::active-child",
        launch_token="child-launch",
        idempotency_key="child",
        open_tab=False,
        created_at=now,
    )
    with store.transaction() as connection:
        connection.execute(
            "UPDATE cards SET work_state='archived',runtime_policy='hibernated',"
            "archived_at=?,agent_activity=NULL,activity_reason=NULL,"
            "activity_since=NULL WHERE id='card::archived-root'",
            (now,),
        )
    (source / "dashboard.json").write_text(
        json.dumps(
            {
                "generated_at": now,
                "workspaces": [
                    {
                        "name": "example",
                        "cwd": "/workspace/example",
                        "initiatives": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    analysis_path = tmp_path / "analysis.json"
    analysis_path.write_text(
        json.dumps(
            {
                "work_map_snapshot": {
                    "run_id": "ancestry-test",
                    "projects": [],
                    "family_assessments": [],
                    "relations": [],
                    "portfolio_suggestions": [],
                }
            }
        ),
        encoding="utf-8",
    )
    target = tmp_path / "target"
    subprocess.run(
        [
            sys.executable,
            str(REPO / "test" / "testbox" / "seed_snapshot.py"),
            str(source),
            str(target),
            str(analysis_path),
        ],
        check=True,
    )
    connection = sqlite3.connect(target / "control-plane.sqlite")
    try:
        assert connection.execute("SELECT count(*) FROM cards").fetchone()[0] == 0
    finally:
        connection.close()

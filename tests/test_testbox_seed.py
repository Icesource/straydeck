import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_visual_seed_models_realistic_card_families_and_attention(tmp_path):
    subprocess.run(
        [sys.executable, str(ROOT / "test/testbox/seed.py"), str(tmp_path)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )

    config = json.loads((tmp_path / "config.json").read_text())
    dashboard = json.loads((tmp_path / "dashboard.json").read_text())
    cards = [
        item
        for workspace in dashboard["workspaces"]
        for item in workspace["initiatives"]
    ]
    roots = [item for item in cards if not item.get("parent_id")]
    children = [item for item in cards if item.get("parent_id")]

    assert config["mock_scenario"] is True
    assert config["main_workspaces"] == [
        "claude-stray", "desktop-shell", "control-plane",
    ]
    assert len(cards) == 27
    assert len(roots) == 12
    assert len(children) == 15
    assert {item["agent_activity"] for item in cards} == {
        "needs_user", "done_unread", "running", "idle",
    }
    triage = config["triage_snapshot"]
    assert triage["state"] == "current"
    assert len(triage["items"]) == 27
    assert {item["lane"] for item in triage["items"]} == {
        "now", "keep", "later",
    }
    by_triage_id = {item["card_id"]: item for item in triage["items"]}
    assert by_triage_id["card::mock-macos"]["lane"] == "now"
    assert "4 次查看未推进不是降权证据" in by_triage_id["card::mock-macos"]["rationale"]
    assert by_triage_id["card::mock-reading"]["lane"] == "later"
    assert by_triage_id["card::mock-reading"]["focus_suggestion"] == "remove"

    parent = next(item for item in cards if item["id"] == "card::mock-unified-ux")
    child = next(item for item in cards if item["id"] == "card::mock-ux-island")
    assert parent["agent_activity"] == "idle"
    assert child["parent_id"] == parent["id"]
    assert child["agent_activity"] == "needs_user"

    connection = sqlite3.connect(tmp_path / "control-plane.sqlite")
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        "SELECT id,parent_id,agent_activity FROM cards ORDER BY created_at,id"
    ).fetchall()
    workbench = connection.execute(
        "SELECT open_card_ids,active_card_id FROM workbench_state "
        "WHERE profile='default'"
    ).fetchone()
    assert len(rows) == 27
    assert sum(bool(row["parent_id"]) for row in rows) == 15
    assert workbench["active_card_id"] == "card::mock-macos"
    assert json.loads(workbench["open_card_ids"]) == [
        "card::mock-macos",
        "card::mock-lifecycle",
        "card::mock-island-l2",
        "card::mock-performance",
        "card::mock-reading",
    ]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        test_visual_seed_models_realistic_card_families_and_attention(
            Path(directory)
        )
    print("test_testbox_seed: PASS")

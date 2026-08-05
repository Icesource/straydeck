import sys
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
from _delivery_map_pipeline import Coordinator, family_for_card


def card(stamp, signal="none", reason=""):
    return {
        "id": "card", "resource_map_signal_at": stamp,
        "resource_map_signal": signal, "resource_map_reason": reason,
    }


def test_refresh_signals_coalesce_and_keep_latest_reason(tmp_path):
    coordinator = Coordinator(tmp_path, clock=lambda: 100)
    coordinator.observe("root", [card("one", "refresh", "new MR")])
    coordinator.observe("root", [card("two", "refresh", "dependency changed")])

    due = coordinator.due("root")

    assert due["signal"] == "refresh"
    assert due["reason"] == "dependency changed"
    coordinator.mark_dispatched("root")
    assert coordinator.due("root") is None


def test_none_signal_gets_one_quiet_fallback_not_a_recurring_job(tmp_path):
    now = [0.0]
    coordinator = Coordinator(tmp_path, clock=lambda: now[0], quiet_seconds=2700)
    coordinator.observe("root", [card("one")])
    now[0] = 2699
    assert coordinator.due("root") is None
    now[0] = 2700
    assert coordinator.due("root") == {
        "root_card_id": "root", "signal": "refresh",
        "reason": "任务家族静默 45 分钟后兜底整理", "fallback": True,
    }
    coordinator.mark_dispatched("root")
    now[0] = 10000
    assert coordinator.due("root") is None


def test_new_activity_resets_quiet_clock_and_inactive_state_is_removed(tmp_path):
    now = [0.0]
    coordinator = Coordinator(tmp_path, clock=lambda: now[0], quiet_seconds=100)
    coordinator.observe("root", [card("one")])
    now[0] = 90
    coordinator.observe("root", [card("two")])
    now[0] = 150
    assert coordinator.due("root") is None
    coordinator.forget_inactive(set())
    now[0] = 1000
    assert coordinator.due("root") is None


def test_family_scope_uses_stable_card_tree_not_session_order():
    states = [
        {"id": "other", "created_at": "0"},
        {"id": "child-b", "parent_id": "root", "created_at": "3"},
        {"id": "root", "created_at": "1"},
        {"id": "grandchild", "parent_id": "child-a", "created_at": "4"},
        {"id": "child-a", "parent_id": "root", "created_at": "2"},
    ]

    root, family = family_for_card(states, "grandchild")

    assert root["id"] == "root"
    assert [row["id"] for row in family] == [
        "root", "child-a", "child-b", "grandchild",
    ]


def test_unchanged_observation_does_not_rewrite_coordinator_state(tmp_path, monkeypatch):
    coordinator = Coordinator(tmp_path, clock=lambda: 100)
    saves = []
    original = coordinator._save
    monkeypatch.setattr(
        coordinator, "_save",
        lambda value: (saves.append(value), original(value))[1],
    )

    coordinator.observe("root", [card("one")])
    coordinator.observe("root", [card("one")])
    coordinator.forget_inactive({"root"})

    assert len(saves) == 1

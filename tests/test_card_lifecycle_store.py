from __future__ import annotations

import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))

from _control_plane import Store  # noqa: E402


@pytest.fixture
def store(tmp_path):
    value = Store(tmp_path / "control-plane.sqlite")
    value.initialize()
    return value


def make_card(store):
    created = store.create_card(
        name="lifecycle", idempotency_key="create-lifecycle")
    return created["card_id"]


def bind(store, card_id, sid, path, source="startup"):
    return store.bind_session(
        card_id=card_id, sid=sid, agent="codex", source=source,
        transcript_path=str(path), event_id=f"bind::{sid}")


def runtime(store, card_id):
    card = store.card(card_id)
    return store.register_runtime(
        card_id=card_id, generation=card["generation"], agent="codex",
        driver_pid=1234, driver_started_at="Mon Aug 11 10:00:00 2026",
        holder_id="holder::one", runtime_nonce="nonce::one",
        event_id="runtime::ready")


def test_new_card_has_one_authoritative_two_level_state(store):
    card = store.card(make_card(store))
    assert (card["work_state"], card["agent_activity"],
            card["activity_reason"]) == (
        "active", "needs_user", "first_prompt")
    assert card["revision"] == 1


def test_raw_sid_is_alias_but_cannot_replace_durable_conversation(store, tmp_path):
    card_id = make_card(store)
    first = bind(store, card_id, "durable-sid", tmp_path / "rollout-first.jsonl")
    current = store.card(card_id)
    assert first["conversation_id"] == current["current_conversation_id"]

    raw = store.bind_session(
        card_id=card_id, sid="ephemeral-worker", agent="codex",
        source="resume", transcript_path=None, event_id="bind::ephemeral")
    current = store.card(card_id)
    assert raw["conversation_id"] is None
    assert current["current_session_id"] == "durable-sid"
    assert current["current_conversation_id"] == first["conversation_id"]


def test_clear_keeps_card_and_runtime_but_creates_conversation(store, tmp_path):
    card_id = make_card(store)
    first = bind(store, card_id, "sid-one", tmp_path / "rollout-one.jsonl")
    active_runtime = runtime(store, card_id)
    store.apply_lifecycle(
        card_id, "TurnStarted", runtime_id=active_runtime["id"],
        turn_id="turn::one", event_id="turn::one::start")

    second = bind(
        store, card_id, "sid-two", tmp_path / "rollout-two.jsonl", "clear")
    card = store.card(card_id)
    assert second["conversation_id"] != first["conversation_id"]
    assert card["id"] == card_id
    assert card["current_conversation_id"] == second["conversation_id"]
    assert (card["agent_activity"], card["activity_reason"]) == (
        "needs_user", "first_prompt")
    assert card["runtimes"][-1]["stopped_at"] is None
    assert card["turns"][-1]["outcome"] == "interrupted"


def test_late_turn_completion_cannot_overwrite_new_running_turn(store, tmp_path):
    card_id = make_card(store)
    bind(store, card_id, "sid-one", tmp_path / "rollout-one.jsonl")
    active_runtime = runtime(store, card_id)
    store.apply_lifecycle(
        card_id, "TurnStarted", runtime_id=active_runtime["id"],
        turn_id="turn::old", event_id="old::start")
    store.apply_lifecycle(
        card_id, "TurnStarted", runtime_id=active_runtime["id"],
        turn_id="turn::new", event_id="new::start")
    store.apply_lifecycle(
        card_id, "TurnCompleted", runtime_id=active_runtime["id"],
        turn_id="turn::old", event_id="old::late-stop")
    card = store.card(card_id)
    assert card["agent_activity"] == "running"
    assert card["activity_turn_id"] == "turn::new"


def test_completion_recovers_turn_when_start_event_was_before_cutover(store, tmp_path):
    card_id = make_card(store)
    bind(store, card_id, "sid-cutover", tmp_path / "rollout-cutover.jsonl")
    active_runtime = runtime(store, card_id)

    store.apply_lifecycle(
        card_id, "TurnCompleted", runtime_id=active_runtime["id"],
        turn_id="turn::cutover", event_id="cutover::complete")

    card = store.card(card_id)
    recovered = card["turns"][-1]
    assert (card["agent_activity"], card["activity_turn_id"]) == (
        "done_unread", "turn::cutover")
    assert recovered["id"] == "turn::cutover"
    assert recovered["runtime_id"] == active_runtime["id"]
    assert recovered["outcome"] == "completed"
    assert store.audit()["ok"] is True


def test_missing_old_completion_cannot_overwrite_current_running_turn(store, tmp_path):
    card_id = make_card(store)
    bind(store, card_id, "sid-current", tmp_path / "rollout-current.jsonl")
    active_runtime = runtime(store, card_id)
    store.apply_lifecycle(
        card_id, "TurnStarted", runtime_id=active_runtime["id"],
        turn_id="turn::current", event_id="current::start")

    store.apply_lifecycle(
        card_id, "TurnCompleted", runtime_id=active_runtime["id"],
        turn_id="turn::missing-old", event_id="missing-old::complete")

    card = store.card(card_id)
    assert (card["agent_activity"], card["activity_turn_id"]) == (
        "running", "turn::current")
    assert {row["id"] for row in card["turns"]} == {"turn::current"}


def test_session_end_and_legacy_idle_hook_cannot_create_idle(store):
    card_id = make_card(store)
    store.record_attention(
        card_id=card_id, sid=None, phase="ended", event_id="session-end")
    store.record_attention(
        card_id=card_id, sid=None, phase="idle", event_id="session-start")
    assert store.card(card_id)["agent_activity"] == "needs_user"
    store.apply_lifecycle(card_id, "CardIdled", event_id="user::idle")
    assert store.card(card_id)["agent_activity"] == "idle"


def test_delete_is_permanent_tombstone_and_enqueues_cleanup(store):
    card_id = make_card(store)
    deleted = store.apply_lifecycle(card_id, "CardDeleted", event_id="delete")
    assert deleted["deleted_at"]
    assert card_id not in {card["id"] for card in store.cards()}
    with store.connection() as con:
        assert con.execute(
            "SELECT state FROM cleanup_jobs WHERE card_id=?", (card_id,)
        ).fetchone()[0] == "pending"
    unchanged = store.apply_lifecycle(
        card_id, "CardReactivated", event_id="late")
    assert unchanged["deleted_at"] == deleted["deleted_at"]
    assert store.events(card_id)[0]["type"] == "DeletedCardEventIgnored"


def test_exact_driver_exit_converges_running_to_needs_user(store, tmp_path):
    card_id = make_card(store)
    bind(store, card_id, "sid-driver", tmp_path / "rollout-driver.jsonl")
    active_runtime = runtime(store, card_id)
    store.apply_lifecycle(
        card_id, "TurnStarted", runtime_id=active_runtime["id"],
        turn_id="turn::driver", event_id="driver::turn-started")

    result = store.reconcile_agent_runtimes(set())

    card = store.card(card_id)
    assert result == {"observed": 1, "exited": 1}
    assert (card["agent_activity"], card["activity_reason"]) == (
        "needs_user", "agent_exited")
    assert card["runtimes"][0]["stopped_at"]
    assert card["turns"][0]["outcome"] == "interrupted"


def test_exact_holder_exit_allows_immediate_replacement_runtime(store, tmp_path):
    card_id = make_card(store)
    bind(store, card_id, "sid-upgrade", tmp_path / "rollout-upgrade.jsonl")
    old_runtime = runtime(store, card_id)

    assert store.record_driver_exit(
        "holder::one", reason="explicit Agent upgrade",
    ) == 1
    card = store.card(card_id)
    replacement = store.register_runtime(
        card_id=card_id, generation=card["generation"], agent="codex",
        driver_pid=5678, driver_started_at="Mon Aug 11 11:00:00 2026",
        holder_id="holder::two", runtime_nonce="nonce::two",
        event_id="runtime::replacement",
    )

    card = store.card(card_id)
    assert old_runtime["id"] != replacement["id"]
    assert card["runtimes"][0]["stopped_at"]
    assert card["runtimes"][1]["stopped_at"] is None
    assert card["agent_activity"] == "needs_user"
    assert store.audit()["ok"] is True


def test_failed_launch_attempt_returns_running_card_to_needs_user(store):
    created = store.create_card(
        name="failed launch", idempotency_key="failed-launch",
    )
    store.apply_lifecycle(
        created["card_id"], "LaunchRequested", event_id="launch::requested",
    )
    store.advance_attempt(
        created["attempt_id"], created["generation"], "failed",
        error_code="holder_failed", event_id="launch::failed",
    )
    card = store.card(created["card_id"])
    assert (card["agent_activity"], card["activity_reason"]) == (
        "needs_user", "launch_failed")

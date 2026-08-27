import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "bin"))

import _attention
from _control_plane import Store
import _turn_interrupt


def _running_codex(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    made = store.create_card(name="Esc", agent="codex", cwd="/repo",
                             idempotency_key="esc-card")
    store.bind_session(sid="sid-esc", agent="codex", source="startup",
                       card_id=made["card_id"], event_id="bind-esc")
    runtime = store.register_runtime(
        card_id=made["card_id"], generation=made["generation"], agent="codex",
        driver_pid=42, driver_started_at="now", holder_id="holder::esc",
        runtime_nonce="nonce", event_id="runtime-esc",
    )
    store.apply_lifecycle(made["card_id"], "TurnStarted",
                          runtime_id=runtime["id"], turn_id="turn-esc",
                          event_id="turn-started")
    return store, made["card_id"]


def test_esc_candidate_confirms_abort_without_stop_hook(tmp_path):
    store, card_id = _running_codex(tmp_path)
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text(json.dumps({
        "type": "event_msg",
        "payload": {"type": "turn_aborted", "turn_id": "turn-esc"},
    }) + "\n")
    result = _turn_interrupt.confirm_candidate(
        store, sid="sid-esc", transcript_resolver=lambda _sid: str(rollout),
        task_state=_attention.codex_task_state,
        event_id="interrupt-request", timeout=0,
    )
    assert result["confirmed"] is True
    state = store.public_state(card_id)
    assert state["attention_phase"] == "needs_user"
    assert state["card"]["activity_reason"] == "interrupted"
    assert state["card"]["runtimes"][-1]["stopped_at"] is None
    assert state["card"]["turns"][-1]["outcome"] == "interrupted"
    assert [event["type"] for event in store.events(card_id, limit=5)][:2] == [
        "TurnInterrupted", "TurnInterruptRequested",
    ]


def test_esc_candidate_without_abort_never_changes_running_turn(tmp_path):
    store, card_id = _running_codex(tmp_path)
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text("")
    result = _turn_interrupt.confirm_candidate(
        store, sid="sid-esc", transcript_resolver=lambda _sid: str(rollout),
        task_state=_attention.codex_task_state,
        event_id="interrupt-request", timeout=0,
    )
    assert result == {"ok": True, "confirmed": False, "reason": "not_aborted"}
    assert store.public_state(card_id)["attention_phase"] == "running"


def test_esc_candidate_waits_for_abort_appended_after_keypress(tmp_path):
    store, card_id = _running_codex(tmp_path)
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text("")
    observed = iter([None, "aborted"])

    result = _turn_interrupt.confirm_candidate(
        store, sid="sid-esc", transcript_resolver=lambda _sid: str(rollout),
        task_state=lambda _path, _turn: next(observed),
        event_id="interrupt-request", timeout=1,
        monotonic=iter([0, 0]).__next__, sleep=lambda _seconds: None,
    )

    assert result["confirmed"] is True
    assert store.public_state(card_id)["card"]["turns"][-1]["outcome"] == "interrupted"

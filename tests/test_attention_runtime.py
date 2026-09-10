"""Serve-owned Attention scheduling keeps unresolved hooks off UI reads."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from unittest import mock
from types import SimpleNamespace


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
import pytest
import _attention  # noqa: E402
from _control_plane import Store  # noqa: E402
from _driver_identity import exact_runtime_nonce  # noqa: E402
import serve  # noqa: E402


def _reset_scheduler_state():
    serve._ATTENTION_DRAIN_STATE.update(
        pending_mtime_ns=-1,
        deferred_files=set(),
        retry_at=0.0,
    )


def _proof(created, *, sid=None, pid=701, holder="holder::test"):
    def resolve(envelope):
        if sid and envelope.get("sid") != sid:
            return None
        return {
        "card_id": created["card_id"],
        "generation": created["generation"],
        "holder_id": holder,
        "agent": "codex",
        "driver_pid": pid,
        "driver_started_at": "Mon Aug 11 10:00:01 2026",
        "proof": "current_holder",
        }
    return resolve


def test_enqueue_mutates_pending_generation_only_when_json_is_published(
        tmp_path, monkeypatch):
    pending = tmp_path / "hook-inbox" / "attention" / "pending"
    pending.mkdir(parents=True)
    baseline_ns = 1_000_000_000
    _attention.os.utime(pending, ns=(baseline_ns, baseline_ns))
    real_replace = _attention.os.replace
    observed = {}

    def replace(source, target):
        observed["pending_mtime_before_publish"] = pending.stat().st_mtime_ns
        observed["source_parent"] = str(Path(source).parent)
        return real_replace(source, target)

    monkeypatch.setattr(_attention.os, "replace", replace)
    _attention.enqueue(
        tmp_path, sid="sid-atomic", agent="codex",
        event="Stop", status="done_unread", event_id="atomic-publish",
    )

    assert observed["pending_mtime_before_publish"] == baseline_ns
    assert observed["source_parent"] != str(pending)
    assert len(list(pending.glob("*.json"))) == 1


def test_unchanged_unbound_spool_is_not_reparsed(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    store.initialize()
    _attention.enqueue(
        tmp_path, sid="sid-external", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="external-turn",
    )
    _reset_scheduler_state()
    real_drain = serve._attention.drain
    with (
        mock.patch.object(serve, "CACHE_DIR", tmp_path),
        mock.patch.object(serve, "_control_store", return_value=store),
        mock.patch.object(serve, "_bind_captured_sessions", return_value=[]),
        mock.patch.object(
            serve._attention, "drain", wraps=real_drain,
        ) as drain,
    ):
        first = serve._drain_attention_inbox(retry_deferred=True)
        second = serve._drain_attention_inbox()

    assert first["deferred"] == 1
    assert second["deferred"] == 0
    assert drain.call_count == 1


def test_new_bound_event_bypasses_remembered_unbound_files(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="Bound 卡", agent="codex", cwd="/repo",
        idempotency_key="bound-card",
    )
    store.bind_session(
        sid="sid-bound", agent="codex", source="external",
        card_id=created["card_id"], event_id="bind-bound-card",
    )
    _attention.enqueue(
        tmp_path, sid="sid-external", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="external-turn",
    )
    _reset_scheduler_state()
    with (
        mock.patch.object(serve, "CACHE_DIR", tmp_path),
        mock.patch.object(serve, "_control_store", return_value=store),
        mock.patch.object(serve, "_bind_captured_sessions", return_value=[]),
        mock.patch.object(
            serve, "_attention_holder_identity_resolver",
            return_value=_proof(created, sid="sid-bound"),
        ),
    ):
        serve._drain_attention_inbox(retry_deferred=True)
        _attention.enqueue(
            tmp_path, sid="sid-bound", agent="codex",
            event="UserPromptSubmit", status="running",
            event_id="bound-turn",
        )
        result = serve._drain_attention_inbox()

    assert result["applied"] == 1
    assert store.public_state(created["card_id"])["attention_phase"] == "running"


def test_candidate_stop_uses_short_owner_retry_instead_of_unbound_cadence(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="候选 Stop 卡", agent="codex", cwd="/repo",
        idempotency_key="candidate-stop-card",
    )
    store.bind_session(
        sid="sid-candidate-stop", agent="codex", source="external",
        card_id=created["card_id"], event_id="bind-candidate-stop",
    )
    transcript = tmp_path / "candidate-stop.jsonl"
    transcript.write_text(json.dumps({
        "type": "event_msg",
        "payload": {"type": "task_started", "turn_id": "turn-candidate"},
    }) + "\n")
    _attention.enqueue(
        tmp_path, sid="sid-candidate-stop", agent="codex",
        event="Stop", status="done_unread", event_id="candidate-stop",
        transcript_path=str(transcript), turn_id="turn-candidate",
    )
    _reset_scheduler_state()
    before = time.monotonic()
    with (
        mock.patch.object(serve, "CACHE_DIR", tmp_path),
        mock.patch.object(serve, "_control_store", return_value=store),
        mock.patch.object(serve, "_bind_captured_sessions", return_value=[]),
        mock.patch.object(
            serve, "_attention_holder_identity_resolver",
            return_value=_proof(created, sid="sid-candidate-stop"),
        ),
    ):
        result = serve._drain_attention_inbox(retry_deferred=True)

    assert result["deferred"] == 1
    assert before < serve._ATTENTION_DRAIN_STATE["retry_at"] <= (
        before + _attention.CODEX_STOP_SETTLE_SECS + 0.5
    )


def test_single_codex_stop_is_rechecked_when_task_complete_arrives_late(
        tmp_path, monkeypatch):
    """One Stop must survive the render-to-task_complete durability gap."""
    monkeypatch.setattr(_attention, "CODEX_STOP_SETTLE_SECS", 0)
    monkeypatch.setattr(_attention, "CODEX_STOP_CONFIRM_SECS", 15)
    monkeypatch.setattr(_attention, "CODEX_STOP_RETRY_SECS", 1)
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="延迟完成卡", agent="codex", cwd="/repo",
        idempotency_key="late-task-complete",
    )
    store.bind_session(
        sid="sid-late-complete", agent="codex", source="external",
        card_id=created["card_id"], event_id="bind-late-complete",
    )
    runtime = store.register_runtime(
        card_id=created["card_id"], generation=created["generation"],
        agent="codex", driver_pid=701,
        driver_started_at="Mon Aug 11 10:00:01 2026",
        holder_id="holder::late-complete", runtime_nonce=exact_runtime_nonce(
            generation=created["generation"], agent="codex", driver_pid=701,
            driver_started_at="Mon Aug 11 10:00:01 2026",
            holder_id="holder::late-complete",
        ),
        event_id="runtime-late-complete",
    )
    turn_id = "turn-late-complete"
    store.apply_lifecycle(
        created["card_id"], "TurnStarted",
        runtime_id=runtime["id"], turn_id=turn_id,
        event_id="start-late-complete",
    )
    transcript = tmp_path / "late-complete.jsonl"
    transcript.write_text(json.dumps({
        "type": "event_msg",
        "payload": {"type": "task_started", "turn_id": turn_id},
    }) + "\n")
    _attention.enqueue(
        tmp_path, sid="sid-late-complete", agent="codex",
        event="Stop", status="done_unread", event_id="stop-late-complete",
        transcript_path=str(transcript), turn_id=turn_id,
    )
    _reset_scheduler_state()
    with (
        mock.patch.object(serve, "CACHE_DIR", tmp_path),
        mock.patch.object(serve, "_control_store", return_value=store),
        mock.patch.object(serve, "_bind_captured_sessions", return_value=[]),
        mock.patch.object(
            serve, "_attention_holder_identity_resolver",
            return_value=_proof(
                created, sid="sid-late-complete", holder="holder::late-complete",
            ),
        ),
    ):
        first = serve._drain_attention_inbox(retry_deferred=True)
        assert first["deferred"] == 1
        assert store.public_state(created["card_id"])["attention_phase"] == "running"

        with transcript.open("a") as handle:
            handle.write(json.dumps({
                "type": "event_msg",
                "payload": {"type": "task_complete", "turn_id": turn_id},
            }) + "\n")
        # Model the next owner tick after the short retry deadline. No second
        # Hook is enqueued: the original Stop is the durable wake-up.
        serve._ATTENTION_DRAIN_STATE["retry_at"] = 0.0
        second = serve._drain_attention_inbox()

    assert second["applied"] == 1
    assert store.public_state(created["card_id"])["attention_phase"] == "done_unread"
    assert not list((tmp_path / "hook-inbox" / "attention" / "pending").glob("*.json"))


def test_codex_stop_without_hook_path_uses_serve_transcript_resolver(
        tmp_path, monkeypatch):
    monkeypatch.setattr(_attention, "CODEX_STOP_SETTLE_SECS", 0)
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="恢复会话卡", agent="codex", cwd="/repo",
        idempotency_key="resume-without-hook-path",
    )
    store.bind_session(
        sid="sid-resumed", agent="codex", source="resume",
        card_id=created["card_id"], event_id="bind-resumed",
    )
    active_runtime = store.register_runtime(
        card_id=created["card_id"], generation=created["generation"],
        agent="codex", driver_pid=701,
        driver_started_at="Mon Aug 11 10:00:01 2026",
        holder_id="holder::resume", runtime_nonce="resume",
        event_id="runtime-resumed",
    )
    store.apply_lifecycle(
        created["card_id"], "TurnStarted",
        runtime_id=active_runtime["id"], turn_id="turn-resumed",
        event_id="start-resumed",
    )
    transcript = tmp_path / "original-rollout.jsonl"
    transcript.write_text(json.dumps({
        "type": "event_msg",
        "payload": {"type": "task_started", "turn_id": "turn-resumed"},
    }) + "\n")
    _attention.enqueue(
        tmp_path, sid="sid-resumed", agent="codex",
        event="Stop", status="done_unread", event_id="stop-resumed",
        turn_id="turn-resumed",
    )
    resolved = []

    result = _attention.drain(
        tmp_path, store,
        transcript_resolver=lambda sid: (
            resolved.append(sid) or str(transcript)
        ),
    )

    assert resolved == ["sid-resumed"]
    assert result["deferred"] == 1
    assert store.public_state(created["card_id"])["attention_phase"] == "running"
    assert any(
        event["type"] == "CandidateStopIgnored"
        for event in store.events(created["card_id"], limit=20)
    )

    with transcript.open("a") as handle:
        handle.write(json.dumps({
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": "turn-resumed"},
        }) + "\n")
    _attention.enqueue(
        tmp_path, sid="sid-resumed", agent="codex",
        event="Stop", status="done_unread", event_id="stop-resumed",
        turn_id="turn-resumed",
    )
    result = _attention.drain(
        tmp_path, store, transcript_resolver=lambda _sid: str(transcript),
    )

    assert result["applied"] == 1
    state = store.public_state(created["card_id"])
    assert state["attention_phase"] == "done_unread"
    assert state["card"]["sessions"][0]["transcript_path"] == str(transcript)


def test_codex_ephemeral_historical_alias_cannot_own_card_attention(
        tmp_path, monkeypatch):
    """0.150+ helper threads cannot replace the rollout-backed user Turn."""
    monkeypatch.setattr(_attention, "CODEX_STOP_SETTLE_SECS", 0)
    monkeypatch.setattr(
        _attention, "CODEX_HISTORICAL_ALIAS_CONFIRM_SECS", 0, raising=False,
    )
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="内部线程隔离卡", agent="codex", cwd="/repo",
        idempotency_key="codex-ephemeral-historical-alias",
    )
    transcript = tmp_path / "canonical-rollout.jsonl"
    transcript.write_text(json.dumps({
        "type": "event_msg",
        "payload": {"type": "task_started", "turn_id": "turn-user"},
    }) + "\n")
    store.bind_session(
        sid="sid-canonical", agent="codex", source="startup",
        card_id=created["card_id"], transcript_path=str(transcript),
        event_id="bind-canonical",
    )
    proof = _proof(created)
    resolve_transcript = lambda _sid: str(transcript)

    _attention.enqueue(
        tmp_path, sid="sid-canonical", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="user-turn", turn_id="turn-user",
        transcript_path=str(transcript),
    )
    assert _attention.drain(
        tmp_path, store, identity_resolver=proof,
        transcript_resolver=resolve_transcript,
    )["applied"] == 1

    # Codex 0.150+ can run a hidden system/helper thread under the same exact
    # foreground driver. Its raw SID has no rollout and its Hook turn id never
    # appears in the canonical transcript.
    _attention.enqueue(
        tmp_path, sid="sid-helper", agent="codex",
        event="SessionStart", status="idle", session_source="resume",
        event_id="helper-session-start",
    )
    _attention.drain(
        tmp_path, store, identity_resolver=proof,
        transcript_resolver=resolve_transcript,
    )
    assert store.card(created["card_id"])["current_session_id"] == "sid-canonical"

    _attention.enqueue(
        tmp_path, sid="sid-helper", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="helper-turn-start", turn_id="turn-helper",
    )
    started = _attention.drain(
        tmp_path, store, identity_resolver=proof,
        transcript_resolver=resolve_transcript,
    )
    assert started["deduplicated"] == 1
    state = store.public_state(created["card_id"])
    assert state["attention_phase"] == "running"
    assert state["card"]["activity_turn_id"] == "turn-user"
    assert {row["id"] for row in state["card"]["turns"]} == {"turn-user"}

    _attention.enqueue(
        tmp_path, sid="sid-helper", agent="codex",
        event="Stop", status="done_unread",
        event_id="helper-turn-stop", turn_id="turn-helper",
    )
    stopped = _attention.drain(
        tmp_path, store, identity_resolver=proof,
        transcript_resolver=resolve_transcript,
    )
    assert stopped["deduplicated"] == 1
    assert not list(
        (tmp_path / "hook-inbox" / "attention" / "rejected").glob("*.json")
    )

    with transcript.open("a") as handle:
        handle.write(json.dumps({
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": "turn-user"},
        }) + "\n")
    _attention.enqueue(
        tmp_path, sid="sid-canonical", agent="codex",
        event="Stop", status="done_unread",
        event_id="user-turn-stop", turn_id="turn-user",
    )
    assert _attention.drain(
        tmp_path, store, identity_resolver=proof,
        transcript_resolver=resolve_transcript,
    )["applied"] == 1

    state = store.public_state(created["card_id"])
    assert state["attention_phase"] == "done_unread"
    assert state["card"]["activity_turn_id"] == "turn-user"
    events = store.events(created["card_id"], limit=30)
    ignored = [
        event for event in events
        if event["type"] == "HistoricalAliasEventIgnored"
    ]
    assert {event["payload"]["hook_event"] for event in ignored} == {
        "UserPromptSubmit", "Stop",
    }


def test_codex_historical_alias_waits_for_and_accepts_exact_rollout_turn(
        tmp_path, monkeypatch):
    """A real resumed alias remains valid once its exact boundary is durable."""
    monkeypatch.setattr(_attention, "CODEX_STOP_SETTLE_SECS", 0)
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="合法别名卡", agent="codex", cwd="/repo",
        idempotency_key="codex-confirmed-historical-alias",
    )
    transcript = tmp_path / "confirmed-alias-rollout.jsonl"
    transcript.write_text("")
    store.bind_session(
        sid="sid-canonical", agent="codex", source="startup",
        card_id=created["card_id"], transcript_path=str(transcript),
        event_id="bind-confirmed-canonical",
    )
    store.bind_session(
        sid="sid-resumed-alias", agent="codex", source="resume",
        card_id=created["card_id"], event_id="bind-confirmed-alias",
    )
    assert store.card(created["card_id"])["current_session_id"] == "sid-canonical"

    _attention.enqueue(
        tmp_path, sid="sid-resumed-alias", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="confirmed-alias-start", turn_id="turn-confirmed",
    )
    first = _attention.drain(
        tmp_path, store, identity_resolver=_proof(created),
        transcript_resolver=lambda _sid: str(transcript),
    )
    assert first["deferred"] == 1

    transcript.write_text(json.dumps({
        "type": "event_msg",
        "payload": {"type": "task_started", "turn_id": "turn-confirmed"},
    }) + "\n")
    started = _attention.drain(
        tmp_path, store, identity_resolver=_proof(created),
        transcript_resolver=lambda _sid: str(transcript),
    )
    assert started["applied"] == 1
    state = store.public_state(created["card_id"])
    assert state["attention_phase"] == "running"
    assert state["card"]["activity_turn_id"] == "turn-confirmed"

    with transcript.open("a") as handle:
        handle.write(json.dumps({
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": "turn-confirmed"},
        }) + "\n")
    _attention.enqueue(
        tmp_path, sid="sid-resumed-alias", agent="codex",
        event="Stop", status="done_unread",
        event_id="confirmed-alias-stop", turn_id="turn-confirmed",
    )
    stopped = _attention.drain(
        tmp_path, store, identity_resolver=_proof(created),
        transcript_resolver=lambda _sid: str(transcript),
    )
    assert stopped["applied"] == 1
    state = store.public_state(created["card_id"])
    assert state["attention_phase"] == "done_unread"
    assert state["card"]["current_session_id"] == "sid-canonical"
    assert not any(
        event["type"] == "HistoricalAliasEventIgnored"
        for event in store.events(created["card_id"], limit=30)
    )


def test_codex_historical_alias_accepts_exact_rollout_abort(
        tmp_path, monkeypatch):
    monkeypatch.setattr(_attention, "CODEX_STOP_SETTLE_SECS", 0)
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="合法中断别名卡", agent="codex", cwd="/repo",
        idempotency_key="codex-confirmed-historical-alias-abort",
    )
    transcript = tmp_path / "confirmed-alias-abort.jsonl"
    transcript.write_text("\n".join(json.dumps(row) for row in (
        {
            "type": "event_msg",
            "payload": {"type": "task_started", "turn_id": "turn-abort"},
        },
        {
            "type": "event_msg",
            "payload": {"type": "turn_aborted", "turn_id": "turn-abort"},
        },
    )) + "\n")
    store.bind_session(
        sid="sid-canonical", agent="codex", source="startup",
        card_id=created["card_id"], transcript_path=str(transcript),
        event_id="bind-abort-canonical",
    )
    store.bind_session(
        sid="sid-resumed-alias", agent="codex", source="resume",
        card_id=created["card_id"], event_id="bind-abort-alias",
    )
    runtime = store.register_runtime(
        card_id=created["card_id"], generation=created["generation"],
        agent="codex", driver_pid=701,
        driver_started_at="Mon Aug 11 10:00:01 2026",
        holder_id="holder::test", runtime_nonce=exact_runtime_nonce(
            generation=created["generation"], agent="codex", driver_pid=701,
            driver_started_at="Mon Aug 11 10:00:01 2026",
            holder_id="holder::test",
        ),
        event_id="runtime-abort-alias",
    )
    store.apply_lifecycle(
        created["card_id"], "TurnStarted", runtime_id=runtime["id"],
        turn_id="turn-abort", event_id="start-abort-alias",
    )

    _attention.enqueue(
        tmp_path, sid="sid-resumed-alias", agent="codex",
        event="Stop", status="done_unread",
        event_id="confirmed-alias-abort", turn_id="turn-abort",
    )
    result = _attention.drain(
        tmp_path, store, identity_resolver=_proof(created),
        transcript_resolver=lambda _sid: str(transcript),
    )

    assert result["applied"] == 1
    state = store.public_state(created["card_id"])
    assert state["attention_phase"] == "needs_user"
    assert state["card"]["activity_reason"] == "interrupted"
    assert not list(
        (tmp_path / "hook-inbox" / "attention" / "rejected").glob("*.json")
    )


@pytest.mark.parametrize("boundary,error,outcome,reason,event_type", [
    ("turn_aborted", None, "interrupted", "interrupted", "TurnInterrupted"),
    ("task_complete", {"message": "model requires newer Codex"},
     "failed", "turn_failed", "TurnFailed"),
])
def test_codex_aborted_turn_returns_card_to_needs_user(
        tmp_path, monkeypatch, boundary, error, outcome, reason, event_type):
    monkeypatch.setattr(_attention, "CODEX_STOP_SETTLE_SECS", 0)
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="中断卡", agent="codex", cwd="/repo",
        idempotency_key="codex-aborted-turn",
    )
    store.bind_session(
        sid="sid-aborted", agent="codex", source="startup",
        card_id=created["card_id"], event_id="bind-aborted",
    )
    runtime = store.register_runtime(
        card_id=created["card_id"], generation=created["generation"],
        agent="codex", driver_pid=702,
        driver_started_at="Mon Aug 11 10:00:01 2026",
        holder_id="holder::aborted", runtime_nonce="aborted",
        event_id="runtime-aborted",
    )
    turn_id = "turn-aborted"
    store.apply_lifecycle(
        created["card_id"], "TurnStarted",
        runtime_id=runtime["id"], turn_id=turn_id,
        event_id="start-aborted",
    )
    transcript = tmp_path / "aborted-rollout.jsonl"
    transcript.write_text(json.dumps({
        "type": "event_msg",
        "payload": {"type": boundary, "turn_id": turn_id, "error": error},
    }) + "\n")
    _attention.enqueue(
        tmp_path, sid="sid-aborted", agent="codex",
        event="Stop", status="done_unread", event_id="stop-aborted",
        turn_id=turn_id, transcript_path=str(transcript),
    )

    result = _attention.drain(tmp_path, store)

    assert result["applied"] == 1
    state = store.public_state(created["card_id"])
    assert state["attention_phase"] == "needs_user"
    assert state["card"]["activity_reason"] == reason
    with store.connection() as con:
        turn = con.execute(
            "SELECT outcome,finished_at FROM turns WHERE id=?", (turn_id,),
        ).fetchone()
    assert turn["outcome"] == outcome
    assert turn["finished_at"]
    assert any(
        event["type"] == event_type
        for event in store.events(created["card_id"], limit=20)
    )


def test_exact_holder_identity_rebinds_a_card_when_codex_starts_a_new_rollout(
        tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="长期主卡", agent="codex", cwd="/repo",
        idempotency_key="long-card", launch_token="old-launch",
    )
    old_path = tmp_path / "rollout-old-sid.jsonl"
    old_path.write_text("")
    new_path = tmp_path / "rollout-new-sid.jsonl"
    new_path.write_text("")
    store.bind_session(
        sid="old-sid", agent="codex", source="startup",
        launch_token="old-launch", transcript_path=str(old_path),
        event_id="bind-old",
    )
    _attention.enqueue(
        tmp_path, sid="new-sid", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="new-rollout-turn",
        holder_pane="%7", driver_pgid=700, transcript_path=str(new_path),
    )

    result = _attention.drain(
        tmp_path, store,
        identity_resolver=_proof(created, sid="new-sid"),
    )

    assert result["applied"] == 1
    assert store.card(created["card_id"])["current_session_id"] == "new-sid"
    state = store.public_state(created["card_id"])
    assert state["attention_phase"] == "running"
    assert store.card_for_sid("old-sid") == created["card_id"]
    assert store.card_for_sid("new-sid") == created["card_id"]


def test_exact_driver_promotes_compat_raw_sid_to_conversation(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="启动竞态卡", agent="codex", cwd="/repo",
        idempotency_key="compat-raw-before-rollout", launch_token="compat-raw",
    )
    # Reproduce created-cards compatibility capture winning the race before
    # Codex has made its rollout path visible.
    store.bind_session(
        sid="sid-compat-raw", agent="codex", source="startup",
        launch_token="compat-raw", event_id="compat-raw-bind",
    )
    assert store.public_state(created["card_id"])["conversation_phase"] == "binding"
    transcript = tmp_path / "rollout-sid-compat-raw.jsonl"
    transcript.write_text("")
    _attention.enqueue(
        tmp_path, sid="sid-compat-raw", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="compat-raw-first-turn", transcript_path=str(transcript),
        turn_id="turn-compat-raw", holder_pane="%7", driver_pgid=700,
    )

    result = _attention.drain(
        tmp_path, store,
        identity_resolver=_proof(created, sid="sid-compat-raw"),
    )

    assert result["applied"] == 1
    state = store.public_state(created["card_id"])
    assert state["conversation_phase"] == "bound"
    assert state["card"]["current_conversation_id"]
    assert state["card"]["runtimes"][-1]["conversation_id"] == (
        state["card"]["current_conversation_id"]
    )


def test_existing_card_normalizes_upstream_startup_to_resume(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="长期主卡", agent="codex", cwd="/repo",
        idempotency_key="startup-rollover", launch_token="startup-rollover",
    )
    transcript = tmp_path / "rollout-origin.jsonl"
    transcript.write_text("")
    store.bind_session(
        sid="sid-origin", agent="codex", source="startup",
        launch_token="startup-rollover", transcript_path=str(transcript),
        event_id="bind-startup-origin",
    )
    _attention.enqueue(
        tmp_path, sid="sid-reconnected", agent="codex",
        event="SessionStart", status="idle", session_source="startup",
        event_id="startup-reconnected", holder_pane="%7", driver_pgid=700,
        transcript_path=str(transcript),
    )

    result = _attention.drain(
        tmp_path, store,
        identity_resolver=_proof(created, sid="sid-reconnected"),
    )

    assert result["applied"] == 1
    assert [(row["sid"], row["source"])
            for row in store.card(created["card_id"])["sessions"]] == [
        ("sid-origin", "startup"),
        ("sid-reconnected", "resume"),
    ]


def test_clear_replaces_only_session_context_and_resets_attention(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="长期工作面", agent="codex", cwd="/repo",
        idempotency_key="clear-card", launch_token="clear-launch",
    )
    before_path = tmp_path / "rollout-before-clear.jsonl"
    before_path.write_text("")
    after_path = tmp_path / "rollout-after-clear.jsonl"
    after_path.write_text("")
    store.bind_session(
        sid="sid-before-clear", agent="codex", source="startup",
        launch_token="clear-launch", transcript_path=str(before_path),
        event_id="bind-before-clear",
    )
    before = store.public_state(created["card_id"])
    _attention.enqueue(
        tmp_path, sid="sid-after-clear", agent="codex",
        event="SessionStart", status="idle", session_source="clear",
        event_id="clear-session-start", holder_pane="%7", driver_pgid=700,
        transcript_path=str(after_path),
    )

    result = _attention.drain(
        tmp_path, store,
        identity_resolver=_proof(created, sid="sid-after-clear"),
    )

    assert result["applied"] == 1
    state = store.public_state(created["card_id"])
    assert state["card"]["id"] == before["card"]["id"]
    assert state["card"]["generation"] == before["card"]["generation"]
    assert state["attempt"]["id"] == before["attempt"]["id"]
    assert state["card"]["current_session_id"] == "sid-after-clear"
    assert state["attention_phase"] == "needs_user"
    assert state["card"]["activity_reason"] == "first_prompt"
    sessions = state["card"]["sessions"]
    assert [(row["sid"], row["source"]) for row in sessions] == [
        ("sid-before-clear", "startup"),
        ("sid-after-clear", "clear"),
    ]

    _attention.enqueue(
        tmp_path, sid="sid-after-clear", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="first-turn-after-clear",
    )
    assert _attention.drain(
        tmp_path, store,
        identity_resolver=_proof(created, sid="sid-after-clear"),
    )["applied"] == 1
    assert store.public_state(created["card_id"])["attention_phase"] == "running"


def test_late_clear_start_repairs_source_without_rolling_back_newer_prompt(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="clear race 卡", agent="codex", cwd="/repo",
        idempotency_key="clear-race", launch_token="clear-race",
    )
    old_path = tmp_path / "rollout-old.jsonl"
    old_path.write_text("")
    new_path = tmp_path / "rollout-new.jsonl"
    new_path.write_text("")
    store.bind_session(
        sid="sid-old", agent="codex", launch_token="clear-race",
        transcript_path=str(old_path), event_id="bind-clear-race-old",
    )
    proof = _proof(created, sid="sid-new", pid=801, holder="holder::clear")
    _attention.enqueue(
        tmp_path, sid="sid-new", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="clear-race-prompt", holder_pane="%8", driver_pgid=800,
        transcript_path=str(new_path),
        observed_at="2026-08-10T04:00:01.000000Z",
    )
    assert _attention.drain(
        tmp_path, store, identity_resolver=proof,
    )["applied"] == 1
    assert store.card(created["card_id"])["sessions"][-1]["source"] == "resume"

    _attention.enqueue(
        tmp_path, sid="sid-new", agent="codex",
        event="SessionStart", status="idle", session_source="clear",
        event_id="clear-race-start", holder_pane="%8", driver_pgid=800,
        transcript_path=str(new_path),
        observed_at="2026-08-10T04:00:00.000000Z",
    )
    result = _attention.drain(tmp_path, store, identity_resolver=proof)

    assert result["deduplicated"] == 1
    state = store.public_state(created["card_id"])
    assert state["attention_phase"] == "running"
    assert state["card"]["current_session_id"] == "sid-new"
    assert state["card"]["sessions"][-1]["source"] == "clear"


def test_inherited_card_environment_cannot_replace_current_session_without_holder_proof(
        tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="长期主卡", agent="codex", cwd="/repo",
        idempotency_key="long-card", launch_token="old-launch",
    )
    store.bind_session(
        sid="driver-sid", agent="codex", source="startup",
        launch_token="old-launch", event_id="bind-driver",
    )
    _attention.enqueue(
        tmp_path, sid="worker-sid", agent="codex",
        event="SessionStart", status="idle", event_id="worker-start",
        card_id=created["card_id"], generation=created["generation"],
    )

    result = _attention.drain(tmp_path, store)

    assert result["deferred"] == 1
    assert store.card(created["card_id"])["current_session_id"] == "driver-sid"
    assert store.card_for_sid("worker-sid") is None


def test_attention_holder_resolver_requires_current_ledger_and_exact_driver(
        tmp_path, monkeypatch):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="长期主卡", agent="codex", cwd="/repo",
        idempotency_key="holder-card", launch_token="holder-launch",
    )
    store.bind_session(
        sid="old-sid", agent="codex", launch_token="holder-launch",
        event_id="bind-holder-old",
    )
    store.sync_terminal_runtime({
        "old-sid": {
            "route_key": "old-sid", "kind": "card",
            "card_id": created["card_id"], "generation": created["generation"],
            "session_id": "old-sid", "holder": "tmux",
            "holder_namespace": "stray", "name": "stray-old",
            "agent": "codex",
            "pid": 123, "port": 9000, "spawned_at": 1,
        },
    })
    migrated_runtime = store.register_runtime(
        card_id=created["card_id"], generation=created["generation"],
        agent="codex", driver_pid=701,
        driver_started_at="Mon Aug 11 10:00:01 2026",
        holder_id=store.terminal_holders(states=("active",))[0]["id"],
        # A pre-fix migration nonce deliberately differs from the unified
        # formula; exact adoption keeps already-deployed ledgers compatible.
        runtime_nonce="migration:holder:701:Mon Aug 11 10:00:01 2026",
        event_id="migration-runtime",
    )
    monkeypatch.setattr(serve.shutil, "which", lambda name: "/usr/bin/tmux")
    def run(argv, **_kwargs):
        if argv[0].endswith("tmux"):
            return SimpleNamespace(
                returncode=0, stdout="%7\tstray-old\t700\n", stderr="")
        return SimpleNamespace(
            returncode=0,
            stdout=(
                "700 1 Mon Aug 11 10:00:00 2026 /bin/zsh\n"
                "701 700 Mon Aug 11 10:00:01 2026 /usr/bin/codex\n"
            ), stderr="")
    monkeypatch.setattr(serve.subprocess, "run", run)
    resolve = serve._attention_holder_identity_resolver(store)

    identity = resolve({
        "holder_pane": "%7", "driver_pid": 701, "agent": "codex"})
    assert identity["card_id"] == created["card_id"]
    assert identity["generation"] == created["generation"]
    assert identity["proof"] == "current_holder"
    assert identity["driver_pid"] == 701
    assert identity["driver_started_at"] == "Mon Aug 11 10:00:01 2026"
    assert identity["holder_id"]
    assert identity["runtime_nonce"] == migrated_runtime["runtime_nonce"]
    assert resolve({"holder_pane": "%7", "driver_pid": 999}) is None
    assert resolve({"holder_pane": "%99", "driver_pid": 701}) is None

    # The migration nonce is not present in the Hook payload. Exact holder +
    # PID + process-start proof must adopt it instead of inventing a second
    # Runtime identity and quarantining a valid TurnStarted.
    _attention.enqueue(
        tmp_path, sid="old-sid", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="post-migration-turn", turn_id="turn-after-migration",
        holder_pane="%7", driver_pid=701,
    )
    result = _attention.drain(
        tmp_path, store, identity_resolver=resolve,
    )
    assert result["applied"] == 1
    state = store.public_state(created["card_id"])
    assert state["attention_phase"] == "running"
    assert state["card"]["activity_runtime_id"] == migrated_runtime["id"]
    assert state["card"]["activity_turn_id"] == "turn-after-migration"


def test_attention_holder_resolver_proves_typed_chat_without_a_card(
        tmp_path, monkeypatch):
    store = Store(tmp_path / "control-plane.sqlite")
    store.sync_terminal_runtime({
        "chat-sid": {
            "route_key": "chat-sid", "kind": "chat",
            "session_id": "chat-sid", "holder": "tmux",
            "holder_namespace": "stray", "name": "stray-chat",
            "agent": "codex", "pid": 123, "port": 9000,
            "spawned_at": 1,
        },
    })
    monkeypatch.setattr(serve.shutil, "which", lambda name: "/usr/bin/tmux")

    def run(argv, **_kwargs):
        if argv[0].endswith("tmux"):
            return SimpleNamespace(
                returncode=0, stdout="%9\tstray-chat\t900\n", stderr="",
            )
        return SimpleNamespace(
            returncode=0,
            stdout=(
                "900 1 Mon Aug 11 10:00:00 2026 /bin/zsh\n"
                "901 900 Mon Aug 11 10:00:01 2026 /usr/bin/codex\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(serve.subprocess, "run", run)
    resolve = serve._attention_holder_identity_resolver(store)

    identity = resolve({
        "holder_pane": "%9", "driver_pid": 901, "agent": "codex",
    })
    assert identity["kind"] == "chat"
    assert identity["tab_ref"] == "chat::codex"
    assert identity["session_id"] == "chat-sid"
    assert identity["proof"] == "current_holder"
    assert "card_id" not in identity
    assert store.snapshot()["counts"]["cards"] == 0


@pytest.mark.parametrize("error,expected_status", [
    (None, "done_unread"),
    ({"message": "model requires newer Codex"}, "needs_you"),
])
def test_typed_chat_hooks_drive_status_and_keep_codex_stop_boundary(
        tmp_path, monkeypatch, error, expected_status):
    store = Store(tmp_path / "control-plane.sqlite")

    def resolve(_envelope):
        return {
            "kind": "chat", "tab_ref": "chat::codex",
            "session_id": "chat-sid", "holder_id": "holder::chat",
            "agent": "codex", "proof": "current_holder",
        }

    _attention.enqueue(
        tmp_path, sid="chat-sid", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="chat-turn-start", turn_id="turn-chat",
    )
    started = _attention.drain(
        tmp_path, store, identity_resolver=resolve,
    )
    assert started["changed_sids"] == ["chat-sid"]
    status = _attention.read_statuses(tmp_path, {"chat-sid"})["chat-sid"]
    assert status["kind"] == "chat"
    assert status["card_id"] is None
    assert status["status"] == "running"
    assert store.snapshot()["counts"]["cards"] == 0

    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text(json.dumps({
        "type": "event_msg",
        "payload": {"type": "task_started", "turn_id": "turn-chat"},
    }) + "\n")
    _attention.enqueue(
        tmp_path, sid="chat-sid", agent="codex",
        event="Stop", status="done_unread", event_id="chat-stop",
        turn_id="turn-chat", transcript_path=str(rollout),
    )
    monkeypatch.setattr(_attention, "CODEX_STOP_SETTLE_SECS", 0)
    waiting = _attention.drain(
        tmp_path, store, identity_resolver=resolve,
    )
    assert waiting["deferred"] == 1
    assert store.system_tab_activity("chat::codex")["phase"] == "running"

    with rollout.open("a") as handle:
        handle.write(json.dumps({
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": "turn-chat", "error": error},
        }) + "\n")
    finished = _attention.drain(
        tmp_path, store, identity_resolver=resolve,
    )
    assert finished["changed_sids"] == ["chat-sid"]
    status = _attention.read_statuses(tmp_path, {"chat-sid"})["chat-sid"]
    assert status["status"] == expected_status
    assert status["tab_ref"] == "chat::codex"
    assert store.snapshot()["counts"]["cards"] == 0


def test_chat_helper_hooks_never_rebind_or_change_activity(tmp_path, monkeypatch):
    store = Store(tmp_path / "control-plane.sqlite")
    store.record_system_tab_activity(
        tab_ref="chat::codex", session_id="chat-sid", phase="needs_user",
    )
    before = store.system_tab_activity("chat::codex")
    resolve = lambda _event: {
        "kind": "chat", "tab_ref": "chat::codex", "session_id": "chat-sid",
        "proof": "current_holder", "agent": "codex",
    }
    for event, phase in [("SessionStart", "idle"), ("UserPromptSubmit", "running"),
                         ("Stop", "done_unread")]:
        _attention.enqueue(
            tmp_path, sid="helper-sid", agent="codex", event=event,
            status=phase, turn_id="helper-turn", event_id="helper-" + event,
        )
    result = _attention.drain(tmp_path, store, identity_resolver=resolve)
    assert result["deferred"] == 2
    assert store.system_tab_activity("chat::codex") == before
    monkeypatch.setattr(_attention, "CODEX_HISTORICAL_ALIAS_CONFIRM_SECS", 0)
    result = _attention.drain(tmp_path, store, identity_resolver=resolve)
    assert result["deferred"] == result["rejected"] == result["applied"] == 0
    assert store.system_tab_activity("chat::codex") == before
    with store.connection() as connection:
        audit = connection.execute(
            "SELECT payload_json FROM events WHERE type='SystemTabHookIgnored'",
        ).fetchall()
    assert {json.loads(row[0])["hook_event"] for row in audit} == {
        "SessionStart", "UserPromptSubmit", "Stop",
    }
    assert not list((tmp_path / "hook-inbox/attention/pending").glob("*.json"))
    assert store.snapshot()["counts"]["cards"] == 0


@pytest.mark.parametrize("boundary,phase", [
    ("task_complete", "done_unread"), ("turn_aborted", "needs_user"),
])
def test_chat_resumed_alias_waits_for_exact_turn_and_keeps_public_route(
        tmp_path, monkeypatch, boundary, phase):
    store = Store(tmp_path / "control-plane.sqlite")
    store.bind_system_tab_session("chat::codex", "chat-sid")
    before = store.system_tab_activity("chat::codex")
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text(json.dumps({"type": "event_msg", "payload": {
        "type": "task_complete", "turn_id": "unrelated-turn",
    }}) + "\n")
    resolve = lambda _event: {
        "kind": "chat", "tab_ref": "chat::codex", "session_id": "chat-sid",
        "proof": "current_holder", "agent": "codex",
    }
    def drain():
        return _attention.drain(tmp_path, store, identity_resolver=resolve,
                                transcript_resolver=lambda _sid: str(rollout))
    def append(kind):
        with rollout.open("a") as handle:
            handle.write(json.dumps({"type": "event_msg", "payload": {
                "type": kind, "turn_id": "real-turn",
            }}) + "\n")
    _attention.enqueue(tmp_path, sid="resumed-sid", agent="codex",
                       event="UserPromptSubmit", status="running",
                       turn_id="real-turn", event_id="real-start")
    assert drain()["deferred"] == 1
    assert store.system_tab_activity("chat::codex") == before
    append("task_started")
    assert drain()["changed_sids"] == ["chat-sid"]
    assert store.system_tab_activity("chat::codex")["phase"] == "running"
    assert store.bind_system_tab_session("chat::codex", "chat-sid") is False
    monkeypatch.setattr(_attention, "CODEX_STOP_SETTLE_SECS", 0)
    _attention.enqueue(tmp_path, sid="resumed-sid", agent="codex", event="Stop",
                       status="done_unread", turn_id="real-turn", event_id="real-stop")
    assert drain()["deferred"] == 1
    append(boundary)
    assert drain()["changed_sids"] == ["chat-sid"]
    after = store.system_tab_activity("chat::codex")
    assert after["session_id"] == "chat-sid"
    assert after["phase"] == phase


def test_new_hook_and_migration_runtime_nonce_share_one_formula():
    expected = exact_runtime_nonce(
        generation=2, agent="codex", driver_pid=701,
        driver_started_at="Mon Aug 11 10:00:01 2026",
        holder_id="holder::one",
    )
    assert expected == exact_runtime_nonce(
        generation=2, agent="CODEX", driver_pid=701,
        driver_started_at="Mon Aug 11 10:00:01 2026",
        holder_id="holder::one",
    )
    assert expected.startswith("exact::")


def test_attention_holder_resolver_uses_procfs_when_ps_is_missing(
        tmp_path, monkeypatch):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="精简 Linux 卡", agent="codex", cwd="/repo",
        idempotency_key="procfs-holder-card", launch_token="procfs-launch",
    )
    store.bind_session(
        sid="procfs-sid", agent="codex", launch_token="procfs-launch",
        event_id="bind-procfs-holder",
    )
    store.sync_terminal_runtime({
        "procfs-sid": {
            "route_key": "procfs-sid", "kind": "card",
            "card_id": created["card_id"],
            "generation": created["generation"],
            "session_id": "procfs-sid", "holder": "tmux",
            "holder_namespace": "stray", "name": "stray-procfs",
            "agent": "codex", "pid": 123, "port": 9000,
            "spawned_at": 1,
        },
    })
    monkeypatch.setattr(serve.shutil, "which", lambda name: "/usr/bin/tmux")

    def run(argv, **_kwargs):
        if argv[0].endswith("tmux"):
            return SimpleNamespace(
                returncode=0,
                stdout="%8\tstray-procfs\t800\n", stderr="",
            )
        raise FileNotFoundError("minimal image has no ps")

    monkeypatch.setattr(serve.subprocess, "run", run)
    real_path = serve.Path

    class ProcPath:
        def __new__(cls, value):
            if value == "/proc":
                return real_path(tmp_path / "proc")
            return real_path(value)

    proc_root = tmp_path / "proc"
    for pid, ppid, started, executable in (
        (800, 1, "100", "/bin/bash"),
        (801, 800, "101", "/usr/bin/codex"),
    ):
        node = proc_root / str(pid)
        node.mkdir(parents=True)
        # Fields after comm begin at Linux stat field 3; starttime is field 22.
        tail = ["S", str(ppid)] + ["0"] * 17 + [started]
        (node / "stat").write_text(f"{pid} (driver) " + " ".join(tail))
        (node / "cmdline").write_bytes(executable.encode() + b"\0")
    monkeypatch.setattr(serve, "Path", ProcPath)

    identity = serve._attention_holder_identity_resolver(store)({
        "holder_pane": "%8", "driver_pid": 801, "agent": "codex",
    })
    assert identity["card_id"] == created["card_id"]
    assert identity["driver_started_at"] == "procfs:101"
    assert identity["driver_command"] == "/usr/bin/codex"


def test_applied_attention_invalidates_live_cache_and_wakes_sse(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="即时状态卡", agent="codex", cwd="/repo",
        idempotency_key="instant-status-card",
    )
    store.bind_session(
        sid="sid-instant", agent="codex", source="external",
        card_id=created["card_id"], event_id="bind-instant-card",
    )
    _attention.enqueue(
        tmp_path, sid="sid-instant", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="instant-turn",
    )
    _reset_scheduler_state()
    with serve._UI_LIVE_CACHE_LOCK:
        previous_cache = dict(serve._UI_LIVE_CACHE)
        serve._UI_LIVE_CACHE.update(
            at=123.0,
            sids=frozenset({"sid-instant"}),
            value={"stale": True},
        )
    before_seq = serve._LIVE_STATUS_SEQ[0]
    try:
        with (
            mock.patch.object(serve, "CACHE_DIR", tmp_path),
            mock.patch.object(serve, "_control_store", return_value=store),
            mock.patch.object(serve, "_bind_captured_sessions", return_value=[]),
            mock.patch.object(
                serve, "_attention_holder_identity_resolver",
                return_value=_proof(created, sid="sid-instant"),
            ),
            mock.patch.object(serve, "_request_codeloc_refresh"),
        ):
            result = serve._drain_attention_inbox()

        assert result["changed_sids"] == ["sid-instant"]
        assert serve._UI_LIVE_CACHE["at"] == 0.0
        assert serve._LIVE_STATUS_SEQ[0] == before_seq + 1
        assert serve._ATTENTION_OWNER_POLL_SEC <= 0.1
    finally:
        with serve._UI_LIVE_CACHE_LOCK:
            serve._UI_LIVE_CACHE.clear()
            serve._UI_LIVE_CACHE.update(previous_cache)
        with serve._LIVE_STATUS_CONDITION:
            serve._LIVE_STATUS_SEQ[0] = before_seq


def test_persistent_store_failure_uses_bounded_retry(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    store.initialize()
    _attention.enqueue(
        tmp_path, sid="sid-broken", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="broken-turn",
    )
    _reset_scheduler_state()
    with (
        mock.patch.object(serve, "CACHE_DIR", tmp_path),
        mock.patch.object(serve, "_control_store", return_value=store),
        mock.patch.object(serve, "_bind_captured_sessions", return_value=[]),
        mock.patch.object(
            serve._attention, "drain", side_effect=RuntimeError("store unavailable"),
        ) as drain,
    ):
        first = serve._drain_attention_inbox(retry_deferred=True)
        second = serve._drain_attention_inbox()

    assert first["error"] == "store unavailable"
    assert "error" not in second
    assert drain.call_count == 1

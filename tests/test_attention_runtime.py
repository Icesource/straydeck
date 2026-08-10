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
import _attention  # noqa: E402
from _control_plane import Store  # noqa: E402
import serve  # noqa: E402


def _reset_scheduler_state():
    serve._ATTENTION_DRAIN_STATE.update(
        pending_mtime_ns=-1,
        deferred_files=set(),
        retry_at=0.0,
    )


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
    ):
        result = serve._drain_attention_inbox(retry_deferred=True)

    assert result["deferred"] == 1
    assert before < serve._ATTENTION_DRAIN_STATE["retry_at"] <= (
        before + _attention.CODEX_STOP_SETTLE_SECS + 0.5
    )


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
    store.record_attention(
        card_id=created["card_id"], sid="sid-resumed", phase="running",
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
    assert result["deduplicated"] == 1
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


def test_exact_holder_identity_rebinds_a_card_when_codex_starts_a_new_rollout(
        tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="长期主卡", agent="codex", cwd="/repo",
        idempotency_key="long-card", launch_token="old-launch",
    )
    store.bind_session(
        sid="old-sid", agent="codex", source="startup",
        launch_token="old-launch", event_id="bind-old",
    )
    _attention.enqueue(
        tmp_path, sid="new-sid", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="new-rollout-turn",
        holder_pane="%7", driver_pgid=700,
    )

    result = _attention.drain(
        tmp_path, store,
        identity_resolver=lambda envelope: {
            "card_id": created["card_id"],
            "generation": created["generation"],
            "proof": "current_holder",
        },
    )

    assert result["applied"] == 1
    assert store.card(created["card_id"])["current_session_id"] == "new-sid"
    state = store.public_state(created["card_id"])
    assert state["attention_phase"] == "running"
    assert store.card_for_sid("old-sid") == created["card_id"]
    assert store.card_for_sid("new-sid") == created["card_id"]


def test_existing_card_normalizes_upstream_startup_to_resume(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="长期主卡", agent="codex", cwd="/repo",
        idempotency_key="startup-rollover", launch_token="startup-rollover",
    )
    store.bind_session(
        sid="sid-origin", agent="codex", source="startup",
        launch_token="startup-rollover", event_id="bind-startup-origin",
    )
    _attention.enqueue(
        tmp_path, sid="sid-reconnected", agent="codex",
        event="SessionStart", status="idle", session_source="startup",
        event_id="startup-reconnected", holder_pane="%7", driver_pgid=700,
    )

    result = _attention.drain(
        tmp_path, store,
        identity_resolver=lambda _envelope: {
            "card_id": created["card_id"],
            "generation": created["generation"],
            "proof": "current_holder",
        },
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
    store.bind_session(
        sid="sid-before-clear", agent="codex", source="startup",
        launch_token="clear-launch", event_id="bind-before-clear",
    )
    store.record_attention(
        card_id=created["card_id"], sid="sid-before-clear",
        phase="done_unread", event_id="done-before-clear",
    )
    before = store.public_state(created["card_id"])
    _attention.enqueue(
        tmp_path, sid="sid-after-clear", agent="codex",
        event="SessionStart", status="idle", session_source="clear",
        event_id="clear-session-start", holder_pane="%7", driver_pgid=700,
    )

    result = _attention.drain(
        tmp_path, store,
        identity_resolver=lambda _envelope: {
            "card_id": created["card_id"],
            "generation": created["generation"],
            "proof": "current_holder",
        },
    )

    assert result["applied"] == 1
    state = store.public_state(created["card_id"])
    assert state["card"]["id"] == before["card"]["id"]
    assert state["card"]["generation"] == before["card"]["generation"]
    assert state["attempt"]["id"] == before["attempt"]["id"]
    assert state["card"]["current_session_id"] == "sid-after-clear"
    assert state["attention_phase"] == "idle"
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
    assert _attention.drain(tmp_path, store)["applied"] == 1
    assert store.public_state(created["card_id"])["attention_phase"] == "running"


def test_late_clear_start_repairs_source_without_rolling_back_newer_prompt(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="clear race 卡", agent="codex", cwd="/repo",
        idempotency_key="clear-race", launch_token="clear-race",
    )
    store.bind_session(
        sid="sid-old", agent="codex", launch_token="clear-race",
        event_id="bind-clear-race-old",
    )
    proof = lambda _envelope: {
        "card_id": created["card_id"],
        "generation": created["generation"],
        "proof": "current_holder",
    }
    _attention.enqueue(
        tmp_path, sid="sid-new", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="clear-race-prompt", holder_pane="%8", driver_pgid=800,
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


def test_attention_holder_resolver_requires_current_ledger_and_foreground_pgid(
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
            "pid": 123, "port": 9000, "spawned_at": 1,
        },
    })
    monkeypatch.setattr(serve.shutil, "which", lambda name: "/usr/bin/tmux")
    monkeypatch.setattr(
        serve.subprocess, "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0, stdout="%7\tstray-old\t700\n", stderr="",
        ),
    )
    resolve = serve._attention_holder_identity_resolver(store)

    identity = resolve({"holder_pane": "%7", "driver_pgid": 700})
    assert identity == {
        "card_id": created["card_id"],
        "generation": created["generation"],
        "proof": "current_holder",
    }
    assert resolve({"holder_pane": "%7", "driver_pgid": 701}) is None
    assert resolve({"holder_pane": "%99", "driver_pgid": 700}) is None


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

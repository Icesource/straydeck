"""Hook envelopes are applied only by the serve-owned Attention drain."""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
from _control_plane import Store  # noqa: E402
import _attention  # noqa: E402


def _load_hook():
    spec = importlib.util.spec_from_file_location("control_plane_live_hook", REPO / "bin" / "live-state.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _drain(tmp_path, store, **kwargs):
    def resolve(envelope):
        sid = str(envelope.get("sid") or "")
        card_id = store.card_for_sid(sid)
        if not card_id:
            token = str(envelope.get("launch_token") or "")
            card_id = store.card_for_token(token) if token else None
        if not card_id:
            return None
        return {
            "card_id": card_id,
            "proof": "current_holder",
            "holder_id": "holder::" + card_id,
            "driver_pid": 42001,
            "driver_started_at": "Mon Aug 11 10:00:00 2026",
            "runtime_nonce": "nonce::" + card_id,
        }
    return _attention.drain(
        tmp_path, store, identity_resolver=resolve, **kwargs,
    )


def test_codex_session_start_binds_card_and_later_turn_updates_attention(tmp_path, monkeypatch):
    monkeypatch.setattr(_attention, "CODEX_STOP_SETTLE_SECS", 0)
    monkeypatch.setenv("STRAY_CACHE_DIR", str(tmp_path))
    # The repository suite may itself run inside a Stray-owned Card.  This
    # fixture exercises the legacy created-token binding path, so inherited
    # exact Card identity must not outrank the token under test.
    monkeypatch.delenv("STRAY_LAUNCH_TOKEN", raising=False)
    monkeypatch.delenv("STRAY_CARD_ID", raising=False)
    monkeypatch.delenv("STRAY_ATTEMPT_ID", raising=False)
    monkeypatch.delenv("STRAY_GENERATION", raising=False)
    monkeypatch.setenv("STRAY_CREATED_TOKEN", "new-hook")
    (tmp_path / "created-cards.json").write_text(json.dumps({
        "new-hook": {"sid": None, "agent": "codex", "cwd": "/repo", "created_at": 1},
    }))
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="Hook 卡", agent="codex", cwd="/repo",
        idempotency_key="hook-create", launch_token="new-hook",
    )
    hook = _load_hook()

    payload = {"session_id": "sid-hook", "hook_event_name": "SessionStart", "cwd": "/repo"}
    hook.read_stdin_with_timeout = lambda *a, **k: json.dumps(payload)
    assert hook.main(["--agent", "codex"]) == 0
    # A hook may be a newer release than the live serve. It captures identity
    # and enqueues a version-neutral fact, but never writes/migrates SQLite.
    assert store.card_for_sid("sid-hook") is None
    assert not (tmp_path / "live").exists()
    assert _drain(tmp_path, store)["applied"] == 1
    assert store.card_for_sid("sid-hook") == created["card_id"]
    assert store.public_state(created["card_id"])["attention_phase"] == "needs_user"

    transcript = tmp_path / "hook-rollout.jsonl"
    transcript.write_text(json.dumps({
        "type": "event_msg",
        "payload": {"type": "task_started", "turn_id": "turn-1"},
    }) + "\n")
    payload["hook_event_name"] = "UserPromptSubmit"
    payload["turn_id"] = "turn-1"
    payload["transcript_path"] = str(transcript)
    hook.read_stdin_with_timeout = lambda *a, **k: json.dumps(payload)
    assert hook.main(["--agent", "codex"]) == 0
    _drain(tmp_path, store)
    state = store.public_state(created["card_id"])
    assert state["attention_phase"] == "running"
    assert state["attempt"]["phase"] == "ready"

    payload["hook_event_name"] = "Stop"
    with transcript.open("a") as handle:
        handle.write(json.dumps({
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": "turn-1"},
        }) + "\n")
    hook.read_stdin_with_timeout = lambda *a, **k: json.dumps(payload)
    assert hook.main(["--agent", "codex"]) == 0
    _drain(tmp_path, store)
    assert store.public_state(created["card_id"])["attention_phase"] == "done_unread"

    # A later turn in the same session is a new causal event. The old
    # session-wide idempotency key suppressed both transitions after turn 1.
    payload["turn_id"] = "turn-2"
    payload["hook_event_name"] = "UserPromptSubmit"
    with transcript.open("a") as handle:
        handle.write(json.dumps({
            "type": "event_msg",
            "payload": {"type": "task_started", "turn_id": "turn-2"},
        }) + "\n")
    hook.read_stdin_with_timeout = lambda *a, **k: json.dumps(payload)
    assert hook.main(["--agent", "codex"]) == 0
    _drain(tmp_path, store)
    assert store.public_state(created["card_id"])["attention_phase"] == "running"

    # Retrying the same hook remains idempotent.
    hook.read_stdin_with_timeout = lambda *a, **k: json.dumps(payload)
    assert hook.main(["--agent", "codex"]) == 0
    _drain(tmp_path, store)
    assert len([
        event for event in store.events(created["card_id"], limit=20)
        if event["type"] == "TurnStarted"
    ]) == 2

    payload["hook_event_name"] = "Stop"
    with transcript.open("a") as handle:
        handle.write(json.dumps({
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": "turn-2"},
        }) + "\n")
    hook.read_stdin_with_timeout = lambda *a, **k: json.dumps(payload)
    assert hook.main(["--agent", "codex"]) == 0
    _drain(tmp_path, store)
    assert store.public_state(created["card_id"])["attention_phase"] == "done_unread"
    assert len([
        event for event in store.events(created["card_id"], limit=20)
        if event["type"] == "TurnCompleted"
    ]) == 2

    # Codex/Claude can repeat SessionStart while restoring the same session.
    # It must neither acknowledge the unread completion nor regress SQLite.
    payload["hook_event_name"] = "SessionStart"
    hook.read_stdin_with_timeout = lambda *a, **k: json.dumps(payload)
    assert hook.main(["--agent", "codex"]) == 0
    _drain(tmp_path, store)
    assert store.public_state(created["card_id"])["attention_phase"] == "done_unread"


def test_claude_turns_use_transcript_metadata_when_turn_id_is_absent(tmp_path, monkeypatch):
    monkeypatch.setenv("STRAY_CACHE_DIR", str(tmp_path))
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="Claude Hook 卡", agent="claude", cwd="/repo",
        idempotency_key="claude-hook-create", launch_token="claude-hook",
    )
    store.bind_session(
        sid="sid-claude-hook", agent="claude", source="startup",
        launch_token="claude-hook", event_id="bind-claude-hook",
    )
    transcript = tmp_path / "sid-claude-hook.jsonl"
    transcript.write_text("turn one prompt\n")
    hook = _load_hook()
    payload = {
        "session_id": "sid-claude-hook",
        "hook_event_name": "UserPromptSubmit",
        "cwd": "/repo",
        "transcript_path": str(transcript),
    }

    hook.record_payload(payload, "claude")
    _drain(tmp_path, store)
    payload["hook_event_name"] = "Stop"
    transcript.write_text(transcript.read_text() + "turn one response\n")
    hook.record_payload(payload, "claude")
    _drain(tmp_path, store)
    assert store.public_state(created["card_id"])["attention_phase"] == "done_unread"

    payload["hook_event_name"] = "UserPromptSubmit"
    transcript.write_text(transcript.read_text() + "turn two prompt\n")
    hook.record_payload(payload, "claude")
    _drain(tmp_path, store)
    assert store.public_state(created["card_id"])["attention_phase"] == "running"

    payload["hook_event_name"] = "Stop"
    transcript.write_text(transcript.read_text() + "turn two response\n")
    hook.record_payload(payload, "claude")
    _drain(tmp_path, store)
    assert store.public_state(created["card_id"])["attention_phase"] == "done_unread"
    events = store.events(created["card_id"], limit=20)
    assert len([event for event in events if event["type"] == "TurnStarted"]) == 2
    assert len([event for event in events if event["type"] == "TurnCompleted"]) == 2


def test_codex_stop_waits_for_matching_task_complete_and_persists_transcript(
        tmp_path, monkeypatch):
    monkeypatch.setenv("STRAY_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(_attention, "CODEX_STOP_SETTLE_SECS", 0)
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="长任务卡", agent="codex", cwd="/repo",
        idempotency_key="codex-stop-confirm", launch_token="codex-stop-confirm",
    )
    store.bind_session(
        sid="sid-codex-stop", agent="codex", source="startup",
        launch_token="codex-stop-confirm", event_id="bind-codex-stop",
    )
    transcript = tmp_path / "rollout.jsonl"
    turn_id = "turn-long-running"
    transcript.write_text(json.dumps({
        "type": "event_msg",
        "payload": {"type": "task_started", "turn_id": turn_id},
    }) + "\n")
    hook = _load_hook()
    payload = {
        "session_id": "sid-codex-stop",
        "hook_event_name": "UserPromptSubmit",
        "turn_id": turn_id,
        "transcript_path": str(transcript),
        "cwd": "/repo",
    }

    hook.record_payload(payload, "codex")
    assert _drain(tmp_path, store)["applied"] == 1
    session = store.card(created["card_id"])["sessions"][0]
    assert session["transcript_path"] == str(transcript)
    assert store.public_state(created["card_id"])["attention_phase"] == "running"

    # Codex can emit Stop at an intermediate agentic boundary. Without a
    # matching durable task_complete this is audited, but cannot end the turn.
    payload["hook_event_name"] = "Stop"
    hook.record_payload(payload, "codex")
    result = _drain(tmp_path, store)
    assert result["deduplicated"] == 1
    assert store.public_state(created["card_id"])["attention_phase"] == "running"
    assert any(
        event["type"] == "CandidateStopIgnored"
        for event in store.events(created["card_id"], limit=20)
    )

    with transcript.open("a") as handle:
        handle.write(json.dumps({
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": turn_id},
        }) + "\n")
    # The final Stop has the same causal hook id. The candidate audit uses a
    # separate idempotency suffix, so confirmed completion can still commit.
    hook.record_payload(payload, "codex")
    assert _drain(tmp_path, store)["applied"] == 1
    assert store.public_state(created["card_id"])["attention_phase"] == "done_unread"


def test_fresh_codex_stop_is_deferred_without_blocking_the_hook(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="Stop settle 卡", agent="codex", cwd="/repo",
        idempotency_key="stop-settle",
    )
    store.bind_session(
        sid="sid-stop-settle", agent="codex", source="external",
        card_id=created["card_id"], event_id="bind-stop-settle",
    )
    store.apply_lifecycle(
        created["card_id"], "LaunchRequested",
        event_id="start-stop-settle",
    )
    transcript = tmp_path / "settle.jsonl"
    transcript.write_text(json.dumps({
        "type": "event_msg",
        "payload": {"type": "task_started", "turn_id": "turn-settle"},
    }) + "\n")
    _attention.enqueue(
        tmp_path, sid="sid-stop-settle", agent="codex",
        event="Stop", status="done_unread", event_id="stop-settle",
        transcript_path=str(transcript), turn_id="turn-settle",
        observed_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
    )

    result = _attention.drain(tmp_path, store)

    assert result["deferred"] == 1
    assert 0 < result["_retry_after"] <= _attention.CODEX_STOP_SETTLE_SECS
    assert list((tmp_path / "hook-inbox" / "attention" / "pending").glob("*.json"))
    assert store.public_state(created["card_id"])["attention_phase"] == "running"


def test_new_hook_does_not_migrate_an_old_running_serve_schema(tmp_path, monkeypatch):
    monkeypatch.setenv("STRAY_CACHE_DIR", str(tmp_path))
    store = Store(tmp_path / "control-plane.sqlite")
    store.initialize()
    with store.connect() as con:
        con.execute("PRAGMA user_version=2")

    hook = _load_hook()
    hook.record_payload({
        "session_id": "sid-cross-release",
        "hook_event_name": "UserPromptSubmit",
        "turn_id": "turn-cross-release",
        "cwd": "/repo",
    }, "codex")

    with store.connect() as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 2
    assert len(list(
        (tmp_path / "hook-inbox" / "attention" / "pending").glob("*.json")
    )) == 1


def test_malformed_attention_envelope_is_quarantined(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    store.initialize()
    pending = tmp_path / "hook-inbox" / "attention" / "pending"
    pending.mkdir(parents=True)
    (pending / "broken.json").write_bytes(b"\xffnot-json")

    result = _drain(tmp_path, store)

    assert result["rejected"] == 1
    assert not (pending / "broken.json").exists()
    rejected = tmp_path / "hook-inbox" / "attention" / "rejected" / "broken.json"
    assert rejected.exists()
    assert json.loads(rejected.read_text())["rejection"]


def test_late_hook_for_deleted_card_is_audited_without_runtime_revival(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="Deleted 卡", agent="codex", cwd="/repo",
        idempotency_key="deleted-hook-card",
    )
    store.bind_session(
        sid="sid-deleted", agent="codex", source="startup",
        card_id=created["card_id"],
        transcript_path=str(tmp_path / "rollout-deleted.jsonl"),
        event_id="bind-deleted",
    )
    store.apply_lifecycle(
        created["card_id"], "CardDeleted", event_id="delete-card",
    )
    _attention.enqueue(
        tmp_path, sid="sid-deleted", agent="codex",
        event="UserPromptSubmit", status="running",
        event_id="late-deleted-hook", turn_id="late-turn",
    )

    result = _drain(tmp_path, store)

    assert result["deduplicated"] == 1
    card = store.card(created["card_id"])
    assert card["deleted_at"]
    assert card["runtimes"] == []
    assert any(
        event["type"] == "DeletedCardEventIgnored"
        for event in store.events(created["card_id"])
    )


def test_deferred_unbound_fact_does_not_starve_new_bound_fact(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="Bound 卡", agent="codex", cwd="/repo",
        idempotency_key="bound-card",
    )
    store.bind_session(
        sid="sid-bound", agent="codex", source="external",
        card_id=created["card_id"], event_id="bind-bound-card",
    )
    # Pick event ids whose hashed filenames put the unresolved fact first.
    events = []
    for index in range(100):
        event_id = f"event-{index}"
        events.append((_attention._event_filename(event_id), event_id))
    events.sort()
    unresolved_id = events[0][1]
    bound_id = events[-1][1]
    _attention.enqueue(
        tmp_path, sid="sid-external", agent="codex",
        event="UserPromptSubmit", status="running", event_id=unresolved_id,
    )
    _attention.enqueue(
        tmp_path, sid="sid-bound", agent="codex",
        event="UserPromptSubmit", status="running", event_id=bound_id,
    )

    first = _drain(tmp_path, store, limit=1)
    assert first["deferred"] == 1
    assert first["_deferred_files"]

    second = _drain(
        tmp_path, store, limit=1,
        skip_files=set(first["_deferred_files"]),
    )
    assert second["applied"] == 1
    assert store.public_state(created["card_id"])["attention_phase"] == "running"

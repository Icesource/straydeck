from __future__ import annotations

import json
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))

from _control_plane import Store  # noqa: E402
from _lifecycle_migration import (  # noqa: E402
    reconcile_activity_evidence,
    reconcile_conversation_evidence,
    verified_transcript,
)


def _codex_transcript(path: Path, sid: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "type": "session_meta",
        "payload": {"id": sid, "session_id": sid, "cwd": "/repo"},
    }) + "\n", encoding="utf-8")


def _claude_transcript(path: Path, sid: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "type": "last-prompt", "sessionId": sid,
    }) + "\n", encoding="utf-8")


def test_verified_transcript_uses_file_content_not_path_guess(tmp_path):
    codex_sid = "019fdace-d4b1-7d80-abe7-99a7b6dd7891"
    claude_sid = "4d1cd841-dfa2-4382-93b7-c0f52666122c"
    codex = tmp_path / f"rollout-anything-{codex_sid}.jsonl"
    claude = tmp_path / f"{claude_sid}.jsonl"
    _codex_transcript(codex, codex_sid)
    _claude_transcript(claude, claude_sid)

    assert verified_transcript(codex, "codex") == {
        "agent": "codex", "sid": codex_sid, "path": str(codex.resolve()),
    }
    assert verified_transcript(claude, "claude") == {
        "agent": "claude", "sid": claude_sid, "path": str(claude.resolve()),
    }
    assert verified_transcript(claude, "codex") is None
    assert verified_transcript(codex, "claude") is None


def test_reconcile_keeps_raw_route_but_binds_real_conversation_and_runtime(tmp_path):
    cache = tmp_path / "cache"
    store = Store(cache / "control-plane.sqlite")
    created = store.create_card(
        name="main", agent="codex", cwd="/repo",
        idempotency_key="create-main",
    )
    card_id = created["card_id"]
    physical_sid = "019fdace-d4b1-7d80-abe7-99a7b6dd7891"
    raw_sid = "019fefa3-6f8c-71d3-a4a2-8287e180f68d"
    worker_sid = "019fe9e4-b05f-7771-a210-b14579bee393"
    rollout = tmp_path / "codex" / f"rollout-now-{physical_sid}.jsonl"
    worker = tmp_path / "claude" / f"{worker_sid}.jsonl"
    _codex_transcript(rollout, physical_sid)
    _claude_transcript(worker, worker_sid)

    store.bind_session(
        sid=physical_sid, agent="codex", source="startup", card_id=card_id,
        expected_generation=1, transcript_path=str(rollout),
    )
    # Reproduce the legacy pollution: a Codex row points at a Claude worker,
    # then a transcript-less reconnect SID steals the public route.
    store.bind_session(
        sid=worker_sid, agent="codex", source="resume", card_id=card_id,
        expected_generation=1, transcript_path=str(worker),
    )
    with store.transaction() as con:
        ordinal = con.execute(
            "SELECT MAX(ordinal)+1 FROM sessions WHERE card_id=?", (card_id,),
        ).fetchone()[0]
        con.execute(
            "INSERT INTO sessions"
            "(sid,card_id,ordinal,agent,source,transcript_path,started_at) "
            "VALUES(?,?,?,?, 'resume',NULL,?)",
            (raw_sid, card_id, ordinal, "codex", "2026-08-11T01:00:00Z"),
        )
        con.execute(
            "INSERT INTO conversation_aliases"
            "(agent,raw_session_id,conversation_id,card_id,source,persistent,observed_at) "
            "VALUES('codex',?,NULL,?,'resume',0,'2026-08-11T01:00:00Z')",
            (raw_sid, card_id),
        )
        con.execute(
            "UPDATE cards SET current_session_id=?,current_conversation_id="
            "(SELECT id FROM conversations WHERE canonical_upstream_id=?) WHERE id=?",
            (raw_sid, f"codex::{worker_sid}", card_id),
        )

    live = [{
        "card_id": card_id,
        "agent": "codex",
        "sid": physical_sid,
        "path": str(rollout),
        "generation": 1,
        "holder_id": "holder::current",
        "driver_pid": 4242,
        "driver_started_at": "Tue Aug 11 12:00:00 2026",
        "observed_at": "2026-08-11T12:00:00Z",
    }]
    store.register_runtime(
        card_id=card_id, generation=1, agent="codex", driver_pid=4242,
        driver_started_at="Tue Aug 11 12:00:00 2026",
        holder_id="holder::current", runtime_nonce="legacy-runtime-proof",
        observed_at="2026-08-11T11:59:00Z",
    )
    result = reconcile_conversation_evidence(cache, store, live_drivers=live)
    assert result["ok"] is True
    assert result["removed_invalid_conversations"] == 1
    assert result["live_drivers"] == 1
    assert result["registered_runtimes"] == 0
    assert result["adopted_runtimes"] == 1

    state = store.public_state(card_id)
    assert state["card"]["current_session_id"] == raw_sid
    current = next(
        row for row in state["card"]["conversations"]
        if row["id"] == state["card"]["current_conversation_id"]
    )
    assert current["canonical_upstream_id"] == f"codex::{physical_sid}"
    assert current["transcript_path"] == str(rollout.resolve())
    with store.connect() as con:
        assert con.execute(
            "SELECT transcript_path FROM sessions WHERE sid=?", (worker_sid,),
        ).fetchone()[0] is None
        assert con.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM runtimes").fetchone()[0] == 1
        alias = con.execute(
            "SELECT conversation_id,persistent FROM conversation_aliases "
            "WHERE agent='codex' AND raw_session_id=?", (raw_sid,),
        ).fetchone()
        assert alias["conversation_id"] is None
        assert alias["persistent"] == 0

    repeated = reconcile_conversation_evidence(cache, store, live_drivers=live)
    assert repeated["ok"] is True
    assert repeated["adopted_runtimes"] == 1
    with store.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM runtimes").fetchone()[0] == 1
    assert store.audit()["ok"] is True


def test_reconcile_repairs_pre_fix_completion_pointer_from_event_ledger(tmp_path):
    store = Store(tmp_path / "cache" / "control-plane.sqlite")
    created = store.create_card(
        name="cutover", agent="codex", cwd="/repo",
        idempotency_key="create-cutover",
    )
    card_id = created["card_id"]
    runtime_row = store.register_runtime(
        card_id=card_id, generation=1, agent="codex", driver_pid=4242,
        driver_started_at="Tue Aug 11 12:00:00 2026",
        holder_id="holder::cutover", runtime_nonce="nonce::cutover",
        observed_at="2026-08-11T12:00:00Z",
    )
    turn_id = "turn::lost-start"
    event_id = "legacy::completion-without-turn"
    with store.transaction() as con:
        con.execute(
            "UPDATE cards SET agent_activity='done_unread',"
            "activity_reason='completed',activity_since=?,"
            "activity_runtime_id=?,activity_turn_id=? WHERE id=?",
            ("2026-08-11T12:05:00Z", runtime_row["id"], turn_id, card_id),
        )
        store._event(
            con, "TurnCompleted", card_id=card_id,
            attempt_id=created["attempt_id"], generation=1,
            payload={"runtime_id": runtime_row["id"], "turn_id": turn_id},
            event_id=event_id, created_at="2026-08-11T12:05:00Z",
        )
    assert store.audit()["ok"] is False

    result = reconcile_activity_evidence(store)

    assert result == {
        "ok": True,
        "repaired": [{
            "card_id": card_id,
            "runtime_id": runtime_row["id"],
            "turn_id": turn_id,
        }],
        "unresolved": [],
    }
    assert store.card(card_id)["turns"][-1]["outcome"] == "completed"
    assert store.audit()["ok"] is True

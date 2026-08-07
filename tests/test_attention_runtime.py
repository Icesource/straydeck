"""Serve-owned Attention scheduling keeps unresolved hooks off UI reads."""
from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock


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

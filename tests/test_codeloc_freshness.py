"""Targeted git-status freshness: Attention events refresh only their Card."""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import serve  # noqa: E402
import _attention  # noqa: E402


def _reset(monkeypatch):
    serve._CODELOC_CACHE.clear()
    serve._CODELOC_INFLIGHT.clear()
    serve._CODELOC_NOTIFY.clear()
    serve._ATTENTION_DRAIN_STATE.update(
        pending_mtime_ns=-1,
        deferred_files=set(),
        retry_at=0.0,
    )
    calls = []
    monkeypatch.setattr(serve, "_codeloc_refresh_async", calls.append)
    return calls


def _bound_store(tmp_path, sid, phase="idle"):
    store = serve._control_plane.Store(tmp_path / "control-plane.sqlite")
    card = store.create_card(
        name=sid, agent="codex", cwd="/repo",
        idempotency_key="create-" + sid,
    )
    store.bind_session(
        sid=sid, agent="codex", source="external", card_id=card["card_id"],
        event_id="bind-" + sid,
    )
    if phase == "running":
        store.apply_lifecycle(
            card["card_id"], "LaunchRequested",
            event_id="initial-" + sid,
        )
    elif phase == "idle":
        store.apply_lifecycle(
            card["card_id"], "CardIdled",
            event_id="initial-" + sid,
        )
    else:
        store.record_attention(
            card_id=card["card_id"], sid=sid, phase=phase,
            event_id="initial-" + sid,
        )
    return store, card


def _exact_hook_resolver(card_id):
    def factory(_store):
        return lambda _envelope: {
            "card_id": card_id,
            "proof": "current_holder",
            "holder_id": "holder::" + card_id,
            "driver_pid": 42001,
            "driver_started_at": "Mon Aug 11 10:00:00 2026",
            "runtime_nonce": "nonce::" + card_id,
        }
    return factory


def test_short_ttl_refreshes_only_requested_sid(monkeypatch):
    calls = _reset(monkeypatch)
    now = time.time()
    serve._CODELOC_CACHE.update({
        "hot": (now - 4, {"main_repo": "/repo"}, {}),
        "cold": (now - 90, {"main_repo": "/other"}, {}),
    })

    assert serve._request_codeloc_refresh("hot", 3) is True
    assert calls == ["hot"]
    assert serve._request_codeloc_refresh("cold", 120) is False
    assert calls == ["hot"]


def test_targeted_worker_notifies_ui_after_cache_is_updated(monkeypatch):
    serve._CODELOC_CACHE.clear()
    serve._CODELOC_INFLIGHT.clear()
    serve._CODELOC_NOTIFY.clear()
    monkeypatch.setattr(serve, "_resume_cwd_for", lambda sid: "/repo")

    class Worktree:
        @staticmethod
        def code_location_for_cwd(cwd):
            return {"worktree": cwd, "branch": "main", "is_worktree": False,
                    "main_repo": cwd}

    monkeypatch.setattr(serve, "_worktree", Worktree())
    before = serve._CODELOC_EVENT_SEQ[0]
    assert serve._request_codeloc_refresh("notify-me", 0) is True
    deadline = time.time() + 2
    while (("notify-me" not in serve._CODELOC_CACHE
            or serve._CODELOC_EVENT_SEQ[0] == before) and time.time() < deadline):
        time.sleep(.01)
    assert "notify-me" in serve._CODELOC_CACHE
    assert serve._CODELOC_EVENT_SEQ[0] == before + 1


def test_targeted_worker_refreshes_timestamp_without_false_change_event(monkeypatch):
    serve._CODELOC_CACHE.clear()
    serve._CODELOC_INFLIGHT.clear()
    serve._CODELOC_NOTIFY.clear()
    projection = {"worktree": "/repo", "branch": "main",
                  "is_worktree": False, "main_repo": "/repo"}
    old_timestamp = time.time() - 30
    serve._CODELOC_CACHE["unchanged"] = (old_timestamp, projection, None)
    monkeypatch.setattr(serve, "_resume_cwd_for", lambda sid: "/repo")

    class Worktree:
        @staticmethod
        def code_location_for_cwd(cwd):
            return dict(projection)

    monkeypatch.setattr(serve, "_worktree", Worktree())
    before = serve._CODELOC_EVENT_SEQ[0]
    assert serve._request_codeloc_refresh("unchanged", 0) is True
    deadline = time.time() + 2
    while (serve._CODELOC_CACHE["unchanged"][0] == old_timestamp
           and time.time() < deadline):
        time.sleep(.01)
    assert serve._CODELOC_CACHE["unchanged"][0] > old_timestamp
    assert serve._CODELOC_EVENT_SEQ[0] == before


def test_repo_signal_targets_only_cards_in_changed_repo(monkeypatch):
    calls = _reset(monkeypatch)
    now = time.time()
    serve._CODELOC_CACHE.update({
        "main": (now, {"main_repo": "/repo"}, {}),
        "child": (now, {"main_repo": "/repo"}, {}),
        "unrelated": (now, {"main_repo": "/elsewhere"}, {}),
    })

    assert serve._request_repo_codeloc_refresh("/repo", "new-child") == 3
    assert set(calls) == {"main", "child", "new-child"}
    assert "unrelated" not in calls


def test_attention_inbox_owner_drain_signals_exact_sid(tmp_path, monkeypatch):
    calls = _reset(monkeypatch)
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    _store, card = _bound_store(tmp_path, "hooked")
    monkeypatch.setattr(
        serve, "_attention_holder_identity_resolver",
        _exact_hook_resolver(card["card_id"]),
    )
    _attention.enqueue(
        tmp_path, sid="hooked", agent="codex", event="UserPromptSubmit",
        status="running", event_id="hooked-prompt",
    )
    serve._drain_attention_inbox()
    assert calls == ["hooked"]


def test_queued_hook_is_not_lost_on_first_owner_tick_after_restart(
        tmp_path, monkeypatch):
    calls = _reset(monkeypatch)
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    _store, card = _bound_store(tmp_path, "fresh")
    monkeypatch.setattr(
        serve, "_attention_holder_identity_resolver",
        _exact_hook_resolver(card["card_id"]),
    )
    _attention.enqueue(
        tmp_path, sid="fresh", agent="codex", event="UserPromptSubmit",
        status="running", event_id="fresh-prompt",
    )

    serve._drain_attention_inbox()
    assert calls == ["fresh"]


def test_live_snapshot_never_schedules_git_refresh(tmp_path, monkeypatch):
    calls = _reset(monkeypatch)
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    _bound_store(tmp_path, "running", "running")
    monkeypatch.setattr(serve, "_holder_generating", lambda sid: True)
    serve.live_snapshot()
    assert calls == []

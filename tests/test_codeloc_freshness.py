"""Targeted git-status freshness: hot cards refresh without scanning cold cards."""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import serve  # noqa: E402


def _reset(monkeypatch):
    serve._CODELOC_CACHE.clear()
    serve._CODELOC_INFLIGHT.clear()
    serve._CODELOC_NOTIFY.clear()
    serve._LIVE_CODELOC_MTIMES.clear()
    calls = []
    monkeypatch.setattr(serve, "_codeloc_refresh_async", calls.append)
    return calls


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


def test_live_hook_file_change_signals_exact_sid(tmp_path, monkeypatch):
    calls = _reset(monkeypatch)
    monkeypatch.setattr(serve, "LIVE_DIR", tmp_path)
    rec = tmp_path / "hooked.json"
    rec.write_text(json.dumps({"session_id": "hooked", "status": "idle"}))
    old_baseline = time.time() - 60
    os.utime(rec, (old_baseline, old_baseline))

    serve.live_snapshot()  # an old first sight establishes the restart baseline
    assert calls == []

    old = rec.stat().st_mtime_ns
    rec.write_text(json.dumps({"session_id": "hooked", "status": "done_unread"}))
    os.utime(rec, ns=(old + 1_000_000, old + 1_000_000))
    serve.live_snapshot()
    assert calls == ["hooked"]


def test_recent_hook_is_not_lost_on_first_poll_after_restart(tmp_path, monkeypatch):
    calls = _reset(monkeypatch)
    monkeypatch.setattr(serve, "LIVE_DIR", tmp_path)
    (tmp_path / "fresh.json").write_text(json.dumps({
        "session_id": "fresh", "status": "done_unread",
    }))

    serve.live_snapshot()
    assert calls == ["fresh"]


def test_running_card_uses_short_ttl_without_touching_quiet_card(tmp_path, monkeypatch):
    calls = _reset(monkeypatch)
    monkeypatch.setattr(serve, "LIVE_DIR", tmp_path)
    (tmp_path / "running.json").write_text(json.dumps({
        "session_id": "running", "status": "running",
    }))
    now = time.time()
    serve._CODELOC_CACHE.update({
        "running": (now - 4, {"main_repo": "/repo"}, {}),
        "quiet": (now - 119, {"main_repo": "/other"}, {}),
    })

    serve.live_snapshot()
    assert calls == ["running"]

"""DD-059: unbound Agent conversations are chats, never Cards."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
import _control_plane  # noqa: E402
import summarize  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "serve_unbound_sessions", REPO / "bin" / "serve.py",
)
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


def _summary(sid: str, title: str) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        "---\n"
        f"session_id: {sid}\n"
        "cwd: /work/project\n"
        f"last_activity_at: {now}\n"
        "user_turns: 2\n"
        f"title: {title}\n"
        "status_guess: active\n"
        "---\n"
        "# 目标\n处理当前工作。\n# 当前状态\n进行中。\n"
    )


def test_unbound_conversation_never_calls_summary_ai(tmp_path, monkeypatch):
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    _control_plane.Store(tmp_path / "control-plane.sqlite").initialize()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "sid-chat.json").write_text(json.dumps({
        "session_id": "sid-chat", "agent": "codex", "user_message_count": 2,
    }))
    monkeypatch.setattr(summarize, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(summarize, "SESSIONS_DIR", sessions)

    assert summarize.summarize_one("sid-chat") == 2


def test_authoritative_assembly_removes_old_unbound_card(tmp_path):
    cache = tmp_path / "cache"
    summaries = cache / "summaries"
    summaries.mkdir(parents=True)
    store = _control_plane.Store(cache / "control-plane.sqlite")
    created = store.create_card(
        name="正式卡片", idempotency_key="owned", launch_token="new-owned",
        open_tab=False,
    )
    store.bind_session(sid="sid-owned", agent="codex", launch_token="new-owned")
    (summaries / "sid-owned.md").write_text(_summary("sid-owned", "正式卡片"))
    (summaries / "sid-chat.md").write_text(_summary("sid-chat", "闲聊幽灵卡"))
    (cache / "dashboard.json").write_text(json.dumps({
        "schema_version": 3,
        "workspaces": [{"name": "project", "cwd": "/work/project", "initiatives": [{
            "id": "card::sid-chat", "name": "闲聊幽灵卡",
            "sessions": ["sid-chat"], "last_activity_at": "9999-01-01T00:00:00Z",
        }]}],
    }))
    env = {
        **os.environ,
        "STRAY_CACHE_DIR": str(cache),
        "STRAY_CONTROL_PLANE_AUTHORITATIVE": "1",
        "STRAY_NO_BG": "1",
    }

    result = subprocess.run(
        [sys.executable, str(REPO / "bin" / "classify.py")], env=env,
        capture_output=True, text=True, timeout=30,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    dashboard = json.loads((cache / "dashboard.json").read_text())
    cards = [
        card for workspace in dashboard["workspaces"]
        for card in workspace.get("initiatives") or []
    ]
    assert [card["id"] for card in cards] == [created["card_id"]]


def test_authoritative_hot_read_hides_stale_unbound_rows(
        tmp_path, monkeypatch):
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    created = store.create_card(
        name="正式卡片", idempotency_key="hot-read", launch_token="new-hot-read",
        open_tab=False,
    )
    store.bind_session(
        sid="sid-owned", agent="codex", launch_token="new-hot-read",
    )
    mindmap = {"workspaces": [{"name": "project", "initiatives": [
        {"id": "card::sid-chat", "sessions": ["sid-chat"]},
        {"id": "sealed::mr::1", "sealed": True, "sessions": []},
        {"id": "card::sid-owned", "sessions": ["sid-owned"]},
    ]}]}

    serve._attach_control_lifecycle(mindmap)

    assert {
        card["id"] for card in mindmap["workspaces"][0]["initiatives"]
    } == {"sealed::mr::1", created["card_id"]}

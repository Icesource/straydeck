"""DD-059: unbound Agent conversations are chats, never Cards."""
from __future__ import annotations

import importlib.util
import copy
import json
import os
import subprocess
import sys
import pytest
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


@pytest.mark.parametrize("has_live_summary", [True, False])
@pytest.mark.parametrize("cutover_flag", ["1", None])
def test_sealed_segment_stays_with_its_exact_card_without_completing_work(
        tmp_path, monkeypatch, has_live_summary, cutover_flag):
    if cutover_flag is None:
        monkeypatch.delenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", raising=False)
    else:
        monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", cutover_flag)
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    created = store.create_card(
        name="AE 网关多租户校验", agent="codex", idempotency_key="hsf",
        launch_token="hsf-token", open_tab=False,
    )
    store.bind_session(sid="old-sid", agent="codex", launch_token="hsf-token")
    store.bind_session(sid="current-sid", agent="codex",
                       card_id=created["card_id"], source="resume")
    before = store.card(created["card_id"])
    mr = {"type": "cr", "ref_id": "29484703", "status": "open"}
    doc = {"type": "doc", "title": "路由标准化设计", "url": "https://example.com/design"}
    segment = {
        "id": "sealed::tid::cr::29484703", "name": "HSF跨VPC路由标准化",
        "sealed": True, "status": "done", "sessions": [],
        "origin_session": "old-sid", "summary": "设计文档已推送",
        "artifacts": [dict(mr, status="merged"), doc],
    }
    live = {"id": created["card_id"], "sessions": ["current-sid"],
            "progress": "待核对 Router 接口兼容性", "artifacts": [mr]}
    mindmap = {"workspaces": [{"initiatives": [segment] + ([live] if has_live_summary else [])}]}

    serve._attach_control_lifecycle(mindmap)
    cards = [c for w in mindmap["workspaces"] for c in w["initiatives"]]
    assert len(cards) == 1
    card = cards[0]
    assert card["id"] == created["card_id"]
    assert card["name"] == "AE 网关多租户校验"
    assert card["work_state"] == "active"
    assert card["agent_activity"] == before["agent_activity"]
    assert not card.get("sealed")
    assert card["sealed_segments"] == [segment]
    assert len(card["artifacts"]) == 2
    if has_live_summary:
        assert card["progress"] == live["progress"]
        assert card["artifacts"][0]["status"] == "open"
    projected = copy.deepcopy(mindmap)
    serve._attach_control_lifecycle(mindmap)
    assert mindmap == projected
    assert store.card(created["card_id"])["revision"] == before["revision"]

    # An archived owner's old segment must not return as a standalone Card.
    store.set_work_state(created["card_id"], "archived")
    archived = {"workspaces": [{"initiatives": [segment]}]}
    serve._attach_control_lifecycle(archived)
    assert not any(w["initiatives"] for w in archived["workspaces"])

@pytest.mark.parametrize('has_store', [False, True])
def test_external_history_is_not_scanned_or_summarized(tmp_path, monkeypatch, has_store):
    import extract
    if has_store:
        _control_plane.Store(tmp_path / 'control-plane.sqlite').initialize()
    monkeypatch.setattr(extract, 'CACHE_DIR', tmp_path)
    class ExternalHistory:
        def iter_sessions(self):
            raise AssertionError('external history must not be enumerated')
        def find_session(self, sid):
            raise AssertionError('unregistered SID must not be looked up')
    monkeypatch.setattr(extract, '_TRANSCRIPT', ExternalHistory())
    monkeypatch.setattr(extract, '_CODEX_TRANSCRIPT', ExternalHistory())
    assert extract.main([]) == 0
    assert extract.main(['--sid', 'external']) == 0
    assert not (tmp_path / 'sessions').exists()


def test_empty_board_does_not_start_history_sync(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, 'CACHE_DIR', tmp_path)
    monkeypatch.setattr(serve, 'PIPELINE_RUN', REPO / 'bin' / 'pipeline-run.sh')
    monkeypatch.setattr(serve, '_FIRST_SYNC_RUN_ACTIVE', False)
    states = []
    monkeypatch.setattr(serve, '_write_sync_status', lambda *a, **kw: states.append(a))
    monkeypatch.setattr(serve, '_background_worker', lambda: pytest.fail('no worker needed'))
    assert serve._start_window_sync(240) is False
    assert states[0][0] == 'empty'


def test_spawn_requires_an_enrolled_parent(tmp_path, monkeypatch):
    store = _control_plane.Store(tmp_path / 'control-plane.sqlite')
    store.initialize()
    monkeypatch.setattr(serve, '_control_store', lambda: store)
    handler = object.__new__(serve.Handler)
    handler._reply = lambda status, payload: (status, payload)
    status, payload = handler._handle_new_session({
        'cwd': str(tmp_path), 'parent': 'external-session', 'worktree': True})
    assert status == 409 and payload['error'] == 'unmanaged_parent'
    assert store.cards() == []

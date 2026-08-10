"""Regression: live status must not infer 'running' from non-turn jsonl writes.
A card flipped to 运行中 with no message sent — because ai-title / file-history-snapshot
/ attachment / sub-agent(isSidechain) writes bump the file mtime, and the old code
used mtime as the "AI is working" signal. _last_turn_epoch ignores those.
Run: python3 tests/test_live_status.py
"""
import importlib.util
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))   # serve imports siblings (_subcard_api …)
_spec = importlib.util.spec_from_file_location("serve", os.path.join(REPO, "bin", "serve.py"))
serve = importlib.util.module_from_spec(_spec)
try:
    _spec.loader.exec_module(serve)            # safe: server only starts under __main__
except SystemExit:
    pass


def _iso(ep):
    return datetime.fromtimestamp(ep, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _write(path, entries):
    with open(path, "w") as f:
        for e in entries:
            f.write(json.dumps(e) + "\n")


def test_ignores_non_turn_writes():
    now = time.time()
    old_turn = now - 30000        # last real turn: ~8h ago
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "s.jsonl")
        _write(p, [
            {"type": "user", "timestamp": _iso(old_turn), "message": {"role": "user"}},
            {"type": "assistant", "timestamp": _iso(old_turn + 5), "message": {"role": "assistant"}},
            # recent NON-turn writes that bump file mtime but are not the AI working:
            {"type": "ai-title", "timestamp": _iso(now - 10)},
            {"type": "file-history-snapshot", "timestamp": _iso(now - 8)},
            {"type": "user", "timestamp": _iso(now - 6), "isSidechain": True, "message": {"role": "user"}},
        ])
        os.utime(p, (now, now))   # file mtime = now (fresh)
        lt = serve._last_turn_epoch(p)
        assert abs(lt - (old_turn + 5)) < 2, f"should be the real turn ~8h ago, got {now - lt:.0f}s ago"
        assert (now - lt) > 3000, "must read as stale (no recent real turn) → won't fake running"


def test_counts_a_real_recent_turn():
    now = time.time()
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "s.jsonl")
        _write(p, [
            {"type": "user", "timestamp": _iso(now - 4000), "message": {"role": "user"}},
            {"type": "assistant", "timestamp": _iso(now - 20), "message": {"role": "assistant"}},
        ])
        lt = serve._last_turn_epoch(p)
        assert (now - lt) < 60, "a real recent assistant turn must count → running still detected"


def test_counts_codex_response_item_turns():
    now = time.time()
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "codex.jsonl")
        _write(p, [
            {"timestamp": _iso(now - 18), "type": "response_item", "payload": {
                "type": "message", "role": "user", "content": []}},
            {"timestamp": _iso(now - 7), "type": "response_item", "payload": {
                "type": "message", "role": "assistant", "content": []}},
            {"timestamp": _iso(now - 2), "type": "event_msg", "payload": {
                "type": "token_count"}},
        ])
        lt = serve._last_turn_epoch(p)
        assert abs(lt - (now - 7)) < 2


def test_fresh_codex_turn_recovers_done_unread_after_a_missed_prompt_hook(monkeypatch):
    now = time.time()
    status_since = _iso(now - 45)
    monkeypatch.setattr(serve._attention, "read_statuses", lambda *_args, **_kwargs: {
        "codex-sid": {
            "status": "done_unread",
            "status_since": status_since,
            "observed_at": status_since,
        },
    })
    monkeypatch.setattr(serve, "_session_jsonl_path", lambda _sid: "/tmp/codex.jsonl")
    monkeypatch.setattr(serve, "_last_turn_epoch", lambda _path: now - 10)
    monkeypatch.setattr(serve, "_holder_generating", lambda _sid: True)
    monkeypatch.setattr(serve, "_request_codeloc_refresh", lambda *_args: None)

    snapshot = serve.live_snapshot({"codex-sid"})

    assert snapshot["codex-sid"]["status"] == "running"
    assert snapshot["codex-sid"]["_inferred"] == "jsonl-fresh"


def test_active_codex_task_outranks_done_and_transcript_silence(monkeypatch, tmp_path):
    now = time.time()
    status_since = _iso(now - 1800)
    transcript = tmp_path / "active-codex.jsonl"
    _write(transcript, [{
        "timestamp": _iso(now - 1200),
        "type": "event_msg",
        "payload": {"type": "task_started", "turn_id": "turn-active"},
    }])
    with transcript.open("a") as handle:
        handle.write(json.dumps({
            "timestamp": _iso(now - 600),
            "type": "event_msg",
            "payload": {"type": "token_count", "padding": "x" * (1100 * 1024)},
        }) + "\n")
    assert transcript.stat().st_size > serve._attention.CODEX_TASK_TAIL_BYTES
    monkeypatch.setattr(serve._attention, "read_statuses", lambda *_args, **_kwargs: {
        "codex-sid": {
            "agent": "codex",
            "transcript_path": str(transcript),
            "status": "done_unread",
            "status_since": status_since,
            "observed_at": status_since,
        },
    })
    monkeypatch.setattr(serve, "_holder_generating", lambda _sid: None)
    monkeypatch.setattr(serve, "_request_codeloc_refresh", lambda *_args: None)

    snapshot = serve.live_snapshot({"codex-sid"})

    assert snapshot["codex-sid"]["status"] == "running"
    assert snapshot["codex-sid"]["_inferred"] == "codex-task-active"

    with transcript.open("a") as handle:
        handle.write(json.dumps({
            "timestamp": _iso(now),
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": "turn-active"},
        }) + "\n")
    assert serve._attention.codex_task_state(transcript) == "complete"


def test_resumed_sid_resolves_origin_rollout_from_stable_card(monkeypatch, tmp_path):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    serve._JSONL_PATH_CACHE.clear()
    store = serve._control_store()
    created = store.create_card(
        name="续聊卡", agent="codex", cwd="/repo",
        idempotency_key="resume-transcript", launch_token="resume-transcript",
    )
    transcript = tmp_path / "origin-rollout.jsonl"
    transcript.write_text("{}\n")
    store.bind_session(
        sid="sid-origin", agent="codex", launch_token="resume-transcript",
        transcript_path=str(transcript), event_id="bind-origin-transcript",
    )
    store.bind_session(
        sid="sid-resumed", agent="codex", source="resume",
        card_id=created["card_id"], event_id="bind-resumed-transcript",
    )

    assert serve._session_jsonl_path("sid-resumed") == str(transcript)


def test_empty_or_missing():
    assert serve._last_turn_epoch("") == 0.0
    assert serve._last_turn_epoch("/no/such/file.jsonl") == 0.0


def test_parent_links_do_not_depend_on_code_location():
    """Cold restart: parent overlay survives an unavailable git/worktree helper."""
    old_created_json, old_worktree = serve.CREATED_JSON, serve._worktree
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "created-cards.json")
        with open(p, "w") as f:
            json.dump({"tok": {"sid": "child", "parent": "parent"}}, f)
        serve.CREATED_JSON = type(old_created_json)(p)
        serve._worktree = None
        mm = {"workspaces": [{"initiatives": [
            {"id": "card::child", "sessions": ["child"]},
        ]}]}
        try:
            assert serve._attach_code_location(mm) == 0
            assert "parent_session_id" not in mm["workspaces"][0]["initiatives"][0]
            assert serve._attach_parent_links(mm) == 1
            assert mm["workspaces"][0]["initiatives"][0]["parent_session_id"] == "parent"
        finally:
            serve.CREATED_JSON, serve._worktree = old_created_json, old_worktree




def test_holder_generating_maps_pane_to_status(monkey=None):
    """抓屏地面真相:同样『安静的 running』,pane 在生成→保持 running;
    pane 在等输入→needs_you(用户 bug:子卡等确认却显示运行中)。"""
    import types
    # 直接测纯判据:_holder_generating 读 _TERMINALS + tmux capture。
    # 这里替身掉 tmux 调用,验证 'esc to interrupt' 的有无 → True/False。
    holder = "stray-test-xyz"
    serve._TERMINALS["sid-x"] = {"holder": "tmux", "name": holder}
    serve._PANE_CACHE.clear()
    import subprocess as _sp
    real = serve.subprocess.run
    real_which = serve.shutil.which
    def fake_run(args, **kw):
        out = ("footer ⏵⏵ bypass permissions on · esc to interrupt"
               if FAKE_PANE[0] else "footer ⏵⏵ bypass permissions on (shift+tab)\n❯ ")
        return types.SimpleNamespace(stdout=out, returncode=0)
    serve.subprocess.run = fake_run
    serve.shutil.which = lambda command: (
        "/test/bin/tmux" if command == "tmux" else real_which(command))
    try:
        FAKE_PANE[0] = True;  serve._PANE_CACHE.clear()
        assert serve._holder_generating("sid-x") is True      # 生成中
        # 刚转入「没在生成」→ grace 窗口内乐观判 True(滤动作间隙瞬时态)
        FAKE_PANE[0] = False; serve._PANE_CACHE.clear()
        assert serve._holder_generating("sid-x") is True      # 持续性闸门未到
        # 把 not-gen 起点回拨到超过 PANE_WAIT_STABLE → 确认为「等输入」
        h = serve._PANE_CACHE[holder]
        serve._PANE_CACHE[holder] = (0, False, h[2] - serve.PANE_WAIT_STABLE - 1)
        assert serve._holder_generating("sid-x") is False     # 稳定等待 → False
        assert serve._holder_generating("no-holder") is None  # 没 holder→未知
    finally:
        serve.subprocess.run = real
        serve.shutil.which = real_which
        serve._TERMINALS.pop("sid-x", None)


FAKE_PANE = [True]


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in fns:
        try:
            fn(); print(f"  ok   {fn.__name__}")
        except Exception as e:
            failed += 1; print(f"  FAIL {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)

"""DD-057 day-zero onboarding and first-card bootstrap contracts."""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bin"))
import serve  # noqa: E402
from _control_plane import Store

def enroll(cache, sid, agent="codex", cwd=""):
    store = Store(cache / "control-plane.sqlite")
    card = store.create_card(agent=agent, cwd=str(cwd), idempotency_key=sid, name="First Codex card")
    store.bind_session(sid=sid, card_id=card["card_id"], agent=agent)
    return card



def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _json_get(url: str, timeout: float = 2.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.load(response)


def _wait_for(url: str, predicate, timeout: float = 45.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = _json_get(url)
            if predicate(last):
                return last
        except Exception as error:  # process may still be binding the port
            last = error
        time.sleep(0.2)
    raise AssertionError(f"timed out waiting for {url}: {last}")


def _summary(sid: str, cwd: Path, at: str) -> str:
    return (
        "---\n"
        f"session_id: {sid}\n"
        f"cwd: {cwd}\n"
        f"last_activity_at: {at}\n"
        "user_turns: 1\n"
        f"updated_at: {at}\n"
        "title: First Codex card\n"
        "status_guess: active\n"
        "resource_map_signal: none\n"
        "next_step: Open the card in Stray\n"
        "---\n"
        "# 目标\nVerify first-use onboarding.\n"
        "# 当前状态\nThe first Codex card is ready.\n"
        "# 已下的决定\n- Use the real isolated pipeline.\n"
        "# 产物\n(none)\n"
        "# 下一步\nOpen the card in Stray.\n"
        "# 待解决\n(none)\n"
    )


def test_partial_first_sync_with_summary_is_still_assemblable(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    sessions = cache / "sessions"
    summaries = cache / "summaries"
    sessions.mkdir(parents=True)
    summaries.mkdir()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    (sessions / "sid-partial.json").write_text(json.dumps({
        "session_id": "sid-partial",
        "agent": "codex",
        "last_activity_at": now,
        "user_message_count": 1,
        "is_automation": False,
    }))
    (summaries / "sid-partial.md").write_text(_summary("sid-partial", tmp_path, now))
    monkeypatch.setattr(serve, "CACHE_DIR", cache)
    enroll(cache, "sid-partial")

    assert serve._dirty_hot_sessions(240) == []
    assert serve._has_recent_summarized(240) is True


def test_first_sync_retry_reuses_the_active_run(tmp_path, monkeypatch):
    class Worker:
        cli = "codex"

        @staticmethod
        def available():
            return True

    monkeypatch.setattr(serve, "PIPELINE_RUN", tmp_path / "pipeline-run.sh")
    serve.PIPELINE_RUN.touch()
    monkeypatch.setattr(serve, "_ui_en", lambda: True)
    monkeypatch.setattr(serve, "_auth_mode", lambda: "unknown")
    monkeypatch.setattr(serve, "_background_worker", lambda: Worker())
    monkeypatch.setattr(serve, "_FIRST_SYNC_RUN_ACTIVE", True)

    assert serve._start_window_sync(240) is True
    assert serve._FIRST_SYNC_RUN_ACTIVE is True


def test_first_sync_waits_for_an_active_layer2_owner(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    lock = cache / ".locks" / "layer2.lock.d"
    lock.mkdir(parents=True)
    dashboard = cache / "dashboard.json"
    monkeypatch.setattr(serve, "CACHE_DIR", cache)
    monkeypatch.setattr(serve, "DASHBOARD_JSON", dashboard)

    def finish_assembly():
        dashboard.write_text(json.dumps({
            "workspaces": [{"initiatives": [{"id": "card::first"}]}],
        }))
        lock.rmdir()

    timer = serve.threading.Timer(0.05, finish_assembly)
    timer.start()
    try:
        assert serve._wait_for_first_sync_assembly(timeout=1.0) is True
    finally:
        timer.join(timeout=1.0)


@pytest.mark.parametrize("returncode, log_tail", [
    (4, ""),
    (0, "[pipeline]   AI call failed for sid-one"),
    (0, "[pipeline]   summarize sid-one returned rc=1"),
    (0, "[summarize] jsonl not found for sid-one"),
])
def test_first_sync_surfaces_tolerated_pipeline_failures(returncode, log_tail):
    assert serve._first_sync_pipeline_failed(returncode, log_tail) is True


def test_first_sync_accepts_a_clean_pipeline_log():
    assert serve._first_sync_pipeline_failed(0, "[pipeline] done") is False


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_enrolled_agent_session_generates_first_content_in_isolated_cache(
        tmp_path, agent):
    """Run the real extract -> summarize -> assemble -> HTTP chain.

    A private source copy makes this safe even if cache routing regresses: both
    the intended STRAY_CACHE_DIR and an accidental checkout/cache stay under
    tmp_path, never the user's production checkout.
    """
    checkout = tmp_path / "checkout"
    shutil.copytree(ROOT / "bin", checkout / "bin")
    shutil.copytree(ROOT / "prompts", checkout / "prompts")
    if (ROOT / "VERSION").exists():
        shutil.copy2(ROOT / "VERSION", checkout / "VERSION")

    home = tmp_path / "home"
    cache = tmp_path / "isolated-cache"
    work = tmp_path / "work"
    fake_bin = tmp_path / "fake-bin"
    home.mkdir()
    cache.mkdir()
    work.mkdir()
    fake_bin.mkdir()

    sid = f"019f-day0-{agent}-first-card"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if agent == "codex":
        transcript = (
            home / ".codex" / "sessions" / "2026" / "08" / "07"
            / f"rollout-2026-08-07T00-00-00-{sid}.jsonl"
        )
        rows = (
            {"type": "session_meta", "timestamp": now,
             "payload": {"id": sid, "cwd": str(work), "timestamp": now}},
            {"type": "event_msg", "timestamp": now,
             "payload": {"type": "user_message", "message": "set up my first card"}},
            {"type": "event_msg", "timestamp": now,
             "payload": {"type": "agent_message", "message": "onboarding is ready"}},
        )
    else:
        transcript = home / ".claude" / "projects" / "-work" / f"{sid}.jsonl"
        rows = (
            {"type": "user", "timestamp": now, "cwd": str(work),
             "message": {"role": "user", "content": "set up my first card"}},
            {"type": "assistant", "timestamp": now, "cwd": str(work),
             "message": {"role": "assistant", "content": [
                 {"type": "text", "text": "onboarding is ready"},
             ]}},
        )
    transcript.parent.mkdir(parents=True)
    transcript.write_text("\n".join(json.dumps(row) for row in rows) + "\n")

    summary = _summary(sid, work, now)
    fake_agent = fake_bin / agent
    if agent == "codex":
        fake_agent.write_text(
            "#!/usr/bin/env python3\n"
            "import json\n"
            f"summary = {summary!r}\n"
            "print(json.dumps({'type':'thread.started','thread_id':'fake'}))\n"
            "print(json.dumps({'type':'item.completed','item':"
            "{'type':'agent_message','text':summary}}))\n"
            "print(json.dumps({'type':'turn.completed','usage':"
            "{'input_tokens':10,'output_tokens':10}}))\n"
        )
    else:
        fake_agent.write_text(
            "#!/usr/bin/env python3\n"
            "import json\n"
            f"summary = {summary!r}\n"
            "print(json.dumps({'result':summary,'usage':"
            "{'input_tokens':10,'output_tokens':10},'total_cost_usd':0}))\n"
        )
    fake_agent.chmod(0o755)
    (cache / "config.json").write_text(json.dumps({
        "lang": "en",
        "default_agent": agent,
        "codex_ingest": agent == "codex",
    }))

    enroll(cache, sid, agent, work)
    port = _free_port()
    env = {
        **os.environ,
        "HOME": str(home),
        "CODEX_HOME": str(home / ".codex"),
        "PATH": str(fake_bin) + os.pathsep + os.environ.get("PATH", ""),
        "STRAY_CACHE_DIR": str(cache),
        "STRAY_PROJECTS_DIR": str(home / ".claude" / "projects"),
        "STRAY_PORTS": str(port),
        "STRAY_FIRST_SYNC_HOURS": "240",
        "STRAY_FIRST_SYNC_MAX": "5",
        "STRAY_FIRST_SYNC_MIN_TURNS": "1",
        # Several legacy unit modules set this process-wide during collection.
        # Day-zero acceptance intentionally opts back into the background sync.
        "STRAY_NO_BG": "0",
    }
    process = subprocess.Popen(
        [sys.executable, str(checkout / "bin" / "serve.py"), "--no-open"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        _wait_for(
            f"http://127.0.0.1:{port}/ping",
            lambda body: body.get("service") == "claude-stray",
        )
        data = _wait_for(
            f"http://127.0.0.1:{port}/api/data",
            lambda body: (
                body.get("sync", {}).get("state") == "ok"
                and any(
                    workspace.get("initiatives")
                    for workspace in (
                        (body.get("mindmap") or {}).get("workspaces") or []
                    )
                )
            ),
        )
        cards = [
            card
            for workspace in data["mindmap"]["workspaces"]
            for card in workspace.get("initiatives") or []
        ]
        assert len(cards) == 1
        assert cards[0]["sessions"] == [sid]
        assert cards[0]["agent"] == agent
        assert cards[0]["name"] == "First Codex card"
        assert (cache / "sessions" / f"{sid}.json").exists()
        assert (cache / "summaries" / f"{sid}.md").exists()
        assert (cache / "dashboard.json").exists()
        assert data["sync"]["state"] == "ok"
        assert not (checkout / "cache" / "dashboard.json").exists()
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        if process.returncode not in (0, -15):
            output = process.stdout.read() if process.stdout else ""
            raise AssertionError(f"isolated serve exited {process.returncode}:\n{output}")

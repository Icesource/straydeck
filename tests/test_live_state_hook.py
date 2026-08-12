"""The synchronous live hook only appends version-neutral Attention facts."""
import importlib.util
import json
from pathlib import Path


HOOK = Path(__file__).resolve().parent.parent / "bin" / "live-state.py"


def _load():
    spec = importlib.util.spec_from_file_location("live_state_hook", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _pending(cache: Path) -> list[dict]:
    root = cache / "hook-inbox" / "attention" / "pending"
    return [json.loads(path.read_text()) for path in sorted(root.glob("*.json"))]


def test_hook_writes_inbox_not_live_json_or_sqlite(tmp_path, monkeypatch):
    monkeypatch.setenv("STRAY_CACHE_DIR", str(tmp_path))
    # The suite commonly runs inside a newly-created Stray card whose process
    # legitimately inherits this token.  This case asserts the no-token path.
    monkeypatch.delenv("STRAY_CREATED_TOKEN", raising=False)
    monkeypatch.delenv("STRAY_CHAT_TOKEN", raising=False)
    monkeypatch.delenv("STRAY_CARD_ID", raising=False)
    monkeypatch.delenv("STRAY_ATTEMPT_ID", raising=False)
    monkeypatch.delenv("STRAY_LAUNCH_TOKEN", raising=False)
    monkeypatch.delenv("STRAY_GENERATION", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    mod = _load()
    mod._driver_identity = lambda: (None, None)
    mod.record_payload({
        "session_id": "sid-one",
        "hook_event_name": "UserPromptSubmit",
        "turn_id": "turn-one",
        "cwd": "/repo",
    }, "codex")

    assert not (tmp_path / "live").exists()
    assert not (tmp_path / "control-plane.sqlite").exists()
    assert _pending(tmp_path) == [{
        "version": 1,
        "event_id": "hook::UserPromptSubmit::codex::sid-one::turn::turn-one",
        "sid": "sid-one",
        "agent": "codex",
        "event": "UserPromptSubmit",
        "phase": "running",
        "reason": None,
        "session_source": "",
        "cwd": "/repo",
        "launch_token": "",
        "card_id": "",
        "attempt_id": "",
        "generation": None,
        "transcript_path": "",
        "turn_id": "turn-one",
        "holder_pane": "",
        "driver_pid": None,
        "driver_pgid": None,
        "observed_at": _pending(tmp_path)[0]["observed_at"],
    }]


def test_retry_of_same_hook_replaces_one_pending_envelope(tmp_path, monkeypatch):
    monkeypatch.setenv("STRAY_CACHE_DIR", str(tmp_path))
    mod = _load()
    payload = {
        "session_id": "sid-one",
        "hook_event_name": "Stop",
        "turn_id": "turn-one",
    }
    mod.record_payload(payload, "codex")
    mod.record_payload(payload, "codex")
    events = _pending(tmp_path)
    assert len(events) == 1
    assert events[0]["phase"] == "done_unread"


def test_session_start_carries_launch_token_for_serve_owned_binding(
        tmp_path, monkeypatch):
    monkeypatch.setenv("STRAY_CACHE_DIR", str(tmp_path))
    monkeypatch.delenv("STRAY_LAUNCH_TOKEN", raising=False)
    monkeypatch.delenv("STRAY_CARD_ID", raising=False)
    monkeypatch.delenv("STRAY_ATTEMPT_ID", raising=False)
    monkeypatch.delenv("STRAY_GENERATION", raising=False)
    monkeypatch.setenv("STRAY_CREATED_TOKEN", "created-one")
    mod = _load()
    binds = []
    mod._bind_codex_sid = lambda sid, cwd: binds.append((sid, cwd))

    mod.record_payload({
        "session_id": "sid-one",
        "hook_event_name": "SessionStart",
        "cwd": "/repo",
    }, "codex")

    assert binds == [("sid-one", "/repo")]
    event = _pending(tmp_path)[0]
    assert event["event"] == "SessionStart"
    # SessionStart is identity evidence only. It cannot manufacture a Card
    # attention transition (and in particular can never create explicit idle).
    assert event["phase"] == "unknown"
    assert event["launch_token"] == "created-one"


def test_clear_session_start_preserves_upstream_source(tmp_path, monkeypatch):
    monkeypatch.setenv("STRAY_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("STRAY_CARD_ID", "card::work-surface")
    mod = _load()
    mod._bind_codex_sid = lambda *_args: None

    mod.record_payload({
        "session_id": "sid-after-clear",
        "hook_event_name": "SessionStart",
        "source": "clear",
        "cwd": "/repo",
    }, "codex")

    event = _pending(tmp_path)[0]
    assert event["event"] == "SessionStart"
    assert event["session_source"] == "clear"
    assert event["phase"] == "unknown"


def test_hook_envelope_carries_stable_card_and_foreground_holder_identity(
        tmp_path, monkeypatch):
    monkeypatch.setenv("STRAY_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("STRAY_CARD_ID", "card::stable")
    monkeypatch.setenv("STRAY_ATTEMPT_ID", "attempt::stable")
    monkeypatch.setenv("STRAY_LAUNCH_TOKEN", "launch-stable")
    monkeypatch.setenv("STRAY_GENERATION", "4")
    monkeypatch.setenv("TMUX_PANE", "%12")
    mod = _load()
    monkeypatch.setattr(mod.os, "getppid", lambda: 4321)
    monkeypatch.setattr(mod.os, "getpgid", lambda _pid: 4000)

    mod.record_payload({
        "session_id": "sid-stable",
        "hook_event_name": "UserPromptSubmit",
        "turn_id": "turn-stable",
        "cwd": "/repo",
    }, "codex")

    event = _pending(tmp_path)[0]
    assert event["card_id"] == "card::stable"
    assert event["attempt_id"] == "attempt::stable"
    assert event["launch_token"] == "launch-stable"
    assert event["generation"] == 4
    assert event["holder_pane"] == "%12"
    assert event["driver_pid"] == 4321
    assert event["driver_pgid"] == 4000


def test_codex_identity_binds_only_on_session_start(tmp_path, monkeypatch):
    monkeypatch.setenv("STRAY_CACHE_DIR", str(tmp_path))
    mod = _load()
    binds = []
    mod._bind_codex_sid = lambda sid, cwd: binds.append((sid, cwd))

    for event in ("UserPromptSubmit", "Stop", "PermissionRequest"):
        mod.record_payload({
            "session_id": "later-worker",
            "hook_event_name": event,
            "cwd": "/tmp/x",
        }, "codex")
    assert binds == []

    mod.record_payload({
        "session_id": "interactive",
        "hook_event_name": "SessionStart",
        "cwd": "/tmp/x",
    }, "codex")
    assert binds == [("interactive", "/tmp/x")]

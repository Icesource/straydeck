"""Real hook adapter writes DD-048 identity and attention state."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
from _control_plane import Store  # noqa: E402


def _load_hook():
    spec = importlib.util.spec_from_file_location("control_plane_live_hook", REPO / "bin" / "live-state.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_codex_session_start_binds_card_and_later_turn_updates_attention(tmp_path, monkeypatch):
    monkeypatch.setenv("STRAY_CACHE_DIR", str(tmp_path))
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
    assert store.card_for_sid("sid-hook") == created["card_id"]
    assert store.public_state(created["card_id"])["attention_phase"] == "not_started"

    payload["hook_event_name"] = "UserPromptSubmit"
    hook.read_stdin_with_timeout = lambda *a, **k: json.dumps(payload)
    assert hook.main(["--agent", "codex"]) == 0
    state = store.public_state(created["card_id"])
    assert state["attention_phase"] == "running"
    assert state["attempt"]["phase"] == "ready"

    payload["hook_event_name"] = "Stop"
    hook.read_stdin_with_timeout = lambda *a, **k: json.dumps(payload)
    assert hook.main(["--agent", "codex"]) == 0
    assert store.public_state(created["card_id"])["attention_phase"] == "done_unread"

    # Codex/Claude can repeat SessionStart while restoring the same session.
    # It must neither acknowledge the unread completion nor regress SQLite.
    payload["hook_event_name"] = "SessionStart"
    hook.read_stdin_with_timeout = lambda *a, **k: json.dumps(payload)
    assert hook.main(["--agent", "codex"]) == 0
    assert store.public_state(created["card_id"])["attention_phase"] == "done_unread"

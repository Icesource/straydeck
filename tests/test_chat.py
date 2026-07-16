"""Persistent chat history migration and Codex late sid binding."""
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
import _chat


def test_legacy_claude_marker_is_preserved(tmp_path):
    (tmp_path / "chat.json").write_text(json.dumps({
        "sid": "old-claude", "created_at": "2026-01-01T00:00:00Z"}))
    assert _chat.session_for(tmp_path, "claude")["sid"] == "old-claude"
    assert _chat.chat_sids(tmp_path) == {"old-claude"}

    _chat.write_session(tmp_path, "codex", token="new-chat-1", cwd=str(tmp_path))
    assert _chat.session_for(tmp_path, "claude")["sid"] == "old-claude"
    assert _chat.session_for(tmp_path, "codex")["token"] == "new-chat-1"


def test_codex_pending_chat_binds_without_losing_claude(tmp_path):
    _chat.write_session(tmp_path, "claude", sid="old-claude")
    _chat.write_session(tmp_path, "codex", token="new-chat-1", cwd=str(tmp_path))
    assert _chat.bind_pending(tmp_path, "codex", "codex-sid", str(tmp_path)) == "new-chat-1"
    assert _chat.chat_sids(tmp_path) == {"old-claude", "codex-sid"}
    assert _chat.session_for(tmp_path, "codex")["sid"] == "codex-sid"


def test_pending_chat_requires_matching_cwd(tmp_path):
    expected = tmp_path / "expected"
    expected.mkdir()
    _chat.write_session(tmp_path, "codex", token="tok", cwd=str(expected))
    assert _chat.bind_pending(tmp_path, "codex", "wrong", str(tmp_path)) is None
    assert _chat.session_for(tmp_path, "codex").get("sid") is None


def test_pending_chat_exact_token_cannot_be_stolen_by_another_session(tmp_path):
    _chat.write_session(tmp_path, "codex", token="wanted-token", cwd=str(tmp_path))
    assert _chat.bind_pending_token(tmp_path, "codex", "other-token", "wrong") is None
    assert _chat.session_for(tmp_path, "codex").get("sid") is None
    assert (_chat.bind_pending_token(tmp_path, "codex", "wanted-token", "right")
            == "wanted-token")
    assert _chat.session_for(tmp_path, "codex")["sid"] == "right"


def test_write_marker_remains_legacy_compatible(tmp_path):
    _chat.write_marker(tmp_path, "claude-sid", "now")
    assert _chat.session_for(tmp_path, "claude")["sid"] == "claude-sid"
    assert _chat.chat_sids(tmp_path) == {"claude-sid"}

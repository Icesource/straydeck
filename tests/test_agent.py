"""DD-045 Phase 0 — lock ClaudeAgent to today's exact behavior.

Phase 0 is a pure refactor. These tests are the contract that proves it: they
assert the literal flag strings, the status mapping and the transcript layout
that serve.py / live-state.py / extract.py rely on today. If a later agent
(codex) changes any of them, these fail.
"""
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bin"))

from _agent import (  # noqa: E402
    Agent,
    ClaudeAgent,
    Transcript,
    agent_for,
    default_agents,
)


@pytest.fixture()
def claude():
    return ClaudeAgent()


# --------------------------------------------------------------------------- #
# ① CLI flag surface — byte-for-byte with serve.py / _subcard_api.py
# --------------------------------------------------------------------------- #

def test_start_flags_match_serve_new_session(claude):
    # serve.py: `--session-id <sid> --dangerously-skip-permissions`
    assert claude.start_flags("abc-123") == [
        "--session-id", "abc-123", "--dangerously-skip-permissions",
    ]


def test_resume_flags_match_serve_resume(claude):
    # serve.py: `--dangerously-skip-permissions --resume <sid>` (this order)
    assert claude.resume_flags("abc-123") == [
        "--dangerously-skip-permissions", "--resume", "abc-123",
    ]


def test_start_flags_subcard_spawn_shape(claude):
    # _subcard_api.py: session-id, skip-perms, [identity], [seed prompt]
    assert claude.start_flags("sid-1", identity="you are a sub-card", prompt="do it") == [
        "--session-id", "sid-1",
        "--dangerously-skip-permissions",
        "--append-system-prompt", "you are a sub-card",
        "do it",
    ]


def test_skip_perms_off_omits_the_dangerous_flag(claude):
    assert "--dangerously-skip-permissions" not in claude.start_flags("s", skip_perms=False)
    assert "--dangerously-skip-permissions" not in claude.resume_flags("s", skip_perms=False)


def test_identity_injection_is_a_flag_for_claude(claude):
    assert claude.inject_identity_flags("hi") == ["--append-system-prompt", "hi"]
    assert claude.inject_identity_flags(None) == []


def test_launcher_switches_to_happy(claude):
    assert claude.launcher(happy=False) == "claude"
    assert claude.launcher(happy=True) == "happy"


# --------------------------------------------------------------------------- #
# mint_session_id — the seam that codex will return None from (DD-045 §3)
# --------------------------------------------------------------------------- #

def test_claude_can_pre_mint_a_uuid_session_id(claude):
    sid = claude.mint_session_id()
    assert uuid.UUID(sid).version == 4
    assert sid != claude.mint_session_id()


def test_mint_session_id_may_be_none_in_the_interface():
    """The base contract permits None so codex (no --session-id) fits."""
    class _NoMint(Agent):
        name = cli = "x"
        def mint_session_id(self):
            return None
    assert _NoMint().mint_session_id() is None


# --------------------------------------------------------------------------- #
# ③ headless contract — the self-recursion guard must never be dropped
# --------------------------------------------------------------------------- #

def test_headless_argv_matches_summarize_py(claude):
    assert claude.headless_argv(
        model="claude-haiku-4-5-20251001",
        budget="0.50",
        disallowed_tools="Bash Edit Write Read Glob Grep",
    ) == [
        "--no-session-persistence", "-p",
        "--model", "claude-haiku-4-5-20251001",
        "--output-format", "json",
        "--max-budget-usd", "0.50",
        "--disallowedTools", "Bash Edit Write Read Glob Grep",
    ]


def test_headless_argv_always_carries_no_session_persistence(claude):
    """Dropping this flag is the $51 bug. Guard it even with no budget/tools."""
    assert claude.headless_argv(model="m")[0] == "--no-session-persistence"


def test_headless_argv_omits_optional_parts(claude):
    assert claude.headless_argv(model="m") == [
        "--no-session-persistence", "-p", "--model", "m", "--output-format", "json",
    ]


# --------------------------------------------------------------------------- #
# ④ hook payload contract — mirrors live-state.py status_for()
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("event,expected", [
    ("UserPromptSubmit", "running"),
    ("Stop", "done_unread"),
    ("SessionStart", "idle"),
    ("SessionEnd", "ended"),
])
def test_status_for_core_events(claude, event, expected):
    status, _ = claude.status_for({"hook_event_name": event})
    assert status == expected


def test_status_for_reads_source_when_event_name_absent(claude):
    assert claude.status_for({"source": "SessionStart"})[0] == "idle"


@pytest.mark.parametrize("nt", ["permission_prompt", "elicitation_dialog"])
def test_notification_permission_types_mean_needs_you(claude, nt):
    status, reason = claude.status_for(
        {"hook_event_name": "Notification", "notification_type": nt})
    assert status == "needs_you"
    assert reason


@pytest.mark.parametrize("nt", ["idle_prompt", "auth_success", ""])
def test_other_notifications_never_downgrade(claude, nt):
    """idle_prompt fires after EVERY Stop; mapping it to idle clobbered
    done_unread and made finished cards look idle."""
    assert claude.status_for(
        {"hook_event_name": "Notification", "notification_type": nt}) == (None, None)


def test_unknown_event_leaves_status_untouched(claude):
    assert claude.status_for({"hook_event_name": "PreToolUse"}) == (None, None)
    assert claude.status_for({}) == (None, None)


# --------------------------------------------------------------------------- #
# ② transcript layout
# --------------------------------------------------------------------------- #

def test_find_session_by_sid_across_encoded_cwd_dirs(tmp_path):
    t = Transcript(tmp_path)
    d = tmp_path / "-Users-bby-Code-x"
    d.mkdir()
    (d / "sid-9.jsonl").write_text("{}")
    assert t.find_session("sid-9") == d / "sid-9.jsonl"
    assert t.find_session("nope") is None


def test_iter_sessions_skips_subagent_namespace(tmp_path):
    t = Transcript(tmp_path, skip_namespaces=frozenset({"subagents"}))
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "a.jsonl").write_text("{}")
    (tmp_path / "subagents").mkdir()
    (tmp_path / "subagents" / "b.jsonl").write_text("{}")
    names = [p.name for p in t.iter_sessions()]
    assert names == ["a.jsonl"]


def test_claude_transcript_skips_subagents_by_default(tmp_path):
    assert "subagents" in ClaudeAgent(projects_dir=tmp_path).transcript.skip_namespaces


def test_session_id_is_the_filename_stem(claude):
    assert claude.transcript.session_glob("s1") == "*/s1.jsonl"


# --------------------------------------------------------------------------- #
# ⑤ pane marker + registry
# --------------------------------------------------------------------------- #

def test_busy_pane_marker_is_claude_footer_text(claude):
    assert claude.busy_pane_marker() == "esc to interrupt"


def test_available_self_disables_without_cli(claude):
    assert claude.available(which=lambda _c: "/usr/bin/claude") is True
    assert claude.available(which=lambda _c: None) is False


def test_agent_for_defaults_to_claude():
    assert agent_for(None).name == "claude"
    assert agent_for("nope").name == "claude"
    assert agent_for("claude").name == "claude"


def test_default_agents_is_claude_only_in_phase_0():
    assert [a.name for a in default_agents()] == ["claude"]

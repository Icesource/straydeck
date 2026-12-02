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
    FOREGROUND_IDENTITY_ENV,
    background_worker_env,
    default_worker,
    run_worker,
    Agent,
    ClaudeAgent,
    Transcript,
    agent_for,
    agent_for_identity,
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
    ("SessionStart", "unknown"),
    ("SessionEnd", "unknown"),
])
def test_status_for_core_events(claude, event, expected):
    status, _ = claude.status_for({"hook_event_name": event})
    assert status == expected


def test_status_for_reads_source_when_event_name_absent(claude):
    assert claude.status_for({"source": "SessionStart"})[0] == "unknown"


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


def test_default_agents_is_which_gated():
    # claude is always the baseline; codex appears only when its CLI is present.
    assert [a.name for a in default_agents(which=lambda c: None)] == ["claude"]
    both = default_agents(which=lambda c: "/x/" + c)
    assert [a.name for a in both] == ["claude", "codex"]


# =========================================================================== #
# DD-045 Phase 1 — CodexAgent (source + Spike verified)
# =========================================================================== #

from _agent import CodexAgent, CodexTranscript, default_agent_name  # noqa: E402


@pytest.fixture()
def codex():
    return CodexAgent()


def test_codex_cannot_pre_mint_session_id(codex):
    """No --session-id (openai/codex#13242) → id bound later via hook."""
    assert codex.mint_session_id() is None


def test_codex_launcher_ignores_happy(codex):
    assert codex.launcher(happy=True) == "codex"
    assert codex.launcher(happy=False) == "codex"


def test_codex_start_flags_have_no_session_id(codex):
    flags = codex.start_flags("some-sid", identity="I am a sub-card", prompt="go")
    assert "--session-id" not in flags
    assert "some-sid" not in flags               # sid is intentionally unused
    assert flags == [
        "--dangerously-bypass-approvals-and-sandbox",
        "-c", "check_for_update_on_startup=false",
        "-c", "features.system_proxy_fallback=false",
        "-c", "developer_instructions=I am a sub-card",
        "go",
    ]


def test_codex_skip_perms_flag(codex):
    assert "--dangerously-bypass-approvals-and-sandbox" in codex.start_flags("s")
    assert "--dangerously-bypass-approvals-and-sandbox" not in codex.start_flags("s", skip_perms=False)


def test_codex_resume_uses_subcommand(codex):
    assert codex.resume_flags("SID7") == [
        "--dangerously-bypass-approvals-and-sandbox",
        "-c", "check_for_update_on_startup=false",
        "-c", "features.system_proxy_fallback=false",
        "resume", "SID7",
    ]


def test_codex_managed_tui_keeps_startup_options_across_entry_points(codex):
    expected = ["-c", "check_for_update_on_startup=false",
                "-c", "features.system_proxy_fallback=false"]
    assert codex.start_flags(None, skip_perms=False) == expected
    assert codex.resume_flags("SID7", skip_perms=False) == [
        *expected, "resume", "SID7",
    ]
    assert codex.fork_flags("SID7", cwd="/repo", skip_perms=False) == [
        *expected, "fork", "SID7", "--cd", "/repo",
    ]


def test_codex_identity_is_developer_instructions(codex):
    # Spike-verified: lands as role=developer in the rollout.
    assert codex.inject_identity_flags("hello") == ["-c", "developer_instructions=hello"]
    assert codex.inject_identity_flags(None) == []


def test_codex_headless_is_exec_ephemeral(codex):
    argv = codex.headless_argv(model="gpt-5.3-codex-spark")
    assert argv[:4] == ["exec", "--json", "--ephemeral", "--skip-git-repo-check"]
    assert "-m" in argv and "gpt-5.3-codex-spark" in argv
    assert "-s" in argv and "read-only" in argv
    # no budget flag exists in codex
    assert "--max-budget-usd" not in argv


@pytest.mark.parametrize("event,expected", [
    ("UserPromptSubmit", "running"),
    ("Stop", "done_unread"),
    ("SessionStart", "unknown"),
    ("PermissionRequest", "needs_you"),
    ("SessionEnd", "unknown"),
])
def test_codex_status_for_maps_lifecycle_bands(codex, event, expected):
    assert codex.status_for({"hook_event_name": event})[0] == expected


def test_codex_has_no_notification(codex):
    assert codex.status_for({"hook_event_name": "Notification"}) == (None, None)
    assert codex.status_for({"hook_event_name": "PostToolUse"}) == (None, None)


def test_codex_busy_marker_matches_claude(codex):
    # VERIFIED 2026-07-14 on live codex TUI: footer shows "esc to interrupt"
    # while generating — identical to Claude Code.
    assert codex.busy_pane_marker() == "esc to interrupt"
    assert codex.busy_pane_marker() == ClaudeAgent().busy_pane_marker()


def test_codex_transcript_globs_date_sharded(tmp_path):
    t = CodexTranscript(tmp_path)
    d = tmp_path / "2026" / "07" / "13"
    d.mkdir(parents=True)
    f = d / "rollout-2026-07-13T00-00-00-019f-abc.jsonl"
    f.write_text("{}")
    assert t.find_session("019f-abc") == f
    assert t.iter_sessions() == [f]
    assert t.find_session("nope") is None


# --- registry: which-gated, config default ---

def test_default_agents_gated_on_which():
    names = lambda w: [a.name for a in default_agents(which=w)]
    assert names(lambda c: None) == ["claude"]                       # no codex
    assert names(lambda c: "/x/codex" if c == "codex" else None) == ["claude", "codex"]


def test_agent_for_codex_falls_back_when_cli_absent():
    assert agent_for("codex", which=lambda c: None).name == "claude"
    assert agent_for("codex", which=lambda c: "/x/codex").name == "codex"


def test_agent_for_identity_does_not_depend_on_installed_cli():
    """A persisted Codex sid must never become Claude on a host without Codex."""
    assert agent_for_identity("codex").name == "codex"
    assert agent_for_identity("claude").name == "claude"
    assert agent_for_identity("unknown-legacy-value").name == "claude"


def test_default_agent_name_from_config(tmp_path):
    cfg = tmp_path / "config.json"
    assert default_agent_name(None) == "claude"
    assert default_agent_name(str(cfg)) == "claude"                  # missing file
    cfg.write_text('{"default_agent": "codex"}')
    assert default_agent_name(str(cfg)) == "codex"
    cfg.write_text('{"default_agent": "bogus"}')
    assert default_agent_name(str(cfg)) == "claude"                  # invalid → claude


# =========================================================================== #
# DD-045 Phase 1 S2 — launch_inner (agent-aware launch command builder)
# =========================================================================== #

from _agent import launch_inner  # noqa: E402


def test_launch_inner_claude_is_byte_for_byte_drop_in():
    """Must equal the strings serve.py builds today, so it is a safe drop-in."""
    import shlex
    a = ClaudeAgent()
    cwd, sid = "/Users/bby/x", "abc-uuid-123"
    fresh_serve = ("cd " + shlex.quote(cwd) + " && claude --session-id "
                   + shlex.quote(sid) + " --dangerously-skip-permissions")
    assert launch_inner(a, cwd, sid=sid, launcher="claude") == fresh_serve
    resume_serve = ("cd " + shlex.quote(cwd) + " && claude "
                    "--dangerously-skip-permissions --resume " + shlex.quote(sid))
    assert launch_inner(a, cwd, sid=sid, resume=True, launcher="claude") == resume_serve


def test_launch_inner_codex_has_no_session_id():
    cx = CodexAgent()
    out = launch_inner(cx, "/w", sid=None, identity="I am a sub-card", launcher="codex")
    assert "--session-id" not in out
    assert "cd /w && codex --dangerously-bypass-approvals-and-sandbox" in out
    assert "developer_instructions=I am a sub-card" in out


def test_launch_inner_codex_resume_uses_subcommand():
    cx = CodexAgent()
    out = launch_inner(cx, "/w", sid="019f-xyz", resume=True, launcher="codex")
    assert out.endswith("resume 019f-xyz")


def test_new_card_stores_agent(tmp_path):
    import _cards
    store = str(tmp_path / "c.json")
    c1 = _cards.new_card(store)                       # default
    c2 = _cards.new_card(store, agent="codex")
    d = _cards.all_cards(store)
    assert d[c1]["agent"] == "claude"
    assert d[c2]["agent"] == "codex"


# =========================================================================== #
# DD-045 Phase 1 S3 — codex hook install (append-not-clobber, idempotent)
# =========================================================================== #

from _agent import (  # noqa: E402
    default_worker,
    run_worker,
    codex_hook_install_plan, merge_codex_hooks, CODEX_LIVE_HOOK_EVENTS,
)


def _fixture_codex_hooks():
    return {"hooks": {
        "SessionStart": [
            {"hooks": [{"type": "command", "command": "~/.codex/hooks/audit-session.sh"}]},
            {"hooks": [{"type": "command", "command": "/Users/bby/.superset/hooks/notify.sh"}]},
        ],
        "Stop": [{"hooks": [{"type": "command", "command": "~/.codex/hooks/check-stop.sh"}]}],
        "PreToolUse": [{"hooks": [{"type": "command", "command": "~/.codex/hooks/guard-tool.sh"}]}],
    }}


def _cmds(merged, event):
    return [h["command"] for g in merged["hooks"].get(event, []) for h in g["hooks"]]


def test_hook_plan_covers_lifecycle_bands():
    plan = codex_hook_install_plan("/repo")
    assert set(plan) == set(CODEX_LIVE_HOOK_EVENTS)
    assert all("bin/codex-hook.py" in c for c in plan.values())


def test_merge_appends_without_clobbering_existing_hooks():
    m = merge_codex_hooks(_fixture_codex_hooks(), codex_hook_install_plan("/repo"))
    ss = _cmds(m, "SessionStart")
    assert "~/.codex/hooks/audit-session.sh" in ss           # theirs preserved
    assert "/Users/bby/.superset/hooks/notify.sh" in ss
    assert any("bin/codex-hook.py" in c for c in ss)         # ours appended


def test_merge_leaves_unsubscribed_events_untouched():
    m = merge_codex_hooks(_fixture_codex_hooks(), codex_hook_install_plan("/repo"))
    assert _cmds(m, "PreToolUse") == ["~/.codex/hooks/guard-tool.sh"]


def test_merge_creates_permissionrequest_event():
    m = merge_codex_hooks(_fixture_codex_hooks(), codex_hook_install_plan("/repo"))
    assert any("bin/codex-hook.py" in c for c in _cmds(m, "PermissionRequest"))


def test_merge_is_idempotent():
    plan = codex_hook_install_plan("/repo")
    once = merge_codex_hooks(_fixture_codex_hooks(), plan)
    twice = merge_codex_hooks(once, plan)
    strays = [c for c in _cmds(twice, "SessionStart") if "bin/codex-hook.py" in c]
    assert len(strays) == 1                                   # never duplicated
    assert len(twice["hooks"]["SessionStart"]) == 3          # 2 theirs + 1 ours


def test_merge_from_empty_config():
    m = merge_codex_hooks(None, codex_hook_install_plan("/repo"))
    assert set(m["hooks"]) == set(CODEX_LIVE_HOOK_EVENTS)


def test_merge_replaces_legacy_live_state_hook():
    old = {"hooks": {"Stop": [{"hooks": [{"type": "command",
        "command": 'python3 "/repo/bin/live-state.py" --agent codex'}]}]}}
    m = merge_codex_hooks(old, codex_hook_install_plan("/repo"))
    cmds = _cmds(m, "Stop")
    assert len(cmds) == 1
    assert "bin/codex-hook.py" in cmds[0]


# =========================================================================== #
# DD-045 — AI worker per-agent (each agent's cheap model + result parsing)
# =========================================================================== #

def test_worker_models_are_each_agents_cheap_tier(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEX_WORKTREE_MODEL", raising=False)
    assert ClaudeAgent().worker_model() == "claude-haiku-4-5-20251001"
    assert CodexAgent(config_path=tmp_path / "missing.toml").worker_model() == "gpt-5.6-luna"


def test_worker_model_env_override(monkeypatch):
    monkeypatch.setenv("CODEX_WORKTREE_MODEL", "gpt-5.5")
    monkeypatch.setenv("CLAUDE_WORKTREE_MODEL", "claude-sonnet-5")
    assert CodexAgent().worker_model() == "gpt-5.5"
    assert ClaudeAgent().worker_model() == "claude-sonnet-5"


def test_codex_headless_uses_low_reasoning_not_minimal():
    # minimal 400s with web_search enabled; low is the cheap-but-working tier.
    argv = CodexAgent().headless_argv(model="gpt-5.4-mini")
    assert "model_reasoning_effort=low" in argv
    assert "model_reasoning_effort=minimal" not in argv


def test_claude_parse_result_reads_envelope():
    text, env = ClaudeAgent().parse_result(
        '{"result":"S","total_cost_usd":0.03,"usage":{"input_tokens":100,"output_tokens":20}}')
    assert text == "S"
    assert env["total_cost_usd"] == 0.03


def test_claude_parse_result_bad_json_returns_none():
    assert ClaudeAgent().parse_result("not json") == ("", None)


def test_codex_parse_result_from_event_stream():
    stream = "\n".join([
        '{"type":"thread.started","thread_id":"x"}',
        '{"type":"item.completed","item":{"type":"agent_message","text":"summary body"}}',
        '{"type":"turn.completed","usage":{"input_tokens":1200,"cached_input_tokens":800,'
        '"output_tokens":50,"reasoning_output_tokens":10}}',
    ])
    text, env = CodexAgent().parse_result(stream)
    assert text == "summary body"
    assert env["usage"]["input_tokens"] == 1200
    assert env["usage"]["cache_read_input_tokens"] == 800
    assert env["usage"]["output_tokens"] == 60          # output + reasoning
    assert env["total_cost_usd"] == 0                    # plan quota, not $


def test_codex_parse_result_empty_stdout_returns_none():
    assert CodexAgent().parse_result("") == ("", None)


def test_codex_parse_result_skips_error_lines():
    stream = "\n".join([
        'ERROR codex_rollout: stale path',                    # non-JSON, skipped
        '{"type":"item.completed","item":{"type":"agent_message","text":"ok"}}',
        '{"type":"turn.completed","usage":{}}',
    ])
    text, _ = CodexAgent().parse_result(stream)
    assert text == "ok"


# =========================================================================== #
# DD-045 — global AI (non-card) follows the default agent
# =========================================================================== #

def test_default_worker_follows_config(tmp_path):
    cfg = tmp_path / "config.json"
    assert default_worker(None).name == "claude"                 # no config
    cfg.write_text('{"default_agent":"codex"}')
    assert default_worker(str(cfg), which=lambda c: "/x/" + c).name == "codex"
    # codex configured but CLI absent → fall back to claude (never launch missing)
    assert default_worker(str(cfg), which=lambda c: None).name == "claude"


class _FakeProc:
    def __init__(self, rc, out, err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


class _FakeSP:
    TimeoutExpired = __import__("subprocess").TimeoutExpired
    def __init__(self, proc):
        self._proc = proc
        self.argv = None
        self.kwargs = None
    def run(self, argv, **kw):
        self.argv = argv
        self.kwargs = kw
        return self._proc


def test_run_worker_claude_builds_and_parses():
    sp = _FakeSP(_FakeProc(0, '{"result":"hi","total_cost_usd":0.01,"usage":{}}'))
    env, text, rc, _ = run_worker(ClaudeAgent(), "p", timeout=60, subprocess_mod=sp)
    assert rc == 0 and text == "hi"
    assert "claude" in sp.argv and "--no-session-persistence" in sp.argv
    assert sp.kwargs["start_new_session"] is True


def test_background_worker_cannot_inherit_foreground_card_identity():
    source = {name: "leaked" for name in FOREGROUND_IDENTITY_ENV}
    source.update({"PATH": "/bin", "STRAY_CACHE_DIR": "/tmp/cache"})
    clean = background_worker_env(source)
    assert FOREGROUND_IDENTITY_ENV.isdisjoint(clean)
    assert clean["PATH"] == "/bin"
    assert clean["STRAY_CACHE_DIR"] == "/tmp/cache"
    assert clean["STRAY_BACKGROUND_WORKER"] == "1"


def test_codex_worker_uses_configured_model_for_custom_provider(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEX_WORKTREE_MODEL", raising=False)
    config = tmp_path / "config.toml"
    config.write_text(
        'model = "provider-model-id"\n'
        'model_provider = "tokenswitch"\n'
        '[model_providers.tokenswitch]\n'
        'base_url = "http://127.0.0.1:15722/v1"\n'
    )

    assert CodexAgent(config_path=config).worker_model() == "provider-model-id"


def test_codex_worker_keeps_cheap_model_for_openai_provider(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEX_WORKTREE_MODEL", raising=False)
    config = tmp_path / "config.toml"
    config.write_text('model = "gpt-5.6-astra"\nmodel_provider = "openai"\n')

    assert CodexAgent(config_path=config).worker_model() == "gpt-5.6-luna"


def test_codex_worker_env_override_wins_for_custom_provider(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_WORKTREE_MODEL", "provider-cheap-model")
    config = tmp_path / "config.toml"
    config.write_text('model = "provider-default"\nmodel_provider = "tokenswitch"\n')

    assert CodexAgent(config_path=config).worker_model() == "provider-cheap-model"


def test_run_worker_codex_uses_codex_luna(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEX_WORKTREE_MODEL", raising=False)
    stream = '{"type":"item.completed","item":{"type":"agent_message","text":"ok"}}\n' \
             '{"type":"turn.completed","usage":{}}'
    sp = _FakeSP(_FakeProc(0, stream))
    env, text, rc, _ = run_worker(
        CodexAgent(config_path=tmp_path / "missing.toml"), "p", timeout=60,
        subprocess_mod=sp,
    )
    assert rc == 0 and text == "ok"
    assert "codex" in sp.argv and "gpt-5.6-luna" in sp.argv
    assert "--ephemeral" in sp.argv


def test_run_worker_can_override_only_one_call_model():
    stream = '{"type":"item.completed","item":{"type":"agent_message","text":"ok"}}\n' \
             '{"type":"turn.completed","usage":{}}'
    sp = _FakeSP(_FakeProc(0, stream))

    env, text, rc, _ = run_worker(
        CodexAgent(), "p", timeout=60, model="gpt-5.4", subprocess_mod=sp)

    assert rc == 0 and text == "ok"
    assert "gpt-5.4" in sp.argv
    assert "gpt-5.6-luna" not in sp.argv


def test_run_worker_nonzero_returns_error():
    sp = _FakeSP(_FakeProc(1, "", "boom"))
    env, text, rc, _ = run_worker(ClaudeAgent(), "p", timeout=60, subprocess_mod=sp)
    assert env is None and rc == 1

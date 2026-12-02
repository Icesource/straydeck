"""DD-045 Phase 0 — the Agent seam.

stray is not coupled to the *name* `claude`; it is coupled to five Claude Code
artifacts, each of which lives in a different file today:

  ① the CLI flag surface        (serve.py, _subcard_api.py)
  ② the transcript jsonl layout (extract.py, serve.py)
  ③ the headless `-p` contract  (summarize.py, retranslate.py, serve.py)
  ④ the hook payload contract   (live-state.py)
  ⑤ the TUI footer text         (serve.py `_holder_generating`)

Swapping in a second agent (codex — DD-045 Phase 1) is therefore NOT a
grep-and-replace of one string. This module is the single seam where those five
things live, so a new agent is a new class.

Modeled on `_status_refresh.py`'s provider adapters: the engine stays
agent-agnostic, each Agent declares what it knows, and an agent whose CLI is
absent self-disables via `which`. Pure + injectable — this module imports only
stdlib and never imports serve.py, so the hook scripts (live-state.py) and the
pipeline (extract.py) can share it without dragging the server in.

Phase 0 is a pure REFACTOR: `ClaudeAgent` must reproduce today's behavior
exactly. tests/test_agent.py locks the flag strings, the status mapping and the
transcript layout so a later agent cannot silently change Claude's behavior.

Two shapes here are deliberate, and a future CodexAgent depends on both:

  * `mint_session_id() -> str | None` — Claude can pre-mint an id and hand it to
    the CLI via `--session-id`. codex has no such flag (openai/codex#13242), so
    it returns None and the id is bound later, from the SessionStart hook.
    Callers MUST handle None rather than assume a pre-minted id (see DD-046).

  * `inject_identity_flags()` — Claude appends a system prompt via a flag;
    codex has no flag but does have `-c developer_instructions=…`. Never assume
    "there is a flag for it".
"""
from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from pathlib import Path


# Background AI must never look like the interactive Driver of the Card which
# happened to enqueue it.  Claude/Codex hooks are global, so an ephemeral
# worker may still emit them; stripping the complete foreground identity is the
# first safety boundary.  The serve-owned RuntimeIdentityGuard remains the
# authoritative boundary if a future launch path forgets to sanitize.
FOREGROUND_IDENTITY_ENV = frozenset({
    "STRAY_FORK_ID", "STRAY_CARD_ID", "STRAY_ATTEMPT_ID", "STRAY_LAUNCH_TOKEN",
    "STRAY_GENERATION", "STRAY_CREATED_TOKEN", "STRAY_CHAT_TOKEN",
    "STRAY_RUNTIME_ID", "STRAY_RUNTIME_NONCE", "STRAY_HOLDER_ID",
    "STRAY_HOOK_DRIVER_PID", "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID",
    "TMUX", "TMUX_PANE",
})


def background_worker_env(source=None) -> dict[str, str]:
    """Return an environment which cannot authenticate as a foreground Card.

    Keep cache/repository/model configuration, but remove every Card, Runtime,
    holder and upstream-session identity.  This helper is deliberately public
    so the few legacy worker launchers can converge on the same contract.
    """
    env = dict(os.environ if source is None else source)
    for name in FOREGROUND_IDENTITY_ENV:
        env.pop(name, None)
    env["STRAY_BACKGROUND_WORKER"] = "1"
    return env

HOME = Path.home()

# The seam's own view of where transcripts live. STRAY_PROJECTS_DIR override is
# what the tests use to point at a temp dir (mirrors extract.py / serve.py).
_CLAUDE_PROJECTS_DIR = Path(
    os.environ.get("STRAY_PROJECTS_DIR") or (HOME / ".claude" / "projects")
)

# codex stores rollouts under $CODEX_HOME/sessions/YYYY/MM/DD (date-sharded,
# NOT cwd-sharded like claude), sid embedded in the filename.
_CODEX_HOME = Path(os.environ.get("CODEX_HOME") or (HOME / ".codex"))

# Claude Code hook `Notification.notification_type` values that mean "the AI has
# stopped and is blocked on the human". Anything else (idle_prompt, auth_success)
# must NOT downgrade an existing status. See live-state.py.
CLAUDE_NEEDS_YOU_NOTIFICATIONS = frozenset({"permission_prompt", "elicitation_dialog"})

# The stray live bands. Both agents map their hook events onto these.
#   running / done_unread / idle / needs_you / ended
# A status of None from status_for() means "leave the current status untouched".


class Transcript:
    """Where an agent persists sessions, and how to address one by id.

    Claude: `<projects>/<encoded-cwd>/<sid>.jsonl` — the sid IS the filename
    stem, so a session is addressable by glob without parsing the encoded cwd.
    (codex differs: date-sharded dirs, sid embedded in the name, and the hook
    hands you `transcript_path` outright — hence this indirection.)
    """

    def __init__(self, root: Path, skip_namespaces: frozenset[str] = frozenset()):
        self.root = root
        # Sub-agent / teammate transcripts are not human-drivable sessions and
        # must never become cards (extract.py `_SKIP_NS`).
        self.skip_namespaces = skip_namespaces

    def session_glob(self, sid: str) -> str:
        return f"*/{sid}.jsonl"

    def find_session(self, sid: str) -> Path | None:
        hits = sorted(self.root.glob(self.session_glob(sid)))
        return hits[0] if hits else None

    def iter_sessions(self) -> list[Path]:
        return sorted(
            f for f in self.root.glob("*/*.jsonl")
            if f.parent.name not in self.skip_namespaces
        )


class Agent:
    """One coding-agent CLI. Subclasses own every agent-specific string."""

    name: str = ""
    cli: str = ""
    transcript: Transcript

    def available(self, which=shutil.which) -> bool:
        """Absent CLI → agent self-disables, exactly like a status Provider."""
        return bool(which(self.cli))

    def mint_session_id(self) -> str | None:
        """Pre-mint a session id, or None if this CLI won't accept one.

        None is not an error — it means the id can only be learned after the
        process starts (from the SessionStart hook). Callers must cope.
        """
        raise NotImplementedError

    def launcher(self, happy: bool = False) -> str:
        raise NotImplementedError

    def start_flags(self, sid, *, skip_perms=True, identity=None, prompt=None) -> list[str]:
        raise NotImplementedError

    def resume_flags(self, sid, *, skip_perms=True) -> list[str]:
        raise NotImplementedError

    def headless_argv(self, *, model, budget=None, disallowed_tools=None) -> list[str]:
        raise NotImplementedError

    def worker_model(self) -> str:
        """The cheap model for background AI work (summarize / translate). Each
        agent has its own 'haiku' — a fast, cheap tier that keeps the primary
        model's budget/quota for real coding. Custom Codex providers instead use
        their configured model unless CODEX_WORKTREE_MODEL names a compatible
        worker tier. This is what makes stray's AI worker layer decoupled: a
        codex-only user summarizes with codex, not claude (DD-045)."""
        raise NotImplementedError

    def parse_result(self, stdout: str) -> tuple[str, dict | None]:
        """Extract (result_text, cost_envelope) from a headless run's stdout.
        The envelope feeds _cost_log (usage tokens + total_cost_usd); None means
        the output was unparseable. Per-agent because the output formats differ
        (claude --output-format json vs codex --json event stream)."""
        raise NotImplementedError

    def busy_pane_marker(self) -> str:
        """Substring present in the TUI footer IFF a turn is actively producing
        output. Its ABSENCE (once stable) means the agent is waiting on you."""
        raise NotImplementedError

    def status_for(self, payload: dict) -> tuple[str | None, str | None]:
        """Map one hook payload to (status, reason). None status = leave as-is."""
        raise NotImplementedError


class ClaudeAgent(Agent):
    name = "claude"
    cli = "claude"

    def __init__(self, projects_dir: Path | None = None):
        self.transcript = Transcript(
            projects_dir or _CLAUDE_PROJECTS_DIR,
            skip_namespaces=frozenset({"subagents"}),
        )

    def mint_session_id(self) -> str | None:
        return str(uuid.uuid4())

    def launcher(self, happy: bool = False) -> str:
        """With the Happy bridge ON it's `happy`, which IS Claude under Happy —
        all claude flags pass straight through. NOTE `happy <claude flags>`,
        NOT `happy claude <flags>` — `claude` is not a happy subcommand."""
        return "happy" if happy else "claude"

    # -- ① CLI flag surface. Order is load-bearing only in that tests lock it;
    #    it reproduces the strings serve.py / _subcard_api.py build today.
    def start_flags(self, sid, *, skip_perms=True, identity=None, prompt=None) -> list[str]:
        argv: list[str] = ["--session-id", str(sid)]
        if skip_perms:
            argv.append("--dangerously-skip-permissions")
        argv += self.inject_identity_flags(identity)
        if prompt:
            argv.append(str(prompt))
        return argv

    def resume_flags(self, sid, *, skip_perms=True) -> list[str]:
        argv: list[str] = []
        if skip_perms:
            argv.append("--dangerously-skip-permissions")
        return argv + ["--resume", str(sid)]

    def inject_identity_flags(self, identity: str | None) -> list[str]:
        """Claude has a flag for this. codex does not (openai/codex#11117) — it
        uses `-c developer_instructions=…`. Hence a method, not a constant."""
        return ["--append-system-prompt", identity] if identity else []

    # -- ③ headless contract. `--no-session-persistence` is the self-recursion
    #    guard: without it a nested call is recorded as a fresh session, gets
    #    re-summarized, and loops (2026-05-14: 1642 runs, ~$51). Never drop it.
    def headless_argv(self, *, model, budget=None, disallowed_tools=None) -> list[str]:
        argv = ["--no-session-persistence", "-p", "--model", str(model),
                "--output-format", "json"]
        if budget is not None:
            argv += ["--max-budget-usd", str(budget)]
        if disallowed_tools:
            argv += ["--disallowedTools", disallowed_tools]
        return argv

    def worker_model(self) -> str:
        return os.environ.get("CLAUDE_WORKTREE_MODEL", "claude-haiku-4-5-20251001")

    def parse_result(self, stdout: str) -> tuple[str, dict | None]:
        try:
            env = json.loads(stdout)
        except json.JSONDecodeError:
            return "", None
        return (env.get("result", "") or ""), env

    # -- ⑤ TUI footer
    def busy_pane_marker(self) -> str:
        return "esc to interrupt"

    # -- ④ hook contract
    def status_for(self, payload: dict) -> tuple[str | None, str | None]:
        event = payload.get("hook_event_name") or payload.get("source") or ""
        if event == "UserPromptSubmit":
            return "running", None
        if event == "Stop":
            # Finished a turn, but the human hasn't necessarily come back to it.
            return "done_unread", None
        if event == "SessionStart":
            return "unknown", None
        if event == "SessionEnd":
            return "unknown", None
        if event == "Notification":
            nt = payload.get("notification_type") or ""
            if nt in CLAUDE_NEEDS_YOU_NOTIFICATIONS:
                return "needs_you", "等待你授权 / 输入"
            # idle_prompt fires right after EVERY Stop. Mapping it to idle used
            # to clobber the done_unread Stop had just set. Leave status alone.
            return None, None
        return None, None


def launch_inner(agent: Agent, cwd: str, *, sid=None, resume: bool = False,
                 identity: str | None = None, skip_perms: bool = True,
                 launcher: str | None = None) -> str:
    """Compose the `cd <cwd> && <launcher> <flags…>` shell string that runs
    inside the tmux holder. Agent-specific flags come from start/resume_flags;
    the shell shape is shared. For claude with no identity/prompt this is
    byte-for-byte the string serve.py builds today (test-locked), so it is a
    drop-in. NOTE: not yet wired into serve's sid-keyed terminal handlers —
    codex's no-pre-mint sid needs those re-keyed by card id first (deferred)."""
    import shlex
    launcher = launcher or agent.launcher()
    flags = (agent.resume_flags(sid, skip_perms=skip_perms) if resume
             else agent.start_flags(sid, skip_perms=skip_perms, identity=identity))
    cmd = " ".join(shlex.quote(p) for p in ([launcher] + flags))
    return "cd " + shlex.quote(cwd) + " && " + cmd


class CodexTranscript(Transcript):
    """codex's date-sharded rollout layout:
        $CODEX_HOME/sessions/YYYY/MM/DD/rollout-<ISO>-<uuidv7>.jsonl
    The sid (uuidv7) is embedded at the END of the filename, not the whole stem,
    and dirs are by date not by cwd — so both globs differ from claude's. In
    practice the SessionStart hook hands stray `transcript_path` directly, so
    find_session is only a fallback for sessions discovered off-hook."""

    def session_glob(self, sid: str) -> str:
        return f"**/rollout-*-{sid}.jsonl"

    def iter_sessions(self) -> list[Path]:
        return sorted(self.root.glob("**/rollout-*.jsonl"))


class CodexAgent(Agent):
    name = "codex"
    cli = "codex"

    # A Codex release notification is an interactive menu shown before
    # SessionStart and before the ordinary prompt surface.  In a Stray-owned
    # terminal that leaves a blank Card permanently waiting for a Conversation
    # and can consume the user's first input as a menu choice.  Testbox used to
    # hide this production boundary through its global config; make every
    # managed interactive launch deterministic without editing the user's
    # ~/.codex/config.toml.
    # Keep managed startup on the configured network route. Codex's automatic
    # system-proxy fallback can switch a fresh account/routing lookup onto a
    # stale OS proxy and exit before SessionStart, even when a bare CLI still
    # opens successfully. Explicit proxy settings remain in effect.
    _MANAGED_TUI_FLAGS = [
        "-c", "check_for_update_on_startup=false",
        "-c", "features.system_proxy_fallback=false",
    ]

    def __init__(self, sessions_dir: Path | None = None,
                 config_path: Path | None = None):
        self.transcript = CodexTranscript(sessions_dir or (_CODEX_HOME / "sessions"))
        self.config_path = config_path or (_CODEX_HOME / "config.toml")

    def mint_session_id(self) -> str | None:
        # codex has no --session-id (openai/codex#13242). The id is learned
        # AFTER launch, from the SessionStart hook. DD-046 binds it then.
        return None

    def launcher(self, happy: bool = False) -> str:
        # The Happy bridge wraps claude only; codex ignores it.
        return "codex"

    def start_flags(self, sid, *, skip_perms=True, identity=None, prompt=None) -> list[str]:
        # No --session-id: sid cannot be pre-set, so it is intentionally unused
        # here (bound later via hook). See mint_session_id / DD-046.
        argv: list[str] = []
        if skip_perms:
            argv.append("--dangerously-bypass-approvals-and-sandbox")
        if os.environ.get("STRAY_CODEX_BYPASS_HOOK_TRUST") == "1":
            argv.append("--dangerously-bypass-hook-trust")
        argv += self._MANAGED_TUI_FLAGS
        argv += self.inject_identity_flags(identity)
        if prompt:
            argv.append(str(prompt))
        return argv

    def resume_flags(self, sid, *, skip_perms=True) -> list[str]:
        argv: list[str] = []
        if skip_perms:
            argv.append("--dangerously-bypass-approvals-and-sandbox")
        if os.environ.get("STRAY_CODEX_BYPASS_HOOK_TRUST") == "1":
            argv.append("--dangerously-bypass-hook-trust")
        return argv + self._MANAGED_TUI_FLAGS + ["resume", str(sid)]

    def fork_flags(self, sid, *, cwd, identity=None, skip_perms=True):
        """Fork exact history into a new thread in the caller's chosen worktree."""
        return self.start_flags(None, skip_perms=skip_perms, identity=identity) + [
            "fork", str(sid), "--cd", str(cwd)]

    def inject_identity_flags(self, identity: str | None) -> list[str]:
        """Verified on 0.143.0: `-c developer_instructions=<text>` injects the
        text as a `developer` role message (source: config_toml.rs:223 →
        session/mod.rs:3264; Spike marker landed in role=developer). No CLI flag
        equivalent to --append-system-prompt exists (openai/codex#11117)."""
        if not identity:
            return []
        return ["-c", f"developer_instructions={identity}"]

    def headless_argv(self, *, model, budget=None, disallowed_tools=None) -> list[str]:
        """`codex exec` non-interactive, for background AI work. `--ephemeral` =
        claude's --no-session-persistence (no rollout, no re-ingestion). No
        budget flag (codex has none). Tools constrained via `-s read-only`
        (≈ disallowedTools). `model_reasoning_effort=low` keeps a summarize cheap
        (NOT `minimal` — codex 400s that when the web_search tool is enabled;
        `low` is still cheap and works). Prompt read from stdin (no prompt arg)."""
        argv = ["exec", "--json", "--ephemeral", "--skip-git-repo-check"]
        if model:
            argv += ["-m", str(model)]
        argv += ["-c", "model_reasoning_effort=low", "-s", "read-only"]
        return argv

    def worker_model(self) -> str:
        override = os.environ.get("CODEX_WORKTREE_MODEL")
        if override:
            return override

        # The built-in OpenAI provider accepts the cheap background model below,
        # but a custom provider can expose an entirely different model namespace.
        # Passing ``-m gpt-5.6-luna`` in that case overrides the user's working
        # config and makes every summary/derived worker fail even though the
        # interactive Codex session is healthy. Follow the configured model for
        # non-OpenAI providers; CODEX_WORKTREE_MODEL remains the explicit way to
        # select a separate worker model when that provider offers one.
        try:
            config = self.config_path.read_text()
        except OSError:
            config = ""
        provider_match = re.search(
            r'^\s*model_provider\s*=\s*["\']([^"\']+)["\']',
            config, re.MULTILINE,
        )
        model_match = re.search(
            r'^\s*model\s*=\s*["\']([^"\']+)["\']',
            config, re.MULTILINE,
        )
        provider = provider_match.group(1).strip() if provider_match else "openai"
        configured_model = model_match.group(1).strip() if model_match else ""
        if provider != "openai" and configured_model:
            return configured_model
        return "gpt-5.6-luna"

    def parse_result(self, stdout: str) -> tuple[str, dict | None]:
        """codex `--json` is a JSONL event stream: the answer is in
        `item.completed` events of type `agent_message`; token usage is in
        `turn.completed`. Synthesize a claude-shaped cost envelope (tokens; $0 —
        codex is plan-quota, not per-token-billed) so _cost_log works unchanged."""
        parts: list[str] = []
        usage: dict = {}
        saw = False
        for line in stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            saw = True
            t = o.get("type")
            if t == "item.completed":
                it = o.get("item") or {}
                if it.get("type") == "agent_message" and it.get("text"):
                    parts.append(it["text"])
            elif t == "turn.completed":
                usage = o.get("usage") or {}
        if not saw:
            return "", None
        text = "\n".join(parts).strip()
        env = {
            "result": text,
            "usage": {
                "input_tokens": int(usage.get("input_tokens", 0) or 0),
                "cache_read_input_tokens": int(usage.get("cached_input_tokens", 0) or 0),
                "output_tokens": (int(usage.get("output_tokens", 0) or 0)
                                  + int(usage.get("reasoning_output_tokens", 0) or 0)),
            },
            "total_cost_usd": 0,           # ChatGPT-plan quota, not $ per token
            "modelUsage": {self.worker_model(): {}},
        }
        return text, env

    def busy_pane_marker(self) -> str:
        # VERIFIED 2026-07-14 against a live codex 0.144.3 TUI: while generating
        # the footer shows `◦ Working (5s • esc to interrupt)`; idle shows no
        # such text. Identical marker to Claude Code — codex modeled its TUI on
        # it. So the same pane-truth probe (serve._holder_generating) works for
        # both agents unchanged.
        return "esc to interrupt"

    def status_for(self, payload: dict) -> tuple[str | None, str | None]:
        """Codex hook events → Stray bands.

        Current Codex documents SessionEnd, but it is a session/client lifecycle
        event (including a delayed no-client boundary), not proof that an
        individual turn finished. Holder death remains the immediate fallback.
        Codex still has no Claude-style Notification event.
        """
        event = payload.get("hook_event_name") or ""
        if event == "UserPromptSubmit":
            return "running", None
        if event == "Stop":
            return "done_unread", None
        if event == "SessionStart":
            return "unknown", None
        if event == "SessionEnd":
            return "unknown", None
        if event == "PermissionRequest":
            return "needs_you", "等待你授权 / 输入"
        return None, None


# --------------------------------------------------------------------------- #
# codex hook install (append-not-clobber into ~/.codex/hooks.json)
# --------------------------------------------------------------------------- #

# The events stray's codex live hook subscribes to. Same four bands as claude,
# with PermissionRequest standing in for claude's Notification(permission_prompt).
CODEX_LIVE_HOOK_EVENTS = (
    "SessionStart", "UserPromptSubmit", "Stop", "PermissionRequest", "SessionEnd",
)

# Substring that identifies stray's OWN hook command, for idempotent re-install
# (remove any prior stray group before appending the fresh one). Kept stable.
STRAY_CODEX_HOOK_MARKERS = ("bin/codex-hook.py", "bin/live-state.py")


def codex_live_hook_command(repo_root, python_exe="python3") -> str:
    """One wrapper owns stdin and routes live + refresh work by event."""
    return f'{python_exe} "{repo_root}/bin/codex-hook.py"'


def codex_hook_install_plan(repo_root, python_exe="python3") -> dict:
    """{event: command} stray wants registered for live state and extraction."""
    cmd = codex_live_hook_command(repo_root, python_exe)
    return {ev: cmd for ev in CODEX_LIVE_HOOK_EVENTS}


def _group_is_strays(group: dict) -> bool:
    return any(any(marker in (h.get("command") or "")
                   for marker in STRAY_CODEX_HOOK_MARKERS)
               for h in (group.get("hooks") or []))


def merge_codex_hooks(existing: dict | None, plan: dict) -> dict:
    """Append stray's hook groups into an existing codex hooks.json WITHOUT
    clobbering any other group (superset / r2c / audit). Idempotent: a prior
    stray group (identified by either current or legacy marker) is removed before the
    fresh one is appended, so re-install never duplicates. Returns a NEW dict."""
    out = json.loads(json.dumps(existing or {}))          # deep copy
    hooks = out.setdefault("hooks", {})
    for event, command in plan.items():
        groups = hooks.setdefault(event, [])
        # drop any previous stray group for this event (idempotency)
        groups[:] = [g for g in groups if not _group_is_strays(g)]
        groups.append({"hooks": [{"type": "command", "command": command,
                                  "timeout_ms": 5000}]})
    return out


# --------------------------------------------------------------------------- #
# registry
# --------------------------------------------------------------------------- #

_DEFAULT_AGENT_KEY = "default_agent"


def default_agents(which=shutil.which) -> list[Agent]:
    """claude is always present (stray's baseline); codex only if its CLI is on
    PATH — an absent agent self-disables, exactly like a status Provider."""
    agents: list[Agent] = [ClaudeAgent()]
    if which("codex"):
        agents.append(CodexAgent())
    return agents


def default_agent_name(config_path=None) -> str:
    """The globally-configured default agent (chosen at install, changeable in
    settings). Falls back to claude — every existing card is claude, and claude
    is the safe baseline when the config is absent/unreadable."""
    if not config_path:
        return "claude"
    try:
        name = json.loads(Path(config_path).read_text()).get(_DEFAULT_AGENT_KEY)
    except Exception:
        name = None
    return name if name in ("claude", "codex") else "claude"


def default_worker(config_path=None, which=shutil.which) -> Agent:
    """The agent that global (non-card) AI work follows — translation, tips,
    next-steps, weekly report, wellness. These aren't a card's work, so they go
    to the configured default agent (not per-card). Falls back to claude."""
    return agent_for(default_agent_name(config_path), which=which)


def run_worker(agent: Agent, prompt: str, *, timeout: int, budget: str = "0.50",
               model: str | None = None,
               subprocess_mod=None) -> tuple[dict | None, str, int, float]:
    """Run `agent`'s cheap headless worker on `prompt`; return (envelope, text,
    rc, duration_s). Shared by every background-AI caller (summarize / retranslate
    / derived) so the per-agent launch + parse lives in ONE place. macOS lacks
    timeout(1); the perl alarm is the portable trick. Self-recursion guard is
    per-agent (claude --no-session-persistence / codex --ephemeral)."""
    import subprocess as _sp
    import time as _t
    sp = subprocess_mod or _sp
    t0 = _t.time()
    try:
        argv = ["perl", "-e", "alarm shift @ARGV; exec @ARGV", str(timeout),
                agent.launcher()] + agent.headless_argv(
            model=model or agent.worker_model(), budget=budget,
            disallowed_tools="Bash Edit Write Read Glob Grep")
        r = sp.run(
            argv, input=prompt, capture_output=True, text=True,
            timeout=timeout + 10, env=background_worker_env(),
            start_new_session=True,
        )
        dur = _t.time() - t0
        if r.returncode != 0:
            return None, r.stderr or "", r.returncode, dur
        text, env = agent.parse_result(r.stdout)
        if env is None:
            return None, r.stdout, 1, dur
        return env, text, 0, dur
    except sp.TimeoutExpired:
        return None, "timeout", 124, _t.time() - t0
    except Exception as e:
        return None, str(e), 1, _t.time() - t0


def agent_for(name: str | None, which=shutil.which) -> Agent:
    """Resolve an agent by name. Unknown/empty → claude. If codex is requested
    but its CLI is gone, fall back to claude rather than launch a missing binary."""
    for a in default_agents(which=which):
        if a.name == name:
            return a
    return ClaudeAgent()


def agent_for_identity(name: str | None) -> Agent:
    """Resolve persisted ownership without probing executables on this host.

    Availability is a launch-time concern. Once durable state says a session
    belongs to Codex, silently returning Claude because `codex` is absent would
    build the wrong resume command and inspect the wrong transcript namespace.
    Unknown legacy identities retain the Claude default.
    """
    if name == "codex":
        return CodexAgent()
    return ClaudeAgent()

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

import os
import shutil
import uuid
from pathlib import Path

HOME = Path.home()

# The seam's own view of where transcripts live. STRAY_PROJECTS_DIR override is
# what the tests use to point at a temp dir (mirrors extract.py / serve.py).
_CLAUDE_PROJECTS_DIR = Path(
    os.environ.get("STRAY_PROJECTS_DIR") or (HOME / ".claude" / "projects")
)

# Claude Code hook `Notification.notification_type` values that mean "the AI has
# stopped and is blocked on the human". Anything else (idle_prompt, auth_success)
# must NOT downgrade an existing status. See live-state.py.
CLAUDE_NEEDS_YOU_NOTIFICATIONS = frozenset({"permission_prompt", "elicitation_dialog"})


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
            return "idle", None
        if event == "SessionEnd":
            return "ended", None
        if event == "Notification":
            nt = payload.get("notification_type") or ""
            if nt in CLAUDE_NEEDS_YOU_NOTIFICATIONS:
                return "needs_you", "等待你授权 / 输入"
            # idle_prompt fires right after EVERY Stop. Mapping it to idle used
            # to clobber the done_unread Stop had just set. Leave status alone.
            return None, None
        return None, None


def default_agents() -> list[Agent]:
    return [ClaudeAgent()]


def agent_for(name: str | None) -> Agent:
    """Resolve by name; unknown/empty → claude (every existing card is claude,
    and a card carries no agent field until DD-046)."""
    for a in default_agents():
        if a.name == name:
            return a
    return default_agents()[0]

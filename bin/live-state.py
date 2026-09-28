#!/usr/bin/env python3
"""Agent hook → DD-059 version-neutral lifecycle inbox.

Maps one Claude/Codex hook event to a normalized Attention phase and appends a
small atomic envelope under ``cache/hook-inbox``.  The long-running serve
process consumes it with its own loaded schema and is the only SQLite writer.
Hooks never open or migrate the control-plane database and no longer maintain
the competing ``cache/live/<sid>.json`` projection.

Adapter mapping (verified against the hooks docs, 2026-08-11):
  UserPromptSubmit                       -> running   (you sent a prompt, AI working)
  Stop (Claude)                          -> done_unread (turn ended)
  Stop (Codex)                           -> candidate done_unread; the serve
                                            owner waits for matching durable
                                            task_complete before committing it
  Notification permission_prompt/elicit  -> needs_you (AI blocked on your approval/input)
  Notification idle_prompt               -> (no change; never downgrades done_unread)
  SessionStart                           -> identity evidence only
  SessionStart (clear)                   -> new persistent Conversation; the
                                            reducer selects first_prompt
  SessionEnd                             -> audit only
  (other notifications)                  -> ignored   (don't clobber current status)

There is no "thinking" hook, so `running` persists from UserPromptSubmit until
the matching Turn boundary.  No Hook or timeout is allowed to create `idle`;
that state is a user command.

Non-fatal by design: any error is swallowed so it never blocks the hook chain.
The critical path is one normalized event and one atomic local file write—no
network, Agent call, transcript read or repository scan.
"""

from __future__ import annotations

import json
import os
import select
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from _repo_root import repo_root
    REPO_ROOT = repo_root()
except Exception:
    # Hooks must never fail; fall back to the naive (pre-fix) derivation.
    REPO_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = Path(os.environ.get("STRAY_CACHE_DIR") or (REPO_ROOT / "cache"))

# DD-045: the hook-event → status mapping is owned by the Agent seam so each
# agent (claude / codex) owns its own mapping. Hard dependency — _agent is a
# sibling module in bin/, so if this import fails the deploy is broken and it
# SHOULD surface. The hook chain stays safe regardless: live-hook.sh runs this
# with `2>/dev/null || true`, so a bad load skips one live update, it never
# breaks the host. (No silent fallback to a copied status_for — one truth.)
from _agent import ClaudeAgent, CodexAgent
import _attention

_AGENT = ClaudeAgent()


def _bind_codex_sid(sid: str, cwd: str) -> None:
    """Bind a codex session id to its pending '新建卡' placeholder (matched by
    same-agent + cwd). codex can't pre-mint a sid, so the placeholder registered
    with sid=None; the first hook carrying the real sid captures it. Idempotent
    (a bound placeholder is skipped). This uses the SAME _created placeholder
    path as claude — once captured the card is card::<sid>, consistent with the
    _created placeholder id and _assemble's fallback (no separate _cards entry,
    which would mint a conflicting card::<uuid4>). Best-effort; caller swallows."""
    if os.environ.get("STRAY_FORK_ID"):
        return
    import _created
    import _chat
    cache = Path(os.environ.get("STRAY_CACHE_DIR") or (REPO_ROOT / "cache"))
    created = cache / "created-cards.json"
    created_token = os.environ.get("STRAY_CREATED_TOKEN") or ""
    chat_token = os.environ.get("STRAY_CHAT_TOKEN") or ""
    if created_token:
        _created.capture_sid(str(created), created_token, sid)
    else:
        _created.bind_pending_by_cwd(str(created), "codex", sid, cwd)
    if chat_token:
        _chat.bind_pending_token(cache, "codex", chat_token, sid)
    else:
        _chat.bind_pending(cache, "codex", sid, cwd)


def _hook_event_id(payload: dict, sid: str, agent_name: str, event: str) -> str | None:
    """Return an idempotency key for one causal hook occurrence.

    A session contains many turns, so ``event + sid`` is not unique: using it
    caused every UserPromptSubmit/Stop after the first turn to be discarded by
    the control plane. Codex supplies a stable ``turn_id``. Claude currently
    does not, so use the transcript's cheap file identity (metadata only, never
    read the JSONL) as the best stable per-turn fingerprint. If neither signal
    exists, prefer an un-keyed event over silently losing all later turns.
    """
    prefix = "hook::" + event + "::" + agent_name + "::" + sid
    if event == "SessionStart":
        return prefix
    turn_id = str(payload.get("turn_id") or "").strip()
    if turn_id:
        return prefix + "::turn::" + turn_id
    transcript = str(payload.get("transcript_path") or "").strip()
    if transcript:
        try:
            stat = os.stat(transcript)
            return prefix + f"::transcript::{stat.st_size}:{stat.st_mtime_ns}"
        except OSError:
            pass
    return None


def _agent_by_name(name: str):
    """Pick the mapping agent by name (no which-gating — this is a pure event
    map, the CLI need not be resolvable). codex hooks pass `--agent codex`;
    claude hooks pass nothing and default to claude. codex/claude events don't
    collide, so even a misrouted event maps sanely."""
    return CodexAgent() if name == "codex" else ClaudeAgent()


def _env_int(name: str) -> int | None:
    try:
        value = str(os.environ.get(name) or "").strip()
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


def _driver_identity() -> tuple[int | None, int | None]:
    """Cheap exact Agent PID candidate carried to the serve-owned drain.

    Hooks must not query tmux or SQLite on the synchronous prompt path. The
    shell wrappers preserve their Agent caller PID before starting Python;
    direct Codex hooks use Python's parent.  The serve owner later verifies the
    PID's live ancestry and start identity against the exact holder ledger.
    """
    try:
        declared = str(os.environ.get("STRAY_HOOK_DRIVER_PID") or "").strip()
        pid = int(declared) if declared else os.getppid()
        return pid, os.getpgid(pid)
    except (AttributeError, OSError, TypeError, ValueError):
        return None, None


def read_stdin_with_timeout(timeout_sec: float = 0.5) -> str:
    if sys.stdin.isatty():
        return ""
    try:
        ready, _, _ = select.select([sys.stdin], [], [], timeout_sec)
        if not ready:
            return ""
        return sys.stdin.read()
    except Exception:
        return ""


def status_for(payload: dict, agent=None) -> tuple[str | None, str | None]:
    """Return (status, reason). status None => leave current state untouched.
    The mapping itself lives in the Agent seam (ClaudeAgent/CodexAgent)."""
    return (agent or _AGENT).status_for(payload)


def record_payload(payload: dict, agent_name: str = "claude") -> None:
    """Apply one already-decoded hook payload.

    The callable form lets ``_hook_runtime`` own stdin and invoke live state,
    sub-card context and resource context in one Python process.  Keep this
    function free of stdout so Claude/Codex hook response formatting remains
    owned by that dispatcher.
    """
    agent = _agent_by_name(agent_name)
    session_id = (payload.get("session_id")
                  or os.environ.get("CLAUDE_CODE_SESSION_ID")
                  or os.environ.get("CLAUDE_SESSION_ID") or "")
    if not session_id:
        return

    event = payload.get("hook_event_name") or payload.get("source") or ""

    # DD-045/046: a '新建 codex 卡' is a placeholder with no sid (codex can't
    # pre-mint one). Only the interactive rollout's SessionStart is allowed to
    # establish identity. STRAY_CREATED_TOKEN is inherited by Codex children;
    # binding on UserPromptSubmit/Stop let a later worker/turn overwrite the
    # real sid and produced a terminal with no matching conversation/resources.
    # Best-effort; never break the hook chain.
    if agent_name == "codex" and event == "SessionStart":
        try:
            _bind_codex_sid(session_id, payload.get("cwd") or "")
        except Exception:
            pass

    status, reason = status_for(payload, agent)
    if status is None:
        # Event we don't act on (e.g. an auth_success notification) — leave
        # the existing record alone rather than clobbering it.
        return

    try:
        driver_pid, driver_pgid = _driver_identity()
        _attention.enqueue(
            CACHE_DIR,
            sid=session_id,
            agent=agent_name,
            event=event,
            status=status,
            reason=reason,
            session_source=(payload.get("source") or "") if event == "SessionStart" else "",
            cwd=payload.get("cwd") or os.environ.get("PWD") or "",
            launch_token=(os.environ.get("STRAY_LAUNCH_TOKEN")
                          or os.environ.get("STRAY_CREATED_TOKEN") or ""),
            card_id=os.environ.get("STRAY_CARD_ID") or "",
            attempt_id=os.environ.get("STRAY_ATTEMPT_ID") or "",
            generation=_env_int("STRAY_GENERATION"),
            transcript_path=payload.get("transcript_path") or "",
            turn_id=payload.get("turn_id") or "",
            holder_pane=os.environ.get("TMUX_PANE") or "",
            driver_pid=driver_pid,
            driver_pgid=driver_pgid,
            event_id=_hook_event_id(payload, session_id, agent_name, event),
        )
    except Exception:
        pass


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    agent_name = "claude"
    if "--agent" in argv:
        i = argv.index("--agent")
        if i + 1 < len(argv):
            agent_name = argv[i + 1]

    payload_str = read_stdin_with_timeout()
    payload: dict = {}
    if payload_str:
        try:
            payload = json.loads(payload_str)
        except json.JSONDecodeError:
            payload = {}
    record_payload(payload, agent_name)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        # Hooks must never fail. Swallow.
        raise SystemExit(0)

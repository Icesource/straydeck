#!/usr/bin/env python3
"""
DD-015 Stage 1 — live session telemetry.

Maps a Claude Code hook event to a per-session live *status* and writes it
to cache/live/<session_id>.json. The dashboard reads these (via the
server's /api/live snapshot + /api/events SSE stream) to show, per
session, whether the AI is running / idle / waiting on you — and how long
it has been in that state.

State machine (verified against the hooks docs, 2026-06-01):
  UserPromptSubmit                       -> running   (you sent a prompt, AI working)
  Stop                                   -> idle      (turn ended)
  Notification permission_prompt/elicit  -> needs_you (AI blocked on your approval/input)
  Notification idle_prompt               -> (no change; never downgrades done_unread)
  SessionStart (startup/resume)          -> idle      (opened, nothing running yet),
                                            BUT never downgrades a pending
                                            needs_you / done_unread (opening a
                                            card ≠ acting on it)
  SessionEnd                             -> ended
  (other notifications)                  -> ignored   (don't clobber current status)

There is no "thinking" hook, so `running` simply persists from
UserPromptSubmit until the next Stop. `status_since` lets the UI render
"running 5m" / "idle 2h".

Identity note (DD-016): session_id is the stable atom. This file is keyed
by it directly; initiative/stream rollup happens downstream by mapping
session_id -> initiative, never the reverse.

Non-fatal by design: any error is swallowed so it never blocks the hook
chain. Pure disk write — NO AI pipeline is triggered here.
"""

from __future__ import annotations

import json
import os
import select
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from _repo_root import repo_root
    REPO_ROOT = repo_root()
except Exception:
    # Hooks must never fail; fall back to the naive (pre-fix) derivation.
    REPO_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = Path(os.environ.get("STRAY_CACHE_DIR") or (REPO_ROOT / "cache"))
LIVE_DIR = CACHE_DIR / "live"

# DD-045: the hook-event → status mapping is owned by the Agent seam so each
# agent (claude / codex) owns its own mapping. Hard dependency — _agent is a
# sibling module in bin/, so if this import fails the deploy is broken and it
# SHOULD surface. The hook chain stays safe regardless: live-hook.sh runs this
# with `2>/dev/null || true`, so a bad load skips one live update, it never
# breaks the host. (No silent fallback to a copied status_for — one truth.)
from _agent import ClaudeAgent, CodexAgent

_AGENT = ClaudeAgent()


def _bind_codex_sid(sid: str, cwd: str) -> None:
    """Bind a codex session id to its pending '新建卡' placeholder (matched by
    same-agent + cwd). codex can't pre-mint a sid, so the placeholder registered
    with sid=None; the first hook carrying the real sid captures it. Idempotent
    (a bound placeholder is skipped). This uses the SAME _created placeholder
    path as claude — once captured the card is card::<sid>, consistent with the
    _created placeholder id and _assemble's fallback (no separate _cards entry,
    which would mint a conflicting card::<uuid4>). Best-effort; caller swallows."""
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


def _shadow_control_event(payload: dict, sid: str, agent_name: str, event: str,
                          status: str | None, reason: str | None) -> None:
    """Mirror an Agent hook into DD-048 without making hooks depend on SQLite.

    The legacy live JSON remains writable during P1. Any control-plane error is
    intentionally swallowed here: hook failure must never break the Agent.
    Docker acceptance sets STRAY_CONTROL_PLANE_REQUIRED for the server path and
    verifies the resulting audit separately.
    """
    try:
        import _control_plane
        cache = Path(os.environ.get("STRAY_CACHE_DIR") or (REPO_ROOT / "cache"))
        store = _control_plane.default_store(cache)
        created_token = os.environ.get("STRAY_CREATED_TOKEN") or ""
        if event == "SessionStart" and created_token:
            store.bind_session(
                sid=sid, agent=agent_name, source="startup",
                launch_token=created_token,
                # Binding and attention are two projections of one hook, not
                # one database command.  Give them separate idempotency keys
                # so either can retry without suppressing the other.
                event_id="hook::SessionStart::" + agent_name + "::" + sid + "::bind",
            )
        card_id = store.card_for_sid(sid)
        if not card_id or status is None:
            return
        phase = {
            "needs_you": "needs_user",
            "done": "done_unread",
            "done_unread": "done_unread",
        }.get(status, status)
        if phase not in _control_plane.ATTENTION_PHASES:
            return
        # Merely opening/resuming a session is not evidence that the user has
        # acknowledged a completed or blocked turn.  Keep this invariant in
        # the durable projection too (the legacy live JSON applies the same
        # guard below).  Without it a delayed SessionStart callback can turn a
        # visible "待查看/等你" card back into idle.
        if event == "SessionStart":
            current = store.card(card_id)
            current_phase = (current.get("attention") or {}).get("phase") if current else None
            if current_phase in ("not_started", "needs_user", "done_unread"):
                return
            # A SessionStart belonging to a freshly-created card establishes
            # identity, not user activity. Until UserPromptSubmit arrives the
            # truthful attention state is "ready, waiting for the first
            # prompt", even though Codex has only just minted its SID.
            if created_token:
                phase = "not_started"
        store.record_attention(
            card_id=card_id, sid=sid, phase=phase, reason=reason,
            event_id=_hook_event_id(payload, sid, agent_name, event),
        )
    except Exception:
        pass


def _agent_by_name(name: str):
    """Pick the mapping agent by name (no which-gating — this is a pure event
    map, the CLI need not be resolvable). codex hooks pass `--agent codex`;
    claude hooks pass nothing and default to claude. codex/claude events don't
    collide, so even a misrouted event maps sanely."""
    return CodexAgent() if name == "codex" else ClaudeAgent()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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

    _shadow_control_event(payload, session_id, agent_name, event, status, reason)

    now = _now()
    LIVE_DIR.mkdir(parents=True, exist_ok=True)
    rec_path = LIVE_DIR / f"{session_id}.json"

    prev: dict = {}
    try:
        prev = json.loads(rec_path.read_text())
        if not isinstance(prev, dict):
            prev = {}
    except (OSError, json.JSONDecodeError):
        prev = {}

    # SessionStart means the session was just OPENED / RESUMED — that is NOT
    # evidence you engaged or that the AI is working. It must not clear an
    # attention-pending status: a card blocked on you (needs_you) or finished-
    # awaiting-review (done_unread) stays that way until you actually act
    # (UserPromptSubmit → running) or the AI does (Stop). Otherwise merely
    # clicking a card to look at it silently demotes it to 闲置.
    # (用户 2026-06-18: 「等你」的卡点开一下就掉进「闲置」.)
    if event == "SessionStart" and prev.get("status") in ("needs_you", "done_unread"):
        return

    record = {
        "session_id": session_id,
        "agent": agent_name,
        "cwd": payload.get("cwd") or prev.get("cwd") or os.environ.get("PWD") or "",
        "status": status,
        "event": payload.get("hook_event_name") or payload.get("source") or "",
        "updated_at": now,
        # status_since only advances when the status actually changes, so the
        # UI can show a stable "running for 5m" / "idle for 2h" timer.
        "status_since": now if prev.get("status") != status else (prev.get("status_since") or now),
        "started_at": prev.get("started_at") or now,
    }
    if reason:
        record["reason"] = reason

    # Atomic write so a concurrent reader never sees a half-written file.
    try:
        fd, tmp = tempfile.mkstemp(dir=str(LIVE_DIR), suffix=".tmp")
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(record, ensure_ascii=False, indent=2))
        os.replace(tmp, rec_path)
    except Exception:
        # Fall back to a plain write; still must not raise.
        try:
            rec_path.write_text(json.dumps(record, ensure_ascii=False, indent=2))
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

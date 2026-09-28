#!/usr/bin/env bash
# Fire-and-forget wrapper called from Claude Code hooks (Stop /
# SessionStart) and from launchd. Returns immediately so the hook
# never blocks the user.
#
# Enqueues the current session in bin/pipeline-trigger.sh; one detached owner
# drains hook bursts through pipeline-run.sh without overlapping extractors.
#
# Also captures the current Claude Code session's cwd into
# cache/session_locations.json — serve.py's resume-cwd fallback and the
# cockpit's directory suggestions read it.

set -u

# Resolve REPO_ROOT to the MAIN worktree (never a linked worktree), so live
# writes land in the cache/ the server reads. See bin/_repo-root.sh. The
# `|| true` + :- fallback keep the hook working even if the helper is missing.
. "$(dirname "$0")/_repo-root.sh" 2>/dev/null || true
REPO_ROOT="${STRAY_REPO_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
# Preserve the Agent process which invoked this shell.  The Python hook child
# would otherwise see this wrapper as its parent and could only prove a shared
# process group, which is also inherited by short-lived workers.
STRAY_HOOK_DRIVER_PID="${STRAY_HOOK_DRIVER_PID:-$PPID}"
export STRAY_HOOK_DRIVER_PID

# Platform-aware log location.
if [ "$(uname)" = "Darwin" ]; then
  LOG="$HOME/Library/Logs/claude-stray.log"
else
  LOG="${XDG_STATE_HOME:-$HOME/.local/state}/claude-stray/refresh.log"
fi
mkdir -p "$(dirname "$LOG")"

# Slurp the hook stdin once. lifecycle-hook.py records the same payload and
# returns the session id used by pipeline-trigger.sh. The hook delivers
# JSON like {"session_id": "...", "cwd": "...", "source": "Stop"}.
PAYLOAD="$(cat 2>/dev/null || true)"

# SessionStart/Stop are synchronous Agent boundaries too. Decode stdin once,
# record location + live state in one interpreter, and return the sid used by
# the detached/coalesced pipeline trigger below.
SID=$(printf '%s' "$PAYLOAD" | python3 "$REPO_ROOT/bin/lifecycle-hook.py" 2>>"$LOG" || true)

# Auxiliary conversations emit lifecycle facts but do not own Card summaries
# or resources. Do not enqueue a content worker for their SessionStart/Stop.
if [ -n "${STRAY_FORK_ID:-}" ]; then
  exit 0
fi

# Kill switch. Halts ONLY the expensive AI pipeline (the fork below) when cost
# runs hot — the cheap, no-AI live-status + location recording ABOVE always runs,
# so the cockpit's bands stay accurate even while the pipeline is paused (else a
# Stop never flips a card out of 进行中). Remove cache/.refresh-disabled to re-enable.
if [ -f "$REPO_ROOT/cache/.refresh-disabled" ]; then
  exit 0
fi

# Fork the actual work and detach so the hook returns immediately.
(
  echo "[hook] $(date -Iseconds) refresh-bg fired (pid=$$, sid=${SID:-?})" >> "$LOG"

  # The detached content pipeline may launch Claude/Codex workers.  It is not
  # the foreground Card Driver and must not inherit the hook caller's identity
  # or tmux process context.  Keep STRAY_CACHE_DIR/STRAY_REPO_ROOT, which are
  # location configuration rather than ownership credentials.
  unset STRAY_FORK_ID STRAY_CARD_ID STRAY_ATTEMPT_ID STRAY_LAUNCH_TOKEN STRAY_GENERATION
  unset STRAY_CREATED_TOKEN STRAY_CHAT_TOKEN STRAY_RUNTIME_ID
  unset STRAY_RUNTIME_NONCE STRAY_HOLDER_ID STRAY_HOOK_DRIVER_PID
  unset CLAUDE_CODE_SESSION_ID CLAUDE_SESSION_ID TMUX TMUX_PANE
  export STRAY_BACKGROUND_WORKER=1

  if [ -n "$SID" ]; then
    bash "$REPO_ROOT/bin/pipeline-trigger.sh" --sid "$SID" >> "$LOG" 2>&1
  else
    # No session_id in payload — happens for some launchd triggers or
    # stdin-less invocations. Fall back to all-dirty sweep, which is a
    # no-op in steady state (mtime check skips already-summarized sessions).
    bash "$REPO_ROOT/bin/pipeline-trigger.sh" --all-dirty >> "$LOG" 2>&1
  fi

  echo "[hook] $(date -Iseconds) refresh-bg finished" >> "$LOG"
) </dev/null >/dev/null 2>&1 &

disown 2>/dev/null || true
exit 0

#!/usr/bin/env bash
# DD-015 Stage 1 — lightweight hook for live session telemetry.
#
# Wired to UserPromptSubmit / Notification / SessionEnd. Unlike
# refresh-bg.sh, this does NOT run the AI pipeline. UserPromptSubmit is a
# synchronous input boundary, so this wrapper starts exactly ONE Python
# interpreter; _hook_runtime.py records live state and derives both context
# blocks after one stdin read.
set -u
# Resolve REPO_ROOT to the MAIN worktree (never a linked worktree), so the live
# write lands in the cache/ the server reads. See bin/_repo-root.sh. The
# `|| true` + :- fallback keep the hook working even if the helper is missing.
. "$(dirname "$0")/_repo-root.sh" 2>/dev/null || true
REPO_ROOT="${STRAY_REPO_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
export STRAY_HOOK_DRIVER_PID="$PPID"
exec python3 "$REPO_ROOT/bin/live-hook.py" 2>/dev/null

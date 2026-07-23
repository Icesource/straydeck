#!/usr/bin/env bash
# Coalesce hook-driven Layer 0/1 pipelines without losing per-session work.
#
# Stop and SessionStart can arrive in bursts (or both Agents can be active).
# Running extract.py concurrently is safe but wasteful and was observed to keep
# the workstation at high load for tens of seconds. Each request writes a
# durable marker; one owner drains markers sequentially. A request arriving
# during a run recreates its marker and therefore gets one later pass.
set -u

. "$(dirname "$0")/_repo-root.sh" 2>/dev/null || true
REPO_ROOT="${STRAY_REPO_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
CACHE_DIR="${STRAY_CACHE_DIR:-$REPO_ROOT/cache}"
LOCKS_DIR="$CACHE_DIR/.locks"
LOCK_DIR="$LOCKS_DIR/pipeline.lock.d"
LOG="${STRAY_PIPELINE_LOG:-}"
if [ -z "$LOG" ]; then
  if [ "$(uname)" = "Darwin" ]; then
    LOG="$HOME/Library/Logs/claude-stray.log"
  else
    LOG="${XDG_STATE_HOME:-$HOME/.local/state}/claude-stray/refresh.log"
  fi
fi
mkdir -p "$LOCKS_DIR" "$(dirname "$LOG")"

scope=""
value=""
case "${1:-}" in
  --sid)
    scope="sid"; value="${2:-}"
    case "$value" in ""|*[!A-Za-z0-9._-]*) echo "[pipeline-trigger] invalid sid" >&2; exit 2 ;; esac
    marker="$LOCKS_DIR/pipeline.pending.sid.$value"
    ;;
  --all-dirty)
    scope="all-dirty"; marker="$LOCKS_DIR/pipeline.pending.all-dirty"
    ;;
  *)
    echo "[pipeline-trigger] usage: --sid <sid> | --all-dirty" >&2
    exit 2
    ;;
esac

# The marker is the queue. `touch` is enough because the scope is encoded in
# its validated filename; identical events intentionally collapse.
touch "$marker"

# A crashed owner must not freeze refresh forever.
if [ -d "$LOCK_DIR" ] && \
   find "$LOCK_DIR" -maxdepth 0 -mmin +30 2>/dev/null | grep -q .; then
  rmdir "$LOCK_DIR" 2>/dev/null || true
fi

if ! mkdir "$LOCK_DIR" 2>/dev/null; then
  echo "[pipeline-trigger] $(date -Iseconds) queued $scope ${value:-}" >> "$LOG"
  exit 0
fi

owned=1
release() {
  if [ "${owned:-0}" -eq 1 ]; then
    rmdir "$LOCK_DIR" 2>/dev/null || true
    owned=0
  fi
}
trap release EXIT INT TERM

while :; do
  found=0
  all_marker="$LOCKS_DIR/pipeline.pending.all-dirty"
  if [ -f "$all_marker" ]; then
    found=1
    rm -f "$all_marker"
    touch "$LOCK_DIR" 2>/dev/null || true
    echo "[pipeline-trigger] $(date -Iseconds) running all-dirty" >> "$LOG"
    bash "$REPO_ROOT/bin/pipeline-run.sh" --all-dirty >> "$LOG" 2>&1 || true
  fi

  # Snapshot names, but remove each marker immediately before its run. A fresh
  # event during that run recreates the same marker for the next loop.
  for pending in "$LOCKS_DIR"/pipeline.pending.sid.*; do
    [ -f "$pending" ] || continue
    found=1
    sid="${pending##*.sid.}"
    rm -f "$pending"
    touch "$LOCK_DIR" 2>/dev/null || true
    echo "[pipeline-trigger] $(date -Iseconds) running sid $sid" >> "$LOG"
    bash "$REPO_ROOT/bin/pipeline-run.sh" --sid "$sid" >> "$LOG" 2>&1 || true
  done

  [ "$found" -eq 1 ] && continue

  # Avoid the classic lost-wakeup race: release, then look once more. A trigger
  # either acquires the now-free lock itself or leaves a marker that we can
  # reacquire and drain.
  release
  if compgen -G "$LOCKS_DIR/pipeline.pending.*" >/dev/null 2>&1; then
    if mkdir "$LOCK_DIR" 2>/dev/null; then
      owned=1
      continue
    fi
  fi
  break
done

exit 0

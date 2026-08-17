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
LOCK_OWNER="$LOCK_DIR/owner"
LOCK_HEARTBEAT="$LOCK_DIR/heartbeat"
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

OWNER_TOKEN="$$:$(date +%s):${RANDOM:-0}"
owned=0
active_markers=()

pipeline_log() {
  echo "[pipeline-trigger] $(date -Iseconds) $*" >> "$LOG"
}

lock_owner_value() {
  local current=""
  if [ -f "$LOCK_OWNER" ]; then
    IFS= read -r current < "$LOCK_OWNER" || true
  fi
  printf '%s' "$current"
}

lock_owner_alive() {
  local current="$1"
  local pid="${current%%:*}"
  case "$pid" in
    ""|*[!0-9]*) return 1 ;;
  esac
  kill -0 "$pid" 2>/dev/null
}

# A TERM trap used to remove the directory and then return to the drain loop.
# The next `touch "$LOCK_DIR"` consequently recreated the lock as a regular
# file, poisoning every future mkdir. Recover that legacy shape explicitly.
recover_lock() {
  if { [ -e "$LOCK_DIR" ] || [ -L "$LOCK_DIR" ]; } && [ ! -d "$LOCK_DIR" ]; then
    if rm -f "$LOCK_DIR" 2>/dev/null; then
      pipeline_log "recovered invalid non-directory lock"
    fi
  fi

  [ -d "$LOCK_DIR" ] || return 0
  local probe="$LOCK_HEARTBEAT"
  [ -e "$probe" ] || probe="$LOCK_DIR"
  find "$probe" -maxdepth 0 -mmin +30 2>/dev/null | grep -q . || return 0

  local expected
  expected="$(lock_owner_value)"
  if [ -n "$expected" ] && lock_owner_alive "$expected"; then
    return 0
  fi

  # Re-check the token immediately before cleanup. A replacement owner must
  # never have its lock removed by the process recovering an older owner.
  [ "$(lock_owner_value)" = "$expected" ] || return 0
  rm -f "$LOCK_HEARTBEAT" "$LOCK_OWNER" 2>/dev/null || true
  if rmdir "$LOCK_DIR" 2>/dev/null; then
    pipeline_log "recovered stale lock owner ${expected:-unknown}"
  fi
}

release() {
  if [ "${owned:-0}" -eq 1 ]; then
    local current
    current="$(lock_owner_value)"
    if [ "$current" = "$OWNER_TOKEN" ]; then
      rm -f "$LOCK_HEARTBEAT" "$LOCK_OWNER" 2>/dev/null || true
      rmdir "$LOCK_DIR" 2>/dev/null || true
    elif [ -z "$current" ] && [ ! -e "$LOCK_OWNER" ]; then
      # Covers a signal or write failure between mkdir and owner persistence.
      rm -f "$LOCK_HEARTBEAT" 2>/dev/null || true
      rmdir "$LOCK_DIR" 2>/dev/null || true
    fi
    owned=0
  fi
}

acquire() {
  mkdir "$LOCK_DIR" 2>/dev/null || return 1
  owned=1
  if ! printf '%s\n' "$OWNER_TOKEN" > "$LOCK_OWNER" ||
     ! touch "$LOCK_HEARTBEAT"; then
    release
    return 1
  fi
  return 0
}

heartbeat() {
  [ "${owned:-0}" -eq 1 ] &&
    [ -d "$LOCK_DIR" ] &&
    [ "$(lock_owner_value)" = "$OWNER_TOKEN" ] &&
    touch "$LOCK_HEARTBEAT"
}

on_signal() {
  local rc="$1"
  # Signal cleanup is terminal. Returning to the loop after releasing the lock
  # is what created the poisoned regular file in production.
  trap - EXIT INT TERM
  local pending
  if [ "${#active_markers[@]}" -gt 0 ]; then
    for pending in "${active_markers[@]}"; do
      touch "$pending"
    done
  fi
  release
  exit "$rc"
}

trap release EXIT
trap 'on_signal 130' INT
trap 'on_signal 143' TERM

recover_lock
if ! acquire; then
  pipeline_log "queued $scope ${value:-}"
  exit 0
fi

while :; do
  found=0
  all_marker="$LOCKS_DIR/pipeline.pending.all-dirty"
  if [ -f "$all_marker" ]; then
    found=1
    active_markers=("$all_marker")
    rm -f "$all_marker"
    if ! heartbeat; then
      touch "${active_markers[0]}"
      active_markers=()
      pipeline_log "lost lock ownership before all-dirty"
      exit 1
    fi
    pipeline_log "running all-dirty"
    bash "$REPO_ROOT/bin/pipeline-run.sh" --all-dirty >> "$LOG" 2>&1 || true
    active_markers=()
  fi

  # One burst is one extraction/classification pass. Snapshot all currently
  # pending SIDs, remove their markers, then pass them as repeated --sid args.
  # A fresh event during the batch recreates its marker for the next loop.
  sid_args=()
  active_markers=()
  for pending in "$LOCKS_DIR"/pipeline.pending.sid.*; do
    [ -f "$pending" ] || continue
    found=1
    sid="${pending##*.sid.}"
    active_markers+=("$pending")
    sid_args+=(--sid "$sid")
    rm -f "$pending"
  done
  if [ "${#sid_args[@]}" -gt 0 ]; then
    if ! heartbeat; then
      for pending in "${active_markers[@]}"; do touch "$pending"; done
      active_markers=()
      pipeline_log "lost lock ownership before sid batch"
      exit 1
    fi
    pipeline_log "running sid batch (${#active_markers[@]})"
    bash "$REPO_ROOT/bin/pipeline-run.sh" "${sid_args[@]}" >> "$LOG" 2>&1 || true
    active_markers=()
  fi

  [ "$found" -eq 1 ] && continue

  # Avoid the classic lost-wakeup race: release, then look once more. A trigger
  # either acquires the now-free lock itself or leaves a marker that we can
  # reacquire and drain.
  release
  if compgen -G "$LOCKS_DIR/pipeline.pending.*" >/dev/null 2>&1; then
    recover_lock
    if acquire; then
      continue
    fi
  fi
  break
done

exit 0

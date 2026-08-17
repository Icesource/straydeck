#!/usr/bin/env bash
# 3-layer pipeline orchestrator (per DD-002 §4). Called by:
#   - bin/refresh-bg.sh on every Stop / SessionStart hook
#   - bin/stray --refresh (with FORCE_CLASSIFY=1 to bypass dirty
#     gating on Layer 2)
#   - serve.py first-run / "look further" sync (with CLAUDE_WORKTREE_HOT_HOURS
#     widened to the chosen window, e.g. 10 or 30 days)
#
# Flow:
#   Layer 0: extract.py reads any new jsonl bytes into cache/sessions/
#   Layer 1: for each dirty session (extract newer than summary, or
#            current session passed as --sid), run summarize.py
#   Layer 2: if any Layer 1 actually wrote a new summary, fire
#            layer2-trigger.sh (which itself coalesces concurrent fires)
#
# Concurrency: every step uses its own lock (per-sid for Layer 1, global
# coalesce for Layer 2). No global pipeline lock — multiple pipeline-run
# invocations can interleave safely.
#
# Args:
#   --sid <session_id>      Restrict Layers 0/1 to this session (repeatable)
#                           (canonical hook-driven path)
#   --all-dirty             Sweep dirty sessions whose last_activity_at
#                           is within HOT_HOURS (default 48h; widened via
#                           CLAUDE_WORKTREE_HOT_HOURS for first-run/look-
#                           further). Cold dirty sessions are left as-is;
#                           they refresh lazily on the next Stop hook. See
#                           the Python heredoc below for the rationale.
#   --force-classify        Always trigger Layer 2 at the end, even if
#                           Layer 1 wrote nothing new (used by the UI
#                           "🔄 refresh" button).

set -u

# Canonicalize to the MAIN worktree (honors STRAY_REPO_ROOT from the parent
# hook) so the pipeline writes summaries/dashboard.json into the cache/ the
# server reads — never a linked worktree's cache/. See bin/_repo-root.sh.
. "$(dirname "$0")/_repo-root.sh" 2>/dev/null || true
REPO_ROOT="${STRAY_REPO_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
CACHE_DIR="${STRAY_CACHE_DIR:-$REPO_ROOT/cache}"
SESSIONS_DIR="$CACHE_DIR/sessions"
SUMMARIES_DIR="$CACHE_DIR/summaries"

# Args
SIDS=()
ALL_DIRTY=0
FORCE_CLASSIFY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --sid) SIDS+=("$2"); shift 2 ;;
    --all-dirty) ALL_DIRTY=1; shift ;;
    --force-classify) FORCE_CLASSIFY=1; shift ;;
    *) echo "[pipeline] unknown arg: $1" >&2; exit 2 ;;
  esac
done

# Require explicit scope. We do NOT default to "all-dirty" because on
# a fresh install with N untracked sessions that would be a surprise
# spend of N × ~$0.04.
if [ "${#SIDS[@]}" -eq 0 ] && [ "$ALL_DIRTY" -eq 0 ]; then
  cat >&2 <<EOF
[pipeline] usage: pipeline-run.sh (one of)
    --sid <session_id>     summarize a specific session (repeatable)
    --all-dirty            sweep dirty sessions within HOT_HOURS
                           (CLAUDE_WORKTREE_HOT_HOURS to widen the window)
    --force-classify       additionally trigger Layer 2 at the end
EOF
  exit 2
fi

echo "[pipeline] $(date -Iseconds) starting"

# ---------- Layer 0: extract ------------------------------------------------

echo "[pipeline] Layer 0: extract.py"
if [ "${#SIDS[@]}" -gt 0 ]; then
  EXTRACT_ARGS=()
  for requested_sid in "${SIDS[@]}"; do
    EXTRACT_ARGS+=(--sid "$requested_sid")
  done
  python3 "$REPO_ROOT/bin/extract.py" "${EXTRACT_ARGS[@]}"
else
  # Bash 3.2 + `set -u` treats an empty-array expansion as unbound. Keep the
  # explicit all-dirty path argument-free instead of relying on that expansion.
  python3 "$REPO_ROOT/bin/extract.py"
fi || {
  echo "[pipeline] extract.py failed" >&2
  exit 1
}

# ---------- Layer 1: per-session summarize ---------------------------------

# Find dirty sessions via Python (mtime compare + filter is_automation).
# We do this in Python because shell glob + stat is platform-dependent.
DIRTY_SIDS_FILE=$(mktemp -t pipeline-dirty-XXXXXX)
trap "rm -f $DIRTY_SIDS_FILE" EXIT

# Design notes for --all-dirty (lazy refresh, per user discussion 2026-05-15):
#
# Stop hook is the canonical refresh path: when you talk in a session,
# its hook fires `pipeline-run.sh --sid <X>` and only that session gets
# summarized. Sessions you never touch don't need to be summarized —
# they have no new content, and Layer 2's cold-immutability rule means
# they wouldn't affect the dashboard even if summarized.
#
# So --all-dirty has narrow legitimate use: catching the small set of
# RECENTLY active sessions whose hook somehow didn't run (rare). It is
# explicitly NOT meant to retroactively summarize months of cold work.
#
# Filter: only sessions whose last_activity_at is within HOT_HOURS
# (default 48h, matches classify.py). Cold dirty sessions stay dirty
# forever and that's fine. If the user revisits a cold session it
# becomes hot via its own Stop hook and gets summarized then.
#
# serve.py's first-run / "look further" sync widens the window by exporting
# CLAUDE_WORKTREE_HOT_HOURS (e.g. 240 = 10d, 720 = 30d) for that one run.
#
# MAX_BATCH is a safety belt: even within the hot window, if for some
# reason 100 sessions are hot-dirty, we cap to avoid runaway. With
# normal usage the dirty hot queue is 0-5 entries.
HOT_HOURS=${CLAUDE_WORKTREE_HOT_HOURS:-48}
MAX_BATCH_REFRESH=${CLAUDE_WORKTREE_MAX_BATCH_REFRESH:-40}
MIN_TURNS=${CLAUDE_WORKTREE_MIN_TURNS:-1}

REQUESTED_SIDS=""
if [ "${#SIDS[@]}" -gt 0 ]; then
  REQUESTED_SIDS=$(IFS=,; echo "${SIDS[*]}")
fi
python3 - "$SESSIONS_DIR" "$SUMMARIES_DIR" "$REQUESTED_SIDS" \
         "$HOT_HOURS" "$MAX_BATCH_REFRESH" "$MIN_TURNS" \
         > "$DIRTY_SIDS_FILE" <<'PY'
import json, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sessions_dir = Path(sys.argv[1])
summaries_dir = Path(sys.argv[2])
restrict_sids = [sid for sid in sys.argv[3].split(",") if sid]
hot_hours = int(sys.argv[4])
max_batch_refresh = int(sys.argv[5])
min_turns = int(sys.argv[6])

if not sessions_dir.exists():
    sys.exit(0)

hot_cutoff = datetime.now(timezone.utc) - timedelta(hours=hot_hours)

def is_hot(la_str: str) -> bool:
    if not la_str: return False
    try:
        return datetime.fromisoformat(la_str.replace("Z", "+00:00")) >= hot_cutoff
    except ValueError:
        return False

candidates = []
if restrict_sids:
    candidates = [sessions_dir / f"{sid}.json" for sid in restrict_sids
                  if (sessions_dir / f"{sid}.json").exists()]
else:
    candidates = list(sessions_dir.glob("*.json"))

dirty = []          # (last_activity_at, sid) for hot dirty
skipped_cold = 0
for sj in candidates:
    sid = sj.stem
    try:
        d = json.loads(sj.read_text())
    except Exception:
        continue
    if d.get("is_automation"):
        continue
    if (d.get("user_message_count", 0) or 0) < min_turns:
        continue
    sm = summaries_dir / f"{sid}.md"
    is_dirty = not sm.exists() or sj.stat().st_mtime > sm.stat().st_mtime
    if not is_dirty:
        continue
    la = d.get("last_activity_at") or ""
    # --sid (single-session, hook-driven) bypasses the hot filter — the
    # caller already knows it's the session of interest.
    if restrict_sids or is_hot(la):
        dirty.append((la, sid))
    else:
        skipped_cold += 1

dirty.sort(reverse=True)

if not restrict_sids:
    cap = max_batch_refresh
    if len(dirty) > cap:
        print(f"# {len(dirty)} dirty; capping to {cap}", file=sys.stderr)
        dirty = dirty[:cap]

if skipped_cold:
    print(f"# skipped {skipped_cold} cold dirty session(s) (lazy: they refresh on next Stop hook)",
          file=sys.stderr)

for _, sid in dirty:
    print(sid)
PY

DIRTY_COUNT=$(wc -l < "$DIRTY_SIDS_FILE" | tr -d '[:space:]')
echo "[pipeline] Layer 1: $DIRTY_COUNT session(s) dirty"

WROTE_ANY=0
PROCESSED=0
while IFS= read -r sid; do
  [ -z "$sid" ] && continue
  PROCESSED=$((PROCESSED + 1))
  # Always emit [done/total] so serve.py's first-run UI can show a progress bar.
  printf "[pipeline] Layer 1 [%d/%d]: %s\n" "$PROCESSED" "$DIRTY_COUNT" "$sid"
  python3 "$REPO_ROOT/bin/summarize.py" "$sid"
  rc=$?
  case "$rc" in
    0) WROTE_ANY=1 ;;
    2) ;;  # not dirty (race with another summarize)
    3) echo "[pipeline]   skip $sid: input missing" ;;
    4) echo "[pipeline]   AI call failed for $sid" >&2 ;;
    *) echo "[pipeline]   summarize $sid returned rc=$rc" >&2 ;;
  esac
done < "$DIRTY_SIDS_FILE"

# ---------- Layer 2: classify (coalesce) -----------------------------------

if [ "$WROTE_ANY" -eq 1 ] || [ "$FORCE_CLASSIFY" -eq 1 ]; then
  echo "[pipeline] Layer 2: firing layer2-trigger.sh"
  bash "$REPO_ROOT/bin/layer2-trigger.sh"
else
  echo "[pipeline] Layer 2: nothing new, skip"
fi

echo "[pipeline] done"

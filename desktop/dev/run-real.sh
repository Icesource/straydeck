#!/usr/bin/env bash
# Launch the desktop shell against your REAL data — for actual experience testing.
#
# Unlike run-dev.sh (throwaway isolated serve + fake claude), this spawns a serve that
# serves the WORKTREE's cockpit.html (with the desktop surface mode) but reads your
# REAL cache / projects / tmux, so you see your real cards and attach to your real
# sessions. It runs on a RANDOM non-9876 port with STRAY_NO_BG=1, so:
#   * the launchd-managed production serve on 9876 is NOT touched (no restart, no port
#     clash), it keeps doing the AI pipeline;
#   * this serve does NOT run the AI pipeline (NO_BG) — it's a read + terminal client.
#
# ⚠️ CAVEATS (real data):
#   * Terminals attach to your REAL claude sessions (tmux socket "stray") — driving a
#     session here writes its real history, same as the browser cockpit. Don't drive the
#     same session in two places at once.
#   * Two serves read the same real cache. This serve is read-mostly; to be safe during
#     testing, avoid destructive ops (create / archive / rename) in the desktop app —
#     do those in the 9876 cockpit. Viewing + terminals are fine.
set -euo pipefail

DESKTOP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
WORKTREE_ROOT="$(cd "$DESKTOP_DIR/.." && pwd)"          # the worktree (has surface-mode cockpit.html)
MAIN_CACHE="/Users/bby/Code/claude-stray/cache"        # REAL cache (serve.py default = <main repo>/cache)

if ! command -v cargo >/dev/null 2>&1 && [ -f "$HOME/.cargo/env" ]; then . "$HOME/.cargo/env"; fi
command -v cargo >/dev/null 2>&1 || { echo "run-real: cargo not found (source ~/.cargo/env)" >&2; exit 1; }
[ -d "$MAIN_CACHE" ] || { echo "run-real: real cache not found at $MAIN_CACHE" >&2; exit 1; }

# random free high port — NOT 9876 (production stays untouched)
PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')

# Teardown: kill only OUR descendant tree (this serve + tauri), never the launchd serve.
DEV_CHILD=""
descendants(){ for k in $(pgrep -P "$1" 2>/dev/null); do echo "$k"; descendants "$k"; done; }
cleanup(){
  if [ -n "$DEV_CHILD" ]; then
    PIDS="$DEV_CHILD $(descendants "$DEV_CHILD")"
    kill -TERM $PIDS 2>/dev/null || true; sleep 1; kill -KILL $PIDS 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

echo "→ REAL-DATA serve on port $PORT  (cockpit = this worktree, cache = $MAIN_CACHE)"
echo "  production 9876 / launchd serve untouched."

# Serve the WORKTREE cockpit (surface mode) but read the REAL cache/projects/tmux.
export STRAY_REPO_ROOT="$WORKTREE_ROOT"          # → worktree bin/cockpit.html (has surface mode)
export STRAY_CACHE_DIR="$MAIN_CACHE"             # → real cards (override repo-relative default)
export STRAY_PROJECTS_DIR="$HOME/.claude/projects"  # → real sessions
export STRAY_TMUX_SOCKET="stray"                 # → real tmux (attach to running sessions)
export STRAY_PORTS="$PORT"                       # → NOT 9876
export STRAY_NO_BG=1                             # → no AI pipeline (launchd serve does that)
export STRAY_SERVE_PY="$WORKTREE_ROOT/bin/serve.py"
export STRAY_PYTHON="${STRAY_PYTHON:-python3}"
# NO fake claude shim — real claude resumes your real sessions.

cd "$DESKTOP_DIR"
npx tauri dev "$@" &
DEV_CHILD=$!
wait "$DEV_CHILD"

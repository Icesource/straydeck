#!/usr/bin/env bash
# Launch the desktop shell against a fully ISOLATED serve — never the production
# 9876 / real cache / launchd-managed serve. Spins a throwaway cache (seeded
# mock cards), a random port, and an isolated tmux socket, points the shell at
# them, and tears the temp dirs down on exit.
#
#   ./dev/run-dev.sh              # seeded mock board
#   ./dev/run-dev.sh --no-seed    # empty cache
set -euo pipefail

DESKTOP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
REPO_ROOT="$(cd "$DESKTOP_DIR/.." && pwd)"
SERVE_PY="$REPO_ROOT/bin/serve.py"
export STRAY_DESKTOP_INSTANCE="${STRAY_DESKTOP_INSTANCE:-dev-$$}"
export STRAY_DESKTOP_ROLE="${STRAY_DESKTOP_ROLE:-overlay}"
. "$DESKTOP_DIR/dev/ensure-single-instance.sh"

# Rust toolchain: rustup installs to ~/.cargo, but a shell opened BEFORE the
# install won't have it on PATH yet (cargo/tauri then fail). Bootstrap it.
if ! command -v cargo >/dev/null 2>&1 && [ -f "$HOME/.cargo/env" ]; then
  . "$HOME/.cargo/env"
fi
command -v cargo >/dev/null 2>&1 || {
  echo "run-dev: cargo not found. Install Rust: https://rustup.rs  (or: source ~/.cargo/env)" >&2
  exit 1
}

[ -f "$SERVE_PY" ] || { echo "run-dev: serve.py not found at $SERVE_PY" >&2; exit 1; }

SEED=1
[ "${1:-}" = "--no-seed" ] && SEED=0

# random free-ish high port (isolated; NOT 9876)
PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')

WORK="$(mktemp -d -t stray-desktop-dev)"
CACHE="$WORK/cache"; PROJECTS="$WORK/projects"
mkdir -p "$CACHE" "$PROJECTS"
if [ "$SEED" -eq 1 ]; then
  # seed_mock writes the resumable cwd jsonl into PROJECTS too (so terminals open)
  python3 "$DESKTOP_DIR/dev/seed_mock.py" "$CACHE" "$PROJECTS"
else
  printf '{"lang":"zh-CN","version":1}' > "$CACHE/config.json"
fi

# Fake `claude` shim so clicking a card's TERMINAL actually opens content (real
# claude would try to --resume a non-existent mock session and fail). DEV ONLY.
SHIM="$WORK/shim"; mkdir -p "$SHIM"
cat > "$SHIM/claude" <<'CLAUDE'
#!/bin/bash
clear
printf '\033[36m  stray mock 终端\033[0m   (假 claude · 真实端这里是你的真会话)\n\n'
printf '\033[32mclaude\033[0m \033[33m合并 agent 已跑完:3 个 commit,FF 落地无冲突。\n'
printf '等你确认 → 我就把它合并到主卡并清理 worktree。\033[0m\n\n确认合并吗?(y/n) '
exec bash --norc -i
CLAUDE
chmod +x "$SHIM/claude"
export PATH="$SHIM:$PATH"

# Teardown: kill the WHOLE descendant tree (npx → node → cargo → the binary →
# serve.py) so the managed serve never orphans when you Ctrl-C dev. We walk the
# tree by parent-pid (recursive) rather than by process group — npm/cargo
# reparent children into fresh groups, so a single `kill -PGID` misses them.
# (⌘Q inside the app stops serve via the Rust ExitRequested handler; this is the
# dev-runner path.)
DEV_CHILD=""
descendants(){            # echo all descendant pids of $1 (depth-first)
  for k in $(pgrep -P "$1" 2>/dev/null); do echo "$k"; descendants "$k"; done
}
cleanup(){
  if [ -n "$DEV_CHILD" ]; then
    PIDS="$DEV_CHILD $(descendants "$DEV_CHILD")"
    # serve.py traps SIGTERM for a graceful shutdown (closes SSE/ttyd), so TERM
    # first; then KILL any straggler so teardown is deterministic (no orphans).
    kill -TERM $PIDS 2>/dev/null || true
    sleep 1
    kill -KILL $PIDS 2>/dev/null || true
  fi
  rm -rf "$WORK"
}
trap cleanup EXIT INT TERM

echo "→ isolated serve: port $PORT  cache $CACHE"
echo "  (production 9876 / real cache untouched)"

# Isolation knobs (mirror tests/test_merge_e2e.py Harness). The host (host.rs)
# spawns serve.py inheriting THIS environment.
# Pin serve to THIS worktree's code + UI. Without it, repo_root() walks the
# shared .git up to the MAIN checkout (git worktrees share .git), so serve would
# load the main repo's cockpit.html and ignore edits made here.
export STRAY_REPO_ROOT="$REPO_ROOT"
export STRAY_PORTS="$PORT"
export STRAY_CACHE_DIR="$CACHE"
export STRAY_PROJECTS_DIR="$PROJECTS"
export STRAY_TMUX_SOCKET="st-desktop-dev-$$"
export STRAY_NO_BG=1
export STRAY_SERVE_PY="$SERVE_PY"
export STRAY_PYTHON="${STRAY_PYTHON:-python3}"
# dev-only global hotkey (Ctrl+Alt+Shift+P) to toggle the popover by keyboard.
export STRAY_DESKTOP_DEV_HOTKEY=1

cd "$DESKTOP_DIR"
npx tauri dev "$@" &
DEV_CHILD=$!
wait "$DEV_CHILD"

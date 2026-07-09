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

# ── 启动前把三层做实并【打出来】——用户 2026-07-09:「我在命令行 run-real 启动客户端的
# 时候,确保启动的都是最新的就行了」。serve/cockpit 本就天然最新(每次新进程 / 每请求从磁盘
# no-store 读),真正会骗人的只有 Rust —— 所以先显式 build 并告诉你它到底重编没重编,
# 再用 mtime 兜一道底:二进制只要旧于任一源码就直接中止,绝不拿旧二进制骗你。
BIN="$DESKTOP_DIR/src-tauri/target/debug/stray-desktop"
echo "→ 预检:确保本次启动的 rust / serve / cockpit 都是最新"
_bl="$(mktemp)"
if ! ( cd "$DESKTOP_DIR/src-tauri" && cargo build --no-default-features 2>&1 | tee "$_bl" ); then
  echo "✗ rust    : 编译失败,已中止(不会拿旧二进制骗你)" >&2; rm -f "$_bl"; exit 1
fi
if grep -q "Compiling stray-desktop" "$_bl"; then echo "  ✓ rust    : 已重编(源码有改动)"
else echo "  ✓ rust    : 已是最新(无需重编)"; fi
rm -f "$_bl"
_stale="$(find "$DESKTOP_DIR/src-tauri/src" "$DESKTOP_DIR/src-tauri/Cargo.toml" \
          "$DESKTOP_DIR/src-tauri/tauri.conf.json" -type f -newer "$BIN" 2>/dev/null | head -1)"
[ -n "$_stale" ] && { echo "✗ rust    : 二进制仍旧于源码($_stale),中止" >&2; exit 1; }
_h(){ md5 -q "$1" 2>/dev/null || md5sum "$1" 2>/dev/null | cut -d' ' -f1; }
echo "  ✓ serve   : 新进程,加载磁盘最新 serve.py    ($(_h "$WORKTREE_ROOT/bin/serve.py" | cut -c1-10))"
echo "  ✓ cockpit : serve 每请求从磁盘读(no-store)  ($(_h "$WORKTREE_ROOT/bin/cockpit.html" | cut -c1-10))"
echo "  → 本次启动的 rust / serve / cockpit 三层均为最新"

cd "$DESKTOP_DIR"
npx tauri dev "$@" &
DEV_CHILD=$!
wait "$DEV_CHILD"

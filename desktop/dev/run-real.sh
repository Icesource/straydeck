#!/usr/bin/env bash
# Build and launch the desktop shell from the current checkout against real data.
#
# This is both the normal `stray desktop` entry point and the source-development
# runner. Every invocation builds current Rust sources before starting the binary.
# If a real serve already owns :9876 we reuse it; otherwise the Overlay owns one
# managed serve child for this run. One cache still has exactly one serve owner.
#
# ⚠️ CAVEAT: terminals attach to your REAL claude sessions (tmux socket "stray") —
# driving one session in two places at once still forks its history. That's the
# single-driver rule, unchanged.
set -euo pipefail

DESKTOP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
WORKTREE_ROOT="$(cd "$DESKTOP_DIR/.." && pwd)"
# Linked worktrees share runtime data with their main checkout. A normal clone's
# common git dir is <clone>/.git, so the same calculation also yields that clone.
GIT_COMMON_DIR="$(git -C "$WORKTREE_ROOT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
if [ -n "$GIT_COMMON_DIR" ]; then
  DATA_ROOT="$(dirname "$GIT_COMMON_DIR")"
else
  DATA_ROOT="$WORKTREE_ROOT"
fi
MAIN_CACHE="${STRAY_CACHE_DIR:-$DATA_ROOT/cache}"
export STRAY_CACHE_DIR="$MAIN_CACHE"
export STRAY_REPO_ROOT="$WORKTREE_ROOT"
export STRAY_SERVE_PY="$WORKTREE_ROOT/bin/serve.py"
export STRAY_DESKTOP_INSTANCE="${STRAY_DESKTOP_INSTANCE:-prod}"
export STRAY_DESKTOP_ROLE="${STRAY_DESKTOP_ROLE:-overlay}"
. "$DESKTOP_DIR/dev/ensure-single-instance.sh"

if ! command -v cargo >/dev/null 2>&1 && [ -f "$HOME/.cargo/env" ]; then . "$HOME/.cargo/env"; fi
command -v cargo >/dev/null 2>&1 || { echo "run-real: cargo not found (source ~/.cargo/env)" >&2; exit 1; }
mkdir -p "$MAIN_CACHE"

# Teardown kills only our desktop tree. Host reaps a serve child only when this
# invocation had to create one; an existing external serve remains untouched.
DEV_CHILD=""
descendants(){ for k in $(pgrep -P "$1" 2>/dev/null); do echo "$k"; descendants "$k"; done; }
cleanup(){
  if [ -n "$DEV_CHILD" ]; then
    PIDS="$DEV_CHILD $(descendants "$DEV_CHILD")"
    kill -TERM $PIDS 2>/dev/null || true; sleep 1; kill -KILL $PIDS 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

# ── 一个 cache 只保留一个 serve owner ─────────────────────────────────────
# 已有 :9876 时只连接；首次使用、端口尚未启动时，才让 Overlay 拉起一个 serve
# 子进程。Board 始终是 connect-only，不会创建第二个 owner。
PORT=9876
export STRAY_PORTS="$PORT"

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
_srv_up(){ curl -fsS -m 3 "http://127.0.0.1:$PORT/ping" >/dev/null 2>&1; }
# 旧不旧:监听 9876 那个进程的启动时刻 vs 任一 bin/*.py 的 mtime(改 _resources.py 之类也算)
_srv_stale(){ python3 - "$WORKTREE_ROOT" "$PORT" <<'PY' 2>/dev/null || echo "?"
import subprocess, sys, os, glob, datetime
root, port = sys.argv[1], sys.argv[2]
pid = subprocess.run(["lsof","-ti",f"tcp:{port}","-sTCP:LISTEN"],capture_output=True,text=True).stdout.split()
if not pid: print("1"); sys.exit(0)                       # 没在跑 → 当作要重启
out = subprocess.run(["ps","-p",pid[0],"-o","lstart="],capture_output=True,text=True).stdout.strip()
try: started = datetime.datetime.strptime(" ".join(out.split()), "%a %b %d %H:%M:%S %Y").timestamp()
except Exception: print("?"); sys.exit(0)
newest = max((os.path.getmtime(f) for f in glob.glob(os.path.join(root,"bin","*.py"))), default=0)
print("1" if newest > started else "0")
PY
}
_STRAY="$WORKTREE_ROOT/bin/stray"
if _srv_up; then
  export STRAY_DESKTOP_MANAGE_SERVE=0
  echo "→ 发现已有 9876 serve：复用它，不创建第二个 owner"
  case "$(_srv_stale)" in
    1) echo "  · serve   : 进程早于当前 bin/*.py → 安全重启…"
       "$_STRAY" restart --serve-only >/dev/null 2>&1 || {
         echo "✗ serve   : 已有服务不是可重启的 Stray 托管实例。" >&2
         echo "  先停掉占用 9876 的旧进程，再重试 stray desktop。" >&2
         exit 1
       }
       _srv_up || { echo "✗ serve   : restart 后 9876 仍不可达,中止" >&2; exit 1; }
       [ "$(_srv_stale)" = "1" ] && { echo "✗ serve   : restart 后仍旧于当前源码,中止" >&2; exit 1; }
       echo "  ✓ serve   : 已重启为当前源码          ($(_h "$WORKTREE_ROOT/bin/serve.py" | cut -c1-10))" ;;
    0) echo "  ✓ serve   : 已是当前源码              ($(_h "$WORKTREE_ROOT/bin/serve.py" | cut -c1-10))" ;;
    *) echo "  · serve   : 复用 9876（无法取得启动时刻）" ;;
  esac
  echo "  cache = ${MAIN_CACHE}；退出桌面端不会停止外部 serve。"
else
  export STRAY_DESKTOP_MANAGE_SERVE=1
  echo "→ 9876 尚未启动：本次由桌面 Overlay 托管当前源码的 serve"
  echo "  cache = ${MAIN_CACHE}；退出桌面端时一起收回该子进程。"
fi
echo "  ✓ cockpit : serve 每请求从磁盘读(no-store)  ($(_h "$WORKTREE_ROOT/bin/cockpit.html" | cut -c1-10))"
echo "  → 本次启动：Rust 已确保最新；cockpit 打开即最新"

cd "$DESKTOP_DIR"
# 直接跑【预检已编好并校验过最新】的二进制,【不】用 `tauri dev`。
# 原因(用户 2026-07-13):tauri dev 带文件 watcher,一改 src-tauri/*.rs / Cargo.toml /
# capabilities 就自动【杀 app + 重编 + 重启】,反复打断你正在用的桌面端;开发桌面端本身就要
# 改 Rust,于是每改一下你就被闪断一次。去掉 watch 后:改 Rust 【不再自动打断】;要让改动
# 生效,重跑 run-real 即可 —— 上面的预检会 cargo build 到最新再跑,等价于「手动重启一次」。
# island 资源在 cargo build 时已嵌进二进制(无 beforeDevCommand / devUrl),直接跑 = 生产同款。
"$BIN" "$@" &
DEV_CHILD=$!
wait "$DEV_CHILD"

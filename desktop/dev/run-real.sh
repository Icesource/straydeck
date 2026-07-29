#!/usr/bin/env bash
# Launch the desktop shell against your REAL data — for actual experience testing.
#
# Unlike run-dev.sh (throwaway isolated serve + fake claude), this attaches the desktop
# shell to your REAL, ALREADY-RUNNING serve on 9876 — it does NOT spawn a serve of its
# own. One serve ⇒ one terminal registry ⇒ one ttyd per session, so the 9876 browser
# page, the desktop 大看板 and the 工作面 all share the exact same terminals.
#
# ⚠️ CAVEAT: terminals attach to your REAL claude sessions (tmux socket "stray") —
# driving one session in two places at once still forks its history. That's the
# single-driver rule, unchanged.
set -euo pipefail

DESKTOP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
WORKTREE_ROOT="$(cd "$DESKTOP_DIR/.." && pwd)"          # the worktree (has surface-mode cockpit.html)
MAIN_CACHE="/Users/bby/Code/claude-stray/cache"        # REAL cache (serve.py default = <main repo>/cache)
export STRAY_DESKTOP_INSTANCE="${STRAY_DESKTOP_INSTANCE:-prod}"
export STRAY_DESKTOP_ROLE="${STRAY_DESKTOP_ROLE:-overlay}"
. "$DESKTOP_DIR/dev/ensure-single-instance.sh"

if ! command -v cargo >/dev/null 2>&1 && [ -f "$HOME/.cargo/env" ]; then . "$HOME/.cargo/env"; fi
command -v cargo >/dev/null 2>&1 || { echo "run-real: cargo not found (source ~/.cargo/env)" >&2; exit 1; }
[ -d "$MAIN_CACHE" ] || { echo "run-real: real cache not found at $MAIN_CACHE" >&2; exit 1; }

# Teardown: kill only OUR descendant tree (the desktop binary), never the launchd serve.
DEV_CHILD=""
descendants(){ for k in $(pgrep -P "$1" 2>/dev/null); do echo "$k"; descendants "$k"; done; }
cleanup(){
  if [ -n "$DEV_CHILD" ]; then
    PIDS="$DEV_CHILD $(descendants "$DEV_CHILD")"
    kill -TERM $PIDS 2>/dev/null || true; sleep 1; kill -KILL $PIDS 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

# ── 复用 9876 那一个 serve,【绝不再起第二个】(用户 2026-07-09 根因) ────────────────
# 曾经这里另起一个 serve(随机端口 + NO_BG),自以为"隔离"。其实完全没隔离:两个 serve
# 共用同一个 cache,而终端注册表 cache/terminals.json 就在里面 —— 两个进程共读一份注册表、
# 却各自 spawn 自己的 ttyd。于是 A 从注册表里读到 B 的 ttyd、判定"陈旧",kill(pid)+
# pkill -f stray-<sid> 把 B 的杀掉再起自己的 → B 那个页面的 iframe 指向死 ttyd,永远转圈。
# 现象就是「桌面端好了 9876 卡住 / 反过来」的 ping-pong,以及同一 sid 冒出 2~3 个 ttyd。
# 桌面壳代码早已合进 main,没有任何理由再单独 serve 一份 cockpit。
# → 一个 serve、一份注册表、每个 sid 一个 ttyd;9876 页面 / 大看板 / 工作面天生互为一体。
PORT=9876
export STRAY_DESKTOP_MANAGE_SERVE=0   # → 壳不 spawn / 不 kill serve(⌘Q 只关壳)
export STRAY_PORTS="$PORT"            # → 壳连已有的 9876
echo "→ 桌面壳连【已有的 9876 serve】(不另起 serve,终端与浏览器页面完全共享)"
echo "  cache = $MAIN_CACHE;⌘Q 只关壳,launchd 的 serve 不受影响。"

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
# serve 是【复用的 9876 进程】,可能没在跑、或比磁盘上的 bin/*.py 旧。都不该让你分心 ——
# 自己去 `stray restart`(launchd 托管的正规路径:预检 + 隔离冒烟 + kickstart)。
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
case "$(_srv_stale)" in
  1) if _srv_up; then echo "  · serve   : 9876 的进程早于 bin/*.py → 自动 stray restart…"
     else echo "  · serve   : 9876 没在跑 → 自动 stray restart…"; fi
     "$_STRAY" restart >/dev/null 2>&1 || { echo "✗ serve   : stray restart 失败,中止" >&2; exit 1; }
     _srv_up || { echo "✗ serve   : restart 后 9876 仍不可达,中止" >&2; exit 1; }
     [ "$(_srv_stale)" = "1" ] && { echo "✗ serve   : restart 后仍判定为旧,中止" >&2; exit 1; }
     echo "  ✓ serve   : 已重启,现为最新              ($(_h "$WORKTREE_ROOT/bin/serve.py" | cut -c1-10))" ;;
  0) echo "  ✓ serve   : 复用 9876,不旧于 bin/*.py    ($(_h "$WORKTREE_ROOT/bin/serve.py" | cut -c1-10))" ;;
  *) _srv_up || { echo "✗ serve   : 9876 不可达且无法判定,中止" >&2; exit 1; }
     echo "  · serve   : 复用 9876(启动时刻取不到,未校验)" ;;
esac
echo "  ✓ cockpit : serve 每请求从磁盘读(no-store)  ($(_h "$WORKTREE_ROOT/bin/cockpit.html" | cut -c1-10))"
echo "  → 本次启动:rust 已确保最新;serve 复用 9876 且不旧;cockpit 打开即最新"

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

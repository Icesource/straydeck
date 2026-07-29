#!/usr/bin/env bash
# 整个软件的 UI 沙盒:跑【真桌面壳】(灵动岛/看板/工作面/dock + 所有原生行为:切应用/
# 全屏/悬浮/毛玻璃/打字占位),但让它连【mock-serve 假数据】—— 不接真 serve/真会话/真终端。
#
# 用户 2026-07-14:UI/前端先行,要能把【整个软件】的 UI(含桌面端切换/全屏/悬浮)跑起来调。
# 纯浏览器给不了原生窗口行为,所以这里跑真壳 + 假数据。
#
# 和 run-real 的区别:run-real 连真 9876;这里连 ui-dev/mock-serve.py(默认 :9898,假数据)。
# 不碰你的真 serve、真 cache、真 claude 会话。终端是占位黑框。
set -euo pipefail

DESKTOP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
REPO_ROOT="$(cd "$DESKTOP_DIR/.." && pwd)"
BIN="$DESKTOP_DIR/src-tauri/target/debug/stray-desktop"
MOCK_PORT="${STRAY_MOCK_PORT:-9898}"     # 【不是】9876,不撞真 serve
export STRAY_DESKTOP_INSTANCE="${STRAY_DESKTOP_INSTANCE:-mock-$MOCK_PORT-$$}"
export STRAY_DESKTOP_ROLE="${STRAY_DESKTOP_ROLE:-overlay}"
. "$DESKTOP_DIR/dev/ensure-single-instance.sh"

if ! command -v cargo >/dev/null 2>&1 && [ -f "$HOME/.cargo/env" ]; then . "$HOME/.cargo/env"; fi
command -v cargo >/dev/null 2>&1 || { echo "run-mock: cargo not found" >&2; exit 1; }

MOCK_PID=""; DEV_CHILD=""
descendants(){ for k in $(pgrep -P "$1" 2>/dev/null); do echo "$k"; descendants "$k"; done; }
cleanup(){
  [ -n "$DEV_CHILD" ] && { PIDS="$DEV_CHILD $(descendants "$DEV_CHILD")"; kill -TERM $PIDS 2>/dev/null || true; sleep 1; kill -KILL $PIDS 2>/dev/null || true; }
  [ -n "$MOCK_PID" ] && kill "$MOCK_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

# ① 编真桌面壳二进制(和 run-real 一样,无 watch;若有 tauri dev 在跑会抢锁,先停它)
if pgrep -f 'tauri dev' >/dev/null 2>&1; then
  echo "run-mock: 检测到 tauri dev 在跑(会和 cargo build 抢锁)。先停掉它再来。" >&2; exit 1
fi
echo "→ 预检:编译桌面壳二进制…"
( cd "$DESKTOP_DIR/src-tauri" && cargo build --no-default-features ) || { echo "✗ 编译失败,中止" >&2; exit 1; }

# ② 起 mock-serve(假数据),等 /ping 通
echo "→ 起 UI 沙盒后端 mock-serve :$MOCK_PORT(纯假数据,不碰真 serve/cache)…"
STRAY_MOCK_PORT="$MOCK_PORT" python3 "$REPO_ROOT/ui-dev/mock-serve.py" >/tmp/stray-mock-serve.log 2>&1 &
MOCK_PID=$!
for i in $(seq 1 30); do
  curl -fsS -m 1 "http://127.0.0.1:$MOCK_PORT/ping" >/dev/null 2>&1 && break
  sleep 0.2
  [ "$i" = 30 ] && { echo "✗ mock-serve 起不来(见 /tmp/stray-mock-serve.log)" >&2; exit 1; }
done
echo "  ✓ mock-serve 就绪"

# ③ 跑真桌面壳,连 mock-serve(不自管 serve)
export STRAY_DESKTOP_MANAGE_SERVE=0
export STRAY_PORTS="$MOCK_PORT"
# 绑【另一套快捷键】,不和正式桌面端(⌥1/2/3、⌃⌥⇧R)抢全局热键(用户 2026-07-14)。
# 沙盒用 ⌃⌥1/2/3 + 重载 ⌃⌥⇧M。想自定义可在跑之前 export 覆盖这几个变量。
export STRAY_HK_WORK="${STRAY_HK_WORK:-Ctrl+Alt+Digit1}"
export STRAY_HK_ISLAND="${STRAY_HK_ISLAND:-Ctrl+Alt+Digit2}"
export STRAY_HK_DASH="${STRAY_HK_DASH:-Ctrl+Alt+Digit3}"
export STRAY_HK_RELOAD="${STRAY_HK_RELOAD:-Ctrl+Alt+Shift+KeyM}"
echo "→ 启动真桌面壳(连假数据)。原生行为全真;快捷键用沙盒专属套(不抢正式端):"
echo "    ⌃⌥1 工作面 · ⌃⌥2 灵动岛 · ⌃⌥3 大看板 · ⌃⌥⇧M 重载"
echo "  ⌘Q 退出;退出会一并停掉 mock-serve。改 cockpit.html/fixtures.py → 壳内 ⌃⌥⇧M 重载即见。"
cd "$DESKTOP_DIR"
"$BIN" "$@" &
DEV_CHILD=$!
wait "$DEV_CHILD"

#!/usr/bin/env bash
# 干净地停掉【本 worktree】的桌面端 dev(run-real 的 app + 它的 dev serve),并核对
# 生产 serve 与共享 ttyd/tmux 完好无损。给「怕没关干净、重蹈上次污染生产」的定心丸。
#
# 只杀 dev、绝不碰:
#   · 生产 serve(~/Code/claude-stray/bin/serve.py --lan,launchd/手起,不含 worktree 路径)
#   · 共享 ttyd + tmux(socket "stray")—— 杀它们 = 杀你正在跑的真 claude 会话
#
# 用法:  ./dev/stop.sh          停 + 核对
#        ./dev/stop.sh status   只核对、不杀
set -u

# dev 进程的三条唯一签名(都只属于 dev,不会误伤生产):
#  1. run-real.sh 脚本本体   2. tauri dev(热重载)   3. 桌面 app 二进制
#  4. 跑在 worktree 里的 serve.py(生产 serve 路径不含 .claude/worktrees → 天然区分)
PATS=("run-real\.sh" "tauri dev" "target/debug/stray-desktop" "worktrees/[^ ]*/bin/serve\.py")

running() { pgrep -f "$1" 2>/dev/null; }

report() {
  echo "== 当前 dev 进程 =="
  local any=0
  for p in "${PATS[@]}"; do
    for pid in $(running "$p"); do any=1
      echo "  pid $pid  $(ps -o command= -p "$pid" 2>/dev/null | cut -c1-88)"
    done
  done
  [ "$any" = 0 ] && echo "  (无 —— dev 已停)"
  echo "== 该留的(核对)=="
  if ps -ax -o command= 2>/dev/null | grep -E "Code/claude-stray/bin/serve\.py.*--lan" | grep -qv "worktrees"; then
    echo "  ✓ 生产 serve(--lan)健在"
  else
    echo "  · 未检测到生产 serve --lan(可能本就没开,正常)"
  fi
  echo "  ttyd 进程: $(pgrep -f ttyd 2>/dev/null | wc -l | tr -d ' ')   tmux 会话(socket stray): $(tmux -L stray list-sessions 2>/dev/null | wc -l | tr -d ' ')   ← 关前后应一致"
}

if [ "${1:-}" = "status" ]; then report; exit 0; fi

echo "→ 停本 worktree 的桌面端 dev(生产 serve / 共享 ttyd·tmux 一律不碰)"
for p in "${PATS[@]}"; do pkill -TERM -f "$p" 2>/dev/null && echo "  TERM: $p"; done
sleep 1.5
for p in "${PATS[@]}"; do pkill -KILL -f "$p" 2>/dev/null && echo "  KILL(兜底): $p"; done
sleep 0.3
echo ""
report

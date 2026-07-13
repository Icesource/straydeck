#!/usr/bin/env bash
# DD-045 Docker 测试(view 阶段):在隔离容器里跑 stray 驾驶舱,含 codex 卡。
#
# 做什么:
#   1. 播种一份隔离缓存(复制实时 cache,得到你的真卡)
#   2. 开 codex 摄取,extract 你的 ~/.codex/sessions → 会话 json
#   3. summarize 近期 hot codex 会话(claude haiku,走 10808 代理)
#   4. assemble → 隔离 dashboard.json(真卡 + codex 卡)
#   5. 构建镜像 + 起容器,把驾驶舱映射到 host 9877(不碰你的实时 9876)
#
# 完全隔离:不写你的实时 cache、不合并、不重启你的 serve。
# 用法:bash docker/build-and-run.sh
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LIVE_CACHE="${STRAY_LIVE_CACHE:-$HOME/Code/claude-stray/cache}"
ISO="${STRAY_ISO_CACHE:-/tmp/stray-docker-cache}"
PROXY="${STRAY_PROXY:-http://127.0.0.1:10808}"
PORT="${STRAY_DOCKER_PORT:-9877}"
export HTTPS_PROXY="$PROXY" HTTP_PROXY="$PROXY"

echo "== 1) 播种隔离缓存 $ISO =="
rm -rf "$ISO"; mkdir -p "$ISO"
[ -d "$LIVE_CACHE" ] && cp -R "$LIVE_CACHE/." "$ISO"/ 2>/dev/null || true
python3 - "$ISO" <<'PY'
import json, sys, os
p = os.path.join(sys.argv[1], "config.json")
d = json.load(open(p)) if os.path.exists(p) else {}
d["codex_ingest"] = True
json.dump(d, open(p, "w"), ensure_ascii=False, indent=2)
PY

echo "== 2) extract(codex on)=="
STRAY_CACHE_DIR="$ISO" python3 "$REPO_ROOT/bin/extract.py"

echo "== 3) summarize 近期 hot codex 会话 =="
HOT_SIDS=$(STRAY_CACHE_DIR="$ISO" python3 - "$ISO" <<'PY'
import json, sys, glob, os
from datetime import datetime, timezone
iso = sys.argv[1]
sys.path.insert(0, os.path.join(os.path.dirname(iso), ""))
now = datetime.now(timezone.utc)
out = []
for f in glob.glob(os.path.join(iso, "sessions", "*.json")):
    try:
        d = json.load(open(f))
    except Exception:
        continue
    if d.get("agent") != "codex":
        continue
    la = d.get("last_activity_at")
    if not la:
        continue
    try:
        age_h = (now - datetime.fromisoformat(la.replace("Z", "+00:00"))).total_seconds() / 3600
    except Exception:
        continue
    if age_h < 48 and (d.get("user_message_count") or 0) > 0:
        out.append(d["session_id"])
print("\n".join(out))
PY
)
for sid in $HOT_SIDS; do
  echo "   summarize $sid"
  STRAY_CACHE_DIR="$ISO" python3 "$REPO_ROOT/bin/summarize.py" "$sid" 2>&1 | grep -E "wrote|skip" || true
done

echo "== 4) assemble(全新重建:删 seeded dashboard,让每张卡都重算 agent)=="
# 不删的话,从实时 cache 带来的旧卡会被当 prior 原样保留(无 agent 字段);
# 删掉 → 所有卡从 summaries 重建 → claude 卡 agent=claude、codex 卡 agent=codex,
# 徽章才对。代价:只保留近期 hot 卡(演示足够;非你的全量历史)。
rm -f "$ISO/dashboard.json"
# classify.py 是装配 CLI 入口(调 _assemble.assemble_main;_assemble 本身无 __main__)
STRAY_CACHE_DIR="$ISO" python3 "$REPO_ROOT/bin/classify.py" 2>&1 | tail -1

echo "== 5) 预置 Linux-arm64 二进制(ttyd + codex,宿主经代理下载一次)=="
mkdir -p "$REPO_ROOT/docker/bin"
if [ ! -x "$REPO_ROOT/docker/bin/ttyd" ]; then
  curl -fsSL -o "$REPO_ROOT/docker/bin/ttyd" \
    "https://github.com/tsl0922/ttyd/releases/latest/download/ttyd.aarch64"
  chmod +x "$REPO_ROOT/docker/bin/ttyd"
fi
if [ ! -x "$REPO_ROOT/docker/bin/codex" ]; then
  curl -fsSL -o /tmp/codex-linux.tar.gz \
    "https://github.com/openai/codex/releases/latest/download/codex-aarch64-unknown-linux-musl.tar.gz"
  tar xzf /tmp/codex-linux.tar.gz -C "$REPO_ROOT/docker/bin/"
  f="$(ls "$REPO_ROOT"/docker/bin/codex-* 2>/dev/null | head -1)"
  [ -n "$f" ] && mv "$f" "$REPO_ROOT/docker/bin/codex"
  chmod +x "$REPO_ROOT/docker/bin/codex"
fi

echo "== 6) 构建镜像 + 起容器(挂 ~/.codex 给 codex 鉴权/会话)=="
docker build -f "$REPO_ROOT/docker/Dockerfile" -t stray-codex-test "$REPO_ROOT" >/dev/null
docker rm -f stray-codex >/dev/null 2>&1 || true
# codex 会话记录的 cwd 是宿主原路径(如 /Users/bby/Code/…)。把这些项目目录按
# 【原路径】挂进容器(只读,保护宿主文件),codex resume 才能 cd 到会话目录 ——
# 否则容器里没这些路径,codex 会问"用会话目录还是 /app"。read-only=能续聊/读文件,
# 要让 codex 真改文件把 :ro 去掉(会写宿主,谨慎)。
PROJ_MOUNTS=""
for d in "$HOME/Code" "$HOME/cursor-projects"; do
  [ -d "$d" ] && PROJ_MOUNTS="$PROJ_MOUNTS -v $d:$d:ro"
done
# 空 hooks.json 盖掉宿主的 —— 宿主 ~/.codex/hooks.json 指向 superset/r2c 等宿主
# 私有路径,容器里没有 → 每轮 SessionStart/Stop 报 hook exited code 127。测试容器
# 不该跑用户的个人安全钩子。
docker run -d --name stray-codex -p "$PORT:9876" \
  -v "$ISO:/app/cache" \
  -v "$HOME/.codex:/root/.codex" \
  -v "$REPO_ROOT/docker/codex-hooks-empty.json:/root/.codex/hooks.json:ro" \
  $PROJ_MOUNTS \
  stray-codex-test >/dev/null
sleep 3
TOK="$(docker exec stray-codex cat /app/cache/lan_token 2>/dev/null || true)"

echo
echo "════════════════════════════════════════════════════════════"
echo "  隔离驾驶舱已就绪(含 codex 卡,不碰你的实时系统):"
echo "  http://localhost:$PORT/?k=$TOK"
echo "════════════════════════════════════════════════════════════"
echo "  停止:docker rm -f stray-codex"

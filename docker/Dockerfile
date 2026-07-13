# DD-045 Docker 测试:在隔离容器里跑完整 stray 驾驶舱 —— 看板 + 可开终端(ttyd)。
# 看板本身只需 python3(serve.py 纯 stdlib);终端 + 启动 codex 会话需要
# tmux + ttyd + codex CLI。codex/ttyd 的 Linux-arm64 二进制在宿主经代理下载后
# COPY 进来(见 build-and-run.sh),避免构建期翻墙。
FROM python:3.12-slim

# tmux(终端 holder)、git(worktree/仓库操作)、procps(pkill/ps)、perl(headless 壳)
RUN apt-get update && apt-get install -y --no-install-recommends \
        tmux git procps perl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# 预置的 Linux-arm64 二进制:ttyd(web 终端)、codex(被驱动的 agent)
COPY docker/bin/ttyd  /usr/local/bin/ttyd
COPY docker/bin/codex /usr/local/bin/codex
RUN chmod +x /usr/local/bin/ttyd /usr/local/bin/codex

WORKDIR /app
COPY bin/ /app/bin/
COPY prompts/ /app/prompts/

# 绑 0.0.0.0(serve 因非 loopback 自动开 token 鉴权);缓存/CODEX_HOME 运行时挂载。
ENV STRAY_BIND=0.0.0.0
ENV STRAY_CACHE_DIR=/app/cache
# codex 走宿主代理(OrbStack: host.docker.internal 指宿主)
ENV HTTPS_PROXY=http://host.docker.internal:10808
ENV HTTP_PROXY=http://host.docker.internal:10808
EXPOSE 9876

CMD ["python3", "/app/bin/serve.py", "--no-open"]

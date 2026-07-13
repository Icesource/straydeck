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
# codex 走宿主代理(OrbStack: host.docker.internal 桥接宿主 127.0.0.1:10808)
ENV HTTPS_PROXY=http://host.docker.internal:10808
ENV HTTP_PROXY=http://host.docker.internal:10808
# 关键:终端里 codex 经 ttyd→bash→tmux→bash -lc 启动,tmux server 会丢掉
# HTTPS_PROXY(它只透传自己 update-environment 的白名单变量)。把代理写进
# /etc/profile.d,让内层登录 shell(bash -lc)一定重新导出 → codex 拿得到代理。
RUN printf 'export HTTPS_PROXY=http://host.docker.internal:10808\nexport HTTP_PROXY=http://host.docker.internal:10808\nexport https_proxy=http://host.docker.internal:10808\nexport http_proxy=http://host.docker.internal:10808\n' > /etc/profile.d/stray-proxy.sh
EXPOSE 9876

CMD ["python3", "/app/bin/serve.py", "--no-open"]

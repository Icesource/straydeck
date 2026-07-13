# DD-045 Docker 测试:在隔离容器里跑 stray 驾驶舱(view 优先)。
# serve.py 是纯 stdlib,tmux/ttyd 都是运行时按需 which —— 所以看板本身只需
# python3。终端/启动会话功能(需 tmux/ttyd/codex/claude)是全栈阶段的事。
FROM python:3.12-slim

WORKDIR /app
# 代码:bin(含 serve.py + cockpit.html + 所有 _*.py)+ prompts
COPY bin/ /app/bin/
COPY prompts/ /app/prompts/

# 绑 0.0.0.0 让宿主经端口映射可达(serve 会因非 loopback 自动开 token 鉴权)。
ENV STRAY_BIND=0.0.0.0
ENV STRAY_CACHE_DIR=/app/cache
EXPOSE 9876

# 缓存在运行时挂载到 /app/cache(隔离缓存:真卡 + codex 卡)
CMD ["python3", "/app/bin/serve.py", "--no-open"]

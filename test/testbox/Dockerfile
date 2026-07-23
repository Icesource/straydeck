# claude-stray test-box — an ENVIRONMENT image, not a deployment image.
#
# It bundles only what's awkward to set up (Agent CLIs + ttyd/tmux/git);
# the stray code itself is MOUNTED at run time by bin/stray-testbox, so testing
# a different branch / sub-card needs no rebuild — just point the mount at that
# worktree. Throwaway: spin up, test a change end-to-end (incl. real AI calls),
# tear down.
#
# The `claude` binary in this build context is fetched by bin/stray-testbox
# before building (it's .gitignored — 200MB, arch-specific).
FROM python:3.12-slim

ARG TARGETARCH
ARG CODEX_VERSION=0.144.6
ARG TTYD_VERSION=1.7.7

# A testbox is a real process environment, not a UI mock: new cards must be
# able to create worktrees, start a holder, serve a PTY and launch either Agent.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git gosu tmux nodejs npm \
 && rm -rf /var/lib/apt/lists/* \
 && case "$TARGETARCH" in arm64) ttyd_arch=aarch64 ;; amd64) ttyd_arch=x86_64 ;; *) exit 2 ;; esac \
 && curl -fsSL "https://github.com/tsl0922/ttyd/releases/download/${TTYD_VERSION}/ttyd.${ttyd_arch}" -o /usr/local/bin/ttyd \
 && chmod +x /usr/local/bin/ttyd \
 && npm install -g "@openai/codex@${CODEX_VERSION}" \
 && npm cache clean --force

COPY claude /usr/local/bin/claude
COPY entrypoint.sh /usr/local/bin/stray-testbox-entrypoint
RUN chmod +x /usr/local/bin/claude /usr/local/bin/stray-testbox-entrypoint \
 && useradd --create-home --uid 1000 --shell /bin/bash stray \
 && mkdir -p /home/stray/.claude /home/stray/.codex /app/cache /workspace/sandbox \
 && git config --file /home/stray/.gitconfig user.name "Stray Testbox" \
 && git config --file /home/stray/.gitconfig user.email "stray-testbox@localhost" \
 && git -C /workspace/sandbox init -q \
 && printf '# isolated stray testbox\n' > /workspace/sandbox/README.md \
 && chown -R stray:stray /home/stray /app/cache /workspace \
 && gosu stray git -C /workspace/sandbox add README.md \
 && gosu stray git -C /workspace/sandbox commit -qm 'init isolated workspace'

WORKDIR /app
ENV HOME=/home/stray \
    STRAY_REPO_ROOT=/app \
    STRAY_CACHE_DIR=/app/cache \
    STRAY_CONTROL_PLANE_REQUIRED=1 \
    STRAY_CODEX_BYPASS_HOOK_TRUST=1 \
    STRAY_BIND= \
    STRAY_PORTS=19876
EXPOSE 19876

# Code (/app/bin) and cache (/app/cache) are bind-mounted at run time.
ENTRYPOINT ["stray-testbox-entrypoint"]

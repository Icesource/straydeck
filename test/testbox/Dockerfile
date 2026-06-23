# claude-stray test-box — an ENVIRONMENT image, not a deployment image.
#
# It bundles only what's awkward to set up (Python + a Linux `claude` binary);
# the stray code itself is MOUNTED at run time by bin/stray-testbox, so testing
# a different branch / sub-card needs no rebuild — just point the mount at that
# worktree. Throwaway: spin up, test a change end-to-end (incl. real AI calls),
# tear down.
#
# The `claude` binary in this build context is fetched by bin/stray-testbox
# before building (it's .gitignored — 200MB, arch-specific).
FROM python:3.12-slim

# serve.py is stdlib-only; perl ships with slim (summarize/retranslate use
# `perl -e alarm` for timeouts). We only need to add the claude CLI.
COPY claude /usr/local/bin/claude
RUN chmod +x /usr/local/bin/claude && mkdir -p /root/.claude /app/cache

WORKDIR /app
ENV HOME=/root \
    STRAY_REPO_ROOT=/app \
    STRAY_CACHE_DIR=/app/cache \
    STRAY_BIND= \
    STRAY_PORTS=9899
EXPOSE 9899

# Code (/app/bin) and cache (/app/cache) are bind-mounted at run time.
CMD ["python3", "bin/serve.py", "--no-open"]

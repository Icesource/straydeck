#!/bin/bash
set -euo pipefail

mkdir -p \
  "$STRAY_CACHE_DIR" "$STRAY_PROJECTS_DIR" "$CODEX_HOME" \
  "$CODEX_HOME/sessions" /workspace/sandbox

# Several lifecycle scripts intentionally resolve state as
# "$STRAY_REPO_ROOT/cache" so a host install and its hooks share one source of
# truth. In this container the durable source is /data/cache; make both paths
# the same inode namespace instead of letting hooks silently create /app/cache.
rm -rf "$STRAY_REPO_ROOT/cache"
ln -s "$STRAY_CACHE_DIR" "$STRAY_REPO_ROOT/cache"

# Authentication is copied, never mounted at CODEX_HOME. Every rollout,
# history file and hook state therefore stays in the disposable Docker volume.
if [ -f /run/secrets/codex-auth.json ]; then
  cp /run/secrets/codex-auth.json "$CODEX_HOME/auth.json"
  chmod 600 "$CODEX_HOME/auth.json"
fi

python3 - <<'PY'
import json
import os
from pathlib import Path

cache = Path(os.environ["STRAY_CACHE_DIR"])
cfg_path = cache / "config.json"
try:
    cfg = json.loads(cfg_path.read_text())
except Exception:
    cfg = {}
cfg.update({
    "lang": "zh-CN",
    "version": 1,
    "default_agent": "codex",
    "codex_ingest": True,
    # Docker-only guided flow. The production 9876 config never receives this
    # bit, so its toolbar and behavior stay unchanged.
    "experience_mode": True,
    "experience_workspace": "/workspace/sandbox",
})
cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2))

# Makes the disposable repository a one-click suggestion in 新建任务 without
# erasing locations learned from real Docker-created cards on every restart.
locations_path = cache / "session_locations.json"
try:
    locations = json.loads(locations_path.read_text())
except Exception:
    locations = {}
if not isinstance(locations, dict):
    locations = {}
by_sid = locations.setdefault("by_session_id", {})
by_sid.setdefault("docker-sandbox", {"cwd": "/workspace/sandbox", "agent": "codex"})
locations_path.write_text(json.dumps(locations, ensure_ascii=False, indent=2))
PY

if [ ! -d /workspace/sandbox/.git ]; then
  git -C /workspace/sandbox init -b main >/dev/null
  git -C /workspace/sandbox config user.name "Stray Docker"
  git -C /workspace/sandbox config user.email "stray-docker@example.invalid"
  printf '%s\n' '# Stray Docker Sandbox' '' 'This repository is disposable and isolated from the host.' \
    > /workspace/sandbox/README.md
  printf '%s\n' '# Docker test workspace' '' \
    '- All files and Git history here are disposable.' \
    '- It is safe to create cards, worktrees, commits and local documents.' \
    > /workspace/sandbox/AGENTS.md
  git -C /workspace/sandbox add README.md AGENTS.md
  git -C /workspace/sandbox commit -m "chore: initialize disposable workspace" >/dev/null
fi
git config --global --replace-all safe.directory '*'

# The repository is created by this entrypoint inside a disposable Docker
# volume. Trust it in the container-local Codex config so a newly opened ttyd
# can execute its seed prompt immediately instead of waiting on an invisible
# first-run confirmation dialog.
if ! grep -Fq '[projects."/workspace/sandbox"]' "$CODEX_HOME/config.toml" 2>/dev/null; then
  cat >> "$CODEX_HOME/config.toml" <<'EOF'

[projects."/workspace/sandbox"]
trust_level = "trusted"
EOF
fi

# Install only this branch's hooks into the private CODEX_HOME. The host hooks,
# plugins, sessions and history are deliberately not copied.
python3 /app/bin/install-codex-hooks.py /app

exec python3 /app/bin/serve.py --no-open

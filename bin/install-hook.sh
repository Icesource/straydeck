#!/usr/bin/env bash
# Install Claude Code hooks for claude-stray.
# NOTE: install.sh already includes this step. This script exists for
# re-installing hooks independently if needed.
#
# Reinstalls the complete Claude + Codex hook set without running the rest of
# install.sh. High-frequency prompt hooks use the one-process runtime.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SETTINGS="$HOME/.claude/settings.json"
HOOK_CMD="bash $REPO_ROOT/bin/refresh-bg.sh"
LIVE_CMD="bash $REPO_ROOT/bin/live-hook.sh"

if [ ! -f "$SETTINGS" ]; then
  echo "{}" > "$SETTINGS"
fi

# Back up before modifying.
cp "$SETTINGS" "$SETTINGS.bak.$(date +%s)"

python3 - "$SETTINGS" "$HOOK_CMD" "$LIVE_CMD" <<'PY'
import json, sys
path, hook_cmd, live_cmd = sys.argv[1], sys.argv[2], sys.argv[3]
with open(path) as f:
    data = json.load(f)

hooks = data.setdefault("hooks", {})
ours = ("refresh-bg.sh", "live-hook.sh")
for event in list(hooks):
    hooks[event] = [
        entry for entry in hooks[event]
        if not any(
            any(marker in (hook.get("command") or "") for marker in ours)
            for hook in entry.get("hooks", [])
        )
    ]
    if not hooks[event]:
        del hooks[event]

def ensure_hook(event_name: str, command: str) -> None:
    entries = hooks.setdefault(event_name, [])
    entries.append({
        "hooks": [{"type": "command", "command": command, "timeout": 5}]
    })

ensure_hook("Stop", hook_cmd)
ensure_hook("SessionStart", hook_cmd)
ensure_hook("UserPromptSubmit", live_cmd)
ensure_hook("Notification", live_cmd)
ensure_hook("SessionEnd", live_cmd)

with open(path, "w") as f:
    json.dump(data, f, indent=2, ensure_ascii=False)
print(f"[install-hook] updated {path}")
print("  - lifecycle: Stop + SessionStart")
print("  - live: UserPromptSubmit + Notification + SessionEnd")
PY

if command -v codex >/dev/null 2>&1; then
  python3 "$REPO_ROOT/bin/install-codex-hooks.py" "$REPO_ROOT"
fi

echo
echo "Done. Hooks will apply to new Claude Code sessions."
echo "To verify:  jq .hooks $SETTINGS"
echo "To remove:  edit $SETTINGS and drop the matching entries."

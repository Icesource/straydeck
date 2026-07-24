#!/bin/sh
set -eu

TESTBOX_USER=stray
TESTBOX_HOME=/home/stray
mkdir -p "$TESTBOX_HOME/.claude" "$TESTBOX_HOME/.codex" /app/cache
chown -R "$TESTBOX_USER:$TESTBOX_USER" "$TESTBOX_HOME" /app/cache /workspace/sandbox

# The image pins Codex deliberately.  An upstream update prompt appears before
# SessionStart and makes an otherwise healthy launch look permanently stuck in
# waiting_session, so testbox version changes happen only on image rebuild.
if [ ! -f "$TESTBOX_HOME/.codex/config.toml" ]; then
  printf 'check_for_update_on_startup = false\n' > "$TESTBOX_HOME/.codex/config.toml"
elif ! grep -q '^check_for_update_on_startup' "$TESTBOX_HOME/.codex/config.toml"; then
  config_tmp="$(mktemp)"
  printf 'check_for_update_on_startup = false\n' > "$config_tmp"
  cat "$TESTBOX_HOME/.codex/config.toml" >> "$config_tmp"
  mv "$config_tmp" "$TESTBOX_HOME/.codex/config.toml"
fi
if ! grep -Fq '[projects."/workspace/sandbox"]' "$TESTBOX_HOME/.codex/config.toml"; then
  cat >> "$TESTBOX_HOME/.codex/config.toml" <<'TOML'

[projects."/workspace/sandbox"]
trust_level = "trusted"
TOML
fi

# Keep the testbox hook graph minimal and path-correct. Credentials are copied
# before the container starts; lifecycle hooks always execute mounted code.
python3 - <<'PY'
import json
from pathlib import Path

path = Path('/home/stray/.claude/settings.json')
try:
    doc = json.loads(path.read_text()) if path.exists() else {}
except Exception:
    doc = {}
def command(value):
    return {'type': 'command', 'command': value, 'timeout': 5}

# This image is itself the disposable security boundary.  Real Claude launches
# intentionally use bypass mode so acceptance must be seeded before the first
# holder starts; an interactive disclaimer would consume the card's prompt.
doc['skipDangerousModePermissionPrompt'] = True
doc['hooks'] = {
    'Stop': [{'hooks': [command('bash /app/bin/refresh-bg.sh')]}],
    'SessionStart': [{'hooks': [command('bash /app/bin/refresh-bg.sh')]}],
    'UserPromptSubmit': [{'hooks': [command('bash /app/bin/live-hook.sh')]}],
    'Notification': [{'hooks': [command('bash /app/bin/live-hook.sh')]}],
    'SessionEnd': [{'hooks': [command('bash /app/bin/live-hook.sh')]}],
}
path.write_text(json.dumps(doc, ensure_ascii=False, indent=2))
PY

chown -R "$TESTBOX_USER:$TESTBOX_USER" "$TESTBOX_HOME" /app/cache /workspace/sandbox
gosu "$TESTBOX_USER" python3 /app/bin/install-codex-hooks.py /app \
  >/tmp/install-codex-hooks.log 2>&1 || true
exec gosu "$TESTBOX_USER" python3 /app/bin/serve.py --no-open

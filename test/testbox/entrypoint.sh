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
for trusted_dir in /workspace/sandbox /home/stray; do
  if grep -Fq "[projects.\"$trusted_dir\"]" "$TESTBOX_HOME/.codex/config.toml"; then
    continue
  fi
  cat >> "$TESTBOX_HOME/.codex/config.toml" <<TOML

[projects."$trusted_dir"]
trust_level = "trusted"
TOML
done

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

# Keep PID 1 as a deliberately tiny test-only supervisor.  Sending HUP to the
# container restarts serve.py while leaving its detached ttyd/tmux/Agent
# processes alive, which is the production restart topology DD-048 must prove.
# Normal serve exit still stops the container; this is not a crash-hiding loop.
serve_pid=
restart_requested=0
shutdown_requested=0

restart_serve() {
  restart_requested=1
  [ -z "$serve_pid" ] || kill -TERM "$serve_pid" 2>/dev/null || true
}

shutdown() {
  shutdown_requested=1
  [ -z "$serve_pid" ] || kill -TERM "$serve_pid" 2>/dev/null || true
}

trap restart_serve HUP
trap shutdown INT TERM

while :; do
  gosu "$TESTBOX_USER" python3 /app/bin/serve.py --no-open &
  serve_pid=$!
  if wait "$serve_pid"; then
    status=0
  else
    status=$?
  fi
  if [ "$shutdown_requested" -eq 1 ]; then
    exit 0
  fi
  if [ "$restart_requested" -eq 1 ]; then
    # A trapped signal may interrupt `wait` before the child has actually
    # released the cache-owner lock. Reap it fully before starting the next.
    wait "$serve_pid" 2>/dev/null || true
    serve_pid=
    restart_requested=0
    continue
  fi
  exit "$status"
done

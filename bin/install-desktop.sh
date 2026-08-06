#!/usr/bin/env bash
# Build and install the macOS desktop host from this checkout.
#
# The public repository does not publish a prebuilt/signed app yet, so the
# source channel builds locally.  The installed bundle records the checkout
# path, allowing Finder/login launches to locate the managed serve.py without
# inheriting terminal environment variables.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
. "$REPO_ROOT/bin/_repo-root.sh" 2>/dev/null || true
REPO_ROOT="${STRAY_REPO_ROOT:-$REPO_ROOT}"
APP_HOME="${STRAY_APP_HOME:-$HOME/Applications}"
APP_PATH="$APP_HOME/Straydeck.app"
LAUNCH=0

while [ $# -gt 0 ]; do
  case "$1" in
    --launch) LAUNCH=1; shift ;;
    --no-launch) LAUNCH=0; shift ;;
    -h|--help)
      echo "Usage: bash bin/install-desktop.sh [--launch|--no-launch]"
      exit 0 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

MIGRATE_OWNER="${STRAY_DESKTOP_MIGRATE_OWNER:-}"
if [ -z "$MIGRATE_OWNER" ]; then
  if [ "$APP_PATH" = "$HOME/Applications/Straydeck.app" ]; then
    MIGRATE_OWNER=1
  else
    MIGRATE_OWNER=0
  fi
fi

[ "${STRAY_DESKTOP_PLATFORM:-$(uname)}" = "Darwin" ] || {
  echo "Straydeck desktop is currently available on macOS only." >&2
  exit 1
}

if [ "${STRAY_DESKTOP_SKIP_BUILD:-0}" != "1" ]; then
  if ! command -v cargo >/dev/null 2>&1 && [ -f "$HOME/.cargo/env" ]; then
    . "$HOME/.cargo/env"
  fi
  command -v cargo >/dev/null 2>&1 || {
    echo "cargo is required to build Straydeck.app (install Rust from https://rustup.rs)." >&2
    exit 1
  }
  command -v npm >/dev/null 2>&1 || {
    echo "npm is required to build Straydeck.app (install Node.js 20+)." >&2
    exit 1
  }
  if [ ! -x "$REPO_ROOT/desktop/node_modules/.bin/tauri" ]; then
    (cd "$REPO_ROOT/desktop" && npm ci)
  fi
  (cd "$REPO_ROOT/desktop" && npm run build)
fi

SOURCE_APP="${STRAY_DESKTOP_BUNDLE:-$REPO_ROOT/desktop/src-tauri/target/release/bundle/macos/Straydeck.app}"
[ -d "$SOURCE_APP/Contents/MacOS" ] || {
  echo "Desktop bundle was not produced at $SOURCE_APP" >&2
  exit 1
}

mkdir -p "$APP_HOME"
STAGE="$APP_HOME/.Straydeck.app.install-$$"
trap 'rm -rf "$STAGE"' EXIT INT TERM
rm -rf "$STAGE"
cp -R "$SOURCE_APP" "$STAGE"
mkdir -p "$STAGE/Contents/Resources"
printf '%s\n' "$REPO_ROOT" > "$STAGE/Contents/Resources/stray-repo-root"
MAIN_EXECUTABLE="$STAGE/Contents/MacOS/stray-desktop"
BOARD_EXECUTABLE="$STAGE/Contents/MacOS/stray-desktop-board"
[ -x "$MAIN_EXECUTABLE" ] || {
  echo "Desktop bundle is missing $MAIN_EXECUTABLE" >&2
  exit 1
}
cp "$MAIN_EXECUTABLE" "$BOARD_EXECUTABLE"

# An installed Overlay accepts a bounded Quit command on its role socket. Quit
# it before replacing the bundle so its managed serve is reaped normally. Old
# development builds that do not understand Quit are left untouched and the
# user gets an actionable refusal instead of a SIGTERM-created orphan.
if [ "$LAUNCH" = "1" ] && [ "$MIGRATE_OWNER" = "1" ]; then
  if ! python3 - <<'PY'
import json
import os
import socket
import tempfile
import time

base = tempfile.gettempdir()
uid = os.getuid()
overlay = os.path.join(base, f"claude-stray-{uid}-prod-overlay.sock")
board = os.path.join(base, f"claude-stray-{uid}-prod-board.sock")
lock = os.path.join(base, f"claude-stray-desktop-{uid}-prod-overlay.lock")
board_lock = os.path.join(base, f"claude-stray-desktop-{uid}-prod-board.lock")
if not os.path.exists(overlay):
    raise SystemExit(0)
def live_pid(path):
    try:
        value = int(open(path, encoding="utf-8").read().strip())
        os.kill(value, 0)
        return value
    except (OSError, ValueError):
        return None
try:
    pid = live_pid(lock)
except OSError:
    pid = None
if pid is None:
    try:
        os.unlink(overlay)
    except FileNotFoundError:
        pass
    raise SystemExit(0)
board_pid = live_pid(board_lock)
payload = json.dumps({
    "version": 1,
    "command_id": f"desktop-installer:{os.getpid()}:{time.time_ns()}",
    "action": "quit",
}).encode()
client = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
client.sendto(payload, overlay)
client.close()
deadline = time.monotonic() + 8
while time.monotonic() < deadline:
    if live_pid(lock) is None and (board_pid is None or live_pid(board_lock) is None):
        for path in (overlay, board):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
        raise SystemExit(0)
    time.sleep(0.1)
raise SystemExit(1)
PY
  then
    echo "A production Straydeck desktop is still running." >&2
    echo "Quit it from the menu bar, then rerun: stray desktop install" >&2
    exit 1
  fi
fi
rm -rf "$APP_PATH"
mv "$STAGE" "$APP_PATH"
trap - EXIT INT TERM

echo "✓ installed $APP_PATH"

# DD-044/051: the desktop Overlay is the one production serve owner. Retire
# the older standalone serve supervisor during an explicit desktop install.
LEGACY_PLIST="$HOME/Library/LaunchAgents/com.claude-stray.serve.plist"
LEGACY_STOPPED=0
if [ "$LAUNCH" = "1" ] && [ "$MIGRATE_OWNER" = "1" ] && [ -f "$LEGACY_PLIST" ]; then
  if launchctl bootout "gui/$(id -u)/com.claude-stray.serve" >/dev/null 2>&1 || \
     launchctl unload "$LEGACY_PLIST" >/dev/null 2>&1; then
    LEGACY_STOPPED=1
    echo "✓ stopped the legacy standalone serve supervisor"
  else
    echo "Could not stop the legacy serve owner; refusing to start a second owner." >&2
    exit 1
  fi
fi

if [ "$LAUNCH" = "1" ]; then
  mkdir -p "$REPO_ROOT/cache"
  if ! open --env "STRAY_REPO_ROOT=$REPO_ROOT" \
            --env "STRAY_SERVE_PY=$REPO_ROOT/bin/serve.py" \
            --stdout "$REPO_ROOT/cache/desktop.out.log" \
            --stderr "$REPO_ROOT/cache/desktop.err.log" \
            "$APP_PATH"; then
    if [ "$LEGACY_STOPPED" = "1" ]; then
      launchctl bootstrap "gui/$(id -u)" "$LEGACY_PLIST" >/dev/null 2>&1 || true
    fi
    echo "Could not launch $APP_PATH" >&2
    exit 1
  fi
  if ! python3 - <<'PY'
import os
import tempfile
import time
import urllib.request

deadline = time.monotonic() + 20
board_socket = os.path.join(
    tempfile.gettempdir(),
    f"claude-stray-{os.getuid()}-prod-board.sock",
)
while time.monotonic() < deadline:
    try:
        with urllib.request.urlopen("http://127.0.0.1:9876/ping", timeout=1) as response:
            if response.status == 200 and os.path.exists(board_socket):
                raise SystemExit(0)
    except Exception:
        time.sleep(0.25)
raise SystemExit(1)
PY
  then
    if [ "$LEGACY_STOPPED" = "1" ]; then
      launchctl bootstrap "gui/$(id -u)" "$LEGACY_PLIST" >/dev/null 2>&1 || true
      echo "The previous serve supervisor was restored." >&2
    fi
    echo "Straydeck launched but its service/Board pair did not become healthy in 20s." >&2
    echo "See $REPO_ROOT/cache/desktop.err.log and run: stray doctor" >&2
    exit 1
  fi
  if [ "$LEGACY_STOPPED" = "1" ]; then
    rm -f "$LEGACY_PLIST"
    echo "✓ retired the legacy standalone serve supervisor"
  fi
  echo "✓ launched Straydeck; local service is healthy"
fi

#!/usr/bin/env bash
# One-step installer for claude-stray.
# Sets up: slash commands, shell wrapper, Claude Code hooks.
# Does NOT trigger a model call. Does NOT install a launchd timer —
# the desktop-owned serve scheduler (or browser-compatible `stray serve`) handles
# periodic derived features; the Stop/SessionStart hooks handle the
# main pipeline in real time.
#
# Backward compatibility: also installs a `mindmap` symlink pointing
# at `stray`, plus the legacy /mindmap and /mindmap-refresh slash
# commands, so users with muscle memory or scripts from before the
# rename keep working. These compat aliases will be removed in v0.7.
#
# Usage: bash bin/install.sh [--lang zh-CN|en]
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# Canonicalize to the MAIN worktree before we register anything: running this
# installer from inside a linked worktree (.claude/worktrees/<x>) must still
# wire the global hooks + `stray` symlink to the main checkout, or live writes
# would land in the worktree's cache/ that serve never reads (cards freeze).
. "$REPO_ROOT/bin/_repo-root.sh" 2>/dev/null || true
REPO_ROOT="${STRAY_REPO_ROOT:-$REPO_ROOT}"
HOME_DIR="$HOME"
OS="$(uname)"

# --- Parse args --------------------------------------------------------------
LANG_CHOICE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --lang)
      LANG_CHOICE="$2"
      shift 2
      ;;
    --lang=*)
      LANG_CHOICE="${1#--lang=}"
      shift
      ;;
    -h|--help)
      echo "Usage: bash bin/install.sh [--lang zh-CN|en]"
      echo "  --lang   UI + dashboard-content language: en | zh-CN"
      echo "           (default: auto-detected from your system locale;"
      echo "            switchable any time from the dashboard's 中/EN button)"
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

# Detect the system UI language when --lang wasn't given. We read the usual
# POSIX locale env vars (precedence LC_ALL > LC_MESSAGES > LANG), and on macOS
# fall back to AppleLocale (Terminal sessions often don't export LANG). Any
# locale that begins with "zh" → Chinese; everything else → English. This is
# only a default — the dashboard's 中/EN button flips it later, so a wrong
# guess costs one click, not a reinstall.
detect_lang() {
  loc="${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}"
  if [ -z "$loc" ] && [ "$OS" = "Darwin" ]; then
    loc="$(defaults read -g AppleLocale 2>/dev/null || true)"
  fi
  case "$(printf '%s' "$loc" | tr '[:upper:]' '[:lower:]')" in
    zh*) echo "zh-CN" ;;
    *)   echo "en" ;;
  esac
}

if [ -z "$LANG_CHOICE" ]; then
  LANG_CHOICE="$(detect_lang)"
  echo "No --lang given; detected system language → $LANG_CHOICE"
fi

case "$LANG_CHOICE" in
  zh-CN|en) ;;
  *)
    echo "Unsupported --lang: $LANG_CHOICE (use zh-CN or en)" >&2
    exit 1
    ;;
esac

echo "Installing claude-stray (lang=$LANG_CHOICE)..."
echo

# --- 0. Write config ---------------------------------------------------------
CACHE_DIR="$REPO_ROOT/cache"
CONFIG_FILE="$CACHE_DIR/config.json"
mkdir -p "$CACHE_DIR"
DEFAULT_AGENT="claude"
if ! command -v claude >/dev/null 2>&1 && command -v codex >/dev/null 2>&1; then
  DEFAULT_AGENT="codex"
fi
CODEX_INGEST_DEFAULT=0
if command -v codex >/dev/null 2>&1; then
  CODEX_INGEST_DEFAULT=1
fi
python3 - "$CONFIG_FILE" "$LANG_CHOICE" "$DEFAULT_AGENT" "$CODEX_INGEST_DEFAULT" <<'PY'
import json, os, sys
path, lang, default_agent, codex_ingest_default = sys.argv[1:5]
data = {}
if os.path.exists(path):
    try:
        data = json.load(open(path))
    except Exception:
        data = {}
data["lang"] = lang
data.setdefault("version", 1)
data.setdefault("default_agent", default_agent)
data.setdefault("codex_ingest", codex_ingest_default == "1")
json.dump(data, open(path, "w"), indent=2, ensure_ascii=False)
PY
echo "[0/3] wrote config: $CONFIG_FILE (lang=$LANG_CHOICE; new-install agent=$DEFAULT_AGENT; codex history=$CODEX_INGEST_DEFAULT)"


# --- 1. Slash commands -------------------------------------------------------
# Commands use __REPO__ as a placeholder; we substitute and copy (not symlink)
# so the installed command always has the correct absolute path.
# Install both the new (stray) and legacy (mindmap) names so existing
# muscle memory keeps working through one deprecation window.
COMMANDS_DIR="$HOME_DIR/.claude/commands"
mkdir -p "$COMMANDS_DIR"
for cmd in stray; do
  src="$REPO_ROOT/commands/$cmd.md"
  dst="$COMMANDS_DIR/$cmd.md"
  sed "s|__REPO__|$REPO_ROOT|g" "$src" > "$dst"
  echo "[1/3] installed slash command: /$cmd"
done
# Sweep up the obsolete /stray-refresh + /mindmap-refresh installs from
# previous versions. `stray --serve` now auto-syncs on first run, the
# dashboard's 🔄 button covers manual refresh, and `stray --refresh`
# stays available from the shell — so the slash-command duplicate is
# retired. Quiet about it; this is post-cleanup, not user-facing news.
for old in stray-refresh mindmap-refresh; do
  rm -f "$COMMANDS_DIR/$old.md"
done
# Legacy alias — keep /mindmap working through one deprecation window
# (removed in v0.7).
for alias_pair in "mindmap:stray"; do
  legacy="${alias_pair%%:*}"
  current="${alias_pair##*:}"
  src="$REPO_ROOT/commands/$current.md"
  dst="$COMMANDS_DIR/$legacy.md"
  sed "s|__REPO__|$REPO_ROOT|g" "$src" > "$dst"
  echo "[1/3]   alias: /$legacy → /$current"
done

# --- 2. Shell wrapper --------------------------------------------------------
LOCAL_BIN="$HOME_DIR/.local/bin"
mkdir -p "$LOCAL_BIN"
BIN_LINK="$LOCAL_BIN/stray"
if [ -L "$BIN_LINK" ] || [ -f "$BIN_LINK" ]; then
  rm "$BIN_LINK"
fi
ln -s "$REPO_ROOT/bin/stray" "$BIN_LINK"
echo "[2/3] linked shell wrapper: stray -> $REPO_ROOT/bin/stray"
# Legacy alias — same target. Remove in v0.7.
LEGACY_LINK="$LOCAL_BIN/mindmap"
if [ -L "$LEGACY_LINK" ] || [ -f "$LEGACY_LINK" ]; then
  rm "$LEGACY_LINK"
fi
ln -s "$REPO_ROOT/bin/stray" "$LEGACY_LINK"
echo "[2/3]   alias: mindmap -> $REPO_ROOT/bin/stray"
ON_PATH=1
if ! echo ":$PATH:" | grep -q ":$LOCAL_BIN:"; then
  ON_PATH=0
  case "${SHELL:-}" in
    *zsh)  RC="$HOME_DIR/.zshrc" ;;
    *bash) RC="$HOME_DIR/.bashrc" ;;
    *)     RC="$HOME_DIR/.profile" ;;
  esac
  EXPORT_LINE='export PATH="$HOME/.local/bin:$PATH"'
  IN_RC=0
  if [ -f "$RC" ] && grep -qF '.local/bin' "$RC"; then IN_RC=1; fi
  if [ "$IN_RC" = "1" ]; then
    echo "      note: $LOCAL_BIN is on PATH in $RC but not this shell yet — open a new terminal."
    ON_PATH=2
  else
    # curl|bash makes stdin the script, so read the answer from the controlling
    # terminal; no tty (CI / non-interactive) → print the manual step instead.
    echo "      $LOCAL_BIN is not on your \$PATH, so the 'stray' command isn't found yet."
    printf "      Add it to %s now? [Y/n] " "$RC"
    if read -r _ans < /dev/tty 2>/dev/null; then
      case "${_ans:-Y}" in
        ""|y|Y|yes|Yes|YES)
          printf '\n# claude-stray: put the stray CLI on PATH\n%s\n' "$EXPORT_LINE" >> "$RC"
          echo "      added to $RC — run 'source $RC' or open a new terminal, then: stray desktop"
          ON_PATH=2 ;;
        *) echo "      skipped. Add later:  echo '$EXPORT_LINE' >> $RC" ;;
      esac
    else
      echo
      echo "      non-interactive — add it with:  echo '$EXPORT_LINE' >> $RC   (then open a new terminal)"
    fi
  fi
fi
# What to print in "next steps": the bare name once it's on PATH, otherwise the
# full path (which works in the current shell regardless of PATH).
if [ "$ON_PATH" = "1" ]; then STRAY_CMD="stray"; else STRAY_CMD="$REPO_ROOT/bin/stray"; fi

# --- 3. Claude Code hooks ----------------------------------------------------
# refresh-bg.sh (Stop, SessionStart) runs the AI pipeline + records live state.
# live-hook.sh (UserPromptSubmit, Notification, SessionEnd) only records live
# state (DD-015 Stage 1) — it must NOT trigger the pipeline on every prompt.
SETTINGS="$HOME_DIR/.claude/settings.json"
HOOK_CMD="bash $REPO_ROOT/bin/refresh-bg.sh"
LIVE_CMD="bash $REPO_ROOT/bin/live-hook.sh"

if [ ! -f "$SETTINGS" ]; then
  echo "{}" > "$SETTINGS"
fi
cp "$SETTINGS" "$SETTINGS.bak.$(date +%s)"

python3 - "$SETTINGS" "$HOOK_CMD" "$LIVE_CMD" <<'PY'
import json, sys
path, hook_cmd, live_cmd = sys.argv[1], sys.argv[2], sys.argv[3]
with open(path) as f:
    data = json.load(f)

hooks = data.setdefault("hooks", {})
OURS = ("refresh-bg.sh", "live-hook.sh")
PATHS = ("claude-code-worktree", "claude-stray", "claude-mindmap")

# Clean up our own prior entries (any install path / rename) so re-running
# the installer never stacks duplicate hooks.
for event in list(hooks.keys()):
    hooks[event] = [
        e for e in hooks[event]
        if not any(
            any(s in h.get("command", "") for s in OURS)
            and any(p in h.get("command", "") for p in PATHS)
            for h in e.get("hooks", [])
        )
    ]

def ensure_hook(event_name: str, cmd: str) -> None:
    entries = hooks.setdefault(event_name, [])
    for e in entries:  # dedupe by exact command
        if any(h.get("command") == cmd for h in e.get("hooks", [])):
            return
    # A telemetry failure must never hold Agent input indefinitely. Normal
    # warm runtime is sub-second; five seconds leaves ample cold-start headroom
    # while giving every installation a hard upper bound.
    entries.append({"hooks": [{
        "type": "command", "command": cmd, "timeout": 5,
    }]})

ensure_hook("Stop", hook_cmd)
ensure_hook("SessionStart", hook_cmd)
ensure_hook("UserPromptSubmit", live_cmd)
ensure_hook("Notification", live_cmd)
ensure_hook("SessionEnd", live_cmd)

with open(path, "w") as f:
    json.dump(data, f, indent=2, ensure_ascii=False)
PY
echo "[3/3] installed Claude Code hooks (Stop, SessionStart + live: UserPromptSubmit, Notification, SessionEnd)"

# DD-045: if codex is installed, wire stray's codex live hooks too (append,
# idempotent — never clobbers the user's superset/r2c/audit hooks). Gives codex
# cards live status + binds a '新建 codex 卡' placeholder to its real sid.
if command -v codex >/dev/null 2>&1; then
  if python3 "$REPO_ROOT/bin/install-codex-hooks.py" "$REPO_ROOT"; then
    echo "[3/3] installed codex hooks (SessionStart/UserPromptSubmit/Stop/PermissionRequest/SessionEnd)"
  fi
fi

# Optional: in-browser terminal (DD-015). Off by default; needs ttyd. Never required.
if ! command -v ttyd >/dev/null 2>&1; then
  echo "      (optional) the cockpit's in-card terminal is a browser webterminal via ttyd:"
  case "$OS" in
    Darwin) echo "         brew install ttyd" ;;
    *)      echo "         apt install ttyd   # or your distro's package / https://github.com/tsl0922/ttyd" ;;
  esac
  echo "      without ttyd you can browse cards but not enter sessions from the cockpit."
fi

# --- 4. Resource-collection global prompt (DD-021) --------------------------
# Nudge Claude (globally) to print the FULL URL/path of any external resource it
# creates (MR/PR/CR/ISSUE/deployment, or a doc), so claude-stray can collect them
# and surface them next to the work. Written as a marked block in
# ~/.claude/CLAUDE.md (user memory, loaded every session); removed on uninstall.
# Skip with NO_RESOURCE_PROMPT=1.
if [ "${NO_RESOURCE_PROMPT:-0}" != "1" ]; then
  python3 - "$HOME_DIR/.claude/CLAUDE.md" <<'PY'
import sys, os
path = sys.argv[1]
START = "<!-- claude-stray:resource-prompt START -->"
END = "<!-- claude-stray:resource-prompt END -->"
body = ("When you create or reference an external resource through a CLI/skill "
        "(e.g. `gh`, or your platform's own CLI) — an MR/PR, CR, ISSUE, deployment, or release — "
        "print its **full URL** in your reply. When you create or substantially "
        "edit a document, print its **full path**. One short line is enough. "
        "(This lets claude-stray collect the resources a session produced and "
        "surface them next to the work — do not invent URLs you don't have.)\n\n"
        "When the user asks to start a **sub-card** (子卡 / 子任务 / fan out a "
        "parallel sub-task) under claude-stray, start EACH one by running this "
        "shell command: `stray spawn \"<task>\"` (one call per sub-task). "
        "IMPORTANT: do NOT use your built-in Task / sub-agent tool, and do NOT use "
        "`claude agents` background agents (Agent View) for this — those are "
        "claude-stray-invisible and are NOT sub-cards. `stray spawn` is the only "
        "thing that makes a real sub-card: it gives the sub-task its own git "
        "worktree + a resumable session + a card nested under this one. Let the "
        "USER decide the split — don't fan out on your own. Pull progress with "
        "`stray subtasks`; relay a message into one with `stray send <session_id> "
        "\"...\"`. On demand only — no autonomous loop.)")
block = (START + "\n<!-- managed by claude-stray; removed on uninstall -->\n"
         + body + "\n" + END + "\n")
os.makedirs(os.path.dirname(path), exist_ok=True)
txt = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
if START in txt and END in txt:
    txt = txt[:txt.index(START)] + block.rstrip("\n") + txt[txt.index(END) + len(END):]
else:
    if txt and not txt.endswith("\n\n"):
        txt = txt.rstrip("\n") + "\n\n"
    txt += block
open(path, "w", encoding="utf-8").write(txt)
PY
  echo "[4/4] added resource-collection prompt to ~/.claude/CLAUDE.md (skip: NO_RESOURCE_PROMPT=1)"
fi

# --- 5. Cleanup any pre-existing launchd timer ------------------------------
# Earlier versions of this installer added a 2h launchd job as a "hook
# missed" backup. We removed that — the hook is reliable, the
# the active serve scheduler now handles derived features (tips,
# weekly, etc.), and the 2h job clashed with the lazy-refresh
# principle (it kept running even when no one was looking at the
# dashboard). If we find an existing plist from an older install, evict it.
if [ "$OS" = "Darwin" ]; then
  for OLD_PLIST in \
      "$HOME_DIR/Library/LaunchAgents/com.claude-code-worktree.plist" \
      "$HOME_DIR/Library/LaunchAgents/com.claude-stray.plist"; do
    if [ -f "$OLD_PLIST" ]; then
      launchctl unload "$OLD_PLIST" 2>/dev/null || true
      rm -f "$OLD_PLIST"
      echo "[cleanup] removed obsolete launchd 2h job: $(basename "$OLD_PLIST")"
    fi
  done
fi

echo
if [ "$LANG_CHOICE" = "zh-CN" ]; then
  echo "完成！现在从当前源码启动桌面端："
  echo
  echo "  $STRAY_CMD desktop"
  echo
  echo "首次源码构建可能需要几分钟；桌面随后会扫描近 10 天最新的 20 条"
  echo "Claude Code / Codex 会话。第一张卡出现后，按 Opt-3 或 Opt-1 开始使用。"
  echo "同步失败时，登录当前 Agent CLI，再点“重试首次同步”。"
  if command -v claude >/dev/null 2>&1; then
    echo "也可以用 /stray 在 Claude Code 里查看。"
  fi
  echo "切换语言：bash bin/install.sh --lang en"
else
  echo "Done! Now build and open the desktop from current source:"
  echo
  echo "  $STRAY_CMD desktop"
  echo
  echo "The first source build can take a few minutes. The desktop then scans the newest"
  echo "20 Claude Code / Codex sessions from the last 10 days. After the first card appears,"
  echo "press Option-3 or Option-1. If sync fails, sign in to the Agent CLI and retry in place."
  if command -v claude >/dev/null 2>&1; then
    echo "Or use /stray inside Claude Code."
  fi
  echo "Switch language:  bash bin/install.sh --lang zh-CN"
fi

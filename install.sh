#!/usr/bin/env bash
# One-line installer for Straydeck (CLI: stray).
#
# Standard usage — clone the repo, then run this script in place:
#
#   git clone https://github.com/Icesource/straydeck.git ~/.claude-stray && bash ~/.claude-stray/install.sh
#
# What it does:
#   1. Pre-flight checks  (git, python3 >= 3.9, supported Agent CLI)
#   2. Clone the repo to ~/.claude-stray (or update if it exists)
#   3. Run bin/install.sh  (slash commands, CLI wrapper, hooks)
#   4. Run bin/install-skill.sh  (~/.claude/skills/stray/, unless --no-skill)
#   5. Build/install the macOS desktop app and launch it
#
# Knobs (set as env vars BEFORE the pipe, e.g. `INSTALL_DIR=~/foo curl ... | bash`):
#   INSTALL_DIR    where to clone the repo  (default: ~/.claude-stray —
#                  same convention as ~/.fzf, ~/.nvm, ~/.oh-my-zsh; the
#                  tool manages this directory, users don't touch it)
#   INSTALL_REF    branch/tag to checkout   (default: main)
#   LANG_CHOICE    zh-CN | en               (default: en)
#   NO_SKILL=1     skip SKILL install
#   NO_DESKTOP=1   skip the macOS desktop build (browser/CLI-only install)
#
# Source / docs:
#   https://github.com/Icesource/straydeck/blob/main/install.sh

set -euo pipefail

# --- knobs -------------------------------------------------------------------
INSTALL_DIR="${INSTALL_DIR:-$HOME/.claude-stray}"
INSTALL_REF="${INSTALL_REF:-main}"
LANG_CHOICE="${LANG_CHOICE:-en}"
NO_SKILL="${NO_SKILL:-0}"
NO_DESKTOP="${NO_DESKTOP:-0}"
REPO_URL="${REPO_URL:-https://github.com/Icesource/straydeck.git}"

# --- pretty print -------------------------------------------------------------
red()    { printf "\033[31m%s\033[0m\n" "$*"; }
green()  { printf "\033[32m%s\033[0m\n" "$*"; }
yellow() { printf "\033[33m%s\033[0m\n" "$*"; }
dim()    { printf "\033[2m%s\033[0m\n"  "$*"; }
step()   { printf "\n\033[1m▶ %s\033[0m\n" "$*"; }
die()    { red "✗ $*"; exit 1; }

# --- pre-flight checks -------------------------------------------------------
step "[1/5] Pre-flight checks"

command -v git >/dev/null     || die "git not found. Install git and re-run."
command -v python3 >/dev/null || die "python3 not found. Install Python 3.9+ and re-run."

PY_VER=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
PY_MAJ=${PY_VER%.*}
PY_MIN=${PY_VER#*.}
if [ "$PY_MAJ" -lt 3 ] || { [ "$PY_MAJ" -eq 3 ] && [ "$PY_MIN" -lt 9 ]; }; then
  die "Python $PY_VER found, need 3.9+. Upgrade and re-run."
fi
dim "  python3 $PY_VER ✓"
dim "  git $(git --version | awk '{print $3}') ✓"

if [ "$(uname)" = "Darwin" ] && [ "$NO_DESKTOP" != "1" ]; then
  if ! command -v cargo >/dev/null 2>&1 && [ -f "$HOME/.cargo/env" ]; then
    . "$HOME/.cargo/env"
  fi
  command -v cargo >/dev/null 2>&1 || die "cargo not found. Install Rust from https://rustup.rs, or set NO_DESKTOP=1 for a browser-only install."
  command -v npm >/dev/null 2>&1 || die "npm not found. Install Node.js 20+, or set NO_DESKTOP=1 for a browser-only install."
  dim "  cargo $(cargo --version | awk '{print $2}') ✓"
  dim "  npm $(npm --version) ✓"
fi

agent_clis=()
command -v claude >/dev/null 2>&1 && agent_clis+=("claude")
command -v codex  >/dev/null 2>&1 && agent_clis+=("codex")
if [ ${#agent_clis[@]} -eq 0 ]; then
  yellow "  ⚠  No supported Agent CLI found on PATH. Straydeck will install,"
  yellow "      but background analysis cannot run until Claude Code or Codex"
  yellow "      is installed and signed in."
  yellow "      Claude Code: https://claude.com/code"
  yellow "      Codex:       https://github.com/openai/codex"
else
  dim "  Agent CLI: ${agent_clis[*]} ✓"
fi

case "$LANG_CHOICE" in
  zh-CN|en) ;;
  *) die "LANG_CHOICE must be 'zh-CN' or 'en', got '$LANG_CHOICE'" ;;
esac

# --- clone / update ----------------------------------------------------------
step "[2/5] Cloning repo to $INSTALL_DIR (ref=$INSTALL_REF)"

if [ -d "$INSTALL_DIR/.git" ]; then
  dim "  repo already present — fetching and checking out $INSTALL_REF"
  cd "$INSTALL_DIR"
  git fetch --tags origin
  git checkout "$INSTALL_REF"
  git pull --ff-only origin "$INSTALL_REF" 2>/dev/null || dim "  (not a fast-forward — leaving as-is)"
elif [ -e "$INSTALL_DIR" ]; then
  die "$INSTALL_DIR exists but is not a git repo. Move or remove it and re-run."
else
  mkdir -p "$(dirname "$INSTALL_DIR")"
  git clone --branch "$INSTALL_REF" "$REPO_URL" "$INSTALL_DIR"
  cd "$INSTALL_DIR"
fi
green "  done: $(git rev-parse --short HEAD) on $INSTALL_REF"

# --- main installer ----------------------------------------------------------
step "[3/5] Running bin/install.sh"
bash "$INSTALL_DIR/bin/install.sh" --lang "$LANG_CHOICE"

# --- skill (opt-out via NO_SKILL=1) ------------------------------------------
step "[4/5] Installing SKILL ($([ "$NO_SKILL" = "1" ] && echo skip || echo into ~/.claude/skills/stray))"
if [ "$NO_SKILL" = "1" ]; then
  dim "  skipped (NO_SKILL=1). To install later: bash $INSTALL_DIR/bin/install-skill.sh"
else
  bash "$INSTALL_DIR/bin/install-skill.sh"
fi

# --- optional runtime deps: in-card terminal (ttyd) + sub-cards (tmux) --------
# Offer to install them. Core install is already done; these only gate the
# embedded terminal and sub-cards, so a decline/failure never fails the install.
step "Optional: in-card terminal & sub-cards (ttyd, tmux)"
opt_missing=()
command -v ttyd >/dev/null 2>&1 || opt_missing+=("ttyd")
command -v tmux >/dev/null 2>&1 || opt_missing+=("tmux")
if [ ${#opt_missing[@]} -eq 0 ]; then
  dim "  ttyd ✓  tmux ✓  (embedded terminal + sub-cards ready)"
else
  for m in "${opt_missing[@]}"; do
    case "$m" in
      ttyd) yellow "  • ttyd missing — the in-card terminal (resume a session in its card) won't work" ;;
      tmux) yellow "  • tmux missing — sub-cards (parallel git-worktree tasks) won't work, and terminals won't survive a page refresh" ;;
    esac
  done
  # pick a package manager for this platform
  OPT_MGR=""; OPT_INST=""
  if   command -v brew    >/dev/null 2>&1; then OPT_MGR="brew";   OPT_INST="brew install"
  elif command -v apt-get >/dev/null 2>&1; then OPT_MGR="apt";    OPT_INST="sudo apt-get install -y"
  elif command -v dnf     >/dev/null 2>&1; then OPT_MGR="dnf";    OPT_INST="sudo dnf install -y"
  elif command -v pacman  >/dev/null 2>&1; then OPT_MGR="pacman"; OPT_INST="sudo pacman -S --noconfirm"
  elif command -v zypper  >/dev/null 2>&1; then OPT_MGR="zypper"; OPT_INST="sudo zypper install -y"
  fi
  if [ -z "$OPT_MGR" ]; then
    yellow "  No supported package manager found — install manually: ${opt_missing[*]}"
  else
    # curl|bash makes stdin the piped script, so a plain `read` can't see the
    # keyboard — read the answer from the controlling terminal instead. No tty
    # (CI / non-interactive) → skip without hanging.
    printf "\033[33m  Install %s with %s now? [Y/n] \033[0m" "${opt_missing[*]}" "$OPT_MGR"
    if read -r opt_ans < /dev/tty 2>/dev/null; then
      case "${opt_ans:-Y}" in
        ""|y|Y|yes|Yes|YES)
          for m in "${opt_missing[@]}"; do
            if $OPT_INST "$m" < /dev/tty; then green "  installed: $m"
            else yellow "  couldn't install $m — try later:  $OPT_INST $m"; fi
          done ;;
        *) dim "  skipped — add later with:  $OPT_INST ${opt_missing[*]}" ;;
      esac
    else
      echo
      dim "  non-interactive — skipped. Add later with:  $OPT_INST ${opt_missing[*]}"
    fi
  fi
fi

# --- desktop ---------------------------------------------------------------
# Keep this after interactive dependency prompts: launching the native window
# must not steal focus while the installer is waiting for terminal input.
step "[5/5] Installing the macOS desktop app"
if [ "$(uname)" != "Darwin" ]; then
  dim "  skipped — the native desktop host currently supports macOS only"
elif [ "$NO_DESKTOP" = "1" ]; then
  dim "  skipped (NO_DESKTOP=1). Install later with: $INSTALL_DIR/bin/stray desktop install"
else
  bash "$INSTALL_DIR/bin/install-desktop.sh" --launch
fi

# --- next steps --------------------------------------------------------------
echo
green "════════════════════════════════════════════════════════════"
green "  Straydeck installed at $INSTALL_DIR"
green "════════════════════════════════════════════════════════════"
echo
# Show a command that works right now: the bare name if ~/.local/bin is on
# PATH, else the full path (bin/install.sh may have just added it to the rc,
# but this shell hasn't re-sourced it yet).
if echo ":$PATH:" | grep -q ":$HOME/.local/bin:"; then
  STRAY_CMD="stray"
else
  STRAY_CMD="$INSTALL_DIR/bin/stray"
fi
if [ "$LANG_CHOICE" = "zh-CN" ]; then
  if [ "$(uname)" = "Darwin" ] && [ "$NO_DESKTOP" != "1" ]; then
    echo "Straydeck 桌面端已经启动。日常直接从“应用程序”打开，或运行："
  else
    echo "Straydeck CLI 已安装。当前跳过了 macOS 桌面端；需要时运行："
  fi
  echo
  echo "      $STRAY_CMD desktop"
  echo
  echo "  桌面端会托管本机服务。第一次启动会自动"
  echo "  扫描你的 Claude Code / Codex 历史会话生成卡片（约 30–120 秒）；"
  echo "  之后每次会话结束都会在后台自动更新。"
  echo
  if command -v claude >/dev/null 2>&1; then
    echo "  Claude Code 里也可以使用 /stray。"
  fi
else
  if [ "$(uname)" = "Darwin" ] && [ "$NO_DESKTOP" != "1" ]; then
    echo "The Straydeck desktop app is running. Open it from Applications next time, or run:"
  else
    echo "The Straydeck CLI is installed. The macOS desktop was skipped; install it with:"
  fi
  echo
  echo "      $STRAY_CMD desktop"
  echo
  echo "  The desktop app manages the local service. First launch auto-scans"
  echo "  your Claude Code / Codex session history into cards (~30–120s); every"
  echo "  session afterwards updates the dashboard in the background."
  echo
  if command -v claude >/dev/null 2>&1; then
    echo "  Inside Claude Code, you can also use /stray."
  fi
fi
echo
dim "  Uninstall any time:  bash $INSTALL_DIR/bin/uninstall.sh"
dim "  Or squeaky clean:    bash $INSTALL_DIR/bin/uninstall.sh --purge"

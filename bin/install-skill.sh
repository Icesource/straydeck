#!/usr/bin/env bash
# Install Stray skills for Claude Code and Codex, plus their managed context:
#   stray           — dashboard management actions (open/refresh/pause/cost)
#   stray-subcard   — delegate one task immediately
#   stray-subcards  — fan out parallel sub-cards from a conversation (DD-032)
#   stray-progress  — pull one parent Card's child progress
#
# Idempotent. Re-run any time to refresh after a SKILL change.
#
# Usage:
#   bash bin/install-skill.sh

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"

install_one() {
  local src="$1" name="$2"
  if [ ! -f "$src" ]; then
    echo "Error: $src not found." >&2
    exit 1
  fi
  for skills_dir in "$HOME/.claude/skills" "$HOME/.agents/skills"; do
    mkdir -p "$skills_dir/$name"
    cp "$src" "$skills_dir/$name/SKILL.md"
    echo "[ok] installed: $skills_dir/$name/SKILL.md"
  done
}

install_one "$REPO_ROOT/SKILL.md" "stray"
install_one "$REPO_ROOT/skills/stray-subcard/SKILL.md" "stray-subcard"
install_one "$REPO_ROOT/skills/stray-subcards/SKILL.md" "stray-subcards"
install_one "$REPO_ROOT/skills/stray-progress/SKILL.md" "stray-progress"
install_one "$REPO_ROOT/skills/stray-context/SKILL.md" "stray-context"

if [ "${NO_RESOURCE_PROMPT:-0}" != "1" ]; then
  python3 "$REPO_ROOT/bin/install-agent-context.py"
fi

echo
echo "Stray skills installed for Claude Code and Codex."
echo "Start a new Agent session to load the updated global instructions."

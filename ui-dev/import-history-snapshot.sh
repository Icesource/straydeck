#!/usr/bin/env bash
# Copy host Claude/Codex history into the disposable Docker volumes.
#
# This is a snapshot, not a mount: the container may read and mutate its copy,
# while the host history remains untouched. Existing container-created JSONL is
# retained, so the command is safe to rerun after testing new-card flows.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
COMPOSE="$ROOT/ui-dev/compose.state-kernel.yml"
CODEX_SESSIONS="${CODEX_SESSIONS:-$HOME/.codex/sessions}"
CLAUDE_PROJECTS="${CLAUDE_PROJECTS:-$HOME/.claude/projects}"
LIVE_CACHE="${STRAY_LIVE_CACHE:-$HOME/Code/claude-stray/cache}"
SUMMARIES="${STRAY_SUMMARIES:-$LIVE_CACHE/summaries}"
DC=(docker compose -f "$COMPOSE")

"${DC[@]}" up -d >/dev/null

copy_tree() {
  local source="$1" destination="$2" label="$3"
  if [ ! -d "$source" ]; then
    echo "[history] skip $label: $source does not exist"
    return
  fi
  echo "[history] snapshot $label"
  # COPYFILE_DISABLE prevents macOS tar from emitting AppleDouble ._* files.
  COPYFILE_DISABLE=1 tar -C "$source" -cf - . \
    | "${DC[@]}" exec -T workbench-state-kernel tar -C "$destination" -xf -
}

copy_tree "$CODEX_SESSIONS" /data/codex/sessions "Codex JSONL"
copy_tree "$CLAUDE_PROJECTS" /data/claude-projects "Claude JSONL"
copy_tree "$SUMMARIES" /data/cache/summaries "existing Layer-1 summaries"

"${DC[@]}" exec -T workbench-state-kernel sh -lc \
  'find /data/codex/sessions /data/claude-projects /data/cache/summaries -type f -name "._*" -delete
   python3 /app/bin/extract.py
   python3 /app/bin/classify.py'

"${DC[@]}" exec -T workbench-state-kernel sh -lc \
  'printf "[history] Codex: "; find /data/codex/sessions -type f -name "rollout-*.jsonl" | wc -l
   printf "[history] Claude: "; find /data/claude-projects -type f -name "*.jsonl" | wc -l
   printf "[history] summaries: "; find /data/cache/summaries -type f -name "*.md" | wc -l'

---
name: stray
description: >
  Manage or troubleshoot Straydeck (CLI: stray), the local dashboard for Claude
  Code and Codex Cards: install, open, refresh, pause/resume its background
  pipeline, inspect its own AI costs, or diagnose missing Cards and integration.
  Use for Stray itself; total Agent subscription costs are outside its scope.
---

# Stray management

Stray presents Claude Code and Codex work as stable Cards with conversations,
terminals and resources. The local dashboard defaults to `http://127.0.0.1:9876/`.
A Card is not a session ID or terminal tab: closing its view does not delete it.

## Commands

Run commands from the relevant checkout. Read `stray --help` for less common
options; use the existing server rather than starting a second cache owner.

| Request | Command |
|---|---|
| Inspect runtime owners and loaded versions | `stray doctor` or `stray doctor --json` |
| Diagnose a missing Card | `stray --diagnose <session-id>` |
| Open the macOS desktop | `stray desktop` |
| Start the browser dashboard, when no server owns its cache | `stray serve` |
| Refresh extracted content | `stray --refresh` (can invoke background AI) |
| Pause/resume Stray's background pipeline | `stray --pause "<reason>"` / `stray --resume` |
| Inspect Stray's own AI spend | `stray --cost` |

Pausing this pipeline does not pause the user's Agent. Costs cover Stray's own
analysis calls, not total Claude/Codex subscription usage. Runtime diagnosis
starts read-only; restarting or stopping production is a separate user action.

## Sub-cards

Use `stray-subcard` for one delegated task, `stray-subcards` for an agreed
multi-task split, and `stray-progress` for an on-demand progress summary.
`stray spawn` creates a dashboard Card with an isolated worktree; built-in
sub-agents are not a substitute. A fork tab inside an existing Card shares its
workspace and is different from a sub-card.

## Manifest workspaces

When `.workspace.yaml` is available, use `stray workspace show` to read the
Card's directory tree and repository state directly, then `stray repo ensure <id>`
to prepare a declared repo. Old Cards discover metadata from their original
checkout; reads stay read-only and preparation registers the snapshot internally.
For repos outside the manifest use
`stray repo add <Git URL> --base <remote-branch>`; omit `--base` when the selected
source Card already supplies a committed starting point. Develop in the returned
Card-local `external/<host>/<group>/<repo>/` directory. Each sub-card prepares
an independent copy; in-card forks share it. These commands do not grant push
permission or select a delivery branch.

Use `stray repo add <Git URL> --adopt <Card-relative-path>` to register an
existing matching repository without moving it or changing branches/files.
Directories must be ignored by the outer Git repository (project or global
ignore is supported). Supplemental repos still receive status/diff and cleanup
protection. Do not treat ignored repos as disposable. Outside an enrolled Card,
pass `--card <card_id>` explicitly. Ordinary directories without a workspace
manifest retain their existing behavior. See `docs/WORKSPACES.md` in the checkout.

## Installation and repair

For an existing checkout:

```bash
bash bin/install.sh
bash bin/install-skill.sh
```

The first installs the CLI, Agent hooks and managed global instructions; the
second installs the four skills into `~/.claude/skills/` and `~/.agents/skills/`
and repairs the same instructions. To repair only skills and instructions,
run just `bin/install-skill.sh`; it does not restart Stray or reinstall hooks.

Codex instructions use `$CODEX_HOME/AGENTS.md` (default `~/.codex/AGENTS.md`),
or an existing non-empty `AGENTS.override.md`. Claude uses `~/.claude/CLAUDE.md`.
Only the marked Stray block is updated; existing files are backed up before a
change. `NO_RESOURCE_PROMPT=1` skips this block. Start a new Agent session to
load global instruction changes; if skills do not appear, restart that Agent.

For a new installation, use the repository's `install.sh` and its prerequisite
checks. Do not clone over an existing checkout or replace its user changes.
Repository: <https://github.com/Icesource/straydeck>.

Uninstall with `bash bin/uninstall.sh` from the installed checkout. `--purge`
also removes data and requires explicit user intent; never use it for a repair.
For architecture or integration questions, read the current repository's
`AGENTS.md` and relevant docs on demand.

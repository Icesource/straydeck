# Getting started

This is the shortest path from a clean macOS account to the Straydeck desktop.
`stray desktop` is the product entry point: every invocation builds the current
checkout and directly runs its newest desktop binary. Overlay owns the global
pet, island and Opt-1 work surface; its Board child owns the Opt-3 board.
Browser mode remains for LAN access, compatibility and diagnosis.

Chinese version: [GETTING_STARTED.zh-CN.md](GETTING_STARTED.zh-CN.md)

## 1. Prerequisites

The desktop builds and runs directly from its checkout. You need:

- macOS, Git and Python 3.9+;
- Rust (`cargo`) for the desktop build performed at launch;
- at least one signed-in Agent CLI: Claude Code (`claude`) or OpenAI Codex
  (`codex`);
- optionally, `ttyd` and `tmux` for embedded terminals and sub-cards.

```bash
python3 --version
git --version
cargo --version
command -v claude || command -v codex
```

Install Rust from [rustup.rs](https://rustup.rs/) if needed. Claude-only installs
select Claude as the default Agent; Codex-only installs select Codex. When both
exist, each new task can choose either one and first use reads both local history
sources. Reinstalling preserves an explicit Codex-history opt-out.

Codex 0.143 and newer show a one-time hook trust prompt. Choose **Trust all and
continue** for Straydeck's hook; without it, historical cards remain readable
but live state and automatic updates do not run.

## 2. Install

```bash
git clone https://github.com/Icesource/straydeck.git ~/.claude-stray
bash ~/.claude-stray/install.sh
```

The installer follows `main` by default. It:

- keeps the checkout at `~/.claude-stray`;
- installs idempotent Claude Code/Codex hooks, the `stray` CLI, Claude Code's
  `/stray` command and the optional skill;
- preserves a complete editable source checkout; it does not copy a frozen
  binary into `~/Applications`.
- detects installed Agent CLIs so a Codex-only account can summarize Codex
  history immediately instead of waiting for a Claude directory to exist.

No Agent runs during installation and transcripts are not uploaded. After
installation, AI-backed summaries/derived text and explicit provider lookups
are the main data that leave the machine through your existing Agent CLI.

## 3. First use

After installation, run:

```bash
stray desktop
```

This delegates to `desktop/dev/run-real.sh`: it validates current Rust sources
with `cargo build`, then runs the binary it just built. The first source build
can take several minutes; keep that terminal open. If a Stray service
already owns port 9876, the desktop connects to and validates it; otherwise
Overlay owns a current-source `serve.py` child. Board is always connect-only and
cannot create a second service. Closing the board window hides it; quitting from
the menu bar or with Cmd-Q exits the desktop.

With an empty cache, the first launch independently scans the installed Claude
Code and Codex history sources. It selects the newest 20 eligible sessions from
the last ten days; one real user turn is enough. The board names the Agent for
each session, shows progress, and may reveal the first card while later sessions
are still being summarized. It never creates a sample card. A few sessions
usually take 30–120 seconds after the desktop is ready. If there are no recent
sessions, the honest empty state remains until a Claude Code or Codex turn
completes.

After the first card appears:

1. Continue using Agent sessions normally in your own terminals.
2. Hooks update attention state and enqueue summaries.
3. Press Option-1 for the work surface and use a card's terminal to continue in
   place.
4. Press Option-3 for the board; use **New task** for Claude/Codex and
   **Sub-card** for isolated parallel git worktrees.

## 4. Update, restart and verify

After updating the checkout, perform one complete restart:

```bash
cd ~/.claude-stray
git pull --ff-only origin main
stray restart
```

No app reinstall is needed. `stray restart` first smoke-tests the current serve
and builds the current checkout's desktop binary, then replaces the sole serve
owner, Overlay and Board. It preserves running Agents, tmux holders, ttyd
adapters and SQLite Card/Workbench state; the new serve adopts the existing
terminal chain from durable ownership records.

Run the read-only ownership audit with:

```bash
stray doctor
```

A healthy production topology has one Overlay, one Board child and one serve
owner. Common recovery paths:

- `stray` is not found: open a new terminal or run
  `~/.claude-stray/bin/stray desktop`;
- `cargo` is absent or compilation fails: install Rust or fix the reported
  build error;
- background analysis fails: finish the configured Agent CLI login and click
  **Retry first sync** in the board; `stray refresh` remains the CLI fallback;
- a session is missing: run `stray diagnose` or `stray diagnose <SID>`;
- embedded terminals are unavailable: install both `ttyd` and `tmux`;
- ownership is inconsistent: inspect `stray doctor` instead of repeatedly
  starting extra `serve.py` processes.

See [TROUBLESHOOTING.md](TROUBLESHOOTING.md) for decision trees and
[desktop/README.md](../desktop/README.md) for isolated native development.

## 5. Browser and LAN compatibility mode

`stray serve` remains available for headless use and diagnosis; normal Mac use
does not need it. For temporary same-Wi-Fi access from a phone or another
computer, quit the desktop first so two owners cannot share a cache, then run:

```bash
stray serve --lan
```

It provides token-gated same-LAN access and never creates a public tunnel. Stop
it with Ctrl-C, then run `stray desktop` again.

## 6. Uninstall

Quit Straydeck from the menu bar first, then run:

```bash
bash ~/.claude-stray/bin/uninstall.sh
```

Normal uninstall removes hooks, commands and skill while preserving source,
cache and Agent transcripts. It also cleans up an old app bundle if a previous
version installed one. The separate destructive `--purge` option is explained
by the script and is never implied.

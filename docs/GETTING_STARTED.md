# Getting started

This is the shortest path from a clean macOS account to the Straydeck desktop
app. The native app is the product entry point: its Overlay process owns the
single local `serve.py` and the global pet, island and Opt-1 work surface; its
Board child owns the Opt-3 board. Browser mode remains for LAN access,
compatibility and diagnosis.

Chinese version: [GETTING_STARTED.zh-CN.md](GETTING_STARTED.zh-CN.md)

## 1. Prerequisites

The public repository does not publish a prebuilt, signed `.app` release yet,
so installation performs one local source build. You need:

- macOS, Git and Python 3.9+;
- Rust (`cargo`) and Node.js 20+ (`npm`) to build the desktop app;
- at least one signed-in Agent CLI: Claude Code (`claude`) or OpenAI Codex
  (`codex`);
- optionally, `ttyd` and `tmux` for embedded terminals and sub-cards.

```bash
python3 --version
git --version
cargo --version
npm --version
command -v claude || command -v codex
```

Install Rust from [rustup.rs](https://rustup.rs/) and Node.js 20+ if needed.
Claude-only installs select Claude as the default Agent; Codex-only installs
select Codex. When both exist, each new task can choose either one.

Codex 0.143 and newer show a one-time hook trust prompt. Choose **Trust all and
continue** for Straydeck's hook; without it, historical cards remain readable
but live state and automatic updates do not run.

## 2. Install and launch the desktop app

```bash
git clone https://github.com/Icesource/straydeck.git ~/.claude-stray
bash ~/.claude-stray/install.sh
```

The installer follows `main` by default. It:

- keeps the checkout at `~/.claude-stray`;
- installs idempotent Claude Code/Codex hooks, the `stray` CLI, Claude Code's
  `/stray` command and the optional skill;
- builds and installs `~/Applications/Straydeck.app`;
- records the source path in the app bundle so Finder launches can locate the
  managed service;
- retires the old standalone `serve.py` launchd owner and launches the app.

No Agent runs during installation and transcripts are not uploaded. After
installation, AI-backed summaries/derived text and explicit provider lookups
are the main data that leave the machine through your existing Agent CLI.

For an explicit CLI/browser-only installation, use:

```bash
NO_DESKTOP=1 bash ~/.claude-stray/install.sh
```

## 3. First use

The app is already running when installation finishes. Open **Straydeck** from
Applications next time, or run:

```bash
stray desktop
```

Do not start another `stray serve`: the desktop Overlay owns the one loopback
service and its Board child only connects to it. Closing the board window hides
that window; quitting from the menu bar or with Cmd-Q exits the app and its
managed service.

With an empty cache, the first launch scans eligible sessions from the last ten
days and shows progress. A few sessions usually take 30–120 seconds. If there
are no recent sessions, the honest empty state remains until a Claude Code or
Codex turn completes.

After the first card appears:

1. Continue using Agent sessions normally in your own terminals.
2. Hooks update attention state and enqueue summaries.
3. Press Option-1 for the work surface and use a card's terminal to continue in
   place.
4. Press Option-3 for the board; use **New task** for Claude/Codex and
   **Sub-card** for isolated parallel git worktrees.

## 4. Update, rebuild and verify

After updating the checkout, rebuild and replace the app:

```bash
cd ~/.claude-stray
git pull --ff-only origin main
stray desktop install
```

`stray desktop install` builds, installs and opens the current checkout's
desktop binary. Restarting only `serve.py` cannot apply Rust/AppKit changes.

Run the read-only ownership audit with:

```bash
stray doctor
```

A healthy production topology has one Overlay, one Board child and one serve
owner. Common recovery paths:

- `stray` is not found: open a new terminal or run
  `~/.claude-stray/bin/stray desktop`;
- the app is absent or stale: run `stray desktop install`;
- background analysis fails: finish the configured Agent CLI login, then run
  `stray refresh`;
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
it with Ctrl-C, then reopen Straydeck.app.

## 6. Uninstall

Quit Straydeck from the menu bar first, then run:

```bash
bash ~/.claude-stray/bin/uninstall.sh
```

Normal uninstall removes the app, hooks, commands and skill while preserving
source, cache and Agent transcripts. The separate destructive `--purge` option
is explained by the script and is never implied.

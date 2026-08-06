# Getting started

This guide is the shortest verified path from a clean macOS account to a useful
Straydeck board. The browser cockpit is the supported installation path. The
native desktop shell is currently a source-run preview and is covered
separately below.

Chinese version: [GETTING_STARTED.zh-CN.md](GETTING_STARTED.zh-CN.md)

## 1. Choose a channel

The installer uses the latest released `stable` branch by default. That is the
recommended choice for a first install:

```bash
git clone https://github.com/Icesource/straydeck.git ~/.claude-stray
bash ~/.claude-stray/install.sh
```

To try the current development trunk instead, opt in explicitly:

```bash
INSTALL_REF=main bash ~/.claude-stray/install.sh
```

`main` contains newer work but is not a release channel. Running the installer
again is safe: it updates the chosen ref and refreshes Straydeck's hooks and
command links without stacking duplicate entries.

## 2. Check the prerequisites

You need:

- macOS, Git and Python 3.9 or newer;
- at least one signed-in Agent CLI: Claude Code (`claude`) or OpenAI Codex
  (`codex`);
- optionally, `ttyd` and `tmux` for embedded terminals and sub-cards.

Check what the installer will see:

```bash
python3 --version
git --version
command -v claude || command -v codex
```

If only Claude is present, Claude becomes the default Agent. If only Codex is
present, Codex becomes the default Agent. If both are present, Claude remains
the initial default and the new-task dialog lets you choose either one.

Codex 0.143 and newer show a one-time hook trust prompt after installation.
Choose **Trust all and continue** for Straydeck's installed hook; otherwise
historical cards can still be read, but live status and automatic updates will
not run.

The installer offers to install `ttyd` and `tmux` when a supported package
manager is available. Declining them does not block the read-only board.

## 3. What installation changes

The standard installer:

- keeps the source checkout at `~/.claude-stray`;
- links `stray` into `~/.local/bin` and tells you if a new shell is required;
- adds idempotent Claude Code and/or Codex hooks for session state and updates;
- installs Claude Code's `/stray` command and the optional Stray skill;
- writes local configuration and cache under `~/.claude-stray/cache`.

It does not start a cloud service, upload transcripts, install the native Mac
app, or silently add a login item. AI-backed summaries and derived text are the
main data that leave the machine through the Agent CLI you already use.

## 4. First run

Open a new terminal if the installer changed your `PATH`, then run:

```bash
stray serve
```

The command opens `http://127.0.0.1:9876/` and stays in the foreground. Keep
that terminal open while using the board; press `Ctrl-C` to stop it.

On an empty cache, Straydeck scans eligible sessions from the last 10 days and
shows first-sync progress. A few sessions usually take 30–120 seconds. If there
are no recent sessions, the honest empty state remains until you use Claude
Code or Codex and finish a turn.

After the first card appears:

1. Start or continue Agent sessions normally in your own terminals.
2. Let the installed hooks update attention state and enqueue summaries.
3. Use the card's terminal button when you want to resume inside Straydeck.
4. Use **New task** to start a fresh Claude or Codex session, and **Sub-card**
   to isolate parallel git work in a worktree.

`/stray` is a Claude Code slash command. Codex users use the web cockpit and
the `stray` shell commands.

## 5. Optional always-on service

For a foreground, loopback-only trial, keep using `stray serve`. To install the
macOS launchd supervisor so the service starts at login and restarts after a
crash:

```bash
stray restart --install
stray restart --status
```

The current supervised profile also enables token-gated access from the same
LAN. If you do not want a LAN listener, do not install this profile; use
`stray serve` without `--lan` instead.

Remove the supervisor before uninstalling Straydeck:

```bash
stray restart --uninstall
```

## 6. Optional native desktop preview

The one-line installer does not currently install a signed `.app` or a login
item. Contributors who want the global pet, island, Opt-1 work surface and
Opt-3 board can run the native shell from source on a Mac with a Rust toolchain.

First keep the normal service running, then use a second terminal:

```bash
cd ~/.claude-stray
stray serve
```

```bash
cd ~/.claude-stray/desktop
./dev/run-real.sh
```

`run-real.sh` builds the latest local Rust sources, connects to the existing
service on port 9876, and starts one Overlay plus one Board process. Keep its
terminal open. Restarting `serve.py` does not restart this desktop binary; rerun
`run-real.sh` after native-code changes. Development and native acceptance
details live in [desktop/README.md](../desktop/README.md).

## 7. Verify and recover

Use the read-only runtime audit first:

```bash
stray doctor
```

A healthy install reports no owner errors. For common first-run failures:

- `stray` is not found: open a new terminal, or run
  `~/.claude-stray/bin/stray serve` once;
- background analysis cannot run: open the configured Agent CLI and finish its
  login flow, then run `stray refresh`;
- a session is missing: run `stray diagnose` or `stray diagnose <SID>`;
- the embedded terminal is unavailable: install both `ttyd` and `tmux`;
- a supervised service is stale: run `stray restart`, then `stray doctor`.

More decision trees are in [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

## 8. Update or uninstall

Release-channel installs update to the latest tagged release with:

```bash
stray update
```

To remove hooks, commands and the skill while keeping source, cache and Agent
transcripts:

```bash
stray restart --uninstall  # only if you installed the supervisor
bash ~/.claude-stray/bin/uninstall.sh
```

The uninstall script explains the separate, destructive `--purge` option; it is
never implied by a normal uninstall.

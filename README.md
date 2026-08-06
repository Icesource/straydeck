<div align="center">

<img src="docs/assets/hero.gif" alt="Straydeck — a multi-agent attention cockpit that sorts sessions by who is waiting on you" width="840" />

### A multi-agent attention cockpit for parallel coding sessions

[![License](https://img.shields.io/badge/license-MIT-555?style=flat)](LICENSE)
[![Platform](https://img.shields.io/badge/macOS-555?style=flat&logo=apple)](#install)
[![CI](https://github.com/Icesource/straydeck/actions/workflows/ci.yml/badge.svg)](https://github.com/Icesource/straydeck/actions/workflows/ci.yml)
[![Agents](https://img.shields.io/badge/agents-Claude%20Code%20%7C%20Codex-555?style=flat)](#install)
[![Discord](https://img.shields.io/badge/Discord-join-5865F2?style=flat&logo=discord&logoColor=white)](https://discord.gg/RcfCabvy2K)

**Don't stray in a sea of agent sessions and context.**<br />
Straydeck puts them all on one board, sorted by who's waiting — every session summarized by AI.

[**Install**](#install) &nbsp;&bull;&nbsp; [How it works](#how-it-works) &nbsp;&bull;&nbsp; [Discord](https://discord.gg/RcfCabvy2K) &nbsp;&bull;&nbsp; [Changelog](CHANGELOG.md) &nbsp;&bull;&nbsp; [中文文档](docs/README.zh-CN.md)

</div>

## Install

```bash
git clone https://github.com/Icesource/straydeck.git ~/.claude-stray && bash ~/.claude-stray/install.sh
```

The installer builds, installs and opens `~/Applications/Straydeck.app`. From then on, open Straydeck from Applications or run `stray desktop`; the app owns its one local service. Straydeck has no separate account or cloud service, and your chosen Agent CLI must already be signed in. Transcripts and runtime state stay local, apart from AI requests for summaries/derived text and explicit provider lookups you trigger.

The installer is plain shell — no Agent runs during installation. It keeps the checkout in `~/.claude-stray/`, follows `main`, adds the app, `stray` CLI, Claude Code's `/stray` command, and the hooks that keep the board fresh. Read the script first if you like: [`install.sh`](install.sh).

> **Requirements:** **macOS**, Git, Python 3.9+, Rust, Node.js 20+, and at least one supported CLI — **[Claude Code](https://claude.com/code)** or **[OpenAI Codex](https://github.com/openai/codex)** — installed and logged in. Rust/Node are currently needed for the one-time local app build because a signed binary release is not published yet. **`tmux` and `ttyd`** drive the in-card terminal and sub-cards; if they're missing, the installer detects it and offers to install them for you.

On first launch, the desktop shows sync progress while Straydeck scans eligible sessions from the last 10 days; a few sessions usually take 30–120 seconds. Do not also start `stray serve`: the desktop Overlay is the service owner and its Board child is connect-only.

See [Getting started](docs/GETTING_STARTED.md) for the verified first-use flow, Codex-only behavior, desktop ownership, health checks and uninstall steps.

## What makes it different

- **It triages, it doesn't just list.** Sessions sort into attention bands in real time, off the supported Agent hooks. The one waiting on your decision moves to the top, with the question attached. No more digging through terminal windows.
- **AI keeps the progress for you.** Every session ends with an AI summary on its card — progress, tasks, blockers, next step. Close the terminal; the context is still there when you come back.
- **It collects what each task touched.** The MRs, PRs, issues, CRs, and release tickets a session produced are gathered onto its card with live status (open / merged / closed) — the whole footprint of a task in one place, no hunting.
- **You resume in place.** Open a session's own Claude or Codex terminal right inside its card — work from there or from your own terminal, whichever you like.
- **Split a task into sub-cards.** Lean parent/child agent collaboration: each sub-card runs in its own git worktree so they never step on each other, and merges back with one click when it's done.
- **Snooze what isn't now.** A card blocked on something external (a review, a freeze) can be parked — it leaves "Waiting on you", stops grabbing attention, and auto-wakes at the time you set.
- **And a black cat that recites poetry.** A little pixel cat naps in the corner; its speech bubble rotates AI tips — and the occasional line of verse. Personality is allowed.

*The more of our work runs as parallel agents, the more the bottleneck becomes attention, not code.*

## It's not an orchestrator

Two kinds of tools already live near this problem. Straydeck is neither — it sits above both.

| | **Agent View** (built-in) | **Orchestrators** ([Superset](https://github.com/superset-sh/superset), [Conductor](https://conductor.build), [Crystal](https://github.com/stravu/crystal), [Claude Squad](https://github.com/smtg-ai/claude-squad)) | **Straydeck** |
|---|---|---|---|
| What it does | watches agents inside one session | launches and runs swarms of agents | reads the sessions you already run |
| Where you work | in the session | inside it | your own terminal, or right inside a card |
| Across all sessions | — | a per-task list | attention bands + AI memory |
| Ecosystem | — | — | collects the MRs, issues, CRs, and releases each task touched |

Use an orchestrator to launch agents. Use Straydeck to stay on top of the ones you already have. They work fine side by side.

## How it works

Claude Code and Codex write local session histories in different formats. Straydeck's agent adapters normalize them into a small chain: **extract** (read new transcript bytes) → **summarize** (one AI pass: progress, tasks, resources, next step) → **classify** (lay out the board) → **serve** (the cockpit, with live status from hooks). Design notes are in [ARCHITECTURE.md](docs/ARCHITECTURE.md).

The first launch summarizes eligible sessions from your **last 10 days** into cards, with a live progress bar — usually a minute or two. Claude uses its cheap Haiku worker; Codex uses its configured low-reasoning worker. Subscription users consume plan quota, while Claude API-key users incur the corresponding API usage. After that only changed sessions are summarized and the board updates on its own.

<details>
<summary><b>Everyday use</b></summary>

Day to day, open the app from Applications or run:

```bash
stray desktop
```

That opens the global pet, island and native work surfaces while the desktop owns the local service. Inside Claude Code, `/stray` also renders the board right in chat.

The rest are occasional extras:

```bash
stray serve --lan          # also reach the board from other devices on your wifi
stray cost [month]         # cost breakdown
stray diagnose [SID]       # why a session isn't showing up
stray doctor               # inspect live serve/desktop/ttyd ownership
stray pause "reason"       # pause the background AI
stray resume               # resume it
stray weekly-report        # last week's recap
stray --help               # all flags
```
</details>

<details>
<summary><b>Use it from your phone or another computer</b></summary>

For temporary LAN mode, quit the desktop app first, then run `stray serve --lan`; this keeps one owner for the cache. The board becomes reachable from devices on the same wifi — your phone, an iPad, or another computer. Phones get a touch-friendly view at `/m`; open the printed `http://<your-mac>:9876/...` URL on a laptop for the full board.

From there you can see who's waiting on you, reply to a session, or start a sub-card — without going back to your Mac. It's token-gated and same-LAN only; it never tunnels out to the internet. Details in [docs/MULTI-DEVICE.md](docs/MULTI-DEVICE.md).
</details>

<details>
<summary><b>Costs</b></summary>

Cost is **very low**. Background work follows the configured Agent and only runs when a changed session ends or a scheduled derived task fires — never on every keystroke. Mechanical card assembly uses no AI.

- **Claude Pro/Max or a Codex account plan:** work consumes a small amount of the plan's quota rather than a separate Straydeck bill.
- **Claude API key:** it is real spend, but small. `stray cost` prints a live, itemized breakdown.

For reference, on API-key pricing:

| Job | When | API-key cost per run |
|---|---|---|
| Per-session summary | when that session changed | ~$0.04 |
| Card assembly / classify | after summaries change | $0 (mechanical) |
| Tips / next-step suggestions | scheduled or requested | ~$0.02–0.05 |
| Weekly report | Friday noon | $0.10–$0.50 |

Unchanged sessions are skipped. Claude worker calls have per-call ceilings; `stray cost` shows the actual local ledger.
</details>

<details>
<summary><b>Manual install &amp; troubleshooting</b></summary>

```bash
# manual install
git clone https://github.com/Icesource/straydeck.git ~/.claude-stray
cd ~/.claude-stray && bash bin/install.sh
bash bin/install-skill.sh    # optional: lets Claude Code answer "what am I working on?"
```

The normal top-level installer is preferred because it selects the release channel, installs the skill and offers optional dependencies. Full first-run details are in [Getting started](docs/GETTING_STARTED.md).

**Optional deps:** `ttyd` powers the embedded terminal (`brew install ttyd`); `tmux` is required for sub-cards (parallel git-worktree tasks) and keeps a terminal alive across a page refresh. Without them you can still browse every card.

**Troubleshooting.**
- *Board is empty or sync failed* — open the configured Claude/Codex CLI and complete login, then run `stray refresh`.
- *A card didn't update* — run `bash bin/install.sh` to reinstall the hooks.
- *A session is missing* — `stray diagnose <sid>` walks the pipeline and tells you which step dropped it.
- *Terminals reconnect periodically or behavior differs after a restart* —
  `stray doctor` lists every serve/desktop/ttyd owner, cache lease, loaded
  release and recent destructive lifecycle event. Use `--json` for the full
  machine-readable report.
- *In-card terminal goes black after a refresh* — install `tmux`.

More in [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

**Desktop app.** Rebuild and replace the locally built app after an update with `stray desktop install`. Native architecture and isolated acceptance details are in [Getting started](docs/GETTING_STARTED.md) and [desktop/README.md](desktop/README.md).

**Uninstall.** Quit Straydeck from the menu bar, then run `bash bin/uninstall.sh`; it removes the app, command, skill, and hook entries (and backs up your settings first). Your repo, cache, and transcripts stay. Add `--purge` to remove those too (it asks first).
</details>

## License

MIT — see [LICENSE](LICENSE). Built on top of Claude Code; not affiliated with Anthropic.

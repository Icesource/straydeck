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

Then run `stray --serve` and open `http://127.0.0.1:9876/`. No login. Nothing leaves your machine except the calls that write the summaries.

The installer is plain shell — Claude Code isn't involved. It clones into `~/.claude-stray/`, adds the `stray` CLI, the `/stray` command, and the hooks that keep the board fresh. Read it first if you like: [`install.sh`](install.sh).

> **Requirements:** **macOS**, and at least one supported CLI — **[Claude Code](https://claude.com/code)** or **[OpenAI Codex](https://github.com/openai/codex)** — installed and logged in. Also Python 3.9+ (already on macOS). **`tmux` and `ttyd`** drive the in-card terminal and sub-cards; if they're missing, the installer detects it and offers to install them for you.

## What makes it different

- **It triages, it doesn't just list.** Sessions sort into attention bands in real time, off Claude Code's own hooks. The one waiting on your decision moves to the top, with the question attached. No more digging through terminal windows.
- **AI keeps the progress for you.** Every session ends with an AI summary on its card — progress, tasks, blockers, next step. Close the terminal; the context is still there when you come back.
- **It collects what each task touched.** The MRs, PRs, issues, CRs, and release tickets a session produced are gathered onto its card with live status (open / merged / closed) — the whole footprint of a task in one place, no hunting.
- **You resume in place.** Open a session's terminal right inside its card with `claude --resume` — work from there or from your own terminal, whichever you like.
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

The first launch summarizes your **last 10 days** of sessions into cards, with a live progress bar — a minute or two. On a Pro/Max plan that's a small slice of your Haiku quota (no separate bill); on an API key it's roughly **$0.3–0.5** for a handful of sessions. After that it updates on its own as you finish sessions.

<details>
<summary><b>Everyday use</b></summary>

Day to day there's just one command:

```bash
stray --serve
```

That opens the board and keeps it fresh in the background as you finish sessions — that's all you need. Inside Claude Code, `/stray` also renders the board right in chat.

The rest are occasional extras:

```bash
stray --serve --lan        # also reach the board from other devices on your wifi
stray --cost [month]       # cost breakdown
stray --diagnose [SID]     # why a session isn't showing up
stray doctor               # inspect live serve/desktop/ttyd ownership
stray --pause "reason"     # pause / resume the background AI
stray --weekly-report      # last week's recap
stray --help               # all flags
```
</details>

<details>
<summary><b>Use it from your phone or another computer</b></summary>

`stray --serve --lan` makes the board reachable from any device on the same wifi — your phone, an iPad, or another computer. Phones get a touch-friendly view at `/m`; open the printed `http://<your-mac>:9876/...` URL on a laptop for the full board.

From there you can see who's waiting on you, reply to a session, or start a sub-card — without going back to your Mac. It's token-gated and same-LAN only; it never tunnels out to the internet. Details in [docs/MULTI-DEVICE.md](docs/MULTI-DEVICE.md).
</details>

<details>
<summary><b>Costs</b></summary>

Cost is **very low**. Everything runs on the cheap **Haiku-4.5** model, and only when a session ends or a scheduled task fires — never on every keystroke.

- **Pro/Max plan:** it's just a small slice of your subscription's Haiku quota — no separate bill, nothing to think about.
- **API key:** it's real spend, but small. `stray --cost` prints a live, itemized rate breakdown so you can see exactly what it costs and stay in control.

For reference, on API-key pricing:

| Job | When | API-key cost per run |
|---|---|---|
| Per-session summary | each session ends | ~$0.04 |
| Cross-session classify | about 5×/day in active use | ~$0.17 |
| Next-message suggestions | when you ask a card | ~$0.02 |
| Weekly report | Friday noon | $0.10–$0.50 |

There's a cooldown on classify, unchanged sessions are skipped, and every call stays under a daily budget cap.
</details>

<details>
<summary><b>Manual install &amp; troubleshooting</b></summary>

```bash
# manual install
git clone https://github.com/Icesource/straydeck.git ~/.claude-stray
cd ~/.claude-stray && bash bin/install.sh
bash bin/install-skill.sh    # optional: lets Claude Code answer "what am I working on?"
```

**Optional deps:** `ttyd` powers the embedded terminal (`brew install ttyd`); `tmux` is required for sub-cards (parallel git-worktree tasks) and keeps a terminal alive across a page refresh. Without them you can still browse every card.

**Troubleshooting.**
- *Board is empty or sync failed* — usually `claude` isn't logged in (try `claude -p hi`), then run `stray --refresh`.
- *A card didn't update* — run `bash bin/install.sh` to reinstall the hooks.
- *A session is missing* — `stray --diagnose <sid>` walks the pipeline and tells you which step dropped it.
- *Terminals reconnect periodically or behavior differs after a restart* —
  `stray doctor` lists every serve/desktop/ttyd owner, cache lease, loaded
  release and recent destructive lifecycle event. Use `--json` for the full
  machine-readable report.
- *In-card terminal goes black after a refresh* — install `tmux`.

More in [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

**Uninstall.** `bash bin/uninstall.sh` removes the command, the CLI, the skill, and the hook entries (it backs up your settings first). Your repo, cache, and transcripts stay. Add `--purge` to remove those too (it asks first).
</details>

## License

MIT — see [LICENSE](LICENSE). Built on top of Claude Code; not affiliated with Anthropic.

# claude-stray

**An attention cockpit for parallel Claude Code sessions.**

Run a bunch of Claude Code agents at once and it's easy to lose the thread of which one needs you. claude-stray puts them all on one board, sorted by who's waiting — so your attention doesn't go astray across a dozen sessions. (Yes, that's the name: a *stray* wanders off and gets lost — this is so you don't.)

*The more of our work runs as parallel agents, the more the bottleneck becomes attention, not code.*

![claude-stray — a board of Claude Code sessions; opening a card to its detail and resources, then resuming a session in an embedded terminal](docs/assets/hero.gif)

It reads the sessions you already run, has AI summarize each one, collects the MRs and issues they produce, and lets you jump back into any of them in an embedded terminal.

```bash
curl -fsSL https://raw.githubusercontent.com/Icesource/claude-stray/main/install.sh | bash
```

Then run `stray --serve` and open `http://127.0.0.1:9876/`. No login. Nothing leaves your machine except the calls that write the summaries.

[中文文档](docs/README.zh-CN.md) · [Architecture](docs/ARCHITECTURE.md) · [Roadmap](docs/ROADMAP.md) · [Changelog](CHANGELOG.md)

## What makes it different

- **It triages, it doesn't just list.** Sessions sort into attention bands in real time, off Claude Code's own hooks. The one waiting on your decision moves to the top, with the question attached. No more digging through terminal windows.
- **AI keeps the progress for you.** Every session ends with an AI summary on its card — progress, tasks, blockers, next step — plus the MRs, PRs, and issues it touched. Close the terminal; the context is still there when you come back.
- **You resume in place.** Open a session's terminal right inside its card with `claude --resume` — work from there or from your own terminal, whichever you like. Or split a task into sub-cards, each in its own git worktree, and merge them back when they're done.

## It's not an orchestrator

Two kinds of tools already live near this problem. claude-stray is neither — it sits above both.

| | **Agent View** (built-in) | **Orchestrators** ([Superset](https://github.com/superset-sh/superset), [Conductor](https://conductor.build), [Crystal](https://github.com/stravu/crystal), [Claude Squad](https://github.com/smtg-ai/claude-squad)) | **claude-stray** |
|---|---|---|---|
| What it does | watches agents inside one session | launches and runs swarms of agents | reads the sessions you already run |
| Where you work | in the session | inside it | your own terminal, or right inside a card |
| Across all sessions | — | a per-task list | attention bands + AI memory |
| Ecosystem | — | — | collects the MRs, issues, CRs, and releases each task touched |

Use an orchestrator to launch agents. Use claude-stray to stay on top of the ones you already have. They work fine side by side.

<details>
<summary><b>Install &amp; first run</b></summary>

The installer is plain shell — Claude Code isn't involved. It clones into `~/.claude-stray/`, adds the `/stray` command, the `stray` CLI, and the hooks that keep the board fresh. Read it first if you like: [`install.sh`](install.sh).

```bash
# manual install
git clone https://github.com/Icesource/claude-stray.git ~/.claude-stray
cd ~/.claude-stray && bash bin/install.sh
bash bin/install-skill.sh    # optional: lets Claude Code answer "what am I working on?"
```

**Requirements:** Python 3.9+, the `claude` CLI logged in (a Pro/Max plan works — no API key needed), macOS or Linux (Windows via WSL).

**Optional (for the in-card terminal and sub-cards):** `ttyd` powers the embedded terminal; `tmux` is required for sub-cards (parallel git-worktree tasks) and keeps a terminal alive across a page refresh. The installer detects what's missing and offers to install them for you. Without them you can still browse every card.

The first launch summarizes your **last 10 days** of sessions into cards, with a live progress bar — a minute or two. On a Pro/Max plan that's a small slice of your Haiku quota (no separate bill); on an API key it's roughly **$0.3–0.5** for a handful of sessions. No sessions in that window? The board says so and offers to look further back or start a task — no fake data. After that it updates on its own as you finish sessions.
</details>

<details>
<summary><b>Everyday use</b></summary>

```bash
stray --serve              # the dashboard (what you'll use)
stray --serve --lan        # also reachable from your phone on the same wifi, at /m
stray --cost [month]       # cost breakdown
stray --diagnose [SID]     # why a session isn't showing up
stray --pause "reason"     # pause / resume the background AI
stray --weekly-report      # last week's recap
stray --help               # all flags
```

Inside Claude Code, `/stray` renders the board in chat. The ⟳ button (top right) refreshes now.

**On your phone:** `stray --serve --lan` opens a mobile view at `/m` — check who's waiting on you, reply, or start a sub-card, from a phone or iPad on the same wifi. It's token-gated and same-LAN only (it never tunnels out). See [docs/MULTI-DEVICE.md](docs/MULTI-DEVICE.md).
</details>

<details>
<summary><b>Costs</b></summary>

It only runs the model when a session ends or a scheduled task fires — on Haiku-4.5, through your `claude` CLI. **On a Pro/Max plan that's your subscription's Haiku quota, not a separate bill; the prices below are the API-key equivalent.**

| Job | When | API-key cost per run |
|---|---|---|
| Per-session summary | each session ends | ~$0.04 |
| Cross-session classify | about 5×/day in active use | ~$0.17 |
| Next-message suggestions | when you ask a card | ~$0.02 |
| Weekly report | Friday noon | $0.10–$0.50 |

There's a cooldown on classify, unchanged sessions are skipped, and every call stays under a daily budget cap. Watch it live with `stray --cost`.
</details>

<details>
<summary><b>How it works · troubleshooting · uninstall</b></summary>

**Pipeline.** The sessions Claude Code writes to `~/.claude/projects/` run through a small chain: **extract** (read new transcript bytes) → **summarize** (one AI pass: progress, tasks, resources, next step) → **classify** (lay out the board) → **serve** (the cockpit, with live status from hooks). Design notes are in [ARCHITECTURE.md](docs/ARCHITECTURE.md).

**Troubleshooting.**
- *Board is empty or sync failed* — usually `claude` isn't logged in (try `claude -p hi`), then run `stray --refresh`.
- *A card didn't update* — run `bash bin/install.sh` to reinstall the hooks.
- *A session is missing* — `stray --diagnose <sid>` walks the pipeline and tells you which step dropped it.
- *In-card terminal goes black after a refresh* — install `tmux`.

There's more in [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

**Uninstall.** `bash bin/uninstall.sh` removes the command, the CLI, the skill, and the hook entries (it backs up your settings first). Your repo, cache, and transcripts stay. Add `--purge` to remove those too (it asks first).
</details>

## License

MIT — see [LICENSE](LICENSE). Built on top of Claude Code; not affiliated with Anthropic.

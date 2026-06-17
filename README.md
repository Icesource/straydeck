# claude-stray

**An attention cockpit for parallel Claude Code sessions.**
Ten agents running. Which one's waiting on *you*? Don't let your work — or your focus — stray.

![claude-stray — a triage board of Claude Code sessions, opening a card to its detail and resources, then resuming a session in an embedded terminal](docs/assets/hero.gif)

claude-stray reads the Claude Code sessions you already run and lays them out as a live board, ranked by what needs your attention — **waiting on you → running → idle → done**. AI keeps a running summary of each, collects the MRs and issues it touched, and lets you drop back into any session in an embedded terminal. One glance, and you know where to look.

```bash
curl -fsSL https://raw.githubusercontent.com/Icesource/claude-stray/main/install.sh | bash
```

Then `stray --serve` → `http://127.0.0.1:9876/`. No login. Nothing leaves your machine except the summary calls to Anthropic.

[中文文档](docs/README.zh-CN.md) · [Architecture](docs/ARCHITECTURE.md) · [Roadmap](docs/ROADMAP.md) · [Changelog](CHANGELOG.md)

## Why it's different

- **Triage, not a to-do list.** Every session sorts into attention bands in real time, off Claude Code's own hooks. The one stuck on *your* decision floats to the top with the actual question attached. You stop hunting for "wait, which window was that?"
- **Memory, per session.** Each card carries a live AI summary — progress, tasks, blockers, next step — plus every MR / PR / issue it touched. Close the terminal; the context doesn't evaporate.
- **Resume in place.** Open any session's terminal right inside its card (`claude --resume`, no new window). Or fan a task into parallel **sub-cards** — each in its own git worktree — and merge them back with one click.

## Not an orchestrator

Two things already live near this problem. claude-stray is neither — it's the layer *above* them.

| | **Agent View** (built-in) | **Orchestrators** ([Superset](https://github.com/superset-sh/superset), [Conductor](https://conductor.build), [Crystal](https://github.com/stravu/crystal), [Claude Squad](https://github.com/smtg-ai/claude-squad)) | **claude-stray** |
|---|---|---|---|
| What it does | watches agents *inside one* session | *launches & runs* swarms of agents | *reads* the sessions you already run |
| You work… | in the session | inside it | in your own terminals, as usual |
| Across all sessions | — | per-task list | **attention bands + AI memory** |
| Ecosystem | — | — | **auto-collects MR / issue / CR / release** |

Run an orchestrator to *launch* agents. Run claude-stray to keep your head straight across the ones you *already* have — they coexist fine.

<details>
<summary><b>Install & first run</b></summary>

The installer is plain shell — Claude Code isn't involved. It clones into `~/.claude-stray/`, adds the `/stray` slash command, the `stray` CLI, and the hooks that keep the board fresh. Read it first if you like: [`install.sh`](install.sh).

```bash
# manual / fully transparent
git clone https://github.com/Icesource/claude-stray.git ~/.claude-stray
cd ~/.claude-stray && bash bin/install.sh
bash bin/install-skill.sh    # optional: let Claude Code answer "what am I working on?"
```

**Requirements:** Python 3.9+, the `claude` CLI logged in (a Pro/Max plan is fine — no API key), macOS or Linux (Windows via WSL).
**Optional:** `ttyd` for the in-card terminal (`brew install ttyd`), `tmux` so it survives a page refresh. Without them you can still browse every card.

**First launch** kicks a one-time background sync of your recent sessions (~1–2 min, a little Haiku — roughly **$0.3–0.5** for a handful; more if you have lots of history). No sessions yet? The board shows sample cards so you can see the shape of it. After that it's automatic: every session you finish updates its card.
</details>

<details>
<summary><b>Everyday use</b></summary>

```bash
stray --serve              # the dashboard (the usual)
stray --serve --lan        # also reachable from your phone on the same wifi → /m
stray --backfill           # summarize ALL history, not just the last 48h
stray --cost [month]       # cost breakdown
stray --diagnose [SID]     # "why doesn't session X show up?"
stray --pause "reason"     # pause / resume the background AI
stray --weekly-report      # last week's recap
stray --help               # full flag list
```

Inside Claude Code, `/stray` renders the board in chat. The ⟳ button (top-right) is the everyday "refresh now".

**On your phone:** `stray --serve --lan` opens a mobile triage view at `/m` — glance at who's waiting on you, reply, or spawn a sub-card, from a phone/iPad on the same wifi. Token-gated, same-LAN only (never tunnels). Details: [docs/MULTI-DEVICE.md](docs/MULTI-DEVICE.md).
</details>

<details>
<summary><b>Costs</b></summary>

Lazy by design — it only calls the API when a session ends or a scheduler tick fires. Typical on Haiku-4.5:

| Job | When | Cost / run |
|---|---|---|
| Per-session summary | each session ends | ~$0.04 |
| Cross-session classify | ~5×/day, active use | ~$0.17 |
| Next-message suggestions | when you ask a card | ~$0.02 |
| Weekly report | Fri noon | $0.10–$0.50 |

Guards: a classify cooldown, unchanged sessions skipped, a daily budget cap. Watch live with `stray --cost`.
</details>

<details>
<summary><b>How it works · troubleshooting · uninstall</b></summary>

**Pipeline.** Sessions Claude Code writes to `~/.claude/projects/` flow through a small lazy chain: **extract** (new transcript bytes) → **summarize** (one AI pass → progress, tasks, resources, next step) → **classify** (lay out the board) → **serve** (the cockpit + live status via hooks). Design notes: [ARCHITECTURE.md](docs/ARCHITECTURE.md).

**Troubleshooting.**
- *Board empty / sync failed* — usually `claude` isn't logged in (`claude -p hi`), then `stray --refresh`.
- *A card didn't update* — `bash bin/install.sh` reinstalls the hooks safely.
- *Session missing* — `stray --diagnose <sid>` walks the pipeline and says which step dropped it.
- *In-card terminal black on refresh* — `brew install tmux`.

More in [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

**Uninstall.** `bash bin/uninstall.sh` removes the command, CLI, skill, and hook entries (settings backed up first); your repo, cache, and transcripts stay. `--purge` wipes those too (y/N gated).
</details>

## License

MIT — see [LICENSE](LICENSE). Built on top of Claude Code; not affiliated with Anthropic.

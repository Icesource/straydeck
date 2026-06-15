# DD-037: Milestone-bounded autonomy (front-load the spec, let CC run)

**Status**: Accepted (design) — converged after review; v1 scope below.
The watchdog / auto-continue approach is **Rejected on review** (§Rejected).
**Author**: Claude (with user)
**Date**: 2026-06-15
**Predecessors**: DD-020 (attention model + `/api/suggest`), DD-022 (worktree
first-class), DD-005 (lifecycle / pause), DD-013/DD-020 (`_guard_done_status`)

## Problem

The cockpit reframe (DD-015) raised *concurrency*: many cards, honestly
surfaced and ranked by attention. It worked — and exposed the next problem,
in the user's words (2026-06-12): **"并发高了人反而更累。"**呈现本身不减负。

We chased the wrong lever first (this whole design session is the record). The
chain, kept because it's institutional memory:

1. *Decisions are slow* → AI pre-digests the decision (options + recommendation)
   onto the card. **Rejected**: Claude Code already lists options and marks a
   recommendation in-conversation; re-framing only helps "在正常对话的时候".
2. *The framing is trapped in a terminal you're not watching* → surface it
   across sessions. **Rejected**: picking among options isn't what tires the user.
3. The real diagnosis (user, verbatim): *"累的不是在一些选项里面选，单纯就是
   在不同的会话间并行推进更累……更根本的原因可能是……交互的频率……主卡子卡
   平均 10-20 分钟肯定就要去交互一次……claudecode 大部分单一执行的任务时长
   都不长。"*

So the fatigue is **interaction frequency under concurrency**. CC's single
executions are short → it returns to the human every 10–20 min. With N
concurrent cards those returns stack into a relentless drumbeat. Batching the
returns at a self-chosen moment doesn't save the user — same volume.

### The lever (user, verbatim)

> 加一个里程碑机制……最开始就应该定下来最终的目标或者多个里程碑……类似于
> grill 时确认好这个里程碑的每个细节，这样人的精力可以集中在制定里程碑的
> 那一波对话中，制定完成后，claudecode 可以自行长时间运行直到完成这个里程碑。

Front-load the human's energy into **one concentrated grill wave** (a large,
clear milestone with checkable done-criteria), then let the session **run long**
toward it without the 10–20 min pulls.

## The key decision: autonomy lives in Claude Code, not in stray

The labs have done *half* of "run to a milestone" — plan mode, autonomous loops.
The reason it isn't a reliable default is **drift**, **premature-done**, and
**no verification anchor**. The user's grill-front-loading attacks the last one
(forces checkable done-criteria up front) — the genuine contribution.

The tempting fix for drift/premature-done was a stray-side **watchdog** that, at
each stop, judges the session against the milestone and auto-injects "继续".
**That is rejected** — it rebuilds an agent supervisor, which the project
constitution forbids (§Rejected has the full reasoning and the red lines).

The constitution-respecting placement: **the autonomy, and its own safeguards,
live inside Claude Code** (the execution tool we reuse, never reimplement). A
milestone-grade standing instruction makes CC run long *on its own turn* and
self-police drift/done. stray's only jobs are the two it already owns:
**front-load (handoff prep)** and **triage the return (attention allocation)**.

```
   stray: grill → milestone        CC: runs long on its own,          stray: existing
   → write standing mandate   ──▶  self-verifies done-criteria,  ──▶  Layer-1 + bands
   into the session's memory       stops only at a real fork           triage the return
   (handoff prep)                  or when done (execution)            (attention alloc) → 你掌舵
```

## Goals / non-goals

**Goals**
- Cut how often a card pulls the human, by letting it run long toward a
  pre-agreed milestone — the run happening *inside CC*.
- Concentrate the human's energy into the milestone-definition wave.
- Make the standing mandate survive a long session (i.e. survive compaction).

**Non-goals**
- No stray-side watchdog, supervisor loop, or auto-continue (§Rejected).
- No new agent runtime. Execution + its safeguards stay in CC.
- v1 does not cover main cards (no isolated worktree → no per-card memory home).

## Proposal

### 1. The milestone object

Authored in a grill wave (human + CC, like this design session), stored at
`cache/milestones/<sid>.json` (new), keyed by the card's session id:

```json
{
  "sid": "…",
  "goal": "把外部资源呈现接上注意力分带，pending→merged 实时翻转",
  "done_criteria": [
    "bin/test 全绿",
    "驾驶舱卡上 merged 状态能自动从 pending 翻过来",
    "DD-035 标 Implemented + commit sha"
  ],
  "out_of_scope": ["不动历史脱敏", "不碰双表退役"],
  "set_at": "2026-06-15T…Z",
  "state": "running"           // running | reached | abandoned
}
```

`done_criteria` must be phrased so they're *checkable* (tests green, file
exists, behavior X). The grill rejects vague criteria. This is what lets CC
self-verify "done" honestly instead of guessing — the anti-premature-done lever.
v1 only accepts delivery-type tasks that *can* state checkable criteria;
open-ended investigation is explicitly out (its "done" is fuzzy).

### 2. The standing mandate — where it lives (the load-bearing choice)

The mandate must (a) re-fire every turn and (b) **survive context compaction**
(a long run *will* compact). Per the Claude Code memory capability map
(confirmed 2026-06-15):

- Subdirectory `CLAUDE.md`, `.claude/rules/`, `MEMORY.md` — **disqualified**:
  either not re-injected after compaction, or repo-shared (can't scope to one
  card), or built for "learnings" not standing orders.
- **Claude Code has no session-scoped memory.** The only home that both survives
  compaction (re-read from disk) *and* scopes to a single card is a **root-level
  file in that card's own git worktree** (DD-022: one card = one worktree).

→ **Write the mandate to `<worktree>/CLAUDE.local.md`** (root-level → re-injected
after compaction; per-worktree → effectively session-scoped; `.local.md` is
gitignored → no VCS pollution). A delimited, stray-owned block:

```markdown
<!-- stray:milestone:start -->
## 里程碑(stray 托管 · 勿手改)

**目标**:<goal>
**done 标准(全部满足才算完成)**:
- [ ] <criterion 1>
- …
**范围外**:<out_of_scope …>

自主授权:朝这个里程碑持续推进,不要每跑一小步就停下来确认。
宣布完成前,逐条核验 done 标准并给出证据;任一条没法证明就别说做完了。
撞上里程碑范围外的决定、或真卡住了,**停下来把问题交出来,不要自己猜**。
<!-- stray:milestone:end -->
```

The drift / premature-done safeguards live *here*, as CC's own self-discipline —
not as a stray watchdog.

**Lifecycle (critical — worktrees get reused):** stray writes this block when the
milestone is set and **removes it on `reached`/`abandoned`**, so a later session
reusing the worktree never inherits a stale mandate. Block is delimited so
writing/clearing never touches the user's own `CLAUDE.local.md` content.

### 3. CC runs long — execution, unchanged tool

With the mandate in context every turn, CC's own agentic turn runs far and
self-polices. No stray involvement during the run. (Pre-pulling a live holder at
`stray spawn` so a sub-card *starts* running without the user opening its
terminal is a nice-to-have, deferred — not required for v1.)

### 4. Triage on return — existing machinery, lightly milestone-aware

When CC stops, **the existing Layer-1 + attention bands already triage it**
(progress summary, `needs_you`/`done_unread`). No new watchdog. v1 only *adds
display*: show the milestone goal + done-criteria checklist on the card so the
return reads against the contract. The "real fork" return is exactly where
DD-020's option/recommendation framing earns its keep — for the few that reach
the human.

### 5. Setting / clearing a milestone

`bin/_milestone.py` (new) with `set` / `show` / `clear` (and `reached`):
- `set` reads a milestone JSON (authored in the grill), writes
  `cache/milestones/<sid>.json` + the worktree `CLAUDE.local.md` block.
- `clear` / `reached` removes the block, updates `state`.
- Exposed via the `stray` CLI (`stray milestone …`); a future grill skill calls
  the same entry point. v1 = CLI; no automation.

## Changes by component

| File | Change |
|---|---|
| `docs/design/DD-037-*.md` | this doc |
| `cache/milestones/<sid>.json` (new) | the milestone contract |
| `bin/_milestone.py` (new) | store + worktree `CLAUDE.local.md` block write/clear; lifecycle; tests |
| `bin/stray` | `stray milestone set/show/clear/reached` subcommand |
| `bin/_assemble.py` or `bin/serve.py` | surface milestone (goal + criteria + state) into `dashboard.json` / `/api/data` |
| `bin/cockpit.html` | render milestone goal + done-criteria checklist on the card |
| `bin/_worktree.py` (reuse) | resolve a sid → its worktree path for the block write |

## Migration

Purely additive. A card with no `cache/milestones/<sid>.json` behaves exactly as
today. Opt-in per card by setting a milestone. No change to existing files.

## Cost / risk

**The accepted tradeoff (eyes open):** dropping the watchdog drops the *external*
backstop for drift / premature-done. Today the 10–20 min cadence *is* a
high-frequency human checkpoint; lengthening the run means a drifting or
falsely-"done" session can go further before the human sees it. The backstop now
lives entirely in (a) the mandate's self-discipline inside CC and (b) the human's
eventual review via the existing bands. This is the *right place* per the
constitution (execution + its safety net belong to CC), but the floor on a long
run is genuinely lower than today. Mitigated by: v1 = delivery-type only, with
checkable done-criteria (premature-done is easiest to catch by eye there), and
the mandate's explicit "verify each criterion before declaring done" +
"stop on out-of-scope".

Other: minimal new AI cost (no watchdog passes). Main risk is a *bad milestone*
in → a long run wandering; the grill's checkable-criteria gate degrades that
gracefully back toward today's behavior (CC stops more, not runaway).

## Rejected on review: the watchdog / auto-continue

The first design (commit 61bd5c1) had stray run a **watchdog**: at each stop, an
Opus pass judges on_track / fork / blocked / reached and **auto-injects "继续"**
via `/api/send` to advance the session, escalating to the human only on a real
fork. The parent card flagged it against the project constitution, and the flag
is correct. Measured against the actual ruler (project CLAUDE.md / product
philosophy memory):

> **命题**:triage + handoff 层,**不是又一个 Agent**。
> **范围边界**:**不重做 agent 运行时 / AI-coding 执行**,跑工具一律复用 CC CLI。
> **走岔信号**:任何把 stray 推向「完整 AICoding Agent」的功能 —— 先问
> 「**这是帮人分配注意力,还是在重造 agent?**」,后者不做。
> **single-driver**(硬不变量):一条会话任一时刻只能有一个活进程;活着→
> 只许 focus/注入(`/api/send` 进已有进程),不许再 resume。

- **single-driver** — passes *technically*: `/api/send` injects into the existing
  process, no second `claude`. Injection itself is explicitly allowed.
- **不重做 agent 运行时 / 重造 agent? (decisive)** — **fails.** The loop
  *watch output → Opus decides → auto-inject 继续 → repeat* is the core loop of
  an agent supervisor. Execution reused CC, but the *supervision loop* is net-new
  agent-runtime machinery. The mandated question answers itself: auto-continue is
  **重造 supervisor**. So: 不做.

The distinction that matters: `/api/send` is sanctioned for **human-initiated
handoff** (建议下一句 = human clicks to inject). Wrapping it in a
**machine-decides, looping** shell is what crosses — not the injection, the
*loop + machine decision*. The watchdog-as-**classifier** (judge state, rank &
frame for the human, never drive) would be in-bounds — it's literally the stated
differentiation — but once CC self-polices via the mandate, even that is
redundant for v1. Deferred; revisit only if real use shows the mandate's
self-discipline is insufficient and a *non-driving* classifier would help.

## Alternatives considered

- **Decision pre-digestion on the card / ambient next-sentence (DD-020 #2 /
  DD-023)** — optimize *re-entry* into a session; don't touch interaction
  frequency. DD-020 framing retained only for the "real fork" return.
- **Batch triage queue** — clusters returns at a self-chosen moment; user said it
  still doesn't save them (same volume). Out.
- **Load-awareness / park nudges** — a different fatigue axis (standing WIP);
  deferrable follow-on.

# DD-037: Milestone-bounded autonomy (Layer-1 as checkpoint watchdog)

**Status**: Proposed — design-stage (crux unproven; see §Cost / risk)
**Author**: Claude (with user)
**Date**: 2026-06-15
**Predecessors**: DD-020 (attention model + `/api/suggest`), DD-023 (ambient
next-sentence), DD-007 (agent auto-runner — idea-stage), DD-013/DD-020
(`_guard_done_status`), DD-005 (lifecycle / pause)

## Problem

The cockpit reframe (DD-015) raised *concurrency*: many cards, honestly
surfaced and ranked by attention. It worked — and exposed the next problem,
in the user's words (2026-06-12): **"并发高了人反而更累。"**呈现本身不减负。

We spent this design session chasing the wrong lever first. The chain:

1. First hypothesis — *decisions are slow*: a `needs_you` card costs 5 min to
   re-enter the terminal and rebuild context before you can answer. Fix: AI
   pre-digests the decision (question + options + recommendation) onto the card
   so you rubber-stamp in 5s.
   **User rejected it**: Claude Code *already* lists options and marks a
   recommendation in-conversation. Re-framing them adds little; it only helps
   "在正常对话的时候".

2. Refined — *the framing is trapped in a terminal you're not watching*: under
   concurrency the choice CC already made sits unseen in a background card.
   **User rejected the premise**: picking among options isn't what tires them.

3. The real diagnosis (user, verbatim): *"累的不是在一些选项里面选，单纯就是
   在不同的会话间并行推进更累……更根本的原因可能是……交互的频率……主卡子卡
   平均 10-20 分钟肯定就要去交互一次……claudecode 大部分单一执行的任务时长
   都不长。"*

So the fatigue is **interaction frequency under concurrency**, not decision
difficulty. CC's single executions are short → it returns to the human every
10–20 min. With N concurrent cards, those returns stack into a relentless
drumbeat of context-switches. Batching the returns at a self-chosen moment (the
triage idea) doesn't save the user either — it still processes the same volume.

### The user's lever (verbatim)

> 我觉得是不是可以加一个里程碑机制，当我们考虑去做一个需求……最开始就应该
> 定下来最终的目标或者多个里程碑……类似于 grill 时确认好这个里程碑的每个
> 细节，这样人的精力可以集中在制定里程碑的那一波对话中，制定完成后，
> claudecode 可以自行长时间运行直到完成这个里程碑。

Front-load the human's energy into **one concentrated wave** (a grill-style
milestone definition), then let CC run **long** toward that milestone without
the 10–20 min pulls. This attacks both fatigue sources the user picked: raw
*count* of interactions and being *yanked* between contexts.

The user's own skepticism (and it's correct): *"我感觉我这个想法也比较抽象……
因为我认为真能这么好做，claude、codex 不应该早做了么。"*

## Why the labs haven't "just done this"

They've done *half*: plan mode, autonomous loops, "keep going until done"
prompting. The reason "set a milestone, run for hours" isn't a reliable default
is three concrete, unsolved problems:

1. **Drift.** The longer an agent runs without a human checkpoint, the more
   wrong assumptions compound. The current 10–20 min cadence *is* the
   anti-drift mechanism — high-frequency human checkpoints. Lengthening the
   interval requires *something else* to play checkpoint.
2. **Premature "done".** Agents declare completion early. stray already fights
   this mechanically: `summarize._guard_done_status` downgrades `done→active`
   when `下一步` is non-empty. "Run until the milestone is met" makes *who
   judges "met", and how reliably* the whole ballgame.
3. **No verification anchor.** "Run to done" is really "run until it *thinks*
   it's done" unless the milestone carries machine-checkable done-criteria.

**The user's grill-front-loading directly attacks #3's hardest part** — forcing
the done-criteria to be specified crisply *before* the run. That's the genuine
contribution. But it does not, by itself, solve drift (#1) or premature-done
(#2). Those need a checkpoint that substitutes for the human.

## stray's position — what it should NOT and SHOULD build

**Should not:** out-engineer Anthropic on autonomous agent *runtime*. That's not
a fight stray can win.

**Should:** stray already owns the thing that can play the substitute
checkpoint — **the per-session Layer-1 watcher** (`summarize.py`), which already
looks at every session each time it stops. Promote it from *narrator* to
**milestone watchdog**: at each stop, instead of pulling the human, judge the
session against a stored milestone contract and only escalate when it must.

The key insight that makes the judgment tractable: **the milestone is a
yardstick.** Today Layer-1 must answer the open-ended, unreliable question *"does
this stop deserve the human?"* With a milestone + done-criteria on the card, it
answers the bounded, verifiable question *"does the current state match this
written contract?"* — far more reliable. The yardstick is what the user grilled
into existence.

## Goals / non-goals

**Goals**
- Cut the *frequency* at which a card pulls the human, by letting it run toward
  a pre-agreed milestone with an AI checkpoint absorbing the trivial stops.
- Concentrate the human's energy into the milestone-definition wave (grill).
- Escalate to the human only on: genuine un-pre-decided fork, real blocker,
  suspected drift, or milestone reached (for verification).
- Reuse existing machinery (Layer-1, live-hook, `/api/send`, cost alarm).

**Non-goals**
- A general autonomous-agent framework. This is milestone-scoped only.
- Auto-continuing cards that have *no* milestone (those behave exactly as today).
- Replacing human verification at milestone completion (that stays).
- Multi-milestone planning/scheduling UI in v1 (a card has 1 active milestone).

## Proposal

### 1. The milestone object (first-class, on the card)

Produced by a grill-style wave up front (the `grill-me` skill already exists),
stored per-card. A milestone is deliberately *large and clear*, with **at least
one machine-checkable done-criterion** — that criterion is what makes the
watchdog honest.

Storage: `cache/milestones/<sid>.json` (new), keyed by the card's session id
(card = session, per the identity model). Shape:

```json
{
  "sid": "…",
  "goal": "把外部资源呈现接上注意力分带，pending→merged 实时翻转",
  "done_criteria": [
    "bin/test 全绿",
    "驾驶舱卡上能看到 merged 状态自动从 pending 翻过来",
    "DD-035 标 Implemented + commit sha"
  ],
  "out_of_scope": ["不动历史脱敏", "不碰双表退役"],
  "decided_at": "2026-06-15T…Z",
  "auto_continue_cap": 4,
  "budget_usd": 2.0,
  "state": "running",            // running | escalated | reached | abandoned
  "continues_used": 0,
  "drift_streak": 0
}
```

`done_criteria` MUST be phrased so an observer can check them against the
transcript/repo — "tests green", "file X exists", "behavior Y". Vague criteria
("做得好") are rejected during grill (the grill prompt enforces this).

### 2. The watchdog loop (the heart)

The live-hook already fires on every session stop (`live-state.py`: `Stop` →
`done_unread`/idle, `Notification` → `needs_you`). Today that just sets a band.
New: when a session **with an active milestone** stops, run a **watchdog pass**
(an extension of Layer-1) that classifies the stop into exactly one verdict:

```
            session stops (live-hook)
                     │
            has active milestone? ──no──▶ behave as today (DD-020 bands)
                     │ yes
            watchdog pass (Layer-1 + milestone + done_criteria + tail)
                     │
   ┌─────────┬───────┴────────┬──────────────┐
on_track    fork            blocked        reached
   │         │                 │              │
auto-send   escalate         escalate      mark reached,
"继续:朝     needs_you       needs_you      escalate for
里程碑X     (DD-020 #2       (real          human
推进"        decision        blocker)       verification
via         framing lives
/api/send   HERE, only for
            the real forks)
```

- **on_track** — the stop is a turn boundary / small uncertainty the milestone
  already answers. stray auto-sends a continue message via `/api/send`. The
  human is never pulled. `continues_used += 1`.
- **fork** — a real decision the milestone did *not* pre-decide. Escalate to
  `needs_you`. *This* is where DD-020's decision-framing (question + options +
  recommendation) earns its keep — but now only for the small fraction that
  genuinely reaches the human.
- **blocked** — external blocker (needs a credential, a human action, a failing
  thing it can't fix). Escalate.
- **reached** — current state satisfies `done_criteria` (checked, not guessed).
  Set `state=reached`, escalate for human verification. Reuses/extends the
  `_guard_done_status` discipline: don't trust a bare "done" — verify against
  criteria.

### 3. Guard rails (non-negotiable — this is unattended spend + action)

- **auto_continue_cap** — hard ceiling on consecutive auto-continues per
  milestone (default 4). Hit it → escalate ("我已自动续跑 N 段,你来看一眼").
- **budget_usd** — per-milestone spend cap, enforced via the existing
  `_cost_alarm` / `_cost_log` path. Hit it → escalate + pause.
- **drift sentinel** — `drift_streak`: if M consecutive watchdog passes judge
  "no measurable progress toward any done-criterion", escalate ("可能跑偏了").
- **conservative default** — when the watchdog is *unsure*, it escalates. A
  false "on_track" (auto-continuing when it should've asked) is the expensive
  error; bias hard against it.
- **respects DD-005 pause** — global pause stops all watchdog auto-sends.
- **single-driver** — auto-continue only injects into a session with no live
  human-held pane conflict (reuse the `/api/send` focus-pane-id check from
  DD-020). The user runs `--dangerously-skip-permissions`, so an auto-continue
  *will* execute tools unattended — the caps above are the only brake.

### 4. Cockpit surface

The card's unit of attention becomes the milestone, not the ping:
- A milestone bar: `里程碑: 2/3 标准达成 · on-track · 已自动续跑 2/4`.
- The card stays *calm* (no `needs_you`) while the watchdog is auto-continuing —
  that calm IS the deliverable. It rises to `needs_you` only on fork / blocked /
  drift / reached.
- Reached → a `done_unread`-style "等你验收里程碑" with the done-criteria
  checklist shown checked.

## Changes by component

| File | Change |
|---|---|
| `docs/design/DD-037-*.md` | this doc |
| `bin/grill-milestone` (new) or grill-me integration | the front-loading wave → writes `cache/milestones/<sid>.json`; enforces checkable `done_criteria` |
| `cache/milestones/<sid>.json` (new) | the milestone contract |
| `prompts/watchdog-pass.md` (new) | the classify-the-stop prompt (on_track/fork/blocked/reached + evidence) |
| `bin/summarize.py` or `bin/watchdog.py` (new) | watchdog pass; reuses Layer-1 input build; conservative-escalate default |
| `bin/live-hook.sh` / `bin/live-state.py` | on stop, if active milestone → trigger watchdog instead of plain band-set |
| `bin/serve.py` | `/api/send` auto-continue path (cap/budget/pause/single-driver checks); expose milestone state in `/api/data` |
| `bin/_cost_alarm.py` / `_cost_log.py` | per-milestone budget enforcement |
| `bin/cockpit.html` | milestone bar; calm-while-auto; reached→verify; fork→DD-020 decision framing |

## Migration

Purely additive. Cards without `cache/milestones/<sid>.json` behave exactly as
today (DD-020 bands, no auto-continue). No schema change to existing files.
Opt-in per card by defining a milestone.

## Cost / risk

**The single crux: can Layer-1 reliably classify a stop as
on_track / fork / blocked / reached against a milestone?** Everything rests on
this. If accurate → it's stray's killer feature (an AI checkpoint substituting
for the human, letting CC run long safely). If inaccurate → auto-continue drags
the user into rework that is *worse* than the current drumbeat. The user's
skepticism is well-placed.

**De-risk before building the auto-send (decided next step is this DD; the
*implementation* should still start here):** run the watchdog in
**observe-only** mode first — on each stop it classifies + logs its verdict but
**does not** auto-send; the human keeps driving normally. After a day or two on
real cards, compare: of the stops it called "on_track", how many were truly safe
to continue vs. should-have-asked? That measures watchdog accuracy at zero
autonomy risk. Wire `/api/send` only once the false-"on_track" rate is low.

Other risks:
- **Cost** — long unattended runs. Mitigated by per-milestone `budget_usd` +
  existing cost alarm. Each watchdog pass is itself a Haiku call (~summarize
  cost) on every stop — bounded by stop frequency; cap passes per milestone.
- **Premature reached** — extend `_guard_done_status`: never accept "reached"
  unless each done-criterion has cited evidence.
- **Drift into wrong work unattended** — `drift_streak` sentinel + conservative
  escalate + low default `auto_continue_cap`.
- **Bad milestone in = bad autonomy out** — grill enforces checkable criteria;
  garbage criteria → watchdog escalates often (degrades gracefully to today's
  behavior, not to runaway).

## Alternatives considered

- **Decision pre-digestion on the card (DD-020 #2 extended)** — rejected as the
  *primary* lever: CC already frames decisions; re-framing helps only
  in-conversation and doesn't touch interaction frequency. *Retained* as the
  presentation for the fork verdict only.
- **Ambient next-sentence (DD-023)** — same family ("AI pre-frames your reply"),
  but it optimizes re-entry into a session you're already looking at; it doesn't
  reduce how often sessions pull you. Complementary, not the lever.
- **Batch triage queue** — clusters the returns at a self-chosen moment; the
  user explicitly said this still doesn't save them, because it processes the
  same volume. Out.
- **Load-awareness / park nudges** — addresses fatigue source #3 (standing WIP),
  a different axis; deferrable, possibly a small follow-on.
- **Blind auto-continue (no milestone)** — "just auto-reply 继续 to trivial
  stops" — rejected: with no yardstick the on_track/needs-human judgment is the
  unreliable open-ended one, and unattended `skip-permissions` runs with no
  target are how you get expensive drift. The milestone is what makes
  auto-continue safe enough to attempt.

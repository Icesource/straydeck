# Architecture

中文版（更详细）：[zh-CN/ARCHITECTURE.md](zh-CN/ARCHITECTURE.md)

After reading this doc you should be able to:
- Explain the tool's working principle in 30 seconds
- Locate the writer and readers of any cache file
- Trace a real user action down to the code path
- Know where to add a feature or fix a bug

> Last refreshed for the 3-layer content pipeline plus the SQLite runtime
> control plane. [DD-059](design/DD-059-card-and-agent-lifecycle.md) is the sole target
> model for Card identity and lifecycle. The per-session assembly paths named
> below describe legacy implementation debt, not an alternative design.
> Earlier single-script orchestration
> (`refresh.sh` + `aggregate.py`) was retired in `2ae5071`.

---

## 1. 30-second overview

Reads Claude Code's `~/.claude/projects/**/*.jsonl` and Codex's
date-sharded `$CODEX_HOME/sessions/**/*.jsonl` as independent local history
sources, runs **one Agent-backed step** (per-session summarize) plus a legacy
**mechanical assembly step** (currently one derived row per session, zero AI) and
persists the result to `cache/dashboard.json`.
The primary surface is the **attention cockpit** (`bin/cockpit.html`,
served at `/`): a live web dashboard that bands the work by attention
state — **needs-you → running → idle → done** — driven by real-time
telemetry from Claude Code or Codex hooks, with a per-card **embedded ttyd
terminal** to resume the session in place. (`/classic` keeps the older
card grid; `stray` with no args prints an ANSI tree.) Triggered
automatically by Agent lifecycle hooks. Derived AI
features (tips, weekly report, next-step suggestions) are scheduled by
`stray --serve`'s in-process scheduler — they only run while the
dashboard server is up, per DD-005's lazy-refresh principle.

```mermaid
flowchart LR
    A["~/.claude/projects/<br/>**/*.jsonl"] --> L0["Layer 0:<br/>extract.py"]
    C["$CODEX_HOME/sessions/<br/>**/*.jsonl"] --> L0
    L0 --> S["cache/sessions/<br/>(per-session metadata)"]
    S --> L1["Layer 1:<br/>summarize.py<br/>(Haiku 4.5)"]
    L1 --> SM["cache/summaries/<br/>*.md per session"]
    SM --> L2["Layer 2:<br/>classify.py → _assemble.py<br/>(mechanical, no AI)"]
    P["cache/dashboard.json<br/>(prior round)"] -.->|PRIOR| L2
    L2 --> M["cache/dashboard.json<br/>(new round)"]
    M --> R1["render.py — ANSI tree"]
    M --> R3["render-tree.py — markmap"]
    U["UI edits<br/>(toggle / archive / delete)"] -.->|"POST /api/save"| OV["cache/user_overrides.json"]
    OV -.->|"merged in Layer 2"| M

    style L1 fill:#fff3a0,color:#000
    style L2 fill:#fff3a0,color:#000
    style M fill:#a8e6cf,color:#000
    style P fill:#ffd3b6,color:#000
```

Compared to the old single-script architecture: Layer 0 (cheap,
byte-incremental) is decoupled from Layer 1 (per-session AI summarize,
fan-out-able) and Layer 2 (mechanical assembly, coalesced). Layer 1
runs only on sessions that actually changed; Layer 2 runs only when
some Layer 1 wrote a new summary. The AI in Layer 2 was removed by
the 2026-06 mechanical-assembly change. Its old `card = session` premise is
now rejected by DD-059: content may remain per Conversation, but online Card
identity and lifecycle come only from SQLite.

---

## 2. Mental model: three core concepts

| Concept | Physical form | Created by |
|---|---|---|
| **Conversation** | One real, continuous Agent context; normally backed by one upstream thread/transcript | Agent adapter + control plane |
| **Card** | Stable user work container; owns Conversations and never derives identity from them | control plane |
| **Runtime / Turn** | One live Agent instance / one prompt-to-boundary execution | Agent adapter + runtime reducer |
| **workspace** | One repo/dir = container of initiatives | mechanical (session cwd; a worktree folds into its main repo) |

Example: 5 Agent sessions in `~/Code/hsf/ops-portal`, working on
"ChangeFlow refactor" and "App doc iteration":

- **workspace** `ops-portal`
  - **initiative** `ops-portal-changeflow-cleanup` (3 of 5 sessions)
  - **initiative** `ops-portal-app-doc-version-no` (2 of 5 sessions)

One Card can span multiple Conversation segments and cwds (e.g. one feature touching
frontend + backend + skill files). AI picks the **most semantically
fitting** cwd as primary; others go under `linked_cwds`.

The content pipeline and runtime control plane have different ownership:

- `cache/dashboard.json` is a rebuildable presentation/read model enriched by
  extraction and AI summaries.
- `cache/control-plane.sqlite` owns runtime identity and transitions. Its current
  Session-shaped schema is migration debt; DD-059 splits Conversation, Runtime,
  Turn and external AgentAlias.
- [DD-062](design/DD-062-manifest-workspaces.md) adds optional project manifests.
  `_card_workspace.py` owns immutable snapshots and per-Card repository records
  in that same SQLite store; `_workspace_git.py` owns bounded Git operations.
  `_workspace_api.py`, `_workspace_cli.py` and `workspace-ui.js` adapt the same
  commands and read model. Child Cards prepare independent nested repos from
  captured source commits; in-card forks share the Card. Reads of visible repos
  use a short cache, while dashboard summaries use SQLite only. This does not
  replace the existing workspace grouping used by the content pipeline.
- A Card's `parent_id` is task organization, not Git delivery authority. A
  sub-card is a normal Agent session in an isolated worktree: the user's later
  instruction may merge it back through the cockpit or push a confirmed
  MR/source branch. No persisted delivery mode is needed. Close safety treats a
  commit reachable from another local or remote ref as durable, while later
  local-only commits remain protected from worktree deletion. “Merged” is narrower:
  only containment by the recorded fork/merge-back target qualifies; another local
  branch or remote ref means delivered, not merged back. See DD-025.
- legacy JSON files are migration inputs or compatibility projections in the
  P1 implementation; they must not become competing writers.
- production `9876` uses the authoritative control plane after isolated
  `19876` acceptance and an audited, idempotent legacy import on 2026-07-24.
- normal serve startup now initializes/migrates the schema and reconciles live
  process observations only. It never reads legacy JSON back into SQLite.
  Legacy import is available solely through the offline
  `bin/control-plane.py import` maintenance command, which refuses to run while
  a serve process owns the cache.
- Workbench tab order and per-Card Reader layout now share the revisioned
  `workbench_state` command stream. Browser clients send one causal intent at a
  time; they never replace the SQLite state with a DOM/localStorage snapshot.
  Resource rename/pin/hide choices and Delivery Map exclusion intent are separate
  typed `resource_overrides`; AI structure never overwrites those commands.
- `terminal-tabs.json` and `reader_state.json` are no longer runtime
  projections or fallbacks. They may be read only by the explicit offline
  `control-plane.py import` / `import-reader` maintenance commands under the
  cache owner lease.
- user lifecycle commands resolve a stable Card and pass a DD-059 domain event
  through the sole reducer before touching compatibility JSON. `active` owns one
  `agent_activity`; `snoozed/archived` own none. `cards.runtime_policy` is only
  a compatibility permission projection and cannot become a third UI state.
  Delete writes an immediate permanent `deleted_at` tombstone; exact runtime
  cleanup continues through `cleanup_jobs` and cannot resurrect or retain the
  Card in a fake `deleting` state. `parked.json`, archive payloads,
  `deleted_ids.json`, and dashboard patches are downstream compatibility
  projections, never permission to bypass the reducer.
- ttyd adapters and Agent holders have separate durable ledgers. The current
  runtime row is only a route projection: replacing or closing it does not
  erase process ownership. Destructive cleanup requires the exact adapter
  `route + port + pid` or holder `kind + namespace + name` from SQLite and the
  current cache-owner lease; process discovery remains diagnostic evidence.
- lifecycle requests carry an idempotent event id and may carry the expected
  Card generation. Unknown Cards, stale generations, and invalid transitions
  are rejected before projection. A post-commit projection failure is reported
  as committed/retryable instead of pretending the authority rolled back.
- A hibernated Card remains readable but cannot resume a terminal or accept
  injected input. Runtime convergence enumerates only its exact durable
  adapter/holder ownership; the UI must issue an explicit Continue command
  before opening a new terminal.
- Agent hooks never open or migrate the control plane. They atomically append a
  version-neutral Attention envelope under `cache/hook-inbox`; the cache-owning
  serve process drains it and is the sole `attention` writer. `/api/live`, SSE,
  the desktop feed and sub-card prompt context read SQLite. Historical
  `cache/live/*.json` files remain offline migration inputs only.
- Codex `Stop` is a candidate boundary because the same turn may continue after
  the hook returns. The envelope preserves `turn_id` and `transcript_path`; the
  matching rollout `task_complete` confirms completion. The current implementation
  still projects Attention from `current_session_id`; this is known migration debt.
  DD-059 permits active Attention only from the current Runtime and Turn.
- The current Attention table stores `phase_since` and `observed_at`. Under
  DD-059, Turn execution, acknowledgement and lifecycle evidence health are
  separate projections: `done_unread` is derived from a completed,
  unacknowledged current Turn and is never inferred from elapsed wall time.

---

## 3. Repository layout

```
claude-stray/
├── bin/                          # All executables
│   ├── stray                     # User-facing CLI dispatcher (bash)
│   ├── install.sh                # One-shot installer (slash + hook)
│   ├── install-hook.sh           # Re-install only the hooks
│   ├── install-skill.sh          # Install skills for Claude Code + Codex
│   ├── install-agent-context.py  # Managed global instructions for both Agents
│   ├── uninstall.sh
│   │
│   ├── pipeline-run.sh           # 3-layer orchestrator (the "core")
│   ├── pipeline-trigger.sh       # Hook fan-in: durable markers + one pipeline owner
│   ├── refresh-bg.sh             # Minimal lifecycle write + detached pipeline enqueue
│   ├── live-hook.sh              # One-process prompt telemetry/context entry
│   ├── _hook_runtime.py          # Shared Claude/Codex synchronous hook runtime
│   ├── layer2-trigger.sh         # Coalesce wrapper for Layer 2 (mkdir lock + pending marker)
│   │
│   ├── extract.py                # Layer 0: jsonl → cache/sessions/<sid>.json (incremental)
│   ├── summarize.py              # Layer 1: cache/sessions/<sid>.json → cache/summaries/<sid>.md
│   ├── classify.py               # Layer 2: cache/summaries/*.md → cache/dashboard.json
│   │
│   ├── _created.py               # legacy creation compatibility registry
│   ├── _control_plane.py         # SQLite control-plane owner; DD-059 migration target
│   ├── _attention.py             # DD-050: version-neutral Hook inbox + read-only Attention view
│   ├── control-plane.py          # offline imports/audit/snapshot diagnostic CLI
│   ├── _merge.py                 # DD-031: sub-card merge orchestration (queue + landing plan)
│   ├── _subcards.py              # DD-025: sub-card registration (spawn/list/close)
│   ├── _worktree.py              # Worktree lifecycle helpers (create/clean up git worktrees)
│   ├── _lifecycle.py             # Card lifecycle transitions
│   ├── _resources.py             # Resource (MR/PR/CR/issue) link registry
│   ├── _reader.py                # Local/remote ResourceFact collection and safe opening
│   ├── _resource_candidates.py   # Mechanical ResourceFact dedupe/evidence candidates
│   ├── _delivery_map.py          # DD-058 delivery structure, validation and live projection
│   ├── _delivery_map_pipeline.py # Family signals, coalescing and one quiet fallback
│   ├── _work_map.py              # DD-060 activity-cooled global organization + full-candidate validator
│   ├── delivery-map-ui.js        # One dependency model projected into center and right rail
│   ├── workline-ui.js            # DD-060 workline projection + revisioned drag controller
│   ├── _updates.py               # Incremental card update feed
│   ├── _cost_alarm.py            # Cost/rate alarm: snapshot(), warn/halt levels (DD-004 base)
│   ├── _cost_log.py              # Shared cost-logger helper (appends to cost_log.jsonl)
│   ├── cost.py                   # `stray --cost` reporter
│   ├── live-state.py             # Agent hook → version-neutral Attention envelope
│   │
│   ├── record-location.py        # hook stdin → cache/session_locations.json
│   │
│   ├── render.py                 # dashboard.json → ANSI tree (stdout)
│   ├── render-tree.py            # dashboard.json → mindmap-tree.html (markmap)
│   ├── cockpit.html              # Primary attention cockpit UI (served at /)
│   │
│   ├── serve.py                  # Local HTTP service (127.0.0.1:9876)
│   ├── _runtime_doctor.py        # read-only process/cache/release topology audit
│   └── diagnose.py               # `stray --diagnose`
│
├── SKILL.md                      # Claude Code skill descriptor (P11.2)
│
├── prompts/
│   ├── summarize-session.md      # Layer 1 prompt (per-session digest)
│   ├── build-delivery-map.md     # DD-058 family-level delivery structure prompt
│   ├── build-work-map.md         # DD-060 bounded global Card-family organization prompt
│   └── (classify-cross-session.md retired — Layer 2 has no AI)
│
├── commands/                     # /stray and /stray-refresh slash command templates
├── desktop/                      # Tauri macOS hosts (DD-044 + DD-051)
│   ├── src-tauri/src/
│   │   ├── desktop_role.rs       # immutable Board/Overlay capabilities + role locks
│   │   ├── desktop_bus.rs        # bounded command-only Unix datagram bus
│   │   ├── host.rs               # sole managed serve owner vs connect-only client
│   │   └── lib.rs                # native window/shortcut composition
│   └── dev/                      # isolated role-aware native launchers
├── test/testbox/                 # isolated real-Agent Docker acceptance on :19876
│
├── cache/                        # Runtime state, gitignored
│   ├── config.json               # language, agent and local cutover settings
│   ├── dashboard.json            # Derived presentation/read model
│   ├── control-plane.sqlite      # runtime authority; schema evolves under DD-059
│   ├── dashboard.html            # Rendered artifact
│   ├── mindmap-tree.html         # Rendered artifact (markmap)
│   ├── sessions/                 # Layer 0 output: <sid>.json per session
│   ├── summaries/                # Layer 1 output: <sid>.md per session
│   ├── state.json                # extract's per-file byte-offset table
│   ├── cost_log.jsonl            # Every AI call's cost & tokens (append-only)
│   ├── user_overrides.json       # Pending UI edits (consumed by Layer 2)
│   ├── deleted_ids.json          # User-deleted initiative tombstones
│   ├── archive/<ws>/<id>.json    # User-archived initiatives (AI never sees)
│   ├── session_locations.json    # legacy session → cwd/location projection
│   ├── .locks/<sid>.lock.d/      # Per-sid Layer 1 mkdir locks
│   ├── .locks/layer2.lock.d/     # Global Layer 2 coalesce lock
│   ├── .layer2.pending           # Pending marker (signals "re-run after current finishes")
│   └── .refresh-disabled         # If present: kill switch, pipeline does nothing
│
└── docs/                         # This dir
```

By code size: `serve.py` (largest) > `classify.py` > `summarize.py` > `render.py` > `diagnose.py` > `_merge.py` / `_created.py` / `_subcards.py` > everything else.

---

## 4. Component dependency graph

Who calls whom; who reads/writes what. **Solid = direct call**, **dashed = file-mediated**.

```mermaid
graph TD
    install["install.sh"] -.->|writes| set["~/.claude/settings.json"]
    install -.->|symlinks| sym["~/.local/bin/stray"]

    set -.->|"Stop / SessionStart"| bg["refresh-bg.sh"]
    sym --> mm["stray"]

    mm --> render["render.py"]
    mm --> rt["render-tree.py"]
    mm --> srv["serve.py"]
    mm --> diag["diagnose.py"]
    mm --> prun["pipeline-run.sh<br/>(via --refresh)"]

    bg --> rec["record-location.py"]
    bg --> ptrig["pipeline-trigger.sh<br/>single owner + pending markers"]
    ptrig --> prun

    prun --> ext["extract.py"]
    prun --> sum["summarize.py"]
    prun --> trig["layer2-trigger.sh"]
    trig --> cls["classify.py"]

    sum -.->|reads| p1["prompts/summarize-session.md"]
    cls --> asm["_assemble.py<br/>(mechanical, no AI)"]

    sum -.->|spawns| claude1["claude --no-session-persistence -p<br/>Haiku 4.5"]

    srv -.->|serves| ck["cockpit.html"]
    srv -.->|spawns| rt
    srv -.->|spawns| prun
    srv -.->|spawns / owns| term["ttyd + tmux"]

    ext -.->|reads| jl["~/.claude/projects/*.jsonl"]
    ext -.->|reads| cjl["$CODEX_HOME/sessions/**/*.jsonl"]
    ext -.->|writes| sess["cache/sessions/"]
    sum -.->|reads| sess
    sum -.->|writes| sumdir["cache/summaries/"]
    cls -.->|reads| sumdir
    cls -.->|writes| mj["cache/dashboard.json"]
    sum -.->|appends| cl["cache/cost_log.jsonl"]

    style mj fill:#a8e6cf,color:#000
    style claude1 fill:#fff3a0,color:#000
    style prun fill:#ffd3b6,color:#000
```

Two most important paths:

1. **Data collection**: `jsonl → extract.py → cache/sessions/`
2. **Summarize + assembly**: `cache/sessions/ → summarize.py (AI) → cache/summaries/ → classify.py/_assemble.py (mechanical) → cache/dashboard.json`

The latency-sensitive hook path is separate: Claude's `live-hook.sh` and
Codex's `codex-hook.py` decode the payload once through `_hook_runtime.py`,
enqueue causal Session/Turn evidence, and derive only bounded parent/sub-card coordination in the
same Python process. DD-058 Delivery Map content is human-facing and is not injected
into `UserPromptSubmit`. SessionStart/Stop record location/live state
synchronously, then enqueue detached pipeline work through
`pipeline-trigger.sh`; bursts are drained sequentially rather than starting
overlapping extractors. One burst is passed as a repeated `--sid` batch, so
Layer 0 locates only those transcripts and Layer 2 is triggered at most once
for the batch. Per-session summaries may emit a small
`resource_map_signal`; `_delivery_map_pipeline.py` coalesces those signals by
stable root Card and dispatches the separate family-level Builder asynchronously.
`_resource_candidates.py` supplies only deduplicated ResourceFact candidates;
it does not know deliveries, dependencies, merge waves or UI placement.

[DD-063](design/DD-063-resource-inbox.md) adds a durable resource inbox on the
existing serve resource poller. `_resource_inbox_runtime.py` observes explicitly
associated Aone MRs even without dashboard visits; `_resource_watch_provider.py`
joins current MR checks to exact-commit results. `_resource_inbox.py` owns SQLite
watch baselines, Card associations and unread messages. AI may explain a persisted
change batch, but neither observations nor message acknowledgements change Agent
attention. The work-surface inbox and resource rail read the same observations.

DD-060's Work Map is a separate, explicitly triggered derived projection.
`_work_map.py` mechanically joins Card families, summaries, bounded resource facts and
Workbench evidence, calls one tool-less background worker, validates complete project/family/
child ID coverage, and atomically replaces `cache/work-map.json`.  The previous successful
snapshot is its only phase-one memory.  Reads, hooks and Card lifecycle commands never invoke
this AI, and a stale/invalid candidate cannot change DD-059 state or the user-owned Workbench.

Hooks are not polled as a competing source of truth. The serve owner commits
their evidence to `control-plane.sqlite`; the displayed current-turn state also
reconciles the exact Card-owned Agent holder and stable TUI prompt surface.
Transcript/rollout data is durable recovery evidence. A `SessionStart` with
`source=clear` creates a fresh Conversation under the same Card, Driver route
and workbench terminal; it never inherits the prior Conversation's transcript
or active Turn.

---

## 5. Pipeline deep dive

`pipeline-run.sh` orchestrates the three layers. Layer 2 is fired via
`layer2-trigger.sh`, which coalesces concurrent triggers so the
assembly runs at most once per quiet period (it's sub-second now, but
coalescing still keeps writes serialized).

```mermaid
flowchart TD
    Hook(["Claude Code Stop/SessionStart hook"]) --> Bg["refresh-bg.sh"]
    Bg -->|kill switch?| KS{".refresh-disabled<br/>exists?"}
    KS -- yes --> Exit0(["exit 0"])
    KS -- no --> Pipe["pipeline-run.sh --sid &lt;sid&gt; …<br/>(one coalesced burst)"]

    Pipe --> L0["Layer 0:<br/>extract.py --sid …<br/>(exact transcripts, byte-offset incremental)"]
    L0 --> L0Done["session JSON written if<br/>jsonl had new bytes"]
    L0Done --> Dirty{"any dirty session?<br/>(extract newer than summary)"}
    Dirty -- no --> Bump["Layer 2: skipped<br/>(nothing changed)"]
    Bump --> ExitOK(["exit 0"])

    Dirty -- yes --> Filter["is_automation? user_turns&lt;1?<br/>→ skip"]
    Filter --> L1["Layer 1:<br/>summarize.py &lt;sid&gt;<br/>(per-sid mkdir lock)"]
    L1 --> CC1["claude --no-session-persistence -p<br/>Haiku 4.5<br/>--max-budget-usd 0.50"]
    CC1 --> SumOut["write cache/summaries/&lt;sid&gt;.md<br/>append cost_log.jsonl"]
    SumOut --> Trigger["layer2-trigger.sh"]

    Trigger --> L2Lock{"mkdir layer2.lock.d<br/>ok?"}
    L2Lock -- no --> Pending["touch .layer2.pending<br/>exit 0"]
    L2Lock -- yes --> L2["classify.py → _assemble.py<br/>(load all summaries)"]
    L2 --> Filter2["eligibility gate:<br/>hot OR already carded;<br/>user_turns ≥ 2 unless created"]
    Filter2 --> ClsOut["write cache/dashboard.json<br/>(mechanical, no AI, sub-second)<br/>regen dashboard.html"]
    ClsOut --> Pend2{".layer2.pending<br/>exists?"}
    Pend2 -- yes --> L2
    Pend2 -- no --> ExitOK

    style L1 fill:#fff3a0,color:#000
    style L2 fill:#fff3a0,color:#000
    style KS fill:#fcc,color:#000
    style Pending fill:#ffeb99,color:#000
```

### Layer 0 — `extract.py`

Pure file I/O. A hook batch resolves only its repeated `--sid` transcript
paths; the explicit `--all-dirty` maintenance flow may enumerate history.
Reads new jsonl bytes (using `cache/state.json`'s per-file byte offset), parses each record, applies it to a
`SessionSummary` struct, atomically writes `cache/sessions/<sid>.json`.
Codex stores a bounded per-rollout accumulator beside the offset, so an append
does not reparse a long-lived rollout from byte zero. A summary-version change
or file shrink rebuilds that one rollout only.

Critical safeguard — `_is_automation_prompt`: if the first user prompt
of a session starts with one of the marker strings in
`AUTOMATION_PROMPT_MARKERS`, the session is flagged `is_automation` and
will be skipped by Layer 1. The marker list MUST include the opening
sentence of every prompt template under `prompts/` — a miss creates a
recursion loop (see DD-004 §1 and the 2026-05-14 incident).

### Layer 1 — `summarize.py`

For each session passed to it, runs Haiku 4.5 with the
`prompts/summarize-session.md` template. Output is structured YAML
frontmatter (workspace inference, status, blockers, artifacts) + a
narrative section, saved to `cache/summaries/<sid>.md`. Per-sid mkdir
lock prevents duplicate concurrent work on the same session.

`claude` flags:
- `--no-session-persistence` — critical: prevents this nested call from
  being logged as a new jsonl, which would re-trigger the hook chain.
- `--max-budget-usd 0.50` — per-call hard ceiling.
- `--disallowedTools "Bash Edit Write Read Glob Grep"` — pure text gen.

### Layer 2 — legacy content assembly (`classify.py` → `bin/_assemble.py`)

This zero-AI compatibility stage reads `cache/summaries/*.md` plus the prior
`dashboard.json` and currently builds one derived row per eligible session.
That cardinality is not the Card model. DD-059 replaces it with per-Conversation
content facts assembled into exactly one SQLite-rooted CardView.

Eligibility gate — a session becomes a card iff it has a summary AND
(it is hot OR it already had a card in PRIOR), is not session-tombstoned
(user delete/archive), and has `user_turns ≥ 2` unless user-created or
already carded. This replicates the old flow's implicit invariant
(~160 summaries on disk → ~25 cards) and keeps deleted work dead.

Field sources are all mechanical: name = prior name → Layer-1 `title:`
→ first sentence of `# 目标`; status from `status_guess`; progress /
next_step / awaiting_user straight from the summary; tasks/artifacts =
monotone union with PRIOR (terminal never reverts, nothing deleted
except by user override). `classify.py` survives as the CLI shell +
shared parsing library.

`layer2-trigger.sh` coalesces fan-in: if an assembly is already running,
a new trigger just `touch`es `.layer2.pending`; the running instance
checks for that marker after writing output and loops.

Only Layer 1 appends to `cache/cost_log.jsonl` for the `stray --cost`
report (Layer 2 no longer costs anything).

---

## 6. Triggers and rate control

```mermaid
flowchart TD
    H["Stop / SessionStart hook"] --> RB["refresh-bg.sh"]
    UR["stray --refresh"] --> Pipe["pipeline-run.sh --all-dirty --force-classify"]
    API["POST /api/refresh"] --> Pipe

    RB --> KS{".refresh-disabled?"}
    KS -- yes --> Exit["exit 0 (silent)"]
    KS -- no --> FanIn["pipeline-trigger.sh<br/>durable SID markers"]
    FanIn --> PipeSid["pipeline-run.sh --sid …<br/>(one burst batch)"]
    PipeSid --> L1?{"any requested sid dirty?"}
    L1? -- no --> Skip["skip Layer 1"]
    L1? -- yes --> L1["run Layer 1"]
    L1 --> L2["fire Layer 2 (coalesced)"]
    Pipe --> Bf["sweep all dirty (hot only)"]
    Bf --> L2

    style KS fill:#fcc,color:#000
    style L1 fill:#fff3a0,color:#000
    style L2 fill:#fff3a0,color:#000
```

Core pipeline:

| Source | When | Behavior |
|---|---|---|
| `Stop` / `SessionStart` hook | Each assistant turn end / session open | `refresh-bg.sh --sid <sid>` writes a durable marker; one detached owner batches the burst and the hook returns instantly |
| `stray --refresh` | User command | Forces a full sweep + classify, bypasses dirty gating on Layer 2 |
| `POST /api/refresh` | UI 🔄 button | Same as above |
| `cache/.refresh-disabled` | Manual touch / `stray --pause` | Kill switch — all hook fires exit immediately |

Derived features (DD-006, scheduled by `serve.py` while dashboard is up):

| Source | When | Behavior |
|---|---|---|
| serve scheduler — startup + every 6h | Tips for the header ticker (4 categories, AI-generated) |
| serve scheduler — piggyback on tips | Wellness signal check (zero cost when no signal fires) |
| serve scheduler — when dashboard.json mtime advances | Next-steps suggestions (30m internal debounce) |
| serve scheduler — Friday 12:00 local | Weekly report (once per ISO week) |

Earlier versions had a 2-hour launchd backup; that was removed once
the hooks proved reliable and the lazy-refresh principle (DD-005) made
"always run something in the background" an anti-feature.

There is no global cooldown gate anymore (the old `last_ai_run.epoch`
cooldown was a workaround for the single-pass architecture). Each
layer has its own gating:
- Layer 1 is dirty-gated per session (mtime compare)
- Layer 2 is coalesced via the mkdir lock + pending marker

A per-call `--max-budget-usd` is the only cost guard until DD-004's
budget circuit-breaker is implemented.

---

## 7. Cache data model

```mermaid
erDiagram
    JSONL ||--o{ SESSIONS : "Layer 0 (extract.py)"
    SESSIONS ||--o{ SUMMARIES : "Layer 1 (summarize.py)"
    SUMMARIES ||--|| AI_CLS : "fed to Layer 2 prompt"
    PRIOR ||--|| AI_CLS : "fed as PRIOR_MINDMAP"
    OVERRIDES ||--|| AI_CLS : "merged"
    DEL ||--|| AI_CLS : "passed as DELETED_IDS"
    AI_CLS ||--|| MINDMAP : "writes"
    MINDMAP ||--|| HTML_CARDS : "render-html.py"
    MINDMAP ||--|| HTML_TREE : "render-tree.py"
    MINDMAP ||--|| ANSI : "render.py"
    ARCHIVE ||--o{ HTML_CARDS : "shown as archived"
    COST ||--o{ COST_REPORT : "cost.py reads"

    JSONL { string path "Claude projects or Codex sessions jsonl" }
    SESSIONS { string path "cache/sessions/sid.json" }
    SUMMARIES { string path "cache/summaries/sid.md" }
    PRIOR { string path "cache/dashboard.json (previous round)" }
    DEL { string path "cache/deleted_ids.json" }
    OVERRIDES { string path "cache/user_overrides.json" }
    ARCHIVE { string path "cache/archive/ws/sid.json" }
    MINDMAP { string path "cache/dashboard.json" }
    COST { string path "cache/cost_log.jsonl" }
```

Sample contents: see the Chinese version for full JSON / MD samples
(same shape, transcribed once).

---

## 8. End-to-end walkthroughs

### Walkthrough 1: legacy external-history discovery

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant CC as Claude Code
    participant BG as refresh-bg.sh
    participant F as pipeline-trigger.sh
    participant P as pipeline-run.sh
    participant E as extract.py
    participant S as summarize.py
    participant T as layer2-trigger.sh
    participant C as classify.py
    participant FS as cache/

    U->>CC: claude (open new session)
    CC->>CC: create sid.jsonl (empty)
    CC-->>BG: SessionStart hook
    BG->>FS: record-location.py
    BG->>F: fork+detach; enqueue sid marker
    BG-->>CC: return immediately

    U->>CC: send message
    CC->>FS: append jsonl
    CC-->>BG: Stop hook
    BG->>F: enqueue sid marker
    F->>P: one repeated --sid batch
    P->>E: extract.py (Layer 0)
    E->>FS: read new bytes, write sessions/&lt;sid&gt;.json
    P->>P: detect dirty sid
    P->>S: summarize.py &lt;sid&gt; (Layer 1)
    S->>S: claude --no-session-persistence -p (Haiku)
    S->>FS: write summaries/&lt;sid&gt;.md
    S->>FS: append cost_log
    P->>T: fire layer2-trigger.sh
    T->>C: acquire mkdir lock, run classify.py
    C->>FS: load all summaries, classify
    C->>FS: write dashboard.json, regen html
    Note over U: browser polling /api/data
    FS-->>U: new mindmap, new card visible (within 8s of classify finish)
```

### Walkthrough 2: user clicks task done in UI

Functionally unchanged from earlier — see code in `bin/render-html.py`
(client-side `task_toggles`) and `bin/serve.py` (`POST /api/save`).
Server merges overrides into the next assembly run via
`apply_user_overrides_inplace()` in `classify.py`. The assembler's
terminal-monotone merge prevents anything from un-doing it.

### Walkthrough 3: `stray --serve` lifecycle

Functionally unchanged — see `bin/serve.py`. Key design points are
still:
- daemon_threads + worker-thread `shutdown()` to avoid SIGINT deadlock
- regen-on-GET keeps dashboard.html in sync without manual restart
- 8s polling on `/api/data` for silent in-place re-render

---

## 9. Continuity model: PRIOR_MINDMAP feedback loop

```mermaid
flowchart LR
    A["dashboard.json (round N)"] -->|PRIOR| G["_assemble.py<br/>(mechanical)"]
    C["summaries/*.md (all)"] --> G
    E["deleted_ids.json + archive/<br/>(id + session tombstones)"] --> G
    O["user_overrides"] --> G
    G --> H["dashboard.json (round N+1)"]
    H -.->|next round| A
```

The legacy continuity rules are construction behavior of `bin/_assemble.py`:

1. **Legacy derived id** — `card::<session_id>`; DD-059 forbids it as online Card identity
2. **Stable name** — the prior card name wins; Layer-1 `title:` only names new cards
3. **Monotone terminal** — a done/cancelled task or merged/closed artifact never reverts
4. **Don't delete prior tasks/artifacts** — PRIOR is the union floor (plus a shrink guard)
5. **Legacy tombstone window** — known to permit resurrection after later session
   activity; DD-059 replaces it with a permanent SQLite Card tombstone

"User-marked-done tasks survive" because the assembler carries PRIOR
verbatim and only ever upgrades pending → terminal; there is no AI left
to drift.

---

## 10. Initiative state machine

```mermaid
stateDiagram-v2
    [*] --> active: new (based on session evidence)
    active --> active: continued activity (≤3 days)
    active --> paused: 3–14 days idle
    paused --> active: new evidence
    paused --> archived: >14 days, no resume
    active --> done: explicit completion
    paused --> done: explicit completion
    done --> active: reactivated (rare)

    active --> archived: user manual archive
    paused --> archived: user manual archive
    done --> archived: user manual archive
    archived --> active: user unarchive
    archived --> [*]: user deletes (tombstone)
```

Two kinds of `archived`:
- **AI-archived** (>14d idle) — still in dashboard.json with `status=archived`
- **User-archived** — physically moved to `cache/archive/<ws>/<id>.json`; dashboard.json no longer contains it. The HTML still shows it because `render-tree.py` and `serve.py` read the archive/ dir.

---

## 11. Concurrency and atomicity

Locking is layer-scoped, no longer global:

| Resource | Lock | Granularity |
|---|---|---|
| Layer 0 (`extract.py`) | `cache/.locks/extract.lock` | one writer protects the shared byte-offset table; hook owner batches pending SID markers |
| Layer 1 (`summarize.py`) | `cache/.locks/<sid>.lock.d/` | per session |
| Layer 2 (`classify.py`) | `cache/.locks/layer2.lock.d/` | global (one classify at a time) |
| Layer 2 fan-in | `cache/.layer2.pending` marker | re-run after current finishes |
| `user_overrides.json` writes | none | last-writer-wins (~100ms window) |
| `_subcards.py` registry writes | `fcntl.flock` on `<file>.lock` | file-level exclusive lock |
| `_created.py` registry writes | `fcntl.flock` on `<file>.lock` | file-level exclusive lock |
| `_merge.py` queue writes | `fcntl.flock` on `<file>.lock` | file-level exclusive lock |

All mkdir locks (Layer 1/2) include stale-lock cleanup (`find -mmin +N` before
acquire) and `trap rmdir EXIT` to release on crash. The `_subcards.py` / `_created.py` /
`_merge.py` family use `fcntl.flock(LOCK_EX)` — POSIX advisory, available on macOS and
Linux. `flock(1)` (the util-linux shell command) is NOT used anywhere — it's missing on
stock macOS (lesson from the P14 ship bug recorded as `feedback_macos_portability`).

---

## 11a. Test isolation: environment overrides

All path-sensitive code (serve.py, pipeline-run.sh, _subcards.py, _created.py, _merge.py,
etc.) honours a set of environment variables that redirect to throwaway locations.
Integration tests use these to boot a fully isolated real instance without touching the
user's production cache or tmux session:

| Env var | Default | What it redirects |
|---|---|---|
| `STRAY_CACHE_DIR` | `<repo>/cache` | All cache files (dashboard.json, sessions/, summaries/, …) |
| `STRAY_PROJECTS_DIR` | `~/.claude/projects` | jsonl source directory (Layer 0 input) |
| `STRAY_PORTS` | `9876` | HTTP port for serve.py |
| `STRAY_TMUX_SOCKET` | system default | tmux server socket (isolates from real tmux sessions) |
| `STRAY_NO_BG` | unset | Set to `1` to run pipeline-run.sh in the foreground (no fork) |

`tests/test_merge_e2e.py` (DD-031 slice 5) is the reference integration test:
it sets all five overrides, boots a real `serve.py`, runs scenario flows through
the HTTP API against real git repos, and tears down cleanly. The fake `claude`
stub on PATH ensures zero AI calls during test runs.

---

## 11b. macOS desktop process ownership

DD-051 replaces the old single-process activation-policy switch with two
process roles launched from the same desktop binary:

```text
Overlay (Accessory)                         Board (Regular)
island / pet / scrim / Opt-1 / reader       Opt-3 main window
tray / feed / optional serve child   <───>  connect-only Host
             command-only local bus
                       │
            one serve.py + one SQLite
```

The command bus carries only causal UI intents (`OpenDashboard`,
`OpenWorkSurface`, `Quit`). Card, Conversation/Runtime, Terminal, resource and workbench
state remain owned by `serve.py` and `control-plane.sqlite`; neither desktop
process keeps a competing copy. Per-namespace role locks permit one Overlay
and one Board but reject duplicate owners and the legacy `combined` rollback
mode while split roles are alive.

The Board child inherits the Overlay's exact executable and base URL, forces
connect-only host mode, registers only Opt-3, and follows its parent out. This
keeps the process-wide AppKit activation policies immutable: Board stays
Regular for native fullscreen, while Overlay stays Accessory so its activating
work surface can own WebKit/IME input on another application's fullscreen
Space. Native acceptance still requires the exact candidate binary on a real
unlocked macOS desktop; Playwright cannot establish this contract.

---

## 12. Key invariants

Enforced by code or prompt. Violations are bugs.

1. `cache/dashboard.json` `schema_version == 2`
2. Every initiative has non-empty `id` and `sessions[]`
3. `sessions[]` entries are full UUIDs (classify.py post-process repairs truncation)
4. Once `done: true`, a task stays so across refreshes (Continuity rule)
5. Archived initiatives never appear in PRIOR_MINDMAP (filtered before prompt build)
6. Cold initiatives (>48h idle) are byte-identical between rounds (Continuity §5; post-process restores if AI drifts)
7. `extract.py` flags sessions whose first prompt matches `AUTOMATION_PROMPT_MARKERS` as `is_automation` — Layer 1 skips these. The marker list must include every prompt template; a miss creates self-recursion ($51 incident).
8. Layer 1 / 2 always invoke `claude --no-session-persistence -p` — without it, the nested call is logged as a new session and the hook chain recurses indefinitely.

---

## 13. Known weaknesses

### 13.1 Hot summary cap is a hard ceiling

`MAX_HOT=120` caps how many recent summaries Layer 2 sees per run. If
you have a burst day with >120 active sessions, the oldest ones fall
into "cold" territory and stop influencing fresh classification. Fine
in practice; surfaced here in case scale changes.

### 13.2 Live budget alarm — monitoring implemented, auto-engage not yet

`bin/_cost_alarm.py` is implemented and wired into `serve.py`. It reads
`cache/cost_log.jsonl` and classifies the current state as `ok / warn /
halt` based on daily spend (default: warn ≥ $2.00, halt ≥ $10.00) and
call-rate in the last 5-minute window. Thresholds are env-overridable
(`CLAUDE_WORKTREE_DAILY_WARN_USD`, `CLAUDE_WORKTREE_DAILY_HALT_USD`,
`CLAUDE_WORKTREE_RATE_WARN`, `CLAUDE_WORKTREE_RATE_HALT`). Console output
via `--watch` gives a tail-like live view.

What is **not yet implemented** (DD-004 remainder):
- Auto-engage the kill switch when the alarm level reaches `halt`.
- Dashboard banner surfacing the alarm level inline on the cockpit.
- The `/api/health` endpoint that exposes the snapshot to the UI.

Until then: the kill switch (`stray --pause` / `touch cache/.refresh-disabled`)
remains the only auto-stop mechanism. Run `stray --cost` for a one-shot
cost report.

### 13.3 Background analysis lifecycle remains coarse-grained

`stray --pause` / `stray --resume` provide a global analysis kill switch, and
Card runtime lifecycle is defined only by DD-059. There is still no scheduled
quiet-hours policy or per-feature budget control; DD-004/DD-005 retain those
unimplemented pieces.

### 13.4 Cross-host / multi-user

Normal desktop ownership remains local. `stray serve --lan` provides explicit,
token-gated access on the same LAN, but there is no cloud relay, shared
multi-user control plane or collaborative editing model.

---

## 13b. Historical pitfalls absorbed from design exploration

These were discovered during the initial single-script era (2026-05) and remain
relevant to anyone extending the pipeline.

### `claude -p --bare` breaks OAuth authentication

`--bare` mode tells the Claude CLI to use only `ANTHROPIC_API_KEY` or
`apiKeyHelper` — it does **not** read the OAuth keychain. Since stray relies on
the user's Claude Code subscription (OAuth), Layer 1 and Layer 2 must **never**
pass `--bare`. Adding it produces `Not logged in · Please run /login`.

### jsonl `away_summary` field

Claude Code writes session recaps as a `system` + `subtype: "away_summary"` line
in the jsonl:

```json
{"type": "system", "subtype": "away_summary", "content": "<recap text>", ...}
```

This is the highest-fidelity recap signal and is read directly by `extract.py`.
Only ~8% of sessions have it (short sessions, old versions, or closed-recap mode
may not). The fallback is the signal-authority chain below.

### Signal authority ordering in Layer 1

When summarizing a session, `prompts/summarize-session.md` instructs the AI to
trust signals in this order (strongest first):

1. `task_events` — explicit `completed:` markers from the user
2. `edited_files` — actual Write/Edit paths; unforgeable
3. `last_assistant_summary` — most recent assistant reply opener (has the conclusion)
4. `away_summary` (`recap`) — authoritative but lags on active sessions
5. `recent_user_prompts` (last 3) — current focus
6. `first_user_prompt` — original goal, usually stale

Hardcoded rule: if any of signals 1–3 indicate something is done, never emit
`{done: false}` for that task.

---

## 14. Learning path

You've now seen the whole system. Suggested next steps:

1. **Inspect the live topology**: `stray doctor` shows every serve/desktop/ttyd
   process, cache owner lease, loaded-vs-disk release and recent destructive
   lifecycle event. `stray doctor --json` exposes the same evidence to scripts.
2. **See your content pipeline**: `stray --diagnose` walks every stage and shows kill-switch / cost / hook status
3. **Trace a real session**: `stray --diagnose <sid>` to see exactly where a session is in the pipeline
4. **Read the prompt**: `cat prompts/summarize-session.md` (Layer 1 — the only AI in the pipeline; Layer 2 is mechanical, read `bin/_assemble.py`)
5. **Read a DD**:
   - [DD-002](design/DD-002-ai-pipeline-redesign.md) — why 3 layers
   - [DD-003](design/DD-003-card-detail-and-artifacts.md) — card surface + artifact extraction
   - [DD-004](design/DD-004-circuit-breaker-and-alarm.md) — proposed runaway protection
   - [DD-005](design/DD-005-lifecycle.md) — proposed lifecycle / opt-in model
   - [DD-006](design/DD-006-card-derived-ai-features.md) — proposed AI tips / weekly digest / wellness
   - [DD-007](design/DD-007-agent-auto-runner.md) — proposed card-level AI driver

Want a deeper dive on any specific component? Let me know.

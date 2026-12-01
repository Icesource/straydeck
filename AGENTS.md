# Stray engineering memory

This file is the tracked, repository-wide memory for both Codex and Claude.
Read it before changing code.  If local `CLAUDE.md`, an old design document,
and this file disagree, prefer this file plus the newest accepted DD and verify
the behavior on current `main`.

## Required reading and preflight

1. Run `git status --short` and inspect recent `main` commits.  Preserve user
   changes and never assume an old release tag is the current architecture.
2. Read `docs/ARCHITECTURE.md`, then the relevant DD.  For Card identity,
   Conversation/Runtime/Turn boundaries, runtime state, deletion and families
   read DD-059; for resources read DD-049; for macOS work-surface behavior read
   DD-044 and the newer process-ownership decision DD-051. Read DD-050 when
   changing the technical-debt program itself. Read DD-052 before changing
   ttyd rendering, workbench polling or background terminal performance.
3. Validate in proportion to risk: start with the smallest owning check and
   escalate only when the changed boundary requires it. Run `bin/check` only
   when making a full-repository green claim, not merely because a commit is
   being created. Never restart production as part of a test.

## Commit autonomy

- The Agent may decide when a coherent change is ready to commit. Routine local
  commits do not require a separate confirmation round.
- Commit only the files that belong to that coherent change. Preserve and leave
  unstaged unrelated user or parallel-work changes.
- Choose validation by risk according to `docs/TESTING.md`; creating a commit
  does not itself require the full repository gate.
- Ask before committing only when ownership is ambiguous, the commit would mix
  unrelated user changes, history must be rewritten, or the user explicitly
  requested no commit. Pushing, publishing and releasing remain separate
  external actions and require their own authorization.

## Architecture invariants

- Card, launch attempt, Conversation, Runtime, Turn, terminal and workbench are separate
  axes.  A `sid`, process, ttyd URL or DOM tab must not stand in for a card.
- New Cards require an explicit Stray creation command (board or an enrolled
  Agent's `stray spawn`). External CLI sessions never enroll through discovery,
  Hooks, extraction or first sync. Preserve existing imported Cards; content
  pipelines process only SQLite-enrolled Card Sessions. Recovery may resolve
  an enrolled launch, never adopt an external session merely by cwd.
- A card id is stable.  Closing a tab closes a view; it does not delete a card,
  kill an Agent or erase its Conversation.  A terminal is disposable and rebuildable.
- A sub-card's cross offers Archive or Delete. Archive retains its parent id,
  conversations and worktree; restoring returns it to the same family. The
  parent's archive entry reads all archived children from SQLite on demand,
  independent of the current-week dashboard projection. Deleted children never
  appear there. Delete retains the existing explicit force-confirmation path.
- Marked AI replies keep transcript text as authority and terminal layout as
  presentation. Exact replay preserves one contiguous buffer region, blank cells,
  repeated/decorative lines, saved columns, typography and Unicode cell widths;
  never assemble it by deduplicating rows from different render events.
  Reply discovery skips non-visible Codex record payloads in bounded chunks.
  Its bounded read cache is keyed by transcript identity and file signature;
  changed files must be reread before choosing or saving a reply.
  New marks snapshot the full source question as well as its preview. Lists
  stay compact; expansion reads the snapshot or the old mark's exact original
  Conversation on demand. A missing legacy source leaves an explicit preview-only
  result, never a fabricated full question or a prompt from the current Conversation.
- A Card's parent relation is task organization, not a Git delivery policy. A
  sub-card remains a normal Agent session in an isolated worktree: an explicit
  user instruction may either merge it back through Stray or push a confirmed
  remote/source branch. Never infer or default to pushing main. Destructive close
  treats commits reachable from another local or remote ref as durable and still
  blocks later local-only commits. Only containment by the recorded fork/merge-back
  target may be presented as “merged”; another local or remote ref is merely delivered.
- DD-062 manifest workspaces are optional. Snapshot `.workspace.yaml` in SQLite
  once per Card family; never put Stray runtime metadata into the project or
  add manifest watchers. Plain directories keep their existing behavior.
  Child Cards inherit the selected source Card's committed repository tips,
  prepare self-contained nested Git copies on demand, and retain independent
  indexes/refs/objects. Auxiliary in-card forks share the Card's workspace.
  Repository preparation tracks an explicit remote base or the source branch's
  recorded upstream for the same repository. Import only observed remote tips;
  unpublished source commits never become origin refs. Keep existing upstreams,
  local branches and files; reads never repair Git config. Re-running preparation
  may fill missing tracking on an unchanged Stray-created branch.
  CLI and UI must call the same serve-owned preparation command. Adopt existing
  matching directories without changing branches/files; never overwrite or move
  mismatches. A clean outer context repo does not prove delivery of nested repos.
  Manifest Cards reject legacy whole-Card merge/land commands. Ordinary close
  checks nested repos, stashes and local-only commits; unregistered repos and
  unverifiable Git data also require confirmation. Explicit force accepts loss
  of the whole Card worktree and bypasses these checks, retaining the close
  command's exact Card/terminal ownership. Keep Git scans out of Hooks and
  dashboard hot reads.
  Existing Cards display discovered manifests and their own local Git state/diffs
  directly, including metadata from the original checkout of an old worktree.
  Viewing must not enroll repositories or change lifecycle/delivery policy;
  preparation commands perform the necessary snapshot registration internally.
  The Workspace tab is a Card content view, not a Conversation or Workbench tab.
  Keep terminal frames alive while it is visible; covered sessions cannot take
  input focus or acknowledge unread results. A failed terminal cannot block it.
  Supplemental repos use a family catalog outside the immutable manifest and
  per-Card checkouts under ignored `external/<host>/<group>/<repo>/` paths.
  `repo add --adopt` may retain an existing Card-relative path after verifying
  Git identity, ignore rules and exclusive ownership. Discovery is diagnostic,
  never automatic adoption. Extras share manifest repos' committed-tip
  inheritance, independent copies, diff reads and destructive cleanup checks;
  ignored directories are not disposable caches. Plain Cards remain unchanged.
- IDEA project entries resolve the current Card's actual worktree, including
  legacy Cards without a manifest. A module directory and its Git repository
  are separate: show the last commit affecting the module, not an unrelated
  repository HEAD. Discovering/opening an existing project never enrolls it as
  a managed repository. Remember only successful opens in the Card event ledger.
- Conversation/Alias ownership outranks a later legacy `card::<sid>` projection. Explicit
  legacy import must seed its identity map from SQLite before reading derived
  dashboard/archive rows; `duplicate_session_card` requires the leased offline
  identity repair, never another live alias or UI-only dedupe.
- A legacy AI `sealed` segment with an exact persisted origin alias belongs to
  that Card's history and resources, never a separate completed Card. Dashboard,
  work-map and Reader reads share this projection; an old segment cannot change
  current Card activity or overwrite current resource facts. Exact persisted
  ownership still applies when the legacy cutover config flag is absent.
- Ordinary sub-card creation resolves the immediate parent's stable Card worktree
  before reading its Git branch. A client-supplied repository root is not the
  parent's checkout. Persist that exact fork branch for merge-back; missing
  worktrees or detached parents must fail rather than fall back to main/master.
- Context-inheriting sub-cards let the user select the main Card or a sibling
  as source, then fork its current owned Codex Conversation into a new Card and
  independent worktree. Keep the source branch/launcher and root family
  attribution; validate canonical rollout identity and record provenance. Missing
  history must fail explicitly; never substitute a blank launch or bind the
  parent's SID to the child. A fork may bind only after its first new input.
- A Card has at most one current live Driver.  Resume only a dead Driver;
  inject or focus the existing live one.
- The in-card `+ fork` entry creates an auxiliary Codex conversation and
  shares its workspace. It never enters the main Driver's Session/Conversation/
  Runtime or content pipeline. Its typed fork holder/adapter ledger belongs to
  the Card for cleanup; switching conversation views never stops either Agent.
  External hooks cannot enroll a Card or bind a fork to its main Conversation.
- Workbench Card display activity folds the main Driver and non-ended forks in
  the backend: running > done_unread > needs_user > idle. Keep each session's
  indicator and result acknowledgement independent. Never write the aggregate
  into the main Driver's activity/Turn; child Cards are outside this fold.
  Returning to a visible work surface acknowledges only its ready, uncovered,
  selected Conversation after paint. Native `stray:foreground` uses the same
  path as browser visibility restoration; fork acknowledgement checks its exact
  observed revision and never changes selection or the main Driver's Turn.
  Main/fork tab switches use that same acknowledgement path for warm frames;
  newly loaded forks wait for first content readiness. Switching away before
  paint or covering the terminal must retain its unread result.
  Full and live reads share the projection and its monotonic activity_revision
  (Card revision plus all retained fork revisions), alongside card_revision.
- User-ending a fork closes its exact holder and removes it from Card navigation
  only after cleanup succeeds; failed cleanup stays visible and retryable. Keep
  history/ledger as audit evidence, reject reopening the ended fork, and never
  let Card archive/snooze cleanup overwrite that dismissal or redisplay it.
- A controlled Driver replacement (for example after a CLI upgrade or explicit
  transcript resync) is allowed only between Turns. After the exact holder is
  stopped, synchronously commit `DriverExited` for its Runtime before starting
  the replacement; never rely on the periodic reaper to make a second Driver
  safe, and never turn a running-Turn interruption into a reload operation.
- A Codex `Stop` hook is only a candidate turn boundary. Persist its
  `turn_id + transcript_path`, and commit `done_unread` only after the matching
  rollout `task_complete`; an intermediate Stop or `turn_aborted` must never
  masquerade as completion. Resumed SID aliases may share the stable Card's
  transcript, but only the current Conversation/Runtime/Turn tuple owns current
  Attention; an external SID alias never owns a UI band.
- Codex request failures can persist `task_complete.error` without a Stop hook.
  Explicit refresh must reconcile the exact current Conversation/Turn boundary
  through the revision-checked reducer before refusing a stale running state;
  an error boundary is `TurnFailed`, never successful completion. Trim terminal
  bottom padding before checking a resident chat's current prompt surface.
- Codex may emit no-rollout system/helper SIDs through the same exact foreground
  Driver as the user Conversation. Exact holder proof is therefore insufficient
  for a historical raw alias: its UserPromptSubmit/Stop may affect Attention only
  when its exact turn id has the corresponding boundary in the canonical rollout.
  Unconfirmed helper events are audited and consumed, never rejected or projected.
- Resident chat follows the same no-rollout alias guard before any activity
  write. Its activity session id remains the exact holder's public route, not
  the raw Hook SID; ignored/deferred Hooks must not rebind that projection.
- Codex Esc may append rollout `turn_aborted` without emitting a Stop Hook.
  An embedded-terminal Esc may wake one exact current Card/Runtime/Turn check,
  but the keypress is never authority: only the matching durable rollout row
  commits `TurnInterrupted`. Never replace this causal path with global transcript
  polling or let Esc stop the live Driver.
- Generated ttyd input scripts must be executed in regression tests, including
  delayed `window.term` readiness. Matching source strings cannot detect a
  syntax error that disables Esc, copy and paste listeners together. Bump the
  ttyd patch revision whenever the injected script changes.
- Codex does not create a rollout/sid for a blank TUI before its first prompt.
  A blank interactive Codex card may therefore be terminal-ready while its
  conversation is still binding. Route its first prompt by the unique launch
  token, then bind the sid from SessionStart or a unique cwd/time/unclaimed
  rollout fallback; never fail or guess from cwd alone.
- A Codex lifecycle hook may carry a turn id without a transcript path. Stop is
  still only a completion candidate: the serve owner must resolve the current
  Card's rollout aliases and confirm the durable task boundary. Missing hook
  metadata must never restore the legacy Stop-implies-complete behavior.
- Hook payloads and transcript/rollout boundaries are causal and recovery
  evidence, not a standalone runtime authority. Stray drives Claude Code and
  Codex through the same direct-TUI contract: the current Card's exact live
  driver process and holder instance outrank a historical `task_started`; a
  dead exact driver must not remain `running`.
- A migration-adopted live Driver cannot inherit the Runtime nonce which the
  new ledger assigned after that process started. A later Hook may reuse that
  persisted Runtime id/nonce only when generation, agent, driver PID, process
  start identity and holder id all exactly match the sole live Runtime. Any
  mismatch remains a second-Driver conflict; never synthesize another nonce
  for an otherwise identical migrated process.
- `/clear` is a Conversation boundary, not a Card/Driver/workbench/terminal
  boundary. Carry `SessionStart.source=clear`, create a new Conversation under
  the same stable Card, keep its generation/holder/route, reset current
  Attention to `needs_user(reason=first_prompt)`, and never borrow the old Conversation's transcript or
  unfinished Turn state. A later first prompt moves only the new current
  Conversation's Turn to running.
- A tmux holder, ttyd pid, WebSocket or iframe load is not proof that an Agent
  can receive input. New-card sends must wait for the real Agent descendant and
  TUI prompt surface; otherwise return a retryable starting state. An HTTP 200
  that writes the first prompt into a launch shell is silent data loss.
- A current terminal registry row is not sufficient ownership for destructive
  cleanup. Every ttyd spawn has a durable adapter ledger entry retained after
  replacement, and every tmux/screen holder has a durable exact
  `kind + namespace + name` ledger entry retained after its tab/current
  projection closes. Only the current cache owner may stop either instance
  after exact ledger revalidation. Process scans are diagnostic only.
  In particular, a detached tmux with a live Agent is not an orphan and must
  never be bulk-killed merely because no client is attached.
- A holder name is a reusable process slot, not an instance id. Before a dead
  holder is replaced under the same tmux/screen name, force-probe that exact
  namespace/name again, finish the old holder ledger row, and allocate a new
  `holder_id`. If the holder reappeared, do not finish or kill it.
- Persisted state has one owner.  Read models, caches, localStorage and DOM are
  never competing authorities.  Cross-boundary operations carry card id,
  revision/generation and causal intent so stale async work can be rejected.
- Realtime Card activity is a lightweight projection of the same SQLite Card,
  not another authority. SSE rows carry `card_id + card_revision`; a WebView
  may overlay one on `/api/data` only when identity matches and its revision is
  not older. The hot read projects `cards` directly and must not disappear
  merely because a compatibility `attention` row has not been materialized.
- Island and cockpit use the same activity colors: green for `needs_user`,
  amber for `done_unread`, teal for `running`; only running animates continuously.
  Generic lifecycle copy must not replace a Card's `scan_line/progress`, while
  concrete failures and requests for user intervention remain visible.
- Island L1–L3 project only the revisioned Workbench's resident chat and Card
  families, using the same `workset.js` navigation projection as the left rail.
  Durable tab order determines families and opened children; status changes
  never reorder them. Empty/failed workset reads never fall back to all Cards.
  Chat is a typed session outside Card counts; native menu-bar counts remain
  the global Card feed's responsibility.
- One runtime cache directory has exactly one long-lived `serve.py` owner,
  regardless of HTTP port.  A second server with another in-memory terminal
  registry can kill the primary owner's ttyd adapters during its periodic
  orphan sweep.  Isolated development servers must use a different
  `STRAY_CACHE_DIR`; production startup must fail fast on the cache owner lock.
- Every SQLite connection created by a long-lived process has an explicit
  close owner. Python's `sqlite3.Connection` context manager commits or rolls
  back but does not close; read paths must use `Store.connection()` and writes
  must use `Store.transaction()`. After a control-plane deployment, exercise
  the hot read APIs and verify that process/file-descriptor and SQLite fd
  counts plateau instead of treating one successful `/ping` as acceptance.
- A diagnostic reader of the WAL control plane must allow SQLite to create its
  transient WAL/SHM coordination files, then enforce `query_only`; `mode=ro`
  can fail when those sidecars do not exist and must never be interpreted as an
  empty terminal registry or missing Card ownership.
- Workbench tab order is durable user layout, not most-recently-used order.
  Opening a new tab may append it; activating, reconnecting, restoring or
  reopening an existing tab may change only the active id and must never move
  that tab. Browser restoration and reducers must retain the complete durable
  tab set; an iframe/connection budget must never truncate navigation or evict
  an older resident chat on the next sync.
  A failed, timed-out or malformed workset read is unavailable, never an empty
  snapshot. Restore/sync retain existing membership on failure; a successful
  membership change repaints the family rail even when the active Card and
  mounted frames are unchanged. A successful empty snapshot still applies.
  Inactive terminal frames retain their size, connection and buffer but move
  outside the viewport so xterm's own intersection observer suspends drawing.
  Visibility alone does not suspend rendering; never substitute frame eviction
  or private xterm renderer mutations for this presentation boundary.
- A pending terminal iframe is only a view placeholder. Card and resident-chat
  open paths must bind it to the returned terminal URL before reusing it; a
  successful open API response alone does not prove a connected terminal view.
- Workbench tabs and Reader layout are one revisioned SQLite command stream.
  `terminal-tabs.json` and `reader_state.json` are retired offline import
  inputs: ordinary serve/UI code must never read, write or project them.
  Reader open/activate/close/mode/ratio changes are causal intents, while
  rename/pin/hide live in typed `resource_overrides`; never replace either
  state from a browser snapshot.
- `dashboard.json` is a derived view, not the control plane.  DD-059's
  `control-plane.sqlite` is the accepted runtime authority.  Production `9876`
  was explicitly cut over on 2026-07-24 after isolated `19876` acceptance;
  `cache/config.json` persists the authoritative/required decision while
  environment variables remain the Docker/CI override.
- Ordinary serve startup may migrate the SQLite schema and reconcile observed
  processes, but it must never import legacy JSON into the authoritative
  store.  Legacy import is an explicit offline maintenance command protected
  by the same cache-owner lease as serve; there is no live HTTP import path.
- A long-running serve process and short-lived hooks may load different source
  revisions from the same checkout.  Ordinary hooks must never migrate the
  production schema; only explicit serve startup/maintenance owns migration.
  SessionStart facts must also enter the version-neutral compatibility inbox so
  the running serve can bind them with its own loaded schema.  Before a
  production restart, compare serve/desktop/hook build identity instead of
  assuming the checkout and running processes are the same release. `GET /ping`
  exposes the loaded serve identity and startup persists the same record in
  `cache/runtime-serve.json`; deployment must match its source digest to disk.
- A tmux server also outlives individual Cards and can retain the environment
  of the process that first created it. Every holder launch must clear inherited
  Card/attempt/token variables before exporting its exact identity. Replacing a
  bound Conversation from hook evidence requires current foreground-holder proof;
  an inherited `STRAY_CREATED_TOKEN` or `STRAY_CARD_ID` alone may never steal a
  Card from its existing live driver.
- User Card commands (snooze/continue/archive/restore/delete; legacy routes may
  still spell these park/unpark) must commit
  `cards.work_state` first; legacy override/archive files are compatibility
  projections.  A handler must resolve a stable Card even before
  `dashboard.json` contains a transcript-derived row.
- `cards.runtime_policy` is a compatibility safety projection mechanically
  derived from `work_state/deleted_at`, not a third user-visible or independently
  writable Card state. Non-active/deleted Cards project `hibernated`; active
  Cards project `active`. Legacy or AI-derived `completed` content never changes
  it. A hibernated Card opens as read-only history and cannot resume or receive
  input until an explicit Continue command changes `work_state`.
- Delete immediately commits an irreversible `deleted_at` tombstone and removes
  the Card from every view. Exact adapter/holder cleanup is a durable retryable
  job; cleanup failure never creates a fake `deleting` work state and can never
  resurrect the Card. `deleted_at + live terminal_runtime` remains an audit
  error until cleanup converges.
- Merge newly-created Card projections before attaching parked/resource/status
  overlays.  A success response whose authoritative state/read model does not
  change is a failed lifecycle command.
- Resource loading has a bounded terminal state: ready, empty, or an explicit
  retryable error.  Never leave a non-200/timeout rendered as “正在整理”.
- Resource cache TTLs apply only while their inputs are unchanged. Newly
  received Card artifacts invalidate Reader and Delivery rail caches immediately,
  including child Cards with unchanged progress text. An older in-flight read
  must yield to the changed inputs and drain one coalesced follow-up; periodic
  polling must not be the only path that reveals a newly collected MR.
- Resource facts, AI presentation and user overrides remain separate as defined
  by DD-049.  AI may label facts; it may not invent ownership or existence.
- DD-063 resource inbox watches explicit MR associations independently of
  dashboard visibility. SQLite owns watch snapshots, Card links and messages;
  external changes never alter Agent Turn/attention. First successful reads
  establish quiet baselines, CI retains check/commit identity, and comments are
  compared by identity/content rather than counts. Archive/delete suppress late
  observations; reading/acknowledging messages never resumes a Card. AI explains
  persisted evidence and cannot hide it or invent platform facts.
  CI notifications wait for the whole confirmed MR check set to finish, then
  summarize all checks once per observed round, without name/type filtering.
  Show successful checks as a count and name only unsuccessful checks. Work-surface
  notices reuse SSE invalidation and stay visible without taking terminal focus.
- A CI run URL is a CI resource even when it shares an MR's code host. URL
  canonicalization must correct legacy AI types before dedupe and MR admission;
  CI results can be validation attachments, never merge-dependency vertices.
- Agent-produced local files and generated images belong to the stable Card and
  remain visible across its Conversation boundaries. Extraction may stay
  Session-scoped, but UI reads aggregate by `card_id`; a raw SID only scopes the
  exact artifact allowlist and must not become the resource owner.

## macOS window and IME invariants

- DD-051 splits one binary into two immutable activation domains. The `board`
  process is always Regular and owns only Opt-3; the `overlay` process is always
  Accessory and owns island/pet/scrim/reader/Opt-1/Opt-2/tray/feed. Do not restore
  process-wide Regular/Accessory switching to coordinate these windows.
- Desktop hosts are views over one `serve.py` and one SQLite control plane.
  Overlay may own the managed serve child; Board must use `Host::connect()` and
  must never spawn/kill serve, ttyd, tmux or an Agent. Their local bus carries
  bounded user commands only, never mirrored card/workbench/resource state.
- One namespace permits exactly one Board and one Overlay role. The Board must
  be launched from the exact Overlay binary, own only the Opt-3 shortcut, and
  exit when its Overlay parent exits. Isolated native tests use a distinct
  `STRAY_DESKTOP_INSTANCE`, port and shortcut set; never disable production
  role locks as the normal testing path.
- A supervised desktop runner is the restart command owner. `stray restart`
  must kickstart an exact launchd service only after the current role PID's
  coalition and that service's arguments both identify this checkout's
  `desktop/dev/run-real.sh`, then wait for a new Overlay/Board role generation.
  Never signal a supervised Overlay child and concurrently `Popen` another
  runner; KeepAlive will already be replacing it and the two launchers will
  race for the same role locks.
- During bounded desktop retirement, macOS may report the exact previously
  verified role PID as `(stray-desktop)` while its role flock is still held.
  Treat that tombstone only as the captured PID continuing to exit; never
  reinterpret an unknown PID or lock holder as permission to signal it.
- Native `make_*` and `configure_*` helpers configure only.  They must never
  show, order, activate or focus a window.  Visibility belongs to explicit
  `show_*`/`hide_*` lifecycle operations.
- Pet and island hiding is independent, session-local native window visibility.
  Tray checkmarks project that visibility; Opt-2/tray activation can explicitly
  restore the island. Geometry/resize, reload and feed updates must never show
  a hidden companion, and native hover must ignore its old window rectangle.
- Work-surface dialogs and their backdrops are internal hit regions even when
  mounted under `body`. The global capture-phase outside-click handler must
  exclude them before any native peek/hide command; closing a chooser must
  never close its work surface.
- A native work surface keeps its transparent host mode when creating Cards or
  sub-cards. Browser loading-stage helpers must never replace `surface-host`
  with `board-surface-mode` and expose a duplicate dashboard behind the terminal.
- On cold start the hidden full-screen scrim must not be onscreen.  A transparent
  all-Space panel can intercept AppKit focus and make IME/mouse failures look
  like WebKit bugs.
- Diagnose WindowServer/window ordering and `work_surface_focus_diagnostics`
  before changing DOM focus, `NSTextInputClient`, window levels or activation.
- Every local desktop WebView that invokes native commands must be named in an
  explicit Tauri capability. A working DOM event is not proof that its IPC was
  authorized; native interaction acceptance must cross the command boundary.
- Browser Playwright tests cannot prove native full-screen/IME behavior.  Use a
  real macOS desktop acceptance pass for those contracts.
- `stray restart` restarts serve; it does not prove a rebuilt desktop binary is
  running.  Record the binary/build identity during native verification.

## Code-change boundaries

- `bin/serve.py` and `bin/cockpit.html` are current hotspots, not destinations
  for more horizontal responsibility.  New stateful behavior needs an owned
  module; a surgical repair may stay local when extraction would increase risk.
- Product UI prototypes follow `docs/PROTOTYPING.md`. Start from the real
  product host, authoritative read model, commands and a realistic isolated
  fixture; do not create a detached look-alike HTML. This is a fidelity rule,
  not a conservatism rule: a structural prototype may replace the information
  architecture, visual language, DOM/CSS or renderer, and a foundational
  prototype may change contracts after an accepted DD. Preserve product facts,
  not the accidental shape of the current implementation.
- Prefer explicit commands/events and pure reducers over another timer, global
  variable, localStorage key or opportunistic retry.
- Do not hide a feature inside a "cleanup" change. A repair must name the
  broken invariant and add or update the smallest test that proves it.
- Broad framework rewrites require an accepted DD. Extract one bounded
  responsibility at a time with characterization tests.
- Keep production cache, launchd jobs, ports and desktop windows untouched by
  automated tests.  Use temporary directories, mocks, or the isolated testbox.

## Testing policy

`docs/TESTING.md` is the detailed policy. `bin/check` is the canonical
full-repository gate, not a default pre-commit hook.

- Use a three-rung test ladder; do not restart from the top after every edit:
  1. **inner loop** — run the smallest owning test/file for the invariant just
     changed (normally seconds);
  2. **checkpoint** — after a coherent component is stable, run that component's
     suite (Python hook tests, one Playwright spec, Rust host tests, etc.);
  3. **full integration** — run `bin/check` once after a broad or cross-layer
     change has settled, before a release, or before explicitly declaring the
     whole repository green. A commit, including a requested commit, is not by
     itself a reason to run the full gate.
- Choose the stopping rung by changed risk, not by the existence of a commit:
  documentation-only changes normally need `git diff --check`; a focused
  single-owner repair needs its regression test; a component change needs its
  component suite; process, schema, lifecycle, credential and native-window
  boundaries additionally need their documented isolated/native acceptance.
- Safe commits may be validated in batches by CI or at an integration
  checkpoint. Report exactly what was checked; never describe a narrow green
  result as a green repository.
- A failed narrow test stops escalation. Fix it before starting a broader suite.
  Re-running every green layer after each small patch is wasted feedback time.
- Docker/real-Agent acceptance is required only when process, credential,
  ttyd/tmux, hook-installation or control-plane boundaries changed. Keep the
  isolated testbox warm; HTML changes need a refresh, server Python changes need
  a container restart, and image rebuilds are only for Dockerfile/dependency
  changes. Never use production `9876` as a test fixture.
- Measure tests by protected invariant, not count.  Never delete a regression
  test merely because it is large, old or slow.
- Delete/merge a test only when the same observable contract is covered at the
  same or stronger layer, and record its replacement in the change.
- Avoid implementation-mirroring assertions, fixed sleeps and "some callback
  happened" checks.  Assert eventual causal state with bounded polling/events.
- Test doubles must preserve the production interface.  A signature mismatch is
  a broken fixture, not evidence to weaken production code.
- Every test layer has limits: unit/model, browser contract, isolated real
  process, and native macOS acceptance are complementary, not interchangeable.

## Incident diagnosis and production acceptance

- Finding one bug that can explain the symptom is not proof of a complete root
  cause.  Build the event timeline first, identify the first destructive state
  transition, and keep investigating until the observed production topology
  explains every recurrence.
- Before changing lifecycle, terminal, hook or native-window behavior, inventory
  every long-lived owner: PID, parent/session, port, cache directory, loaded
  source digest, owner lock and start time.  Checking only the expected port or
  `GET /ping` can miss a stale process that still mutates shared state. Run
  `stray doctor` (`--json` when evidence must be archived) before inventing
  one-off process probes.
- Isolated E2E proves the code contract in that topology; it does not prove that
  production has the same topology.  After deployment, compare identities,
  reject duplicate owners, inspect authoritative events, and observe for at
  least two historical failure periods before declaring a periodic issue fixed.
- Any background worker that can kill a process, clear a registry or change
  lifecycle state is a command owner, not a harmless poller.  It must hold the
  current owner lease and validate authoritative identity/generation at the
  destructive boundary; a stale in-memory snapshot is never sufficient.
- Prefer eliminating the state that makes a bug possible over repairing one
  visible instance.  Record the invariant in code, the smallest regression
  test, the active DD and this repository memory when the lesson is reusable.

## Personal context library

- The global library is a board page, while the current-session chooser stays
  lightweight. AI drafts are explicit user actions via the existing worker;
  they return a preview without writing rules or publishing instructions.
  Preserve input on failure and reject late results after navigation. Keep
  project paths and loading policy deterministic, including Skill restrictions.
- DD-064 rules and versions are SQLite-owned; UI and `stray context` share the
  serve command adapter. Existing Skill references retain source-file authority.
  Never copy an external Skill into another independently editable authority.
- Tags organize content; project scope, task condition and loading mode determine
  applicability. Main/fork selections and read receipts require exact current
  conversation ownership, never cwd/Card-only inference. A chapter receipt does
  not mean the whole document was read or that the Agent obeyed the rule.
- Keep long rules intact and read them on demand. Saving and native-instruction
  publication are separate outcomes: a budget/file failure must preserve saved
  content and show the publication error. Never inject the full library in Hooks
  or pretend an existing Agent reloaded changed native instructions.

## Hook and development-loop performance invariants

- Stray skill installation covers Claude Code's `~/.claude/skills/` and Codex's
  `~/.agents/skills/`. Managed usage instructions preserve other user text in
  Claude's `CLAUDE.md` and the effective `$CODEX_HOME/AGENTS*.md`; reinstall is
  idempotent and uninstall removes only Stray's block. Skills and instructions
  are separate from lifecycle Hooks and do not restore repeated resource injection.
- DD-052 owns workbench performance budgets. Embedded ttyd defaults to Canvas
  while selection/copy stays renderer-independent; DOM is a diagnostic
  fallback, not the normal path. Full dashboard snapshots are recovery
  backstops, not a substitute for SSE or causal commands.
- `UserPromptSubmit` is synchronous input latency. Stray's entire owned path
  must use one stdin read and one Python interpreter, with no Agent call,
  network request, full JSONL extraction, repository scan or background wait.
  Keep the warm target below 300 ms and record calls above 500 ms in
  `cache/hook-performance.log`.
- `SessionStart`/`Stop` synchronously persist only identity, location and live
  state. Extraction, summarization and assembly are detached work.
- Hook-driven content pipelines must enter through `pipeline-trigger.sh`.
  Duplicate/burst events are durable markers drained by one owner; never launch
  overlapping `extract.py` processes to make the UI look fresher.
- Hook inbox draining is a serve-owned write path, never part of `/api/live`,
  SSE or another UI read. Unbound facts from ordinary external Agent sessions
  stay durable but use a bounded retry cadence; they must neither be reparsed
  every second nor starve newer facts that already resolve to a Card.
- The Attention pending directory mtime is the serve owner's cheap generation
  signal. Hook writers must stage temporary envelopes outside `pending/` and
  atomically rename only complete JSON into it. Mutating `pending/` before the
  final file exists can make the owner observe and remember an empty generation,
  delaying the sole Stop evidence until the long deferred retry cadence.
- Hot compatibility projections query only the fields they render. In
  particular, workbench terminal tabs resolve the current Conversation/Runtime
  route in one Store projection; they must not rebuild each Card
  through `public_state()` merely to render tab identities.
- When the development loop feels slow, measure before changing behavior:
  baseline a no-op Python process, a git lookup, the hook itself, system load,
  and the relevant E2E phase timings. Distinguish host saturation from Stray's
  own critical path.
- Keep validation proportional and report elapsed owner boundaries. Do not
  spend minutes extending an already-proven local fix into an unrelated
  credential, native-window or full-suite investigation without first handing
  back the confirmed result and naming the new boundary.
- For DD-059 real lifecycle changes, run
  `control-plane-e2e.js`, `control-plane-ui-e2e.js`,
  `control-plane-recovery-e2e.js` and
  `control-plane-missing-hook-e2e.js` against the isolated testbox and use their
  phase timings before guessing where startup is slow.
- Real Agent login is an environment capability. An unavailable Claude account
  may defer only Claude's real launch matrix; it must not block Codex E2E, and
  it never permits skipping Claude adapter, hook, status, transcript or process
  contract tests.

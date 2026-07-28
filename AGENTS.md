# Stray engineering memory

This file is the tracked, repository-wide memory for both Codex and Claude.
Read it before changing code.  If local `CLAUDE.md`, an old design document,
and this file disagree, prefer this file plus the newest accepted DD and verify
the behavior on current `main`.

## Current mode: technical-debt convergence

Product feature work is frozen.  Until the exit criteria in
`docs/design/DD-050-technical-debt-convergence.md` are met, allowed changes are:

- correctness and lifecycle repairs;
- state-model migration described by DD-048;
- extraction of existing code into owned modules without behavior expansion;
- test, observability, tooling and documentation work;
- security or data-loss fixes.

Do not hide a feature inside a "cleanup" change.  A repair must name the broken
invariant and add or update the smallest test that proves it.

## Required reading and preflight

1. Run `git status --short` and inspect recent `main` commits.  Preserve user
   changes and never assume an old release tag is the current architecture.
2. Read `docs/ARCHITECTURE.md`, then the relevant DD.  For runtime/card state
   read DD-048; for resources read DD-049; for macOS work-surface behavior read
   DD-044; for the debt program read DD-050.
3. Run the narrow test while iterating, then `bin/check` before declaring the
   repository green.  Never restart production as part of a test.

## Architecture invariants

- Card, launch attempt, session, agent turn, terminal and workbench are separate
  axes.  A `sid`, process, ttyd URL or DOM tab must not stand in for a card.
- A card id is stable.  Closing a tab closes a view; it does not delete a card,
  kill an agent or erase its session.  A terminal is disposable and rebuildable.
- A session has at most one live driver.  Resume only a dead session; inject or
  focus an existing live one.
- Codex does not create a rollout/sid for a blank TUI before its first prompt.
  A blank interactive Codex card may therefore be terminal-ready while its
  conversation is still binding. Route its first prompt by the unique launch
  token, then bind the sid from SessionStart or a unique cwd/time/unclaimed
  rollout fallback; never fail or guess from cwd alone.
- A tmux holder, ttyd pid, WebSocket or iframe load is not proof that an Agent
  can receive input. New-card sends must wait for the real Agent descendant and
  TUI prompt surface; otherwise return a retryable starting state. An HTTP 200
  that writes the first prompt into a launch shell is silent data loss.
- Persisted state has one owner.  Read models, caches, localStorage and DOM are
  never competing authorities.  Cross-boundary operations carry card id,
  revision/generation and causal intent so stale async work can be rejected.
- Workbench tab order is durable user layout, not most-recently-used order.
  Opening a new tab may append it; activating, reconnecting, restoring or
  reopening an existing tab may change only the active id and must never move
  that tab.
- `dashboard.json` is a derived view, not the control plane.  DD-048's
  `control-plane.sqlite` is the accepted runtime authority.  Production `9876`
  was explicitly cut over on 2026-07-24 after isolated `19876` acceptance;
  `cache/config.json` persists the authoritative/required decision while
  environment variables remain the Docker/CI override.
- A long-running serve process and short-lived hooks may load different source
  revisions from the same checkout.  Ordinary hooks must never migrate the
  production schema; only explicit serve startup/maintenance owns migration.
  SessionStart facts must also enter the version-neutral compatibility inbox so
  the running serve can bind them with its own loaded schema.  Before a
  production restart, compare serve/desktop/hook build identity instead of
  assuming the checkout and running processes are the same release. `GET /ping`
  exposes the loaded serve identity and startup persists the same record in
  `cache/runtime-serve.json`; deployment must match its source digest to disk.
- User Card commands (park/unpark/archive/restore/delete) must commit
  `cards.work_state` first; legacy override/archive files are compatibility
  projections.  A handler must resolve a stable Card even before
  `dashboard.json` contains a transcript-derived row.
- Merge newly-created Card projections before attaching parked/resource/status
  overlays.  A success response whose authoritative state/read model does not
  change is a failed lifecycle command.
- Resource loading has a bounded terminal state: ready, empty, or an explicit
  retryable error.  Never leave a non-200/timeout rendered as “正在整理”.
- Resource facts, AI presentation and user overrides remain separate as defined
  by DD-049.  AI may label facts; it may not invent ownership or existence.

## macOS window and IME invariants

- Native `make_*` and `configure_*` helpers configure only.  They must never
  show, order, activate or focus a window.  Visibility belongs to explicit
  `show_*`/`hide_*` lifecycle operations.
- On cold start the hidden full-screen scrim must not be onscreen.  A transparent
  all-Space panel can intercept AppKit focus and make IME/mouse failures look
  like WebKit bugs.
- Diagnose WindowServer/window ordering and `work_surface_focus_diagnostics`
  before changing DOM focus, `NSTextInputClient`, window levels or activation.
- Browser Playwright tests cannot prove native full-screen/IME behavior.  Use a
  real macOS desktop acceptance pass for those contracts.
- `stray restart` restarts serve; it does not prove a rebuilt desktop binary is
  running.  Record the binary/build identity during native verification.

## Code-change boundaries

- `bin/serve.py` and `bin/cockpit.html` are current hotspots, not destinations
  for more horizontal responsibility.  New stateful behavior needs an owned
  module; a surgical repair may stay local when extraction would increase risk.
- Prefer explicit commands/events and pure reducers over another timer, global
  variable, localStorage key or opportunistic retry.
- Do not perform broad framework rewrites during the freeze.  Extract one
  bounded responsibility at a time with characterization tests.
- Keep production cache, launchd jobs, ports and desktop windows untouched by
  automated tests.  Use temporary directories, mocks, or the isolated testbox.

## Testing policy

`docs/TESTING.md` is the detailed policy; `bin/check` is the canonical gate.

- Use a three-rung test ladder; do not restart from the top after every edit:
  1. **inner loop** — run the smallest owning test/file for the invariant just
     changed (normally seconds);
  2. **checkpoint** — after a coherent component is stable, run that component's
     suite (Python hook tests, one Playwright spec, Rust host tests, etc.);
  3. **handoff/merge** — run `bin/check` once after the code has settled, before
     declaring the repository green, committing a requested delivery, or
     merging to `main`.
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

## Hook and development-loop performance invariants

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
- When the development loop feels slow, measure before changing behavior:
  baseline a no-op Python process, a git lookup, the hook itself, system load,
  and the relevant E2E phase timings. Distinguish host saturation from Stray's
  own critical path.
- Keep validation proportional and report elapsed owner boundaries. Do not
  spend minutes extending an already-proven local fix into an unrelated
  credential, native-window or full-suite investigation without first handing
  back the confirmed result and naming the new boundary.
- For DD-048 real lifecycle changes, run
  `control-plane-e2e.js`, `control-plane-ui-e2e.js`,
  `control-plane-recovery-e2e.js` and
  `control-plane-missing-hook-e2e.js` against the isolated testbox and use their
  phase timings before guessing where startup is slow.
- Real Agent login is an environment capability. An unavailable Claude account
  may defer only Claude's real launch matrix; it must not block Codex E2E, and
  it never permits skipping Claude adapter, hook, status, transcript or process
  contract tests.

## Debt-freeze exit criteria

Feature work resumes only when all are true:

1. `bin/check` is green and is the documented merge gate.
2. DD-048 has one authoritative runtime store and the legacy sources are either
   migrated or explicitly read-only compatibility inputs.
3. Card create/open/close/reopen/restart and stale async resource flows pass the
   acceptance matrix without silent disappearance or duplicate drivers.
4. Native full-screen open/hide/reopen, outside click and Chinese IME pass on a
   real macOS build with no hidden onscreen scrim.
5. `serve.py` and `cockpit.html` have named extraction seams and no new domain is
   added directly to either monolith.
6. Architecture, testing and active DD status match current `main`.

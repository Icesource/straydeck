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
- Persisted state has one owner.  Read models, caches, localStorage and DOM are
  never competing authorities.  Cross-boundary operations carry card id,
  revision/generation and causal intent so stale async work can be rejected.
- `dashboard.json` is a derived view, not the control plane.  DD-048's
  `control-plane.sqlite` is the accepted migration target; migrate by shadow
  read/write and invariant checks, not a flag-day rewrite.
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

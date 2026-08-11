# DD-057: Day-zero onboarding and first-card bootstrap

**Status**: Implemented (2026-08-07)
**Date**: 2026-08-07
**Depends on**: DD-045 pluggable Agent, DD-059 Card/runtime lifecycle,
DD-051 macOS dual desktop hosts

## Problem

The source-first desktop entry point is documented, but the first-use contract
is not yet true for every supported new user:

- `extract.py` exits when `~/.claude/projects` is absent, before it can inspect
  a Codex-only user's `$CODEX_HOME/sessions` tree;
- Codex history ingestion is disabled unless an older opt-in flag already
  exists, while the installer tells new users that both Claude Code and Codex
  history will be scanned;
- the first-sync orchestrator and Layer-2 coalescer hard-code the checkout
  cache, so an isolated `STRAY_CACHE_DIR` acceptance cannot prove the same
  pipeline that production runs;
- installation can finish on macOS without Rust even though `stray desktop` is
  now the primary entry point and necessarily builds the native host;
- the existing tests prove installer text and helper contracts, but no test
  starts a fresh isolated service from a recent Codex rollout and observes a
  real first card.

The result is especially bad for Codex-only users: installation succeeds,
the desktop opens, and the honest empty state incorrectly reports that there
were no recent sessions.

## Decision

Treat `install -> stray desktop -> recent-session sync -> first card` as one
bounded product contract.

1. A new macOS installation requires `cargo` up front because the supported
   desktop entry cannot work without it. The failure message includes the
   installation URL and the exact retry action.
2. The inner installer records the Agent capabilities it actually observed.
   When Codex is present, a previously unspecified `codex_ingest` setting
   defaults to `true`; an existing explicit `false` remains user authority.
3. Claude and Codex transcript sources are independent. Missing Claude history
   is an empty source, not an extraction failure that prevents Codex scanning.
4. Every first-sync shell layer honors `STRAY_CACHE_DIR`. Tests and development
   must exercise the same cache-routing contract as production.
5. A fresh board scans the newest substantive sessions from the last ten days,
   capped at twenty. One real user turn is enough to mint the first card; the
   cap, hot window and automation filter bound noise and cost.
6. Existing summaries are still assembled when the dashboard is missing. A
   prior partial run must not leave a new user permanently in the empty state.
7. The UI continues to show real progress, errors and empty results. It never
   inserts demo cards. Completing the first card does not automatically open or
   resume any historical Agent process.
8. The install completion text gives one short success path: start the desktop,
   wait for the recent-session list to finish, then use Opt-3/Opt-1. Detailed
   recovery remains in Getting Started.

This change does not alter an existing installation's explicit control-plane
cutover flags, Agent choice, Codex ingestion opt-out or production processes.

## Components

| Component | Change |
|---|---|
| `install.sh` | require Rust for the macOS source-first desktop and print the day-zero success path |
| `bin/install.sh` | persist detected history-source defaults without overwriting explicit choices |
| `bin/extract.py` | enumerate Claude and Codex histories independently |
| `bin/pipeline-run.sh` | route sessions/summaries through `STRAY_CACHE_DIR` and align the first-sync minimum-turn filter |
| `bin/layer2-trigger.sh` | use the same isolated cache for its lock and pending marker |
| `bin/serve.py` | make first-sync candidate/progress behavior match the assembly gate and recover a partial prior run |
| `bin/cockpit.html` | keep the bounded first-use state actionable and Agent-neutral |
| onboarding docs | describe prerequisites, history scope, progress, success and recovery accurately |
| tests | add Codex-only extraction, installer-default and isolated first-card regression coverage |

## Acceptance

Automated acceptance uses a temporary HOME, cache, Codex rollout tree, fake
headless Codex worker and isolated HTTP port. It must prove:

1. no `~/.claude/projects` directory is required;
2. the recent Codex rollout is extracted and summarized;
3. Layer 2 writes the dashboard only under the isolated cache;
4. `/api/data` eventually returns a real card with `agent=codex`;
5. sync reaches `ok`, `empty` or `failed` and never remains pending forever;
6. the repository cache and production port 9876 are untouched.

Focused macOS acceptance then runs the exact source-built candidate:

1. install from a clean temporary HOME or account;
2. run `stray desktop` and observe one Overlay, one Board and one serve owner;
3. see recent-session progress and the first card;
4. open the board with Opt-3 and the work surface with Opt-1;
5. verify the DD-051 fullscreen/IME matrix on the same binary.

## Risks and controls

- Enabling Codex history can add cards a user did not previously see. It is a
  new-install default only; explicit configuration is preserved, the scan is
  hot-windowed/capped, and the setting remains reversible.
- One-turn sessions can be noisy. The ten-day window, newest-twenty cap and
  automation filter bound the first board; later hook-driven updates already
  use the same one-turn eligibility rule.
- A real first-sync test could touch production if one path ignores isolation.
  The test asserts the temporary cache and port, and the shell scripts are
  corrected before the process-level gate is enabled.
- Native acceptance can move Spaces or focus. It remains an explicit unlocked
  macOS pass after all isolated checks are green; automated tests never launch
  the production desktop.

## Alternatives considered

- Keep Codex ingestion opt-in and fix only the copy: rejected because Codex is
  a supported first-class Agent and the user explicitly asked for recent Codex
  sessions to produce the first card.
- Generate a sample/demo card: rejected because it hides whether transcript
  discovery and summarization actually work.
- Auto-create a fresh Agent session on first launch: rejected because it starts
  external work without user intent and does not validate history import.
- Install a frozen `.app` again: rejected; the accepted onboarding model is the
  current-checkout source build.

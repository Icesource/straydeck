# Testing strategy

Stray crosses Python state/services, browser UI, ttyd/tmux processes and native
macOS windows.  No single test runner can prove the whole product.  The goal is
not maximum test count; it is explicit coverage of the failure boundaries that
have historically caused data loss, stuck cards, stale tabs and lost input.

## Canonical full-repository gate

Run from the repository root:

```bash
bin/check
```

It is non-destructive and currently runs:

1. Python model/service tests (`tests/` plus the desktop-feed contract);
2. Node state-kernel and Chrome companion tests;
3. all Playwright cockpit/island browser-contract tests;
4. Rust desktop-host tests without optional defaults;
5. `git diff --check`.

`bin/check` is how a developer or CI makes the explicit claim that the entire
repository is green. It is not a default pre-commit hook and the act of creating
a commit does not require it. Narrow commands are the normal development path;
`bin/test` remains the zero-dependency Python-only fallback.

### Feedback cadence

Testing is intentionally incremental:

1. During an edit, run only the owning regression test or test file.
2. At a coherent checkpoint, run the affected component suite.
3. Run `bin/check` once for a broad/cross-layer integration checkpoint, a
   release, or an explicit full-repository green claim.

Do not run the complete gate after every small change. A narrow failure blocks
escalation, so starting broader suites while the owner test is red only increases
latency and noise. Conversely, a narrow green result must be described as a
component result, not as a green repository.

### Risk-proportional validation

The validation scope follows the changed boundary, not the commit command:

| Change | Expected validation |
|---|---|
| Documentation, comments or metadata only | `git diff --check` and a relevant doc/schema linter if one exists |
| Pure reducer/model or focused bug repair | the smallest owning regression test |
| One browser, Python, Node or Rust component | owning test plus that component's checkpoint suite |
| Process, schema, lifecycle, credential or ttyd/tmux boundary | owning tests plus the isolated real-process acceptance for that boundary |
| macOS window, full-screen or IME behavior | Rust/browser contracts plus the focused real-macOS acceptance |
| Broad/cross-layer integration or release candidate | `bin/check` once, followed by any boundary-specific acceptance it cannot prove |

Safe commits may be accumulated and checked by CI or at the next integration
checkpoint. Do not spend minutes running unrelated suites for a documentation
commit or a proven local repair. When handing work back, name the tests actually
run and whether a full-repository claim was made.

The isolated real-process gate is also boundary-driven. Reuse a warm testbox
for mounted HTML changes, restart it for server-Python changes, and rebuild the
image only after Dockerfile or image dependency changes.

## Test layers and their limits

| Layer | Proves | Does not prove |
|---|---|---|
| Python/Node/Rust unit and model | reducers, schemas, queues, lifecycle transitions, request contracts | browser layout, real processes, macOS focus |
| Playwright browser contract | DOM flow, stale async rejection, reader/tab state, mocked Tauri command boundaries | actual NSPanel order, IME candidate windows, real ttyd |
| Isolated process/E2E | file migration, terminal/process integration, create/resume flows | the user's production cache or all-Space native behavior |
| Real macOS acceptance | Opt-1/full-screen Spaces, outside click, native reader, Chinese IME | exhaustive state-machine combinations |

Passing a lower layer must never be described as proof of a higher layer.  In
particular, Playwright can verify that a native command is issued with the right
bounds; it cannot prove that Cocoa ordered the correct panel or preserved IME.

## Runtime topology acceptance

Process-boundary fixes need both an isolated contract and a production
observation. The read-only production observation is:

```bash
stray doctor
stray doctor --json > /tmp/stray-runtime.json
```

It inventories all live serve, desktop and ttyd processes; compares parent,
port, cache, owner lock and loaded/disk identity; audits the control plane; and
shows recent destructive lifecycle events. Exit code `2` means a broken owner
invariant, `1` means warnings such as unregistered ttyd adapters, and `0` means
no detected topology violation. The focused model test is:

```bash
python3 tests/test_runtime_doctor.py
```

This observation does not clean processes or replace the isolated testbox. A
real-process acceptance still starts two throwaway serves against one temporary
cache and proves that the second owner is refused before it can run a reaper.
Never point destructive cleanup at the PIDs reported by the doctor
automatically; diagnosis and repair are separate commands.

## Quality rules

- Start each test with the invariant in its name or comment.
- Assert observable results at the owner boundary.  Do not duplicate production
  implementation inside the test merely to compare two copies of the same bug.
- Use bounded event/poll assertions for asynchronous UI.  Fixed sleeps create
  both flakes and false confidence.  Poll the *new causal result*, not the mere
  existence of an older callback.
- Keep doubles interface-compatible.  If production adds an optional argument,
  update the double rather than weakening the call site.
- A regression test should fail on the faulty commit and pass on the repair.
- Tests must not start/stop the production serve, mutate real cache, install
  launchd jobs, or leave desktop windows/processes behind.

## Removal and consolidation policy

A test may be removed only when at least one condition is demonstrated in the
same change:

- an identical observable invariant is already covered at the same layer;
- a stronger end-to-end/model property strictly subsumes it;
- the behavior was intentionally removed and its DD/docs were updated;
- the test only mirrored deleted implementation and never asserted behavior.

Large files are a maintainability signal, not a deletion criterion.  Split them
by domain while preserving cases and history.  Slow real-process scenarios may
move out of the default gate only when a deterministic lower-level contract and
an explicit scheduled/manual gate replace them.

## 2026-07-22 audit baseline

The initial audit on current `main` found broad, valuable regression coverage
but no CI or single repository gate.  Two failures were test-quality defects:

- Happy registration doubles still exposed the old zero-argument
  `live_snapshot` interface after production added scoped hot-set reads.
- the native reader-focus Playwright case accepted any old position callback,
  then read it before the focus layout's double-animation-frame callback.

Both tests protect real contracts and were repaired, not deleted.  The two
`test_serial_queue` names are not duplicates: one is a pure queue unit test and
one is a process-level merge scenario.  No test was removed in this audit
because no candidate met the removal policy.

The audit did remove one redundant *execution path*: Playwright's broad default
discovery also loaded `workbench-state.test.js` after the same file had run in
the Node layer.  `testMatch` now limits Playwright to `*.spec.js`; the state
tests and all of their assertions remain, but run exactly once in their owner
layer.

Current structural follow-ups:

- split the large shared-terminal browser suite by lifecycle/ownership concern;
- extend the existing DD-059 duplicate, stale-generation and revision tests
  with broader generated event sequences;
- extend the controlled real-process matrix from create/open/reopen to
  restart, killed ttyd, killed holder and missing-hook recovery;
- keep a short, recorded native macOS acceptance checklist for every desktop
  lifecycle change;
- wire `bin/check` into CI once a repository runner is available.

## Native companion visibility

From an isolated checkout, build the debug shell and connect it to an already
running isolated serve (the example uses port `19878`). Keep production's
binary, port and hotkeys untouched:

```bash
cargo build --features custom-protocol --manifest-path desktop/src-tauri/Cargo.toml
env STRAY_DESKTOP_INSTANCE=visibility-check STRAY_DESKTOP_ROLE=overlay \
  STRAY_DESKTOP_MANAGE_SERVE=0 STRAY_PORTS=19878 \
  STRAY_DESKTOP_VISIBILITY_PROBE=1 \
  STRAY_HK_WORK=Ctrl+Alt+Shift+Digit7 STRAY_HK_ISLAND=Ctrl+Alt+Shift+Digit8 \
  STRAY_HK_DASH=Ctrl+Alt+Shift+Digit9 STRAY_HK_RELOAD=Ctrl+Alt+Shift+KeyU \
  desktop/src-tauri/target/debug/stray-desktop
```

The debug-only probe requires a `visibility-*` namespace and an external,
non-production serve. It posts a real AppKit right-click to the pet, invokes
both pages' Hide buttons through WKWebView IPC, checks native visibility and
tray checkmarks, then exercises resize/reload while hidden and the shared
tray/hotkey restoration commands. Success ends with `[visibility-probe] ALL PASS`.
It closes its own Overlay/Board pair and leaves the external serve running.
This complements `desktop/tests/cockpit/pet.spec.js` and
`desktop/tests/island/island.spec.js`; it does not replace full-screen/IME tests.

## Hook performance regression

High-frequency hook tests protect behavior and process shape rather than using
flaky wall-clock assertions. `tests/test_codex_hook.py` verifies Claude's
UserPromptSubmit wrapper starts one interpreter while preserving both context
blocks; `tests/test_pipeline_trigger.py` verifies burst refresh events are
serialized and fully drained. Local diagnosis may compare wall time against
`cache/hook-performance.log`, whose default slow threshold is 500 ms.

## Day-zero isolated first-card gate

`tests/test_first_run_onboarding.py` copies only the required current source
files into a temporary checkout, then starts a real `serve.py` with a temporary
HOME, cache and port plus a fake signed-in Agent worker. Separate Claude and
Codex cases explicitly enroll a Card, then prove that its recent turn is
extracted, summarized and assembled into `/api/data`. External histories are
excluded by `tests/test_unbound_sessions.py`. The test also asserts that the
source checkout's `cache/` stays empty, protecting the `STRAY_CACHE_DIR`
boundary even if a shell layer regresses.

## DD-059 isolated real-process gate

The default gate intentionally does not need Codex/Claude credentials or start
real Agents.  Lifecycle changes additionally run in the disposable testbox:

```bash
./bin/stray-testbox --code "$PWD"
node test/testbox/control-plane-e2e.js
node test/testbox/fork-sessions-e2e.js
node test/testbox/control-plane-ui-e2e.js
node test/testbox/control-plane-recovery-e2e.js
node test/testbox/control-plane-missing-hook-e2e.js
node test/testbox/control-plane-card-actions-e2e.js
```

The testbox uses its own cache, home and `/workspace/sandbox`, serves on
`127.0.0.1:19876`, and leaves production `9876` untouched.

The real-terminal helpers read xterm's active buffer rather than
`body.innerText`. Canvas-rendered rows are intentionally absent from DOM text;
using DOM text would turn a renderer implementation detail into false
Agent-completion failures.

The E2E asserts:

1. the Card/Attempt/tab transaction exists before a Conversation;
2. a real ttyd mounts and first input waits for the real Agent prompt surface;
3. a real Codex `SessionStart` plus persistent rollout evidence binds the same Card;
4. the browser sends a new blank card's first prompt only to that card;
5. killed ttyd reattaches to the live holder, while a killed holder resumes the
   same durable Conversation with one Runtime/driver;
6. restarting only `serve.py` adopts the same live ttyd/tmux/Agent chain
   without replacing its terminal generation, pid or holder;
7. resident Codex chat routes its first prompt by launch token before sid
   binding, remains Card-less, reattaches after ttyd loss and survives a
   serve-only restart with one driver;
8. a missing SessionStart keeps first-input token routing, then binds only a
   unique persistent rollout candidate;
9. close/reopen changes only Workbench state and preserves Card, Conversation and
   Terminal identity;
10. a Card without a dashboard transcript can load resources and visibly
   park/unpark/archive/restore/delete through the same browser command path;
11. explicit park/complete/archive commits `runtime_policy=hibernated`, stops
    only that Card's durable adapter/holder identities, and exposes read-only
    history; Continue reactivates before the same Conversation may resume;
12. migrating a legacy completed Card defaults its runtime policy to active,
    so an AI/read-model label never becomes destructive process authority;
13. every scenario ends with a clean SQLite audit.

The testbox keeps a tiny test-only PID 1 supervisor. `docker kill --signal=HUP
stray-testbox` restarts only `serve.py`; detached ttyd/tmux/Agent processes stay
alive so recovery tests model the production restart topology. A normal serve
exit still stops the container instead of entering a crash-hiding restart loop.

Fixtures that write testbox runtime state must execute as the same `stray`
user as the live serve process (`docker exec -u stray ...`). A root-written
cache file can make the current scenario pass and silently break every later
new-card scenario with a permissions error; that is fixture pollution, not a
product lifecycle result.

It prints phase timings so a slow run identifies the owner boundary.  Set
`STRAY_TESTBOX_URL` for another isolated address and
`STRAY_E2E_SCREENSHOT=/tmp/stray-e2e.png` only when a screenshot is useful.
This is a manual real-process gate, not a substitute for `bin/check`, and must
not be pointed at production.

Real-Agent credentials are environment capabilities, not product assertions.
Run every available Agent's real matrix, but do not make an unavailable account
block another Agent:

- Codex credentials available: the four credential-dependent real-Agent
  scenarios above are
  mandatory; the fast Card-command scenario is always mandatory.
- Claude credentials/subscription unavailable: defer only Claude's real launch
  matrix. Claude adapter argv, hook mapping, status mapping, transcript and
  process-shape contracts in the normal Python gate remain mandatory.
- Login expired, quota and subscription failures must fail fast as environment
  failures; they must never be reported as a lifecycle pass or retried for
  minutes.

The single-driver invariant is per card/Session. A testbox may legitimately
contain several live tmux holders belonging to different cards; global process
count is not the invariant.

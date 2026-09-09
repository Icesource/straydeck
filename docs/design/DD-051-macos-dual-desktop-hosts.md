# DD-051: macOS dual desktop hosts

**Status**: Implemented in isolated candidate; unlocked macOS acceptance pending
**Date**: 2026-07-29
**Scope**: DD-044 native window lifecycle repair under DD-050

## Problem

The current Tauri process owns two incompatible macOS roles:

- the board must be a `Regular` application with a `FullScreenPrimary` window;
- the Opt-1 work surface must behave as an `Accessory` overlay which can join
  another application's fullscreen Space and become the IME text-input owner.

`NSApplicationActivationPolicy` is process-wide. Switching that policy to
present one window consequently changes the other window's Space, Dock/menu
ownership and activation behavior. Repeated local repairs have produced a
cycle of regressions: the board leaves fullscreen, the overlay cannot appear
above another fullscreen application, Chinese IME loses its candidate window,
or hiding the overlay restores a stale application.

This is not a WebKit rendering problem. Scheme-A experiments on current `main`
showed that keeping one `Regular` process and using a non-activating work
surface can preserve the board Space, but that surface cannot reliably acquire
an `NSTextInputClient` on a different fullscreen Space. Activating the process
fixes input ownership by selecting the board's Space instead.

## Goals

- Keep the board `Regular` for its entire process lifetime.
- Keep the overlay host `Accessory` for its entire process lifetime.
- Preserve one serve process and one DD-059 control plane.
- Preserve one terminal supervisor, one ttyd per terminal and at most one live
  Runtime/Agent driver per Card.
- Preserve one durable workbench/tab state; desktop hosts are views.
- Make duplicate desktop processes and duplicate hotkey ownership impossible
  by construction.
- Make host-to-host commands causal, bounded and observable.

## Non-goals

- No new card, workbench, resource or visual feature.
- No duplicate or replicated desktop database.
- No filesystem polling or second dashboard cache.
- No Electron/framework rewrite.
- No production cutover before isolated native acceptance.

## Process topology and ownership

```text
                         one HTTP/control-plane owner
                     +-------------------------------+
                     | serve.py + control-plane.sqlite|
                     | terminal supervisor + resources|
                     +---------------+---------------+
                                     |
                      read/commands over loopback HTTP
                       /                         \
        +-----------------------------+   +-----------------------------+
        | board host                  |   | overlay host                |
        | ActivationPolicy::Regular   |   | ActivationPolicy::Accessory |
        | main board window only      |   | island/pet/scrim/work surface |
        | FullScreenPrimary           |   | reader/tray/feed            |
        | owns Opt-3                  |   | owns Opt-1/Opt-2/reload      |
        +-----------------------------+   +-----------------------------+
                         \                 /
                          local command bus
                 commands only; never mirrored state
```

### Single-writer table

| Concern | Sole owner | Other process behavior |
|---|---|---|
| Card/Attempt/Session/Terminal/Workbench | `serve.py` / SQLite | HTTP client only |
| ttyd/tmux/Agent process | serve Terminal Supervisor | never spawned by a desktop host |
| serve child lifecycle | overlay host/launcher only | board always connects externally |
| board native window | board host | overlay sends a command |
| island/pet/scrim/work surface/resource WebView | overlay host | board sends a command |
| Opt-3 global shortcut | board host | overlay never registers it |
| Opt-1/Opt-2/reload shortcuts | overlay host | board never registers them |
| tray/feed/widget preference | overlay host | board has no tray/feed |
| workbench tabs/resources | serve + browser reducer contract | both views consume the same revisioned API |

No desktop-to-desktop message may contain a card projection, resource list,
terminal registry or tab list. Those would create a second writer or a stale
replica. Messages contain only user intent such as
`OpenDashboard(sid?)` or `OpenWorkSurface(...)`.

## Local command bus

Each role owns one per-user Unix datagram socket under the system temporary
directory. The socket is a transport, not storage.

Envelope:

```json
{
  "version": 1,
  "command_id": "<sender-pid>:<monotone-sequence>",
  "action": "open_dashboard",
  "payload": {"sid": "..."}
}
```

Rules:

- the receiver binds only its role socket and removes a stale socket after it
  has acquired that role's exclusive process lock;
- the listener decodes a bounded datagram and schedules native work on the
  Tauri main thread;
- the receiver deduplicates a bounded set of recent `command_id` values;
- malformed, oversized, unknown-version and unknown-action messages are
  logged and ignored;
- a missing target returns a retryable error. The sender must not reinterpret
  that error as permission to perform the other role's work locally;
- no command is persisted or polled from a file;
- commands which mutate server state still go through the existing HTTP API
  with card id/revision/generation. The bus never writes SQLite.

Initial command matrix:

| Command | From | To |
|---|---|---|
| `open_dashboard(sid?)` | island/tray/work surface | board |
| `open_work_surface(sid, view, name, band)` | board | overlay |
| `quit` | overlay tray | board |

Opt-3 and Opt-1 execute locally in their owning process and do not traverse the
bus.

## Desktop process lifecycle

The existing `stray-desktop` entry point becomes the overlay host and launches
one board peer from the exact same binary/build with
`STRAY_DESKTOP_ROLE=board`. The child:

- acquires the independent board role lock;
- forces `STRAY_DESKTOP_MANAGE_SERVE=0`;
- connects to the overlay's base URL;
- registers only Opt-3;
- creates only the hidden board window.

The overlay:

- acquires the overlay role lock before it starts a peer or registers hotkeys;
- may own the one managed serve child;
- owns the one all-Space, non-activating pet panel; the Board copy is retired;
- starts/reuses the board peer;
- registers only Opt-1/Opt-2/reload;
- owns tray quit and terminates its board peer on a clean exit.

The launcher or service manager which owns the Overlay runner is the desktop
restart command owner. When the exact production role PID belongs to a launchd
service whose arguments name this checkout's `desktop/dev/run-real.sh`,
`stray restart` must kickstart that verified service and wait for a new Overlay
and Board role-lock generation. It must not signal the Overlay child and then
start a second unsupervised runner: a KeepAlive service would immediately
replace the first child and race the second launcher for the same role locks.
An unmanaged desktop retains the direct, exact-role fallback; process-name
scans or a coalition label without the matching runner path are never ownership
evidence.

The user-facing restart command submits this verified build/restart transaction
as a distinct one-shot launchd job and returns immediately; `--wait` retains
the foreground form for agents and diagnosis. This separation is required when
the request originates from the tray: a child left in the Overlay service's
coalition could be killed together with the old Overlay before it verifies the
new role generation. The worker persists its state and exact source/binary
digests, and only reports “latest version” after serve release matching and the
new Overlay/Board generation both pass. Restart never replaces tmux holders,
ttyd adapters or Agent drivers.

Crashes cannot create double writers:

- a board crash loses only the board view; server state and overlay continue;
- an overlay crash removes overlay windows and its managed peer/serve, matching
  the current desktop-owner lifecycle;
- while a verified old role exits, macOS may temporarily render that exact PID
  as `(stray-desktop)` before releasing its flock. The bounded replacement
  waiter treats only the previously captured PID as still exiting; an unknown
  holder remains an invariant failure and is never signalled;
- a replacement role process must acquire the role lock before binding its
  socket or hotkeys;
- both hosts report role, pid, binary identity and serve URL in diagnostics.

## Window policy

The board host sets `Regular` once during setup. It never calls an Accessory
transition. Hiding a non-fullscreen board hides only that window; a fullscreen
board is never hidden as part of Opt-1.

The overlay host sets `Accessory` once during setup. Its work surface always
uses the known-good activating NSPanel path. It never checks board focus or
fullscreen state and never changes application activation policy. Interaction
inside that surface, including the generated-image lightbox, does not dismiss
it. An actual application deactivation (`Cmd-Tab` or selecting another app)
does dismiss the visible surface through the explicit lifecycle owner.

The global pet is a separate transparent non-activating panel owned by Overlay.
It joins all Spaces, remains visible when another application is active and
loads only the bounded `/api/derived` tips projection. Its speech balloon is
visible without hover. Because the panel deliberately does not activate Stray,
its WKWebView must accept the first mouse event and its parent must retain the
interactive `NSPanel` subclass whose `canBecomeKeyWindow` returns true. Reclassing
it to plain `NSPanel` silently drops every WebKit pointer event. Cat/balloon/chat
clicks and the explicit native-delta drag path must remain usable while another app is active.
The `pet` window label must also be present in the local Tauri capability that
grants `get_base_url`, work-surface/dashboard opens and both drag commands; DOM
events without that IPC capability are visible but every interaction is inert.
Board and work-surface cockpit documents must not run a second pet or poller.

`make_*` and `configure_*` remain configuration-only. Explicit lifecycle
operations remain the only code allowed to show/order/focus native windows.

The native work-surface document also retains its transparent `surface-host`
mode across Card creation. The shared browser loading-stage helper must not
replace it with `board-surface-mode`: creating a sub-card previously exposed
the work surface's own dashboard DOM, making later Opt-1 summons look as if
they had raised the Board. The browser contract covers creation inside an
existing native surface, hidden dashboard chrome and transparent background;
it does not substitute for native window-order acceptance.

## Migration and compatibility

There is no data migration. Both hosts use the same base URL and the same
control-plane/workbench revisions.

During development, `STRAY_DESKTOP_ROLE=combined` may retain the old single
process topology as an explicit rollback mode. It is not allowed to run beside
either split role and is not the production target.

Production cutover is launcher/binary-only:

1. build one binary;
2. record its digest;
3. stop the old combined desktop process;
4. start the overlay entry point, which starts the matching board peer;
5. verify both role diagnostics and exactly one serve listener;
6. retain the prior binary/launch command for rollback.

## Acceptance matrix

Automated:

- role locks allow exactly one process per role and reject a second owner;
- role capability matrix rejects duplicate hotkey/window/serve ownership;
- bus validates version/size/action and deduplicates command ids;
- board-to-overlay and overlay-to-board command routing does not mutate state;
- one overlay plus one board still yields one serve listener;
- browser workbench/tab/resource tests remain unchanged and green.

Real macOS, on the exact candidate binary:

1. Make the board native fullscreen.
2. Move to a different application's fullscreen Space.
3. Press Opt-1: overlay appears on that Space without moving or unfullscreening
   the board.
4. Type Chinese, digits and shifted number-row symbols on first summon and
   after at least five hide/reopen cycles.
5. Hide by Opt-1, backdrop, close button and Cmd-Tab; none may switch to the
   board or a stale origin application. Opening and clicking a generated-image
   preview must keep the work surface visible.
6. Press Opt-3: the existing fullscreen board is selected without losing its
   fullscreen state.
7. Open a card terminal from the board: exactly one overlay tab appears and
   terminal/Agent driver counts do not increase beyond the existing contract.
8. Open/close a resource, switch cards and hide/reopen the overlay; no late
   child WebView may reappear.
9. Switch applications and Spaces: exactly one pet remains visible, its speech
   is readable without hover and the Board contains no duplicate pet.
10. Verify one serve PID, one board PID, one overlay PID, one owner per hotkey
   and matching build identities.

Failure of steps 1–6 blocks integration. Browser Playwright cannot substitute
for this native matrix.

## Cost and risks

The UI, server, SQLite schema and web workbench are reused. The main work is
host composition, command routing, launcher lifecycle and native acceptance.

Primary risks:

- launching two copies of one app bundle may expose LaunchServices differences
  in packaged builds even if direct debug binaries work;
- a peer launched from a different build would invalidate native results;
- careless compatibility fallback could recreate duplicate hotkeys or serve
  ownership;
- IPC retries could duplicate user intent unless command ids are deduplicated.

These risks are bounded by the role matrix, per-role locks, build identity
checks and an isolated native gate before production.

## Alternatives considered

### Keep switching one process between Regular and Accessory

Rejected. The policy is process-wide and current evidence shows the two native
contracts cannot be held simultaneously.

### Keep Regular and use only a non-activating panel

Rejected by the isolated Scheme-A trial: it can preserve the board Space but
cannot reliably own WebKit/IME input on another fullscreen Space.

### Replace the board's native fullscreen with a borderless maximized window

Deferred as a product compromise, not a correctness repair. It avoids the
dedicated Space but removes behavior the user explicitly values.

### Duplicate serve/cache per desktop process

Rejected. It violates DD-059, creates competing terminal supervisors and
reintroduces the ttyd kill/recreate ping-pong already documented in
`desktop/dev/run-real.sh`.

# stray testbox

A throwaway Docker container that runs stray against **any branch / sub-card's
code**, with real Codex and Claude CLIs plus copied local credentials, so
lifecycle and UI changes can be tested end-to-end without touching production.

It's an **environment** image — the stray code is bind-mounted at run time, so
switching branches needs no rebuild.

## Use

```sh
bash bin/stray-testbox                 # current worktree, real empty state, port 19876
bash bin/stray-testbox --code <path>   # test a specific worktree
bash bin/stray-testbox --port 19877    # choose another isolated port
bash bin/stray-testbox --seed          # 12-family / 27-Card visual scenario
bash bin/stray-testbox --snapshot /path/to/cache --work-map /tmp/analysis.json
                                        # sanitized real-data visual scenario
bash bin/stray-testbox --snapshot /path/to/cache --work-map /tmp/analysis.json --fresh-work-map
                                        # same Cards, no copied Work Map; AI starts from zero
bash bin/stray-testbox --rebuild       # refetch the claude binary + rebuild image
bash bin/stray-testbox --stop          # stop & remove (nothing persists)
```

Then open `http://localhost:<port>`. Code is mounted **read-only**:
- edit `cockpit.html` → just refresh the page (no-store hot reload),
- edit `serve.py` → re-run `stray-testbox`.

`--snapshot` is for high-fidelity prototype review against real scale. It reads
the source cache without changing it, then rebuilds a separate fixture with
only stable Card identity/hierarchy, mechanical activity, existing Card
summaries, Workbench order, and the supplied DD-060 Work Map. Runtime/Turn,
terminal ownership, transcripts, resources, and command authority are never
copied. The analysis file may remap Card families to logical projects; it must
stay outside Git when it contains user data.

Add `--fresh-work-map` when the supplied analysis is needed only to select and
sanitize the real Card snapshot. The launcher discards the copied derived Work
Map before first startup, so the isolated AI sees the Card/family facts and
summaries but receives no previous group names, memberships, ordering, or
manual work-line layout as an anchor.

## Requirements

- **macOS** with any Agent under test logged in. Claude credentials come from
  the login Keychain; Codex credentials come from `~/.codex/auth.json`.
- **Docker** (Desktop; uses `--network host` so the container shares your
  loopback + local proxy).
- Network: first run downloads the Linux `claude` binary from
  `downloads.claude.ai` (~220 MB, cached at `test/testbox/claude`, gitignored).
  If that host is unreachable, drop a matching `linux-<arch>` binary there
  manually and re-run.
- A local proxy in `HTTPS_PROXY` if your network needs one to reach
  `api.anthropic.com` (passed through to the container).

## How it works

`python:3.12-slim` plus pinned Agent/ttyd/tmux dependencies. At run time the
launcher bind-mounts `<code>/bin` read-only, then **copies** credentials and an
isolated cache into the stopped container before its first process starts.
`--stop` removes all test state; production cache and port 9876 are never used.

The container's tiny PID 1 supervisor also models a production serve-only
restart. This command restarts `serve.py` while keeping detached ttyd/tmux/Agent
processes alive:

```sh
docker kill --signal=HUP stray-testbox
```

Use that only in the disposable testbox. A normal serve exit still stops the
container; the supervisor does not hide crashes by restarting indefinitely.

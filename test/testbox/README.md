# claude-stray test-box

A throwaway Docker container that runs stray against **any branch / sub-card's
code**, with a real `claude` CLI + your credentials, so you can test a change
end-to-end (UI *and* AI: summaries, re-translation) and tear it down when done.

It's an **environment** image — the stray code is bind-mounted at run time, so
switching branches needs no rebuild.

## Use

```sh
bash bin/stray-testbox                 # test the current worktree (seeded mock cards)
bash bin/stray-testbox --code <path>   # test a specific worktree
bash bin/stray-testbox --port 9898     # different port (default 9899)
bash bin/stray-testbox --no-seed       # empty cache (no mock cards)
bash bin/stray-testbox --rebuild       # refetch the claude binary + rebuild image
bash bin/stray-testbox --stop          # stop & remove (nothing persists)
```

Then open `http://localhost:<port>`. Code is mounted **read-only**:
- edit `cockpit.html` → just refresh the page (no-store hot reload),
- edit `serve.py` → re-run `stray-testbox`.

## Requirements

- **macOS** with `claude` logged in — credentials are read from the login
  Keychain (`Claude Code-credentials`).
- **Docker** (Desktop; uses `--network host` so the container shares your
  loopback + local proxy).
- Network: first run downloads the Linux `claude` binary from
  `downloads.claude.ai` (~220 MB, cached at `test/testbox/claude`, gitignored).
  If that host is unreachable, drop a matching `linux-<arch>` binary there
  manually and re-run.
- A local proxy in `HTTPS_PROXY` if your network needs one to reach
  `api.anthropic.com` (passed through to the container).

## How it works

`python:3.12-slim` + the Linux `claude` binary baked in. At run time the
launcher: bind-mounts `<code>/bin` read-only, `docker run`s detached with
`--network host` + your proxy, then **copies** the OAuth credentials and the
seed cache *into* the container (no host file mounts) — so `--stop`
(`docker rm`) leaves nothing behind on the host.

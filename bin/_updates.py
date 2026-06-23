#!/usr/bin/env python3
"""Auto-update helpers for claude-stray.

The installed repo at REPO_ROOT (default ~/.claude-stray) is a plain
git clone. Updates are `git pull --ff-only`. Versions are git tags
(semver), so `git describe --tags --abbrev=0` is the canonical local
version string and the remote refs/tags/* set is the canonical remote.

Public API:
    check(force=False)         -> dict snapshot, also writes cache state
    pull_latest()              -> dict {ok, before, after, output}
    read_state()               -> dict (last check + version cache)
    compare_versions(a, b)     -> -1 / 0 / 1   (semver-ish, missing == oldest)
    summarize_changes(a, b)    -> short text (last N commit subjects on a..b)

Throttling is the caller's responsibility — `check()` always does the
fetch when called. `should_check()` exposes the 24-hour gate so
serve startup + the background thread can both use the same policy.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = REPO_ROOT / "cache" / "update_state.json"
CHECK_INTERVAL = timedelta(hours=24)
# Bound on how many commits to summarize when reporting "what changed".
MAX_LOG_LINES = 10
# Bound the git fetch / pull operations so a wedged remote doesn't
# block serve startup forever.
GIT_TIMEOUT_SECS = 25


# ---------- subprocess wrappers ---------------------------------------------


def _git(*args: str, timeout: int = GIT_TIMEOUT_SECS) -> tuple[int, str, str]:
    """Run a git command inside REPO_ROOT. Returns (rc, stdout, stderr).
    Never raises — failure modes (offline, not-a-repo, etc.) are
    expected and the caller decides what to do."""
    try:
        res = subprocess.run(
            ["git", "-C", str(REPO_ROOT), *args],
            capture_output=True, text=True, timeout=timeout,
        )
        return res.returncode, res.stdout.strip(), res.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", "git timed out"
    except Exception as e:
        return 1, "", str(e)


def is_git_repo() -> bool:
    rc, _, _ = _git("rev-parse", "--is-inside-work-tree", timeout=5)
    return rc == 0


def is_dirty() -> bool:
    """Working tree has uncommitted changes (excluding untracked)."""
    rc, out, _ = _git("status", "--porcelain", "-uno", timeout=5)
    return rc == 0 and bool(out.strip())


# ---------- version helpers -------------------------------------------------


_SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$")


def _parse(v: str) -> tuple[int, int, int] | None:
    """Return (major, minor, patch) or None if unparseable.
    Pre-release suffix is ignored for compare purposes."""
    if not v:
        return None
    m = _SEMVER.match(v.strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def compare_versions(a: str, b: str) -> int:
    """Return -1/0/1 for a<b / a==b / a>b. Unparseable -> oldest."""
    pa, pb = _parse(a), _parse(b)
    if pa is None and pb is None:
        return 0
    if pa is None:
        return -1
    if pb is None:
        return 1
    if pa == pb:
        return 0
    return -1 if pa < pb else 1


def local_version() -> str:
    """Most recent git tag reachable from HEAD. Empty string if none."""
    rc, out, _ = _git("describe", "--tags", "--abbrev=0", timeout=5)
    if rc == 0 and out:
        return out
    return ""


def fetch_remote_tags() -> bool:
    """git fetch --tags origin. Returns True on success."""
    rc, _, _ = _git("fetch", "--tags", "--quiet", "origin")
    return rc == 0


def remote_version() -> str:
    """Highest semver tag known to the local git after a fetch.

    Implementation: list refs/tags/*, parse semver, return the max.
    This works without internet once we've fetched."""
    rc, out, _ = _git("tag", "--list", "v*.*.*", "--sort=-v:refname", timeout=5)
    if rc != 0 or not out:
        return ""
    for line in out.splitlines():
        line = line.strip()
        if _parse(line):
            return line
    return ""


# ---------- state -----------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_state() -> dict:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def write_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    try:
        STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False),
                               encoding="utf-8")
    except OSError:
        pass  # state file is a hint, not load-bearing


def should_check(*, force: bool = False) -> bool:
    """24-hour throttle. Caller passes force=True to override (e.g.
    when the user explicitly invokes `stray --check-updates`)."""
    if force:
        return True
    st = read_state()
    last = st.get("last_checked_at")
    if not last:
        return True
    try:
        t = datetime.fromisoformat(last.replace("Z", "+00:00"))
    except ValueError:
        return True
    return datetime.now(timezone.utc) - t >= CHECK_INTERVAL


# ---------- public check + pull ---------------------------------------------


def check(*, force: bool = False, offline_ok: bool = True) -> dict:
    """Fetch remote tags (best-effort) and compute behind/ahead snapshot.

    Returns a dict:
        {
          "ok":          True if we have at least a local version,
          "online":      True if the fetch succeeded,
          "local":       "v0.7.0" or "",
          "remote":      "v0.7.0" or "",
          "behind":      True if local < remote (semver),
          "checked_at":  iso timestamp,
          "skipped":     True if throttled and force=False,
          "error":       str if anything went wrong,
        }

    Always writes the new state on a real check. On a throttled call
    (skipped=True) returns the previously-cached snapshot."""
    if not is_git_repo():
        return {"ok": False, "online": False, "local": "", "remote": "",
                "behind": False, "checked_at": _now_iso(),
                "skipped": False, "error": "not a git repo"}

    if not should_check(force=force):
        st = read_state()
        st["skipped"] = True
        return st

    local = local_version()
    online = fetch_remote_tags() if not offline_ok or True else False
    remote = remote_version()
    behind = (compare_versions(local, remote) < 0) if (local and remote) else False

    snap = {
        "ok": bool(local),
        "online": online,
        "local": local,
        "remote": remote,
        "behind": behind,
        "checked_at": _now_iso(),
        "skipped": False,
        "error": "" if (local or remote) else "no tags found locally or remotely",
    }
    # Preserve a last_skipped_at if the user said no in interactive prompt;
    # serve startup honors it to avoid pestering.
    prior = read_state()
    if prior.get("last_user_dismissed_at"):
        snap["last_user_dismissed_at"] = prior["last_user_dismissed_at"]
    snap["last_checked_at"] = snap["checked_at"]
    write_state(snap)
    return snap


def pull_latest(*, force: bool = False) -> dict:
    """Bring the working tree to the latest semver TAG — NOT main HEAD.
    fetch --tags, then fast-forward the current branch to that tag's commit,
    so we never pull unreleased commits sitting on main past the tag (the
    user's mental model: a new version = a new tag).

    force=True hard-resets to the tag, discarding any local changes (for
    throwaway / test machines that should always sit cleanly on the tag).
    Without force, a dirty tree or a non-fast-forward divergence is refused
    with a message that says exactly what to do."""
    if not is_git_repo():
        return {"ok": False, "error": "not a git repo"}
    fetch_remote_tags()
    target = remote_version()
    if not target:
        return {"ok": False, "error": "no version tag found on origin"}
    before = local_version() or _git("rev-parse", "--short", "HEAD")[1].strip()
    if force:
        rc, out, err = _git("reset", "--hard", target, timeout=60)
    elif is_dirty():
        return {"ok": False, "before": before, "dirty": True,
                "error": ("local has uncommitted changes — not updating. Commit/stash "
                          "them, or run `stray update --force` to discard and align to "
                          + target + ".")}
    else:
        # --ff-only: if the local branch has diverged we want a loud failure,
        # not a merge commit nobody asked for.
        rc, out, err = _git("merge", "--ff-only", target, timeout=60)
        if rc != 0:
            return {"ok": False, "before": before,
                    "output": (out + "\n" + err).strip(),
                    "error": ("can't fast-forward to " + target + " — your local branch "
                              "has diverged. Inspect with `git status` / `git log`, or run "
                              "`stray update --force` to reset to " + target + ".")}
    after = local_version() or _git("rev-parse", "--short", "HEAD")[1].strip()
    if rc != 0:
        return {"ok": False, "before": before, "after": after,
                "output": (out + "\n" + err).strip(), "error": err or "git failed"}
    # Refresh state so the dashboard reflects the new local immediately.
    snap = read_state()
    snap["local"] = after
    snap["behind"] = False
    snap["checked_at"] = _now_iso()
    snap["last_pulled_at"] = _now_iso()
    write_state(snap)
    return {"ok": True, "before": before, "after": after,
            "output": out.strip()}


def mark_user_dismissed() -> None:
    """User said 'no' at the interactive prompt. Don't re-ask for 24h."""
    st = read_state()
    st["last_user_dismissed_at"] = _now_iso()
    write_state(st)


def user_dismissed_recently() -> bool:
    st = read_state()
    last = st.get("last_user_dismissed_at")
    if not last:
        return False
    try:
        t = datetime.fromisoformat(last.replace("Z", "+00:00"))
    except ValueError:
        return False
    return datetime.now(timezone.utc) - t < CHECK_INTERVAL


# ---------- changelog excerpt -----------------------------------------------


def summarize_changes(before_ref: str, after_ref: str) -> list[str]:
    """Return up to MAX_LOG_LINES commit subjects between before..after.

    Quietly returns [] on any failure (refs might not exist, the
    remote tag set might be incomplete, etc.)."""
    rng = f"{before_ref}..{after_ref}"
    rc, out, _ = _git("log", "--oneline", "--no-decorate", rng, timeout=5)
    if rc != 0 or not out:
        return []
    lines = []
    for line in out.splitlines()[:MAX_LOG_LINES]:
        # strip the leading short SHA so it reads as a list of changes
        parts = line.split(" ", 1)
        lines.append(parts[1] if len(parts) > 1 else line)
    return lines


# ---------- serve-running probe (for the post-update hint) ------------------


def serve_running() -> bool:
    """True if a dashboard server is listening on a stray port. Used only to
    tailor the post-update hint (restart vs. just start) — never load-bearing."""
    import socket
    env = os.environ.get("STRAY_PORTS", "")
    ports = [int(p) for p in env.replace(",", " ").split()] if env else [9876, 9877, 9878]
    for p in ports:
        try:
            with socket.create_connection(("127.0.0.1", p), timeout=0.3):
                return True
        except OSError:
            continue
    return False


# ---------- CLI for `stray check-updates` / `update` / serve self-check -----


def _report_no_version(snap: dict) -> int:
    """Honest, cause-specific message when we can't determine a version —
    never the misleading 'up to date'."""
    if not is_git_repo():
        print("不是 git 安装,无法检查更新(stray 需通过 git clone 安装才能自更新)。")
        return 1
    if not snap.get("online"):
        print("无法检查更新:连不上 origin(离线?内网 / SSH 鉴权不通?)。")
        print(f"  本地版本: {snap.get('local') or '(未知)'}")
        return 1
    # online, but no tags anywhere
    print("未发现版本标签 —— 无法判断更新。请确认安装完整:`git fetch --tags origin`。")
    return 1


def cli_check(*, force: bool = True) -> int:
    snap = check(force=force)
    local = snap.get("local") or "(none)"
    remote = snap.get("remote")
    if not snap.get("online") or not remote:
        return _report_no_version(snap)
    if snap.get("behind"):
        print(f"有可用更新:  {local} → {remote}")
        for c in summarize_changes(local, remote):
            print(f"  · {c}")
        print("\n运行 `stray update` 安装。")
        return 0
    print(f"已是最新  ({local})")
    return 0


def cli_update(*, force: bool = False) -> int:
    snap = check(force=True)
    remote = snap.get("remote")
    if not snap.get("online") or not remote:
        return _report_no_version(snap)
    local = snap.get("local") or "(none)"
    if not snap.get("behind"):
        print(f"已是最新  ({local})")
        return 0
    print(f"更新中  {local} → {remote} …")
    for c in summarize_changes(local, remote):
        print(f"  · {c}")
    result = pull_latest(force=force)
    if not result.get("ok"):
        print(f"更新失败:{result.get('error')}")
        if result.get("output"):
            print(result["output"])
        return 1
    print(f"已更新  {result.get('before')} → {result.get('after')}。")
    # Per the design: update never restarts; it tells the user what to do,
    # and the hint depends on whether a server is actually running.
    if serve_running():
        print("后端改动需重启生效:`stray restart`(cockpit.html 刷新即新)。")
    else:
        print("`stray serve` 启动即新版本。")
    return 0


def cli_serve_check() -> int:
    """Called by `stray serve` on startup (interactive TTY only). Prints
    `<local> <remote>` and exits 0 ONLY when a fresh check (past the 24h
    throttle, not dismissed) finds the local behind — the bash wrapper then
    prompts [y/N]. Stays silent (no output) otherwise, so frequent restarts
    never re-fetch or re-nag."""
    if user_dismissed_recently():
        return 0
    snap = check(force=False)          # 24h throttle: skipped → cached snapshot
    if snap.get("skipped"):            # already checked within 24h → don't nag
        return 0
    if snap.get("behind") and snap.get("remote"):
        print(f"{snap.get('local')} {snap.get('remote')}")
    return 0


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "update":
        sys.exit(cli_update(force=("--force" in sys.argv[2:])))
    if cmd == "serve-check":
        sys.exit(cli_serve_check())
    if cmd == "dismiss":
        mark_user_dismissed()
        sys.exit(0)
    sys.exit(cli_check())

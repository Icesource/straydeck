"""DD-022 phase A: derive a session's code location (worktree / branch) MECHANICALLY
from its cwd via git — never from AI extraction (transcripts don't state the path, so
the AI could never reliably collect it; the cwd always can).

Standalone + dependency-free so it's unit-testable without importing serve.py.
"""
from __future__ import annotations

import os
import re
import subprocess
import time


def slugify(s: str) -> str:
    """A safe, semantic worktree/branch slug from a task name: lowercase, ascii
    [a-z0-9-], collapsed dashes, trimmed, ≤40 chars. '' if nothing usable
    (caller then lets `claude --worktree` auto-name)."""
    return re.sub(r"[^a-z0-9]+", "-", (s or "").strip().lower()).strip("-")[:40]


def _git_env():
    """Keep machine-readable Git diagnostics stable across macOS locales."""
    env = os.environ.copy()
    env["LANG"] = "C.UTF-8"
    env["LC_ALL"] = "C.UTF-8"
    env.pop("LANGUAGE", None)
    return env


def _git(cwd, *args, timeout=3):
    """Run `git -C cwd <args>`; return stripped stdout, or None on any failure."""
    try:
        r = subprocess.run(["git", "-C", cwd, *args],
                           capture_output=True, text=True, timeout=timeout,
                           env=_git_env())
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


def _git2(cwd, *args, timeout=3):
    """Like _git but returns (stdout|None, stderr) so callers can inspect WHY a
    command failed (e.g. tell a WIP-conflict FF refusal apart from a stale base)."""
    try:
        r = subprocess.run(["git", "-C", cwd, *args],
                           capture_output=True, text=True, timeout=timeout,
                           env=_git_env())
        if r.returncode == 0:
            return r.stdout.strip(), r.stderr
        return None, (r.stderr or "") + (r.stdout or "")
    except Exception as e:
        return None, str(e)


def compute_code_location(cwd: str):
    """Mechanically derive a card's code location from a cwd. Returns
        {"worktree": <toplevel dir>, "branch": <name>,
         "is_worktree": <bool>, "main_repo": <main checkout dir>}
    or None if cwd is not inside a git repo.

    is_worktree: a linked worktree's git-dir (…/.git/worktrees/<name>) differs from
    its git-common-dir (…/.git); the main checkout's are the same. main_repo is the
    parent of the common dir (…/.git → …)."""
    if not cwd or not os.path.isdir(cwd):
        return None
    # ONE `git rev-parse` instead of four. rev-parse answers several queries in a
    # single process, printing one line per option, in order. Four separate forks
    # cost ~4x — and under load a single git fork is ~80ms, so this was ~300ms per
    # card and /api/data (which does this for EVERY card) cold-started in ~13s.
    # (用户 2026-07-09:整个页面像挂了一样。实测 303ms → 76ms,输出逐字等价。)
    out = _git(cwd, "rev-parse", "--show-toplevel", "--absolute-git-dir",
               "--git-common-dir", "--abbrev-ref", "HEAD")
    lines = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
    if len(lines) < 4:
        return None
    top, git_dir, common, branch = lines[0], lines[1], lines[2], lines[3]
    if not top:
        return None
    if common and not os.path.isabs(common):
        common = os.path.abspath(os.path.join(cwd, common))
    is_wt = bool(git_dir and common
                 and os.path.abspath(git_dir) != os.path.abspath(common))
    main_repo = os.path.dirname(common) if common else top
    return {"worktree": top, "branch": branch,
            "is_worktree": is_wt, "main_repo": main_repo}


_CACHE: dict = {}      # cwd -> (epoch, code_location|None)
_TTL = 30.0            # branch/worktree change rarely; short TTL keeps git calls cheap


def code_location_for_cwd(cwd: str, _now=time.time):
    """Cached compute_code_location — git is shelled out at most once per cwd per TTL."""
    if not cwd:
        return None
    now = _now()
    ent = _CACHE.get(cwd)
    if ent and now - ent[0] < _TTL:
        return ent[1]
    info = compute_code_location(cwd)
    _CACHE[cwd] = (now, info)
    return info


def create_linked_worktree(main_repo: str, path: str, branch: str, timeout=20):
    """Create a linked worktree before an interactive Agent terminal is exposed.

    Returning success from /api/new-session while `git worktree add` is still
    buried inside ttyd means the operation may never run if the browser has not
    attached yet. Keep this mechanical prerequisite synchronous and report its
    real error to the caller. Returns ``(ok, error, created_now)``.
    """
    if os.path.isdir(path):
        info = compute_code_location(path)
        if info and os.path.realpath(info["main_repo"]) == os.path.realpath(main_repo):
            return True, "", False
        return False, "target exists but is not a linked worktree", False
    try:
        first = subprocess.run(
            ["git", "-C", main_repo, "worktree", "add", "-b", branch, path],
            capture_output=True, text=True, timeout=timeout)
        if first.returncode == 0:
            return True, "", True
        # A retry with the existing branch handles a previous partial create or
        # a branch kept after an intentionally removed worktree.
        second = subprocess.run(
            ["git", "-C", main_repo, "worktree", "add", path, branch],
            capture_output=True, text=True, timeout=timeout)
        if second.returncode == 0:
            return True, "", True
        error = (second.stderr or second.stdout or first.stderr or first.stdout).strip()
        return False, error or "git worktree add failed", False
    except Exception as exc:
        return False, str(exc), False


_MERGE_CACHE: dict = {}   # (worktree_path, target_branch) -> (tip, index_mtime, ts, result)
_MERGE_TTL = 8.0          # wall-clock ceiling so UNCOMMITTED edits surface too


def _other_refs(main_repo: str, branch: str, roots: tuple[str, ...],
                *, contains: str | None = None) -> list[str]:
    """Return refs in ``roots`` except the sub-card's own local branch."""
    args = ["for-each-ref", "--format=%(refname)"]
    if contains:
        args.append("--contains=" + contains)
    args.extend(roots)
    out = _git(main_repo, *args) or ""
    own = "refs/heads/" + branch
    return [
        ref.strip() for ref in out.splitlines()
        if ref.strip() and ref.strip() != own and not ref.strip().endswith("/HEAD")
    ]


def _ahead_of_refs(main_repo: str, tip: str, refs: list[str]) -> int:
    if not refs:
        out = _git(main_repo, "rev-list", "--count", tip)
        try:
            return int((out or "0").strip() or "0")
        except ValueError:
            return 0
    out = _git(main_repo, "rev-list", "--count", tip, "--not", *refs)
    try:
        return int((out or "0").strip() or "0")
    except ValueError:
        return 0


def merge_status(main_repo: str, worktree: str, branch: str,
                 target_branch: str | None = None, _now=time.time,
                 force: bool = False):
    """Describe merge state separately from durable delivery and worktree dirt.

    Returns {merged, pushed, delivered, ahead, local_ahead, target_ahead,
    target_branch, dirty} or None.
      - merged: the tip is contained in the recorded merge-back target. Legacy
        cards without a target retain the old any-other-local-branch fallback.
      - pushed: the tip is contained in a remote-tracking ref.
      - delivered: the tip is contained in any other local/remote ref. More
        specific merged/pushed facts take display precedence.
      - ahead: commits unreachable from every other local/remote ref (what
        destructive close would lose).
      - local_ahead: commits not in another local branch (what merge-back can
        still preserve under the legacy model).
      - target_ahead: commits in the child but not its recorded target; this is
        the exact merge-button/merged-state fact. None for legacy/missing refs.
      - dirty:  uncommitted changes in the worktree (lost on `worktree remove`).
    Cache invalidates on tip move (a commit), on .git mtime change, OR after
    _MERGE_TTL seconds — the last is essential: UNCOMMITTED edits move neither
    the tip nor .git, so a pure (tip, mtime) key would let `dirty` go stale
    forever. With the 3s poll this still re-shells git at most ~once / 8s per
    actively-edited sub-card."""
    if not (main_repo and worktree and branch):
        return None
    tip = _git(main_repo, "rev-parse", "--verify", "--quiet", branch)
    if not tip:
        return None
    try:
        idx_mtime = os.path.getmtime(os.path.join(worktree, ".git"))
    except OSError:
        idx_mtime = 0.0
    now = _now()
    target_branch = (target_branch or "").strip()
    cache_key = (worktree, target_branch)
    cached = _MERGE_CACHE.get(cache_key)
    if (not force and cached and cached[0] == tip and cached[1] == idx_mtime
            and now - cached[2] < _MERGE_TTL):
        return cached[3]
    local_roots = ("refs/heads",)
    remote_roots = ("refs/remotes",)
    local_refs = _other_refs(main_repo, branch, local_roots)
    remote_refs = _other_refs(main_repo, branch, remote_roots)
    local_contains = _other_refs(
        main_repo, branch, local_roots, contains=tip)
    remote_contains = _other_refs(
        main_repo, branch, remote_roots, contains=tip)
    local_ahead = _ahead_of_refs(main_repo, tip, local_refs)
    ahead = _ahead_of_refs(main_repo, tip, local_refs + remote_refs)
    target_ref = "refs/heads/" + target_branch if target_branch else ""
    target_exists = bool(
        target_ref
        and _git(main_repo, "rev-parse", "--verify", "--quiet", target_ref)
    )
    target_ahead = (_ahead_of_refs(main_repo, tip, [target_ref])
                    if target_exists else None)
    # 含未跟踪文件(不要 -uno):未保存的变更也是变更 —— worktree remove 同样会
    # 丢掉它们,且必须和关闭守卫(同样数 ??)用同一把尺子,否则出现「徽章
    # ✓已合并、点 × 却拦未提交」的自相矛盾(真实案例:一个 fftest 未跟踪目录)。
    dirty = bool((_git(worktree, "status", "--porcelain") or "").strip())
    result = {
        "merged": (target_ahead == 0 if target_exists
                   else (bool(local_contains) or local_ahead == 0)
                   if not target_branch else False),
        "pushed": bool(remote_contains),
        "delivered": bool(local_contains or remote_contains),
        "ahead": ahead,
        "local_ahead": local_ahead,
        "target_ahead": target_ahead,
        "target_branch": target_branch or None,
        "target_exists": target_exists if target_branch else None,
        "dirty": dirty,
    }
    _MERGE_CACHE[cache_key] = (tip, idx_mtime, now, result)
    return result

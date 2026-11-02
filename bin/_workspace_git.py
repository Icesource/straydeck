"""Bounded Git operations for one manifest repository; reads never refresh the index."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from _workspace_manifest import WorkspaceError, remote_key, safe_path


def git(path, *args, timeout=10, optional=False):
    env = dict(os.environ, LC_ALL="C", GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    for key in list(env):
        if key in {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                   "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"}:
            env.pop(key)
    try:
        done = subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(path), *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise WorkspaceError(f"Git 检查失败：{error}", "git_unavailable") from error
    if done.returncode:
        if optional:
            return None
        raise WorkspaceError(done.stderr.decode("utf-8", "replace").strip()[-1500:]
                             or "Git 命令失败", "git_failed")
    return done.stdout.decode("utf-8", "replace")


def identity(path, url=None):
    path = Path(path).resolve()
    top = git(path, "rev-parse", "--show-toplevel").strip()
    if Path(top).resolve() != path:
        raise WorkspaceError(f"目录不是独立 Git 仓库：{path}", "path_conflict")
    urls = (git(path, "config", "--get-regexp", r"^remote\..*\.url$", optional=True) or "").splitlines()
    remotes = [row.split(" ", 1)[1] for row in urls if " " in row]
    if url and not any(remote_key(candidate) == remote_key(url) for candidate in remotes):
        raise WorkspaceError(f"仓库地址不匹配：{path}", "remote_conflict")
    git_dir = Path(git(path, "rev-parse", "--absolute-git-dir").strip()).resolve()
    return {"path": str(path), "git_dir": str(git_dir),
            "device": git_dir.stat().st_dev, "inode": git_dir.stat().st_ino}


def head(path):
    sha = git(path, "rev-parse", "--verify", "HEAD").strip()
    branch = git(path, "symbolic-ref", "--short", "-q", "HEAD", optional=True)
    return {"sha": sha, "branch": branch.strip() if branch else None}


def upstream(path, url, branch=None):
    """Capture a source branch's remote tip, never substitute its local HEAD."""
    branch = branch or head(path)["branch"]
    if not branch:
        return None
    ref = "refs/heads/" + branch
    rows = git(path, "for-each-ref", "--format=%(refname)%00%(upstream:remotename)%00%(upstream:remoteref)%00%(upstream)", ref)
    row = next((r.split("\0") for r in rows.splitlines() if r.split("\0")[0] == ref), None)
    if not row:
        return None
    _, remote, remote_ref, local_ref = row
    if not remote or remote == "." or not remote_ref.startswith("refs/heads/"):
        return None
    remote_url = git(path, "remote", "get-url", remote).strip()
    if remote_key(remote_url) != remote_key(url):
        return None
    sha = git(path, "rev-parse", "--verify", local_ref + "^{commit}", optional=True)
    return {"branch": remote_ref.removeprefix("refs/heads/"), "sha": sha.strip() if sha else None}


def has_upstream(path, branch):
    # Preserve even a manually configured upstream whose ref is not fetched yet.
    return any(git(path, "config", "--get", f"branch.{branch}.{key}", optional=True)
               for key in ("remote", "merge"))


def ensure_upstream(path, url, branch, tracking, *, source=None):
    """Fill missing tracking config; fetching observed refs never moves local HEAD."""
    if not tracking or has_upstream(path, branch):
        return
    if remote_key(git(path, "remote", "get-url", "origin").strip()) != remote_key(url):
        return
    remote_branch = tracking["branch"]
    ref = "refs/remotes/origin/" + remote_branch
    if (source and Path(source).is_dir() and tracking.get("sha")
            and not git(path, "rev-parse", "--verify", ref, optional=True)):
        # This SHA came from the source's remote-tracking ref, not its unpublished
        # commits. Import locally so inheritance does not require network access.
        git(path, "fetch", "--no-tags", "--", str(source),
            f"{tracking['sha']}:{ref}", timeout=180)
    git(path, "config", f"branch.{branch}.remote", "origin")
    git(path, "config", f"branch.{branch}.merge", "refs/heads/" + remote_branch)


def status(path, base=None):
    current = head(path)
    raw = git(path, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    records = iter(raw.split("\0"))
    files = []
    for record in records:
        if not record:
            continue
        xy, name = record[:2], record[3:]
        previous = next(records, "") if "R" in xy or "C" in xy else None
        conflict = xy in {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}
        files.append({"path": name, "previous_path": previous, "xy": xy,
                      "staged": xy[0] not in " ?", "unstaged": xy[1] not in " ?",
                      "untracked": xy == "??", "conflict": conflict})
    upstream = (git(path, "for-each-ref", "--format=%(upstream:short)",
                    "refs/heads/" + current["branch"]).strip() if current["branch"] else None)
    ahead = behind = None
    if upstream and git(path, "rev-parse", "--verify", "@{upstream}", optional=True):
        counts = git(path, "rev-list", "--left-right", "--count", "HEAD...@{upstream}").split()
        ahead, behind = map(int, counts)
    base_ahead = None
    if base and git(path, "cat-file", "-e", base + "^{commit}", optional=True) is not None:
        base_ahead = int(git(path, "rev-list", "--count", base + "..HEAD").strip())
    return {"state": "ready", **current, "dirty": bool(files), "files": files,
            "changed_files": len(files), "conflicts": sum(f["conflict"] for f in files),
            "upstream": upstream.strip() if upstream else None,
            "ahead": ahead, "behind": behind, "base_ahead": base_ahead}


def diff(path, name, staged=False):
    target = safe_path(path, name)
    files = status(path)["files"]
    entry = next((f for f in files if f["path"] == name), None)
    if not entry:
        raise WorkspaceError("文件不在当前变更列表中，请刷新", "file_changed")
    if entry["untracked"]:
        if staged:
            return ""
        if not target.is_file() or target.is_symlink():
            return "该条目不是可预览的普通文件。"
        with target.open("rb") as stream:
            content = stream.read(200001)
        if len(content) > 200000 or b"\0" in content:
            return "二进制或大于 200 KB 的文件，请在本地查看。"
        return "".join("+" + line for line in content.decode("utf-8", "replace").splitlines(keepends=True))
    args = ["diff", "--no-ext-diff", "--no-textconv"]
    if staged:
        args.append("--cached")
    result = git(path, *args, "--", name)
    return result[:200000] + ("\n… diff 已截断，请在本地查看完整内容。" if len(result) > 200000 else "")


def prepare(path, url, branch, *, source=None, sha=None, base=None, tracking=None):
    """Import source objects into a self-contained repo without inventing origin refs."""
    git(path, "init", "--quiet")
    git(path, "remote", "add", "origin", url)
    if source and sha:
        git(path, "fetch", "--no-tags", "--", str(source), sha, timeout=180)
    else:
        if not base or git(path, "check-ref-format", "--branch", base, optional=True) is None:
            raise WorkspaceError("首次启用需要明确的远端分支", "base_required", 400)
        git(path, "fetch", "--no-tags", "origin",
            f"refs/heads/{base}:refs/remotes/origin/{base}", timeout=180)
        sha = git(path, "rev-parse", "--verify", f"refs/remotes/origin/{base}^{{commit}}").strip()
        tracking = {"branch": base}
    git(path, "checkout", "--quiet", "-b", branch, sha, timeout=120)
    ensure_upstream(path, url, branch, tracking, source=source)
    return head(path)


def outside_copy(path, sha, source=None, deleting_root=None):
    """A clone's own branches/stash vanish with the clone; only outside copies count."""
    remote = git(path, "for-each-ref", "--format=%(refname)", "--contains=" + sha, "refs/remotes")
    if remote.strip():
        return True
    if source and Path(source).is_dir():
        source = Path(source).resolve()
        if deleting_root and source.is_relative_to(Path(deleting_root).resolve()):
            return False
        if git(source, "cat-file", "-e", sha + "^{commit}", optional=True) is not None:
            refs = git(source, "for-each-ref", "--format=%(refname)", "--contains=" + sha,
                       "refs/heads", "refs/remotes")
            return bool(refs.strip())
    return False


def cleanup_reasons(path, source=None, deleting_root=None):
    """Unknown/errors propagate; callers must never turn a failed check into clean."""
    state = status(path)
    reasons = []
    if state["dirty"]:
        reasons.append("有未提交或未跟踪文件")
    if git(path, "rev-parse", "--verify", "refs/stash", optional=True):
        reasons.append("有尚未取出的 stash")
    tips = set(git(path, "for-each-ref", "--format=%(objectname)", "refs/heads").split())
    tips.add(state["sha"])
    if any(not outside_copy(path, sha, source, deleting_root) for sha in tips):
        reasons.append("有提交尚无副本外的分支保存证据")
    return reasons

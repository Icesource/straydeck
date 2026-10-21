"""Supplementary repository definitions and bounded, read-only discovery.

Definitions are shared by a Card family; checkout paths and Git state remain
owned by each Card. These helpers never write project files or clone repositories.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from _workspace_manifest import WorkspaceError, relative_path, remote_key, safe_path


def migrate(con):
    con.execute("""CREATE TABLE IF NOT EXISTS workspace_extras (
        family_id TEXT NOT NULL REFERENCES cards(id), repo_id TEXT NOT NULL,
        remote_key TEXT NOT NULL, definition_json TEXT NOT NULL,
        PRIMARY KEY(family_id, repo_id), UNIQUE(family_id, remote_key)
    )""")


def definition(url):
    """Stable identity and portable path; do not let URL spelling choose a cwd."""
    key = remote_key(url)
    parsed = urlparse(url) if "://" in url else None
    if parsed and (parsed.password or (parsed.scheme in ("http", "https") and parsed.username)):
        raise WorkspaceError("仓库地址不能包含凭据，请使用 Git 凭据管理器", "invalid_repository_url", 400)
    if parsed and parsed.scheme == "file" and (parsed.netloc or parsed.query or parsed.fragment):
        raise WorkspaceError("本地仓库需要明确的本机路径", "invalid_repository_url", 400)
    if key.startswith("file:"):
        parts = ["local", *Path(key[5:]).parts[1:]]
    else:
        host, *parts = key.split("/")
        parts = [host, *parts]
    # Reject encoded traversal too. Quoting keeps punctuation/case distinct;
    # the owner additionally rejects case-folded collisions on macOS volumes.
    if len(parts) < 2 or any(unquote(p).casefold() in ("", ".", "..", ".git")
                            or "/" in unquote(p) or "\\" in unquote(p)
                            or any(ord(c) < 32 for c in unquote(p)) for p in parts):
        raise WorkspaceError("仓库地址包含无效目录", "invalid_repository_url", 400)
    path = relative_path("external/" + "/".join(quote(p, safe="._-") for p in parts))
    repo_id = "extra:" + hashlib.sha256(key.encode()).hexdigest()[:24]
    return repo_id, key, {"path": path, "url": url, "supplemental": True, "name": parts[-1]}


def overlaps(left, right):
    left, right = left.casefold(), right.casefold()
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


def discover(root, known_paths, limit=2000):
    """Find root-level and external repos without walking product source trees.

    This is an explicit workspace read, never a hook or dashboard hot path.
    Discovery is evidence only. Adoption revalidates the remote and directory.
    """
    root = Path(root)
    found, errors = [], []
    known = {str(Path(p)) for p in known_paths}
    try:
        pending = sorted(root.iterdir(), reverse=True)
    except OSError as error:
        return [], [f"无法检查工作区目录：{error}"]
    visited = 0
    while pending:
        path = pending.pop()
        if path.name.startswith(".") or path.is_symlink() or not path.is_dir():
            continue
        visited += 1
        if visited > limit:
            errors.append("补充仓库发现达到目录上限；可用 --adopt 显式指定其他已有目录")
            break
        try:
            relative = path.relative_to(root).as_posix()
            safe_path(root, relative)
            if (path / ".git").exists():
                if str(path) not in known:
                    found.append({"path": relative, "absolute_path": str(path)})
                continue
            if relative == "external" or relative.startswith("external/"):
                pending.extend(sorted(path.iterdir(), reverse=True))
        except (OSError, WorkspaceError) as error:
            errors.append(str(error))
    return found, errors

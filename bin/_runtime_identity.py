"""Release identity for long-running Stray processes.

Git HEAD alone is insufficient during local development: a process can keep
serving an older in-memory module graph while the same worktree has newer dirty
files on disk.  This module fingerprints the small set of files that define the
serve/workbench runtime and records the fingerprint once, at process start.

It is intentionally stdlib-only and side-effect free until ``persist`` is
called by the real serve startup boundary.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


RUNTIME_SOURCE_FILES = (
    "bin/serve.py",
    "bin/_runtime_identity.py",
    "bin/_control_plane.py",
    "bin/_context_library.py",
    "bin/_context_api.py",
    "bin/_context_publish.py",
    "bin/_context_draft.py",
    "bin/context-ui.js",
    "bin/context-ui.css",
    "bin/_attention.py",
    "bin/_driver_identity.py",
    "bin/_subcard_api.py",
    "bin/_subcard_fork.py",
    "bin/_fork_sessions.py",
    "bin/_card_activity.py",
    "bin/_workspace_manifest.py",
    "bin/_workspace_git.py",
    "bin/_workspace_extras.py",
    "bin/_card_workspace.py",
    "bin/_workspace_api.py",
    "bin/_workspace_projects.py",
    "bin/project-ide-ui.js",
    "bin/workspace-ui.js",
    "bin/workspace-ui.css",
    "bin/_fork_api.py",
    "bin/_fork_launcher.py",
    "bin/fork-sessions-ui.js",
    "bin/subcard-lifecycle-ui.js",
    "bin/_resource_inbox.py",
    "bin/_resource_inbox_api.py",
    "bin/_resource_inbox_runtime.py",
    "bin/_resource_watch_provider.py",
    "bin/resource-inbox-ui.js",
    "bin/_terminal_supervisor.py",
    "bin/_session_recovery.py",
    "bin/cockpit.html",
    "bin/workbench-state.js",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def source_identity(repo_root: os.PathLike[str] | str) -> dict[str, Any]:
    root = Path(repo_root).resolve()
    digest = hashlib.sha256()
    newest_mtime_ns = 0
    files: list[str] = []
    for relative in RUNTIME_SOURCE_FILES:
        path = root / relative
        digest.update(relative.encode())
        digest.update(b"\0")
        try:
            data = path.read_bytes()
            stat = path.stat()
        except OSError:
            digest.update(b"<missing>")
            continue
        digest.update(data)
        newest_mtime_ns = max(newest_mtime_ns, int(stat.st_mtime_ns))
        files.append(relative)
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=2, check=False,
        )
        repo_head = result.stdout.strip() if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        repo_head = ""
    return {
        "repo_head": repo_head or None,
        "source_digest": digest.hexdigest(),
        "source_newest_mtime_ns": newest_mtime_ns,
        "source_files": files,
    }


def process_identity(repo_root: os.PathLike[str] | str, *,
                     component: str, schema_supported: int | None = None) -> dict[str, Any]:
    identity = {
        "component": component,
        "pid": os.getpid(),
        "started_at": _utc_now(),
        "python": sys.version.split()[0],
        **source_identity(repo_root),
    }
    if schema_supported is not None:
        identity["control_plane_schema_supported"] = int(schema_supported)
    return identity


def persist(path: os.PathLike[str] | str, identity: dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + f".{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(identity, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(target)

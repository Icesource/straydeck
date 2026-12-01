#!/usr/bin/env python3
"""Install/remove only Stray's marked context, preserving other user instructions."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import time
import tempfile


START = "<!-- claude-stray:resource-prompt START -->"
END = "<!-- claude-stray:resource-prompt END -->"
BODY = """## Stray

For coding/design conventions, search `stray context search "<task topic>" --applicable --json`
and read relevant rules with `stray context read <id> --json`. Use the
`stray-context` skill to save rules when the user asks to distill discussions.

Stray manages Claude Code and Codex Cards, conversations and terminals. Use the
installed `stray` skill for management, `stray-subcard` for one delegated task,
`stray-subcards` for an agreed split, and `stray-progress` for child progress.
Create a requested dashboard sub-card with `stray spawn "<task>" --name <slug>`
from the parent session; built-in sub-agents are not Stray sub-cards. Existing
user authorization carries into the child. `stray subtasks` reads progress;
`stray send <session_id> "<text>"` relays an explicitly requested message.
Use these on demand, without an autonomous polling/coordination loop.

When producing or referencing an MR/PR, CR, issue, deployment or release, include
its known full URL; for a created or substantially edited document, include its
full path. Never invent a URL. Resource details are read on demand, not repeatedly
injected into every prompt. Closing a terminal view does not delete its Card.
"""


def update(path: Path, *, remove: bool = False, start=START, end=END, body=BODY) -> None:
    path = path.resolve()
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    if start in old or end in old:
        if old.count(start) != 1 or old.count(end) != 1 or old.index(end) < old.index(start):
            raise ValueError(f"Incomplete or duplicate Stray context markers: {path}")
        begin, finish = old.index(start), old.index(end) + len(end)
        new = old[:begin] + ("" if remove else f"{start}\n{body}{end}") + old[finish:]
    elif remove:
        return
    else:
        separator = "" if not old or old.endswith("\n\n") else "\n" if old.endswith("\n") else "\n\n"
        new = old + separator + f"{start}\n{body}{end}\n"
    if new == old:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name(f"{path.name}.stray-backup-{time.time_ns()}"))
    if (path.read_text(encoding="utf-8") if path.exists() else "") != old:
        raise ValueError(f"Instructions changed while saving: {path}")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(new)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            os.chmod(temporary, path.stat().st_mode & 0o777)
        os.replace(temporary, path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()
    print(f"[ok] {'removed' if remove else 'installed'} Stray context: {path}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--remove", action="store_true")
    args = parser.parse_args()
    codex_dir = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    override = codex_dir / "AGENTS.override.md"
    codex_file = override if override.exists() and override.read_text(encoding="utf-8").strip() else codex_dir / "AGENTS.md"
    paths = [Path.home() / ".claude" / "CLAUDE.md", codex_file]
    if args.remove:
        paths = [paths[0], codex_dir / "AGENTS.md", override]
    for path in paths:
        update(path, remove=args.remove)
        if args.remove:
            update(path, remove=True, start="<!-- stray:context-library START -->", end="<!-- stray:context-library END -->")


if __name__ == "__main__":
    main()

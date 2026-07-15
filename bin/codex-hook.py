#!/usr/bin/env python3
"""Single stdin owner for stray's Codex hook chain.

SessionStart/Stop go through refresh-bg.sh (live state + location + detached AI
pipeline). UserPromptSubmit/PermissionRequest only update cheap live state; on a
prompt submit we also emit the existing parent/resource context to Codex.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PAYLOAD = sys.stdin.read()


def run(argv, *, env=None, emit=False) -> None:
    try:
        r = subprocess.run(argv, input=PAYLOAD, text=True, capture_output=True,
                           timeout=8, env=env)
        if emit and r.stdout:
            sys.stdout.write(r.stdout)
    except Exception:
        pass


def main() -> int:
    try:
        payload = json.loads(PAYLOAD or "{}")
    except Exception:
        payload = {}
    event = payload.get("hook_event_name") or payload.get("source") or ""
    if event in ("SessionStart", "Stop"):
        env = os.environ.copy()
        env["STRAY_AGENT"] = "codex"
        run(["bash", str(REPO_ROOT / "bin" / "refresh-bg.sh")], env=env)
    else:
        run([sys.executable, str(REPO_ROOT / "bin" / "live-state.py"),
             "--agent", "codex"])
    if event == "UserPromptSubmit":
        run([sys.executable, str(REPO_ROOT / "bin" / "subcard-context.py")], emit=True)
        run([sys.executable, str(REPO_ROOT / "bin" / "resource-context.py")], emit=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

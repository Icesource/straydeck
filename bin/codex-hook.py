#!/usr/bin/env python3
"""Single stdin owner for stray's Codex hook chain.

SessionStart/Stop go through refresh-bg.sh (live state + location + detached AI
pipeline). UserPromptSubmit/PermissionRequest/SessionEnd only update cheap live
state; on a prompt submit we also emit the existing parent context to Codex.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "bin"))
import _hook_runtime

PAYLOAD: str | None = None


def run(argv, *, env=None) -> str:
    try:
        # SessionStart/Stop only. Keep subprocess off the input-critical
        # UserPromptSubmit import path.
        import subprocess
        r = subprocess.run(argv, input=PAYLOAD or "", text=True, capture_output=True,
                           timeout=8, env=env)
        return r.stdout or ""
    except Exception:
        return ""


def user_prompt_output(contexts: list[str]) -> str:
    context = "\n\n".join(part.strip() for part in contexts if part.strip())
    if not context:
        return ""
    return json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": context,
        }
    }, ensure_ascii=False)


def main() -> int:
    global PAYLOAD
    if PAYLOAD is None:
        PAYLOAD = sys.stdin.read()
    try:
        payload = json.loads(PAYLOAD or "{}")
    except Exception:
        payload = {}
    event = payload.get("hook_event_name") or payload.get("source") or ""
    if event in ("SessionStart", "Stop"):
        env = os.environ.copy()
        env["STRAY_AGENT"] = "codex"
        env["STRAY_HOOK_DRIVER_PID"] = str(os.getppid())
        run(["bash", str(REPO_ROOT / "bin" / "refresh-bg.sh")], env=env)
    else:
        contexts = _hook_runtime.dispatch(payload, "codex")
    if event == "UserPromptSubmit":
        output = user_prompt_output(contexts)
        if output:
            sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""SessionStart/Stop entrypoint: location + live state in one process."""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _hook_runtime


def main() -> int:
    payload = _hook_runtime.decode(sys.stdin.read())
    sid = _hook_runtime.dispatch_lifecycle(
        payload, os.environ.get("STRAY_AGENT") or "claude")
    if sid:
        sys.stdout.write(sid)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit(0)

#!/usr/bin/env python3
"""Claude hook entrypoint: one stdin read, one interpreter, plain context."""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _hook_runtime


def main() -> int:
    payload = _hook_runtime.decode(sys.stdin.read())
    contexts = _hook_runtime.dispatch(
        payload, os.environ.get("STRAY_AGENT") or "claude")
    if contexts:
        sys.stdout.write("\n".join(part.strip() for part in contexts) + "\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        raise SystemExit(0)

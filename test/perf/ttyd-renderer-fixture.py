#!/usr/bin/env python3
"""Deterministic interactive workload for the ttyd renderer benchmark.

The fixture deliberately does not know which renderer is under test.  Both
DOM and Canvas receive the same bytes through the same ttyd/PTTY boundary.
"""

from __future__ import annotations

import sys


def _bulk(token: str, lines: int) -> None:
    rows = []
    for index in range(lines):
        colour = 31 + (index % 6)
        rows.append(
            f"\x1b[{colour}m{index:04d}\x1b[0m "
            f"worker={index % 17:02d} phase={'render' if index % 3 else 'parse'} "
            f"path=/workspace/stray/component/{index % 97:02d}/file-{index:04d}.rs "
            f"delta=+{index % 43}/-{index % 11} "
            f"{'· deterministic terminal transcript ' * 2}\r\n"
        )
    rows.append(f"STRAY_BENCH_BULK_DONE {token}\r\n")
    sys.stdout.write("".join(rows))
    sys.stdout.flush()


def main() -> int:
    sys.stdout.write("STRAY_BENCH_READY\r\nbench> ")
    sys.stdout.flush()
    for raw in sys.stdin:
        command = raw.strip()
        if command.startswith("ECHO "):
            token = command[5:].strip()
            sys.stdout.write(f"STRAY_BENCH_ECHO {token}\r\nbench> ")
        elif command.startswith("BULK "):
            parts = command.split()
            token = parts[1] if len(parts) > 1 else "missing"
            try:
                lines = max(1, min(int(parts[2]), 20_000))
            except (IndexError, ValueError):
                lines = 4_000
            _bulk(token, lines)
            sys.stdout.write("bench> ")
        elif command == "EXIT":
            sys.stdout.write("STRAY_BENCH_EXIT\r\n")
            sys.stdout.flush()
            return 0
        else:
            sys.stdout.write(f"STRAY_BENCH_UNKNOWN {command}\r\nbench> ")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""
Cost / rate-alarm helper — minimal version for serve.py console output.

Reads cache/cost_log.jsonl and computes:
  - today_calls, today_cost          (sum of cost_usd where at startswith today_iso)
  - window_calls, window_cost        (last RATE_WINDOW_S, default 300s = 5min)

Classifies overall state into a level:
  ok    — within all warn thresholds
  warn  — over a warn threshold
  halt  — over a halt threshold (reported but NOT auto-engaged here;
          full circuit-breaker engagement is DD-004's job)

The full DD-004 (daily cap auto-engage + dashboard banner) builds on
top of this — its `/api/health` endpoint will reuse `snapshot()` and
its banner will read the same fields.

CLI:
  python3 bin/_cost_alarm.py             # print JSON snapshot
  python3 bin/_cost_alarm.py --watch     # tail-like, print on change

Thresholds (env-overridable):
  CLAUDE_WORKTREE_DAILY_WARN_USD   default 2.00
  CLAUDE_WORKTREE_DAILY_HALT_USD   default 10.00
  CLAUDE_WORKTREE_RATE_WINDOW_S    default 300
  CLAUDE_WORKTREE_RATE_WARN        default 15  (calls in window)
  CLAUDE_WORKTREE_RATE_HALT        default 40  (calls in window)
"""

from __future__ import annotations

import bisect
import json
import os
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
COST_LOG = REPO_ROOT / "cache" / "cost_log.jsonl"
_LOG_CACHE = {
    "signature": None,
    "day": None,
    "today_calls": 0,
    "today_cost": 0.0,
    "by_layer": {},
    "window_epochs": [],
    "window_prefix_costs": [0.0],
}
_LOG_CACHE_LOCK = threading.Lock()


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _thresholds() -> dict:
    return {
        "daily_warn_usd": _env_float("CLAUDE_WORKTREE_DAILY_WARN_USD", 2.00),
        "daily_halt_usd": _env_float("CLAUDE_WORKTREE_DAILY_HALT_USD", 10.00),
        "rate_window_s": _env_int("CLAUDE_WORKTREE_RATE_WINDOW_S", 300),
        "rate_warn": _env_int("CLAUDE_WORKTREE_RATE_WARN", 15),
        "rate_halt": _env_int("CLAUDE_WORKTREE_RATE_HALT", 40),
    }


def _cost_log_signature() -> tuple:
    try:
        stat = COST_LOG.stat()
        return (str(COST_LOG), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return (str(COST_LOG), None, None)


def _read_today_costs(today_iso: str) -> dict:
    """Parse the append-only ledger into a compact daily/window index."""
    today_calls = 0
    today_cost = 0.0
    by_layer: dict[str, list] = {}
    window_entries: list[tuple[float, float]] = []
    if COST_LOG.exists():
        with COST_LOG.open() as source:
            for line in source:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                at = item.get("at") or ""
                if not at.startswith(today_iso):
                    continue
                try:
                    cost = float(item.get("cost_usd") or 0.0)
                except (TypeError, ValueError):
                    cost = 0.0
                layer = item.get("layer") or "unknown"
                today_calls += 1
                today_cost += cost
                aggregate = by_layer.setdefault(layer, [0, 0.0])
                aggregate[0] += 1
                aggregate[1] += cost
                try:
                    epoch = datetime.fromisoformat(
                        at.replace("Z", "+00:00")
                    ).timestamp()
                except ValueError:
                    continue
                window_entries.append((epoch, cost))
    window_entries.sort(key=lambda entry: entry[0])
    epochs = [entry[0] for entry in window_entries]
    prefix = [0.0]
    for _, cost in window_entries:
        prefix.append(prefix[-1] + cost)
    return {
        "today_calls": today_calls,
        "today_cost": today_cost,
        "by_layer": by_layer,
        "window_epochs": epochs,
        "window_prefix_costs": prefix,
    }


def _today_costs(today_iso: str) -> dict:
    """Return the parsed ledger for this file revision and UTC day.

    The snapshot thresholds and moving-window cutoff remain live. Only the
    immutable parse/aggregation work is cached; appending one ledger line
    changes size/mtime and invalidates the cache immediately.
    """
    signature = _cost_log_signature()
    with _LOG_CACHE_LOCK:
        if (_LOG_CACHE["signature"] == signature
                and _LOG_CACHE["day"] == today_iso):
            return _LOG_CACHE
        parsed = _read_today_costs(today_iso)
        _LOG_CACHE.update(parsed, signature=signature, day=today_iso)
        return _LOG_CACHE


def snapshot() -> dict:
    """Compute the current alarm state. Returns:
        {
          level: 'ok'|'warn'|'halt',
          reasons: [str, ...],   # human-readable why
          today: {calls, cost, by_layer: {layer: (n, cost)}},
          window: {seconds, calls, cost},
          thresholds: {...},
        }
    """
    th = _thresholds()
    now = datetime.now(timezone.utc)
    today_iso = now.strftime("%Y-%m-%d")
    cached = _today_costs(today_iso)
    today_calls = cached["today_calls"]
    today_cost = cached["today_cost"]
    by_layer = cached["by_layer"]
    epochs = cached["window_epochs"]
    prefix = cached["window_prefix_costs"]
    window_cutoff = (
        now - timedelta(seconds=th["rate_window_s"])
    ).timestamp()
    first = bisect.bisect_left(epochs, window_cutoff)
    window_calls = len(epochs) - first
    window_cost = prefix[-1] - prefix[first]

    reasons: list[str] = []
    level = "ok"
    if today_cost >= th["daily_halt_usd"]:
        level = "halt"
        reasons.append(
            f"daily cost ${today_cost:.2f} ≥ halt ${th['daily_halt_usd']:.2f}"
        )
    elif today_cost >= th["daily_warn_usd"]:
        level = "warn"
        reasons.append(
            f"daily cost ${today_cost:.2f} ≥ warn ${th['daily_warn_usd']:.2f}"
        )
    if window_calls >= th["rate_halt"]:
        level = "halt"
        reasons.append(
            f"{window_calls} calls in last {th['rate_window_s']}s ≥ halt {th['rate_halt']}"
        )
    elif window_calls >= th["rate_warn"]:
        if level != "halt":
            level = "warn"
        reasons.append(
            f"{window_calls} calls in last {th['rate_window_s']}s ≥ warn {th['rate_warn']}"
        )

    return {
        "level": level,
        "reasons": reasons,
        "today": {
            "calls": today_calls,
            "cost": round(today_cost, 4),
            "by_layer": {k: {"calls": v[0], "cost": round(v[1], 4)}
                         for k, v in by_layer.items()},
        },
        "window": {
            "seconds": th["rate_window_s"],
            "calls": window_calls,
            "cost": round(window_cost, 4),
        },
        "thresholds": th,
        "computed_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


# ---------- console formatting --------------------------------------------

# ANSI when stderr is a TTY; plain otherwise (so logs pipe cleanly).
def _ansi(code: str, text: str, *, force_color: bool = False) -> str:
    if force_color or sys.stderr.isatty():
        return f"\033[{code}m{text}\033[0m"
    return text


_LEVEL_PREFIX = {
    "ok": ("ok",   "32"),    # green
    "warn": ("WARN", "33"),  # yellow
    "halt": ("HALT", "31;1"),  # bold red
}


def format_console_line(snap: dict, *, force_color: bool = False) -> str:
    """One-line formatted state for stderr — only emit when level ≠ ok
    (caller decides; this just formats)."""
    tag_text, color = _LEVEL_PREFIX.get(snap["level"], ("?", "0"))
    tag = _ansi(color, f"[{tag_text}]", force_color=force_color)
    today = snap["today"]
    win = snap["window"]
    pieces = [
        f"today: {today['calls']} calls / ${today['cost']:.2f}",
        f"last {win['seconds']}s: {win['calls']} calls / ${win['cost']:.4f}",
    ]
    if snap["reasons"]:
        pieces.append(" · ".join(snap["reasons"]))
    return f"[cost-alarm] {tag} " + " · ".join(pieces)


# ---------- CLI ------------------------------------------------------------

def _main(argv: list[str]) -> int:
    if "--watch" in argv:
        import time
        last_print = ""
        while True:
            snap = snapshot()
            line = format_console_line(snap, force_color=True)
            if line != last_print:
                print(line, file=sys.stderr)
                last_print = line
            time.sleep(5)
    snap = snapshot()
    print(json.dumps(snap, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))

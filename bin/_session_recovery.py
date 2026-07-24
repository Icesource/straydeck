"""Conservative transcript discovery for a missing SessionStart hook.

Hooks are the primary identity channel.  This module is only a fallback for a
new Codex card whose launch token still owns one live holder but has not bound a
SID.  It never guesses among multiple candidates: cwd + launch-time matching
must produce exactly one unclaimed rollout.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable
import json


@dataclass(frozen=True)
class Candidate:
    sid: str
    cwd: str
    transcript_path: str
    started_at: str
    started_epoch: float


@dataclass(frozen=True)
class Match:
    status: str
    candidate: Candidate | None
    candidate_sids: tuple[str, ...]


_META_CACHE: dict[str, tuple[int, int, Candidate | None]] = {}
_CACHE_LIMIT = 1024


def _epoch(value: str) -> float:
    text = str(value or "").strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text).timestamp()


def codex_metadata(path: Path) -> Candidate | None:
    """Read only the rollout header and cache it by stat identity."""
    try:
        stat = path.stat()
        key = str(path)
        cached = _META_CACHE.get(key)
        identity = (stat.st_mtime_ns, stat.st_size)
        if cached and cached[:2] == identity:
            return cached[2]
        candidate = None
        with path.open(encoding="utf-8", errors="replace") as handle:
            for _ in range(8):
                line = handle.readline()
                if not line:
                    break
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("type") != "session_meta":
                    continue
                payload = row.get("payload") or {}
                sid = str(payload.get("id") or "").strip()
                cwd = str(payload.get("cwd") or "").strip()
                started = str(payload.get("timestamp") or "").strip()
                if sid and cwd and started:
                    candidate = Candidate(
                        sid=sid,
                        cwd=os.path.realpath(cwd),
                        transcript_path=str(path),
                        started_at=started,
                        started_epoch=_epoch(started),
                    )
                break
        _META_CACHE[key] = (*identity, candidate)
        if len(_META_CACHE) > _CACHE_LIMIT:
            for old in list(_META_CACHE)[:_CACHE_LIMIT // 4]:
                _META_CACHE.pop(old, None)
        return candidate
    except (OSError, ValueError, TypeError):
        return None


def unique_codex_candidate(
    paths: Iterable[Path],
    *,
    cwd: str,
    launch_started_at: str,
    claimed_sids: set[str] | frozenset[str] = frozenset(),
    now_epoch: float | None = None,
    early_slack_seconds: float = 2.0,
    launch_window_seconds: float = 120.0,
) -> Match:
    """Return one safe candidate, or an explicit none/ambiguous result."""
    launch_epoch = _epoch(launch_started_at)
    upper = launch_epoch + launch_window_seconds
    if now_epoch is not None:
        upper = min(upper, now_epoch + 1.0)
    real_cwd = os.path.realpath(cwd)
    matches: list[Candidate] = []
    claimed = {str(sid) for sid in claimed_sids if sid}
    for path in paths:
        try:
            # Avoid parsing an old rollout tree on every fallback pass.
            if path.stat().st_mtime < launch_epoch - early_slack_seconds:
                continue
        except OSError:
            continue
        candidate = codex_metadata(path)
        if not candidate or candidate.sid in claimed:
            continue
        if candidate.cwd != real_cwd:
            continue
        if not (launch_epoch - early_slack_seconds
                <= candidate.started_epoch <= upper):
            continue
        matches.append(candidate)
    matches.sort(key=lambda value: (value.started_epoch, value.sid))
    if len(matches) == 1:
        return Match("unique", matches[0], (matches[0].sid,))
    return Match(
        "ambiguous" if matches else "none",
        None,
        tuple(value.sid for value in matches),
    )

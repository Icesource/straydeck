"""The single global '闲聊' (casual-chat) session.

A RESIDENT Claude Code session that deliberately never becomes a card. It is an
ordinary session in every other respect — full webterminal / holder / resume /
hooks / tools — so the user can actually do small errands in it (ask a coworker
for a quick favor, look something up, jot a stray question) instead of a dumb
chat box. Identity is pinned in cache/chat.json so EVERY open resumes the SAME
session and its context accumulates forever (survives serve restart).

Two exemptions enforce the 'non-card' contract; both read the marker via the
helpers below so there is a single source of truth:
  - _assemble.py injects its sid as a permanent tombstone → never carded, never
    in the dashboard / attention bands (it must not count as work-in-flight).
  - summarize.py skips Layer-1 for it → no AI summary cost; the context already
    lives in the session jsonl, which `claude --resume` reads directly.

Marker shape:  {"sid": "<uuid>", "created_at": "<iso8601>"}
"""
from __future__ import annotations

import json
from pathlib import Path


def marker_path(cache_dir) -> Path:
    return Path(cache_dir) / "chat.json"


def read_marker(cache_dir) -> dict | None:
    try:
        return json.loads(marker_path(cache_dir).read_text())
    except Exception:
        return None


def chat_sids(cache_dir) -> set[str]:
    """The set of session ids exempt from carding (0 or 1 — global single chat)."""
    sid = (read_marker(cache_dir) or {}).get("sid")
    return {sid} if sid else set()


def write_marker(cache_dir, sid: str, created_at: str) -> None:
    marker_path(cache_dir).write_text(
        json.dumps({"sid": sid, "created_at": created_at}, ensure_ascii=False, indent=2))

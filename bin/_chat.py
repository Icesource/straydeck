"""Persistent, non-card casual-chat sessions — one history per Agent.

Legacy markers had one Claude sid::

    {"sid": "...", "created_at": "..."}

DD-045 keeps that history and upgrades lazily to::

    {"version": 2, "sessions": {
       "claude": {"sid": "...", "created_at": "..."},
       "codex":  {"sid": "...", "token": "new-...", "created_at": "..."}
    }}

Every recorded sid remains permanently exempt from carding and summarization.
Codex cannot pre-mint a sid, so its SessionStart hook binds a pending token by
agent + cwd. Claude and Codex never resume each other's transcripts.
"""
from __future__ import annotations

import json
import os
from pathlib import Path


def marker_path(cache_dir) -> Path:
    return Path(cache_dir) / "chat.json"


def read_marker(cache_dir) -> dict | None:
    try:
        doc = json.loads(marker_path(cache_dir).read_text())
        return doc if isinstance(doc, dict) else None
    except Exception:
        return None


def _normalized(doc: dict | None) -> dict:
    doc = doc or {}
    sessions = doc.get("sessions")
    if isinstance(sessions, dict):
        clean = {k: dict(v) for k, v in sessions.items()
                 if k in ("claude", "codex") and isinstance(v, dict)}
        return {"version": 2, "sessions": clean}
    # Legacy single-session marker was always Claude-owned.
    legacy = {}
    if doc.get("sid"):
        legacy = {"claude": {"sid": doc["sid"],
                              "created_at": doc.get("created_at")}}
    return {"version": 2, "sessions": legacy}


def session_for(cache_dir, agent: str) -> dict | None:
    return (_normalized(read_marker(cache_dir)).get("sessions") or {}).get(agent)


def chat_sids(cache_dir) -> set[str]:
    """All historical chat sids stay non-card forever, across Agent switches."""
    return {e.get("sid") for e in _normalized(read_marker(cache_dir))["sessions"].values()
            if e.get("sid")}


def write_session(cache_dir, agent: str, *, sid: str | None = None,
                  token: str | None = None, created_at: str | None = None,
                  cwd: str | None = None) -> dict:
    doc = _normalized(read_marker(cache_dir))
    old = (doc["sessions"].get(agent) or {}).copy()
    ent = {
        **old,
        "sid": sid if sid is not None else old.get("sid"),
        "token": token if token is not None else old.get("token"),
        "created_at": created_at or old.get("created_at"),
        "cwd": os.path.realpath(cwd) if cwd else old.get("cwd"),
    }
    doc["sessions"][agent] = {k: v for k, v in ent.items() if v is not None}
    p = marker_path(cache_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2))
    tmp.replace(p)
    return doc["sessions"][agent]


def bind_pending(cache_dir, agent: str, sid: str, cwd: str) -> str | None:
    """Bind a no-pre-mint Agent's pending chat token from SessionStart."""
    doc = _normalized(read_marker(cache_dir))
    ent = doc["sessions"].get(agent) or {}
    if ent.get("sid") or not ent.get("token"):
        return None
    expected = os.path.realpath(ent.get("cwd") or "") if ent.get("cwd") else ""
    actual = os.path.realpath(cwd) if cwd else ""
    if expected and actual and expected != actual:
        return None
    token = ent["token"]
    ent["sid"] = sid
    doc["sessions"][agent] = ent
    p = marker_path(cache_dir)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2))
    tmp.replace(p)
    return token


def bind_pending_token(cache_dir, agent: str, token: str, sid: str) -> str | None:
    """Bind the exact chat launch token carried in the child hook environment.

    Cwd matching cannot distinguish a newly spawned chat from another Codex
    session already running in ``~``.  The launch token can, and prevents the
    existing session's hook from stealing the pending chat marker.
    """
    doc = _normalized(read_marker(cache_dir))
    ent = doc["sessions"].get(agent) or {}
    if ent.get("sid") or not token or ent.get("token") != token:
        return None
    ent["sid"] = sid
    doc["sessions"][agent] = ent
    p = marker_path(cache_dir)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2))
    tmp.replace(p)
    return token


def write_marker(cache_dir, sid: str, created_at: str) -> None:
    """Backward-compatible helper: legacy callers write the Claude session."""
    write_session(cache_dir, "claude", sid=sid, created_at=created_at)

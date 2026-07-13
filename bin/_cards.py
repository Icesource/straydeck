"""DD-046: the card-identity registry — card id ⊥ session id.

A card's public id is `card::<uuid4>`, minted once at birth and NEVER changed.
The agent sessions it runs through are bound to it as an ordered list; the last
one is the current session. This is what lets:

  * a card exist at t=0, before any session id is known — which is the only way
    an agent that cannot pre-mint its session id (codex has no --session-id,
    openai/codex#13242) can be a first-class card (DD-030 "创建即公民");
  * `codex fork` / a resumed-into-new-sid session keep the card alive with its
    history intact instead of spawning a fresh card;
  * the old `pending::<token>` → `card::<sid>` RENAME to disappear — that mid-life
    id change was "the bug engine of DD-027" (see _created.py:7).

This does NOT revive DD-016's rejected cross-session clustering. DD-016 is about
CARDINALITY (one card ↔ one conversation line); this is about the IDENTIFIER. A
card still tracks exactly one line of work — that line may just be stitched from
several physical sessions (resume/fork), not several unrelated tasks.

Shape (forward store, keyed by card_id):
    {
      "card::<uuid4>": {
        "sessions": [
          {"agent": "claude", "sid": "019f…", "from": "startup", "started_at": "…"},
          {"agent": "claude", "sid": "01a0…", "from": "fork",    "started_at": "…"}
        ]
      }
    }

Invariants:
  * `sessions` is append-only within a card's life; the LAST element is the
    current session. live-banding (running / needs_you) considers ONLY the
    current session — else two sids write two live records and the band fights.
  * The reverse index (sid → card_id) is DERIVED and rebuildable from the
    forward store, so a corrupt/missing reverse cache is never authoritative.

Pure + path-injectable (mirrors _created.py / _cards is a sibling): unit-tests
with a temp path, no serve.py. Reuses the same flock + atomic-dump discipline.
"""
from __future__ import annotations

import contextlib
import json
import os
import time
import uuid
from datetime import datetime, timezone

try:
    import fcntl  # POSIX (macOS/Linux)
except ImportError:  # pragma: no cover
    fcntl = None

CARD_PREFIX = "card::"
# from-reasons a session segment can have. `startup` = a brand-new session;
# `resume` = reattached to the same sid; `fork` = codex fork / branched into a
# new sid; `compact` = continued past a compaction boundary into a new sid.
VALID_FROM = frozenset({"startup", "resume", "fork", "compact"})


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextlib.contextmanager
def _locked(path):
    """Serialize read-modify-write across processes (mirrors _created._locked)."""
    if fcntl is None:
        yield
        return
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fh = open(path + ".lock", "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()


def load(path) -> dict:
    try:
        d = json.load(open(path))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _atomic_dump(path, doc) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def mint_card_id() -> str:
    """A fresh, agent-independent card id. Full uuid4 (not the 8-hex `token`,
    whose 2^32 space risks collisions once card counts grow)."""
    return CARD_PREFIX + str(uuid.uuid4())


def new_card(path, *, name="", cwd="", parent=None, agent="claude",
             card_id=None, _now=None) -> str:
    """Create a card with NO session yet (status is the caller's concern). Returns
    its id. `agent` is the card's default agent (which CLI drives it); it decides
    how the card launches even before any session binds. `card_id` lets a caller
    pre-mint (e.g. reuse an existing token-derived id during migration)."""
    cid = card_id or mint_card_id()
    with _locked(path):
        d = load(path)
        if cid not in d:
            d[cid] = {
                "sessions": [],
                "agent": agent or "claude",
                "name": (name or "").strip(),
                "cwd": cwd or "",
                "parent": parent or None,
                "created_at": _now if _now is not None else time.time(),
            }
            _atomic_dump(path, d)
    return cid


def bind_session(path, card_id, agent, sid, *, from_="startup", _now=None) -> dict | None:
    """Append (agent, sid) as the card's new CURRENT session. Idempotent on
    (agent, sid): re-binding the same pair moves it to current without dup.
    Returns the card entry, or None if the card_id is unknown."""
    if from_ not in VALID_FROM:
        from_ = "startup"
    ts = _iso(_now if _now is not None else time.time())
    with _locked(path):
        d = load(path)
        ent = d.get(card_id)
        if ent is None:
            return None
        sessions = ent.setdefault("sessions", [])
        # Drop any prior identical (agent, sid) so it can't appear twice; the
        # rebind re-appends it as current (last).
        sessions[:] = [s for s in sessions
                       if not (s.get("agent") == agent and s.get("sid") == sid)]
        sessions.append({"agent": agent, "sid": sid, "from": from_, "started_at": ts})
        _atomic_dump(path, d)
        return dict(ent)


def current_session(path, card_id) -> dict | None:
    """The card's current (last) session segment, or None if it has none yet.
    Only this segment participates in live-banding."""
    ent = load(path).get(card_id)
    if not ent:
        return None
    sessions = ent.get("sessions") or []
    return dict(sessions[-1]) if sessions else None


def _reverse_index(d: dict) -> dict:
    """sid → card_id, derived from the forward store. If a sid somehow appears
    under two cards (shouldn't happen), the one whose segment is more recent
    (later started_at) wins — the live sid belongs to whoever is using it now."""
    rev: dict[str, tuple[str, str]] = {}
    for cid, ent in d.items():
        for s in (ent.get("sessions") or []):
            sid = s.get("sid")
            if not sid:
                continue
            started = s.get("started_at") or ""
            prev = rev.get(sid)
            if prev is None or started >= prev[1]:
                rev[sid] = (cid, started)
    return {sid: cid for sid, (cid, _) in rev.items()}


def card_for_sid(path, sid) -> str | None:
    """Reverse lookup: which card owns this session id. Rebuilt from the forward
    store each call (cheap; the store is small) so it can never be stale."""
    if not sid:
        return None
    return _reverse_index(load(path)).get(sid)


def reverse_index(path) -> dict:
    """The whole sid → card_id map (one disk read). Empty dict if no store —
    which makes every _assemble lookup fall back to card::<sid>, i.e. today's
    behavior, until the registry is populated (codex cards, Phase 1)."""
    return _reverse_index(load(path))


def remove_card(path, card_id) -> bool:
    """Drop a card from the registry (on delete). The reverse index is derived,
    so removing the forward entry purges its sids automatically. Returns True if
    something was removed."""
    with _locked(path):
        d = load(path)
        if card_id in d:
            del d[card_id]
            _atomic_dump(path, d)
            return True
    return False


def all_cards(path) -> dict:
    return load(path)

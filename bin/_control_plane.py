"""DD-059 Card/Agent lifecycle control-plane store.

The control plane owns durable *runtime identity and intent*.  Agent JSONL,
summaries, source files and ``dashboard.json`` remain filesystem artifacts;
they are deliberately not copied into this database.

The module is path-injectable and stdlib-only so tests and the Docker testbox
can use a disposable database.  Each public write opens its own SQLite
connection and uses ``BEGIN IMMEDIATE``.  This keeps hooks, the HTTP server and
background reconciliation safe across processes without sharing Python state.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from _card_lifecycle import (
    AGENT_ACTIVITIES,
    WORK_STATES,
    CardProjection,
    LifecycleEvent,
    LifecycleTransitionError,
    reduce_card,
)
import _workline_layout


SCHEMA_VERSION = 24
LEGACY_IMPORT_VERSION = 4
READER_IMPORT_VERSION = 1
TERMINAL_RUNTIME_IMPORT_VERSION = 1
CARD_PREFIX = "card::"
ATTEMPT_PREFIX = "attempt::"
TERMINAL_PREFIX = "terminal::"
SYSTEM_TAB_REFS = frozenset({"chat::claude", "chat::codex"})

LEGACY_WORK_STATES = {
    "active": "active", "idle": "active", "running": "active",
    "needs_you": "active", "done_unread": "active",
    "parked": "snoozed", "paused": "snoozed", "shelved": "snoozed",
    "done": "archived", "complete": "archived", "completed": "archived",
    "archived": "archived", "deleted": "archived",
}
ATTEMPT_PHASES = frozenset({
    "queued", "provisioning_worktree", "spawning_holder",
    "spawning_terminal", "starting_agent", "waiting_session", "ready",
    "failed", "cancelled",
})
HOLDER_PHASES = frozenset({"starting", "alive", "exited", "unknown"})
TRANSPORT_PHASES = frozenset({
    "absent", "starting", "connecting", "interactive", "disconnected", "failed",
})
ATTENTION_PHASES = frozenset({
    "not_started", "running", "needs_user", "done_unread", "idle", "ended",
    "error", "unknown",
})
SESSION_SOURCES = frozenset({
    "startup", "resume", "clear", "fork", "compact", "external", "import",
})
READER_MODES = frozenset({"hidden", "split", "focus"})
TERMINAL_RUNTIME_KINDS = frozenset({"card", "chat", "fork"})
TERMINAL_ADAPTER_STATES = frozenset({
    "reserved", "active", "retiring", "stopped", "failed",
})
TERMINAL_HOLDER_KINDS = frozenset({"tmux", "screen"})
TERMINAL_HOLDER_STATES = frozenset({
    "reserved", "active", "stopped", "failed",
})
DEPENDENCY_OVERRIDE_DECISIONS = frozenset({
    "confirmed", "rejected", "cleared",
})


def control_plane_authoritative(cache_dir: str | Path) -> bool:
    """Return the persisted/env SQLite cutover decision."""
    raw = os.environ.get("STRAY_CONTROL_PLANE_AUTHORITATIVE")
    if raw is not None:
        return raw.strip().lower() in ("1", "true", "yes", "on")
    try:
        config = json.loads((Path(cache_dir) / "config.json").read_text())
    except (OSError, ValueError, TypeError):
        return False
    return bool(config.get("control_plane_authoritative"))


def authoritative_session_card_map(
        cache_dir: str | Path) -> dict[str, str] | None:
    """Read Card-owned Session ids without migrating the control plane.

    ``None`` means the legacy projection still owns identity. Once SQLite is
    authoritative, an empty mapping is meaningful: unbound Agent conversations
    are chats, not Cards, and must not enter the AI content pipeline.
    """
    if not control_plane_authoritative(cache_dir):
        return None
    return managed_session_card_map(cache_dir)


def managed_session_card_map(cache_dir: str | Path) -> dict[str, str]:
    """Content admission is explicit enrollment, independent of cutover flags.

    Existing imported Cards remain enrolled. External transcripts and auxiliary
    fork sessions have no Card Session row and cannot enter the content pipeline.
    This reader never creates a database or migrates its schema.
    """
    database = Path(cache_dir) / "control-plane.sqlite"
    if not database.is_file():
        return {}
    con = sqlite3.connect(
        database.resolve().as_uri() + "?mode=rw", uri=True, timeout=0.25,
    )
    try:
        con.execute("PRAGMA query_only=ON")
        return {
            str(sid): str(card_id)
            for sid, card_id in con.execute(
                "SELECT s.sid,s.card_id FROM sessions s JOIN cards c ON c.id=s.card_id "
                "WHERE c.deleted_at IS NULL")
        }
    finally:
        con.close()


class ControlPlaneError(RuntimeError):
    pass


class ConflictError(ControlPlaneError):
    pass


class StaleGenerationError(ControlPlaneError):
    pass


class StaleRevisionError(ControlPlaneError):
    pass


class InvalidTransitionError(ControlPlaneError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _iso(value: Any) -> str:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    text = str(value or "").strip()
    return text or _now()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _loads(value: Any, default: Any) -> Any:
    try:
        parsed = json.loads(value)
        return parsed
    except (TypeError, ValueError):
        return default


def _reader_state(value: Any) -> dict[str, Any]:
    """Normalize the durable Reader layout stored inside Workbench state."""
    state = value if isinstance(value, dict) else {}
    opened = list(dict.fromkeys(
        str(item) for item in (state.get("open") or []) if str(item).strip()
    ))
    active = str(state.get("active") or "") or None
    if active not in opened:
        active = opened[0] if opened else None
    mode = str(state.get("mode") or "hidden")
    if mode not in READER_MODES:
        mode = "split"
    try:
        ratio = max(0.2, min(0.8, float(state.get("ratio", 0.52))))
    except (TypeError, ValueError):
        ratio = 0.52
    if not active:
        mode = "hidden"
    return {"open": opened, "active": active, "mode": mode, "ratio": ratio}


def _merge_card_tab_refs(current_refs: list[str],
                         open_card_ids: list[str]) -> list[str]:
    """Refresh Card membership without moving durable system-tab layout."""
    pending_cards = list(dict.fromkeys(open_card_ids))
    merged: list[str] = []
    for ref in current_refs:
        if ref in SYSTEM_TAB_REFS:
            if ref not in merged:
                merged.append(ref)
        elif ref in pending_cards:
            merged.append(ref)
            pending_cards.remove(ref)
    merged.extend(pending_cards)
    return merged


def _read_json(path: Path, default: Any) -> Any:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed
    except (OSError, ValueError):
        return default


def _legacy_pending_card_id(token: str) -> str:
    """Stable mapping for a pre-session legacy token, idempotent across imports."""
    return CARD_PREFIX + str(uuid.uuid5(uuid.NAMESPACE_URL, "stray-created:" + token))


def _card_id_for_sid(sid: str) -> str:
    return CARD_PREFIX + sid


def _canonical_upstream_id(agent: str, transcript_path: str) -> str:
    """Return a stable upstream identity only from durable transcript proof."""
    path = Path(str(transcript_path)).expanduser()
    stem = path.stem
    match = re.search(
        r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$", stem)
    upstream = match.group(1).lower() if match else stem
    return f"{str(agent or 'claude').lower()}::{upstream}"


def _conversation_id(agent: str, canonical_upstream_id: str) -> str:
    return "conversation::" + str(uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"stray-conversation:{str(agent).lower()}:{canonical_upstream_id}",
    ))


class Store:
    def __init__(self, path: os.PathLike[str] | str, *, busy_timeout_ms: int = 5000):
        self.path = Path(path)
        self.busy_timeout_ms = int(busy_timeout_ms)

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.path), timeout=max(self.busy_timeout_ms / 1000, 0.1))
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        con.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
        # WAL is persistent and safe to request repeatedly.  It lets readers
        # inspect state while a hook or HTTP command commits a short write.
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=FULL")
        return con

    @contextlib.contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Yield one connection and always close it after a read operation.

        ``sqlite3.Connection``'s own context manager commits or rolls back, but
        deliberately does not close the connection.  Long-running serve
        processes therefore must not use ``with self.connect()`` for reads.
        """
        con = self.connect()
        try:
            yield con
        finally:
            con.close()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        con = self.connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def initialize(self, *, allow_migrate: bool = False) -> None:
        """Create a new store, or validate an existing store's schema.

        Existing databases are migrated only by the serve startup boundary (or
        an explicit maintenance command). Agent hooks import this module from
        the live working tree, which may be newer than the still-running
        production server. Letting an ordinary hook auto-migrate that server's
        database makes old in-memory code reject the new schema mid-session.
        """
        with self.transaction() as con:
            version = int(con.execute("PRAGMA user_version").fetchone()[0])
            if version > SCHEMA_VERSION:
                raise ControlPlaneError(
                    f"control plane schema {version} is newer than supported {SCHEMA_VERSION}")
            if version == 0:
                con.executescript(
                    """
                    CREATE TABLE cards (
                      id TEXT PRIMARY KEY,
                      name TEXT NOT NULL DEFAULT '',
                      agent TEXT NOT NULL DEFAULT 'claude',
                      launcher TEXT NOT NULL DEFAULT 'claude',
                      cwd TEXT NOT NULL DEFAULT '',
                      parent_id TEXT REFERENCES cards(id),
                      worktree TEXT,
                      work_state TEXT NOT NULL DEFAULT 'active' CHECK(
                        work_state IN ('active','snoozed','archived')
                      ),
                      snoozed_until TEXT,
                      archived_at TEXT,
                      agent_activity TEXT DEFAULT 'needs_user' CHECK(
                        agent_activity IN ('idle','running','needs_user','done_unread')
                      ),
                      activity_reason TEXT,
                      activity_since TEXT,
                      activity_runtime_id TEXT,
                      activity_turn_id TEXT,
                      current_conversation_id TEXT,
                      revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0),
                      deleted_at TEXT,
                      runtime_policy TEXT NOT NULL DEFAULT 'active' CHECK(
                        runtime_policy IN ('active','hibernated')
                      ),
                      current_session_id TEXT,
                      current_attempt_id TEXT,
                      generation INTEGER NOT NULL DEFAULT 0 CHECK(generation >= 0),
                      legacy_token TEXT UNIQUE,
                      created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL,
                      CHECK(
                        (deleted_at IS NOT NULL AND agent_activity IS NULL)
                        OR
                        (deleted_at IS NULL AND work_state='active'
                          AND agent_activity IS NOT NULL)
                        OR
                        (deleted_at IS NULL AND work_state IN ('snoozed','archived')
                          AND agent_activity IS NULL)
                      )
                    );

                    CREATE TABLE sessions (
                      sid TEXT PRIMARY KEY,
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      ordinal INTEGER NOT NULL,
                      agent TEXT NOT NULL,
                      source TEXT NOT NULL,
                      transcript_path TEXT,
                      started_at TEXT NOT NULL,
                      ended_at TEXT,
                      UNIQUE(card_id, ordinal)
                    );

                    CREATE TABLE conversations (
                      id TEXT PRIMARY KEY,
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      agent TEXT NOT NULL,
                      canonical_upstream_id TEXT NOT NULL,
                      transcript_path TEXT NOT NULL,
                      boundary TEXT NOT NULL,
                      created_at TEXT NOT NULL,
                      UNIQUE(agent, canonical_upstream_id)
                    );
                    CREATE INDEX conversation_card_idx
                      ON conversations(card_id, created_at);

                    CREATE TABLE conversation_aliases (
                      agent TEXT NOT NULL,
                      raw_session_id TEXT NOT NULL,
                      conversation_id TEXT REFERENCES conversations(id)
                        ON DELETE CASCADE,
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      source TEXT NOT NULL,
                      persistent INTEGER NOT NULL DEFAULT 0,
                      observed_at TEXT NOT NULL,
                      PRIMARY KEY(agent, raw_session_id)
                    );
                    CREATE INDEX conversation_alias_card_idx
                      ON conversation_aliases(card_id, observed_at);

                    CREATE TABLE runtimes (
                      id TEXT PRIMARY KEY,
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      conversation_id TEXT REFERENCES conversations(id) ON DELETE SET NULL,
                      generation INTEGER NOT NULL,
                      agent TEXT NOT NULL,
                      driver_pid INTEGER NOT NULL,
                      driver_started_at TEXT NOT NULL,
                      holder_id TEXT NOT NULL,
                      runtime_nonce TEXT NOT NULL,
                      started_at TEXT NOT NULL,
                      stopped_at TEXT,
                      exit_reason TEXT
                    );
                    CREATE UNIQUE INDEX one_live_runtime_per_card
                      ON runtimes(card_id) WHERE stopped_at IS NULL;

                    CREATE TABLE turns (
                      id TEXT PRIMARY KEY,
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      conversation_id TEXT REFERENCES conversations(id) ON DELETE SET NULL,
                      runtime_id TEXT NOT NULL REFERENCES runtimes(id) ON DELETE CASCADE,
                      upstream_turn_id TEXT,
                      started_at TEXT NOT NULL,
                      finished_at TEXT,
                      outcome TEXT CHECK(
                        outcome IN ('completed','interrupted','failed')
                      ),
                      acknowledged_at TEXT,
                      deferred_at TEXT
                    );
                    CREATE UNIQUE INDEX one_open_turn_per_card
                      ON turns(card_id) WHERE finished_at IS NULL;

                    CREATE TABLE cleanup_jobs (
                      card_id TEXT PRIMARY KEY REFERENCES cards(id) ON DELETE CASCADE,
                      state TEXT NOT NULL DEFAULT 'pending' CHECK(
                        state IN ('pending','running','done','failed')
                      ),
                      attempts INTEGER NOT NULL DEFAULT 0,
                      last_error TEXT,
                      next_attempt_at TEXT,
                      created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL
                    );

                    CREATE TABLE launch_attempts (
                      id TEXT PRIMARY KEY,
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      generation INTEGER NOT NULL CHECK(generation > 0),
                      token TEXT NOT NULL UNIQUE,
                      idempotency_key TEXT UNIQUE,
                      phase TEXT NOT NULL,
                      phase_since TEXT NOT NULL,
                      error_code TEXT,
                      error_detail TEXT,
                      created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL,
                      UNIQUE(card_id, generation)
                    );

                    CREATE TABLE terminal_instances (
                      id TEXT PRIMARY KEY,
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      attempt_id TEXT REFERENCES launch_attempts(id) ON DELETE SET NULL,
                      session_id TEXT REFERENCES sessions(sid) ON DELETE SET NULL,
                      generation INTEGER NOT NULL DEFAULT 0,
                      route_key TEXT,
                      holder_phase TEXT NOT NULL DEFAULT 'unknown',
                      transport_phase TEXT NOT NULL DEFAULT 'absent',
                      pid INTEGER,
                      port INTEGER,
                      heartbeat_at TEXT,
                      created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL
                    );
                    CREATE INDEX terminal_card_idx ON terminal_instances(card_id, generation);

                    CREATE TABLE terminal_adapter_instances (
                      id TEXT PRIMARY KEY,
                      identity_key TEXT NOT NULL,
                      route_key TEXT NOT NULL,
                      kind TEXT NOT NULL CHECK(kind IN ('card','chat','fork')),
                      card_id TEXT REFERENCES cards(id) ON DELETE SET NULL,
                      generation INTEGER,
                      pid INTEGER,
                      port INTEGER NOT NULL,
                      state TEXT NOT NULL CHECK(
                        state IN ('reserved','active','retiring','stopped','failed')
                      ),
                      spawned_at REAL NOT NULL DEFAULT 0,
                      stopped_at TEXT,
                      stop_reason TEXT,
                      created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL
                    );
                    CREATE INDEX terminal_adapter_owner_idx
                      ON terminal_adapter_instances(identity_key, state);
                    CREATE INDEX terminal_adapter_process_idx
                      ON terminal_adapter_instances(pid, port);

                    CREATE TABLE terminal_holder_instances (
                      id TEXT PRIMARY KEY,
                      identity_key TEXT NOT NULL,
                      route_key TEXT NOT NULL,
                      kind TEXT NOT NULL CHECK(kind IN ('card','chat','fork')),
                      card_id TEXT REFERENCES cards(id) ON DELETE SET NULL,
                      generation INTEGER,
                      session_id TEXT,
                      holder_kind TEXT NOT NULL CHECK(holder_kind IN ('tmux','screen')),
                      holder_namespace TEXT NOT NULL DEFAULT '',
                      holder_name TEXT NOT NULL,
                      state TEXT NOT NULL CHECK(
                        state IN ('reserved','active','stopped','failed')
                      ),
                      spawned_at REAL NOT NULL DEFAULT 0,
                      stopped_at TEXT,
                      stop_reason TEXT,
                      created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL
                    );
                    CREATE INDEX terminal_holder_owner_idx
                      ON terminal_holder_instances(card_id, state);
                    CREATE UNIQUE INDEX terminal_holder_live_process_idx
                      ON terminal_holder_instances(
                        holder_kind, holder_namespace, holder_name
                      ) WHERE state IN ('reserved','active');

                    CREATE TABLE terminal_runtime (
                      identity_key TEXT PRIMARY KEY,
                      route_key TEXT NOT NULL UNIQUE,
                      kind TEXT NOT NULL CHECK(kind IN ('card','chat','fork')),
                      adapter_id TEXT REFERENCES terminal_adapter_instances(id)
                        ON DELETE SET NULL,
                      holder_id TEXT REFERENCES terminal_holder_instances(id)
                        ON DELETE SET NULL,
                      terminal_id TEXT,
                      card_id TEXT REFERENCES cards(id) ON DELETE CASCADE,
                      generation INTEGER,
                      session_id TEXT,
                      holder_kind TEXT,
                      holder_namespace TEXT,
                      holder_name TEXT,
                      agent TEXT NOT NULL DEFAULT 'claude',
                      pid INTEGER,
                      port INTEGER,
                      spawned_at REAL NOT NULL DEFAULT 0,
                      based INTEGER NOT NULL DEFAULT 1,
                      happy INTEGER NOT NULL DEFAULT 0,
                      new_card INTEGER NOT NULL DEFAULT 0,
                      input_started INTEGER NOT NULL DEFAULT 0,
                      interactive INTEGER NOT NULL DEFAULT 0,
                      adapter_status TEXT NOT NULL DEFAULT 'connecting',
                      revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0),
                      updated_at TEXT NOT NULL
                    );
                    CREATE INDEX terminal_runtime_card_idx
                      ON terminal_runtime(card_id, generation);

                    CREATE TABLE attention (
                      card_id TEXT PRIMARY KEY REFERENCES cards(id) ON DELETE CASCADE,
                      sid TEXT REFERENCES sessions(sid) ON DELETE SET NULL,
                      phase TEXT NOT NULL DEFAULT 'unknown',
                      reason TEXT,
                      unread INTEGER NOT NULL DEFAULT 0,
                      phase_since TEXT NOT NULL,
                      observed_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL
                    );

                    CREATE TABLE system_tab_activity (
                      tab_ref TEXT PRIMARY KEY CHECK(
                        tab_ref IN ('chat::claude','chat::codex')
                      ),
                      session_id TEXT NOT NULL UNIQUE,
                      phase TEXT NOT NULL DEFAULT 'idle' CHECK(
                        phase IN ('idle','running','needs_user','done_unread')
                      ),
                      reason TEXT,
                      phase_since TEXT NOT NULL,
                      observed_at TEXT NOT NULL,
                      revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0),
                      updated_at TEXT NOT NULL
                    );

                    CREATE TABLE workbench_state (
                      profile TEXT PRIMARY KEY,
                      open_card_ids TEXT NOT NULL DEFAULT '[]',
                      active_card_id TEXT,
                      open_tab_refs TEXT NOT NULL DEFAULT '[]',
                      active_tab_ref TEXT,
                      reader_json TEXT NOT NULL DEFAULT '{}',
                      project_layout_json TEXT NOT NULL DEFAULT '{}',
                      revision INTEGER NOT NULL DEFAULT 0,
                      updated_at TEXT NOT NULL
                    );

                    CREATE TABLE events (
                      seq INTEGER PRIMARY KEY AUTOINCREMENT,
                      event_id TEXT NOT NULL UNIQUE,
                      card_id TEXT REFERENCES cards(id) ON DELETE CASCADE,
                      attempt_id TEXT REFERENCES launch_attempts(id) ON DELETE SET NULL,
                      generation INTEGER,
                      type TEXT NOT NULL,
                      payload_json TEXT NOT NULL DEFAULT '{}',
                      created_at TEXT NOT NULL
                    );
                    CREATE INDEX event_card_idx ON events(card_id, seq);

                    CREATE TABLE legacy_imports (
                      source TEXT PRIMARY KEY,
                      fingerprint TEXT NOT NULL,
                      imported_at TEXT NOT NULL,
                      details_json TEXT NOT NULL DEFAULT '{}'
                    );

                    CREATE TABLE resource_overrides (
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      resource_id TEXT NOT NULL,
                      hidden INTEGER NOT NULL DEFAULT 0,
                      title TEXT,
                      pinned INTEGER NOT NULL DEFAULT 0,
                      map_excluded INTEGER NOT NULL DEFAULT 0,
                      revision INTEGER NOT NULL DEFAULT 1,
                      updated_at TEXT NOT NULL,
                      PRIMARY KEY(card_id, resource_id)
                    );

                    CREATE TABLE marked_replies (
                      id TEXT PRIMARY KEY,
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                      source_index INTEGER NOT NULL,
                      text TEXT NOT NULL,
                      question_preview TEXT,
                      question_text TEXT,
                      terminal_render_json TEXT,
                      created_at TEXT NOT NULL,
                      UNIQUE(card_id, conversation_id, source_index)
                    );
                    CREATE INDEX marked_replies_card_idx
                      ON marked_replies(card_id, created_at);

                    CREATE TABLE resource_dependency_overrides (
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      dependent_resource_id TEXT NOT NULL,
                      prerequisite_resource_id TEXT NOT NULL,
                      decision TEXT NOT NULL CHECK(
                        decision IN ('confirmed','rejected','cleared')
                      ),
                      reason TEXT,
                      revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0),
                      updated_at TEXT NOT NULL,
                      PRIMARY KEY(
                        card_id, dependent_resource_id, prerequisite_resource_id
                      ),
                      CHECK(dependent_resource_id != prerequisite_resource_id)
                    );
                    """
                )
                from _fork_sessions import install_schema
                install_schema(con)
                from _card_workspace import migrate as migrate_workspaces
                migrate_workspaces(con)
                from _resource_inbox import migrate as migrate_inbox
                migrate_inbox(con)
                from _context_library import migrate as migrate_context
                migrate_context(con)
                con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                version = SCHEMA_VERSION
            if version < 2:
                if not allow_migrate:
                    raise ControlPlaneError(
                        f"control plane schema {version} requires explicit "
                        f"migration to {SCHEMA_VERSION}")
                # v1 modelled every workbench tab as a Card. Resident chat is
                # deliberately not a Card, so the authoritative projection
                # erased it on the next reconciliation. v2 stores one ordered
                # typed tab list while retaining card-only compatibility fields.
                columns = {
                    row["name"] for row in con.execute(
                        "PRAGMA table_info(workbench_state)")
                }
                if "open_tab_refs" not in columns:
                    con.execute(
                        "ALTER TABLE workbench_state "
                        "ADD COLUMN open_tab_refs TEXT NOT NULL DEFAULT '[]'")
                if "active_tab_ref" not in columns:
                    con.execute(
                        "ALTER TABLE workbench_state ADD COLUMN active_tab_ref TEXT")
                # Also repairs an interrupted/backward-compatible migration:
                # additive columns may already exist while user_version remains
                # at v1 so the old process can continue serving. Preserve typed
                # system tabs already written by the interrupted v2 process,
                # then merge the v1 Card projection into their durable order.
                for row in con.execute(
                    "SELECT profile,open_card_ids,active_card_id,"
                    "open_tab_refs,active_tab_ref FROM workbench_state"
                ).fetchall():
                    open_cards = [
                        value for value in _loads(row["open_card_ids"], [])
                        if isinstance(value, str)
                    ]
                    current_refs = [
                        value for value in _loads(row["open_tab_refs"], [])
                        if isinstance(value, str)
                    ]
                    tab_refs = _merge_card_tab_refs(current_refs, open_cards)
                    active_ref = row["active_tab_ref"]
                    if active_ref not in tab_refs:
                        active_ref = row["active_card_id"]
                    if active_ref not in tab_refs:
                        active_ref = tab_refs[-1] if tab_refs else None
                    con.execute(
                        "UPDATE workbench_state SET open_tab_refs=?,"
                        "active_tab_ref=? WHERE profile=?",
                        (_json(tab_refs), active_ref, row["profile"]),
                    )
                con.execute("PRAGMA user_version=2")
                version = 2
            if version < 3:
                if not allow_migrate:
                    raise ControlPlaneError(
                        f"control plane schema {version} requires explicit "
                        f"migration to {SCHEMA_VERSION}")
                # Attention v2 had only one timestamp, so a repeated hook reset
                # the UI's "waiting/running for" timer and there was no causal
                # watermark with which to reject delayed events.  Seed both new
                # meanings from the old timestamp; only serve owns this upgrade.
                columns = {
                    row["name"] for row in con.execute(
                        "PRAGMA table_info(attention)")
                }
                if "phase_since" not in columns:
                    con.execute("ALTER TABLE attention ADD COLUMN phase_since TEXT")
                if "observed_at" not in columns:
                    con.execute("ALTER TABLE attention ADD COLUMN observed_at TEXT")
                con.execute(
                    "UPDATE attention SET phase_since=COALESCE(phase_since,updated_at),"
                    "observed_at=COALESCE(observed_at,updated_at)")
                con.execute("PRAGMA user_version=3")
                version = 3
            if version < 4:
                if not allow_migrate:
                    raise ControlPlaneError(
                        f"control plane schema {version} requires explicit "
                        f"migration to {SCHEMA_VERSION}")
                # Reader layout already had a reserved JSON slot in Workbench,
                # but resource suppression was mixed into reader_state.json.
                # Keep user overrides in their own typed table so layout and
                # resource facts can evolve independently.
                con.execute(
                    """
                    CREATE TABLE IF NOT EXISTS resource_overrides (
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      resource_id TEXT NOT NULL,
                      hidden INTEGER NOT NULL DEFAULT 0,
                      title TEXT,
                      pinned INTEGER NOT NULL DEFAULT 0,
                      revision INTEGER NOT NULL DEFAULT 1,
                      updated_at TEXT NOT NULL,
                      PRIMARY KEY(card_id, resource_id)
                    )
                    """
                )
                con.execute("PRAGMA user_version=4")
                version = 4
            if version < 5:
                if not allow_migrate:
                    raise ControlPlaneError(
                        f"control plane schema {version} requires explicit "
                        f"migration to {SCHEMA_VERSION}")
                # Runtime terminal routing is distinct from the Card-facing
                # terminal lifecycle. It also needs to represent resident chat,
                # which deliberately is not a Card. Ordinary startup never
                # imports terminals.json into this table; the explicit offline
                # maintenance command owns that one-time compatibility step.
                con.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS terminal_runtime (
                      identity_key TEXT PRIMARY KEY,
                      route_key TEXT NOT NULL UNIQUE,
                      kind TEXT NOT NULL CHECK(kind IN ('card','chat','fork')),
                      terminal_id TEXT,
                      card_id TEXT REFERENCES cards(id) ON DELETE CASCADE,
                      generation INTEGER,
                      session_id TEXT,
                      holder_kind TEXT,
                      holder_name TEXT,
                      agent TEXT NOT NULL DEFAULT 'claude',
                      pid INTEGER,
                      port INTEGER,
                      spawned_at REAL NOT NULL DEFAULT 0,
                      based INTEGER NOT NULL DEFAULT 1,
                      happy INTEGER NOT NULL DEFAULT 0,
                      new_card INTEGER NOT NULL DEFAULT 0,
                      input_started INTEGER NOT NULL DEFAULT 0,
                      interactive INTEGER NOT NULL DEFAULT 0,
                      adapter_status TEXT NOT NULL DEFAULT 'connecting',
                      revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0),
                      updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS terminal_runtime_card_idx
                      ON terminal_runtime(card_id, generation);
                    """
                )
                con.execute("PRAGMA user_version=5")
                version = 5
            if version < 6:
                if not allow_migrate:
                    raise ControlPlaneError(
                        f"control plane schema {version} requires explicit "
                        f"migration to {SCHEMA_VERSION}")
                # ``terminal_runtime`` is only the current routing projection.
                # Replacing that row used to erase the exact PID/route/port
                # authority for the previous ttyd, leaving a process that the
                # safety-conscious reaper could observe but could not kill.
                # Keep every adapter instance until it reaches a terminal state.
                con.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS terminal_adapter_instances (
                      id TEXT PRIMARY KEY,
                      identity_key TEXT NOT NULL,
                      route_key TEXT NOT NULL,
                      kind TEXT NOT NULL CHECK(kind IN ('card','chat','fork')),
                      card_id TEXT REFERENCES cards(id) ON DELETE SET NULL,
                      generation INTEGER,
                      pid INTEGER,
                      port INTEGER NOT NULL,
                      state TEXT NOT NULL CHECK(
                        state IN ('reserved','active','retiring','stopped','failed')
                      ),
                      spawned_at REAL NOT NULL DEFAULT 0,
                      stopped_at TEXT,
                      stop_reason TEXT,
                      created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS terminal_adapter_owner_idx
                      ON terminal_adapter_instances(identity_key, state);
                    CREATE INDEX IF NOT EXISTS terminal_adapter_process_idx
                      ON terminal_adapter_instances(pid, port);
                    """
                )
                columns = {
                    row["name"] for row in con.execute(
                        "PRAGMA table_info(terminal_runtime)")
                }
                if "adapter_id" not in columns:
                    con.execute(
                        "ALTER TABLE terminal_runtime ADD COLUMN adapter_id TEXT "
                        "REFERENCES terminal_adapter_instances(id) ON DELETE SET NULL"
                    )
                now = _now()
                # Seed ownership for adapters that are current at cutover. Old
                # unregistered processes predate the ledger and remain an
                # explicit one-time maintenance concern; never guess them here.
                for row in con.execute(
                    "SELECT identity_key,route_key,kind,card_id,generation,pid,port,"
                    "spawned_at FROM terminal_runtime "
                    "WHERE adapter_id IS NULL AND pid IS NOT NULL AND port IS NOT NULL"
                ).fetchall():
                    adapter_id = "adapter::migrated::" + str(uuid.uuid4())
                    con.execute(
                        "INSERT INTO terminal_adapter_instances"
                        "(id,identity_key,route_key,kind,card_id,generation,pid,port,"
                        "state,spawned_at,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            adapter_id, row["identity_key"], row["route_key"],
                            row["kind"], row["card_id"], row["generation"],
                            row["pid"], row["port"], "active",
                            float(row["spawned_at"] or 0), now, now,
                        ),
                    )
                    con.execute(
                        "UPDATE terminal_runtime SET adapter_id=? "
                        "WHERE identity_key=?",
                        (adapter_id, row["identity_key"]),
                    )
                con.execute("PRAGMA user_version=6")
                version = 6
            if version < 7:
                if not allow_migrate:
                    raise ControlPlaneError(
                        f"control plane schema {version} requires explicit "
                        f"migration to {SCHEMA_VERSION}")
                # A holder is the long-lived Agent home, not the current ttyd
                # projection.  Keep exact holder authority after a tab closes,
                # an adapter is replaced or an identity is re-keyed.  Do not
                # infer historical holders during migration: the sole serve
                # owner will register only the exact current rows it recovers.
                con.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS terminal_holder_instances (
                      id TEXT PRIMARY KEY,
                      identity_key TEXT NOT NULL,
                      route_key TEXT NOT NULL,
                      kind TEXT NOT NULL CHECK(kind IN ('card','chat','fork')),
                      card_id TEXT REFERENCES cards(id) ON DELETE SET NULL,
                      generation INTEGER,
                      session_id TEXT,
                      holder_kind TEXT NOT NULL CHECK(holder_kind IN ('tmux','screen')),
                      holder_namespace TEXT NOT NULL DEFAULT '',
                      holder_name TEXT NOT NULL,
                      state TEXT NOT NULL CHECK(
                        state IN ('reserved','active','stopped','failed')
                      ),
                      spawned_at REAL NOT NULL DEFAULT 0,
                      stopped_at TEXT,
                      stop_reason TEXT,
                      created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS terminal_holder_owner_idx
                      ON terminal_holder_instances(card_id, state);
                    CREATE UNIQUE INDEX IF NOT EXISTS terminal_holder_live_process_idx
                      ON terminal_holder_instances(
                        holder_kind, holder_namespace, holder_name
                      ) WHERE state IN ('reserved','active');
                    """
                )
                columns = {
                    row["name"] for row in con.execute(
                        "PRAGMA table_info(terminal_runtime)")
                }
                if "holder_id" not in columns:
                    con.execute(
                        "ALTER TABLE terminal_runtime ADD COLUMN holder_id TEXT "
                        "REFERENCES terminal_holder_instances(id) ON DELETE SET NULL"
                    )
                if "holder_namespace" not in columns:
                    con.execute(
                        "ALTER TABLE terminal_runtime ADD COLUMN holder_namespace TEXT"
                    )
                con.execute("PRAGMA user_version=7")
                version = 7
            if version < 8:
                if not allow_migrate:
                    raise ControlPlaneError(
                        f"control plane schema {version} requires explicit "
                        f"migration to {SCHEMA_VERSION}")
                # Work state and runtime intent are deliberately separate.
                # Older legacy imports could map an AI-derived dashboard
                # ``status=done`` to ``completed``. Inferring hibernation from
                # that historical value would turn presentation data into a
                # destructive process command. Existing cards therefore
                # migrate to active runtime policy; only an explicit lifecycle
                # command written by this schema may request hibernation.
                columns = {
                    row["name"] for row in con.execute(
                        "PRAGMA table_info(cards)")
                }
                if "runtime_policy" not in columns:
                    con.execute(
                        "ALTER TABLE cards ADD COLUMN runtime_policy TEXT "
                        "NOT NULL DEFAULT 'active' CHECK("
                        "runtime_policy IN ('active','hibernated'))"
                    )
                con.execute("PRAGMA user_version=8")
                version = 8
            if version < 9:
                if not allow_migrate:
                    raise ControlPlaneError(
                        f"control plane schema {version} requires explicit "
                        f"migration to {SCHEMA_VERSION}")
                # Delivery Map exclusion is a user-owned resource override. Keep it
                # separate from AI structure and from Reader layout state.
                columns = {
                    row["name"] for row in con.execute(
                        "PRAGMA table_info(resource_overrides)")
                }
                if "map_excluded" not in columns:
                    con.execute(
                        "ALTER TABLE resource_overrides ADD COLUMN "
                        "map_excluded INTEGER NOT NULL DEFAULT 0"
                    )
                con.execute("PRAGMA user_version=9")
                version = 9
            if version < 10:
                if not allow_migrate:
                    raise ControlPlaneError(
                        f"control plane schema {version} requires explicit "
                        f"migration to {SCHEMA_VERSION}")
                # DD-058: an MR dependency is a relationship, not a property of
                # either resource.  Keep user confirmation/rejection in a
                # revisioned edge table; Summary snapshots remain disposable.
                con.execute(
                    """
                    CREATE TABLE IF NOT EXISTS resource_dependency_overrides (
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      dependent_resource_id TEXT NOT NULL,
                      prerequisite_resource_id TEXT NOT NULL,
                      decision TEXT NOT NULL CHECK(
                        decision IN ('confirmed','rejected','cleared')
                      ),
                      reason TEXT,
                      revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0),
                      updated_at TEXT NOT NULL,
                      PRIMARY KEY(
                        card_id, dependent_resource_id, prerequisite_resource_id
                      ),
                      CHECK(dependent_resource_id != prerequisite_resource_id)
                    )
                    """
                )
                con.execute("PRAGMA user_version=10")
                version = 10
            if version < 11:
                if not allow_migrate:
                    raise ControlPlaneError(
                        f"control plane schema {version} requires explicit "
                        f"migration to {SCHEMA_VERSION}")
                # DD-059 replaces the overlapping legacy work/attention/SID
                # projections with one hierarchical Card state and durable
                # Conversation/Runtime/Turn ledgers.  Legacy tables remain as
                # read-only compatibility projections during the cutover.
                columns = {
                    row["name"] for row in con.execute("PRAGMA table_info(cards)")
                }
                additions = (
                    ("snoozed_until", "TEXT"),
                    ("archived_at", "TEXT"),
                    ("agent_activity", "TEXT"),
                    ("activity_reason", "TEXT"),
                    ("activity_since", "TEXT"),
                    ("activity_runtime_id", "TEXT"),
                    ("activity_turn_id", "TEXT"),
                    ("current_conversation_id", "TEXT"),
                    ("revision", "INTEGER NOT NULL DEFAULT 1"),
                    ("deleted_at", "TEXT"),
                )
                for name, declaration in additions:
                    if name not in columns:
                        con.execute(
                            f"ALTER TABLE cards ADD COLUMN {name} {declaration}")
                con.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS conversations (
                      id TEXT PRIMARY KEY,
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      agent TEXT NOT NULL,
                      canonical_upstream_id TEXT NOT NULL,
                      transcript_path TEXT NOT NULL,
                      boundary TEXT NOT NULL,
                      created_at TEXT NOT NULL,
                      UNIQUE(agent, canonical_upstream_id)
                    );
                    CREATE INDEX IF NOT EXISTS conversation_card_idx
                      ON conversations(card_id, created_at);
                    CREATE TABLE IF NOT EXISTS conversation_aliases (
                      agent TEXT NOT NULL,
                      raw_session_id TEXT NOT NULL,
                      conversation_id TEXT REFERENCES conversations(id)
                        ON DELETE CASCADE,
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      source TEXT NOT NULL,
                      persistent INTEGER NOT NULL DEFAULT 0,
                      observed_at TEXT NOT NULL,
                      PRIMARY KEY(agent, raw_session_id)
                    );
                    CREATE INDEX IF NOT EXISTS conversation_alias_card_idx
                      ON conversation_aliases(card_id, observed_at);
                    CREATE TABLE IF NOT EXISTS runtimes (
                      id TEXT PRIMARY KEY,
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      conversation_id TEXT REFERENCES conversations(id) ON DELETE SET NULL,
                      generation INTEGER NOT NULL,
                      agent TEXT NOT NULL,
                      driver_pid INTEGER NOT NULL,
                      driver_started_at TEXT NOT NULL,
                      holder_id TEXT NOT NULL,
                      runtime_nonce TEXT NOT NULL,
                      started_at TEXT NOT NULL,
                      stopped_at TEXT,
                      exit_reason TEXT
                    );
                    CREATE UNIQUE INDEX IF NOT EXISTS one_live_runtime_per_card
                      ON runtimes(card_id) WHERE stopped_at IS NULL;
                    CREATE TABLE IF NOT EXISTS turns (
                      id TEXT PRIMARY KEY,
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      conversation_id TEXT REFERENCES conversations(id) ON DELETE SET NULL,
                      runtime_id TEXT NOT NULL REFERENCES runtimes(id) ON DELETE CASCADE,
                      upstream_turn_id TEXT,
                      started_at TEXT NOT NULL,
                      finished_at TEXT,
                      outcome TEXT CHECK(
                        outcome IN ('completed','interrupted','failed')
                      ),
                      acknowledged_at TEXT,
                      deferred_at TEXT
                    );
                    CREATE UNIQUE INDEX IF NOT EXISTS one_open_turn_per_card
                      ON turns(card_id) WHERE finished_at IS NULL;
                    CREATE TABLE IF NOT EXISTS cleanup_jobs (
                      card_id TEXT PRIMARY KEY REFERENCES cards(id) ON DELETE CASCADE,
                      state TEXT NOT NULL DEFAULT 'pending' CHECK(
                        state IN ('pending','running','done','failed')
                      ),
                      attempts INTEGER NOT NULL DEFAULT 0,
                      last_error TEXT,
                      next_attempt_at TEXT,
                      created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL
                    );
                    """
                )
                now = _now()
                for row in con.execute(
                    "SELECT c.*,n.phase AS old_attention,n.reason AS old_reason,"
                    "n.phase_since AS old_since FROM cards c "
                    "LEFT JOIN attention n ON n.card_id=c.id"
                ).fetchall():
                    old_work = str(row["work_state"] or "active")
                    deleted_at = now if old_work in {"deleting", "deleted"} else None
                    work_state = (
                        "snoozed" if old_work == "parked" else
                        "archived" if old_work in {
                            "completed", "archived", "deleting", "deleted"
                        } else "active"
                    )
                    activity = reason = since = None
                    if work_state == "active":
                        old_attention = str(row["old_attention"] or "")
                        since = row["old_since"] or row["updated_at"] or now
                        if old_attention == "done_unread":
                            activity, reason = "done_unread", "completed"
                        elif old_attention == "needs_user":
                            activity = "needs_user"
                            reason = row["old_reason"] or "next_step"
                        elif old_attention == "running":
                            activity, reason = "needs_user", "status_uncertain"
                        elif row["current_session_id"]:
                            activity, reason = "needs_user", "next_step"
                        else:
                            activity, reason = "needs_user", "first_prompt"
                    con.execute(
                        "UPDATE cards SET work_state=?,agent_activity=?,"
                        "activity_reason=?,activity_since=?,deleted_at=?,"
                        "runtime_policy=?,revision=COALESCE(revision,1) WHERE id=?",
                        (
                            work_state, activity, reason, since, deleted_at,
                            "active" if work_state == "active" else "hibernated",
                            row["id"],
                        ),
                    )
                for session in con.execute(
                    "SELECT * FROM sessions ORDER BY card_id,ordinal,sid"
                ).fetchall():
                    agent = str(session["agent"] or "claude").lower()
                    path = str(session["transcript_path"] or "").strip()
                    conversation_id = None
                    if path:
                        canonical = _canonical_upstream_id(agent, path)
                        conversation_id = _conversation_id(agent, canonical)
                        owner = con.execute(
                            "SELECT card_id FROM conversations WHERE id=?",
                            (conversation_id,),
                        ).fetchone()
                        if not owner or owner["card_id"] == session["card_id"]:
                            con.execute(
                                "INSERT OR IGNORE INTO conversations"
                                "(id,card_id,agent,canonical_upstream_id,"
                                "transcript_path,boundary,created_at) "
                                "VALUES(?,?,?,?,?,?,?)",
                                (
                                    conversation_id, session["card_id"], agent,
                                    canonical, path,
                                    "clear" if session["source"] == "clear" else
                                    ("fork" if session["source"] == "fork" else
                                     ("import" if session["source"] == "import" else
                                      "startup")),
                                    session["started_at"] or now,
                                ),
                            )
                        else:
                            conversation_id = None
                    con.execute(
                        "INSERT OR IGNORE INTO conversation_aliases"
                        "(agent,raw_session_id,conversation_id,card_id,source,"
                        "persistent,observed_at) VALUES(?,?,?,?,?,?,?)",
                        (
                            agent, session["sid"], conversation_id,
                            session["card_id"], session["source"],
                            int(bool(conversation_id)), session["started_at"] or now,
                        ),
                    )
                    current = con.execute(
                        "SELECT current_session_id FROM cards WHERE id=?",
                        (session["card_id"],),
                    ).fetchone()
                    if (conversation_id and current
                            and current["current_session_id"] == session["sid"]):
                        con.execute(
                            "UPDATE cards SET current_conversation_id=? WHERE id=?",
                            (conversation_id, session["card_id"]),
                        )
                # Workbench is a view over live Card identities.  Older
                # delete paths removed a Card from the board but could leave
                # Reader/tab references behind.  Prune them inside the same
                # offline migration transaction so a deleted or unknown Card
                # cannot reappear when the new workbench projection starts.
                known_cards = {
                    str(row[0]) for row in con.execute(
                        "SELECT id FROM cards WHERE deleted_at IS NULL"
                    )
                }
                for workbench in con.execute(
                    "SELECT * FROM workbench_state"
                ).fetchall():
                    open_refs = [
                        ref for ref in _loads(workbench["open_tab_refs"], [])
                        if isinstance(ref, str)
                        and (ref in SYSTEM_TAB_REFS or ref in known_cards)
                    ]
                    open_cards = [
                        ref for ref in open_refs if ref in known_cards
                    ]
                    active_ref = str(workbench["active_tab_ref"] or "")
                    if active_ref not in open_refs:
                        active_ref = open_refs[-1] if open_refs else ""
                    active_card = active_ref if active_ref in known_cards else None
                    readers = {
                        str(card_id): value
                        for card_id, value in _loads(
                            workbench["reader_json"], {}
                        ).items()
                        if str(card_id) in known_cards
                    }
                    before = (
                        _loads(workbench["open_card_ids"], []),
                        workbench["active_card_id"],
                        _loads(workbench["open_tab_refs"], []),
                        workbench["active_tab_ref"],
                        _loads(workbench["reader_json"], {}),
                    )
                    after = (
                        open_cards, active_card, open_refs,
                        active_ref or None, readers,
                    )
                    if before != after:
                        con.execute(
                            "UPDATE workbench_state SET open_card_ids=?,"
                            "active_card_id=?,open_tab_refs=?,active_tab_ref=?,"
                            "reader_json=?,revision=revision+1,updated_at=? "
                            "WHERE profile=?",
                            (
                                _json(open_cards), active_card,
                                _json(open_refs), active_ref or None,
                                _json(readers), now, workbench["profile"],
                            ),
                        )
                con.execute("PRAGMA user_version=11")
                version = 11
            if version < 12:
                if not allow_migrate:
                    raise ControlPlaneError(
                        f"control plane schema {version} requires explicit "
                        f"migration to {SCHEMA_VERSION}")
                columns = {
                    row["name"] for row in con.execute(
                        "PRAGMA table_info(workbench_state)")
                }
                if "project_layout_json" not in columns:
                    con.execute(
                        "ALTER TABLE workbench_state ADD COLUMN "
                        "project_layout_json TEXT NOT NULL DEFAULT '{}'")
                con.execute("PRAGMA user_version=12")
                version = 12
            if version < 13:
                if not allow_migrate:
                    raise ControlPlaneError(
                        f"control plane schema {version} requires explicit "
                        f"migration to {SCHEMA_VERSION}")
                # Resident chat is a typed Workbench system tab, never a Card.
                # It still needs a durable hook-driven status for the tab,
                # workset rail and pet entry. Keep that projection separate
                # from both Card attention and terminal process ownership.
                con.execute(
                    """
                    CREATE TABLE IF NOT EXISTS system_tab_activity (
                      tab_ref TEXT PRIMARY KEY CHECK(
                        tab_ref IN ('chat::claude','chat::codex')
                      ),
                      session_id TEXT NOT NULL UNIQUE,
                      phase TEXT NOT NULL DEFAULT 'idle' CHECK(
                        phase IN ('idle','running','needs_user','done_unread')
                      ),
                      reason TEXT,
                      phase_since TEXT NOT NULL,
                      observed_at TEXT NOT NULL,
                      revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0),
                      updated_at TEXT NOT NULL
                    )
                    """
                )
                con.execute("PRAGMA user_version=13")
                version = 13
            if version < 14:
                if not allow_migrate:
                    raise ControlPlaneError(
                        f"control plane schema {version} requires explicit "
                        f"migration to {SCHEMA_VERSION}")
                con.executescript("""
                    CREATE TABLE IF NOT EXISTS marked_replies (
                      id TEXT PRIMARY KEY,
                      card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                      conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                      source_index INTEGER NOT NULL,
                      text TEXT NOT NULL,
                      created_at TEXT NOT NULL,
                      UNIQUE(card_id, conversation_id, source_index)
                    );
                    CREATE INDEX IF NOT EXISTS marked_replies_card_idx
                      ON marked_replies(card_id, created_at);
                """)
                con.execute("PRAGMA user_version=14")
                version = 14
            if version < 15:
                if not allow_migrate:
                    raise ControlPlaneError(
                        f"control plane schema {version} requires explicit "
                        f"migration to {SCHEMA_VERSION}")
                columns = {row["name"] for row in con.execute(
                    "PRAGMA table_info(marked_replies)")}
                if "terminal_render_json" not in columns:
                    con.execute("ALTER TABLE marked_replies ADD COLUMN terminal_render_json TEXT")
                con.execute("PRAGMA user_version=15")
                version = 15
            if version < 16:
                if not allow_migrate:
                    raise ControlPlaneError(
                        f"control plane schema {version} requires explicit "
                        f"migration to {SCHEMA_VERSION}")
                columns = {row["name"] for row in con.execute(
                    "PRAGMA table_info(marked_replies)")}
                if "question_preview" not in columns:
                    con.execute("ALTER TABLE marked_replies ADD COLUMN question_preview TEXT")
                con.execute("PRAGMA user_version=16")
                version = 16
            if version < 17:
                if not allow_migrate:
                    raise ControlPlaneError(f"control plane schema {version} requires explicit migration to {SCHEMA_VERSION}")
                # SQLite requires foreign_keys to be disabled outside a transaction
                # when replacing referenced tables. No process cleanup runs here.
                con.commit()
                con.execute("PRAGMA foreign_keys=OFF")
                con.execute("BEGIN IMMEDIATE")
                if int(con.execute("PRAGMA user_version").fetchone()[0]) < 17:
                    from _fork_sessions import migrate_terminal_kinds
                    migrate_terminal_kinds(con)
                    con.execute("PRAGMA user_version=17")
                version = 17
            if version < 18:
                if not allow_migrate:
                    raise ControlPlaneError(f"control plane schema {version} requires explicit migration to {SCHEMA_VERSION}")
                from _fork_sessions import migrate_launcher
                migrate_launcher(con)
                con.execute("PRAGMA user_version=18")
                version = 18
            if version < 19:
                if not allow_migrate:
                    raise ControlPlaneError(f"control plane schema {version} requires explicit migration to {SCHEMA_VERSION}")
                columns = {row['name'] for row in con.execute('PRAGMA table_info(cards)')}
                if 'launcher' not in columns:
                    con.execute("ALTER TABLE cards ADD COLUMN launcher TEXT NOT NULL DEFAULT 'claude'")
                    con.execute("UPDATE cards SET launcher='codex' WHERE agent='codex'")
                con.execute("PRAGMA user_version=19")
                version = 19
            if version < 20:
                if not allow_migrate:
                    raise ControlPlaneError(f"control plane schema {version} requires explicit migration to {SCHEMA_VERSION}")
                from _card_workspace import migrate as migrate_workspaces
                migrate_workspaces(con)
                con.execute("PRAGMA user_version=20")
                version = 20
            if version < 21:
                if not allow_migrate:
                    raise ControlPlaneError(f"control plane schema {version} requires explicit migration to {SCHEMA_VERSION}")
                from _workspace_extras import migrate as migrate_workspace_extras
                migrate_workspace_extras(con)
                con.execute("PRAGMA user_version=21")
                version = 21
            if version < 22:
                if not allow_migrate:
                    raise ControlPlaneError(f"control plane schema {version} requires explicit migration to {SCHEMA_VERSION}")
                columns = {row["name"] for row in con.execute("PRAGMA table_info(marked_replies)")}
                if "question_text" not in columns:
                    con.execute("ALTER TABLE marked_replies ADD COLUMN question_text TEXT")
                con.execute("PRAGMA user_version=22")
                version = 22
            if version < 23:
                if not allow_migrate:
                    raise ControlPlaneError(f"control plane schema {version} requires explicit migration to {SCHEMA_VERSION}")
                from _resource_inbox import migrate as migrate_inbox
                migrate_inbox(con)
                con.execute("PRAGMA user_version=23")
                version = 23
            if version < 24:
                if not allow_migrate:
                    raise ControlPlaneError(f"control plane schema {version} requires explicit migration to {SCHEMA_VERSION}")
                from _context_library import migrate as migrate_context
                migrate_context(con)
                con.execute("PRAGMA user_version=24")
                version = 24
            con.execute(
                "INSERT OR IGNORE INTO workbench_state"
                "(profile, open_card_ids, active_card_id, open_tab_refs, active_tab_ref,"
                " reader_json, revision, updated_at) "
                "VALUES('default', '[]', NULL, '[]', NULL, '{}', 0, ?)", (_now(),))

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    def _event(self, con: sqlite3.Connection, event_type: str, *, card_id: str | None,
               attempt_id: str | None = None, generation: int | None = None,
               payload: dict[str, Any] | None = None, event_id: str | None = None,
               created_at: str | None = None) -> bool:
        eid = event_id or "event::" + str(uuid.uuid4())
        cur = con.execute(
            "INSERT OR IGNORE INTO events"
            "(event_id, card_id, attempt_id, generation, type, payload_json, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (eid, card_id, attempt_id, generation, event_type, _json(payload or {}),
             created_at or _now()),
        )
        return cur.rowcount == 1

    @staticmethod
    def _event_row(con: sqlite3.Connection,
                   event_id: str | None) -> sqlite3.Row | None:
        """Return an already committed command/event before touching state.

        Event identity is the idempotency boundary for hook and runtime
        callbacks.  The lookup deliberately happens *before* the projection
        write: doing ``UPDATE ...`` followed by ``INSERT OR IGNORE events``
        prevents duplicate audit rows, but still lets a retried old callback
        roll the current projection backwards.
        """
        if not event_id:
            return None
        return con.execute(
            "SELECT * FROM events WHERE event_id=?", (event_id,),
        ).fetchone()

    @staticmethod
    def _projection(row: sqlite3.Row | dict[str, Any]) -> CardProjection:
        return CardProjection.from_mapping(dict(row))

    @staticmethod
    def _write_projection(con: sqlite3.Connection, card_id: str,
                          projection: CardProjection, now: str) -> None:
        projection.validate()
        con.execute(
            "UPDATE cards SET work_state=?,snoozed_until=?,archived_at=?,"
            "agent_activity=?,activity_reason=?,activity_since=?,"
            "activity_runtime_id=?,activity_turn_id=?,deleted_at=?,"
            "runtime_policy=?,revision=revision+1,updated_at=? WHERE id=?",
            (
                projection.work_state, projection.snoozed_until,
                projection.archived_at, projection.agent_activity,
                projection.activity_reason, projection.activity_since,
                projection.activity_runtime_id, projection.activity_turn_id,
                projection.deleted_at,
                "active" if projection.work_state == "active" else "hibernated",
                now, card_id,
            ),
        )
        # ``attention`` is a compatibility projection only.  Old readers may
        # consume it during the cutover, but no code may reduce it back into a
        # Card.  Non-active Cards intentionally carry no phase.
        if projection.agent_activity:
            con.execute(
                "INSERT INTO attention"
                "(card_id,sid,phase,reason,unread,phase_since,observed_at,updated_at) "
                "VALUES(?,NULL,?,?,?,?,?,?) ON CONFLICT(card_id) DO UPDATE SET "
                "sid=NULL,phase=excluded.phase,reason=excluded.reason,"
                "unread=excluded.unread,phase_since=excluded.phase_since,"
                "observed_at=excluded.observed_at,updated_at=excluded.updated_at",
                (
                    card_id, projection.agent_activity,
                    projection.activity_reason,
                    int(projection.agent_activity == "done_unread"),
                    projection.activity_since or now, now, now,
                ),
            )
        else:
            con.execute("DELETE FROM attention WHERE card_id=?", (card_id,))

    def apply_lifecycle(self, card_id: str, event_type: str, *,
                        reason: str | None = None,
                        until: str | None = None,
                        runtime_id: str | None = None,
                        turn_id: str | None = None,
                        expected_revision: int | None = None,
                        expected_generation: int | None = None,
                        observed_at: str | None = None,
                        event_id: str | None = None,
                        close_workbench: bool | None = None,
                        profile: str = "default") -> dict[str, Any]:
        """Apply one DD-059 domain event and all ledger effects atomically."""
        self.initialize()
        now = _iso(observed_at) if observed_at is not None else _now()
        with self.transaction() as con:
            prior = self._event_row(con, event_id)
            if prior:
                row = con.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
                if not row:
                    raise KeyError(card_id)
                return dict(row)
            row = con.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
            if not row:
                raise KeyError(card_id)
            # Delete is a permanent tombstone, not another recoverable work
            # state. Late hooks and stale browser commands remain useful audit
            # evidence, but they can never mutate or resurrect the Card.
            if row["deleted_at"]:
                self._event(
                    con,
                    ("CardDeleteRepeated" if event_type == "CardDeleted"
                     else "DeletedCardEventIgnored"),
                    card_id=card_id,
                    attempt_id=row["current_attempt_id"],
                    generation=int(row["generation"]),
                    payload={
                        "ignored_event_type": event_type,
                        "reason": reason,
                        "runtime_id": runtime_id,
                        "turn_id": turn_id,
                    },
                    event_id=event_id,
                    created_at=now,
                )
                return dict(row)
            if expected_revision is not None and int(row["revision"]) != int(expected_revision):
                raise StaleRevisionError(
                    f"expected revision {expected_revision}, current {row['revision']}")
            if (expected_generation is not None
                    and int(row["generation"]) != int(expected_generation)):
                raise StaleGenerationError(
                    f"expected generation {expected_generation}, current {row['generation']}")

            projection = self._projection(row)
            stale_pointer = False
            turn = None
            runtime = None
            if runtime_id:
                runtime = con.execute(
                    "SELECT * FROM runtimes WHERE id=?", (runtime_id,),
                ).fetchone()
                if not runtime or runtime["card_id"] != card_id:
                    stale_pointer = True
                elif int(runtime["generation"]) != int(row["generation"]):
                    stale_pointer = True
            if turn_id:
                turn = con.execute("SELECT * FROM turns WHERE id=?", (turn_id,)).fetchone()
                if turn and turn["card_id"] != card_id:
                    stale_pointer = True

            if event_type == "TurnStarted":
                if stale_pointer or not runtime or runtime["stopped_at"]:
                    raise StaleGenerationError("Turn belongs to a non-current Runtime")
                if not turn_id:
                    raise ValueError("TurnStarted requires turn_id")
                existing_turn = con.execute(
                    "SELECT * FROM turns WHERE id=?", (turn_id,),
                ).fetchone()
                if not existing_turn:
                    con.execute(
                        "UPDATE turns SET finished_at=?,outcome='interrupted' "
                        "WHERE card_id=? AND finished_at IS NULL",
                        (now, card_id),
                    )
                    con.execute(
                        "INSERT INTO turns"
                        "(id,card_id,conversation_id,runtime_id,upstream_turn_id,started_at) "
                        "VALUES(?,?,?,?,?,?)",
                        (
                            turn_id, card_id, row["current_conversation_id"],
                            runtime_id, turn_id, now,
                        ),
                    )
            elif event_type in {"TurnCompleted", "TurnFailed", "TurnInterrupted"}:
                outcome = {
                    "TurnCompleted": "completed",
                    "TurnFailed": "failed",
                    "TurnInterrupted": "interrupted",
                }[event_type]
                recovered_turn = False
                # A deploy/schema cutover can happen after the foreground
                # prompt began but before its UserPromptSubmit fact reached
                # the new control plane.  The later completion still carries
                # the exact current Runtime and upstream Turn id.  Recover the
                # missing Turn ledger row atomically instead of letting the
                # Card projection point at a Turn which does not exist.
                #
                # Do not recover over a different currently-running Turn: that
                # is a genuinely late completion and must remain stale.
                if (not turn and turn_id and runtime and not stale_pointer
                        and not runtime["stopped_at"]):
                    conflicting_pointer = (
                        (projection.activity_turn_id
                         and projection.activity_turn_id != turn_id)
                        or (projection.activity_runtime_id
                            and projection.activity_runtime_id != runtime_id)
                    )
                    if conflicting_pointer:
                        stale_pointer = True
                    else:
                        con.execute(
                            "INSERT INTO turns"
                            "(id,card_id,conversation_id,runtime_id,"
                            "upstream_turn_id,started_at,finished_at,outcome) "
                            "VALUES(?,?,?,?,?,?,?,?)",
                            (
                                turn_id, card_id,
                                runtime["conversation_id"]
                                or row["current_conversation_id"],
                                runtime_id, turn_id, now, now, outcome,
                            ),
                        )
                        turn = con.execute(
                            "SELECT * FROM turns WHERE id=?", (turn_id,),
                        ).fetchone()
                        recovered_turn = True
                if turn:
                    con.execute(
                        "UPDATE turns SET finished_at=COALESCE(finished_at,?),"
                        "outcome=COALESCE(outcome,?) WHERE id=?",
                        (now, outcome, turn_id),
                    )
                    if (not recovered_turn and not stale_pointer
                            and (projection.activity_turn_id != turn_id
                                 or (runtime_id
                                     and projection.activity_runtime_id
                                     != runtime_id))):
                        stale_pointer = True
                else:
                    stale_pointer = True
            elif event_type == "TurnAcknowledged":
                # A read acknowledgement is allowed to name only a real Turn
                # owned by this Card.  Without this guard a typo/missing Turn
                # could still drive the Card from done_unread to needs_user;
                # a cross-Card Turn id could even mark the other Card's ledger
                # row acknowledged before the stale-pointer check ran.
                if not turn or turn["card_id"] != card_id:
                    raise InvalidTransitionError(
                        "TurnAcknowledged requires a Turn owned by the Card")
                con.execute(
                    "UPDATE turns SET acknowledged_at=COALESCE(acknowledged_at,?) WHERE id=?",
                    (now, turn_id),
                )
                if (projection.agent_activity != "done_unread"
                        or projection.activity_turn_id != turn_id):
                    stale_pointer = True
            elif event_type == "DriverExited" and runtime:
                con.execute(
                    "UPDATE runtimes SET stopped_at=COALESCE(stopped_at,?),"
                    "exit_reason=COALESCE(exit_reason,?) WHERE id=?",
                    (now, reason or "driver_exited", runtime_id),
                )
                con.execute(
                    "UPDATE turns SET finished_at=COALESCE(finished_at,?),"
                    "outcome=COALESCE(outcome,'interrupted') "
                    "WHERE runtime_id=? AND finished_at IS NULL",
                    (now, runtime_id),
                )
                if (projection.activity_runtime_id
                        and projection.activity_runtime_id != runtime_id):
                    stale_pointer = True

            if event_type in {
                    "CardSnoozed", "CardArchived", "CardIdled", "CardDeleted",
                    "ConversationCleared"}:
                outcome = "interrupted"
                con.execute(
                    "UPDATE turns SET finished_at=?,outcome=?,"
                    "deferred_at=CASE WHEN ?='CardIdled' THEN ? ELSE deferred_at END "
                    "WHERE card_id=? AND finished_at IS NULL",
                    (now, outcome, event_type, now, card_id),
                )
            if event_type in {"CardSnoozed", "CardArchived", "CardIdled", "CardDeleted"}:
                con.execute(
                    "UPDATE runtimes SET stopped_at=COALESCE(stopped_at,?),"
                    "exit_reason=COALESCE(exit_reason,?) "
                    "WHERE card_id=? AND stopped_at IS NULL",
                    (now, event_type.lower(), card_id),
                )

            next_projection = projection
            if not stale_pointer:
                try:
                    next_projection = reduce_card(
                        projection,
                        LifecycleEvent(
                            event_type, now, reason=reason, until=until,
                            runtime_id=runtime_id, turn_id=turn_id,
                        ),
                    )
                except LifecycleTransitionError as error:
                    raise InvalidTransitionError(str(error)) from error
            changed = next_projection != projection
            if changed:
                self._write_projection(con, card_id, next_projection, now)

            if event_type == "CardDeleted":
                if next_projection.deleted_at:
                    con.execute("DELETE FROM marked_replies WHERE card_id=?", (card_id,))
                con.execute(
                    "INSERT OR IGNORE INTO cleanup_jobs"
                    "(card_id,state,attempts,created_at,updated_at) "
                    "VALUES(?,'pending',0,?,?)",
                    (card_id, now, now),
                )
            should_close = (
                event_type in {"CardSnoozed", "CardArchived", "CardDeleted"}
                if close_workbench is None else bool(close_workbench)
            )
            if should_close:
                current = self._workbench_row(con, profile)
                if card_id in current["open_card_ids"]:
                    self._apply_workbench_locked(con, profile, "close", card_id)

            self._event(
                con, event_type if not stale_pointer else "StaleLifecycleEventIgnored",
                card_id=card_id, attempt_id=row["current_attempt_id"],
                generation=int(row["generation"]),
                payload={
                    "reason": reason, "until": until,
                    "runtime_id": runtime_id, "turn_id": turn_id,
                    "stale_pointer": stale_pointer,
                    "previous_revision": int(row["revision"]),
                },
                event_id=event_id, created_at=now,
            )
            return dict(con.execute(
                "SELECT * FROM cards WHERE id=?", (card_id,),
            ).fetchone())

    def register_runtime(self, *, card_id: str, generation: int, agent: str,
                         driver_pid: int, driver_started_at: str,
                         holder_id: str, runtime_nonce: str,
                         conversation_id: str | None = None,
                         observed_at: str | None = None,
                         event_id: str | None = None) -> dict[str, Any]:
        """Register the one exact foreground Agent Runtime for a Card."""
        if not driver_pid or not driver_started_at or not holder_id or not runtime_nonce:
            raise ValueError("exact Runtime identity is incomplete")
        self.initialize()
        now = _iso(observed_at) if observed_at is not None else _now()
        runtime_id = "runtime::" + str(uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"{card_id}:{generation}:{driver_pid}:{driver_started_at}:"
            f"{holder_id}:{runtime_nonce}",
        ))
        with self.transaction() as con:
            row = con.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
            if not row:
                raise KeyError(card_id)
            if row["deleted_at"]:
                raise InvalidTransitionError("deleted Card cannot own a Runtime")
            if row["work_state"] != "active":
                raise InvalidTransitionError(
                    f"{row['work_state']} Card cannot own a live Runtime")
            if int(row["generation"]) != int(generation):
                raise StaleGenerationError(
                    f"runtime generation {generation} is stale")
            existing = con.execute(
                "SELECT * FROM runtimes WHERE card_id=? AND stopped_at IS NULL",
                (card_id,),
            ).fetchone()
            if existing and existing["id"] != runtime_id:
                raise ConflictError(
                    f"Card already owns live Runtime {existing['id']}")
            con.execute(
                "INSERT OR IGNORE INTO runtimes"
                "(id,card_id,conversation_id,generation,agent,driver_pid,"
                "driver_started_at,holder_id,runtime_nonce,started_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    runtime_id, card_id,
                    conversation_id or row["current_conversation_id"],
                    generation, agent or row["agent"], int(driver_pid),
                    driver_started_at, holder_id, runtime_nonce, now,
                ),
            )
            # Exact foreground Runtime readiness is also the successful end of
            # the current launch attempt. Conversation binding is independent:
            # Codex may expose the TUI before its first durable rollout exists.
            if row["current_attempt_id"]:
                con.execute(
                    "UPDATE launch_attempts SET phase='ready',phase_since=?,"
                    "updated_at=? WHERE id=? AND generation=? "
                    "AND phase NOT IN ('ready','failed','cancelled')",
                    (
                        now, now, row["current_attempt_id"], generation,
                    ),
                )
            self._event(
                con, "RuntimeReady", card_id=card_id,
                attempt_id=row["current_attempt_id"], generation=generation,
                payload={"runtime_id": runtime_id, "driver_pid": int(driver_pid)},
                event_id=event_id, created_at=now,
            )
            return dict(con.execute(
                "SELECT * FROM runtimes WHERE id=?", (runtime_id,),
            ).fetchone())

    def agent_runtimes(self, *, live_only: bool = False) -> list[dict[str, Any]]:
        """Return exact foreground Agent Runtime identities for supervision."""
        self.initialize()
        where = " WHERE stopped_at IS NULL" if live_only else ""
        with self.connection() as con:
            return [dict(row) for row in con.execute(
                "SELECT * FROM runtimes" + where + " ORDER BY started_at,id"
            )]

    def reconcile_agent_runtimes(
        self, live_runtime_ids: Iterable[str], *,
        observed_at: str | None = None,
    ) -> dict[str, int]:
        """Converge exact Agent Runtime ledgers after process observation.

        The caller supplies Runtime ids whose exact ``driver_pid + start time +
        holder instance`` all remain live. A missing identity is supervisor
        evidence for ``DriverExited``; the reducer decides visible activity.
        """
        self.initialize()
        live = {str(value) for value in live_runtime_ids if str(value)}
        with self.connection() as con:
            missing = [dict(row) for row in con.execute(
                "SELECT * FROM runtimes WHERE stopped_at IS NULL"
            ) if str(row["id"]) not in live]
        exited = 0
        for runtime in missing:
            before = self.card(str(runtime["card_id"]))
            self.apply_lifecycle(
                str(runtime["card_id"]), "DriverExited",
                reason="holder_not_live",
                runtime_id=str(runtime["id"]),
                expected_generation=int(runtime["generation"]),
                observed_at=observed_at,
                event_id="driver-exited::" + str(runtime["id"]),
            )
            after = self.card(str(runtime["card_id"]))
            before_runtime = next(
                (row for row in (before or {}).get("runtimes", [])
                 if row.get("id") == runtime["id"]), None)
            after_runtime = next(
                (row for row in (after or {}).get("runtimes", [])
                 if row.get("id") == runtime["id"]), None)
            if (before_runtime and not before_runtime.get("stopped_at")
                    and after_runtime and after_runtime.get("stopped_at")):
                exited += 1
        return {"observed": len(missing), "exited": exited}

    def record_driver_exit(self, holder_id: str, *, reason: str,
                           observed_at: str | None = None) -> int:
        """Apply ``DriverExited`` only to Runtimes owned by one exact holder."""
        self.initialize()
        with self.connection() as con:
            runtimes = [dict(row) for row in con.execute(
                "SELECT * FROM runtimes WHERE holder_id=? AND stopped_at IS NULL",
                (str(holder_id),),
            )]
        for runtime in runtimes:
            self.apply_lifecycle(
                str(runtime["card_id"]), "DriverExited",
                reason=str(reason or "driver_exited"),
                runtime_id=str(runtime["id"]),
                expected_generation=int(runtime["generation"]),
                observed_at=observed_at,
                event_id="driver-exited::" + str(runtime["id"]),
            )
        return len(runtimes)

    def cleanup_jobs(self, *, states: Iterable[str] = ("pending", "failed"),
                     limit: int = 100) -> list[dict[str, Any]]:
        """Return bounded post-delete cleanup work for the sole serve owner."""
        wanted = tuple(dict.fromkeys(str(value) for value in states))
        if not wanted:
            return []
        if any(value not in {"pending", "running", "done", "failed"}
               for value in wanted):
            raise ValueError("invalid cleanup job state")
        self.initialize()
        marks = ",".join("?" for _ in wanted)
        with self.connection() as con:
            return [dict(row) for row in con.execute(
                f"SELECT * FROM cleanup_jobs WHERE state IN ({marks}) "
                "ORDER BY updated_at,card_id LIMIT ?",
                (*wanted, max(1, min(int(limit), 1000))),
            )]

    def record_cleanup_result(self, card_id: str, *, ok: bool,
                              error: str | None = None,
                              observed_at: str | None = None) -> dict[str, Any]:
        """Persist one exact-runtime cleanup attempt without reviving a Card."""
        self.initialize()
        now = _iso(observed_at) if observed_at is not None else _now()
        with self.transaction() as con:
            card = con.execute(
                "SELECT deleted_at FROM cards WHERE id=?", (card_id,),
            ).fetchone()
            if not card:
                raise KeyError(card_id)
            if not card["deleted_at"]:
                raise InvalidTransitionError(
                    "cleanup jobs are only valid for deleted Cards")
            con.execute(
                "INSERT INTO cleanup_jobs"
                "(card_id,state,attempts,last_error,next_attempt_at,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(card_id) DO UPDATE SET "
                "state=excluded.state,attempts=cleanup_jobs.attempts+1,"
                "last_error=excluded.last_error,"
                "next_attempt_at=excluded.next_attempt_at,updated_at=excluded.updated_at",
                (
                    card_id, "done" if ok else "failed", 1,
                    None if ok else str(error or "runtime cleanup failed"),
                    None, now, now,
                ),
            )
            self._event(
                con, "CardCleanupCompleted" if ok else "CardCleanupFailed",
                card_id=card_id,
                payload={"error": None if ok else str(error or "runtime cleanup failed")},
                created_at=now,
            )
            return dict(con.execute(
                "SELECT * FROM cleanup_jobs WHERE card_id=?", (card_id,),
            ).fetchone())

    def create_card(self, *, name: str = "", agent: str = "claude", launcher: str | None = None, cwd: str = "",
                    parent_id: str | None = None, worktree: str | None = None,
                    idempotency_key: str, card_id: str | None = None,
                    launch_token: str | None = None, open_tab: bool = True,
                    created_at: str | None = None) -> dict[str, Any]:
        """Atomically create Card + Attempt + optional Workbench tab.

        Repeating an idempotency key returns the original identities without
        incrementing generation or emitting another event.
        """
        if not idempotency_key:
            raise ValueError("idempotency_key is required")
        launcher = launcher or ("codex" if agent == "codex" else "claude")
        if launcher not in (("codex", "codex-home") if agent == "codex" else ("claude",)):
            raise ValueError("launcher does not match agent")
        self.initialize()
        now = created_at or _now()
        with self.transaction() as con:
            prior = con.execute(
                "SELECT a.*, c.id AS resolved_card_id FROM launch_attempts a "
                "JOIN cards c ON c.id=a.card_id WHERE a.idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
            if prior:
                return {
                    "card_id": prior["resolved_card_id"], "attempt_id": prior["id"],
                    "generation": prior["generation"], "token": prior["token"],
                    "created": False,
                }
            cid = card_id or CARD_PREFIX + str(uuid.uuid4())
            attempt_id = ATTEMPT_PREFIX + str(uuid.uuid4())
            token = launch_token or "launch::" + str(uuid.uuid4())
            con.execute(
                "INSERT INTO cards"
                "(id,name,agent,launcher,cwd,parent_id,worktree,work_state,agent_activity,"
                "activity_reason,activity_since,generation,legacy_token,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?, 'active','needs_user','first_prompt',?,1,?,?,?)",
                (cid, (name or "").strip(), agent or "claude", launcher, cwd or "", parent_id,
                 worktree, now, token, now, now),
            )
            con.execute(
                "INSERT INTO launch_attempts"
                "(id,card_id,generation,token,idempotency_key,phase,phase_since,created_at,updated_at) "
                "VALUES(?,?,?,?,?,'queued',?,?,?)",
                (attempt_id, cid, 1, token, idempotency_key, now, now, now),
            )
            con.execute("UPDATE cards SET current_attempt_id=? WHERE id=?", (attempt_id, cid))
            if open_tab:
                self._apply_workbench_locked(con, "default", "open", cid)
            self._event(con, "CardCreated", card_id=cid, attempt_id=attempt_id,
                        generation=1, payload={"agent": agent or "claude", "cwd": cwd or ""})
            self._event(con, "LaunchQueued", card_id=cid, attempt_id=attempt_id, generation=1)
            return {"card_id": cid, "attempt_id": attempt_id, "generation": 1,
                    "token": token, "created": True}

    def finalize_initial_name(self, card_id: str, *, expected_name: str,
                              name: str, event_id: str | None = None,
                              observed_at: str | None = None) -> bool:
        """Replace only the creation placeholder with the first real title.

        Layer 1 owns the initial semantic title, while SQLite owns the stable
        Card name rendered by every surface.  The compare-and-set is the
        boundary between them: a later AI pass can never rename a Card, and a
        user or command that already changed the creation name always wins.
        """
        title = str(name or "").strip()[:60]
        expected = str(expected_name or "").strip()
        if not title or title == expected:
            return False
        self.initialize()
        now = _iso(observed_at) if observed_at is not None else _now()
        with self.transaction() as con:
            if self._event_row(con, event_id):
                return False
            row = con.execute(
                "SELECT name,deleted_at,generation FROM cards WHERE id=?", (card_id,),
            ).fetchone()
            if not row:
                raise KeyError(card_id)
            if row["deleted_at"] or str(row["name"] or "") != expected:
                return False
            con.execute(
                "UPDATE cards SET name=?,revision=revision+1,updated_at=? WHERE id=?",
                (title, now, card_id),
            )
            self._event(
                con, "CardInitialNameFinalized", card_id=card_id,
                generation=int(row["generation"]),
                payload={"from": expected, "to": title}, event_id=event_id,
                created_at=now,
            )
            return True

    def retry_launch(self, card_id: str, expected_generation: int, *,
                     idempotency_key: str, launch_token: str | None = None) -> dict[str, Any]:
        if not idempotency_key:
            raise ValueError("idempotency_key is required")
        self.initialize()
        with self.transaction() as con:
            prior = con.execute(
                "SELECT id,card_id,generation,token FROM launch_attempts WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
            if prior:
                return {**dict(prior), "attempt_id": prior["id"], "created": False}
            card = con.execute("SELECT generation FROM cards WHERE id=?", (card_id,)).fetchone()
            if not card:
                raise KeyError(card_id)
            if int(card["generation"]) != int(expected_generation):
                raise StaleGenerationError(
                    f"expected generation {expected_generation}, current {card['generation']}")
            generation = int(card["generation"]) + 1
            now = _now()
            aid = ATTEMPT_PREFIX + str(uuid.uuid4())
            token = launch_token or "launch::" + str(uuid.uuid4())
            con.execute(
                "UPDATE launch_attempts SET phase='cancelled',updated_at=? "
                "WHERE card_id=? AND generation=? AND phase NOT IN ('ready','failed','cancelled')",
                (now, card_id, expected_generation),
            )
            con.execute(
                "INSERT INTO launch_attempts"
                "(id,card_id,generation,token,idempotency_key,phase,phase_since,created_at,updated_at) "
                "VALUES(?,?,?,?,?,'queued',?,?,?)",
                (aid, card_id, generation, token, idempotency_key, now, now, now),
            )
            con.execute(
                "UPDATE cards SET generation=?,current_attempt_id=?,updated_at=? WHERE id=?",
                (generation, aid, now, card_id),
            )
            self._event(con, "LaunchQueued", card_id=card_id, attempt_id=aid,
                        generation=generation, payload={"retry": True})
            return {"card_id": card_id, "attempt_id": aid, "generation": generation,
                    "token": token, "created": True}

    def advance_attempt(self, attempt_id: str, generation: int, phase: str, *,
                        error_code: str | None = None, error_detail: str | None = None,
                        event_id: str | None = None) -> bool:
        if phase not in ATTEMPT_PHASES:
            raise ValueError(f"invalid attempt phase: {phase}")
        self.initialize()
        with self.transaction() as con:
            if self._event_row(con, event_id):
                return False
            row = con.execute(
                "SELECT a.*,c.generation AS current_generation,c.current_attempt_id "
                "FROM launch_attempts a JOIN cards c ON c.id=a.card_id WHERE a.id=?",
                (attempt_id,),
            ).fetchone()
            if not row:
                raise KeyError(attempt_id)
            if (int(row["generation"]) != int(generation)
                    or int(row["current_generation"]) != int(generation)
                    or row["current_attempt_id"] != attempt_id):
                raise StaleGenerationError(f"attempt {attempt_id} is no longer current")
            now = _now()
            con.execute(
                "UPDATE launch_attempts SET phase=?,phase_since=?,error_code=?,error_detail=?,updated_at=? "
                "WHERE id=?",
                (phase, now, error_code, error_detail, now, attempt_id),
            )
            event_type = "LaunchFailed" if phase == "failed" else (
                "LaunchCancelled" if phase == "cancelled" else
                "".join(part.title() for part in phase.split("_")))
            if phase in {"failed", "cancelled"}:
                card = con.execute(
                    "SELECT * FROM cards WHERE id=?", (row["card_id"],),
                ).fetchone()
                projection = self._projection(card)
                next_projection = reduce_card(
                    projection, LifecycleEvent(event_type, now),
                )
                if next_projection != projection:
                    self._write_projection(
                        con, str(row["card_id"]), next_projection, now,
                    )
            return self._event(
                con, event_type, card_id=row["card_id"], attempt_id=attempt_id,
                generation=generation, payload={"phase": phase, "error_code": error_code,
                                                "error_detail": error_detail},
                event_id=event_id,
            )

    def bind_session(self, *, sid: str, agent: str, source: str = "startup",
                     card_id: str | None = None, launch_token: str | None = None,
                     expected_generation: int | None = None,
                     transcript_path: str | None = None, started_at: str | None = None,
                     event_id: str | None = None) -> dict[str, Any]:
        """Bind a raw Agent SID and, only with durable proof, a Conversation.

        ``sessions/current_session_id`` remain compatibility routing indexes.
        The authoritative Card pointer is ``current_conversation_id`` and can
        only reference a transcript/rollout-backed Conversation.
        """
        if not sid:
            raise ValueError("sid is required")
        if source not in SESSION_SOURCES:
            source = "startup"
        self.initialize()
        with self.transaction() as con:
            prior_event = self._event_row(con, event_id)
            attempt = None
            if launch_token:
                attempt = con.execute(
                    "SELECT * FROM launch_attempts WHERE token=?", (launch_token,)
                ).fetchone()
                if not attempt:
                    raise KeyError(launch_token)
                if card_id and card_id != attempt["card_id"]:
                    raise ConflictError("launch token belongs to another card")
                card_id = attempt["card_id"]
            if not card_id:
                raise ValueError("card_id or launch_token is required")
            card = con.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
            if not card:
                raise KeyError(card_id)
            generation = int(attempt["generation"] if attempt else card["generation"])
            if expected_generation is not None and int(expected_generation) != generation:
                raise StaleGenerationError(
                    f"expected generation {expected_generation}, event belongs to {generation}")
            # A late event may be kept in the event audit, but cannot become current.
            if generation != int(card["generation"]):
                self._event(con, "StaleSessionObserved", card_id=card_id,
                            attempt_id=attempt["id"] if attempt else None,
                            generation=generation, payload={"sid": sid}, event_id=event_id)
                raise StaleGenerationError(f"session event generation {generation} is stale")
            if attempt and attempt["phase"] == "ready" and card["current_session_id"]:
                if card["current_session_id"] != sid:
                    raise ConflictError(
                        f"launch token {launch_token} already bound to {card['current_session_id']}")
            existing = con.execute("SELECT card_id FROM sessions WHERE sid=?", (sid,)).fetchone()
            if existing and existing["card_id"] != card_id:
                raise ConflictError(f"session {sid} already belongs to {existing['card_id']}")
            now = started_at or _now()
            if not existing:
                ordinal = int(con.execute(
                    "SELECT COALESCE(MAX(ordinal),0)+1 FROM sessions WHERE card_id=?",
                    (card_id,),
                ).fetchone()[0])
                con.execute(
                    "INSERT INTO sessions"
                    "(sid,card_id,ordinal,agent,source,transcript_path,started_at) VALUES(?,?,?,?,?,?,?)",
                    (sid, card_id, ordinal, agent or card["agent"], source,
                     transcript_path, now),
                )
            else:
                # Hooks are the authoritative source of transcript identity.
                # In particular, a resumed Codex SID may be bound before the
                # hook/runtime versions converge; later turn facts must repair
                # that missing path without minting another Session. Likewise,
                # a prompt can race ahead of SessionStart in the compatibility
                # inbox: the later explicit /clear source repairs the already-
                # bound Session without changing its Card/attempt/generation.
                if transcript_path:
                    con.execute(
                        "UPDATE sessions SET transcript_path=? WHERE sid=?",
                        (transcript_path, sid),
                    )
                if source == "clear":
                    con.execute(
                        "UPDATE sessions SET source='clear' WHERE sid=?",
                        (sid,),
                    )

            agent_name = str(agent or card["agent"] or "claude").lower()
            path = str(transcript_path or "").strip()
            conversation_id = None
            boundary = (
                "clear" if source == "clear" else
                ("fork" if source == "fork" else
                 ("import" if source == "import" else "startup"))
            )
            if path:
                canonical = _canonical_upstream_id(agent_name, path)
                conversation_id = _conversation_id(agent_name, canonical)
                owner = con.execute(
                    "SELECT card_id FROM conversations "
                    "WHERE agent=? AND canonical_upstream_id=?",
                    (agent_name, canonical),
                ).fetchone()
                if owner and owner["card_id"] != card_id:
                    raise ConflictError(
                        f"Conversation {canonical} belongs to {owner['card_id']}")
                con.execute(
                    "INSERT INTO conversations"
                    "(id,card_id,agent,canonical_upstream_id,transcript_path,"
                    "boundary,created_at) VALUES(?,?,?,?,?,?,?) "
                    "ON CONFLICT(agent,canonical_upstream_id) DO UPDATE SET "
                    "transcript_path=excluded.transcript_path",
                    (
                        conversation_id, card_id, agent_name, canonical, path,
                        boundary, now,
                    ),
                )
            alias = con.execute(
                "SELECT card_id FROM conversation_aliases "
                "WHERE agent=? AND raw_session_id=?",
                (agent_name, sid),
            ).fetchone()
            if alias and alias["card_id"] != card_id:
                raise ConflictError(f"raw SID {sid} belongs to {alias['card_id']}")
            con.execute(
                "INSERT INTO conversation_aliases"
                "(agent,raw_session_id,conversation_id,card_id,source,persistent,observed_at) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(agent,raw_session_id) DO UPDATE SET "
                "conversation_id=COALESCE(excluded.conversation_id,conversation_id),"
                "source=excluded.source,persistent=MAX(persistent,excluded.persistent),"
                "observed_at=excluded.observed_at",
                (
                    agent_name, sid, conversation_id, card_id, source,
                    int(bool(conversation_id)), now,
                ),
            )

            prior_conversation_id = card["current_conversation_id"]
            conversation_changed = bool(
                conversation_id and conversation_id != prior_conversation_id)
            # A raw SID is allowed to seed the legacy route only before any
            # durable Conversation exists.  It may never replace an established
            # route until persistent evidence resolves it.
            route_selected = bool(conversation_id or not card["current_session_id"])
            if route_selected:
                con.execute(
                    "UPDATE cards SET current_session_id=?,"
                    "current_conversation_id=COALESCE(?,current_conversation_id),"
                    "updated_at=? WHERE id=?",
                    (sid, conversation_id, _now(), card_id),
                )
                con.execute(
                    "UPDATE terminal_instances SET session_id=?,updated_at=? "
                    "WHERE card_id=? AND generation=?",
                    (sid, _now(), card_id, generation),
                )
            # One current Card holder may span a Codex /new or equivalent
            # rollout replacement. Terminal/holder instance ledgers remain the
            # same process instances, while their current Session projection
            # must follow the newly bound driver. Adapter history stays in its
            # immutable instance table.
            if route_selected:
                con.execute(
                    "UPDATE terminal_runtime SET session_id=?,updated_at=? "
                    "WHERE card_id=? AND generation=?",
                    (sid, _now(), card_id, generation),
                )
                con.execute(
                    "UPDATE terminal_holder_instances SET session_id=?,updated_at=? "
                    "WHERE card_id=? AND generation=? AND state IN ('reserved','active')",
                    (sid, _now(), card_id, generation),
                )
            if attempt:
                con.execute(
                    "UPDATE launch_attempts SET phase='ready',phase_since=?,updated_at=? WHERE id=?",
                    (_now(), _now(), attempt["id"]),
                )
            if not prior_event:
                self._event(
                    con, "ConversationBound" if conversation_id else "RawSessionObserved",
                    card_id=card_id,
                    attempt_id=attempt["id"] if attempt else card["current_attempt_id"],
                    generation=generation,
                    payload={
                        "sid": sid, "agent": agent_name, "source": source,
                        "conversation_id": conversation_id,
                        "persistent": bool(conversation_id),
                    },
                    event_id=event_id,
                )
            if (conversation_changed and prior_conversation_id
                    and source in {"clear", "startup"}):
                projection = self._projection(card)
                # Hash-named Hook files may drain out of order.  A delayed
                # SessionStart(clear) repairs Conversation/source identity but
                # cannot roll a newer accepted Prompt back to first_prompt.
                causal = not projection.activity_since or str(now) >= str(
                    projection.activity_since)
                next_projection = (
                    reduce_card(
                        projection,
                        LifecycleEvent("ConversationCleared", now),
                    ) if causal else projection
                )
                con.execute(
                    "UPDATE turns SET finished_at=?,outcome='interrupted' "
                    "WHERE card_id=? AND finished_at IS NULL AND started_at<=?",
                    (now, card_id, now),
                )
                if next_projection != projection:
                    self._write_projection(con, card_id, next_projection, now)
                self._event(
                    con, "ConversationCleared", card_id=card_id,
                    attempt_id=attempt["id"] if attempt else card["current_attempt_id"],
                    generation=generation,
                    payload={
                        "conversation_id": conversation_id, "sid": sid,
                        "projection_applied": causal,
                    },
                    event_id=(event_id + "::cleared") if event_id else None,
                )
            return {
                "card_id": card_id, "sid": sid,
                "conversation_id": conversation_id,
                "generation": generation,
                "attempt_id": attempt["id"] if attempt else card["current_attempt_id"],
            }

    def bind_system_tab_session(
        self, tab_ref: str, session_id: str, *, observed_at: str | None = None,
    ) -> bool:
        """Bind a typed non-Card tab to its current public Session identity.

        Codex chat starts under a launch token and later acquires a real SID.
        The stable ``chat::<agent>`` row preserves activity across that rekey;
        Card/session tables remain untouched.
        """
        tab_ref = str(tab_ref or "")
        session_id = str(session_id or "").strip()
        if tab_ref not in SYSTEM_TAB_REFS:
            raise ValueError("invalid system tab ref")
        if not session_id:
            raise ValueError("system tab session id is required")
        self.initialize()
        now = _iso(observed_at)
        with self.transaction() as con:
            row = con.execute(
                "SELECT * FROM system_tab_activity WHERE tab_ref=?", (tab_ref,),
            ).fetchone()
            if row and str(row["session_id"]) == session_id:
                return False
            # Exact-holder Hooks can be delivered late. Never let an older
            # token/SID fact replace a newer activity owner.
            if row and str(now) < str(row["observed_at"]):
                return False
            next_revision = int(row["revision"]) + 1 if row else 1
            event_id = (
                "system-tab-session::" + tab_ref + "::" + session_id
                + "::" + str(next_revision)
            )
            if row:
                con.execute(
                    "UPDATE system_tab_activity SET session_id=?,"
                    "observed_at=?,revision=revision+1,updated_at=? "
                    "WHERE tab_ref=?",
                    (session_id, now, now, tab_ref),
                )
            else:
                con.execute(
                    "INSERT INTO system_tab_activity"
                    "(tab_ref,session_id,phase,reason,phase_since,observed_at,"
                    "revision,updated_at) VALUES(?,?,'idle',NULL,?,?,1,?)",
                    (tab_ref, session_id, now, now, now),
                )
            self._event(
                con, "SystemTabSessionBound", card_id=None,
                payload={"tab_ref": tab_ref, "session_id": session_id},
                event_id=event_id, created_at=now,
            )
            return True

    def record_system_tab_activity(
        self, *, tab_ref: str, session_id: str, phase: str,
        reason: str | None = None, observed_at: str | None = None,
        event_id: str | None = None,
    ) -> bool:
        """Commit exact-holder activity for a typed non-Card Workbench tab."""
        tab_ref = str(tab_ref or "")
        session_id = str(session_id or "").strip()
        if tab_ref not in SYSTEM_TAB_REFS:
            raise ValueError("invalid system tab ref")
        if not session_id:
            raise ValueError("system tab session id is required")
        if phase not in {"idle", "running", "needs_user", "done_unread"}:
            raise ValueError("invalid system tab activity")
        self.initialize()
        observed = _iso(observed_at)
        with self.transaction() as con:
            if self._event_row(con, event_id):
                return False
            row = con.execute(
                "SELECT * FROM system_tab_activity WHERE tab_ref=?", (tab_ref,),
            ).fetchone()
            if row and str(observed) < str(row["observed_at"]):
                self._event(
                    con, "SystemTabActivityIgnored", card_id=None,
                    payload={
                        "tab_ref": tab_ref, "session_id": session_id,
                        "phase": phase, "reason": reason, "stale": True,
                    },
                    event_id=event_id, created_at=observed,
                )
                return False
            changed = bool(
                not row
                or str(row["session_id"]) != session_id
                or str(row["phase"]) != phase
                or row["reason"] != reason
            )
            phase_since = (
                observed if not row or str(row["phase"]) != phase
                else str(row["phase_since"])
            )
            revision = (int(row["revision"]) + 1 if row and changed else
                        int(row["revision"]) if row else 1)
            con.execute(
                "INSERT INTO system_tab_activity"
                "(tab_ref,session_id,phase,reason,phase_since,observed_at,"
                "revision,updated_at) VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(tab_ref) DO UPDATE SET "
                "session_id=excluded.session_id,phase=excluded.phase,"
                "reason=excluded.reason,phase_since=excluded.phase_since,"
                "observed_at=excluded.observed_at,revision=excluded.revision,"
                "updated_at=excluded.updated_at",
                (
                    tab_ref, session_id, phase, reason, phase_since,
                    observed, revision, observed,
                ),
            )
            self._event(
                con, "SystemTabActivityChanged", card_id=None,
                payload={
                    "tab_ref": tab_ref, "session_id": session_id,
                    "phase": phase, "reason": reason, "changed": changed,
                },
                event_id=event_id, created_at=observed,
            )
            return changed

    def record_system_tab_hook_ignored(
        self, *, tab_ref: str, sid: str, hook_event: str,
        turn_id: str | None, reason: str | None, observed_at: str | None,
        event_id: str,
    ) -> None:
        if tab_ref not in SYSTEM_TAB_REFS:
            raise ValueError("invalid system tab ref")
        self.initialize()
        with self.transaction() as con:
            if not self._event_row(con, event_id):
                self._event(
                    con, "SystemTabHookIgnored", card_id=None,
                    payload={"tab_ref": tab_ref, "session_id": sid,
                             "hook_event": hook_event, "turn_id": turn_id,
                             "reason": reason},
                    event_id=event_id, created_at=_iso(observed_at),
                )

    def system_tab_activity(self, tab_ref: str) -> dict[str, Any] | None:
        if str(tab_ref or "") not in SYSTEM_TAB_REFS:
            return None
        self.initialize()
        with self.connection() as con:
            return self._row(con.execute(
                "SELECT * FROM system_tab_activity WHERE tab_ref=?",
                (str(tab_ref),),
            ).fetchone())

    def acknowledge_system_tab_activity(
        self, tab_ref: str, session_id: str, *, observed_at: str | None = None,
    ) -> dict[str, Any] | None:
        """Acknowledge the current completed result of a typed system tab.

        Resident chat is not a Card, but its unread result is still durable
        control-plane state.  Opening the exact current chat session moves only
        ``done_unread`` to ``needs_user(next_step)``.  A concurrently-started
        newer Turn therefore wins, and an old token cannot acknowledge a later
        SID after Codex rekeys the tab.
        """
        tab_ref = str(tab_ref or "")
        session_id = str(session_id or "").strip()
        if tab_ref not in SYSTEM_TAB_REFS:
            raise ValueError("invalid system tab ref")
        if not session_id:
            raise ValueError("system tab session id is required")
        self.initialize()
        now = _iso(observed_at)
        with self.transaction() as con:
            row = con.execute(
                "SELECT * FROM system_tab_activity WHERE tab_ref=?", (tab_ref,),
            ).fetchone()
            if (not row or str(row["session_id"]) != session_id
                    or str(row["phase"]) != "done_unread"):
                return self._row(row)
            revision = int(row["revision"]) + 1
            con.execute(
                "UPDATE system_tab_activity SET phase='needs_user',"
                "reason='next_step',phase_since=?,observed_at=?,revision=?,"
                "updated_at=? WHERE tab_ref=? AND session_id=? "
                "AND phase='done_unread' AND revision=?",
                (
                    now, now, revision, now, tab_ref, session_id,
                    int(row["revision"]),
                ),
            )
            changed = con.execute("SELECT changes()").fetchone()[0] == 1
            if changed:
                self._event(
                    con, "SystemTabActivityAcknowledged", card_id=None,
                    payload={
                        "tab_ref": tab_ref, "session_id": session_id,
                        "phase": "needs_user", "reason": "next_step",
                    },
                    event_id=(
                        "system-tab-ack::" + tab_ref + "::" + session_id
                        + "::" + str(revision)
                    ),
                    created_at=now,
                )
            return self._row(con.execute(
                "SELECT * FROM system_tab_activity WHERE tab_ref=?",
                (tab_ref,),
            ).fetchone())

    def system_tab_session_ids(self) -> list[str]:
        """Return the bounded current identities of typed non-Card tabs."""
        self.initialize()
        with self.connection() as con:
            rows = con.execute(
                "SELECT session_id FROM system_tab_activity ORDER BY tab_ref",
            ).fetchall()
        return [str(row["session_id"]) for row in rows if row["session_id"]]

    def record_attention(self, *, card_id: str, sid: str | None, phase: str,
                         reason: str | None = None, unread: bool | None = None,
                         generation: int | None = None, event_id: str | None = None,
                         observed_at: str | None = None,
                         transcript_path: str | None = None,
                         runtime_id: str | None = None,
                         turn_id: str | None = None) -> bool:
        """Compatibility adapter from old attention phases to DD-059 events.

        It deliberately does not preserve the old semantics: SessionStart,
        SessionEnd, missing Runtime evidence, and timeouts cannot manufacture
        ``idle`` or any other current Card state.
        """
        if phase not in ATTENTION_PHASES:
            raise ValueError(f"invalid attention phase: {phase}")
        self.initialize()
        with self.transaction() as con:
            card = con.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
            if not card:
                raise KeyError(card_id)
            if generation is not None and int(generation) != int(card["generation"]):
                raise StaleGenerationError(f"attention generation {generation} is stale")
            if sid:
                owner = con.execute("SELECT card_id FROM sessions WHERE sid=?", (sid,)).fetchone()
                if owner and owner["card_id"] != card_id:
                    raise ConflictError(f"session {sid} belongs to another card")
                if transcript_path:
                    con.execute(
                        "UPDATE sessions SET transcript_path=? "
                        "WHERE sid=? AND card_id=?",
                        (transcript_path, sid, card_id),
                    )
            before_revision = int(card["revision"])
            selected_runtime = runtime_id or card["activity_runtime_id"]
            selected_turn = turn_id or card["activity_turn_id"]

        domain_event = None
        if phase == "running":
            domain_event = "TurnStarted" if selected_runtime else "EvidenceConflict"
            if selected_runtime and not selected_turn:
                selected_turn = "turn::" + str(uuid.uuid5(
                    uuid.NAMESPACE_URL, event_id or str(uuid.uuid4())))
        elif phase == "done_unread":
            domain_event = "TurnCompleted" if selected_turn else "EvidenceConflict"
        elif phase == "needs_user":
            domain_event = "UserInputRequired"
        elif phase == "error":
            domain_event = "TurnFailed" if selected_turn else "EvidenceConflict"
        elif phase == "idle" and reason in {"user_deferred", "migration_confirmed"}:
            domain_event = "CardIdled"
        elif phase in {"ended", "unknown", "not_started", "idle"}:
            domain_event = "SessionEnded"
        if domain_event is None:
            return False
        result = self.apply_lifecycle(
            card_id, domain_event,
            reason=reason,
            runtime_id=selected_runtime,
            turn_id=selected_turn,
            expected_generation=generation,
            observed_at=observed_at,
            event_id=event_id,
        )
        return int(result["revision"]) != before_revision

    def record_candidate_stop(self, *, card_id: str, sid: str,
                              generation: int, terminal_state: str | None,
                              observed_at: str | None = None,
                              event_id: str | None = None) -> bool:
        """Audit a Codex Stop which did not end its durable rollout turn."""
        self.initialize()
        with self.transaction() as con:
            if self._event_row(con, event_id):
                return False
            card = con.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
            if not card:
                raise KeyError(card_id)
            if int(generation) != int(card["generation"]):
                raise StaleGenerationError(f"attention generation {generation} is stale")
            owner = con.execute(
                "SELECT card_id FROM sessions WHERE sid=?", (sid,),
            ).fetchone()
            if not owner or owner["card_id"] != card_id:
                raise ConflictError(f"session {sid} does not belong to {card_id}")
            if card["current_session_id"] and card["current_session_id"] != sid:
                raise StaleGenerationError(
                    f"session {sid} is historical; current is {card['current_session_id']}")
            observed = _iso(observed_at) if observed_at is not None else _now()
            return self._event(
                con, "CandidateStopIgnored", card_id=card_id,
                attempt_id=card["current_attempt_id"],
                generation=int(card["generation"]),
                payload={
                    "sid": sid,
                    "terminal_state": terminal_state or "unconfirmed",
                    "observed_at": observed,
                },
                event_id=event_id, created_at=observed,
            )

    def record_historical_alias_event(
            self, *, card_id: str, sid: str, generation: int,
            hook_event: str, turn_id: str | None,
            terminal_state: str | None,
            observed_at: str | None = None,
            event_id: str | None = None) -> bool:
        """Audit a raw Codex alias Hook which cannot own current Attention."""
        self.initialize()
        with self.transaction() as con:
            if self._event_row(con, event_id):
                return False
            card = con.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
            if not card:
                raise KeyError(card_id)
            if int(generation) != int(card["generation"]):
                raise StaleGenerationError(f"attention generation {generation} is stale")
            owner = con.execute(
                "SELECT card_id FROM sessions WHERE sid=?", (sid,),
            ).fetchone()
            if not owner or owner["card_id"] != card_id:
                raise ConflictError(f"session {sid} does not belong to {card_id}")
            current_sid = str(card["current_session_id"] or "")
            if not current_sid or current_sid == sid:
                raise StaleGenerationError(
                    f"session {sid} is no longer a historical alias"
                )
            observed = _iso(observed_at) if observed_at is not None else _now()
            return self._event(
                con, "HistoricalAliasEventIgnored", card_id=card_id,
                attempt_id=card["current_attempt_id"],
                generation=int(card["generation"]),
                payload={
                    "sid": sid,
                    "current_sid": current_sid,
                    "hook_event": hook_event,
                    "turn_id": turn_id,
                    "terminal_state": terminal_state or "unconfirmed",
                    "observed_at": observed,
                },
                event_id=event_id, created_at=observed,
            )

    def record_interrupt_candidate(self, *, card_id: str, sid: str,
                                   generation: int, runtime_id: str,
                                   turn_id: str, event_id: str | None = None) -> bool:
        """Audit a UI Esc hint without treating it as a Turn boundary."""
        self.initialize()
        with self.transaction() as con:
            if self._event_row(con, event_id):
                return False
            card = con.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
            if not card:
                raise KeyError(card_id)
            if int(card["generation"]) != int(generation):
                raise StaleGenerationError("interrupt candidate generation is stale")
            if (str(card["current_session_id"] or "") != sid
                    or str(card["activity_runtime_id"] or "") != runtime_id
                    or str(card["activity_turn_id"] or "") != turn_id
                    or str(card["agent_activity"] or "") != "running"):
                raise StaleGenerationError("interrupt candidate no longer owns the current Turn")
            owner = con.execute(
                "SELECT card_id FROM sessions WHERE sid=?", (sid,),
            ).fetchone()
            if not owner or owner["card_id"] != card_id:
                raise ConflictError(f"session {sid} does not belong to {card_id}")
            return self._event(
                con, "TurnInterruptRequested", card_id=card_id,
                attempt_id=card["current_attempt_id"], generation=generation,
                payload={"sid": sid, "runtime_id": runtime_id, "turn_id": turn_id},
                event_id=event_id,
            )

    def upsert_terminal(self, *, terminal_id: str, card_id: str, generation: int,
                        attempt_id: str | None = None, session_id: str | None = None,
                        route_key: str | None = None, holder_phase: str = "unknown",
                        transport_phase: str = "absent", pid: int | None = None,
                        port: int | None = None, heartbeat_at: str | None = None,
                        event_id: str | None = None) -> bool:
        if holder_phase not in HOLDER_PHASES or transport_phase not in TRANSPORT_PHASES:
            raise ValueError("invalid terminal phase")
        self.initialize()
        with self.transaction() as con:
            if self._event_row(con, event_id):
                return False
            card = con.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
            if not card:
                raise KeyError(card_id)
            if int(generation) != int(card["generation"]):
                raise StaleGenerationError(f"terminal generation {generation} is stale")
            now = _now()
            con.execute(
                "INSERT INTO terminal_instances"
                "(id,card_id,attempt_id,session_id,generation,route_key,holder_phase,transport_phase,"
                "pid,port,heartbeat_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET attempt_id=excluded.attempt_id,"
                "session_id=excluded.session_id,route_key=excluded.route_key,"
                "holder_phase=excluded.holder_phase,transport_phase=excluded.transport_phase,"
                "pid=excluded.pid,port=excluded.port,heartbeat_at=excluded.heartbeat_at,"
                "updated_at=excluded.updated_at",
                (terminal_id, card_id, attempt_id, session_id, generation, route_key,
                 holder_phase, transport_phase, pid, port, heartbeat_at, now, now),
            )
            event_type = {
                "interactive": "TerminalInteractive", "connecting": "TerminalConnecting",
                "disconnected": "TerminalDisconnected", "failed": "TerminalDisconnected",
            }.get(transport_phase, "TerminalChanged")
            return self._event(con, event_type, card_id=card_id, attempt_id=attempt_id,
                               generation=generation,
                               payload={"terminal_id": terminal_id, "holder": holder_phase,
                                        "transport": transport_phase, "pid": pid, "port": port},
                               event_id=event_id)

    @staticmethod
    def _runtime_entry(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        value = dict(row)
        for key in ("based", "happy", "new_card", "input_started", "interactive"):
            value[key] = bool(value.get(key))
        return value

    def terminal_runtimes(self) -> list[dict[str, Any]]:
        """Current owner routing projection, including non-Card resident chat."""
        self.initialize()
        with self.connection() as con:
            return [
                self._runtime_entry(row)  # type: ignore[arg-type]
                for row in con.execute(
                    "SELECT * FROM terminal_runtime ORDER BY identity_key"
                ).fetchall()
            ]

    def terminal_runtime(self, identity: str) -> dict[str, Any] | None:
        """Resolve the current runtime by public identity or immutable route."""
        self.initialize()
        with self.connection() as con:
            row = con.execute(
                "SELECT * FROM terminal_runtime "
                "WHERE identity_key=? OR route_key=?",
                (str(identity), str(identity)),
            ).fetchone()
            return self._runtime_entry(row)

    def terminal_adapters(
        self, *, states: tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        """Return durable ttyd process instances, including superseded ones."""
        self.initialize()
        if states and any(state not in TERMINAL_ADAPTER_STATES for state in states):
            raise ValueError("invalid terminal adapter state")
        with self.connection() as con:
            if states:
                marks = ",".join("?" for _ in states)
                rows = con.execute(
                    "SELECT * FROM terminal_adapter_instances "
                    f"WHERE state IN ({marks}) ORDER BY created_at,id",
                    tuple(states),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT * FROM terminal_adapter_instances ORDER BY created_at,id"
                ).fetchall()
            return [dict(row) for row in rows]

    def terminal_holders(
        self, *, card_id: str | None = None,
        states: tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        """Return durable exact holder instances, including non-current ones."""
        self.initialize()
        if states and any(state not in TERMINAL_HOLDER_STATES for state in states):
            raise ValueError("invalid terminal holder state")
        clauses: list[str] = []
        args: list[Any] = []
        if card_id is not None:
            clauses.append("card_id=?")
            args.append(str(card_id))
        if states:
            marks = ",".join("?" for _ in states)
            clauses.append(f"state IN ({marks})")
            args.extend(states)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.connection() as con:
            rows = con.execute(
                "SELECT * FROM terminal_holder_instances" + where
                + " ORDER BY created_at,id",
                tuple(args),
            ).fetchall()
            return [dict(row) for row in rows]

    def retire_unclaimed_terminal_adapters(self) -> int:
        """Move every non-terminal adapter outside the current projection to retiring."""
        self.initialize()
        now = _now()
        with self.transaction() as con:
            cur = con.execute(
                "UPDATE terminal_adapter_instances SET state='retiring',updated_at=? "
                "WHERE state IN ('reserved','active') AND id NOT IN ("
                "SELECT adapter_id FROM terminal_runtime WHERE adapter_id IS NOT NULL)",
                (now,),
            )
            return int(cur.rowcount)

    def claim_reserved_terminal_adapter(self, adapter_id: str, *, pid: int) -> bool:
        """Publish the uniquely observed PID for a crash-window reservation."""
        self.initialize()
        with self.transaction() as con:
            row = con.execute(
                "SELECT state,pid FROM terminal_adapter_instances WHERE id=?",
                (str(adapter_id),),
            ).fetchone()
            if not row or row["state"] not in ("reserved", "retiring"):
                return False
            if row["pid"] is not None and int(row["pid"]) != int(pid):
                return False
            con.execute(
                "UPDATE terminal_adapter_instances SET pid=?,updated_at=? WHERE id=?",
                (int(pid), _now(), str(adapter_id)),
            )
            return True

    def authorize_terminal_adapter_stop(
        self, adapter_id: str, *, route_key: str, pid: int, port: int,
    ) -> tuple[bool, str]:
        """Authorize an exact current or superseded adapter instance stop."""
        self.initialize()
        with self.connection() as con:
            row = con.execute(
                "SELECT route_key,pid,port,state FROM terminal_adapter_instances "
                "WHERE id=?",
                (str(adapter_id),),
            ).fetchone()
            if not row:
                return False, "adapter_missing"
            if row["state"] not in ("reserved", "active", "retiring"):
                return False, "adapter_terminal"
            actual = (
                str(row["route_key"]),
                int(row["pid"]) if row["pid"] is not None else None,
                int(row["port"]),
            )
            if actual != (str(route_key), int(pid), int(port)):
                return False, "adapter_changed"
            return True, "authorized"

    def finish_terminal_adapter(
        self, adapter_id: str, *, state: str, reason: str,
    ) -> bool:
        """Commit one adapter's terminal state after the process boundary is verified."""
        if state not in ("stopped", "failed"):
            raise ValueError("adapter finish state must be stopped or failed")
        self.initialize()
        now = _now()
        with self.transaction() as con:
            cur = con.execute(
                "UPDATE terminal_adapter_instances SET state=?,stopped_at=?,"
                "stop_reason=?,updated_at=? WHERE id=? "
                "AND state IN ('reserved','active','retiring')",
                (state, now, str(reason), now, str(adapter_id)),
            )
            return cur.rowcount == 1

    def authorize_terminal_stop(
        self, identity: str, *, revision: int, route_key: str,
        pid: int, port: int,
    ) -> tuple[bool, str]:
        """Revalidate one destructive adapter command at the durable boundary."""
        self.initialize()
        with self.connection() as con:
            row = con.execute(
                "SELECT * FROM terminal_runtime "
                "WHERE identity_key=? OR route_key=?",
                (str(identity), str(identity)),
            ).fetchone()
            if not row:
                return False, "runtime_missing"
            expected = {
                "revision": int(revision),
                "route_key": str(route_key),
                "pid": int(pid),
                "port": int(port),
            }
            actual = {
                "revision": int(row["revision"]),
                "route_key": str(row["route_key"]),
                "pid": int(row["pid"]) if row["pid"] is not None else None,
                "port": int(row["port"]) if row["port"] is not None else None,
            }
            if actual != expected:
                return False, "runtime_changed"
            if row["kind"] == "card":
                card = con.execute(
                    "SELECT generation FROM cards WHERE id=?", (row["card_id"],)
                ).fetchone()
                if not card:
                    return False, "card_missing"
                if int(row["generation"]) != int(card["generation"]):
                    return False, "generation_changed"
            return True, "authorized"

    def authorize_terminal_holder_stop(
        self, holder_id: str, *, holder_kind: str,
        holder_namespace: str, holder_name: str,
    ) -> tuple[bool, str]:
        """Authorize an exact holder even after its current projection vanished."""
        self.initialize()
        with self.connection() as con:
            row = con.execute(
                "SELECT holder_kind,holder_namespace,holder_name,state "
                "FROM terminal_holder_instances WHERE id=?",
                (str(holder_id),),
            ).fetchone()
            if not row:
                return False, "holder_missing"
            if row["state"] not in ("reserved", "active"):
                return False, "holder_terminal"
            if (
                str(row["holder_kind"] or "") != str(holder_kind)
                or str(row["holder_namespace"] or "") != str(holder_namespace)
                or str(row["holder_name"] or "") != str(holder_name)
            ):
                return False, "holder_changed"
            return True, "authorized"

    def finish_terminal_holder(
        self, holder_id: str, *, state: str, reason: str,
    ) -> bool:
        """Commit a holder terminal state after the process boundary is verified."""
        if state not in ("stopped", "failed"):
            raise ValueError("holder finish state must be stopped or failed")
        self.initialize()
        now = _now()
        with self.transaction() as con:
            cur = con.execute(
                "UPDATE terminal_holder_instances SET state=?,stopped_at=?,"
                "stop_reason=?,updated_at=? WHERE id=? "
                "AND state IN ('reserved','active')",
                (state, now, str(reason), now, str(holder_id)),
            )
            return cur.rowcount == 1

    def sync_terminal_runtime(
        self, entries: dict[str, dict[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        """Atomically persist the sole serve owner's complete runtime registry.

        The caller owns the cache lease. Revisions change only when the actual
        adapter or holder identity changes, so a presentation-only flag update
        cannot invalidate an in-flight safety check.
        """
        self.initialize()
        normalized: dict[str, dict[str, Any]] = {}
        for identity, raw in entries.items():
            if not isinstance(raw, dict):
                raise ValueError("terminal runtime entry must be an object")
            identity_key = str(identity or "").strip()
            route_key = str(raw.get("route_key") or identity_key).strip()
            kind = str(raw.get("kind") or ("card" if raw.get("card_id") else "chat"))
            if not identity_key or not route_key:
                raise ValueError("terminal identity and route are required")
            if kind not in TERMINAL_RUNTIME_KINDS:
                raise ValueError("invalid terminal runtime kind")
            card_id = str(raw.get("card_id") or "") or None
            generation = (
                int(raw["generation"]) if raw.get("generation") is not None else None
            )
            if kind in ("card", "fork") and (not card_id or generation is None):
                raise ValueError("card runtime requires card_id and generation")
            if kind == "chat" and card_id:
                raise ValueError("chat runtime cannot own a card")
            holder_id = str(raw.get("holder_id") or "") or None
            holder_kind = str(
                raw.get("holder") or raw.get("holder_kind") or ""
            ) or None
            holder_name = str(
                raw.get("name") or raw.get("holder_name") or ""
            ) or None
            holder_namespace = str(raw.get("holder_namespace") or "")
            if holder_kind and not holder_name:
                raise ValueError("terminal holder requires a name")
            if holder_name and not holder_kind:
                raise ValueError("terminal holder requires a kind")
            if holder_id and not holder_kind:
                raise ValueError("terminal holder id requires an exact holder")
            if holder_kind not in TERMINAL_HOLDER_KINDS and holder_kind is not None:
                raise ValueError("invalid terminal holder kind")
            # Existing callers predate the namespace field.  The production
            # serve always supplies its configured socket; this fallback keeps
            # direct Store users and schema-v6 recovery deterministic.
            if holder_kind == "tmux" and not holder_namespace:
                holder_namespace = "stray"
            normalized[identity_key] = {
                "identity_key": identity_key,
                "route_key": route_key,
                "kind": kind,
                "adapter_id": str(raw.get("adapter_id") or "") or None,
                "terminal_id": str(raw.get("terminal_id") or "") or None,
                "card_id": card_id,
                "generation": generation,
                "session_id": str(raw.get("session_id") or "") or None,
                "holder_id": holder_id,
                "holder_kind": holder_kind,
                "holder_namespace": holder_namespace,
                "holder_name": holder_name,
                "agent": str(raw.get("agent") or "claude"),
                "pid": int(raw["pid"]) if raw.get("pid") is not None else None,
                "port": int(raw["port"]) if raw.get("port") is not None else None,
                "spawned_at": float(raw.get("spawned_at") or 0),
                "based": int(bool(raw.get("based", True))),
                "happy": int(bool(raw.get("happy"))),
                "new_card": int(bool(raw.get("new_card"))),
                "input_started": int(bool(raw.get("input_started"))),
                "interactive": int(bool(raw.get("interactive"))),
                "adapter_status": str(raw.get("adapter_status") or "connecting"),
            }
        if len({item["route_key"] for item in normalized.values()}) != len(normalized):
            raise ConflictError("terminal route belongs to more than one identity")

        written: dict[str, dict[str, Any]] = {}
        with self.transaction() as con:
            current = {
                row["identity_key"]: row
                for row in con.execute("SELECT * FROM terminal_runtime").fetchall()
            }
            by_route = {row["route_key"]: row for row in current.values()}
            now = _now()
            for identity, item in normalized.items():
                if item["kind"] == "fork":
                    fork = con.execute("SELECT card_id FROM fork_sessions WHERE id=?", (identity,)).fetchone()
                    if not fork or fork[0] != item["card_id"]:
                        raise ConflictError("fork terminal has no enrolled auxiliary owner")
                if item["kind"] == "card":
                    card = con.execute(
                        "SELECT generation FROM cards WHERE id=?", (item["card_id"],)
                    ).fetchone()
                    if not card:
                        raise KeyError(item["card_id"])
                    if int(card["generation"]) != int(item["generation"]):
                        raise StaleGenerationError(
                            f"terminal runtime generation {item['generation']} is stale")
                identity_row = current.get(identity)
                route_row = by_route.get(item["route_key"])
                # A Session rollover may briefly leave two projections for the
                # same holder: the newly-current identity (holder-only) and the
                # still-live adapter under its immutable old route.  Converging
                # them selects both the target identity and the old route, so
                # remove the route incumbent before updating the target row.
                # Looking up with ``identity OR route`` used to choose only the
                # identity row and then hit the route UNIQUE constraint, which
                # poisoned every later terminal registry write.
                if (
                    identity_row is not None and route_row is not None
                    and identity_row["identity_key"] != route_row["identity_key"]
                ):
                    if (
                        route_row["adapter_id"]
                        and route_row["adapter_id"] != item["adapter_id"]
                    ):
                        con.execute(
                            "UPDATE terminal_adapter_instances "
                            "SET state='retiring',updated_at=? "
                            "WHERE id=? AND state IN ('reserved','active')",
                            (now, route_row["adapter_id"]),
                        )
                    con.execute(
                        "DELETE FROM terminal_runtime WHERE identity_key=?",
                        (route_row["identity_key"],),
                    )
                old = identity_row or route_row
                if old and old["identity_key"] != identity:
                    if (
                        old["adapter_id"]
                        and old["adapter_id"] != item["adapter_id"]
                    ):
                        con.execute(
                            "UPDATE terminal_adapter_instances "
                            "SET state='retiring',updated_at=? "
                            "WHERE id=? AND state IN ('reserved','active')",
                            (now, old["adapter_id"]),
                        )
                    con.execute(
                        "DELETE FROM terminal_runtime WHERE identity_key=?",
                        (old["identity_key"],),
                    )
                adapter_id = item["adapter_id"]
                if adapter_id:
                    adapter_state = "active" if item["pid"] is not None else "reserved"
                    adapter = con.execute(
                        "SELECT * FROM terminal_adapter_instances WHERE id=?",
                        (adapter_id,),
                    ).fetchone()
                    adapter_identity = (
                        item["route_key"], item["kind"],
                        item["card_id"], item["generation"], item["port"],
                    )
                    if item["port"] is None:
                        raise ValueError("adapter instance requires a port")
                    if adapter:
                        existing_identity = (
                            adapter["route_key"], adapter["kind"], adapter["card_id"],
                            adapter["generation"], adapter["port"],
                        )
                        if existing_identity != adapter_identity:
                            raise ConflictError("terminal adapter identity changed")
                        if adapter["state"] in ("stopped", "failed"):
                            raise ConflictError("terminal adapter is already finished")
                        con.execute(
                            "UPDATE terminal_adapter_instances SET identity_key=?,"
                            "pid=?,state=?,spawned_at=?,updated_at=? WHERE id=?",
                            (
                                item["identity_key"], item["pid"], adapter_state,
                                item["spawned_at"], now, adapter_id,
                            ),
                        )
                    else:
                        con.execute(
                            "INSERT INTO terminal_adapter_instances"
                            "(id,identity_key,route_key,kind,card_id,generation,pid,"
                            "port,state,spawned_at,created_at,updated_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                adapter_id, item["identity_key"], item["route_key"],
                                item["kind"], item["card_id"], item["generation"],
                                item["pid"], item["port"], adapter_state,
                                item["spawned_at"], now, now,
                            ),
                        )
                if (
                    old is not None and old["adapter_id"]
                    and old["adapter_id"] != adapter_id
                ):
                    con.execute(
                        "UPDATE terminal_adapter_instances "
                        "SET state='retiring',updated_at=? "
                        "WHERE id=? AND state IN ('reserved','active')",
                        (now, old["adapter_id"]),
                    )
                holder_id = item["holder_id"]
                if item["holder_kind"]:
                    exact_holder = con.execute(
                        "SELECT * FROM terminal_holder_instances "
                        "WHERE holder_kind=? AND holder_namespace=? AND holder_name=? "
                        "AND state IN ('reserved','active')",
                        (
                            item["holder_kind"], item["holder_namespace"],
                            item["holder_name"],
                        ),
                    ).fetchone()
                    if holder_id:
                        holder = con.execute(
                            "SELECT * FROM terminal_holder_instances WHERE id=?",
                            (holder_id,),
                        ).fetchone()
                        if exact_holder and str(exact_holder["id"]) != holder_id:
                            raise ConflictError(
                                "terminal holder process already has another owner"
                            )
                    else:
                        holder = exact_holder
                        holder_id = str(holder["id"]) if holder else (
                            "holder::" + str(uuid.uuid4())
                        )
                    holder_identity = (
                        item["kind"], item["card_id"], item["generation"],
                        item["holder_kind"],
                        item["holder_namespace"], item["holder_name"],
                    )
                    if holder:
                        existing_identity = (
                            holder["kind"], holder["card_id"], holder["generation"],
                            holder["holder_kind"],
                            holder["holder_namespace"], holder["holder_name"],
                        )
                        if existing_identity != holder_identity:
                            raise ConflictError("terminal holder identity changed")
                        if holder["state"] in ("stopped", "failed"):
                            raise ConflictError("terminal holder is already finished")
                        con.execute(
                            "UPDATE terminal_holder_instances SET identity_key=?,"
                            "session_id=?,state=?,spawned_at=?,updated_at=? "
                            "WHERE id=?",
                            (
                                item["identity_key"], item["session_id"],
                                (
                                    "active" if item["pid"] is not None
                                    else holder["state"]
                                ),
                                item["spawned_at"], now, holder_id,
                            ),
                        )
                    else:
                        con.execute(
                            "INSERT INTO terminal_holder_instances"
                            "(id,identity_key,route_key,kind,card_id,generation,session_id,"
                            "holder_kind,holder_namespace,holder_name,state,spawned_at,"
                            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                holder_id, item["identity_key"], item["route_key"],
                                item["kind"], item["card_id"], item["generation"],
                                item["session_id"], item["holder_kind"],
                                item["holder_namespace"], item["holder_name"],
                                "reserved" if item["pid"] is None else "active",
                                item["spawned_at"], now, now,
                            ),
                        )
                    item["holder_id"] = holder_id
                process_identity = (
                    item["route_key"], adapter_id, holder_id,
                    item["holder_kind"], item["holder_namespace"], item["holder_name"],
                    item["pid"], item["port"],
                )
                old_process_identity = (
                    old["route_key"], old["adapter_id"], old["holder_id"],
                    old["holder_kind"], old["holder_namespace"], old["holder_name"],
                    old["pid"], old["port"],
                ) if old else None
                revision = int(old["revision"]) if old else 1
                if old is not None and process_identity != old_process_identity:
                    revision += 1
                con.execute(
                    "INSERT INTO terminal_runtime"
                    "(identity_key,route_key,kind,adapter_id,holder_id,terminal_id,card_id,"
                    "generation,session_id,holder_kind,holder_namespace,holder_name,"
                    "agent,pid,port,spawned_at,"
                    "based,happy,new_card,input_started,interactive,adapter_status,"
                    "revision,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(identity_key) DO UPDATE SET "
                    "route_key=excluded.route_key,kind=excluded.kind,"
                    "adapter_id=excluded.adapter_id,holder_id=excluded.holder_id,"
                    "terminal_id=excluded.terminal_id,card_id=excluded.card_id,"
                    "generation=excluded.generation,session_id=excluded.session_id,"
                    "holder_kind=excluded.holder_kind,"
                    "holder_namespace=excluded.holder_namespace,"
                    "holder_name=excluded.holder_name,"
                    "agent=excluded.agent,pid=excluded.pid,port=excluded.port,"
                    "spawned_at=excluded.spawned_at,based=excluded.based,"
                    "happy=excluded.happy,new_card=excluded.new_card,"
                    "input_started=excluded.input_started,interactive=excluded.interactive,"
                    "adapter_status=excluded.adapter_status,revision=excluded.revision,"
                    "updated_at=excluded.updated_at",
                    (
                        identity, item["route_key"], item["kind"], adapter_id, holder_id,
                        item["terminal_id"],
                        item["card_id"], item["generation"], item["session_id"],
                        item["holder_kind"], item["holder_namespace"],
                        item["holder_name"], item["agent"],
                        item["pid"], item["port"], item["spawned_at"], item["based"],
                        item["happy"], item["new_card"], item["input_started"],
                        item["interactive"], item["adapter_status"], revision, now,
                    ),
                )
                row = con.execute(
                    "SELECT * FROM terminal_runtime WHERE identity_key=?", (identity,)
                ).fetchone()
                written[identity] = self._runtime_entry(row) or {}
            retained_adapter_ids = {
                item["adapter_id"] for item in normalized.values()
                if item["adapter_id"]
            }
            removed = [
                row for row in current.values()
                if row["adapter_id"] and row["adapter_id"] not in retained_adapter_ids
            ]
            for row in removed:
                if row["adapter_id"]:
                    con.execute(
                        "UPDATE terminal_adapter_instances "
                        "SET state='retiring',updated_at=? "
                        "WHERE id=? AND state IN ('reserved','active')",
                        (now, row["adapter_id"]),
                    )
            if normalized:
                marks = ",".join("?" for _ in normalized)
                con.execute(
                    f"DELETE FROM terminal_runtime WHERE identity_key NOT IN ({marks})",
                    tuple(normalized),
                )
            else:
                con.execute("DELETE FROM terminal_runtime")
        return written

    def reconcile_runtime(
        self,
        live_route_keys: set[str],
        *,
        live_holder_route_keys: set[str] | None = None,
    ) -> dict[str, int]:
        """Reconcile durable observed state with adapters recovered at startup.

        Process registries are crash-prone observations, never desired state.
        A server restart must therefore turn missing adapters into explicit
        ``disconnected`` terminals and must fail an unbound launch that can no
        longer produce a SessionStart.  Bound cards remain reopenable: losing
        their ttyd is not losing their conversation.
        """
        self.initialize()
        live = {str(value) for value in live_route_keys if value}
        live_holders = {
            str(value) for value in (
                live if live_holder_route_keys is None else live_holder_route_keys
            ) if value
        }
        changed_terminals = 0
        failed_attempts = 0
        with self.transaction() as con:
            for terminal in con.execute(
                    "SELECT * FROM terminal_instances WHERE transport_phase "
                    "NOT IN ('disconnected','failed')"):
                route = str(terminal["route_key"] or "")
                if route in live:
                    continue
                now = _now()
                con.execute(
                    "UPDATE terminal_instances SET holder_phase=?,"
                    "transport_phase='disconnected',heartbeat_at=?,updated_at=? WHERE id=?",
                    ("alive" if route in live_holders else "exited",
                     now, now, terminal["id"]),
                )
                self._event(
                    con, "TerminalDisconnected", card_id=terminal["card_id"],
                    attempt_id=terminal["attempt_id"], generation=terminal["generation"],
                    payload={"terminal_id": terminal["id"], "route_key": route,
                             "reason": "not_recovered_after_restart"},
                )
                changed_terminals += 1

            rows = con.execute(
                "SELECT a.*,c.current_session_id,c.current_attempt_id "
                "FROM launch_attempts a JOIN cards c ON c.id=a.card_id "
                "WHERE a.id=c.current_attempt_id AND a.phase NOT IN ('ready','failed','cancelled')"
            ).fetchall()
            for attempt in rows:
                if attempt["current_session_id"]:
                    # Session binding is the successful launch boundary even if
                    # a legacy phase write was lost during the crash.
                    now = _now()
                    con.execute(
                        "UPDATE launch_attempts SET phase='ready',phase_since=?,"
                        "error_code=NULL,error_detail=NULL,updated_at=? WHERE id=?",
                        (now, now, attempt["id"]),
                    )
                    self._event(
                        con, "LaunchReconciledReady", card_id=attempt["card_id"],
                        attempt_id=attempt["id"], generation=attempt["generation"],
                        payload={"reason": "session_already_bound"},
                    )
                    continue
                routes = {
                    str(row[0] or "") for row in con.execute(
                        "SELECT route_key FROM terminal_instances "
                        "WHERE card_id=? AND generation=?",
                        (attempt["card_id"], attempt["generation"]),
                    )
                }
                if routes & live_holders:
                    continue
                now = _now()
                con.execute(
                    "UPDATE launch_attempts SET phase='failed',phase_since=?,"
                    "error_code='runtime_lost_after_restart',"
                    "error_detail='launch adapter was not recovered',updated_at=? WHERE id=?",
                    (now, now, attempt["id"]),
                )
                self._event(
                    con, "LaunchFailed", card_id=attempt["card_id"],
                    attempt_id=attempt["id"], generation=attempt["generation"],
                    payload={"phase": "failed", "error_code": "runtime_lost_after_restart"},
                )
                failed_attempts += 1
        return {"disconnected_terminals": changed_terminals,
                "failed_attempts": failed_attempts}

    def _apply_workbench_locked(self, con: sqlite3.Connection, profile: str, action: str,
                                card_id: str | None, *, tab_ref: str | None = None,
                                expected_revision: int | None = None) -> dict[str, Any]:
        row = con.execute("SELECT * FROM workbench_state WHERE profile=?", (profile,)).fetchone()
        if not row:
            con.execute(
                "INSERT INTO workbench_state"
                "(profile,open_card_ids,active_card_id,open_tab_refs,active_tab_ref,"
                "reader_json,revision,updated_at) "
                "VALUES(?, '[]', NULL, '[]', NULL, '{}', 0, ?)",
                (profile, _now()),
            )
            row = con.execute("SELECT * FROM workbench_state WHERE profile=?", (profile,)).fetchone()
        revision = int(row["revision"])
        if expected_revision is not None and int(expected_revision) != revision:
            raise StaleRevisionError(f"expected revision {expected_revision}, current {revision}")
        opened = [x for x in _loads(row["open_tab_refs"], []) if isinstance(x, str)]
        active = row["active_tab_ref"]
        readers = _loads(row["reader_json"], {})
        if action in ("open", "activate"):
            target = tab_ref or card_id
            if not target:
                raise ValueError("card_id or tab_ref is required")
            if target in SYSTEM_TAB_REFS:
                pass
            elif not con.execute("SELECT 1 FROM cards WHERE id=?", (target,)).fetchone():
                raise KeyError(target)
            # Tab order is explicit user layout, not most-recently-used order.
            # Activating/reopening an existing tab must only change ``active``;
            # otherwise the next workbench reconciliation visibly moves every
            # clicked tab to the far right.
            if target not in opened:
                opened.append(target)
            active = target
        elif action == "close":
            target = tab_ref or card_id
            opened = [x for x in opened if x != target]
            if active == target:
                active = opened[-1] if opened else None
        elif action != "replace":
            raise ValueError(f"invalid workbench action: {action}")
        opened_cards = [ref for ref in opened if ref.startswith(CARD_PREFIX)]
        active_card = active if active in opened_cards else None
        new_revision = revision + 1
        con.execute(
            "UPDATE workbench_state SET open_card_ids=?,active_card_id=?,"
            "open_tab_refs=?,active_tab_ref=?,reader_json=?,revision=?,updated_at=? "
            "WHERE profile=?",
            (_json(opened_cards), active_card, _json(opened), active, _json(readers),
             new_revision, _now(), profile),
        )
        return {"profile": profile, "open_card_ids": opened_cards,
                "active_card_id": active_card, "open_tab_refs": opened,
                "active_tab_ref": active, "reader_by_card": readers,
                "revision": new_revision}

    def apply_workbench(self, action: str, card_id: str | None = None, *,
                        profile: str = "default",
                        expected_revision: int | None = None,
                        event_id: str | None = None) -> dict[str, Any]:
        self.initialize()
        with self.transaction() as con:
            if event_id and con.execute("SELECT 1 FROM events WHERE event_id=?", (event_id,)).fetchone():
                return self._workbench_row(con, profile)
            state = self._apply_workbench_locked(
                con, profile, action, card_id,
                expected_revision=expected_revision)
            event_type = {"open": "TabOpened", "activate": "TabActivated",
                          "close": "TabClosed"}.get(action, "WorkbenchChanged")
            self._event(con, event_type, card_id=card_id,
                        payload={"profile": profile, "revision": state["revision"]},
                        event_id=event_id)
            return state

    def apply_reader_intent(self, card_id: str, action: str, *,
                            resource_id: str | None = None,
                            mode: str | None = None,
                            ratio: float | None = None,
                            expected_revision: int | None = None,
                            event_id: str | None = None) -> dict[str, Any]:
        """Apply one causal Reader command without replacing another view's state."""
        if action not in {"open", "activate", "close", "mode", "ratio"}:
            raise ValueError(f"invalid reader action: {action}")
        self.initialize()
        with self.transaction() as con:
            if self._event_row(con, event_id):
                return self._workbench_row(con, "default")
            row = con.execute(
                "SELECT reader_json,revision FROM workbench_state "
                "WHERE profile='default'",
            ).fetchone()
            revision = int(row["revision"])
            if expected_revision is not None and int(expected_revision) != revision:
                raise StaleRevisionError(
                    f"expected revision {expected_revision}, current {revision}")
            if not con.execute("SELECT 1 FROM cards WHERE id=?", (card_id,)).fetchone():
                raise KeyError(card_id)
            readers = _loads(row["reader_json"], {})
            current = _reader_state(readers.get(card_id))
            if action in {"open", "activate"}:
                rid = str(resource_id or "").strip()
                if not rid:
                    raise ValueError("resource_id is required")
                if rid not in current["open"]:
                    current["open"].append(rid)
                current["active"] = rid
                if action == "open" and current["mode"] == "hidden":
                    current["mode"] = "split"
            elif action == "close":
                rid = str(resource_id or "").strip()
                if not rid:
                    raise ValueError("resource_id is required")
                at = current["open"].index(rid) if rid in current["open"] else 0
                current["open"] = [item for item in current["open"] if item != rid]
                if current["active"] == rid:
                    current["active"] = (
                        current["open"][max(0, at - 1)] if current["open"] else None
                    )
                if not current["active"]:
                    current["mode"] = "hidden"
            elif action == "mode":
                if mode not in READER_MODES:
                    raise ValueError(f"invalid reader mode: {mode}")
                current["mode"] = str(mode)
            else:
                try:
                    current["ratio"] = max(0.2, min(0.8, float(ratio)))
                except (TypeError, ValueError):
                    raise ValueError("ratio must be numeric") from None
            readers[card_id] = _reader_state(current)
            now = _now()
            new_revision = revision + 1
            con.execute(
                "UPDATE workbench_state SET reader_json=?,revision=?,updated_at=? "
                "WHERE profile='default'",
                (_json(readers), new_revision, now),
            )
            self._event(
                con, "ReaderChanged", card_id=card_id,
                payload={
                    "profile": "default", "revision": new_revision,
                    "action": action, "resource_id": resource_id,
                },
                event_id=event_id,
            )
            return self._workbench_row(con, "default")

    def resource_overrides(self, card_id: str) -> dict[str, dict[str, Any]]:
        self.initialize()
        with self.connection() as con:
            return {
                row["resource_id"]: {
                    "hidden": bool(row["hidden"]), "title": row["title"],
                    "pinned": bool(row["pinned"]),
                    "map_excluded": bool(row["map_excluded"]),
                    "revision": int(row["revision"]),
                }
                for row in con.execute(
                    "SELECT resource_id,hidden,title,pinned,map_excluded,revision "
                    "FROM resource_overrides WHERE card_id=?",
                    (card_id,),
                )
            }

    def set_resource_override(self, card_id: str, resource_id: str, *,
                              hidden: bool | None = None,
                              title: str | None = None,
                              pinned: bool | None = None,
                              map_excluded: bool | None = None,
                              expected_revision: int | None = None,
                              event_id: str | None = None) -> dict[str, Any]:
        resource_id = str(resource_id or "").strip()
        if not resource_id:
            raise ValueError("resource_id is required")
        self.initialize()
        with self.transaction() as con:
            if self._event_row(con, event_id):
                row = con.execute(
                    "SELECT * FROM resource_overrides "
                    "WHERE card_id=? AND resource_id=?",
                    (card_id, resource_id),
                ).fetchone()
                return dict(row) if row else {}
            if not con.execute("SELECT 1 FROM cards WHERE id=?", (card_id,)).fetchone():
                raise KeyError(card_id)
            row = con.execute(
                "SELECT * FROM resource_overrides "
                "WHERE card_id=? AND resource_id=?",
                (card_id, resource_id),
            ).fetchone()
            revision = int(row["revision"]) if row else 0
            if expected_revision is not None and int(expected_revision) != revision:
                raise StaleRevisionError(
                    f"expected revision {expected_revision}, current {revision}")
            values = {
                "hidden": int(bool(hidden)) if hidden is not None
                else int(row["hidden"]) if row else 0,
                "title": title if title is not None
                else row["title"] if row else None,
                "pinned": int(bool(pinned)) if pinned is not None
                else int(row["pinned"]) if row else 0,
                "map_excluded": int(bool(map_excluded))
                if map_excluded is not None
                else int(row["map_excluded"]) if row else 0,
            }
            now = _now()
            con.execute(
                "INSERT INTO resource_overrides"
                "(card_id,resource_id,hidden,title,pinned,map_excluded,revision,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(card_id,resource_id) DO UPDATE SET "
                "hidden=excluded.hidden,title=excluded.title,pinned=excluded.pinned,"
                "map_excluded=excluded.map_excluded,revision=excluded.revision,"
                "updated_at=excluded.updated_at",
                (card_id, resource_id, values["hidden"], values["title"],
                 values["pinned"], values["map_excluded"], revision + 1, now),
            )
            self._event(
                con, "ResourceOverrideChanged", card_id=card_id,
                payload={
                    "resource_id": resource_id, "hidden": bool(values["hidden"]),
                    "pinned": bool(values["pinned"]),
                    "map_excluded": bool(values["map_excluded"]),
                    "revision": revision + 1,
                },
                event_id=event_id,
            )
            return {
                "card_id": card_id, "resource_id": resource_id,
                **values, "revision": revision + 1, "updated_at": now,
            }

    def resource_dependency_overrides(self, card_id: str) -> list[dict[str, Any]]:
        """Return user-owned MR dependency choices for one root Card."""
        self.initialize()
        with self.connection() as con:
            return [dict(row) for row in con.execute(
                "SELECT card_id,dependent_resource_id,prerequisite_resource_id,"
                "decision,reason,revision,updated_at "
                "FROM resource_dependency_overrides WHERE card_id=? "
                "ORDER BY dependent_resource_id,prerequisite_resource_id",
                (card_id,),
            )]

    def set_resource_dependency_override(
            self, card_id: str, dependent_resource_id: str,
            prerequisite_resource_id: str, *, decision: str,
            reason: str | None = None, expected_revision: int | None = None,
            event_id: str | None = None) -> dict[str, Any]:
        """Confirm/reject one direct MR dependency with stale-write defense."""
        dependent_resource_id = str(dependent_resource_id or "").strip()
        prerequisite_resource_id = str(prerequisite_resource_id or "").strip()
        decision = str(decision or "").strip()
        if not dependent_resource_id or not prerequisite_resource_id:
            raise ValueError("dependent and prerequisite resource ids are required")
        if dependent_resource_id == prerequisite_resource_id:
            raise ValueError("a resource cannot depend on itself")
        if decision not in DEPENDENCY_OVERRIDE_DECISIONS:
            raise ValueError("invalid dependency decision")
        self.initialize()
        with self.transaction() as con:
            if self._event_row(con, event_id):
                row = con.execute(
                    "SELECT * FROM resource_dependency_overrides "
                    "WHERE card_id=? AND dependent_resource_id=? "
                    "AND prerequisite_resource_id=?",
                    (card_id, dependent_resource_id, prerequisite_resource_id),
                ).fetchone()
                return dict(row) if row else {}
            if not con.execute(
                    "SELECT 1 FROM cards WHERE id=?", (card_id,)).fetchone():
                raise KeyError(card_id)
            row = con.execute(
                "SELECT * FROM resource_dependency_overrides "
                "WHERE card_id=? AND dependent_resource_id=? "
                "AND prerequisite_resource_id=?",
                (card_id, dependent_resource_id, prerequisite_resource_id),
            ).fetchone()
            revision = int(row["revision"]) if row else 0
            if expected_revision is not None and int(expected_revision) != revision:
                raise StaleRevisionError(
                    f"expected revision {expected_revision}, current {revision}")
            now = _now()
            con.execute(
                "INSERT INTO resource_dependency_overrides"
                "(card_id,dependent_resource_id,prerequisite_resource_id,"
                "decision,reason,revision,updated_at) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(card_id,dependent_resource_id,prerequisite_resource_id) "
                "DO UPDATE SET decision=excluded.decision,reason=excluded.reason,"
                "revision=excluded.revision,updated_at=excluded.updated_at",
                (
                    card_id, dependent_resource_id, prerequisite_resource_id,
                    decision, str(reason or "")[:240] or None, revision + 1, now,
                ),
            )
            self._event(
                con, "ResourceDependencyOverrideChanged", card_id=card_id,
                payload={
                    "dependent_resource_id": dependent_resource_id,
                    "prerequisite_resource_id": prerequisite_resource_id,
                    "decision": decision, "revision": revision + 1,
                },
                event_id=event_id,
            )
            return {
                "card_id": card_id,
                "dependent_resource_id": dependent_resource_id,
                "prerequisite_resource_id": prerequisite_resource_id,
                "decision": decision, "reason": str(reason or "")[:240] or None,
                "revision": revision + 1, "updated_at": now,
            }

    def apply_system_tab(self, action: str, tab_ref: str, *,
                         profile: str = "default",
                         expected_revision: int | None = None,
                         event_id: str | None = None) -> dict[str, Any]:
        """Open/activate/close a durable non-card workbench tab."""
        if tab_ref not in SYSTEM_TAB_REFS:
            raise ValueError(f"invalid system tab: {tab_ref}")
        if action not in {"open", "activate", "close"}:
            raise ValueError(f"invalid system tab action: {action}")
        self.initialize()
        with self.transaction() as con:
            if event_id and con.execute(
                    "SELECT 1 FROM events WHERE event_id=?", (event_id,)).fetchone():
                return self._workbench_row(con, profile)
            state = self._apply_workbench_locked(
                con, profile, action, None, tab_ref=tab_ref,
                expected_revision=expected_revision)
            self._event(
                con, {
                    "open": "SystemTabOpened",
                    "activate": "SystemTabActivated",
                    "close": "SystemTabClosed",
                }[action],
                card_id=None,
                payload={"profile": profile, "revision": state["revision"],
                         "tab_ref": tab_ref},
                event_id=event_id,
            )
            return state

    def set_work_state(self, card_id: str, state: str, *,
                       snoozed_until: str | None = None,
                       close_workbench: bool | None = None,
                       profile: str = "default",
                       expected_generation: int | None = None,
                       event_id: str | None = None) -> dict[str, Any]:
        """Compatibility command adapter for the DD-059 WorkState reducer."""
        state = str(state or "").strip().lower()
        accepted = WORK_STATES | {
            "parked", "completed", "deleting", "deleted",
        }
        if state not in accepted:
            raise ValueError(f"invalid work state: {state}")
        self.initialize()
        card = self.card(card_id)
        if not card:
            raise KeyError(card_id)
        if card.get("deleted_at"):
            if state in {"deleting", "deleted"}:
                return card
            raise InvalidTransitionError(f"deleted Card {card_id} cannot transition")
        if state in {"deleting", "deleted"}:
            event_type = "CardDeleted"
        elif state in {"parked", "snoozed"}:
            event_type = "CardSnoozed"
        elif state in {"completed", "archived"}:
            event_type = "CardArchived"
        elif card["work_state"] == "snoozed":
            event_type = "CardContinued"
        elif card["work_state"] == "archived":
            event_type = "CardRestored"
        elif card.get("agent_activity") == "idle":
            event_type = "CardReactivated"
        else:
            # A repeated active command is an explicit re-focus, never idle.
            event_type = "CardReactivated"
        return self.apply_lifecycle(
            card_id, event_type,
            until=snoozed_until,
            expected_generation=expected_generation,
            event_id=event_id,
            close_workbench=close_workbench,
            profile=profile,
        )

    def replace_workbench(self, open_card_ids: list[str], active_card_id: str | None, *,
                          profile: str = "default", event_id: str | None = None) -> dict[str, Any]:
        """Shadow-import an already committed legacy tab set as one revision."""
        self.initialize()
        with self.transaction() as con:
            if event_id and con.execute("SELECT 1 FROM events WHERE event_id=?", (event_id,)).fetchone():
                return self._workbench_row(con, profile)
            known = {row[0] for row in con.execute("SELECT id FROM cards")}
            opened = list(dict.fromkeys(cid for cid in open_card_ids if cid in known))
            active = active_card_id if active_card_id in opened else (opened[-1] if opened else None)
            current = self._workbench_row(con, profile)
            if (current["open_card_ids"] == opened and current["active_card_id"] == active):
                return current
            tab_refs = _merge_card_tab_refs(current["open_tab_refs"], opened)
            system_refs = [ref for ref in tab_refs if ref in SYSTEM_TAB_REFS]
            active_ref = active
            if not active_ref and current["active_tab_ref"] in system_refs:
                active_ref = current["active_tab_ref"]
            if active_ref not in tab_refs:
                active_ref = tab_refs[-1] if tab_refs else None
            revision = int(current["revision"]) + 1
            con.execute(
                "UPDATE workbench_state SET open_card_ids=?,active_card_id=?,"
                "open_tab_refs=?,active_tab_ref=?,revision=?,updated_at=? WHERE profile=?",
                (_json(opened), active, _json(tab_refs), active_ref,
                 revision, _now(), profile),
            )
            self._event(con, "WorkbenchImported", card_id=active,
                        payload={"profile": profile, "revision": revision, "open": opened},
                        event_id=event_id)
            return {**current, "open_card_ids": opened, "active_card_id": active,
                    "open_tab_refs": tab_refs, "active_tab_ref": active_ref,
                    "revision": revision}

    def _workbench_row(self, con: sqlite3.Connection, profile: str) -> dict[str, Any]:
        row = con.execute("SELECT * FROM workbench_state WHERE profile=?", (profile,)).fetchone()
        if not row:
            return {"profile": profile, "open_card_ids": [], "active_card_id": None,
                    "open_tab_refs": [], "active_tab_ref": None,
                    "reader_by_card": {}, "project_layout": {}, "revision": 0}
        return {"profile": profile,
                "open_card_ids": _loads(row["open_card_ids"], []),
                "active_card_id": row["active_card_id"],
                "open_tab_refs": _loads(row["open_tab_refs"], []),
                "active_tab_ref": row["active_tab_ref"],
                "reader_by_card": _loads(row["reader_json"], {}),
                "project_layout": _loads(row["project_layout_json"], {}),
                "revision": int(row["revision"])}

    def workbench(self, profile: str = "default") -> dict[str, Any]:
        self.initialize()
        with self.connection() as con:
            return self._workbench_row(con, profile)

    def apply_project_layout(self, *, project_key: str | None = None,
                             tier: str | None = None,
                             main_order: list[str] | None = None,
                             side_order: list[str] | None = None,
                             reset: bool = False,
                             expected_revision: int | None = None,
                             event_id: str | None = None) -> dict[str, Any]:
        """Persist only explicit user layout intent; AI remains the fallback."""
        self.initialize()
        with self.transaction() as con:
            if self._event_row(con, event_id):
                return self._workbench_row(con, "default")
            row = con.execute(
                "SELECT project_layout_json,revision FROM workbench_state "
                "WHERE profile='default'"
            ).fetchone()
            revision = int(row["revision"])
            if expected_revision is not None and int(expected_revision) != revision:
                raise StaleRevisionError(
                    f"expected revision {expected_revision}, current {revision}")
            current_layout = _loads(row["project_layout_json"], {})
            # Project tier reset must not erase the independently edited
            # work-line structure which shares this revisioned layout stream.
            layout = ({"worklines": current_layout.get("worklines")}
                      if reset and current_layout.get("worklines") else
                      ({} if reset else current_layout))
            if not reset:
                key = str(project_key or "").strip()
                if key:
                    if tier not in {"main", "side"}:
                        raise ValueError("tier must be main or side")
                    tiers = dict(layout.get("tiers") or {})
                    tiers[key] = tier
                    layout["tiers"] = tiers
                elif main_order is None and side_order is None:
                    raise ValueError("project move or tier order is required")
                for name, values in (("main", main_order), ("side", side_order)):
                    if values is not None:
                        clean = [str(value) for value in values if str(value).strip()]
                        if len(clean) != len(set(clean)):
                            raise ValueError(f"{name}_order contains duplicates")
                        layout.setdefault("orders", {})[name] = clean
            new_revision = revision + 1
            con.execute(
                "UPDATE workbench_state SET project_layout_json=?,revision=?,"
                "updated_at=? WHERE profile='default'",
                (_json(layout), new_revision, _now()),
            )
            self._event(
                con, "ProjectLayoutChanged", card_id=None,
                payload={"revision": new_revision, "reset": bool(reset),
                         "project_key": project_key, "tier": tier},
                event_id=event_id,
            )
            return self._workbench_row(con, "default")

    @staticmethod
    def _workline_layout_row(con: sqlite3.Connection,
                             profile: str = "default") -> dict[str, Any]:
        row = con.execute(
            "SELECT project_layout_json,revision FROM workbench_state WHERE profile=?",
            (profile,),
        ).fetchone()
        if not row:
            return {"profile": profile, "structure": {}, "revision": 0}
        layout = _loads(row["project_layout_json"], {})
        return {
            "profile": profile,
            "structure": layout.get("worklines") or {},
            "revision": int(row["revision"]),
        }

    def workline_layout(self, profile: str = "default") -> dict[str, Any]:
        self.initialize()
        with self.connection() as con:
            return self._workline_layout_row(con, profile)

    def apply_workline_layout_intent(self, intent: dict[str, Any], *,
                                     seed_snapshot: dict | None = None,
                                     profile: str = "default",
                                     expected_revision: int | None = None,
                                     event_id: str | None = None) -> dict[str, Any]:
        """Commit one ordered grouping command against the current revision.

        The first command materializes the last validated AI snapshot in the
        same transaction. Reads never seed or mutate this command stream.
        """
        self.initialize()
        with self.transaction() as con:
            if self._event_row(con, event_id):
                return self._workline_layout_row(con, profile)
            current = self._workline_layout_row(con, profile)
            revision = int(current["revision"])
            if expected_revision is not None and int(expected_revision) != revision:
                raise StaleRevisionError(
                    f"expected revision {expected_revision}, current {revision}")
            structure = current["structure"]
            if not (structure or {}).get("projects"):
                structure = _workline_layout.seed_from_snapshot(seed_snapshot)
            command = dict(intent or {})
            existing_group_ids = {
                str(group.get("id") or "")
                for project in (structure.get("projects") or {}).values()
                for group in (project.get("groups") or [])
            }
            if (command.get("action") == "move_family"
                    and command.get("target_family_id")
                    and not command.get("new_group_id")):
                command["new_group_id"] = "workline::" + str(uuid.uuid4())
            if (command.get("action") == "move_family"
                    and command.get("target_family_id")
                    and command.get("request_ai_name")
                    and not command.get("naming_token")):
                command["naming_token"] = "workline-name::" + str(uuid.uuid4())
                command.setdefault("new_group_title", "新工作线")
            updated = _workline_layout.apply_intent(structure, command)
            created_group_ids = [
                str(group.get("id") or "")
                for project in (updated.get("projects") or {}).values()
                for group in (project.get("groups") or [])
                if str(group.get("id") or "") not in existing_group_ids
            ]
            created_group_id = created_group_ids[0] if created_group_ids else None
            new_revision = revision + 1
            row = con.execute(
                "SELECT project_layout_json FROM workbench_state WHERE profile=?",
                (profile,),
            ).fetchone()
            layout = _loads(row["project_layout_json"], {}) if row else {}
            layout["worklines"] = updated
            con.execute(
                "UPDATE workbench_state SET project_layout_json=?,revision=?,updated_at=? "
                "WHERE profile=?",
                (_json(layout), new_revision, _now(), profile),
            )
            self._event(
                con, "WorklineLayoutChanged", card_id=None,
                payload={
                    "profile": profile, "revision": new_revision,
                    "action": command.get("action"),
                    "project_key": command.get("project_key"),
                    "family_id": command.get("family_id"),
                    "group_id": (created_group_id or command.get("group_id")
                                 or command.get("target_group_id")),
                },
                event_id=event_id,
            )
            return {"profile": profile, "structure": updated,
                    "revision": new_revision,
                    "created_group_id": created_group_id,
                    "naming_token": (command.get("naming_token")
                                     if created_group_id else None)}

    def workbench_terminal_projection(self, profile: str = "default") -> dict[str, Any]:
        """Return the workbench plus the minimal terminal route per Card.

        The compatibility terminal-tabs endpoint is a hot read path.  It needs
        only the current bound Session id, or the current launch token while a
        conversation is still binding; loading every Card's attempts,
        terminals, attention and events through ``public_state`` is both
        unnecessary and noticeably expensive.
        """
        self.initialize()
        with self.connection() as con:
            workbench = self._workbench_row(con, profile)
            card_ids = list(dict.fromkeys(
                ref for ref in workbench["open_tab_refs"]
                if ref not in SYSTEM_TAB_REFS
            ))
            identities: dict[str, str] = {}
            cards: dict[str, dict[str, Any]] = {}
            if card_ids:
                placeholders = ",".join("?" for _ in card_ids)
                for row in con.execute(
                    "SELECT c.id,c.name,c.agent,c.parent_id,c.current_session_id,"
                    "a.token,p.current_session_id AS parent_session_id,"
                    "pa.token AS parent_token,"
                    "(SELECT s.sid FROM sessions s WHERE s.card_id=c.id "
                    " ORDER BY s.ordinal,s.sid LIMIT 1) AS origin_session_id "
                    "FROM cards c LEFT JOIN launch_attempts a "
                    "ON a.id=c.current_attempt_id "
                    "LEFT JOIN cards p ON p.id=c.parent_id "
                    "LEFT JOIN launch_attempts pa ON pa.id=p.current_attempt_id "
                    f"WHERE c.id IN ({placeholders})",
                    card_ids,
                ):
                    identity = row["current_session_id"] or row["token"]
                    if identity:
                        identities[row["id"]] = str(identity)
                        cards[row["id"]] = {
                            "card_id": str(row["id"]),
                            "name": str(row["name"] or ""),
                            "agent": str(row["agent"] or ""),
                            "parent_card_id": str(row["parent_id"] or ""),
                            "parent_identity": str(
                                row["parent_session_id"] or row["parent_token"] or ""
                            ),
                            # Dashboard summaries keep the physical transcript
                            # identity while a resumed Codex runtime can report
                            # a newer process-scoped SessionStart id.  Project
                            # both so the work surface can join the stable Card
                            # back to its derived dashboard row.
                            "origin_identity": str(
                                row["origin_session_id"] or ""
                            ),
                        }
            return {
                "workbench": workbench,
                "identities": identities,
                "cards": cards,
            }

    def resolve_card_id(self, identity: str) -> str | None:
        """Resolve an opaque card id, Session id, or launch token.

        This is the only compatibility seam legacy sid/token callers need. New
        callers should keep the returned card id and never infer one from a sid.
        """
        identity = str(identity or "")
        if not identity:
            return None
        self.initialize()
        with self.connection() as con:
            # A legacy projection may have materialized ``card::<sid>`` after
            # the Session had already been bound to a stable Card. Session
            # ownership is authoritative: do not let the exact-but-shadow Card
            # row win merely because a caller passes the old mechanical id.
            if identity.startswith(CARD_PREFIX):
                row = con.execute(
                    "SELECT card_id FROM sessions WHERE sid=?",
                    (identity[len(CARD_PREFIX):],),
                ).fetchone()
                if row:
                    return row["card_id"]
            if con.execute("SELECT 1 FROM cards WHERE id=?", (identity,)).fetchone():
                return identity
            row = con.execute("SELECT card_id FROM sessions WHERE sid=?", (identity,)).fetchone()
            if row:
                return row["card_id"]
            row = con.execute(
                "SELECT card_id FROM launch_attempts WHERE token=?", (identity,)
            ).fetchone()
            return row["card_id"] if row else None

    @staticmethod
    def _shadow_card_rows(con: sqlite3.Connection) -> list[sqlite3.Row]:
        """Legacy ``card::<sid>`` rows shadowed by the Session's real owner."""
        return con.execute(
            "SELECT s.sid,s.card_id AS canonical_card_id,"
            "shadow.id AS shadow_card_id,shadow.name AS shadow_name,"
            "shadow.cwd AS shadow_cwd,shadow.parent_id AS shadow_parent_id,"
            "shadow.worktree AS shadow_worktree,"
            "shadow.current_session_id AS shadow_current_session_id,"
            "shadow.current_attempt_id AS shadow_current_attempt_id,"
            "shadow.generation AS shadow_generation,"
            "shadow.legacy_token AS shadow_legacy_token "
            "FROM sessions s JOIN cards shadow ON shadow.id=? || s.sid "
            "WHERE s.card_id != shadow.id ORDER BY s.started_at,s.sid",
            (CARD_PREFIX,),
        ).fetchall()

    def repair_shadow_cards(self) -> dict[str, Any]:
        """Remove provably empty legacy ``card::<sid>`` identity shadows.

        This is an explicit offline maintenance operation. It refuses to move
        lifecycle/runtime/user state: a shadow with any dependent reference is
        reported as blocked for manual reconciliation instead.
        """
        self.initialize()
        repaired: list[dict[str, str]] = []
        blocked: list[dict[str, Any]] = []
        reference_tables = (
            "launch_attempts", "sessions", "terminal_instances",
            "terminal_runtime", "terminal_adapter_instances",
            "terminal_holder_instances", "attention",
            "resource_overrides", "resource_dependency_overrides", "events",
        )
        with self.transaction() as con:
            for row in self._shadow_card_rows(con):
                shadow = str(row["shadow_card_id"])
                canonical = str(row["canonical_card_id"])
                blockers: dict[str, int | list[str]] = {}
                for table in reference_tables:
                    count = int(con.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE card_id=?",
                        (shadow,),
                    ).fetchone()[0])
                    if count:
                        blockers[table] = count
                children = int(con.execute(
                    "SELECT COUNT(*) FROM cards WHERE parent_id=?", (shadow,)
                ).fetchone()[0])
                if children:
                    blockers["children"] = children
                state_fields = [
                    field for field in (
                        "shadow_current_session_id", "shadow_current_attempt_id",
                        "shadow_legacy_token",
                    ) if row[field]
                ]
                if int(row["shadow_generation"] or 0):
                    state_fields.append("shadow_generation")
                if state_fields:
                    blockers["card_state"] = state_fields
                profiles = []
                for workbench in con.execute(
                    "SELECT profile,open_card_ids,active_card_id,open_tab_refs,"
                    "active_tab_ref,reader_json FROM workbench_state"
                ):
                    opened = set(_loads(workbench["open_card_ids"], []))
                    tabs = set(_loads(workbench["open_tab_refs"], []))
                    readers = _loads(workbench["reader_json"], {})
                    if (shadow in opened or shadow in tabs
                            or workbench["active_card_id"] == shadow
                            or workbench["active_tab_ref"] == shadow
                            or shadow in readers):
                        profiles.append(str(workbench["profile"]))
                if profiles:
                    blockers["workbench_profiles"] = profiles
                if blockers:
                    blocked.append({
                        "sid": str(row["sid"]),
                        "canonical_card_id": canonical,
                        "shadow_card_id": shadow,
                        "blockers": blockers,
                    })
                    continue
                con.execute(
                    "UPDATE cards SET "
                    "name=CASE WHEN name='' THEN ? ELSE name END,"
                    "cwd=CASE WHEN cwd='' THEN ? ELSE cwd END,"
                    "parent_id=COALESCE(parent_id,?),"
                    "worktree=COALESCE(worktree,?),updated_at=? WHERE id=?",
                    (
                        row["shadow_name"] or "", row["shadow_cwd"] or "",
                        row["shadow_parent_id"], row["shadow_worktree"], _now(),
                        canonical,
                    ),
                )
                con.execute("DELETE FROM cards WHERE id=?", (shadow,))
                self._event(
                    con, "ShadowCardRemoved", card_id=canonical,
                    payload={"sid": row["sid"], "shadow_card_id": shadow},
                )
                repaired.append({
                    "sid": str(row["sid"]),
                    "canonical_card_id": canonical,
                    "shadow_card_id": shadow,
                })
        return {"ok": not blocked, "repaired": repaired, "blocked": blocked}

    def cards(self, *, include_deleted: bool = False) -> list[dict[str, Any]]:
        """Return the small control-plane projection, not transcript content."""
        self.initialize()
        where = "" if include_deleted else "WHERE c.deleted_at IS NULL"
        from _card_activity import forks_by_card, project
        with self.connection() as con:
            con.execute("BEGIN")
            rows = [dict(row) for row in con.execute(
                "SELECT c.*,a.phase AS attempt_phase,a.phase_since,a.error_code,a.error_detail,"
                "n.phase AS attention_phase,n.reason AS attention_reason,"
                "n.unread,n.phase_since AS attention_since,"
                "(SELECT s.sid FROM sessions s WHERE s.card_id=c.id "
                " ORDER BY s.ordinal,s.sid LIMIT 1) AS origin_session_id "
                "FROM cards c LEFT JOIN launch_attempts a ON a.id=c.current_attempt_id "
                "LEFT JOIN attention n ON n.card_id=c.id " + where +
                " ORDER BY c.updated_at DESC,c.id"
            )]
            forks = forks_by_card(con, [row["id"] for row in rows])
            for row in rows:
                row.update(project(row, forks[row["id"]]))
        by_parent: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            if row.get("parent_id"):
                by_parent.setdefault(str(row["parent_id"]), []).append(row)

        def family_counts(card_id: str, trail: set[str] | None = None) -> dict[str, int]:
            counts = {
                "total": 0, "idle": 0, "running": 0,
                "needs_user": 0, "done_unread": 0,
                "snoozed": 0, "archived": 0,
            }
            trail = set(trail or ()) | {card_id}
            for child in by_parent.get(card_id, []):
                child_id = str(child["id"])
                if child_id in trail:
                    continue
                counts["total"] += 1
                key = (str(child.get("agent_activity") or "")
                       if child.get("work_state") == "active"
                       else str(child.get("work_state") or ""))
                if key in counts:
                    counts[key] += 1
                nested = family_counts(child_id, trail)
                for name, value in nested.items():
                    counts[name] += value
            return counts

        for row in rows:
            row["family_attention"] = family_counts(str(row["id"]))
        return rows

    def events(self, card_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        self.initialize()
        limit = max(1, min(int(limit), 200))
        with self.connection() as con:
            out = []
            for row in con.execute(
                    "SELECT * FROM events WHERE card_id=? ORDER BY seq DESC LIMIT ?",
                    (card_id, limit)):
                item = dict(row)
                item["payload"] = _loads(item.pop("payload_json", "{}"), {})
                out.append(item)
            return out

    def public_state(self, card_id: str) -> dict[str, Any] | None:
        """One inspectable state document used by OpenCard and diagnostics."""
        card = self.card(card_id)
        if not card:
            return None
        attempt = next((row for row in reversed(card["attempts"])
                        if row["id"] == card.get("current_attempt_id")), None)
        terminal = next((row for row in reversed(card["terminals"])
                         if int(row["generation"]) == int(card["generation"])), None)
        if card.get("current_conversation_id"):
            conversation = "bound"
        elif attempt and attempt["phase"] not in ("failed", "cancelled"):
            conversation = "binding"
        elif attempt and attempt["phase"] == "failed":
            conversation = "unbound"
        else:
            conversation = "unbound"
        return {
            "card": card,
            "attempt": attempt,
            "terminal": terminal,
            "conversation_phase": conversation,
            "attention_phase": card.get("agent_activity"),
            "events": self.events(card_id),
        }

    def card(self, card_id: str) -> dict[str, Any] | None:
        self.initialize()
        with self.connection() as con:
            card = self._row(con.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone())
            if not card:
                return None
            card["sessions"] = [dict(x) for x in con.execute(
                "SELECT * FROM sessions WHERE card_id=? ORDER BY ordinal", (card_id,))]
            card["conversations"] = [dict(x) for x in con.execute(
                "SELECT * FROM conversations WHERE card_id=? ORDER BY created_at,id",
                (card_id,))]
            card["runtimes"] = [dict(x) for x in con.execute(
                "SELECT * FROM runtimes WHERE card_id=? ORDER BY started_at,id",
                (card_id,))]
            card["turns"] = [dict(x) for x in con.execute(
                "SELECT * FROM turns WHERE card_id=? ORDER BY started_at,id",
                (card_id,))]
            card["attempts"] = [dict(x) for x in con.execute(
                "SELECT * FROM launch_attempts WHERE card_id=? ORDER BY generation", (card_id,))]
            card["terminals"] = [dict(x) for x in con.execute(
                "SELECT * FROM terminal_instances WHERE card_id=? ORDER BY created_at", (card_id,))]
            card["holders"] = [dict(x) for x in con.execute(
                "SELECT * FROM terminal_holder_instances WHERE card_id=? "
                "ORDER BY created_at,id", (card_id,))]
            card["attention"] = self._row(con.execute(
                "SELECT * FROM attention WHERE card_id=?", (card_id,)).fetchone())
            return card

    def card_for_sid(self, sid: str) -> str | None:
        self.initialize()
        with self.connection() as con:
            row = con.execute("SELECT card_id FROM sessions WHERE sid=?", (sid,)).fetchone()
            return row["card_id"] if row else None

    def marked_reply_source(self, card_id: str, conversation_id: str | None = None) -> dict[str, Any] | None:
        """Resolve only a live Card's persisted Conversation transcript."""
        self.initialize()
        with self.connection() as con:
            row = con.execute(
                "SELECT v.id AS conversation_id,v.agent,v.transcript_path "
                "FROM cards c JOIN conversations v ON v.id=COALESCE(?,c.current_conversation_id) "
                "AND v.card_id=c.id WHERE c.id=? AND c.deleted_at IS NULL",
                (conversation_id, card_id),
            ).fetchone()
            return dict(row) if row else None

    def marked_replies(self, card_id: str) -> list[dict[str, Any]]:
        self.initialize()
        with self.connection() as con:
            return [dict(row) for row in con.execute(
                "SELECT m.id,m.card_id,m.conversation_id,m.source_index,m.text,"
                "m.question_preview,m.terminal_render_json,m.created_at "
                "FROM marked_replies m JOIN cards c ON c.id=m.card_id "
                "WHERE m.card_id=? AND c.deleted_at IS NULL "
                "ORDER BY m.created_at DESC,m.id DESC", (card_id,))]

    def marked_reply_question(self, card_id: str, reply_id: str) -> dict[str, Any] | None:
        """Read a saved question only when its owning Card asks to expand it."""
        self.initialize()
        with self.connection() as con:
            row = con.execute(
                "SELECT m.id,m.conversation_id,m.source_index,m.question_text "
                "FROM marked_replies m JOIN cards c ON c.id=m.card_id "
                "WHERE m.card_id=? AND m.id=? AND c.deleted_at IS NULL",
                (card_id, reply_id),
            ).fetchone()
            return dict(row) if row else None

    def save_marked_reply(self, card_id: str, conversation_id: str,
                          source_index: int, text: str,
                          terminal_render_json: str | None = None,
                          question_preview: str = "",
                          question_text: str | None = None) -> dict[str, Any] | None:
        self.initialize()
        with self.transaction() as con:
            owner = con.execute(
                "SELECT 1 FROM conversations v JOIN cards c ON c.id=v.card_id "
                "WHERE c.id=? AND v.id=? AND c.deleted_at IS NULL",
                (card_id, conversation_id),
            ).fetchone()
            if not owner:
                return None
            reply_id = "reply::" + str(uuid.uuid4())
            con.execute(
                "INSERT OR IGNORE INTO marked_replies "
                "(id,card_id,conversation_id,source_index,text,question_preview,question_text,terminal_render_json,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (reply_id, card_id, conversation_id, source_index, text,
                 question_preview[:180], question_text, terminal_render_json, _now()),
            )
            if question_text is not None:
                con.execute(
                    "UPDATE marked_replies SET question_text=? "
                    "WHERE card_id=? AND conversation_id=? AND source_index=? "
                    "AND question_text IS NULL",
                    (question_text, card_id, conversation_id, source_index),
                )
            if question_preview:
                con.execute(
                    "UPDATE marked_replies SET question_preview=? "
                    "WHERE card_id=? AND conversation_id=? AND source_index=? "
                    "AND (question_preview IS NULL OR question_preview='')",
                    (question_preview[:180], card_id, conversation_id, source_index),
                )
            if terminal_render_json:
                con.execute(
                    "UPDATE marked_replies SET terminal_render_json=? "
                    "WHERE card_id=? AND conversation_id=? AND source_index=? "
                    "AND terminal_render_json IS NULL",
                    (terminal_render_json, card_id, conversation_id, source_index),
                )
            row = con.execute(
                "SELECT * FROM marked_replies WHERE card_id=? AND conversation_id=? "
                "AND source_index=?", (card_id, conversation_id, source_index),
            ).fetchone()
            return dict(row) if row else None

    def remove_marked_reply(self, card_id: str, reply_id: str) -> bool:
        self.initialize()
        with self.transaction() as con:
            row = con.execute(
                "SELECT 1 FROM cards WHERE id=? AND deleted_at IS NULL",
                (card_id,),
            ).fetchone()
            if not row:
                return False
            return con.execute(
                "DELETE FROM marked_replies WHERE id=? AND card_id=?",
                (reply_id, card_id),
            ).rowcount > 0

    def card_session_ids(self, identity: str) -> tuple[str, list[str]] | None:
        """Resolve a Card/Session alias and return only its ordered Session ids.

        Generated-file polling is a hot presentation read.  It must join the
        Card's extracted per-Session evidence, but it does not need attempts,
        Runtimes, Turns, terminals or Attention from :meth:`card`.
        """
        card_id = self.resolve_card_id(identity)
        if not card_id:
            return None
        with self.connection() as con:
            exists = con.execute(
                "SELECT 1 FROM cards WHERE id=? AND deleted_at IS NULL", (card_id,),
            ).fetchone()
            if not exists:
                return None
            rows = con.execute(
                "SELECT sid FROM sessions WHERE card_id=? ORDER BY ordinal,sid",
                (card_id,),
            ).fetchall()
        return card_id, [str(row["sid"]) for row in rows]

    def session_card_map(self) -> dict[str, str]:
        """Return every Session alias mapped to its stable Card identity."""
        self.initialize()
        with self.connection() as con:
            return {
                str(row["sid"]): str(row["card_id"])
                for row in con.execute("SELECT sid,card_id FROM sessions")
            }

    def deleted_card_aliases(self) -> set[str]:
        """Return every compatibility identity owned by a deleted Card.

        Read models use this small projection to suppress stale derived rows
        without loading deleted Cards into the live family-count projection.
        """
        self.initialize()
        aliases: set[str] = set()
        with self.connection() as con:
            rows = con.execute(
                "SELECT c.id,c.current_session_id,c.legacy_token,s.sid "
                "FROM cards c LEFT JOIN sessions s ON s.card_id=c.id "
                "WHERE c.deleted_at IS NOT NULL"
            ).fetchall()
        for row in rows:
            card_id = str(row["id"] or "")
            current_sid = str(row["current_session_id"] or "")
            token = str(row["legacy_token"] or "")
            sid = str(row["sid"] or "")
            if card_id:
                aliases.add(card_id)
            if token:
                aliases.update({token, f"pending::{token}"})
            for session_id in (current_sid, sid):
                if session_id:
                    aliases.update({session_id, f"card::{session_id}"})
        return aliases

    def session_transcript_candidates(self, sid: str) -> list[dict[str, Any]]:
        """Resolve one SID to the ordered transcript aliases of its Card.

        Codex may expose a new runtime SID while continuing to append the
        original rollout file after a resume/compact boundary.  Those sources
        may use sibling Session aliases as a bounded fallback.  A ``clear`` is
        a fresh context, so it must remain exact-only until its own transcript
        exists; borrowing the previous Session's unfinished task would leak old
        runtime state into the cleared work surface.
        """
        self.initialize()
        with self.connection() as con:
            return [dict(row) for row in con.execute(
                "SELECT candidate.sid,candidate.agent,candidate.transcript_path,"
                "candidate.ordinal,requested.source AS requested_source "
                "FROM sessions requested "
                "JOIN sessions candidate ON candidate.card_id=requested.card_id "
                "WHERE requested.sid=? AND (candidate.sid=requested.sid "
                "OR requested.source IN ('resume','compact') "
                "OR (requested.source='startup' AND requested.ordinal>1)) "
                "ORDER BY CASE WHEN candidate.sid=requested.sid THEN 0 ELSE 1 END,"
                "candidate.ordinal DESC,candidate.sid",
                (sid,),
            )]

    def current_session_ids_for_identities(self,
                                           identities: Iterable[str]) -> list[str]:
        """Project current Session ids for rendered Card/session aliases."""
        wanted = list(dict.fromkeys(str(value) for value in identities if value))
        if not wanted:
            return []
        self.initialize()
        placeholders = ",".join("?" for _ in wanted)
        with self.connection() as con:
            rows = con.execute(
                "SELECT DISTINCT c.current_session_id FROM cards c "
                "LEFT JOIN sessions s ON s.card_id=c.id "
                f"WHERE c.id IN ({placeholders}) OR s.sid IN ({placeholders})",
                wanted + wanted,
            ).fetchall()
        return [str(row["current_session_id"]) for row in rows
                if row["current_session_id"]]

    def card_for_token(self, token: str) -> str | None:
        self.initialize()
        with self.connection() as con:
            row = con.execute("SELECT card_id FROM launch_attempts WHERE token=?", (token,)).fetchone()
            return row["card_id"] if row else None

    def snapshot(self) -> dict[str, Any]:
        self.initialize()
        with self.connection() as con:
            tables = ("cards", "sessions", "conversations", "conversation_aliases",
                      "runtimes", "turns", "cleanup_jobs",
                      "launch_attempts", "terminal_instances",
                      "terminal_runtime", "terminal_adapter_instances",
                      "terminal_holder_instances",
                      "fork_sessions", "fork_aliases", "attention", "system_tab_activity", "resource_overrides",
                      "resource_dependency_overrides", "events")
            counts = {name: int(con.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
                      for name in tables}
            return {"schema_version": int(con.execute("PRAGMA user_version").fetchone()[0]),
                    "counts": counts, "workbench": self._workbench_row(con, "default")}

    def audit(self) -> dict[str, Any]:
        self.initialize()
        errors: list[dict[str, Any]] = []
        with self.connection() as con:
            fk = [dict(x) for x in con.execute("PRAGMA foreign_key_check")]
            for row in fk:
                errors.append({"code": "foreign_key", **row})
            for row in con.execute(
                "SELECT c.id,c.current_session_id FROM cards c LEFT JOIN sessions s "
                "ON s.sid=c.current_session_id WHERE c.current_session_id IS NOT NULL AND s.sid IS NULL"):
                errors.append({"code": "missing_current_session", **dict(row)})
            for row in con.execute(
                "SELECT c.id,c.current_attempt_id FROM cards c LEFT JOIN launch_attempts a "
                "ON a.id=c.current_attempt_id WHERE c.current_attempt_id IS NOT NULL AND a.id IS NULL"):
                errors.append({"code": "missing_current_attempt", **dict(row)})
            for row in con.execute(
                "SELECT c.id,c.generation,a.generation AS attempt_generation FROM cards c "
                "JOIN launch_attempts a ON a.id=c.current_attempt_id "
                "WHERE c.generation != a.generation"):
                errors.append({"code": "generation_mismatch", **dict(row)})
            for row in con.execute(
                "SELECT c.id,c.current_conversation_id FROM cards c "
                "LEFT JOIN conversations v ON v.id=c.current_conversation_id "
                "WHERE c.current_conversation_id IS NOT NULL AND "
                "(v.id IS NULL OR v.card_id!=c.id)"
            ):
                errors.append({"code": "invalid_current_conversation", **dict(row)})
            for row in con.execute(
                "SELECT id,work_state,agent_activity FROM cards WHERE "
                "(deleted_at IS NOT NULL AND agent_activity IS NOT NULL) OR "
                "(deleted_at IS NULL AND work_state='active' AND agent_activity IS NULL) OR "
                "(deleted_at IS NULL AND work_state IN ('snoozed','archived') "
                "AND agent_activity IS NOT NULL) OR "
                "work_state NOT IN ('active','snoozed','archived') OR "
                "(agent_activity IS NOT NULL AND agent_activity NOT IN "
                "('idle','running','needs_user','done_unread'))"
            ):
                errors.append({"code": "invalid_card_state_sum_type", **dict(row)})
            for row in con.execute(
                "SELECT c.id,c.activity_runtime_id,c.activity_turn_id "
                "FROM cards c LEFT JOIN runtimes r ON r.id=c.activity_runtime_id "
                "LEFT JOIN turns t ON t.id=c.activity_turn_id "
                "WHERE (c.activity_runtime_id IS NOT NULL AND "
                "(r.id IS NULL OR r.card_id!=c.id)) OR "
                "(c.activity_turn_id IS NOT NULL AND "
                "(t.id IS NULL OR t.card_id!=c.id))"
            ):
                errors.append({"code": "invalid_activity_pointer", **dict(row)})
            for row in con.execute(
                "SELECT r.identity_key,r.card_id,r.generation,"
                "c.generation AS card_generation FROM terminal_runtime r "
                "LEFT JOIN cards c ON c.id=r.card_id "
                "WHERE r.kind='card' AND "
                "(c.id IS NULL OR r.generation != c.generation)"
            ):
                errors.append({"code": "terminal_runtime_generation", **dict(row)})
            for row in con.execute(
                "SELECT identity_key,kind,card_id FROM terminal_runtime "
                "WHERE (kind IN ('card','fork') AND card_id IS NULL) "
                "OR (kind='chat' AND card_id IS NOT NULL)"
            ):
                errors.append({"code": "terminal_runtime_owner", **dict(row)})
            for row in con.execute(
                "SELECT r.identity_key,r.adapter_id,a.state,a.identity_key AS adapter_owner,"
                "a.route_key AS adapter_route FROM terminal_runtime r "
                "LEFT JOIN terminal_adapter_instances a ON a.id=r.adapter_id "
                "WHERE r.adapter_id IS NOT NULL AND (a.id IS NULL "
                "OR a.identity_key != r.identity_key OR a.route_key != r.route_key "
                "OR a.state NOT IN ('reserved','active'))"
            ):
                errors.append({"code": "terminal_adapter_projection", **dict(row)})
            for row in con.execute(
                "SELECT r.identity_key,r.holder_id,r.holder_kind,r.holder_namespace,"
                "r.holder_name,h.state,h.identity_key AS holder_owner,"
                "h.route_key AS holder_route FROM terminal_runtime r "
                "LEFT JOIN terminal_holder_instances h ON h.id=r.holder_id "
                "WHERE (r.holder_kind IS NOT NULL AND r.holder_id IS NULL) "
                "OR (r.holder_id IS NOT NULL AND (h.id IS NULL "
                "OR h.identity_key != r.identity_key "
                "OR h.holder_kind != r.holder_kind "
                "OR h.holder_namespace != COALESCE(r.holder_namespace,'') "
                "OR h.holder_name != r.holder_name "
                "OR h.state NOT IN ('reserved','active')))"
            ):
                errors.append({"code": "terminal_holder_projection", **dict(row)})
            for row in self._shadow_card_rows(con):
                errors.append({
                    "code": "duplicate_session_card",
                    "sid": row["sid"],
                    "canonical_card_id": row["canonical_card_id"],
                    "shadow_card_id": row["shadow_card_id"],
                })
            for row in con.execute(
                "SELECT r.card_id,r.identity_key,r.route_key,r.holder_name "
                "FROM terminal_runtime r JOIN cards c ON c.id=r.card_id "
                "WHERE c.deleted_at IS NOT NULL"
            ):
                errors.append({
                    "code": "deleted_card_runtime",
                    **dict(row),
                })
            for row in con.execute(
                "SELECT h.card_id,h.id AS holder_id,h.holder_kind,"
                "h.holder_namespace,h.holder_name,h.state "
                "FROM terminal_holder_instances h "
                "JOIN cards c ON c.id=h.card_id "
                "WHERE c.deleted_at IS NOT NULL "
                "AND h.state IN ('reserved','active')"
            ):
                errors.append({"code": "deleted_card_holder", **dict(row)})
            for row in con.execute(
                "SELECT a.card_id,a.id AS adapter_id,a.pid,a.port,a.state "
                "FROM terminal_adapter_instances a "
                "JOIN cards c ON c.id=a.card_id "
                "WHERE c.runtime_policy='hibernated' AND c.deleted_at IS NULL "
                "AND a.state IN ('reserved','active','retiring')"
            ):
                errors.append({"code": "hibernated_card_adapter", **dict(row)})
            for row in con.execute(
                "SELECT h.card_id,h.id AS holder_id,h.holder_kind,"
                "h.holder_namespace,h.holder_name,h.state "
                "FROM terminal_holder_instances h "
                "JOIN cards c ON c.id=h.card_id "
                "WHERE c.runtime_policy='hibernated' AND c.deleted_at IS NULL "
                "AND h.state IN ('reserved','active')"
            ):
                errors.append({"code": "hibernated_card_holder", **dict(row)})
            wb = self._workbench_row(con, "default")
            known = {row[0] for row in con.execute(
                "SELECT id FROM cards WHERE deleted_at IS NULL")}
            for cid in wb["open_card_ids"]:
                if cid not in known:
                    errors.append({"code": "unknown_open_card", "card_id": cid})
            for cid in wb["reader_by_card"]:
                if cid not in known:
                    errors.append({"code": "unknown_reader_card", "card_id": cid})
            for row in con.execute("SELECT source,details_json FROM legacy_imports"):
                details = _loads(row["details_json"], {})
                for conflict in details.get("conflicts") or []:
                    errors.append({"code": "legacy_conflict", "source": row["source"],
                                   **conflict})
            return {"ok": not errors, "errors": errors, "snapshot": self.snapshot()}


def _dashboard_cards(doc: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(doc, dict):
        return out
    for ws in doc.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        for card in ws.get("initiatives") or []:
            if isinstance(card, dict):
                item = dict(card)
                item.setdefault("_workspace_cwd", ws.get("cwd") or "")
                out.append(item)
    return out


def _legacy_fingerprint(paths: list[Path]) -> str:
    h = hashlib.sha256()
    # Importer semantics are part of the projection fingerprint. Otherwise a
    # release that fixes convergence logic can incorrectly reuse the previous
    # release's "already imported" result when no legacy JSON file changed.
    h.update(f"legacy-import-v{LEGACY_IMPORT_VERSION}\0".encode())
    for path in sorted(paths, key=lambda p: str(p)):
        h.update(str(path).encode())
        try:
            st = path.stat()
            h.update(f"{st.st_size}:{st.st_mtime_ns}".encode())
            h.update(path.read_bytes())
        except OSError:
            h.update(b"missing")
    return h.hexdigest()


def import_reader_state(cache_dir: os.PathLike[str] | str,
                        db_path: os.PathLike[str] | str | None = None, *,
                        allow_migrate: bool = False) -> dict[str, Any]:
    """Import the retired Reader JSON writer into typed SQLite state once.

    Reader layout belongs to the global Workbench revision. Per-resource user
    choices are a separate axis and therefore land in ``resource_overrides``.
    Existing authoritative rows always win; this maintenance command cannot
    roll a newer SQLite choice back to an older JSON snapshot.
    """
    cache = Path(cache_dir)
    path = cache / "reader_state.json"
    store = Store(db_path or cache / "control-plane.sqlite")
    store.initialize(allow_migrate=allow_migrate)
    h = hashlib.sha256()
    h.update(f"reader-import-v{READER_IMPORT_VERSION}\0".encode())
    try:
        h.update(path.read_bytes())
    except OSError:
        h.update(b"missing")
    fingerprint = h.hexdigest()
    source = f"reader-state-json-v{READER_IMPORT_VERSION}"
    with store.connection() as con:
        prior = con.execute(
            "SELECT fingerprint,details_json FROM legacy_imports WHERE source=?",
            (source,),
        ).fetchone()
        if prior and prior["fingerprint"] == fingerprint:
            details = _loads(prior["details_json"], {})
            return {**details, "changed": False, "fingerprint": fingerprint}

    raw = _read_json(path, {})
    doc = raw if isinstance(raw, dict) else {}
    imported_layouts = 0
    imported_overrides = 0
    skipped_cards: list[str] = []
    now = _now()
    with store.transaction() as con:
        row = con.execute(
            "SELECT reader_json,revision FROM workbench_state WHERE profile='default'",
        ).fetchone()
        readers = _loads(row["reader_json"], {})
        for card_id, legacy in doc.items():
            card_id = str(card_id)
            if not isinstance(legacy, dict):
                continue
            if not con.execute("SELECT 1 FROM cards WHERE id=?", (card_id,)).fetchone():
                skipped_cards.append(card_id)
                continue
            if card_id not in readers:
                readers[card_id] = _reader_state(legacy)
                imported_layouts += 1
            for rid in dict.fromkeys(
                    str(item) for item in (legacy.get("hidden") or [])
                    if str(item).strip()):
                result = con.execute(
                    "INSERT OR IGNORE INTO resource_overrides"
                    "(card_id,resource_id,hidden,title,pinned,revision,updated_at) "
                    "VALUES(?,?,1,NULL,0,1,?)",
                    (card_id, rid, now),
                )
                imported_overrides += result.rowcount
        revision = int(row["revision"])
        if imported_layouts:
            revision += 1
            con.execute(
                "UPDATE workbench_state SET reader_json=?,revision=?,updated_at=? "
                "WHERE profile='default'",
                (_json(readers), revision, now),
            )
        details = {
            "changed": bool(imported_layouts or imported_overrides),
            "fingerprint": fingerprint,
            "imported": {
                "reader_layouts": imported_layouts,
                "resource_overrides": imported_overrides,
            },
            "skipped_cards": skipped_cards,
            "workbench_revision": revision,
        }
        con.execute(
            "INSERT INTO legacy_imports(source,fingerprint,imported_at,details_json) "
            "VALUES(?,?,?,?) ON CONFLICT(source) DO UPDATE SET "
            "fingerprint=excluded.fingerprint,imported_at=excluded.imported_at,"
            "details_json=excluded.details_json",
            (source, fingerprint, now, _json(details)),
        )
        store._event(
            con, "ReaderStateImported", card_id=None,
            payload=details["imported"],
            event_id="reader-import::" + fingerprint,
        )
    return details


def import_terminal_runtime(cache_dir: os.PathLike[str] | str,
                            db_path: os.PathLike[str] | str | None = None, *,
                            allow_migrate: bool = False) -> dict[str, Any]:
    """Explicitly import the retired terminals.json routing registry.

    Existing SQLite runtime rows win. Unknown identities are skipped rather
    than guessed from cwd. Resident chat is matched only by its exact recorded
    SID/token, so it remains outside the Card model.
    """
    cache = Path(cache_dir)
    path = cache / "terminals.json"
    chat_path = cache / "chat.json"
    store = Store(db_path or cache / "control-plane.sqlite")
    store.initialize(allow_migrate=allow_migrate)
    h = hashlib.sha256()
    h.update(f"terminal-runtime-import-v{TERMINAL_RUNTIME_IMPORT_VERSION}\0".encode())
    for candidate in (path, chat_path):
        try:
            h.update(candidate.read_bytes())
        except OSError:
            h.update(b"missing")
    fingerprint = h.hexdigest()
    source = f"terminal-runtime-json-v{TERMINAL_RUNTIME_IMPORT_VERSION}"
    with store.connection() as con:
        prior = con.execute(
            "SELECT fingerprint,details_json FROM legacy_imports WHERE source=?",
            (source,),
        ).fetchone()
        if prior and prior["fingerprint"] == fingerprint:
            details = _loads(prior["details_json"], {})
            return {**details, "changed": False, "fingerprint": fingerprint}

    chat_doc = _read_json(chat_path, {})
    chat_sessions = chat_doc.get("sessions") if isinstance(chat_doc, dict) else None
    if not isinstance(chat_sessions, dict):
        chat_sessions = {
            "claude": {"sid": chat_doc.get("sid")}
        } if isinstance(chat_doc, dict) and chat_doc.get("sid") else {}
    chat_identity: dict[str, str] = {}
    for agent, value in chat_sessions.items():
        if agent not in ("claude", "codex") or not isinstance(value, dict):
            continue
        for key in ("sid", "token"):
            if value.get(key):
                chat_identity[str(value[key])] = str(agent)

    current = store.terminal_runtimes()
    entries: dict[str, dict[str, Any]] = {}
    occupied_routes: set[str] = set()
    for row in current:
        identity = str(row["identity_key"])
        entries[identity] = {
            **row,
            "holder": row.get("holder_kind"),
            "name": row.get("holder_name"),
        }
        occupied_routes.add(str(row["route_key"]))

    imported = 0
    skipped: list[str] = []
    legacy = _read_json(path, {})
    if isinstance(legacy, dict):
        for raw_identity, raw in legacy.items():
            identity = str(raw_identity)
            if identity in entries or not isinstance(raw, dict):
                continue
            route = str(raw.get("route_key") or identity)
            if route in occupied_routes:
                skipped.append(identity)
                continue
            card_id = str(raw.get("card_id") or "") or store.resolve_card_id(identity)
            if not card_id:
                card_id = store.resolve_card_id(route)
            if card_id:
                state = store.public_state(card_id)
                if not state:
                    skipped.append(identity)
                    continue
                card = state["card"]
                kind = "card"
                generation = int(card["generation"])
                session_id = card.get("current_session_id")
                agent = str(raw.get("agent") or card.get("agent") or "claude")
                terminal_id = (
                    str(raw.get("terminal_id") or "")
                    or str((state.get("terminal") or {}).get("id") or "")
                    or "terminal::runtime::" + identity
                )
            else:
                agent = chat_identity.get(identity) or chat_identity.get(route)
                if not agent:
                    skipped.append(identity)
                    continue
                kind = "chat"
                generation = None
                session_id = next(
                    (
                        str(value.get("sid"))
                        for name, value in chat_sessions.items()
                        if name == agent and isinstance(value, dict) and value.get("sid")
                    ),
                    None,
                )
                terminal_id = None
            entries[identity] = {
                **raw,
                "route_key": route,
                "kind": kind,
                "terminal_id": terminal_id,
                "card_id": card_id,
                "generation": generation,
                "session_id": session_id,
                "agent": agent,
            }
            occupied_routes.add(route)
            imported += 1

    written = store.sync_terminal_runtime(entries)
    changed = imported > 0
    details = {
        "changed": changed,
        "fingerprint": fingerprint,
        "imported": imported,
        "skipped_identities": sorted(skipped),
        "runtime_count": len(written),
    }
    now = _now()
    with store.transaction() as con:
        con.execute(
            "INSERT INTO legacy_imports(source,fingerprint,imported_at,details_json) "
            "VALUES(?,?,?,?) ON CONFLICT(source) DO UPDATE SET "
            "fingerprint=excluded.fingerprint,imported_at=excluded.imported_at,"
            "details_json=excluded.details_json",
            (source, fingerprint, now, _json(details)),
        )
        store._event(
            con, "TerminalRuntimeImported", card_id=None,
            payload={"imported": imported, "skipped": len(skipped)},
            event_id="terminal-runtime-import::" + fingerprint,
        )
    return details


def import_legacy(cache_dir: os.PathLike[str] | str,
                  db_path: os.PathLike[str] | str | None = None, *,
                  allow_migrate: bool = False) -> dict[str, Any]:
    """Idempotently project legacy JSON state into the control plane.

    This function never writes, renames or prunes a legacy file.  Imported rows
    use deterministic identities so it is safe to run at every startup during
    the shadow period.
    """
    cache = Path(cache_dir)
    store = Store(db_path or cache / "control-plane.sqlite")
    store.initialize(allow_migrate=allow_migrate)
    paths = [cache / name for name in (
        "cards.json", "created-cards.json", "dashboard.json", "terminals.json",
        "terminal-tabs.json", "parked.json", "deleted_ids.json",
    )]
    archive_dir = cache / "archive"
    if archive_dir.is_dir():
        paths.extend(sorted(archive_dir.rglob("*.json")))
    live_dir = cache / "live"
    if live_dir.is_dir():
        paths.extend(sorted(live_dir.glob("*.json")))
    fingerprint = _legacy_fingerprint(paths)
    source = f"legacy-json-v{LEGACY_IMPORT_VERSION}"
    with store.connection() as con:
        prior = con.execute("SELECT fingerprint,details_json FROM legacy_imports WHERE source=?",
                            (source,)).fetchone()
        if prior and prior["fingerprint"] == fingerprint:
            result = _loads(prior["details_json"], {})
            result.update({"changed": False, "fingerprint": fingerprint})
            return result

    cards_doc = _read_json(cache / "cards.json", {})
    created_doc = _read_json(cache / "created-cards.json", {})
    dashboard_doc = _read_json(cache / "dashboard.json", {})
    terminals_doc = _read_json(cache / "terminals.json", {})
    tabs_doc = _read_json(cache / "terminal-tabs.json", {})
    parked_doc = _read_json(cache / "parked.json", {})
    deleted_doc = _read_json(cache / "deleted_ids.json", [])
    dashboard_cards = _dashboard_cards(dashboard_doc)

    archive_cards: list[dict[str, Any]] = []
    if archive_dir.is_dir():
        for path in sorted(archive_dir.rglob("*.json")):
            record = _read_json(path, {})
            initiative = record.get("initiative") if isinstance(record, dict) else None
            if not isinstance(initiative, dict):
                continue
            item = dict(initiative)
            item["_workspace_cwd"] = record.get("from_workspace") or ""
            item["_archived_at"] = record.get("archived_at")
            archive_cards.append(item)

    sid_to_card: dict[str, str] = {}
    # Identity hints and proof that an Agent session actually started are not
    # the same thing. Claude pre-mints a SID before launch; Codex only writes a
    # SID here from SessionStart. Explicit registry/dashboard/archive rows and
    # sessions already committed to SQLite are also valid proof.
    proven_sids: set[str] = set()
    card_specs: dict[str, dict[str, Any]] = {}
    with store.connection() as con:
        existing_token_cards = {
            row["token"]: row["card_id"]
            for row in con.execute("SELECT token,card_id FROM launch_attempts")
        }
        existing_session_cards = {
            row["sid"]: row["card_id"]
            for row in con.execute("SELECT sid,card_id FROM sessions")
        }
        existing_session_sids = set(existing_session_cards)
        sid_to_card.update(existing_session_cards)
        proven_sids.update(existing_session_sids)
    for cid, ent in (cards_doc.items() if isinstance(cards_doc, dict) else []):
        if not isinstance(ent, dict):
            continue
        card_specs[cid] = {
            "name": ent.get("name") or "", "agent": ent.get("agent") or "claude",
            "cwd": ent.get("cwd") or "", "parent_id": ent.get("parent"),
            "worktree": ent.get("worktree_path"), "created_at": _iso(ent.get("created_at")),
        }
        for session in ent.get("sessions") or []:
            if isinstance(session, dict) and session.get("sid"):
                sid = str(session["sid"])
                sid_to_card.setdefault(sid, cid)
                proven_sids.add(sid)
    for card in dashboard_cards:
        cid = str(card.get("id") or "")
        sessions = [str(x) for x in (card.get("sessions") or []) if x]
        existing_owners = {
            sid_to_card[sid] for sid in sessions if sid in sid_to_card
        }
        if len(existing_owners) == 1:
            # Existing SQLite/card-registry ownership predates and outranks a
            # later transcript-derived ``card::<sid>`` projection.
            cid = next(iter(existing_owners))
        if not cid:
            cid = _card_id_for_sid(sessions[-1]) if sessions else ""
        if not cid:
            continue
        spec = card_specs.setdefault(cid, {})
        spec.update({
            "name": spec.get("name") or card.get("name") or "",
            "agent": spec.get("agent") or card.get("agent") or "claude",
            "cwd": spec.get("cwd") or (card.get("linked_cwds") or [card.get("_workspace_cwd") or ""])[0],
            "work_state": LEGACY_WORK_STATES.get(str(card.get("status") or ""), "active"),
            "created_at": spec.get("created_at") or _iso(card.get("created_at") or card.get("last_activity_at")),
        })
        for sid in sessions:
            sid_to_card.setdefault(sid, cid)
            proven_sids.add(sid)
    for card in archive_cards:
        cid = str(card.get("id") or "")
        sessions = [str(x) for x in (card.get("sessions") or []) if x]
        existing_owners = {
            sid_to_card[sid] for sid in sessions if sid in sid_to_card
        }
        if len(existing_owners) == 1:
            cid = next(iter(existing_owners))
        if not cid:
            cid = _card_id_for_sid(sessions[-1]) if sessions else ""
        if not cid:
            continue
        spec = card_specs.setdefault(cid, {})
        spec.update({
            "name": spec.get("name") or card.get("name") or "",
            "agent": spec.get("agent") or card.get("agent") or "claude",
            "cwd": spec.get("cwd") or (card.get("linked_cwds") or
                                         [card.get("_workspace_cwd") or ""])[0],
            "work_state": "archived",
            "created_at": spec.get("created_at") or _iso(
                card.get("created_at") or card.get("last_activity_at") or
                card.get("_archived_at")),
        })
        for sid in sessions:
            sid_to_card.setdefault(sid, cid)
            proven_sids.add(sid)
    for token, ent in (created_doc.items() if isinstance(created_doc, dict) else []):
        if not isinstance(ent, dict):
            continue
        sid = str(ent.get("sid") or "")
        # Once an unbound legacy token has been assigned a permanent card id,
        # the later arrival of its SID must enrich that card in place instead
        # of reminting it as card::<sid>.
        cid = existing_session_cards.get(sid) if sid else None
        cid = cid or str(ent.get("card_id") or "") or existing_token_cards.get(str(token))
        cid = cid or (sid_to_card.get(sid) if sid else None)
        cid = cid or (_card_id_for_sid(sid) if sid else _legacy_pending_card_id(str(token)))
        if sid:
            sid_to_card[sid] = cid
            if str(ent.get("agent") or "").lower() == "codex":
                proven_sids.add(sid)
        spec = card_specs.setdefault(cid, {})
        spec.update({
            "name": spec.get("name") or ent.get("name") or ent.get("initial_task") or "",
            "agent": ent.get("agent") or spec.get("agent") or "claude",
            "cwd": ent.get("cwd") or spec.get("cwd") or "",
            "parent_legacy": ent.get("parent"),
            "worktree": ent.get("worktree_path") or spec.get("worktree"),
            "created_at": spec.get("created_at") or _iso(ent.get("created_at")),
            "legacy_token": str(token),
        })

    if isinstance(deleted_doc, list):
        deleted_ids = {str(item.get("id") if isinstance(item, dict) else item)
                       for item in deleted_doc}
    elif isinstance(deleted_doc, dict):
        deleted_ids = {str(item.get("id")) for item in deleted_doc.get("initiatives") or []
                       if isinstance(item, dict) and item.get("id")}
        # Compatibility with the oldest {card_id: metadata} form.
        if not deleted_ids and "initiatives" not in deleted_doc:
            deleted_ids = {str(key) for key in deleted_doc}
    else:
        deleted_ids = set()
    parked_ids = set(parked_doc.keys()) if isinstance(parked_doc, dict) else set()
    imported = {"cards": 0, "sessions": 0, "attempts": 0, "terminals": 0,
                "attention": 0, "tabs": 0, "archived": len(archive_cards)}
    conflicts: list[dict[str, Any]] = []
    now = _now()
    with store.transaction() as con:
        # Parents in old files are usually SIDs. Resolve only when known; an
        # unresolved organic parent is represented by its stable legacy card id.
        parent_placeholders: dict[str, dict[str, Any]] = {}
        for cid, spec in list(card_specs.items()):
            parent = spec.get("parent_id") or spec.get("parent_legacy")
            if parent:
                parent = sid_to_card.get(str(parent), _card_id_for_sid(str(parent)))
                if parent not in card_specs:
                    parent_placeholders[parent] = {
                        "name": "", "agent": "claude", "cwd": "", "created_at": now,
                    }
        card_specs.update(parent_placeholders)
        # Insert identities first and parent edges second.  Legacy source order
        # is arbitrary, while SQLite enforces that every parent already exists.
        for cid, spec in list(card_specs.items()):
            deleted_at = now if cid in deleted_ids else None
            work_state = (
                "archived" if deleted_at else
                ("snoozed" if cid in parked_ids else spec.get("work_state", "active"))
            )
            if work_state not in WORK_STATES:
                work_state = LEGACY_WORK_STATES.get(str(work_state), "active")
            activity = "needs_user" if work_state == "active" else None
            activity_reason = "first_prompt" if work_state == "active" else None
            runtime_policy = (
                "active" if work_state == "active" and not deleted_at
                else "hibernated"
            )
            con.execute(
                "INSERT INTO cards"
                "(id,name,agent,cwd,parent_id,worktree,work_state,agent_activity,"
                "activity_reason,activity_since,deleted_at,runtime_policy,generation,legacy_token,"
                "created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "name=CASE WHEN cards.name='' THEN excluded.name ELSE cards.name END,"
                "agent=excluded.agent,cwd=CASE WHEN cards.cwd='' THEN excluded.cwd ELSE cards.cwd END,"
                "parent_id=COALESCE(cards.parent_id,excluded.parent_id),"
                "worktree=COALESCE(cards.worktree,excluded.worktree),"
                "legacy_token=COALESCE(cards.legacy_token,excluded.legacy_token),updated_at=excluded.updated_at",
                (cid, spec.get("name") or "", spec.get("agent") or "claude",
                 spec.get("cwd") or "", None, spec.get("worktree"), work_state,
                 activity, activity_reason, now if activity else None, deleted_at,
                 runtime_policy,
                 spec.get("legacy_token"), spec.get("created_at") or now, now),
            )
            imported["cards"] += 1
        for cid, spec in list(card_specs.items()):
            parent = spec.get("parent_id") or spec.get("parent_legacy")
            parent_id = sid_to_card.get(str(parent), _card_id_for_sid(str(parent))) if parent else None
            if parent_id:
                con.execute("UPDATE cards SET parent_id=? WHERE id=?", (parent_id, cid))

        # Import explicit card-registry sessions first, then dashboard/created
        # sessions not already represented. A SID collision is reported by the
        # audit rather than silently moved between cards.
        session_rows: list[tuple[str, str, str, str, str | None, str]] = []
        for cid, ent in (cards_doc.items() if isinstance(cards_doc, dict) else []):
            if not isinstance(ent, dict):
                continue
            for ses in ent.get("sessions") or []:
                if isinstance(ses, dict) and ses.get("sid"):
                    session_rows.append((str(ses["sid"]), cid, ses.get("agent") or ent.get("agent") or "claude",
                                         ses.get("from") or "import", ses.get("transcript_path"),
                                         _iso(ses.get("started_at"))))
        for sid, cid in sid_to_card.items():
            if sid and sid in proven_sids:
                session_rows.append((sid, cid, card_specs.get(cid, {}).get("agent") or "claude",
                                     "import", None, card_specs.get(cid, {}).get("created_at") or now))
        seen_sessions: set[str] = set()
        for sid, cid, agent, source_name, transcript, started in session_rows:
            if cid not in card_specs:
                continue
            if sid in seen_sessions:
                prior_cid = next((row[1] for row in session_rows
                                  if row[0] == sid), cid)
                if prior_cid != cid:
                    conflicts.append({"kind": "session_owner", "sid": sid,
                                      "kept_card_id": prior_cid, "ignored_card_id": cid})
                continue
            seen_sessions.add(sid)
            owner = con.execute("SELECT card_id FROM sessions WHERE sid=?", (sid,)).fetchone()
            if owner and owner["card_id"] != cid:
                conflicts.append({"kind": "session_owner", "sid": sid,
                                  "kept_card_id": owner["card_id"], "ignored_card_id": cid})
                continue
            if not owner:
                ordinal = int(con.execute(
                    "SELECT COALESCE(MAX(ordinal),0)+1 FROM sessions WHERE card_id=?", (cid,)
                ).fetchone()[0])
                con.execute(
                    "INSERT INTO sessions(sid,card_id,ordinal,agent,source,transcript_path,started_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (sid, cid, ordinal, agent, source_name if source_name in SESSION_SOURCES else "import",
                     transcript, started),
                )
            agent_name = str(agent or "claude").lower()
            path = str(transcript or "").strip()
            conversation_id = None
            if path:
                canonical = _canonical_upstream_id(agent_name, path)
                conversation_id = _conversation_id(agent_name, canonical)
                conversation_owner = con.execute(
                    "SELECT card_id FROM conversations WHERE agent=? "
                    "AND canonical_upstream_id=?",
                    (agent_name, canonical),
                ).fetchone()
                if conversation_owner and conversation_owner["card_id"] != cid:
                    conflicts.append({
                        "kind": "conversation_owner",
                        "canonical_upstream_id": canonical,
                        "kept_card_id": conversation_owner["card_id"],
                        "ignored_card_id": cid,
                    })
                    conversation_id = None
                else:
                    con.execute(
                        "INSERT INTO conversations"
                        "(id,card_id,agent,canonical_upstream_id,transcript_path,"
                        "boundary,created_at) VALUES(?,?,?,?,?,'import',?) "
                        "ON CONFLICT(agent,canonical_upstream_id) DO UPDATE SET "
                        "transcript_path=excluded.transcript_path",
                        (conversation_id, cid, agent_name, canonical, path, started),
                    )
            con.execute(
                "INSERT INTO conversation_aliases"
                "(agent,raw_session_id,conversation_id,card_id,source,persistent,observed_at) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(agent,raw_session_id) DO UPDATE SET "
                "conversation_id=COALESCE(excluded.conversation_id,conversation_id),"
                "persistent=MAX(persistent,excluded.persistent),observed_at=excluded.observed_at",
                (agent_name, sid, conversation_id, cid, "import",
                 int(bool(conversation_id)), started),
            )
            # Raw aliases are diagnostic/routing evidence only. They may never
            # become the current durable Conversation during migration.
            if conversation_id:
                con.execute(
                    "UPDATE cards SET current_session_id=?,"
                    "current_conversation_id=?,updated_at=? WHERE id=?",
                    (sid, conversation_id, now, cid),
                )
            imported["sessions"] += 1

        for token, ent in (created_doc.items() if isinstance(created_doc, dict) else []):
            if not isinstance(ent, dict):
                continue
            sid = str(ent.get("sid") or "")
            cid = sid_to_card.get(sid) if sid else _legacy_pending_card_id(str(token))
            if not cid or not con.execute("SELECT 1 FROM cards WHERE id=?", (cid,)).fetchone():
                continue
            existing = con.execute("SELECT * FROM launch_attempts WHERE token=?", (str(token),)).fetchone()
            if existing:
                aid, generation = existing["id"], int(existing["generation"])
            else:
                generation = int(con.execute("SELECT generation FROM cards WHERE id=?", (cid,)).fetchone()[0]) + 1
                aid = ATTEMPT_PREFIX + str(uuid.uuid5(uuid.NAMESPACE_URL, "stray-attempt:" + str(token)))
                phase = "ready" if sid in proven_sids else "waiting_session"
                created_at = _iso(ent.get("created_at"))
                con.execute(
                    "INSERT INTO launch_attempts"
                    "(id,card_id,generation,token,idempotency_key,phase,phase_since,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (aid, cid, generation, str(token), "legacy::" + str(token), phase,
                     created_at, created_at, now),
                )
            if sid in proven_sids:
                # SessionStart is the successful launch boundary.  During a
                # rolling upgrade an old serve process can mark the still
                # unbound attempt failed after a newer hook has already
                # captured the real Codex SID in created-cards.json.  The
                # compatibility import must converge that split state instead
                # of preserving the false terminal_holder_exited failure.
                con.execute(
                    "UPDATE launch_attempts SET phase='ready',phase_since=?,"
                    "error_code=NULL,error_detail=NULL,updated_at=? WHERE id=?",
                    (now, now, aid),
                )
                con.execute(
                    "UPDATE terminal_instances SET session_id=?,updated_at=? "
                    "WHERE card_id=? AND generation=? AND session_id IS NULL",
                    (sid, now, cid, generation),
                )
            con.execute(
                "UPDATE cards SET generation=MAX(generation,?),current_attempt_id=?,updated_at=? WHERE id=?",
                (generation, aid, now, cid),
            )
            imported["attempts"] += 1

        # Terminal registry is observed state. Legacy ttyd entries have no
        # handshake bit, so import them as connecting rather than interactive.
        if isinstance(terminals_doc, dict):
            for key, ent in terminals_doc.items():
                if not isinstance(ent, dict):
                    continue
                cid = sid_to_card.get(str(key)) or store_card_for_token_locked(con, str(key))
                if not cid:
                    continue
                card = con.execute("SELECT generation,current_attempt_id,current_session_id FROM cards WHERE id=?",
                                   (cid,)).fetchone()
                tid = (str(ent.get("terminal_id") or "") or TERMINAL_PREFIX
                       + str(uuid.uuid5(uuid.NAMESPACE_URL, "stray-terminal:" + str(key))))
                con.execute(
                    "INSERT INTO terminal_instances"
                    "(id,card_id,attempt_id,session_id,generation,route_key,holder_phase,transport_phase,"
                    "pid,port,heartbeat_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET pid=excluded.pid,port=excluded.port,"
                    "route_key=excluded.route_key,updated_at=excluded.updated_at",
                    (tid, cid, card["current_attempt_id"], card["current_session_id"],
                     int(card["generation"]), ent.get("route_key") or str(key), "unknown", "connecting",
                     ent.get("pid"), ent.get("port"), None,
                     _iso(ent.get("spawned_at")), now),
                )
                imported["terminals"] += 1

        for path in sorted(live_dir.glob("*.json")) if live_dir.is_dir() else []:
            rec = _read_json(path, {})
            if not isinstance(rec, dict):
                continue
            sid = str(rec.get("session_id") or path.stem)
            cid = sid_to_card.get(sid)
            if not cid:
                continue
            status = str(rec.get("status") or "unknown")
            phase = {"needs_you": "needs_user", "done": "done_unread",
                     "done_unread": "done_unread"}.get(status, status)
            if phase not in ATTENTION_PHASES:
                phase = "unknown"
            if phase == "done_unread":
                activity, activity_reason = "done_unread", "completed"
            elif phase == "needs_user":
                activity, activity_reason = "needs_user", (
                    rec.get("reason") or "input_required")
            elif phase == "running":
                activity, activity_reason = "needs_user", "status_uncertain"
            elif phase == "error":
                activity, activity_reason = "needs_user", "turn_failed"
            else:
                # Legacy idle/ended/unknown contains no proof that the user
                # explicitly deferred the Card.
                activity, activity_reason = "needs_user", "next_step"
            observed = _iso(rec.get("updated_at"))
            phase_since = _iso(rec.get("status_since") or observed)
            card = con.execute(
                "SELECT work_state,deleted_at FROM cards WHERE id=?", (cid,),
            ).fetchone()
            if card and card["work_state"] == "active" and not card["deleted_at"]:
                con.execute(
                    "UPDATE cards SET agent_activity=?,activity_reason=?,"
                    "activity_since=?,revision=revision+1,updated_at=? WHERE id=?",
                    (activity, activity_reason, phase_since, observed, cid),
                )
            con.execute(
                "INSERT INTO attention"
                "(card_id,sid,phase,reason,unread,phase_since,observed_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(card_id) DO UPDATE SET sid=excluded.sid,phase=excluded.phase,"
                "reason=excluded.reason,unread=excluded.unread,"
                "phase_since=excluded.phase_since,observed_at=excluded.observed_at,"
                "updated_at=excluded.updated_at",
                (cid, sid, activity, activity_reason,
                 int(activity == "done_unread"),
                 phase_since, observed, observed),
            )
            imported["attention"] += 1

        if isinstance(tabs_doc, dict):
            open_ids: list[str] = []
            for legacy in tabs_doc.get("sids") or []:
                cid = sid_to_card.get(str(legacy)) or store_card_for_token_locked(con, str(legacy))
                if cid and cid not in open_ids:
                    open_ids.append(cid)
            active_legacy = str(tabs_doc.get("active") or "")
            active = sid_to_card.get(active_legacy) or store_card_for_token_locked(con, active_legacy)
            if active not in open_ids:
                active = None
            row = con.execute(
                "SELECT open_tab_refs,active_tab_ref,revision "
                "FROM workbench_state WHERE profile='default'",
            ).fetchone()
            current_refs = [
                ref for ref in _loads(row["open_tab_refs"], [])
                if isinstance(ref, str)
            ]
            # In authoritative mode terminal-tabs.json is only a compatibility
            # projection and cannot describe resident non-card tabs. Preserve
            # those refs (and their position) while refreshing the Card subset.
            tab_refs = _merge_card_tab_refs(current_refs, open_ids)
            active_ref = active
            if (not active_ref and row["active_tab_ref"] in SYSTEM_TAB_REFS
                    and row["active_tab_ref"] in tab_refs):
                active_ref = row["active_tab_ref"]
            if active_ref not in tab_refs:
                active_ref = tab_refs[-1] if tab_refs else None
            active = active_ref if active_ref in open_ids else None
            con.execute(
                "UPDATE workbench_state SET open_card_ids=?,active_card_id=?,"
                "open_tab_refs=?,active_tab_ref=?,revision=?,updated_at=? "
                "WHERE profile='default'",
                (_json(open_ids), active, _json(tab_refs), active_ref,
                 int(row["revision"]) + 1, now),
            )
            imported["tabs"] = len(open_ids)

        details = {"changed": True, "fingerprint": fingerprint, "imported": imported,
                   "conflicts": conflicts}
        con.execute(
            "INSERT INTO legacy_imports(source,fingerprint,imported_at,details_json) VALUES(?,?,?,?) "
            "ON CONFLICT(source) DO UPDATE SET fingerprint=excluded.fingerprint,"
            "imported_at=excluded.imported_at,details_json=excluded.details_json",
            (source, fingerprint, now, _json(details)),
        )
        store._event(con, "LegacyImported", card_id=None, payload={"imported": imported},
                     event_id="legacy-import::" + fingerprint)

    audit = store.audit()
    return {"changed": True, "fingerprint": fingerprint, "imported": imported,
            "conflicts": conflicts,
            "audit": {"ok": audit["ok"], "errors": audit["errors"]}}


def store_card_for_token_locked(con: sqlite3.Connection, token: str) -> str | None:
    if not token:
        return None
    row = con.execute("SELECT card_id FROM launch_attempts WHERE token=?", (token,)).fetchone()
    return row["card_id"] if row else None


def default_store(cache_dir: os.PathLike[str] | str) -> Store:
    return Store(Path(cache_dir) / "control-plane.sqlite")

"""DD-048 control-plane store.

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
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator


SCHEMA_VERSION = 10
LEGACY_IMPORT_VERSION = 3
READER_IMPORT_VERSION = 1
TERMINAL_RUNTIME_IMPORT_VERSION = 1
CARD_PREFIX = "card::"
ATTEMPT_PREFIX = "attempt::"
TERMINAL_PREFIX = "terminal::"
SYSTEM_TAB_REFS = frozenset({"chat::claude", "chat::codex"})

WORK_STATES = frozenset({
    "active", "parked", "completed", "archived", "deleting", "deleted",
})
LEGACY_WORK_STATES = {
    "active": "active", "idle": "active", "running": "active",
    "needs_you": "active", "done_unread": "active",
    "parked": "parked", "paused": "parked", "shelved": "parked",
    "done": "completed", "complete": "completed", "completed": "completed",
    "archived": "archived", "deleted": "deleted",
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
TERMINAL_RUNTIME_KINDS = frozenset({"card", "chat"})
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
                      cwd TEXT NOT NULL DEFAULT '',
                      parent_id TEXT REFERENCES cards(id),
                      worktree TEXT,
                      work_state TEXT NOT NULL DEFAULT 'active',
                      runtime_policy TEXT NOT NULL DEFAULT 'active' CHECK(
                        runtime_policy IN ('active','hibernated')
                      ),
                      current_session_id TEXT,
                      current_attempt_id TEXT,
                      generation INTEGER NOT NULL DEFAULT 0 CHECK(generation >= 0),
                      legacy_token TEXT UNIQUE,
                      created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL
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
                      kind TEXT NOT NULL CHECK(kind IN ('card','chat')),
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
                      kind TEXT NOT NULL CHECK(kind IN ('card','chat')),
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
                      kind TEXT NOT NULL CHECK(kind IN ('card','chat')),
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

                    CREATE TABLE workbench_state (
                      profile TEXT PRIMARY KEY,
                      open_card_ids TEXT NOT NULL DEFAULT '[]',
                      active_card_id TEXT,
                      open_tab_refs TEXT NOT NULL DEFAULT '[]',
                      active_tab_ref TEXT,
                      reader_json TEXT NOT NULL DEFAULT '{}',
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
                      kind TEXT NOT NULL CHECK(kind IN ('card','chat')),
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
                      kind TEXT NOT NULL CHECK(kind IN ('card','chat')),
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
                      kind TEXT NOT NULL CHECK(kind IN ('card','chat')),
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

    def create_card(self, *, name: str = "", agent: str = "claude", cwd: str = "",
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
                "(id,name,agent,cwd,parent_id,worktree,work_state,generation,legacy_token,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?, 'active',1,?,?,?)",
                (cid, (name or "").strip(), agent or "claude", cwd or "", parent_id,
                 worktree, token, now, now),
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
        if not sid:
            raise ValueError("sid is required")
        if source not in SESSION_SOURCES:
            source = "startup"
        self.initialize()
        with self.transaction() as con:
            prior_event = self._event_row(con, event_id)
            if prior_event:
                payload = _loads(prior_event["payload_json"], {})
                if transcript_path:
                    con.execute(
                        "UPDATE sessions SET transcript_path=? "
                        "WHERE sid=? AND card_id=?",
                        (transcript_path, sid, prior_event["card_id"]),
                    )
                return {
                    "card_id": prior_event["card_id"],
                    "sid": payload.get("sid") or sid,
                    "generation": prior_event["generation"],
                    "attempt_id": prior_event["attempt_id"],
                }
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
            con.execute(
                "UPDATE cards SET current_session_id=?,updated_at=? WHERE id=?",
                (sid, _now(), card_id),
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
            self._event(con, "SessionBound", card_id=card_id,
                        attempt_id=attempt["id"] if attempt else card["current_attempt_id"],
                        generation=generation, payload={"sid": sid, "agent": agent, "source": source},
                        event_id=event_id)
            return {"card_id": card_id, "sid": sid, "generation": generation,
                    "attempt_id": attempt["id"] if attempt else card["current_attempt_id"]}

    def record_attention(self, *, card_id: str, sid: str | None, phase: str,
                         reason: str | None = None, unread: bool | None = None,
                         generation: int | None = None, event_id: str | None = None,
                         observed_at: str | None = None,
                         transcript_path: str | None = None) -> bool:
        if phase not in ATTENTION_PHASES:
            raise ValueError(f"invalid attention phase: {phase}")
        self.initialize()
        with self.transaction() as con:
            if self._event_row(con, event_id):
                if sid and transcript_path:
                    con.execute(
                        "UPDATE sessions SET transcript_path=? "
                        "WHERE sid=? AND card_id=?",
                        (transcript_path, sid, card_id),
                    )
                return False
            card = con.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
            if not card:
                raise KeyError(card_id)
            if generation is not None and int(generation) != int(card["generation"]):
                raise StaleGenerationError(f"attention generation {generation} is stale")
            if sid:
                owner = con.execute("SELECT card_id FROM sessions WHERE sid=?", (sid,)).fetchone()
                if owner and owner["card_id"] != card_id:
                    raise ConflictError(f"session {sid} belongs to another card")
                if card["current_session_id"] and card["current_session_id"] != sid:
                    raise StaleGenerationError(
                        f"session {sid} is historical; current is {card['current_session_id']}")
                if transcript_path:
                    con.execute(
                        "UPDATE sessions SET transcript_path=? "
                        "WHERE sid=? AND card_id=?",
                        (transcript_path, sid, card_id),
                    )
            now = _now()
            observed = _iso(observed_at) if observed_at is not None else now
            unread_value = int(unread if unread is not None else phase == "done_unread")
            prior = con.execute(
                "SELECT sid,phase,phase_since,observed_at FROM attention WHERE card_id=?",
                (card_id,),
            ).fetchone()
            # A delayed hook must be audited/consumed but may not roll the
            # projection backwards. Fixed-width UTC timestamps compare
            # lexicographically; inbox writers use exactly that format.
            if prior and str(prior["observed_at"] or "") > observed:
                self._event(
                    con, "StaleAttentionIgnored", card_id=card_id,
                    attempt_id=card["current_attempt_id"],
                    generation=int(card["generation"]),
                    payload={
                        "sid": sid, "phase": phase, "reason": reason,
                        "observed_at": observed,
                        "current_observed_at": prior["observed_at"],
                    },
                    event_id=event_id, created_at=observed,
                )
                return False
            phase_since = observed
            if (prior and prior["phase"] == phase
                    and (prior["sid"] or None) == (sid or None)):
                phase_since = prior["phase_since"] or observed
            con.execute(
                "INSERT INTO attention"
                "(card_id,sid,phase,reason,unread,phase_since,observed_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(card_id) DO UPDATE SET sid=excluded.sid,phase=excluded.phase,"
                "reason=excluded.reason,unread=excluded.unread,"
                "phase_since=excluded.phase_since,observed_at=excluded.observed_at,"
                "updated_at=excluded.updated_at",
                (card_id, sid, phase, reason, unread_value, phase_since, observed, now),
            )
            event_type = {
                "running": "TurnStarted", "done_unread": "TurnStopped",
                "needs_user": "AttentionNeeded", "idle": "AttentionAcknowledged",
            }.get(phase, "AttentionChanged")
            return self._event(con, event_type, card_id=card_id,
                               attempt_id=card["current_attempt_id"],
                               generation=int(card["generation"]),
                               payload={
                                   "sid": sid, "phase": phase, "reason": reason,
                                   "observed_at": observed,
                               },
                               event_id=event_id, created_at=observed)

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
            if kind == "card" and (not card_id or generation is None):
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
                       close_workbench: bool | None = None,
                       profile: str = "default",
                       expected_generation: int | None = None,
                       event_id: str | None = None) -> dict[str, Any]:
        """Commit one user-visible Card lifecycle transition.

        Card commands must update the control plane before compatibility files
        are projected back to legacy readers.  Keeping this write here prevents
        ``/api/park`` or ``/api/archive`` from reporting success while the
        authoritative Card remains active.
        """
        state = str(state or "").strip().lower()
        if state not in WORK_STATES:
            raise ValueError(f"invalid work state: {state}")
        self.initialize()
        with self.transaction() as con:
            prior_event = self._event_row(con, event_id)
            if prior_event:
                row = con.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
                if not row:
                    raise KeyError(card_id)
                return dict(row)
            row = con.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
            if not row:
                raise KeyError(card_id)
            generation = int(row["generation"])
            if (expected_generation is not None
                    and int(expected_generation) != generation):
                raise StaleGenerationError(
                    f"expected generation {expected_generation}, current {generation}")
            previous = str(row["work_state"] or "active")
            previous_policy = str(row["runtime_policy"] or "active")
            runtime_policy = (
                "active" if state == "active" else "hibernated"
            )
            if previous == "deleted" and state == "deleting":
                # A retried two-phase delete may replay its begin step after
                # the prior request already finalized. Never move the terminal
                # tombstone backwards.
                return dict(row)
            if previous == "deleted" and state != "deleted":
                raise InvalidTransitionError(
                    f"deleted Card {card_id} cannot transition to {state}")
            if previous == "deleting" and state not in {"deleting", "deleted"}:
                raise InvalidTransitionError(
                    f"deleting Card {card_id} can only transition to deleted")
            should_close = (
                state in {"parked", "completed", "archived", "deleting", "deleted"}
                if close_workbench is None else bool(close_workbench)
            )
            if previous != state or previous_policy != runtime_policy:
                con.execute(
                    "UPDATE cards SET work_state=?,runtime_policy=?,updated_at=? "
                    "WHERE id=?",
                    (state, runtime_policy, _now(), card_id),
                )
            if should_close:
                current = self._workbench_row(con, profile)
                if card_id in current["open_card_ids"]:
                    self._apply_workbench_locked(con, profile, "close", card_id)
            event_type = {
                "active": "CardActivated",
                "parked": "CardParked",
                "completed": "CardCompleted",
                "archived": "CardArchived",
                "deleting": "CardDeleting",
                "deleted": "CardDeleted",
            }[state]
            payload = {
                "previous": previous,
                "state": state,
                "previous_runtime_policy": previous_policy,
                "runtime_policy": runtime_policy,
            }
            if previous != state or previous_policy != runtime_policy:
                self._event(
                    con, event_type, card_id=card_id,
                    generation=generation,
                    payload=payload,
                    event_id=event_id,
                )
            elif event_id:
                # A command that confirms the already-current state is still a
                # consumed idempotency key. Otherwise the same delayed HTTP
                # retry could mutate the Card after a later opposite command.
                self._event(
                    con, "CardWorkStateConfirmed", card_id=card_id,
                    generation=generation,
                    payload=payload,
                    event_id=event_id,
                )
            return dict(con.execute(
                "SELECT * FROM cards WHERE id=?", (card_id,),
            ).fetchone())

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
                    "reader_by_card": {}, "revision": 0}
        return {"profile": profile,
                "open_card_ids": _loads(row["open_card_ids"], []),
                "active_card_id": row["active_card_id"],
                "open_tab_refs": _loads(row["open_tab_refs"], []),
                "active_tab_ref": row["active_tab_ref"],
                "reader_by_card": _loads(row["reader_json"], {}),
                "revision": int(row["revision"])}

    def workbench(self, profile: str = "default") -> dict[str, Any]:
        self.initialize()
        with self.connection() as con:
            return self._workbench_row(con, profile)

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
        where = "" if include_deleted else "WHERE c.work_state != 'deleted'"
        with self.connection() as con:
            return [dict(row) for row in con.execute(
                "SELECT c.*,a.phase AS attempt_phase,a.phase_since,a.error_code,a.error_detail,"
                "n.phase AS attention_phase,n.reason AS attention_reason,"
                "n.unread,n.phase_since AS attention_since,"
                "(SELECT s.sid FROM sessions s WHERE s.card_id=c.id "
                " ORDER BY s.ordinal,s.sid LIMIT 1) AS origin_session_id "
                "FROM cards c LEFT JOIN launch_attempts a ON a.id=c.current_attempt_id "
                "LEFT JOIN attention n ON n.card_id=c.id " + where +
                " ORDER BY c.updated_at DESC,c.id"
            )]

    def portable_snapshot(self) -> dict[str, Any]:
        """Export machine-independent Card state for a ``.straypack``.

        Runtime ownership is intentionally absent: launch attempts, attention,
        terminal projections, adapters and holders only describe this machine.
        The importer creates dormant Cards and lets the target's ordinary open
        path allocate a fresh attempt and terminal when the user needs one.
        """
        if not self.path.is_file():
            return {
                "format_version": 1,
                "control_plane_schema": SCHEMA_VERSION,
                "cards": [],
                "sessions": [],
                "workbenches": [{
                    "profile": "default", "open_card_ids": [],
                    "active_card_id": None, "open_tab_refs": [],
                    "active_tab_ref": None, "reader_by_card": {},
                    "revision": 0, "updated_at": _now(),
                }],
                "resource_overrides": [],
                "resource_dependency_overrides": [],
            }
        card_columns = (
            "id", "name", "agent", "cwd", "parent_id", "worktree",
            "work_state", "current_session_id", "generation", "created_at",
            "updated_at",
        )
        session_columns = (
            "sid", "card_id", "ordinal", "agent", "source",
            "transcript_path", "started_at", "ended_at",
        )
        override_columns = (
            "card_id", "resource_id", "hidden", "title", "pinned",
            "revision", "updated_at",
        )
        dependency_override_columns = (
            "card_id", "dependent_resource_id", "prerequisite_resource_id",
            "decision", "reason", "revision", "updated_at",
        )
        # ``mode=ro`` is deliberate: unlike ordinary Store reads, an export
        # must not request WAL mode, seed a default row or create a missing DB.
        con = sqlite3.connect(
            self.path.resolve().as_uri() + "?mode=ro",
            uri=True, timeout=max(self.busy_timeout_ms / 1000, 0.1),
        )
        con.row_factory = sqlite3.Row
        con.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
        try:
            schema = int(con.execute("PRAGMA user_version").fetchone()[0])
            if schema != SCHEMA_VERSION:
                raise ControlPlaneError(
                    f"control plane schema {schema} cannot be exported by schema {SCHEMA_VERSION}")
            cards = [
                {column: row[column] for column in card_columns}
                for row in con.execute("SELECT * FROM cards ORDER BY created_at,id")
            ]
            sessions = [
                {column: row[column] for column in session_columns}
                for row in con.execute(
                    "SELECT * FROM sessions ORDER BY card_id,ordinal,sid"
                )
            ]
            workbenches = []
            for row in con.execute("SELECT * FROM workbench_state ORDER BY profile"):
                workbenches.append({
                    "profile": row["profile"],
                    "open_card_ids": _loads(row["open_card_ids"], []),
                    "active_card_id": row["active_card_id"],
                    "open_tab_refs": _loads(row["open_tab_refs"], []),
                    "active_tab_ref": row["active_tab_ref"],
                    "reader_by_card": _loads(row["reader_json"], {}),
                    "revision": int(row["revision"]),
                    "updated_at": row["updated_at"],
                })
            overrides = [
                {column: row[column] for column in override_columns}
                for row in con.execute(
                    "SELECT * FROM resource_overrides ORDER BY card_id,resource_id"
                )
            ]
            dependency_overrides = [
                {column: row[column] for column in dependency_override_columns}
                for row in con.execute(
                    "SELECT * FROM resource_dependency_overrides "
                    "ORDER BY card_id,dependent_resource_id,prerequisite_resource_id"
                )
            ]
        finally:
            con.close()
        return {
            "format_version": 1,
            "control_plane_schema": schema,
            "cards": cards,
            "sessions": sessions,
            "workbenches": workbenches,
            "resource_overrides": overrides,
            "resource_dependency_overrides": dependency_overrides,
        }

    def import_portable(self, snapshot: dict[str, Any], *,
                        import_id: str | None = None,
                        dry_run: bool = False) -> dict[str, Any]:
        """Import a validated portable snapshot in one SQLite transaction.

        Equal rows are skipped so importing the same pack is idempotent. Any
        differing Card, Session, Workbench or resource row is rejected before
        the transaction commits; callers can therefore present conflicts
        without leaving a partial logical import behind.
        """
        if not isinstance(snapshot, dict) or int(snapshot.get("format_version") or 0) != 1:
            raise ValueError("unsupported portable control-plane snapshot")
        cards = snapshot.get("cards")
        sessions = snapshot.get("sessions")
        workbenches = snapshot.get("workbenches")
        overrides = snapshot.get("resource_overrides")
        dependency_overrides = snapshot.get("resource_dependency_overrides") or []
        if not all(isinstance(value, list) for value in (
                cards, sessions, workbenches, overrides, dependency_overrides)):
            raise ValueError("portable snapshot sections must be lists")

        def unique(rows: list[Any], key: str, section: str) -> dict[str, dict[str, Any]]:
            indexed: dict[str, dict[str, Any]] = {}
            for value in rows:
                if not isinstance(value, dict) or not str(value.get(key) or ""):
                    raise ValueError(f"invalid {section} row")
                identity = str(value[key])
                if identity in indexed:
                    raise ValueError(f"duplicate {section} identity: {identity}")
                indexed[identity] = value
            return indexed

        card_rows = unique(cards, "id", "card")
        session_rows = unique(sessions, "sid", "session")
        workbench_rows = unique(workbenches, "profile", "workbench")
        override_rows: dict[tuple[str, str], dict[str, Any]] = {}
        for value in overrides:
            if not isinstance(value, dict):
                raise ValueError("invalid resource override row")
            key = (str(value.get("card_id") or ""), str(value.get("resource_id") or ""))
            if not all(key) or key in override_rows:
                raise ValueError(f"invalid or duplicate resource override: {key}")
            override_rows[key] = value
        dependency_override_rows: dict[tuple[str, str, str], dict[str, Any]] = {}
        for value in dependency_overrides:
            if not isinstance(value, dict):
                raise ValueError("invalid resource dependency override row")
            key = (
                str(value.get("card_id") or ""),
                str(value.get("dependent_resource_id") or ""),
                str(value.get("prerequisite_resource_id") or ""),
            )
            if (not all(key) or key[1] == key[2]
                    or key in dependency_override_rows):
                raise ValueError(
                    f"invalid or duplicate resource dependency override: {key}")
            dependency_override_rows[key] = value

        for cid, card in card_rows.items():
            if card.get("work_state") not in WORK_STATES:
                raise ValueError(f"invalid work_state for {cid}")
            try:
                if int(card.get("generation") or 0) < 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise ValueError(f"invalid generation for {cid}") from None
            parent_id = card.get("parent_id")
            if parent_id and parent_id not in card_rows:
                raise ValueError(f"missing parent Card {parent_id} for {cid}")
        session_ordinals: set[tuple[str, int]] = set()
        for sid, session in session_rows.items():
            if session.get("card_id") not in card_rows:
                raise ValueError(f"missing Card for Session {sid}")
            if session.get("source") not in SESSION_SOURCES:
                raise ValueError(f"invalid Session source for {sid}")
            try:
                ordinal = int(session.get("ordinal"))
            except (TypeError, ValueError):
                raise ValueError(f"invalid Session ordinal for {sid}") from None
            ordinal_key = (str(session["card_id"]), ordinal)
            if ordinal < 1 or ordinal_key in session_ordinals:
                raise ValueError(f"invalid or duplicate Session ordinal for {sid}")
            session_ordinals.add(ordinal_key)
        for cid, card in card_rows.items():
            sid = card.get("current_session_id")
            if sid and (sid not in session_rows or session_rows[sid].get("card_id") != cid):
                raise ValueError(f"invalid current Session {sid} for {cid}")
        for (cid, _resource_id) in override_rows:
            if cid not in card_rows:
                raise ValueError(f"missing Card for resource override: {cid}")
        for key, override in override_rows.items():
            try:
                if int(override.get("revision")) < 1:
                    raise ValueError
            except (TypeError, ValueError):
                raise ValueError(
                    f"invalid resource override revision: {key[0]} / {key[1]}") from None
        for key, override in dependency_override_rows.items():
            if key[0] not in card_rows:
                raise ValueError(
                    f"missing Card for resource dependency override: {key[0]}")
            if override.get("decision") not in DEPENDENCY_OVERRIDE_DECISIONS:
                raise ValueError(
                    f"invalid resource dependency decision: {key[0]} / {key[1]} / {key[2]}")
            try:
                if int(override.get("revision")) < 1:
                    raise ValueError
            except (TypeError, ValueError):
                raise ValueError(
                    f"invalid resource dependency override revision: "
                    f"{key[0]} / {key[1]} / {key[2]}") from None
        for profile, workbench in workbench_rows.items():
            refs = workbench.get("open_tab_refs") or []
            if not isinstance(refs, list) or any(
                    not isinstance(ref, str)
                    or (ref not in SYSTEM_TAB_REFS and ref not in card_rows)
                    for ref in refs):
                raise ValueError(f"invalid tab reference in Workbench {profile}")
            active_ref = workbench.get("active_tab_ref")
            if active_ref is not None and active_ref not in refs:
                raise ValueError(f"invalid active tab in Workbench {profile}")
            open_cards = workbench.get("open_card_ids") or []
            expected_cards = [ref for ref in refs if ref.startswith(CARD_PREFIX)]
            if (not isinstance(open_cards, list) or open_cards != expected_cards
                    or any(cid not in card_rows for cid in open_cards)):
                raise ValueError(f"invalid open Cards in Workbench {profile}")
            active_card = workbench.get("active_card_id")
            expected_active = active_ref if active_ref in open_cards else None
            if active_card != expected_active:
                raise ValueError(f"invalid active Card in Workbench {profile}")
            readers = workbench.get("reader_by_card") or {}
            if not isinstance(readers, dict) or any(cid not in card_rows for cid in readers):
                raise ValueError(f"invalid Reader Card in Workbench {profile}")
            try:
                if int(workbench.get("revision") or 0) < 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise ValueError(f"invalid Workbench revision: {profile}") from None

        self.initialize()
        counts = {"cards": 0, "sessions": 0, "workbenches": 0,
                  "resource_overrides": 0,
                  "resource_dependency_overrides": 0, "skipped": 0}

        def same(existing: sqlite3.Row, expected: dict[str, Any],
                 columns: tuple[str, ...]) -> bool:
            return all(existing[column] == expected.get(column) for column in columns)

        card_compare = (
            "id", "name", "agent", "cwd", "parent_id", "worktree",
            "work_state", "current_session_id", "generation", "created_at",
            "updated_at",
        )
        session_compare = (
            "sid", "card_id", "ordinal", "agent", "source",
            "transcript_path", "started_at", "ended_at",
        )
        override_compare = (
            "card_id", "resource_id", "hidden", "title", "pinned",
            "revision", "updated_at",
        )
        dependency_override_compare = (
            "card_id", "dependent_resource_id", "prerequisite_resource_id",
            "decision", "reason", "revision", "updated_at",
        )
        with self.transaction() as con:
            # Preflight every logical identity before inserting anything.
            new_cards: list[dict[str, Any]] = []
            for cid, card in card_rows.items():
                existing = con.execute("SELECT * FROM cards WHERE id=?", (cid,)).fetchone()
                if not existing:
                    new_cards.append(card)
                elif same(existing, card, card_compare) and existing["current_attempt_id"] is None:
                    counts["skipped"] += 1
                else:
                    raise ConflictError(f"Card id conflict: {cid}")

            new_sessions: list[dict[str, Any]] = []
            for sid, session in session_rows.items():
                existing = con.execute("SELECT * FROM sessions WHERE sid=?", (sid,)).fetchone()
                if not existing:
                    new_sessions.append(session)
                elif same(existing, session, session_compare):
                    counts["skipped"] += 1
                else:
                    raise ConflictError(f"Session id conflict: {sid}")

            pending_workbenches: list[dict[str, Any]] = []
            for profile, workbench in workbench_rows.items():
                expected = {
                    "open_card_ids": workbench.get("open_card_ids") or [],
                    "active_card_id": workbench.get("active_card_id"),
                    "open_tab_refs": workbench.get("open_tab_refs") or [],
                    "active_tab_ref": workbench.get("active_tab_ref"),
                    "reader_by_card": workbench.get("reader_by_card") or {},
                    "revision": int(workbench.get("revision") or 0),
                    "updated_at": str(workbench.get("updated_at") or _now()),
                }
                existing = con.execute(
                    "SELECT * FROM workbench_state WHERE profile=?", (profile,)
                ).fetchone()
                if existing:
                    actual = {
                        "open_card_ids": _loads(existing["open_card_ids"], []),
                        "active_card_id": existing["active_card_id"],
                        "open_tab_refs": _loads(existing["open_tab_refs"], []),
                        "active_tab_ref": existing["active_tab_ref"],
                        "reader_by_card": _loads(existing["reader_json"], {}),
                        "revision": int(existing["revision"]),
                        "updated_at": existing["updated_at"],
                    }
                    if actual == expected:
                        counts["skipped"] += 1
                        continue
                    is_empty_default = (
                        profile == "default" and not actual["open_tab_refs"]
                        and not actual["reader_by_card"] and actual["revision"] == 0
                    )
                    if not is_empty_default:
                        raise ConflictError(f"Workbench conflict: {profile}")
                pending_workbenches.append({"profile": profile, **expected})

            new_overrides: list[dict[str, Any]] = []
            for key, override in override_rows.items():
                existing = con.execute(
                    "SELECT * FROM resource_overrides WHERE card_id=? AND resource_id=?", key
                ).fetchone()
                if not existing:
                    new_overrides.append(override)
                elif same(existing, override, override_compare):
                    counts["skipped"] += 1
                else:
                    raise ConflictError(
                        f"Resource override conflict: {key[0]} / {key[1]}")

            new_dependency_overrides: list[dict[str, Any]] = []
            for key, override in dependency_override_rows.items():
                existing = con.execute(
                    "SELECT * FROM resource_dependency_overrides "
                    "WHERE card_id=? AND dependent_resource_id=? "
                    "AND prerequisite_resource_id=?", key,
                ).fetchone()
                if not existing:
                    new_dependency_overrides.append(override)
                elif same(existing, override, dependency_override_compare):
                    counts["skipped"] += 1
                else:
                    raise ConflictError(
                        "Resource dependency override conflict: "
                        f"{key[0]} / {key[1]} / {key[2]}")

            if dry_run:
                return {
                    "ok": True, "dry_run": True,
                    "cards": len(new_cards), "sessions": len(new_sessions),
                    "workbenches": len(pending_workbenches),
                    "resource_overrides": len(new_overrides),
                    "resource_dependency_overrides": len(new_dependency_overrides),
                    "skipped": counts["skipped"],
                }

            # Break parent/current-session cycles while the related rows land,
            # then restore the exact portable relationships below.
            for card in new_cards:
                con.execute(
                    "INSERT INTO cards"
                    "(id,name,agent,cwd,parent_id,worktree,work_state,current_session_id,"
                    "current_attempt_id,generation,legacy_token,created_at,updated_at) "
                    "VALUES(?,?,?,?,NULL,?, ?,NULL,NULL,?,NULL,?,?)",
                    (card["id"], str(card.get("name") or ""),
                     str(card.get("agent") or "claude"), str(card.get("cwd") or ""),
                     card.get("worktree"), card["work_state"],
                     max(0, int(card.get("generation") or 0)),
                     _iso(card.get("created_at")), _iso(card.get("updated_at"))),
                )
                counts["cards"] += 1
            for card in new_cards:
                con.execute(
                    "UPDATE cards SET parent_id=? WHERE id=?",
                    (card.get("parent_id"), card["id"]),
                )
            for session in new_sessions:
                con.execute(
                    "INSERT INTO sessions"
                    "(sid,card_id,ordinal,agent,source,transcript_path,started_at,ended_at) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (session["sid"], session["card_id"], int(session.get("ordinal") or 0),
                     str(session.get("agent") or "claude"), session["source"],
                     session.get("transcript_path"), _iso(session.get("started_at")),
                     _iso(session["ended_at"]) if session.get("ended_at") else None),
                )
                counts["sessions"] += 1
            for card in new_cards:
                con.execute(
                    "UPDATE cards SET current_session_id=? WHERE id=?",
                    (card.get("current_session_id"), card["id"]),
                )
            for workbench in pending_workbenches:
                con.execute(
                    "INSERT INTO workbench_state"
                    "(profile,open_card_ids,active_card_id,open_tab_refs,active_tab_ref,"
                    "reader_json,revision,updated_at) VALUES(?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(profile) DO UPDATE SET "
                    "open_card_ids=excluded.open_card_ids,"
                    "active_card_id=excluded.active_card_id,"
                    "open_tab_refs=excluded.open_tab_refs,"
                    "active_tab_ref=excluded.active_tab_ref,"
                    "reader_json=excluded.reader_json,revision=excluded.revision,"
                    "updated_at=excluded.updated_at",
                    (workbench["profile"], _json(workbench["open_card_ids"]),
                     workbench["active_card_id"], _json(workbench["open_tab_refs"]),
                     workbench["active_tab_ref"], _json(workbench["reader_by_card"]),
                     workbench["revision"], workbench["updated_at"]),
                )
                counts["workbenches"] += 1
            for override in new_overrides:
                con.execute(
                    "INSERT INTO resource_overrides"
                    "(card_id,resource_id,hidden,title,pinned,revision,updated_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (override["card_id"], override["resource_id"],
                     int(bool(override.get("hidden"))), override.get("title"),
                     int(bool(override.get("pinned"))),
                     max(1, int(override.get("revision") or 1)),
                     _iso(override.get("updated_at"))),
                )
                counts["resource_overrides"] += 1
            for override in new_dependency_overrides:
                con.execute(
                    "INSERT INTO resource_dependency_overrides"
                    "(card_id,dependent_resource_id,prerequisite_resource_id,"
                    "decision,reason,revision,updated_at) VALUES(?,?,?,?,?,?,?)",
                    (
                        override["card_id"], override["dependent_resource_id"],
                        override["prerequisite_resource_id"], override["decision"],
                        override.get("reason"),
                        max(1, int(override.get("revision") or 1)),
                        _iso(override.get("updated_at")),
                    ),
                )
                counts["resource_dependency_overrides"] += 1
            self._event(
                con, "PackImported", card_id=None,
                payload={"import_id": import_id, **counts},
                event_id=(f"pack-import::{import_id}" if import_id else None),
            )
        return {"ok": True, **counts}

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
        if card.get("current_session_id"):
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
            "attention_phase": (card.get("attention") or {}).get("phase") or "unknown",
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

    def session_card_map(self) -> dict[str, str]:
        """Return every Session alias mapped to its stable Card identity."""
        self.initialize()
        with self.connection() as con:
            return {
                str(row["sid"]): str(row["card_id"])
                for row in con.execute("SELECT sid,card_id FROM sessions")
            }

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
            tables = ("cards", "sessions", "launch_attempts", "terminal_instances",
                      "terminal_runtime", "terminal_adapter_instances",
                      "terminal_holder_instances",
                      "attention", "resource_overrides",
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
                "SELECT r.identity_key,r.card_id,r.generation,"
                "c.generation AS card_generation FROM terminal_runtime r "
                "LEFT JOIN cards c ON c.id=r.card_id "
                "WHERE r.kind='card' AND "
                "(c.id IS NULL OR r.generation != c.generation)"
            ):
                errors.append({"code": "terminal_runtime_generation", **dict(row)})
            for row in con.execute(
                "SELECT identity_key,kind,card_id FROM terminal_runtime "
                "WHERE (kind='card' AND card_id IS NULL) "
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
                "WHERE c.work_state='deleted'"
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
                "WHERE c.work_state='deleted' "
                "AND h.state IN ('reserved','active')"
            ):
                errors.append({"code": "deleted_card_holder", **dict(row)})
            for row in con.execute(
                "SELECT a.card_id,a.id AS adapter_id,a.pid,a.port,a.state "
                "FROM terminal_adapter_instances a "
                "JOIN cards c ON c.id=a.card_id "
                "WHERE c.runtime_policy='hibernated' AND c.work_state!='deleted' "
                "AND a.state IN ('reserved','active','retiring')"
            ):
                errors.append({"code": "hibernated_card_adapter", **dict(row)})
            for row in con.execute(
                "SELECT h.card_id,h.id AS holder_id,h.holder_kind,"
                "h.holder_namespace,h.holder_name,h.state "
                "FROM terminal_holder_instances h "
                "JOIN cards c ON c.id=h.card_id "
                "WHERE c.runtime_policy='hibernated' AND c.work_state!='deleted' "
                "AND h.state IN ('reserved','active')"
            ):
                errors.append({"code": "hibernated_card_holder", **dict(row)})
            wb = self._workbench_row(con, "default")
            known = {row[0] for row in con.execute("SELECT id FROM cards")}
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
            work_state = "deleted" if cid in deleted_ids else (
                "parked" if cid in parked_ids else spec.get("work_state", "active"))
            con.execute(
                "INSERT INTO cards"
                "(id,name,agent,cwd,parent_id,worktree,work_state,generation,legacy_token,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,0,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "name=CASE WHEN cards.name='' THEN excluded.name ELSE cards.name END,"
                "agent=excluded.agent,cwd=CASE WHEN cards.cwd='' THEN excluded.cwd ELSE cards.cwd END,"
                "parent_id=COALESCE(cards.parent_id,excluded.parent_id),"
                "worktree=COALESCE(cards.worktree,excluded.worktree),"
                "legacy_token=COALESCE(cards.legacy_token,excluded.legacy_token),updated_at=excluded.updated_at",
                (cid, spec.get("name") or "", spec.get("agent") or "claude",
                 spec.get("cwd") or "", None, spec.get("worktree"), work_state,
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
            con.execute("UPDATE cards SET current_session_id=? WHERE id=?", (sid, cid))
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
            observed = _iso(rec.get("updated_at"))
            phase_since = _iso(rec.get("status_since") or observed)
            con.execute(
                "INSERT INTO attention"
                "(card_id,sid,phase,reason,unread,phase_since,observed_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(card_id) DO UPDATE SET sid=excluded.sid,phase=excluded.phase,"
                "reason=excluded.reason,unread=excluded.unread,"
                "phase_since=excluded.phase_since,observed_at=excluded.observed_at,"
                "updated_at=excluded.updated_at",
                (cid, sid, phase, rec.get("reason"), int(phase == "done_unread"),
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

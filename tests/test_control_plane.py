"""DD-048 transactional control-plane invariants."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import threading
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))

import _control_plane as control_plane  # noqa: E402
from _control_plane import (  # noqa: E402
    ConflictError,
    ControlPlaneError,
    InvalidTransitionError,
    SCHEMA_VERSION,
    StaleGenerationError,
    StaleRevisionError,
    Store,
    import_legacy,
    import_reader_state,
    import_terminal_runtime,
)


@pytest.fixture
def store(tmp_path):
    value = Store(tmp_path / "control-plane.sqlite")
    value.initialize()
    return value


def test_schema_initializes_with_wal_and_one_default_workbench(store):
    with store.connect() as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert con.execute("SELECT COUNT(*) FROM workbench_state").fetchone()[0] == 1
    assert store.audit()["ok"] is True


def test_v12_migration_adds_typed_system_tab_activity(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    store.initialize()
    with store.transaction() as con:
        con.execute("DROP TABLE system_tab_activity")
        con.execute("PRAGMA user_version=12")

    with pytest.raises(ControlPlaneError, match="requires explicit migration"):
        store.initialize()
    store.initialize(allow_migrate=True)

    with store.connection() as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert con.execute(
            "SELECT COUNT(*) FROM system_tab_activity"
        ).fetchone()[0] == 0


def test_project_layout_is_revisioned_user_override_and_can_reset(store):
    before = store.workbench()
    moved = store.apply_project_layout(
        project_key="hsf", tier="main",
        main_order=["hsf"], side_order=["stray", "personal"],
        expected_revision=before["revision"], event_id="layout::move",
    )
    assert moved["project_layout"] == {
        "tiers": {"hsf": "main"},
        "orders": {"main": ["hsf"], "side": ["stray", "personal"]},
    }
    assert moved["revision"] == before["revision"] + 1
    reordered = store.apply_project_layout(
        main_order=["hsf"], side_order=["personal", "stray"],
        expected_revision=moved["revision"], event_id="layout::reorder",
    )
    assert reordered["project_layout"]["tiers"] == {"hsf": "main"}
    assert reordered["project_layout"]["orders"]["side"] == ["personal", "stray"]
    with pytest.raises(StaleRevisionError):
        store.apply_project_layout(
            project_key="stray", tier="side",
            expected_revision=before["revision"],
        )
    reset = store.apply_project_layout(
        reset=True, expected_revision=reordered["revision"], event_id="layout::reset")
    assert reset["project_layout"] == {}


def test_first_real_title_finalizes_only_the_creation_placeholder(store):
    created = store.create_card(
        name="hsfops-openapi-v2", idempotency_key="initial-name")
    card_id = created["card_id"]
    before = store.card(card_id)

    assert store.finalize_initial_name(
        card_id, expected_name="hsfops-openapi-v2",
        name="HSF OpenAPI v2 启动", event_id="initial-name::card",
    ) is True
    renamed = store.card(card_id)
    assert renamed["name"] == "HSF OpenAPI v2 启动"
    assert renamed["revision"] == before["revision"] + 1
    assert [event["type"] for event in store.events(card_id)].count(
        "CardInitialNameFinalized") == 1

    # Later summaries and retries cannot keep auto-renaming the stable Card.
    assert store.finalize_initial_name(
        card_id, expected_name="hsfops-openapi-v2",
        name="另一个 AI 标题", event_id="initial-name::another",
    ) is False
    assert store.card(card_id)["name"] == "HSF OpenAPI v2 启动"


def test_initial_title_never_overwrites_a_user_changed_name(store):
    created = store.create_card(name="用户命名", idempotency_key="user-name")
    assert store.finalize_initial_name(
        created["card_id"], expected_name="创建占位名", name="AI 标题",
    ) is False
    assert store.card(created["card_id"])["name"] == "用户命名"


def test_repeated_read_operations_close_every_sqlite_connection(store, monkeypatch):
    """The stdlib connection context manager commits but does not close."""
    real_connect = control_plane.sqlite3.connect
    opened = []

    class TrackingConnection(sqlite3.Connection):
        was_closed = False

        def close(self):
            self.was_closed = True
            super().close()

    def tracking_connect(*args, **kwargs):
        kwargs["factory"] = TrackingConnection
        con = real_connect(*args, **kwargs)
        opened.append(con)
        return con

    monkeypatch.setattr(control_plane.sqlite3, "connect", tracking_connect)
    for _ in range(10):
        store.workbench()
        store.workbench_terminal_projection()
        store.cards()
        store.terminal_runtimes()
        store.snapshot()
        store.audit()

    assert opened
    assert all(con.was_closed for con in opened)


def test_existing_schema_requires_explicit_migration_and_interrupted_additive_migration_recovers(
        tmp_path):
    path = tmp_path / "control-plane.sqlite"
    current = Store(path)
    current.initialize()
    with current.connect() as con:
        con.execute(
            "UPDATE workbench_state SET open_card_ids=?,active_card_id=?,"
            "open_tab_refs=?,active_tab_ref=?",
            ('["card::old"]', "card::old",
             '["chat::codex","card::old"]', "chat::codex"),
        )
        # Reproduce the production incident: a newer helper added compatible
        # columns, then the running old serve still needed the v1 version gate.
        con.execute("PRAGMA user_version=1")

    newer = Store(path)
    with pytest.raises(ControlPlaneError, match="explicit migration"):
        newer.initialize()
    with newer.connect() as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 1
        row = con.execute(
            "SELECT open_card_ids,open_tab_refs FROM workbench_state"
        ).fetchone()
        assert row["open_card_ids"] == '["card::old"]'

    newer.initialize(allow_migrate=True)
    with newer.connect() as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        row = con.execute(
            "SELECT open_card_ids,active_card_id,open_tab_refs,active_tab_ref "
            "FROM workbench_state"
        ).fetchone()
        # DD-059 migration prunes Card refs that have no surviving Card row;
        # otherwise a deleted/unknown card can reappear on the next render.
        assert json.loads(row["open_tab_refs"]) == ["chat::codex"]
        assert row["active_tab_ref"] == "chat::codex"


def test_v2_attention_migration_separates_phase_clock_from_causal_watermark(tmp_path):
    path = tmp_path / "control-plane.sqlite"
    store = Store(path)
    card = store.create_card(idempotency_key="create-v2")
    with store.connect() as con:
        con.execute("DROP TABLE attention")
        con.execute(
            "CREATE TABLE attention ("
            "card_id TEXT PRIMARY KEY REFERENCES cards(id) ON DELETE CASCADE,"
            "sid TEXT REFERENCES sessions(sid) ON DELETE SET NULL,"
            "phase TEXT NOT NULL DEFAULT 'unknown',reason TEXT,"
            "unread INTEGER NOT NULL DEFAULT 0,updated_at TEXT NOT NULL)")
        con.execute(
            "INSERT INTO attention(card_id,phase,updated_at) VALUES(?,?,?)",
            (card["card_id"], "running", "2026-07-30T01:02:03.000000Z"),
        )
        con.execute("PRAGMA user_version=2")

    with pytest.raises(ControlPlaneError, match="explicit migration"):
        store.initialize()
    store.initialize(allow_migrate=True)
    with store.connect() as con:
        row = con.execute("SELECT * FROM attention").fetchone()
        assert row["phase_since"] == "2026-07-30T01:02:03.000000Z"
        assert row["observed_at"] == "2026-07-30T01:02:03.000000Z"
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


def test_v3_reader_migration_adds_typed_resource_overrides(tmp_path):
    path = tmp_path / "control-plane.sqlite"
    store = Store(path)
    store.initialize()
    with store.connect() as con:
        con.execute("DROP TABLE resource_overrides")
        con.execute("PRAGMA user_version=3")

    with pytest.raises(ControlPlaneError, match="explicit migration"):
        store.initialize()
    store.initialize(allow_migrate=True)
    with store.connect() as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert con.execute(
            "SELECT COUNT(*) FROM sqlite_master "
            "WHERE type='table' AND name='resource_overrides'"
        ).fetchone()[0] == 1
        assert "map_excluded" in {
            row["name"] for row in con.execute(
                "PRAGMA table_info(resource_overrides)")
        }


def test_v9_delivery_map_migration_adds_dependency_overrides(tmp_path):
    path = tmp_path / "control-plane.sqlite"
    store = Store(path)
    store.initialize()
    with store.connect() as con:
        con.execute("DROP TABLE resource_dependency_overrides")
        con.execute("PRAGMA user_version=9")

    with pytest.raises(ControlPlaneError, match="explicit migration"):
        store.initialize()
    store.initialize(allow_migrate=True)
    with store.connect() as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert con.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
            "AND name='resource_dependency_overrides'"
        ).fetchone()[0] == 1


def test_v4_terminal_migration_adds_separate_runtime_registry(tmp_path):
    path = tmp_path / "control-plane.sqlite"
    store = Store(path)
    store.initialize()
    with store.connect() as con:
        con.execute("DROP TABLE terminal_runtime")
        con.execute("PRAGMA user_version=4")

    with pytest.raises(ControlPlaneError, match="explicit migration"):
        store.initialize()
    store.initialize(allow_migrate=True)
    with store.connect() as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert con.execute(
            "SELECT COUNT(*) FROM sqlite_master "
            "WHERE type='table' AND name='terminal_runtime'"
        ).fetchone()[0] == 1


def test_v5_adapter_migration_seeds_exact_current_process_ownership(tmp_path):
    path = tmp_path / "control-plane.sqlite"
    store = Store(path)
    launch = store.create_card(
        agent="codex", idempotency_key="adapter-migration",
        launch_token="new-adapter-migration",
    )
    store.sync_terminal_runtime({
        "new-adapter-migration": {
            "kind": "card", "card_id": launch["card_id"],
            "generation": launch["generation"],
            "route_key": "new-adapter-migration",
            "pid": 101, "port": 8101, "spawned_at": 1.0,
        },
    })
    with store.connect() as con:
        con.execute("DELETE FROM terminal_adapter_instances")
        con.execute(
            "UPDATE terminal_runtime SET adapter_id=NULL "
            "WHERE identity_key='new-adapter-migration'"
        )
        con.execute("PRAGMA user_version=5")

    with pytest.raises(ControlPlaneError, match="explicit migration"):
        store.initialize()
    store.initialize(allow_migrate=True)

    runtime = store.terminal_runtime("new-adapter-migration")
    assert runtime["adapter_id"].startswith("adapter::migrated::")
    adapters = store.terminal_adapters()
    assert len(adapters) == 1
    assert adapters[0]["pid"] == 101
    assert adapters[0]["port"] == 8101
    assert adapters[0]["state"] == "active"


def test_v6_holder_migration_adds_empty_ledger_without_guessing_history(tmp_path):
    path = tmp_path / "control-plane.sqlite"
    store = Store(path)
    launch = store.create_card(
        agent="codex", idempotency_key="holder-migration",
        launch_token="new-holder-migration",
    )
    store.sync_terminal_runtime({
        "new-holder-migration": {
            "kind": "card", "card_id": launch["card_id"],
            "generation": launch["generation"],
            "route_key": "new-holder-migration", "holder": "tmux",
            "holder_namespace": "migration-socket", "name": "stray-migrated",
            "pid": 101, "port": 8101, "spawned_at": 1.0,
        },
    })
    with store.connect() as con:
        con.execute("UPDATE terminal_runtime SET holder_id=NULL")
        con.execute("DELETE FROM terminal_holder_instances")
        con.execute("DROP TABLE terminal_holder_instances")
        con.execute("PRAGMA user_version=6")

    with pytest.raises(ControlPlaneError, match="explicit migration"):
        store.initialize()
    store.initialize(allow_migrate=True)

    with store.connect() as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        columns = {
            row["name"] for row in con.execute(
                "PRAGMA table_info(terminal_runtime)"
            )
        }
        assert {"holder_id", "holder_namespace"} <= columns
    # Migration has no process evidence and therefore never fabricates
    # destructive authority from the old current projection.
    assert store.terminal_holders() == []


def test_v7_runtime_policy_migration_converges_archived_card(tmp_path):
    path = tmp_path / "control-plane.sqlite"
    store = Store(path)
    launch = store.create_card(
        idempotency_key="runtime-policy-migration",
        launch_token="new-runtime-policy-migration",
    )
    store.set_work_state(launch["card_id"], "completed")
    with store.connect() as con:
        con.execute("ALTER TABLE cards DROP COLUMN runtime_policy")
        con.execute("PRAGMA user_version=7")

    with pytest.raises(ControlPlaneError, match="explicit migration"):
        store.initialize()
    store.initialize(allow_migrate=True)

    card = store.card(launch["card_id"])
    assert card["work_state"] == "archived"
    assert card["agent_activity"] is None
    assert card["runtime_policy"] == "hibernated"


def test_v10_lifecycle_migration_prunes_unknown_workbench_references(tmp_path):
    path = tmp_path / "control-plane.sqlite"
    store = Store(path)
    live = store.create_card(
        idempotency_key="v10-workbench-live",
        launch_token="v10-workbench-live-token",
    )["card_id"]
    with store.connect() as con:
        con.execute(
            "UPDATE workbench_state SET open_card_ids=?,active_card_id=?,"
            "open_tab_refs=?,active_tab_ref=?,reader_json=? "
            "WHERE profile='default'",
            (
                json.dumps([live, "card::missing"]), "card::missing",
                json.dumps(["chat::codex", live, "card::missing"]),
                "card::missing",
                json.dumps({
                    live: {"open": ["live-doc"], "active": "live-doc"},
                    "card::missing": {
                        "open": ["ghost-doc"], "active": "ghost-doc",
                    },
                }),
            ),
        )
        con.execute("PRAGMA user_version=10")

    with pytest.raises(ControlPlaneError, match="explicit migration"):
        store.initialize()
    store.initialize(allow_migrate=True)

    workbench = store.workbench()
    assert workbench["open_card_ids"] == [live]
    assert workbench["open_tab_refs"] == ["chat::codex", live]
    assert workbench["active_card_id"] == live
    assert workbench["active_tab_ref"] == live
    assert set(workbench["reader_by_card"]) == {live}
    assert store.audit()["ok"] is True


def test_terminal_runtime_is_revisioned_and_rejects_stale_card_generation(store):
    launch = store.create_card(
        agent="codex", idempotency_key="runtime-card", launch_token="new-runtime",
    )
    entry = {
        "kind": "card", "card_id": launch["card_id"],
        "generation": launch["generation"], "terminal_id": "terminal::runtime",
        "route_key": "new-runtime", "holder": "tmux", "name": "stray-new-runt",
        "agent": "codex", "pid": 101, "port": 8101, "spawned_at": 1.0,
        "new_card": True,
    }

    first = store.sync_terminal_runtime({"new-runtime": entry})["new-runtime"]
    same = store.sync_terminal_runtime({
        "new-runtime": {**entry, "interactive": True},
    })["new-runtime"]
    replaced = store.sync_terminal_runtime({
        "new-runtime": {**entry, "pid": 102, "port": 8102},
    })["new-runtime"]

    assert first["revision"] == 1
    assert same["revision"] == 1
    assert same["interactive"] is True
    assert replaced["revision"] == 2
    assert store.terminal_runtime("new-runtime")["pid"] == 102

    with store.connect() as con:
        con.execute(
            "UPDATE cards SET generation=generation+1 WHERE id=?",
            (launch["card_id"],),
        )
    with pytest.raises(StaleGenerationError):
        store.sync_terminal_runtime({"new-runtime": entry})


def test_terminal_adapter_ledger_retains_superseded_process_authority(store):
    launch = store.create_card(
        agent="codex", idempotency_key="adapter-ledger",
        launch_token="new-adapter-ledger",
    )
    base = {
        "kind": "card", "card_id": launch["card_id"],
        "generation": launch["generation"], "route_key": "new-adapter-ledger",
        "agent": "codex", "spawned_at": 1.0,
    }
    first = store.sync_terminal_runtime({
        "new-adapter-ledger": {
            **base, "adapter_id": "adapter::one", "pid": 101, "port": 8101,
        },
    })["new-adapter-ledger"]
    second = store.sync_terminal_runtime({
        "new-adapter-ledger": {
            **base, "adapter_id": "adapter::two", "pid": 102, "port": 8102,
        },
    })["new-adapter-ledger"]

    assert first["adapter_id"] == "adapter::one"
    assert second["adapter_id"] == "adapter::two"
    assert second["revision"] == first["revision"] + 1
    adapters = {row["id"]: row for row in store.terminal_adapters()}
    assert adapters["adapter::one"]["state"] == "retiring"
    assert adapters["adapter::two"]["state"] == "active"
    assert store.authorize_terminal_adapter_stop(
        "adapter::one", route_key="new-adapter-ledger", pid=101, port=8101,
    ) == (True, "authorized")

    rekeyed = store.sync_terminal_runtime({
        "session-one": {
            **base, "adapter_id": "adapter::two", "pid": 102, "port": 8102,
        },
    })["session-one"]
    assert rekeyed["route_key"] == "new-adapter-ledger"
    assert store.terminal_runtime("new-adapter-ledger")["identity_key"] == "session-one"
    assert {
        row["id"]: row["identity_key"] for row in store.terminal_adapters()
    }["adapter::two"] == "session-one"

    store.sync_terminal_runtime({})
    adapters = {row["id"]: row for row in store.terminal_adapters()}
    assert adapters["adapter::two"]["state"] == "retiring"
    assert store.finish_terminal_adapter(
        "adapter::one", state="stopped", reason="test replacement",
    ) is True
    assert {
        row["id"]: row["state"] for row in store.terminal_adapters()
    }["adapter::one"] == "stopped"


def test_terminal_holder_ledger_survives_rekey_and_projection_close(store):
    launch = store.create_card(
        agent="codex", idempotency_key="holder-ledger",
        launch_token="new-holder-ledger",
    )
    base = {
        "kind": "card", "card_id": launch["card_id"],
        "generation": launch["generation"], "route_key": "new-holder-ledger",
        "holder": "tmux", "holder_namespace": "isolated-socket",
        "name": "stray-holder-ledger", "agent": "codex",
        "pid": 101, "port": 8101, "spawned_at": 1.0,
    }
    first = store.sync_terminal_runtime({
        "new-holder-ledger": base,
    })["new-holder-ledger"]
    holder_id = first["holder_id"]

    rekeyed = store.sync_terminal_runtime({
        "session-holder": {
            **base, "route_key": "session-holder",
            "session_id": "session-holder",
        },
    })["session-holder"]
    assert rekeyed["holder_id"] == holder_id
    holder = store.terminal_holders()[0]
    assert holder["identity_key"] == "session-holder"
    assert holder["route_key"] == "new-holder-ledger"
    assert holder["session_id"] == "session-holder"
    assert holder["state"] == "active"

    store.sync_terminal_runtime({})
    assert store.terminal_runtime("new-holder-ledger") is None
    assert store.authorize_terminal_holder_stop(
        holder_id, holder_kind="tmux", holder_namespace="isolated-socket",
        holder_name="stray-holder-ledger",
    ) == (True, "authorized")
    assert store.authorize_terminal_holder_stop(
        holder_id, holder_kind="tmux", holder_namespace="wrong-socket",
        holder_name="stray-holder-ledger",
    ) == (False, "holder_changed")
    assert store.finish_terminal_holder(
        holder_id, state="stopped", reason="test exact holder close",
    ) is True
    assert store.terminal_holders()[0]["state"] == "stopped"


def test_terminal_rollover_converges_current_identity_and_old_route(store):
    launch = store.create_card(
        agent="codex", idempotency_key="rollover-route",
        launch_token="rollover-launch",
    )
    holder = {
        "kind": "card", "card_id": launch["card_id"],
        "generation": launch["generation"], "holder": "tmux",
        "holder_namespace": "isolated-socket", "name": "stray-rollover",
        "agent": "codex", "spawned_at": 1.0,
    }
    old = store.sync_terminal_runtime({
        "old-sid": {
            **holder, "route_key": "old-route", "session_id": "old-sid",
            "adapter_id": "adapter::rollover", "pid": 101, "port": 8101,
        },
    })["old-sid"]
    # Reproduce the interrupted handoff found in production: a holder-only row
    # already owns the new SID while the adapter row still owns the old route.
    store.sync_terminal_runtime({
        "old-sid": {
            **holder, "route_key": "old-route", "session_id": "new-sid",
            "holder_id": old["holder_id"], "adapter_id": "adapter::rollover",
            "pid": 101, "port": 8101,
        },
        "new-sid": {
            **holder, "route_key": "new-sid", "session_id": "new-sid",
            "holder_id": old["holder_id"], "pid": None, "port": None,
            "adapter_status": "disconnected",
        },
    })

    written = store.sync_terminal_runtime({
        "new-sid": {
            **holder, "route_key": "old-route", "session_id": "new-sid",
            "holder_id": old["holder_id"], "adapter_id": "adapter::rollover",
            "pid": 101, "port": 8101,
        },
    })

    assert list(written) == ["new-sid"]
    assert written["new-sid"]["route_key"] == "old-route"
    assert written["new-sid"]["adapter_id"] == "adapter::rollover"
    assert [row["identity_key"] for row in store.terminal_runtimes()] == ["new-sid"]
    assert store.audit()["ok"] is True


def test_terminal_holder_exact_process_cannot_be_claimed_by_two_cards(store):
    one = store.create_card(
        agent="codex", idempotency_key="holder-one", launch_token="holder-one",
    )
    two = store.create_card(
        agent="codex", idempotency_key="holder-two", launch_token="holder-two",
    )
    store.sync_terminal_runtime({
        "holder-one": {
            "kind": "card", "card_id": one["card_id"],
            "generation": one["generation"], "route_key": "holder-one",
            "holder": "tmux", "holder_namespace": "shared-socket",
            "name": "stray-shared", "pid": 101, "port": 8101,
        },
    })
    with pytest.raises(ConflictError, match="holder identity changed"):
        store.sync_terminal_runtime({
            "holder-two": {
                "kind": "card", "card_id": two["card_id"],
                "generation": two["generation"], "route_key": "holder-two",
                "holder": "tmux", "holder_namespace": "shared-socket",
                "name": "stray-shared", "pid": 102, "port": 8102,
            },
        })


def test_terminal_runtime_supports_chat_without_creating_a_card(store):
    written = store.sync_terminal_runtime({
        "chat-sid": {
            "kind": "chat", "route_key": "new-chat-token",
            "session_id": "chat-sid", "holder": "tmux",
            "name": "stray-new-chat", "agent": "codex",
            "pid": 201, "port": 8201,
        },
    })

    assert written["chat-sid"]["card_id"] is None
    assert store.terminal_runtime("new-chat-token")["identity_key"] == "chat-sid"
    assert store.snapshot()["counts"]["cards"] == 0
    assert store.audit()["ok"] is True


def test_typed_chat_activity_is_durable_without_creating_a_card(store):
    assert store.bind_system_tab_session(
        "chat::codex", "new-chat-token",
        observed_at="2026-08-27T08:00:00.000000Z",
    ) is True
    initial = store.system_tab_activity("chat::codex")
    assert initial["phase"] == "idle"
    assert initial["session_id"] == "new-chat-token"

    assert store.record_system_tab_activity(
        tab_ref="chat::codex", session_id="chat-sid", phase="running",
        observed_at="2026-08-27T08:00:02.000000Z",
        event_id="chat-prompt",
    ) is True
    # A delayed older Hook cannot roll the typed session backwards.
    assert store.record_system_tab_activity(
        tab_ref="chat::codex", session_id="chat-sid",
        phase="done_unread",
        observed_at="2026-08-27T08:00:01.000000Z",
        event_id="chat-stale-stop",
    ) is False
    assert store.bind_system_tab_session(
        "chat::codex", "new-chat-token",
        observed_at="2026-08-27T08:00:01.500000Z",
    ) is False
    # Token -> SID binding preserves the already-committed activity.
    assert store.bind_system_tab_session(
        "chat::codex", "chat-sid",
        observed_at="2026-08-27T08:00:03.000000Z",
    ) is False
    current = store.system_tab_activity("chat::codex")
    assert current["phase"] == "running"
    assert current["session_id"] == "chat-sid"

    assert store.record_system_tab_activity(
        tab_ref="chat::codex", session_id="chat-sid",
        phase="done_unread", observed_at="2026-08-27T08:00:04.000000Z",
        event_id="chat-complete",
    ) is True
    acknowledged = store.acknowledge_system_tab_activity(
        "chat::codex", "chat-sid",
        observed_at="2026-08-27T08:00:05.000000Z",
    )
    assert acknowledged["phase"] == "needs_user"
    assert acknowledged["reason"] == "next_step"
    # A late completion from before the acknowledgement cannot make the result
    # unread again; a different/stale public identity cannot acknowledge it.
    assert store.record_system_tab_activity(
        tab_ref="chat::codex", session_id="chat-sid",
        phase="done_unread", observed_at="2026-08-27T08:00:04.500000Z",
        event_id="chat-stale-complete-after-ack",
    ) is False
    assert store.acknowledge_system_tab_activity(
        "chat::codex", "old-chat-token",
        observed_at="2026-08-27T08:00:06.000000Z",
    )["phase"] == "needs_user"
    assert store.snapshot()["counts"]["cards"] == 0
    assert store.snapshot()["counts"]["system_tab_activity"] == 1
    assert store.audit()["ok"] is True


def test_create_card_is_one_atomic_idempotent_command(store):
    first = store.create_card(
        name="修复恢复竞态", agent="codex", cwd="/repo",
        idempotency_key="http-request-1", launch_token="new-token-1",
    )
    repeated = store.create_card(
        name="重复提交不应覆盖", agent="claude", cwd="/other",
        idempotency_key="http-request-1", launch_token="other-token",
    )

    assert first["created"] is True
    assert repeated == {**first, "created": False}
    card = store.card(first["card_id"])
    assert card["name"] == "修复恢复竞态"
    assert card["agent"] == "codex"
    assert card["generation"] == 1
    assert card["current_attempt_id"] == first["attempt_id"]
    assert card["attempts"][0]["phase"] == "queued"
    assert store.workbench()["open_card_ids"] == [first["card_id"]]
    assert store.workbench()["active_card_id"] == first["card_id"]
    assert store.snapshot()["counts"]["cards"] == 1


def test_create_rolls_back_card_attempt_and_tab_together(store):
    with pytest.raises(Exception):
        store.create_card(
            name="坏子卡", parent_id="card::missing", idempotency_key="bad-parent",
        )
    snapshot = store.snapshot()
    assert snapshot["counts"]["cards"] == 0
    assert snapshot["counts"]["launch_attempts"] == 0
    assert snapshot["workbench"]["open_card_ids"] == []


def test_card_work_state_is_transactional_idempotent_and_closes_workbench(store):
    created = store.create_card(
        name="生命周期卡", idempotency_key="create-lifecycle",
    )
    card_id = created["card_id"]

    parked = store.set_work_state(
        card_id, "parked", event_id="command::park",
    )
    assert parked["work_state"] == "snoozed"
    assert parked["runtime_policy"] == "hibernated"
    assert store.workbench()["open_card_ids"] == []
    assert [event["type"] for event in store.events(card_id)].count("CardSnoozed") == 1

    # Retrying the same command is a no-op and cannot duplicate the audit row.
    repeated = store.set_work_state(
        card_id, "parked", event_id="command::park",
    )
    assert repeated["work_state"] == "snoozed"
    assert [event["type"] for event in store.events(card_id)].count("CardSnoozed") == 1

    confirmed = store.set_work_state(
        card_id, "parked", event_id="command::park-while-parked",
    )
    assert confirmed["work_state"] == "snoozed"
    store.set_work_state(card_id, "active", close_workbench=False)
    assert store.card(card_id)["work_state"] == "active"
    assert store.card(card_id)["runtime_policy"] == "active"
    delayed_retry = store.set_work_state(
        card_id, "parked", event_id="command::park-while-parked",
    )
    assert delayed_retry["work_state"] == "active"
    with pytest.raises(StaleGenerationError):
        store.set_work_state(
            card_id, "archived", expected_generation=2,
            event_id="command::stale-archive",
        )
    archived = store.set_work_state(
        card_id, "archived", expected_generation=1,
        event_id="command::archive",
    )
    assert archived["work_state"] == "archived"
    assert store.events(card_id)[-1]["generation"] == 1
    deleted = store.set_work_state(
        card_id, "deleted", event_id="command::delete")
    assert deleted["deleted_at"]
    with pytest.raises(InvalidTransitionError):
        store.set_work_state(card_id, "active", event_id="command::bad-cancel-delete")
    replayed_begin = store.set_work_state(
        card_id, "deleting", event_id="command::delete-begin-retry",
    )
    assert replayed_begin["deleted_at"] == deleted["deleted_at"]
    with pytest.raises(InvalidTransitionError):
        store.set_work_state(card_id, "active", event_id="command::bad-restore")
    with pytest.raises(ValueError):
        store.set_work_state(card_id, "made-up")
    with pytest.raises(KeyError):
        store.set_work_state("card::missing", "archived")


def test_concurrent_duplicate_create_has_one_card_and_attempt(store):
    results = []
    errors = []

    def create():
        try:
            results.append(store.create_card(
                name="并发创建", idempotency_key="same-request", launch_token="same-token",
            ))
        except Exception as error:  # pragma: no cover - assertion below reports it
            errors.append(error)

    threads = [threading.Thread(target=create) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len({item["card_id"] for item in results}) == 1
    assert sum(item["created"] for item in results) == 1
    assert store.snapshot()["counts"]["cards"] == 1
    assert store.snapshot()["counts"]["launch_attempts"] == 1


def test_launch_token_is_first_session_write_wins(store):
    created = store.create_card(
        agent="codex", idempotency_key="create", launch_token="new-codex",
    )
    bound = store.bind_session(
        sid="interactive-sid", agent="codex", launch_token="new-codex",
        expected_generation=1, event_id="session-start-1",
    )
    assert bound["card_id"] == created["card_id"]
    # Repeating the same hook is idempotent.
    assert store.bind_session(
        sid="interactive-sid", agent="codex", launch_token="new-codex",
        expected_generation=1, event_id="session-start-1",
    )["sid"] == "interactive-sid"
    # A worker inheriting STRAY_CREATED_TOKEN cannot steal current ownership.
    with pytest.raises(ConflictError):
        store.bind_session(
            sid="background-worker", agent="codex", launch_token="new-codex",
            expected_generation=1,
        )
    assert store.card(created["card_id"])["current_session_id"] == "interactive-sid"


def test_session_binding_attaches_same_generation_terminal(store):
    created = store.create_card(
        idempotency_key="create", launch_token="new-terminal-bind",
    )
    store.upsert_terminal(
        terminal_id="terminal::pending", card_id=created["card_id"], generation=1,
        attempt_id=created["attempt_id"], route_key="new-terminal-bind",
        holder_phase="alive", transport_phase="interactive",
    )
    store.bind_session(
        sid="bound-terminal-sid", agent="codex", launch_token="new-terminal-bind",
    )
    terminal = store.public_state(created["card_id"])["terminal"]
    assert terminal["session_id"] == "bound-terminal-sid"


def test_one_sid_cannot_belong_to_two_cards(store):
    a = store.create_card(idempotency_key="a", launch_token="token-a")
    b = store.create_card(idempotency_key="b", launch_token="token-b")
    store.bind_session(sid="same", agent="claude", launch_token="token-a")
    with pytest.raises(ConflictError):
        store.bind_session(sid="same", agent="claude", launch_token="token-b")
    assert store.card_for_sid("same") == a["card_id"]
    assert store.card(b["card_id"])["current_session_id"] is None


def test_retry_generation_rejects_late_attempt_session_terminal_and_attention(store):
    created = store.create_card(idempotency_key="create", launch_token="attempt-a")
    retry = store.retry_launch(
        created["card_id"], 1, idempotency_key="retry", launch_token="attempt-b",
    )
    assert retry["generation"] == 2

    with pytest.raises(StaleGenerationError):
        store.advance_attempt(created["attempt_id"], 1, "ready")
    with pytest.raises(StaleGenerationError):
        store.bind_session(
            sid="late-a", agent="codex", launch_token="attempt-a",
            expected_generation=1,
        )
    with pytest.raises(StaleGenerationError):
        store.upsert_terminal(
            terminal_id="terminal::old", card_id=created["card_id"], generation=1,
            attempt_id=created["attempt_id"], transport_phase="interactive",
        )
    with pytest.raises(StaleGenerationError):
        store.record_attention(
            card_id=created["card_id"], sid=None, phase="running", generation=1,
        )

    store.bind_session(
        sid="current-b", agent="codex", launch_token="attempt-b",
        expected_generation=2,
    )
    assert store.card(created["card_id"])["current_session_id"] == "current-b"


def test_duplicate_event_is_a_noop_and_does_not_duplicate_audit(store):
    created = store.create_card(idempotency_key="create")
    assert store.record_attention(
        card_id=created["card_id"], sid=None, phase="running",
        event_id="hook::one",
    ) is True
    assert store.record_attention(
        card_id=created["card_id"], sid=None, phase="running",
        event_id="hook::one",
    ) is False
    with store.connect() as con:
        assert con.execute(
            "SELECT COUNT(*) FROM events WHERE event_id='hook::one'"
        ).fetchone()[0] == 1


def test_retried_old_attention_event_cannot_roll_projection_back(store):
    created = store.create_card(idempotency_key="create")
    store.apply_lifecycle(
        created["card_id"], "CardIdled", event_id="user::idle")
    store.apply_lifecycle(
        created["card_id"], "CardReactivated", event_id="user::reactivate")

    # A retried callback is a complete no-op.  Checking event identity only
    # after the UPSERT would incorrectly leave the projection at ``idle``.
    replayed = store.apply_lifecycle(
        created["card_id"], "CardIdled", event_id="user::idle")
    assert replayed["agent_activity"] == "needs_user"
    assert store.public_state(created["card_id"])["attention_phase"] == "needs_user"


def test_stale_user_revision_cannot_roll_projection_back(store):
    created = store.create_card(idempotency_key="create-causal")
    revision = store.card(created["card_id"])["revision"]
    store.apply_lifecycle(
        created["card_id"], "CardIdled", expected_revision=revision,
        event_id="idle")
    with pytest.raises(StaleRevisionError):
        store.apply_lifecycle(
            created["card_id"], "CardReactivated",
            expected_revision=revision, event_id="late-reactivate")
    assert store.card(created["card_id"])["agent_activity"] == "idle"


def test_repeated_same_evidence_conflict_keeps_activity_since(store):
    created = store.create_card(idempotency_key="create-clock")
    store.record_attention(
        card_id=created["card_id"], sid=None, phase="running",
        observed_at="2026-07-30T10:00:01.000000Z", event_id="prompt-one",
    )
    store.record_attention(
        card_id=created["card_id"], sid=None, phase="running",
        observed_at="2026-07-30T10:00:05.000000Z", event_id="prompt-two",
    )
    attention = store.card(created["card_id"])["attention"]
    assert attention["phase_since"] == "2026-07-30T10:00:01.000000Z"
    assert attention["observed_at"] == "2026-07-30T10:00:01.000000Z"


def test_retried_old_terminal_event_cannot_replace_interactive_state(store):
    created = store.create_card(idempotency_key="create")
    terminal = "terminal::one"
    assert store.upsert_terminal(
        terminal_id=terminal, card_id=created["card_id"], generation=1,
        transport_phase="connecting", event_id="runtime::connecting",
    ) is True
    assert store.upsert_terminal(
        terminal_id=terminal, card_id=created["card_id"], generation=1,
        transport_phase="interactive", event_id="runtime::interactive",
    ) is True
    assert store.upsert_terminal(
        terminal_id=terminal, card_id=created["card_id"], generation=1,
        transport_phase="connecting", event_id="runtime::connecting",
    ) is False
    assert store.public_state(created["card_id"])["terminal"]["transport_phase"] == "interactive"


def test_retried_old_attempt_event_cannot_replace_ready_state(store):
    created = store.create_card(idempotency_key="create")
    assert store.advance_attempt(
        created["attempt_id"], 1, "waiting_session", event_id="launch::waiting",
    ) is True
    assert store.advance_attempt(
        created["attempt_id"], 1, "ready", event_id="launch::ready",
    ) is True
    assert store.advance_attempt(
        created["attempt_id"], 1, "waiting_session", event_id="launch::waiting",
    ) is False
    assert store.public_state(created["card_id"])["attempt"]["phase"] == "ready"


def test_startup_reconciliation_fails_only_unbound_launches_without_runtime(store):
    lost = store.create_card(idempotency_key="lost", launch_token="lost-route")
    store.advance_attempt(lost["attempt_id"], 1, "waiting_session")
    store.upsert_terminal(
        terminal_id="terminal::lost", card_id=lost["card_id"], generation=1,
        attempt_id=lost["attempt_id"], route_key="lost-route",
        holder_phase="starting", transport_phase="connecting",
    )
    alive = store.create_card(idempotency_key="alive", launch_token="live-route")
    store.advance_attempt(alive["attempt_id"], 1, "waiting_session")
    store.upsert_terminal(
        terminal_id="terminal::alive", card_id=alive["card_id"], generation=1,
        attempt_id=alive["attempt_id"], route_key="live-route",
        holder_phase="alive", transport_phase="connecting",
    )
    bound = store.create_card(idempotency_key="bound", launch_token="bound-route")
    store.bind_session(
        sid="bound-sid", agent="codex", launch_token="bound-route",
        transcript_path="/tmp/rollout-bound-sid.jsonl")
    store.upsert_terminal(
        terminal_id="terminal::bound", card_id=bound["card_id"], generation=1,
        attempt_id=bound["attempt_id"], session_id="bound-sid", route_key="bound-route",
        holder_phase="alive", transport_phase="interactive",
    )

    result = store.reconcile_runtime({"live-route"})

    assert result == {"disconnected_terminals": 2, "failed_attempts": 1}
    lost_state = store.public_state(lost["card_id"])
    assert lost_state["attempt"]["phase"] == "failed"
    assert lost_state["attempt"]["error_code"] == "runtime_lost_after_restart"
    assert lost_state["terminal"]["transport_phase"] == "disconnected"
    assert store.public_state(alive["card_id"])["attempt"]["phase"] == "waiting_session"
    bound_state = store.public_state(bound["card_id"])
    assert bound_state["conversation_phase"] == "bound"
    assert bound_state["attempt"]["phase"] == "ready"
    assert bound_state["terminal"]["transport_phase"] == "disconnected"


def test_startup_reconciliation_preserves_unbound_launch_with_live_holder(store):
    created = store.create_card(idempotency_key="holder", launch_token="holder-route")
    store.advance_attempt(created["attempt_id"], 1, "waiting_session")
    store.upsert_terminal(
        terminal_id="terminal::holder", card_id=created["card_id"], generation=1,
        attempt_id=created["attempt_id"], route_key="holder-route",
        holder_phase="alive", transport_phase="interactive",
    )

    result = store.reconcile_runtime(
        set(), live_holder_route_keys={"holder-route"},
    )

    assert result == {"disconnected_terminals": 1, "failed_attempts": 0}
    state = store.public_state(created["card_id"])
    assert state["attempt"]["phase"] == "waiting_session"
    assert state["terminal"]["holder_phase"] == "alive"
    assert state["terminal"]["transport_phase"] == "disconnected"


def test_workbench_revision_and_event_identity_prevent_tab_resurrection(store):
    a = store.create_card(idempotency_key="a", open_tab=False)
    b = store.create_card(idempotency_key="b", open_tab=False)
    opened = store.apply_workbench("open", a["card_id"], expected_revision=0,
                                   event_id="intent-a-open")
    assert opened["revision"] == 1
    opened_b = store.apply_workbench("open", b["card_id"], expected_revision=1,
                                     event_id="intent-b-open")
    closed_a = store.apply_workbench("close", a["card_id"],
                                     expected_revision=2, event_id="intent-a-close")
    assert closed_a["open_card_ids"] == [b["card_id"]]

    with pytest.raises(StaleRevisionError):
        store.apply_workbench("open", a["card_id"], expected_revision=opened["revision"],
                              event_id="late-a-open")
    assert store.workbench()["open_card_ids"] == [b["card_id"]]

    duplicate = store.apply_workbench("open", b["card_id"],
                                      expected_revision=opened_b["revision"],
                                      event_id="intent-b-open")
    assert duplicate == store.workbench()
    assert duplicate["revision"] == closed_a["revision"]


def test_workbench_activation_never_reorders_existing_tabs(store):
    a = store.create_card(idempotency_key="stable-order-a", open_tab=False)
    b = store.create_card(idempotency_key="stable-order-b", open_tab=False)
    c = store.create_card(idempotency_key="stable-order-c", open_tab=False)
    card_ids = [a["card_id"], b["card_id"], c["card_id"]]

    for card_id in card_ids:
        store.apply_workbench("open", card_id)
    assert store.workbench()["open_card_ids"] == card_ids

    store.apply_workbench("activate", a["card_id"])
    store.apply_workbench("open", b["card_id"])
    store.apply_workbench("activate", c["card_id"])

    workbench = store.workbench()
    assert workbench["open_card_ids"] == card_ids
    assert workbench["active_card_id"] == c["card_id"]


def test_reader_intents_share_workbench_revision_without_replacing_other_cards(store):
    a = store.create_card(idempotency_key="reader-a", open_tab=False)
    b = store.create_card(idempotency_key="reader-b", open_tab=False)

    first = store.apply_reader_intent(
        a["card_id"], "open", resource_id="resource-a",
        expected_revision=0, event_id="reader-a-open",
    )
    assert first["reader_by_card"][a["card_id"]] == {
        "open": ["resource-a"], "active": "resource-a",
        "mode": "split", "ratio": 0.52,
    }
    second = store.apply_reader_intent(
        b["card_id"], "open", resource_id="resource-b",
        expected_revision=1, event_id="reader-b-open",
    )
    assert second["reader_by_card"][a["card_id"]]["open"] == ["resource-a"]
    assert second["reader_by_card"][b["card_id"]]["open"] == ["resource-b"]

    with pytest.raises(StaleRevisionError):
        store.apply_reader_intent(
            a["card_id"], "close", resource_id="resource-a",
            expected_revision=first["revision"], event_id="late-reader-close",
        )
    assert store.workbench()["reader_by_card"][a["card_id"]]["active"] == "resource-a"

    closed = store.apply_reader_intent(
        a["card_id"], "close", resource_id="resource-a",
        expected_revision=second["revision"], event_id="reader-a-close",
    )
    assert closed["reader_by_card"][a["card_id"]]["mode"] == "hidden"
    assert closed["reader_by_card"][b["card_id"]]["active"] == "resource-b"
    assert store.apply_reader_intent(
        a["card_id"], "close", resource_id="resource-a",
        expected_revision=0, event_id="reader-a-close",
    ) == closed


def test_resource_overrides_are_card_scoped_revisioned_user_choices(store):
    a = store.create_card(idempotency_key="override-a", open_tab=False)
    b = store.create_card(idempotency_key="override-b", open_tab=False)

    hidden = store.set_resource_override(
        a["card_id"], "resource-one", hidden=True,
        expected_revision=0, event_id="hide-resource",
    )
    assert hidden["revision"] == 1
    assert store.resource_overrides(a["card_id"])["resource-one"]["hidden"] is True
    assert store.resource_overrides(b["card_id"]) == {}
    assert store.set_resource_override(
        a["card_id"], "resource-one", hidden=True,
        expected_revision=0, event_id="hide-resource",
    )["revision"] == 1
    excluded = store.set_resource_override(
        a["card_id"], "resource-one", map_excluded=True,
        expected_revision=1, event_id="exclude-from-map",
    )
    assert excluded["revision"] == 2
    assert excluded["hidden"] == 1
    assert excluded["map_excluded"] == 1
    override = store.resource_overrides(a["card_id"])["resource-one"]
    assert override["hidden"] is True
    assert override["map_excluded"] is True
    with pytest.raises(StaleRevisionError):
        store.set_resource_override(
            a["card_id"], "resource-one", hidden=False,
            expected_revision=0, event_id="stale-show-resource",
        )


def test_dependency_overrides_are_root_scoped_revisioned_user_choices(store):
    a = store.create_card(idempotency_key="dependency-a", open_tab=False)
    b = store.create_card(idempotency_key="dependency-b", open_tab=False)

    confirmed = store.set_resource_dependency_override(
        a["card_id"], "mr-desktop", "mr-core", decision="confirmed",
        reason="desktop 读取 core 的 Snapshot", expected_revision=0,
        event_id="confirm-dependency",
    )
    assert confirmed["revision"] == 1
    assert store.resource_dependency_overrides(a["card_id"])[0]["decision"] == "confirmed"
    assert store.resource_dependency_overrides(b["card_id"]) == []
    assert store.set_resource_dependency_override(
        a["card_id"], "mr-desktop", "mr-core", decision="confirmed",
        expected_revision=0, event_id="confirm-dependency",
    )["revision"] == 1

    cleared = store.set_resource_dependency_override(
        a["card_id"], "mr-desktop", "mr-core", decision="cleared",
        expected_revision=1, event_id="clear-dependency",
    )
    assert cleared["revision"] == 2
    assert cleared["decision"] == "cleared"
    with pytest.raises(StaleRevisionError):
        store.set_resource_dependency_override(
            a["card_id"], "mr-desktop", "mr-core", decision="rejected",
            expected_revision=1, event_id="stale-reject-dependency",
        )
    with pytest.raises(ValueError, match="cannot depend on itself"):
        store.set_resource_dependency_override(
            a["card_id"], "mr-core", "mr-core", decision="confirmed",
        )


def test_resident_chat_and_cards_share_one_stable_typed_tab_order(store):
    a = store.create_card(idempotency_key="typed-a", open_tab=False)
    b = store.create_card(idempotency_key="typed-b", open_tab=False)

    store.apply_workbench("open", a["card_id"])
    store.apply_system_tab("open", "chat::codex")
    store.apply_workbench("open", b["card_id"])
    expected = [a["card_id"], "chat::codex", b["card_id"]]
    assert store.workbench()["open_tab_refs"] == expected

    store.apply_system_tab("activate", "chat::codex")
    state = store.workbench()
    assert state["open_tab_refs"] == expected
    assert state["active_tab_ref"] == "chat::codex"
    assert state["active_card_id"] is None

    projected = store.replace_workbench(
        [a["card_id"], b["card_id"]], b["card_id"])
    assert projected["open_tab_refs"] == expected

    store.apply_system_tab("close", "chat::codex")
    state = store.workbench()
    assert state["open_tab_refs"] == [a["card_id"], b["card_id"]]
    assert state["open_card_ids"] == [a["card_id"], b["card_id"]]
    assert state["active_tab_ref"] == b["card_id"]


def test_legacy_import_refreshes_card_projection_without_erasing_system_tabs(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    store = Store(cache / "control-plane.sqlite")
    store.initialize()
    a = store.create_card(
        idempotency_key="legacy-tab-a", launch_token="legacy-token-a",
        open_tab=False,
    )
    b = store.create_card(
        idempotency_key="legacy-tab-b", launch_token="legacy-token-b",
        open_tab=False,
    )
    store.apply_workbench("open", a["card_id"])
    store.apply_system_tab("open", "chat::codex")
    store.apply_workbench("open", b["card_id"])
    store.apply_system_tab("activate", "chat::codex")
    _write_json(cache / "terminal-tabs.json", {
        "sids": ["legacy-token-a", "legacy-token-b"],
        # A system tab has no Card identity in the legacy file.
        "active": "sid-resident-chat",
    })

    import_legacy(cache)

    state = store.workbench()
    assert state["open_tab_refs"] == [
        a["card_id"], "chat::codex", b["card_id"],
    ]
    assert state["active_tab_ref"] == "chat::codex"
    assert state["open_card_ids"] == [a["card_id"], b["card_id"]]


def test_card_identity_and_public_state_are_card_first(store):
    created = store.create_card(
        name="稳定身份", agent="codex", idempotency_key="create",
        launch_token="new-stable", open_tab=False,
    )
    store.bind_session(
        sid="sid-stable", agent="codex", launch_token="new-stable",
        transcript_path="/tmp/rollout-sid-stable.jsonl")
    store.upsert_terminal(
        terminal_id="terminal::stable", card_id=created["card_id"],
        attempt_id=created["attempt_id"], session_id="sid-stable", generation=1,
        route_key="sid-stable", holder_phase="alive", transport_phase="interactive",
    )

    assert store.resolve_card_id(created["card_id"]) == created["card_id"]
    assert store.resolve_card_id("sid-stable") == created["card_id"]
    assert store.resolve_card_id("new-stable") == created["card_id"]
    state = store.public_state(created["card_id"])
    assert state["conversation_phase"] == "bound"
    assert state["terminal"]["transport_phase"] == "interactive"
    assert store.cards()[0]["id"] == created["card_id"]
    assert store.events(created["card_id"])


def test_legacy_shadow_card_resolves_to_session_owner_and_repairs_offline(store):
    created = store.create_card(
        name="", agent="codex", cwd="",
        idempotency_key="shadow-owner", launch_token="shadow-launch",
        open_tab=False,
    )
    store.bind_session(
        sid="sid-shadow", agent="codex", launch_token="shadow-launch",
    )
    shadow = "card::sid-shadow"
    with store.connect() as con:
        con.execute(
            "INSERT INTO cards"
            "(id,name,agent,cwd,work_state,generation,created_at,updated_at)"
            "VALUES(?,?,?,?,?,0,?,?)",
            (shadow, "中文任务名", "codex", "/repo", "active",
             "2026-07-31T00:00:00Z", "2026-07-31T00:00:00Z"),
        )

    assert store.resolve_card_id(shadow) == created["card_id"]
    audit = store.audit()
    assert audit["ok"] is False
    assert [error["code"] for error in audit["errors"]] == [
        "duplicate_session_card",
    ]

    result = store.repair_shadow_cards()

    assert result["ok"] is True
    assert result["repaired"][0]["shadow_card_id"] == shadow
    assert store.card(shadow) is None
    canonical = store.card(created["card_id"])
    assert canonical["name"] == "中文任务名"
    assert canonical["cwd"] == "/repo"
    assert store.audit()["ok"] is True


def test_shadow_card_repair_refuses_to_move_dependent_state(store):
    store.create_card(
        idempotency_key="blocked-owner", launch_token="blocked-launch",
        open_tab=False,
    )
    store.bind_session(
        sid="sid-blocked", agent="codex", launch_token="blocked-launch",
    )
    shadow = "card::sid-blocked"
    with store.connect() as con:
        con.execute(
            "INSERT INTO cards"
            "(id,name,agent,cwd,work_state,generation,created_at,updated_at)"
            "VALUES(?,?,?,?,?,0,?,?)",
            (shadow, "shadow", "codex", "/repo", "active",
             "2026-07-31T00:00:00Z", "2026-07-31T00:00:00Z"),
        )
        con.execute(
            "INSERT INTO resource_overrides"
            "(card_id,resource_id,hidden,pinned,revision,updated_at)"
            "VALUES(?,?,0,0,1,?)",
            (shadow, "resource::kept", "2026-07-31T00:00:00Z"),
        )

    result = store.repair_shadow_cards()

    assert result["ok"] is False
    assert result["repaired"] == []
    assert result["blocked"][0]["blockers"] == {"resource_overrides": 1}
    assert store.card(shadow) is not None


def test_audit_rejects_current_runtime_owned_by_deleted_card(store):
    created = store.create_card(
        idempotency_key="deleted-runtime", launch_token="deleted-runtime-token",
        open_tab=False,
    )
    store.sync_terminal_runtime({
        "deleted-runtime-token": {
            "route_key": "deleted-runtime-token",
            "kind": "card",
            "terminal_id": "terminal::deleted-runtime",
            "card_id": created["card_id"],
            "generation": created["generation"],
            "holder": "tmux",
            "name": "stray-deleted",
            "agent": "codex",
            "pid": None,
            "port": None,
        },
    })
    store.set_work_state(created["card_id"], "deleting")
    store.set_work_state(created["card_id"], "deleted")

    errors = store.audit()["errors"]

    assert {error["code"] for error in errors} == {
        "deleted_card_runtime", "deleted_card_holder",
    }
    runtime = next(error for error in errors
                   if error["code"] == "deleted_card_runtime")
    assert runtime["identity_key"] == "deleted-runtime-token"


def test_audit_rejects_live_runtime_after_card_hibernation(store):
    created = store.create_card(
        idempotency_key="hibernated-runtime",
        launch_token="hibernated-runtime-token", open_tab=False,
    )
    store.sync_terminal_runtime({
        "hibernated-runtime-token": {
            "route_key": "hibernated-runtime-token",
            "kind": "card",
            "terminal_id": "terminal::hibernated-runtime",
            "card_id": created["card_id"],
            "generation": created["generation"],
            "adapter_id": "adapter::hibernated-runtime",
            "holder": "tmux",
            "holder_namespace": "isolated-socket",
            "name": "stray-hibernated",
            "agent": "codex",
            "pid": 101,
            "port": 8101,
        },
    })
    store.set_work_state(created["card_id"], "completed")

    errors = store.audit()["errors"]

    assert {error["code"] for error in errors} == {
        "hibernated_card_adapter", "hibernated_card_holder",
    }


def test_legacy_import_prefers_existing_session_owner_over_dashboard_shadow(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    store = Store(cache / "control-plane.sqlite")
    store.initialize()
    created = store.create_card(
        name="", agent="codex", idempotency_key="import-owner",
        launch_token="import-launch", open_tab=False,
    )
    store.bind_session(
        sid="sid-import-owner", agent="codex", launch_token="import-launch",
    )
    _write_json(cache / "dashboard.json", {"workspaces": [{
        "cwd": "/repo",
        "initiatives": [{
            "id": "card::sid-import-owner",
            "name": "导入后的中文标题",
            "sessions": ["sid-import-owner"],
        }],
    }]})

    import_legacy(cache)

    assert store.snapshot()["counts"]["cards"] == 1
    assert store.card(created["card_id"])["name"] == "导入后的中文标题"
    assert store.resolve_card_id("card::sid-import-owner") == created["card_id"]
    assert store.audit()["ok"] is True


def test_workbench_terminal_projection_uses_current_session_or_attempt_token(store):
    bound = store.create_card(
        idempotency_key="projection-bound", launch_token="bound-launch",
    )
    pending = store.create_card(
        idempotency_key="projection-pending", launch_token="old-launch",
    )
    store.bind_session(
        sid="bound-session", agent="codex", launch_token="bound-launch",
    )
    retried = store.retry_launch(
        pending["card_id"], 1, idempotency_key="projection-retry",
        launch_token="current-launch",
    )
    store.apply_system_tab("open", "chat::codex")

    projection = store.workbench_terminal_projection()

    assert projection["workbench"]["open_tab_refs"] == [
        bound["card_id"], pending["card_id"], "chat::codex",
    ]
    assert projection["identities"] == {
        bound["card_id"]: "bound-session",
        pending["card_id"]: retried["token"],
    }
    assert projection["cards"] == {
        bound["card_id"]: {
            "card_id": bound["card_id"], "name": "", "agent": "claude",
            "parent_card_id": "", "parent_identity": "",
            "origin_identity": "bound-session",
        },
        pending["card_id"]: {
            "card_id": pending["card_id"], "name": "", "agent": "claude",
            "parent_card_id": "", "parent_identity": "",
            "origin_identity": "",
        },
    }


def test_legacy_done_status_maps_to_archived_work_state(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    _write_json(cache / "dashboard.json", {"workspaces": [{
        "cwd": "/repo", "initiatives": [{
            "id": "card::done", "name": "完成卡", "status": "done", "sessions": ["done-sid"],
        }],
    }]})
    import_legacy(cache)
    assert Store(cache / "control-plane.sqlite").card("card::done")["work_state"] == "archived"


def _write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_reader_state_import_is_explicit_idempotent_and_preserves_sqlite_choices(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    store = Store(cache / "control-plane.sqlite")
    imported_card = store.create_card(
        idempotency_key="reader-imported", open_tab=False,
    )["card_id"]
    authoritative_card = store.create_card(
        idempotency_key="reader-authoritative", open_tab=False,
    )["card_id"]
    store.apply_reader_intent(
        authoritative_card, "open", resource_id="sqlite-resource",
    )
    store.set_resource_override(
        authoritative_card, "sqlite-hidden", hidden=True,
    )
    _write_json(cache / "reader_state.json", {
        imported_card: {
            "open": ["legacy-open"], "active": "legacy-open",
            "mode": "focus", "ratio": 0.7, "hidden": ["legacy-hidden"],
        },
        authoritative_card: {
            "open": ["must-not-replace"], "active": "must-not-replace",
            "mode": "split", "ratio": 0.4, "hidden": ["sqlite-hidden"],
        },
        "card::missing": {"open": ["missing"], "hidden": ["missing-hidden"]},
    })

    first = import_reader_state(cache)
    second = import_reader_state(cache)

    assert first["changed"] is True
    assert first["imported"] == {
        "reader_layouts": 1,
        "resource_overrides": 1,
    }
    assert first["skipped_cards"] == ["card::missing"]
    assert second["changed"] is False
    readers = store.workbench()["reader_by_card"]
    assert readers[imported_card] == {
        "open": ["legacy-open"], "active": "legacy-open",
        "mode": "focus", "ratio": 0.7,
    }
    assert readers[authoritative_card]["open"] == ["sqlite-resource"]
    assert store.resource_overrides(imported_card)["legacy-hidden"]["hidden"] is True
    assert set(store.resource_overrides(authoritative_card)) == {"sqlite-hidden"}
    assert store.snapshot()["counts"]["resource_overrides"] == 2


def test_audit_reports_reader_state_for_an_unknown_card(tmp_path):
    store = Store(tmp_path / "control-plane.sqlite")
    store.initialize()
    with store.connect() as con:
        con.execute(
            "UPDATE workbench_state SET reader_json=? WHERE profile='default'",
            (json.dumps({
                "card::missing": {
                    "open": ["rid"], "active": "rid",
                    "mode": "split", "ratio": 0.52,
                },
            }),),
        )

    audit = store.audit()

    assert audit["ok"] is False
    assert {"code": "unknown_reader_card", "card_id": "card::missing"} in audit["errors"]


def test_legacy_import_is_read_only_idempotent_and_preserves_relationships(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    _write_json(cache / "cards.json", {
        "card::stable": {
            "name": "稳定主卡", "agent": "codex", "cwd": "/repo",
            "sessions": [{"sid": "sid-main", "agent": "codex", "from": "startup",
                          "started_at": "2026-07-01T00:00:00Z"}],
        }
    })
    _write_json(cache / "created-cards.json", {
        "new-main": {"sid": "sid-main", "name": "稳定主卡", "agent": "codex",
                     "cwd": "/repo", "created_at": 10},
        "new-child": {"sid": "sid-child", "name": "子卡", "agent": "claude",
                      "cwd": "/repo", "worktree_path": "/repo/.claude/worktrees/child",
                      "parent": "sid-main", "created_at": 20},
        "new-unbound": {"sid": None, "name": "仍在启动", "agent": "codex",
                        "cwd": "/repo", "created_at": 30},
    })
    _write_json(cache / "dashboard.json", {
        "workspaces": [{"cwd": "/repo", "initiatives": [
            {"id": "card::stable", "name": "稳定主卡", "sessions": ["sid-main"]},
            {"id": "card::sid-child", "name": "子卡", "sessions": ["sid-child"]},
        ]}]
    })
    _write_json(cache / "terminals.json", {
        "sid-main": {"pid": 12, "port": 8001, "spawned_at": 40},
        "new-unbound": {"pid": 13, "port": 8002, "spawned_at": 41},
    })
    _write_json(cache / "terminal-tabs.json", {
        "sids": ["sid-main", "new-unbound"], "active": "new-unbound",
    })
    _write_json(cache / "live" / "sid-main.json", {
        "session_id": "sid-main", "status": "needs_you", "reason": "等授权",
        "updated_at": "2026-07-01T00:01:00Z",
    })
    legacy_paths = [path for path in cache.rglob("*.json")]
    before = {path: _digest(path) for path in legacy_paths}

    first = import_legacy(cache)
    second = import_legacy(cache)

    assert first["changed"] is True and first["audit"]["ok"] is True
    assert second["changed"] is False
    assert before == {path: _digest(path) for path in legacy_paths}

    store = Store(cache / "control-plane.sqlite")
    main = store.card("card::stable")
    child = store.card("card::sid-child")
    assert main["current_session_id"] is None
    assert main["current_conversation_id"] is None
    assert main["sessions"][0]["sid"] == "sid-main"
    assert main["attention"]["phase"] == "needs_user"
    assert child["parent_id"] == "card::stable"
    assert child["worktree"] == "/repo/.claude/worktrees/child"
    unbound_id = store.card_for_token("new-unbound")
    assert unbound_id and store.card(unbound_id)["current_session_id"] is None
    assert store.card(unbound_id)["attempts"][0]["phase"] == "waiting_session"
    assert store.workbench()["open_card_ids"] == ["card::stable", unbound_id]
    assert store.workbench()["active_card_id"] == unbound_id
    assert store.snapshot()["counts"]["terminal_instances"] == 2


def test_import_reacts_to_changed_legacy_input_without_duplicate_rows(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    created = cache / "created-cards.json"
    _write_json(created, {
        "new-one": {"sid": None, "name": "新卡", "agent": "codex", "created_at": 1},
    })
    import_legacy(cache)
    store = Store(cache / "control-plane.sqlite")
    cid = store.card_for_token("new-one")
    assert cid

    doc = json.loads(created.read_text())
    doc["new-one"]["sid"] = "real-sid"
    _write_json(created, doc)
    result = import_legacy(cache)

    assert result["changed"] is True
    assert store.card_for_token("new-one") == cid
    assert store.card_for_sid("real-sid") == cid
    assert store.snapshot()["counts"]["cards"] == 1
    assert store.snapshot()["counts"]["launch_attempts"] == 1
    assert store.snapshot()["counts"]["sessions"] == 1
    assert store.audit()["ok"] is True


def test_import_repairs_false_failed_attempt_after_captured_codex_session(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    created = cache / "created-cards.json"
    terminals = cache / "terminals.json"
    store = Store(cache / "control-plane.sqlite")
    store.initialize()
    launch = store.create_card(
        name="新卡", agent="codex", cwd="/repo",
        idempotency_key="create-new-one", launch_token="new-one",
    )
    cid = launch["card_id"]
    store.upsert_terminal(
        terminal_id="terminal::new-one", card_id=cid,
        attempt_id=launch["attempt_id"], generation=launch["generation"],
        route_key="new-one", holder_phase="alive",
        transport_phase="interactive", pid=12, port=8001,
    )
    store.advance_attempt(
        launch["attempt_id"], launch["generation"], "failed",
        error_code="terminal_holder_exited", error_detail="dead_adapter",
    )
    _write_json(terminals, {
        "new-one": {"pid": 12, "port": 8001, "spawned_at": 2},
    })
    _write_json(created, {
        "new-one": {
            "sid": "captured-codex-sid", "name": "新卡",
            "agent": "codex", "card_id": cid, "created_at": 1,
        },
    })
    _write_json(terminals, {
        "captured-codex-sid": {
            "pid": 12, "port": 8001, "spawned_at": 2,
            "route_key": "new-one",
        },
    })
    import_legacy(cache)

    repaired = store.card(cid)
    assert repaired["current_session_id"] is None
    assert repaired["current_conversation_id"] is None
    assert repaired["sessions"][0]["sid"] == "captured-codex-sid"
    assert repaired["attempts"][0]["phase"] == "ready"
    assert repaired["attempts"][0]["error_code"] is None
    assert repaired["attempts"][0]["error_detail"] is None
    assert any(
        terminal["session_id"] == "captured-codex-sid"
        for terminal in repaired["terminals"]
    )


def test_terminal_runtime_import_is_explicit_read_only_and_idempotent(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    store = Store(cache / "control-plane.sqlite")
    store.initialize()
    launch = store.create_card(
        name="迁移卡", agent="codex", cwd="/repo",
        idempotency_key="runtime-import-card", launch_token="new-import",
    )
    store.bind_session(
        sid="sid-import", agent="codex", source="startup",
        launch_token="new-import",
        expected_generation=launch["generation"],
    )
    _write_json(cache / "chat.json", {
        "version": 2,
        "sessions": {
            "codex": {
                "sid": "chat-sid", "token": "new-chat-token", "cwd": "/home",
            },
        },
    })
    _write_json(cache / "terminals.json", {
        "sid-import": {
            "route_key": "new-import", "pid": 101, "port": 8101,
            "holder": "tmux", "name": "stray-new-impo",
            # Import must use the Card's current generation, never stale JSON.
            "generation": 0, "agent": "codex", "spawned_at": 10,
        },
        "chat-sid": {
            "route_key": "new-chat-token", "pid": 102, "port": 8102,
            "holder": "tmux", "name": "stray-new-chat",
            "agent": "codex", "spawned_at": 11,
        },
        "unknown": {
            "pid": 103, "port": 8103, "holder": "tmux",
            "name": "stray-unknown",
        },
    })
    legacy_paths = [cache / "chat.json", cache / "terminals.json"]
    before = {path: _digest(path) for path in legacy_paths}

    first = import_terminal_runtime(cache)
    second = import_terminal_runtime(cache)

    assert first["changed"] is True
    assert first["imported"] == 2
    assert first["skipped_identities"] == ["unknown"]
    assert second["changed"] is False
    assert before == {path: _digest(path) for path in legacy_paths}

    card_runtime = store.terminal_runtime("sid-import")
    assert card_runtime["route_key"] == "new-import"
    assert card_runtime["kind"] == "card"
    assert card_runtime["card_id"] == launch["card_id"]
    assert card_runtime["generation"] == launch["generation"]
    assert card_runtime["session_id"] == "sid-import"

    chat_runtime = store.terminal_runtime("chat-sid")
    assert chat_runtime["route_key"] == "new-chat-token"
    assert chat_runtime["kind"] == "chat"
    assert chat_runtime["card_id"] is None
    assert chat_runtime["generation"] is None
    assert chat_runtime["session_id"] == "chat-sid"
    assert store.terminal_runtime("unknown") is None
    assert store.audit()["ok"] is True


def test_import_does_not_bind_preminted_claude_sid_without_session_evidence(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    created = cache / "created-cards.json"
    card_id = "card::preminted-claude"
    _write_json(created, {
        "new-claude": {
            "sid": "preminted-claude-sid", "card_id": card_id,
            "name": "尚未启动", "agent": "claude", "cwd": "/repo",
            "created_at": 1,
        },
    })

    import_legacy(cache)
    store = Store(cache / "control-plane.sqlite")
    waiting = store.card(card_id)
    assert waiting["current_session_id"] is None
    assert waiting["attempts"][0]["phase"] == "waiting_session"
    assert store.card_for_sid("preminted-claude-sid") is None

    # A dashboard row alone is still only a derived alias. A persistent
    # transcript path is the proof that allows the same stable Card to bind a
    # current Conversation on the next offline import.
    _write_json(cache / "cards.json", {
        card_id: {
            "name": "尚未启动", "agent": "claude", "cwd": "/repo",
            "sessions": [{
                "sid": "preminted-claude-sid", "agent": "claude",
                "from": "startup",
                "transcript_path": "/tmp/preminted-claude-sid.jsonl",
                "started_at": "2026-08-11T00:00:00Z",
            }],
        },
    })
    _write_json(cache / "dashboard.json", {
        "workspaces": [{"cwd": "/repo", "initiatives": [{
            "id": card_id, "name": "尚未启动",
            "agent": "claude", "sessions": ["preminted-claude-sid"],
        }]}],
    })
    import_legacy(cache)
    ready = store.card(card_id)
    assert ready["current_session_id"] == "preminted-claude-sid"
    assert ready["attempts"][0]["phase"] == "ready"
    assert store.card_for_sid("preminted-claude-sid") == card_id


def test_import_reads_real_archive_and_deleted_document_shapes(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    _write_json(cache / "dashboard.json", {
        "workspaces": [{"cwd": "/repo", "initiatives": [
            {"id": "card::deleted", "name": "待删除", "sessions": ["sid-deleted"]},
        ]}]
    })
    _write_json(cache / "archive" / "repo" / "archived.json", {
        "archived_at": "2026-07-02T00:00:00Z", "from_workspace": "/repo",
        "initiative": {
            "id": "card::archived", "name": "历史归档卡",
            "sessions": ["sid-archived"], "last_activity_at": "2026-07-01T00:00:00Z",
        },
    })
    _write_json(cache / "deleted_ids.json", {
        "version": 1,
        "initiatives": [{"id": "card::deleted", "sessions": ["sid-deleted"]}],
    })

    result = import_legacy(cache)
    store = Store(cache / "control-plane.sqlite")

    assert result["imported"]["archived"] == 1
    assert store.card("card::archived")["work_state"] == "archived"
    assert store.card_for_sid("sid-archived") == "card::archived"
    assert store.card("card::deleted")["work_state"] == "archived"
    assert store.card("card::deleted")["deleted_at"]
    assert {row["id"] for row in store.cards()} == {"card::archived"}
    assert {row["id"] for row in store.cards(include_deleted=True)} == {
        "card::archived", "card::deleted",
    }

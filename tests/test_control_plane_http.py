"""DD-048 card-first coordinator HTTP seam."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
_spec = importlib.util.spec_from_file_location("serve_control_http", REPO / "bin" / "serve.py")
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


def _handler():
    value = object.__new__(serve.Handler)
    value._reply = lambda status, payload: (status, payload)
    value.path = "/"
    return value


def test_ping_exposes_loaded_release_identity(monkeypatch):
    monkeypatch.setattr(serve, "_control_store", lambda: None)
    status, payload = _handler()._handle_ping()
    assert status == 200
    assert payload["runtime"]["component"] == "serve"
    assert payload["runtime"]["pid"] > 0
    assert len(payload["runtime"]["source_digest"]) == 64
    assert payload["runtime"]["control_plane_schema_supported"] == 2


def test_control_plane_cutover_flags_persist_in_config(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.delenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", raising=False)
    monkeypatch.delenv("STRAY_CONTROL_PLANE_REQUIRED", raising=False)
    (tmp_path / "config.json").write_text(json.dumps({
        "control_plane_authoritative": True,
        "control_plane_required": True,
    }))

    assert serve._control_authoritative() is True
    assert serve._control_required() is True

    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "0")
    monkeypatch.setenv("STRAY_CONTROL_PLANE_REQUIRED", "false")
    assert serve._control_authoritative() is False
    assert serve._control_required() is False


def test_open_and_close_are_card_first_and_close_preserves_runtime(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "TERMINAL_TABS_JSON", tmp_path / "terminal-tabs.json")
    monkeypatch.setattr(serve, "CREATED_JSON", tmp_path / "created-cards.json")
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    (tmp_path / "created-cards.json").write_text("{}")
    store = serve._control_store()
    created = store.create_card(
        name="HTTP 卡", agent="codex", idempotency_key="create",
        launch_token="new-http", open_tab=False,
    )
    store.bind_session(sid="sid-http", agent="codex", launch_token="new-http")
    terminal = {"pid": 123, "port": 456, "based": True, "holder": "tmux"}
    monkeypatch.setattr(serve, "_TERMINALS", {"sid-http": terminal})
    h = _handler()

    status, opened = h._handle_card_open({
        "card_id": created["card_id"], "expected_revision": 0,
        "event_id": "http-open",
    })
    assert status == 200
    assert opened["identity"] == "sid-http"
    assert opened["workbench"]["open_card_ids"] == [created["card_id"]]
    assert json.loads((tmp_path / "terminal-tabs.json").read_text())["sids"] == ["sid-http"]

    revision = store.workbench()["revision"]
    status, closed = h._handle_card_close({
        "card_id": created["card_id"], "expected_revision": revision,
        "event_id": "http-close",
    })
    assert status == 200 and closed["runtime_preserved"] is True
    assert store.workbench()["open_card_ids"] == []
    # The legacy projection contains both token and SID during handoff in old
    # versions. Closing a card is now one SQLite revision, not close -> reopen
    # -> close as each identity is forgotten independently.
    assert store.workbench()["revision"] == revision + 1
    assert json.loads((tmp_path / "terminal-tabs.json").read_text())["sids"] == []
    assert serve._TERMINALS["sid-http"] is terminal


def test_open_rekeys_live_codex_terminal_from_launch_token(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "TERMINAL_TABS_JSON", tmp_path / "terminal-tabs.json")
    monkeypatch.setattr(serve, "CREATED_JSON", tmp_path / "created-cards.json")
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    store = serve._control_store()
    created = store.create_card(
        agent="codex", idempotency_key="create", launch_token="new-rekey",
        open_tab=False,
    )
    store.bind_session(sid="sid-rekey", agent="codex", launch_token="new-rekey")
    (tmp_path / "created-cards.json").write_text(json.dumps({
        "new-rekey": {"sid": "sid-rekey", "card_id": created["card_id"]},
    }))
    terminal = {"pid": 123, "port": 456, "based": True, "holder": "tmux"}
    monkeypatch.setattr(serve, "_TERMINALS", {"new-rekey": terminal})

    status, opened = _handler()._handle_card_open({"card_id": created["card_id"]})

    assert status == 200
    # Registry identity moves to SID, while the already-running ttyd keeps the
    # immutable base path it was spawned with under the launch token.
    assert opened["url"] == "/term/new-rekey/"
    assert serve._TERMINALS == {"sid-rekey": terminal}


def test_legacy_tab_endpoint_is_an_ordered_adapter_to_sqlite(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "TERMINAL_TABS_JSON", tmp_path / "terminal-tabs.json")
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    serve._TERMINAL_TAB_INTENTS.clear()
    store = serve._control_store()
    created = store.create_card(
        idempotency_key="create", launch_token="new-adapter", open_tab=False,
    )

    opened, accepted = serve._apply_terminal_tab_intent(
        "open", "new-adapter", issued_at=100,
    )
    assert accepted is True
    assert opened["sids"] == ["new-adapter"]
    assert store.workbench()["open_card_ids"] == [created["card_id"]]

    closed, accepted = serve._apply_terminal_tab_intent(
        "close", "new-adapter", issued_at=200,
    )
    assert accepted is True and closed["sids"] == []
    revision = store.workbench()["revision"]

    stale, accepted = serve._apply_terminal_tab_intent(
        "open", "new-adapter", issued_at=150,
    )
    assert accepted is False and stale["sids"] == []
    assert store.workbench()["revision"] == revision


def test_resident_chat_survives_authoritative_workbench_reconciliation(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "TERMINAL_TABS_JSON", tmp_path / "terminal-tabs.json")
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    serve._TERMINAL_TAB_INTENTS.clear()
    store = serve._control_store()
    card = store.create_card(
        idempotency_key="chat-neighbor", launch_token="new-chat-neighbor",
        open_tab=False,
    )
    serve._chat.write_session(
        tmp_path, "codex", sid="sid-resident-chat", token="new-chat-token",
    )

    chat_doc, accepted = serve._apply_terminal_tab_intent(
        "open", "sid-resident-chat", issued_at=100,
    )
    assert accepted is True
    assert chat_doc == {
        "sids": ["sid-resident-chat"], "active": "sid-resident-chat",
    }
    assert store.workbench()["open_tab_refs"] == ["chat::codex"]

    # Legacy card projection may refresh after extraction. It may update the
    # Card subset, but must not erase the resident system tab.
    store.replace_workbench([card["card_id"]], card["card_id"])
    assert store.workbench()["open_tab_refs"] == [
        "chat::codex", card["card_id"],
    ]
    assert serve._control_terminal_tabs_doc(store)["sids"] == [
        "sid-resident-chat", "new-chat-neighbor",
    ]

    closed, accepted = serve._apply_terminal_tab_intent(
        "close", "sid-resident-chat", issued_at=200,
    )
    assert accepted is True
    assert closed["sids"] == ["new-chat-neighbor"]
    assert store.workbench()["open_tab_refs"] == [card["card_id"]]


def test_state_and_events_accept_card_sid_or_token(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    created = store.create_card(idempotency_key="create", launch_token="new-http")
    store.bind_session(sid="sid-http", agent="claude", launch_token="new-http")
    h = _handler()

    for identity in (created["card_id"], "sid-http", "new-http"):
        h.path = "/api/card-state?identity=" + identity
        status, state = h._handle_control_card_state()
        assert status == 200
        assert state["card"]["id"] == created["card_id"]

    h.path = "/api/card-events?card_id=" + created["card_id"] + "&limit=2"
    status, result = h._handle_control_card_events()
    assert status == 200
    assert result["card_id"] == created["card_id"]
    assert 1 <= len(result["events"]) <= 2


def test_terminal_observation_tracks_first_frame_and_disconnect(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    created = store.create_card(idempotency_key="create", launch_token="new-term")
    store.bind_session(sid="sid-term", agent="codex", launch_token="new-term")
    entry = {
        "card_id": created["card_id"], "attempt_id": created["attempt_id"],
        "generation": 1, "terminal_id": "terminal::observed",
        "route_key": "sid-term", "pid": 123, "port": 456,
    }

    serve._control_terminal_observed(
        "sid-term", entry, transport_phase="connecting", holder_phase="alive",
        event_id="term-connecting",
    )
    assert store.public_state(created["card_id"])["terminal"]["transport_phase"] == "connecting"
    serve._control_terminal_observed(
        "sid-term", entry, transport_phase="interactive", holder_phase="alive",
        event_id="term-interactive",
    )
    assert store.public_state(created["card_id"])["terminal"]["transport_phase"] == "interactive"
    serve._control_terminal_observed(
        "sid-term", entry, transport_phase="disconnected", holder_phase="alive",
        event_id="term-disconnected",
    )
    state = store.public_state(created["card_id"])
    assert state["terminal"]["transport_phase"] == "disconnected"
    assert state["card"]["current_session_id"] == "sid-term"


def test_empty_install_gets_real_mindmap_shell_only_after_card_creation(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CREATED_JSON", tmp_path / "created-cards.json")
    (tmp_path / "created-cards.json").write_text("{}")
    assert serve._ensure_created_mindmap(None) is None

    (tmp_path / "created-cards.json").write_text(json.dumps({
        "new-empty": {"card_id": "card::permanent", "sid": None, "cwd": "/repo"},
    }))
    assert serve._ensure_created_mindmap(None) == {"workspaces": []}


def test_reader_keeps_artifacts_when_derived_row_uses_legacy_session_id(
        tmp_path, monkeypatch):
    """Reader and /api/data must resolve the same stable DD-048 Card."""
    sid = "019fa6d0-f4de-77d0-9112-ed737d9b7675"
    card_id = "card::stable-resource-owner"
    artifact = {
        "type": "mr",
        "ref_id": "27472912",
        "title": "虚拟线程 MR",
        "url": "https://code.example.com/team/repo/codereview/27472912",
        "identity": "codereview:27472912",
    }
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "DASHBOARD_JSON", tmp_path / "dashboard.json")
    monkeypatch.setattr(serve, "CREATED_JSON", tmp_path / "created-cards.json")
    monkeypatch.setattr(serve, "DELETED_JSON", tmp_path / "deleted.json")
    monkeypatch.setattr(serve, "ARCHIVE_DIR", tmp_path / "archive")
    monkeypatch.setattr(serve, "RESOURCE_STATUS_JSON", tmp_path / "resource-status.json")
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    (tmp_path / "created-cards.json").write_text(json.dumps({
        "new-card": {
            "sid": sid,
            "card_id": card_id,
            "cwd": str(tmp_path / "repo"),
            "created_at": 1,
        },
    }))
    (tmp_path / "dashboard.json").write_text(json.dumps({
        "workspaces": [{
            "name": "repo",
            "cwd": str(tmp_path / "repo"),
            "initiatives": [{
                "id": f"card::{sid}",
                "name": "MR 与工作项梳理",
                "sessions": [sid],
                "artifacts": [artifact],
            }],
        }],
    }))

    projected = _handler()._reader_card(card_id)

    assert projected["id"] == card_id
    assert len(projected["artifacts"]) == 1
    assert projected["artifacts"][0]["identity"] == artifact["identity"]
    assert projected["artifacts"][0]["url"] == artifact["url"]

    monkeypatch.setattr(serve, "_READER", serve._reader.Registry(tmp_path / "reader-cache"))
    monkeypatch.setattr(serve, "_RESOURCE_ENRICHER", None)
    h = _handler()
    h.path = f"/api/reader/resources?card={card_id}"
    status, payload = h._handle_reader_resources()
    assert status == 200
    assert len(payload["resources"]) == 1
    assert payload["resources"][0]["ref_id"] == "27472912"


def test_authoritative_park_archive_and_reader_accept_card_before_dashboard(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "PARKED_JSON", tmp_path / "parked.json")
    monkeypatch.setattr(serve, "ARCHIVE_DIR", tmp_path / "archive")
    monkeypatch.setattr(serve, "DASHBOARD_JSON", tmp_path / "dashboard.json")
    monkeypatch.setattr(serve, "CREATED_JSON", tmp_path / "created-cards.json")
    monkeypatch.setattr(serve, "TERMINAL_TABS_JSON", tmp_path / "terminal-tabs.json")
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    (tmp_path / "created-cards.json").write_text("{}")
    store = serve._control_store()
    created = store.create_card(
        name="还没有 dashboard 的新卡", agent="codex", cwd=str(tmp_path / "repo"),
        idempotency_key="create-card-actions", launch_token="new-card-actions",
    )
    card_id = created["card_id"]
    h = _handler()

    projected = h._reader_card(card_id)
    assert projected["id"] == card_id
    assert projected["name"] == "还没有 dashboard 的新卡"
    assert projected["linked_cwds"] == [str(tmp_path / "repo")]

    status, parked = h._handle_park({
        "id": card_id,
        "wake_at": "2030-02-02T01:00:00Z",
        "note": "等评审",
    })
    assert status == 200 and parked["ok"] is True
    assert store.card(card_id)["work_state"] == "parked"
    parked_doc = json.loads((tmp_path / "parked.json").read_text())
    assert parked_doc["parked"][0]["id"] == card_id

    status, archived = h._handle_archive({"id": card_id})
    assert status == 200 and archived["ok"] is True
    assert store.card(card_id)["work_state"] == "archived"
    records = list((tmp_path / "archive").glob("*/*.json"))
    assert len(records) == 1
    assert json.loads(records[0].read_text())["initiative"]["id"] == card_id

    status, restored = h._handle_unarchive({"id": card_id})
    assert status == 200 and restored["ok"] is True
    assert store.card(card_id)["work_state"] == "active"
    dashboard = json.loads((tmp_path / "dashboard.json").read_text())
    assert dashboard["workspaces"][0]["initiatives"][0]["id"] == card_id

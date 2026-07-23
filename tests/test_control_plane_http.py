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

"""DD-059 card-first lifecycle HTTP seam."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
import pytest


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
import _attention  # noqa: E402
_spec = importlib.util.spec_from_file_location("serve_control_http", REPO / "bin" / "serve.py")
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


def _handler():
    value = object.__new__(serve.Handler)
    value._reply = lambda status, payload: (status, payload)
    value.path = "/"
    return value


def test_sent_files_follow_stable_card_across_runtime_session_aliases(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    old_image = tmp_path / "old.png"
    new_image = tmp_path / "new.png"
    old_image.write_bytes(b"old")
    new_image.write_bytes(b"new")
    store = serve._control_store()
    created = store.create_card(
        agent="codex", idempotency_key="images", launch_token="image-token",
        open_tab=False,
    )
    store.bind_session(
        sid="sid-conversation", agent="codex", launch_token="image-token",
        transcript_path=str(tmp_path / "rollout-sid-conversation.jsonl"),
    )
    store.bind_session(
        sid="sid-runtime", agent="codex", card_id=created["card_id"],
        source="resume",
    )
    (sessions / "sid-conversation.json").write_text(json.dumps({
        "sent_files": [{"caption": "durable", "paths": [str(old_image)]}],
    }))
    (sessions / "sid-runtime.json").write_text(json.dumps({
        "sent_files": [{"caption": "current", "paths": [str(new_image)]}],
    }))
    h = _handler()

    h.path = "/api/sent-files?card_id=" + created["card_id"]
    status, payload = h._handle_sent_files()

    assert status == 200
    assert payload["card_id"] == created["card_id"]
    assert [(row["source_sid"], row["paths"]) for row in payload["sent_files"]] == [
        ("sid-conversation", [str(old_image)]),
        ("sid-runtime", [str(new_image)]),
    ]

    # Old cockpit clients provide only the current raw SID. The server must
    # still resolve it to the stable Card instead of returning an empty strip.
    h.path = "/api/sent-files?sid=sid-runtime"
    status, compatibility = h._handle_sent_files()
    assert status == 200
    assert compatibility["card_id"] == created["card_id"]
    assert len(compatibility["sent_files"]) == 2


def test_sent_file_poll_uses_the_minimal_card_session_projection(
        tmp_path, monkeypatch):
    image = tmp_path / "image.png"
    image.write_bytes(b"image")
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "sid-image.json").write_text(json.dumps({
        "sent_files": [{"paths": [str(image)]}],
    }))

    class MinimalStore:
        def card_session_ids(self, identity):
            assert identity == "card::image"
            return "card::image", ["sid-image"]

        def card(self, _card_id):
            raise AssertionError("hot sent-file reads must not load the full Card ledger")

    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "_control_store", lambda: MinimalStore())
    h = _handler()
    h.path = "/api/sent-files?card_id=card::image"

    status, payload = h._handle_sent_files()

    assert status == 200
    assert payload["card_id"] == "card::image"
    assert payload["sent_files"][0]["source_sid"] == "sid-image"


def test_cockpit_requests_card_images_and_serves_each_from_its_source_sid():
    cockpit = (REPO / "bin" / "cockpit.html").read_text()

    assert "query.set('card_id',meta.card_id)" in cockpit
    assert "sourceSid:e.source_sid||sid" in cockpit
    assert "artifactUrl(s.p,s.sourceSid,s.revision,true)" in cockpit


def _bind_running(store, created, sid: str, *, token: str | None = None,
                  transcript: str | None = None,
                  observed_at: str | None = None):
    """Build the exact Runtime/Turn evidence required for ``running``."""
    bound = store.bind_session(
        sid=sid, agent="codex", launch_token=token,
        card_id=None if token else created["card_id"],
        source="startup" if token else "resume",
        transcript_path=transcript or f"/tmp/rollout-{sid}.jsonl",
    )
    runtime = store.register_runtime(
        card_id=created["card_id"], generation=created["generation"],
        agent="codex", driver_pid=42001,
        driver_started_at="Mon Aug 11 10:00:00 2026",
        holder_id="holder::" + created["card_id"],
        runtime_nonce="runtime-proof::" + created["card_id"],
        conversation_id=bound["conversation_id"],
    )
    turn_id = "turn::" + sid
    store.apply_lifecycle(
        created["card_id"], "TurnStarted",
        runtime_id=runtime["id"], turn_id=turn_id,
        observed_at=observed_at,
    )
    return runtime, turn_id


def test_ping_exposes_loaded_release_identity(monkeypatch):
    monkeypatch.setattr(serve, "_control_store", lambda: None)
    status, payload = _handler()._handle_ping()
    assert status == 200
    assert payload["runtime"]["component"] == "serve"
    assert payload["runtime"]["pid"] > 0
    assert len(payload["runtime"]["source_digest"]) == 64
    assert payload["runtime"]["control_plane_schema_supported"] == (
        serve._control_plane.SCHEMA_VERSION
    )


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
    assert serve._control_terminal_tabs_doc(store)["sids"] == ["sid-http"]
    assert not (tmp_path / "terminal-tabs.json").exists()

    revision = store.workbench()["revision"]
    status, closed = h._handle_card_close({
        "card_id": created["card_id"], "expected_revision": revision,
        "event_id": "http-close",
    })
    assert status == 200 and closed["runtime_preserved"] is True
    assert store.workbench()["open_card_ids"] == []
    # Closing a card is one SQLite revision, not a chain of SID/token edits.
    assert store.workbench()["revision"] == revision + 1
    assert serve._control_terminal_tabs_doc(store)["sids"] == []
    assert not (tmp_path / "terminal-tabs.json").exists()
    assert serve._TERMINALS["sid-http"] is terminal


def test_open_rekeys_live_codex_terminal_from_launch_token(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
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

    reopened, accepted = serve._apply_terminal_tab_intent(
        "open", "new-adapter", issued_at=250,
    )
    assert accepted is True
    assert reopened["sids"] == ["new-adapter"]
    assert reopened["active"] == "new-adapter"
    assert store.workbench()["open_card_ids"] == [created["card_id"]]


def test_resident_chat_survives_authoritative_workbench_reconciliation(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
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
        "tabs": [{
            "sid": "sid-resident-chat", "kind": "chat", "agent": "codex",
        }],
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


def test_resident_chat_open_reports_typed_activity_without_a_card(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve.shutil, "which", lambda _name: "/usr/bin/tool")
    monkeypatch.setattr(serve, "_rekey_captured_terminals", lambda: None)
    monkeypatch.setattr(
        serve, "_observe_terminal_chain",
        lambda *_args, **_kwargs: SimpleNamespace(
            status=serve._terminal_supervisor.HEALTHY,
        ),
    )
    chat_agent = SimpleNamespace(
        name="codex", cli="codex", available=lambda: True,
    )
    monkeypatch.setattr(serve._agent, "agent_for", lambda _name: chat_agent)
    serve._chat.write_session(
        tmp_path, "codex", sid="sid-resident-chat",
        token="new-chat-token", cwd=str(tmp_path),
    )
    store = serve._control_store()
    store.bind_system_tab_session("chat::codex", "sid-resident-chat")
    store.record_system_tab_activity(
        tab_ref="chat::codex", session_id="sid-resident-chat",
        phase="running", event_id="chat-running",
    )
    monkeypatch.setattr(serve, "_TERMINALS", {
        "sid-resident-chat": {
            "holder": "tmux", "based": True,
            "route_key": "sid-resident-chat",
        },
    })

    status, payload = _handler()._handle_chat({"agent": "codex"})

    assert status == 200
    assert payload["sid"] == "sid-resident-chat"
    assert payload["status"] == "running"
    assert payload["reused"] is True
    assert store.snapshot()["counts"]["cards"] == 0


def test_resident_chat_open_acknowledges_completed_result(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve.shutil, "which", lambda _name: "/usr/bin/tool")
    monkeypatch.setattr(serve, "_rekey_captured_terminals", lambda: None)
    monkeypatch.setattr(
        serve, "_observe_terminal_chain",
        lambda *_args, **_kwargs: SimpleNamespace(
            status=serve._terminal_supervisor.HEALTHY,
        ),
    )
    chat_agent = SimpleNamespace(
        name="codex", cli="codex", available=lambda: True,
    )
    monkeypatch.setattr(serve._agent, "agent_for", lambda _name: chat_agent)
    serve._chat.write_session(
        tmp_path, "codex", sid="sid-resident-chat",
        token="new-chat-token", cwd=str(tmp_path),
    )
    store = serve._control_store()
    store.bind_system_tab_session("chat::codex", "sid-resident-chat")
    store.record_system_tab_activity(
        tab_ref="chat::codex", session_id="sid-resident-chat",
        phase="done_unread", event_id="chat-completed",
    )
    monkeypatch.setattr(serve, "_TERMINALS", {
        "sid-resident-chat": {
            "holder": "tmux", "based": True,
            "route_key": "sid-resident-chat",
        },
    })

    status, payload = _handler()._handle_chat({"agent": "codex"})

    assert status == 200
    assert payload["status"] == "needs_you"
    assert payload["status_revision"] == 3
    acknowledged = store.system_tab_activity("chat::codex")
    assert acknowledged["phase"] == "needs_user"
    assert acknowledged["reason"] == "next_step"
    assert store.snapshot()["counts"]["cards"] == 0


@pytest.mark.parametrize("boundary,error,expected_status,outcome", [
    ("task_complete", {"message": "model requires newer Codex"}, 200, "failed"),
    ("task_complete", None, 200, "completed"),
    ("turn_aborted", None, 200, "interrupted"),
    ("task_started", None, 409, None),
    ("stale", None, 409, None),
])
def test_card_refresh_reconciles_exact_rollout_without_stop(
        tmp_path, monkeypatch, boundary, error, expected_status, outcome):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve.shutil, "which", lambda _name: "/usr/bin/tool")
    monkeypatch.setattr(serve, "_rekey_captured_terminals", lambda: None)
    store = serve._control_store()
    made = store.create_card(name="failed request", agent="codex", cwd="/repo",
                             idempotency_key="refresh-failed")
    rollout = tmp_path / "rollout.jsonl"
    store.bind_session(sid="sid-refresh", agent="codex", source="startup",
                       card_id=made["card_id"], transcript_path=str(rollout))
    runtime = store.register_runtime(
        card_id=made["card_id"], generation=made["generation"], agent="codex",
        driver_pid=42, driver_started_at="now", holder_id="holder::refresh",
        runtime_nonce="refresh",
    )
    store.apply_lifecycle(made["card_id"], "TurnStarted",
                          runtime_id=runtime["id"], turn_id="current-turn")
    rollout.write_text("\n".join(json.dumps({
        "type": "event_msg", "payload": payload,
    }) for payload in [
        {"type": boundary, "turn_id": "current-turn", "error": error},
        {"type": "task_complete", "turn_id": "unrelated-turn"},
    ]) + "\n")
    handler = _handler()
    closed = []
    if boundary == "stale":
        def changed_during_read(_path, _turn_id):
            store.apply_lifecycle(made["card_id"], "TurnStarted",
                                  runtime_id=runtime["id"], turn_id="new-turn")
            return "complete"
        monkeypatch.setattr(serve._attention, "codex_task_state", changed_during_read)

    def close(sid, **kwargs):
        # Completion must be committed before any destructive operation.
        card = store.card(made["card_id"])
        assert card["turns"][-1]["outcome"] == outcome
        assert card["runtimes"][-1]["stopped_at"] is None
        closed.append(sid)
        return True

    handler._close_terminal = close
    handler._open_terminal = lambda *_args: (200, {"refreshed": True})
    status, _payload = handler._handle_terminal_refresh({"sid": "sid-refresh"})
    assert status == expected_status
    assert closed == (["sid-refresh"] if expected_status == 200 else [])
    assert store.card(made["card_id"])["turns"][-1]["outcome"] == outcome


def test_resident_chat_refresh_refuses_to_interrupt_running_output(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve.shutil, "which", lambda _name: "/usr/bin/tool")
    monkeypatch.setattr(serve, "_rekey_captured_terminals", lambda: None)
    monkeypatch.setattr(
        serve, "_holder_agent_input_ready", lambda *_args, **_kwargs: False,
    )
    chat_agent = SimpleNamespace(
        name="codex", cli="codex", available=lambda: True,
    )
    monkeypatch.setattr(serve._agent, "agent_for", lambda _name: chat_agent)
    serve._chat.write_session(
        tmp_path, "codex", sid="sid-resident-chat",
        token="new-chat-token", cwd=str(tmp_path),
    )
    store = serve._control_store()
    store.bind_system_tab_session("chat::codex", "sid-resident-chat")
    store.record_system_tab_activity(
        tab_ref="chat::codex", session_id="sid-resident-chat",
        phase="running", event_id="chat-running-before-refresh",
    )
    monkeypatch.setattr(serve, "_TERMINALS", {
        "sid-resident-chat": {
            "kind": "chat", "holder": "tmux", "based": True,
            "route_key": "sid-resident-chat",
        },
    })

    status, payload = _handler()._handle_chat({
        "agent": "codex", "refresh": True,
    })

    assert status == 409
    assert payload["error"] == "turn_running"
    assert store.system_tab_activity("chat::codex")["phase"] == "running"


def test_resident_chat_refresh_restarts_from_a_recovered_prompt(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve.shutil, "which", lambda _name: "/usr/bin/tool")
    monkeypatch.setattr(serve, "_rekey_captured_terminals", lambda: None)
    monkeypatch.setattr(serve, "_publish_live_status_change", lambda: None)
    monkeypatch.setattr(
        serve, "_holder_agent_input_ready",
        lambda _ent, **kwargs: kwargs.get("require_prompt") is True,
    )
    chat_agent = SimpleNamespace(
        name="codex", cli="codex", available=lambda: True,
        launcher=lambda **_kwargs: "codex",
        resume_flags=lambda sid: ("resume", sid),
        start_flags=lambda _sid: (),
    )
    monkeypatch.setattr(serve._agent, "agent_for", lambda _name: chat_agent)
    serve._chat.write_session(
        tmp_path, "codex", sid="sid-resident-chat",
        token="new-chat-token", cwd=str(tmp_path),
    )
    store = serve._control_store()
    store.bind_system_tab_session("chat::codex", "sid-resident-chat")
    store.record_system_tab_activity(
        tab_ref="chat::codex", session_id="sid-resident-chat",
        phase="running", event_id="chat-stuck-before-refresh",
    )
    monkeypatch.setattr(serve, "_TERMINALS", {
        "sid-resident-chat": {
            "kind": "chat", "holder": "tmux", "based": True,
            "holder_id": "holder::chat", "name": "stray-chat",
            "agent": "codex", "route_key": "sid-resident-chat",
        },
    })
    closed = []

    def close_terminal(_self, sid, kill_holder=False, reason=None):
        closed.append((sid, kill_holder, reason))
        serve._TERMINALS.pop(sid, None)
        return True

    monkeypatch.setattr(serve.Handler, "_close_terminal", close_terminal)
    monkeypatch.setattr(
        serve, "_observe_terminal_chain",
        lambda *_args, **_kwargs: SimpleNamespace(status="missing"),
    )
    monkeypatch.setattr(
        serve, "_wrap_in_holder",
        lambda term_key, inner: (inner, "stray-" + term_key[:8]),
    )
    monkeypatch.setattr(serve, "_ttyd_patched_index", lambda: None)
    monkeypatch.setattr(
        serve, "_reserve_terminal_adapter",
        lambda sid, entry, port: {**entry, "route_key": sid, "port": port},
    )
    monkeypatch.setattr(
        serve, "_publish_terminal_adapter",
        lambda _sid, reserved, proc: {**reserved, "pid": proc.pid},
    )
    monkeypatch.setattr(serve, "_persist_terminal_registry", lambda: True)
    monkeypatch.setattr(serve.time, "sleep", lambda _seconds: None)
    launches = []

    def popen(args, **_kwargs):
        launches.append(args)
        return SimpleNamespace(pid=777)

    monkeypatch.setattr(serve.subprocess, "Popen", popen)

    status, payload = _handler()._handle_chat({
        "agent": "codex", "refresh": True,
    })

    assert status == 200
    assert payload["sid"] == "sid-resident-chat"
    assert payload["status"] == "needs_you"
    assert closed == [(
        "sid-resident-chat", True, "explicit resident chat refresh",
    )]
    assert launches and "sid-resident-chat" in launches[0][-1]
    activity = store.system_tab_activity("chat::codex")
    assert activity["phase"] == "needs_user"
    assert activity["reason"] == "prompt_surface"
    assert store.snapshot()["counts"]["cards"] == 0


def test_terminal_tabs_hot_projection_does_not_expand_public_card_state(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    first = store.create_card(
        idempotency_key="compact-first", launch_token="new-compact-first",
        open_tab=False,
    )
    second = store.create_card(
        idempotency_key="compact-second", launch_token="new-compact-second",
        open_tab=False,
    )
    store.bind_session(
        sid="sid-compact-first", agent="codex",
        launch_token="new-compact-first",
    )
    store.replace_workbench(
        [first["card_id"], second["card_id"]],
        second["card_id"],
    )

    def fail_public_state(_card_id):
        raise AssertionError("terminal tab projection expanded public_state")

    monkeypatch.setattr(store, "public_state", fail_public_state)

    assert serve._control_terminal_tabs_doc(store) == {
        "sids": ["sid-compact-first", "new-compact-second"],
        "active": "new-compact-second",
        "tabs": [
            {
                "sid": "sid-compact-first", "kind": "card",
                "card_id": first["card_id"], "name": "", "agent": "claude",
                "parent_card_id": "", "parent_sid": "",
                "origin_sid": "sid-compact-first",
            },
            {
                "sid": "new-compact-second", "kind": "card",
                "card_id": second["card_id"], "name": "", "agent": "claude",
                "parent_card_id": "", "parent_sid": "", "origin_sid": "",
            },
        ],
    }


def test_card_mindmap_projects_authoritative_attention_for_every_view(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    created = store.create_card(
        name="共享状态卡", agent="codex", idempotency_key="shared-status",
        launch_token="new-shared-status", open_tab=False,
    )
    runtime, turn_id = _bind_running(
        store, created, "sid-shared-status", token="new-shared-status",
        observed_at="2026-08-04T09:00:00+00:00",
    )
    mindmap = {"workspaces": [{"initiatives": [{
        "id": created["card_id"],
        "sessions": ["sid-shared-status"],
        "status": "done",
    }]}]}

    serve._attach_control_lifecycle(mindmap)

    init = mindmap["workspaces"][0]["initiatives"][0]
    assert init["attention_phase"] == "running"
    assert init["attention_reason"] == "executing"
    assert init["attention_since"] == "2026-08-04T09:00:00+00:00"
    assert init["activity_turn_id"] == turn_id
    assert init["current_session_id"] == "sid-shared-status"


def test_card_mindmap_joins_legacy_origin_row_after_codex_resume(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    created = store.create_card(
        name="稳定项目卡", agent="codex", idempotency_key="rollover-status",
        launch_token="new-rollover-status", open_tab=False,
    )
    store.bind_session(
        sid="sid-origin", agent="codex", launch_token="new-rollover-status",
        transcript_path="/tmp/rollout-stable-project.jsonl",
    )
    store.bind_session(
        sid="sid-resumed", agent="codex", card_id=created["card_id"],
        source="resume", transcript_path="/tmp/rollout-stable-project.jsonl",
    )
    runtime, turn_id = _bind_running(
        store, created, "sid-resumed",
        transcript="/tmp/rollout-stable-project.jsonl",
    )
    store.apply_lifecycle(
        created["card_id"], "TurnCompleted",
        runtime_id=runtime["id"], turn_id=turn_id,
        observed_at="2026-08-07T11:16:00+00:00",
    )
    mindmap = {"workspaces": [{"initiatives": [{
        "id": "card::sid-origin", "sessions": ["sid-origin"],
        "status": "active",
    }]}]}

    serve._attach_control_lifecycle(mindmap)

    init = mindmap["workspaces"][0]["initiatives"][0]
    assert init["current_session_id"] == "sid-resumed"
    assert init["attention_phase"] == "done_unread"
    assert init["activity_turn_id"] == turn_id
    assert init["runtime_policy"] == "active"


def test_rendered_result_acknowledges_only_the_exact_current_turn(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    store = serve._control_store()
    created = store.create_card(
        name="结果待查看", agent="codex", idempotency_key="ack-result",
        launch_token="new-ack-result", open_tab=False,
    )
    runtime, turn_id = _bind_running(
        store, created, "sid-ack-result", token="new-ack-result",
    )
    completed = store.apply_lifecycle(
        created["card_id"], "TurnCompleted",
        runtime_id=runtime["id"], turn_id=turn_id,
    )
    other = store.create_card(
        name="另一张卡", agent="codex", idempotency_key="ack-result-other",
        launch_token="new-ack-result-other", open_tab=False,
    )
    _, other_turn_id = _bind_running(
        store, other, "sid-ack-result-other", token="new-ack-result-other",
    )

    h = _handler()
    status, cross_card = h._handle_acknowledge_result({
        "card_id": created["card_id"], "turn_id": other_turn_id,
        "expected_revision": completed["revision"],
        "event_id": "ack-result-cross-card",
    })
    assert status == 409
    assert cross_card["committed"] is False
    other_card = store.card(other["card_id"])
    other_turn = next(
        item for item in other_card["turns"] if item["id"] == other_turn_id)
    assert other_turn["acknowledged_at"] is None

    status, invalid = h._handle_acknowledge_result({
        "card_id": created["card_id"], "turn_id": "turn::missing",
        "expected_revision": completed["revision"],
        "event_id": "ack-result-missing",
    })
    assert status == 409
    assert invalid["committed"] is False
    assert store.card(created["card_id"])["agent_activity"] == "done_unread"

    status, acknowledged = h._handle_acknowledge_result({
        "card_id": created["card_id"], "turn_id": turn_id,
        "expected_revision": completed["revision"],
        "event_id": "ack-result-current",
    })
    assert status == 200
    assert acknowledged["agent_activity"] == "needs_user"
    assert acknowledged["activity_reason"] == "next_step"
    assert acknowledged["activity_turn_id"] == turn_id
    card = store.card(created["card_id"])
    turn = next(item for item in card["turns"] if item["id"] == turn_id)
    assert turn["acknowledged_at"]

    # Browser retries use a stable event id and remain harmless.
    status, replayed = h._handle_acknowledge_result({
        "card_id": created["card_id"], "turn_id": turn_id,
        "expected_revision": completed["revision"],
        "event_id": "ack-result-current",
    })
    assert status == 200
    assert replayed["card_revision"] == acknowledged["card_revision"]


def test_card_mindmap_joins_every_historical_session_alias(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    created = store.create_card(
        name="多次续聊卡", agent="codex", idempotency_key="many-rollovers",
        launch_token="new-many-rollovers", open_tab=False,
    )
    store.bind_session(
        sid="sid-origin", agent="codex", launch_token="new-many-rollovers",
        transcript_path="/tmp/rollout-many.jsonl",
    )
    store.bind_session(
        sid="sid-middle", agent="codex", card_id=created["card_id"],
        source="resume", transcript_path="/tmp/rollout-many.jsonl",
    )
    store.bind_session(
        sid="sid-current", agent="codex", card_id=created["card_id"],
        source="resume", transcript_path="/tmp/rollout-many.jsonl",
    )
    runtime, turn_id = _bind_running(
        store, created, "sid-current", transcript="/tmp/rollout-many.jsonl",
        observed_at="2026-08-10T02:00:00+00:00",
    )
    mindmap = {"workspaces": [{"initiatives": [{
        "id": "card::sid-middle", "sessions": ["sid-middle"],
        "status": "done",
    }]}]}

    serve._attach_control_lifecycle(mindmap)

    init = mindmap["workspaces"][0]["initiatives"][0]
    assert init["current_session_id"] == "sid-current"
    assert init["attention_phase"] == "running"


def test_card_mindmap_collapses_rollover_rows_and_preserves_stable_name(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    created = store.create_card(
        name="stray 长期主卡", agent="codex",
        idempotency_key="stable-title", launch_token="new-stable-title",
        open_tab=False,
    )
    store.bind_session(
        sid="sid-origin", agent="codex", launch_token="new-stable-title",
        transcript_path="/tmp/rollout-title.jsonl",
    )
    store.bind_session(
        sid="sid-rollover", agent="codex", card_id=created["card_id"],
        source="resume", transcript_path="/tmp/rollout-title.jsonl",
    )
    mindmap = {"workspaces": [{"initiatives": [
        {
            "id": created["card_id"], "name": "stray 长期主卡",
            "sessions": ["sid-origin"],
            "progress": "较早进度",
            "last_activity_at": "2026-08-09T01:00:00Z",
        },
        {
            "id": "card::sid-rollover", "name": "任务状态未转进行中",
            "sessions": ["sid-rollover"],
            "progress": "最新进度",
            "last_activity_at": "2026-08-10T01:00:00Z",
        },
    ]}]}

    serve._attach_control_lifecycle(mindmap)

    initiatives = mindmap["workspaces"][0]["initiatives"]
    assert len(initiatives) == 1
    assert initiatives[0]["id"] == created["card_id"]
    assert initiatives[0]["name"] == "stray 长期主卡"
    assert initiatives[0]["progress"] == "最新进度"
    assert initiatives[0]["sessions"] == ["sid-origin", "sid-rollover"]
    assert initiatives[0]["current_session_id"] == "sid-rollover"


def test_deleted_card_suppresses_stale_session_shadow_row(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    created = store.create_card(
        name="review-pandora-mr-27472484", agent="codex",
        idempotency_key="deleted-shadow", launch_token="new-deleted-shadow",
        open_tab=False,
    )
    store.bind_session(
        sid="sid-deleted-shadow", agent="codex",
        launch_token="new-deleted-shadow",
        transcript_path="/tmp/rollout-deleted-shadow.jsonl",
    )
    store.set_work_state(
        created["card_id"], "deleted", event_id="delete-shadow-card",
    )
    mindmap = {"workspaces": [{"initiatives": [
        {
            "id": "card::sid-deleted-shadow",
            "name": "HSF Tracer 链路追踪修复",
            "sessions": ["sid-deleted-shadow"],
            "parent_session_id": "sid-stale-parent",
        },
        {
            "id": "card::unrelated",
            "name": "不相关卡片",
            "sessions": ["sid-unrelated"],
        },
    ]}]}

    serve._attach_control_lifecycle(mindmap)

    assert [
        init["id"] for init in mindmap["workspaces"][0]["initiatives"]
    ] == ["card::unrelated"]


def test_archived_card_leaves_current_mindmap_but_snoozed_card_remains(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    archived = store.create_card(
        name="已归档卡", agent="codex", idempotency_key="archived-shadow",
        launch_token="new-archived-shadow", open_tab=False,
    )
    store.bind_session(
        sid="sid-archived-shadow", agent="codex",
        launch_token="new-archived-shadow",
        transcript_path="/tmp/rollout-archived-shadow.jsonl",
    )
    store.set_work_state(archived["card_id"], "archived")
    snoozed = store.create_card(
        name="闲置卡", agent="codex", idempotency_key="snoozed-current",
        launch_token="new-snoozed-current", open_tab=False,
    )
    store.set_work_state(snoozed["card_id"], "snoozed")
    mindmap = {"workspaces": [{"initiatives": [
        {
            "id": "card::sid-archived-shadow",
            "name": "归档前的旧摘要",
            "sessions": ["sid-archived-shadow"],
        },
        {
            "id": snoozed["card_id"],
            "name": "闲置卡",
            "sessions": [],
        },
    ]}]}

    serve._attach_control_lifecycle(mindmap)

    initiatives = mindmap["workspaces"][0]["initiatives"]
    assert [item["id"] for item in initiatives] == [snoozed["card_id"]]
    assert initiatives[0]["work_state"] == "snoozed"


def test_card_mindmap_projects_stable_parent_even_when_parent_row_is_absent(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    parent = store.create_card(
        name="主卡", idempotency_key="parent", launch_token="new-parent",
        open_tab=False,
    )
    child = store.create_card(
        name="子卡", parent_id=parent["card_id"],
        idempotency_key="child", launch_token="new-child", open_tab=False,
    )
    mindmap = {"workspaces": [{"initiatives": [{
        "id": child["card_id"], "sessions": [],
    }]}]}

    serve._attach_control_lifecycle(mindmap)

    init = mindmap["workspaces"][0]["initiatives"][0]
    assert init["parent_id"] == parent["card_id"]


def test_card_mindmap_projects_cards_missing_from_derived_dashboard(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    parent = store.create_card(
        name="导入主卡", cwd=str(tmp_path / "project"),
        idempotency_key="import-parent", launch_token="new-import-parent",
        open_tab=False,
    )
    child = store.create_card(
        name="导入子卡", cwd=str(tmp_path / "project"),
        parent_id=parent["card_id"], idempotency_key="import-child",
        launch_token="new-import-child", open_tab=False,
    )
    mindmap = {"workspaces": []}

    serve._attach_control_lifecycle(mindmap)

    initiatives = mindmap["workspaces"][0]["initiatives"]
    assert [item["id"] for item in initiatives] == [
        child["card_id"], parent["card_id"],
    ]
    assert initiatives[0]["parent_id"] == parent["card_id"]
    assert all(item["work_state"] == "active" for item in initiatives)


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


def test_reader_resources_and_intents_use_sqlite_authority(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "DASHBOARD_JSON", tmp_path / "dashboard.json")
    monkeypatch.setattr(serve, "_RESOURCE_ENRICHER", None)
    store = serve._control_store()
    created = store.create_card(
        idempotency_key="reader-http", cwd=str(tmp_path), open_tab=False,
    )
    card_id = created["card_id"]

    class Reader:
        items = {
            "visible": {"id": "visible", "card_id": card_id, "type": "file"},
            "hidden": {"id": "hidden", "card_id": card_id, "type": "file"},
        }

        def collect(self, _card, _root, _metas):
            return {"resources": list(self.items.values())}

        def get(self, rid, requested_card):
            item = self.items.get(rid)
            return item if item and item["card_id"] == requested_card else None

    monkeypatch.setattr(serve, "_READER", Reader())
    store.set_resource_override(card_id, "hidden", hidden=True)
    h = _handler()
    h.path = "/api/reader/resources?card=" + card_id

    status, resources = h._handle_reader_resources()

    assert status == 200
    assert [item["id"] for item in resources["resources"]] == ["visible"]
    revision = resources["workbench_revision"]
    status, opened = h._handle_reader_state_save({
        "card": card_id, "action": "open", "rid": "visible",
        "expected_revision": revision, "event_id": "reader-http-open",
    })
    assert status == 200
    assert opened["state"]["active"] == "visible"
    assert opened["state"]["mode"] == "split"

    status, stale = h._handle_reader_state_save({
        "card": card_id, "action": "close", "rid": "visible",
        "expected_revision": revision, "event_id": "reader-http-stale",
    })
    assert status == 409
    assert stale["state"]["active"] == "visible"

    status, hidden = h._handle_reader_hide({
        "card": card_id, "rid": "visible", "event_id": "reader-http-hide",
    })
    assert status == 200 and hidden["hidden"] == 1
    assert store.resource_overrides(card_id)["visible"]["hidden"] is True


def test_reader_state_rejects_ambiguous_full_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    card_id = store.create_card(
        idempotency_key="reader-snapshot", open_tab=False,
    )["card_id"]

    status, payload = _handler()._handle_reader_state_save({
        "card": card_id,
        "state": {"open": ["stale"], "active": "stale", "mode": "split"},
    })

    assert status == 400
    assert payload["error"] == "reader_intent_required"
    assert store.workbench()["reader_by_card"] == {}


def test_card_state_quarantines_unproven_session_start_before_reply(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "CREATED_JSON", tmp_path / "created-cards.json")
    store = serve._control_store()
    created = store.create_card(
        agent="codex", idempotency_key="create-drain",
        launch_token="new-drain",
    )
    (tmp_path / "created-cards.json").write_text(json.dumps({
        "new-drain": {
            "sid": "sid-drain", "agent": "codex",
            "card_id": created["card_id"],
        },
    }))
    _attention.enqueue(
        tmp_path, sid="sid-drain", agent="codex", event="SessionStart",
        status="idle", launch_token="new-drain",
        event_id="session-start-drain",
    )
    h = _handler()
    h.path = "/api/card-state?card_id=" + created["card_id"]

    status, state = h._handle_control_card_state()

    assert status == 200
    assert state["conversation_phase"] == "binding"
    assert state["card"]["current_conversation_id"] is None
    assert not list(
        (tmp_path / "hook-inbox" / "attention" / "pending").glob("*.json")
    )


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
    # A compatibility JSON row enriches an existing SQLite Card; it cannot
    # create one after the authoritative cutover.
    store = serve._control_store()
    card_id = store.create_card(
        name="MR 与工作项梳理", cwd=str(tmp_path / "repo"),
        idempotency_key="resource-owner", launch_token="new-card", open_tab=False,
    )["card_id"]
    store.bind_session(sid=sid, agent="claude", launch_token="new-card")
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
    # Mechanical workspace discovery may legitimately add a current diff.
    # This contract is about retaining the MR owned by the derived row.
    retained = [
        resource for resource in payload["resources"]
        if resource.get("ref_id") == "27472912"
    ]
    assert len(retained) == 1


def test_authoritative_park_archive_and_reader_accept_card_before_dashboard(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "PARKED_JSON", tmp_path / "parked.json")
    monkeypatch.setattr(serve, "ARCHIVE_DIR", tmp_path / "archive")
    monkeypatch.setattr(serve, "DASHBOARD_JSON", tmp_path / "dashboard.json")
    monkeypatch.setattr(serve, "CREATED_JSON", tmp_path / "created-cards.json")
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    (tmp_path / "created-cards.json").write_text("{}")
    store = serve._control_store()
    parent_id = store.create_card(name="主卡", idempotency_key="archive-parent")["card_id"]
    worktree = tmp_path / "child-worktree"
    worktree.mkdir()
    (worktree / "uncommitted.txt").write_text("keep this work")
    created = store.create_card(
        name="还没有 dashboard 的新卡", agent="codex", cwd=str(tmp_path / "repo"),
        parent_id=parent_id, worktree=str(worktree),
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
    assert store.card(card_id)["work_state"] == "snoozed"
    parked_doc = json.loads((tmp_path / "parked.json").read_text())
    assert parked_doc["parked"][0]["id"] == card_id

    status, archived = h._handle_archive({"id": card_id})
    assert status == 200 and archived["ok"] is True
    assert store.card(card_id)["work_state"] == "archived"
    assert store.card(card_id)["parent_id"] == parent_id
    assert (worktree / "uncommitted.txt").read_text() == "keep this work"
    records = list((tmp_path / "archive").glob("*/*.json"))
    assert len(records) == 1
    assert json.loads(records[0].read_text())["initiative"]["id"] == card_id

    status, restored = h._handle_unarchive({"id": card_id})
    assert status == 200 and restored["ok"] is True
    assert store.card(card_id)["work_state"] == "active"
    assert store.card(card_id)["parent_id"] == parent_id
    assert store.card(card_id)["worktree"] == str(worktree)
    assert (worktree / "uncommitted.txt").read_text() == "keep this work"
    assert store.card(parent_id)["work_state"] == "active"
    dashboard = json.loads((tmp_path / "dashboard.json").read_text())
    assert dashboard["workspaces"][0]["initiatives"][0]["id"] == card_id


def test_park_commits_hibernation_before_runtime_drain(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "PARKED_JSON", tmp_path / "parked.json")
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    store = serve._control_store()
    created = store.create_card(
        name="休眠卡", idempotency_key="create-hibernate-order",
        launch_token="new-hibernate-order",
    )
    observed = []
    h = _handler()

    def drain(card_id):
        card = store.card(card_id)
        observed.append((card["work_state"], card["runtime_policy"]))
        return True, ["new-hibernate-order"]

    h._close_card_terminals = drain
    status, payload = h._handle_park({
        "id": created["card_id"],
        "wake_at": "2030-02-02T01:00:00Z",
        "event_id": "park-hibernate-order",
    })

    assert status == 200 and payload["ok"] is True
    assert observed == [("snoozed", "hibernated")]


def test_park_runtime_drain_failure_is_committed_and_retryable(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "PARKED_JSON", tmp_path / "parked.json")
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    store = serve._control_store()
    created = store.create_card(
        name="休眠失败卡", idempotency_key="create-hibernate-failure",
        launch_token="new-hibernate-failure",
    )
    h = _handler()
    h._close_card_terminals = lambda _card_id: (False, ["sid-stale"])

    status, payload = h._handle_park({
        "id": created["card_id"],
        "wake_at": "2030-02-02T01:00:00Z",
        "event_id": "park-hibernate-failure",
    })

    assert status == 409
    assert payload["error"] == "card_runtime_convergence_failed"
    assert payload["committed"] is True
    assert payload["retryable"] is True
    assert store.card(created["card_id"])["runtime_policy"] == "hibernated"
    assert not (tmp_path / "parked.json").exists()


def test_hibernated_card_is_history_only_until_explicit_continue(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "PARKED_JSON", tmp_path / "parked.json")
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    store = serve._control_store()
    created = store.create_card(
        name="历史只读卡", agent="codex", idempotency_key="create-read-only",
        launch_token="new-read-only", open_tab=False,
    )
    store.bind_session(
        sid="sid-read-only", agent="codex", launch_token="new-read-only",
    )
    store.set_work_state(created["card_id"], "parked")
    monkeypatch.setattr(serve, "_TERMINALS", {})
    h = _handler()

    status, opened = h._handle_card_open({"card_id": created["card_id"]})
    assert status == 200
    assert opened["presentation"] == "history"
    assert opened["read_only"] is True
    assert opened["url"] is None

    status, blocked = h._handle_terminal({"sid": "sid-read-only"})
    assert status == 409 and blocked["error"] == "card_hibernated"
    status, blocked = h._handle_send({
        "sid": "sid-read-only", "text": "should not be injected",
    })
    assert status == 409 and blocked["error"] == "card_hibernated"

    (tmp_path / "parked.json").write_text(json.dumps({
        "version": 1,
        "parked": [{"id": created["card_id"], "wake_at": "2030-01-01Z"}],
    }))
    status, continued = h._handle_continue_card({
        "id": created["card_id"], "event_id": "continue-read-only",
    })
    assert status == 200 and continued["runtime_policy"] == "active"
    assert store.card(created["card_id"])["work_state"] == "active"
    assert json.loads((tmp_path / "parked.json").read_text())["parked"] == []


def test_sqlite_native_archived_card_restores_without_legacy_archive_file(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    store = serve._control_store()
    created = store.create_card(
        name="原生归档卡", idempotency_key="native-archive-restore",
    )
    store.set_work_state(created["card_id"], "archived")
    assert not (tmp_path / "archive").exists()

    status, restored = _handler()._handle_unarchive({
        "id": created["card_id"], "event_id": "restore-native-archive",
    })

    assert status == 200
    assert restored["work_state"] == "active"
    card = store.card(created["card_id"])
    assert card["work_state"] == "active"
    assert card["runtime_policy"] == "active"


def test_runtime_permissions_fail_closed_when_authority_is_unavailable(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")

    class BrokenStore:
        def resolve_card_id(self, _identity):
            raise RuntimeError("sqlite unavailable")

    monkeypatch.setattr(serve, "_control_store", lambda: BrokenStore())
    h = _handler()

    status, blocked = h._handle_send({"sid": "sid-unknown", "text": "unsafe"})
    assert status == 503
    assert blocked["error"] == "control_plane_unavailable"

    status, blocked = h._handle_continue_card({"id": "card::unknown"})
    assert status == 503
    assert blocked["error"] == "control_plane_unavailable"


def test_lifecycle_rejects_before_legacy_projection_when_sqlite_write_fails(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "PARKED_JSON", tmp_path / "parked.json")
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    store = serve._control_plane.Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="不能半挂起", idempotency_key="create-fail-first",
        launch_token="new-fail-first",
    )
    monkeypatch.setattr(serve, "_control_store", lambda: store)

    def fail_write(*_args, **_kwargs):
        raise RuntimeError("sqlite unavailable")

    monkeypatch.setattr(store, "set_work_state", fail_write)
    status, payload = _handler()._handle_park({
        "id": created["card_id"],
        "wake_at": "2030-02-02T01:00:00Z",
        "event_id": "park-fails-before-projection",
    })

    assert status == 503
    assert payload["committed"] is False
    assert payload["error"] == "control_plane_write_failed"
    assert not (tmp_path / "parked.json").exists()


def test_projection_failure_reports_committed_authoritative_state(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "PARKED_JSON", tmp_path / "parked.json")
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    store = serve._control_plane.Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="投影可重试", idempotency_key="create-projection-retry",
        launch_token="new-projection-retry",
    )
    monkeypatch.setattr(serve, "_control_store", lambda: store)
    monkeypatch.setattr(
        serve, "_atomic_write_json",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("disk full")),
    )

    status, payload = _handler()._handle_park({
        "id": created["card_id"],
        "wake_at": "2030-02-02T01:00:00Z",
        "event_id": "park-commits-before-projection",
    })

    assert status == 500
    assert payload["error"] == "compatibility_projection_failed"
    assert payload["committed"] is True
    assert payload["retryable"] is True
    assert store.card(created["card_id"])["work_state"] == "snoozed"
    assert not (tmp_path / "parked.json").exists()


def test_delete_tombstones_before_retryable_runtime_cleanup(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "DELETED_JSON", tmp_path / "deleted.json")
    monkeypatch.setattr(serve, "PARKED_JSON", tmp_path / "parked.json")
    monkeypatch.setattr(serve, "DASHBOARD_JSON", tmp_path / "dashboard.json")
    monkeypatch.setattr(serve, "CREATED_JSON", tmp_path / "created-cards.json")
    monkeypatch.setattr(serve, "CARDS_JSON", tmp_path / "cards.json")
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    store = serve._control_plane.Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="两阶段删除", idempotency_key="create-two-phase-delete",
        launch_token="new-two-phase-delete",
    )
    store.bind_session(
        sid="sid-two-phase-delete", agent="claude",
        launch_token="new-two-phase-delete",
    )
    (tmp_path / "dashboard.json").write_text(json.dumps({
        "workspaces": [{
            "name": "repo",
            "initiatives": [
                {
                    "id": "card::sid-two-phase-delete",
                    "name": "删除后复活的摘要标题",
                    "sessions": ["sid-two-phase-delete"],
                },
                {
                    "id": "card::unrelated",
                    "name": "不相关卡片",
                    "sessions": ["sid-unrelated"],
                },
            ],
        }],
    }))
    monkeypatch.setattr(serve, "regenerate_html", lambda: None)
    monkeypatch.setattr(serve, "_control_store", lambda: store)
    monkeypatch.setattr(serve, "_TERMINALS", {
        "new-two-phase-delete": {
            "card_id": created["card_id"],
            "route_key": "new-two-phase-delete",
        },
    })
    close_states = []
    h = _handler()

    def close_terminal(identity, kill_holder=False, reason=None):
        close_states.append(
            (identity, kill_holder, reason,
             store.card(created["card_id"])["work_state"])
        )
        serve._TERMINALS.pop(identity, None)
        return True

    h._close_terminal = close_terminal

    status, payload = h._handle_delete({
        "id": created["card_id"],
        "event_id": "delete-two-phase",
    })

    assert status == 200
    assert payload["deleted"] is True
    assert payload["work_state"] is None
    assert payload["cleanup_pending"] is False
    assert payload["closed_terminals"] == ["new-two-phase-delete"]
    assert close_states == [(
        "new-two-phase-delete", True, "card deletion", "active",
    )]
    assert [
        event["type"] for event in store.events(created["card_id"])
        if event["type"] in {"CardDeleting", "CardDeleted"}
    ] == ["CardDeleted"]
    assert store.card(created["card_id"])["deleted_at"]
    assert store.cleanup_jobs(states=("done",))[0]["card_id"] == created["card_id"]
    tombstone = json.loads((tmp_path / "deleted.json").read_text())[
        "initiatives"
    ][0]
    assert tombstone["id"] == created["card_id"]
    assert tombstone["sessions"] == ["sid-two-phase-delete"]
    saved = json.loads((tmp_path / "dashboard.json").read_text())
    assert [
        init["id"] for init in saved["workspaces"][0]["initiatives"]
    ] == ["card::unrelated"]


def test_delete_stays_tombstoned_when_holder_cleanup_is_rejected(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "DELETED_JSON", tmp_path / "deleted.json")
    monkeypatch.setenv("STRAY_CONTROL_PLANE_AUTHORITATIVE", "1")
    store = serve._control_plane.Store(tmp_path / "control-plane.sqlite")
    created = store.create_card(
        name="不能假删除", idempotency_key="create-cleanup-failure",
        launch_token="new-cleanup-failure",
    )
    monkeypatch.setattr(serve, "_control_store", lambda: store)
    monkeypatch.setattr(serve, "_TERMINALS", {
        "new-cleanup-failure": {
            "card_id": created["card_id"],
            "route_key": "new-cleanup-failure",
        },
    })
    h = _handler()
    h._close_terminal = lambda _identity, kill_holder=False, reason=None: False

    status, payload = h._handle_delete({
        "id": created["card_id"],
        "event_id": "delete-cleanup-failure",
    })

    assert status == 200
    assert payload["deleted"] is True
    assert payload["cleanup_pending"] is True
    assert payload["work_state"] is None
    assert store.card(created["card_id"])["deleted_at"]
    assert store.cleanup_jobs(states=("failed",))[0]["card_id"] == created["card_id"]
    assert json.loads((tmp_path / "deleted.json").read_text())["initiatives"][0][
        "id"
    ] == created["card_id"]


def test_save_endpoint_cannot_batch_overwrite_card_lifecycle(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "OVERRIDES_JSON", tmp_path / "overrides.json")
    monkeypatch.setattr(serve, "DELETED_JSON", tmp_path / "deleted.json")
    monkeypatch.setattr(serve, "ARCHIVE_DIR", tmp_path / "archive")

    status, payload = _handler()._handle_save({
        "task_toggles": [],
        "deleted": ["card::must-use-command"],
        "archived_data": {
            "card::also-command": {"ws_name": "repo", "init": {}},
        },
    })

    assert status == 409
    assert payload["error"] == "lifecycle_batch_write_forbidden"
    assert not (tmp_path / "deleted.json").exists()
    assert not (tmp_path / "archive").exists()
    assert not (tmp_path / "overrides.json").exists()

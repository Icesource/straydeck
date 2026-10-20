"""Regression coverage for the create -> extract gap of a Codex card."""

import importlib.util
import json
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
_spec = importlib.util.spec_from_file_location("serve", REPO / "bin" / "serve.py")
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


def _pending(tmp_path, sid="codex-sid"):
    created = tmp_path / "created-cards.json"
    created.write_text(json.dumps({
        "new-token": {
            "sid": sid,
            "agent": "codex",
            "cwd": "/repo/from-created",
            "created_at": 1,
        }
    }))
    return created


def test_agent_for_sid_uses_created_registry_before_extract(tmp_path, monkeypatch):
    created = _pending(tmp_path)
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "CREATED_JSON", created)

    assert serve._agent_for_sid("codex-sid").name == "codex"


def test_resume_cwd_uses_created_registry_before_extract(tmp_path, monkeypatch):
    created = _pending(tmp_path)
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "CREATED_JSON", created)
    monkeypatch.setattr(serve, "PROJECTS_DIR", tmp_path / "claude-projects")
    monkeypatch.setattr(serve, "LOCATIONS_JSON", tmp_path / "locations.json")

    assert serve._resume_cwd_for("codex-sid") == "/repo/from-created"


def test_resume_cwd_prefers_created_subcard_worktree(tmp_path, monkeypatch):
    created = tmp_path / "created-cards.json"
    created.write_text(json.dumps({
        "new-token": {
            "sid": "codex-subcard-sid",
            "agent": "codex",
            "cwd": "/repo/main-checkout",
            "worktree_path": "/repo/.claude/worktrees/task-child",
            "created_at": 1,
        }
    }))
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "CREATED_JSON", created)
    monkeypatch.setattr(serve, "PROJECTS_DIR", tmp_path / "claude-projects")
    monkeypatch.setattr(serve, "LOCATIONS_JSON", tmp_path / "locations.json")

    assert serve._resume_cwd_for("codex-subcard-sid") == "/repo/.claude/worktrees/task-child"


def test_session_exists_checks_codex_rollout_before_extract(tmp_path, monkeypatch):
    from _agent import CodexAgent

    sessions = tmp_path / "codex-sessions"
    rollout = sessions / "2026" / "07" / "15" / "rollout-now-codex-sid.jsonl"
    rollout.parent.mkdir(parents=True)
    rollout.write_text("{}\n")
    agent = CodexAgent(sessions)
    monkeypatch.setattr(serve, "_agent_for_sid", lambda _sid: agent)

    assert serve._session_jsonl_exists("codex-sid") is True


def test_session_exists_prefers_extracted_source_file(tmp_path, monkeypatch):
    sid = "metadata-codex-sid"
    transcript = tmp_path / f"rollout-{sid}.jsonl"
    transcript.write_text("{}\n")
    metadata = tmp_path / "sessions"
    metadata.mkdir()
    (metadata / f"{sid}.json").write_text(json.dumps({
        "source_file": str(transcript),
    }))
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)

    def unexpected_agent_lookup(_sid):
        raise AssertionError("direct source_file must avoid transcript tree scan")

    monkeypatch.setattr(serve, "_agent_for_sid", unexpected_agent_lookup)

    assert serve._session_jsonl_exists(sid) is True
    assert serve._JSONL_PATH_CACHE[sid] == str(transcript)


def test_session_path_miss_is_not_cached(tmp_path, monkeypatch):
    sid = "not-created-yet"
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "PROJECTS_DIR", tmp_path / "claude-projects")

    assert serve._session_jsonl_path(sid) is None
    assert sid not in serve._JSONL_PATH_CACHE

    transcript = tmp_path / "later.jsonl"
    transcript.write_text("{}\n")
    metadata = tmp_path / "sessions"
    metadata.mkdir()
    (metadata / f"{sid}.json").write_text(json.dumps({
        "source_file": str(transcript),
    }))

    assert serve._session_jsonl_path(sid) == str(transcript)


def test_rekey_keeps_original_ttyd_route_after_codex_sid_capture(tmp_path, monkeypatch):
    created = _pending(tmp_path)
    terminals = {
        "new-token": {"pid": 7, "port": 9000, "holder": "tmux", "based": True}
    }
    monkeypatch.setattr(serve, "CREATED_JSON", created)
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "_TERMINALS", terminals)
    monkeypatch.setattr(serve, "_persist_terminal_registry", lambda: None)
    store = serve._control_store()
    card = store.create_card(
        agent="codex", idempotency_key="rekey-card",
        launch_token="new-token",
    )
    assert serve._control_terminal_tabs_doc(store)["sids"] == ["new-token"]

    serve._rekey_captured_terminals()

    assert "new-token" not in terminals
    assert terminals["codex-sid"]["route_key"] == "new-token"
    tabs = serve._control_terminal_tabs_doc(store)
    assert tabs["sids"] == ["codex-sid"]
    assert tabs["active"] == "codex-sid"
    assert store.card(card["card_id"])["current_session_id"] == "codex-sid"
    assert not (tmp_path / "terminal-tabs.json").exists()
    h = object.__new__(serve.Handler)
    assert h._term_url("codex-sid").startswith("/term/new-token/")


def test_launch_token_is_exported_inside_tmux_command():
    inner = serve._with_launch_token("cd /repo && codex", "STRAY_CREATED_TOKEN",
                                     "new-token;still-data")
    assert inner == "export STRAY_CREATED_TOKEN='new-token;still-data'; cd /repo && codex"
    assert serve._with_launch_token("codex", "STRAY_CHAT_TOKEN", None) == "codex"


def test_new_card_pins_codex_home_command_without_overriding_wrapper(tmp_path, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(serve, 'CACHE_DIR', tmp_path)
    monkeypatch.setattr(serve, 'CONTROL_PLANE_DB', tmp_path / 'control-plane.sqlite')
    monkeypatch.setattr(serve, '_created', None)
    monkeypatch.setattr(serve, '_TERMINALS', {})
    monkeypatch.setattr(serve.shutil, 'which', lambda name: '/bin/' + name)
    monkeypatch.setattr(serve, '_wrap_in_holder', lambda _key, inner: (inner, ''))
    monkeypatch.setattr(serve, '_ttyd_patched_index', lambda: None)
    monkeypatch.setattr(serve, '_remember_terminal_tabs', lambda *_args: None)
    monkeypatch.setattr(serve, '_reserve_terminal_adapter',
                        lambda key, raw, port: {**raw, 'port': port})
    monkeypatch.setattr(serve, '_publish_terminal_adapter',
                        lambda key, reserved, proc: {**reserved, 'pid': proc.pid})
    monkeypatch.setattr(serve.time, 'sleep', lambda _seconds: None)
    launched = []
    real_popen = serve.subprocess.Popen
    def popen(args, **kwargs):
        if args[0] != '/bin/ttyd':
            return real_popen(args, **kwargs)
        launched.append(args[-1])
        return SimpleNamespace(pid=1234)
    monkeypatch.setattr(serve.subprocess, 'Popen', popen)
    handler = object.__new__(serve.Handler)
    handler._reply = lambda status, payload: (status, payload)
    handler._term_url = lambda key: '/term/' + key + '/'
    status, payload = handler._handle_new_session({'cwd': str(tmp_path), 'command': 'codex-home'})
    assert status == 200
    assert serve._control_store().card(payload['card_id'])['launcher'] == 'codex-home'
    assert '/bin/codex-home' in launched[0]
    assert 'model_provider=' not in launched[0]


def test_terminal_identity_scrubs_inherited_stray_tokens_before_exact_exports():
    inner = serve._with_terminal_identity(
        "codex resume old-sid",
        card_id="card::main", attempt_id="attempt::main",
        launch_token="launch-main", generation=3,
    )
    wrapped, _holder = serve._wrap_in_holder("old-sid", inner)

    assert "unset STRAY_CREATED_TOKEN STRAY_CHAT_TOKEN STRAY_CARD_ID" in wrapped
    assert "export STRAY_CARD_ID=card::main" in wrapped
    assert "export STRAY_ATTEMPT_ID=attempt::main" in wrapped
    assert "export STRAY_LAUNCH_TOKEN=launch-main" in wrapped
    assert "export STRAY_GENERATION=3" in wrapped
    assert wrapped.index("unset STRAY_CREATED_TOKEN") < wrapped.index("export STRAY_CARD_ID")

    clean = serve._terminal_child_env({
        "STRAY_CREATED_TOKEN": "stale",
        "STRAY_CHAT_TOKEN": "stale-chat",
        "KEEP_ME": "yes",
    })
    assert clean["KEEP_ME"] == "yes"
    assert "STRAY_CREATED_TOKEN" not in clean
    assert "STRAY_CHAT_TOKEN" not in clean


def test_bound_replacement_session_rekeys_the_same_card_terminal(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    created = store.create_card(
        agent="codex", idempotency_key="long-card", launch_token="old-launch",
    )
    store.bind_session(
        sid="old-sid", agent="codex", launch_token="old-launch",
        transcript_path="/tmp/rollout-stable.jsonl",
        event_id="bind-old",
    )
    store.bind_session(
        sid="new-sid", agent="codex", source="resume",
        card_id=created["card_id"], expected_generation=created["generation"],
        transcript_path="/tmp/rollout-stable.jsonl",
        event_id="bind-new",
    )
    terminals = {
        "old-sid": {
            "card_id": created["card_id"],
            "generation": created["generation"],
            "session_id": "old-sid",
            "route_key": "old-sid",
        },
    }
    monkeypatch.setattr(serve, "_TERMINALS", terminals)
    monkeypatch.setattr(serve, "_persist_terminal_registry", lambda: None)
    rekeys = []
    monkeypatch.setattr(
        serve, "_replace_terminal_tab_identity",
        lambda old, new: rekeys.append((old, new)),
    )

    assert serve._rekey_bound_card_terminals(store) == [("old-sid", "new-sid")]
    assert "old-sid" not in terminals
    assert terminals["new-sid"]["route_key"] == "old-sid"
    assert terminals["new-sid"]["session_id"] == "new-sid"
    assert rekeys == [("old-sid", "new-sid")]


def test_bound_replacement_converges_duplicate_projection_for_same_holder(
        tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    store = serve._control_store()
    created = store.create_card(
        agent="codex", idempotency_key="duplicate-holder",
        launch_token="duplicate-launch",
    )
    store.bind_session(
        sid="old-sid", agent="codex", launch_token="duplicate-launch",
        transcript_path="/tmp/rollout-duplicate.jsonl",
        event_id="bind-duplicate-old",
    )
    store.bind_session(
        sid="new-sid", agent="codex", source="resume",
        card_id=created["card_id"], expected_generation=created["generation"],
        transcript_path="/tmp/rollout-duplicate.jsonl",
        event_id="bind-duplicate-new",
    )
    holder = {
        "holder": "tmux", "holder_namespace": "stray",
        "name": "stray-old", "holder_id": "holder::same",
        "card_id": created["card_id"], "generation": created["generation"],
    }
    terminals = {
        "old-sid": {
            **holder, "session_id": "old-sid", "route_key": "old-route",
            "adapter_id": "adapter::live", "pid": 42, "port": 9001,
            "spawned_at": 10,
        },
        "new-sid": {
            **holder, "session_id": "new-sid", "route_key": "new-sid",
            "adapter_id": None, "pid": None, "port": None,
            "spawned_at": 20,
        },
    }
    persisted = []
    monkeypatch.setattr(serve, "_TERMINALS", terminals)
    monkeypatch.setattr(
        serve, "_persist_terminal_registry",
        lambda: persisted.append(dict(serve._TERMINALS)) or True,
    )
    monkeypatch.setattr(serve, "_replace_terminal_tab_identity", lambda *_: None)

    assert serve._rekey_bound_card_terminals(store) == [("old-sid", "new-sid")]
    assert list(terminals) == ["new-sid"]
    assert terminals["new-sid"]["adapter_id"] == "adapter::live"
    assert terminals["new-sid"]["route_key"] == "old-route"
    assert terminals["new-sid"]["session_id"] == "new-sid"
    assert len(persisted) == 1


def test_failed_provisional_runtime_never_deletes_card_tab_intent(tmp_path, monkeypatch):
    created = tmp_path / "created-cards.json"
    created.write_text(json.dumps({
        "new-dead": {"sid": None, "agent": "codex", "created_at": 1},
        "new-live": {"sid": None, "agent": "codex", "created_at": 2},
    }))
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve, "CREATED_JSON", created)
    monkeypatch.setattr(serve, "_TERMINALS", {"new-live": {"pid": 7}})
    monkeypatch.setattr(serve, "_persist_terminal_registry", lambda: None)
    store = serve._control_store()
    dead = store.create_card(
        agent="codex", idempotency_key="dead-card", launch_token="new-dead",
    )
    live = store.create_card(
        agent="codex", idempotency_key="live-card", launch_token="new-live",
    )
    store.apply_workbench("activate", dead["card_id"])

    doc = serve._sanitize_provisional_terminal_tabs()

    assert doc["sids"] == ["new-dead", "new-live"]
    assert doc["active"] == "new-dead"
    assert store.workbench()["open_card_ids"] == [
        dead["card_id"], live["card_id"],
    ]
    assert "new-dead" in json.loads(created.read_text())
    assert "new-live" in json.loads(created.read_text())
    assert not (tmp_path / "terminal-tabs.json").exists()

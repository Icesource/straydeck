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
    assert serve._control_terminal_tabs_doc(store) == {
        "sids": ["codex-sid"], "active": "codex-sid",
    }
    assert store.card(card["card_id"])["current_session_id"] == "codex-sid"
    assert not (tmp_path / "terminal-tabs.json").exists()
    h = object.__new__(serve.Handler)
    assert h._term_url("codex-sid").startswith("/term/new-token/")


def test_launch_token_is_exported_inside_tmux_command():
    inner = serve._with_launch_token("cd /repo && codex", "STRAY_CREATED_TOKEN",
                                     "new-token;still-data")
    assert inner == "export STRAY_CREATED_TOKEN='new-token;still-data'; cd /repo && codex"
    assert serve._with_launch_token("codex", "STRAY_CHAT_TOKEN", None) == "codex"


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

    assert doc == {
        "sids": ["new-dead", "new-live"], "active": "new-dead",
    }
    assert store.workbench()["open_card_ids"] == [
        dead["card_id"], live["card_id"],
    ]
    assert "new-dead" in json.loads(created.read_text())
    assert "new-live" in json.loads(created.read_text())
    assert not (tmp_path / "terminal-tabs.json").exists()

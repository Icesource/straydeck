"""DD-045: Codex parent sessions can create real stray sub-cards."""
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
_spec = importlib.util.spec_from_file_location("serve_subcard", REPO / "bin" / "serve.py")
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


def _handler(serve, monkeypatch, captured):
    monkeypatch.setattr(serve, "_worktree", SimpleNamespace(slugify=lambda _s: "child"))
    h = object.__new__(serve.Handler)
    h._reply = lambda status, payload: (status, payload)

    def spawn(cwd, name, parent, prompt, **kwargs):
        captured.update(cwd=cwd, name=name, parent=parent, prompt=prompt, **kwargs)
        return 200, {"ok": True, "agent": kwargs.get("agent_name")}

    h._spawn_subcard = spawn
    return h


def test_subcard_inherits_codex_parent(monkeypatch, tmp_path):
    captured = {}
    monkeypatch.setattr(serve, "_agent_for_sid",
                        lambda _sid: SimpleNamespace(name="codex"))
    h = _handler(serve, monkeypatch, captured)
    status, payload = h._handle_new_session({
        "cwd": str(tmp_path), "worktree": True, "parent": "parent-codex",
        "name": "child", "prompt": "do the work",
    })
    assert status == 200 and payload["agent"] == "codex"
    assert captured["agent_name"] == "codex"
    assert captured["parent"] == "parent-codex"
    assert captured["delivery_mode"] == "merge_back"


def test_subcard_explicit_agent_overrides_parent(monkeypatch, tmp_path):
    captured = {}
    monkeypatch.setattr(serve, "_agent_for_sid",
                        lambda _sid: SimpleNamespace(name="codex"))
    h = _handler(serve, monkeypatch, captured)
    status, payload = h._handle_new_session({
        "cwd": str(tmp_path), "worktree": True, "parent": "parent-codex",
        "agent": "claude", "prompt": "compat",
    })
    assert status == 200 and payload["agent"] == "claude"


def test_subcard_forwards_explicit_branch_owner_delivery(monkeypatch, tmp_path):
    captured = {}
    monkeypatch.setattr(serve, "_agent_for_sid",
                        lambda _sid: SimpleNamespace(name="codex"))
    h = _handler(serve, monkeypatch, captured)
    status, _payload = h._handle_new_session({
        "cwd": str(tmp_path), "worktree": True, "parent": "parent-codex",
        "prompt": "own the MR", "delivery_mode": "branch_owner",
        "delivery_remote": "origin", "delivery_branch": "feature/mr",
    })
    assert status == 200
    assert captured["delivery_mode"] == "branch_owner"
    assert captured["delivery_remote"] == "origin"
    assert captured["delivery_branch"] == "feature/mr"


def test_stray_cli_reads_codex_parent_id():
    text = (REPO / "bin" / "stray").read_text()
    assert "CODEX_THREAD_ID" in text

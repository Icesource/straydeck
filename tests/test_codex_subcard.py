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


def test_stray_cli_reads_codex_parent_id():
    text = (REPO / "bin" / "stray").read_text()
    assert "CODEX_THREAD_ID" in text


def test_spawned_subcard_returns_registered_ttyd_base_route(
        monkeypatch, tmp_path):
    """The random ttyd port root is a 404 when ``-b /term/<key>`` is set."""
    repo = tmp_path / "repo"
    repo.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(serve, "CACHE_DIR", cache)
    monkeypatch.setattr(serve, "CONTROL_PLANE_DB", cache / "control-plane.sqlite")
    monkeypatch.setattr(serve, "CREATED_JSON", cache / "created-cards.json")
    monkeypatch.setattr(serve, "DASHBOARD_JSON", cache / "dashboard.json")
    monkeypatch.setattr(serve, "_TMUX_CONF", cache / "tmux.conf")
    monkeypatch.setattr(serve, "_TERMINALS", {})
    monkeypatch.setattr(serve, "_created", None)
    monkeypatch.setattr(serve, "_worktree", SimpleNamespace(
        compute_code_location=lambda _cwd: {
            "main_repo": str(repo), "branch": "main",
        },
        slugify=lambda _name: "task-route",
        _git=lambda *_args, **_kwargs: "main",
    ))
    agent = SimpleNamespace(
        name="codex", cli="codex", mint_session_id=lambda: None,
        start_flags=lambda _sid, identity=None, prompt=None: [],
        resume_flags=lambda _sid: [],
    )
    monkeypatch.setattr(serve._agent, "agent_for", lambda _name: agent)
    monkeypatch.setattr(
        serve.shutil, "which",
        lambda name: "/usr/bin/" + name if name in {"codex", "tmux", "ttyd"} else None,
    )
    monkeypatch.setattr(
        serve.subprocess, "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0),
    )
    monkeypatch.setattr(
        serve.subprocess, "Popen",
        lambda *_args, **_kwargs: SimpleNamespace(pid=4321),
    )
    monkeypatch.setattr(serve, "_ttyd_patched_index", lambda: None)
    monkeypatch.setattr(
        serve, "_reserve_terminal_adapter",
        lambda identity, raw, port: {
            **raw, "route_key": raw.get("route_key") or identity, "port": port,
        },
    )
    monkeypatch.setattr(
        serve, "_publish_terminal_adapter",
        lambda _identity, reserved, proc: {**reserved, "pid": proc.pid},
    )
    monkeypatch.setattr(serve, "_persist_terminal_registry", lambda: True)
    handler = object.__new__(serve.Handler)

    status, payload = handler._spawn_subcard(
        str(repo), "", "parent-session", "", agent_name="codex",
    )

    assert status == 200
    assert payload["token"].startswith("new-")
    assert payload["url"] == f"/term/{payload['token']}/"

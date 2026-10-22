"""DD-045: Codex parent sessions can create real stray sub-cards."""
import importlib.util
import json
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
_spec = importlib.util.spec_from_file_location("serve_subcard", REPO / "bin" / "serve.py")
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


@pytest.fixture(autouse=True)
def own_serve_adapter(monkeypatch):
    # Other test modules load isolated serve modules during collection.
    import _subcard_api
    monkeypatch.setattr(_subcard_api, 'S', serve._LiveGlobals())


def _handler(serve, monkeypatch, captured):
    monkeypatch.setattr(serve, "_worktree", SimpleNamespace(slugify=lambda _s: "child"))
    h = object.__new__(serve.Handler)
    h._reply = lambda status, payload: (status, payload)
    monkeypatch.setattr(serve, "_control_store", lambda: SimpleNamespace(
        resolve_card_id=lambda _sid: "parent-card", card=lambda _id: {"id": "parent-card"}))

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


@pytest.mark.parametrize("parent_ref,command_name,parent_launcher", [
    ("parent-session", None, "codex"), ("new-parent", None, "codex"),
    ("card", None, "codex"), ("parent-session", "codex-home", "codex"),
    ("parent-session", None, "codex-home"),
])
@pytest.mark.parametrize("inherit_context,source_is_child", [(False,False),(True,False),(True,True)])
def test_spawned_subcard_returns_registered_ttyd_base_route(
        monkeypatch, tmp_path, parent_ref, command_name, parent_launcher, inherit_context, source_is_child):
    """The random ttyd port root is a 404 when ``-b /term/<key>`` is set."""
    repo = tmp_path / "repo"
    repo.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    def git(cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    git(repo, "init", "-b", "master")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com",
        "commit", "--allow-empty", "-m", "main checkout")
    master_tip = git(repo, "rev-parse", "HEAD")
    parent_wt = tmp_path / "parent worktree"
    git(repo, "worktree", "add", "-b", "docs/feature", str(parent_wt))
    git(parent_wt, "-c", "user.name=Test", "-c", "user.email=test@example.com",
        "commit", "--allow-empty", "-m", "parent-only work")
    parent_tip = git(parent_wt, "rev-parse", "HEAD")
    from _control_plane import Store
    store = Store(cache / "control-plane.sqlite")
    store.initialize()
    family_root = None
    if source_is_child:
        family_root = store.create_card(agent="codex", cwd=str(repo), worktree=str(repo),
            launch_token="new-family-root", idempotency_key="family-root")
        store.bind_session(sid="family-root", agent="codex", launch_token="new-family-root")
    parent = store.create_card(agent="codex", launcher=parent_launcher, cwd=str(repo), worktree=str(parent_wt),
                               launch_token="new-parent", idempotency_key="parent",
                               parent_id=family_root["card_id"] if family_root else None)
    source_sid = "12345678-1234-4234-8234-123456789abc"
    rollout = tmp_path / ("rollout-" + source_sid + ".jsonl")
    rollout.write_text(json.dumps({"type": "session_meta", "payload": {"id": source_sid}}) + "\n")
    store.bind_session(sid=source_sid, agent="codex", launch_token="new-parent",
                       transcript_path=str(rollout))
    if parent_ref == "parent-session":
        parent_ref = source_sid
    if parent_ref == "card":
        parent_ref = parent["card_id"]
    monkeypatch.setattr(serve, "_control_store", lambda: store)
    monkeypatch.setattr(serve, "CACHE_DIR", cache)
    monkeypatch.setattr(serve, "CONTROL_PLANE_DB", cache / "control-plane.sqlite")
    monkeypatch.setattr(serve, "CREATED_JSON", cache / "created-cards.json")
    monkeypatch.setattr(serve, "DASHBOARD_JSON", cache / "dashboard.json")
    monkeypatch.setattr(serve, "_TMUX_CONF", cache / "tmux.conf")
    monkeypatch.setattr(serve, "_TERMINALS", {})
    if source_is_child:
        serve._created.register(str(serve.CREATED_JSON), "new-parent", name="Source child",
            cwd=str(repo),worktree_path=str(parent_wt),parent="family-root")
        serve._created.capture_sid(str(serve.CREATED_JSON), "new-parent", source_sid)

    agent = serve._agent.CodexAgent()
    monkeypatch.setattr(serve._agent, "agent_for", lambda _name: agent)
    monkeypatch.setattr(
        serve.shutil, "which",
        lambda name: "/usr/bin/" + name if name in {"codex", "codex-home", "tmux", "ttyd"} else None,
    )
    real_run = subprocess.run
    launched = []
    def run(args, **kwargs):
        if "new-session" in args:
            launched.append(args[-1])
            command = shlex.split(args[-1])
            return real_run(command[command.index("git"):command.index("2>/dev/null")],
                            capture_output=True, text=True, check=True)
        return real_run(args, **kwargs)
    monkeypatch.setattr(serve.subprocess, "run", run)
    real_popen = subprocess.Popen
    monkeypatch.setattr(
        serve.subprocess, "Popen",
        lambda args, **kwargs: SimpleNamespace(pid=4321) if args[0] == "/usr/bin/ttyd"
        else real_popen(args, **kwargs),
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
        str(repo), "", parent_ref, "", agent_name="codex", command_name=command_name,
        inherit_context=inherit_context,
    )

    if inherit_context and command_name and command_name != parent_launcher:
        assert status == 400
        assert not launched
        assert len(store.cards()) == (2 if source_is_child else 1)
        return

    assert status == 200, payload
    assert payload["token"].startswith("new-")
    assert payload["url"] == f"/term/{payload['token']}/"
    child = serve._created.load(str(serve.CREATED_JSON))[payload["token"]]
    assert child["cwd"] == str(parent_wt)
    assert child["base_branch"] == "docs/feature"
    assert git(child["worktree_path"], "rev-parse", "HEAD") == parent_tip
    assert git(repo, "rev-parse", "master") == master_tip
    assert handler._recorded_base_branch(payload["token"]) == "docs/feature"
    assert store.card(payload["card_id"])["parent_id"] == (family_root or parent)["card_id"]
    expected_command = command_name or parent_launcher
    assert store.card(payload["card_id"])["launcher"] == expected_command
    assert ('/usr/bin/' + expected_command) in launched[0]
    argv = shlex.split(launched[0])
    if inherit_context:
        assert argv[argv.index('fork') + 1] == source_sid
        assert argv[argv.index('--cd') + 1] == child['worktree_path']
        assert payload['inherited_context'] is True
        origin = next(e for e in store.events(payload['card_id'])
                      if e['type'] == 'SubcardContextForkRequested')
        assert origin['payload']['source_session_id'] == source_sid
        assert store.card(parent['card_id'])['current_session_id'] == source_sid
    else:
        assert 'fork' not in argv


def test_inherited_subcard_request_reaches_owned_spawn(monkeypatch, tmp_path):
    captured = {}
    monkeypatch.setattr(serve, "_agent_for_sid", lambda _sid: SimpleNamespace(name="codex"))
    handler = _handler(serve, monkeypatch, captured)
    status, _ = handler._handle_new_session({"cwd": str(tmp_path), "parent": "parent",
        "worktree": True, "inherit_context": True})
    assert status == 200
    assert captured['inherit_context'] is True
    assert captured['prompt'] == ''


@pytest.mark.parametrize('body', [{"inherit_context": True},
    {"parent": "parent", "inherit_context": True},
    {"parent": "parent", "worktree": True, "inherit_context": "true"}])
def test_context_inheritance_requires_explicit_child_request(monkeypatch, tmp_path, body):
    captured = {}
    handler = _handler(serve, monkeypatch, captured)
    status, _ = handler._handle_new_session({"cwd": str(tmp_path), **body})
    assert status == 400
    assert not captured


@pytest.mark.parametrize("missing", [True, False])
def test_subcard_never_falls_back_to_main_checkout(monkeypatch, tmp_path, missing):
    handler = object.__new__(serve.Handler)
    parent_wt = tmp_path / "missing" if missing else tmp_path
    handler._subcard_identity = lambda _parent: {"card": {"worktree": str(parent_wt)}}
    monkeypatch.setattr(serve._worktree, "compute_code_location", lambda _cwd: {
        "main_repo": str(tmp_path), "branch": "HEAD",
    })
    monkeypatch.setattr(serve.shutil, "which", lambda name: "/fake/" + name)
    status, payload = handler._spawn_subcard(str(tmp_path), "", "parent", "", agent_name="codex")
    assert status == 409
    assert payload["error"] == ("parent_worktree_unavailable" if missing else "parent_branch_unavailable")


def test_blank_parent_without_worktree_uses_its_recorded_card_cwd(monkeypatch, tmp_path):
    handler = object.__new__(serve.Handler)
    handler._subcard_identity = lambda _parent: {"card": {"cwd": str(tmp_path)}}
    def location(cwd):
        assert cwd == str(tmp_path)
        return {"main_repo": cwd, "branch": "HEAD"}
    monkeypatch.setattr(serve._worktree, "compute_code_location", location)
    monkeypatch.setattr(serve.shutil, "which", lambda name: "/fake/" + name)
    status, payload = handler._spawn_subcard("/wrong-client-cwd", "", "blank-parent", "", agent_name="codex")
    assert status == 409 and payload["error"] == "parent_branch_unavailable"

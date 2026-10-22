"""IDE opening follows a Card's checkout and a module's own commit history."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
from _card_workspace import Workspaces
from _control_plane import Store
from _workspace_manifest import WorkspaceError
from _workspace_projects import Projects
from test_manifest_workspace import git, repository, env
from test_workspace_http import Handler


@pytest.fixture
def projects(tmp_path):
    root = repository(tmp_path / "card worktree")
    source = repository(root / "pandora-sar")
    for name in ("duct-client", "another-module"):
        (source / name).mkdir()
        (source / name / "pom.xml").write_text('<project/>')
    (source / "pom.xml").write_text('<project xmlns="http://maven.apache.org/POM/4.0.0">'
        '<modules><module>duct-client</module><module>another-module</module></modules></project>')
    git(source, "add", ".")
    git(source, "commit", "-qm", "fix duct-client")
    commit = git(source, "rev-parse", "HEAD")
    (source / "another-module/change.txt").write_text("later unrelated change")
    git(source, "add", ".")
    git(source, "commit", "-qm", "change another module")
    store = Store(tmp_path / "cache/control-plane.sqlite")
    store.initialize()
    card = store.create_card(cwd="/incorrect/source", worktree=str(root), agent="codex",
                             idempotency_key="projects")["card_id"]
    return Projects(Workspaces(store)), card, root, commit


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    record = tmp_path / "idea-argv.json"
    cli = tmp_path / "fake-idea.py"
    cli.write_text("import json,sys\nfrom pathlib import Path\n"
                   f"Path({str(record)!r}).write_text(json.dumps(sys.argv[1:]))\n")
    monkeypatch.setattr("_workspace_projects.idea_command", lambda: [sys.executable, str(cli)])
    return record, cli


def test_old_card_finds_maven_module_and_reads_last_commit_affecting_it(projects):
    svc, card, root, commit = projects
    state = svc.store.public_state(card)
    view = svc.view(card)
    assert "pandora-sar/duct-client" in {p["path"] for p in view["projects"]}
    detail = svc.detail(card, "pandora-sar/duct-client")
    assert detail["repository"] == str(root / "pandora-sar")
    assert detail["absolute_path"] == str(root / "pandora-sar/duct-client")
    assert detail["commit"] == {"sha": commit, "subject": "fix duct-client"}
    assert svc.detail(card, "pandora-sar")["commit"]["sha"] != commit
    assert svc.workspaces.binding(card) is None
    assert svc.store.public_state(card) == state


def test_open_passes_exact_directory_as_one_arg_and_remembers_only_success(projects, launcher):
    svc, card, root, _ = projects
    record, cli = launcher
    before = svc.store.public_state(card)
    path = "pandora-sar/duct-client"
    assert svc.open(card, path)["opened"] is True
    assert json.loads(record.read_text()) == [str(root / path)]
    fresh = Projects(Workspaces(svc.store))
    assert fresh.view(card)["selected"] == path
    after = svc.store.public_state(card)
    assert {k: v for k, v in after.items() if k != "events"} == {k: v for k, v in before.items() if k != "events"}
    cli.write_text('import sys\nsys.stderr.write("IDE unavailable")\nsys.exit(1)\n')
    with pytest.raises(WorkspaceError, match="IDE unavailable"):
        fresh.open(card, "pandora-sar/another-module")
    assert fresh.selected(card) == path
    other_card = svc.store.create_card(cwd=str(root), idempotency_key="other")["card_id"]
    assert fresh.selected(other_card) is None


def test_manual_directory_handles_shell_punctuation_without_shell_execution(projects, launcher):
    svc, card, root, _ = projects
    relative = "project $(touch never-run)"
    (root / relative).mkdir()
    svc.open(card, relative)
    assert json.loads(launcher[0].read_text()) == [str(root / relative)]
    assert not (root / "never-run").exists()


@pytest.mark.parametrize("path", ["../another-card", "/tmp", ".git", "not-there", [], None])
def test_invalid_or_missing_directory_never_invokes_idea(projects, launcher, path):
    svc, card, *_ = projects
    with pytest.raises(WorkspaceError):
        svc.open(card, path)
    assert not launcher[0].exists()


def test_replaced_directory_and_deleted_card_cannot_reuse_remembered_target(projects, launcher, tmp_path):
    svc, card, root, _ = projects
    target = root / "old-project"
    target.mkdir()
    svc.open(card, "old-project")
    target.rmdir()
    target.symlink_to(tmp_path)
    with pytest.raises(WorkspaceError):
        svc.open(card, "old-project")
    assert not any(p["path"] == "old-project" for p in svc.view(card)["projects"])
    with svc.store.transaction() as con:
        con.execute("UPDATE cards SET deleted_at='deleted',agent_activity=NULL WHERE id=?", (card,))
    with pytest.raises(WorkspaceError, match="卡片不存在"):
        svc.open(card, ".")


def test_http_contract_uses_real_card_paths_and_module_history(projects, launcher):
    svc, card, root, commit = projects
    from urllib.parse import urlencode
    handler = Handler(svc.workspaces)
    handler.path = "/api/workspace/projects?" + urlencode({"card": card})
    assert handler._handle_workspace_projects()[1]["root"] == str(root)
    handler.path = "/api/workspace/project?" + urlencode({"card": card, "path": "pandora-sar/duct-client"})
    assert handler._handle_workspace_project()[1]["commit"]["sha"] == commit
    assert handler._handle_workspace_open_idea({"card": card, "path": "pandora-sar/duct-client"})[0] == 200
    assert handler._handle_workspace_open_idea([])[0] == 400
    assert handler._handle_workspace_open_idea({"card": card, "path": "missing"})[0] == 404


def test_manifest_components_and_adopted_paths_are_openable_without_preparing_anything(env):
    svc, store, card, root, *_ = env
    svc.ensure(card, "code", bases={"code": "main"})
    view = Projects(svc).view(card)
    assert {p["path"] for p in view["projects"]} == {".", "code"}
    assert Projects(svc).detail(card, "code")["repository"] == str(root / "code")


def test_old_worktree_displays_original_manifest_without_attaching(env, tmp_path):
    svc, store, _, root, *_ = env
    old = tmp_path / "old-worktree"
    git(root, "worktree", "add", "-qb", "old", str(old))
    assert not (old / ".workspace.yaml").exists()
    card = store.create_card(cwd=str(root), worktree=str(old), idempotency_key="old")["card_id"]
    view = svc.view(card)
    assert view["enabled"] and view["name"] == "fixture"
    assert view["root"] == str(old)
    assert view["repositories"][0]["path"] == "code"
    assert svc.binding(card) is None

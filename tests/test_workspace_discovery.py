"""Existing manifest Cards can read and prepare repos without an enrollment UI."""
from urllib.parse import urlencode

import pytest

from test_manifest_workspace import env, git, repository
from test_workspace_http import Handler


@pytest.fixture
def legacy(env, tmp_path):
    svc, store, _, original, remote, _ = env
    root = tmp_path / "old-worktree"
    git(original, "worktree", "add", "-qb", "old", str(root))
    assert not (root / ".workspace.yaml").exists()
    git(root, "clone", "-q", remote.as_uri(), "code")
    git(root / "code", "switch", "-qc", "old-feature")
    (root / "code/README.md").write_text("old unfinished work\n")
    card = store.create_card(cwd=str(original), worktree=str(root),
                             idempotency_key="legacy")["card_id"]
    return svc, store, card, root


@pytest.mark.parametrize("archived", [False, True])
def test_manifest_tree_and_diff_are_card_local_and_do_not_enroll(legacy, archived):
    svc, store, card, root = legacy
    if archived:
        store.apply_lifecycle(card, "CardArchived")
    with store.connection() as con:
        before = list(con.iterdump())
    index = (root / "code/.git/index").stat().st_mtime_ns
    handler = Handler(svc)
    handler.path = "/api/workspace?" + urlencode({"card": card})
    status, view = handler._handle_workspace()
    assert status == 200 and view["enabled"]
    assert view["root"] == str(root) and view["active"] is not archived
    repo = view["repositories"][0]
    assert repo["state"] == "ready" and repo["absolute_path"] == str(root / "code")
    assert repo["git"]["branch"] == "old-feature"
    assert repo["git"]["dirty"] and repo["git"]["files"][0]["path"] == "README.md"
    assert "base_sha" not in repo  # Reading cannot invent a historical fork point.
    handler.path = "/api/workspace/diff?" + urlencode({"card": card, "repo": "code", "path": "README.md"})
    status, result = handler._handle_workspace_diff()
    assert status == 200 and "+old unfinished work" in result["diff"]
    assert (root / "code/.git/index").stat().st_mtime_ns == index
    with store.connection() as con:
        assert list(con.iterdump()) == before
    assert not (root / ".workspace.yaml").exists()


def test_first_prepare_registers_existing_repositories_without_manual_attach(legacy):
    svc, _, card, root = legacy
    handler = Handler(svc)
    status, view = handler._handle_workspace_ensure({"card": card, "repo": "code"})
    assert status == 200
    repo = view["repositories"][0]
    assert repo["state"] == "ready" and repo["kind"] == "adopted"
    assert repo["git"]["branch"] == "old-feature" and repo["git"]["dirty"]
    assert svc.binding(card) and (root / "code/README.md").read_text() == "old unfinished work\n"


def test_first_supplemental_repo_command_needs_no_manual_attach(legacy, tmp_path):
    svc, _, card, root = legacy
    remote = repository(tmp_path / "extra")
    git(root, "clone", "-q", remote.as_uri(), "other")
    status, view = Handler(svc)._handle_workspace_add({
        "card": card, "url": remote.as_uri(), "adopt": "other"})
    assert status == 200
    repo = next(r for r in view["repositories"] if r["id"] == view["added_repo"])
    assert repo["state"] == "ready" and repo["absolute_path"] == str(root / "other")


def test_new_child_inherits_old_sources_commit_without_manual_attach(legacy, tmp_path):
    svc, store, parent, root = legacy
    expected = git(root / "code", "rev-parse", "HEAD")
    child_root = repository(tmp_path / "child")
    child = store.create_card(cwd=str(child_root), worktree=str(child_root),
                              parent_id=parent, idempotency_key="child")["card_id"]
    assert svc.attach_new(child, source=parent)
    # Advance the source after creation. The child must retain the captured tip.
    git(root / "code", "-c", "user.email=test@example.invalid", "-c", "user.name=test",
        "commit", "-qam", "later source change")
    view = svc.ensure(child, "code")
    assert view["repositories"][0]["base_sha"] == expected
    assert git(child_root / "code", "rev-parse", "HEAD") == expected
    assert (child_root / "code/README.md").read_text() == "initial\n"


def test_read_reports_wrong_repository_without_claiming_or_modifying_it(legacy):
    svc, _, card, root = legacy
    git(root / "code", "remote", "set-url", "origin", "file:///different-repository")
    view = svc.view(card)
    repo = view["repositories"][0]
    assert repo["state"] == "error" and "地址不匹配" in repo["git"]["error"]
    assert svc.binding(card) is None
    assert (root / "code/README.md").read_text() == "old unfinished work\n"
    handler = Handler(svc)
    handler.path = "/api/workspace/diff?" + urlencode({"card": card, "repo": "code", "path": "README.md"})
    assert handler._handle_workspace_diff()[1]["error"] == "remote_conflict"


def test_absent_and_invalid_manifests_have_explicit_read_results(env, tmp_path):
    svc, store, *_ = env
    root = repository(tmp_path / "plain")
    card = store.create_card(cwd=str(root), idempotency_key="plain")["card_id"]
    handler = Handler(svc)
    handler.path = "/api/workspace?" + urlencode({"card": card})
    assert handler._handle_workspace()[1]["enabled"] is False
    (root / ".workspace.yaml").write_text("broken: [")
    assert handler._handle_workspace()[0] == 400
    assert svc.binding(card) is None

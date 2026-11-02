"""DD-062 contracts exercised with real, isolated local Git repositories."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
from _control_plane import Store
from _card_workspace import Workspaces
from _workspace_manifest import WorkspaceError, parse, safe_path
import _workspace_git as G


def git(path, *args):
    return subprocess.check_output(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", str(path), *args],
        stderr=subprocess.PIPE, text=True).strip()


def repository(path):
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "workspace-test@example.invalid")
    git(path, "config", "user.name", "Workspace test")
    (path / "README.md").write_text("initial\n")
    (path / ".gitignore").write_text("code/\nplugins/\nparent/\nother/\n")
    git(path, "add", ".")
    git(path, "commit", "-qm", "initial")
    return path


@pytest.fixture
def env(tmp_path):
    remote = repository(tmp_path / "remote")
    root = repository(tmp_path / "root")
    manifest = {"schema_version": 1, "name": "fixture",
                "repositories": {"code": {"path": "code", "url": remote.as_uri()}}}
    (root / ".workspace.yaml").write_text(json.dumps(manifest))
    store = Store(tmp_path / "cache" / "control-plane.sqlite")
    store.initialize()
    root_id = store.create_card(name="main", agent="codex", cwd=str(root),
                                idempotency_key="root")["card_id"]
    svc = Workspaces(store)
    svc.attach(root_id)
    return svc, store, root_id, root, remote, manifest


def child(env, tmp_path, name="child"):
    svc, store, parent, *_ = env
    root = repository(tmp_path / name)
    card_id = store.create_card(name=name, agent="codex", cwd=str(root), worktree=str(root),
                                parent_id=parent, idempotency_key=name)["card_id"]
    svc.attach_new(card_id, source=parent)
    return card_id, root


def test_manifest_subset_and_optional_workspace(env, tmp_path):
    svc, store, root_id, root, remote, manifest = env
    plain = repository(tmp_path / "plain")
    plain_id = store.create_card(cwd=str(plain), idempotency_key="plain")["card_id"]
    assert svc.attach_new(plain_id) is False
    assert svc.view(plain_id)["enabled"] is False
    (root / ".workspace.yaml").write_text("broken: [")
    assert svc.view(root_id)["name"] == "fixture"  # fixed snapshot, no live reparse
    assert svc.summaries()[root_id]["active_repositories"] == 0


@pytest.mark.parametrize("text", [
    "schema_version: 1\nschema_version: 1\n",
    "schema_version: 1\n---\nname: second\n",
    "schema_version: 1\nname: &name foo\n",
    "schema_version: 1\nname: !!str foo\n",
    "schema_version: true\n",
])
def test_manifest_rejects_ambiguous_yaml(text):
    with pytest.raises(WorkspaceError):
        parse(text)


def test_manifest_paths_parents_and_string_scalars(env, tmp_path):
    manifest = env[-1]
    manifest["repositories"]["on"] = {"path": "plugins/on", "url": env[4].as_uri()}
    parsed = parse(json.dumps(manifest))
    assert "on" in parsed["repositories"]
    manifest["repositories"]["nested"] = {"path": "code/inner", "url": env[4].as_uri()}
    with pytest.raises(WorkspaceError, match="parent"):
        parse(json.dumps(manifest))
    manifest["repositories"]["nested"]["parent"] = "code"
    parse(json.dumps(manifest))
    for path in ("../out", "/out", "a/../out", ".git/objects", "./code", "a//b"):
        with pytest.raises(WorkspaceError):
            safe_path(tmp_path, path)
    (tmp_path / "escape").symlink_to(tmp_path.parent)
    with pytest.raises(WorkspaceError):
        safe_path(tmp_path, "escape/repo")


def test_first_activation_requires_explicit_branch_and_is_idempotent(env):
    svc, _, card_id, root, remote, _ = env
    with pytest.raises(WorkspaceError, match="明确"):
        svc.ensure(card_id, "code")
    view = svc.ensure(card_id, "code", bases={"code": "main"})
    row = view["repositories"][0]
    assert row["state"] == "ready"
    assert row["git"]["upstream"] == "origin/main"
    assert row["git"]["ahead"] == row["git"]["behind"] == 0
    assert git(root / "code", "rev-parse", "HEAD") == git(remote, "rev-parse", "HEAD")
    (root / "code" / "README.md").write_text("keep user changes")
    branch = git(root / "code", "branch", "--show-current")
    svc.ensure(card_id, "code", bases={"code": "does-not-exist"})
    assert (root / "code" / "README.md").read_text() == "keep user changes"
    assert git(root / "code", "branch", "--show-current") == branch


def test_child_uses_captured_source_commit_without_fabricating_remote_refs(env, tmp_path):
    svc, _, parent, root, remote, _ = env
    svc.ensure(parent, "code", bases={"code": "main"})
    source = root / "code"
    git(source, "config", "user.email", "test@example.invalid")
    git(source, "config", "user.name", "test")
    (source / "local.txt").write_text("not pushed\n")
    git(source, "add", ".")
    git(source, "commit", "-qm", "local only")
    expected = git(source, "rev-parse", "HEAD")
    (source / "README.md").write_text("uncommitted")
    card_id, child_root = child(env, tmp_path)
    git(source, "add", ".")
    git(source, "commit", "-qm", "later source commit")
    view = svc.ensure(card_id, "code")
    target = child_root / "code"
    assert git(target, "rev-parse", "HEAD") == expected
    assert (target / "README.md").read_text() == "initial\n"
    assert view["repositories"][0]["source_dirty"] is True
    assert git(target, "rev-parse", "origin/main") == git(remote, "rev-parse", "HEAD")
    assert view["repositories"][0]["git"]["upstream"] == "origin/main"
    assert view["repositories"][0]["git"]["ahead"] == 1
    assert view["repositories"][0]["git"]["behind"] == 0
    assert not (target / ".git/objects/info/alternates").exists()
    (target / "local.txt").write_text("child changes")
    assert (source / "local.txt").read_text() == "not pushed\n"
    assert svc.cleanup_guard(card_id, child_root)["dirty"]


def test_late_repo_uses_source_at_first_activation(env, tmp_path):
    svc, _, parent, *_ = env
    card_id, root = child(env, tmp_path)
    svc.ensure(parent, "code", bases={"code": "main"})
    svc.ensure(card_id, "code")
    assert (root / "code" / ".git").is_dir()


def test_existing_cards_adopt_without_touching_branch_or_changes(env, tmp_path):
    svc, store, parent, root, remote, _ = env
    git(root, "clone", "-q", remote.as_uri(), "code")
    git(root / "code", "switch", "-qc", "existing-feature")
    (root / "code" / "README.md").write_text("old unfinished work")
    view = svc.attach(parent)
    row = view["repositories"][0]
    assert row["kind"] == "adopted"
    assert row["git"]["branch"] == "existing-feature"
    assert row["git"]["changed_files"] == 1
    assert (root / "code" / "README.md").read_text() == "old unfinished work"
    second = store.create_card(cwd=str(root), idempotency_key="shared")["card_id"]
    view = svc.attach(second)
    assert view["repositories"][0]["state"] == "error"
    assert "另一张卡" in view["repositories"][0]["error"]


def test_mismatched_directory_is_an_error_not_overwritten(env):
    svc, _, card_id, root, _, _ = env
    (root / "code").mkdir()
    (root / "code" / "user.txt").write_text("preserve")
    view = svc.attach(card_id)
    assert view["repositories"][0]["state"] == "error"
    with pytest.raises(WorkspaceError):
        svc.ensure(card_id, "code", bases={"code": "main"})
    assert (root / "code" / "user.txt").read_text() == "preserve"
    assert svc.cleanup_guard(card_id, root)["unknown"]


def test_failed_prepare_can_retry_and_leaves_no_partial_target(env):
    svc, _, card_id, root, _, _ = env
    with pytest.raises(WorkspaceError):
        svc.ensure(card_id, "code", bases={"code": "missing-branch"})
    assert not (root / "code").exists()
    assert svc.records(card_id)["code"]["state"] == "error"
    assert not list(root.glob(".code.prepare-*"))
    assert svc.cleanup_guard(card_id, root)["reasons"] == []
    svc.ensure(card_id, "code", bases={"code": "main"})
    assert svc.records(card_id)["code"]["state"] == "ready"


def test_unknown_git_state_is_not_clean_and_blocks_cleanup(env, monkeypatch):
    svc, _, card_id, root, _, _ = env
    svc.ensure(card_id, "code", bases={"code": "main"})
    def fail(*args, **kwargs):
        raise WorkspaceError("timed out")
    monkeypatch.setattr(G, "status", fail)
    view = svc.view(card_id, refresh=True)
    assert view["repositories"][0]["git"]["state"] == "unknown"
    assert svc.cleanup_guard(card_id, root)["unknown"]


def test_clone_local_branch_is_not_outside_backup_and_stash_is_protected(env):
    svc, _, card_id, root, _, _ = env
    svc.ensure(card_id, "code", bases={"code": "main"})
    path = root / "code"
    assert not svc.cleanup_guard(card_id, root)["reasons"]
    git(path, "config", "user.name", "test")
    git(path, "config", "user.email", "test@example.invalid")
    (path / "new.txt").write_text("valuable")
    git(path, "add", ".")
    git(path, "commit", "-qm", "only in this clone")
    git(path, "branch", "another-local-branch")
    assert svc.cleanup_guard(card_id, root)["dirty"]
    (path / "new.txt").write_text("stashed change")
    git(path, "stash", "push", "-qm", "keep")
    assert any("stash" in item for item in svc.cleanup_guard(card_id, root)["reasons"])


def test_unregistered_ignored_repo_is_not_silently_deleted(env):
    svc, _, card_id, root, remote, _ = env
    git(root, "clone", "-q", remote.as_uri(), "other")
    guard = svc.cleanup_guard(card_id, root)
    assert guard["unknown"]
    assert any("尚未登记" in item for item in guard["reasons"])


def test_diff_is_scoped_and_reads_staged_unstaged_and_untracked(env):
    svc, _, card_id, root, _, _ = env
    svc.ensure(card_id, "code", bases={"code": "main"})
    path = root / "code"
    (path / "README.md").write_text("staged\n")
    git(path, "add", "README.md")
    (path / "README.md").write_text("unstaged\n")
    (path / "新 文件.txt").write_text("new file\n")
    assert "+staged" in svc.file_diff(card_id, "code", "README.md", True)["diff"]
    assert "+unstaged" in svc.file_diff(card_id, "code", "README.md")["diff"]
    assert "+new file" in svc.file_diff(card_id, "code", "新 文件.txt")["diff"]
    with pytest.raises(WorkspaceError):
        svc.file_diff(card_id, "code", "../README.md")


def test_prepare_lock_and_read_only_status_do_not_take_index_lock(env):
    svc, _, card_id, root, _, _ = env
    with svc.lock(card_id):
        with pytest.raises(WorkspaceError, match="正在准备"):
            svc.ensure(card_id, "code", bases={"code": "main"})
    svc.ensure(card_id, "code", bases={"code": "main"})
    lock = root / "code" / ".git" / "index.lock"
    lock.write_text("other owner")
    assert svc.view(card_id, refresh=True)["repositories"][0]["git"]["state"] == "ready"
    assert lock.read_text() == "other owner"


def test_group_prepares_nested_parent_first_and_history_requires_explicit_choice(env, tmp_path):
    svc, store, _, _, remote, manifest = env
    manifest["repositories"] = {
        "parent": {"path": "parent", "url": remote.as_uri()},
        "tool": {"path": "parent/plugins/tool", "url": remote.as_uri(), "parent": "parent"},
        "old": {"path": "other", "url": remote.as_uri(), "archived": True},
    }
    manifest["groups"] = {"tools": {"selection": "explicit", "repositories": ["tool"]}}
    root = repository(tmp_path / "group")
    (root / ".workspace.yaml").write_text(json.dumps(manifest))
    card_id = store.create_card(cwd=str(root), idempotency_key="group")["card_id"]
    svc.attach(card_id)
    svc.ensure(card_id, group="tools", bases={"parent": "main", "tool": "main"})
    assert G.identity(root / "parent")["git_dir"] != G.identity(root / "parent/plugins/tool")["git_dir"]
    assert G.status(root / "parent")["dirty"] is False
    with pytest.raises(WorkspaceError, match="历史仓库"):
        svc.ensure(card_id, "old", bases={"old": "main"})
    svc.ensure(card_id, "old", bases={"old": "main"}, allow_archived=True)


def test_prepare_recovers_a_crash_between_rename_and_sqlite_commit(env, monkeypatch):
    svc, _, card_id, root, remote, _ = env
    write = svc._write
    def crash(card_id, key, path, state, **details):
        if state == "ready":
            raise SystemExit("simulated process exit")
        return write(card_id, key, path, state, **details)
    monkeypatch.setattr(svc, "_write", crash)
    with pytest.raises(SystemExit):
        svc.ensure(card_id, "code", bases={"code": "main"})
    assert (root / "code/.git").is_dir()
    assert svc.records(card_id)["code"]["state"] == "preparing"
    # A new process recovers the exact prepared clone and retains its provenance.
    resumed = Workspaces(svc.store)
    resumed.ensure(card_id, "code")
    row = resumed.records(card_id)["code"]
    assert row["state"] == "ready" and row["kind"] == "created"
    assert row["base_sha"] == git(remote, "rev-parse", "HEAD")


def test_existing_owner_is_not_blocked_by_another_cards_failed_adoption(env):
    svc, store, card_id, root, *_ = env
    svc.ensure(card_id, "code", bases={"code": "main"})
    second = store.create_card(cwd=str(root), idempotency_key="same-root")["card_id"]
    assert svc.attach(second)["repositories"][0]["state"] == "error"
    svc.ensure(card_id, "code")
    with pytest.raises(WorkspaceError, match="另一张卡"):
        svc._write(second, "code", root / "code", "preparing")


def test_child_view_and_files_remain_independent_when_source_card_is_deleted(env, tmp_path):
    svc, store, parent, *_ = env
    svc.ensure(parent, "code", bases={"code": "main"})
    card_id, root = child(env, tmp_path)
    svc.ensure(card_id, "code")
    store.set_work_state(parent, "deleted")
    assert svc.view(card_id, refresh=True)["repositories"][0]["git"]["state"] == "ready"
    assert (root / "code/README.md").exists()


def test_new_card_adopts_existing_repos_and_source_selection_freezes_sibling(env, tmp_path):
    svc, store, parent, root, remote, manifest = env
    plain = repository(tmp_path / "new-main")
    (plain / ".workspace.yaml").write_text(json.dumps(manifest))
    git(plain, "clone", "-q", remote.as_uri(), "code")
    new_main = store.create_card(cwd=str(plain), idempotency_key="new-main")["card_id"]
    assert svc.attach_new(new_main)
    assert svc.records(new_main)["code"]["kind"] == "adopted"
    svc.ensure(parent, "code", bases={"code": "main"})
    sibling, sibling_root = child(env, tmp_path, "sibling")
    svc.ensure(sibling, "code")
    git(sibling_root / "code", "config", "user.name", "test")
    git(sibling_root / "code", "config", "user.email", "test@example.invalid")
    (sibling_root / "code/README.md").write_text("sibling source\n")
    git(sibling_root / "code", "commit", "-qam", "sibling commit")
    destination = repository(tmp_path / "inherited")
    inherited = store.create_card(cwd=str(destination), parent_id=parent,
                                 idempotency_key="inherited")["card_id"]
    svc.attach_new(inherited, source=sibling)
    svc.ensure(inherited, "code")
    assert (destination / "code/README.md").read_text() == "sibling source\n"
    assert (root / "code/README.md").read_text() == "initial\n"


def test_cleanup_detects_ignored_repository_under_build_directory(env):
    svc, _, card_id, root, remote, _ = env
    (root / "target").mkdir()
    git(root / "target", "clone", "-q", remote.as_uri(), "hidden")
    assert svc.cleanup_guard(card_id, root)["unknown"]


def test_late_repository_with_deleted_source_requires_explicit_branch(env, tmp_path):
    svc, store, parent, *_ = env
    card_id, _ = child(env, tmp_path)
    store.set_work_state(parent, "deleted")
    with pytest.raises(WorkspaceError, match="明确"):
        svc.ensure(card_id, "code")
    assert svc.ensure(card_id, "code", bases={"code": "main"})["repositories"][0]["state"] == "ready"


def test_deleted_tracked_directory_is_not_replaced_with_an_independent_repo(env):
    svc, _, card_id, root, *_ = env
    (root / "code").mkdir()
    (root / "code/owned.txt").write_text("part of outer repository")
    git(root, "add", "-f", "code/owned.txt")
    git(root, "commit", "-qm", "tracked directory")
    (root / "code/owned.txt").unlink()
    (root / "code").rmdir()
    with pytest.raises(WorkspaceError, match="已跟踪"):
        svc.ensure(card_id, "code", bases={"code": "main"})
    assert not (root / "code").exists()


def test_cleanup_does_not_skip_bare_repositories_or_unreadable_directories(env, monkeypatch):
    import os
    svc, _, card_id, root, remote, _ = env
    git(root, "clone", "--bare", "-q", remote.as_uri(), "other")
    assert svc.cleanup_guard(card_id, root)["unknown"]
    walk = os.walk
    def unreadable(path, **kwargs):
        kwargs["onerror"](PermissionError(13, "unreadable", str(root / "private")))
        yield from walk(path, **kwargs)
    monkeypatch.setattr(os, "walk", unreadable)
    assert any("无法检查" in r for r in svc.cleanup_guard(card_id, root)["reasons"])


def test_manifest_paths_stay_relative_to_git_root_when_card_starts_in_a_subdirectory(env):
    svc, store, card_id, root, _, _ = env
    with store.transaction() as con:
        con.execute("DELETE FROM card_workspaces WHERE card_id=?", (card_id,))
    nested = root / "docs"
    nested.mkdir()
    with store.transaction() as con:
        con.execute("UPDATE cards SET cwd=? WHERE id=?", (str(nested), card_id))
    svc.attach(card_id)
    assert svc.binding(card_id)["root"] == str(root)
    svc.ensure(card_id, "code", bases={"code": "main"})
    assert (root / "code/.git").is_dir()
    assert not (nested / "code").exists()

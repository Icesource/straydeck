"""Supplemental repositories use the same isolation and durability contracts."""
import pytest

from test_manifest_workspace import env, child, git, repository
from _card_workspace import Workspaces
from _control_plane import ControlPlaneError, Store
from _workspace_extras import definition
from _workspace_manifest import WorkspaceError


@pytest.fixture(autouse=True)
def isolated_git_ignore(tmp_path, monkeypatch):
    # Exercise a real global ignore without reading/writing the user's config.
    ignore = tmp_path / "global-ignore"
    ignore.write_text("/external/\n")
    config = tmp_path / "gitconfig"
    config.write_text(f'[core]\n  excludesFile = "{ignore}"\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return ignore


def extra_remote(tmp_path):
    return repository(tmp_path / "supplemental-remote")


def added(view):
    return next(r for r in view["repositories"] if r["id"] == view["added_repo"])


def commit(path, text):
    git(path, "config", "user.name", "test")
    git(path, "config", "user.email", "test@example.invalid")
    (path / "README.md").write_text(text)
    git(path, "commit", "-qam", text.strip())
    return git(path, "rev-parse", "HEAD")


def test_add_is_idempotent_and_family_catalog_does_not_download_or_mutate_manifest(env, tmp_path):
    svc, store, parent, root, _, _ = env
    before = svc.binding(parent)
    manifest = (root / ".workspace.yaml").read_bytes()
    sibling, sibling_root = child(env, tmp_path)
    remote = extra_remote(tmp_path)
    row = added(svc.add(parent, remote.as_uri(), base="main"))
    assert row["git"]["upstream"] == "origin/main"
    assert row["supplemental"] and row["path"].startswith("external/local/")
    assert row["state"] == "ready"
    path = root / row["path"]
    assert git(path, "rev-parse", "HEAD") == git(remote, "rev-parse", "HEAD")
    (path / "README.md").write_text("keep edits\n")
    again = added(svc.add(parent, str(remote), base="nonexistent"))
    assert again["id"] == row["id"] and again["git"]["changed_files"] == 1
    assert (root / ".workspace.yaml").read_bytes() == manifest
    assert svc.binding(parent)["snapshot_id"] == before["snapshot_id"]
    assert svc.binding(parent)["manifest"] == before["manifest"]
    other = next(r for r in svc.view(sibling)["repositories"] if r["id"] == row["id"])
    assert other["state"] == "inactive" and not other["start"]["requires_base"]
    assert not (sibling_root / row["path"]).exists()
    assert "external" not in git(root, "status", "--porcelain")
    with store.connection() as con:
        assert con.execute("SELECT COUNT(*) FROM workspace_extras").fetchone()[0] == 1


def test_adopt_keeps_existing_branch_files_and_child_uses_canonical_path_and_captured_tip(env, tmp_path):
    svc, _, parent, root, *_ = env
    remote = extra_remote(tmp_path)
    git(root, "clone", "-q", remote.as_uri(), "other")
    source = root / "other"
    git(source, "switch", "-qc", "my-existing-branch")
    expected = commit(source, "source commit\n")
    (source / "README.md").write_text("uncommitted\n")
    row = added(svc.add(parent, remote.as_uri(), adopt="other"))
    assert row["path"] == "other" and row["git"]["branch"] == "my-existing-branch"
    assert row["git"]["dirty"]
    child_id, child_root = child(env, tmp_path)
    commit(source, "later source\n")
    child_row = added(svc.add(child_id, remote.as_uri()))
    target = child_root / child_row["path"]
    assert child_row["path"].startswith("external/") and not (child_root / "other").exists()
    assert git(target, "rev-parse", "HEAD") == expected
    assert (target / "README.md").read_text() == "source commit\n"
    assert not (target / ".git/objects/info/alternates").exists()
    assert (source / "README.md").read_text() == "later source\n"
    assert child_row["source_dirty"] is True
    assert not svc.cleanup_guard(child_id, child_root)["reasons"]
    (target / "README.md").write_text("new work\n")
    assert "+new work" in svc.file_diff(child_id, row["id"], "README.md")["diff"]
    assert svc.cleanup_guard(child_id, child_root)["dirty"]
    commit(target, "child only commit\n")
    assert any("提交" in r for r in svc.cleanup_guard(child_id, child_root)["reasons"])


def test_later_source_uses_adopted_location_and_selected_sibling(env, tmp_path):
    svc, store, parent, root, *_ = env
    first, first_root = child(env, tmp_path, "first")
    remote = extra_remote(tmp_path)
    git(root, "clone", "-q", remote.as_uri(), "other")
    row = added(svc.add(parent, remote.as_uri(), adopt="other"))
    commit(root / "other", "late addition\n")
    svc.ensure(first, row["id"])
    assert next(r for r in svc.view(first)["repositories"] if r["id"] == row["id"])["git"]["upstream"] == "origin/main"
    first_repo = first_root / definition(remote.as_uri())[2]["path"]
    assert (first_repo / "README.md").read_text() == "late addition\n"
    commit(first_repo, "sibling work\n")
    second_root = repository(tmp_path / "second")
    second = store.create_card(cwd=str(second_root), parent_id=parent,
                              idempotency_key="second")["card_id"]
    svc.attach_new(second, source=first)
    svc.ensure(second, row["id"])
    assert (second_root / definition(remote.as_uri())[2]["path"] / "README.md").read_text() == "sibling work\n"
    store.set_work_state(parent, "deleted")
    assert next(r for r in svc.view(second)["repositories"] if r["id"] == row["id"])["state"] == "ready"


def test_missing_base_ignore_and_failed_fetch_are_explicit_and_retryable(env, tmp_path, isolated_git_ignore):
    svc, _, parent, root, *_ = env
    remote = extra_remote(tmp_path)
    with pytest.raises(WorkspaceError, match="明确"):
        svc.add(parent, remote.as_uri())
    isolated_git_ignore.write_text("")
    with pytest.raises(WorkspaceError) as error:
        svc.add(parent, remote.as_uri(), base="main")
    assert error.value.code == "directory_not_ignored"
    assert not (root / "external").exists()
    isolated_git_ignore.write_text("/external/\n")
    with pytest.raises(WorkspaceError):
        svc.add(parent, remote.as_uri(), base="missing")
    key, _, spec = definition(remote.as_uri())
    assert svc.records(parent)[key]["state"] == "error"
    assert not (root / spec["path"]).exists()
    assert not svc.cleanup_guard(parent, root)["reasons"]
    assert added(svc.add(parent, remote.as_uri(), base="main"))["state"] == "ready"


def test_adoption_refuses_shared_unignored_wrong_remote_and_rebinding(env, tmp_path):
    svc, store, parent, root, remote, _ = env
    extra = extra_remote(tmp_path)
    git(root, "clone", "-q", extra.as_uri(), "unignored")
    with pytest.raises(WorkspaceError) as error:
        svc.add(parent, extra.as_uri(), adopt="unignored")
    assert error.value.code == "directory_not_ignored"
    git(root, "clone", "-q", remote.as_uri(), "other")
    with pytest.raises(WorkspaceError) as error:
        svc.add(parent, extra.as_uri(), adopt="other")
    assert error.value.code == "remote_conflict"
    git(root, "clone", "-q", extra.as_uri(), "plugins")
    svc.add(parent, extra.as_uri(), adopt="plugins")
    with pytest.raises(WorkspaceError, match="不会改绑"):
        svc.add(parent, extra.as_uri(), adopt="unignored")
    other = store.create_card(cwd=str(root), parent_id=parent, idempotency_key="same")["card_id"]
    svc.attach(other)
    with pytest.raises(WorkspaceError) as error:
        svc.add(other, extra.as_uri(), adopt="plugins")
    assert error.value.code == "shared_repository"


def test_discovery_and_explicit_adoption_keep_unknown_repos_protected(env, tmp_path):
    svc, _, card, root, *_ = env
    remote = extra_remote(tmp_path)
    git(root, "clone", "-q", remote.as_uri(), "other")
    view = svc.view(card, refresh=True)
    assert [r["path"] for r in view["unregistered"]] == ["other"]
    assert svc.cleanup_guard(card, root)["unknown"]
    assert not svc.records(card)
    svc.add(card, remote.as_uri(), adopt="other")
    assert not svc.view(card, refresh=True)["unregistered"]
    assert not svc.cleanup_guard(card, root)["reasons"]


def test_declared_repo_and_symlink_or_overlapping_path_are_not_extra_copies(env, tmp_path):
    svc, _, card, root, remote, _ = env
    with pytest.raises(WorkspaceError) as error:
        svc.add(card, remote.as_uri(), base="main")
    assert error.value.code == "repository_declared"
    extra = extra_remote(tmp_path)
    (root / "external").symlink_to(tmp_path)
    with pytest.raises(WorkspaceError) as error:
        svc.add(card, extra.as_uri(), base="main")
    assert error.value.code == "path_conflict"
    (root / "external").unlink()
    with pytest.raises(WorkspaceError) as error:
        svc.add(card, extra.as_uri(), adopt="code/inner")
    assert error.value.code == "path_conflict"


@pytest.mark.parametrize("url", ["ssh://git@example.org/a/../b.git", "git@example.org:a/%2e%2e/b.git",
    "ssh://example.org/a/.git/b.git", "https://token@example.org/a/b.git",
    "https://user:pass@example.org/a/b.git", "file://remote/tmp/repo", "https://example.org/",
    "ext::sh -c ignored", "../repo", [], None])
def test_extra_url_rejects_unsafe_or_ambiguous_input(url):
    with pytest.raises(WorkspaceError):
        definition(url)


def test_transport_spelling_dedupes_and_same_basename_on_other_host_does_not_collide():
    first = definition("git@example.org:team/repo.git")
    second = definition("https://example.org/team/repo.git")
    assert first[:2] == second[:2]
    assert first[2]["path"] == second[2]["path"] == "external/example.org/team/repo"
    assert first[2]["path"] != definition("git@other.org:team/repo.git")[2]["path"]


def test_schema_upgrade_preserves_existing_bindings_and_requires_startup_owner(env):
    svc, store, parent, *_ = env
    before = svc.binding(parent)
    with store.connection() as con:
        con.execute("DROP TABLE workspace_extras")
        con.execute("PRAGMA user_version=20")
    with pytest.raises(ControlPlaneError, match="explicit migration"):
        Store(store.path).initialize()
    Store(store.path).initialize(allow_migrate=True)
    assert Workspaces(store).binding(parent) == before
    with store.connection() as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 21
        assert con.execute("SELECT COUNT(*) FROM workspace_extras").fetchone()[0] == 0


def test_add_recovery_after_rename_preserves_ownership_and_hibernated_card_cannot_add(env, tmp_path, monkeypatch):
    svc, store, parent, root, *_ = env
    remote = extra_remote(tmp_path)
    write = svc._write
    def crash(card_id, key, path, state, **details):
        if state == "ready":
            raise SystemExit("exit between rename and receipt")
        return write(card_id, key, path, state, **details)
    monkeypatch.setattr(svc, "_write", crash)
    with pytest.raises(SystemExit):
        svc.add(parent, remote.as_uri(), base="main")
    resumed = Workspaces(store)
    row = added(resumed.add(parent, remote.as_uri()))
    assert row["state"] == "ready" and row["kind"] == "created"
    store.set_work_state(parent, "archived")
    with pytest.raises(WorkspaceError) as error:
        resumed.add(parent, remote.as_uri())
    assert error.value.code == "card_hibernated"

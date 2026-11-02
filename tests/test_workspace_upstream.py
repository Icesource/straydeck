"""Remote tracking inherits explicit provenance without moving a Card's work."""
import json

import pytest

from test_manifest_workspace import env, child, git, repository
import _workspace_git as G


def test_tracking_snapshot_survives_source_branch_and_remote_name_changes(env, tmp_path):
    svc, _, parent, root, remote, _ = env
    svc.ensure(parent, "code", bases={"code": "main"})
    source = root / "code"
    git(source, "remote", "rename", "origin", "release")
    git(source, "switch", "-qc", "different-local-name")
    git(source, "branch", "--set-upstream-to=release/main")
    card, target = child(env, tmp_path)
    git(remote, "branch", "other")
    git(source, "fetch", "release")
    git(source, "branch", "--set-upstream-to=release/other")
    git(source, "switch", "-qc", "another-task")
    row = svc.ensure(card, "code")["repositories"][0]
    assert row["git"]["upstream"] == "origin/main"
    assert row["git"]["ahead"] == row["git"]["behind"] == 0
    assert git(target / "code", "remote", "get-url", "origin") == remote.as_uri()


@pytest.mark.parametrize("late", [False, True])
def test_tracking_follows_captured_branch_if_source_switches_during_read(env, tmp_path, monkeypatch, late):
    svc, _, parent, root, remote, _ = env
    if late:
        card, _ = child(env, tmp_path)
    svc.ensure(parent, "code", bases={"code": "main"})
    source = root / "code"
    git(remote, "branch", "other")
    git(source, "fetch", "origin")
    git(source, "branch", "--track", "other-task", "origin/other")
    read_head, switched = G.head, False

    def head_then_switch(path):
        nonlocal switched
        tip = read_head(path)
        if str(path) == str(source) and not switched:
            switched = True
            git(source, "switch", "other-task")
        return tip

    monkeypatch.setattr(G, "head", head_then_switch)
    if not late:
        card, _ = child(env, tmp_path)
    state = svc.ensure(card, "code")["repositories"][0]["git"]
    assert git(source, "branch", "--show-current") == "other-task"
    assert state["upstream"] == "origin/main"


@pytest.mark.parametrize("mode", ["no-upstream", "detached", "local-upstream", "different-repository"])
def test_inheritance_does_not_guess_or_track_another_repository(env, tmp_path, mode):
    svc, _, parent, root, _, _ = env
    svc.ensure(parent, "code", bases={"code": "main"})
    source = root / "code"
    git(source, "branch", "--unset-upstream")
    if mode == "detached":
        git(source, "switch", "--detach")
    elif mode == "local-upstream":
        git(source, "branch", "local-base")
        git(source, "branch", "--set-upstream-to=local-base")
    elif mode == "different-repository":
        foreign = repository(tmp_path / "foreign")
        git(source, "remote", "add", "foreign", foreign.as_uri())
        git(source, "fetch", "foreign")
        git(source, "branch", "--set-upstream-to=foreign/main")
    card, target = child(env, tmp_path)
    row = svc.ensure(card, "code")["repositories"][0]
    assert row["git"]["upstream"] is None
    assert git(target / "code", "for-each-ref", "refs/remotes") == ""


def test_configured_but_unfetched_upstream_is_visible_without_inventing_counts(env, tmp_path):
    svc, _, parent, root, *_ = env
    svc.ensure(parent, "code", bases={"code": "main"})
    source = root / "code"
    git(source, "update-ref", "-d", "refs/remotes/origin/main")
    card, target = child(env, tmp_path)
    state = svc.ensure(card, "code")["repositories"][0]["git"]
    assert state["upstream"] == "origin/main"
    assert state["ahead"] is None and state["behind"] is None
    assert git(target / "code", "for-each-ref", "refs/remotes") == ""


@pytest.mark.parametrize("detached", [False, True])
def test_legacy_snapshot_uses_recorded_branch_not_current_source_branch(env, tmp_path, detached):
    svc, store, parent, root, *_ = env
    svc.ensure(parent, "code", bases={"code": "main"})
    source = root / "code"
    if detached:
        git(source, "switch", "--detach")
    card, _ = child(env, tmp_path)
    seeds = svc.binding(card)["seeds"]
    seeds["code"].pop("upstream")
    with store.transaction() as con:
        con.execute("UPDATE card_workspaces SET seeds_json=? WHERE card_id=?", (json.dumps(seeds), card))
    git(source, "switch", "-qc", "new-task")
    git(source, "branch", "--set-upstream-to=origin/main")
    state = svc.ensure(card, "code")["repositories"][0]["git"]
    assert state["upstream"] == (None if detached else "origin/main")


def legacy_record(svc, store, card):
    record = svc.records(card)["code"]
    details = json.loads(record["details_json"])
    details.pop("upstream", None)
    with store.transaction() as con:
        con.execute("UPDATE workspace_repositories SET details_json=? WHERE card_id=? AND repo_id='code'",
                    (json.dumps(details), card))


def test_ensure_repairs_legacy_tracking_and_preserves_branch_index_and_work(env, tmp_path):
    svc, store, parent, root, _, _ = env
    svc.ensure(parent, "code", bases={"code": "main"})
    source = root / "code"
    source_branch = git(source, "branch", "--show-current")
    card, target = child(env, tmp_path)
    svc.ensure(card, "code")
    target /= "code"
    git(target, "branch", "--unset-upstream")
    legacy_record(svc, store, card)
    # The source now works on an unrelated branch; use the recorded fork branch.
    git(source, "switch", "-qc", "other-task")
    (target / "README.md").write_text("staged work\n")
    git(target, "add", "README.md")
    (target / "README.md").write_text("unstaged work\n")
    before = (G.head(target), git(target, "diff"), git(target, "diff", "--cached"))
    assert svc.view(card, refresh=True)["repositories"][0]["git"]["upstream"] is None
    state = svc.ensure(card, "code")["repositories"][0]["git"]
    assert state["upstream"] == "origin/main"
    assert (G.head(target), git(target, "diff"), git(target, "diff", "--cached")) == before
    assert svc.records(card)["code"]["base_branch"] == source_branch
    # Existing manual tracking must win, including a not-yet-fetched remote ref.
    branch = G.head(target)["branch"]
    git(target, "config", f"branch.{branch}.merge", "refs/heads/my-delivery")
    assert svc.ensure(card, "code")["repositories"][0]["git"]["upstream"] == "origin/my-delivery"


def test_ensure_repairs_legacy_base_but_leaves_user_branch_and_adoption_alone(env, tmp_path):
    svc, store, parent, root, remote, _ = env
    svc.ensure(parent, "code", bases={"code": "main"})
    target = root / "code"
    git(target, "branch", "--unset-upstream")
    legacy_record(svc, store, parent)
    assert svc.ensure(parent, "code")["repositories"][0]["git"]["upstream"] == "origin/main"
    git(target, "switch", "-qc", "user-task")
    assert svc.ensure(parent, "code")["repositories"][0]["git"]["upstream"] is None
    adopted = repository(tmp_path / "adopted")
    (adopted / ".workspace.yaml").write_bytes((root / ".workspace.yaml").read_bytes())
    git(adopted, "clone", "-q", remote.as_uri(), "code")
    git(adopted / "code", "switch", "-qc", "existing-feature")
    card = store.create_card(cwd=str(adopted), idempotency_key="adopted")["card_id"]
    svc.attach_new(card)
    assert svc.ensure(card, "code")["repositories"][0]["git"]["upstream"] is None

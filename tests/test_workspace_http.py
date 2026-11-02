"""Workspace command/response contracts at the HTTP mixin, using real Store/Git."""
from urllib.parse import urlencode

import pytest

from test_manifest_workspace import env
from _workspace_api import WorkspaceAPI
from test_manifest_workspace import git, repository


class Legacy:
    def _handle_subcard_close(self, body):
        return 200, {"legacy_close": True}

    def _handle_subcard_merge(self, body):
        return 200, {"legacy_merge": True}

    def _handle_subcard_land(self, body):
        return 200, {"legacy_land": True}


class Handler(WorkspaceAPI, Legacy):
    def __init__(self, svc):
        self.svc = svc

    def _workspace_service(self):
        return self.svc

    def _reply(self, code, body):
        return code, body

    def _subcard_identity(self, identity):
        return {"card_id": identity}


def test_workspace_api_read_prepare_and_diff(env):
    svc, _, card, root, *_ = env
    handler = Handler(svc)
    handler.path = "/api/workspace?" + urlencode({"card": card})
    status, view = handler._handle_workspace()
    assert status == 200 and view["enabled"]
    assert handler._handle_workspace_ensure({"card": card, "repo": "code"})[0] == 400
    status, view = handler._handle_workspace_ensure({"card": card, "repo": "code", "bases": {"code": "main"}})
    assert status == 200 and view["repositories"][0]["state"] == "ready"
    (root / "code/README.md").write_text("HTTP diff\n")
    handler.path = "/api/workspace/diff?" + urlencode({"card": card, "repo": "code", "path": "README.md"})
    status, result = handler._handle_workspace_diff()
    assert status == 200 and "+HTTP diff" in result["diff"]
    status, result = handler._handle_subcard_close({"id": card})
    assert status == 409 and result["needs_confirm"]
    assert handler._handle_subcard_close({"id": card, "force": True}) == (200, {"legacy_close": True})
    # Unverified data needs confirmation, just like known unsaved changes.
    svc._write(card, "code", root / "code", "error", error="unverified directory")
    status, result = handler._handle_subcard_close({"id": card})
    assert status == 409 and result["unknown"] and result["needs_confirm"]
    assert handler._handle_subcard_close({"id": card, "force": True}) == (200, {"legacy_close": True})


def test_unregistered_repository_can_be_force_deleted(env):
    svc, _, card, root, remote, _ = env
    git(root, "clone", "-q", remote.as_uri(), "other")
    handler = Handler(svc)
    status, result = handler._handle_subcard_close({"id": card})
    assert status == 409 and result["unknown"] and result["needs_confirm"]
    assert any(str(root / "other") in reason for reason in result["reasons"])
    assert handler._handle_subcard_close({"id": card, "force": True}) == (200, {"legacy_close": True})


def test_failed_git_check_can_be_force_deleted(env, monkeypatch):
    from _workspace_manifest import WorkspaceError
    import _workspace_git as G

    svc, _, card, *_ = env
    svc.ensure(card, "code", bases={"code": "main"})

    def unavailable(*args, **kwargs):
        raise WorkspaceError("Git unavailable", "git_failed")

    monkeypatch.setattr(G, "cleanup_reasons", unavailable)
    handler = Handler(svc)
    status, result = handler._handle_subcard_close({"id": card})
    assert status == 409 and result["unknown"] and result["needs_confirm"]
    assert "Git unavailable" in result["hint"]
    assert handler._handle_subcard_close({"id": card, "force": True}) == (200, {"legacy_close": True})


@pytest.mark.parametrize("body", [
    {"card": []}, {"repo": []}, {"bases": []}, {"bases": {"code": []}},
    {"group": {}}, {"manifest": []},
])
def test_invalid_http_types_are_bounded_errors(env, body):
    svc, _, card, *_ = env
    handler = Handler(svc)
    payload = {"card": card, "repo": "code", **body}
    result = (handler._handle_workspace_attach(payload) if "manifest" in body
              else handler._handle_workspace_ensure(payload))
    assert result[0] == 400


def test_workspace_blocks_all_legacy_delivery_routes_but_plain_cards_keep_behavior(env):
    svc, store, card, root, *_ = env
    handler = Handler(svc)
    for action, body in [
        (handler._handle_subcard_merge, {"id": card}),
        (handler._handle_subcard_land, {"sub_sid": card}),
        (handler._handle_subcard_land, {"merge_sid": card}),
    ]:
        assert action(body)[1]["error"] == "workspace_delivery_not_supported"
    plain = store.create_card(cwd=str(root), idempotency_key="plain-legacy")["card_id"]
    assert handler._handle_subcard_merge({"id": plain}) == (200, {"legacy_merge": True})
    assert handler._handle_subcard_close({"id": plain}) == (200, {"legacy_close": True})


def test_add_http_contract_adoption_and_diff(env, tmp_path):
    from test_manifest_workspace import git
    svc, _, card, root, *_ = env
    remote = repository(tmp_path / "extra")
    git(root, "clone", "-q", remote.as_uri(), "other")
    handler = Handler(svc)
    status, view = handler._handle_workspace_add({"card": card, "url": remote.as_uri(), "adopt": "other"})
    assert status == 200
    row = next(r for r in view["repositories"] if r["id"] == view["added_repo"])
    assert row["absolute_path"] == str(root / "other") and row["supplemental"]
    (root / "other/README.md").write_text("supplemental diff\n")
    handler.path = "/api/workspace/diff?" + urlencode({"card": card, "repo": row["id"], "path": "README.md"})
    assert "+supplemental diff" in handler._handle_workspace_diff()[1]["diff"]
    status, result = handler._handle_subcard_close({"id": card})
    assert status == 409 and result["needs_confirm"]
    for field in ("card", "url", "base", "adopt"):
        assert handler._handle_workspace_add({"card": card, "url": remote.as_uri(), field: []})[0] == 400

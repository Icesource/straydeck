"""Family archives read durable parent relations, including old and blank Cards."""
from types import SimpleNamespace
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
from _control_plane import Store
import _subcard_api


@pytest.fixture
def history(tmp_path, monkeypatch):
    store = Store(tmp_path / "control-plane.sqlite")
    store.initialize()
    monkeypatch.setattr(_subcard_api, "S", SimpleNamespace(_control_store=lambda: store))
    handler = object.__new__(_subcard_api.SubcardAPI)
    handler._reply = lambda status, payload: (status, payload)

    def read(parent):
        handler.path = "/api/subtasks?work_state=archived&parent=" + parent
        return handler._handle_subtasks()

    return store, read


def test_archived_children_survive_session_changes_and_restore_under_same_parent(history, tmp_path):
    store, read = history
    parent = store.create_card(name="主卡", idempotency_key="parent")["card_id"]
    child = store.create_card(name="历史子卡", parent_id=parent, worktree=str(tmp_path / "child"),
                              idempotency_key="child")["card_id"]
    blank = store.create_card(name="未首聊", parent_id=parent, idempotency_key="blank")["card_id"]
    store.bind_session(card_id=parent, sid="parent-current", agent="codex", event_id="parent-bind")
    for card_id, sid in [(child, "child-old"), (child, "child-current")]:
        store.bind_session(card_id=card_id, sid=sid, agent="codex", source="clear",
                           transcript_path=str(tmp_path / (sid + ".jsonl")), event_id=sid)
    store.apply_lifecycle(child, "CardArchived", event_id="archive-child", observed_at="2020-01-01T00:00:00Z")
    store.apply_lifecycle(blank, "CardArchived", event_id="archive-blank")
    status, result = read("parent-current")
    assert status == 200 and result["parent"] == parent
    assert [c["id"] for c in result["subcards"]] == [blank, child]
    assert all(c["parent_id"] == parent for c in result["subcards"])
    store.apply_lifecycle(child, "CardRestored", event_id="restore-child")
    assert store.card(child)["parent_id"] == parent
    assert store.card(child)["worktree"] == str(tmp_path / "child")
    assert [c["id"] for c in read(parent)[1]["subcards"]] == [blank]


def test_archive_read_excludes_other_families_active_snoozed_and_deleted_children(history):
    store, read = history
    parent = store.create_card(idempotency_key="parent")["card_id"]
    other = store.create_card(idempotency_key="other")["card_id"]
    for key, owner, event in [("active", parent, None), ("other-archive", other, "CardArchived"),
                              ("deleted", parent, "CardDeleted"), ("archived", parent, "CardArchived")]:
        child = store.create_card(name=key, parent_id=owner, idempotency_key=key)["card_id"]
        if event:
            store.apply_lifecycle(child, event, event_id=key + "-event")
    status, result = read(parent)
    assert status == 200
    assert [c["name"] for c in result["subcards"]] == ["archived"]
    assert read("missing-parent")[0] == 404

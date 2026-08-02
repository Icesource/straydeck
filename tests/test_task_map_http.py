import importlib.util
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
_spec = importlib.util.spec_from_file_location(
    "serve_task_map_http", REPO / "bin" / "serve.py",
)
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


def _handler(path):
    value = object.__new__(serve.Handler)
    value._reply = lambda status, payload: (status, payload)
    value.path = path
    return value


def test_task_map_resolves_root_family_and_collects_each_cards_facts(monkeypatch):
    states = [{
        "id": "root", "parent_id": None, "generation": 2,
        "cwd": "/work/root", "created_at": "1",
    }, {
        "id": "child", "parent_id": "root", "generation": 1,
        "worktree": "/work/child", "created_at": "2",
    }]

    class Store:
        def resolve_card_id(self, value):
            return value if value in {"root", "child"} else None

        def cards(self):
            return states

        def resource_overrides(self, _card_id):
            return {}

    class Reader:
        def collect(self, card, _root, _metas):
            return {"card_id": card["id"], "resources": [{
                "id": "res-" + card["id"], "card_id": card["id"],
                "type": "file", "kind": "markdown",
                "title": card["name"] + " doc", "fingerprint": card["id"],
            }]}

    captured = {}

    class Maps:
        def assemble(self, root, cards, resources, **_kwargs):
            captured.update(root=root, cards=cards, resources=resources)
            return {"root_card": {"id": root["id"]}, "resources": []}

    projections = {
        "root": {"id": "root", "name": "主卡", "sessions": [], "linked_cwds": ["/work/root"]},
        "child": {"id": "child", "name": "子卡", "sessions": [], "linked_cwds": ["/work/child"]},
    }
    monkeypatch.setattr(serve, "_control_store", lambda: Store())
    monkeypatch.setattr(serve, "_READER", Reader())
    monkeypatch.setattr(serve, "_RESOURCE_ENRICHER", None)
    monkeypatch.setattr(serve, "_TASK_MAP", Maps())
    monkeypatch.setattr(
        serve.Handler, "_reader_card",
        lambda _self, card_id: dict(projections[card_id]),
    )

    status, payload = _handler("/api/task-map?card=child")._handle_task_map()

    assert status == 200
    assert payload["root_card"]["id"] == "root"
    assert captured["root"]["id"] == "root"
    assert [row["id"] for row in captured["cards"]] == ["root", "child"]
    assert sorted(captured["resources"]) == ["child", "root"]


def test_task_map_override_is_root_scoped_typed_control_plane_state(monkeypatch):
    saved = []

    class Store:
        def resource_overrides(self, _card_id):
            return {}

        def set_resource_override(self, card_id, resource_id, **kwargs):
            saved.append((card_id, resource_id, kwargs))
            return {"revision": 1}

    class Maps:
        def assemble(self, *_args, **_kwargs):
            return {
                "resources": [{"id": "mr-one"}], "removed_resources": [],
            }

    store = Store()
    monkeypatch.setattr(serve, "_TASK_MAP", Maps())
    monkeypatch.setattr(serve, "_READER", object())
    monkeypatch.setattr(serve, "_collect_task_map_family", lambda _requested: (
        store, {"id": "root"}, {"id": "root"}, [{"id": "root"}], {"root": []},
    ))

    status, payload = _handler("/api/task-map/override")._handle_task_map_override({
        "card": "child", "resource_id": "mr-one",
        "action": "exclude_from_current", "event_id": "exclude-one",
    })

    assert status == 200
    assert payload["map_excluded"] is True
    assert saved == [("root", "mr-one", {
        "map_excluded": True, "expected_revision": 0, "event_id": "exclude-one",
    })]


def test_explicit_refresh_keeps_coalesced_signal_when_builder_is_deferred(monkeypatch):
    events = []

    class Store:
        def resource_overrides(self, _card_id):
            return {}

    class Maps:
        def refresh(self, *_args, **_kwargs):
            return False

        def assemble(self, *_args, **_kwargs):
            return {"resources": []}

    class Coordinator:
        def force(self, root_id):
            events.append(("force", root_id))

        def mark_dispatched(self, root_id):
            events.append(("dispatched", root_id))

    monkeypatch.setattr(serve, "_TASK_MAP", Maps())
    monkeypatch.setattr(serve, "_TASK_MAP_COORDINATOR", Coordinator())
    monkeypatch.setattr(serve, "_collect_task_map_family", lambda _requested: (
        Store(), {"id": "root"}, {"id": "root"}, [{"id": "root"}], {"root": []},
    ))

    status, _payload = _handler(
        "/api/task-map?card=root&refresh=1"
    )._handle_task_map()

    assert status == 200
    assert events == [("force", "root")]

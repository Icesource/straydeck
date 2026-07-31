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
        def assemble(self, root, cards, resources):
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

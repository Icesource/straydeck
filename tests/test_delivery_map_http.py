import importlib.util
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
_spec = importlib.util.spec_from_file_location(
    "serve_delivery_map_http", REPO / "bin" / "serve.py",
)
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


def _handler(path):
    value = object.__new__(serve.Handler)
    value._reply = lambda status, payload: (status, payload)
    value.path = path
    return value


def test_work_surface_views_form_a_short_lived_foreground_poll_scope():
    serve._DELIVERY_MAP_VIEWS.clear()
    serve._mark_delivery_map_view("root-a", now_ts=100)
    serve._mark_delivery_map_view("root-b", now_ts=40)

    assert serve._recent_delivery_roots(
        {"root-a", "root-b", "root-c"}, now_ts=120) == {"root-a"}
    assert serve._recent_delivery_roots(
        {"root-a", "root-c"}, now_ts=176) == set()


def test_status_poll_intervals_keep_foreground_and_board_cadences_distinct():
    assert serve._RES_POLL_FOREGROUND_INTERVAL == 30
    assert serve._RES_POLL_FOREGROUND_TTL < serve._RES_POLL_FOREGROUND_INTERVAL
    assert serve._RES_POLL_BACKGROUND_INTERVAL == 180
    assert serve._RES_POLL_BACKGROUND_TTL < serve._RES_POLL_BACKGROUND_INTERVAL


def test_first_work_surface_view_schedules_ai_instead_of_exposing_inventory(monkeypatch):
    calls = []

    class Store:
        def resource_overrides(self, _card_id):
            return {}

        def resource_dependency_overrides(self, _card_id):
            return []

    class Maps:
        def assemble(self, *_args, **_kwargs):
            state = "deterministic" if "refresh" not in calls else "building"
            return {"root_card_id": "root", "map_state": state, "resources": []}

        def refresh(self, *_args, **_kwargs):
            calls.append("refresh")
            return True

    class Coordinator:
        def mark_dispatched(self, root_id):
            calls.append(("dispatched", root_id))

    viewed = []
    monkeypatch.setattr(serve, "_DELIVERY_MAP", Maps())
    monkeypatch.setattr(serve, "_DELIVERY_MAP_COORDINATOR", Coordinator())
    monkeypatch.setattr(serve, "_READER", object())
    monkeypatch.setattr(serve, "_mark_delivery_map_view", viewed.append)
    monkeypatch.setattr(serve, "_collect_delivery_map_family", lambda _requested: (
        Store(), {"id": "root"}, {"id": "root"}, [{"id": "root"}],
        {"root": [{"id": "doc-old"}]},
    ))

    status, payload = _handler("/api/delivery-map?card=root")._handle_delivery_map()

    assert status == 200
    assert payload["map_state"] == "building"
    assert calls == ["refresh", ("dispatched", "root")]
    assert viewed == ["root"]


def test_delivery_map_joins_resource_and_dependency_overrides(monkeypatch):
    captured = {}

    class Store:
        def resource_overrides(self, card_id):
            assert card_id == "root"
            return {"doc": {"map_excluded": True}}

        def resource_dependency_overrides(self, card_id):
            assert card_id == "root"
            return [{
                "dependent_resource_id": "mr-b",
                "prerequisite_resource_id": "mr-a",
                "decision": "confirmed",
            }]

    class Maps:
        def assemble(self, root, cards, resources, **kwargs):
            captured.update(root=root, cards=cards, resources=resources, **kwargs)
            return {"root_card_id": root["id"], "deliveries": []}

    monkeypatch.setattr(serve, "_DELIVERY_MAP", Maps())
    monkeypatch.setattr(serve, "_READER", object())
    monkeypatch.setattr(serve, "_collect_delivery_map_family", lambda _requested: (
        Store(), {"id": "root"}, {"id": "root"}, [{"id": "root"}],
        {"root": []},
    ))

    status, payload = _handler("/api/delivery-map?card=child")._handle_delivery_map()

    assert status == 200
    assert payload["root_card_id"] == "root"
    assert captured["resource_overrides"]["doc"]["map_excluded"] is True
    assert captured["dependency_overrides"][0]["decision"] == "confirmed"


def test_dependency_confirmation_validates_map_before_committing(monkeypatch):
    saved = []

    class Store:
        def resource_overrides(self, _card_id):
            return {}

        def resource_dependency_overrides(self, _card_id):
            return []

        def set_resource_dependency_override(self, card_id, dependent,
                                             prerequisite, **kwargs):
            saved.append((card_id, dependent, prerequisite, kwargs))
            return {
                "card_id": card_id,
                "dependent_resource_id": dependent,
                "prerequisite_resource_id": prerequisite,
                "decision": kwargs["decision"], "revision": 1,
            }

    class Maps:
        calls = 0

        def assemble(self, *_args, **kwargs):
            self.calls += 1
            if self.calls == 2:
                assert kwargs["dependency_overrides"][0]["decision"] == "confirmed"
            return {"deliveries": [{"mrs": [{"id": "mr-a"}, {"id": "mr-b"}]}]}

    maps = Maps()
    monkeypatch.setattr(serve, "_DELIVERY_MAP", maps)
    monkeypatch.setattr(serve, "_READER", object())
    monkeypatch.setattr(serve, "_collect_delivery_map_family", lambda _requested: (
        Store(), {"id": "root"}, {"id": "root"}, [{"id": "root"}],
        {"root": []},
    ))

    status, payload = _handler(
        "/api/delivery-map/dependency"
    )._handle_delivery_dependency({
        "card": "child", "dependent": "mr-b", "prerequisite": "mr-a",
        "decision": "confirmed", "event_id": "confirm-one",
    })

    assert status == 200
    assert payload["revision"] == 1
    assert maps.calls == 2
    assert saved == [("root", "mr-b", "mr-a", {
        "decision": "confirmed", "reason": None,
        "expected_revision": 0, "event_id": "confirm-one",
    })]


def test_dependency_cycle_is_rejected_before_control_plane_write(monkeypatch):
    saved = []

    class Store:
        def resource_overrides(self, _card_id):
            return {}

        def resource_dependency_overrides(self, _card_id):
            return []

        def set_resource_dependency_override(self, *_args, **_kwargs):
            saved.append(True)

    class Maps:
        calls = 0

        def assemble(self, *_args, **_kwargs):
            self.calls += 1
            if self.calls == 2:
                raise ValueError("dependency cycle")
            return {"deliveries": [{"mrs": [{"id": "mr-a"}, {"id": "mr-b"}]}]}

    monkeypatch.setattr(serve, "_DELIVERY_MAP", Maps())
    monkeypatch.setattr(serve, "_READER", object())
    monkeypatch.setattr(serve, "_collect_delivery_map_family", lambda _requested: (
        Store(), {"id": "root"}, {"id": "root"}, [{"id": "root"}],
        {"root": []},
    ))

    status, payload = _handler(
        "/api/delivery-map/dependency"
    )._handle_delivery_dependency({
        "card": "root", "dependent": "mr-b", "prerequisite": "mr-a",
        "decision": "confirmed",
    })

    assert status == 409
    assert payload["error"] == "dependency_cycle"
    assert saved == []


def test_document_open_target_keeps_identity_and_requires_choice(monkeypatch):
    class Store:
        def resource_overrides(self, _card_id):
            return {}

        def resource_dependency_overrides(self, _card_id):
            return []

    class Maps:
        def assemble(self, *_args, **_kwargs):
            return {"resources": [{
                "id": "doc-57", "type": "DOC", "title": "DD-057",
                "document": {"occurrences": [
                    {"mr_id": "mr-a", "state": "open",
                     "review_url": "https://code/reviews/a"},
                    {"mr_id": "mr-b", "state": "open",
                     "review_url": "https://code/reviews/b"},
                ]},
            }]}

    monkeypatch.setattr(serve, "_DELIVERY_MAP", Maps())
    monkeypatch.setattr(serve, "_READER", object())
    monkeypatch.setattr(serve, "_collect_delivery_map_family", lambda _requested: (
        Store(), {"id": "root"}, {"id": "root"}, [{"id": "root"}],
        {"root": []},
    ))

    status, payload = _handler(
        "/api/delivery-map/open-target?card=child&resource=doc-57"
    )._handle_delivery_open_target()

    assert status == 409
    assert payload["resource_id"] == "doc-57"
    assert payload["reader_resource_id"] == "doc-57"
    assert payload["state"] == "choose"
    assert [row["mr_id"] for row in payload["options"]] == ["mr-a", "mr-b"]

    status, payload = _handler(
        "/api/delivery-map/open-target?card=child&resource=doc-57&mr=mr-b"
    )._handle_delivery_open_target()
    assert status == 200
    assert payload["resource_id"] == "doc-57"
    assert payload["reader_resource_id"] == "doc-57"
    assert payload["kind"] == "review"
    assert payload["url"] == "https://code/reviews/b"


def test_resource_keep_uses_existing_revision(monkeypatch):
    saved = []

    class Store:
        def resource_overrides(self, _card_id):
            return {"doc-57": {"revision": 3, "pinned": False}}

        def resource_dependency_overrides(self, _card_id):
            return []

        def set_resource_override(self, card_id, resource_id, **kwargs):
            saved.append((card_id, resource_id, kwargs))
            return {"revision": 4, "pinned": True, "map_excluded": False}

    class Maps:
        def assemble(self, *_args, **_kwargs):
            return {"resources": [{"id": "doc-57"}]}

    monkeypatch.setattr(serve, "_DELIVERY_MAP", Maps())
    monkeypatch.setattr(serve, "_READER", object())
    monkeypatch.setattr(serve, "_collect_delivery_map_family", lambda _requested: (
        Store(), {"id": "root"}, {"id": "root"}, [{"id": "root"}],
        {"root": []},
    ))

    status, payload = _handler(
        "/api/delivery-map/resource"
    )._handle_delivery_resource({
        "card": "child", "resource_id": "doc-57", "action": "keep",
        "event_id": "keep-doc",
    })

    assert status == 200
    assert payload["pinned"] is True
    assert saved == [("root", "doc-57", {
        "map_excluded": None, "pinned": True,
        "expected_revision": 3, "event_id": "keep-doc",
    })]

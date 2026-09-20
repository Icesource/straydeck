import importlib.util
import json
import os
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
os.environ.setdefault("STRAY_NO_BG", "1")
_spec = importlib.util.spec_from_file_location(
    "serve_work_map_http", REPO / "bin" / "serve.py",
)
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


def handler():
    value = object.__new__(serve.Handler)
    value._reply = lambda status, payload: (status, payload)
    return value


def test_workline_ui_module_has_a_dedicated_static_route():
    value = object.__new__(serve.Handler)
    value.path = "/workline-ui.js"
    value._authorized = lambda: True
    value._serve_file = lambda path, content_type: (path, content_type)

    assert value.do_GET() == (
        serve.WORKLINE_UI_FILE,
        "application/javascript",
    )


def test_workset_projection_asset_is_shared_by_cockpit_and_island(monkeypatch):
    monkeypatch.setattr(serve, "REPO_ROOT", REPO)
    value = object.__new__(serve.Handler)
    value._authorized = lambda: True
    value._serve_file = lambda path, content_type: (path, content_type)
    for route in ("/desktop/island/workset.js", "/prototype/workset.js"):
        value.path = route
        assert value.do_GET() == (
            REPO / "desktop" / "island" / "workset.js", "application/javascript",
        )


def test_project_layout_command_round_trips_revisioned_override(monkeypatch):
    captured = {}

    class Store:
        def apply_project_layout(self, **kwargs):
            captured.update(kwargs)
            return {"project_layout": {
                "tiers": {"hsf": "main"},
                "orders": {"main": ["hsf"], "side": ["stray"]},
            }, "revision": 7}

    monkeypatch.setattr(serve, "_control_store", lambda: Store())
    status, payload = handler()._handle_project_layout({
        "project_key": "hsf", "tier": "main",
        "main_order": ["hsf"], "side_order": ["stray"],
        "expected_revision": 6, "event_id": "layout::http",
    })

    assert status == 200
    assert payload["revision"] == 7
    assert payload["project_layout"]["tiers"] == {"hsf": "main"}
    assert captured["expected_revision"] == 6


def test_explicit_refresh_remains_a_non_blocking_diagnostic_command(
        monkeypatch, tmp_path):
    dashboard = {"workspaces": [{
        "name": "stray", "initiatives": [{"id": "family-a", "name": "A"}],
    }]}
    dashboard_path = tmp_path / "dashboard.json"
    dashboard_path.write_text(json.dumps(dashboard))
    captured = {}

    class Maps:
        enabled = True

        def load(self):
            return None

        def refresh(self, mindmap, **kwargs):
            captured["mindmap"] = mindmap
            captured.update(kwargs)
            return True

    class Store:
        def workbench(self):
            return {"active_card_id": "family-a", "open_card_ids": ["family-a"]}

    monkeypatch.setattr(serve, "DASHBOARD_JSON", dashboard_path)
    monkeypatch.setattr(serve, "_WORK_MAP", Maps())
    monkeypatch.setattr(serve, "_control_store", lambda: Store())
    monkeypatch.setattr(serve, "_canonical_card_mindmap", lambda value: value)
    for name in (
        "_attach_control_lifecycle", "_freshen_progress_from_summaries",
        "_attach_resource_urls", "_attach_resource_identity", "_attach_resource_status",
    ):
        monkeypatch.setattr(serve, name, lambda _value: None)

    status, payload = handler()._handle_refresh({"scope": "work_map"})

    assert status == 202
    assert payload == {
        "ok": True,
        "scheduled": True,
        "rebuild_project_keys": [],
        "note": "work map started in background",
    }
    assert captured["workbench"]["active_card_id"] == "family-a"
    latest = captured["latest_source"]()
    assert latest["projects"][0]["families"][0]["family_id"] == "family-a"


def test_background_loop_schedules_a_due_activity_digest(monkeypatch):
    calls = []
    schedules = []

    class Maps:
        enabled = True

        def load(self):
            return {"input_digest": "old"}

        def refresh(self, mindmap, **kwargs):
            calls.append((mindmap, kwargs))
            return True

        def update_schedule(self, value):
            schedules.append(value)

    class Gate:
        def __init__(self, **_kwargs):
            pass

        def due(self, source, snapshot):
            return source["input_digest"] != snapshot["input_digest"]

        def mark_scheduled(self):
            calls.append("marked")

        def schedule_status(self, _source, _snapshot):
            return {"activity_pending": True, "next_refresh_in_seconds": 300}

    class OneTick:
        count = 0

        def wait(self, _seconds):
            self.count += 1
            return self.count > 1

    facts = {"workspaces": [{
        "name": "stray", "initiatives": [{"id": "family-a", "name": "A"}],
    }]}
    monkeypatch.setattr(serve, "_WORK_MAP", Maps())
    monkeypatch.setattr(serve._work_map, "AutoRefreshGate", Gate)
    monkeypatch.setattr(serve, "_load_work_map_facts", lambda: (facts, {}))

    serve._work_map_auto_loop(OneTick())

    assert calls[0][0] == facts
    assert calls[0][1]["latest_source"] is serve._latest_work_map_source
    assert calls[1] == "marked"
    assert schedules == [
        {"activity_pending": True, "next_refresh_in_seconds": 300},
        {"activity_pending": True, "next_refresh_in_seconds": 300},
    ]

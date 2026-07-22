import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path


REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
_spec = importlib.util.spec_from_file_location("serve_payload_scope", os.path.join(REPO, "bin", "serve.py"))
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


class TestPayloadScope(unittest.TestCase):
    def test_dashboard_session_ids_include_family_identity(self):
        dashboard = {"workspaces": [{"initiatives": [{
            "sessions": ["card"], "origin_session": "origin",
            "parent_session_id": "parent",
        }]}]}
        self.assertEqual(serve._dashboard_session_ids(dashboard),
                         frozenset({"card", "origin", "parent"}))

    def test_locations_are_limited_to_renderable_sessions(self):
        locations = {"version": 3, "by_session_id": {
            "shown": {"cwd": "/shown"}, "old": {"cwd": "/old"},
        }}
        self.assertEqual(serve._scoped_locations(locations, {"shown"}), {
            "version": 3, "by_session_id": {"shown": {"cwd": "/shown"}},
        })

    def test_live_snapshot_reads_only_requested_hot_set(self):
        with tempfile.TemporaryDirectory() as directory:
            old = serve.LIVE_DIR
            serve.LIVE_DIR = Path(directory)
            try:
                (serve.LIVE_DIR / "shown.json").write_text(json.dumps({
                    "session_id": "shown", "status": "idle",
                    "updated_at": "2026-07-22T00:00:00Z",
                }))
                (serve.LIVE_DIR / "old.json").write_text(json.dumps({
                    "session_id": "old", "status": "idle",
                    "updated_at": "2026-07-22T00:00:00Z",
                }))
                self.assertEqual(set(serve.live_snapshot({"shown"})), {"shown"})
            finally:
                serve.LIVE_DIR = old


if __name__ == "__main__":
    unittest.main(verbosity=2)

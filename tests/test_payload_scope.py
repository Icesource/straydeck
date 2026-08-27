import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
_spec = importlib.util.spec_from_file_location("serve_payload_scope", os.path.join(REPO, "bin", "serve.py"))
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


class TestPayloadScope(unittest.TestCase):
    def test_dashboard_session_ids_include_family_identity(self):
        dashboard = {"workspaces": [{"initiatives": [{
            "sessions": ["card"], "origin_session": "origin",
            "parent_session_id": "parent", "current_session_id": "current",
        }]}]}
        self.assertEqual(serve._dashboard_session_ids(dashboard),
                         frozenset({"card", "origin", "parent", "current"}))

    def test_hot_set_projects_current_session_from_rendered_origin(self):
        with tempfile.TemporaryDirectory() as directory:
            old_cache = serve.CACHE_DIR
            old_dashboard = serve.DASHBOARD_JSON
            old_terminal_tabs = serve._control_terminal_tabs_doc
            serve.CACHE_DIR = Path(directory)
            serve.DASHBOARD_JSON = Path(directory) / "dashboard.json"
            serve.DASHBOARD_JSON.write_text(
                '{"workspaces":[{"initiatives":[{"sessions":["origin"]}]}]}'
            )
            store = serve._control_store()
            card = store.create_card(
                name="热集续聊卡", agent="codex", cwd="/repo",
                idempotency_key="hot-current", launch_token="hot-current",
            )
            store.bind_session(
                sid="origin", agent="codex", launch_token="hot-current",
                transcript_path=str(Path(directory) / "rollout-hot.jsonl"),
                event_id="bind-hot-origin",
            )
            store.bind_session(
                sid="current", agent="codex", source="resume",
                card_id=card["card_id"],
                transcript_path=str(Path(directory) / "rollout-hot.jsonl"),
                event_id="bind-hot-current",
            )
            store.bind_system_tab_session("chat::codex", "chat-current")
            serve._DASHBOARD_SID_CACHE.update(mtime=-1, sids=frozenset())
            serve._control_terminal_tabs_doc = lambda: {"sids": []}
            try:
                self.assertTrue({"origin", "current", "chat-current"}.issubset(
                    serve._ui_live_session_ids()
                ))
            finally:
                serve.CACHE_DIR = old_cache
                serve.DASHBOARD_JSON = old_dashboard
                serve._control_terminal_tabs_doc = old_terminal_tabs
                serve._DASHBOARD_SID_CACHE.update(mtime=-1, sids=frozenset())

    def test_locations_are_limited_to_renderable_sessions(self):
        locations = {"version": 3, "by_session_id": {
            "shown": {"cwd": "/shown"}, "old": {"cwd": "/old"},
        }}
        self.assertEqual(serve._scoped_locations(locations, {"shown"}), {
            "version": 3, "by_session_id": {"shown": {"cwd": "/shown"}},
        })

    def test_live_snapshot_reads_only_requested_hot_set(self):
        with tempfile.TemporaryDirectory() as directory:
            old = serve.CACHE_DIR
            serve.CACHE_DIR = Path(directory)
            try:
                store = serve._control_store()
                for sid in ("shown", "old"):
                    card = store.create_card(
                        name=sid, agent="codex", cwd="/repo",
                        idempotency_key="create-" + sid,
                    )
                    store.bind_session(
                        sid=sid, agent="codex", source="external",
                        card_id=card["card_id"],
                        transcript_path=str(Path(directory) / (sid + ".jsonl")),
                        event_id="bind-" + sid,
                    )
                    store.apply_lifecycle(
                        card["card_id"], "CardIdled",
                        event_id="idle-" + sid,
                    )
                self.assertEqual(set(serve.live_snapshot({"shown"})), {"shown"})
            finally:
                serve.CACHE_DIR = old

    def test_live_snapshot_survives_attention_inbox_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            old = serve.CACHE_DIR
            serve.CACHE_DIR = Path(directory)
            try:
                store = serve._control_store()
                card = store.create_card(
                    name="shown", agent="codex", cwd="/repo",
                    idempotency_key="create-shown",
                )
                store.bind_session(
                    sid="shown", agent="codex", source="external",
                    card_id=card["card_id"],
                    transcript_path=str(Path(directory) / "shown.jsonl"),
                    event_id="bind-shown",
                )
                store.apply_lifecycle(
                    card["card_id"], "CardIdled",
                    event_id="idle-shown",
                )
                with mock.patch.object(
                        serve._attention, "drain",
                        side_effect=OSError("damaged inbox")) as drain:
                    self.assertEqual(
                        set(serve.live_snapshot({"shown"})), {"shown"},
                    )
                drain.assert_not_called()
            finally:
                serve.CACHE_DIR = old


if __name__ == "__main__":
    unittest.main(verbosity=2)

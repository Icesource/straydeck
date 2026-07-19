"""Regression for the SessionStart-clobbers-needs_you bug (用户 2026-06-18).

A card sat in 等你 (needs_you) for a long time; clicking it merely opened/
resumed the session, which fires a SessionStart hook → that used to overwrite
the live record with `idle`, silently demoting the card to 闲置 even though the
user never answered. SessionStart must NOT downgrade an attention-pending
status (needs_you / done_unread) — opening a card ≠ acting on it.
"""
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "bin" / "live-state.py"


def _load():
    spec = importlib.util.spec_from_file_location("live_state_hook", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestSessionStartNoDowngrade(unittest.TestCase):
    def setUp(self):
        self.mod = _load()
        self.dir = tempfile.mkdtemp(prefix="stray-livehook-")
        self.live = Path(self.dir) / "live"
        self.live.mkdir()
        self.mod.LIVE_DIR = self.live
        self.sid = "11111111-2222-3333-4444-555555555555"
        self.binds = []
        self.mod._bind_codex_sid = lambda sid, cwd: self.binds.append((sid, cwd))

    def _prev(self, status, status_since="2026-06-09T09:50:13Z"):
        (self.live / f"{self.sid}.json").write_text(json.dumps({
            "session_id": self.sid, "status": status,
            "status_since": status_since, "started_at": "2026-06-05T07:24:09Z",
        }))

    def _fire(self, event, status_field=None):
        payload = {"session_id": self.sid, "hook_event_name": event,
                   "cwd": "/tmp/x"}
        if status_field:
            payload["source"] = status_field
        self.mod.read_stdin_with_timeout = lambda *a, **k: json.dumps(payload)
        self.mod.main()

    def _status(self):
        return json.loads((self.live / f"{self.sid}.json").read_text())

    def test_session_start_preserves_needs_you(self):
        self._prev("needs_you")
        self._fire("SessionStart")
        rec = self._status()
        self.assertEqual(rec["status"], "needs_you")
        # the since-timer must not reset either (it's been waiting a week)
        self.assertEqual(rec["status_since"], "2026-06-09T09:50:13Z")

    def test_session_start_preserves_done_unread(self):
        self._prev("done_unread")
        self._fire("SessionStart")
        self.assertEqual(self._status()["status"], "done_unread")

    def test_session_start_sets_idle_when_prev_idle(self):
        self._prev("idle")
        self._fire("SessionStart")
        self.assertEqual(self._status()["status"], "idle")

    def test_session_start_overrides_stale_running(self):
        # a crashed 'running' turn → opening the session reads idle (the old net
        # that catches Ctrl-C/crash sessions still works for non-pending states)
        self._prev("running")
        self._fire("SessionStart")
        self.assertEqual(self._status()["status"], "idle")

    def test_session_start_with_no_prior_record_is_idle(self):
        self._fire("SessionStart")
        self.assertEqual(self._status()["status"], "idle")

    def test_user_prompt_submit_clears_needs_you_to_running(self):
        # the ONLY thing that clears 等你: actually engaging.
        self._prev("needs_you")
        self._fire("UserPromptSubmit")
        self.assertEqual(self._status()["status"], "running")

    def test_codex_identity_binds_only_on_session_start(self):
        self.mod.read_stdin_with_timeout = lambda *a, **k: json.dumps({
            "session_id": self.sid, "hook_event_name": "SessionStart", "cwd": "/tmp/x",
        })
        self.mod.main(["--agent", "codex"])
        self.assertEqual(self.binds, [(self.sid, "/tmp/x")])

        for event in ("UserPromptSubmit", "Stop", "PermissionRequest"):
            self.mod.read_stdin_with_timeout = lambda *a, event=event, **k: json.dumps({
                "session_id": "later-worker", "hook_event_name": event, "cwd": "/tmp/x",
            })
            self.mod.main(["--agent", "codex"])
        self.assertEqual(self.binds, [(self.sid, "/tmp/x")])


if __name__ == "__main__":
    unittest.main(verbosity=2)

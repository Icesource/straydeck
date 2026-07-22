"""DD-041 slice 2 + slice 4: the Happy global toggle (config round-trip) and the
register pass (daemon-list parsing, pid→hid mapping, candidate filtering).

Covers the pure logic without launching real happy/claude processes — the
process-lifecycle bits (`_happy_register_one`) are exercised by the real-happy
smoke (tests/smoke_happy_register.py), not here.
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
_spec = importlib.util.spec_from_file_location("serve", os.path.join(REPO, "bin", "serve.py"))
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


class TestHappyConfigToggle(unittest.TestCase):
    """Slice 2: the global toggle persists to cache/config.json and round-trips,
    preserving other keys."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._orig = serve.CACHE_DIR
        serve.CACHE_DIR = Path(self.tmp)
        # neutralise env so _happy_state reads only config
        self._env = os.environ.pop("STRAY_HAPPY", None)

    def tearDown(self):
        serve.CACHE_DIR = self._orig
        if self._env is not None:
            os.environ["STRAY_HAPPY"] = self._env

    def test_set_and_read_back(self):
        self.assertFalse(serve._happy_config_on())          # default off
        serve._set_happy_config(True)
        self.assertTrue(serve._happy_config_on())
        serve._set_happy_config(False)
        self.assertFalse(serve._happy_config_on())

    def test_preserves_other_keys(self):
        (Path(self.tmp) / "config.json").write_text(
            json.dumps({"lang": "en", "main_workspaces": ["hsf"]}))
        serve._set_happy_config(True)
        cfg = json.loads((Path(self.tmp) / "config.json").read_text())
        self.assertEqual(cfg["lang"], "en")
        self.assertEqual(cfg["main_workspaces"], ["hsf"])
        self.assertTrue(cfg["happy_terminal"])

    def test_state_reports_config_and_install(self):
        serve._set_happy_config(True)
        # force the install probe deterministic
        orig = serve._has_happy
        try:
            serve._has_happy = lambda: False
            s = serve._happy_state()
            self.assertTrue(s["config"])
            self.assertFalse(s["installed"])
            self.assertFalse(s["enabled"])           # config on but not installed → ineffective
            self.assertFalse(s["env_forced"])
        finally:
            serve._has_happy = orig


# A faithful copy of real `happy daemon list` output: a human header line then a
# pretty-printed JSON array. The pid for a --resume session reports the claude
# session id on its command line (the only local link, since sessions.json is
# E2E-encrypted).
_REAL_LIST = """Active sessions:
[
  {
    "startedBy": "happy directly - likely by user from terminal",
    "happySessionId": "cmqngf7r04mk0wc0uw4z32q29",
    "pid": 15603
  },
  {
    "startedBy": "happy directly - likely by user from terminal",
    "happySessionId": "cmqnqr5r8xic2wc0ucmsphk2o",
    "pid": 92967
  }
]"""


class TestDaemonListParsing(unittest.TestCase):
    """Slice 4: parse `happy daemon list` even with the leading human header."""

    def test_parses_array_after_header(self):
        orig = serve._happy_cli
        try:
            serve._happy_cli = lambda args, timeout=20.0: (0, _REAL_LIST, "")
            sess = serve._happy_daemon_sessions()
            self.assertEqual(len(sess), 2)
            self.assertEqual(sess[0]["happySessionId"], "cmqngf7r04mk0wc0uw4z32q29")
            self.assertEqual(sess[1]["pid"], 92967)
        finally:
            serve._happy_cli = orig

    def test_nonzero_rc_yields_empty(self):
        orig = serve._happy_cli
        try:
            serve._happy_cli = lambda args, timeout=20.0: (1, "", "No daemon running")
            self.assertEqual(serve._happy_daemon_sessions(), [])
        finally:
            serve._happy_cli = orig

    def test_no_array_yields_empty(self):
        orig = serve._happy_cli
        try:
            serve._happy_cli = lambda args, timeout=20.0: (0, "No active sessions", "")
            self.assertEqual(serve._happy_daemon_sessions(), [])
        finally:
            serve._happy_cli = orig


class TestHidForSid(unittest.TestCase):
    """Slice 4: map a claude sid → happySessionId via the daemon-listed pid's
    command line (`--resume <sid>`)."""

    def test_matches_by_resume_cmdline(self):
        sid = "f5850eb9-87e0-4434-82b0-3d89321e9ac0"
        sessions = [
            {"happySessionId": "HID_A", "pid": 15603},
            {"happySessionId": "HID_B", "pid": 92967},
        ]
        cmdlines = {
            15603: "node .../index.mjs",
            92967: "node .../index.mjs --dangerously-skip-permissions --resume " + sid,
        }
        o1, o2 = serve._happy_daemon_sessions, serve._pid_cmdline
        try:
            serve._happy_daemon_sessions = lambda: sessions
            serve._pid_cmdline = lambda pid: cmdlines.get(pid, "")
            self.assertEqual(serve._happy_hid_for_sid(sid), "HID_B")
        finally:
            serve._happy_daemon_sessions, serve._pid_cmdline = o1, o2

    def test_no_match_returns_none(self):
        o1, o2 = serve._happy_daemon_sessions, serve._pid_cmdline
        try:
            serve._happy_daemon_sessions = lambda: [{"happySessionId": "X", "pid": 1}]
            serve._pid_cmdline = lambda pid: "node .../index.mjs"
            self.assertIsNone(serve._happy_hid_for_sid("some-sid"))
        finally:
            serve._happy_daemon_sessions, serve._pid_cmdline = o1, o2

    def test_empty_sid_is_none(self):
        self.assertIsNone(serve._happy_hid_for_sid(""))


class TestRegisterCandidates(unittest.TestCase):
    """Slice 4: the pass targets idle active cards the computer never opened —
    skip filed / generating / already-open / already-registered."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._dash = serve.DASHBOARD_JSON
        self._reg = serve.HAPPY_REGISTRY_JSON
        self._cache = serve.CACHE_DIR
        serve.CACHE_DIR = Path(self.tmp)
        serve.DASHBOARD_JSON = Path(self.tmp) / "dashboard.json"
        serve.HAPPY_REGISTRY_JSON = Path(self.tmp) / "happy_registry.json"
        # neutralise live state + terminals + holder probes
        self._live = serve.live_snapshot
        self._terms = serve._TERMINALS
        self._pidalive = serve._pid_alive
        self._holder = serve._holder_session_alive
        self._agent_for_sid = serve._agent_for_sid
        # Production scopes the snapshot to the candidate sid hot-set.  Keep
        # this double interface-compatible so the test exercises candidate
        # policy instead of pinning an obsolete call signature.
        serve.live_snapshot = lambda sids=None: self.live
        serve._TERMINALS = {}
        serve._pid_alive = lambda pid: True
        serve._holder_session_alive = lambda ent: True
        serve._agent_for_sid = lambda sid: serve._agent.agent_for("claude")
        self.live = {}

    def tearDown(self):
        serve.DASHBOARD_JSON = self._dash
        serve.HAPPY_REGISTRY_JSON = self._reg
        serve.CACHE_DIR = self._cache
        serve.live_snapshot = self._live
        serve._TERMINALS = self._terms
        serve._pid_alive = self._pidalive
        serve._holder_session_alive = self._holder
        serve._agent_for_sid = self._agent_for_sid

    def _dashboard(self, cards):
        serve.DASHBOARD_JSON.write_text(json.dumps(
            {"workspaces": [{"initiatives": cards}]}))

    def test_picks_plain_idle_active_card(self):
        self._dashboard([{"sessions": ["sid-active"], "status": "needs_you"}])
        self.assertEqual(serve._happy_register_candidates(), ["sid-active"])

    def test_skips_filed_running_and_open(self):
        self._dashboard([
            {"sessions": ["sid-done"], "status": "done"},
            {"sessions": ["sid-archived"], "status": "archived"},
            {"sessions": ["sid-paused"], "status": "paused"},
            {"sessions": ["sid-sealed"], "status": "needs_you", "sealed": True},
            {"sessions": ["sid-gen"], "status": "needs_you"},
            {"sessions": ["sid-open"], "status": "needs_you"},
            {"sessions": ["sid-ok"], "status": "needs_you"},
            {"sessions": [], "status": "needs_you"},          # no sid
        ])
        self.live = {"sid-gen": {"status": "running"}}
        serve._TERMINALS = {"sid-open": {"pid": 123}}
        cands = serve._happy_register_candidates()
        self.assertEqual(cands, ["sid-ok"])

    def test_skips_already_registered_unless_force(self):
        self._dashboard([{"sessions": ["sid-x"], "status": "needs_you"}])
        serve.HAPPY_REGISTRY_JSON.write_text(json.dumps({"sid-x": {"ok": True}}))
        self.assertEqual(serve._happy_register_candidates(), [])
        self.assertEqual(serve._happy_register_candidates(force=True), ["sid-x"])

    def test_exclude_list(self):
        self._dashboard([{"sessions": ["sid-x"], "status": "needs_you"}])
        self.assertEqual(serve._happy_register_candidates(exclude=["sid-x"]), [])

    def test_skips_codex_cards(self):
        self._dashboard([
            {"sessions": ["sid-claude"], "status": "needs_you"},
            {"sessions": ["sid-codex"], "status": "needs_you"},
        ])
        serve._agent_for_sid = lambda sid: (
            serve._agent.CodexAgent() if sid == "sid-codex"
            else serve._agent.ClaudeAgent())
        self.assertEqual(serve._happy_register_candidates(), ["sid-claude"])


class TestRegisterOneAgentGuard(unittest.TestCase):
    def test_rejects_codex_before_spawning(self):
        original = serve._agent_for_sid
        try:
            serve._agent_for_sid = lambda sid: serve._agent.CodexAgent()
            self.assertEqual(
                serve._happy_register_one("codex-sid"),
                {"sid": "codex-sid", "ok": False, "reason": "unsupported_agent"},
            )
        finally:
            serve._agent_for_sid = original


class TestRegisterPassGuards(unittest.TestCase):
    """Slice 4: the pass is a no-op when Happy is off, and won't overlap itself."""

    def test_noop_when_happy_off(self):
        orig = serve._happy_enabled
        try:
            serve._happy_enabled = lambda: False
            self.assertEqual(serve._happy_register_pass()["reason"], "happy_off")
        finally:
            serve._happy_enabled = orig

    def test_no_overlap(self):
        orig = serve._happy_enabled
        try:
            serve._happy_enabled = lambda: True
            serve._HAPPY_PASS["running"] = True
            self.assertEqual(serve._happy_register_pass()["reason"], "already_running")
        finally:
            serve._happy_enabled = orig
            serve._HAPPY_PASS["running"] = False


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Regression for '终端打不开' (用户 2026-06-18): serve is fine but a webterminal
won't open. Root cause: terminal-open reused a ttyd whenever its PID was alive,
never checking that the tmux holder session INSIDE it still existed. A ttyd whose
holder died (claude exited / tmux server crashed) keeps running but its
`tmux attach` target is gone → it paints a BLANK terminal. They also pile up
(10 ttyd / 5 holders observed).

These cover the pure decision logic that drives both the self-healing open
(reuse only when the holder is alive) and the periodic reaper.
"""
import importlib.util
import os
import sys
import unittest
import tempfile
from pathlib import Path
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
_spec = importlib.util.spec_from_file_location("serve", os.path.join(REPO, "bin", "serve.py"))
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


class TestClassifyTerminals(unittest.TestCase):
    def setUp(self):
        # ttyd pid alive iff > 0; holder alive iff ent["holder_ok"]
        self.alive = lambda pid: bool(pid) and int(pid) > 0
        self.holder = lambda ent: bool(ent.get("holder_ok"))

    def test_keep_only_when_whole_chain_alive(self):
        reg = {"s1": {"pid": 100, "holder_ok": True}}
        keep, reap = serve._classify_terminals(reg, self.alive, self.holder)
        self.assertIn("s1", keep)
        self.assertEqual(reap, {})

    def test_dead_ttyd_is_reaped(self):
        reg = {"s1": {"pid": 0, "holder_ok": True}}
        keep, reap = serve._classify_terminals(reg, self.alive, self.holder)
        self.assertEqual(keep, {})
        self.assertEqual(reap["s1"][0], "dead_ttyd")

    def test_live_ttyd_dead_holder_is_reaped_as_blank(self):
        # THE bug: ttyd alive but holder gone → blank terminal → '打不开'.
        reg = {"s1": {"pid": 100, "holder_ok": False}}
        keep, reap = serve._classify_terminals(reg, self.alive, self.holder)
        self.assertEqual(keep, {})
        self.assertEqual(reap["s1"][0], "dead_holder")

    def test_mixed_registry_partitions_correctly(self):
        reg = {
            "good": {"pid": 100, "holder_ok": True},
            "deadttyd": {"pid": 0, "holder_ok": True},
            "blank": {"pid": 100, "holder_ok": False},
        }
        keep, reap = serve._classify_terminals(reg, self.alive, self.holder)
        self.assertEqual(set(keep), {"good"})
        self.assertEqual(set(reap), {"deadttyd", "blank"})


class TestHolderSessionAlive(unittest.TestCase):
    def test_no_holder_entry_is_trivially_alive(self):
        # direct-resume terminal (no tmux/screen) — nothing to probe.
        self.assertTrue(serve._holder_session_alive({"holder": None}))
        self.assertTrue(serve._holder_session_alive({}))

    def test_tmux_holder_without_name_is_dead(self):
        # can't probe a nameless holder → treat as dead so we respawn, never
        # reuse a terminal we can't verify.
        self.assertFalse(serve._holder_session_alive({"holder": "tmux", "name": ""}))


class TestTerminalVisible(unittest.TestCase):
    def visible(self, ent, now=100):
        return serve._terminal_visible(
            ent, holder="tmux", pid_alive=lambda pid: pid == 7,
            port_listening=lambda port: port == 9876,
            holder_alive=lambda item: bool(item.get("holder_ok")),
            now=now, fresh_sec=15)

    def test_newborn_is_published_before_port_and_holder_are_ready(self):
        ent = {"pid": 7, "port": 0, "holder": "tmux", "based": True,
               "spawned_at": 99, "holder_ok": False}
        self.assertTrue(self.visible(ent))

    def test_established_terminal_requires_full_live_chain(self):
        base = {"pid": 7, "port": 9876, "holder": "tmux", "based": True,
                "spawned_at": 1, "holder_ok": True}
        self.assertTrue(self.visible(base))
        self.assertFalse(self.visible({**base, "holder_ok": False}))
        self.assertFalse(self.visible({**base, "port": 0}))

    def test_wrong_holder_or_old_unbased_terminal_is_hidden(self):
        fresh = {"pid": 7, "port": 0, "holder": "screen", "based": True,
                 "spawned_at": 99, "holder_ok": False}
        self.assertFalse(self.visible(fresh))
        self.assertFalse(self.visible({**fresh, "holder": "tmux", "based": False}))


class TestTerminalTabIntent(unittest.TestCase):
    def test_liveness_never_forgets_tabs_only_explicit_close_does(self):
        with tempfile.TemporaryDirectory() as d:
            old = serve.TERMINAL_TABS_JSON
            serve.TERMINAL_TABS_JSON = Path(d) / "tabs.json"
            try:
                serve._remember_terminal_tabs(["a", "b"], "b")
                serve._remember_terminal_tabs(["c"], "c")
                self.assertEqual(serve._load_terminal_tabs(), {"sids": ["a", "b", "c"], "active": "c"})
                serve._forget_terminal_tab("b")
                self.assertEqual(serve._load_terminal_tabs()["sids"], ["a", "c"])
                serve._forget_terminal_tab("c")
                self.assertEqual(serve._load_terminal_tabs(), {"sids": ["a"], "active": "a"})
            finally:
                serve.TERMINAL_TABS_JSON = old

    def test_refresh_restarts_holder_and_preserves_tab_intent(self):
        h = object.__new__(serve.Handler)
        h._reply = lambda status, payload: (status, payload)
        h._close_terminal = mock.Mock()
        h._open_terminal = mock.Mock(return_value=(200, {"url": "/term/card"}))
        with mock.patch.object(serve.shutil, "which", return_value="/opt/ttyd"), \
             mock.patch.object(serve, "_rekey_captured_terminals"), \
             mock.patch.object(serve, "_remember_terminal_tabs") as remember:
            result = h._handle_terminal_refresh({"sid": "card"})
        self.assertEqual(result, (200, {"url": "/term/card"}))
        h._close_terminal.assert_called_once_with("card", kill_holder=True)
        remember.assert_called_once_with(["card"], "card")
        h._open_terminal.assert_called_once_with("card", {"sid": "card", "refreshed": True}, "/opt/ttyd")

    def test_api_accepts_actions_not_stale_full_snapshots(self):
        with tempfile.TemporaryDirectory() as d:
            old = serve.TERMINAL_TABS_JSON
            serve.TERMINAL_TABS_JSON = Path(d) / "tabs.json"
            h = object.__new__(serve.Handler)
            h._reply = lambda status, payload: (status, payload)
            try:
                h._handle_terminal_tabs({"action": "open", "sid": "kept"})
                # A stale work surface may still hold this old array. It is a read,
                # never a union/replace command, so closed tabs cannot resurrect.
                h._handle_terminal_tabs({"sids": ["kept", "ghost"]})
                self.assertEqual(serve._load_terminal_tabs()["sids"], ["kept"])
                h._handle_terminal_tabs({"action": "close", "sid": "kept"})
                self.assertEqual(serve._load_terminal_tabs()["sids"], [])
            finally:
                serve.TERMINAL_TABS_JSON = old


if __name__ == "__main__":
    unittest.main(verbosity=2)

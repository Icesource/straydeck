"""Tests for the hardened restart path (bin/_deploy.py).

The whole point of _deploy is "a code iteration can never take down the LAN
service", so the deploy gate itself MUST be tested:
  - compile_all catches a syntax error (the cheap first gate)
  - smoke() actually boots the REAL serve.py fully isolated and gets /ping
    (the gate that proves a candidate is live before prod is touched)
  - build_plist produces a valid, launchd-shaped agent with a usable PATH

No launchd calls here (install/kickstart need the real user domain); those are
exercised by the cutover, not unit tests.
"""
import importlib.util
import plistlib
import tempfile
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEPLOY = HERE.parent / "bin" / "_deploy.py"


def _load():
    spec = importlib.util.spec_from_file_location("stray_deploy", DEPLOY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestPreflight(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load()

    def test_compile_all_passes_on_real_bin(self):
        ok, err = self.mod.compile_all()
        self.assertTrue(ok, f"real bin/*.py failed to compile: {err}")

    def test_compile_all_catches_syntax_error(self):
        d = tempfile.mkdtemp(prefix="stray-badpy-")
        (Path(d) / "broken.py").write_text("def x(:\n  pass\n")
        ok, err = self.mod.compile_all(root=Path(d))
        self.assertFalse(ok)
        self.assertIn("broken.py", err)

    def test_free_port_is_usable(self):
        p = self.mod._free_port()
        self.assertIsInstance(p, int)
        self.assertGreater(p, 1024)

    def test_smoke_boots_real_serve_isolated(self):
        # The keystone: the real serve.py must boot on a throwaway port + private
        # tmux socket + throwaway cache and answer /ping. This IS the guarantee
        # that `stray restart` won't promote a dead candidate.
        ok, detail = self.mod.smoke(timeout=25)
        self.assertTrue(ok, f"smoke boot failed: {detail}")

    def test_smoke_uses_private_socket_not_prod(self):
        self.assertNotEqual(self.mod.SMOKE_TMUX_SOCKET, self.mod.PROD_TMUX_SOCKET)
        self.assertEqual(self.mod.PROD_TMUX_SOCKET, "stray")

    def test_complete_restart_replaces_serve_before_desktop(self):
        events = []
        with (
            mock.patch.object(
                self.mod, "build_desktop_candidate",
                side_effect=lambda: (events.append("build") or (True, "ready")),
            ),
            mock.patch.object(
                self.mod, "cmd_serve_restart",
                side_effect=lambda: (events.append("serve") or 0),
            ),
            mock.patch.object(
                self.mod, "restart_desktop",
                side_effect=lambda: (events.append("desktop") or (True, "ready")),
            ),
        ):
            self.assertEqual(self.mod.cmd_restart(), 0)
        self.assertEqual(events, ["build", "serve", "desktop"])

    def test_failed_serve_keeps_current_desktop(self):
        with (
            mock.patch.object(
                self.mod, "build_desktop_candidate", return_value=(True, "ready"),
            ),
            mock.patch.object(self.mod, "cmd_serve_restart", return_value=1),
            mock.patch.object(self.mod, "restart_desktop") as restart_desktop,
        ):
            self.assertEqual(self.mod.cmd_restart(), 1)
        restart_desktop.assert_not_called()

    def test_serve_only_is_reserved_for_desktop_runner(self):
        with mock.patch.object(self.mod, "cmd_serve_restart", return_value=7) as restart:
            self.assertEqual(self.mod.main(["--serve-only"]), 7)
        restart.assert_called_once_with()


class TestPlist(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load()

    def test_plist_shape(self):
        pl = self.mod.build_plist(lan=True)
        self.assertEqual(pl["Label"], "com.claude-stray.serve")
        self.assertTrue(pl["KeepAlive"])          # crash recovery
        self.assertTrue(pl["RunAtLoad"])          # start at login
        self.assertIn("--lan", pl["ProgramArguments"])
        self.assertIn("serve.py", " ".join(pl["ProgramArguments"]))

    def test_plist_path_has_homebrew(self):
        pl = self.mod.build_plist()
        path = pl["EnvironmentVariables"]["PATH"]
        # launchd's bare PATH would starve serve of tmux/ttyd/claude — we must
        # inject the real tool dirs.
        self.assertIn("/opt/homebrew/bin", path)

    def test_plist_serializes(self):
        # must be writable as a real plist (no non-serializable values)
        data = plistlib.dumps(self.mod.build_plist())
        self.assertIn(b"com.claude-stray.serve", data)

    def test_plist_no_lan_omits_flag(self):
        pl = self.mod.build_plist(lan=False)
        self.assertNotIn("--lan", pl["ProgramArguments"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

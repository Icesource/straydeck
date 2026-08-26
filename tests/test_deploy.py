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

    def test_default_restart_submits_and_returns_without_running_foreground(self):
        with (
            mock.patch.object(
                self.mod, "submit_restart", return_value=(True, "job-123"),
            ) as submit,
            mock.patch.object(self.mod, "cmd_restart") as foreground,
        ):
            self.assertEqual(self.mod.main([]), 0)
        submit.assert_called_once_with()
        foreground.assert_not_called()

    def test_wait_runs_the_verified_restart_in_foreground(self):
        with (
            mock.patch.object(self.mod, "submit_restart") as submit,
            mock.patch.object(self.mod, "cmd_restart", return_value=3) as foreground,
        ):
            self.assertEqual(self.mod.main(["--wait"]), 3)
        foreground.assert_called_once_with()
        submit.assert_not_called()

    def test_worker_records_verified_release_and_notifies(self):
        with tempfile.TemporaryDirectory(prefix="stray-restart-state-") as tmp:
            state = Path(tmp) / "restart-state.json"
            lock = Path(tmp) / "restart.lock"
            with (
                mock.patch.object(self.mod, "RESTART_STATE", state),
                mock.patch.object(self.mod, "RESTART_LOCK", lock),
                mock.patch.object(self.mod, "cmd_restart", return_value=0),
                mock.patch.object(
                    self.mod, "source_identity",
                    return_value={"source_digest": "abc123latest"},
                ),
                mock.patch.object(
                    self.mod, "_desktop_digest", return_value="binary123",
                ),
                mock.patch.object(self.mod, "_notify") as notify,
            ):
                self.assertEqual(self.mod.run_restart_worker("job-verified"), 0)
                payload = self.mod.restart_state()
        self.assertEqual(payload["state"], "succeeded")
        self.assertEqual(payload["source_digest"], "abc123latest")
        self.assertEqual(payload["desktop_binary_digest"], "binary123")
        notify.assert_called_once()

    def test_submit_uses_an_independent_one_shot_launchd_job(self):
        with tempfile.TemporaryDirectory(prefix="stray-submit-state-") as tmp:
            state = Path(tmp) / "restart-state.json"
            missing = mock.Mock(returncode=1, stdout="", stderr="")
            completed = mock.Mock(returncode=0, stdout="", stderr="")
            with (
                mock.patch.object(self.mod, "RESTART_STATE", state),
                mock.patch.object(self.mod.sys, "platform", "darwin"),
                mock.patch.object(self.mod.shutil, "which", return_value="/bin/launchctl"),
                mock.patch.object(self.mod, "RESTART_PLIST", Path(tmp) / "worker.plist"),
                mock.patch.object(self.mod.subprocess, "run", return_value=completed) as run,
            ):
                ok, job_id = self.mod.submit_restart()
                payload = self.mod.restart_state()
                worker = plistlib.loads((Path(tmp) / "worker.plist").read_bytes())
        self.assertTrue(ok)
        self.assertEqual(payload["state"], "queued")
        self.assertEqual(payload["job_id"], job_id)
        command = run.call_args.args[0]
        self.assertEqual(command[:3], ["/bin/launchctl", "bootstrap", "gui/501"])
        self.assertFalse(worker["KeepAlive"])
        self.assertIn("--worker", worker["ProgramArguments"])

    def test_stale_queued_state_does_not_block_a_new_submit(self):
        with tempfile.TemporaryDirectory(prefix="stray-stale-state-") as tmp:
            state = Path(tmp) / "restart-state.json"
            state.write_text('{"state":"queued","job_id":"old","label":"old.label"}')
            missing = mock.Mock(returncode=1, stdout="", stderr="")
            completed = mock.Mock(returncode=0, stdout="", stderr="")
            with (
                mock.patch.object(self.mod, "RESTART_STATE", state),
                mock.patch.object(self.mod.sys, "platform", "darwin"),
                mock.patch.object(self.mod.shutil, "which", return_value="/bin/launchctl"),
                mock.patch.object(self.mod, "RESTART_PLIST", Path(tmp) / "worker.plist"),
                mock.patch.object(
                    self.mod.subprocess, "run",
                    side_effect=[missing, completed, completed],
                ),
            ):
                ok, job_id = self.mod.submit_restart()
        self.assertTrue(ok)
        self.assertNotEqual(job_id, "old")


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

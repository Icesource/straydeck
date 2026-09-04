"""Process-boundary contracts for the view-only desktop restart owner.

These tests never signal or launch a real process and never touch production.
"""
import importlib.util
import signal
from pathlib import Path
from unittest import mock


HERE = Path(__file__).resolve().parent
MODULE = HERE.parent / "bin" / "_desktop_restart.py"


def _load():
    spec = importlib.util.spec_from_file_location("stray_desktop_restart", MODULE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_role_locks_target_only_the_production_desktop_namespace():
    mod = _load()
    paths = {role: mod._role_lock(role) for role in mod.ROLES}

    assert len(set(paths.values())) == len(mod.ROLES)
    assert all("-prod-" in str(path) for path in paths.values())
    assert all(path.name.endswith(f"-{role}.lock") for role, path in paths.items())


def test_empty_shared_compatibility_lock_is_not_a_combined_owner(tmp_path):
    mod = _load()
    path = tmp_path / "combined.lock"
    path.write_text("")

    with mock.patch.object(mod, "_role_lock", return_value=path):
        assert mod._role_owner("combined") is None


def test_exact_exiting_owner_may_temporarily_lose_its_ps_command(tmp_path):
    mod = _load()
    path = tmp_path / "overlay.lock"
    path.write_text("101")

    with (
        mock.patch.object(mod, "_role_lock", return_value=path),
        mock.patch.object(mod.fcntl, "flock", side_effect=BlockingIOError),
        mock.patch.object(mod, "_pid_command", return_value=""),
    ):
        assert mod._role_owner("overlay", expected_exiting_pid=101) == 101
        try:
            mod._role_owner("overlay")
        except RuntimeError as error:
            assert "unexpected pid 101: unknown" in str(error)
        else:
            raise AssertionError("an untrusted unknown lock owner must be rejected")


def test_exact_exiting_owner_accepts_macos_parenthesized_ps_tombstone(tmp_path):
    mod = _load()
    path = tmp_path / "board.lock"
    path.write_text("102")

    with (
        mock.patch.object(mod, "_role_lock", return_value=path),
        mock.patch.object(mod.fcntl, "flock", side_effect=BlockingIOError),
        mock.patch.object(mod, "_pid_command", return_value="(stray-desktop)"),
    ):
        assert mod._role_owner("board", expected_exiting_pid=102) == 102
        try:
            mod._role_owner("board")
        except RuntimeError as error:
            assert "unexpected pid 102: (stray-desktop)" in str(error)
        else:
            raise AssertionError("an untrusted parenthesized lock owner must be rejected")


def test_launchd_job_requires_exact_runner_identity():
    mod = _load()
    target = f"gui/{mod.os.getuid()}/com.claude-stray.desktop.manual"
    process_info = mock.Mock(
        returncode=0,
        stdout="""resource coalition = {
            ID = 42
            name = com.claude-stray.desktop.manual
        }""",
    )
    service_info = mock.Mock(
        returncode=0,
        stdout=f"""program = /usr/bin/env
        arguments = {{
            /usr/bin/env
            /bin/bash
            {mod.RUNNER}
        }}
        pid = 90""",
    )

    with (
        mock.patch.object(mod.shutil, "which", return_value="/bin/launchctl"),
        mock.patch.object(mod.subprocess, "run", side_effect=[process_info, service_info]),
    ):
        assert mod._launchd_job_for_host(101) == (target, 90)


def test_launchd_job_without_exact_runner_is_not_authority():
    mod = _load()
    process_info = mock.Mock(
        returncode=0,
        stdout="""resource coalition = {
            ID = 42
            name = com.claude-stray.desktop.manual
        }""",
    )
    service_info = mock.Mock(
        returncode=0,
        stdout="""arguments = {
            /usr/bin/env
            /bin/bash
            /tmp/another-project/desktop/dev/run-real.sh
        }""",
    )

    with (
        mock.patch.object(mod.shutil, "which", return_value="/bin/launchctl"),
        mock.patch.object(mod.subprocess, "run", side_effect=[process_info, service_info]),
    ):
        assert mod._launchd_job_for_host(101) is None


def test_supervised_restart_kickstarts_owner_without_signalling_or_spawning(tmp_path):
    mod = _load()
    old = {"overlay": 101, "board": 102}
    new = {"overlay": 201, "board": 202}
    target = f"gui/{mod.os.getuid()}/com.claude-stray.desktop.manual"

    with (
        mock.patch.object(mod.sys, "platform", "darwin"),
        mock.patch.object(mod, "production_hosts", return_value=old),
        mock.patch.object(mod, "_supervised_desktop", return_value=(target, 90)),
        mock.patch.object(mod, "_kickstart_launchd_desktop", return_value=(True, "")) as kickstart,
        mock.patch.object(mod, "_wait_roles_replaced", return_value=new),
        mock.patch.object(mod.os, "kill") as kill,
        mock.patch.object(mod.subprocess, "Popen") as popen,
    ):
        ok, detail = mod.restart()

    assert ok, detail
    assert "desktop supervisor restarted" in detail
    assert "overlay=201" in detail and "board=202" in detail
    kickstart.assert_called_once_with(target)
    kill.assert_not_called()
    popen.assert_not_called()


def test_restart_retires_overlay_and_waits_for_new_split_roles(tmp_path):
    mod = _load()
    old = {"overlay": 101, "board": 102}
    new = {"overlay": 201, "board": 202}
    process = mock.Mock(pid=200)
    process.poll.return_value = None
    log_path = tmp_path / "desktop.log"

    with (
        mock.patch.object(mod.sys, "platform", "darwin"),
        mock.patch.object(mod, "DESKTOP_LOG", log_path),
        mock.patch.object(mod, "LOG_DIR", tmp_path),
        mock.patch.object(mod, "production_hosts", return_value=old),
        mock.patch.object(mod, "_supervised_desktop", return_value=None),
        mock.patch.object(mod, "_wait_roles_gone", return_value={}),
        mock.patch.object(mod, "_wait_roles_ready", return_value=new),
        mock.patch.object(mod.os, "kill") as kill,
        mock.patch.object(mod.subprocess, "Popen", return_value=process) as popen,
    ):
        ok, detail = mod.restart()

    assert ok, detail
    kill.assert_called_once_with(101, signal.SIGTERM)
    assert "overlay=201" in detail and "board=202" in detail
    args, kwargs = popen.call_args
    assert args[0] == ["bash", str(mod.RUNNER)]
    assert kwargs["start_new_session"] is True


def test_restart_repairs_only_an_exact_orphan_board(tmp_path):
    mod = _load()
    old = {"board": 102}
    new = {"overlay": 201, "board": 202}
    process = mock.Mock(pid=200)
    process.poll.return_value = None

    with (
        mock.patch.object(mod.sys, "platform", "darwin"),
        mock.patch.object(mod, "DESKTOP_LOG", tmp_path / "desktop.log"),
        mock.patch.object(mod, "LOG_DIR", tmp_path),
        mock.patch.object(mod, "production_hosts", return_value=old),
        mock.patch.object(mod, "_supervised_desktop", return_value=None),
        mock.patch.object(mod, "_wait_roles_gone", side_effect=[old, {}]),
        mock.patch.object(mod, "_wait_roles_ready", return_value=new),
        mock.patch.object(mod.os, "kill") as kill,
        mock.patch.object(mod.subprocess, "Popen", return_value=process),
    ):
        ok, detail = mod.restart()

    assert ok, detail
    kill.assert_called_once_with(102, signal.SIGTERM)


def test_run_real_uses_non_recursive_serve_only_restart():
    runner = (HERE.parent / "desktop" / "dev" / "run-real.sh").read_text()

    assert '"$_STRAY" restart --serve-only' in runner
    assert '"$_STRAY" restart >/dev/null' not in runner

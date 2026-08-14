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

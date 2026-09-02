#!/usr/bin/env python3
"""Restart only Stray's production macOS desktop hosts.

The desktop is two replaceable views over the long-lived serve/control plane:
Overlay owns the work surface/island and launches the Board peer.  Restarting
those views must never stop an Agent, tmux holder or ttyd adapter.

This module deliberately identifies production hosts through their exact
``prod`` role locks.  Process-name scans are not ownership evidence and could
otherwise catch an isolated desktop test from another checkout.
"""
from __future__ import annotations

import fcntl
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time


REPO = Path(__file__).resolve().parent.parent
DESKTOP_DIR = REPO / "desktop"
TAURI_DIR = DESKTOP_DIR / "src-tauri"
DESKTOP_BIN = TAURI_DIR / "target" / "debug" / "stray-desktop"
RUNNER = DESKTOP_DIR / "dev" / "run-real.sh"
LOG_DIR = Path.home() / "Library" / "Logs" / "claude-stray"
DESKTOP_LOG = LOG_DIR / "desktop.out.log"
INSTANCE = "prod"
ROLES = ("overlay", "board", "combined")


def _role_lock(role: str) -> Path:
    return Path(tempfile.gettempdir()) / (
        f"claude-stray-desktop-{os.getuid()}-{INSTANCE}-{role}.lock"
    )


def _pid_command(pid: int) -> str:
    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "command="],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def _role_owner(role: str, *, expected_exiting_pid: int | None = None) -> int | None:
    """Return the live owner of one exact production role lock.

    A stale PID written in an unlocked file is not an owner.  Conversely, a
    held lock whose PID no longer names ``stray-desktop`` is an invariant error
    and must not be signalled blindly.
    """
    path = _role_lock(role)
    try:
        with path.open("r", encoding="utf-8") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, OSError):
                raw = handle.read().strip()
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)
                return None
    except OSError:
        return None
    # Split Overlay/Board processes hold the legacy ``combined`` compatibility
    # lock in shared mode without writing an owner PID. That means "combined is
    # excluded", not "an unknown combined process owns production".
    if not raw:
        return None
    try:
        pid = int(raw)
    except ValueError as error:
        raise RuntimeError(f"{role} role lock has invalid owner: {raw!r}") from error
    command = _pid_command(pid)
    # A restart can leave the exact, already-verified old PID in a still-held
    # role lock for a few milliseconds while macOS tears the process down.
    # During that window ``ps`` returns either no command or the parenthesized
    # ``(stray-desktop)`` tombstone observed after process death. Treat only
    # that precise old PID as "still exiting" so the bounded waiter keeps
    # observing it. This exception never authorizes a signal; every other
    # unknown holder remains an invariant error.
    exiting_tombstone = not command or command == "(stray-desktop)"
    if pid == expected_exiting_pid and exiting_tombstone:
        return pid
    if Path(command.split(" ", 1)[0]).name != "stray-desktop":
        raise RuntimeError(
            f"{role} role lock is held by unexpected pid {pid}: {command or 'unknown'}"
        )
    return pid


def production_hosts(expected_exiting: dict[str, int] | None = None) -> dict[str, int]:
    expected_exiting = expected_exiting or {}
    return {
        role: pid
        for role in ROLES
        if (pid := _role_owner(
            role, expected_exiting_pid=expected_exiting.get(role)
        )) is not None
    }


def _launchd_job_for_host(pid: int) -> tuple[str, int | None] | None:
    """Return the exact launchd service which owns a verified desktop host.

    ``launchctl print pid/<pid>`` exposes the process resource coalition.  We
    accept that label only when the corresponding user service contains this
    checkout's exact ``run-real.sh`` path.  A coalition name or process scan by
    itself is not ownership evidence.
    """
    launchctl = shutil.which("launchctl")
    if not launchctl:
        return None
    try:
        process = subprocess.run(
            [launchctl, "print", f"pid/{pid}"], capture_output=True, text=True,
            timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if process.returncode != 0:
        return None
    coalition = re.search(
        r"resource coalition\s*=\s*\{(?P<body>.*?)\n\s*\}",
        process.stdout, re.DOTALL,
    )
    if not coalition:
        return None
    label_match = re.search(
        r"^\s*name\s*=\s*([A-Za-z0-9._-]+)\s*$",
        coalition.group("body"), re.MULTILINE,
    )
    if not label_match:
        return None
    target = f"gui/{os.getuid()}/{label_match.group(1)}"
    try:
        service = subprocess.run(
            [launchctl, "print", target], capture_output=True, text=True,
            timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if service.returncode != 0 or not re.search(
        rf"^\s*{re.escape(str(RUNNER))}\s*$",
        service.stdout,
        re.MULTILINE,
    ):
        return None
    manager = re.search(r"^\s*pid\s*=\s*(\d+)\s*$", service.stdout, re.MULTILINE)
    return target, (int(manager.group(1)) if manager else None)


def _supervised_desktop(old: dict[str, int]) -> tuple[str, int | None] | None:
    """Resolve the one command owner for the current production desktop."""
    for role in ("overlay", "combined", "board"):
        if role in old:
            return _launchd_job_for_host(old[role])
    return None


def _kickstart_launchd_desktop(target: str) -> tuple[bool, str]:
    launchctl = shutil.which("launchctl")
    if not launchctl:
        return False, "launchctl not found"
    try:
        result = subprocess.run(
            [launchctl, "kickstart", "-k", target],
            capture_output=True, text=True, timeout=20, check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return False, str(error)
    detail = (result.stderr or result.stdout).strip()
    return result.returncode == 0, detail


def build_candidate(timeout: float = 900.0) -> tuple[bool, str]:
    """Build the exact desktop binary before stopping the current views."""
    if sys.platform != "darwin":
        return True, "当前平台无 macOS 桌面端，跳过"
    cargo = shutil.which("cargo")
    if not cargo:
        return False, "cargo not found (source ~/.cargo/env or install Rust)"
    try:
        result = subprocess.run(
            [cargo, "build", "--no-default-features"],
            cwd=TAURI_DIR,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return False, f"desktop build failed: {error}"
    if result.returncode != 0:
        detail = "\n".join((result.stderr or result.stdout).splitlines()[-20:])
        return False, f"desktop build failed:\n{detail}"
    if not DESKTOP_BIN.is_file():
        return False, f"desktop binary missing after build: {DESKTOP_BIN}"
    return True, f"desktop candidate ready ({DESKTOP_BIN})"


def _wait_roles_gone(
    timeout: float, expected_exiting: dict[str, int] | None = None,
) -> dict[str, int]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hosts = production_hosts(expected_exiting)
        if not hosts:
            return {}
        time.sleep(0.05)
    return production_hosts(expected_exiting)


def _wait_roles_replaced(
    old: dict[str, int], timeout: float,
) -> dict[str, int]:
    """Wait for a supervisor to publish a new split-role generation."""
    deadline = time.monotonic() + timeout
    hosts: dict[str, int] = {}
    while time.monotonic() < deadline:
        hosts = production_hosts(old)
        ready = "overlay" in hosts and "board" in hosts and "combined" not in hosts
        replaced = all(hosts.get(role) != pid for role, pid in old.items())
        if ready and replaced:
            return hosts
        time.sleep(0.1)
    return production_hosts(old)


def _wait_roles_ready(process: subprocess.Popen[bytes], timeout: float) -> dict[str, int]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hosts = production_hosts()
        if "overlay" in hosts and "board" in hosts:
            return hosts
        if process.poll() is not None:
            break
        time.sleep(0.1)
    return production_hosts()


def _log_tail(lines: int = 20) -> str:
    try:
        return "\n".join(DESKTOP_LOG.read_text(errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


def restart(timeout: float = 90.0) -> tuple[bool, str]:
    """Replace Overlay + Board while preserving serve, ttyd, tmux and Agents."""
    if sys.platform != "darwin":
        return True, "当前平台无 macOS 桌面端，未启动桌面进程"

    old = production_hosts()
    supervised = _supervised_desktop(old)
    if supervised:
        target, manager_pid = supervised
        ok, detail = _kickstart_launchd_desktop(target)
        if not ok:
            return False, f"cannot kickstart desktop supervisor {target}: {detail}"
        hosts = _wait_roles_replaced(old, timeout=timeout)
        if "overlay" not in hosts or "board" not in hosts:
            return False, (
                f"desktop supervisor did not publish split roles: {target}, "
                f"roles={hosts}\n{_log_tail()}"
            ).rstrip()
        if any(hosts.get(role) == pid for role, pid in old.items()):
            return False, f"desktop supervisor kept the old role generation: {hosts}"
        old_text = ", ".join(f"{role}={pid}" for role, pid in old.items()) or "none"
        manager_text = f", manager={manager_pid}" if manager_pid else ""
        return True, (
            f"desktop supervisor restarted: overlay={hosts['overlay']}, "
            f"board={hosts['board']} (previous {old_text}; {target}{manager_text})"
        )

    # Overlay owns the Board peer. Combined is the explicit legacy rollback
    # owner. Ask those parents to exit first so their normal cleanup can retire
    # their view-only children.
    parent_targets = [old[role] for role in ("overlay", "combined") if role in old]
    for pid in parent_targets:
        os.kill(pid, signal.SIGTERM)

    remaining = _wait_roles_gone(timeout=10.0, expected_exiting=old)
    # Repair an orphaned Board view only after its owning Overlay had a bounded
    # chance to retire it. This still targets the exact prod Board role lock;
    # it cannot touch an Agent, ttyd or isolated desktop instance.
    if remaining and set(remaining) <= {"board"}:
        os.kill(remaining["board"], signal.SIGTERM)
        remaining = _wait_roles_gone(timeout=5.0, expected_exiting=remaining)
    if remaining:
        return False, f"desktop roles did not exit cleanly: {remaining}"

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["STRAY_DESKTOP_INSTANCE"] = INSTANCE
    env["STRAY_DESKTOP_ROLE"] = "overlay"
    env.pop("STRAY_DESKTOP_ALLOW_MULTIPLE", None)
    try:
        with DESKTOP_LOG.open("ab", buffering=0) as log:
            process = subprocess.Popen(
                ["bash", str(RUNNER)],
                cwd=REPO,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError as error:
        return False, f"cannot launch desktop runner: {error}"

    hosts = _wait_roles_ready(process, timeout=timeout)
    if "overlay" not in hosts or "board" not in hosts:
        return False, (
            f"desktop roles not ready (runner pid {process.pid}, roles={hosts})\n"
            f"{_log_tail()}"
        ).rstrip()
    old_text = ", ".join(f"{role}={pid}" for role, pid in old.items()) or "none"
    return True, (
        f"desktop restarted: overlay={hosts['overlay']}, board={hosts['board']} "
        f"(previous {old_text})"
    )

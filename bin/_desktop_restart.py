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


def _role_owner(role: str) -> int | None:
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
    if Path(command.split(" ", 1)[0]).name != "stray-desktop":
        raise RuntimeError(
            f"{role} role lock is held by unexpected pid {pid}: {command or 'unknown'}"
        )
    return pid


def production_hosts() -> dict[str, int]:
    return {
        role: pid
        for role in ROLES
        if (pid := _role_owner(role)) is not None
    }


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


def _wait_roles_gone(timeout: float) -> dict[str, int]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hosts = production_hosts()
        if not hosts:
            return {}
        time.sleep(0.05)
    return production_hosts()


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
    # Overlay owns the Board peer. Combined is the explicit legacy rollback
    # owner. Ask those parents to exit first so their normal cleanup can retire
    # their view-only children.
    parent_targets = [old[role] for role in ("overlay", "combined") if role in old]
    for pid in parent_targets:
        os.kill(pid, signal.SIGTERM)

    remaining = _wait_roles_gone(timeout=10.0)
    # Repair an orphaned Board view only after its owning Overlay had a bounded
    # chance to retire it. This still targets the exact prod Board role lock;
    # it cannot touch an Agent, ttyd or isolated desktop instance.
    if remaining and set(remaining) <= {"board"}:
        os.kill(remaining["board"], signal.SIGTERM)
        remaining = _wait_roles_gone(timeout=5.0)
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

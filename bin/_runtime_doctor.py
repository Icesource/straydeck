#!/usr/bin/env python3
"""Read-only topology diagnostics for a running Stray installation.

The runtime is a process graph, not one HTTP port.  A healthy ``/ping`` cannot
prove that another serve process is not sharing the same cache, that the owner
lease belongs to the listener, or that old ttyd adapters and tmux holders still
have persisted owners. This module inventories those boundaries in one pass
without starting, stopping, focusing, or mutating any process.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from typing import Any
import urllib.request

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows is inspection-only
    fcntl = None  # type: ignore[assignment]

BIN_DIR = Path(__file__).resolve().parent
REPO_ROOT = BIN_DIR.parent
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

from _runtime_identity import source_identity


@dataclass(frozen=True)
class Process:
    pid: int
    ppid: int
    started_at: str
    command: str


def _run(args: list[str], *, timeout: float = 3.0) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return subprocess.CompletedProcess(args, 127, "", "")


def _processes() -> list[Process]:
    # One snapshot is both faster and causally stronger than asking ``ps`` once
    # per PID while the process graph changes underneath the doctor.
    result = _run(["ps", "-axo", "pid=,ppid=,lstart=,command="])
    out: list[Process] = []
    for raw in result.stdout.splitlines():
        match = re.match(
            r"\s*(\d+)\s+(\d+)\s+"
            r"(\S+\s+\S+\s+\d+\s+\d+:\d+:\d+\s+\d+)\s+(.*)",
            raw,
        )
        if not match:
            continue
        pid, ppid = int(match.group(1)), int(match.group(2))
        started, command = match.group(3), match.group(4)
        if not _component(command):
            continue
        out.append(Process(pid, ppid, started, command))
    return out


def _component(command: str) -> str | None:
    first = command.split(" ", 1)[0]
    name = Path(first).name
    if re.search(r"(?:^|\s|/)bin/serve\.py(?:\s|$)", command):
        return "serve"
    if name == "stray-desktop" or re.search(r"/stray-desktop(?:\s|$)", command):
        return "desktop"
    if name == "ttyd":
        return "ttyd"
    return None


def _process_env(pid: int) -> dict[str, str]:
    """Read only the small STRAY_* environment contract for one process."""
    if sys.platform.startswith("linux"):
        try:
            raw = Path(f"/proc/{pid}/environ").read_bytes().decode(errors="replace")
            values = raw.split("\0")
        except OSError:
            values = []
    else:
        raw = _run(["ps", "eww", "-p", str(pid), "-o", "command="]).stdout
        values = raw.split()
    out: dict[str, str] = {}
    for value in values:
        if "=" not in value:
            continue
        key, item = value.split("=", 1)
        if key.startswith("STRAY_") or key == "PWD":
            out[key] = item
    return out


def _arg(command: str, flag: str) -> str | None:
    match = re.search(r"(?:^|\s)" + re.escape(flag) + r"\s+([^\s]+)", command)
    return match.group(1).strip("'\"") if match else None


def _serve_repo(process: Process, env: dict[str, str]) -> Path | None:
    explicit = env.get("STRAY_REPO_ROOT")
    if explicit:
        return Path(explicit).expanduser().resolve()
    match = re.search(r"(/[^\s]+?)/bin/serve\.py(?:\s|$)", process.command)
    if match:
        return Path(match.group(1)).expanduser().resolve()
    if "bin/serve.py" in process.command and env.get("PWD"):
        return Path(env["PWD"]).expanduser().resolve()
    return None


def _listen_ports(pid: int, env: dict[str, str]) -> list[int]:
    ports: set[int] = set()
    lsof = shutil.which("lsof")
    if lsof:
        result = _run([
            lsof, "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-Fn",
        ])
        for line in result.stdout.splitlines():
            if not line.startswith("n"):
                continue
            match = re.search(r":(\d+)(?:\s|$)", line)
            if match:
                ports.add(int(match.group(1)))
    for token in re.split(r"[\s,]+", env.get("STRAY_PORTS", "")):
        if token.isdigit():
            ports.add(int(token))
    return sorted(ports)


def _ping(port: int) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/ping", timeout=0.75,
        ) as response:
            return json.load(response) if response.status == 200 else None
    except Exception:
        return None


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _lock(path: Path) -> dict[str, Any]:
    value: dict[str, Any] = {
        "path": str(path), "exists": path.exists(), "held": None, "owner": None,
    }
    if not path.exists():
        return value
    value["owner"] = _read_json(path)
    if fcntl is None:
        return value
    try:
        with path.open("r", encoding="utf-8") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except (BlockingIOError, OSError):
                value["held"] = True
            else:
                value["held"] = False
                fcntl.flock(handle, fcntl.LOCK_UN)
    except OSError as error:
        value["error"] = str(error)
    return value


def _file_digest(path: Path, memo: dict[Path, str]) -> str | None:
    if path in memo:
        return memo[path]
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None
    memo[path] = digest
    return digest


def _open_control_plane(path: Path) -> sqlite3.Connection:
    """Open an existing control plane for logical read-only diagnosis.

    SQLite cannot always open a WAL database with ``mode=ro`` when no WAL/SHM
    sidecars currently exist: opening the reader may itself need to create
    those coordination files.  Use ``mode=rw`` to require that the database
    already exists, then enforce ``query_only`` before issuing any query.
    """
    uri = path.resolve().as_uri() + "?mode=rw"
    con = sqlite3.connect(uri, uri=True, timeout=0.25)
    try:
        con.execute("PRAGMA query_only=ON")
    except BaseException:
        con.close()
        raise
    con.row_factory = sqlite3.Row
    return con


def _registry(cache: Path) -> list[dict[str, Any]]:
    path = cache / "control-plane.sqlite"
    if not path.exists():
        return []
    try:
        con = _open_control_plane(path)
        try:
            tables = {
                row[0] for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if "terminal_runtime" not in tables:
                return []
            rows = con.execute(
                "SELECT identity_key,route_key,pid,port,card_id,holder_kind,"
                "revision,kind FROM terminal_runtime"
            ).fetchall()
            adapters = []
            if "terminal_adapter_instances" in tables:
                adapters = con.execute(
                    "SELECT id,identity_key,route_key,pid,port,card_id,state,kind "
                    "FROM terminal_adapter_instances "
                    "WHERE state IN ('reserved','active','retiring')"
                ).fetchall()
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        return []
    current = [{
        "identity": str(row["identity_key"]),
        "route": str(row["route_key"]),
        "pid": row["pid"],
        "port": row["port"],
        "card_id": row["card_id"],
        "holder": row["holder_kind"],
        "revision": int(row["revision"]),
        "kind": row["kind"],
        "cache_dir": str(cache),
    } for row in rows]
    current_processes = {
        (item["pid"], item["port"]) for item in current
        if item["pid"] is not None and item["port"] is not None
    }
    historical = [{
        "identity": str(row["identity_key"]),
        "route": str(row["route_key"]),
        "pid": row["pid"],
        "port": row["port"],
        "card_id": row["card_id"],
        "holder": None,
        "revision": None,
        "kind": row["kind"],
        "adapter_id": row["id"],
        "adapter_state": row["state"],
        "cache_dir": str(cache),
    } for row in adapters if (row["pid"], row["port"]) not in current_processes]
    return current + historical


def _tmux_holders() -> list[dict[str, Any]]:
    """Return one read-only snapshot of Stray's production tmux namespace."""
    tmux = shutil.which("tmux")
    if not tmux:
        return []
    socket = os.environ.get("STRAY_TMUX_SOCKET") or "stray"
    result = _run([
        tmux, "-L", socket, "list-panes", "-a", "-F",
        "#{session_name}\t#{pane_pid}\t#{pane_current_path}\t"
        "#{session_created}\t#{session_activity}",
    ], timeout=5.0)
    holders: dict[str, dict[str, Any]] = {}
    for raw in result.stdout.splitlines():
        parts = raw.split("\t", 4)
        if len(parts) != 5 or not parts[0].startswith("stray-"):
            continue
        name, pid, cwd, created, activity = parts
        item = holders.setdefault(name, {
            "name": name,
            "socket": socket,
            "pane_pids": [],
            "cwd": cwd,
            "created_at": int(created) if created.isdigit() else None,
            "activity_at": int(activity) if activity.isdigit() else None,
        })
        if pid.isdigit() and int(pid) not in item["pane_pids"]:
            item["pane_pids"].append(int(pid))
    return sorted(holders.values(), key=lambda item: item["name"])


def _holder_name(identity: Any) -> str | None:
    value = str(identity or "").strip()
    return "stray-" + value[:8] if value else None


def _holder_ownership(cache: Path) -> dict[str, list[dict[str, Any]]]:
    """Map exact holder names to persisted Card/runtime/chat ownership facts.

    Historical holders keep the launch token or Session id used by
    ``_wrap_in_holder``. Deriving that deterministic name from persisted facts
    is safe for diagnosis; it is deliberately not process ownership authority
    for a destructive command.
    """
    owners: dict[str, list[dict[str, Any]]] = {}

    def add(name: str | None, owner: dict[str, Any]) -> None:
        if not name:
            return
        bucket = owners.setdefault(name, [])
        signature = (
            owner.get("source"), owner.get("card_id"), owner.get("identity"),
        )
        if not any((
            item.get("source"), item.get("card_id"), item.get("identity"),
        ) == signature for item in bucket):
            bucket.append(owner)

    path = cache / "control-plane.sqlite"
    if path.exists():
        try:
            con = _open_control_plane(path)
            try:
                tables = {
                    row[0] for row in con.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }
                if "terminal_runtime" in tables:
                    for row in con.execute(
                        "SELECT r.holder_name,r.identity_key,r.card_id,"
                        "c.work_state FROM terminal_runtime r "
                        "LEFT JOIN cards c ON c.id=r.card_id "
                        "WHERE r.holder_kind='tmux' AND r.holder_name!=''"
                    ):
                        add(str(row["holder_name"]), {
                            "source": "terminal_runtime",
                            "identity": str(row["identity_key"]),
                            "card_id": row["card_id"],
                            "work_state": row["work_state"],
                            "cache_dir": str(cache),
                        })
                if {"sessions", "cards"}.issubset(tables):
                    for row in con.execute(
                        "SELECT s.sid,s.card_id,c.work_state FROM sessions s "
                        "JOIN cards c ON c.id=s.card_id"
                    ):
                        add(_holder_name(row["sid"]), {
                            "source": "card_session",
                            "identity": str(row["sid"]),
                            "card_id": str(row["card_id"]),
                            "work_state": str(row["work_state"]),
                            "cache_dir": str(cache),
                        })
                if {"launch_attempts", "cards"}.issubset(tables):
                    for row in con.execute(
                        "SELECT a.token,a.card_id,c.work_state "
                        "FROM launch_attempts a JOIN cards c ON c.id=a.card_id"
                    ):
                        add(_holder_name(row["token"]), {
                            "source": "card_attempt",
                            "identity": str(row["token"]),
                            "card_id": str(row["card_id"]),
                            "work_state": str(row["work_state"]),
                            "cache_dir": str(cache),
                        })
            finally:
                con.close()
        except (sqlite3.Error, OSError):
            pass

    chat = _read_json(cache / "chat.json")
    sessions = chat.get("sessions") if isinstance(chat, dict) else None
    if isinstance(sessions, dict):
        for agent, value in sessions.items():
            if not isinstance(value, dict):
                continue
            for field in ("sid", "token"):
                identity = str(value.get(field) or "").strip()
                add(_holder_name(identity), {
                    "source": "resident_chat",
                    "identity": identity,
                    "agent": str(agent),
                    "cache_dir": str(cache),
                })
    return owners


def _recent_events(cache: Path, limit: int = 12) -> list[dict[str, Any]]:
    path = cache / "control-plane.sqlite"
    if not path.exists():
        return []
    try:
        con = _open_control_plane(path)
        try:
            rows = con.execute(
                "SELECT seq,card_id,type,payload_json,created_at FROM events "
                "WHERE type IN ('TerminalDisconnected','RuntimeExited',"
                "'LaunchFailed','LaunchCancelled','StaleSessionObserved') "
                "ORDER BY seq DESC LIMIT ?",
                (max(1, min(limit, 50)),),
            ).fetchall()
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        return []
    out = []
    for row in rows:
        item = dict(row)
        try:
            item["payload"] = json.loads(item.pop("payload_json") or "{}")
        except ValueError:
            item["payload"] = {}
        out.append(item)
    return out


def _desktop_lock(process: Process, env: dict[str, str]) -> dict[str, Any]:
    role = env.get("STRAY_DESKTOP_ROLE", "combined")
    instance = env.get("STRAY_DESKTOP_INSTANCE", "prod")
    uid = getattr(os, "getuid", lambda: 0)()
    path = Path(tempfile.gettempdir()) / (
        f"claude-stray-desktop-{uid}-{instance}-{role}.lock"
    )
    value = _lock(path)
    # Desktop role locks contain a plain PID rather than JSON.
    try:
        value["owner_pid"] = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        value["owner_pid"] = None
    return value


def _finding(severity: str, code: str, message: str, **context: Any) -> dict[str, Any]:
    return {"severity": severity, "code": code, "message": message, **context}


def collect() -> dict[str, Any]:
    """Collect and analyze the live topology without changing it."""
    processes = _processes()
    serves_raw = [p for p in processes if _component(p.command) == "serve"]
    desktops_raw = [p for p in processes if _component(p.command) == "desktop"]
    ttyds_raw = [p for p in processes if _component(p.command) == "ttyd"]
    findings: list[dict[str, Any]] = []
    serves: list[dict[str, Any]] = []
    caches: set[Path] = set()

    for process in serves_raw:
        env = _process_env(process.pid)
        repo = _serve_repo(process, env)
        cache = Path(env.get("STRAY_CACHE_DIR") or (
            str(repo / "cache") if repo else ""
        )).expanduser().resolve() if (env.get("STRAY_CACHE_DIR") or repo) else None
        if cache:
            caches.add(cache)
        ports = _listen_ports(process.pid, env)
        pings = [{"port": port, "payload": _ping(port)} for port in ports]
        runtime = next((
            (item["payload"] or {}).get("runtime") for item in pings
            if item["payload"] and (item["payload"].get("runtime") or {}).get("pid")
            == process.pid
        ), None)
        if runtime is None and cache:
            saved = _read_json(cache / "runtime-serve.json")
            if isinstance(saved, dict) and saved.get("pid") == process.pid:
                runtime = saved
        disk = source_identity(repo) if repo and repo.is_dir() else None
        lock = _lock(cache / ".locks" / "serve-owner.lock") if cache else None
        item = {
            **asdict(process), "repo_root": str(repo) if repo else None,
            "cache_dir": str(cache) if cache else None, "ports": ports,
            "ping": pings, "runtime": runtime, "disk": disk, "owner_lock": lock,
            "isolated": bool(cache and cache != (REPO_ROOT / "cache").resolve()),
        }
        serves.append(item)

        if not cache:
            findings.append(_finding(
                "error", "serve_cache_unknown",
                f"serve pid {process.pid} has no discoverable cache directory",
                pid=process.pid,
            ))
        if not ports:
            findings.append(_finding(
                "error", "serve_not_listening",
                f"serve pid {process.pid} has no listening HTTP port",
                pid=process.pid,
            ))
        for ping in pings:
            payload = ping["payload"]
            if payload is None:
                findings.append(_finding(
                    "error", "serve_ping_failed",
                    f"serve pid {process.pid} port {ping['port']} did not answer /ping",
                    pid=process.pid, port=ping["port"],
                ))
            elif (payload.get("runtime") or {}).get("pid") != process.pid:
                findings.append(_finding(
                    "error", "serve_ping_pid_mismatch",
                    f"port {ping['port']} belongs to a different runtime pid",
                    pid=process.pid, port=ping["port"],
                    reported_pid=(payload.get("runtime") or {}).get("pid"),
                ))
            elif not (payload.get("control_plane") or {}).get("audit_ok", False):
                findings.append(_finding(
                    "error", "control_plane_audit_failed",
                    f"serve pid {process.pid} reports a failed control-plane audit",
                    pid=process.pid, port=ping["port"],
                ))
        if lock:
            owner = lock.get("owner") if isinstance(lock.get("owner"), dict) else {}
            if lock.get("held") is not True or owner.get("pid") != process.pid:
                findings.append(_finding(
                    "error", "serve_owner_lock_mismatch",
                    f"serve pid {process.pid} does not own its cache lease",
                    pid=process.pid, cache_dir=str(cache),
                    lock_pid=owner.get("pid"), lock_held=lock.get("held"),
                ))
        if runtime and disk and runtime.get("source_digest") != disk.get("source_digest"):
            findings.append(_finding(
                "warning", "serve_release_stale",
                f"serve pid {process.pid} is running different source than its checkout",
                pid=process.pid, repo_root=str(repo),
                loaded_digest=runtime.get("source_digest"),
                disk_digest=disk.get("source_digest"),
            ))

    by_cache: dict[str, list[int]] = {}
    for serve in serves:
        if serve["cache_dir"]:
            by_cache.setdefault(serve["cache_dir"], []).append(serve["pid"])
    for cache_dir, pids in by_cache.items():
        if len(pids) > 1:
            findings.append(_finding(
                "error", "duplicate_cache_owners",
                f"multiple serve processes share cache {cache_dir}: {pids}",
                cache_dir=cache_dir, pids=pids,
            ))
    expected_cache = Path(
        os.environ.get("STRAY_CACHE_DIR") or (REPO_ROOT / "cache")
    ).expanduser().resolve()
    if str(expected_cache) not in by_cache:
        findings.append(_finding(
            "error", "production_serve_missing",
            f"no serve process owns the expected cache {expected_cache}",
            cache_dir=str(expected_cache),
        ))

    digest_memo: dict[Path, str] = {}
    desktops: list[dict[str, Any]] = []
    role_owners: dict[tuple[str, str], list[int]] = {}
    for process in desktops_raw:
        env = _process_env(process.pid)
        role = env.get("STRAY_DESKTOP_ROLE", "combined")
        instance = env.get("STRAY_DESKTOP_INSTANCE", "prod")
        binary = Path(process.command.split(" ", 1)[0]).expanduser()
        lock = _desktop_lock(process, env)
        item = {
            **asdict(process), "role": role, "instance": instance,
            "serve_ports": [
                int(x) for x in re.split(r"[\s,]+", env.get("STRAY_PORTS", ""))
                if x.isdigit()
            ],
            "binary": str(binary), "binary_digest": _file_digest(binary, digest_memo),
            "role_lock": lock,
        }
        desktops.append(item)
        role_owners.setdefault((instance, role), []).append(process.pid)
        if lock.get("held") is not True or lock.get("owner_pid") != process.pid:
            findings.append(_finding(
                "error", "desktop_role_lock_mismatch",
                f"desktop {instance}/{role} pid {process.pid} does not own its role lock",
                pid=process.pid, role=role, instance=instance,
                lock_pid=lock.get("owner_pid"), lock_held=lock.get("held"),
            ))
    for (instance, role), pids in role_owners.items():
        if len(pids) > 1:
            findings.append(_finding(
                "error", "duplicate_desktop_role",
                f"desktop role {instance}/{role} has multiple owners: {pids}",
                instance=instance, role=role, pids=pids,
            ))

    # A stopped serve can leave inspectable adapters and a registry. Include
    # their explicit index/cache paths rather than making the listener the only
    # way a cache becomes visible to diagnostics.
    if expected_cache.exists():
        caches.add(expected_cache)
    for process in ttyds_raw:
        index = _arg(process.command, "-I")
        if index:
            caches.add(Path(index).expanduser().resolve().parent)

    registries: list[dict[str, Any]] = []
    for cache in sorted(caches):
        registries.extend(_registry(cache))
    registry_by_pid = {
        int(item["pid"]): item for item in registries
        if str(item.get("pid") or "").isdigit()
    }
    registry_by_port = {
        int(item["port"]): item for item in registries
        if str(item.get("port") or "").isdigit()
    }
    live_ttyd_pids = {process.pid for process in ttyds_raw}
    ttyds: list[dict[str, Any]] = []
    serve_cache_by_pid = {
        int(item["pid"]): item["cache_dir"] for item in serves if item["cache_dir"]
    }
    for process in ttyds_raw:
        port_raw = _arg(process.command, "-p")
        port = int(port_raw) if port_raw and port_raw.isdigit() else None
        route = _arg(process.command, "-b")
        index = _arg(process.command, "-I")
        registered = registry_by_pid.get(process.pid) or (
            registry_by_port.get(port) if port is not None else None
        )
        inferred_cache = serve_cache_by_pid.get(process.ppid)
        if not inferred_cache and registered:
            inferred_cache = registered["cache_dir"]
        if not inferred_cache and index:
            inferred_cache = str(Path(index).expanduser().resolve().parent)
        item = {
            **asdict(process), "port": port, "route": route,
            "cache_dir": inferred_cache, "registered": registered,
            "owner_serve_pid": next((
                serve["pid"] for serve in serves
                if serve["cache_dir"] == inferred_cache
            ), None),
        }
        ttyds.append(item)
        if route and route.startswith("/term/") and not registered:
            findings.append(_finding(
                "warning", "unregistered_ttyd",
                f"ttyd pid {process.pid} route {route} is not claimed by a live registry",
                pid=process.pid, port=port, route=route,
                cache_dir=inferred_cache,
            ))
    for item in registries:
        try:
            pid = int(item.get("pid"))
        except (TypeError, ValueError):
            continue
        if pid not in live_ttyd_pids:
            findings.append(_finding(
                "warning", "stale_terminal_registry_entry",
                f"terminal registry route {item['route']} points at dead pid {pid}",
                pid=pid, route=item["route"], cache_dir=item["cache_dir"],
            ))

    tmux_holders = _tmux_holders()
    holder_owners: dict[str, list[dict[str, Any]]] = {}
    for cache in sorted(caches):
        for name, owners in _holder_ownership(cache).items():
            holder_owners.setdefault(name, []).extend(owners)
    for holder in tmux_holders:
        owners = holder_owners.get(holder["name"], [])
        holder["owners"] = owners
        deleted = [
            owner for owner in owners if owner.get("work_state") == "deleted"
        ]
        if deleted:
            findings.append(_finding(
                "error", "deleted_card_holder",
                f"tmux holder {holder['name']} still belongs to a deleted Card",
                holder=holder["name"], owners=deleted,
            ))
        elif not owners:
            findings.append(_finding(
                "warning", "unowned_tmux_holder",
                f"tmux holder {holder['name']} has no persisted Card or chat owner",
                holder=holder["name"], pane_pids=holder["pane_pids"],
                cwd=holder["cwd"],
            ))

    events = {
        str(cache): _recent_events(cache) for cache in sorted(caches)
    }
    severity_order = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda item: (
        severity_order.get(item["severity"], 9), item["code"], item["message"],
    ))
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "repo_root": str(REPO_ROOT),
        "serves": serves,
        "desktops": desktops,
        "ttyds": ttyds,
        "tmux_holders": tmux_holders,
        "recent_events": events,
        "findings": findings,
        "summary": {
            "serves": len(serves), "desktops": len(desktops),
            "ttyds": len(ttyds),
            "registered_ttyds": sum(bool(item["registered"]) for item in ttyds),
            "tmux_holders": len(tmux_holders),
            "owned_tmux_holders": sum(bool(item["owners"]) for item in tmux_holders),
            "errors": sum(item["severity"] == "error" for item in findings),
            "warnings": sum(item["severity"] == "warning" for item in findings),
        },
    }


def _short(value: Any, length: int = 12) -> str:
    text = str(value or "-")
    return text[:length]


def render(report: dict[str, Any]) -> str:
    summary = report["summary"]
    state = "BROKEN" if summary["errors"] else (
        "DEGRADED" if summary["warnings"] else "HEALTHY"
    )
    lines = [
        "Stray runtime doctor",
        f"status {state} · {summary['errors']} errors · "
        f"{summary['warnings']} warnings",
        "",
        f"Serve owners · {summary['serves']}",
    ]
    for item in report["serves"]:
        runtime = item.get("runtime") or {}
        lock = item.get("owner_lock") or {}
        owner = lock.get("owner") if isinstance(lock.get("owner"), dict) else {}
        audit = next((
            (ping.get("payload") or {}).get("control_plane", {}).get("audit_ok")
            for ping in item.get("ping", []) if ping.get("payload")
        ), None)
        lines.append(
            f"  pid {item['pid']} ← {item['ppid']} · ports "
            f"{','.join(map(str, item['ports'])) or '-'} · "
            f"cache {item['cache_dir'] or '?'}"
        )
        lines.append(
            f"    started {item['started_at']} · loaded "
            f"{_short(runtime.get('source_digest'))} · disk "
            f"{_short((item.get('disk') or {}).get('source_digest'))} · "
            f"lock {'held' if lock.get('held') else 'NOT HELD'}"
            f"/{owner.get('pid') or '?'} · audit "
            f"{'ok' if audit is True else 'FAILED' if audit is False else '?'}"
        )

    lines.extend(["", f"Desktop hosts · {summary['desktops']}"])
    for item in report["desktops"]:
        lock = item.get("role_lock") or {}
        lines.append(
            f"  pid {item['pid']} ← {item['ppid']} · "
            f"{item['instance']}/{item['role']} · ports "
            f"{','.join(map(str, item['serve_ports'])) or '-'} · "
            f"binary {_short(item.get('binary_digest'))} · "
            f"lock {'held' if lock.get('held') else 'NOT HELD'}"
            f"/{lock.get('owner_pid') or '?'} · started {item['started_at']}"
        )

    lines.extend([
        "",
        f"Terminal adapters · {summary['registered_ttyds']}/"
        f"{summary['ttyds']} registered",
    ])
    for item in report["ttyds"]:
        marker = "✓" if item["registered"] else "!"
        lines.append(
            f"  {marker} pid {item['pid']} ← {item['ppid']} · "
            f":{item['port'] or '?'} {item['route'] or '?'} · "
            f"cache {item['cache_dir'] or '?'}"
        )

    tmux_holders = report.get("tmux_holders") or []
    lines.extend([
        "",
        f"Agent holders · {summary.get('owned_tmux_holders', 0)}/"
        f"{summary.get('tmux_holders', len(tmux_holders))} owned",
    ])
    for item in tmux_holders:
        owners = item.get("owners") or []
        marker = "✓" if owners else "!"
        label = ", ".join(
            str(owner.get("card_id") or owner.get("source") or "?")
            for owner in owners[:2]
        ) or "unowned"
        lines.append(
            f"  {marker} {item['name']} · panes "
            f"{','.join(map(str, item.get('pane_pids') or [])) or '-'} · {label}"
        )

    event_count = sum(len(items) for items in report["recent_events"].values())
    lines.extend(["", f"Recent destructive lifecycle events · {event_count}"])
    for cache, events in report["recent_events"].items():
        if not events:
            continue
        lines.append(f"  {cache}")
        for item in events[:8]:
            reason = (item.get("payload") or {}).get("reason")
            lines.append(
                f"    {item.get('created_at')} · {item.get('type')} · "
                f"{_short(item.get('card_id'), 24)}"
                f"{' · ' + str(reason) if reason else ''}"
            )

    lines.extend(["", "Findings"])
    if not report["findings"]:
        lines.append("  ✓ no topology violations found")
    for item in report["findings"]:
        marker = "✗" if item["severity"] == "error" else "!"
        lines.append(f"  {marker} [{item['code']}] {item['message']}")
    return "\n".join(lines)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stray doctor",
        description=(
            "Inspect live serve/desktop/ttyd/tmux ownership without changing it."
        ),
    )
    parser.add_argument("--json", action="store_true", help="emit the full machine-readable report")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    report = collect()
    print(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
        if args.json else render(report)
    )
    if report["summary"]["errors"]:
        return 2
    if report["summary"]["warnings"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

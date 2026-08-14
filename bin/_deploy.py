#!/usr/bin/env python3
"""Hardened restart for the complete production Stray runtime.

The problem: serve.py is the LAN dashboard (phone talks to :9876). Iterating on
it used to mean `kill` + relaunch in place — a syntax error, a bad import, or a
port still held by a stale process left it dead, and (no supervisor) it stayed
dead until someone walked to the Mac.

Two guarantees, layered:
  • SUPERVISOR (launchd KeepAlive): once installed, macOS relaunches serve within
    seconds whenever it exits — crash, OOM, or a botched restart — and on every
    login/reboot. `install` writes + bootstraps the agent; `kickstart` restarts
    the supervised process atomically.
  • PRE-FLIGHT GATE (`restart`): before touching production we (1) py_compile
    every bin/*.py and (2) boot the candidate FULLY ISOLATED — random port,
    throwaway cache/projects dir, a private `stray-smoke` tmux socket, STRAY_NO_BG
    — and wait for /ping. Only if that healthy boot succeeds do we kickstart the
    real instance. A broken edit is caught against a throwaway port; the running
    :9876 is never killed until the replacement is proven to boot.

The default restart also rebuilds and replaces the macOS Overlay + Board views.
It intentionally preserves Agent, tmux and ttyd processes; the restarted serve
adopts those durable runtime routes from the control plane. ``--serve-only`` is
reserved for the desktop runner when it needs to refresh a stale serve without
recursively restarting itself.

Subcommands: restart (default) · --serve-only · install · uninstall · status
"""
from __future__ import annotations

import json
import os
import plistlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

LABEL = "com.claude-stray.serve"
REPO = Path(__file__).resolve().parent.parent
BIN_DIR = Path(__file__).resolve().parent
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))
from _runtime_identity import source_identity
from _desktop_restart import build_candidate as build_desktop_candidate
from _desktop_restart import restart as restart_desktop

SERVE = REPO / "bin" / "serve.py"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOG_DIR = Path.home() / "Library" / "Logs" / "claude-stray"
# The production tmux socket the supervised serve owns — NEVER use this for the
# smoke boot (it would let a candidate disturb live webterminals).
PROD_TMUX_SOCKET = "stray"
SMOKE_TMUX_SOCKET = "stray-smoke"


# ---------------------------------------------------------------- preflight ---

def compile_all(root: "Path | None" = None) -> tuple[bool, str]:
    """py_compile every *.py under `root` (default bin/). Catches syntax errors
    with zero side effects and without importing (so no network / disk / port
    use). Returns (ok, err)."""
    import py_compile
    base = root if root is not None else (REPO / "bin")
    for p in sorted(Path(base).glob("*.py")):
        try:
            py_compile.compile(str(p), doraise=True)
        except py_compile.PyCompileError as e:
            return False, f"{p.name}: {e.msg}"
    return True, ""


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def smoke(timeout: float = 20.0) -> tuple[bool, str]:
    """Boot the candidate serve FULLY ISOLATED and wait for /ping. Proves it
    imports, binds, and routes — without touching production cache, :9876, or the
    'stray' tmux server. Returns (ok, detail). Always cleans up the candidate."""
    if not SERVE.is_file():
        return False, f"serve.py not found at {SERVE}"
    port = _free_port()
    tmp = tempfile.mkdtemp(prefix="stray-smoke-")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("STRAY_", "TMUX", "ZELLIJ"))}
    env.update({
        # _repo_root normally resolves linked worktrees back to the main
        # checkout so runtime state has one owner. A candidate smoke is the
        # deliberate exception: it must serve and fingerprint the worktree
        # being validated, while cache/projects remain isolated below.
        "STRAY_REPO_ROOT": str(REPO),
        "STRAY_CACHE_DIR": os.path.join(tmp, "cache"),
        "STRAY_PROJECTS_DIR": os.path.join(tmp, "projects"),
        "STRAY_PORTS": str(port),
        "STRAY_TMUX_SOCKET": SMOKE_TMUX_SOCKET,
        "STRAY_NO_BG": "1",                       # skip first-sync / schedulers
    })
    os.makedirs(env["STRAY_CACHE_DIR"], exist_ok=True)
    os.makedirs(env["STRAY_PROJECTS_DIR"], exist_ok=True)
    log = open(os.path.join(tmp, "smoke.log"), "w+")
    proc = subprocess.Popen([sys.executable, str(SERVE), "--no-open"],
                            env=env, stdout=log, stderr=subprocess.STDOUT)
    expected_digest = source_identity(REPO)["source_digest"]
    try:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if proc.poll() is not None:           # died on boot
                log.seek(0)
                return False, "candidate exited on boot:\n" + _tail(log.read())
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/ping", timeout=2) as r:
                    if r.status == 200:
                        payload = json.load(r)
                        actual = ((payload.get("runtime") or {})
                                  .get("source_digest"))
                        if actual != expected_digest:
                            return False, (
                                "candidate answered /ping with the wrong "
                                f"source digest: expected {expected_digest[:12]}, "
                                f"got {str(actual)[:12]}"
                            )
                        return True, (
                            f"healthy on :{port}, release "
                            f"{expected_digest[:12]}"
                        )
            except Exception:
                pass
            time.sleep(0.4)
        log.seek(0)
        return False, "candidate never answered /ping:\n" + _tail(log.read())
    finally:
        try:
            proc.terminate(); proc.wait(timeout=8)
        except Exception:
            proc.kill()
        # tear down any holder the candidate spun up on its PRIVATE socket only.
        tmux = shutil.which("tmux")
        if tmux and SMOKE_TMUX_SOCKET != PROD_TMUX_SOCKET:
            subprocess.run([tmux, "-L", SMOKE_TMUX_SOCKET, "kill-server"],
                           capture_output=True)
        log.close()
        shutil.rmtree(tmp, ignore_errors=True)


def _tail(s: str, n: int = 15) -> str:
    return "\n".join(s.splitlines()[-n:])


# ---------------------------------------------------------------- launchd ----

def _domain() -> str:
    return f"gui/{os.getuid()}"


def is_supervised() -> bool:
    """True if the launchd agent is bootstrapped (loaded)."""
    r = subprocess.run(["launchctl", "print", f"{_domain()}/{LABEL}"],
                       capture_output=True, text=True)
    return r.returncode == 0


def _serve_path_env() -> str:
    """launchd hands processes a minimal PATH; serve.py shells out to tmux / ttyd
    / claude / git. Build a PATH that includes Homebrew, ~/.local/bin, and the
    real dirs of those tools so the supervised serve finds them."""
    dirs: list[str] = []
    for d in ("/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin",
              str(Path.home() / ".local" / "bin"), "/usr/bin", "/bin",
              "/usr/sbin", "/sbin"):
        if d not in dirs:
            dirs.append(d)
    for tool in ("tmux", "ttyd", "claude", "git", "python3"):
        p = shutil.which(tool)
        if p:
            parent = str(Path(p).resolve().parent)
            if parent not in dirs:
                dirs.append(parent)
    return ":".join(dirs)


def build_plist(*, lan: bool = True) -> dict:
    """The launchd agent definition. KeepAlive=true → relaunch on ANY exit
    (crash recovery + survives a botched restart); RunAtLoad → start at login."""
    args = [sys.executable, str(SERVE), "--no-open"]
    if lan:
        args.append("--lan")
    env = {"PATH": _serve_path_env()}
    # carry a pinned LAN IP through only if the user pinned one (else autodetect,
    # so it follows home↔office wifi changes — see DD-040).
    if os.environ.get("STRAY_LAN_IP"):
        env["STRAY_LAN_IP"] = os.environ["STRAY_LAN_IP"]
    return {
        "Label": LABEL,
        "ProgramArguments": args,
        "WorkingDirectory": str(REPO),
        "EnvironmentVariables": env,
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 5,
        "ProcessType": "Interactive",
        "StandardOutPath": str(LOG_DIR / "serve.out.log"),
        "StandardErrorPath": str(LOG_DIR / "serve.err.log"),
    }


def install(*, lan: bool = True) -> tuple[bool, str]:
    """Write + bootstrap the launchd agent. Idempotent: re-bootstraps cleanly."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    with open(PLIST, "wb") as f:
        plistlib.dump(build_plist(lan=lan), f)
    # bootout first (ignore "not loaded"), then bootstrap fresh.
    subprocess.run(["launchctl", "bootout", f"{_domain()}/{LABEL}"],
                   capture_output=True)
    r = subprocess.run(["launchctl", "bootstrap", _domain(), str(PLIST)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        # fall back to the legacy load (older macOS) before giving up.
        r2 = subprocess.run(["launchctl", "load", "-w", str(PLIST)],
                           capture_output=True, text=True)
        if r2.returncode != 0:
            return False, (r.stderr or r.stdout or "bootstrap failed").strip()
    return True, str(PLIST)


def uninstall() -> tuple[bool, str]:
    subprocess.run(["launchctl", "bootout", f"{_domain()}/{LABEL}"],
                   capture_output=True)
    subprocess.run(["launchctl", "unload", str(PLIST)], capture_output=True)
    if PLIST.exists():
        PLIST.unlink()
    return True, "launchd agent removed"


def kickstart() -> tuple[bool, str]:
    """Restart the supervised serve atomically (kill + relaunch under launchd)."""
    r = subprocess.run(
        ["launchctl", "kickstart", "-k", f"{_domain()}/{LABEL}"],
        capture_output=True, text=True)
    if r.returncode != 0:
        return False, (r.stderr or r.stdout or "kickstart failed").strip()
    return True, "kickstarted"


def _wait_ping(port: int = 9876, timeout: float = 45.0) -> bool:
    # 45s, not 15: the PRODUCTION instance runs full background init (first-sync,
    # schedulers, resource poll) and boots slower than the STRAY_NO_BG smoke — a
    # tighter window false-negatives a restart that actually succeeded.
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/ping", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.4)
    return False


def _wait_release(port: int = 9876, timeout: float = 45.0) -> bool:
    """Wait for the exact on-disk release, not merely any listener on the port."""
    expected = source_identity(REPO)["source_digest"]
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/ping", timeout=2) as response:
                payload = json.load(response)
                if (response.status == 200
                        and (payload.get("runtime") or {}).get("source_digest")
                        == expected):
                    return True
        except Exception:
            pass
        time.sleep(0.4)
    return False


# ---------------------------------------------------------------- command ----

def cmd_serve_restart() -> int:
    print("· pre-flight: py_compile bin/*.py …")
    ok, err = compile_all()
    if not ok:
        print(f"✗ 编译失败,生产实例未动:\n  {err}", file=sys.stderr)
        return 1
    print("· pre-flight: 隔离冒烟(临时端口 + stray-smoke socket)…")
    ok, detail = smoke()
    if not ok:
        print(f"✗ 候选实例没起来,生产实例未动:\n  {detail}", file=sys.stderr)
        return 1
    print(f"  ✓ {detail}")
    if not is_supervised():
        print("✗ launchd 托管未安装 —— 先跑 `stray restart --install` 一次。\n"
              "  (生产实例未动)", file=sys.stderr)
        return 1
    print("· 预检通过 → 重启生产实例(launchctl kickstart)…")
    ok, detail = kickstart()
    if not ok:
        print(f"✗ kickstart 失败:{detail}", file=sys.stderr)
        return 1
    if _wait_release():
        digest = source_identity(REPO)["source_digest"][:12]
        print(f"✓ 生产实例已重启,:9876 运行 release {digest}。")
        return 0
    print("✗ 重启后 :9876 未运行当前磁盘 release —— 看日志 "
          f"{LOG_DIR/'serve.err.log'}(launchd KeepAlive 会持续重试)",
          file=sys.stderr)
    return 1


def cmd_restart() -> int:
    print("· pre-flight: cargo build macOS Overlay + Board …")
    ok, detail = build_desktop_candidate()
    if not ok:
        print(f"✗ 桌面候选构建失败，当前运行实例未动:\n  {detail}", file=sys.stderr)
        return 1
    print(f"  ✓ {detail}")

    if cmd_serve_restart() != 0:
        print("✗ serve 未完成替换，桌面端保持原状。", file=sys.stderr)
        return 1

    print("· serve 已就绪 → 重启桌面 Overlay + Board …")
    ok, detail = restart_desktop()
    if not ok:
        print(f"✗ 桌面端重启失败:\n  {detail}", file=sys.stderr)
        return 1
    print(f"✓ {detail}")
    print("  保留: Agent、tmux holder、ttyd adapter、Card/Workbench 状态。")
    return 0


def cmd_install() -> int:
    print("· 预检:隔离冒烟,先确认当前代码能起来 …")
    ok, detail = smoke()
    if not ok:
        print(f"✗ 当前代码冒烟失败,不安装:\n  {detail}", file=sys.stderr)
        return 1
    ok, detail = install(lan=True)
    if not ok:
        print(f"✗ 安装 launchd 失败:{detail}", file=sys.stderr)
        return 1
    print(f"✓ launchd 托管已安装:{detail}")
    if _wait_release():
        digest = source_identity(REPO)["source_digest"][:12]
        print(f"✓ 生产实例已在托管下运行,:9876 release {digest}。")
        return 0
    print(f"… 已 bootstrap,但 :9876 还没就绪(若 9876 被占用,先停掉旧实例;"
          f"launchd 会自动接管)。日志:{LOG_DIR/'serve.err.log'}")
    return 0


def cmd_status() -> int:
    sup = is_supervised()
    up = _wait_ping(timeout=2)
    current = _wait_release(timeout=2) if up else False
    print(f"launchd 托管 : {'已安装' if sup else '未安装'}  ({PLIST})")
    print(f":9876/ping  : {'正常' if up else '没通'}")
    print(f"运行版本    : {'当前磁盘 release' if current else '不一致或不可识别'}")
    if sup:
        subprocess.run(["launchctl", "print", f"{_domain()}/{LABEL}"])
    return 0 if (sup and up and current) else 1


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "restart"
    if cmd in ("--install", "install"):
        return cmd_install()
    if cmd in ("--uninstall", "uninstall"):
        ok, detail = uninstall()
        print(("✓ " if ok else "✗ ") + detail)
        return 0 if ok else 1
    if cmd in ("--status", "status"):
        return cmd_status()
    if cmd in ("--serve-only", "serve-only"):
        return cmd_serve_restart()
    return cmd_restart()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

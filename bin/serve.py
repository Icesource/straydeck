#!/usr/bin/env python3
"""
Unified local server for claude-stray.

Listens on 127.0.0.1:9876 (falls back to 9877, 9878 if busy):

  GET  /                  -> serves bin/cockpit.html (the cockpit UI)
  GET  /mindmap-tree.html -> serves cache/mindmap-tree.html (markmap export view)
  GET  /cache/...         -> serves files from cache/ (json data, etc.)
  GET  /ping              -> health check + capabilities
  GET  /api/data          -> current dashboard.json + locations + overrides + lifecycle
  POST /api/save          -> persist user overrides (task toggles, archive, delete)
  POST /api/refresh       -> trigger background AI refresh
  POST /api/lifecycle     -> pause / resume the pipeline (DD-005)
                             body: {"action": "pause"|"resume", "reason": "..."}
  POST /api/send          -> body {sid, text}      -> inject into the session's live tmux holder

The primary listener remains loopback.  Optional LAN access binds a second
listener and requires the persisted LAN token.
"""

from __future__ import annotations

import copy
import base64
import errno
import hashlib
import io
import json
import mimetypes
import os
import re
import shutil
import shlex
import signal
import time
import uuid
from datetime import datetime, timedelta, timezone
import subprocess
import sys
import threading
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

try:
    from _repo_root import repo_root
    REPO_ROOT = repo_root()
except Exception:
    REPO_ROOT = Path(__file__).resolve().parent.parent

try:
    from _cache_lock import cache_lock as _cache_lock
except Exception:
    import contextlib
    _cache_lock = contextlib.nullcontext  # type: ignore[assignment]
# STRAY_CACHE_DIR / STRAY_PROJECTS_DIR / STRAY_PORTS / STRAY_TMUX_SOCKET /
# STRAY_NO_BG are test-isolation overrides: integration tests run a REAL serve
# against a throwaway cache + fake projects dir + ephemeral port without ever
# touching the production instance. Defaults preserve normal behavior exactly.
CACHE_DIR = Path(os.environ.get("STRAY_CACHE_DIR") or (REPO_ROOT / "cache"))
UPLOAD_DIR = CACHE_DIR / "uploads"
UPLOAD_MAX_BYTES = 8 * 1024 * 1024
TREE_FILE = CACHE_DIR / "mindmap-tree.html"
DASHBOARD_JSON = CACHE_DIR / "dashboard.json"
LOCATIONS_JSON = CACHE_DIR / "session_locations.json"
OVERRIDES_JSON = CACHE_DIR / "user_overrides.json"
DELETED_JSON = CACHE_DIR / "deleted_ids.json"
PARKED_JSON = CACHE_DIR / "parked.json"   # DD-038: user-pressed 挂起 state (id+sessions -> wake_at)
ARCHIVE_DIR = CACHE_DIR / "archive"
COCKPIT_FILE = REPO_ROOT / "bin" / "cockpit.html"  # DD-015 cockpit (live, real data)
WORKBENCH_STATE_FILE = REPO_ROOT / "bin" / "workbench-state.js"
DELIVERY_MAP_UI_FILE = REPO_ROOT / "bin" / "delivery-map-ui.js"
WORKLINE_UI_FILE = REPO_ROOT / "bin" / "workline-ui.js"
MARKED_REPLY_TERMINAL_FILE = REPO_ROOT / "bin" / "marked-reply-terminal.js"
MOBILE_FILE = REPO_ROOT / "bin" / "mobile.html"    # DD-040 mobile triage (/m)
ISLAND_FILE = REPO_ROOT / "desktop" / "island" / "index.html"
COMPANION_DIR = REPO_ROOT / "chrome-extension"
RENDER_TREE = REPO_ROOT / "bin" / "render-tree.py"
PIPELINE_RUN = REPO_ROOT / "bin" / "pipeline-run.sh"
RETRANSLATE_PY = REPO_ROOT / "bin" / "retranslate.py"
RETRANSLATE_STATUS = CACHE_DIR / "retranslate_status.json"
DERIVED_DIR = CACHE_DIR / "derived"
SUMMARIES_DIR = CACHE_DIR / "summaries"  # Layer-1 per-session summaries
MILESTONES_DIR = CACHE_DIR / "milestones"  # DD-037 per-session milestone contracts
SYNC_STATUS_JSON = CACHE_DIR / "sync_status.json"  # first-sync health for the UI
SYNC_LOG = CACHE_DIR / "sync.log"
CONTROL_PLANE_DB = CACHE_DIR / "control-plane.sqlite"

try:
    import _control_plane
except Exception as _control_plane_import_error:
    print(f"[serve] control plane unavailable: {_control_plane_import_error}", file=sys.stderr)
    _control_plane = None
try:
    import _marked_replies
except ImportError:
    _marked_replies = None
try:
    import _marked_reply_terminal
except ImportError:
    _marked_reply_terminal = None
try:
    import _attention
except Exception as _attention_import_error:
    print(f"[serve] attention inbox unavailable: {_attention_import_error}", file=sys.stderr)
    _attention = None


class _LifecycleCommandError(RuntimeError):
    """A Card command rejected before any compatibility projection changed."""

    def __init__(self, status: int, code: str, detail: str):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


try:
    import _runtime_identity
    _RUNTIME_IDENTITY = _runtime_identity.process_identity(
        REPO_ROOT,
        component="serve",
        schema_supported=(
            _control_plane.SCHEMA_VERSION if _control_plane is not None else None
        ),
    )
except Exception as _runtime_identity_error:
    print(f"[serve] runtime identity unavailable: {_runtime_identity_error}",
          file=sys.stderr)
    _runtime_identity = None
    _RUNTIME_IDENTITY = {
        "component": "serve", "pid": os.getpid(),
        "error": str(_runtime_identity_error),
    }

import _terminal_supervisor
import _serve_owner
import _session_recovery
import _artifact_images
import _turn_interrupt


def _control_store():
    """Return a path-current Store without touching disk at module import.

    Tests frequently replace ``CACHE_DIR`` after importing serve.py. Constructing
    the Store lazily keeps those tests isolated and avoids creating production
    files merely because a test imported the module.
    """
    if _control_plane is None:
        return None
    return _control_plane.Store(Path(CACHE_DIR) / "control-plane.sqlite")


def _control_config_flag(env_name: str, config_name: str) -> bool:
    """Resolve a control-plane cutover flag with an explicit env override.

    Docker and CI keep using environment variables. A real installation needs
    an accepted cutover to survive an ordinary ``stray serve`` or reboot, so
    production can persist the same decision in ``cache/config.json``.
    """
    raw = os.environ.get(env_name)
    if raw is not None:
        return raw.strip().lower() in ("1", "true", "yes", "on")
    try:
        config = json.loads((CACHE_DIR / "config.json").read_text())
    except (OSError, ValueError, TypeError):
        return False
    return bool(config.get(config_name))


def _control_required() -> bool:
    return _control_config_flag(
        "STRAY_CONTROL_PLANE_REQUIRED", "control_plane_required",
    )


def _control_initialize_startup() -> dict:
    """Initialize/upgrade the control-plane schema without reading legacy JSON.

    Once SQLite is authoritative, an ordinary serve restart is not a migration
    command.  Reading compatibility projections here lets an old JSON writer
    overwrite newer Card/Workbench facts merely because the process restarted.
    Legacy import remains available only through ``bin/control-plane.py
    import`` as an explicit, offline maintenance action.
    """
    if _control_plane is None:
        return {"ok": False, "error": "module unavailable"}
    try:
        # Schema ownership belongs to the newly-starting serve process. Agent
        # hooks and helper CLIs may run newer working-tree code while the old
        # production process is still alive; they must never migrate its DB.
        store = _control_store()
        if store is None:
            return {"ok": False, "error": "store unavailable"}
        store.initialize(allow_migrate=True)
        with store.connection() as con:
            schema_version = int(
                con.execute("PRAGMA user_version").fetchone()[0]
            )
        return {"ok": True, "schema_version": schema_version}
    except Exception as error:
        if _control_required():
            raise
        print(f"[serve] control-plane initialization failed: {error}",
              file=sys.stderr)
        return {"ok": False, "error": str(error)}


def _control_best_effort(operation, *, context: str = "control-plane"):
    """Run a shadow write; Docker acceptance may promote failures to fatal."""
    try:
        return operation()
    except Exception as error:
        if _control_required():
            raise
        print(f"[serve] {context} shadow write failed: {error}", file=sys.stderr)
        return None

_UPLOAD_IMAGE_TYPES = {
    "image/png": (".png", lambda data: data.startswith(b"\x89PNG\r\n\x1a\n")),
    "image/jpeg": (".jpg", lambda data: data.startswith(b"\xff\xd8\xff")),
    "image/webp": (".webp", lambda data: len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"),
    "image/gif": (".gif", lambda data: data.startswith((b"GIF87a", b"GIF89a"))),
}


def _companion_zip_bytes(source_dir: Path | None = None) -> bytes:
    """Build the small Chrome companion bundle without writing generated files."""
    source = source_dir or COMPANION_DIR
    wanted = ("manifest.json", "background.js", "README.md")
    if not source.is_dir() or any(not (source / name).is_file() for name in wanted):
        raise FileNotFoundError("Stray Companion extension is incomplete")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name in wanted:
            bundle.writestr(f"stray-companion/{name}", (source / name).read_bytes())
    return out.getvalue()


def _save_uploaded_image(body: dict, upload_dir: Path | None = None) -> dict:
    mime = str(body.get("type") or "").lower().strip()
    if mime not in _UPLOAD_IMAGE_TYPES:
        raise ValueError("unsupported image type")
    encoded = str(body.get("data") or "")
    if encoded.startswith("data:"):
        encoded = encoded.split(",", 1)[-1]
    try:
        data = base64.b64decode(encoded, validate=True)
    except Exception as error:
        raise ValueError("invalid base64 image") from error
    if not data:
        raise ValueError("empty image")
    if len(data) > UPLOAD_MAX_BYTES:
        raise ValueError("image too large")
    extension, valid_magic = _UPLOAD_IMAGE_TYPES[mime]
    if not valid_magic(data):
        raise ValueError("image content does not match type")
    directory = upload_dir or UPLOAD_DIR
    directory.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()[:12]
    target = directory / f"stray-upload-{int(time.time() * 1000)}-{digest}{extension}"
    target.write_bytes(data)
    try:
        target.chmod(0o600)
    except OSError:
        pass
    return {"path": str(target.resolve()), "name": target.name, "size": len(data), "type": mime}

try:
    import _reader
    _READER = _reader.Registry(CACHE_DIR)
except Exception:
    _reader = None
    _READER = None

PORTS = ([int(p) for p in os.environ["STRAY_PORTS"].replace(",", " ").split()]
         if os.environ.get("STRAY_PORTS") else [9876, 9877, 9878])
BIND = "127.0.0.1"
# DD-040 multi-device: by default serve binds loopback only (no auth needed —
# the loopback trust model). `--lan` / STRAY_BIND opens it to the local network
# so a phone/iPad on the same wifi can reach the cockpit; that REQUIRES a token
# (set below). We never tunnel (the company mac forbids 内网穿透) — this is plain
# same-LAN access, qualitatively different and footprint-minimized: bind the LAN
# interface IP, not 0.0.0.0, so corp ethernet/VPN stay silent.
LAN_TOKEN_FILE = CACHE_DIR / "lan_token"  # NOT served via /api/data (kept off the wire)
LAN_TOKEN = None  # loaded/created only when binding non-loopback


def _is_loopback_host(host: str) -> bool:
    h = (host or "").strip().strip("[]")
    return h in ("127.0.0.1", "::1", "localhost") or h.startswith("127.")


def _is_rfc1918(ip: str) -> bool:
    if not ip:
        return False
    a = ip.split(".")
    if len(a) != 4 or not all(p.isdigit() and 0 <= int(p) <= 255 for p in a):
        return False
    o = [int(p) for p in a]
    return (o[0] == 10
            or (o[0] == 172 and 16 <= o[1] <= 31)
            or (o[0] == 192 and o[1] == 168))


def _default_route_ip() -> str | None:
    """Source IP of the default route (UDP connect() picks it without sending
    a packet). On a plain home wifi this IS the LAN IP; with a corp VPN up it's
    the VPN IP, so the caller treats a non-private result as 'keep looking'."""
    import socket as _s
    sock = _s.socket(_s.AF_INET, _s.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 9)); return sock.getsockname()[0]
    except Exception:
        return None
    finally:
        sock.close()


def _all_ipv4s() -> list:
    """Every IPv4 bound to a local interface, via the platform's own tool.
    Lets us find the home-wifi address even when the default route is a corp
    VPN (which the connect() trick alone would miss)."""
    import re
    try:
        if sys.platform.startswith("win"):
            out = subprocess.run(["ipconfig"], capture_output=True, text=True,
                                 timeout=5).stdout
            return re.findall(r"IPv4[^\n:]*:\s*(\d+\.\d+\.\d+\.\d+)", out)
        out = subprocess.run(["ifconfig"], capture_output=True, text=True,
                             timeout=5).stdout
        return re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", out)
    except Exception:
        return []


_TUNNEL_IFACES = ("utun", "ppp", "ipsec", "tun", "tap", "gif", "stf")


def _default_iface_ip() -> str | None:
    """The IPv4 of the interface carrying the default route — i.e. the REAL
    wifi/ethernet the phone shares. This is the reliable signal: it works on a
    corp LAN whose range isn't RFC1918 (e.g. 30.x), and it never returns a VPN
    tunnel (those are point-to-point side interfaces, not the default route;
    and a full-tunnel VPN iface is name-filtered). macOS/BSD: `route get
    default` → iface → `ipconfig getifaddr`. Linux/WSL: `ip route get`."""
    import re
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["route", "-n", "get", "default"],
                                 capture_output=True, text=True, timeout=5).stdout
            m = re.search(r"interface:\s*(\S+)", out)
            if not m:
                return None
            iface = m.group(1)
            if iface.startswith(_TUNNEL_IFACES):
                return None
            ip = subprocess.run(["ipconfig", "getifaddr", iface],
                                capture_output=True, text=True, timeout=5).stdout.strip()
            return ip or None
        if sys.platform.startswith("linux"):
            out = subprocess.run(["ip", "route", "get", "1.1.1.1"],
                                 capture_output=True, text=True, timeout=5).stdout
            dev = re.search(r"\bdev\s+(\S+)", out)
            if dev and dev.group(1).startswith(_TUNNEL_IFACES):
                return None
            src = re.search(r"\bsrc\s+(\d+\.\d+\.\d+\.\d+)", out)
            return src.group(1) if src else None
    except Exception:
        return None
    return None


def _detect_lan_ip() -> str | None:
    """The IPv4 to bind so a phone on the same wifi can reach this host.

    Priority: the default-route interface's IP (real wifi/ethernet, e.g. en0).
    This is correct even when the corp LAN uses a non-RFC1918 range (30.x) and,
    crucially, never picks a VPN tunnel (utun 192.168.x looks 'private' but is
    point-to-point and unreachable from the phone). Falls back to the old
    connect-trick + RFC1918 enumeration when the default iface can't be read
    (rare). STRAY_LAN_IP overrides everything upstream in _resolve_bind."""
    di = _default_iface_ip()
    if di and not di.startswith(("127.", "169.254.")):
        return di
    dr = _default_route_ip()
    if dr and _is_rfc1918(dr):
        return dr
    priv = [ip for ip in _all_ipv4s()
            if _is_rfc1918(ip) and not ip.startswith("127.")]
    for pref in ("192.168.", "10.", "172."):
        for ip in priv:
            if ip.startswith(pref):
                return ip
    return dr  # last resort; caller falls back to 0.0.0.0 if None/loopback


def _resolve_bind(lan: bool):
    """Return (primary, secondary, lan_mode).

    The PRIMARY listener stays loopback whenever possible so the desktop
    cockpit and all 127.0.0.1 self-POSTs keep working token-free. The
    SECONDARY listener (when set) is the LAN IP that a phone reaches — it
    shares the same port and the same Handler, and is token-gated.

    - STRAY_BIND=<x> (explicit): bind exactly that, single listener. If it's
      a non-loopback/0.0.0.0 address, token mode turns on.
    - --lan: primary=127.0.0.1 + secondary=<detected LAN IP> (dual-bind, keeps
      footprint to the wifi interface). If no private IP is found (e.g. only a
      corp VPN route), fall back to a single 0.0.0.0 listener.
    - neither: loopback only, no token."""
    env = (os.environ.get("STRAY_BIND") or "").strip()
    if env:
        return env, None, not _is_loopback_host(env)
    if not lan:
        return "127.0.0.1", None, False
    # STRAY_LAN_IP=<ip>: pin the SECONDARY (phone-facing) listener explicitly,
    # keeping loopback primary token-free. Escape hatch for when auto-detect
    # picks the wrong NIC — e.g. a corp LAN on a non-RFC1918 range (30.x) the
    # rfc1918 gate skips, while a VPN tunnel's 192.168.x looks "private" but is
    # unreachable from the phone. Smallest footprint: binds only this one NIC.
    forced = (os.environ.get("STRAY_LAN_IP") or "").strip()
    if forced:
        return "127.0.0.1", forced, not _is_loopback_host(forced)
    # Trust the detected real-interface IP (default-route NIC, VPN-tunnel-safe)
    # even if it's a non-RFC1918 corp range — that's the wifi the phone shares.
    ip = _detect_lan_ip()
    if ip and not _is_loopback_host(ip):
        return "127.0.0.1", ip, True
    print(f"[serve] --lan: couldn't detect the wifi NIC (got {ip!r}); binding "
          f"0.0.0.0. Pin it with STRAY_LAN_IP=<ip> stray --serve --lan.",
          file=sys.stderr)
    return "0.0.0.0", None, True


def _load_or_create_token() -> str:
    """A static per-install token gating every non-loopback request. Stored
    in cache/lan_token (mode 600), never sent in /api/data."""
    global LAN_TOKEN
    try:
        if LAN_TOKEN_FILE.exists():
            t = LAN_TOKEN_FILE.read_text().strip()
            if t:
                LAN_TOKEN = t
                return t
    except Exception:
        pass
    import secrets
    t = secrets.token_urlsafe(18)
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        LAN_TOKEN_FILE.write_text(t)
        os.chmod(LAN_TOKEN_FILE, 0o600)
    except Exception as e:
        print(f"[serve] could not persist lan_token: {e}", file=sys.stderr)
    LAN_TOKEN = t
    return t
PROJECTS_DIR = Path(os.environ.get("STRAY_PROJECTS_DIR")
                    or (Path.home() / ".claude" / "projects"))
_TMUX_SOCKET = os.environ.get("STRAY_TMUX_SOCKET") or "stray"
# STRAY_NO_BG=1: skip first-sync / update checks / derived scheduler (tests).
_NO_BG = os.environ.get("STRAY_NO_BG") == "1"
try:
    _WORK_MAP_AUTO_INTERVAL_SECS = max(
        30.0, float(os.environ.get("STRAY_WORK_MAP_INTERVAL_SECS") or 300))
except ValueError:
    _WORK_MAP_AUTO_INTERVAL_SECS = 300.0
_WORK_MAP_AUTO_POLL_SECS = min(30.0, _WORK_MAP_AUTO_INTERVAL_SECS)

try:
    import _resource_enrichment
    _RESOURCE_ENRICHER = _resource_enrichment.ResourceEnricher(
        CACHE_DIR,
        enabled=(not _NO_BG and os.environ.get("STRAY_RESOURCE_AI", "1") != "0"),
        # Resource copy is global derived data, not a turn in the card's old
        # session.  Follow the configured background Agent so migrated Claude
        # cards can still be enriched after the user switches to Codex.
        worker_factory=lambda _card: _background_worker(),
    )
except Exception as _resource_enrichment_error:
    print(f"[serve] resource enrichment unavailable: {_resource_enrichment_error}", file=sys.stderr)
    _RESOURCE_ENRICHER = None

try:
    import _delivery_map
    _DELIVERY_MAP = _delivery_map.DeliveryMapService(
        CACHE_DIR,
        enabled=(not _NO_BG
                 and os.environ.get("STRAY_DELIVERY_MAP_AI", "1") != "0"),
        # Delivery structure is a disposable Summary projection.  Provider
        # facts and user dependency overrides remain separate authorities.
        worker_factory=lambda _card: _background_worker(),
    )
except Exception as _delivery_map_error:
    print(f"[serve] delivery map unavailable: {_delivery_map_error}", file=sys.stderr)
    _DELIVERY_MAP = None

try:
    import _delivery_map_pipeline
    _DELIVERY_MAP_COORDINATOR = _delivery_map_pipeline.Coordinator(CACHE_DIR)
except Exception as _delivery_map_pipeline_error:
    print(
        f"[serve] delivery map pipeline unavailable: {_delivery_map_pipeline_error}",
        file=sys.stderr,
    )
    _DELIVERY_MAP_COORDINATOR = None

try:
    import _work_map
    _WORK_MAP = _work_map.WorkMapService(
        CACHE_DIR,
        enabled=(not _NO_BG and os.environ.get("STRAY_WORK_MAP_AI", "1") != "0"),
        # Global organization follows the configured background worker and is
        # never attributed to whichever Card happened to request it.
        worker_factory=lambda: _background_worker(),
    )
except Exception as _work_map_error:
    print(f"[serve] work map unavailable: {_work_map_error}", file=sys.stderr)
    _WORK_MAP = None

try:
    import _workline_naming
    _WORKLINE_NAMER = _workline_naming.WorklineNamingService(
        enabled=(not _NO_BG
                 and os.environ.get("STRAY_WORKLINE_NAME_AI", "1") != "0"),
        # Naming a user-created group is a small global presentation task, not
        # a continuation of either Card which happened to form the group.
        worker_factory=lambda: _background_worker(),
    )
except Exception as _workline_naming_error:
    print(
        f"[serve] work-line naming unavailable: {_workline_naming_error}",
        file=sys.stderr,
    )
    _WORKLINE_NAMER = None

# A 'running' record whose transcript has been silent this long is a dead turn
# (Ctrl-C interrupt / crash fire no Stop or SessionEnd) -> downgrade to idle
# (an interrupted turn leaves the session alive and waiting). Above typical
# tool-call gaps so a long build doesn't flap; recovers to running the moment
# the jsonl resumes (see the jsonl-fresh upgrade in live_snapshot).
RUNNING_STALE_SECS = 300
# sid -> {"port":int,"pid":int}. ttyd procs are spawned start_new_session so a
# serve restart (Ctrl-C) does NOT kill them — the embedded terminals (and the
# claude sessions in them) survive. The map is persisted so a restarted serve
# reconnects to the still-alive ttyds instead of forking a second resume.
_TERMINALS: dict = {}

# Per-sid lock around the terminal open path. 预热和你的点击可能同时请求同一个 sid ——
# 没有它两边都会看到"没有活终端"→ 各自 spawn 一个 ttyd(实测同一 sid 冒出 2~3 个)。
# 串行之后:第一个真正 spawn 并注册,后到的直接看到条目、走 reused → 无缝接管,不争抢。
# (用户 2026-07-09:「要避免用户并发,点击了一个终端要无缝衔接,不要并发争抢」)
# ttyd starts its child only after the first browser WebSocket attaches. Native
# work-surface creation plus initial data loading can legitimately take longer
# than 15s on a cold launch, so keep an unattached newborn long enough for the
# work surface to claim it. Dead entries are still bounded and then reaped.
_TERM_FRESH_SEC = 90.0
_TERM_LOCKS: dict = {}
_TERM_LOCKS_GUARD = threading.Lock()

# webterminal 外观(纯客户端渲染选项,喂给 ttyd 内嵌的 xterm.js,不碰 tmux/进程逻辑)。
# 默认裸 xterm 又黑又刺眼;这里套 Tokyo Night 配色 + JetBrains Mono Nerd Font,
# 让内嵌终端接近 ghostty/iTerm 的观感。改完刷新页面即生效(ttyd 每次现起、现读)。
# theme 键名照 xterm.js ITheme;背景色须与 cockpit `.termframe` 的 background 同色,
# 否则终端与面板间会有一道割裂的黑边(见 cockpit.html 同色注释)。
_TTYD_BG = "#1a1b26"
_TTYD_THEME = {
    "background": _TTYD_BG, "foreground": "#c0caf5",
    "cursor": "#c0caf5", "cursorAccent": _TTYD_BG, "selectionBackground": "#2e3c64",
    "black": "#15161e", "red": "#f7768e", "green": "#9ece6a", "yellow": "#e0af68",
    "blue": "#7aa2f7", "magenta": "#bb9af7", "cyan": "#7dcfff", "white": "#a9b1d6",
    "brightBlack": "#414868", "brightRed": "#f7768e", "brightGreen": "#9ece6a",
    "brightYellow": "#e0af68", "brightBlue": "#7aa2f7", "brightMagenta": "#bb9af7",
    "brightCyan": "#7dcfff", "brightWhite": "#c0caf5",
}
# Mono 变体 = 图标严格单宽,不撑格;NL = 无连字(终端不想要连字)。逐级 fallback 到
# 系统自带 Menlo,记不准精确 family 名也不至于难看。
# ⚠️ 不设 lineHeight:xterm 的 DOM 渲染器在 lineHeight≠1.0 时,算行数(fit)按一个高度、
# 实际渲染每行更高,累积超出 iframe → 底部两三行(输入框 + 状态行)被裁到可视区外,用户
# 「看不到最下面的输入框」(2026-07-13)。默认 1.0 时 fit 与渲染一致,不裁底。
_TTYD_FONT = [
    "-t", "fontFamily=JetBrainsMono Nerd Font Mono, JetBrainsMonoNL Nerd Font Mono, "
          "JetBrainsMono Nerd Font, JetBrains Mono, Menlo, monospace",
    "-t", "fontSize=13",
]


def _ttyd_theme_dict() -> dict:
    """当前终端配色 = 用户在驾驶舱切主题时存进 cache/config.json 的 term_theme.palette;
    没存过 → 默认 Tokyo Night。**关键**:serve 起 ttyd 时【首帧就用它】,而不是写死一个
    主题靠客户端 load 后覆盖(重连/复用时覆盖不可靠 → 主题乱换,用户 2026-07-14)。"""
    try:
        tt = json.loads((CACHE_DIR / "config.json").read_text()).get("term_theme")
        pal = tt.get("palette") if isinstance(tt, dict) else None
        if isinstance(pal, dict) and pal.get("background"):
            return pal
    except Exception:
        pass
    return _TTYD_THEME


def _ttyd_look() -> list:
    """字体(固定)+ 主题(跟随用户全局选择,持久化在 config)。起 ttyd 处 splice 进 args。"""
    return _TTYD_FONT + ["-t", "theme=" + json.dumps(_ttyd_theme_dict(), separators=(",", ":"))]


def _term_lock(sid: str) -> threading.Lock:
    with _TERM_LOCKS_GUARD:
        return _TERM_LOCKS.setdefault(sid, threading.Lock())


def _with_launch_token(inner: str, name: str, value: str | None) -> str:
    """Export a Stray identity token inside the holder's own shell.

    Passing it only in ``Popen(env=...)`` is insufficient when tmux already has
    a server: tmux intentionally imports only its ``update-environment`` allow
    list, which excludes STRAY_* variables.  An explicit export makes the
    SessionStart hook deterministic for both a cold and an existing server.
    """
    if not value:
        return inner
    if name not in ("STRAY_CREATED_TOKEN", "STRAY_CHAT_TOKEN"):
        raise ValueError("unsupported launch token")
    return "export " + name + "=" + shlex.quote(value) + "; " + inner


_TERMINAL_IDENTITY_ENV = (
    "STRAY_CREATED_TOKEN", "STRAY_CHAT_TOKEN", "STRAY_CARD_ID",
    "STRAY_ATTEMPT_ID", "STRAY_LAUNCH_TOKEN", "STRAY_GENERATION", "STRAY_FORK_ID",
)


def _with_terminal_identity(inner: str, *, card_id: str = "",
                            attempt_id: str = "", launch_token: str = "",
                            generation: int | None = None,
                            created_token: str = "") -> str:
    """Export the exact Card/attempt identity inside a holder shell.

    The caller still wraps this with ``_wrap_in_holder``, which first clears
    every inherited STRAY identity from the long-lived tmux server. This export
    therefore describes only the terminal being launched, never the serve or
    parent Card that happened to start it.
    """
    values = (
        ("STRAY_CARD_ID", card_id),
        ("STRAY_ATTEMPT_ID", attempt_id),
        ("STRAY_LAUNCH_TOKEN", launch_token),
        ("STRAY_GENERATION", generation),
        ("STRAY_CREATED_TOKEN", created_token),
    )
    exports = [
        "export " + name + "=" + shlex.quote(str(value))
        for name, value in values if value not in (None, "")
    ]
    return "; ".join(exports + [inner]) if exports else inner


def _terminal_child_env(source: dict | None = None) -> dict:
    """Copy a spawn environment without another Card's durable identity."""
    env = dict(os.environ if source is None else source)
    for name in _TERMINAL_IDENTITY_ENV:
        env.pop(name, None)
    return env


def _clear_terminal_identity(inner: str) -> str:
    return "unset " + " ".join(_TERMINAL_IDENTITY_ENV) + "; " + inner


def _terminal_card_identity(identity: str) -> dict:
    """Resolve one public SID/token to the stable Card launch coordinates."""
    store = _control_store()
    if store is None:
        return {}
    try:
        card_id = store.resolve_card_id(identity)
        state = store.public_state(card_id) if card_id else None
    except Exception:
        return {}
    if not state:
        return {}
    card = state.get("card") or {}
    attempt = state.get("attempt") or {}
    return {
        "card_id": str(card.get("id") or card_id or ""),
        "attempt_id": str(attempt.get("id") or ""),
        "launch_token": str(attempt.get("token") or ""),
        "generation": int(card.get("generation") or 0),
    }
_TERMINAL_TAB_INTENTS = {}
_TERMINAL_TAB_INTENTS_LOCK = threading.Lock()
_BROWSER_COOKIES = []
_BROWSER_COOKIES_LOCK = threading.Lock()


def _control_authoritative() -> bool:
    """Whether card workbench intent is owned exclusively by SQLite.

    The Docker acceptance environment enables this before production cutover.
    Legacy sid/token endpoints remain available, but become command adapters
    instead of a second workbench writer.
    """
    if _control_plane is not None:
        return _control_plane.control_plane_authoritative(CACHE_DIR)
    return _control_config_flag(
        "STRAY_CONTROL_PLANE_AUTHORITATIVE", "control_plane_authoritative",
    )


def _chat_tab_identity(tab_ref: str) -> str:
    if not str(tab_ref).startswith("chat::"):
        return ""
    agent = str(tab_ref).split("::", 1)[1]
    if agent not in ("claude", "codex"):
        return ""
    session = _chat.session_for(CACHE_DIR, agent) or {}
    return str(session.get("sid") or session.get("token") or "")


def _chat_tab_ref_for_identity(identity: str) -> str:
    identity = str(identity or "")
    if not identity:
        return ""
    for agent in ("claude", "codex"):
        session = _chat.session_for(CACHE_DIR, agent) or {}
        if identity in (str(session.get("sid") or ""),
                        str(session.get("token") or "")):
            return "chat::" + agent
    return ""


def _control_terminal_tabs_doc(store=None) -> dict:
    """Compatibility projection preserving typed SQLite tab identities.

    ``sids``/``active`` remain for older clients.  ``tabs`` prevents a cold
    WebView from mistaking the resident chat for a Card merely because both
    happen to have a session-shaped identity.
    """
    store = store or _control_store()
    if store is None:
        return {"sids": [], "active": "", "tabs": []}
    projection = store.workbench_terminal_projection()
    workbench = projection["workbench"]
    identities = dict(projection["identities"])
    card_meta = dict(projection.get("cards") or {})
    tab_refs = workbench.get("open_tab_refs") or workbench.get("open_card_ids") or []
    for tab_ref in tab_refs:
        identity = _chat_tab_identity(tab_ref)
        if identity:
            identities[tab_ref] = str(identity)
    tabs = []
    for tab_ref in tab_refs:
        identity = identities.get(tab_ref)
        if not identity:
            continue
        item = {"sid": identity, "kind": "card"}
        if str(tab_ref).startswith("chat::"):
            item["kind"] = "chat"
            item["agent"] = str(tab_ref).split("::", 1)[1]
        else:
            meta = card_meta.get(str(tab_ref)) or {}
            item.update({
                "card_id": str(meta.get("card_id") or tab_ref),
                "name": str(meta.get("name") or ""),
                "agent": str(meta.get("agent") or ""),
                "parent_card_id": str(meta.get("parent_card_id") or ""),
                "parent_sid": str(meta.get("parent_identity") or ""),
                "origin_sid": str(meta.get("origin_identity") or ""),
            })
        tabs.append(item)
    return {
        "sids": [tab["sid"] for tab in tabs],
        "active": identities.get(
            workbench.get("active_tab_ref") or workbench.get("active_card_id"), ""),
        "tabs": tabs,
    }


def _sync_terminal_tabs_from_control(store=None) -> dict:
    """Return the SID/token compatibility view without creating another writer."""
    return _control_terminal_tabs_doc(store)


def _control_tab_target(store, identity: str) -> tuple[str, bool] | None:
    card_id = store.resolve_card_id(identity)
    if card_id:
        return card_id, False
    system_ref = _chat_tab_ref_for_identity(identity)
    return (system_ref, True) if system_ref else None


def _apply_control_tab(store, action: str, identity: str, *,
                       event_id: str | None = None) -> bool:
    target = _control_tab_target(store, identity)
    if not target:
        return False
    tab_ref, system = target
    current = store.workbench()
    opened = current.get("open_tab_refs") or current.get("open_card_ids") or []
    active = current.get("active_tab_ref") or current.get("active_card_id")
    needs_write = (
        action in ("open", "activate")
        and (tab_ref not in opened or active != tab_ref)
    ) or (action == "close" and tab_ref in opened)
    if needs_write:
        if system:
            store.apply_system_tab(action, tab_ref, event_id=event_id)
        else:
            store.apply_workbench(action, tab_ref, event_id=event_id)
    return True


def _remember_terminal_tabs(sids, active="") -> dict:
    """Open typed Workbench tabs; liveness never removes durable user intent."""
    store = _control_store()
    if store is None:
        return {"sids": [], "active": ""}
    identities = list(dict.fromkeys(
        str(sid) for sid in (sids or []) if str(sid).strip()
    ))
    for identity in identities:
        action = "activate" if identity == str(active or "") else "open"
        _apply_control_tab(
            store, action, identity,
            event_id=f"compat-tab::{action}::{identity}::{time.time_ns()}",
        )
    if active and str(active) not in identities:
        _apply_control_tab(
            store, "activate", str(active),
            event_id=f"compat-tab::activate::{active}::{time.time_ns()}",
        )
    return _control_terminal_tabs_doc(store)


def _forget_terminal_tab(sid: str) -> dict:
    store = _control_store()
    if store is None:
        return {"sids": [], "active": ""}
    _apply_control_tab(
        store, "close", sid,
        event_id=f"compat-tab::close::{sid}::{time.time_ns()}",
    )
    return _control_terminal_tabs_doc(store)


def _apply_terminal_tab_intent(action: str, sid: str, issued_at=None) -> tuple[dict, bool]:
    """Apply one cross-window tab mutation in user-action order.

    Opt1, Opt3 and the browser each own an independent JavaScript request queue.
    Arrival order at this threaded server therefore is not user-action order: an
    old ``activate`` from one surface can arrive after a newer ``close`` from
    another and resurrect the tab.  The UI stamps the action when it is created,
    before it enters a per-window queue.  Keep the newest stamp per sid and apply
    the stamp check plus the JSON mutation under one lock so a stale request can
    neither re-add a closed tab nor tear down a terminal that was reopened later.

    Callers without a stamp retain arrival-order semantics for compatibility.
    Equal duplicate closes are accepted because the UI deliberately sends the
    same close intent to both /terminal-tabs and /terminal-close.
    """
    if action not in ("open", "activate", "close") or not sid:
        return _control_terminal_tabs_doc(), False
    explicit_stamp = issued_at is not None
    try:
        stamp = float(issued_at)
        if stamp <= 0:
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        explicit_stamp = False
        stamp = time.time() * 1000.0
    with _TERMINAL_TAB_INTENTS_LOCK:
        previous = _TERMINAL_TAB_INTENTS.get(sid)
        if previous:
            previous_stamp, previous_action, previous_explicit = previous
            # A page left open across the upgrade has no issuedAt at all. Once a
            # versioned close exists, such legacy navigation is unknowably old;
            # reject it rather than letting it resurrect the tab. Reloading that
            # page produces versioned actions and a real later click works.
            if (not explicit_stamp and previous_explicit
                    and previous_action == "close" and action != "close"):
                return _control_terminal_tabs_doc(), False
            if stamp < previous_stamp or (
                    stamp == previous_stamp
                    and previous_action == "close" and action != "close"):
                return _control_terminal_tabs_doc(), False
        _TERMINAL_TAB_INTENTS[sid] = (stamp, action, explicit_stamp)
        # Bound process-lifetime arrival metadata. Durable visible state lives
        # only in SQLite; queued browser requests do not survive a server
        # restart, so this clock intentionally need not be persisted.
        if len(_TERMINAL_TAB_INTENTS) > 512:
            oldest = sorted(_TERMINAL_TAB_INTENTS,
                            key=lambda key: _TERMINAL_TAB_INTENTS[key][0])[:128]
            for key in oldest:
                if key != sid:
                    _TERMINAL_TAB_INTENTS.pop(key, None)
        store = _control_store()
        if store is None:
            return {"sids": [], "active": ""}, False
        accepted = _apply_control_tab(
            store, action, sid,
            event_id="compat-tab::" + action + "::" + sid + "::" + str(stamp),
        )
        return _control_terminal_tabs_doc(store), accepted


def _replace_terminal_tab_identity(old_sid: str, new_sid: str) -> dict:
    """Refresh the compatibility identity after a Card binds its real SID."""
    # Workbench stores the Card id, not its temporary token or later SID.
    # Session binding therefore changes only this compatibility projection.
    return _control_terminal_tabs_doc()


def _sanitize_provisional_terminal_tabs() -> dict:
    """Refresh runtime identities without deleting Card-level Workbench intent."""
    _rekey_captured_terminals()
    return _control_terminal_tabs_doc()


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except Exception:
        return False
    # ttyd is normally our child.  A terminated child remains addressable by
    # kill(pid, 0) while it is a zombie, so reap it before asking the kernel
    # whether the numeric pid exists.  Treating zombies as live made OpenCard
    # reuse a dead adapter until Python happened to collect its Popen object.
    try:
        waited, _status = os.waitpid(pid, os.WNOHANG)
        if waited == pid:
            return False
    except (ChildProcessError, OSError):
        pass
    # Testbox/Linux can identify a zombie even when the process is not our
    # child.  This is a cheap file read and avoids forking `ps` on every poll.
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        tail = stat[stat.rfind(")") + 2:].split()
        if tail and tail[0] == "Z":
            return False
    except Exception:
        pass
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def _kill_pid_verified(pid, grace: float = 1.0) -> bool:
    """SIGTERM, then VERIFY it actually died; escalate to SIGKILL. The old
    fire-and-forget `os.kill(...)` left the ttyd alive while its registry entry was
    already replaced → an orphan nobody could reach (the /term proxy only routes to
    registry ports) but that still held a port AND a tmux client, so the same claude
    TUI got repainted by several clients at once.
    (用户 2026-07-09:load average 冲到 12,页面/终端全被拖死。)"""
    try:
        pid = int(pid)
    except Exception:
        return True
    if not _pid_alive(pid):
        return True
    def _gone() -> bool:
        # ttyd 是 serve 的子进程:被杀后会先变【僵尸】,而 os.kill(pid,0) 对僵尸仍然成功。
        # 所以必须先收割(waitpid),否则永远判它"还活着",回收看起来总是失败、僵尸还会堆积。
        try:
            os.waitpid(pid, os.WNOHANG)
        except Exception:
            pass
        if not _pid_alive(pid):
            return True
        try:                                  # 非本进程的子进程 → 靠状态位识别僵尸
            st = subprocess.run(["ps", "-o", "state=", "-p", str(pid)],
                                capture_output=True, text=True, timeout=1).stdout.strip()
            return st.startswith("Z")
        except Exception:
            return False

    try:
        os.kill(pid, signal.SIGTERM)
    except Exception:
        pass
    deadline = time.time() + grace
    while time.time() < deadline:
        if _gone():
            return True
        time.sleep(0.05)
    try:
        os.kill(pid, signal.SIGKILL)
    except Exception:
        pass
    for _ in range(20):
        if _gone():
            return True
        time.sleep(0.05)
    return False


def _port_listening(port, *, timeout: float = 0.25, attempts: int = 2) -> bool:
    """Is the ttyd actually accepting connections? `os.kill(pid, 0)` alone lies:
    a ttyd can be a zombie, or its pid recycled, while nothing listens — the proxy
    then serves ttyd's HTML shell (HTTP 200) whose WebSocket can never connect, so
    the terminal sits at 「Reconnecting…」 forever.
    (用户 2026-07-09:子卡卡在 reconnecting、且无法自救。)"""
    import socket
    for attempt in range(max(1, int(attempts))):
        try:
            with socket.create_connection(
                    ("127.0.0.1", int(port)), timeout=max(0.05, float(timeout))):
                return True
        except Exception:
            if attempt + 1 < attempts:
                time.sleep(0.025)
    return False


def _connect_terminal_adapter(entry: dict, *, connect_timeout: float = 10.0,
                              startup_timeout: float = 2.0):
    """Connect to one published ttyd, tolerating only its newborn bind race.

    Adapter publication is durable and intentionally happens immediately after
    ``Popen``. Another work surface can therefore request ``/term/<route>/``
    before ttyd has called ``listen(2)``. A loopback connect fails immediately
    with ECONNREFUSED in that interval; returning that JSON response inside the
    iframe strands an otherwise healthy Card until the user manually retries.

    Retry is bounded by time since spawn and by exact process liveness. Older
    adapters and errors other than connection refusal still fail immediately,
    so this is launch readiness rather than a general masking retry.
    """
    import socket

    port = int((entry or {}).get("port") or 0)
    if not port:
        raise ConnectionRefusedError(errno.ECONNREFUSED,
                                     "terminal adapter has no port")
    try:
        age = max(0.0, time.time() - float(entry.get("spawned_at") or 0))
    except (TypeError, ValueError):
        age = float(startup_timeout)
    retry_budget = max(0.0, float(startup_timeout) - age)
    deadline = time.monotonic() + retry_budget
    while True:
        try:
            return socket.create_connection(
                ("127.0.0.1", port), timeout=max(0.05, float(connect_timeout)))
        except OSError as error:
            refused = error.errno in (errno.ECONNREFUSED, errno.EAGAIN)
            remaining = deadline - time.monotonic()
            if (not refused or remaining <= 0
                    or not _pid_alive(entry.get("pid"))):
                raise
            time.sleep(min(0.025, remaining))


_TERMINAL_REGISTRY_LOCK = threading.RLock()


def _owns_terminal_registry() -> bool:
    lease = _SERVE_OWNER_LEASE
    return bool(
        lease is not None
        and getattr(lease, "owned_by_current_process", lambda: False)()
    )


def _detach_terminal_adapter(entry: dict) -> dict:
    """Converge one runtime projection to holder-only/disconnected.

    The durable adapter ledger keeps the historical adapter identity.  The
    current runtime projection must not retain that identity after its port and
    process are gone: ``adapter_id`` without ``port`` is not a partial adapter,
    it is an invalid state that can poison the registry's atomic SQLite sync.
    """
    adapter_id = entry.get("adapter_id")
    pid = entry.get("pid")
    if adapter_id:
        entry["last_adapter_id"] = adapter_id
    if pid:
        entry["last_adapter_pid"] = pid
    entry["adapter_id"] = None
    entry["pid"] = None
    entry["port"] = None
    entry["interactive"] = False
    entry["adapter_status"] = "disconnected"
    return entry


def _persist_terminal_registry() -> bool:
    """Persist the sole cache owner's derived runtime registry in SQLite."""
    if not _owns_terminal_registry():
        return False
    store = _control_store()
    if store is None:
        return False
    try:
        with _TERMINAL_REGISTRY_LOCK:
            # Compatibility convergence for projections produced before the
            # adapter/holder split was made strict.  Only the unambiguous
            # holder-only state is repaired here; an active or connecting
            # adapter with incomplete identity must still fail loudly.
            for entry in _TERMINALS.values():
                if (entry.get("adapter_id")
                        and not entry.get("pid")
                        and entry.get("port") is None
                        and entry.get("adapter_status") == "disconnected"):
                    _detach_terminal_adapter(entry)
            written = store.sync_terminal_runtime(_TERMINALS)
            for identity, row in written.items():
                if identity in _TERMINALS:
                    _TERMINALS[identity]["runtime_revision"] = int(row["revision"])
                    _TERMINALS[identity]["holder_id"] = row.get("holder_id")
                    _TERMINALS[identity]["holder_namespace"] = (
                        row.get("holder_namespace") or ""
                    )
        return True
    except Exception as error:
        invalid_adapters = [
            {
                "identity": identity,
                "adapter_status": entry.get("adapter_status"),
                "has_pid": entry.get("pid") is not None,
                "has_port": entry.get("port") is not None,
                "holder": entry.get("name"),
            }
            for identity, entry in _TERMINALS.items()
            if isinstance(entry, dict)
            and entry.get("adapter_id")
            and entry.get("port") is None
        ]
        print(
            "[serve] terminal registry persistence failed: "
            f"{error}; invalid_adapters={invalid_adapters}",
            file=sys.stderr,
        )
        return False


def _prepare_terminal_runtime_entry(identity: str, raw: dict) -> dict:
    """Attach durable Card identity before a runtime row may be persisted."""
    ent = dict(raw or {})
    ent.setdefault("route_key", identity)
    if ent.get("holder") == "tmux" or ent.get("holder_kind") == "tmux":
        if not ent.get("holder_namespace"):
            ent["holder_namespace"] = _TMUX_SOCKET
    elif ent.get("holder") == "screen" or ent.get("holder_kind") == "screen":
        ent.setdefault("holder_namespace", "")
    if ent.get("kind") == "chat":
        ent["card_id"] = None
        ent["generation"] = None
        return ent
    store = _control_store()
    if store is None:
        raise RuntimeError("control plane unavailable for terminal reservation")
    if ent.get("kind") == "fork":
        from _fork_sessions import Repository
        row = Repository(store).get(identity)
        if not row or row["card_id"] != ent.get("card_id"):
            raise RuntimeError("unregistered fork terminal")
        return ent
    card_id = (
        ent.get("card_id")
        or store.resolve_card_id(identity)
        or store.resolve_card_id(ent.get("route_key") or "")
    )
    state = store.public_state(str(card_id)) if card_id else None
    if not state:
        raise RuntimeError(f"terminal has no stable Card identity: {identity}")
    card = state["card"]
    ent.update({
        "kind": "card",
        "card_id": card["id"],
        "generation": int(card["generation"]),
        "session_id": card.get("current_session_id"),
        "terminal_id": (
            ent.get("terminal_id")
            or (state.get("terminal") or {}).get("id")
            or "terminal::runtime::" + str(identity)
        ),
        "attempt_id": (
            ent.get("attempt_id") or card.get("current_attempt_id")
        ),
        "agent": ent.get("agent") or card.get("agent") or "claude",
    })
    return ent


def _reserve_terminal_adapter(identity: str, raw: dict, port: int) -> dict:
    """Durably reserve route/port before spawning ttyd.

    If serve exits after ``Popen`` but before publishing the child PID, startup
    can adopt the exact process from this reservation.  The old order spawned
    first and created an unowned ttyd in that crash window.
    """
    previous = dict(_TERMINALS[identity]) if identity in _TERMINALS else None
    reserved = _prepare_terminal_runtime_entry(identity, {
        **(raw or {}),
        "adapter_id": "adapter::" + str(uuid.uuid4()),
        "route_key": str((raw or {}).get("route_key") or identity),
        "pid": None,
        "port": int(port),
        "spawned_at": time.time(),
        "interactive": False,
        "adapter_status": "spawning",
    })
    _TERMINALS[identity] = reserved
    if _persist_terminal_registry():
        return reserved
    if previous is None:
        _TERMINALS.pop(identity, None)
    else:
        _TERMINALS[identity] = previous
    raise RuntimeError("terminal reservation could not be persisted")


def _publish_terminal_adapter(identity: str, reserved: dict,
                              proc: subprocess.Popen) -> dict:
    """Publish a just-spawned child or terminate that exact child on failure."""
    published = {
        **reserved,
        "pid": int(proc.pid),
        "adapter_status": "connecting",
    }
    _TERMINALS[identity] = published
    if _persist_terminal_registry():
        return published
    # This Popen object was created by the current command and has not been
    # exposed to a client, so direct child termination is safe.  General
    # lifecycle stops must go through SQLite authorization instead.
    try:
        proc.terminate()
        proc.wait(timeout=1)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    _TERMINALS[identity] = reserved
    raise RuntimeError("spawned terminal could not be published")


def _discard_terminal_reservation(identity: str, reserved: dict, *,
                                  keep_holder: bool) -> None:
    """Resolve a failed spawn without erasing an existing live Agent holder."""
    current = _TERMINALS.get(identity)
    if current is not reserved and (
            not current
            or current.get("route_key") != reserved.get("route_key")
            or current.get("port") != reserved.get("port")):
        return
    adapter_id = str(reserved.get("adapter_id") or "")
    if adapter_id:
        store = _control_store()
        if store is not None:
            _control_best_effort(
                lambda: store.finish_terminal_adapter(
                    adapter_id, state="failed", reason="spawn failed",
                ),
                context="terminal reservation failure",
            )
    if not keep_holder and reserved.get("holder_id"):
        # Popen may have succeeded far enough for tmux/screen to detach before
        # ttyd publication failed.  Never abandon that durable holder behind a
        # failed adapter reservation; if exact stop cannot be proven, retain
        # the projection so a later lifecycle command can retry safely.
        keep_holder = not _stop_terminal_holder(
            identity, reserved, reason="adapter spawn failed",
        )
    if keep_holder:
        _TERMINALS[identity] = _detach_terminal_adapter(dict(reserved))
    else:
        _TERMINALS.pop(identity, None)
    _persist_terminal_registry()


def _control_terminal_observed(identity: str, ent: dict, *,
                               transport_phase: str,
                               holder_phase: str | None = None,
                               event_id: str | None = None) -> None:
    """Mirror one supervisor observation without deriving card identity in UI.

    The runtime registry and this Card-facing lifecycle observation are both
    SQLite-owned but remain separate axes. Spawn means connecting, the proxied
    WebSocket's first upstream frame means interactive, and explicit
    close/reaping means disconnected/failed.
    """
    store = _control_store()
    if store is None or not isinstance(ent, dict):
        return
    if ent.get("kind") == "fork":
        if holder_phase == "exited":
            _fork_api.observe_exit(identity, ent)
        return

    def observe():
        card_id = (ent.get("card_id") or store.resolve_card_id(identity)
                   or store.resolve_card_id(ent.get("route_key") or ""))
        if not card_id:
            return None
        state = store.public_state(card_id)
        if not state:
            return None
        card = state["card"]
        generation = int(ent.get("generation") or card.get("generation") or 0)
        current_terminal = state.get("terminal") or {}
        terminal_id = (ent.get("terminal_id") or current_terminal.get("id")
                       or "terminal::runtime::" + str(identity))
        ent["terminal_id"] = terminal_id
        ent["card_id"] = card_id
        ent["generation"] = generation
        ent["kind"] = "card"
        ent["session_id"] = card.get("current_session_id")
        ent.setdefault("attempt_id", card.get("current_attempt_id"))
        if holder_phase is None:
            observed_holder = current_terminal.get("holder_phase") or "unknown"
        else:
            observed_holder = holder_phase
        changed = store.upsert_terminal(
            terminal_id=terminal_id, card_id=card_id,
            attempt_id=ent.get("attempt_id") or card.get("current_attempt_id"),
            session_id=card.get("current_session_id"), generation=generation,
            route_key=ent.get("route_key") or identity,
            holder_phase=observed_holder, transport_phase=transport_phase,
            pid=ent.get("pid"), port=ent.get("port"),
            heartbeat_at=_control_plane._now(), event_id=event_id,
        )
        # Terminal transport is not Card attention.  A blank Agent may be
        # interactive before it has a persistent Conversation, but the Card
        # already entered ``needs_user(first_prompt)`` through CardCreated.
        # Keep this observer strictly on the terminal ledger; only the
        # lifecycle reducer may write ``agent_activity``.
        return changed

    _control_best_effort(observe, context="terminal lifecycle observation")


def _control_fail_unbound_attempt(identity: str, ent: dict, *, reason: str) -> None:
    """Make a lost pre-SessionStart launch explicit instead of spinning forever."""
    store = _control_store()
    if store is None or ent.get("kind") == "fork":
        return

    def fail():
        # The legacy create registry is still a durable compatibility inbox
        # while DD-048 rolls through existing installations.  Codex only puts
        # a SID here after SessionStart; Claude pre-mints one, so require its
        # transcript as proof.  Once that proof exists, a dead/missing ttyd is
        # merely a disposable view failure and must never overwrite the
        # successful launch with terminal_holder_exited.
        captured_token = ""
        captured = None
        if _created is not None:
            try:
                for token, value in _created.load(str(CREATED_JSON)).items():
                    if not isinstance(value, dict):
                        continue
                    aliases = {
                        str(token), str(value.get("sid") or ""),
                        str(value.get("card_id") or ""),
                    }
                    if str(identity) in aliases or str(ent.get("route_key") or "") in aliases:
                        captured_token, captured = str(token), value
                        break
            except Exception:
                captured = None
        captured_sid = str((captured or {}).get("sid") or "")
        captured_agent = str((captured or {}).get("agent") or ent.get("agent") or "")
        session_proven = bool(
            captured_sid
            and (
                captured_agent == "codex"
                or _session_jsonl_exists(captured_sid)
            )
        )
        if session_proven:
            try:
                state_card = (
                    (captured or {}).get("card_id")
                    or ent.get("card_id")
                    or store.resolve_card_id(identity)
                )
                store.bind_session(
                    sid=captured_sid,
                    agent=captured_agent or "claude",
                    source="startup",
                    card_id=state_card,
                    launch_token=captured_token or None,
                    event_id=(
                        "compat-captured-session::"
                        + (captured_token or str(state_card))
                        + "::" + captured_sid
                    ),
                )
            except Exception as error:
                # A schema-version mismatch may temporarily prevent the
                # authoritative write.  The captured SID remains durable and
                # startup import will converge it; never replace stronger
                # SessionStart evidence with a false launch failure.
                print(
                    "[serve] deferred captured session bind before terminal "
                    f"failure: {error}",
                    file=sys.stderr,
                )
            return None
        card_id = (ent.get("card_id") or store.resolve_card_id(identity)
                   or store.resolve_card_id(ent.get("route_key") or ""))
        state = store.public_state(card_id) if card_id else None
        if not state or state["card"].get("current_session_id"):
            return None
        attempt = state.get("attempt") or {}
        if attempt.get("phase") in ("ready", "failed", "cancelled") or not attempt.get("id"):
            return None
        return store.advance_attempt(
            attempt["id"], int(attempt["generation"]), "failed",
            error_code="terminal_holder_exited",
            error_detail=reason,
            event_id="terminal-holder-exited::" + attempt["id"],
        )

    _control_best_effort(fail, context="terminal launch failure")


def _observe_terminal_chain(
        ent: dict, *, now: float | None = None, force_holder_probe: bool = False,
        force_adapter_probe: bool = False):
    observed_at = time.time() if now is None else now
    process_alive = _pid_alive((ent or {}).get("pid"))
    fresh = process_alive and (
        observed_at - float((ent or {}).get("spawned_at") or 0)
    ) < _TERM_FRESH_SEC
    # A loopback connect is a useful user-open/startup diagnostic, but it is not
    # stable liveness evidence for a periodic read-model poll.  The old path ran
    # a 50ms connect from every /api/terminals request; once the 90s newborn
    # grace expired, one transient miss demoted a still-live ttyd to
    # HOLDER_ONLY.  The next orphan sweep then killed it, making every workbench
    # tab turn grey on a strict ~90s cadence.  Reapers therefore trust the
    # verified process + holder chain.  Explicit open/startup boundaries may
    # request the slower, retried port diagnosis and rebuild a bad adapter.
    adapter_alive = process_alive
    if force_adapter_probe and process_alive and not fresh:
        adapter_alive = _port_listening((ent or {}).get("port"))
    return _terminal_supervisor.observe(
        ent,
        pid_alive=lambda _pid: adapter_alive,
        holder_alive=lambda value: _holder_session_alive(
            value, force=force_holder_probe),
        expected_holder=_terminal_holder(),
        now=observed_at,
        fresh_sec=_TERM_FRESH_SEC,
    )


def _load_terminals() -> None:
    """Recover the runtime registry from SQLite and verify the real chain."""
    global _TERMINALS
    try:
        store = _control_store()
        if store is None:
            _TERMINALS = {}
            return
        recovered = {}
        process_rows = _process_rows()
        for raw in store.terminal_runtimes():
            identity = str(raw["identity_key"])
            ent = {
                "route_key": raw["route_key"],
                "kind": raw["kind"],
                "adapter_id": raw.get("adapter_id"),
                "terminal_id": raw.get("terminal_id"),
                "card_id": raw.get("card_id"),
                "generation": raw.get("generation"),
                "session_id": raw.get("session_id"),
                "holder": raw.get("holder_kind"),
                "holder_id": raw.get("holder_id"),
                "holder_namespace": (
                    raw.get("holder_namespace")
                    or (_TMUX_SOCKET if raw.get("holder_kind") == "tmux" else "")
                ),
                "name": raw.get("holder_name"),
                "agent": raw.get("agent"),
                "pid": raw.get("pid"),
                "port": raw.get("port"),
                "spawned_at": raw.get("spawned_at") or 0,
                "based": bool(raw.get("based")),
                "happy": bool(raw.get("happy")),
                "new_card": bool(raw.get("new_card")),
                "input_started": bool(raw.get("input_started")),
                "interactive": bool(raw.get("interactive")),
                "adapter_status": raw.get("adapter_status") or "connecting",
                "runtime_revision": int(raw["revision"]),
            }
            adopted_pid = _registered_ttyd_pid(ent, process_rows)
            if adopted_pid is not None:
                ent["pid"] = adopted_pid
            observation = _observe_terminal_chain(
                ent, force_adapter_probe=True)
            if not observation.retains_registry:
                continue
            if observation.status == _terminal_supervisor.HOLDER_ONLY:
                _detach_terminal_adapter(ent)
            recovered[identity] = ent
        _TERMINALS = recovered
        _persist_terminal_registry()
    except Exception:
        _TERMINALS = {}


def _control_reconcile_startup() -> dict:
    store = _control_store()
    if store is None:
        return {"disconnected_terminals": 0, "failed_attempts": 0}
    def routes(predicate):
        values = set()
        for route, ent in _TERMINALS.items():
            if not predicate(ent or {}):
                continue
            values.add(str(route))
            if (ent or {}).get("route_key"):
                values.add(str(ent["route_key"]))
        return values

    adapters = routes(lambda ent: _pid_alive(ent.get("pid")))
    holders = routes(_holder_session_alive)
    reconciled = _control_best_effort(
        lambda: store.reconcile_runtime(adapters, live_holder_route_keys=holders),
        context="startup runtime reconciliation",
    ) or {"disconnected_terminals": 0, "failed_attempts": 0}
    agent = _control_reconcile_agent_runtimes(force_holder_probe=True)
    reconciled.update({
        "agent_runtimes_observed": int(agent.get("observed") or 0),
        "agent_runtimes_exited": int(agent.get("exited") or 0),
    })
    return reconciled


def _agent_driver_process_starts() -> dict[int, str] | None:
    """Read one exact PID/start-time snapshot; ``None`` means inconclusive."""
    try:
        proc = subprocess.run(
            ["ps", "-axo", "pid=,lstart="],
            capture_output=True, text=True, timeout=4,
        )
        if proc.returncode != 0:
            return None
        rows: dict[int, str] = {}
        for raw in (proc.stdout or "").splitlines():
            fields = raw.strip().split()
            if len(fields) < 6:
                continue
            try:
                rows[int(fields[0])] = " ".join(fields[1:6])
            except ValueError:
                continue
        return rows
    except Exception:
        return None


def _control_reconcile_agent_runtimes(*, force_holder_probe: bool = False) -> dict:
    """Submit ``DriverExited`` only from exact process and holder evidence."""
    store = _control_store()
    if store is None:
        return {"observed": 0, "exited": 0}
    processes = _agent_driver_process_starts()
    if processes is None:
        return {"observed": 0, "exited": 0}
    try:
        live_holders = {
            str(holder.get("id") or "")
            for holder in store.terminal_holders(states=("active",))
            if (
                holder.get("id")
                and (
                    str(holder.get("holder_kind") or "") != "tmux"
                    or str(holder.get("holder_namespace") or "")
                    == _TMUX_SOCKET
                )
                and _holder_session_alive({
                "holder": holder.get("holder_kind"),
                "holder_namespace": holder.get("holder_namespace") or "",
                "name": holder.get("holder_name"),
                }, force=force_holder_probe)
            )
        }
        runtimes = store.agent_runtimes(live_only=True)
        live_runtime_ids = {
            str(runtime["id"])
            for runtime in runtimes
            if (
                str(runtime.get("holder_id") or "") in live_holders
                and processes.get(int(runtime["driver_pid"]))
                == str(runtime.get("driver_started_at") or "")
            )
        }
        return store.reconcile_agent_runtimes(live_runtime_ids)
    except Exception as error:
        print(f"[serve] Agent Runtime reconciliation failed: {error}", file=sys.stderr)
        return {"observed": 0, "exited": 0}


_TMUX_SESS_CACHE = [0.0, frozenset()]   # (ts, names)
_TMUX_SESS_TTL = 2.0


def _tmux_sessions(*, force: bool = False) -> frozenset:
    """All live tmux session names, in ONE `list-sessions` (memoized ~2s).
    Was one `has-session` fork PER registry entry — /api/terminals is called by
    every view on every poll, so 8 entries meant 8 forks each time (~0.5s).
    (用户 2026-07-09:页面/终端被拖死。)"""
    now = time.time()
    if not force and now - _TMUX_SESS_CACHE[0] < _TMUX_SESS_TTL:
        return _TMUX_SESS_CACHE[1]
    names: frozenset = frozenset()
    tmux = shutil.which("tmux")
    if tmux:
        try:
            r = subprocess.run([tmux, "-L", _TMUX_SOCKET, "list-sessions",
                                "-F", "#{session_name}"],
                               capture_output=True, text=True, timeout=5)
            if r.returncode == 0:
                names = frozenset(x.strip() for x in r.stdout.splitlines() if x.strip())
        except Exception:
            names = frozenset()
    _TMUX_SESS_CACHE[0], _TMUX_SESS_CACHE[1] = now, names
    return names


def _holder_session_alive(ent: dict, *, force: bool = False) -> bool:
    """Is the tmux/screen holder session INSIDE a ttyd still present? A ttyd whose
    holder died (claude exited / the whole tmux server crashed / OOM) keeps
    running but its `tmux attach` target is gone, so it serves a BLANK terminal —
    the #1 cause of '终端打不开'. Reuse must verify the WHOLE chain, not just that
    the ttyd pid is alive. No-holder entries (direct resume) have nothing to
    check → True."""
    h = (ent or {}).get("holder")
    name = (ent or {}).get("name") or ""
    if h == "tmux":
        if not name:
            return False
        return name in _tmux_sessions(force=force)
    if h == "screen":
        try:
            return subprocess.run(["screen", "-S", name, "-X", "select", "."],
                                  capture_output=True, timeout=5).returncode == 0
        except Exception:
            return False
    return True   # no holder → ttyd-alive is the best signal we have


def _process_rows() -> dict[int, tuple[int, tuple[str, ...]]]:
    """Small cross-platform process snapshot for one-shot input readiness.

    Linux testboxes do not necessarily ship ``ps``; macOS has no procfs. Keep
    both readers here so `/api/send` can reject input while the tmux holder
    still contains only its launch shell.
    """
    rows: dict[int, tuple[int, tuple[str, ...]]] = {}
    proc = Path("/proc")
    if proc.is_dir():
        for item in proc.iterdir():
            if not item.name.isdigit():
                continue
            try:
                raw = (item / "cmdline").read_bytes().split(b"\0")
                argv = tuple(
                    value.decode(errors="replace") for value in raw if value
                )
                tail = (item / "stat").read_text().split(") ", 1)[1].split()
                rows[int(item.name)] = (int(tail[1]), argv)
            except (OSError, ValueError, IndexError):
                continue
        return rows
    try:
        result = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,command="],
            capture_output=True, text=True, timeout=3,
        )
        for line in result.stdout.splitlines():
            parts = line.strip().split(None, 2)
            if len(parts) != 3:
                continue
            try:
                argv = tuple(shlex.split(parts[2]))
            except ValueError:
                # One malformed/unmatched command line must not discard the
                # rest of the process snapshot. The fallback still preserves
                # argv[0], which is sufficient for native Agent launchers.
                argv = tuple(parts[2].split())
            try:
                rows[int(parts[0])] = (int(parts[1]), argv)
            except ValueError:
                continue
    except (OSError, subprocess.SubprocessError):
        pass
    return rows


def _ttyd_process_identity(argv: tuple[str, ...]) -> tuple[str, int] | None:
    """Return the exact Stray route/port owned by one ttyd argv."""
    if not argv or os.path.basename(argv[0]).lower() not in ("ttyd", "ttyd.exe"):
        return None

    def option_value(name: str) -> str | None:
        try:
            index = argv.index(name)
        except ValueError:
            return None
        return argv[index + 1] if index + 1 < len(argv) else None

    base = option_value("-b")
    port = option_value("-p")
    if not base or not base.startswith("/term/") or not port:
        return None
    route = base.removeprefix("/term/")
    try:
        return (route, int(port)) if route else None
    except ValueError:
        return None


def _ttyd_process_matches(entry: dict, rows=None) -> bool:
    """Prove that a PID still owns the exact Stray route and port."""
    try:
        pid = int(entry.get("pid"))
        port = int(entry.get("port"))
    except (TypeError, ValueError):
        return False
    route = str(entry.get("route_key") or "")
    if not route:
        return False
    row = (rows or _process_rows()).get(pid)
    if not row:
        return False
    return _ttyd_process_identity(row[1]) == (route, port)


def _registered_ttyd_pid(entry: dict, rows=None) -> int | None:
    """Recover the unique live ttyd named by a durable route/port reservation."""
    snapshot = rows or _process_rows()
    try:
        route = str(entry.get("route_key") or "")
        port = int(entry.get("port"))
    except (TypeError, ValueError):
        return None
    if not route:
        return None
    matches = [
        pid for pid, (_ppid, argv) in snapshot.items()
        if _ttyd_process_identity(argv) == (route, port) and _pid_alive(pid)
    ]
    return matches[0] if len(matches) == 1 else None


def _stop_terminal_adapter(identity: str, entry: dict, *,
                           reason: str = "terminal lifecycle") -> bool:
    """Stop one ttyd only after revalidating every destructive authority."""
    if not entry or not entry.get("pid"):
        return True
    if not _owns_terminal_registry():
        print(f"[serve] refused terminal stop without owner lease: {identity}",
              file=sys.stderr)
        return False
    try:
        pid = int(entry.get("pid"))
        port = int(entry.get("port"))
        route = str(entry.get("route_key") or identity)
    except (TypeError, ValueError):
        print(f"[serve] refused terminal stop with incomplete identity: {identity}",
              file=sys.stderr)
        return False
    store = _control_store()
    if store is None:
        return False
    adapter_id = str(entry.get("adapter_id") or "")
    if adapter_id:
        allowed, detail = store.authorize_terminal_adapter_stop(
            adapter_id, route_key=route, pid=pid, port=port,
        )
    else:
        # Schema-v5 compatibility while a production serve is rolling over.
        try:
            revision = int(entry.get("runtime_revision"))
        except (TypeError, ValueError):
            print(
                f"[serve] refused legacy terminal stop without revision: {identity}",
                file=sys.stderr,
            )
            return False
        allowed, detail = store.authorize_terminal_stop(
            identity, revision=revision, route_key=route, pid=pid, port=port,
        )
    if not allowed:
        print(f"[serve] refused stale terminal stop ({detail}): {identity}",
              file=sys.stderr)
        return False
    # A process that has already exited satisfies the stop command.  Requiring
    # its argv to remain observable turns the normal "ttyd died, holder lives"
    # recovery path into a false stale-identity conflict.  PID reuse remains
    # protected below: a live replacement must still match route and port.
    if not _pid_alive(pid):
        stopped = True
    elif not _ttyd_process_matches(entry):
        print(f"[serve] refused terminal stop after PID/route mismatch: {identity}",
              file=sys.stderr)
        return False
    else:
        stopped = _kill_pid_verified(pid)
    if not stopped:
        print(f"[serve] terminal stop did not terminate pid={pid}: {reason}",
              file=sys.stderr)
        return False
    if adapter_id:
        store.finish_terminal_adapter(
            adapter_id, state="stopped", reason=reason,
        )
        entry["last_adapter_id"] = adapter_id
        entry["adapter_id"] = None
    return stopped


def _stop_terminal_holder(identity: str, entry: dict, *,
                          reason: str = "terminal holder close") -> bool:
    """Stop the exact recorded holder after durable identity revalidation."""
    holder_kind = str(entry.get("holder") or "")
    holder_id = str(entry.get("holder_id") or "")
    holder_namespace = str(entry.get("holder_namespace") or "")
    holder_name = str(entry.get("name") or "")
    if not holder_kind or not holder_name:
        return True
    if not holder_id:
        print(f"[serve] refused holder stop without durable id: {identity}",
              file=sys.stderr)
        return False
    if not _owns_terminal_registry():
        return False
    store = _control_store()
    if store is None:
        return False
    allowed, detail = store.authorize_terminal_holder_stop(
        holder_id,
        holder_kind=holder_kind,
        holder_namespace=holder_namespace,
        holder_name=holder_name,
    )
    if not allowed:
        print(f"[serve] refused stale holder stop ({detail}): {identity}",
              file=sys.stderr)
        return False
    if holder_kind == "tmux":
        if holder_namespace != _TMUX_SOCKET:
            print(
                f"[serve] refused foreign tmux namespace: {holder_namespace}",
                file=sys.stderr,
            )
            return False
        tmux = shutil.which("tmux")
        if not tmux:
            return False
        if holder_name not in _tmux_sessions(force=True):
            stopped = True
        else:
            result = subprocess.run(
                [tmux, "-L", holder_namespace, "kill-session", "-t", holder_name],
                capture_output=True, timeout=5,
            )
            stopped = result.returncode == 0
    elif holder_kind == "screen":
        screen = shutil.which("screen")
        if not screen:
            return False
        result = subprocess.run(
            [screen, "-S", holder_name, "-X", "quit"],
            capture_output=True, timeout=5,
        )
        # screen returns non-zero when the exact session is already absent.
        stopped = result.returncode == 0 or not _holder_session_alive(
            entry, force=True,
        )
    else:
        print(f"[serve] refused unknown holder stop: {holder_kind}",
              file=sys.stderr)
        return False
    if not stopped:
        print(f"[serve] holder stop failed ({reason}): {identity}",
              file=sys.stderr)
        return False
    # The exact holder disappearing is the destructive boundary for its Agent
    # driver, not merely a terminal-ledger detail.  Retire the DD-059 Runtime
    # synchronously before a caller can start a replacement holder.  Leaving
    # this to the 90-second reaper lets the replacement SessionStart race the
    # stale live Runtime and be rejected as a second Driver.
    try:
        store.record_driver_exit(holder_id, reason=reason)
    except Exception as error:
        # The real holder is already gone, but retaining its active ledger row
        # makes the failed convergence retryable.  Do not publish a replacement
        # while SQLite still says the previous Driver is live.
        print(
            f"[serve] holder Runtime stop failed ({reason}): {identity}: {error}",
            file=sys.stderr,
        )
        return False
    if not store.finish_terminal_holder(
            holder_id, state="stopped", reason=reason):
        print(f"[serve] holder stop state changed: {identity}", file=sys.stderr)
        return False
    return stopped


def _close_terminal_runtime(identity: str, *, kill_holder: bool = False,
                            reason: str = "terminal view close") -> bool:
    """Close one exact runtime projection under the serve-owner lease.

    Closing a view normally preserves its holder. Lifecycle hibernation and
    deletion pass ``kill_holder=True`` because they are authoritative runtime
    commands rather than tab presentation changes.
    """
    with _TERMINAL_REGISTRY_LOCK:
        ent = _TERMINALS.get(identity)
        if not ent:
            return True
        if ent.get("pid"):
            try:
                if not _stop_terminal_adapter(identity, ent, reason=reason):
                    return False
            except Exception:
                return False
        if kill_holder and ent.get("holder"):
            if not _stop_terminal_holder(identity, ent, reason=reason):
                return False
        if kill_holder:
            _TERMINALS.pop(identity, None)
        else:
            _detach_terminal_adapter(ent)
        _control_terminal_observed(
            identity, ent, transport_phase="disconnected",
            holder_phase="exited" if kill_holder else "alive",
            event_id=("terminal-closed::"
                      + str(ent.get("terminal_id") or identity)
                      + "::" + str(time.time_ns())),
        )
        _persist_terminal_registry()
        return True


def _stop_card_runtimes(card_id: str, *,
                        close_current=None,
                        reason: str = "card runtime hibernation") \
        -> tuple[bool, list[str]]:
    """Converge every exact ttyd/holder ledger owned by one Card to stopped.

    SQLite ownership is the only command authority. Process scans and cwd
    matches remain diagnostic and are intentionally excluded from this path.
    """
    store = _control_store()
    if store is None:
        return False, []
    try:
        state = store.card(card_id)
        if not state:
            return False, []
        owned_routes = {
            str(row.get("sid") or "")
            for row in state.get("sessions") or [] if row.get("sid")
        }
        owned_routes.update(
            str(row.get("token") or "")
            for row in state.get("attempts") or [] if row.get("token")
        )
    except Exception:
        return False, []
    closer = close_current or (
        lambda identity, kill_holder=False: _close_terminal_runtime(
            identity, kill_holder=kill_holder, reason=reason,
        )
    )
    with _TERMINAL_REGISTRY_LOCK:
        identities = [
            str(identity)
            for identity, ent in list(_TERMINALS.items())
            if (
                str((ent or {}).get("card_id") or "") == card_id
                or str(identity) in owned_routes
                or str((ent or {}).get("route_key") or "") in owned_routes
            )
        ]
        for identity in identities:
            if not closer(identity, kill_holder=True):
                return False, identities
        try:
            holders = store.terminal_holders(
                card_id=card_id, states=("reserved", "active"),
            )
            adapters = [
                row for row in store.terminal_adapters(
                    states=("reserved", "active", "retiring"),
                )
                if str(row.get("card_id") or "") == card_id
            ]
        except Exception:
            return False, identities
        for holder in holders:
            route = str(
                holder.get("identity_key") or holder.get("route_key") or ""
            )
            entry = {
                "holder_id": holder.get("id"),
                "holder": holder.get("holder_kind"),
                "holder_namespace": holder.get("holder_namespace") or "",
                "name": holder.get("holder_name"),
                "route_key": holder.get("route_key"),
            }
            if not _stop_terminal_holder(route, entry, reason=reason):
                return False, identities
            if route and route not in identities:
                identities.append(route)
        for adapter in adapters:
            adapter_id = str(adapter.get("id") or "")
            route = str(
                adapter.get("identity_key") or adapter.get("route_key") or ""
            )
            if adapter.get("pid") is None:
                if adapter_id and not store.finish_terminal_adapter(
                        adapter_id, state="failed",
                        reason=("card deleted before adapter publication"
                                if reason == "card deletion" else
                                f"{reason}: adapter was never published")):
                    return False, identities
                continue
            entry = {
                "adapter_id": adapter_id,
                "route_key": adapter.get("route_key"),
                "pid": adapter.get("pid"),
                "port": adapter.get("port"),
            }
            if not _stop_terminal_adapter(route, entry, reason=reason):
                return False, identities
            if route and route not in identities:
                identities.append(route)
        from _fork_sessions import Repository, user_ended
        forks = Repository(store)
        with store.connection() as con:
            ids = [r[0] for r in con.execute("SELECT id FROM fork_sessions WHERE card_id=?", (card_id,))]
        for fid in ids:
            row = forks.get(fid)
            if user_ended(row):
                continue  # Card cleanup must not redisplay a user-dismissed fork.
            forks.update(fid, ended=1, phase="ended", reason="所属卡片已停止")
        return True, identities


def _converge_hibernated_card_runtimes() -> dict:
    """Replay durable runtime intent after a serve restart.

    Only schema-v8's explicit ``runtime_policy`` is command authority. Older
    AI-derived completed states migrated with policy=active and are therefore
    never killed by this reconciliation.
    """
    store = _control_store()
    result = {"cards": 0, "stopped": 0, "failed": []}
    if store is None:
        return result
    for card in store.cards(include_deleted=True):
        if card.get("runtime_policy") != "hibernated":
            continue
        result["cards"] += 1
        ok, identities = _stop_card_runtimes(
            card["id"], reason="startup hibernation convergence",
        )
        if ok:
            result["stopped"] += len(identities)
        else:
            result["failed"].append(card["id"])
    return result


def _reap_card_cleanup_jobs() -> dict:
    """Retry exact runtime cleanup after Card tombstones are already visible."""
    store = _control_store()
    result = {"jobs": 0, "completed": 0, "failed": []}
    if store is None:
        return result
    try:
        jobs = store.cleanup_jobs(states=("pending", "failed"), limit=50)
    except Exception:
        return result
    for job in jobs:
        card_id = str(job.get("card_id") or "")
        if not card_id:
            continue
        result["jobs"] += 1
        try:
            ok, identities = _stop_card_runtimes(
                card_id, reason="card deletion cleanup retry",
            )
            store.record_cleanup_result(
                card_id, ok=ok,
                error=(None if ok else
                       "exact runtime cleanup rejected: " + ",".join(identities)),
            )
        except Exception as error:
            ok = False
            try:
                store.record_cleanup_result(card_id, ok=False, error=str(error))
            except Exception:
                pass
        if ok:
            result["completed"] += 1
        else:
            result["failed"].append(card_id)
    return result


def _finish_absent_terminal_holder(identity: str, entry: dict, *,
                                   reason: str) -> bool:
    """Finish one ledger instance only after its exact holder is still absent.

    Recovery and the periodic reaper already observed a missing holder, but a
    cached observation is not authority for a destructive command.  Probe the
    exact namespace/name again and never kill a holder that appeared in the
    meantime.  Once absence is proven, terminalizing the old ledger row lets a
    same-name replacement acquire a new instance id.
    """
    holder_kind = str(entry.get("holder") or entry.get("holder_kind") or "")
    holder_id = str(entry.get("holder_id") or "")
    holder_namespace = str(entry.get("holder_namespace") or "")
    holder_name = str(entry.get("name") or entry.get("holder_name") or "")
    if not holder_kind or not holder_name:
        return True
    if not holder_id or not _owns_terminal_registry():
        return False
    if holder_kind == "tmux" and holder_namespace != _TMUX_SOCKET:
        return False
    store = _control_store()
    if store is None:
        return False
    allowed, detail = store.authorize_terminal_holder_stop(
        holder_id,
        holder_kind=holder_kind,
        holder_namespace=holder_namespace,
        holder_name=holder_name,
    )
    if not allowed:
        print(f"[serve] refused absent holder finish ({detail}): {identity}",
              file=sys.stderr)
        return False
    if _holder_session_alive(entry, force=True):
        print(f"[serve] holder reappeared before finish: {identity}",
              file=sys.stderr)
        return False
    try:
        store.record_driver_exit(holder_id, reason=reason)
    except Exception as error:
        print(
            f"[serve] absent holder Runtime stop failed ({reason}): "
            f"{identity}: {error}",
            file=sys.stderr,
        )
        return False
    return store.finish_terminal_holder(
        holder_id, state="failed", reason=reason,
    )


def _argv_is_agent(argv: tuple[str, ...], expected: str = "") -> bool:
    if not argv:
        return False
    executable = os.path.basename(argv[0]).lower()
    values = tuple(str(value).lower() for value in argv)
    codex = (
        executable == "codex"
        or (
            executable in ("node", "node.exe")
            and any(
                os.path.basename(value) in ("codex", "codex.exe")
                or "/@openai/codex/" in value
                for value in values[1:]
            )
        )
    )
    claude = (
        executable in ("claude", "claude.exe", "happy", "happy.exe")
        or (
            executable in ("node", "node.exe")
            and any(
                os.path.basename(value) in ("claude", "claude.exe", "happy", "happy.exe")
                or "/@anthropic-ai/claude-code/" in value
                for value in values[1:]
            )
        )
    )
    if expected == "codex":
        return codex
    if expected == "claude":
        return claude
    return codex or claude


def _holder_agent_input_ready(ent: dict, *, now: float | None = None,
                              rows: dict | None = None,
                              pane_pid: int | None = None,
                              captured_pane: str | None = None,
                              require_prompt: bool = False) -> bool:
    """The holder exists only after tmux starts; that is earlier than the TUI.

    Sending keys during this gap returns success but feeds the launch shell or
    splash screen, silently losing a new card's first prompt. Require a real
    Agent descendant and a short bounded startup age before accepting input.
    """
    if (ent or {}).get("holder") != "tmux":
        return False
    name = str((ent or {}).get("name") or "")
    tmux = shutil.which("tmux")
    if not name or not tmux:
        return False
    if pane_pid is None:
        try:
            result = subprocess.run(
                [tmux, "-L", _TMUX_SOCKET, "display-message", "-p", "-t", name,
                 "#{pane_pid}"],
                capture_output=True, text=True, timeout=3,
            )
            if result.returncode != 0:
                return False
            pane_pid = int(result.stdout.strip())
        except (OSError, ValueError, subprocess.SubprocessError):
            return False
    process_rows = _process_rows() if rows is None else rows
    descendants = {int(pane_pid)}
    changed = True
    while changed:
        changed = False
        for pid, (parent, _argv) in process_rows.items():
            if parent in descendants and pid not in descendants:
                descendants.add(pid)
                changed = True
    expected = str((ent or {}).get("agent") or "")
    agent_found = any(
        _argv_is_agent(process_rows[pid][1], expected)
        for pid in descendants if pid in process_rows
    )
    age = (time.time() if now is None else now) - float(
        (ent or {}).get("spawned_at") or 0
    )
    if not agent_found or age < 1.0:
        return False
    if (not require_prompt
            and (not (ent or {}).get("new_card")
                 or (ent or {}).get("input_started"))):
        return True
    # A process can exist while the full-screen TUI is still painting its
    # splash. For the first input on a new card, require the actual prompt
    # glyph. Both supported adapters expose one of these markers.
    if captured_pane is None:
        try:
            capture = subprocess.run(
                [tmux, "-L", _TMUX_SOCKET, "capture-pane", "-p", "-t", name],
                capture_output=True, text=True, timeout=3,
            )
            if capture.returncode != 0:
                return False
            captured_pane = capture.stdout
        except (OSError, subprocess.SubprocessError):
            return False
    visible = captured_pane or ""
    if require_prompt:
        visible = "\n".join(visible.rstrip().splitlines()[-8:])
    return bool(re.search(r"(?m)^[ \t]*[›❯][ \t]+", visible))


def _refresh_tmux_terminal(ent: dict) -> int:
    """Force the ttyd-owned tmux client to replay its current screen.

    ttyd shares one PTY among all browser WebSockets. A later WebSocket receives
    only future PTY bytes, not the already-painted alternate screen, so a newly
    opened Opt-1 can remain black until Codex happens to redraw. tmux still owns
    the complete screen; ``refresh-client -R`` asks it to serialize that screen
    back through ttyd without spawning/resuming anything.

    Return the number of clients refreshed so the behavior is unit-testable.
    """
    if (ent or {}).get("holder") != "tmux":
        return 0
    name = (ent or {}).get("name") or ""
    tmux = shutil.which("tmux")
    if not name or not tmux:
        return 0
    # Existing tmux servers do not re-read the generated config. Enforce the
    # layout option before repainting so a narrower Opt-1 client can immediately
    # become the authoritative terminal width.
    _ensure_tmux_window_size()
    try:
        found = subprocess.run(
            [tmux, "-L", _TMUX_SOCKET, "list-clients", "-t", name,
             "-F", "#{client_tty}"],
            capture_output=True, text=True, timeout=3,
        )
    except Exception:
        return 0
    if found.returncode != 0:
        return 0
    count = 0
    for tty in dict.fromkeys(line.strip() for line in found.stdout.splitlines() if line.strip()):
        try:
            refreshed = subprocess.run(
                [tmux, "-L", _TMUX_SOCKET, "refresh-client", "-R", "-t", tty],
                capture_output=True, timeout=3,
            )
            count += int(refreshed.returncode == 0)
        except Exception:
            pass
    return count


def _schedule_terminal_repaint(ent: dict) -> None:
    """Repaint after a proxied ttyd WebSocket has completed its handshake."""
    if (ent or {}).get("holder") != "tmux":
        return
    snapshot = dict(ent)

    def repaint() -> None:
        # The proxy cannot hand control back until the raw pump ends, so it
        # cannot synchronously parse the upstream 101 boundary. The earliest
        # repaint may race just ahead of ttyd registering the new browser and be
        # lost to that browser. Repaint at three bounded points spanning the
        # handshake; this only serializes tmux's existing screen and never sends
        # input or restarts the holder.
        for delay in (0.15, 0.45, 0.9):
            time.sleep(delay)
            _refresh_tmux_terminal(snapshot)

    threading.Thread(target=repaint, daemon=True,
                     name="ccw-terminal-repaint").start()


def _forward_terminal_ws_chunk(data: bytes, *, from_upstream: bool,
                               client, upstream, interactive_marked: bool,
                               on_first_upstream) -> bool:
    """Forward transport bytes before recording any control-plane observation.

    The upstream's first bytes are ttyd's HTTP 101 response. A schema mismatch,
    locked SQLite file, or stale runtime observation must never suppress that
    handshake and turn every terminal into an unexplained black screen.
    """
    (client if from_upstream else upstream).sendall(data)
    if from_upstream and not interactive_marked:
        try:
            on_first_upstream()
        except Exception as error:
            print(f"[serve] terminal observation after WS handshake failed: {error}",
                  file=sys.stderr)
        return True
    return interactive_marked


def _classify_terminals(terminals: dict, pid_alive, holder_alive,
                       now=None, fresh_sec: float = None, expected_holder=None):
    """Pure split of the terminal registry into (keep, reap). An entry is reaped
    when its ttyd is dead OR its ttyd is alive but the holder session is gone (a
    blank terminal that only leaks a port).

    NEWBORN GRACE (用户 2026-07-09:新建卡片后终端只剩 [exited]):**ttyd only runs its
    command when a client connects.** So a just-spawned terminal has NO holder session
    yet — `holder_alive` is necessarily False until the browser attaches. Without a
    grace window the reaper (which /api/terminals triggers on EVERY poll, and three
    surfaces poll it) kills the brand-new ttyd within milliseconds. Entries younger
    than `fresh_sec` are therefore never reaped for a missing holder.

    Pure → unit-testable without real processes."""
    if now is None:
        now = time.time()
    if fresh_sec is None:
        fresh_sec = _TERM_FRESH_SEC
    keep, reap = {}, {}
    for sid, ent in terminals.items():
        observation = _terminal_supervisor.observe(
            ent, pid_alive=pid_alive, holder_alive=holder_alive,
            expected_holder=expected_holder if expected_holder is not None else ent.get("holder"),
            now=now, fresh_sec=fresh_sec,
        )
        if observation.retains_registry:
            keep[sid] = ent
        else:
            reap[sid] = (observation.status, ent)
    return keep, reap


def _terminal_visible(ent: dict, *, holder: str, pid_alive, holder_alive,
                      now=None, fresh_sec: float = None) -> bool:
    """Whether a registry entry belongs in the shared work-surface tab set.

    A newborn ttyd is published immediately, before it has accepted the first
    browser connection and therefore before its tmux holder exists.  Hiding it
    during that short interval makes every cockpit reconcile delete the iframe
    that was just created (the visible "spinner, then nothing" failure).
    """
    if now is None:
        now = time.time()
    if fresh_sec is None:
        fresh_sec = _TERM_FRESH_SEC
    if not ent or not pid_alive(ent.get("pid")):
        return False
    if ent.get("holder") != holder or not ent.get("based"):
        return False
    fresh = (now - float(ent.get("spawned_at") or 0)) < fresh_sec
    # Visibility is a read model, not a destructive health command.  A live
    # adapter process with a live holder remains visible even if an instantaneous
    # TCP probe would have missed under load.  Explicit OpenTerminal performs
    # the retried adapter probe and reattaches when the transport is genuinely
    # unavailable.
    return fresh or holder_alive(ent)


def _reap_dead_terminals() -> int:
    """Sweep the registry: drop entries whose ttyd died, and KILL ttyds whose
    holder died (they can only paint a blank screen + hold a port). Lets the next
    open respawn a clean terminal. Returns how many were reaped. Cheap + safe to
    call periodically. (用户 2026-06-18: serve 没事但 tmux/webterminal 挂了。)"""
    global _TERMINALS
    keep, reap = {}, {}
    changed = False
    for sid, raw in list(_TERMINALS.items()):
        ent = dict(raw)
        observation = _observe_terminal_chain(ent)
        if observation.holder_alive and not ent.get("holder_observed_alive"):
            ent["holder_observed_alive"] = True
            changed = True
        if observation.status in (
                _terminal_supervisor.HEALTHY, _terminal_supervisor.NEWBORN):
            keep[sid] = ent
            continue
        if observation.status == _terminal_supervisor.HOLDER_ONLY:
            if ent.get("adapter_status") != "disconnected":
                last_pid = ent.get("pid")
                if observation.needs_adapter_stop:
                    try:
                        stopped = _stop_terminal_adapter(
                            sid, ent, reason="holder-only adapter replacement")
                    except Exception:
                        stopped = False
                    if not stopped:
                        keep[sid] = ent
                        continue
                _detach_terminal_adapter(ent)
                _control_terminal_observed(
                    sid, ent, transport_phase="disconnected", holder_phase="alive",
                    event_id="terminal-adapter-lost::"
                    + str(ent.get("terminal_id") or sid) + "::" + str(last_pid or ""),
                )
                changed = True
            keep[sid] = ent
            continue
        reap[sid] = (observation.status, ent)

    if not reap and not changed:
        return 0
    removed = 0
    for sid, (reason, ent) in reap.items():
        if _pid_alive(ent.get("pid")):
            try:
                stopped = _stop_terminal_adapter(
                    sid, ent, reason="dead terminal reaper")
            except Exception:
                stopped = False
            if not stopped:
                keep[sid] = ent
                continue
        if (ent.get("holder_id") and ent.get("holder")
                and not _finish_absent_terminal_holder(
                    sid, ent, reason="holder absent during terminal reap")):
            _detach_terminal_adapter(ent)
            keep[sid] = ent
            changed = True
            continue
        _control_terminal_observed(
            sid, ent,
            transport_phase="failed",
            holder_phase="exited",
            event_id="terminal-reaped::" + str(ent.get("terminal_id") or sid)
            + "::" + reason + "::" + str(ent.get("pid") or ""),
        )
        _control_fail_unbound_attempt(sid, ent, reason=reason)
        removed += 1
    _TERMINALS = keep
    _persist_terminal_registry()
    return removed


_JSONL_PATH_CACHE: dict = {}


def _session_resume_target(sid: str) -> dict | None:
    """Return the physical transcript identity used to resume ``sid``.

    DD-048 keeps the public route on the Card's newest logical Session alias.
    Codex may nevertheless continue writing an older rollout file.  Existence
    checks were already able to borrow that sibling file, but terminal launch
    still executed ``codex resume <logical-alias>`` and exited immediately.
    Keep those identities separate: callers route by ``sid`` and resume the
    returned physical ``sid``/agent/path.
    """
    candidates: list[dict] = []
    extracted = {}
    try:
        extracted = json.loads(
            (CACHE_DIR / "sessions" / f"{sid}.json").read_text()
        )
    except Exception:
        extracted = {}
    candidates.append({
        "sid": sid,
        "agent": str(extracted.get("agent") or ""),
        "transcript_path": str(extracted.get("source_file") or ""),
    })
    try:
        store = _control_store()
        stored = store.session_transcript_candidates(sid) if store else []
        for candidate in stored:
            if str(candidate.get("sid") or "") == sid:
                candidates[0]["agent"] = (
                    candidates[0].get("agent") or candidate.get("agent") or ""
                )
                candidates[0]["transcript_path"] = (
                    candidates[0].get("transcript_path")
                    or candidate.get("transcript_path") or ""
                )
            else:
                candidates.append(candidate)
    except Exception:
        pass
    try:
        doc = _created.load(str(CREATED_JSON)) if _created is not None else {}
        created_agent = next((
            str(entry.get("agent") or "") for entry in doc.values()
            if isinstance(entry, dict) and entry.get("sid") == sid
        ), "")
        if created_agent and not candidates[0].get("agent"):
            candidates[0]["agent"] = created_agent
    except Exception:
        pass

    seen = set()
    for candidate in candidates:
        candidate_sid = str(candidate.get("sid") or "")
        if not candidate_sid or candidate_sid in seen:
            continue
        seen.add(candidate_sid)
        agent_name = str(candidate.get("agent") or "")
        path = str(candidate.get("transcript_path") or "")
        if not path or not os.path.isfile(path):
            try:
                hits = list(PROJECTS_DIR.glob(f"*/{candidate_sid}.jsonl"))
                path = str(hits[0]) if hits else ""
                if path and not agent_name:
                    agent_name = "claude"
            except Exception:
                path = ""
        if not path or not os.path.isfile(path):
            agent_names = [agent_name] if agent_name else ["codex", "claude"]
            for name in agent_names:
                try:
                    found = _agent.agent_for_identity(
                        name
                    ).transcript.find_session(candidate_sid)
                    path = str(found) if found else ""
                except Exception:
                    path = ""
                if path and os.path.isfile(path):
                    agent_name = name
                    break
        if path and os.path.isfile(path):
            return {
                "sid": candidate_sid,
                "agent": agent_name or "claude",
                "path": path,
            }
    return None


def _session_jsonl_path(sid: str):
    """Resolve a Session transcript, including stable-Card SID rollover."""
    cached = _JSONL_PATH_CACHE.get(sid)
    if cached and os.path.isfile(cached):
        return cached
    _JSONL_PATH_CACHE.pop(sid, None)
    target = _session_resume_target(sid)
    path = str((target or {}).get("path") or "")
    # Never cache a miss: a blank Card can acquire its first rollout
    # immediately after this read.
    if path:
        _JSONL_PATH_CACHE[sid] = path
    return path or None


def _last_turn_epoch(jp: str) -> float:
    """Epoch of the last REAL Claude/Codex main-conversation turn.

    Claude stores top-level ``user``/``assistant`` rows; Codex stores
    ``response_item`` rows whose payload is a message with that role. Ignore
    sub-agent/meta/telemetry rows in both formats. The file mtime
    is the WRONG signal for "the AI is working": Claude Code also bumps the jsonl for
    `ai-title` (background title gen), `file-history-snapshot`, `attachment`, and
    sidechain/sub-agent writes — none of which mean the main session is running. Using
    those made an idle card flip to 运行中 with no message sent (e.g. after `/model`).
    Reads only the file tail (cheap). Returns 0 if no real turn found."""
    if not jp:
        return 0.0
    try:
        sz = os.path.getsize(jp)
        with open(jp, "rb") as fh:
            if sz > 131072:
                fh.seek(-131072, 2)
                fh.readline()              # drop the partial first line
            tail = fh.read().decode("utf-8", "replace")
    except Exception:
        return 0.0
    last = 0.0
    for line in tail.splitlines():
        if '"timestamp"' not in line or '"type"' not in line:
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        row_type = d.get("type")
        if row_type in ("user", "assistant"):
            if d.get("isSidechain") or d.get("isMeta"):
                continue
        elif row_type == "response_item":
            payload = d.get("payload") or {}
            if (payload.get("type") != "message"
                    or payload.get("role") not in ("user", "assistant")):
                continue
        else:
            continue
        ts = d.get("timestamp")
        if not ts:
            continue
        try:
            ep = datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
            if ep > last:
                last = ep
        except Exception:
            pass
    return last


_PANE_CACHE: dict = {}     # holder -> (checked_at, raw_generating, notgen_since)
PANE_WAIT_STABLE = 7.0     # not-generating must PERSIST this long to count as "waiting"


def _terminal_for_live_session(sid: str) -> dict | None:
    """Resolve a Session alias to the Card's one in-memory terminal driver.

    ``bind_session`` moves the durable Card projection immediately, while the
    compatibility registry can still be keyed by the previous SID until its
    next convergence pass.  Live Attention must join through stable Card
    identity in that window; an exact-SID miss is not evidence that the work
    surface disappeared.  Multiple distinct drivers fail closed as unknown.
    """
    exact = _TERMINALS.get(sid)
    if exact is not None:
        return exact
    try:
        store = _control_store()
        card_id = store.card_for_sid(sid) if store is not None else None
    except Exception:
        card_id = None
    if not card_id:
        return None

    def driver_key(entry: dict) -> tuple:
        holder_id = str((entry or {}).get("holder_id") or "")
        if holder_id:
            return ("holder", holder_id)
        holder = str((entry or {}).get("holder") or "")
        namespace = str((entry or {}).get("holder_namespace") or "")
        name = str((entry or {}).get("name") or "")
        if holder and name:
            return ("holder-name", holder, namespace, name)
        return (
            "adapter",
            str((entry or {}).get("adapter_id") or ""),
            int((entry or {}).get("pid") or 0),
        )

    matches = [
        entry for entry in _TERMINALS.values()
        if str((entry or {}).get("card_id") or "") == card_id
        and (entry or {}).get("kind") != "fork"
    ]
    drivers: dict[tuple, list[dict]] = {}
    for entry in matches:
        drivers.setdefault(driver_key(entry), []).append(entry)
    if len(drivers) != 1:
        return None
    return max(
        next(iter(drivers.values())),
        key=lambda entry: (
            int(entry.get("pid") is not None and entry.get("port") is not None),
            int(bool(entry.get("adapter_id"))),
            float(entry.get("spawned_at") or 0),
        ),
    )


def _terminal_driver_alive(entry: dict | None) -> bool | None:
    """Return liveness only when Stray has an owned terminal to verify."""
    if not entry:
        return None
    if entry.get("holder"):
        return _holder_session_alive(entry)
    if entry.get("pid") is not None:
        return _pid_alive(entry.get("pid"))
    return None


def _holder_generating(sid: str):
    """For a card running in a stray-owned tmux holder, is its claude actively
    generating? Ground truth = Claude Code's pane footer shows 'esc to interrupt'
    ONLY while a turn produces output; at an input prompt (turn ended OR mid-turn
    elicit/choice waiting on you) it's absent. Returns True (generating / unsure)
    / False (stably waiting on you) / None (no holder or capture failed).

    Why: not every 'blocked on you' moment fires a Notification (verified
    2026-06-12 — 17-min waits with NO needs_you event), so the hook signal is
    incomplete and a waiting sub-card hides in 进行中. For tmux we own, the screen
    is authoritative.

    Stability gate: an active session shows transient 'esc to interrupt'-absent
    blips BETWEEN actions (caught one falsely flagging the live main session). So
    we only return False once not-generating has PERSISTED ≥ PANE_WAIT_STABLE;
    inside that grace window we stay optimistic (True) — a real wait is indefinite,
    a between-actions gap is sub-second. Cached ~2.5s to bound capture cost."""
    ent = _terminal_for_live_session(sid) or {}
    holder = ent.get("name")
    if not holder or ent.get("holder") != "tmux":
        return None
    nowt = time.time()
    cached = _PANE_CACHE.get(holder)
    if cached and nowt - cached[0] < 2.5:
        raw, notgen_since = cached[1], cached[2]
    else:
        tmux = shutil.which("tmux")
        if not tmux:
            return None
        try:
            capture = subprocess.run(
                [tmux, "-L", _TMUX_SOCKET, "capture-pane", "-p", "-t", holder],
                capture_output=True, text=True, timeout=4,
            )
        except Exception:
            return None
        if capture.returncode != 0:
            return None
        cap = capture.stdout
        if not (cap or "").strip():
            return None
        raw = _CLAUDE_AGENT.busy_pane_marker() in cap
        prev_since = cached[2] if cached else None
        notgen_since = None if raw else (prev_since or nowt)   # start/keep the not-gen clock
        _PANE_CACHE[holder] = (nowt, raw, notgen_since)
    if raw:
        return True
    return False if (notgen_since and nowt - notgen_since >= PANE_WAIT_STABLE) else True


_DASHBOARD_SID_CACHE = {"mtime": -1, "sids": frozenset()}
_UI_LIVE_CACHE = {"at": 0.0, "sids": frozenset(), "value": {}}
_UI_LIVE_CACHE_LOCK = threading.Lock()
_LIVE_STATUS_CONDITION = threading.Condition()
_LIVE_STATUS_SEQ = [0]


def _publish_live_status_change() -> None:
    """Invalidate the hot snapshot and wake every SSE client immediately."""
    with _UI_LIVE_CACHE_LOCK:
        _UI_LIVE_CACHE["at"] = 0.0
    with _LIVE_STATUS_CONDITION:
        _LIVE_STATUS_SEQ[0] += 1
        _LIVE_STATUS_CONDITION.notify_all()


def _dashboard_session_ids(mindmap: dict | None) -> frozenset[str]:
    """Session ids that can actually be rendered by the current dashboard."""
    found = set()
    if not isinstance(mindmap, dict):
        return frozenset()
    for workspace in mindmap.get("workspaces") or []:
        for card in (workspace or {}).get("initiatives") or []:
            for sid in (card or {}).get("sessions") or []:
                if sid:
                    found.add(str(sid))
            for key in ("origin_session", "parent_session_id", "current_session_id"):
                sid = (card or {}).get(key)
                if sid:
                    found.add(str(sid))
    return frozenset(found)


def _ui_live_session_ids() -> frozenset[str]:
    """Hot set for browser live status; never scan the years-long live archive.

    The live directory currently contains well over a thousand hook records.
    Every Opt1/Opt3/browser SSE used to parse every file once per second even
    though the UI can only display current dashboard cards. Add provisional and
    open terminal identities so newborn/current work remains observable.
    """
    try:
        mtime = DASHBOARD_JSON.stat().st_mtime_ns
    except OSError:
        mtime = 0
    if _DASHBOARD_SID_CACHE["mtime"] != mtime:
        try:
            dashboard = json.loads(DASHBOARD_JSON.read_text())
        except Exception:
            dashboard = {}
        _DASHBOARD_SID_CACHE.update(mtime=mtime,
                                    sids=_dashboard_session_ids(dashboard))
    found = set(_DASHBOARD_SID_CACHE["sids"])
    found.update(str(sid) for sid in _TERMINALS if sid)
    found.update(_control_terminal_tabs_doc().get("sids") or [])
    try:
        store = _control_store()
        if store is not None:
            found.update(store.current_session_ids_for_identities(found))
            # A Codex chat can bind token -> SID from SessionStart before the
            # compatibility terminal registry is rekeyed. Its typed activity
            # table is bounded to two resident tabs, so include those current
            # identities directly instead of making /api/live depend on a
            # later /api/terminals poll.
            found.update(store.system_tab_session_ids())
    except Exception:
        pass
    if _created is not None:
        try:
            for token, item in _created.load(str(CREATED_JSON)).items():
                if token:
                    found.add(str(token))
                if (item or {}).get("sid"):
                    found.add(str(item["sid"]))
        except Exception:
            pass
    return frozenset(found)


def _scoped_locations(locations: dict | None, session_ids) -> dict | None:
    """Return only location rows reachable from the rendered dashboard."""
    if not isinstance(locations, dict):
        return None
    by_sid = locations.get("by_session_id")
    if not isinstance(by_sid, dict):
        return locations
    wanted = set(str(sid) for sid in (session_ids or []) if sid)
    return {"version": locations.get("version", 1),
            "by_session_id": {sid: by_sid[sid] for sid in wanted if sid in by_sid}}


def _ui_live_snapshot() -> dict:
    """Share one hot-set scan across every Opt1/Opt3/browser SSE client."""
    sids = _ui_live_session_ids()
    now = time.monotonic()
    with _UI_LIVE_CACHE_LOCK:
        if (_UI_LIVE_CACHE["sids"] == sids
                and now - _UI_LIVE_CACHE["at"] < 1.0):
            return _UI_LIVE_CACHE["value"]
        value = live_snapshot(sids)
        _UI_LIVE_CACHE.update(at=now, sids=sids, value=value)
        return value


_ATTENTION_DRAIN_LOCK = threading.Lock()
_ATTENTION_DRAIN_BATCH = 256
_ATTENTION_DEFER_RETRY_SEC = 300.0
_ATTENTION_FAILURE_RETRY_SEC = 5.0
_ATTENTION_DRAIN_STATE = {
    "pending_mtime_ns": -1,
    "deferred_files": set(),
    "retry_at": 0.0,
}


def _attention_pending_mtime_ns() -> int:
    try:
        return (
            CACHE_DIR / "hook-inbox" / "attention" / "pending"
        ).stat().st_mtime_ns
    except OSError:
        return 0


def _empty_attention_result() -> dict:
    return {
        "applied": 0, "deduplicated": 0, "deferred": 0,
        "rejected": 0, "changed_sids": [],
    }


def _attention_holder_identity_resolver(store):
    """Resolve Card or resident-chat Hook proof through the exact holder ledger.

    The hook records only cheap environment/syscall facts. The long-lived serve
    owner performs the tmux query once per drain and accepts a Card only when
    ``pane + exact live Driver ancestry + current terminal_runtime + active
    holder row`` all agree. A stale token, inherited pane or shared process
    group cannot replace a Card's current Conversation.
    """
    snapshot: dict[str, tuple[int, dict]] | None = None
    processes: dict[int, tuple[int, str, str]] | None = None
    runtimes: dict[str, dict] | None = None

    def procfs_process_snapshot() -> dict[int, tuple[int, str, str]]:
        """Linux fallback for minimal images that intentionally omit ``ps``."""
        rows: dict[int, tuple[int, str, str]] = {}
        proc_root = Path("/proc")
        if not proc_root.is_dir():
            return rows
        try:
            entries = tuple(proc_root.iterdir())
        except OSError:
            return rows
        for item in entries:
            if not item.name.isdigit():
                continue
            try:
                stat = (item / "stat").read_text()
                tail = stat.rsplit(") ", 1)[1].split()
                ppid = int(tail[1])
                # Linux field 22 is process start time since boot.  The value
                # is opaque but stable for this PID instance, which is exactly
                # what the Runtime identity contract needs.
                started_at = "procfs:" + tail[19]
                argv = (item / "cmdline").read_bytes().split(b"\0")
                executable = next(
                    (value.decode(errors="replace") for value in argv if value),
                    "",
                )
                rows[int(item.name)] = (ppid, started_at, executable)
            except (OSError, ValueError, IndexError):
                continue
        return rows

    def process_snapshot() -> dict[int, tuple[int, str, str]]:
        """Return pid -> (ppid, start identity, executable) from one ps read."""
        nonlocal processes
        if processes is not None:
            return processes
        processes = {}
        try:
            proc = subprocess.run(
                ["ps", "-axo", "pid=,ppid=,lstart=,comm="],
                capture_output=True, text=True, timeout=4,
            )
            if proc.returncode == 0:
                for raw in (proc.stdout or "").splitlines():
                    fields = raw.strip().split(None, 7)
                    if len(fields) < 8:
                        continue
                    try:
                        pid, ppid = int(fields[0]), int(fields[1])
                    except ValueError:
                        continue
                    processes[pid] = (
                        ppid, " ".join(fields[2:7]), fields[7],
                    )
        except Exception:
            pass
        if not processes:
            processes = procfs_process_snapshot()
        return processes

    def live_runtime(card_id: str) -> dict | None:
        """Return the sole ledger Runtime without manufacturing a new nonce.

        DD-059 migration had to assign a nonce to Agent processes which were
        already alive before the Runtime ledger existed.  A later Hook can
        prove that same exact process from holder + PID + process start, but it
        cannot rediscover the migration-assigned nonce from its environment.
        Reuse the nonce only after every independently observable identity
        field matches; a different process still falls through to the normal
        one-live-Runtime conflict.
        """
        nonlocal runtimes
        if runtimes is None:
            runtimes = {
                str(runtime.get("card_id") or ""): runtime
                for runtime in store.agent_runtimes(live_only=True)
                if runtime.get("card_id")
            }
        return runtimes.get(card_id)

    def load() -> dict[str, tuple[int, dict]]:
        nonlocal snapshot
        if snapshot is not None:
            return snapshot
        snapshot = {}
        tmux = shutil.which("tmux")
        if not tmux:
            return snapshot
        try:
            proc = subprocess.run(
                [tmux, "-L", _TMUX_SOCKET, "list-panes", "-a", "-F",
                 "#{pane_id}\t#{session_name}\t#{pane_pid}"],
                capture_output=True, text=True, timeout=4,
            )
            if proc.returncode != 0:
                return snapshot
            holders = {
                str(row.get("id") or ""): row
                for row in store.terminal_holders(states=("active",))
            }
            by_name: dict[str, dict] = {}
            ambiguous: set[str] = set()
            for runtime in store.terminal_runtimes():
                kind = str(runtime.get("kind") or "")
                if kind not in ("card", "chat", "fork"):
                    continue
                if kind in ("card", "fork") and not runtime.get("card_id"):
                    continue
                holder = holders.get(str(runtime.get("holder_id") or ""))
                name = str(runtime.get("holder_name") or "")
                if not holder or not name:
                    continue
                exact_process = (
                    str(runtime.get("holder_kind") or "") == "tmux"
                    and str(runtime.get("holder_namespace") or "") == _TMUX_SOCKET
                    and str(holder.get("holder_kind") or "") == "tmux"
                    and str(holder.get("holder_namespace") or "") == _TMUX_SOCKET
                    and str(holder.get("holder_name") or "") == name
                    and str(holder.get("kind") or "") == kind
                )
                if kind in ("card", "fork"):
                    exact_owner = (
                        str(holder.get("card_id") or "")
                        == str(runtime.get("card_id") or "")
                        and int(holder.get("generation") or -1)
                        == int(runtime.get("generation") or -2)
                    )
                else:
                    exact_owner = (
                        not holder.get("card_id")
                        and runtime.get("card_id") is None
                        and holder.get("generation") is None
                        and runtime.get("generation") is None
                    )
                exact = exact_process and exact_owner
                if not exact:
                    continue
                identity = {
                    "kind": kind,
                    "identity_key": str(runtime.get("identity_key") or ""),
                    "route_key": str(runtime.get("route_key") or ""),
                    "session_id": str(runtime.get("session_id") or ""),
                    "holder_id": str(runtime.get("holder_id") or ""),
                    "agent": str(runtime.get("agent") or ""),
                    "proof": "current_holder",
                }
                if kind in ("card", "fork"):
                    identity.update({
                        "card_id": str(runtime["card_id"]),
                        "generation": int(runtime["generation"]),
                    })
                else:
                    if identity["agent"] not in ("claude", "codex"):
                        continue
                    identity["tab_ref"] = "chat::" + identity["agent"]
                if name in by_name and by_name[name] != identity:
                    ambiguous.add(name)
                else:
                    by_name[name] = identity
            for raw in (proc.stdout or "").splitlines():
                fields = raw.split("\t")
                if len(fields) != 3:
                    continue
                pane, name, pane_pid_raw = fields
                identity = by_name.get(name)
                if not pane or not identity or name in ambiguous:
                    continue
                try:
                    pane_pid = int(pane_pid_raw)
                except ValueError:
                    continue
                snapshot[pane] = (pane_pid, identity)
        except Exception:
            return snapshot
        return snapshot

    def resolve(envelope: dict) -> dict | None:
        pane = str(envelope.get("holder_pane") or "")
        try:
            driver_pid = int(envelope.get("driver_pid"))
        except (TypeError, ValueError):
            return None
        matched = load().get(pane)
        if not matched:
            return None
        pane_pid, identity = matched
        table = process_snapshot()
        current = driver_pid
        visited: set[int] = set()
        while current and current not in visited and current in table:
            if current == pane_pid:
                break
            visited.add(current)
            current = table[current][0]
        if current != pane_pid:
            return None
        row = table.get(driver_pid)
        if not row:
            return None
        expected_agent = str(identity.get("agent") or "")
        hook_agent = str(envelope.get("agent") or "")
        if expected_agent and hook_agent and expected_agent != hook_agent:
            return None
        resolved = {
            **identity,
            "driver_pid": driver_pid,
            "driver_started_at": row[1],
            "driver_command": row[2],
        }
        existing = (
            live_runtime(str(identity.get("card_id") or ""))
            if identity.get("kind") == "card" else None
        )
        if existing and (
                int(existing.get("generation") or -1)
                == int(identity.get("generation") or -2)
                and str(existing.get("agent") or "")
                == str(identity.get("agent") or "")
                and int(existing.get("driver_pid") or 0) == driver_pid
                and str(existing.get("driver_started_at") or "") == row[1]
                and str(existing.get("holder_id") or "")
                == str(identity.get("holder_id") or "")):
            resolved["runtime_nonce"] = str(existing.get("runtime_nonce") or "")
        return resolved

    return resolve


def _drain_attention_inbox(*, retry_deferred: bool = False) -> dict:
    """Consume hook facts on the serve-owned write path.

    Agent hooks from ordinary external CLI sessions legitimately remain
    unresolved for up to 24 hours.  Re-reading the same hundreds of envelopes
    from every SSE snapshot made the read path spend hundreds of milliseconds
    in SQLite once per second.  The owner now remembers deferred filenames,
    reacts immediately to directory changes, and retries the unresolved set on
    a bounded five-minute cadence.  Envelopes remain untouched and durable.
    """
    if _attention is None:
        return _empty_attention_result()
    store = _control_store()
    if store is None:
        return _empty_attention_result()
    try:
        with _ATTENTION_DRAIN_LOCK:
            now = time.monotonic()
            pending_mtime = _attention_pending_mtime_ns()
            retry_due = now >= float(_ATTENTION_DRAIN_STATE["retry_at"] or 0)
            if (
                not retry_deferred
                and not retry_due
                and pending_mtime == _ATTENTION_DRAIN_STATE["pending_mtime_ns"]
            ):
                return _empty_attention_result()
            if retry_deferred or retry_due:
                _ATTENTION_DRAIN_STATE["deferred_files"].clear()
                _ATTENTION_DRAIN_STATE["retry_at"] = (
                    now + _ATTENTION_DEFER_RETRY_SEC
                )
            # SessionStart identity may have arrived through the older
            # compatibility registry. Bind it before applying Attention.
            _bind_captured_sessions()
            identity_resolver = _attention_holder_identity_resolver(store)
            total = _empty_attention_result()
            changed = []
            more_eligible = False
            short_retry_after = None
            # Drain multiple bounded batches so a large first-run inbox cannot
            # leave a fresh bound event permanently behind unresolved files.
            # Eight batches cap one pass while covering the normal 24h spool.
            for _batch in range(8):
                result = _attention.drain(
                    CACHE_DIR, store, limit=_ATTENTION_DRAIN_BATCH,
                    skip_files=_ATTENTION_DRAIN_STATE["deferred_files"],
                    identity_resolver=identity_resolver,
                    transcript_resolver=_session_jsonl_path,
                    auxiliary_handler=_fork_api.apply_hook,
                )
                deferred_files = result.pop("_deferred_files", [])
                processed = int(result.pop("_processed", 0))
                retry_after = result.pop("_retry_after", None)
                if retry_after is not None:
                    short_retry_after = (
                        float(retry_after) if short_retry_after is None
                        else min(short_retry_after, float(retry_after))
                    )
                _ATTENTION_DRAIN_STATE["deferred_files"].update(deferred_files)
                for key in ("applied", "deduplicated", "deferred", "rejected"):
                    total[key] += int(result.get(key) or 0)
                changed.extend(result.get("changed_sids") or [])
                if processed < _ATTENTION_DRAIN_BATCH:
                    break
            else:
                # More eligible work may remain.  Force the next owner tick to
                # continue instead of waiting for another filesystem mutation.
                more_eligible = True
            total["changed_sids"] = list(dict.fromkeys(changed))
            _ATTENTION_DRAIN_STATE["pending_mtime_ns"] = (
                -1 if more_eligible else _attention_pending_mtime_ns()
            )
            if short_retry_after is not None:
                _ATTENTION_DRAIN_STATE["retry_at"] = min(
                    float(_ATTENTION_DRAIN_STATE["retry_at"] or float("inf")),
                    time.monotonic() + max(0.01, short_retry_after),
                )
            result = total
    except Exception as error:
        # Attention is a presentation projection. One unreadable envelope or
        # transient SQLite failure must not take down /api/live or SSE.  Also
        # remember this directory generation briefly: otherwise the 500ms
        # owner loop would hot-spin on a persistent store-level failure.
        with _ATTENTION_DRAIN_LOCK:
            _ATTENTION_DRAIN_STATE["pending_mtime_ns"] = (
                _attention_pending_mtime_ns()
            )
            _ATTENTION_DRAIN_STATE["retry_at"] = (
                time.monotonic() + _ATTENTION_FAILURE_RETRY_SEC
            )
        return {**_empty_attention_result(), "error": str(error)}
    if result.get("changed_sids"):
        _publish_live_status_change()
    for sid in result.get("changed_sids") or []:
        _request_codeloc_refresh(str(sid), 0.0)
    return result


_ATTENTION_OWNER_POLL_SEC = 0.1


def _attention_inbox_loop(stop_event) -> None:
    """Single serve-owned spool consumer; UI reads never drain the inbox."""
    while not stop_event.wait(_ATTENTION_OWNER_POLL_SEC):
        _drain_attention_inbox()


def live_snapshot(sids=None) -> dict:
    """One-way DD-059 compatibility projection keyed by current raw SID.

    New clients consume CardView. This endpoint performs no lifecycle repair or
    inference and exists only while older web/native clients are upgraded.
    """
    if _attention is None:
        return {}
    out = _attention.read_statuses(CACHE_DIR, sids)
    # DD-059: this legacy endpoint is a one-way compatibility export of the
    # reducer projection. GET paths must not reinterpret rollout mtime, pane
    # text, timeout, SessionEnd, holder samples, or Git state into another Card
    # state. Read paths also never schedule Git work: hooks/card commands and
    # the explicitly active workbench own targeted refresh requests.
    return out
_TMUX_CONF = CACHE_DIR / "tmux-stray.conf"


_UNSET = object()
_HAPPY_BIN_DIR = _UNSET
def _happy_bin_dir() -> str | None:
    """Directory that holds the `happy` binary — AND its sibling `node`, since
    happy is a `#!/usr/bin/env node` script that needs node on PATH too. Resolved
    once (cached) because the launchd-managed serve has a minimal PATH and nvm is
    typically loaded only in an INTERACTIVE rc (~/.zshrc), so neither
    `shutil.which` nor `bash -lc` can see happy. Probe order: serve PATH → bash
    login → the user's interactive login shell (loads nvm) → newest nvm node bin.
    None when happy genuinely isn't installed."""
    global _HAPPY_BIN_DIR
    if _HAPPY_BIN_DIR is not _UNSET:
        return _HAPPY_BIN_DIR
    cand = shutil.which("happy")
    if not cand:
        # bash login, then the user's real login shell INTERACTIVELY (nvm lives in
        # ~/.zshrc, which only an interactive shell sources).
        probes = [["bash", "-lc", "command -v happy"]]
        ush = os.environ.get("SHELL") or ""
        if ush:
            probes.append([ush, "-ic", "command -v happy"])
        for p in probes:
            try:
                r = subprocess.run(p, capture_output=True, text=True, timeout=10)
            except Exception:
                continue
            for ln in reversed((r.stdout or "").splitlines()):
                ln = ln.strip()
                if ln and os.path.isfile(ln) and os.path.basename(ln) == "happy":
                    cand = ln; break
            if cand:
                break
    if not cand:
        import glob
        hits = glob.glob(os.path.expanduser("~/.nvm/versions/node/*/bin/happy"))
        # newest install wins; require node alongside (happy's interpreter)
        hits = [h for h in hits if os.path.exists(os.path.join(os.path.dirname(h), "node"))]
        if hits:
            cand = max(hits, key=lambda h: os.path.getmtime(h))
    _HAPPY_BIN_DIR = os.path.dirname(cand) if cand else None
    return _HAPPY_BIN_DIR


def _happy_path_prefix() -> str:
    """A `export PATH=<happy-bin-dir>:"$PATH"; ` snippet to prepend to any shell
    command that runs `happy`, so happy AND node resolve even under launchd's
    minimal PATH. Empty when happy isn't installed."""
    d = _happy_bin_dir()
    return ('export PATH=' + shlex.quote(d) + ':"$PATH"; ') if d else ""


def _has_happy() -> bool:
    """Is `happy` runnable? True iff we resolved a happy bin dir (see
    _happy_bin_dir — covers nvm/launchd where shutil.which & `bash -lc` miss)."""
    return _happy_bin_dir() is not None


def _happy_enabled() -> bool:
    """DD-040 Happy bridge (opt-in, per machine, Claude sessions only).
    When ON, interactive Claude webterminals launch `happy …` instead of bare `claude` — so the SAME
    one process is drivable both in stray's terminal (local) and the Happy phone
    app (remote): one process, many clients, no jsonl fork. OFF by default.
    Enabled via env STRAY_HAPPY=1 or cache/config.json {"happy_terminal":true};
    read fresh at every terminal spawn, so flipping it needs no restart. Falls
    back to bare claude if `happy` isn't installed."""
    on = (os.environ.get("STRAY_HAPPY", "").strip().lower() in ("1", "true", "yes", "on"))
    if not on:
        try:
            on = bool(json.loads((CACHE_DIR / "config.json").read_text()).get("happy_terminal"))
        except Exception:
            on = False
    return on and _has_happy()


def _happy_config_on() -> bool:
    """Just the cache/config.json {"happy_terminal"} bit (ignores env + install
    state). The UI needs the raw config value so the toggle reflects what the
    user pressed, separate from whether it's actually EFFECTIVE."""
    try:
        return bool(json.loads((CACHE_DIR / "config.json").read_text()).get("happy_terminal"))
    except Exception:
        return False


def _set_happy_config(enabled: bool) -> None:
    """DD-041 slice 2: persist the global Happy-bridge toggle into
    cache/config.json {"happy_terminal": bool}, preserving every other key.
    Read fresh by _happy_enabled() at each terminal spawn, so flipping it takes
    effect on the NEXT terminal open — no serve restart."""
    cfg_path = CACHE_DIR / "config.json"
    with _cache_lock("config"):
        try:
            cfg = json.loads(cfg_path.read_text())
            if not isinstance(cfg, dict):
                cfg = {}
        except Exception:
            cfg = {}
        cfg["happy_terminal"] = bool(enabled)
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))


def _set_lang_config(lang: str) -> str:
    """Persist the UI + dashboard-content language into cache/config.json
    {"lang": "zh-CN"|"en"}, preserving every other key. Same locked merge-write
    as _set_happy_config. Returned to the caller so the UI can confirm what
    landed. The cockpit reads it on the next /api/data poll; new AI summaries
    read it (via summarize.get_lang) on their next run — no serve restart."""
    norm = "en" if (lang or "").strip().lower()[:2] == "en" else "zh-CN"
    cfg_path = CACHE_DIR / "config.json"
    with _cache_lock("config"):
        try:
            cfg = json.loads(cfg_path.read_text())
            if not isinstance(cfg, dict):
                cfg = {}
        except Exception:
            cfg = {}
        cfg["lang"] = norm
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
    return norm


def _set_default_agent_config(name: str) -> str:
    """DD-045: persist the default agent (which CLI new cards use) into
    cache/config.json {"default_agent": "claude"|"codex"}, preserving every other
    key. Read by _agent.default_agent_name() at each new-card create — no restart.
    Only accepts an agent whose CLI is actually present; else falls back to
    claude (never point 'new card' at a missing binary)."""
    norm = name if name in ("claude", "codex") and shutil.which(name) else "claude"
    cfg_path = CACHE_DIR / "config.json"
    with _cache_lock("config"):
        try:
            cfg = json.loads(cfg_path.read_text())
            if not isinstance(cfg, dict):
                cfg = {}
        except Exception:
            cfg = {}
        cfg["default_agent"] = norm
        cfg["default_card_command"] = norm
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
    return norm


_TTYD_THEME_KEYS = frozenset((
    "background", "foreground", "cursor", "cursorAccent", "selectionBackground",
    "black", "red", "green", "yellow", "blue", "magenta", "cyan", "white",
    "brightBlack", "brightRed", "brightGreen", "brightYellow", "brightBlue",
    "brightMagenta", "brightCyan", "brightWhite"))


def _set_term_theme_config(key: str, palette: dict) -> None:
    """用户切终端主题 = 设成全局默认(持久化 cache/config.json {"term_theme":{key,palette}},
    保留其它键)。serve 起 ttyd 首帧就读它(_ttyd_theme_dict)→ 重连/新起终端都遵循用户最后
    一次选的主题,不再乱换(用户 2026-07-14)。只留 xterm ITheme 白名单键,不存任意 JSON。"""
    clean = {k: v for k, v in (palette or {}).items()
             if k in _TTYD_THEME_KEYS and isinstance(v, str)}
    if not clean.get("background"):
        return
    cfg_path = CACHE_DIR / "config.json"
    with _cache_lock("config"):
        try:
            cfg = json.loads(cfg_path.read_text())
            if not isinstance(cfg, dict):
                cfg = {}
        except Exception:
            cfg = {}
        cfg["term_theme"] = {"key": str(key or "")[:40], "palette": clean}
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))


def _agent_state() -> dict:
    """Available Agents plus the command default for new Cards."""
    available = [name for name in ("claude", "codex") if shutil.which(name)]
    configured = _agent.default_agent_name(str(CACHE_DIR / "config.json"))
    return {
        "available": available,
        "default": configured if configured in available else (available[0] if available else configured),
        "available_commands": [name for name in _fork_launcher.CHOICES if _fork_launcher.executable(name)],
        "default_command": _fork_launcher.configured(CACHE_DIR),
    }


def _background_worker():
    """Configured Agent for non-card AI work (summaries, suggestions, etc.)."""
    return _agent.default_worker(str(CACHE_DIR / "config.json"))


def _rekey_captured_terminals() -> None:
    """Move token-keyed Codex card/chat terminals to captured real sids."""
    _bind_captured_sessions()
    _recover_unbound_codex_sessions()
    _rekey_bound_card_terminals()
    changed = False
    rekeyed_tabs = []
    if _created is not None:
        for token, ent in _created.load(str(CREATED_JSON)).items():
            sid = ent.get("sid")
            if sid and token in _TERMINALS and sid not in _TERMINALS:
                moved = _TERMINALS.pop(token)
                moved["route_key"] = token
                moved["session_id"] = sid
                _TERMINALS[sid] = moved
                rekeyed_tabs.append((token, sid))
                changed = True
    for agent_name in ("claude", "codex"):
        ent = _chat.session_for(CACHE_DIR, agent_name) or {}
        token, sid = ent.get("token"), ent.get("sid")
        if token and sid and token in _TERMINALS and sid not in _TERMINALS:
            moved = _TERMINALS.pop(token)
            moved["route_key"] = token
            moved["session_id"] = sid
            _TERMINALS[sid] = moved
            rekeyed_tabs.append((token, sid))
            changed = True
    if changed:
        _persist_terminal_registry()
        for token, sid in rekeyed_tabs:
            _replace_terminal_tab_identity(token, sid)


def _rekey_bound_card_terminals(store=None) -> list[tuple[str, str]]:
    """Converge a live Card terminal onto its newly-current Session identity.

    Codex can start a fresh rollout inside the same long-lived foreground
    holder. Once exact holder proof binds that SID to the Card, the adapter and
    holder stay untouched; only the compatibility identity and durable
    Workbench reference move to the new SID. ``route_key`` deliberately remains
    unchanged so the existing ttyd WebSocket URL keeps working.
    """
    store = store or _control_store()
    if store is None:
        return []
    try:
        current_by_card = {
            str(card.get("id") or ""): str(card.get("current_session_id") or "")
            for card in store.cards(include_deleted=False)
            if card.get("id") and card.get("current_session_id")
        }
    except Exception:
        return []
    def same_holder(left: dict, right: dict) -> bool:
        left_id = str((left or {}).get("holder_id") or "")
        right_id = str((right or {}).get("holder_id") or "")
        if left_id and right_id:
            return left_id == right_id
        left_exact = (
            str((left or {}).get("holder") or ""),
            str((left or {}).get("holder_namespace") or ""),
            str((left or {}).get("name") or ""),
        )
        right_exact = (
            str((right or {}).get("holder") or ""),
            str((right or {}).get("holder_namespace") or ""),
            str((right or {}).get("name") or ""),
        )
        return bool(left_exact[0] and left_exact[2] and left_exact == right_exact)

    def adapter_score(value: dict) -> tuple[int, int, float]:
        return (
            int(value.get("pid") is not None and value.get("port") is not None),
            int(bool(value.get("adapter_id"))),
            float(value.get("spawned_at") or 0),
        )

    rekeyed: list[tuple[str, str]] = []
    for identity, ent in list(_TERMINALS.items()):
        if identity not in _TERMINALS or (ent or {}).get("kind") == "fork":
            continue
        card_id = str((ent or {}).get("card_id") or "")
        current_sid = current_by_card.get(card_id, "")
        if not card_id or not current_sid or current_sid == identity:
            continue
        existing = _TERMINALS.get(current_sid)
        if existing is not None:
            # A rollover can be observed twice: first as a holder-only current
            # SID and then as the still-live adapter under its immutable old
            # route.  When both projections prove the exact same holder, fold
            # them into one current identity and keep the stronger adapter.
            # Different holders are different drivers and remain diagnostic;
            # never choose between them here.
            if same_holder(ent, existing):
                winner = max((ent, existing), key=adapter_score)
                _TERMINALS.pop(identity, None)
                _TERMINALS.pop(current_sid, None)
                winner["session_id"] = current_sid
                _TERMINALS[current_sid] = winner
                rekeyed.append((identity, current_sid))
            continue
        moved = _TERMINALS.pop(identity)
        moved["session_id"] = current_sid
        _TERMINALS[current_sid] = moved
        rekeyed.append((identity, current_sid))
    if rekeyed:
        if not _persist_terminal_registry():
            print(
                "[serve] deferred bound terminal rekey persistence: "
                + ", ".join(old + "->" + new for old, new in rekeyed),
                file=sys.stderr,
            )
        for old_identity, current_sid in rekeyed:
            _replace_terminal_tab_identity(old_identity, current_sid)
    return rekeyed


def _adopt_live_card_terminal(identity: str, store=None) \
        -> tuple[dict | None, dict | None]:
    """Resolve one Session alias to the Card's sole live terminal driver.

    A Codex resume can emit a new SessionStart identity while continuing the
    original on-disk rollout.  Dashboard rows, workbench tabs and hooks may
    therefore ask for different Session aliases of the same stable Card.  The
    holder is the actual driver: reuse it and move only the compatibility
    projection.  If two distinct holders are alive, fail closed instead of
    silently attaching to one or spawning a third divergent driver.
    """
    store = store or _control_store()
    if store is None:
        return _TERMINALS.get(identity), None
    try:
        card_id = store.resolve_card_id(identity)
    except Exception:
        return _TERMINALS.get(identity), None
    if not card_id:
        return _TERMINALS.get(identity), None

    def driver_key(entry: dict) -> tuple:
        holder_id = str((entry or {}).get("holder_id") or "")
        if holder_id:
            return ("holder", holder_id)
        holder = str((entry or {}).get("holder") or "")
        name = str((entry or {}).get("name") or "")
        namespace = str((entry or {}).get("holder_namespace") or "")
        if holder and name:
            return ("holder-name", holder, namespace, name)
        return ("adapter", str((entry or {}).get("adapter_id") or ""),
                int((entry or {}).get("pid") or 0))

    def live(entry: dict) -> bool:
        if (entry or {}).get("holder"):
            return _holder_session_alive(entry, force=True)
        return _pid_alive((entry or {}).get("pid"))

    candidates = [
        (key, entry) for key, entry in list(_TERMINALS.items())
        if str((entry or {}).get("card_id") or "") == card_id and (entry or {}).get("kind") != "fork" and live(entry)
    ]
    drivers: dict[tuple, list[tuple[str, dict]]] = {}
    for key, entry in candidates:
        drivers.setdefault(driver_key(entry), []).append((key, entry))
    if len(drivers) > 1:
        return None, {
            "error": "duplicate_live_card_holders",
            "hint": "同一卡片存在多个仍存活的 Agent holder；已拒绝随机切换或再启动一份。",
            "retryable": False,
            "card_id": card_id,
            "holders": [
                {"sid": key, "name": str(entry.get("name") or "")}
                for group in drivers.values() for key, entry in group
            ],
        }
    if not drivers:
        return _TERMINALS.get(identity), None

    aliases = next(iter(drivers.values()))
    winner_key, winner = max(
        aliases,
        key=lambda item: (
            int(item[1].get("pid") is not None
                and item[1].get("port") is not None),
            int(bool(item[1].get("adapter_id"))),
            float(item[1].get("spawned_at") or 0),
        ),
    )
    changed = winner_key != identity or len(aliases) > 1
    if changed:
        for alias, _entry in aliases:
            _TERMINALS.pop(alias, None)
        winner["session_id"] = identity
        _TERMINALS[identity] = winner
        if not _persist_terminal_registry():
            print(
                f"[serve] deferred Card terminal adoption: {winner_key}->{identity}",
                file=sys.stderr,
            )
        for alias, _entry in aliases:
            if alias != identity:
                _replace_terminal_tab_identity(alias, identity)
    return winner, None


def _bind_captured_sessions() -> list[tuple[str, str]]:
    """Drain SessionStart facts captured by the compatibility registry.

    Hooks and the long-running server may briefly execute different releases.
    ``created-cards.json`` is the version-neutral inbox both releases already
    understand.  Let the running server consume its SID using the server's own
    loaded Store/schema instead of requiring a newer hook to mutate SQLite
    directly.  This closes the rolling-upgrade gap without guessing by cwd.
    """
    store = _control_store()
    if store is None or _created is None:
        return []
    try:
        created = _created.load(str(CREATED_JSON))
    except Exception:
        return []
    # The compatibility inbox is append-like and keeps already-drained entries.
    # Resolve those entries from one small control-plane projection instead of
    # rebuilding public_state (card + attempts + terminals + events) per SID on
    # every /api/data read.
    cards_by_id = {}
    cards_by_token = {}
    cards_by_sid = {}
    try:
        for card in store.cards(include_deleted=True):
            card_id = str(card.get("id") or "")
            token = str(card.get("legacy_token") or "")
            current_sid = str(card.get("current_session_id") or "")
            if card_id:
                cards_by_id[card_id] = card
            if token:
                cards_by_token[token] = card
            if current_sid:
                cards_by_sid[current_sid] = card
        try:
            session_map = store.session_card_map()
        except Exception:
            session_map = {}
        if isinstance(session_map, dict):
            for session_sid, card_id in session_map.items():
                card = cards_by_id.get(str(card_id))
                if card is not None:
                    cards_by_sid[str(session_sid)] = card
    except Exception:
        # A rolling-upgrade/schema mismatch must keep the old, slower path
        # available until the long-lived serve owner is restarted.
        cards_by_id = {}
        cards_by_token = {}
        cards_by_sid = {}
    bound = []
    for token, ent in created.items():
        if not isinstance(ent, dict):
            continue
        sid = str(ent.get("sid") or "")
        agent = str(ent.get("agent") or "")
        if not sid:
            continue
        cached_card = (
            cards_by_sid.get(sid)
            or cards_by_id.get(str(ent.get("card_id") or ""))
            or cards_by_token.get(str(token))
        )
        # The compatibility inbox is append-like.  A captured origin SID stays
        # in it after the stable Card rolls to a newer current Session; that is
        # already reconciled history, not a request to move current backwards.
        if sid in cards_by_sid:
            continue
        if cached_card and str(cached_card.get("current_session_id") or "") == sid:
            continue
        if agent != "codex" and not _session_jsonl_exists(sid):
            continue
        try:
            card_id = (
                (cached_card or {}).get("id")
                or ent.get("card_id")
                or store.card_for_token(str(token))
                or store.card_for_sid(sid)
            )
            state = store.public_state(card_id) if card_id else None
            if not state:
                continue
            if state["card"].get("current_session_id") == sid:
                continue
            attempt = state.get("attempt") or {}
            store.bind_session(
                sid=sid,
                agent=agent or state["card"].get("agent") or "claude",
                source="startup",
                card_id=card_id,
                launch_token=str(token) if attempt.get("token") == str(token) else None,
                expected_generation=(
                    int(attempt["generation"]) if attempt.get("generation") is not None
                    else None
                ),
                event_id=(
                    "compat-created-session::" + str(token) + "::" + sid
                ),
            )
            bound.append((str(token), sid))
        except Exception as error:
            print(
                f"[serve] deferred compatibility session bind for {token}: {error}",
                file=sys.stderr,
            )
    return bound


def _recover_unbound_codex_sessions() -> list[tuple[str, str]]:
    """Fallback-bind a uniquely matching Codex rollout when SessionStart is lost.

    The live token-owned holder is mandatory evidence.  Matching is further
    restricted by cwd and the attempt's launch window; multiple candidates are
    deliberately left unbound for manual diagnosis instead of guessing.
    """
    store = _control_store()
    if store is None:
        return []
    try:
        pending = [
            card for card in store.cards()
            if card.get("agent") == "codex"
            and not card.get("current_session_id")
            and card.get("attempt_phase") == "waiting_session"
        ]
        if not pending:
            return []
        paths = _agent.agent_for("codex").transcript.iter_sessions()
        claimed = {
            str(card.get("current_session_id"))
            for card in store.cards()
            if card.get("current_session_id")
        }
    except Exception:
        return []
    recovered = []
    for card in pending:
        state = store.public_state(card["id"])
        attempt = (state or {}).get("attempt") or {}
        token = str(attempt.get("token") or "")
        ent = _TERMINALS.get(token)
        if (not token or not ent or not ent.get("new_card")
                or not _holder_session_alive(ent)):
            continue
        match = _session_recovery.unique_codex_candidate(
            paths,
            cwd=card.get("cwd") or "",
            launch_started_at=attempt.get("created_at") or "",
            claimed_sids=claimed,
            now_epoch=time.time(),
        )
        if match.status != "unique" or match.candidate is None:
            continue
        candidate = match.candidate
        try:
            store.bind_session(
                sid=candidate.sid, agent="codex", source="startup",
                launch_token=token,
                expected_generation=int(attempt["generation"]),
                transcript_path=candidate.transcript_path,
                started_at=candidate.started_at,
                event_id=("fallback-session::" + str(attempt["id"])
                          + "::" + candidate.sid),
            )
            if _created is not None:
                _created.capture_sid(str(CREATED_JSON), token, candidate.sid)
            claimed.add(candidate.sid)
            recovered.append((token, candidate.sid))
        except Exception:
            continue
    return recovered


def _happy_state() -> dict:
    """State for the cockpit's global Happy toggle (DD-041 slice 2). `enabled` is
    the EFFECTIVE state (config-or-env AND happy installed); `config` is the raw
    persisted bit; `env_forced` flags STRAY_HAPPY=1 (can't be turned off from the
    UI); `installed` gates the switch (no happy → bare claude regardless)."""
    return {
        "enabled": _happy_enabled(),
        "installed": _has_happy(),
        "config": _happy_config_on(),
        "env_forced": (os.environ.get("STRAY_HAPPY", "").strip().lower()
                       in ("1", "true", "yes", "on")),
        "scope": "claude_only",
        "supported_agents": ["claude"],
    }


# ── DD-041 slice 4: Happy register pass ───────────────────────────────────────
# Register idle active cards with the Happy daemon (so the phone app sees/wakes
# them) then GRACEFUL-stop to free memory. Lifecycle per card:
#   spawn `happy --resume <sid>` (detached, ttyd-less tmux, unset $TMUX → single
#   layer) → poll `happy daemon list` for the new session (matched by the spawned
#   process's `--resume <sid>` cmdline → its happySessionId/hid) → `happy daemon
#   stop-session <hid>` (NEVER kill -9; a hard kill makes a registered session
#   un-wakeable) → tear down the now-idle holder. Serial + capped, so peak extra
#   memory is one session at a time. Idempotent via the registry.
HAPPY_REGISTRY_JSON = CACHE_DIR / "happy_registry.json"
_HAPPY_REG_SOCKET = (_TMUX_SOCKET or "stray") + "-hreg"   # isolated from real terminals
_HAPPY_PASS = {"running": False, "started": 0, "done": 0, "total": 0,
               "ok": 0, "at": None, "last": None}
_HAPPY_PASS_LOCK = threading.Lock()


def _happy_cli(args: list[str], timeout: float = 20.0) -> tuple[int, str, str]:
    """Run `happy <args>` via `bash -lc`, prepending the resolved happy bin dir to
    PATH (see _happy_path_prefix) so happy AND its node interpreter resolve even
    under launchd's minimal PATH / nvm-in-.zshrc."""
    try:
        cmd = _happy_path_prefix() + "happy " + " ".join(shlex.quote(a) for a in args)
        p = subprocess.run(["bash", "-lc", cmd], capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except Exception as e:
        return 1, "", str(e)


def _happy_daemon_sessions() -> list:
    """Parse `happy daemon list` → [{happySessionId, pid, startedBy}, …]. The
    command prints a human header then a JSON array; slice from the first '['."""
    rc, out, _ = _happy_cli(["daemon", "list"], timeout=15)
    if rc != 0:
        return []
    i = out.find("[")
    if i < 0:
        return []
    try:
        arr = json.loads(out[i:])
        return arr if isinstance(arr, list) else []
    except Exception:
        return []


def _pid_cmdline(pid) -> str:
    try:
        p = subprocess.run(["ps", "-o", "command=", "-p", str(pid)],
                           capture_output=True, text=True, timeout=5)
        return p.stdout.strip()
    except Exception:
        return ""


def _happy_hid_for_sid(sid: str) -> str | None:
    """Map a claude session id → its LIVE happySessionId (hid). sessions.json is
    E2E-encrypted, so the only local link is the running process: `happy --resume
    <sid>` carries the sid on its command line, and `happy daemon list` reports
    that process's pid. Match cmdline → hid. None when no live happy runs it
    (exactly the case once we've stop-session'd it)."""
    if not sid:
        return None
    for ent in _happy_daemon_sessions():
        pid = ent.get("pid")
        if pid and sid in _pid_cmdline(pid):
            return ent.get("happySessionId")
    return None


def _load_happy_registry() -> dict:
    try:
        d = json.loads(HAPPY_REGISTRY_JSON.read_text())
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _record_happy_registry(sid: str, entry: dict) -> None:
    """Merge one card's outcome into cache/happy_registry.json under lock."""
    with _cache_lock("happy-registry"):
        reg = _load_happy_registry()
        reg[sid] = {**(reg.get(sid) or {}), **entry}
        HAPPY_REGISTRY_JSON.parent.mkdir(parents=True, exist_ok=True)
        HAPPY_REGISTRY_JSON.write_text(json.dumps(reg, indent=2, ensure_ascii=False))


def _kill_reg_holder(sess: str) -> None:
    """Tear down a registration holder. ONLY call after the happy session inside
    has already exited (stop-session succeeded) or never registered — this is
    tmux bookkeeping cleanup, NOT a kill -9 of a live happy session."""
    run_cmd(["tmux", "-L", _HAPPY_REG_SOCKET, "kill-session", "-t", sess])


def _happy_register_one(sid: str, timeout: float = 30.0) -> dict:
    """Register ONE claude session with Happy, then graceful-stop it. Returns
    {sid, ok, hid, stopped, reason}. Never kill -9s a registered session."""
    if not sid:
        return {"sid": sid, "ok": False, "reason": "no_sid"}
    # Happy wraps Claude Code. Never feed it a Codex rollout id: that cannot be
    # resumed by Claude and used to create misleading failed/orphan sessions.
    if _agent_for_sid(sid).name != "claude":
        return {"sid": sid, "ok": False, "reason": "unsupported_agent"}
    cwd = _resume_cwd_for(sid)
    # PATH prefix so happy + node resolve under launchd's minimal PATH (same
    # reason as the interactive terminal holder; the registration tmux is a
    # detached `bash -lc` with the same stripped PATH).
    inner = _happy_path_prefix() + "unset TMUX TMUX_PANE; "
    if cwd:
        inner += "cd " + shlex.quote(cwd) + " && "
    inner += "exec happy --dangerously-skip-permissions --resume " + shlex.quote(sid)
    sess = "hreg-" + sid[:8]
    # Fresh holder each pass — drop any stale one first (it can't be a live happy
    # we care about; registrations are stopped, not left running).
    _kill_reg_holder(sess)
    rc, _, err = run_cmd(["tmux", "-L", _HAPPY_REG_SOCKET, "new-session", "-d",
                          "-s", sess, "bash", "-lc", inner])
    if rc != 0:
        return {"sid": sid, "ok": False, "reason": "spawn_failed:" + (err or "")[:80]}
    # Poll until the new happy session registers with the daemon (claude has to
    # boot + connect to the relay first — a few seconds).
    deadline = time.monotonic() + timeout
    hid = None
    while time.monotonic() < deadline:
        time.sleep(1.5)
        hid = _happy_hid_for_sid(sid)
        if hid:
            break
    if not hid:
        # Never registered (happy failed to start / not logged in / no claude).
        # No relay session was created, so tearing down the holder is safe.
        _kill_reg_holder(sess)
        return {"sid": sid, "ok": False, "reason": "register_timeout"}
    # Graceful stop (frees local memory; the session stays wakeable from phone).
    stopped = False
    for _ in range(2):
        rc, out, _ = _happy_cli(["daemon", "stop-session", hid], timeout=20)
        if rc == 0 and "Session stopped" in out:
            stopped = True
            break
        time.sleep(1.0)
    if stopped:
        time.sleep(0.5)
        _kill_reg_holder(sess)          # happy already exited → just clean tmux
    # If stop failed we DELIBERATELY leave the holder running rather than kill -9
    # (a hard kill would orphan an un-wakeable session). It's registered + alive;
    # the user can stop it from the phone and the next pass will retry.
    return {"sid": sid, "ok": True, "hid": hid, "stopped": stopped,
            "reason": "registered" if stopped else "registered_stop_failed"}


def _happy_register_candidates(exclude=None, force: bool = False) -> list:
    """Idle active cards that need registering: a real sid, not filed, not
    generating, NO live terminal (i.e. not already open/driven on this machine —
    those are either already-registered-under-happy or bare-and-must-not-fork),
    and not already registered (unless force). Targets exactly the design's
    'cards the computer never opened'."""
    exclude = set(exclude or [])
    try:
        d = json.loads(DASHBOARD_JSON.read_text())
    except Exception:
        return []
    live = live_snapshot(_dashboard_session_ids(d))
    reg = _load_happy_registry()
    out = []
    seen = set()
    for ws in (d.get("workspaces") or []):
        for i in (ws.get("initiatives") or []):
            sid = (i.get("sessions") or [None])[0]
            if not sid or sid in seen or sid in exclude:
                continue
            if _agent_for_sid(sid).name != "claude":
                continue                                   # Happy is Claude-only
            if i.get("sealed") or i.get("status") in ("done", "archived", "paused"):
                continue
            if (live.get(sid) or {}).get("status") == "running":
                continue                                   # mid-generation — never disturb
            ex = _TERMINALS.get(sid)
            if ex and _pid_alive(ex.get("pid")) and _holder_session_alive(ex):
                continue                                   # already open/driven here
            if not force and (reg.get(sid) or {}).get("ok"):
                continue                                   # already registered
            seen.add(sid)
            out.append(sid)
    return out


def _happy_register_pass(cap: int = 12, exclude=None, force: bool = False) -> dict:
    """Run a register pass over the idle active cards. Serial + capped (peak +1
    session). No-op when Happy is off. Updates _HAPPY_PASS for the UI. Safe to
    call from the manual endpoint AND the background loop — guarded so two never
    overlap."""
    if not _happy_enabled():
        return {"ok": False, "reason": "happy_off"}
    with _HAPPY_PASS_LOCK:
        if _HAPPY_PASS["running"]:
            return {"ok": False, "reason": "already_running"}
        _HAPPY_PASS["running"] = True
    started = ok = 0
    try:
        cands = _happy_register_candidates(exclude=exclude, force=force)[:max(1, cap)]
        _HAPPY_PASS.update({"total": len(cands), "started": 0, "done": 0, "ok": 0})
        for sid in cands:
            _HAPPY_PASS["started"] = (started := started + 1)
            res = _happy_register_one(sid)
            _record_happy_registry(sid, {**res, "at": _now_iso()})
            _HAPPY_PASS["done"] += 1
            if res.get("ok"):
                _HAPPY_PASS["ok"] = (ok := ok + 1)
        _HAPPY_PASS["last"] = {"total": len(cands), "ok": ok}
        return {"ok": True, "total": len(cands), "registered": ok}
    finally:
        _HAPPY_PASS["at"] = _now_iso()
        _HAPPY_PASS["running"] = False


def _happy_register_loop(stop_event) -> None:
    """DD-041 slice 4: auto-include new active cards. Periodically register the
    idle ones the user hasn't opened, then graceful-stop — INERT unless the
    global Happy toggle is ON (so it does nothing by default). Idempotent via the
    registry; serial + capped, so it's housekeeping, not a session supervisor."""
    while not stop_event.wait(240.0):
        if not _happy_enabled():
            continue
        try:
            _happy_register_pass(cap=8)
        except Exception:
            pass


def _claude_launch() -> str:
    """Launcher for the interactive session. With the Happy bridge ON, it's
    `happy` (which IS Claude under Happy — `happy --resume`/`--session-id …`,
    all claude flags pass straight through; NOTE: it's `happy <claude flags>`,
    NOT `happy claude <flags>` — `claude` is not a happy subcommand). Else bare
    `claude`."""
    return _CLAUDE_AGENT.launcher(happy=_happy_enabled())


def _terminal_holder() -> str | None:
    """The detach/reattach session holder to run claude inside, so the session
    survives ttyd WS drops (page refresh). MUST replay the screen on reattach
    (tmux/screen maintain a terminal buffer; abduco does NOT — it leaves a TUI
    black on reattach, so it's deliberately excluded). Optional — None = run
    directly (re-resumes on refresh)."""
    for h in ("tmux", "screen"):
        if shutil.which(h):
            return h
    return None


def _build_tmux_conf() -> str:
    """stray webterminal 的 tmux 配置。mouse ON 让滚轮可滚(**滚轮去向交给 tmux 默认绑定**:
    claude 的 TUI 跑在备用屏[alternate screen]、备用屏没有 scrollback,tmux 默认会把滚轮
    转发给 claude 让它自己滚;shell 提示符才进 copy-mode 翻 tmux 历史。别自己覆盖 WheelUpPane
    强制 copy-mode —— 在备用屏上就是空的 `0/0`,更糟)。复制:裸拖→copy-mode copy-pipe 到系统
    剪贴板;Shift+拖→浏览器原生选区(patched ttyd 复制)。无剪贴板工具→OSC52。history-limit
    50000 防长 TUI 重绘把历史顶掉;window-size smallest 让每个已连接客户端都能看全。
    同一会话常同时挂着宽命令行和窄 Opt-1；largest/latest 都可能让宽客户端接管逻辑
    网格，导致窄工作面只显示左半截。smallest 的代价只是宽端暂时多出空白，不会裁内容。"""
    clip = ("pbcopy" if sys.platform == "darwin"
            else "wl-copy" if shutil.which("wl-copy")
            else "xclip -selection clipboard" if shutil.which("xclip")
            else "")
    lines = ["set -g status off", "set -g mouse on", "set -g escape-time 10",
             "set -g history-limit 50000", "set -g window-size smallest"]
    if clip:
        for tbl in ("copy-mode", "copy-mode-vi"):
            lines.append("bind -T " + tbl + " MouseDragEnd1Pane send-keys -X "
                         "copy-pipe-and-cancel " + shlex.quote(clip))
    else:
        lines.append("set -g set-clipboard on")
    return "\n".join(lines) + "\n"


def _ensure_tmux_conf() -> None:
    """写 tmux 配置文件(变了才写),供 `tmux -f` 在【新建会话】时加载。
    **绝不 source 进正在跑的 tmux 服务器** —— run-real 用的是真实 socket "stray",和生产
    9876 共享同一个 tmux server,dev 侧改服务器全局绑定会污染生产(踩过:滚轮 override 泄漏到
    9876 → 0/0)。要改绑定就改这里的文件、让【新会话】带,别碰活着的会话。"""
    conf = _build_tmux_conf()
    try:
        if (not _TMUX_CONF.exists()) or _TMUX_CONF.read_text() != conf:
            _TMUX_CONF.write_text(conf)
    except Exception:
        pass


def _ensure_tmux_window_size() -> bool:
    """Apply the visible-client sizing contract to a live, socket-scoped server.

    ``-f`` is only read when tmux creates a server, so merely updating the config
    leaves all existing production sessions on the old ``largest`` default.
    Updating this one global window option is safe because every holder on the
    selected ``STRAY_TMUX_SOCKET`` belongs to the same workbench contract; test
    and Docker environments use their own socket.
    """
    tmux = shutil.which("tmux")
    if not tmux:
        return False
    try:
        result = subprocess.run(
            [tmux, "-L", _TMUX_SOCKET, "set-option", "-gw",
            "window-size", "smallest"],
            capture_output=True, timeout=3,
        )
    except Exception:
        return False
    return result.returncode == 0


def _wrap_in_holder(sid: str, inner: str) -> tuple[str, str | None]:
    """Wrap the resume command in a screen-buffering holder so claude survives a
    page refresh: the holder keeps the session AND repaints on reattach, so a
    refresh re-attaches to the SAME claude with its UI intact. Returns
    (command, holder_session_name|None). No holder installed → run `inner`
    directly (re-resumes on refresh; still fully functional — progressive
    enhancement, not required)."""
    # The tmux server outlives individual Cards and retains its original
    # environment. Always clear identity variables before the command's exact
    # exports run; otherwise a resumed long-lived Card can emit hooks carrying
    # the token of whichever Card first created the tmux server.
    inner = _clear_terminal_identity(inner)
    h = _terminal_holder()
    name = "stray-" + sid[:8]
    if _happy_enabled():
        # DD-040: happy refuses / misbehaves when it sees it's inside tmux ($TMUX
        # set). Unset it so happy runs claude DIRECTLY in this one stray tmux
        # holder (it does NOT spawn its own tmux interactively — useTmux is gated
        # on TMUX_SESSION_NAME, unset here). Result: single tmux, so scroll/copy/
        # send-keys behave exactly like a normal stray terminal.
        # Prepend the resolved happy bin dir to PATH too: the ttyd shell is a
        # `bash -lc` whose PATH (inherited from the launchd-managed serve) lacks
        # nvm, so a bare `happy` would be 'command not found'. _happy_path_prefix
        # puts happy + node back on PATH; empty string when happy isn't installed.
        inner = _happy_path_prefix() + "unset TMUX TMUX_PANE; " + inner
    if h == "tmux":
        # 写 tmux 配置文件供 -f 在新会话加载(鼠标/历史/复制;滚轮交给 tmux 默认)。
        # live server 只同步 window-size 这一项；不 source 鼠标/复制绑定。
        _ensure_tmux_conf()
        _ensure_tmux_window_size()
        return ("tmux -L " + _TMUX_SOCKET + " -f " + shlex.quote(str(_TMUX_CONF))
                + " new-session -A -s " + shlex.quote(name)
                + " bash -lc " + shlex.quote(inner), h)
    if h == "screen":
        # -d -R: attach-or-create; -e ^Tt remaps the command key off Ctrl-a
        # (which a TUI uses for beginning-of-line) to Ctrl-t so screen doesn't
        # swallow it. Fallback only — tmux is preferred + better tested.
        return ("screen -e ^Tt -d -R -S " + shlex.quote(name)
                + " bash -lc " + shlex.quote(inner), h)
    return (inner, None)


_TTYD_WEBLINK_LOAD_RE = re.compile(
    r"([A-Za-z_$][\w$]*)\.loadAddon\(new ([A-Za-z_$][\w$]*)\.WebLinksAddon\)"
)


def _patch_ttyd_weblink_handler(html: str) -> tuple[str, bool]:
    """Route xterm WebLinksAddon activation through the embedding cockpit.

    Stock ttyd calls window.open inside its iframe. That works in a normal tab,
    but Tauri does not forward iframe popups to the system browser. Keep the
    standalone behavior and postMessage only when embedded.
    """
    def repl(m):
        term, addon = m.group(1), m.group(2)
        handler = ("function(_e,u){if(!/^https?:\\/\\//i.test(u||''))return;"
                   "if(window.parent&&window.parent!==window){"
                   "window.parent.postMessage({type:'stray-open-external',url:u},'*');"
                   "}else{window.open(u,'_blank','noopener');}}")
        return f"{term}.loadAddon(new {addon}.WebLinksAddon({handler}))"
    patched, n = _TTYD_WEBLINK_LOAD_RE.subn(repl, html, count=1)
    return patched, bool(n)


def _ttyd_server_args(ttyd: str, port: int) -> list[str]:
    """Common embedded ttyd transport options."""
    return [ttyd, "-p", str(port), "-i", "127.0.0.1", "-W"]


def _ttyd_terminal_options(title: str) -> list[str]:
    """Common xterm options for every embedded ttyd launch path.

    A controlled same-PTY workload in DD-052 found DOM more responsive for long
    Agent transcripts in both WebKit and Chromium.  Selection and clipboard
    remain renderer-independent, so Canvas/WebGL stay available as explicit
    diagnostic overrides without becoming separate launch paths.
    """
    renderer = _ttyd_renderer()
    return [
        "-t", "titleFixed=" + title,
        "-t", "rendererType=" + renderer,
        "-t", "rightClickSelectsWord=true",
    ]


def _ttyd_renderer() -> str:
    """Return the one configured renderer for every newly-created adapter."""
    renderer = (os.environ.get("STRAY_TTYD_RENDERER") or "dom").strip().lower()
    return renderer if renderer in {"canvas", "dom", "webgl"} else "dom"


def _ttyd_patched_index():
    """Path to a cached copy of ttyd's index.html with embedded input fixes.

    ttyd is proxied at /term and keeps its own copy behavior. Stray handles
    explicit keyboard/context-menu copy and paste. A second copy-on-select
    handler must not focus a fallback textarea during a drag: that can steal
    the xterm selection and snap its viewport to the prompt.

    ttyd's index is a single self-contained file, so we fetch it once from a
    throwaway ttyd, inject the script, cache it, and pass it via `-I`. Regenerated
    when the ttyd version OR our patch revision changes. Any failure → None
    (caller launches ttyd without -I, unchanged behavior)."""
    ttyd = shutil.which("ttyd")
    if not ttyd:
        return None
    out = CACHE_DIR / "ttyd-index.html"
    stamp = CACHE_DIR / "ttyd-index.ver"
    # bump when the injected script below changes, so an old cache regenerates
    # even on the same ttyd version
    PATCH_REV = "14-restore-terminal-input-listeners"
    try:
        r = subprocess.run([ttyd, "--version"], capture_output=True, text=True)
        ver = (r.stdout + r.stderr).strip() + "|" + PATCH_REV
    except Exception:
        ver = "|" + PATCH_REV
    try:
        if out.exists() and stamp.exists() and stamp.read_text().strip() == ver:
            return str(out)
    except Exception:
        pass
    import socket as _socket, urllib.request as _ureq
    proc = None
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        s = _socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        proc = subprocess.Popen([ttyd, "-p", str(port), "-i", "127.0.0.1", "bash", "-lc", "sleep 6"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        time.sleep(0.6)
        html = _ureq.urlopen(f"http://127.0.0.1:{port}/", timeout=3).read().decode("utf-8", "replace")
        html, _ = _patch_ttyd_weblink_handler(html)
        number_row_guard = (
            REPO_ROOT / "bin" / "ttyd-number-row-guard.js"
        ).read_text()
        inject = (
            "<script>(function(){"
            # DD-040: copy must work from a REMOTE browser too. navigator.clipboard
            # only exists in a secure context (https/localhost) — on a phone/PC at
            # http://<host>:9876 it's undefined, so we fall back to a hidden-textarea
            # execCommand('copy'). That's allowed now because the terminal iframe is
            # SAME-ORIGIN via the /term proxy (it used to be a cross-origin random
            # port, where execCommand was blocked).
            "function fb(t){try{var a=document.createElement('textarea');a.value=t;"
            "a.style.position='fixed';a.style.top='0';a.style.opacity='0';"
            "document.body.appendChild(a);a.focus();a.select();"
            "try{document.execCommand('copy');}catch(e){}document.body.removeChild(a);}catch(e){}}"
            "function cp(t){if(!t)return;try{if(navigator.clipboard&&navigator.clipboard.writeText){"
            "navigator.clipboard.writeText(t).catch(function(){fb(t);});return;}}catch(e){}fb(t);}"
            # Poll briefly until window.term exists. Do not add a second
            # onSelectionChange copy handler: its textarea fallback steals focus.
            "var n=0;(function h(){var t=window.term;"
            "if(t&&t.attachCustomKeyEventHandler){"
            # ⌘C (or Ctrl-Shift-C) WITH a selection → copy + swallow, so it doesn't
            # reach the app. Plain Ctrl-C (no selection, or no shift) falls through to
            # claude as SIGINT — interrupt must keep working.
            "t.attachCustomKeyEventHandler(function(e){"
            "if(e.type==='keydown'&&e.key==='Escape'&&!e.metaKey&&!e.ctrlKey&&!e.altKey){"
            "var now=Date.now();if(!window.__strayEscAt||now-window.__strayEscAt>750){"
            "window.__strayEscAt=now;if(window.parent&&window.parent!==window){"
            "window.parent.postMessage({type:'stray-turn-interrupt-candidate'},'*');}}}"
            "if(e.type==='keydown'&&(e.metaKey||(e.ctrlKey&&e.shiftKey))&&(e.key==='c'||e.key==='C')){"
            "var s='';try{s=t.getSelection();}catch(_){}if(s){cp(s);return false;}}"
            "return true;});"
            "return;}"
            "if(n++<200)setTimeout(h,50);})();"
            # right-click on a selection copies it too (the native menu can't see
            # xterm's own selection, so wire it manually) and is otherwise suppressed.
            "window.addEventListener('contextmenu',function(e){"
            "try{var t=window.term,s=t&&t.getSelection&&t.getSelection();if(s)cp(s);}catch(_){}"
            "e.preventDefault();},true);"
            # DD-040 paste-IN: own the paste event so it works from a REMOTE browser.
            # We read the text straight off the native paste event (no
            # navigator.clipboard → fine on insecure http) and feed it via
            # term.paste(); capture + stopImmediatePropagation so xterm's own
            # handler doesn't also fire (no double paste). Ctrl-V / Shift-Insert /
            # Win+V→Enter all dispatch this event onto the focused terminal.
            "window.addEventListener('paste',function(e){"
            "try{var d=(e.clipboardData||window.clipboardData);var t=d&&d.getData('text');"
            "if(t&&window.term&&window.term.paste){window.term.paste(t);"
            "e.preventDefault();e.stopImmediatePropagation();}}catch(_){}"
            "},true);"
            # 修「中文全角标点 / Shift+符号 要按两次」(根因实测 2026-07-13):IME 直插标点走
            # `input`(insertText)提交,常在【按住的 Shift】未抬起时触发 → xterm 的 _inputEvent
            # 看到 _keyDownSeen===true(Shift keydown 置位、keyup 未到)→ (!composed||!_keyDownSeen)
            # 闸门跳过该字 → 丢 → 被迫按两次。非 shift 标点在打字快(前键未抬)时同样丢。我们在
            # document 捕获阶段(早于 xterm 的 textarea 监听)自己把提交的字用 term.input() 直送
            # PTY,并 stopImmediatePropagation 掐掉 xterm 那条会丢/重的 _inputEvent,恰好一次。
            # 只接管 xterm helper textarea 上、非组合、insertText 的提交;组合/粘贴/普通 ASCII
            # (keydown 已 preventDefault、根本不发 input)都不受影响。term.input 是公有 API。
            "document.addEventListener('input',function(e){try{"
            "var ta=e.target;if(!ta||!ta.classList||!ta.classList.contains('xterm-helper-textarea'))return;"
            "if(e.isComposing||e.inputType!=='insertText'||!e.data)return;"
            # 只接管【含非 ASCII 的提交】(中文全角标点 ，。（）… 走 input 直插、xterm 会丢)。
            # 纯 ASCII(空格 / 英文字母标点)keydown 在 input 之前,xterm 的 _keyDownSeen 去重
            # 本就正确(keydown 送、input 跳过)—— 若也接管就会【双送】(用户 2026-07-14:空格
            # 变两个)。故纯 ASCII 一律交回 xterm 原生,别插手。
            "if(!/[^\\x00-\\x7F]/.test(e.data))return;"
            "var t=window.term;if(!t||!t.input)return;"
            "t.input(e.data,true);try{ta.value='';}catch(_){}"
            "e.stopImmediatePropagation();"
            "}catch(_){}},true);"
            "})();</script>"
            f"<script>{number_row_guard}</script>")
        html = html.replace("</body>", inject + "</body>", 1) if "</body>" in html else html + inject
        out.write_text(html)
        stamp.write_text(ver)
        return str(out)
    except Exception:
        return None
    finally:
        if proc is not None:
            try: proc.terminate()
            except Exception: pass


def _holder_attach_command(ent: dict) -> str | None:
    """Build an attach-only command; never starts a second Agent driver."""
    holder = (ent or {}).get("holder")
    name = str((ent or {}).get("name") or "")
    if not name:
        return None
    if holder == "tmux":
        _ensure_tmux_conf()
        if ent.get("kind") == "fork":
            return "tmux -L " + shlex.quote(_TMUX_SOCKET) + " attach-session -t " + shlex.quote(name)
        return (
            "tmux -L " + _TMUX_SOCKET + " -f " + shlex.quote(str(_TMUX_CONF))
            + " new-session -A -s " + shlex.quote(name)
        )
    if holder == "screen":
        return "screen -e ^Tt -d -R -S " + shlex.quote(name)
    return None


def _spawn_holder_adapter(ttyd: str, identity: str, ent: dict) -> dict:
    """Replace only ttyd while preserving the existing live holder/Agent."""
    attach = _holder_attach_command(ent)
    if not attach:
        raise RuntimeError("live terminal holder cannot be reattached")
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    args = [
        *_ttyd_server_args(ttyd, port),
        "-b", f"/term/{identity}",
        *_ttyd_terminal_options(identity[:8]),
        *_ttyd_look(),
    ]
    idx = _ttyd_patched_index()
    if idx:
        args += ["-I", idx]
    args += ["bash", "-lc", attach]
    reserved = _reserve_terminal_adapter(identity, {
        **ent,
        "based": True,
        "reattached": True,
        "route_key": identity,
    }, port)
    try:
        proc = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={k: v for k, v in os.environ.items() if not k.startswith("ZELLIJ")},
            start_new_session=True,
        )
        return _publish_terminal_adapter(identity, reserved, proc)
    except Exception:
        _discard_terminal_reservation(identity, reserved, keep_holder=True)
        raise


def _agent_for_sid(sid: str) -> "object":
    """The Agent that drives this session (claude / codex). Source of truth is
    the extract json's `agent` once extraction has run.  Before that, a new
    Codex card already has a real rollout + sid but only exists in the created
    registry.  Falling straight to Claude in that window makes both the
    existence guard and resume command wrong. Used so the terminal resumes
    with the RIGHT CLI — `codex resume` vs `claude --resume`."""
    try:
        name = json.loads((CACHE_DIR / "sessions" / f"{sid}.json").read_text()).get("agent")
    except Exception:
        name = None
    if not name:
        try:
            doc = _created.load(str(CREATED_JSON)) if _created is not None else {}
            name = next((e.get("agent") for e in doc.values()
                         if isinstance(e, dict) and e.get("sid") == sid), None)
        except Exception:
            name = None
    if not name:
        try:
            store = _control_store()
            candidates = store.session_transcript_candidates(sid) if store else []
            name = next((candidate.get("agent") for candidate in candidates
                         if candidate.get("agent")), None)
        except Exception:
            name = None
    # Wild Codex sessions (started outside stray) have no created entry.  A
    # rollout is still stronger evidence than the legacy Claude default.
    if not name:
        try:
            if _agent.agent_for_identity("codex").transcript.find_session(sid) is not None:
                name = "codex"
        except Exception:
            pass
    return _agent.agent_for_identity(name)


def _codex_config_provider() -> str:
    """model_provider from the CURRENT ~/.codex/config.toml (default openai).
    A codex rollout records the provider it was CREATED with; if that provider
    was later removed from config (e.g. the user switched off a custom router),
    `codex resume` fails "Model provider X not found" and the terminal [exited].
    Overriding resume with today's provider makes old sessions resumable."""
    try:
        import re
        home = os.environ.get("CODEX_HOME") or os.path.expanduser("~/.codex")
        txt = open(os.path.join(home, "config.toml")).read()
        m = re.search(r'^\s*model_provider\s*=\s*"([^"]+)"', txt, re.M)
        if m:
            return m.group(1)
    except Exception:
        pass
    return "openai"


def _session_jsonl_exists(sid: str) -> bool:
    """Does this session have an on-disk conversation yet? Resume hard-fails
    ("No conversation found", ttyd shows [exited]) when it doesn't. Agent-aware:
    codex rollouts live in a different (date-sharded) tree than claude's."""
    try:
        # Extraction records the exact transcript path.  In the steady state
        # this avoids recursively globbing the entire Codex rollout tree for
        # every compatibility entry on every dashboard read.
        source_file = _session_jsonl_path(sid)
        if source_file and os.path.isfile(source_file):
            return True
    except Exception:
        pass
    try:
        ag = _agent_for_sid(sid)
        if ag.name == "codex":
            return ag.transcript.find_session(sid) is not None
        return any(PROJECTS_DIR.glob(f"*/{sid}.jsonl"))
    except Exception:
        return False


def _resume_cwd_for(sid: str) -> str:
    """The cwd `claude --resume <sid>` MUST run from. claude resolves a session
    by the project dir derived from the *current* cwd, and a session's jsonl is
    stored under the project dir of its START cwd. session_locations.json records
    the *latest* cwd — if the user cd'd into a subdir mid-session, that subdir
    resolves to a different project and `--resume` fails with "No conversation
    found". So read the authoritative cwd from the session's own jsonl (its
    first `cwd` entry == its project dir); fall back to session_locations."""
    try:
        for f in PROJECTS_DIR.glob(f"*/{sid}.jsonl"):
            try:
                with f.open(encoding="utf-8") as fh:
                    for line in fh:
                        try:
                            c = json.loads(line).get("cwd")
                        except Exception:
                            continue
                        if c:
                            return c
            except Exception:
                pass
    except Exception:
        pass
    try:
        loc = (json.loads(LOCATIONS_JSON.read_text()).get("by_session_id", {})
               .get(sid) or {}).get("cwd")
        if loc:
            return loc
    except Exception:
        pass
    # New Codex cards are resumable before extract.py has emitted
    # cache/sessions/<sid>.json. Their creation registry already has the exact
    # cwd, so do not require the extraction pipeline merely to open a terminal.
    try:
        doc = _created.load(str(CREATED_JSON)) if _created is not None else {}
        for ent in doc.values():
            if isinstance(ent, dict) and ent.get("sid") == sid:
                # Sub-card creation records the parent checkout as ``cwd`` and
                # the isolated checkout separately as ``worktree_path``. When
                # no newer session-location observation exists, resuming and
                # Git enrichment must stay in that worktree rather than falling
                # back to the parent/main checkout.
                return ent.get("worktree_path") or ent.get("cwd") or ""
    except Exception:
        pass
    # DD-045: codex sessions aren't in claude's projects/ or session_locations.
    # Their cwd lives in the extract json (session_meta.cwd). Reading it here lets
    # the terminal `cd` into the right dir, so `codex resume` doesn't prompt
    # "which working directory" (and file ops land in the real project).
    try:
        return json.loads(
            (CACHE_DIR / "sessions" / f"{sid}.json").read_text()).get("cwd") or ""
    except Exception:
        return ""


try:
    import _worktree  # DD-022-A: mechanical worktree/branch from cwd (serve.py is in bin/)
except Exception:
    _worktree = None
try:
    import _resources  # DD-026: mechanical url resolution (backfill + reconstruct)
except Exception:
    _resources = None
try:
    import _status_refresh  # DD-035 S2: live status via a1/gh provider adapters
except Exception:
    _status_refresh = None
try:
    import _created  # DD-030: unified created-cards registry (取代 pending+subcards)
except Exception:
    _created = None
try:
    import _merge  # DD-031: sub-card merge-closure orchestration
except Exception:
    _merge = None
MERGE_JOBS_JSON = CACHE_DIR / "merge-jobs.json"
# DD-025/030/031 sub-card + merge HTTP handlers live in their own module (the
# hottest change surface — kept out of serve.py so parallel sub-cards stop
# colliding here). The mixin reads serve's globals through install().
import _subcard_api
import _chat  # the global '闲聊' resident session (never carded) — see _chat.py
import _agent  # DD-045 Phase 0: the Agent seam (CLI flags / footer / headless).
# Hard dependency, exactly like _subcard_api above — if the seam is broken the
# server should fail to start, not silently keep running old hardcoded strings.
_CLAUDE_AGENT = _agent.ClaudeAgent()
import _cards  # DD-046: card-identity registry (card id ⊥ session id). Hard dep.
CARDS_JSON = CACHE_DIR / "cards.json"


class _LiveGlobals:
    """serve's globals as a live attribute view. Equivalent to handing over
    the module object, but also works when serve.py is exec'd from an
    importlib spec without a sys.modules entry (how tests load it)."""
    def __getattr__(self, k):
        try:
            return globals()[k]
        except KeyError:
            raise AttributeError(k) from None


_subcard_api.install(_LiveGlobals())
import _fork_api
import _fork_launcher
_fork_api.install(_LiveGlobals())
import _workspace_api
import _resource_inbox
import _resource_inbox_api
import _resource_inbox_runtime
_RESOURCE_MONITOR = None
CREATED_JSON = CACHE_DIR / "created-cards.json"
_RES_JSONL_CACHE: dict = {}    # jsonl_path -> (mtime, text)
_RES_REMOTE_CACHE: dict = {}   # cwd -> (epoch, remote_url)


def _jsonl_text_cached(sid: str) -> str:
    """Full text of a session's jsonl, cached by mtime (for url backfill)."""
    for f in PROJECTS_DIR.glob(f"*/{sid}.jsonl"):
        try:
            mt = f.stat().st_mtime
        except OSError:
            continue
        ent = _RES_JSONL_CACHE.get(str(f))
        if ent and ent[0] == mt:
            return ent[1]
        try:
            txt = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            txt = ""
        # 别把巨型 jsonl 常驻内存(实测单会话 108MB,全部加起来 283MB)。URL 回填现在按
        # artifacts 内容缓存、只在后台跑一次,所以不再需要靠这层挡重读。(用户 2026-07-09)
        if len(txt) <= 25_000_000:
            _RES_JSONL_CACHE[str(f)] = (mt, txt)
        return txt
    return ""


def _remote_for_cwd(cwd: str) -> str:
    """`git -C cwd remote get-url origin`, cached 5 min (for url reconstruct)."""
    if not cwd or _worktree is None:
        return ""
    now = time.time()
    ent = _RES_REMOTE_CACHE.get(cwd)
    if ent and now - ent[0] < 300:
        return ent[1]
    remote = _worktree._git(cwd, "remote", "get-url", "origin") or ""
    _RES_REMOTE_CACHE[cwd] = (now, remote)
    return remote


def _urlless_noise(a) -> bool:
    """丢掉解析后仍无真 URL 的 codereview 噪声(mr/pr 有 ref 却拼不出链接 = 可疑小号,
    点进去 404 又常与真 CR 重复)。**变更单 cr 是例外**:它本就不靠 URL(走
    `a1 app cr get <id>`,id 是 8 位大号),实查会回填可点链接 —— 只清小号 cr iid,
    真号 cr 保留(用户 2026-06-24)。"""
    if not isinstance(a, dict):
        return False
    t = (a.get("type") or "").lower()
    ref = str(a.get("ref_id") or "").strip()
    if not ref or str(a.get("url") or "").startswith("http"):
        return False
    if t in ("mr", "pr"):
        return True
    if t == "cr":                       # 变更单:留真号(≥7 位),清小号 iid
        return not (ref.isdigit() and len(ref) >= 7)
    return False


_RESURL_CACHE: dict = {}          # (sid, arts_key) -> (ts, processed_arts, n)
_RESURL_INFLIGHT: set = set()
_RESURL_GUARD = threading.Lock()
_RESURL_POOL = None


def _arts_key(arts) -> str:
    try:
        return hashlib.md5(json.dumps(arts, sort_keys=True, default=str).encode()).hexdigest()
    except Exception:
        return str(len(arts or []))


def _resurl_refresh_async(sid: str, key, arts_copy) -> None:
    """URL 回填要把会话整份 jsonl 读成文本(实测单次冷启共 283MB!)。绝不能放在请求路径上。
    缓存键改用【artifacts 内容】而非 jsonl mtime —— 活跃会话每轮对话 mtime 都变,老键等于
    每轮重读 108MB。资源不变就永不重算。(用户 2026-07-09:页面像挂了。)"""
    global _RESURL_POOL
    with _RESURL_GUARD:
        if key in _RESURL_INFLIGHT:
            return
        _RESURL_INFLIGHT.add(key)
        if _RESURL_POOL is None:
            from concurrent.futures import ThreadPoolExecutor
            _RESURL_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="resurl")

    def _work():
        try:
            cwd = _resume_cwd_for(sid)
            cnt = _resources.resolve_urls(arts_copy, _jsonl_text_cached(sid),
                                          _remote_for_cwd(cwd))
            kept = [a for a in arts_copy if not _urlless_noise(a)]
            _RESURL_CACHE[key] = (time.time(), kept, cnt)
        except Exception:
            pass
        finally:
            with _RESURL_GUARD:
                _RESURL_INFLIGHT.discard(key)

    try:
        _RESURL_POOL.submit(_work)
    except Exception:
        with _RESURL_GUARD:
            _RESURL_INFLIGHT.discard(key)


def _attach_resource_urls(mindmap: dict) -> int:
    """DD-026: fill missing http urls on collected MR/CR/issue artifacts so they
    stop showing as dead grey chips. Two layers — exact backfill from the session
    transcript, then reconstruct from the repo remote + ref_id. Only cards with a
    url-less, ref_id'd artifact pay the jsonl read. Best-effort, render-time."""
    if _resources is None or not mindmap:
        return 0
    n = 0
    for w in mindmap.get("workspaces", []) or []:
        for init in w.get("initiatives", []) or []:
            arts = init.get("artifacts") or []
            need = any(isinstance(a, dict) and a.get("ref_id")
                       and not str(a.get("url") or "").startswith("http")
                       for a in arts)
            if not need:
                continue
            sids = init.get("sessions") or (
                [init["origin_session"]] if init.get("origin_session") else [])
            if not sids:
                continue
            sid0 = sids[0]
            key = (sid0, _arts_key(arts))
            hit = _RESURL_CACHE.get(key)
            if hit is None:
                _resurl_refresh_async(sid0, key, copy.deepcopy(arts))
                continue                       # 本轮先原样返回,下次就带上 URL 了
            init["artifacts"] = hit[1]
            n += hit[2]
    return n


def _attach_resource_identity(mindmap: dict) -> int:
    """DD-035 S1: canonicalize each artifact's `type` + `identity` from its URL
    grammar at render time, so EXISTING cards (assembled before S1) get the
    cr/deployment label split collapsed and correct types without a re-assemble.
    Runs AFTER _attach_resource_urls (needs the backfilled url to anchor on)."""
    if _resources is None or not mindmap:
        return 0
    n = 0
    for w in mindmap.get("workspaces", []) or []:
        for init in w.get("initiatives", []) or []:
            n += _resources.canonicalize_all(init.get("artifacts") or [])
    return n


# --------------------------------------------------------------------------- #
# DD-035 S2 — live status refresh (a1/gh provider adapters)
# --------------------------------------------------------------------------- #

RESOURCE_STATUS_JSON = CACHE_DIR / "resource-status.json"
RESOURCE_EVENTS_JSON = CACHE_DIR / "resource-events.json"   # DD-035 S4 transition ledger
# DD-035: background poll. The cockpit's value is catching state changes you
# DIDN'T go looking for (a CR comes back for review → the band rises while you're
# elsewhere), so we refresh proactively on a timer rather than only on-view.
# Kept lean: only two "free" optimizations survive — terminal resources are never
# re-queried, and errored ones back off — everything else is just the interval.
_RES_POLL_FOREGROUND_INTERVAL = 30.0   # currently open work surface
_RES_POLL_BACKGROUND_INTERVAL = 180.0  # other active cards on the board
_RES_POLL_IDLE_PAUSE = 7200.0     # pause polling if nobody's opened the dashboard in 2h
_RES_POLL_FOREGROUND_TTL = 25.0   # leave margin before the next 30s sweep
_RES_POLL_BACKGROUND_TTL = 170.0  # leave margin before the next 3 min sweep
_RES_POLL_ACTIVE_DAYS = 30.0      # skip resources on cards untouched > 30 days
_RES_POLL_BUDGET = 60             # per-cycle safety cap (well above the typical ~30 non-terminal)
_DASHBOARD_LAST_VIEW = [0.0]      # wall-clock of the last /api/data render (drives idle-pause)
_DELIVERY_MAP_VIEW_TTL = 75.0      # 30s browser poll + bounded scheduling jitter
_DELIVERY_MAP_VIEWS: dict[str, float] = {}
_DELIVERY_MAP_VIEWS_LOCK = threading.Lock()


def _mark_delivery_map_view(root_id: str, now_ts: float | None = None) -> None:
    """Remember a work-surface projection without making the browser authority."""
    root_id = str(root_id or "")
    if not root_id:
        return
    with _DELIVERY_MAP_VIEWS_LOCK:
        _DELIVERY_MAP_VIEWS[root_id] = time.time() if now_ts is None else now_ts


def _recent_delivery_roots(active_root_ids: set[str], *,
                           now_ts: float | None = None) -> set[str]:
    """Return roots whose Delivery Map is still being polled by an open surface."""
    now_ts = time.time() if now_ts is None else now_ts
    with _DELIVERY_MAP_VIEWS_LOCK:
        stale = [
            root_id for root_id, viewed_at in _DELIVERY_MAP_VIEWS.items()
            if root_id not in active_root_ids
            or now_ts - viewed_at > _DELIVERY_MAP_VIEW_TTL
        ]
        for root_id in stale:
            _DELIVERY_MAP_VIEWS.pop(root_id, None)
        return set(_DELIVERY_MAP_VIEWS) & active_root_ids


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_resource_status() -> dict:
    try:
        d = json.loads(RESOURCE_STATUS_JSON.read_text())
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_resource_status(sidecar: dict) -> None:
    _atomic_write_json(RESOURCE_STATUS_JSON, sidecar)


def _load_resource_events() -> dict:
    try:
        d = json.loads(RESOURCE_EVENTS_JSON.read_text())
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_resource_events(ledger: dict) -> None:
    _atomic_write_json(RESOURCE_EVENTS_JSON, ledger)


def _atomic_write_json(path, obj) -> None:
    try:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1))
        os.replace(tmp, path)
    except Exception:
        pass


def _run_status_cli(argv: list) -> str:
    """Run an a1/gh status query. Raises on non-zero so run_sweep records the
    error (404/auth/timeout) and backs off — never crashes the sweep."""
    p = subprocess.run(argv, capture_output=True, text=True, timeout=10)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout or "nonzero exit").strip()[:200])
    return p.stdout


def _resource_status_sweep(mindmap: dict, budget: int = 60,
                           force_artifacts: list = None,
                           ttl_sec: float = None, active_days: float = None,
                           allowed_identities: set[str] | None = None) -> list:
    """One refresh pass. Holds the sidecar lock for the whole read-run-write so
    the manual button and the background poll can't clobber each other."""
    if _status_refresh is None:
        return []
    now_ts = time.time()
    providers = _status_refresh.default_providers()
    which = lambda cli: shutil.which(cli) is not None
    with _cache_lock("resource-status"):
        sidecar = _load_resource_status()
        if force_artifacts is not None:
            # manual ⟳: ignore TTL (user asked now). Query non-terminal resources
            # (status may have moved) AND any still-urlless one (so a settled-but-
            # urlless 发布单 gets its clickable link backfilled).
            def _worth(a):
                if not a.get("identity"):
                    return False
                if _status_refresh.effective_status(a, sidecar) \
                        not in _status_refresh.REFRESH_TERMINAL:
                    return True
                return not (a.get("url") or "").strip().lower().startswith("http")
            due = [a for a in force_artifacts if _worth(a)]
        else:
            due = [a for _, a in _status_refresh.collect_due(
                mindmap, sidecar, now_ts,
                ttl_sec if ttl_sec is not None else _RES_POLL_BACKGROUND_TTL,
                active_days if active_days is not None else _RES_POLL_ACTIVE_DAYS)]
            if allowed_identities is not None:
                due = [
                    artifact for artifact in due
                    if str(artifact.get("identity") or "") in allowed_identities
                ]
        events = _status_refresh.run_sweep(
            due, providers, run=_run_status_cli, now_iso=_now_iso(),
            sidecar=sidecar, which=which, budget=budget)
        _save_resource_status(sidecar)
        if events:                                  # DD-035 S4: persist transitions
            ledger = _status_refresh.merge_events(_load_resource_events(), events)
            _save_resource_events(ledger)
    return events


def _attach_resource_events(mindmap: dict) -> int:
    """DD-035 S4 render overlay: hang each card's unacked status-transition events
    off init['resource_events'] so the cockpit can surface 『CR 评审通过』etc."""
    if _status_refresh is None or not mindmap:
        return 0
    return _status_refresh.attach_events(mindmap, _load_resource_events())


def _attach_resource_status(mindmap: dict) -> int:
    """DD-035 S2 render overlay: stamp each artifact with its live (sidecar)
    status, beating the stale session-text value. Pure read — no CLI here."""
    if _status_refresh is None or not mindmap:
        return 0
    count = _status_refresh.apply_status(mindmap, _load_resource_status())
    store = _control_store()
    if store is not None:
        _resource_inbox.Inbox(store).overlay(mindmap)
    return count


def _load_parked() -> dict:
    """DD-038: read cache/parked.json (user-pressed 挂起 state). Best-effort."""
    try:
        d = json.loads(PARKED_JSON.read_text())
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _attach_parked(mindmap: dict) -> int:
    """DD-038 render overlay: stamp init['parked_until'] / ['parked_note'] /
    ['parked_at'] from cache/parked.json onto matching cards. This is user-state
    classify never writes, so a user-pressed 挂起 survives every Layer-2 rebuild.
    Matches by id OR any shared session, so a re-minted card id keeps its flag."""
    if not mindmap:
        return 0
    entries = _load_parked().get("parked") or []
    if not entries:
        return 0
    n = 0
    for ws in mindmap.get("workspaces", []) or []:
        for init in (ws.get("initiatives") or []):
            iid = init.get("id")
            sids = set(init.get("sessions") or [])
            for e in entries:
                if not isinstance(e, dict):
                    continue
                if e.get("id") == iid or (sids & set(e.get("sessions") or [])):
                    init["parked_until"] = e.get("wake_at")
                    init["parked_note"] = e.get("note") or ""
                    init["parked_at"] = e.get("parked_at")
                    n += 1
                    break
    return n


def _attach_dimmed(mindmap: dict) -> int:
    """Manual '降为闲置' overlay (用户 2026-06-22): stamp init['dimmed_at'] from
    cache/parked.json's `dimmed` list onto matching cards. Distinct from 挂起 — no
    wake time; it just means '这张卡现在不重要', so bandFor drops it to 闲置 (overriding
    等你/待看/awaiting). It AUTO-EXPIRES on re-engagement: bandFor ignores it once the
    card has activity newer than dimmed_at, so a card you pick back up returns to its
    real band on its own. Same override file/lock as parked → survives every rebuild."""
    if not mindmap:
        return 0
    entries = _load_parked().get("dimmed") or []
    if not entries:
        return 0
    n = 0
    for ws in mindmap.get("workspaces", []) or []:
        for init in (ws.get("initiatives") or []):
            iid = init.get("id")
            sids = set(init.get("sessions") or [])
            for e in entries:
                if not isinstance(e, dict):
                    continue
                if e.get("id") == iid or (sids & set(e.get("sessions") or [])):
                    init["dimmed_at"] = e.get("dimmed_at")
                    n += 1
                    break
    return n


def _summarize_inbox_changes(prompt):
    agent = _background_worker()
    import _agent
    envelope, text, rc, duration = _agent.run_worker(agent, prompt, timeout=60, budget="0.08")
    from _cost_log import log_cost
    log_cost(layer="resource-inbox", envelope=envelope, duration_s=duration,
             session_id=None, model=agent.worker_model(), ok=rc == 0)
    if rc != 0:
        raise RuntimeError("inbox explanation failed")
    return text


def _resource_poll_loop(stop_event: threading.Event) -> None:
    """Refresh foreground delivery facts at 30s and other active facts at 3m."""
    if _status_refresh is None:
        return
    last_background_sweep = 0.0
    first = True
    while first or not stop_event.wait(_RES_POLL_FOREGROUND_INTERVAL):
        first = False
        if stop_event.is_set():
            break
        try:
            now_ts = time.time()
            try:
                mm = _canonical_card_mindmap(json.loads(DASHBOARD_JSON.read_text()))
            except (OSError, ValueError):
                mm = {}
            _attach_resource_urls(mm)
            _attach_resource_identity(mm)
            inbox_identities = set()
            if _RESOURCE_MONITOR is not None and _owns_terminal_registry():
                foreground = _delivery_map.current_provider_identities(
                    CACHE_DIR, active_root_ids=_recent_delivery_roots({
                        c['id'] for c in _control_store().cards() if c['work_state'] == 'active'}))
                _RESOURCE_MONITOR.tick(mm, foreground)
                inbox_identities = _RESOURCE_MONITOR.inbox.tracked_identities()
            if now_ts - _DASHBOARD_LAST_VIEW[0] > _RES_POLL_IDLE_PAUSE:
                continue                           # only legacy resource polling pauses
            _attach_resource_urls(mm)              # backfill urls
            _attach_resource_identity(mm)          # canonical identity + deploy app_id
            store = _control_store()
            active_roots = {
                str(card.get("id") or "") for card in (store.cards() if store else [])
                if not card.get("parent_id")
                and str(card.get("work_state") or "active") == "active"
            }
            foreground_roots = _recent_delivery_roots(
                active_roots, now_ts=now_ts)
            evs = []
            remaining_budget = _RES_POLL_BUDGET
            if foreground_roots:
                foreground_identities = _delivery_map.current_provider_identities(
                    CACHE_DIR, active_root_ids=foreground_roots)
                foreground_budget = min(
                    remaining_budget, len(foreground_identities))
                if foreground_budget:
                    evs.extend(_resource_status_sweep(
                        mm, budget=foreground_budget,
                        ttl_sec=_RES_POLL_FOREGROUND_TTL,
                        allowed_identities=foreground_identities - inbox_identities))
                    remaining_budget -= foreground_budget
            if now_ts - last_background_sweep >= _RES_POLL_BACKGROUND_INTERVAL:
                background_roots = active_roots - foreground_roots
                if background_roots and remaining_budget:
                    background_identities = _delivery_map.current_provider_identities(
                        CACHE_DIR, active_root_ids=background_roots)
                    evs.extend(_resource_status_sweep(
                        mm, budget=remaining_budget,
                        ttl_sec=_RES_POLL_BACKGROUND_TTL,
                        allowed_identities=background_identities - inbox_identities))
                last_background_sweep = now_ts
            if evs:
                print(f"[resource-poll] {len(evs)} status transition(s)")
        except Exception as error:
            print(f"[resource-poll] {str(error)[:240]}", file=sys.stderr)


_CODELOC_CACHE: dict = {}     # sid -> (ts, code_location|None, merge_status|None)
_CODELOC_TTL = 120.0          # 每张卡的 git 成本 ~2min 一次(原 12s:三个界面轮询 /api/data,
                              # 每 12s 就为 ~26 张卡 fork git,实测 /api/data 飙到 3~6s,
                              # 页面看着就是「挂了」。分支/merge 状态最多滞后 2 分钟,值。
                              # 用户 2026-07-09:整个页面像挂了一样,刷新刷不出来。
_CODELOC_ACTIVE_TTL = 2.5     # 仅显式 active workbench 使用；live/SSE 读路径不调度 Git
_CODELOC_INFLIGHT: set = set()
_CODELOC_NOTIFY: set = set()    # targeted refreshes that should wake the UI on completion
_CODELOC_EVENT_SEQ = [0]
_CODELOC_GUARD = threading.Lock()
_CODELOC_POOL = None


def _codeloc_refresh_async(sid: str) -> None:
    """Compute one card's code_location/merge_status OFF the request path.
    Deduped per sid; bounded worker pool so a cold board can't fork 26 gits at once."""
    global _CODELOC_POOL
    with _CODELOC_GUARD:
        if sid in _CODELOC_INFLIGHT:
            return
        _CODELOC_INFLIGHT.add(sid)
        if _CODELOC_POOL is None:
            from concurrent.futures import ThreadPoolExecutor
            _CODELOC_POOL = ThreadPoolExecutor(max_workers=2,
                                               thread_name_prefix="codeloc")

    def _work():
        computed = False
        cl = None
        ms = None
        try:
            cwd = _resume_cwd_for(sid)
            cl = _worktree.code_location_for_cwd(cwd) if cwd else None
            if cl and cl.get("is_worktree") and cl.get("main_repo") and cl.get("branch"):
                try:
                    target = ""
                    if _created is not None:
                        target = _created.base_branch_for(
                            _created.load(str(CREATED_JSON)), sid=sid,
                            worktree=cl.get("worktree") or "")
                    ms = _worktree.merge_status(cl["main_repo"], cl["worktree"],
                                                cl["branch"], target_branch=target,
                                                force=True) or None
                except Exception:
                    ms = None
            computed = True
        except Exception:
            pass
        finally:
            with _CODELOC_GUARD:
                changed = False
                if computed:
                    previous = _CODELOC_CACHE.get(sid)
                    changed = (previous is None
                               or previous[1] != cl or previous[2] != ms)
                    _CODELOC_CACHE[sid] = (time.time(), cl, ms)
                _CODELOC_INFLIGHT.discard(sid)
                notify = sid in _CODELOC_NOTIFY
                _CODELOC_NOTIFY.discard(sid)
                if changed and notify:
                    _CODELOC_EVENT_SEQ[0] += 1

    try:
        _CODELOC_POOL.submit(_work)
    except Exception:
        with _CODELOC_GUARD:
            _CODELOC_INFLIGHT.discard(sid)


def _request_codeloc_refresh(sid: str, max_age: float = 0.0) -> bool:
    """Schedule one sid's git enrichment when its cached value is old enough.

    The stale value remains available while the bounded worker refreshes it, so
    a hook/current-workbench signal never makes the badge disappear and never
    blocks /api/data. Returns whether a refresh was requested (inflight dedupe
    still applies inside _codeloc_refresh_async)."""
    sid = str(sid or "").strip()
    if not sid:
        return False
    hit = _CODELOC_CACHE.get(sid)
    if hit is not None and time.time() - hit[0] < max(0.0, max_age):
        return False
    with _CODELOC_GUARD:
        _CODELOC_NOTIFY.add(sid)
    _codeloc_refresh_async(sid)
    return True


def _request_repo_codeloc_refresh(main_repo: str, *extra_sids: str) -> int:
    """Refresh cached cards belonging to one repo after a merge/landing.

    Iterating the in-memory cache is cheap; only matching sids fork git. This
    catches both the sub-card and the target/main card without a cold-board scan.
    """
    targets = {str(s) for s in extra_sids if s}
    if main_repo:
        for sid, hit in list(_CODELOC_CACHE.items()):
            cl = hit[1] if hit else None
            if cl and cl.get("main_repo") == main_repo:
                targets.add(sid)
    for sid in targets:
        _request_codeloc_refresh(sid, 0.0)
    return len(targets)


def _attach_code_location(mindmap: dict) -> int:
    """DD-022-A: set init['code_location'] = {worktree, branch, is_worktree, main_repo}
    mechanically from each card's session cwd (git, cached) — replaces AI-guessed
    worktree/branch. Best-effort; absent git / non-repo cwd just leaves it unset.

    DD-040: this is the heaviest part of /api/data — per-card git (code_location +
    merge_status). The inner merge_status memo thrashes when worktree tips churn
    (active sessions commit constantly), so /api/data spiked to ~7s on every 3s
    poll and piled up. A short per-sid TTL cache bounds it: each card's git runs at
    most once per _CODELOC_TTL; steady-state /api/data drops to sub-second."""
    if _worktree is None or not mindmap:
        return 0
    n = 0
    now = time.time()
    workspace_summaries = _workspace_api.service(_control_store()).summaries() if _control_store() else {}
    for w in mindmap.get("workspaces", []) or []:
        for init in w.get("initiatives", []) or []:
            if init.get("id") in workspace_summaries:
                init["workspace"] = workspace_summaries[init["id"]]
                init.pop("merge_status", None)
            sids = init.get("sessions") or (
                [init["origin_session"]] if init.get("origin_session") else [])
            if not sids:
                continue
            sid0 = sids[0]
            hit = _CODELOC_CACHE.get(sid0)
            # NEVER block /api/data on git. Serve whatever we have (even if past its
            # TTL) and refresh in the background. A cold cache used to cost ~0.9s of
            # git PER CARD → /api/data took 13.5s after every serve restart and the
            # page just looked hung. (用户 2026-07-09。)
            if hit is None:
                _codeloc_refresh_async(sid0)          # first sight → fill in a moment
                continue
            if now - hit[0] >= _CODELOC_TTL:
                _codeloc_refresh_async(sid0)          # stale → serve stale, refresh behind
            cl, ms = hit[1], hit[2]
            if cl:
                init["code_location"] = cl
                n += 1
                if ms and not init.get("workspace"):
                    init["merge_status"] = ms
    return n


def _attach_parent_links(mindmap: dict) -> int:
    """Overlay durable sub-card parent links independently of other enrichments.

    New mechanical dashboards persist this field themselves.  Keep this read-side
    repair for older/stale dashboard.json files, but do not couple card hierarchy
    to git/code-location availability or to the broad resource-enrichment try
    block: hierarchy must survive every page refresh even if those optional
    enrichments fail.
    """
    if _created is None or not mindmap:
        return 0
    try:
        return _created.link(mindmap, _created.load(str(CREATED_JSON)))
    except Exception:
        return 0


_ARCHIVE_CACHE = {"signature": None, "records": [], "sids": set()}
_ARCHIVE_CACHE_GUARD = threading.Lock()


def _archive_tree_signature() -> tuple:
    """Cheap archive-tree change detector.

    Archive payloads are immutable after creation.  Creating/removing one
    changes its workspace directory mtime, so stat the handful of workspace
    directories instead of reopening every archived JSON on every /api/data.
    Include the root path so isolated tests/servers never share a cache entry.
    """
    try:
        root = ARCHIVE_DIR
        if not root.is_dir():
            return (str(root),)
        return (
            str(root),
            root.stat().st_mtime_ns,
            tuple(sorted(
                (p.name, p.stat().st_mtime_ns)
                for p in root.iterdir() if p.is_dir()
            )),
        )
    except Exception:
        return (str(ARCHIVE_DIR),)


def _archive_snapshot() -> tuple[list, set]:
    """Load one coherent archive projection per archive-tree revision."""
    signature = _archive_tree_signature()
    with _ARCHIVE_CACHE_GUARD:
        if _ARCHIVE_CACHE["signature"] != signature:
            records, sids = [], set()
            try:
                files = sorted(ARCHIVE_DIR.glob("*/*.json"))
            except Exception:
                files = []
            for path in files:
                try:
                    rec = json.loads(path.read_text())
                except Exception:
                    continue
                init = rec.get("initiative") if isinstance(rec, dict) else None
                if not isinstance(init, dict) or not init.get("id"):
                    continue
                records.append({
                    "ws_name": rec.get("from_workspace") or path.parent.name,
                    "ws_cwd": None,
                    "init": init,
                    "archived_at": rec.get("archived_at"),
                })
                sids.update(str(sid) for sid in (init.get("sessions") or []) if sid)
            _ARCHIVE_CACHE.update(
                signature=signature,
                records=records,
                sids=sids,
            )
        return _ARCHIVE_CACHE["records"], set(_ARCHIVE_CACHE["sids"])


def _archive_records() -> list:
    """Compatibility wrapper for callers that need only archived rows."""
    return _archive_snapshot()[0]


def _recent_archive_records(now: datetime | None = None,
                            records: list | None = None) -> list:
    """Archive rows needed by the ordinary board snapshot.

    The archive view already loads its own compact /api/archive-weeks model.
    /api/data only uses explicitly archived cards from the current local ISO
    week, where they appear in the collapsed “归档” band.  Shipping every full
    historical initiative made each fallback poll carry hundreds of KiB that
    no current view consumed.
    """
    local_now = (now or datetime.now().astimezone())
    if local_now.tzinfo is None:
        local_now = local_now.astimezone()
    week_start = (local_now - timedelta(days=local_now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0,
    )
    recent = []
    for rec in records if records is not None else _archive_records():
        init = rec.get("init") or {}
        raw = rec.get("archived_at") or init.get("last_activity_at") or ""
        try:
            stamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=local_now.tzinfo)
            stamp = stamp.astimezone(local_now.tzinfo)
        except (TypeError, ValueError):
            continue
        if stamp >= week_start:
            recent.append(rec)
    return recent


def _compact_workbench_tasks(data: dict) -> None:
    """Replace task detail with the two counts the cockpit actually renders.

    This projection is opt-in (`/api/data?view=workbench`).  The default
    response remains unchanged for native/legacy consumers.  dashboard.json is
    loaded afresh for each request, so its initiatives may be compacted in
    place; cached archive records must be copied before removing their tasks.
    """
    def compact(init: dict) -> None:
        tasks = init.pop("tasks", None)
        if tasks is None:
            init.setdefault("tasks_total", 0)
            init.setdefault("tasks_pending", 0)
            return
        if not isinstance(tasks, list):
            tasks = []
        init["tasks_total"] = len(tasks)
        init["tasks_pending"] = sum(
            1 for task in tasks
            if isinstance(task, dict) and (
                task.get("status")
                or ("done" if task.get("done") else "pending")
            ) == "pending"
        )

    mindmap = data.get("mindmap")
    if isinstance(mindmap, dict):
        for workspace in mindmap.get("workspaces") or []:
            if not isinstance(workspace, dict):
                continue
            for initiative in workspace.get("initiatives") or []:
                if isinstance(initiative, dict):
                    compact(initiative)

    projected = []
    for record in data.get("archived") or []:
        if not isinstance(record, dict):
            continue
        item = dict(record)
        initiative = record.get("init")
        if isinstance(initiative, dict):
            item["init"] = dict(initiative)
            compact(item["init"])
        projected.append(item)
    data["archived"] = projected


def _archived_sids() -> set:
    """Sessions of every archived card on disk. An archived card left the
    dashboard on purpose — its created-cards entry must NOT re-merge as a ghost
    准备中 placeholder (the delete path already guards via tombstones; this is the
    archive-path equivalent). Memoized on the archive tree's mtimes."""
    return _archive_snapshot()[1]


def _merge_pending_cards(mindmap: dict, archived_sids: set | None = None) -> int:
    """DD-030: overlay instant 准备中 placeholder cards (from the unified created-cards
    registry) onto the dashboard at render time; prune only failed launches (no sid
    past TTL). Returns how many placeholders were merged in. Best-effort."""
    if _created is None or not mindmap:
        return 0
    doc = _created.load(str(CREATED_JSON))
    if not doc:
        return 0
    # DD-030: honor deletes — a 准备中 card the user tombstoned must NOT re-merge.
    tomb = set()
    try:
        dd = json.loads(DELETED_JSON.read_text())
        tomb = {x.get("id") for x in (dd.get("initiatives") or []) if x.get("id")}
    except Exception:
        pass
    # DD-048: lifecycle state is authoritative in SQLite.  A compatibility
    # registry entry must not resurrect an archived/deleted Card merely because
    # its old dashboard row is absent.
    store = _control_store()
    control_cards = []
    if store is not None:
        try:
            control_cards = store.cards(include_deleted=True)
            tomb.update(
                str(card["id"]) for card in control_cards
                if card.get("work_state") == "archived" or card.get("deleted_at")
            )
        except Exception:
            control_cards = []
    # 待开工检测:Claude 看 project jsonl,Codex 看 date-sharded rollout. 不能只
    # 扫 PROJECTS_DIR,否则已开工的 Codex 卡会永远显示「待开工」。
    started = set()
    # A current_session_id can only be written by bind_session after the
    # SessionStart/transcript proof boundary. Reuse that authoritative fact for
    # old compatibility entries whose transcript was later moved or deleted.
    bound_sids = {
        str(card.get("current_session_id") or "")
        for card in control_cards
        if card.get("current_session_id")
    }
    for ent in doc.values():
        s = ent.get("sid") if isinstance(ent, dict) else None
        if s and (str(s) in bound_sids or _session_jsonl_exists(s)):
            started.add(s)
    # DD-048 separates identity binding from user readiness. In particular a
    # blank Codex terminal can be interactive before it has a SID/JSONL. Let
    # the compatibility card projection consume the durable attention fact so
    # it says "等你开工" instead of spinning in "准备中".
    ready_for_input = set()
    if store is not None:
        try:
            for card in control_cards:
                if (not card.get("deleted_at")
                        and card.get("attention_phase") == "not_started"):
                    ready_for_input.add(str(card["id"]))
        except Exception:
            pass
    for token, ent in doc.items():
        if not isinstance(ent, dict):
            continue
        if str(ent.get("card_id") or "") in ready_for_input:
            ready_for_input.update(
                value for value in (str(token), str(ent.get("sid") or ""))
                if value
            )
    added, stale = _created.merge_into_mindmap(mindmap, doc, tombstoned_ids=tomb,
                                               archived_sids=(
                                                   archived_sids
                                                   if archived_sids is not None
                                                   else _archived_sids()
                                               ),
                                               started_sids=started,
                                               ready_for_input_ids=ready_for_input)
    if stale:
        try:
            for k in stale:
                _created.remove(str(CREATED_JSON), k)
        except Exception:
            pass
    return added


def _ensure_created_mindmap(mindmap):
    """Give newly-created cards a render container on a truly empty install.

    ``dashboard.json`` does not exist until the first transcript is assembled.
    Returning ``None`` in that window made ``_merge_pending_cards`` skip the
    durable Card/Attempt entirely, even though creation had already committed.
    Preserve the honest empty/onboarding response when no created card exists.
    """
    if isinstance(mindmap, dict):
        return mindmap
    if _created is None:
        return mindmap
    try:
        created = _created.load(str(CREATED_JSON))
    except Exception:
        created = {}
    if any(isinstance(entry, dict) for entry in (created or {}).values()):
        return {"workspaces": []}
    return mindmap


def _canonical_card_mindmap(mindmap, archived_sids: set | None = None):
    """Return the stable Card projection shared by dashboard and reader APIs.

    ``dashboard.json`` is a derived compatibility view and can still contain
    the old mechanical ``card::<sid>`` id. DD-048's created/control-plane
    records rewrite that row to the durable Card id and may add a Card which
    does not have a transcript row yet. Every card-scoped read must perform
    that normalization before looking up the requested id; otherwise the
    reader falls back to an empty authoritative shell and silently loses the
    artifacts already present on the derived row.
    """
    mindmap = _ensure_created_mindmap(mindmap)
    if not isinstance(mindmap, dict):
        return mindmap
    try:
        _merge_pending_cards(mindmap, archived_sids=archived_sids)
    except Exception:
        pass
    # One pass after the merge covers both mechanically assembled cards and
    # newly appended placeholders. Running the same realpath-heavy repair
    # before and after the merge did not protect an additional invariant.
    _attach_parent_links(mindmap)
    _attach_control_lifecycle(mindmap)
    return mindmap


def _attach_control_lifecycle(mindmap) -> None:
    """Overlay authoritative Card work/runtime state onto the derived board."""
    if not isinstance(mindmap, dict):
        return
    store = _control_store()
    if store is None:
        return
    aliases = {}
    all_cards = store.cards(include_deleted=False)
    # Archived Cards remain authoritative and restorable, but they belong to
    # the archive read model rather than the current work map. Keep snoozed
    # Cards here: snooze is an idle/hibernated state, not removal from the map.
    archived_cards = [
        card for card in all_cards if card.get("work_state") == "archived"
    ]
    cards = [
        card for card in all_cards if card.get("work_state") != "archived"
    ]
    all_cards_by_id = {
        str(card.get("id") or ""): card for card in all_cards
    }
    cards_by_id = {str(card.get("id") or ""): card for card in cards}
    for card in cards:
        for identity in (
                card.get("id"), card.get("current_session_id"),
                card.get("legacy_token"), card.get("origin_session_id")):
            if identity:
                aliases[str(identity)] = card
    # A stable Card can accumulate several resumed runtime SIDs. Derived
    # dashboard rows may be keyed by any one of them, not just origin/current;
    # every alias must receive the same authoritative lifecycle projection.
    session_map = {}
    try:
        session_map = store.session_card_map()
        for sid, card_id in session_map.items():
            card = cards_by_id.get(str(card_id))
            if card is not None:
                aliases[str(sid)] = card
    except Exception:
        pass

    # Deleted and archived Cards suppress every compatibility identity in the
    # current work map. dashboard.json may still contain an older
    # ``card::<sid>`` row; filtering only the stable Card id would leave that
    # shadow row visible under its AI title.
    hidden_aliases = set(store.deleted_card_aliases())
    for card in archived_cards:
        for identity in (
                card.get("id"), card.get("current_session_id"),
                card.get("legacy_token"), card.get("origin_session_id")):
            if identity:
                hidden_aliases.add(str(identity))
    for sid, card_id in session_map.items():
        card = all_cards_by_id.get(str(card_id))
        if card is not None and card.get("work_state") == "archived":
            hidden_aliases.add(str(sid))

    if hidden_aliases:
        for workspace in mindmap.get("workspaces") or []:
            workspace["initiatives"] = [
                init for init in (workspace.get("initiatives") or [])
                if str(init.get("id") or "") not in hidden_aliases
                and not hidden_aliases.intersection(
                    str(sid) for sid in (init.get("sessions") or []) if sid
                )
            ]

    # A sealed summary is a past segment of its owning Card, not another Card
    # whose "done" status can impersonate the still-active work. Resolve only
    # exact persisted aliases, even without the legacy cutover flag; unowned
    # legacy history remains independent.
    sealed_by_card: dict[str, list[dict]] = {}
    authoritative = _control_authoritative()
    for workspace in mindmap.get("workspaces") or []:
        retained = []
        for init in workspace.get("initiatives") or []:
            origin = str(init.get("origin_session") or "")
            owner = aliases.get(origin) if init.get("sealed") else None
            if owner is not None:
                sealed_by_card.setdefault(str(owner["id"]), []).append(init)
            elif not (init.get("sealed") and origin in hidden_aliases):
                retained.append(init)
        workspace["initiatives"] = retained
        if authoritative:
            # In authoritative mode ordinary derived rows need a SQLite Card.
            workspace["initiatives"] = [
                init for init in retained
                if init.get("sealed")
                or aliases.get(str(init.get("id") or "")) is not None
                or any(aliases.get(str(sid)) is not None
                       for sid in (init.get("sessions") or []))
            ]

    # dashboard.json is transcript-derived and can contain one row for every
    # resumed SID.  The control plane owns one stable Card.  Collapse all rows
    # belonging to that Card before projecting lifecycle fields; otherwise
    # every alias impersonates ``current_session_id`` and the UI may pick a
    # transient AI title (for example “任务状态未转进行中”) as the Card/tab name.
    grouped: dict[str, list[tuple[dict, int, dict, dict]]] = {}
    for workspace in mindmap.get("workspaces") or []:
        for index, init in enumerate(workspace.get("initiatives") or []):
            card = aliases.get(str(init.get("id") or ""))
            if card is None:
                card = next((
                    aliases.get(str(identity))
                    for identity in (init.get("sessions") or [])
                    if aliases.get(str(identity)) is not None
                ), None)
            if card is None:
                continue
            grouped.setdefault(str(card.get("id") or ""), []).append(
                (workspace, index, init, card)
            )

    removals: dict[int, set[int]] = {}
    for card_id, rows in grouped.items():
        card = rows[0][3]
        origin_sid = str(card.get("origin_session_id") or "")
        anchor = next((row for row in rows
                       if str(row[2].get("id") or "") == card_id), None)
        if anchor is None and origin_sid:
            anchor = next((row for row in rows
                           if origin_sid in (row[2].get("sessions") or [])), None)
        content = max(rows, key=lambda row: (
            int(not bool(row[2].get("_pending"))),
            str(row[2].get("last_activity_at") or ""),
            len(row[2].get("tasks") or []),
        ))
        anchor = anchor or content
        canonical = copy.deepcopy(content[2])
        session_ids = []
        for _workspace, _index, init, _card in rows:
            for session_sid in init.get("sessions") or []:
                if session_sid and session_sid not in session_ids:
                    session_ids.append(session_sid)
        for session_sid, owner in session_map.items():
            if str(owner) == card_id and session_sid not in session_ids:
                session_ids.append(str(session_sid))
        canonical["id"] = card_id
        canonical["name"] = str(card.get("name") or canonical.get("name") or "")
        canonical["agent"] = str(card.get("agent") or canonical.get("agent") or "claude")
        canonical["sessions"] = session_ids
        anchor[0].setdefault("initiatives", [])[anchor[1]] = canonical
        for row in rows:
            if row is anchor:
                continue
            removals.setdefault(id(row[0]), set()).add(row[1])

    for workspace in mindmap.get("workspaces") or []:
        removed = removals.get(id(workspace), set())
        if removed:
            workspace["initiatives"] = [
                init for index, init in enumerate(workspace.get("initiatives") or [])
                if index not in removed
            ]

    # ``dashboard.json`` is only a derived content view.  A portable import can
    # legitimately restore a Card whose summary is absent or not yet assembled
    # on this machine. Project every current SQLite Card into the hot read before
    # attaching lifecycle overlays so the derived view can never make active or
    # snoozed work disappear. Archived Cards are intentionally projected only by
    # the archive read model above.
    workspaces = mindmap.setdefault("workspaces", [])
    present_ids = {
        str(init.get("id") or "")
        for workspace in workspaces
        for init in (workspace.get("initiatives") or [])
    }
    workspaces_by_cwd = {
        str(workspace.get("cwd") or ""): workspace
        for workspace in workspaces
        if str(workspace.get("cwd") or "")
    }
    sessions_by_card: dict[str, list[str]] = {}
    for sid, card_id in session_map.items():
        sessions_by_card.setdefault(str(card_id), []).append(str(sid))
    for card in cards:
        card_id = str(card.get("id") or "")
        if not card_id or card_id in present_ids:
            continue
        cwd = str(card.get("cwd") or "")
        workspace = workspaces_by_cwd.get(cwd)
        if workspace is None:
            label = Path(cwd).name if cwd else "unclassified"
            workspace = {"name": label, "cwd": cwd, "initiatives": []}
            workspaces.append(workspace)
            if cwd:
                workspaces_by_cwd[cwd] = workspace
        workspace.setdefault("initiatives", []).append({
            "id": card_id,
            "name": str(card.get("name") or ""),
            "agent": str(card.get("agent") or "claude"),
            "cwd": cwd,
            "linked_cwds": [cwd] if cwd else [],
            "sessions": sessions_by_card.get(card_id, []),
            "progress": "",
            "next_step": None,
            "awaiting_user": None,
        })
        present_ids.add(card_id)

    for workspace in mindmap.get("workspaces") or []:
        for init in workspace.get("initiatives") or []:
            card = cards_by_id.get(str(init.get("id") or ""))
            if card is None:
                continue
            history = sealed_by_card.get(str(card["id"]), [])
            if history:
                from _resources import canonicalize, identity_key
                init.setdefault("sealed_segments", []).extend(copy.deepcopy(history))
                # Restore resources removed by the legacy segment splitter.
                # Current resource facts win over an old segment's snapshot.
                artifacts = init.setdefault("artifacts", [])
                for artifact in artifacts:
                    canonicalize(artifact)
                keys = {identity_key(artifact) for artifact in artifacts}
                for segment in history:
                    for artifact in copy.deepcopy(segment.get("artifacts") or []):
                        canonicalize(artifact)
                        key = identity_key(artifact)
                        if key and key not in keys:
                            artifacts.append(artifact)
                            keys.add(key)
            init["work_state"] = card.get("work_state") or "active"
            init["snoozed_until"] = card.get("snoozed_until")
            init["archived_at"] = card.get("archived_at")
            init["deleted_at"] = card.get("deleted_at")
            init["runtime_policy"] = card.get("runtime_policy") or "active"
            init["generation"] = card.get("generation")
            init["current_session_id"] = card.get("current_session_id")
            init["current_conversation_id"] = card.get("current_conversation_id")
            init["card_revision"] = card.get("revision")
            init["family_attention"] = card.get("family_attention") or {}
            # The control plane owns Card ancestry.  ``parent_session_id`` is a
            # compatibility projection whose referenced parent may already
            # have aged out of dashboard.json; consumers still need the stable
            # relation to keep that row classified as a sub-card.
            init["parent_id"] = card.get("parent_id")
            init["agent_activity"] = card.get("agent_activity")
            for key in ("display_activity", "display_reason", "display_since", "activity_revision"):
                init[key] = card.get(key)
            init["activity_reason"] = card.get("activity_reason")
            init["activity_since"] = card.get("activity_since")
            # Result acknowledgement is Turn-scoped.  A WebView must echo this
            # exact pointer after it has rendered the result; Card/SID alone is
            # not enough evidence to clear done_unread safely.
            init["activity_turn_id"] = card.get("activity_turn_id")
            # Temporary names consumed by old clients.  They are a one-way
            # projection from Card, never a second reducer.
            init["attention_phase"] = card.get("agent_activity")
            init["attention_reason"] = card.get("activity_reason")
            init["attention_since"] = card.get("activity_since")
            init["attention_unread"] = card.get("agent_activity") == "done_unread"


def _summary_section(body: str, *titles: str) -> str | None:
    """Extract one H1 section body (e.g. '当前状态') from a Layer-1 summary.
    Returns the trimmed text up to the next '# ' header, or None."""
    lines = body.splitlines()
    want = {t.strip() for t in titles}
    grab, buf = False, []
    for ln in lines:
        if ln.startswith("# "):
            if grab:
                break
            grab = ln[2:].strip() in want
            continue
        if grab:
            buf.append(ln)
    text = "\n".join(buf).strip()
    return text or None


_SUMMARY_OVERLAY_CACHE = {}
_SUMMARY_OVERLAY_CACHE_GUARD = threading.Lock()


def _parse_summary_overlay(path: Path) -> tuple:
    """Parse the Layer-1 fields consumed by the real-time overlay."""
    txt = path.read_text(encoding="utf-8")
    fm, _, body = txt.partition("\n---")
    la = nxt = await_u = title = scan_line = ""
    for line in fm.splitlines():
        if line.startswith("last_activity_at:"):
            la = line.split(":", 1)[1].strip()
        elif line.startswith("next_step:"):
            nxt = line.split(":", 1)[1].strip()
        elif line.startswith("awaiting_user:"):
            await_u = line.split(":", 1)[1].strip()
        elif line.startswith("title:"):
            title = line.split(":", 1)[1].strip().strip('"').strip("'")
        elif line.startswith("scan_line:"):
            scan_line = line.split(":", 1)[1].strip().strip('"').strip("'")
    current = _summary_section(
        body, "当前状态", "Current state", "Current Status",
    )
    return la, current, nxt, await_u, title, scan_line


def _summary_overlay_fields(path: Path, stat_result) -> tuple:
    """Cache parsed summary fields by the exact file revision."""
    key = str(path)
    signature = (stat_result.st_mtime_ns, stat_result.st_size)
    with _SUMMARY_OVERLAY_CACHE_GUARD:
        cached = _SUMMARY_OVERLAY_CACHE.get(key)
        if cached and cached[0] == signature:
            return cached[1]
    parsed = _parse_summary_overlay(path)
    with _SUMMARY_OVERLAY_CACHE_GUARD:
        _SUMMARY_OVERLAY_CACHE[key] = (signature, parsed)
    return parsed


def _attach_milestones(mindmap: dict) -> int:
    """DD-037: attach a card's active milestone (goal + checkable done-criteria +
    state) so the cockpit can render the return against the contract. Display-only
    overlay — reads cache/milestones/<sid>.json, mutates the in-memory dict, never
    writes. A card carries a milestone if ANY of its sessions has one that isn't
    cleared. This is the TRIAGE half of DD-037; stray never drives the run."""
    if not mindmap:
        return 0
    n = 0
    for ws in mindmap.get("workspaces") or []:
        for init in ws.get("initiatives") or []:
            sids = init.get("sessions") or (
                [init["origin_session"]] if init.get("origin_session") else [])
            best = None
            for sid in sids:
                try:
                    m = json.load(open(MILESTONES_DIR / f"{sid}.json"))
                except Exception:
                    continue
                if not isinstance(m, dict) or m.get("state") in ("abandoned",):
                    continue
                # prefer a running milestone; else the most recently set
                key = (m.get("state") == "running", m.get("set_at") or "")
                if best is None or key > best[0]:
                    best = (key, m)
            if best:
                m = best[1]
                init["milestone"] = {
                    "goal": m.get("goal") or "",
                    "done_criteria": m.get("done_criteria") or [],
                    "out_of_scope": m.get("out_of_scope") or [],
                    "state": m.get("state") or "running",
                }
                n += 1
    return n


def _freshen_progress_from_summaries(mindmap: dict) -> int:
    """Real-time overlay: when a card's bound session has a Layer-1 summary
    written AFTER the dashboard was generated, overlay that summary's
    '当前状态' onto the card's progress (and bump last_activity_at) so the
    cockpit reflects your latest turn within summarize latency (~30s) instead
    of waiting for the full classify pass.

    Display-only — mutates the in-memory dict we're about to serve, never
    writes dashboard.json, so it cannot race classify. Gated on file mtime so
    in steady state (no summary newer than the dashboard) it does zero reads
    of summary bodies. Sealed cards (DD-019, frozen) are skipped."""
    if not mindmap:
        return 0
    try:
        dash_mtime = DASHBOARD_JSON.stat().st_mtime
    except Exception:
        return 0
    n = 0
    for ws in mindmap.get("workspaces") or []:
        for init in ws.get("initiatives") or []:
            if init.get("sealed"):
                continue
            best = None  # (mtime, last_activity, cur_state, next, awaiting, title, scan_line)
            for sid in (init.get("sessions") or []):
                sp = SUMMARIES_DIR / f"{sid}.md"
                try:
                    st = sp.stat()
                except Exception:
                    continue
                has_progress = bool(str(init.get("progress") or "").strip())
                if st.st_mtime <= dash_mtime and has_progress:
                    continue  # classify already current for this populated session
                try:
                    la, cur, nxt, await_u, title, scan_line = _summary_overlay_fields(sp, st)
                except Exception:
                    continue
                if best is None or st.st_mtime > best[0]:
                    best = (st.st_mtime, la, cur, nxt, await_u, title, scan_line)
            if best and best[2]:
                init["progress"] = best[2]
                if best[1]:
                    init["last_activity_at"] = best[1]
                # DD-020: overlay the attention fields too, so 需要你 / 下一步
                # are real-time, not stale until the next classify.
                init["next_step"] = best[3] or None
                init["awaiting_user"] = best[4] or None
                # DD-037: subtitle = the live title (current focus). Frozen
                # anchor (`name`) is never touched here — only the subtitle
                # tracks the latest summary, and only when it diverges.
                fresh_title = best[5]
                if fresh_title and fresh_title[:60] != (init.get("name") or ""):
                    init["subtitle"] = fresh_title[:80]
                else:
                    init.pop("subtitle", None)
                if best[6]:
                    init["scan_line"] = best[6][:80]
                else:
                    init.pop("scan_line", None)
                init["_fresh"] = True  # cockpit shows a subtle 实时 marker
                n += 1
    return n


def _read_overrides_file() -> dict:
    """The full user_overrides.json dict (or a fresh skeleton). Used by the
    set-anchor handler to read-modify-write without clobbering sibling keys
    (task_toggles / hidden_artifacts / anchor_overrides)."""
    try:
        return json.load(open(OVERRIDES_JSON)) or {"version": 1}
    except Exception:
        return {"version": 1}


def _load_anchor_overrides() -> dict:
    """{init_id: 主标题} from user_overrides.json — the 主标题 a user set via
    ↻ 刷新主标题 (DD-037). Quiet on any read error."""
    out = {}
    for e in (_read_overrides_file().get("anchor_overrides") or []):
        iid, anchor = e.get("id"), (e.get("anchor") or "").strip()
        if iid and anchor:
            out[iid] = anchor
    return out


def _apply_anchor_overrides(mindmap: dict) -> int:
    """DD-037 display overlay: stamp a user-set 主标题 onto `name` the instant
    it's saved, without waiting for the next assemble to bake it. The assembler
    honors the same override permanently; this just lets the 8 s /api/data poll
    reflect it now. Subtitle (live title) is left intact."""
    if not mindmap:
        return 0
    overrides = _load_anchor_overrides()
    if not overrides:
        return 0
    n = 0
    for ws in mindmap.get("workspaces") or []:
        for init in ws.get("initiatives") or []:
            anchor = overrides.get(init.get("id"))
            if anchor:
                init["name"] = anchor[:60]
                init["anchor_frozen"] = True
                # if the live subtitle now equals the new 主标题, drop the dup line
                if (init.get("subtitle") or "")[:60] == anchor[:60]:
                    init.pop("subtitle", None)
                n += 1
    return n


def _recent_turns(sid: str, n: int = 8) -> list[dict]:
    """Last n user/assistant turns (text only) for a session, newest-last."""
    sf = None
    meta = CACHE_DIR / "sessions" / f"{sid}.json"
    try:
        sf = json.loads(meta.read_text()).get("source_file")
    except Exception:
        sf = None
    if not sf or not os.path.exists(sf):
        try:
            hits = list(PROJECTS_DIR.glob(f"*/{sid}.jsonl"))
            sf = str(hits[0]) if hits else None
        except Exception:
            sf = None
    if not sf or not os.path.exists(sf):
        return []
    out: list[dict] = []
    try:
        with open(sf, encoding="utf-8") as f:
            for ln in f:
                try:
                    o = json.loads(ln)
                except Exception:
                    continue
                t = o.get("type")
                if t not in ("user", "assistant"):
                    continue
                content = (o.get("message") or {}).get("content")
                if isinstance(content, str):
                    txt = content
                elif isinstance(content, list):
                    txt = "\n".join(c.get("text", "") for c in content
                                    if isinstance(c, dict) and c.get("type") == "text")
                else:
                    txt = ""
                txt = txt.strip()
                if txt:
                    out.append({"role": t, "text": txt})
    except Exception:
        return []
    return out[-n:]


def _suggest_prompt(sid: str) -> str | None:
    """Build the prompt for /api/suggest: this session's近况 + a GLOBAL snapshot
    of other active cards (the cross-session perspective the built-in single
    suggestion lacks) → ask for 2-3 distinct ready-to-send next messages."""
    card, others = None, []
    try:
        mm = json.loads(DASHBOARD_JSON.read_text())
    except Exception:
        mm = {}
    for ws in mm.get("workspaces") or []:
        for it in ws.get("initiatives") or []:
            if it.get("sealed"):
                continue
            if sid in (it.get("sessions") or []):
                card = it
            elif it.get("awaiting_user") or it.get("status") == "active":
                others.append((ws.get("name"), it))
    turns = _recent_turns(sid, 8)
    if not turns and not card:
        return None
    L = ["你是一个「注意力驾驶舱」的助手。用户在并行推进多件 Agent 编码工作。",
         "请基于【全局其它工作】+【这条会话近况】,推荐用户**接下来可以发给这条会话的 2-3 条不同的下一句话**。",
         "要求:每条都可直接发送、具体(用户口吻、祈使句、中文);彼此角度不同(如 继续推进 / 先验证 / 换方向或追问);贴合这条会话当前状态与下一步;不要寒暄、不要解释。",
         '只输出一个 JSON 数组,形如 ["…","…","…"],不要任何额外文字。']
    if others:
        L.append("\n<全局其它工作>")
        for nm, it in others[:8]:
            aw = it.get("awaiting_user")
            L.append(f"- [{nm}] {it.get('name')}: {(it.get('progress') or '')[:80]}"
                     + (f" [等你:{aw}]" if aw else ""))
        L.append("</全局其它工作>")
    if card:
        L.append("\n<这条会话>")
        L.append(f"名称: {card.get('name')}")
        if card.get("progress"):
            L.append(f"当前进展: {str(card['progress'])[:220]}")
        if card.get("next_step"):
            L.append(f"已判断的下一步: {card['next_step']}")
        if card.get("awaiting_user"):
            L.append(f"在等你: {card['awaiting_user']}")
        bl = card.get("blockers") or []
        if bl:
            L.append("卡点: " + "; ".join(bl[:3]))
        L.append("</这条会话>")
    if turns:
        L.append("\n<最近对话>")
        for t in turns:
            who = "我" if t["role"] == "user" else "Agent"
            L.append(f"### {who}\n{t['text'][:600]}")
        L.append("</最近对话>")
    return "\n".join(L)


def _parse_suggestions(txt: str) -> list[str]:
    txt = (txt or "").strip()
    if txt.startswith("```"):
        txt = "\n".join(l for l in txt.splitlines() if not l.strip().startswith("```"))
    m = re.search(r"\[.*\]", txt, re.S)
    if m:
        try:
            arr = json.loads(m.group(0))
            out = [str(x).strip() for x in arr if str(x).strip()]
            if out:
                return out[:3]
        except Exception:
            pass
    out = []
    for l in txt.splitlines():
        l = re.sub(r"^[-*\d.)\s]+", "", l.strip()).strip().strip('"').strip()
        if len(l) >= 4:
            out.append(l)
    return out[:3]


def _worker_suggest(prompt: str, timeout: int = 70) -> list[str]:
    """Use the configured background Agent for next-message suggestions."""
    _env, text, rc, _duration = _agent.run_worker(
        _background_worker(), prompt, timeout=timeout, budget="0.30")
    return _parse_suggestions(text) if rc == 0 else []


def run_cmd(argv: list[str], background: bool = False) -> tuple[int, str, str]:
    try:
        if background:
            subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return 0, "", ""
        p = subprocess.run(argv, capture_output=True, text=True, timeout=10)
        return p.returncode, p.stdout, p.stderr
    except Exception as e:
        return 1, "", str(e)


def regenerate_html() -> None:
    """Re-run render-tree.py (the markmap export view) after data writes.
    The classic card dashboard (render-html.py) was retired — the cockpit
    is the only live UI now."""
    try:
        subprocess.run([sys.executable, str(RENDER_TREE)], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    except Exception:
        pass


def safe_dir_name(s: str) -> str:
    return "".join(c if c.isalnum() or c in "_.-" else "_" for c in (s or "unknown"))


# Cost-alarm state for "emit on worsening only" — module-level so it
# survives across requests.
_LEVEL_ORDER = {"ok": 0, "warn": 1, "halt": 2}
_last_alarm_level = "ok"
_last_alarm_lock = threading.Lock()


def _emit_cost_alarm_if_worsened(snap: dict) -> None:
    """Print a stderr line only when level transitioned to a worse state.
    No-op when level stayed the same or improved (improvement is good
    news, no need to spam logs)."""
    global _last_alarm_level
    new_level = snap.get("level", "ok")
    with _last_alarm_lock:
        if _LEVEL_ORDER.get(new_level, 0) > _LEVEL_ORDER.get(_last_alarm_level, 0):
            try:
                from _cost_alarm import format_console_line
                print(format_console_line(snap), file=sys.stderr)
            except Exception:
                pass
        # Always update last-seen so a sustained 'warn' eventually re-emits
        # only if it climbs to 'halt' (or back to warn after a brief 'ok').
        _last_alarm_level = new_level


# ---------- DD-006 derived scheduler --------------------------------------
#
# Triggered from inside serve() so it lives only while the dashboard is
# being served (matches the user's expectation: "AI works while I'm
# looking; doesn't run silently in the background forever").
#
# - tips: run once on serve startup, then every 2h
#         (tips.py also has its own 2h debounce, this is belt+suspenders)
# - weekly_report: every Friday after 12:00 local, if this week's
#         report hasn't been generated yet
# - wellness: piggybacks on the tips tick — signal-gated, costs
#         nothing when no late-nights / consecutive-days signal fires

_TIPS_INTERVAL_SECS = 2 * 3600
_SCHED_TICK_SECS = 60          # check every minute
_WEEKLY_TRIGGER_HOUR = 12      # local time
_WEEKLY_TRIGGER_WEEKDAY = 4    # Mon=0 ... Fri=4

def _run_derived(script_name: str, extra_args: list[str] | None = None) -> None:
    """Spawn a derived feature script in a worker process, log result.
    Non-blocking from the scheduler's POV — we fire-and-wait inside the
    scheduler thread, but the thread itself is detached from serve's
    main loop."""
    argv = ["python3", str(REPO_ROOT / "bin" / "derived" / script_name)]
    if extra_args:
        argv.extend(extra_args)
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=400)
        if proc.returncode == 0:
            # Last line of stderr is usually the "wrote ... cost=..." note
            tail = proc.stderr.strip().splitlines()[-1:] if proc.stderr else []
            for line in tail:
                print(f"[sched] {script_name}: {line}", file=sys.stderr)
        elif proc.returncode == 2:
            pass   # skipped (debounced / no signal); no spam
        else:
            print(f"[sched] {script_name}: rc={proc.returncode}; "
                  f"{(proc.stderr or '').strip()[:200]}", file=sys.stderr)
    except subprocess.TimeoutExpired:
        print(f"[sched] {script_name}: timeout", file=sys.stderr)
    except Exception as e:
        print(f"[sched] {script_name}: spawn failed: {e}", file=sys.stderr)


def _is_friday_noon_window(now: datetime, last_weekly_iso: str | None) -> bool:
    """True if it's after 12:00 on Friday AND this week's report hasn't
    been generated yet. The week is identified by ISO week, so a single
    successful Friday-afternoon run satisfies the whole week."""
    local = now.astimezone()
    if local.weekday() != _WEEKLY_TRIGGER_WEEKDAY:
        return False
    if local.hour < _WEEKLY_TRIGGER_HOUR:
        return False
    if not last_weekly_iso:
        return True
    try:
        last = datetime.fromisoformat(last_weekly_iso.replace("Z", "+00:00"))
    except ValueError:
        return True
    last_local = last.astimezone()
    # Same ISO week → already generated
    return local.isocalendar()[:2] != last_local.isocalendar()[:2]


def _read_last_run(feature: str) -> str | None:
    p = CACHE_DIR / "derived" / feature.split(".")[-1] / ".last_run.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text()).get("at")
    except Exception:
        return None


def _mindmap_mtime() -> float:
    """Return dashboard.json mtime, or 0 if missing."""
    try:
        return DASHBOARD_JSON.stat().st_mtime
    except OSError:
        return 0.0


def _derived_scheduler_loop(stop_event) -> None:
    """Tick every minute; respect each feature's gating."""
    # On startup: kick off tips immediately if it's overdue.
    last_tips_at = _read_last_run("derived.tips")
    if last_tips_at is None or (
        datetime.now(timezone.utc)
        - datetime.fromisoformat(last_tips_at.replace("Z", "+00:00"))
    ).total_seconds() >= _TIPS_INTERVAL_SECS:
        print("[sched] tips: due at startup", file=sys.stderr)
        _run_derived("tips.py")
    # Wellness piggybacks on the tips tick (cheap; signal-gated).
    _run_derived("wellness.py")
    # next_steps: regenerate on startup so the sidebar is current.
    _run_derived("next_steps.py")
    last_mindmap_mtime = _mindmap_mtime()

    while not stop_event.is_set():
        # Sleep in small slices so we can exit promptly on shutdown.
        if stop_event.wait(_SCHED_TICK_SECS):
            return
        now = datetime.now(timezone.utc)

        # Tips: every 6h since last successful run.
        last_tips_at = _read_last_run("derived.tips")
        if last_tips_at:
            try:
                dt = datetime.fromisoformat(last_tips_at.replace("Z", "+00:00"))
                elapsed = (now - dt).total_seconds()
            except ValueError:
                elapsed = _TIPS_INTERVAL_SECS
            if elapsed >= _TIPS_INTERVAL_SECS:
                print("[sched] tips: 2h elapsed", file=sys.stderr)
                _run_derived("tips.py")
                _run_derived("wellness.py")
        else:
            _run_derived("tips.py")

        # next_steps: regenerate when dashboard.json was updated (a fresh
        # classify ran in the background). next_steps.py has its own
        # 30-minute debounce so noisy mindmap rewrites don't burst the
        # AI call.
        current_mtime = _mindmap_mtime()
        if current_mtime > last_mindmap_mtime:
            print(f"[sched] next_steps: dashboard.json changed "
                  f"({current_mtime:.0f} > {last_mindmap_mtime:.0f})",
                  file=sys.stderr)
            _run_derived("next_steps.py")
            last_mindmap_mtime = current_mtime

        # Weekly: Friday 12:00 local, once per ISO week.
        last_weekly_at = _read_last_run("derived.weekly_report")
        if _is_friday_noon_window(now, last_weekly_at):
            print("[sched] weekly_report: Friday noon window",
                  file=sys.stderr)
            _run_derived("weekly_report.py", ["--week", "0"])


_QUIET_SUCCESS_ROUTES = frozenset({
    "/api/data",
    "/api/live",
    "/api/reader/resources",
    "/api/terminal-tabs",
    "/api/terminals",
})
_HTTP_LOG_VERBOSE = os.environ.get("STRAY_HTTP_LOG", "").strip().lower() in {
    "1", "true", "yes", "all", "verbose",
}
_HTTP_LOG_SECRET_RE = re.compile(
    r"([?&](?:k|token|access_token|api_key)=)[^&#\s\"]*",
    re.IGNORECASE,
)


def _redact_http_log(message: str) -> str:
    """Remove query-string credentials before a request reaches stderr."""
    return _HTTP_LOG_SECRET_RE.sub(r"\1<redacted>", message)


import _context_api


class Handler(_context_api.ContextAPI, _resource_inbox_api.ResourceInboxAPI, _workspace_api.WorkspaceAPI, _fork_api.ForkAPI, _subcard_api.SubcardAPI, BaseHTTPRequestHandler):
    def _context_store(self):
        return _control_store()

    def _resource_inbox_candidates(self, card_id):
        _, _, _, cards, resources = _collect_delivery_map_family(card_id)
        return [(card['id'], {'url':resource.get('url'), 'title':resource.get('title')})
                for card in cards for resource in resources.get(card['id'], [])]

    def _resource_inbox_service(self):
        store = _control_store()
        if store is None:
            raise RuntimeError("control plane unavailable")
        return _resource_inbox.Inbox(store)

    def _workspace_service(self):
        return _workspace_api.service(_control_store())

    server_version = "ccw-helper/2"

    def log_message(self, fmt, *args):
        status = None
        try:
            if len(args) >= 2:
                status = int(args[1])
        except (TypeError, ValueError):
            pass
        try:
            path = urlparse(self.path).path
        except Exception:
            path = ""
        # These successful routes are steady-state polling/SSE plumbing. Logging
        # every call adds continuous disk I/O and previously grew serve.err.log
        # by tens of MiB. Commands, unusual routes and every error remain visible.
        if (not _HTTP_LOG_VERBOSE and status is not None and status < 400
                and path in _QUIET_SUCCESS_ROUTES):
            return
        message = _redact_http_log(fmt % args)
        try:
            client = str(self.client_address[0])
        except Exception:
            client = self.address_string()
        sys.stderr.write(f"[serve] {client} {message}\n")

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        # DD-040: plant the LAN token as a cookie after a valid ?k= load, so
        # same-origin sub-requests (ttyd /token + /ws iframe traffic) authorize
        # without re-appending ?k=. SameSite=Lax + HttpOnly; LAN http so no Secure.
        if getattr(self, "_k_cookie", None):
            self.send_header("Set-Cookie",
                f"stray_k={self._k_cookie}; Path=/; Max-Age=2592000; "
                f"SameSite=Lax; HttpOnly")

    def _reply(self, code: int, body: dict | None = None):
        payload = json.dumps(body or {}, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _maybe_regen_html(self, path: Path) -> None:
        """If serving mindmap-tree.html, regenerate it when the source JSON
        is newer. Keeps the export view automatically in sync with the
        underlying data even if the pipeline bumped the JSON without
        re-running render-tree."""
        try:
            if not DASHBOARD_JSON.exists():
                return
            data_mtime = DASHBOARD_JSON.stat().st_mtime
            if path == TREE_FILE:
                html_mtime = path.stat().st_mtime if path.exists() else 0
                if data_mtime > html_mtime:
                    regenerate_html()
        except Exception:
            pass

    def _serve_file(
        self, path: Path, content_type: str | None = None,
        cache_control: str = "no-store",
    ):
        self._maybe_regen_html(path)
        if not path.exists() or not path.is_file():
            self._reply(404, {"error": "not found", "path": str(path)})
            return
        ctype = content_type or (mimetypes.guess_type(str(path))[0] or "application/octet-stream")
        data = path.read_bytes()
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") or "json" in ctype else ""))
        self.send_header("Content-Length", str(len(data)))
        # Most mutable UI files remain no-store. Revisioned derived artifacts
        # opt into immutable browser caching at their dedicated handler.
        self.send_header("Cache-Control", cache_control)
        self.end_headers()
        self.wfile.write(data)

    def _serve_companion_zip(self):
        try:
            data = _companion_zip_bytes()
        except (OSError, FileNotFoundError) as error:
            return self._reply(404, {"error": str(error)})
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", 'attachment; filename="stray-companion.zip"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _handle_sse(self):
        """Server-Sent Events stream of live status and terminal-set changes.
        ThreadingHTTPServer gives each request its own thread, so this
        blocking loop does not starve other requests."""
        import time
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        last_sig = None
        last_term_sig = None
        last_fork_seq = -1
        last_inbox_sig = None
        last_git_seq = _CODELOC_EVENT_SEQ[0]
        with _LIVE_STATUS_CONDITION:
            last_live_seq = _LIVE_STATUS_SEQ[0]
        try:
            last_dashboard_mtime = DASHBOARD_JSON.stat().st_mtime_ns
        except OSError:
            last_dashboard_mtime = 0
        last_keepalive = time.time()
        try:
            while True:
                snap = _ui_live_snapshot()
                sig = json.dumps(snap, sort_keys=True, ensure_ascii=False)
                now = time.time()
                store = _control_store()
                if store is not None:
                    inbox_sig = _resource_inbox.Inbox(store).signal()
                    if inbox_sig != last_inbox_sig:
                        self.wfile.write(("event: resource-inbox\ndata: " + inbox_sig + "\n\n").encode())
                        self.wfile.flush()
                        last_inbox_sig = inbox_sig
                if sig != last_sig:
                    self.wfile.write(("data: " + sig + "\n\n").encode("utf-8"))
                    self.wfile.flush()
                    last_sig = sig
                    last_keepalive = now
                fork_seq = _fork_api.CHANGE_SEQ
                if fork_seq != last_fork_seq:
                    self.wfile.write(("event: fork-sessions\ndata: " + str(fork_seq) + "\n\n").encode())
                    self.wfile.flush()
                    last_fork_seq = fork_seq
                # Named event: every dashboard/work-surface fetches the canonical
                # list immediately. Hidden Tauri webviews throttle JS timers, so
                # polling alone cannot keep their terminal tabs in lockstep.
                term_sig = json.dumps(sorted(list(_TERMINALS)))
                if term_sig != last_term_sig:
                    self.wfile.write(("event: terminals\ndata: " + term_sig
                                      + "\n\n").encode("utf-8"))
                    self.wfile.flush()
                    last_term_sig = term_sig
                    last_keepalive = now
                git_seq = _CODELOC_EVENT_SEQ[0]
                if git_seq != last_git_seq:
                    self.wfile.write(("event: git-status\ndata: " + str(git_seq)
                                      + "\n\n").encode("utf-8"))
                    self.wfile.flush()
                    last_git_seq = git_seq
                    last_keepalive = now
                try:
                    dashboard_mtime = DASHBOARD_JSON.stat().st_mtime_ns
                except OSError:
                    dashboard_mtime = 0
                if dashboard_mtime != last_dashboard_mtime:
                    self.wfile.write(("event: dashboard\ndata: " + str(dashboard_mtime)
                                      + "\n\n").encode("utf-8"))
                    self.wfile.flush()
                    last_dashboard_mtime = dashboard_mtime
                    last_keepalive = now
                elif now - last_keepalive > 15:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    last_keepalive = now
                # Attention hooks wake this stream immediately. Terminal/git/
                # dashboard compatibility signals retain a one-second fallback
                # without forcing the live path to wait for that polling tick.
                with _LIVE_STATUS_CONDITION:
                    if _LIVE_STATUS_SEQ[0] == last_live_seq:
                        _LIVE_STATUS_CONDITION.wait(timeout=1.0)
                    last_live_seq = _LIVE_STATUS_SEQ[0]
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            return

    def _handle_transcript(self):
        """Read-only recent conversation for a session (DD-015 Stage 3a).
        Locates the jsonl via cache/sessions/<sid>.json's source_file, parses
        the last N user/assistant turns into {role, text, at}."""
        from urllib.parse import parse_qs as _pqs
        qs = _pqs(urlparse(self.path).query)
        sid = (qs.get("sid") or [""])[0]
        try:
            n = max(1, min(60, int((qs.get("n") or ["14"])[0])))
        except Exception:
            n = 14
        if not sid or "/" in sid or ".." in sid:
            return self._reply(400, {"error": "bad sid"})
        meta = CACHE_DIR / "sessions" / f"{sid}.json"
        try:
            sf = json.loads(meta.read_text()).get("source_file")
        except Exception:
            sf = None
        if not sf or not os.path.exists(sf):
            return self._reply(404, {"error": "transcript not found"})
        turns = []
        try:
            with open(sf, encoding="utf-8") as f:
                for ln in f:
                    try:
                        o = json.loads(ln)
                    except Exception:
                        continue
                    t = o.get("type")
                    if t not in ("user", "assistant"):
                        continue
                    content = (o.get("message") or {}).get("content")
                    if t == "user":
                        if isinstance(content, str):
                            text = content
                        elif isinstance(content, list):
                            parts = [c.get("text", "") for c in content
                                     if isinstance(c, dict) and c.get("type") == "text"]
                            if not parts:
                                continue  # tool_result feedback, not a real user message
                            text = "\n".join(parts)
                        else:
                            continue
                        turns.append({"role": "user", "text": text, "at": o.get("timestamp")})
                    else:
                        if not isinstance(content, list):
                            continue
                        texts, tools = [], []
                        for c in content:
                            if not isinstance(c, dict):
                                continue
                            if c.get("type") == "text" and (c.get("text") or "").strip():
                                texts.append(c["text"])
                            elif c.get("type") == "tool_use":
                                tools.append(c.get("name") or "")
                        text = "\n".join(texts)
                        if not text and tools:
                            text = "[使用工具: " + ", ".join(t for t in tools if t) + "]"
                        if not text:
                            continue
                        turns.append({"role": "assistant", "text": text, "at": o.get("timestamp")})
        except Exception as e:
            return self._reply(500, {"error": str(e)})
        turns = turns[-n:]
        for t in turns:
            if len(t["text"]) > 2000:
                t["text"] = t["text"][:2000] + " …(截断)"
        return self._reply(200, {"sid": sid, "turns": turns})

    def _handle_marked_replies(self):
        card_id = (parse_qs(urlparse(self.path).query).get("card_id") or [""])[0]
        store = _control_store()
        if not store:
            return self._reply(503, {"error": "control plane unavailable"})
        if not store.marked_reply_source(card_id):
            # A card without its first Conversation may still have no marks.
            card = store.card(card_id)
            if not card or card.get("deleted_at"):
                return self._reply(404, {"error": "card not found"})
        replies = store.marked_replies(card_id)
        old_by_conversation = {}
        for reply in replies:
            if reply["question_preview"] is None:
                old_by_conversation.setdefault(reply["conversation_id"], set()).add(
                    reply["source_index"])
        for conversation_id, indices in old_by_conversation.items():
            source = store.marked_reply_source(card_id, conversation_id)
            if not source or not source["transcript_path"] or _marked_replies is None:
                continue
            try:
                found = _marked_replies.questions_at_sources(
                    source["transcript_path"], source["agent"], indices)
            except OSError:
                continue
            for reply in replies:
                if reply["conversation_id"] == conversation_id and reply["source_index"] in found:
                    reply["question_preview"] = _marked_replies.question_preview(
                        found[reply["source_index"]])
        return self._reply(200, {"card_id": card_id, "replies": replies})

    def _marked_reply_question(self, body: dict):
        card_id = str(body.get("card_id") or "")
        reply_id = str(body.get("reply_id") or "")
        store = _control_store()
        if not store:
            return self._reply(503, {"error": "control plane unavailable"})
        saved = store.marked_reply_question(card_id, reply_id)
        if not saved:
            return self._reply(404, {"error": "标记不存在"})
        question = saved["question_text"]
        if question is None:
            # Older marks saved only a preview. Recover on demand from their
            # exact original Conversation, never the Card's current transcript.
            source = store.marked_reply_source(card_id, saved["conversation_id"])
            if _marked_replies is None:
                return self._reply(503, {"error": "reply reader unavailable"})
            try:
                found = (_marked_replies.questions_at_sources(
                    source["transcript_path"], source["agent"], {saved["source_index"]})
                    if source and source["transcript_path"] else {})
            except OSError:
                found = {}
            question = found.get(saved["source_index"])
            if question is None:
                return self._reply(410, {"error": "原会话记录已不可用，目前仅保留问题摘要"})
        return self._reply(200, {"reply_id": reply_id, "question": question})

    def _marked_reply_candidates(self, body: dict):
        if _marked_replies is None:
            return self._reply(503, {"error": "reply reader unavailable"})
        card_id = str(body.get("card_id") or "")
        selection = str(body.get("selection") or "")[:1000]
        try:
            offset = int(body.get("offset") or 0)
        except (TypeError, ValueError):
            return self._reply(400, {"error": "bad offset"})
        if offset < 0:
            return self._reply(400, {"error": "bad offset"})
        store = _control_store()
        if not store:
            return self._reply(503, {"error": "control plane unavailable"})
        source = store.marked_reply_source(card_id)
        if not source:
            return self._reply(404, {"error": "conversation not found"})
        try:
            rows = _marked_replies.replies(source["transcript_path"], source["agent"])
        except OSError:
            return self._reply(404, {"error": "transcript not found"})
        candidates, matched, total = _marked_replies.candidates(
            rows, selection, offset=offset)
        reply_numbers = {row["source_index"]: number
                         for number, row in enumerate(rows, start=1)}
        return self._reply(200, {"card_id": card_id,
                                 "conversation_id": source["conversation_id"],
                                 "matched": matched,
                                 "total": total,
                                 "reply_count": len(rows),
                                 "next_offset": offset + len(candidates)
                                 if offset + len(candidates) < total else None,
                                 "candidates": [{"source_index": row["source_index"],
                                                 "reply_number": reply_numbers[row["source_index"]],
                                                 "question_preview": _marked_replies.question_preview(
                                                     row["question"]),
                                                 "preview": row["text"][:500]}
                                                for row in candidates]})

    def _mark_reply(self, body: dict):
        if _marked_replies is None:
            return self._reply(503, {"error": "reply reader unavailable"})
        card_id = str(body.get("card_id") or "")
        conversation_id = str(body.get("conversation_id") or "")
        try:
            source_index = int(body.get("source_index"))
        except (ValueError, TypeError):
            return self._reply(400, {"error": "bad source_index"})
        store = _control_store()
        if not store:
            return self._reply(503, {"error": "control plane unavailable"})
        source = store.marked_reply_source(card_id, conversation_id)
        if not source:
            return self._reply(404, {"error": "conversation not found"})
        try:
            row = next((r for r in _marked_replies.replies(
                source["transcript_path"], source["agent"])
                if r["source_index"] == source_index), None)
        except OSError:
            return self._reply(404, {"error": "transcript not found"})
        if not row:
            return self._reply(409, {"error": "reply no longer available"})
        terminal_render = (_marked_reply_terminal.verified_snapshot(
            row["text"], body.get("terminal_snapshot"))
            if _marked_reply_terminal is not None else None)
        saved = store.save_marked_reply(card_id, conversation_id,
                                        source_index, row["text"], terminal_render,
                                        _marked_replies.question_preview(row["question"]),
                                        question_text=row["question"])
        return self._reply(200, {"reply": saved}) if saved else self._reply(
            404, {"error": "card not found"})

    def _unmark_reply(self, body: dict):
        store = _control_store()
        if not store:
            return self._reply(503, {"error": "control plane unavailable"})
        card_id = str(body.get("card_id") or "")
        reply_id = str(body.get("reply_id") or "")
        return self._reply(200, {"removed": store.remove_marked_reply(card_id, reply_id)})

    @staticmethod
    def _parse_weekly_report(text):
        """从 DD-006 周报 markdown 提取 (一句话总结, [亮点标题...])。
        总结优先取「已交付」段导语,回退到亮点标题拼接;亮点取各 bullet
        的 **加粗** 标题。纯字符串解析,不依赖 re。"""
        section = None
        highlights, delivered = [], []
        for ln in text.splitlines():
            s = ln.strip()
            if s.startswith("## "):
                h = s[3:]
                section = "hl" if "亮点" in h else ("deliver" if "交付" in h else "other")
                continue
            if section == "hl" and s.startswith("- ") and "**" in s:
                body = s[2:].strip()
                a = body.find("**"); b = body.find("**", a + 2)
                if b > a and body[a + 2:b].strip():
                    highlights.append(body[a + 2:b].strip())
            elif section == "deliver" and s and not s.startswith(("#", "-")):
                delivered.append(s)
        lead = None
        if delivered:
            lead = delivered[0].rstrip("：: ").replace("**", "").strip()
        elif highlights:
            lead = "、".join(highlights[:3])
        return lead, highlights[:5]

    def _handle_archive_weeks(self):
        """Completed/archived work grouped by ISO week, for the cockpit's 归档
        view. Sources: cache/archive/<ws>/<id>.json + status==done initiatives.
        Each week gets a derived one-line summary (+ a weekly-report snippet if
        DD-006 generated one)."""
        items = []
        if ARCHIVE_DIR.is_dir():
            for ws_dir in ARCHIVE_DIR.iterdir():
                if not ws_dir.is_dir():
                    continue
                for f in ws_dir.glob("*.json"):
                    try:
                        rec = json.loads(f.read_text())
                    except Exception:
                        continue
                    init = rec.get("initiative") or {}
                    items.append({"name": init.get("name") or init.get("id"),
                                  "ws": rec.get("from_workspace") or ws_dir.name,
                                  "kind": "archived",
                                  "id": init.get("id"),       # for 恢复 (unarchive)
                                  "when": rec.get("archived_at") or init.get("last_activity_at")})
        try:
            d = json.loads(DASHBOARD_JSON.read_text())
            for w in d.get("workspaces", []):
                for i in (w.get("initiatives") or []):
                    if i.get("status") == "done":
                        items.append({"name": i.get("name"), "ws": w.get("name"),
                                      "kind": "done", "when": i.get("last_activity_at")})
        except Exception:
            pass
        weeks = {}
        for it in items:
            iso = (it.get("when") or "")[:10]
            try:
                y, wk, _ = datetime.strptime(iso, "%Y-%m-%d").isocalendar()
            except Exception:
                continue
            key = f"{y}-W{wk:02d}"
            weeks.setdefault(key, []).append(it)
        cur_y, cur_wk, _ = datetime.now(timezone.utc).isocalendar()
        try:
            _en = (json.load(open(CACHE_DIR / "config.json")).get("lang") or "").lower()[:2] == "en"
        except Exception:
            _en = False
        out = []
        for key in sorted(weeks, reverse=True):
            its = sorted(weeks[key], key=lambda x: x.get("when") or "", reverse=True)
            try:
                y, w = int(key[:4]), int(key[6:])
                delta = (cur_y - y) * 52 + (cur_wk - w)
                if _en:
                    label = {0: "This week", 1: "Last week"}.get(delta, f"{delta} weeks ago" if delta > 1 else key)
                else:
                    label = {0: "本周", 1: "上周"}.get(delta, f"{delta} 周前" if delta > 1 else key)
            except Exception:
                label = key
            names = [it["name"] for it in its if it.get("name")]
            tally = ((f"Finished/archived {len(its)}: " + ", ".join(names[:4]) + ("…" if len(names) > 4 else "")) if _en
                     else (f"完成/归档 {len(its)} 项:" + "、".join(names[:4]) + ("…" if len(names) > 4 else "")))
            rep = DERIVED_DIR / "reports" / f"{key}.md"
            lead, highlights, has_report = None, [], False
            if rep.exists():
                try:
                    lead, highlights = self._parse_weekly_report(rep.read_text())
                    has_report = True
                except Exception:
                    pass
            out.append({"week": key, "label": label, "count": len(its),
                        "summary": lead or tally, "tally": tally,
                        "highlights": highlights, "has_report": has_report,
                        "items": its})
        return self._reply(200, {"weeks": out})

    def do_OPTIONS(self):
        self.send_response(204); self._cors(); self.end_headers()

    def _serve_favicon(self):
        # Return a 1x1 transparent SVG so browsers stop asking.
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><text y="13" font-size="14">\xf0\x9f\x97\x82\xef\xb8\x8f</text></svg>'
        self.send_response(200); self._cors()
        self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
        self.send_header("Content-Length", str(len(svg)))
        self.end_headers()
        self.wfile.write(svg)
        return
    def _handle_ping(self):
        control = {"available": _control_plane is not None, "path": str(Path(CACHE_DIR) / "control-plane.sqlite")}
        store = _control_store()
        if store is not None:
            try:
                snap = store.snapshot()
                control.update({"schema_version": snap["schema_version"],
                                "audit_ok": store.audit()["ok"]})
            except Exception as error:
                control["error"] = str(error)
        return self._reply(200, {
            "service": "claude-stray", "version": 2,
            "runtime": _RUNTIME_IDENTITY,
            "can_write_disk": True,  # the server CAN write to cache/
            "terminal": shutil.which("ttyd") is not None,
            "ttyd": shutil.which("ttyd") is not None,
            "control_plane": control,
            "subcard_context_fork": True,
        })
    def _handle_control_plane(self):
        store = _control_store()
        if store is None:
            return self._reply(503, {"error": "control plane unavailable"})
        try:
            return self._reply(200, {"snapshot": store.snapshot(), "audit": store.audit()})
        except Exception as error:
            return self._reply(500, {"error": str(error)})

    def _handle_control_plane_import(self, _body: dict):
        # Import is intentionally not a live-server operation. A browser,
        # stale client or old automation must not be able to project legacy
        # JSON back into the authoritative store while requests are in flight.
        return self._reply(410, {
            "ok": False,
            "error": "runtime legacy import is disabled",
            "maintenance": "python3 bin/control-plane.py --cache <cache> import",
        })

    def _handle_control_cards(self):
        store = _control_store()
        if store is None:
            return self._reply(503, {"error": "control plane unavailable"})
        try:
            return self._reply(200, {"cards": store.cards(),
                                     "workbench": store.workbench()})
        except Exception as error:
            return self._reply(500, {"error": str(error)})

    def _handle_turn_interrupt_candidate(self, body: dict):
        """Confirm one terminal Esc against durable Codex rollout evidence."""
        sid = str(body.get("sid") or "")
        event_id = str(body.get("event_id") or "")
        if not sid or not event_id:
            return self._reply(400, {"error": "sid and event_id are required"})
        store = _control_store()
        if store is None or _attention is None:
            return self._reply(503, {"error": "control plane unavailable"})
        try:
            result = _turn_interrupt.confirm_candidate(
                store, sid=sid, transcript_resolver=_session_jsonl_path,
                task_state=_attention.codex_task_state, event_id=event_id,
            )
            if result.get("confirmed"):
                _publish_live_status_change()
            return self._reply(200, result)
        except (_control_plane.StaleGenerationError,
                _control_plane.StaleRevisionError,
                _control_plane.ConflictError) as error:
            return self._reply(409, {"error": str(error)})
        except Exception as error:
            return self._reply(500, {"error": str(error)})

    def _control_card_id_from_query(self) -> str:
        from urllib.parse import parse_qs
        query = parse_qs(urlparse(self.path).query)
        identity = str((query.get("card_id") or query.get("identity") or [""])[0])
        store = _control_store()
        return store.resolve_card_id(identity) if store is not None else ""

    def _handle_control_card_state(self):
        # A SessionStart hook persists only a version-neutral inbox fact. The
        # serve owner must consume it before answering authoritative state;
        # binding must not depend on a separate /api/live subscriber existing.
        _drain_attention_inbox()
        store = _control_store()
        card_id = self._control_card_id_from_query()
        if store is None:
            return self._reply(503, {"error": "control plane unavailable"})
        if not card_id:
            return self._reply(404, {"error": "card not found"})
        state = store.public_state(card_id)
        return self._reply(200, state) if state else self._reply(404, {"error": "card not found"})

    def _handle_control_card_events(self):
        from urllib.parse import parse_qs
        store = _control_store()
        card_id = self._control_card_id_from_query()
        if store is None:
            return self._reply(503, {"error": "control plane unavailable"})
        if not card_id:
            return self._reply(404, {"error": "card not found"})
        query = parse_qs(urlparse(self.path).query)
        try:
            limit = int((query.get("limit") or [20])[0])
        except (TypeError, ValueError):
            limit = 20
        return self._reply(200, {"card_id": card_id,
                                 "events": store.events(card_id, limit=limit)})

    def _handle_card_open(self, body: dict):
        """Unified OpenCard(card_id); legacy sid lookup is contained here."""
        store = _control_store()
        if store is None:
            return self._reply(503, {"error": "control plane unavailable"})
        card_id = store.resolve_card_id(body.get("card_id") or body.get("identity") or "")
        if not card_id:
            return self._reply(404, {"error": "card not found"})
        try:
            wb = store.apply_workbench(
                "open", card_id,
                expected_revision=body.get("expected_revision"),
                event_id=body.get("event_id"),
            )
        except _control_plane.StaleRevisionError as error:
            return self._reply(409, {"error": "stale_revision", "detail": str(error),
                                     "workbench": store.workbench()})
        state = store.public_state(card_id)
        card, attempt = state["card"], state.get("attempt") or {}
        identity = card.get("current_session_id") or attempt.get("token") or ""
        read_only = card.get("runtime_policy") == "hibernated"
        # Codex starts under a launch token and learns its SID from the hook.
        # Rekey the live adapter before resolving the URL; otherwise the first
        # card-first reopen after SessionBound sees a healthy ttyd only under
        # its old token and incorrectly reports no terminal.
        _rekey_captured_terminals()
        terminal_key = identity if identity in _TERMINALS else str(attempt.get("token") or "")
        terminal = (
            _TERMINALS.get(terminal_key)
            if terminal_key and not read_only else None
        )
        _sync_terminal_tabs_from_control(store)
        return self._reply(200, {
            "ok": True, "card_id": card_id, "identity": identity,
            "url": self._term_url(terminal_key) if terminal else None,
            "state": state, "workbench": wb,
            "presentation": "history" if read_only else "terminal",
            "read_only": read_only,
            "can_continue": read_only and card.get("work_state") != "archived",
        })

    def _handle_card_close(self, body: dict):
        """CloseTab(card_id) changes desired view only; runtime is untouched."""
        store = _control_store()
        if store is None:
            return self._reply(503, {"error": "control plane unavailable"})
        card_id = store.resolve_card_id(body.get("card_id") or body.get("identity") or "")
        if not card_id:
            return self._reply(404, {"error": "card not found"})
        state = store.public_state(card_id)
        try:
            wb = store.apply_workbench(
                "close", card_id,
                expected_revision=body.get("expected_revision"),
                event_id=body.get("event_id"),
            )
        except _control_plane.StaleRevisionError as error:
            return self._reply(409, {"error": "stale_revision", "detail": str(error),
                                     "workbench": store.workbench()})
        card, attempt = state["card"], state.get("attempt") or {}
        _sync_terminal_tabs_from_control(store)
        return self._reply(200, {"ok": True, "card_id": card_id, "workbench": wb,
                                 "runtime_preserved": True})

    def _handle_lan_get(self):
        """DD-040: current phone-access state for the cockpit toggle."""
        return self._reply(200, _lan_state())

    def _handle_lan(self, body: dict):
        """DD-040: toggle phone access at runtime. {enable:true} starts the LAN
        listener (+token+URL); {enable:false} stops it. Loopback/desktop is
        never affected. Toggling is a local-trust action — fine from loopback,
        and from a phone only if it already holds the token."""
        if body.get("enable"):
            return self._reply(200, _lan_enable())
        return self._reply(200, _lan_disable())

    def _handle_happy_get(self):
        """DD-041 slice 2: current global Happy-bridge state for the cockpit
        toggle. Adds the register-pass status so the panel can show progress."""
        return self._reply(200, {**_happy_state(), "register": dict(_HAPPY_PASS)})

    def _handle_agent_get(self):
        """DD-045: which agents are available + the current default."""
        return self._reply(200, _agent_state())

    def _handle_agent(self, body: dict):
        """DD-045: set the default agent for new cards. {agent:"codex"} writes
        config.default_agent → the NEXT '新建任务' uses it. Rejects an agent whose
        CLI is absent (falls back to claude). Per-machine, no restart."""
        name = (body.get("agent") or "").strip()
        landed = _set_default_agent_config(name)
        return self._reply(200, {**_agent_state(), "set": landed})

    def _handle_happy(self, body: dict):
        """DD-041 slice 2: flip the global Happy bridge at runtime. {enable:true}
        writes config.happy_terminal=true → the NEXT terminal opens under happy
        (one process, drivable from stray's terminal AND the Happy phone app);
        {enable:false} → bare claude. Per-machine, local-trust (same model as the
        LAN toggle). No-op-with-hint when happy isn't installed."""
        enable = bool(body.get("enable"))
        if enable and not _has_happy():
            return self._reply(200, {**_happy_state(),
                "error": "happy 未安装(`bash -lc 'command -v happy'` 找不到)。装好再开。"})
        _set_happy_config(enable)
        return self._reply(200, _happy_state())

    def _handle_happy_register(self, body: dict):
        """DD-041 slice 4: kick a register pass — for each idle active card with no
        live terminal, briefly `happy --resume <sid>` to register it with the
        Happy daemon (so the phone can see/wake it) then graceful-stop to free
        memory. Runs in the BACKGROUND (each card can take ~tens of seconds);
        poll /api/happy for progress. Returns 202 if it kicked, 200 if one's
        already running or Happy is off."""
        if not _happy_enabled():
            return self._reply(200, {"ok": False, "reason": "Happy 未开启(先打开全局开关)",
                                     "register": dict(_HAPPY_PASS)})
        if _HAPPY_PASS.get("running"):
            return self._reply(200, {"ok": True, "already": True, "register": dict(_HAPPY_PASS)})
        try:
            cap = max(1, min(40, int(body.get("cap") or 12)))
        except Exception:
            cap = 12
        force = bool(body.get("force"))
        exclude = body.get("exclude") or []
        threading.Thread(target=_happy_register_pass,
                         kwargs={"cap": cap, "force": force, "exclude": exclude},
                         daemon=True, name="ccw-happy-register").start()
        return self._reply(202, {"ok": True, "started": True, "register": dict(_HAPPY_PASS)})

    def _handle_live(self):
        return self._reply(200, {"live": _ui_live_snapshot()})

    def _handle_sent_files(self):
        """DD-040/DD-059: files a Card handed the user via SendUserFile.

        Extraction stamps evidence into ``cache/sessions/<sid>.json``.  A raw
        Session id is only an alias, though: resume and /clear keep the stable
        Card while moving the terminal to another sid.  Card requests therefore
        aggregate every authoritative Session alias; old sid-only clients are
        resolved to their Card when possible and remain exact-session fallbacks
        for resident chat or other unbound conversations.

        No retention by design: these are the user's own temp files. The original
        path IS the source of truth — entries whose files no longer exist are
        dropped here, so the filmstrip naturally shrinks as /tmp gets cleaned
        (no accumulation, no broken thumbnails)."""
        from urllib.parse import parse_qs as _pqs
        qs = _pqs(urlparse(self.path).query)
        sid = (qs.get("sid") or [""])[0]
        requested_card_id = (qs.get("card_id") or qs.get("card") or [""])[0]
        if not sid or "/" in sid or ".." in sid:
            if not requested_card_id:
                return self._reply(400, {"error": "bad sid"})
            sid = ""

        card_id = ""
        session_ids: list[str] = []
        store = _control_store()
        if requested_card_id:
            try:
                resolved = store.card_session_ids(requested_card_id) if store else None
            except Exception:
                resolved = None
            if not resolved:
                return self._reply(404, {"error": "card not found"})
            card_id, session_ids = resolved
        elif sid and store:
            # Compatibility clients still send only the current runtime SID.
            # Resolve it at the server boundary so a resumed Card cannot lose
            # the images attached to its durable Conversation.
            try:
                resolved = store.card_session_ids(sid)
            except Exception:
                resolved = None
            if resolved:
                card_id, session_ids = resolved
        if not session_ids and sid:
            session_ids = [sid]

        live = _artifact_images.live_sent_files(
            CACHE_DIR / "sessions", session_ids,
        )
        return self._reply(200, {
            "card_id": card_id or None,
            "sent_files": live,
        })

    def _artifact_allowlist(self) -> set:
        """Every file path the agent explicitly handed the user via SendUserFile,
        across all cached sessions, resolved to realpath. /api/artifact serves a
        file ONLY if it is in here — so the endpoint can never read an arbitrary
        path off disk, only artifacts a session actually produced."""
        allow = set()
        sess_dir = CACHE_DIR / "sessions"
        try:
            files = list(sess_dir.glob("*.json"))
        except Exception:
            return allow
        for jf in files:
            allow.update(_artifact_images.session_artifact_paths(jf))
        return allow

    def _handle_artifact(self):
        """DD-040: serve a SendUserFile artifact (image/report) for the cockpit.
        Allowlisted to paths a session actually sent — not a general file proxy."""
        from urllib.parse import parse_qs as _pqs
        qs = _pqs(urlparse(self.path).query)
        p = (qs.get("p") or [""])[0]
        sid = (qs.get("sid") or [""])[0]
        if not p:
            return self._reply(400, {"error": "missing p"})
        real = os.path.realpath(p)
        if sid and ("/" in sid or ".." in sid):
            return self._reply(400, {"error": "bad sid"})
        allowed = (
            _artifact_images.session_artifact_paths(
                CACHE_DIR / "sessions" / f"{sid}.json"
            ) if sid else self._artifact_allowlist()
        )
        if real not in allowed:
            return self._reply(403, {"error": "not an allowlisted artifact"})
        if not os.path.isfile(real):
            return self._reply(404, {"error": "artifact gone", "path": p})
        source = Path(real)
        revision = _artifact_images.file_revision(source)
        requested_revision = (qs.get("v") or [""])[0]
        cache_control = (
            "private, max-age=31536000, immutable"
            if revision and requested_revision == revision else "no-store"
        )
        if (qs.get("thumb") or [""])[0] == "1":
            thumbnail = _artifact_images.cached_thumbnail(
                source, Path(CACHE_DIR) / "artifact-thumbnails",
            )
            if thumbnail is not None:
                return self._serve_file(
                    thumbnail, "image/jpeg", cache_control=cache_control,
                )
        return self._serve_file(source, cache_control=cache_control)

    def _handle_data(self):
        active_sid = ""
        view = ""
        archive_records = None
        archive_sids = None
        try:
            _rekey_captured_terminals()
        except Exception:
            pass
        # The open V3 workbench identifies its current sid. Refresh that one
        # card on the short hot TTL while every other quiet card stays at 120s.
        # This only schedules background work; /api/data always serves promptly.
        try:
            query = parse_qs(urlparse(self.path).query)
            active_sid = (query.get("active_sid") or [""])[0]
            view = (query.get("view") or [""])[0]
            if active_sid:
                _request_codeloc_refresh(active_sid, _CODELOC_ACTIVE_TTL)
        except Exception:
            pass
        data = {}
        try: data["mindmap"] = json.load(open(DASHBOARD_JSON))
        except Exception: data["mindmap"] = None
        try:
            archive_records, archive_sids = _archive_snapshot()
        except Exception:
            pass
        data["mindmap"] = _canonical_card_mindmap(
            data["mindmap"], archived_sids=archive_sids,
        )
        # user-local config passthrough (lang, main_workspaces tier split …)
        try: data["config"] = json.load(open(CACHE_DIR / "config.json"))
        except Exception: data["config"] = {}
        # DD-060 is one disposable, validated derived snapshot.  Keep it out
        # of config.json so test/demo seed data cannot become a competing
        # production writer; the old config field remains a browser-only
        # compatibility fallback during rollout.
        try:
            data["work_map_snapshot"] = _WORK_MAP.load() if _WORK_MAP else None
            data["work_map_status"] = _WORK_MAP.status() if _WORK_MAP else {
                "state": "unavailable",
            }
        except Exception as e:
            data["work_map_snapshot"] = None
            data["work_map_status"] = {"state": "error", "error": str(e)}
        try:
            workbench = _control_store().workbench() if _control_store() else {}
            data["project_layout"] = workbench.get("project_layout") or {}
            data["project_layout_revision"] = workbench.get("revision", 0)
        except Exception:
            data["project_layout"] = {}
            data["project_layout_revision"] = 0
        try:
            worklines = _control_store().workline_layout() if _control_store() else {}
            data["workline_layout"] = worklines.get("structure") or {}
            data["workline_layout_revision"] = worklines.get("revision", 0)
        except Exception:
            data["workline_layout"] = {}
            data["workline_layout_revision"] = 0
        # DD-045: which agents are available + the default (for the 新建任务 selector)
        try: data["agents"] = _agent_state()
        except Exception: data["agents"] = {"available": ["claude"], "default": "claude"}
        # No mock/sample cards. An empty board shows an honest onboarding state
        # (first-sync progress, or "no recent sessions" with real next steps),
        # driven by data["sync"] below — never fake data.
        data["demo"] = False
        # (DD-033: the DD-016 render-time dedup safety net was removed — the
        # mechanical assembler builds exactly one card per session, so
        # same-session duplicates are structurally impossible.)
        # Real-time: overlay the freshest Layer-1 当前状态 onto cards whose
        # session was re-summarized after the dashboard was written, so the
        # active card reflects your latest turn without waiting for classify.
        try:
            _freshen_progress_from_summaries(data.get("mindmap"))
        except Exception:
            pass
        try:
            _apply_anchor_overrides(data.get("mindmap"))  # DD-037: instant 主标题
        except Exception:
            pass
        # Stable Card identity and newly-created Card shells were normalized by
        # _canonical_card_mindmap before any per-card enrichment.
        try:
            _attach_code_location(data.get("mindmap"))  # DD-022-A: real worktree/branch
            _attach_resource_urls(data.get("mindmap"))  # DD-026: backfill/reconstruct urls
            _attach_resource_identity(data.get("mindmap"))  # DD-035 S1: canonical type/identity
            _attach_resource_status(data.get("mindmap"))   # DD-035 S2: live status overlay
            _attach_resource_events(data.get("mindmap"))   # DD-035 S4: transition events
            _attach_milestones(data.get("mindmap"))         # DD-037: active milestone per card
            _attach_parked(data.get("mindmap"))            # DD-038: 挂起 overlay
            _attach_dimmed(data.get("mindmap"))            # 手动「降为闲置」overlay
            _DASHBOARD_LAST_VIEW[0] = time.time()           # DD-035: keep the poll awake
        except Exception:
            pass
        # Sync health for the empty/first-run state + configured AI worker.
        try:
            data["resource_inbox"] = _resource_inbox.Inbox(_control_store()).counts() if _control_store() else {}
        except Exception:
            data["resource_inbox"] = {"error":"收件箱暂不可用"}
        data["sync"] = _read_sync_status()
        worker = _background_worker()
        data["worker"] = {"agent": worker.name, "cli": worker.cli,
                          "ok": worker.available()}
        data["claude_ok"] = bool(shutil.which("claude"))  # legacy clients
        # DD-034 single-button: merge jobs + each job's landing readiness, so the
        # sub-card row can render one 「合并中…/落地受阻」 status (the FF is auto).
        try:
            jobs = (_merge.load(str(MERGE_JOBS_JSON)).get("jobs", []) if _merge else [])
            for j in jobs:
                try:
                    j["land"] = _subcard_api.landing_state(j)
                except Exception:
                    j["land"] = {}
            data["merge_jobs"] = jobs
        except Exception:
            data["merge_jobs"] = []
        try:
            locations = json.load(open(LOCATIONS_JSON))
            wanted = set(_dashboard_session_ids(data.get("mindmap")))
            if active_sid:
                wanted.add(active_sid)
            data["locations"] = _scoped_locations(locations, wanted)
        except Exception:
            data["locations"] = None
        # The ordinary board only renders current-week explicit archives.
        # Older history has its own compact /api/archive-weeks endpoint; do not
        # resend every historical task/artifact on each fallback snapshot.
        data["archived"] = _recent_archive_records(records=archive_records)
        if view == "workbench":
            _compact_workbench_tasks(data)
        sys.path.insert(0, str(REPO_ROOT / "bin"))
        # Lifecycle state so the dashboard banner can hot-refresh.
        try:
            from _lifecycle import status as _lifecycle_status
            data["lifecycle"] = _lifecycle_status()
        except Exception as e:
            data["lifecycle"] = {"paused": False, "_err": str(e)}
        # Cost-alarm snapshot. Always include in response (future DD-004
        # banner reads this). Console emits only when level WORSENS
        # (avoids spam from repeated polls at the same level).
        try:
            from _cost_alarm import snapshot as _cost_snap, format_console_line
            snap = _cost_snap()
            data["cost_alarm"] = snap
            _emit_cost_alarm_if_worsened(snap)
        except Exception as e:
            data["cost_alarm"] = {"level": "ok", "_err": str(e)}
        return self._reply(200, data)
    def _handle_derived(self):
        # DD-006 derived feature payloads, all in one shot for the
        # sidebar widgets. Each entry is the latest.json of that
        # feature, or null if it hasn't been generated yet.
        out = {}
        for feat in ("suggestions", "tips", "wellness"):
            f = DERIVED_DIR / feat / "latest.json"
            try:
                out[feat] = json.loads(f.read_text()) if f.exists() else None
            except Exception:
                out[feat] = None
        # Weekly report: list available reports + most recent
        weekly: dict = {"latest": None, "available": []}
        reports_dir = DERIVED_DIR / "reports"
        if reports_dir.is_dir():
            md_files = sorted(reports_dir.glob("*.md"), reverse=True)
            weekly["available"] = [f.stem for f in md_files][:12]
            if md_files:
                weekly["latest"] = {
                    "week": md_files[0].stem,
                    "generated_at": json.loads(
                        (reports_dir / ".last_run.json").read_text()
                    ).get("at") if (reports_dir / ".last_run.json").exists() else None,
                }
        out["weekly"] = weekly
        return self._reply(200, out)
    def _handle_weekly_report(self):
        from urllib.parse import parse_qs as _pqs
        qs = _pqs(urlparse(self.path).query)
        week = (qs.get("week") or [""])[0]
        if not re.match(r"^\d{4}-W\d{2}$", week):
            return self._reply(400, {"error": "week must be YYYY-Www"})
        md_path = DERIVED_DIR / "reports" / f"{week}.md"
        if not md_path.exists():
            return self._reply(404, {"error": "report not generated"})
        return self._reply(200, {
            "week": week,
            "markdown": md_path.read_text(),
        })
    def _handle_version(self):
        # Last-known update snapshot (written by startup check + the
        # 24h background recheck thread). Browser polls this for the
        # update banner; we never block on a fresh fetch here.
        try:
            import _updates
            snap = _updates.read_state()
        except Exception as e:
            snap = {"error": str(e)}
        return self._reply(200, snap or {})
    def _reader_card(self, card_id: str):
        try:
            doc = json.loads(DASHBOARD_JSON.read_text())
        except Exception:
            doc = {}
        # Reader requests use the durable ``card::uuid`` from the workbench.
        # Normalize the derived dashboard row before lookup, exactly as
        # /api/data does, so an older ``card::<sid>`` row keeps its artifacts.
        doc = _canonical_card_mindmap(doc)
        for ws in doc.get("workspaces", []) or []:
            for card in ws.get("initiatives", []) or []:
                if card.get("id") == card_id:
                    # Reader requests used to consume the raw dashboard file,
                    # bypassing the same URL/identity/status overlays applied
                    # by /api/data.  Enrich this one card through that canonical
                    # chain so both surfaces show identical titles and states.
                    wrapper = {"workspaces": [{"initiatives": [card]}]}
                    _attach_resource_urls(wrapper)
                    _attach_resource_identity(wrapper)
                    _attach_resource_status(wrapper)
                    return card
        # A newly-created DD-048 Card exists before dashboard.json has a
        # transcript-derived row.  Build the same minimal compatibility
        # projection from the authoritative Card instead of returning 404 and
        # leaving the resource rail in an eternal loading state.
        store = _control_store()
        if store is None:
            return None
        try:
            resolved = store.resolve_card_id(card_id)
            state = store.card(resolved) if resolved else None
        except Exception:
            state = None
        if not state:
            return None
        sessions = [row.get("sid") for row in state.get("sessions") or [] if row.get("sid")]
        cwd = state.get("worktree") or state.get("cwd") or ""
        card = {
            "id": state["id"],
            "name": state.get("name") or "新任务",
            "agent": state.get("agent") or "claude",
            "status": state.get("work_state") or "active",
            "sessions": sessions,
            "origin_session": sessions[0] if sessions else None,
            "session": state.get("current_session_id") or (sessions[-1] if sessions else None),
            "linked_cwds": [cwd] if cwd else [],
            "code_location": {
                "main_repo": state.get("cwd") or cwd,
                "worktree": state.get("worktree"),
            },
            "artifacts": [],
            "_pending": not bool(sessions),
        }
        return card
    def _handle_reader_resources(self):
        if _READER is None:
            return self._reply(503, {"error": "reader unavailable"})
        q = parse_qs(urlparse(self.path).query)
        card_id = (q.get("card") or q.get("id") or [""])[0]
        card = self._reader_card(card_id)
        if not card:
            return self._reply(404, {"error": "card not found"})
        data = self._collect_reader_resources(card)
        if data is None:
            return self._reply(503, {"error": "control plane unavailable"})
        store = _control_store()
        workbench = store.workbench()
        data["state"] = (
            workbench.get("reader_by_card", {}).get(card_id)
            or {"open": [], "active": None, "mode": "hidden", "ratio": 0.52}
        )
        data["workbench_revision"] = workbench["revision"]
        return self._reply(200, data)
    def _collect_reader_resources(self, card: dict):
        """Collect one Card's Reader facts without transferring authority."""
        sids = card.get("sessions") or ([card.get("origin_session")] if card.get("origin_session") else [])
        root = ""
        metas = []
        for sid in sids:
            if not sid:
                continue
            try:
                meta = json.loads((CACHE_DIR / "sessions" / f"{sid}.json").read_text())
                metas.append(meta)
                root = root or meta.get("cwd") or ""
            except Exception:
                pass
            root = root or _resume_cwd_for(sid)
        root = root or ((card.get("linked_cwds") or [""])[0])
        # A legacy card's repository may have moved or been deleted while its
        # MR/Issue/deployment artifacts are still valuable.  Registry.collect
        # safely yields no local files for a missing root, but can still upgrade
        # those remote artifacts into the new resource model.  Do not let an
        # unavailable workspace erase an existing card's external resources.
        root = root or str(CACHE_DIR / "missing-workspace")
        data = _READER.collect(card, root, metas)
        if _RESOURCE_ENRICHER is not None:
            data["resources"] = _RESOURCE_ENRICHER.overlay_and_schedule(
                card, data.get("resources") or [], _READER)
        store = _control_store()
        if store is None:
            return None
        card_id = str(card.get("id") or "")
        hidden = {
            rid for rid, override in store.resource_overrides(card_id).items()
            if override.get("hidden")
        }
        if hidden:
            data["resources"] = [
                item for item in data.get("resources") or []
                if item.get("id") not in hidden
            ]
        return data
    def _handle_delivery_map(self):
        if _DELIVERY_MAP is None or _READER is None:
            return self._reply(503, {"error": "delivery map unavailable"})
        q = parse_qs(urlparse(self.path).query)
        requested = (q.get("card") or q.get("id") or [""])[0]
        try:
            store, root_state, root, cards, resources_by_card = (
                _collect_delivery_map_family(requested))
            resolver = getattr(store, "resolve_card_id", None)
            requested_card_id = (
                resolver(requested) if callable(resolver) else requested
            ) or requested
            root_id = str(root_state["id"])
            resource_overrides = store.resource_overrides(root_id)
            dependency_overrides = store.resource_dependency_overrides(root_id)
            if (q.get("refresh") or [""])[0] in {"1", "true", "yes"}:
                if _DELIVERY_MAP_COORDINATOR is not None:
                    _DELIVERY_MAP_COORDINATOR.force(root_id)
                scheduled = _DELIVERY_MAP.refresh(
                    root, cards, resources_by_card,
                    resource_overrides=resource_overrides,
                    dependency_overrides=dependency_overrides,
                )
                if (_DELIVERY_MAP_COORDINATOR is not None
                        and scheduled is not False):
                    _DELIVERY_MAP_COORDINATOR.mark_dispatched(root_id)
            result = _DELIVERY_MAP.assemble(
                root, cards, resources_by_card,
                resource_overrides=resource_overrides,
                dependency_overrides=dependency_overrides,
            )
            _mark_delivery_map_view(root_id)
            # Opening the work surface is itself a bounded, high-intent signal:
            # never expose an unfiltered Reader inventory for up to 45 minutes
            # while waiting for the quiet fallback.  One pending job/backoff per
            # root is still enforced inside DeliveryMapService.refresh().
            if ((q.get("refresh") or [""])[0] not in {"1", "true", "yes"}
                    and result.get("map_state") in {"deterministic", "stale"}):
                scheduled = _DELIVERY_MAP.refresh(
                    root, cards, resources_by_card,
                    resource_overrides=resource_overrides,
                    dependency_overrides=dependency_overrides,
                )
                if (_DELIVERY_MAP_COORDINATOR is not None
                        and scheduled is not False):
                    _DELIVERY_MAP_COORDINATOR.mark_dispatched(root_id)
                if scheduled:
                    result = _DELIVERY_MAP.assemble(
                        root, cards, resources_by_card,
                        resource_overrides=resource_overrides,
                        dependency_overrides=dependency_overrides,
                    )
            result = {**result, "requested_card_id": requested_card_id}
        except KeyError as error:
            return self._reply(404, {"error": str(error)})
        except RuntimeError as error:
            return self._reply(503, {"error": str(error)})
        except Exception as error:
            return self._reply(500, {
                "error": "delivery map assembly failed", "detail": str(error)[:300],
            })
        return self._reply(200, result)

    def _handle_delivery_open_target(self):
        if _DELIVERY_MAP is None or _READER is None:
            return self._reply(503, {"error": "delivery map unavailable"})
        q = parse_qs(urlparse(self.path).query)
        requested = (q.get("card") or q.get("card_id") or [""])[0]
        resource_id = (q.get("resource") or q.get("resource_id") or [""])[0]
        mr_context = (q.get("mr") or q.get("mr_context") or [""])[0]
        if not requested or not resource_id:
            return self._reply(400, {"error": "card and resource are required"})
        try:
            store, root_state, root, cards, resources_by_card = (
                _collect_delivery_map_family(requested))
            root_id = str(root_state["id"])
            projection = _DELIVERY_MAP.assemble(
                root, cards, resources_by_card,
                resource_overrides=store.resource_overrides(root_id),
                dependency_overrides=store.resource_dependency_overrides(root_id),
            )
            _mark_delivery_map_view(root_id)
            resource = next((
                row for row in projection.get("resources") or []
                if row.get("id") == resource_id
                or resource_id in (row.get("alias_ids") or [])
            ), None)
            if not resource:
                return self._reply(404, {"error": "resource not found"})
            target = _delivery_map.resolve_open_target(
                resource, mr_context=mr_context)
        except KeyError as error:
            return self._reply(404, {"error": str(error)})
        except Exception as error:
            return self._reply(500, {
                "error": "open target resolution failed", "detail": str(error)[:300],
            })
        status = 409 if target.get("state") == "choose" else (
            503 if target.get("state") == "error" else 200)
        return self._reply(status, {
            "root_card_id": root_id,
            "resource_id": resource["id"],
            "reader_resource_id": (
                resource.get("reader_resource_id") or resource["id"]),
            "alias_ids": list(resource.get("alias_ids") or []),
            **target,
        })

    def _handle_delivery_dependency(self, body: dict):
        if _DELIVERY_MAP is None or _READER is None:
            return self._reply(503, {"error": "delivery map unavailable"})
        requested = str(body.get("card") or body.get("card_id") or "").strip()
        dependent = str(body.get("dependent") or "").strip()
        prerequisite = str(body.get("prerequisite") or "").strip()
        decision = str(body.get("decision") or "").strip()
        if (not requested or not dependent or not prerequisite
                or decision not in _control_plane.DEPENDENCY_OVERRIDE_DECISIONS):
            return self._reply(400, {
                "error": "card, dependent, prerequisite and a valid decision are required",
            })
        try:
            store, root_state, root, cards, resources_by_card = (
                _collect_delivery_map_family(requested))
            root_id = str(root_state["id"])
            resource_overrides = store.resource_overrides(root_id)
            current_rows = store.resource_dependency_overrides(root_id)
            current = next((
                row for row in current_rows
                if row["dependent_resource_id"] == dependent
                and row["prerequisite_resource_id"] == prerequisite
            ), None)
            projection = _DELIVERY_MAP.assemble(
                root, cards, resources_by_card,
                resource_overrides=resource_overrides,
                dependency_overrides=current_rows,
            )
            same_delivery = any(
                {dependent, prerequisite} <= {mr["id"] for mr in delivery["mrs"]}
                for delivery in projection.get("deliveries") or []
            )
            if not same_delivery:
                return self._reply(404, {
                    "error": "dependency endpoints are not MRs in one delivery",
                })
            hypothetical = [
                row for row in current_rows
                if not (
                    row["dependent_resource_id"] == dependent
                    and row["prerequisite_resource_id"] == prerequisite
                )
            ] + [{
                "dependent_resource_id": dependent,
                "prerequisite_resource_id": prerequisite,
                "decision": decision,
                "reason": body.get("reason"),
            }]
            # Validate the complete confirmed subgraph before committing the
            # user command.  A rejected cycle never reaches authoritative state.
            _DELIVERY_MAP.assemble(
                root, cards, resources_by_card,
                resource_overrides=resource_overrides,
                dependency_overrides=hypothetical,
            )
            changed = store.set_resource_dependency_override(
                root_id, dependent, prerequisite,
                decision=decision, reason=body.get("reason"),
                expected_revision=body.get(
                    "expected_revision", int((current or {}).get("revision") or 0)),
                event_id=body.get("event_id"),
            )
        except _control_plane.StaleRevisionError as error:
            return self._reply(409, {"error": "stale_revision", "detail": str(error)})
        except ValueError as error:
            code = "dependency_cycle" if "dependency cycle" in str(error) else "invalid_dependency"
            return self._reply(409, {"error": code, "detail": str(error)})
        except KeyError as error:
            return self._reply(404, {"error": str(error)})
        except RuntimeError as error:
            return self._reply(503, {"error": str(error)})
        except Exception as error:
            return self._reply(500, {
                "error": "dependency override failed", "detail": str(error)[:300],
            })
        return self._reply(200, {"ok": True, **changed})

    def _handle_delivery_resource(self, body: dict):
        if _DELIVERY_MAP is None or _READER is None:
            return self._reply(503, {"error": "delivery map unavailable"})
        requested = str(body.get("card") or body.get("card_id") or "").strip()
        resource_id = str(body.get("resource_id") or "").strip()
        action = str(body.get("action") or "").strip()
        if not requested or not resource_id or action not in {
                "remove", "restore", "keep", "unkeep"}:
            return self._reply(400, {
                "error": "card, resource_id and a valid resource action are required",
            })
        try:
            store, root_state, root, cards, resources_by_card = (
                _collect_delivery_map_family(requested))
            root_id = str(root_state["id"])
            overrides = store.resource_overrides(root_id)
            projection = _DELIVERY_MAP.assemble(
                root, cards, resources_by_card,
                resource_overrides=overrides,
                dependency_overrides=store.resource_dependency_overrides(root_id),
            )
            known_ids = {row["id"] for row in projection.get("resources") or []}
            known_ids.update(overrides)
            if resource_id not in known_ids:
                return self._reply(404, {"error": "resource not found in delivery map"})
            current = overrides.get(resource_id) or {}
            changed = store.set_resource_override(
                root_id, resource_id,
                map_excluded=(action == "remove") if action in {
                    "remove", "restore"} else None,
                pinned=(action == "keep") if action in {"keep", "unkeep"} else None,
                expected_revision=body.get(
                    "expected_revision", current.get("revision", 0)),
                event_id=body.get("event_id"),
            )
        except _control_plane.StaleRevisionError as error:
            return self._reply(409, {"error": "stale_revision", "detail": str(error)})
        except KeyError as error:
            return self._reply(404, {"error": str(error)})
        except Exception as error:
            return self._reply(500, {
                "error": "delivery resource override failed", "detail": str(error)[:300],
            })
        return self._reply(200, {
            "ok": True, "root_card_id": root_id, "resource_id": resource_id,
            "removed": bool(changed.get("map_excluded")),
            "pinned": bool(changed.get("pinned")),
            "revision": changed.get("revision"),
        })
    def _handle_reader_content(self):
        if _READER is None:
            return self._reply(503, {"error": "reader unavailable"})
        q = parse_qs(urlparse(self.path).query)
        rid = (q.get("rid") or [""])[0]
        card_id = (q.get("card") or [""])[0]
        out = _READER.content(rid, card_id)
        return self._reply(200, out) if out is not None else self._reply(404, {"error": "resource not found"})
    def _handle_reader_state(self):
        q = parse_qs(urlparse(self.path).query)
        card_id = (q.get("card") or [""])[0]
        store = _control_store()
        if store is None:
            return self._reply(503, {"error": "control plane unavailable"})
        if not card_id or store.resolve_card_id(card_id) != card_id:
            return self._reply(404, {"error": "card not found"})
        workbench = store.workbench()
        state = (
            workbench.get("reader_by_card", {}).get(card_id)
            or {"open": [], "active": None, "mode": "hidden", "ratio": 0.52}
        )
        return self._reply(200, {
            "state": state, "workbench_revision": workbench["revision"],
        })
    def _serve_reader_preview(self, path: str):
        if _READER is None:
            return self._reply(503, {"error": "reader unavailable"})
        rest = path[len("/preview/"):]
        rid, _, rel = rest.partition("/")
        hit = _READER.preview_file(rid, rel)
        if not hit:
            return self._reply(404, {"error": "preview not found"})
        file_path, ctype = hit
        data = file_path.read_bytes()
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)
    # Exact-path GET routes (zero-arg handler methods; query via self.path).
    _GET_ROUTES = {
        "/favicon.ico": "_serve_favicon",
        "/ping": "_handle_ping",
        "/api/live": "_handle_live",
        "/api/events": "_handle_sse",
        "/api/transcript": "_handle_transcript",
        "/api/sent-files": "_handle_sent_files",
        "/api/artifact": "_handle_artifact",
        "/api/archive-weeks": "_handle_archive_weeks",
        "/api/subtasks": "_handle_subtasks",
        "/api/data": "_handle_data",
        "/api/lan": "_handle_lan_get",
        "/api/card-command": "_handle_card_command_get",
        "/api/happy": "_handle_happy_get",
        "/api/agent": "_handle_agent_get",
        "/api/retranslate": "_handle_retranslate_get",
        "/api/derived": "_handle_derived",
        "/api/weekly-report": "_handle_weekly_report",
        "/api/version": "_handle_version",
        "/api/control-plane": "_handle_control_plane",
        "/api/cards": "_handle_control_cards",
        "/api/card-state": "_handle_control_card_state",
        "/api/card-events": "_handle_control_card_events",
        "/api/reader/resources": "_handle_reader_resources",
        "/api/reader/content": "_handle_reader_content",
        "/api/reader/state": "_handle_reader_state",
        "/api/resource-inbox": "_handle_resource_inbox",
        "/api/resource-inbox/feed": "_handle_resource_inbox_feed",
        "/api/marked-replies": "_handle_marked_replies",
        "/api/workspace": "_handle_workspace",
        "/api/workspace/diff": "_handle_workspace_diff",
        "/api/workspace/projects": "_handle_workspace_projects",
        "/api/workspace/project": "_handle_workspace_project",
        "/api/delivery-map": "_handle_delivery_map",
        "/api/delivery-map/open-target": "_handle_delivery_open_target",
    }

    def _proxy_term(self):
        """DD-040: reverse-proxy an embedded ttyd through the main (token-gated)
        port so the in-card terminal works from another machine — ttyd itself
        binds 127.0.0.1, so a remote browser can't reach it directly. ttyd is
        spawned with `-b /term/<key>` (emits prefixed client URLs); we strip the
        prefix and forward to its loopback port. Handles both the HTTP page load
        and the WebSocket upgrade by raw-pumping bytes both ways."""
        import select
        from urllib.parse import parse_qsl, urlencode
        pu = urlparse(self.path)
        segs = pu.path.split("/", 3)          # ['', 'term', key, rest?]
        key = segs[2] if len(segs) > 2 else ""
        ent = _TERMINALS.get(key)
        if not ent:
            # Codex terminals start under an ephemeral token and are later
            # re-keyed to the real session id. ttyd keeps serving its original
            # base path, recorded as route_key; resolve that alias here.
            ent = next((e for e in _TERMINALS.values()
                        if isinstance(e, dict) and e.get("route_key") == key), None)
        if not ent:
            return self._reply(404, {"error": "terminal not found",
                                     "hint": "重新点卡片『终端』打开一次"})
        tport = ent.get("port")
        if not tport or not _pid_alive(ent.get("pid")):
            return self._reply(502, {"error": "terminal not running"})
        # Forward the FULL path unchanged (ttyd is launched with -b /term/<key>,
        # so it serves + emits client URLs under exactly this base). Strip only
        # our own ?k= so ttyd sees a clean query.
        q = [(k, v) for k, v in parse_qsl(pu.query) if k != "k"]
        tgt = pu.path + (("?" + urlencode(q)) if q else "")
        is_ws = self.headers.get("Upgrade", "").lower() == "websocket"
        try:
            up = _connect_terminal_adapter(ent)
        except Exception as e:
            return self._reply(502, {"error": f"terminal connect failed: {e}"})
        try:
            lines = [f"{self.command} {tgt} HTTP/1.1"]
            for k, v in self.headers.items():
                lk = k.lower()
                if lk == "host":
                    v = f"127.0.0.1:{tport}"
                if lk == "cookie":          # don't leak our auth cookie to ttyd
                    continue
                if lk == "connection" and not is_ws:
                    continue
                lines.append(f"{k}: {v}")
            if not is_ws:
                lines.append("Connection: close")
            up.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
            clen = int(self.headers.get("Content-Length") or 0)
            if clen:
                up.sendall(self.rfile.read(clen))
            client = self.connection
            if is_ws:
                # Joining ttyd's shared PTY does not replay bytes that were
                # painted before this WebSocket existed. Ask the existing tmux
                # holder for a full redraw once the 101 handshake settles.
                _schedule_terminal_repaint(ent)
            if not is_ws:
                # HTTP: read ttyd's response headers, inject our auth cookie (the
                # raw pump bypasses _cors), then stream the body. The cookie lets
                # ttyd's own /token + /ws sub-requests authorize without ?k=.
                buf = b""
                while b"\r\n\r\n" not in buf:
                    chunk = up.recv(8192)
                    if not chunk:
                        break
                    buf += chunk
                head, _sep, rest = buf.partition(b"\r\n\r\n")
                if getattr(self, "_k_cookie", None) and _sep:
                    head += (b"\r\nSet-Cookie: stray_k=" + self._k_cookie.encode()
                             + b"; Path=/; Max-Age=2592000; SameSite=Lax; HttpOnly")
                client.sendall(head + b"\r\n\r\n" + rest)
                while True:
                    data = up.recv(65536)
                    if not data:
                        break
                    client.sendall(data)
            else:
                # WebSocket: raw bidirectional pump until either side closes.
                socks = [client, up]
                interactive_marked = False
                while True:
                    r, _, x = select.select(socks, [], socks, 30)
                    if x:
                        break
                    if not r:
                        if not _pid_alive(ent.get("pid")):
                            break
                        continue          # idle terminal — keep the pipe open
                    stop = False
                    for s in r:
                        try:
                            data = s.recv(65536)
                        except Exception:
                            stop = True; break
                        if not data:
                            stop = True; break

                        def mark_interactive():
                            ent["interactive"] = True
                            ent["adapter_status"] = "interactive"
                            _persist_terminal_registry()
                            _control_terminal_observed(
                                key, ent, transport_phase="interactive",
                                holder_phase="alive",
                                event_id="terminal-interactive::"
                                + str(ent.get("terminal_id") or key),
                            )

                        interactive_marked = _forward_terminal_ws_chunk(
                            data,
                            from_upstream=s is up,
                            client=client,
                            upstream=up,
                            interactive_marked=interactive_marked,
                            on_first_upstream=mark_interactive,
                        )
                    if stop:
                        break
        except Exception:
            pass
        finally:
            try: up.close()
            except Exception: pass
            self.close_connection = True

    def _term_url(self, key: str) -> str:
        """Same-origin proxied URL for an embedded terminal (DD-040). Relative,
        so the iframe resolves it against whatever host the cockpit was opened on
        (loopback or LAN). Carries ?k= so a remote first-load authorizes and gets
        the cookie that ttyd's /token + /ws sub-requests then ride."""
        ent = _TERMINALS.get(key) or {}
        route = ent.get("route_key") or key
        base = f"/term/{route}/"
        return base + (f"?k={LAN_TOKEN}" if LAN_TOKEN else "")

    def _authorized(self) -> bool:
        """DD-040: loopback clients are always trusted (the classic local
        model). Non-loopback clients (a phone/another PC on the LAN) must
        present the token via `?k=`, the X-Stray-Token header, OR a stray_k
        cookie. The cookie is what lets the embedded ttyd terminal work
        remotely: its iframe loads once with ?k=, we Set-Cookie, and ttyd's own
        sub-requests (/token, /ws) — which can't carry ?k= — ride the cookie."""
        if _is_loopback_host(self.client_address[0]):
            return True
        if not LAN_TOKEN:
            return False
        import hmac
        given = self.headers.get("X-Stray-Token")
        from_query = False
        if not given:
            q = parse_qs(urlparse(self.path).query)
            given = (q.get("k") or [None])[0]
            from_query = bool(given)
        if not given:
            ck = self.headers.get("Cookie") or ""
            for part in ck.split(";"):
                if part.strip().startswith("stray_k="):
                    given = part.strip()[len("stray_k="):]
                    break
        ok = bool(given) and hmac.compare_digest(given, LAN_TOKEN)
        if ok and from_query:
            self._k_cookie = LAN_TOKEN   # plant it so sub-requests stay authorized
        return ok

    def do_GET(self):
        if not self._authorized():
            return self._reply(401, {"error": "unauthorized",
                                     "hint": "append ?k=<token> (LAN access)"})
        path = urlparse(self.path).path
        if path.startswith("/term/"):
            return self._proxy_term()   # DD-040: reverse-proxy ttyd so the embedded
                                        # terminal works from another machine, too
        if path.startswith("/preview/"):
            return self._serve_reader_preview(path)
        if path in ("/", "/index", "/index.html", "/cockpit", "/cockpit.html"):
            return self._serve_file(COCKPIT_FILE, "text/html")  # cockpit is the default page
        if path == "/workbench-state.js":
            return self._serve_file(WORKBENCH_STATE_FILE, "application/javascript")
        if path in ("/desktop/island/workset.js", "/prototype/workset.js"):
            return self._serve_file(REPO_ROOT / "desktop" / "island" / "workset.js", "application/javascript")
        if path == "/delivery-map-ui.js":
            return self._serve_file(DELIVERY_MAP_UI_FILE, "application/javascript")
        if path in ("/context-ui.js", "/context-ui.css"):
            return self._serve_file(REPO_ROOT / "bin" / path[1:], "application/javascript" if path.endswith(".js") else "text/css")
        if path == "/workspace-ui.js":
            return self._serve_file(REPO_ROOT / "bin" / "workspace-ui.js", "application/javascript")
        if path == "/project-ide-ui.js":
            return self._serve_file(REPO_ROOT / "bin" / "project-ide-ui.js", "application/javascript")
        if path == "/workspace-ui.css":
            return self._serve_file(REPO_ROOT / "bin" / "workspace-ui.css", "text/css")
        if path == "/workline-ui.js":
            return self._serve_file(WORKLINE_UI_FILE, "application/javascript")
        if path == "/fork-sessions-ui.js":
            return self._serve_file(REPO_ROOT / "bin" / "fork-sessions-ui.js", "application/javascript")
        if path == "/resource-inbox-ui.js":
            return self._serve_file(REPO_ROOT / "bin" / "resource-inbox-ui.js", "application/javascript")
        if path == "/subcard-lifecycle-ui.js":
            return self._serve_file(REPO_ROOT / "bin" / "subcard-lifecycle-ui.js", "application/javascript")
        if path == "/marked-reply-terminal.js":
            return self._serve_file(MARKED_REPLY_TERMINAL_FILE, "application/javascript")
        if path in ("/m", "/m.html", "/mobile", "/mobile.html"):
            return self._serve_file(MOBILE_FILE, "text/html")  # DD-040 mobile triage view
        if path == "/prototype/island":
            # Browser access to the real Island DOM is an isolated visual-test
            # affordance, never a production surface. The route exists only
            # when test/testbox/seed.py has explicitly marked this cache mock.
            try:
                mock = bool(json.loads((CACHE_DIR / "config.json").read_text()).get("mock_scenario"))
            except Exception:
                mock = False
            if not mock:
                return self._reply(404, {"error": "island prototype is available only in an isolated mock cache"})
            return self._serve_file(ISLAND_FILE, "text/html")
        if path == "/mindmap-tree.html":
            return self._serve_file(TREE_FILE, "text/html")
        if path == "/stray-companion.zip":
            return self._serve_companion_zip()
        handler = self._GET_ROUTES.get(path)
        if handler:
            return getattr(self, handler)()
        # Static file passthrough from cache/ (path-traversal guarded)
        if path.startswith("/cache/"):
            rel = path[len("/cache/"):]
            if ".." in rel or rel.startswith("/"):
                return self._reply(403, {"error": "forbidden"})
            return self._serve_file(CACHE_DIR / rel)
        self._reply(404, {"error": "not found", "path": path})

    # path -> handler-method name; every handler takes the parsed JSON body.
    _POST_ROUTES = {
        "/api/save": "_handle_save",
        "/api/refresh": "_handle_refresh",
        "/api/extend-window": "_handle_extend",
        "/api/lifecycle": "_handle_lifecycle",
        "/api/lang": "_handle_lang",
        "/api/retranslate": "_handle_retranslate",
        "/api/consolidate-tasks": "_handle_consolidate",
        "/api/update": "_handle_update",
        "/api/delete": "_handle_delete",
        "/api/subcard-close": "_handle_subcard_close",
        "/api/subcard-merge": "_handle_subcard_merge",
        "/api/subcard-land": "_handle_subcard_land",
        "/api/archive": "_handle_archive",
        "/api/unarchive": "_handle_unarchive",
        "/api/complete-card": "_handle_complete_card",
        "/api/continue-card": "_handle_continue_card",
        "/api/cards/acknowledge-result": "_handle_acknowledge_result",
        "/api/cards/interrupt-candidate": "_handle_turn_interrupt_candidate",
        "/api/term-theme": "_handle_term_theme",
        "/api/park": "_handle_park",
        "/api/unpark": "_handle_unpark",
        "/api/dim": "_handle_dim",
        "/api/terminal": "_handle_terminal",
        "/api/terminals": "_handle_terminals_list",
        "/api/terminal-tabs": "_handle_terminal_tabs",
        "/api/chat": "_handle_chat",
        "/api/new-session": "_handle_new_session",
        "/api/workspace/attach": "_handle_workspace_attach",
        "/api/workspace/ensure": "_handle_workspace_ensure",
        "/api/workspace/add": "_handle_workspace_add",
        "/api/workspace/open-idea": "_handle_workspace_open_idea",
        "/api/fork-sessions": "_handle_fork_sessions",
        "/api/card-command": "_handle_card_command",
        "/api/terminal-close": "_handle_terminal_close",
        "/api/terminal-adapter-refresh": "_handle_terminal_adapter_refresh",
        "/api/terminal-refresh": "_handle_terminal_refresh",
        "/api/browser-cookies": "_handle_browser_cookies",
        "/api/prewarm": "_handle_prewarm",
        "/api/send": "_handle_send",
        "/api/suggest": "_handle_suggest",
        "/api/resource-refresh": "_handle_resource_refresh",
        "/api/resource-ack": "_handle_resource_ack",
        "/api/set-anchor": "_handle_set_anchor",
        "/api/lan": "_handle_lan",
        "/api/happy": "_handle_happy",
        "/api/agent": "_handle_agent",
        "/api/happy-register": "_handle_happy_register",
        "/api/reader/state": "_handle_reader_state_save",
        "/api/reader/hide": "_handle_reader_hide",
        "/api/marked-replies/candidates": "_marked_reply_candidates",
        "/api/marked-replies/question": "_marked_reply_question",
        "/api/marked-replies/mark": "_mark_reply",
        "/api/marked-replies/unmark": "_unmark_reply",
        "/api/context": "_handle_context",
        "/api/resource-inbox/read": "_handle_resource_inbox_read",
        "/api/resource-inbox/track": "_handle_resource_inbox_track",
        "/api/delivery-map/dependency": "_handle_delivery_dependency",
        "/api/delivery-map/resource": "_handle_delivery_resource",
        "/api/upload-image": "_handle_upload_image",
        "/api/control-plane/import": "_handle_control_plane_import",
        "/api/cards/open": "_handle_card_open",
        "/api/cards/close": "_handle_card_close",
        "/api/project-layout": "_handle_project_layout",
        "/api/workline-layout": "_handle_workline_layout",
    }

    def do_POST(self):
        if not self._authorized():
            return self._reply(401, {"error": "unauthorized",
                                     "hint": "append ?k=<token> (LAN access)"})
        path = urlparse(self.path).path
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if path == "/api/context" and length > 2 * 1024 * 1024:
                return self._reply(413, {"error": "上下文请求超过 2 MiB，请缩小单次内容"})
            if path == "/api/upload-image" and length > 12 * 1024 * 1024:
                return self._reply(413, {"error": "image too large", "max_bytes": UPLOAD_MAX_BYTES})
            if path == "/api/marked-replies/mark" and length > 2 * 1024 * 1024:
                return self._reply(413, {"error": "terminal snapshot too large"})
            raw = self.rfile.read(length) if length else b""
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            return self._reply(400, {"error": "bad json"})

        handler = self._POST_ROUTES.get(path)
        if handler:
            return getattr(self, handler)(body)
        self._reply(404, {"error": "not found", "path": path})

    def _handle_upload_image(self, body: dict):
        try:
            saved = _save_uploaded_image(body)
        except ValueError as error:
            return self._reply(400, {"error": str(error), "max_bytes": UPLOAD_MAX_BYTES})
        except Exception as error:
            return self._reply(500, {"error": "upload failed: " + str(error)})
        return self._reply(200, {"ok": True, **saved})

    def _handle_reader_state_save(self, body: dict):
        card_id = (body.get("card") or body.get("card_id") or "").strip()
        store = _control_store()
        if store is None:
            return self._reply(503, {"error": "control plane unavailable"})
        if not card_id or store.resolve_card_id(card_id) != card_id:
            return self._reply(404, {"error": "card not found"})
        action = str(body.get("action") or "").strip()
        if not action:
            return self._reply(400, {
                "error": "reader_intent_required",
                "detail": "send one open/activate/close/mode/ratio intent",
            })
        try:
            workbench = store.apply_reader_intent(
                card_id, action,
                resource_id=body.get("rid") or body.get("resource_id"),
                mode=body.get("mode"), ratio=body.get("ratio"),
                expected_revision=body.get("expected_revision"),
                event_id=body.get("event_id"),
            )
        except _control_plane.StaleRevisionError as error:
            current = store.workbench()
            return self._reply(409, {
                "error": "stale_revision", "detail": str(error),
                "state": current.get("reader_by_card", {}).get(card_id) or {},
                "workbench_revision": current["revision"],
            })
        except (KeyError, ValueError) as error:
            return self._reply(400, {"error": str(error)})
        return self._reply(200, {
            "ok": True,
            "state": workbench.get("reader_by_card", {}).get(card_id) or {},
            "workbench_revision": workbench["revision"],
        })

    def _handle_project_layout(self, body: dict):
        store = _control_store()
        if store is None:
            return self._reply(503, {"error": "control plane unavailable"})
        try:
            state = store.apply_project_layout(
                project_key=body.get("project_key"), tier=body.get("tier"),
                main_order=body.get("main_order"), side_order=body.get("side_order"),
                reset=bool(body.get("reset")),
                expected_revision=body.get("expected_revision"),
                event_id=body.get("event_id"),
            )
        except _control_plane.StaleRevisionError as error:
            current = store.workbench()
            return self._reply(409, {
                "error": "stale_revision", "detail": str(error),
                "project_layout": current.get("project_layout") or {},
                "revision": current["revision"],
            })
        except ValueError as error:
            return self._reply(400, {"error": str(error)})
        return self._reply(200, {
            "ok": True, "project_layout": state.get("project_layout") or {},
            "revision": state["revision"],
        })

    def _handle_workline_layout(self, body: dict):
        store = _control_store()
        if store is None:
            return self._reply(503, {"error": "control plane unavailable"})
        intent = dict(body or {})
        if intent.get("action") not in {
                "move_family", "reorder_group", "rename_group"}:
            return self._reply(400, {"error": "unsupported work-line action"})
        # Group ids and async naming tokens are server-owned causal identity.
        # The WebView supplies only the user's structural intent.
        for internal_key in (
                "new_group_id", "new_group_title", "naming_token",
                "request_ai_name"):
            intent.pop(internal_key, None)
        intent["request_ai_name"] = bool(
            _WORKLINE_NAMER is not None and _WORKLINE_NAMER.enabled)
        try:
            state = store.apply_workline_layout_intent(
                intent,
                seed_snapshot=_WORK_MAP.load() if _WORK_MAP else None,
                expected_revision=body.get("expected_revision"),
                event_id=body.get("event_id"),
            )
        except _control_plane.StaleRevisionError as error:
            current = store.workline_layout()
            return self._reply(409, {
                "error": "stale_revision", "detail": str(error),
                "workline_layout": current.get("structure") or {},
                "revision": current["revision"],
            })
        except ValueError as error:
            return self._reply(400, {"error": str(error)})
        naming_scheduled = _schedule_workline_name(state)
        return self._reply(200, {
            "ok": True, "workline_layout": state.get("structure") or {},
            "revision": state["revision"],
            "created_group_id": state.get("created_group_id"),
            "naming_scheduled": naming_scheduled,
        })

    def _handle_reader_hide(self, body: dict):
        if _READER is None:
            return self._reply(503, {"error": "reader unavailable"})
        card_id = (body.get("card") or body.get("card_id") or "").strip()
        rid = (body.get("rid") or "").strip()
        store = _control_store()
        if store is None:
            return self._reply(503, {"error": "control plane unavailable"})
        if not card_id or store.resolve_card_id(card_id) != card_id:
            return self._reply(404, {"error": "card not found"})
        if not _READER.get(rid, card_id):
            return self._reply(404, {"error": "resource not found"})
        try:
            result = store.set_resource_override(
                card_id, rid, hidden=True,
                expected_revision=body.get("expected_revision"),
                event_id=body.get("event_id"),
            )
        except _control_plane.StaleRevisionError as error:
            return self._reply(409, {
                "error": "stale_revision", "detail": str(error),
                "override": store.resource_overrides(card_id).get(rid) or {},
            })
        return self._reply(200, {"ok": True, **result})

    def _handle_resource_refresh(self, body: dict):
        """DD-035 S2: 手动『⟳ 实查』one card's external resources now (bypasses the
        TTL; still skips settled ones). Returns the transition events so the
        cockpit can flag what changed; the new statuses land on the next
        /api/data via the sidecar overlay."""
        if _status_refresh is None:
            return self._reply(200, {"ok": False,
                "reason": "状态实查不可用(缺 _status_refresh 模块)"})
        iid = (body.get("id") or body.get("card_id") or "").strip()
        if not iid:
            return self._reply(400, {"error": "id required"})
        try:
            d = json.loads(DASHBOARD_JSON.read_text())
        except Exception:
            return self._reply(500, {"error": "no dashboard"})
        # rebuild identities the same way /api/data does, so the card's artifacts
        # carry `identity` + `res_ctx` before we dispatch providers.
        try:
            _attach_resource_urls(d)
            _attach_resource_identity(d)
        except Exception:
            pass
        card = None
        for ws in d.get("workspaces", []) or []:
            for i in (ws.get("initiatives") or []):
                if i.get("id") == iid:
                    card = i
                    break
            if card:
                break
        if card is None:
            return self._reply(404, {"error": "card not found", "id": iid})
        events = _resource_status_sweep(d, budget=24,
                                        force_artifacts=card.get("artifacts") or [])
        return self._reply(200, {"ok": True, "events": events, "n": len(events)})

    def _handle_resource_ack(self, body: dict):
        """DD-035 S4: mark a resource transition event read. Accepts one
        `identity` or a `card_id` (acks all of that card's events)."""
        ident = (body.get("identity") or "").strip()
        cid = (body.get("card_id") or body.get("id") or "").strip()
        with _cache_lock("resource-status"):
            ledger = _load_resource_events()
            n = 0
            if ident:
                if ident in ledger:
                    ledger[ident]["acked"] = True
                    n = 1
            elif cid:
                # ack every event whose identity belongs to this card's artifacts
                idents = self._identities_for_card(cid)
                for i in idents:
                    if i in ledger and not ledger[i].get("acked"):
                        ledger[i]["acked"] = True
                        n += 1
            else:
                return self._reply(400, {"error": "identity or card_id required"})
            if n:
                _save_resource_events(ledger)
        return self._reply(200, {"ok": True, "acked": n})

    def _identities_for_card(self, cid: str) -> set:
        try:
            d = json.loads(DASHBOARD_JSON.read_text())
            if _resources is not None:
                _attach_resource_urls(d)
                _attach_resource_identity(d)
            for ws in d.get("workspaces", []) or []:
                for i in (ws.get("initiatives") or []):
                    if i.get("id") == cid:
                        return {a.get("identity") for a in (i.get("artifacts") or [])
                                if a.get("identity")}
        except Exception:
            pass
        return set()

    def _handle_send(self, body: dict):
        """Inject a message into a session's LIVE tmux holder (the webterminal
        substrate: every cockpit terminal is `ttyd → tmux -L stray <holder>` with
        interactive claude inside). Writes to the real claude's stdin, so the
        webterminal and the read-only view both update. tmux targets the named
        session directly — no focus dance, no wrong-window risk (the old zellij
        path needed focus-then-type). 409 when there is no live holder: injecting
        into a dead session is meaningless — resume it via 终端 instead."""
        sid = (body.get("sid") or "").strip()
        text = body.get("text") or ""
        if not sid or not text.strip():
            return self._reply(400, {"error": "sid and text required"})
        store = _control_store()
        if store is not None:
            try:
                fork = _fork_api.Repository(store).get(sid)
                card_id = fork["card_id"] if fork else store.resolve_card_id(sid)
                card = store.card(card_id) if card_id else None
                if fork and (fork["ended"] or not card or card.get("deleted_at")):
                    return self._reply(409, {"error": "fork_ended", "hint": "请先继续该附属会话"})
            except Exception as error:
                if _control_authoritative() or _control_required():
                    return self._reply(503, {
                        "error": "control_plane_unavailable",
                        "detail": str(error),
                    })
                card = None
            if card and card.get("runtime_policy") == "hibernated":
                return self._reply(409, {
                    "error": "card_hibernated",
                    "hint": "该卡片已休眠；先点击“继续”再发送消息。",
                    "can_continue": True,
                    "card_id": card["id"],
                    "work_state": card.get("work_state"),
                })
        tmux = shutil.which("tmux")
        if not tmux:
            return self._reply(503, {"error": "tmux not found"})
        ent = _TERMINALS.get(sid) or {}
        holder = ent.get("name") or ""
        if not holder or ent.get("holder") != "tmux":
            return self._reply(409, {"error": "no live terminal",
                "hint": "该会话没有活着的 webterminal。用卡片上的『终端』打开它,而不是注入。"})
        if subprocess.run([tmux, "-L", _TMUX_SOCKET, "has-session", "-t", holder],
                          capture_output=True, timeout=5).returncode != 0:
            # ttyd publishes its route before the first browser WebSocket asks
            # it to create the tmux holder. A deferred first prompt can arrive
            # in that narrow window; it is still starting, not a dead session.
            if ent.get("new_card") and not ent.get("input_started"):
                return self._reply(409, {
                    "error": "agent_starting",
                    "hint": "Agent 仍在启动，终端尚不能安全接收输入，请稍后重试。",
                    "retryable": True,
                })
            return self._reply(409, {"error": "terminal_gone",
                "hint": "原终端已结束。用卡片上的『终端』resume 这个会话,而不是注入。"})
        if not _holder_agent_input_ready(ent):
            return self._reply(409, {
                "error": "agent_starting",
                "hint": "Agent 仍在启动，终端尚不能安全接收输入，请稍后重试。",
                "retryable": True,
            })
        try:
            subprocess.run([tmux, "-L", _TMUX_SOCKET, "send-keys", "-t", holder,
                            "-l", text], capture_output=True, timeout=5, check=True)
            time.sleep(0.3)   # let the TUI ingest the paste before submitting
            subprocess.run([tmux, "-L", _TMUX_SOCKET, "send-keys", "-t", holder,
                            "Enter"], capture_output=True, timeout=5, check=True)
            ent["input_started"] = True
            _persist_terminal_registry()
        except Exception as e:
            return self._reply(500, {"error": "send-keys failed: " + str(e)})
        return self._reply(200, {"ok": True})

    def _handle_suggest(self, body: dict):
        """B (DD-020): AI-recommended next messages for a session, with a GLOBAL
        cross-session view. Returns 2-3 ready-to-send candidates; the cockpit
        lets you click one to inject (/api/send) or copy."""
        sid = (body.get("sid") or "").strip()
        if not sid:
            return self._reply(400, {"error": "sid required"})
        worker = _background_worker()
        if not worker.available():
            return self._reply(503, {"error": f"{worker.cli} CLI not found"})
        prompt = _suggest_prompt(sid)
        if not prompt:
            return self._reply(404, {"error": "no context",
                                     "hint": "这条会话还没有可用的上下文"})
        sugg = _worker_suggest(prompt)
        if not sugg:
            return self._reply(502, {"error": "suggest failed",
                                     "hint": "AI 没给出建议,稍后再试"})
        return self._reply(200, {"suggestions": sugg})

    def _close_terminal(self, sid: str, kill_holder: bool = False,
                        reason: str | None = None) -> bool:
        """Close the ttyd — i.e. the VIEW — for a session, without writing an HTTP
        response (reusable from teardown paths mid-request).

        The holder (the tmux session actually running claude) is left ALIVE by
        default: killing a terminal tab must NOT change the card's state
        (用户 2026-07-09:「关终端 tab 和一张卡片的状态不应该有任何关系」)。We used to
        `tmux kill-session` here — that ended claude → SessionEnd hook → the card
        silently fell to 闲置. Detaching is free: ttyd dying only drops the holder
        CLIENT; claude keeps running, and the next /api/terminal re-attaches to it
        via `new-session -A` (so reopening a closed tab is instant, not a cold resume).

        kill_holder=True is for the one path that genuinely wants the session gone —
        restarting it under a different launcher (happy)."""
        return _close_terminal_runtime(
            sid, kill_holder=kill_holder,
            reason=(reason or ("explicit terminal refresh" if kill_holder
                               else "terminal view close")),
        )

    def _handle_terminal_close(self, body: dict):
        """Kill the ttyd spawned for a session (called when the cockpit closes
        the terminal modal) so claude/ttyd processes don't pile up."""
        sid = (body.get("sid") or "").strip()
        _doc, accepted = _apply_terminal_tab_intent(
            "close", sid, body.get("issuedAt")) if sid else (
                _control_terminal_tabs_doc(), False)
        if accepted:
            if not self._close_terminal(sid):
                return self._reply(409, {
                    "error": "terminal changed",
                    "hint": "终端身份已变化，已拒绝关闭过期进程，请重试。",
                    "retryable": True,
                })
        return self._reply(200, {"ok": True, "stale": bool(sid and not accepted)})

    def _handle_terminal_adapter_refresh(self, body: dict):
        """Rebuild only the ttyd view while preserving the live Agent holder.

        This is the bounded self-heal/renderer-upgrade path. It deliberately
        does not close the workbench tab, kill tmux, resume a Session or change
        Card/Attention state. The browser reloads the returned route after the
        new adapter is published.
        """
        ttyd = shutil.which("ttyd")
        if not ttyd:
            return self._reply(
                503, {"error": "ttyd not installed", "hint": "brew install ttyd"})
        sid = (body.get("sid") or "").strip()
        if not sid:
            return self._reply(400, {"error": "sid required"})
        _rekey_captured_terminals()
        with _term_lock(sid):
            ent = _TERMINALS.get(sid)
            observation = _observe_terminal_chain(
                ent or {}, force_holder_probe=True, force_adapter_probe=False)
            if not ent or not observation.holder_alive:
                return self._reply(409, {
                    "error": "live terminal holder required",
                    "hint": "Agent holder 已退出；请使用普通重开或“重新载入会话”。",
                    "retryable": True,
                })
            if ent.get("pid"):
                try:
                    stopped = _stop_terminal_adapter(
                        sid, ent, reason="explicit adapter refresh")
                except Exception:
                    stopped = False
                if not stopped:
                    return self._reply(409, {
                        "error": "terminal changed",
                        "hint": "终端身份已变化，已拒绝替换过期 adapter，请重试。",
                        "retryable": True,
                    })
            try:
                refreshed = _spawn_holder_adapter(ttyd, sid, ent)
            except Exception as error:
                return self._reply(500, {
                    "error": str(error),
                    "hint": "ttyd adapter 重建失败；Agent holder 仍保持运行。",
                    "retryable": True,
                })
            _TERMINALS[sid] = refreshed
            _persist_terminal_registry()
            _control_terminal_observed(
                sid, refreshed, transport_phase="connecting",
                holder_phase="alive")
            time.sleep(0.4)
            return self._reply(200, {
                "ok": True,
                "url": self._term_url(sid),
                "sid": sid,
                "renderer": _ttyd_renderer(),
                "adapter_refreshed": True,
            })

    def _handle_terminal_refresh(self, body: dict):
        """Discard Stray's current ttyd + Agent holder and resume the same card
        from its newest on-disk transcript.

        This is intentionally different from terminal-close: close preserves the
        live holder for instant reattach, while refresh is the explicit recovery
        path after the user continued the session in an external Codex/Claude CLI.
        Card identity, sub-card worktree/branch and durable tab intent are untouched.
        """
        ttyd = shutil.which("ttyd")
        if not ttyd:
            return self._reply(503, {"error": "ttyd not installed", "hint": "brew install ttyd"})
        sid = (body.get("sid") or "").strip()
        if not sid:
            return self._reply(400, {"error": "sid required"})
        _rekey_captured_terminals()
        with _term_lock(sid):
            # Runtime replacement is allowed only between Turns.  Killing a
            # holder while a Turn is executing (including a permission/input
            # wait with an open Turn) is an interruption command, not an
            # upgrade/reload operation.  Keep those user intents separate.
            store = _control_store()
            card = None
            if store is not None:
                try:
                    card_id = store.resolve_card_id(sid)
                    card = store.card(card_id) if card_id else None
                except Exception as error:
                    if _control_authoritative() or _control_required():
                        return self._reply(503, {
                            "error": "control_plane_unavailable",
                            "detail": str(error),
                            "retryable": True,
                        })
            if card and card.get("work_state") != "active":
                return self._reply(409, {
                    "error": "card_hibernated",
                    "hint": "该卡片已休眠；先点击“继续”再重启 Agent。",
                    "retryable": False,
                    "card_id": card.get("id"),
                    "work_state": card.get("work_state"),
                })
            if (card and card.get("agent") == "codex"
                    and card.get("agent_activity") == "running"):
                try:
                    card = _attention.reconcile_codex_turn(store, card)
                except (_control_plane.StaleGenerationError,
                        _control_plane.StaleRevisionError) as error:
                    return self._reply(409, {
                        "error": "terminal changed", "detail": str(error),
                        "retryable": True,
                    })
            open_turn = next((
                turn for turn in ((card or {}).get("turns") or [])
                if not turn.get("finished_at")
            ), None)
            if card and (
                    card.get("agent_activity") == "running" or open_turn):
                return self._reply(409, {
                    "error": "turn_running",
                    "hint": (
                        "当前 Turn 仍在执行或等待输入；请先完成/中断这一轮，"
                        "再重启 Agent。"
                    ),
                    "retryable": True,
                    "card_id": card.get("id"),
                    "turn_id": ((open_turn or {}).get("id")
                                or card.get("activity_turn_id")),
                })
            if not self._close_terminal(sid, kill_holder=True):
                return self._reply(409, {
                    "error": "terminal changed",
                    "hint": "终端身份已变化，已拒绝刷新过期进程，请重试。",
                    "retryable": True,
                })
            _remember_terminal_tabs([sid], sid)
            return self._open_terminal(sid, {"sid": sid, "refreshed": True}, ttyd)

    def _handle_browser_cookies(self, body: dict):
        """Loopback-only bridge from the optional Chrome Companion to the
        native inline WebView. Cookie values never leave this process over LAN."""
        if not _is_loopback_host(self.client_address[0]):
            return self._reply(403, {"error": "loopback only"})
        global _BROWSER_COOKIES
        if body.get("action") == "store":
            clean = []
            for c in (body.get("cookies") or [])[:500]:
                if not isinstance(c, dict):
                    continue
                domain = str(c.get("domain") or "").lstrip(".").lower()
                if domain != "alibaba-inc.com" and not domain.endswith(".alibaba-inc.com"):
                    continue
                clean.append({k: c.get(k) for k in ("name", "value", "domain", "path", "secure", "httpOnly")})
            with _BROWSER_COOKIES_LOCK:
                _BROWSER_COOKIES = clean
            return self._reply(200, {"ok": True, "count": len(clean)})
        with _BROWSER_COOKIES_LOCK:
            return self._reply(200, {"ok": True, "cookies": list(_BROWSER_COOKIES)})

    def _handle_terminal_tabs(self, body: dict):
        action, sid = (body.get("action") or "").strip(), (body.get("sid") or "").strip()
        if action in ("open", "activate", "close") and sid:
            doc, _accepted = _apply_terminal_tab_intent(action, sid, body.get("issuedAt"))
        else:
            doc = _sanitize_provisional_terminal_tabs()
        return self._reply(200, doc)

    def _handle_terminals_list(self, body: dict):
        """DD-044: the single source of truth for 'which webterminals are open'.
        Every view — the 9876 page, the desktop board, the floating work surface —
        renders its terminal tabs from THIS list, so all three show the SAME set
        (localStorage can't cross the browser↔app boundary; the server can).
        The set = the live ttyds in `_TERMINALS` (open = /api/terminal adds; close
        = /api/terminal-close removes). We reap the dead first, then return the
        ones whose ttyd + holder session are genuinely alive — the SAME liveness
        gate the /api/terminal reuse path uses, so a listed url always reconnects
        to a real terminal (never a blank one)."""
        _rekey_captured_terminals()
        _reap_dead_terminals()
        holder = _terminal_holder()
        out = []
        for sid, ent in list(_TERMINALS.items()):
            if ent.get("kind") == "fork":
                continue
            if _terminal_visible(
                    ent, holder=holder, pid_alive=_pid_alive,
                    holder_alive=_holder_session_alive):
                out.append({
                    "sid": sid,
                    "url": self._term_url(sid),
                    "kind": ent.get("kind") or "card",
                    "agent": ent.get("agent"),
                })
        return self._reply(200, {"terminals": out})

    def _handle_prewarm(self, body: dict):
        """DD-040: eagerly open terminals for the live-board cards so they show
        up in Happy and resume instantly (no lazy wait on first open). SAFE:
        only ADDS terminals — never kills a live one. Skips: filed cards
        (done/archived/paused/sealed), cards already holding a healthy terminal,
        and cards whose session is CURRENTLY generating (protects the session
        you're driving, incl. this one). Capped. Each spawn reuses /api/terminal
        via a loopback self-call, so it honors the Happy toggle automatically."""
        import urllib.request
        try:
            d = json.loads(DASHBOARD_JSON.read_text())
        except Exception:
            return self._reply(500, {"error": "no dashboard"})
        live = live_snapshot(_dashboard_session_ids(d))
        try:
            cap = max(1, min(60, int(body.get("cap") or 10)))
        except Exception:
            cap = 10
        convert = bool(body.get("convert"))        # also restart BARE terminals under happy
        exclude = set(body.get("exclude") or [])   # sids never to touch (e.g. the driving session)
        started, converted = [], 0
        skip = {"filed": 0, "running": 0, "has_term": 0, "already_happy": 0,
                "excluded": 0, "cap": 0, "no_sid": 0, "error": 0}
        for ws in (d.get("workspaces") or []):
            for i in (ws.get("initiatives") or []):
                sid = (i.get("sessions") or [None])[0]
                if not sid:
                    skip["no_sid"] += 1; continue
                if sid in exclude:
                    skip["excluded"] += 1; continue
                if i.get("sealed") or i.get("status") in ("done", "archived", "paused"):
                    skip["filed"] += 1; continue
                if (live.get(sid) or {}).get("status") == "running":
                    skip["running"] += 1; continue          # mid-generation — never disturb
                ex = _TERMINALS.get(sid)
                healthy = bool(ex and _pid_alive(ex.get("pid")) and _holder_session_alive(ex))
                if healthy and ex.get("happy"):
                    skip["already_happy"] += 1; continue     # already in Happy
                if healthy and not convert:
                    skip["has_term"] += 1; continue          # bare, but convert not requested
                if len(started) >= cap:
                    skip["cap"] += 1; continue
                if healthy and convert:
                    # 这条路径【真的】要结束会话再用 happy 重起它 → kill_holder=True
                    if not self._close_terminal(sid, kill_holder=True):
                        skip["error"] += 1
                        continue
                    converted += 1
                try:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{_BOUND_PORT}/api/terminal",
                        data=json.dumps({"sid": sid, "force": True}).encode(),
                        headers={"Content-Type": "application/json"})
                    urllib.request.urlopen(req, timeout=30).read()
                    started.append(sid)
                except Exception:
                    skip["error"] += 1
        return self._reply(200, {"ok": True, "started": len(started),
                                 "converted": converted, "skipped": skip, "cap": cap})

    def _handle_terminal(self, body: dict):
        """DD-015/045: spawn a localhost ttyd resuming the card with its Agent
        (`claude --resume` or `codex resume`) and return its URL. Needs ttyd;
        ttyd absent → 503 with hint
        (the webterminal IS the access path — zellij fallback retired 2026-06-11)."""
        sid = (body.get("sid") or "").strip()
        if not sid:
            return self._reply(400, {"error": "sid required"})
        store = _control_store()
        card_id = ""
        if store is not None:
            try:
                card_id = store.resolve_card_id(sid)
                card = store.card(card_id) if card_id else None
            except Exception as error:
                if _control_authoritative() or _control_required():
                    return self._reply(503, {
                        "error": "control_plane_unavailable",
                        "detail": str(error),
                    })
                card = None
            if card and card.get("runtime_policy") == "hibernated":
                return self._reply(409, {
                    "error": "card_hibernated",
                    "hint": "该卡片已休眠；先点击“继续”再启动终端。",
                    "retryable": False,
                    "can_continue": True,
                    "card_id": card["id"],
                    "work_state": card.get("work_state"),
                    "runtime_policy": "hibernated",
                })
        ttyd = shutil.which("ttyd")
        if not ttyd:
            return self._reply(503, {"error": "ttyd not installed", "hint": "brew install ttyd"})
        # SessionStart may have captured a Codex sid since the last cockpit
        # poll. Complete token -> sid handoff before deciding to resume, or a
        # direct click can miss the still-live token terminal and start a
        # second driver for the same rollout.
        _rekey_captured_terminals()
        # A Card may be addressed by its original transcript SID, a resumed
        # process SID, or the launch token. Serialize those aliases together
        # and open the current identity. SID-only locking allowed two aliases
        # to concurrently resume the same Card into divergent holders.
        if card_id and card:
            sid = str(card.get("current_session_id") or sid)
        lock_identity = card_id or sid
        with _term_lock(lock_identity):
            _rekey_bound_card_terminals(store)
            return self._open_terminal(sid, {**body, "sid": sid}, ttyd)

    def _open_terminal(self, sid: str, body: dict, ttyd: str):
        """真正的开终端,已在 _term_lock(sid) 保护下:复用 → probe → 拆陈旧 → spawn。"""
        ex, conflict = _adopt_live_card_terminal(sid)
        if conflict:
            return self._reply(409, conflict)
        # Compatibility recovery: older reapers dropped the ttyd entry even
        # though the original token-named holder remained alive. Recover its
        # name from the create registry before making any resume decision.
        if ex is None and _created is not None and _terminal_holder() == "tmux":
            sessions = _tmux_sessions()
            for token, created in _created.load(str(CREATED_JSON)).items():
                if (created or {}).get("sid") != sid:
                    continue
                candidates = ("stray-" + sid[:8], "stray-" + str(token)[:8])
                holder_name = next((name for name in candidates if name in sessions), "")
                if holder_name:
                    ex = {
                        "holder": "tmux", "name": holder_name, "based": True,
                        "route_key": str(token), "pid": None, "port": None,
                        "spawned_at": 0, "adapter_status": "disconnected",
                    }
                    _TERMINALS[sid] = ex
                break

        # A user open is a correctness boundary, not a dashboard poll.  Bypass
        # the short tmux-session cache so a holder killed milliseconds ago is
        # never mistaken for a reusable live Agent.
        observation = _observe_terminal_chain(
            ex or {}, force_holder_probe=True, force_adapter_probe=True)
        resume_target = (
            None if sid.startswith("new-") else _session_resume_target(sid)
        )
        resumable = bool(resume_target)
        action = _terminal_supervisor.open_action(
            observation, probe=bool(body.get("probe")), resumable=resumable,
        )
        if action == _terminal_supervisor.REUSE:
            # REUSE changes no lifecycle fact. Spawn and the first proxied
            # WebSocket frame already persisted connecting/interactive; writing
            # another observation here only creates duplicate timeline events.
            return self._reply(200, {"url": self._term_url(sid), "reused": True})
        # probe=true: pre-warm path (page-refresh reconnect) — ONLY reveal an
        # already-live terminal; never resume/spawn anything as a side effect.
        if action == _terminal_supervisor.MISS:
            return self._reply(404, {"error": "no live terminal", "probe": "miss"})

        if action == _terminal_supervisor.REATTACH:
            # REATTACH means the holder is authoritative and alive, while the
            # existing adapter is unusable or incompatible.  The explicit
            # transport probe may have classified that adapter as unavailable
            # even though its process still exists, so stop any recorded pid
            # before publishing its replacement.  `_kill_pid_verified` is
            # identity-safe and is a no-op when the old process already died.
            if ex.get("pid"):
                try:
                    stopped = _stop_terminal_adapter(
                        sid, ex, reason="holder adapter reattach")
                except Exception:
                    stopped = False
                if not stopped:
                    return self._reply(409, {
                        "error": "terminal changed",
                        "hint": "终端身份已变化，已拒绝替换过期 adapter，请重试。",
                        "retryable": True,
                    })
            try:
                _TERMINALS[sid] = _spawn_holder_adapter(ttyd, sid, ex)
            except Exception as error:
                return self._reply(500, {
                    "error": str(error),
                    "error_code": "terminal_reattach_failed",
                    "hint": (
                        "终端显示层暂时无法重新挂接；卡片、会话和正在运行的 "
                        "Agent 均已保留。请点击“重试终端”。"
                    ),
                    "recovery": "reattach",
                    "retryable": True,
                })
            _persist_terminal_registry()
            _control_terminal_observed(
                sid, _TERMINALS[sid], transport_phase="connecting",
                holder_phase="alive")
            time.sleep(0.4)
            return self._reply(200, {"url": self._term_url(sid),
                                     "reused": True, "reattached": True})

        if ex:
            if observation.needs_adapter_stop:
                try:
                    stopped = _stop_terminal_adapter(
                        sid, ex, reason="terminal resume replacement")
                except Exception:
                    stopped = False
                if not stopped:
                    return self._reply(409, {
                        "error": "terminal changed",
                        "hint": "终端身份已变化，已拒绝恢复过期进程，请重试。",
                        "retryable": True,
                    })
            if (ex.get("holder_id") and ex.get("holder")
                    and not observation.holder_alive
                    and not _finish_absent_terminal_holder(
                        sid, ex, reason="holder absent before terminal resume")):
                _detach_terminal_adapter(ex)
                _persist_terminal_registry()
                return self._reply(409, {
                    "error": "terminal changed",
                    "hint": "终端持有者状态刚刚变化，已拒绝覆盖，请重试。",
                    "retryable": True,
                })
            _TERMINALS.pop(sid, None)
            _persist_terminal_registry()

        if action == _terminal_supervisor.FAIL:
            _control_fail_unbound_attempt(sid, ex or {}, reason=observation.status)
            return self._reply(409, {
                "error": "session not started",
                "hint": "该会话还没有可恢复的对话，原卡已保留并显示启动失败",
                "sid": sid,
            })
        # Single-driver caveat (DD-018): resuming a session that's ALSO live in
        # another terminal forks its jsonl — the two copies diverge and can
        # conflict. We no longer gate every open on this: it fired on nearly
        # every card (most are idle/done/needs_you) and got in the way. Instead
        # the cockpit shows a one-time hint to new users — "don't drive the same
        # session in two places at once" — and the open proceeds unconditionally.
        # Use the session's project cwd (from its jsonl), NOT the latest cwd in
        # session_locations — otherwise `claude --resume` fails "No conversation
        # found" when the user cd'd into a subdir during the session.
        resume_sid = str((resume_target or {}).get("sid") or sid)
        cwd = _resume_cwd_for(resume_sid)
        # 护栏(用户 2026-07-09:新建卡片后终端 [exited] + "No conversation found"):
        # 这条路径只会 `claude --resume <sid>`。若该会话【还没有 jsonl】(刚预铸的新会话尚未
        # 落盘,或 'new-…' 占位 token),resume 必然报 "No conversation found" 并立刻退出 → ttyd
        # 显示 [exited]。任何调用方(预热 / 前端自愈 / 工作面恢复)都可能撞上,故在此统一拦住:
        # 不 spawn 一个注定退出的终端,直接告诉调用方「这条会话还没开始」。
        if not resumable:
            return self._reply(409, {"error": "session not started",
                                     "hint": "该会话还没有对话记录,无法 resume", "sid": sid})
        # DD-018: resume-only. This browser terminal is the SEED for the future
        # host model (server-owned sessions); it is intentionally NOT wired into
        # the converged local path (observe/inject/jump). We never `zellij
        # attach` a local session — that resizes the user's real terminal.
        mode = "resume"
        # DD-045: resume with the card's OWN agent. claude → `claude --resume`
        # (happy bridge preserved); codex → `codex resume`. launch_inner emits
        # byte-identical claude strings, so the claude path is unchanged.
        _ag = _agent.agent_for_identity(
            (resume_target or {}).get("agent") or _agent_for_sid(sid).name
        )
        terminal_identity = _terminal_card_identity(sid)
        _launcher = _ag.launcher(happy=_happy_enabled())
        if _ag.name == "codex":
            # A Card's wrapper supplies its own profile/model/provider. Legacy
            # Codex Cards retain the ordinary launcher and provider override.
            owner_id = terminal_identity.get('card_id')
            owner = _control_store() if owner_id else None
            card = (owner.card(owner_id) or {}) if owner else {'agent': 'codex'}
            try:
                _argv = _fork_launcher.card_resume(card, _ag, resume_sid, _codex_config_provider())
            except FileNotFoundError as error:
                return self._reply(503, {"error": "card_command_unavailable", "hint": str(error)})
            inner = " ".join(shlex.quote(f) for f in _argv)
            if cwd:
                inner = "cd " + shlex.quote(cwd) + " && " + inner
        else:
            inner = _agent.launch_inner(_ag, cwd, sid=resume_sid, resume=True, launcher=_launcher) \
                if cwd else (_launcher + " " + " ".join(
                    shlex.quote(f) for f in _ag.resume_flags(resume_sid)))
        inner = _with_terminal_identity(inner, **terminal_identity)
        # Run inside a holder (abduco/tmux) if available, so a page refresh
        # re-attaches to the SAME claude instead of re-resuming. Graceful
        # fallback to direct resume when no holder is installed.
        inner, holder_name = _wrap_in_holder(sid, inner)
        import socket
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        # Strip ZELLIJ* env: serve.py itself runs inside a zellij session, so a
        # child would inherit ZELLIJ_SESSION_NAME and `zellij attach <that>`
        # would panic with "trying to attach to the current session". Clearing
        # it makes ttyd's shell a fresh client that can attach/mirror.
        child_env = _terminal_child_env({
            k: v for k, v in os.environ.items() if not k.startswith("ZELLIJ")
        })
        # xterm owns selection independently of its renderer. The patched index
        # forwards term.getSelection() through Clipboard API, so Canvas keeps
        # drag-select + ⌘C / right-click Copy without thousands of DOM rows.
        # rightClickSelectsWord=true → right-click selects the word under cursor.
        # -I patched index → suppresses the browser's own context menu so it no
        #   longer pops over the selection (the rightClickSelectsWord option alone
        #   does NOT stop it). Falls back to no -I if patching fails.
        args = [*_ttyd_server_args(ttyd, port),
                "-b", f"/term/{sid}",   # DD-040: served behind the :9876 proxy
                *_ttyd_terminal_options(sid[:8]),
                *_ttyd_look()]
        idx = _ttyd_patched_index()
        if idx:
            args += ["-I", idx]
        args += ["bash", "-lc", inner]
        try:
            reserved = _reserve_terminal_adapter(sid, {
                "holder": holder_name,
                "name": "stray-" + sid[:8],
                "based": True,
                "happy": _ag.name == "claude" and _happy_enabled(),
                "agent": _ag.name,
                "route_key": sid,
            }, port)
        except Exception as error:
            return self._reply(500, {"error": str(error)})
        try:
            proc = subprocess.Popen(
                args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=child_env,
                start_new_session=True)  # detach: serve Ctrl-C must NOT kill the terminal
            _TERMINALS[sid] = _publish_terminal_adapter(sid, reserved, proc)
        except Exception as error:
            _discard_terminal_reservation(sid, reserved, keep_holder=False)
            return self._reply(500, {"error": str(error)})
        _control_terminal_observed(
            sid, _TERMINALS[sid], transport_phase="connecting",
            holder_phase="starting")
        # The control-plane observation fills durable card/attempt/terminal
        # identity back into the compatibility registry. Persist afterwards;
        # saving first produced a process that worked until the next server
        # restart, then reopened as an anonymous terminal.
        _persist_terminal_registry()
        time.sleep(0.4)  # let ttyd bind before the browser connects
        return self._reply(200, {"url": self._term_url(sid), "mode": mode})

    def _handle_chat(self, body: dict):
        """Open the resident non-card chat for the configured/requested Agent.

        Each Agent owns an independent persistent history. Legacy Claude chat is
        migrated in place; Codex learns its sid from SessionStart without ever
        overwriting the Claude marker. All histories stay non-card forever."""
        ttyd = shutil.which("ttyd")
        if not ttyd:
            return self._reply(503, {"error": "ttyd not installed", "hint": "brew install ttyd"})
        cwd = os.path.expanduser("~")          # global drawer — not tied to any repo
        requested = ((body.get("agent") or "").strip()
                     or _agent.default_agent_name(str(CACHE_DIR / "config.json")))
        chat_agent = _agent.agent_for(requested)
        if not chat_agent.available():
            return self._reply(503, {"error": chat_agent.cli + " CLI not found"})

        ent = _chat.session_for(CACHE_DIR, chat_agent.name) or {}
        sid, token = ent.get("sid"), ent.get("token")
        if not sid and not token:
            import uuid as _uuid
            token = "new-chat-" + _uuid.uuid4().hex[:8]
        minted = chat_agent.mint_session_id() if not sid else None
        if minted:
            sid = minted
        term_key = sid or token
        fresh = not ent.get("sid")

        _chat.write_session(
            CACHE_DIR, chat_agent.name, sid=sid, token=token,
            created_at=ent.get("created_at") or datetime.now(timezone.utc).isoformat(),
            cwd=cwd)
        _rekey_captured_terminals()
        term_key = sid or token
        # DD-044: resident chat is a typed Workbench system tab, never a Card.
        # Bind its public token/SID into the separate activity projection so a
        # blank terminal has an honest idle state before its first Hook, and a
        # Codex SessionStart can later rekey the same stable tab without losing
        # activity. This command deliberately creates no Card or Attention row.
        control = _control_store()
        tab_ref = "chat::" + chat_agent.name
        if control is not None:
            changed = _control_best_effort(
                lambda: control.bind_system_tab_session(
                    tab_ref, term_key,
                ),
                context="bind resident chat activity",
            )
            if changed:
                _publish_live_status_change()

        if body.get("refresh"):
            if control is None:
                return self._reply(503, {
                    "error": "control_plane_unavailable",
                    "hint": "无法确认闲聊是否仍在生成，已保留原会话，请重试。",
                    "retryable": True,
                })
            with _term_lock(term_key):
                current = _TERMINALS.get(term_key)
                if current and current.get("kind") not in (None, "chat"):
                    return self._reply(409, {
                        "error": "terminal changed",
                        "hint": "当前终端已不再属于闲聊，已拒绝重启，请重试。",
                        "retryable": True,
                    })
                activity = _control_best_effort(
                    lambda: control.system_tab_activity(tab_ref),
                    context="check resident chat refresh boundary",
                )
                phase = str((activity or {}).get("phase") or "")
                if (str((activity or {}).get("session_id") or "") != term_key
                        or phase not in {
                            "idle", "running", "needs_user", "done_unread",
                        }):
                    return self._reply(503, {
                        "error": "control_plane_unavailable",
                        "hint": "无法确认闲聊的当前状态，已保留原会话，请重试。",
                        "retryable": True,
                    })
                at_prompt = bool(
                    current and _holder_agent_input_ready(
                        current, require_prompt=True)
                )
                if current and not at_prompt:
                    return self._reply(409, {
                        "error": "turn_running",
                        "hint": "闲聊仍在生成内容；请先完成或中断这一轮，再刷新会话。",
                        "retryable": True,
                    })
                if phase == "running":
                    if not current:
                        return self._reply(409, {
                            "error": "turn_running",
                            "hint": "闲聊仍在生成内容；请先完成或中断这一轮，再刷新会话。",
                            "retryable": True,
                        })
                    _control_best_effort(
                        lambda: control.record_system_tab_activity(
                            tab_ref=tab_ref, session_id=term_key,
                            phase="needs_user", reason="prompt_surface",
                            event_id=("chat-refresh-prompt::"
                                      + str(current.get("holder_id") or term_key)),
                        ),
                        context="recover resident chat prompt boundary",
                    )
                    recovered = _control_best_effort(
                        lambda: control.system_tab_activity(tab_ref),
                        context="confirm resident chat prompt boundary",
                    ) or {}
                    if (str(recovered.get("session_id") or "") != term_key
                            or str(recovered.get("phase") or "") == "running"):
                        return self._reply(503, {
                            "error": "control_plane_unavailable",
                            "hint": "闲聊状态尚未完成收敛，已保留原会话，请重试。",
                            "retryable": True,
                        })
                    _publish_live_status_change()
                if current and not self._close_terminal(
                        term_key, kill_holder=True,
                        reason="explicit resident chat refresh"):
                    return self._reply(409, {
                        "error": "terminal changed",
                        "hint": "闲聊终端身份已变化，已拒绝重启过期进程，请重试。",
                        "retryable": True,
                    })

        def chat_payload() -> dict:
            """Return post-open activity and durably acknowledge one result."""
            activity = {}
            if control is not None:
                before = _control_best_effort(
                    lambda: control.system_tab_activity(tab_ref),
                    context="read resident chat activity",
                ) or {}
                if str(before.get("phase") or "") == "done_unread":
                    activity = _control_best_effort(
                        lambda: control.acknowledge_system_tab_activity(
                            tab_ref, term_key,
                        ),
                        context="acknowledge resident chat activity",
                    ) or before
                    if str(activity.get("phase") or "") != "done_unread":
                        _publish_live_status_change()
                else:
                    activity = before
            phase = str(activity.get("phase") or "idle")
            return {
                "sid": sid, "token": token, "agent": chat_agent.name,
                "status": {"needs_user": "needs_you"}.get(phase, phase),
                "status_since": activity.get("phase_since"),
                "status_revision": activity.get("revision"),
            }
        ex = _TERMINALS.get(term_key)
        observation = _observe_terminal_chain(
            ex or {}, force_holder_probe=True, force_adapter_probe=True)
        if (
            ex
            and observation.status == _terminal_supervisor.HEALTHY
            and ex.get("holder") == _terminal_holder()
            and ex.get("based")
        ):
            return self._reply(200, {
                "url": self._term_url(term_key), **chat_payload(),
                "reused": True,
            })
        if ex and observation.holder_alive:
            if ex.get("pid"):
                try:
                    stopped = _stop_terminal_adapter(
                        term_key, ex, reason="chat adapter reattach")
                except Exception:
                    stopped = False
                if not stopped:
                    return self._reply(409, {
                        "error": "terminal changed",
                        "hint": "闲聊终端身份已变化，已拒绝替换过期 adapter，请重试。",
                        "retryable": True,
                    })
            try:
                _TERMINALS[term_key] = {
                    **_spawn_holder_adapter(ttyd, term_key, ex),
                    "kind": "chat", "session_id": sid,
                }
            except Exception as error:
                return self._reply(500, {
                    "error": str(error), "recovery": "chat-reattach",
                })
            _persist_terminal_registry()
            time.sleep(0.4)
            return self._reply(200, {
                "url": self._term_url(term_key), **chat_payload(),
                "reused": True, "reattached": True,
            })
        if ex:
            if ex.get("pid"):
                try:
                    stopped = _stop_terminal_adapter(
                        term_key, ex, reason="chat adapter replacement")
                except Exception:
                    stopped = False
                if not stopped:
                    return self._reply(409, {
                        "error": "terminal changed",
                        "hint": "闲聊终端身份已变化，已拒绝恢复过期进程，请重试。",
                        "retryable": True,
                    })
            if (ex.get("holder_id") and ex.get("holder")
                    and not _finish_absent_terminal_holder(
                        term_key, ex, reason="holder absent before chat resume")):
                _detach_terminal_adapter(ex)
                _persist_terminal_registry()
                return self._reply(409, {
                    "error": "terminal changed",
                    "hint": "闲聊终端持有者状态刚刚变化，已拒绝覆盖，请重试。",
                    "retryable": True,
                })
            _TERMINALS.pop(term_key, None)
            _persist_terminal_registry()

        launcher = chat_agent.launcher(happy=_happy_enabled())
        if sid and not fresh:
            flags = list(chat_agent.resume_flags(sid))
            if chat_agent.name == "codex":
                flags = ["-c", "model_provider=" + _codex_config_provider()] + flags
        else:
            flags = list(chat_agent.start_flags(sid))
        inner = ("cd " + shlex.quote(cwd) + " && "
                 + " ".join(shlex.quote(p) for p in ([launcher] + flags)))
        inner = _with_launch_token(inner, "STRAY_CHAT_TOKEN", token)
        inner, holder_name = _wrap_in_holder(term_key, inner)
        import socket
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        child_env = _terminal_child_env({
            k: v for k, v in os.environ.items() if not k.startswith("ZELLIJ")
        })
        args = [*_ttyd_server_args(ttyd, port),
                "-b", f"/term/{term_key}",
                *_ttyd_terminal_options("chat"),
                *_ttyd_look()]
        idx = _ttyd_patched_index()
        if idx:
            args += ["-I", idx]
        args += ["bash", "-lc", inner]
        try:
            reserved = _reserve_terminal_adapter(term_key, {
                "holder": holder_name,
                "name": "stray-" + term_key[:8],
                "based": True,
                "happy": chat_agent.name == "claude" and _happy_enabled(),
                "agent": chat_agent.name,
                "kind": "chat",
                "session_id": sid,
                "route_key": term_key,
            }, port)
        except Exception as error:
            return self._reply(500, {"error": str(error)})
        try:
            proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    env=child_env, start_new_session=True)
            _TERMINALS[term_key] = _publish_terminal_adapter(
                term_key, reserved, proc)
        except Exception as error:
            _discard_terminal_reservation(
                term_key, reserved, keep_holder=False)
            return self._reply(500, {"error": str(error)})
        time.sleep(0.4)
        return self._reply(200, {
            "url": self._term_url(term_key), **chat_payload(), "fresh": fresh,
        })

    def _handle_new_session(self, body: dict):
        """Start a fresh Agent session in a chosen directory and webterminal.

        Claude pre-mints its sid; Codex binds its sid from SessionStart. Until
        then the terminal is keyed by an ephemeral token."""
        cwd = (body.get("cwd") or "").strip()
        cwd = os.path.expanduser(cwd) if cwd else os.path.expanduser("~")
        if not os.path.isdir(cwd):
            return self._reply(400, {"error": "not a directory", "hint": cwd})
        # DD-022-B: optionally start the session in a NEW git worktree (semantic
        # name). We reuse Claude Code's native `claude --worktree <slug>` (creates
        # .claude/worktrees/<slug>/), so we inherit its conventions instead of
        # rebuilding worktree management.
        want_wt = bool(body.get("worktree"))
        wt_name = _worktree.slugify(body.get("name") or "") if _worktree else ""
        parent = (body.get("parent") or "").strip()        # DD-025: parent session id
        prompt = (body.get("prompt") or "").strip()        # DD-025: seed the child's task
        inherit_context = body.get("inherit_context", False)
        if not isinstance(inherit_context, bool) or (inherit_context and not (parent and want_wt)):
            return self._reply(400, {"error": "invalid_context_inheritance",
                "hint": "继承上下文需要主卡和独立子卡工作区"})
        if parent:
            store = _control_store()
            parent_id = store.resolve_card_id(parent) if store else None
            parent_card = store.card(parent_id) if parent_id else None
            if not parent_card or parent_card.get("deleted_at"):
                return self._reply(409, {"error": "unmanaged_parent",
                    "hint": "只有已受 Stray 管理的卡片可以创建子卡"})
        # A parent-spawned worktree is a nested sub-card. Its implementation is
        # agent-aware and lives in _subcard_api.
        if parent and want_wt:
            requested_command = (body.get("command") or "").strip()
            if requested_command and requested_command not in _fork_launcher.CHOICES:
                return self._reply(400, {"error": "invalid_card_command"})
            requested_agent = ('codex' if requested_command in ('codex', 'codex-home') else requested_command) or (body.get("agent") or "").strip()
            if not requested_agent:
                requested_agent = _agent_for_sid(parent).name
            return self._reply(*self._spawn_subcard(
                cwd, body.get("name") or "", parent, prompt,
                agent_name=requested_agent, command_name=requested_command or None,
                inherit_context=inherit_context))
        # Only the embedded-terminal path below needs ttyd — a sub-card spawn
        # (above) degrades gracefully without it, so don't gate it on ttyd.
        ttyd = shutil.which("ttyd")
        if not ttyd:
            return self._reply(503, {"error": "ttyd not installed", "hint": "brew install ttyd"})
        import uuid as _uuid
        token = "new-" + _uuid.uuid4().hex[:8]
        # A new Card snapshots its exact executable. Explicit command (or the
        # legacy agent field) outranks the machine's new-Card default.
        command_name = (body.get("command") or "").strip() or (body.get("agent") or "").strip() or _fork_launcher.configured(CACHE_DIR)
        if command_name not in _fork_launcher.CHOICES:
            return self._reply(400, {"error": "invalid_card_command"})
        if not _fork_launcher.executable(command_name):
            return self._reply(503, {"error": "card_command_unavailable", "hint": command_name + " 未安装或不可执行"})
        new_agent = _agent.agent_for('codex' if command_name in ('codex', 'codex-home') else 'claude')
        # Codex does not emit the Stop hook for a positional startup prompt.
        # Launch its real interactive TUI first, then make the caller deliver
        # the initial task through /api/send once the holder reports an input
        # surface. That path produces the same durable turn boundary as every
        # later prompt and cannot paste into the launch shell. Claude retains
        # its native startup-prompt path.
        prompt_pending = bool(prompt and new_agent.name == "codex")
        launch_prompt = None if prompt_pending else (prompt or None)
        # claude pre-mints its session id (--session-id) so identity is fixed at
        # t=0. codex CANNOT (openai/codex#13242): mint_session_id()→None. Then the
        # terminal is keyed by the ephemeral token and the sid is bound later
        # (DD-046, via the SessionStart hook). `term_key` unifies both: it's the
        # sid for claude, the token for codex.
        child_sid = new_agent.mint_session_id()   # str for claude, None for codex
        term_key = child_sid or token
        launcher_str = (_fork_launcher.executable('codex-home') if command_name == 'codex-home'
                        else new_agent.launcher(happy=_happy_enabled()))
        wt_path = ""   # the worktree dir we expect claude to create (for sid capture)
        branch = ""
        if want_wt:
            cl0 = _worktree.compute_code_location(cwd) if _worktree else None
            if not cl0:
                return self._reply(400, {"error": "not a git repo",
                                         "hint": "新建 worktree 需要在一个 git 仓库目录里"})
            # ensure a slug so we know the worktree path (to capture the child sid)
            if not wt_name:
                wt_name = "task-" + _uuid.uuid4().hex[:6]
            # realpath: the child session records its cwd resolved (e.g. /tmp →
            # /private/tmp on macOS), so the prefix we match against must be too.
            main_repo = cl0.get("main_repo") or cwd
            wt_path = os.path.realpath(os.path.join(main_repo, ".claude", "worktrees", wt_name))
            branch = "worktree-" + wt_name
        # DD-048: Card + LaunchAttempt + Workbench intent exist before any
        # fallible process operation. Legacy UI still keys its terminal tab by
        # sid/token during the shadow period, while this permanent card_id is
        # already available to diagnostics and the future OpenCard command.
        control_created = None
        control = _control_store()
        if control is not None:
            parent_card_id = (control.card_for_sid(parent)
                              or control.card_for_token(parent)) if parent else None
            control_created = _control_best_effort(
                lambda: control.create_card(
                    name=(body.get("name") or "").strip(), agent=new_agent.name, launcher=command_name,
                    cwd=cwd, parent_id=parent_card_id, worktree=wt_path or None,
                    idempotency_key="new-session::" + token, launch_token=token,
                ), context="create card")
        control_payload = ({
            "card_id": control_created["card_id"],
            "attempt_id": control_created["attempt_id"],
            "generation": control_created["generation"],
        } if control_created else {})
        workspace_identity = ""
        if control_created:
            try:
                if _workspace_api.launch(control, control_created["card_id"], cwd=cwd):
                    workspace_identity = _workspace_api.prompt(control, control_created["card_id"])
            except _workspace_api.WorkspaceError as error:
                control.advance_attempt(control_created["attempt_id"], control_created["generation"],
                                        "failed", error_code=error.code, error_detail=str(error))
                return self._reply(error.status, {"error": error.code, "hint": str(error), **control_payload})
        if want_wt:
            if control_created:
                _control_best_effort(
                    lambda: control.advance_attempt(
                        control_created["attempt_id"], control_created["generation"],
                        "provisioning_worktree"), context="worktree phase")
            # Create the worktree BEFORE publishing a terminal/tab. ttyd starts
            # its child only when a browser connects; placing `git worktree add`
            # inside that child let a slow native work surface lose the newborn
            # ttyd first, leaving a permanent new-* tab with no directory/session.
            ok, wt_error, _created_now = _worktree.create_linked_worktree(
                main_repo, wt_path, branch)
            if not ok:
                if control_created:
                    _control_best_effort(
                        lambda: control.advance_attempt(
                            control_created["attempt_id"], control_created["generation"],
                            "failed", error_code="worktree_create_failed",
                            error_detail=wt_error), context="worktree failure")
                return self._reply(409, {"error": "worktree create failed",
                                         "hint": wt_error, "path": wt_path,
                                         **control_payload})
            parts = (launcher_str.split()
                     + new_agent.start_flags(child_sid, identity=workspace_identity or None, prompt=launch_prompt))
            inner = ("cd " + shlex.quote(wt_path) + " && "
                     + " ".join(shlex.quote(p) for p in parts))
        else:
            parts = (launcher_str.split()
                     + new_agent.start_flags(child_sid, identity=workspace_identity or None, prompt=launch_prompt))
            inner = "cd " + shlex.quote(cwd) + " && " + " ".join(shlex.quote(p) for p in parts)
        inner = _with_terminal_identity(
            inner,
            card_id=str((control_payload or {}).get("card_id") or ""),
            attempt_id=str((control_payload or {}).get("attempt_id") or ""),
            launch_token=token,
            generation=(control_payload or {}).get("generation"),
            created_token=token,
        )
        # holder 按 term_key 命名(claude=预铸 child_sid,codex=token —— codex 无
        # 预铸 sid)。claude 必须用真 sid(stray-<sid8>):否则 tmux 会话叫
        # stray-new-XXXX,任何走「新起」分支的 _open_terminal(child_sid) 会造
        # stray-<child_sid8> —— 名字对不上,`new-session -A` 兜底失效 → 起第二个
        # claude → 同 sid 分叉(single-driver)。codex 无 sid,holder 与终端都按
        # token 键控,到 SessionStart 绑定 sid 后再由 open-terminal 走 resume 路径。
        # (用户 2026-07-13:agent-env holder 叫 stray-new-8b64、非 stray-<sid>。)
        inner, holder_name = _wrap_in_holder(term_key, inner)
        import socket as _socket
        s = _socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        child_env = _terminal_child_env({
            k: v for k, v in os.environ.items() if not k.startswith("ZELLIJ")
        })
        args = [*_ttyd_server_args(ttyd, port),
                "-b", f"/term/{term_key}",   # DD-040/045: sid for claude, token for codex
                *_ttyd_terminal_options("new"),
                *_ttyd_look()]
        idx = _ttyd_patched_index()
        if idx:
            args += ["-I", idx]
        args += ["bash", "-lc", inner]
        if control_created:
            _control_best_effort(
                lambda: control.advance_attempt(
                    control_created["attempt_id"], control_created["generation"],
                    "spawning_terminal"), context="terminal spawn phase")
        try:
            reserved = _reserve_terminal_adapter(token, {
                "route_key": term_key,
                "holder": holder_name,
                # name follows term_key because it is also the holder identity.
                "name": "stray-" + term_key[:8],
                "based": True,
                "happy": new_agent.name == "claude" and _happy_enabled(),
                "agent": new_agent.name,
                "new_card": True,
                "input_started": bool(launch_prompt),
                "terminal_id": "terminal::" + token,
                **control_payload,
            }, port)
        except Exception as error:
            if control_created:
                _control_best_effort(
                    lambda: control.advance_attempt(
                        control_created["attempt_id"], control_created["generation"],
                        "failed", error_code="terminal_reservation_failed",
                        error_detail=str(error)),
                    context="terminal reservation failure")
            return self._reply(500, {
                "error": str(error),
                "error_code": "terminal_reservation_failed",
                "hint": (
                    "终端路由暂时无法保存；卡片已保留并标记为启动失败，"
                    "没有消息被误发到其他卡片。请稍后重新新建。"
                ),
                "retryable": True,
                **control_payload,
            })
        try:
            proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    env=child_env, start_new_session=True)
            _TERMINALS[token] = _publish_terminal_adapter(
                token, reserved, proc)
        except Exception as error:
            _discard_terminal_reservation(
                token, reserved, keep_holder=False)
            if control_created:
                _control_best_effort(
                    lambda: control.advance_attempt(
                        control_created["attempt_id"], control_created["generation"],
                        "failed", error_code="terminal_spawn_failed",
                        error_detail=str(error)),
                    context="terminal spawn failure")
            return self._reply(500, {"error": str(error), **control_payload})
        # The server is the cross-window source of truth for open tabs. Record
        # the provisional token now; SessionStart will atomically rekey it to
        # the real Codex sid. Relying only on browser memory made a newly created
        # terminal disappear on the next reconciliation tick.
        _remember_terminal_tabs([term_key], term_key)
        if _created is not None:
            try:
                _created.register(str(CREATED_JSON), token,
                                  name=(body.get("name") or "").strip(), cwd=cwd,
                                  worktree_path=wt_path or None,
                                  worktree_name=wt_name if want_wt else None,
                                  parent=parent or None,
                                  initial_task=(body.get("prompt") or "").strip(),
                                  **control_payload)
                _created.annotate(str(CREATED_JSON), token, agent=new_agent.name)
                if child_sid is not None:
                    # claude: sid 是我们铸的(--session-id),t=0 确定,无捕获竞态。
                    _created.capture_sid(str(CREATED_JSON), token, child_sid)
            except Exception:
                pass
        if control_created:
            if child_sid is not None:
                _control_best_effort(
                    lambda: control.bind_session(
                        sid=child_sid, agent=new_agent.name, source="startup",
                        launch_token=token,
                        expected_generation=control_created["generation"],
                        event_id="session-start::" + token + "::" + child_sid),
                    context="pre-minted session bind")
            else:
                _control_best_effort(
                    lambda: control.advance_attempt(
                        control_created["attempt_id"], control_created["generation"],
                        "waiting_session"), context="waiting session phase")
            _control_best_effort(
                lambda: control.upsert_terminal(
                    terminal_id="terminal::" + token,
                    card_id=control_created["card_id"],
                    attempt_id=control_created["attempt_id"],
                    session_id=child_sid,
                    generation=control_created["generation"],
                    route_key=term_key, holder_phase="starting",
                    transport_phase="connecting", pid=proc.pid, port=port),
                context="terminal observed state")
        if child_sid is not None:
            # claude: key the terminal by sid directly, so a later "open terminal"
            # on the card reuses this live ttyd.
            try:
                ent = _TERMINALS.pop(token, None)
                if ent:
                    _TERMINALS[child_sid] = ent
                    _persist_terminal_registry()
            except Exception:
                pass
        # codex: no pre-minted sid — terminal stays keyed by `token` (== term_key),
        # and the real sid binds later via the SessionStart hook (DD-046). Until
        # then the card is a starting placeholder driven by _created.
        time.sleep(0.4)
        return self._reply(200, {"url": self._term_url(term_key), "token": token,
                                 "sid": child_sid, "agent": new_agent.name,
                                 "prompt_pending": prompt_pending,
                                 "cwd": cwd, "worktree": want_wt,
                                 "worktree_name": wt_name if want_wt else None,
                                 "parent": parent or None, **control_payload})

    # (DD-033: /api/merge — the DD-016 card-merge endpoint — was retired.
    # Card = session; initiative_links.json is no longer read or written.)

    def _handle_lifecycle(self, body: dict):
        """Pause / resume the pipeline (DD-005). Body:
            {"action": "pause" | "resume", "reason": "..." (optional)}
        Returns the new state."""
        action = (body.get("action") or "").lower()
        if action == "pause":
            reason = (body.get("reason") or "via dashboard").strip()
            from _lifecycle import pause
            state = pause(reason=reason, by="dashboard")
            return self._reply(200, state)
        if action == "resume":
            from _lifecycle import resume
            state = resume()
            return self._reply(200, state)
        return self._reply(400, {"error": "action must be 'pause' or 'resume'"})

    def _handle_lang(self, body: dict):
        """Persist the UI / content language. Body: {"lang": "zh-CN"|"en"}.
        Returns {"lang": <normalized>}. Takes effect immediately for the UI
        (next /api/data poll) and for future AI summaries; existing cards are
        re-translated only if the user separately calls /api/retranslate."""
        lang = _set_lang_config(body.get("lang") or "")
        return self._reply(200, {"lang": lang})

    def _retranslate_status(self) -> dict:
        """Read the re-translate progress file, but treat a 'running' status as
        FALSE if the worker is actually gone — an interrupted run (container
        restart, kill, crash) would otherwise leave running:true forever, which
        blocks new runs and shows a phantom progress bar. Liveness = the stamped
        pid is still alive AND the status was updated recently."""
        try:
            d = json.loads(RETRANSLATE_STATUS.read_text())
        except Exception:
            return {"running": False}
        if not isinstance(d, dict) or not d.get("running"):
            return d if isinstance(d, dict) else {"running": False}
        pid, ts = d.get("pid"), d.get("ts") or 0
        alive = False
        if isinstance(pid, int):
            try:
                os.kill(pid, 0)
                alive = True
            except PermissionError:
                alive = True            # exists, just not signnable by us
            except Exception:
                alive = False           # ProcessLookupError → gone
        fresh = (time.time() - ts) < 300 if ts else False
        if not (alive and fresh):
            d = {**d, "running": False, "stale": True}
        return d

    def _handle_retranslate_get(self):
        """Poll progress of an in-flight card re-translation."""
        return self._reply(200, self._retranslate_status())

    def _handle_retranslate(self, body: dict):
        """Re-translate every already-summarized card into the current (or
        given) language — Haiku-translates cache/summaries/*.md + dashboard.json
        card fields in place. Runs in the BACKGROUND and brackets itself with a
        pipeline pause/resume (--manage-lifecycle). Poll GET /api/retranslate.
        Returns 202 on kick, 200 if one's already running."""
        if not RETRANSLATE_PY.exists():
            return self._reply(503, {"error": "retranslate.py missing"})
        st = self._retranslate_status()
        if st.get("running"):
            return self._reply(200, {"ok": True, "already": True, "status": st})
        argv = ["python3", str(RETRANSLATE_PY), "--manage-lifecycle"]
        lang = (body.get("lang") or "").strip()
        if lang:
            argv += ["--lang", lang]
        try:
            subprocess.Popen(argv, env=os.environ.copy(),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return self._reply(202, {"ok": True, "note": "retranslate started"})
        except Exception as e:
            return self._reply(500, {"error": str(e)})

    # ---- Zellij actions ----------------------------------------------------

    # ---- Per-item delete / archive (append, not overwrite) ----------------

    def _remove_from_dashboard(self, iid: str,
                               sessions: list[str] | None = None):
        """Drop an initiative from dashboard.json now + regen, so the cockpit
        reflects a delete/archive immediately (classify also honors it via
        deleted_ids.json / the archive dir on the next run)."""
        try:
            session_ids = {
                str(sid) for sid in (sessions or []) if str(sid).strip()
            }
            aliases = (
                {str(iid)} | session_ids
                | {f"card::{sid}" for sid in session_ids}
            )

            def keep(init: dict) -> bool:
                if str(init.get("id") or "") in aliases:
                    return False
                return session_ids.isdisjoint(
                    str(sid) for sid in (init.get("sessions") or []) if sid
                )

            d = json.loads(DASHBOARD_JSON.read_text())
            for ws in d.get("workspaces", []):
                ws["initiatives"] = [
                    init for init in (ws.get("initiatives") or []) if keep(init)
                ]
            d["workspaces"] = [w for w in d.get("workspaces", []) if (w.get("initiatives") or [])]
            sys.path.insert(0, str(REPO_ROOT / "bin"))
            import classify
            classify.atomic_write_json(DASHBOARD_JSON, d)
            threading.Thread(target=regenerate_html, daemon=True).start()
        except Exception:
            pass

    def _sessions_for_init_id(self, iid: str) -> list:
        """The sessions[] of the card with this id, from the current dashboard.
        DD-029: stored in the tombstone so classify can session-tombstone (not just
        id-tombstone) — otherwise the AI re-mints the still-summarized session under
        a fresh id and the deleted card resurrects."""
        sessions = []
        try:
            d = json.loads(DASHBOARD_JSON.read_text())
            for ws in d.get("workspaces", []):
                for i in (ws.get("initiatives") or []):
                    if i.get("id") == iid:
                        sessions.extend(i.get("sessions") or [])
        except Exception:
            pass
        store = _control_store()
        if store is not None:
            try:
                resolved = store.resolve_card_id(iid)
                card = store.card(resolved) if resolved else None
                sessions.extend(
                    row["sid"] for row in (card or {}).get("sessions") or []
                    if row.get("sid")
                )
            except Exception:
                pass
        return list(dict.fromkeys(str(sid) for sid in sessions if sid))

    def _close_card_terminals(self, card_id: str) -> tuple[bool, list[str]]:
        """Stop every durable runtime process owned by one hibernating Card.

        A Card can be addressed by its stable id while the in-memory terminal
        is still keyed by a launch token or Session id.  Match only identities
        already owned by the Card in SQLite; cwd/tmux process scans are not
        ownership evidence. The already-committed work state determines the
        audit reason; delete keeps its stricter tombstone wording while
        park/complete/archive are reversible runtime hibernation.
        """
        reason = "card runtime hibernation"
        store = _control_store()
        if store is not None:
            try:
                card = store.card(card_id) or {}
                state = str(card.get("work_state") or "")
                reason = (
                    "card deletion" if card.get("deleted_at")
                    else f"card {state} hibernation" if state
                    else reason
                )
            except Exception:
                pass
        return _stop_card_runtimes(
            card_id,
            close_current=lambda identity, kill_holder=False: self._close_terminal(
                identity, kill_holder=kill_holder, reason=reason,
            ),
            reason=reason,
        )

    def _control_work_state(self, identity: str, state: str, *,
                            snoozed_until: str | None = None,
                            close_workbench: bool | None = None,
                            expected_generation: int | None = None,
                            event_id: str | None = None):
        """Commit one Card lifecycle command before projecting legacy files.

        In authoritative/required mode an unknown Card is a rejected command,
        not permission to mutate the compatibility files anyway.  Legacy-only
        fallback remains available solely while the control-plane cutover flag
        is off.
        """
        store = _control_store()
        if store is None:
            if _control_authoritative() or _control_required():
                raise _LifecycleCommandError(
                    503, "control_plane_unavailable",
                    "authoritative control plane unavailable",
                )
            return None
        try:
            resolved = store.resolve_card_id(identity)
        except Exception as error:
            raise _LifecycleCommandError(
                503, "control_plane_unavailable", str(error),
            ) from error
        if not resolved:
            if _control_authoritative() or _control_required():
                raise _LifecycleCommandError(
                    404, "card_not_found",
                    f"no authoritative Card for {identity}",
                )
            return None
        try:
            return store.set_work_state(
                resolved, state, snoozed_until=snoozed_until,
                close_workbench=close_workbench,
                expected_generation=expected_generation,
                event_id=event_id,
            )
        except KeyError as error:
            raise _LifecycleCommandError(
                404, "card_not_found", f"no authoritative Card for {identity}",
            ) from error
        except Exception as error:
            stale = (
                _control_plane is not None
                and isinstance(error, (_control_plane.StaleGenerationError,
                                       _control_plane.StaleRevisionError))
            )
            invalid = (
                _control_plane is not None
                and isinstance(error, _control_plane.InvalidTransitionError)
            )
            raise _LifecycleCommandError(
                409 if (stale or invalid) else 503,
                ("stale_generation" if stale else
                 "invalid_transition" if invalid else
                 "control_plane_write_failed"),
                str(error),
            ) from error

    def _control_activity(self, identity: str, event_type: str, *,
                          turn_id: str | None = None,
                          expected_revision: int | None = None,
                          expected_generation: int | None = None,
                          event_id: str | None = None):
        """Apply an explicit user attention command through DD-059 reducer."""
        store = _control_store()
        if store is None:
            raise _LifecycleCommandError(
                503, "control_plane_unavailable",
                "authoritative control plane unavailable",
            )
        try:
            resolved = store.resolve_card_id(identity)
            if not resolved:
                raise KeyError(identity)
            return store.apply_lifecycle(
                resolved, event_type,
                turn_id=turn_id,
                expected_revision=expected_revision,
                expected_generation=expected_generation,
                event_id=event_id,
            )
        except KeyError as error:
            raise _LifecycleCommandError(
                404, "card_not_found", f"no authoritative Card for {identity}",
            ) from error
        except Exception as error:
            invalid = _control_plane is not None and isinstance(
                error, (_control_plane.InvalidTransitionError,
                        _control_plane.StaleGenerationError,
                        _control_plane.StaleRevisionError))
            raise _LifecycleCommandError(
                409 if invalid else 503,
                "invalid_transition" if invalid else "control_plane_write_failed",
                str(error),
            ) from error

    @staticmethod
    def _lifecycle_args(body: dict, action: str) -> dict:
        """Extract the concurrency/idempotency envelope shared by Card commands."""
        generation = body.get("expected_generation")
        if generation in ("", None):
            generation = None
        else:
            try:
                generation = int(generation)
            except (TypeError, ValueError) as error:
                raise _LifecycleCommandError(
                    400, "invalid_generation", "expected_generation must be an integer",
                ) from error
        event_id = str(body.get("event_id") or body.get("idempotency_key") or "").strip()
        return {
            "expected_generation": generation,
            "event_id": event_id or None,
        }

    def _reply_lifecycle_error(self, error: _LifecycleCommandError):
        return self._reply(error.status, {
            "error": error.code,
            "detail": error.detail,
            "committed": False,
        })

    def _reply_projection_error(self, error: Exception, card: dict | None,
                                state: str):
        """The authority committed; make that explicit so a retry is safe."""
        return self._reply(500, {
            "error": "compatibility_projection_failed",
            "detail": str(error),
            "committed": bool(card),
            "retryable": True,
            "card_id": (card or {}).get("id"),
            "work_state": state,
        })

    def _reply_runtime_convergence_error(self, card: dict | None,
                                         state: str,
                                         identities: list[str]):
        """The desired state committed but one exact runtime did not stop."""
        return self._reply(409, {
            "error": "card_runtime_convergence_failed",
            "detail": "卡片已标记为休眠，但至少一个终端进程身份发生变化；请重试。",
            "committed": bool(card),
            "retryable": True,
            "card_id": (card or {}).get("id"),
            "work_state": state,
            "runtime_policy": (card or {}).get("runtime_policy"),
            "runtime_identities": identities,
        })

    def _project_deleted_tombstone(self, iid: str, sessions: list[str],
                                   now: str) -> None:
        """Project an already-committed delete into the legacy assembler guard."""
        with _cache_lock("overrides"):
            try:
                doc = json.loads(DELETED_JSON.read_text())
                if not isinstance(doc, dict):
                    doc = {}
            except Exception:
                doc = {}
            inits = doc.setdefault("initiatives", [])
            hit = next(
                (entry for entry in inits
                 if isinstance(entry, dict) and entry.get("id") == iid),
                None,
            )
            if hit is None:
                inits.append({
                    "id": iid,
                    "deleted_at": now,
                    "sessions": list(dict.fromkeys(sessions)),
                })
            elif sessions:
                hit["sessions"] = list(dict.fromkeys(
                    list(hit.get("sessions") or []) + sessions
                ))
            doc["version"] = 1
            doc["updated_at"] = now
            _atomic_write_json(DELETED_JSON, doc)

    def _handle_delete(self, body: dict):
        iid = (body.get("id") or "").strip()
        if not iid:
            return self._reply(400, {"error": "id required"})
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        sessions = self._sessions_for_init_id(iid)
        lifecycle_args = self._lifecycle_args(body, "delete")
        base_event_id = lifecycle_args.pop("event_id", None)
        try:
            control_card = self._control_work_state(
                iid, "deleted",
                event_id=base_event_id,
                **lifecycle_args,
            )
            card_id = (control_card or {}).get("id") or iid
            cleaned, terminal_identities = self._close_card_terminals(card_id)
        except _LifecycleCommandError as error:
            return self._reply_lifecycle_error(error)
        # DD-059 deletion is visible immediately. Physical process cleanup is
        # a retryable job and cannot hold the Card in a fake ``deleting`` state.
        if control_card:
            try:
                _control_store().record_cleanup_result(
                    card_id, ok=cleaned,
                    error=(None if cleaned else
                           "exact runtime cleanup rejected: "
                           + ",".join(terminal_identities)),
                )
            except Exception as error:
                cleaned = False
                print(f"[serve] cannot record Card cleanup result: {error}",
                      file=sys.stderr)
        try:
            self._project_deleted_tombstone(iid, sessions, now)
            # DD-030: a deleted card must also leave the created-cards registry, else
            # it's re-shown as a 准备中 placeholder / re-exempted next render. Match by
            # the placeholder id too (a no-sid 准备中 card is `pending::<token>`, a
            # captured one `card::<sid>` — neither is in dashboard.json, so the
            # session-based removal alone can't reach a not-yet-real placeholder).
            if _created is not None:
                try:
                    if iid.startswith("pending::"):
                        _created.remove(str(CREATED_JSON), iid[len("pending::"):])
                    elif iid.startswith("card::"):
                        _created.remove_by_sid(str(CREATED_JSON), iid[len("card::"):])
                except Exception:
                    pass
                for s in sessions:
                    try:
                        _created.remove_by_sid(str(CREATED_JSON), s)
                    except Exception:
                        pass
            # DD-046: a deleted card must also leave the card-identity registry,
            # else its sid→card mapping lingers and a codex live record could
            # re-attach to a ghost. The forward entry is keyed by the card id.
            try:
                _cards.remove_card(str(CARDS_JSON), iid)
            except Exception:
                pass
            # DD-038: a deleted card must also leave parked.json (parked + dimmed),
            # else a re-minted card with the same id would resurface 挂起/降级.
            try:
                with _cache_lock("overrides"):
                    pdoc = _load_parked()
                    changed = False
                    for key in ("parked", "dimmed"):
                        orig = pdoc.get(key) or []
                        kept = [e for e in orig if isinstance(e, dict) and e.get("id") != iid]
                        if len(kept) != len(orig):
                            pdoc[key] = kept; changed = True
                    if changed:
                        pdoc["version"] = 1; pdoc["updated_at"] = now
                        _atomic_write_json(PARKED_JSON, pdoc)
            except Exception:
                pass
            self._remove_from_dashboard(iid, sessions)
            return self._reply(200, {
                "ok": True,
                "card_id": (control_card or {}).get("id") or iid,
                "deleted": True,
                "work_state": None,
                "deleted_at": (control_card or {}).get("deleted_at"),
                "cleanup_pending": not cleaned,
                "closed_terminals": terminal_identities,
            })
        except Exception as e:
            return self._reply_projection_error(e, control_card, "deleted")

    def _card_id_for_sid(self, sid: str) -> str:
        try:
            d = json.loads(DASHBOARD_JSON.read_text())
            for ws in d.get("workspaces", []):
                for i in (ws.get("initiatives") or []):
                    if sid in (i.get("sessions") or []):
                        return i.get("id") or ""
        except Exception:
            pass
        return ""

    def _tombstone_card(self, iid: str, sid: str):
        """Compatibility projection only; the caller must commit SQLite first."""
        if not iid:
            return
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._project_deleted_tombstone(iid, [sid] if sid else [], now)
        self._remove_from_dashboard(iid, [sid] if sid else [])

    # ---- DD-038: 挂起 / 解挂 -----------------------------------------------

    def _handle_park(self, body: dict):
        """Press 挂起: stash a card out of attention until wake_at. Upsert by id —
        a re-park / 改时间 on an already-parked card just updates wake_at + note."""
        iid = (body.get("id") or "").strip()
        wake_at = (body.get("wake_at") or "").strip()
        note = (body.get("note") or "").strip()
        if not iid or not wake_at:
            return self._reply(400, {"error": "id and wake_at required"})
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        sessions = self._sessions_for_init_id(iid)
        try:
            control_card = self._control_work_state(
                iid, "snoozed", snoozed_until=wake_at,
                **self._lifecycle_args(body, "park"),
            )
        except _LifecycleCommandError as error:
            return self._reply_lifecycle_error(error)
        if control_card:
            stopped, identities = self._close_card_terminals(control_card["id"])
            if not stopped:
                return self._reply_runtime_convergence_error(
                    control_card, "snoozed", identities,
                )
        try:
            with _cache_lock("overrides"):
                doc = _load_parked()
                entries = doc.get("parked")
                if not isinstance(entries, list):
                    entries = []
                hit = next((e for e in entries
                            if isinstance(e, dict) and e.get("id") == iid), None)
                if hit:
                    hit["wake_at"] = wake_at
                    hit["note"] = note
                    if sessions:
                        hit["sessions"] = sessions
                else:
                    entries.append({"id": iid, "sessions": sessions,
                                    "wake_at": wake_at, "note": note, "parked_at": now})
                doc["version"] = 1
                doc["parked"] = entries
                doc["updated_at"] = now
                _atomic_write_json(PARKED_JSON, doc)
            return self._reply(200, {
                "ok": True,
                "card_id": (control_card or {}).get("id") or iid,
                "work_state": "snoozed",
            })
        except Exception as e:
            return self._reply_projection_error(e, control_card, "snoozed")

    def _handle_unpark(self, body: dict):
        """解挂: drop the card's parked entry. Idempotent."""
        iid = (body.get("id") or "").strip()
        if not iid:
            return self._reply(400, {"error": "id required"})
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            control_card = self._control_work_state(
                iid, "active", close_workbench=False,
                **self._lifecycle_args(body, "unpark"),
            )
        except _LifecycleCommandError as error:
            return self._reply_lifecycle_error(error)
        try:
            with _cache_lock("overrides"):
                doc = _load_parked()
                entries = [e for e in (doc.get("parked") or [])
                           if isinstance(e, dict) and e.get("id") != iid]
                doc["version"] = 1
                doc["parked"] = entries
                doc["updated_at"] = now
                _atomic_write_json(PARKED_JSON, doc)
            return self._reply(200, {
                "ok": True,
                "card_id": (control_card or {}).get("id") or iid,
                "work_state": "active",
            })
        except Exception as e:
            return self._reply_projection_error(e, control_card, "active")

    def _handle_dim(self, body: dict):
        """降为闲置 / 取消 (用户 2026-06-22): {id, on}. on=True → mark the card
        'not important now' so bandFor drops it to 闲置 (overriding 等你/待看/awaiting,
        but yielding to a live running session). NOT 挂起 — no wake time. Stored in
        the same overrides file as parked, under `dimmed`. Auto-expires client-side
        once the card has newer activity than dimmed_at; on=False clears it now."""
        iid = (body.get("id") or "").strip()
        on = bool(body.get("on", True))
        if not iid:
            return self._reply(400, {"error": "id required"})
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        sessions = self._sessions_for_init_id(iid)
        try:
            lifecycle_args = self._lifecycle_args(body, "idle")
            control_card = self._control_activity(
                iid, "CardIdled" if on else "CardReactivated",
                **lifecycle_args,
            )
            if on:
                stopped, identities = self._close_card_terminals(control_card["id"])
                if not stopped:
                    return self._reply_runtime_convergence_error(
                        control_card, "idle", identities,
                    )
            with _cache_lock("overrides"):
                doc = _load_parked()
                entries = [e for e in (doc.get("dimmed") or [])
                           if isinstance(e, dict) and e.get("id") != iid]
                if on:
                    entries.append({"id": iid, "sessions": sessions, "dimmed_at": now})
                doc["version"] = 1
                doc["dimmed"] = entries
                doc["updated_at"] = now
                _atomic_write_json(PARKED_JSON, doc)
            return self._reply(200, {
                "ok": True, "dimmed": on,
                "card_id": control_card["id"],
                "work_state": control_card["work_state"],
                "agent_activity": control_card["agent_activity"],
            })
        except _LifecycleCommandError as error:
            return self._reply_lifecycle_error(error)
        except Exception as e:
            return self._reply(500, {"error": str(e)})

    def _handle_archive(self, body: dict):
        iid = (body.get("id") or "").strip()
        if not iid:
            return self._reply(400, {"error": "id required"})
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            try:
                d = json.loads(DASHBOARD_JSON.read_text())
            except Exception:
                d = {}
            found = fws = None
            for ws in d.get("workspaces", []):
                for i in (ws.get("initiatives") or []):
                    if i.get("id") == iid:
                        found, fws = i, ws; break
                if found:
                    break
            if not found:
                found = self._reader_card(iid)
            if not found:
                return self._reply(404, {"error": "not found"})
            linked = found.get("linked_cwds") or []
            ws_name = ((fws or {}).get("name") or
                       Path((linked or [""])[0]).name or "unknown")
            try:
                control_card = self._control_work_state(
                    iid, "archived", **self._lifecycle_args(body, "archive"),
                )
            except _LifecycleCommandError as error:
                return self._reply_lifecycle_error(error)
            if control_card:
                stopped, identities = self._close_card_terminals(control_card["id"])
                if not stopped:
                    return self._reply_runtime_convergence_error(
                        control_card, "archived", identities,
                    )
            try:
                with _cache_lock("overrides"):
                    ws_dir = ARCHIVE_DIR / safe_dir_name(ws_name)
                    ws_dir.mkdir(parents=True, exist_ok=True)
                    payload = {"archived_at": now, "archived_by": "user",
                               "from_workspace": ws_name, "initiative": found}
                    _atomic_write_json(ws_dir / f"{iid}.json", payload)
                # DD-030: an archived card must also leave the created-cards registry,
                # else it re-merges as a ghost 准备中 placeholder (same as the delete path).
                if _created is not None:
                    for s in (found.get("sessions") or []):
                        try:
                            _created.remove_by_sid(str(CREATED_JSON), s)
                        except Exception:
                            pass
                self._remove_from_dashboard(iid)
                return self._reply(200, {
                    "ok": True,
                    "card_id": (control_card or {}).get("id") or iid,
                    "work_state": "archived",
                })
            except Exception as error:
                return self._reply_projection_error(
                    error, control_card, "archived",
                )
        except Exception as e:
            return self._reply(500, {"error": str(e)})

    def _handle_complete_card(self, body: dict):
        """Legacy client alias for Archive; the current UI no longer exposes Complete."""
        iid = (body.get("id") or "").strip()
        if not iid:
            return self._reply(400, {"error": "id required"})
        try:
            control_card = self._control_work_state(
                iid, "completed", **self._lifecycle_args(body, "complete"),
            )
        except _LifecycleCommandError as error:
            return self._reply_lifecycle_error(error)
        if control_card:
            stopped, identities = self._close_card_terminals(control_card["id"])
            if not stopped:
                return self._reply_runtime_convergence_error(
                    control_card, "completed", identities,
                )
        return self._reply(200, {
            "ok": True,
            "card_id": (control_card or {}).get("id") or iid,
            "work_state": "archived",
            "runtime_policy": "hibernated",
        })

    def _handle_acknowledge_result(self, body: dict):
        """Mark the current rendered Turn result as viewed.

        This is deliberately narrower than opening/focusing a Card.  The
        client must echo the exact ``activity_turn_id`` projected by /api/data
        only after an Agent result is actually visible.
        """
        iid = str(body.get("card_id") or body.get("id") or "").strip()
        turn_id = str(body.get("turn_id") or "").strip()
        if not iid or not turn_id:
            return self._reply(400, {
                "error": "card_id and turn_id required",
                "committed": False,
            })
        revision = body.get("expected_revision")
        if revision in ("", None):
            revision = None
        else:
            try:
                revision = int(revision)
            except (TypeError, ValueError):
                return self._reply(400, {
                    "error": "invalid_revision",
                    "detail": "expected_revision must be an integer",
                    "committed": False,
                })
        try:
            lifecycle_args = self._lifecycle_args(body, "acknowledge-result")
            control_card = self._control_activity(
                iid, "TurnAcknowledged",
                turn_id=turn_id,
                expected_revision=revision,
                **lifecycle_args,
            )
        except _LifecycleCommandError as error:
            return self._reply_lifecycle_error(error)
        return self._reply(200, {
            "ok": True,
            "card_id": control_card["id"],
            "work_state": control_card["work_state"],
            "agent_activity": control_card["agent_activity"],
            "activity_reason": control_card["activity_reason"],
            "activity_turn_id": control_card["activity_turn_id"],
            "card_revision": control_card["revision"],
        })

    def _handle_continue_card(self, body: dict):
        """Explicitly reactivate a parked/completed Card before terminal open."""
        iid = (body.get("id") or "").strip()
        if not iid:
            return self._reply(400, {"error": "id required"})
        store = _control_store()
        try:
            resolved = store.resolve_card_id(iid) if store is not None else None
            card = store.card(resolved) if (store is not None and resolved) else None
        except Exception as error:
            if _control_authoritative() or _control_required():
                return self._reply(503, {
                    "error": "control_plane_unavailable",
                    "detail": str(error),
                })
            resolved = None
            card = None
        if card and card.get("work_state") == "archived":
            return self._reply(409, {
                "error": "restore_required",
                "hint": "归档卡片需先恢复到看板。",
                "card_id": card["id"],
            })
        try:
            control_card = self._control_work_state(
                iid, "active", close_workbench=False,
                **self._lifecycle_args(body, "continue"),
            )
        except _LifecycleCommandError as error:
            return self._reply_lifecycle_error(error)
        # Parked JSON is a compatibility projection. Clear it after the
        # authoritative active policy commits so assembler refresh cannot put
        # the card back into the parked band.
        try:
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            with _cache_lock("overrides"):
                doc = _load_parked()
                doc["parked"] = [
                    entry for entry in (doc.get("parked") or [])
                    if not isinstance(entry, dict) or entry.get("id") != iid
                ]
                doc["version"] = 1
                doc["updated_at"] = now
                _atomic_write_json(PARKED_JSON, doc)
        except Exception as error:
            return self._reply_projection_error(error, control_card, "active")
        return self._reply(200, {
            "ok": True,
            "card_id": (control_card or {}).get("id") or iid,
            "work_state": "active",
            "runtime_policy": "active",
        })

    def _handle_term_theme(self, body: dict):
        """切终端主题 → 设成全局默认(持久化)。body {"key": "dracula", "theme": {palette}}。
        serve 起 ttyd 首帧就用它,重连/新起都遵循,不再乱换(用户 2026-07-14)。"""
        theme = body.get("theme")
        if not isinstance(theme, dict):
            return self._reply(400, {"error": "bad theme"})
        _set_term_theme_config(body.get("key") or "", theme)
        return self._reply(200, {"ok": True})

    def _handle_unarchive(self, body: dict):
        """恢复 (用户 2026-06-29): bring a previously-archived card back to the
        board. Deletes its archive tombstone (cache/archive/<ws>/<id>.json) so the
        next pipeline run keeps it, AND re-inserts the stored card into
        dashboard.json so it reappears immediately (status=done → 完成 band,
        openable). The session still exists, so a later assemble refreshes it."""
        iid = (body.get("id") or "").strip()
        if not iid:
            return self._reply(400, {"error": "id required"})
        try:
            rec = None
            archive_path = None
            with _cache_lock("overrides"):
                if ARCHIVE_DIR.is_dir():
                    for ws_dir in ARCHIVE_DIR.iterdir():
                        f = ws_dir / f"{iid}.json"
                        if f.is_file():
                            try:
                                rec = json.loads(f.read_text())
                            except Exception:
                                rec = {}
                            archive_path = f
                            break
            if rec is None:
                store = _control_store()
                resolved = store.resolve_card_id(iid) if store is not None else None
                card = store.card(resolved) if (store is not None and resolved) else None
                if card and card.get("work_state") == "active":
                    return self._reply(200, {
                        "ok": True, "already_restored": True,
                        "card_id": card["id"], "work_state": "active",
                    })
                if card and card.get("work_state") == "archived":
                    # DD-059 SQLite-native archive has no compatibility JSON
                    # payload.  The durable Card is sufficient to restore;
                    # legacy archive files are projection input, never an
                    # authority or a prerequisite for this transition.
                    try:
                        restored = self._control_work_state(
                            card["id"], "active", close_workbench=False,
                            **self._lifecycle_args(body, "restore"),
                        )
                    except _LifecycleCommandError as error:
                        return self._reply_lifecycle_error(error)
                    return self._reply(200, {
                        "ok": True,
                        "card_id": (restored or {}).get("id") or card["id"],
                        "work_state": "active",
                    })
                return self._reply(404, {"error": "not archived", "id": iid})
            try:
                control_card = self._control_work_state(
                    iid, "active", close_workbench=False,
                    **self._lifecycle_args(body, "restore"),
                )
            except _LifecycleCommandError as error:
                return self._reply_lifecycle_error(error)
            init = rec.get("initiative") or {}
            ws_name = rec.get("from_workspace") or "unknown"
            try:
                if init.get("id"):
                    try:
                        d = json.loads(DASHBOARD_JSON.read_text())
                    except Exception:
                        d = {"workspaces": []}
                    present = any(i.get("id") == iid
                                  for w in d.get("workspaces", [])
                                  for i in (w.get("initiatives") or []))
                    if not present:
                        tgt = next((w for w in d.get("workspaces", [])
                                    if w.get("name") == ws_name), None)
                        if tgt is None:
                            tgt = {"name": ws_name, "initiatives": []}
                            d.setdefault("workspaces", []).append(tgt)
                        tgt.setdefault("initiatives", []).append(init)
                        sys.path.insert(0, str(REPO_ROOT / "bin"))
                        import classify
                        classify.atomic_write_json(DASHBOARD_JSON, d)
                        threading.Thread(target=regenerate_html, daemon=True).start()
                # Remove the compatibility archive marker last. If any earlier
                # projection fails, the retained payload makes restore retryable.
                if archive_path is not None:
                    with _cache_lock("overrides"):
                        archive_path.unlink(missing_ok=True)
                return self._reply(200, {
                    "ok": True,
                    "card_id": (control_card or {}).get("id") or iid,
                    "work_state": "active",
                })
            except Exception as error:
                return self._reply_projection_error(
                    error, control_card, "active",
                )
        except Exception as e:
            return self._reply(500, {"error": str(e)})

    # ---- Save overrides directly to cache/ --------------------------------

    def _handle_save(self, body: dict):
        """
        Body shape:
          {
            task_toggles: [{init_id, task_title, status, at}],   # DD-011
            deleted_tasks: [{init_id, task_title, at}],
            hidden_artifacts: [...],
            anchor_overrides: [...]
          }

        Card delete/archive are deliberately rejected here. They are commands
        with their own SQLite-first endpoints, never fields in a batch override.
        `status` is the new tri-state field (`pending|done|cancelled`).
        Pre-DD-011 clients may still send `done: bool`; classify.py's
        apply_user_overrides_inplace coerces both shapes.
        """
        try:
            lifecycle_fields = [
                key for key in ("deleted", "archived", "archived_data")
                if body.get(key)
            ]
            if lifecycle_fields:
                return self._reply(409, {
                    "error": "lifecycle_batch_write_forbidden",
                    "fields": lifecycle_fields,
                    "hint": "use /api/delete, /api/archive or /api/unarchive",
                })
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            CACHE_DIR.mkdir(parents=True, exist_ok=True)

            with _cache_lock("overrides"):
                # 1) user_overrides.json — task_toggles + deleted_tasks are
                # consumed by classify (cleared after applying). hidden_artifacts
                # is a persistent suppression list: it stays in the file across
                # classify runs so a user-deleted MR / PR / etc. never reappears
                # even when Layer 1 keeps re-emitting it from session frontmatter.
                # DD-037: anchor_overrides is a persistent list this endpoint
                # doesn't manage — carry the existing one forward (the client
                # may send it, else preserve what's on disk) so a task-toggle
                # save never wipes the user's 主标题 overrides.
                existing = _read_overrides_file()
                anchors = (body.get("anchor_overrides")
                           if "anchor_overrides" in body
                           else existing.get("anchor_overrides")) or []
                ov = {
                    "version": 1,
                    "task_toggles": body.get("task_toggles") or [],
                    "deleted_tasks": body.get("deleted_tasks") or [],
                    "hidden_artifacts": body.get("hidden_artifacts") or [],
                    "anchor_overrides": anchors,
                    "updated_at": now,
                }
                OVERRIDES_JSON.write_text(json.dumps(ov, indent=2, ensure_ascii=False))

            # Regenerate HTML so a reload reflects the save (dashboard.json is
            # untouched until next refresh; the HTML uses overrides to compute
            # the effective view at runtime, so this regen mainly ensures any
            # nav/initial state is fresh).
            threading.Thread(target=regenerate_html, daemon=True).start()
            return self._reply(200, {"ok": True})
        except Exception as e:
            return self._reply(500, {"error": str(e)})

    def _handle_set_anchor(self, body: dict):
        """DD-037: set a card's 主标题 (↻ 刷新主标题) so AI never auto-renames it.
        Body {id, anchor}. Read-modify-write the persistent anchor_overrides list
        (replace any entry with the same id). Takes effect instantly via the
        /api/data overlay and permanently on the next assemble. An empty anchor
        clears the override → the 主标题 falls back to the AI auto value."""
        iid = (body.get("id") or "").strip()
        anchor = (body.get("anchor") or "").strip()
        if not iid:
            return self._reply(400, {"error": "id required"})
        try:
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            with _cache_lock("overrides"):
                ov = _read_overrides_file()
                rest = [a for a in (ov.get("anchor_overrides") or [])
                        if a.get("id") != iid]
                if anchor:                       # empty = clear → back to AI auto
                    rest.append({"id": iid, "anchor": anchor[:60], "set_at": now})
                ov["anchor_overrides"] = rest
                ov["updated_at"] = now
                OVERRIDES_JSON.write_text(
                    json.dumps(ov, indent=2, ensure_ascii=False))
            threading.Thread(target=regenerate_html, daemon=True).start()
            return self._reply(200, {"ok": True, "anchor": anchor[:60]})
        except Exception as e:
            return self._reply(500, {"error": str(e)})

    def _handle_refresh(self, body: dict):
        """Kick off the AI pipeline in the background. Non-blocking.
        Sweeps any dirty sessions through Layer 1 and forces Layer 2 to
        run — manual-refresh semantics: the user clicked the button, they
        want a fresh classification."""
        if body.get("scope") == "work_map":
            if _WORK_MAP is None or not _WORK_MAP.enabled:
                return self._reply(503, {"error": "work map AI unavailable"})
            try:
                mindmap, workbench = _load_work_map_facts()
                regroup_project_key = str(
                    body.get("regroup_project_key") or "").strip()
                request_id = "workline-regroup::" + str(uuid.uuid4())
                on_commit = (
                    (lambda snapshot: _finish_project_regroup(
                        regroup_project_key, request_id, snapshot))
                    if regroup_project_key else None
                )
                scheduled = _WORK_MAP.refresh(
                    mindmap,
                    workbench=workbench,
                    latest_source=_latest_work_map_source,
                    rebuild_project_keys=(
                        {regroup_project_key} if regroup_project_key else None),
                    on_commit=on_commit,
                )
                if regroup_project_key and not scheduled:
                    return self._reply(409, {
                        "error": "全局 AI 正在梳理，请完成后再重新分组",
                    })
                return self._reply(202, {
                    "ok": True, "scheduled": scheduled,
                    "rebuild_project_keys": (
                        [regroup_project_key] if regroup_project_key else []),
                    "note": ("work map started in background" if scheduled
                             else "work map already running"),
                })
            except ValueError as e:
                return self._reply(409, {"error": str(e)})
            except Exception as e:
                return self._reply(500, {"error": str(e)})
        if not PIPELINE_RUN.exists():
            return self._reply(503, {"error": "pipeline-run.sh missing"})
        argv = ["bash", str(PIPELINE_RUN), "--all-dirty", "--force-classify"]
        try:
            subprocess.Popen(
                argv, env=os.environ.copy(),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return self._reply(202, {"ok": True,
                                     "note": "pipeline started in background"})
        except Exception as e:
            return self._reply(500, {"error": str(e)})

    def _handle_extend(self, body: dict):
        """Empty-state 'look back further': summarize a wider but still bounded
        window so a user whose recent work predates the first-sync window can
        still get cards — the bounded replacement for the old unbounded
        `--backfill`. Reuses the first-sync machinery (progress + cost hint)."""
        try:
            days = int(body.get("days") or 30)
        except (TypeError, ValueError):
            days = 30
        days = max(1, min(days, 90))
        if not _start_window_sync(days * 24):
            return self._reply(503, {"error": "could not start sync"})
        return self._reply(202, {"ok": True, "days": days})

    def _handle_consolidate(self, body: dict):
        """One-shot AI dedup for a single initiative's pending tasks
        (DD-012 tail).

        Body: {"init_id": "..."}
        Returns: {"ok": true, "groups": [{"keep": "...", "cancel": [{"title": ..., "reason": ...}]}]}

        Synchronous: blocks the request until Haiku replies (~5-15 s).
        Does NOT mutate state — the response is a *plan*; the frontend
        previews it and the user has to confirm. Confirmation flows
        through the existing task_toggles override path (set status to
        cancelled with evidence), so DD-011's user-only-deletion stays
        intact."""
        init_id = (body.get("init_id") or "").strip()
        if not init_id:
            return self._reply(400, {"error": "init_id required"})

        # Gather pending tasks for this init (dedup'd, capped — same
        # logic Layer 1 uses in summarize.load_prior_tasks_for_sid).
        if not DASHBOARD_JSON.exists():
            return self._reply(404, {"error": "dashboard.json missing — run refresh first"})
        try:
            d = json.loads(DASHBOARD_JSON.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            return self._reply(500, {"error": f"dashboard.json unreadable: {e}"})

        titles: list[str] = []
        init_name: str | None = None
        for ws in (d.get("workspaces") or []):
            for init in (ws.get("initiatives") or []):
                if init.get("id") != init_id:
                    continue
                init_name = init.get("name") or init_id
                seen: set[str] = set()
                for t in (init.get("tasks") or []):
                    title = (t.get("title") or "").strip()
                    if not title or title in seen:
                        continue
                    if t.get("status") != "pending":
                        continue
                    seen.add(title)
                    titles.append(title)
        if init_name is None:
            return self._reply(404, {"error": f"initiative not found: {init_id}"})
        if len(titles) < 4:
            return self._reply(200, {"ok": True, "groups": [],
                                     "note": "fewer than 4 pending tasks — nothing to consolidate"})

        # Build the prompt: instructions + the task list as a tiny
        # YAML block.
        prompt_file = REPO_ROOT / "prompts" / "consolidate-tasks.md"
        if not prompt_file.exists():
            return self._reply(500, {"error": "consolidate-tasks.md prompt missing"})
        instructions = prompt_file.read_text(encoding="utf-8")
        yaml_block_lines = ["tasks:"]
        for title in titles:
            safe = title.replace('"', '\\"')
            yaml_block_lines.append(f'  - "{safe}"')
        prompt = "\n".join([
            instructions,
            "",
            f"<initiative id=\"{init_id}\" name=\"{init_name}\">",
            f"<tasks count=\"{len(titles)}\">",
            "\n".join(yaml_block_lines),
            "</tasks>",
            "</initiative>",
        ])

        # Use the configured background Agent, like the rest of the derived AI.
        timeout = 240
        _env, raw, rc, _duration = _agent.run_worker(
            _background_worker(), prompt, timeout=timeout, budget="0.20")
        if rc == 124:
            return self._reply(504, {"error": "consolidate AI call timed out"})
        if rc != 0:
            return self._reply(502, {"error": "AI call non-zero exit",
                                     "stderr": (raw or "")[:500]})

        try:
            raw = (raw or "").strip()
            # Tolerate AI wrapping the JSON in a code fence.
            m = re.search(r"\{[\s\S]*\}", raw)
            if not m:
                raise ValueError("no JSON object in response")
            plan = json.loads(m.group(0))
        except Exception as e:
            return self._reply(502, {"error": f"could not parse AI output: {e}",
                                     "raw": raw[:800]})

        # Sanitize: every keep + cancel.title MUST appear in the input
        # titles list (the prompt insists on byte-for-byte reuse, but
        # if Haiku misbehaves we don't want to ship fake titles to the
        # client — they would silently no-op against task_toggles since
        # no matching task exists).
        title_set = set(titles)
        groups_out = []
        for g in (plan.get("groups") or []):
            keep = (g.get("keep") or "").strip()
            if keep not in title_set:
                continue
            cancels = []
            for c in (g.get("cancel") or []):
                t = (c.get("title") or "").strip()
                if t and t != keep and t in title_set:
                    cancels.append({"title": t,
                                    "reason": (c.get("reason") or "").strip()[:120]})
            if cancels:
                groups_out.append({"keep": keep, "cancel": cancels})

        return self._reply(200, {"ok": True, "groups": groups_out,
                                 "total_pending": len(titles)})

    def _handle_update(self, body: dict):
        """Dashboard 'Update now' button. Runs git pull --ff-only and
        returns the result. The client then prompts the user to
        restart `stray --serve` to load the new code (we can't hot-
        reload Python modules cleanly, and serve.py itself may have
        changed). Throttled implicitly by `_updates.is_dirty()`."""
        try:
            import _updates
            result = _updates.pull_latest()
            return self._reply(200 if result.get("ok") else 409, result)
        except Exception as e:
            return self._reply(500, {"ok": False, "error": str(e)})


def _load_work_map_facts() -> tuple[dict, dict]:
    """Read the same bounded Card facts for automatic and explicit runs."""
    mindmap = None
    try:
        mindmap = json.loads(DASHBOARD_JSON.read_text())
    except Exception:
        pass
    mindmap = _canonical_card_mindmap(mindmap)
    _freshen_progress_from_summaries(mindmap)
    # These attach cached evidence only.  They never call a provider, mutate a
    # Card or turn a read loop into a resource command owner.
    _attach_resource_urls(mindmap)
    _attach_resource_identity(mindmap)
    _attach_resource_status(mindmap)
    store = _control_store()
    return mindmap, (store.workbench() if store is not None else {})


def _finish_project_regroup(project_key: str, request_id: str,
                            _snapshot: dict) -> None:
    """Reveal one successful fresh AI grouping through the command stream.

    The old durable layout remains visible while the worker runs. Only after a
    complete snapshot has committed do we remove this project's override, so a
    failed/stale AI run never destroys the user's current organization.
    """
    store = _control_store()
    if store is None:
        raise RuntimeError("control plane unavailable")
    for _attempt in range(3):
        current = store.workline_layout()
        try:
            store.apply_workline_layout_intent(
                {"action": "reset_project", "project_key": project_key},
                expected_revision=current.get("revision"),
                event_id=f"{request_id}::commit",
            )
            return
        except _control_plane.StaleRevisionError:
            continue
    raise RuntimeError(f"project regroup stayed stale for {project_key}")


def _finish_workline_name(task: dict, title: str | None,
                          error: str | None) -> None:
    """Commit one exact async naming result if it still owns the group.

    A manual rename removes the token, so a late worker can never overwrite
    the user's newer decision. Revision races retry from the current SQLite
    projection instead of using an in-memory layout snapshot.
    """
    store = _control_store()
    if store is None:
        return
    token = str(task.get("token") or "")
    project_key = str(task.get("project_key") or "")
    group_id = str(task.get("group_id") or "")
    if not token or not project_key or not group_id:
        return
    for _attempt in range(3):
        current = store.workline_layout()
        project = ((current.get("structure") or {}).get("projects") or {}).get(
            project_key, {})
        group = next((item for item in project.get("groups") or []
                      if str(item.get("id") or "") == group_id), None)
        if (group is None or group.get("naming_state") != "pending"
                or str(group.get("naming_token") or "") != token):
            return
        action = "complete_group_naming" if title else "fail_group_naming"
        intent = {
            "action": action,
            "project_key": project_key,
            "group_id": group_id,
            "naming_token": token,
        }
        if title:
            intent["title"] = title
        try:
            store.apply_workline_layout_intent(
                intent,
                expected_revision=current.get("revision"),
                event_id=f"{token}::{action}",
            )
            return
        except _control_plane.StaleRevisionError:
            continue
        except (KeyError, ValueError) as exc:
            print(f"[serve] work-line name result rejected: {exc}", file=sys.stderr)
            return
        except Exception as exc:
            print(f"[serve] work-line name commit failed: {exc}", file=sys.stderr)
            return
    print(
        f"[serve] work-line name commit stayed stale for {group_id}: "
        f"{error or 'worker completed'}",
        file=sys.stderr,
    )


def _schedule_workline_name(state: dict) -> bool:
    """Queue the bounded name-only worker for a just-created group."""
    if _WORKLINE_NAMER is None or not _WORKLINE_NAMER.enabled:
        return False
    group_id = str(state.get("created_group_id") or "")
    token = str(state.get("naming_token") or "")
    if not group_id or not token:
        return False
    structure = state.get("structure") or {}
    for project_key, project in (structure.get("projects") or {}).items():
        group = next((item for item in project.get("groups") or []
                      if str(item.get("id") or "") == group_id), None)
        if group is None:
            continue
        mindmap, _workbench = _load_work_map_facts()
        families = _workline_naming.collect_family_facts(
            mindmap, str(project_key), list(group.get("family_ids") or []))
        return _WORKLINE_NAMER.schedule(
            token=token,
            project_key=str(project_key),
            group_id=group_id,
            families=families,
            callback=_finish_workline_name,
        )
    return False


def _resume_pending_workline_names() -> int:
    """Requeue durable pending names after an ordinary serve restart."""
    if _WORKLINE_NAMER is None or not _WORKLINE_NAMER.enabled:
        return 0
    store = _control_store()
    if store is None:
        return 0
    current = store.workline_layout()
    resumed = 0
    for project in ((current.get("structure") or {}).get("projects") or {}).values():
        for group in project.get("groups") or []:
            if (group.get("naming_state") != "pending"
                    or not group.get("naming_token")):
                continue
            state = dict(current)
            state["created_group_id"] = group.get("id")
            state["naming_token"] = group.get("naming_token")
            resumed += int(_schedule_workline_name(state))
    return resumed


def _latest_work_map_source() -> dict:
    mindmap, workbench = _load_work_map_facts()
    return _work_map.build_input(
        mindmap,
        workbench=workbench,
        previous=_WORK_MAP.load() if _WORK_MAP is not None else None,
    )


def _work_map_auto_loop(stop_event: threading.Event) -> None:
    """Refresh once per quiet five-minute bucket while Card facts are moving."""
    if _WORK_MAP is None or not _WORK_MAP.enabled:
        return
    gate = _work_map.AutoRefreshGate(
        cooldown_seconds=_WORK_MAP_AUTO_INTERVAL_SECS,
        activity_grace_seconds=(
            _WORK_MAP_AUTO_INTERVAL_SECS + 2 * _WORK_MAP_AUTO_POLL_SECS),
    )
    while not stop_event.wait(_WORK_MAP_AUTO_POLL_SECS):
        try:
            mindmap, workbench = _load_work_map_facts()
            previous = _WORK_MAP.load()
            source = _work_map.build_input(
                mindmap,
                workbench=workbench,
                previous=previous,
            )
            due = gate.due(source, previous)
            _WORK_MAP.update_schedule(gate.schedule_status(source, previous))
            if not due:
                continue
            scheduled = _WORK_MAP.refresh(
                mindmap,
                workbench=workbench,
                latest_source=_latest_work_map_source,
            )
            if scheduled:
                gate.mark_scheduled()
                _WORK_MAP.update_schedule(gate.schedule_status(source, previous))
                print("[serve] work map: Card activity coalesced into automatic refresh",
                      file=sys.stderr)
        except ValueError:
            # No active family yet is an ordinary empty state.
            continue
        except Exception as error:
            print(f"[serve] work map auto refresh skipped: {error}", file=sys.stderr)


def _collect_delivery_map_family(requested: str):
    """Thin serve adapter: resolve a Card family, then collect Reader facts."""
    store = _control_store()
    if store is None:
        raise RuntimeError("control plane unavailable")
    card_id = store.resolve_card_id(requested)
    if not card_id:
        raise KeyError("card not found")
    states = store.cards()
    resolved = _delivery_map_pipeline.family_for_card(states, card_id)
    if not resolved:
        raise KeyError("card not found")
    root_state, family_states = resolved
    handler = object.__new__(Handler)
    cards = []
    resources_by_card = {}
    for state in family_states:
        projection = Handler._reader_card(handler, str(state["id"]))
        if not projection:
            continue
        projection.update({
            "parent_id": state.get("parent_id"),
            "generation": state.get("generation"),
            "cwd": state.get("cwd") or projection.get("cwd"),
            "worktree": state.get("worktree") or projection.get("worktree"),
            "current_session_id": state.get("current_session_id"),
        })
        collected = Handler._collect_reader_resources(handler, projection)
        if collected is None:
            raise RuntimeError("control plane unavailable")
        cards.append(projection)
        resources_by_card[projection["id"]] = collected.get("resources") or []
    if not cards:
        raise KeyError("card projections unavailable")
    root = next(
        (card for card in cards if card.get("id") == root_state.get("id")),
        cards[0],
    )
    return store, root_state, root, cards, resources_by_card


def _delivery_map_pipeline_loop(stop_event: threading.Event) -> None:
    """Observe cheap summary signals; collect facts only when one family is due."""
    if (_DELIVERY_MAP is None or not _DELIVERY_MAP.enabled
            or _DELIVERY_MAP_COORDINATOR is None):
        return
    while not stop_event.wait(15):
        try:
            store = _control_store()
            if store is None:
                continue
            states = store.cards()
            try:
                dashboard = _canonical_card_mindmap(json.loads(DASHBOARD_JSON.read_text()))
            except Exception:
                dashboard = {}
            derived = {
                str(card.get("id") or ""): card
                for ws in dashboard.get("workspaces", []) or []
                for card in ws.get("initiatives", []) or []
            }
            active_roots = {}
            for state in states:
                if str(state.get("work_state") or "active") != "active":
                    continue
                resolved = _delivery_map_pipeline.family_for_card(
                    states, str(state.get("id") or ""))
                if not resolved:
                    continue
                root_state, family_states = resolved
                if str(root_state.get("work_state") or "active") != "active":
                    continue
                active_roots[str(root_state["id"])] = family_states
            _DELIVERY_MAP_COORDINATOR.forget_inactive(set(active_roots))
            for root_id, family_states in active_roots.items():
                observed = []
                for state in family_states:
                    card_id = str(state.get("id") or "")
                    observed.append({**state, **(derived.get(card_id) or {}), "id": card_id})
                _DELIVERY_MAP_COORDINATOR.observe(root_id, observed)
                decision = _DELIVERY_MAP_COORDINATOR.due(root_id)
                if not decision:
                    continue
                current_store, root_state, root, cards, resources = (
                    _collect_delivery_map_family(root_id))
                overrides = current_store.resource_overrides(str(root_state["id"]))
                scheduled = _DELIVERY_MAP.refresh(
                    root, cards, resources,
                    resource_overrides=overrides,
                    dependency_overrides=current_store.resource_dependency_overrides(
                        root_id),
                )
                # A pending/backed-off Builder keeps the coalesced signal.  A
                # scheduled run or an empty candidate set consumes it once.
                if scheduled is not False:
                    _DELIVERY_MAP_COORDINATOR.mark_dispatched(root_id)
        except Exception as error:
            print(f"[delivery-map-pipeline] {str(error)[:240]}", file=sys.stderr)


def _dashboard_empty() -> bool:
    try:
        data = json.loads(DASHBOARD_JSON.read_text(encoding="utf-8"))
        return sum(len(w.get("initiatives") or [])
                   for w in (data.get("workspaces") or [])) == 0
    except Exception:
        return True


def _wait_for_first_sync_assembly(timeout: float = 10.0) -> bool:
    """Wait for a coalesced Layer-2 owner that outlived our pipeline process.

    `layer2-trigger.sh` deliberately returns success after marking pending when
    another owner holds the lock. The current owner then writes dashboard.json
    and releases the lock. Treating the trigger's early return as an empty
    result makes first-use status race with the card that is about to land.
    """
    lock = CACHE_DIR / ".locks" / "layer2.lock.d"
    pending = CACHE_DIR / ".locks" / "layer2.pending"
    deadline = time.monotonic() + timeout
    while True:
        if not _dashboard_empty():
            return True
        if not lock.exists() and not pending.exists():
            return False
        if time.monotonic() >= deadline:
            return False
        threading.Event().wait(0.1)


def _first_sync_pipeline_failed(returncode: int, log_text: str) -> bool:
    """Recognize per-session failures that pipeline-run reports but tolerates."""
    return returncode != 0 or bool(re.search(
        r"AI call failed|summarize \S+ returned rc=[14]|jsonl not found",
        log_text,
    ))


def _ui_en() -> bool:
    """True when the UI language is English (config.lang). Used to localize the
    few server-generated strings the cockpit shows (sync status, archive labels)."""
    try:
        return (json.load(open(CACHE_DIR / "config.json")).get("lang") or "").lower()[:2] == "en"
    except Exception:
        return False


def _write_sync_status(state: str, reason: str = "", log_tail: str = "", **extra) -> None:
    try:
        d = {"state": state, "reason": reason, "log_tail": log_tail,
             "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        d.update({k: v for k, v in extra.items() if v is not None})
        SYNC_STATUS_JSON.write_text(json.dumps(d, ensure_ascii=False))
    except Exception:
        pass


def _read_sync_status() -> dict:
    try:
        return json.loads(SYNC_STATUS_JSON.read_text())
    except Exception:
        return {}


FIRST_SYNC_HOURS = int(os.environ.get("STRAY_FIRST_SYNC_HOURS") or 240)  # 10 days
FIRST_SYNC_MAX = int(os.environ.get("STRAY_FIRST_SYNC_MAX") or 20)       # newest-N cap
FIRST_SYNC_MIN_TURNS = int(os.environ.get("STRAY_FIRST_SYNC_MIN_TURNS") or 1)
_FIRST_SYNC_RUN_LOCK = threading.Lock()
_FIRST_SYNC_RUN_ACTIVE = False


def _auth_mode() -> str:
    """Best-effort guess at how `claude` bills, to tailor the cost hint:
    'api' (ANTHROPIC_API_KEY set → token/$ billing), 'subscription' (OAuth
    login → Pro/Max quota), or 'unknown'. Heuristic, not authoritative."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "api"
    try:
        if json.load(open(Path.home() / ".claude.json")).get("oauthAccount"):
            return "subscription"
    except Exception:
        pass
    return "unknown"


def _session_title(d: dict, sid: str) -> str:
    # Prefer the AI summary (reads like "what this session is about") over the
    # raw first user prompt (often a shell command or slash-command wrapper).
    t = str(d.get("last_assistant_summary") or "")
    if not t:
        prompts = d.get("recent_user_prompts") or []
        t = str((prompts[0] if prompts else "") or "")
    t = re.sub(r"<[^>]+>", " ", t)               # strip any xml-ish tags
    t = " ".join(t.split())
    return t[:80] or sid[:8]


def _dirty_hot_sessions(window_hours: int, cap: int = FIRST_SYNC_MAX,
                        min_turns: int = FIRST_SYNC_MIN_TURNS) -> list:
    """Sessions first-sync WOULD summarize: extracted but not yet summarized
    (or stale), non-automation, ≥1 user message, last active within the
    window. Returns Agent-labelled candidates newest-first, capped to `cap`.
    Needs extract.py to have populated cache/sessions/ first."""
    out = []
    cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    enrolled = _control_plane.managed_session_card_map(CACHE_DIR)
    for p in (CACHE_DIR / "sessions").glob("*.json"):
        if p.stem not in enrolled:
            continue
        try:
            d = json.loads(p.read_text())
        except Exception:
            continue
        if (d.get("is_automation")
                or (d.get("user_message_count", 0) or 0) < min_turns):
            continue
        sm = CACHE_DIR / "summaries" / f"{p.stem}.md"
        if sm.exists() and p.stat().st_mtime <= sm.stat().st_mtime:
            continue  # already summarized and not stale
        la = d.get("last_activity_at") or ""
        try:
            if datetime.fromisoformat(la.replace("Z", "+00:00")) < cutoff:
                continue
        except ValueError:
            continue
        agent = str(d.get("agent") or "claude")
        label = "Codex" if agent == "codex" else "Claude Code"
        title = _session_title(d, p.stem)
        out.append({
            "sid": p.stem,
            "title": title,
            "label": label + " · " + title,
            "agent": agent,
            "la": la,
        })
    out.sort(key=lambda x: x["la"], reverse=True)
    # newest-first cap — keeps the most recently-active sessions and matches the
    # MAX_BATCH_REFRESH we hand the pipeline, so total/list == what's summarized.
    return [
        {"sid": x["sid"], "title": x["title"], "label": x["label"],
         "agent": x["agent"]}
        for x in out[:cap]
    ]


def _has_recent_summarized(window_hours: int,
                           min_turns: int = FIRST_SYNC_MIN_TURNS) -> bool:
    """Whether a partial prior bootstrap already has an assemblable summary.

    A first launch can be interrupted after Layer 1 wrote the summary but before
    Layer 2 wrote dashboard.json. Such a session is no longer dirty, so treating
    an empty dirty queue as "no recent sessions" strands the install forever.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    enrolled = _control_plane.managed_session_card_map(CACHE_DIR)
    for p in (CACHE_DIR / "sessions").glob("*.json"):
        if p.stem not in enrolled:
            continue
        try:
            d = json.loads(p.read_text())
        except Exception:
            continue
        if (d.get("is_automation")
                or (d.get("user_message_count", 0) or 0) < min_turns
                or not (CACHE_DIR / "summaries" / f"{p.stem}.md").exists()):
            continue
        try:
            if datetime.fromisoformat(
                    str(d.get("last_activity_at") or "").replace("Z", "+00:00")
            ) >= cutoff:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _has_older_dirty(beyond_hours: int) -> bool:
    """Any never-carded session whose last activity is OLDER than the window —
    i.e. work the empty-state 'look back further' button could still pull in."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=beyond_hours)
    enrolled = _control_plane.managed_session_card_map(CACHE_DIR)
    for p in (CACHE_DIR / "sessions").glob("*.json"):
        if p.stem not in enrolled:
            continue
        try:
            d = json.loads(p.read_text())
        except Exception:
            continue
        if d.get("is_automation") or (d.get("user_message_count", 0) or 0) < 1:
            continue
        if (CACHE_DIR / "summaries" / f"{p.stem}.md").exists():
            continue
        la = d.get("last_activity_at") or ""
        try:
            if datetime.fromisoformat(la.replace("Z", "+00:00")) < cutoff:
                return True
        except ValueError:
            continue
    return False


def _update_progress_from_log(total: int, title_by_sid: dict, mode: str,
                              window_days: int) -> None:
    """Parse the pipeline log the runner streams and republish live progress."""
    try:
        txt = SYNC_LOG.read_text(errors="replace")
    except Exception:
        return
    hits = re.findall(r"Layer 1 \[(\d+)/(\d+)\]: (\S+)", txt)
    if not hits:
        return
    k, m, sid = hits[-1]
    _write_sync_status("running", "", total=int(m) or total,
                       done=max(0, int(k) - 1), current=title_by_sid.get(sid, ""),
                       mode=mode, window_days=window_days)


def _start_window_sync(window_hours: int) -> bool:
    """Shared first-run / look-further machinery. Extract (free) to learn what
    we'd summarize; if nothing in the window, write a calm 'empty' state (no
    spend); otherwise summarize with live progress. The window is bounded, so
    spend is bounded — no confirm gate. Returns True if a run actually started.
    The dashboard polls /api/data and shows progress from data["sync"]."""
    global _FIRST_SYNC_RUN_ACTIVE
    if not PIPELINE_RUN.exists():
        return False
    if _FIRST_SYNC_RUN_ACTIVE:
        return True
    if not _control_plane.managed_session_card_map(CACHE_DIR):
        _write_sync_status("empty", "在 Stray 中创建任务开始工作；外部会话不会自动收录。",
                           has_older=False)
        return False
    en = _ui_en()
    mode = _auth_mode()
    window_days = max(1, window_hours // 24)
    # The configured background Agent is the only AI precondition. Codex-only
    # machines must not be blocked merely because Claude Code is unavailable.
    worker = _background_worker()
    if not worker.available():
        _write_sync_status("failed",
            (f"{worker.cli} CLI not found — background analysis can't run. "
             "Install and sign in to the configured agent, then retry." if en else
             f"未找到 {worker.cli} CLI —— 后台分析无法进行。请安装并登录当前配置的 Agent，然后重试。"),
            mode=mode)
        print(f"[serve] sync: {worker.cli} CLI not found", file=sys.stderr)
        return False
    env = os.environ.copy()
    env["CLAUDE_WORKTREE_HOT_HOURS"] = str(window_hours)
    # Cap to the newest-N substantive sessions (bounded spend + a tighter, less
    # noisy first board); keep MIN_TURNS aligned with the mechanical card gate
    # so progress lists exactly the sessions that can produce cards.
    env["CLAUDE_WORKTREE_MAX_BATCH_REFRESH"] = str(FIRST_SYNC_MAX)
    env["CLAUDE_WORKTREE_MIN_TURNS"] = str(FIRST_SYNC_MIN_TURNS)
    with _FIRST_SYNC_RUN_LOCK:
        if _FIRST_SYNC_RUN_ACTIVE:
            return True
        _FIRST_SYNC_RUN_ACTIVE = True
    _write_sync_status("running",
        ("Checking your recent sessions…" if en else "正在检查你最近的会话…"),
        mode=mode, window_days=window_days)

    def _run_once():
        # Layer 0 (extract) first, so we can enumerate what we'll summarize and
        # show real titles + a real total. Cheap, no AI.
        try:
            subprocess.run(["python3", str(REPO_ROOT / "bin" / "extract.py")],
                           env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        sessions = _dirty_hot_sessions(
            window_hours, min_turns=FIRST_SYNC_MIN_TURNS,
        )
        has_summarized = _has_recent_summarized(
            window_hours, min_turns=FIRST_SYNC_MIN_TURNS,
        )
        if not sessions and not has_summarized:
            _write_sync_status("empty",
                ("No enrolled conversations to summarize. Create a task in Stray." if en else
                 "暂无受管会话需要整理，请在 Stray 中创建任务。"),
                has_older=_has_older_dirty(window_hours), mode=mode, window_days=window_days)
            return
        title_by_sid = {s["sid"]: s["label"] for s in sessions}
        _write_sync_status(
            "running",
            (("Preparing your recent cards…" if en else "正在整理你最近的卡片…")
             if not sessions else ""),
            total=len(sessions), done=0,
            sessions=[s["label"] for s in sessions][:60], current="",
            mode=mode, window_days=window_days,
        )
        log = open(SYNC_LOG, "w")
        try:
            p = subprocess.Popen(
                ["bash", str(PIPELINE_RUN), "--all-dirty", "--force-classify"],
                env=env, stdout=log, stderr=subprocess.STDOUT)
            while True:
                try:
                    rc = p.wait(timeout=1.0)
                    break
                except subprocess.TimeoutExpired:
                    _update_progress_from_log(len(sessions), title_by_sid, mode, window_days)
        except Exception as e:
            _write_sync_status("failed",
                (f"Background sync failed to start: {e}" if en else f"后台同步启动失败:{e}"), mode=mode)
            return
        finally:
            try:
                log.close()
            except Exception:
                pass
        if not _dashboard_empty() or (rc == 0 and _wait_for_first_sync_assembly()):
            _write_sync_status("ok")
            return
        log_text = ""
        tail = ""
        try:
            log_text = SYNC_LOG.read_text(errors="replace")
            tail = "\n".join(log_text.splitlines()[-12:])
        except Exception:
            pass
        if _first_sync_pipeline_failed(rc, log_text):
            _write_sync_status("failed",
                ("Background sync hit an error — check the log below and confirm "
                 "the Agent CLI shown there is signed in." if en else
                 "后台同步出错 —— 查看下方日志，并确认其中显示的 Agent CLI 已登录。"),
                tail, mode=mode)
            return
        _write_sync_status("empty",
            (f"No cards came out of the last {window_days} days." if en else
             f"近 {window_days} 天没有产出卡片。"),
            has_older=_has_older_dirty(window_hours), mode=mode, window_days=window_days)

    def _runner():
        global _FIRST_SYNC_RUN_ACTIVE
        try:
            _run_once()
        except Exception as error:
            _write_sync_status(
                "failed",
                (f"Background sync stopped unexpectedly: {error}" if en else
                 f"后台同步意外停止：{error}"),
                mode=mode,
                window_days=window_days,
            )
            print(f"[serve] sync runner failed: {error}", file=sys.stderr)
        finally:
            with _FIRST_SYNC_RUN_LOCK:
                _FIRST_SYNC_RUN_ACTIVE = False

    try:
        threading.Thread(target=_runner, daemon=True).start()
        print(f"[serve] kicked a {window_days}d window sync in background")
        return True
    except Exception as e:
        with _FIRST_SYNC_RUN_LOCK:
            _FIRST_SYNC_RUN_ACTIVE = False
        _write_sync_status("failed",
            (f"Background sync failed to start: {e}" if en else f"后台同步启动失败:{e}"), mode=mode)
        print(f"[serve] sync kick failed: {e}", file=sys.stderr)
        return False


def _maybe_kick_first_sync() -> bool:
    """First-run bootstrap: if the cache is empty, summarize the last
    FIRST_SYNC_HOURS (default 10 days) so the user sees their real recent
    work within a minute or two instead of a blank board. No-op once any
    card exists. Daily behavior is unchanged (the per-session Stop hook
    still drives a 48h window)."""
    if not _dashboard_empty():
        return False
    return _start_window_sync(FIRST_SYNC_HOURS)


def _check_updates_interactive() -> None:
    """Run on serve startup. If a new tagged release is available
    AND the user hasn't recently dismissed an update prompt AND stdin
    is a TTY, print version info and prompt y/N to upgrade. On 'y'
    runs git pull and continues serving the new code. On 'n' marks
    the prompt as dismissed for 24h. Silently skipped when offline,
    not-a-git-repo, or non-interactive."""
    try:
        import _updates
    except Exception:
        return
    # Throttle: respect 24h window AND the user's recent "no, thanks".
    if not _updates.should_check(force=False):
        return
    if _updates.user_dismissed_recently():
        return
    snap = _updates.check(force=False)
    if not snap.get("ok") or not snap.get("behind"):
        return
    local, remote = snap.get("local"), snap.get("remote")
    print(f"\n[stray] update available:  {local} → {remote}")
    changes = _updates.summarize_changes(local, "origin/main")
    if changes:
        for c in changes[:6]:
            print(f"        · {c}")
        if len(changes) > 6:
            print(f"        … +{len(changes) - 6} more")
    if not sys.stdin.isatty():
        print(f"[stray] non-interactive shell — keeping current version.")
        print(f"[stray] run `stray --update` later to install.\n")
        return
    try:
        answer = input(f"[stray] update now and continue? [Y/n] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return
    if answer in ("", "y", "yes"):
        result = _updates.pull_latest()
        if result.get("ok"):
            print(f"[stray] updated  {result['before']} → {result['after']}.")
            print("[stray] continuing with the new version (no restart needed "
                  "for static assets; if behavior looks stale, Ctrl-C and "
                  "re-run `stray --serve`).\n")
        else:
            print(f"[stray] update failed: {result.get('error')}")
            print("[stray] continuing with current version.\n")
    else:
        _updates.mark_user_dismissed()
        print("[stray] skipping update. Next prompt in 24h. "
              "Run `stray --update` to install on demand.\n")


_BOUND_PORT = None  # set once serve binds — the auto-land watcher POSTs to self here
_SERVE_OWNER_LEASE = None


def _diagnose_duplicate_ttyds() -> list[dict]:
    """Report duplicate route owners without issuing a destructive command.

    A process absent from the current in-memory snapshot may belong to an
    isolated instance or to a newer owner.  Only a command carrying the durable
    runtime revision may stop it; a periodic process scan has no such authority.
    """
    expected = {
        str(ent.get("route_key") or identity): {
            "identity": identity,
            "pid": int(ent["pid"]) if ent.get("pid") is not None else None,
            "port": int(ent["port"]) if ent.get("port") is not None else None,
        }
        for identity, ent in _TERMINALS.items()
    }
    conflicts = []
    for pid, (_ppid, argv) in _process_rows().items():
        process_identity = _ttyd_process_identity(argv)
        if process_identity is None:
            continue
        route, port = process_identity
        owner = expected.get(route)
        if owner is None or (owner["pid"], owner["port"]) == (pid, port):
            continue
        conflicts.append({
            "route_key": route,
            "observed_pid": pid,
            "observed_port": port,
            "expected_identity": owner["identity"],
            "expected_pid": owner["pid"],
            "expected_port": owner["port"],
        })
    if conflicts:
        print(
            "[serve] terminal diagnostic: "
            f"{len(conflicts)} duplicate ttyd route owner(s); no process killed",
            file=sys.stderr,
        )
    return conflicts


def _reap_retired_terminal_adapters() -> int:
    """Stop superseded ttyd instances using durable per-process authority.

    A process scan alone is never destructive authority: another isolated
    Stray instance may legitimately own the observed ttyd.  The v6 adapter
    ledger records this cache owner's exact route/port/PID before the current
    projection can replace it. Only those retiring rows are eligible here.
    """
    if not _owns_terminal_registry():
        return 0
    store = _control_store()
    if store is None:
        return 0
    store.retire_unclaimed_terminal_adapters()
    rows = _process_rows()
    reaped = 0
    for adapter in store.terminal_adapters(states=("retiring",)):
        adapter_id = str(adapter["id"])
        pid = adapter.get("pid")
        if pid is None:
            # Crash after durable route/port reservation but before PID publish.
            # Adopt only a unique exact process, otherwise retain evidence for
            # doctor rather than guessing.
            pid = _registered_ttyd_pid(adapter, rows)
            if pid is None:
                matches = [
                    observed_pid for observed_pid, (_ppid, argv) in rows.items()
                    if _ttyd_process_identity(argv)
                    == (str(adapter["route_key"]), int(adapter["port"]))
                ]
                if matches:
                    continue
                store.finish_terminal_adapter(
                    adapter_id, state="stopped",
                    reason="retired reservation has no process",
                )
                reaped += 1
                continue
            if not store.claim_reserved_terminal_adapter(adapter_id, pid=int(pid)):
                continue
            adapter["pid"] = int(pid)
        entry = {
            "adapter_id": adapter_id,
            "route_key": adapter["route_key"],
            "pid": int(pid),
            "port": int(adapter["port"]),
        }
        if not _pid_alive(pid):
            store.finish_terminal_adapter(
                adapter_id, state="stopped",
                reason="retired adapter already exited",
            )
            reaped += 1
            continue
        if not _ttyd_process_matches(entry, rows):
            continue
        if _stop_terminal_adapter(
            str(adapter["identity_key"]), entry,
            reason="superseded terminal adapter",
        ):
            reaped += 1
    return reaped


def _terminal_reaper_loop(stop_event) -> None:
    """Periodically reap leaked/blank webterminals (see _reap_dead_terminals).
    A ttyd whose tmux holder died serves a black screen and leaks a port; a full
    tmux-server crash orphans ALL of them at once. Sweeping every 90s keeps the
    registry honest so the next open respawns cleanly instead of reusing junk."""
    while not stop_event.wait(90.0):
        try:
            _diagnose_duplicate_ttyds()
            retired = _reap_retired_terminal_adapters()
            dead = _reap_dead_terminals()
            agent = _control_reconcile_agent_runtimes()
            cleanup = _reap_card_cleanup_jobs()
            if (retired or dead or agent.get("exited")
                    or cleanup.get("completed") or cleanup.get("failed")):
                print(
                    "[serve] terminal-reaper: "
                    f"reaped {retired} superseded, {dead} dead/blank webterminal(s), "
                    f"{int(agent.get('exited') or 0)} Agent Runtime(s), "
                    f"{int(cleanup.get('completed') or 0)} delete cleanup job(s)",
                      file=sys.stderr)
        except Exception:
            pass


def _merge_autoland_loop(stop_event) -> None:
    """DD-034 single-button: once a sub-card has merged the target into its own
    branch (and the main checkout is clean), fast-forward the target to it —
    automatically, so the user only ever clicks 「合并」 once. The sub-card
    physically cannot update the checked-out target itself (git refuses), so
    this is the one step stray must do. WIP-blocked jobs just wait (the FF
    never touches the user's uncommitted work)."""
    import urllib.request
    while not stop_event.wait(4.0):
        if _merge is None or _BOUND_PORT is None:
            continue
        try:
            jobs = _merge.load(str(MERGE_JOBS_JSON)).get("jobs", [])
        except Exception:
            continue
        for j in jobs:
            try:
                if not _subcard_api.landing_state(j).get("landable"):
                    continue
                body = json.dumps({"sub_sid": j.get("sub_sid")}).encode()
                req = urllib.request.Request(
                    f"http://127.0.0.1:{_BOUND_PORT}/api/subcard-land",
                    data=body, headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=45).read()
            except Exception:
                pass  # transient; retried next tick


def _lan_rebind_loop(holder, port, factory, stop_event) -> None:
    """DD-040: keep the phone-facing URL stable across wifi changes.

    The LAN listener binds a specific interface IP. When you move networks
    (company wifi ↔ home wifi) that IP changes and the old listener strands —
    so `http://<host>.local:<port>` (a stable mDNS name) resolves to the new
    IP where nothing is listening. This watcher re-detects the LAN IP and
    rebinds, so the SAME bookmark keeps working everywhere. Only the listener
    moves; the mDNS name and token never change.

    Best-effort: a rebind failure is logged, never fatal. Skipped entirely when
    the user pinned STRAY_BIND (holder starts with that ip and we still follow,
    but explicit 0.0.0.0 already covers every interface so detection no-ops)."""
    while not stop_event.wait(20.0):
        try:
            ip = _detect_lan_ip()
        except Exception:
            continue
        # Follow to whatever the real wifi NIC now is (incl. non-RFC1918 corp
        # ranges). _detect_lan_ip is VPN-tunnel-safe, so trust any non-loopback
        # change.
        if not ip or _is_loopback_host(ip) or ip == holder.get("ip"):
            continue
        old = holder.get("httpd")
        try:
            new_httpd = factory((ip, port))
            new_httpd.daemon_threads = True
            threading.Thread(target=new_httpd.serve_forever, daemon=True,
                             name="ccw-lan-listener").start()
        except OSError as e:
            print(f"[serve] LAN rebind to {ip}:{port} failed: {e}", file=sys.stderr)
            continue
        holder["httpd"], holder["ip"] = new_httpd, ip
        if old:
            try:
                old.shutdown(); old.server_close()
            except Exception:
                pass
        print(f"[serve] network changed → LAN listener moved to "
              f"http://{ip}:{port}/m?k={LAN_TOKEN}  (your <host>.local URL is "
              f"unchanged)", file=sys.stderr)


# DD-040: runtime phone-access state, toggled from the cockpit (POST /api/lan).
# The secondary LAN listener can be started/stopped while serve runs — no
# restart needed. factory/port are wired once at serve() startup.
_LAN = {"httpd": None, "ip": None, "port": None, "factory": None,
        "rebind_stop": None, "pinned": False}


def _lan_state() -> dict:
    """Current phone-access state for the cockpit toggle + URL display."""
    import socket as _sk
    host = _sk.gethostname().split(".")[0]
    port = _LAN["port"] or (_BOUND_PORT or 0)
    primary_exposed = not _is_loopback_host(BIND)   # STRAY_BIND override case
    ip = _LAN["ip"] or (BIND if primary_exposed else None)
    on = bool(_LAN["httpd"]) or primary_exposed
    out = {"enabled": on, "port": port, "host": host,
           "pinned": _LAN["pinned"] or primary_exposed,
           "token": LAN_TOKEN if on else None}
    if on and ip:
        pub = ip if ip not in ("0.0.0.0", "::") else (_detect_lan_ip() or ip)
        out["ip"] = pub
        out["url"] = f"http://{pub}:{port}/m?k={LAN_TOKEN}"
        out["mdns_url"] = f"http://{host}.local:{port}/m?k={LAN_TOKEN}"
    return out


def _lan_enable() -> dict:
    """Start the secondary LAN listener now (idempotent). Resolves the bind IP
    the same way --lan does: STRAY_LAN_IP / STRAY_BIND pin wins, else autodetect
    the real wifi NIC; mints the token; starts the wifi-follow rebind loop when
    autodetected."""
    if _LAN["httpd"]:
        return _lan_state()
    if not _LAN["factory"] or not _LAN["port"]:
        return {"enabled": False, "error": "serve 还没就绪"}
    forced = (os.environ.get("STRAY_LAN_IP") or "").strip()
    env = (os.environ.get("STRAY_BIND") or "").strip()
    pinned = bool(forced or env)
    ip = forced or (env if env and not _is_loopback_host(env) else "") or _detect_lan_ip()
    if not ip or _is_loopback_host(ip):
        ip = "0.0.0.0"
    _load_or_create_token()
    try:
        httpd = _LAN["factory"]((ip, _LAN["port"]))
        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, daemon=True,
                         name="ccw-lan-listener").start()
    except OSError as e:
        return {"enabled": False, "error": f"绑定 {ip}:{_LAN['port']} 失败:{e}"}
    _LAN["httpd"], _LAN["ip"], _LAN["pinned"] = httpd, ip, pinned
    if not pinned and ip not in ("0.0.0.0", "::"):
        stop = threading.Event(); _LAN["rebind_stop"] = stop
        threading.Thread(target=_lan_rebind_loop,
                         args=(_LAN, _LAN["port"], _LAN["factory"], stop),
                         daemon=True, name="ccw-lan-rebind").start()
    print(f"[serve] LAN access ENABLED → http://{ip}:{_LAN['port']}/m?k={LAN_TOKEN}",
          file=sys.stderr)
    return _lan_state()


def _lan_disable() -> dict:
    """Stop the secondary LAN listener now (loopback/desktop unaffected)."""
    if _LAN["rebind_stop"]:
        _LAN["rebind_stop"].set(); _LAN["rebind_stop"] = None
    h = _LAN["httpd"]; _LAN["httpd"], _LAN["ip"] = None, None
    if h:
        try:
            h.shutdown(); h.server_close()
        except Exception:
            pass
    print("[serve] LAN access DISABLED", file=sys.stderr)
    return _lan_state()


def _update_recheck_loop(stop_event) -> None:
    """Daemon thread: re-run the update check every 24h while serve
    is alive. Silent — updates `cache/update_state.json` only. The
    dashboard polls /api/version to surface the banner."""
    import _updates
    # First wake at +24h; the startup path already did the initial check.
    while not stop_event.wait(_updates.CHECK_INTERVAL.total_seconds()):
        try:
            _updates.check(force=True, offline_ok=True)
        except Exception:
            pass  # state is best-effort; never let a flake kill serve


def serve(open_browser: bool = True, lan: bool = False):
    global BIND, _SERVE_OWNER_LEASE
    # One cache directory is one runtime/control-plane authority, regardless of
    # HTTP port. A second serve process otherwise owns a stale in-memory
    # terminal registry and its 90-second reaper can kill the primary server's
    # newly-created ttyd adapters.
    if _SERVE_OWNER_LEASE is None:
        try:
            _SERVE_OWNER_LEASE = _serve_owner.acquire(Path(CACHE_DIR))
        except _serve_owner.ServeOwnerBusy as error:
            print(f"[serve] refused duplicate cache owner: {error}",
                  file=sys.stderr)
            return 2
    if _runtime_identity is not None:
        try:
            _runtime_identity.persist(
                Path(CACHE_DIR) / "runtime-serve.json", _RUNTIME_IDENTITY,
            )
        except Exception as error:
            print(f"[serve] cannot persist runtime identity: {error}",
                  file=sys.stderr)
    # DD-040: resolve the bind host(s). Primary stays loopback when possible;
    # the optional secondary is the LAN IP a phone reaches. Any non-loopback
    # listener mints/loads the token that gates every remote request.
    BIND, LAN_BIND, lan_mode = _resolve_bind(lan)
    if lan_mode:
        _load_or_create_token()
    # Regenerate HTML before serving so it's fresh.
    regenerate_html()
    # DD-048 P1 authoritative startup: schema migration and live-process
    # reconciliation are serve-owned, but legacy JSON import is not. The latter
    # is an explicit offline maintenance command so restart cannot roll state
    # backwards through compatibility projections.
    control_ready = _control_initialize_startup()
    if control_ready.get("ok"):
        print("[serve] control plane: schema ready "
              f"(v{control_ready.get('schema_version')})")
        # Recover embedded terminals only after the serve-owned schema
        # migration. Ordinary startup reads SQLite, never terminals.json.
        _load_terminals()
        retired_adapters = _reap_retired_terminal_adapters()
        if retired_adapters:
            print(
                "[serve] terminal ownership: reaped "
                f"{retired_adapters} superseded adapter(s)"
            )
        reconciled = _control_reconcile_startup()
        if any(reconciled.values()):
            print("[serve] control plane: reconciled runtime "
                  + json.dumps(reconciled, ensure_ascii=False, sort_keys=True))
        hibernated = _converge_hibernated_card_runtimes()
        if hibernated["cards"] or hibernated["failed"]:
            print(
                "[serve] control plane: converged hibernated runtime "
                + json.dumps(hibernated, ensure_ascii=False, sort_keys=True)
            )
        cleanup = _reap_card_cleanup_jobs()
        if cleanup["jobs"]:
            print(
                "[serve] control plane: replayed delete cleanup "
                + json.dumps(cleanup, ensure_ascii=False, sort_keys=True)
            )
        attention = _drain_attention_inbox(retry_deferred=True)
        if any(attention.get(key) for key in ("applied", "rejected", "deferred")):
            print("[serve] attention inbox: "
                  + json.dumps(attention, ensure_ascii=False, sort_keys=True))
    # Day-zero bootstrap starts only after the serve-owned control-plane schema
    # and runtime reconciliation are ready. The work stays detached, so HTTP
    # startup is still immediate and the cockpit can render live progress.
    if not _NO_BG:
        _maybe_kick_first_sync()
    if _TERMINALS:
        print(f"[serve] recovered {len(_TERMINALS)} live terminal(s) across restart")
        # DD-040: recovered ttyds were launched with `-I <cache>/ttyd-index.html`
        # and ttyd re-reads that file PER REQUEST. If the cache was cleared while
        # they kept running, every embedded terminal 404s. Regenerate it eagerly
        # at startup so the file is always present for the terminals that survived.
        if shutil.which("ttyd"):
            try:
                _ttyd_patched_index()
            except Exception:
                pass
    # If a new release is out and the user is running interactively,
    # offer to upgrade in place before binding the port.
    if not _NO_BG:
        _check_updates_interactive()
    class QuietServer(ThreadingHTTPServer):
        # A browser dropping a connection (closing a tab, aborting an SSE
        # stream) raises ConnectionResetError/BrokenPipeError deep in the
        # handler; the default handle_error dumps an alarming traceback. These
        # are benign — swallow them, surface everything else.
        def handle_error(self, request, client_address):
            exc = sys.exc_info()[1]
            if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
                return
            super().handle_error(request, client_address)

    last_error = None
    for port in PORTS:
        try:
            httpd = QuietServer((BIND, port), Handler)
        except OSError as e:
            last_error = e
            continue
        # Daemon threads so any in-flight handlers don't block process exit.
        httpd.daemon_threads = True
        global _BOUND_PORT
        _BOUND_PORT = port   # the auto-land watcher POSTs /api/subcard-land here

        # DD-040: the secondary LAN listener is now runtime-toggleable (POST
        # /api/lan). Wire the factory + port once; --lan auto-enables it on boot,
        # otherwise the cockpit toggle starts it on demand. Primary stays
        # loopback so the desktop cockpit and 127.0.0.1 self-POSTs are untouched.
        _LAN["factory"] = lambda addr: QuietServer(addr, Handler)
        _LAN["port"] = port
        if lan and _is_loopback_host(BIND):
            _lan_enable()
        LAN_BIND = _LAN["ip"]   # for the banner below

        url = f"http://{BIND}:{port}/"
        print(f"\n  ▸ {url}\n")
        if lan_mode:
            import socket as _sk
            host = _sk.gethostname().split(".")[0]
            pub = LAN_BIND or BIND   # the address a phone actually dials
            if pub in ("0.0.0.0", "::"):
                pub = _detect_lan_ip() or pub
            print(f"[serve] LAN mode: reachable from your phone/iPad on this wifi.")
            print(f"        mobile view :  http://{pub}:{port}/m?k={LAN_TOKEN}")
            print(f"        via mDNS    :  http://{host}.local:{port}/m?k={LAN_TOKEN}")
            print(f"        token       :  {LAN_TOKEN}   (loopback needs none)")
            print(f"        ⚠ same-LAN only — never tunnel a company-managed mac.\n")
        print(f"[serve] endpoints:")
        print(f"        GET  /            (cockpit)")
        print(f"        GET  /mindmap-tree.html  (markmap export view)")
        print(f"        GET  /ping        /api/data    /api/version")
        print(f"        POST /api/save    /api/refresh  /api/lifecycle  /api/update  /focus  /newpane")
        print(f"[serve] Ctrl-C to stop.\n")

        # Cost-alarm snapshot at startup — prints to stderr only if not 'ok'
        # (avoids noisy "all green" logs on healthy boots).
        try:
            from _cost_alarm import snapshot as _cost_snap, format_console_line
            _snap = _cost_snap()
            if _snap["level"] != "ok":
                print(format_console_line(_snap), file=sys.stderr)
        except Exception as e:
            print(f"[serve] cost-alarm init failed: {e}", file=sys.stderr)

        if open_browser:
            try:
                webbrowser.open(url)
            except Exception:
                pass

        # Shutdown handler must run in a worker thread. Calling
        # httpd.shutdown() synchronously from the signal handler deadlocks:
        # shutdown() waits for serve_forever() to exit, but serve_forever()
        # is on the main thread that's currently inside the signal handler,
        # so it never gets to check the shutdown flag.
        shutdown_started = {"flag": False}
        def trigger_shutdown(_sig, _frm):
            if shutdown_started["flag"]:
                return  # idempotent — second Ctrl-C shouldn't re-print
            shutdown_started["flag"] = True
            print("\n[serve] shutting down…")
            threading.Thread(target=httpd.shutdown, daemon=True).start()
        signal.signal(signal.SIGINT, trigger_shutdown)
        signal.signal(signal.SIGTERM, trigger_shutdown)

        # Background scheduler for DD-006 derived features.
        # Lives for the lifetime of serve — when serve dies, the
        # scheduler dies with it. Daemon thread so it can't keep the
        # process alive past httpd.shutdown().
        stop_scheduler = threading.Event()
        threading.Thread(
            target=_attention_inbox_loop,
            args=(stop_scheduler,),
            daemon=True,
            name="ccw-attention-inbox",
        ).start()
        if not _NO_BG:
            resumed_names = _resume_pending_workline_names()
            if resumed_names:
                print(
                    f"[serve] work-line naming: resumed {resumed_names} pending task(s)",
                    file=sys.stderr,
                )
            sched_thread = threading.Thread(
                target=_derived_scheduler_loop,
                args=(stop_scheduler,),
                daemon=True,
                name="ccw-derived-sched",
            )
            sched_thread.start()
            print("[serve] derived scheduler: tips every 2h, weekly Fri noon",
                  file=sys.stderr)

            # DD-058: current-map Provider facts refresh independently of AI.
            if _status_refresh is not None:
                globals()["_RESOURCE_MONITOR"] = _resource_inbox_runtime.Monitor(
                    _control_store(), CACHE_DIR, _run_status_cli,
                    _summarize_inbox_changes if os.environ.get("STRAY_RESOURCE_AI", "1") != "0" else None)
                threading.Thread(target=_resource_poll_loop, args=(stop_scheduler,), daemon=True,
                                 name="ccw-resource-poll").start()
                print("[serve] resource poll: MR inbox independent of dashboard; foreground 30s, background 3 min",
                      file=sys.stderr)

            if (_DELIVERY_MAP is not None and _DELIVERY_MAP.enabled
                    and _DELIVERY_MAP_COORDINATOR is not None):
                threading.Thread(
                    target=_delivery_map_pipeline_loop, args=(stop_scheduler,),
                    daemon=True, name="ccw-delivery-map-pipeline",
                ).start()
                print("[serve] delivery map: session signal + one 45 min quiet fallback",
                      file=sys.stderr)

            if _WORK_MAP is not None and _WORK_MAP.enabled:
                threading.Thread(
                    target=_work_map_auto_loop, args=(stop_scheduler,),
                    daemon=True, name="ccw-work-map-auto",
                ).start()
                print(
                    "[serve] work map: automatic while active, "
                    f"{int(_WORK_MAP_AUTO_INTERVAL_SECS)}s cooldown",
                    file=sys.stderr,
                )

            # Background update-checker. Updates cache/update_state.json
            # every 24h; the dashboard polls /api/version for the banner.
            update_thread = threading.Thread(
                target=_update_recheck_loop,
                args=(stop_scheduler,),  # reuse the same stop event
                daemon=True,
                name="ccw-update-check",
            )
            update_thread.start()

        # DD-034: auto-land ready merge jobs so 「合并」 is a single click. Gated
        # separately from _NO_BG so integration tests can opt INTO it
        # (STRAY_AUTOLAND=1) while keeping the rest of the background off.
        if not _NO_BG or os.environ.get("STRAY_AUTOLAND") == "1":
            threading.Thread(target=_merge_autoland_loop, args=(stop_scheduler,),
                             daemon=True, name="ccw-merge-autoland").start()

        # Reap leaked / blank webterminals: a ttyd whose tmux holder died keeps
        # running and serves a black screen ('终端打不开'); without a sweep they
        # also pile up (10 ttyd / 5 holders observed). Cheap has-session probe
        # every 90s; the next open then respawns a clean terminal on demand.
        if not _NO_BG:
            threading.Thread(target=_terminal_reaper_loop, args=(stop_scheduler,),
                             daemon=True, name="ccw-terminal-reaper").start()

        # DD-041 slice 4: auto-register new active cards with Happy (then
        # graceful-stop). Always started, but INERT until the global Happy toggle
        # is ON — the loop short-circuits on _happy_enabled() each tick.
        if not _NO_BG:
            threading.Thread(target=_happy_register_loop, args=(stop_scheduler,),
                             daemon=True, name="ccw-happy-register").start()

        # (DD-040: the wifi-follow rebind loop is started by _lan_enable() when
        # LAN access turns on — at boot via --lan or later via the cockpit
        # toggle — so there's nothing to start here.)

        try:
            httpd.serve_forever()
        finally:
            stop_scheduler.set()
            if _RESOURCE_MONITOR is not None:
                _RESOURCE_MONITOR.close()
            if _WORK_MAP is not None:
                _WORK_MAP.close()
            if _WORKLINE_NAMER is not None:
                _WORKLINE_NAMER.close(wait=False)
            httpd.server_close()
            print("[serve] stopped")
        return 0
    print(f"[serve] all ports {PORTS} are in use: {last_error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    # --no-open suppresses auto-opening the browser.
    # --lan binds the LAN interface (phone/iPad access) + requires a token.
    open_browser = "--no-open" not in sys.argv
    lan = "--lan" in sys.argv or bool(os.environ.get("STRAY_BIND"))
    sys.exit(serve(open_browser=open_browser, lan=lan))

#!/usr/bin/env python3
"""UI 沙盒:把【真正的 cockpit.html】用【纯 mock 数据】跑起来,不接后端、不需要真 serve/ttyd。

用途(用户 2026-07-14「UI/前端先行」):做任何大功能前,先在这里把 UI 设计敲定,再去接后端。
省掉「改了才发现视觉/交互不对、来回返工」的坑。

原理:cockpit.html 的数据全走 `fetch(location.origin+'/api/...')` + SSE + `/term` iframe。
本 server 发【真的 bin/cockpit.html】(零改动,改它刷新即见)+ 把所有 /api/* 端点喂
ui-dev/fixtures.py 的假数据。所以浏览器看到的是 100% 真实的 UI + 假数据。

用法:
    python3 ui-dev/mock-serve.py        # 默认 http://127.0.0.1:9899
    STRAY_MOCK_PORT=9900 python3 ui-dev/mock-serve.py
    然后浏览器打开打印出的地址。改 cockpit.html / fixtures.py → 刷新页面即见。
"""
import importlib.util
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parent
_COCKPIT = _REPO / "bin" / "cockpit.html"
_WORKBENCH_STATE = _REPO / "bin" / "workbench-state.js"

_LOCK = threading.RLock()
_STATE = {
    "tabs": {"sids": [], "active": ""},
    "terminals": {},
    "readers": {},
}


def _load_fixtures():
    """每次现读 fixtures.py(改了假数据刷新即见,不用重启本 server)。"""
    spec = importlib.util.spec_from_file_location("fixtures", _HERE / "fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_TERM_PLACEHOLDER = (
    "<!doctype html><meta charset=utf-8><style>html,body{margin:0;height:100%;"
    "background:#1a1b26;color:#7aa2f7;font:13px/1.6 ui-monospace,Menlo,monospace;"
    "display:flex;align-items:center;justify-content:center;text-align:center}"
    "</style><body><div>◻ mock 终端<br><small style='color:#565f89'>UI 沙盒不接真终端<br>"
    "（这里在真环境是 ttyd）</small></div></body>"
)

# 只读取数据的 GET 端点 → 回 fixtures;其余 /api/* 一律当动作 → {ok:true}。
_DATA_ROUTES = {"/api/data", "/api/live", "/api/terminals", "/api/lan", "/api/suggest"}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):  # 静音,别刷屏
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        # The native island/pet pages are served from Tauri's asset protocol
        # and call this isolated HTTP backend exactly like they call serve.py.
        # Mirror production's CORS contract so native acceptance reaches the
        # action handler instead of dying during WebKit's preflight.
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}") if n else {}
        except Exception:
            return {}

    def _origin(self):
        return f"http://{self.headers.get('Host') or '127.0.0.1'}"

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    # ── GET ──────────────────────────────────────────────────────────────
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/classic", "/index.html"):
            try:
                return self._send(200, _COCKPIT.read_text(encoding="utf-8"),
                                  "text/html; charset=utf-8")
            except Exception as e:
                return self._send(500, f"cannot read {_COCKPIT}: {e}", "text/plain")
        if path == "/workbench-state.js":
            return self._send(200, _WORKBENCH_STATE.read_text(encoding="utf-8"),
                              "application/javascript; charset=utf-8")
        if path == "/ping":
            return self._send(200, "ok", "text/plain")   # 桌面壳启动健康检查
        if path.startswith("/term/"):
            sid = path.strip("/").split("/")[1] if len(path.strip("/").split("/")) > 1 else "mock"
            return self._send(200, _TERM_PLACEHOLDER.replace("◻ mock 终端", f"◻ mock 终端 · {sid}"),
                              "text/html; charset=utf-8")
        if path.startswith("/mock/mr/"):
            card = path.rsplit("/", 1)[-1]
            html = f"""<!doctype html><meta charset=utf-8><style>
body{{margin:0;background:#f5f4ef;color:#222;font:15px/1.6 system-ui;padding:32px}}
.pill{{display:inline-block;background:#dff6ea;color:#176c45;padding:3px 9px;border-radius:99px}}
pre{{background:#1b1c22;color:#d7dae0;padding:18px;border-radius:10px;overflow:auto}}
</style><span class=pill>评审通过</span><h1>MR · {card}</h1>
<p>这是隔离 Docker 沙盒里的同源 MR 阅读页，用于验证按卡片归属、聚焦和收起行为。</p>
<pre>+ state.commit(token, event)\n- staleResult.mount()</pre>"""
            return self._send(200, html, "text/html; charset=utf-8")
        if path == "/api/events":
            return self._sse()
        if path == "/api/data":
            return self._json(200, _load_fixtures().build_data())
        if path == "/api/live":
            return self._json(200, {"live": _load_fixtures().build_live()})
        if path == "/api/reader/resources":
            card = parse_qs(urlparse(self.path).query).get("card", [""])[0]
            fixtures = _load_fixtures()
            with _LOCK:
                state = _STATE["readers"].get(card, {})
            return self._json(200, {"card_id": card,
                                    "resources": fixtures.build_reader_resources(card, self._origin()),
                                    "state": state})
        if path == "/api/reader/content":
            query = parse_qs(urlparse(self.path).query)
            rid = query.get("rid", [""])[0]
            # A visible delay makes stale-response races reproducible by hand.
            time.sleep(float(os.environ.get("STRAY_MOCK_READER_DELAY") or 0.65))
            return self._json(200, {"id": rid, "kind": "diff" if rid.endswith("-diff") else "markdown",
                                    "text": _load_fixtures().reader_content(rid), "mtime": 1})
        if path in _DATA_ROUTES:
            return self._json(200, {})
        if path.startswith("/api/"):
            return self._json(200, {"ok": True})
        return self._send(404, "not found", "text/plain")

    # ── POST:small stateful backend, isolated from every real Stray cache ───
    def do_POST(self):
        path = self.path.split("?", 1)[0]
        body = self._body()
        if path == "/api/data":
            return self._json(200, _load_fixtures().build_data())
        if path == "/api/terminals":
            with _LOCK:
                terminals = list(_STATE["terminals"].values())
            return self._json(200, {"terminals": terminals})
        if path == "/api/terminal-tabs":
            with _LOCK:
                tabs = _STATE["tabs"]
                sid, action = str(body.get("sid") or ""), body.get("action")
                if sid and action in ("open", "activate"):
                    tabs["sids"] = list(dict.fromkeys([*tabs["sids"], sid]))[-12:]
                    tabs["active"] = sid
                elif sid and action == "close":
                    tabs["sids"] = [item for item in tabs["sids"] if item != sid]
                    if tabs["active"] == sid:
                        tabs["active"] = tabs["sids"][-1] if tabs["sids"] else ""
                result = {"sids": list(tabs["sids"]), "active": tabs["active"]}
            return self._json(200, result)
        if path == "/api/terminal":
            sid = str(body.get("sid") or "mock")
            with _LOCK:
                existing = _STATE["terminals"].get(sid)
                if body.get("probe") and not existing:
                    return self._json(404, {"error": "not running"})
                item = existing or {"sid": sid, "url": f"/term/{sid}/"}
                _STATE["terminals"][sid] = item
            time.sleep(float(os.environ.get("STRAY_MOCK_TERMINAL_DELAY") or 0.35))
            return self._json(200, {**item, "reused": bool(existing), "mode": "resume"})
        if path == "/api/terminal-close":
            sid = str(body.get("sid") or "")
            with _LOCK:
                _STATE["terminals"].pop(sid, None)
            return self._json(200, {"ok": True})
        if path == "/api/terminal-refresh":
            sid = str(body.get("sid") or "mock")
            item = {"sid": sid, "url": f"/term/{sid}/?refresh={time.time_ns()}"}
            with _LOCK:
                _STATE["terminals"][sid] = item
            return self._json(200, {**item, "reused": False})
        if path == "/api/chat":
            sid = "mock-chat"
            with _LOCK:
                _STATE["terminals"][sid] = {"sid": sid, "url": f"/term/{sid}/"}
            return self._json(200, {"sid": sid, "url": f"/term/{sid}/", "reused": True})
        if path == "/api/reader/state":
            card = str(body.get("card") or "")
            with _LOCK:
                _STATE["readers"][card] = body.get("state") or {}
            return self._json(200, {"ok": True})
        return self._json(200, {"ok": True})

    # ── SSE:发一次 live 图,然后心跳保活(cockpit 的 startLive 用 EventSource) ──
    def _sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
            live = json.dumps(_load_fixtures().build_live(), ensure_ascii=False)
            self.wfile.write(f"data: {live}\n\n".encode())
            self.wfile.flush()
            while True:
                time.sleep(15)
                self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


def main():
    if not _COCKPIT.exists():
        print(f"✗ 找不到 {_COCKPIT}", file=sys.stderr)
        return 1
    port = int(os.environ.get("STRAY_MOCK_PORT") or 9899)
    bind = os.environ.get("STRAY_MOCK_BIND") or "127.0.0.1"
    srv = ThreadingHTTPServer((bind, port), H)
    print(f"▸ UI 沙盒(纯 mock,真 cockpit.html):http://{bind}:{port}")
    print(f"  改 bin/cockpit.html 或 ui-dev/fixtures.py → 刷新页面即见。Ctrl-C 退出。")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n  bye")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

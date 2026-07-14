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
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parent
_COCKPIT = _REPO / "bin" / "cockpit.html"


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
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    # ── GET ──────────────────────────────────────────────────────────────
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/classic", "/index.html"):
            try:
                return self._send(200, _COCKPIT.read_text(encoding="utf-8"),
                                  "text/html; charset=utf-8")
            except Exception as e:
                return self._send(500, f"cannot read {_COCKPIT}: {e}", "text/plain")
        if path == "/ping":
            return self._send(200, "ok", "text/plain")   # 桌面壳启动健康检查
        if path.startswith("/term/"):
            return self._send(200, _TERM_PLACEHOLDER, "text/html; charset=utf-8")
        if path == "/api/events":
            return self._sse()
        if path == "/api/data":
            return self._json(200, _load_fixtures().build_data())
        if path == "/api/live":
            return self._json(200, {"live": _load_fixtures().build_live()})
        if path in _DATA_ROUTES:
            return self._json(200, {})
        if path.startswith("/api/"):
            return self._json(200, {"ok": True})
        return self._send(404, "not found", "text/plain")

    # ── POST(动作端点:开终端 / 发消息 / 挂起 / 切主题 …)一律 {ok:true} ────────
    def do_POST(self):
        path = self.path.split("?", 1)[0]
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
        except Exception:
            pass
        if path == "/api/data":
            return self._json(200, _load_fixtures().build_data())
        if path == "/api/terminals":
            return self._json(200, {"terminals": []})
        if path == "/api/terminal":
            # 让 cockpit 以为终端开好了(iframe 会去 /term/... 拿占位页)。
            sid = "mock"
            return self._json(200, {"url": f"/term/{sid}/", "reused": False, "mode": "resume"})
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
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    print(f"▸ UI 沙盒(纯 mock,真 cockpit.html):http://127.0.0.1:{port}")
    print(f"  改 bin/cockpit.html 或 ui-dev/fixtures.py → 刷新页面即见。Ctrl-C 退出。")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n  bye")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

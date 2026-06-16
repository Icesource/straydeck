"""DD-040: LAN bind + token auth for multi-device access.
Run: python3 tests/test_lan_auth.py   (or via bin/test / pytest)

Locks in the security-critical invariant: loopback is always trusted; any
non-loopback client needs the exact token. Tests the REAL Handler._authorized
with a fake request object so no live non-loopback socket is required.
"""
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
os.environ.setdefault("STRAY_NO_BG", "1")
import serve  # noqa: E402


class _Headers(dict):
    # http.client-style .get is just dict.get — but header lookups are
    # case-insensitive in real life; the handler only ever asks for the exact
    # name it sent, so a plain dict is faithful here.
    pass


class _FakeReq:
    """Enough of a BaseHTTPRequestHandler for _authorized()."""
    def __init__(self, ip, path="/api/data", headers=None):
        self.client_address = (ip, 54321)
        self.path = path
        self.headers = _Headers(headers or {})


def _authorized(ip, path="/api/data", headers=None):
    return serve.Handler._authorized(_FakeReq(ip, path, headers))


def test_is_loopback_host():
    for h in ("127.0.0.1", "::1", "localhost", "127.5.5.5"):
        assert serve._is_loopback_host(h), h
    for h in ("192.168.1.4", "10.0.0.2", "30.1.2.3", ""):
        assert not serve._is_loopback_host(h), h


def test_is_rfc1918():
    for ip in ("10.0.0.1", "172.16.5.5", "172.31.255.254", "192.168.1.1"):
        assert serve._is_rfc1918(ip), ip
    for ip in ("172.15.0.1", "172.32.0.1", "30.166.20.149", "8.8.8.8",
               "192.169.0.1", "256.0.0.1", "not.an.ip", ""):
        assert not serve._is_rfc1918(ip), ip


def test_resolve_bind_default_loopback():
    os.environ.pop("STRAY_BIND", None)
    primary, secondary, lan_mode = serve._resolve_bind(False)
    assert primary == "127.0.0.1" and secondary is None and lan_mode is False


def test_resolve_bind_env_override():
    os.environ["STRAY_BIND"] = "0.0.0.0"
    try:
        primary, secondary, lan_mode = serve._resolve_bind(False)
        assert primary == "0.0.0.0" and secondary is None and lan_mode is True
    finally:
        os.environ.pop("STRAY_BIND", None)


def test_resolve_bind_env_loopback_no_token():
    os.environ["STRAY_BIND"] = "127.0.0.1"
    try:
        primary, secondary, lan_mode = serve._resolve_bind(False)
        assert lan_mode is False  # explicit loopback → still token-free
    finally:
        os.environ.pop("STRAY_BIND", None)


def test_resolve_bind_stray_lan_ip_pins_secondary():
    # STRAY_LAN_IP pins the phone-facing NIC (escape hatch when auto-detect
    # picks a wrong VPN NIC); primary stays loopback token-free. Even a
    # non-RFC1918 corp IP (30.x) is honored — that's the whole point.
    os.environ["STRAY_LAN_IP"] = "30.166.20.149"
    try:
        primary, secondary, lan_mode = serve._resolve_bind(True)
        assert primary == "127.0.0.1" and secondary == "30.166.20.149" and lan_mode is True
    finally:
        os.environ.pop("STRAY_LAN_IP", None)


def test_loopback_always_allowed_even_without_token():
    serve.LAN_TOKEN = None
    assert _authorized("127.0.0.1") is True
    assert _authorized("::1") is True


def test_nonloopback_denied_without_token_config():
    serve.LAN_TOKEN = None  # loopback-only mode
    assert _authorized("192.168.1.50") is False


def test_nonloopback_needs_correct_token():
    serve.LAN_TOKEN = "s3cr3t-token"
    try:
        assert _authorized("192.168.1.50") is False                       # none
        assert _authorized("192.168.1.50", path="/api/data?k=wrong") is False
        assert _authorized("192.168.1.50", path="/api/data?k=s3cr3t-token") is True
        assert _authorized("192.168.1.50",
                           headers={"X-Stray-Token": "s3cr3t-token"}) is True
        assert _authorized("192.168.1.50",
                           headers={"X-Stray-Token": "nope"}) is False
    finally:
        serve.LAN_TOKEN = None


def test_token_persisted_and_reloaded():
    with tempfile.TemporaryDirectory() as d:
        orig_file, orig_tok = serve.LAN_TOKEN_FILE, serve.LAN_TOKEN
        try:
            from pathlib import Path
            serve.LAN_TOKEN_FILE = Path(d) / "lan_token"
            serve.LAN_TOKEN = None
            t1 = serve._load_or_create_token()
            assert t1 and serve.LAN_TOKEN_FILE.exists()
            assert oct(serve.LAN_TOKEN_FILE.stat().st_mode)[-3:] == "600"
            serve.LAN_TOKEN = None  # force reload from disk
            t2 = serve._load_or_create_token()
            assert t2 == t1  # stable across restarts
        finally:
            serve.LAN_TOKEN_FILE, serve.LAN_TOKEN = orig_file, orig_tok


class _FakeHttpd:
    def __init__(self, addr):
        self.addr = addr
        self.daemon_threads = False
        self.shut = False
        self._stop = __import__("threading").Event()
    def serve_forever(self):
        self._stop.wait(5)  # parks the daemon thread; killed on rebind/exit
    def shutdown(self):
        self.shut = True; self._stop.set()
    def server_close(self):
        pass


class _OneShotEvent:
    """Lets _lan_rebind_loop run its body exactly `n` times, then stops."""
    def __init__(self, n):
        self.n = n
    def wait(self, _t):
        self.n -= 1
        return self.n < 0


def test_lan_rebind_follows_ip_change(new_ip="192.168.9.9"):
    # holder starts bound to the "old wifi" IP; detection returns a new one →
    # the loop must rebind to it (stable-URL-across-wifi invariant).
    built = []
    old = _FakeHttpd(("192.168.1.1", 9876))
    holder = {"httpd": old, "ip": "192.168.1.1"}
    orig = serve._detect_lan_ip
    serve._detect_lan_ip = lambda: new_ip
    try:
        serve._lan_rebind_loop(holder, 9876,
                               lambda addr: built.append(addr) or _FakeHttpd(addr),
                               _OneShotEvent(1))
    finally:
        serve._detect_lan_ip = orig
    assert holder["ip"] == new_ip, holder["ip"]
    assert built and built[0] == (new_ip, 9876), built
    assert old.shut is True  # old listener torn down


def test_lan_rebind_noop_when_ip_unchanged():
    old = _FakeHttpd(("192.168.1.1", 9876))
    holder = {"httpd": old, "ip": "192.168.1.1"}
    orig = serve._detect_lan_ip
    serve._detect_lan_ip = lambda: "192.168.1.1"
    try:
        serve._lan_rebind_loop(holder, 9876, lambda a: _FakeHttpd(a), _OneShotEvent(1))
    finally:
        serve._detect_lan_ip = orig
    assert holder["httpd"] is old and old.shut is False  # untouched


def test_lan_rebind_follows_corp_nonprivate_ip():
    # _detect_lan_ip is VPN-safe and returns the REAL wifi NIC, which on a corp
    # LAN can be a non-RFC1918 range (30.x). Rebind must follow it (the old
    # rfc1918-only guard wrongly skipped corp wifi → phone unreachable).
    old = _FakeHttpd(("192.168.1.1", 9876))
    holder = {"httpd": old, "ip": "192.168.1.1"}
    orig = serve._detect_lan_ip
    serve._detect_lan_ip = lambda: "30.166.21.35"
    try:
        serve._lan_rebind_loop(holder, 9876, lambda a: _FakeHttpd(a), _OneShotEvent(1))
    finally:
        serve._detect_lan_ip = orig
    assert holder["ip"] == "30.166.21.35" and old.shut is True


def test_lan_rebind_ignores_loopback():
    # detection returning loopback (no real NIC) must NOT rebind
    old = _FakeHttpd(("192.168.1.1", 9876))
    holder = {"httpd": old, "ip": "192.168.1.1"}
    orig = serve._detect_lan_ip
    serve._detect_lan_ip = lambda: "127.0.0.1"
    try:
        serve._lan_rebind_loop(holder, 9876, lambda a: _FakeHttpd(a), _OneShotEvent(1))
    finally:
        serve._detect_lan_ip = orig
    assert holder["ip"] == "192.168.1.1" and old.shut is False


def _run():
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = 0
    for fn in fns:
        fn()
        print(f"  ok   {fn.__name__}")
        passed += 1
    print(f"\n{passed}/{len(fns)} passed")


if __name__ == "__main__":
    _run()

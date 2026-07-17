import hashlib
import importlib.util
import io
import json
import sys
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bin"))
SPEC = importlib.util.spec_from_file_location("serve_companion", ROOT / "bin" / "serve.py")
serve = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(serve)


def test_companion_zip_is_load_unpacked_ready():
    payload = serve._companion_zip_bytes(ROOT / "chrome-extension")
    with zipfile.ZipFile(io.BytesIO(payload)) as bundle:
        assert set(bundle.namelist()) == {
            "stray-companion/manifest.json",
            "stray-companion/background.js",
            "stray-companion/README.md",
        }
        manifest = json.loads(bundle.read("stray-companion/manifest.json"))
    assert manifest["manifest_version"] == 3
    assert manifest["background"]["service_worker"] == "background.js"
    assert manifest["externally_connectable"]["matches"] == ["http://*/*"]


def test_companion_manifest_key_pins_cockpit_extension_id():
    manifest = json.loads((ROOT / "chrome-extension" / "manifest.json").read_text())
    import base64
    public_key = base64.b64decode(manifest["key"])
    digest = hashlib.sha256(public_key).digest()[:16]
    extension_id = "".join(
        chr(ord("a") + (byte >> 4)) + chr(ord("a") + (byte & 15))
        for byte in digest
    )
    cockpit = (ROOT / "bin" / "cockpit.html").read_text()
    assert extension_id == "ahpahkdclnbgheabippiejdelgdpbcdd"
    assert f"STRAY_COMPANION_ID='{extension_id}'" in cockpit


def _cookie_handler(ip="127.0.0.1"):
    handler = object.__new__(serve.Handler)
    handler.client_address = (ip, 54321)
    handler._reply = lambda status, payload: (status, payload)
    return handler


def test_browser_cookie_bridge_is_loopback_only_and_filters_domains():
    original = list(serve._BROWSER_COOKIES)
    try:
        handler = _cookie_handler()
        status, payload = handler._handle_browser_cookies({
            "action": "store",
            "cookies": [
                {"name": "sso", "value": "secret", "domain": ".code.alibaba-inc.com", "path": "/", "secure": True, "httpOnly": True},
                {"name": "evil", "value": "drop", "domain": ".example.com", "path": "/"},
            ],
        })
        assert (status, payload["count"]) == (200, 1)

        status, payload = handler._handle_browser_cookies({"action": "get"})
        assert status == 200
        assert payload["cookies"] == [{
            "name": "sso", "value": "secret", "domain": ".code.alibaba-inc.com",
            "path": "/", "secure": True, "httpOnly": True,
        }]

        status, payload = _cookie_handler("192.168.1.20")._handle_browser_cookies({"action": "get"})
        assert status == 403
        assert payload == {"error": "loopback only"}
    finally:
        with serve._BROWSER_COOKIES_LOCK:
            serve._BROWSER_COOKIES = original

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

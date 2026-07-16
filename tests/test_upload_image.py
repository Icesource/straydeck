import base64
import importlib.util
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bin"))
SPEC = importlib.util.spec_from_file_location("serve_upload", ROOT / "bin" / "serve.py")
serve = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(serve)


def test_save_uploaded_image_uses_mac_absolute_path(tmp_path):
    image = b"\x89PNG\r\n\x1a\n" + b"stray-test"
    saved = serve._save_uploaded_image({
        "type": "image/png", "data": base64.b64encode(image).decode(),
    }, tmp_path)
    path = Path(saved["path"])
    assert path.is_absolute()
    assert path.parent == tmp_path
    assert path.read_bytes() == image
    assert saved["size"] == len(image)


def test_save_uploaded_image_rejects_mismatched_content(tmp_path):
    try:
        serve._save_uploaded_image({
            "type": "image/png", "data": base64.b64encode(b"not png").decode(),
        }, tmp_path)
    except ValueError as error:
        assert "does not match" in str(error)
    else:
        raise AssertionError("mismatched image was accepted")

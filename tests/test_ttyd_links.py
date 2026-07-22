import importlib.util
import os


REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("serve", os.path.join(REPO, "bin", "serve.py"))
serve = importlib.util.module_from_spec(spec)
spec.loader.exec_module(serve)


def test_ttyd_weblink_handler_relays_embedded_clicks():
    src = "t.loadAddon(new l.WebLinksAddon),t.open(e)"
    out, changed = serve._patch_ttyd_weblink_handler(src)
    assert changed
    assert "stray-open-external" in out
    assert "window.parent.postMessage" in out
    assert out.endswith(",t.open(e)")


def test_ttyd_weblink_patch_degrades_if_bundle_shape_changes():
    src = "no matching loader here"
    assert serve._patch_ttyd_weblink_handler(src) == (src, False)


def test_embedded_ttyd_uses_common_loopback_writable_arguments():
    args = serve._ttyd_server_args("/opt/ttyd", 12345)
    assert args == ["/opt/ttyd", "-p", "12345", "-i", "127.0.0.1", "-W"]

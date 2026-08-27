import importlib.util
import inspect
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


def test_patched_ttyd_relays_escape_as_non_authoritative_candidate():
    source = inspect.getsource(serve._ttyd_patched_index)
    assert "stray-turn-interrupt-candidate" in source
    assert "e.key==='Escape'" in source
    cockpit = open(os.path.join(REPO, "bin", "cockpit.html")).read()
    assert "/api/cards/interrupt-candidate" in cockpit
    assert "f.contentWindow===e.source" in cockpit


def test_embedded_ttyd_uses_common_loopback_writable_arguments():
    args = serve._ttyd_server_args("/opt/ttyd", 12345)
    assert args == ["/opt/ttyd", "-p", "12345", "-i", "127.0.0.1", "-W"]


def test_embedded_ttyd_defaults_to_dom_with_selection_options(monkeypatch):
    monkeypatch.delenv("STRAY_TTYD_RENDERER", raising=False)
    assert serve._ttyd_terminal_options("card") == [
        "-t", "titleFixed=card",
        "-t", "rendererType=dom",
        "-t", "rightClickSelectsWord=true",
    ]


def test_embedded_ttyd_renderer_can_be_overridden_for_diagnostics(monkeypatch):
    monkeypatch.setenv("STRAY_TTYD_RENDERER", "DOM")
    assert "rendererType=dom" in serve._ttyd_terminal_options("card")

    monkeypatch.setenv("STRAY_TTYD_RENDERER", "not-a-renderer")
    assert "rendererType=dom" in serve._ttyd_terminal_options("card")

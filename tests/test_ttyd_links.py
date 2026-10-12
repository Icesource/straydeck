import importlib.util
import inspect
import os
import json
import re
import subprocess
from types import SimpleNamespace
import urllib.request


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


def test_generated_terminal_script_relays_escape_without_swallowing_input(tmp_path, monkeypatch):
    monkeypatch.setattr(serve, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(serve.shutil, "which", lambda _name: "/fake/ttyd")
    run = subprocess.run
    monkeypatch.setattr(serve.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        stdout="ttyd test", stderr=""))
    monkeypatch.setattr(serve.subprocess, "Popen", lambda *a, **kw: SimpleNamespace(
        terminate=lambda: None))
    monkeypatch.setattr(serve.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: SimpleNamespace(
        read=lambda: b"<html><body></body></html>"))
    generated = serve._ttyd_patched_index()
    assert generated
    monkeypatch.undo()
    scripts = re.findall(r"<script[^>]*>(.*?)</script>",
                         open(generated).read(), re.S)
    # Execute the actual generated JavaScript. Text-presence assertions miss
    # syntax errors that disable every listener in the injected script.
    result = run(["node", "-e", r"""
const vm = require('node:vm');
const assert = require('node:assert/strict');
const scripts = JSON.parse(process.argv[1]);
for (const delayed of [false, true]) {
  const messages = [], pending = [];
  let handler;
  const term = {
    attachCustomKeyEventHandler(fn) { handler = fn; },
    getSelection() { return ''; },
  };
  const window = {
    parent: {postMessage(msg) { messages.push(msg); }},
    addEventListener() {},
  };
  if (!delayed) window.term = term;
  const context = vm.createContext({window, document: {addEventListener() {}},
    setTimeout(fn) { pending.push(fn); }, Date});
  for (const script of scripts) vm.runInContext(script, context);
  if (delayed) {
    assert.equal(handler, undefined);
    window.term = term;
    assert.ok(pending.length);
    pending.shift()();
  }
  assert.equal(typeof handler, 'function');
  assert.equal(handler({type: 'keydown', key: 'a'}), true);
  assert.equal(handler({type: 'keydown', key: 'Escape', ctrlKey: true}), true);
  assert.equal(messages.length, 0);
  assert.equal(handler({type: 'keydown', key: 'Escape'}), true);
  assert.equal(messages.length, 1);
  assert.equal(messages[0].type, 'stray-turn-interrupt-candidate');
  assert.equal(handler({type: 'keyup', key: 'Escape'}), true);
  assert.equal(messages.length, 1);
}
""", json.dumps(scripts)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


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

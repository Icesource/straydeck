import contextlib
import io
import os
import sys


REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "bin"))
os.environ.setdefault("STRAY_NO_BG", "1")

import serve  # noqa: E402


class _FakeRequest:
    def __init__(self, path: str):
        self.path = path
        self.client_address = ("192.168.31.167", 54321)


def _log(path: str, status: int = 200) -> str:
    request = _FakeRequest(path)
    target = path
    with contextlib.redirect_stderr(io.StringIO()) as stderr:
        serve.Handler.log_message(
            request,
            '"%s" %s %s',
            f"GET {target} HTTP/1.1",
            str(status),
            "-",
        )
        return stderr.getvalue()


def test_successful_polling_routes_are_quiet():
    assert _log("/api/data?active_sid=abc&k=secret") == ""
    assert _log("/api/live?k=secret") == ""
    assert _log("/api/reader/resources?card=card%3A%3A1&k=secret") == ""
    assert _log("/api/terminal-tabs?k=secret") == ""
    assert _log("/api/terminals?k=secret") == ""


def test_polling_errors_remain_visible_and_redacted():
    output = _log("/api/data?active_sid=abc&k=secret", 500)
    assert "192.168.31.167" in output
    assert " 500 " in output
    assert "k=<redacted>" in output
    assert "secret" not in output


def test_successful_commands_remain_visible_and_redacted():
    output = _log("/api/lifecycle?action=park&token=secret", 200)
    assert "/api/lifecycle?action=park&token=<redacted>" in output
    assert "secret" not in output


def test_verbose_mode_can_restore_polling_diagnostics(monkeypatch):
    monkeypatch.setattr(serve, "_HTTP_LOG_VERBOSE", True)
    output = _log("/api/data?k=secret", 200)
    assert "/api/data?k=<redacted>" in output
    assert "secret" not in output

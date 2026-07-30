#!/usr/bin/env python3
"""DD-048: legacy import is maintenance-only once SQLite is authoritative."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


REPO = Path(__file__).resolve().parent.parent
BIN = REPO / "bin"
sys.path.insert(0, str(BIN))
import _serve_owner

_spec = importlib.util.spec_from_file_location(
    "serve_import_boundary", BIN / "serve.py",
)
serve = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(serve)


def _handler():
    value = object.__new__(serve.Handler)
    value._reply = lambda status, payload: (status, payload)
    value.path = "/api/control-plane/import"
    return value


class ControlPlaneImportBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="stray-import-boundary-")
        self.cache = Path(self.temp.name)
        self.card_id = "card::import-boundary"
        self.token = "new-import-boundary"
        self.sid = "sid-import-boundary"
        (self.cache / "created-cards.json").write_text(json.dumps({
            self.token: {
                "card_id": self.card_id,
                "sid": self.sid,
                "name": "legacy card",
                "agent": "codex",
                "cwd": "/tmp/import-boundary",
                "created_at": 1,
            },
        }))
        (self.cache / "terminal-tabs.json").write_text(json.dumps({
            "sids": [self.sid],
            "active": self.sid,
        }))

    def tearDown(self):
        self.temp.cleanup()

    def _explicit_import(self):
        result = subprocess.run(
            [
                sys.executable,
                str(BIN / "control-plane.py"),
                "--cache",
                str(self.cache),
                "import",
            ],
            cwd=REPO,
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_explicit_maintenance_cli_still_imports_legacy_state(self):
        result = self._explicit_import()

        self.assertTrue(result["changed"])
        store = serve._control_plane.Store(
            self.cache / "control-plane.sqlite",
        )
        self.assertEqual(store.resolve_card_id(self.token), self.card_id)
        self.assertEqual(store.workbench()["open_card_ids"], [self.card_id])

    def test_startup_initialization_does_not_reopen_tabs_from_legacy_json(self):
        self._explicit_import()
        store = serve._control_plane.Store(
            self.cache / "control-plane.sqlite",
        )
        store.apply_workbench(
            "close",
            self.card_id,
            event_id="newer-sqlite-close",
        )
        before = store.workbench()
        self.assertEqual(before["open_card_ids"], [])

        # Change the legacy fingerprint and ask the normal serve startup
        # boundary to initialize. The compatibility projection still says the
        # Card is open; it must not be read back into SQLite.
        (self.cache / "terminal-tabs.json").write_text(json.dumps({
            "sids": [self.sid],
            "active": self.sid,
            "stale_writer_generation": 2,
        }))
        with mock.patch.object(serve, "CACHE_DIR", self.cache), \
                mock.patch.object(
                    serve._control_plane,
                    "import_legacy",
                    side_effect=AssertionError("startup called legacy import"),
                ):
            ready = serve._control_initialize_startup()

        self.assertTrue(ready["ok"])
        after = store.workbench()
        self.assertEqual(after["open_card_ids"], [])
        self.assertEqual(after["revision"], before["revision"])

    def test_runtime_http_import_is_gone_and_cannot_call_importer(self):
        with mock.patch.object(
                serve._control_plane,
                "import_legacy",
                side_effect=AssertionError("HTTP called legacy import"),
        ):
            status, payload = _handler()._handle_control_plane_import({})

        self.assertEqual(status, 410)
        self.assertFalse(payload["ok"])
        self.assertIn("disabled", payload["error"])
        self.assertIn("control-plane.py", payload["maintenance"])

    def test_maintenance_import_refuses_a_cache_owned_by_live_serve(self):
        lease = _serve_owner.acquire(self.cache)
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    str(BIN / "control-plane.py"),
                    "--cache",
                    str(self.cache),
                    "import",
                ],
                cwd=REPO,
                text=True,
                capture_output=True,
                timeout=15,
            )
        finally:
            lease.close()

        self.assertEqual(result.returncode, 3, result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["ok"])
        self.assertIn("live serve", payload["error"])

    def test_reader_import_refuses_a_cache_owned_by_live_serve(self):
        lease = _serve_owner.acquire(self.cache)
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    str(BIN / "control-plane.py"),
                    "--cache",
                    str(self.cache),
                    "import-reader",
                ],
                cwd=REPO,
                text=True,
                capture_output=True,
                timeout=15,
            )
        finally:
            lease.close()

        self.assertEqual(result.returncode, 3, result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["ok"])
        self.assertIn("live serve", payload["error"])


if __name__ == "__main__":
    unittest.main()

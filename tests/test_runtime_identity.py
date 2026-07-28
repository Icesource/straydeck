"""Release-skew diagnostics for long-running Stray processes."""
from __future__ import annotations

import sys
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))

import _runtime_identity  # noqa: E402


def test_source_identity_changes_when_runtime_source_changes(tmp_path):
    source = tmp_path / "bin" / "serve.py"
    source.parent.mkdir()
    source.write_text("first\n")

    first = _runtime_identity.source_identity(tmp_path)
    same = _runtime_identity.source_identity(tmp_path)
    assert same["source_digest"] == first["source_digest"]

    source.write_text("second\n")
    changed = _runtime_identity.source_identity(tmp_path)
    assert changed["source_digest"] != first["source_digest"]


def test_process_identity_is_explicit_about_pid_release_and_schema():
    identity = _runtime_identity.process_identity(
        REPO, component="serve", schema_supported=2,
    )
    assert identity["component"] == "serve"
    assert identity["pid"] > 0
    assert identity["started_at"].endswith("Z")
    assert len(identity["source_digest"]) == 64
    assert identity["control_plane_schema_supported"] == 2

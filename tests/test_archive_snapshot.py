"""Performance contract for archive data in the ordinary board snapshot."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
os.environ.setdefault("STRAY_NO_BG", "1")
sys.path.insert(0, str(REPO / "bin"))
_spec = importlib.util.spec_from_file_location(
    "serve_archive_snapshot", REPO / "bin" / "serve.py",
)
serve = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(serve)


def _write_archive(root: Path, card_id: str, at: str, sid: str) -> None:
    ws = root / "repo"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / f"{card_id}.json").write_text(json.dumps({
        "archived_at": at,
        "from_workspace": "repo",
        "initiative": {
            "id": card_id,
            "name": card_id,
            "sessions": [sid],
            "tasks": [{"title": "large historical payload", "status": "done"}],
            "artifacts": [{"type": "mr", "title": "historical MR"}],
        },
    }))


def test_board_snapshot_keeps_current_week_and_omits_older_history(
        tmp_path, monkeypatch):
    archive = tmp_path / "archive"
    monkeypatch.setattr(serve, "ARCHIVE_DIR", archive)
    serve._ARCHIVE_CACHE.update(signature=None, records=[], sids=set())
    _write_archive(archive, "card::recent", "2026-07-30T07:18:15Z", "sid-recent")
    _write_archive(archive, "card::old", "2026-07-20T07:18:15Z", "sid-old")

    rows = serve._recent_archive_records(
        datetime(2026, 7, 30, 12, tzinfo=timezone.utc),
    )

    assert [row["init"]["id"] for row in rows] == ["card::recent"]
    # The current-week board row retains its detail data unchanged.
    assert rows[0]["init"]["tasks"][0]["title"] == "large historical payload"
    # Session tombstoning still sees the full archive, not only current week.
    assert serve._archived_sids() == {"sid-recent", "sid-old"}


def test_archive_cache_refreshes_when_workspace_directory_changes(
        tmp_path, monkeypatch):
    archive = tmp_path / "archive"
    monkeypatch.setattr(serve, "ARCHIVE_DIR", archive)
    serve._ARCHIVE_CACHE.update(signature=None, records=[], sids=set())
    _write_archive(archive, "card::one", "2026-07-30T07:18:15Z", "sid-one")
    assert serve._archived_sids() == {"sid-one"}

    _write_archive(archive, "card::two", "2026-07-30T08:18:15Z", "sid-two")

    assert serve._archived_sids() == {"sid-one", "sid-two"}


def test_recent_archive_can_reuse_request_snapshot_without_rescanning(monkeypatch):
    records = [{
        "archived_at": "2026-07-30T08:18:15Z",
        "init": {"id": "card::one", "sessions": ["sid-one"]},
    }]

    def unexpected_scan():
        raise AssertionError("request snapshot must avoid a second tree signature")

    monkeypatch.setattr(serve, "_archive_records", unexpected_scan)
    rows = serve._recent_archive_records(
        datetime(2026, 7, 30, 12, tzinfo=timezone.utc),
        records=records,
    )

    assert rows == records

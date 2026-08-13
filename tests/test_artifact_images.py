import importlib.util
import json
import sys
from pathlib import Path
from urllib.parse import quote


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bin"))

import _artifact_images as images

SPEC = importlib.util.spec_from_file_location("serve_artifact_images", ROOT / "bin" / "serve.py")
serve = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(serve)


def test_session_allowlist_cache_invalidates_with_metadata_revision(tmp_path):
    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    meta = tmp_path / "session.json"
    meta.write_text(json.dumps({"sent_files": [{"paths": [str(first)]}]}))

    assert images.session_artifact_paths(meta) == frozenset({str(first.resolve())})

    meta.write_text(json.dumps({"sent_files": [{"paths": [str(second), str(first)]}]}))
    assert images.session_artifact_paths(meta) == frozenset(
        {str(first.resolve()), str(second.resolve())}
    )


def test_live_sent_files_aggregates_session_aliases_and_keeps_source_scope(tmp_path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    durable = tmp_path / "durable.png"
    current = tmp_path / "current.png"
    missing = tmp_path / "gone.png"
    durable.write_bytes(b"durable")
    current.write_bytes(b"current")
    (sessions / "sid-durable.json").write_text(json.dumps({
        "sent_files": [{
            "caption": "older Conversation",
            "paths": [str(durable), str(missing)],
        }],
    }))
    (sessions / "sid-current.json").write_text(json.dumps({
        "sent_files": [
            {"caption": "duplicate", "paths": [str(durable)]},
            {"caption": "new Conversation", "paths": [str(current)]},
        ],
    }))

    got = images.live_sent_files(
        sessions, ["sid-durable", "sid-current", "sid-current"]
    )

    assert [(row["source_sid"], row["caption"], row["paths"]) for row in got] == [
        ("sid-durable", "older Conversation", [str(durable)]),
        ("sid-current", "new Conversation", [str(current)]),
    ]
    assert got[0]["revisions"][str(durable)] == images.file_revision(durable)


def test_thumbnail_is_derived_once_per_original_revision(tmp_path):
    source = tmp_path / "large.png"
    source.write_bytes(b"large-image-revision-one")
    cache = tmp_path / "thumbs"
    calls = []
    original_renderer = images._render_with_sips

    def fake_renderer(input_path, output_path, max_edge):
        calls.append((input_path, max_edge))
        output_path.write_bytes(b"\xff\xd8\xffsmall-jpeg")
        return True

    images._render_with_sips = fake_renderer
    try:
        first = images.cached_thumbnail(source, cache)
        second = images.cached_thumbnail(source, cache)
        source.write_bytes(b"large-image-revision-two-is-different")
        third = images.cached_thumbnail(source, cache)
    finally:
        images._render_with_sips = original_renderer

    assert first == second
    assert third != first
    assert first.read_bytes().startswith(b"\xff\xd8\xff")
    assert len(calls) == 2


def test_revisioned_thumbnail_request_is_sid_scoped_and_immutable(tmp_path):
    cache = tmp_path / "cache"
    sessions = cache / "sessions"
    sessions.mkdir(parents=True)
    source = tmp_path / "original.png"
    source.write_bytes(b"original-image")
    thumbnail = tmp_path / "thumbnail.jpg"
    thumbnail.write_bytes(b"\xff\xd8\xffthumbnail")
    (sessions / "sid-1.json").write_text(json.dumps({
        "sent_files": [{"paths": [str(source)]}],
    }))
    revision = images.file_revision(source)
    served = {}

    class Request:
        path = (
            "/api/artifact?p=" + quote(str(source))
            + "&sid=sid-1&thumb=1&v=" + quote(revision or "")
        )

        def _reply(self, status, body):
            served["error"] = (status, body)

        def _artifact_allowlist(self):
            raise AssertionError("sid-scoped requests must not scan every Session")

        def _serve_file(self, path, content_type=None, cache_control="no-store"):
            served.update({
                "path": Path(path),
                "content_type": content_type,
                "cache_control": cache_control,
            })

    original_cache = serve.CACHE_DIR
    original_thumbnail = serve._artifact_images.cached_thumbnail
    serve.CACHE_DIR = cache
    serve._artifact_images.cached_thumbnail = lambda source, cache_dir: thumbnail
    try:
        serve.Handler._handle_artifact(Request())
    finally:
        serve.CACHE_DIR = original_cache
        serve._artifact_images.cached_thumbnail = original_thumbnail

    assert "error" not in served
    assert served["path"] == thumbnail
    assert served["content_type"] == "image/jpeg"
    assert served["cache_control"] == "private, max-age=31536000, immutable"

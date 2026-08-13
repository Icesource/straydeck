"""Bounded derived thumbnails and revision metadata for session images.

The original files remain the source of truth.  This module only owns a
deletable cache of small JPEG previews plus revision-keyed read caches; it does
not decide whether a browser may access a path.
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path


THUMBNAIL_EDGE = 320
THUMBNAIL_MAX_FILES = 512
THUMBNAIL_MAX_BYTES = 64 * 1024 * 1024
_THUMBNAIL_LOCK = threading.Lock()


def file_revision(path: os.PathLike[str] | str) -> str | None:
    """Return a URL-safe identity for the current bytes of ``path``."""
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    if not Path(path).is_file():
        return None
    return f"{stat.st_mtime_ns:x}-{stat.st_size:x}"


@functools.lru_cache(maxsize=512)
def _session_paths_for_revision(
    meta_path: str, mtime_ns: int, size: int,
) -> frozenset[str]:
    del mtime_ns, size  # values intentionally participate in the cache key
    try:
        entries = json.loads(Path(meta_path).read_text()).get("sent_files") or []
    except (OSError, ValueError, TypeError):
        return frozenset()
    paths = set()
    for entry in entries:
        for path in entry.get("paths") or []:
            if isinstance(path, str) and path.strip():
                paths.add(os.path.realpath(path))
    return frozenset(paths)


def session_artifact_paths(meta_path: os.PathLike[str] | str) -> frozenset[str]:
    """Return one Session's allowlisted paths, cached by its file revision."""
    meta = Path(meta_path)
    try:
        stat = meta.stat()
    except OSError:
        return frozenset()
    return _session_paths_for_revision(str(meta.resolve()), stat.st_mtime_ns, stat.st_size)


def live_sent_files(
    session_dir: os.PathLike[str] | str,
    session_ids: list[str] | tuple[str, ...],
) -> list[dict]:
    """Collect one Card's live SendUserFile evidence across Session aliases.

    DD-059 makes the Card the stable work identity while resume and ``/clear``
    can rotate the raw Session id.  Extraction remains deliberately
    per-Session, so this read model joins those small metadata files without
    changing their ownership.  Every returned entry keeps ``source_sid``: the
    artifact endpoint can therefore enforce the exact originating Session's
    allowlist instead of widening access to every file owned by the Card.
    """
    directory = Path(session_dir)
    live: list[dict] = []
    seen_paths: set[str] = set()
    for sid in dict.fromkeys(str(value) for value in session_ids if value):
        try:
            metadata = json.loads((directory / f"{sid}.json").read_text())
            entries = metadata.get("sent_files") or [] if isinstance(metadata, dict) else []
        except (OSError, ValueError, TypeError):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            paths = []
            revisions = {}
            for raw_path in entry.get("paths") or []:
                if not isinstance(raw_path, str) or not raw_path.strip():
                    continue
                real_path = os.path.realpath(raw_path)
                if real_path in seen_paths or not os.path.isfile(real_path):
                    continue
                revision = file_revision(real_path)
                if revision is None:
                    continue
                seen_paths.add(real_path)
                paths.append(raw_path)
                revisions[raw_path] = revision
            if paths:
                live.append({
                    **entry,
                    "paths": paths,
                    "revisions": revisions,
                    "source_sid": sid,
                })
    return live


def _render_with_sips(source: Path, target: Path, max_edge: int) -> bool:
    sips = shutil.which("sips")
    if not sips:
        return False
    try:
        result = subprocess.run(
            [
                sips, "-s", "format", "jpeg", "-s", "formatOptions", "72",
                "-Z", str(max_edge), str(source), "--out", str(target),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    try:
        return result.returncode == 0 and target.stat().st_size > 0
    except OSError:
        return False


def _prune(directory: Path, keep: Path) -> None:
    try:
        files = [path for path in directory.iterdir() if path.is_file()]
        records = sorted(
            ((path.stat().st_mtime_ns, path.stat().st_size, path) for path in files),
            key=lambda item: item[0],
        )
    except OSError:
        return
    total = sum(size for _, size, _ in records)
    while records and (len(records) > THUMBNAIL_MAX_FILES or total > THUMBNAIL_MAX_BYTES):
        victim = next((item for item in records if item[2] != keep), None)
        if victim is None:
            break
        _, size, path = victim
        records.remove(victim)
        try:
            path.unlink()
            total -= size
        except OSError:
            pass


def cached_thumbnail(
    source: os.PathLike[str] | str,
    cache_dir: os.PathLike[str] | str,
    max_edge: int = THUMBNAIL_EDGE,
) -> Path | None:
    """Return a small cached JPEG, or ``None`` when this host cannot render it."""
    original = Path(source)
    revision = file_revision(original)
    if revision is None:
        return None
    key = hashlib.sha256(
        f"{original.resolve()}\0{revision}\0{max_edge}\0jpeg72".encode()
    ).hexdigest()
    directory = Path(cache_dir)
    target = directory / f"{key}.jpg"
    if target.is_file():
        return target

    # Serialize cache misses so a card with many images cannot fan out dozens
    # of heavyweight CoreGraphics/sips conversions at once.
    with _THUMBNAIL_LOCK:
        if target.is_file():
            return target
        directory.mkdir(parents=True, exist_ok=True)
        temporary = directory / f".{key}.{os.getpid()}.tmp.jpg"
        try:
            if not _render_with_sips(original, temporary, max_edge):
                return None
            temporary.chmod(0o600)
            temporary.replace(target)
            _prune(directory, target)
            return target
        finally:
            try:
                temporary.unlink()
            except OSError:
                pass

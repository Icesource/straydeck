"""Process-lifetime ownership for one Stray runtime cache.

Different HTTP ports are not isolated Stray instances when they share the same
cache directory: they also share terminal registries, the control-plane
database and derived files. Two ``serve.py`` processes against that directory
would each run lifecycle reapers from a different in-memory snapshot and could
kill the other process's live ttyd adapters.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import IO

try:
    import fcntl
except ImportError:  # pragma: no cover - Stray serve currently targets POSIX
    fcntl = None  # type: ignore[assignment]


class ServeOwnerBusy(RuntimeError):
    """Another serve process already owns this cache directory."""


@dataclass
class ServeOwnerLease:
    path: Path
    handle: IO[str]

    def owned_by_current_process(self) -> bool:
        """Whether this still-open lease describes the current process."""
        if self.handle.closed:
            return False
        try:
            self.handle.flush()
            self.handle.seek(0)
            identity = json.load(self.handle)
            return (
                int(identity.get("pid") or 0) == os.getpid()
                and Path(identity.get("cache_dir") or "").resolve()
                == self.path.parent.parent.resolve()
            )
        except (OSError, ValueError, TypeError):
            return False

    def close(self) -> None:
        if self.handle.closed:
            return
        if fcntl is not None:
            fcntl.flock(self.handle, fcntl.LOCK_UN)
        self.handle.close()


def acquire(cache_dir: Path) -> ServeOwnerLease:
    """Acquire a non-blocking owner lease and retain it for the server lifetime."""
    lock_dir = Path(cache_dir) / ".locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    path = lock_dir / "serve-owner.lock"
    handle = path.open("a+", encoding="utf-8")

    if fcntl is not None:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError) as error:
            handle.seek(0)
            owner = handle.read().strip()
            handle.close()
            detail = f" owner={owner}" if owner else ""
            raise ServeOwnerBusy(
                f"another stray serve process owns {cache_dir}.{detail}"
            ) from error

    identity = {
        "pid": os.getpid(),
        "started_at": datetime.now(timezone.utc).isoformat(),
        "cache_dir": str(Path(cache_dir).resolve()),
    }
    handle.seek(0)
    handle.truncate()
    json.dump(identity, handle, ensure_ascii=False, sort_keys=True)
    handle.write("\n")
    handle.flush()
    os.fsync(handle.fileno())
    return ServeOwnerLease(path=path, handle=handle)

"""Shared exact Agent Driver identity primitives.

Keep this module stdlib-only and cheap to import: synchronous Hooks and the
serve-owned migration/drain paths must derive the same Runtime nonce without
coupling the version-neutral Hook inbox to the SQLite control-plane module.
"""
from __future__ import annotations

import hashlib


def exact_runtime_nonce(*, generation: int, agent: str, driver_pid: int,
                        driver_started_at: str, holder_id: str) -> str:
    """Return one deterministic nonce for a Driver/holder process instance."""
    identity = "\0".join((
        str(int(generation)), str(agent or "").lower(), str(int(driver_pid)),
        str(driver_started_at or ""), str(holder_id or ""),
    ))
    return "exact::" + hashlib.sha256(identity.encode("utf-8")).hexdigest()

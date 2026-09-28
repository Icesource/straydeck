#!/usr/bin/env python3
"""Single-process runtime for high-frequency Agent hooks.

UserPromptSubmit is an input-critical path: the Agent does not receive the
prompt until every synchronous hook returns.  The former shell wrapper spawned
three Python interpreters (live state, sub-card context, resource context), so
normal interpreter and filesystem pressure became several seconds of typing
latency.  This module decodes stdin once and calls the three existing owners in
one process.

No network, AI, full JSONL extraction or repository scan belongs here.
SessionStart/Stop may schedule those jobs through ``refresh-bg.sh`` after the
minimal Attention inbox append has completed.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from pathlib import Path


_PHYSICAL_ROOT = Path(__file__).resolve().parent.parent
if os.environ.get("STRAY_REPO_ROOT"):
    REPO_ROOT = Path(os.environ["STRAY_REPO_ROOT"])
elif (_PHYSICAL_ROOT / ".git").is_dir():
    # Normal/main checkout: resolve without spawning git.  Codex invokes this
    # Python entrypoint directly (unlike Claude's shell wrapper), so exporting
    # the answer here prevents every dynamically loaded owner from resolving
    # the same root again.
    REPO_ROOT = _PHYSICAL_ROOT
    os.environ["STRAY_REPO_ROOT"] = str(REPO_ROOT)
else:
    # Linked worktree: pay for the canonical git lookup once, then share it
    # with live-state/subcard/resource imports through the environment.
    physical_bin = _PHYSICAL_ROOT / "bin"
    if str(physical_bin) not in sys.path:
        sys.path.insert(0, str(physical_bin))
    try:
        from _repo_root import repo_root
        REPO_ROOT = repo_root(_PHYSICAL_ROOT)
    except Exception:
        REPO_ROOT = _PHYSICAL_ROOT
    os.environ["STRAY_REPO_ROOT"] = str(REPO_ROOT)
BIN_DIR = REPO_ROOT / "bin"
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

_MODULES: dict[str, object] = {}


def _load(name: str, filename: str):
    module = _MODULES.get(name)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(name, BIN_DIR / filename)
    if spec is None or spec.loader is None:
        raise ImportError(filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    _MODULES[name] = module
    return module


def decode(raw: str) -> dict:
    try:
        payload = json.loads(raw or "{}")
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _record_slow(elapsed_ms: float, event: str, agent: str) -> None:
    """Best-effort slow-hook evidence; quiet hooks pay no logging I/O."""
    threshold = float(os.environ.get("STRAY_HOOK_SLOW_MS") or "500")
    if elapsed_ms < threshold:
        return
    try:
        cache = Path(os.environ.get("STRAY_CACHE_DIR") or (REPO_ROOT / "cache"))
        path = cache / "hook-performance.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(json.dumps({
                "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "event": event,
                "agent": agent,
                "elapsed_ms": round(elapsed_ms, 1),
            }, ensure_ascii=False) + "\n")
    except Exception:
        pass


def dispatch(payload: dict, agent: str = "claude") -> list[str]:
    """Apply one hook payload and return context blocks for prompt submission.

    Every owner is failure-isolated: telemetry/context enrichment must never
    reject a user prompt.  Context is returned as data so Claude and Codex can
    format their different hook response protocols without spawning children.
    """
    started = time.perf_counter()
    event = payload.get("hook_event_name") or payload.get("source") or ""
    contexts: list[str] = []
    try:
        _load("_stray_live_state", "live-state.py").record_payload(payload, agent)
    except Exception:
        pass
    if event == "UserPromptSubmit" and not os.environ.get("STRAY_FORK_ID"):
        # DD-058: Delivery Map is a human-facing derived view. The former resource
        # context re-injected up to 20 artifacts every three turns and caused
        # unbounded transcript/token growth.  Agents can query the map or the
        # Provider on demand; only parent/sub-card coordination remains here.
        for name, filename in (("_stray_subcard_context", "subcard-context.py"),):
            try:
                text = _load(name, filename).context_for_payload(payload)
                if text:
                    contexts.append(text)
            except Exception:
                pass
    _record_slow((time.perf_counter() - started) * 1000, event, agent)
    return contexts


def dispatch_lifecycle(payload: dict, agent: str = "claude") -> str:
    """Record location + Attention envelope in one interpreter for lifecycle hooks."""
    started = time.perf_counter()
    event = payload.get("hook_event_name") or payload.get("source") or ""
    sid = ""
    try:
        sid = _load(
            "_stray_record_location", "record-location.py"
        ).record_payload(payload)
    except Exception:
        pass
    try:
        _load("_stray_live_state", "live-state.py").record_payload(payload, agent)
    except Exception:
        pass
    _record_slow((time.perf_counter() - started) * 1000, event, agent)
    return sid

"""Version-neutral Attention hook inbox and read projection.

Agent hooks are short-lived and may execute a newer checkout than the
long-running ``serve.py`` process.  They therefore write only small, atomic
v1 envelopes here.  The serve process drains those envelopes with its own
loaded control-plane schema and is the sole SQLite Attention writer.

The read helper deliberately opens SQLite read-only and never initializes or
migrates it, so it is safe on the synchronous UserPromptSubmit path.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from _driver_identity import exact_runtime_nonce


INBOX_VERSION = 1
UNRESOLVED_TTL_SECS = 24 * 60 * 60
CODEX_STOP_SETTLE_SECS = 3.0
CODEX_STOP_CONFIRM_SECS = 15.0
CODEX_STOP_RETRY_SECS = 1.0
CODEX_HISTORICAL_ALIAS_CONFIRM_SECS = 3.0
CODEX_TASK_TAIL_BYTES = 1024 * 1024
_CODEX_TASK_STATE_CACHE: dict[tuple[str, int, int, str], str | None] = {}
_CODEX_LATEST_TASK_CACHE: dict[str, dict[str, Any]] = {}

STATUS_TO_PHASE = {
    "needs_you": "needs_user",
    "done": "done_unread",
    "done_unread": "done_unread",
}
PHASE_TO_STATUS = {
    "needs_user": "needs_you",
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _event_filename(event_id: str) -> str:
    digest = hashlib.sha256(event_id.encode("utf-8")).hexdigest()
    return digest + ".json"


def enqueue(cache_dir: os.PathLike[str] | str, *, sid: str, agent: str,
            event: str, status: str, reason: str | None = None,
            session_source: str = "",
            cwd: str = "", launch_token: str = "",
            card_id: str = "", attempt_id: str = "",
            generation: int | None = None,
            transcript_path: str = "", turn_id: str = "",
            holder_pane: str = "", driver_pid: int | None = None,
            driver_pgid: int | None = None,
            event_id: str | None = None, observed_at: str | None = None) -> str:
    """Atomically enqueue one normalized Agent event.

    The directory spool avoids lost updates between concurrent hooks.  A stable
    event id replaces the same pending file; once consumed, SQLite's unique
    event id still makes a later retry a no-op.
    """
    phase = STATUS_TO_PHASE.get(status, status)
    eid = event_id or "hook::attention::" + str(uuid.uuid4())
    envelope = {
        "version": INBOX_VERSION,
        "event_id": eid,
        "sid": str(sid),
        "agent": str(agent or "claude"),
        "event": str(event or ""),
        "phase": str(phase),
        "reason": reason,
        "session_source": str(session_source or ""),
        "cwd": str(cwd or ""),
        "launch_token": str(launch_token or ""),
        "card_id": str(card_id or ""),
        "attempt_id": str(attempt_id or ""),
        "generation": int(generation) if generation is not None else None,
        "transcript_path": str(transcript_path or ""),
        "turn_id": str(turn_id or ""),
        "holder_pane": str(holder_pane or ""),
        "driver_pid": int(driver_pid) if driver_pid is not None else None,
        "driver_pgid": int(driver_pgid) if driver_pgid is not None else None,
        "observed_at": str(observed_at or _now()),
    }
    pending = Path(cache_dir) / "hook-inbox" / "attention" / "pending"
    pending.mkdir(parents=True, exist_ok=True)
    staging = pending.parent / "staging"
    staging.mkdir(parents=True, exist_ok=True)
    target = pending / _event_filename(eid)
    # The serve owner uses the pending directory mtime as its cheap generation
    # signal. Creating the temporary file inside that directory lets it observe
    # a new generation before the final JSON exists, then miss the atomic rename
    # on filesystems with coarse directory timestamps. Stage beside ``pending``
    # so its only mutation is the publish itself.
    fd, tmp = tempfile.mkstemp(
        prefix=".attention-", suffix=".tmp", dir=str(staging),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(envelope, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return eid


def _event_epoch(envelope: dict[str, Any]) -> float:
    try:
        return datetime.fromisoformat(
            str(envelope.get("observed_at") or "").replace("Z", "+00:00")
        ).timestamp()
    except (TypeError, ValueError):
        return time.time()


def _codex_boundary(line: str, wanted: str = "") -> str | None:
    if '"type":"event_msg"' not in line and '"type": "event_msg"' not in line:
        return None
    try:
        row = json.loads(line)
    except (TypeError, json.JSONDecodeError):
        return None
    if row.get("type") != "event_msg":
        return None
    payload = row.get("payload") or {}
    state = {
        "task_started": "running",
        "task_complete": "complete",
        "turn_aborted": "aborted",
    }.get(str(payload.get("type") or ""))
    if not state:
        return None
    if wanted and str(payload.get("turn_id") or "") != wanted:
        return None
    if state == "complete" and payload.get("error"):
        return "failed"
    return state


def _complete_jsonl_size(path: str, size: int) -> int:
    """Byte offset immediately after the last complete JSONL row."""
    if size <= 0:
        return 0
    position = size
    try:
        with open(path, "rb") as handle:
            while position > 0:
                start = max(0, position - 65536)
                handle.seek(start)
                block = handle.read(position - start)
                newline = block.rfind(b"\n")
                if newline >= 0:
                    return start + newline + 1
                position = start
    except OSError:
        return 0
    return 0


def _latest_codex_boundary(path: str, complete_size: int) -> str | None:
    """Search backward once for the newest complete task boundary."""
    position = complete_size
    carry = b""
    try:
        with open(path, "rb") as handle:
            while position > 0:
                start = max(0, position - CODEX_TASK_TAIL_BYTES)
                handle.seek(start)
                data = handle.read(position - start) + carry
                lines = data.split(b"\n")
                carry = lines[0]
                for raw in reversed(lines[1:]):
                    state = _codex_boundary(raw.decode("utf-8", "replace"))
                    if state:
                        return state
                position = start
            return _codex_boundary(carry.decode("utf-8", "replace"))
    except OSError:
        return None


def _latest_codex_task_state(path: str, size: int) -> str | None:
    """Read the latest boundary once, then parse only newly appended rows."""
    complete_size = _complete_jsonl_size(path, size)
    cached = _CODEX_LATEST_TASK_CACHE.get(path)
    if cached and complete_size >= int(cached.get("offset") or 0):
        offset = int(cached.get("offset") or 0)
        state = cached.get("state")
        if complete_size == offset:
            return state
        try:
            with open(path, "rb") as handle:
                handle.seek(offset)
                appended = handle.read(complete_size - offset).decode(
                    "utf-8", "replace"
                )
        except OSError:
            return state
        for line in appended.splitlines():
            boundary = _codex_boundary(line)
            if boundary:
                state = boundary
    else:
        state = _latest_codex_boundary(path, complete_size)
    if len(_CODEX_LATEST_TASK_CACHE) >= 256:
        _CODEX_LATEST_TASK_CACHE.clear()
    _CODEX_LATEST_TASK_CACHE[path] = {
        "offset": complete_size,
        "state": state,
    }
    return state


def codex_task_state(transcript_path: os.PathLike[str] | str,
                     turn_id: str | None = None) -> str | None:
    """Return the latest Codex task boundary from a bounded rollout tail.

    ``Stop`` runs before Codex appends ``task_complete`` and can also run at an
    intermediate agentic boundary.  The hook therefore cannot decide whether
    a turn is actually over.  The long-lived serve owner checks the durable
    rollout a moment later.  Exact-turn checks require a matching ``turn_id``;
    presentation repair without one finds the latest boundary backward once,
    then parses only appended complete JSONL rows. Exact-turn confirmation is
    bounded to the final MiB because its terminal boundary is necessarily new.
    """
    path = str(transcript_path or "")
    if not path:
        return None
    try:
        stat = os.stat(path)
        size = stat.st_size
        if not turn_id:
            return _latest_codex_task_state(path, size)
        cache_key = (path, size, stat.st_mtime_ns, str(turn_id or ""))
        if cache_key in _CODEX_TASK_STATE_CACHE:
            return _CODEX_TASK_STATE_CACHE[cache_key]
        with open(path, "rb") as handle:
            if size > CODEX_TASK_TAIL_BYTES:
                handle.seek(-CODEX_TASK_TAIL_BYTES, os.SEEK_END)
                handle.readline()
            tail = handle.read().decode("utf-8", "replace")
    except OSError:
        return None
    wanted = str(turn_id or "")
    state = None
    for line in tail.splitlines():
        boundary = _codex_boundary(line, wanted)
        if boundary:
            state = boundary
    if len(_CODEX_TASK_STATE_CACHE) >= 512:
        _CODEX_TASK_STATE_CACHE.clear()
    _CODEX_TASK_STATE_CACHE[cache_key] = state
    return state


def _reject(path: Path, envelope: dict[str, Any], detail: str) -> None:
    rejected = path.parent.parent / "rejected"
    rejected.mkdir(parents=True, exist_ok=True)
    envelope = {**envelope, "rejected_at": _now(), "rejection": detail}
    target = rejected / path.name
    target.write_text(
        json.dumps(envelope, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    path.unlink(missing_ok=True)


def reconcile_codex_turn(store, card: dict[str, Any]) -> dict[str, Any]:
    """A refresh command may recover a missing Stop from its exact Turn."""
    turn_id = card.get("activity_turn_id")
    runtime_id = card.get("activity_runtime_id")
    if card.get("agent") != "codex" or not turn_id or not runtime_id:
        return card
    conversation = next((row for row in card.get("conversations", [])
                         if row["id"] == card.get("current_conversation_id")), {})
    boundary = codex_task_state(conversation.get("transcript_path"), turn_id)
    event = {"complete": "TurnCompleted", "failed": "TurnFailed",
             "aborted": "TurnInterrupted"}.get(boundary)
    if not event:
        return card
    store.apply_lifecycle(
        card["id"], event, runtime_id=runtime_id, turn_id=turn_id,
        expected_generation=card["generation"], expected_revision=card["revision"],
        event_id=f"refresh-boundary::{runtime_id}::{turn_id}::{boundary}",
    )
    return store.card(card["id"])


def _system_tab_disposition(
    envelope: dict[str, Any], *,
    current_session_id: str = "",
    transcript_resolver: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Reduce one exact-holder non-Card Hook without inventing Card state."""
    phase = str(envelope.get("phase") or "")
    event = str(envelope.get("event") or "")
    agent = str(envelope.get("agent") or "")
    alias = _codex_historical_alias_disposition(
        envelope, {"current_session_id": current_session_id},
        transcript_resolver=transcript_resolver,
    )
    if alias is not None:
        if alias["action"] != "allow":
            return {**alias, "reason": "unconfirmed_alias"}
        envelope = {**envelope, "transcript_path": alias["transcript_path"]}
    if agent == "codex" and event == "Stop":
        age = time.time() - _event_epoch(envelope)
        settle_remaining = CODEX_STOP_SETTLE_SECS - age
        if settle_remaining > 0:
            return {"action": "defer", "retry_after": settle_remaining}
        transcript_path = str(envelope.get("transcript_path") or "")
        if not transcript_path and transcript_resolver is not None:
            try:
                transcript_path = str(
                    transcript_resolver(str(envelope.get("sid") or "")) or ""
                )
            except Exception:
                transcript_path = ""
        terminal_state = codex_task_state(
            transcript_path, str(envelope.get("turn_id") or "") or None,
        )
        if terminal_state == "complete":
            return {"action": "record", "phase": "done_unread", "reason": None}
        if terminal_state in {"aborted", "failed"}:
            return {
                "action": "record", "phase": "needs_user",
                "reason": "turn_failed" if terminal_state == "failed" else "interrupted",
            }
        confirm_remaining = CODEX_STOP_CONFIRM_SECS - age
        if confirm_remaining > 0:
            return {
                "action": "defer",
                "retry_after": min(CODEX_STOP_RETRY_SECS, confirm_remaining),
            }
        return {"action": "ignore"}
    if phase in {"running", "needs_user", "done_unread"}:
        return {
            "action": "record", "phase": phase,
            "reason": envelope.get("reason"),
        }
    if phase == "error":
        return {
            "action": "record", "phase": "needs_user",
            "reason": envelope.get("reason") or "error",
        }
    # SessionStart/SessionEnd remain identity/audit evidence. In particular,
    # neither is allowed to manufacture a user-visible idle transition.
    return {"action": "ignore"}


def _codex_historical_alias_disposition(
    envelope: dict[str, Any], card: dict[str, Any], *,
    transcript_resolver: Callable[[str], str | None] | None = None,
) -> dict[str, Any] | None:
    """Keep a raw historical Codex SID from owning the current Card Turn.

    Codex 0.150+ may run hidden system/helper threads through the same exact
    foreground Driver as the user conversation.  Their Hooks carry a fresh raw
    SID and turn id, but no rollout.  Holder proof therefore cannot distinguish
    them from a resumed alias by itself.  Only an exact turn boundary in the
    Card's canonical rollout lets such an alias affect current Attention.
    """
    if (str(envelope.get("agent") or "") != "codex"
            or str(envelope.get("event") or "") not in {
                "UserPromptSubmit", "Stop",
            }
            or str(envelope.get("transcript_path") or "")):
        return None
    sid = str(envelope.get("sid") or "")
    current_sid = str(card.get("current_session_id") or "")
    if not current_sid or sid == current_sid:
        return None

    transcript_path = ""
    if transcript_resolver is not None:
        try:
            transcript_path = str(transcript_resolver(sid) or "")
        except Exception:
            transcript_path = ""
    turn_id = str(envelope.get("turn_id") or "")
    # A missing turn id must not turn the rollout's unrelated latest boundary
    # into authority for this external alias.
    terminal_state = (
        codex_task_state(transcript_path, turn_id)
        if transcript_path and turn_id else None
    )
    event = str(envelope.get("event") or "")
    confirmed = (
        event == "UserPromptSubmit" and terminal_state == "running"
    ) or (
        event == "Stop" and terminal_state in {"complete", "aborted", "failed"}
    )
    if confirmed:
        return {
            "action": "allow",
            "transcript_path": transcript_path,
            "terminal_state": terminal_state,
        }

    confirm_remaining = CODEX_HISTORICAL_ALIAS_CONFIRM_SECS - (
        time.time() - _event_epoch(envelope)
    )
    if confirm_remaining > 0:
        return {
            "action": "defer",
            "retry_after": min(CODEX_STOP_RETRY_SECS, confirm_remaining),
            "terminal_state": terminal_state,
        }
    return {
        "action": "ignore",
        "transcript_path": transcript_path,
        "terminal_state": terminal_state,
    }


def drain(cache_dir: os.PathLike[str] | str, store, *, limit: int = 256,
          skip_files: Iterable[str] | None = None,
          identity_resolver: Callable[[dict[str, Any]], dict[str, Any] | None]
          | None = None,
          transcript_resolver: Callable[[str], str | None] | None = None,
          auxiliary_handler=None,
          ) -> dict[str, Any]:
    """Apply pending envelopes through the serve-owned Store.

    Unbound fresh SessionStart/turn facts remain pending until identity arrives.
    Old unresolved or malformed facts move to ``rejected`` instead of spinning
    forever.  A crash after SQLite commit but before unlink is harmless because
    ``events.event_id`` is unique.

    ``skip_files`` is an owner-provided, process-local retry gate.  The inbox can
    legitimately contain facts for Agent sessions which have not become Stray
    Cards yet.  Returning their filenames lets the long-lived serve owner defer
    those files without either rewriting the version-neutral envelope or
    starving newer, already-bound events behind the batch limit.
    """
    pending = Path(cache_dir) / "hook-inbox" / "attention" / "pending"
    result: dict[str, Any] = {
        "applied": 0, "deduplicated": 0, "deferred": 0,
        "rejected": 0, "changed_sids": [],
        "_processed": 0, "_deferred_files": [], "_retry_after": None,
    }
    if not pending.is_dir():
        return result
    skipped = set(str(name) for name in (skip_files or ()))
    changed: list[str] = []
    candidates = (
        path for path in sorted(pending.glob("*.json"))
        if path.name not in skipped
    )
    for path in list(candidates)[:max(1, int(limit))]:
        result["_processed"] += 1
        envelope: dict[str, Any] = {}
        try:
            envelope = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(envelope, dict):
                raise ValueError("envelope is not an object")
            if int(envelope.get("version") or 0) != INBOX_VERSION:
                _reject(path, envelope, "unsupported inbox version")
                result["rejected"] += 1
                continue
            sid = str(envelope.get("sid") or "")
            phase = str(envelope.get("phase") or "")
            event = str(envelope.get("event") or "")
            event_id = str(envelope.get("event_id") or "")
            token = str(envelope.get("launch_token") or "")
            session_source = str(envelope.get("session_source") or "")
            if not sid or not phase or not event_id:
                raise ValueError("missing sid, phase or event_id")

            card_id = store.card_for_sid(sid)
            declared_card_id = str(envelope.get("card_id") or "")
            resolved: dict[str, Any] = {}
            if identity_resolver is not None:
                resolved = identity_resolver(envelope) or {}
                if resolved.get("kind") == "fork":
                    if not auxiliary_handler or card_id or declared_card_id:
                        raise ValueError("auxiliary Hook cannot own a Card Driver")
                    disposition = auxiliary_handler(envelope, resolved)
                    if disposition.get("action") == "defer":
                        result["deferred"] += 1
                        result["_deferred_files"].append(path.name)
                        result["_retry_after"] = min(float(result["_retry_after"] or 1), float(disposition.get("retry_after") or 1))
                        continue
                    path.unlink(missing_ok=True)
                    result["applied"] += 1
                    continue
                if resolved.get("kind") == "chat":
                    if (resolved.get("proof") != "current_holder"
                            or card_id or declared_card_id):
                        _reject(
                            path, envelope,
                            "chat hook is not from the current exact non-Card driver",
                        )
                        result["rejected"] += 1
                        continue
                    tab_ref = str(resolved.get("tab_ref") or "")
                    if tab_ref not in {"chat::claude", "chat::codex"}:
                        raise ValueError("resolved chat hook has no typed tab identity")
                    activity_sid = str(resolved.get("session_id") or sid)
                    disposition = _system_tab_disposition(
                        envelope, current_session_id=activity_sid,
                        transcript_resolver=transcript_resolver,
                    )
                    if disposition.get("action") == "defer":
                        result["deferred"] += 1
                        result["_deferred_files"].append(path.name)
                        retry_after = float(disposition.get("retry_after") or 0)
                        current_retry = result.get("_retry_after")
                        result["_retry_after"] = (
                            retry_after if current_retry is None
                            else min(float(current_retry), retry_after)
                        )
                        continue
                    changed_row = False
                    if disposition.get("action") == "record":
                        changed_row = bool(
                            store.record_system_tab_activity(
                                tab_ref=tab_ref, session_id=activity_sid,
                                phase=str(disposition["phase"]),
                                reason=disposition.get("reason"),
                                observed_at=str(
                                    envelope.get("observed_at") or _now()
                                ),
                                event_id=event_id + "::system-tab-activity",
                            )
                        )
                    else:
                        store.record_system_tab_hook_ignored(
                            tab_ref=tab_ref, sid=sid, hook_event=event,
                            turn_id=envelope.get("turn_id"),
                            reason=disposition.get("reason"),
                            observed_at=envelope.get("observed_at"),
                            event_id=event_id + "::system-tab-ignored",
                        )
                    path.unlink(missing_ok=True)
                    if changed_row:
                        result["applied"] += 1
                        changed.append(activity_sid)
                    else:
                        result["deduplicated"] += 1
                    continue
                resolved_card_id = str(resolved.get("card_id") or "")
                # Every event allowed to affect an existing Card must prove the
                # exact current foreground Driver, not merely repeat a known
                # SID or inherited STRAY_CARD_ID.  Unbound external histories
                # may remain pending, but a claimed Card without proof is a
                # terminal quarantine event rather than a retry candidate.
                claimed_card_id = card_id or declared_card_id
                if claimed_card_id and (
                        resolved.get("proof") != "current_holder"
                        or resolved_card_id != claimed_card_id):
                    _reject(path, envelope, "hook is not from the current exact driver")
                    result["rejected"] += 1
                    continue
            bound_this_event = False
            if not card_id:
                resolved_card_id = str(resolved.get("card_id") or "")
                if (declared_card_id and resolved_card_id
                        and declared_card_id != resolved_card_id):
                    raise ValueError("hook Card identity disagrees with current holder")
                # Without a RuntimeIdentityGuard this function remains usable
                # by isolated model tests and offline replay.  The live serve
                # always supplies the guard, so declared environment identity
                # is never sufficient there.
                candidate_card_id = resolved_card_id or (
                    declared_card_id if identity_resolver is None else ""
                )
                holder_proven = resolved.get("proof") == "current_holder"
                if not candidate_card_id and event == "SessionStart" and token:
                    token_card = store.card_for_token(token) or ""
                    if identity_resolver is None:
                        candidate_card_id = token_card
                if candidate_card_id:
                    state = store.public_state(candidate_card_id) or {}
                    card = state.get("card") or {}
                    attempt = state.get("attempt") or {}
                    current_sid = str(card.get("current_session_id") or "")
                    generation_raw = (
                        resolved.get("generation")
                        if resolved.get("generation") is not None
                        else envelope.get("generation")
                    )
                    expected_generation = (
                        int(generation_raw)
                        if generation_raw is not None
                        else int(card.get("generation") or 0)
                    )
                    # STRAY_* variables are inherited by child workers. A
                    # declared Card alone may bind the first launch-token SID,
                    # but replacing an existing live Session requires exact
                    # foreground-holder proof from the serve owner. This also
                    # lets a missed SessionStart recover on UserPromptSubmit.
                    initial_token_bind = bool(
                        identity_resolver is None
                        and
                        event == "SessionStart" and not current_sid and token
                        and attempt.get("token") == token
                    )
                    if holder_proven or initial_token_bind:
                        bind_token = token if initial_token_bind else None
                        # SessionStart.source is upstream identity evidence. In
                        # particular, /clear creates a fresh Session inside the
                        # same Card/holder; treating it as resume lets the new
                        # context inherit the previous transcript and status.
                        # Upstream Codex reports ``startup`` again when an
                        # existing holder is resumed/reconnected.  Once a Card
                        # already owns a Session, a newly proven SID is a
                        # rollover, never a second birth of the Card.  Preserve
                        # the one explicit context boundary (clear); normalize
                        # every other replacement to resume unless the hook
                        # explicitly identified a compact.
                        if session_source == "clear":
                            source = "clear"
                        elif current_sid:
                            source = (
                                "compact" if session_source == "compact"
                                else "resume"
                            )
                        else:
                            source = session_source or "startup"
                        card_id = candidate_card_id
                        store.bind_session(
                            sid=sid,
                            agent=str(envelope.get("agent") or "claude"),
                            source=source,
                            card_id=card_id,
                            launch_token=bind_token,
                            expected_generation=expected_generation,
                            transcript_path=(str(envelope.get("transcript_path") or "")
                                             or None),
                            started_at=str(envelope.get("observed_at") or _now()),
                            event_id=event_id + "::bind",
                        )
                        bound_this_event = True
                # If a worker inherited a stable Card id but cannot prove that
                # it is the current foreground holder, leave the envelope
                # durable for bounded retry instead of stealing the Card.
            if not card_id:
                if time.time() - _event_epoch(envelope) > UNRESOLVED_TTL_SECS:
                    _reject(path, envelope, "session is not bound to a Card")
                    result["rejected"] += 1
                else:
                    result["deferred"] += 1
                    result["_deferred_files"].append(path.name)
                continue

            # Hash-named spool files need not drain in causal order. A first
            # prompt can therefore bind the new SID as a generic resume before
            # its earlier SessionStart(clear) is consumed. Repair only the
            # already-current Session's source; never let a late historical
            # SessionStart steal current identity back from a newer SID.
            if (event == "SessionStart" and session_source == "clear"
                    and not bound_this_event):
                current = store.public_state(card_id) or {}
                current_card = current.get("card") or {}
                if str(current_card.get("current_session_id") or "") == sid:
                    store.bind_session(
                        sid=sid,
                        agent=str(envelope.get("agent") or "claude"),
                        source="clear",
                        card_id=card_id,
                        expected_generation=int(current_card.get("generation") or 0),
                        transcript_path=(str(envelope.get("transcript_path") or "")
                                         or None),
                        started_at=str(envelope.get("observed_at") or _now()),
                        event_id=event_id + "::bind",
                    )

            state = store.public_state(card_id) or {}
            card = state.get("card") or {}
            if card.get("deleted_at"):
                # The tombstone is already the final user-visible outcome.
                # Keep one causal audit row, consume the late Hook, and never
                # attempt to recreate a Runtime for a deleted Card.
                store.apply_lifecycle(
                    card_id, "SessionEnded",
                    reason="late_hook:" + event,
                    event_id=event_id + "::deleted",
                    observed_at=str(envelope.get("observed_at") or _now()),
                )
                path.unlink(missing_ok=True)
                result["deduplicated"] += 1
                continue
            current_phase = state.get("attention_phase") or "unknown"
            transcript_path = str(envelope.get("transcript_path") or "")
            turn_id = str(envelope.get("turn_id") or "")
            # The compatibility created-card inbox can bind a Codex SID a few
            # milliseconds before its rollout path is available.  Once the
            # exact foreground Driver supplies that durable path, promote the
            # already-current raw alias to a Conversation instead of merely
            # copying the path onto the legacy Session row.  Without this
            # convergence a successful turn remains forever in the UI's
            # ``conversation_phase=binding`` state.
            if (transcript_path
                    and resolved.get("proof") == "current_holder"
                    and str(card.get("current_session_id") or "") == sid
                    and not card.get("current_conversation_id")):
                existing_source = next((
                    str(row.get("source") or "startup")
                    for row in (card.get("sessions") or [])
                    if str(row.get("sid") or "") == sid
                ), session_source or "startup")
                store.bind_session(
                    sid=sid,
                    agent=str(envelope.get("agent") or card.get("agent") or "claude"),
                    source=existing_source,
                    card_id=card_id,
                    expected_generation=int(card.get("generation") or 0),
                    transcript_path=transcript_path,
                    started_at=str(envelope.get("observed_at") or _now()),
                    event_id=event_id + "::conversation",
                )
                state = store.public_state(card_id) or state
                card = state.get("card") or card
            alias_disposition = _codex_historical_alias_disposition(
                envelope, card, transcript_resolver=transcript_resolver,
            )
            confirmed_historical_alias = False
            if alias_disposition is not None:
                action = str(alias_disposition.get("action") or "")
                if action == "defer":
                    result["deferred"] += 1
                    result["_deferred_files"].append(path.name)
                    retry_after = float(
                        alias_disposition.get("retry_after") or 0
                    )
                    current_retry = result.get("_retry_after")
                    result["_retry_after"] = (
                        retry_after if current_retry is None
                        else min(float(current_retry), retry_after)
                    )
                    continue
                if action == "ignore":
                    store.record_historical_alias_event(
                        card_id=card_id,
                        sid=sid,
                        generation=int(card.get("generation") or 0),
                        hook_event=event,
                        turn_id=turn_id or None,
                        terminal_state=alias_disposition.get("terminal_state"),
                        observed_at=str(envelope.get("observed_at") or _now()),
                        event_id=event_id + "::historical-alias",
                    )
                    path.unlink(missing_ok=True)
                    result["deduplicated"] += 1
                    continue
                transcript_path = str(
                    alias_disposition.get("transcript_path") or ""
                )
                confirmed_historical_alias = True
            if (str(envelope.get("agent") or "") == "codex"
                    and event == "Stop"):
                remaining = CODEX_STOP_SETTLE_SECS - (
                    time.time() - _event_epoch(envelope)
                )
                if remaining > 0:
                    result["deferred"] += 1
                    result["_deferred_files"].append(path.name)
                    retry_after = result.get("_retry_after")
                    result["_retry_after"] = (
                        remaining if retry_after is None
                        else min(float(retry_after), remaining)
                    )
                    continue
                # Current Codex releases carry ``turn_id`` but can omit
                # ``transcript_path`` from lifecycle hooks.  The serve owner
                # already knows how a resumed runtime SID aliases the Card's
                # original rollout, so resolve it here rather than falling
                # through to the legacy Stop -> done mapping.  An unresolved
                # Stop is not proof of completion and must remain harmless.
                if not transcript_path and transcript_resolver is not None:
                    try:
                        transcript_path = str(transcript_resolver(sid) or "")
                    except Exception:
                        transcript_path = ""
                terminal_state = codex_task_state(
                    transcript_path, turn_id or None,
                )
                if terminal_state != "complete":
                    # A durable abort on the canonical rollout already proved
                    # this historical alias's exact turn. Candidate-stop
                    # auditing normally requires the current raw SID, so do
                    # not reclassify that confirmed boundary as stale.
                    if not (confirmed_historical_alias
                            and terminal_state in {"aborted", "failed"}):
                        store.record_candidate_stop(
                            card_id=card_id,
                            sid=sid,
                            generation=int(card.get("generation") or 0),
                            terminal_state=terminal_state,
                            observed_at=str(envelope.get("observed_at") or _now()),
                            event_id=event_id + "::candidate-stop",
                        )
                    if terminal_state in {"aborted", "failed"}:
                        before_revision = int(card.get("revision") or 0)
                        interrupted = store.apply_lifecycle(
                            card_id, ("TurnFailed" if terminal_state == "failed"
                                      else "TurnInterrupted"),
                            reason=("turn_failed" if terminal_state == "failed"
                                    else "interrupted"),
                            runtime_id=(str(card.get("activity_runtime_id") or "")
                                        or None),
                            turn_id=turn_id or None,
                            expected_generation=int(card.get("generation") or 0),
                            observed_at=str(envelope.get("observed_at") or _now()),
                            event_id=event_id + ("::failed" if terminal_state == "failed"
                                                 else "::interrupted"),
                        )
                        path.unlink(missing_ok=True)
                        if int(interrupted.get("revision") or 0) != before_revision:
                            result["applied"] += 1
                            changed.append(sid)
                        else:
                            result["deduplicated"] += 1
                        continue
                    # Codex renders the final assistant message before it
                    # durably appends the matching ``task_complete`` row.  A
                    # single Stop can therefore reach Stray during that gap.
                    # Keep that exact causal envelope as a durable retry
                    # marker for a short bounded window; consuming it here
                    # would lose the only wake-up and leave the Turn running
                    # forever.  A durable abort is already conclusive, while
                    # an intermediate/unconfirmed Stop expires harmlessly.
                    confirm_remaining = CODEX_STOP_CONFIRM_SECS - (
                        time.time() - _event_epoch(envelope)
                    )
                    if (terminal_state != "aborted"
                            and confirm_remaining > 0):
                        result["deferred"] += 1
                        result["_deferred_files"].append(path.name)
                        retry_after = min(
                            CODEX_STOP_RETRY_SECS, confirm_remaining,
                        )
                        current_retry = result.get("_retry_after")
                        result["_retry_after"] = (
                            retry_after if current_retry is None
                            else min(float(current_retry), retry_after)
                        )
                        continue
                    path.unlink(missing_ok=True)
                    result["deduplicated"] += 1
                    continue
            runtime_id = None
            if (identity_resolver is not None
                    and resolved.get("proof") == "current_holder"):
                holder_id = str(resolved.get("holder_id") or "")
                driver_pid = int(resolved.get("driver_pid") or 0)
                driver_started_at = str(resolved.get("driver_started_at") or "")
                generation = int(card.get("generation") or 0)
                runtime_nonce = str(resolved.get("runtime_nonce") or
                                    exact_runtime_nonce(
                                        generation=generation,
                                        agent=str(envelope.get("agent") or "claude"),
                                        driver_pid=driver_pid,
                                        driver_started_at=driver_started_at,
                                        holder_id=holder_id,
                                    ))
                runtime = store.register_runtime(
                    card_id=card_id,
                    generation=generation,
                    agent=str(envelope.get("agent") or "claude"),
                    driver_pid=driver_pid,
                    driver_started_at=driver_started_at,
                    holder_id=holder_id,
                    runtime_nonce=runtime_nonce,
                    observed_at=str(envelope.get("observed_at") or _now()),
                    event_id=event_id + "::runtime",
                )
                runtime_id = str(runtime.get("id") or "") or None
            changed_row = store.record_attention(
                card_id=card_id,
                sid=sid,
                phase=phase,
                reason=envelope.get("reason"),
                generation=int(card.get("generation") or 0),
                transcript_path=transcript_path or None,
                runtime_id=runtime_id,
                turn_id=turn_id or None,
                event_id=event_id + "::attention",
                observed_at=str(envelope.get("observed_at") or _now()),
            )
            changed_row = bool(changed_row or bound_this_event)
            path.unlink(missing_ok=True)
            if changed_row:
                result["applied"] += 1
                changed.append(sid)
            else:
                result["deduplicated"] += 1
        except (KeyError, UnicodeDecodeError, ValueError, json.JSONDecodeError) as error:
            try:
                _reject(path, envelope if isinstance(envelope, dict) else {}, str(error))
                result["rejected"] += 1
            except OSError:
                result["deferred"] += 1
                result["_deferred_files"].append(path.name)
        except Exception as error:
            # Historical/current-session and stale-generation conflicts are
            # terminal for this event; transient SQLite failures remain queued.
            if error.__class__.__name__ in {
                    "ConflictError", "StaleGenerationError", "InvalidTransitionError"}:
                try:
                    _reject(path, envelope, str(error))
                    result["rejected"] += 1
                except OSError:
                    result["deferred"] += 1
                    result["_deferred_files"].append(path.name)
            else:
                result["deferred"] += 1
                result["_deferred_files"].append(path.name)
    result["changed_sids"] = list(dict.fromkeys(changed))
    return result


def read_statuses(cache_dir: os.PathLike[str] | str,
                  sids: Iterable[str] | None = None) -> dict[str, dict[str, Any]]:
    """Export Card and typed-system-session activity by current raw SID.

    Card rows remain a one-way DD-059 compatibility projection. Resident chat
    is deliberately not a Card; its separate typed-tab row is included so the
    workbench can render one truthful status without entering Card bands.
    """
    db = Path(cache_dir) / "control-plane.sqlite"
    if not db.is_file():
        return {}
    scoped = sids is not None
    wanted = list(dict.fromkeys(str(sid) for sid in (sids or []) if sid))
    if scoped and not wanted:
        return {}
    # ``mode=rw`` refuses a missing control-plane file while still allowing
    # SQLite to create transient WAL/SHM coordination sidecars.  ``mode=ro``
    # can fail before those sidecars exist and make a healthy Card disappear
    # from the live projection; query_only below remains the write guard.
    uri = "file:" + str(db.resolve()) + "?mode=rw"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=0.05)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA query_only=ON")
        con.execute("BEGIN")
        columns = {
            row[1] for row in con.execute("PRAGMA table_info(attention)").fetchall()
        }
        card_columns = {
            row[1] for row in con.execute("PRAGMA table_info(cards)").fetchall()
        }
        since_expr = "a.phase_since" if "phase_since" in columns else "a.updated_at"
        observed_expr = "a.observed_at" if "observed_at" in columns else "a.updated_at"
        where = ""
        args: list[str] = []
        authoritative_cards = "agent_activity" in card_columns
        sid_expr = "c.current_session_id" if authoritative_cards else "a.sid"
        if scoped:
            where = " WHERE " + sid_expr + " IN (" + ",".join(
                "?" for _ in wanted) + ")"
            args = wanted
        if authoritative_cards:
            where += (" AND " if where else " WHERE ") + (
                "c.deleted_at IS NULL AND c.work_state='active' "
                "AND c.agent_activity IS NOT NULL "
                "AND c.current_session_id IS NOT NULL"
            )
        status_select = (
            "c.agent_activity AS phase,c.activity_reason AS reason,"
            "CASE WHEN c.agent_activity='done_unread' THEN 1 ELSE 0 END AS unread,"
            "c.updated_at AS updated_at,c.activity_since AS phase_since,"
            "c.updated_at AS observed_at,c.revision AS card_revision,"
            if authoritative_cards else
            "a.phase,a.reason,a.unread,a.updated_at,"
            f"{since_expr} AS phase_since,{observed_expr} AS observed_at,"
            "NULL AS card_revision,"
        )
        from_sql = (
            "FROM cards c LEFT JOIN sessions s ON s.sid=c.current_session_id "
            if authoritative_cards else
            "FROM attention a JOIN cards c ON c.id=a.card_id "
            "LEFT JOIN sessions s ON s.sid=a.sid "
        )
        rows = con.execute(
            f"SELECT {sid_expr} AS sid,c.id AS card_id," + status_select
            + "s.agent,s.transcript_path,s.started_at,c.cwd "
            + from_sql + where,
            args,
        ).fetchall()
        from _card_activity import forks_by_card, project
        forks = forks_by_card(con, [row["card_id"] for row in rows])
        system_rows = []
        has_system_activity = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='system_tab_activity'"
        ).fetchone()
        if has_system_activity:
            system_where = ""
            system_args: list[str] = []
            if scoped:
                system_where = " WHERE session_id IN (" + ",".join(
                    "?" for _ in wanted
                ) + ")"
                system_args = wanted
            system_rows = con.execute(
                "SELECT tab_ref,session_id,phase,reason,phase_since,"
                "observed_at,revision,updated_at FROM system_tab_activity"
                + system_where,
                system_args,
            ).fetchall()
    except (OSError, sqlite3.Error):
        return {}
    finally:
        try:
            con.close()
        except (UnboundLocalError, sqlite3.Error):
            pass
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        sid = str(row["sid"] or "")
        if not sid:
            continue
        display = project({'agent_activity': row['phase'], 'activity_reason': row['reason'],
                           'activity_since': row['phase_since'], 'revision': row['card_revision'],
                           'work_state': 'active'}, forks[row['card_id']])
        out[sid] = {
            **display,
            "main_activity": row['phase'],
            "main_reason": row['reason'],
            "session_id": sid,
            "card_id": row["card_id"],
            "card_revision": row["card_revision"],
            "agent": row["agent"] or "",
            "transcript_path": row["transcript_path"] or "",
            "cwd": row["cwd"] or "",
            "status": PHASE_TO_STATUS.get(display["display_activity"], display["display_activity"]),
            "reason": display["display_reason"],
            "updated_at": row["updated_at"],
            "status_since": display["display_since"],
            "observed_at": row["observed_at"],
            "started_at": row["started_at"] or row["phase_since"],
        }
    for row in system_rows:
        sid = str(row["session_id"] or "")
        # A typed non-Card projection must never shadow a real Card projection
        # even if damaged legacy data somehow reused the same raw SID.
        if not sid or sid in out:
            continue
        tab_ref = str(row["tab_ref"] or "")
        out[sid] = {
            "session_id": sid,
            "kind": "chat",
            "tab_ref": tab_ref,
            "card_id": None,
            "card_revision": row["revision"],
            "agent": tab_ref.split("::", 1)[1] if "::" in tab_ref else "",
            "transcript_path": "",
            "cwd": "",
            "status": PHASE_TO_STATUS.get(row["phase"], row["phase"]),
            "reason": row["reason"],
            "updated_at": row["updated_at"],
            "status_since": row["phase_since"],
            "observed_at": row["observed_at"],
            "started_at": row["phase_since"],
        }
    return out

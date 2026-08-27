"""Targeted Codex turn-interrupt confirmation.

Esc is only a wake-up hint; the durable rollout ``turn_aborted`` row remains
the authority. This checks one current Card/Turn and never scans all sessions.
"""
from __future__ import annotations

import time
from typing import Callable


def confirm_candidate(store, *, sid: str, transcript_resolver: Callable[[str], str | None],
                      task_state: Callable[[str, str | None], str | None],
                      event_id: str, timeout: float = 2.0, interval: float = 0.05,
                      monotonic: Callable[[], float] = time.monotonic,
                      sleep: Callable[[float], None] = time.sleep) -> dict:
    """Confirm one Esc candidate against the exact current rollout Turn."""
    card_id = store.card_for_sid(sid)
    state = store.public_state(card_id) if card_id else None
    card = (state or {}).get("card") or {}
    if (not card_id or card.get("agent") != "codex"
            or card.get("agent_activity") != "running"
            or str(card.get("current_session_id") or "") != sid):
        return {"ok": True, "confirmed": False, "reason": "not_current_running_codex"}

    runtime_id = str(card.get("activity_runtime_id") or "")
    turn_id = str(card.get("activity_turn_id") or "")
    generation = int(card.get("generation") or 0)
    if not runtime_id or not turn_id:
        return {"ok": True, "confirmed": False, "reason": "missing_current_turn"}

    store.record_interrupt_candidate(
        card_id=card_id, sid=sid, generation=generation,
        runtime_id=runtime_id, turn_id=turn_id, event_id=event_id + "::candidate",
    )
    transcript = str(transcript_resolver(sid) or "")
    if not transcript:
        return {"ok": True, "confirmed": False, "reason": "missing_transcript"}

    deadline = monotonic() + max(0.0, timeout)
    while True:
        if task_state(transcript, turn_id) == "aborted":
            current_card = ((store.public_state(card_id) or {}).get("card") or {})
            if (str(current_card.get("current_session_id") or "") != sid
                    or str(current_card.get("activity_runtime_id") or "") != runtime_id
                    or str(current_card.get("activity_turn_id") or "") != turn_id
                    or int(current_card.get("generation") or -1) != generation):
                return {"ok": True, "confirmed": False, "reason": "candidate_became_stale"}
            store.apply_lifecycle(
                card_id, "TurnInterrupted", reason="interrupted",
                runtime_id=runtime_id, turn_id=turn_id,
                expected_generation=generation,
                event_id=event_id + "::interrupted",
            )
            return {"ok": True, "confirmed": True, "card_id": card_id,
                    "turn_id": turn_id}
        now = monotonic()
        if now >= deadline:
            return {"ok": True, "confirmed": False, "reason": "not_aborted"}
        sleep(min(max(0.0, interval), max(0.0, deadline - now)))

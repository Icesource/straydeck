"""Pure Card lifecycle reducer defined by DD-059.

This module deliberately knows nothing about hooks, tmux, transcripts, HTTP,
or SQLite.  Adapters turn external observations into domain events; the
control-plane store applies those events and their ledger side effects in one
transaction.  Keeping the state transition table here prevents read paths and
UI code from inventing a second Card status model.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any


WORK_STATES = frozenset({"active", "snoozed", "archived"})
AGENT_ACTIVITIES = frozenset({"idle", "running", "needs_user", "done_unread"})


class LifecycleTransitionError(ValueError):
    """The requested domain event is invalid for the current Card state."""


@dataclass(frozen=True)
class CardProjection:
    work_state: str
    agent_activity: str | None
    activity_reason: str | None = None
    activity_since: str | None = None
    activity_runtime_id: str | None = None
    activity_turn_id: str | None = None
    snoozed_until: str | None = None
    archived_at: str | None = None
    deleted_at: str | None = None

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> "CardProjection":
        return cls(**{
            name: value.get(name)
            for name in cls.__dataclass_fields__
        })

    def validate(self) -> "CardProjection":
        if self.work_state not in WORK_STATES:
            raise LifecycleTransitionError(
                f"invalid work_state: {self.work_state}")
        if self.deleted_at:
            if self.agent_activity is not None:
                raise LifecycleTransitionError(
                    "deleted Card cannot have agent_activity")
            return self
        if self.work_state == "active":
            if self.agent_activity not in AGENT_ACTIVITIES:
                raise LifecycleTransitionError(
                    "active Card must have one agent_activity")
        elif self.agent_activity is not None:
            raise LifecycleTransitionError(
                f"{self.work_state} Card cannot have agent_activity")
        if self.agent_activity == "idle" and self.activity_runtime_id:
            raise LifecycleTransitionError(
                "idle activity cannot point at a Runtime")
        if self.agent_activity == "idle" and self.activity_turn_id:
            raise LifecycleTransitionError(
                "idle activity cannot point at a Turn")
        return self


@dataclass(frozen=True)
class LifecycleEvent:
    type: str
    at: str
    reason: str | None = None
    until: str | None = None
    runtime_id: str | None = None
    turn_id: str | None = None


def _activity(state: CardProjection, event: LifecycleEvent, activity: str,
              reason: str, *, keep_runtime: bool = False,
              keep_turn: bool = False) -> CardProjection:
    next_state = replace(
        state,
        agent_activity=activity,
        activity_reason=reason,
        activity_since=event.at,
        activity_runtime_id=(
            event.runtime_id or state.activity_runtime_id
            if keep_runtime else event.runtime_id
        ),
        activity_turn_id=(
            event.turn_id or state.activity_turn_id
            if keep_turn else event.turn_id
        ),
    )
    if (
        next_state.agent_activity == state.agent_activity
        and next_state.activity_reason == state.activity_reason
        and next_state.activity_runtime_id == state.activity_runtime_id
        and next_state.activity_turn_id == state.activity_turn_id
    ):
        return state
    return next_state


def reduce_card(state: CardProjection, event: LifecycleEvent) -> CardProjection:
    """Apply one DD-059 domain event to the authoritative Card projection.

    Runtime/Turn pointer freshness is checked by the transactional Store before
    calling this pure function.  Non-active Cards ignore Agent lifecycle facts;
    the caller still records those events in the audit ledger.
    """
    state.validate()
    kind = event.type

    if state.deleted_at and kind != "CardDeleted":
        raise LifecycleTransitionError("deleted Card cannot transition")

    if kind == "CardCreated":
        return CardProjection(
            work_state="active", agent_activity="needs_user",
            activity_reason="first_prompt", activity_since=event.at,
        ).validate()
    if kind == "CardDeleted":
        return replace(
            state, deleted_at=state.deleted_at or event.at,
            agent_activity=None, activity_reason=None, activity_since=None,
            activity_runtime_id=None, activity_turn_id=None,
        ).validate()
    if kind == "CardSnoozed":
        return replace(
            state, work_state="snoozed", snoozed_until=event.until,
            archived_at=None, agent_activity=None, activity_reason=None,
            activity_since=None, activity_runtime_id=None,
            activity_turn_id=None,
        ).validate()
    if kind == "CardArchived":
        return replace(
            state, work_state="archived", snoozed_until=None,
            archived_at=event.at, agent_activity=None, activity_reason=None,
            activity_since=None, activity_runtime_id=None,
            activity_turn_id=None,
        ).validate()
    if kind in {"CardContinued", "CardRestored"}:
        return replace(
            state, work_state="active", snoozed_until=None, archived_at=None,
            agent_activity="needs_user", activity_reason="reactivated",
            activity_since=event.at, activity_runtime_id=None,
            activity_turn_id=None,
        ).validate()

    # Agent facts may be audited for a snoozed/archived Card, but they cannot
    # silently reactivate work or recreate its attention state.
    if state.work_state != "active":
        return state

    if kind in {"LaunchRequested", "TurnResumed"}:
        reason = event.reason or (
            "recovering" if kind == "TurnResumed" else "launching")
        return _activity(
            state, event, "running", reason,
            keep_runtime=True, keep_turn=(kind == "TurnResumed"),
        ).validate()
    if kind == "LaunchFailed":
        return _activity(
            state, event, "needs_user", "launch_failed",
        ).validate()
    if kind == "LaunchCancelled":
        return _activity(
            state, event, "needs_user", "next_step",
        ).validate()
    if kind in {"RuntimeReady", "ConversationBound", "SessionEnded"}:
        return state
    if kind == "TurnStarted":
        if not event.turn_id or not event.runtime_id:
            raise LifecycleTransitionError(
                "TurnStarted requires runtime_id and turn_id")
        return _activity(
            state, event, "running", "executing",
        ).validate()
    if kind == "UserInputRequired":
        return _activity(
            state, event, "needs_user", event.reason or "input_required",
        ).validate()
    if kind == "TurnCompleted":
        return _activity(
            state, event, "done_unread", "completed",
        ).validate()
    if kind == "TurnFailed":
        return _activity(
            state, event, "needs_user", event.reason or "turn_failed",
        ).validate()
    if kind == "TurnInterrupted":
        return _activity(
            state, event, "needs_user", event.reason or "interrupted",
        ).validate()
    if kind == "TurnAcknowledged":
        return _activity(
            state, event, "needs_user", "next_step",
        ).validate()
    if kind == "CardIdled":
        return _activity(
            state, event, "idle", "user_deferred",
        ).validate()
    if kind == "CardReactivated":
        return _activity(
            state, event, "needs_user", "reactivated",
        ).validate()
    if kind == "ConversationCleared":
        return _activity(
            state, event, "needs_user", "first_prompt",
        ).validate()
    if kind == "DriverExited":
        if state.agent_activity == "idle":
            return state
        if state.agent_activity == "running":
            return _activity(
                state, event, "needs_user", "agent_exited",
            ).validate()
        return state
    if kind == "EvidenceConflict":
        return _activity(
            state, event, "needs_user", "status_uncertain",
        ).validate()

    raise LifecycleTransitionError(f"unknown lifecycle event: {kind}")

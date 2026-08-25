import importlib.util
from pathlib import Path
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "card_lifecycle", ROOT / "bin" / "_card_lifecycle.py")
lifecycle = importlib.util.module_from_spec(spec)
assert spec and spec.loader
sys.modules[spec.name] = lifecycle
spec.loader.exec_module(lifecycle)


def event(kind, **values):
    return lifecycle.LifecycleEvent(kind, "2026-08-11T00:00:00.000000Z", **values)


def created():
    seed = lifecycle.CardProjection("active", "needs_user")
    return lifecycle.reduce_card(seed, event("CardCreated"))


def test_new_card_needs_first_prompt_and_never_defaults_idle():
    state = created()
    assert (state.work_state, state.agent_activity, state.activity_reason) == (
        "active", "needs_user", "first_prompt")


def test_work_state_is_hierarchical_sum_type():
    state = lifecycle.reduce_card(created(), event("CardSnoozed", until="later"))
    assert state.work_state == "snoozed"
    assert state.agent_activity is None
    state = lifecycle.reduce_card(state, event("CardContinued"))
    assert (state.work_state, state.agent_activity, state.activity_reason) == (
        "active", "needs_user", "reactivated")
    with pytest.raises(lifecycle.LifecycleTransitionError):
        lifecycle.CardProjection("archived", "idle").validate()


def test_only_explicit_idle_event_creates_idle():
    state = created()
    for kind in ("RuntimeReady", "ConversationBound", "SessionEnded"):
        state = lifecycle.reduce_card(state, event(kind))
        assert state.agent_activity == "needs_user"
    state = lifecycle.reduce_card(state, event("CardIdled"))
    assert (state.agent_activity, state.activity_reason) == (
        "idle", "user_deferred")


def test_turn_lifecycle_and_clear():
    state = lifecycle.reduce_card(
        created(), event("TurnStarted", runtime_id="runtime::1", turn_id="turn::1"))
    assert state.agent_activity == "running"
    state = lifecycle.reduce_card(
        state, event("TurnCompleted", runtime_id="runtime::1", turn_id="turn::1"))
    assert state.agent_activity == "done_unread"
    state = lifecycle.reduce_card(
        state, event("TurnAcknowledged", turn_id="turn::1"))
    assert (state.agent_activity, state.activity_reason) == (
        "needs_user", "next_step")
    state = lifecycle.reduce_card(state, event("ConversationCleared"))
    assert (state.agent_activity, state.activity_reason) == (
        "needs_user", "first_prompt")


def test_turn_interrupted_returns_attention_to_user():
    state = lifecycle.reduce_card(
        created(), event("TurnStarted", runtime_id="runtime::1", turn_id="turn::1"))
    state = lifecycle.reduce_card(
        state,
        event("TurnInterrupted", runtime_id="runtime::1", turn_id="turn::1",
              reason="interrupted"),
    )
    assert (state.agent_activity, state.activity_reason) == (
        "needs_user", "interrupted")
    assert state.activity_runtime_id == "runtime::1"
    assert state.activity_turn_id == "turn::1"


def test_agent_facts_cannot_reactivate_snoozed_card():
    state = lifecycle.reduce_card(created(), event("CardSnoozed"))
    unchanged = lifecycle.reduce_card(
        state, event("TurnStarted", runtime_id="runtime::1", turn_id="turn::1"))
    assert unchanged == state


def test_driver_exit_never_creates_idle():
    state = lifecycle.reduce_card(
        created(), event("TurnStarted", runtime_id="runtime::1", turn_id="turn::1"))
    state = lifecycle.reduce_card(
        state, event("DriverExited", runtime_id="runtime::1", turn_id="turn::1"))
    assert (state.agent_activity, state.activity_reason) == (
        "needs_user", "agent_exited")


def test_launch_failure_and_cancel_return_attention_to_user():
    running = lifecycle.reduce_card(created(), event("LaunchRequested"))
    failed = lifecycle.reduce_card(running, event("LaunchFailed"))
    assert (failed.agent_activity, failed.activity_reason) == (
        "needs_user", "launch_failed")
    cancelled = lifecycle.reduce_card(running, event("LaunchCancelled"))
    assert (cancelled.agent_activity, cancelled.activity_reason) == (
        "needs_user", "next_step")

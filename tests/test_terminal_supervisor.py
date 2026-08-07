from __future__ import annotations

import sys
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "bin"))
import _terminal_supervisor as supervisor


def observe(entry, *, now=100):
    return supervisor.observe(
        entry,
        pid_alive=lambda pid: pid == 7,
        holder_alive=lambda value: bool(value.get("holder_ok")),
        expected_holder="tmux",
        now=now,
        fresh_sec=15,
    )


def test_live_adapter_and_holder_are_reused():
    result = observe({
        "pid": 7, "holder": "tmux", "holder_ok": True,
        "based": True, "spawned_at": 1,
    })
    assert result.status == supervisor.HEALTHY
    assert supervisor.open_action(result, probe=False, resumable=True) == supervisor.REUSE


def test_newborn_adapter_waits_for_holder_without_being_reaped():
    result = observe({
        "pid": 7, "holder": "tmux", "holder_ok": False,
        "based": True, "spawned_at": 99,
    })
    assert result.status == supervisor.NEWBORN
    assert result.retains_registry


def test_websocket_interactive_does_not_mean_holder_was_observed():
    first_frame = observe({
        "pid": 7, "holder": "tmux", "holder_ok": False,
        "based": True, "spawned_at": 99, "interactive": True,
    })
    assert first_frame.status == supervisor.NEWBORN


def test_recent_adapter_is_not_newborn_after_holder_was_observed():
    established = observe({
        "pid": 7, "holder": "tmux", "holder_ok": False,
        "based": True, "spawned_at": 99, "holder_observed_alive": True,
    })
    reattached = observe({
        "pid": 7, "holder": "tmux", "holder_ok": False,
        "based": True, "spawned_at": 99, "reattached": True,
    })
    assert established.status == supervisor.DEAD_HOLDER
    assert reattached.status == supervisor.DEAD_HOLDER


def test_dead_adapter_with_live_holder_reattaches_instead_of_resuming():
    result = observe({
        "pid": 0, "holder": "tmux", "holder_ok": True,
        "based": True, "spawned_at": 1,
    })
    assert result.status == supervisor.HOLDER_ONLY
    assert supervisor.open_action(result, probe=False, resumable=True) == supervisor.REATTACH
    # A blank Codex card has no resumable SID yet, but closing its ttyd view
    # must still allow the same live holder to be reattached from the Card.
    assert supervisor.open_action(result, probe=False, resumable=False) == supervisor.REATTACH
    assert supervisor.open_action(result, probe=True, resumable=True) == supervisor.MISS


def test_incompatible_adapter_with_live_holder_is_replaced_not_resumed():
    result = observe({
        "pid": 7, "holder": "tmux", "holder_ok": True,
        "based": False, "spawned_at": 1,
    })
    assert result.status == supervisor.HOLDER_ONLY
    assert result.needs_adapter_stop
    assert supervisor.open_action(result, probe=False, resumable=True) == supervisor.REATTACH


def test_dead_holder_resumes_only_when_session_is_resumable():
    result = observe({
        "pid": 7, "holder": "tmux", "holder_ok": False,
        "based": True, "spawned_at": 1,
    })
    assert result.status == supervisor.DEAD_HOLDER
    assert result.needs_adapter_stop
    assert supervisor.open_action(result, probe=False, resumable=True) == supervisor.RESUME
    assert supervisor.open_action(result, probe=False, resumable=False) == supervisor.FAIL

"""Pure terminal-chain observations and recovery decisions.

The runtime has two independently recoverable layers:

* holder: tmux/screen owns the Agent process and enforces the single-driver
  invariant;
* adapter: ttyd exposes that holder to a browser and may be replaced freely.

This module deliberately owns no processes or persistence.  ``serve.py``
supplies observations and executes the returned action, keeping lifecycle
decisions unit-testable without tmux, ttyd, HTTP or SQLite.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping, Any


HEALTHY = "healthy"
NEWBORN = "newborn"
HOLDER_ONLY = "holder_only"
DEAD_HOLDER = "dead_holder"
DEAD_ADAPTER = "dead_adapter"

REUSE = "reuse"
REATTACH = "reattach"
RESUME = "resume"
FAIL = "fail"
MISS = "miss"


@dataclass(frozen=True)
class Observation:
    status: str
    adapter_alive: bool
    holder_alive: bool
    fresh: bool
    adapter_compatible: bool

    @property
    def retains_registry(self) -> bool:
        return self.status in (HEALTHY, NEWBORN, HOLDER_ONLY)

    @property
    def needs_adapter_stop(self) -> bool:
        return self.adapter_alive and self.status in (HOLDER_ONLY, DEAD_HOLDER, DEAD_ADAPTER)


def observe(
    entry: Mapping[str, Any] | None,
    *,
    pid_alive: Callable[[Any], bool],
    holder_alive: Callable[[Mapping[str, Any]], bool],
    expected_holder: str | None,
    now: float,
    fresh_sec: float,
) -> Observation:
    """Classify the full holder → adapter chain from current observations."""
    value = entry or {}
    adapter_is_alive = bool(pid_alive(value.get("pid")))
    fresh = adapter_is_alive and (
        now - float(value.get("spawned_at") or 0)
    ) < fresh_sec
    holder_kind = value.get("holder")
    has_holder = holder_kind in ("tmux", "screen")
    holder_is_alive = bool(has_holder and holder_alive(value))
    compatible = bool(
        value.get("based")
        and holder_kind == expected_holder
    )

    # Grace is only for the very first adapter before its holder has ever been
    # observed alive. A ttyd WebSocket can become interactive just before tmux
    # registers the holder, so `interactive` is deliberately NOT evidence that
    # the holder existed. Once an actual holder was observed, or an adapter was
    # explicitly reattached to one, a missing holder is real failure even when
    # the adapter itself is only a few seconds old.
    newborn_eligible = bool(
        fresh
        and not value.get("holder_observed_alive")
        and not value.get("reattached")
        and value.get("adapter_status") != "disconnected"
    )

    if adapter_is_alive and compatible:
        if not has_holder or holder_is_alive:
            status = HEALTHY
        elif newborn_eligible:
            status = NEWBORN
        else:
            status = DEAD_HOLDER
    elif holder_is_alive:
        # A dead or obsolete ttyd is only a view failure.  The Agent still has
        # one live driver in its holder, so the only safe action is reattach.
        status = HOLDER_ONLY
    else:
        status = DEAD_ADAPTER

    return Observation(
        status=status,
        adapter_alive=adapter_is_alive,
        holder_alive=holder_is_alive,
        fresh=fresh,
        adapter_compatible=compatible,
    )


def open_action(observation: Observation, *, probe: bool, resumable: bool) -> str:
    """Choose a single-driver-safe response to an OpenTerminal command."""
    if observation.status in (HEALTHY, NEWBORN):
        return REUSE
    if probe:
        return MISS
    if observation.status == HOLDER_ONLY:
        return REATTACH
    return RESUME if resumable else FAIL

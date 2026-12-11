"""Replica state machine.

The states and the allowed transitions are declared here as data so the
rules are easy to read, easy to test, and impossible to bypass by accident.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass


class ReplicaState(str, enum.Enum):
    """Lifecycle states of a physical replica."""

    PLANNED = "planned"
    COPYING = "copying"
    COPIED_UNVERIFIED = "copied_unverified"
    VERIFIED = "verified"
    MISSING = "missing"
    CORRUPTED = "corrupted"
    FAILED = "failed"


#: States in which a replica is a healthy, usable copy.
HEALTHY_STATES = frozenset({ReplicaState.VERIFIED})

#: States from which a replica may still become healthy after work.
RECOVERABLE_STATES = frozenset({
    ReplicaState.PLANNED,
    ReplicaState.COPYING,
    ReplicaState.COPIED_UNVERIFIED,
    ReplicaState.MISSING,
    ReplicaState.CORRUPTED,
    ReplicaState.FAILED,
})

#: Terminal states: no further automatic transition is expected.
TERMINAL_STATES = frozenset({ReplicaState.VERIFIED, ReplicaState.FAILED})

#: Declared transition table. A transition that is not listed is rejected.
TRANSITIONS: dict[ReplicaState, frozenset[ReplicaState]] = {
    ReplicaState.PLANNED: frozenset({
        ReplicaState.COPYING,
        ReplicaState.FAILED,
        ReplicaState.MISSING,
    }),
    ReplicaState.COPYING: frozenset({
        ReplicaState.COPIED_UNVERIFIED,
        ReplicaState.FAILED,
        ReplicaState.MISSING,
    }),
    ReplicaState.COPIED_UNVERIFIED: frozenset({
        ReplicaState.VERIFIED,
        ReplicaState.CORRUPTED,
        ReplicaState.MISSING,
        ReplicaState.FAILED,
    }),
    ReplicaState.VERIFIED: frozenset({
        # A verified copy can later go missing or turn out to be corrupted.
        ReplicaState.MISSING,
        ReplicaState.CORRUPTED,
    }),
    ReplicaState.MISSING: frozenset({
        ReplicaState.COPYING,
        ReplicaState.COPIED_UNVERIFIED,
        ReplicaState.VERIFIED,
        ReplicaState.CORRUPTED,
        ReplicaState.FAILED,
    }),
    ReplicaState.CORRUPTED: frozenset({
        ReplicaState.COPYING,
        ReplicaState.COPIED_UNVERIFIED,
        ReplicaState.VERIFIED,
        ReplicaState.MISSING,
        ReplicaState.FAILED,
    }),
    ReplicaState.FAILED: frozenset({
        ReplicaState.COPYING,
        ReplicaState.COPIED_UNVERIFIED,
        ReplicaState.MISSING,
        ReplicaState.FAILED,
    }),
}


class InvalidTransition(Exception):
    """Raised when a state change is not allowed."""

    def __init__(self, current: ReplicaState, target: ReplicaState):
        self.current = current
        self.target = target
        super().__init__(
            f"Illegal replica transition: {current.value} -> {target.value}"
        )


def can_transition(current: ReplicaState, target: ReplicaState) -> bool:
    """True when moving from ``current`` to ``target`` is allowed."""
    return target in TRANSITIONS.get(current, frozenset())


def assert_transition(current: ReplicaState, target: ReplicaState) -> None:
    """Raise :class:`InvalidTransition` if the move is not allowed."""
    if not can_transition(current, target):
        raise InvalidTransition(current, target)


def is_healthy(state: ReplicaState) -> bool:
    """True when a replica in this state counts as a healthy copy."""
    return state in HEALTHY_STATES


def is_countable(state: ReplicaState) -> bool:
    """True when a replica in this state may count toward deletion safety.

    Only a verified replica counts. A copy that was merely attempted, or
    one whose file is missing or corrupt, never counts.
    """
    return is_healthy(state)


@dataclass(frozen=True)
class Transition:
    """A declared state change."""

    source: ReplicaState
    target: ReplicaState

    @property
    def allowed(self) -> bool:
        return can_transition(self.source, self.target)


def describe_transitions() -> str:
    """A human readable summary of the transition table."""
    lines = []
    for source in ReplicaState:
        targets = ", ".join(sorted(t.value for t in TRANSITIONS.get(source, frozenset())))
        lines.append(f"{source.value} -> {targets or '(none)'}")
    return "\n".join(lines)

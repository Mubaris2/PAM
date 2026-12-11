"""Physical replica tracking, verification, and independence counting."""

from pam.replication.models import Replica, StorageSpaceRef, VerificationResult
from pam.replication.repository import IndependenceCounter, ReplicaRepository
from pam.replication.state_machine import (
    HEALTHY_STATES,
    RECOVERABLE_STATES,
    TERMINAL_STATES,
    TRANSITIONS,
    InvalidTransition,
    ReplicaState,
    assert_transition,
    can_transition,
    describe_transitions,
    is_countable,
    is_healthy,
)
from pam.replication.verifier import ReplicaVerifier

__all__ = [
    "HEALTHY_STATES",
    "RECOVERABLE_STATES",
    "TERMINAL_STATES",
    "TRANSITIONS",
    "IndependenceCounter",
    "InvalidTransition",
    "Replica",
    "ReplicaRepository",
    "ReplicaState",
    "ReplicaVerifier",
    "StorageSpaceRef",
    "VerificationResult",
    "assert_transition",
    "can_transition",
    "describe_transitions",
    "is_countable",
    "is_healthy",
]

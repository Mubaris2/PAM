"""Physical replica tracking, verification, and independence counting."""

from pam.replication.copier import (
    CopyError,
    CopyResult,
    clean_partial_files,
    copy_file,
    is_partial,
    partial_path_for,
)
from pam.replication.local import (
    BatchOutcome,
    LocalReplicator,
    ReplicationOutcome,
)
from pam.replication.recovery import (
    ReplicaRecovery,
    RecoveryCandidate,
    RecoveryConfirmationRequired,
    RecoveryOutcome,
    RecoveryResult,
    RecoveryStatus,
)
from pam.replication.reconciliation import (
    DisconnectOutcome,
    DisconnectReport,
    ReconnectOutcome,
    ReconnectReport,
    StorageReconciler,
)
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
    "BatchOutcome",
    "CopyError",
    "CopyResult",
    "DisconnectOutcome",
    "DisconnectReport",
    "IndependenceCounter",
    "InvalidTransition",
    "LocalReplicator",
    "Replica",
    "ReplicaRepository",
    "ReplicaRecovery",
    "ReplicaState",
    "ReplicaVerifier",
    "ReconnectOutcome",
    "ReconnectReport",
    "RecoveryCandidate",
    "RecoveryConfirmationRequired",
    "RecoveryOutcome",
    "RecoveryResult",
    "RecoveryStatus",
    "ReplicationOutcome",
    "StorageReconciler",
    "StorageSpaceRef",
    "VerificationResult",
    "assert_transition",
    "can_transition",
    "clean_partial_files",
    "copy_file",
    "describe_transitions",
    "is_countable",
    "is_healthy",
    "is_partial",
    "partial_path_for",
]

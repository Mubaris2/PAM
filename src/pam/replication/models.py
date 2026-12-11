"""Models for physical replicas."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from pam.replication.state_machine import ReplicaState, is_countable


def utc_now() -> str:
    """Current UTC time as an ISO-8601 string with a ``Z`` suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


@dataclass
class Replica:
    """A physical copy of a logical media item on one storage space."""

    media_id: str
    storage_id: str
    replica_path: str
    state: ReplicaState = ReplicaState.PLANNED
    state_detail: str | None = None
    verified_hash: str | None = None
    verified_at: str | None = None
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    @property
    def path(self) -> Path:
        """The replica's location on disk."""
        return Path(self.replica_path)

    @property
    def is_healthy(self) -> bool:
        """True when this replica is a verified, usable copy."""
        return is_countable(self.state)

    @property
    def counts_toward_deletion(self) -> bool:
        """True when this replica may count toward the two-copy rule.

        Availability of the storage space is checked separately by the
        deletion logic; this flag covers the replica's own state.
        """
        return is_countable(self.state)

    @classmethod
    def from_row(cls, row: object) -> "Replica":
        return cls(
            media_id=row["media_id"],  # type: ignore[index]
            storage_id=row["storage_id"],  # type: ignore[index]
            replica_path=row["replica_path"],  # type: ignore[index]
            state=ReplicaState(row["state"]),  # type: ignore[index]
            state_detail=row["state_detail"],  # type: ignore[index]
            verified_hash=row["verified_hash"],  # type: ignore[index]
            verified_at=row["verified_at"],  # type: ignore[index]
            created_at=row["created_at"],  # type: ignore[index]
            updated_at=row["updated_at"],  # type: ignore[index]
        )


@dataclass(frozen=True)
class VerificationResult:
    """The outcome of verifying one replica."""

    media_id: str
    replica_path: str
    state: ReplicaState
    expected_hash: str
    actual_hash: str | None
    detail: str | None = None

    @property
    def is_verified(self) -> bool:
        return self.state is ReplicaState.VERIFIED

    @property
    def is_corrupted(self) -> bool:
        return self.state is ReplicaState.CORRUPTED

    @property
    def is_missing(self) -> bool:
        return self.state is ReplicaState.MISSING


@dataclass(frozen=True)
class StorageSpaceRef:
    """The minimum a storage space must provide for independence maths."""

    storage_id: str
    physical_device_id: str | None
    is_available: bool
    is_verified: bool
    is_cloud: bool = False

    @property
    def independence_key(self) -> str:
        """Key used to decide whether two spaces are physically independent."""
        if self.is_cloud:
            return f"cloud:{self.storage_id}"
        return f"local:{self.physical_device_id or self.storage_id}"

    @property
    def counts(self) -> bool:
        """True when this space may contribute a counted copy."""
        return self.is_available and self.is_verified

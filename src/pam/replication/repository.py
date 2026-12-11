"""Replica persistence, state transitions, and independence counting."""

from __future__ import annotations

import logging
from pathlib import Path

from pam.replication.models import Replica, StorageSpaceRef, VerificationResult
from pam.replication.state_machine import (
    InvalidTransition,
    ReplicaState,
    assert_transition,
    can_transition,
)

logger = logging.getLogger(__name__)


class ReplicaRepository:
    """Data access and state changes for physical replicas."""

    def __init__(self, connection):
        self.connection = connection

    def create(
        self,
        media_id: str,
        storage_id: str,
        replica_path: str,
        state: ReplicaState = ReplicaState.PLANNED,
    ) -> Replica:
        """Create a replica record in the given state."""
        self.connection.execute(
            "INSERT INTO replicas (media_id, storage_id, replica_path, state) "
            "VALUES (?,?,?,?)",
            (media_id, storage_id, replica_path, state.value),
        )
        self.connection.commit()
        replica = self.get(media_id, storage_id, replica_path)
        assert replica is not None
        return replica

    def get(self, media_id: str, storage_id: str, replica_path: str) -> Replica | None:
        row = self.connection.execute(
            "SELECT * FROM replicas WHERE media_id = ? AND storage_id = ? "
            "AND replica_path = ?",
            (media_id, storage_id, replica_path),
        ).fetchone()
        return Replica.from_row(row) if row else None

    def list_for_media(self, media_id: str) -> list[Replica]:
        rows = self.connection.execute(
            "SELECT * FROM replicas WHERE media_id = ? ORDER BY storage_id",
            (media_id,),
        ).fetchall()
        return [Replica.from_row(row) for row in rows]

    def list_all(self) -> list[Replica]:
        rows = self.connection.execute(
            "SELECT * FROM replicas ORDER BY media_id, storage_id"
        ).fetchall()
        return [Replica.from_row(row) for row in rows]

    def list_by_state(self, state: ReplicaState) -> list[Replica]:
        rows = self.connection.execute(
            "SELECT * FROM replicas WHERE state = ? ORDER BY media_id",
            (state.value,),
        ).fetchall()
        return [Replica.from_row(row) for row in rows]

    def transition(
        self,
        replica: Replica,
        target: ReplicaState,
        detail: str | None = None,
        verified_hash: str | None = None,
    ) -> Replica:
        """Move a replica to a new state.

        Illegal transitions are rejected with :class:`InvalidTransition`
        rather than being written to the database.
        """
        # The stored row is the source of truth for the current state, so a
        # caller holding an older copy of the object cannot drive an illegal
        # transition or overwrite newer information.
        current = self.get(replica.media_id, replica.storage_id, replica.replica_path)
        if current is None:
            raise LookupError(
                f"No replica {replica.media_id}/{replica.storage_id} "
                f"{replica.replica_path}"
            )
        assert_transition(current.state, target)

        now = _utc_now()
        verified_at = current.verified_at
        if target is ReplicaState.VERIFIED:
            verified_at = now

        self.connection.execute(
            "UPDATE replicas SET state = ?, state_detail = ?, verified_hash = ?, "
            "verified_at = ?, updated_at = ? "
            "WHERE media_id = ? AND storage_id = ? AND replica_path = ?",
            (
                target.value,
                detail,
                verified_hash if verified_hash is not None else current.verified_hash,
                verified_at,
                now,
                replica.media_id,
                replica.storage_id,
                replica.replica_path,
            ),
        )
        self.connection.commit()

        updated = self.get(replica.media_id, replica.storage_id, replica.replica_path)
        assert updated is not None
        return updated

    def apply_verification(
        self, replica: Replica, result: VerificationResult
    ) -> Replica:
        """Apply a verification result to the replica's state."""
        target = result.state
        current = self.get(replica.media_id, replica.storage_id, replica.replica_path)
        if current is None:
            raise LookupError(
                f"No replica {replica.media_id}/{replica.storage_id} "
                f"{replica.replica_path}"
            )
        if current.state is target:
            # Re-checking a replica that is already in the target state only
            # refreshes the recorded evidence, so a no-op re-check of a
            # verified replica cannot downgrade it.
            return self._apply_evidence(current, result)
        if not can_transition(current.state, target):
            logger.warning(
                "Ignoring verification result %s for replica in state %s",
                target.value,
                current.state.value,
            )
            return current
        return self.transition(
            current,
            target,
            detail=result.detail,
            verified_hash=result.actual_hash,
        )

    def _apply_evidence(self, current: Replica, result: VerificationResult) -> Replica:
        """Record verification evidence without changing the state."""
        now = _utc_now()
        verified_at = now if current.state is ReplicaState.VERIFIED else current.verified_at
        self.connection.execute(
            "UPDATE replicas SET verified_hash = ?, verified_at = ?, "
            "state_detail = ?, updated_at = ? "
            "WHERE media_id = ? AND storage_id = ? AND replica_path = ?",
            (
                result.actual_hash,
                verified_at,
                result.detail,
                now,
                current.media_id,
                current.storage_id,
                current.replica_path,
            ),
        )
        self.connection.commit()
        refreshed = self.get(current.media_id, current.storage_id, current.replica_path)
        assert refreshed is not None
        return refreshed

    def delete(self, media_id: str, storage_id: str, replica_path: str) -> None:
        self.connection.execute(
            "DELETE FROM replicas WHERE media_id = ? AND storage_id = ? "
            "AND replica_path = ?",
            (media_id, storage_id, replica_path),
        )
        self.connection.commit()

    def mark_storage_missing(self, storage_id: str, detail: str | None = None) -> int:
        """Mark every replica on a storage space as missing.

        An unavailable device must never be represented as a healthy
        replica, so its replicas lose their verified state.
        """
        rows = self.connection.execute(
            "SELECT * FROM replicas WHERE storage_id = ?", (storage_id,)
        ).fetchall()
        changed = 0
        for row in rows:
            replica = Replica.from_row(row)
            if replica.state is ReplicaState.MISSING:
                continue
            if not can_transition(replica.state, ReplicaState.MISSING):
                continue
            self.transition(replica, ReplicaState.MISSING, detail=detail)
            changed += 1
        return changed

    def count_verified(self, media_id: str) -> int:
        """Number of verified replicas for a media item."""
        row = self.connection.execute(
            "SELECT COUNT(*) AS n FROM replicas WHERE media_id = ? AND state = ?",
            (media_id, ReplicaState.VERIFIED.value),
        ).fetchone()
        return int(row["n"])


def _utc_now() -> str:
    from pam.replication.models import utc_now

    return utc_now()


class IndependenceCounter:
    """Counts verified copies that live on independent physical devices.

    This is the rule that protects the user's originals: a source may only
    be deleted when two verified copies exist on two separate physical
    devices. Two partitions of one disk are one device and count once.
    """

    def __init__(self, connection):
        self.connection = connection

    def storage_refs(self) -> dict[str, StorageSpaceRef]:
        """Load the registered storage spaces as lightweight references."""
        refs: dict[str, StorageSpaceRef] = {}
        for row in self.connection.execute("SELECT * FROM storage_spaces").fetchall():
            refs[row["storage_id"]] = StorageSpaceRef(
                storage_id=row["storage_id"],
                physical_device_id=row["physical_device_id"],
                is_available=bool(row["is_available"]),
                is_verified=bool(row["is_verified"]),
                is_cloud=row["storage_type"] == "cloud",
            )
        return refs

    def independent_verified_count(self, media_id: str) -> int:
        """Count distinct independent devices holding a verified replica."""
        return len(self.independent_devices(media_id))

    def independent_devices(self, media_id: str) -> set[str]:
        """The independence keys of the counted copies for a media item."""
        refs = self.storage_refs()
        rows = self.connection.execute(
            "SELECT * FROM replicas WHERE media_id = ? AND state = ?",
            (media_id, ReplicaState.VERIFIED.value),
        ).fetchall()

        keys: set[str] = set()
        for row in rows:
            ref = refs.get(row["storage_id"])
            if ref is None:
                # A replica whose storage space is not registered cannot be
                # shown to be available, so it never counts.
                logger.warning(
                    "Replica for media %s references unregistered storage %s",
                    media_id,
                    row["storage_id"],
                )
                continue
            if not ref.counts:
                continue
            keys.add(ref.independence_key)
        return keys

    def counted_copies(self, media_id: str) -> list[str]:
        """The storage ids that contribute a counted copy."""
        refs = self.storage_refs()
        rows = self.connection.execute(
            "SELECT * FROM replicas WHERE media_id = ? AND state = ?",
            (media_id, ReplicaState.VERIFIED.value),
        ).fetchall()
        counted: list[str] = []
        for row in rows:
            ref = refs.get(row["storage_id"])
            if ref is None or not ref.counts:
                continue
            if ref.independence_key not in {
                r.independence_key for r in refs.values() if r.counts
            }:
                continue
            counted.append(row["storage_id"])
        return counted

    def has_two_independent_copies(self, media_id: str) -> bool:
        """True when the two-copy deletion rule is satisfied."""
        return self.independent_verified_count(media_id) >= 2

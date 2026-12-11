"""Noticing when storage comes and goes.

A drive that is unplugged does not announce itself. The archive's idea of
what is on it simply becomes wrong, and if nothing corrects that, PAM
would keep counting a copy it can no longer see toward the two-copy rule.
That is the dangerous direction to be wrong in.

So when a device goes away, its replicas are marked ``missing`` — not
merely "unreachable" — and they stop counting. When the device comes back,
every replica that was missing is re-checked *against the actual bytes on
disk* and only becomes ``verified`` again if the content still hashes
correctly. A file that was damaged while the disk was away comes back as
``corrupted``, not as a healthy copy.

Nothing in this module deletes anything. It only reports what changed.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass, field
from pathlib import Path

from pam.replication.models import Replica, VerificationResult
from pam.replication.repository import ReplicaRepository
from pam.replication.state_machine import ReplicaState
from pam.replication.verifier import ReplicaVerifier

logger = logging.getLogger(__name__)


class DisconnectOutcome(str, enum.Enum):
    """What happened to a storage space that went away."""

    #: The space was marked unavailable and its replicas are now missing.
    UNAVAILABLE = "unavailable"

    #: The space was already marked unavailable; nothing changed.
    ALREADY_UNAVAILABLE = "already_unavailable"


class ReconnectOutcome(str, enum.Enum):
    """What happened to a storage space that came back."""

    #: The space is available again.
    RECONNECTED = "reconnected"

    #: The space was already marked available.
    ALREADY_AVAILABLE = "already_available"


@dataclass
class DisconnectReport:
    """What a disconnection changed."""

    storage_id: str
    outcome: DisconnectOutcome
    replicas_marked_missing: int = 0
    detail: str = ""

    @property
    def changed(self) -> bool:
        return self.outcome is DisconnectOutcome.UNAVAILABLE


@dataclass
class ReconnectReport:
    """What a reconnection changed."""

    storage_id: str
    outcome: ReconnectOutcome
    checked: int = 0
    verified: int = 0
    still_missing: int = 0
    corrupted: int = 0
    failed: int = 0
    results: list[VerificationResult] = field(default_factory=list)
    detail: str = ""

    @property
    def changed(self) -> bool:
        return self.outcome is ReconnectOutcome.RECONNECTED

    @property
    def all_verified(self) -> bool:
        """True when every previously missing replica is verified again."""
        return self.checked > 0 and self.verified == self.checked


class StorageReconciler:
    """Keeps the archive's view of storage in line with reality."""

    def __init__(
        self,
        connection,
        registry=None,
        repository: ReplicaRepository | None = None,
        verifier: ReplicaVerifier | None = None,
    ):
        self.connection = connection
        if registry is None:
            from pam.storage.local import StorageRegistry

            registry = StorageRegistry(connection)
        self.registry = registry
        self.repository = repository or ReplicaRepository(connection)
        self.verifier = verifier or ReplicaVerifier()

    # -- going away ------------------------------------------------------

    def disconnect(
        self, storage_id: str, detail: str | None = None
    ) -> DisconnectReport:
        """Mark a storage space as gone and its replicas as missing.

        The replicas lose their ``verified`` state on purpose. A copy that
        cannot be seen cannot be counted, and pretending otherwise would
        quietly weaken the two-copy rule exactly when it matters most.
        """
        space = self.registry.get(storage_id)
        if space is None:
            return DisconnectReport(
                storage_id=storage_id,
                outcome=DisconnectOutcome.UNAVAILABLE,
                detail=f"No storage space is registered as {storage_id}",
            )

        if not space.is_available:
            return DisconnectReport(
                storage_id=storage_id,
                outcome=DisconnectOutcome.ALREADY_UNAVAILABLE,
                detail="The storage space was already marked unavailable",
            )

        self.registry.set_available(storage_id, False)
        changed = self.repository.mark_storage_missing(
            storage_id, detail=detail or "The storage device was disconnected"
        )

        logger.info(
            "Storage %s disconnected: %d replica(s) marked missing",
            storage_id,
            changed,
        )
        return DisconnectReport(
            storage_id=storage_id,
            outcome=DisconnectOutcome.UNAVAILABLE,
            replicas_marked_missing=changed,
            detail=detail or "The storage device was disconnected",
        )

    # -- coming back -----------------------------------------------------

    def reconnect(
        self,
        storage_id: str,
        mount_path: str | None = None,
        expected_hashes: dict[str, str] | None = None,
    ) -> ReconnectReport:
        """Mark a storage space as present and re-check its missing replicas.

        Every replica that was missing is looked for on disk and re-hashed
        against the logical media it belongs to. Only an exact match
        restores the ``verified`` state; anything else stays broken and is
        reported.
        """
        space = self.registry.get(storage_id)
        if space is None:
            return ReconnectReport(
                storage_id=storage_id,
                outcome=ReconnectOutcome.RECONNECTED,
                detail=f"No storage space is registered as {storage_id}",
            )

        already_available = space.is_available
        if mount_path:
            self.registry.update_mount_path(storage_id, mount_path)
        self.registry.set_available(storage_id, True)

        outcome = (
            ReconnectOutcome.ALREADY_AVAILABLE
            if already_available
            else ReconnectOutcome.RECONNECTED
        )

        report = ReconnectReport(
            storage_id=storage_id,
            outcome=outcome,
            detail="The storage device is present again",
        )

        missing = [
            replica
            for replica in self.repository.list_all()
            if replica.storage_id == storage_id
            and replica.state is ReplicaState.MISSING
        ]

        for replica in missing:
            expected = self._expected_hash(replica.media_id, expected_hashes)
            if expected is None:
                logger.warning(
                    "No content hash is known for media %s, so its replica "
                    "cannot be verified",
                    replica.media_id,
                )
                report.still_missing += 1
                continue

            result = self.verifier.verify(replica, expected)
            updated = self.repository.apply_verification(replica, result)
            report.checked += 1
            report.results.append(result)

            if updated.state is ReplicaState.VERIFIED:
                report.verified += 1
            elif updated.state is ReplicaState.CORRUPTED:
                report.corrupted += 1
            elif updated.state is ReplicaState.FAILED:
                report.failed += 1
            else:
                report.still_missing += 1

        logger.info(
            "Storage %s reconnected: %d checked, %d verified, %d missing, "
            "%d corrupted",
            storage_id,
            report.checked,
            report.verified,
            report.still_missing,
            report.corrupted,
        )
        return report

    # -- helpers ---------------------------------------------------------

    def _expected_hash(
        self, media_id: str, supplied: dict[str, str] | None
    ) -> str | None:
        """The content hash a replica must match."""
        if supplied and media_id in supplied:
            return supplied[media_id]

        row = self.connection.execute(
            "SELECT content_hash FROM logical_media WHERE media_id = ?", (media_id,)
        ).fetchone()
        return row["content_hash"] if row else None

    def missing_replicas(self, storage_id: str | None = None) -> list[Replica]:
        """Every replica currently marked missing."""
        return [
            replica
            for replica in self.repository.list_all()
            if replica.state is ReplicaState.MISSING
            and (storage_id is None or replica.storage_id == storage_id)
        ]

    def scan_storage(self, storage_id: str) -> list[Replica]:
        """Look at what is actually on a storage space right now.

        This is a read-only look: it reports which replica files are
        present, without changing any state.
        """
        found: list[Replica] = []
        for replica in self.repository.list_all():
            if replica.storage_id != storage_id:
                continue
            if Path(replica.replica_path).exists():
                found.append(replica)
        return found

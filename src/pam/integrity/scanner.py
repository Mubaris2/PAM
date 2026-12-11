"""Finding replicas whose contents no longer match.

A copy that was verified when it was written can still go wrong later: a
disk develops bad sectors, a file is edited by hand, a transfer goes
wrong. The archive must notice this on its own, because a replica that
silently holds the wrong bytes is worse than one that is openly missing —
it looks healthy.

The scanner re-hashes replicas and compares the result against the
logical media's content hash. A mismatch marks the replica ``corrupted``
and *isolates* it: a corrupted replica never counts toward the two-copy
rule and is never presented as a healthy copy.

The scanner reads and reports. It never repairs anything by itself.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass, field

from pam.replication.models import Replica, VerificationResult
from pam.replication.repository import ReplicaRepository
from pam.replication.state_machine import ReplicaState
from pam.replication.verifier import ReplicaVerifier

logger = logging.getLogger(__name__)


class ScanStatus(str, enum.Enum):
    """What the scan found for one replica."""

    #: The content still matches. The replica stays healthy.
    HEALTHY = "healthy"

    #: The content does not match. The replica is marked corrupted.
    CORRUPTED = "corrupted"

    #: The file is not there.
    MISSING = "missing"

    #: The file could not be read or hashed.
    UNREADABLE = "unreadable"

    #: The media item this replica belongs to is not in the archive.
    ORPHANED = "orphaned"


@dataclass(frozen=True)
class ScanResult:
    """The verdict for one replica."""

    media_id: str
    storage_id: str
    replica_path: str
    status: ScanStatus
    expected_hash: str | None = None
    actual_hash: str | None = None
    detail: str | None = None

    @property
    def is_healthy(self) -> bool:
        return self.status is ScanStatus.HEALTHY

    @property
    def is_corrupted(self) -> bool:
        return self.status is ScanStatus.CORRUPTED

    @property
    def needs_attention(self) -> bool:
        """True when the replica is not a usable copy."""
        return self.status in (
            ScanStatus.CORRUPTED,
            ScanStatus.MISSING,
            ScanStatus.UNREADABLE,
            ScanStatus.ORPHANED,
        )


@dataclass
class ScanReport:
    """What an integrity scan found across the archive."""

    checked: int = 0
    healthy: int = 0
    corrupted: int = 0
    missing: int = 0
    unreadable: int = 0
    results: list[ScanResult] = field(default_factory=list)
    #: The media ids that are affected, by kind of problem.
    corrupted_media: set[str] = field(default_factory=set)
    missing_media: set[str] = field(default_factory=set)

    @property
    def is_clean(self) -> bool:
        return self.corrupted == 0 and self.missing == 0 and self.unreadable == 0

    @property
    def needs_attention(self) -> int:
        """The number of replicas that are not usable copies."""
        return self.corrupted + self.missing + self.unreadable

    def summary(self) -> str:
        return (
            f"Integrity scan: {self.checked} checked, {self.healthy} healthy, "
            f"{self.corrupted} corrupted, {self.missing} missing, "
            f"{self.unreadable} unreadable"
        )


class IntegrityScanner:
    """Re-hashes replicas and isolates the ones that no longer match."""

    def __init__(
        self,
        connection,
        repository: ReplicaRepository | None = None,
        verifier: ReplicaVerifier | None = None,
    ):
        self.connection = connection
        self.repository = repository or ReplicaRepository(connection)
        self.verifier = verifier or ReplicaVerifier()

    # -- scanning --------------------------------------------------------

    def scan_replica(self, replica: Replica) -> ScanResult:
        """Check one replica and isolate it if it no longer matches."""
        expected = self._expected_hash(replica.media_id)
        if expected is None:
            result = ScanResult(
                media_id=replica.media_id,
                storage_id=replica.storage_id,
                replica_path=replica.replica_path,
                status=ScanStatus.ORPHANED,
                detail="The logical media for this replica is not in the archive",
            )
            return result

        verification = self.verifier.verify(replica, expected)
        result = self._to_scan_result(replica, verification)

        # The state change is applied through the repository, so the
        # transition rules and the stored row stay in charge.
        updated = self.repository.apply_verification(replica, verification)
        if updated.state is ReplicaState.CORRUPTED:
            logger.warning(
                "Replica %s of media %s is corrupted and has been isolated",
                replica.replica_path,
                replica.media_id,
            )
        return result

    def scan(
        self,
        media_ids: list[str] | None = None,
        storage_ids: list[str] | None = None,
        states: list[ReplicaState] | None = None,
    ) -> ScanReport:
        """Scan the archive's replicas and report what is wrong.

        By default only replicas that claim to be healthy are scanned, so
        a routine integrity check does not re-hash things that are already
        known to be broken.
        """
        report = ScanReport()
        wanted = set(states) if states else {ReplicaState.VERIFIED}

        for replica in self.repository.list_all():
            if media_ids is not None and replica.media_id not in media_ids:
                continue
            if storage_ids is not None and replica.storage_id not in storage_ids:
                continue
            if replica.state not in wanted:
                continue

            report.checked += 1
            result = self.scan_replica(replica)
            report.results.append(result)

            if result.status is ScanStatus.HEALTHY:
                report.healthy += 1
            elif result.status is ScanStatus.CORRUPTED:
                report.corrupted += 1
                report.corrupted_media.add(result.media_id)
            elif result.status is ScanStatus.MISSING:
                report.missing += 1
                report.missing_media.add(result.media_id)
            elif result.status is ScanStatus.UNREADABLE:
                report.unreadable += 1

        logger.info(report.summary())
        return report

    # -- affected media --------------------------------------------------

    def damaged_media(self) -> dict[str, list[Replica]]:
        """The media items that have a corrupted or missing replica.

        The key is the media id and the value is the broken replicas.
        """
        damaged: dict[str, list[Replica]] = {}
        for replica in self.repository.list_all():
            if replica.state in (ReplicaState.CORRUPTED, ReplicaState.MISSING):
                damaged.setdefault(replica.media_id, []).append(replica)
        return damaged

    def is_isolated(self, replica: Replica) -> bool:
        """True when a replica is quarantined rather than usable.

        A corrupted replica is isolated: it is not a copy, it does not
        count, and it must not be offered to the user as healthy.
        """
        return replica.state in (
            ReplicaState.CORRUPTED,
            ReplicaState.MISSING,
            ReplicaState.FAILED,
        )

    # -- helpers ---------------------------------------------------------

    def _expected_hash(self, media_id: str) -> str | None:
        """The content hash the replica must match."""
        row = self.connection.execute(
            "SELECT content_hash FROM logical_media WHERE media_id = ?", (media_id,)
        ).fetchone()
        return row["content_hash"] if row else None

    def _to_scan_result(
        self, replica: Replica, verification: VerificationResult
    ) -> ScanResult:
        """Turn a verification result into a scan result."""
        if verification.state is ReplicaState.VERIFIED:
            status = ScanStatus.HEALTHY
        elif verification.state is ReplicaState.CORRUPTED:
            status = ScanStatus.CORRUPTED
        elif verification.state is ReplicaState.MISSING:
            status = ScanStatus.MISSING
        else:
            status = ScanStatus.UNREADABLE

        return ScanResult(
            media_id=replica.media_id,
            storage_id=replica.storage_id,
            replica_path=replica.replica_path,
            status=status,
            expected_hash=verification.expected_hash,
            actual_hash=verification.actual_hash,
            detail=verification.detail,
        )

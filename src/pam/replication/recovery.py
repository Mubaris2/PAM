"""Restoring a broken copy from a healthy one.

When a replica is corrupted or missing, the archive still holds the
content somewhere — in another verified replica, or in the original
source. This module finds that healthy copy and re-copies it to where the
broken one should be.

Two rules shape everything here:

* **Recovery needs explicit confirmation.** Restoring a copy means
  overwriting a file on a storage space, and the user is the one who
  decides that a corrupted file should be replaced rather than kept.
* **Recovery restores the two-copy rule, nothing more.** It re-copies
  and re-verifies. It never deletes anything else, and it never marks
  anything healthy without re-hashing the result.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass, field
from pathlib import Path

from pam.replication.copier import CopyError, copy_file
from pam.replication.models import Replica
from pam.replication.repository import ReplicaRepository
from pam.replication.state_machine import ReplicaState
from pam.replication.verifier import ReplicaVerifier

logger = logging.getLogger(__name__)


class RecoveryStatus(str, enum.Enum):
    """What happened to one broken replica."""

    #: The copy was redone and the result verified.
    RESTORED = "restored"

    #: The copy was redone but the result did not verify.
    FAILED = "failed"

    #: No healthy source could be found to copy from.
    NO_SOURCE = "no_source"

    #: The storage space the replica belongs to is not present.
    STORAGE_UNAVAILABLE = "storage_unavailable"

    #: The user did not confirm the recovery.
    NOT_CONFIRMED = "not_confirmed"

    #: The replica was already healthy; nothing to do.
    ALREADY_HEALTHY = "already_healthy"


@dataclass
class RecoveryCandidate:
    """One broken replica that could be restored."""

    media_id: str
    storage_id: str
    replica_path: str
    source_path: str
    state: ReplicaState
    detail: str = ""

    @property
    def label(self) -> str:
        """A short description for the confirmation prompt."""
        return f"{self.replica_path} (from {self.source_path})"


@dataclass
class RecoveryResult:
    """What recovering one replica achieved."""

    media_id: str
    storage_id: str
    replica_path: str
    status: RecoveryStatus
    source_path: str = ""
    detail: str = ""

    @property
    def succeeded(self) -> bool:
        return self.status is RecoveryStatus.RESTORED

    @property
    def failed(self) -> bool:
        return self.status in (
            RecoveryStatus.FAILED,
            RecoveryStatus.NO_SOURCE,
            RecoveryStatus.STORAGE_UNAVAILABLE,
        )


@dataclass
class RecoveryOutcome:
    """What a whole recovery run achieved."""

    results: list[RecoveryResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def restored(self) -> list[RecoveryResult]:
        return [r for r in self.results if r.status is RecoveryStatus.RESTORED]

    @property
    def failed_results(self) -> list[RecoveryResult]:
        return [r for r in self.results if r.failed]

    @property
    def restored_count(self) -> int:
        return len(self.restored)

    @property
    def failed_count(self) -> int:
        return len(self.failed_results)

    @property
    def succeeded(self) -> bool:
        return self.failed_count == 0 and not self.errors

    def summary(self) -> str:
        return (
            f"Recovery: {self.restored_count} restored, "
            f"{self.failed_count} failed, {len(self.errors)} error(s)"
        )


class RecoveryConfirmationRequired(Exception):
    """Raised when a recovery is attempted without the user's approval."""

    def __init__(self, message: str = "Recovery requires explicit confirmation"):
        super().__init__(message)


class ReplicaRecovery:
    """Finds healthy sources and restores broken copies from them."""

    def __init__(
        self,
        connection,
        repository: ReplicaRepository | None = None,
        verifier: ReplicaVerifier | None = None,
        registry=None,
    ):
        self.connection = connection
        self.repository = repository or ReplicaRepository(connection)
        self.verifier = verifier or ReplicaVerifier()
        if registry is None:
            from pam.storage.local import StorageRegistry

            registry = StorageRegistry(connection)
        self.registry = registry

    # -- finding the broken and the healthy ------------------------------

    def broken_replicas(
        self, states: tuple[ReplicaState, ...] = (
            ReplicaState.CORRUPTED,
            ReplicaState.MISSING,
        ),
    ) -> list[Replica]:
        """Every replica that is not a usable copy."""
        return [
            replica
            for replica in self.repository.list_all()
            if replica.state in states
        ]

    def healthy_source(self, media_id: str, exclude: str | None = None) -> Path | None:
        """Find a verified copy of the content to recover from.

        A verified replica is preferred, because it has been proven to
        hold the right bytes. The original source is the fallback.
        """
        for replica in self.repository.list_for_media(media_id):
            if replica.state is not ReplicaState.VERIFIED:
                continue
            if exclude is not None and replica.storage_id == exclude:
                continue
            candidate = Path(replica.replica_path)
            if candidate.exists() and candidate.is_file():
                return candidate

        row = self.connection.execute(
            "SELECT original_source_path FROM logical_media WHERE media_id = ?",
            (media_id,),
        ).fetchone()
        if row and row["original_source_path"]:
            for line in row["original_source_path"].splitlines():
                if line:
                    candidate = Path(line)
                    if candidate.exists() and candidate.is_file():
                        return candidate

        return None

    def candidates(self) -> list[RecoveryCandidate]:
        """The broken replicas that could be restored, and from where."""
        found: list[RecoveryCandidate] = []
        for replica in self.broken_replicas():
            source = self.healthy_source(replica.media_id, exclude=replica.storage_id)
            if source is None:
                continue
            found.append(
                RecoveryCandidate(
                    media_id=replica.media_id,
                    storage_id=replica.storage_id,
                    replica_path=replica.replica_path,
                    source_path=str(source),
                    state=replica.state,
                    detail=(
                        "The copy was corrupted"
                        if replica.state is ReplicaState.CORRUPTED
                        else "The copy is missing"
                    ),
                )
            )
        return found

    # -- confirming -------------------------------------------------------

    def request_confirmation(
        self, candidates: list[RecoveryCandidate] | None = None
    ) -> str:
        """Build the text the user approves.

        The wording names the broken copy and where the replacement comes
        from, because overwriting a file on a storage space is not
        something to do behind the user's back.
        """
        items = candidates if candidates is not None else self.candidates()
        if not items:
            return "There is nothing to recover."

        lines = [
            f"The following {len(items)} cop"
            f"{'y needs' if len(items) == 1 else 'ies need'} to be restored:",
            "",
        ]
        for candidate in items:
            lines.append(f"  - {candidate.replica_path}")
            lines.append(f"      {candidate.detail}; restored from {candidate.source_path}")
        lines += [
            "",
            "The corrupted copy will be overwritten with a verified copy "
            "from the source above. Continue?",
        ]
        return "\n".join(lines)

    # -- recovering --------------------------------------------------------

    def recover(
        self,
        candidates: list[RecoveryCandidate] | None = None,
        confirmed: bool = False,
    ) -> RecoveryOutcome:
        """Restore the broken copies.

        The user must confirm first. Every restored copy is re-hashed
        after it is written, so nothing is called healthy on the strength
        of the copy having succeeded.
        """
        if not confirmed:
            raise RecoveryConfirmationRequired()

        items = candidates if candidates is not None else self.candidates()
        outcome = RecoveryOutcome()

        for candidate in items:
            try:
                result = self._recover_one(candidate)
            except Exception as exc:
                message = f"Could not recover {candidate.replica_path}: {exc}"
                logger.exception(message)
                outcome.errors.append(message)
                outcome.results.append(
                    RecoveryResult(
                        media_id=candidate.media_id,
                        storage_id=candidate.storage_id,
                        replica_path=candidate.replica_path,
                        status=RecoveryStatus.FAILED,
                        source_path=candidate.source_path,
                        detail=str(exc),
                    )
                )
                continue
            outcome.results.append(result)
            if result.failed:
                outcome.errors.append(f"{candidate.replica_path}: {result.detail}")

        logger.info(outcome.summary())
        return outcome

    def _recover_one(self, candidate: RecoveryCandidate) -> RecoveryResult:
        """Restore one broken replica."""
        space = self.registry.get(candidate.storage_id)
        if space is not None and not space.is_available:
            return RecoveryResult(
                media_id=candidate.media_id,
                storage_id=candidate.storage_id,
                replica_path=candidate.replica_path,
                status=RecoveryStatus.STORAGE_UNAVAILABLE,
                source_path=candidate.source_path,
                detail="The storage space is not currently present",
            )

        source = Path(candidate.source_path)
        if not source.exists():
            return RecoveryResult(
                media_id=candidate.media_id,
                storage_id=candidate.storage_id,
                replica_path=candidate.replica_path,
                status=RecoveryStatus.NO_SOURCE,
                source_path=candidate.source_path,
                detail="The source copy is no longer there",
            )

        # The broken copy is removed first, so the new copy cannot be
        # written on top of damaged bytes. A failed write then leaves a
        # missing copy rather than a corrupt one, which is the safer of
        # the two.
        target = Path(candidate.replica_path)
        try:
            if target.exists():
                target.unlink()
        except OSError as exc:
            return RecoveryResult(
                media_id=candidate.media_id,
                storage_id=candidate.storage_id,
                replica_path=candidate.replica_path,
                status=RecoveryStatus.FAILED,
                source_path=candidate.source_path,
                detail=f"Could not remove the broken copy: {exc}",
            )

        try:
            copy_file(source, target, overwrite=True)
        except CopyError as exc:
            return RecoveryResult(
                media_id=candidate.media_id,
                storage_id=candidate.storage_id,
                replica_path=candidate.replica_path,
                status=RecoveryStatus.FAILED,
                source_path=candidate.source_path,
                detail=str(exc),
            )

        # The copy is only healthy once it has been re-hashed.
        replica = self.repository.get(
            candidate.media_id, candidate.storage_id, candidate.replica_path
        )
        if replica is None:
            return RecoveryResult(
                media_id=candidate.media_id,
                storage_id=candidate.storage_id,
                replica_path=candidate.replica_path,
                status=RecoveryStatus.FAILED,
                source_path=candidate.source_path,
                detail="The replica record disappeared during the recovery",
            )

        expected = self._expected_hash(candidate.media_id)
        if expected is None:
            return RecoveryResult(
                media_id=candidate.media_id,
                storage_id=candidate.storage_id,
                replica_path=candidate.replica_path,
                status=RecoveryStatus.FAILED,
                source_path=candidate.source_path,
                detail="The logical media is not in the archive",
            )

        verification = self.verifier.verify(replica, expected)
        updated = self.repository.apply_verification(replica, verification)

        if updated.state is not ReplicaState.VERIFIED:
            return RecoveryResult(
                media_id=candidate.media_id,
                storage_id=candidate.storage_id,
                replica_path=candidate.replica_path,
                status=RecoveryStatus.FAILED,
                source_path=candidate.source_path,
                detail=verification.detail or "The restored copy did not verify",
            )

        logger.info(
            "Restored %s of media %s from %s",
            candidate.replica_path,
            candidate.media_id,
            source,
        )
        return RecoveryResult(
            media_id=candidate.media_id,
            storage_id=candidate.storage_id,
            replica_path=candidate.replica_path,
            status=RecoveryStatus.RESTORED,
            source_path=candidate.source_path,
            detail="The copy was restored and verified",
        )

    # -- helpers -----------------------------------------------------------

    def _expected_hash(self, media_id: str) -> str | None:
        row = self.connection.execute(
            "SELECT content_hash FROM logical_media WHERE media_id = ?", (media_id,)
        ).fetchone()
        return row["content_hash"] if row else None

    def restored_count_for(self, media_id: str) -> int:
        """How many healthy copies a media item has now."""
        return sum(
            1
            for replica in self.repository.list_for_media(media_id)
            if replica.state is ReplicaState.VERIFIED
        )

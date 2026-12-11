"""Deciding which sources are safe to delete.

The eligibility rule is deliberately narrow and is the single most important
safety rule in the whole application:

    A source may only be deleted when it has **two verified copies on two
    independent devices**.

"Two copies" is not enough. Two partitions of the same disk are one device.
A copy that was written but never re-hashed is not evidence of anything. A
replica on a disk that is currently unplugged cannot be shown to hold the
content, so it does not count either.

Everything in this module is read-only. It calculates and explains; it never
deletes anything.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass, field

from pam.replication.models import Replica
from pam.replication.repository import IndependenceCounter, ReplicaRepository
from pam.replication.state_machine import ReplicaState
from pam.storage.models import StorageType

logger = logging.getLogger(__name__)


class EligibilityStatus(str, enum.Enum):
    """Why a media item is or is not eligible for source deletion."""

    #: Two verified copies on two independent devices. Safe to offer.
    ELIGIBLE = "eligible"

    #: Not enough verified copies yet.
    INSUFFICIENT_COPIES = "insufficient_copies"

    #: Copies exist, but they all live on the same physical device.
    NOT_INDEPENDENT = "not_independent"

    #: The source file is not there any more, so there is nothing to delete.
    SOURCE_MISSING = "source_missing"

    #: The user skipped this item during ingestion, so it is not a candidate.
    SKIPPED = "skipped"

    #: The item has not been reviewed yet.
    PENDING = "pending"

    #: The source is inside an archive space, so it is already a managed copy.
    SOURCE_IS_ARCHIVE = "source_is_archive"


@dataclass(frozen=True)
class EligibilityResult:
    """The verdict for one media item, with the reason behind it."""

    media_id: str
    status: EligibilityStatus
    independent_verified_count: int = 0
    counted_storage_ids: tuple[str, ...] = ()
    source_paths: tuple[str, ...] = ()
    detail: str = ""

    @property
    def is_eligible(self) -> bool:
        return self.status is EligibilityStatus.ELIGIBLE

    @property
    def reason(self) -> str:
        """A sentence the user can read and understand."""
        if self.detail:
            return self.detail
        return self.status.value.replace("_", " ")


@dataclass
class DeletionCandidate:
    """One source file that could be deleted, pending the user's approval."""

    media_id: str
    content_hash: str
    source_path: str
    filename: str
    size_bytes: int | None = None
    counted_storage_ids: tuple[str, ...] = ()
    independent_verified_count: int = 0
    detail: str = ""


@dataclass
class EligibilityReport:
    """The full picture for the Deletion section."""

    eligible: list[DeletionCandidate] = field(default_factory=list)
    not_eligible: list[EligibilityResult] = field(default_factory=list)

    @property
    def candidate_count(self) -> int:
        return len(self.eligible)

    def reasons(self) -> dict[str, str]:
        """Why each item was or was not eligible."""
        reasons = {r.media_id: r.reason for r in self.not_eligible}
        for candidate in self.eligible:
            reasons[candidate.media_id] = (
                f"{candidate.independent_verified_count} verified independent copies"
            )
        return reasons


class EligibilityCalculator:
    """Calculates which sources are safe to delete.

    Nothing here deletes anything. The result is a list for the user to
    look at, and the deletion workflow does the rest only after the user
    has confirmed.
    """

    #: The number of independent verified copies the rule requires.
    REQUIRED_INDEPENDENT_COPIES = 2

    def __init__(
        self,
        connection,
        counter: IndependenceCounter | None = None,
        replicas: ReplicaRepository | None = None,
    ):
        self.connection = connection
        self.counter = counter or IndependenceCounter(connection)
        self.replicas = replicas or ReplicaRepository(connection)

    # -- one item --------------------------------------------------------

    def evaluate(self, media_id: str) -> EligibilityResult:
        """Decide whether one media item's source may be deleted."""
        counted = self.counter.counted_copies(media_id)
        count = len({self._independence_key(s) for s in counted})

        sources = self._source_paths(media_id)
        ingestion_state = self._ingestion_state(media_id)

        if ingestion_state == "skip":
            return EligibilityResult(
                media_id=media_id,
                status=EligibilityStatus.SKIPPED,
                independent_verified_count=count,
                counted_storage_ids=tuple(counted),
                source_paths=tuple(sources),
                detail="The user skipped this item during ingestion, so it is not a candidate",
            )

        if ingestion_state == "pending":
            return EligibilityResult(
                media_id=media_id,
                status=EligibilityStatus.PENDING,
                independent_verified_count=count,
                counted_storage_ids=tuple(counted),
                source_paths=tuple(sources),
                detail="The item has not been reviewed yet",
            )

        if count >= self.REQUIRED_INDEPENDENT_COPIES:
            return EligibilityResult(
                media_id=media_id,
                status=EligibilityStatus.ELIGIBLE,
                independent_verified_count=count,
                counted_storage_ids=tuple(counted),
                source_paths=tuple(sources),
                detail=(
                    f"{count} verified copies on {count} independent devices"
                ),
            )

        if count == 0:
            return EligibilityResult(
                media_id=media_id,
                status=EligibilityStatus.INSUFFICIENT_COPIES,
                independent_verified_count=count,
                counted_storage_ids=tuple(counted),
                source_paths=tuple(sources),
                detail="No verified copy of this item exists yet",
            )

        # There is a copy, but the copies are not on separate devices.
        verified = self.replicas.list_for_media(media_id)
        has_verified = any(r.state is ReplicaState.VERIFIED for r in verified)
        status = (
            EligibilityStatus.NOT_INDEPENDENT
            if has_verified
            else EligibilityStatus.INSUFFICIENT_COPIES
        )
        detail = (
            "The copies live on the same physical device, so they are not "
            "independent copies"
            if has_verified
            else "No copy of this item has been verified yet"
        )
        return EligibilityResult(
            media_id=media_id,
            status=status,
            independent_verified_count=count,
            counted_storage_ids=tuple(counted),
            source_paths=tuple(sources),
            detail=detail,
        )

    def is_eligible(self, media_id: str) -> bool:
        """True when the media item's source may be deleted."""
        return self.evaluate(media_id).is_eligible

    # -- everything ------------------------------------------------------

    def candidates(self) -> list[DeletionCandidate]:
        """Every source file that is currently safe to delete."""
        report = self.report()
        return report.eligible

    def report(self) -> EligibilityReport:
        """The full eligibility picture, for the Deletion section.

        Items are only considered once they have been *accepted* during
        ingestion. A skipped or pending item is never a candidate.
        """
        result = EligibilityReport()

        for row in self.connection.execute(
            "SELECT media_id, content_hash, original_filename, size_bytes "
            "FROM logical_media ORDER BY media_id"
        ).fetchall():
            media_id = row["media_id"]
            evaluation = self.evaluate(media_id)

            if not evaluation.is_eligible:
                result.not_eligible.append(evaluation)
                continue

            for source_path in evaluation.source_paths:
                if self._is_archive_copy(source_path):
                    continue
                candidate = DeletionCandidate(
                    media_id=media_id,
                    content_hash=row["content_hash"],
                    source_path=source_path,
                    filename=row["original_filename"] or "",
                    size_bytes=row["size_bytes"],
                    counted_storage_ids=evaluation.counted_storage_ids,
                    independent_verified_count=evaluation.independent_verified_count,
                    detail=evaluation.detail,
                )
                result.eligible.append(candidate)

        logger.info(
            "%d deletion candidate(s), %d item(s) not eligible",
            len(result.eligible),
            len(result.not_eligible),
        )
        return result

    # -- helpers ---------------------------------------------------------

    def _independence_key(self, storage_id: str) -> str:
        """The independence key of a storage space, by id."""
        row = self.connection.execute(
            "SELECT storage_type, physical_device_id FROM storage_spaces "
            "WHERE storage_id = ?",
            (storage_id,),
        ).fetchone()
        if row is None:
            return f"unknown:{storage_id}"
        if row["storage_type"] == StorageType.CLOUD.value:
            return f"cloud:{storage_id}"
        return f"local:{row['physical_device_id'] or storage_id}"

    def _source_paths(self, media_id: str) -> list[str]:
        """Every original source path recorded for a media item."""
        paths: list[str] = []

        row = self.connection.execute(
            "SELECT original_source_path FROM logical_media WHERE media_id = ?",
            (media_id,),
        ).fetchone()
        if row and row["original_source_path"]:
            paths.extend(
                line for line in row["original_source_path"].splitlines() if line
            )

        for source in self.connection.execute(
            "SELECT file_path FROM ingestion_items WHERE media_id = ? "
            "ORDER BY file_path",
            (media_id,),
        ).fetchall():
            if source["file_path"] and source["file_path"] not in paths:
                paths.append(source["file_path"])

        return paths

    def _ingestion_state(self, media_id: str) -> str | None:
        """The inclusion state of the ingestion item for this media.

        ``None`` means the item never came through ingestion (it was
        registered directly), which is treated as accepted.
        """
        row = self.connection.execute(
            "SELECT inclusion_state FROM ingestion_items "
            "WHERE media_id = ? ORDER BY discovered_at DESC LIMIT 1",
            (media_id,),
        ).fetchone()
        return row["inclusion_state"] if row else None

    def _is_archive_copy(self, path: str) -> bool:
        """True when a source path is itself a managed archive copy.

        A file inside a storage space's ``PAM/Media`` tree is a replica PAM
        manages, not an original to be cleaned up. Deleting it would destroy
        one of the copies that made the item eligible in the first place.
        """
        marker = "/PAM/Media/"
        normalised = path.replace("\\", "/")
        return marker in normalised

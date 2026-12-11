"""Deleting source files, after the user has confirmed.

The workflow is the last line of defence for the user's originals, so it is
built around three ideas:

1. **Nothing happens without confirmation.** ``delete_candidates()`` only
   reports; the files are only removed by ``execute()``, which requires an
   explicit confirmation.
2. **Eligibility is re-checked at the moment of deletion**, not taken on
   trust from an earlier report. A disk that was unplugged between the
   review and the confirmation must stop the deletion.
3. **Every deletion leaves a tombstone.** The tombstone records what was
   deleted, when, and why, so the archive can still explain itself later.

Deletion failures are reported explicitly, one file at a time. A partial
failure is a failure, and it is never hidden.
"""

from __future__ import annotations

import enum
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from pam.deletion.eligibility import (
    DeletionCandidate,
    EligibilityCalculator,
    EligibilityReport,
    EligibilityStatus,
)
from pam.jobs import JobScheduler, Priority
from pam.media.models import utc_now

logger = logging.getLogger(__name__)


class DeletionStatus(str, enum.Enum):
    """The outcome for one source file."""

    DELETED = "deleted"
    FAILED = "failed"
    SKIPPED = "skipped"
    NOT_ELIGIBLE = "not_eligible"
    ALREADY_GONE = "already_gone"


@dataclass
class DeletionResult:
    """What happened to one source file."""

    media_id: str
    source_path: str
    status: DeletionStatus
    detail: str = ""
    tombstone_id: int | None = None

    @property
    def succeeded(self) -> bool:
        return self.status is DeletionStatus.DELETED

    @property
    def failed(self) -> bool:
        return self.status is DeletionStatus.FAILED


@dataclass
class DeletionOutcome:
    """What a whole deletion run achieved."""

    results: list[DeletionResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def deleted(self) -> list[DeletionResult]:
        return [r for r in self.results if r.status is DeletionStatus.DELETED]

    @property
    def failed_results(self) -> list[DeletionResult]:
        return [r for r in self.results if r.status is DeletionStatus.FAILED]

    @property
    def deleted_count(self) -> int:
        return len(self.deleted)

    @property
    def failed_count(self) -> int:
        return len(self.failed_results)

    @property
    def succeeded(self) -> bool:
        """True when every attempted deletion worked."""
        return self.failed_count == 0 and not self.errors

    def summary(self) -> str:
        return (
            f"Deletion: {self.deleted_count} deleted, "
            f"{self.failed_count} failed, {len(self.errors)} error(s)"
        )


class ConfirmationRequired(Exception):
    """Raised when a deletion is attempted without the user's approval."""

    def __init__(self, message: str = "Deletion requires explicit user confirmation"):
        super().__init__(message)


class DeletionWorkflow:
    """Presents deletion candidates and deletes them once confirmed."""

    def __init__(
        self,
        connection,
        calculator: EligibilityCalculator | None = None,
        scheduler: JobScheduler | None = None,
    ):
        self.connection = connection
        self.calculator = calculator or EligibilityCalculator(connection)
        self.scheduler = scheduler or JobScheduler(connection)

    # -- presenting candidates -------------------------------------------

    def candidates(self) -> list[DeletionCandidate]:
        """The source files that are currently safe to delete.

        This is a *report*. Nothing is deleted by calling it.
        """
        return self.calculator.candidates()

    def report(self) -> EligibilityReport:
        """The full eligibility picture, eligible items and reasons."""
        return self.calculator.report()

    # -- confirming -------------------------------------------------------

    def request_confirmation(
        self, candidates: list[DeletionCandidate] | None = None
    ) -> str:
        """Build the text the user is asked to confirm.

        The wording names the two independent verified copies, so the
        approval is informed rather than a bare "are you sure?".
        """
        items = candidates if candidates is not None else self.candidates()
        if not items:
            return "There are no source files eligible for deletion."

        lines = [
            f"The following {len(items)} source file(s) have two verified "
            "copies on independent devices:",
            "",
        ]
        for candidate in items:
            lines.append(f"  - {candidate.source_path}")
        lines += [
            "",
            "The archive keeps the verified copies. Delete these sources?",
        ]
        return "\n".join(lines)

    # -- deleting ---------------------------------------------------------

    def delete(
        self,
        candidates: list[DeletionCandidate] | None = None,
        confirmed: bool = False,
        reason: str = "User confirmed source deletion after verified replication",
    ) -> DeletionOutcome:
        """Delete source files, but only with explicit confirmation.

        The eligibility rule is re-checked for each file immediately before
        it is removed, so a disk that disappeared since the review stops the
        deletion instead of quietly reducing the item to one copy.
        """
        if not confirmed:
            raise ConfirmationRequired()

        items = candidates if candidates is not None else self.candidates()
        outcome = DeletionOutcome()

        for candidate in items:
            try:
                result = self._delete_one(candidate, reason)
            except Exception as exc:
                message = f"Could not delete {candidate.source_path}: {exc}"
                logger.exception(message)
                outcome.errors.append(message)
                outcome.results.append(
                    DeletionResult(
                        media_id=candidate.media_id,
                        source_path=candidate.source_path,
                        status=DeletionStatus.FAILED,
                        detail=str(exc),
                    )
                )
                continue
            outcome.results.append(result)
            if result.failed:
                outcome.errors.append(f"{candidate.source_path}: {result.detail}")

        logger.info(outcome.summary())
        return outcome

    def _delete_one(
        self, candidate: DeletionCandidate, reason: str
    ) -> DeletionResult:
        """Delete one source file after re-checking the rule."""
        evaluation = self.calculator.evaluate(candidate.media_id)
        if not evaluation.is_eligible:
            return DeletionResult(
                media_id=candidate.media_id,
                source_path=candidate.source_path,
                status=DeletionStatus.NOT_ELIGIBLE,
                detail=(
                    "The two-copy rule is no longer satisfied: " + evaluation.reason
                ),
            )

        path = Path(candidate.source_path)
        if not path.exists():
            return DeletionResult(
                media_id=candidate.media_id,
                source_path=candidate.source_path,
                status=DeletionStatus.ALREADY_GONE,
                detail="The source file was already gone",
            )

        if path.is_dir():
            return DeletionResult(
                media_id=candidate.media_id,
                source_path=candidate.source_path,
                status=DeletionStatus.FAILED,
                detail="The source path is a directory, not a file",
            )

        try:
            path.unlink()
        except OSError as exc:
            return DeletionResult(
                media_id=candidate.media_id,
                source_path=candidate.source_path,
                status=DeletionStatus.FAILED,
                detail=f"Could not remove the file: {exc}",
            )

        tombstone_id = self._write_tombstone(candidate, reason)
        self._remove_source_reference(candidate)

        logger.info(
            "Deleted source %s for media %s (tombstone %s)",
            candidate.source_path,
            candidate.media_id,
            tombstone_id,
        )
        return DeletionResult(
            media_id=candidate.media_id,
            source_path=candidate.source_path,
            status=DeletionStatus.DELETED,
            detail="The source was removed and a tombstone was written",
            tombstone_id=tombstone_id,
        )

    # -- the tombstone ----------------------------------------------------

    def _write_tombstone(
        self, candidate: DeletionCandidate, reason: str
    ) -> int:
        """Write the minimal record of what was deleted.

        The tombstone holds the media id, the content hash, the file name
        and path, the reason and the time. That is enough to explain the
        deletion later without building an elaborate history system.
        """
        self.connection.execute(
            "INSERT INTO tombstones (media_id, content_hash, original_filename, "
            "original_source_path, reason, deleted_at) VALUES (?,?,?,?,?,?)",
            (
                candidate.media_id,
                candidate.content_hash,
                candidate.filename,
                candidate.source_path,
                reason,
                utc_now(),
            ),
        )
        self.connection.commit()
        row = self.connection.execute(
            "SELECT last_insert_rowid() AS id"
        ).fetchone()
        return int(row["id"])

    def _remove_source_reference(self, candidate: DeletionCandidate) -> None:
        """Drop the deleted path from the media's source list.

        The archive must not keep pointing at a file that is gone. The
        content itself is untouched: the media item and its verified
        replicas remain.
        """
        row = self.connection.execute(
            "SELECT original_source_path FROM logical_media WHERE media_id = ?",
            (candidate.media_id,),
        ).fetchone()
        if row is None or not row["original_source_path"]:
            return

        remaining = [
            line
            for line in row["original_source_path"].splitlines()
            if line and line != candidate.source_path
        ]
        self.connection.execute(
            "UPDATE logical_media SET original_source_path = ? WHERE media_id = ?",
            ("\n".join(remaining), candidate.media_id),
        )
        self.connection.commit()

        self.connection.execute(
            "UPDATE ingestion_items SET media_id = NULL "
            "WHERE media_id = ? AND file_path = ?",
            (candidate.media_id, candidate.source_path),
        )
        self.connection.commit()

    # -- jobs -------------------------------------------------------------

    def create_deletion_jobs(
        self, candidates: list[DeletionCandidate] | None = None
    ) -> list[str]:
        """Create a high-priority job per candidate.

        The jobs are what the worker pool actually runs; the workflow above
        is the direct path used by the Deletion section's confirmation.
        """
        items = candidates if candidates is not None else self.candidates()
        if not items:
            return []

        parent = self.scheduler.create_job(
            "delete_source_batch",
            {"count": len(items)},
            priority=Priority.HIGH,
            total=len(items),
        )

        job_ids: list[str] = []
        for candidate in items:
            child = self.scheduler.create_child(
                parent.job_id,
                "delete_source",
                {
                    "media_id": candidate.media_id,
                    "source_path": candidate.source_path,
                    "content_hash": candidate.content_hash,
                },
            )
            job_ids.append(child.job_id)
        return job_ids

    # -- reading tombstones -----------------------------------------------

    def tombstones(self, media_id: str | None = None) -> list[dict]:
        """The deletion records, newest first."""
        if media_id is None:
            rows = self.connection.execute(
                "SELECT * FROM tombstones ORDER BY deleted_at DESC, id DESC"
            ).fetchall()
        else:
            rows = self.connection.execute(
                "SELECT * FROM tombstones WHERE media_id = ? "
                "ORDER BY deleted_at DESC, id DESC",
                (media_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def has_tombstone(self, media_id: str) -> bool:
        """True when this media item has already been deleted once."""
        row = self.connection.execute(
            "SELECT 1 FROM tombstones WHERE media_id = ? LIMIT 1", (media_id,)
        ).fetchone()
        return row is not None

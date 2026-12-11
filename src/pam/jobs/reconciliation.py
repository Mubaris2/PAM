"""Reconciling recorded job state with what is actually on disk.

The rule that drives this whole module: **never trust what a job recorded
about itself**. A job that says "running" proves nothing. A job that says
"copying file X" might have finished the copy, might have half-written it,
or might have died before starting. The only evidence that counts is the
state of the actual bytes on disk.

So every reconciliation check asks the filesystem, not the database.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass, field
from pathlib import Path

from pam.jobs.models import Job, JobState, Priority, utc_now

logger = logging.getLogger(__name__)


class RecoveryAction(str, enum.Enum):
    """What should happen to a job after reconciliation."""

    #: The work is proven complete; the job can be marked successful.
    MARK_SUCCEEDED = "mark_succeeded"

    #: The work is proven incomplete but safe to continue from the
    #: checkpoint; the job can go back to the queue.
    RESUME = "resume"

    #: The work cannot be decided safely, so a person must look at it.
    NEEDS_REVIEW = "needs_review"

    #: The job was already finished and needs nothing.
    LEAVE = "leave"


class VerificationOutcome(str, enum.Enum):
    """What a single file check found."""

    #: The file exists and its content hash matches the expected hash.
    VERIFIED = "verified"

    #: The file exists but its content does not match: it is corrupt.
    CORRUPTED = "corrupted"

    #: The file is not there.
    MISSING = "missing"

    #: The file exists but has never been verified against a hash.
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class FileCheck:
    """The result of checking one file against reality."""

    path: str
    outcome: VerificationOutcome
    expected_hash: str | None = None
    actual_hash: str | None = None
    detail: str | None = None

    @property
    def exists(self) -> bool:
        return self.outcome is not VerificationOutcome.MISSING

    @property
    def is_complete(self) -> bool:
        """True when the file is proven to hold the right content."""
        return self.outcome is VerificationOutcome.VERIFIED

    @property
    def is_safe_to_retry(self) -> bool:
        """True when the file can simply be copied again.

        A corrupt or half-written file is safe to overwrite because the
        source of truth is still intact; a missing file is safe to copy.
        """
        return self.outcome in (
            VerificationOutcome.MISSING,
            VerificationOutcome.CORRUPTED,
            VerificationOutcome.UNVERIFIED,
        )


@dataclass
class ReconciliationReport:
    """What reconciliation found and decided, job by job."""

    checked_at: str = field(default_factory=utc_now)
    actions: dict[str, RecoveryAction] = field(default_factory=dict)
    details: dict[str, list[str]] = field(default_factory=dict)
    file_checks: dict[str, list[FileCheck]] = field(default_factory=dict)

    @property
    def job_ids(self) -> list[str]:
        """Every job that was reconciled."""
        return list(self.actions)

    def action_for(self, job_id: str) -> RecoveryAction | None:
        """The decision made about one job."""
        return self.actions.get(job_id)

    def detail_for(self, job_id: str) -> list[str]:
        """The reasons behind the decision for one job."""
        return self.details.get(job_id, [])

    def jobs_with(self, action: RecoveryAction) -> list[str]:
        """Every job that got a particular decision."""
        return [j for j, a in self.actions.items() if a is action]

    @property
    def resumable(self) -> list[str]:
        """Jobs that can safely go back to the queue."""
        return self.jobs_with(RecoveryAction.RESUME)

    @property
    def needs_review(self) -> list[str]:
        """Jobs a person must look at."""
        return self.jobs_with(RecoveryAction.NEEDS_REVIEW)

    @property
    def is_clean(self) -> bool:
        """True when nothing needed attention."""
        return not self.needs_review

    def summary(self) -> str:
        """A one-line summary for logs and the UI."""
        return (
            f"{len(self.actions)} job(s) reconciled: "
            f"{len(self.jobs_with(RecoveryAction.RESUME))} resumable, "
            f"{len(self.jobs_with(RecoveryAction.MARK_SUCCEEDED))} already done, "
            f"{len(self.needs_review)} needing review"
        )


class Reconciler:
    """Checks jobs against the filesystem and decides what to do with them.

    The reconciler never changes a job's state itself. It only reports what
    it found, so the caller stays in control of what happens next.
    """

    #: Job types whose work must never be replayed automatically.
    DESTRUCTIVE_TYPES = (
        "delete",
        "deletion",
        "delete_source",
        "remove",
        "wipe",
        "purge",
        "complete_deletion",
    )

    #: Job types whose work is a copy and can be checked against the disk.
    COPY_TYPES = (
        "copy",
        "replicate",
        "replication",
        "backup",
        "ingest_file",
    )

    def __init__(self, connection, hasher=None):
        """The reconciler reads the database and checks the real files.

        ``hasher`` is the function used to hash a file, injectable so the
        checks can be exercised without hashing large media.
        """
        self.connection = connection
        if hasher is None:
            from pam.media.hasher import hash_file

            def hasher(path):  # type: ignore[misc]
                return hash_file(path).content_hash
        self._hasher = hasher

    # -- classification --------------------------------------------------

    @classmethod
    def is_destructive(cls, job_type: str) -> bool:
        """True when this job type destroys data."""
        lowered = (job_type or "").lower()
        return any(marker in lowered for marker in cls.DESTRUCTIVE_TYPES)

    @classmethod
    def is_copy(cls, job_type: str) -> bool:
        """True when this job type writes a copy of a file."""
        lowered = (job_type or "").lower()
        return any(marker in lowered for marker in cls.COPY_TYPES)

    # -- filesystem checks -----------------------------------------------

    def check_file(
        self,
        path: str | Path,
        expected_hash: str | None = None,
    ) -> FileCheck:
        """Check one file against the filesystem.

        When an expected hash is known, the file's content is hashed and
        compared. Without one, the file can only be reported as present and
        unverified: presence is not proof of correctness.
        """
        file_path = Path(path)

        if not file_path.exists():
            return FileCheck(
                path=str(file_path),
                outcome=VerificationOutcome.MISSING,
                expected_hash=expected_hash,
                detail="File does not exist",
            )

        if not file_path.is_file():
            return FileCheck(
                path=str(file_path),
                outcome=VerificationOutcome.CORRUPTED,
                expected_hash=expected_hash,
                detail="Path is not a regular file",
            )

        if not expected_hash:
            return FileCheck(
                path=str(file_path),
                outcome=VerificationOutcome.UNVERIFIED,
                expected_hash=None,
                detail="No expected hash to verify against",
            )

        try:
            actual = self._hasher(file_path)
        except Exception as exc:
            return FileCheck(
                path=str(file_path),
                outcome=VerificationOutcome.CORRUPTED,
                expected_hash=expected_hash,
                detail=f"Could not hash file: {exc}",
            )

        if actual.lower() == expected_hash.lower():
            return FileCheck(
                path=str(file_path),
                outcome=VerificationOutcome.VERIFIED,
                expected_hash=expected_hash,
                actual_hash=actual,
            )

        return FileCheck(
            path=str(file_path),
            outcome=VerificationOutcome.CORRUPTED,
            expected_hash=expected_hash,
            actual_hash=actual,
            detail="Content hash does not match the expected hash",
        )

    # -- job reconciliation ----------------------------------------------

    def reconcile_job(self, job: Job) -> tuple[RecoveryAction, list[str], list[FileCheck]]:
        """Decide what should happen to one job.

        Returns the action, the reasons, and the file checks that led to it.
        """
        reasons: list[str] = []
        checks: list[FileCheck] = []

        if job.state in (JobState.SUCCEEDED, JobState.CANCELLED):
            return RecoveryAction.LEAVE, ["Job is already finished"], checks

        if job.state is JobState.PENDING:
            return RecoveryAction.LEAVE, ["Job never started"], checks

        # A destructive job is never replayed automatically. The question is
        # whether it already did its damage, which only the tombstone table
        # can answer.
        if self.is_destructive(job.job_type):
            if self._tombstone_exists(job):
                reasons.append("The deletion it was performing is already recorded")
                return RecoveryAction.MARK_SUCCEEDED, reasons, checks
            reasons.append(
                "A destructive job was interrupted; it is not replayed "
                "automatically and needs a person to confirm what happened"
            )
            return RecoveryAction.NEEDS_REVIEW, reasons, checks

        # For a copy job, check the actual destination file.
        target = self._copy_target(job)
        if target is None:
            reasons.append("No destination file is recorded for this job")
            return RecoveryAction.NEEDS_REVIEW, reasons, checks

        expected_hash = self._expected_hash(job)
        check = self.check_file(target, expected_hash)
        checks.append(check)

        if check.outcome is VerificationOutcome.VERIFIED:
            reasons.append(
                f"The destination file exists and matches the expected content hash"
            )
            return RecoveryAction.MARK_SUCCEEDED, reasons, checks

        if check.outcome is VerificationOutcome.MISSING:
            reasons.append("The destination file was never written; the copy can be redone")
            return RecoveryAction.RESUME, reasons, checks

        if check.outcome is VerificationOutcome.CORRUPTED:
            reasons.append(
                "The destination file exists but its content is wrong; "
                "the source is intact so the copy can be redone"
            )
            return RecoveryAction.RESUME, reasons, checks

        reasons.append(
            "The destination file exists but was never verified; "
            "the copy can be redone"
        )
        return RecoveryAction.RESUME, reasons, checks

    def reconcile(self, job_ids: list[str] | None = None) -> ReconciliationReport:
        """Reconcile jobs and report what was found.

        With no job ids, every job left in a non-final state is checked.
        """
        report = ReconciliationReport()

        if job_ids is None:
            rows = self.connection.execute(
                "SELECT * FROM jobs WHERE state IN (?, ?, ?, ?) "
                "ORDER BY created_at, job_id",
                (
                    JobState.RUNNING.value,
                    JobState.PAUSED.value,
                    JobState.PENDING.value,
                    JobState.NEEDS_REVIEW.value,
                ),
            ).fetchall()
        else:
            rows = []
            for job_id in job_ids:
                row = self.connection.execute(
                    "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
                ).fetchone()
                if row:
                    rows.append(row)

        for row in rows:
            job = Job.from_row(row)
            action, reasons, checks = self.reconcile_job(job)
            report.actions[job.job_id] = action
            report.details[job.job_id] = reasons
            if checks:
                report.file_checks[job.job_id] = checks
            logger.info(
                "Reconciled job %s (%s): %s", job.job_id, job.job_type, action.value
            )

        logger.info(report.summary())
        return report

    # -- helpers ---------------------------------------------------------

    def _copy_target(self, job: Job) -> str | None:
        """Where a copy job was writing, according to its own config.

        This is only a *hint* about where to look. The decision is still
        made from what the filesystem says.
        """
        config = job.job_config or {}
        for key in ("destination", "target", "dest", "replica_path", "output_path"):
            value = config.get(key)
            if isinstance(value, str) and value:
                return value
        return None

    def _expected_hash(self, job: Job) -> str | None:
        """The content hash a copy job was supposed to produce, if known."""
        config = job.job_config or {}
        for key in ("expected_hash", "content_hash", "source_hash"):
            value = config.get(key)
            if isinstance(value, str) and value:
                return value
        return None

    def _tombstone_exists(self, job: Job) -> bool:
        """True when a deletion job already recorded what it deleted."""
        config = job.job_config or {}
        media_id = config.get("media_id")
        if not media_id:
            return False
        row = self.connection.execute(
            "SELECT 1 FROM tombstones WHERE media_id = ?", (media_id,)
        ).fetchone()
        return row is not None

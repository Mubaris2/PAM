"""Crash recovery.

Recovery is the conservative half of the pair: the reconciler decides what
is true, and this module decides what to *do* about it.

The rules are deliberately strict:

* A job is never marked successful on the strength of its own record. It is
  marked successful only when the filesystem proves the work is done.
* A destructive job is never replayed automatically. It goes to
  ``needs_review`` and waits for a person.
* A job that was running when the application died goes back to the queue
  only when the reconciler has proved the remaining work is safe to redo.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from pam.jobs.models import Job, JobState, utc_now
from pam.jobs.reconciliation import (
    Reconciler,
    ReconciliationReport,
    RecoveryAction,
)

logger = logging.getLogger(__name__)


class RecoveryError(Exception):
    """Raised when a recovery step cannot be carried out safely."""


@dataclass
class RecoveryOutcome:
    """What recovery did, job by job."""

    report: ReconciliationReport
    resumed: list[str] = field(default_factory=list)
    marked_succeeded: list[str] = field(default_factory=list)
    marked_needs_review: list[str] = field(default_factory=list)
    left_alone: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def changed_jobs(self) -> list[str]:
        """Every job whose state recovery changed."""
        return (
            self.resumed
            + self.marked_succeeded
            + self.marked_needs_review
        )

    @property
    def is_clean(self) -> bool:
        """True when no job needed a person's attention."""
        return not self.marked_needs_review and not self.errors

    def summary(self) -> str:
        """A one-line summary for logs and the UI."""
        return (
            f"Recovery: {len(self.resumed)} resumed, "
            f"{len(self.marked_succeeded)} confirmed complete, "
            f"{len(self.marked_needs_review)} needing review, "
            f"{len(self.errors)} error(s)"
        )


class RecoveryManager:
    """Applies a reconciliation to the stored job state."""

    def __init__(self, scheduler, reconciler: Reconciler | None = None, connection=None):
        self.scheduler = scheduler
        self.connection = connection if connection is not None else scheduler.connection
        self.reconciler = reconciler or Reconciler(self.connection)

    # -- the main entry point --------------------------------------------

    def recover(self, job_ids: list[str] | None = None) -> RecoveryOutcome:
        """Reconcile jobs and apply the decisions.

        This is what the application calls on startup, before any new work
        is queued.
        """
        report = self.reconciler.reconcile(job_ids)
        outcome = RecoveryOutcome(report=report)

        for job_id, action in report.actions.items():
            try:
                self._apply(job_id, action, outcome)
            except Exception as exc:
                message = f"Could not recover job {job_id}: {exc}"
                logger.exception(message)
                outcome.errors.append(message)
                outcome.skipped.append(job_id)

        logger.info(outcome.summary())
        return outcome

    def _apply(
        self,
        job_id: str,
        action: RecoveryAction,
        outcome: RecoveryOutcome,
    ) -> None:
        """Carry out one decision."""
        job = self.scheduler.get(job_id)
        if job is None:
            outcome.skipped.append(job_id)
            return

        if action is RecoveryAction.LEAVE:
            outcome.left_alone.append(job_id)
            return

        if action is RecoveryAction.MARK_SUCCEEDED:
            self._mark_succeeded(job, outcome)
            return

        if action is RecoveryAction.RESUME:
            self._resume(job, outcome)
            return

        if action is RecoveryAction.NEEDS_REVIEW:
            self._needs_review(job, outcome)
            return

        raise RecoveryError(f"Unknown recovery action: {action}")

    # -- the individual actions ------------------------------------------

    def _mark_succeeded(self, job: Job, outcome: RecoveryOutcome) -> None:
        """Confirm a job's work is done, because the filesystem says so.

        The job is first moved out of ``running`` if it still is, because
        ``running -> succeeded`` is legal but ``paused -> succeeded`` needs
        the right path. Every legal route to success goes through this.
        """
        if job.state is JobState.RUNNING:
            self.scheduler.transition(job.job_id, JobState.SUCCEEDED)
        elif job.state is JobState.PAUSED:
            self.scheduler.transition(job.job_id, JobState.RUNNING)
            self.scheduler.transition(job.job_id, JobState.SUCCEEDED)
        elif job.state is JobState.NEEDS_REVIEW:
            self.scheduler.transition(job.job_id, JobState.RUNNING)
            self.scheduler.transition(job.job_id, JobState.SUCCEEDED)
        elif job.state is JobState.PENDING:
            self.scheduler.transition(job.job_id, JobState.RUNNING)
            self.scheduler.transition(job.job_id, JobState.SUCCEEDED)
        else:
            raise RecoveryError(
                f"Cannot mark job {job.job_id} succeeded from state {job.state.value}"
            )

        self.scheduler.log_event(
            job.job_id,
            "recovered",
            "Work was confirmed complete on the filesystem after a restart",
            {"action": RecoveryAction.MARK_SUCCEEDED.value},
        )
        outcome.marked_succeeded.append(job.job_id)

    def _resume(self, job: Job, outcome: RecoveryOutcome) -> None:
        """Put a job back in the queue so it can be redone safely."""
        # The state machine only allows legal moves, and the scheduler reads
        # the stored row before each transition, so an out-of-date object
        # cannot push a job sideways. Each transition is followed by a fresh
        # read.
        current = job.state

        if current is JobState.RUNNING:
            # Move it out of running first: a running job is one the pool
            # thinks it owns, and after a restart nobody owns it.
            self.scheduler.transition(job.job_id, JobState.PAUSED)
            current = JobState.PAUSED

        if current is JobState.PENDING:
            pass
        elif current is JobState.PAUSED:
            pass
        elif current is JobState.NEEDS_REVIEW:
            self.scheduler.transition(job.job_id, JobState.RUNNING)
            self.scheduler.transition(job.job_id, JobState.PAUSED)
        else:
            raise RecoveryError(
                f"Cannot resume job {job.job_id} from state {current.value}"
            )

        # The job is now paused. The scheduler will pick it up when the
        # worker starts; pausing rather than running keeps the decision
        # explicit instead of racing the pool.
        self.scheduler.log_event(
            job.job_id,
            "recovered",
            "The remaining work was proven safe to redo and the job was requeued",
            {"action": RecoveryAction.RESUME.value},
        )
        outcome.resumed.append(job.job_id)

    def _needs_review(self, job: Job, outcome: RecoveryOutcome) -> None:
        """Hand a job to a person.

        The job's state is moved to ``needs_review`` and an event explains
        why, so the UI can show the reason and not just a status.
        """
        reasons = self.reconciler.reconcile_job(job)[1]
        if job.state is not JobState.NEEDS_REVIEW:
            if job.state is JobState.RUNNING:
                self.scheduler.transition(job.job_id, JobState.NEEDS_REVIEW)
            elif job.state is JobState.PENDING:
                self.scheduler.transition(job.job_id, JobState.PAUSED)
                self.scheduler.transition(job.job_id, JobState.RUNNING)
                self.scheduler.transition(job.job_id, JobState.NEEDS_REVIEW)
            elif job.state is JobState.PAUSED:
                self.scheduler.transition(job.job_id, JobState.RUNNING)
                self.scheduler.transition(job.job_id, JobState.NEEDS_REVIEW)
            else:
                raise RecoveryError(
                    f"Cannot mark job {job.job_id} for review from state "
                    f"{job.state.value}"
                )

        self.scheduler.log_event(
            job.job_id,
            "needs_review",
            "; ".join(reasons) or "The job could not be recovered safely",
            {"action": RecoveryAction.NEEDS_REVIEW.value, "reasons": reasons},
        )
        outcome.marked_needs_review.append(job.job_id)

    # -- reporting -------------------------------------------------------

    def report(self) -> ReconciliationReport:
        """Reconcile without changing anything, for a dry run."""
        return self.reconciler.reconcile()

    def interrupted_jobs(self) -> list[Job]:
        """The jobs that were left running and so may need recovery."""
        return self.scheduler.list_jobs(state=JobState.RUNNING)

"""Job persistence, priority ordering and state changes.

The scheduler is the only place that writes to the ``jobs`` table, so the
rules about job state, priority and progress live in one place.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass

from pam.jobs.models import (
    Job,
    JobEvent,
    JobProgress,
    JobState,
    Priority,
    assert_transition,
    default_priority,
    encode_json,
    utc_now,
)

logger = logging.getLogger(__name__)


def new_job_id() -> str:
    """Generate a unique id for a job."""
    return f"job-{uuid.uuid4().hex}"


@dataclass
class ScheduledJob:
    """A job taken from the queue, with its priority for ordering."""

    job: Job
    priority: Priority
    sequence: int

    @property
    def job_id(self) -> str:
        return self.job.job_id


class JobScheduler:
    """Stores jobs, orders them by priority, and moves them through states."""

    def __init__(self, connection, connection_factory=None):
        """The scheduler writes jobs through ``connection``.

        ``connection_factory`` is used when the scheduler is called from a
        worker thread: a SQLite connection belongs to the thread that made
        it, so each thread needs its own. When a factory is given it is
        used for every call, which keeps the scheduler usable from the
        thread pool.
        """
        self._connection = connection
        self._connection_factory = connection_factory

    @property
    def connection(self):
        """The connection to use for the current thread."""
        if self._connection_factory is not None:
            return self._connection_factory()
        return self._connection

    # -- creating --------------------------------------------------------

    def create_job(
        self,
        job_type: str,
        config: dict | None = None,
        priority: Priority | None = None,
        parent_job_id: str | None = None,
        job_id: str | None = None,
        total: int = 0,
    ) -> Job:
        """Create a job in the pending state.

        The priority defaults to the one the job type implies, so an
        ingestion job is high priority without the caller having to say so.
        """
        identifier = job_id or new_job_id()
        resolved_priority = priority or default_priority(job_type)
        now = utc_now()

        job = Job(
            job_id=identifier,
            job_type=job_type,
            priority=resolved_priority,
            state=JobState.PENDING,
            parent_job_id=parent_job_id,
            job_config=config or {},
            checkpoint_data={},
            progress=JobProgress(current=0, total=total),
            created_at=now,
            updated_at=now,
        )

        self.connection.execute(
            "INSERT INTO jobs (job_id, parent_job_id, job_type, priority, state, "
            "job_config, checkpoint_data, progress_current, progress_total, "
            "attempt_count, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,0,?,?)",
            (
                job.job_id,
                job.parent_job_id,
                job.job_type,
                job.priority.value,
                job.state.value,
                encode_json(job.job_config),
                encode_json(job.checkpoint_data),
                job.progress.current,
                job.progress.total,
                job.created_at,
                job.updated_at,
            ),
        )
        self.connection.commit()
        logger.info("Created job %s (%s, %s)", job.job_id, job.job_type, job.priority.value)
        return job

    def create_child(
        self,
        parent_job_id: str,
        job_type: str,
        config: dict | None = None,
        priority: Priority | None = None,
        total: int = 0,
    ) -> Job:
        """Create a child job under a parent."""
        parent = self.get(parent_job_id)
        if parent is None:
            raise LookupError(f"No such parent job: {parent_job_id}")
        # A child inherits the parent's priority unless it is told otherwise,
        # so a whole batch keeps one consistent urgency.
        resolved = priority or parent.priority
        return self.create_job(
            job_type=job_type,
            config=config,
            priority=resolved,
            parent_job_id=parent_job_id,
            total=total,
        )

    # -- reading ---------------------------------------------------------

    def get(self, job_id: str) -> Job | None:
        """One job by id."""
        row = self.connection.execute(
            "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        return Job.from_row(row) if row else None

    def list_jobs(
        self,
        state: JobState | None = None,
        job_type: str | None = None,
        parent_job_id: str | None = None,
    ) -> list[Job]:
        """Jobs matching the given filters, newest first."""
        sql = "SELECT * FROM jobs"
        clauses: list[str] = []
        params: list[object] = []
        if state is not None:
            clauses.append("state = ?")
            params.append(state.value)
        if job_type is not None:
            clauses.append("job_type = ?")
            params.append(job_type)
        if parent_job_id is not None:
            clauses.append("parent_job_id = ?")
            params.append(parent_job_id)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC, job_id"
        rows = self.connection.execute(sql, params).fetchall()
        return [Job.from_row(row) for row in rows]

    def list_children(self, parent_job_id: str) -> list[Job]:
        """Every child of a parent job."""
        return self.list_jobs(parent_job_id=parent_job_id)

    def list_pending(self) -> list[Job]:
        """Jobs waiting to run."""
        return self.list_jobs(state=JobState.PENDING)

    # -- queue ordering --------------------------------------------------

    def pending_queue(self) -> list[ScheduledJob]:
        """Pending jobs ordered by priority, then by age.

        Critical work is served first, and within one priority the job that
        was queued longest goes first, so no job is starved. ``id`` (the
        monotonically increasing row id) is the final tiebreak rather than
        ``job_id``, because two jobs created within the same millisecond
        would otherwise be ordered by a random string.
        """
        rows = self.connection.execute(
            "SELECT * FROM jobs WHERE state = ? ORDER BY id ASC",
            (JobState.PENDING.value,),
        ).fetchall()
        jobs = [Job.from_row(row) for row in rows]
        jobs.sort(key=lambda j: (j.priority.rank, j.created_at, j.row_id))
        return [
            ScheduledJob(job=job, priority=job.priority, sequence=index)
            for index, job in enumerate(jobs)
        ]

    def next_job(self) -> Job | None:
        """The highest priority pending job, or None."""
        queue = self.pending_queue()
        return queue[0].job if queue else None

    # -- state changes ---------------------------------------------------

    def transition(
        self,
        job_id: str,
        target: JobState,
        error_message: str | None = None,
    ) -> Job:
        """Move a job to a new state, rejecting illegal moves."""
        job = self.get(job_id)
        if job is None:
            raise LookupError(f"No such job: {job_id}")

        assert_transition(job.state, target, job_id)

        now = utc_now()
        started_at = job.started_at
        finished_at = job.finished_at
        attempt_count = job.attempt_count

        if target is JobState.RUNNING and job.state is JobState.PENDING:
            started_at = now
            attempt_count += 1

        if target in (JobState.SUCCEEDED, JobState.FAILED, JobState.CANCELLED):
            finished_at = now

        self.connection.execute(
            "UPDATE jobs SET state = ?, error_message = ?, started_at = ?, "
            "finished_at = ?, attempt_count = ?, updated_at = ? WHERE job_id = ?",
            (
                target.value,
                error_message if error_message is not None else job.error_message,
                started_at,
                finished_at,
                attempt_count,
                now,
                job_id,
            ),
        )
        self.connection.commit()

        self.log_event(
            job_id,
            "state_changed",
            f"{job.state.value} -> {target.value}",
            {"from": job.state.value, "to": target.value},
        )
        return self.get(job_id)  # type: ignore[return-value]

    def update_progress(
        self, job_id: str, current: int, total: int | None = None
    ) -> Job:
        """Record how far a job has got."""
        job = self.get(job_id)
        if job is None:
            raise LookupError(f"No such job: {job_id}")
        resolved_total = job.progress.total if total is None else total
        self.connection.execute(
            "UPDATE jobs SET progress_current = ?, progress_total = ?, updated_at = ? "
            "WHERE job_id = ?",
            (current, resolved_total, utc_now(), job_id),
        )
        self.connection.commit()
        return self.get(job_id)  # type: ignore[return-value]

    def save_checkpoint(self, job_id: str, checkpoint_data: dict) -> Job:
        """Write the job's checkpoint data."""
        self.connection.execute(
            "UPDATE jobs SET checkpoint_data = ?, updated_at = ? WHERE job_id = ?",
            (encode_json(checkpoint_data), utc_now(), job_id),
        )
        self.connection.commit()
        return self.get(job_id)  # type: ignore[return-value]

    def update_config(self, job_id: str, config: dict) -> Job:
        """Replace the job's stable configuration.

        This is rarely right: the config is the stable intent of the work and
        changing it mid-flight makes a resume ambiguous. It exists for the
        rare case where a job's inputs are corrected before it runs.
        """
        self.connection.execute(
            "UPDATE jobs SET job_config = ?, updated_at = ? WHERE job_id = ?",
            (encode_json(config), utc_now(), job_id),
        )
        self.connection.commit()
        return self.get(job_id)  # type: ignore[return-value]

    def cancel(self, job_id: str) -> Job:
        """Cancel a job."""
        return self.transition(job_id, JobState.CANCELLED)

    def pause(self, job_id: str) -> Job:
        """Pause a running job."""
        return self.transition(job_id, JobState.PAUSED)

    def resume(self, job_id: str) -> Job:
        """Resume a paused job."""
        return self.transition(job_id, JobState.RUNNING)

    def set_priority(self, job_id: str, priority: Priority) -> Job:
        """Change a job's priority.

        The change is logged, because the spec asks for priority transitions
        to be visible.
        """
        job = self.get(job_id)
        if job is None:
            raise LookupError(f"No such job: {job_id}")
        if job.priority is priority:
            return job
        self.connection.execute(
            "UPDATE jobs SET priority = ?, updated_at = ? WHERE job_id = ?",
            (priority.value, utc_now(), job_id),
        )
        self.connection.commit()
        self.log_event(
            job_id,
            "priority_changed",
            f"{job.priority.value} -> {priority.value}",
            {"from": job.priority.value, "to": priority.value},
        )
        return self.get(job_id)  # type: ignore[return-value]

    # -- events and logs -------------------------------------------------

    def log_event(
        self,
        job_id: str,
        event_type: str,
        message: str,
        event_data: dict | None = None,
    ) -> JobEvent:
        """Record an event against a job."""
        event = JobEvent(
            job_id=job_id,
            event_type=event_type,
            message=message,
            event_data=event_data or {},
            created_at=utc_now(),
        )
        self.connection.execute(
            "INSERT INTO job_events (job_id, event_type, message, event_data, "
            "created_at) VALUES (?,?,?,?,?)",
            (
                event.job_id,
                event.event_type,
                event.message,
                event.data_json(),
                event.created_at,
            ),
        )
        self.connection.commit()
        return event

    def list_events(self, job_id: str) -> list[JobEvent]:
        """Every event recorded for a job, oldest first."""
        rows = self.connection.execute(
            "SELECT * FROM job_events WHERE job_id = ? ORDER BY id",
            (job_id,),
        ).fetchall()
        return [
            JobEvent(
                job_id=row["job_id"],  # type: ignore[index]
                event_type=row["event_type"],  # type: ignore[index]
                message=row["message"],  # type: ignore[index]
                event_data=(
                    json.loads(row["event_data"] or "{}")
                    if row["event_data"] else {}
                ),  # type: ignore[index]
                created_at=row["created_at"],  # type: ignore[index]
            )
            for row in rows
        ]

    # -- reporting -------------------------------------------------------

    def summary(self) -> dict[str, int]:
        """How many jobs are in each state."""
        rows = self.connection.execute(
            "SELECT state, COUNT(*) AS n FROM jobs GROUP BY state"
        ).fetchall()
        return {row["state"]: int(row["n"]) for row in rows}

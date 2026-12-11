"""Job, priority, state, and progress models."""

from __future__ import annotations

import enum
import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone


class Priority(str, enum.Enum):
    """The four confirmed priority levels, highest first."""

    CRITICAL = "critical"
    HIGH = "high"
    NORMAL = "normal"
    LOW = "low"

    @property
    def rank(self) -> int:
        """A lower number means the job is served sooner."""
        return _RANKS[self]

    @property
    def label(self) -> str:
        return self.value

    def is_higher_than(self, other: "Priority") -> bool:
        return self.rank < other.rank


_RANKS: dict[Priority, int] = {
    Priority.CRITICAL: 0,
    Priority.HIGH: 1,
    Priority.NORMAL: 2,
    Priority.LOW: 3,
}

#: The operations that run at each priority, per the confirmed hierarchy.
PRIORITY_OPERATIONS: dict[Priority, tuple[str, ...]] = {
    Priority.CRITICAL: ("recovery", "consistency"),
    Priority.HIGH: ("ingest", "ingestion", "replicate", "replication", "delete", "deletion"),
    Priority.NORMAL: ("metadata", "catalogue", "catalog"),
    Priority.LOW: ("thumbnail", "thumbnails", "index", "indexing", "integrity", "scan"),
}


class JobState(str, enum.Enum):
    """A job's lifecycle state."""

    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    NEEDS_REVIEW = "needs_review"

    @property
    def is_terminal(self) -> bool:
        """True when the job will never move again on its own."""
        return self in TERMINAL_STATES

    @property
    def is_active(self) -> bool:
        """True when the job is still doing work."""
        return self in (JobState.RUNNING, JobState.PAUSED)


TERMINAL_STATES = frozenset({
    JobState.SUCCEEDED,
    JobState.FAILED,
    JobState.CANCELLED,
})

#: States a job may move into from where it is now.
JOB_TRANSITIONS: dict[JobState, frozenset[JobState]] = {
    JobState.PENDING: frozenset({
        JobState.RUNNING, JobState.PAUSED, JobState.CANCELLED,
    }),
    JobState.RUNNING: frozenset({
        JobState.PAUSED, JobState.SUCCEEDED, JobState.FAILED,
        JobState.CANCELLED, JobState.NEEDS_REVIEW,
    }),
    JobState.PAUSED: frozenset({
        JobState.RUNNING, JobState.SUCCEEDED, JobState.FAILED,
        JobState.CANCELLED, JobState.NEEDS_REVIEW,
    }),
    JobState.NEEDS_REVIEW: frozenset({
        JobState.RUNNING, JobState.FAILED, JobState.CANCELLED,
    }),
    JobState.SUCCEEDED: frozenset(),
    JobState.FAILED: frozenset({JobState.RUNNING}),
    JobState.CANCELLED: frozenset(),
}


class InvalidJobTransition(Exception):
    """Raised when a job state change is not allowed."""

    def __init__(self, current: JobState, target: JobState, job_id: str | None = None):
        self.current = current
        self.target = target
        self.job_id = job_id
        where = f" on {job_id}" if job_id else ""
        super().__init__(
            f"Illegal job transition{where}: {current.value} -> {target.value}"
        )


def can_transition(current: JobState, target: JobState) -> bool:
    """True when moving between these job states is allowed."""
    return target in JOB_TRANSITIONS.get(current, frozenset())


def assert_transition(
    current: JobState, target: JobState, job_id: str | None = None
) -> None:
    """Raise :class:`InvalidJobTransition` if the move is not allowed."""
    if not can_transition(current, target):
        raise InvalidJobTransition(current, target, job_id)


def default_priority(job_type: str) -> Priority:
    """The priority an operation of this type runs at.

    The mapping follows the confirmed hierarchy: recovery first, then
    ingest/replicate/delete, then metadata/catalogue, then thumbnails,
    indexing and integrity scans.
    """
    lowered = (job_type or "").lower()
    for priority, operations in PRIORITY_OPERATIONS.items():
        for operation in operations:
            if operation in lowered:
                return priority
    return Priority.NORMAL


def utc_now() -> str:
    """Current UTC time as an ISO-8601 string with a ``Z`` suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def encode_json(payload: dict | None) -> str:
    """Serialise a job payload to the JSON stored in the database."""
    try:
        return json.dumps(payload or {}, separators=(",", ":"), sort_keys=True)
    except (TypeError, ValueError):
        return "{}"


def decode_json(raw: str | None) -> dict:
    """Parse a job payload, treating anything unusable as empty."""
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def worker_thread_limit(
    override: int | None = None,
    fraction: float = 0.70,
    minimum: int = 1,
) -> int:
    """The number of workers to run, about 70% of available CPU threads.

    The limit is deliberately device-dependent: ``os.cpu_count()`` can report
    a small number on a modest machine or count each hyperthread as a core, so
    the percentage is applied to whatever this device reports. An explicit
    override wins, and the result is never below one worker.
    """
    if override is not None:
        return max(1, int(override))

    available = os.cpu_count() or 1
    if not available:
        available = 1

    computed = int(available * fraction)
    return max(minimum, computed)


@dataclass(frozen=True)
class JobProgress:
    """How far a job has got, as current out of total."""

    current: int = 0
    total: int = 0

    @property
    def is_bounded(self) -> bool:
        """True when a total is known, so a percentage can be shown."""
        return self.total > 0

    @property
    def fraction(self) -> float | None:
        """Completion between 0.0 and 1.0, or None when the total is unknown."""
        if not self.is_bounded:
            return None
        return max(0.0, min(1.0, self.current / self.total))

    @property
    def percent(self) -> int | None:
        """Completion as a whole percentage."""
        ratio = self.fraction
        return None if ratio is None else int(ratio * 100)

    def with_advance(self, amount: int = 1) -> "JobProgress":
        """A progress object advanced by ``amount`` units."""
        return JobProgress(current=self.current + amount, total=self.total)


@dataclass
class Job:
    """One unit of work, as stored in the ``jobs`` table."""

    job_id: str
    job_type: str
    priority: Priority = Priority.NORMAL
    state: JobState = JobState.PENDING
    parent_job_id: str | None = None
    #: The monotonically increasing row id. Used as the final tiebreak when
    #: ordering jobs, because ``created_at`` only has millisecond resolution
    #: and two jobs can share a timestamp.
    row_id: int = 0
    job_config: dict = field(default_factory=dict)
    checkpoint_data: dict = field(default_factory=dict)
    progress: JobProgress = field(default_factory=JobProgress)
    attempt_count: int = 0
    error_message: str | None = None
    created_at: str = field(default_factory=utc_now)
    started_at: str | None = None
    finished_at: str | None = None
    updated_at: str = field(default_factory=utc_now)

    @property
    def is_parent(self) -> bool:
        """True when other jobs may be attached to this one.

        A parent is identified by its type rather than by a flag, so the
        unit of work that owns the children decides that in its own code.
        """
        return self.job_type.endswith("_batch")

    @property
    def is_active(self) -> bool:
        return self.state.is_active

    def to_row(self) -> dict:
        """The job as a dictionary ready for a database insert."""
        return {
            "job_id": self.job_id,
            "parent_job_id": self.parent_job_id,
            "job_type": self.job_type,
            "priority": self.priority.value,
            "state": self.state.value,
            "job_config": encode_json(self.job_config),
            "checkpoint_data": encode_json(self.checkpoint_data),
            "progress_current": self.progress.current,
            "progress_total": self.progress.total,
            "attempt_count": self.attempt_count,
            "error_message": self.error_message,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_row(cls, row: object) -> "Job":
        return cls(
            job_id=row["job_id"],  # type: ignore[index]
            row_id=row["id"],  # type: ignore[index]
            parent_job_id=row["parent_job_id"],  # type: ignore[index]
            job_type=row["job_type"],  # type: ignore[index]
            priority=Priority(row["priority"]),  # type: ignore[index]
            state=JobState(row["state"]),  # type: ignore[index]
            job_config=decode_json(row["job_config"]),  # type: ignore[index]
            checkpoint_data=decode_json(row["checkpoint_data"]),  # type: ignore[index]
            progress=JobProgress(
                current=row["progress_current"],  # type: ignore[index]
                total=row["progress_total"],  # type: ignore[index]
            ),
            attempt_count=row["attempt_count"],  # type: ignore[index]
            error_message=row["error_message"],  # type: ignore[index]
            created_at=row["created_at"],  # type: ignore[index]
            started_at=row["started_at"],  # type: ignore[index]
            finished_at=row["finished_at"],  # type: ignore[index]
            updated_at=row["updated_at"],  # type: ignore[index]
        )


@dataclass(frozen=True)
class JobEvent:
    """Something noteworthy that happened to a job."""

    job_id: str
    event_type: str
    message: str
    event_data: dict | None = None
    created_at: str = ""

    def data_json(self) -> str:
        return encode_json(self.event_data or {})
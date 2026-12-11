"""The worker pool.

Jobs run on a bounded thread pool. The pool size is device-dependent: about
70% of the CPU threads this machine reports, so a modest machine stays
usable while a bigger one gets real parallelism.

A running job is handed a :class:`JobContext`. The context owns the two
things a job needs to be safely resumable: the checkpoint, which records how
far the job got, and the cancellation flag, which lets a job stop between
units of work.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

from pam.jobs.checkpoint import Checkpoint
from pam.jobs.models import Job, JobState, worker_thread_limit
from pam.jobs.scheduler import JobScheduler

logger = logging.getLogger(__name__)


class JobCancelled(Exception):
    """Raised inside a job when the job has been asked to stop."""


@dataclass
class JobContext:
    """What a running job is given to work with."""

    job: Job
    scheduler: JobScheduler
    checkpoint: Checkpoint
    _cancelled: threading.Event = field(default_factory=threading.Event)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # -- cancellation ----------------------------------------------------

    def cancel(self) -> None:
        """Ask the job to stop at its next safe point."""
        self._cancelled.set()

    @property
    def cancelled(self) -> bool:
        """True when the job has been asked to stop."""
        return self._cancelled.is_set()

    def raise_if_cancelled(self) -> None:
        """Stop the job if it has been cancelled.

        A job calls this between units of work, so a cancelled job always
        stops on a checkpoint boundary and never halfway through one item.
        """
        if self.cancelled:
            raise JobCancelled(f"Job {self.job.job_id} was cancelled")

    # -- progress --------------------------------------------------------

    def set_total(self, total: int) -> None:
        """Tell PAM how much work this job has."""
        self.scheduler.update_progress(self.job.job_id, 0, total)

    def report_progress(self, current: int, total: int | None = None) -> None:
        """Record progress without checkpointing."""
        self.scheduler.update_progress(self.job.job_id, current, total)

    # -- checkpointing ---------------------------------------------------

    def save_checkpoint(
        self,
        cursor: str | None = None,
        processed: int | None = None,
        total: int | None = None,
        **details: Any,
    ) -> Checkpoint:
        """Record and persist the position in the job's work.

        The checkpoint is written to the database before the job continues,
        so a crash leaves the last position the job actually reached rather
        than an optimistic guess.
        """
        with self._lock:
            self.checkpoint = self.checkpoint.advance(
                cursor=cursor,
                processed=processed,
                total=total,
                **details,
            )
            self.scheduler.save_checkpoint(
                self.job.job_id, {"raw": self.checkpoint.to_json()}
            )
            self.scheduler.update_progress(
                self.job.job_id,
                self.checkpoint.processed,
                self.checkpoint.total or self.job.progress.total,
            )
            return self.checkpoint

    def load_checkpoint(self) -> Checkpoint:
        """The checkpoint as stored in the database."""
        job = self.scheduler.get(self.job.job_id)
        if job is None:
            return self.checkpoint
        raw = job.checkpoint_data.get("raw") if job.checkpoint_data else None
        if not raw:
            return self.checkpoint
        return Checkpoint.from_json(raw)


#: A job function receives a :class:`JobContext` and does the work.
JobFunction = Callable[[JobContext], Any]


class JobWorker:
    """Runs jobs on a bounded thread pool.

    Jobs are pulled from the scheduler in priority order, so the highest
    priority pending job is always the next one to start. A job that raises
    is marked failed with its error message; nothing is silently swallowed.
    """

    def __init__(
        self,
        scheduler: JobScheduler,
        thread_limit: int | None = None,
        worker_fraction: float = 0.70,
        connection_factory=None,
    ):
        self.scheduler = scheduler
        self.thread_limit = worker_thread_limit(thread_limit, worker_fraction)
        self._executor: ThreadPoolExecutor | None = None
        self._futures: dict[str, Future] = {}
        self._lock = threading.Lock()
        # Worker threads need their own SQLite connection. When the
        # scheduler was given a connection factory, the pool uses it; when
        # it was not, the scheduler's own connection is reused and the job
        # functions must not touch the database directly.
        self._connection_factory = connection_factory or getattr(
            scheduler, "_connection_factory", None
        )

    # -- pool lifecycle --------------------------------------------------

    def start(self) -> None:
        """Start the thread pool."""
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=self.thread_limit,
                thread_name_prefix="pam-job",
            )
            logger.info("Job worker pool started with %d workers", self.thread_limit)

    def shutdown(self, wait: bool = True) -> None:
        """Stop the thread pool."""
        if self._executor is not None:
            self._executor.shutdown(wait=wait)
            self._executor = None
            logger.info("Job worker pool stopped")

    def __enter__(self) -> "JobWorker":
        self.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self.shutdown()

    # -- running ---------------------------------------------------------

    def submit(
        self,
        job_id: str,
        function: JobFunction,
        checkpoint: Checkpoint | None = None,
    ) -> Future:
        """Run one job's function on the pool."""
        self.start()
        future = self._executor.submit(  # type: ignore[union-attr]
            self._run, job_id, function, checkpoint
        )
        with self._lock:
            self._futures[job_id] = future
        return future

    def run_next(self, function: JobFunction) -> Future | None:
        """Run the highest priority pending job.

        Returns None when there is nothing pending.
        """
        job = self.scheduler.next_job()
        if job is None:
            return None
        return self.submit(job.job_id, function)

    def _scheduler_for_thread(self) -> JobScheduler:
        """A scheduler usable from the calling thread.

        When the caller supplied a connection factory, the scheduler is
        rebuilt around it so each worker thread gets its own SQLite
        connection.
        """
        if self._connection_factory is None:
            return self.scheduler
        return JobScheduler(
            self._connection_factory(),
            connection_factory=self._connection_factory,
        )

    def _run(
        self,
        job_id: str,
        function: JobFunction,
        checkpoint: Checkpoint | None,
    ) -> Any:
        """The body the pool runs for one job."""
        scheduler = self._scheduler_for_thread()
        job = scheduler.get(job_id)
        if job is None:
            raise LookupError(f"No such job: {job_id}")

        scheduler.transition(job_id, JobState.RUNNING)
        context = JobContext(
            job=job,
            scheduler=scheduler,
            checkpoint=checkpoint or Checkpoint(),
        )

        try:
            result = function(context)
        except JobCancelled:
            scheduler.transition(job_id, JobState.CANCELLED)
            logger.info("Job %s was cancelled", job_id)
            return None
        except Exception as exc:
            logger.exception("Job %s failed", job_id)
            scheduler.transition(job_id, JobState.FAILED, error_message=str(exc))
            raise
        else:
            scheduler.transition(job_id, JobState.SUCCEEDED)
            return result

    # -- inspection ------------------------------------------------------

    def wait_for(self, job_id: str, timeout: float | None = None) -> Any:
        """Wait for a job to finish and return its result."""
        with self._lock:
            future = self._futures.get(job_id)
        if future is None:
            raise LookupError(f"No running job: {job_id}")
        return future.result(timeout=timeout)

    def is_running(self, job_id: str) -> bool:
        """True when the job is currently running on the pool."""
        with self._lock:
            future = self._futures.get(job_id)
        return future is not None and not future.done()

    def running_job_ids(self) -> list[str]:
        """The ids of the jobs currently on the pool."""
        with self._lock:
            return [j for j, f in self._futures.items() if not f.done()]

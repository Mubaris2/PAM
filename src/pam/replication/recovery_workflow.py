"""The recovery workflow: turning a broken copy back into a healthy one.

This module sits between the recovery screen and the two lower layers
that already do the work:

* :class:`~pam.replication.recovery.ReplicaRecovery` knows how to find
  a healthy source and re-copy a broken replica, re-hashing the result
  before calling it healthy.
* The job system knows how to run work in the background, with
  priorities, checkpoints and a persistent record of what happened.

The workflow's job is to tie the two together and to hold the rules
that the screen depends on:

* **Recovery needs explicit confirmation.** Restoring a copy means
  overwriting a file on a storage space, and the user is the one who
  decides that a corrupted file should be replaced rather than kept.
* **A corrupted copy is never silently treated as healthy.** The
  restored bytes are re-hashed against the logical media's content
  hash, and only an exact match returns the replica to ``verified``.
  A copy that does not match comes back ``corrupted``, which is what
  it is.
* **Recovery restores the two-copy rule, nothing more.** It re-copies
  and re-verifies. It never deletes anything else, and it never marks
  anything healthy on the strength of the copy having succeeded.

**Why jobs at all.** A recovery may involve gigabytes, and the user
may want to walk away while it happens. The jobs give the work a
persistent record, a priority (recovery is *critical* work, served
before everything else) and a place to report progress from. The
screen shows the job's progress and its result.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass, field
from pathlib import Path

from pam.jobs.models import Job, Priority
from pam.jobs.scheduler import JobScheduler
from pam.replication.models import Replica
from pam.replication.recovery import (
    RecoveryCandidate,
    RecoveryConfirmationRequired,
    RecoveryOutcome,
    RecoveryResult,
    RecoveryStatus,
    ReplicaRecovery,
)
from pam.replication.repository import IndependenceCounter, ReplicaRepository
from pam.replication.state_machine import ReplicaState

logger = logging.getLogger(__name__)


class RecoveryJobState(str, enum.Enum):
    """How a recovery job stands."""

    #: The job has been created and is waiting to run.
    PENDING = "pending"

    #: The job is running.
    RUNNING = "running"

    #: The job finished and the copy was restored and verified.
    SUCCEEDED = "succeeded"

    #: The job finished but the copy was not restored.
    FAILED = "failed"

    #: The job was cancelled.
    CANCELLED = "cancelled"

    #: The job needs a person to look at it.
    NEEDS_REVIEW = "needs_review"


@dataclass
class RecoveryItem:
    """One media item that has lost a copy, and where it can be got from.

    This is what the screen shows. It carries the facts the user needs
    in order to decide:

    * how many **verified independent copies** the item still has (the
      two-copy rule needs two),
    * what is **broken** and where,
    * which **healthy source** the copy would be restored from, and
    * whether restoring it would put the item back above the rule.
    """

    media_id: str
    filename: str
    broken_storage_id: str
    broken_path: str
    broken_state: ReplicaState
    source_path: str
    verified_count: int = 0
    detail: str = ""

    @property
    def is_healthy_source(self) -> bool:
        """True when a healthy copy is available to restore from."""
        return bool(self.source_path)

    @property
    def state_label(self) -> str:
        """How the broken copy is worded for the user."""
        return (
            "corrupted"
            if self.broken_state is ReplicaState.CORRUPTED
            else "missing"
        )


@dataclass
class RecoveryReport:
    """The whole picture: what is broken and what can be restored."""

    items: list[RecoveryItem] = field(default_factory=list)
    #: The items with no healthy source at all. They cannot be
    #: recovered, and they are shown so the user knows they exist.
    unrecoverable: list[RecoveryItem] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.items)

    @property
    def insufficient(self) -> list[RecoveryItem]:
        """The items that no longer satisfy the two-copy rule."""
        return [item for item in self.items if item.verified_count < 2]


class RecoveryWorkflow:
    """Finds what is broken, restores what can be restored, and reports.

    The workflow is read-only until the user confirms, and the
    confirmation is not a formality: the screen passes ``confirmed=True``
    only after the user has answered the dialog.
    """

    def __init__(
        self,
        connection,
        recovery: ReplicaRecovery | None = None,
        repository: ReplicaRepository | None = None,
        counter: IndependenceCounter | None = None,
        scheduler: JobScheduler | None = None,
    ):
        self.connection = connection
        self.repository = repository or ReplicaRepository(connection)
        self.counter = counter or IndependenceCounter(connection)
        self.recovery = recovery or ReplicaRecovery(
            connection, repository=self.repository
        )
        self.scheduler = scheduler or JobScheduler(connection)

    # -- finding what is broken -------------------------------------------

    def report(self) -> RecoveryReport:
        """The full picture: what is broken and what can be restored.

        An item is shown when it has fewer than two verified independent
        copies, which is the state the archive is actually in trouble
        in. Items with no healthy source at all are listed separately,
        because they cannot be fixed by recovering.
        """
        result = RecoveryReport()

        for replica in self.repository.list_all():
            if replica.state not in (
                ReplicaState.CORRUPTED,
                ReplicaState.MISSING,
            ):
                continue

            item = self._item_for(replica)
            if item.is_healthy_source:
                result.items.append(item)
            else:
                result.unrecoverable.append(item)

        result.items.sort(key=lambda i: (i.verified_count, i.media_id))
        result.unrecoverable.sort(key=lambda i: (i.verified_count, i.media_id))
        return result

    def _item_for(self, replica: Replica) -> RecoveryItem:
        """Build the screen's view of one broken replica."""
        row = self.connection.execute(
            "SELECT original_filename FROM logical_media WHERE media_id = ?",
            (replica.media_id,),
        ).fetchone()

        source = self.recovery.healthy_source(
            replica.media_id, exclude=replica.storage_id
        )

        return RecoveryItem(
            media_id=replica.media_id,
            filename=(row["original_filename"] if row else "") or "",
            broken_storage_id=replica.storage_id,
            broken_path=replica.replica_path,
            broken_state=replica.state,
            source_path=str(source) if source is not None else "",
            verified_count=self.counter.independent_verified_count(replica.media_id),
            detail=(
                "The copy was corrupted"
                if replica.state is ReplicaState.CORRUPTED
                else "The copy is missing"
            ),
        )

    def candidates(self) -> list[RecoveryCandidate]:
        """The broken replicas that could be restored, and from where."""
        return self.recovery.candidates()

    # -- confirming -------------------------------------------------------

    def request_confirmation(
        self, items: list[RecoveryItem] | None = None
    ) -> str:
        """Build the text the user approves.

        The wording names the broken copy and where the replacement
        comes from, because overwriting a file on a storage space is not
        something to do behind the user's back.
        """
        if items is None:
            items = self.report().items

        if not items:
            return "There is nothing to recover."

        lines = [
            f"The following {len(items)} cop"
            f"{'y needs' if len(items) == 1 else 'ies need'} to be restored:",
            "",
        ]
        for item in items:
            lines.append(f"  - {item.broken_path}")
            lines.append(
                f"      {item.detail}; restored from {item.source_path}"
            )
        lines += [
            "",
            "The corrupted copy will be overwritten with a verified copy "
            "from the source above. Continue?",
        ]
        return "\n".join(lines)

    # -- recovering --------------------------------------------------------

    def recover(
        self,
        items: list[RecoveryItem] | None = None,
        confirmed: bool = False,
    ) -> RecoveryOutcome:
        """Restore the broken copies.

        The user must confirm first. Every restored copy is re-hashed
        after it is written, so nothing is called healthy on the
        strength of the copy having succeeded.
        """
        if not confirmed:
            raise RecoveryConfirmationRequired()

        candidates = self._candidates_for(items)
        return self.recovery.recover(candidates=candidates, confirmed=True)

    def _candidates_for(
        self, items: list[RecoveryItem] | None
    ) -> list[RecoveryCandidate]:
        """Turn the screen's items into the lower layer's candidates."""
        if items is None:
            return self.recovery.candidates()

        available = {
            (c.media_id, c.storage_id, c.replica_path): c
            for c in self.recovery.candidates()
        }

        chosen: list[RecoveryCandidate] = []
        for item in items:
            key = (item.media_id, item.broken_storage_id, item.broken_path)
            candidate = available.get(key)
            if candidate is not None:
                chosen.append(candidate)
        return chosen

    # -- jobs --------------------------------------------------------------

    def create_recovery_jobs(
        self, items: list[RecoveryItem] | None = None
    ) -> list[str]:
        """Create a critical-priority job per broken copy.

        Recovery is the most important work PAM does — the archive is
        *in trouble* while this is outstanding — so it is queued at the
        critical priority and is served before anything else.
        """
        if items is None:
            items = self.report().items

        candidates = self._candidates_for(items)
        if not candidates:
            return []

        parent = self.scheduler.create_job(
            "recover_replicas",
            {"count": len(candidates)},
            priority=Priority.CRITICAL,
            total=len(candidates),
        )

        job_ids: list[str] = []
        for candidate in candidates:
            child = self.scheduler.create_child(
                parent.job_id,
                "recover_replica",
                {
                    "media_id": candidate.media_id,
                    "storage_id": candidate.storage_id,
                    "replica_path": candidate.replica_path,
                    "source_path": candidate.source_path,
                },
            )
            job_ids.append(child.job_id)
        return job_ids

    def job_for(self, media_id: str, storage_id: str) -> Job | None:
        """The most recent recovery job for one broken copy."""
        jobs = self.scheduler.list_jobs(job_type="recover_replica")
        for job in jobs:
            config = job.job_config
            if (
                config.get("media_id") == media_id
                and config.get("storage_id") == storage_id
            ):
                return job
        return None

    def job_state(self, job: Job | None) -> RecoveryJobState:
        """How a recovery job stands, in the screen's own words."""
        if job is None:
            return RecoveryJobState.PENDING
        return RecoveryJobState(job.state.value)

    def progress_of(self, job: Job | None) -> tuple[int, int]:
        """How far a recovery job has got."""
        if job is None:
            return (0, 0)
        return (job.progress.current, job.progress.total)


__all__ = [
    "RecoveryConfirmationRequired",
    "RecoveryItem",
    "RecoveryJobState",
    "RecoveryOutcome",
    "RecoveryReport",
    "RecoveryResult",
    "RecoveryStatus",
    "RecoveryWorkflow",
]

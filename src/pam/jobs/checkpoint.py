"""Job checkpoints.

A checkpoint is a job's own record of how far it got. It is deliberately kept
separate from ``job_config``, which holds the stable intent of the work: the
config says *what* should be done, the checkpoint says *how far it has got*.
Conflating the two is what makes resumption unsafe, because a half-finished
job would then look like a fresh request.

A checkpoint is always written back to the database before the job continues,
so an interrupted job leaves behind the last honest position rather than an
optimistic guess.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from pam.jobs.models import JobProgress, utc_now

logger = logging.getLogger(__name__)


class CheckpointError(Exception):
    """Raised when a checkpoint cannot be applied."""


def encode(payload: dict | None) -> str:
    """Serialise a checkpoint payload for storage."""
    try:
        return json.dumps(payload or {}, separators=(",", ":"), sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise CheckpointError(f"Checkpoint data is not serialisable: {exc}") from exc


def decode(raw: str | None) -> dict:
    """Parse a stored checkpoint, treating anything unusable as empty."""
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


@dataclass
class Checkpoint:
    """A resumable position inside a job's work."""

    #: The key of the unit of work to resume from, e.g. a media id or file
    #: id. ``None`` means the job has not started on anything yet.
    cursor: str | None = None
    #: How many units are done.
    processed: int = 0
    #: How many units are known, when that is known.
    total: int | None = None
    #: Anything else the job needs to resume, kept flat and JSON-friendly.
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        """True when nothing has been recorded yet."""
        return self.cursor is None and self.processed == 0 and not self.details

    @property
    def progress(self) -> JobProgress:
        """The checkpoint as a progress object."""
        return JobProgress(current=self.processed, total=self.total or 0)

    def advance(
        self,
        cursor: str | None = None,
        processed: int | None = None,
        total: int | None = None,
        **details: Any,
    ) -> "Checkpoint":
        """A new checkpoint a step further on.

        The old checkpoint is left untouched: a job holds the newest one and
        writes it out, so an interrupted job never leaves a half-updated
        checkpoint behind.
        """
        return Checkpoint(
            cursor=cursor if cursor is not None else self.cursor,
            processed=processed if processed is not None else self.processed,
            total=total if total is not None else self.total,
            details={**self.details, **details},
        )

    def to_json(self) -> str:
        """Serialise the whole checkpoint for storage."""
        payload = {
            "cursor": self.cursor,
            "processed": self.processed,
            "total": self.total,
            "details": self.details,
            "updated_at": utc_now(),
        }
        return encode(payload)

    @classmethod
    def from_json(cls, raw: str | None) -> "Checkpoint":
        """Rebuild a checkpoint from stored JSON.

        Missing keys are interpreted as "no progress", which is the safe
        reading: an unreadable checkpoint must resume from the start rather
        than skip work that was never proven done.
        """
        payload = decode(raw)
        details = payload.get("details")
        if not isinstance(details, dict):
            details = {}
        total = payload.get("total")
        processed = payload.get("processed")
        return cls(
            cursor=payload.get("cursor"),
            processed=int(processed) if isinstance(processed, int) else 0,
            total=int(total) if isinstance(total, int) else None,
            details=details,
        )

    def merges_with(self, other: "Checkpoint") -> bool:
        """True when two checkpoints describe the same unit of work."""
        return self.cursor == other.cursor and self.processed == other.processed
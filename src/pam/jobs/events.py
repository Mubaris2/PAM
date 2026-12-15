"""Deciding which events are worth telling the user about.

PAM does a lot of work in the background. Most of it is quiet: a
thumbnail being made, a catalogue index being written, a metadata field
being read. The user does not need to be told about those, or the
notifications become noise and the user turns them off — and a user who
has turned them off hears nothing about the thing that mattered.

So this module holds the **classification**, away from any user
interface. It answers two questions about an event:

* Is it important? (The "important only" setting decides what happens
  to important events.)
* If it is worth showing, what does it say and where should the user be
  taken when they click it?

The classification is deliberately a pure function of the job and the
event, so it can be tested without a desktop, a database or a D-Bus bus.

**What counts as important**, per the specification:

* a job finishing at **High** or **Critical** priority — those are the
  jobs that touch the archive itself (ingestion, replication, deletion,
  recovery);
* a job that **failed**, or that ended up **needing review** — those
  need a person;
* **corruption detection** — a copy that no longer matches its hash;
* **deletion completion**;
* **recovery results** — a copy was restored, or could not be.

Anything else — a Normal catalogue job, a Low thumbnail job — is a
*routine* event. It is shown only when the user has asked for **all**
notifications.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field

from pam.jobs.models import Job, JobState, Priority


class EventImportance(str, enum.Enum):
    """How much an event deserves the user's attention."""

    ROUTINE = "routine"
    IMPORTANT = "important"


class EventKind(str, enum.Enum):
    """What kind of thing happened."""

    JOB_FINISHED = "job_finished"
    JOB_FAILED = "job_failed"
    NEEDS_REVIEW = "needs_review"
    CORRUPTION = "corruption"
    DELETION = "deletion"
    RECOVERY = "recovery"
    ERROR = "error"


#: The event types the job system records that mean something specific.
#: The recovery manager writes ``recovered`` and ``needs_review``; the
#: scheduler writes ``state_changed`` for every move.
EVENT_TYPES: dict[str, EventKind] = {
    "corruption_detected": EventKind.CORRUPTION,
    "corrupted": EventKind.CORRUPTION,
    "deletion_completed": EventKind.DELETION,
    "deleted": EventKind.DELETION,
    "recovery_completed": EventKind.RECOVERY,
    "recovered": EventKind.RECOVERY,
    "recovery_failed": EventKind.RECOVERY,
    "needs_review": EventKind.NEEDS_REVIEW,
    "error": EventKind.ERROR,
}


#: Which section of the application each kind of event belongs to. The
#: action button on the notification takes the user there.
SECTION_FOR_KIND: dict[EventKind, str] = {
    EventKind.JOB_FINISHED: "",
    EventKind.JOB_FAILED: "",
    EventKind.NEEDS_REVIEW: "Deletion",
    EventKind.CORRUPTION: "Storage",
    EventKind.DELETION: "Deletion",
    EventKind.RECOVERY: "Deletion",
    EventKind.ERROR: "",
}


#: Which section each kind of *job* belongs to. The recovery jobs live
#: on the Recovery tab of the Deletion section, and the catalogue jobs
#: on the Catalogue section.
SECTION_FOR_JOB_TYPE: dict[str, str] = {
    "ingest": "Ingestion",
    "ingestion": "Ingestion",
    "replicate": "Storage",
    "replication": "Storage",
    "delete": "Deletion",
    "deletion": "Deletion",
    "delete_source": "Deletion",
    "delete_source_batch": "Deletion",
    "recovery": "Deletion",
    "catalogue": "Catalogue",
    "catalogue_generation": "Catalogue",
    "catalog": "Catalogue",
    "thumbnail": "Archive",
    "thumbnails": "Archive",
}


def section_for_job_type(job_type: str) -> str:
    """The section a job belongs to, or an empty string when it has none."""
    lowered = (job_type or "").lower()
    for operation, section in SECTION_FOR_JOB_TYPE.items():
        if operation in lowered:
            return section
    return ""


@dataclass(frozen=True)
class ImportantEvent:
    """An event that has been judged worth telling the user about."""

    kind: EventKind
    importance: EventImportance
    summary: str
    body: str
    section: str = ""
    job_id: str | None = None
    media_ids: tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_important(self) -> bool:
        return self.importance is EventImportance.IMPORTANT

    @property
    def action_label(self) -> str:
        """The label of the button that takes the user to the section."""
        return f"Open {self.section}" if self.section else "Open"


def classify_job_event(
    job: Job | None,
    event_type: str = "",
    message: str = "",
    event_data: dict | None = None,
) -> ImportantEvent:
    """Judge one job event.

    The job may be ``None`` when the event is not attached to one — a
    corruption found by an integrity scan, say. The result is always an
    event; whether it is *important* is what the caller asks about.
    """
    data = event_data or {}
    kind = EVENT_TYPES.get(event_type)

    if kind is None and job is not None:
        kind = _kind_from_job_state(job)

    if kind is None:
        return ImportantEvent(
            kind=EventKind.JOB_FINISHED,
            importance=EventImportance.ROUTINE,
            summary=message or "Something happened",
            body=message or "",
            job_id=job.job_id if job else None,
        )

    if kind in (EventKind.CORRUPTION, EventKind.DELETION, EventKind.RECOVERY):
        return ImportantEvent(
            kind=kind,
            importance=EventImportance.IMPORTANT,
            summary=_summary_for(kind, message),
            body=message,
            section=SECTION_FOR_KIND[kind],
            job_id=job.job_id if job else None,
            media_ids=tuple(data.get("media_ids") or ()),
        )

    if kind is EventKind.NEEDS_REVIEW:
        return ImportantEvent(
            kind=kind,
            importance=EventImportance.IMPORTANT,
            summary=_summary_for(kind, message),
            body=message or "A job needs a person to look at it",
            section=SECTION_FOR_KIND[kind],
            job_id=job.job_id if job else None,
        )

    if kind is EventKind.ERROR:
        return ImportantEvent(
            kind=kind,
            importance=EventImportance.IMPORTANT,
            summary=_summary_for(kind, message),
            body=message,
            section=section_for_job_type(job.job_type) if job else "",
            job_id=job.job_id if job else None,
        )

    # A job that finished, failed, or needs review.
    assert job is not None
    return _classify_job_state(job, message)


def _kind_from_job_state(job: Job) -> EventKind | None:
    """The kind of event a job's current state represents."""
    if job.state is JobState.FAILED:
        return EventKind.JOB_FAILED
    if job.state is JobState.NEEDS_REVIEW:
        return EventKind.NEEDS_REVIEW
    if job.state is JobState.SUCCEEDED:
        return EventKind.JOB_FINISHED
    return None


def _classify_job_state(job: Job, message: str) -> ImportantEvent:
    """Judge a job by the state it has reached."""
    section = section_for_job_type(job.job_type)

    if job.state is JobState.FAILED:
        detail = job.error_message or message or "The job failed"
        return ImportantEvent(
            kind=EventKind.JOB_FAILED,
            importance=EventImportance.IMPORTANT,
            summary=f"{job.job_type} failed",
            body=detail,
            section=section,
            job_id=job.job_id,
        )

    if job.state is JobState.NEEDS_REVIEW:
        return ImportantEvent(
            kind=EventKind.NEEDS_REVIEW,
            importance=EventImportance.IMPORTANT,
            summary=f"{job.job_type} needs review",
            body=message or "The job could not be recovered safely",
            section=section or SECTION_FOR_KIND[EventKind.NEEDS_REVIEW],
            job_id=job.job_id,
        )

    if job.state is JobState.SUCCEEDED:
        important = job.priority in (Priority.CRITICAL, Priority.HIGH)
        return ImportantEvent(
            kind=EventKind.JOB_FINISHED,
            importance=(
                EventImportance.IMPORTANT
                if important
                else EventImportance.ROUTINE
            ),
            summary=f"{job.job_type} finished",
            body=message or f"The {job.job_type} job completed",
            section=section,
            job_id=job.job_id,
        )

    return ImportantEvent(
        kind=EventKind.JOB_FINISHED,
        importance=EventImportance.ROUTINE,
        summary=f"{job.job_type} is {job.state.value}",
        body=message or "",
        section=section,
        job_id=job.job_id,
    )


def _summary_for(kind: EventKind, message: str) -> str:
    """A short title for an event that is not a job state change."""
    if message:
        first = message.strip().splitlines()[0]
        if first:
            return first[:120]
    return {
        EventKind.CORRUPTION: "A copy was found to be corrupted",
        EventKind.DELETION: "Deletion finished",
        EventKind.RECOVERY: "Recovery finished",
        EventKind.NEEDS_REVIEW: "A job needs review",
        EventKind.ERROR: "Something went wrong",
    }.get(kind, "PAM")


def classify_corruption(
    corrupted: int,
    missing: int = 0,
    media_ids: list[str] | None = None,
) -> ImportantEvent:
    """The event for an integrity scan that found damaged copies."""
    parts = [f"{corrupted} corrupted"]
    if missing:
        parts.append(f"{missing} missing")
    return ImportantEvent(
        kind=EventKind.CORRUPTION,
        importance=EventImportance.IMPORTANT,
        summary="PAM found damaged copies",
        body="Integrity check: " + ", ".join(parts),
        section=SECTION_FOR_KIND[EventKind.CORRUPTION],
        media_ids=tuple(media_ids or ()),
    )


def classify_deletion(
    deleted: int,
    failed: int = 0,
    media_ids: list[str] | None = None,
) -> ImportantEvent:
    """The event for a finished deletion."""
    body = f"{deleted} source file(s) deleted"
    if failed:
        body += f", {failed} failed"
    return ImportantEvent(
        kind=EventKind.DELETION,
        importance=EventImportance.IMPORTANT,
        summary="Deletion finished",
        body=body,
        section=SECTION_FOR_KIND[EventKind.DELETION],
        media_ids=tuple(media_ids or ()),
    )


def classify_recovery(
    restored: int,
    failed: int = 0,
    media_ids: list[str] | None = None,
) -> ImportantEvent:
    """The event for a finished recovery."""
    body = f"{restored} copy/copies restored"
    if failed:
        body += f", {failed} failed"
    return ImportantEvent(
        kind=EventKind.RECOVERY,
        importance=EventImportance.IMPORTANT,
        summary="Recovery finished",
        body=body,
        section=SECTION_FOR_KIND[EventKind.RECOVERY],
        media_ids=tuple(media_ids or ()),
    )


__all__ = [
    "EVENT_TYPES",
    "SECTION_FOR_KIND",
    "SECTION_FOR_JOB_TYPE",
    "EventImportance",
    "EventKind",
    "ImportantEvent",
    "classify_corruption",
    "classify_deletion",
    "classify_job_event",
    "classify_recovery",
    "section_for_job_type",
]

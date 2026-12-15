"""The log and events of one job.

**Timestamps are stored in UTC and shown in IST.** The database always
holds UTC; only the display is converted. A timestamp stored in local
time is wrong once the user travels, and DST would make it wrong twice
a year. The conversion happens here, at the last possible moment, so
there is exactly one place where it can go wrong.

**The log is read-only.** PAM does not let the user type into a job's
log: the log is a record of what happened, and a record the user can
edit is not a record.

**The events are shown as well as the messages.** A job's events are
the structured facts — the state changes, the priority changes, the
retries — and they are what the user reads when something went wrong.
The raw text is underneath them, for the detail.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pam.jobs.models import JobEvent
from pam.jobs.scheduler import JobScheduler

logger = logging.getLogger(__name__)


#: The timezone the user sees. The application is used in India, and
#: the spec asks for IST in the display.
DISPLAY_TIMEZONE = "Asia/Kolkata"


def display_timezone():
    """The timezone the timestamps are shown in.

    ``zoneinfo`` reads the system's timezone database. If the database
    is missing — a stripped-down container, for instance — the zone
    cannot be loaded, and a fixed UTC+5:30 offset is used instead.
    IST has no daylight saving, so the fixed offset is correct for
    every date the application will ever show.
    """
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(DISPLAY_TIMEZONE)
    except Exception:  # noqa: BLE001 - no tzdata must not stop the app
        from datetime import timedelta

        return timezone(timedelta(hours=5, minutes=30), "IST")


def format_timestamp(raw: str | None, with_time: bool = True) -> str:
    """A stored UTC timestamp, shown in IST.

    A timestamp that cannot be parsed is shown as it was stored rather
    than as an empty cell: something is better than nothing when the
    user is trying to work out what happened.
    """
    if not raw:
        return ""

    text = raw.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    local = parsed.astimezone(display_timezone())
    if with_time:
        return local.strftime("%d %b %Y, %H:%M:%S")
    return local.strftime("%d %b %Y")


class JobLogView(QWidget):
    """The events and the log of one job."""

    def __init__(self, scheduler: JobScheduler | None = None, parent=None):
        super().__init__(parent)
        self.scheduler = scheduler
        self._job_id: str | None = None
        self._events: list[JobEvent] = []

        self._build()

    def _build(self) -> None:
        self.heading = QLabel("No job selected.")
        self.heading.setObjectName("job-log-heading")
        self.heading.setWordWrap(True)

        self.events_table = QTableWidget(0, 3)
        self.events_table.setObjectName("job-events-table")
        self.events_table.setHorizontalHeaderLabels(["When (IST)", "Event", "Message"])
        self.events_table.verticalHeader().setVisible(False)
        self.events_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.events_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.events_table.setAlternatingRowColors(True)
        header = self.events_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)

        self.log_text = QPlainTextEdit()
        self.log_text.setObjectName("job-log-text")
        self.log_text.setReadOnly(True)
        self.log_text.setLineWrapMode(QPlainTextEdit.NoWrap)

        splitter = QSplitter(Qt.Vertical)
        splitter.setObjectName("job-log-splitter")
        splitter.addWidget(self.events_table)
        splitter.addWidget(self.log_text)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)

        layout = QVBoxLayout(self)
        layout.addWidget(self.heading)
        layout.addWidget(splitter)
        self.setObjectName("job-log-view")

    # -- showing a job ----------------------------------------------------

    def show_job(self, job_id: str | None, heading: str = "") -> None:
        """Show the events and log of a job."""
        self._job_id = job_id
        self._events = []

        if not job_id:
            self.heading.setText("No job selected.")
            self.events_table.setRowCount(0)
            self.log_text.setPlainText("")
            return

        self.heading.setText(heading or f"Job {job_id}")

        if self.scheduler is None:
            self.events_table.setRowCount(0)
            self.log_text.setPlainText("")
            return

        try:
            self._events = self.scheduler.list_events(job_id)
        except Exception:  # noqa: BLE001 - the log must never break the panel
            logger.exception("Could not read the events of job %s", job_id)
            self._events = []

        self._fill_events()
        self._fill_log()

    def _fill_events(self) -> None:
        """Put the events into the table, oldest first."""
        self.events_table.setRowCount(len(self._events))
        for row, event in enumerate(self._events):
            self.events_table.setItem(row, 0, QTableWidgetItem(
                format_timestamp(event.created_at)
            ))
            self.events_table.setItem(row, 1, QTableWidgetItem(event.event_type))
            self.events_table.setItem(row, 2, QTableWidgetItem(event.message))

    def _fill_log(self) -> None:
        """Put the events into the readable log, newest last."""
        lines = []
        for event in self._events:
            when = format_timestamp(event.created_at)
            lines.append(f"{when}  [{event.event_type}] {event.message}")
        self.log_text.setPlainText("\n".join(lines))

    def refresh(self) -> None:
        """Re-read the events of the job being shown."""
        if self._job_id:
            self.show_job(self._job_id, self.heading.text())

    # -- what is shown ----------------------------------------------------

    @property
    def events(self) -> list[JobEvent]:
        """The events being shown."""
        return list(self._events)

    @property
    def job_id(self) -> str | None:
        """The job being shown."""
        return self._job_id


__all__ = ["DISPLAY_TIMEZONE", "JobLogView", "display_timezone", "format_timestamp"]

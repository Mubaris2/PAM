"""The job monitor panel.

This is where the user sees what PAM is doing.

**Pause and cancel are offered only where they are safe.** The job
model already knows which moves are legal — a succeeded job cannot be
paused, and a cancelled job cannot be resumed — so the buttons ask the
scheduler rather than deciding for themselves. A button that is always
enabled and fails when pressed is worse than a button that is disabled
and says why.

**Cancel is confirmed.** Cancelling a long replication throws away
work that has already been done, and the job may be halfway through
writing a file. So the dialog says which job is being cancelled, and
the answer has to be yes.

**The list refreshes while there is work to watch, and stops when
there is none.** A timer that ran forever would keep waking the machine
for a job list that cannot change; a timer that never ran would leave
the user staring at a stale list. So the timer runs while any job is
active, and stops when they are all finished.

**The timestamps are shown in IST and stored in UTC.** See
:mod:`pam.ui.jobs.log_view`.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from pam.db.schema import Database
from pam.jobs.models import JobState
from pam.jobs.scheduler import JobScheduler
from pam.ui.jobs.log_view import JobLogView
from pam.ui.jobs.progress_view import JobProgressView, state_label

logger = logging.getLogger(__name__)


#: How often the list is refreshed while jobs are running, in
#: milliseconds. Fast enough to feel live, slow enough not to matter.
REFRESH_INTERVAL_MS = 1000


def can_pause(job) -> bool:
    """Whether a job can be paused.

    Only a job that is *running* can be paused. A pending job has not
    started, so there is nothing to interrupt — and a job that has
    already finished cannot be paused either, because there is no work
    left to hold up.
    """
    return job is not None and job.state is JobState.RUNNING


def can_resume(job) -> bool:
    """Whether a job can be resumed.

    Only a paused job can be resumed. Resuming a job that is already
    running would mean running it twice.
    """
    return job is not None and job.state is JobState.PAUSED


def can_cancel(job) -> bool:
    """Whether a job can be cancelled.

    A job that has already reached a terminal state — succeeded,
    failed or cancelled — is done, and cannot be cancelled. Everything
    else can be, because the work is still in progress.
    """
    return job is not None and not job.state.is_terminal


class JobMonitorPanel(QWidget):
    """The job monitor."""

    def __init__(
        self,
        database: Database | None = None,
        scheduler: JobScheduler | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.database = database
        self.scheduler = scheduler or JobScheduler(
            self.database.connect() if self.database is not None else None
        )

        self._build()
        self._start_timer()

    def _build(self) -> None:
        self.progress_view = JobProgressView(self.scheduler)
        self.progress_view.setObjectName("job-progress-view")
        self.progress_view.tree.currentItemChanged.connect(self._on_selection_changed)

        self.log_view = JobLogView(self.scheduler)
        self.log_view.setObjectName("job-log-view")

        splitter = QSplitter()
        splitter.setObjectName("job-monitor-splitter")
        splitter.addWidget(self.progress_view)
        splitter.addWidget(self.log_view)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

        self.status = QLabel("No job selected.")
        self.status.setObjectName("job-monitor-status")
        self.status.setWordWrap(True)

        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("job-refresh")
        self.refresh_button.clicked.connect(self.refresh)

        self.pause_button = QPushButton("Pause")
        self.pause_button.setObjectName("job-pause")
        self.pause_button.setEnabled(False)
        self.pause_button.setToolTip(
            "Pause the selected job at its next safe point."
        )
        self.pause_button.clicked.connect(self.pause_selected)

        self.resume_button = QPushButton("Resume")
        self.resume_button.setObjectName("job-resume")
        self.resume_button.setEnabled(False)
        self.resume_button.clicked.connect(self.resume_selected)

        self.cancel_button = QPushButton("Cancel…")
        self.cancel_button.setObjectName("job-cancel")
        self.cancel_button.setEnabled(False)
        self.cancel_button.setToolTip(
            "Cancel the selected job. You will be asked to confirm."
        )
        self.cancel_button.clicked.connect(self.cancel_selected)

        buttons = QHBoxLayout()
        buttons.addWidget(self.refresh_button)
        buttons.addWidget(self.pause_button)
        buttons.addWidget(self.resume_button)
        buttons.addWidget(self.cancel_button)
        buttons.addStretch(1)

        layout = QVBoxLayout(self)
        layout.addWidget(splitter)
        layout.addWidget(self.status)
        layout.addLayout(buttons)
        self.setObjectName("job-monitor-panel")

    def has_active_jobs(self) -> bool:
        """Whether any job is still doing work."""
        return self.progress_view.has_active_jobs()

    # -- the refresh timer ------------------------------------------------

    def _start_timer(self) -> None:
        """Start the timer that refreshes the list while work is running."""
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_INTERVAL_MS)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()

    def _on_tick(self) -> None:
        """The timer fired: refresh, and stop if there is nothing to watch."""
        self.refresh()
        if not self.progress_view.has_active_jobs():
            # Nothing can change until the user does something, so the
            # timer stops rather than waking the machine for nothing.
            self._timer.stop()

    # -- refreshing -------------------------------------------------------

    def refresh(self) -> None:
        """Re-read the jobs and the events."""
        self.progress_view.refresh()
        self.log_view.refresh()
        self._update_buttons()

        if not self.progress_view.has_active_jobs() and self._timer.isActive():
            self._timer.stop()

    def _on_selection_changed(self, current, previous) -> None:
        """The user selected a different job."""
        job = self.progress_view.selected_job()
        if job is None:
            self.log_view.show_job(None)
            self.status.setText("No job selected.")
        else:
            title = job.job_type.replace("_", " ")
            self.log_view.show_job(job.job_id, f"{title} — {job.job_id}")
            self.status.setText(
                f"{title}: {state_label(job.state)}, "
                f"{job.priority.value} priority"
                + (f" — {job.error_message}" if job.error_message else "")
            )
        self._update_buttons()

    # -- pause, resume and cancel -----------------------------------------

    def _update_buttons(self) -> None:
        """Enable the buttons that the selected job actually supports."""
        job = self.progress_view.selected_job()

        self.pause_button.setEnabled(can_pause(job))
        self.resume_button.setEnabled(can_resume(job))
        self.cancel_button.setEnabled(can_cancel(job))

    def pause_selected(self) -> bool:
        """Pause the selected job."""
        job = self.progress_view.selected_job()
        if not can_pause(job):
            return False
        try:
            self.scheduler.pause(job.job_id)
        except Exception:  # noqa: BLE001 - report, do not crash
            logger.exception("Could not pause job %s", job.job_id)
            self.status.setText(f"Could not pause the job: {job.job_id}")
            return False
        self.refresh()
        return True

    def resume_selected(self) -> bool:
        """Resume the selected job."""
        job = self.progress_view.selected_job()
        if not can_resume(job):
            return False
        try:
            self.scheduler.resume(job.job_id)
        except Exception:  # noqa: BLE001 - report, do not crash
            logger.exception("Could not resume job %s", job.job_id)
            self.status.setText(f"Could not resume the job: {job.job_id}")
            return False
        self.refresh()
        return True

    def cancel_selected(self, confirm: bool = True) -> bool:
        """Cancel the selected job, after asking the user."""
        job = self.progress_view.selected_job()
        if not can_cancel(job):
            return False

        if confirm and not self._confirm_cancel(job):
            return False

        try:
            self.scheduler.cancel(job.job_id)
        except Exception:  # noqa: BLE001 - report, do not crash
            logger.exception("Could not cancel job %s", job.job_id)
            self.status.setText(f"Could not cancel the job: {job.job_id}")
            return False
        self.refresh()
        return True

    def _confirm_cancel(self, job) -> bool:
        """Ask the user to confirm the cancellation."""
        title = job.job_type.replace("_", " ")
        box = QMessageBox(self)
        box.setObjectName("job-cancel-confirm")
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Cancel this job?")
        box.setText(f"Cancel the job “{title}”?")
        box.setInformativeText(
            "The job stops at its next safe point. Work it has already done "
            "is not undone, and a job that was halfway through writing a "
            "file finishes that file first."
        )
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)
        return box.exec() == QMessageBox.Yes

    # -- lifetime ---------------------------------------------------------

    def shutdown(self) -> None:
        """Stop the timer."""
        if getattr(self, "_timer", None) is not None:
            self._timer.stop()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        self.shutdown()
        super().closeEvent(event)


class JobMonitorDialog(QDialog):
    """The job monitor in a dialog, so it can be opened from any section."""

    def __init__(self, database: Database | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("PAM — Jobs")
        self.setObjectName("job-monitor-dialog")
        self.resize(1100, 700)

        self.panel = JobMonitorPanel(database=database, parent=self)

        close = QPushButton("Close")
        close.setObjectName("job-monitor-close")
        close.clicked.connect(self.accept)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(close)

        layout = QVBoxLayout(self)
        layout.addWidget(self.panel)
        layout.addLayout(buttons)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        self.panel.shutdown()
        super().closeEvent(event)


def _default_database() -> Database:
    """The application's database."""
    from pam.config import AppConfig

    return Database(AppConfig.load().data_dir / "pam.db")


__all__ = [
    "JobMonitorDialog",
    "JobMonitorPanel",
    "REFRESH_INTERVAL_MS",
    "can_cancel",
    "can_pause",
    "can_resume",
]

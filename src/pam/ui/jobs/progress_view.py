"""The tree of jobs, with their progress.

**Parent jobs hold their children.** A batch is one parent job with a
child job per item, and the tree shows that shape: the parent, with
its own progress, and the children underneath it. The children can be
expanded and collapsed, because a batch of fifty files is more than
anyone wants to read at once.

**The tree is built from the jobs themselves, not from a flag.** A job
is a parent when its type says so — the unit of work that owns the
children decides that in its own code. A job that has children but is
not a parent type still shows them, because the children exist and
hiding them would be a lie.

**Progress is shown only when it is known.** A job with no total has
no percentage, and a progress bar that sits at zero for a job that is
half done is worse than no bar at all. Those jobs show the raw counts
instead.
"""

from __future__ import annotations

import logging
from typing import Iterable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pam.jobs.models import Job, JobState, Priority
from pam.jobs.scheduler import JobScheduler

logger = logging.getLogger(__name__)


#: How each state is worded for the user.
STATE_LABELS = {
    JobState.PENDING: "Pending",
    JobState.RUNNING: "Running",
    JobState.PAUSED: "Paused",
    JobState.SUCCEEDED: "Succeeded",
    JobState.FAILED: "Failed",
    JobState.CANCELLED: "Cancelled",
    JobState.NEEDS_REVIEW: "Needs review",
}

#: How each priority is worded for the user.
PRIORITY_LABELS = {
    Priority.CRITICAL: "Critical",
    Priority.HIGH: "High",
    Priority.NORMAL: "Normal",
    Priority.LOW: "Low",
}


def state_label(state: JobState) -> str:
    """The user-facing name of a state."""
    return STATE_LABELS.get(state, state.value)


def priority_label(priority: Priority) -> str:
    """The user-facing name of a priority."""
    return PRIORITY_LABELS.get(priority, priority.value)


def progress_text(job: Job) -> str:
    """How far a job has got, as the user sees it."""
    progress = job.progress
    if progress.is_bounded:
        percent = progress.percent or 0
        return f"{progress.current} / {progress.total} ({percent}%)"
    if progress.current:
        return f"{progress.current} done"
    return "—"


class JobTreeItem:
    """One row of the tree: a job, and the tree item that shows it."""

    def __init__(self, job: Job, item: QTreeWidgetItem, depth: int = 0):
        self.job = job
        self.item = item
        self.depth = depth

    @property
    def job_id(self) -> str:
        return self.job.job_id


class JobProgressView(QWidget):
    """The tree of jobs."""

    def __init__(self, scheduler: JobScheduler | None = None, parent=None):
        super().__init__(parent)
        self.scheduler = scheduler
        self._rows: dict[str, JobTreeItem] = {}

        self._build()

    def _build(self) -> None:
        self.summary = QLabel("No jobs.")
        self.summary.setObjectName("job-summary")

        self.tree = QTreeWidget()
        self.tree.setObjectName("job-tree")
        self.tree.setHeaderLabels(
            ["Job", "Priority", "State", "Progress", "Started (IST)", "Finished (IST)"]
        )
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        header = self.tree.header()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for column in range(1, 6):
            header.setSectionResizeMode(column, QHeaderView.ResizeToContents)

        layout = QVBoxLayout(self)
        layout.addWidget(self.summary)
        layout.addWidget(self.tree)
        self.setObjectName("job-progress-view")

    # -- filling the tree -------------------------------------------------

    def refresh(self, jobs: Iterable[Job] | None = None) -> None:
        """Rebuild the tree from the jobs.

        The tree is rebuilt rather than updated in place, because the
        set of jobs changes between refreshes — a job may finish and
        disappear from the active list — and an update that misses one
        leaves a stale row behind.
        """
        if jobs is None:
            if self.scheduler is None:
                jobs = []
            else:
                try:
                    jobs = self.scheduler.list_jobs()
                except Exception:  # noqa: BLE001 - the panel must not break
                    logger.exception("Could not read the jobs")
                    jobs = []

        jobs = list(jobs)
        self._rows = {}

        # The selection is remembered across the rebuild, so that
        # refreshing the list does not silently drop what the user was
        # looking at. A job that has finished and left the list simply
        # has nothing to select.
        previously_selected = self.selected_job_id()

        children_of: dict[str, list[Job]] = {}
        roots: list[Job] = []
        known = {job.job_id for job in jobs}

        for job in jobs:
            parent = job.parent_job_id
            if parent and parent in known:
                children_of.setdefault(parent, []).append(job)
            else:
                roots.append(job)

        # The newest first at the top, and the children in the order
        # they were created, so the tree reads like the work happened.
        roots.sort(key=lambda job: (job.created_at, job.row_id), reverse=True)

        self.tree.clear()
        for job in roots:
            self._add_job(job, self.tree.invisibleRootItem(), 0, children_of)

        self._expand_parents()
        self._update_summary(jobs)

        if previously_selected and previously_selected in self._rows:
            self.select_job(previously_selected)

    def _add_job(
        self,
        job: Job,
        parent: QTreeWidgetItem,
        depth: int,
        children_of: dict[str, list[Job]],
    ) -> QTreeWidgetItem:
        """Add one job, and its children, to the tree."""
        item = QTreeWidgetItem(parent)
        item.setText(0, _job_title(job))
        item.setText(1, priority_label(job.priority))
        item.setText(2, state_label(job.state))
        item.setText(3, progress_text(job))
        item.setData(0, Qt.UserRole, job.job_id)
        item.setToolTip(0, _job_tooltip(job))

        from pam.ui.jobs.log_view import format_timestamp

        item.setText(4, format_timestamp(job.started_at))
        item.setText(5, format_timestamp(job.finished_at))

        if job.error_message:
            item.setToolTip(2, job.error_message)

        self._rows[job.job_id] = JobTreeItem(job, item, depth)

        for child in children_of.get(job.job_id, []):
            self._add_job(child, item, depth + 1, children_of)

        return item

    def _expand_parents(self) -> None:
        """Show the children of a parent, but not the whole forest.

        A parent with children is expanded, so the shape of the work is
        visible at a glance; a child that has children of its own is
        left alone, so a deep tree does not open all at once.
        """
        for row in self._rows.values():
            if row.depth == 0 and row.item.childCount() > 0:
                row.item.setExpanded(True)

    def _update_summary(self, jobs: list[Job]) -> None:
        """Say how many jobs are in each state."""
        counts: dict[JobState, int] = {}
        for job in jobs:
            counts[job.state] = counts.get(job.state, 0) + 1

        if not jobs:
            self.summary.setText("No jobs.")
            return

        parts = [
            f"{count} {state_label(state).lower()}"
            for state, count in sorted(counts.items(), key=lambda pair: pair[0].value)
        ]
        self.summary.setText(f"{len(jobs)} job(s): " + ", ".join(parts))

    # -- the selection ----------------------------------------------------

    def selected_job_id(self) -> str | None:
        """The job the user has selected, if any."""
        item = self.tree.currentItem()
        if item is None:
            return None
        return item.data(0, Qt.UserRole)

    def selected_job(self) -> Job | None:
        """The job the user has selected, if any."""
        job_id = self.selected_job_id()
        if not job_id:
            return None
        row = self._rows.get(job_id)
        return row.job if row else None

    def select_job(self, job_id: str) -> bool:
        """Select a job by id."""
        row = self._rows.get(job_id)
        if row is None:
            return False
        self.tree.setCurrentItem(row.item)
        self.tree.scrollToItem(row.item)
        return True

    def job_ids(self) -> list[str]:
        """Every job id in the tree."""
        return list(self._rows)

    def job(self, job_id: str) -> Job | None:
        """One job by id."""
        row = self._rows.get(job_id)
        return row.job if row else None

    def has_active_jobs(self) -> bool:
        """Whether any job is still doing work."""
        return any(row.job.state.is_active for row in self._rows.values())


def _job_title(job: Job) -> str:
    """The name of a job as the user sees it."""
    return job.job_type.replace("_", " ")


def _job_tooltip(job: Job) -> str:
    """What the tooltip of a job says."""
    lines = [f"{job.job_type} ({job.job_id})"]
    if job.attempt_count:
        lines.append(f"Attempts: {job.attempt_count}")
    if job.error_message:
        lines.append(f"Error: {job.error_message}")
    return "\n".join(lines)


__all__ = [
    "JobProgressView",
    "JobTreeItem",
    "PRIORITY_LABELS",
    "STATE_LABELS",
    "priority_label",
    "progress_text",
    "state_label",
]

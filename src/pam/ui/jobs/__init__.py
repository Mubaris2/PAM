"""The job monitor.

PAM's long-running work — replication, ingestion, recovery, catalogue
generation — runs as persistent jobs. This package is the screen that
makes that work **visible**.

The monitor is split into three pieces, because the three jobs of it
are genuinely different:

* :mod:`pam.ui.jobs.progress_view` — the tree of jobs, with progress,
  priority and state.
* :mod:`pam.ui.jobs.log_view` — the log and the events of one job.
* :mod:`pam.ui.jobs.panel` — the panel that holds the two, and the
  pause and cancel buttons.

**The monitor is a panel, not a seventh navigation section.** The six
sections are fixed by the specification, and the monitor is something
the user reaches *from* any of them — the same way the settings are.
So it is shown in a dialog that the toolbar button opens.

**Timestamps are shown in IST, and stored in UTC.** The database holds
UTC, always; only the display is converted. A timestamp that is stored
in local time is a timestamp that is wrong once the user travels, and
DST would make it wrong twice a year.
"""

from __future__ import annotations

from pam.ui.jobs.log_view import JobLogView, format_timestamp
from pam.ui.jobs.panel import JobMonitorPanel, JobMonitorDialog
from pam.ui.jobs.progress_view import JobProgressView, JobTreeItem

__all__ = [
    "JobLogView",
    "JobMonitorDialog",
    "JobMonitorPanel",
    "JobProgressView",
    "JobTreeItem",
    "format_timestamp",
]

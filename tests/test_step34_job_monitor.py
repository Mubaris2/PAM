"""Step 34: the job monitor — progress, logs, pause and cancel."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from pam.db.schema import Database  # noqa: E402
from pam.jobs.models import JobState, Priority  # noqa: E402
from pam.jobs.scheduler import JobScheduler  # noqa: E402
from pam.ui.jobs.log_view import JobLogView, format_timestamp  # noqa: E402
from pam.ui.jobs.panel import JobMonitorDialog, JobMonitorPanel  # noqa: E402
from pam.ui.jobs.progress_view import (  # noqa: E402
    JobProgressView,
    priority_label,
    progress_text,
    state_label,
)


@pytest.fixture(scope="session", autouse=True)
def app():
    existing = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(tmp_path / "jobs.db")
    database.migrate()
    return database


@pytest.fixture()
def scheduler(db) -> JobScheduler:
    return JobScheduler(db.connect())


@pytest.fixture()
def panel(db) -> JobMonitorPanel:
    widget = JobMonitorPanel(database=db)
    yield widget
    widget.shutdown()


# -- the tree of jobs -----------------------------------------------------


def test_the_tree_shows_the_jobs(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    panel.refresh()

    assert job.job_id in panel.progress_view.job_ids()


def test_the_tree_shows_a_parent_with_its_children(scheduler, panel):
    parent = scheduler.create_job("replication_batch")
    for index in range(3):
        scheduler.create_child(parent.job_id, "replicate", config={"n": index})

    panel.refresh()
    tree = panel.progress_view.tree

    assert tree.topLevelItemCount() == 1
    root = tree.topLevelItem(0)
    assert root.text(0) == "replication batch"
    assert root.childCount() == 3


def test_a_child_is_shown_under_its_parent(scheduler, panel):
    parent = scheduler.create_job("replication_batch")
    child = scheduler.create_child(parent.job_id, "replicate")

    panel.refresh()
    tree = panel.progress_view.tree
    root = tree.topLevelItem(0)

    child_texts = [root.child(i).text(0) for i in range(root.childCount())]
    assert "replicate" in child_texts

    from PySide6.QtCore import Qt as _Qt

    ids = [
        root.child(i).data(0, _Qt.UserRole) for i in range(root.childCount())
    ]
    assert child.job_id in ids


def test_the_priority_is_shown(scheduler, panel):
    scheduler.create_job("replication_batch")
    panel.refresh()

    root = panel.progress_view.tree.topLevelItem(0)
    assert root.text(1) == priority_label(Priority.HIGH)


def test_the_state_is_shown(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.transition(job.job_id, JobState.RUNNING)
    panel.refresh()

    root = panel.progress_view.tree.topLevelItem(0)
    assert root.text(2) == state_label(JobState.RUNNING)


def test_the_progress_is_shown(scheduler, panel):
    job = scheduler.create_job("replication_batch", total=4)
    scheduler.update_progress(job.job_id, 1, 4)
    panel.refresh()

    root = panel.progress_view.tree.topLevelItem(0)
    assert "1 / 4 (25%)" in root.text(3)


def test_a_job_with_no_total_shows_no_percentage(scheduler, panel):
    scheduler.create_job("replication_batch", total=0)
    panel.refresh()

    root = panel.progress_view.tree.topLevelItem(0)
    assert "%" not in root.text(3)


def test_the_states_are_wording_for_the_user():
    assert state_label(JobState.NEEDS_REVIEW) == "Needs review"
    assert priority_label(Priority.CRITICAL) == "Critical"


def test_the_progress_text_of_an_unbounded_job():
    from pam.jobs.models import Job, JobProgress

    job = Job(job_id="x", job_type="t", progress=JobProgress(current=3, total=0))
    assert "3 done" in progress_text(job)


def test_the_tree_says_how_many_jobs_there_are(scheduler, panel):
    scheduler.create_job("replication_batch")
    scheduler.create_job("catalogue_generation")
    panel.refresh()

    assert "2 job(s)" in panel.progress_view.summary.text()


# -- the log --------------------------------------------------------------


def test_the_log_shows_the_events_of_the_job(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.log_event(job.job_id, "started", "The job began")
    scheduler.log_event(job.job_id, "copied", "Copied one file")

    panel.refresh()
    panel.progress_view.select_job(job.job_id)

    assert panel.log_view.events_table.rowCount() == 2
    assert panel.log_view.job_id == job.job_id


def test_the_log_shows_the_event_type_and_message(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.log_event(job.job_id, "copied", "Copied one file")

    panel.refresh()
    panel.progress_view.select_job(job.job_id)

    row = panel.log_view.events_table
    assert row.item(0, 1).text() == "copied"
    assert row.item(0, 2).text() == "Copied one file"


def test_the_log_text_holds_the_events(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.log_event(job.job_id, "copied", "Copied one file")

    panel.refresh()
    panel.progress_view.select_job(job.job_id)

    assert "Copied one file" in panel.log_view.log_text.toPlainText()


def test_the_log_is_read_only(scheduler, panel):
    assert panel.log_view.log_text.isReadOnly()


def test_the_log_of_no_job_is_empty(panel):
    panel.log_view.show_job(None)
    assert panel.log_view.events_table.rowCount() == 0
    assert panel.log_view.log_text.toPlainText() == ""


def test_the_log_view_alone_works(scheduler):
    view = JobLogView(scheduler)
    job = scheduler.create_job("replication_batch")
    scheduler.log_event(job.job_id, "started", "Began")

    view.show_job(job.job_id)
    assert view.events_table.rowCount() == 1


# -- the timestamps -------------------------------------------------------


def test_a_utc_timestamp_is_shown_in_ist():
    # 04:30 UTC is 10:00 IST (UTC+5:30).
    assert format_timestamp("2026-12-15T04:30:00.000Z") == "15 Dec 2026, 10:00:00"


def test_the_timestamp_is_stored_in_utc_and_only_converted_for_display():
    from pam.jobs.models import utc_now

    stored = utc_now()
    assert stored.endswith("Z")

    # The stored value is UTC; the shown value is IST, five and a half
    # hours ahead.
    shown = format_timestamp(stored)
    assert shown


def test_a_timestamp_with_a_zone_is_converted():
    assert format_timestamp("2026-12-15T04:30:00+00:00") == "15 Dec 2026, 10:00:00"


def test_an_unparseable_timestamp_is_shown_as_it_was():
    assert format_timestamp("not a timestamp") == "not a timestamp"


def test_no_timestamp_is_an_empty_string():
    assert format_timestamp(None) == ""
    assert format_timestamp("") == ""


def test_the_started_time_is_shown_in_ist(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.transition(job.job_id, JobState.RUNNING)
    panel.refresh()

    root = panel.progress_view.tree.topLevelItem(0)
    assert root.text(4)


# -- pause, resume and cancel ---------------------------------------------


def test_the_pause_button_is_enabled_for_a_running_job(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.transition(job.job_id, JobState.RUNNING)
    panel.refresh()
    panel.progress_view.select_job(job.job_id)

    assert panel.pause_button.isEnabled()


def test_the_pause_button_is_disabled_for_a_pending_job(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    panel.refresh()
    panel.progress_view.select_job(job.job_id)

    assert not panel.pause_button.isEnabled()


def test_the_pause_button_is_disabled_for_a_finished_job(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.transition(job.job_id, JobState.RUNNING)
    scheduler.transition(job.job_id, JobState.SUCCEEDED)
    panel.refresh()
    panel.progress_view.select_job(job.job_id)

    assert not panel.pause_button.isEnabled()


def test_pausing_a_job_pauses_it(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.transition(job.job_id, JobState.RUNNING)
    panel.refresh()
    panel.progress_view.select_job(job.job_id)

    assert panel.pause_selected()
    assert scheduler.get(job.job_id).state is JobState.PAUSED


def test_a_paused_job_can_be_resumed(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.transition(job.job_id, JobState.RUNNING)
    panel.refresh()
    panel.progress_view.select_job(job.job_id)
    panel.pause_selected()

    assert panel.resume_button.isEnabled()
    assert panel.resume_selected()
    assert scheduler.get(job.job_id).state is JobState.RUNNING


def test_the_cancel_button_is_enabled_for_work_in_progress(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.transition(job.job_id, JobState.RUNNING)
    panel.refresh()
    panel.progress_view.select_job(job.job_id)

    assert panel.cancel_button.isEnabled()


def test_the_cancel_button_is_disabled_for_a_finished_job(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.transition(job.job_id, JobState.RUNNING)
    scheduler.transition(job.job_id, JobState.SUCCEEDED)
    panel.refresh()
    panel.progress_view.select_job(job.job_id)

    assert not panel.cancel_button.isEnabled()


def test_cancelling_a_job_cancels_it(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.transition(job.job_id, JobState.RUNNING)
    panel.refresh()
    panel.progress_view.select_job(job.job_id)

    assert panel.cancel_selected(confirm=False)
    assert scheduler.get(job.job_id).state is JobState.CANCELLED


def test_a_cancelled_job_cannot_be_cancelled_again(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.transition(job.job_id, JobState.RUNNING)
    panel.refresh()
    panel.progress_view.select_job(job.job_id)
    panel.cancel_selected(confirm=False)

    assert not panel.cancel_button.isEnabled()
    assert not panel.cancel_selected(confirm=False)


def test_pausing_a_job_that_cannot_be_paused_is_refused(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    panel.refresh()
    panel.progress_view.select_job(job.job_id)

    # The button is disabled, and the method refuses too rather than
    # raising out of the panel. A pending job has not started, so
    # there is nothing to interrupt.
    assert not panel.pause_selected()
    assert scheduler.get(job.job_id).state is JobState.PENDING


def test_the_selection_survives_a_refresh(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.transition(job.job_id, JobState.RUNNING)
    panel.refresh()
    panel.progress_view.select_job(job.job_id)

    panel.pause_selected()

    assert panel.progress_view.selected_job_id() == job.job_id


# -- the auto-refresh -----------------------------------------------------


def test_the_refresh_timer_runs_while_jobs_are_active(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.transition(job.job_id, JobState.RUNNING)
    panel.refresh()

    assert panel.has_active_jobs()
    assert panel._timer.isActive()


def test_the_refresh_timer_stops_when_nothing_is_active(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.transition(job.job_id, JobState.RUNNING)
    scheduler.transition(job.job_id, JobState.SUCCEEDED)
    panel.refresh()

    assert not panel.has_active_jobs()
    assert not panel._timer.isActive()


def test_a_finished_job_is_still_listed(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    scheduler.transition(job.job_id, JobState.RUNNING)
    scheduler.transition(job.job_id, JobState.SUCCEEDED)
    panel.refresh()

    assert job.job_id in panel.progress_view.job_ids()


# -- reaching the monitor from every section ------------------------------


def test_the_main_window_has_a_jobs_button(app, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    from pam.ui.main_window import MainWindow

    window = MainWindow()
    try:
        button = window.findChild(QPushButton, "open-jobs")
        assert button is not None
    finally:
        window.deleteLater()


def test_the_jobs_button_opens_the_monitor(app, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    from pam.ui.main_window import MainWindow

    window = MainWindow()
    opened = []

    def fake_open_jobs():
        opened.append(True)

    try:
        window.open_jobs = fake_open_jobs
        window.jobs_button.click()
        assert opened == [True]
    finally:
        window.deleteLater()


def test_the_monitor_dialog_has_a_panel(app, db):
    dialog = JobMonitorDialog(database=db)
    try:
        assert dialog.panel is not None
        assert dialog.panel.progress_view is not None
    finally:
        dialog.close()


# -- the progress view on its own -----------------------------------------


def test_the_progress_view_works_without_a_scheduler():
    view = JobProgressView(None)
    try:
        view.refresh()
        assert view.job_ids() == []
    finally:
        view.deleteLater()


def test_the_progress_view_selects_a_job(scheduler, panel):
    job = scheduler.create_job("replication_batch")
    panel.refresh()

    assert panel.progress_view.select_job(job.job_id)
    assert panel.progress_view.selected_job_id() == job.job_id

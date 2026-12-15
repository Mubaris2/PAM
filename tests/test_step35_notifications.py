"""Step 35: desktop notifications for the events that matter."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pam.db.schema import Database  # noqa: E402
from pam.jobs.events import (  # noqa: E402
    EventImportance,
    EventKind,
    classify_corruption,
    classify_deletion,
    classify_job_event,
    classify_recovery,
    section_for_job_type,
)
from pam.jobs.models import JobState, Priority  # noqa: E402
from pam.jobs.scheduler import JobScheduler  # noqa: E402
from pam.settings.models import AppSettings, NotificationLevel  # noqa: E402
from pam.settings.persistence import SettingsStore  # noqa: E402
from pam.ui.notifications import (  # noqa: E402
    JobCompletionWatcher,
    NotificationAction,
    NotificationManager,
    RecordingNotifier,
)


@pytest.fixture(scope="session", autouse=True)
def app():
    existing = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(tmp_path / "notify.db")
    database.migrate()
    return database


@pytest.fixture()
def scheduler(db) -> JobScheduler:
    return JobScheduler(db.connect())


@pytest.fixture()
def store(tmp_path) -> SettingsStore:
    return SettingsStore(tmp_path / "config")


@pytest.fixture()
def notifier() -> RecordingNotifier:
    return RecordingNotifier()


@pytest.fixture()
def manager(notifier, store) -> NotificationManager:
    return NotificationManager(notifier=notifier, settings_store=store)


# -- the classification -----------------------------------------------------


def test_a_high_priority_job_that_finished_is_important(scheduler):
    job = scheduler.create_job("replicate_batch", priority=Priority.HIGH)
    job = scheduler.transition(job.job_id, JobState.RUNNING)
    job = scheduler.transition(job.job_id, JobState.SUCCEEDED)

    event = classify_job_event(job)
    assert event.importance is EventImportance.IMPORTANT
    assert event.kind is EventKind.JOB_FINISHED
    assert event.section == "Storage"


def test_a_critical_job_that_finished_is_important(scheduler):
    job = scheduler.create_job("recovery", priority=Priority.CRITICAL)
    job = scheduler.transition(job.job_id, JobState.RUNNING)
    job = scheduler.transition(job.job_id, JobState.SUCCEEDED)

    event = classify_job_event(job)
    assert event.importance is EventImportance.IMPORTANT


def test_a_normal_job_that_finished_is_routine(scheduler):
    job = scheduler.create_job("catalogue_generation", priority=Priority.NORMAL)
    job = scheduler.transition(job.job_id, JobState.RUNNING)
    job = scheduler.transition(job.job_id, JobState.SUCCEEDED)

    event = classify_job_event(job)
    assert event.importance is EventImportance.ROUTINE


def test_a_low_priority_job_that_finished_is_routine(scheduler):
    job = scheduler.create_job("thumbnail", priority=Priority.LOW)
    job = scheduler.transition(job.job_id, JobState.RUNNING)
    job = scheduler.transition(job.job_id, JobState.SUCCEEDED)

    assert classify_job_event(job).importance is EventImportance.ROUTINE


def test_a_failed_job_is_important_with_the_error_in_the_body(scheduler):
    job = scheduler.create_job("ingest", priority=Priority.HIGH)
    job = scheduler.transition(job.job_id, JobState.RUNNING)
    job = scheduler.transition(
        job.job_id, JobState.FAILED, error_message="the disk was full"
    )

    event = classify_job_event(job)
    assert event.importance is EventImportance.IMPORTANT
    assert event.kind is EventKind.JOB_FAILED
    assert "the disk was full" in event.body
    assert event.section == "Ingestion"


def test_a_job_that_needs_review_is_important(scheduler):
    job = scheduler.create_job("delete_source", priority=Priority.HIGH)
    job = scheduler.transition(job.job_id, JobState.RUNNING)
    job = scheduler.transition(job.job_id, JobState.NEEDS_REVIEW)

    event = classify_job_event(job)
    assert event.importance is EventImportance.IMPORTANT
    assert event.kind is EventKind.NEEDS_REVIEW


def test_corruption_is_important():
    event = classify_corruption(2, missing=1, media_ids=["m1", "m2"])
    assert event.importance is EventImportance.IMPORTANT
    assert event.kind is EventKind.CORRUPTION
    assert event.section == "Storage"
    assert "2 corrupted" in event.body


def test_deletion_completion_is_important():
    event = classify_deletion(3, failed=1)
    assert event.importance is EventImportance.IMPORTANT
    assert event.kind is EventKind.DELETION
    assert event.section == "Deletion"
    assert "3 source file(s) deleted" in event.body
    assert "1 failed" in event.body


def test_recovery_results_are_important():
    event = classify_recovery(2)
    assert event.importance is EventImportance.IMPORTANT
    assert event.kind is EventKind.RECOVERY
    assert event.section == "Deletion"


def test_a_corruption_event_type_is_recognised():
    event = classify_job_event(
        None, event_type="corruption_detected", message="A copy is damaged"
    )
    assert event.importance is EventImportance.IMPORTANT
    assert event.kind is EventKind.CORRUPTION


def test_the_section_for_a_job_type_is_known():
    assert section_for_job_type("replicate_batch") == "Storage"
    assert section_for_job_type("delete_source") == "Deletion"
    assert section_for_job_type("catalogue_generation") == "Catalogue"
    assert section_for_job_type("something_else") == ""


# -- the settings decide ----------------------------------------------------


def test_no_notifications_when_the_setting_is_none(manager, notifier, store):
    settings = AppSettings()
    settings.notifications = NotificationLevel.NONE
    store.save(settings)

    assert manager.notify_deletion(3) is False
    assert notifier.sent == []


def test_important_events_are_shown_by_default(manager, notifier, store):
    assert manager.notify_deletion(3) is True
    assert len(notifier.sent) == 1
    assert notifier.sent[0].summary == "Deletion finished"


def test_routine_events_are_hidden_by_default(manager, notifier, store):
    event = classify_job_event(
        _job(priority=Priority.LOW, state=JobState.SUCCEEDED)
    )
    assert manager.notify_event(event) is False
    assert notifier.sent == []


def test_routine_events_are_shown_when_all_notifications_are_wanted(
    manager, notifier, store
):
    settings = AppSettings()
    settings.notifications = NotificationLevel.ALL
    store.save(settings)

    event = classify_job_event(
        _job(priority=Priority.LOW, state=JobState.SUCCEEDED)
    )
    assert manager.notify_event(event) is True
    assert len(notifier.sent) == 1


def test_a_clean_scan_is_not_news(manager, notifier):
    assert manager.notify_corruption(0, 0) is False
    assert notifier.sent == []


def test_nothing_happens_without_a_notifier(store):
    manager = NotificationManager(notifier=None, settings_store=store)
    assert manager.notify_deletion(1) is False


# -- the action buttons -----------------------------------------------------


def test_a_deletion_notification_has_a_button_that_opens_deletion(manager, notifier):
    manager.notify_deletion(1)
    sent = notifier.sent[0]
    assert sent.actions
    action = sent.actions[0]
    assert action.key == "open-section"
    assert action.section == "Deletion"
    assert action.label == "Open Deletion"


def test_a_failed_job_notification_has_a_button_that_opens_the_jobs(manager, notifier):
    job = _job(priority=Priority.HIGH, state=JobState.FAILED)
    manager.notify_job_event(job)
    sent = notifier.sent[0]
    keys = [action.key for action in sent.actions]
    assert "open-jobs" in keys


def test_the_action_opens_the_section(notifier, store):
    opened: list[str] = []
    manager = NotificationManager(
        notifier=notifier,
        settings_store=store,
        open_section=opened.append,
    )
    manager.notify_deletion(1)
    notification_id = notifier.sent[0].notification_id

    manager.handle_action("open-section", str(notification_id))
    assert opened == ["Deletion"]


def test_the_jobs_action_opens_the_job_monitor(notifier, store):
    opened: list[str] = []
    manager = NotificationManager(
        notifier=notifier,
        settings_store=store,
        open_section=opened.append,
        open_jobs=lambda: opened.append("jobs"),
    )
    job = _job(priority=Priority.HIGH, state=JobState.FAILED)
    manager.notify_job_event(job)
    notification_id = notifier.sent[0].notification_id

    manager.handle_action("open-jobs", str(notification_id))
    assert opened == ["jobs"]


def test_an_unknown_action_does_nothing(notifier, store):
    opened: list[str] = []
    manager = NotificationManager(
        notifier=notifier, settings_store=store, open_section=opened.append
    )
    manager.notify_deletion(1)
    notification_id = notifier.sent[0].notification_id

    manager.handle_action("something-else", str(notification_id))
    assert opened == []


# -- watching the jobs ------------------------------------------------------


def test_the_watcher_reports_an_important_job_that_finished(scheduler, manager):
    watcher = JobCompletionWatcher(scheduler, manager)

    job = scheduler.create_job("replicate_batch", priority=Priority.HIGH)
    scheduler.transition(job.job_id, JobState.RUNNING)
    scheduler.transition(job.job_id, JobState.SUCCEEDED)

    shown = watcher.poll()
    assert len(shown) == 1
    assert shown[0].importance is EventImportance.IMPORTANT


def test_the_watcher_does_not_report_the_same_job_twice(scheduler, manager):
    watcher = JobCompletionWatcher(scheduler, manager)

    job = scheduler.create_job("replicate_batch", priority=Priority.HIGH)
    scheduler.transition(job.job_id, JobState.RUNNING)
    scheduler.transition(job.job_id, JobState.SUCCEEDED)

    assert len(watcher.poll()) == 1
    assert watcher.poll() == []


def test_the_watcher_ignores_a_routine_job(scheduler, manager):
    watcher = JobCompletionWatcher(scheduler, manager)

    job = scheduler.create_job("thumbnail", priority=Priority.LOW)
    scheduler.transition(job.job_id, JobState.RUNNING)
    scheduler.transition(job.job_id, JobState.SUCCEEDED)

    assert watcher.poll() == []


# -- the real D-Bus notifier ------------------------------------------------


def test_the_freedesktop_notifier_is_importable():
    from pam.ui.notifications import FreedesktopNotifier

    notifier = FreedesktopNotifier()
    assert notifier is not None
    notifier.close()


def test_the_freedesktop_notifier_degrades_when_there_is_no_bus(monkeypatch):
    from pam.ui.notifications import FreedesktopNotifier

    notifier = FreedesktopNotifier()
    monkeypatch.setattr(notifier, "_available", False, raising=False)
    assert notifier.notify("Summary", "Body") is None
    notifier.close()


def test_notifications_available_reads_the_environment(monkeypatch):
    from pam.ui.notifications import notifications_available

    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/tmp/bus")
    assert notifications_available() is True
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    assert notifications_available() is False


# -- the real D-Bus round trip ----------------------------------------------
#
# These tests put a small notification server on a *private* session
# bus, so the whole path is exercised without a desktop. They are
# skipped when dbus-daemon is not installed.


@pytest.fixture()
def private_bus():
    from fake_notification_server import PrivateSessionBus

    try:
        bus = PrivateSessionBus()
        bus.__enter__()
    except RuntimeError:
        pytest.skip("dbus-daemon is not available")
    yield bus
    bus.__exit__()


@pytest.fixture()
def fake_server(private_bus):
    from fake_notification_server import FakeNotificationServer

    with FakeNotificationServer() as server:
        yield server


def test_a_notification_reaches_the_server(fake_server):
    from pam.ui.notifications import FreedesktopNotifier, NotificationAction

    notifier = FreedesktopNotifier()
    try:
        assert notifier.start() is True
        notification_id = notifier.notify(
            "PAM test",
            "Body text",
            [NotificationAction("open-section", "Open Storage", "Storage")],
        )
        assert notification_id is not None

        seen = fake_server.wait_for_notification()
        assert seen is not None
        assert seen["summary"] == "PAM test"
        assert seen["body"] == "Body text"
        # The action is sent as a flat list of key/label pairs.
        assert seen["actions"] == ["open-section", "Open Storage"]
    finally:
        notifier.close()


def test_pressing_a_button_comes_back_as_an_action(fake_server):
    import time

    from pam.ui.notifications import FreedesktopNotifier, NotificationAction

    pressed: list[tuple[str, str]] = []
    notifier = FreedesktopNotifier(
        on_action=lambda key, notification_id: pressed.append((key, notification_id))
    )
    try:
        assert notifier.start() is True
        notification_id = notifier.notify(
            "PAM test",
            "Body text",
            [NotificationAction("open-section", "Open Storage", "Storage")],
        )
        fake_server.wait_for_notification()
        time.sleep(0.3)

        fake_server.invoke_action(notification_id, "open-section")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not pressed:
            time.sleep(0.05)

        assert pressed == [("open-section", str(notification_id))]
    finally:
        notifier.close()


def test_the_action_reaches_the_manager(fake_server, store):
    import time

    from pam.ui.notifications import FreedesktopNotifier, NotificationManager

    opened: list[str] = []
    manager = NotificationManager(
        notifier=None,
        settings_store=store,
        open_section=opened.append,
    )
    notifier = FreedesktopNotifier(
        on_action=lambda key, notification_id: manager.handle_action(
            key, notification_id
        )
    )
    manager.notifier = notifier
    try:
        assert notifier.start() is True
        manager.notify_deletion(1)
        fake_server.wait_for_notification()
        time.sleep(0.3)

        notification_id = list(manager._pending_actions)[-1]
        fake_server.invoke_action(notification_id, "open-section")

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not opened:
            time.sleep(0.05)

        assert opened == ["Deletion"]
    finally:
        notifier.close()


# -- the window wiring ------------------------------------------------------


def test_the_window_has_a_notification_manager():
    from pam.ui.main_window import MainWindow

    window = MainWindow()
    try:
        assert window.notification_manager is not None
    finally:
        window.close()


def test_the_window_wires_the_storage_corruption_signal(tmp_path, monkeypatch):
    from pam.ui.main_window import MainWindow

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    window = MainWindow()
    try:
        window.select_section("Storage")
        assert window.storage_panel is not None
        # The panel reports corruption through a signal; the manager is
        # listening for it.
        assert getattr(window.storage_panel, "_pam_notifications_wired", False)
    finally:
        window.close()


def test_the_window_wires_the_deletion_signals(tmp_path, monkeypatch):
    from pam.ui.main_window import MainWindow

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    window = MainWindow()
    try:
        window.select_section("Deletion")
        assert window.deletion_panel is not None
        assert getattr(window.deletion_panel, "_pam_notifications_wired", False)
    finally:
        window.close()


# -- helpers ----------------------------------------------------------------


def _job(priority: Priority = Priority.NORMAL, state: JobState = JobState.SUCCEEDED):
    """A job in a given state, without needing a database."""
    from pam.jobs.models import Job

    return Job(
        job_id="job-1",
        job_type="replicate_batch",
        priority=priority,
        state=state,
    )

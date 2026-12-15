"""The main window.

The navigation order is fixed by the specification, so it is a plain
list rather than something clever: Archive, Search, Ingestion,
Deletion, Catalogue, Storage.

Two rules run through this file:

* **The sections are in the specification's order, and each one's UI is
  built once.** See :mod:`pam.ui.routing`.
* **The last section is remembered.** PAM opens where the user left off,
  and on a first run — with nothing remembered — on Archive.

The navigation itself is
:class:`pam.ui.main_window_navigation.SectionNavigation` and the routing
rules are :mod:`pam.ui.routing`; this file is about the layout and the
wiring between them.
"""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QLabel,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QToolBar,
    QWidget,
)

from pam.settings.persistence import SettingsStore
from pam.ui.main_window_navigation import SectionNavigation
from pam.jobs.events import ImportantEvent
from pam.jobs.scheduler import JobScheduler
from pam.ui.notifications import (
    FreedesktopNotifier,
    JobCompletionWatcher,
    NotificationManager,
)
from pam.ui.routing import NavigationState, SectionRouter, SectionSpec

#: The sections in the agreed order. Every section has a real
#: implementation; the list is the specification's order, not a
#: preference.
SECTIONS: tuple[str, ...] = (
    "Archive",
    "Search",
    "Ingestion",
    "Deletion",
    "Catalogue",
    "Storage",
)

#: The sections that have a real implementation.
READY_SECTIONS: frozenset[str] = frozenset(
    {"Archive", "Search", "Ingestion", "Deletion", "Catalogue", "Storage"}
)

#: How often the window looks for jobs that have finished, in
#: milliseconds. The jobs run on other threads, so this is a poll; it
#: is slow enough not to matter and fast enough that the user is told
#: while they are still looking at the screen.
JOB_POLL_INTERVAL_MS = 2000

logger = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    """The application window."""

    def __init__(
        self,
        parent: QWidget | None = None,
        navigation_state: NavigationState | None = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("PAM — Personal Archive Manager")
        self.resize(1280, 800)

        self.nav = SectionNavigation(SECTIONS, tuple(READY_SECTIONS))
        self.pages = QStackedWidget()
        self.pages.setObjectName("pages")

        self.deletion_panel = None
        self.storage_panel = None
        self.catalogue_panel = None

        self.router = SectionRouter(
            self.pages,
            [
                SectionSpec(name, self._make_factory(name), name in READY_SECTIONS)
                for name in SECTIONS
            ],
            on_built=self._on_section_built,
        )
        self.navigation_state = navigation_state or NavigationState()

        # The desktop notifications. They are optional: a machine with
        # no session bus, or a user who has turned them off, simply
        # gets none, and nothing else changes.
        self.notification_manager = NotificationManager(
            notifier=FreedesktopNotifier(
                on_action=self._on_notification_action
            ),
            settings_store=SettingsStore(),
            open_section=self.select_section,
            open_jobs=self.open_jobs,
        )

        # The Archive section is the first one, and it is the one that
        # opens on a first run.
        #
        # The initial choice is *not* remembered: the user's last
        # section is restored below, and saving "Archive" here would
        # overwrite it before it had been read.
        self._remember_section = False
        self.nav.sectionSelected.connect(self._on_section_selected)
        self.nav.setCurrentRow(0)
        self.router.select("Archive")
        self.nav.mark_current("Archive")
        self.pages.currentChanged.connect(self._on_section_changed)

        # A reconnect restores verified copies, and that may make some
        # sources newly eligible for deletion. The Storage section is
        # the one that notices the reconnect, so it hands the fact over
        # and the Deletion section turns it into the single Yes/No
        # question for the batch.
        self._connect_reconnect()

        # The notifications watch the sections for the things worth
        # telling the user about. The sections may not have been built
        # yet, so the wiring is done again whenever one appears.
        self._connect_notifications()

        splitter = _horizontal(self.nav, self.pages)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        self.setCentralWidget(splitter)

        # The settings are centralised and reachable from every section:
        # a user who has to hunt through the navigation for a preference
        # will simply not change it.
        self.settings_button = QPushButton("Settings…")
        self.settings_button.setObjectName("open-settings")
        self.settings_button.clicked.connect(self.open_settings)

        # The job monitor is reachable from every section too. Long
        # operations run in the background, and a user who cannot see
        # them has no way of knowing whether they are working or stuck.
        self.jobs_button = QPushButton("Jobs…")
        self.jobs_button.setObjectName("open-jobs")
        self.jobs_button.setToolTip(
            "Show the running and finished jobs, their progress and their logs."
        )
        self.jobs_button.clicked.connect(self.open_jobs)

        toolbar = QToolBar("Settings", self)
        toolbar.setObjectName("settings-toolbar")
        toolbar.addWidget(self.jobs_button)
        toolbar.addWidget(self.settings_button)
        self.addToolBar(toolbar)

        # The section the user was last in is restored *after* the
        # window is built, so the Archive section is always there to be
        # shown while the window is being laid out.
        self._restore_last_section()

    # -- building the sections ---------------------------------------------

    def _make_factory(self, name: str):
        """How one section's page is built.

        The page is built the first time the section is chosen. The
        sections that other parts of the application talk to — Deletion,
        Storage, Catalogue — are kept on the window as well, so they can
        be reached without going through the router.
        """

        def factory() -> QWidget:
            # The page is created with the window as its parent, so
            # that Qt owns it from the start and destroys it exactly
            # once.
            if name == "Archive":
                from pam.ui.archive.browser import ArchiveBrowser

                return ArchiveBrowser(parent=self)
            if name == "Search":
                from pam.ui.search.panel import SearchPanel

                return SearchPanel(parent=self)
            if name == "Ingestion":
                from pam.ui.ingestion.panel import IngestionPanel

                return IngestionPanel(parent=self)
            if name == "Deletion":
                from pam.ui.deletion.panel import DeletionPanel

                self.deletion_panel = DeletionPanel(parent=self)
                return self.deletion_panel
            if name == "Catalogue":
                from pam.ui.catalogue.panel import CataloguePanel

                self.catalogue_panel = CataloguePanel(parent=self)
                return self.catalogue_panel
            if name == "Storage":
                from pam.ui.storage.panel import StoragePanel

                self.storage_panel = StoragePanel(parent=self)
                return self.storage_panel

            return _placeholder(name)

        return factory

    def _on_section_built(self, name: str, widget: QWidget) -> None:
        """A section's page was just built."""
        if name == "Storage" and self.deletion_panel is not None:
            self._connect_reconnect()
        self._connect_notifications()

    def _connect_notifications(self) -> None:
        """Let the sections report the events worth notifying about.

        The panels are built the first time their section is opened, so
        this is called again whenever a new one appears.
        """
        manager = getattr(self, "notification_manager", None)
        if manager is None:
            return

        storage = self.storage_panel
        if storage is not None and not getattr(storage, "_pam_notifications_wired", False):
            storage._pam_notifications_wired = True
            storage.corruptionFound.connect(
                lambda corrupted, missing: manager.notify_corruption(
                    corrupted, missing
                )
            )

        deletion = self.deletion_panel
        if deletion is not None and not getattr(deletion, "_pam_notifications_wired", False):
            deletion._pam_notifications_wired = True
            deletion.deletionCompleted.connect(
                lambda count: manager.notify_deletion(count)
            )
            deletion.deletionFailed.connect(
                lambda count: manager.notify_deletion(0, count)
            )
            deletion.recoveryCompleted.connect(
                lambda count: manager.notify_recovery(count)
            )
            deletion.recoveryFailed.connect(
                lambda count: manager.notify_recovery(0, count)
            )

    def _connect_reconnect(self) -> None:
        """Let the Storage section tell the Deletion section about a reconnect.

        The two may be built in either order — the user may open Storage
        first — so this is done whenever both exist, and again when the
        Storage section is built after the Deletion section.
        """
        if self.storage_panel is None or self.deletion_panel is None:
            return
        try:
            self.storage_panel.storageReconnected.connect(
                self.deletion_panel.offer_reconnect
            )
        except (RuntimeError, TypeError):
            # Already connected. Qt raises rather than doing it twice.
            pass

    # -- choosing a section ------------------------------------------------

    def _on_section_selected(self, name: str) -> None:
        """A section was chosen."""
        self._show_section(name)

    def _show_section(self, name: str) -> None:
        """Show a section, and remember it.

        The router keeps the page, so coming back to a section does not
        rebuild it and the user does not lose their place.
        """
        self.router.select(name)
        self.nav.mark_current(name)
        if self._remember_section:
            self.navigation_state.save(name)

    def select_section(self, name: str) -> None:
        """Switch to a section by name."""
        if name not in SECTIONS:
            return
        self.nav.select_section(name)

    def current_section(self) -> str | None:
        """The section being shown."""
        return self.nav.current_section

    def _restore_last_section(self) -> None:
        """Open on the section the user was last in.

        A name that is not one of PAM's sections is ignored, so a
        hand-edited or out-of-date file cannot send the user somewhere
        that does not exist. On a first run there is nothing stored, and
        the Archive section is already showing.
        """
        last = self.navigation_state.load()
        if last and last in SECTIONS and last in READY_SECTIONS:
            self.nav.select_section(last)

        # From here on the section the user is in is worth remembering.
        # On a first run there is nothing to restore, and Archive is
        # already showing.
        self._remember_section = True

    def _on_section_changed(self, row: int) -> None:
        """Tell a section that the user has arrived.

        The Storage section discovers storage when it is entered, rather
        than continuously in the background, so it gets told when it
        becomes visible.
        """
        if not 0 <= row < len(SECTIONS):
            return
        page = self.router.widget(row)
        on_enter = getattr(page, "on_enter", None)
        if callable(on_enter):
            on_enter()

    # -- the settings -------------------------------------------------------

    def open_settings(self) -> None:
        """Open the settings dialog."""
        from pam.ui.settings.panel import SettingsDialog

        dialog = SettingsDialog(parent=self)
        dialog.exec()

    # -- the job monitor ----------------------------------------------------

    def open_jobs(self) -> None:
        """Open the job monitor."""
        from pam.ui.jobs.panel import JobMonitorDialog

        dialog = JobMonitorDialog(parent=self)
        dialog.exec()

    # -- the desktop notifications ------------------------------------------

    def _on_notification_action(self, action_key: str, notification_id: str) -> None:
        """The user pressed a button on a desktop notification."""
        self.notification_manager.handle_action(action_key, notification_id)

    def start_notifications(self) -> None:
        """Open the notification service and start watching the jobs.

        This is called once the window is up. It never fails: a machine
        with no session bus simply gets no notifications.
        """
        notifier = self.notification_manager.notifier
        if notifier is None:
            return
        try:
            notifier.start()
        except Exception:  # pragma: no cover - best effort
            logger.warning("Could not start the notification service", exc_info=True)

        self._job_watcher = JobCompletionWatcher(
            JobScheduler(self._database_connection()), self.notification_manager
        )
        self._notification_timer = QTimer(self)
        self._notification_timer.setInterval(JOB_POLL_INTERVAL_MS)
        self._notification_timer.timeout.connect(self._poll_jobs)
        self._notification_timer.start()

    def _database_connection(self):
        """A connection for the job watcher.

        The watcher runs on the window's thread, and SQLite connections
        belong to the thread that made them, so this opens one here.
        """
        from pam.config import AppConfig
        from pam.db.schema import Database

        database = Database(AppConfig.load().database_path)
        self._notification_database = database
        return database.connect()

    def _poll_jobs(self) -> None:
        """Look for jobs that have finished and notify about them."""
        watcher = getattr(self, "_job_watcher", None)
        if watcher is None:
            return
        try:
            watcher.poll()
        except Exception:  # pragma: no cover - best effort
            logger.warning("Could not check the jobs for notifications", exc_info=True)

    # -- closing ------------------------------------------------------------

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt's name
        """Remember the section when the window closes."""
        current = self.current_section()
        if current:
            self.navigation_state.save(current)
        super().closeEvent(event)


def _placeholder(name: str) -> QWidget:
    """A page for a section that has not been built yet."""
    label = QLabel(f"{name}\n\nThis section is not implemented yet.")
    label.setAlignment(Qt.AlignCenter)
    label.setObjectName("placeholder")
    return label


def _horizontal(first: QWidget, second: QWidget):
    """Two widgets side by side, the first one a fixed width."""
    from PySide6.QtWidgets import QSplitter

    splitter = QSplitter(Qt.Horizontal)
    splitter.setChildrenCollapsible(False)
    splitter.addWidget(first)
    splitter.addWidget(second)
    return splitter


def _size_hint() -> QSize:
    return QSize(1280, 800)


if __name__ == "__main__":  # pragma: no cover - manual launch
    from pam.ui import run

    sys.exit(run())

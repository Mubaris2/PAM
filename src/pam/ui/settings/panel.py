"""The settings screen.

The settings are **centralised**: this is the one place the user goes
for any of them. The screen is a tabbed panel with three groups —
Appearance, Notifications, and Batch & Search — and it is reachable
from **every** section, because a user who has to hunt through the
navigation to change a preference will not bother.

**Changes persist immediately.** Each control writes the whole settings
object as soon as it changes. There is no Apply button and nothing is
held back until the window closes: a user who changes a preference and
then closes the application has every reason to expect it to have stuck.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from pam.settings.persistence import SettingsStore
from pam.ui.settings.appearance import AppearancePanel
from pam.ui.settings.batch import BatchPanel
from pam.ui.settings.notifications import NotificationPanel

logger = logging.getLogger(__name__)


class SettingsPanel(QWidget):
    """The settings screen: every setting, in one place."""

    #: Emitted whenever a setting changes.
    settingsChanged = Signal(object)

    def __init__(self, store: SettingsStore | None = None, parent=None):
        super().__init__(parent)
        self.store = store or SettingsStore()
        self._settings = self.store.settings

        self._build()
        self.settingsChanged.emit(self._settings)

    def _build(self) -> None:
        self.appearance_panel = AppearancePanel(
            settings=self._settings, store=self.store
        )
        self.notification_panel = NotificationPanel(
            settings=self._settings, store=self.store
        )
        self.batch_panel = BatchPanel(
            settings=self._settings, store=self.store
        )

        self.tabs = QTabWidget()
        self.tabs.setObjectName("settings-tabs")
        self.tabs.addTab(self.appearance_panel, "Appearance")
        self.tabs.addTab(self.notification_panel, "Notifications")
        self.tabs.addTab(self.batch_panel, "Batch & Search")

        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)
        self.setObjectName("settings-panel")

    # -- reading -----------------------------------------------------------

    @property
    def settings(self):
        return self._settings


class SettingsDialog(QDialog):
    """The settings in a modal dialog, for use from any section."""

    def __init__(self, store: SettingsStore | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("PAM Settings")
        self.setObjectName("settings-dialog")

        self.panel = SettingsPanel(store=store)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)

        layout = QVBoxLayout(self)
        layout.addWidget(self.panel)
        layout.addWidget(buttons)


__all__ = ["SettingsDialog", "SettingsPanel"]

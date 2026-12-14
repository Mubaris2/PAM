"""How much PAM says, and when.

Two settings live here, and both are about *noise*:

* **Desktop notifications** — the default is *Important notifications
  only*, so PAM speaks up about a failed replication or a lost copy but
  stays quiet about a thumbnail being made.
* **Batch completion** — the default is *Summary*, so the user is told
  "12 copied, 1 failed" rather than a line per file. A summary is what
  a person wants; a log is what a machine wants, and the log exists.
"""

from __future__ import annotations

import logging

from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from pam.settings.models import BatchCompletion, NotificationLevel

logger = logging.getLogger(__name__)


class NotificationPanel(QWidget):
    """The notification and batch-completion settings."""

    def __init__(self, settings=None, store=None, parent=None):
        super().__init__(parent)
        from pam.settings.persistence import SettingsStore

        self.store = store or SettingsStore()
        self._settings = settings or self.store.settings
        self._updating = False

        self._build()
        self._load()

    # -- building ----------------------------------------------------------

    def _build(self) -> None:
        self.intro = QLabel(
            "PAM stays quiet about ordinary work and speaks up about work "
            "that needs attention."
        )
        self.intro.setWordWrap(True)

        self.notification_combo = QComboBox()
        self.notification_combo.setObjectName("settings-notifications")
        for member in NotificationLevel:
            self.notification_combo.addItem(member.label, member.value)

        self.batch_combo = QComboBox()
        self.batch_combo.setObjectName("settings-batch-completion")
        for member in BatchCompletion:
            self.batch_combo.addItem(member.label, member.value)

        self.notification_combo.currentIndexChanged.connect(self._on_changed)
        self.batch_combo.currentIndexChanged.connect(self._on_changed)

        form = QFormLayout()
        form.addRow("Desktop notifications:", self.notification_combo)
        form.addRow("Batch completion shows:", self.batch_combo)

        group = QGroupBox("Notifications")
        group_layout = QVBoxLayout(group)
        group_layout.addLayout(form)

        layout = QVBoxLayout(self)
        layout.addWidget(self.intro)
        layout.addWidget(group)
        layout.addStretch(1)
        self.setObjectName("settings-notifications-panel")

    # -- loading and saving ------------------------------------------------

    def _load(self) -> None:
        self._updating = True
        try:
            self._select(self.notification_combo, self._settings.notifications.value)
            self._select(self.batch_combo, self._settings.batch_completion.value)
        finally:
            self._updating = False

    def _select(self, combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _on_changed(self, *_args) -> None:
        if self._updating:
            return

        self._settings.notifications = NotificationLevel.parse(
            self.notification_combo.currentData()
        )
        self._settings.batch_completion = BatchCompletion.parse(
            self.batch_combo.currentData()
        )
        self.store.save(self._settings)

    @property
    def settings(self):
        return self._settings


__all__ = ["NotificationPanel"]

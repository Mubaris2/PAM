"""Choosing where to ingest from.

The selector offers two kinds of source, and they are genuinely different:

* **A directory** — a folder somewhere on the machine. The user names it.
* **A removable device** — a USB stick or card. These are found by
  looking at the places removable media is mounted, and they are listed
  by name so the user can pick the right one without typing a path.

The removable list is read from the mount table rather than from a
scanning thread, so opening the Ingestion section does not start a
background crawl of the whole machine. It is refreshed when the user
asks for it.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from pam.storage.local import LocalStorageDiscovery

logger = logging.getLogger(__name__)


class SourceSelector(QWidget):
    """Picks the directory or removable device to ingest from."""

    #: Emitted with the chosen path when the user commits to a source.
    sourceChosen = Signal(str)

    def __init__(self, discovery: LocalStorageDiscovery | None = None, parent=None):
        super().__init__(parent)
        self.discovery = discovery or LocalStorageDiscovery()

        self.devices_combo = QComboBox()
        self.devices_combo.setObjectName("removable-devices")
        self.devices_combo.setMinimumWidth(220)

        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("refresh-devices")
        self.refresh_button.clicked.connect(self.refresh_devices)

        self.browse_button = QPushButton("Choose directory…")
        self.browse_button.setObjectName("choose-directory")
        self.browse_button.clicked.connect(self.choose_directory)

        self.path_edit = QLineEdit()
        self.path_edit.setObjectName("source-path")
        self.path_edit.setPlaceholderText("Path to a folder of photos or videos")
        self.path_edit.textChanged.connect(self._on_path_changed)

        self.use_button = QPushButton("Use this source")
        self.use_button.setObjectName("use-source")
        self.use_button.clicked.connect(self._on_use_clicked)

        devices_row = QHBoxLayout()
        devices_row.addWidget(QLabel("Removable media:"))
        devices_row.addWidget(self.devices_combo, 1)
        devices_row.addWidget(self.refresh_button)

        path_row = QHBoxLayout()
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(self.browse_button)

        layout = QVBoxLayout(self)
        layout.addLayout(devices_row)
        layout.addLayout(path_row)
        layout.addWidget(self.use_button)
        self.setObjectName("source-selector")

        self.refresh_devices()

    # -- devices ---------------------------------------------------------

    def refresh_devices(self) -> list[str]:
        """Rebuild the removable device list.

        Only removable media are offered: a fixed internal disk is not
        somewhere a person normally imports photos from, and offering it
        invites an accidental import of a whole system partition.
        """
        self.devices_combo.clear()
        try:
            detected = self.discovery.discover()
        except Exception:  # noqa: BLE001 - a broken mount table must not crash the UI
            logger.exception("Could not list removable devices")
            detected = []

        for space in detected:
            if not space.is_removable:
                continue
            self.devices_combo.addItem(
                space.display_name or space.mount_path, space.mount_path
            )

        if self.devices_combo.count() == 0:
            self.devices_combo.addItem("No removable media found", "")
        return [self.devices_combo.itemData(i) for i in range(self.devices_combo.count())]

    # -- choosing --------------------------------------------------------

    def choose_directory(self) -> str | None:
        """Ask the user for a directory.

        The dialog is a method so a test can replace it instead of
        opening a window.
        """
        start = self.path_edit.text().strip() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Choose a folder", start)
        if not chosen:
            return None
        self.path_edit.setText(chosen)
        return chosen

    def _on_path_changed(self, text: str) -> None:
        """The typed path is usable when it exists."""
        self.use_button.setEnabled(bool(text.strip()) and Path(text).exists())

    def _on_use_clicked(self) -> None:
        """The user is happy with the source."""
        path = self.current_path()
        if path:
            self.sourceChosen.emit(path)

    def current_path(self) -> str:
        """The path the selector is currently pointing at."""
        typed = self.path_edit.text().strip()
        if typed:
            return typed
        data = self.devices_combo.currentData()
        return data or ""

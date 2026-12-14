"""The discovery view: the storage spaces PAM can see.

This is the "what is on this machine right now?" half of the Storage
section. It shows the devices and partitions that were found, with the
information the user actually needs to make a decision:

* what the space is called, and where it is mounted;
* how big it is and how much room is left;
* **which physical disk it belongs to**, because two partitions of one
  disk are not two independent copies, and the user deserves to see that
  before they rely on them.

Two buttons act on the selected row: **Register** (this space is part
of the archive) and **Skip** (it is not, and PAM stops offering it).

The view holds no state of its own beyond the rows it is showing. It
reports what the user chose and lets the panel do the writing.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pam.storage.models import DetectedStorage

logger = logging.getLogger(__name__)


def human_size(size: int | None) -> str:
    """A byte count as something a person can read."""
    if not size:
        return ""
    units = ("B", "KB", "MB", "GB", "TB")
    value = float(size)
    index = 0
    while value >= 1024 and index < len(units) - 1:
        value /= 1024
        index += 1
    if index == 0:
        return f"{int(value)} {units[0]}"
    return f"{value:.1f} {units[index]}"


class DiscoveryView(QWidget):
    """The list of detected storage spaces."""

    #: Emitted with the storage id when the user asks to register a space.
    registerRequested = Signal(str)

    #: Emitted with the storage id when the user skips a space.
    skipRequested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._spaces: list[DetectedStorage] = []
        self._rows: dict[int, DetectedStorage] = {}

        self.table = QTableWidget(0, 7)
        self.table.setObjectName("discovery-table")
        self.table.setHorizontalHeaderLabels(
            ["Space", "Mounted at", "Device", "Filesystem", "Size", "Free", "Physical disk"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for column in range(1, 7):
            header.setSectionResizeMode(column, QHeaderView.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._update_buttons)

        self.register_button = QPushButton("Register")
        self.register_button.setObjectName("register-storage")
        self.register_button.clicked.connect(self._on_register)

        self.skip_button = QPushButton("Skip")
        self.skip_button.setObjectName("skip-storage")
        self.skip_button.clicked.connect(self._on_skip)

        self.status = QLabel("No storage scanned yet.")
        self.status.setObjectName("discovery-status")
        self.status.setWordWrap(True)

        buttons = QHBoxLayout()
        buttons.addWidget(self.register_button)
        buttons.addWidget(self.skip_button)
        buttons.addStretch(1)

        layout = QVBoxLayout(self)
        layout.addWidget(self.table)
        layout.addLayout(buttons)
        layout.addWidget(self.status)
        self.setObjectName("discovery-view")

        self._update_buttons()

    # -- content ---------------------------------------------------------

    def set_spaces(self, spaces: list[DetectedStorage]) -> None:
        """Show the detected storage spaces."""
        self._spaces = list(spaces)
        self._rows.clear()
        self.table.setRowCount(0)

        for space in self._spaces:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self._rows[row] = space

            name_item = QTableWidgetItem(space.display_name)
            name_item.setToolTip(space.storage_id)
            self.table.setItem(row, 0, name_item)

            self.table.setItem(row, 1, QTableWidgetItem(space.mount_path or ""))
            self.table.setItem(row, 2, QTableWidgetItem(space.device_path or ""))
            self.table.setItem(
                row, 3, QTableWidgetItem(space.filesystem_type or "unknown")
            )

            size_item = QTableWidgetItem(human_size(space.total_bytes))
            size_item.setTextAlignment(Qt.AlignRight)
            self.table.setItem(row, 4, size_item)

            free_item = QTableWidgetItem(human_size(space.available_bytes))
            free_item.setTextAlignment(Qt.AlignRight)
            self.table.setItem(row, 5, free_item)

            self.table.setItem(
                row, 6, QTableWidgetItem(space.physical_device_id or "unknown")
            )

        if self._spaces:
            self.status.setText(
                f"{len(self._spaces)} storage space(s) found. "
                "Register the ones the archive should use."
            )
        else:
            self.status.setText(
                "No storage spaces found. Plug a drive in and press Scan."
            )
        self._update_buttons()

    def spaces(self) -> list[DetectedStorage]:
        """The detected spaces currently shown."""
        return list(self._spaces)

    def selected_space(self) -> DetectedStorage | None:
        """The space the user picked, if any."""
        rows = {index.row() for index in self.table.selectedIndexes()}
        if not rows:
            return None
        return self._rows.get(min(rows))

    # -- actions ---------------------------------------------------------

    def _on_register(self) -> None:
        space = self.selected_space()
        if space is not None:
            self.registerRequested.emit(space.storage_id)

    def _on_skip(self) -> None:
        space = self.selected_space()
        if space is not None:
            self.skipRequested.emit(space.storage_id)

    def _update_buttons(self) -> None:
        enabled = self.selected_space() is not None
        self.register_button.setEnabled(enabled)
        self.skip_button.setEnabled(enabled)

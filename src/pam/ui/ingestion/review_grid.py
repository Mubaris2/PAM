"""The review grid: every candidate, and the decision about each one.

The grid is a plain table rather than the thumbnail grid used by the
Archive section, and the reason is the job: here the user is reading a
*list* and making a decision per row, not browsing pictures. A row
shows the filename, its size, the metadata the extractors found, and a
state column that can be changed in place.

The state column is the important part. Pending, Accept and Skip are
shown the way they mean:

* **Pending** — nothing decided. It is not "implicitly accepted", and
  it does not become a job.
* **Accept** — this file should be brought into the archive.
* **Skip** — this file should not, and the original stays exactly
  where it is, permanently.

The rows are selectable, because the bulk buttons ("Accept all",
"Skip all") act on the selection. A selection plus a bulk button is how
a person reviews three hundred photos in a minute.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from pam.ingestion.models import InclusionState, IngestionItem

#: The colour each state is drawn in.
STATE_COLOURS = {
    InclusionState.PENDING: "#999999",
    InclusionState.ACCEPT: "#4caf50",
    InclusionState.SKIP: "#f0a30a",
}

#: The wording each state is shown with.
STATE_LABELS = {
    InclusionState.PENDING: "Pending",
    InclusionState.ACCEPT: "Accept",
    InclusionState.SKIP: "Skip",
}

#: The metadata fields worth showing in the grid, in order. Everything
#: else is noise when the job is "yes or no, and roughly when".
SHOWN_FIELDS = (
    "creation_time",
    "exif:datetimeoriginal",
    "datetimeoriginal",
    "width",
    "height",
    "duration_seconds",
)


class ReviewGrid(QWidget):
    """A table of candidate items with their inclusion states."""

    #: Emitted whenever a state is changed, with the file path and the
    #: new state value.
    stateChanged = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items: list[IngestionItem] = []
        self._rows: dict[int, IngestionItem] = {}

        self.table = QTableWidget(0, 3)
        self.table.setObjectName("review-table")
        self.table.setHorizontalHeaderLabels(["File", "Size", "State"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.cellChanged.connect(self._on_cell_changed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.table)
        self.setObjectName("review-grid")

    # -- content ---------------------------------------------------------

    def set_items(self, items: list[IngestionItem]) -> None:
        """Show a list of items.

        The metadata preview column is filled in here rather than being
        kept in the item, because the extraction is done by the workflow
        and shown by this grid; the grid itself holds no state.
        """
        self._items = list(items)
        self._rows.clear()
        self.table.setRowCount(0)

        for item in self._items:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self._rows[row] = item

            file_item = QTableWidgetItem(item.filename)
            file_item.setToolTip(item.file_path)
            if item.media_type:
                file_item.setText(
                    f"{item.filename}  ({item.media_type.name.lower()})"
                )
            self.table.setItem(row, 0, file_item)

            size_item = QTableWidgetItem(_human_size(item.size_bytes))
            size_item.setTextAlignment(Qt.AlignRight)
            self.table.setItem(row, 1, size_item)

            combo = QComboBox()
            combo.setObjectName("inclusion-state")
            for state in InclusionState:
                combo.addItem(STATE_LABELS[state], state.value)
            combo.setCurrentIndex(_index_of(item.inclusion_state))
            combo.currentIndexChanged.connect(
                lambda _index, row=row: self._on_combo_changed(row)
            )
            self.table.setCellWidget(row, 2, combo)
            _paint_combo(combo, item.inclusion_state)

    def items(self) -> list[IngestionItem]:
        return list(self._items)

    def item_count(self) -> int:
        return len(self._items)

    def selected_items(self) -> list[IngestionItem]:
        """The items whose row is selected, in grid order."""
        chosen: list[IngestionItem] = []
        for row in sorted({index.row() for index in self.table.selectedIndexes()}):
            item = self._rows.get(row)
            if item is not None:
                chosen.append(item)
        return chosen

    def state_of(self, file_path: str) -> InclusionState | None:
        """The state currently shown for one item."""
        for item in self._items:
            if item.file_path == file_path:
                return item.inclusion_state
        return None

    # -- states ----------------------------------------------------------

    def set_state(self, item: IngestionItem, state: InclusionState) -> None:
        """Change one item's state in the grid."""
        item.inclusion_state = state
        for row, row_item in self._rows.items():
            if row_item.file_path != item.file_path:
                continue
            combo = self.table.cellWidget(row, 2)
            if combo is None:
                continue
            _paint_combo(combo, state)
            self.stateChanged.emit(item.file_path, state.value)

    def apply_state(self, state: InclusionState, items: list[IngestionItem]) -> int:
        """Apply one state to several items and return how many."""
        for item in items:
            self.set_state(item, state)
        return len(items)

    # -- internals -------------------------------------------------------

    def _on_combo_changed(self, row: int) -> None:
        """The user picked a state from a row's combo box."""
        item = self._rows.get(row)
        combo = self.table.cellWidget(row, 2)
        if item is None or combo is None:
            return
        state = InclusionState(combo.currentData())
        _paint_combo(combo, state)
        item.inclusion_state = state
        self.stateChanged.emit(item.file_path, state.value)

    def _on_cell_changed(self, row: int, column: int) -> None:
        """A cell was edited by something other than the combo box."""
        if column == 2:
            return
        item = self._rows.get(row)
        if item is None:
            return
        combo = self.table.cellWidget(row, 2)
        if combo is not None:
            _paint_combo(combo, item.inclusion_state)


def _index_of(state: InclusionState) -> int:
    for index, candidate in enumerate(InclusionState):
        if candidate is state:
            return index
    return 0


def _paint_combo(combo: QComboBox, state: InclusionState) -> None:
    """Colour the combo box to match the state it shows."""
    combo.setStyleSheet(f"color: {STATE_COLOURS[state]};")


def _human_size(size: int | None) -> str:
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


def state_colour(state: InclusionState) -> QColor:
    """The colour a state is drawn in, as a Qt colour."""
    return QColor(STATE_COLOURS[state])
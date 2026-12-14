"""The list of files that are safe to delete.

This view is the one place in the application where a file's name is
next to a button that removes it, so it is built to make the user look
twice.

Three things are on every row:

* **The source path** — the full path of the file that would be
  removed, not just its name. "photo.jpg" means nothing when there are
  four of them.
* **How many verified copies exist** — the number that makes the
  deletion safe. It is shown as a count of *independent* copies,
  because two partitions of one disk are one copy.
* **The verification status** — the reason the item is eligible, in
  words, so the user can see that the rule was applied rather than
  trusting that it was.

The selection is a checkbox per row rather than a row selection,
because the user may want to delete some of the candidates and leave
the others alone. A candidate that is not ticked is never deleted.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pam.deletion.eligibility import DeletionCandidate

logger = logging.getLogger(__name__)


class CandidatesView(QWidget):
    """The table of source files that may be deleted."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._candidates: list[DeletionCandidate] = []

        self.table = QTableWidget(0, 5)
        self.table.setObjectName("deletion-candidates-table")
        self.table.setHorizontalHeaderLabels(
            ["Delete", "File", "Source path", "Verified copies", "Reason"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)

        self.summary = QLabel("No candidates.")
        self.summary.setObjectName("deletion-candidates-summary")
        self.summary.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.addWidget(self.table)
        layout.addWidget(self.summary)
        self.setObjectName("deletion-candidates-view")

    # -- filling the table -----------------------------------------------

    def set_candidates(self, candidates: list[DeletionCandidate]) -> None:
        """Show the candidates.

        The selection is cleared, because a tick left over from a
        previous list would mean a file the user never looked at.
        """
        self._candidates = list(candidates)
        self.table.setRowCount(0)

        for candidate in self._candidates:
            row = self.table.rowCount()
            self.table.insertRow(row)

            check = QTableWidgetItem("")
            check.setFlags(
                Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable
            )
            check.setCheckState(Qt.Unchecked)
            self.table.setItem(row, 0, check)

            self.table.setItem(row, 1, QTableWidgetItem(candidate.filename or ""))

            path_item = QTableWidgetItem(candidate.source_path)
            path_item.setToolTip(candidate.source_path)
            self.table.setItem(row, 2, path_item)

            copies = QTableWidgetItem(str(candidate.independent_verified_count))
            copies.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            copies.setToolTip(
                "Verified copies on independent devices. Only verified "
                "copies on separate devices count."
            )
            self.table.setItem(row, 3, copies)

            reason = QTableWidgetItem(candidate.detail or "")
            reason.setToolTip(candidate.detail or "")
            self.table.setItem(row, 4, reason)

        self._update_summary()

    def _update_summary(self) -> None:
        if not self._candidates:
            self.summary.setText(
                "No candidates. A source becomes a candidate once it has "
                "two verified copies on two independent devices."
            )
            return

        selected = len(self.selected_candidates())
        self.summary.setText(
            f"{len(self._candidates)} candidate(s); {selected} selected. "
            "A file is only deleted if it is ticked and the rule still "
            "holds at the moment of deletion."
        )

    # -- reading ---------------------------------------------------------

    def candidates(self) -> list[DeletionCandidate]:
        """Every candidate currently shown."""
        return list(self._candidates)

    def selected_candidates(self) -> list[DeletionCandidate]:
        """The candidates the user has ticked.

        An empty list means nothing is selected, and nothing will be
        deleted.
        """
        chosen: list[DeletionCandidate] = []
        for row, candidate in enumerate(self._candidates):
            item = self.table.item(row, 0)
            if item is not None and item.checkState() == Qt.Checked:
                chosen.append(candidate)
        return chosen

    def select_all(self) -> None:
        """Tick every candidate."""
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None:
                item.setCheckState(Qt.Checked)
        self._update_summary()

    def clear_selection(self) -> None:
        """Untick everything."""
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None:
                item.setCheckState(Qt.Unchecked)
        self._update_summary()

    def candidate_for_path(self, path: str) -> DeletionCandidate | None:
        """The candidate for one source path."""
        for candidate in self._candidates:
            if candidate.source_path == path:
                return candidate
        return None

    def source_path_text(self, candidate: DeletionCandidate) -> str:
        """The path as the user sees it."""
        return str(Path(candidate.source_path))

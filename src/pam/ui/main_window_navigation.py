"""The navigation list.

The navigation is the list of the six sections, in the order the
specification fixes. It is a plain list rather than something clever:
Archive, Search, Ingestion, Deletion, Catalogue, Storage.

**The current section is visually indicated.** Not just "it is selected"
— a selection the user cannot see is not an indicator. The current entry
is drawn in the accent colour, so the eye finds it without reading the
list. The colour is the *only* thing that changes: painting a
background onto a list item, or handing the item a temporary `QFont`,
leaves Qt holding a brush or a font it can end up destroying twice, and
in PySide6 that is a segfault at shutdown rather than an exception.

**A section that is not built is shown, not hidden.** A navigation that
silently drops things looks broken rather than unfinished, so an
unavailable section is listed but greyed out and cannot be chosen.

**Choosing a section keeps the user's place.** The router builds each
section's page once and keeps it, so going away from a section and
coming back does not lose whatever the user had done inside it.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QWidget

logger = logging.getLogger(__name__)


class SectionNavigation(QListWidget):
    """The list of the six sections."""

    #: Emitted with the name of the section the user chose.
    sectionSelected = Signal(str)

    def __init__(self, sections: tuple[str, ...], enabled: tuple[str, ...] = (), parent=None):
        super().__init__(parent)
        self._sections = tuple(sections)
        self._enabled = tuple(enabled) if enabled else self._sections

        self.setObjectName("navigation")
        self.setFixedWidth(180)
        self.setSelectionMode(QListWidget.SingleSelection)
        self.setUniformItemSizes(True)

        for name in self._sections:
            item = QListWidgetItem(name)
            item.setTextAlignment(Qt.AlignLeft)
            item.setData(Qt.UserRole, name)
            if name not in self._enabled:
                item.setFlags(item.flags() & ~Qt.ItemIsEnabled)
                item.setToolTip("This section is not available yet.")
            self.addItem(item)

        self.currentRowChanged.connect(self._on_row_changed)

    # -- the current section ------------------------------------------------

    @property
    def current_section(self) -> str | None:
        """The name of the section being shown."""
        item = self.currentItem()
        if item is None:
            return None
        return item.data(Qt.UserRole)

    def select_section(self, name: str) -> bool:
        """Choose a section by name."""
        for row in range(self.count()):
            item = self.item(row)
            if item.data(Qt.UserRole) == name:
                if not (item.flags() & Qt.ItemIsEnabled):
                    return False
                self.setCurrentRow(row)
                return True
        return False

    def _on_row_changed(self, row: int) -> None:
        """A row was chosen: say which section that is.

        The signal is emitted *after* the current row has settled, so a
        handler that changes the selection again does not loop.
        """
        if not 0 <= row < self.count():
            return
        name = self.item(row).data(Qt.UserRole)
        if name:
            self.sectionSelected.emit(name)

    # -- the visual indicator ------------------------------------------------

    def mark_current(self, name: str | None) -> None:
        """Show which section is the current one.

        The indicator is the item's colour, not just the selection: a
        selection the user cannot see is not an indicator.
        """
        accent = QColor(self.palette().highlight().color())
        normal = self.palette().window().color()

        for row in range(self.count()):
            item = self.item(row)
            section = item.data(Qt.UserRole)
            is_current = section == name

            item.setForeground(accent if is_current else normal)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt's name
        return QSize(180, self.count() * 30 + 12)


__all__ = ["SectionNavigation"]

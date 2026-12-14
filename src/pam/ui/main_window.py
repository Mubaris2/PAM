"""The main window.

The navigation order is fixed by the specification, so it is a plain
list rather than something clever: Archive, Search, Ingestion,
Deletion, Catalogue, Storage.

Sections other than Archive, Search, Ingestion and Storage are placeholders.
They are shown as disabled rather than hidden, because a navigation that
silently drops things looks broken rather than unfinished.
"""

from __future__ import annotations

import sys

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QStackedWidget,
    QWidget,
)


#: The sections in the agreed order. Only the Archive, Search and
#: Ingestion sections are implemented; the rest are placeholders.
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
    {"Archive", "Search", "Ingestion", "Storage"}
)


class MainWindow(QMainWindow):
    """The application window."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("PAM — Personal Archive Manager")
        self.resize(1280, 800)

        self.nav = QListWidget()
        self.nav.setFixedWidth(180)
        self.nav.setObjectName("navigation")
        for name in SECTIONS:
            item = QListWidgetItem(name)
            item.setTextAlignment(Qt.AlignLeft)
            if name not in READY_SECTIONS:
                item.setFlags(item.flags() & ~Qt.ItemIsEnabled)
            self.nav.addItem(item)

        self.pages = QStackedWidget()
        for name in SECTIONS:
            if name == "Archive":
                from pam.ui.archive.browser import ArchiveBrowser

                self.pages.addWidget(ArchiveBrowser(parent=self))
            elif name == "Search":
                from pam.ui.search.panel import SearchPanel

                self.pages.addWidget(SearchPanel(parent=self))
            elif name == "Ingestion":
                from pam.ui.ingestion.panel import IngestionPanel

                self.pages.addWidget(IngestionPanel(parent=self))
            elif name == "Storage":
                from pam.ui.storage.panel import StoragePanel

                self.pages.addWidget(StoragePanel(parent=self))
            else:
                self.pages.addWidget(_placeholder(name))

        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.currentRowChanged.connect(self._on_section_changed)
        self.nav.setCurrentRow(SECTIONS.index("Archive"))

        splitter = _horizontal(self.nav, self.pages)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        self.setCentralWidget(splitter)

    def select_section(self, name: str) -> None:
        """Switch to a section by name."""
        if name not in SECTIONS:
            return
        self.nav.setCurrentRow(SECTIONS.index(name))

    def _on_section_changed(self, row: int) -> None:
        """Tell a section that the user has arrived.

        The Storage section discovers storage when it is entered, rather
        than continuously in the background, so it gets told when it
        becomes visible.
        """
        if not 0 <= row < len(SECTIONS):
            return
        page = self.pages.widget(row)
        on_enter = getattr(page, "on_enter", None)
        if callable(on_enter):
            on_enter()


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
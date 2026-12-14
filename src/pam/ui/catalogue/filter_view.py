"""The Catalogue section's filter interface.

The Catalogue section needs the same kind of filtering the Archive
section has, and it needs it to *feel* the same, because the user who
has just learned one has not asked to learn another. So this is the
Archive section's filter row: the built-in classification (All / Images
/ Videos) and the quick search box, laid out the same way and behaving
the same way.

The one thing that differs is the purpose. The Archive section shows
the media; the Catalogue section shows the *subset* that a catalogue
would contain, and says how many items that is. So this widget reports
the filtered media ids upwards, and the panel turns them into a
catalogue.
"""

from __future__ import annotations

import enum
import logging
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from pam.db.schema import Database
from pam.media.models import LogicalMedia, MediaRepository, MediaType
from pam.search.quick import QuickSearchService
from pam.settings.search_fields import SearchFieldStore
from pam.ui.archive.quick_search import QuickSearchBar

logger = logging.getLogger(__name__)


class CatalogueClassification(str, enum.Enum):
    """The built-in classifications, matching the Archive section."""

    ALL = "all"
    IMAGE = "image"
    VIDEO = "video"

    @property
    def label(self) -> str:
        return {
            CatalogueClassification.ALL: "All",
            CatalogueClassification.IMAGE: "Images",
            CatalogueClassification.VIDEO: "Videos",
        }[self]

    def matches(self, media_type: MediaType) -> bool:
        if self is CatalogueClassification.ALL:
            return True
        return media_type.value == self.value


class CatalogueFilterView(QWidget):
    """The filter interface: a classification row and a quick search."""

    #: Emitted with the filtered media ids whenever the filter changes.
    filterChanged = Signal(list)

    def __init__(
        self,
        database: Database | None = None,
        parent=None,
        search_service: QuickSearchService | None = None,
        search_store: SearchFieldStore | None = None,
    ):
        super().__init__(parent)
        self.database = database or _default_database()
        self.db_connection = self.database.connect()
        self.media = MediaRepository(self.db_connection)

        self.search_store = search_store or SearchFieldStore()
        self.search = search_service or QuickSearchService(
            self.db_connection, settings=self.search_store.load()
        )

        self._all_items: list[LogicalMedia] = []
        self._visible_items: list[LogicalMedia] = []
        self._search_results: list[str] | None = None

        self._build()

    # -- building ----------------------------------------------------------

    def _build(self) -> None:
        self.filter_combo = QComboBox()
        self.filter_combo.setObjectName("catalogue-classification-filter")
        for classification in CatalogueClassification:
            self.filter_combo.addItem(classification.label, classification.value)
        self.filter_combo.currentIndexChanged.connect(self._apply_filter)

        self.count_label = QLabel("0 items")
        self.count_label.setObjectName("catalogue-item-count")

        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("catalogue-refresh")
        self.refresh_button.clicked.connect(self.refresh)

        self.search_bar = QuickSearchBar(self.search, self.search_store)
        self.search_bar.setObjectName("catalogue-quick-search")
        self.search_bar.searchCompleted.connect(self._on_search_completed)

        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("Show:"))
        toolbar.addWidget(self.filter_combo)
        toolbar.addWidget(self.count_label)
        toolbar.addStretch(1)
        toolbar.addWidget(self.refresh_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(toolbar)
        layout.addWidget(self.search_bar)
        self.setObjectName("catalogue-filter-view")

    # -- model -------------------------------------------------------------

    def refresh(self) -> None:
        """Reload the archive from the database."""
        self._all_items = self.media.list_all()
        self._apply_filter()

    def set_items(self, items: list[LogicalMedia]) -> None:
        """Show a given set of items, bypassing the database."""
        self._all_items = list(items)
        self._apply_filter()

    def items(self) -> list[LogicalMedia]:
        """The items currently shown."""
        return list(self._visible_items)

    def media_ids(self) -> list[str]:
        """The ids of the items currently shown."""
        return [item.media_id for item in self._visible_items]

    # -- filtering ---------------------------------------------------------

    def _apply_filter(self) -> None:
        """Apply the classification and the quick search together.

        Both narrow the same list and both are applied at once. The
        narrower one wins, exactly as in the Archive section.
        """
        classification = CatalogueClassification(self.filter_combo.currentData())

        items = [
            item
            for item in self._all_items
            if classification.matches(item.media_type)
        ]

        if self._search_results is not None:
            allowed = set(self._search_results)
            items = [item for item in items if item.media_id in allowed]

        self._visible_items = items
        count = len(items)
        self.count_label.setText(f"{count} item{'s' if count != 1 else ''}")
        self.filterChanged.emit(self.media_ids())

    def _on_search_completed(self, media_ids: list[str]) -> None:
        """The quick search finished.

        An empty result list means the search was *cleared*, not that
        nothing matched — the archive goes back to showing everything.
        """
        if media_ids:
            self._search_results = list(media_ids)
        elif not self.search_bar.text().strip():
            self._search_results = None
        else:
            self._search_results = []
        self._apply_filter()

    def run_search(self, text: str) -> None:
        """Run the quick search directly, without the debounce."""
        self.search_bar.set_text(text)
        self.search_bar.run_search()

    def clear_search(self) -> None:
        """Clear the search and show the whole archive again."""
        self.search_bar.clear()
        self._search_results = None
        self._apply_filter()

    def set_classification(self, classification: CatalogueClassification) -> None:
        """Change the built-in classification filter."""
        index = self.filter_combo.findData(classification.value)
        if index >= 0:
            self.filter_combo.setCurrentIndex(index)


def _default_database() -> Database:
    from pam.config import AppConfig

    database = Database(AppConfig.load().database_path)
    database.connect()
    database.migrate()
    return database


__all__ = ["CatalogueClassification", "CatalogueFilterView"]

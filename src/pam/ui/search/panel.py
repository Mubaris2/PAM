"""The Search section.

This is the advanced, image-focused search the specification asks for. It
is a different thing from the Archive quick search, and the difference
is deliberate:

* **Quick search** is one line of text, matched loosely, over whichever
  fields the user configured. It is for finding something whose name or
  description you half-remember.
* **Advanced search** is a set of criteria with exact meanings, combined
  with AND, shown as a sentence before it is run, and saved for reuse. It
  is for answering a question like "my holiday pictures from 2020 to
  2022, taken with a camera, over two megapixels".

The layout follows the Archive section: a builder on the left, and a
thumbnail grid on the right that matches the Archive layout, so the
results look and behave like the rest of the application.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from pam.db.schema import Database
from pam.media.models import LogicalMedia
from pam.metadata.merge import MetadataMerger
from pam.search.advanced import (
    AdvancedQuery,
    AdvancedSearchService,
    SavedSearchService,
)
from pam.thumbnails.cache import PORTRAIT_SIZE, ThumbnailCache
from pam.thumbnails.service import ThumbnailService
from pam.ui.archive.preview_panel import RightPanel
from pam.ui.archive.thumbnail_grid import GridItem, ThumbnailGrid
from pam.ui.search.query_builder import QueryBuilder

logger = logging.getLogger(__name__)


class SearchPanel(QWidget):
    """The Search section: a query builder and a grid of results."""

    #: Emitted with the matching media ids whenever a search runs.
    searchCompleted = Signal(list)

    def __init__(
        self,
        database: Database | None = None,
        parent=None,
        search_service: AdvancedSearchService | None = None,
        saved_searches: SavedSearchService | None = None,
    ):
        super().__init__(parent)
        self.database = database or _default_database()
        self.db_connection = self.database.connect()
        self.merger = MetadataMerger(self.db_connection)

        cache_dir = Path(_thumbnail_dir())
        self.cache = ThumbnailCache(cache_dir)
        self.thumbnails = ThumbnailService(self.db_connection, cache=self.cache)

        self.search = search_service or AdvancedSearchService(self.db_connection)
        self.saved = saved_searches or SavedSearchService(self.db_connection)

        self._results: list[LogicalMedia] = []

        # The scroll handler is coalesced through a timer, exactly as in
        # the Archive section: a fast scroll must not queue a thumbnail
        # job for every item it passes over.
        self._pending_scroll = QTimer(self)
        self._pending_scroll.setSingleShot(True)
        self._pending_scroll.setInterval(120)
        self._pending_scroll.timeout.connect(self._on_scrolled)

        self._build()

    def _build(self) -> None:
        self.builder = QueryBuilder(
            connection=self.db_connection,
            saved_searches=self.saved,
        )
        self.builder.setObjectName("query-builder")
        self.builder.queryChanged.connect(self._on_query_changed)

        self.run_button = QPushButton("Search")
        self.run_button.setObjectName("run-search")
        self.run_button.clicked.connect(self.run)

        self.clear_button = QPushButton("Clear")
        self.clear_button.setObjectName("clear-search")
        self.clear_button.clicked.connect(self.clear)

        self.summary = QLabel("Build a query and press Search.")
        self.summary.setObjectName("search-summary")
        self.summary.setWordWrap(True)

        self.count_label = QLabel("0 results")
        self.count_label.setObjectName("result-count")

        self.grid = ThumbnailGrid()
        self.grid.setObjectName("search-grid")
        self.grid.selectionChanged.connect(self._on_selection_changed)
        self.grid.visibleRangeChanged.connect(self._on_visible_range_changed)
        self.grid.itemActivated.connect(self._on_item_activated)

        self.scroll = QScrollArea()
        self.scroll.setWidget(self.grid)
        self.scroll.setWidgetResizable(True)
        self.scroll.setObjectName("search-grid-scroll")
        self.scroll.verticalScrollBar().valueChanged.connect(
            self._pending_scroll.start
        )

        self.right_panel = RightPanel(self.merger)

        results_splitter = QSplitter(Qt.Horizontal)
        results_splitter.setChildrenCollapsible(False)
        results_splitter.addWidget(self.scroll)
        results_splitter.addWidget(self.right_panel)
        results_splitter.setStretchFactor(0, 1)
        results_splitter.setStretchFactor(1, 0)
        self.right_panel.setMinimumWidth(300)
        self.right_panel.setMaximumWidth(460)
        self.right_panel.hide()

        results_layout = QVBoxLayout()
        results_layout.addWidget(self.summary)
        results_layout.addWidget(self.count_label)
        results_layout.addWidget(results_splitter, 1)

        results_widget = QWidget()
        results_widget.setObjectName("search-results")
        results_widget.setLayout(results_layout)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self.builder)
        splitter.addWidget(results_widget)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        self.builder.setMinimumWidth(320)
        self.builder.setMaximumWidth(460)

        buttons = QHBoxLayout()
        buttons.addWidget(self.run_button)
        buttons.addWidget(self.clear_button)
        buttons.addStretch(1)

        layout = QVBoxLayout(self)
        layout.addLayout(buttons)
        layout.addWidget(splitter, 1)
        self.setObjectName("search-panel")

    # -- running -----------------------------------------------------------

    def run(self) -> None:
        """Run the query the builder describes."""
        query = self.builder.query()

        if query.is_empty:
            # An empty query would match everything, and "show me
            # everything" is what the Archive section is for. Saying so
            # is better than quietly dumping the whole archive here.
            self.summary.setText(
                "Add at least one criterion before searching."
            )
            self._show_results([])
            return

        result = self.search.run(query)

        names = self.search.tag_names()
        self.summary.setText(query.describe(names))

        if result.unknown_tags:
            self.summary.setText(
                self.summary.text()
                + "  (some tags in the condition no longer exist)"
            )

        self._show_results(result.items)
        self.searchCompleted.emit(list(result.media_ids))

    def _show_results(self, items: list[LogicalMedia]) -> None:
        """Put the results into the grid."""
        self._results = list(items)

        self.grid.set_items(
            [
                GridItem(
                    media_id=item.media_id,
                    label=item.original_filename or item.media_id,
                    media_type=item.media_type,
                )
                for item in self._results
            ]
        )

        count = len(self._results)
        self.count_label.setText(f"{count} result{'s' if count != 1 else ''}")
        self.right_panel.show_nothing()

    def clear(self) -> None:
        """Clear the builder and the results."""
        from pam.search.advanced import AdvancedQuery as _Query

        self.builder.set_query(_Query(media_types=("image",)))
        self._show_results([])
        self.summary.setText("Build a query and press Search.")

    def results(self) -> list[LogicalMedia]:
        """The items currently shown."""
        return list(self._results)

    def _on_query_changed(self) -> None:
        """The builder changed: the summary follows it."""
        query = self.builder.query()
        if query.is_empty:
            self.summary.setText("Build a query and press Search.")
        else:
            names = self.search.tag_names()
            self.summary.setText(query.describe(names))

    # -- lazy loading ------------------------------------------------------

    def _on_visible_range_changed(self, media_ids: list[str]) -> None:
        """What is on screen: queue a thumbnail job for each of them.

        The job is Low priority, so a gridful of thumbnails can never
        delay the work that protects the archive.
        """
        if not media_ids:
            return

        missing = [
            media_id
            for media_id in media_ids
            if not self.cache.has(media_id, PORTRAIT_SIZE)
        ]
        if missing:
            self.thumbnails.queue(missing, PORTRAIT_SIZE)

        for media_id in media_ids:
            cached = self.cache.get(media_id, PORTRAIT_SIZE)
            if cached is not None:
                self.grid.set_thumbnail(media_id, str(cached))

    def _on_scrolled(self) -> None:
        """The scroll settled: ask the grid what is now visible."""
        self.grid.notify_visible_range()

    def refresh_visible_thumbnails(self) -> None:
        """Re-apply the cached thumbnails to the visible cells."""
        self._on_visible_range_changed(self.grid.visible_media_ids())

    # -- selection ---------------------------------------------------------

    def _on_selection_changed(self, media_ids: list[str]) -> None:
        """The selection changed: choose what the right panel shows."""
        if not media_ids:
            self.right_panel.show_nothing()
        elif len(media_ids) == 1:
            media = self._find(media_ids[0])
            if media is None:
                self.right_panel.show_nothing()
            else:
                cached = self.cache.get(media.media_id, PORTRAIT_SIZE)
                self.right_panel.show_preview(
                    media, str(cached) if cached else None
                )
        else:
            self.right_panel.show_bulk(media_ids)

    def _find(self, media_id: str) -> LogicalMedia | None:
        for item in self._results:
            if item.media_id == media_id:
                return item
        return None

    def _on_item_activated(self, media_id: str) -> None:
        logger.info("Activated %s from the search results", media_id)


def _default_database() -> Database:
    from pam.config import AppConfig

    database = Database(AppConfig.load().database_path)
    database.connect()
    database.migrate()
    return database


def _thumbnail_dir() -> Path:
    from pam.config import AppConfig

    return AppConfig.load().thumbnail_dir

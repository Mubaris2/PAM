"""The Archive section.

This is the controller. It owns the model (the list of media items),
the view (the thumbnail grid), and the right-hand panel, and it is the
one place that knows how those three fit together.

The behaviours the specification asks for, and where they live:

* **Thumbnail-based browsing** — the grid.
* **Lazy loading** — the grid only asks for what is on screen, and
  the browser queues a Low-priority job for each of those.
* **Built-in Image and Video classifications** — a filter row above
  the grid, with *All*, *Images*, and *Videos*.
* **Selection controls the right-side preview** — exactly one preview,
  exactly one bulk panel, or nothing at all.

The selection rule is the subtle one. A *single* selection shows the
preview; *several* show bulk actions instead; *none* hides the panel
entirely. The panel is never left visible showing stale content,
because a panel that shows the previous item's metadata is worse than
no panel at all.
"""

from __future__ import annotations

import enum
import logging
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from pam.db.schema import Database
from pam.media.models import LogicalMedia, MediaRepository, MediaType
from pam.metadata.merge import MetadataMerger
from pam.thumbnails.cache import PORTRAIT_SIZE, ThumbnailCache
from pam.thumbnails.service import ThumbnailService
from pam.ui.archive.preview_panel import RightPanel
from pam.ui.archive.thumbnail_grid import GridItem, ThumbnailGrid

logger = logging.getLogger(__name__)


class Classification(str, enum.Enum):
    """The built-in classifications."""

    ALL = "all"
    IMAGE = "image"
    VIDEO = "video"

    @property
    def label(self) -> str:
        return {
            Classification.ALL: "All",
            Classification.IMAGE: "Images",
            Classification.VIDEO: "Videos",
        }[self]

    def matches(self, media_type: MediaType) -> bool:
        if self is Classification.ALL:
            return True
        return media_type.value == self.value


class ArchiveBrowser(QWidget):
    """The Archive section."""

    #: Emitted with the selected media ids whenever the selection changes.
    selectionChanged = Signal(list)

    def __init__(self, database: Database | None = None, parent=None):
        super().__init__(parent)
        self.database = database or _default_database()
        self.db_connection = self.database.connect()
        self.media = MediaRepository(self.db_connection)
        self.merger = MetadataMerger(self.db_connection)

        cache_dir = Path(_thumbnail_dir())
        self.cache = ThumbnailCache(cache_dir)
        self.thumbnails = ThumbnailService(self.db_connection, cache=self.cache)

        self._all_items: list[LogicalMedia] = []
        self._visible_items: list[LogicalMedia] = []
        self._classification = Classification.ALL

        # The scroll handler is coalesced: a fast scroll produces many
        # events, and queueing a thumbnail job for each one would
        # flood the queue with work for items that were never seen.
        self._pending_scroll = QTimer(self)
        self._pending_scroll.setSingleShot(True)
        self._pending_scroll.setInterval(120)
        self._pending_scroll.timeout.connect(self._on_scrolled)

        self._build()

    # -- building ----------------------------------------------------------

    def _build(self) -> None:
        self.filter_combo = QComboBox()
        self.filter_combo.setObjectName("classification-filter")
        for classification in Classification:
            self.filter_combo.addItem(classification.label, classification.value)
        self.filter_combo.currentIndexChanged.connect(self._on_filter_changed)

        self.count_label = QLabel("0 items")
        self.count_label.setObjectName("item-count")

        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("refresh")
        self.refresh_button.clicked.connect(self.refresh)

        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("Show:"))
        toolbar.addWidget(self.filter_combo)
        toolbar.addWidget(self.count_label)
        toolbar.addStretch(1)
        toolbar.addWidget(self.refresh_button)

        self.grid = ThumbnailGrid()
        self.grid.setObjectName("thumbnail-grid")
        self.grid.selectionChanged.connect(self._on_selection_changed)
        self.grid.visibleRangeChanged.connect(self._on_visible_range_changed)
        self.grid.itemActivated.connect(self._on_item_activated)

        self.scroll = QScrollArea()
        self.scroll.setWidget(self.grid)
        self.scroll.setWidgetResizable(True)
        self.scroll.setObjectName("grid-scroll")
        self.scroll.verticalScrollBar().valueChanged.connect(
            self._pending_scroll.start
        )

        self.right_panel = RightPanel(self.merger)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self.scroll)
        splitter.addWidget(self.right_panel)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        self.right_panel.setMinimumWidth(300)
        self.right_panel.setMaximumWidth(460)
        self.right_panel.hide()

        layout = QVBoxLayout(self)
        layout.addLayout(toolbar)
        layout.addWidget(splitter)
        self.setObjectName("archive-browser")

    # -- model -------------------------------------------------------------

    def refresh(self) -> None:
        """Reload the archive from the database."""
        self._all_items = self.media.list_all()
        self._apply_filter()

    def set_items(self, items: list[LogicalMedia]) -> None:
        """Show a given set of items, bypassing the database.

        This is what the search section will use to show its results.
        """
        self._all_items = list(items)
        self._apply_filter()

    def items(self) -> list[LogicalMedia]:
        """The items currently shown."""
        return list(self._visible_items)

    def _apply_filter(self) -> None:
        classification = Classification(self.filter_combo.currentData())
        self._classification = classification
        self._visible_items = [
            item
            for item in self._all_items
            if classification.matches(item.media_type)
        ]

        self.grid.set_items(
            [
                GridItem(
                    media_id=item.media_id,
                    label=item.original_filename or item.media_id,
                    media_type=item.media_type,
                )
                for item in self._visible_items
            ]
        )
        self.count_label.setText(f"{len(self._visible_items)} items")
        self.right_panel.show_nothing()

    def _on_filter_changed(self) -> None:
        self._apply_filter()

    def set_classification(self, classification: Classification) -> None:
        """Change the built-in classification filter."""
        index = self.filter_combo.findData(classification.value)
        if index >= 0:
            self.filter_combo.setCurrentIndex(index)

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

        # Anything already cached is shown straight away.
        for media_id in media_ids:
            cached = self.cache.get(media_id, PORTRAIT_SIZE)
            if cached is not None:
                self.grid.set_thumbnail(media_id, str(cached))

    def _on_scrolled(self) -> None:
        """The scroll settled: ask the grid what is now visible."""
        self.grid.notify_visible_range()

    def refresh_visible_thumbnails(self) -> None:
        """Re-apply the cached thumbnails to the visible cells.

        Called after a batch of thumbnail jobs has finished.
        """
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

        self.selectionChanged.emit(media_ids)

    def _find(self, media_id: str) -> LogicalMedia | None:
        for item in self._visible_items:
            if item.media_id == media_id:
                return item
        return None

    def _on_item_activated(self, media_id: str) -> None:
        logger.info("Activated %s", media_id)

    def selected_ids(self) -> list[str]:
        return self.grid.selected_ids()

    def select(self, media_ids: list[str], additive: bool = False) -> None:
        self.grid.select(media_ids, additive)

    def clear_selection(self) -> None:
        self.grid.clear_selection()


def _default_database() -> Database:
    from pam.config import AppConfig

    database = Database(AppConfig.load().database_path)
    database.connect()
    database.migrate()
    return database


def _thumbnail_dir() -> Path:
    from pam.config import AppConfig

    return AppConfig.load().thumbnail_dir

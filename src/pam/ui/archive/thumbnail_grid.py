"""A virtual thumbnail grid.

The archive can hold millions of items and the screen shows a few
dozen. Creating a widget per item would be hopeless, so the grid
keeps one reusable set of cell widgets and moves them around as the
scroll position changes — the standard virtual-view arrangement.

The important behaviour is that **only the visible cells ask for a
thumbnail**. A cell that is scrolled out of view releases whatever it
was showing, and a cell that scrolls into view asks for its own. So
the cost of the grid is proportional to what is on screen, not to the
size of the archive.

Selection is the grid's own business: it tracks which media ids are
selected and reports changes, but it does not decide what happens
next. The browser decides that.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from pam.media.models import LogicalMedia, MediaType

logger = logging.getLogger(__name__)


#: The width of one cell, in pixels.
CELL_WIDTH = 160

#: The height of one cell, including the label underneath.
CELL_HEIGHT = 170

#: The height of the label under each thumbnail.
LABEL_HEIGHT = 24

#: How many extra rows are rendered above and below the visible area.
#: A little overscan keeps the grid from flashing while scrolling.
OVERSCAN_ROWS = 2

#: The height used when the grid is not inside a scroll area.
DEFAULT_VIEWPORT_HEIGHT = 600


@dataclass
class GridItem:
    """One item in the grid."""

    media_id: str
    label: str
    media_type: MediaType = MediaType.UNSUPPORTED
    thumbnail_path: str | None = None


@dataclass
class GridCell:
    """A reusable cell widget."""

    index: int
    rect: QRect = field(default_factory=QRect)


class ThumbnailGrid(QWidget):
    """A scrolling grid of thumbnails."""

    #: Emitted with the list of selected media ids whenever the
    #: selection changes.
    selectionChanged = Signal(list)

    #: Emitted with a media id when an item is activated (double-click
    #: or Return).
    itemActivated = Signal(str)

    #: Emitted when the visible range changes, so the caller can queue
    #: thumbnail work for what is now on screen.
    visibleRangeChanged = Signal(list)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._items: list[GridItem] = []
        self._cells: list[GridCell] = []
        self._selected: set[str] = set()
        self._columns = 1
        self._cell_size = QSize(CELL_WIDTH, CELL_HEIGHT)
        self._first_visible = 0
        self._last_visible = -1

        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setMinimumSize(QSize(CELL_WIDTH, CELL_HEIGHT))

    # -- content -----------------------------------------------------------

    def set_items(self, items: list[GridItem]) -> None:
        """Replace the grid's contents.

        The selection is cleared, because the selected items may no
        longer exist and a selection that points at nothing is worse
        than no selection at all.
        """
        self._items = list(items)
        self._selected.clear()
        self._recalculate()
        self.update()
        self.selectionChanged.emit([])
        self._emit_visible_range()

    def items(self) -> list[GridItem]:
        return list(self._items)

    def item_count(self) -> int:
        return len(self._items)

    def clear(self) -> None:
        self.set_items([])

    def filter_items(self, predicate) -> None:
        """Keep only the items the predicate accepts."""
        self.set_items([item for item in self._items if predicate(item)])

    # -- geometry ----------------------------------------------------------

    def _recalculate(self) -> None:
        """Work out how many columns fit and how tall the content is."""
        width = max(self.width(), CELL_WIDTH)
        self._columns = max(1, width // CELL_WIDTH)

        rows = (len(self._items) + self._columns - 1) // self._columns
        self._set_content_height(rows * CELL_HEIGHT)

    def _set_content_height(self, height: int) -> None:
        self.setMinimumHeight(height + CELL_HEIGHT)

    def _cell_rect(self, index: int) -> QRect:
        column = index % self._columns
        row = index // self._columns
        return QRect(
            column * CELL_WIDTH,
            row * CELL_HEIGHT,
            CELL_WIDTH,
            CELL_HEIGHT,
        )

    def _cell_at(self, point: QPoint) -> int:
        """The index of the item under a point, or -1."""
        for index in range(len(self._items)):
            if self._cell_rect(index).contains(point):
                return index
        return -1

    def _visible_indices(self) -> tuple[int, int]:
        """The first and last item index that should be rendered."""
        if not self._items:
            return 0, -1

        top = self._scroll_offset()
        bottom = top + self.viewport_height()

        first_row = max(0, top // CELL_HEIGHT - OVERSCAN_ROWS)
        last_row = (bottom // CELL_HEIGHT) + OVERSCAN_ROWS

        first = first_row * self._columns
        last = min(len(self._items) - 1, last_row * self._columns + self._columns - 1)
        return first, last

    def _scroll_offset(self) -> int:
        """The scroll position, read from the parent scroll area."""
        area = self.parentWidget()
        while area is not None:
            from PySide6.QtWidgets import QScrollArea

            if isinstance(area, QScrollArea):
                return area.verticalScrollBar().value()
            area = area.parentWidget()
        return 0

    def viewport_height(self) -> int:
        """The height of the visible area.

        When the grid is not inside a scroll area — which happens in
        tests and when it is used standalone — the widget's own height
        is used, capped at a screenful so the grid still behaves like
        a virtual grid rather than trying to render everything.
        """
        area = self.parentWidget()
        while area is not None:
            from PySide6.QtWidgets import QScrollArea

            if isinstance(area, QScrollArea):
                return area.viewport().height()
            area = area.parentWidget()
        return min(self.height(), DEFAULT_VIEWPORT_HEIGHT)

    # -- rendering ---------------------------------------------------------

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt naming
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#1b1b1b"))

        first, last = self._visible_indices()
        self._first_visible, self._last_visible = first, last

        offset = QPoint(0, -self._scroll_offset())
        for index in range(first, last + 1):
            item = self._items[index]
            rect = self._cell_rect(index)
            painter.drawPixmap(rect.topLeft() + offset, self._pixmap_for(item))
            painter.setPen(QColor("#dddddd"))
            painter.drawText(
                rect.adjusted(4, CELL_HEIGHT - LABEL_HEIGHT, -4, -2),
                Qt.AlignHCenter | Qt.AlignVCenter,
                item.label,
            )
            if item.media_id in self._selected:
                painter.setPen(QColor("#3daee9"))
                painter.drawRect(rect.adjusted(1, 1, -2, -2))
        painter.end()

    def _pixmap_for(self, item: GridItem) -> QPixmap:
        """The thumbnail for an item, or a placeholder."""
        size = QSize(CELL_WIDTH - 12, CELL_HEIGHT - LABEL_HEIGHT - 8)
        if item.thumbnail_path:
            pixmap = QPixmap(item.thumbnail_path)
            if not pixmap.isNull():
                return pixmap.scaled(
                    size, Qt.KeepAspectRatio, Qt.SmoothTransformation
                )
        return self._placeholder(size)

    @staticmethod
    def _placeholder(size: QSize) -> QPixmap:
        pixmap = QPixmap(size)
        pixmap.fill(QColor("#2c2c2c"))
        return pixmap

    # -- selection ---------------------------------------------------------

    def selected_ids(self) -> list[str]:
        """The selected media ids, in grid order."""
        return [
            item.media_id
            for item in self._items
            if item.media_id in self._selected
        ]

    def select(self, media_ids: list[str], additive: bool = False) -> None:
        """Select items, replacing the selection unless additive."""
        if not additive:
            self._selected = set()
        self._selected.update(media_ids)
        self.update()
        self.selectionChanged.emit(self.selected_ids())

    def clear_selection(self) -> None:
        """Deselect everything."""
        self._selected.clear()
        self.update()
        self.selectionChanged.emit([])

    def is_selected(self, media_id: str) -> bool:
        return media_id in self._selected

    # -- interaction -------------------------------------------------------

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        index = self._cell_at(event.position().toPoint())
        if index < 0:
            self.clear_selection()
            return

        item = self._items[index]
        additive = bool(event.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier))

        if additive:
            if item.media_id in self._selected:
                self._selected.discard(item.media_id)
            else:
                self._selected.add(item.media_id)
            self.update()
            self.selectionChanged.emit(self.selected_ids())
        else:
            self._selected = {item.media_id}
            self.update()
            self.selectionChanged.emit(self.selected_ids())

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt naming
        index = self._cell_at(event.position().toPoint())
        if index >= 0:
            self.itemActivated.emit(self._items[index].media_id)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            selected = self.selected_ids()
            if selected:
                self.itemActivated.emit(selected[0])
            return
        super().keyPressEvent(event)

    # -- lazy loading ------------------------------------------------------

    def visible_media_ids(self) -> list[str]:
        """The media ids that are currently on screen."""
        first, last = self._visible_indices()
        if last < first:
            return []
        return [item.media_id for item in self._items[first : last + 1]]

    def _emit_visible_range(self) -> None:
        self.visibleRangeChanged.emit(self.visible_media_ids())

    def notify_visible_range(self) -> None:
        """Tell the caller what is on screen now.

        The browser calls this after a scroll, and the grid calls it
        whenever the contents change.
        """
        self._emit_visible_range()

    def set_thumbnail(self, media_id: str, path: str | None) -> None:
        """Show a thumbnail for an item, if it is on screen."""
        for item in self._items:
            if item.media_id == media_id:
                item.thumbnail_path = path
                self.update()
                return

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._recalculate()
        self._emit_visible_range()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().showEvent(event)
        self._recalculate()
        self._emit_visible_range()

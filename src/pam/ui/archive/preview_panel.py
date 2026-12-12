"""The right-hand preview panel.

The panel is *conditional*, which is the whole point of it:

* **No selection** — the panel is not shown at all. A placeholder
  would be a lie: there is no item to preview, and an empty frame
  pretending otherwise just takes up space and invites the user to
  wonder what it is for.
* **One selection** — the item's preview, with its effective metadata.
* **Several selections** — a bulk-actions panel instead, because there
  is no single item to preview and pretending otherwise would be
  dishonest.

The metadata shown is the *effective* metadata: the extracted base
values with the user's corrections applied on top. The preview shows
what the user believes is true, not what the extractor happened to
read. A corrected field is marked, so the user can see that it was
changed.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFormLayout,
    QGroupBox,
    QLabel,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from pam.media.models import LogicalMedia
from pam.metadata.merge import MetadataMerger, ValueSource

logger = logging.getLogger(__name__)


class PreviewPanel(QWidget):
    """Shows one selected item."""

    def __init__(self, merger: MetadataMerger | None = None, parent=None):
        super().__init__(parent)
        self.merger = merger
        self.media: LogicalMedia | None = None

        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(QSize(260, 200))
        self.preview.setObjectName("preview-image")

        self.title = QLabel()
        self.title.setWordWrap(True)
        self.title.setObjectName("preview-title")

        self.form = QFormLayout()
        self.form.setLabelAlignment(Qt.AlignRight | Qt.AlignTop)
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)

        self.metadata_box = QGroupBox("Metadata")
        metadata_layout = QVBoxLayout(self.metadata_box)
        metadata_layout.addLayout(self.form)

        layout = QVBoxLayout(self)
        layout.addWidget(self.title)
        layout.addWidget(self.preview)
        layout.addWidget(self.metadata_box)
        layout.addStretch(1)

        self.setObjectName("preview-panel")

    # -- showing -----------------------------------------------------------

    def show_media(self, media: LogicalMedia, thumbnail_path: str | None = None) -> None:
        """Show one item."""
        self.media = media
        self.title.setText(media.original_filename or media.media_id)
        self._set_thumbnail(thumbnail_path)
        self._fill_metadata(media)

    def _set_thumbnail(self, thumbnail_path: str | None) -> None:
        if thumbnail_path and Path(thumbnail_path).exists():
            pixmap = QPixmap(thumbnail_path)
            if not pixmap.isNull():
                self.preview.setPixmap(
                    pixmap.scaled(
                        QSize(260, 200),
                        Qt.KeepAspectRatio,
                        Qt.SmoothTransformation,
                    )
                )
                return
        self.preview.clear()
        self.preview.setText("No preview available")

    def _fill_metadata(self, media: LogicalMedia) -> None:
        """Fill the form with the effective metadata.

        The form is cleared first, because the panel is reused: without
        that, a previous item's fields would linger next to the new
        item's, which is worse than showing nothing.
        """
        self._clear_form()

        self._add_row("Type", media.media_type.value)
        self._add_row("Size", _format_size(media.size_bytes))
        self._add_row("Ingested", media.ingested_at or "")

        if self.merger is None:
            return

        try:
            merged = self.merger.merge(media.media_id)
        except Exception:  # noqa: BLE001 - a broken row must not blank the panel
            logger.exception("Could not read the metadata for %s", media.media_id)
            return

        for field in merged.fields:
            value = field.value
            if value is None or value == "":
                continue
            label = field.field_name
            if field.source is ValueSource.OVERRIDE:
                label = f"{label} (corrected)"
            self._add_row(label, value)

    def field_values(self) -> list[str]:
        """The effective metadata values currently shown.

        Reading the form back is ugly, but it is how a test checks what
        the user would see, and the form is the truth here.
        """
        from PySide6.QtWidgets import QFormLayout

        values: list[str] = []
        for row in range(self.form.rowCount()):
            item = self.form.itemAt(row, QFormLayout.FieldRole)
            if item is not None and item.widget() is not None:
                values.append(item.widget().text())
        return values

    def row_labels(self) -> list[str]:
        """The labels of every field shown."""
        from PySide6.QtWidgets import QFormLayout

        labels: list[str] = []
        for row in range(self.form.rowCount()):
            item = self.form.itemAt(row, QFormLayout.LabelRole)
            if item is not None and item.widget() is not None:
                labels.append(item.widget().text())
        return labels

    def _clear_form(self) -> None:
        while self.form.count():
            item = self.form.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _add_row(self, label: str, value: str) -> None:
        field = QLabel(str(value))
        field.setWordWrap(True)
        field.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.form.addRow(QLabel(label), field)


def _format_size(size: int | None) -> str:
    """A size in bytes, as something a person can read."""
    if size is None or size < 0:
        return "Unknown"
    if size < 1024:
        return f"{size} B"
    units = ("KB", "MB", "GB", "TB")
    value = float(size)
    for unit in units:
        value /= 1024
        if value < 1024:
            return f"{value:.1f} {unit}"
    return f"{value:.1f} PB"


class BulkActionsPanel(QWidget):
    """Shown when several items are selected.

    There is no single item to preview, so this panel says what is
    selected and offers the actions that make sense for a group. The
    actions themselves are wired up by the browser, because that is
    where the archive's rules live.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.selected_ids: list[str] = []

        self.heading = QLabel()
        self.heading.setObjectName("bulk-heading")
        self.heading.setWordWrap(True)

        self.buttons: dict[str, QPushButton] = {}
        layout = QVBoxLayout(self)
        layout.addWidget(self.heading)
        for name, label in (
            ("tag", "Tag selected items"),
            ("delete", "Request deletion"),
            ("replicate", "Replicate to another space"),
        ):
            button = QPushButton(label)
            self.buttons[name] = button
            layout.addWidget(button)
        layout.addStretch(1)
        self.setObjectName("bulk-panel")
        self.set_selected([])

    def set_selected(self, media_ids: list[str]) -> None:
        """Show how many items are selected."""
        self.selected_ids = list(media_ids)
        count = len(media_ids)
        self.heading.setText(
            f"{count} item{'s' if count != 1 else ''} selected.\n\n"
            "Choose an action to apply to all of them."
        )


class RightPanel(QWidget):
    """The right-hand side of the archive: preview, bulk actions, or nothing.

    The three states are mutually exclusive and the panel is *hidden*
    rather than emptied when there is nothing to show. That is the
    difference between "there is nothing here" and "there is something
    here but it is blank", and the second is confusing.
    """

    def __init__(self, merger: MetadataMerger | None = None, parent=None):
        super().__init__(parent)
        self.merger = merger
        self.preview = PreviewPanel(merger)
        self.bulk = BulkActionsPanel()

        self.splitter = QSplitter(Qt.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self.preview)
        self.splitter.addWidget(self.bulk)

        self.stack = QWidget()
        self.stack_layout = QVBoxLayout(self.stack)
        self.stack_layout.setContentsMargins(0, 0, 0, 0)
        self.stack_layout.addWidget(self.splitter)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.stack)
        self.setObjectName("right-panel")

        self.preview.hide()
        self.bulk.hide()
        self.hide()

        #: Which of the three states the panel is in. This is tracked
        #: explicitly rather than read from ``isVisible()``, because a
        #: widget inside a window that has not been shown yet is not
        #: "visible" no matter what the panel is doing.
        self._mode = "hidden"

    # -- the three states --------------------------------------------------

    def show_nothing(self) -> None:
        """No selection: hide the panel entirely."""
        self._mode = "hidden"
        self.preview.hide()
        self.bulk.hide()
        self.hide()

    def show_preview(self, media: LogicalMedia, thumbnail_path: str | None = None) -> None:
        """One selection: show that item."""
        self._mode = "preview"
        self.bulk.hide()
        self.preview.show_media(media, thumbnail_path)
        self.preview.show()
        self.show()

    def show_bulk(self, media_ids: list[str]) -> None:
        """Several selections: show the bulk actions."""
        self._mode = "bulk"
        self.preview.hide()
        self.bulk.set_selected(media_ids)
        self.bulk.show()
        self.show()

    @property
    def mode(self) -> str:
        """Which of the three states the panel is in."""
        return self._mode

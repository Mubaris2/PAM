"""The quick search box in the Archive section.

A single line of text, a match-mode toggle, and a count of what was found.

Three behaviours matter:

* **The search is debounced.** Every keystroke would otherwise re-read the
  metadata of every item in the archive, and the grid would flicker through
  partial results. A short pause before searching makes it feel instant
  without doing the work on every character.
* **The count is shown next to the box**, so the user knows what they are
  about to look at.
* **Clearing the box restores the whole archive.** An empty search is not a
  request to show nothing — it is a request to stop filtering.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QToolButton,
    QWidget,
)

from pam.search.quick import MatchMode, QuickSearchService
from pam.settings.search_fields import SearchFieldSettings, SearchFieldStore

logger = logging.getLogger(__name__)


class QuickSearchBar(QWidget):
    """The search box and its mode toggle."""

    #: Emitted with the matching media ids when a search completes.
    searchCompleted = Signal(list)

    #: Emitted with the number of matches when a search completes.
    resultCount = Signal(int)

    def __init__(
        self,
        search_service: QuickSearchService,
        store: SearchFieldStore | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.service = search_service
        self.store = store or SearchFieldStore()
        # The service may already know which fields to search (the caller
        # may have loaded them, or injected them). The saved file wins when
        # there is one; otherwise the service's set is kept.
        self._settings = self.store.load(fallback=search_service.settings)

        self._build()

        # The debounce. Typing "mumbai" fires six text-changed signals; only
        # the last one should cause a search.
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(180)
        self._debounce.timeout.connect(self.run_search)

        # A search that is already running must not be shown when it
        # finishes, if the user has typed since it started.
        self._search_serial = 0

    # -- building ----------------------------------------------------------

    def _build(self) -> None:
        self.input = QLineEdit()
        self.input.setObjectName("quick-search-input")
        self.input.setPlaceholderText("Search the archive…")
        self.input.setClearButtonEnabled(True)
        self.input.textChanged.connect(self._on_text_changed)

        self.clear_button = QToolButton()
        self.clear_button.setObjectName("quick-search-clear")
        self.clear_button.setText("×")
        self.clear_button.setToolTip("Clear the search")
        self.clear_button.clicked.connect(self.clear)

        self.mode_combo = QComboBox()
        self.mode_combo.setObjectName("quick-search-mode")
        for mode in MatchMode:
            self.mode_combo.addItem(mode.label, mode.value)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)

        self.count_label = QLabel("")
        self.count_label.setObjectName("quick-search-count")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.input, 1)
        layout.addWidget(self.clear_button)
        layout.addWidget(self.mode_combo)
        layout.addWidget(self.count_label)
        self.setObjectName("quick-search-bar")

    # -- searching ---------------------------------------------------------

    def _on_text_changed(self, text: str) -> None:
        if not text.strip():
            # An empty box means "stop filtering", not "show nothing".
            self._debounce.stop()
            self._emit_results([])
            return
        self._debounce.start()

    def _on_mode_changed(self) -> None:
        if self.input.text().strip():
            self._debounce.start()

    def run_search(self) -> None:
        """Run the search now."""
        text = self.input.text().strip()
        if not text:
            self._emit_results([])
            return

        self._search_serial += 1
        serial = self._search_serial

        mode = MatchMode(self.mode_combo.currentData())
        result = self.service.search(text, mode, self._settings.fields())

        # A newer search has started since this one began; this result is
        # stale and showing it would flicker the grid backwards.
        if serial != self._search_serial:
            return

        self._emit_results(list(result.media_ids))

    def _emit_results(self, media_ids: list[str]) -> None:
        self.count_label.setText(
            f"{len(media_ids)} result{'s' if len(media_ids) != 1 else ''}"
            if media_ids
            else ""
        )
        self.resultCount.emit(len(media_ids))
        self.searchCompleted.emit(media_ids)

    def clear(self) -> None:
        """Clear the search and restore the whole archive."""
        self._debounce.stop()
        self.input.clear()
        self._emit_results([])

    # -- reading -----------------------------------------------------------

    def text(self) -> str:
        return self.input.text()

    def set_text(self, text: str) -> None:
        self.input.setText(text)

    @property
    def mode(self) -> MatchMode:
        return MatchMode(self.mode_combo.currentData())

    def set_mode(self, mode: MatchMode) -> None:
        index = self.mode_combo.findData(mode.value)
        if index >= 0:
            self.mode_combo.setCurrentIndex(index)

    @property
    def settings(self) -> SearchFieldSettings:
        return self._settings

    def reload_settings(self, settings: SearchFieldSettings | None = None) -> None:
        """Pick up a changed field setting.

        The settings panel can change which fields are searched while the
        search bar is on screen, and the next search should use the new
        set without the user having to restart anything. A `settings`
        argument overrides the saved file, which is what the panel does
        after it has written the change out.
        """
        if settings is not None:
            self._settings = settings
        else:
            self._settings = self.store.load(fallback=self._settings)
        if self.input.text().strip():
            self._debounce.start()
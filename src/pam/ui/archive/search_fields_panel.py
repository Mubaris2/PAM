"""The panel that chooses which fields quick search covers.

The whole point of this panel is that the behaviour of quick search is the
user's choice, so it is a plain list of checkboxes over every field the
archive has, plus the defaults, with a note explaining what each one is for.

Two things it must do that are easy to forget:

* **Changes persist immediately.** Not on exit, not on an "Apply" button.
  A user who ticks a box and closes the window expects it to have stuck.
* **The file's own name is always searched.** It is shown, but disabled,
  with a note saying why. A search that ignores the file's name is not a
  search over the archive.

This is the first step of the settings UI, which Step 32 generalises into
the full settings panel. The layout here is intentionally plain so that
step has something to extend rather than something to unpick.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from pam.settings.search_fields import (
    ALWAYS_SEARCHED,
    SearchFieldSettings,
    SearchFieldStore,
)
from pam.search.quick import QuickSearchService

logger = __import__("logging").getLogger(__name__)


class SearchFieldsPanel(QWidget):
    """A checkbox list of the fields quick search covers."""

    #: Emitted whenever a field is turned on or off, so other parts of the
    #: UI can react without having to watch the file.
    settingsChanged = Signal(object)

    def __init__(
        self,
        store: SearchFieldStore | None = None,
        search_service: QuickSearchService | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.store = store or SearchFieldStore()
        self.search_service = search_service
        self._settings = self.store.load()

        self._build()
        self._rebuild_fields()

    # -- building ----------------------------------------------------------

    def _build(self) -> None:
        self.intro = QLabel(
            "Quick search looks through the fields you choose below. "
            "Words you type must all appear somewhere for an item to match."
        )
        self.intro.setWordWrap(True)

        self.always_label = QLabel(
            "The file's own name is always searched."
        )
        self.always_label.setWordWrap(True)
        self.always_label.setObjectName("always-searched")

        self.field_list = QWidget()
        self.field_layout = QVBoxLayout(self.field_list)
        self.field_layout.setAlignment(Qt.AlignTop)

        self.scroll = QScrollArea()
        self.scroll.setWidget(self.field_list)
        self.scroll.setWidgetResizable(True)
        self.scroll.setObjectName("field-list")

        self.reset_button = QPushButton("Restore defaults")
        self.reset_button.setObjectName("reset-defaults")
        self.reset_button.clicked.connect(self._on_reset)

        self.status = QLabel()
        self.status.setObjectName("status")
        self.status.setWordWrap(True)

        group = QGroupBox("Fields searched by quick search")
        layout = QVBoxLayout(group)
        layout.addWidget(self.scroll)
        layout.addWidget(self.reset_button)
        layout.addWidget(self.status)

        outer = QVBoxLayout(self)
        outer.addWidget(self.intro)
        outer.addWidget(self.always_label)
        outer.addWidget(group)
        outer.addStretch(1)
        self.setObjectName("search-fields-panel")

    def _rebuild_fields(self) -> None:
        """Show a checkbox for every field the archive offers."""
        # Clear the previous checkboxes: the panel is rebuilt whenever the
        # field list changes, and stale rows would be worse than none.
        while self.field_layout.count():
            item = self.field_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        names = self._available_fields()
        settings = self._settings
        for name in names:
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)

            box = QCheckBox(name)
            box.setObjectName(f"field-{name}")
            always = name in ALWAYS_SEARCHED
            box.setChecked(always or settings.is_enabled(name))
            box.setEnabled(not always)
            if always:
                box.setToolTip(
                    "Quick search always matches the file's own name."
                )
            box.toggled.connect(lambda checked, n=name: self._on_toggled(n, checked))

            row_layout.addWidget(box)
            if always:
                note = QLabel("(always searched)")
                note.setObjectName("field-note")
                row_layout.addWidget(note)
            row_layout.addStretch(1)

            self.field_layout.addWidget(row)

        self.status.setText(
            f"{len(settings.fields())} field(s) searched out of {len(names)} available."
        )

    def _available_fields(self) -> list[str]:
        """Every field the settings panel should offer.

        The search service knows what the archive actually contains. When
        there is no service, the default set is used, so the panel still
        opens with something sensible in it.
        """
        if self.search_service is not None:
            try:
                return self.search_service.available_fields()
            except Exception:  # noqa: BLE001 - an unreadable archive still opens
                logger.exception("Could not list the archive's metadata fields")
        from pam.settings.search_fields import DEFAULT_SEARCH_FIELDS

        return list(DEFAULT_SEARCH_FIELDS)

    # -- interaction -------------------------------------------------------

    def _on_toggled(self, field_name: str, checked: bool) -> None:
        self._settings.set_enabled(field_name, checked)
        self.store.save(self._settings)
        self.status.setText(
            f"{len(self._settings.fields())} field(s) searched."
        )
        self.settingsChanged.emit(self._settings)

    def _on_reset(self) -> None:
        self._settings.reset_to_defaults()
        self.store.save(self._settings)
        self._rebuild_fields()
        self.settingsChanged.emit(self._settings)

    # -- reading -----------------------------------------------------------

    @property
    def settings(self) -> SearchFieldSettings:
        return self._settings
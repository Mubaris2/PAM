"""How batches of work are reported, and how work is chosen.

Two things here:

* **Batch completion** — whether a finished batch is reported as a
  summary, in detail, or not at all. The default is *Summary*.
* **Quick-search fields** — the fields quick search looks at. This is
  the setting the specification calls out by name, and it keeps its own
  file on disk, so the search code reads it from where it always has.

Every change here is written out **immediately**: no Apply button, no
"are you sure you want to quit?" at the end of the session.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from pam.settings.models import BatchCompletion
from pam.settings.search_fields import (
    ALWAYS_SEARCHED,
    DEFAULT_SEARCH_FIELDS,
    SearchFieldSettings,
)

logger = logging.getLogger(__name__)


class BatchPanel(QWidget):
    """The batch-completion and quick-search field settings."""

    #: Emitted whenever a setting changes, so other parts of the UI can
    #: react without watching the file.
    settingsChanged = Signal(object)

    def __init__(self, settings=None, store=None, search_fields=None, parent=None):
        super().__init__(parent)
        from pam.settings.persistence import SettingsStore

        self.store = store or SettingsStore()
        self._settings = settings or self.store.settings
        self._fields = search_fields or self.store.load_search_fields()
        self._updating = False

        self._build()
        self._rebuild_fields()

    # -- building ----------------------------------------------------------

    def _build(self) -> None:
        self.intro = QLabel(
            "Quick search looks through the fields you choose. Words you "
            "type must all appear somewhere for an item to match."
        )
        self.intro.setWordWrap(True)

        self.batch_combo = QComboBox()
        self.batch_combo.setObjectName("settings-batch-completion")
        for member in BatchCompletion:
            self.batch_combo.addItem(member.label, member.value)
        self.batch_combo.currentIndexChanged.connect(self._on_changed)

        self.always_label = QLabel("The file's own name is always searched.")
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

        batch_group = QGroupBox("Batch completion")
        batch_form = QFormLayout(batch_group)
        batch_form.addRow("When a batch finishes, show:", self.batch_combo)

        field_group = QGroupBox("Fields searched by quick search")
        field_layout = QVBoxLayout(field_group)
        field_layout.addWidget(self.scroll)
        field_layout.addWidget(self.reset_button)
        field_layout.addWidget(self.status)

        layout = QVBoxLayout(self)
        layout.addWidget(self.intro)
        layout.addWidget(batch_group)
        layout.addWidget(self.always_label)
        layout.addWidget(field_group, 1)
        self.setObjectName("settings-batch-panel")

    def _rebuild_fields(self) -> None:
        """Show a checkbox for every field quick search can cover."""
        while self.field_layout.count():
            item = self.field_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        names = list(DEFAULT_SEARCH_FIELDS)
        for name in self._fields.fields():
            if name not in names:
                names.append(name)

        for name in names:
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)

            box = QCheckBox(name)
            box.setObjectName(f"field-{name}")
            always = name in ALWAYS_SEARCHED
            box.setChecked(always or self._fields.is_enabled(name))
            box.setEnabled(not always)
            if always:
                box.setToolTip("Quick search always matches the file's own name.")
            box.toggled.connect(lambda checked, n=name: self._on_toggled(n, checked))

            row_layout.addWidget(box)
            if always:
                note = QLabel("(always searched)")
                note.setObjectName("field-note")
                row_layout.addWidget(note)
            row_layout.addStretch(1)

            self.field_layout.addWidget(row)

        self.status.setText(
            f"{len(self._fields.fields())} field(s) searched out of "
            f"{len(names)} available."
        )

    # -- changing ----------------------------------------------------------

    def _on_changed(self, *_args) -> None:
        if self._updating:
            return

        self._settings.batch_completion = BatchCompletion.parse(
            self.batch_combo.currentData()
        )
        self.store.save(self._settings)
        self.settingsChanged.emit(self._settings)

    def _on_toggled(self, field_name: str, checked: bool) -> None:
        self._fields.set_enabled(field_name, checked)
        self.store.save_search_fields(self._fields)
        self.status.setText(f"{len(self._fields.fields())} field(s) searched.")
        self.settingsChanged.emit(self._fields)

    def _on_reset(self) -> None:
        self._fields.reset_to_defaults()
        self.store.save_search_fields(self._fields)
        self._rebuild_fields()
        self.settingsChanged.emit(self._fields)

    # -- reading -----------------------------------------------------------

    @property
    def settings(self):
        return self._settings

    @property
    def search_fields(self) -> SearchFieldSettings:
        return self._fields


__all__ = ["BatchPanel"]

"""How PAM looks, and how hard it works.

Two things live here because they are both about the *presentation* of
the work rather than about what the work is:

* **Appearance** — System, Light or Dark. The default is *System*, so
  PAM follows the desktop's own theme rather than imposing one.
* **Thumbnail grid density** — Adaptive, Compact or Comfortable. The
  default is *Adaptive*: the grid packs itself to the width it has.

**The worker thread limit** lives here too, because it decides how much
of the machine the interface can keep busy while it stays responsive.
The default is *automatic*, which means about 70% of the CPU threads.
"""

from __future__ import annotations

import logging

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from pam.settings.models import (
    DEFAULT_WORKER_FRACTION,
    Appearance,
    GridDensity,
)

logger = logging.getLogger(__name__)


class AppearancePanel(QWidget):
    """The appearance, grid density and worker-limit settings."""

    def __init__(self, settings=None, store=None, parent=None):
        super().__init__(parent)
        from pam.settings.persistence import SettingsStore

        self.store = store or SettingsStore()
        self._settings = settings or self.store.settings
        self._updating = False

        self._build()
        self._load()

    # -- building ----------------------------------------------------------

    def _build(self) -> None:
        self.appearance_combo = QComboBox()
        self.appearance_combo.setObjectName("settings-appearance")
        for member in Appearance:
            self.appearance_combo.addItem(member.label, member.value)

        self.density_combo = QComboBox()
        self.density_combo.setObjectName("settings-grid-density")
        for member in GridDensity:
            self.density_combo.addItem(member.label, member.value)

        self.worker_limit_spin = QSpinBox()
        self.worker_limit_spin.setObjectName("settings-worker-limit")
        self.worker_limit_spin.setRange(0, 512)
        self.worker_limit_spin.setSpecialValueText("Automatic")
        self.worker_limit_spin.setToolTip(
            "0 means automatic: about 70% of the machine's CPU threads."
        )

        self.worker_fraction_spin = QSpinBox()
        self.worker_fraction_spin.setObjectName("settings-worker-fraction")
        self.worker_fraction_spin.setRange(5, 100)
        self.worker_fraction_spin.setSuffix(" %")
        self.worker_fraction_spin.setToolTip(
            "How much of the machine's CPU threads the workers use when the "
            "thread limit is automatic."
        )

        self.automatic_check = QCheckBox(
            "Use the machine's thread count automatically"
        )
        self.automatic_check.setObjectName("settings-worker-automatic")

        form = QFormLayout()
        form.addRow("Appearance:", self.appearance_combo)
        form.addRow("Thumbnail grid density:", self.density_combo)

        worker_group = QGroupBox("Worker threads")
        worker_form = QFormLayout(worker_group)
        worker_form.addRow("Thread limit:", self.worker_limit_spin)
        worker_form.addRow("Share of CPU threads:", self.worker_fraction_spin)
        worker_form.addRow("", self.automatic_check)

        self.appearance_combo.currentIndexChanged.connect(self._on_changed)
        self.density_combo.currentIndexChanged.connect(self._on_changed)
        self.worker_limit_spin.valueChanged.connect(self._on_changed)
        self.worker_fraction_spin.valueChanged.connect(self._on_changed)
        self.automatic_check.toggled.connect(self._on_changed)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(worker_group)
        layout.addStretch(1)
        self.setObjectName("settings-appearance-panel")

    # -- loading and saving ------------------------------------------------

    def _load(self) -> None:
        """Show the stored values."""
        self._updating = True
        try:
            self._select(self.appearance_combo, self._settings.appearance.value)
            self._select(self.density_combo, self._settings.grid_density.value)
            self.worker_limit_spin.setValue(self._settings.worker_thread_limit or 0)
            self.worker_fraction_spin.setValue(
                int(round(self._settings.worker_fraction * 100))
            )
            self.automatic_check.setChecked(self._settings.worker_thread_limit is None)
            self.worker_limit_spin.setEnabled(
                self._settings.worker_thread_limit is not None
            )
            self.worker_fraction_spin.setEnabled(
                self._settings.worker_thread_limit is None
            )
        finally:
            self._updating = False

    def _select(self, combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _on_changed(self, *_args) -> None:
        """A value changed: write it out immediately."""
        if self._updating:
            return

        self._settings.appearance = Appearance.parse(
            self.appearance_combo.currentData()
        )
        self._settings.grid_density = GridDensity.parse(
            self.density_combo.currentData()
        )

        if self.automatic_check.isChecked():
            self._settings.worker_thread_limit = None
        else:
            limit = self.worker_limit_spin.value()
            self._settings.worker_thread_limit = limit if limit > 0 else None

        self._settings.worker_fraction = (
            self.worker_fraction_spin.value() / 100.0
        )

        self.worker_limit_spin.setEnabled(not self.automatic_check.isChecked())
        self.worker_fraction_spin.setEnabled(self.automatic_check.isChecked())

        self.store.save(self._settings)

    @property
    def settings(self):
        return self._settings


__all__ = ["AppearancePanel"]

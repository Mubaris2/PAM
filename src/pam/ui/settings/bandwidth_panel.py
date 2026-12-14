"""The panel where the user sets the bandwidth budget.

The panel covers the three numbers that decide how much of the
connection the archive may use:

* **The global limit** — how fast the archive may go in total. In
  adaptive mode this is worked out from what the transfers have
  achieved; in manual mode it is exactly what the user typed.
* **Each provider's share** — how much of the budget one provider may
  have. A provider with no share may borrow an idle provider's share.
* **Each provider's concurrency** — how many transfers may run against
  one provider at once. A provider that throttles badly when ten files
  go at once does better with two.

Two things it must do that are easy to forget:

* **Changes persist immediately.** Not on exit, not on an "Apply"
  button. A user who changes a preference and then closes the window
  expects it to have stuck.
* **The current usage is shown.** A limit the user cannot see the
  effect of is a limit they cannot adjust sensibly, so the panel shows
  what the transfers have actually been doing.

This is the bandwidth half of the settings UI. Step 32 generalises it
into the full settings panel.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pam.jobs.bandwidth import BandwidthManager, BudgetMode
from pam.settings.bandwidth import (
    RATE_CHOICES,
    BandwidthMode as SettingsMode,
    BandwidthSettings,
    BandwidthStore,
    ProviderAllocation,
)
from pam.storage.cloud.bandwidth import format_rate

logger = logging.getLogger(__name__)


class BandwidthPanel(QWidget):
    """The bandwidth settings."""

    #: Emitted whenever a setting changes, so other parts of the UI can
    #: react without having to watch the file.
    settingsChanged = Signal(object)

    def __init__(
        self,
        store: BandwidthStore | None = None,
        manager: BandwidthManager | None = None,
        provider_names: list[str] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.store = store or BandwidthStore()
        self.manager = manager or BandwidthManager()
        self._settings = self.store.load()
        self._provider_names = list(provider_names or [])

        self.manager.apply_settings(self._settings)
        self._build()
        self._rebuild_providers()

    # -- building ----------------------------------------------------------

    def _build(self) -> None:
        self.intro = QLabel(
            "The global limit is how fast the archive may use the internet "
            "in total. In adaptive mode it follows what the transfers have "
            "actually achieved; in manual mode it is exactly what you set. "
            "A provider that is not busy may lend its share to one that is."
        )
        self.intro.setWordWrap(True)

        # -- the mode and the global limit --------------------------------
        self.mode_box = QComboBox()
        self.mode_box.setObjectName("bandwidth-mode")
        self.mode_box.addItem("Adaptive — follow the measured speed", "adaptive")
        self.mode_box.addItem("Manual — use exactly the limit below", "manual")
        self.mode_box.currentIndexChanged.connect(self._on_mode_changed)

        self.limit_box = QComboBox()
        self.limit_box.setObjectName("bandwidth-global-limit")
        for label, value in RATE_CHOICES:
            self.limit_box.addItem(label, value)
        self.limit_box.currentIndexChanged.connect(self._on_limit_changed)

        self.mode_note = QLabel()
        self.mode_note.setObjectName("bandwidth-mode-note")
        self.mode_note.setWordWrap(True)

        global_group = QGroupBox("Global limit")
        global_form = QFormLayout(global_group)
        global_form.addRow("Mode", self.mode_box)
        global_form.addRow("Limit", self.limit_box)
        global_form.addRow("", self.mode_note)

        # -- the usage -----------------------------------------------------
        self.usage_label = QLabel("No transfers yet.")
        self.usage_label.setObjectName("bandwidth-usage")
        self.usage_label.setWordWrap(True)

        self.reset_button = QPushButton("Forget the measurements")
        self.reset_button.setObjectName("bandwidth-reset")
        self.reset_button.setToolTip(
            "Forget what the transfers have achieved, so the adaptive limit "
            "is worked out from scratch."
        )
        self.reset_button.clicked.connect(self._on_reset)

        usage_group = QGroupBox("What the transfers have been doing")
        usage_layout = QVBoxLayout(usage_group)
        usage_layout.addWidget(self.usage_label)
        usage_layout.addWidget(self.reset_button)

        # -- the per-provider allocations ----------------------------------
        self.provider_table = QTableWidget(0, 4)
        self.provider_table.setObjectName("bandwidth-provider-table")
        self.provider_table.setHorizontalHeaderLabels(
            ["Provider", "Upload share", "Download share", "Concurrent transfers"]
        )
        self.provider_table.verticalHeader().setVisible(False)
        self.provider_table.setEditTriggers(QAbstractItemView.NoEditTriggers)

        provider_group = QGroupBox("Per-provider allocations")
        provider_layout = QVBoxLayout(provider_group)
        provider_layout.addWidget(self.provider_table)

        self.status = QLabel()
        self.status.setObjectName("status")
        self.status.setWordWrap(True)

        outer = QVBoxLayout(self)
        outer.addWidget(self.intro)
        outer.addWidget(global_group)
        outer.addWidget(usage_group)
        outer.addWidget(provider_group, 1)
        outer.addWidget(self.status)
        self.setObjectName("bandwidth-panel")

        self._load_settings_into_widgets()
        self._refresh_usage()

    def _load_settings_into_widgets(self) -> None:
        """Put the saved settings into the widgets."""
        index = self.mode_box.findData(self._settings.mode)
        if index >= 0:
            self.mode_box.setCurrentIndex(index)

        index = self.limit_box.findData(self._settings.global_bytes_per_second)
        if index >= 0:
            self.limit_box.setCurrentIndex(index)
        else:
            # A limit that is not one of the choices (a hand-edited file,
            # say) is added so the user can see what is actually in force.
            self.limit_box.addItem(
                format_rate(self._settings.global_bytes_per_second),
                self._settings.global_bytes_per_second,
            )
            self.limit_box.setCurrentIndex(self.limit_box.count() - 1)

        self._update_mode_note()

    def _update_mode_note(self) -> None:
        """Explain what the chosen mode actually does."""
        if self._settings.is_manual:
            self.mode_note.setText(
                "The limit above is the cap. PAM will not go faster than it, "
                "whatever the connection can do."
            )
        else:
            self.mode_note.setText(
                "PAM measures what the transfers achieve and keeps the total "
                "near that speed. The limit above, if set, is a ceiling it "
                "will not go above."
            )

    # -- the providers ------------------------------------------------------

    def _rebuild_providers(self) -> None:
        """Show one row per provider the user has an allocation for."""
        names = list(self._provider_names)
        for name in self._settings.provider_names():
            if name not in names:
                names.append(name)

        self.provider_table.setRowCount(0)
        for name in names:
            row = self.provider_table.rowCount()
            self.provider_table.insertRow(row)

            name_item = QTableWidgetItem(name)
            name_item.setToolTip(
                "This provider's share of the global budget. Leave it unset "
                "to let the provider use the whole budget, borrowing an "
                "idle provider's share when there is one."
            )
            self.provider_table.setItem(row, 0, name_item)

            allocation = self._settings.provider_allocation(name)

            upload = QComboBox()
            upload.setObjectName(f"bandwidth-upload-{name}")
            _fill_rates(upload, allocation.upload_bytes_per_second)
            upload.currentIndexChanged.connect(
                lambda _i, n=name, box=upload: self._on_allocation_changed(
                    n, "upload_bytes_per_second", box.currentData()
                )
            )
            self.provider_table.setCellWidget(row, 1, upload)

            download = QComboBox()
            download.setObjectName(f"bandwidth-download-{name}")
            _fill_rates(download, allocation.download_bytes_per_second)
            download.currentIndexChanged.connect(
                lambda _i, n=name, box=download: self._on_allocation_changed(
                    n, "download_bytes_per_second", box.currentData()
                )
            )
            self.provider_table.setCellWidget(row, 2, download)

            concurrency = QSpinBox()
            concurrency.setObjectName(f"bandwidth-concurrency-{name}")
            concurrency.setRange(1, 64)
            concurrency.setValue(allocation.max_concurrent_uploads or 1)
            concurrency.setSpecialValueText("unlimited")
            concurrency.valueChanged.connect(
                lambda value, n=name: self._on_concurrency_changed(n, value)
            )
            self.provider_table.setCellWidget(row, 3, concurrency)

    # -- interaction ---------------------------------------------------------

    def _on_mode_changed(self) -> None:
        mode = self.mode_box.currentData()
        self._settings.set_mode(mode)
        self._update_mode_note()
        self._save()

    def _on_limit_changed(self) -> None:
        limit = self.limit_box.currentData()
        self._settings.set_global_limit(limit)
        self._save()

    def _on_allocation_changed(
        self, provider: str, field_name: str, value: int | None
    ) -> None:
        """The user changed one provider's share."""
        allocation = self._settings.provider_allocation(provider)
        setattr(allocation, field_name, value)
        self._settings.set_provider_allocation(provider, allocation)
        self._save()

    def _on_concurrency_changed(self, provider: str, value: int) -> None:
        """The user changed one provider's concurrency limit."""
        allocation = self._settings.provider_allocation(provider)
        allocation.max_concurrent_uploads = value
        allocation.max_concurrent_downloads = value
        self._settings.set_provider_allocation(provider, allocation)
        self._save()

    def _on_reset(self) -> None:
        """Forget the measurements."""
        self.manager.reset_usage()
        self._refresh_usage()
        self.status.setText("The measurements were forgotten.")

    def _save(self) -> None:
        """Write the settings and push them into the manager."""
        self.store.save(self._settings)
        self.manager.apply_settings(self._settings)
        self._refresh_usage()
        self.status.setText(self.manager.summary())
        self.settingsChanged.emit(self._settings)

    def _refresh_usage(self) -> None:
        """Show what the transfers have been doing."""
        usage = self.manager.usage()
        if usage.transfers == 0:
            self.usage_label.setText("No transfers yet.")
        else:
            self.usage_label.setText(
                f"{usage.describe()} "
                f"Measured peak: {format_rate(int(usage.peak_bytes_per_second))}."
            )

    # -- reading -------------------------------------------------------------

    @property
    def settings(self) -> BandwidthSettings:
        """The settings currently shown."""
        return self._settings

    def set_provider_names(self, names: list[str]) -> None:
        """Tell the panel which providers exist."""
        self._provider_names = list(names)
        self._rebuild_providers()


def _fill_rates(box: QComboBox, current: int | None) -> None:
    """Fill a combo box with the rate choices."""
    box.addItem("Unlimited", None)
    for label, value in RATE_CHOICES:
        if value is None:
            continue
        box.addItem(label, value)
    index = box.findData(current)
    box.setCurrentIndex(index if index >= 0 else 0)

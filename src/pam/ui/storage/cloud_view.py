"""The cloud view: the providers PAM knows about, and the inventory.

This is the "what is on the cloud right now?" half of the Storage
section. It shows:

* **The providers** — each rclone remote PAM knows about, its backend
  type, whether it has been verified, how much space it reports, how
  fast it may currently go, and whether it uploads automatically.
* **The inventory** — which media items exist at which provider, which
  is the minimum the specification asks for when automatic upload is
  not available.

Two rules shape what is shown.

**Cloud is optional.** With no providers configured, the view says so
and stays out of the way. Nothing in the local workflow depends on it.

**An unverified provider is shown as unverified, and its copies are not
shown as copies.** The state column reads the database, not the
settings file, so a provider cannot be talked into looking verified by
editing a file. A provider becomes verified only after PAM has proved
it can reach it *and* has confirmed that a copy on it matches the
original.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pam.storage.cloud.provider_registry import CloudProvider, ProviderState
from pam.storage.cloud.service import CloudStorageService, InventoryEntry
from pam.ui.storage.discovery_view import human_size

logger = logging.getLogger(__name__)


class CloudView(QWidget):
    """The cloud providers and the inventory."""

    #: Emitted with the provider name when the user asks to check one.
    verifyRequested = Signal(str)

    #: Emitted with the provider name when the user asks to upload to it.
    uploadRequested = Signal(str)

    #: Emitted with the provider name and the new state when the user
    #: turns automatic upload on or off.
    autoUploadChanged = Signal(str, bool)

    #: Emitted when the user asks to look at the providers again.
    refreshRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._providers: list[CloudProvider] = []
        self._inventory: list[InventoryEntry] = []

        self.provider_table = QTableWidget(0, 7)
        self.provider_table.setObjectName("cloud-provider-table")
        self.provider_table.setHorizontalHeaderLabels(
            ["Provider", "Type", "State", "Size", "Free", "Speed", "Auto upload"]
        )
        self.provider_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.provider_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.provider_table.verticalHeader().setVisible(False)
        self.provider_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        header = self.provider_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for column in range(1, 7):
            header.setSectionResizeMode(column, QHeaderView.ResizeToContents)
        self.provider_table.currentCellChanged.connect(self._update_buttons)

        self.inventory_table = QTableWidget(0, 4)
        self.inventory_table.setObjectName("cloud-inventory-table")
        self.inventory_table.setHorizontalHeaderLabels(
            ["Media", "File", "Providers", "Local spaces"]
        )
        self.inventory_table.verticalHeader().setVisible(False)
        self.inventory_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        inv_header = self.inventory_table.horizontalHeader()
        inv_header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        inv_header.setSectionResizeMode(1, QHeaderView.Stretch)
        inv_header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        inv_header.setSectionResizeMode(3, QHeaderView.ResizeToContents)

        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("cloud-refresh")
        self.refresh_button.clicked.connect(self.refreshRequested.emit)

        self.verify_button = QPushButton("Verify")
        self.verify_button.setObjectName("cloud-verify")
        self.verify_button.setToolTip(
            "Check that this provider can be reached, and that its copies "
            "match the originals. Only a verified provider's copies count "
            "toward the two-copy rule."
        )
        self.verify_button.clicked.connect(self._on_verify)

        self.upload_button = QPushButton("Upload")
        self.upload_button.setObjectName("cloud-upload")
        self.upload_button.setToolTip(
            "Upload the archive to this provider."
        )
        self.upload_button.clicked.connect(self._on_upload)

        self.status = QLabel("No cloud providers configured.")
        self.status.setObjectName("cloud-status")
        self.status.setWordWrap(True)

        buttons = QHBoxLayout()
        buttons.addWidget(self.refresh_button)
        buttons.addWidget(self.verify_button)
        buttons.addWidget(self.upload_button)
        buttons.addStretch(1)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Cloud providers"))
        layout.addWidget(self.provider_table)
        layout.addLayout(buttons)
        layout.addWidget(QLabel("Inventory — where each item exists"))
        layout.addWidget(self.inventory_table, 1)
        layout.addWidget(self.status)
        self.setObjectName("cloud-view")

        self._update_buttons()

    # -- content ---------------------------------------------------------

    def set_providers(
        self,
        providers: list[CloudProvider],
        speeds: dict[str, str] | None = None,
    ) -> None:
        """Show the providers PAM knows about."""
        self._providers = list(providers)
        self._speeds = dict(speeds or {})
        self.provider_table.setRowCount(0)

        for provider in self._providers:
            row = self.provider_table.rowCount()
            self.provider_table.insertRow(row)

            name_item = QTableWidgetItem(provider.name)
            name_item.setToolTip(provider.detail or provider.describe())
            self.provider_table.setItem(row, 0, name_item)

            self.provider_table.setItem(
                row, 1, QTableWidgetItem(provider.backend_type or "unknown")
            )

            state_item = QTableWidgetItem(_state_label(provider.state))
            state_item.setToolTip(provider.describe())
            self.provider_table.setItem(row, 2, state_item)

            size_item = QTableWidgetItem(human_size(provider.total_bytes))
            size_item.setTextAlignment(Qt.AlignRight)
            self.provider_table.setItem(row, 3, size_item)

            free_item = QTableWidgetItem(human_size(provider.free_bytes))
            free_item.setTextAlignment(Qt.AlignRight)
            self.provider_table.setItem(row, 4, free_item)

            self.provider_table.setItem(
                row, 5, QTableWidgetItem(self._speeds.get(provider.name, ""))
            )

            auto_box = QCheckBox()
            auto_box.setObjectName("cloud-auto-upload")
            auto_box.setChecked(provider.auto_upload)
            auto_box.setEnabled(provider.state is not ProviderState.UNREACHABLE)
            auto_box.toggled.connect(
                lambda checked, name=provider.name: self.autoUploadChanged.emit(
                    name, checked
                )
            )
            self.provider_table.setCellWidget(row, 6, auto_box)

        if self._providers:
            self.status.setText(
                f"{len(self._providers)} provider(s) known. "
                "Only a verified provider's copies count toward the two-copy rule."
            )
        else:
            self.status.setText(
                "No cloud providers configured. Cloud storage is optional — "
                "local operation does not need it."
            )
        self._update_buttons()

    def set_inventory(self, entries: list[InventoryEntry]) -> None:
        """Show which media exists where."""
        self._inventory = list(entries)
        self.inventory_table.setRowCount(0)

        for entry in self._inventory:
            row = self.inventory_table.rowCount()
            self.inventory_table.insertRow(row)
            self.inventory_table.setItem(row, 0, QTableWidgetItem(entry.media_id))
            self.inventory_table.setItem(row, 1, QTableWidgetItem(entry.filename))
            self.inventory_table.setItem(
                row, 2, QTableWidgetItem(", ".join(entry.providers))
            )
            self.inventory_table.setItem(
                row, 3, QTableWidgetItem(", ".join(entry.local_spaces))
            )

    def providers(self) -> list[CloudProvider]:
        """The providers currently shown."""
        return list(self._providers)

    def selected_provider(self) -> CloudProvider | None:
        """The provider the user picked, if any."""
        row = self.provider_table.currentRow()
        if 0 <= row < len(self._providers):
            return self._providers[row]
        return None

    def inventory(self) -> list[InventoryEntry]:
        """The inventory currently shown."""
        return list(self._inventory)

    # -- actions ---------------------------------------------------------

    def _on_verify(self) -> None:
        provider = self.selected_provider()
        if provider is not None:
            self.verifyRequested.emit(provider.name)

    def _on_upload(self) -> None:
        provider = self.selected_provider()
        if provider is not None:
            self.uploadRequested.emit(provider.name)

    def _update_buttons(self) -> None:
        enabled = self.selected_provider() is not None
        self.verify_button.setEnabled(enabled)
        self.upload_button.setEnabled(enabled)


def _state_label(state: ProviderState) -> str:
    """A provider's state, as a word the user can read."""
    if state is ProviderState.VERIFIED:
        return "verified"
    if state is ProviderState.CONNECTED:
        return "reachable"
    if state is ProviderState.UNREACHABLE:
        return "unreachable"
    return "not checked"


class CloudPanel(QWidget):
    """The cloud part of the Storage section.

    This is a thin controller: it asks the service for the providers and
    the inventory, shows them, and passes the user's choices back to the
    service. It holds no rules of its own.
    """

    #: Emitted with a sentence describing what happened.
    messageChanged = Signal(str)

    def __init__(self, service: CloudStorageService | None = None, parent=None):
        super().__init__(parent)
        self.service = service
        self.view = CloudView()
        self.view.verifyRequested.connect(self.verify_provider)
        self.view.uploadRequested.connect(self.upload_to_provider)
        self.view.refreshRequested.connect(self.refresh)
        self.view.autoUploadChanged.connect(self.set_auto_upload)

        layout = QVBoxLayout(self)
        layout.addWidget(self.view)
        self.setObjectName("cloud-panel")

    def refresh(self) -> str:
        """Look at the providers and the inventory again."""
        if self.service is None:
            return "Cloud storage is not available."

        providers = self.service.sync_providers()
        speeds = {
            provider.name: self.service.bandwidth_summary(provider.name)
            for provider in providers
        }
        self.view.set_providers(providers, speeds)
        self.view.set_inventory(self.service.inventory())
        return f"{len(providers)} provider(s) known."

    def bandwidth_manager(self):
        """The bandwidth manager the cloud transfers use.

        The settings panel needs this so that a limit the user sets is
        the limit the transfers actually get, rather than a second
        number in a second place.
        """
        return getattr(self.service, "manager", None)

    def provider_names(self) -> list[str]:
        """The providers PAM knows about."""
        if self.service is None:
            return []
        return [provider.name for provider in self.service.providers.list_all()]

    def verify_provider(self, name: str) -> str:
        """Check a provider and its copies."""
        if self.service is None:
            return "Cloud storage is not available."

        self.service.verify_provider(name)
        results = self.service.verify_provider_copies(name)
        self.refresh()
        if not results:
            message = (
                f"{name} was checked. It has no copies yet, so there is "
                "nothing to verify. Its copies will not count until one "
                "has been uploaded and checked."
            )
        else:
            good = sum(1 for status in results.values() if status.value == "verified")
            message = (
                f"{name} was checked: {good} of {len(results)} copy/copies "
                "match the originals."
            )
        self.messageChanged.emit(message)
        return message

    def set_auto_upload(self, name: str, enabled: bool) -> str:
        """Turn automatic upload on or off for a provider."""
        if self.service is None:
            return "Cloud storage is not available."

        self.service.providers.set_auto_upload(name, enabled)
        self.refresh()
        message = (
            f"{name} will {'upload automatically' if enabled else 'not upload automatically'}."
        )
        self.messageChanged.emit(message)
        return message

    def upload_to_provider(self, name: str) -> str:
        """Upload the archive to one provider.

        The provider the user picked is the one that is used. Automatic
        upload is a separate setting, and it is honoured by
        :meth:`CloudStorageService.run_auto_upload`.
        """
        if self.service is None:
            return "Cloud storage is not available."

        from pam.media.repository import MediaService

        media_items = MediaService(self.service.connection).list_all()
        results = self.service.upload_batch(media_items, name)
        self.refresh()
        good = sum(1 for result in results if result.ok)
        message = f"{good} of {len(results)} upload(s) succeeded for {name}."
        self.messageChanged.emit(message)
        return message


def _default_service(connection) -> CloudStorageService:
    """A cloud service using the user's real rclone configuration."""
    return CloudStorageService(connection)

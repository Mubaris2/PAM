"""The Storage section.

This section is where the user says what the archive is made of: which
disks are part of it, which of those are replication targets, and what
copies currently live on each one.

Three rules shape the design.

**Discovery happens on entry, not continuously.** A background scanner
that walks the block devices every few seconds is a scanner that keeps
the disks busy and drains the laptop's battery. Instead the section
scans when the user arrives, and when the user asks for it with the Scan
button. Nothing happens in the background.

**The physical disk is shown, not just the partition.** Two partitions
of one disk are one independent copy, not two. The discovery table
shows the physical device every row belongs to, so the user can see
that before they rely on it.

**Verification is a fact about the bytes, not a flag someone set.** The
Scan button re-hashes the replicas it finds. A replica whose contents
no longer match is isolated, and it stops counting toward the two-copy
rule. A storage space that is not there is marked unavailable, and its
replicas become missing, because a copy that cannot be seen is not
evidence of anything.

Nothing in this section deletes anything, and nothing is ever
formatted. Registering a space means "PAM may keep the archive here".
"""

from __future__ import annotations

import json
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
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pam.db.schema import Database
from pam.integrity.scanner import IntegrityScanner, ScanReport
from pam.replication.models import Replica
from pam.replication.reconciliation import StorageReconciler
from pam.replication.repository import ReplicaRepository
from pam.replication.state_machine import ReplicaState
from pam.storage.cloud.service import CloudStorageService, build_cloud_service
from pam.storage.local import LocalStorageDiscovery, StorageRegistry, ensure_archive_root
from pam.storage.models import DetectedStorage, RegisteredStorage
from pam.ui.storage.cloud_view import CloudPanel
from pam.ui.storage.discovery_view import DiscoveryView, human_size
from pam.ui.storage.replica_view import ReplicaView
from pam.ui.settings.bandwidth_panel import BandwidthPanel
from pam.settings.bandwidth import BandwidthStore

logger = logging.getLogger(__name__)


class StoragePanel(QWidget):
    """The Storage section."""

    #: Emitted with the storage id when a space is registered.
    spaceRegistered = Signal(str)

    #: Emitted with the storage id when a space is skipped.
    spaceSkipped = Signal(str)

    #: Emitted after a scan, with a sentence describing what happened.
    scanFinished = Signal(str)

    #: Emitted when an integrity scan found damaged copies. The first
    #: argument is the number of corrupted replicas and the second the
    #: number of missing ones. A clean scan says nothing.
    corruptionFound = Signal(int, int)

    #: Emitted when storage came back and verified copies were restored.
    #: The first argument is the list of storage ids that returned; the
    #: second is the set of media ids that were eligible *before* the
    #: reconnect, so the Deletion section can work out what became
    #: newly eligible.
    storageReconnected = Signal(list, set)

    def __init__(
        self,
        database: Database | None = None,
        parent=None,
        discovery: LocalStorageDiscovery | None = None,
        registry: StorageRegistry | None = None,
        repository: ReplicaRepository | None = None,
        scanner: IntegrityScanner | None = None,
        reconciler: StorageReconciler | None = None,
        skipped_store: "SkippedStorageStore | None" = None,
        cloud_service: CloudStorageService | None = None,
    ):
        super().__init__(parent)
        self.database = database or _default_database()
        self.db_connection = self.database.connect()

        self.discovery = discovery or LocalStorageDiscovery()
        self.registry = registry or StorageRegistry(self.db_connection)
        self.repository = repository or ReplicaRepository(self.db_connection)
        self.scanner = scanner or IntegrityScanner(self.db_connection)
        self.reconciler = reconciler or StorageReconciler(
            self.db_connection, registry=self.registry
        )
        self.skipped_store = skipped_store or SkippedStorageStore()
        self.cloud_service = cloud_service or build_cloud_service(self.db_connection)

        self._detected: list[DetectedStorage] = []
        self._registered: list[RegisteredStorage] = []
        #: The registered space the user is looking at. It is kept across
        #: refreshes, because a scan must not lose the user's place.
        self._selected_storage_id: str | None = None

        self._build()

    # -- layout ----------------------------------------------------------

    def _build(self) -> None:
        self.discovery_view = DiscoveryView()
        self.discovery_view.setObjectName("storage-discovery")
        self.discovery_view.registerRequested.connect(self.register_space)
        self.discovery_view.skipRequested.connect(self.skip_space)

        self.scan_button = QPushButton("Scan")
        self.scan_button.setObjectName("scan-storage")
        self.scan_button.setToolTip(
            "Look for storage again and re-check the copies it holds."
        )
        self.scan_button.clicked.connect(self.scan)

        self.status = QLabel("Press Scan to look for storage spaces.")
        self.status.setObjectName("storage-status")
        self.status.setWordWrap(True)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.addWidget(QLabel("Detected storage"))
        left_layout.addWidget(self.discovery_view, 1)
        left_layout.addWidget(self.status)

        self.registered_table = QTableWidget(0, 8)
        self.registered_table.setObjectName("registered-storage-table")
        self.registered_table.setHorizontalHeaderLabels(
            ["Space", "Mounted at", "Available", "Selected", "Size", "Free", "Replicas", "Verified"]
        )
        self.registered_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.registered_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.registered_table.verticalHeader().setVisible(False)
        self.registered_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        header = self.registered_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for column in range(1, 8):
            header.setSectionResizeMode(column, QHeaderView.ResizeToContents)
        self.registered_table.currentCellChanged.connect(self._on_registered_row_changed)

        self.replica_view = ReplicaView()
        self.replica_view.setObjectName("storage-replicas")

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.addWidget(QLabel("Registered storage"))
        right_layout.addWidget(self.registered_table)
        right_layout.addWidget(QLabel("Replicas"))
        right_layout.addWidget(self.replica_view, 1)

        splitter = QSplitter()
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)

        top = QHBoxLayout()
        top.addWidget(self.scan_button)
        top.addStretch(1)

        # The local spaces and the cloud providers live on separate tabs,
        # because they are different things: one is a disk attached to
        # this machine, the other is a service reached over the
        # internet. Cloud is optional, and its tab is still there when
        # nothing is configured — a missing tab looks like a missing
        # feature.
        self.tabs = QTabWidget()
        self.tabs.setObjectName("storage-tabs")
        self.tabs.addTab(splitter, "Local storage")

        self.cloud_panel = CloudPanel(self.cloud_service)
        self.cloud_panel.messageChanged.connect(self.status.setText)
        self.tabs.addTab(self.cloud_panel, "Cloud")

        # The bandwidth panel lives here because this is where the cloud
        # transfers are set up: a limit the user sets must be the limit
        # the transfers actually get, so the panel and the cloud tab
        # share one manager.
        self.bandwidth_panel = BandwidthPanel(
            store=BandwidthStore(self._config_dir()),
            manager=self.cloud_panel.bandwidth_manager(),
            provider_names=self.cloud_panel.provider_names(),
        )
        self.bandwidth_panel.settingsChanged.connect(self._on_bandwidth_changed)
        self.tabs.addTab(self.bandwidth_panel, "Bandwidth")

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.tabs, 1)
        self.setObjectName("storage-panel")

    def _on_bandwidth_changed(self, _settings) -> None:
        """The user changed a bandwidth setting.

        The cloud transfers use the same manager, so the new limit
        applies to the next transfer without anything else being
        rebuilt.
        """
        self.status.setText(
            "The bandwidth settings were saved. They apply to the next transfer."
        )

    def _config_dir(self):
        """The directory the settings live in.

        The bandwidth settings have to be written where the cloud
        service reads them from, or the limit the user sets would be a
        different limit from the one the transfers use.
        """
        path = getattr(self.cloud_service, "config_dir", None)
        if path is not None:
            return path
        from pam.config import AppConfig

        return AppConfig.load().config_path.parent

    # -- entering the section --------------------------------------------

    def scan(self) -> str:
        """Look for storage again and re-check what is already registered.

        This is called when the user enters the Storage section and when
        the Scan button is pressed. It is never called on a timer.
        """
        self._detected = self.discovery.discover()
        self._refresh_discovery()
        self._refresh_registered()

        # A space that is registered but no longer there must stop being
        # available: a copy that cannot be seen cannot be counted.
        gone = 0
        back: list[str] = []

        # Which items were eligible *before* the reconnect. The
        # Deletion section needs this to know what the reconnect made
        # newly eligible, and it cannot work it out afterwards: by then
        # the copies are already restored.
        from pam.deletion import EligibilityCalculator

        calculator = EligibilityCalculator(self.db_connection)
        before = {
            result.media_id
            for result in calculator.report().eligible
        }

        for space in self.registry.list_all():
            present = bool(space.mount_path) and Path(space.mount_path or "").exists()
            if not present and space.is_available:
                self.reconciler.disconnect(space.storage_id)
                gone += 1
            elif present and not space.is_available:
                self.reconciler.reconnect(space.storage_id, space.mount_path)
                back.append(space.storage_id)

        # Re-hash the replicas so the states shown are facts about the
        # bytes on disk rather than what was true last week.
        report = self.scanner.scan()
        self._last_report = report
        self._refresh_registered()

        # Damaged copies are worth telling the user about, but a clean
        # scan is not news.
        if report.corrupted or report.missing:
            self.corruptionFound.emit(report.corrupted, report.missing)

        message = (
            f"{len(self._detected)} space(s) detected, "
            f"{len(self.registry.list_all())} registered, "
            f"{report.checked} replica(s) re-checked."
        )
        if gone:
            message += f" {gone} space(s) went away."
        if back:
            message += f" {len(back)} space(s) came back."
            # Tell the rest of the application that a reconnect restored
            # verified copies. The Deletion section turns this into the
            # single Yes/No question for the batch that became newly
            # eligible.
            self.storageReconnected.emit(list(back), before)
        self.status.setText(message)
        self.scanFinished.emit(message)
        return message

    def refresh_cloud(self) -> str:
        """Look at the cloud providers and the inventory again.

        Cloud is optional, so a machine with no rclone and no providers
        simply has nothing to show. That is not an error.
        """
        return self.cloud_panel.refresh()

    def on_enter(self) -> None:
        """Called when the user opens the Storage section.

        The specification asks for discovery to happen here rather than
        continuously in the background, so entering the section is the
        moment to look.
        """
        self.scan()
        self.refresh_cloud()

    # -- discovery -------------------------------------------------------

    def _refresh_discovery(self) -> None:
        """Show the detected spaces, minus the ones the user skipped."""
        skipped = self.skipped_store.skipped()
        visible = [space for space in self._detected if space.storage_id not in skipped]
        self.discovery_view.set_spaces(visible)

    def register_space(self, storage_id: str) -> None:
        """Register a detected space with the archive.

        Registering means the space is part of the archive. It becomes
        *verified* only if it can actually be written to, because an
        unusable space must never be presented as a safe place for the
        archive.
        """
        detected = next(
            (space for space in self._detected if space.storage_id == storage_id),
            None,
        )
        if detected is None:
            return

        registered = self.registry.register(detected)
        writable = (
            bool(registered.mount_path)
            and Path(registered.mount_path or "").exists()
            and _writable(registered.mount_path or "")
        )

        self.registry.set_verified(registered.storage_id, writable)
        self.registry.set_available(registered.storage_id, True)

        if writable:
            ensure_archive_root(registered)

        self.skipped_store.discard(registered.storage_id)
        self._selected_storage_id = registered.storage_id
        self._refresh_discovery()
        self._refresh_registered()

        if writable:
            message = f"{registered.display_name} is registered and writable."
        else:
            message = (
                f"{registered.display_name} is registered, but it cannot be "
                "written to, so it is not verified and its copies will not "
                "count toward the two-copy rule."
            )
        self.status.setText(message)
        self.spaceRegistered.emit(registered.storage_id)

    def skip_space(self, storage_id: str) -> None:
        """Do not register a detected space.

        The decision is remembered, so the space is not offered again
        on the next scan. Skipping never touches the disk.
        """
        self.skipped_store.add(storage_id)
        self.registry.skip(storage_id)
        self._refresh_discovery()
        self.status.setText("That space is skipped. It will not be offered again.")
        self.spaceSkipped.emit(storage_id)

    # -- registered spaces -----------------------------------------------

    def _refresh_registered(self) -> None:
        """Reload the registered spaces and their replica counts."""
        self._registered = self.registry.list_all()
        counts = self.replica_counts()

        self.registered_table.setRowCount(0)
        for space in self._registered:
            row = self.registered_table.rowCount()
            self.registered_table.insertRow(row)

            name_item = QTableWidgetItem(space.display_name)
            name_item.setToolTip(space.storage_id)
            self.registered_table.setItem(row, 0, name_item)

            self.registered_table.setItem(
                row, 1, QTableWidgetItem(space.mount_path or "")
            )
            self.registered_table.setItem(
                row, 2, QTableWidgetItem("yes" if space.is_available else "no")
            )

            selected_box = QCheckBox()
            selected_box.setObjectName("storage-selected")
            selected_box.setChecked(space.is_selected)
            selected_box.toggled.connect(
                lambda checked, storage_id=space.storage_id: self._on_selected(
                    storage_id, checked
                )
            )
            self.registered_table.setCellWidget(row, 3, selected_box)

            size_item = QTableWidgetItem(human_size(space.total_bytes))
            size_item.setTextAlignment(Qt.AlignRight)
            self.registered_table.setItem(row, 4, size_item)

            free_item = QTableWidgetItem(human_size(space.available_bytes))
            free_item.setTextAlignment(Qt.AlignRight)
            self.registered_table.setItem(row, 5, free_item)

            replica_count = counts.get(space.storage_id, {})
            count_item = QTableWidgetItem(
                f"{replica_count.get('total', 0)} "
                f"({replica_count.get('verified', 0)} verified)"
            )
            self.registered_table.setItem(row, 6, count_item)

            self.registered_table.setItem(
                row, 7, QTableWidgetItem("yes" if space.is_verified else "no")
            )

        # The table is rebuilt, so the selection is put back where it was.
        if self._selected_storage_id is not None:
            for row, space in enumerate(self._registered):
                if space.storage_id == self._selected_storage_id:
                    self.registered_table.selectRow(row)
                    break

        self._show_replicas_for_current_row()

    def _on_selected(self, storage_id: str, selected: bool) -> None:
        """The user changed a space's replication-target state."""
        self.registry.set_selected(storage_id, selected)
        self.status.setText(
            f"{storage_id} is {'a' if selected else 'not a'} replication target."
        )

    def replica_counts(self) -> dict[str, dict[str, int]]:
        """How many replicas each registered space holds, and how many verify."""
        counts: dict[str, dict[str, int]] = {}
        for replica in self.repository.list_all():
            entry = counts.setdefault(replica.storage_id, {"total": 0, "verified": 0})
            entry["total"] += 1
            if replica.state is ReplicaState.VERIFIED:
                entry["verified"] += 1
        return counts

    def selected_storage_id(self) -> str | None:
        """The registered space the user is looking at."""
        if self._selected_storage_id is not None:
            return self._selected_storage_id
        row = self.registered_table.currentRow()
        if 0 <= row < len(self._registered):
            return self._registered[row].storage_id
        return None

    def _on_registered_row_changed(self, row: int, _column: int, _prow: int, _pcolumn: int) -> None:
        """The user picked a registered space."""
        if 0 <= row < len(self._registered):
            self._selected_storage_id = self._registered[row].storage_id
        self._show_replicas_for_current_row()

    def _show_replicas_for_current_row(self) -> None:
        """Fill the replica view with the selected space's copies."""
        storage_id = self.selected_storage_id()
        if storage_id is None:
            self.replica_view.set_replicas([])
            return
        space = self.registry.get(storage_id)
        name = space.display_name if space else storage_id
        self.replica_view.set_replicas(self.replicas_for(storage_id), name)

    def replicas_for(self, storage_id: str) -> list[Replica]:
        """The replicas on one storage space."""
        return [
            replica
            for replica in self.repository.list_all()
            if replica.storage_id == storage_id
        ]

    # -- reporting -------------------------------------------------------

    def registered_spaces(self) -> list[RegisteredStorage]:
        """The registered spaces currently shown."""
        return list(self._registered)

    def detected_spaces(self) -> list[DetectedStorage]:
        """The detected spaces found by the last scan."""
        return list(self._detected)

    def last_report(self) -> ScanReport | None:
        """The last integrity report."""
        return getattr(self, "_last_report", None)


class SkippedStorageStore:
    """Remembers the storage spaces the user chose to avoid.

    The file lives in the config directory, so the decision survives a
    restart: a drive the user deliberately ignored does not reappear in
    the list every time the section is opened.
    """

    def __init__(self, path: Path | str | None = None):
        if path is None:
            from pam.config import AppConfig

            path = AppConfig.load().config_path.parent / "skipped_storage.json"
        self.path = Path(path)
        self._skipped: set[str] = set()
        self._loaded = False

    def _load(self) -> set[str]:
        if self._loaded:
            return self._skipped
        self._loaded = True
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self._skipped = set()
            return self._skipped
        if isinstance(data, dict):
            raw = data.get("skipped", [])
        elif isinstance(data, list):
            raw = data
        else:
            raw = []
        self._skipped = {str(item) for item in raw if str(item)}
        return self._skipped

    def skipped(self) -> set[str]:
        """The storage ids the user skipped."""
        return set(self._load())

    def add(self, storage_id: str) -> None:
        """Remember that a space was skipped."""
        skipped = self._load()
        skipped.add(storage_id)
        self._save(skipped)

    def discard(self, storage_id: str) -> None:
        """Forget a skip, because the space has been registered."""
        skipped = self._load()
        if storage_id in skipped:
            skipped.discard(storage_id)
            self._save(skipped)

    def _save(self, skipped: set[str]) -> None:
        self._skipped = set(skipped)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps({"skipped": sorted(skipped)}, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning("Could not save the skipped storage list: %s", exc)


def _writable(path: str) -> bool:
    """True when the current user can write to the path."""
    import os

    return os.access(path, os.W_OK)


def _default_database() -> Database:
    from pam.config import AppConfig

    database = Database(AppConfig.load().database_path)
    database.connect()
    database.migrate()
    return database

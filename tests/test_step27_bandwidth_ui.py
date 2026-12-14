"""Step 27: the bandwidth settings UI, and the cap reaching the transfers."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pam.db.schema import Database  # noqa: E402
from pam.ingestion.imaging import CommandResult  # noqa: E402
from pam.jobs.bandwidth import BandwidthManager, BudgetMode  # noqa: E402
from pam.media.models import LogicalMedia  # noqa: E402
from pam.settings.bandwidth import (  # noqa: E402
    BandwidthMode as SettingsMode,
    BandwidthSettings,
    BandwidthStore,
    ProviderAllocation,
)
from pam.storage.cloud.provider_registry import CloudProvider, ProviderRegistry  # noqa: E402
from pam.storage.cloud.rclone_adapter import RcloneAdapter  # noqa: E402
from pam.storage.cloud.service import (  # noqa: E402
    CloudStorageService,
    build_cloud_service,
)
from pam.ui.settings.bandwidth_panel import BandwidthPanel  # noqa: E402
from pam.ui.storage.panel import StoragePanel  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def app():
    existing = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "pam.db")
    database.connect()
    database.migrate()
    yield database
    database.close()


@pytest.fixture()
def config_dir(tmp_path):
    return tmp_path / "config"


class FakeRunner:
    """A command runner that answers from a script instead of rclone."""

    def __init__(self, responses=None, default=None, delay=0.0):
        self.responses = responses or {}
        self.default = default or CommandResult(returncode=0, stdout="")
        self.delay = delay
        self.commands: list[list[str]] = []

    def _answer(self, command: list[str]) -> CommandResult:
        self.commands.append(command)
        for pattern, result in self.responses.items():
            if pattern in command:
                return result
        return self.default

    def run(self, command: list[str], timeout: int | None = None) -> CommandResult:
        if self.delay:
            import time

            time.sleep(self.delay)
        return self._answer(command)

    def run_streaming(self, command, timeout=None, on_line=None):
        return self._answer(command)


def make_media(db, tmp_path, content: bytes = b"bandwidth bytes") -> LogicalMedia:
    """A logical media item with a real file behind it."""
    from pam.media.repository import MediaService

    path = tmp_path / "photo.jpg"
    path.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    media, _ = MediaService(db.connect()).register_file(path, digest)
    return media


# -- the panel ---------------------------------------------------------------


def test_the_panel_shows_the_saved_settings(tmp_path):
    store = BandwidthStore(tmp_path)
    settings = BandwidthSettings()
    settings.set_mode(SettingsMode.MANUAL)
    settings.set_global_limit(2 * 1024**2)
    store.save(settings)

    panel = BandwidthPanel(store=store)

    assert panel.mode_box.currentData() == "manual"
    assert panel.limit_box.currentData() == 2 * 1024**2


def test_the_mode_is_saved_when_it_is_changed(tmp_path):
    store = BandwidthStore(tmp_path)
    panel = BandwidthPanel(store=store)

    panel.mode_box.setCurrentIndex(panel.mode_box.findData("manual"))

    assert BandwidthStore(tmp_path).load().mode == "manual"


def test_the_limit_is_saved_when_it_is_changed(tmp_path):
    store = BandwidthStore(tmp_path)
    panel = BandwidthPanel(store=store)

    panel.limit_box.setCurrentIndex(panel.limit_box.findData(5 * 1024**2))

    assert BandwidthStore(tmp_path).load().global_bytes_per_second == 5 * 1024**2


def test_a_provider_allocation_is_saved_when_it_is_changed(tmp_path):
    store = BandwidthStore(tmp_path)
    panel = BandwidthPanel(store=store, provider_names=["gdrive"])

    box = panel.provider_table.cellWidget(0, 1)
    box.setCurrentIndex(box.findData(1024**2))

    allocation = BandwidthStore(tmp_path).load().provider_allocation("gdrive")
    assert allocation.upload_bytes_per_second == 1024**2


def test_the_manager_is_told_about_the_change(tmp_path):
    """The limit the user sets must be the limit the transfers get."""
    store = BandwidthStore(tmp_path)
    manager = BandwidthManager()
    panel = BandwidthPanel(store=store, manager=manager)

    panel.mode_box.setCurrentIndex(panel.mode_box.findData("manual"))
    panel.limit_box.setCurrentIndex(panel.limit_box.findData(2 * 1024**2))

    assert manager.mode is BudgetMode.MANUAL
    assert manager.effective_global_limit() == 2 * 1024**2


def test_the_usage_is_shown(tmp_path):
    manager = BandwidthManager()
    manager.record("gdrive", 1024**2, 1.0)

    panel = BandwidthPanel(store=BandwidthStore(tmp_path), manager=manager)

    assert "1 transfer(s)" in panel.usage_label.text()


def test_the_measurements_can_be_forgotten(tmp_path):
    manager = BandwidthManager()
    manager.record("gdrive", 1024**2, 1.0)

    panel = BandwidthPanel(store=BandwidthStore(tmp_path), manager=manager)
    panel.reset_button.click()

    assert manager.usage().transfers == 0


def test_the_provider_names_can_be_set_afterwards(tmp_path):
    panel = BandwidthPanel(store=BandwidthStore(tmp_path))
    panel.set_provider_names(["gdrive", "dropbox"])
    assert panel.provider_table.rowCount() == 2


# -- the cap reaching the transfers ------------------------------------------


def test_the_upload_command_carries_the_global_cap(db, tmp_path, config_dir):
    """The done-when check: the cap reaches the transfer."""
    settings = BandwidthSettings()
    settings.set_mode(SettingsMode.MANUAL)
    settings.set_global_limit(2 * 1024**2)
    store = BandwidthStore(config_dir)
    store.save(settings)

    runner = FakeRunner({"listremotes": CommandResult(returncode=0, stdout="gdrive:\n")})
    adapter = RcloneAdapter(runner=runner)
    adapter.is_available = lambda: True  # type: ignore[method-assign]

    service = build_cloud_service(db.connect(), config_dir, adapter=adapter)
    service.adapter.list_files = lambda remote, path="": []  # type: ignore[method-assign]

    source = tmp_path / "photo.jpg"
    source.write_bytes(b"data")
    service.adapter.upload(source, "gdrive", "PAM/Media", provider="gdrive")

    command = runner.commands[-1]
    assert "--bwlimit" in command
    # 2 MB/s, written in rclone's KiB/s form.
    assert command[command.index("--bwlimit") + 1] == "2048K"


def test_the_transfer_is_measured(db, tmp_path, config_dir):
    """The adaptive cap needs to know what the transfers achieved."""
    manager = BandwidthManager()
    adapter = RcloneAdapter(runner=FakeRunner())
    adapter.is_available = lambda: True  # type: ignore[method-assign]

    service = CloudStorageService(db.connect(), adapter=adapter, manager=manager)
    service.adapter.list_files = lambda remote, path="": []  # type: ignore[method-assign]

    source = tmp_path / "photo.jpg"
    source.write_bytes(b"x" * 2048)
    service.adapter.upload(source, "gdrive", "PAM/Media", provider="gdrive")

    usage = manager.usage("gdrive")
    assert usage.transfers == 1
    assert usage.total_bytes == 2048


def test_the_measured_speed_becomes_the_adaptive_cap(db, tmp_path, config_dir):
    """A transfer that achieved a rate sets the cap for the next one."""
    manager = BandwidthManager(minimum_bytes_per_second=1024)
    adapter = RcloneAdapter(runner=FakeRunner())
    adapter.is_available = lambda: True  # type: ignore[method-assign]

    service = CloudStorageService(db.connect(), adapter=adapter, manager=manager)
    service.adapter.list_files = lambda remote, path="": []  # type: ignore[method-assign]

    source = tmp_path / "photo.jpg"
    source.write_bytes(b"x" * 4096)
    service.adapter.upload(source, "gdrive", "PAM/Media", provider="gdrive")

    # The cap is now based on what the transfer measured.
    assert manager.effective_global_limit() == int(manager.measured_bytes_per_second())


def test_two_uploads_never_exceed_the_cap(db, tmp_path, config_dir):
    """The done-when check: multiple cloud uploads respect the cap."""
    settings = BandwidthSettings()
    settings.set_mode(SettingsMode.MANUAL)
    settings.set_global_limit(2 * 1024**2)
    store = BandwidthStore(config_dir)
    store.save(settings)

    runner = FakeRunner({"listremotes": CommandResult(returncode=0, stdout="gdrive:\n")})
    adapter = RcloneAdapter(runner=runner)
    adapter.is_available = lambda: True  # type: ignore[method-assign]

    service = build_cloud_service(db.connect(), config_dir, adapter=adapter)
    service.adapter.list_files = lambda remote, path="": []  # type: ignore[method-assign]

    source = tmp_path / "photo.jpg"
    source.write_bytes(b"data")

    # Both providers are busy at once.
    service.budget.mark_active("gdrive")
    service.budget.mark_active("dropbox")

    for provider in ("gdrive", "dropbox"):
        service.adapter.upload(source, provider, "PAM/Media", provider=provider)

    limits = [
        service.manager.provider_limit(name) for name in ("gdrive", "dropbox")
    ]
    assert sum(limits) <= 2 * 1024**2


# -- the storage panel -------------------------------------------------------


def test_the_storage_panel_has_a_bandwidth_tab(db, tmp_path):
    panel = StoragePanel(database=db)
    titles = [panel.tabs.tabText(i) for i in range(panel.tabs.count())]
    assert "Bandwidth" in titles


def test_the_bandwidth_tab_shares_the_manager_with_the_cloud(db, tmp_path, config_dir):
    """One manager, so a limit set in one place is the limit used."""
    settings = BandwidthSettings()
    settings.set_mode(SettingsMode.MANUAL)
    settings.set_global_limit(2 * 1024**2)
    BandwidthStore(config_dir).save(settings)

    adapter = RcloneAdapter(runner=FakeRunner())
    adapter.is_available = lambda: True  # type: ignore[method-assign]
    service = build_cloud_service(db.connect(), config_dir, adapter=adapter)

    panel = StoragePanel(database=db, cloud_service=service)

    assert panel.bandwidth_panel.manager is service.manager
    assert panel.bandwidth_panel.manager.effective_global_limit() == 2 * 1024**2

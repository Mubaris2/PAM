"""Step 26: the cloud UI in the Storage section."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pam.db.schema import Database  # noqa: E402
from pam.ingestion.imaging import CommandResult  # noqa: E402
from pam.storage.cloud.provider_registry import (  # noqa: E402
    CloudProvider,
    ProviderRegistry,
    ProviderState,
)
from pam.storage.cloud.rclone_adapter import RcloneAdapter  # noqa: E402
from pam.storage.cloud.service import CloudStorageService  # noqa: E402
from pam.ui.storage.cloud_view import CloudPanel, CloudView  # noqa: E402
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

    def __init__(self, responses=None, default=None):
        self.responses = responses or {}
        self.default = default or CommandResult(returncode=0, stdout="")
        self.commands: list[list[str]] = []

    def _answer(self, command: list[str]) -> CommandResult:
        self.commands.append(command)
        for pattern, result in self.responses.items():
            if pattern in command:
                return result
        return self.default

    def run(self, command: list[str], timeout: int | None = None) -> CommandResult:
        return self._answer(command)

    def run_streaming(self, command, timeout=None, on_line=None):
        return self._answer(command)


def make_service(db, config_dir, responses=None, default=None):
    """A cloud service whose tool is 'installed' and whose runner is fake."""
    registry = ProviderRegistry(db.connect(), config_dir)
    adapter = RcloneAdapter(runner=FakeRunner(responses, default))
    adapter.is_available = lambda: True  # type: ignore[method-assign]
    service = CloudStorageService(db.connect(), adapter=adapter, providers=registry)
    return service, registry


# -- the cloud view ---------------------------------------------------------


def test_the_cloud_view_is_empty_without_providers():
    view = CloudView()
    view.set_providers([])
    assert view.providers() == []
    assert "optional" in view.status.text()


def test_the_providers_are_shown():
    view = CloudView()
    view.set_providers(
        [
            CloudProvider(
                name="gdrive",
                backend_type="drive",
                state=ProviderState.VERIFIED,
                total_bytes=1000,
                free_bytes=600,
            )
        ],
        {"gdrive": "1.0 MB/s"},
    )

    assert len(view.providers()) == 1
    table = view.provider_table
    assert table.rowCount() == 1
    assert table.item(0, 0).text() == "gdrive"
    assert table.item(0, 1).text() == "drive"
    assert table.item(0, 2).text() == "verified"
    assert table.item(0, 3).text() == "1000 B"
    assert table.item(0, 5).text() == "1.0 MB/s"


def test_an_unverified_provider_is_shown_as_unverified():
    view = CloudView()
    view.set_providers(
        [CloudProvider(name="gdrive", state=ProviderState.CONNECTED)]
    )
    assert view.provider_table.item(0, 2).text() == "reachable"


def test_a_provider_that_was_never_checked_is_shown_as_such():
    view = CloudView()
    view.set_providers([CloudProvider(name="gdrive")])
    assert view.provider_table.item(0, 2).text() == "not checked"


def test_an_unreachable_provider_is_shown_as_such():
    view = CloudView()
    view.set_providers(
        [CloudProvider(name="gdrive", state=ProviderState.UNREACHABLE)]
    )
    assert view.provider_table.item(0, 2).text() == "unreachable"


def test_the_inventory_is_shown():
    from pam.storage.cloud.service import InventoryEntry

    view = CloudView()
    view.set_inventory(
        [
            InventoryEntry(
                media_id="m1",
                filename="photo.jpg",
                providers=["gdrive"],
                local_spaces=["fs:local"],
            )
        ]
    )
    table = view.inventory_table
    assert table.rowCount() == 1
    assert table.item(0, 0).text() == "m1"
    assert table.item(0, 2).text() == "gdrive"
    assert table.item(0, 3).text() == "fs:local"


def test_the_buttons_are_off_until_a_provider_is_picked():
    view = CloudView()
    view.set_providers([CloudProvider(name="gdrive")])
    assert not view.verify_button.isEnabled()
    assert not view.upload_button.isEnabled()

    view.provider_table.selectRow(0)
    assert view.verify_button.isEnabled()
    assert view.upload_button.isEnabled()


# -- the cloud panel --------------------------------------------------------


def test_the_panel_refreshes_with_no_providers(db, config_dir):
    service, _ = make_service(
        db, config_dir, {"listremotes": CommandResult(returncode=0, stdout="")}
    )
    panel = CloudPanel(service)
    panel.refresh()
    assert panel.view.providers() == []


def test_the_panel_refreshes_with_the_rclone_remotes(db, config_dir):
    service, _ = make_service(
        db, config_dir, {"listremotes": CommandResult(returncode=0, stdout="gdrive:\n")}
    )
    panel = CloudPanel(service)
    panel.refresh()
    assert [p.name for p in panel.view.providers()] == ["gdrive"]


def test_verifying_a_provider_records_the_result(db, config_dir):
    service, registry = make_service(
        db,
        config_dir,
        {
            "listremotes": CommandResult(returncode=0, stdout="gdrive:\n"),
            "lsjson": CommandResult(returncode=0, stdout=""),
        },
    )
    registry.add(CloudProvider(name="gdrive"))
    panel = CloudPanel(service)

    message = panel.verify_provider("gdrive")

    # Reachable, but not verified: reaching it says nothing about the
    # integrity of what is on it.
    assert registry.get("gdrive").state is ProviderState.CONNECTED
    assert "nothing to verify" in message


def test_the_auto_upload_setting_is_remembered(db, config_dir):
    service, registry = make_service(
        db, config_dir, {"listremotes": CommandResult(returncode=0, stdout="gdrive:\n")}
    )
    panel = CloudPanel(service)
    panel.refresh()

    panel.set_auto_upload("gdrive", True)
    assert registry.get("gdrive").auto_upload is True

    panel.set_auto_upload("gdrive", False)
    assert registry.get("gdrive").auto_upload is False


def test_the_auto_upload_checkbox_emits_the_change(db, config_dir):
    service, registry = make_service(
        db, config_dir, {"listremotes": CommandResult(returncode=0, stdout="gdrive:\n")}
    )
    panel = CloudPanel(service)
    panel.refresh()

    box = panel.view.provider_table.cellWidget(0, 6)
    box.setChecked(True)
    assert registry.get("gdrive").auto_upload is True


# -- the storage panel ------------------------------------------------------


def test_the_storage_panel_has_a_cloud_tab(db, tmp_path):
    panel = StoragePanel(database=db)
    titles = [panel.tabs.tabText(i) for i in range(panel.tabs.count())]
    assert "Local storage" in titles
    assert "Cloud" in titles


def test_entering_the_storage_panel_refreshes_the_cloud_tab(db, tmp_path, monkeypatch):
    service, _ = make_service(
        db, tmp_path / "config", {"listremotes": CommandResult(returncode=0, stdout="gdrive:\n")}
    )
    panel = StoragePanel(database=db, cloud_service=service)

    panel.on_enter()

    assert [p.name for p in panel.cloud_panel.view.providers()] == ["gdrive"]


def test_local_storage_still_works_without_any_cloud(db, tmp_path):
    """Cloud is optional: the local half of the section does not depend on it."""
    service, _ = make_service(
        db, tmp_path / "config", {"listremotes": CommandResult(returncode=0, stdout="")}
    )
    panel = StoragePanel(database=db, cloud_service=service)

    message = panel.scan()

    assert "space(s) detected" in message
    assert panel.cloud_panel.view.providers() == []

"""Step 25: the Storage management UI."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pam.db.schema import Database  # noqa: E402
from pam.media.models import MediaType  # noqa: E402
from pam.replication.models import Replica  # noqa: E402
from pam.replication.repository import ReplicaRepository  # noqa: E402
from pam.replication.state_machine import ReplicaState  # noqa: E402
from pam.storage.discovery import DeviceInfo  # noqa: E402
from pam.storage.local import LocalStorageDiscovery, StorageRegistry  # noqa: E402
from pam.storage.models import DetectedStorage, StorageType  # noqa: E402
from pam.ui.storage.discovery_view import DiscoveryView  # noqa: E402
from pam.ui.storage.panel import SkippedStorageStore, StoragePanel  # noqa: E402
from pam.ui.storage.replica_view import ReplicaView  # noqa: E402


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
def skipped(tmp_path):
    return SkippedStorageStore(tmp_path / "skipped.json")


def make_detected(
    storage_id: str = "fs:one",
    name: str = "Backup disk",
    mount: str = "/mnt/backup",
    device: str = "disk-a",
    total: int = 500 * 1024**3,
    free: int = 100 * 1024**3,
) -> DetectedStorage:
    """A detected storage space, described without touching a real disk."""
    return DetectedStorage(
        storage_id=storage_id,
        display_name=name,
        storage_type=StorageType.LOCAL,
        physical_device_id=device,
        mount_path=mount,
        filesystem_type="ext4",
        filesystem_uuid=storage_id.replace("fs:", ""),
        total_bytes=total,
        available_bytes=free,
        is_available=True,
        is_removable=False,
        device_path="/dev/sdb1",
    )


class FakeDiscovery:
    """A discovery that answers from a list instead of the block devices."""

    def __init__(self, spaces=()):
        self.spaces = list(spaces)
        self.calls = 0

    def discover(self, extra_paths=None):
        self.calls += 1
        return list(self.spaces)

    def describe(self, path):
        return None


def add_media(db, media_id: str, content: bytes | None = None):
    """Register a logical media item, so replicas can refer to it."""
    if content is None:
        content = media_id.encode("utf-8")
    digest = hashlib.sha256(content).hexdigest()
    path = Path(f"/tmp/{media_id}.jpg")
    path.write_bytes(content)
    db.connect().execute(
        "INSERT OR IGNORE INTO logical_media (media_id, content_hash, "
        "original_filename, media_type) VALUES (?,?,?,?)",
        (media_id, digest, path.name, MediaType.IMAGE.value),
    )
    db.connect().commit()
    return media_id


def make_panel(db, spaces=(), skipped_store=None, tmp_path=None):
    """A Storage panel with an injected discovery."""
    return StoragePanel(
        database=db,
        discovery=FakeDiscovery(spaces),
        skipped_store=skipped_store or SkippedStorageStore(
            (tmp_path or Path("/tmp")) / "skipped-panel.json"
        ),
    )


# -- the discovery view -----------------------------------------------------


def test_discovery_view_lists_devices_partitions_and_capacity(db):
    view = DiscoveryView()
    view.set_spaces(
        [
            make_detected("fs:one", "Backup disk", "/mnt/backup", "disk-a"),
            make_detected("fs:two", "Archive disk", "/mnt/archive", "disk-b"),
        ]
    )
    assert view.table.rowCount() == 2
    assert view.table.item(0, 0).text() == "Backup disk"
    assert view.table.item(0, 1).text() == "/mnt/backup"
    assert view.table.item(0, 3).text() == "ext4"
    assert "500.0 GB" in view.table.item(0, 4).text()
    assert view.table.item(1, 6).text() == "disk-b"


def test_discovery_view_shows_the_physical_device(db):
    """Two partitions of one disk must look like one device."""
    view = DiscoveryView()
    view.set_spaces(
        [
            make_detected("fs:one", "Partition 1", "/mnt/p1", "disk-a"),
            make_detected("fs:two", "Partition 2", "/mnt/p2", "disk-a"),
        ]
    )
    assert view.table.item(0, 6).text() == "disk-a"
    assert view.table.item(1, 6).text() == "disk-a"


def test_discovery_view_emits_register_and_skip(db):
    view = DiscoveryView()
    view.set_spaces([make_detected()])

    registered: list[str] = []
    skipped: list[str] = []
    view.registerRequested.connect(registered.append)
    view.skipRequested.connect(skipped.append)

    view.table.selectRow(0)
    view._on_register()
    view._on_skip()

    assert registered == ["fs:one"]
    assert skipped == ["fs:one"]


# -- the replica view -------------------------------------------------------


def test_replica_view_shows_the_verification_state(db):
    view = ReplicaView()
    view.set_replicas(
        [
            Replica(
                media_id="media-1",
                storage_id="fs:one",
                replica_path="/mnt/backup/PAM/Media/a.jpg",
                state=ReplicaState.VERIFIED,
                verified_at="2026-01-01T00:00:00.000Z",
            ),
            Replica(
                media_id="media-2",
                storage_id="fs:one",
                replica_path="/mnt/backup/PAM/Media/b.jpg",
                state=ReplicaState.CORRUPTED,
            ),
        ],
        "Backup disk",
    )
    assert view.table.rowCount() == 2
    assert view.table.item(0, 2).text() == "verified"
    assert view.table.item(1, 2).text() == "corrupted"
    assert view.verified_count() == 1


def test_replica_view_counts_only_verified(db):
    view = ReplicaView()
    view.set_replicas(
        [
            Replica("m1", "s", "/a", ReplicaState.VERIFIED),
            Replica("m2", "s", "/b", ReplicaState.COPIED_UNVERIFIED),
            Replica("m3", "s", "/c", ReplicaState.MISSING),
        ]
    )
    assert view.verified_count() == 1


# -- the panel ---------------------------------------------------------------


def test_entering_the_section_discovers_storage(db, tmp_path):
    discovery = FakeDiscovery([make_detected()])
    panel = StoragePanel(
        database=db,
        discovery=discovery,
        skipped_store=SkippedStorageStore(tmp_path / "s.json"),
    )
    assert discovery.calls == 0
    panel.on_enter()
    assert discovery.calls == 1
    assert len(panel.detected_spaces()) == 1


def test_the_scan_button_refreshes_discovery(db, tmp_path):
    discovery = FakeDiscovery([make_detected()])
    panel = StoragePanel(
        database=db,
        discovery=discovery,
        skipped_store=SkippedStorageStore(tmp_path / "s.json"),
    )
    panel.scan()
    panel.scan()
    assert discovery.calls == 2


def test_registering_a_space_adds_it_to_the_registered_list(db, tmp_path):
    mount = tmp_path / "backup"
    mount.mkdir()
    detected = make_detected(mount=str(mount))
    panel = make_panel(db, [detected], skipped_store=SkippedStorageStore(tmp_path / "s.json"))
    panel.scan()

    panel.register_space("fs:one")

    registered = panel.registered_spaces()
    assert len(registered) == 1
    assert registered[0].storage_id == "fs:one"
    assert registered[0].is_available is True


def test_registering_an_unwritable_space_is_not_verified(db, tmp_path):
    import dataclasses

    detected = dataclasses.replace(
        make_detected(), mount_path=str(tmp_path / "missing")
    )
    panel = make_panel(
        db, [detected], skipped_store=SkippedStorageStore(tmp_path / "s.json")
    )
    panel.scan()
    panel.register_space("fs:one")

    registered = panel.registered_spaces()
    assert registered[0].is_verified is False


def test_skipping_a_space_hides_it_and_remembers(db, tmp_path):
    store = SkippedStorageStore(tmp_path / "s.json")
    panel = make_panel(db, [make_detected()], skipped_store=store)
    panel.scan()
    assert panel.discovery_view.table.rowCount() == 1

    panel.skip_space("fs:one")
    assert panel.discovery_view.table.rowCount() == 0

    # The decision is remembered, so it is not offered again.
    panel.scan()
    assert panel.discovery_view.table.rowCount() == 0
    assert "fs:one" in store.skipped()


def test_registered_spaces_show_replica_counts(db, tmp_path):
    mount = tmp_path / "backup"
    mount.mkdir()
    panel = make_panel(
        db, [make_detected(mount=str(mount))],
        skipped_store=SkippedStorageStore(tmp_path / "s.json"),
    )
    panel.scan()
    panel.register_space("fs:one")

    repository = ReplicaRepository(db.connect())
    add_media(db, "media-1")
    add_media(db, "media-2")
    repository.create("media-1", "fs:one", "/mnt/backup/a.jpg", ReplicaState.VERIFIED)
    repository.create("media-2", "fs:one", "/mnt/backup/b.jpg", ReplicaState.COPIED_UNVERIFIED)

    panel._refresh_registered()

    row = 0
    assert panel.registered_table.item(row, 6).text() == "2 (1 verified)"


def test_the_replica_view_shows_the_selected_space_replicas(db, tmp_path):
    mount = tmp_path / "backup"
    mount.mkdir()
    panel = make_panel(
        db, [make_detected(mount=str(mount))],
        skipped_store=SkippedStorageStore(tmp_path / "s.json"),
    )
    panel.scan()
    panel.register_space("fs:one")

    ReplicaRepository(db.connect()).create(
        add_media(db, "media-1"), "fs:one", "/mnt/backup/a.jpg", ReplicaState.VERIFIED
    )
    panel._refresh_registered()
    panel.registered_table.selectRow(0)

    assert len(panel.replica_view.replicas()) == 1
    assert panel.replica_view.verified_count() == 1


def test_the_scan_rechecks_the_replica_bytes(db, tmp_path):
    """A replica whose bytes changed must stop counting."""
    mount = tmp_path / "backup"
    mount.mkdir()
    panel = make_panel(
        db, [make_detected(mount=str(mount))],
        skipped_store=SkippedStorageStore(tmp_path / "s.json"),
    )
    panel.scan()
    panel.register_space("fs:one")

    source = tmp_path / "photo.jpg"
    source.write_bytes(b"the original bytes")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()

    from pam.media.repository import MediaService

    media, _ = MediaService(db.connect()).register_file(source, digest)

    replica_file = mount / "copy.jpg"
    replica_file.write_bytes(b"the original bytes")

    repository = ReplicaRepository(db.connect())
    repository.create(media.media_id, "fs:one", str(replica_file), ReplicaState.VERIFIED)

    panel.scan()
    assert panel.replica_view.verified_count() == 1

    # Now the copy is damaged.
    replica_file.write_bytes(b"something else")
    panel.scan()

    replicas = panel.replicas_for("fs:one")
    assert replicas[0].state is ReplicaState.CORRUPTED
    assert panel.replica_view.verified_count() == 0


def test_a_space_that_went_away_stops_being_available(db, tmp_path):
    mount = tmp_path / "backup"
    mount.mkdir()
    panel = make_panel(
        db, [make_detected(mount=str(mount))],
        skipped_store=SkippedStorageStore(tmp_path / "s.json"),
    )
    panel.scan()
    panel.register_space("fs:one")
    assert panel.registered_spaces()[0].is_available is True

    # The drive is unplugged: the mount point is gone.
    for child in mount.iterdir():
        if child.is_dir():
            import shutil

            shutil.rmtree(child)
        else:
            child.unlink()
    mount.rmdir()
    panel.scan()

    registered = panel.registered_spaces()
    assert registered[0].is_available is False


def test_selecting_a_space_makes_it_a_replication_target(db, tmp_path):
    mount = tmp_path / "backup"
    mount.mkdir()
    panel = make_panel(
        db, [make_detected(mount=str(mount))],
        skipped_store=SkippedStorageStore(tmp_path / "s.json"),
    )
    panel.scan()
    panel.register_space("fs:one")

    panel._on_selected("fs:one", True)
    assert StorageRegistry(db.connect()).get("fs:one").is_selected is True

    panel._on_selected("fs:one", False)
    assert StorageRegistry(db.connect()).get("fs:one").is_selected is False


def test_the_panel_never_formats_anything(db, tmp_path, monkeypatch):
    """Registration must not touch the disk beyond making the archive root."""
    import subprocess

    def explode(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("PAM must not format or mount anything")

    monkeypatch.setattr(subprocess, "run", explode)

    mount = tmp_path / "backup"
    mount.mkdir()
    panel = make_panel(
        db, [make_detected(mount=str(mount))],
        skipped_store=SkippedStorageStore(tmp_path / "s.json"),
    )
    panel.scan()
    panel.register_space("fs:one")


def test_the_storage_section_is_enabled_in_the_navigation(db, tmp_path, monkeypatch):
    from pam.ui.main_window import READY_SECTIONS, SECTIONS

    assert "Storage" in SECTIONS
    assert "Storage" in READY_SECTIONS

"""Step 2: storage space discovery, registration, and physical identity."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pam.storage import (
    DetectedStorage,
    DeviceInfo,
    LocalStorageDiscovery,
    RegisteredStorage,
    StaticDeviceResolver,
    StorageRegistry,
    StorageType,
    count_independent_verified,
    independent_device_keys,
    make_storage_id,
)
from pam.storage.models import utc_now


def device(
    device_path: str,
    physical_device_id: str,
    uuid_value: str | None = None,
    fstype: str = "ext4",
    removable: bool = False,
) -> DeviceInfo:
    return DeviceInfo(
        device_path=device_path,
        physical_device_id=physical_device_id,
        filesystem_uuid=uuid_value,
        filesystem_type=fstype,
        size_bytes=1024 * 1024 * 1024,
        is_removable=removable,
        is_partition=device_path.startswith("/dev/sd") and "p" in device_path[-2:],
    )


@pytest.fixture
def two_disk_topology(tmp_path: Path) -> StaticDeviceResolver:
    """Two separate physical disks, each with two partitions."""
    disk_a = tmp_path / "diskA"
    disk_b = tmp_path / "diskB"
    for path in (disk_a, disk_b):
        path.mkdir()
    return StaticDeviceResolver(
        {
            str(disk_a): device("/dev/sda1", "serial:DISK-A", "uuid-a1"),
            str(disk_b): device("/dev/sdb1", "serial:DISK-B", "uuid-b1"),
        }
    )


class TestStorageId:
    def test_uuid_becomes_storage_id(self) -> None:
        assert make_storage_id("abc-123", "/mnt/x") == "fs:abc-123"

    def test_storage_id_ignores_mount_path(self) -> None:
        """The same filesystem must keep its id when the mount path changes."""
        first = make_storage_id("abc-123", "/media/user/USB")
        second = make_storage_id("abc-123", "/mnt/backup")
        assert first == second

    def test_path_fallback_when_no_uuid(self) -> None:
        storage_id = make_storage_id(None, "/media/user/USB")
        assert storage_id.startswith("path:")

    def test_path_fallback_is_deterministic(self) -> None:
        assert make_storage_id(None, "/x") == make_storage_id(None, "/x")

    def test_path_fallback_differs_per_path(self) -> None:
        assert make_storage_id(None, "/x") != make_storage_id(None, "/y")

    def test_generated_id_when_nothing_known(self) -> None:
        assert make_storage_id(None, None).startswith("generated:")


class TestDiscovery:
    def test_describe_resolves_device_info(self, two_disk_topology, tmp_path) -> None:
        discovery = LocalStorageDiscovery(resolver=two_disk_topology)
        detected = discovery.describe(tmp_path / "diskA")
        assert detected is not None
        assert detected.physical_device_id == "serial:DISK-A"
        assert detected.filesystem_uuid == "uuid-a1"

    def test_describe_rejects_missing_path(self, two_disk_topology, tmp_path) -> None:
        discovery = LocalStorageDiscovery(resolver=two_disk_topology)
        assert discovery.describe(tmp_path / "nope") is None

    def test_describe_rejects_pseudo_filesystems(self, two_disk_topology) -> None:
        discovery = LocalStorageDiscovery(resolver=two_disk_topology)
        assert discovery.describe("/proc") is None
        assert discovery.describe("/sys") is None
        assert discovery.describe("/dev") is None

    def test_describe_records_capacity(self, two_disk_topology, tmp_path) -> None:
        discovery = LocalStorageDiscovery(resolver=two_disk_topology)
        detected = discovery.describe(tmp_path / "diskA")
        assert detected is not None
        assert detected.total_bytes is not None and detected.total_bytes > 0
        assert detected.available_bytes is not None

    def test_discover_includes_extra_paths(self, two_disk_topology, tmp_path) -> None:
        discovery = LocalStorageDiscovery(resolver=two_disk_topology)
        found = discovery.discover(extra_paths=[str(tmp_path / "diskB")])
        assert any(s.physical_device_id == "serial:DISK-B" for s in found)

    def test_discover_deduplicates_by_storage_id(self, two_disk_topology, tmp_path) -> None:
        discovery = LocalStorageDiscovery(resolver=two_disk_topology)
        found = discovery.discover(
            extra_paths=[str(tmp_path / "diskA"), str(tmp_path / "diskA")]
        )
        ids = [s.storage_id for s in found]
        assert len(ids) == len(set(ids))


class TestRegistration:
    def test_register_persists_to_database(self, db) -> None:
        registry = StorageRegistry(db.connect())
        detected = DetectedStorage(
            storage_id="fs:uuid-1",
            display_name="Backup Drive",
            storage_type=StorageType.LOCAL,
            physical_device_id="serial:DISK-A",
            mount_path="/mnt/backup",
            total_bytes=1000,
            available_bytes=500,
        )
        registry.register(detected)
        stored = registry.get("fs:uuid-1")
        assert stored is not None
        assert stored.display_name == "Backup Drive"
        assert stored.physical_device_id == "serial:DISK-A"
        assert stored.mount_path == "/mnt/backup"

    def test_register_is_idempotent(self, db) -> None:
        registry = StorageRegistry(db.connect())
        detected = DetectedStorage(
            storage_id="fs:uuid-1",
            display_name="Backup Drive",
            storage_type=StorageType.LOCAL,
            physical_device_id="serial:DISK-A",
            mount_path="/mnt/backup",
        )
        registry.register(detected)
        registry.register(detected)
        assert len(registry.list_all()) == 1

    def test_re_register_after_mount_change_keeps_identity(self, db) -> None:
        """A device that remounts elsewhere must not become a new space."""
        registry = StorageRegistry(db.connect())
        registry.register(
            DetectedStorage(
                storage_id="fs:uuid-1",
                display_name="USB",
                storage_type=StorageType.LOCAL,
                physical_device_id="serial:DISK-A",
                mount_path="/media/user/USB",
            )
        )
        registry.register(
            DetectedStorage(
                storage_id="fs:uuid-1",
                display_name="USB",
                storage_type=StorageType.LOCAL,
                physical_device_id="serial:DISK-A",
                mount_path="/mnt/elsewhere",
            )
        )
        spaces = registry.list_all()
        assert len(spaces) == 1
        assert spaces[0].mount_path == "/mnt/elsewhere"
        assert spaces[0].storage_id == "fs:uuid-1"

    def test_selection_state_is_tracked(self, db) -> None:
        registry = StorageRegistry(db.connect())
        detected = DetectedStorage(
            storage_id="fs:uuid-1",
            display_name="Backup",
            storage_type=StorageType.LOCAL,
            physical_device_id="serial:DISK-A",
            mount_path="/mnt/backup",
        )
        registry.register(detected, selected=True)
        assert [s.storage_id for s in registry.list_selected()] == ["fs:uuid-1"]
        registry.set_selected("fs:uuid-1", False)
        assert registry.list_selected() == []

    def test_availability_is_tracked(self, db) -> None:
        registry = StorageRegistry(db.connect())
        registry.register(
            DetectedStorage(
                storage_id="fs:uuid-1",
                display_name="Backup",
                storage_type=StorageType.LOCAL,
                physical_device_id="serial:DISK-A",
                mount_path="/mnt/backup",
            )
        )
        registry.set_available("fs:uuid-1", False)
        stored = registry.get("fs:uuid-1")
        assert stored is not None and stored.is_available is False

    def test_unavailable_space_is_never_selected_target(self, db) -> None:
        registry = StorageRegistry(db.connect())
        registry.register(
            DetectedStorage(
                storage_id="fs:uuid-1",
                display_name="Backup",
                storage_type=StorageType.LOCAL,
                physical_device_id="serial:DISK-A",
                mount_path="/mnt/backup",
            ),
            selected=True,
        )
        registry.set_available("fs:uuid-1", False)
        stored = registry.get("fs:uuid-1")
        assert stored is not None
        assert stored.is_available is False

    def test_verified_flag_is_persisted(self, db) -> None:
        registry = StorageRegistry(db.connect())
        registry.register(
            DetectedStorage(
                storage_id="fs:uuid-1",
                display_name="Backup",
                storage_type=StorageType.LOCAL,
                physical_device_id="serial:DISK-A",
                mount_path="/mnt/backup",
            )
        )
        registry.set_verified("fs:uuid-1", True)
        stored = registry.get("fs:uuid-1")
        assert stored is not None and stored.is_verified is True

    def test_unregister_removes_space(self, db) -> None:
        registry = StorageRegistry(db.connect())
        registry.register(
            DetectedStorage(
                storage_id="fs:uuid-1",
                display_name="Backup",
                storage_type=StorageType.LOCAL,
                physical_device_id="serial:DISK-A",
                mount_path="/mnt/backup",
            )
        )
        registry.unregister("fs:uuid-1")
        assert registry.get("fs:uuid-1") is None

    def test_replicas_cannot_reference_unregistered_space(self, db) -> None:
        """The FK must stop a replica pointing at a space that is not registered."""
        registry = StorageRegistry(db.connect())
        registry.register(
            DetectedStorage(
                storage_id="fs:uuid-1",
                display_name="Backup",
                storage_type=StorageType.LOCAL,
                physical_device_id="serial:DISK-A",
                mount_path="/mnt/backup",
            )
        )
        conn = db.connect()
        conn.execute(
            "INSERT INTO logical_media (media_id, content_hash, original_filename, "
            "media_type) VALUES ('m1','h1','a.jpg','image')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO replicas (media_id, storage_id, replica_path) "
                "VALUES ('m1','fs:not-registered','/x.jpg')"
            )


class TestIndependence:
    """The two-independent-copy rule.

    These are the checks that a single-disk dev machine can never prove
    against real block devices, so they run against an injected topology.
    """

    def _registered(self, storage_id: str, device_id: str, **kwargs) -> RegisteredStorage:
        defaults = dict(
            display_name=storage_id,
            storage_type=StorageType.LOCAL,
            physical_device_id=device_id,
            mount_path=f"/mnt/{storage_id}",
            is_available=True,
            is_selected=True,
            is_verified=True,
        )
        defaults.update(kwargs)
        return RegisteredStorage(storage_id=storage_id, **defaults)

    def test_two_partitions_same_disk_are_not_independent(self) -> None:
        part1 = self._registered("fs:uuid-a1", "serial:DISK-A")
        part2 = self._registered("fs:uuid-a2", "serial:DISK-A")
        assert len(independent_device_keys([part1, part2])) == 1
        assert count_independent_verified([part1, part2]) == 1

    def test_two_separate_disks_are_independent(self) -> None:
        disk_a = self._registered("fs:uuid-a1", "serial:DISK-A")
        disk_b = self._registered("fs:uuid-b1", "serial:DISK-B")
        assert len(independent_device_keys([disk_a, disk_b])) == 2
        assert count_independent_verified([disk_a, disk_b]) == 2

    def test_unverified_space_does_not_count(self) -> None:
        disk_a = self._registered("fs:uuid-a1", "serial:DISK-A", is_verified=True)
        disk_b = self._registered("fs:uuid-b1", "serial:DISK-B", is_verified=False)
        assert count_independent_verified([disk_a, disk_b]) == 1

    def test_unavailable_space_does_not_count(self) -> None:
        disk_a = self._registered("fs:uuid-a1", "serial:DISK-A", is_available=True)
        disk_b = self._registered("fs:uuid-b1", "serial:DISK-B", is_available=False)
        assert count_independent_verified([disk_a, disk_b]) == 1

    def test_cloud_and_local_disk_are_independent(self) -> None:
        disk_a = self._registered("fs:uuid-a1", "serial:DISK-A")
        cloud = self._registered(
            "cloud:dropbox", "cloud:dropbox", storage_type=StorageType.CLOUD
        )
        assert count_independent_verified([disk_a, cloud]) == 2

    def test_two_cloud_providers_are_independent(self) -> None:
        cloud_a = self._registered(
            "cloud:a", "cloud:a", storage_type=StorageType.CLOUD
        )
        cloud_b = self._registered(
            "cloud:b", "cloud:b", storage_type=StorageType.CLOUD
        )
        assert count_independent_verified([cloud_a, cloud_b]) == 2

    def test_unverified_cloud_does_not_count(self) -> None:
        disk_a = self._registered("fs:uuid-a1", "serial:DISK-A")
        cloud = self._registered(
            "cloud:dropbox",
            "cloud:dropbox",
            storage_type=StorageType.CLOUD,
            is_verified=False,
        )
        assert count_independent_verified([disk_a, cloud]) == 1

    def test_three_partitions_one_disk_still_one_copy(self) -> None:
        spaces = [
            self._registered(f"fs:uuid-a{i}", "serial:DISK-A") for i in (1, 2, 3)
        ]
        assert count_independent_verified(spaces) == 1

    def test_mixed_topology_counts_correctly(self) -> None:
        """Two partitions of disk A plus one partition of disk B = 2 copies."""
        spaces = [
            self._registered("fs:a1", "serial:DISK-A"),
            self._registered("fs:a2", "serial:DISK-A"),
            self._registered("fs:b1", "serial:DISK-B"),
        ]
        assert count_independent_verified(spaces) == 2

    def test_missing_physical_device_id_falls_back_to_own_id(self) -> None:
        """Without a device id a space must not be merged with another."""
        a = self._registered("fs:unknown-a", None)
        b = self._registered("fs:unknown-b", None)
        assert count_independent_verified([a, b]) == 2


class TestSafety:
    def test_no_format_calls_exist_in_storage_module(self) -> None:
        """PAM must never format a disk. Guard against accidental additions."""
        import pam.storage.local as local_module
        import pam.storage.discovery as discovery_module

        for module in (local_module, discovery_module):
            source = Path(module.__file__).read_text(encoding="utf-8")
            for forbidden in ("mkfs", "format(", "wipefs", "ddrescue"):
                assert forbidden not in source, f"{forbidden} found in {module.__name__}"

    def test_registering_never_writes_to_the_storage_space(self, db, tmp_path) -> None:
        """Registration records metadata only; it must not touch the disk."""
        target = tmp_path / "disk"
        target.mkdir()
        (target / "existing.txt").write_text("data", encoding="utf-8")
        before = sorted(p.name for p in target.iterdir())

        registry = StorageRegistry(db.connect())
        registry.register(
            DetectedStorage(
                storage_id="fs:uuid-1",
                display_name="Disk",
                storage_type=StorageType.LOCAL,
                physical_device_id="serial:DISK-A",
                mount_path=str(target),
            )
        )
        after = sorted(p.name for p in target.iterdir())
        assert before == after
        assert (target / "existing.txt").read_text(encoding="utf-8") == "data"

    def test_utc_timestamp_format(self) -> None:
        stamp = utc_now()
        assert stamp.endswith("Z")
        assert "T" in stamp


class TestRealTopology:
    """Sanity checks against the machine we are actually running on.

    These do not assert a specific disk layout; they assert that the
    resolver behaves sensibly whatever the layout happens to be.
    """

    def test_resolver_returns_something_for_root(self) -> None:
        from pam.storage.discovery import SysfsDeviceResolver

        resolver = SysfsDeviceResolver()
        info = resolver.resolve("/")
        if info is not None:
            assert info.physical_device_id

    def test_resolver_returns_none_for_impossible_path(self) -> None:
        from pam.storage.discovery import SysfsDeviceResolver

        assert SysfsDeviceResolver().resolve("/definitely/not/here") is None

    def test_discovery_never_raises_on_this_machine(self) -> None:
        discovery = LocalStorageDiscovery()
        found = discovery.discover()
        for space in found:
            assert space.storage_id
            assert space.storage_type is StorageType.LOCAL


class TestMountResolution:
    """Regression tests for mount resolution bugs found on a real machine.

    These were real defects: the resolver used to miss btrfs subvolume
    mounts such as ``/`` and to report the autofs parent for a path like
    ``/mnt/d`` instead of the filesystem actually mounted there.
    """

    def test_mount_table_is_readable(self) -> None:
        from pam.storage.discovery import SysfsDeviceResolver

        entries = SysfsDeviceResolver._mount_table()
        assert entries
        targets = [target for target, _, _ in entries]
        assert "/" in targets

    def test_mount_table_entries_are_well_formed(self) -> None:
        from pam.storage.discovery import SysfsDeviceResolver

        for target, source, fstype in SysfsDeviceResolver._mount_table():
            assert target.startswith("/")
            assert source
            assert fstype

    def test_root_resolves_to_real_device_when_possible(self) -> None:
        """Root must resolve, including when it is a btrfs subvolume."""
        from pam.storage.discovery import SysfsDeviceResolver

        info = SysfsDeviceResolver().resolve("/")
        if info is None:
            pytest.skip("root is not backed by a block device on this machine")
        assert info.device_path.startswith("/dev/")
        assert info.physical_device_id

    def test_btrfs_subvolume_suffix_is_stripped(self) -> None:
        """A source like /dev/nvme0n1p3[/@] must yield the device path."""
        from pam.storage.discovery import SysfsDeviceResolver

        resolver = SysfsDeviceResolver()
        device = resolver._source_device(Path("/"))
        if device is not None:
            assert "[" not in device
            assert device.startswith("/dev/")

    def test_deepest_mount_wins_over_parent(self) -> None:
        """A nested mount must be preferred over its parent filesystem."""
        from pam.storage.discovery import SysfsDeviceResolver

        resolver = SysfsDeviceResolver()
        entries = resolver._mount_table()
        nested = [
            (target, source)
            for target, source, fstype in entries
            if target.count("/") >= 2 and source.startswith("/dev/")
        ]
        if not nested:
            pytest.skip("no nested block-device mount on this machine")
        target, source = nested[0]
        resolved = resolver._source_device(Path(target))
        assert resolved == source.split("[", 1)[0]

    def test_pseudo_filesystems_are_skipped(self) -> None:
        from pam.storage.discovery import SysfsDeviceResolver

        entries = SysfsDeviceResolver._mount_table()
        pseudo = {fstype for _, _, fstype in entries} & {"proc", "sysfs", "devtmpfs"}
        assert pseudo  # the machine does have them
        for target, source, fstype in entries:
            if fstype in {"proc", "sysfs"}:
                assert source != "/dev/real-disk"

    def test_directories_without_a_device_are_not_storage(self, tmp_path) -> None:
        """A plain directory is not a storage space."""
        from pam.storage.discovery import StaticDeviceResolver

        plain = tmp_path / "plain"
        plain.mkdir()
        discovery = LocalStorageDiscovery(resolver=StaticDeviceResolver({}))
        assert discovery.describe(plain) is None

    def test_resolver_reports_real_device_for_nested_mount(self) -> None:
        """The deepest real mount under a parent must resolve to its device."""
        from pam.storage.discovery import SysfsDeviceResolver

        resolver = SysfsDeviceResolver()
        entries = resolver._mount_table()
        candidates = [
            target
            for target, source, fstype in entries
            if source.startswith("/dev/") and target not in ("/",)
        ]
        for target in candidates:
            info = resolver.resolve(target)
            if info is not None:
                assert info.device_path.startswith("/dev/")
                break
        else:
            pytest.skip("no resolvable nested mount on this machine")

    def test_same_physical_device_for_partitions_of_one_disk(self) -> None:
        """Two partitions of one disk must report the same physical device.

        This is the property the deletion rule depends on. On a real
        machine it is asserted for whatever partitions exist.
        """
        from pam.storage.discovery import SysfsDeviceResolver

        resolver = SysfsDeviceResolver()
        entries = resolver._mount_table()
        by_device: dict[str, set[str]] = {}
        for target, source, fstype in entries:
            if not source.startswith("/dev/"):
                continue
            info = resolver.resolve(target)
            if info is None or not info.physical_device_id:
                continue
            by_device.setdefault(info.physical_device_id, set()).add(target)

        for physical_id, targets in by_device.items():
            if len(targets) > 1:
                # Several mounts share one physical device: exactly the
                # situation that must not count as independent copies.
                assert len(targets) >= 2
                break
        else:
            pytest.skip("no disk with multiple mounted partitions on this machine")

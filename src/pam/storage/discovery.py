"""Resolving mount points to physical devices.

The resolution logic is behind :class:`DeviceResolver` so tests can inject a
fake topology. That matters because the two-independent-copy rule can only be
proven on a machine with two real disks, but the *rule itself* must be
testable everywhere.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pam.storage.models import StorageType


_PSEUDO_FS = {
    "proc", "sysfs", "devtmpfs", "devpts", "cgroup", "cgroup2", "securityfs",
    "pstore", "bpf", "debugfs", "tracefs", "fusectl", "mqueue", "hugetlbfs",
    "ramfs", "efivarfs", "configfs", "binfmt_misc", "autofs", "rpc_pipefs",
    "nsfs", "squashfs", "overlay", "squashfuse",
}


@dataclass(frozen=True)
class DeviceInfo:
    """Identity of a block device or partition."""

    device_path: str
    physical_device_id: str | None
    filesystem_uuid: str | None = None
    filesystem_type: str | None = None
    size_bytes: int | None = None
    is_removable: bool = False
    is_partition: bool = False
    model: str | None = None
    serial: str | None = None


class DeviceResolver(Protocol):
    """Maps filesystem paths to the block device backing them."""

    def resolve(self, path: str | Path) -> DeviceInfo | None:
        """Return device info for the filesystem containing ``path``."""
        ...

    def physical_device_id(self, device_path: str) -> str | None:
        """Return a stable id for the physical disk behind ``device_path``."""
        ...


def _run(command: list[str]) -> str | None:
    """Run a command and return its stdout, or None if it fails."""
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


class SysfsDeviceResolver:
    """Resolves devices using ``lsblk`` and ``/sys/class/block``.

    Works without root: ``lsblk`` reads sysfs, and the parent disk of a
    partition is discoverable from ``/sys/class/block/<part>/..``.
    """

    def __init__(self, lsblk: str | None = None):
        self._lsblk = lsblk or shutil.which("lsblk")

    def resolve(self, path: str | Path) -> DeviceInfo | None:
        """Resolve a path to the block device backing it.

        The mount table is walked from the deepest matching entry upward,
        because ``findmnt --target`` walks *up* to the parent filesystem and
        would report the autofs parent for a path like ``/mnt/d`` instead of
        the real filesystem mounted there.
        """
        target = Path(path)
        if not target.exists():
            return None

        device_path = self._source_device(target)
        if device_path is None:
            return None

        details = self._device_details(device_path)
        if details is None:
            return None

        name, dtype, fstype, uuid, size, rm = details
        return self._build_info(device_path, dtype, fstype, uuid, size, rm)

    def _source_device(self, target: Path) -> str | None:
        """Find the block device that provides the filesystem for a path.

        Uses the kernel mount table directly (``/proc/self/mountinfo``) so
        that btrfs subvolumes, FUSE mounts, and autofs indirection are all
        handled. The deepest mount point containing the path wins.
        """
        try:
            resolved = target.resolve()
        except OSError:
            resolved = target

        best_target: str | None = None
        best_source: str | None = None
        for mount_target, source, fstype in self._mount_table():
            if fstype in _PSEUDO_FS:
                continue
            mount_path = Path(mount_target)
            if resolved != mount_path and mount_path not in resolved.parents:
                continue
            if best_target is None or len(mount_target) > len(best_target):
                best_target = mount_target
                best_source = source

        if best_source is None:
            return None
        if not best_source.startswith("/dev/"):
            return None
        # btrfs subvolumes look like /dev/nvme0n1p3[/@]; keep the device only.
        return best_source.split("[", 1)[0]

    @staticmethod
    def _mount_table() -> list[tuple[str, str, str]]:
        """Read ``(target, source, fstype)`` triples from the mount table.

        ``/proc/self/mountinfo`` is preferred over ``/proc/self/mounts``
        because it escapes spaces and other special characters.
        """
        entries: list[tuple[str, str, str]] = []
        try:
            with open("/proc/self/mountinfo", encoding="utf-8") as handle:
                lines = handle.readlines()
        except OSError:
            return entries

        for line in lines:
            fields = line.split(" - ")
            if len(fields) < 2:
                continue
            left = fields[0].split()
            right = fields[1].split()
            if len(left) < 5 or not right:
                continue
            mount_point = left[4]
            fstype = right[0]
            source = right[1]
            if source.startswith("["):
                source = source.split("]", 1)[1].lstrip(":")
            # Unescape octal sequences used by mountinfo.
            for code, char in (
                ("\\040", " "), ("\\011", "\t"), ("\\012", "\n"), ("\\134", "\\"),
            ):
                mount_point = mount_point.replace(code, char)
                source = source.replace(code, char)
            entries.append((mount_point, source, fstype))
        return entries

    def _device_details(self, device_path: str) -> tuple[str, str, str, str, str, str] | None:
        """Fetch lsblk details for a specific device path."""
        output = _run([
            self._lsblk or "lsblk",
            "-nro", "NAME,TYPE,FSTYPE,UUID,SIZE,RM",
            "--output", "NAME,TYPE,FSTYPE,UUID,SIZE,RM",
            device_path,
        ])
        if not output:
            return None
        line = output.strip().splitlines()[0] if output.strip() else ""
        parts = line.split()
        if len(parts) < 6:
            return None
        name, dtype, fstype, uuid, size, rm = parts[:6]
        return name, dtype, fstype, uuid, size, rm

    def is_mount_point(self, path: str | Path) -> bool:
        """True when the path is itself a mount point."""
        output = _run(["findmnt", "-no", "TARGET", "--mountpoint", str(path)])
        return bool(output and output.strip())

    def _build_info(
        self, device_path: str, dtype: str, fstype: str, uuid: str, size: str, rm: str
    ) -> DeviceInfo:
        name = device_path.removeprefix("/dev/")
        sysfs = Path("/sys/class/block") / name
        is_partition = dtype == "part"

        physical_id: str | None = None
        if is_partition:
            parent = self._parent_disk(name)
            physical_id = parent or f"unknown-device:{name}"
        else:
            physical_id = self._stable_disk_id(name)

        size_bytes: int | None = None
        try:
            size_bytes = int(size) * 512
        except (TypeError, ValueError):
            size_bytes = self._sysfs_size(sysfs)

        model = self._read(sysfs / "device" / "model")
        serial = self._read(sysfs / "device" / "serial")

        return DeviceInfo(
            device_path=device_path,
            physical_device_id=physical_id,
            filesystem_uuid=uuid or None,
            filesystem_type=fstype or None,
            size_bytes=size_bytes,
            is_removable=rm == "1",
            is_partition=is_partition,
            model=model,
            serial=serial,
        )

    def _parent_disk(self, partition_name: str) -> str | None:
        """Find the physical disk that owns a partition."""
        # /sys/class/block/nvme0n1p4/../.. resolves to the nvme namespace.
        try:
            resolved = Path("/sys/class/block", partition_name).resolve()
        except OSError:
            resolved = None
        if resolved is not None:
            for parent in resolved.parents:
                if parent.name.startswith("block"):
                    continue
                if (parent / "partition").exists():
                    continue
                if (parent / "device").exists() or parent.name.startswith(("sd", "nvme", "vd", "hd", "mmcblk")):
                    return parent.name
        # Fall back to lsblk's PKNAME column.
        output = _run([
            self._lsblk or "lsblk",
            "-nro", "PKNAME",
            "--output", "PKNAME",
            f"/dev/{partition_name}",
        ])
        if output:
            parent = output.splitlines()[0].strip()
            if parent:
                return parent
        return None

    def _stable_disk_id(self, disk_name: str) -> str:
        """Build a stable id for a whole disk.

        Serial number is preferred because it survives reordering and device
        name changes. Fall back to the kernel name, then the WWN.
        """
        sysfs = Path("/sys/class/block") / disk_name
        serial = self._read(sysfs / "device" / "serial")
        if serial:
            return f"serial:{serial.strip()}"
        wwn = self._read(sysfs / "device" / "wwid")
        if wwn:
            return f"wwn:{wwn.strip()}"
        return f"kernel-name:{disk_name}"

    @staticmethod
    def _sysfs_size(sysfs: Path) -> int | None:
        try:
            sectors = int((sysfs / "size").read_text().strip())
        except (OSError, ValueError):
            return None
        return sectors * 512

    @staticmethod
    def _read(path: Path) -> str | None:
        try:
            value = path.read_text().strip()
        except (OSError, ValueError):
            return None
        return value or None


class StaticDeviceResolver:
    """A resolver backed by a fixed mapping.

    Used by tests and by the hardware validation script to describe a
    simulated or known disk topology without touching real block devices.
    """

    def __init__(self, mapping: dict[str, DeviceInfo]):
        self._mapping = dict(mapping)

    def resolve(self, path: str | Path) -> DeviceInfo | None:
        target = Path(path).resolve()
        for mount, info in self._mapping.items():
            mount_path = Path(mount).resolve()
            if target == mount_path or mount_path in target.parents:
                return info
        return None

    def physical_device_id(self, device_path: str) -> str | None:
        for info in self._mapping.values():
            if info.device_path == device_path:
                return info.physical_device_id
        return None


def filesystem_uuid(path: str | Path) -> str | None:
    """Return the filesystem UUID for a mount point, if one exists."""
    resolver = SysfsDeviceResolver()
    info = resolver.resolve(path)
    if info and info.filesystem_uuid:
        return info.filesystem_uuid
    return None


def usable_space(path: str | Path) -> tuple[int | None, int | None]:
    """Return ``(total_bytes, available_bytes)`` for a path."""
    try:
        stats = os.statvfs(path)
    except OSError:
        return (None, None)
    total = stats.f_blocks * stats.f_frsize
    available = stats.f_bavail * stats.f_frsize
    return (total, available)

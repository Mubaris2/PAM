"""Local storage space discovery and registration."""

from __future__ import annotations

import hashlib
import logging
import os
import uuid
from pathlib import Path

from pam.storage.discovery import DeviceResolver, SysfsDeviceResolver, usable_space
from pam.storage.models import (
    DetectedStorage,
    RegisteredStorage,
    StorageType,
    utc_now,
)

logger = logging.getLogger(__name__)


def make_storage_id(filesystem_uuid: str | None, mount_path: str | None) -> str:
    """Build a stable storage id.

    The filesystem UUID is used when available because it survives mount path
    changes. A path-derived hash is the fallback for filesystems without a
    UUID (some FAT/exFAT volumes).
    """
    if filesystem_uuid:
        return f"fs:{filesystem_uuid}"
    if mount_path:
        digest = hashlib.sha256(mount_path.encode("utf-8")).hexdigest()[:16]
        return f"path:{digest}"
    return f"generated:{uuid.uuid4()}"


def _is_pseudo_filesystem(path: Path) -> bool:
    """True for filesystems PAM should never offer as archive storage."""
    pseudo = {
        "proc", "sysfs", "devtmpfs", "devpts", "tmpfs", "cgroup", "cgroup2",
        "securityfs", "pstore", "bpf", "debugfs", "tracefs", "fusectl",
        "mqueue", "hugetlbfs", "ramfs", "efivarfs", "configfs", "binfmt_misc",
        "autofs", "rpc_pipefs", "nsfs",
    }
    return path.name in pseudo or str(path).startswith(("/proc", "/sys", "/dev", "/run"))


class LocalStorageDiscovery:
    """Finds local storage spaces that could hold archive media."""

    def __init__(self, resolver: DeviceResolver | None = None):
        self.resolver: DeviceResolver = resolver or SysfsDeviceResolver()

    def discover(self, extra_paths: list[str] | None = None) -> list[DetectedStorage]:
        """Return detectable storage spaces.

        ``extra_paths`` lets the caller add specific directories (for example
        a mounted USB disk the user named) that are not standard mount points.
        """
        found: dict[str, DetectedStorage] = {}

        for mount in self._candidate_mounts():
            detected = self.describe(mount)
            if detected is not None:
                found.setdefault(detected.storage_id, detected)

        for raw in extra_paths or []:
            detected = self.describe(raw)
            if detected is not None:
                found.setdefault(detected.storage_id, detected)

        return sorted(found.values(), key=lambda s: (s.display_name.lower(), s.storage_id))

    def describe(self, path: str | Path) -> DetectedStorage | None:
        """Describe a single path as a storage space, if it qualifies.

        A path only qualifies when it is a real mount point backed by a block
        device. Plain directories such as ``/mnt`` (just a parent folder for
        mounts) are not storage spaces and are rejected.
        """
        mount = Path(path)
        if not mount.exists() or not mount.is_dir():
            return None
        if _is_pseudo_filesystem(mount):
            return None

        info = self.resolver.resolve(mount)
        if info is None:
            return None
        if not getattr(info, "device_path", None):
            return None

        total, available = usable_space(mount)

        filesystem_uuid = info.filesystem_uuid if info else None
        storage_id = make_storage_id(filesystem_uuid, str(mount))
        device_path = info.device_path if info else None

        display_name = mount.name or str(mount)
        if info and info.model:
            display_name = f"{info.model} ({display_name})"

        return DetectedStorage(
            storage_id=storage_id,
            display_name=display_name,
            storage_type=StorageType.LOCAL,
            physical_device_id=info.physical_device_id if info else None,
            mount_path=str(mount),
            filesystem_type=info.filesystem_type if info else None,
            filesystem_uuid=filesystem_uuid,
            total_bytes=total if total is not None else (info.size_bytes if info else None),
            available_bytes=available,
            is_available=True,
            is_removable=info.is_removable if info else False,
            device_path=device_path,
        )

    @staticmethod
    def _candidate_mounts() -> list[Path]:
        """Standard locations where removable and local media are mounted."""
        candidates: list[Path] = []
        for base in ("/media", "/mnt", "/run/media"):
            root = Path(base)
            if not root.is_dir():
                continue
            candidates.append(root)
            try:
                for child in root.iterdir():
                    if child.is_dir():
                        candidates.append(child)
                        for grandchild in child.iterdir():
                            if grandchild.is_dir():
                                candidates.append(grandchild)
            except (PermissionError, OSError):
                continue
        return candidates


class StorageRegistry:
    """Persists registered storage spaces and their selection state."""

    def __init__(self, connection):
        self.connection = connection

    def register(self, detected: DetectedStorage, selected: bool = False) -> RegisteredStorage:
        """Register a detected storage space.

        Registering the same storage id twice updates the existing record
        rather than creating a duplicate, so a device that changes mount path
        keeps its identity.
        """
        existing = self.get(detected.storage_id)
        if existing is None:
            self.connection.execute(
                "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
                "physical_device_id, mount_path, total_bytes, available_bytes, "
                "is_available, is_selected, is_verified, last_seen_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,0,?)",
                (
                    detected.storage_id,
                    detected.display_name,
                    detected.storage_type.value,
                    detected.physical_device_id,
                    detected.mount_path,
                    detected.total_bytes,
                    detected.available_bytes,
                    1 if detected.is_available else 0,
                    1 if selected else 0,
                    utc_now(),
                ),
            )
        else:
            self.connection.execute(
                "UPDATE storage_spaces SET display_name=?, physical_device_id=?, "
                "mount_path=?, total_bytes=?, available_bytes=?, is_available=?, "
                "last_seen_at=? WHERE storage_id=?",
                (
                    detected.display_name,
                    detected.physical_device_id,
                    detected.mount_path,
                    detected.total_bytes,
                    detected.available_bytes,
                    1 if detected.is_available else 0,
                    utc_now(),
                    detected.storage_id,
                ),
            )
        self.connection.commit()
        registered = self.get(detected.storage_id)
        assert registered is not None
        return registered

    def skip(self, storage_id: str) -> None:
        """Record that the user chose not to register a detected space.

        Skipped spaces are remembered by the caller; nothing is written to
        the database because they are not part of the archive.
        """
        logger.info("User skipped storage space %s", storage_id)

    def get(self, storage_id: str) -> RegisteredStorage | None:
        row = self.connection.execute(
            "SELECT * FROM storage_spaces WHERE storage_id = ?", (storage_id,)
        ).fetchone()
        return RegisteredStorage.from_row(row) if row else None

    def list_all(self) -> list[RegisteredStorage]:
        rows = self.connection.execute(
            "SELECT * FROM storage_spaces ORDER BY display_name"
        ).fetchall()
        return [RegisteredStorage.from_row(row) for row in rows]

    def list_selected(self) -> list[RegisteredStorage]:
        rows = self.connection.execute(
            "SELECT * FROM storage_spaces WHERE is_selected = 1 ORDER BY display_name"
        ).fetchall()
        return [RegisteredStorage.from_row(row) for row in rows]

    def set_selected(self, storage_id: str, selected: bool) -> None:
        self.connection.execute(
            "UPDATE storage_spaces SET is_selected = ? WHERE storage_id = ?",
            (1 if selected else 0, storage_id),
        )
        self.connection.commit()

    def set_verified(self, storage_id: str, verified: bool) -> None:
        self.connection.execute(
            "UPDATE storage_spaces SET is_verified = ? WHERE storage_id = ?",
            (1 if verified else 0, storage_id),
        )
        self.connection.commit()

    def set_available(self, storage_id: str, available: bool) -> None:
        """Mark a storage space present or absent without losing its identity."""
        self.connection.execute(
            "UPDATE storage_spaces SET is_available = ?, last_seen_at = ? "
            "WHERE storage_id = ?",
            (1 if available else 0, utc_now(), storage_id),
        )
        self.connection.commit()

    def update_mount_path(self, storage_id: str, mount_path: str) -> None:
        """Move a registered space to a new mount path, keeping its identity."""
        self.connection.execute(
            "UPDATE storage_spaces SET mount_path = ?, last_seen_at = ? "
            "WHERE storage_id = ?",
            (mount_path, utc_now(), storage_id),
        )
        self.connection.commit()

    def unregister(self, storage_id: str) -> None:
        self.connection.execute(
            "DELETE FROM storage_spaces WHERE storage_id = ?", (storage_id,)
        )
        self.connection.commit()


def independent_device_keys(spaces: list[RegisteredStorage]) -> set[str]:
    """Return the distinct physical devices backing the given spaces.

    Two local spaces on the same disk contribute one key, which is how the
    deletion rule detects that partitions are not independent copies.
    """
    return {space.independence_key for space in spaces}


def count_independent_verified(spaces: list[RegisteredStorage]) -> int:
    """Count distinct physical devices among the given verified spaces.

    Only verified and available spaces count. A cloud space is independent
    from any local disk.
    """
    keys = {
        space.independence_key
        for space in spaces
        if space.is_verified and space.is_available
    }
    return len(keys)


def default_pam_root(storage: RegisteredStorage) -> Path:
    """Directory where PAM keeps the archive inside a storage space."""
    base = Path(storage.mount_path or "/") / "PAM" / "Media"
    return base


def ensure_archive_root(storage: RegisteredStorage) -> Path:
    """Create the archive root for a storage space if it does not exist."""
    root = default_pam_root(storage)
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning("Could not create archive root %s: %s", root, exc)
    return root


def writable(path: str | Path) -> bool:
    """True when the current user can write to the path."""
    return os.access(path, os.W_OK)

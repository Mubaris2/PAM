"""Data models for storage spaces."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime, timezone


class StorageType(str, enum.Enum):
    """Kind of storage a space represents."""

    LOCAL = "local"
    CLOUD = "cloud"


def utc_now() -> str:
    """Current UTC time as an ISO-8601 string with a ``Z`` suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


@dataclass(frozen=True)
class DetectedStorage:
    """A storage space found on the system but not necessarily registered.

    ``storage_id`` is derived from the filesystem UUID so it survives mount
    path changes. ``physical_device_id`` identifies the underlying drive so
    two partitions of one disk are never treated as independent storage.
    """

    storage_id: str
    display_name: str
    storage_type: StorageType
    physical_device_id: str | None
    mount_path: str | None
    filesystem_type: str | None = None
    filesystem_uuid: str | None = None
    total_bytes: int | None = None
    available_bytes: int | None = None
    is_available: bool = True
    is_removable: bool = False
    device_path: str | None = None

    @property
    def is_partition(self) -> bool:
        """True when this space is one partition of a larger physical disk."""
        return self.device_path is not None and self.device_path.startswith("/dev/")

    @property
    def independence_key(self) -> str:
        """Key used to decide whether two spaces are physically independent.

        Cloud spaces are independent by nature. Local spaces share the key of
        their physical device, so two partitions of one disk collapse to the
        same key and never count as two independent copies.
        """
        if self.storage_type is StorageType.CLOUD:
            return f"cloud:{self.storage_id}"
        return f"local:{self.physical_device_id or self.storage_id}"


@dataclass
class RegisteredStorage:
    """A storage space the user has registered with PAM."""

    storage_id: str
    display_name: str
    storage_type: StorageType
    physical_device_id: str | None
    mount_path: str | None
    total_bytes: int | None = None
    available_bytes: int | None = None
    is_available: bool = True
    is_selected: bool = False
    is_verified: bool = False
    registered_at: str = field(default_factory=utc_now)
    last_seen_at: str | None = None

    @property
    def independence_key(self) -> str:
        """Key used to decide physical independence (see DetectedStorage)."""
        if self.storage_type is StorageType.CLOUD:
            return f"cloud:{self.storage_id}"
        return f"local:{self.physical_device_id or self.storage_id}"

    @classmethod
    def from_row(cls, row: object) -> "RegisteredStorage":
        """Build a registered space from a database row."""
        return cls(
            storage_id=row["storage_id"],  # type: ignore[index]
            display_name=row["display_name"],  # type: ignore[index]
            storage_type=StorageType(row["storage_type"]),  # type: ignore[index]
            physical_device_id=row["physical_device_id"],  # type: ignore[index]
            mount_path=row["mount_path"],  # type: ignore[index]
            total_bytes=row["total_bytes"],  # type: ignore[index]
            available_bytes=row["available_bytes"],  # type: ignore[index]
            is_available=bool(row["is_available"]),  # type: ignore[index]
            is_selected=bool(row["is_selected"]),  # type: ignore[index]
            is_verified=bool(row["is_verified"]),  # type: ignore[index]
            registered_at=row["registered_at"],  # type: ignore[index]
            last_seen_at=row["last_seen_at"],  # type: ignore[index]
        )

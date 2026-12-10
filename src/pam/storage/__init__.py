"""Storage space discovery, registration, and identity."""

from pam.storage.discovery import (
    DeviceInfo,
    DeviceResolver,
    StaticDeviceResolver,
    SysfsDeviceResolver,
    filesystem_uuid,
    usable_space,
)
from pam.storage.local import (
    LocalStorageDiscovery,
    StorageRegistry,
    count_independent_verified,
    default_pam_root,
    ensure_archive_root,
    independent_device_keys,
    make_storage_id,
)
from pam.storage.models import DetectedStorage, RegisteredStorage, StorageType

__all__ = [
    "DetectedStorage",
    "DeviceInfo",
    "DeviceResolver",
    "LocalStorageDiscovery",
    "RegisteredStorage",
    "StaticDeviceResolver",
    "StorageRegistry",
    "StorageType",
    "SysfsDeviceResolver",
    "count_independent_verified",
    "default_pam_root",
    "ensure_archive_root",
    "filesystem_uuid",
    "independent_device_keys",
    "make_storage_id",
    "usable_space",
]

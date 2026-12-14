"""The Storage section: what the archive is made of, and what is on it."""

from __future__ import annotations

from pam.ui.storage.discovery_view import DiscoveryView
from pam.ui.storage.panel import SkippedStorageStore, StoragePanel
from pam.ui.storage.replica_view import ReplicaView

__all__ = [
    "DiscoveryView",
    "ReplicaView",
    "SkippedStorageStore",
    "StoragePanel",
]

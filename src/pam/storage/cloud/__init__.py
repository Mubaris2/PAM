"""Cloud storage: optional, and never required for local operation.

The modules here are:

* ``rclone_adapter.py`` — runs rclone commands and turns their output
  into data. It never installs rclone.
* ``provider_registry.py`` — the providers PAM knows about, their
  limits, and their verification state.
* ``bandwidth.py`` — the global cap, the per-provider allocations, and
  the borrowing rule.
* ``service.py`` — uploads, verification, and the inventory.

The rule that runs through all of them: **an unverified cloud provider
never counts toward the two-copy deletion rule.** A remote that exists
in rclone's configuration is not proof that PAM can read it, and a
provider that has not been checked contributes nothing to the safety
count.
"""

from __future__ import annotations

from pam.storage.cloud.bandwidth import (
    BandwidthBudget,
    ProviderLimits,
    TransferDirection,
    format_rate,
    parse_rate,
)
from pam.storage.cloud.provider_registry import (
    CloudProvider,
    ProviderRegistry,
    ProviderState,
)
from pam.storage.cloud.rclone_adapter import (
    CloudResult,
    CloudStatus,
    ProviderCapacity,
    RcloneAdapter,
    RemoteFile,
)
from pam.storage.cloud.service import (
    CloudReplica,
    CloudReplicaStatus,
    CloudStorageService,
    InventoryEntry,
)

__all__ = [
    "BandwidthBudget",
    "CloudProvider",
    "CloudReplica",
    "CloudReplicaStatus",
    "CloudResult",
    "CloudStatus",
    "CloudStorageService",
    "InventoryEntry",
    "ProviderCapacity",
    "ProviderLimits",
    "ProviderRegistry",
    "ProviderState",
    "RcloneAdapter",
    "RemoteFile",
    "TransferDirection",
    "format_rate",
    "parse_rate",
]

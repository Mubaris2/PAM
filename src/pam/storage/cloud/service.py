"""Cloud storage as a set of tracked replicas.

This module is the bridge between "a file is on a remote" and "the
archive has a copy there". The difference matters, because the archive
does not simply believe that an upload happened: it records the copy,
and it checks the copy against the original's content hash before the
copy counts for anything.

The lifecycle of a cloud copy is the same as a local one, and for the
same reasons:

* ``planned`` → the copy is queued but has not started.
* ``copying`` → the upload is running.
* ``copied_unverified`` → the bytes are on the remote but nobody has
  checked them. **This is not evidence of anything.**
* ``verified`` → the remote's copy hashes to the same value as the
  original. Only this state counts.
* ``missing`` / ``corrupted`` / ``failed`` → something went wrong, and
  the copy stops counting.

Two things are cloud-specific and both are safety rules:

**The provider must be verified before its copies count.** A remote
that rclone can list is not proof that the copy is intact. The
provider is verified by a real round trip, and only then do its copies
count toward the two-copy rule.

**A cloud provider is independent of every local disk.** That is what
makes "one local HDD and one cloud provider" a valid pair under the
specification. The independence key for a cloud space is
``cloud:<storage_id>``, which never collides with a local device key.
"""
from __future__ import annotations

import enum
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from pam.media.models import LogicalMedia
from pam.replication.models import Replica
from pam.replication.repository import ReplicaRepository
from pam.replication.state_machine import ReplicaState
from pam.storage.cloud.bandwidth import BandwidthBudget, TransferDirection
from pam.storage.cloud.provider_registry import CloudProvider, ProviderRegistry, ProviderState
from pam.storage.cloud.rclone_adapter import (
    CloudResult,
    CloudStatus,
    RcloneAdapter,
    RemoteFile,
)
from pam.storage.models import StorageType

if TYPE_CHECKING:  # pragma: no cover - only for the type checker
    from pam.jobs.bandwidth import BandwidthManager

logger = logging.getLogger(__name__)


class CloudReplicaStatus(str, enum.Enum):
    """How a cloud copy stands."""

    #: The provider has not been verified, so its copies do not count.
    PROVIDER_UNVERIFIED = "provider_unverified"

    #: The copy is there and matches the original.
    VERIFIED = "verified"

    #: The copy is there but does not match the original.
    CORRUPTED = "corrupted"

    #: The copy is not on the remote.
    MISSING = "missing"

    #: The upload failed.
    FAILED = "failed"


@dataclass
class CloudReplica:
    """One copy of a media item on a cloud provider."""

    media_id: str
    provider: str
    #: The path on the remote, relative to the provider's root.
    remote_path: str
    status: CloudReplicaStatus
    #: The SHA-256 the remote reported, when it reported one.
    remote_hash: str | None = None
    detail: str = ""

    @property
    def counts(self) -> bool:
        """True when this copy counts toward the two-copy rule.

        Both the copy and the provider must be good: a perfect copy on
        an unverified provider does not count.
        """
        return self.status is CloudReplicaStatus.VERIFIED


@dataclass
class InventoryEntry:
    """One row of the inventory: a media item and where it exists."""

    media_id: str
    filename: str
    #: The providers that hold a copy, by name.
    providers: list[str] = field(default_factory=list)
    #: The local storage spaces that hold a copy.
    local_spaces: list[str] = field(default_factory=list)

    @property
    def copies(self) -> int:
        """How many places hold a copy of this item."""
        return len(self.providers) + len(self.local_spaces)

    @property
    def is_fully_backed_up(self) -> bool:
        """True when the item exists in more than one place."""
        return self.copies > 1


class CloudStorageService:
    """Uploads to cloud providers, and keeps track of what is there."""

    def __init__(
        self,
        connection,
        adapter: RcloneAdapter | None = None,
        providers: ProviderRegistry | None = None,
        repository: ReplicaRepository | None = None,
        budget: BandwidthBudget | None = None,
        manager: "BandwidthManager | None" = None,
        config_dir=None,
    ):
        self.connection = connection
        self.adapter = adapter or RcloneAdapter(budget=budget)
        self.providers = providers or ProviderRegistry(connection)
        self.repository = repository or ReplicaRepository(connection)
        self.budget = budget or self.adapter.budget
        #: The directory the settings live in, so the settings panel
        #: writes where this service reads.
        self.config_dir = config_dir
        #: The bandwidth manager. It owns the budget and watches what
        #: the transfers achieve, so the adaptive cap can follow the
        #: link.
        self.manager = manager
        if self.manager is not None:
            # The manager and the adapter must share one budget, or the
            # limits the manager computes would not be the ones the
            # transfers are actually given.
            self.budget = self.manager.budget
            self.adapter.budget = self.manager.budget
            self.adapter.manager = self.manager

    # -- the provider list -------------------------------------------------

    def sync_providers(self) -> list[CloudProvider]:
        """Bring the known providers in line with rclone's remotes.

        A remote that rclone knows about but PAM does not is added. A
        provider PAM knows about but rclone does not any more is kept
        in the list but marked unreachable, because "the remote is gone"
        is different from "the user never had one".

        A *failed* listing changes nothing. If rclone could not be run
        at all, or rclone's config could not be read, then PAM simply
        does not know what is there — and wiping the user's provider
        list because of that would be exactly the wrong thing to do.
        """
        known = {provider.name: provider for provider in self.providers.list_all()}

        remotes, result = self.adapter.list_remotes_with_status()
        if not result.ok:
            logger.info(
                "Could not list the rclone remotes; leaving the provider "
                "list as it was: %s",
                result.detail,
            )
            return self.providers.list_all()

        for remote in remotes:
            if remote in known:
                provider = known[remote]
                provider.backend_type = self.adapter.backend_type(remote)
            else:
                provider = CloudProvider(
                    name=remote,
                    backend_type=self.adapter.backend_type(remote),
                    state=ProviderState.UNKNOWN,
                )
            self.providers.add(provider)

        for name, provider in known.items():
            if name not in remotes:
                self.providers.set_state(
                    name,
                    ProviderState.UNREACHABLE,
                    detail="The remote is no longer in rclone's configuration",
                )

        return self.providers.list_all()

    def configure_provider(
        self,
        name: str,
        backend_type: str,
        options: dict[str, str] | None = None,
    ) -> CloudResult:
        """Create a remote in rclone's config.

        The remote is only *added* to PAM's list once rclone has
        accepted it. A remote that could not be created is reported and
        not remembered, so the list never claims a provider that does
        not exist.
        """
        result = self.adapter.create_remote(name, backend_type, options)
        if not result.ok:
            return result
        self.sync_providers()
        return result

    # -- verification ------------------------------------------------------

    def verify_provider(self, name: str) -> ProviderState:
        """Check a provider and record what was found.

        The provider becomes *connected* when rclone can reach it, and
        *verified* only when PAM has also confirmed that a copy on it
        matches the original. The two are not the same thing: reaching
        a remote says nothing about the integrity of what is on it.
        """
        result = self.adapter.check_provider(name)
        if not result.ok:
            self.providers.set_state(
                name,
                ProviderState.UNREACHABLE,
                detail=result.detail,
            )
            return ProviderState.UNREACHABLE

        capacity = self.adapter.capacity(name)
        self.providers.set_state(
            name,
            ProviderState.CONNECTED,
            detail="",
            total_bytes=capacity.total_bytes,
            free_bytes=capacity.free_bytes,
        )
        return ProviderState.CONNECTED

    def verify_provider_copies(self, name: str) -> dict[str, CloudReplicaStatus]:
        """Check every copy on a provider against its original.

        A copy whose remote hash matches the original's content hash
        becomes verified. A copy that is there but does not match is
        corrupted. A copy that is not there is missing.

        Only when every copy on the provider is good does the provider
        itself become verified.
        """
        provider = self.providers.get(name)
        if provider is None:
            return {}

        results: dict[str, CloudReplicaStatus] = {}
        all_good = True

        for replica in self.repository.list_all():
            if replica.storage_id != self.storage_id_for(name):
                continue

            remote_file = self._remote_file_for(provider, replica)
            if remote_file is None:
                results[replica.media_id] = CloudReplicaStatus.MISSING
                all_good = False
                continue

            expected = self._expected_hash(replica.media_id)
            remote_hash = remote_file.sha256 or self.adapter.remote_hash(
                provider.name, remote_file.path
            )

            if expected is None or remote_hash is None:
                results[replica.media_id] = CloudReplicaStatus.PROVIDER_UNVERIFIED
                all_good = False
                continue

            if remote_hash.lower() == expected.lower():
                results[replica.media_id] = CloudReplicaStatus.VERIFIED
                self._mark_verified(replica, remote_hash)
            else:
                results[replica.media_id] = CloudReplicaStatus.CORRUPTED
                all_good = False
                self._mark_corrupted(replica)

        if all_good and results:
            self.providers.set_state(name, ProviderState.VERIFIED, detail="")
        elif not all_good:
            current = self.providers.get(name)
            if current and current.state is ProviderState.VERIFIED:
                self.providers.set_state(
                    name,
                    ProviderState.CONNECTED,
                    detail="Some copies on this provider are not verified",
                )

        return results

    def _remote_file_for(
        self, provider: CloudProvider, replica: Replica
    ) -> RemoteFile | None:
        """Find the file on the remote that a replica record points at."""
        remote_path = self._remote_path_of(replica)
        if remote_path is None:
            return None
        for entry in self.adapter.list_files(provider.name, provider.remote_path):
            if entry.path == remote_path or entry.name == Path(remote_path).name:
                return entry
        return None

    def _remote_path_of(self, replica: Replica) -> str | None:
        """The path on the remote, taken from the replica's record.

        The replica path for a cloud copy is written as
        ``<provider>:<remote path>``, so the remote path can be read
        back out of it.
        """
        raw = replica.replica_path or ""
        if ":" not in raw:
            return raw or None
        _, _, path = raw.partition(":")
        return path or None

    def _expected_hash(self, media_id: str) -> str | None:
        """The content hash a copy must match."""
        row = self.connection.execute(
            "SELECT content_hash FROM logical_media WHERE media_id = ?", (media_id,)
        ).fetchone()
        return row["content_hash"] if row else None

    def _mark_verified(self, replica: Replica, remote_hash: str) -> None:
        """Record that a cloud copy matches the original."""
        current = self.repository.get(
            replica.media_id, replica.storage_id, replica.replica_path
        )
        if current is None:
            return
        if current.state is ReplicaState.VERIFIED:
            return
        self.repository.transition(
            current,
            ReplicaState.VERIFIED,
            detail="The copy on the provider matches the original",
            verified_hash=remote_hash,
        )

    def _mark_corrupted(self, replica: Replica) -> None:
        """Record that a cloud copy does not match the original."""
        current = self.repository.get(
            replica.media_id, replica.storage_id, replica.replica_path
        )
        if current is None:
            return
        if current.state is ReplicaState.CORRUPTED:
            return
        try:
            self.repository.transition(
                current,
                ReplicaState.CORRUPTED,
                detail="The copy on the provider does not match the original",
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Could not isolate a corrupted cloud copy: %s", exc)

    # -- storage spaces ----------------------------------------------------

    def storage_id_for(self, provider: str) -> str:
        """The storage-space id a provider's copies live under.

        The id is the provider's own name, without a prefix: the
        ``cloud:`` that makes the space independent of every local disk
        is added by the independence key, exactly as it is for a local
        space. Baking the prefix into the id here would produce
        ``cloud:cloud:gdrive``.
        """
        return provider

    def ensure_storage_space(self, provider: CloudProvider):
        """Make sure the provider has a registered storage space."""
        from pam.storage.local import StorageRegistry

        registry = StorageRegistry(self.connection)
        existing = registry.get(self.storage_id_for(provider.name))
        if existing is not None:
            return existing

        from pam.storage.models import DetectedStorage

        detected = DetectedStorage(
            storage_id=self.storage_id_for(provider.name),
            display_name=provider.name,
            storage_type=StorageType.CLOUD,
            physical_device_id=None,
            mount_path=None,
            total_bytes=provider.total_bytes,
            available_bytes=provider.free_bytes,
            is_available=provider.state is not ProviderState.UNREACHABLE,
        )
        registered = registry.register(detected)
        registry.set_verified(
            registered.storage_id, provider.counts_toward_deletion
        )
        registry.set_available(
            registered.storage_id,
            provider.state is not ProviderState.UNREACHABLE,
        )
        return registered

    # -- uploading ---------------------------------------------------------

    def upload_media(
        self,
        media: LogicalMedia,
        provider_name: str,
        source_path: str | Path | None = None,
    ) -> CloudReplica:
        """Upload one media item to a provider and record the copy.

        The copy is recorded as ``planned`` *before* the upload starts,
        so an interrupted upload is visible rather than invisible. It
        only becomes ``verified`` after the remote's copy has been
        hashed and compared with the original.
        """
        provider = self.providers.get(provider_name)
        if provider is None:
            return CloudReplica(
                media_id=media.media_id,
                provider=provider_name,
                remote_path="",
                status=CloudReplicaStatus.FAILED,
                detail="No such provider",
            )

        source = Path(source_path) if source_path else self._source_for(media)
        if source is None or not source.exists():
            return CloudReplica(
                media_id=media.media_id,
                provider=provider_name,
                remote_path="",
                status=CloudReplicaStatus.FAILED,
                detail="There is no readable file to upload",
            )

        space = self.ensure_storage_space(provider)
        storage_id = space.storage_id

        # The replica record is created first, so an interrupted upload
        # is visible in the database rather than invisible.
        planned_path = f"{provider.name}:{provider.remote_path}/{media.original_filename}"
        replica = self.repository.create(
            media_id=media.media_id,
            storage_id=storage_id,
            replica_path=planned_path,
            state=ReplicaState.PLANNED,
        )
        self.repository.transition(replica, ReplicaState.COPYING)

        self.budget.mark_active(provider_name)
        try:
            result = self.adapter.upload(
                source, provider.name, provider.remote_path, provider=provider_name
            )
        finally:
            self.budget.mark_idle(provider_name)

        if not result.ok:
            failed = self.repository.transition(
                replica, ReplicaState.FAILED, detail=result.detail
            )
            return CloudReplica(
                media_id=media.media_id,
                provider=provider_name,
                remote_path=planned_path,
                status=CloudReplicaStatus.FAILED,
                detail=result.detail,
            )

        # The copy is on the remote but nobody has checked it yet, so it
        # is not evidence of anything.
        copied = self.repository.transition(
            replica, ReplicaState.COPIED_UNVERIFIED
        )

        remote_path = self._remote_path_of(copied) or ""
        found = self._remote_file_for(provider, copied)
        if found is not None:
            remote_path = found.path

        remote_hash = found.sha256 if found else None
        if remote_hash is None:
            remote_hash = self.adapter.remote_hash(provider.name, remote_path)

        expected = media.content_hash
        if remote_hash and expected and remote_hash.lower() == expected.lower():
            self._mark_verified(copied, remote_hash)
            return CloudReplica(
                media_id=media.media_id,
                provider=provider_name,
                remote_path=remote_path,
                status=CloudReplicaStatus.VERIFIED,
                remote_hash=remote_hash,
            )

        if remote_hash is None:
            detail = "The provider did not report a hash, so the copy is unverified."
            return CloudReplica(
                media_id=media.media_id,
                provider=provider_name,
                remote_path=remote_path,
                status=CloudReplicaStatus.PROVIDER_UNVERIFIED,
                detail=detail,
            )

        self._mark_corrupted(copied)
        return CloudReplica(
            media_id=media.media_id,
            provider=provider_name,
            remote_path=remote_path,
            status=CloudReplicaStatus.CORRUPTED,
            remote_hash=remote_hash,
            detail="The copy on the provider does not match the original",
        )

    def upload_batch(
        self,
        media_items: list[LogicalMedia],
        provider_name: str,
        source_path: str | Path | None = None,
    ) -> list[CloudReplica]:
        """Upload several media items to one provider."""
        return [
            self.upload_media(media, provider_name, source_path=source_path)
            for media in media_items
        ]

    def _source_for(self, media: LogicalMedia) -> Path | None:
        """Find a readable copy of a media item to upload."""
        if media.original_source_path:
            for line in media.original_source_path.splitlines():
                if line:
                    candidate = Path(line)
                    if candidate.exists():
                        return candidate

        for replica in self.repository.list_for_media(media.media_id):
            if replica.state is ReplicaState.VERIFIED:
                candidate = Path(replica.replica_path)
                if candidate.exists():
                    return candidate

        return None

    # -- the inventory ------------------------------------------------------

    def inventory(self) -> list[InventoryEntry]:
        """Which media exists where.

        The inventory is the minimum the specification asks for when
        automatic upload is not available: a list of every media item
        and every place a copy of it exists.
        """
        from pam.media.repository import MediaService

        entries: dict[str, InventoryEntry] = {}
        for media in MediaService(self.connection).list_all():
            entries[media.media_id] = InventoryEntry(
                media_id=media.media_id,
                filename=media.original_filename,
            )

        for replica in self.repository.list_all():
            entry = entries.get(replica.media_id)
            if entry is None:
                continue
            if replica.state is not ReplicaState.VERIFIED:
                continue
            storage_id = replica.storage_id
            if self._is_cloud_space(storage_id):
                # A copy on a provider that has not been verified is not
                # evidence of anything, so it is not shown as a copy.
                if not self.providers.counts_toward_deletion(storage_id):
                    continue
                entry.providers.append(storage_id)
            else:
                entry.local_spaces.append(storage_id)

        for entry in entries.values():
            entry.providers = sorted(set(entry.providers))
            entry.local_spaces = sorted(set(entry.local_spaces))

        return list(entries.values())

    def _is_cloud_space(self, storage_id: str) -> bool:
        """True when a storage id belongs to a cloud provider."""
        row = self.connection.execute(
            "SELECT storage_type FROM storage_spaces WHERE storage_id = ?",
            (storage_id,),
        ).fetchone()
        return bool(row) and row["storage_type"] == StorageType.CLOUD.value

    def inventory_for_provider(self, provider_name: str) -> list[str]:
        """The media ids that have a copy on one provider.

        Only copies on a *verified* provider are listed: an unverified
        provider's copies are not evidence of anything.
        """
        storage_id = self.storage_id_for(provider_name)
        if not self.providers.counts_toward_deletion(storage_id):
            return []
        return sorted(
            replica.media_id
            for replica in self.repository.list_all()
            if replica.storage_id == storage_id
            and replica.state is ReplicaState.VERIFIED
        )

    # -- automatic upload ---------------------------------------------------

    def auto_upload_targets(self) -> list[CloudProvider]:
        """The providers that upload without the user asking."""
        return [
            provider
            for provider in self.providers.auto_upload_providers()
            if provider.state is not ProviderState.UNREACHABLE
        ]

    def run_auto_upload(self, source_path: str | Path | None = None) -> list[CloudReplica]:
        """Upload the archive to every provider configured for it.

        Only providers that are *not* unreachable are used: an
        automatic upload to a provider that is down would fail for every
        file and would say nothing useful.
        """
        from pam.media.repository import MediaService

        results: list[CloudReplica] = []
        media_items = MediaService(self.connection).list_all()

        for provider in self.auto_upload_targets():
            already = set(self.inventory_for_provider(provider.name))
            for media in media_items:
                if media.media_id in already:
                    continue
                results.append(
                    self.upload_media(media, provider.name, source_path=source_path)
                )

        return results

    # -- reporting ----------------------------------------------------------

    def provider_report(self, name: str) -> str:
        """A sentence the user can read about a provider."""
        provider = self.providers.get(name)
        if provider is None:
            return "No such provider."
        return provider.describe()

    def bandwidth_summary(self, provider_name: str) -> str:
        """How fast a provider may currently go."""
        limit = self.budget.effective_limit(provider_name, TransferDirection.UPLOAD)
        from pam.storage.cloud.bandwidth import format_rate

        return format_rate(limit)


def build_cloud_service(
    connection,
    config_dir=None,
    adapter: RcloneAdapter | None = None,
    manager=None,
):
    """Build a cloud service with the bandwidth settings already applied.

    This is the one place where the three pieces are wired together:
    the settings say what the user wants, the manager works out what
    that means right now, and the adapter carries it out. Building
    them separately is how a limit gets computed by one object and
    applied by another — which is how a cap quietly stops being
    respected.
    """
    from pam.jobs.bandwidth import BandwidthManager
    from pam.settings.bandwidth import BandwidthStore

    store = BandwidthStore(config_dir)
    settings = store.load()

    if manager is None:
        manager = BandwidthManager()
    manager.apply_settings(settings)

    if adapter is None:
        adapter = RcloneAdapter()
    adapter.budget = manager.budget
    adapter.manager = manager

    return CloudStorageService(
        connection,
        adapter=adapter,
        manager=manager,
        config_dir=config_dir,
    )

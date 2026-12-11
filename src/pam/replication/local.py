"""Replicating media to local storage spaces.

This module drives the full lifecycle the plan asks for:

``planned`` → ``copying`` → ``copied_unverified`` → ``verified``

The order matters. A replica is only ever ``verified`` when its content has
been re-hashed and matched the logical media's hash. A copy that failed is
marked ``failed``, not left in a half-state, so the archive never counts a
copy it has not proven.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from pam.media.filenames import archive_relative_path, unique_filename
from pam.media.models import LogicalMedia
from pam.replication.copier import CopyError, copy_file
from pam.replication.models import Replica, VerificationResult
from pam.replication.repository import ReplicaRepository
from pam.replication.state_machine import ReplicaState
from pam.replication.verifier import ReplicaVerifier
from pam.storage.local import StorageRegistry, default_pam_root
from pam.storage.models import RegisteredStorage, StorageType

logger = logging.getLogger(__name__)


@dataclass
class ReplicationOutcome:
    """What replicating one media item to one space achieved."""

    media_id: str
    storage_id: str
    replica_path: str
    state: ReplicaState
    copied: bool = False
    verified: bool = False
    detail: str | None = None

    @property
    def succeeded(self) -> bool:
        """True when the replica exists and has been verified."""
        return self.verified


@dataclass
class BatchOutcome:
    """What replicating one media item to every selected space achieved."""

    media_id: str
    outcomes: list[ReplicationOutcome] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def verified_count(self) -> int:
        return sum(1 for o in self.outcomes if o.verified)

    @property
    def failed_count(self) -> int:
        return sum(1 for o in self.outcomes if o.state is ReplicaState.FAILED)

    @property
    def all_verified(self) -> bool:
        """True when every selected space holds a verified copy."""
        return bool(self.outcomes) and self.verified_count == len(self.outcomes)

    @property
    def succeeded(self) -> bool:
        return self.failed_count == 0 and self.all_verified


class LocalReplicator:
    """Copies media to selected local storage spaces and verifies each copy."""

    def __init__(
        self,
        connection,
        registry: StorageRegistry | None = None,
        repository: ReplicaRepository | None = None,
        verifier: ReplicaVerifier | None = None,
    ):
        self.connection = connection
        self.registry = registry or StorageRegistry(connection)
        self.repository = repository or ReplicaRepository(connection)
        self.verifier = verifier or ReplicaVerifier()

    # -- choosing spaces -------------------------------------------------

    def selected_spaces(self) -> list[RegisteredStorage]:
        """The local storage spaces the user has selected.

        Cloud spaces are not handled here: this replicator copies to local
        disks, and a cloud copy goes through the cloud adapter instead.
        """
        return [
            space for space in self.registry.list_selected()
            if space.storage_type is StorageType.LOCAL
        ]

    # -- where a replica goes --------------------------------------------

    def destination_for(
        self, media: LogicalMedia, space: RegisteredStorage
    ) -> Path:
        """Where a media item should be written in a storage space.

        The archive keeps files under ``PAM/Media/<Image|Video>``, and the
        filename is made unique so an existing file is never overwritten.
        """
        root = default_pam_root(space)
        relative = archive_relative_path(media)
        directory = root / relative.parent
        name = unique_filename(
            relative.name,
            existing_paths={entry.name for entry in directory.iterdir()}
            if directory.is_dir() else set(),
        )
        return directory / name

    # -- one copy --------------------------------------------------------

    def replicate_to_space(
        self,
        media: LogicalMedia,
        space: RegisteredStorage,
        source_path: str | Path | None = None,
        verify: bool = True,
    ) -> ReplicationOutcome:
        """Copy one media item to one storage space and verify the copy.

        The replica record is created in the ``planned`` state *before* the
        copy starts, so an interrupted copy is visible in the database
        rather than invisible.
        """
        source = Path(source_path) if source_path else self._source_for(media)
        if source is None or not source.exists():
            message = f"No readable source for media {media.media_id}"
            logger.error(message)
            return ReplicationOutcome(
                media_id=media.media_id,
                storage_id=space.storage_id,
                replica_path="",
                state=ReplicaState.FAILED,
                detail=message,
            )

        destination = self.destination_for(media, space)

        # The record is created first, in the planned state.
        replica = self.repository.create(
            media_id=media.media_id,
            storage_id=space.storage_id,
            replica_path=str(destination),
            state=ReplicaState.PLANNED,
        )

        replica = self.repository.transition(replica, ReplicaState.COPYING)

        try:
            copy_file(source, destination)
        except CopyError as exc:
            logger.error("Copy failed for %s: %s", media.media_id, exc)
            failed = self.repository.transition(
                replica, ReplicaState.FAILED, detail=str(exc)
            )
            return ReplicationOutcome(
                media_id=media.media_id,
                storage_id=space.storage_id,
                replica_path=str(destination),
                state=failed.state,
                detail=str(exc),
            )

        replica = self.repository.transition(
            replica, ReplicaState.COPIED_UNVERIFIED
        )

        if not verify:
            return ReplicationOutcome(
                media_id=media.media_id,
                storage_id=space.storage_id,
                replica_path=str(destination),
                state=replica.state,
                copied=True,
            )

        result = self.verifier.verify(replica, media.content_hash)
        updated = self.repository.apply_verification(replica, result)

        if updated.state is not ReplicaState.VERIFIED:
            return ReplicationOutcome(
                media_id=media.media_id,
                storage_id=space.storage_id,
                replica_path=str(destination),
                state=updated.state,
                copied=True,
                detail=result.detail,
            )

        return ReplicationOutcome(
            media_id=media.media_id,
            storage_id=space.storage_id,
            replica_path=str(destination),
            state=updated.state,
            copied=True,
            verified=True,
        )

    # -- every selected space -------------------------------------------

    def replicate(
        self,
        media: LogicalMedia,
        source_path: str | Path | None = None,
        verify: bool = True,
        spaces: list[RegisteredStorage] | None = None,
    ) -> BatchOutcome:
        """Copy one media item to every selected local storage space."""
        targets = spaces if spaces is not None else self.selected_spaces()
        result = BatchOutcome(media_id=media.media_id)

        for space in targets:
            outcome = self.replicate_to_space(
                media, space, source_path=source_path, verify=verify
            )
            result.outcomes.append(outcome)
            if outcome.state is ReplicaState.FAILED:
                result.errors.append(
                    f"{space.display_name}: {outcome.detail or 'copy failed'}"
                )

        logger.info(
            "Replicated %s to %d space(s): %d verified, %d failed",
            media.media_id,
            len(result.outcomes),
            result.verified_count,
            result.failed_count,
        )
        return result

    # -- helpers ---------------------------------------------------------

    def _source_for(self, media: LogicalMedia) -> Path | None:
        """Find a readable copy of a media item to replicate from.

        The original source path is preferred, but a replica that already
        exists is a valid source too, which is how a second copy can be
        made when the original has gone.
        """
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

    def verify_existing(
        self, media: LogicalMedia, space: RegisteredStorage
    ) -> ReplicationOutcome:
        """Verify a copy that is already on a storage space."""
        replicas = [
            r for r in self.repository.list_for_media(media.media_id)
            if r.storage_id == space.storage_id
        ]
        if not replicas:
            return ReplicationOutcome(
                media_id=media.media_id,
                storage_id=space.storage_id,
                replica_path="",
                state=ReplicaState.MISSING,
                detail="No replica record for this storage space",
            )

        replica = replicas[0]
        result = self.verifier.verify(replica, media.content_hash)
        updated = self.repository.apply_verification(replica, result)
        return ReplicationOutcome(
            media_id=media.media_id,
            storage_id=space.storage_id,
            replica_path=replica.replica_path,
            state=updated.state,
            verified=updated.state is ReplicaState.VERIFIED,
            detail=result.detail,
        )

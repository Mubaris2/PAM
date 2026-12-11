"""Verifying replicas by re-hashing their contents."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from pam.media.hasher import HashingError, hash_file
from pam.replication.models import Replica, VerificationResult
from pam.replication.state_machine import ReplicaState

logger = logging.getLogger(__name__)


class ReplicaVerifier:
    """Checks that a replica's contents still match the logical media.

    Verification always re-reads the file. It never trusts a previously
    recorded state, because a file can change, rot, or disappear between
    checks.
    """

    def __init__(self, chunk_size: int = 1024 * 1024):
        self.chunk_size = chunk_size

    def verify(
        self,
        replica: Replica,
        expected_hash: str,
        progress: Callable[[int, int], None] | None = None,
    ) -> VerificationResult:
        """Verify one replica against the logical item's content hash.

        A missing file becomes ``missing``. A file whose hash differs
        becomes ``corrupted``. Only an exact match becomes ``verified``.
        """
        path = Path(replica.replica_path)

        if not path.exists():
            return VerificationResult(
                media_id=replica.media_id,
                replica_path=replica.replica_path,
                state=ReplicaState.MISSING,
                expected_hash=expected_hash,
                actual_hash=None,
                detail="Replica file does not exist",
            )

        if not path.is_file():
            return VerificationResult(
                media_id=replica.media_id,
                replica_path=replica.replica_path,
                state=ReplicaState.CORRUPTED,
                expected_hash=expected_hash,
                actual_hash=None,
                detail="Replica path is not a regular file",
            )

        try:
            result = hash_file(path, chunk_size=self.chunk_size, progress=progress)
        except HashingError as exc:
            return VerificationResult(
                media_id=replica.media_id,
                replica_path=replica.replica_path,
                state=ReplicaState.FAILED,
                expected_hash=expected_hash,
                actual_hash=None,
                detail=str(exc),
            )

        if result.content_hash.lower() == expected_hash.lower():
            return VerificationResult(
                media_id=replica.media_id,
                replica_path=replica.replica_path,
                state=ReplicaState.VERIFIED,
                expected_hash=expected_hash,
                actual_hash=result.content_hash,
            )

        return VerificationResult(
            media_id=replica.media_id,
            replica_path=replica.replica_path,
            state=ReplicaState.CORRUPTED,
            expected_hash=expected_hash,
            actual_hash=result.content_hash,
            detail="Content hash does not match the logical media",
        )

    def verify_many(
        self,
        replicas: list[Replica],
        expected_hash: str,
        progress: Callable[[int, int], None] | None = None,
    ) -> list[VerificationResult]:
        """Verify several replicas, returning one result each."""
        return [self.verify(replica, expected_hash, progress) for replica in replicas]

    def check_file_matches(self, path: str | Path, expected_hash: str) -> bool:
        """True when a file's contents hash to the expected value."""
        try:
            result = hash_file(path, chunk_size=self.chunk_size)
        except HashingError:
            return False
        return result.content_hash.lower() == expected_hash.lower()

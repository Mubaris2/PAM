"""Content hashing for media files."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

DEFAULT_CHUNK_SIZE = 1024 * 1024
HASH_ALGORITHM = "sha256"

ProgressCallback = Callable[[int, int], None]


class HashingError(Exception):
    """Raised when a file cannot be hashed."""


@dataclass(frozen=True)
class HashResult:
    """The outcome of hashing one file."""

    path: Path
    content_hash: str
    algorithm: str
    size_bytes: int

    @property
    def short_hash(self) -> str:
        """A short form of the hash, handy for filenames and logs."""
        return self.content_hash[:16]


def hash_file(
    path: str | Path,
    algorithm: str = HASH_ALGORITHM,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    progress: ProgressCallback | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> HashResult:
    """Hash a file's contents.

    The file is read in chunks so a 50 GB video does not have to fit in
    memory. ``progress`` is called with ``(bytes_read, total_bytes)`` after
    each chunk, which lets a job report progress without blocking.

    ``should_cancel`` is checked between chunks so a long hash can be
    interrupted safely.
    """
    file_path = Path(path)
    if not file_path.exists():
        raise HashingError(f"File does not exist: {file_path}")
    if not file_path.is_file():
        raise HashingError(f"Not a regular file: {file_path}")

    try:
        digest = hashlib.new(algorithm)
    except ValueError as exc:
        raise HashingError(f"Unsupported hash algorithm: {algorithm}") from exc

    total = file_path.stat().st_size
    bytes_read = 0

    try:
        with open(file_path, "rb") as handle:
            while True:
                if should_cancel is not None and should_cancel():
                    raise HashingError(f"Hashing cancelled: {file_path}")
                chunk = handle.read(chunk_size)
                if not chunk:
                    break
                digest.update(chunk)
                bytes_read += len(chunk)
                if progress is not None:
                    progress(bytes_read, total)
    except OSError as exc:
        raise HashingError(f"Could not read {file_path}: {exc}") from exc

    return HashResult(
        path=file_path,
        content_hash=digest.hexdigest(),
        algorithm=algorithm,
        size_bytes=total,
    )


def hash_bytes(data: bytes, algorithm: str = HASH_ALGORITHM) -> str:
    """Hash an in-memory byte string."""
    digest = hashlib.new(algorithm)
    digest.update(data)
    return digest.hexdigest()


def hashes_match(left: str | None, right: str | None) -> bool:
    """Compare two hashes safely.

    Two missing hashes are *not* considered a match: an unknown hash must
    never be treated as verification evidence.
    """
    if not left or not right:
        return False
    return left.lower() == right.lower()


def file_is_readable(path: str | Path) -> bool:
    """True when the file exists and can be opened for reading."""
    try:
        with open(path, "rb"):
            return True
    except OSError:
        return False


def estimate_hash_time(size_bytes: int, throughput_mbps: float = 500.0) -> float:
    """Rough seconds needed to hash a file at a given throughput."""
    if throughput_mbps <= 0:
        return 0.0
    megabytes = size_bytes / (1024 * 1024)
    return megabytes / throughput_mbps


def free_space_bytes(path: str | Path) -> int:
    """Free space available on the filesystem holding ``path``."""
    try:
        stats = os.statvfs(path)
    except OSError:
        return 0
    return stats.f_bavail * stats.f_frsize

"""Copying media files to local storage spaces.

The copy is written to a temporary name and moved into place only once it is
complete. That matters for the safety rules: a crash in the middle of a copy
must never leave a file that looks finished but is not. The temporary file is
clearly a temporary file, so recovery can tell the difference between a
half-written copy and a real one.

Nothing here is ever deleted or overwritten. A file that already exists at
the destination is checked, not clobbered.
"""

from __future__ import annotations

import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

#: Suffix used for a copy that is still being written.
PARTIAL_SUFFIX = ".pam-partial"


class CopyError(Exception):
    """Raised when a copy cannot be completed."""


@dataclass(frozen=True)
class CopyResult:
    """The outcome of copying one file to one destination."""

    source: str
    destination: str
    copied: bool
    bytes_copied: int = 0
    detail: str | None = None

    @property
    def succeeded(self) -> bool:
        return self.copied


ProgressCallback = Callable[[int, int], None]


def partial_path_for(destination: str | Path) -> Path:
    """The temporary path a copy is written to."""
    target = Path(destination)
    return target.with_name(target.name + PARTIAL_SUFFIX)


def is_partial(path: str | Path) -> bool:
    """True when a path is a leftover temporary copy."""
    return Path(path).name.endswith(PARTIAL_SUFFIX)


def copy_file(
    source: str | Path,
    destination: str | Path,
    progress: ProgressCallback | None = None,
    overwrite: bool = False,
    chunk_size: int = 1024 * 1024,
) -> CopyResult:
    """Copy one file to a destination.

    The file is written under a temporary name and renamed into place when
    the copy is complete, so an interrupted copy can never be mistaken for a
    finished one. An existing destination file is never overwritten unless
    ``overwrite`` is set.
    """
    src = Path(source)
    dst = Path(destination)

    if not src.exists():
        raise CopyError(f"Source does not exist: {src}")
    if not src.is_file():
        raise CopyError(f"Source is not a regular file: {src}")

    if dst.exists() and not overwrite:
        raise CopyError(f"Destination already exists: {dst}")

    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CopyError(f"Could not create {dst.parent}: {exc}") from exc

    partial = partial_path_for(dst)
    total = src.stat().st_size
    copied = 0

    try:
        with open(src, "rb") as reader, open(partial, "wb") as writer:
            while True:
                chunk = reader.read(chunk_size)
                if not chunk:
                    break
                writer.write(chunk)
                copied += len(chunk)
                if progress is not None:
                    progress(copied, total)
            writer.flush()
            os.fsync(writer.fileno())
    except OSError as exc:
        # Leave no half-written temporary file behind.
        try:
            partial.unlink()
        except OSError:
            pass
        raise CopyError(f"Could not copy {src} to {dst}: {exc}") from exc

    try:
        os.replace(partial, dst)
    except OSError as exc:
        try:
            partial.unlink()
        except OSError:
            pass
        raise CopyError(f"Could not move the copy into place at {dst}: {exc}") from exc

    logger.info("Copied %s to %s (%d bytes)", src, dst, copied)
    return CopyResult(
        source=str(src),
        destination=str(dst),
        copied=True,
        bytes_copied=copied,
    )


def copy_tree(
    source_dir: str | Path,
    destination_dir: str | Path,
    progress: ProgressCallback | None = None,
) -> CopyResult:
    """Copy a whole directory, used when a source is a removable device."""
    src = Path(source_dir)
    dst = Path(destination_dir)
    if not src.is_dir():
        raise CopyError(f"Source is not a directory: {src}")

    copied = 0
    for path in sorted(src.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(src)
        target = dst / relative
        result = copy_file(path, target)
        copied += result.bytes_copied
        if progress is not None:
            progress(copied, 0)

    return CopyResult(
        source=str(src),
        destination=str(dst),
        copied=True,
        bytes_copied=copied,
    )


def clean_partial_files(directory: str | Path) -> list[str]:
    """Remove leftover temporary copies from a directory.

    This is only ever called on files PAM itself created and knows are
    incomplete. A real media file is never removed by this.
    """
    target = Path(directory)
    removed: list[str] = []
    if not target.is_dir():
        return removed
    for path in target.rglob(f"*{PARTIAL_SUFFIX}"):
        try:
            path.unlink()
            removed.append(str(path))
            logger.info("Removed leftover partial copy %s", path)
        except OSError as exc:
            logger.warning("Could not remove partial copy %s: %s", path, exc)
    return removed


def file_size(path: str | Path) -> int:
    """The size of a file in bytes, or 0 when it cannot be read."""
    try:
        return Path(path).stat().st_size
    except OSError:
        return 0


def free_space_bytes(path: str | Path) -> int:
    """Free space on the filesystem holding a path."""
    try:
        stats = os.statvfs(path)
        return stats.f_bavail * stats.f_frsize
    except OSError:
        return 0


def same_filesystem(first: str | Path, second: str | Path) -> bool:
    """True when two paths are on the same filesystem."""
    try:
        return os.stat(first).st_dev == os.stat(second).st_dev
    except OSError:
        return False


def shutil_available() -> bool:
    """True when shutil's helpers are usable (kept for clarity of intent)."""
    return hasattr(shutil, "copyfileobj")

"""Finding candidate media files.

Discovery is deliberately read-only: it looks at a directory or a device and
lists what is there. It never moves, copies, renames, or deletes anything.
The removable-device path resolves the device behind the mount so the source
can be identified by its filesystem UUID rather than by its mount point,
which changes between reboots.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from pam.ingestion.models import (
    DiscoveredFile,
    IngestionSource,
    SourceType,
    classify_file,
    new_source_id,
)
from pam.storage.discovery import DeviceResolver, SysfsDeviceResolver

logger = logging.getLogger(__name__)

#: Folders that never contain the user's own media.
SKIPPED_DIRECTORIES = frozenset({
    ".git", ".svn", ".hg", "__pycache__", ".cache", ".thumbnails",
    "@eaDir", ".Trash", ".Trash-1000", "$RECYCLE.BIN", "System Volume Information",
    "lost+found", ".Spotlight-V100", ".fseventsd",
})


@dataclass
class DiscoveryOptions:
    """How discovery should behave."""

    #: Follow symbolic links. Off by default: a link can point outside the
    #: chosen directory, which would quietly widen the scope of the import.
    follow_symlinks: bool = False

    #: How deep to descend. None means the whole tree.
    max_depth: int | None = None

    #: Include files whose type PAM does not support.
    include_unsupported: bool = False

    #: Only look at files at least this large.
    min_size_bytes: int = 0


class MediaDiscovery:
    """Finds candidate media files under a source."""

    def __init__(
        self,
        device_resolver: DeviceResolver | None = None,
        options: DiscoveryOptions | None = None,
    ):
        self.device_resolver = device_resolver or SysfsDeviceResolver()
        self.options = options or DiscoveryOptions()

    # -- sources ---------------------------------------------------------

    def describe_source(self, path: str | Path) -> IngestionSource:
        """Work out what kind of source a path is.

        A removable device is identified by the filesystem UUID of the
        filesystem behind it, so the same drive keeps the same identity
        across reboots even when its mount point changes.
        """
        target = Path(path)
        source_type = SourceType.DIRECTORY
        storage_id = None
        physical_device_id = None
        is_removable = False

        if target.is_file():
            source_type = SourceType.FILE
        else:
            info = self.device_resolver.resolve(target)
            if info is not None:
                storage_id = info.filesystem_uuid
                physical_device_id = info.physical_device_id
                is_removable = info.is_removable
                if is_removable:
                    source_type = SourceType.REMOVABLE

        return IngestionSource(
            source_id=new_source_id(),
            source_path=str(target),
            source_type=source_type,
            physical_device_id=physical_device_id,
            storage_id=storage_id,
            is_removable=is_removable,
        )

    # -- discovery -------------------------------------------------------

    def discover(self, source: IngestionSource) -> list[DiscoveredFile]:
        """List the candidate media files under a source."""
        target = Path(source.source_path)

        if target.is_file():
            found = self._describe(target)
            return [found] if found else []

        if not target.is_dir():
            logger.warning("Ingestion source is not a directory: %s", target)
            return []

        results: list[DiscoveredFile] = []
        for path in self._walk(target):
            described = self._describe(path)
            if described is not None:
                results.append(described)
        return results

    def _walk(self, root: Path) -> list[Path]:
        """Every file under a directory, honouring the options."""
        results: list[Path] = []
        max_depth = self.options.max_depth

        for dirpath, dirnames, filenames in os.walk(
            root, followlinks=self.options.follow_symlinks
        ):
            current = Path(dirpath)
            depth = len(current.relative_to(root).parts)

            # Prune hidden and system folders in place so os.walk does not
            # descend into them.
            dirnames[:] = [
                d for d in dirnames
                if d not in SKIPPED_DIRECTORIES and not d.startswith(".")
            ]

            if max_depth is not None and depth >= max_depth:
                dirnames[:] = []

            for name in filenames:
                path = current / name
                if path.name.startswith("."):
                    continue
                if not self.options.follow_symlinks and path.is_symlink():
                    continue
                results.append(path)

        return sorted(results)

    def _describe(self, path: Path) -> DiscoveredFile | None:
        """Turn a path into a discovered file, or None when it is not one."""
        try:
            if not path.is_file():
                return None
            stats = path.stat()
        except OSError as exc:
            logger.debug("Could not stat %s: %s", path, exc)
            return None

        if stats.st_size < self.options.min_size_bytes:
            return None

        media_type = classify_file(path)
        if media_type.name == "UNSUPPORTED" and not self.options.include_unsupported:
            return None

        from datetime import datetime, timezone

        modified = datetime.fromtimestamp(
            stats.st_mtime, tz=timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

        return DiscoveredFile(
            path=str(path),
            size_bytes=stats.st_size,
            media_type=media_type,
            modified_at=modified,
        )

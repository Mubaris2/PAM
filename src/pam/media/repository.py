"""Repository helpers for logical media items."""

from __future__ import annotations

import uuid
from pathlib import Path

from pam.media.filenames import unique_filename
from pam.media.models import (
    LogicalMedia,
    MediaRepository,
    classify_media,
)


def new_media_id() -> str:
    """Generate a stable, unique id for a logical media item.

    The id is generated once and never changes. Renaming a file or moving
    it to another storage space does not alter it.
    """
    return f"media-{uuid.uuid4().hex}"


class MediaService:
    """High level operations for ingesting content into the archive."""

    def __init__(self, connection):
        self.connection = connection
        self.repository = MediaRepository(connection)

    def register_file(
        self,
        path: str | Path,
        content_hash: str,
        size_bytes: int | None = None,
    ) -> tuple[LogicalMedia, bool]:
        """Register a file's content as a logical media item.

        Returns the logical item and whether it was newly created. When the
        content already exists, the existing item is returned and the new
        source path is recorded as an additional reference. This is how
        duplicate content becomes one logical item with multiple replicas.
        """
        file_path = Path(path)
        filename = file_path.name

        if size_bytes is None:
            try:
                size_bytes = file_path.stat().st_size
            except OSError:
                size_bytes = None

        media, created = self.repository.get_or_create(
            media_id=new_media_id(),
            content_hash=content_hash,
            original_filename=filename,
            original_source_path=str(file_path),
            # Classify from the filename. Passing UNSUPPORTED here would
            # make a real image land in the unsupported archive folder.
            media_type=classify_media(filename),
            size_bytes=size_bytes,
        )
        if not created:
            self.repository.add_source_reference(media.media_id, str(file_path))
            # Re-read so the caller sees the updated source list rather
            # than the stale row captured before the reference was added.
            refreshed = self.repository.get(media.media_id)
            if refreshed is not None:
                media = refreshed
        return media, created

    def find_by_hash(self, content_hash: str) -> LogicalMedia | None:
        """Find the logical item for a content hash."""
        return self.repository.get_by_hash(content_hash)

    def list_all(self) -> list[LogicalMedia]:
        return self.repository.list_all()

    def count(self) -> int:
        return self.repository.count()

    def unique_name_for(
        self, media: LogicalMedia, destination_dir: str | Path
    ) -> str:
        """A collision-free filename for a media item in a directory."""
        target = Path(destination_dir)
        existing = {entry.name for entry in target.iterdir()} if target.is_dir() else set()
        return unique_filename(media.original_filename or media.media_id, existing_paths=existing)

    def sources_for(self, media: LogicalMedia) -> list[str]:
        """Every source path this content was found at."""
        raw = media.original_source_path or ""
        return [line for line in raw.splitlines() if line]

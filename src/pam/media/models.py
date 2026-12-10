"""Models for logical media items."""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path


class MediaType(str, enum.Enum):
    """Classification of a media item.

    ``UNSUPPORTED`` is used for files PAM keeps but does not put through the
    photo/video metadata and preview pipeline.
    """

    IMAGE = "image"
    VIDEO = "video"
    UNSUPPORTED = "unsupported"


# Extensions treated as images. Kept deliberately small and conservative:
# a wrong classification would send a file into the wrong pipeline.
IMAGE_EXTENSIONS = frozenset({
    ".jpg", ".jpeg", ".jpe", ".png", ".gif", ".bmp", ".tif", ".tiff",
    ".webp", ".heic", ".heif", ".avif", ".jfif", ".ppm", ".pgm", ".pbm",
})

# Extensions treated as videos.
VIDEO_EXTENSIONS = frozenset({
    ".mp4", ".m4v", ".mov", ".avi", ".mkv", ".webm", ".wmv", ".flv",
    ".mpg", ".mpeg", ".mts", ".m2ts", ".3gp", ".3g2", ".ogv", ".asf",
    ".rm", ".rmvb", ".vob", ".divx", ".f4v", ".mxf",
})

_UNSAFE_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def utc_now() -> str:
    """Current UTC time as an ISO-8601 string with a ``Z`` suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def classify_media(filename: str | Path) -> MediaType:
    """Classify a file by its extension."""
    suffix = Path(filename).suffix.lower()
    if suffix in IMAGE_EXTENSIONS:
        return MediaType.IMAGE
    if suffix in VIDEO_EXTENSIONS:
        return MediaType.VIDEO
    return MediaType.UNSUPPORTED


def sanitize_filename(name: str, fallback: str = "media") -> str:
    """Strip characters that are unsafe in a filename.

    The original filename is always kept in the database, so this only
    affects the name used on disk.
    """
    cleaned = _UNSAFE_CHARS.sub("_", name).strip().strip(".")
    if not cleaned:
        return fallback
    return cleaned


@dataclass(frozen=True)
class LogicalMedia:
    """A logical media item, identified by its content.

    Two files with identical content share one logical item no matter where
    they came from. Physical copies live in the replica table.
    """

    media_id: str
    content_hash: str
    content_hash_algorithm: str = "sha256"
    original_filename: str = ""
    original_source_path: str | None = None
    media_type: MediaType = MediaType.UNSUPPORTED
    size_bytes: int | None = None
    ingested_at: str = field(default_factory=utc_now)
    deleted_at: str | None = None

    @property
    def extension(self) -> str:
        """The file extension of the original filename, including the dot."""
        return Path(self.original_filename).suffix.lower()

    @property
    def stem(self) -> str:
        """The original filename without its extension."""
        return Path(self.original_filename).stem

    def display_name(self) -> str:
        """Name shown to the user."""
        return self.original_filename or self.media_id


@dataclass(frozen=True)
class FilenameCollision:
    """Details of a filename that would overwrite an existing file."""

    filename: str
    existing_path: str
    media_id: str | None


@dataclass
class MediaRepository:
    """Data access for logical media items.

    The ``content_hash`` uniqueness is enforced by the database, so a
    duplicate can never be inserted even if two callers race.
    """

    connection: object

    def get_by_hash(self, content_hash: str) -> LogicalMedia | None:
        """Find the logical item for a content hash, if it exists."""
        row = self.connection.execute(  # type: ignore[attr-defined]
            "SELECT * FROM logical_media WHERE content_hash = ?", (content_hash,)
        ).fetchone()
        return self._to_media(row) if row else None

    def get(self, media_id: str) -> LogicalMedia | None:
        """Find a logical item by its media id."""
        row = self.connection.execute(  # type: ignore[attr-defined]
            "SELECT * FROM logical_media WHERE media_id = ?", (media_id,)
        ).fetchone()
        return self._to_media(row) if row else None

    def list_all(self, include_deleted: bool = False) -> list[LogicalMedia]:
        """List logical items, newest first."""
        sql = "SELECT * FROM logical_media"
        if not include_deleted:
            sql += " WHERE deleted_at IS NULL"
        sql += " ORDER BY ingested_at DESC, media_id"
        rows = self.connection.execute(sql).fetchall()  # type: ignore[attr-defined]
        return [self._to_media(row) for row in rows]

    def find_duplicate(self, content_hash: str) -> LogicalMedia | None:
        """Return the existing item with this content, if any.

        This is the duplicate check: identical content is one logical item
        with many replicas, not many logical items.
        """
        return self.get_by_hash(content_hash)

    def create(
        self,
        media_id: str,
        content_hash: str,
        original_filename: str,
        original_source_path: str | None = None,
        media_type: MediaType | None = None,
        size_bytes: int | None = None,
        content_hash_algorithm: str = "sha256",
    ) -> LogicalMedia:
        """Create a logical media item.

        Raises ``sqlite3.IntegrityError`` if the content hash is already
        present. Use :meth:`get_or_create` when a duplicate should simply
        resolve to the existing item.
        """
        resolved_type = media_type or classify_media(original_filename)
        self.connection.execute(  # type: ignore[attr-defined]
            "INSERT INTO logical_media (media_id, content_hash, "
            "content_hash_algorithm, original_filename, original_source_path, "
            "media_type, size_bytes) VALUES (?,?,?,?,?,?,?)",
            (
                media_id,
                content_hash,
                content_hash_algorithm,
                original_filename,
                original_source_path,
                resolved_type.value,
                size_bytes,
            ),
        )
        self.connection.commit()  # type: ignore[attr-defined]
        created = self.get(media_id)
        assert created is not None
        return created

    def get_or_create(
        self,
        media_id: str,
        content_hash: str,
        original_filename: str,
        original_source_path: str | None = None,
        media_type: MediaType | None = None,
        size_bytes: int | None = None,
        content_hash_algorithm: str = "sha256",
    ) -> tuple[LogicalMedia, bool]:
        """Return the logical item for this content, creating it if needed.

        The second element of the tuple is ``True`` when a new item was
        created and ``False`` when an existing duplicate was found.
        """
        existing = self.get_by_hash(content_hash)
        if existing is not None:
            return existing, False
        created = self.create(
            media_id=media_id,
            content_hash=content_hash,
            original_filename=original_filename,
            original_source_path=original_source_path,
            media_type=media_type,
            size_bytes=size_bytes,
            content_hash_algorithm=content_hash_algorithm,
        )
        return created, True

    def add_source_reference(self, media_id: str, source_path: str) -> None:
        """Record an additional place this content was found.

        The first source seen is kept as the original; later ones are
        appended so duplicates from other folders are not lost.
        """
        row = self.connection.execute(  # type: ignore[attr-defined]
            "SELECT original_source_path FROM logical_media WHERE media_id = ?",
            (media_id,),
        ).fetchone()
        if row is None:
            return
        existing = row["original_source_path"] or ""
        if source_path in existing.splitlines():
            return
        combined = f"{existing}\n{source_path}" if existing else source_path
        self.connection.execute(  # type: ignore[attr-defined]
            "UPDATE logical_media SET original_source_path = ? WHERE media_id = ?",
            (combined, media_id),
        )
        self.connection.commit()  # type: ignore[attr-defined]

    def mark_deleted(self, media_id: str) -> None:
        self.connection.execute(  # type: ignore[attr-defined]
            "UPDATE logical_media SET deleted_at = ? WHERE media_id = ?",
            (utc_now(), media_id),
        )
        self.connection.commit()  # type: ignore[attr-defined]

    def count(self) -> int:
        row = self.connection.execute(  # type: ignore[attr-defined]
            "SELECT COUNT(*) AS n FROM logical_media WHERE deleted_at IS NULL"
        ).fetchone()
        return int(row["n"])

    @staticmethod
    def _to_media(row: object) -> LogicalMedia:
        return LogicalMedia(
            media_id=row["media_id"],  # type: ignore[index]
            content_hash=row["content_hash"],  # type: ignore[index]
            content_hash_algorithm=row["content_hash_algorithm"],  # type: ignore[index]
            original_filename=row["original_filename"],  # type: ignore[index]
            original_source_path=row["original_source_path"],  # type: ignore[index]
            media_type=MediaType(row["media_type"]),  # type: ignore[index]
            size_bytes=row["size_bytes"],  # type: ignore[index]
            ingested_at=row["ingested_at"],  # type: ignore[index]
            deleted_at=row["deleted_at"],  # type: ignore[index]
        )

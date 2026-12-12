"""Where thumbnails live.

The cache is a plain directory of files, and the filename *is* the
key: the media id and the size are both in the name, so a thumbnail
for a different size can never be mistaken for this one.

Two decisions matter here:

* **Thumbnails live in the cache directory, not the data directory.**
  They can always be regenerated from the media, so treating them as
  disposable is correct — and it means a cache wipe costs nothing but
  time.
* **The filename is derived from the media id, not the filename.**
  Two different items can have the same original filename, and their
  thumbnails must not collide. The media id is unique by construction.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


#: The size used for the portable catalogue: 128 pixels on the long
#: edge, as WebP.
PORTRAIT_SIZE = 128

#: The sizes the archive browser uses.
BROWSER_SIZES = (128, 256, 512)


@dataclass(frozen=True)
class ThumbnailKey:
    """The identity of one cached thumbnail."""

    media_id: str
    size: int

    @property
    def filename(self) -> str:
        """The cache filename for this thumbnail."""
        return f"{self.media_id}_{self.size}.webp"

    def path(self, root: Path) -> Path:
        """Where the thumbnail lives."""
        return Path(root) / self.filename

    def __str__(self) -> str:
        return self.filename


class ThumbnailCache:
    """A directory of generated thumbnails."""

    def __init__(self, root: Path | str):
        self.root = Path(root)

    def ensure_root(self) -> Path:
        """Make sure the cache directory exists."""
        self.root.mkdir(parents=True, exist_ok=True)
        return self.root

    # -- keys -------------------------------------------------------------

    def key(self, media_id: str, size: int = PORTRAIT_SIZE) -> ThumbnailKey:
        """The key for one thumbnail."""
        return ThumbnailKey(media_id=media_id, size=size)

    def path_for(self, media_id: str, size: int = PORTRAIT_SIZE) -> Path:
        """Where a thumbnail would be stored."""
        return self.key(media_id, size).path(self.root)

    # -- reading ----------------------------------------------------------

    def get(self, media_id: str, size: int = PORTRAIT_SIZE) -> Path | None:
        """The cached thumbnail, or None when it has not been made.

        A zero-length file counts as missing: a thumbnail that was
        interrupted halfway is not a thumbnail.
        """
        path = self.path_for(media_id, size)
        if not path.exists():
            return None
        try:
            if path.stat().st_size == 0:
                return None
        except OSError:
            return None
        return path

    def has(self, media_id: str, size: int = PORTRAIT_SIZE) -> bool:
        """True when the thumbnail is already cached."""
        return self.get(media_id, size) is not None

    # -- writing ----------------------------------------------------------

    def store(self, media_id: str, size: int, data: bytes) -> Path:
        """Write a thumbnail into the cache.

        The bytes go to a temporary file first and are then renamed into
        place, so a reader never sees a half-written thumbnail. The
        same atomicity rule as the replication copier.
        """
        self.ensure_root()
        path = self.path_for(media_id, size)
        partial = path.with_suffix(path.suffix + ".pam-partial")

        try:
            partial.write_bytes(data)
            partial.replace(path)
        except OSError:
            partial.unlink(missing_ok=True)
            raise
        return path

    def store_file(self, media_id: str, size: int, source: Path) -> Path:
        """Copy an already-written thumbnail into the cache."""
        return self.store(media_id, size, Path(source).read_bytes())

    # -- removing ---------------------------------------------------------

    def remove(self, media_id: str, size: int | None = None) -> int:
        """Remove one thumbnail, or every size of one media item."""
        removed = 0
        if size is not None:
            path = self.path_for(media_id, size)
            if path.exists():
                path.unlink()
                removed = 1
            return removed

        for path in self.root.glob(f"{media_id}_*.webp"):
            path.unlink()
            removed += 1
        return removed

    def clear(self) -> int:
        """Empty the whole cache."""
        removed = 0
        for path in self.root.glob("*"):
            if path.is_file():
                path.unlink()
                removed += 1
        return removed

    # -- housekeeping -----------------------------------------------------

    def count(self) -> int:
        """How many thumbnails are cached."""
        if not self.root.exists():
            return 0
        return len(list(self.root.glob("*.webp")))

    def total_bytes(self) -> int:
        """How much space the cache takes."""
        if not self.root.exists():
            return 0
        return sum(path.stat().st_size for path in self.root.glob("*.webp"))

    def list_all(self) -> list[ThumbnailKey]:
        """Every cached thumbnail, by key."""
        keys: list[ThumbnailKey] = []
        for path in self.root.glob("*.webp"):
            stem = path.stem
            media_id, _, size_text = stem.rpartition("_")
            if not media_id or not size_text.isdigit():
                continue
            keys.append(ThumbnailKey(media_id=media_id, size=int(size_text)))
        return keys

    def fingerprint(self, media_id: str, size: int = PORTRAIT_SIZE) -> str:
        """A short digest of the key.

        Useful for cache-busting and for naming a thumbnail inside the
        encrypted portable catalogue.
        """
        raw = f"{media_id}:{size}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]

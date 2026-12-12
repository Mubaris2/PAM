"""Thumbnails: generation, caching, and the lazy queue.

Three parts, each with one job:

* ``cache`` — a directory of generated thumbnails keyed by media id and
  size, in the XDG cache directory. Disposable by design.
* ``generator`` — turns an image into a small WebP thumbnail with
  Pillow, or pulls the first frame out of a video with FFmpeg.
* ``service`` — resolves the source file for a media item and queues
  Low-priority thumbnail jobs, so nothing blocks on the grid.

The important behaviour is lazy: a thumbnail is made when something asks
for one, never when a file is ingested. The archive can hold millions
of items and the browser shows a screenful, so eager generation would
waste enormous time and space.

See ``AGENTS.md`` for the project's safety rules; the only one that
bites here is that an unreadable file is reported as a failure, never
guessed at. An empty thumbnail file is never written to the cache,
because a broken entry looks real.
"""

from __future__ import annotations

from pam.thumbnails.cache import (
    BROWSER_SIZES,
    PORTRAIT_SIZE,
    ThumbnailCache,
    ThumbnailKey,
)
from pam.thumbnails.generator import (
    Thumbnail,
    ThumbnailError,
    ThumbnailGenerator,
    ThumbnailStatus,
)
from pam.thumbnails.service import (
    ThumbnailService,
    ensure_thumbnail_schema,
)

__all__ = [
    "BROWSER_SIZES",
    "PORTRAIT_SIZE",
    "Thumbnail",
    "ThumbnailCache",
    "ThumbnailError",
    "ThumbnailGenerator",
    "ThumbnailKey",
    "ThumbnailService",
    "ThumbnailStatus",
    "ensure_thumbnail_schema",
]
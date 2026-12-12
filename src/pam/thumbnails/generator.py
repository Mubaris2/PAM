"""Making thumbnails.

Pillow turns an image into a small, sharp, palette-free JPEG-or-WebP
copy. FFmpeg pulls the first frame out of a video so a clip can be
represented in the grid by its opening frame.

Three decisions shape everything here:

* **Generation is lazy.** A thumbnail is made when something asks for
  one, not when a file is ingested. The archive can hold millions of
  items and the browser shows a screenful at a time, so making
  thumbnails eagerly would waste enormous time and space.
* **The aspect ratio is always preserved.** A thumbnail is never
  cropped: a 4:3 photo and a 16:9 photo both stay the shape they were,
  and the size is the limit on the long edge.
* **Unreadable means reported, not guessed.** A file Pillow cannot
  open produces a failure result, and no empty file is ever written to
  the cache. A broken thumbnail entry is worse than no entry, because
  it looks real.
"""

from __future__ import annotations

import enum
import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)


class ThumbnailStatus(str, enum.Enum):
    """What happened when a thumbnail was requested."""

    #: The thumbnail was made.
    CREATED = "created"

    #: It was already cached.
    CACHED = "cached"

    #: It could not be made.
    FAILED = "failed"

    #: No thumbnail tool is available for this kind of file.
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class Thumbnail:
    """One thumbnail, and what happened when making it."""

    media_id: str
    size: int
    path: Path | None = None
    status: ThumbnailStatus = ThumbnailStatus.CACHED
    width: int = 0
    height: int = 0
    source_bytes: int = 0
    detail: str = ""

    @property
    def is_ok(self) -> bool:
        return self.status in (ThumbnailStatus.CREATED, ThumbnailStatus.CACHED)


class ThumbnailError(Exception):
    """Raised when a thumbnail cannot be made and the caller wants to know."""


class ThumbnailGenerator:
    """Creates thumbnails, using the cache when possible."""

    def __init__(
        self,
        cache,
        ffmpeg: str = "ffmpeg",
        quality: int = 82,
    ):
        self.cache = cache
        self.ffmpeg = ffmpeg
        self.quality = quality

    # -- the main entry point ----------------------------------------------

    def generate(
        self,
        media_id: str,
        source: str | Path,
        size: int,
        media_type: "object | None" = None,
    ) -> Thumbnail:
        """Get a thumbnail, making it if necessary.

        The cached copy is returned when one exists, so repeated
        requests cost nothing after the first. A cached copy is never
        regenerated: if the media changed, the media id would no longer
        be the content hash.
        """
        cached = self.cache.get(media_id, size)
        if cached is not None:
            return Thumbnail(
                media_id=media_id,
                size=size,
                path=cached,
                status=ThumbnailStatus.CACHED,
                width=size,
                height=size,
            )

        path = Path(source)
        if not path.exists():
            return Thumbnail(
                media_id=media_id,
                size=size,
                status=ThumbnailStatus.FAILED,
                detail=f"{path} does not exist",
            )

        try:
            data = self.encode(path, size, media_type)
        except ThumbnailError as exc:
            logger.info("No thumbnail for %s: %s", path, exc)
            return Thumbnail(
                media_id=media_id,
                size=size,
                status=ThumbnailStatus.UNAVAILABLE,
                detail=str(exc),
            )
        except Exception as exc:
            logger.exception("Making a thumbnail for %s failed", path)
            return Thumbnail(
                media_id=media_id,
                size=size,
                status=ThumbnailStatus.FAILED,
                detail=str(exc),
            )

        stored = self.cache.store(media_id, size, data)
        return Thumbnail(
            media_id=media_id,
            size=size,
            path=stored,
            status=ThumbnailStatus.CREATED,
            width=size,
            height=size,
            source_bytes=len(data),
        )

    # -- encoding -----------------------------------------------------------

    def encode(
        self,
        path: Path,
        size: int,
        media_type: "object | None" = None,
    ) -> bytes:
        """The thumbnail bytes for one file."""
        kind = _kind_of(path, media_type)

        if kind is _Kind.VIDEO:
            return self._encode_video(path, size)
        return self._encode_image(path, size)

    def _encode_image(self, path: Path, size: int) -> bytes:
        try:
            from PIL import Image
        except ImportError as exc:
            raise ThumbnailError("Pillow is not installed") from exc

        try:
            with Image.open(path) as image:
                width, height = image.size
                long_edge = max(width, height)

                # The thumbnail never exceeds the requested size on the
                # long edge, and is never scaled up: a small image stays
                # small rather than becoming blurry.
                scale = min(1.0, size / long_edge) if long_edge else 1.0
                new_width = max(1, round(width * scale))
                new_height = max(1, round(height * scale))

                frame = image.convert("RGB").resize(
                    (new_width, new_height), Image.LANCZOS
                )
                frame.load()
        except Exception as exc:
            raise ThumbnailError(f"Pillow could not open {path.name}: {exc}") from exc

        import io

        buffer = io.BytesIO()
        frame.save(
            buffer,
            format="WEBP",
            quality=self.quality,
            method=6,
            exact=False,
        )
        return buffer.getvalue()

    def _encode_video(self, path: Path, size: int) -> bytes:
        """The first frame of a video, as a thumbnail."""
        if shutil.which(self.ffmpeg) is None:
            raise ThumbnailError("ffmpeg is not installed")

        import tempfile

        with tempfile.TemporaryDirectory(prefix="pam-thumb-") as tmp:
            frame = Path(tmp) / "frame.png"
            command = [
                self.ffmpeg,
                "-nostdin",
                "-loglevel", "error",
                "-i", str(path),
                "-frames:v", "1",
                "-y", str(frame),
            ]
            result = subprocess.run(
                command, capture_output=True, timeout=180
            )
            if result.returncode != 0 or not frame.exists():
                raise ThumbnailError(
                    f"ffmpeg could not read a frame from {path.name}"
                )

            try:
                from PIL import Image
            except ImportError as exc:
                raise ThumbnailError("Pillow is not installed") from exc

            try:
                with Image.open(frame) as image:
                    width, height = image.size
                    long_edge = max(width, height)
                    scale = min(1.0, size / long_edge) if long_edge else 1.0
                    new_width = max(1, round(width * scale))
                    new_height = max(1, round(height * scale))
                    prepared = image.convert("RGB").resize(
                        (new_width, new_height), Image.LANCZOS
                    )
                    prepared.load()
            except Exception as exc:
                raise ThumbnailError(f"Pillow could not open the frame: {exc}") from exc

            import io

            buffer = io.BytesIO()
            prepared.save(buffer, format="WEBP", quality=self.quality, method=6)
            return buffer.getvalue()

    # -- bulk ---------------------------------------------------------------

    def generate_many(
        self,
        jobs: list[tuple[str, Path, int]],
        progress: Callable[[int, int], None] | None = None,
    ) -> list[Thumbnail]:
        """Generate several thumbnails, reporting progress as it goes.

        ``jobs`` is a list of ``(media_id, source_path, size)`` tuples.
        """
        results: list[Thumbnail] = []
        for index, (media_id, source, size) in enumerate(jobs):
            results.append(self.generate(media_id, source, size))
            if progress:
                progress(index + 1, len(jobs))
        return results


class _Kind(enum.Enum):
    IMAGE = "image"
    VIDEO = "video"


def _kind_of(path: Path, media_type: "object | None" = None) -> _Kind:
    """Whether a file is an image or a video, for thumbnail purposes."""
    if media_type is not None:
        value = getattr(media_type, "value", str(media_type))
        if value == "video":
            return _Kind.VIDEO
        if value == "image":
            return _Kind.IMAGE

    from pam.media.models import classify_media

    media_type = classify_media(path)
    return _Kind.VIDEO if media_type.value == "video" else _Kind.IMAGE
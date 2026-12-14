"""Building a catalogue.

A catalogue is a structured export of a *subset* of the archive: the
effective metadata of each selected media item, and a 128 pixel WebP
thumbnail of each one. It is a representation, not a copy — the original
full-resolution media is never included, because a catalogue that carried
the originals would be a second archive rather than a catalogue.

The format is deliberately plain:

* ``catalogue.json`` — the index: the version, when it was made, and one
  entry per item.
* ``thumbnails/<media_id>.webp`` — one thumbnail per item, named by the
  media id so two items with the same filename cannot collide.

Two rules shape the code:

* **The effective metadata is written, not the raw base.** A user who
  corrected a date means that date, so the catalogue records what the
  user believes, not what the extractor happened to find.
* **The work is tracked as a job.** Catalogue generation is Normal
  priority work: it matters, but it must never delay recovery,
  replication or deletion.

A thumbnail that cannot be made is reported, not hidden: the item is
still listed with its metadata, and the result says plainly that the
thumbnail is missing. An unreadable file is never written out as an
empty image, because a broken thumbnail looks real.
"""

from __future__ import annotations

import enum
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from pam.jobs.models import Job, JobState, Priority
from pam.jobs.scheduler import JobScheduler
from pam.media.models import LogicalMedia, MediaRepository
from pam.metadata.merge import MetadataMerger
from pam.thumbnails.cache import PORTRAIT_SIZE, ThumbnailCache
from pam.thumbnails.service import ThumbnailService

logger = logging.getLogger(__name__)


#: The version of the catalogue format. It is written into every
#: catalogue, so a later reader knows what it is looking at.
CATALOGUE_FORMAT_VERSION = 1

#: The name of the index file inside a catalogue.
CATALOGUE_INDEX_NAME = "catalogue.json"

#: The name of the thumbnail directory inside a catalogue.
CATALOGUE_THUMBNAIL_DIR = "thumbnails"


class CatalogueStatus(str, enum.Enum):
    """What happened to one item."""

    #: The item is in the catalogue, with its metadata and a thumbnail.
    INCLUDED = "included"

    #: The item is in the catalogue with its metadata, but no thumbnail
    #: could be made. This is reported, never hidden.
    THUMBNAIL_MISSING = "thumbnail_missing"

    #: The item could not be read at all.
    FAILED = "failed"


@dataclass(frozen=True)
class CatalogueItem:
    """One item in a catalogue."""

    media_id: str
    filename: str
    media_type: str
    content_hash: str
    size_bytes: int | None = None
    ingested_at: str = ""
    #: The effective metadata: base plus the user's corrections.
    metadata: dict[str, str | None] = field(default_factory=dict)
    #: The thumbnail's path inside the catalogue, relative to its root.
    thumbnail: str | None = None
    status: CatalogueStatus = CatalogueStatus.INCLUDED
    detail: str = ""

    def to_dict(self) -> dict:
        """The item as it appears in the catalogue index."""
        return {
            "media_id": self.media_id,
            "filename": self.filename,
            "media_type": self.media_type,
            "content_hash": self.content_hash,
            "size_bytes": self.size_bytes,
            "ingested_at": self.ingested_at,
            "metadata": dict(self.metadata),
            "thumbnail": self.thumbnail,
            "status": self.status.value,
            "detail": self.detail,
        }

    @staticmethod
    def from_dict(data: dict) -> "CatalogueItem":
        """Read an item back from the index."""
        try:
            status = CatalogueStatus(data.get("status"))
        except ValueError:
            status = CatalogueStatus.INCLUDED
        return CatalogueItem(
            media_id=str(data.get("media_id") or ""),
            filename=str(data.get("filename") or ""),
            media_type=str(data.get("media_type") or ""),
            content_hash=str(data.get("content_hash") or ""),
            size_bytes=data.get("size_bytes"),
            ingested_at=str(data.get("ingested_at") or ""),
            metadata=dict(data.get("metadata") or {}),
            thumbnail=data.get("thumbnail"),
            status=status,
            detail=str(data.get("detail") or ""),
        )


@dataclass(frozen=True)
class CatalogueResult:
    """What happened to one item during a generation."""

    media_id: str
    filename: str
    status: CatalogueStatus
    detail: str = ""
    thumbnail: str | None = None

    @property
    def is_ok(self) -> bool:
        """True when the item made it into the catalogue."""
        return self.status is not CatalogueStatus.FAILED


@dataclass
class CatalogueReport:
    """The whole result of a generation."""

    #: Where the catalogue was written.
    root: Path

    #: The items that were asked for.
    results: list[CatalogueResult] = field(default_factory=list)

    #: The job that recorded the work, when one was created.
    job_id: str | None = None

    #: The index file inside the catalogue.
    index_path: Path | None = None

    @property
    def included(self) -> list[CatalogueResult]:
        return [r for r in self.results if r.status is CatalogueStatus.INCLUDED]

    @property
    def without_thumbnail(self) -> list[CatalogueResult]:
        return [
            r for r in self.results if r.status is CatalogueStatus.THUMBNAIL_MISSING
        ]

    @property
    def failed(self) -> list[CatalogueResult]:
        return [r for r in self.results if r.status is CatalogueStatus.FAILED]

    @property
    def count(self) -> int:
        return len(self.results)

    @property
    def total_bytes(self) -> int:
        """How much space the catalogue takes."""
        if self.root is None or not self.root.exists():
            return 0
        return sum(
            path.stat().st_size for path in self.root.rglob("*") if path.is_file()
        )

    def summary(self) -> str:
        """A one-line account of what happened."""
        parts = [f"Catalogue: {len(self.included)} included"]
        if self.without_thumbnail:
            parts.append(f"{len(self.without_thumbnail)} without a thumbnail")
        if self.failed:
            parts.append(f"{len(self.failed)} failed")
        return ", ".join(parts)


class CatalogueGenerator:
    """Builds a catalogue from a set of media ids."""

    def __init__(
        self,
        connection,
        thumbnails: ThumbnailService | None = None,
        merger: MetadataMerger | None = None,
        scheduler: JobScheduler | None = None,
        cache_dir: Path | str | None = None,
    ):
        self.connection = connection
        self.media = MediaRepository(connection)
        self.merger = merger or MetadataMerger(connection)
        self.cache = ThumbnailCache(cache_dir or _default_cache_dir())
        self.thumbnails = thumbnails or ThumbnailService(
            connection, cache=self.cache
        )
        self.scheduler = scheduler or JobScheduler(connection)
        #: The entries written by the current generation. This is set up
        #: per generation rather than being an instance-wide list, so
        #: two generators can never mix each other's items up.
        self._entries: list[CatalogueItem] = []

    # -- generating --------------------------------------------------------

    def generate(
        self,
        media_ids: list[str],
        output_dir: Path | str,
        size: int = PORTRAIT_SIZE,
        track_job: bool = True,
    ) -> CatalogueReport:
        """Write a catalogue of the given items into ``output_dir``.

        The work is recorded as a Normal priority job, so the user can
        see that a catalogue is being made and how far it has got.
        """
        root = Path(output_dir)
        thumbnail_dir = root / CATALOGUE_THUMBNAIL_DIR
        thumbnail_dir.mkdir(parents=True, exist_ok=True)

        self._entries = []

        job: Job | None = None
        if track_job:
            job = self.scheduler.create_job(
                "catalogue_generation",
                {"output": str(root), "count": len(media_ids), "size": size},
                priority=Priority.NORMAL,
                total=len(media_ids),
            )
            self.scheduler.transition(job.job_id, JobState.RUNNING)

        report = CatalogueReport(root=root, job_id=job.job_id if job else None)

        try:
            for index, media_id in enumerate(media_ids, start=1):
                result = self._add_one(media_id, thumbnail_dir, size)
                report.results.append(result)
                if job is not None:
                    self.scheduler.update_progress(job.job_id, index)
        except Exception:
            if job is not None:
                self.scheduler.transition(job.job_id, JobState.FAILED)
            raise

        self._write_index(root, report, size)

        if job is not None:
            self.scheduler.transition(job.job_id, JobState.SUCCEEDED)

        return report

    def _add_one(
        self, media_id: str, thumbnail_dir: Path, size: int
    ) -> CatalogueResult:
        """Add one item to the catalogue."""
        item = self.media.get(media_id)
        if item is None:
            return CatalogueResult(
                media_id=media_id,
                filename="",
                status=CatalogueStatus.FAILED,
                detail="The item is no longer in the archive",
            )

        metadata = self.merger.effective_dict(media_id)

        thumbnail_name: str | None = None
        detail = ""

        request = self.thumbnails.get(media_id, size)
        if request.is_ok and request.thumbnail is not None:
            source = Path(request.thumbnail.path)
            if source.exists():
                target = thumbnail_dir / f"{media_id}.webp"
                target.write_bytes(source.read_bytes())
                thumbnail_name = f"{CATALOGUE_THUMBNAIL_DIR}/{target.name}"
            else:
                detail = "The thumbnail file was not there"
        else:
            detail = (
                request.thumbnail.detail
                if request.thumbnail is not None and request.thumbnail.detail
                else "No thumbnail could be made for this item"
            )

        status = (
            CatalogueStatus.INCLUDED
            if thumbnail_name
            else CatalogueStatus.THUMBNAIL_MISSING
        )

        entry = CatalogueItem(
            media_id=item.media_id,
            filename=item.original_filename,
            media_type=item.media_type.value,
            content_hash=item.content_hash,
            size_bytes=item.size_bytes,
            ingested_at=item.ingested_at,
            metadata={k: v for k, v in metadata.items()},
            thumbnail=thumbnail_name,
            status=status,
            detail=detail,
        )
        self._entries.append(entry)

        return CatalogueResult(
            media_id=item.media_id,
            filename=item.original_filename,
            status=status,
            detail=detail,
            thumbnail=thumbnail_name,
        )

    def _write_index(
        self, root: Path, report: CatalogueReport, size: int
    ) -> None:
        """Write the catalogue's index file."""
        payload = {
            "version": CATALOGUE_FORMAT_VERSION,
            "generated_at": datetime.now(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.%f"
            )[:-3]
            + "Z",
            "thumbnail_size": size,
            "items": [entry.to_dict() for entry in self._entries],
        }
        index = root / CATALOGUE_INDEX_NAME
        index.write_text(
            json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8"
        )
        report.index_path = index


def read_catalogue(root: Path | str) -> dict:
    """Read a catalogue's index back.

    This is what the portable catalogue viewer (Step 31) uses, and it
    is also what a test reads to check what was written.
    """
    index = Path(root) / CATALOGUE_INDEX_NAME
    if not index.exists():
        raise FileNotFoundError(f"No catalogue index at {index}")
    return json.loads(index.read_text(encoding="utf-8"))


def _default_cache_dir() -> Path:
    from pam.config import AppConfig

    return AppConfig.load().thumbnail_dir


__all__ = [
    "CATALOGUE_FORMAT_VERSION",
    "CATALOGUE_INDEX_NAME",
    "CATALOGUE_THUMBNAIL_DIR",
    "CatalogueGenerator",
    "CatalogueItem",
    "CatalogueReport",
    "CatalogueResult",
    "CatalogueStatus",
    "read_catalogue",
]

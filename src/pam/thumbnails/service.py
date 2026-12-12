"""Resolving thumbnail sources and queueing the work.

A media item has one logical identity and many physical copies, so
"where is the file?" is not a simple question. This service answers it
the way PAM answers everything else: by evidence, not by assumption.

The order is:

1. A verified replica on an available storage space.
2. The original source path recorded at ingestion.

Anything else is a miss, and a miss is reported rather than guessed
at. A replica in ``missing`` or ``corrupted`` state is not a source, for
the same reason PAM refuses to count it toward the two-copy rule.

Thumbnail jobs are queued at Low priority, so a grid full of
thumbnails can never delay replication, ingestion, or deletion —
exactly the ordering the spec's priority table asks for.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from pam.jobs.models import JobState, Priority
from pam.jobs.scheduler import JobScheduler
from pam.media.models import MediaRepository, MediaType
from pam.thumbnails.cache import PORTRAIT_SIZE, ThumbnailCache
from pam.thumbnails.generator import Thumbnail, ThumbnailGenerator

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ThumbnailRequest:
    """What was asked for and what it produced."""

    media_id: str
    size: int
    source: Path | None
    thumbnail: Thumbnail | None

    @property
    def is_ok(self) -> bool:
        return self.thumbnail is not None and self.thumbnail.is_ok


class ThumbnailService:
    """Lazy thumbnail generation over the media table."""

    def __init__(
        self,
        connection,
        cache: ThumbnailCache | None = None,
        scheduler: JobScheduler | None = None,
        generator: ThumbnailGenerator | None = None,
    ):
        self.connection = connection
        self.media = MediaRepository(connection)
        self.cache = cache or ThumbnailCache(
            getattr(self, "_default_cache_dir", None) or _cache_dir()
        )
        self.generator = generator or ThumbnailGenerator(self.cache)
        self.scheduler = scheduler

    # -- on demand ---------------------------------------------------------

    def get(
        self, media_id: str, size: int = PORTRAIT_SIZE
    ) -> ThumbnailRequest:
        """The thumbnail for one item, generating it if necessary.

        The cached copy is reused when it exists, so scrolling a grid
        costs nothing the second time.
        """
        item = self.media.get(media_id)
        if item is None:
            return ThumbnailRequest(media_id, size, None, None)

        source = self.resolve_source(item)
        if source is None:
            return ThumbnailRequest(media_id, size, None, None)

        thumbnail = self.generator.generate(media_id, source, size, item.media_type)
        return ThumbnailRequest(media_id, size, source, thumbnail)

    def get_many(
        self, media_ids: list[str], size: int = PORTRAIT_SIZE
    ) -> list[ThumbnailRequest]:
        """Thumbnails for a screenful of items.

        A single failure never stops the rest: one unreadable file
        should not blank out the whole grid.
        """
        return [self.get(media_id, size) for media_id in media_ids]

    # -- where the bytes come from ----------------------------------------

    def resolve_source(self, item) -> Path | None:
        """The best available file for an item, if there is one.

        A verified replica wins, because it is the copy PAM has
        evidence for. The original source path is the fallback.
        """
        verified = self._verified_replica_path(item.media_id)
        if verified is not None:
            return verified

        raw = (item.original_source_path or "").strip()
        if not raw:
            return None

        for line in raw.splitlines():
            candidate = line.strip()
            if candidate and Path(candidate).is_file():
                return Path(candidate)
        return None

    def _verified_replica_path(self, media_id: str) -> Path | None:
        """The path of a verified replica on an available space."""
        try:
            rows = self.connection.execute(
                "SELECT r.replica_path, r.state, s.is_available "
                "FROM replicas r "
                "LEFT JOIN storage_spaces s ON s.storage_id = r.storage_id "
                "WHERE r.media_id = ?",
                (media_id,),
            ).fetchall()
        except Exception:  # noqa: BLE001 - no replicas table yet is fine
            return None

        for row in rows:
            state = row["state"]
            available = row["is_available"]
            if state != "verified":
                continue
            if available is not None and not available:
                continue
            path = Path(row["replica_path"])
            if path.is_file():
                return path
        return None

    # -- queueing ---------------------------------------------------------

    def queue(
        self,
        media_ids: list[str],
        size: int = PORTRAIT_SIZE,
        priority: Priority = Priority.LOW,
    ) -> list[str]:
        """Queue thumbnail jobs for the given items.

        One job per item, so each can be retried and reported on its
        own. Only items that are not already cached get a job, so a
        rescan never redoes finished work.
        """
        if self.scheduler is None:
            return []

        job_ids: list[str] = []
        for media_id in media_ids:
            if self.cache.has(media_id, size):
                continue
            job = self.scheduler.create_job(
                "thumbnail",
                {"media_id": media_id, "size": size},
                priority=priority,
            )
            job_ids.append(job.job_id)
        return job_ids

    def pending(self) -> list[str]:
        """The media ids waiting in the thumbnail queue."""
        if self.scheduler is None:
            return []
        jobs = self.scheduler.list_jobs(
            job_type="thumbnail", state=JobState.PENDING
        )
        return [job.job_config.get("media_id", "") for job in jobs]


def _cache_dir() -> Path:
    """The default thumbnail directory, from the app config."""
    from pam.config import AppConfig

    return AppConfig.load().thumbnail_dir


def ensure_thumbnail_schema(connection) -> None:
    """Add the thumbnail cache table if it is not there yet.

    The cache itself is files on disk, so this only records which
    thumbnails exist — a fast check for "already done" without probing
    the filesystem.
    """
    connection.execute(
        "CREATE TABLE IF NOT EXISTS thumbnail_cache ("
        "id INTEGER PRIMARY KEY, "
        "media_id TEXT NOT NULL, "
        "size INTEGER NOT NULL, "
        "created_at TEXT NOT NULL "
        "DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')), "
        "UNIQUE (media_id, size)"
        ")"
    )
    connection.commit()


def thumbnail_status(value: str) -> MediaType:
    """Parse a stored media type, defaulting to unsupported."""
    try:
        return MediaType(value)
    except ValueError:
        return MediaType.UNSUPPORTED
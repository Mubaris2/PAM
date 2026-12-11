"""The ingestion workflow.

The workflow is where a directory full of files becomes a set of decisions
the user has made, and then a set of jobs. It is deliberately strict about
two things:

* Discovery and extraction change nothing on disk.
* A skipped item stays exactly where it was and never becomes a deletion
  candidate.
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path

from pam.ingestion.discovery import DiscoveryOptions, MediaDiscovery
from pam.ingestion.models import (
    DiscoveredFile,
    InclusionState,
    IngestionItem,
    IngestionSource,
    SourceType,
    new_source_id,
    classify_file,
)
from pam.jobs import JobScheduler, JobState, Priority
from pam.jobs.models import utc_now
from pam.media import MediaService, hash_file
from pam.metadata import ExtractorRegistry, MetadataStore

logger = logging.getLogger(__name__)


def new_item_key() -> str:
    return uuid.uuid4().hex


class IngestionWorkflow:
    """Discover, review, and turn decisions into ingestion jobs."""

    def __init__(
        self,
        connection,
        registry: ExtractorRegistry | None = None,
        discovery: MediaDiscovery | None = None,
        scheduler: JobScheduler | None = None,
    ):
        self.connection = connection
        self.registry = registry or ExtractorRegistry()
        self.discovery = discovery or MediaDiscovery()
        self.scheduler = scheduler or JobScheduler(connection)
        self.media_service = MediaService(connection)
        self.metadata_store = MetadataStore(connection)

    # -- sources ---------------------------------------------------------

    def add_source(
        self,
        path: str | Path,
        source_type: SourceType | None = None,
    ) -> IngestionSource:
        """Record a source the user chose to ingest from."""
        if source_type is None:
            source = self.discovery.describe_source(path)
        else:
            source = IngestionSource(
                source_id=new_source_id(),
                source_path=str(Path(path)),
                source_type=source_type,
            )
            info = self.discovery.device_resolver.resolve(path)
            if info is not None:
                source.storage_id = info.filesystem_uuid
                source.physical_device_id = info.physical_device_id
                source.is_removable = info.is_removable

        self.connection.execute(
            "INSERT INTO ingestion_sources (source_id, source_path, source_type) "
            "VALUES (?,?,?)",
            (source.source_id, source.source_path, source.source_type.value),
        )
        self.connection.commit()
        logger.info("Added ingestion source %s (%s)", source.source_id, source.name)
        return source

    def get_source(self, source_id: str) -> IngestionSource | None:
        """One recorded source."""
        row = self.connection.execute(
            "SELECT * FROM ingestion_sources WHERE source_id = ?", (source_id,)
        ).fetchone()
        return self._to_source(row) if row else None

    def list_sources(self) -> list[IngestionSource]:
        """Every recorded source, newest first."""
        rows = self.connection.execute(
            "SELECT * FROM ingestion_sources ORDER BY created_at DESC, source_id"
        ).fetchall()
        return [self._to_source(row) for row in rows]

    # -- discovery -------------------------------------------------------

    def discover(self, source: IngestionSource, extract: bool = True) -> list[IngestionItem]:
        """Find the candidate files under a source and record them.

        When ``extract`` is true, metadata is pulled from each file during
        discovery, because the user reviews it here before deciding.
        """
        found = self.discovery.discover(source)
        logger.info("Discovered %d candidate file(s) in %s", len(found), source.name)

        items: list[IngestionItem] = []
        for discovered in found:
            item = self._record_item(source, discovered)
            if extract:
                self.extract_metadata(item)
            items.append(item)
        return items

    def _record_item(
        self, source: IngestionSource, discovered: DiscoveredFile
    ) -> IngestionItem:
        """Store one discovered file as a pending item.

        A file that is already recorded for this source is left alone, so
        re-running discovery does not lose the user's earlier decisions.
        """
        existing = self.connection.execute(
            "SELECT * FROM ingestion_items WHERE source_id = ? AND file_path = ?",
            (source.source_id, discovered.path),
        ).fetchone()
        if existing is not None:
            return self._to_item(existing)

        self.connection.execute(
            "INSERT INTO ingestion_items (source_id, file_path, inclusion_state, "
            "discovered_at) VALUES (?,?,?,?)",
            (
                source.source_id,
                discovered.path,
                InclusionState.PENDING.value,
                utc_now(),
            ),
        )
        self.connection.commit()
        return IngestionItem(
            source_id=source.source_id,
            file_path=discovered.path,
            inclusion_state=InclusionState.PENDING,
            media_type=discovered.media_type,
            size_bytes=discovered.size_bytes,
        )

    # -- extraction ------------------------------------------------------

    def extract_metadata(self, item: IngestionItem) -> dict[str, str]:
        """Extract metadata for one item, in memory only.

        The extracted values are shown to the user during review. They are
        written into the archive's base metadata layer only when the item is
        accepted, because a skipped item must leave no trace.
        """
        media_type = item.media_type
        if media_type.name == "UNSUPPORTED":
            media_type = classify_file(item.file_path)
            item.media_type = media_type

        extracted: dict[str, str] = {}
        for result in self.registry.extract(item.file_path, media_type=media_type):
            if result.is_ok:
                extracted.update(result.as_dict())
        item.metadata = extracted
        return extracted

    # -- inclusion states ------------------------------------------------

    def set_state(
        self, item: IngestionItem, state: InclusionState, bulk: bool = False
    ) -> IngestionItem:
        """Set one item's inclusion state."""
        self.connection.execute(
            "UPDATE ingestion_items SET inclusion_state = ?, reviewed_at = ? "
            "WHERE source_id = ? AND file_path = ?",
            (state.value, utc_now(), item.source_id, item.file_path),
        )
        self.connection.commit()
        item.inclusion_state = state
        item.reviewed_at = utc_now()
        return item

    def accept(self, item: IngestionItem) -> IngestionItem:
        """Accept one item."""
        return self.set_state(item, InclusionState.ACCEPT)

    def skip(self, item: IngestionItem) -> IngestionItem:
        """Skip one item.

        The original file is not touched: skipping records a decision, and
        the file stays exactly where it is.
        """
        return self.set_state(item, InclusionState.SKIP)

    def accept_all(self, source_id: str, only: list[str] | None = None) -> int:
        """Accept every item in a source, or a named subset."""
        return self._bulk_state(source_id, InclusionState.ACCEPT, only)

    def skip_all(self, source_id: str, only: list[str] | None = None) -> int:
        """Skip every item in a source, or a named subset."""
        return self._bulk_state(source_id, InclusionState.SKIP, only)

    def reset_pending(self, source_id: str) -> int:
        """Put every reviewed item back to pending."""
        return self._bulk_state(source_id, InclusionState.PENDING)

    def _bulk_state(
        self, source_id: str, state: InclusionState, only: list[str] | None = None
    ) -> int:
        """Apply one state to many items and return how many changed."""
        if only is None:
            cursor = self.connection.execute(
                "UPDATE ingestion_items SET inclusion_state = ?, reviewed_at = ? "
                "WHERE source_id = ?",
                (state.value, utc_now(), source_id),
            )
        else:
            if not only:
                return 0
            placeholders = ",".join("?" for _ in only)
            cursor = self.connection.execute(
                f"UPDATE ingestion_items SET inclusion_state = ?, reviewed_at = ? "
                f"WHERE source_id = ? AND file_path IN ({placeholders})",
                (state.value, utc_now(), source_id, *only),
            )
        self.connection.commit()
        return cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0

    # -- committing ------------------------------------------------------

    def commit(self, source_id: str, job_type: str = "ingest_item") -> list[str]:
        """Turn the accepted items into ingestion jobs.

        Jobs are created only for accepted items. A skipped or pending item
        never becomes a job, so the archive never acts on a file the user
        did not approve.
        """
        rows = self.connection.execute(
            "SELECT * FROM ingestion_items WHERE source_id = ? AND inclusion_state = ?",
            (source_id, InclusionState.ACCEPT.value),
        ).fetchall()

        parent = self.scheduler.create_job(
            f"{job_type}_batch",
            {"source_id": source_id, "count": len(rows)},
            priority=Priority.HIGH,
            total=len(rows),
        )

        job_ids: list[str] = []
        for row in rows:
            item = self._to_item(row)
            child = self.scheduler.create_child(
                parent.job_id,
                job_type,
                {
                    "file_path": item.file_path,
                    "source_id": source_id,
                },
            )
            job_ids.append(child.job_id)

        logger.info(
            "Created %d ingestion job(s) for source %s", len(job_ids), source_id
        )
        return job_ids

    def ingest_item(self, item: IngestionItem) -> tuple[str, bool]:
        """Register one item's content in the archive and store its metadata.

        Returns the media id and whether it was newly created. This is the
        step an acceptance leads to: the content hash decides whether the
        item is a new logical item or a duplicate of one already held.
        """
        digest = hash_file(item.file_path).content_hash
        media, created = self.media_service.register_file(item.file_path, digest)

        item.media_id = media.media_id
        item.content_hash = digest
        self.connection.execute(
            "UPDATE ingestion_items SET media_id = ?, content_hash = ? "
            "WHERE source_id = ? AND file_path = ?",
            (media.media_id, digest, item.source_id, item.file_path),
        )
        self.connection.commit()

        if created or self.metadata_store.count(media.media_id) == 0:
            for result in self.registry.extract(item.file_path, media_type=media.media_type):
                self.metadata_store.store_result(media.media_id, result)

        return media.media_id, created

    # -- reading ---------------------------------------------------------

    def list_items(
        self,
        source_id: str,
        state: InclusionState | None = None,
    ) -> list[IngestionItem]:
        """The items of a source, optionally filtered by state."""
        sql = "SELECT * FROM ingestion_items WHERE source_id = ?"
        params: list[object] = [source_id]
        if state is not None:
            sql += " AND inclusion_state = ?"
            params.append(state.value)
        sql += " ORDER BY file_path"
        rows = self.connection.execute(sql, params).fetchall()
        return [self._to_item(row) for row in rows]

    def find_item(self, source_id: str, file_path: str) -> IngestionItem | None:
        """One item by its file path."""
        row = self.connection.execute(
            "SELECT * FROM ingestion_items WHERE source_id = ? AND file_path = ?",
            (source_id, file_path),
        ).fetchone()
        return self._to_item(row) if row else None

    def find_skipped(self, source_id: str) -> list[IngestionItem]:
        """The skipped items, so they can be reconsidered later."""
        return self.list_items(source_id, state=InclusionState.SKIP)

    def reinclude(self, item: IngestionItem) -> IngestionItem:
        """Put a previously skipped or accepted item back to pending."""
        return self.set_state(item, InclusionState.PENDING)

    # -- conversion ------------------------------------------------------

    @staticmethod
    def _to_source(row: object) -> IngestionSource:
        source = IngestionSource(
            source_id=row["source_id"],  # type: ignore[index]
            source_path=row["source_path"],  # type: ignore[index]
            source_type=SourceType(row["source_type"]),  # type: ignore[index]
            created_at=row["created_at"],  # type: ignore[index]
        )
        return source

    @staticmethod
    def _to_item(row: object) -> IngestionItem:
        media_type = classify_file(row["file_path"])  # type: ignore[index]
        return IngestionItem(
            source_id=row["source_id"],  # type: ignore[index]
            file_path=row["file_path"],  # type: ignore[index]
            inclusion_state=InclusionState(row["inclusion_state"]),  # type: ignore[index]
            media_id=row["media_id"],  # type: ignore[index]
            content_hash=row["content_hash"],  # type: ignore[index]
            media_type=media_type,
            discovered_at=row["discovered_at"],  # type: ignore[index]
            reviewed_at=row["reviewed_at"],  # type: ignore[index]
        )
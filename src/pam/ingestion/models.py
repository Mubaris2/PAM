"""Models for the ingestion workflow."""

from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from pam.media.models import MediaType, classify_media


class SourceType(str, enum.Enum):
    """Where an ingestion source comes from."""

    DIRECTORY = "directory"
    REMOVABLE = "removable"
    OPTICAL = "optical"
    FILE = "file"


class InclusionState(str, enum.Enum):
    """The user's per-item decision."""

    #: Include the item in the ingestion workflow.
    ACCEPT = "accept"

    #: Intentionally exclude it. The original stays at its source.
    SKIP = "skip"

    #: Not looked at yet.
    PENDING = "pending"

    @property
    def is_accepted(self) -> bool:
        return self is InclusionState.ACCEPT

    @property
    def is_skipped(self) -> bool:
        return self is InclusionState.SKIP

    @property
    def is_pending(self) -> bool:
        return self is InclusionState.PENDING


def utc_now() -> str:
    """Current UTC time as an ISO-8601 string with a ``Z`` suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def new_source_id() -> str:
    """Generate a unique id for an ingestion source."""
    return f"source-{uuid.uuid4().hex}"


@dataclass(frozen=True)
class DiscoveredFile:
    """A candidate media file found during discovery."""

    path: str
    size_bytes: int | None = None
    media_type: MediaType = MediaType.UNSUPPORTED
    modified_at: str | None = None

    @property
    def filename(self) -> str:
        return Path(self.path).name

    @property
    def is_media(self) -> bool:
        """True when this file belongs in the photo/video pipeline.

        Unsupported files are never candidates: PAM keeps them out of the
        archive pipeline entirely rather than classifying them wrongly.
        """
        return self.media_type is not MediaType.UNSUPPORTED

    @property
    def is_image(self) -> bool:
        return self.media_type is MediaType.IMAGE

    @property
    def is_video(self) -> bool:
        return self.media_type is MediaType.VIDEO


@dataclass
class IngestionSource:
    """A place the user chose to ingest from."""

    source_id: str
    source_path: str
    source_type: SourceType = SourceType.DIRECTORY
    created_at: str = field(default_factory=utc_now)
    #: The physical device behind the source, when one was resolved.
    physical_device_id: str | None = None
    #: The filesystem UUID of the source, when one was resolved.
    storage_id: str | None = None
    is_removable: bool = False

    @property
    def path(self) -> Path:
        return Path(self.source_path)

    @property
    def name(self) -> str:
        return self.path.name or self.source_path


@dataclass
class IngestionItem:
    """One candidate file, with the user's decision about it."""

    source_id: str
    file_path: str
    inclusion_state: InclusionState = InclusionState.PENDING
    media_id: str | None = None
    content_hash: str | None = None
    media_type: MediaType = MediaType.UNSUPPORTED
    size_bytes: int | None = None
    discovered_at: str = field(default_factory=utc_now)
    reviewed_at: str | None = None
    #: Metadata extracted during discovery, shown to the user for review.
    metadata: dict[str, str] = field(default_factory=dict)

    @property
    def filename(self) -> str:
        return Path(self.file_path).name

    @property
    def is_accepted(self) -> bool:
        return self.inclusion_state is InclusionState.ACCEPT

    @property
    def is_skipped(self) -> bool:
        return self.inclusion_state is InclusionState.SKIP

    @property
    def is_pending(self) -> bool:
        return self.inclusion_state is InclusionState.PENDING

    @property
    def is_deletion_candidate(self) -> bool:
        """True when this item may ever be considered for source deletion.

        Only an accepted item can be a deletion candidate, and only once
        the archive holds the verified independent copies the safety rules
        require. A skipped item stays at its source, permanently.
        """
        return self.is_accepted

    @property
    def has_metadata(self) -> bool:
        return bool(self.metadata)

    def to_row(self) -> dict:
        """The item as a dictionary ready for a database insert."""
        return {
            "source_id": self.source_id,
            "media_id": self.media_id,
            "file_path": self.file_path,
            "inclusion_state": self.inclusion_state.value,
            "content_hash": self.content_hash,
            "discovered_at": self.discovered_at,
            "reviewed_at": self.reviewed_at,
        }


@dataclass
class DiscoveryResult:
    """What discovery found in one source."""

    source: IngestionSource
    items: list[IngestionItem] = field(default_factory=list)
    skipped_non_media: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.items)

    @property
    def images(self) -> list[IngestionItem]:
        return [i for i in self.items if i.media_type is MediaType.IMAGE]

    @property
    def videos(self) -> list[IngestionItem]:
        return [i for i in self.items if i.media_type is MediaType.VIDEO]

    @property
    def accepted(self) -> list[IngestionItem]:
        return [i for i in self.items if i.is_accepted]

    @property
    def skipped(self) -> list[IngestionItem]:
        return [i for i in self.items if i.is_skipped]

    @property
    def pending(self) -> list[IngestionItem]:
        return [i for i in self.items if i.is_pending]


def classify_file(path: str | Path) -> MediaType:
    """Classify a file by its extension."""
    return classify_media(Path(path).name)

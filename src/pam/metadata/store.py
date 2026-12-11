"""The base metadata layer.

Extracted metadata is stored in the ``media_metadata`` table. This is the
*base* layer: it holds what the extractors found. User corrections live in
the separate ``metadata_overrides`` table and never destroy this layer.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from pam.metadata.models import (
    VALUE_DATETIME,
    VALUE_NUMBER,
    ExtractionResult,
    normalise_datetime,
)

logger = logging.getLogger(__name__)


def utc_now() -> str:
    """Current UTC time as an ISO-8601 string with a ``Z`` suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


@dataclass(frozen=True)
class StoredField:
    """One base metadata field as stored in the database."""

    media_id: str
    field_name: str
    field_value: str | None
    value_type: str
    extractor_name: str | None
    extracted_at: str

    @property
    def number(self) -> float | None:
        """The value as a number, when it is one."""
        if self.value_type != VALUE_NUMBER or self.field_value is None:
            return None
        try:
            return float(self.field_value)
        except ValueError:
            return None

    @property
    def datetime(self) -> str | None:
        """The value as a normalised UTC timestamp, when it is one."""
        if self.value_type != VALUE_DATETIME or self.field_value is None:
            return None
        return normalise_datetime(self.field_value)


class MetadataStore:
    """Reads and writes the base metadata layer."""

    def __init__(self, connection):
        self.connection = connection

    # -- writing ---------------------------------------------------------

    def store_field(
        self,
        media_id: str,
        field_name: str,
        field_value: str | None,
        value_type: str = "text",
        extractor_name: str | None = None,
    ) -> None:
        """Write one base field, replacing any previous extraction of it."""
        self.connection.execute(
            "INSERT INTO media_metadata (media_id, field_name, field_value, "
            "value_type, extractor_name, extracted_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT (media_id, field_name) DO UPDATE SET "
            "field_value = excluded.field_value, "
            "value_type = excluded.value_type, "
            "extractor_name = excluded.extractor_name, "
            "extracted_at = excluded.extracted_at",
            (media_id, field_name, field_value, value_type, extractor_name, utc_now()),
        )

    def store_result(self, media_id: str, result: ExtractionResult) -> int:
        """Store every field from one extraction result.

        Returns the number of fields written. A failed or unavailable
        extraction writes nothing: the previous base values are kept so a
        missing tool never wipes what was already known.
        """
        if not result.is_ok:
            logger.info(
                "Not storing metadata from %s (%s): %s",
                result.extractor,
                result.status.value,
                result.detail or "",
            )
            return 0

        written = 0
        for item in result.fields:
            if item.is_empty:
                continue
            value = item.value
            value_type = item.value_type
            if value_type == VALUE_DATETIME:
                normalised = normalise_datetime(value)
                if normalised is not None:
                    value = normalised
            self.store_field(
                media_id=media_id,
                field_name=item.field_name,
                field_value=value,
                value_type=value_type,
                extractor_name=item.extractor or result.extractor,
            )
            written += 1

        self.connection.commit()
        return written

    def clear_extractor_fields(self, media_id: str, extractor_name: str) -> int:
        """Remove the base fields a given extractor wrote.

        Used before a re-extraction so fields that the extractor no longer
        reports do not linger as stale values.
        """
        cursor = self.connection.execute(
            "DELETE FROM media_metadata WHERE media_id = ? AND extractor_name = ?",
            (media_id, extractor_name),
        )
        self.connection.commit()
        return cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0

    def delete_media(self, media_id: str) -> int:
        """Remove every base field for a media item."""
        cursor = self.connection.execute(
            "DELETE FROM media_metadata WHERE media_id = ?", (media_id,)
        )
        self.connection.commit()
        return cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0

    # -- reading ---------------------------------------------------------

    def get_field(self, media_id: str, field_name: str) -> StoredField | None:
        """One base field, or None when it was never extracted."""
        row = self.connection.execute(
            "SELECT * FROM media_metadata WHERE media_id = ? AND field_name = ?",
            (media_id, field_name),
        ).fetchone()
        return self._to_field(row) if row else None

    def list_fields(self, media_id: str) -> list[StoredField]:
        """Every base field for a media item."""
        rows = self.connection.execute(
            "SELECT * FROM media_metadata WHERE media_id = ? ORDER BY field_name",
            (media_id,),
        ).fetchall()
        return [self._to_field(row) for row in rows]

    def as_dict(self, media_id: str) -> dict[str, str | None]:
        """The base fields as a plain dictionary."""
        return {f.field_name: f.field_value for f in self.list_fields(media_id)}

    def count(self, media_id: str) -> int:
        """How many base fields are stored for a media item."""
        row = self.connection.execute(
            "SELECT COUNT(*) AS n FROM media_metadata WHERE media_id = ?",
            (media_id,),
        ).fetchone()
        return int(row["n"])

    @staticmethod
    def _to_field(row: object) -> StoredField:
        return StoredField(
            media_id=row["media_id"],  # type: ignore[index]
            field_name=row["field_name"],  # type: ignore[index]
            field_value=row["field_value"],  # type: ignore[index]
            value_type=row["value_type"],  # type: ignore[index]
            extractor_name=row["extractor_name"],  # type: ignore[index]
            extracted_at=row["extracted_at"],  # type: ignore[index]
        )


def store_extraction(
    connection,
    media_id: str,
    result: ExtractionResult,
) -> int:
    """Convenience wrapper: store one extraction result."""
    return MetadataStore(connection).store_result(media_id, result)

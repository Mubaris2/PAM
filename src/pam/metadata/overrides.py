"""The user override layer.

A user correction is stored in its own table. It never replaces or rewrites
the extracted base value: both layers are kept, so the original extraction
can always be shown again and re-extraction can never silently lose a
correction.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from pam.metadata.models import (
    VALUE_DATETIME,
    VALUE_NUMBER,
    classify_value,
    normalise_datetime,
)
from pam.metadata.store import utc_now

logger = logging.getLogger(__name__)

#: A value the user can set to explicitly clear a field.
CLEARED_VALUE = ""


@dataclass(frozen=True)
class Override:
    """One user correction on one field of one media item."""

    media_id: str
    field_name: str
    field_value: str | None
    value_type: str
    updated_at: str
    note: str | None = None

    @property
    def is_cleared(self) -> bool:
        """True when the user set this field to nothing."""
        return not self.field_value

    @property
    def number(self) -> float | None:
        """The override as a number, when it is one."""
        if self.value_type != VALUE_NUMBER or self.field_value is None:
            return None
        try:
            return float(self.field_value)
        except ValueError:
            return None

    @property
    def datetime(self) -> str | None:
        """The override as a normalised UTC timestamp, when it is one."""
        if self.value_type != VALUE_DATETIME or self.field_value is None:
            return None
        return normalise_datetime(self.field_value)


class OverrideStore:
    """Reads and writes user corrections."""

    def __init__(self, connection):
        self.connection = connection

    # -- writing ---------------------------------------------------------

    def set_override(
        self,
        media_id: str,
        field_name: str,
        field_value: str | None,
        value_type: str | None = None,
        note: str | None = None,
    ) -> Override:
        """Record a user correction for one field.

        Passing ``None`` or an empty string clears the field. The extracted
        base value is left untouched in every case.
        """
        raw = "" if field_value is None else str(field_value)
        resolved_type = value_type or classify_value(field_name, raw)
        if resolved_type == VALUE_DATETIME:
            normalised = normalise_datetime(raw)
            if normalised is not None:
                raw = normalised

        self.connection.execute(
            "INSERT INTO metadata_overrides (media_id, field_name, field_value, "
            "value_type, updated_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT (media_id, field_name) DO UPDATE SET "
            "field_value = excluded.field_value, "
            "value_type = excluded.value_type, "
            "updated_at = excluded.updated_at",
            (media_id, field_name, raw, resolved_type, utc_now()),
        )
        self.connection.commit()

        stored = self.get_override(media_id, field_name)
        assert stored is not None
        return stored

    def clear_override(self, media_id: str, field_name: str) -> bool:
        """Remove a correction, so the extracted value applies again."""
        cursor = self.connection.execute(
            "DELETE FROM metadata_overrides WHERE media_id = ? AND field_name = ?",
            (media_id, field_name),
        )
        self.connection.commit()
        return bool(cursor.rowcount)

    def clear_all(self, media_id: str) -> int:
        """Remove every correction for a media item."""
        cursor = self.connection.execute(
            "DELETE FROM metadata_overrides WHERE media_id = ?", (media_id,)
        )
        self.connection.commit()
        return cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0

    # -- reading ---------------------------------------------------------

    def get_override(self, media_id: str, field_name: str) -> Override | None:
        """One correction, or None when the user never touched that field."""
        row = self.connection.execute(
            "SELECT * FROM metadata_overrides WHERE media_id = ? AND field_name = ?",
            (media_id, field_name),
        ).fetchone()
        return self._to_override(row) if row else None

    def list_overrides(self, media_id: str) -> list[Override]:
        """Every correction for a media item."""
        rows = self.connection.execute(
            "SELECT * FROM metadata_overrides WHERE media_id = ? ORDER BY field_name",
            (media_id,),
        ).fetchall()
        return [self._to_override(row) for row in rows]

    def as_dict(self, media_id: str) -> dict[str, str | None]:
        """The corrections as a plain dictionary."""
        return {o.field_name: o.field_value for o in self.list_overrides(media_id)}

    def count(self, media_id: str) -> int:
        """How many fields the user has corrected."""
        row = self.connection.execute(
            "SELECT COUNT(*) AS n FROM metadata_overrides WHERE media_id = ?",
            (media_id,),
        ).fetchone()
        return int(row["n"])

    def has_override(self, media_id: str, field_name: str) -> bool:
        """True when the user corrected this field."""
        return self.get_override(media_id, field_name) is not None

    @staticmethod
    def _to_override(row: object) -> Override:
        return Override(
            media_id=row["media_id"],  # type: ignore[index]
            field_name=row["field_name"],  # type: ignore[index]
            field_value=row["field_value"],  # type: ignore[index]
            value_type=row["value_type"],  # type: ignore[index]
            updated_at=row["updated_at"],  # type: ignore[index]
        )
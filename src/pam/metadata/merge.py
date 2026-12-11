"""Merging the base and override layers.

The effective value of a field is the override when the user set one, and
the extracted value otherwise. The merge is a *view*: it never writes
anything, so both layers stay intact and the original extraction can always
be shown.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum

from pam.metadata.models import VALUE_TEXT
from pam.metadata.overrides import Override, OverrideStore
from pam.metadata.store import MetadataStore, StoredField

logger = logging.getLogger(__name__)


class ValueSource(str, Enum):
    """Where an effective value came from."""

    OVERRIDE = "override"
    BASE = "base"
    NONE = "none"


@dataclass(frozen=True)
class MergedField:
    """One field with both layers and the value the user should see."""

    field_name: str
    value: str | None
    value_type: str
    source: ValueSource
    base_value: str | None = None
    base_value_type: str | None = None
    extractor_name: str | None = None
    override_value: str | None = None
    override_value_type: str | None = None
    updated_at: str | None = None

    @property
    def is_overridden(self) -> bool:
        """True when a user correction applies to this field."""
        return self.source is ValueSource.OVERRIDE

    @property
    def has_base_value(self) -> bool:
        """True when an extracted value exists behind this field."""
        return self.base_value is not None

    @property
    def is_cleared(self) -> bool:
        """True when the effective value is deliberately empty."""
        return self.is_overridden and not self.value

    @property
    def differs_from_base(self) -> bool:
        """True when the user changed the value away from what was extracted."""
        if not self.is_overridden:
            return False
        return self.override_value != self.base_value


@dataclass(frozen=True)
class MergedMetadata:
    """The merged view of one media item's metadata."""

    media_id: str
    fields: list[MergedField]

    def as_dict(self) -> dict[str, str | None]:
        """The effective values as a plain dictionary."""
        return {f.field_name: f.value for f in self.fields}

    def get(self, field_name: str) -> MergedField | None:
        """One merged field, or None when the field is unknown."""
        for field in self.fields:
            if field.field_name == field_name:
                return field
        return None

    def value(self, field_name: str, default: str | None = None) -> str | None:
        """The effective value of one field."""
        field = self.get(field_name)
        return field.value if field is not None else default

    @property
    def overridden_fields(self) -> list[MergedField]:
        """Only the fields the user corrected."""
        return [f for f in self.fields if f.is_overridden]

    @property
    def corrected_fields(self) -> list[MergedField]:
        """The corrections that differ from the extracted value."""
        return [f for f in self.fields if f.differs_from_base]


class MetadataMerger:
    """Presents the effective metadata for a media item.

    This is read-only: it combines the two layers without touching either.
    """

    def __init__(self, connection):
        self.connection = connection
        self.base_store = MetadataStore(connection)
        self.override_store = OverrideStore(connection)

    def merge(self, media_id: str) -> MergedMetadata:
        """Merge both layers for one media item."""
        base_fields = {f.field_name: f for f in self.base_store.list_fields(media_id)}
        overrides = {o.field_name: o for o in self.override_store.list_overrides(media_id)}

        names = sorted(set(base_fields) | set(overrides))
        fields: list[MergedField] = []
        for name in names:
            fields.append(self._merge_one(name, base_fields.get(name), overrides.get(name)))
        return MergedMetadata(media_id=media_id, fields=fields)

    def merge_field(self, media_id: str, field_name: str) -> MergedField | None:
        """Merge a single field, or None when the field is unknown."""
        base = self.base_store.get_field(media_id, field_name)
        override = self.override_store.get_override(media_id, field_name)
        if base is None and override is None:
            return None
        return self._merge_one(field_name, base, override)

    def effective_value(
        self, media_id: str, field_name: str, default: str | None = None
    ) -> str | None:
        """The value the user should see for one field."""
        merged = self.merge_field(media_id, field_name)
        if merged is None:
            return default
        return merged.value

    def effective_dict(self, media_id: str) -> dict[str, str | None]:
        """Every effective value for a media item."""
        return self.merge(media_id).as_dict()

    @staticmethod
    def _merge_one(
        field_name: str,
        base: StoredField | None,
        override: Override | None,
    ) -> MergedField:
        """Combine one field's two layers into the effective view."""
        base_value = base.field_value if base else None
        base_type = base.value_type if base else None
        extractor = base.extractor_name if base else None

        if override is not None:
            return MergedField(
                field_name=field_name,
                value=override.field_value,
                value_type=override.value_type,
                source=ValueSource.OVERRIDE,
                base_value=base_value,
                base_value_type=base_type,
                extractor_name=extractor,
                override_value=override.field_value,
                override_value_type=override.value_type,
                updated_at=override.updated_at,
            )

        if base is not None:
            return MergedField(
                field_name=field_name,
                value=base.field_value,
                value_type=base.value_type,
                source=ValueSource.BASE,
                base_value=base_value,
                base_value_type=base_type,
                extractor_name=extractor,
            )

        return MergedField(
            field_name=field_name,
            value=None,
            value_type=VALUE_TEXT,
            source=ValueSource.NONE,
        )


def merge_metadata(connection, media_id: str) -> MergedMetadata:
    """Convenience wrapper: merge both layers for one media item."""
    return MetadataMerger(connection).merge(media_id)

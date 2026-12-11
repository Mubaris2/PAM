"""Step 6: the user override layer and the merged effective view."""

from __future__ import annotations

from pathlib import Path

import pytest

from pam.media import MediaService, hash_file
from pam.metadata import (
    MergedMetadata,
    MetadataMerger,
    MetadataStore,
    OverrideStore,
    ValueSource,
    merge_metadata,
)
from pam.metadata.models import ExtractorStatus, ExtractionResult, FieldValue


@pytest.fixture
def base(db) -> MetadataStore:
    return MetadataStore(db.connect())


@pytest.fixture
def overrides(db) -> OverrideStore:
    return OverrideStore(db.connect())


@pytest.fixture
def merger(db) -> MetadataMerger:
    return MetadataMerger(db.connect())


@pytest.fixture
def media_id(db, tmp_path: Path) -> str:
    source = tmp_path / "source.jpg"
    source.write_bytes(b"pretend-jpeg")
    digest = hash_file(source).content_hash
    media, _ = MediaService(db.connect()).register_file(source, digest)
    return media.media_id


class TestOverrideStore:
    def test_override_is_stored(self, overrides: OverrideStore, media_id: str) -> None:
        overrides.set_override(media_id, "artist", "Ansel Adams")
        assert overrides.get_override(media_id, "artist").field_value == "Ansel Adams"

    def test_override_is_marked_updated(self, overrides: OverrideStore, media_id: str) -> None:
        stored = overrides.set_override(media_id, "artist", "Ansel Adams")
        assert stored.updated_at

    def test_missing_override_is_none(self, overrides: OverrideStore, media_id: str) -> None:
        assert overrides.get_override(media_id, "nothing") is None

    def test_has_override(self, overrides: OverrideStore, media_id: str) -> None:
        overrides.set_override(media_id, "artist", "Ansel Adams")
        assert overrides.has_override(media_id, "artist")
        assert not overrides.has_override(media_id, "other")

    def test_override_is_replaced_not_duplicated(
        self, overrides: OverrideStore, media_id: str
    ) -> None:
        overrides.set_override(media_id, "artist", "First")
        overrides.set_override(media_id, "artist", "Second")
        assert overrides.get_override(media_id, "artist").field_value == "Second"
        assert overrides.count(media_id) == 1

    def test_overrides_are_listed(self, overrides: OverrideStore, media_id: str) -> None:
        overrides.set_override(media_id, "artist", "A")
        overrides.set_override(media_id, "title", "T")
        assert len(overrides.list_overrides(media_id)) == 2

    def test_as_dict(self, overrides: OverrideStore, media_id: str) -> None:
        overrides.set_override(media_id, "artist", "A")
        assert overrides.as_dict(media_id) == {"artist": "A"}

    def test_override_can_be_cleared(self, overrides: OverrideStore, media_id: str) -> None:
        overrides.set_override(media_id, "artist", "A")
        assert overrides.clear_override(media_id, "artist")
        assert overrides.get_override(media_id, "artist") is None

    def test_clearing_a_missing_override_reports_false(
        self, overrides: OverrideStore, media_id: str
    ) -> None:
        assert not overrides.clear_override(media_id, "nothing")

    def test_clear_all(self, overrides: OverrideStore, media_id: str) -> None:
        overrides.set_override(media_id, "artist", "A")
        overrides.set_override(media_id, "title", "T")
        overrides.clear_all(media_id)
        assert overrides.count(media_id) == 0

    def test_empty_value_is_a_cleared_field(
        self, overrides: OverrideStore, media_id: str
    ) -> None:
        stored = overrides.set_override(media_id, "artist", "")
        assert stored.is_cleared
        assert stored.field_value == ""

    def test_none_value_is_a_cleared_field(
        self, overrides: OverrideStore, media_id: str
    ) -> None:
        stored = overrides.set_override(media_id, "artist", None)
        assert stored.is_cleared

    def test_numeric_override_is_typed(self, overrides: OverrideStore, media_id: str) -> None:
        stored = overrides.set_override(media_id, "width", "1600")
        assert stored.value_type == "number"
        assert stored.number == 1600.0

    def test_datetime_override_is_normalised(
        self, overrides: OverrideStore, media_id: str
    ) -> None:
        stored = overrides.set_override(
            media_id, "exif:datetimeoriginal", "2024:05:01 12:30:00"
        )
        assert stored.value_type == "datetime"
        assert stored.field_value == "2024-05-01T12:30:00Z"

    def test_utc_offset_override_is_converted(
        self, overrides: OverrideStore, media_id: str
    ) -> None:
        stored = overrides.set_override(
            media_id, "exif:datetimeoriginal", "2024-05-01T18:00:00+05:30"
        )
        assert stored.field_value == "2024-05-01T12:30:00Z"


class TestOverridePreservesBase:
    """The whole point of the override layer: nothing is destroyed."""

    def test_base_value_survives_an_override(
        self, base: MetadataStore, overrides: OverrideStore, media_id: str
    ) -> None:
        base.store_field(media_id, "artist", "Wrong Name", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Right Name")
        assert base.get_field(media_id, "artist").field_value == "Wrong Name"

    def test_re_extraction_does_not_touch_the_override(
        self, base: MetadataStore, overrides: OverrideStore, media_id: str
    ) -> None:
        base.store_field(media_id, "artist", "Wrong Name", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Right Name")

        # A re-extraction rewrites the base layer.
        base.store_field(media_id, "artist", "Newly Extracted", "text", "exiftool")
        assert base.get_field(media_id, "artist").field_value == "Newly Extracted"
        assert overrides.get_override(media_id, "artist").field_value == "Right Name"

    def test_override_on_a_field_with_no_base_value(
        self, base: MetadataStore, overrides: OverrideStore, media_id: str
    ) -> None:
        overrides.set_override(media_id, "description", "My note")
        assert base.get_field(media_id, "description") is None
        assert overrides.get_override(media_id, "description").field_value == "My note"

    def test_both_layers_are_kept_for_every_field(
        self, base: MetadataStore, overrides: OverrideStore, media_id: str
    ) -> None:
        base.store_field(media_id, "artist", "Wrong", "text", "exiftool")
        base.store_field(media_id, "title", "A Title", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Right")
        assert base.count(media_id) == 2
        assert overrides.count(media_id) == 1


class TestMerge:
    def test_base_value_is_used_when_no_override(
        self, base: MetadataStore, merger: MetadataMerger, media_id: str
    ) -> None:
        base.store_field(media_id, "artist", "Extracted Name", "text", "exiftool")
        merged = merger.merge(media_id)
        assert merged.value("artist") == "Extracted Name"
        assert merged.get("artist").source is ValueSource.BASE

    def test_override_wins_over_base(
        self, base: MetadataStore, overrides: OverrideStore,
        merger: MetadataMerger, media_id: str
    ) -> None:
        base.store_field(media_id, "artist", "Extracted Name", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Corrected Name")
        merged = merger.merge(media_id)
        assert merged.value("artist") == "Corrected Name"
        assert merged.get("artist").source is ValueSource.OVERRIDE

    def test_base_value_is_still_visible(
        self, base: MetadataStore, overrides: OverrideStore,
        merger: MetadataMerger, media_id: str
    ) -> None:
        base.store_field(media_id, "artist", "Extracted Name", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Corrected Name")
        field = merger.merge(media_id).get("artist")
        assert field.base_value == "Extracted Name"
        assert field.override_value == "Corrected Name"
        assert field.value == "Corrected Name"

    def test_extractor_name_is_kept(
        self, base: MetadataStore, overrides: OverrideStore,
        merger: MetadataMerger, media_id: str
    ) -> None:
        base.store_field(media_id, "artist", "Extracted", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Corrected")
        assert merger.merge(media_id).get("artist").extractor_name == "exiftool"

    def test_override_only_field_appears(
        self, overrides: OverrideStore, merger: MetadataMerger, media_id: str
    ) -> None:
        overrides.set_override(media_id, "description", "My note")
        merged = merger.merge(media_id)
        assert merged.value("description") == "My note"
        assert merged.get("description").source is ValueSource.OVERRIDE
        assert merged.get("description").has_base_value is False

    def test_both_layers_appear_in_one_field_list(
        self, base: MetadataStore, overrides: OverrideStore,
        merger: MetadataMerger, media_id: str
    ) -> None:
        base.store_field(media_id, "artist", "Extracted", "text", "exiftool")
        base.store_field(media_id, "title", "Title", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Corrected")
        merged = merger.merge(media_id)
        assert {f.field_name for f in merged.fields} == {"artist", "title"}

    def test_empty_metadata_merges_to_nothing(
        self, merger: MetadataMerger, media_id: str
    ) -> None:
        merged = merger.merge(media_id)
        assert merged.fields == []
        assert merged.as_dict() == {}

    def test_cleared_override_hides_the_base_value(
        self, base: MetadataStore, overrides: OverrideStore,
        merger: MetadataMerger, media_id: str
    ) -> None:
        base.store_field(media_id, "artist", "Extracted", "text", "exiftool")
        overrides.set_override(media_id, "artist", "")
        field = merger.merge(media_id).get("artist")
        assert field.value == ""
        assert field.is_cleared
        assert field.base_value == "Extracted"

    def test_removing_the_override_restores_the_base_value(
        self, base: MetadataStore, overrides: OverrideStore,
        merger: MetadataMerger, media_id: str
    ) -> None:
        base.store_field(media_id, "artist", "Extracted", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Corrected")
        overrides.clear_override(media_id, "artist")
        assert merger.merge(media_id).value("artist") == "Extracted"

    def test_override_survives_re_extraction(
        self, base: MetadataStore, overrides: OverrideStore,
        merger: MetadataMerger, media_id: str
    ) -> None:
        base.store_field(media_id, "artist", "Extracted", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Corrected")
        base.store_field(media_id, "artist", "Re-extracted", "text", "exiftool")
        merged = merger.merge(media_id)
        assert merged.value("artist") == "Corrected"
        assert merged.get("artist").base_value == "Re-extracted"

    def test_overridden_fields_listing(
        self, base: MetadataStore, overrides: OverrideStore,
        merger: MetadataMerger, media_id: str
    ) -> None:
        base.store_field(media_id, "artist", "Extracted", "text", "exiftool")
        base.store_field(media_id, "title", "Title", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Corrected")
        merged = merger.merge(media_id)
        assert [f.field_name for f in merged.overridden_fields] == ["artist"]

    def test_corrected_fields_excludes_a_no_op_override(
        self, base: MetadataStore, overrides: OverrideStore,
        merger: MetadataMerger, media_id: str
    ) -> None:
        base.store_field(media_id, "artist", "Same", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Same")
        merged = merger.merge(media_id)
        assert merged.overridden_fields
        assert merged.corrected_fields == []

    def test_differs_from_base(self, base: MetadataStore, overrides: OverrideStore,
                               merger: MetadataMerger, media_id: str) -> None:
        base.store_field(media_id, "artist", "Extracted", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Corrected")
        assert merger.merge(media_id).get("artist").differs_from_base

    def test_effective_dict(self, base: MetadataStore, overrides: OverrideStore,
                            merger: MetadataMerger, media_id: str) -> None:
        base.store_field(media_id, "artist", "Extracted", "text", "exiftool")
        base.store_field(media_id, "title", "Title", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Corrected")
        assert merger.effective_dict(media_id) == {
            "artist": "Corrected",
            "title": "Title",
        }

    def test_effective_value_helper(self, base: MetadataStore, overrides: OverrideStore,
                                   merger: MetadataMerger, media_id: str) -> None:
        base.store_field(media_id, "artist", "Extracted", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Corrected")
        assert merger.effective_value(media_id, "artist") == "Corrected"

    def test_effective_value_of_unknown_field(
        self, merger: MetadataMerger, media_id: str
    ) -> None:
        assert merger.effective_value(media_id, "nothing", "fallback") == "fallback"

    def test_merge_field_of_unknown_field_is_none(
        self, merger: MetadataMerger, media_id: str
    ) -> None:
        assert merger.merge_field(media_id, "nothing") is None

    def test_merge_field_returns_one_field(
        self, base: MetadataStore, overrides: OverrideStore,
        merger: MetadataMerger, media_id: str
    ) -> None:
        base.store_field(media_id, "artist", "Extracted", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Corrected")
        field = merger.merge_field(media_id, "artist")
        assert field.value == "Corrected"
        assert field.base_value == "Extracted"

    def test_convenience_wrapper(self, base: MetadataStore, overrides: OverrideStore,
                                 db, media_id: str) -> None:
        base.store_field(media_id, "artist", "Extracted", "text", "exiftool")
        overrides.set_override(media_id, "artist", "Corrected")
        merged = merge_metadata(db.connect(), media_id)
        assert isinstance(merged, MergedMetadata)
        assert merged.value("artist") == "Corrected"


class TestMergeAfterExtraction:
    def test_extraction_then_override_then_reextraction(
        self, base: MetadataStore, overrides: OverrideStore,
        merger: MetadataMerger, media_id: str
    ) -> None:
        """The full round trip the spec asks for."""
        first = ExtractionResult(
            path="/tmp/a.jpg", extractor="exiftool", status=ExtractorStatus.OK,
            media_type="image",
            fields=[
                FieldValue.from_raw("artist", "Wrong Photographer", "exiftool"),
                FieldValue.from_raw("title", "A Title", "exiftool"),
            ],
        )
        base.store_result(media_id, first)

        overrides.set_override(media_id, "artist", "Correct Photographer")
        assert merger.merge(media_id).value("artist") == "Correct Photographer"

        second = ExtractionResult(
            path="/tmp/a.jpg", extractor="exiftool", status=ExtractorStatus.OK,
            media_type="image",
            fields=[
                FieldValue.from_raw("artist", "Still Wrong", "exiftool"),
                FieldValue.from_raw("title", "A Title", "exiftool"),
            ],
        )
        base.store_result(media_id, second)

        merged = merger.merge(media_id)
        assert merged.value("artist") == "Correct Photographer"
        assert merged.value("title") == "A Title"
        assert merged.get("artist").base_value == "Still Wrong"

"""Step 21: advanced search with ranges and Boolean logic."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pam.media import MediaService  # noqa: E402
from pam.metadata.models import (  # noqa: E402
    ExtractionResult,
    ExtractorStatus,
    FieldValue,
    MediaType as MetaMediaType,
)
from pam.metadata.models import VALUE_NUMBER  # noqa: E402
from pam.metadata.overrides import OverrideStore  # noqa: E402
from pam.metadata.store import MetadataStore  # noqa: E402
from pam.search.advanced import (  # noqa: E402
    AdvancedQuery,
    AdvancedSearchService,
    QueryError,
    RangeCriterion,
    RangeKind,
    SavedSearchService,
)
from pam.tags.expressions import TagExpression  # noqa: E402
from pam.tags.repository import TagRepository  # noqa: E402
from pam.ui.search.panel import SearchPanel  # noqa: E402
from pam.ui.search.query_builder import (  # noqa: E402
    QueryBuilder,
    TagCondition,
    TagConditionMode,
)


@pytest.fixture(scope="session")
def app():
    existing = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


def make_media(db, name: str, media_type: str = "image", size: int = 1000):
    digest = hashlib.sha256(name.encode()).hexdigest()
    media, _ = MediaService(db.connect()).register_file(f"/tmp/{name}", digest)
    db.connect().execute(
        "UPDATE logical_media SET media_type = ?, size_bytes = ? WHERE media_id = ?",
        (media_type, size, media.media_id),
    )
    db.connect().commit()
    return media


def set_metadata(db, media_id: str, fields: dict) -> None:
    """Store some metadata, with the value types the caller asked for."""
    values = []
    for name, value in fields.items():
        field = FieldValue.from_raw(name, value, extractor="exiftool")
        if name in ("width", "height", "duration_seconds", "size_bytes"):
            field = FieldValue(
                field_name=name,
                value=str(value),
                value_type=VALUE_NUMBER,
                extractor="exiftool",
            )
        values.append(field)

    MetadataStore(db.connect()).store_result(
        media_id,
        ExtractionResult(
            path=f"/tmp/{media_id}",
            extractor="exiftool",
            status=ExtractorStatus.OK,
            media_type=MetaMediaType.IMAGE,
            fields=values,
        ),
    )


def make_tag(db, name: str) -> str:
    return TagRepository(db.connect()).create(name).tag_id


def assign(db, media_id: str, tag_id: str) -> None:
    TagRepository(db.connect()).assign(media_id, tag_id)


# --------------------------------------------------------------------------
# The criteria
# --------------------------------------------------------------------------


class TestRangeCriterion:
    def test_a_size_range_has_no_bounds_by_default(self) -> None:
        criterion = RangeCriterion.size()

        assert criterion.is_empty
        assert criterion.minimum is None
        assert criterion.maximum is None

    def test_a_size_range_keeps_its_bounds(self) -> None:
        criterion = RangeCriterion.size(100, 200)

        assert not criterion.is_empty
        assert criterion.numeric_bounds() == (100.0, 200.0)

    def test_a_date_range_keeps_its_field(self) -> None:
        criterion = RangeCriterion.date("2020-01-01", "2022-01-01", "creation_time")

        assert criterion.field_name == "creation_time"
        assert criterion.minimum == "2020-01-01"

    def test_a_range_describes_itself(self) -> None:
        criterion = RangeCriterion.size(1000, 2000)

        assert "1000" in criterion.describe()
        assert "2000" in criterion.describe()

    def test_a_range_with_only_a_minimum_describes_itself(self) -> None:
        criterion = RangeCriterion.resolution(2_000_000)

        assert "at least" in criterion.describe()

    def test_a_range_round_trips_through_data(self) -> None:
        criterion = RangeCriterion.duration(10, 20)

        restored = RangeCriterion.from_dict(criterion.to_dict())

        assert restored.kind is RangeKind.DURATION
        assert restored.numeric_bounds() == (10.0, 20.0)


class TestAdvancedQuery:
    def test_an_empty_query_is_empty(self) -> None:
        query = AdvancedQuery(media_types=())

        assert query.is_empty

    def test_a_query_with_a_range_is_not_empty(self) -> None:
        query = AdvancedQuery(ranges=[RangeCriterion.size(100)])

        assert not query.is_empty

    def test_a_query_with_a_tag_condition_is_not_empty(self) -> None:
        query = AdvancedQuery(tag_expression=TagExpression.tag("t1"))

        assert not query.is_empty

    def test_a_query_round_trips_through_json(self) -> None:
        query = AdvancedQuery(
            tag_expression=TagExpression.all_of(["t1", "t2"]),
            ranges=[RangeCriterion.size(100, 200), RangeCriterion.date("2020")],
            media_types=("image",),
        )

        restored = AdvancedQuery.from_json(query.to_json())

        assert restored.tag_expression is not None
        assert restored.tag_expression.tag_ids == ("t1", "t2")
        assert len(restored.ranges) == 2
        assert restored.media_types == ("image",)

    def test_a_broken_query_raises(self) -> None:
        with pytest.raises(QueryError):
            AdvancedQuery.from_json("not json")

    def test_a_query_describes_itself(self) -> None:
        query = AdvancedQuery(
            tag_expression=TagExpression.tag("t1"),
            ranges=[RangeCriterion.size(1000)],
            media_types=("image",),
        )

        text = query.describe({"t1": "holiday"})

        assert "holiday" in text
        assert "AND" in text


# --------------------------------------------------------------------------
# The search
# --------------------------------------------------------------------------


class TestAdvancedSearch:
    def test_a_tag_condition_matches(self, db) -> None:
        media = make_media(db, "a.jpg")
        tag = make_tag(db, "holiday")
        assign(db, media.media_id, tag)

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(
            tag_expression=TagExpression.tag(tag), media_types=("image",)
        )

        result = service.run(query)

        assert result.media_ids == (media.media_id,)

    def test_the_and_logic_requires_every_tag(self, db) -> None:
        media = make_media(db, "a.jpg")
        one = make_tag(db, "holiday")
        two = make_tag(db, "summer")
        assign(db, media.media_id, one)

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(
            tag_expression=TagExpression.all_of([one, two]), media_types=("image",)
        )

        assert service.run(query).is_empty

    def test_the_or_logic_requires_only_one_tag(self, db) -> None:
        media = make_media(db, "a.jpg")
        one = make_tag(db, "holiday")
        two = make_tag(db, "summer")
        assign(db, media.media_id, one)

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(
            tag_expression=TagExpression.any_of([one, two]), media_types=("image",)
        )

        assert service.run(query).media_ids == (media.media_id,)

    def test_the_not_logic_excludes(self, db) -> None:
        wanted = make_media(db, "a.jpg")
        unwanted = make_media(db, "b.jpg")
        tag = make_tag(db, "holiday")
        assign(db, unwanted.media_id, tag)

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(
            tag_expression=TagExpression.not_(TagExpression.tag(tag)),
            media_types=("image",),
        )

        result = service.run(query)

        assert wanted.media_id in result.media_ids
        assert unwanted.media_id not in result.media_ids

    def test_a_deleted_tag_matches_nothing(self, db) -> None:
        """An unknown tag must not widen the query."""
        media = make_media(db, "a.jpg")
        tag = make_tag(db, "holiday")
        assign(db, media.media_id, tag)
        db.connect().execute("DELETE FROM tags WHERE tag_id = ?", (tag,))
        db.connect().commit()

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(
            tag_expression=TagExpression.tag(tag), media_types=("image",)
        )

        result = service.run(query)

        assert result.is_empty
        assert result.unknown_tags == (tag,)

    def test_a_size_range_matches(self, db) -> None:
        small = make_media(db, "small.jpg", size=1000)
        big = make_media(db, "big.jpg", size=5000)

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(
            ranges=[RangeCriterion.size(2000, 6000)], media_types=("image",)
        )

        result = service.run(query)

        assert result.media_ids == (big.media_id,)
        assert small.media_id not in result.media_ids

    def test_a_size_range_with_only_a_minimum_matches(self, db) -> None:
        small = make_media(db, "small.jpg", size=1000)
        big = make_media(db, "big.jpg", size=5000)

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(ranges=[RangeCriterion.size(2000)], media_types=("image",))

        result = service.run(query)

        assert result.media_ids == (big.media_id,)

    def test_an_item_without_a_size_does_not_match_a_size_range(self, db) -> None:
        media = make_media(db, "a.jpg")
        db.connect().execute(
            "UPDATE logical_media SET size_bytes = NULL WHERE media_id = ?",
            (media.media_id,),
        )
        db.connect().commit()

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(ranges=[RangeCriterion.size(0, 10000)], media_types=("image",))

        assert service.run(query).is_empty

    def test_a_date_range_matches(self, db) -> None:
        old = make_media(db, "old.jpg")
        new = make_media(db, "new.jpg")
        set_metadata(db, old.media_id, {"creation_time": "2019-05-01T12:00:00Z"})
        set_metadata(db, new.media_id, {"creation_time": "2021-05-01T12:00:00Z"})

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(
            ranges=[RangeCriterion.date("2020-01-01", "2022-01-01")],
            media_types=("image",),
        )

        result = service.run(query)

        assert result.media_ids == (new.media_id,)
        assert old.media_id not in result.media_ids

    def test_a_date_range_reads_a_corrected_date(self, db) -> None:
        """A user who corrected the date means the corrected date."""
        media = make_media(db, "a.jpg")
        set_metadata(db, media.media_id, {"creation_time": "2019-05-01T12:00:00Z"})
        OverrideStore(db.connect()).set_override(
            media.media_id, "creation_time", "2021-05-01T12:00:00Z"
        )

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(
            ranges=[RangeCriterion.date("2020-01-01", "2022-01-01")],
            media_types=("image",),
        )

        assert service.run(query).media_ids == (media.media_id,)

    def test_a_resolution_range_matches(self, db) -> None:
        small = make_media(db, "small.jpg")
        big = make_media(db, "big.jpg")
        set_metadata(db, small.media_id, {"width": "640", "height": "480"})
        set_metadata(db, big.media_id, {"width": "4000", "height": "3000"})

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(
            ranges=[RangeCriterion.resolution(2_000_000)], media_types=("image",)
        )

        result = service.run(query)

        assert result.media_ids == (big.media_id,)
        assert small.media_id not in result.media_ids

    def test_an_item_without_a_resolution_does_not_match(self, db) -> None:
        media = make_media(db, "a.jpg")

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(
            ranges=[RangeCriterion.resolution(0, 100_000_000)], media_types=("image",)
        )

        assert service.run(query).is_empty

    def test_a_duration_range_matches(self, db) -> None:
        short = make_media(db, "short.mp4", media_type="video")
        long = make_media(db, "long.mp4", media_type="video")
        set_metadata(db, short.media_id, {"duration_seconds": "5"})
        set_metadata(db, long.media_id, {"duration_seconds": "120"})

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(
            ranges=[RangeCriterion.duration(60)], media_types=("video",)
        )

        result = service.run(query)

        assert result.media_ids == (long.media_id,)
        assert short.media_id not in result.media_ids

    def test_the_criteria_are_combined_with_and(self, db) -> None:
        """The exercise from Learning.md: holiday AND 2020-2025 AND >1920px."""
        wanted = make_media(db, "wanted.jpg")
        wrong_year = make_media(db, "wrong-year.jpg")
        wrong_size = make_media(db, "wrong-size.jpg")

        tag = make_tag(db, "vacation")
        assign(db, wanted.media_id, tag)
        assign(db, wrong_year.media_id, tag)
        assign(db, wrong_size.media_id, tag)

        set_metadata(db, wanted.media_id, {"creation_time": "2022-05-01T00:00:00Z",
                                           "width": "4000", "height": "3000"})
        set_metadata(db, wrong_year.media_id, {"creation_time": "2010-05-01T00:00:00Z",
                                               "width": "4000", "height": "3000"})
        set_metadata(db, wrong_size.media_id, {"creation_time": "2022-05-01T00:00:00Z",
                                               "width": "640", "height": "480"})

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(
            tag_expression=TagExpression.tag(tag),
            ranges=[
                RangeCriterion.date("2020-01-01", "2025-12-31"),
                RangeCriterion.resolution(1920 * 1920),
            ],
            media_types=("image",),
        )

        result = service.run(query)

        assert result.media_ids == (wanted.media_id,)

    def test_a_video_is_not_matched_by_an_image_query(self, db) -> None:
        make_media(db, "clip.mp4", media_type="video")

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(ranges=[RangeCriterion.size(0)], media_types=("image",))

        assert service.run(query).is_empty

    def test_a_deleted_item_never_matches(self, db) -> None:
        media = make_media(db, "a.jpg")
        db.connect().execute(
            "UPDATE logical_media SET deleted_at = '2024-01-01T00:00:00.000Z' "
            "WHERE media_id = ?",
            (media.media_id,),
        )
        db.connect().commit()

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(ranges=[RangeCriterion.size(0)], media_types=("image",))

        assert service.run(query).is_empty

    def test_the_result_reports_how_many_were_considered(self, db) -> None:
        make_media(db, "a.jpg")

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(ranges=[RangeCriterion.size(0)], media_types=("image",))

        assert service.run(query).considered == 1

    def test_the_count_is_available(self, db) -> None:
        make_media(db, "a.jpg")

        service = AdvancedSearchService(db.connect())
        query = AdvancedQuery(ranges=[RangeCriterion.size(0)], media_types=("image",))

        assert service.count(query) == 1


# --------------------------------------------------------------------------
# The saved queries
# --------------------------------------------------------------------------


class TestSavedSearches:
    def test_a_query_can_be_saved(self, db) -> None:
        service = SavedSearchService(db.connect())
        query = AdvancedQuery(ranges=[RangeCriterion.size(100)], media_types=("image",))

        saved = service.save("Big pictures", query)

        assert saved.name == "Big pictures"
        assert service.get(saved.saved_search_id) is not None

    def test_a_saved_query_comes_back_intact(self, db) -> None:
        service = SavedSearchService(db.connect())
        query = AdvancedQuery(
            tag_expression=TagExpression.all_of(["t1", "t2"]),
            ranges=[RangeCriterion.size(100, 200)],
            media_types=("image",),
        )

        saved = service.save("Mine", query)
        restored = service.get(saved.saved_search_id)

        assert restored is not None
        assert restored.query.tag_expression is not None
        assert restored.query.tag_expression.tag_ids == ("t1", "t2")
        assert restored.query.ranges[0].numeric_bounds() == (100.0, 200.0)

    def test_the_saved_queries_are_listed_by_name(self, db) -> None:
        service = SavedSearchService(db.connect())
        query = AdvancedQuery(ranges=[RangeCriterion.size(1)], media_types=("image",))

        service.save("Zebra", query)
        service.save("Apple", query)

        assert [s.name for s in service.list()] == ["Apple", "Zebra"]

    def test_a_saved_query_can_be_deleted(self, db) -> None:
        service = SavedSearchService(db.connect())
        query = AdvancedQuery(ranges=[RangeCriterion.size(1)], media_types=("image",))

        saved = service.save("Mine", query)

        assert service.delete(saved.saved_search_id)
        assert service.get(saved.saved_search_id) is None

    def test_a_saved_query_needs_a_name(self, db) -> None:
        service = SavedSearchService(db.connect())
        query = AdvancedQuery(ranges=[RangeCriterion.size(1)], media_types=("image",))

        with pytest.raises(QueryError):
            service.save("   ", query)

    def test_a_saved_query_can_be_renamed(self, db) -> None:
        service = SavedSearchService(db.connect())
        query = AdvancedQuery(ranges=[RangeCriterion.size(1)], media_types=("image",))

        saved = service.save("Old", query)
        renamed = service.rename(saved.saved_search_id, "New")

        assert renamed is not None
        assert renamed.name == "New"


# --------------------------------------------------------------------------
# The query builder
# --------------------------------------------------------------------------


class TestQueryBuilder:
    def test_the_builder_starts_with_no_criteria(self, app, db) -> None:
        builder = QueryBuilder(connection=db.connect())

        assert builder.query().is_empty

    def test_the_builder_makes_a_tag_condition(self, app, db) -> None:
        tag = make_tag(db, "holiday")
        builder = QueryBuilder(connection=db.connect())

        builder.tag_row.mode_combo.setCurrentIndex(
            builder.tag_row.mode_combo.findData(TagConditionMode.ALL.value)
        )
        builder.tag_row.tags_edit.setText("holiday")

        query = builder.query()

        assert query.tag_expression is not None
        assert query.tag_expression.tag_ids == (tag,)

    def test_the_builder_makes_an_any_condition(self, app, db) -> None:
        one = make_tag(db, "holiday")
        two = make_tag(db, "summer")
        builder = QueryBuilder(connection=db.connect())

        builder.tag_row.mode_combo.setCurrentIndex(
            builder.tag_row.mode_combo.findData(TagConditionMode.ANY.value)
        )
        builder.tag_row.tags_edit.setText("holiday, summer")

        query = builder.query()

        assert query.tag_expression is not None
        assert query.tag_expression.operator.value == "or"
        assert set(query.tag_expression.tag_ids) == {one, two}

    def test_the_builder_makes_a_none_condition(self, app, db) -> None:
        make_tag(db, "holiday")
        builder = QueryBuilder(connection=db.connect())

        builder.tag_row.mode_combo.setCurrentIndex(
            builder.tag_row.mode_combo.findData(TagConditionMode.NONE.value)
        )
        builder.tag_row.tags_edit.setText("holiday")

        query = builder.query()

        assert query.tag_expression is not None
        assert query.tag_expression.operator.value == "not"

    def test_the_builder_makes_an_except_condition(self, app, db) -> None:
        make_tag(db, "holiday")
        make_tag(db, "work")
        builder = QueryBuilder(connection=db.connect())

        builder.tag_row.mode_combo.setCurrentIndex(
            builder.tag_row.mode_combo.findData(TagConditionMode.ALL_EXCEPT.value)
        )
        builder.tag_row.tags_edit.setText("holiday, work")

        query = builder.query()

        assert query.tag_expression is not None
        assert len(query.tag_expression.tag_ids) == 2

    def test_an_unknown_tag_is_dropped_from_the_condition(self, app, db) -> None:
        builder = QueryBuilder(connection=db.connect())

        builder.tag_row.tags_edit.setText("no-such-tag")

        assert builder.query().tag_expression is None

    def test_the_builder_makes_a_size_range(self, app, db) -> None:
        builder = QueryBuilder(connection=db.connect())

        builder.size_row.use_minimum.setChecked(True)
        builder.size_row.minimum.setValue(1000)
        builder.size_row.use_maximum.setChecked(True)
        builder.size_row.maximum.setValue(5000)

        query = builder.query()

        assert query.ranges[1].numeric_bounds() == (1000.0, 5000.0)

    def test_the_builder_makes_a_date_range(self, app, db) -> None:
        builder = QueryBuilder(connection=db.connect())

        query = builder.query()

        assert query.ranges[0].kind is RangeKind.DATE

    def test_the_builder_makes_a_resolution_range(self, app, db) -> None:
        builder = QueryBuilder(connection=db.connect())

        builder.resolution_row.use_minimum.setChecked(True)
        builder.resolution_row.minimum.setValue(2_000_000)

        query = builder.query()

        assert query.ranges[2].numeric_bounds() == (2_000_000.0, None)

    def test_the_builder_makes_a_duration_range(self, app, db) -> None:
        builder = QueryBuilder(connection=db.connect())

        builder.duration_row.use_minimum.setChecked(True)
        builder.duration_row.minimum.setValue(30)

        query = builder.query()

        assert query.ranges[3].numeric_bounds() == (30.0, None)

    def test_the_builder_is_image_focused_by_default(self, app, db) -> None:
        builder = QueryBuilder(connection=db.connect())

        assert builder.query().media_types == ("image",)

    def test_the_builder_can_include_videos(self, app, db) -> None:
        builder = QueryBuilder(connection=db.connect())

        index = builder.type_combo.findData("")
        builder.type_combo.setCurrentIndex(index)

        assert builder.query().media_types == ()

    def test_a_query_can_be_loaded_back_into_the_builder(self, app, db) -> None:
        tag = make_tag(db, "holiday")
        builder = QueryBuilder(connection=db.connect())

        query = AdvancedQuery(
            tag_expression=TagExpression.tag(tag),
            ranges=[RangeCriterion.size(1000, 5000)],
            media_types=("image",),
        )
        builder.set_query(query)

        rebuilt = builder.query()

        assert rebuilt.tag_expression is not None
        assert rebuilt.tag_expression.tag_ids == (tag,)
        assert rebuilt.ranges[1].numeric_bounds() == (1000.0, 5000.0)

    def test_the_builder_emits_when_it_changes(self, app, db) -> None:
        builder = QueryBuilder(connection=db.connect())
        seen: list[bool] = []
        builder.queryChanged.connect(lambda: seen.append(True))

        builder.size_row.use_minimum.setChecked(True)

        assert seen


# --------------------------------------------------------------------------
# The panel
# --------------------------------------------------------------------------


class TestSearchPanel:
    def test_the_panel_starts_with_no_results(self, app, db, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        panel = SearchPanel(database=db)

        assert panel.grid.item_count() == 0

    def test_the_search_fills_the_grid(self, app, db, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        media = make_media(db, "a.jpg")
        panel = SearchPanel(database=db)

        panel.builder.size_row.use_minimum.setChecked(True)
        panel.builder.size_row.minimum.setValue(0)
        panel.builder.size_row.use_maximum.setChecked(True)
        panel.builder.size_row.maximum.setValue(100000)
        panel.run()

        assert panel.grid.item_count() == 1
        assert panel.results()[0].media_id == media.media_id

    def test_an_empty_query_runs_nothing(self, app, db, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        make_media(db, "a.jpg")
        panel = SearchPanel(database=db)

        panel.builder.type_combo.setCurrentIndex(
            panel.builder.type_combo.findData("")
        )
        panel.run()

        assert panel.grid.item_count() == 0
        assert "criterion" in panel.summary.text()

    def test_the_summary_describes_the_query(self, app, db, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        tag = make_tag(db, "holiday")
        panel = SearchPanel(database=db)

        panel.builder.tag_row.tags_edit.setText("holiday")
        panel.builder.size_row.use_minimum.setChecked(True)
        panel.builder.size_row.minimum.setValue(0)
        panel.builder.size_row.use_maximum.setChecked(True)
        panel.builder.size_row.maximum.setValue(100000)
        panel.run()

        assert "holiday" in panel.summary.text()

    def test_the_results_are_the_matching_items(self, app, db, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        wanted = make_media(db, "wanted.jpg")
        make_media(db, "other.jpg", size=999999)
        panel = SearchPanel(database=db)

        panel.builder.size_row.use_minimum.setChecked(True)
        panel.builder.size_row.minimum.setValue(0)
        panel.builder.size_row.use_maximum.setChecked(True)
        panel.builder.size_row.maximum.setValue(2000)
        panel.run()

        assert [i.media_id for i in panel.results()] == [wanted.media_id]

    def test_the_count_label_shows_the_number_of_results(
        self, app, db, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        make_media(db, "a.jpg")
        panel = SearchPanel(database=db)

        panel.builder.size_row.use_minimum.setChecked(True)
        panel.builder.size_row.minimum.setValue(0)
        panel.builder.size_row.use_maximum.setChecked(True)
        panel.builder.size_row.maximum.setValue(100000)
        panel.run()

        assert "1 result" in panel.count_label.text()

    def test_the_panel_can_save_a_query(self, app, db, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        panel = SearchPanel(database=db)

        panel.builder.size_row.minimum.setValue(100)
        panel.saved.save("Mine", panel.builder.query())

        assert [s.name for s in panel.saved.list()] == ["Mine"]

    def test_the_panel_refreshes_the_saved_list(self, app, db, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        panel = SearchPanel(database=db)

        panel.saved.save(
            "Mine", AdvancedQuery(ranges=[RangeCriterion.size(1)], media_types=("image",))
        )
        panel.builder.refresh_saved()

        assert panel.builder.saved_list.count() == 1

    def test_clearing_empties_the_results(self, app, db, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        make_media(db, "a.jpg")
        panel = SearchPanel(database=db)

        panel.builder.size_row.use_minimum.setChecked(True)
        panel.builder.size_row.minimum.setValue(0)
        panel.builder.size_row.use_maximum.setChecked(True)
        panel.builder.size_row.maximum.setValue(100000)
        panel.run()
        panel.clear()

        assert panel.grid.item_count() == 0

    def test_the_right_panel_follows_the_selection(
        self, app, db, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        media = make_media(db, "a.jpg")
        other = make_media(db, "b.jpg")
        panel = SearchPanel(database=db)

        panel.builder.size_row.use_minimum.setChecked(True)
        panel.builder.size_row.minimum.setValue(0)
        panel.builder.size_row.use_maximum.setChecked(True)
        panel.builder.size_row.maximum.setValue(100000)
        panel.run()

        assert panel.right_panel.mode == "hidden"

        panel.grid.select([media.media_id])
        assert panel.right_panel.mode == "preview"

        panel.grid.select([media.media_id, other.media_id], additive=True)
        assert panel.right_panel.mode == "bulk"

        panel.grid.clear_selection()
        assert panel.right_panel.mode == "hidden"

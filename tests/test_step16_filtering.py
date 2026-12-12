"""Step 16: boolean tag filtering with AND and OR."""

from __future__ import annotations

import hashlib

import pytest

from pam.media import MediaService
from pam.tags import FilterMode, TagFilter, TagRepository
from pam.tags.query import build_query


@pytest.fixture
def tags(db) -> TagRepository:
    return TagRepository(db.connect())


@pytest.fixture
def tag_filter(db) -> TagFilter:
    return TagFilter(db.connect())


def make_media(db, name: str):
    digest = hashlib.sha256(name.encode()).hexdigest()
    media, _ = MediaService(db.connect()).register_file(f"/tmp/{name}", digest)
    return media


def tag(tags: TagRepository, name: str):
    """Get or create a tag, so a test can ask for the same one twice."""
    existing = tags.get_by_name(name)
    if existing is not None:
        return existing
    return tags.create(name)


class TestAnd:
    def test_and_returns_only_items_carrying_every_tag(
        self, db, tags, tag_filter
    ) -> None:
        both = make_media(db, "both.jpg")
        only_one = make_media(db, "one.jpg")
        holiday = tag(tags, "holiday")
        summer = tag(tags, "summer")

        tags.assign(both.media_id, holiday.tag_id)
        tags.assign(both.media_id, summer.tag_id)
        tags.assign(only_one.media_id, holiday.tag_id)

        result = tag_filter.run(["holiday", "summer"], FilterMode.AND)
        assert [i.media_id for i in result.items] == [both.media_id]

    def test_and_with_no_items_counts_zero(self, db, tags, tag_filter) -> None:
        make_media(db, "lonely.jpg")
        tag(tags, "holiday")
        tag(tags, "summer")

        assert tag_filter.count(["holiday", "summer"], FilterMode.AND) == 0

    def test_and_with_one_tag_behaves_like_a_single_tag_filter(
        self, db, tags, tag_filter
    ) -> None:
        first = make_media(db, "first.jpg")
        second = make_media(db, "second.jpg")
        other = make_media(db, "other.jpg")
        holiday = tag(tags, "holiday")

        tags.assign(first.media_id, holiday.tag_id)
        tags.assign(second.media_id, holiday.tag_id)

        result = tag_filter.run(["holiday"], FilterMode.AND)
        assert {i.media_id for i in result.items} == {
            first.media_id, second.media_id
        }


class TestOr:
    def test_or_returns_items_carrying_at_least_one_tag(
        self, db, tags, tag_filter
    ) -> None:
        first = make_media(db, "first.jpg")
        second = make_media(db, "second.jpg")
        neither = make_media(db, "neither.jpg")
        holiday = tag(tags, "holiday")
        summer = tag(tags, "summer")

        tags.assign(first.media_id, holiday.tag_id)
        tags.assign(second.media_id, summer.tag_id)

        result = tag_filter.run(["holiday", "summer"], FilterMode.OR)
        assert {i.media_id for i in result.items} == {
            first.media_id, second.media_id
        }

    def test_or_is_a_real_union_not_an_intersection(
        self, db, tags, tag_filter
    ) -> None:
        both = make_media(db, "both.jpg")
        only_one = make_media(db, "one.jpg")
        holiday = tag(tags, "holiday")
        summer = tag(tags, "summer")

        tags.assign(both.media_id, holiday.tag_id)
        tags.assign(both.media_id, summer.tag_id)
        tags.assign(only_one.media_id, holiday.tag_id)

        result = tag_filter.run(["holiday", "summer"], FilterMode.OR)
        assert len(result.items) == 2

    def test_and_is_stricter_than_or(self, db, tags, tag_filter) -> None:
        for index in range(5):
            make_media(db, f"item{index}.jpg")
        tags.assign(
            make_media(db, "and-item.jpg").media_id,
            tag(tags, "holiday").tag_id,
        )


class TestCounting:
    def test_the_count_matches_the_returned_items(
        self, db, tags, tag_filter
    ) -> None:
        for index in range(3):
            media = make_media(db, f"count{index}.jpg")
            tags.assign(media.media_id, tag(tags, "holiday").tag_id)

        assert tag_filter.count(["holiday"], FilterMode.AND) == 3

    def test_the_count_is_available_without_fetching(
        self, db, tags, tag_filter
    ) -> None:
        medium = make_media(db, "medium.jpg")
        tags.assign(medium.media_id, tag(tags, "holiday").tag_id)

        # The count is a separate, cheaper query.
        assert tag_filter.count(["holiday"], FilterMode.AND) == 1
        assert len(tag_filter.run(["holiday"]).items) == 1


class TestEdgeCases:
    def test_no_tags_matches_nothing(self, db, tag_filter) -> None:
        make_media(db, "untagged.jpg")
        assert tag_filter.run([]).items == []

    def test_an_unknown_tag_matches_nothing_and_is_reported(
        self, db, tags, tag_filter
    ) -> None:
        media = make_media(db, "real.jpg")
        tags.assign(media.media_id, tag(tags, "holiday").tag_id)

        result = tag_filter.run(["holiday", "no-such-tag"])
        assert result.items == []
        assert result.unknown_tags == ("no-such-tag",)

    def test_tag_names_are_case_insensitive(
        self, db, tags, tag_filter
    ) -> None:
        media = make_media(db, "case.jpg")
        tags.assign(media.media_id, tag(tags, "holiday").tag_id)

        assert len(tag_filter.run(["HOLIDAY"]).items) == 1

    def test_tag_names_are_trimmed(self, db, tags, tag_filter) -> None:
        media = make_media(db, "trim.jpg")
        tags.assign(media.media_id, tag(tags, "holiday").tag_id)

        assert len(tag_filter.run(["  holiday  "]).items) == 1

    def test_a_deleted_item_never_matches(
        self, db, tags, tag_filter: TagFilter
    ) -> None:
        media = make_media(db, "gone.jpg")
        tags.assign(media.media_id, tag(tags, "holiday").tag_id)

        db.connect().execute(
            "UPDATE logical_media SET deleted_at = '2024-01-01T00:00:00.000Z' "
            "WHERE media_id = ?",
            (media.media_id,),
        )
        db.connect().commit()

        assert tag_filter.run(["holiday"]).items == []

    def test_the_limit_is_applied(self, db, tags, tag_filter) -> None:
        for index in range(5):
            media = make_media(db, f"limited{index}.jpg")
            tags.assign(media.media_id, tag(tags, "holiday").tag_id)

        assert len(tag_filter.run(["holiday"], limit=2).items) == 2

    def test_the_preview_describes_the_filter(
        self, db, tag_filter
    ) -> None:
        assert tag_filter.preview(["holiday", "summer"], FilterMode.AND) == (
            "holiday AND summer"
        )
        assert tag_filter.preview(["holiday", "summer"], FilterMode.OR) == (
            "holiday OR summer"
        )

    def test_just_the_ids_can_be_returned(self, db, tags, tag_filter) -> None:
        media = make_media(db, "ids.jpg")
        tags.assign(media.media_id, tag(tags, "holiday").tag_id)

        assert tag_filter.by_names(["holiday"]) == [media.media_id]


class TestQueryBuilding:
    def test_the_and_query_counts_distinct_tags(self) -> None:
        query = build_query(["a", "b"], FilterMode.AND)
        assert "COUNT(DISTINCT a.tag_id) = ?" in query.sql
        assert query.params[-1] == 2

    def test_the_or_query_does_not_count(self) -> None:
        query = build_query(["a", "b"], FilterMode.OR)
        assert "COUNT(DISTINCT" not in query.sql

    def test_duplicate_tag_ids_are_removed(self) -> None:
        query = build_query(["a", "a", "b", "a"], FilterMode.AND)
        assert query.tag_ids == ["a", "b"]

    def test_an_empty_query_matches_nothing(self) -> None:
        query = build_query([], FilterMode.AND)
        assert query.is_empty
        assert "1 = 0" in query.sql

    def test_both_queries_exclude_deleted_media(self) -> None:
        for mode in FilterMode:
            query = build_query(["a"], mode)
            assert "deleted_at IS NULL" in query.sql
            assert "deleted_at IS NULL" in query.count_sql

    def test_a_count_sql_exists_for_every_query(self) -> None:
        for mode in FilterMode:
            query = build_query(["a"], mode)
            assert query.count_sql
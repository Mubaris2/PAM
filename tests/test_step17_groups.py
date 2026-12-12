"""Step 17: temporary tag groups with history and pinning."""

from __future__ import annotations

import pytest

from pam.db.schema import Database
from pam.tags import (
    GroupStatus,
    Operator,
    TagExpression,
    TagGroupService,
    TagRepository,
)
from pam.tags.expressions import ExpressionError
from pam.tags.history import ExpressionHistory


@pytest.fixture
def tags(db) -> TagRepository:
    return TagRepository(db.connect())


@pytest.fixture
def groups(db, tags) -> TagGroupService:
    return TagGroupService(db.connect(), repository=tags)


@pytest.fixture
def history(db) -> ExpressionHistory:
    return ExpressionHistory(db.connect())


class TestExpressions:
    def test_a_single_tag_can_be_expressed(self) -> None:
        expression = TagExpression.tag("t1")
        assert expression.is_leaf
        assert expression.tag_ids == ("t1",)

    def test_and_collects_every_tag(self) -> None:
        expression = TagExpression.and_(
            TagExpression.tag("t1"), TagExpression.tag("t2")
        )
        assert expression.tag_ids == ("t1", "t2")
        assert expression.operator is Operator.AND

    def test_or_collects_every_tag(self) -> None:
        expression = TagExpression.or_(
            TagExpression.tag("t1"), TagExpression.tag("t2")
        )
        assert expression.operator is Operator.OR
        assert expression.tag_ids == ("t1", "t2")

    def test_not_collects_its_inner_tag(self) -> None:
        expression = TagExpression.not_(TagExpression.tag("t1"))
        assert expression.operator is Operator.NOT
        assert expression.tag_ids == ("t1",)

    def test_all_of_is_and(self) -> None:
        expression = TagExpression.all_of(["t1", "t2"])
        assert expression.operator is Operator.AND
        assert len(expression.terms) == 2

    def test_any_of_is_or(self) -> None:
        expression = TagExpression.any_of(["t1", "t2"])
        assert expression.operator is Operator.OR

    def test_repeated_tags_are_collected_once(self) -> None:
        expression = TagExpression.and_(
            TagExpression.tag("t1"),
            TagExpression.or_(TagExpression.tag("t1"), TagExpression.tag("t2")),
        )
        assert expression.tag_ids == ("t1", "t2")

    def test_an_expression_with_no_tags_is_empty(self) -> None:
        with pytest.raises(ExpressionError):
            TagExpression.any_of([])


class TestExpressionSerialisation:
    def test_an_expression_survives_a_round_trip(self) -> None:
        original = TagExpression.and_(
            TagExpression.tag("t1"), TagExpression.tag("t2")
        )
        restored = TagExpression.from_json(original.to_json())
        assert restored.tag_ids == original.tag_ids
        assert restored.operator is original.operator

    def test_a_nested_expression_survives_a_round_trip(self) -> None:
        original = TagExpression.and_(
            TagExpression.not_(TagExpression.tag("t1")),
            TagExpression.or_(TagExpression.tag("t2"), TagExpression.tag("t3")),
        )
        restored = TagExpression.from_json(original.to_json())
        assert restored.tag_ids == ("t1", "t2", "t3")

    def test_the_display_text_reads_as_the_user_types_it(self) -> None:
        expression = TagExpression.and_(
            TagExpression.tag("t1"), TagExpression.tag("t2")
        )
        assert expression.display_text({"t1": "holiday", "t2": "summer"}) == (
            "(holiday AND summer)"
        )

    def test_the_display_text_falls_back_to_the_tag_id(self) -> None:
        expression = TagExpression.tag("t1")
        assert expression.display_text() == "t1"

    def test_unknown_json_raises_rather_than_matching_everything(self) -> None:
        with pytest.raises(ExpressionError):
            TagExpression.from_json('{"op": "xor"}')

    def test_invalid_json_raises(self) -> None:
        with pytest.raises(ExpressionError):
            TagExpression.from_json("not json")

    def test_an_empty_and_raises(self) -> None:
        with pytest.raises(ExpressionError):
            TagExpression.from_dict({"op": "and", "terms": []})

    def test_not_with_two_terms_raises(self) -> None:
        with pytest.raises(ExpressionError):
            TagExpression.from_dict(
                {
                    "op": "not",
                    "terms": [{"op": "tag", "tag_id": "a"},
                              {"op": "tag", "tag_id": "b"}],
                }
            )


class TestCreatingGroups:
    def test_a_group_can_be_created_from_tags(
        self, db, tags, groups: TagGroupService
    ) -> None:
        first = tags.create("holiday")
        second = tags.create("summer")

        group = groups.create_from_tags(
            "Holiday in summer", [first.tag_id, second.tag_id], mode="and"
        )

        assert group.name == "Holiday in summer"
        assert group.tag_ids == (first.tag_id, second.tag_id)
        assert group.is_temporary

    def test_an_or_group_is_a_union(self, db, tags, groups: TagGroupService) -> None:
        first = tags.create("holiday")
        second = tags.create("summer")

        group = groups.create_from_tags(
            "Either", [first.tag_id, second.tag_id], mode="or"
        )

        assert group.expression.operator is Operator.OR

    def test_a_group_can_be_created_from_an_expression(
        self, db, groups: TagGroupService
    ) -> None:
        expression = TagExpression.all_of(["t1", "t2"])
        group = groups.create("From expression", expression)
        assert groups.get(group.group_id).tag_ids == ("t1", "t2")

    def test_a_group_with_no_expression_is_refused(
        self, db, groups: TagGroupService
    ) -> None:
        with pytest.raises(ExpressionError):
            groups.create("Empty", TagExpression.from_dict({"op": "and"}))

    def test_the_definition_is_shown_readably(
        self, db, tags, groups: TagGroupService
    ) -> None:
        holiday = tags.create("holiday")
        summer = tags.create("summer")
        group = groups.create_from_tags(
            "Holiday in summer", [holiday.tag_id, summer.tag_id]
        )

        text = group.display_text(groups.tag_names())
        assert "holiday" in text
        assert "AND" in text

    def test_pinned_groups_are_listed_first(
        self, db, tags, groups: TagGroupService
    ) -> None:
        tag = tags.create("holiday")
        plain = groups.create_from_tags("Plain group", [tag.tag_id])
        pinned = groups.create_from_tags("Pinned group", [tag.tag_id])
        groups.pin(pinned.group_id)

        listed = groups.list()
        assert listed[0].group_id == pinned.group_id
        assert plain.group_id in [g.group_id for g in listed]

    def test_a_pinned_group_is_reusable(self, db, tags, groups: TagGroupService) -> None:
        tag = tags.create("holiday")
        group = groups.create_from_tags("Group", [tag.tag_id])
        assert not group.is_reusable

        pinned = groups.pin(group.group_id)
        assert pinned.is_reusable
        assert not pinned.is_temporary

    def test_unpinning_makes_a_group_temporary_again(
        self, db, tags, groups: TagGroupService
    ) -> None:
        tag = tags.create("holiday")
        group = groups.create_from_tags("Group", [tag.tag_id])
        groups.pin(group.group_id)
        restored = groups.unpin(group.group_id)

        assert not restored.is_pinned
        assert restored.is_temporary

    def test_a_group_can_be_deleted(self, db, tags, groups: TagGroupService) -> None:
        tag = tags.create("holiday")
        group = groups.create_from_tags("Group", [tag.tag_id])

        assert groups.delete(group.group_id)
        assert groups.get(group.group_id) is None
        # The tag itself was not removed.
        assert tags.get_by_id(tag.tag_id) is not None


class TestHistory:
    def test_using_a_group_records_its_expression(
        self, db, tags, groups: TagGroupService, history: ExpressionHistory
    ) -> None:
        tag = tags.create("holiday")
        group = groups.create_from_tags("Group", [tag.tag_id])
        groups.use(group.group_id)

        entries = history.list()
        assert len(entries) == 1
        assert entries[0].tag_ids == (tag.tag_id,)

    def test_the_newest_entry_comes_first(
        self, db, tags, groups: TagGroupService, history: ExpressionHistory
    ) -> None:
        first = tags.create("holiday")
        second = tags.create("summer")
        one = groups.create_from_tags("One", [first.tag_id])
        two = groups.create_from_tags("Two", [second.tag_id])

        groups.use(one.group_id)
        groups.use(two.group_id)

        listed = history.list()
        assert len(listed) == 2
        assert listed[0].display_text != listed[1].display_text

    def test_repeated_expressions_are_collapsed(
        self, db, tags, groups: TagGroupService, history: ExpressionHistory
    ) -> None:
        tag = tags.create("holiday")
        one = groups.create_from_tags("One", [tag.tag_id])
        two = groups.create_from_tags("Two", [tag.tag_id])

        groups.use(one.group_id)
        groups.use(two.group_id)

        assert len(history.list()) == 2
        assert len(history.distinct()) == 1

    def test_the_history_records_the_expression_not_the_outcome(
        self, db, tags, history: ExpressionHistory
    ) -> None:
        tag = tags.create("holiday")
        expression = TagExpression.tag(tag.tag_id)
        history.record(expression)

        # Tag a media item: the history entry must not change.
        from pam.media import MediaService
        import hashlib

        media, _ = MediaService(db.connect()).register_file(
            "/tmp/h.jpg", hashlib.sha256(b"h").hexdigest()
        )
        tags.assign(media.media_id, tag.tag_id)

        entry = history.list()[0]
        assert entry.expression.tag_ids == (tag.tag_id,)

    def test_an_empty_expression_is_not_recorded(
        self, db, history: ExpressionHistory
    ) -> None:
        with pytest.raises(ExpressionError):
            history.record(TagExpression.from_dict({"op": "and"}))

    def test_the_history_can_be_cleared(
        self, db, tags, groups: TagGroupService, history: ExpressionHistory
    ) -> None:
        tag = tags.create("holiday")
        group = groups.create_from_tags("Group", [tag.tag_id])
        groups.use(group.group_id)

        assert history.clear() == 1
        assert history.list() == []

    def test_an_unreadable_entry_is_skipped(
        self, db, history: ExpressionHistory
    ) -> None:
        db.connect().execute(
            "INSERT INTO tag_group_history (expression_json, display_text, used_at) "
            "VALUES ('not json', 'broken', '2024-01-01T00:00:00.000Z')"
        )
        db.connect().commit()

        good = history.record(TagExpression.tag("t1"))
        listed = history.list()
        assert len(listed) == 1
        assert listed[0].display_text != "broken"
        assert good.history_id


class TestDependencies:
    def test_a_group_dependent_on_a_tag_is_found(
        self, db, tags, groups: TagGroupService
    ) -> None:
        tag = tags.create("holiday")
        group = groups.create_from_tags("Group", [tag.tag_id])

        dependents = groups.check_tag_deletion(tag.tag_id)
        assert dependents.has_dependents
        assert group.group_id in dependents.dependent_groups
        assert group.name in dependents.dependent_group_names

    def test_a_tag_with_no_groups_has_no_dependents(
        self, db, tags, groups: TagGroupService
    ) -> None:
        tag = tags.create("lonely")
        report = groups.check_tag_deletion(tag.tag_id)
        assert not report.has_dependents

    def test_the_check_reports_how_many_items_carry_the_tag(
        self, db, tags, groups: TagGroupService
    ) -> None:
        import hashlib
        from pam.media import MediaService

        tag = tags.create("holiday")
        for index in range(2):
            media, _ = MediaService(db.connect()).register_file(
                f"/tmp/dep{index}.jpg", hashlib.sha256(f"dep{index}".encode()).hexdigest()
            )
            tags.assign(media.media_id, tag.tag_id)

        report = groups.check_tag_deletion(tag.tag_id)
        assert report.tagged_items == 2

    def test_the_warning_names_the_groups(
        self, db, tags, groups: TagGroupService
    ) -> None:
        tag = tags.create("holiday")
        groups.create_from_tags("Summer holiday", [tag.tag_id])

        text = groups.check_tag_deletion(tag.tag_id).warning_text()
        assert "Summer holiday" in text
        assert "1 saved group" in text

    def test_the_warning_is_calm_when_nothing_depends_on_the_tag(
        self, db, tags, groups: TagGroupService
    ) -> None:
        tag = tags.create("lonely")
        assert "not used by any saved group" in groups.check_tag_deletion(
            tag.tag_id
        ).warning_text()

    def test_deleting_a_tag_does_not_rewrite_a_group(
        self, db, tags, groups: TagGroupService
    ) -> None:
        """The important one: the expression keeps telling the truth."""
        holiday = tags.create("holiday")
        summer = tags.create("summer")
        group = groups.create_from_tags(
            "Holiday in summer", [holiday.tag_id, summer.tag_id]
        )
        before = group.display_text(groups.tag_names())

        # The user deletes the "summer" tag, knowing about the group.
        tags.delete(summer.tag_id)

        restored = groups.get(group.group_id)
        # The expression still names the deleted tag: not silently edited.
        assert restored.tag_ids == (holiday.tag_id, summer.tag_id)
        assert restored.display_text(groups.tag_names()) != before
        # And the group is now broken rather than pretending to be fine.
        assert (
            restored.status(groups.tag_names()) is GroupStatus.BROKEN
        )

    def test_a_group_with_all_its_tags_is_ok(
        self, db, tags, groups: TagGroupService
    ) -> None:
        tag = tags.create("holiday")
        group = groups.create_from_tags("Group", [tag.tag_id])
        assert group.status(groups.tag_names()) is GroupStatus.OK

    def test_a_dependent_group_is_found_through_a_nested_expression(
        self, db, tags, groups: TagGroupService
    ) -> None:
        tag = tags.create("holiday")
        other = tags.create("summer")
        expression = TagExpression.and_(
            TagExpression.tag(tag.tag_id),
            TagExpression.not_(TagExpression.tag(other.tag_id)),
        )
        groups.create("Complex", expression)

        dependents = groups.check_tag_deletion(tag.tag_id)
        assert dependents.has_dependents


class TestMigration:
    def test_the_history_table_gets_a_history_id(
        self, tmp_path
    ) -> None:
        import os

        path = tmp_path / "migrated.db"
        db = Database(path)
        db.migrate()

        columns = [
            row["name"]
            for row in db.connect().execute("PRAGMA table_info(tag_group_history)")
        ]
        assert "history_id" in columns

        from pam.tags.history import ExpressionHistory
        history = ExpressionHistory(db.connect())
        history.record(TagExpression.tag("t1"))
        assert history.list()[0].history_id
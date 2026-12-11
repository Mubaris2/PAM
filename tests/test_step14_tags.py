"""Step 14: tags with stable ids, autocomplete, and manual assignment."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pam.tags import (
    AssignmentType,
    DuplicateTagError,
    FAMILY_AND_FRIENDS,
    InvalidTagName,
    TagAutocomplete,
    TagRepository,
)


@pytest.fixture
def tags(db) -> TagRepository:
    return TagRepository(db.connect())


@pytest.fixture
def media(db) -> list[str]:
    """Three logical media items."""
    from pam.media import MediaService

    service = MediaService(db.connect())
    ids = []
    for index in range(3):
        digest = hashlib.sha256(f"tag content {index}".encode()).hexdigest()
        item, _ = service.register_file(
            f"/tmp/tag-source-{index}.jpg", digest
        )
        ids.append(item.media_id)
    return ids


class TestCreatingTags:
    def test_a_tag_has_a_stable_id(self, tags: TagRepository) -> None:
        tag = tags.create("holiday")
        assert tag.tag_id
        assert tag.name == "holiday"

    def test_two_tags_with_different_names_have_different_ids(
        self, tags: TagRepository
    ) -> None:
        first = tags.create("holiday")
        second = tags.create("birthday")
        assert first.tag_id != second.tag_id

    def test_a_duplicate_name_is_refused(self, tags: TagRepository) -> None:
        tags.create("holiday")
        with pytest.raises(DuplicateTagError):
            tags.create("holiday")

    def test_a_duplicate_name_is_refused_ignoring_case(
        self, tags: TagRepository
    ) -> None:
        tags.create("Holiday")
        with pytest.raises(DuplicateTagError):
            tags.create("holiday")

    def test_the_duplicate_error_points_at_the_existing_tag(
        self, tags: TagRepository
    ) -> None:
        first = tags.create("holiday")
        with pytest.raises(DuplicateTagError) as info:
            tags.create("holiday")
        assert info.value.existing_tag_id == first.tag_id

    def test_a_name_is_trimmed(self, tags: TagRepository) -> None:
        tag = tags.create("  holiday  ")
        assert tag.name == "holiday"

    def test_a_trimmed_name_still_catches_a_duplicate(
        self, tags: TagRepository
    ) -> None:
        tags.create("holiday")
        with pytest.raises(DuplicateTagError):
            tags.create("  holiday  ")

    def test_an_empty_name_is_refused(self, tags: TagRepository) -> None:
        with pytest.raises(InvalidTagName):
            tags.create("")

    def test_a_whitespace_only_name_is_refused(self, tags: TagRepository) -> None:
        with pytest.raises(InvalidTagName):
            tags.create("   ")

    def test_create_if_missing_reuses_an_existing_tag(
        self, tags: TagRepository
    ) -> None:
        first, created = tags.create_if_missing("holiday")
        assert created

        second, created_again = tags.create_if_missing("holiday")
        assert not created_again
        assert second.tag_id == first.tag_id
        assert tags.count() == 1


class TestRenaming:
    def test_renaming_keeps_the_tag_id(self, tags: TagRepository) -> None:
        tag = tags.create("vacation2024")
        renamed = tags.rename(tag.tag_id, "vacation-2024")

        assert renamed.tag_id == tag.tag_id
        assert renamed.name == "vacation-2024"

    def test_renaming_keeps_the_assignments(
        self, tags: TagRepository, media
    ) -> None:
        tag = tags.create("vacation2024")
        tags.assign(media[0], tag.tag_id)

        tags.rename(tag.tag_id, "vacation-2024")

        assert [t.name for t in tags.tags_for_media(media[0])] == ["vacation-2024"]
        assert tags.media_for_tag(tag.tag_id) == [media[0]]

    def test_renaming_onto_an_existing_name_is_refused(
        self, tags: TagRepository
    ) -> None:
        tags.create("holiday")
        other = tags.create("birthday")
        with pytest.raises(DuplicateTagError):
            tags.rename(other.tag_id, "holiday")


class TestAssignment:
    def test_a_tag_can_be_applied_to_an_item(self, tags: TagRepository, media) -> None:
        tag = tags.create("holiday")
        tags.assign(media[0], tag.tag_id)

        assert [t.name for t in tags.tags_for_media(media[0])] == ["holiday"]
        assert tags.media_for_tag(tag.tag_id) == [media[0]]

    def test_tagging_twice_is_not_an_error(
        self, tags: TagRepository, media
    ) -> None:
        tag = tags.create("holiday")
        tags.assign(media[0], tag.tag_id)
        tags.assign(media[0], tag.tag_id)

        assert tags.count_for_media(media[0]) == 1

    def test_a_tag_can_be_removed(self, tags: TagRepository, media) -> None:
        tag = tags.create("holiday")
        tags.assign(media[0], tag.tag_id)
        tags.unassign(media[0], tag.tag_id)

        assert tags.tags_for_media(media[0]) == []

    def test_all_tags_can_be_cleared(self, tags: TagRepository, media) -> None:
        first = tags.create("holiday")
        second = tags.create("birthday")
        tags.assign(media[0], first.tag_id)
        tags.assign(media[0], second.tag_id)

        assert tags.clear(media[0]) == 2
        assert tags.tags_for_media(media[0]) == []


class TestBulkAssignment:
    def test_a_tag_can_be_applied_to_many_items(
        self, tags: TagRepository, media
    ) -> None:
        tag = tags.create("holiday")
        made = tags.assign_many(media, tag.tag_id)

        assert made == 3
        for media_id in media:
            assert [t.name for t in tags.tags_for_media(media_id)] == ["holiday"]

    def test_bulk_assignment_reports_only_the_new_ones(
        self, tags: TagRepository, media
    ) -> None:
        tag = tags.create("holiday")
        tags.assign(media[0], tag.tag_id)

        made = tags.assign_many(media, tag.tag_id)
        assert made == 2

    def test_bulk_assignment_by_name_creates_the_tag(
        self, tags: TagRepository, media
    ) -> None:
        tag, made = tags.assign_tag_to_many_by_name(media, "holiday")

        assert tag.name == "holiday"
        assert made == 3
        assert tags.count() == 1

    def test_bulk_assignment_by_name_reuses_an_existing_tag(
        self, tags: TagRepository, media
    ) -> None:
        first, _ = tags.assign_tag_to_many_by_name(media, "holiday")
        second, made = tags.assign_tag_to_many_by_name(media, "holiday")

        assert second.tag_id == first.tag_id
        assert made == 0
        assert tags.count() == 1


class TestAutocomplete:
    def test_suggestions_match_a_prefix(self, tags: TagRepository) -> None:
        tags.create("holiday")
        tags.create("holiday2024")
        tags.create("birthday")

        names = TagAutocomplete(tags).complete("hol")
        assert names == ["holiday", "holiday2024"]

    def test_suggestions_ignore_case(self, tags: TagRepository) -> None:
        tags.create("Holiday")
        assert TagAutocomplete(tags).complete("hol") == ["Holiday"]
        assert TagAutocomplete(tags).complete("HOL") == ["Holiday"]

    def test_an_empty_prefix_suggests_nothing(
        self, tags: TagRepository
    ) -> None:
        tags.create("holiday")
        assert TagAutocomplete(tags).complete("") == []
        assert TagAutocomplete(tags).complete("   ") == []

    def test_a_prefix_that_matches_nothing_suggests_nothing(
        self, tags: TagRepository
    ) -> None:
        tags.create("holiday")
        assert TagAutocomplete(tags).complete("zzz") == []

    def test_an_exact_match_comes_first(self, tags: TagRepository) -> None:
        tags.create("holiday")
        tags.create("holiday2024")
        assert TagAutocomplete(tags).complete("holiday")[0] == "holiday"

    def test_suggestions_carry_the_tag_id(self, tags: TagRepository) -> None:
        tag = tags.create("holiday")
        suggestions = TagAutocomplete(tags).suggest("hol")
        assert suggestions[0].tag_id == tag.tag_id
        assert suggestions[0].label == "holiday"

    def test_the_number_of_suggestions_is_limited(
        self, tags: TagRepository
    ) -> None:
        for index in range(20):
            tags.create(f"holiday{index}")
        assert len(TagAutocomplete(tags).suggest("hol", limit=5)) == 5


class TestGroups:
    def test_a_group_can_be_created(self, tags: TagRepository) -> None:
        group = tags.create_group(FAMILY_AND_FRIENDS)
        assert group.name == "family and friends"
        assert group.is_temporary

    def test_the_family_and_friends_wording_is_exact(self) -> None:
        assert FAMILY_AND_FRIENDS == "family and friends"

    def test_a_group_can_hold_tags(self, tags: TagRepository) -> None:
        alice = tags.create("alice")
        bob = tags.create("bob")
        group = tags.create_group(FAMILY_AND_FRIENDS, [alice.tag_id, bob.tag_id])

        assert tags.group_tag_ids(group.group_id) == [alice.tag_id, bob.tag_id]

    def test_dependent_groups_can_be_found(self, tags: TagRepository) -> None:
        alice = tags.create("alice")
        group = tags.create_group(FAMILY_AND_FRIENDS, [alice.tag_id])

        assert tags.dependent_groups(alice.tag_id) == [group.group_id]

    def test_an_unused_tag_has_no_dependent_groups(
        self, tags: TagRepository
    ) -> None:
        alice = tags.create("alice")
        assert tags.dependent_groups(alice.tag_id) == []


class TestDeleting:
    def test_deleting_a_tag_removes_its_assignments(
        self, tags: TagRepository, media
    ) -> None:
        tag = tags.create("holiday")
        tags.assign(media[0], tag.tag_id)

        removed = tags.delete(tag.tag_id)

        assert removed == 1
        assert tags.get_by_id(tag.tag_id) is None
        assert tags.count_for_media(media[0]) == 0

    def test_the_assignment_type_is_recorded(
        self, tags: TagRepository, media
    ) -> None:
        tag = tags.create("holiday")
        tags.assign(media[0], tag.tag_id, AssignmentType.AUTOMATIC)

        assignments = tags.assignments_for_media(media[0])
        assert assignments[0].assignment_type is AssignmentType.AUTOMATIC

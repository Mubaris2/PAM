"""Storing tags and their assignments.

The repository is where two guarantees live:

* **Duplicate tag names are impossible.** The database forbids them
  (``name`` is ``UNIQUE COLLATE NOCASE``) so "Holiday" and "holiday"
  cannot both exist, and the repository turns that into a clear
  ``DuplicateTagError`` instead of a raw integrity error.
* **Assignments are idempotent.** Tagging the same item twice is not an
  error, because the primary concern is that the item *has* the tag.
"""

from __future__ import annotations

import sqlite3

from pam.tags.models import (
    AssignmentType,
    DuplicateTagError,
    Tag,
    TagAssignment,
    TagGroup,
    utc_now,
    validate_tag_name,
)


class TagRepository:
    """Reads and writes tags, assignments, and groups."""

    def __init__(self, connection):
        self.connection = connection

    # -- creating and renaming -------------------------------------------

    def create(self, name: str, tag_id: str | None = None) -> Tag:
        """Create a tag.

        The name is validated first, so an empty name never reaches the
        database. A duplicate name raises ``DuplicateTagError`` and
        returns the existing tag, so the caller can decide what to do.
        """
        cleaned = validate_tag_name(name)

        existing = self.get_by_name(cleaned)
        if existing is not None:
            raise DuplicateTagError(cleaned, existing_tag_id=existing.tag_id)

        from pam.tags.models import new_tag_id

        tag = Tag(tag_id=tag_id or new_tag_id(), name=cleaned)
        try:
            self.connection.execute(
                "INSERT INTO tags (tag_id, name, created_at) VALUES (?, ?, ?)",
                (tag.tag_id, tag.name, tag.created_at),
            )
        except sqlite3.IntegrityError as exc:
            # Someone created it between the check and the insert.
            existing = self.get_by_name(cleaned)
            if existing is not None:
                raise DuplicateTagError(cleaned, existing.tag_id) from exc
            raise
        self.connection.commit()
        return tag

    def create_if_missing(self, name: str) -> tuple[Tag, bool]:
        """Create the tag, or return the one that already exists.

        This is what the UI should use while the user types: tagging
        something with a name that is already taken simply uses the
        existing tag rather than failing.
        """
        try:
            return self.create(name), True
        except DuplicateTagError as exc:
            existing = self.get_by_id(exc.existing_tag_id)
            if existing is None:  # pragma: no cover - defensive
                raise
            return existing, False

    def rename(self, tag_id: str, name: str) -> Tag:
        """Rename a tag.

        The tag id is untouched, so every assignment survives. A name
        that another tag already has is refused.
        """
        cleaned = validate_tag_name(name)
        existing = self.get_by_name(cleaned)
        if existing is not None and existing.tag_id != tag_id:
            raise DuplicateTagError(cleaned, existing_tag_id=existing.tag_id)

        self.connection.execute(
            "UPDATE tags SET name = ? WHERE tag_id = ?", (cleaned, tag_id)
        )
        self.connection.commit()
        updated = self.get_by_id(tag_id)
        if updated is None:  # pragma: no cover - defensive
            raise DuplicateTagError(cleaned)
        return updated

    def delete(self, tag_id: str, force: bool = False) -> int:
        """Remove a tag and its assignments, returning what was removed.

        Deleting is destructive, so the caller is expected to have
        checked for dependent groups first. The database's foreign key
        takes the assignments with the tag, which is why this returns
        how many were dropped rather than leaving them orphaned.

        A group that refers to this tag is *not* rewritten. Its
        expression keeps naming the tag that no longer exists, and the
        group is reported as broken instead. Silently editing the
        expression away would change what the group means without the
        user asking, and that kind of quiet change is impossible to
        notice later.
        """
        assignments = self.count_for_tag(tag_id)
        self.connection.execute(
            "DELETE FROM tags WHERE tag_id = ?", (tag_id,)
        )
        self.connection.commit()
        return assignments

    # -- looking things up ------------------------------------------------

    def get_by_id(self, tag_id: str) -> Tag | None:
        row = self.connection.execute(
            "SELECT tag_id, name, created_at FROM tags WHERE tag_id = ?",
            (tag_id,),
        ).fetchone()
        return Tag.from_row(row) if row else None

    def get_by_name(self, name: str) -> Tag | None:
        """Find a tag by its name, ignoring case and outer whitespace.

        ``tags.name`` is ``UNIQUE COLLATE NOCASE``, so a case-insensitive
        lookup finds the one tag that can possibly exist. Whitespace is
        stripped so a stray space does not create a near-duplicate.
        """
        cleaned = validate_tag_name(name)
        row = self.connection.execute(
            "SELECT tag_id, name, created_at FROM tags WHERE name = ? COLLATE NOCASE",
            (cleaned,),
        ).fetchone()
        return Tag.from_row(row) if row else None

    def list_all(self) -> list[Tag]:
        """Every tag, ordered by name."""
        rows = self.connection.execute(
            "SELECT tag_id, name, created_at FROM tags ORDER BY name COLLATE NOCASE"
        ).fetchall()
        return [Tag.from_row(row) for row in rows]

    def exists(self, name: str) -> bool:
        return self.get_by_name(name) is not None

    def count(self) -> int:
        row = self.connection.execute("SELECT COUNT(*) AS n FROM tags").fetchone()
        return int(row["n"])

    # -- assigning --------------------------------------------------------

    def assign(self, media_id: str, tag_id: str,
               assignment_type: AssignmentType = AssignmentType.MANUAL) -> None:
        """Attach one tag to one media item.

        Tagging twice is not an error: the ``UNIQUE (media_id, tag_id)``
        constraint means the second attempt simply does nothing, which is
        the right outcome — the item has the tag either way.
        """
        self.connection.execute(
            "INSERT OR IGNORE INTO tag_assignments "
            "(media_id, tag_id, assignment_type, assigned_at) VALUES (?, ?, ?, ?)",
            (media_id, tag_id, assignment_type.value, utc_now()),
        )
        self.connection.commit()

    def assign_many(self, media_ids: list[str], tag_id: str,
                    assignment_type: AssignmentType = AssignmentType.MANUAL) -> int:
        """Attach one tag to many media items.

        Returns how many new assignments were made, so the caller can
        tell the user what happened rather than claiming a bulk action
        changed everything when most of it was already tagged.
        """
        made = 0
        for media_id in media_ids:
            before = self.count_for_media(media_id)
            self.assign(media_id, tag_id, assignment_type)
            if self.count_for_media(media_id) > before:
                made += 1
        return made

    def assign_tag_to_many_by_name(self, media_ids: list[str], name: str,
                                   assignment_type: AssignmentType = AssignmentType.MANUAL
                                   ) -> tuple[Tag, int]:
        """Tag many items with a tag that may not exist yet."""
        tag, _created = self.create_if_missing(name)
        return tag, self.assign_many(media_ids, tag.tag_id, assignment_type)

    def unassign(self, media_id: str, tag_id: str) -> None:
        """Remove one tag from one media item."""
        self.connection.execute(
            "DELETE FROM tag_assignments WHERE media_id = ? AND tag_id = ?",
            (media_id, tag_id),
        )
        self.connection.commit()

    def clear(self, media_id: str) -> int:
        """Remove every tag from one media item."""
        count = self.count_for_media(media_id)
        self.connection.execute(
            "DELETE FROM tag_assignments WHERE media_id = ?", (media_id,)
        )
        self.connection.commit()
        return count

    # -- what is tagged ---------------------------------------------------

    def tags_for_media(self, media_id: str) -> list[Tag]:
        rows = self.connection.execute(
            "SELECT t.tag_id, t.name, t.created_at "
            "FROM tags t JOIN tag_assignments a ON a.tag_id = t.tag_id "
            "WHERE a.media_id = ? ORDER BY t.name COLLATE NOCASE",
            (media_id,),
        ).fetchall()
        return [Tag.from_row(row) for row in rows]

    def media_for_tag(self, tag_id: str) -> list[str]:
        rows = self.connection.execute(
            "SELECT media_id FROM tag_assignments WHERE tag_id = ? "
            "ORDER BY assigned_at",
            (tag_id,),
        ).fetchall()
        return [row["media_id"] for row in rows]

    def assignments_for_media(self, media_id: str) -> list[TagAssignment]:
        rows = self.connection.execute(
            "SELECT media_id, tag_id, assignment_type, assigned_at "
            "FROM tag_assignments WHERE media_id = ? ORDER BY assigned_at",
            (media_id,),
        ).fetchall()
        return [TagAssignment.from_row(row) for row in rows]

    def count_for_media(self, media_id: str) -> int:
        row = self.connection.execute(
            "SELECT COUNT(*) AS n FROM tag_assignments WHERE media_id = ?",
            (media_id,),
        ).fetchone()
        return int(row["n"])

    def count_for_tag(self, tag_id: str) -> int:
        row = self.connection.execute(
            "SELECT COUNT(*) AS n FROM tag_assignments WHERE tag_id = ?",
            (tag_id,),
        ).fetchone()
        return int(row["n"])

    # -- groups -----------------------------------------------------------

    def create_group(self, name: str, tag_ids: list[str] | None = None,
                     is_pinned: bool = False, is_temporary: bool = True) -> TagGroup:
        """Create a named group of tags."""
        cleaned = validate_tag_name(name)
        from pam.tags.models import new_group_id

        group = TagGroup(
            group_id=new_group_id(),
            name=cleaned,
            tag_ids=list(tag_ids or []),
            is_pinned=is_pinned,
            is_temporary=is_temporary,
        )
        self.connection.execute(
            "INSERT INTO tag_groups (group_id, name, expression_json, is_pinned, "
            "is_temporary, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (group.group_id, group.name, "[]",
             1 if group.is_pinned else 0, 1 if group.is_temporary else 0,
             group.created_at),
        )
        for tag_id in group.tag_ids:
            self._add_group_tag(group.group_id, tag_id)
        self.connection.commit()
        return group

    def _add_group_tag(self, group_id: str, tag_id: str) -> None:
        self.connection.execute(
            "INSERT OR IGNORE INTO tag_group_dependencies (group_id, tag_id) "
            "VALUES (?, ?)",
            (group_id, tag_id),
        )

    def get_group(self, group_id: str) -> TagGroup | None:
        row = self.connection.execute(
            "SELECT group_id, name, is_pinned, is_temporary, created_at "
            "FROM tag_groups WHERE group_id = ?",
            (group_id,),
        ).fetchone()
        if row is None:
            return None
        tag_ids = self.group_tag_ids(group_id)
        return TagGroup.from_row(row, tag_ids)

    def list_groups(self) -> list[TagGroup]:
        rows = self.connection.execute(
            "SELECT group_id, name, is_pinned, is_temporary, created_at "
            "FROM tag_groups ORDER BY name COLLATE NOCASE"
        ).fetchall()
        return [
            TagGroup.from_row(row, self.group_tag_ids(row["group_id"]))
            for row in rows
        ]

    def group_tag_ids(self, group_id: str) -> list[str]:
        rows = self.connection.execute(
            "SELECT tag_id FROM tag_group_dependencies WHERE group_id = ? "
            "ORDER BY id",
            (group_id,),
        ).fetchall()
        return [row["tag_id"] for row in rows]

    def dependent_groups(self, tag_id: str) -> list[str]:
        """The groups that use a tag, by group id.

        The spec requires this question to be asked before a tag is
        deleted, so it needs an answer that is cheap to compute.
        """
        rows = self.connection.execute(
            "SELECT group_id FROM tag_group_dependencies WHERE tag_id = ?",
            (tag_id,),
        ).fetchall()
        return [row["group_id"] for row in rows]

    def delete_group(self, group_id: str) -> None:
        self.connection.execute(
            "DELETE FROM tag_groups WHERE group_id = ?", (group_id,)
        )
        self.connection.commit()


#: Kept for readability; the *name* of the people-related grouping.
FAMILY_AND_FRIENDS = "family and friends"
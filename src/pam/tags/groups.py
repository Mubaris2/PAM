"""Temporary tag groups.

A group is a saved *condition* over tags: "Holiday AND summer", or
"everything tagged X except Y". The spec asks for several things of
groups, and each one is a rule this module has to keep:

* A group can be temporary or kept for reuse.
* Its definition must be visible and understandable.
* Its history is retained.
* It can be pinned.
* **Deleting a tag must not silently rewrite a dependent group.**

That last rule is the important one, and it shapes the design. The
group's expression is stored as data and is *never* rewritten. When a
tag it refers to is deleted, the expression still names that tag, and
PAM reports the group as broken rather than quietly editing it away.
Editing it away would change what the group means without the user
asking — which for an archive is the kind of quiet change that is
impossible to notice later.

The dependency list is therefore derived from the expression itself,
not from a separate table that could drift out of step with it.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass, field

from pam.tags.expressions import ExpressionError, TagExpression
from pam.tags.history import ExpressionHistory
from pam.tags.models import Tag, new_group_id
from pam.tags.repository import TagRepository

logger = logging.getLogger(__name__)


class GroupStatus(str, enum.Enum):
    """How healthy a group is."""

    #: Every tag it refers to still exists.
    OK = "ok"

    #: At least one tag it refers to has been deleted.
    BROKEN = "broken"


@dataclass
class TagGroup:
    """A saved tag condition."""

    group_id: str
    name: str
    expression: TagExpression
    is_pinned: bool = False
    is_temporary: bool = True
    created_at: str = ""
    last_used_at: str | None = None

    @property
    def tag_ids(self) -> tuple[str, ...]:
        """The tags this group refers to."""
        return self.expression.tag_ids

    @property
    def is_reusable(self) -> bool:
        """True when the group is kept rather than thrown away.

        A pinned group is reusable; a temporary one is not, unless the
        user has explicitly kept it.
        """
        return self.is_pinned or not self.is_temporary

    def display_text(self, names: dict[str, str] | None = None) -> str:
        """The group's definition, as the user should read it."""
        return self.expression.display_text(names)

    def status(self, existing: dict[str, Tag]) -> GroupStatus:
        """Whether the group still refers only to tags that exist."""
        for tag_id in self.tag_ids:
            if tag_id not in existing:
                return GroupStatus.BROKEN
        return GroupStatus.OK


@dataclass
class DependencyReport:
    """What would happen to a tag if it were deleted.

    The user is shown this *before* the deletion happens, which is what
    the spec asks for. Nothing is deleted as part of making it.
    """

    tag_id: str
    tag_name: str
    #: The groups that refer to this tag, by group id.
    dependent_groups: list[str] = field(default_factory=list)
    #: The groups' names, for showing to the user.
    dependent_group_names: list[str] = field(default_factory=list)
    #: How many media items carry the tag.
    tagged_items: int = 0

    @property
    def has_dependents(self) -> bool:
        return bool(self.dependent_groups)

    def warning_text(self) -> str:
        """The text the user is shown before the deletion."""
        if not self.has_dependents:
            return (
                f"The tag {self.tag_name!r} is not used by any saved group. "
                f"{self.tagged_items} item(s) carry it."
            )

        names = ", ".join(self.dependent_group_names)
        return (
            f"The tag {self.tag_name!r} is used by {len(self.dependent_groups)} "
            f"saved group(s): {names}. "
            f"{self.tagged_items} item(s) carry it."
        )


class TagGroupService:
    """Creates, uses, and inspects tag groups."""

    def __init__(self, connection, repository: TagRepository | None = None):
        self.connection = connection
        self.repository = repository or TagRepository(connection)
        self.history = ExpressionHistory(connection)

    # -- creating ---------------------------------------------------------

    def create(
        self,
        name: str,
        expression: TagExpression,
        is_temporary: bool = True,
        is_pinned: bool = False,
    ) -> TagGroup:
        """Create a group from an expression.

        The expression is stored exactly as given. If it names a tag
        that does not exist, the group is still created — because the
        expression is the truth, and the group can be marked broken
        rather than silently edited.
        """
        if expression.is_empty:
            raise ExpressionError("A group needs an expression")

        group = TagGroup(
            group_id=new_group_id(),
            name=name.strip(),
            expression=expression,
            is_pinned=is_pinned,
            is_temporary=is_temporary,
        )

        self.connection.execute(
            "INSERT INTO tag_groups (group_id, name, expression_json, "
            "is_pinned, is_temporary, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                group.group_id,
                group.name,
                group.expression.to_json(),
                1 if group.is_pinned else 0,
                1 if group.is_temporary else 0,
                group.created_at or _now(),
            ),
        )
        self.connection.commit()
        return group

    def create_from_tags(
        self,
        name: str,
        tag_ids: list[str],
        mode: str = "and",
        is_temporary: bool = True,
        is_pinned: bool = False,
    ) -> TagGroup:
        """Create a group from a flat list of tags."""
        if mode.lower() == "or":
            expression = TagExpression.any_of(tag_ids)
        else:
            expression = TagExpression.all_of(tag_ids)
        return self.create(name, expression, is_temporary, is_pinned)

    # -- reading ----------------------------------------------------------

    def get(self, group_id: str) -> TagGroup | None:
        row = self.connection.execute(
            "SELECT * FROM tag_groups WHERE group_id = ?", (group_id,)
        ).fetchone()
        return self._to_group(row) if row else None

    def list(self, include_temporary: bool = True) -> list[TagGroup]:
        """The groups, pinned ones first."""
        sql = "SELECT * FROM tag_groups"
        if not include_temporary:
            sql += " WHERE is_pinned = 1"
        sql += " ORDER BY is_pinned DESC, name COLLATE NOCASE, created_at"
        rows = self.connection.execute(sql).fetchall()
        return [g for g in (self._to_group(row) for row in rows) if g is not None]

    def pinned(self) -> list[TagGroup]:
        """Only the pinned groups."""
        return [g for g in self.list() if g.is_pinned]

    def temporary(self) -> list[TagGroup]:
        """Only the temporary groups."""
        return [g for g in self.list() if g.is_temporary and not g.is_pinned]

    # -- using ------------------------------------------------------------

    def use(self, group_id: str) -> TagGroup | None:
        """Mark a group as used and record its expression in the history.

        Using a group is what puts its expression into the history, so
        the history is a record of what the user actually did rather
        than of everything that was ever defined.
        """
        group = self.get(group_id)
        if group is None:
            return None

        self.connection.execute(
            "UPDATE tag_groups SET last_used_at = ? WHERE group_id = ?",
            (_now(), group_id),
        )
        self.connection.commit()

        self.history.record(group.expression, names=self.tag_names())
        group.last_used_at = _now()
        return group

    def tag_names(self) -> dict[str, str]:
        """Every tag id mapped to its name, for showing expressions."""
        return {tag.tag_id: tag.name for tag in self.repository.list_all()}

    # -- pinning ----------------------------------------------------------

    def pin(self, group_id: str) -> TagGroup | None:
        """Pin a group so it is kept for reuse."""
        group = self.get(group_id)
        if group is None:
            return None
        self.connection.execute(
            "UPDATE tag_groups SET is_pinned = 1, is_temporary = 0, "
            "is_pinned_at = ? WHERE group_id = ?",
            (_now(), group_id),
        )
        self.connection.commit()
        group.is_pinned = True
        group.is_temporary = False
        return group

    def unpin(self, group_id: str) -> TagGroup | None:
        """Unpin a group, making it temporary again."""
        group = self.get(group_id)
        if group is None:
            return None
        self.connection.execute(
            "UPDATE tag_groups SET is_pinned = 0, is_temporary = 1, "
            "is_pinned_at = NULL WHERE group_id = ?",
            (group_id,),
        )
        self.connection.commit()
        group.is_pinned = False
        group.is_temporary = True
        return group

    # -- deleting ---------------------------------------------------------

    def delete(self, group_id: str) -> bool:
        """Delete a group. Its expression goes with it, but no tag does."""
        group = self.get(group_id)
        if group is None:
            return False
        self.connection.execute(
            "DELETE FROM tag_groups WHERE group_id = ?", (group_id,)
        )
        self.connection.commit()
        return True

    def dependencies(self, tag_id: str) -> list[TagGroup]:
        """The groups that refer to a tag.

        This is derived from the stored expressions rather than from a
        separate table, so it can never drift out of step with what the
        groups actually mean.
        """
        return [g for g in self.list() if tag_id in g.tag_ids]

    def check_tag_deletion(self, tag_id: str) -> DependencyReport:
        """Work out what deleting a tag would affect.

        Nothing is deleted here. This is the check the user is shown
        *before* the deletion, so they can decide whether to go ahead.
        """
        tag = self.repository.get_by_id(tag_id)
        tag_name = tag.name if tag else tag_id
        groups = self.dependencies(tag_id)
        return DependencyReport(
            tag_id=tag_id,
            tag_name=tag_name,
            dependent_groups=[g.group_id for g in groups],
            dependent_group_names=[g.name for g in groups],
            tagged_items=self.repository.count_for_tag(tag_id),
        )

    # -- helpers ----------------------------------------------------------

    @staticmethod
    def _to_group(row: object) -> TagGroup | None:
        """Read one group row.

        A group whose expression can no longer be read is skipped: it
        cannot be evaluated, and pretending otherwise would be worse
        than leaving it out of the list.
        """
        try:
            expression = TagExpression.from_json(row["expression_json"])
        except ExpressionError as exc:
            logger.warning("A group with an unreadable expression was skipped: %s", exc)
            return None

        return TagGroup(
            group_id=row["group_id"],
            name=row["name"],
            expression=expression,
            is_pinned=bool(row["is_pinned"]),
            is_temporary=bool(row["is_temporary"]),
            created_at=row["created_at"],
            last_used_at=row["last_used_at"],
        )


def _now() -> str:
    from pam.tags.history import utc_now

    return utc_now()

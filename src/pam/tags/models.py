"""Models for tags and tag assignments.

A tag has two separate identities, and the difference matters:

* **The tag id** is stable. It never changes, even when the tag is
  renamed. Assignments point at the id, so renaming "vacation2024" to
  "vacation-2024" keeps every assignment intact.
* **The tag name** is what the user sees and types. It is unique, so
  there is never a second "holiday" tag to confuse the user with.
"""

from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone


#: The wording the spec asks for wherever the UI refers to the
#: people-related grouping.
FAMILY_AND_FRIENDS = "family and friends"


def utc_now() -> str:
    """Current UTC time as an ISO-8601 string with a ``Z`` suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def new_tag_id() -> str:
    """Generate a stable, unique id for a tag."""
    return f"tag-{uuid.uuid4().hex}"


def new_group_id() -> str:
    """Generate a stable, unique id for a tag group."""
    return f"group-{uuid.uuid4().hex}"


class AssignmentType(str, enum.Enum):
    """How an assignment came to be."""

    #: The user applied the tag by hand.
    MANUAL = "manual"

    #: PAM suggested the tag and the user accepted it.
    AUTOMATIC = "automatic"


class TagError(Exception):
    """Base class for tag problems."""


class DuplicateTagError(TagError):
    """Raised when a tag name is already taken."""

    def __init__(self, name: str, existing_tag_id: str | None = None):
        super().__init__(f"A tag named {name!r} already exists")
        self.name = name
        self.existing_tag_id = existing_tag_id


class InvalidTagName(TagError):
    """Raised when a tag name cannot be used."""


@dataclass
class Tag:
    """A named label the user attaches to media items."""

    tag_id: str
    name: str
    created_at: str = field(default_factory=utc_now)

    @classmethod
    def from_row(cls, row: object) -> "Tag":
        return cls(
            tag_id=row["tag_id"],  # type: ignore[index]
            name=row["name"],  # type: ignore[index]
            created_at=row["created_at"],  # type: ignore[index]
        )


@dataclass
class TagAssignment:
    """One tag applied to one media item."""

    media_id: str
    tag_id: str
    assignment_type: AssignmentType = AssignmentType.MANUAL
    assigned_at: str = field(default_factory=utc_now)

    @classmethod
    def from_row(cls, row: object) -> "TagAssignment":
        return cls(
            media_id=row["media_id"],  # type: ignore[index]
            tag_id=row["tag_id"],  # type: ignore[index]
            assignment_type=AssignmentType(row["assignment_type"]),  # type: ignore[index]
            assigned_at=row["assigned_at"],  # type: ignore[index]
        )


@dataclass
class TagGroup:
    """A named set of tags."""

    group_id: str
    name: str
    tag_ids: list[str] = field(default_factory=list)
    is_pinned: bool = False
    is_temporary: bool = True
    created_at: str = field(default_factory=utc_now)

    @property
    def is_family_and_friends(self) -> bool:
        """True when this is the people-related grouping."""
        return self.name.strip().lower() == FAMILY_AND_FRIENDS

    @classmethod
    def from_row(cls, row: object, tag_ids: list[str] | None = None) -> "TagGroup":
        return cls(
            group_id=row["group_id"],  # type: ignore[index]
            name=row["name"],  # type: ignore[index]
            tag_ids=list(tag_ids or []),
            is_pinned=bool(row["is_pinned"]),  # type: ignore[index]
            is_temporary=bool(row["is_temporary"]),  # type: ignore[index]
            created_at=row["created_at"],  # type: ignore[index]
        )


def validate_tag_name(name: str) -> str:
    """Check a tag name and return it cleaned up.

    An empty name is not a tag, and whitespace-only is not either. The
    name is stripped so that " holiday " and "holiday" are the same
    name rather than two nearly-identical tags.
    """
    if name is None:
        raise InvalidTagName("A tag needs a name")
    cleaned = name.strip()
    if not cleaned:
        raise InvalidTagName("A tag needs a name")
    if len(cleaned) > 100:
        raise InvalidTagName("A tag name may be at most 100 characters")
    return cleaned

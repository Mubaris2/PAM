"""Turning a tag filter into SQL.

The translation is kept apart from the filtering logic on purpose: the
SQL is the part that is easy to get subtly wrong, and it is much
easier to check when it can be read on its own.

Two shapes are produced:

* **AND (intersection)** — an item must carry *every* tag. The query
  groups the assignments and keeps the groups that have as many
  distinct tags as were asked for.
* **OR (union)** — an item must carry *at least one* tag. The query
  keeps the items whose id appears in the set of tagged items.

Both shapes exclude soft-deleted media, because a deleted item is no
longer in the archive no matter what tags it used to have.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field


class FilterMode(str, enum.Enum):
    """How several tags are combined."""

    #: Every tag must be present (intersection).
    AND = "and"

    #: At least one tag must be present (union).
    OR = "or"

    @property
    def label(self) -> str:
        """The wording shown to the user."""
        return "all of" if self is FilterMode.AND else "any of"


@dataclass
class TagQuery:
    """A filter expressed as SQL and its parameters.

    ``sql`` is the query that selects the matching media ids and
    ``count_sql`` is the same filter expressed as a count, so the
    result count can be shown *before* the items are fetched.
    """

    sql: str
    params: list[str]
    count_sql: str
    tag_ids: list[str] = field(default_factory=list)
    mode: FilterMode = FilterMode.AND

    @property
    def is_empty(self) -> bool:
        """True when the filter would match everything."""
        return not self.tag_ids


#: The media ids that carry at least one of the given tags.
_SELECT_IDS = """
SELECT a.media_id
FROM tag_assignments a
WHERE a.tag_id IN ({placeholders})
GROUP BY a.media_id
"""

#: The media ids that carry every one of the given tags.
_SELECT_IDS_ALL = """
SELECT a.media_id
FROM tag_assignments a
WHERE a.tag_id IN ({placeholders})
GROUP BY a.media_id
HAVING COUNT(DISTINCT a.tag_id) = ?
"""


def build_query(tag_ids: list[str], mode: FilterMode = FilterMode.AND) -> TagQuery:
    """Build the SQL for a tag filter.

    An empty filter is not an error — it simply matches nothing when
    used as a filter, and the caller is expected to treat it as "no
    filter at all" rather than "nothing matches".
    """
    unique = []
    seen = set()
    for tag_id in tag_ids:
        if tag_id and tag_id not in seen:
            seen.add(tag_id)
            unique.append(tag_id)

    if not unique:
        return TagQuery(
            sql="SELECT media_id FROM logical_media WHERE 1 = 0",
            params=[],
            count_sql="SELECT COUNT(*) FROM logical_media WHERE 1 = 0",
            tag_ids=[],
            mode=mode,
        )

    placeholders = ", ".join("?" for _ in unique)

    if mode is FilterMode.AND:
        inner_sql = _SELECT_IDS_ALL.format(placeholders=placeholders)
        # The count is an integer, not a string: SQLite compares a
        # numeric COUNT against a text value as false.
        params = list(unique) + [len(unique)]
    else:
        inner_sql = _SELECT_IDS.format(placeholders=placeholders)
        params = list(unique)

    sql = f"""
        SELECT m.*
        FROM logical_media m
        WHERE m.deleted_at IS NULL
          AND m.media_id IN ({inner_sql})
        ORDER BY m.ingested_at DESC, m.media_id
    """

    count_sql = f"""
        SELECT COUNT(*)
        FROM logical_media m
        WHERE m.deleted_at IS NULL
          AND m.media_id IN ({inner_sql})
    """

    return TagQuery(
        sql=sql,
        params=params,
        count_sql=count_sql,
        tag_ids=unique,
        mode=mode,
    )


def media_ids_sql(tag_ids: list[str], mode: FilterMode = FilterMode.AND) -> str:
    """Just the SQL, for callers that build their own statement."""
    return build_query(tag_ids, mode).sql

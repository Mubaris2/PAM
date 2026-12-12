"""Filtering the archive by tags.

The user picks some tags and says whether they all have to match or
just one. That is the whole of it, and everything here is in service of
getting those two answers right.

Two things matter beyond the obvious set logic:

* **The result count is available before the items are fetched.** A
  filter that would return twenty thousand photos should say so
  before PAM tries to hand them to the UI.
* **Soft-deleted media never matches.** An item that has been deleted
  is no longer in the archive, whatever tags it used to have.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from pam.media.models import LogicalMedia, MediaRepository
from pam.tags.query import FilterMode, TagQuery, build_query
from pam.tags.repository import TagRepository

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FilterResult:
    """What a filter matched."""

    tag_ids: tuple[str, ...]
    mode: FilterMode
    count: int
    items: list[LogicalMedia]
    #: Tag names the filter asked for that do not exist at all.
    unknown_tags: tuple[str, ...] = ()

    @property
    def is_empty(self) -> bool:
        return self.count == 0


class TagFilter:
    """Runs tag filters against the archive."""

    def __init__(self, connection, repository: TagRepository | None = None):
        self.connection = connection
        self.repository = repository or TagRepository(connection)
        self.media = MediaRepository(connection)

    # -- counting ---------------------------------------------------------

    def count(
        self,
        tag_names: list[str],
        mode: FilterMode = FilterMode.AND,
    ) -> int:
        """How many items the filter would return, without fetching them.

        This is the answer the UI shows before the filter is run. It
        resolves the names to ids first, because the user thinks in
        names while the query works in ids.
        """
        query, _unknown = self.resolve(tag_names, mode)
        if query.is_empty:
            return 0
        row = self.connection.execute(query.count_sql, query.params).fetchone()
        return int(row[0])

    def preview(
        self,
        tag_names: list[str],
        mode: FilterMode = FilterMode.AND,
    ) -> str:
        """A one-line description of what the filter asks for."""
        names = [name.strip() for name in tag_names if name and name.strip()]
        if not names:
            return "no tags"
        joiner = " AND " if mode is FilterMode.AND else " OR "
        return joiner.join(names)

    # -- fetching ---------------------------------------------------------

    def run(
        self,
        tag_names: list[str],
        mode: FilterMode = FilterMode.AND,
        limit: int | None = None,
        offset: int = 0,
    ) -> FilterResult:
        """Run the filter and return the matching items.

        An empty tag list is not an error: it matches nothing, which is
        what a filter with nothing to filter on should do. A tag name
        that does not exist matches nothing either, and is reported so
        the user can be told about it rather than being shown an empty
        archive with no explanation.
        """
        query, unknown = self.resolve(tag_names, mode)
        self.repository  # keep the reference meaningful

        if query.is_empty:
            return FilterResult(
                tag_ids=(),
                mode=mode,
                count=0,
                items=[],
                unknown_tags=tuple(unknown),
            )

        sql = query.sql
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"

        params = list(query.params)
        if limit is not None:
            params.extend([limit, offset])

        rows = self.connection.execute(sql, params).fetchall()
        items = [self.media._to_media(row) for row in rows]

        return FilterResult(
            tag_ids=tuple(query.tag_ids),
            mode=mode,
            count=len(items),
            items=items,
            unknown_tags=tuple(unknown),
        )

    # -- names to ids -----------------------------------------------------

    def resolve(
        self,
        tag_names: list[str],
        mode: FilterMode = FilterMode.AND,
    ) -> tuple[TagQuery, list[str]]:
        """Turn the names the user typed into a query.

        Names are matched case-insensitively and with outer whitespace
        stripped, because "Holiday " is the same tag as "Holiday".
        """
        tag_ids: list[str] = []
        unknown: list[str] = []

        for name in tag_names:
            cleaned = (name or "").strip()
            if not cleaned:
                continue
            tag = self.repository.get_by_name(cleaned)
            if tag is None:
                unknown.append(cleaned)
                continue
            tag_ids.append(tag.tag_id)

        # In AND mode a name that does not exist means the filter can
        # never be satisfied: the user asked for a tag that is not in
        # the archive. Silently dropping it would widen the filter and
        # show results the user did not ask for.
        if unknown and mode is FilterMode.AND:
            return build_query([], mode), unknown

        return build_query(tag_ids, mode), unknown

    # -- convenience -------------------------------------------------------

    def by_names(
        self, tag_names: list[str], mode: FilterMode = FilterMode.AND
    ) -> list[str]:
        """Just the media ids, for callers that only need the set."""
        result = self.run(tag_names, mode)
        return [item.media_id for item in result.items]

    def intersecting(
        self, tag_names: list[str], limit: int | None = None
    ) -> FilterResult:
        """Items carrying every tag (AND)."""
        return self.run(tag_names, FilterMode.AND, limit)

    def union(self, tag_names: list[str], limit: int | None = None) -> FilterResult:
        """Items carrying at least one tag (OR)."""
        return self.run(tag_names, FilterMode.OR, limit)
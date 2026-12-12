"""Quick search: a text match across the metadata fields the user chose.

Quick search is deliberately *not* the advanced search of Step 21. It is a
single line of text, matched loosely against a handful of fields, and it
should feel instant. The advanced panel is where ranges, Boolean logic and
saved queries live.

Four decisions matter here:

* **The effective metadata is searched, not the raw base.** If the user has
  corrected a field, the corrected value is what they believe is true, so it
  is what a search must match against. Searching the raw base would match on
  values the user has already replaced.
* **Matching is case-insensitive and substring-based.** A person typing
  "mumbai" expects to find "Mumbai, India". Anything cleverer — tokenising,
  ranking — surprises people.
* **Every whitespace-separated word must appear.** That makes "canon mumbai"
  mean "a Canon camera *and* in Mumbai" rather than "either", which is what
  a person typing two words usually means.
* **A search that cannot match returns nothing rather than everything.** This
  is the same direction as the tag filter: if the text is nonsense, showing
  the whole archive would be worse than showing an empty result.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass, field

from pam.media.models import LogicalMedia, MediaRepository
from pam.metadata.merge import MetadataMerger
from pam.settings.search_fields import (
    ALWAYS_SEARCHED,
    DEFAULT_SEARCH_FIELDS,
    SearchFieldSettings,
)

logger = logging.getLogger(__name__)


class MatchMode(str, enum.Enum):
    """How the words in the query are combined."""

    #: Every word must appear somewhere.
    ALL = "all"

    #: At least one word must appear somewhere.
    ANY = "any"

    @property
    def label(self) -> str:
        return {"all": "All words", "any": "Any word"}[self.value]


@dataclass(frozen=True)
class QuickSearchResult:
    """What a quick search found."""

    #: The media ids that matched.
    media_ids: tuple[str, ...]

    #: The query that produced this result.
    query: str

    #: The fields that were searched.
    fields: tuple[str, ...] = ()

    #: The media ids that were considered.
    considered: int = 0

    @property
    def count(self) -> int:
        return len(self.media_ids)

    @property
    def is_empty(self) -> bool:
        return not self.media_ids

    def media(self, repository: MediaRepository) -> list[LogicalMedia]:
        """The matching items, in the order the result holds them."""
        items: list[LogicalMedia] = []
        for media_id in self.media_ids:
            item = repository.get(media_id)
            if item is not None:
                items.append(item)
        return items


@dataclass
class QuickSearchService:
    """Runs quick searches over the archive.

    The service is given the *fields* to search rather than reading the
    setting itself, so the caller decides — the UI loads the setting and
    passes it in, and a test can pass exactly the fields it cares about.
    """

    connection: object
    settings: SearchFieldSettings = field(
        default_factory=SearchFieldSettings
    )
    mode: MatchMode = MatchMode.ALL

    def __post_init__(self) -> None:
        self.media = MediaRepository(self.connection)
        self.merger = MetadataMerger(self.connection)

    # -- the search --------------------------------------------------------

    def search(
        self,
        query: str,
        mode: MatchMode | None = None,
        fields: list[str] | None = None,
    ) -> QuickSearchResult:
        """Search the archive.

        An empty query matches nothing. That is deliberate: an empty search
        box is not a request to show everything, it is a request to show
        nothing yet. The Archive grid keeps showing the full archive until
        the user actually types something.
        """
        text = (query or "").strip()
        resolved_mode = mode or self.mode
        resolved_fields = self._resolve_fields(fields)

        if not text:
            return QuickSearchResult(
                media_ids=(),
                query=text,
                fields=tuple(resolved_fields),
                considered=0,
            )

        words = [word for word in text.split() if word]
        if not words:
            return QuickSearchResult(
                media_ids=(),
                query=text,
                fields=tuple(resolved_fields),
                considered=0,
            )

        candidates = self.media.list_all()
        matched: list[str] = []

        for item in candidates:
            haystack = self._haystack(item, resolved_fields)
            if not haystack:
                continue
            if self._matches(haystack, words, resolved_mode):
                matched.append(item.media_id)

        return QuickSearchResult(
            media_ids=tuple(matched),
            query=text,
            fields=tuple(resolved_fields),
            considered=len(candidates),
        )

    def search_media(
        self,
        query: str,
        mode: MatchMode | None = None,
        fields: list[str] | None = None,
    ) -> list[LogicalMedia]:
        """The matching items themselves."""
        result = self.search(query, mode, fields)
        return result.media(self.media)

    def count(
        self,
        query: str,
        mode: MatchMode | None = None,
        fields: list[str] | None = None,
    ) -> int:
        """How many items match, without fetching them.

        The UI shows this next to the search box, so the user knows what
        they are about to look at before the grid changes.
        """
        return self.search(query, mode, fields).count

    # -- the matching ------------------------------------------------------

    def _haystack(self, item: LogicalMedia, fields: list[str]) -> str:
        """The text a query is matched against for one item.

        The item's own filename is always included, and so are its tags —
        a person typing "holiday" expects to find the photos they tagged
        as holiday, and tags are the field people use most.
        """
        parts: list[str] = []

        if "original_filename" in fields:
            parts.append(item.original_filename or "")

        metadata_fields = [name for name in fields if name != "original_filename"]
        if metadata_fields:
            try:
                effective = self.merger.effective_dict(item.media_id)
            except Exception:  # noqa: BLE001 - a broken row must not break the search
                logger.exception("Could not read the metadata for %s", item.media_id)
                effective = {}
            for name in metadata_fields:
                value = effective.get(name)
                if value:
                    parts.append(str(value))

        parts.extend(self._tag_names(item.media_id))
        return " \n ".join(parts).lower()

    def _tag_names(self, media_id: str) -> list[str]:
        """The names of the tags on an item."""
        try:
            rows = self.connection.execute(  # type: ignore[attr-defined]
                "SELECT t.name FROM tag_assignments a "
                "JOIN tags t ON t.tag_id = a.tag_id "
                "WHERE a.media_id = ?",
                (media_id,),
            ).fetchall()
        except Exception:  # noqa: BLE001 - no tags table yet is not a failure
            return []
        return [str(row["name"]) for row in rows]

    @staticmethod
    def _matches(haystack: str, words: list[str], mode: MatchMode) -> bool:
        """Whether the words match the text."""
        if mode is MatchMode.ALL:
            return all(word.lower() in haystack for word in words)
        return any(word.lower() in haystack for word in words)

    # -- fields ------------------------------------------------------------

    def _resolve_fields(self, fields: list[str] | None) -> list[str]:
        """The fields to search: the argument, or the setting."""
        if fields is None:
            return self.settings.fields()
        resolved: list[str] = []
        for name in list(ALWAYS_SEARCHED) + list(fields):
            cleaned = (name or "").strip()
            if cleaned and cleaned not in resolved:
                resolved.append(cleaned)
        return resolved

    def available_fields(self) -> list[str]:
        """Every field name that appears in the archive.

        This is what the settings panel offers: the fields the user's
        archive actually has, plus the default set, so a field can be
        turned on before it has been extracted.
        """
        names: list[str] = []
        for row in self.connection.execute(  # type: ignore[attr-defined]
            "SELECT DISTINCT field_name FROM media_metadata "
            "UNION SELECT DISTINCT field_name FROM metadata_overrides"
        ).fetchall():
            name = str(row["field_name"]).strip()
            if name and name not in names:
                names.append(name)

        for name in DEFAULT_SEARCH_FIELDS:
            if name not in names:
                names.append(name)
        return sorted(names, key=str.lower)


def search_settings_store(config_dir=None) -> "SearchFieldSettings":
    """The saved quick-search field setting."""
    from pam.settings.search_fields import SearchFieldStore

    return SearchFieldStore(config_dir).load()
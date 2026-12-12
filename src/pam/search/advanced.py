"""The advanced search: criteria, ranges, and saved queries.

The advanced Search panel is deliberately *not* a bigger version of the
Archive quick search. Quick search is one line of text matched loosely
against a few fields; advanced search is a set of criteria, each with an
exact meaning, combined with AND, and shown to the user as a sentence
before it is run.

What the criteria are:

* **A tag condition**, expressed with the same structured expression
  language the tag groups use (Step 17). That is deliberate: a saved tag
  group can be dropped straight into a search, and the boolean logic
  behaves identically in both places. The expression is stored as data,
  so a search can be saved and reloaded without being re-parsed from text.
* **Ranges** over four things a person actually asks about in an archive:
  the date the picture was taken, the size of the file, the resolution of
  the image, and the duration of a video.

Three rules shape the implementation:

* **Every criterion is combined with AND.** A query is a list of things
  that must all be true. There is no OR between criteria, because the
  tag condition is where boolean freedom belongs, and having two places
  to express it would only make the results harder to predict.
* **A criterion that cannot be evaluated matches nothing.** If a range
  asks for a field the archive does not have, or names a tag that has
  been deleted, the query returns nothing rather than quietly ignoring
  the condition. This is the same direction as the tag filter: failing
  toward too few results, not too many.
* **The effective metadata is read, not the raw base.** A user who has
  corrected a date means that date, so a range over that date must use
  the corrected value.
"""

from __future__ import annotations

import enum
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from pam.media.models import LogicalMedia, MediaRepository, MediaType
from pam.metadata.merge import MetadataMerger
from pam.metadata.models import normalise_datetime
from pam.tags.expressions import ExpressionError, Operator, TagExpression
from pam.tags.repository import TagRepository

logger = logging.getLogger(__name__)


class RangeKind(str, enum.Enum):
    """The things a range can be over."""

    #: When the picture was taken (a metadata timestamp).
    DATE = "date"

    #: How big the file is, in bytes.
    SIZE = "size"

    #: How many pixels the image has, width times height.
    RESOLUTION = "resolution"

    #: How long the video runs, in seconds.
    DURATION = "duration"

    @property
    def label(self) -> str:
        return {
            RangeKind.DATE: "Date",
            RangeKind.SIZE: "File size",
            RangeKind.RESOLUTION: "Resolution",
            RangeKind.DURATION: "Duration",
        }[self]

    @property
    def unit(self) -> str:
        return {
            RangeKind.DATE: "",
            RangeKind.SIZE: "bytes",
            RangeKind.RESOLUTION: "pixels",
            RangeKind.DURATION: "seconds",
        }[self]


#: The metadata field a date range reads when the user does not choose one.
DEFAULT_DATE_FIELD = "creation_time"

#: The metadata fields a resolution range reads.
RESOLUTION_FIELDS = ("width", "height")

#: The metadata field a duration range reads.
DURATION_FIELD = "duration_seconds"


class QueryError(Exception):
    """Raised when a query cannot be built or read back."""


@dataclass
class RangeCriterion:
    """One range condition.

    ``minimum`` and ``maximum`` are both inclusive. A missing bound
    means "no limit on that side", so a criterion with only a minimum
    is "at least this much".
    """

    kind: RangeKind
    minimum: float | str | None = None
    maximum: float | str | None = None
    #: Which metadata field a date range reads.
    field_name: str = ""

    # -- building ---------------------------------------------------------

    @staticmethod
    def date(
        minimum: str | None = None,
        maximum: str | None = None,
        field_name: str = DEFAULT_DATE_FIELD,
    ) -> "RangeCriterion":
        """A range over a metadata timestamp."""
        return RangeCriterion(
            kind=RangeKind.DATE,
            minimum=minimum,
            maximum=maximum,
            field_name=field_name or DEFAULT_DATE_FIELD,
        )

    @staticmethod
    def size(minimum: float | None = None, maximum: float | None = None) -> "RangeCriterion":
        """A range over the file size, in bytes."""
        return RangeCriterion(kind=RangeKind.SIZE, minimum=minimum, maximum=maximum)

    @staticmethod
    def resolution(
        minimum: float | None = None, maximum: float | None = None
    ) -> "RangeCriterion":
        """A range over the pixel count."""
        return RangeCriterion(
            kind=RangeKind.RESOLUTION, minimum=minimum, maximum=maximum
        )

    @staticmethod
    def duration(
        minimum: float | None = None, maximum: float | None = None
    ) -> "RangeCriterion":
        """A range over the duration, in seconds."""
        return RangeCriterion(
            kind=RangeKind.DURATION, minimum=minimum, maximum=maximum
        )

    # -- reading ----------------------------------------------------------

    @property
    def is_empty(self) -> bool:
        """True when the criterion asks for nothing."""
        return self.minimum is None and self.maximum is None

    @property
    def is_numeric(self) -> bool:
        return self.kind is not RangeKind.DATE

    def numeric_bounds(self) -> tuple[float | None, float | None]:
        """The bounds as numbers, or (None, None) when they cannot be read."""
        low = _to_number(self.minimum)
        high = _to_number(self.maximum)
        return low, high

    def describe(self) -> str:
        """The criterion as the user should read it."""
        if self.kind is RangeKind.DATE:
            field_name = self.field_name or DEFAULT_DATE_FIELD
            low = _clean(self.minimum)
            high = _clean(self.maximum)
            if low and high:
                return f"{field_name} between {low} and {high}"
            if low:
                return f"{field_name} on or after {low}"
            if high:
                return f"{field_name} on or before {high}"
            return f"{field_name} any date"

        low, high = self.numeric_bounds()
        unit = self.kind.unit
        if low is not None and high is not None:
            return f"{self.kind.label} between {low:g} and {high:g} {unit}".replace(
                "  ", " "
            )
        if low is not None:
            return f"{self.kind.label} at least {low:g} {unit}".replace("  ", " ")
        if high is not None:
            return f"{self.kind.label} at most {high:g} {unit}".replace("  ", " ")
        return f"{self.kind.label} any"

    # -- serialising -------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "kind": self.kind.value,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "field_name": self.field_name,
        }

    @staticmethod
    def from_dict(data: dict) -> "RangeCriterion":
        if not isinstance(data, dict):
            raise QueryError("A range criterion must be an object")
        try:
            kind = RangeKind(data.get("kind"))
        except ValueError as exc:
            raise QueryError(f"Unknown range kind: {data.get('kind')!r}") from exc
        return RangeCriterion(
            kind=kind,
            minimum=data.get("minimum"),
            maximum=data.get("maximum"),
            field_name=str(data.get("field_name") or ""),
        )


@dataclass
class AdvancedQuery:
    """A complete advanced query.

    Every criterion is combined with AND. The tag condition carries the
    boolean freedom; the ranges narrow further.
    """

    #: The tag condition, or None when the query does not filter by tag.
    tag_expression: TagExpression | None = None

    #: The range conditions.
    ranges: list[RangeCriterion] = field(default_factory=list)

    #: The media types the query is about. Empty means "every type".
    media_types: tuple[str, ...] = (MediaType.IMAGE.value,)

    # -- building ---------------------------------------------------------

    @property
    def is_empty(self) -> bool:
        """True when the query asks for nothing at all.

        The media types do not count: choosing "images" is a scope, not
        a criterion, and "show me every image" is what the Archive
        section is for. An empty query matches nothing, which is why the
        panel refuses to run one.
        """
        return (
            self.tag_expression is None
            and not any(not r.is_empty for r in self.ranges)
        )

    @property
    def criteria(self) -> list[RangeCriterion]:
        """The ranges that actually ask for something."""
        return [r for r in self.ranges if not r.is_empty]

    # -- showing -----------------------------------------------------------

    def describe(self, names: dict[str, str] | None = None) -> str:
        """The query as a sentence the user can read and check."""
        parts: list[str] = []

        if self.media_types:
            labels = ", ".join(
                _type_label(value) for value in self.media_types
            )
            parts.append(f"type is {labels}")

        if self.tag_expression is not None:
            parts.append(f"tags: {self.tag_expression.display_text(names)}")

        for criterion in self.criteria:
            parts.append(criterion.describe())

        if not parts:
            return "no criteria"

        return " AND ".join(parts)

    # -- serialising -------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "version": 1,
            "tag_expression": (
                self.tag_expression.to_dict() if self.tag_expression else None
            ),
            "ranges": [r.to_dict() for r in self.ranges],
            "media_types": list(self.media_types),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True)

    @staticmethod
    def from_dict(data: dict) -> "AdvancedQuery":
        if not isinstance(data, dict):
            raise QueryError("A query must be an object")

        expression = None
        raw_expression = data.get("tag_expression")
        if raw_expression:
            try:
                expression = TagExpression.from_dict(raw_expression)
            except ExpressionError as exc:
                raise QueryError(f"The stored tag condition is unreadable: {exc}") from exc

        ranges: list[RangeCriterion] = []
        for raw_range in data.get("ranges") or []:
            ranges.append(RangeCriterion.from_dict(raw_range))

        media_types = tuple(str(value) for value in (data.get("media_types") or []))

        return AdvancedQuery(
            tag_expression=expression,
            ranges=ranges,
            media_types=media_types,
        )

    @staticmethod
    def from_json(text: str) -> "AdvancedQuery":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise QueryError("The stored query is not valid JSON") from exc
        return AdvancedQuery.from_dict(data)


@dataclass
class AdvancedSearchResult:
    """What an advanced query matched."""

    media_ids: tuple[str, ...]
    items: list[LogicalMedia]
    query: AdvancedQuery
    #: How many items were considered before the criteria were applied.
    considered: int = 0
    #: Tag names the query asked for that no longer exist.
    unknown_tags: tuple[str, ...] = ()

    @property
    def count(self) -> int:
        return len(self.media_ids)

    @property
    def is_empty(self) -> bool:
        return not self.media_ids

    @property
    def summary(self) -> str:
        if self.count == 0:
            return "No items matched"
        noun = "item" if self.count == 1 else "items"
        return f"{self.count} {noun} matched"


class AdvancedSearchService:
    """Runs advanced queries against the archive."""

    def __init__(self, connection):
        self.connection = connection
        self.media = MediaRepository(connection)
        self.tags = TagRepository(connection)
        self.merger = MetadataMerger(connection)

    # -- running ----------------------------------------------------------

    def run(self, query: AdvancedQuery) -> AdvancedSearchResult:
        """Run the query and return what matched."""
        candidates = self._candidate_ids(query)
        considered = len(candidates)

        if not candidates:
            return AdvancedSearchResult(
                media_ids=(),
                items=[],
                query=query,
                considered=considered,
            )

        unknown: tuple[str, ...] = ()

        if query.tag_expression is not None:
            matched, unknown = self._evaluate_expression(
                query.tag_expression, candidates
            )
            candidates = matched

        for criterion in query.criteria:
            candidates = self._apply_range(criterion, candidates)
            if not candidates:
                break

        # Keep the archive's own order (newest first), not the order the
        # sets happened to be built in.
        order = {media_id: index for index, media_id in enumerate(candidates)}
        items = [item for item in self.media.list_all() if item.media_id in order]
        items.sort(key=lambda item: order[item.media_id])

        return AdvancedSearchResult(
            media_ids=tuple(item.media_id for item in items),
            items=items,
            query=query,
            considered=considered,
            unknown_tags=unknown,
        )

    def count(self, query: AdvancedQuery) -> int:
        """How many items the query would match."""
        return self.run(query).count

    def media_ids(self, query: AdvancedQuery) -> list[str]:
        """Just the matching ids."""
        return list(self.run(query).media_ids)

    # -- the candidates ----------------------------------------------------

    def _candidate_ids(self, query: AdvancedQuery) -> list[str]:
        """The items the query starts from, before any criterion.

        The media types come first because they are the cheapest filter
        and the most selective for an image-focused search.
        """
        sql = "SELECT media_id FROM logical_media WHERE deleted_at IS NULL"
        params: list[object] = []

        if query.media_types:
            placeholders = ", ".join("?" for _ in query.media_types)
            sql += f" AND media_type IN ({placeholders})"
            params.extend(query.media_types)

        rows = self.connection.execute(sql, params).fetchall()
        return [row["media_id"] for row in rows]

    def _all_live_ids(self) -> set[str]:
        """Every item that is not soft-deleted.

        A NOT condition is the complement of its term within this set —
        within the *archive*, not within the current candidates, so that
        "NOT holiday" does not quietly mean "not holiday among the
        images I happen to have narrowed to".
        """
        rows = self.connection.execute(
            "SELECT media_id FROM logical_media WHERE deleted_at IS NULL"
        ).fetchall()
        return {row["media_id"] for row in rows}

    # -- the tag condition -------------------------------------------------

    def _evaluate_expression(
        self,
        expression: TagExpression,
        candidates: list[str],
    ) -> tuple[list[str], tuple[str, ...]]:
        """Evaluate a tag expression to a set of media ids.

        The expression is evaluated term by term and the sets are
        combined. The boolean structure comes from the expression
        itself, so a saved tag group behaves exactly as it does in the
        Archive filter.
        """
        unknown: list[str] = []

        def walk(node: TagExpression) -> set[str]:
            if node.operator is Operator.TAG:
                tag = self.tags.get_by_id(node.tag_id) if node.tag_id else None
                if tag is None:
                    if node.tag_id and node.tag_id not in unknown:
                        unknown.append(node.tag_id)
                    return set()
                return set(self.tags.media_for_tag(node.tag_id))

            if node.operator is Operator.NOT:
                term = walk(node.terms[0])
                return self._all_live_ids() - term

            terms = [walk(term) for term in node.terms]
            if node.operator is Operator.AND:
                result = set(terms[0])
                for term in terms[1:]:
                    result &= term
                return result

            result = set()
            for term in terms:
                result |= term
            return result

        matched = walk(expression)
        allowed = set(candidates)
        return [media_id for media_id in candidates if media_id in matched & allowed], tuple(
            unknown
        )

    # -- the ranges --------------------------------------------------------

    def _apply_range(
        self, criterion: RangeCriterion, candidates: list[str]
    ) -> list[str]:
        """Narrow the candidates by one range."""
        if not candidates:
            return []

        if criterion.kind is RangeKind.SIZE:
            return self._apply_size(criterion, candidates)
        if criterion.kind is RangeKind.DATE:
            return self._apply_date(criterion, candidates)
        if criterion.kind is RangeKind.RESOLUTION:
            return self._apply_resolution(criterion, candidates)
        if criterion.kind is RangeKind.DURATION:
            return self._apply_duration(criterion, candidates)

        return []  # pragma: no cover - every kind is handled above

    def _apply_size(
        self, criterion: RangeCriterion, candidates: list[str]
    ) -> list[str]:
        low, high = criterion.numeric_bounds()
        placeholders = ", ".join("?" for _ in candidates)
        sql = (
            f"SELECT media_id FROM logical_media "
            f"WHERE media_id IN ({placeholders}) AND size_bytes IS NOT NULL"
        )
        params: list[object] = list(candidates)

        if low is not None:
            sql += " AND size_bytes >= ?"
            params.append(low)
        if high is not None:
            sql += " AND size_bytes <= ?"
            params.append(high)

        rows = self.connection.execute(sql, params).fetchall()
        return [row["media_id"] for row in rows]

    def _apply_date(
        self, criterion: RangeCriterion, candidates: list[str]
    ) -> list[str]:
        field_name = criterion.field_name or DEFAULT_DATE_FIELD
        low = _parse_datetime(criterion.minimum)
        high = _parse_datetime(criterion.maximum)

        values = self._effective_values(candidates, [field_name])
        matched: list[str] = []
        for media_id in candidates:
            raw = values.get(media_id, {}).get(field_name)
            if raw is None:
                continue
            moment = _parse_datetime(raw)
            if moment is None:
                continue
            if low is not None and moment < low:
                continue
            if high is not None and moment > high:
                continue
            matched.append(media_id)
        return matched

    def _apply_resolution(
        self, criterion: RangeCriterion, candidates: list[str]
    ) -> list[str]:
        low, high = criterion.numeric_bounds()
        values = self._effective_values(candidates, list(RESOLUTION_FIELDS))

        matched: list[str] = []
        for media_id in candidates:
            row = values.get(media_id, {})
            width = _to_number(row.get("width"))
            height = _to_number(row.get("height"))
            if width is None or height is None:
                continue
            pixels = width * height
            if low is not None and pixels < low:
                continue
            if high is not None and pixels > high:
                continue
            matched.append(media_id)
        return matched

    def _apply_duration(
        self, criterion: RangeCriterion, candidates: list[str]
    ) -> list[str]:
        low, high = criterion.numeric_bounds()
        values = self._effective_values(candidates, [DURATION_FIELD])

        matched: list[str] = []
        for media_id in candidates:
            raw = values.get(media_id, {}).get(DURATION_FIELD)
            seconds = _to_number(raw)
            if seconds is None:
                continue
            if low is not None and seconds < low:
                continue
            if high is not None and seconds > high:
                continue
            matched.append(media_id)
        return matched

    # -- the effective values ----------------------------------------------

    def _effective_values(
        self, media_ids: list[str], field_names: list[str]
    ) -> dict[str, dict[str, str]]:
        """The effective value of some fields for some items.

        The override wins over the extracted base, which is the whole
        point of the two-layer model: a corrected date is the date the
        user believes, so a range over dates must use it.
        """
        if not media_ids or not field_names:
            return {}

        placeholders = ", ".join("?" for _ in media_ids)
        field_placeholders = ", ".join("?" for _ in field_names)

        sql = f"""
            SELECT base.media_id AS media_id,
                   base.field_name AS field_name,
                   COALESCE(ovr.field_value, base.field_value) AS field_value
            FROM media_metadata base
            LEFT JOIN metadata_overrides ovr
                   ON ovr.media_id = base.media_id
                  AND ovr.field_name = base.field_name
            WHERE base.media_id IN ({placeholders})
              AND base.field_name IN ({field_placeholders})

            UNION ALL

            SELECT ovr.media_id AS media_id,
                   ovr.field_name AS field_name,
                   ovr.field_value AS field_value
            FROM metadata_overrides ovr
            WHERE ovr.media_id IN ({placeholders})
              AND ovr.field_name IN ({field_placeholders})
              AND NOT EXISTS (
                  SELECT 1 FROM media_metadata base
                  WHERE base.media_id = ovr.media_id
                    AND base.field_name = ovr.field_name
              )
        """

        params: list[object] = (
            list(media_ids) + list(field_names) + list(media_ids) + list(field_names)
        )

        result: dict[str, dict[str, str]] = {}
        for row in self.connection.execute(sql, params).fetchall():
            media_id = row["media_id"]
            value = row["field_value"]
            if value is None:
                continue
            result.setdefault(media_id, {})[row["field_name"]] = str(value)
        return result

    # -- names -------------------------------------------------------------

    def tag_names(self) -> dict[str, str]:
        """Every tag id mapped to its name, for showing expressions."""
        return {tag.tag_id: tag.name for tag in self.tags.list_all()}


# --------------------------------------------------------------------------
# Saved queries
# --------------------------------------------------------------------------


@dataclass
class SavedSearch:
    """A query the user kept for reuse."""

    saved_search_id: str
    name: str
    query: AdvancedQuery
    created_at: str = ""

    def describe(self, names: dict[str, str] | None = None) -> str:
        return self.query.describe(names)


class SavedSearchService:
    """Stores and reads back saved queries.

    A saved query is stored as JSON next to the archive, in the database
    rather than in the config directory, because a saved query is about
    *this* archive — it names tags that exist here, and it belongs with
    the archive it was built for.
    """

    def __init__(self, connection):
        self.connection = connection

    def save(self, name: str, query: AdvancedQuery, saved_search_id: str | None = None) -> SavedSearch:
        """Save a query under a name."""
        cleaned = (name or "").strip()
        if not cleaned:
            raise QueryError("A saved query needs a name")

        if saved_search_id is None:
            import uuid

            saved_search_id = uuid.uuid4().hex

        created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

        self.connection.execute(
            "INSERT INTO saved_searches (saved_search_id, name, query_json, created_at) "
            "VALUES (?, ?, ?, ?)",
            (saved_search_id, cleaned, query.to_json(), created_at),
        )
        self.connection.commit()

        return SavedSearch(
            saved_search_id=saved_search_id,
            name=cleaned,
            query=query,
            created_at=created_at,
        )

    def get(self, saved_search_id: str) -> SavedSearch | None:
        row = self.connection.execute(
            "SELECT * FROM saved_searches WHERE saved_search_id = ?", (saved_search_id,)
        ).fetchone()
        return self._to_saved(row) if row else None

    def list(self) -> list[SavedSearch]:
        """Every saved query, by name."""
        rows = self.connection.execute(
            "SELECT * FROM saved_searches ORDER BY name COLLATE NOCASE"
        ).fetchall()
        return [s for s in (self._to_saved(row) for row in rows) if s is not None]

    def delete(self, saved_search_id: str) -> bool:
        """Forget a saved query."""
        cursor = self.connection.execute(
            "DELETE FROM saved_searches WHERE saved_search_id = ?", (saved_search_id,)
        )
        self.connection.commit()
        return cursor.rowcount > 0

    def rename(self, saved_search_id: str, name: str) -> SavedSearch | None:
        """Give a saved query a new name."""
        cleaned = (name or "").strip()
        if not cleaned:
            raise QueryError("A saved query needs a name")
        self.connection.execute(
            "UPDATE saved_searches SET name = ? WHERE saved_search_id = ?",
            (cleaned, saved_search_id),
        )
        self.connection.commit()
        return self.get(saved_search_id)

    @staticmethod
    def _to_saved(row: object) -> SavedSearch | None:
        """Read one saved-query row.

        A query that can no longer be read is skipped rather than
        offered: running it would fail, and failing later would be
        worse than not listing it.
        """
        try:
            query = AdvancedQuery.from_json(row["query_json"])  # type: ignore[index]
        except QueryError as exc:
            logger.warning("A saved query with an unreadable query was skipped: %s", exc)
            return None

        return SavedSearch(
            saved_search_id=row["saved_search_id"],  # type: ignore[index]
            name=row["name"],  # type: ignore[index]
            query=query,
            created_at=row["created_at"],  # type: ignore[index]
        )


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _clean(value: object) -> str:
    return str(value).strip() if value is not None else ""


def _to_number(value: object) -> float | None:
    """Read a value as a number, or None when it is not one."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _parse_datetime(value: object) -> datetime | None:
    """Read a value as a moment in time, or None when it is not one.

    A value without a timezone is read as UTC wall-clock, which is how
    PAM stores timestamps that had no offset.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None

    normalised = normalise_datetime(text)
    if normalised is None:
        return None

    candidate = normalised.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None

    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _type_label(value: str) -> str:
    """The wording shown to the user for a media type."""
    labels = {
        MediaType.IMAGE.value: "images",
        MediaType.VIDEO.value: "videos",
        MediaType.UNSUPPORTED.value: "other files",
    }
    return labels.get(value, value)

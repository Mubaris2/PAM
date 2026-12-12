"""The history of group expressions the user has used.

History is not decoration. The spec asks for the group history to be
retained, and the reason is ordinary usability: a person who used
"Holiday AND summer" last week should not have to rebuild it from
scratch this week.

Two rules keep it honest:

* **History is append-only.** An entry is never rewritten, so the order
  things were used in stays true.
* **History records the expression, not the outcome.** Recording what
  matched would go stale the moment a tag was applied somewhere.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from pam.tags.expressions import ExpressionError, TagExpression

logger = logging.getLogger(__name__)


def utc_now() -> str:
    """Current UTC time as an ISO-8601 string with a ``Z`` suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def new_history_id() -> str:
    return f"hist-{uuid.uuid4().hex}"


@dataclass(frozen=True)
class HistoryEntry:
    """One recorded use of an expression."""

    history_id: str
    expression: TagExpression
    display_text: str
    used_at: str = field(default_factory=utc_now)

    @property
    def tag_ids(self) -> tuple[str, ...]:
        """The tags this expression refers to, without repeats."""
        return self.expression.tag_ids

    @classmethod
    def from_row(cls, row: object) -> "HistoryEntry":
        """Read one history row.

        An expression that can no longer be read raises, so the caller
        can skip the entry rather than showing a broken one.
        """
        expression = TagExpression.from_json(row["expression_json"])
        return cls(
            history_id=row["history_id"] if "history_id" in row.keys() else "",
            expression=expression,
            display_text=row["display_text"],
            used_at=row["used_at"],
        )


class ExpressionHistory:
    """Records and lists the expressions the user has used."""

    def __init__(self, connection):
        self.connection = connection

    def record(
        self,
        expression: TagExpression,
        display_text: str | None = None,
        names: dict[str, str] | None = None,
    ) -> HistoryEntry:
        """Record one use of an expression.

        The expression is stored as data and the human-readable form
        alongside it, so the list can be shown without re-deriving it.
        """
        if expression.is_empty:
            raise ExpressionError("An empty expression is not worth recording")

        text = display_text or expression.display_text(names)
        entry = HistoryEntry(
            history_id=new_history_id(),
            expression=expression,
            display_text=text,
        )

        self.connection.execute(
            "INSERT INTO tag_group_history "
            "(history_id, expression_json, display_text, used_at) "
            "VALUES (?, ?, ?, ?)",
            (
                entry.history_id,
                entry.expression.to_json(),
                entry.display_text,
                entry.used_at,
            ),
        )
        self.connection.commit()
        return entry

    def list(self, limit: int | None = 50) -> list[HistoryEntry]:
        """The most recent entries, newest first.

        An entry whose expression can no longer be read is skipped
        rather than crashing the list: a bad row should not hide the
        rest of the history.
        """
        sql = (
            "SELECT history_id, expression_json, display_text, used_at "
            "FROM tag_group_history ORDER BY used_at DESC, id DESC"
        )
        params: list[int] = []
        if limit:
            sql += " LIMIT ?"
            params.append(limit)

        rows = self.connection.execute(sql, params).fetchall()
        entries: list[HistoryEntry] = []
        for row in rows:
            try:
                entries.append(HistoryEntry.from_row(row))
            except ExpressionError as exc:
                logger.warning("An unreadable history entry was skipped: %s", exc)
        return entries

    def distinct(self, limit: int | None = 50) -> list[HistoryEntry]:
        """The history with repeated expressions collapsed.

        The most recent use of each distinct expression is kept, so the
        list shows what the user has used rather than how often.
        """
        seen: set[str] = set()
        result: list[HistoryEntry] = []
        for entry in self.list():
            key = entry.expression.to_json()
            if key in seen:
                continue
            seen.add(key)
            result.append(entry)
            if limit and len(result) >= limit:
                break
        return result

    def clear(self) -> int:
        """Empty the history. Nothing else depends on it."""
        cursor = self.connection.execute("DELETE FROM tag_group_history")
        self.connection.commit()
        return cursor.rowcount if cursor.rowcount and cursor.rowcount > 0 else 0

    def count(self) -> int:
        row = self.connection.execute(
            "SELECT COUNT(*) AS n FROM tag_group_history"
        ).fetchone()
        return int(row["n"])


def dump_expression(expression: TagExpression) -> str:
    """The expression as JSON, for callers that store it themselves."""
    return expression.to_json()


def load_expression(text: str) -> TagExpression:
    """Read an expression back from stored JSON."""
    return TagExpression.from_json(text)
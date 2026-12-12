"""Structured expressions for tag groups.

A temporary tag group is not just a flat list of tags — it is a
*condition*. "Holiday AND summer" is different from "Holiday OR
summer", and "everything tagged X except Y" is different again. So the
expression is stored as structured data rather than as a string that
has to be parsed back.

The grammar is deliberately tiny:

* ``tag`` — a single tag id.
* ``not`` — the complement of its one term.
* ``and`` — the intersection of its terms.
* ``or`` — the union of its terms.

Every node knows the tag ids it refers to, which is what lets PAM ask
"which groups depend on this tag?" before deleting it. And because the
expression is stored as data rather than as text, deleting a tag can
never silently rewrite a group's meaning: the expression stays exactly
as it was, and PAM reports the breakage instead of hiding it.
"""

from __future__ import annotations

import enum
import json
from dataclasses import dataclass, field
from typing import Iterable


class ExpressionError(Exception):
    """Raised when an expression is malformed."""


class Operator(str, enum.Enum):
    """The operations an expression node can use."""

    TAG = "tag"
    NOT = "not"
    AND = "and"
    OR = "or"

    @property
    def label(self) -> str:
        """The wording shown to the user."""
        return {
            Operator.TAG: "tag",
            Operator.NOT: "NOT",
            Operator.AND: "AND",
            Operator.OR: "OR",
        }[self]


@dataclass(frozen=True)
class TagExpression:
    """One node in an expression tree."""

    operator: Operator
    tag_id: str | None = None
    terms: tuple["TagExpression", ...] = field(default_factory=tuple)

    # -- building ---------------------------------------------------------

    @staticmethod
    def tag(tag_id: str) -> "TagExpression":
        """A single tag."""
        if not tag_id:
            raise ExpressionError("A tag expression needs a tag id")
        return TagExpression(operator=Operator.TAG, tag_id=tag_id)

    @staticmethod
    def not_(term: "TagExpression") -> "TagExpression":
        """Everything that does not match ``term``."""
        return TagExpression(operator=Operator.NOT, terms=(term,))

    @staticmethod
    def and_(*terms: "TagExpression") -> "TagExpression":
        """Items matching every term."""
        return TagExpression(operator=Operator.AND, terms=tuple(terms))

    @staticmethod
    def or_(*terms: "TagExpression") -> "TagExpression":
        """Items matching at least one term."""
        return TagExpression(operator=Operator.OR, terms=tuple(terms))

    @staticmethod
    def all_of(tag_ids: Iterable[str]) -> "TagExpression":
        """Items carrying every one of these tags."""
        ids = [tag_id for tag_id in tag_ids if tag_id]
        if not ids:
            raise ExpressionError("An expression needs at least one tag")
        return TagExpression.and_(*[TagExpression.tag(tag_id) for tag_id in ids])

    @staticmethod
    def any_of(tag_ids: Iterable[str]) -> "TagExpression":
        """Items carrying at least one of these tags."""
        ids = [tag_id for tag_id in tag_ids if tag_id]
        if not ids:
            raise ExpressionError("An expression needs at least one tag")
        return TagExpression.or_(*[TagExpression.tag(tag_id) for tag_id in ids])

    # -- structure --------------------------------------------------------

    @property
    def is_leaf(self) -> bool:
        return self.operator is Operator.TAG

    @property
    def tag_ids(self) -> tuple[str, ...]:
        """Every tag id this expression refers to, in order, without repeats."""
        found: list[str] = []

        def walk(node: "TagExpression") -> None:
            if node.operator is Operator.TAG:
                if node.tag_id and node.tag_id not in found:
                    found.append(node.tag_id)
                return
            for term in node.terms:
                walk(term)

        walk(self)
        return tuple(found)

    @property
    def is_empty(self) -> bool:
        """True when the expression refers to no tags at all."""
        return not self.tag_ids

    # -- serialising -------------------------------------------------------

    def to_dict(self) -> dict:
        """The expression as plain data, ready for JSON."""
        if self.operator is Operator.TAG:
            return {"op": Operator.TAG.value, "tag_id": self.tag_id}
        if self.operator is Operator.NOT:
            return {
                "op": Operator.NOT.value,
                "terms": [term.to_dict() for term in self.terms],
            }
        return {
            "op": self.operator.value,
            "terms": [term.to_dict() for term in self.terms],
        }

    def to_json(self) -> str:
        """The expression as a JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True)

    @staticmethod
    def from_dict(data: dict) -> "TagExpression":
        """Build an expression from plain data.

        Anything unrecognised raises rather than being quietly ignored,
        because a group whose expression cannot be read is a group that
        cannot be evaluated — and silently matching nothing would be
        the dangerous direction to fail in.
        """
        if not isinstance(data, dict):
            raise ExpressionError("An expression must be an object")

        raw_op = data.get("op")
        try:
            operator = Operator(raw_op)
        except ValueError as exc:
            raise ExpressionError(f"Unknown expression operator: {raw_op!r}") from exc

        if operator is Operator.TAG:
            tag_id = data.get("tag_id")
            if not tag_id:
                raise ExpressionError("A tag expression needs a tag id")
            return TagExpression.tag(tag_id)

        raw_terms = data.get("terms") or []
        terms = tuple(TagExpression.from_dict(term) for term in raw_terms)
        if not terms:
            raise ExpressionError(f"A {operator.value} expression needs at least one term")
        if operator is Operator.NOT and len(terms) != 1:
            raise ExpressionError("A not expression takes exactly one term")
        return TagExpression(operator=operator, terms=terms)

    @staticmethod
    def from_json(text: str) -> "TagExpression":
        """Build an expression from its stored JSON."""
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ExpressionError("The stored expression is not valid JSON") from exc
        return TagExpression.from_dict(data)

    # -- showing -----------------------------------------------------------

    def display_text(self, names: dict[str, str] | None = None) -> str:
        """The expression as the user should read it.

        ``names`` maps tag ids to tag names, so the display shows
        "Holiday AND summer" rather than a pair of ids.
        """
        names = names or {}

        def label(tag_id: str | None) -> str:
            if tag_id is None:
                return "?"
            return names.get(tag_id, tag_id)

        def walk(node: "TagExpression") -> str:
            if node.operator is Operator.TAG:
                return label(node.tag_id)
            if node.operator is Operator.NOT:
                return f"NOT {walk(node.terms[0])}"
            joiner = f" {node.operator.label} "
            return "(" + joiner.join(walk(term) for term in node.terms) + ")"

        return walk(self)

    def __str__(self) -> str:
        return self.display_text()

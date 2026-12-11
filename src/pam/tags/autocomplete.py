"""Suggesting tag names while the user types.

Autocomplete has one job: show the names that already exist, so the
user reuses a tag instead of creating a near-duplicate. It is a
*prefix* match, case-insensitively, because that is what people expect
when they start typing "hol" and want "holiday" and "holiday2024".

The suggestions are ordered sensibly: an exact match first, then
prefix matches by name length and alphabetically. That keeps the list
stable while the user keeps typing.
"""

from __future__ import annotations

from dataclasses import dataclass

from pam.tags.models import Tag
from pam.tags.repository import TagRepository


@dataclass(frozen=True)
class Suggestion:
    """One autocomplete candidate."""

    tag_id: str
    name: str

    @property
    def label(self) -> str:
        """The text shown in the list."""
        return self.name


class TagAutocomplete:
    """Finds tag names for the tag input."""

    def __init__(self, repository: TagRepository):
        self.repository = repository

    def suggest(self, prefix: str, limit: int = 10) -> list[Suggestion]:
        """The tags whose names start with ``prefix``.

        An empty prefix returns nothing. That is deliberate: dumping
        every tag into the list the moment the user focuses the field is
        noise, not help. Suggestions appear once there is something to
        match against.
        """
        cleaned = (prefix or "").strip()
        if not cleaned:
            return []

        needle = cleaned.lower()
        matches = [
            tag for tag in self.repository.list_all()
            if tag.name.lower().startswith(needle)
        ]
        matches.sort(key=self._sort_key(cleaned))
        return [
            Suggestion(tag_id=tag.tag_id, name=tag.name)
            for tag in matches[: max(0, limit)]
        ]

    def _sort_key(self, prefix: str):
        exact = prefix.lower()

        def key(tag: Tag):
            name = tag.name.lower()
            is_exact = name == exact
            # An exact match first, then the shortest names, then
            # alphabetically.
            return (0 if is_exact else 1, len(tag.name), tag.name.lower())

        return key

    def complete(self, prefix: str, limit: int = 10) -> list[str]:
        """Just the names, for a plain list of suggestions."""
        return [suggestion.name for suggestion in self.suggest(prefix, limit)]

    def matching(self, prefix: str) -> list[Tag]:
        """The matching tags themselves."""
        needle = (prefix or "").strip().lower()
        if not needle:
            return []
        return [
            tag for tag in self.repository.list_all()
            if tag.name.lower().startswith(needle)
        ]

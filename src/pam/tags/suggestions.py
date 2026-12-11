"""Presenting tag suggestions to the user, and recording what they accept.

The flow has three parts, and the middle one is the important one:

1. ``suggest()`` works out what could be tagged, using the extracted
   metadata and the analyzers.
2. The user reviews the list and decides, per suggestion: accept it,
   reject it, or change it to something else.
3. ``apply()`` stores the accepted ones as ordinary tag assignments.

Nothing is assigned until the user says so. The spec is explicit that
automatic suggestions must not remove the user's ability to review or
correct them, so the review step is a first-class part of the model
rather than an afterthought: a suggestion has a state, and it starts
as *proposed*.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass, field

from pam.media.models import MediaRepository
from pam.metadata.analyzers import AnalyzerRegistry, TagCandidate
from pam.metadata.merge import MetadataMerger
from pam.tags.models import AssignmentType, Tag
from pam.tags.repository import TagRepository

logger = logging.getLogger(__name__)


class SuggestionStatus(str, enum.Enum):
    """Where one suggestion is in the review."""

    #: Proposed by PAM, not yet looked at.
    PROPOSED = "proposed"

    #: The user accepted it as it stands.
    ACCEPTED = "accepted"

    #: The user rejected it.
    REJECTED = "rejected"

    #: The user replaced it with a different name.
    MODIFIED = "modified"

    #: It was already applied, so there was nothing to accept.
    ALREADY_ASSIGNED = "already_assigned"


@dataclass
class Suggestion:
    """One proposed tag, with the user's decision about it."""

    media_id: str
    name: str
    source: str = ""
    reason: str = ""
    confidence: float = 1.0
    status: SuggestionStatus = SuggestionStatus.PROPOSED
    #: The name the user chose instead, when they modified it.
    final_name: str | None = None

    @property
    def effective_name(self) -> str:
        """The name that will actually be applied."""
        if self.status is SuggestionStatus.MODIFIED and self.final_name:
            return self.final_name
        return self.name

    @property
    def is_accepted(self) -> bool:
        return self.status in (
            SuggestionStatus.ACCEPTED,
            SuggestionStatus.MODIFIED,
        )

    @property
    def is_pending(self) -> bool:
        return self.status is SuggestionStatus.PROPOSED


@dataclass
class SuggestionReview:
    """The whole set of suggestions for one media item."""

    media_id: str
    suggestions: list[Suggestion] = field(default_factory=list)

    @property
    def pending(self) -> list[Suggestion]:
        return [s for s in self.suggestions if s.is_pending]

    @property
    def accepted(self) -> list[Suggestion]:
        return [s for s in self.suggestions if s.is_accepted]

    @property
    def rejected(self) -> list[Suggestion]:
        return [
            s for s in self.suggestions if s.status is SuggestionStatus.REJECTED
        ]

    @property
    def is_empty(self) -> bool:
        return not self.suggestions

    def by_name(self, name: str) -> Suggestion | None:
        for suggestion in self.suggestions:
            if suggestion.name.lower() == name.lower():
                return suggestion
        return None


class SuggestionService:
    """Produces, reviews, and applies tag suggestions."""

    def __init__(
        self,
        connection,
        tags: TagRepository | None = None,
        analyzers: AnalyzerRegistry | None = None,
    ):
        self.connection = connection
        self.tags = tags or TagRepository(connection)
        self.analyzers = analyzers or AnalyzerRegistry.default()
        self.merger = MetadataMerger(connection)
        self.media_repository = MediaRepository(connection)

    # -- producing --------------------------------------------------------

    def candidates(self, media_id: str) -> list[TagCandidate]:
        """What could be suggested for one media item.

        The effective metadata is used — the user's corrections as well
        as the extracted values — because a corrected date is a better
        source than a wrong one in the file.
        """
        media = self.media_repository.get(media_id)
        fields = self.merger.effective_dict(media_id)
        return self.analyzers.analyze(media, fields)

    def suggest(self, media_id: str) -> SuggestionReview:
        """Build the review list for one media item.

        A suggestion the item already carries is marked
        ``already_assigned`` rather than proposed again: there is
        nothing for the user to decide about it.
        """
        existing = {
            tag.name.lower(): tag for tag in self.tags.tags_for_media(media_id)
        }

        suggestions: list[Suggestion] = []
        for candidate in self.candidates(media_id):
            status = SuggestionStatus.PROPOSED
            if candidate.key in existing:
                status = SuggestionStatus.ALREADY_ASSIGNED
            suggestions.append(
                Suggestion(
                    media_id=media_id,
                    name=candidate.name,
                    source=candidate.source.value
                    if hasattr(candidate.source, "value") else str(candidate.source),
                    reason=candidate.reason,
                    confidence=candidate.confidence,
                    status=status,
                )
            )

        return SuggestionReview(media_id=media_id, suggestions=suggestions)

    def suggest_many(self, media_ids: list[str]) -> list[SuggestionReview]:
        """The review lists for several items."""
        return [self.suggest(media_id) for media_id in media_ids]

    # -- reviewing --------------------------------------------------------

    def accept(self, review: SuggestionReview, name: str) -> Suggestion:
        """Accept one suggestion as it stands."""
        suggestion = self._find(review, name)
        suggestion.status = SuggestionStatus.ACCEPTED
        return suggestion

    def reject(self, review: SuggestionReview, name: str) -> Suggestion:
        """Reject one suggestion."""
        suggestion = self._find(review, name)
        suggestion.status = SuggestionStatus.REJECTED
        return suggestion

    def modify(self, review: SuggestionReview, name: str, new_name: str) -> Suggestion:
        """Replace a suggestion's name with one of the user's own.

        A modified suggestion is an accepted suggestion with a
        different name, so it is applied the same way.
        """
        suggestion = self._find(review, name)
        cleaned = (new_name or "").strip()
        if not cleaned:
            raise ValueError("A tag name is needed")
        suggestion.final_name = cleaned
        suggestion.status = SuggestionStatus.MODIFIED
        return suggestion

    def accept_all(self, review: SuggestionReview) -> int:
        """Accept every suggestion that is still pending."""
        accepted = 0
        for suggestion in review.pending:
            suggestion.status = SuggestionStatus.ACCEPTED
            accepted += 1
        return accepted

    def reject_all(self, review: SuggestionReview) -> int:
        """Reject every suggestion that is still pending."""
        rejected = 0
        for suggestion in review.pending:
            suggestion.status = SuggestionStatus.REJECTED
            rejected += 1
        return rejected

    # -- applying ---------------------------------------------------------

    def apply(self, review: SuggestionReview) -> list[Tag]:
        """Store the accepted suggestions as ordinary tag assignments.

        Only accepted suggestions are applied. A rejected or still
        pending one is left alone, and the assignment is recorded as
        ``automatic`` so that it is clear the tag was suggested rather
        than typed by the user.
        """
        applied: list[Tag] = []
        for suggestion in review.accepted:
            name = suggestion.effective_name
            try:
                tag, _created = self.tags.create_if_missing(name)
            except Exception as exc:
                logger.warning("Could not create the tag %r: %s", name, exc)
                continue
            self.tags.assign(
                review.media_id, tag.tag_id, AssignmentType.AUTOMATIC
            )
            applied.append(tag)
        return applied

    def apply_decision(
        self,
        media_id: str,
        accepted: list[str] | None = None,
        rejected: list[str] | None = None,
        modified: dict[str, str] | None = None,
    ) -> SuggestionReview:
        """The whole flow in one call: suggest, decide, apply.

        ``accepted`` and ``rejected`` hold the suggestion names as they
        were proposed; ``modified`` maps a proposed name to the name
        the user wants instead.
        """
        review = self.suggest(media_id)

        for name in rejected or []:
            self.reject(review, name)
        for name in accepted or []:
            self.accept(review, name)
        for name, new_name in (modified or {}).items():
            self.modify(review, name, new_name)

        self.apply(review)
        return review

    # -- helpers ----------------------------------------------------------

    @staticmethod
    def _find(review: SuggestionReview, name: str) -> Suggestion:
        suggestion = review.by_name(name)
        if suggestion is None:
            raise KeyError(f"No suggestion named {name!r}")
        return suggestion

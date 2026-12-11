"""Tags: stable ids, assignments, groups, and autocomplete."""

from pam.tags.autocomplete import Suggestion, TagAutocomplete
from pam.tags.models import (
    FAMILY_AND_FRIENDS,
    AssignmentType,
    DuplicateTagError,
    InvalidTagName,
    Tag,
    TagAssignment,
    TagError,
    TagGroup,
    new_tag_id,
    validate_tag_name,
)
from pam.tags.suggestions import (
    Suggestion,
    SuggestionReview,
    SuggestionService,
    SuggestionStatus,
)
from pam.tags.repository import TagRepository

__all__ = [
    "AssignmentType",
    "DuplicateTagError",
    "FAMILY_AND_FRIENDS",
    "InvalidTagName",
    "Suggestion",
    "SuggestionReview",
    "SuggestionService",
    "SuggestionStatus",
    "Tag",
    "TagAssignment",
    "TagAutocomplete",
    "TagError",
    "TagGroup",
    "TagRepository",
    "new_tag_id",
    "validate_tag_name",
]

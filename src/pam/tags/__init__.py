"""Tags: stable ids, assignments, groups, and autocomplete."""

from pam.tags.autocomplete import Suggestion, TagAutocomplete
from pam.tags.expressions import ExpressionError, Operator, TagExpression
from pam.tags.filtering import FilterResult, TagFilter
from pam.tags.groups import (
    DependencyReport,
    GroupStatus,
    TagGroup,
    TagGroupService,
)
from pam.tags.history import ExpressionHistory, HistoryEntry
from pam.tags.query import FilterMode, TagQuery, build_query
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
    "DependencyReport",
    "ExpressionError",
    "ExpressionHistory",
    "FAMILY_AND_FRIENDS",
    "FilterMode",
    "FilterResult",
    "GroupStatus",
    "HistoryEntry",
    "InvalidTagName",
    "Operator",
    "Suggestion",
    "SuggestionReview",
    "SuggestionService",
    "SuggestionStatus",
    "Tag",
    "TagAssignment",
    "TagAutocomplete",
    "TagError",
    "TagExpression",
    "TagFilter",
    "TagGroup",
    "TagGroupService",
    "TagQuery",
    "TagRepository",
    "build_query",
    "new_tag_id",
    "validate_tag_name",
]

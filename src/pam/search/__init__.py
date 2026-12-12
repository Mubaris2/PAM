"""Searching the archive.

Two kinds of search live here:

* ``quick`` — the single-line text search in the Archive section, matching
  across the metadata fields the user has chosen. It is general and
  text-oriented, not image-specific.
* ``advanced`` — the query builder with ranges and Boolean logic, which is
  Step 21 and is not here yet.

The quick search is deliberately simple. It matches case-insensitively on
substrings, and every word the user typed must appear. Anything cleverer
surprises people, and a search box that behaves differently from what it
looks like is a search box people stop trusting.

The advanced search is the opposite: exact criteria, combined with AND,
stored as structured data, and saved for reuse. It lives in ``advanced``
and is what the dedicated Search section uses.
"""

from __future__ import annotations

from pam.search.advanced import (
    AdvancedQuery,
    AdvancedSearchResult,
    AdvancedSearchService,
    QueryError,
    RangeCriterion,
    RangeKind,
    SavedSearch,
    SavedSearchService,
)
from pam.search.quick import (
    MatchMode,
    QuickSearchResult,
    QuickSearchService,
)

__all__ = [
    "AdvancedQuery",
    "AdvancedSearchResult",
    "AdvancedSearchService",
    "MatchMode",
    "QueryError",
    "QuickSearchResult",
    "QuickSearchService",
    "RangeCriterion",
    "RangeKind",
    "SavedSearch",
    "SavedSearchService",
]

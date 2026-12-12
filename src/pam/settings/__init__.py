"""Application settings.

Only the quick-search field setting exists so far. Step 32 replaces this
with a proper centralised settings system, so the pieces here are
deliberately small and self-contained: a dataclass for the value, and a
store that reads and writes it in the config directory.

The setting lives in the config directory rather than in the database
because a database rebuild should not cost the user their preferences.
"""

from __future__ import annotations

from pam.settings.search_fields import (
    ALWAYS_SEARCHED,
    DEFAULT_SEARCH_FIELDS,
    SearchFieldSettings,
    SearchFieldStore,
)

__all__ = [
    "ALWAYS_SEARCHED",
    "DEFAULT_SEARCH_FIELDS",
    "SearchFieldSettings",
    "SearchFieldStore",
]

"""Application settings.

The settings are **centralised**: one store, one place on disk, one
object that holds every value. Step 32 generalises what used to be a
single quick-search field file into that system.

The quick-search field list keeps its own file, because the search code
already reads it from there and moving it would break a working path
for no gain. The central store reads and writes it too, so the settings
screen is still the one place the user goes.
"""

from __future__ import annotations

from pam.settings.models import (
    DEFAULT_WORKER_FRACTION,
    Appearance,
    AppSettings,
    BatchCompletion,
    GridDensity,
    NotificationLevel,
)
from pam.settings.persistence import SettingsStore
from pam.settings.search_fields import (
    ALWAYS_SEARCHED,
    DEFAULT_SEARCH_FIELDS,
    SearchFieldSettings,
    SearchFieldStore,
)

__all__ = [
    "ALWAYS_SEARCHED",
    "DEFAULT_SEARCH_FIELDS",
    "DEFAULT_WORKER_FRACTION",
    "Appearance",
    "AppSettings",
    "BatchCompletion",
    "GridDensity",
    "NotificationLevel",
    "SearchFieldSettings",
    "SearchFieldStore",
    "SettingsStore",
]

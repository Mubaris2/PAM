"""Which metadata fields quick search looks at.

Quick search is described in the specification as general and text-oriented,
not image-specific. The list of fields it searches is therefore a **setting**,
not a constant in the code: the user decides what a search should cover.

Three rules shape this module:

* **The default set is small and sane.** Searching every field PAM has ever
  stored produces a noisy result set, so the defaults are the fields a person
  actually types: file name, title, description, and the things the extractors
  are most likely to have read.
* **Fields the archive does not have yet are still selectable.** A user who
  intends to extract `Caption` later should be able to turn it on now; until
  the field exists it simply matches nothing.
* **The setting is ordinary data.** It is a list of field names in the config
  file, so it is portable, editable, and survives a database rebuild.

The metadata that quick search reads is the **effective** metadata — the
extracted values with the user's corrections applied. Searching the raw base
instead would match on values the user has already corrected away, which is
exactly backwards.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


#: The fields quick search covers unless the user changes the setting.
#:
#: These are the fields a person is likely to type into a search box: what
#: the file is called, what it depicts, and the basic descriptive fields the
#: extractors read most often. `original_filename` is always searched and is
#: not configurable, because a search that ignores the file's own name is
#: not a search.
DEFAULT_SEARCH_FIELDS: tuple[str, ...] = (
    "original_filename",
    "title",
    "description",
    "comment",
    "caption",
    "model",
    "make",
    "software",
    "artist",
    "copyright",
    "location",
    "city",
    "country",
)

#: The field that is always searched, whatever the setting says. It is not
#: offered as a toggle because turning it off would make quick search ignore
#: the file's own name.
ALWAYS_SEARCHED: tuple[str, ...] = ("original_filename",)


@dataclass
class SearchFieldSettings:
    """The user's choice of which fields quick search covers."""

    enabled_fields: list[str] = field(default_factory=lambda: list(DEFAULT_SEARCH_FIELDS))

    # -- reading ----------------------------------------------------------

    def fields(self) -> list[str]:
        """The fields to search, with duplicates removed and order kept."""
        seen: list[str] = []
        for name in list(ALWAYS_SEARCHED) + list(self.enabled_fields):
            cleaned = (name or "").strip()
            if cleaned and cleaned not in seen:
                seen.append(cleaned)
        return seen

    def is_enabled(self, field_name: str) -> bool:
        """Whether a field takes part in quick search."""
        cleaned = (field_name or "").strip()
        return cleaned in self.fields()

    # -- writing ----------------------------------------------------------

    def set_enabled(self, field_name: str, enabled: bool) -> None:
        """Turn one field on or off.

        A field that is always searched cannot be turned off — not because
        the user is not trusted, but because the alternative makes quick
        search stop being a search over the archive.
        """
        cleaned = (field_name or "").strip()
        if not cleaned:
            return
        if cleaned in ALWAYS_SEARCHED:
            return

        if enabled:
            if cleaned not in self.enabled_fields:
                self.enabled_fields.append(cleaned)
        else:
            self.enabled_fields = [
                name for name in self.enabled_fields if name != cleaned
            ]

    def set_fields(self, field_names: list[str]) -> None:
        """Replace the whole set, keeping the always-searched fields."""
        cleaned = [
            (name or "").strip() for name in field_names if (name or "").strip()
        ]
        merged = [name for name in cleaned if name not in ALWAYS_SEARCHED]
        self.enabled_fields = merged

    def reset_to_defaults(self) -> None:
        """Restore the default field set."""
        self.enabled_fields = list(DEFAULT_SEARCH_FIELDS)

    # -- serialising -------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "version": 1,
            "enabled_fields": self.fields(),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    @staticmethod
    def from_dict(data: dict | None) -> "SearchFieldSettings":
        """Read the setting back.

        A missing or unreadable setting falls back to the defaults rather
        than to "search nothing", because a quick search that silently
        matches nothing looks like a broken archive.
        """
        if not isinstance(data, dict):
            return SearchFieldSettings()

        raw = data.get("enabled_fields")
        if not isinstance(raw, list):
            return SearchFieldSettings()

        names = [str(name).strip() for name in raw]
        names = [name for name in names if name]
        kept = [name for name in names if name not in ALWAYS_SEARCHED]
        if not kept:
            # Everything was disabled: restore the defaults rather than
            # leaving the user with a search that can never match.
            return SearchFieldSettings()
        return SearchFieldSettings(enabled_fields=kept)

    @staticmethod
    def from_json(text: str) -> "SearchFieldSettings":
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return SearchFieldSettings()
        return SearchFieldSettings.from_dict(data)


class SearchFieldStore:
    """Reads and writes the quick-search field setting.

    The setting lives in the config directory next to the rest of the
    settings, as its own file. It is deliberately not in the database: a
    database rebuild should not cost the user their search preferences.
    """

    def __init__(self, config_dir: Path | str | None = None):
        self._config_dir = Path(config_dir) if config_dir else None
        self._settings = SearchFieldSettings()

    # -- paths -------------------------------------------------------------

    def path(self) -> Path:
        """Where the setting is stored."""
        if self._config_dir is not None:
            return self._config_dir / "search_fields.json"
        from pam.config import AppConfig

        return AppConfig.load().config_path.parent / "search_fields.json"

    # -- reading and writing -----------------------------------------------

    def load(self, fallback: SearchFieldSettings | None = None) -> SearchFieldSettings:
        """Read the setting, falling back to the defaults.

        A `fallback` is used when nothing has been saved yet, so a caller
        that already holds a chosen set (the search service, say) does not
        lose it to the defaults.
        """
        default = fallback or SearchFieldSettings()
        path = self.path()
        if not path.exists():
            return default
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            logger.warning("Could not read %s; using the default search fields", path)
            return default
        return SearchFieldSettings.from_json(text)

    def save(self, settings: SearchFieldSettings) -> None:
        """Write the setting immediately.

        Settings persist on change rather than on exit, because a user who
        changes a preference and then closes the application has every
        reason to expect it to have stuck.
        """
        path = self.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(settings.to_json() + "\n", encoding="utf-8")
        self._settings = settings

    @property
    def settings(self) -> SearchFieldSettings:
        """The setting, loaded on first use."""
        if not self._settings.fields():
            self._settings = self.load()
        return self._settings
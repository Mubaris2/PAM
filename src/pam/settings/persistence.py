"""Reading and writing the settings.

The settings live in the XDG config directory as one JSON file,
``settings.json``, so that:

* a database rebuild does not cost the user their preferences;
* the file can be copied between machines;
* the user can look at it and see what PAM thinks.

**Changes persist immediately.** Not on exit, not on an "Apply" button.
A user who changes a preference and then closes the window has every
reason to expect it to have stuck, so the store writes on every change.

**The quick-search field list lives in its own file.** It already did,
and the search code reads it from there; moving it would mean breaking a
working, tested path for no gain. The central store *reports* the
quick-search fields so the settings screen can show and change them,
and the two stores are written together.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from pam.settings.models import AppSettings
from pam.settings.search_fields import (
    SearchFieldSettings,
    SearchFieldStore,
)

logger = logging.getLogger(__name__)


class SettingsStore:
    """Reads and writes the application's settings."""

    def __init__(self, config_dir: Path | str | None = None):
        self._config_dir = Path(config_dir) if config_dir else None
        self._settings: AppSettings | None = None

    # -- paths -------------------------------------------------------------

    def config_dir(self) -> Path:
        """The config directory the settings live in.

        This is worked out directly from the XDG environment rather
        than through :class:`~pam.config.AppConfig`, because the app
        config reads the settings file on load and the two would
        otherwise call each other in a circle.
        """
        if self._config_dir is not None:
            return self._config_dir

        from pam.config import APP_NAME

        raw = os.environ.get("XDG_CONFIG_HOME")
        base = Path(raw) if raw and Path(raw).is_absolute() else Path.home() / ".config"
        return base / APP_NAME

    def path(self) -> Path:
        """Where the settings file is."""
        return self.config_dir() / "settings.json"

    def search_fields_path(self) -> Path:
        """Where the quick-search field list is."""
        return self.config_dir() / "search_fields.json"

    # -- reading -----------------------------------------------------------

    def load(self) -> AppSettings:
        """Read the settings, falling back to the agreed defaults.

        A missing file is the normal first-run case, not a failure. An
        unreadable or malformed file is also not fatal: the defaults
        are used and the file is left alone for the user to look at.
        """
        path = self.path()
        if not path.exists():
            self._settings = AppSettings()
            return self._settings

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            logger.warning(
                "Could not read %s; using the default settings", path
            )
            self._settings = AppSettings()
            return self._settings

        self._settings = AppSettings.from_dict(data)
        return self._settings

    def load_search_fields(self) -> SearchFieldSettings:
        """The quick-search field list."""
        return SearchFieldStore(self.config_dir()).load()

    @property
    def settings(self) -> AppSettings:
        """The settings, loaded on first use."""
        if self._settings is None:
            self._settings = self.load()
        return self._settings

    # -- writing -----------------------------------------------------------

    def save(self, settings: AppSettings) -> None:
        """Write the settings immediately."""
        path = self.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(settings.to_dict(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        self._settings = settings

    def save_search_fields(self, fields: SearchFieldSettings) -> None:
        """Write the quick-search field list immediately."""
        SearchFieldStore(self.config_dir()).save(fields)

    def reset_to_defaults(self) -> AppSettings:
        """Restore the agreed defaults and write them out."""
        defaults = AppSettings()
        self.save(defaults)
        return defaults


__all__ = ["SettingsStore"]

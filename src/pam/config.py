"""Application configuration using XDG Base Directory conventions."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

APP_NAME = "pam"


def _xdg_dir(env_var: str, default: str) -> Path:
    raw = os.environ.get(env_var)
    base = Path(raw) if raw and Path(raw).is_absolute() else Path.home() / default
    return base / APP_NAME


@dataclass
class AppConfig:
    """Runtime paths and settings for PAM."""

    app_name: str = "PAM"
    data_dir: Path = field(default_factory=lambda: _xdg_dir("XDG_DATA_HOME", ".local/share"))
    config_dir: Path = field(default_factory=lambda: _xdg_dir("XDG_CONFIG_HOME", ".config"))
    cache_dir: Path = field(default_factory=lambda: _xdg_dir("XDG_CACHE_HOME", ".cache"))
    log_level: str = "INFO"
    worker_thread_limit: int | None = None

    @property
    def database_path(self) -> Path:
        return self.data_dir / "pam.db"

    @property
    def config_path(self) -> Path:
        """Where the *runtime* configuration is stored.

        This is deliberately not `settings.json`: that file belongs to the
        user's settings, written by :class:`pam.settings.SettingsStore`,
        and the two must not overwrite each other.
        """
        return self.config_dir / "runtime.json"

    @property
    def log_path(self) -> Path:
        return self.cache_dir / "pam.log"

    @property
    def thumbnail_dir(self) -> Path:
        return self.cache_dir / "thumbnails"

    def ensure_directories(self) -> None:
        for directory in (
            self.data_dir,
            self.config_dir,
            self.cache_dir,
            self.thumbnail_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def save(self) -> None:
        self.ensure_directories()
        payload = {
            "app_name": self.app_name,
            "log_level": self.log_level,
            "worker_thread_limit": self.worker_thread_limit,
        }
        self.config_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    @classmethod
    def load(cls) -> "AppConfig":
        config = cls()
        if config.config_path.exists():
            try:
                payload = json.loads(config.config_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                payload = {}
            config.log_level = payload.get("log_level", config.log_level)
            config.worker_thread_limit = payload.get("worker_thread_limit")
        config.ensure_directories()
        return config

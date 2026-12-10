"""Shared fixtures: isolated XDG directories and a fresh migrated database.

Every test runs against temporary directories. Nothing here touches the
developer's real ``~/.local/share/pam`` or ``~/.config/pam``.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterator

import pytest

import pam.logging_config as logging_config
from pam.config import AppConfig
from pam.db.schema import Database


@pytest.fixture
def xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Redirect all XDG directories into a throwaway tree."""
    base = tmp_path / "xdg"
    dirs = {
        "XDG_DATA_HOME": base / "data",
        "XDG_CONFIG_HOME": base / "config",
        "XDG_CACHE_HOME": base / "cache",
    }
    for env_var, path in dirs.items():
        monkeypatch.setenv(env_var, str(path))
    yield dirs


@pytest.fixture
def config(xdg: dict[str, Path]) -> AppConfig:
    """A config rooted in the temporary XDG tree."""
    return AppConfig.load()


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    """A fresh, migrated database in a temp directory."""
    database = Database(tmp_path / "pam.db")
    database.connect()
    database.migrate()
    yield database
    database.close()


@pytest.fixture
def clean_root_logger() -> Iterator[None]:
    """Undo logging handlers installed on the root logger by tests."""
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    saved_flag = logging_config._configured
    yield
    for handler in root.handlers[:]:
        root.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass
    for handler in saved_handlers:
        root.addHandler(handler)
    root.setLevel(saved_level)
    logging_config._configured = saved_flag
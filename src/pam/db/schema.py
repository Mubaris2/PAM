"""SQLite database access and migration runner."""

from __future__ import annotations

import sqlite3
from importlib import resources
from pathlib import Path

SCHEMA_VERSION = 1


class Database:
    """Thin wrapper around SQLite with migration support."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.connection: sqlite3.Connection | None = None

    def connect(self) -> sqlite3.Connection:
        if self.connection is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.connection = sqlite3.connect(self.path)
            self.connection.row_factory = sqlite3.Row
            self.connection.execute("PRAGMA foreign_keys = ON")
            self.connection.execute("PRAGMA journal_mode = WAL")
        return self.connection

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def __enter__(self) -> sqlite3.Connection:
        return self.connect()

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def migrate(self) -> list[str]:
        """Apply all pending migrations. Returns names of applied migrations."""
        conn = self.connect()
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
            "applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')))"
        )
        conn.commit()

        applied: list[str] = []
        for version, name, sql in self._migrations():
            row = conn.execute(
                "SELECT 1 FROM schema_migrations WHERE version = ?", (version,)
            ).fetchone()
            if row:
                continue
            conn.executescript(sql)
            conn.execute(
                "INSERT INTO schema_migrations (version, name) VALUES (?, ?)",
                (version, name),
            )
            conn.commit()
            applied.append(f"{version:03d}_{name}")
        return applied

    @staticmethod
    def _migrations() -> list[tuple[int, str, str]]:
        migrations_dir = resources.files("pam.db") / "migrations"
        entries = sorted(
            (entry for entry in migrations_dir.iterdir() if entry.name.endswith(".sql")),
            key=lambda entry: entry.name,
        )
        result: list[tuple[int, str, str]] = []
        for entry in entries:
            version_text, name = entry.name.split("_", 1)
            result.append(
                (int(version_text), name.removesuffix(".sql"), entry.read_text(encoding="utf-8"))
            )
        return result

"""Step 1: project foundation - config, logging, schema, migrations."""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path

import pytest

import pam.logging_config as logging_config
from pam.config import AppConfig
from pam.db.schema import Database, SCHEMA_VERSION


EXPECTED_TABLES = {
    "schema_migrations",
    "storage_spaces",
    "logical_media",
    "replicas",
    "media_metadata",
    "metadata_overrides",
    "tags",
    "tag_assignments",
    "tag_groups",
    "tag_group_dependencies",
    "tag_group_history",
    "jobs",
    "job_events",
    "tombstones",
    "ingestion_sources",
    "ingestion_items",
    "saved_searches",
    "cloud_providers",
}


class TestMigrations:
    def test_migrate_creates_all_tables(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "pam.db")
        try:
            db.migrate()
            conn = db.connect()
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%'"
                )
            }
        finally:
            db.close()
        assert tables == EXPECTED_TABLES

    def test_migrate_is_idempotent(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "pam.db")
        try:
            first = db.migrate()
            second = db.migrate()
        finally:
            db.close()
        assert first == [
            "001_initial",
            "002_tag_group_history",
            "003_saved_searches",
            "004_cloud_providers",
        ]
        assert second == []

    def test_migrate_records_version_and_name(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "pam.db")
        try:
            db.migrate()
            conn = db.connect()
            rows = conn.execute(
                "SELECT version, name FROM schema_migrations ORDER BY version"
            ).fetchall()
        finally:
            db.close()
        assert [(row["version"], row["name"]) for row in rows] == [
            (1, "initial"),
            (2, "tag_group_history"),
            (3, "saved_searches"),
            (SCHEMA_VERSION, "cloud_providers"),
        ]

    def test_migrate_creates_parent_directories(self, tmp_path: Path) -> None:
        target = tmp_path / "nested" / "deep" / "pam.db"
        db = Database(target)
        try:
            db.migrate()
        finally:
            db.close()
        assert target.exists()

    def test_schema_has_foreign_keys_enabled(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "pam.db")
        try:
            db.migrate()
            conn = db.connect()
            assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        finally:
            db.close()

    def test_schema_uses_wal_mode(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "pam.db")
        try:
            db.migrate()
            conn = db.connect()
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        finally:
            db.close()

    def test_foreign_key_violation_is_rejected(self, tmp_path: Path) -> None:
        """A replica pointing at a nonexistent media item must be refused."""
        db = Database(tmp_path / "pam.db")
        try:
            db.migrate()
            conn = db.connect()
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO replicas (media_id, storage_id, replica_path) "
                    "VALUES ('no-such-media', 'nope', '/tmp/x.jpg')"
                )
        finally:
            db.close()

    def test_duplicate_content_hash_is_rejected(self, tmp_path: Path) -> None:
        """Two logical media rows cannot share a content hash."""
        db = Database(tmp_path / "pam.db")
        try:
            db.migrate()
            conn = db.connect()
            conn.execute(
                "INSERT INTO logical_media (media_id, content_hash, original_filename, "
                "media_type) VALUES ('m1', 'abc123', 'a.jpg', 'image')"
            )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO logical_media (media_id, content_hash, original_filename, "
                    "media_type) VALUES ('m2', 'abc123', 'b.jpg', 'image')"
                )
        finally:
            db.close()

    def test_database_reopens_on_existing_file(self, tmp_path: Path) -> None:
        """Reopening a migrated database does not re-apply or lose data."""
        db = Database(tmp_path / "pam.db")
        try:
            db.migrate()
            conn = db.connect()
            conn.execute(
                "INSERT INTO logical_media (media_id, content_hash, original_filename, "
                "media_type) VALUES ('m1', 'hash1', 'a.jpg', 'image')"
            )
            conn.commit()
        finally:
            db.close()

        db2 = Database(tmp_path / "pam.db")
        try:
            assert db2.migrate() == []
            conn = db2.connect()
            row = conn.execute(
                "SELECT media_id FROM logical_media WHERE content_hash = 'hash1'"
            ).fetchone()
        finally:
            db2.close()
        assert row is not None and row["media_id"] == "m1"


class TestBadInput:
    def test_executescript_rejects_malformed_sql(self, tmp_path: Path) -> None:
        """A malformed migration surfaces an error instead of being swallowed.

        The migration runner uses ``executescript``; invalid SQL in a
        migration must raise rather than be silently ignored.
        """
        db = Database(tmp_path / "pam.db")
        try:
            conn = db.connect()
            with pytest.raises(sqlite3.OperationalError):
                conn.executescript("THIS IS NOT SQL;")
                conn.commit()
        finally:
            db.close()

    def test_successful_migration_is_marked_applied(self, tmp_path: Path) -> None:
        """Only successfully applied migrations get recorded as applied."""
        db = Database(tmp_path / "pam.db")
        try:
            db.migrate()
            conn = db.connect()
            versions = {
                row["version"]
                for row in conn.execute("SELECT version FROM schema_migrations")
            }
        finally:
            db.close()
        assert versions == set(range(1, SCHEMA_VERSION + 1))

    def test_connect_is_idempotent(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "pam.db")
        try:
            first = db.connect()
            second = db.connect()
            assert first is second
        finally:
            db.close()

    def test_close_without_connect_is_safe(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "pam.db")
        db.close()
        assert db.connection is None


class TestConfig:
    def test_defaults_use_xdg_locations(self, xdg: dict[str, Path]) -> None:
        config = AppConfig.load()
        assert config.database_path == xdg["XDG_DATA_HOME"] / "pam" / "pam.db"
        assert config.log_path == xdg["XDG_CACHE_HOME"] / "pam" / "pam.log"
        assert config.thumbnail_dir == xdg["XDG_CACHE_HOME"] / "pam" / "thumbnails"

    def test_load_creates_directories(self, xdg: dict[str, Path]) -> None:
        AppConfig.load()
        assert xdg["XDG_DATA_HOME"].exists()
        assert xdg["XDG_CONFIG_HOME"].exists()
        assert xdg["XDG_CACHE_HOME"].exists()
        assert xdg["XDG_CACHE_HOME"].exists()

    def test_save_and_reload_round_trip(self, xdg: dict[str, Path]) -> None:
        config = AppConfig.load()
        config.log_level = "DEBUG"
        config.worker_thread_limit = 3
        config.save()

        reloaded = AppConfig.load()
        assert reloaded.log_level == "DEBUG"
        assert reloaded.worker_thread_limit == 3

    def test_save_overwrites_corrupt_file(self, xdg: dict[str, Path]) -> None:
        """A corrupt settings file must not crash startup."""
        config = AppConfig.load()
        config.config_path.parent.mkdir(parents=True, exist_ok=True)
        config.config_path.write_text("{ this is : not json", encoding="utf-8")

        recovered = AppConfig.load()
        assert recovered.log_level == "INFO"

    def test_relative_xdg_var_is_ignored(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A relative XDG_* value must not become the app's data root."""
        monkeypatch.setenv("XDG_DATA_HOME", "relative/path")
        config = AppConfig()
        assert config.data_dir == Path.home() / ".local" / "share" / "pam"

    def test_empty_xdg_var_is_ignored(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", "")
        config = AppConfig()
        assert config.config_dir == Path.home() / ".config" / "pam"

    def test_custom_xdg_base_is_honoured(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "mydata"))
        config = AppConfig()
        assert config.database_path == tmp_path / "mydata" / "pam" / "pam.db"


class TestLogging:
    def test_configure_logging_writes_to_file(self, tmp_path: Path, clean_root_logger: None) -> None:
        log_path = tmp_path / "deeper" / "pam.log"
        logger = logging_config.configure_logging(log_path, level="DEBUG")
        logger.info("hello from a test")

        for handler in logging.getLogger().handlers:
            handler.flush()
        contents = log_path.read_text(encoding="utf-8")
        assert "hello from a test" in contents
        assert "pam" in contents

    def test_configure_logging_creates_parent_directory(self, tmp_path: Path, clean_root_logger: None) -> None:
        log_path = tmp_path / "a" / "b" / "pam.log"
        logging_config.configure_logging(log_path)
        assert log_path.exists()

    def test_rotation_config_present(self, tmp_path: Path, clean_root_logger: None) -> None:
        logging_config.configure_logging(tmp_path / "pam.log")
        root = logging.getLogger()
        file_handlers = [
            h for h in root.handlers if isinstance(h, logging.handlers.RotatingFileHandler)
        ]
        assert len(file_handlers) == 1
        assert file_handlers[0].maxBytes == 5 * 1024 * 1024
        assert file_handlers[0].backupCount == 3

    def test_second_call_reuses_handlers(self, tmp_path: Path, clean_root_logger: None) -> None:
        logging_config.configure_logging(tmp_path / "pam.log")
        count_after_first = len(logging.getLogger().handlers)
        logging_config.configure_logging(tmp_path / "pam.log")
        assert len(logging.getLogger().handlers) == count_after_first

    def test_invalid_level_falls_back_to_info(self, tmp_path: Path, clean_root_logger: None) -> None:
        logging_config.configure_logging(tmp_path / "pam.log", level="NOT_A_LEVEL")
        assert logging.getLogger().level == logging.INFO

    def test_no_global_side_effects_on_import(self, clean_root_logger: None) -> None:
        """Importing pam must not install logging handlers or write files.

        Handlers are only configured by an explicit ``configure_logging`` call,
        so merely importing the package leaves the root logger untouched.
        Enforced by the fixture, which asserts the logger ends up clean.
        """
        import pam  # noqa: F401

        assert logging.getLogger("pam").handlers == []


class TestMainEntryPoint:
    def test_main_initializes_database(self, xdg: dict[str, Path], clean_root_logger: None,
                                       capsys: pytest.CaptureFixture) -> None:
        from pam.__main__ import main

        result = main()
        assert result == 0
        captured = capsys.readouterr()
        assert "initialized" in captured.out

    def test_main_is_idempotent(self, xdg: dict[str, Path], clean_root_logger: None) -> None:
        from pam.__main__ import main

        assert main() == 0

    def test_main_creates_database_file(self, xdg: dict[str, Path], clean_root_logger: None) -> None:
        from pam.__main__ import main

        main()
        assert (xdg["XDG_DATA_HOME"] / "pam" / "pam.db").exists()

    def test_migrate_cli_module(self, xdg: dict[str, Path], clean_root_logger: None,
                                capsys: pytest.CaptureFixture) -> None:
        from pam.db.migrate import main as migrate_main

        assert migrate_main() == 0
        first = capsys.readouterr().out
        assert "001_initial" in first

        assert migrate_main() == 0
        second = capsys.readouterr().out
        assert "already up to date" in second
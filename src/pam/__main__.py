"""Entry point for the PAM desktop application."""

from __future__ import annotations

import sys

from pam.config import AppConfig
from pam.db.schema import Database
from pam.logging_config import configure_logging


def main() -> int:
    config = AppConfig.load()
    configure_logging(config.log_path)
    database = Database(config.database_path)
    database.connect()
    database.migrate()
    database.close()
    print(f"PAM {config.app_name} initialized. Data: {config.data_dir}")
    return 0


def gui() -> int:
    """Open the PAM window.

    This is the real application. ``pam`` (the console script) still
    only prepares the database, so a headless machine can initialise
    PAM without needing a display.
    """
    config = AppConfig.load()
    configure_logging(config.log_path)
    database = Database(config.database_path)
    database.connect()
    database.migrate()

    from pam.ui import run

    return run()


if __name__ == "__main__":
    sys.exit(main())

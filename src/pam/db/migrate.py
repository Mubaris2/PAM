"""Command-line migration runner: ``python -m pam.db.migrate``."""

from __future__ import annotations

import sys

from pam.config import AppConfig
from pam.db.schema import Database


def main() -> int:
    config = AppConfig.load()
    database = Database(config.database_path)
    try:
        applied = database.migrate()
    finally:
        database.close()

    if applied:
        print(f"Applied {len(applied)} migration(s): {', '.join(applied)}")
    else:
        print("Database is already up to date.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

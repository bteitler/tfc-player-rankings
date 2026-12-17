"""Remove legacy '.html' suffixes from stored Hampalyzer player IDs."""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path


DEFAULT_DATABASE = "hampalyzer.sqlite3"


def patch_player_ids(database_path: str | Path) -> int:
    """Strip a trailing .html from player IDs and return the number changed."""
    with sqlite3.connect(database_path) as connection:
        cursor = connection.execute(
            """UPDATE players
               SET player_id = substr(player_id, 1, length(player_id) - 5)
               WHERE player_id IS NOT NULL
                 AND lower(player_id) LIKE '%.html'"""
        )
        return cursor.rowcount


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db",
        default=DEFAULT_DATABASE,
        help=f"SQLite database path (default: {DEFAULT_DATABASE})",
    )
    args = parser.parse_args()
    database_path = Path(args.db)
    if not database_path.is_file():
        parser.error(f"Database not found: {database_path}")

    try:
        changed = patch_player_ids(database_path)
    except sqlite3.Error as error:
        parser.error(f"Could not patch database {database_path}: {error}")
    print(f"Removed .html from {changed} player ID value(s) in {database_path}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

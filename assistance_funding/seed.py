"""Reset a local database to deterministic synthetic fixtures."""

import argparse
import sys
from pathlib import Path

from .db import DEFAULT_DB_PATH, initialize_schema, open_database, write_transaction


def reset_database(path: Path | str = DEFAULT_DB_PATH) -> None:
    """Replace existing funding records with the two baseline nonprofits."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open_database(path) as connection:
        initialize_schema(connection)
        with write_transaction(connection):
            connection.execute("DELETE FROM request")
            connection.execute("DELETE FROM staff")
            connection.execute("DELETE FROM participant")
            connection.execute("DELETE FROM fund")
            connection.execute("DELETE FROM nonprofit")

            connection.executemany(
                "INSERT INTO nonprofit (id, name) VALUES (?, ?)",
                [
                    ("community-bridge", "Community Bridge"),
                    ("harbor-aid", "Harbor Aid"),
                ],
            )
            connection.executemany(
                "INSERT INTO staff (id, nonprofit_id, name, role) VALUES (?, ?, ?, ?)",
                [
                    ("bridge-case", "community-bridge", "Jordan Ellis", "case_worker"),
                    ("bridge-manager", "community-bridge", "Sam Rivera", "program_manager"),
                    ("bridge-finance", "community-bridge", "Riley Chen", "finance_staff"),
                    ("harbor-case", "harbor-aid", "Alex Morgan", "case_worker"),
                    ("harbor-manager", "harbor-aid", "Taylor Brooks", "program_manager"),
                    ("harbor-finance", "harbor-aid", "Avery Patel", "finance_staff"),
                ],
            )
            connection.executemany(
                "INSERT INTO participant (id, nonprofit_id, name) VALUES (?, ?, ?)",
                [
                    ("bridge-maya", "community-bridge", "Maya James"),
                    ("bridge-noah", "community-bridge", "Noah Reed"),
                    ("harbor-lee", "harbor-aid", "Lee Sutton"),
                    ("harbor-inez", "harbor-aid", "Inez Flores"),
                ],
            )
            connection.executemany(
                "INSERT INTO fund (id, nonprofit_id, name, description, allocation_cents)"
                " VALUES (?, ?, ?, ?, ?)",
                [
                    ("bridge-housing", "community-bridge", "Housing Relief", "Rent and housing assistance", 1_000_000),
                    ("bridge-transport", "community-bridge", "Transportation", "Transportation assistance", 300_000),
                    ("harbor-utilities", "harbor-aid", "Utility Relief", "Emergency utility assistance", 500_000),
                ],
            )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Replace existing funding records with synthetic fixtures."
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="SQLite file to reset")
    args = parser.parse_args()
    reset_database(args.db)
    print(f"Reset {args.db} with two synthetic nonprofits.", file=sys.stderr)


if __name__ == "__main__":
    main()

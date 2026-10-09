from __future__ import annotations

import argparse
import sys
from pathlib import Path

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from costflow.db import open_db
from costflow.paths import db_path
from costflow.services.cloud_migration_readiness import (
    build_cloud_migration_readiness,
    write_cloud_migration_readiness_report,
)

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate a cloud-migration readiness report from the local SQLite cache.",
    )
    parser.add_argument("--db", dest="db_file", default="", help="Explicit SQLite database path.")
    parser.add_argument(
        "--root",
        default="",
        help="Project root used to resolve the default data/diagnostics locations.",
    )
    parser.add_argument(
        "--timestamp",
        default="",
        help="Override the UTC timestamp suffix used in output filenames.",
    )
    args = parser.parse_args()

    database_file = args.db_file or db_path(args.root or None)
    database = open_db(database_file)
    try:
        report = build_cloud_migration_readiness(
            database,
            database_path=database_file,
        )
    finally:
        database.close()

    json_path, markdown_path = write_cloud_migration_readiness_report(
        report,
        root=args.root or None,
        timestamp=args.timestamp or None,
    )
    print(json_path)
    print(markdown_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

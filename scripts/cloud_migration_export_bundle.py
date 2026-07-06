from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from costflow.db import open_db  # noqa: E402
from costflow.paths import db_path  # noqa: E402
from costflow.services.cloud_migration_export import (  # noqa: E402
    BUNDLE_KINDS,
    write_cloud_migration_export_bundle,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Export a read-only SQLite data bundle for full-cloud migration.",
    )
    parser.add_argument("--db", dest="db_file", default="", help="Explicit SQLite database path.")
    parser.add_argument(
        "--root",
        default="",
        help="Project root used to resolve the default data/diagnostics locations.",
    )
    parser.add_argument(
        "--output-dir",
        default="",
        help="Explicit output directory for the bundle.",
    )
    parser.add_argument(
        "--timestamp",
        default="",
        help="Override the UTC timestamp suffix used in output folder names.",
    )
    parser.add_argument(
        "--bundle-kind",
        default="inventory",
        choices=sorted(BUNDLE_KINDS),
        help="Whether this bundle is the main-machine inventory bundle or a comparison bundle.",
    )
    parser.add_argument(
        "--machine-label",
        default="",
        help="Human-readable machine label recorded in the manifest for cutover comparison.",
    )
    parser.add_argument(
        "--include-empty",
        action="store_true",
        help="Also create JSONL files for exportable tables with zero rows.",
    )
    args = parser.parse_args()

    database_file = args.db_file or db_path(args.root or None)
    database = open_db(database_file)
    try:
        bundle = write_cloud_migration_export_bundle(
            database,
            database_path=database_file,
            root=args.root or None,
            output_dir=args.output_dir or None,
            timestamp=args.timestamp or None,
            bundle_kind=args.bundle_kind,
            machine_label=args.machine_label,
            include_empty=args.include_empty,
        )
    finally:
        database.close()

    print(bundle.directory)
    print(bundle.manifest_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from costflow.services.cloud_migration_compare import (  # noqa: E402
    compare_cloud_migration_bundles,
    write_cloud_migration_bundle_comparison_report,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compare a main-machine cloud migration bundle against a comparison bundle.",
    )
    parser.add_argument(
        "--authority-manifest",
        required=True,
        help="Manifest path for the main authority/inventory bundle.",
    )
    parser.add_argument(
        "--comparison-manifest",
        required=True,
        help="Manifest path for the comparison bundle.",
    )
    parser.add_argument(
        "--root",
        default="",
        help="Project root used to resolve the default data/diagnostics locations.",
    )
    parser.add_argument(
        "--output-dir",
        default="",
        help="Explicit output directory for the comparison report.",
    )
    parser.add_argument(
        "--timestamp",
        default="",
        help="Override the UTC timestamp suffix used in output filenames.",
    )
    args = parser.parse_args()

    report = compare_cloud_migration_bundles(
        args.authority_manifest,
        args.comparison_manifest,
    )
    json_path, markdown_path = write_cloud_migration_bundle_comparison_report(
        report,
        root=args.root or None,
        output_dir=args.output_dir or None,
        timestamp=args.timestamp or None,
    )
    print(json_path)
    print(markdown_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

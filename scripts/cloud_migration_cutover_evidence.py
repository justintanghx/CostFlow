from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from costflow.services.cloud_migration_cutover_evidence import (  # noqa: E402
    build_cloud_migration_cutover_evidence,
    write_cloud_migration_cutover_evidence_report,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compose a cutover-evidence report from readiness and migration bundle artifacts.",
    )
    parser.add_argument(
        "--readiness-json",
        required=True,
        help="Path to the cloud_migration_readiness_*.json artifact.",
    )
    parser.add_argument(
        "--authority-manifest",
        required=True,
        help="Manifest path for the main authority/inventory bundle.",
    )
    parser.add_argument(
        "--comparison-manifest",
        action="append",
        default=[],
        help="Manifest path for one comparison bundle. Repeat for additional machines.",
    )
    parser.add_argument(
        "--root",
        default="",
        help="Project root used to resolve the default data/diagnostics locations.",
    )
    parser.add_argument(
        "--output-dir",
        default="",
        help="Explicit output directory for the cutover-evidence report.",
    )
    parser.add_argument(
        "--timestamp",
        default="",
        help="Override the UTC timestamp suffix used in output filenames.",
    )
    args = parser.parse_args()

    report = build_cloud_migration_cutover_evidence(
        args.readiness_json,
        args.authority_manifest,
        comparison_manifest_paths=tuple(str(item) for item in args.comparison_manifest),
    )
    json_path, markdown_path = write_cloud_migration_cutover_evidence_report(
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

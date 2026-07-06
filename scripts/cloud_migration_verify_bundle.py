from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from costflow.services.cloud_migration_bundle_verify import (  # noqa: E402
    verify_cloud_migration_bundle,
    write_cloud_migration_bundle_verification_report,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify that a cloud-migration export bundle manifest matches its table files.",
    )
    parser.add_argument(
        "--manifest",
        required=True,
        help="Manifest path for the bundle to verify.",
    )
    parser.add_argument(
        "--root",
        default="",
        help="Project root used to resolve the default data/diagnostics locations.",
    )
    parser.add_argument(
        "--output-dir",
        default="",
        help="Explicit output directory for the verification report.",
    )
    parser.add_argument(
        "--timestamp",
        default="",
        help="Override the UTC timestamp suffix used in output filenames.",
    )
    args = parser.parse_args()

    report = verify_cloud_migration_bundle(args.manifest)
    json_path, markdown_path = write_cloud_migration_bundle_verification_report(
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

"""Build a final full-cloud cutover packet from repo artifacts and operator refs."""

from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from costflow.services.cloud_migration_cutover_packet import (  # noqa: E402
    build_cloud_migration_cutover_packet,
    write_cloud_migration_cutover_packet_report,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Create a final cutover packet from migration artifacts plus operator evidence.",
    )
    parser.add_argument("--readiness-json", required=True, help="Path to a readiness JSON report.")
    parser.add_argument(
        "--authority-manifest",
        required=True,
        help="Manifest path for the authority inventory bundle.",
    )
    parser.add_argument(
        "--comparison-manifest",
        action="append",
        default=[],
        help="Manifest path for one comparison bundle. Repeat for additional machines.",
    )
    parser.add_argument(
        "--main-local-db-backup-path",
        default="",
        help="Operator-recorded local DB backup path for the authority machine.",
    )
    parser.add_argument(
        "--server-postgres-backup-ref",
        default="",
        help="Operator-recorded server/Postgres backup reference.",
    )
    parser.add_argument(
        "--released-client-version",
        default="",
        help="Released desktop client version for this cutover attempt.",
    )
    parser.add_argument(
        "--released-client-package-ref",
        default="",
        help="Release package reference for the new desktop client.",
    )
    parser.add_argument(
        "--readonly-fallback-client-ref",
        default="",
        help="Reference for the read-only fallback desktop client package.",
    )
    parser.add_argument("--root", default=ROOT, help="Project root used for default diagnostics output.")
    parser.add_argument("--output-dir", default="", help="Optional directory for JSON/Markdown output.")
    parser.add_argument("--timestamp", default="", help="Optional fixed UTC timestamp suffix.")
    args = parser.parse_args()

    report = build_cloud_migration_cutover_packet(
        args.readiness_json,
        args.authority_manifest,
        comparison_manifest_paths=tuple(args.comparison_manifest),
        main_local_db_backup_path=args.main_local_db_backup_path,
        server_postgres_backup_ref=args.server_postgres_backup_ref,
        released_client_version=args.released_client_version,
        released_client_package_ref=args.released_client_package_ref,
        readonly_fallback_client_ref=args.readonly_fallback_client_ref,
    )
    json_path, markdown_path = write_cloud_migration_cutover_packet_report(
        report,
        root=args.root,
        output_dir=args.output_dir or None,
        timestamp=args.timestamp or None,
    )
    print(json_path)
    print(markdown_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

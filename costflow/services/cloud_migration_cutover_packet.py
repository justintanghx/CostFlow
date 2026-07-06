"""Build a final full-cloud cutover packet from repo artifacts plus operator evidence."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from ..paths import diagnostics_dir
from .cloud_migration_cutover_evidence import (
    CutoverComparisonSummary,
    build_cloud_migration_cutover_evidence,
)


@dataclass(frozen=True)
class CloudMigrationCutoverPacket:
    generated_at: str
    readiness_report_path: str
    authority_manifest_path: str
    comparison_manifest_paths: tuple[str, ...]
    authority_machine_label: str
    authority_bundle_ok: bool
    cutover_ready: bool
    rollback_ready: bool
    release_ready: bool
    packet_ready: bool
    requires_manual_review: bool
    main_local_db_backup_path: str
    server_postgres_backup_ref: str
    released_client_version: str
    released_client_package_ref: str
    readonly_fallback_client_ref: str
    operator_gaps: tuple[str, ...]
    blocking_reasons: tuple[str, ...]
    manual_review_items: tuple[str, ...]
    comparisons: tuple[CutoverComparisonSummary, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "readiness_report_path": self.readiness_report_path,
            "authority_manifest_path": self.authority_manifest_path,
            "comparison_manifest_paths": list(self.comparison_manifest_paths),
            "authority_machine_label": self.authority_machine_label,
            "authority_bundle_ok": self.authority_bundle_ok,
            "cutover_ready": self.cutover_ready,
            "rollback_ready": self.rollback_ready,
            "release_ready": self.release_ready,
            "packet_ready": self.packet_ready,
            "requires_manual_review": self.requires_manual_review,
            "main_local_db_backup_path": self.main_local_db_backup_path,
            "server_postgres_backup_ref": self.server_postgres_backup_ref,
            "released_client_version": self.released_client_version,
            "released_client_package_ref": self.released_client_package_ref,
            "readonly_fallback_client_ref": self.readonly_fallback_client_ref,
            "operator_gaps": list(self.operator_gaps),
            "blocking_reasons": list(self.blocking_reasons),
            "manual_review_items": list(self.manual_review_items),
            "comparisons": [asdict(item) for item in self.comparisons],
        }


def build_cloud_migration_cutover_packet(
    readiness_report_path: str,
    authority_manifest_path: str,
    *,
    comparison_manifest_paths: tuple[str, ...] = (),
    main_local_db_backup_path: str = "",
    server_postgres_backup_ref: str = "",
    released_client_version: str = "",
    released_client_package_ref: str = "",
    readonly_fallback_client_ref: str = "",
) -> CloudMigrationCutoverPacket:
    evidence = build_cloud_migration_cutover_evidence(
        readiness_report_path,
        authority_manifest_path,
        comparison_manifest_paths=comparison_manifest_paths,
    )

    main_local_db_backup_path = str(main_local_db_backup_path or "").strip()
    server_postgres_backup_ref = str(server_postgres_backup_ref or "").strip()
    released_client_version = str(released_client_version or "").strip()
    released_client_package_ref = str(released_client_package_ref or "").strip()
    readonly_fallback_client_ref = str(readonly_fallback_client_ref or "").strip()

    operator_gaps: list[str] = []
    if not main_local_db_backup_path:
        operator_gaps.append("main_local_db_backup_path is missing")
    if not server_postgres_backup_ref:
        operator_gaps.append("server_postgres_backup_ref is missing")
    if not released_client_version:
        operator_gaps.append("released_client_version is missing")
    if not released_client_package_ref:
        operator_gaps.append("released_client_package_ref is missing")
    if not readonly_fallback_client_ref:
        operator_gaps.append("readonly_fallback_client_ref is missing")

    rollback_ready = bool(main_local_db_backup_path and server_postgres_backup_ref)
    release_ready = bool(
        released_client_version and released_client_package_ref and readonly_fallback_client_ref
    )
    blocking_reasons = list(evidence.blocking_reasons)
    for item in operator_gaps:
        blocking_reasons.append("operator evidence missing: " + item)

    return CloudMigrationCutoverPacket(
        generated_at=datetime.now(UTC).isoformat(),
        readiness_report_path=evidence.readiness_report_path,
        authority_manifest_path=evidence.authority_manifest_path,
        comparison_manifest_paths=tuple(
            item.comparison_manifest_path for item in evidence.comparisons
        ),
        authority_machine_label=evidence.authority_machine_label,
        authority_bundle_ok=evidence.authority_bundle_ok,
        cutover_ready=evidence.cutover_ready,
        rollback_ready=rollback_ready,
        release_ready=release_ready,
        packet_ready=evidence.cutover_ready and not operator_gaps,
        requires_manual_review=evidence.requires_manual_review,
        main_local_db_backup_path=main_local_db_backup_path,
        server_postgres_backup_ref=server_postgres_backup_ref,
        released_client_version=released_client_version,
        released_client_package_ref=released_client_package_ref,
        readonly_fallback_client_ref=readonly_fallback_client_ref,
        operator_gaps=tuple(operator_gaps),
        blocking_reasons=tuple(blocking_reasons),
        manual_review_items=evidence.manual_review_items,
        comparisons=evidence.comparisons,
    )


def render_cloud_migration_cutover_packet_markdown(
    report: CloudMigrationCutoverPacket,
) -> str:
    lines = [
        "# Cloud Migration Cutover Packet",
        "",
        f"- Generated at: `{report.generated_at}`",
        f"- Readiness report: `{report.readiness_report_path}`",
        f"- Authority manifest: `{report.authority_manifest_path}`",
        f"- Authority machine: `{report.authority_machine_label or '-'}`",
        f"- Authority bundle verification: `{'ok' if report.authority_bundle_ok else 'failed'}`",
        f"- Cutover verdict ready: `{'yes' if report.cutover_ready else 'no'}`",
        f"- Rollback evidence ready: `{'yes' if report.rollback_ready else 'no'}`",
        f"- Release evidence ready: `{'yes' if report.release_ready else 'no'}`",
        f"- Packet ready: `{'yes' if report.packet_ready else 'no'}`",
        f"- Manual review required: `{'yes' if report.requires_manual_review else 'no'}`",
        f"- Comparison bundles reviewed: `{len(report.comparisons)}`",
    ]
    if report.blocking_reasons:
        lines.extend(["", "## Blocking Reasons", ""])
        for item in report.blocking_reasons:
            lines.append(f"- {item}")
    if report.operator_gaps:
        lines.extend(["", "## Operator Gaps", ""])
        for item in report.operator_gaps:
            lines.append(f"- {item}")
    if report.manual_review_items:
        lines.extend(["", "## Manual Review Items", ""])
        for item in report.manual_review_items:
            lines.append(f"- {item}")
    lines.extend(
        [
            "",
            "## Rollback Evidence",
            "",
            f"- Main local DB backup: `{report.main_local_db_backup_path or '-'}`",
            f"- Server/Postgres backup ref: `{report.server_postgres_backup_ref or '-'}`",
        ]
    )
    lines.extend(
        [
            "",
            "## Release Evidence",
            "",
            f"- Released client version: `{report.released_client_version or '-'}`",
            f"- Released client package ref: `{report.released_client_package_ref or '-'}`",
            f"- Read-only fallback client ref: `{report.readonly_fallback_client_ref or '-'}`",
        ]
    )
    if report.comparisons:
        lines.extend(
            [
                "",
                "## Comparison Bundles",
                "",
                "| Machine | Bundle kind | Bundle verify | Differing tables | Identical tables |",
                "| --- | --- | --- | ---: | ---: |",
            ]
        )
        for item in report.comparisons:
            lines.append(
                "| "
                + " | ".join(
                    [
                        f"`{item.comparison_machine_label or os.path.basename(item.comparison_manifest_path)}`",
                        f"`{item.comparison_bundle_kind or '-'}`",
                        "`ok`" if item.bundle_ok else "`failed`",
                        str(item.differing_table_count),
                        str(item.identical_table_count),
                    ]
                )
                + " |"
            )
    return "\n".join(lines) + "\n"


def write_cloud_migration_cutover_packet_report(
    report: CloudMigrationCutoverPacket,
    *,
    root: str | None = None,
    output_dir: str | None = None,
    timestamp: str | None = None,
) -> tuple[str, str]:
    stamp = timestamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    base_dir = output_dir or diagnostics_dir(root)
    os.makedirs(base_dir, exist_ok=True)
    json_path = os.path.join(base_dir, f"cloud_migration_cutover_packet_{stamp}.json")
    markdown_path = os.path.join(base_dir, f"cloud_migration_cutover_packet_{stamp}.md")
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(report.to_dict(), handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    with open(markdown_path, "w", encoding="utf-8") as handle:
        handle.write(render_cloud_migration_cutover_packet_markdown(report))
    return json_path, markdown_path

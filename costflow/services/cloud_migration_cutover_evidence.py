"""Compose full-cloud cutover evidence from readiness and bundle artifacts."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from ..paths import diagnostics_dir
from .cloud_migration_bundle_verify import verify_cloud_migration_bundle
from .cloud_migration_compare import compare_cloud_migration_bundles


@dataclass(frozen=True)
class CutoverComparisonSummary:
    comparison_manifest_path: str
    comparison_bundle_kind: str
    comparison_machine_label: str
    bundle_ok: bool
    bundle_issues: tuple[str, ...]
    differing_table_count: int
    identical_table_count: int
    differing_tables: tuple[str, ...]


@dataclass(frozen=True)
class CloudMigrationCutoverEvidence:
    generated_at: str
    readiness_report_path: str
    authority_manifest_path: str
    authority_bundle_kind: str
    authority_machine_label: str
    authority_bundle_ok: bool
    authority_bundle_issues: tuple[str, ...]
    cutover_ready: bool
    requires_manual_review: bool
    critical_blockers: tuple[str, ...]
    high_blockers: tuple[str, ...]
    pending_sync_tables: tuple[str, ...]
    conflict_tables: tuple[str, ...]
    blocking_reasons: tuple[str, ...]
    manual_review_items: tuple[str, ...]
    comparisons: tuple[CutoverComparisonSummary, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "readiness_report_path": self.readiness_report_path,
            "authority_manifest_path": self.authority_manifest_path,
            "authority_bundle_kind": self.authority_bundle_kind,
            "authority_machine_label": self.authority_machine_label,
            "authority_bundle_ok": self.authority_bundle_ok,
            "authority_bundle_issues": list(self.authority_bundle_issues),
            "cutover_ready": self.cutover_ready,
            "requires_manual_review": self.requires_manual_review,
            "critical_blockers": list(self.critical_blockers),
            "high_blockers": list(self.high_blockers),
            "pending_sync_tables": list(self.pending_sync_tables),
            "conflict_tables": list(self.conflict_tables),
            "blocking_reasons": list(self.blocking_reasons),
            "manual_review_items": list(self.manual_review_items),
            "comparisons": [asdict(item) for item in self.comparisons],
        }


def build_cloud_migration_cutover_evidence(
    readiness_report_path: str,
    authority_manifest_path: str,
    *,
    comparison_manifest_paths: tuple[str, ...] = (),
) -> CloudMigrationCutoverEvidence:
    readiness_payload = _load_json_object(readiness_report_path)
    readiness_summary = readiness_payload.get("summary")
    if not isinstance(readiness_summary, dict):
        raise ValueError("readiness report is missing the summary object")
    authority_manifest = _load_json_object(authority_manifest_path)
    authority_verification = verify_cloud_migration_bundle(authority_manifest_path)

    blocker_tables = readiness_summary.get("blocker_tables")
    if not isinstance(blocker_tables, dict):
        blocker_tables = {}
    critical_blockers = tuple(_string_list(readiness_summary.get("critical_tables")))
    high_blockers = tuple(
        item for item in _string_list(blocker_tables.get("high")) if item not in critical_blockers
    )
    pending_sync_tables = tuple(_string_list(readiness_summary.get("pending_sync_tables")))
    conflict_tables = tuple(_string_list(readiness_summary.get("conflict_tables")))

    blocking_reasons: list[str] = []
    manual_review_items: list[str] = []

    authority_bundle_kind = str(authority_manifest.get("bundle_kind") or "").strip()
    authority_machine_label = str(authority_manifest.get("machine_label") or "").strip()
    if authority_bundle_kind != "inventory":
        blocking_reasons.append(
            f"authority manifest bundle_kind must be inventory, got {authority_bundle_kind or '-'}"
        )
    if not authority_verification.ok:
        blocking_reasons.append("authority bundle verification failed")
    if critical_blockers:
        blocking_reasons.append(
            "critical readiness blockers remain: " + ", ".join(critical_blockers)
        )
    if high_blockers:
        blocking_reasons.append("high readiness blockers remain: " + ", ".join(high_blockers))
    if pending_sync_tables:
        blocking_reasons.append("pending sync remains in: " + ", ".join(pending_sync_tables))
    if conflict_tables:
        blocking_reasons.append(
            "unresolved conflicts remain in: " + ", ".join(conflict_tables)
        )
    if not authority_machine_label:
        manual_review_items.append("authority inventory bundle is missing machine_label")

    comparisons: list[CutoverComparisonSummary] = []
    for path in comparison_manifest_paths:
        report = compare_cloud_migration_bundles(authority_manifest_path, path)
        bundle_verification = verify_cloud_migration_bundle(path)
        differing_tables = tuple(
            item.table_name for item in report.table_diffs if item.status != "same"
        )
        comparisons.append(
            CutoverComparisonSummary(
                comparison_manifest_path=os.path.abspath(path),
                comparison_bundle_kind=report.comparison_bundle_kind,
                comparison_machine_label=report.comparison_machine_label,
                bundle_ok=bundle_verification.ok,
                bundle_issues=bundle_verification.issues,
                differing_table_count=report.differing_table_count,
                identical_table_count=report.identical_table_count,
                differing_tables=differing_tables,
            )
        )
        if report.comparison_bundle_kind != "comparison":
            manual_review_items.append(
                f"comparison manifest {os.path.abspath(path)} has bundle_kind {report.comparison_bundle_kind or '-'}"
            )
        if not report.comparison_machine_label:
            manual_review_items.append(
                f"comparison manifest {os.path.abspath(path)} is missing machine_label"
            )
        if not bundle_verification.ok:
            manual_review_items.append(
                f"comparison manifest {os.path.abspath(path)} failed bundle verification"
            )
        if report.differing_table_count > 0:
            label = report.comparison_machine_label or os.path.basename(path)
            manual_review_items.append(
                f"comparison bundle {label} differs from authority on {report.differing_table_count} tables"
            )

    manual_review_items = _dedupe(manual_review_items)
    cutover_ready = not blocking_reasons and not manual_review_items
    return CloudMigrationCutoverEvidence(
        generated_at=datetime.now(UTC).isoformat(),
        readiness_report_path=os.path.abspath(readiness_report_path),
        authority_manifest_path=os.path.abspath(authority_manifest_path),
        authority_bundle_kind=authority_bundle_kind,
        authority_machine_label=authority_machine_label,
        authority_bundle_ok=authority_verification.ok,
        authority_bundle_issues=authority_verification.issues,
        cutover_ready=cutover_ready,
        requires_manual_review=bool(manual_review_items),
        critical_blockers=critical_blockers,
        high_blockers=high_blockers,
        pending_sync_tables=pending_sync_tables,
        conflict_tables=conflict_tables,
        blocking_reasons=tuple(blocking_reasons),
        manual_review_items=tuple(manual_review_items),
        comparisons=tuple(comparisons),
    )


def render_cloud_migration_cutover_evidence_markdown(
    report: CloudMigrationCutoverEvidence,
) -> str:
    lines = [
        "# Cloud Migration Cutover Evidence",
        "",
        f"- Generated at: `{report.generated_at}`",
        f"- Readiness report: `{report.readiness_report_path}`",
        f"- Authority manifest: `{report.authority_manifest_path}`",
        f"- Authority bundle kind: `{report.authority_bundle_kind or '-'}`",
        f"- Authority machine: `{report.authority_machine_label or '-'}`",
        f"- Authority bundle verification: `{'ok' if report.authority_bundle_ok else 'failed'}`",
        f"- Cutover ready: `{'yes' if report.cutover_ready else 'no'}`",
        f"- Manual review required: `{'yes' if report.requires_manual_review else 'no'}`",
        f"- Comparison bundles reviewed: `{len(report.comparisons)}`",
    ]
    if report.authority_bundle_issues:
        lines.extend(["", "## Authority Bundle Issues", ""])
        for item in report.authority_bundle_issues:
            lines.append(f"- {item}")
    if report.blocking_reasons:
        lines.extend(["", "## Blocking Reasons", ""])
        for item in report.blocking_reasons:
            lines.append(f"- {item}")
    if report.manual_review_items:
        lines.extend(["", "## Manual Review Items", ""])
        for item in report.manual_review_items:
            lines.append(f"- {item}")
    if report.critical_blockers:
        lines.extend(["", "## Critical Blockers", ""])
        for table_name in report.critical_blockers:
            lines.append(f"- `{table_name}`")
    if report.high_blockers:
        lines.extend(["", "## High Blockers", ""])
        for table_name in report.high_blockers:
            lines.append(f"- `{table_name}`")
    if report.pending_sync_tables:
        lines.extend(["", "## Tables With Pending Sync", ""])
        for table_name in report.pending_sync_tables:
            lines.append(f"- `{table_name}`")
    if report.conflict_tables:
        lines.extend(["", "## Tables With Unresolved Conflicts", ""])
        for table_name in report.conflict_tables:
            lines.append(f"- `{table_name}`")
    if report.comparisons:
        lines.extend(
            [
                "",
                "## Comparison Bundles",
                "",
                "| Machine | Bundle kind | Differing tables | Identical tables |",
                "| --- | --- | ---: | ---: |",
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
        lines[lines.index("| Machine | Bundle kind | Differing tables | Identical tables |")] = (
            "| Machine | Bundle kind | Bundle verify | Differing tables | Identical tables |"
        )
        lines[lines.index("| --- | --- | ---: | ---: |")] = "| --- | --- | --- | ---: | ---: |"
        differing = [item for item in report.comparisons if item.differing_tables]
        if differing:
            lines.extend(["", "## Comparison Differences", ""])
            for item in differing:
                label = item.comparison_machine_label or os.path.basename(item.comparison_manifest_path)
                lines.append(f"- `{label}`: {', '.join(f'`{name}`' for name in item.differing_tables)}")
        broken = [item for item in report.comparisons if not item.bundle_ok]
        if broken:
            lines.extend(["", "## Comparison Bundle Issues", ""])
            for item in broken:
                label = item.comparison_machine_label or os.path.basename(item.comparison_manifest_path)
                for issue in item.bundle_issues:
                    lines.append(f"- `{label}`: {issue}")
    return "\n".join(lines) + "\n"


def write_cloud_migration_cutover_evidence_report(
    report: CloudMigrationCutoverEvidence,
    *,
    root: str | None = None,
    output_dir: str | None = None,
    timestamp: str | None = None,
) -> tuple[str, str]:
    stamp = timestamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    base_dir = output_dir or diagnostics_dir(root)
    os.makedirs(base_dir, exist_ok=True)
    json_path = os.path.join(base_dir, f"cloud_migration_cutover_evidence_{stamp}.json")
    markdown_path = os.path.join(base_dir, f"cloud_migration_cutover_evidence_{stamp}.md")
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(report.to_dict(), handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    with open(markdown_path, "w", encoding="utf-8") as handle:
        handle.write(render_cloud_migration_cutover_evidence_markdown(report))
    return json_path, markdown_path


def _load_json_object(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError(f"expected JSON object at {path}")
    return payload


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text:
            result.append(text)
    return result


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result

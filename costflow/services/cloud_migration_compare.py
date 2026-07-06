"""Compare full-cloud migration export bundles for cutover review."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from ..paths import diagnostics_dir


@dataclass(frozen=True)
class BundleTableSummary:
    table_name: str
    classification: str
    cloud_target: str
    row_count: int
    file_name: str
    sha256: str


@dataclass(frozen=True)
class BundleTableDiff:
    table_name: str
    status: str
    authority_row_count: int
    comparison_row_count: int
    authority_sha256: str
    comparison_sha256: str
    authority_cloud_target: str
    comparison_cloud_target: str
    notes: str = ""


@dataclass(frozen=True)
class CloudMigrationBundleComparison:
    generated_at: str
    authority_manifest_path: str
    comparison_manifest_path: str
    authority_bundle_kind: str
    comparison_bundle_kind: str
    authority_machine_label: str
    comparison_machine_label: str
    differing_table_count: int
    identical_table_count: int
    table_diffs: tuple[BundleTableDiff, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "authority_manifest_path": self.authority_manifest_path,
            "comparison_manifest_path": self.comparison_manifest_path,
            "authority_bundle_kind": self.authority_bundle_kind,
            "comparison_bundle_kind": self.comparison_bundle_kind,
            "authority_machine_label": self.authority_machine_label,
            "comparison_machine_label": self.comparison_machine_label,
            "differing_table_count": self.differing_table_count,
            "identical_table_count": self.identical_table_count,
            "table_diffs": [asdict(item) for item in self.table_diffs],
        }


def compare_cloud_migration_bundles(
    authority_manifest_path: str,
    comparison_manifest_path: str,
) -> CloudMigrationBundleComparison:
    authority_manifest = _load_manifest(authority_manifest_path)
    comparison_manifest = _load_manifest(comparison_manifest_path)
    authority_tables = _tables_by_name(authority_manifest)
    comparison_tables = _tables_by_name(comparison_manifest)
    table_names = sorted(set(authority_tables) | set(comparison_tables))

    diffs: list[BundleTableDiff] = []
    identical_count = 0
    for table_name in table_names:
        authority = authority_tables.get(table_name)
        comparison = comparison_tables.get(table_name)
        if authority is None:
            diffs.append(
                BundleTableDiff(
                    table_name=table_name,
                    status="missing_in_authority",
                    authority_row_count=0,
                    comparison_row_count=comparison.row_count if comparison else 0,
                    authority_sha256="",
                    comparison_sha256=comparison.sha256 if comparison else "",
                    authority_cloud_target="",
                    comparison_cloud_target=comparison.cloud_target if comparison else "",
                    notes="table exists only in comparison bundle",
                )
            )
            continue
        if comparison is None:
            diffs.append(
                BundleTableDiff(
                    table_name=table_name,
                    status="missing_in_comparison",
                    authority_row_count=authority.row_count,
                    comparison_row_count=0,
                    authority_sha256=authority.sha256,
                    comparison_sha256="",
                    authority_cloud_target=authority.cloud_target,
                    comparison_cloud_target="",
                    notes="table exists only in authority bundle",
                )
            )
            continue
        status = "same"
        notes: list[str] = []
        if authority.row_count != comparison.row_count:
            status = "different"
            notes.append("row_count differs")
        if authority.sha256 != comparison.sha256:
            status = "different"
            notes.append("content differs")
        if authority.cloud_target != comparison.cloud_target:
            status = "different"
            notes.append("cloud_target differs")
        if status == "same":
            identical_count += 1
        diffs.append(
            BundleTableDiff(
                table_name=table_name,
                status=status,
                authority_row_count=authority.row_count,
                comparison_row_count=comparison.row_count,
                authority_sha256=authority.sha256,
                comparison_sha256=comparison.sha256,
                authority_cloud_target=authority.cloud_target,
                comparison_cloud_target=comparison.cloud_target,
                notes="; ".join(notes),
            )
        )

    return CloudMigrationBundleComparison(
        generated_at=datetime.now(UTC).isoformat(),
        authority_manifest_path=os.path.abspath(authority_manifest_path),
        comparison_manifest_path=os.path.abspath(comparison_manifest_path),
        authority_bundle_kind=str(authority_manifest.get("bundle_kind") or ""),
        comparison_bundle_kind=str(comparison_manifest.get("bundle_kind") or ""),
        authority_machine_label=str(authority_manifest.get("machine_label") or ""),
        comparison_machine_label=str(comparison_manifest.get("machine_label") or ""),
        differing_table_count=sum(1 for item in diffs if item.status != "same"),
        identical_table_count=identical_count,
        table_diffs=tuple(diffs),
    )


def render_cloud_migration_bundle_comparison_markdown(
    report: CloudMigrationBundleComparison,
) -> str:
    lines = [
        "# Cloud Migration Bundle Comparison",
        "",
        f"- Generated at: `{report.generated_at}`",
        f"- Authority manifest: `{report.authority_manifest_path}`",
        f"- Comparison manifest: `{report.comparison_manifest_path}`",
        f"- Authority bundle kind: `{report.authority_bundle_kind or '-'}`",
        f"- Comparison bundle kind: `{report.comparison_bundle_kind or '-'}`",
        f"- Authority machine: `{report.authority_machine_label or '-'}`",
        f"- Comparison machine: `{report.comparison_machine_label or '-'}`",
        f"- Differing tables: `{report.differing_table_count}`",
        f"- Identical tables: `{report.identical_table_count}`",
        "",
        "## Table Diff",
        "",
        "| Table | Status | Authority rows | Comparison rows | Notes |",
        "| --- | --- | ---: | ---: | --- |",
    ]
    for item in report.table_diffs:
        lines.append(
            "| "
            + " | ".join(
                [
                    f"`{item.table_name}`",
                    f"`{item.status}`",
                    str(item.authority_row_count),
                    str(item.comparison_row_count),
                    item.notes or "-",
                ]
            )
            + " |"
        )
    differing = [item for item in report.table_diffs if item.status != "same"]
    if differing:
        lines.extend(["", "## Differing Tables", ""])
        for item in differing:
            lines.append(f"- `{item.table_name}`: {item.notes or item.status}")
    return "\n".join(lines) + "\n"


def write_cloud_migration_bundle_comparison_report(
    report: CloudMigrationBundleComparison,
    *,
    root: str | None = None,
    output_dir: str | None = None,
    timestamp: str | None = None,
) -> tuple[str, str]:
    stamp = timestamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    base_dir = output_dir or diagnostics_dir(root)
    os.makedirs(base_dir, exist_ok=True)
    json_path = os.path.join(base_dir, f"cloud_migration_bundle_compare_{stamp}.json")
    markdown_path = os.path.join(base_dir, f"cloud_migration_bundle_compare_{stamp}.md")
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(report.to_dict(), handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    with open(markdown_path, "w", encoding="utf-8") as handle:
        handle.write(render_cloud_migration_bundle_comparison_markdown(report))
    return json_path, markdown_path


def _load_manifest(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError(f"bundle manifest must be a JSON object: {path}")
    return payload


def _tables_by_name(payload: dict[str, Any]) -> dict[str, BundleTableSummary]:
    raw_tables = payload.get("tables")
    if not isinstance(raw_tables, list):
        raise ValueError("bundle manifest is missing the tables list")
    tables: dict[str, BundleTableSummary] = {}
    for row in raw_tables:
        if not isinstance(row, dict):
            continue
        table_name = str(row.get("table_name") or "").strip()
        if not table_name:
            continue
        tables[table_name] = BundleTableSummary(
            table_name=table_name,
            classification=str(row.get("classification") or ""),
            cloud_target=str(row.get("cloud_target") or ""),
            row_count=int(row.get("row_count") or 0),
            file_name=str(row.get("file_name") or ""),
            sha256=str(row.get("sha256") or ""),
        )
    return tables

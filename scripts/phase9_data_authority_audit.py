"""Audit Phase 9 migration tables for single-source-of-truth storage.

The cutover rule is intentionally simple: one business fact is stored once, and
workflow/report views must reuse that fact through API read models instead of
creating duplicate per-view tables.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PLAN_DIR = ROOT / ".planning" / "2026-07-07-cloud-deploy-cutover"

AUTHORITY_POLICIES: dict[str, dict[str, Any]] = {
    "flow_transactions": {
        "authority_kind": "source_fact",
        "storage_policy": "reuse_as_source_transactions",
        "read_models": ("cost_summary", "external_costs", "reports"),
        "note": "Raw workflow/source rows are reused as source_transactions; do not copy them per view.",
    },
    "split_rows": {
        "authority_kind": "split_fact",
        "storage_policy": "reuse_across_workflow_views",
        "read_models": ("cost_summary", "project_reports", "ai_cost_analysis"),
        "note": "Split rows are the shared payment/cost allocation fact table.",
    },
    "cell_state": {
        "authority_kind": "user_override_fact",
        "storage_policy": "import_once",
        "read_models": ("source_transactions", "cost_summary"),
        "note": "User-edited cell state is imported once and reused by projections.",
    },
    "cloud_project_master": {
        "authority_kind": "master_fact",
        "storage_policy": "import_once",
        "read_models": ("projects", "project_info", "cost_summary", "permissions"),
        "note": "Project master is the single project identity table; project_number is display-only.",
    },
    "cloud_vendor_master": {
        "authority_kind": "master_fact",
        "storage_policy": "import_once",
        "read_models": ("vendors", "cost_summary"),
        "note": "Vendor master is the single vendor identity table; vendor_number is display-only.",
    },
    "cloud_project_profile": {
        "authority_kind": "profile_fact",
        "storage_policy": "import_once",
        "read_models": ("project_info", "cost_summary"),
        "note": "Project info view is derived from this profile plus project master.",
    },
    "cloud_project_budget_versions": {
        "authority_kind": "budget_fact",
        "storage_policy": "import_once",
        "read_models": ("cost_summary", "budget_workbook"),
    },
    "cloud_project_budget_tabs": {
        "authority_kind": "budget_metadata",
        "storage_policy": "import_once",
        "read_models": ("budget_workbook",),
    },
    "cloud_contract_ledger": {
        "authority_kind": "contract_fact",
        "storage_policy": "import_once",
        "read_models": ("contract_views", "cost_summary"),
    },
    "cloud_contract_ledger_lines": {
        "authority_kind": "contract_line_fact",
        "storage_policy": "import_once",
        "read_models": ("contract_views", "cost_summary"),
    },
    "cloud_contract_row_overrides": {
        "authority_kind": "contract_override_fact",
        "storage_policy": "import_once",
        "read_models": ("contract_views",),
    },
    "cloud_cost_code_dict": {
        "authority_kind": "reference_fact",
        "storage_policy": "import_once",
        "read_models": ("cost_summary", "budget_workbook"),
    },
    "cloud_cost_code_overrides": {
        "authority_kind": "reference_override_fact",
        "storage_policy": "import_once",
        "read_models": ("cost_summary", "budget_workbook"),
    },
    "cloud_cost_snapshots": {
        "authority_kind": "snapshot_fact",
        "storage_policy": "import_once",
        "read_models": ("cost_summary",),
        "note": "Historical snapshot facts are separate from live view projections.",
    },
    "cloud_user_column_preferences": {
        "authority_kind": "user_preference",
        "storage_policy": "import_once",
        "read_models": ("project_info", "cost_summary"),
    },
    "cloud_permission_rules": {
        "authority_kind": "permission_fact",
        "storage_policy": "import_once",
        "read_models": ("permissions", "admin_permissions"),
    },
    "cloud_worker_master": {
        "authority_kind": "worker_reference",
        "storage_policy": "import_once",
        "read_models": ("admin_reference",),
    },
    "ai_cost_analysis": {
        "authority_kind": "analysis_history",
        "storage_policy": "import_once",
        "read_models": ("ai_history",),
    },
}

ARCHIVE_ONLY_TABLES = {
    "adjustment_log",
    "audit_log",
    "cloud_profiles",
    "cloud_user_roles",
    "conflict_log",
    "data_source_meta",
    "schema_meta",
    "sync_queue",
    "sync_runtime",
    "sync_state",
}

FORBIDDEN_DUPLICATE_FACT_TARGETS = {
    "cost_summary",
    "project_info",
    "project_view",
    "vendor_view",
    "workflow_view",
}


@dataclass(frozen=True)
class AuthorityTableAudit:
    source_table: str
    target_table: str
    row_count: int
    import_status: str
    authority_kind: str
    storage_policy: str
    read_models: tuple[str, ...]
    duplicates_business_fact: bool
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AuthorityAuditReport:
    generated_at: str
    manifest_path: str
    import_plan_path: str
    ready: bool
    total_manifest_rows: int
    imported_authoritative_rows: int
    archive_only_rows: int
    table_count: int
    blocking_issues: tuple[str, ...]
    tables: tuple[AuthorityTableAudit, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "manifest_path": self.manifest_path,
            "import_plan_path": self.import_plan_path,
            "ready": self.ready,
            "total_manifest_rows": self.total_manifest_rows,
            "imported_authoritative_rows": self.imported_authoritative_rows,
            "archive_only_rows": self.archive_only_rows,
            "table_count": self.table_count,
            "blocking_issues": list(self.blocking_issues),
            "tables": [table.to_dict() for table in self.tables],
        }


def _load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return payload


def _import_statuses(import_plan_path: Path | None) -> dict[str, tuple[str, str]]:
    if not import_plan_path:
        return {}
    payload = _load_json(import_plan_path)
    result: dict[str, tuple[str, str]] = {}
    for item in payload.get("tables") or ():
        if not isinstance(item, dict):
            continue
        source_table = str(item.get("source_table") or "").strip()
        if not source_table:
            continue
        result[source_table] = (
            str(item.get("status") or "").strip(),
            str(item.get("target_table") or "").strip(),
        )
    return result


def _target_for_manifest_entry(entry: dict[str, Any]) -> str:
    source_table = str(entry.get("table_name") or "").strip()
    cloud_target = str(entry.get("cloud_target") or "").strip()
    if source_table == "flow_transactions":
        return "source_transactions"
    if source_table == "split_rows":
        return "split_rows"
    return cloud_target


def _policy_for(source_table: str) -> dict[str, Any]:
    if source_table in ARCHIVE_ONLY_TABLES:
        return {
            "authority_kind": "runtime_or_evidence",
            "storage_policy": "archive_do_not_import",
            "read_models": (),
            "note": "Runtime/evidence table must be archived or referenced, not imported as a business fact.",
        }
    return AUTHORITY_POLICIES.get(
        source_table,
        {
            "authority_kind": "business_fact",
            "storage_policy": "import_once",
            "read_models": (),
            "note": "Default: import once only if it is an approved business fact table.",
        },
    )


def build_authority_audit(
    manifest_path: Path,
    *,
    import_plan_path: Path | None = None,
) -> AuthorityAuditReport:
    manifest = _load_json(manifest_path)
    statuses = _import_statuses(import_plan_path)
    tables: list[AuthorityTableAudit] = []
    blocking: list[str] = []
    imported_authoritative_rows = 0
    archive_only_rows = 0
    target_sources: dict[str, list[str]] = {}

    for entry in manifest.get("tables") or ():
        if not isinstance(entry, dict):
            blocking.append("manifest contains a non-object table entry")
            continue
        source_table = str(entry.get("table_name") or "").strip()
        row_count = int(entry.get("row_count") or 0)
        plan_status, plan_target = statuses.get(source_table, ("", ""))
        target_table = plan_target or _target_for_manifest_entry(entry)
        policy = _policy_for(source_table)
        storage_policy = str(policy.get("storage_policy") or "import_once")
        authority_kind = str(policy.get("authority_kind") or "business_fact")
        read_models = tuple(str(item) for item in policy.get("read_models") or ())
        duplicates_business_fact = target_table in FORBIDDEN_DUPLICATE_FACT_TARGETS
        import_status = plan_status or "not_planned"
        if target_table:
            target_sources.setdefault(target_table, []).append(source_table)
        if storage_policy == "archive_do_not_import":
            archive_only_rows += row_count
            if import_status in {"ready", "applied"}:
                blocking.append(f"{source_table} is archive-only but planned for import")
        elif import_status in {"ready", "applied"}:
            imported_authoritative_rows += row_count
        if duplicates_business_fact:
            blocking.append(
                f"{source_table} targets duplicate view-like table {target_table}; use read models instead"
            )
        tables.append(
            AuthorityTableAudit(
                source_table=source_table,
                target_table=target_table,
                row_count=row_count,
                import_status=import_status,
                authority_kind=authority_kind,
                storage_policy=storage_policy,
                read_models=read_models,
                duplicates_business_fact=duplicates_business_fact,
                note=str(policy.get("note") or ""),
            )
        )

    for target_table, sources in sorted(target_sources.items()):
        if len(sources) > 1 and target_table not in {"", "source_transactions"}:
            blocking.append(
                f"multiple source tables map to {target_table}: {', '.join(sorted(sources))}"
            )
    return AuthorityAuditReport(
        generated_at=datetime.now(UTC).isoformat(),
        manifest_path=str(manifest_path),
        import_plan_path=str(import_plan_path or ""),
        ready=not blocking,
        total_manifest_rows=sum(table.row_count for table in tables),
        imported_authoritative_rows=imported_authoritative_rows,
        archive_only_rows=archive_only_rows,
        table_count=len(tables),
        blocking_issues=tuple(blocking),
        tables=tuple(tables),
    )


def render_authority_audit_markdown(report: AuthorityAuditReport) -> str:
    lines = [
        "# Phase 9 Data Authority Audit",
        "",
        f"- Generated at: `{report.generated_at}`",
        f"- Manifest: `{report.manifest_path}`",
        f"- Import plan: `{report.import_plan_path or '-'}`",
        f"- Ready: `{'yes' if report.ready else 'no'}`",
        f"- Manifest rows: `{report.total_manifest_rows}`",
        f"- Imported authoritative rows: `{report.imported_authoritative_rows}`",
        f"- Archive-only rows: `{report.archive_only_rows}`",
        "",
        "## Rule",
        "",
        "One business fact is stored once. Workflow, report, project-info, and cost-summary surfaces reuse authoritative tables through API read models instead of duplicating per-view fact tables.",
    ]
    if report.blocking_issues:
        lines.extend(["", "## Blocking Issues", ""])
        for issue in report.blocking_issues:
            lines.append(f"- {issue}")
    lines.extend(
        [
            "",
            "## Table Policies",
            "",
            "| Source table | Target table | Rows | Import status | Authority kind | Storage policy | Reused by read models |",
            "| --- | --- | ---: | --- | --- | --- | --- |",
        ]
    )
    for table in report.tables:
        lines.append(
            "| "
            + " | ".join(
                [
                    f"`{table.source_table}`",
                    f"`{table.target_table or '-'}`",
                    str(table.row_count),
                    f"`{table.import_status}`",
                    f"`{table.authority_kind}`",
                    f"`{table.storage_policy}`",
                    f"`{', '.join(table.read_models) or '-'}`",
                ]
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def write_authority_audit(
    report: AuthorityAuditReport,
    *,
    output_dir: Path,
    timestamp: str | None = None,
) -> tuple[Path, Path]:
    stamp = timestamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / f"phase9_data_authority_audit_{stamp}.json"
    markdown_path = output_dir / f"phase9_data_authority_audit_{stamp}.md"
    json_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    markdown_path.write_text(render_authority_audit_markdown(report), encoding="utf-8")
    return json_path, markdown_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--import-plan", type=Path, default=None)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_PLAN_DIR / "artifacts")
    parser.add_argument("--timestamp", default="")
    args = parser.parse_args(argv)

    report = build_authority_audit(
        args.manifest,
        import_plan_path=args.import_plan,
    )
    json_path, markdown_path = write_authority_audit(
        report,
        output_dir=args.output_dir,
        timestamp=args.timestamp or None,
    )
    print(json_path)
    print(markdown_path)
    print(f"ready={report.ready}")
    return 0 if report.ready else 1


if __name__ == "__main__":
    raise SystemExit(main())

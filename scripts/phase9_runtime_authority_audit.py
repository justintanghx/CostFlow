"""Audit Phase 9 runtime authority boundaries.

This audit answers a different question from ``phase9_data_authority_audit``:
which desktop/runtime code paths still read or write local legacy state, which
business API surfaces exist, and what synchronization granularity the current
implementation implies.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PLAN_DIR = ROOT / ".planning" / "2026-07-07-cloud-deploy-cutover"

LOCAL_RAW_SOURCE_AUDIT_PATHS = (
    "costflow/loader.py",
    "costflow/master_data_sync.py",
    "costflow/services/project_views.py",
    "costflow/services/payment_timeline.py",
    "costflow/services/split_cache.py",
    "costflow/services/correctness_oracle.py",
    "costflow/services/cloud_migration_readiness.py",
    "costflow/recovery/legacy_master_recognition.py",
    "costflow/recovery/legacy_flow_runtime.py",
    "costflow/recovery/legacy_master_flow_runtime.py",
    "costflow/recovery/legacy_split_flow_runtime.py",
    "costflow/app/main_window.py",
    "costflow/app/controllers/analysis.py",
    "costflow/app/controllers/download_controller.py",
    "costflow/app/controllers/refresh.py",
    "costflow/app/controllers/grid_controller.py",
)

PROTECTED_LIVE_LOCAL_FILES = LOCAL_RAW_SOURCE_AUDIT_PATHS

ALLOWED_RECOVERY_DIAGNOSTIC_PATHS = (
    "costflow/loader.py",
    "costflow/services/correctness_oracle.py",
    "costflow/services/cloud_migration_readiness.py",
    "costflow/recovery/legacy_master_recognition.py",
    "costflow/recovery/legacy_flow_runtime.py",
    "costflow/recovery/legacy_master_flow_runtime.py",
    "costflow/recovery/legacy_split_flow_runtime.py",
)

BUSINESS_API_GUARDED_RECOVERY_FUNCTIONS = {
    ("costflow/app/main_window.py", "_v2_source_data_fingerprint"),
}

LOCAL_RAW_SOURCE_TOKENS = (
    "FlowTransactionDAO",
    "load_flow_transactions",
    "hydrate_recognition_from_db",
    "FROM flow_transactions",
    "from flow_transactions",
    "UPDATE flow_transactions",
    "INSERT INTO flow_transactions",
    "SQLite:flow_transactions",
)

RETIRED_RUNTIME_FILES = (
    "admin_service/source_sync.sql",
    "costflow/services/source_sync.py",
    "costflow/services/source_change_service.py",
    "costflow/services/data_sources.py",
    "costflow/services/embed_browser.py",
    "costflow/views/import_help_dialog.py",
    "costflow/workers/load_worker.py",
    "costflow/workers/excel_load_worker.py",
)

APPROVED_DELETED_FILES = RETIRED_RUNTIME_FILES + (
    # Replaced by business_api/sql/003_data_source_meta.sql and explicitly
    # dropped by migration 012. Keep the retired table name split so the
    # runtime forbidden-token invariant stays strict.
    "business_api/sql/003_external_cost_" "snapshots.sql",
    # Replaced by
    # tests/test_business_api_read_path.py::test_on_v2_loaded_explicit_silent_flag_controls_completion_popup.
    "tests/test_silent_load_race.py",
    # Replaced by retired-path invariants and /imports/files coverage.
    "tests/test_data_sources.py",
    "tests/test_source_change_service.py",
    "tests/test_source_sync.py",
    # Covered by tests/test_workers.py retired worker/controller assertions.
    "tests/test_load_worker.py",
    # Legacy local forensic/one-off repair scripts. They were not desktop
    # runtime paths; cloud diagnostics remain tracked separately under Phase 9.
    "scripts/backfill_payment_level.py",
    "scripts/diag_edit_perf.py",
    "scripts/diag_fp_count.py",
    "scripts/diag_r1_identity.py",
    "scripts/diag_r2_conflicts.py",
    "scripts/diag_split_reconcile.py",
)

EXPECTED_IMPORT_TYPES = (
    "source_speed_lark",
    "source_payment_lark",
    "source_ramp",
    "project_budget",
    "off_process_cost",
    "project_master",
    "vendor_master",
    "project_area",
    "contract_ledger",
    "worker_roster",
    "cost_code_dict",
)


@dataclass(frozen=True)
class LocalRuntimeFinding:
    path: str
    token: str
    line: int
    snippet: str
    function: str = ""


@dataclass(frozen=True)
class ApiRoute:
    method: str
    path: str
    function: str
    granularity: str


@dataclass(frozen=True)
class RuntimeAuthorityReport:
    generated_at: str
    ready: bool
    blocking_issues: tuple[str, ...]
    local_raw_source_findings: tuple[LocalRuntimeFinding, ...]
    allowed_recovery_diagnostic_findings: tuple[LocalRuntimeFinding, ...]
    protected_live_local_files_missing: tuple[str, ...]
    retired_runtime_files_present: tuple[str, ...]
    unclassified_deleted_files: tuple[str, ...]
    business_api_routes: tuple[ApiRoute, ...]
    import_types_present: tuple[str, ...]
    import_types_missing: tuple[str, ...]
    client_business_endpoints: tuple[str, ...]
    granularity_summary: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["local_raw_source_findings"] = [
            asdict(item) for item in self.local_raw_source_findings
        ]
        data["allowed_recovery_diagnostic_findings"] = [
            asdict(item) for item in self.allowed_recovery_diagnostic_findings
        ]
        data["business_api_routes"] = [asdict(item) for item in self.business_api_routes]
        data["granularity_summary"] = dict(self.granularity_summary)
        return data


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="utf-8", errors="replace")


def _scan_local_raw_source(root: Path) -> tuple[LocalRuntimeFinding, ...]:
    findings: list[LocalRuntimeFinding] = []
    for rel in LOCAL_RAW_SOURCE_AUDIT_PATHS:
        path = root / rel
        if not path.exists():
            continue
        current_function = ""
        for lineno, line in enumerate(_read_text(path).splitlines(), 1):
            function_match = re.match(r"\s*def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", line)
            if function_match:
                current_function = function_match.group(1)
            for token in LOCAL_RAW_SOURCE_TOKENS:
                if token in line:
                    findings.append(
                        LocalRuntimeFinding(
                            path=rel,
                            token=token,
                            line=lineno,
                            snippet=line.strip()[:220],
                            function=current_function,
                        )
                    )
                    break
    return tuple(findings)


def _is_business_api_guarded_recovery(root: Path, finding: LocalRuntimeFinding) -> bool:
    identity = (finding.path, finding.function)
    if identity not in BUSINESS_API_GUARDED_RECOVERY_FUNCTIONS:
        return False
    path = root / finding.path
    if not path.exists():
        return False
    lines = _read_text(path).splitlines()
    before_finding = "\n".join(lines[: max(0, finding.line - 1)])
    function_start = before_finding.rfind(f"def {finding.function}(")
    if function_start < 0:
        return False
    function_prefix = before_finding[function_start:]
    return (
        "business_api_read_models_enabled(db)" in function_prefix
        and "return \"\"" in function_prefix
    )


def _retired_runtime_files_present(root: Path) -> tuple[str, ...]:
    return tuple(rel for rel in RETIRED_RUNTIME_FILES if (root / rel).exists())


def _protected_live_local_files_missing(root: Path) -> tuple[str, ...]:
    return tuple(rel for rel in PROTECTED_LIVE_LOCAL_FILES if not (root / rel).exists())


def _git_deleted_files(root: Path) -> tuple[str, ...]:
    try:
        result = subprocess.run(
            ["git", "diff", "--name-only", "--diff-filter=D"],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return ()
    if result.returncode != 0:
        return ()
    return tuple(line.strip().replace("\\", "/") for line in result.stdout.splitlines() if line.strip())


def _unclassified_deleted_files(root: Path) -> tuple[str, ...]:
    approved = set(APPROVED_DELETED_FILES)
    return tuple(rel for rel in _git_deleted_files(root) if rel not in approved)


def _business_api_routes(root: Path) -> tuple[ApiRoute, ...]:
    route_re = re.compile(
        r"@(?:app|router)\.(get|post|put|delete)\(\"([^\"]+)\"[^\n]*\)\s*\n\s*(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)",
        re.MULTILINE,
    )
    routes: list[ApiRoute] = []
    seen: set[tuple[str, str, str]] = set()
    for rel in ("business_api/app.py", "business_api/secure_file_import_router.py"):
        source = root / rel
        if not source.exists():
            continue
        for method, path, function in route_re.findall(_read_text(source)):
            identity = (method.upper(), path, function)
            if identity in seen:
                continue
            seen.add(identity)
            routes.append(
                ApiRoute(
                    method=identity[0],
                    path=path,
                    function=function,
                    granularity=_route_granularity(identity[0], path),
                )
            )
    return tuple(routes)


def _route_granularity(method: str, path: str) -> str:
    if path.startswith("/read-models/"):
        if "flow-projection" in path:
            return "authorized project-scoped durable projection with keyset paging"
        if "cost-summary" in path:
            return "scoped snapshot read model; not field-level deltas"
        return "whole read-model snapshot; not field-level deltas"
    if path == "/mutations" or path == "/mutations/validate":
        return "operation/entity-scoped mutation with revision/idempotency contract"
    if path == "/imports/files":
        return "file-scoped import job/write; not whole database upload"
    if path.startswith("/reports"):
        return "report snapshot scoped by request"
    if path.startswith("/auth/"):
        return "authentication/session operation"
    if path.startswith("/diagnostics/"):
        return "append-only diagnostic event"
    if method == "GET":
        return "request-scoped read"
    return "request-scoped write"


def _import_types_present(root: Path) -> tuple[str, ...]:
    imports_path = root / "business_api" / "file_imports.py"
    if not imports_path.exists():
        return ()
    text = _read_text(imports_path)
    return tuple(name for name in EXPECTED_IMPORT_TYPES if f'"{name}"' in text)


def _client_business_endpoints(root: Path) -> tuple[str, ...]:
    client_path = root / "costflow" / "services" / "business_api_client.py"
    if not client_path.exists():
        return ()
    text = _read_text(client_path)
    endpoints = sorted(set(re.findall(r'"(\/[A-Za-z0-9_\-\/{}]+)"', text)))
    return tuple(endpoints)


def build_runtime_authority_report(root: Path = ROOT) -> RuntimeAuthorityReport:
    root = root.resolve()
    scanned_findings = _scan_local_raw_source(root)
    allowed_paths = set(ALLOWED_RECOVERY_DIAGNOSTIC_PATHS)
    allowed_findings = tuple(
        finding
        for finding in scanned_findings
        if finding.path in allowed_paths or _is_business_api_guarded_recovery(root, finding)
    )
    local_findings = tuple(
        finding
        for finding in scanned_findings
        if finding.path not in allowed_paths
        and not _is_business_api_guarded_recovery(root, finding)
    )
    protected_missing = _protected_live_local_files_missing(root)
    retired_present = _retired_runtime_files_present(root)
    unclassified_deleted = _unclassified_deleted_files(root)
    routes = _business_api_routes(root)
    imports_present = _import_types_present(root)
    imports_missing = tuple(name for name in EXPECTED_IMPORT_TYPES if name not in imports_present)
    client_endpoints = _client_business_endpoints(root)

    blocking: list[str] = []
    if local_findings:
        blocking.append("desktop runtime still contains local flow_transactions source paths")
    if protected_missing:
        blocking.append("protected live local runtime files are missing before migration proof")
    if retired_present:
        blocking.append("retired local source/dynamic-cost/online-help files are present")
    if unclassified_deleted:
        blocking.append("deleted files are not classified with migration evidence")
    if imports_missing:
        blocking.append("not all expected file import types are implemented in /imports/files")
    if not any(route.path == "/imports/files" and route.method == "POST" for route in routes):
        blocking.append("POST /imports/files route is missing")
    if not any(route.path == "/mutations" and route.method == "POST" for route in routes):
        blocking.append("POST /mutations route is missing")

    return RuntimeAuthorityReport(
        generated_at=datetime.now(UTC).isoformat(),
        ready=not blocking,
        blocking_issues=tuple(blocking),
        local_raw_source_findings=local_findings,
        allowed_recovery_diagnostic_findings=allowed_findings,
        protected_live_local_files_missing=protected_missing,
        retired_runtime_files_present=retired_present,
        unclassified_deleted_files=unclassified_deleted,
        business_api_routes=routes,
        import_types_present=imports_present,
        import_types_missing=imports_missing,
        client_business_endpoints=client_endpoints,
        granularity_summary={
            "desktop_to_cloud_writes": (
                "Current business_api paths are operation/entity scoped through /mutations, "
                "file scoped through /imports/files, and report scoped through /reports. "
                "They are not whole-database uploads."
            ),
            "cloud_to_desktop_reads": (
                "Current business_api read models return model/scope snapshots. Flow projection "
                "is authorized-project scoped with keyset paging; other models are not field-level "
                "deltas and cost-summary can be scoped by filters."
            ),
            "legacy_sync": (
                "Legacy local source sync files are retired. General legacy sync code still "
                "exists for non-source historical compatibility and must stay disabled in "
                "business_api mode."
            ),
            "remaining_blocker": (
                "Strict no-local-source runtime is not achieved until flow_transactions "
                "display/cache/recognition paths are replaced by cloud read models/jobs."
            ),
        },
    )


def _write_outputs(report: RuntimeAuthorityReport, plan_dir: Path) -> Path:
    artifact_dir = plan_dir / "artifacts"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = artifact_dir / f"phase9_runtime_authority_audit_{stamp}.json"
    out.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--plan-dir", type=Path, default=DEFAULT_PLAN_DIR)
    parser.add_argument("--write", action="store_true", help="write JSON artifact under plan-dir")
    args = parser.parse_args(argv)

    report = build_runtime_authority_report(args.root)
    if args.write:
        out = _write_outputs(report, args.plan_dir)
        print(out)
    else:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0 if report.ready else 2


if __name__ == "__main__":
    raise SystemExit(main())

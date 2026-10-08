"""Generate fail-closed Phase 9A acceptance evidence artifacts.

This script does not perform UI automation or production actions. It records
operator-supplied evidence references. Terminal staging sections accept only
SHA-bound ``costflow.staging_machine_evidence.v1`` JSON whose type, version,
terminal status and exact source identity match the staging binding; arbitrary
attachments and self-declared section booleans are not terminal proof.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from business_api.performance_evidence_binding import (  # noqa: E402
    BusinessPerformanceBindingError,
    collect_all_readiness,
    load_business_performance_binding,
)
from costflow.constants import (  # noqa: E402
    FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS,
    FLOW_PROJECTION_MEASUREMENT_MEMORY_BYTES,
)
from scripts.phase7s_event_loop_contract import (  # noqa: E402
    validate_event_loop_contract,
)
from scripts.phase9_capture_business_restore_expected import (  # noqa: E402
    EXPECTED_BUSINESS_TABLE_MANIFEST,
    EXPECTED_BUSINESS_TABLES,
)
from scripts.phase9_projection_performance_collect import (  # noqa: E402
    validate_projection_performance_evidence,
)
from scripts.phase9_shadow_gate import MIGRATION_VERSIONS  # noqa: E402
from scripts.phase9_staging_client_performance import (  # noqa: E402
    validate_client_performance_evidence,
)
from scripts.phase9_terminal_credentials import safe_exception_evidence  # noqa: E402

DEFAULT_ARTIFACT_DIR = (
    ROOT
    / ".planning"
    / "2026-07-07-cloud-deploy-cutover"
    / "artifacts"
)

MULTI_MACHINE_CHECKS = (
    "two_real_machines",
    "two_users",
    "same_project_refresh_consistent",
    "permission_denial_verified",
    "cloud_diagnostics_visible",
)

ADMIN_WORKFLOW_CHECKS = (
    "create_user",
    "disable_user",
    "edit_permissions",
    "force_offline",
    "sensitive_step_up",
    "import_flow",
    "offline_readonly",
    "server_audit_visible",
)

FIRST_PRINCIPLES_STANDARDS = {
    "multi-machine": (
        "A cloud cutover is accepted only when two real client contexts prove "
        "the same cloud authority, permission denial, and server-visible "
        "diagnostics. Host-only evidence or a VM waiver is not a pass."
    ),
    "admin-workflow": (
        "Administrator acceptance is accepted only when every security-sensitive "
        "management path is exercised and server audit visibility is proven."
    ),
}

STAGING_TERMINAL_SCHEMA = "costflow.staging_terminal_evidence.v1"
STAGING_MACHINE_EVIDENCE_SCHEMA = "costflow.staging_machine_evidence.v1"
STAGING_QUERY_PLAN_SCHEMA = "costflow.staging_query_plans.v1"
CURRENT_SOURCE_PERFORMANCE_SCHEMA = "costflow.current_source_performance.v1"
DEFAULT_STAGING_PERFORMANCE_DSN_ENV = "COSTFLOW_STAGING_PERFORMANCE_DSN"
APPLICATION_RESTORE_GATE_SCHEMA = "costflow.application_restore_gate.v1"
BUSINESS_RESTORE_VERIFY_SCHEMA = "costflow.business_restore_verify.v2"
BUSINESS_RESTORE_EXPECTED_CAPTURE_SCHEMA = "costflow.business_restore_expected_capture.v1"
MIGRATION_ROLLBACK_REAPPLY_SCHEMA = "costflow.migration_rollback_reapply.v1"
PRODUCTION_ROLLBACK_BINDING_SCHEMA = "costflow.production_rollback_binding.v1"


def collect_readiness_diagnostics(
    expected_ids: Sequence[str],
    validator: Callable[[str], Mapping[str, Any] | None],
) -> dict[str, Any]:
    """Collect the Performance family's finite readiness inventory."""
    return collect_all_readiness(
        family="Performance",
        expected_ids=expected_ids,
        validator=validator,
    )
STAGING_TERMINAL_SECTIONS = (
    "restore_parity",
    "views",
    "imports",
    "typed_mutations_jobs",
    "dual_windows",
    "performance",
    "public_tls",
    "local_authority",
)
EXPECTED_STAGING_VIEW_KEYS = frozenset(
    {
        "flow",
        "cost_code",
        "fee_category",
        "metrics",
        "supplier",
        "cost_code_dict",
        "project_budget",
        "contract_ledger",
        "payment",
        "cost_report",
        "project_info",
        "cost_summary",
        "off_process_cost",
    }
)
EXPECTED_STAGING_IMPORT_TYPES = (
    "source_speed_lark",
    "source_payment_lark",
    "source_ramp",
    "project_budget",
    "off_process_cost",
    "project_master",
    "vendor_master",
    "project_area",
    "contract_ledger",
    "cost_code_dict",
)
EXPECTED_PUBLIC_TLS_URLS = {
    "supabase_auth": "https://api.costflowx.com",
    "business_api": "https://api.costflowx.com/business-api",
    "admin_api": "https://api.costflowx.com/admin-api",
    "ai_gateway": "https://api.costflowx.com/ai",
}
STAGING_FIRST_PRINCIPLES_STANDARD = (
    "CostFlow 2.2.2 staging is terminal only when one exact source identity is "
    "bound to SHA-256 evidence for every approved cloud-authority, parity, "
    "dual-client, TLS and performance hard gate; any missing or malformed "
    "section fails closed."
)
_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_IMMUTABLE_IMAGE = re.compile(r"^.+@sha256:([0-9a-f]{64})$")
_LOCAL_IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")

_MUTATION_RESULT_CHECKS = (
    "postgres_roundtrip",
    "permission",
    "occ_revision",
    "idempotency",
    "audit_event",
    "authoritative_readback",
    "passed",
)
_JOB_RESULT_CHECKS = (
    "postgres_roundtrip",
    "lease",
    "retry",
    "dead_letter",
    "output_revision",
    "passed",
)
_IMPORT_RESULT_CHECKS = (
    "ui",
    "preview",
    "confirm",
    "postgres",
    "second_client",
    "passed",
)
_PERFORMANCE_MAXIMA_MS = {
    "navigation_feedback_max_ms": 100.0,
    "ui_event_loop_gap_p95_ms": 50.0,
    "ui_event_loop_gap_max_ms": 150.0,
    "login_session_ready_p95_ms": 5_000.0,
    "login_session_ready_max_ms": 10_000.0,
    "main_interactive_max_ms": 2_000.0,
    "hot_view_p95_ms": 300.0,
    "cold_view_p95_ms": 1_500.0,
    "cold_view_max_ms": 5_000.0,
    "cell_pending_max_ms": 50.0,
    "cell_confirm_p95_ms": 400.0,
    "cell_confirm_max_ms": 800.0,
    "current_repaint_p95_ms": 500.0,
    "current_repaint_max_ms": 1_000.0,
    "propagation_normal_p95_ms": 800.0,
    "propagation_normal_max_ms": 1_500.0,
    "propagation_weak_p95_ms": 800.0,
    "propagation_weak_max_ms": 1_500.0,
    "incremental_recalc_p95_ms": 500.0,
    "incremental_recalc_max_ms": 1_000.0,
    "task_progress_interval_max_ms": 500.0,
    "task_cancel_max_ms": 1_000.0,
    "task_ui_gap_max_ms": 150.0,
    "server_query_500_p95_ms": 300.0,
    "server_query_500_max_ms": 1_000.0,
}
_PERFORMANCE_PRODUCTION_SOURCE_COUNTS = dict(
    FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS
)
_PERFORMANCE_PRODUCTION_SOURCE_ROWS = sum(_PERFORMANCE_PRODUCTION_SOURCE_COUNTS.values())
_PERFORMANCE_GOLDEN_FIXTURE_ROWS = 4
_PERFORMANCE_GOLDEN_FIXTURE_IDENTITIES = {
    ("ramp", "ramp:request:20260714"),
    ("phase9.acceptance.20260708T145909Z", "phase9-row-1"),
    ("pg-source-ec4c7676954a4a86af88a0ed4078c912", "row-1"),
    ("pg-source-ec4c7676954a4a86af88a0ed4078c912", "row-2"),
}
_PERFORMANCE_2X_SOURCE_COUNTS = {
    key: value * 2 for key, value in _PERFORMANCE_PRODUCTION_SOURCE_COUNTS.items()
}
_PERFORMANCE_NO_RECOMPUTE_TRIGGERS = (
    "startup",
    "login",
    "view_navigation",
    "sort",
    "filter",
    "unrelated_edit",
)


def _valid_sha256(value: Any) -> bool:
    return bool(_HEX64.fullmatch(str(value or "").strip().lower()))


def _validate_source_reconciliation(
    dataset: str,
    reconciliation: Any,
    *,
    expected_counts: dict[str, int],
) -> list[str]:
    failures: list[str] = []
    reconciliation = reconciliation if isinstance(reconciliation, dict) else {}
    if set(reconciliation) != set(expected_counts):
        failures.append(f"{dataset} source reconciliation matrix mismatch")
    for source_key, expected_count in expected_counts.items():
        item = reconciliation.get(source_key)
        item = item if isinstance(item, dict) else {}
        local_record_key_sha = str(item.get("local_record_key_sha256") or "").lower()
        staging_record_key_sha = str(item.get("staging_record_key_sha256") or "").lower()
        local_content_sha = str(item.get("local_business_content_sha256") or "").lower()
        staging_content_sha = str(item.get("staging_business_content_sha256") or "").lower()
        if (
            item.get("local_count") != expected_count
            or item.get("staging_count") != expected_count
            or not _valid_sha256(local_record_key_sha)
            or staging_record_key_sha != local_record_key_sha
            or not _valid_sha256(local_content_sha)
            or staging_content_sha != local_content_sha
            or item.get("match") is not True
        ):
            failures.append(
                f"{dataset} source {source_key} local/staging count or hash does not match"
            )
    return failures


def _validate_golden_fixture_records(records: Any) -> list[str]:
    failures: list[str] = []
    records = records if isinstance(records, list) else []
    identities = [
        (str(item.get("source_key") or ""), str(item.get("record_key") or ""))
        for item in records
        if isinstance(item, dict)
    ]
    if (
        len(records) != _PERFORMANCE_GOLDEN_FIXTURE_ROWS
        or len(identities) != _PERFORMANCE_GOLDEN_FIXTURE_ROWS
        or set(identities) != _PERFORMANCE_GOLDEN_FIXTURE_IDENTITIES
    ):
        failures.append(
            "production Golden fixture identities must match the four diagnosed records"
        )
    for item in records:
        if not isinstance(item, dict):
            continue
        identity = f"{item.get('source_key')}/{item.get('record_key')}"
        if (
            not _valid_sha256(item.get("identity_sha256"))
            or item.get("excluded") is not True
            or item.get("cleanup_verified") is not True
        ):
            failures.append(f"production Golden fixture {identity} was not excluded and cleaned up")
    return failures


def _validate_current_run_fixture_cleanup(records: Any) -> list[str]:
    records = records if isinstance(records, list) else []
    source_keys = [
        str(item.get("source_key") or "").strip() for item in records if isinstance(item, dict)
    ]
    if (
        not records
        or len(source_keys) != len(records)
        or any(not source_key for source_key in source_keys)
        or len(source_keys) != len(set(source_keys))
        or any(
            item.get("cleanup_verified") is not True
            or item.get("remaining_rows") != 0
            or not _valid_sha256(item.get("evidence_sha256"))
            for item in records
            if isinstance(item, dict)
        )
    ):
        return ["production current-run Golden fixture sources were not cleaned"]
    return []


def _validate_measured_runs(
    dataset: str,
    run: dict[str, Any],
    *,
    absolute_max_ms: float,
) -> tuple[list[int], list[str]]:
    failures: list[str] = []
    if run.get("warmup_runs") != 1:
        failures.append(f"{dataset} warmup_runs must equal 1")
    raw_runs = run.get("measured_runs_ms")
    raw_runs = raw_runs if isinstance(raw_runs, list) else []
    measured = [
        value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None
        for value in raw_runs
    ]
    if len(measured) != 3 or any(value is None for value in measured):
        failures.append(f"{dataset} measured_runs_ms must contain exactly three finite runs")
        return [], failures
    clean_runs = [value for value in measured if value is not None]
    for value in clean_runs:
        if value > absolute_max_ms:
            failures.append(f"{dataset} measured run exceeds {absolute_max_ms:g} ms: {value:g}")
    return clean_runs, failures


def _performance_ratio_summary(
    section: dict[str, Any],
    *,
    blocking_failures: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    scale_runs = _object(section.get("scale_runs"))
    production = _object(scale_runs.get("production"))
    synthetic = _object(scale_runs.get("synthetic_2x"))
    production_runs = production.get("measured_runs_ms")
    synthetic_runs = synthetic.get("measured_runs_ms")
    if (
        not isinstance(production_runs, list)
        or not isinstance(synthetic_runs, list)
        or len(production_runs) != 3
        or len(synthetic_runs) != 3
        or any(
            not isinstance(value, int) or isinstance(value, bool) or value <= 0
            for value in (*production_runs, *synthetic_runs)
        )
    ):
        return {
            "status": "red",
            "ratio_status": "red",
            "release_allowed": False,
            "production_median_ms": None,
            "synthetic_2x_median_ms": None,
            "median_ratio": None,
            "median_ratio_exact": "",
            "production_measured_runs_ms": [],
            "synthetic_2x_measured_runs_ms": [],
            "release_blocking_failures": list(blocking_failures),
            "warnings": [],
        }
    production_median = sorted(production_runs)[1]
    synthetic_median = sorted(synthetic_runs)[1]
    exact_ratio = Fraction(synthetic_median, production_median)
    ratio = float(exact_ratio)
    ratio_status = (
        "green"
        if exact_ratio <= Fraction(22, 10)
        else "amber"
        if exact_ratio <= Fraction(25, 10)
        else "red"
    )
    warnings: list[str] = []
    if ratio_status == "amber":
        warnings.append(
            "synthetic_2x median ratio exceeds target 2.2 but remains within "
            "release hard maximum 2.5"
        )
    if production_median > 15_000:
        warnings.append("production median exceeds target 15000 ms")
    if synthetic_median > 30_000:
        warnings.append("synthetic_2x median exceeds target 30000 ms")
    status = (
        "red"
        if blocking_failures or ratio_status == "red"
        else "amber"
        if warnings
        else "green"
    )
    return {
        "status": status,
        "ratio_status": ratio_status,
        "release_allowed": status != "red",
        "production_median_ms": production_median,
        "synthetic_2x_median_ms": synthetic_median,
        "median_ratio": ratio,
        "median_ratio_exact": f"{synthetic_median}/{production_median}",
        "production_measured_runs_ms": list(production_runs),
        "synthetic_2x_measured_runs_ms": list(synthetic_runs),
        "release_blocking_failures": list(blocking_failures),
        "warnings": warnings,
    }


def _validate_scale_parity(
    dataset: str,
    parity: Any,
) -> list[str]:
    failures: list[str] = []
    parity = parity if isinstance(parity, dict) else {}
    rows = parity.get("rows")
    rows = rows if isinstance(rows, dict) else {}
    expected_rows = rows.get("expected")
    if (
        not isinstance(expected_rows, int)
        or isinstance(expected_rows, bool)
        or expected_rows < 1
        or rows.get("actual") != expected_rows
        or rows.get("match") is not True
    ):
        failures.append(f"{dataset} parity rows does not match")

    for field in ("amounts", "recognition", "content_hash"):
        evidence = parity.get(field)
        evidence = evidence if isinstance(evidence, dict) else {}
        expected = str(evidence.get("expected") or "").strip().lower()
        actual = str(evidence.get("actual") or "").strip().lower()
        if (
            not _HEX64.fullmatch(expected)
            or actual != expected
            or evidence.get("match") is not True
        ):
            failures.append(f"{dataset} parity {field} does not match")

    revision = parity.get("revision")
    revision = revision if isinstance(revision, dict) else {}
    expected_revision = revision.get("expected")
    actual_revision = revision.get("actual")
    if (
        not isinstance(expected_revision, int)
        or isinstance(expected_revision, bool)
        or expected_revision < 1
        or actual_revision != expected_revision
        or revision.get("match") is not True
    ):
        failures.append(f"{dataset} parity revision does not match")
    return failures


def _query_plan_is_acceptable(plan: Any) -> bool:
    if not isinstance(plan, dict):
        return False
    return (
        plan.get("explain_analyze_buffers") is True
        and plan.get("n_plus_one_free") is True
        and plan.get("unreasonable_full_scan_free") is True
        and plan.get("predicate_index_verified") is True
        and bool(_HEX64.fullmatch(str(plan.get("plan_sha256") or "").strip().lower()))
        and isinstance(plan.get("statement_count"), int)
        and not isinstance(plan.get("statement_count"), bool)
        and plan.get("statement_count", 0) > 0
        and bool(_HEX64.fullmatch(str(plan.get("statement_sha256") or "").strip().lower()))
        and bool(_HEX64.fullmatch(str(plan.get("params_sha256") or "").strip().lower()))
        and bool(_HEX64.fullmatch(str(plan.get("predicate_sha256") or "").strip().lower()))
        and bool(_HEX64.fullmatch(str(plan.get("index_evidence_sha256") or "").strip().lower()))
        and isinstance(plan.get("executed_statements"), list)
        and len(plan.get("executed_statements")) == plan.get("statement_count")
    )


def _walk_plan_nodes(value: Any) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    if isinstance(value, dict):
        if value.get("Node Type"):
            nodes.append(value)
        for child in value.values():
            nodes.extend(_walk_plan_nodes(child))
    elif isinstance(value, list):
        for child in value:
            nodes.extend(_walk_plan_nodes(child))
    return nodes


def _query_plan_record(sql: str, params: tuple[Any, ...], plan: Any) -> dict[str, Any]:
    normalized_sql = " ".join(str(sql or "").split()).lower()
    rendered_params = json.dumps(params, default=str, separators=(",", ":"))
    rendered_plan = json.dumps(plan, default=str, sort_keys=True, separators=(",", ":"))
    nodes = _walk_plan_nodes(plan)
    index_names = sorted(
        {
            str(node.get("Index Name") or "").strip()
            for node in nodes
            if str(node.get("Index Name") or "").strip()
        }
    )
    seq_scan_rows = max(
        (
            int(node.get("Actual Rows") or node.get("Plan Rows") or 0)
            for node in nodes
            if node.get("Node Type") == "Seq Scan"
        ),
        default=0,
    )
    return {
        "sql_sha256": hashlib.sha256(normalized_sql.encode("utf-8")).hexdigest(),
        "params_sha256": hashlib.sha256(rendered_params.encode("utf-8")).hexdigest(),
        "plan_sha256": hashlib.sha256(rendered_plan.encode("utf-8")).hexdigest(),
        "predicate_present": " where " in f" {normalized_sql} ",
        "index_names": index_names,
        "seq_scan_actual_rows_max": seq_scan_rows,
        "explain_analyze_buffers": True,
    }


def _query_plan_evidence(records: list[dict[str, Any]]) -> dict[str, Any]:
    sql_hashes = [str(item.get("sql_sha256") or "") for item in records]
    params_hashes = [str(item.get("params_sha256") or "") for item in records]
    statement_sha256 = _canonical_object_sha256({"sql_sha256": sql_hashes})
    params_sha256 = _canonical_object_sha256({"params_sha256": params_hashes})
    predicate_evidence = [
        {
            "sql_sha256": item.get("sql_sha256"),
            "predicate_present": item.get("predicate_present") is True,
        }
        for item in records
    ]
    index_evidence = [
        {
            "sql_sha256": item.get("sql_sha256"),
            "index_names": item.get("index_names") or [],
            "seq_scan_actual_rows_max": item.get("seq_scan_actual_rows_max") or 0,
        }
        for item in records
    ]
    predicate_index_verified = all(
        item.get("predicate_present") is not True
        or bool(item.get("index_names"))
        or int(item.get("seq_scan_actual_rows_max") or 0) <= 1_000
        for item in records
    )
    return {
        "explain_analyze_buffers": bool(records)
        and all(item.get("explain_analyze_buffers") is True for item in records),
        "n_plus_one_free": len(sql_hashes) == len(set(sql_hashes)),
        "unreasonable_full_scan_free": bool(records)
        and all(int(item.get("seq_scan_actual_rows_max") or 0) <= 1_000 for item in records),
        "predicate_index_verified": bool(records) and predicate_index_verified,
        "statement_count": len(records),
        "statement_sha256": statement_sha256,
        "params_sha256": params_sha256,
        "predicate_sha256": _canonical_object_sha256({"predicates": predicate_evidence}),
        "index_evidence_sha256": _canonical_object_sha256({"indexes": index_evidence}),
        "plan_sha256": _canonical_object_sha256(
            {"plans": [item.get("plan_sha256") for item in records]}
        ),
        "executed_statements": records,
    }


class _PostgresExplainRunner:
    def __init__(self, connection: Any) -> None:
        self._connection = connection
        self.records: list[dict[str, Any]] = []

    def explain_only(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        cursor = self._connection.execute(
            "explain (analyze, buffers, format json) " + sql,
            params,
        )
        row = cursor.fetchone()
        plan = row[0] if isinstance(row, (tuple, list)) else next(iter(dict(row).values()))
        self.records.append(_query_plan_record(sql, params, plan))

    def __call__(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        self.explain_only(sql, params)
        return [dict(row) for row in self._connection.execute(sql, params).fetchall()]


def _sample_view_path(
    provider: Any,
    view_key: str,
    *,
    project_ids: tuple[str, ...],
) -> None:
    if view_key == "flow":
        provider.flow_projection(project_ids=project_ids, limit=500, cursor="")
    elif view_key in {"cost_code", "fee_category", "metrics", "supplier", "payment"}:
        provider.analysis_projection(
            view_key=view_key,
            project_ids=project_ids,
            limit=250,
            cursor="",
        )
    elif view_key == "cost_code_dict":
        provider.cost_code_dict(limit=500, cursor="")
    elif view_key == "project_budget":
        provider.project_budget(project_id=project_ids[0], limit=250, cursor="")
    elif view_key == "contract_ledger":
        provider.contract_ledger(project_ids=project_ids, limit=500, cursor="")
    elif view_key == "cost_report":
        provider.cost_report(project_ids=project_ids, limit=250, cursor="")
    elif view_key == "project_info":
        provider.project_info()
    elif view_key == "cost_summary":
        from business_api.models import UserContext

        provider.cost_summary(
            user=UserContext(
                user_id="phase9-query-plan",
                role="admin",
                project_ids=list(project_ids),
            ),
            project_ids=project_ids,
        )
    elif view_key == "off_process_cost":
        provider.off_process_costs()
    else:  # pragma: no cover - guarded by the fixed release matrix
        raise ValueError(f"unsupported staging performance view {view_key!r}")


def sample_staging_query_plans(
    provider: Any,
    runner: Any,
    *,
    project_ids: tuple[str, ...],
) -> dict[str, Any]:
    """Run every canonical provider path and three read/lock SQL categories."""
    if not project_ids:
        raise ValueError("query-plan sampling requires at least one staging project")
    views: list[dict[str, Any]] = []
    for view_key in sorted(EXPECTED_STAGING_VIEW_KEYS):
        start = len(runner.records)
        _sample_view_path(provider, view_key, project_ids=project_ids)
        views.append(
            {
                "view_key": view_key,
                **_query_plan_evidence(runner.records[start:]),
            }
        )
    categories = {
        "mutation": (
            "select revision from business_revisions where entity_key=%s for update",
            ("project_master:phase9-query-plan",),
        ),
        "sse": (
            "select events.event_sequence,events.event_id,events.scope_key,"
            "events.audit_id,events.operation_id,events.diagnostics_id,"
            "coalesce(mutation.client_mutation_id,'') as client_mutation_id,"
            "events.operation,events.entity_type,events.entity_id,"
            "events.field_key,events.revision_scope,events.revision,"
            "events.actor_id,events.actor_display_name,"
            "events.authoritative_result,events.content_hash,"
            "events.is_deleted,events.created_at "
            "from business_change_events events "
            "left join business_mutations mutation "
            "on mutation.audit_id=events.audit_id "
            "where events.scope_key=any(%s) and events.event_sequence>%s "
            "order by events.event_sequence limit %s",
            (["org"], 0, 201),
        ),
        "job": (
            "select job_id from business_compute_jobs "
            "where attempts < max_attempts and ((status in ('queued','failed') "
            "and not_before <= now()) or (status in ('leased','running') "
            "and lease_expires_at < now())) "
            "order by not_before,created_at,job_id for update skip locked limit 1",
            (),
        ),
    }
    output: dict[str, Any] = {"views": views}
    for category, (sql, params) in categories.items():
        start = len(runner.records)
        runner.explain_only(sql, params)
        output[category] = _query_plan_evidence(runner.records[start:])
    return output


def _utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _parse_key_value(items: list[str] | None, *, option_name: str) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"{option_name} must use KEY=VALUE: {item}")
        key, value = item.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key or not value:
            raise ValueError(f"{option_name} must use non-empty KEY=VALUE: {item}")
        values.setdefault(key, []).append(value)
    return values


def _resolve_evidence_ref(ref: str, *, artifact_dir: Path) -> Path:
    path = Path(ref)
    if path.is_absolute():
        return path
    direct = path
    if direct.exists():
        return direct
    return artifact_dir / path


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_json_object(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError(f"expected a JSON object at {path}")
    return payload


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _validate_source_binding(
    raw: Any,
    *,
    expected: dict[str, str],
    label: str,
) -> list[str]:
    binding = _object(raw)
    return [
        f"{label} binding {field} does not match staging binding"
        for field in ("commit", "tree", "source_archive_sha256")
        if binding.get(field) != expected.get(field)
    ]


def _load_subartifact(
    raw: Any,
    *,
    artifact_dir: Path,
    label: str,
) -> tuple[dict[str, Any], str, int, list[str]]:
    ref = _object(raw)
    path_text = str(ref.get("path") or "").strip()
    expected_sha256 = str(ref.get("sha256") or "").strip().lower()
    failures: list[str] = []
    if not path_text:
        return {}, "", 0, [f"{label} artifact path is missing"]
    if not _HEX64.fullmatch(expected_sha256):
        failures.append(f"{label} artifact SHA-256 is invalid")
    path = _resolve_evidence_ref(path_text, artifact_dir=artifact_dir)
    if not path.is_file():
        failures.append(f"{label} artifact is missing")
        return {}, "", 0, failures
    actual_bytes = path.stat().st_size
    actual_sha256 = _sha256_file(path)
    if actual_sha256 != expected_sha256:
        failures.append(f"{label} artifact SHA-256 mismatch")
    try:
        payload = _load_json_object(path)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        failures.append(f"{label} artifact is not a JSON object")
        return {}, actual_sha256, actual_bytes, failures
    return payload, actual_sha256, actual_bytes, failures


def _matching_sha256_pair(
    payload: dict[str, Any],
    expected_key: str,
    actual_key: str,
) -> bool:
    expected = str(payload.get(expected_key) or "")
    actual = str(payload.get(actual_key) or "")
    return bool(_HEX64.fullmatch(expected)) and actual == expected


def _canonical_object_sha256(payload: dict[str, Any]) -> str:
    rendered = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()


def _declared_file_descriptor(
    raw: Any,
    *,
    label: str,
    load_json: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    ref = raw if isinstance(raw, dict) else {}
    path = Path(str(ref.get("path") or ""))
    failures: list[str] = []
    if not path.is_absolute():
        return {}, {}, [f"{label} path is not absolute"]
    resolved = path.resolve(strict=False)
    if not resolved.is_file():
        return {}, {}, [f"{label} file is missing"]
    before = resolved.stat()
    digest = _sha256_file(resolved)
    after = resolved.stat()
    actual = {
        "path": str(resolved),
        "bytes": after.st_size,
        "sha256": digest,
    }
    if (before.st_size, before.st_mtime_ns) != (
        after.st_size,
        after.st_mtime_ns,
    ):
        failures.append(f"{label} changed while hashing")
    if (
        ref.get("bytes") != actual["bytes"]
        or str(ref.get("sha256") or "").strip().lower() != digest
        or str(path.resolve(strict=False)) != actual["path"]
    ):
        failures.append(f"{label} descriptor does not match actual bytes")
    payload: dict[str, Any] = {}
    if load_json:
        try:
            payload = _load_json_object(resolved)
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
            failures.append(f"{label} is not a JSON object")
    return actual, payload, failures


def validate_query_plan_performance_evidence(
    payload: Any,
    *,
    dataset: str,
    expected_binding: dict[str, str],
    expected_business_evidence: dict[str, Any],
) -> list[str]:
    """Validate one raw production or synthetic-2x query-plan receipt."""
    failures: list[str] = []
    root = payload if isinstance(payload, dict) else {}
    if (
        root.get("schema") != STAGING_QUERY_PLAN_SCHEMA
        or root.get("release_version") != "2.2.2"
        or root.get("dataset") != dataset
        or root.get("binding") != expected_binding
        or root.get("business_evidence") != expected_business_evidence
        or root.get("ready") is not True
    ):
        failures.append(f"{dataset} query-plan envelope is incomplete or drifted")
    target = root.get("target")
    target = target if isinstance(target, dict) else {}
    if (
        target.get("database") != "costflow_staging"
        or target.get("rollback_verified") is not True
        or target.get("production_mutation") is not False
        or not str(target.get("dsn_env") or "")
    ):
        failures.append(f"{dataset} query-plan target proof is incomplete")

    query_plans = root.get("query_plans")
    query_plans = query_plans if isinstance(query_plans, dict) else {}
    views = query_plans.get("views")
    views = views if isinstance(views, list) else []
    view_keys = {
        str(item.get("view_key") or "")
        for item in views
        if isinstance(item, dict)
    }
    if (
        len(views) != len(EXPECTED_STAGING_VIEW_KEYS)
        or view_keys != EXPECTED_STAGING_VIEW_KEYS
    ):
        failures.append(f"{dataset} query-plan view matrix mismatch")
    for row in views:
        if not _query_plan_is_acceptable(row):
            failures.append(
                f"{dataset} query-plan view is unacceptable:"
                f"{str(row.get('view_key') or '') if isinstance(row, dict) else ''}"
            )
    for category in ("mutation", "sse", "job"):
        if not _query_plan_is_acceptable(query_plans.get(category)):
            failures.append(f"{dataset} query-plan {category} is unacceptable")
    return failures


def validate_product_operation_performance_evidence(
    payload: Any,
    *,
    expected_binding: dict[str, str],
    expected_business_evidence: dict[str, Any],
) -> list[str]:
    """Validate all PRODUCT operations and all four performance dimensions."""
    from scripts.phase9_product_behavior_runner import (  # noqa: PLC0415
        BUSINESS_ENDPOINT,
        BUSINESS_WORKER_COUNT,
        PORTABLE_PYTHON_IDENTITY,
        EvidenceError,
        _validated_content_proof,
        validate_entry_operations,
    )

    failures: list[str] = []
    root = payload if isinstance(payload, dict) else {}
    if (
        root.get("schema")
        != "costflow.product_operation_performance.runner.v1"
        or root.get("runner_kind") != "current"
        or root.get("runner_phase") != "product_operation_performance"
        or root.get("evidence_type") != "product_operation_performance"
        or root.get("release_version") != "2.2.2"
        or root.get("release_binding") != expected_binding
        or root.get("business_evidence") != expected_business_evidence
    ):
        failures.append("PRODUCT operation performance envelope is incomplete or drifted")

    contract = root.get("performance_contract")
    contract = contract if isinstance(contract, dict) else {}
    if (
        contract.get("datasets") != ["production", "synthetic_2x"]
        or contract.get("networks") != ["normal", "3mbps"]
        or root.get("performance_contract_sha256")
        != _canonical_object_sha256(contract)
    ):
        failures.append("PRODUCT performance contract is incomplete or drifted")

    lifecycles = root.get("performance_runtime_lifecycles")
    lifecycles = lifecycles if isinstance(lifecycles, list) else []
    expected_python = {
        **PORTABLE_PYTHON_IDENTITY,
        "path": str(Path(PORTABLE_PYTHON_IDENTITY["path"]).resolve()),
        "business_worker_count": BUSINESS_WORKER_COUNT,
    }
    working_databases: set[str] = set()
    working_database_prefix: str | None = None
    if len(lifecycles) != 12:
        failures.append("PRODUCT Business runtime lifecycle count must equal 12")
    for expected_index, raw_lifecycle in enumerate(lifecycles, start=1):
        lifecycle = raw_lifecycle if isinstance(raw_lifecycle, dict) else {}
        working_database = str(lifecycle.get("working_database") or "").strip()
        expected_suffix = f"_{expected_index:02d}"
        candidate_prefix = (
            working_database[: -len(expected_suffix)]
            if working_database.endswith(expected_suffix)
            else ""
        )
        valid_prefix = (
            candidate_prefix.startswith("costflow_semantic_")
            and re.fullmatch(r"[a-z][a-z0-9_]*", candidate_prefix) is not None
        )
        if working_database_prefix is None and valid_prefix:
            working_database_prefix = candidate_prefix
        if (
            not valid_prefix
            or candidate_prefix != working_database_prefix
            or working_database in working_databases
        ):
            failures.append(
                f"PRODUCT Business runtime database identity invalid:{expected_index}"
            )
        working_databases.add(working_database)
        expected_proof = lifecycle.get("expected_content_proof")
        before_proof = lifecycle.get("content_proof_before")
        after_proof = lifecycle.get("content_proof_after")
        try:
            validated_proof = _validated_content_proof(
                expected_proof if isinstance(expected_proof, Mapping) else {}
            )
        except EvidenceError:
            validated_proof = None
        if (
            lifecycle.get("run_index") != expected_index
            or validated_proof is None
            or before_proof != validated_proof
            or after_proof != validated_proof
            or lifecycle.get("release_database_fingerprint")
            != expected_binding.get("database_fingerprint")
            or lifecycle.get("python_runtime") != expected_python
            or lifecycle.get("business_endpoint") != BUSINESS_ENDPOINT
            or lifecycle.get("lifecycle_entered") is not True
            or lifecycle.get("lifecycle_exited") is not True
        ):
            failures.append(
                f"PRODUCT Business runtime lifecycle invalid:{expected_index}"
            )

    source_asset = root.get("source_asset")
    source_asset = source_asset if isinstance(source_asset, dict) else {}
    _source_descriptor, _source_payload, source_failures = (
        _declared_file_descriptor(
            source_asset.get("executable"),
            label="PRODUCT source asset",
        )
    )
    failures.extend(source_failures)
    if (
        source_asset.get("source_commit_binding") != "BOUND"
        or source_asset.get("usage") != "SOURCE_OPERATION_PERFORMANCE"
        or source_asset.get("commit") != expected_binding.get("commit")
        or source_asset.get("tree") != expected_binding.get("tree")
        or "signature" in source_asset
    ):
        failures.append("PRODUCT source asset binding is incomplete or drifted")

    _inventory_descriptor, inventory, inventory_failures = (
        _declared_file_descriptor(
            root.get("entry_inventory"),
            label="PRODUCT entry inventory",
            load_json=True,
        )
    )
    failures.extend(inventory_failures)
    inventory_binding = inventory.get("binding")
    expected_source = {
        "commit": expected_binding.get("commit"),
        "tree": expected_binding.get("tree"),
    }
    inventory_rows = inventory.get("operations")
    inventory_rows = inventory_rows if isinstance(inventory_rows, list) else []
    expected_operations = {
        str(row.get("operation_id") or ""): str(row.get("scenario_id") or "")
        for row in inventory_rows
        if isinstance(row, dict) and str(row.get("operation_id") or "")
    }
    if (
        inventory.get("schema")
        != "costflow.product_behavior_entry_inventory.v1"
        or inventory.get("ready") is not True
        or inventory_binding != expected_source
        or len(expected_operations) != len(inventory_rows)
        or not expected_operations
    ):
        failures.append("PRODUCT entry inventory is incomplete or drifted")

    harness = root.get("harness")
    harness = harness if isinstance(harness, dict) else {}
    real_ui_driver = (ROOT / "scripts" / "phase9_product_behavior_real_ui.py").resolve()
    expected_driver = {
        "kind": "tracked_costflow_source_runtime",
        "path": str(real_ui_driver),
        "sha256": _sha256_file(real_ui_driver),
    }
    if (
        harness.get("module") != "scripts.phase9_product_behavior_real_ui"
        or Path(str(harness.get("path") or "")).resolve() != real_ui_driver
        or harness.get("bytes") != real_ui_driver.stat().st_size
        or str(harness.get("sha256") or "").strip().lower()
        != expected_driver["sha256"]
        or Path(str(harness.get("cwd") or "")).resolve() != ROOT.resolve()
        or _HEX64.fullmatch(str(harness.get("command_sha256") or "")) is None
        or harness.get("exit_code") != 0
        or harness.get("structured_real_ui") is not True
        or root.get("runtime_binding") != expected_binding
        or root.get("driver") != expected_driver
    ):
        failures.append("PRODUCT real-UI harness proof is incomplete")

    operations = root.get("entry_operations")
    operations = operations if isinstance(operations, list) else []
    try:
        _validated, expected_summary = validate_entry_operations(
            operations,
            entry_inventory=inventory,
            contract={"performance_contract": contract},
            kind="current",
            phase="product_operation_performance",
        )
    except (EvidenceError, KeyError, TypeError, ValueError) as exc:
        failures.append(f"PRODUCT operation mapping/measurement invalid:{exc}")
        expected_summary = {}
    if root.get("entry_operation_summary") != expected_summary:
        failures.append("PRODUCT operation performance summary is incomplete")
    applicable = {
        str(row.get("resource_path") or ""): str(
            row.get("measurement_source_operation_id") or ""
        )
        for row in operations
        if isinstance(row, dict)
        and row.get("measurement_source_operation_id") is not None
    }
    sources = {
        str(row.get("operation_id") or ""): row
        for row in operations
        if isinstance(row, dict) and row.get("executed") is True
    }
    physical_count = sum(
        int(measurement.get("sample_count") or 0)
        for source in sources.values()
        for measurement in source.get("measurements", [])
        if isinstance(measurement, dict)
    )
    run_summary = root.get("performance_run_summary")
    run_summary = run_summary if isinstance(run_summary, dict) else {}
    if (
        set(applicable.values()) != set(sources)
        or any(
            measurement.get("sample_count") != 3
            or measurement.get("sample_indices") != [1, 2, 3]
            or len(measurement.get("samples") or []) != 3
            for source in sources.values()
            for measurement in source.get("measurements", [])
        )
        or run_summary.get("run_count") != 12
        or run_summary.get("mapped_operation_count") != len(expected_operations)
        or run_summary.get("measured_resource_path_count") != len(applicable)
        or run_summary.get("physical_measurement_count") != physical_count
        or physical_count != len(applicable) * 12
    ):
        failures.append("PRODUCT resource-path measurement matrix is incomplete")
    return failures


def _load_raw_performance_receipt(
    path: Path,
    *,
    label: str,
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    resolved = path.resolve(strict=False)
    if not resolved.is_file():
        return {}, {
            "path": str(resolved),
            "bytes": 0,
            "sha256": "",
        }, [f"{label} receipt is missing"]
    before = resolved.stat()
    digest = _sha256_file(resolved)
    after = resolved.stat()
    descriptor = {
        "path": str(resolved),
        "bytes": after.st_size,
        "sha256": digest,
    }
    failures: list[str] = []
    if (before.st_size, before.st_mtime_ns) != (
        after.st_size,
        after.st_mtime_ns,
    ):
        failures.append(f"{label} receipt changed while hashing")
    try:
        payload = _load_json_object(resolved)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        failures.append(f"{label} receipt is not a JSON object")
        payload = {}
    return payload, descriptor, failures


def collect_current_source_performance_evidence(
    *,
    business_scenario: Path,
    business_gate: Path,
    projection_server_evidence: Path,
    qt_client_evidence: Path,
    production_query_plan_evidence: Path,
    synthetic_2x_query_plan_evidence: Path,
    product_operation_evidence: Path,
) -> dict[str, Any]:
    """Fan in all raw source-performance collectors without running them."""
    blocking_failures: list[str] = []
    try:
        business = load_business_performance_binding(
            business_scenario,
            business_gate,
        )
    except BusinessPerformanceBindingError as exc:
        error = safe_exception_evidence("business_binding", exc)
        blocking_failures.append(
            f"business_binding:{error['stable_error_code']}"
        )
        business = {
            "binding": {},
            "business_evidence": {},
            "host_validation": {},
        }
    binding = dict(business.get("binding") or {})
    business_evidence = dict(business.get("business_evidence") or {})

    paths = {
        "projection_server": projection_server_evidence,
        "qt_client": qt_client_evidence,
        "query_plan_production": production_query_plan_evidence,
        "query_plan_synthetic_2x": synthetic_2x_query_plan_evidence,
        "product_operations": product_operation_evidence,
    }
    loaded: dict[str, dict[str, Any]] = {}
    receipt_status: dict[str, dict[str, Any]] = {}
    for label, path in paths.items():
        payload, descriptor, failures = _load_raw_performance_receipt(
            path,
            label=label,
        )
        loaded[label] = payload
        receipt_status[label] = {
            **descriptor,
            "ready": False,
            "blocking_failures": failures,
        }

    validators = {
        "projection_server": lambda: validate_projection_performance_evidence(
            loaded["projection_server"],
            expected_binding=binding,
            expected_business_evidence=business_evidence,
        ),
        "qt_client": lambda: validate_client_performance_evidence(
            loaded["qt_client"],
            expected_binding=binding,
            expected_business_evidence=business_evidence,
        ),
        "query_plan_production": lambda: validate_query_plan_performance_evidence(
            loaded["query_plan_production"],
            dataset="production",
            expected_binding=binding,
            expected_business_evidence=business_evidence,
        ),
        "query_plan_synthetic_2x": lambda: validate_query_plan_performance_evidence(
            loaded["query_plan_synthetic_2x"],
            dataset="synthetic_2x",
            expected_binding=binding,
            expected_business_evidence=business_evidence,
        ),
        "product_operations": lambda: validate_product_operation_performance_evidence(
            loaded["product_operations"],
            expected_binding=binding,
            expected_business_evidence=business_evidence,
        ),
    }
    for label, validator in validators.items():
        try:
            validation_failures = validator()
        except Exception as exc:  # fail closed on malformed raw evidence
            validation_failures = [
                f"receipt validator failed closed:{type(exc).__name__}"
            ]
        receipt_status[label]["blocking_failures"].extend(
            validation_failures
        )
        receipt_status[label]["ready"] = not receipt_status[label][
            "blocking_failures"
        ]
        blocking_failures.extend(
            f"{label}:{failure}"
            for failure in receipt_status[label]["blocking_failures"]
        )

    event_loop_contract = loaded["qt_client"].get("ui_event_loop_gap")
    event_loop_failures = validate_event_loop_contract(event_loop_contract)
    if event_loop_failures:
        receipt_status["qt_client"]["blocking_failures"].extend(
            event_loop_failures
        )
        receipt_status["qt_client"]["ready"] = False
        blocking_failures.extend(
            f"qt_client:{failure}" for failure in event_loop_failures
        )
    else:
        receipt_status["qt_client"]["event_loop_contract"] = json.loads(
            json.dumps(event_loop_contract)
        )

    return {
        "schema": CURRENT_SOURCE_PERFORMANCE_SCHEMA,
        "evidence_type": "current_source_performance",
        "release_version": "2.2.2",
        "generated_at": datetime.now(UTC).isoformat(),
        "ready": not blocking_failures,
        "binding": binding,
        "business_evidence": business_evidence,
        "business_host_validation": business.get("host_validation") or {},
        "receipts": {
            "projection_server": receipt_status["projection_server"],
            "qt_client": receipt_status["qt_client"],
            "query_plans": {
                "production": receipt_status["query_plan_production"],
                "synthetic_2x": receipt_status["query_plan_synthetic_2x"],
            },
            "product_operations": receipt_status["product_operations"],
        },
        "blocking_failures": blocking_failures,
    }


def revalidate_current_source_performance_receipts(
    payload: Mapping[str, Any],
) -> list[str]:
    """Reopen and rehash all five receipts previously validated by the fan-in."""

    root = dict(payload)
    receipts = _object(root.get("receipts"))
    query_plans = _object(receipts.get("query_plans"))
    refs = {
        "projection_server": receipts.get("projection_server"),
        "qt_client": receipts.get("qt_client"),
        "query_plan_production": query_plans.get("production"),
        "query_plan_synthetic_2x": query_plans.get("synthetic_2x"),
        "product_operations": receipts.get("product_operations"),
    }
    failures: list[str] = []
    for label, raw in refs.items():
        ref = raw if isinstance(raw, dict) else {}
        if ref.get("ready") is not True or ref.get("blocking_failures") not in (
            [],
            None,
        ):
            failures.append(f"{label} fan-in receipt was not originally GREEN")
        _actual, receipt_payload, descriptor_failures = _declared_file_descriptor(
            ref,
            label=f"{label} raw performance receipt",
            load_json=True,
        )
        failures.extend(descriptor_failures)
        if not receipt_payload:
            failures.append(f"{label} raw performance receipt is empty")
        if label == "qt_client" and receipt_payload:
            event_loop_contract = receipt_payload.get("ui_event_loop_gap")
            failures.extend(validate_event_loop_contract(event_loop_contract))
            if ref.get("event_loop_contract") != event_loop_contract:
                failures.append(
                    "qt_client fan-in event-loop contract does not match raw receipt"
                )
    return failures


def _validate_local_restore(
    payload: dict[str, Any],
    *,
    application_gate_sha256: str,
    application_gate_bytes: int,
    expected_binding: dict[str, str],
) -> list[str]:
    failures = _validate_source_binding(
        payload.get("binding"),
        expected=expected_binding,
        label="local restore",
    )
    if (
        payload.get("schema_version") != 1
        or payload.get("mode") != "apply"
        or payload.get("status") != "passed"
        or payload.get("production_touched") is not False
    ):
        failures.append("local restore is not a passed apply run with production untouched")

    dump = _object(payload.get("dump"))
    if not _matching_sha256_pair(dump, "expected_sha256", "actual_sha256"):
        failures.append("local restore dump SHA-256 is not immutable and matched")

    image = _object(payload.get("image"))
    reference = str(image.get("reference") or "")
    image_match = _IMMUTABLE_IMAGE.fullmatch(reference)
    digest = image_match.group(1) if image_match else ""
    if (
        image_match is None
        or image.get("expected_digest") != digest
        or _LOCAL_IMAGE_ID.fullmatch(str(image.get("local_image_id") or "")) is None
        or image.get("provenance_verified") is not True
        or reference not in (image.get("repo_digests") or [])
    ):
        failures.append("local restore immutable image identity is not proven")

    container = _object(payload.get("container"))
    run_id = str(container.get("run_id") or "")
    port = container.get("port")
    readiness = _object(container.get("readiness"))
    if (
        not run_id
        or container.get("name") != f"costflow-restore-{run_id}"
        or not _HEX64.fullmatch(str(container.get("id") or ""))
        or container.get("host") != "127.0.0.1"
        or type(port) is not int
        or not 1 <= port <= 65535
        or container.get("loopback_binding") != f"127.0.0.1::{port}"
        or container.get("ownership_verified") is not True
        or readiness.get("init_complete") is not True
        or readiness.get("final_server_ready") is not True
    ):
        failures.append("local restore owned disposable container is not proven")

    restore = _object(payload.get("restore"))
    least_privilege_roles = restore.get("required_login_least_privilege_roles")
    least_privilege_roles = least_privilege_roles if isinstance(least_privilege_roles, list) else []
    least_privilege_verified = any(
        isinstance(item, dict)
        and item.get("role") == "costflow_business"
        and item.get("verified") is True
        for item in least_privilege_roles
    )
    if (
        restore.get("returncode") != 0
        or restore.get("stderr_bytes") != 0
        or not least_privilege_verified
    ):
        failures.append(
            "local restore pg_restore zero-error/least-privilege LOGIN proof is incomplete"
        )

    verification = _object(payload.get("verification"))
    if (
        verification.get("status") != "passed"
        or verification.get("returncode") != 0
        or verification.get("dsn_delivery") != "environment_only"
        or verification.get("stdout_sha256") != application_gate_sha256
        or verification.get("artifact_sha256") != application_gate_sha256
        or verification.get("stdout_bytes") != application_gate_bytes
        or verification.get("artifact_bytes") != application_gate_bytes
        or application_gate_bytes <= 0
    ):
        failures.append("local restore does not bind the passed application restore gate output")

    cleanup = _object(payload.get("cleanup"))
    if cleanup.get("status") != "passed" or cleanup.get("returncode") != 0:
        failures.append("local restore cleanup is not proven")
    return failures


def _validate_expected_capture(
    payload: dict[str, Any],
    *,
    expected_binding: dict[str, str],
    expected_dump_sha256: str,
    expected_manifest_sha256: str,
) -> list[str]:
    failures: list[str] = []
    if (
        payload.get("schema_version") != 1
        or payload.get("evidence_type") != BUSINESS_RESTORE_EXPECTED_CAPTURE_SCHEMA
        or payload.get("status") != "passed"
    ):
        failures.append("expected capture is not a clean v1 pass")

    dump = _object(payload.get("dump"))
    dump_sha256 = str(dump.get("sha256") or "")
    if not _HEX64.fullmatch(dump_sha256) or dump.get("verified") is not True:
        failures.append("expected capture dump is not SHA-bound and verified")
    if dump_sha256 != expected_dump_sha256:
        failures.append("expected capture dump does not match the restored authority dump")

    identity = _object(payload.get("production_database_identity"))
    identity_expected = str(identity.get("expected_sha256") or "")
    identity_actual = str(identity.get("actual_sha256") or "")
    if (
        not _HEX64.fullmatch(identity_expected)
        or identity_actual != identity_expected
        or identity.get("verified") is not True
    ):
        failures.append("expected capture production identity is not independently proven")

    capture_spec = _object(payload.get("capture_spec"))
    capture_spec_sha256 = str(capture_spec.get("sha256") or "")
    expected_table_count = EXPECTED_BUSINESS_TABLE_MANIFEST[
        "business_table_count"
    ]
    if (
        not _HEX64.fullmatch(capture_spec_sha256)
        or capture_spec.get("business_table_count") != expected_table_count
        or capture_spec.get("business_table_manifest_sha256")
        != EXPECTED_BUSINESS_TABLE_MANIFEST["sha256"]
        or capture_spec.get("migration_last") != "043"
        or type(capture_spec.get("permission_probe_count")) is not int
        or capture_spec.get("permission_probe_count", 0) <= 0
    ):
        failures.append("expected capture migration-derived table specification is not proven")

    transaction = _object(payload.get("transaction"))
    if transaction != {
        "isolation": "repeatable read",
        "read_only": True,
        "rolled_back": True,
    }:
        failures.append("expected capture transaction is not read-only repeatable-read")

    expected_manifest = _object(payload.get("expected_manifest"))
    manifest_sha256 = str(expected_manifest.get("sha256") or "")
    if expected_manifest.get(
        "evidence_type"
    ) != "costflow.business_restore_expected.v1" or not _HEX64.fullmatch(manifest_sha256):
        failures.append("expected capture manifest is not SHA-bound")
    if manifest_sha256 != expected_manifest_sha256:
        failures.append("expected capture manifest does not match the business verifier")

    source = _object(payload.get("source"))
    expected_canonical_snapshot = (
        expected_binding.get("canonical_snapshot_sha256")
        or source.get("canonical_snapshot_sha256")
    )
    expected_source = {
        "commit": expected_binding.get("commit"),
        "tree": expected_binding.get("tree"),
        "source_archive_sha256": expected_binding.get("source_archive_sha256"),
        "canonical_snapshot_sha256": expected_canonical_snapshot,
        "active_source_count": 30_685,
    }
    if not _HEX64.fullmatch(str(expected_source["canonical_snapshot_sha256"] or "")):
        failures.append("expected capture canonical snapshot binding is missing")
    if source != expected_source:
        failures.append("expected capture source binding does not match staging binding")

    binding = _object(payload.get("binding"))
    binding_contract = {
        "dump_sha256": dump_sha256,
        "production_database_identity_sha256": identity_expected,
        "capture_spec_sha256": capture_spec_sha256,
        "expected_manifest_sha256": manifest_sha256,
        "source": expected_source,
    }
    if (
        set(binding) != {*binding_contract, "sha256"}
        or any(binding.get(key) != value for key, value in binding_contract.items())
        or binding.get("sha256") != _canonical_object_sha256(binding_contract)
    ):
        failures.append("expected capture canonical binding is incomplete or mismatched")

    summary = _object(payload.get("summary"))
    nonnegative_counts = (
        "role_count",
        "role_membership_count",
        "policy_count",
        "account_uuid_count",
        "mfa_identity_count",
    )
    if (
        summary.get("business_table_count") != expected_table_count
        or type(summary.get("permission_probe_count")) is not int
        or summary.get("permission_probe_count", 0) <= 0
        or any(
            type(summary.get(key)) is not int or summary.get(key, -1) < 0
            for key in nonnegative_counts
        )
    ):
        failures.append("expected capture terminal summary is incomplete")
    return failures


def _validate_expected_manifest(payload: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    expected_keys = {
        "schema_version",
        "evidence_type",
        "business_table_manifest",
        "business_tables",
        "roles",
        "role_memberships",
        "policies",
        "permission_probes",
        "accounts",
    }
    tables = payload.get("business_tables")
    tables = tables if isinstance(tables, list) else []
    table_names = [str(item.get("name") or "") for item in tables if isinstance(item, dict)]
    table_manifest = _object(payload.get("business_table_manifest"))
    expected_table_count = EXPECTED_BUSINESS_TABLE_MANIFEST[
        "business_table_count"
    ]
    table_contract_valid = (
        table_manifest == EXPECTED_BUSINESS_TABLE_MANIFEST
        and len(tables) == expected_table_count
        and len(table_names) == expected_table_count
        and all(table_names)
        and tuple(table_names) == EXPECTED_BUSINESS_TABLES
        and len(set(table_names)) == expected_table_count
        and all(
            isinstance(item, dict)
            and set(item)
            == {
                "name",
                "row_count",
                "content_sha256",
                "rls_enabled",
                "rls_forced",
            }
            and type(item.get("row_count")) is int
            and item.get("row_count", -1) >= 0
            and _HEX64.fullmatch(str(item.get("content_sha256") or "")) is not None
            and type(item.get("rls_enabled")) is bool
            and type(item.get("rls_forced")) is bool
            for item in tables
        )
    )
    if (
        set(payload) != expected_keys
        or payload.get("schema_version") != 1
        or payload.get("evidence_type") != "costflow.business_restore_expected.v1"
        or not table_contract_valid
        or not isinstance(payload.get("roles"), list)
        or not isinstance(payload.get("role_memberships"), list)
        or not isinstance(payload.get("policies"), dict)
        or not isinstance(payload.get("permission_probes"), list)
        or not isinstance(payload.get("accounts"), dict)
    ):
        failures.append("expected manifest is not a valid migration-derived table contract")
    return failures


def _validate_business_restore(
    payload: dict[str, Any],
    *,
    expected_manifest_sha256: str,
) -> list[str]:
    failures: list[str] = []
    if (
        payload.get("schema_version") != 2
        or payload.get("evidence_type") != BUSINESS_RESTORE_VERIFY_SCHEMA
        or payload.get("status") != "passed"
        or payload.get("failure_codes") != []
    ):
        failures.append("business verifier status is not a clean v2 pass")
    target = _object(payload.get("target"))
    if target.get("transport") != "loopback" or target.get("loopback_target_verified") is not True:
        failures.append("business verifier loopback target is not proven")
    expected_manifest = _object(payload.get("expected_manifest"))
    expected_table_count = EXPECTED_BUSINESS_TABLE_MANIFEST[
        "business_table_count"
    ]
    if (
        expected_manifest.get("evidence_type") != "costflow.business_restore_expected.v1"
        or not _HEX64.fullmatch(str(expected_manifest.get("sha256") or ""))
        or expected_manifest.get("sha256") != expected_manifest_sha256
        or expected_manifest.get("business_table_count") != expected_table_count
        or expected_manifest.get("business_table_manifest_sha256")
        != EXPECTED_BUSINESS_TABLE_MANIFEST["sha256"]
        or expected_manifest.get("migration_last") != "043"
    ):
        failures.append("business verifier expected manifest is not SHA-bound")

    tables = _object(payload.get("business_tables"))
    if (
        tables.get("expected_count") != expected_table_count
        or tables.get("actual_count") != expected_table_count
        or tables.get("identity_match") is not True
        or tables.get("counts_match") is not True
        or tables.get("content_hashes_match") is not True
        or not _matching_sha256_pair(tables, "expected_identity_sha256", "actual_identity_sha256")
        or not _matching_sha256_pair(tables, "expected_aggregate_sha256", "actual_aggregate_sha256")
    ):
        failures.append("business table hash parity is not proven for the migration manifest")

    roles = _object(payload.get("roles"))
    if (
        roles.get("verified") is not True
        or roles.get("costflow_business_login_least_privilege") is not True
        or not _matching_sha256_pair(roles, "expected_contract_sha256", "actual_contract_sha256")
    ):
        failures.append("CostFlow least-privilege LOGIN role contract is not proven")

    rls = _object(payload.get("rls"))
    if (
        rls.get("verified") is not True
        or rls.get("expected_policy_count") != rls.get("actual_policy_count")
        or not _matching_sha256_pair(
            rls,
            "expected_table_contract_sha256",
            "actual_table_contract_sha256",
        )
        or not _matching_sha256_pair(
            rls,
            "expected_policy_contract_sha256",
            "actual_policy_contract_sha256",
        )
    ):
        failures.append("CostFlow RLS/policy contract is not proven")

    accounts = _object(payload.get("accounts"))
    if (
        accounts.get("uuid_verified") is not True
        or accounts.get("mfa_verified") is not True
        or accounts.get("account_uuid_mfa_verified") is not True
        or accounts.get("expected_uuid_count") != accounts.get("actual_uuid_count")
        or accounts.get("expected_mfa_count") != accounts.get("actual_mfa_count")
        or not _matching_sha256_pair(accounts, "expected_uuid_sha256", "actual_uuid_sha256")
        or not _matching_sha256_pair(accounts, "expected_mfa_sha256", "actual_mfa_sha256")
    ):
        failures.append("CostFlow account UUID/MFA parity is not proven")

    permissions = _object(payload.get("permissions"))
    if (
        type(permissions.get("probe_count")) is not int
        or permissions.get("probe_count", 0) <= 0
        or permissions.get("verified") is not True
        or not _matching_sha256_pair(
            permissions, "expected_contract_sha256", "actual_contract_sha256"
        )
    ):
        failures.append("CostFlow permission contract is not proven")

    summary = _object(payload.get("summary"))
    required_summary = (
        "all_table_data_match",
        "costflow_roles_verified",
        "costflow_business_login_least_privilege",
        "row_security_contract_verified",
        "account_uuid_mfa_verified",
        "permissions_verified",
        "loopback_target_verified",
    )
    if (
        summary.get("business_table_count") != expected_table_count
        or summary.get("business_table_manifest_sha256")
        != EXPECTED_BUSINESS_TABLE_MANIFEST["sha256"]
        or summary.get("migration_last") != "043"
        or any(
            summary.get(field) is not True for field in required_summary
        )
    ):
        failures.append("business verifier terminal summary is incomplete")
    return failures


def _load_application_gate_child(
    raw: Any,
    *,
    artifact_dir: Path,
    label: str,
) -> tuple[dict[str, Any], str, list[str]]:
    payload, digest, actual_bytes, failures = _load_subartifact(
        raw,
        artifact_dir=artifact_dir,
        label=label,
    )
    ref = _object(raw)
    if (
        type(ref.get("bytes")) is not int
        or ref.get("bytes", 0) <= 0
        or ref.get("bytes") != actual_bytes
    ):
        failures.append(f"{label} artifact byte count mismatch")
    return payload, digest, failures


def _validate_application_restore_gate(
    payload: dict[str, Any],
    *,
    artifact_dir: Path,
    expected_binding: dict[str, str],
) -> tuple[dict[str, Any], dict[str, Any], str, list[str]]:
    failures = _validate_source_binding(
        payload.get("binding"),
        expected=expected_binding,
        label="application restore gate",
    )
    target = _object(payload.get("target"))
    target_database = str(target.get("database") or "")
    checks = _object(payload.get("checks"))
    if (
        payload.get("schema_version") != 1
        or payload.get("evidence_type") != APPLICATION_RESTORE_GATE_SCHEMA
        or payload.get("status") != "passed"
        or payload.get("ready") is not True
        or target.get("transport") != "loopback"
        or not target_database
        or target.get("same_instance") is not True
        or any(
            checks.get(key) is not True
            for key in (
                "business_verify_passed",
                "migration_rollback_succeeded",
                "migration_reapply_succeeded",
                "migration_contract_pairs_equal",
                "same_instance",
            )
        )
    ):
        failures.append("application restore gate is not a clean same-instance pass")

    artifacts = _object(payload.get("artifacts"))
    business_payload, _business_sha256, business_failures = _load_application_gate_child(
        artifacts.get("business_verify"),
        artifact_dir=artifact_dir,
        label="application restore business verifier",
    )
    migration_payload, _migration_sha256, migration_failures = _load_application_gate_child(
        artifacts.get("migration_rollback_reapply"),
        artifact_dir=artifact_dir,
        label="application restore migration rollback/reapply",
    )
    failures.extend(business_failures)
    failures.extend(migration_failures)
    return business_payload, migration_payload, target_database, failures


def _validate_migration_rollback_reapply(
    payload: dict[str, Any],
    *,
    expected_binding: dict[str, str],
    expected_database: str,
) -> list[str]:
    # This historical acceptance path must not reinterpret an 086-only proof.
    failures = _validate_source_binding(
        payload.get("binding"),
        expected=expected_binding,
        label="migration rollback/reapply",
    )
    catalog = _object(payload.get("migration_catalog"))
    versions = _object(catalog.get("versions"))
    contract_sha256 = _object(payload.get("contract_sha256"))
    target = _object(payload.get("target"))
    contract_hashes_valid = all(
        _HEX64.fullmatch(str(contract_sha256.get(key) or ""))
        for key in ("pre_apply", "pre_rollback", "post_rollback", "post_reapply")
    )
    if (
        payload.get("schema_version") != 1
        or any(key in payload for key in ("rehearsal", "current_snapshot"))
        or payload.get("evidence_type") != MIGRATION_ROLLBACK_REAPPLY_SCHEMA
        or payload.get("status") != "passed"
        or payload.get("rollback_succeeded") is not True
        or payload.get("reapply_succeeded") is not True
        or payload.get("ledger_verified") is not True
        or target.get("transport") != "loopback"
        or target.get("database") != expected_database
        or target.get("database_exact_match") is not True
        or versions
        != {"first": MIGRATION_VERSIONS[0], "last": MIGRATION_VERSIONS[-1]}
        or catalog.get("count") != len(MIGRATION_VERSIONS)
        or not _HEX64.fullmatch(str(catalog.get("sha256") or ""))
        or not contract_hashes_valid
        or contract_sha256.get("pre_apply") != contract_sha256.get("post_rollback")
        or contract_sha256.get("pre_rollback") != contract_sha256.get("post_reapply")
    ):
        failures.append("migration rollback/reapply proof is incomplete")
    return failures


def _validate_production_rollback(
    payload: dict[str, Any],
    *,
    expected_binding: dict[str, str],
    expected_production_identity_sha256: str,
) -> list[str]:
    failures = _validate_source_binding(
        payload.get("binding"),
        expected=expected_binding,
        label="production rollback",
    )
    components = payload.get("components")
    components = components if isinstance(components, list) else []
    names = [str(item.get("name") or "") for item in components if isinstance(item, dict)]
    expected_names = [
        "database",
        "service_code",
        "environment",
        "compose",
        "kong",
        "prior_feed",
        "public_8443_reopen",
    ]
    components_valid = names == expected_names and all(
        isinstance(item, dict)
        and set(item) == {"name", "bytes", "sha256"}
        and type(item.get("bytes")) is int
        and item.get("bytes", 0) > 0
        and bool(_HEX64.fullmatch(str(item.get("sha256") or "")))
        for item in components
    )
    verification = _object(payload.get("verification"))
    generated_at = str(payload.get("generated_at") or "")
    try:
        generated = datetime.fromisoformat(generated_at)
    except ValueError:
        generated = None
    generated_at_valid = (
        generated is not None
        and generated.tzinfo is not None
        and generated.utcoffset() == timedelta(0)
    )
    production_identity_sha256 = str(payload.get("production_identity_sha256") or "")
    if production_identity_sha256 != expected_production_identity_sha256:
        failures.append("production rollback production identity does not match expected capture")
    if (
        set(payload)
        != {
            "schema",
            "status",
            "release_version",
            "generated_at",
            "binding",
            "production_identity_sha256",
            "production_identity_verified",
            "rollback_ready",
            "components",
            "verification",
        }
        or payload.get("schema") != PRODUCTION_ROLLBACK_BINDING_SCHEMA
        or payload.get("status") != "ready"
        or payload.get("release_version") != "2.2.2"
        or not generated_at_valid
        or not _HEX64.fullmatch(production_identity_sha256)
        or production_identity_sha256 != expected_production_identity_sha256
        or payload.get("rollback_ready") is not True
        or payload.get("production_identity_verified") is not True
        or not components_valid
        or verification
        != {
            "commands_present": True,
            "readbacks_verified": True,
            "public_8443_reopen_verified": True,
            "production_untouched": True,
        }
    ):
        failures.append("production rollback is not ready and SHA-bound")
    return failures


def _validate_restore_machine_evidence(
    payload: dict[str, Any],
    *,
    artifact_dir: Path,
    expected_binding: dict[str, str],
) -> list[str]:
    contract = _object(payload.get("restore_contract"))
    if contract.get("schema") != APPLICATION_RESTORE_GATE_SCHEMA:
        return ["application restore contract is missing or has the wrong schema"]
    loaded: dict[str, tuple[dict[str, Any], str, int]] = {}
    failures: list[str] = []
    for key, label in (
        ("expected_manifest", "expected manifest"),
        ("expected_capture", "expected capture"),
        ("local_restore", "local restore"),
        ("application_restore_gate", "application restore gate"),
        ("production_rollback", "production rollback"),
    ):
        subpayload, digest, actual_bytes, subfailures = _load_subartifact(
            contract.get(key), artifact_dir=artifact_dir, label=label
        )
        loaded[key] = (subpayload, digest, actual_bytes)
        failures.extend(subfailures)
    gate_ref = _object(contract.get("application_restore_gate"))
    gate_path_text = str(gate_ref.get("path") or "")
    gate_artifact_dir = (
        _resolve_evidence_ref(gate_path_text, artifact_dir=artifact_dir).parent
        if gate_path_text
        else artifact_dir
    )
    business_payload, migration_payload, target_database, gate_failures = (
        _validate_application_restore_gate(
            loaded["application_restore_gate"][0],
            artifact_dir=gate_artifact_dir,
            expected_binding=expected_binding,
        )
    )
    failures.extend(gate_failures)
    local_payload = loaded["local_restore"][0]
    local_dump = _object(local_payload.get("dump"))
    expected_manifest_sha256 = loaded["expected_manifest"][1]
    failures.extend(_validate_expected_manifest(loaded["expected_manifest"][0]))
    failures.extend(
        _validate_expected_capture(
            loaded["expected_capture"][0],
            expected_binding=expected_binding,
            expected_dump_sha256=str(local_dump.get("actual_sha256") or ""),
            expected_manifest_sha256=expected_manifest_sha256,
        )
    )
    failures.extend(
        _validate_business_restore(
            business_payload,
            expected_manifest_sha256=expected_manifest_sha256,
        )
    )
    failures.extend(
        _validate_local_restore(
            local_payload,
            application_gate_sha256=loaded["application_restore_gate"][1],
            application_gate_bytes=loaded["application_restore_gate"][2],
            expected_binding=expected_binding,
        )
    )
    failures.extend(
        _validate_migration_rollback_reapply(
            migration_payload,
            expected_binding=expected_binding,
            expected_database=target_database,
        )
    )
    failures.extend(
        _validate_production_rollback(
            loaded["production_rollback"][0],
            expected_binding=expected_binding,
            expected_production_identity_sha256=str(
                _object(loaded["expected_capture"][0].get("binding")).get(
                    "production_database_identity_sha256"
                )
                or ""
            ),
        )
    )
    summary = _object(payload.get("summary"))
    required_summary = (
        "application_restore_verified",
        "production_untouched",
        "restore_zero_errors",
        "costflow_roles_verified",
        "row_security_contract_verified",
        "account_uuid_mfa_verified",
        "permissions_verified",
        "migration_rollback_reapply",
        "production_rollback_bound",
        "cleanup_verified",
    )
    if (
        summary.get("business_table_count")
        != EXPECTED_BUSINESS_TABLE_MANIFEST["business_table_count"]
        or summary.get("business_table_manifest_sha256")
        != EXPECTED_BUSINESS_TABLE_MANIFEST["sha256"]
        or summary.get("migration_last") != "043"
        or any(summary.get(field) is not True for field in required_summary)
    ):
        failures.append("application restore terminal summary is incomplete")
    return failures


def _artifact_status(
    artifacts: Any,
    *,
    artifact_dir: Path,
    machine_evidence_type: str = "",
    expected_binding: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    if not isinstance(artifacts, list) or not artifacts:
        return [], ["has no SHA-256-bound artifact"]

    status: list[dict[str, Any]] = []
    failures: list[str] = []
    for index, raw in enumerate(artifacts):
        if not isinstance(raw, dict):
            failures.append(f"artifact[{index}] is not an object")
            continue
        label = str(raw.get("label") or f"artifact[{index}]").strip()
        ref = str(raw.get("path") or "").strip()
        expected_sha256 = str(raw.get("sha256") or "").strip().lower()
        resolved = _resolve_evidence_ref(ref, artifact_dir=artifact_dir) if ref else Path()
        exists = bool(ref) and resolved.is_file()
        actual_sha256 = _sha256_file(resolved) if exists else ""
        hash_valid = bool(_HEX64.fullmatch(expected_sha256))
        matches = exists and hash_valid and actual_sha256 == expected_sha256
        status.append(
            {
                "label": label,
                "ref": ref,
                "resolved_path": str(resolved) if ref else "",
                "exists": exists,
                "expected_sha256": expected_sha256,
                "actual_sha256": actual_sha256,
                "matches": matches,
            }
        )
        if not ref:
            failures.append(f"{label} has no artifact path")
        elif not exists:
            failures.append(f"{label} artifact file is missing: {resolved}")
        if not hash_valid:
            failures.append(f"{label} does not declare a valid SHA-256")
        elif exists and not matches:
            failures.append(f"{label} SHA-256 mismatch")
        if machine_evidence_type and exists:
            machine_status: dict[str, Any] = {}
            try:
                payload = _load_json_object(resolved)
            except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
                failures.append(
                    f"{machine_evidence_type} machine evidence is not a JSON object: {exc}"
                )
            else:
                machine_binding = payload.get("binding")
                machine_binding = machine_binding if isinstance(machine_binding, dict) else {}
                machine_status = {
                    "schema": payload.get("schema"),
                    "evidence_type": payload.get("evidence_type"),
                    "release_version": payload.get("release_version"),
                    "terminal_status": payload.get("terminal_status"),
                    "ready": payload.get("ready"),
                    "binding": {
                        "commit": machine_binding.get("commit"),
                        "tree": machine_binding.get("tree"),
                        "source_archive_sha256": machine_binding.get("source_archive_sha256"),
                    },
                }
                if payload.get("schema") != STAGING_MACHINE_EVIDENCE_SCHEMA:
                    failures.append(
                        f"{machine_evidence_type} machine evidence schema must equal "
                        f"{STAGING_MACHINE_EVIDENCE_SCHEMA}"
                    )
                if payload.get("evidence_type") != machine_evidence_type:
                    failures.append(
                        f"{machine_evidence_type} machine evidence type does not match section"
                    )
                if payload.get("release_version") != "2.2.2":
                    failures.append(
                        f"{machine_evidence_type} machine evidence release_version must equal 2.2.2"
                    )
                if payload.get("terminal_status") != "passed":
                    failures.append(
                        f"{machine_evidence_type} machine evidence terminal_status must equal passed"
                    )
                if payload.get("ready") is not True:
                    failures.append(f"{machine_evidence_type} machine evidence ready is not true")
                for field in ("commit", "tree", "source_archive_sha256"):
                    expected = (expected_binding or {}).get(field)
                    if machine_binding.get(field) != expected:
                        failures.append(
                            f"{machine_evidence_type} machine evidence {field} "
                            "does not match staging binding"
                        )
                if machine_evidence_type == "restore_parity":
                    failures.extend(
                        _validate_restore_machine_evidence(
                            payload,
                            artifact_dir=resolved.parent,
                            expected_binding=expected_binding or {},
                        )
                    )
            status[-1]["machine_evidence"] = machine_status
    return status, failures


def _require_true(section: dict[str, Any], keys: tuple[str, ...]) -> list[str]:
    return [f"{key} is not true" for key in keys if section.get(key) is not True]


def _as_finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _matrix_keys(
    rows: Any,
    *,
    fields: tuple[str, ...],
    label: str,
) -> tuple[list[tuple[str, ...]], list[str]]:
    if not isinstance(rows, list) or not rows:
        return [], [f"{label} matrix is empty"]
    keys: list[tuple[str, ...]] = []
    failures: list[str] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            failures.append(f"{label}[{index}] is not an object")
            continue
        key = tuple(str(row.get(field) or "").strip() for field in fields)
        if any(not value for value in key):
            failures.append(f"{label}[{index}] has an incomplete identity")
            continue
        keys.append(key)
    if len(keys) != len(set(keys)):
        failures.append(f"{label} matrix contains duplicate identities")
    return keys, failures


def _validate_restore_parity(section: dict[str, Any]) -> list[str]:
    failures = _require_true(
        section,
        (
            "application_restore_verified",
            "production_untouched",
            "production_rollback_bound",
            "restore_zero_errors",
            "table_parity",
            "ledger_complete",
            "content_hash_parity",
            "rollback_reapply",
        ),
    )
    if (
        section.get("business_table_count")
        != EXPECTED_BUSINESS_TABLE_MANIFEST["business_table_count"]
        or section.get("business_table_manifest_sha256")
        != EXPECTED_BUSINESS_TABLE_MANIFEST["sha256"]
        or section.get("migration_last") != "043"
    ):
        failures.append(
            "business table count/hash must match the migration-derived manifest"
        )
    migrations = section.get("ledger_migrations")
    if (
        not isinstance(migrations, list)
        or not migrations
        or any(not str(item or "").strip() for item in migrations)
    ):
        failures.append("ledger_migrations must be a non-empty list")
    return failures


def _validate_views(section: dict[str, Any]) -> list[str]:
    rows = section.get("matrix")
    keys, failures = _matrix_keys(rows, fields=("view_key",), label="views")
    observed = {key[0] for key in keys}
    if observed != EXPECTED_STAGING_VIEW_KEYS:
        missing = sorted(EXPECTED_STAGING_VIEW_KEYS - observed)
        extra = sorted(observed - EXPECTED_STAGING_VIEW_KEYS)
        failures.append(f"view matrix mismatch: missing={missing}, extra={extra}")
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict):
            failures.extend(
                f"view {row.get('view_key')}: {failure}"
                for failure in _require_true(row, ("postgres_roundtrip", "passed"))
            )
    return failures


def _validate_imports(section: dict[str, Any]) -> list[str]:
    rows = section.get("matrix")
    keys, failures = _matrix_keys(rows, fields=("import_type",), label="imports")
    observed = {key[0] for key in keys}
    expected = set(EXPECTED_STAGING_IMPORT_TYPES)
    if observed != expected:
        failures.append(
            "import matrix mismatch: "
            f"missing={sorted(expected - observed)}, extra={sorted(observed - expected)}"
        )
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict):
            failures.extend(
                f"import {row.get('import_type')}: {failure}"
                for failure in _require_true(row, _IMPORT_RESULT_CHECKS)
            )
    return failures


def _validate_typed_mutations_jobs(section: dict[str, Any]) -> list[str]:
    expected_mutations, failures = _matrix_keys(
        section.get("expected_mutations"),
        fields=("operation", "entity_type"),
        label="expected_mutations",
    )
    mutations = section.get("mutations")
    observed_mutations, mutation_failures = _matrix_keys(
        mutations,
        fields=("operation", "entity_type"),
        label="mutations",
    )
    failures.extend(mutation_failures)
    if set(expected_mutations) != set(observed_mutations):
        failures.append("typed mutation results do not exactly cover expected_mutations")
    for row in mutations if isinstance(mutations, list) else []:
        if isinstance(row, dict):
            identity = f"{row.get('operation')}/{row.get('entity_type')}"
            failures.extend(
                f"mutation {identity}: {failure}"
                for failure in _require_true(row, _MUTATION_RESULT_CHECKS)
            )

    expected_jobs, expected_job_failures = _matrix_keys(
        [{"job_type": item} for item in section.get("expected_jobs", [])]
        if isinstance(section.get("expected_jobs"), list)
        else section.get("expected_jobs"),
        fields=("job_type",),
        label="expected_jobs",
    )
    failures.extend(expected_job_failures)
    jobs = section.get("jobs")
    observed_jobs, job_failures = _matrix_keys(jobs, fields=("job_type",), label="jobs")
    failures.extend(job_failures)
    if set(expected_jobs) != set(observed_jobs):
        failures.append("job results do not exactly cover expected_jobs")
    for row in jobs if isinstance(jobs, list) else []:
        if isinstance(row, dict):
            failures.extend(
                f"job {row.get('job_type')}: {failure}"
                for failure in _require_true(row, _JOB_RESULT_CHECKS)
            )
    return failures


def _validate_dual_windows(section: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    contexts = section.get("contexts")
    if not isinstance(contexts, list) or set(contexts) != {"host", "windows_sandbox"}:
        failures.append("contexts must be exactly host and windows_sandbox")
    if section.get("accounts") != 2:
        failures.append("accounts must equal 2")
    failures.extend(
        _require_true(
            section,
            (
                "isolated_caches",
                "same_scope",
                "same_revision",
                "same_content_hash",
                "sse_propagation",
                "last_event_id_reconnect",
                "missed_event_recovery",
                "reported_as_isolated_windows",
            ),
        )
    )
    return failures


def _validate_performance(section: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    datasets = section.get("datasets")
    if not isinstance(datasets, list) or set(datasets) != {"production", "synthetic_2x"}:
        failures.append("datasets must be exactly production and synthetic_2x")
    profiles = section.get("network_profiles")
    profiles = profiles if isinstance(profiles, dict) else {}
    normal = profiles.get("normal") if isinstance(profiles.get("normal"), dict) else {}
    weak = profiles.get("weak") if isinstance(profiles.get("weak"), dict) else {}
    normal_bandwidth = _as_finite_number(normal.get("bandwidth_mbps"))
    normal_rtt = _as_finite_number(normal.get("rtt_ms"))
    weak_bandwidth = _as_finite_number(weak.get("bandwidth_mbps"))
    weak_rtt = _as_finite_number(weak.get("rtt_ms"))
    if normal_bandwidth is None or normal_bandwidth < 10:
        failures.append("normal bandwidth_mbps must be at least 10")
    if normal_rtt is None or normal_rtt > 50:
        failures.append("normal rtt_ms must be at most 50")
    if weak_bandwidth is None or not 0 < weak_bandwidth <= 3:
        failures.append("weak bandwidth_mbps must be positive and at most 3")
    if weak_rtt is None or weak_rtt < 150:
        failures.append("weak rtt_ms must be at least 150")

    metrics = section.get("metrics")
    metrics = metrics if isinstance(metrics, dict) else {}
    for key, maximum in _PERFORMANCE_MAXIMA_MS.items():
        observed = _as_finite_number(metrics.get(key))
        if observed is None:
            failures.append(f"{key} is missing or not finite")
        elif observed > maximum:
            failures.append(f"{key} exceeds {maximum:g} ms: {observed:g}")
    if section.get("non_blocking") is not True:
        failures.append("non_blocking is not true")

    projection_contract = section.get("projection_contract")
    projection_contract = projection_contract if isinstance(projection_contract, dict) else {}
    for field in (
        "immutable_output",
        "input_revision_hash_bound",
        "master_data_revision_bound",
        "rules_version_bound",
        "fingerprint_idempotent_reuse",
        "stale_job_protection",
    ):
        if projection_contract.get(field) is not True:
            failures.append(f"projection_contract {field} is not true")
    fingerprints = projection_contract.get("fingerprints")
    fingerprints = fingerprints if isinstance(fingerprints, dict) else {}
    for field in ("input", "master_data", "rules", "output"):
        fingerprint = str(fingerprints.get(field) or "").strip().lower()
        if not _HEX64.fullmatch(fingerprint):
            failures.append(f"projection_contract fingerprint {field} is not a SHA-256")
    no_recompute = projection_contract.get("no_recompute_triggers")
    no_recompute = no_recompute if isinstance(no_recompute, dict) else {}
    for trigger in _PERFORMANCE_NO_RECOMPUTE_TRIGGERS:
        if no_recompute.get(trigger) is not True:
            failures.append(f"projection_contract no-recompute {trigger} is not true")
    no_recompute_events = projection_contract.get("no_recompute_events")
    no_recompute_events = no_recompute_events if isinstance(no_recompute_events, dict) else {}
    for trigger in _PERFORMANCE_NO_RECOMPUTE_TRIGGERS:
        event = no_recompute_events.get(trigger)
        event = event if isinstance(event, dict) else {}
        observed_events = event.get("observed_events")
        if (
            not isinstance(observed_events, int)
            or isinstance(observed_events, bool)
            or observed_events < 1
        ):
            failures.append(f"projection_contract no-recompute {trigger} has no observed events")
        if event.get("full_recompute_jobs") != 0:
            failures.append(f"projection_contract no-recompute {trigger} started a full recompute")
        if not _valid_sha256(event.get("evidence_sha256")):
            failures.append(
                f"projection_contract no-recompute {trigger} evidence_sha256 is not a SHA-256"
            )

    benchmark_environment = section.get("benchmark_environment")
    benchmark_environment = benchmark_environment if isinstance(benchmark_environment, dict) else {}
    if (
        _as_finite_number(benchmark_environment.get("cpu_quota_cores")) != 4
        or benchmark_environment.get("visible_cpu_cores") != 4
        or benchmark_environment.get("memory_limit_bytes")
        != FLOW_PROJECTION_MEASUREMENT_MEMORY_BYTES
    ):
        failures.append("benchmark environment effective limits must be 4 cores and 4 GiB")
    runtime_identity = str(benchmark_environment.get("runtime_identity") or "").strip()
    if not runtime_identity or not _valid_sha256(benchmark_environment.get("evidence_sha256")):
        failures.append("benchmark environment runtime identity is not SHA-bound")
    production_environment_sha = str(
        benchmark_environment.get("production_environment_sha256") or ""
    ).lower()
    synthetic_environment_sha = str(
        benchmark_environment.get("synthetic_2x_environment_sha256") or ""
    ).lower()
    if (
        not _valid_sha256(production_environment_sha)
        or synthetic_environment_sha != production_environment_sha
    ):
        failures.append("benchmark production and synthetic_2x environments do not match")
    if (
        benchmark_environment.get("same_commit") is not True
        or benchmark_environment.get("same_database_config") is not True
    ):
        failures.append("benchmark environment must use the same H and database config")

    scale_runs = section.get("scale_runs")
    scale_runs = scale_runs if isinstance(scale_runs, dict) else {}
    production = scale_runs.get("production")
    production = production if isinstance(production, dict) else {}
    if production.get("source_input_rows") != _PERFORMANCE_PRODUCTION_SOURCE_ROWS:
        failures.append(
            f"production source_input_rows must equal {_PERFORMANCE_PRODUCTION_SOURCE_ROWS}"
        )
    if production.get("active_source_rows") != _PERFORMANCE_PRODUCTION_SOURCE_ROWS:
        failures.append(
            f"production active_source_rows must equal {_PERFORMANCE_PRODUCTION_SOURCE_ROWS}"
        )
    production_existing_split_rows = production.get("existing_split_rows")
    if (
        not isinstance(production_existing_split_rows, int)
        or isinstance(production_existing_split_rows, bool)
        or production_existing_split_rows < 1
        or not _valid_sha256(production.get("existing_split_sha256"))
    ):
        failures.append(
            "production existing split inventory must bind a derived count and SHA-256"
        )
    if production.get("active_source_rows_by_source") != _PERFORMANCE_PRODUCTION_SOURCE_COUNTS:
        failures.append(
            "production source counts do not match the authoritative three-source baseline"
        )
    failures.extend(
        _validate_source_reconciliation(
            "production",
            production.get("source_reconciliation"),
            expected_counts=_PERFORMANCE_PRODUCTION_SOURCE_COUNTS,
        )
    )
    production_projection_rows = production.get("actual_projection_rows")
    production_parity_rows = _object(_object(production.get("parity")).get("rows"))
    if (
        not isinstance(production_projection_rows, int)
        or isinstance(production_projection_rows, bool)
        or production_projection_rows < 1
        or production_parity_rows.get("expected") != production_projection_rows
        or production_parity_rows.get("actual") != production_projection_rows
    ):
        failures.append(
            "production actual_projection_rows must match the frozen rebuilt projection parity"
        )
    if (
        production.get("golden_fixture_rows") != _PERFORMANCE_GOLDEN_FIXTURE_ROWS
        or production.get("golden_fixture_excluded") is not True
        or production.get("golden_fixture_cleanup_verified") is not True
    ):
        failures.append("production Golden fixture rows were not excluded and cleaned up")
    failures.extend(_validate_golden_fixture_records(production.get("golden_fixture_records")))
    failures.extend(
        _validate_current_run_fixture_cleanup(production.get("current_run_fixture_sources"))
    )
    production_elapsed = _as_finite_number(production.get("elapsed_ms"))
    if production_elapsed is None:
        failures.append("production elapsed_ms is missing or not finite")
    elif production_elapsed > 30_000:
        failures.append(f"production elapsed_ms exceeds 30000 ms: {production_elapsed:g}")
    production_measured, measured_failures = _validate_measured_runs(
        "production", production, absolute_max_ms=30_000
    )
    failures.extend(measured_failures)
    if production_measured:
        production_median = sorted(production_measured)[1]
        if production.get("elapsed_ms") != production_median:
            failures.append("production elapsed_ms must equal the measured median")
        if production.get("median_ms") != production_median:
            failures.append("production median_ms does not match measured runs")
    failures.extend(_validate_scale_parity("production", production.get("parity")))

    synthetic = scale_runs.get("synthetic_2x")
    synthetic = synthetic if isinstance(synthetic, dict) else {}
    if synthetic.get("source_input_rows") != _PERFORMANCE_PRODUCTION_SOURCE_ROWS * 2:
        failures.append(
            f"synthetic_2x source_input_rows must equal {_PERFORMANCE_PRODUCTION_SOURCE_ROWS * 2}"
        )
    if synthetic.get("active_source_rows") != _PERFORMANCE_PRODUCTION_SOURCE_ROWS * 2:
        failures.append(
            f"synthetic_2x active_source_rows must equal {_PERFORMANCE_PRODUCTION_SOURCE_ROWS * 2}"
        )
    synthetic_existing_split_rows = synthetic.get("existing_split_rows")
    if (
        not isinstance(synthetic_existing_split_rows, int)
        or isinstance(synthetic_existing_split_rows, bool)
        or not isinstance(production_existing_split_rows, int)
        or isinstance(production_existing_split_rows, bool)
        or synthetic_existing_split_rows != production_existing_split_rows * 2
        or not _valid_sha256(synthetic.get("existing_split_sha256"))
    ):
        failures.append(
            "synthetic_2x existing split inventory must bind twice the derived "
            "production count and its own SHA-256"
        )
    if synthetic.get("active_source_rows_by_source") != _PERFORMANCE_2X_SOURCE_COUNTS:
        failures.append("synthetic_2x source counts do not equal twice the production baseline")
    failures.extend(
        _validate_source_reconciliation(
            "synthetic_2x",
            synthetic.get("source_reconciliation"),
            expected_counts=_PERFORMANCE_2X_SOURCE_COUNTS,
        )
    )
    synthetic_projection_rows = synthetic.get("actual_projection_rows")
    synthetic_parity_rows = _object(_object(synthetic.get("parity")).get("rows"))
    if (
        not isinstance(synthetic_projection_rows, int)
        or isinstance(synthetic_projection_rows, bool)
        or synthetic_projection_rows < 1
        or synthetic_parity_rows.get("expected") != synthetic_projection_rows
        or synthetic_parity_rows.get("actual") != synthetic_projection_rows
    ):
        failures.append(
            "synthetic_2x actual_projection_rows must match the frozen rebuilt projection parity"
        )
    synthetic_elapsed = _as_finite_number(synthetic.get("elapsed_ms"))
    if synthetic_elapsed is None:
        failures.append("synthetic_2x elapsed_ms is missing or not finite")
    elif synthetic_elapsed > 60_000:
        failures.append(f"synthetic_2x elapsed_ms exceeds 60000 ms: {synthetic_elapsed:g}")
    synthetic_measured, measured_failures = _validate_measured_runs(
        "synthetic_2x", synthetic, absolute_max_ms=60_000
    )
    failures.extend(measured_failures)
    if synthetic_measured:
        synthetic_median = sorted(synthetic_measured)[1]
        if synthetic.get("elapsed_ms") != synthetic_median:
            failures.append("synthetic_2x elapsed_ms must equal the measured median")
        if synthetic.get("median_ms") != synthetic_median:
            failures.append("synthetic_2x median_ms does not match measured runs")
    if synthetic.get("real_distribution_preserved") is not True:
        failures.append(
            "synthetic_2x did not preserve the real source/field/project/cost-code distribution"
        )
    if synthetic.get("independent_primary_keys") is not True:
        failures.append("synthetic_2x primary keys are not independently generated")
    if synthetic.get("duplicate_key_cache_advantage") is not False:
        failures.append("synthetic_2x used a duplicate-key cache advantage")
    if production_measured and synthetic_measured:
        production_median = sorted(production_measured)[1]
        synthetic_median = sorted(synthetic_measured)[1]
        exact_ratio_value = Fraction(synthetic_median, production_median)
        ratio = float(exact_ratio_value)
        exact_ratio = f"{int(synthetic_median)}/{int(production_median)}"
        if synthetic.get("median_ratio_exact") != exact_ratio:
            failures.append("synthetic_2x median_ratio_exact does not match measured runs")
        declared_ratio = _as_finite_number(synthetic.get("median_ratio"))
        if declared_ratio is None or not math.isclose(declared_ratio, ratio, rel_tol=1e-9):
            failures.append("synthetic_2x median_ratio does not match measured runs")
        target_met = exact_ratio_value <= Fraction(22, 10)
        if synthetic.get("target_ratio_met") is not target_met:
            failures.append("synthetic_2x target_ratio_met does not match the 2.2 target")
        if exact_ratio_value > Fraction(25, 10):
            failures.append(
                "synthetic_2x median ratio exceeds release hard maximum 2.5: "
                f"{ratio:g} ({exact_ratio})"
            )
        if synthetic.get("near_linear") is not (exact_ratio_value <= Fraction(25, 10)):
            failures.append("synthetic_2x near_linear does not match the 2.5 hard maximum")
    failures.extend(_validate_scale_parity("synthetic_2x", synthetic.get("parity")))

    query_plans = section.get("query_plans")
    query_plans = query_plans if isinstance(query_plans, dict) else {}
    for dataset in ("production", "synthetic_2x"):
        dataset_plans = query_plans.get(dataset)
        dataset_plans = dataset_plans if isinstance(dataset_plans, dict) else {}
        view_rows = dataset_plans.get("views")
        view_rows = view_rows if isinstance(view_rows, list) else []
        observed_views = {
            str(row.get("view_key") or "").strip()
            for row in view_rows
            if isinstance(row, dict) and str(row.get("view_key") or "").strip()
        }
        if (
            len(view_rows) != len(EXPECTED_STAGING_VIEW_KEYS)
            or observed_views != EXPECTED_STAGING_VIEW_KEYS
        ):
            failures.append(f"{dataset} query-plan view matrix mismatch")
        for row in view_rows:
            if isinstance(row, dict) and not _query_plan_is_acceptable(row):
                failures.append(
                    f"{dataset} view {row.get('view_key')} query plan is not acceptable"
                )
        for category in ("mutation", "sse", "job"):
            if not _query_plan_is_acceptable(dataset_plans.get(category)):
                failures.append(f"{dataset} {category} query plan is not acceptable")

    projection_write = section.get("projection_write")
    projection_write = projection_write if isinstance(projection_write, dict) else {}
    method = str(projection_write.get("method") or "").strip().lower()
    if method not in {"copy", "set_based"}:
        failures.append("projection_write method must be copy or set_based")
    if projection_write.get("row_by_row_executemany") is not False:
        failures.append("projection_write row_by_row_executemany must be false")
    write_sha = str(projection_write.get("evidence_sha256") or "").strip().lower()
    if not _HEX64.fullmatch(write_sha):
        failures.append("projection_write evidence_sha256 is not a SHA-256")

    transfers = section.get("large_transfers")
    if not isinstance(transfers, list) or not transfers:
        failures.append("large_transfers has no samples")
    else:
        for index, sample in enumerate(transfers):
            if not isinstance(sample, dict):
                failures.append(f"large_transfers[{index}] is not an object")
                continue
            gzip_bytes = _as_finite_number(sample.get("gzip_bytes"))
            elapsed_ms = _as_finite_number(sample.get("elapsed_ms"))
            if gzip_bytes is None or gzip_bytes <= 0 or elapsed_ms is None or elapsed_ms < 0:
                failures.append(f"large_transfers[{index}] has invalid measurements")
                continue
            maximum_ms = 1_500.0 + gzip_bytes / (300.0 * 1024.0) * 1_000.0
            if elapsed_ms > maximum_ms:
                failures.append(
                    f"large_transfers[{index}] exceeds {maximum_ms:g} ms: {elapsed_ms:g}"
                )
    return failures


def _validate_public_tls(section: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    if section.get("urls") != EXPECTED_PUBLIC_TLS_URLS:
        failures.append("public TLS URLs do not exactly match api.costflowx.com endpoints")
    failures.extend(
        _require_true(
            section,
            (
                "system_public_ca",
                "hostname_verified",
                "certificate_expiry_monitor",
                "nginx_reload_monitor",
                "nginx_gzip",
            ),
        )
    )
    if section.get("legacy_ip_fallback") is not False:
        failures.append("legacy_ip_fallback must be false")
    if section.get("production_custom_ca") is not False:
        failures.append("production_custom_ca must be false")
    if section.get("sse_proxy_buffering") is not False:
        failures.append("sse_proxy_buffering must be false")
    return failures


def _validate_local_authority(section: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    for key in (
        "shared_business_reads",
        "shared_business_writes",
        "fallbacks",
        "outbox_rows",
        "shared_compute",
        "offline_old_data_displayed",
    ):
        if section.get(key) != 0:
            failures.append(f"{key} must equal zero")
    if section.get("offline_edit_enabled") is not False:
        failures.append("offline_edit_enabled must be false")
    if section.get("sqlite_write_guard") is not True:
        failures.append("sqlite_write_guard is not true")
    return failures


_STAGING_SECTION_VALIDATORS = {
    "restore_parity": _validate_restore_parity,
    "views": _validate_views,
    "imports": _validate_imports,
    "typed_mutations_jobs": _validate_typed_mutations_jobs,
    "dual_windows": _validate_dual_windows,
    "performance": _validate_performance,
    "public_tls": _validate_public_tls,
    "local_authority": _validate_local_authority,
}


def _evidence_status(
    refs_by_key: dict[str, list[str]], *, required: tuple[str, ...], artifact_dir: Path
) -> dict[str, list[dict[str, Any]]]:
    status: dict[str, list[dict[str, Any]]] = {}
    for key in required:
        entries: list[dict[str, Any]] = []
        for ref in refs_by_key.get(key, []):
            resolved = _resolve_evidence_ref(ref, artifact_dir=artifact_dir)
            entries.append(
                {
                    "ref": ref,
                    "resolved_path": str(resolved),
                    "exists": resolved.is_file(),
                }
            )
        status[key] = entries
    return status


def collect_acceptance_evidence(
    acceptance_type: str,
    *,
    passed_checks: set[str],
    evidence_refs: dict[str, list[str]],
    notes: dict[str, list[str]] | None = None,
    artifact_dir: Path = DEFAULT_ARTIFACT_DIR,
    operator: str = "",
) -> dict[str, Any]:
    if acceptance_type == "multi-machine":
        required = MULTI_MACHINE_CHECKS
    elif acceptance_type == "admin-workflow":
        required = ADMIN_WORKFLOW_CHECKS
    else:
        raise ValueError(f"unknown acceptance type: {acceptance_type}")

    unknown_passes = sorted(passed_checks - set(required))
    unknown_refs = sorted(set(evidence_refs) - set(required))
    evidence = _evidence_status(evidence_refs, required=required, artifact_dir=artifact_dir)

    blocking_failures: list[str] = []
    for key in required:
        if key not in passed_checks:
            blocking_failures.append(f"{key} was not explicitly marked pass")
        entries = evidence.get(key) or []
        if not entries:
            blocking_failures.append(f"{key} has no evidence reference")
        elif any(not entry["exists"] for entry in entries):
            missing = [str(entry["resolved_path"]) for entry in entries if not entry["exists"]]
            blocking_failures.append(f"{key} evidence file is missing: {', '.join(missing)}")
    for key in unknown_passes:
        blocking_failures.append(f"unknown passed check: {key}")
    for key in unknown_refs:
        blocking_failures.append(f"unknown evidence key: {key}")

    payload: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "acceptance_type": acceptance_type,
        "ready": not blocking_failures,
        "required_checks": list(required),
        "evidence_refs": {key: list(evidence_refs.get(key, [])) for key in required},
        "evidence_status": evidence,
        "notes": notes or {},
        "operator": operator,
        "blocking_failures": blocking_failures,
        "first_principles_standard": FIRST_PRINCIPLES_STANDARDS[acceptance_type],
    }
    for key in required:
        payload[key] = key in passed_checks
    return payload


def collect_staging_terminal_evidence(
    evidence_manifest_path: Path,
    *,
    expected_commit: str,
    expected_tree: str,
    expected_source_archive_sha256: str,
    artifact_dir: Path | None = None,
    operator: str = "",
) -> dict[str, Any]:
    """Validate one SHA-bound 2.2.2 terminal-staging evidence manifest."""
    manifest_path = Path(evidence_manifest_path).resolve()
    manifest = _load_json_object(manifest_path)
    evidence_root = Path(artifact_dir).resolve() if artifact_dir else manifest_path.parent
    blocking_failures: list[str] = []

    if manifest.get("schema") != STAGING_TERMINAL_SCHEMA:
        blocking_failures.append(f"schema must equal {STAGING_TERMINAL_SCHEMA}")
    if manifest.get("release_version") != "2.2.2":
        blocking_failures.append("release_version must equal 2.2.2")

    clean_expected_commit = str(expected_commit or "").strip().lower()
    clean_expected_tree = str(expected_tree or "").strip().lower()
    clean_expected_archive = str(expected_source_archive_sha256 or "").strip().lower()
    if not _HEX40.fullmatch(clean_expected_commit):
        blocking_failures.append("expected_commit is not a full lowercase Git object ID")
    if not _HEX40.fullmatch(clean_expected_tree):
        blocking_failures.append("expected_tree is not a full lowercase Git object ID")
    if not _HEX64.fullmatch(clean_expected_archive):
        blocking_failures.append("expected_source_archive_sha256 is not a valid SHA-256")

    binding = manifest.get("binding")
    binding = binding if isinstance(binding, dict) else {}
    actual_commit = str(binding.get("commit") or "").strip().lower()
    actual_tree = str(binding.get("tree") or "").strip().lower()
    binding_failures: list[str] = []
    if actual_commit != clean_expected_commit:
        binding_failures.append("commit does not match expected_commit")
    if actual_tree != clean_expected_tree:
        binding_failures.append("tree does not match expected_tree")
    source_archive = binding.get("source_archive")
    source_archive = source_archive if isinstance(source_archive, dict) else {}
    declared_archive_sha = str(source_archive.get("sha256") or "").strip().lower()
    if declared_archive_sha != clean_expected_archive:
        binding_failures.append("source archive SHA-256 does not match expected binding")
    archive_status, archive_failures = _artifact_status(
        [
            {
                "label": "source_archive",
                "path": source_archive.get("path"),
                "sha256": declared_archive_sha,
            }
        ],
        artifact_dir=evidence_root,
    )
    binding_failures.extend(archive_failures)
    blocking_failures.extend(f"binding: {item}" for item in binding_failures)

    raw_sections = manifest.get("sections")
    sections = raw_sections if isinstance(raw_sections, dict) else {}
    if not isinstance(raw_sections, dict):
        blocking_failures.append("sections must be an object")
    missing_sections = sorted(set(STAGING_TERMINAL_SECTIONS) - set(sections))
    unknown_sections = sorted(set(sections) - set(STAGING_TERMINAL_SECTIONS))
    if missing_sections:
        blocking_failures.append(f"missing staging sections: {missing_sections}")
    if unknown_sections:
        blocking_failures.append(f"unknown staging sections: {unknown_sections}")

    section_status: dict[str, dict[str, Any]] = {}
    for name in STAGING_TERMINAL_SECTIONS:
        raw_section = sections.get(name)
        section = raw_section if isinstance(raw_section, dict) else {}
        failures: list[str] = []
        if not isinstance(raw_section, dict):
            failures.append("section is missing or not an object")
        if section.get("passed") is not True:
            failures.append("section was not explicitly marked pass")
        artifacts, artifact_failures = _artifact_status(
            section.get("artifacts"),
            artifact_dir=evidence_root,
            machine_evidence_type=name,
            expected_binding={
                "commit": clean_expected_commit,
                "tree": clean_expected_tree,
                "source_archive_sha256": clean_expected_archive,
            },
        )
        failures.extend(artifact_failures)
        failures.extend(_STAGING_SECTION_VALIDATORS[name](section))
        section_status[name] = {
            "ready": not failures,
            "artifact_status": artifacts,
            "blocking_failures": failures,
        }
        if name == "performance":
            section_status[name]["performance_summary"] = _performance_ratio_summary(
                section,
                blocking_failures=failures,
            )
        blocking_failures.extend(f"{name}: {item}" for item in failures)

    return {
        "schema": STAGING_TERMINAL_SCHEMA,
        "generated_at": datetime.now(UTC).isoformat(),
        "acceptance_type": "staging-terminal",
        "release_version": "2.2.2",
        "ready": not blocking_failures,
        "required_sections": list(STAGING_TERMINAL_SECTIONS),
        "binding": {
            "commit": actual_commit,
            "tree": actual_tree,
            "source_archive_sha256": declared_archive_sha,
            "source_archive_status": archive_status,
            "matches_expected": not binding_failures,
        },
        "evidence_manifest_path": str(manifest_path),
        "evidence_manifest_sha256": _sha256_file(manifest_path),
        "section_status": section_status,
        "operator": operator,
        "blocking_failures": blocking_failures,
        "first_principles_standard": STAGING_FIRST_PRINCIPLES_STANDARD,
    }


def collect_staging_performance_evidence(
    evidence_manifest_path: Path,
    *,
    expected_commit: str,
    expected_tree: str,
    expected_source_archive_sha256: str,
    operator: str = "",
) -> dict[str, Any]:
    """Validate one exact-H machine-produced staging performance artifact."""
    manifest_path = Path(evidence_manifest_path).resolve()
    manifest = _load_json_object(manifest_path)
    expected_binding = {
        "commit": str(expected_commit or "").strip().lower(),
        "tree": str(expected_tree or "").strip().lower(),
        "source_archive_sha256": str(expected_source_archive_sha256 or "").strip().lower(),
    }
    failures: list[str] = []
    if manifest.get("schema") != STAGING_MACHINE_EVIDENCE_SCHEMA:
        failures.append(f"schema must equal {STAGING_MACHINE_EVIDENCE_SCHEMA}")
    if manifest.get("evidence_type") != "performance":
        failures.append("evidence_type must equal performance")
    if manifest.get("release_version") != "2.2.2":
        failures.append("release_version must equal 2.2.2")
    if manifest.get("terminal_status") != "passed" or manifest.get("ready") is not True:
        failures.append("performance machine evidence is not a terminal pass")
    if not _HEX40.fullmatch(expected_binding["commit"]):
        failures.append("expected_commit is not a full lowercase Git object ID")
    if not _HEX40.fullmatch(expected_binding["tree"]):
        failures.append("expected_tree is not a full lowercase Git object ID")
    if not _HEX64.fullmatch(expected_binding["source_archive_sha256"]):
        failures.append("expected_source_archive_sha256 is not a valid SHA-256")
    failures.extend(
        _validate_source_binding(
            manifest.get("binding"),
            expected=expected_binding,
            label="staging performance",
        )
    )
    performance = manifest.get("performance")
    performance = performance if isinstance(performance, dict) else {}
    if not isinstance(manifest.get("performance"), dict):
        failures.append("performance payload is missing or not an object")
    if performance.get("passed") is not True:
        failures.append("performance was not explicitly marked pass")
    failures.extend(_validate_performance(performance))
    binding = _object(manifest.get("binding"))
    return {
        "schema": STAGING_MACHINE_EVIDENCE_SCHEMA,
        "generated_at": datetime.now(UTC).isoformat(),
        "acceptance_type": "staging-performance",
        "release_version": "2.2.2",
        "ready": not failures,
        "binding": {
            "commit": binding.get("commit"),
            "tree": binding.get("tree"),
            "source_archive_sha256": binding.get("source_archive_sha256"),
            "matches_expected": not _validate_source_binding(
                manifest.get("binding"),
                expected=expected_binding,
                label="staging performance",
            ),
        },
        "evidence_manifest_path": str(manifest_path),
        "evidence_manifest_sha256": _sha256_file(manifest_path),
        "performance_summary": _performance_ratio_summary(
            performance,
            blocking_failures=failures,
        ),
        "operator": operator,
        "blocking_failures": failures,
    }


def collect_staging_query_plan_evidence(
    *,
    dataset: str,
    dsn_env: str,
    business_scenario: Path,
    business_gate: Path,
    connection_factory: Any | None = None,
    git_output: Any | None = None,
) -> dict[str, Any]:
    """Sample real staging read paths without accepting a DSN on the command line."""
    if dataset not in {"production", "synthetic_2x"}:
        raise ValueError("dataset must be production or synthetic_2x")
    clean_env = str(dsn_env or "").strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", clean_env):
        raise ValueError("dsn_env must be an environment-variable name")
    dsn = str(os.environ.get(clean_env) or "").strip()
    if not dsn:
        raise ValueError(f"{clean_env} is not configured")
    parsed = urlsplit(dsn)
    if parsed.scheme not in {"postgres", "postgresql"} or unquote(parsed.path) != (
        "/costflow_staging"
    ):
        raise ValueError("query-plan sampler requires the exact costflow_staging database")
    business = load_business_performance_binding(
        business_scenario,
        business_gate,
    )
    clean_binding = dict(business["binding"])
    business_evidence = dict(business["business_evidence"])
    run_git = git_output or (
        lambda argv: subprocess.check_output(argv, cwd=ROOT, text=True)
    )
    try:
        checkout_commit = str(run_git(["git", "rev-parse", "HEAD"])).strip()
        checkout_tree = str(run_git(["git", "rev-parse", "HEAD^{tree}"])).strip()
        checkout_dirty = str(
            run_git(["git", "status", "--porcelain", "--untracked-files=all"])
        ).strip()
    except Exception as exc:
        raise ValueError(f"query-plan source checkout is unavailable: {exc}") from exc
    if (
        checkout_commit != clean_binding["commit"]
        or checkout_tree != clean_binding["tree"]
    ):
        raise ValueError("query-plan source checkout does not match exact H/tree")
    if checkout_dirty:
        raise ValueError("query-plan source checkout is not clean")

    if connection_factory is None:
        from psycopg import connect
        from psycopg.rows import dict_row

        def _connect(value: str) -> Any:
            return connect(value, row_factory=dict_row)

        connection_factory = _connect
    connection = connection_factory(dsn)
    try:
        connection.execute("set local statement_timeout = '60s'")
        database_row = connection.execute("select current_database() as database_name").fetchone()
        database_name = (
            database_row.get("database_name") if isinstance(database_row, dict) else database_row[0]
        )
        if database_name != "costflow_staging":
            raise ValueError("connected database is not costflow_staging")
        project_rows = connection.execute(
            "select project.project_id from cloud_project_master project "
            "join business_flow_projection_leaf_rows leaf "
            "on leaf.org_id=project.org_id and leaf.recognized_project_id=project.project_id "
            "and leaf.is_leaf=true "
            "where project.org_id=%s and coalesce(project.is_deleted,0)=0 "
            "group by project.project_id "
            "order by count(*) desc,project.project_id limit 1",
            ("local",),
        ).fetchall()
        project_ids = tuple(
            str(row.get("project_id") if isinstance(row, dict) else row[0]).strip()
            for row in project_rows
            if str(row.get("project_id") if isinstance(row, dict) else row[0]).strip()
        )
        if not project_ids:
            raise ValueError("staging query-plan sampling found no active projects")
        runner = _PostgresExplainRunner(connection)
        from business_api.postgres_read_models import PostgresReadModelProvider

        provider = PostgresReadModelProvider(
            dsn,
            org_id="local",
            query_runner=runner,
        )
        query_plans = sample_staging_query_plans(
            provider,
            runner,
            project_ids=project_ids,
        )
    finally:
        connection.rollback()
        connection.close()
    return {
        "schema": STAGING_QUERY_PLAN_SCHEMA,
        "release_version": "2.2.2",
        "generated_at": datetime.now(UTC).isoformat(),
        "dataset": dataset,
        "binding": clean_binding,
        "business_evidence": business_evidence,
        "target": {
            "database": "costflow_staging",
            "dsn_env": clean_env,
            "rollback_verified": True,
            "production_mutation": False,
        },
        "query_plans": query_plans,
        "ready": all(
            _query_plan_is_acceptable(item)
            for item in (
                *query_plans["views"],
                query_plans["mutation"],
                query_plans["sse"],
                query_plans["job"],
            )
        ),
    }


def _add_common_args(parser: argparse.ArgumentParser, *, choices: tuple[str, ...]) -> None:
    parser.add_argument("--artifact-dir", type=Path, default=DEFAULT_ARTIFACT_DIR)
    parser.add_argument("--timestamp", default=_utc_stamp())
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--operator", default="")
    parser.add_argument(
        "--pass-check",
        action="append",
        choices=choices,
        default=[],
        help="Required acceptance check to mark as passed. Repeat for each check.",
    )
    parser.add_argument(
        "--evidence",
        action="append",
        default=[],
        metavar="KEY=PATH",
        help="Local evidence file for a check. Relative paths resolve from artifact-dir.",
    )
    parser.add_argument(
        "--note",
        action="append",
        default=[],
        metavar="KEY=TEXT",
        help="Optional operator note for a check.",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="acceptance_type", required=True)

    multi = subparsers.add_parser("multi-machine")
    _add_common_args(multi, choices=MULTI_MACHINE_CHECKS)

    admin = subparsers.add_parser("admin-workflow")
    _add_common_args(admin, choices=ADMIN_WORKFLOW_CHECKS)

    staging = subparsers.add_parser("staging-terminal")
    staging.add_argument("--evidence-manifest", type=Path, required=True)
    staging.add_argument("--expected-commit", required=True)
    staging.add_argument("--expected-tree", required=True)
    staging.add_argument("--expected-source-archive-sha256", required=True)
    staging.add_argument("--artifact-dir", type=Path)
    staging.add_argument("--timestamp", default=_utc_stamp())
    staging.add_argument("--json-out", type=Path)
    staging.add_argument("--operator", default="")

    performance = subparsers.add_parser("staging-performance")
    performance.add_argument("--evidence-manifest", type=Path, required=True)
    performance.add_argument("--expected-commit", required=True)
    performance.add_argument("--expected-tree", required=True)
    performance.add_argument("--expected-source-archive-sha256", required=True)
    performance.add_argument("--timestamp", default=_utc_stamp())
    performance.add_argument("--json-out", type=Path)
    performance.add_argument("--operator", default="")

    source_performance = subparsers.add_parser("current-source-performance")
    source_performance.add_argument("--business-scenario", type=Path, required=True)
    source_performance.add_argument("--business-gate", type=Path, required=True)
    source_performance.add_argument(
        "--projection-server-evidence",
        type=Path,
        required=True,
    )
    source_performance.add_argument("--qt-client-evidence", type=Path, required=True)
    source_performance.add_argument(
        "--production-query-plan-evidence",
        type=Path,
        required=True,
    )
    source_performance.add_argument(
        "--synthetic-2x-query-plan-evidence",
        type=Path,
        required=True,
    )
    source_performance.add_argument(
        "--product-operation-evidence",
        type=Path,
        required=True,
    )
    source_performance.add_argument("--json-out", type=Path, required=True)

    query_plans = subparsers.add_parser("staging-query-plans")
    query_plans.add_argument("--dataset", choices=("production", "synthetic_2x"), required=True)
    query_plans.add_argument("--dsn-env", default=DEFAULT_STAGING_PERFORMANCE_DSN_ENV)
    query_plans.add_argument("--business-scenario", type=Path, required=True)
    query_plans.add_argument("--business-gate", type=Path, required=True)
    query_plans.add_argument("--json-out", type=Path, required=True)

    args = parser.parse_args(argv)
    if args.acceptance_type == "staging-terminal":
        payload = collect_staging_terminal_evidence(
            args.evidence_manifest,
            expected_commit=args.expected_commit,
            expected_tree=args.expected_tree,
            expected_source_archive_sha256=args.expected_source_archive_sha256,
            artifact_dir=args.artifact_dir,
            operator=args.operator,
        )
        out = args.json_out or args.evidence_manifest.parent / (
            f"phase9_staging_terminal_evidence_{args.timestamp}.json"
        )
        _write_json(out, payload)
        print(out)
        return 0 if payload["ready"] else 2
    if args.acceptance_type == "staging-performance":
        payload = collect_staging_performance_evidence(
            args.evidence_manifest,
            expected_commit=args.expected_commit,
            expected_tree=args.expected_tree,
            expected_source_archive_sha256=args.expected_source_archive_sha256,
            operator=args.operator,
        )
        out = args.json_out or args.evidence_manifest.parent / (
            f"phase9_staging_performance_evidence_{args.timestamp}.json"
        )
        _write_json(out, payload)
        print(out)
        return 0 if payload["ready"] else 2
    if args.acceptance_type == "current-source-performance":
        if args.json_out.exists():
            parser.error(
                "current-source-performance --json-out must not already exist: "
                f"{args.json_out}"
            )
        payload = collect_current_source_performance_evidence(
            business_scenario=args.business_scenario,
            business_gate=args.business_gate,
            projection_server_evidence=args.projection_server_evidence,
            qt_client_evidence=args.qt_client_evidence,
            production_query_plan_evidence=args.production_query_plan_evidence,
            synthetic_2x_query_plan_evidence=args.synthetic_2x_query_plan_evidence,
            product_operation_evidence=args.product_operation_evidence,
        )
        _write_json(args.json_out, payload)
        print(args.json_out)
        return 0 if payload["ready"] else 2
    if args.acceptance_type == "staging-query-plans":
        if args.json_out.exists():
            parser.error(
                "staging-query-plans --json-out must not already exist: "
                f"{args.json_out}"
            )
        try:
            payload = collect_staging_query_plan_evidence(
                dataset=args.dataset,
                dsn_env=args.dsn_env,
                business_scenario=args.business_scenario,
                business_gate=args.business_gate,
            )
        except (
            BusinessPerformanceBindingError,
            OSError,
            RuntimeError,
            ValueError,
        ) as exc:
            error = safe_exception_evidence(
                f"query_plan_{args.dataset}",
                exc,
            )
            payload = {
                "schema": STAGING_QUERY_PLAN_SCHEMA,
                "evidence_type": "query_plans",
                "dataset": args.dataset,
                "ready": False,
                "execution_failure": {
                    "stage": "query_plan_collection",
                    "id": args.dataset,
                    "exception": error,
                },
                "blocking_failures": [
                    f"query_plan_{args.dataset}:{error['stable_error_code']}"
                ],
            }
            _write_json(args.json_out, payload)
            print(args.json_out)
            return 2
        _write_json(args.json_out, payload)
        print(args.json_out)
        return 0 if payload["ready"] else 2

    try:
        refs = _parse_key_value(args.evidence, option_name="--evidence")
        notes = _parse_key_value(args.note, option_name="--note")
    except ValueError as exc:
        parser.error(str(exc))

    payload = collect_acceptance_evidence(
        args.acceptance_type,
        passed_checks=set(args.pass_check),
        evidence_refs=refs,
        notes=notes,
        artifact_dir=args.artifact_dir,
        operator=args.operator,
    )
    prefix = (
        "phase9_multi_machine_acceptance"
        if args.acceptance_type == "multi-machine"
        else "phase9_admin_workflow_acceptance"
    )
    out = args.json_out or args.artifact_dir / f"{prefix}_{args.timestamp}.json"
    _write_json(out, payload)
    print(out)
    return 0 if payload["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

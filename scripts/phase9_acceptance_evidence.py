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
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

DEFAULT_ARTIFACT_DIR = (
    Path(__file__).resolve().parents[1]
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
APPLICATION_RESTORE_GATE_SCHEMA = "costflow.application_restore_gate.v1"
BUSINESS_RESTORE_VERIFY_SCHEMA = "costflow.business_restore_verify.v2"
BUSINESS_RESTORE_EXPECTED_CAPTURE_SCHEMA = (
    "costflow.business_restore_expected_capture.v1"
)
MIGRATION_ROLLBACK_REAPPLY_SCHEMA = "costflow.migration_rollback_reapply.v1"
PRODUCTION_ROLLBACK_BINDING_SCHEMA = "costflow.production_rollback_binding.v1"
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
        "worker_roster",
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
    "worker_roster",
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
    "hot_view_p95_ms": 1_000.0,
    "cold_view_p95_ms": 3_000.0,
    "cold_view_max_ms": 5_000.0,
    "cell_pending_max_ms": 100.0,
    "cell_confirm_p95_ms": 2_000.0,
    "cell_confirm_max_ms": 5_000.0,
    "propagation_normal_p95_ms": 1_000.0,
    "propagation_weak_p95_ms": 2_000.0,
    "propagation_weak_max_ms": 5_000.0,
    "incremental_recalc_p95_ms": 2_000.0,
    "incremental_recalc_max_ms": 5_000.0,
    "task_progress_interval_max_ms": 500.0,
    "task_cancel_max_ms": 1_000.0,
    "task_ui_gap_max_ms": 150.0,
    "server_query_500_p95_ms": 300.0,
    "server_query_500_max_ms": 1_000.0,
}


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
    least_privilege_roles = (
        least_privilege_roles if isinstance(least_privilege_roles, list) else []
    )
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
        failures.append(
            "local restore does not bind the passed application restore gate output"
        )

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
        or payload.get("evidence_type")
        != BUSINESS_RESTORE_EXPECTED_CAPTURE_SCHEMA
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
    if (
        not _HEX64.fullmatch(capture_spec_sha256)
        or capture_spec.get("business_table_count") != 43
        or capture_spec.get("permission_probe_count") != 303
    ):
        failures.append("expected capture immutable 43-table specification is not proven")

    transaction = _object(payload.get("transaction"))
    if transaction != {
        "isolation": "repeatable read",
        "read_only": True,
        "rolled_back": True,
    }:
        failures.append("expected capture transaction is not read-only repeatable-read")

    expected_manifest = _object(payload.get("expected_manifest"))
    manifest_sha256 = str(expected_manifest.get("sha256") or "")
    if (
        expected_manifest.get("evidence_type")
        != "costflow.business_restore_expected.v1"
        or not _HEX64.fullmatch(manifest_sha256)
    ):
        failures.append("expected capture manifest is not SHA-bound")
    if manifest_sha256 != expected_manifest_sha256:
        failures.append("expected capture manifest does not match the business verifier")

    expected_source = {
        "commit": expected_binding.get("commit"),
        "tree": expected_binding.get("tree"),
        "source_archive_sha256": expected_binding.get("source_archive_sha256"),
    }
    source = _object(payload.get("source"))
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
        summary.get("business_table_count") != 43
        or summary.get("permission_probe_count") != 303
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
        "business_tables",
        "roles",
        "role_memberships",
        "policies",
        "permission_probes",
        "accounts",
    }
    tables = payload.get("business_tables")
    tables = tables if isinstance(tables, list) else []
    table_names = [
        str(item.get("name") or "") for item in tables if isinstance(item, dict)
    ]
    table_contract_valid = (
        len(tables) == 43
        and len(table_names) == 43
        and all(table_names)
        and len(set(table_names)) == 43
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
            and _HEX64.fullmatch(str(item.get("content_sha256") or ""))
            is not None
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
        failures.append("expected manifest is not a valid exact 43-table contract")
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
    if (
        target.get("transport") != "loopback"
        or target.get("loopback_target_verified") is not True
    ):
        failures.append("business verifier loopback target is not proven")
    expected_manifest = _object(payload.get("expected_manifest"))
    if (
        expected_manifest.get("evidence_type")
        != "costflow.business_restore_expected.v1"
        or not _HEX64.fullmatch(str(expected_manifest.get("sha256") or ""))
        or expected_manifest.get("sha256") != expected_manifest_sha256
    ):
        failures.append("business verifier expected manifest is not SHA-bound")

    tables = _object(payload.get("business_tables"))
    if (
        tables.get("expected_count") != 43
        or tables.get("actual_count") != 43
        or tables.get("identity_match") is not True
        or tables.get("counts_match") is not True
        or tables.get("content_hashes_match") is not True
        or not _matching_sha256_pair(
            tables, "expected_identity_sha256", "actual_identity_sha256"
        )
        or not _matching_sha256_pair(
            tables, "expected_aggregate_sha256", "actual_aggregate_sha256"
        )
    ):
        failures.append("business table hash parity is not proven for exactly 43 tables")

    roles = _object(payload.get("roles"))
    if (
        roles.get("verified") is not True
        or roles.get("costflow_business_login_least_privilege") is not True
        or not _matching_sha256_pair(
            roles, "expected_contract_sha256", "actual_contract_sha256"
        )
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
        or not _matching_sha256_pair(
            accounts, "expected_uuid_sha256", "actual_uuid_sha256"
        )
        or not _matching_sha256_pair(
            accounts, "expected_mfa_sha256", "actual_mfa_sha256"
        )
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
    if summary.get("business_table_count") != 43 or any(
        summary.get(field) is not True for field in required_summary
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
    business_payload, _business_sha256, business_failures = (
        _load_application_gate_child(
            artifacts.get("business_verify"),
            artifact_dir=artifact_dir,
            label="application restore business verifier",
        )
    )
    migration_payload, _migration_sha256, migration_failures = (
        _load_application_gate_child(
            artifacts.get("migration_rollback_reapply"),
            artifact_dir=artifact_dir,
            label="application restore migration rollback/reapply",
        )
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
        or payload.get("evidence_type") != MIGRATION_ROLLBACK_REAPPLY_SCHEMA
        or payload.get("status") != "passed"
        or payload.get("rollback_succeeded") is not True
        or payload.get("reapply_succeeded") is not True
        or payload.get("ledger_verified") is not True
        or target.get("transport") != "loopback"
        or target.get("database") != expected_database
        or target.get("database_exact_match") is not True
        or versions != {"first": "013", "last": "031"}
        or catalog.get("count") != 19
        or not _HEX64.fullmatch(str(catalog.get("sha256") or ""))
        or not contract_hashes_valid
        or contract_sha256.get("pre_apply") != contract_sha256.get("post_rollback")
        or contract_sha256.get("pre_rollback")
        != contract_sha256.get("post_reapply")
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
    components_valid = (
        names == expected_names
        and all(
            isinstance(item, dict)
            and set(item) == {"name", "bytes", "sha256"}
            and type(item.get("bytes")) is int
            and item.get("bytes", 0) > 0
            and bool(_HEX64.fullmatch(str(item.get("sha256") or "")))
            for item in components
        )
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
    production_identity_sha256 = str(
        payload.get("production_identity_sha256") or ""
    )
    if production_identity_sha256 != expected_production_identity_sha256:
        failures.append(
            "production rollback production identity does not match expected capture"
        )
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
    if summary.get("business_table_count") != 43 or any(
        summary.get(field) is not True for field in required_summary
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
                        "source_archive_sha256": machine_binding.get(
                            "source_archive_sha256"
                        ),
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
                    failures.append(
                        f"{machine_evidence_type} machine evidence ready is not true"
                    )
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
    if section.get("business_table_count") != 43:
        failures.append("business_table_count must equal 43")
    migrations = section.get("ledger_migrations")
    if not isinstance(migrations, list) or not migrations or any(
        not str(item or "").strip() for item in migrations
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
            missing = [
                str(entry["resolved_path"]) for entry in entries if not entry["exists"]
            ]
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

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
from datetime import UTC, datetime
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

"""Build a Phase 9 cutover packet from current planning artifacts plus operator refs."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PLAN_DIR = ROOT / ".planning" / "2026-07-07-cloud-deploy-cutover"
SUPPORTED_TOPOLOGIES = ("shared-prod-db", "isolated-prod-db")
REQUIRED_DATA_EXCEPTION_DECISIONS = (
    "sync_queue",
    "conflict_log",
    "contract_ledger_line_orphans",
)


@dataclass(frozen=True)
class ArtifactCheck:
    name: str
    required: bool
    path: str
    exists: bool
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DataExceptionDecision:
    key: str
    approved: bool
    decision: str
    reason: str
    evidence_ref: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Phase9CutoverPacket:
    generated_at: str
    plan_dir: str
    topology_selected: bool
    topology_hint: str
    foundation_ready: bool
    topology_artifacts_ready: bool
    apply_chain_ready: bool
    migration_evidence_ready: bool
    data_authority_audit_ready: bool
    data_exception_decisions_ready: bool
    production_replace_ready: bool
    rollback_ready: bool
    release_sanity_gate_ready: bool
    release_ready: bool
    acceptance_ready: bool
    clean_machine_waiver_active: bool
    clean_machine_waiver_ref: str
    pre_promote_ready: bool
    pre_promote_gaps: tuple[str, ...]
    packet_ready: bool
    operator_gaps: tuple[str, ...]
    missing_required_artifacts: tuple[str, ...]
    artifact_checks: tuple[ArtifactCheck, ...]
    data_exception_decisions: tuple[DataExceptionDecision, ...]
    main_local_db_backup_path: str
    server_postgres_backup_ref: str
    prod_schema_apply_ref: str
    shadow_import_verify_ref: str
    production_import_dry_run_ref: str
    production_import_apply_ref: str
    production_rowcount_verify_ref: str
    data_authority_audit_ref: str
    data_exception_decision_ref: str
    staging_client_version: str
    staging_client_package_ref: str
    staging_update_download_ref: str
    staging_release_ready: bool
    release_sanity_gate_ref: str
    released_client_version: str
    released_client_package_ref: str
    readonly_fallback_client_ref: str
    staging_smoke_ref: str
    production_smoke_ref: str
    remote_acceptance_ref: str
    vm_reference: str
    remote_user_contact: str

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["artifact_checks"] = [item.to_dict() for item in self.artifact_checks]
        payload["data_exception_decisions"] = [
            item.to_dict() for item in self.data_exception_decisions
        ]
        return payload


def _artifact_summary(path: Path) -> str:
    if not path.exists():
        return "missing"
    if path.suffix.lower() != ".json":
        return "present"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "present"
    for key in ("ready", "packet_ready", "mode", "target", "topology"):
        value = payload.get(key)
        if value not in (None, ""):
            return f"{key}={value}"
    report = payload.get("report")
    if isinstance(report, dict):
        for key in ("ready", "topology"):
            value = report.get(key)
            if value not in (None, ""):
                return f"report.{key}={value}"
    return "present"


def _artifact(name: str, path: Path, *, required: bool) -> ArtifactCheck:
    return ArtifactCheck(
        name=name,
        required=required,
        path=str(path),
        exists=path.exists(),
        summary=_artifact_summary(path),
    )


def _detect_topology_hint(plan_dir: Path) -> str:
    artifacts_dir = plan_dir / "artifacts"
    if not artifacts_dir.exists():
        return ""
    for topology in SUPPORTED_TOPOLOGIES:
        if any(artifacts_dir.glob(f"*{topology}*")):
            return topology
    return ""


def _build_artifact_checks(plan_dir: Path, *, topology_hint: str) -> tuple[ArtifactCheck, ...]:
    artifacts_dir = plan_dir / "artifacts"
    checks: list[ArtifactCheck] = [
        _artifact("task_plan", plan_dir / "task_plan.md", required=True),
        _artifact("findings", plan_dir / "findings.md", required=True),
        _artifact("progress", plan_dir / "progress.md", required=True),
        _artifact("evidence_index", plan_dir / "evidence_index.md", required=True),
        _artifact("topology_decision", plan_dir / "postgres_topology_decision.md", required=True),
        _artifact("local_preflight", artifacts_dir / "phase9_preflight_local.json", required=True),
        _artifact("remote_preflight", artifacts_dir / "phase9_preflight_remote.json", required=True),
        _artifact("postgres_inspect", artifacts_dir / "phase9_postgres_prepare_inspect.json", required=True),
        _artifact(
            "postgres_shared_dry_run",
            artifacts_dir / "phase9_postgres_prepare_shared_prod.json",
            required=True,
        ),
        _artifact(
            "postgres_isolated_dry_run",
            artifacts_dir / "phase9_postgres_prepare_isolated_prod.json",
            required=True,
        ),
        _artifact(
            "shared_after_topology_dry_run",
            artifacts_dir / "phase9_after_topology_shared-prod-db_dry_run.json",
            required=False,
        ),
    ]
    for topology in SUPPORTED_TOPOLOGIES:
        checks.extend(
            [
                _artifact(
                    f"{topology}_postgres_apply",
                    artifacts_dir / f"phase9_postgres_prepare_{topology}_apply.json",
                    required=False,
                ),
                _artifact(
                    f"{topology}_remote_preflight_after_apply",
                    artifacts_dir / f"phase9_preflight_remote_after_{topology}_apply.json",
                    required=False,
                ),
                _artifact(
                    f"{topology}_business_api_deploy_apply",
                    artifacts_dir / f"phase9_business_api_deploy_{topology}_apply.json",
                    required=False,
                ),
                _artifact(
                    f"{topology}_after_topology_apply",
                    artifacts_dir / f"phase9_after_topology_{topology}_apply.json",
                    required=False,
                ),
            ]
        )
    if topology_hint == "shared-prod-db":
        checks.extend(
            [
                _artifact(
                    "shared-prod-db_current_postgres_apply",
                    plan_dir / "phase9_postgres_prepare_shared_prod_apply_success_candidate.json",
                    required=False,
                ),
                _artifact(
                    "shared-prod-db_current_business_api_deploy_apply",
                    plan_dir / "phase9_business_api_deploy_staging_apply_after_read_model_fix.json",
                    required=False,
                ),
                _artifact(
                    "shared-prod-db_current_remote_preflight_after_prod_sql",
                    artifacts_dir / "phase9_preflight_remote_after_prod_sql_001_008.json",
                    required=False,
                ),
            ]
        )
    return tuple(checks)


def _load_data_exception_decisions(path_value: str) -> tuple[tuple[DataExceptionDecision, ...], tuple[str, ...]]:
    path_value = str(path_value or "").strip()
    if not path_value:
        return (), tuple(
            f"data exception decision missing: {key}"
            for key in REQUIRED_DATA_EXCEPTION_DECISIONS
        )
    path = Path(path_value)
    if not path.exists():
        return (), (f"data exception decision file does not exist: {path}",)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return (), (f"data exception decision file is unreadable: {exc}",)
    decisions: list[DataExceptionDecision] = []
    gaps: list[str] = []
    if not isinstance(payload, dict):
        return (), ("data exception decision file must be a JSON object",)
    for key in REQUIRED_DATA_EXCEPTION_DECISIONS:
        raw = payload.get(key)
        if not isinstance(raw, dict):
            gaps.append(f"data exception decision missing: {key}")
            continue
        decision = str(raw.get("decision") or "").strip()
        reason = str(raw.get("reason") or "").strip()
        evidence_ref = str(raw.get("evidence_ref") or "").strip()
        approved = raw.get("approved") is True
        decisions.append(
            DataExceptionDecision(
                key=key,
                approved=approved,
                decision=decision,
                reason=reason,
                evidence_ref=evidence_ref,
            )
        )
        if not approved:
            gaps.append(f"data exception decision is not approved: {key}")
        if not decision:
            gaps.append(f"data exception decision value is missing: {key}")
        if not reason:
            gaps.append(f"data exception decision reason is missing: {key}")
    return tuple(decisions), tuple(gaps)


def _authority_audit_ready(path_value: str) -> tuple[bool, tuple[str, ...]]:
    path_value = str(path_value or "").strip()
    if not path_value:
        return False, ("data authority audit ref is missing",)
    path = Path(path_value)
    if not path.exists():
        return False, (f"data authority audit file does not exist: {path}",)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return False, (f"data authority audit file is unreadable: {exc}",)
    if payload.get("ready") is not True:
        issues = payload.get("blocking_issues")
        if isinstance(issues, list) and issues:
            return False, tuple(f"data authority audit blocks replace: {item}" for item in issues)
        return False, ("data authority audit is not ready",)
    return True, ()


def _read_json(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        text = path.read_text(encoding="utf-8-sig")
    return json.loads(text.lstrip("\ufeff"))


def _release_sanity_gate_ready(plan_dir: Path) -> tuple[bool, str, tuple[str, ...]]:
    path = plan_dir / "artifacts" / "phase9_release_sanity_gate_latest.json"
    if not path.exists():
        return False, "", ("release sanity gate evidence is missing",)
    try:
        payload = _read_json(path)
    except (OSError, json.JSONDecodeError) as exc:
        return False, str(path), (f"release sanity gate evidence is unreadable: {exc}",)
    if payload.get("ready") is True:
        return True, str(path), ()
    failures = payload.get("blocking_failures")
    if isinstance(failures, list) and failures:
        return False, str(path), tuple(
            f"release sanity gate blocks release: {item}" for item in failures
        )
    return False, str(path), ("release sanity gate is not ready",)


def _clean_machine_waiver_ref(plan_dir: Path) -> str:
    artifacts_dir = plan_dir / "artifacts"
    if not artifacts_dir.exists():
        return ""
    matches = sorted(
        artifacts_dir.glob("phase9_clean_vm_sandbox_hyperv_skip_decision_*.md"),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )
    return str(matches[0]) if matches else ""


def build_phase9_cutover_packet(
    *,
    plan_dir: Path,
    env_path: Path,
    main_local_db_backup_path: str = "",
    server_postgres_backup_ref: str = "",
    prod_schema_apply_ref: str = "",
    shadow_import_verify_ref: str = "",
    production_import_dry_run_ref: str = "",
    production_import_apply_ref: str = "",
    production_rowcount_verify_ref: str = "",
    data_authority_audit_ref: str = "",
    data_exception_decision_ref: str = "",
    staging_client_version: str = "",
    staging_client_package_ref: str = "",
    staging_update_download_ref: str = "",
    released_client_version: str = "",
    released_client_package_ref: str = "",
    readonly_fallback_client_ref: str = "",
    staging_smoke_ref: str = "",
    production_smoke_ref: str = "",
    remote_acceptance_ref: str = "",
) -> Phase9CutoverPacket:
    values = _parse_env(env_path)
    topology_hint = _detect_topology_hint(plan_dir)
    checks = _build_artifact_checks(plan_dir, topology_hint=topology_hint)
    missing_required = tuple(check.name for check in checks if check.required and not check.exists)
    foundation_names = {
        "task_plan",
        "findings",
        "progress",
        "evidence_index",
        "local_preflight",
        "remote_preflight",
    }
    topology_names = {
        "topology_decision",
        "postgres_inspect",
        "postgres_shared_dry_run",
        "postgres_isolated_dry_run",
    }
    foundation_ready = all(check.exists for check in checks if check.name in foundation_names)
    topology_artifacts_ready = all(check.exists for check in checks if check.name in topology_names)

    prod_dsn = str(values.get("PHASE9_PROD_DB_DSN") or "").strip()
    staging_dsn = str(values.get("PHASE9_STAGING_DB_DSN") or "").strip()
    shadow_dsn = str(values.get("PHASE9_SHADOW_DB_DSN") or "").strip()
    topology_selected = bool(prod_dsn and staging_dsn and shadow_dsn)

    existing_check_names = {check.name for check in checks if check.exists}
    legacy_apply_chain_ready = bool(topology_hint) and {
        f"{topology_hint}_postgres_apply",
        f"{topology_hint}_remote_preflight_after_apply",
        f"{topology_hint}_business_api_deploy_apply",
        f"{topology_hint}_after_topology_apply",
    }.issubset(existing_check_names)
    current_apply_chain_names = {
        f"{topology_hint}_current_postgres_apply",
        f"{topology_hint}_current_business_api_deploy_apply",
        f"{topology_hint}_current_remote_preflight_after_prod_sql",
    }
    current_apply_chain_checks = [
        check for check in checks if check.name in current_apply_chain_names
    ]
    current_apply_chain_ready = len(current_apply_chain_checks) == len(
        current_apply_chain_names
    ) and all(check.exists for check in current_apply_chain_checks)
    apply_chain_ready = legacy_apply_chain_ready or current_apply_chain_ready

    vm_reference = str(values.get("PHASE9_VM_NAME_OR_PATH") or "").strip()
    remote_user_contact = str(values.get("PHASE9_REMOTE_USER_CONTACT") or "").strip()
    main_local_db_backup_path = str(main_local_db_backup_path or "").strip()
    server_postgres_backup_ref = str(server_postgres_backup_ref or "").strip()
    prod_schema_apply_ref = str(prod_schema_apply_ref or "").strip()
    shadow_import_verify_ref = str(shadow_import_verify_ref or "").strip()
    production_import_dry_run_ref = str(production_import_dry_run_ref or "").strip()
    production_import_apply_ref = str(production_import_apply_ref or "").strip()
    production_rowcount_verify_ref = str(production_rowcount_verify_ref or "").strip()
    data_authority_audit_ref = str(data_authority_audit_ref or "").strip()
    data_exception_decision_ref = str(data_exception_decision_ref or "").strip()
    staging_client_version = str(staging_client_version or "").strip()
    staging_client_package_ref = str(staging_client_package_ref or "").strip()
    staging_update_download_ref = str(staging_update_download_ref or "").strip()
    released_client_version = str(released_client_version or "").strip()
    released_client_package_ref = str(released_client_package_ref or "").strip()
    readonly_fallback_client_ref = str(readonly_fallback_client_ref or "").strip()
    staging_smoke_ref = str(staging_smoke_ref or "").strip()
    production_smoke_ref = str(production_smoke_ref or "").strip()
    remote_acceptance_ref = str(remote_acceptance_ref or "").strip()

    operator_gaps: list[str] = []
    if not topology_selected:
        operator_gaps.append("topology / DSN selection is not confirmed in the local secret env")
    if not main_local_db_backup_path:
        operator_gaps.append("main_local_db_backup_path is missing")
    if not server_postgres_backup_ref:
        operator_gaps.append("server_postgres_backup_ref is missing")
    if not prod_schema_apply_ref:
        operator_gaps.append("prod_schema_apply_ref is missing")
    if not shadow_import_verify_ref:
        operator_gaps.append("shadow_import_verify_ref is missing")
    if not production_import_dry_run_ref:
        operator_gaps.append("production_import_dry_run_ref is missing")
    if not production_import_apply_ref:
        operator_gaps.append("production_import_apply_ref is missing")
    if not production_rowcount_verify_ref:
        operator_gaps.append("production_rowcount_verify_ref is missing")
    data_authority_audit_ready, data_authority_gaps = _authority_audit_ready(
        data_authority_audit_ref
    )
    operator_gaps.extend(data_authority_gaps)
    data_exception_decisions, data_exception_gaps = _load_data_exception_decisions(
        data_exception_decision_ref
    )
    operator_gaps.extend(data_exception_gaps)
    release_sanity_gate_ready, release_sanity_gate_ref, release_sanity_gaps = (
        _release_sanity_gate_ready(plan_dir)
    )
    clean_machine_waiver_ref = _clean_machine_waiver_ref(plan_dir)
    clean_machine_waiver_active = bool(clean_machine_waiver_ref)
    operator_gaps.extend(release_sanity_gaps)
    official_release_gaps: list[str] = []
    if not released_client_version:
        official_release_gaps.append("released_client_version is missing")
    if not released_client_package_ref:
        official_release_gaps.append("released_client_package_ref is missing")
    operator_gaps.extend(official_release_gaps)
    if not readonly_fallback_client_ref:
        operator_gaps.append("readonly_fallback_client_ref is missing")
    if not staging_smoke_ref:
        operator_gaps.append("staging_smoke_ref is missing")
    if not production_smoke_ref:
        operator_gaps.append("production_smoke_ref is missing")
    if not remote_acceptance_ref:
        operator_gaps.append("remote_acceptance_ref is missing")
    if not vm_reference:
        operator_gaps.append("PHASE9_VM_NAME_OR_PATH is missing")
    if not remote_user_contact:
        operator_gaps.append("PHASE9_REMOTE_USER_CONTACT is missing")

    rollback_ready = bool(main_local_db_backup_path and server_postgres_backup_ref)
    migration_evidence_ready = bool(
        prod_schema_apply_ref
        and shadow_import_verify_ref
        and production_import_dry_run_ref
        and production_import_apply_ref
        and production_rowcount_verify_ref
    )
    data_exception_decisions_ready = not data_exception_gaps
    staging_release_ready = bool(
        staging_client_version and staging_client_package_ref and staging_update_download_ref
    )
    production_replace_ready = bool(
        topology_selected
        and apply_chain_ready
        and rollback_ready
        and migration_evidence_ready
        and data_authority_audit_ready
        and data_exception_decisions_ready
        and not missing_required
    )
    release_ready = bool(
        released_client_version and released_client_package_ref and readonly_fallback_client_ref
    )
    acceptance_ready = bool(
        staging_smoke_ref
        and production_smoke_ref
        and remote_acceptance_ref
        and vm_reference
        and remote_user_contact
        and not clean_machine_waiver_active
    )
    pre_promote_gaps = [
        gap for gap in operator_gaps if gap not in set(official_release_gaps)
    ]
    if not staging_client_version:
        pre_promote_gaps.append("staging_client_version is missing")
    if not staging_client_package_ref:
        pre_promote_gaps.append("staging_client_package_ref is missing")
    if not staging_update_download_ref:
        pre_promote_gaps.append("staging_update_download_ref is missing")
    readiness_checks = {
        "foundation_ready": foundation_ready,
        "topology_artifacts_ready": topology_artifacts_ready,
        "topology_selected": topology_selected,
        "apply_chain_ready": apply_chain_ready,
        "migration_evidence_ready": migration_evidence_ready,
        "data_authority_audit_ready": data_authority_audit_ready,
        "data_exception_decisions_ready": data_exception_decisions_ready,
        "production_replace_ready": production_replace_ready,
        "rollback_ready": rollback_ready,
        "staging_release_ready": staging_release_ready,
        "release_sanity_gate_ready": release_sanity_gate_ready,
    }
    pre_promote_gaps.extend(
        f"{name} is not ready" for name, ready in readiness_checks.items() if not ready
    )
    pre_promote_gaps.extend(
        f"missing required artifact: {name}" for name in missing_required
    )
    pre_promote_gaps = list(dict.fromkeys(pre_promote_gaps))
    pre_promote_ready = not pre_promote_gaps
    packet_ready = (
        foundation_ready
        and topology_artifacts_ready
        and topology_selected
        and apply_chain_ready
        and migration_evidence_ready
        and data_authority_audit_ready
        and data_exception_decisions_ready
        and production_replace_ready
        and rollback_ready
        and release_sanity_gate_ready
        and release_ready
        and acceptance_ready
        and not missing_required
        and not operator_gaps
    )

    return Phase9CutoverPacket(
        generated_at=datetime.now(UTC).isoformat(),
        plan_dir=str(plan_dir),
        topology_selected=topology_selected,
        topology_hint=topology_hint,
        foundation_ready=foundation_ready,
        topology_artifacts_ready=topology_artifacts_ready,
        apply_chain_ready=apply_chain_ready,
        migration_evidence_ready=migration_evidence_ready,
        data_authority_audit_ready=data_authority_audit_ready,
        data_exception_decisions_ready=data_exception_decisions_ready,
        production_replace_ready=production_replace_ready,
        rollback_ready=rollback_ready,
        release_sanity_gate_ready=release_sanity_gate_ready,
        release_ready=release_ready,
        acceptance_ready=acceptance_ready,
        clean_machine_waiver_active=clean_machine_waiver_active,
        clean_machine_waiver_ref=clean_machine_waiver_ref,
        pre_promote_ready=pre_promote_ready,
        pre_promote_gaps=tuple(pre_promote_gaps),
        packet_ready=packet_ready,
        operator_gaps=tuple(operator_gaps),
        missing_required_artifacts=missing_required,
        artifact_checks=checks,
        data_exception_decisions=data_exception_decisions,
        main_local_db_backup_path=main_local_db_backup_path,
        server_postgres_backup_ref=server_postgres_backup_ref,
        prod_schema_apply_ref=prod_schema_apply_ref,
        shadow_import_verify_ref=shadow_import_verify_ref,
        production_import_dry_run_ref=production_import_dry_run_ref,
        production_import_apply_ref=production_import_apply_ref,
        production_rowcount_verify_ref=production_rowcount_verify_ref,
        data_authority_audit_ref=data_authority_audit_ref,
        data_exception_decision_ref=data_exception_decision_ref,
        staging_client_version=staging_client_version,
        staging_client_package_ref=staging_client_package_ref,
        staging_update_download_ref=staging_update_download_ref,
        staging_release_ready=staging_release_ready,
        release_sanity_gate_ref=release_sanity_gate_ref,
        released_client_version=released_client_version,
        released_client_package_ref=released_client_package_ref,
        readonly_fallback_client_ref=readonly_fallback_client_ref,
        staging_smoke_ref=staging_smoke_ref,
        production_smoke_ref=production_smoke_ref,
        remote_acceptance_ref=remote_acceptance_ref,
        vm_reference=vm_reference,
        remote_user_contact=remote_user_contact,
    )


def render_phase9_cutover_packet_markdown(report: Phase9CutoverPacket) -> str:
    lines = [
        "# Phase 9 Cutover Packet",
        "",
        f"- Generated at: `{report.generated_at}`",
        f"- Plan dir: `{report.plan_dir}`",
        f"- Topology hinted by artifacts: `{report.topology_hint or '-'}`",
        f"- Topology confirmed in env: `{'yes' if report.topology_selected else 'no'}`",
        f"- Foundation ready: `{'yes' if report.foundation_ready else 'no'}`",
        f"- Topology artifacts ready: `{'yes' if report.topology_artifacts_ready else 'no'}`",
        f"- Apply chain ready: `{'yes' if report.apply_chain_ready else 'no'}`",
        f"- Migration evidence ready: `{'yes' if report.migration_evidence_ready else 'no'}`",
        f"- Data authority audit ready: `{'yes' if report.data_authority_audit_ready else 'no'}`",
        f"- Data exception decisions ready: `{'yes' if report.data_exception_decisions_ready else 'no'}`",
        f"- Production replace ready: `{'yes' if report.production_replace_ready else 'no'}`",
        f"- Rollback evidence ready: `{'yes' if report.rollback_ready else 'no'}`",
        f"- Staging release evidence ready: `{'yes' if report.staging_release_ready else 'no'}`",
        f"- Release sanity gate ready: `{'yes' if report.release_sanity_gate_ready else 'no'}`",
        f"- Release sanity gate ref: `{report.release_sanity_gate_ref or '-'}`",
        f"- Release evidence ready: `{'yes' if report.release_ready else 'no'}`",
        f"- Acceptance evidence ready: `{'yes' if report.acceptance_ready else 'no'}`",
        f"- Clean-machine waiver active: `{'yes' if report.clean_machine_waiver_active else 'no'}`",
        f"- Clean-machine waiver ref: `{report.clean_machine_waiver_ref or '-'}`",
        f"- Pre-promote approval candidate ready: `{'yes' if report.pre_promote_ready else 'no'}`",
        f"- Packet ready: `{'yes' if report.packet_ready else 'no'}`",
    ]
    if report.missing_required_artifacts:
        lines.extend(["", "## Missing Required Artifacts", ""])
        for item in report.missing_required_artifacts:
            lines.append(f"- {item}")
    if report.operator_gaps:
        lines.extend(["", "## Operator Gaps", ""])
        for item in report.operator_gaps:
            lines.append(f"- {item}")
    if report.pre_promote_gaps:
        lines.extend(["", "## Pre-Promote Gaps", ""])
        for item in report.pre_promote_gaps:
            lines.append(f"- {item}")
    lines.extend(["", "## Data Exception Decisions", ""])
    if report.data_exception_decisions:
        lines.extend(
            [
                "| Key | Approved | Decision | Reason | Evidence |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for item in report.data_exception_decisions:
            lines.append(
                "| "
                + " | ".join(
                    [
                        f"`{item.key}`",
                        "`yes`" if item.approved else "`no`",
                        f"`{item.decision or '-'}`",
                        item.reason or "-",
                        f"`{item.evidence_ref or '-'}`",
                    ]
                )
                + " |"
            )
    else:
        lines.append("- No approved data exception decisions provided.")
    lines.extend(
        [
            "",
            "## Artifact Checks",
            "",
            "| Name | Required | Exists | Summary |",
            "| --- | --- | --- | --- |",
        ]
    )
    for item in report.artifact_checks:
        lines.append(
            "| "
            + " | ".join(
                [
                    f"`{item.name}`",
                    "`yes`" if item.required else "`no`",
                    "`yes`" if item.exists else "`no`",
                    f"`{item.summary or '-'}`",
                ]
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def write_phase9_cutover_packet(
    report: Phase9CutoverPacket,
    *,
    output_dir: Path,
    timestamp: str | None = None,
) -> tuple[Path, Path]:
    stamp = timestamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / f"phase9_cutover_packet_{stamp}.json"
    markdown_path = output_dir / f"phase9_cutover_packet_{stamp}.md"
    json_path.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    markdown_path.write_text(render_phase9_cutover_packet_markdown(report), encoding="utf-8")
    return json_path, markdown_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan-dir", type=Path, default=DEFAULT_PLAN_DIR)
    parser.add_argument("--path", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--main-local-db-backup-path", default="")
    parser.add_argument("--server-postgres-backup-ref", default="")
    parser.add_argument("--prod-schema-apply-ref", default="")
    parser.add_argument("--shadow-import-verify-ref", default="")
    parser.add_argument("--production-import-dry-run-ref", default="")
    parser.add_argument("--production-import-apply-ref", default="")
    parser.add_argument("--production-rowcount-verify-ref", default="")
    parser.add_argument("--data-authority-audit-ref", default="")
    parser.add_argument("--data-exception-decision-ref", default="")
    parser.add_argument("--staging-client-version", default="")
    parser.add_argument("--staging-client-package-ref", default="")
    parser.add_argument("--staging-update-download-ref", default="")
    parser.add_argument("--released-client-version", default="")
    parser.add_argument("--released-client-package-ref", default="")
    parser.add_argument("--readonly-fallback-client-ref", default="")
    parser.add_argument("--staging-smoke-ref", default="")
    parser.add_argument("--production-smoke-ref", default="")
    parser.add_argument("--remote-acceptance-ref", default="")
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--timestamp", default="")
    args = parser.parse_args(argv)

    report = build_phase9_cutover_packet(
        plan_dir=args.plan_dir,
        env_path=args.path,
        main_local_db_backup_path=args.main_local_db_backup_path,
        server_postgres_backup_ref=args.server_postgres_backup_ref,
        prod_schema_apply_ref=args.prod_schema_apply_ref,
        shadow_import_verify_ref=args.shadow_import_verify_ref,
        production_import_dry_run_ref=args.production_import_dry_run_ref,
        production_import_apply_ref=args.production_import_apply_ref,
        production_rowcount_verify_ref=args.production_rowcount_verify_ref,
        data_authority_audit_ref=args.data_authority_audit_ref,
        data_exception_decision_ref=args.data_exception_decision_ref,
        staging_client_version=args.staging_client_version,
        staging_client_package_ref=args.staging_client_package_ref,
        staging_update_download_ref=args.staging_update_download_ref,
        released_client_version=args.released_client_version,
        released_client_package_ref=args.released_client_package_ref,
        readonly_fallback_client_ref=args.readonly_fallback_client_ref,
        staging_smoke_ref=args.staging_smoke_ref,
        production_smoke_ref=args.production_smoke_ref,
        remote_acceptance_ref=args.remote_acceptance_ref,
    )
    output_dir = args.output_dir or (args.plan_dir / "artifacts")
    json_path, markdown_path = write_phase9_cutover_packet(
        report,
        output_dir=output_dir,
        timestamp=args.timestamp or None,
    )
    print(json_path)
    print(markdown_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

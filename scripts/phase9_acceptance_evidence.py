"""Generate fail-closed Phase 9A acceptance evidence artifacts.

This script does not perform UI automation or production actions. It records
operator-supplied evidence references and verifies that each required
acceptance check has both an explicit pass flag and at least one local evidence
file.
"""

from __future__ import annotations

import argparse
import json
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

    args = parser.parse_args(argv)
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

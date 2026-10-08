#!/usr/bin/env python3
"""Run the application restore verifier and migration proof on one target."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from phase9_migration_rollback_reapply import (  # noqa: E402
    EVIDENCE_TYPE as MIGRATION_EVIDENCE_TYPE,
)
from phase9_migration_rollback_reapply import main as _migration_main  # noqa: E402
from phase9_restore_business_verify import (  # noqa: E402
    EVIDENCE_TYPE as BUSINESS_EVIDENCE_TYPE,
)
from phase9_restore_business_verify import (  # noqa: E402
    ExpectedManifestError,
    _load_expected_manifest,
)
from phase9_restore_business_verify import main as _business_main  # noqa: E402

from business_api.performance_evidence_binding import (  # noqa: E402
    RELEASE_IDENTITY_FIELDS,
    BusinessPerformanceBindingError,
    collect_all_readiness,
    load_business_performance_binding,
)
from scripts.phase9_capture_business_restore_expected import (  # noqa: E402
    CURRENT_RESTORE_VERSIONS,
    restore_contract,
)
from scripts.phase9_migration_rollback_reapply import (  # noqa: E402
    CURRENT_SNAPSHOT_EVIDENCE_TYPE,
    CURRENT_SNAPSHOT_MODE,
    _catalog_contract,
    current_snapshot_proof_valid,
    discover_migrations,
)
from scripts.phase9_terminal_credentials import (  # noqa: E402
    safe_exception_evidence,
    safe_subprocess_evidence,
)

EVIDENCE_TYPE = "costflow.application_restore_gate.v1"
DSN_ENV = "COSTFLOW_RESTORE_DSN"
EXPECTED_MANIFEST_ENV = "COSTFLOW_RESTORE_EXPECTED_MANIFEST"
EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_CHILD = 3

_HEX40_RE = re.compile(r"[0-9a-f]{40}")
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
_DATABASE_RE = re.compile(r"[a-z][a-z0-9_]{0,62}")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_BUSINESS_KEYS = frozenset(
    {
        "schema_version",
        "evidence_type",
        "status",
        "target",
        "expected_manifest",
        "business_tables",
        "roles",
        "rls",
        "accounts",
        "permissions",
        "failure_codes",
        "summary",
        "error_code",
        "execution_failure",
    }
)
_MIGRATION_KEYS = frozenset(
    {
        "schema_version",
        "evidence_type",
        "status",
        "binding",
        "target",
        "migration_catalog",
        "contract_sha256",
        "rollback_succeeded",
        "reapply_succeeded",
        "ledger_verified",
        "error_code",
        "migration_failure",
        "execution_failure",
        "rehearsal",
        "current_snapshot",
    }
)

BusinessRunner = Callable[..., int]
MigrationRunner = Callable[..., int]
BusinessBindingLoader = Callable[[Path, Path], dict[str, Any]]


class GateInputError(ValueError):
    """Raised before either child gate is allowed to connect."""

    def __init__(self, error_code: str) -> None:
        super().__init__(error_code)
        self.error_code = error_code


def collect_readiness_diagnostics(
    expected_ids: Sequence[str],
    validator: Callable[[str], Mapping[str, Any] | None],
) -> dict[str, Any]:
    """Collect the Restore family's finite readiness inventory."""
    return collect_all_readiness(
        family="Restore",
        expected_ids=expected_ids,
        validator=validator,
    )


def _canonical_bytes(payload: Mapping[str, Any]) -> bytes:
    return (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _expected_source_binding(
    commit: str,
    tree: str,
    source_archive_sha256: str,
) -> dict[str, str]:
    normalized = {
        "commit": str(commit or "").strip().lower(),
        "tree": str(tree or "").strip().lower(),
        "source_archive_sha256": str(source_archive_sha256 or "").strip().lower(),
    }
    if _HEX40_RE.fullmatch(normalized["commit"]) is None:
        raise GateInputError("binding_commit_invalid")
    if _HEX40_RE.fullmatch(normalized["tree"]) is None:
        raise GateInputError("binding_tree_invalid")
    if _HEX64_RE.fullmatch(normalized["source_archive_sha256"]) is None:
        raise GateInputError("binding_source_archive_invalid")
    return normalized


def _formal_business_binding(
    value: Any,
    *,
    expected_source: Mapping[str, str],
    release_version: str = "2.2.2",
) -> tuple[dict[str, str], dict[str, Any], dict[str, Any]]:
    if not isinstance(value, Mapping):
        raise GateInputError("formal_business_binding_invalid")
    raw_binding = value.get("binding")
    expected_fields = set(RELEASE_IDENTITY_FIELDS)
    if not isinstance(raw_binding, Mapping) or set(raw_binding) not in {
        frozenset(expected_fields),
        frozenset({*expected_fields, "canonical_snapshot_row_count"}),
    }:
        raise GateInputError("formal_business_binding_invalid")
    if "canonical_snapshot_row_count" in raw_binding:
        try:
            canonical_snapshot_row_count = int(raw_binding["canonical_snapshot_row_count"])
        except (TypeError, ValueError):
            raise GateInputError("formal_business_binding_invalid") from None
        if canonical_snapshot_row_count != 30_685:
            raise GateInputError("formal_business_binding_invalid")
    binding = {
        field: str(raw_binding.get(field) or "").strip() for field in RELEASE_IDENTITY_FIELDS
    }
    binding["commit"] = binding["commit"].lower()
    binding["tree"] = binding["tree"].lower()
    for field in RELEASE_IDENTITY_FIELDS[4:]:
        binding[field] = binding[field].lower()
    if (
        binding["release_version"] != release_version
        or _HEX40_RE.fullmatch(binding["commit"]) is None
        or _HEX40_RE.fullmatch(binding["tree"]) is None
        or not binding["source_archive_path"]
        or any(_HEX64_RE.fullmatch(binding[field]) is None for field in RELEASE_IDENTITY_FIELDS[4:])
    ):
        raise GateInputError("formal_business_binding_invalid")
    if {field: binding[field] for field in expected_source} != dict(expected_source):
        raise GateInputError("formal_business_source_mismatch")

    business_evidence = value.get("business_evidence")
    host_validation = value.get("host_validation")
    if (
        not isinstance(business_evidence, Mapping)
        or set(business_evidence) != {"scenario", "gate", "producer_inputs"}
        or not all(
            isinstance(business_evidence.get(key), Mapping)
            for key in ("scenario", "gate", "producer_inputs")
        )
        or not isinstance(host_validation, Mapping)
        or not host_validation
    ):
        raise GateInputError("formal_business_binding_invalid")
    return binding, dict(business_evidence), dict(host_validation)


def _target(dsn: str, expected_database: str) -> dict[str, Any]:
    database = str(expected_database or "").strip()
    if _DATABASE_RE.fullmatch(database) is None:
        raise GateInputError("expected_database_invalid")
    try:
        parsed = urlsplit(str(dsn or "").strip())
        host = str(parsed.hostname or "").lower()
        port = parsed.port
    except ValueError as exc:
        raise GateInputError("restore_dsn_invalid") from exc
    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or not parsed.username
        or host not in _LOOPBACK_HOSTS
        or port is None
        or unquote(parsed.path) != f"/{database}"
    ):
        raise GateInputError("restore_target_not_exact_loopback")
    return {
        "transport": "loopback",
        "database": database,
        "same_instance": True,
    }


def _resolved_new_file(path: Path, *, label: str) -> Path:
    try:
        resolved = path.expanduser().resolve(strict=False)
    except OSError as exc:
        raise GateInputError(f"{label}_path_invalid") from exc
    if resolved.exists():
        raise GateInputError("output_exists")
    if not resolved.parent.is_dir():
        raise GateInputError("output_parent_missing")
    return resolved


def _output_paths(args: argparse.Namespace) -> tuple[Path, Path, Path]:
    business = _resolved_new_file(args.business_evidence_out, label="business")
    migration = _resolved_new_file(args.migration_evidence_out, label="migration")
    combined = _resolved_new_file(args.json_out, label="combined")
    paths = (business, migration, combined)
    if len(set(paths)) != len(paths):
        raise GateInputError("output_paths_not_distinct")
    if len({path.parent for path in paths}) != 1:
        raise GateInputError("output_parent_mismatch")
    return paths


def _write_new(path: Path, raw: bytes) -> None:
    try:
        with path.open("xb") as stream:
            stream.write(raw)
    except FileExistsError as exc:
        raise GateInputError("output_exists") from exc
    except OSError as exc:
        raise GateInputError("output_write_failed") from exc


def _artifact(path: Path, raw: bytes) -> dict[str, Any]:
    return {
        "path": path.name,
        "bytes": len(raw),
        "sha256": _sha256_bytes(raw),
    }


def _parse_child(raw_text: str, *, allowed_keys: frozenset[str]) -> dict[str, Any]:
    try:
        payload = json.loads(raw_text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise GateInputError("child_evidence_invalid") from exc
    if not isinstance(payload, dict) or not set(payload).issubset(allowed_keys):
        raise GateInputError("child_evidence_invalid")
    return payload


def _business_passed(payload: Mapping[str, Any], returncode: int, *,
                     release_version: str = "2.2.2", manifest_sha256: str | None = None) -> bool:
    _, schema_contract = restore_contract(release_version)
    target = payload.get("target")
    target = target if isinstance(target, Mapping) else {}
    summary = payload.get("summary")
    summary = summary if isinstance(summary, Mapping) else {}
    expected_manifest = payload.get("expected_manifest")
    expected_manifest = expected_manifest if isinstance(expected_manifest, Mapping) else {}
    expected_table_count = expected_manifest.get("business_table_count")
    table_manifest_sha256 = str(expected_manifest.get("business_table_manifest_sha256") or "")
    required_summary = (
        "all_table_data_match",
        "costflow_roles_verified",
        "costflow_business_login_least_privilege",
        "row_security_contract_verified",
        "account_uuid_mfa_verified",
        "permissions_verified",
        "loopback_target_verified",
    )
    return (
        returncode == 0
        and payload.get("schema_version") == 2
        and payload.get("evidence_type") == BUSINESS_EVIDENCE_TYPE
        and payload.get("status") == "passed"
        and payload.get("failure_codes") == []
        and target.get("transport") == "loopback"
        and target.get("loopback_target_verified") is True
        and expected_manifest.get("evidence_type") == "costflow.business_restore_expected.v1"
        and _HEX64_RE.fullmatch(str(expected_manifest.get("sha256") or "")) is not None
        and type(expected_table_count) is int
        and expected_table_count > 0
        and summary.get("business_table_count") == expected_table_count
        and expected_manifest.get("migration_last") == schema_contract["migration_last"]
        and (release_version == "2.2.2" or (
            expected_manifest.get("sha256") == manifest_sha256
            and table_manifest_sha256 == schema_contract["sha256"]
            and expected_table_count == schema_contract["business_table_count"]
        ))
        and _HEX64_RE.fullmatch(table_manifest_sha256) is not None
        and summary.get("business_table_manifest_sha256") == table_manifest_sha256
        and summary.get("migration_last") == schema_contract["migration_last"]
        and all(summary.get(key) is True for key in required_summary)
    )


def _migration_checks(
    payload: Mapping[str, Any],
    *,
    returncode: int,
    binding: Mapping[str, str],
    database: str,
    release_version: str = "2.2.2",
    manifest_sha256: str | None = None,
) -> dict[str, bool]:
    target = payload.get("target")
    target = target if isinstance(target, Mapping) else {}
    hashes = payload.get("contract_sha256")
    hashes = hashes if isinstance(hashes, Mapping) else {}
    keys = ("pre_apply", "pre_rollback", "post_rollback", "post_reapply")
    hashes_valid = all(_HEX64_RE.fullmatch(str(hashes.get(key) or "")) is not None for key in keys)
    pairs_equal = (
        hashes_valid
        and hashes.get("pre_apply") == hashes.get("post_rollback")
        and hashes.get("pre_rollback") == hashes.get("post_reapply")
    )
    exact_contract = (
        returncode == 0
        and payload.get("schema_version") == 1
        and payload.get("evidence_type") == (
            MIGRATION_EVIDENCE_TYPE if release_version == "2.2.2" else CURRENT_SNAPSHOT_EVIDENCE_TYPE
        )
        and payload.get("status") == "passed"
        and payload.get("binding") == dict(binding)
        and target.get("transport") == "loopback"
        and target.get("database") == database
        and target.get("database_exact_match") is True
        and payload.get("ledger_verified") is True
        and (release_version != "2.2.2" or not any(key in payload for key in ("rehearsal", "current_snapshot")))
        and (release_version == "2.2.2" or payload.get("migration_catalog")
             == _catalog_contract(discover_migrations(ROOT)))
        and (release_version == "2.2.2" or current_snapshot_proof_valid(payload, str(manifest_sha256 or "")))
    )
    return {
        "migration_rollback_succeeded": exact_contract
        and payload.get("rollback_succeeded") is True,
        "migration_reapply_succeeded": exact_contract and payload.get("reapply_succeeded") is True,
        "migration_contract_pairs_equal": exact_contract and pairs_equal,
    }


def _render_failure(error_code: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "evidence_type": EVIDENCE_TYPE,
        "status": "failed",
        "ready": False,
        "error_code": error_code,
    }


def _emit(
    payload: Mapping[str, Any],
    *,
    stdout: TextIO,
    json_out: Path | None,
) -> None:
    raw = _canonical_bytes(payload)
    if json_out is not None:
        _write_new(json_out, raw)
    stdout.write(raw.decode("utf-8"))


def main(
    argv: list[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    business_runner: BusinessRunner = _business_main,
    migration_runner: MigrationRunner = _migration_main,
    business_binding_loader: BusinessBindingLoader = load_business_performance_binding,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--release-version", choices=("2.2.2", *CURRENT_RESTORE_VERSIONS), default="2.2.2")
    parser.add_argument("--migration-rehearsal", choices=(CURRENT_SNAPSHOT_MODE,))
    parser.add_argument("--expected-manifest", type=Path, required=True)
    parser.add_argument("--expected-database", required=True)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--expected-tree", required=True)
    parser.add_argument("--expected-source-archive-sha256", required=True)
    parser.add_argument("--business-scenario", type=Path, required=True)
    parser.add_argument("--business-gate", type=Path, required=True)
    parser.add_argument("--business-evidence-out", type=Path, required=True)
    parser.add_argument("--migration-evidence-out", type=Path, required=True)
    parser.add_argument("--json-out", type=Path, required=True)
    args = parser.parse_args(argv)
    output = sys.stdout if stdout is None else stdout
    environment = os.environ if environ is None else environ
    combined_path: Path | None = None

    try:
        if not args.apply:
            raise GateInputError("apply_confirmation_required")
        if args.release_version in CURRENT_RESTORE_VERSIONS and args.migration_rehearsal != CURRENT_SNAPSHOT_MODE:
            raise GateInputError("current_snapshot_rehearsal_confirmation_required")
        if args.release_version == "2.2.2" and args.migration_rehearsal is not None:
            raise GateInputError("historical_restore_current_rehearsal_forbidden")
        expected_source = _expected_source_binding(
            args.expected_commit,
            args.expected_tree,
            args.expected_source_archive_sha256,
        )
        dsn = str(environment.get(DSN_ENV) or "").strip()
        if not dsn:
            raise GateInputError("restore_dsn_missing")
        target = _target(dsn, args.expected_database)
        if args.release_version in CURRENT_RESTORE_VERSIONS:
            if not re.fullmatch(r"costflow_staging_[a-z0-9_]{8,40}", target["database"]):
                raise GateInputError("current_restore_requires_isolated_staging_database")
            if (urlsplit(dsn).query or urlsplit(dsn).fragment
                    or any(environment.get(name) for name in ("PGSERVICE", "PGSERVICEFILE", "PGHOSTADDR", "PGOPTIONS"))):
                raise GateInputError("current_restore_alternate_routing_forbidden")
        try:
            expected_manifest = args.expected_manifest.expanduser().resolve(strict=True)
        except OSError as exc:
            raise GateInputError("expected_manifest_missing") from exc
        if not expected_manifest.is_file():
            raise GateInputError("expected_manifest_invalid")
        expected_manifest_digest = hashlib.sha256(expected_manifest.read_bytes()).hexdigest()
        if args.release_version in CURRENT_RESTORE_VERSIONS:
            try:
                _, expected_manifest_digest = _load_expected_manifest(str(expected_manifest), args.release_version)
            except ExpectedManifestError as exc:
                raise GateInputError("current_expected_manifest_invalid") from exc
        business_path, migration_path, combined_path = _output_paths(args)
        try:
            loader_options = {} if args.release_version == "2.2.2" else {
                "expected_release_version": args.release_version,
                "expected_source": {key: expected_source[key] for key in ("commit", "tree")},
            }
            formal = business_binding_loader(args.business_scenario, args.business_gate, **loader_options)
        except BusinessPerformanceBindingError as exc:
            raise GateInputError(f"formal_business_binding_invalid:{exc}") from None
        binding, business_evidence, business_host_validation = _formal_business_binding(
            formal,
            expected_source=expected_source,
            release_version=args.release_version,
        )
    except GateInputError as failure:
        minimal = _render_failure(failure.error_code)
        try:
            if combined_path is None:
                candidate = args.json_out.expanduser().resolve(strict=False)
                if not candidate.exists() and candidate.parent.is_dir():
                    combined_path = candidate
            _emit(minimal, stdout=output, json_out=combined_path)
        except GateInputError:
            output.write(_canonical_bytes(minimal).decode("utf-8"))
        return EXIT_CONFIG

    child_environment = dict(environment)
    child_environment[EXPECTED_MANIFEST_ENV] = str(expected_manifest)
    child_environment["COSTFLOW_BUSINESS_RESTORE_RELEASE_VERSION"] = args.release_version
    artifacts: dict[str, dict[str, Any] | None] = {
        "business_verify": None,
        "migration_rollback_reapply": None,
    }
    child_outcomes: dict[str, dict[str, Any]] = {}
    checks = {
        "business_verify_passed": False,
        "migration_rollback_succeeded": False,
        "migration_reapply_succeeded": False,
        "migration_contract_pairs_equal": False,
        "same_instance": True,
    }

    child_failures: list[str] = []
    business_output = io.StringIO()
    try:
        business_returncode = business_runner(
            environ=child_environment,
            stdout=business_output,
        )
        business_payload = _parse_child(business_output.getvalue(), allowed_keys=_BUSINESS_KEYS)
    except Exception as exc:
        detail = safe_exception_evidence("business_verify", exc)
        business_payload = {
            "schema_version": 2,
            "evidence_type": BUSINESS_EVIDENCE_TYPE,
            "status": "failed",
            "error_code": detail["stable_error_code"],
            "execution_failure": detail,
        }
        business_raw = _canonical_bytes(business_payload)
        _write_new(business_path, business_raw)
        artifacts["business_verify"] = _artifact(business_path, business_raw)
        child_outcomes["business_verify"] = safe_subprocess_evidence(
            "business_verify",
            stage="business_verify",
            returncode=None,
            stdout=business_output.getvalue(),
            stderr=None,
            error=exc,
            environment=child_environment,
        )
        child_failures.append("business_verify_execution_failed")
    else:
        business_raw = _canonical_bytes(business_payload)
        _write_new(business_path, business_raw)
        artifacts["business_verify"] = _artifact(business_path, business_raw)
        business_ok = _business_passed(
            business_payload, business_returncode, release_version=args.release_version,
            manifest_sha256=expected_manifest_digest,
        )
        child_outcomes["business_verify"] = safe_subprocess_evidence(
            "business_verify",
            stage="business_verify",
            returncode=business_returncode,
            stdout=business_output.getvalue(),
            stderr=None,
            environment=child_environment,
        )
        checks["business_verify_passed"] = business_ok
        if not business_ok:
            child_failures.append("business_verify_failed")

    migration_output = io.StringIO()
    migration_argv = [
        "--apply",
        "--dsn-env",
        DSN_ENV,
        "--expected-database",
        target["database"],
        "--expected-commit",
        expected_source["commit"],
        "--expected-tree",
        expected_source["tree"],
        "--expected-source-archive-sha256",
        expected_source["source_archive_sha256"],
    ]
    if args.release_version in CURRENT_RESTORE_VERSIONS:
        migration_argv.extend([
            "--mode", CURRENT_SNAPSHOT_MODE,
            "--approve-disposable-target", target["database"],
            "--expected-manifest", str(expected_manifest),
            "--expected-manifest-sha256", expected_manifest_digest,
        ])
    try:
        migration_returncode = migration_runner(
            migration_argv,
            environ=child_environment,
            stdout=migration_output,
        )
        migration_payload = _parse_child(migration_output.getvalue(), allowed_keys=_MIGRATION_KEYS)
    except Exception as exc:
        detail = safe_exception_evidence("migration_rollback_reapply", exc)
        migration_payload = {
            "schema_version": 1,
            "evidence_type": MIGRATION_EVIDENCE_TYPE,
            "status": "failed",
            "error_code": detail["stable_error_code"],
            "execution_failure": detail,
        }
        migration_raw = _canonical_bytes(migration_payload)
        _write_new(migration_path, migration_raw)
        artifacts["migration_rollback_reapply"] = _artifact(
            migration_path,
            migration_raw,
        )
        child_outcomes["migration_rollback_reapply"] = safe_subprocess_evidence(
            "migration_rollback_reapply",
            stage="migration_rollback_reapply",
            returncode=None,
            stdout=migration_output.getvalue(),
            stderr=None,
            error=exc,
            environment=child_environment,
        )
        child_failures.append("migration_execution_failed")
    else:
        migration_raw = _canonical_bytes(migration_payload)
        _write_new(migration_path, migration_raw)
        artifacts["migration_rollback_reapply"] = _artifact(migration_path, migration_raw)
        checks.update(
            _migration_checks(
                migration_payload,
                returncode=migration_returncode,
                binding=expected_source,
                database=target["database"],
                release_version=args.release_version,
                manifest_sha256=expected_manifest_digest,
            )
        )
        child_outcomes["migration_rollback_reapply"] = safe_subprocess_evidence(
            "migration_rollback_reapply",
            stage="migration_rollback_reapply",
            returncode=migration_returncode,
            stdout=migration_output.getvalue(),
            stderr=None,
            environment=child_environment,
        )
        migration_ok = all(
            checks[key]
            for key in (
                "migration_rollback_succeeded",
                "migration_reapply_succeeded",
                "migration_contract_pairs_equal",
            )
        )
        if not migration_ok:
            child_failures.append(
                "migration_contract_mismatch"
                if not checks["migration_contract_pairs_equal"]
                else "migration_rollback_reapply_failed"
            )

    if child_failures:
        error_code = (
            child_failures[0] if len(child_failures) == 1 else "application_restore_children_failed"
        )
        evidence = {
            **_render_failure(error_code),
            "failure_codes": child_failures,
            "binding": binding,
            "business_evidence": business_evidence,
            "business_host_validation": business_host_validation,
            "target": target,
            "artifacts": artifacts,
            "child_outcomes": child_outcomes,
            "checks": checks,
        }
        _emit(evidence, stdout=output, json_out=combined_path)
        return EXIT_CHILD

    evidence = {
        "schema_version": 1,
        "evidence_type": EVIDENCE_TYPE,
        "status": "passed",
        "ready": True,
        "binding": binding,
        "business_evidence": business_evidence,
        "business_host_validation": business_host_validation,
        "target": target,
        "artifacts": artifacts,
        "child_outcomes": child_outcomes,
        "checks": checks,
    }
    if args.release_version in CURRENT_RESTORE_VERSIONS:
        evidence["execution_performed"] = True
        evidence["migration_rehearsal"] = CURRENT_SNAPSHOT_MODE
    _emit(evidence, stdout=output, json_out=combined_path)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())

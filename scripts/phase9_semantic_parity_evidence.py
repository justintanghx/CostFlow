#!/usr/bin/env python3
"""Collect fail-closed BUSINESS_SEMANTIC_PARITY_GATE runner evidence.

This module is deliberately an execution harness, not another semantic oracle.  It
builds the one release-bound scenario from the complete active-source manifest,
executes the legacy-pure and cloud-API/job adapters as real subprocesses, proves
the cloud adapter's operation/job claims against one loopback PostgreSQL target,
and feeds the resulting evidence into the existing parity gate.

Secrets are accepted only through a named environment variable or an ACL-protected
DPAPI file named by environment.  The DSN, adapter output streams and raw business
rows are never copied into evidence.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from business_api.semantic_parity import (  # noqa: E402
    LEAF_COMPARISON_FIELDS,
    REQUIRED_OPERATION_SEQUENCE,
    REQUIRED_RULE_IDS,
    REQUIRED_VIEW_KEYS,
    canonical_evidence_hash,
    load_migration_matrix,
    run_business_semantic_parity_gate,
    write_semantic_parity_evidence,
)
from business_api.semantic_parity_producers import (  # noqa: E402
    CLOUD_FIXTURE_EVIDENCE,
    canonical_hash,
)
from scripts.phase9_terminal_credentials import (  # noqa: E402
    TerminalCredentialError,
    load_terminal_dsn,
    safe_error_payload,
)

SCHEMA_VERSION = "costflow.semantic_parity_evidence_runner.v1"
LEGACY_ADAPTER_PATH = "scripts/phase9_semantic_parity_legacy_adapter.py"
CLOUD_ADAPTER_PATH = "scripts/phase9_semantic_parity_cloud_adapter.py"
PRODUCTION_SOURCE_COUNTS = {
    "speed_lark": 24_295,
    "payment_lark": 2_770,
    "ramp": 3_076,
}
PRODUCTION_ACTIVE_ROWS = sum(PRODUCTION_SOURCE_COUNTS.values())
PRODUCTION_PROJECT_MASTER_ACTIVE_ROWS = 438
_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_SAFE_ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,127}")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_SENSITIVE_KEY = re.compile(r"(?:password|secret|token|dsn|private.?key)", re.I)
_URL_CREDENTIAL = re.compile(r"(?:postgres(?:ql)?|https?)://[^\s/@:]+:[^\s/@]+@", re.I)
_SQLITE_COMPONENT_SUFFIXES = {"database": "", "wal": "-wal", "shm": "-shm"}


class EvidenceInputError(ValueError):
    """Raised before a runner or database is allowed to execute."""


class EvidenceRuntimeError(RuntimeError):
    """Raised for a sanitized adapter/database failure."""


def _canonical_bytes(payload: Any) -> bytes:
    return (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sqlite_triplet_binding(db_path: Path) -> dict[str, Any]:
    """Bind the live SQLite database and its required WAL/SHM sidecars."""
    resolved = db_path.resolve(strict=False)
    components: dict[str, dict[str, Any]] = {}
    for name, suffix in _SQLITE_COMPONENT_SUFFIXES.items():
        path = Path(f"{resolved}{suffix}")
        if not path.is_file():
            raise EvidenceInputError(f"legacy_oracle_{name}_missing")
        before = path.stat()
        digest = _sha256_file(path)
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise EvidenceInputError(f"legacy_oracle_{name}_changed_while_binding")
        components[name] = {
            "path": str(path),
            "bytes": after.st_size,
            "sha256": digest,
        }
    return {
        "schema_version": "costflow.sqlite_wal_triplet.v1",
        "components": components,
        "binding_sha256": canonical_hash(components),
    }


def _release_identity(commit: str, tree: str, archive_sha256: str) -> dict[str, str]:
    identity = {
        "commit": str(commit or "").strip().lower(),
        "tree": str(tree or "").strip().lower(),
        "source_archive_sha256": str(archive_sha256 or "").strip().lower(),
    }
    if _HEX40.fullmatch(identity["commit"]) is None:
        raise EvidenceInputError("release_commit_invalid")
    if _HEX40.fullmatch(identity["tree"]) is None:
        raise EvidenceInputError("release_tree_invalid")
    if _HEX64.fullmatch(identity["source_archive_sha256"]) is None:
        raise EvidenceInputError("source_archive_sha256_invalid")
    return identity


def _verify_repo_identity(identity: Mapping[str, str]) -> None:
    """Require the producer working tree itself to be the bound clean commit."""
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        tree = subprocess.run(
            ["git", "rev-parse", "HEAD^{tree}"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--short", "--untracked-files=all"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise EvidenceInputError("release_repository_identity_unreadable") from exc
    if head != identity["commit"] or tree != identity["tree"] or status:
        raise EvidenceInputError("release_repository_identity_mismatch")


def load_active_source_manifest(path: Path) -> list[dict[str, Any]]:
    """Load normalized active identities without retaining raw business values."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceInputError("active_source_manifest_unreadable") from exc
    rows = payload.get("records") if isinstance(payload, Mapping) else None
    if not isinstance(rows, list):
        raise EvidenceInputError("active_source_records_missing")
    normalized: list[dict[str, Any]] = []
    identities: set[tuple[str, str]] = set()
    for index, raw in enumerate(rows):
        if not isinstance(raw, Mapping):
            raise EvidenceInputError(f"active_source_record_malformed:{index}")
        source_key = str(raw.get("source_key") or "").strip()
        record_key = str(raw.get("record_key") or "").strip()
        revision = raw.get("revision")
        if source_key not in PRODUCTION_SOURCE_COUNTS or not record_key:
            raise EvidenceInputError(f"active_source_identity_invalid:{index}")
        if raw.get("is_deleted") not in (False, 0, "0"):
            raise EvidenceInputError(f"active_source_contains_deleted:{index}")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise EvidenceInputError(f"active_source_revision_invalid:{index}")
        identity = (source_key, record_key)
        if identity in identities:
            raise EvidenceInputError(f"active_source_identity_duplicate:{index}")
        identities.add(identity)
        normalized.append(
            {
                "source_key": source_key,
                "record_key": record_key,
                "revision": revision,
            }
        )
    normalized.sort(key=lambda item: (item["source_key"], item["record_key"]))
    counts = Counter(item["source_key"] for item in normalized)
    if len(normalized) != PRODUCTION_ACTIVE_ROWS:
        raise EvidenceInputError("active_source_record_count_mismatch")
    if dict(counts) != PRODUCTION_SOURCE_COUNTS:
        raise EvidenceInputError("active_source_partition_count_mismatch")
    return normalized


def build_scenario(
    records: Sequence[Mapping[str, Any]],
    *,
    release_identity: Mapping[str, str],
    project_master_revision: int,
    cost_code_dict_revision: int,
    parent_amounts: Mapping[str, Any],
    producer_inputs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if project_master_revision < 1 or cost_code_dict_revision < 1:
        raise EvidenceInputError("authority_revision_invalid")
    if not parent_amounts:
        raise EvidenceInputError("parent_amounts_missing")
    normalized = [dict(item) for item in records]
    source_counts = Counter(str(item["source_key"]) for item in normalized)
    scenario = {
        "all_active_source": True,
        "normalized_source_records": normalized,
        "active_source_manifest": {
            "record_count": len(normalized),
            "source_counts": dict(source_counts),
            "content_hash": canonical_evidence_hash(normalized),
        },
        "release_identity": dict(release_identity),
        "project_master_revision": project_master_revision,
        "project_master_manifest": {
            "active_record_count": PRODUCTION_PROJECT_MASTER_ACTIVE_ROWS,
            "max_revision": project_master_revision,
        },
        "cost_code_dict_revision": cost_code_dict_revision,
        "parent_amounts": dict(parent_amounts),
        "operation_sequence": list(REQUIRED_OPERATION_SEQUENCE),
    }
    if producer_inputs is not None:
        scenario["producer_inputs"] = dict(producer_inputs)
    return scenario


def bind_parent_amounts_to_canonical_source(
    canonical_raw_path: Path,
    declared_parent_amounts: Mapping[str, Any],
) -> dict[str, str]:
    """Bind conservation amounts to explicit source splits before top-level totals."""
    try:
        payload = json.loads(canonical_raw_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceInputError("canonical_parent_amounts_unreadable") from exc
    rows = payload.get("records") if isinstance(payload, Mapping) else None
    if not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows):
        raise EvidenceInputError("canonical_parent_amounts_records_invalid")
    declared = {str(key): value for key, value in declared_parent_amounts.items()}
    expected_identities = {
        f"{str(row.get('source_key') or '').strip()}:{str(row.get('record_key') or '').strip()}"
        for row in rows
    }
    if "" in expected_identities or set(declared) != expected_identities:
        raise EvidenceInputError("canonical_parent_amounts_identity_mismatch")
    bound: dict[str, str] = {}
    for row in rows:
        identity = f"{str(row.get('source_key')).strip()}:{str(row.get('record_key')).strip()}"
        fields = row.get("canonical_fields")
        if not isinstance(fields, Mapping):
            raise EvidenceInputError("canonical_parent_amounts_fields_invalid")
        explicit = [part.strip() for part in str(fields.get("flow_split_amount") or "").split("|")]
        explicit = [part for part in explicit if part]
        if len(explicit) >= 2:
            try:
                value = sum(
                    (Decimal(part.replace(",", "").replace("$", "")) for part in explicit),
                    Decimal(),
                )
            except InvalidOperation as exc:
                raise EvidenceInputError("canonical_parent_split_amount_invalid") from exc
        else:
            try:
                value = Decimal(str(declared[identity]))
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise EvidenceInputError("declared_parent_amount_invalid") from exc
        if not value.is_finite():
            raise EvidenceInputError("canonical_parent_amount_nonfinite")
        bound[identity] = format(value, "f")
    return bound


def _load_input_object(path: Path, *, error_code: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceInputError(error_code) from exc
    if not isinstance(payload, Mapping):
        raise EvidenceInputError(error_code)
    return dict(payload)


def _tracked_adapter_spec(
    repo_path: str,
    *,
    expected_commit: str,
    root: Path = ROOT,
) -> dict[str, Any]:
    blob_id, committed_bytes = _git_blob_bytes(
        commit=expected_commit,
        repo_path=repo_path,
        root=root,
    )
    script = (root / repo_path).resolve()
    if not script.is_file():
        raise EvidenceInputError("adapter_exact_h_binding_mismatch")
    worktree_blob_id = _git_worktree_blob_id(
        repo_path=repo_path,
        script=script,
        root=root,
    )
    if worktree_blob_id != blob_id:
        raise EvidenceInputError("adapter_exact_h_binding_mismatch")
    return {
        "argv": ["{python}", "{adapter}", "--scenario", "{scenario}", "--output", "{output}"],
        "timeout_seconds": 7200,
        "tracked_script": str(script),
        "tracked_repo_path": repo_path,
        "tracked_git_blob": blob_id,
        "tracked_sha256": _sha256_bytes(committed_bytes),
    }


def _git_blob_bytes(
    *,
    commit: str,
    repo_path: str,
    root: Path = ROOT,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> tuple[str, bytes]:
    normalized = str(repo_path or "").replace("\\", "/").strip("/")
    if not normalized or normalized.startswith("../") or "/../" in normalized:
        raise EvidenceInputError("adapter_tracked_path_invalid")
    try:
        blob_id = runner(
            ["git", "rev-parse", f"{commit}:{normalized}"],
            cwd=root,
            check=True,
            capture_output=True,
        ).stdout.decode().strip().lower()
        blob = runner(
            ["git", "cat-file", "blob", blob_id],
            cwd=root,
            check=True,
            capture_output=True,
        ).stdout
    except (OSError, UnicodeError, subprocess.CalledProcessError) as exc:
        raise EvidenceInputError("adapter_not_tracked_at_exact_h") from exc
    if _HEX40.fullmatch(blob_id) is None:
        raise EvidenceInputError("adapter_git_blob_invalid")
    return blob_id, blob


def _git_worktree_blob_id(
    *,
    repo_path: str,
    script: Path,
    root: Path = ROOT,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> str:
    """Hash checked-out bytes through the exact path's Git clean filters."""
    normalized = str(repo_path or "").replace("\\", "/").strip("/")
    if not normalized or normalized.startswith("../") or "/../" in normalized:
        raise EvidenceInputError("adapter_tracked_path_invalid")
    try:
        blob_id = (
            runner(
                ["git", "hash-object", f"--path={normalized}", str(script)],
                cwd=root,
                check=True,
                capture_output=True,
            )
            .stdout.decode()
            .strip()
            .lower()
        )
    except (OSError, UnicodeError, subprocess.CalledProcessError) as exc:
        raise EvidenceInputError("adapter_worktree_binding_unreadable") from exc
    if _HEX40.fullmatch(blob_id) is None:
        raise EvidenceInputError("adapter_worktree_git_blob_invalid")
    return blob_id


def run_adapter(
    spec: Mapping[str, Any],
    *,
    scenario_path: Path,
    output_path: Path,
    side: str,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    replacements = {
        "{python}": sys.executable,
        "{adapter}": str(spec["tracked_script"]),
        "{scenario}": str(scenario_path),
        "{output}": str(output_path),
        "{side}": side,
    }
    argv = []
    for raw in spec["argv"]:
        value = str(raw)
        for marker, replacement in replacements.items():
            value = value.replace(marker, replacement)
        argv.append(value)
    if output_path.exists():
        raise EvidenceInputError("adapter_output_exists")
    try:
        completed = runner(
            argv,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=int(spec["timeout_seconds"]),
            shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EvidenceRuntimeError(f"{side}_adapter_execution_failed") from exc
    if completed.returncode != 0 or not output_path.is_file():
        raise EvidenceRuntimeError(f"{side}_adapter_failed")
    try:
        payload = json.loads(output_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceRuntimeError(f"{side}_adapter_output_invalid") from exc
    if not isinstance(payload, Mapping):
        raise EvidenceRuntimeError(f"{side}_adapter_output_invalid")
    _reject_sensitive_evidence(payload)
    evidence = dict(payload)
    if "producer_binding" in evidence:
        raise EvidenceRuntimeError(f"{side}_producer_binding_reserved")
    evidence["producer_binding"] = {
        "scenario_sha256": _sha256_file(scenario_path),
        "argv_sha256": _sha256_bytes(_canonical_bytes(argv)),
        "stdout_bytes": len(completed.stdout.encode("utf-8")),
        "stdout_sha256": _sha256_bytes(completed.stdout.encode("utf-8")),
        "stderr_bytes": len(completed.stderr.encode("utf-8")),
        "stderr_sha256": _sha256_bytes(completed.stderr.encode("utf-8")),
        "returncode": int(completed.returncode),
        "tracked_repo_path": spec["tracked_repo_path"],
        "tracked_git_blob": spec["tracked_git_blob"],
        "tracked_sha256": spec["tracked_sha256"],
    }
    return evidence


def validate_adapter_evidence(
    evidence: Mapping[str, Any],
    *,
    side: str,
    scenario: Mapping[str, Any],
) -> None:
    expected_path = "legacy_canonical_pure" if side == "legacy" else "cloud_api_job_postgres"
    if evidence.get("execution_path") != expected_path:
        raise EvidenceRuntimeError(f"{side}_execution_path_invalid")
    binding = evidence.get("input_binding")
    manifest = scenario["active_source_manifest"]
    expected_binding = {
        "source_content_hash": manifest["content_hash"],
        "project_master_revision": scenario["project_master_revision"],
        "project_master_manifest": scenario["project_master_manifest"],
        "cost_code_dict_revision": scenario["cost_code_dict_revision"],
        **scenario["release_identity"],
    }
    if not isinstance(binding, Mapping) or dict(binding) != expected_binding:
        raise EvidenceRuntimeError(f"{side}_input_binding_mismatch")
    invocations = evidence.get("rule_invocations")
    if not isinstance(invocations, list):
        raise EvidenceRuntimeError(f"{side}_rule_invocations_missing")
    passed_rules = {
        str(item.get("rule_id"))
        for item in invocations
        if isinstance(item, Mapping) and item.get("status") == "passed"
    }
    if passed_rules != REQUIRED_RULE_IDS:
        raise EvidenceRuntimeError(f"{side}_rule_invocations_incomplete")
    for item in invocations:
        if not isinstance(item, Mapping) or _HEX64.fullmatch(
            str(item.get("result_hash") or "").lower()
        ) is None:
            raise EvidenceRuntimeError(f"{side}_rule_receipt_invalid")
        if side == "legacy" and item.get("oracle_source") not in {
            "ORACLE_2_1_27",
            "SHARED_CANONICAL",
            "INDEPENDENT_USER_APPROVED",
        }:
            raise EvidenceRuntimeError("legacy_oracle_source_invalid")
        if side == "cloud" and not str(item.get("producer") or "").strip():
            raise EvidenceRuntimeError("cloud_rule_producer_invalid")
    for key in ("differential_fixtures", "operations", "views", "leaf_rows"):
        if key not in evidence:
            raise EvidenceRuntimeError(f"{side}_{key}_missing")
    if set((evidence.get("operations") or {}).keys()) != set(REQUIRED_OPERATION_SEQUENCE):
        raise EvidenceRuntimeError(f"{side}_operation_sequence_incomplete")
    if side == "legacy":
        operation_sources = evidence.get("operation_oracle_sources")
        if not isinstance(operation_sources, Mapping) or set(operation_sources) != set(
            REQUIRED_OPERATION_SEQUENCE
        ):
            raise EvidenceRuntimeError("legacy_operation_oracle_sources_incomplete")
        if set(operation_sources.values()) != {"INDEPENDENT_USER_APPROVED"}:
            raise EvidenceRuntimeError("legacy_operation_oracle_source_invalid")
        fixture_sources = evidence.get("fixture_oracle_sources")
        if not isinstance(fixture_sources, Mapping) or set(fixture_sources) != set(
            CLOUD_FIXTURE_EVIDENCE
        ):
            raise EvidenceRuntimeError("legacy_fixture_oracle_sources_incomplete")
        if any(
            source
            not in {"ORACLE_2_1_27", "SHARED_CANONICAL", "INDEPENDENT_USER_APPROVED"}
            for source in fixture_sources.values()
        ):
            raise EvidenceRuntimeError("legacy_fixture_oracle_source_invalid")
    if set((evidence.get("views") or {}).keys()) != set(REQUIRED_VIEW_KEYS):
        raise EvidenceRuntimeError(f"{side}_view_set_incomplete")
    if side == "legacy":
        view_sources = evidence.get("view_oracle_sources")
        if not isinstance(view_sources, Mapping) or set(view_sources) != set(REQUIRED_VIEW_KEYS):
            raise EvidenceRuntimeError("legacy_view_oracle_sources_incomplete")
        if any(
            source
            not in {"ORACLE_2_1_27", "SHARED_CANONICAL", "INDEPENDENT_USER_APPROVED"}
            for source in view_sources.values()
        ):
            raise EvidenceRuntimeError("legacy_view_oracle_source_invalid")
    leaves = evidence.get("leaf_rows")
    if not isinstance(leaves, list) or not leaves or any(
        not isinstance(row, Mapping) or set(row) != set(LEAF_COMPARISON_FIELDS)
        for row in leaves
    ):
        raise EvidenceRuntimeError(f"{side}_leaf_contract_invalid")
    if side == "cloud":
        trace = evidence.get("execution_trace")
        if not isinstance(trace, Mapping):
            raise EvidenceRuntimeError("cloud_execution_trace_missing")
        requests = trace.get("api_requests")
        jobs = trace.get("jobs")
        if not isinstance(requests, list) or not requests:
            raise EvidenceRuntimeError("cloud_api_trace_missing")
        if not any(
            isinstance(item, Mapping)
            and item.get("method") == "POST"
            and str(item.get("path") or "").startswith(("/imports", "/mutations", "/jobs"))
            and 200 <= int(item.get("status_code") or 0) < 300
            for item in requests
        ):
            raise EvidenceRuntimeError("cloud_api_trace_not_successful")
        if not isinstance(jobs, list) or not jobs or not all(
            isinstance(item, Mapping)
            and item.get("status") == "succeeded"
            and int(item.get("output_revision") or 0) > 0
            for item in jobs
        ):
            raise EvidenceRuntimeError("cloud_job_trace_not_terminal")


def inspect_cloud_postgres(
    dsn: str,
    *,
    scenario: Mapping[str, Any],
    cloud_evidence: Mapping[str, Any],
    connect: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Cross-check cloud claims against one exact loopback disposable database."""
    try:
        parsed = urlsplit(str(dsn or "").strip())
        host = str(parsed.hostname or "").lower()
        database = unquote(parsed.path).lstrip("/")
    except ValueError:
        raise EvidenceInputError("cloud_dsn_invalid") from None
    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or not parsed.username
        or host not in _LOOPBACK_HOSTS
        or parsed.port is None
        or not database.startswith("costflow_semantic_")
    ):
        raise EvidenceInputError("cloud_target_not_disposable_loopback")
    if connect is None:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise EvidenceRuntimeError("psycopg_unavailable") from exc
        def connect(value: str) -> Any:
            return psycopg.connect(value, row_factory=dict_row)
    trace = cloud_evidence["execution_trace"]
    operation_ids = sorted(
        {
            str(item.get("operation_id") or "")
            for item in trace["api_requests"]
            if isinstance(item, Mapping) and str(item.get("operation_id") or "")
        }
    )
    job_ids = sorted(
        {
            str(item.get("job_id") or "")
            for item in trace["jobs"]
            if isinstance(item, Mapping) and str(item.get("job_id") or "")
        }
    )
    if not operation_ids or not job_ids:
        raise EvidenceRuntimeError("cloud_trace_identity_missing")
    try:
        with connect(dsn) as connection, connection.cursor() as cur:
            cur.execute("select current_database() as database, version() as server_version")
            identity = dict(cur.fetchone() or {})
            if identity.get("database") != database:
                raise EvidenceRuntimeError("cloud_database_identity_mismatch")
            cur.execute(
                """select source_key,record_key,revision from source_transactions
                where coalesce(is_deleted,0)=0 order by source_key,record_key"""
            )
            db_records = [dict(row) for row in cur.fetchall()]
            cur.execute(
                """select count(*)::bigint as active_record_count,
                coalesce(max(revision),0) as max_revision
                from cloud_project_master where org_id='local' and coalesce(is_deleted,0)=0"""
            )
            project_manifest = dict(cur.fetchone() or {})
            cur.execute(
                """select coalesce(max(revision),0) as revision
                from cloud_cost_code_dict where org_id='local' and coalesce(is_deleted,0)=0"""
            )
            cost_revision = int((cur.fetchone() or {}).get("revision") or 0)
            cur.execute(
                """select operation_id from business_mutations
                where operation_id=any(%s::text[])
                union
                select operation_id from business_compute_jobs
                where operation_id=any(%s::text[])""",
                (operation_ids, operation_ids),
            )
            observed_operations = {str(row["operation_id"]) for row in cur.fetchall()}
            cur.execute(
                """select job_id,status,output_revision from business_compute_jobs
                where job_id=any(%s::text[])""",
                (job_ids,),
            )
            observed_jobs = {str(row["job_id"]): dict(row) for row in cur.fetchall()}
    except EvidenceRuntimeError:
        raise
    except Exception:  # noqa: BLE001 - do not expose database exception text
        raise EvidenceRuntimeError("cloud_postgres_readback_failed") from None
    expected_records = list(scenario["normalized_source_records"])
    if db_records != expected_records:
        raise EvidenceRuntimeError("cloud_source_manifest_mismatch")
    if project_manifest != scenario["project_master_manifest"]:
        raise EvidenceRuntimeError("cloud_project_master_revision_mismatch")
    if cost_revision != scenario["cost_code_dict_revision"]:
        raise EvidenceRuntimeError("cloud_cost_code_revision_mismatch")
    if observed_operations != set(operation_ids):
        raise EvidenceRuntimeError("cloud_api_operation_readback_mismatch")
    if set(observed_jobs) != set(job_ids) or not all(
        row.get("status") == "succeeded" and int(row.get("output_revision") or 0) > 0
        for row in observed_jobs.values()
    ):
        raise EvidenceRuntimeError("cloud_job_readback_mismatch")
    return {
        "engine": "postgresql",
        "mode": "shadow",
        "source_record_count": len(db_records),
        "project_master_manifest": project_manifest,
        "database_fingerprint": _sha256_bytes(
            f"{database}|{identity.get('server_version', '')}".encode()
        ),
        "api_operation_count": len(observed_operations),
        "succeeded_job_count": len(observed_jobs),
    }


class _StaticRunner:
    def __init__(self, payload: Mapping[str, Any]) -> None:
        self._payload = dict(payload)

    def run(self, scenario: dict[str, Any]) -> dict[str, Any]:
        del scenario
        return dict(self._payload)


def _reject_sensitive_evidence(value: Any, *, path: str = "$") -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if _SENSITIVE_KEY.search(str(key)):
                raise EvidenceRuntimeError(f"sensitive_evidence_key:{path}.{key}")
            _reject_sensitive_evidence(child, path=f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_sensitive_evidence(child, path=f"{path}[{index}]")
    elif isinstance(value, str) and _URL_CREDENTIAL.search(value):
        raise EvidenceRuntimeError(f"sensitive_evidence_value:{path}")


def _write_new(path: Path, payload: Mapping[str, Any]) -> dict[str, Any]:
    if path.exists() or not path.parent.is_dir():
        raise EvidenceInputError("output_path_not_new")
    raw = _canonical_bytes(dict(payload))
    with path.open("xb") as stream:
        stream.write(raw)
    return {"path": str(path), "bytes": len(raw), "sha256": _sha256_bytes(raw)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--active-source-manifest", required=True, type=Path)
    parser.add_argument("--parent-amounts", required=True, type=Path)
    parser.add_argument("--canonical-raw", required=True, type=Path)
    parser.add_argument("--legacy-root", required=True, type=Path)
    parser.add_argument("--legacy-db", required=True, type=Path)
    parser.add_argument("--operation-inputs", required=True, type=Path)
    parser.add_argument("--runtime-scope", required=True, type=Path)
    parser.add_argument("--cloud-dsn-env", default="COSTFLOW_SEMANTIC_CLOUD_DSN")
    parser.add_argument("--cloud-dsn-password-file-env", default="")
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--expected-tree", required=True)
    parser.add_argument("--expected-source-archive-sha256", required=True)
    parser.add_argument("--project-master-revision", required=True, type=int)
    parser.add_argument("--cost-code-dict-revision", required=True, type=int)
    parser.add_argument("--scenario-out", required=True, type=Path)
    parser.add_argument("--legacy-out", required=True, type=Path)
    parser.add_argument("--cloud-out", required=True, type=Path)
    parser.add_argument("--gate-out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if not _SAFE_ENV_NAME.fullmatch(args.cloud_dsn_env):
            raise EvidenceInputError("cloud_dsn_env_invalid")
        outputs = (args.scenario_out, args.legacy_out, args.cloud_out, args.gate_out)
        if len(set(path.resolve(strict=False) for path in outputs)) != len(outputs):
            raise EvidenceInputError("output_paths_not_distinct")
        identity = _release_identity(
            args.expected_commit,
            args.expected_tree,
            args.expected_source_archive_sha256,
        )
        _verify_repo_identity(identity)
        records = load_active_source_manifest(args.active_source_manifest)
        parent_amounts = json.loads(args.parent_amounts.read_text(encoding="utf-8"))
        if not isinstance(parent_amounts, Mapping):
            raise EvidenceInputError("parent_amounts_invalid")
        parent_amounts = bind_parent_amounts_to_canonical_source(
            args.canonical_raw,
            parent_amounts,
        )
        producer_inputs = {
            "canonical_raw": {
                "path": str(args.canonical_raw.resolve()),
                "sha256": _sha256_file(args.canonical_raw),
            },
            "legacy_root": str(args.legacy_root.resolve()),
            "legacy_oracle_db": _sqlite_triplet_binding(args.legacy_db),
            "operation_inputs": _load_input_object(
                args.operation_inputs, error_code="operation_inputs_unreadable"
            ),
            "runtime_scope": _load_input_object(
                args.runtime_scope, error_code="runtime_scope_unreadable"
            ),
        }
        scenario = build_scenario(
            records,
            release_identity=identity,
            project_master_revision=args.project_master_revision,
            cost_code_dict_revision=args.cost_code_dict_revision,
            parent_amounts=parent_amounts,
            producer_inputs=producer_inputs,
        )
        _write_new(args.scenario_out, scenario)
        with tempfile.TemporaryDirectory(prefix="costflow-semantic-evidence-") as temp_dir:
            legacy_temp = Path(temp_dir) / "legacy.json"
            cloud_temp = Path(temp_dir) / "cloud.json"
            legacy = run_adapter(
                _tracked_adapter_spec(LEGACY_ADAPTER_PATH, expected_commit=identity["commit"]),
                scenario_path=args.scenario_out,
                output_path=legacy_temp,
                side="legacy",
            )
            cloud = run_adapter(
                _tracked_adapter_spec(CLOUD_ADAPTER_PATH, expected_commit=identity["commit"]),
                scenario_path=args.scenario_out,
                output_path=cloud_temp,
                side="cloud",
            )
            validate_adapter_evidence(legacy, side="legacy", scenario=scenario)
            validate_adapter_evidence(cloud, side="cloud", scenario=scenario)
            dsn = load_terminal_dsn(
                dsn_env=args.cloud_dsn_env,
                password_file_env=args.cloud_dsn_password_file_env,
                database_prefix="costflow_semantic_",
            ).value()
            cloud["postgres_binding"] = inspect_cloud_postgres(
                dsn,
                scenario=scenario,
                cloud_evidence=cloud,
            )
            _write_new(args.legacy_out, legacy)
            _write_new(args.cloud_out, cloud)
        result = run_business_semantic_parity_gate(
            matrix=load_migration_matrix(),
            scenario=scenario,
            legacy_runner=_StaticRunner(legacy),
            cloud_runner=_StaticRunner(cloud),
        )
        gate = write_semantic_parity_evidence(args.gate_out, result)
        summary = {
            "schema_version": SCHEMA_VERSION,
            "ready": result["ready"],
            "release_identity": identity,
            "active_source_rows": len(records),
            "source_counts": PRODUCTION_SOURCE_COUNTS,
            "artifacts": {
                "scenario": {"path": str(args.scenario_out), "sha256": _sha256_file(args.scenario_out)},
                "legacy": {"path": str(args.legacy_out), "sha256": _sha256_file(args.legacy_out)},
                "cloud": {"path": str(args.cloud_out), "sha256": _sha256_file(args.cloud_out)},
                "gate": gate,
            },
        }
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        return 0 if result["ready"] else 1
    except (EvidenceInputError, EvidenceRuntimeError) as exc:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "ready": False,
                    "error_code": str(exc).split(":", 1)[0],
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 2
    except (TerminalCredentialError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps(safe_error_payload(exc), ensure_ascii=False, sort_keys=True))
        return 2
    except Exception as exc:
        print(json.dumps(safe_error_payload(exc), ensure_ascii=False, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

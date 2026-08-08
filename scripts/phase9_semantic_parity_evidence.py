#!/usr/bin/env python3
"""Collect fail-closed BUSINESS_SEMANTIC_PARITY_GATE runner evidence.

This module is deliberately an execution harness, not another semantic oracle.  It
builds the one release-bound scenario from the complete active-source manifest,
executes the composite historical and cloud-API/job adapters as real
subprocesses, proves the cloud adapter's operation/job claims against one
loopback PostgreSQL target, and feeds the resulting evidence into the existing
parity gate.

Secrets are accepted only through a named environment variable or an ACL-protected
DPAPI file named by environment.  The DSN, adapter output streams and raw business
rows are never copied into evidence.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from business_api.performance_evidence_binding import (  # noqa: E402
    collect_all_readiness,
)
from business_api.semantic_parity import (  # noqa: E402
    LEAF_COMPARISON_FIELDS,
    REQUIRED_OPERATION_SEQUENCE,
    REQUIRED_ORACLE_PROFILES,
    REQUIRED_RULE_IDS,
    REQUIRED_VIEW_KEYS,
    canonical_evidence_hash,
    load_migration_matrix,
    oracle_rule_audit_metadata,
    run_business_semantic_parity_gate,
    write_semantic_parity_evidence,
)
from business_api.semantic_parity_producers import (  # noqa: E402
    CLOUD_FIXTURE_EVIDENCE,
    CLOUD_OPERATION_METHOD,
    CLOUD_OPERATION_PATH,
    canonical_hash,
    oracle_profile_contract_hash,
    verify_oracle_root,
)
from business_api.semantic_view_surface import (  # noqa: E402
    COMPOSITE_VIEW_KEYS,
    SemanticViewSurfaceError,
    rebuild_actual_view_surface,
    reference_view_surface,
)
from costflow.constants import (  # noqa: E402
    FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS,
)
from scripts.phase9_semantic_parity_cloud_adapter import (  # noqa: E402
    SEMANTIC_CLEANUP_DSN_ENV,
    SEMANTIC_LOOPBACK_RUNTIME_ENV,
    SEMANTIC_LOOPBACK_SERVER_ENV,
    _semantic_runtime_contract,
)
from scripts.phase9_terminal_credentials import (  # noqa: E402
    TerminalCredentialError,
    assert_secret_free_command,
    load_terminal_dsn,
    safe_error_payload,
    safe_evidence_value,
    safe_exception_evidence,
    safe_subprocess_evidence,
)

SCHEMA_VERSION = "costflow.semantic_parity_evidence_runner.v1"
RELEASE_VERSION = "2.2.2"
LEGACY_ADAPTER_PATH = "scripts/phase9_semantic_parity_legacy_adapter.py"
CLOUD_ADAPTER_PATH = "scripts/phase9_semantic_parity_cloud_adapter.py"
PRODUCTION_SOURCE_COUNTS = dict(FLOW_PROJECTION_EXPECTED_PRODUCTION_SOURCE_COUNTS)
PRODUCTION_ACTIVE_ROWS = sum(PRODUCTION_SOURCE_COUNTS.values())
PRODUCTION_PROJECT_MASTER_ACTIVE_ROWS = 438
_HEX40 = re.compile(r"[0-9a-f]{40}")


def collect_readiness_diagnostics(
    expected_ids: Sequence[str],
    validator: Callable[[str], Mapping[str, Any] | None],
) -> dict[str, Any]:
    """Collect the Semantic family's finite readiness inventory."""
    return collect_all_readiness(
        family="Semantic",
        expected_ids=expected_ids,
        validator=validator,
    )


_HEX64 = re.compile(r"[0-9a-f]{64}")
_SAFE_ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,127}")
_SAFE_ERROR_CODE = re.compile(r"[a-z][a-z0-9_]{0,127}")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_SENSITIVE_KEY = re.compile(r"(?:password|secret|token|dsn|private.?key)", re.I)
_ALLOWED_BUSINESS_TOKEN_KEYS = frozenset(
    {
        "source_project_token",
        "source_project_tokens",
        "summary_source_project_tokens",
    }
)
_URL_CREDENTIAL = re.compile(r"(?:postgres(?:ql)?|https?)://[^\s/@:]+:[^\s/@]+@", re.I)
_SQLITE_COMPONENT_SUFFIXES = {"database": "", "wal": "-wal", "shm": "-shm"}
_MATURE_PARENT_AMOUNT_SOURCES = frozenset({"payment_lark", "speed_lark"})
_CURRENT_CLOUD_APPROVAL_REFERENCE = "user_plan:costflow_2_2_2_final_cloud_phase_0_9:2026-07-19"


class EvidenceInputError(ValueError):
    """Raised before a runner or database is allowed to execute."""


class EvidenceRuntimeError(RuntimeError):
    """Raised for a sanitized adapter/database failure."""

    def __init__(
        self,
        code: str,
        *,
        detail_code: str | None = None,
        child_outcome: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(code)
        self.detail_code = detail_code
        self.child_outcome = dict(child_outcome or {})


def _canonical_bytes(payload: Any) -> bytes:
    return (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_lower_hex64(value: Any) -> bool:
    text = str(value or "")
    return _HEX64.fullmatch(text) is not None and text == text.lower()


def _module_declared_symbols(path: Path) -> set[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, SyntaxError) as exc:
        raise EvidenceRuntimeError("legacy_oracle_module_source_invalid") from exc
    return {
        node.name
        for node in tree.body
        if isinstance(
            node,
            (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef),
        )
    }


def _validate_legacy_oracle_artifacts(
    binding: Mapping[str, Any],
    *,
    calculation_identity: Mapping[str, Any],
    label: str,
) -> None:
    root_binding = binding.get("calculation_root")
    if not isinstance(root_binding, Mapping):
        raise EvidenceRuntimeError(f"{label}_calculation_root_missing")
    root = Path(str(root_binding.get("path") or "")).resolve(strict=False)
    if not root.is_dir():
        raise EvidenceRuntimeError(f"{label}_calculation_root_unreadable")
    try:
        verified_identity = verify_oracle_root(
            root,
            profile_id="calculation_2_2_0_p1",
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise EvidenceRuntimeError(f"{label}_calculation_root_identity_invalid") from exc
    expected_root_binding = {"path": str(root), **dict(verified_identity)}
    if (
        dict(verified_identity) != dict(calculation_identity)
        or dict(root_binding) != expected_root_binding
    ):
        raise EvidenceRuntimeError(f"{label}_calculation_root_identity_invalid")
    input_hashes = binding.get("input_hashes")
    descriptors = binding.get("input_descriptors")
    if (
        not isinstance(input_hashes, Mapping)
        or not input_hashes
        or not isinstance(descriptors, Mapping)
        or set(descriptors) != set(input_hashes)
    ):
        raise EvidenceRuntimeError(f"{label}_input_descriptors_incomplete")
    for key, value_hash in input_hashes.items():
        descriptor = descriptors.get(key)
        if (
            not isinstance(key, str)
            or key != key.strip()
            or not key
            or not _is_lower_hex64(value_hash)
            or not isinstance(descriptor, Mapping)
            or set(descriptor) != {"schema_version", "payload", "sha256"}
            or descriptor.get("schema_version") != "costflow.canonical_oracle_input.v1"
            or descriptor.get("sha256") != value_hash
            or canonical_hash(descriptor.get("payload")) != value_hash
        ):
            raise EvidenceRuntimeError(f"{label}_input_descriptor_invalid")
    modules = binding.get("module_receipts")
    if not isinstance(modules, list) or not modules:
        raise EvidenceRuntimeError(f"{label}_module_receipts_incomplete")
    seen: set[tuple[str, str]] = set()
    for receipt in modules:
        if not isinstance(receipt, Mapping):
            raise EvidenceRuntimeError(f"{label}_module_receipt_invalid")
        module_name = str(receipt.get("module") or "")
        relative_path = str(receipt.get("relative_path") or "")
        symbols = receipt.get("symbols")
        module_identity = (module_name, relative_path)
        if (
            set(receipt) != {"module", "relative_path", "sha256", "symbols"}
            or not module_name.startswith("costflow.")
            or relative_path != f"{module_name.replace('.', '/')}.py"
            or not _is_lower_hex64(receipt.get("sha256"))
            or not isinstance(symbols, list)
            or not symbols
            or any(not isinstance(symbol, str) or not symbol.strip() for symbol in symbols)
            or len(set(symbols)) != len(symbols)
            or module_identity in seen
        ):
            raise EvidenceRuntimeError(f"{label}_module_receipt_invalid")
        seen.add(module_identity)
        module_path = (root / relative_path).resolve(strict=False)
        if (
            not module_path.is_file()
            or not module_path.is_relative_to(root)
            or _sha256_file(module_path) != receipt["sha256"]
        ):
            raise EvidenceRuntimeError(f"{label}_module_bytes_mismatch")
        declared = _module_declared_symbols(module_path)
        if not set(symbols).issubset(declared):
            raise EvidenceRuntimeError(f"{label}_module_symbols_missing")


def _source_archive_binding(path: Path) -> dict[str, Any]:
    resolved = path.resolve(strict=False)
    if not resolved.is_file():
        raise EvidenceInputError("source_archive_missing")
    before = resolved.stat()
    digest = _sha256_file(resolved)
    after = resolved.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise EvidenceInputError("source_archive_changed_while_binding")
    return {
        "path": str(resolved),
        "bytes": after.st_size,
        "sha256": digest,
    }


def _input_file_binding(path: Path, *, error_code: str) -> dict[str, Any]:
    resolved = path.resolve(strict=False)
    if not resolved.is_file():
        raise EvidenceInputError(f"{error_code}_missing")
    before = resolved.stat()
    digest = _sha256_file(resolved)
    after = resolved.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise EvidenceInputError(f"{error_code}_changed_while_binding")
    return {
        "path": str(resolved),
        "bytes": after.st_size,
        "sha256": digest,
    }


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


def _copy_bound_sqlite_triplet(
    binding: Mapping[str, Any],
    destination: Path,
) -> Path:
    components = binding.get("components")
    if not isinstance(components, Mapping):
        raise EvidenceInputError("legacy_oracle_binding_invalid")
    destination.parent.mkdir(parents=True, exist_ok=True)
    for name, suffix in _SQLITE_COMPONENT_SUFFIXES.items():
        component = components.get(name)
        if not isinstance(component, Mapping):
            raise EvidenceInputError("legacy_oracle_binding_invalid")
        source = Path(str(component.get("path") or "")).resolve(strict=False)
        expected_sha256 = str(component.get("sha256") or "").strip().lower()
        if not source.is_file() or _HEX64.fullmatch(expected_sha256) is None:
            raise EvidenceInputError("legacy_oracle_binding_invalid")
        target = Path(f"{destination}{suffix}")
        shutil.copy2(source, target)
        if _sha256_file(target) != expected_sha256:
            raise EvidenceInputError(f"legacy_oracle_{name}_copy_mismatch")
    return destination


def _release_identity(
    commit: str,
    tree: str,
    *,
    source_archive: Mapping[str, Any],
    canonical_snapshot: Mapping[str, Any],
    migration_ledger: Mapping[str, Any],
    fixture_manifest: Mapping[str, Any],
    runtime_manifest: Mapping[str, Any],
    oracle_profile_hash: str,
    database_fingerprint: str,
    canonical_snapshot_row_count: int,
) -> dict[str, Any]:
    identity = {
        "release_version": RELEASE_VERSION,
        "commit": str(commit or "").strip().lower(),
        "tree": str(tree or "").strip().lower(),
        "source_archive_path": str(source_archive.get("path") or "").strip(),
        "source_archive_sha256": str(source_archive.get("sha256") or "").strip().lower(),
        "canonical_snapshot_sha256": str(canonical_snapshot.get("sha256") or "").strip().lower(),
        "canonical_snapshot_row_count": int(canonical_snapshot_row_count),
        "migration_ledger_hash": str(migration_ledger.get("sha256") or "").strip().lower(),
        "fixture_manifest_sha256": str(fixture_manifest.get("sha256") or "").strip().lower(),
        "runtime_manifest_sha256": str(runtime_manifest.get("sha256") or "").strip().lower(),
        "oracle_profile_hash": str(oracle_profile_hash or "").strip().lower(),
        "database_fingerprint": str(database_fingerprint or "").strip().lower(),
    }
    if _HEX40.fullmatch(identity["commit"]) is None:
        raise EvidenceInputError("release_commit_invalid")
    if _HEX40.fullmatch(identity["tree"]) is None:
        raise EvidenceInputError("release_tree_invalid")
    for field in (
        "source_archive_sha256",
        "canonical_snapshot_sha256",
        "migration_ledger_hash",
        "fixture_manifest_sha256",
        "runtime_manifest_sha256",
        "oracle_profile_hash",
        "database_fingerprint",
    ):
        if _HEX64.fullmatch(identity[field]) is None:
            raise EvidenceInputError(f"{field}_invalid")
    if not identity["source_archive_path"]:
        raise EvidenceInputError("source_archive_path_invalid")
    if identity["canonical_snapshot_row_count"] != PRODUCTION_ACTIVE_ROWS:
        raise EvidenceInputError("canonical_snapshot_row_count_invalid")
    return identity


def _validated_git_identity(commit: str, tree: str) -> dict[str, str]:
    identity = {
        "commit": str(commit or "").strip().lower(),
        "tree": str(tree or "").strip().lower(),
    }
    if _HEX40.fullmatch(identity["commit"]) is None:
        raise EvidenceInputError("release_commit_invalid")
    if _HEX40.fullmatch(identity["tree"]) is None:
        raise EvidenceInputError("release_tree_invalid")
    return identity


def _oracle_profile_binding(
    *,
    recognition_root: Path,
    calculation_root: Path,
) -> dict[str, Any]:
    profile_hash = oracle_profile_contract_hash()
    recognition = verify_oracle_root(
        recognition_root,
        profile_id="recognition_2_1_27",
    )
    calculation = verify_oracle_root(
        calculation_root,
        profile_id="calculation_2_2_0_p1",
    )
    return {
        "recognition_root": {
            "path": str(recognition_root.resolve()),
            **recognition,
        },
        "calculation_root": {
            "path": str(calculation_root.resolve()),
            **calculation,
        },
        "oracle_profile_hash": profile_hash,
    }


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
    source_parent_amounts: Mapping[str, Any],
    producer_inputs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if project_master_revision < 1 or cost_code_dict_revision < 1:
        raise EvidenceInputError("authority_revision_invalid")
    if not parent_amounts:
        raise EvidenceInputError("parent_amounts_missing")
    if not source_parent_amounts:
        raise EvidenceInputError("source_parent_amounts_missing")
    if set(map(str, parent_amounts)) != set(map(str, source_parent_amounts)):
        raise EvidenceInputError("parent_amount_identity_mismatch")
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
        "source_parent_amounts": dict(source_parent_amounts),
        "operation_sequence": list(REQUIRED_OPERATION_SEQUENCE),
    }
    if producer_inputs is not None:
        scenario["producer_inputs"] = dict(producer_inputs)
    return scenario


def _mature_parent_amounts_from_legacy_db(
    legacy_db_path: Path,
    expected_identities: set[str],
) -> tuple[dict[str, str], dict[str, Any]]:
    resolved = legacy_db_path.resolve(strict=False)
    if not resolved.is_file():
        raise EvidenceInputError("legacy_parent_amount_database_missing")
    db: sqlite3.Connection | None = None
    try:
        db = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        transaction_rows = list(
            db.execute(
                """
                SELECT source_key, record_key
                  FROM flow_transactions
                 WHERE source_key IN ('payment_lark', 'speed_lark')
                 ORDER BY source_key, record_key
                """
            )
        )
        actual_identities = {
            f"{str(row['source_key'])}:{str(row['record_key'])}" for row in transaction_rows
        }
        if actual_identities != expected_identities:
            raise EvidenceInputError("legacy_parent_amount_identity_mismatch")
        amounts = {identity: Decimal("0") for identity in expected_identities}
        leaf_counts: Counter[str] = Counter()
        leaf_rows = db.execute(
            """
            SELECT flow.source_key, flow.record_key, split.split_amount
              FROM flow_transactions AS flow
              JOIN split_rows AS split
                ON split.record_key = flow.record_key
             WHERE flow.source_key IN ('payment_lark', 'speed_lark')
               AND split.is_deleted = 0
               AND NOT EXISTS (
                    SELECT 1
                      FROM split_rows AS child
                     WHERE child.parent_row_id = split.row_id
                       AND child.is_deleted = 0
               )
             ORDER BY flow.source_key, flow.record_key, split.row_id
            """
        )
        for row in leaf_rows:
            identity = f"{str(row['source_key'])}:{str(row['record_key'])}"
            try:
                amount = Decimal(str(row["split_amount"]))
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise EvidenceInputError("legacy_parent_amount_invalid") from exc
            if not amount.is_finite():
                raise EvidenceInputError("legacy_parent_amount_nonfinite")
            amounts[identity] += amount
            leaf_counts[identity] += 1
    except sqlite3.Error as exc:
        raise EvidenceInputError("legacy_parent_amount_database_invalid") from exc
    finally:
        if db is not None:
            db.close()
    if set(leaf_counts) != expected_identities:
        raise EvidenceInputError("legacy_parent_amount_leaf_coverage_invalid")
    normalized = {
        identity: format(amounts[identity], "f") for identity in sorted(expected_identities)
    }
    source_counts = Counter(identity.split(":", 1)[0] for identity in normalized)
    return normalized, {
        "schema_version": "costflow.mature_parent_amounts.v1",
        "record_count": len(normalized),
        "leaf_count": sum(leaf_counts.values()),
        "source_counts": dict(sorted(source_counts.items())),
        "effective_parent_amounts_sha256": canonical_hash(normalized),
    }


def build_parent_amount_binding(
    canonical_raw_path: Path,
    declared_parent_amounts: Mapping[str, Any],
    *,
    legacy_db_path: Path | None = None,
) -> dict[str, Any]:
    """Bind effective conservation amounts and raw source amounts separately.

    ``declared_parent_amounts`` comes from the mature business oracle and may
    contain a persisted user amount override.  The canonical archive amount is
    retained independently so the cloud adapter can prove that the disposable
    PostgreSQL source snapshot itself has not drifted.
    """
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
    effective: dict[str, str] = {}
    source: dict[str, str] = {}
    for row in rows:
        identity = f"{str(row.get('source_key')).strip()}:{str(row.get('record_key')).strip()}"
        fields = row.get("canonical_fields")
        if not isinstance(fields, Mapping):
            raise EvidenceInputError("canonical_parent_amounts_fields_invalid")
        raw_amount = fields.get("amount")
        if raw_amount in (None, ""):
            raw_amount = declared[identity]
        try:
            source_value = Decimal(str(raw_amount).replace(",", "").replace("$", ""))
            effective_value = Decimal(str(declared[identity]).replace(",", "").replace("$", ""))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise EvidenceInputError("canonical_parent_amount_invalid") from exc
        if not source_value.is_finite() or not effective_value.is_finite():
            raise EvidenceInputError("canonical_parent_amount_nonfinite")
        source[identity] = format(source_value, "f")
        effective[identity] = format(effective_value, "f")
    result: dict[str, Any] = {
        "effective_parent_amounts": effective,
        "source_parent_amounts": source,
    }
    if legacy_db_path is not None:
        mature_identities = {
            identity
            for identity in expected_identities
            if identity.split(":", 1)[0] in _MATURE_PARENT_AMOUNT_SOURCES
        }
        mature, receipt = _mature_parent_amounts_from_legacy_db(
            legacy_db_path,
            mature_identities,
        )
        receipt["declared_difference_count"] = sum(
            Decimal(effective[identity]) != Decimal(amount) for identity, amount in mature.items()
        )
        effective.update(mature)
        result["mature_oracle_receipt"] = receipt
    return result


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
        blob_id = (
            runner(
                ["git", "rev-parse", f"{commit}:{normalized}"],
                cwd=root,
                check=True,
                capture_output=True,
            )
            .stdout.decode()
            .strip()
            .lower()
        )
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
    failure_output_path: Path | None = None,
    side: str,
    env: Mapping[str, str] | None = None,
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
            env=dict(env) if env is not None else None,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        if failure_output_path is not None:
            _write_new(
                failure_output_path,
                {
                    "schema_version": SCHEMA_VERSION,
                    "ready": False,
                    "error_code": f"{side}_adapter_execution_failed",
                    "child_outcome": safe_subprocess_evidence(
                        f"{side}_adapter",
                        stage="adapter_execution",
                        returncode=None,
                        stdout=getattr(exc, "stdout", None),
                        stderr=getattr(exc, "stderr", None),
                        error=exc,
                        environment=env,
                    ),
                },
            )
        raise EvidenceRuntimeError(f"{side}_adapter_execution_failed") from exc
    if completed.returncode != 0 or not output_path.is_file():
        detail_code = _safe_child_error_code(completed)
        child_output: Any = None
        if output_path.is_file():
            try:
                child_output = json.loads(output_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                child_output = {"status": "unreadable"}
        if failure_output_path is not None:
            _write_new(
                failure_output_path,
                {
                    "schema_version": SCHEMA_VERSION,
                    "ready": False,
                    "error_code": f"{side}_adapter_failed",
                    "detail_code": detail_code,
                    "child_outcome": safe_subprocess_evidence(
                        f"{side}_adapter",
                        stage="adapter_execution",
                        returncode=completed.returncode,
                        stdout=completed.stdout,
                        stderr=completed.stderr,
                        environment=env,
                    ),
                    "child_output": safe_evidence_value(
                        child_output,
                        environment=env,
                    ),
                },
            )
        raise EvidenceRuntimeError(
            f"{side}_adapter_failed",
            detail_code=detail_code,
        )
    try:
        with output_path.open(encoding="utf-8") as stream:
            payload = json.load(stream)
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


def _semantic_loopback_runtime_command(api_url: str) -> list[str]:
    """Build the secret-free tracked runtime command for one validated URL."""

    parsed = urlsplit(api_url)
    if parsed.hostname is None or parsed.port is None:
        raise EvidenceInputError("runtime_api_url_invalid")
    return [
        sys.executable,
        "-m",
        "scripts.phase9_semantic_parity_cloud_adapter",
        "--serve-loopback",
    ]


@contextlib.contextmanager
def managed_semantic_loopback_runtime(
    contract_path: Path,
    *,
    release_identity: Mapping[str, Any],
    database_fingerprint: str,
    dsn_env: str,
    popen: Callable[..., Any] = subprocess.Popen,
    health_open: Callable[..., Any] = urllib.request.urlopen,
    failure_recorder: Callable[[Mapping[str, Any]], None] | None = None,
) -> Any:
    """Start and always stop the exact local API bound to formal evidence."""

    contract = _semantic_runtime_contract(contract_path)
    if dict(contract["release_identity"]) != dict(release_identity):
        raise EvidenceInputError("runtime_release_identity_mismatch")
    if contract["database_fingerprint"] != str(database_fingerprint).strip().lower():
        raise EvidenceInputError("runtime_database_fingerprint_mismatch")
    if contract["dsn_env"] != str(dsn_env or "").strip():
        raise EvidenceInputError("runtime_dsn_env_mismatch")
    identities = contract["identities"]
    if set(identities) not in (
        {"account_a", "account_b"},
        {"account_a", "account_b", "denied"},
    ):
        raise EvidenceInputError("runtime_identity_matrix_mismatch")
    source_dsn = str(os.environ.get(contract["dsn_env"]) or "").strip()
    if not source_dsn:
        raise EvidenceInputError("runtime_dsn_missing")
    cleanup_dsn = str(os.environ.get(SEMANTIC_CLEANUP_DSN_ENV) or "").strip()
    if not cleanup_dsn:
        raise EvidenceInputError("runtime_cleanup_dsn_missing")
    token_values: dict[str, str] = {}
    for name, identity in identities.items():
        token = str(os.environ.get(identity["token_env"]) or "").strip()
        if not token:
            raise EvidenceInputError("runtime_token_missing")
        token_values[name] = token
    runtime_env = {
        name: value
        for name, value in os.environ.items()
        if not any(
            marker in name.upper()
            for marker in (
                "AUTH",
                "COOKIE",
                "CREDENTIAL",
                "CONNECTION_STRING",
                "DATABASE_URL",
                "DSN",
                "KEY",
                "PASSWORD",
                "PRIVATE_KEY",
                "SECRET",
                "SUPABASE",
                "TOKEN",
            )
        )
    }
    runtime_env[SEMANTIC_LOOPBACK_RUNTIME_ENV] = str(contract_path.resolve())
    runtime_env["COSTFLOW_SEMANTIC_API_URL"] = contract["api_url"]
    runtime_env["COSTFLOW_SEMANTIC_CLOUD_DSN"] = source_dsn
    runtime_env[SEMANTIC_CLEANUP_DSN_ENV] = cleanup_dsn
    # Projection jobs already fan out through their bounded process pool.  A
    # second uvicorn worker would retain a second copy of both the full-flow
    # hash cache and that pool, exhausting the formal host during the restored
    # projection pass without adding useful concurrency to this serial runner.
    runtime_env["COSTFLOW_SEMANTIC_LOOPBACK_WORKERS"] = "1"
    runtime_env[contract["dsn_env"]] = source_dsn
    for name, identity in identities.items():
        runtime_env[identity["token_env"]] = token_values[name]
    runtime_env["COSTFLOW_SEMANTIC_ACCOUNT_A_TOKEN"] = token_values["account_a"]
    runtime_env["COSTFLOW_SEMANTIC_ACCOUNT_B_TOKEN"] = token_values["account_b"]
    runtime_env["COSTFLOW_SEMANTIC_ACCOUNT_A_SESSION_ID"] = identities["account_a"]["session_id"]
    runtime_env["COSTFLOW_SEMANTIC_ACCOUNT_B_SESSION_ID"] = identities["account_b"]["session_id"]
    runtime_env.pop(SEMANTIC_LOOPBACK_SERVER_ENV, None)
    command = _semantic_loopback_runtime_command(contract["api_url"])
    assert_secret_free_command(command)
    server_env = dict(runtime_env)
    server_env.pop(SEMANTIC_CLEANUP_DSN_ENV, None)
    server_env[SEMANTIC_LOOPBACK_SERVER_ENV] = "1"

    def record_failure(
        *,
        code: str,
        stage: str,
        process: Any | None,
        error: BaseException | None = None,
    ) -> EvidenceRuntimeError:
        returncode = None if process is None else process.poll()
        stdout: str | bytes | None = None
        stderr: str | bytes | None = None
        if process is not None and returncode is None:
            taskkill_succeeded = False
            process_pid = getattr(process, "pid", None)
            if sys.platform == "win32" and isinstance(process_pid, int):
                taskkill = subprocess.run(
                    ["taskkill", "/PID", str(process_pid), "/T", "/F"],
                    check=False,
                    capture_output=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                taskkill_succeeded = taskkill.returncode == 0
            if not taskkill_succeeded:
                process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            returncode = process.poll()
        if process is not None and callable(getattr(process, "communicate", None)):
            stdout, stderr = process.communicate()
        outcome = safe_subprocess_evidence(
            "semantic_loopback_runtime",
            stage=stage,
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            error=error,
            environment=server_env,
        )
        if failure_recorder is not None:
            failure_recorder(outcome)
        return EvidenceRuntimeError(code, child_outcome=outcome)

    try:
        process = popen(
            command,
            cwd=ROOT,
            env=server_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        raise record_failure(
            code="semantic_loopback_start_failed",
            stage="runtime_spawn",
            process=None,
            error=exc,
        ) from exc
    try:
        health_url = f"{contract['api_url']}/health"
        deadline = time.monotonic() + 30.0
        while True:
            if process.poll() is not None:
                raise record_failure(
                    code="semantic_loopback_start_failed",
                    stage="runtime_health",
                    process=process,
                )
            try:
                request = urllib.request.Request(health_url, method="GET")
                with health_open(request, timeout=2) as response:
                    if int(getattr(response, "status", 0)) == 200:
                        break
            except (OSError, urllib.error.URLError):
                pass
            if time.monotonic() >= deadline:
                timeout_error = TimeoutError("semantic_loopback_health_timeout")
                raise record_failure(
                    code="semantic_loopback_health_timeout",
                    stage="runtime_health",
                    process=process,
                    error=timeout_error,
                )
            time.sleep(0.1)
        yield runtime_env
    finally:
        if process.poll() is None:
            taskkill_succeeded = False
            process_pid = getattr(process, "pid", None)
            if sys.platform == "win32" and isinstance(process_pid, int):
                taskkill = subprocess.run(
                    ["taskkill", "/PID", str(process_pid), "/T", "/F"],
                    check=False,
                    capture_output=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                taskkill_succeeded = taskkill.returncode == 0
            if not taskkill_succeeded:
                process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def _safe_child_error_code(
    completed: subprocess.CompletedProcess[str],
) -> str | None:
    for stream in (completed.stdout, completed.stderr):
        for line in reversed(str(stream or "").splitlines()):
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, Mapping):
                continue
            error_code = payload.get("error_code")
            if isinstance(error_code, str) and _SAFE_ERROR_CODE.fullmatch(error_code) is not None:
                return error_code
    return None


def _validate_legacy_widget_oracles(evidence: Mapping[str, Any]) -> None:
    views = evidence.get("views")
    composite = evidence.get("composite_oracle")
    if not isinstance(views, Mapping) or not isinstance(composite, Mapping):
        raise EvidenceRuntimeError("legacy_widget_oracle_contract_missing")
    calculation_identity = composite.get("calculation")
    top_level = composite.get("widget_oracles")
    if (
        not isinstance(calculation_identity, Mapping)
        or not isinstance(top_level, Mapping)
        or set(top_level) != set(COMPOSITE_VIEW_KEYS)
    ):
        raise EvidenceRuntimeError("legacy_widget_oracle_contract_missing")
    for view_key in sorted(COMPOSITE_VIEW_KEYS):
        raw_view = views.get(view_key)
        if not isinstance(raw_view, Mapping):
            raise EvidenceRuntimeError(f"legacy_widget_oracle_view_missing:{view_key}")
        binding = raw_view.get("widget_oracle_binding")
        if (
            not isinstance(binding, Mapping)
            or binding.get("oracle_identity") != calculation_identity
            or top_level.get(view_key) != binding
        ):
            raise EvidenceRuntimeError(f"legacy_widget_oracle_binding_mismatch:{view_key}")
        try:
            reference_view_surface(view_key, raw_view)
        except SemanticViewSurfaceError as exc:
            raise EvidenceRuntimeError(
                f"legacy_widget_oracle_invalid:{view_key}:{exc.code}"
            ) from exc
        _validate_legacy_oracle_artifacts(
            binding,
            calculation_identity=calculation_identity,
            label=f"legacy_widget_oracle:{view_key}",
        )


def _validate_legacy_cost_code_display_oracle(
    evidence: Mapping[str, Any],
) -> None:
    views = evidence.get("views")
    composite = evidence.get("composite_oracle")
    if not isinstance(views, Mapping) or not isinstance(composite, Mapping):
        raise EvidenceRuntimeError("legacy_cost_code_display_oracle_contract_missing")
    calculation_identity = composite.get("calculation")
    top_level = composite.get("cost_code_display_oracle")
    cost_code_view = views.get("cost_code")
    if (
        not isinstance(calculation_identity, Mapping)
        or not isinstance(top_level, Mapping)
        or not isinstance(cost_code_view, Mapping)
    ):
        raise EvidenceRuntimeError("legacy_cost_code_display_oracle_contract_missing")
    binding = cost_code_view.get("display_oracle_binding")
    if (
        not isinstance(binding, Mapping)
        or binding.get("oracle_identity") != calculation_identity
        or top_level != binding
    ):
        raise EvidenceRuntimeError("legacy_cost_code_display_oracle_binding_mismatch")
    try:
        reference_view_surface("cost_code", cost_code_view)
    except SemanticViewSurfaceError as exc:
        raise EvidenceRuntimeError(f"legacy_cost_code_display_oracle_invalid:{exc.code}") from exc
    _validate_legacy_oracle_artifacts(
        binding,
        calculation_identity=calculation_identity,
        label="legacy_cost_code_display_oracle",
    )


def _validate_legacy_view_oracle_sources(
    evidence: Mapping[str, Any],
) -> None:
    views = evidence.get("views")
    sources = evidence.get("view_oracle_sources")
    if (
        not isinstance(views, Mapping)
        or not isinstance(sources, Mapping)
        or set(sources) != set(REQUIRED_VIEW_KEYS)
    ):
        raise EvidenceRuntimeError("legacy_view_oracle_sources_incomplete")
    approved_finance_views = {
        "cost_summary",
        "metrics",
        "payment",
        "cost_report",
        "off_process_cost",
    }
    receipt_fields = {
        "oracle_profile",
        "approval_reference",
        "binding_hash",
    }
    for view_key in REQUIRED_VIEW_KEYS:
        view = views.get(view_key)
        view_sources = sources.get(view_key)
        expected_sections = {"details", "footer", "summary"}
        if view_key in COMPOSITE_VIEW_KEYS:
            expected_sections.update({"widget.data", "widget.actions"})
        if (
            not isinstance(view, Mapping)
            or not isinstance(view_sources, Mapping)
            or set(view_sources) != expected_sections
        ):
            raise EvidenceRuntimeError(f"legacy_view_oracle_sections_incomplete:{view_key}")
        section_payloads: dict[str, Any] = {
            "details": view.get("details"),
            "footer": view.get("footer"),
            "summary": view.get("summary"),
        }
        if view_key in COMPOSITE_VIEW_KEYS:
            widget = view.get("widget_oracle")
            if not isinstance(widget, Mapping):
                raise EvidenceRuntimeError(f"legacy_view_oracle_widget_missing:{view_key}")
            if view_key == "cost_report":
                action_fields = {
                    "capture_action",
                    "history_action",
                    "export_authority",
                }
                if not action_fields.issubset(widget):
                    raise EvidenceRuntimeError(
                        "legacy_view_oracle_widget_actions_missing:cost_report"
                    )
                section_payloads["widget.data"] = {
                    key: value for key, value in widget.items() if key not in action_fields
                }
                section_payloads["widget.actions"] = {
                    key: widget[key] for key in sorted(action_fields)
                }
            else:
                section_payloads["widget.data"] = dict(widget)
                section_payloads["widget.actions"] = {}
        for section, payload in section_payloads.items():
            receipt = view_sources.get(section)
            if not isinstance(receipt, Mapping) or set(receipt) != receipt_fields:
                raise EvidenceRuntimeError(
                    f"legacy_view_oracle_section_receipt_invalid:{view_key}:{section}"
                )
            if section == "widget.data":
                profile = "calculation_2_2_0_p1"
            elif section == "widget.actions":
                profile = "current_cloud_architecture"
            else:
                profile = (
                    "approved_2_2_2_override"
                    if view_key in approved_finance_views
                    else "calculation_2_2_0_p1"
                )
            expected_approval = (
                _CURRENT_CLOUD_APPROVAL_REFERENCE
                if profile == "current_cloud_architecture"
                else REQUIRED_ORACLE_PROFILES[profile].get("approval_reference")
            )
            if (
                receipt.get("oracle_profile") != profile
                or receipt.get("approval_reference") != expected_approval
                or not _is_lower_hex64(receipt.get("binding_hash"))
                or receipt.get("binding_hash") != canonical_hash(payload)
            ):
                raise EvidenceRuntimeError(
                    f"legacy_view_oracle_section_receipt_invalid:{view_key}:{section}"
                )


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
    if evidence.get("oracle_profile_hash") != scenario["release_identity"].get(
        "oracle_profile_hash"
    ):
        raise EvidenceRuntimeError(f"{side}_oracle_profile_hash_mismatch")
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
        if (
            not isinstance(item, Mapping)
            or _HEX64.fullmatch(str(item.get("result_hash") or "").lower()) is None
        ):
            raise EvidenceRuntimeError(f"{side}_rule_receipt_invalid")
        if "base_oracle_profile" in item:
            raise EvidenceRuntimeError(f"{side}_base_oracle_profile_forbidden")
        expected_metadata = oracle_rule_audit_metadata(str(item.get("rule_id") or ""))
        for field, expected in expected_metadata.items():
            if field not in item or item.get(field) != expected:
                raise EvidenceRuntimeError(f"{side}_{field}_mismatch")
        if side == "cloud" and not str(item.get("producer") or "").strip():
            raise EvidenceRuntimeError("cloud_rule_producer_invalid")
    for key in ("differential_fixtures", "operations", "views", "leaf_rows"):
        if key not in evidence:
            raise EvidenceRuntimeError(f"{side}_{key}_missing")
    if set((evidence.get("operations") or {}).keys()) != set(REQUIRED_OPERATION_SEQUENCE):
        raise EvidenceRuntimeError(f"{side}_operation_sequence_incomplete")
    if side == "legacy":
        transport_profiles = evidence.get("operation_transport_profiles")
        if not isinstance(transport_profiles, Mapping) or set(transport_profiles) != set(
            REQUIRED_OPERATION_SEQUENCE
        ):
            raise EvidenceRuntimeError("legacy_operation_transport_profiles_incomplete")
        if set(transport_profiles.values()) != {"current_cloud_architecture"}:
            raise EvidenceRuntimeError("legacy_operation_transport_profile_invalid")
        fixture_sources = evidence.get("fixture_oracle_sources")
        if not isinstance(fixture_sources, Mapping) or set(fixture_sources) != set(
            CLOUD_FIXTURE_EVIDENCE
        ):
            raise EvidenceRuntimeError("legacy_fixture_oracle_sources_incomplete")
        if any(
            source
            not in {
                "recognition_2_1_27",
                "calculation_2_2_0_p1",
                "current_cloud_architecture",
                "approved_2_2_2_override",
            }
            for source in fixture_sources.values()
        ):
            raise EvidenceRuntimeError("legacy_fixture_oracle_source_invalid")
    if set((evidence.get("views") or {}).keys()) != set(REQUIRED_VIEW_KEYS):
        raise EvidenceRuntimeError(f"{side}_view_set_incomplete")
    for view_key, raw_view in dict(evidence.get("views") or {}).items():
        if (
            not isinstance(raw_view, Mapping)
            or not isinstance(raw_view.get("details"), list)
            or not isinstance(raw_view.get("footer"), (Mapping, list))
            or not isinstance(raw_view.get("summary"), Mapping)
            or not str(raw_view.get("revision") or "").strip()
            or _HEX64.fullmatch(str(raw_view.get("content_hash") or "").lower()) is None
        ):
            raise EvidenceRuntimeError(f"{side}_view_contract_invalid:{view_key}")
        normalized_surface = {
            "details": raw_view["details"],
            "footer": raw_view["footer"],
            "summary": raw_view["summary"],
        }
        if raw_view["content_hash"] != canonical_hash(normalized_surface):
            raise EvidenceRuntimeError(f"{side}_view_content_hash_invalid:{view_key}")
    if side == "legacy":
        _validate_legacy_view_oracle_sources(evidence)
        _validate_legacy_widget_oracles(evidence)
        _validate_legacy_cost_code_display_oracle(evidence)
    leaves = evidence.get("leaf_rows")
    if (
        not isinstance(leaves, list)
        or not leaves
        or any(
            not isinstance(row, Mapping) or set(row) != set(LEAF_COMPARISON_FIELDS)
            for row in leaves
        )
    ):
        raise EvidenceRuntimeError(f"{side}_leaf_contract_invalid")
    if side == "cloud":
        actual_views = evidence.get("actual_views")
        if not isinstance(actual_views, Mapping) or set(actual_views) != set(REQUIRED_VIEW_KEYS):
            raise EvidenceRuntimeError("cloud_actual_view_set_incomplete")
        for view_key, raw_view in actual_views.items():
            if (
                not isinstance(raw_view, Mapping)
                or set(raw_view)
                != {
                    "details",
                    "footer",
                    "summary",
                    "revision",
                    "content_hash",
                    "source",
                    "canonical_surface",
                    "canonical_surface_hash",
                    "surface_error",
                    "surface_error_evidence",
                }
                or not isinstance(raw_view.get("details"), list)
                or not isinstance(raw_view.get("footer"), (Mapping, list))
                or not isinstance(raw_view.get("summary"), Mapping)
                or not str(raw_view.get("revision") or "").strip()
                or _HEX64.fullmatch(str(raw_view.get("content_hash") or "").lower()) is None
            ):
                raise EvidenceRuntimeError(f"cloud_actual_view_contract_invalid:{view_key}")
            try:
                rebuild_actual_view_surface(view_key, raw_view)
            except SemanticViewSurfaceError as exc:
                if raw_view.get("surface_error") != exc.code or raw_view.get(
                    "surface_error_evidence"
                ) != dict(exc.evidence):
                    raise EvidenceRuntimeError(
                        f"cloud_actual_view_surface_binding_invalid:{view_key}:{exc.code}"
                    ) from exc
            else:
                if raw_view.get("surface_error") not in (None, "") or raw_view.get(
                    "surface_error_evidence"
                ) not in (None, {}):
                    raise EvidenceRuntimeError(f"cloud_actual_view_surface_error_stale:{view_key}")
        clients = evidence.get("clients")
        if not isinstance(clients, Mapping) or set(clients) != {
            "account_a",
            "account_b",
        }:
            raise EvidenceRuntimeError("cloud_client_view_evidence_incomplete")
        for account, client in clients.items():
            if (
                not isinstance(client, Mapping)
                or client.get("views") != evidence.get("views")
                or not isinstance(client.get("actual_views"), Mapping)
                or set(client["actual_views"]) != set(REQUIRED_VIEW_KEYS)
            ):
                raise EvidenceRuntimeError(f"cloud_client_view_contract_invalid:{account}")
        if clients["account_a"]["actual_views"] != actual_views:
            raise EvidenceRuntimeError("cloud_actual_view_account_a_mismatch")
        if {
            view_key: _actual_business_receipt(raw_view)
            for view_key, raw_view in clients["account_a"]["actual_views"].items()
        } != {
            view_key: _actual_business_receipt(raw_view)
            for view_key, raw_view in clients["account_b"]["actual_views"].items()
        }:
            raise EvidenceRuntimeError("cloud_actual_view_cross_account_mismatch")
        trace = evidence.get("execution_trace")
        if not isinstance(trace, Mapping):
            raise EvidenceRuntimeError("cloud_execution_trace_missing")
        requests = trace.get("api_requests")
        jobs = trace.get("jobs")
        raw_view_receipts = trace.get("raw_view_receipts")
        runtime_manifest_receipts = trace.get("runtime_manifest_receipts")
        if (
            not isinstance(raw_view_receipts, Mapping)
            or set(raw_view_receipts) != {"account_a", "account_b"}
            or any(
                not isinstance(receipts, Mapping) or set(receipts) != set(REQUIRED_VIEW_KEYS)
                for receipts in raw_view_receipts.values()
            )
        ):
            raise EvidenceRuntimeError("cloud_raw_view_receipts_incomplete")
        if (
            not isinstance(runtime_manifest_receipts, Mapping)
            or set(runtime_manifest_receipts) != {"account_a", "account_b"}
            or any(
                not isinstance(receipts, Mapping) or set(receipts) != set(REQUIRED_VIEW_KEYS)
                for receipts in runtime_manifest_receipts.values()
            )
        ):
            raise EvidenceRuntimeError("cloud_runtime_manifest_receipts_incomplete")
        if any(
            not isinstance(receipt, Mapping)
            or not str(receipt.get("revision") or "").strip()
            or _HEX64.fullmatch(str(receipt.get("content_hash") or "").lower()) is None
            or _HEX64.fullmatch(str(receipt.get("response_hash") or "").lower()) is None
            for receipts in raw_view_receipts.values()
            for receipt in receipts.values()
        ):
            raise EvidenceRuntimeError("cloud_raw_view_receipt_invalid")
        if any(
            not isinstance(receipt, Mapping)
            or not str(receipt.get("revision") or "").strip()
            or _HEX64.fullmatch(str(receipt.get("content_hash") or "").lower()) is None
            or _HEX64.fullmatch(str(receipt.get("manifest_hash") or "").lower()) is None
            for receipts in runtime_manifest_receipts.values()
            for receipt in receipts.values()
        ):
            raise EvidenceRuntimeError("cloud_runtime_manifest_receipt_invalid")
        for account in ("account_a", "account_b"):
            for view_key in REQUIRED_VIEW_KEYS:
                raw_receipt = raw_view_receipts[account][view_key]
                manifest_receipt = runtime_manifest_receipts[account][view_key]
                actual_view = clients[account]["actual_views"][view_key]
                source = actual_view.get("source")
                source_snapshot = source.get("snapshot") if isinstance(source, Mapping) else None
                source_manifest = source.get("manifest") if isinstance(source, Mapping) else None
                if not isinstance(source_snapshot, Mapping) or not isinstance(
                    source_manifest, Mapping
                ):
                    raise EvidenceRuntimeError(
                        f"cloud_actual_view_source_missing:{account}:{view_key}"
                    )
                if (
                    raw_receipt.get("revision") != manifest_receipt.get("revision")
                    or raw_receipt.get("content_hash") != manifest_receipt.get("content_hash")
                    or raw_receipt.get("revision") != source_snapshot.get("revision")
                    or raw_receipt.get("content_hash") != source_snapshot.get("content_hash")
                    or raw_receipt.get("response_hash") != source.get("snapshot_hash")
                    or manifest_receipt.get("revision") != source_manifest.get("revision")
                    or manifest_receipt.get("content_hash") != source_manifest.get("content_hash")
                    or manifest_receipt.get("manifest_hash") != source.get("manifest_hash")
                ):
                    raise EvidenceRuntimeError(
                        f"cloud_runtime_manifest_snapshot_mismatch:{account}:{view_key}"
                    )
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
        if (
            not isinstance(jobs, list)
            or not jobs
            or not all(
                isinstance(item, Mapping)
                and item.get("status") == "succeeded"
                and int(item.get("output_revision") or 0) > 0
                for item in jobs
            )
        ):
            raise EvidenceRuntimeError("cloud_job_trace_not_terminal")


def _actual_business_receipt(value: Any) -> Any:
    """Ignore account-local preferences, not shared business snapshot bytes."""

    if not isinstance(value, Mapping):
        return value
    receipt = deepcopy(dict(value))
    source = receipt.get("source")
    if isinstance(source, Mapping):
        source = deepcopy(dict(source))
        snapshot = source.get("snapshot")
        if isinstance(snapshot, Mapping):
            snapshot = deepcopy(dict(snapshot))
            payload = snapshot.get("payload")
            if isinstance(payload, Mapping):
                payload = deepcopy(dict(payload))
                payload.pop("preferences", None)
                snapshot["payload"] = payload
            source["snapshot"] = snapshot
        source.pop("snapshot_hash", None)
        receipt["source"] = source
    return receipt


def _disposable_database_name(dsn: str) -> str:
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
    return database


def _postgres_connect(connect: Callable[..., Any] | None) -> Callable[..., Any]:
    if connect is not None:
        return connect
    if connect is None:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise EvidenceRuntimeError("psycopg_unavailable") from exc

        def connect_postgres(value: str) -> Any:
            return psycopg.connect(value, row_factory=dict_row)

        return connect_postgres
    raise AssertionError("unreachable")


def inspect_cloud_database_fingerprint(
    dsn: str,
    *,
    connect: Callable[..., Any] | None = None,
) -> str:
    """Bind the exact disposable PostgreSQL identity before any producer runs."""
    database = _disposable_database_name(dsn)
    connect_postgres = _postgres_connect(connect)
    try:
        with connect_postgres(dsn) as connection, connection.cursor() as cur:
            cur.execute("select current_database() as database, version() as server_version")
            identity = dict(cur.fetchone() or {})
    except Exception:  # noqa: BLE001 - do not expose database exception text
        raise EvidenceRuntimeError("cloud_postgres_identity_readback_failed") from None
    if identity.get("database") != database:
        raise EvidenceRuntimeError("cloud_database_identity_mismatch")
    return _sha256_bytes(f"{database}|{identity.get('server_version', '')}".encode())


def inspect_cloud_postgres(
    dsn: str,
    *,
    scenario: Mapping[str, Any],
    cloud_evidence: Mapping[str, Any],
    connect: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Cross-check cloud claims against one exact loopback disposable database."""
    database = _disposable_database_name(dsn)
    connect_postgres = _postgres_connect(connect)
    trace = cloud_evidence["execution_trace"]
    operation_ids = sorted(
        {
            str(item.get("operation_id") or "")
            for item in trace["api_requests"]
            if (
                isinstance(item, Mapping)
                and str(item.get("operation_id") or "")
                and str(item.get("method") or "").upper() == CLOUD_OPERATION_METHOD
                and str(item.get("path") or "") in {CLOUD_OPERATION_PATH, "/jobs"}
            )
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
        with connect_postgres(dsn) as connection, connection.cursor() as cur:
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
    expected_operations = set(operation_ids)
    if observed_operations != expected_operations:
        raise EvidenceRuntimeError(
            "cloud_api_operation_readback_mismatch",
            child_outcome={
                "stage": "database_readback",
                "id": "cloud_api_operations",
                "expected_ids": operation_ids,
                "observed_ids": sorted(observed_operations),
                "missing_ids": sorted(expected_operations - observed_operations),
                "extra_ids": sorted(observed_operations - expected_operations),
            },
        )
    if set(observed_jobs) != set(job_ids) or not all(
        row.get("status") == "succeeded" and int(row.get("output_revision") or 0) > 0
        for row in observed_jobs.values()
    ):
        raise EvidenceRuntimeError("cloud_job_readback_mismatch")
    database_fingerprint = _sha256_bytes(
        f"{database}|{identity.get('server_version', '')}".encode()
    )
    if database_fingerprint != scenario["release_identity"].get("database_fingerprint"):
        raise EvidenceRuntimeError("cloud_database_fingerprint_mismatch")
    return {
        "engine": "postgresql",
        "mode": "shadow",
        "source_record_count": len(db_records),
        "project_master_manifest": project_manifest,
        "database_fingerprint": database_fingerprint,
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
            clean_key = str(key)
            if _SENSITIVE_KEY.search(clean_key) and clean_key not in _ALLOWED_BUSINESS_TOKEN_KEYS:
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
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(dict(payload), stream, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        stream.write("\n")
    return {
        "path": str(path),
        "bytes": path.stat().st_size,
        "sha256": _sha256_file(path),
    }


def _release_bound_gate(
    result: Mapping[str, Any],
    *,
    release_identity: Mapping[str, str],
) -> dict[str, Any]:
    payload = dict(result)
    existing = payload.get("release_identity")
    if existing is not None and (
        not isinstance(existing, Mapping) or dict(existing) != dict(release_identity)
    ):
        raise EvidenceRuntimeError("gate_release_identity_mismatch")
    payload["release_identity"] = dict(release_identity)
    return payload


def prepare_semantic_runtime_contract(args: argparse.Namespace) -> dict[str, Any]:
    """Rebind one strictly validated loopback contract to the exact clean release."""

    template = _semantic_runtime_contract(args.template)
    git_identity = _validated_git_identity(args.expected_commit, args.expected_tree)
    _verify_repo_identity(git_identity)
    source_archive = _source_archive_binding(args.source_archive)
    canonical_snapshot = _input_file_binding(
        args.canonical_snapshot,
        error_code="canonical_snapshot",
    )
    migration_ledger = _input_file_binding(
        args.migration_ledger,
        error_code="migration_ledger",
    )
    fixture_manifest = _input_file_binding(
        args.fixture_manifest,
        error_code="fixture_manifest",
    )
    runtime_manifest = _input_file_binding(
        args.runtime_manifest,
        error_code="runtime_manifest",
    )
    oracle_binding = _oracle_profile_binding(
        recognition_root=args.recognition_root,
        calculation_root=args.calculation_root,
    )
    dsn = load_terminal_dsn(
        dsn_env=args.cloud_dsn_env,
        password_file_env=args.cloud_dsn_password_file_env,
        database_prefix="costflow_semantic_",
    ).value()
    database_fingerprint = inspect_cloud_database_fingerprint(dsn)
    records = load_active_source_manifest(args.active_source_manifest)
    release_identity = _release_identity(
        git_identity["commit"],
        git_identity["tree"],
        source_archive=source_archive,
        canonical_snapshot=canonical_snapshot,
        migration_ledger=migration_ledger,
        fixture_manifest=fixture_manifest,
        runtime_manifest=runtime_manifest,
        oracle_profile_hash=oracle_binding["oracle_profile_hash"],
        database_fingerprint=database_fingerprint,
        canonical_snapshot_row_count=len(records),
    )
    identities = template["identities"]
    pairs = {(row["session_id"], row["user_id"]) for row in identities.values()}
    connect_postgres = _postgres_connect(None)
    try:
        with connect_postgres(dsn) as connection, connection.cursor() as cursor:
            cursor.execute(
                """select session_id::text,user_id::text from cloud_sessions
                where revoked_at is null
                  and login_at >= now() - interval '7 days'
                  and session_id=any(%s::uuid[])""",
                ([session_id for session_id, _user_id in sorted(pairs)],),
            )
            active_pairs = {
                (
                    str(row["session_id"] if isinstance(row, Mapping) else row[0]),
                    str(row["user_id"] if isinstance(row, Mapping) else row[1]),
                )
                for row in cursor.fetchall()
            }
    except Exception as exc:  # noqa: BLE001 - never expose database details
        raise EvidenceRuntimeError("semantic_loopback_contract_session_preflight_failed") from exc
    if active_pairs != pairs:
        raise EvidenceInputError("semantic_loopback_contract_session_binding_mismatch")
    payload = {
        **template,
        "release_identity": release_identity,
        "api_url": str(args.api_url or "").strip(),
        "dsn_env": str(args.cloud_dsn_env or "").strip(),
        "database_fingerprint": database_fingerprint,
    }
    created = False
    try:
        descriptor = _write_new(args.output, payload)
        created = True
        if _semantic_runtime_contract(args.output) != payload:
            raise EvidenceInputError("semantic_loopback_contract_prepare_readback_mismatch")
    except Exception:
        if created:
            args.output.unlink(missing_ok=True)
        raise
    return {
        "ready": True,
        "release_identity": release_identity,
        "runtime_contract": descriptor,
        "active_session_count": len(active_pairs),
    }


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv[:1] == ["prepare-runtime-contract"]:
        prepare_parser = argparse.ArgumentParser(
            description="Prepare an exact-H semantic loopback runtime contract"
        )
        prepare_parser.add_argument("--template", required=True, type=Path)
        prepare_parser.add_argument("--api-url", required=True)
        prepare_parser.add_argument("--cloud-dsn-env", default="COSTFLOW_SEMANTIC_CLOUD_DSN")
        prepare_parser.add_argument("--cloud-dsn-password-file-env", default="")
        prepare_parser.add_argument("--expected-commit", required=True)
        prepare_parser.add_argument("--expected-tree", required=True)
        prepare_parser.add_argument("--source-archive", required=True, type=Path)
        prepare_parser.add_argument("--active-source-manifest", required=True, type=Path)
        prepare_parser.add_argument("--canonical-snapshot", required=True, type=Path)
        prepare_parser.add_argument("--migration-ledger", required=True, type=Path)
        prepare_parser.add_argument("--fixture-manifest", required=True, type=Path)
        prepare_parser.add_argument("--runtime-manifest", required=True, type=Path)
        prepare_parser.add_argument("--recognition-root", required=True, type=Path)
        prepare_parser.add_argument("--calculation-root", required=True, type=Path)
        prepare_parser.add_argument("--output", required=True, type=Path)
        prepare_args = prepare_parser.parse_args(raw_argv[1:])
        try:
            print(
                json.dumps(
                    prepare_semantic_runtime_contract(prepare_args),
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            return 0
        except Exception as exc:
            print(json.dumps(safe_error_payload(exc), ensure_ascii=False, sort_keys=True))
            return 2
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--active-source-manifest", required=True, type=Path)
    parser.add_argument("--parent-amounts", required=True, type=Path)
    parser.add_argument("--canonical-raw", required=True, type=Path)
    parser.add_argument("--recognition-root", required=True, type=Path)
    parser.add_argument("--calculation-root", required=True, type=Path)
    parser.add_argument("--legacy-db", required=True, type=Path)
    parser.add_argument("--operation-inputs", required=True, type=Path)
    parser.add_argument("--runtime-scope", required=True, type=Path)
    parser.add_argument("--cloud-dsn-env", default="COSTFLOW_SEMANTIC_CLOUD_DSN")
    parser.add_argument("--cloud-dsn-password-file-env", default="")
    parser.add_argument("--cloud-runtime-contract", required=True, type=Path)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--expected-tree", required=True)
    parser.add_argument("--source-archive", required=True, type=Path)
    parser.add_argument("--canonical-snapshot", required=True, type=Path)
    parser.add_argument("--migration-ledger", required=True, type=Path)
    parser.add_argument("--fixture-manifest", required=True, type=Path)
    parser.add_argument("--runtime-manifest", required=True, type=Path)
    parser.add_argument("--project-master-revision", required=True, type=int)
    parser.add_argument("--cost-code-dict-revision", required=True, type=int)
    parser.add_argument("--scenario-out", required=True, type=Path)
    parser.add_argument("--legacy-out", required=True, type=Path)
    parser.add_argument("--cloud-out", required=True, type=Path)
    parser.add_argument("--gate-out", required=True, type=Path)
    args = parser.parse_args(raw_argv)
    try:
        if not _SAFE_ENV_NAME.fullmatch(args.cloud_dsn_env):
            raise EvidenceInputError("cloud_dsn_env_invalid")
        outputs = (args.scenario_out, args.legacy_out, args.cloud_out, args.gate_out)
        if len(set(path.resolve(strict=False) for path in outputs)) != len(outputs):
            raise EvidenceInputError("output_paths_not_distinct")
        source_archive = _source_archive_binding(args.source_archive)
        canonical_raw = _input_file_binding(
            args.canonical_raw,
            error_code="canonical_raw",
        )
        canonical_snapshot = _input_file_binding(
            args.canonical_snapshot,
            error_code="canonical_snapshot",
        )
        migration_ledger = _input_file_binding(
            args.migration_ledger,
            error_code="migration_ledger",
        )
        fixture_manifest = _input_file_binding(
            args.fixture_manifest,
            error_code="fixture_manifest",
        )
        runtime_manifest = _input_file_binding(
            args.runtime_manifest,
            error_code="runtime_manifest",
        )
        cloud_runtime_contract = _input_file_binding(
            args.cloud_runtime_contract,
            error_code="cloud_runtime_contract",
        )
        oracle_binding = _oracle_profile_binding(
            recognition_root=args.recognition_root,
            calculation_root=args.calculation_root,
        )
        git_identity = _validated_git_identity(args.expected_commit, args.expected_tree)
        _verify_repo_identity(git_identity)
        dsn = load_terminal_dsn(
            dsn_env=args.cloud_dsn_env,
            password_file_env=args.cloud_dsn_password_file_env,
            database_prefix="costflow_semantic_",
        ).value()
        database_fingerprint = inspect_cloud_database_fingerprint(dsn)
        records = load_active_source_manifest(args.active_source_manifest)
        identity = _release_identity(
            args.expected_commit,
            args.expected_tree,
            source_archive=source_archive,
            canonical_snapshot=canonical_snapshot,
            migration_ledger=migration_ledger,
            fixture_manifest=fixture_manifest,
            runtime_manifest=runtime_manifest,
            oracle_profile_hash=oracle_binding["oracle_profile_hash"],
            database_fingerprint=database_fingerprint,
            canonical_snapshot_row_count=len(records),
        )
        parent_amounts = json.loads(args.parent_amounts.read_text(encoding="utf-8"))
        if not isinstance(parent_amounts, Mapping):
            raise EvidenceInputError("parent_amounts_invalid")
        legacy_db_binding = _sqlite_triplet_binding(args.legacy_db)
        with tempfile.TemporaryDirectory(
            prefix="costflow-parent-amount-oracle-"
        ) as parent_amount_temp:
            parent_amount_db = _copy_bound_sqlite_triplet(
                legacy_db_binding,
                Path(parent_amount_temp) / "legacy.sqlite",
            )
            parent_amount_binding = build_parent_amount_binding(
                args.canonical_raw,
                parent_amounts,
                legacy_db_path=parent_amount_db,
            )
        producer_inputs = {
            "canonical_raw": canonical_raw,
            "source_archive": source_archive,
            "canonical_snapshot": canonical_snapshot,
            "migration_ledger": migration_ledger,
            "fixture_manifest": fixture_manifest,
            "runtime_manifest": runtime_manifest,
            "cloud_runtime_contract": cloud_runtime_contract,
            **oracle_binding,
            "legacy_oracle_db": legacy_db_binding,
            "mature_parent_amounts": parent_amount_binding["mature_oracle_receipt"],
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
            parent_amounts=parent_amount_binding["effective_parent_amounts"],
            source_parent_amounts=parent_amount_binding["source_parent_amounts"],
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
                failure_output_path=args.legacy_out,
                side="legacy",
            )
            validate_adapter_evidence(legacy, side="legacy", scenario=scenario)
            _write_new(args.legacy_out, legacy)
            with managed_semantic_loopback_runtime(
                args.cloud_runtime_contract,
                release_identity=identity,
                database_fingerprint=database_fingerprint,
                dsn_env=args.cloud_dsn_env,
                failure_recorder=lambda outcome: _write_new(
                    args.cloud_out,
                    {
                        "schema_version": SCHEMA_VERSION,
                        "ready": False,
                        "error_code": "semantic_loopback_runtime_failed",
                        "child_outcome": safe_evidence_value(outcome),
                    },
                ),
            ) as cloud_runtime_env:
                cloud = run_adapter(
                    _tracked_adapter_spec(
                        CLOUD_ADAPTER_PATH,
                        expected_commit=identity["commit"],
                    ),
                    scenario_path=args.scenario_out,
                    output_path=cloud_temp,
                    failure_output_path=args.cloud_out,
                    side="cloud",
                    env=cloud_runtime_env,
                )
            validate_adapter_evidence(cloud, side="cloud", scenario=scenario)
            try:
                cloud["postgres_binding"] = inspect_cloud_postgres(
                    dsn,
                    scenario=scenario,
                    cloud_evidence=cloud,
                )
            except EvidenceRuntimeError as exc:
                child_output = _canonical_bytes(cloud)
                _write_new(
                    args.cloud_out,
                    {
                        "schema_version": SCHEMA_VERSION,
                        "ready": False,
                        "error_code": str(exc),
                        "child_outcome": safe_evidence_value(exc.child_outcome),
                        "child_output_descriptor": {
                            "bytes": len(child_output),
                            "sha256": _sha256_bytes(child_output),
                        },
                        "child_output": cloud,
                    },
                )
                raise
            _write_new(args.cloud_out, cloud)
        result = run_business_semantic_parity_gate(
            matrix=load_migration_matrix(),
            scenario=scenario,
            legacy_runner=_StaticRunner(legacy),
            cloud_runner=_StaticRunner(cloud),
        )
        result = _release_bound_gate(result, release_identity=identity)
        gate = write_semantic_parity_evidence(args.gate_out, result)
        summary = {
            "schema_version": SCHEMA_VERSION,
            "ready": result["ready"],
            "release_identity": identity,
            "active_source_rows": len(records),
            "source_counts": PRODUCTION_SOURCE_COUNTS,
            "artifacts": {
                "scenario": {
                    "path": str(args.scenario_out),
                    "sha256": _sha256_file(args.scenario_out),
                },
                "legacy": {"path": str(args.legacy_out), "sha256": _sha256_file(args.legacy_out)},
                "cloud": {"path": str(args.cloud_out), "sha256": _sha256_file(args.cloud_out)},
                "gate": gate,
            },
        }
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        return 0 if result["ready"] else 1
    except (EvidenceInputError, EvidenceRuntimeError) as exc:
        evidence = safe_exception_evidence("semantic_entrypoint", exc)
        error_payload = {
            "schema_version": SCHEMA_VERSION,
            "ready": False,
            "error_code": evidence["stable_error_code"],
        }
        if (
            isinstance(exc, EvidenceRuntimeError)
            and exc.detail_code is not None
            and _SAFE_ERROR_CODE.fullmatch(exc.detail_code) is not None
        ):
            error_payload["detail_code"] = exc.detail_code
        if isinstance(exc, EvidenceRuntimeError) and exc.child_outcome:
            error_payload["child_outcome"] = safe_evidence_value(exc.child_outcome)
        for label, failure_path in (
            ("legacy", args.legacy_out),
            ("cloud", args.cloud_out),
        ):
            if not failure_path.is_file():
                continue
            try:
                failure_payload = json.loads(failure_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            if isinstance(failure_payload, Mapping) and failure_payload.get("ready") is False:
                error_payload["failure_stage"] = label
                persisted_failure = {
                    key: failure_payload[key]
                    for key in (
                        "error_code",
                        "detail_code",
                        "child_outcome",
                        "child_output_descriptor",
                    )
                    if key in failure_payload
                }
                error_payload["persisted_failure"] = safe_evidence_value(persisted_failure)
                break
        print(
            json.dumps(
                error_payload,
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

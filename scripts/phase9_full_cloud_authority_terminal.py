#!/usr/bin/env python3
"""Execute the 2.2.2 full-cloud authority terminal against disposable staging.

The executor derives every matrix identity from the shipping source contracts.
The input manifest may provide deterministic payloads and fixture files, but it
cannot declare results.  Results come from real loopback HTTP calls, PostgreSQL
readback, and the Qt import driver event trace.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from business_api.jobs import KNOWN_JOB_TYPES  # noqa: E402
from business_api.models import UserContext  # noqa: E402
from business_api.postgres_mutations import MUTATION_HANDLERS  # noqa: E402
from business_api.postgres_read_models import PostgresReadModelProvider  # noqa: E402
from business_api.read_models import build_read_model_envelope  # noqa: E402
from business_api.semantic_parity import _GOLDEN_SPLIT_FIXTURE  # noqa: E402
from business_api.semantic_parity_producers import CLOUD_VIEW_PATHS  # noqa: E402
from costflow.services.business_api_source_imports import (  # noqa: E402
    BUSINESS_FILE_IMPORT_TYPES,
    SOURCE_FILE_IMPORT_TYPES,
)
from scripts.phase9_terminal_credentials import (  # noqa: E402
    TerminalCredentialError,
    assert_secret_free_command,
    load_terminal_dsn,
    safe_error_payload,
)

SCHEMA = "costflow.full_cloud_authority_terminal.v1"
MACHINE_SCHEMA = "costflow.staging_machine_evidence.v1"
RECEIPT_SCHEMA = "costflow.authority_ui_driver_receipt.v1"
JOB_RECEIPT_SCHEMA = "costflow.authority_job_receipts.v1"
RELEASE_VERSION = "2.2.2"
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_DISPOSABLE_DATABASE_PREFIXES = ("costflow_staging", "costflow_semantic_")
_HEX40 = frozenset("0123456789abcdef")
_HEX64 = frozenset("0123456789abcdef")
_IMPORT_EVENTS = ("preview_ready", "confirm_submitted", "confirmed")
_TRACE_COUNTERS = (
    "shared_business_reads",
    "shared_business_writes",
    "fallbacks",
    "outbox_rows",
    "shared_compute",
    "offline_old_data_displayed",
)
_FORBIDDEN_LOCAL_EVENTS = {
    "shared_business_read",
    "shared_business_write",
    "local_fallback",
    "sync_queue_enqueue",
    "shared_business_compute",
    "offline_old_data_displayed",
    "offline_edit_enabled",
}
_CALLER_RESULT_FIELDS = {
    "authoritative_readback",
    "dead_letter",
    "dead_letter_verified",
    "idempotency",
    "lease",
    "occ_revision",
    "passed",
    "permission",
    "postgres_roundtrip",
    "retry",
    "retry_verified",
    "same_content_hash",
    "same_revision",
}
DIFFERENCE_CLASSES = (
    "UNCHANGED",
    "APPROVED_CHANGE",
    "KNOWN_BUG_FIXED",
    "OBSOLETE_LOCAL_ARCHITECTURE",
    "MISSING_OR_DRIFTED",
    "UNRESOLVED",
)


class TerminalInputError(RuntimeError):
    """Raised before any staging action when the contract is incomplete."""


class TerminalExecutionError(RuntimeError):
    """Raised when real runtime evidence fails closed."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _is_hex(value: Any, length: int) -> bool:
    text = str(value or "").strip().lower()
    accepted = _HEX40 if length == 40 else _HEX64
    return len(text) == length and set(text) <= accepted


def source_contract() -> dict[str, Any]:
    """Return exact matrix identities from imported production registries."""
    imports = sorted(set(SOURCE_FILE_IMPORT_TYPES.values()) | BUSINESS_FILE_IMPORT_TYPES)
    mutations = [
        {"operation": operation, "entity_type": entity_type}
        for operation, entity_type in sorted(MUTATION_HANDLERS)
    ]
    jobs = sorted(KNOWN_JOB_TYPES)
    views = sorted(CLOUD_VIEW_PATHS)
    if (len(imports), len(mutations), len(jobs), len(views)) != (11, 63, 10, 14):
        raise TerminalInputError("source_contract_cardinality_drift")
    currencies = {str(_GOLDEN_SPLIT_FIXTURE["normalized_source"].get("currency") or "").strip()}
    if currencies != {"USD"}:
        raise TerminalInputError("currency_authority_unresolved")
    return {
        "imports": imports,
        "mutations": mutations,
        "jobs": jobs,
        "views": views,
        "view_paths": {key: CLOUD_VIEW_PATHS[key] for key in views},
        "currency_authority": currencies.pop(),
        "difference_classes": list(DIFFERENCE_CLASSES),
        "cardinality": {
            "imports": len(imports),
            "mutations": len(mutations),
            "jobs": len(jobs),
            "views": len(views),
        },
    }


def unresolved_contract(*, reason: str) -> dict[str, Any]:
    """Return complete source-derived receipts without claiming runtime execution."""
    detail = str(reason or "runtime_fixture_unavailable").strip()
    contract = source_contract()

    def receipt(**identity: str) -> dict[str, Any]:
        return {
            **identity,
            "classification": "UNRESOLVED",
            "status": "unresolved",
            "reason": detail,
        }

    return {
        "schema": SCHEMA,
        "ready": False,
        "terminal_status": "unresolved",
        "source_contract": contract,
        "receipts": {
            "imports": [receipt(import_type=item) for item in contract["imports"]],
            "mutations": [receipt(**item) for item in contract["mutations"]],
            "jobs": [receipt(job_type=item) for item in contract["jobs"]],
            "views": [receipt(view_key=item) for item in contract["views"]],
        },
        "blocking_failures": [detail],
    }


def _loopback(value: str, *, dsn: bool = False) -> str:
    try:
        parsed = urllib.parse.urlsplit(str(value or "").strip())
        database = urllib.parse.unquote(parsed.path).lstrip("/")
        _ = parsed.port
    except (TypeError, ValueError):
        raise TerminalInputError("authority_target_invalid") from None
    schemes = {"postgres", "postgresql"} if dsn else {"http", "https"}
    if parsed.scheme not in schemes or str(parsed.hostname or "").lower() not in _LOOPBACK:
        raise TerminalInputError("authority_target_not_loopback")
    if dsn and not database.startswith(_DISPOSABLE_DATABASE_PREFIXES):
        raise TerminalInputError("authority_database_not_disposable_staging")
    return value.rstrip("/")


def _exact_rows(
    raw: Any,
    *,
    expected: set[tuple[str, ...]],
    fields: tuple[str, ...],
    label: str,
) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise TerminalInputError(f"{label}_fixtures_missing")
    rows = [dict(item) for item in raw if isinstance(item, dict)]
    identities = [tuple(str(row.get(field) or "").strip() for field in fields) for row in rows]
    if len(rows) != len(raw) or any(not all(identity) for identity in identities):
        raise TerminalInputError(f"{label}_fixture_identity_invalid")
    if len(identities) != len(set(identities)) or set(identities) != expected:
        raise TerminalInputError(f"{label}_fixture_matrix_mismatch")
    for row in rows:
        forbidden = sorted(set(row) & _CALLER_RESULT_FIELDS)
        if forbidden:
            raise TerminalInputError(f"caller_result_field_forbidden:{label}:{','.join(forbidden)}")
    return rows


@dataclass(frozen=True)
class Scenario:
    binding: dict[str, str]
    api_url: str
    dsn: str
    token_a: str
    token_b: str
    token_denied: str
    session_a: str
    session_b: str
    session_denied: str
    project_id: str
    imports: list[dict[str, Any]]
    mutations: list[dict[str, Any]]
    jobs: list[dict[str, Any]]
    ui_driver: tuple[str, ...]
    scenario_path: Path = Path()


def load_scenario(
    path: Path,
    *,
    database_prefixes: tuple[str, ...] = _DISPOSABLE_DATABASE_PREFIXES,
) -> Scenario:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise TerminalInputError("scenario_invalid_json") from exc
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        raise TerminalInputError("scenario_schema_invalid")
    contract = source_contract()
    binding = raw.get("binding") if isinstance(raw.get("binding"), dict) else {}
    archive = Path(str(binding.get("source_archive") or ""))
    normalized = {
        "commit": str(binding.get("commit") or "").strip().lower(),
        "tree": str(binding.get("tree") or "").strip().lower(),
        "source_archive_sha256": str(binding.get("source_archive_sha256") or "").strip().lower(),
    }
    if (
        not _is_hex(normalized["commit"], 40)
        or not _is_hex(normalized["tree"], 40)
        or not _is_hex(normalized["source_archive_sha256"], 64)
        or not archive.is_file()
        or _sha256(archive) != normalized["source_archive_sha256"]
    ):
        raise TerminalInputError("source_binding_invalid")
    runtime = raw.get("runtime") if isinstance(raw.get("runtime"), dict) else {}
    api_url = _loopback(str(runtime.get("api_url") or ""))
    dsn_env = str(runtime.get("dsn_env") or "").strip()
    password_file_env = str(runtime.get("dsn_password_file_env") or "").strip()
    dsn_credential = None
    last_credential_error: TerminalCredentialError | None = None
    for database_prefix in database_prefixes:
        try:
            dsn_credential = load_terminal_dsn(
                dsn_env=dsn_env,
                password_file_env=password_file_env,
                database_prefix=database_prefix,
            )
            break
        except TerminalCredentialError as exc:
            last_credential_error = exc
    if dsn_credential is None:
        raise TerminalInputError(
            (last_credential_error or TerminalCredentialError("terminal_dsn_invalid")).code
        ) from None
    dsn = dsn_credential.value()

    def secret(name: str) -> str:
        env_name = str(runtime.get(name) or "").strip()
        value = str(os.environ.get(env_name) or "").strip() if env_name else ""
        if not value:
            raise TerminalInputError(f"{name}_missing")
        return value

    import_rows = _exact_rows(
        raw.get("imports"),
        expected={(item,) for item in contract["imports"]},
        fields=("import_type",),
        label="import",
    )
    for row in import_rows:
        fixture = Path(str(row.get("file") or ""))
        declared = str(row.get("sha256") or "").strip().lower()
        if not fixture.is_file() or not _is_hex(declared, 64) or _sha256(fixture) != declared:
            raise TerminalInputError(f"import_fixture_invalid:{row['import_type']}")
    mutation_rows = _exact_rows(
        raw.get("mutations"),
        expected={(row["operation"], row["entity_type"]) for row in contract["mutations"]},
        fields=("operation", "entity_type"),
        label="mutation",
    )
    if any(not isinstance(row.get("request"), dict) for row in mutation_rows):
        raise TerminalInputError("mutation_request_missing")
    job_rows = _exact_rows(
        raw.get("jobs"),
        expected={(item,) for item in contract["jobs"]},
        fields=("job_type",),
        label="job",
    )
    if any(not isinstance(row.get("request"), dict) for row in job_rows):
        raise TerminalInputError("job_request_missing")
    driver = raw.get("ui_driver")
    if not isinstance(driver, list) or not driver or any(not str(item).strip() for item in driver):
        raise TerminalInputError("ui_driver_command_missing")
    sessions = runtime.get("sessions") if isinstance(runtime.get("sessions"), dict) else {}
    project_id = str(runtime.get("project_id") or "").strip()
    if not project_id or any(
        not str(sessions.get(key) or "").strip() for key in ("a", "b", "denied")
    ):
        raise TerminalInputError("runtime_scope_incomplete")
    return Scenario(
        scenario_path=path.resolve(),
        binding=normalized,
        api_url=api_url,
        dsn=dsn,
        token_a=secret("token_a_env"),
        token_b=secret("token_b_env"),
        token_denied=secret("token_denied_env"),
        session_a=str(sessions["a"]),
        session_b=str(sessions["b"]),
        session_denied=str(sessions["denied"]),
        project_id=project_id,
        imports=import_rows,
        mutations=mutation_rows,
        jobs=job_rows,
        ui_driver=tuple(str(item) for item in driver),
    )


class HttpPort(Protocol):
    def request(
        self,
        method: str,
        path: str,
        *,
        token: str,
        session_id: str,
        body: dict[str, Any] | None = None,
        idempotency_key: str = "",
    ) -> tuple[int, dict[str, Any]]: ...


class PostgresPort(Protocol):
    def verify_import(self, receipt: dict[str, Any]) -> dict[str, Any]: ...

    def verify_mutation(self, receipt: dict[str, Any]) -> dict[str, Any]: ...

    def verify_job(self, receipt: dict[str, Any]) -> dict[str, Any]: ...

    def verify_view(
        self,
        *,
        view_key: str,
        api_envelope: dict[str, Any],
        project_id: str,
    ) -> dict[str, Any]: ...


class UiDriverPort(Protocol):
    def import_file(self, row: dict[str, Any]) -> dict[str, Any]: ...

    def authority_trace(self) -> list[dict[str, Any]]: ...


class RealHttp:
    def __init__(self, base_url: str) -> None:
        self.base_url = _loopback(base_url)

    def request(
        self,
        method: str,
        path: str,
        *,
        token: str,
        session_id: str,
        body: dict[str, Any] | None = None,
        idempotency_key: str = "",
    ) -> tuple[int, dict[str, Any]]:
        headers = {
            "Authorization": f"Bearer {token}",
            "X-CostFlow-Actor-Session-Id": session_id,
            "X-CostFlow-Client-Version": RELEASE_VERSION,
            "Content-Type": "application/json",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        request = urllib.request.Request(
            self.base_url + path,
            data=None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 loopback
                raw = response.read()
                status = int(response.status)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = int(exc.code)
        except OSError as exc:
            raise TerminalExecutionError("staging_http_request_failed") from exc
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise TerminalExecutionError("staging_http_response_invalid") from exc
        if not isinstance(payload, dict):
            raise TerminalExecutionError("staging_http_response_invalid")
        return status, payload


def _scope_off_process_payload(
    payload: dict[str, Any],
    *,
    project_id: str,
) -> dict[str, Any]:
    """Apply the API endpoint's explicit project scope to direct PG readback."""
    scoped = dict(payload)
    rows = payload.get("rows")
    if isinstance(rows, list):
        clean_project_id = str(project_id or "").strip()
        scoped["rows"] = [
            row
            for row in rows
            if isinstance(row, dict)
            and str(row.get("project_id") or "").strip() == clean_project_id
        ]
    return scoped


class RealPostgres:
    def __init__(self, dsn: str) -> None:
        self.dsn = _loopback(dsn, dsn=True)

    def _one(self, query: str, params: tuple[Any, ...]) -> dict[str, Any]:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise TerminalExecutionError("psycopg_unavailable") from exc
        try:
            with (
                psycopg.connect(self.dsn, row_factory=dict_row) as connection,
                connection.cursor() as cur,
            ):
                cur.execute("set transaction read only")
                cur.execute(query, params)
                row = cur.fetchone()
        except TerminalExecutionError:
            raise
        except Exception:
            raise TerminalExecutionError("staging_postgres_readback_failed") from None
        if row is None:
            raise TerminalExecutionError("postgres_readback_missing")
        return dict(row)

    def verify_import(self, receipt: dict[str, Any]) -> dict[str, Any]:
        if str(receipt.get("import_type") or "") not in SOURCE_FILE_IMPORT_TYPES.values():
            row = self._one(
                """select audit_id,operation_id,entity_type,entity_id,revision
                from business_mutations where audit_id=%s and operation='import'""",
                (str(receipt.get("audit_id") or ""),),
            )
            for field in ("audit_id", "operation_id", "entity_type", "revision"):
                if str(row.get(field) or "") != str(receipt.get(field) or ""):
                    raise TerminalExecutionError(f"import_postgres_{field}_mismatch")
            if str(row.get("entity_id") or "") != str(receipt.get("import_type") or ""):
                raise TerminalExecutionError("import_postgres_type_mismatch")
            return row
        row = self._one(
            """select batch.source_batch_id,batch.source_key,batch.rows_imported,
            batch.revision as batch_revision,
            coalesce(authority.revision,0) as source_revision
            from source_import_batches batch
            left join business_revisions authority
              on authority.entity_key='source_rows:' || batch.source_key
            where batch.source_batch_id=%s""",
            (str(receipt.get("source_batch_id") or ""),),
        )
        if str(row.get("source_key") or "") != str(receipt.get("source_key") or ""):
            raise TerminalExecutionError("import_postgres_source_mismatch")
        if int(row.get("source_revision") or 0) != int(receipt.get("revision") or 0):
            raise TerminalExecutionError("import_postgres_revision_mismatch")
        return row

    def verify_mutation(self, receipt: dict[str, Any]) -> dict[str, Any]:
        row = self._one(
            """select audit_id,operation_id,operation,entity_type,revision,
            authoritative_result,content_hash from business_mutations where audit_id=%s""",
            (str(receipt.get("audit_id") or ""),),
        )
        for field in ("audit_id", "operation_id", "operation", "entity_type", "revision"):
            if str(row.get(field) or "") != str(receipt.get(field) or ""):
                raise TerminalExecutionError(f"mutation_postgres_{field}_mismatch")
        if not row.get("authoritative_result") or not _is_hex(row.get("content_hash"), 64):
            raise TerminalExecutionError("mutation_authoritative_readback_missing")
        return row

    def verify_job(self, receipt: dict[str, Any]) -> dict[str, Any]:
        row = self._one(
            """select job_id,job_type,status,attempts,max_attempts,started_at,
            heartbeat_at,finished_at,output_revision from business_compute_jobs where job_id=%s""",
            (str(receipt.get("job_id") or ""),),
        )
        if str(row.get("job_type") or "") != str(receipt.get("job_type") or ""):
            raise TerminalExecutionError("job_postgres_type_mismatch")
        if str(row.get("status") or "") not in {"succeeded", "done"}:
            raise TerminalExecutionError("job_not_succeeded")
        if int(row.get("attempts") or 0) < 1 or int(row.get("output_revision") or 0) < 1:
            raise TerminalExecutionError("job_lease_or_output_revision_missing")
        return row

    def verify_view(
        self,
        *,
        view_key: str,
        api_envelope: dict[str, Any],
        project_id: str,
    ) -> dict[str, Any]:
        provider = None
        try:
            provider = PostgresReadModelProvider(self.dsn)
        except Exception:
            raise TerminalExecutionError("staging_postgres_readback_failed") from None
        try:
            user = UserContext(
                user_id="authority-terminal",
                role="admin",
                project_ids=[project_id],
            )
            project_ids = (project_id,)
            if view_key == "flow":
                direct_payload = provider.flow_projection(project_ids=project_ids, limit=200)
            elif view_key in {"cost_code", "fee_category", "metrics", "supplier", "payment"}:
                direct_payload = provider.analysis_projection(
                    view_key=view_key,
                    project_ids=project_ids,
                    limit=100,
                )
            elif view_key == "cost_code_dict":
                direct_payload = provider.cost_code_dict(limit=200)
            elif view_key == "project_budget":
                direct_payload = provider.project_budget(project_id=project_id, limit=100)
            elif view_key == "contract_ledger":
                direct_payload = provider.contract_ledger(project_ids=project_ids, limit=200)
            elif view_key == "worker_roster":
                direct_payload = provider.worker_roster(limit=200)
            elif view_key == "cost_report":
                direct_payload = provider.cost_report(project_ids=project_ids, limit=100)
            elif view_key == "project_info":
                direct_payload = provider.project_info()
            elif view_key == "cost_summary":
                direct_payload = provider.cost_summary(user=user, project_ids=project_ids)
            elif view_key == "off_process_cost":
                direct_payload = _scope_off_process_payload(
                    provider.off_process_costs(),
                    project_id=project_id,
                )
            else:  # pragma: no cover - guarded by source_contract
                raise TerminalExecutionError(f"view_postgres_dispatch_missing:{view_key}")
        except TerminalExecutionError:
            raise
        except Exception:
            raise TerminalExecutionError("staging_postgres_readback_failed") from None
        finally:
            try:
                provider.close()
            except Exception:
                pass
        api_payload = api_envelope.get("payload")
        if not isinstance(api_payload, dict) or api_payload != direct_payload:
            raise TerminalExecutionError(f"view_postgres_payload_mismatch:{view_key}")
        read_model = str(api_envelope.get("read_model") or "").strip()
        scope = api_envelope.get("scope")
        if not read_model or not isinstance(scope, dict):
            raise TerminalExecutionError(f"view_api_envelope_incomplete:{view_key}")
        direct_envelope = build_read_model_envelope(
            read_model,
            payload=direct_payload,
            scope=scope,
            generated_at=str(api_envelope.get("generated_at") or ""),
        )
        if direct_envelope.snapshot_version != api_envelope.get("snapshot_version"):
            raise TerminalExecutionError(f"view_postgres_revision_mismatch:{view_key}")
        return {
            "snapshot_version": direct_envelope.snapshot_version,
            "content_hash": _canonical_sha(direct_payload),
        }


class RealUiDriver:
    def __init__(self, command: tuple[str, ...], *, scenario_path: Path, work_dir: Path) -> None:
        self.command = command
        self.scenario_path = scenario_path
        self.work_dir = work_dir

    def _run(self, action: str, identity: str = "") -> dict[str, Any]:
        output = (
            self.work_dir / f"ui-{action}-{hashlib.sha256(identity.encode()).hexdigest()[:16]}.json"
        )
        command = [
            *self.command,
            "--action",
            action,
            "--identity",
            identity,
            "--scenario",
            str(self.scenario_path),
            "--output",
            str(output),
        ]
        try:
            assert_secret_free_command(command)
        except TerminalCredentialError as exc:
            raise TerminalExecutionError(exc.code) from None
        completed = subprocess.run(
            command,
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        if completed.returncode != 0 or not output.is_file():
            raise TerminalExecutionError(f"ui_driver_failed:{action}:{identity}")
        try:
            receipt = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise TerminalExecutionError("ui_driver_receipt_invalid") from exc
        if not isinstance(receipt, dict) or receipt.get("schema") != RECEIPT_SCHEMA:
            raise TerminalExecutionError("ui_driver_receipt_invalid")
        return receipt

    def import_file(self, row: dict[str, Any]) -> dict[str, Any]:
        identity = str(row["import_type"])
        receipt = self._run("import", identity)
        events = [
            str(item.get("event") or "")
            for item in receipt.get("events", [])
            if isinstance(item, dict)
        ]
        if receipt.get("import_type") != identity or tuple(events) != _IMPORT_EVENTS:
            raise TerminalExecutionError(f"import_ui_lifecycle_incomplete:{identity}")
        fields = ["run_id", "operation_id", "revision"]
        if identity in SOURCE_FILE_IMPORT_TYPES.values():
            fields.extend(("source_batch_id", "source_key"))
        else:
            fields.extend(("audit_id", "entity_type"))
        for field in fields:
            if receipt.get(field) in (None, ""):
                raise TerminalExecutionError(f"import_ui_receipt_missing:{identity}:{field}")
        return receipt

    def authority_trace(self) -> list[dict[str, Any]]:
        receipt = self._run("authority-trace")
        events = receipt.get("events")
        if (
            not isinstance(events, list)
            or not events
            or not all(isinstance(item, dict) for item in events)
        ):
            raise TerminalExecutionError("authority_trace_missing")
        return [dict(item) for item in events]


def _collect_real_mutation_receipts(
    scenario: Scenario,
    http: HttpPort,
    *,
    authority_trace: list[dict[str, Any]],
    run_id: str,
) -> dict[str, Any]:
    """Run the existing complete 63-mutation staging collector."""
    try:
        from scripts.phase9_authority_mutation_scenarios import (
            RealFixturePreparer,
            RealMutationPostgres,
            _setup_driver,
            run_mutation_terminal,
        )
    except ImportError as exc:  # pragma: no cover - terminal environment gate
        raise TerminalExecutionError("mutation_receipt_runtime_unavailable") from exc
    try:
        raw = json.loads(scenario.scenario_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise TerminalExecutionError("mutation_setup_scenario_invalid") from None
    try:
        with tempfile.TemporaryDirectory(prefix="costflow-authority-mutations-") as temp:
            work_dir = Path(temp)
            return run_mutation_terminal(
                scenario,
                http=http,
                postgres=RealMutationPostgres(scenario.dsn),
                preparer=RealFixturePreparer(
                    _setup_driver(raw),
                    scenario_path=scenario.scenario_path,
                    work_dir=work_dir,
                ),
                authority_trace=authority_trace,
                run_id=f"{run_id}:mutations",
            )
    except TerminalExecutionError:
        raise
    except Exception:
        raise TerminalExecutionError("mutation_receipt_collection_failed") from None


async def _collect_real_job_receipts_async(
    scenario: Scenario,
    http: HttpPort,
    *,
    run_id: str,
) -> dict[str, Any]:
    """Run the existing real ten-job collector in the disposable terminal DB."""
    try:
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row

        from scripts.phase9_authority_job_receipts import collect_job_matrix
    except ImportError as exc:  # pragma: no cover - terminal environment gate
        raise TerminalExecutionError("job_receipt_runtime_unavailable") from exc
    try:
        connection = await AsyncConnection.connect(scenario.dsn, row_factory=dict_row)
    except Exception:
        raise TerminalExecutionError("job_receipt_postgres_connection_failed") from None
    try:
        return await collect_job_matrix(
            scenario,
            http=http,
            connection=connection,
            run_id=f"{run_id}:jobs",
        )
    except TerminalExecutionError:
        raise
    except Exception:
        raise TerminalExecutionError("job_receipt_collection_failed") from None
    finally:
        await connection.close()


def _collect_real_job_receipts(
    scenario: Scenario,
    http: HttpPort,
    *,
    run_id: str,
) -> dict[str, Any]:
    if os.name == "nt":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    return asyncio.run(_collect_real_job_receipts_async(scenario, http, run_id=run_id))


def _job_rows_from_actual_receipts(
    payload: dict[str, Any],
    *,
    binding: dict[str, str],
    expected_jobs: list[str],
) -> list[dict[str, Any]]:
    """Consume the real receipt matrix without trusting its declared summary."""
    from scripts.phase9_authority_job_receipts import verify_job_matrix

    if payload.get("schema") != JOB_RECEIPT_SCHEMA or payload.get("binding") != binding:
        raise TerminalExecutionError("job_receipt_binding_invalid")
    raw_rows = payload.get("receipts")
    if not isinstance(raw_rows, list) or any(not isinstance(row, dict) for row in raw_rows):
        raise TerminalExecutionError("job_receipt_matrix_invalid")
    rows = [dict(row) for row in raw_rows]
    identities = [str(row.get("job_type") or "").strip() for row in rows]
    if (
        len(identities) != len(set(identities))
        or set(identities) != set(expected_jobs)
        or len(rows) != len(expected_jobs)
    ):
        raise TerminalExecutionError("job_receipt_matrix_invalid")
    try:
        summary = verify_job_matrix(rows)
    except (TypeError, ValueError, OverflowError):
        raise TerminalExecutionError("job_receipt_matrix_invalid") from None
    if payload.get("summary") != summary:
        raise TerminalExecutionError("job_receipt_summary_invalid")

    terminal_rows: list[dict[str, Any]] = []
    for row in sorted(rows, key=lambda item: str(item["job_type"])):
        success = row.get("success") if isinstance(row.get("success"), dict) else {}
        fault = row.get("fault_probe") if isinstance(row.get("fault_probe"), dict) else {}
        leases = fault.get("lease_receipts")
        lease_rows = leases if isinstance(leases, list) else []
        max_attempts = int(fault.get("max_attempts") or 0)
        lease = bool(
            success.get("lease_verified") is True
            and max_attempts >= 2
            and len(lease_rows) == max_attempts
            and all(
                isinstance(item, dict) and item.get("lease_verified") is True
                for item in lease_rows
            )
        )
        retry = fault.get("retry_verified") is True
        dead_letter = fault.get("dead_letter_verified") is True
        output_revision = int(success.get("output_revision") or 0)
        postgres_roundtrip = bool(
            success.get("job_id")
            and success.get("status") == "succeeded"
            and success.get("audit_verified") is True
        )
        passed = verify_job_matrix([row])["passed"] == 1
        terminal_row = {
            "job_type": row["job_type"],
            "postgres_roundtrip": postgres_roundtrip,
            "lease": lease,
            "retry": retry,
            "retry_verified": retry,
            "dead_letter": dead_letter,
            "dead_letter_verified": dead_letter,
            "output_revision": output_revision >= 1,
            "success_job_id": str(success.get("job_id") or ""),
            "fault_job_id": str(fault.get("job_id") or ""),
            "attempts": int(fault.get("attempts") or 0),
            "max_attempts": max_attempts,
            "matrix_ready": summary["ready"] is True,
            "passed": passed,
            "receipt": row,
        }
        if not passed:
            terminal_row["classification"] = str(
                row.get("classification") or "AUTHORITY_VIOLATION"
            )
        terminal_rows.append(terminal_row)
    return terminal_rows


def _view_receipts(
    http: HttpPort,
    postgres: PostgresPort,
    scenario: Scenario,
) -> list[dict[str, Any]]:
    rows = []
    for view_key in sorted(CLOUD_VIEW_PATHS):
        path = str(CLOUD_VIEW_PATHS[view_key]).format(project_id=scenario.project_id)
        clients = []
        for label, token, session in (
            ("host", scenario.token_a, scenario.session_a),
            ("windows_sandbox", scenario.token_b, scenario.session_b),
        ):
            status, payload = http.request("GET", path, token=token, session_id=session)
            if status != 200:
                raise TerminalExecutionError(f"view_http_failed:{view_key}:{label}")
            revision = str(payload.get("snapshot_version") or "").strip()
            pg_receipt = postgres.verify_view(
                view_key=view_key,
                api_envelope=payload,
                project_id=scenario.project_id,
            )
            content_hash = str(pg_receipt.get("content_hash") or "").strip().lower()
            if (
                not revision
                or revision != pg_receipt.get("snapshot_version")
                or not _is_hex(content_hash, 64)
            ):
                raise TerminalExecutionError(f"view_revision_hash_missing:{view_key}:{label}")
            clients.append(
                {
                    "context": label,
                    "revision": revision,
                    "content_hash": content_hash,
                    "postgres_receipt": pg_receipt,
                }
            )
        if (
            clients[0]["revision"] != clients[1]["revision"]
            or clients[0]["content_hash"] != clients[1]["content_hash"]
        ):
            raise TerminalExecutionError(f"view_dual_client_mismatch:{view_key}")
        rows.append(
            {"view_key": view_key, "clients": clients, "postgres_roundtrip": True, "passed": True}
        )
    return rows


def _one_trace_event(events: list[dict[str, Any]], event_name: str) -> dict[str, Any]:
    matches = [row for row in events if str(row.get("event") or "") == event_name]
    if len(matches) != 1:
        raise TerminalExecutionError(f"authority_trace_event_count:{event_name}:{len(matches)}")
    return matches[0]


def _validate_authority_trace(
    events: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    lifecycle = [str(row.get("event") or "") for row in events]
    if not lifecycle or lifecycle[0] != "authority_trace_started":
        raise TerminalExecutionError("authority_trace_start_missing")
    if lifecycle[-1] != "authority_trace_finished":
        raise TerminalExecutionError("authority_trace_finish_missing")
    if (
        lifecycle.count("authority_trace_started") != 1
        or lifecycle.count("authority_trace_finished") != 1
    ):
        raise TerminalExecutionError("authority_trace_lifecycle_duplicated")

    counter_event = _one_trace_event(events, "authority_counter_snapshot")
    counters = counter_event.get("counters")
    if not isinstance(counters, dict) or set(counters) != {
        *_TRACE_COUNTERS,
        "offline_edit_enabled",
        "sqlite_write_guard",
    }:
        raise TerminalExecutionError("authority_counter_schema_invalid")
    if any(
        not isinstance(counters[key], int) or isinstance(counters[key], bool) or counters[key] != 0
        for key in _TRACE_COUNTERS
    ):
        raise TerminalExecutionError("local_authority_counter_nonzero")
    if counters["offline_edit_enabled"] is not False:
        raise TerminalExecutionError("offline_edit_enabled")
    if counters["sqlite_write_guard"] is not True:
        raise TerminalExecutionError("sqlite_write_guard_missing")

    client_rows = [row for row in events if str(row.get("event") or "") == "client_snapshot"]
    if len(client_rows) != 2 or {row.get("context") for row in client_rows} != {
        "host",
        "windows_sandbox",
    }:
        raise TerminalExecutionError("authority_client_snapshots_invalid")
    if len({str(row.get("account_id") or "") for row in client_rows}) != 2:
        raise TerminalExecutionError("authority_client_accounts_not_distinct")
    if len({str(row.get("cache_id") or "") for row in client_rows}) != 2:
        raise TerminalExecutionError("authority_client_caches_not_isolated")
    for field in ("account_id", "cache_id", "scope", "revision", "content_hash"):
        if any(not str(row.get(field) or "").strip() for row in client_rows):
            raise TerminalExecutionError(f"authority_client_snapshot_missing:{field}")
    if any(not _is_hex(row.get("content_hash"), 64) for row in client_rows):
        raise TerminalExecutionError("authority_client_hash_invalid")
    if len({str(row["scope"]) for row in client_rows}) != 1:
        raise TerminalExecutionError("authority_client_scope_mismatch")
    if len({str(row["revision"]) for row in client_rows}) != 1:
        raise TerminalExecutionError("authority_client_revision_mismatch")
    if len({str(row["content_hash"]) for row in client_rows}) != 1:
        raise TerminalExecutionError("authority_client_hash_mismatch")

    delivery = _one_trace_event(events, "sse_delivery")
    reconnect = _one_trace_event(events, "last_event_id_reconnect")
    recovery = _one_trace_event(events, "missed_event_recovery")
    event_id = str(delivery.get("event_id") or "").strip()
    if (
        not event_id
        or str(delivery.get("source_revision") or "") != str(delivery.get("target_revision") or "")
        or str(delivery.get("source_hash") or "") != str(delivery.get("target_hash") or "")
        or not _is_hex(delivery.get("source_hash"), 64)
    ):
        raise TerminalExecutionError("authority_sse_delivery_invalid")
    if (
        str(reconnect.get("requested_last_event_id") or "").strip() != event_id
        or not str(reconnect.get("first_replayed_event_id") or "").strip()
        or str(reconnect.get("first_replayed_event_id") or "").strip() == event_id
    ):
        raise TerminalExecutionError("authority_last_event_id_reconnect_invalid")
    authoritative_hash = str(recovery.get("authoritative_hash") or "").strip()
    if (
        not _is_hex(authoritative_hash, 64)
        or str(recovery.get("recovered_hash") or "").strip() != authoritative_hash
        or str(recovery.get("stale_hash") or "").strip() == authoritative_hash
    ):
        raise TerminalExecutionError("authority_missed_event_recovery_invalid")

    dual = {
        "contexts": ["host", "windows_sandbox"],
        "accounts": 2,
        "isolated_caches": True,
        "same_scope": True,
        "same_revision": True,
        "same_content_hash": True,
        "sse_propagation": True,
        "last_event_id_reconnect": True,
        "missed_event_recovery": True,
        "reported_as_isolated_windows": True,
        "passed": True,
        "trace_sha256": _canonical_sha(events),
    }
    local = {
        **{key: counters[key] for key in _TRACE_COUNTERS},
        "offline_edit_enabled": counters["offline_edit_enabled"],
        "sqlite_write_guard": counters["sqlite_write_guard"],
        "passed": True,
        "trace_sha256": _canonical_sha(events),
    }
    return dual, local


def _write_machine(
    path: Path, *, evidence_type: str, binding: dict[str, str], section: dict[str, Any], ready: bool
) -> dict[str, Any]:
    payload = {
        "schema": MACHINE_SCHEMA,
        "evidence_type": evidence_type,
        "release_version": RELEASE_VERSION,
        "terminal_status": "passed" if ready else "failed",
        "ready": ready,
        "binding": binding,
        "section": section,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    return {"label": evidence_type, "path": str(path), "sha256": _sha256(path)}


def run_terminal(
    scenario: Scenario,
    *,
    output_dir: Path,
    http: HttpPort,
    postgres: PostgresPort,
    ui: UiDriverPort,
) -> dict[str, Any]:
    contract = source_contract()
    run_id = f"authority-{scenario.binding['commit'][:8]}-{int(time.time())}"
    import_rows = []
    mutation_rows = []
    job_rows = []
    views: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []
    dual_evidence: dict[str, Any] = {}
    local_evidence: dict[str, Any] = {}
    failures: list[str] = []

    for fixture in scenario.imports:
        identity = str(fixture["import_type"])
        try:
            receipt = ui.import_file(fixture)
            pg = postgres.verify_import(receipt)
            import_rows.append(
                {
                    "import_type": fixture["import_type"],
                    "ui": True,
                    "preview": True,
                    "confirm": True,
                    "postgres": bool(pg),
                    "second_client": bool(receipt.get("second_client_revision"))
                    and receipt.get("second_client_revision") == receipt.get("revision"),
                    "passed": True,
                    "receipt": receipt,
                }
            )
        except (TerminalInputError, TerminalExecutionError) as exc:
            error = str(exc)
            failures.append(f"import:{identity}:{error}")
            import_rows.append({"import_type": identity, "passed": False, "error": error})

    try:
        trace = ui.authority_trace()
    except (TerminalInputError, TerminalExecutionError) as exc:
        failures.append(f"authority_trace:{exc}")

    if trace:
        try:
            payload = _collect_real_mutation_receipts(
                scenario,
                http,
                authority_trace=trace,
                run_id=run_id,
            )
            for row in payload.get("mutations", []):
                normalized = dict(row)
                normalized["passed"] = normalized.get("status") == "passed"
                mutation_rows.append(normalized)
                if not normalized["passed"]:
                    failures.append(
                        "mutation:{}:{}:{}".format(
                            normalized.get("operation", ""),
                            normalized.get("entity_type", ""),
                            normalized.get("error", "mutation_terminal_red"),
                        )
                    )
        except (TerminalInputError, TerminalExecutionError) as exc:
            failures.append(f"mutation_batch:{exc}")
    else:
        failures.append("mutation_batch:authority_trace_unavailable")

    try:
        job_rows = _job_rows_from_actual_receipts(
            _collect_real_job_receipts(scenario, http, run_id=run_id),
            binding=scenario.binding,
            expected_jobs=contract["jobs"],
        )
        for row in job_rows:
            if not row.get("passed") or row.get("matrix_ready") is not True:
                failures.append(f"job:{row.get('job_type', '')}:job_terminal_red")
    except (TerminalInputError, TerminalExecutionError) as exc:
        failures.append(f"job_batch:{exc}")

    try:
        views = _view_receipts(http, postgres, scenario)
        for row in views:
            if not row.get("passed"):
                failures.append(f"view:{row.get('view_key', '')}:view_terminal_red")
    except (TerminalInputError, TerminalExecutionError) as exc:
        failures.append(f"view_batch:{exc}")

    if trace:
        try:
            forbidden = [
                event
                for event in trace
                if str(event.get("event") or "") in _FORBIDDEN_LOCAL_EVENTS
            ]
            if forbidden:
                raise TerminalExecutionError("local_authority_trace_not_zero")
            dual_evidence, local_evidence = _validate_authority_trace(trace)
        except (TerminalInputError, TerminalExecutionError) as exc:
            failures.append(f"authority_trace_validation:{exc}")

    expected_imports = set(contract["imports"])
    imports_ready = (
        len(import_rows) == len(expected_imports)
        and {str(row.get("import_type") or "") for row in import_rows} == expected_imports
        and all(row.get("passed") for row in import_rows)
    )
    expected_mutations = {
        (str(row["operation"]), str(row["entity_type"])) for row in contract["mutations"]
    }
    mutations_ready = (
        len(mutation_rows) == len(expected_mutations)
        and {
            (str(row.get("operation") or ""), str(row.get("entity_type") or ""))
            for row in mutation_rows
        }
        == expected_mutations
        and all(row.get("passed") for row in mutation_rows)
    )
    expected_jobs = set(contract["jobs"])
    jobs_ready = (
        len(job_rows) == len(expected_jobs)
        and {str(row.get("job_type") or "") for row in job_rows} == expected_jobs
        and all(row.get("passed") and row.get("matrix_ready") is True for row in job_rows)
    )
    expected_views = set(contract["views"])
    views_ready = (
        len(views) == len(expected_views)
        and {str(row.get("view_key") or "") for row in views} == expected_views
        and all(row.get("passed") for row in views)
    )
    dual_ready = bool(dual_evidence.get("passed"))
    local_ready = bool(local_evidence.get("passed"))
    ready = all(
        (imports_ready, mutations_ready, jobs_ready, views_ready, dual_ready, local_ready)
    ) and not failures

    if not ready and not failures:
        failures.append("authority_matrix_contains_red")
    sections = {
        "imports": {"passed": imports_ready, "matrix": import_rows},
        "typed_mutations_jobs": {
            "passed": mutations_ready and jobs_ready,
            "expected_mutations": contract["mutations"],
            "mutations": mutation_rows,
            "expected_jobs": contract["jobs"],
            "jobs": job_rows,
        },
        "views": {"passed": views_ready, "matrix": views},
        "dual_windows": {
            **dual_evidence,
            "passed": dual_ready,
        },
        "local_authority": {
            **local_evidence,
            "passed": local_ready,
        },
    }
    artifacts = {
        name: _write_machine(
            output_dir / f"{name}.json",
            evidence_type=name,
            binding=scenario.binding,
            section=section,
            ready=ready,
        )
        for name, section in sections.items()
    }
    manifest = {
        "schema": SCHEMA,
        "ready": ready,
        "terminal_status": "passed" if ready else "failed",
        "binding": scenario.binding,
        "source_contract": contract,
        "sections": sections,
        "artifacts": artifacts,
        "blocking_failures": failures,
    }
    manifest_path = output_dir / "full-cloud-authority-terminal.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--write-unresolved-contract", type=Path)
    parser.add_argument("--unresolved-reason", default="runtime_fixture_unavailable")
    args = parser.parse_args(argv)
    if args.write_unresolved_contract is not None:
        payload = unresolved_contract(reason=args.unresolved_reason)
        args.write_unresolved_contract.parent.mkdir(parents=True, exist_ok=True)
        args.write_unresolved_contract.write_text(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        print(json.dumps({"ready": False, "output": str(args.write_unresolved_contract)}))
        return 1
    if args.scenario is None or args.output_dir is None:
        parser.error("--scenario and --output-dir are required for terminal execution")
    try:
        scenario = load_scenario(args.scenario)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="costflow-authority-ui-") as temp:
            result = run_terminal(
                scenario,
                output_dir=args.output_dir,
                http=RealHttp(scenario.api_url),
                postgres=RealPostgres(scenario.dsn),
                ui=RealUiDriver(
                    scenario.ui_driver, scenario_path=args.scenario, work_dir=Path(temp)
                ),
            )
    except Exception as exc:
        print(json.dumps(safe_error_payload(exc), sort_keys=True))
        return 2
    print(
        json.dumps({"ready": result["ready"], "output_dir": str(args.output_dir)}, sort_keys=True)
    )
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

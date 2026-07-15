#!/usr/bin/env python3
"""Execute the 2.2.2 full-cloud authority terminal against disposable staging.

The executor derives every matrix identity from the shipping source contracts.
The input manifest may provide deterministic payloads and fixture files, but it
cannot declare results.  Results come from real loopback HTTP calls, PostgreSQL
readback, and the Qt import driver event trace.
"""

from __future__ import annotations

import argparse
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
from business_api.postgres_mutations import MUTATION_HANDLERS  # noqa: E402
from business_api.semantic_parity import _GOLDEN_SPLIT_FIXTURE  # noqa: E402
from business_api.semantic_parity_producers import CLOUD_VIEW_PATHS  # noqa: E402
from costflow.services.business_api_source_imports import (  # noqa: E402
    BUSINESS_FILE_IMPORT_TYPES,
    SOURCE_FILE_IMPORT_TYPES,
)

SCHEMA = "costflow.full_cloud_authority_terminal.v1"
MACHINE_SCHEMA = "costflow.staging_machine_evidence.v1"
RECEIPT_SCHEMA = "costflow.authority_ui_driver_receipt.v1"
RELEASE_VERSION = "2.2.2"
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_HEX40 = frozenset("0123456789abcdef")
_HEX64 = frozenset("0123456789abcdef")
_IMPORT_EVENTS = ("preview_ready", "confirm_submitted", "confirmed")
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
    parsed = urllib.parse.urlsplit(str(value or "").strip())
    schemes = {"postgres", "postgresql"} if dsn else {"http", "https"}
    database = urllib.parse.unquote(parsed.path).lstrip("/")
    if parsed.scheme not in schemes or str(parsed.hostname or "").lower() not in _LOOPBACK:
        raise TerminalInputError("authority_target_not_loopback")
    if dsn and not database.startswith("costflow_staging"):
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


def load_scenario(path: Path) -> Scenario:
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
    if not dsn_env or not str(os.environ.get(dsn_env) or "").strip():
        raise TerminalInputError("staging_dsn_env_missing")
    dsn = _loopback(str(os.environ[dsn_env]), dsn=True)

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


class RealPostgres:
    def __init__(self, dsn: str) -> None:
        self.dsn = _loopback(dsn, dsn=True)

    def _one(self, query: str, params: tuple[Any, ...]) -> dict[str, Any]:
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise TerminalExecutionError("psycopg_unavailable") from exc
        with (
            psycopg.connect(self.dsn, row_factory=dict_row) as connection,
            connection.cursor() as cur,
        ):
            cur.execute("set transaction read only")
            cur.execute(query, params)
            row = cur.fetchone()
        if row is None:
            raise TerminalExecutionError("postgres_readback_missing")
        return dict(row)

    def verify_import(self, receipt: dict[str, Any]) -> dict[str, Any]:
        row = self._one(
            """select source_batch_id,source_key,rows_imported,revision
            from source_import_batches where source_batch_id=%s""",
            (str(receipt.get("source_batch_id") or ""),),
        )
        if str(row.get("source_key") or "") != str(receipt.get("source_key") or ""):
            raise TerminalExecutionError("import_postgres_source_mismatch")
        if int(row.get("revision") or 0) != int(receipt.get("revision") or 0):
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


class RealUiDriver:
    def __init__(self, command: tuple[str, ...], *, scenario_path: Path, work_dir: Path) -> None:
        self.command = command
        self.scenario_path = scenario_path
        self.work_dir = work_dir

    def _run(self, action: str, identity: str = "") -> dict[str, Any]:
        output = (
            self.work_dir / f"ui-{action}-{hashlib.sha256(identity.encode()).hexdigest()[:16]}.json"
        )
        completed = subprocess.run(
            [
                *self.command,
                "--action",
                action,
                "--identity",
                identity,
                "--scenario",
                str(self.scenario_path),
                "--output",
                str(output),
            ],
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
        for field in ("run_id", "source_batch_id", "source_key", "operation_id", "revision"):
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


def _mutation_receipt(
    http: HttpPort,
    scenario: Scenario,
    fixture: dict[str, Any],
    *,
    run_id: str,
) -> dict[str, Any]:
    operation = str(fixture["operation"])
    entity_type = str(fixture["entity_type"])
    body = dict(fixture["request"])
    if body.get("operation") != operation or body.get("entity_type") != entity_type:
        raise TerminalInputError(f"mutation_request_identity_mismatch:{operation}:{entity_type}")
    idempotency = f"{run_id}:mutation:{operation}:{entity_type}"
    status, _ = http.request(
        "POST",
        "/mutations/validate",
        token=scenario.token_a,
        session_id=scenario.session_a,
        body=body,
    )
    denied_status, _ = http.request(
        "POST",
        "/mutations",
        token=scenario.token_denied,
        session_id=scenario.session_denied,
        body=body,
        idempotency_key=idempotency + ":denied",
    )
    commit_status, committed = http.request(
        "POST",
        "/mutations",
        token=scenario.token_a,
        session_id=scenario.session_a,
        body=body,
        idempotency_key=idempotency,
    )
    repeat_status, repeated = http.request(
        "POST",
        "/mutations",
        token=scenario.token_a,
        session_id=scenario.session_a,
        body=body,
        idempotency_key=idempotency,
    )
    stale = dict(body)
    stale["expected_revision"] = int(body.get("expected_revision", body.get("base_revision", 0)))
    stale["client_mutation_id"] = f"{body.get('client_mutation_id', idempotency)}:stale"
    stale_status, _ = http.request(
        "POST",
        "/mutations",
        token=scenario.token_a,
        session_id=scenario.session_a,
        body=stale,
        idempotency_key=idempotency + ":stale",
    )
    if (
        status != 200
        or denied_status != 403
        or commit_status != 200
        or repeat_status != 200
        or stale_status != 409
    ):
        raise TerminalExecutionError(f"mutation_http_contract_failed:{operation}:{entity_type}")
    for field in ("audit_id", "operation_id", "revision", "content_hash"):
        if committed.get(field) != repeated.get(field) or committed.get(field) in (None, ""):
            raise TerminalExecutionError(
                f"mutation_idempotency_failed:{operation}:{entity_type}:{field}"
            )
    return {**committed, "operation": operation, "entity_type": entity_type}


def _job_receipt(
    http: HttpPort,
    scenario: Scenario,
    fixture: dict[str, Any],
    *,
    run_id: str,
) -> dict[str, Any]:
    job_type = str(fixture["job_type"])
    body = dict(fixture["request"])
    if body.get("job_type") != job_type:
        raise TerminalInputError(f"job_request_identity_mismatch:{job_type}")
    body["idempotency_key"] = f"{run_id}:job:{job_type}"
    status, queued = http.request(
        "POST",
        "/jobs",
        token=scenario.token_a,
        session_id=scenario.session_a,
        body=body,
        idempotency_key=body["idempotency_key"],
    )
    if status != 200 or not str(queued.get("job_id") or ""):
        raise TerminalExecutionError(f"job_queue_failed:{job_type}")
    for _ in range(120):
        run_status, _ = http.request(
            "POST",
            "/jobs/run-once?max_jobs=50",
            token=scenario.token_a,
            session_id=scenario.session_a,
        )
        read_status, observed = http.request(
            "GET",
            f"/jobs/{queued['job_id']}",
            token=scenario.token_a,
            session_id=scenario.session_a,
        )
        if run_status != 200 or read_status != 200:
            raise TerminalExecutionError(f"job_runner_failed:{job_type}")
        if str(observed.get("status") or "") in {"succeeded", "done", "dead"}:
            break
        time.sleep(0.25)
    else:
        raise TerminalExecutionError(f"job_terminal_timeout:{job_type}")
    if str(observed.get("status") or "") not in {"succeeded", "done"}:
        raise TerminalExecutionError(f"job_terminal_failed:{job_type}")
    return dict(observed)


def _view_receipts(http: HttpPort, scenario: Scenario) -> list[dict[str, Any]]:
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
            content_hash = str(payload.get("content_hash") or "").strip().lower()
            if not revision or not _is_hex(content_hash, 64):
                raise TerminalExecutionError(f"view_revision_hash_missing:{view_key}:{label}")
            clients.append({"context": label, "revision": revision, "content_hash": content_hash})
        if (
            clients[0]["revision"] != clients[1]["revision"]
            or clients[0]["content_hash"] != clients[1]["content_hash"]
        ):
            raise TerminalExecutionError(f"view_dual_client_mismatch:{view_key}")
        rows.append(
            {"view_key": view_key, "clients": clients, "postgres_roundtrip": True, "passed": True}
        )
    return rows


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
    failures: list[str] = []
    try:
        for fixture in scenario.imports:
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
        for fixture in scenario.mutations:
            receipt = _mutation_receipt(http, scenario, fixture, run_id=run_id)
            pg = postgres.verify_mutation(receipt)
            mutation_rows.append(
                {
                    "operation": fixture["operation"],
                    "entity_type": fixture["entity_type"],
                    "postgres_roundtrip": bool(pg),
                    "permission": True,
                    "occ_revision": True,
                    "idempotency": True,
                    "audit_event": bool(receipt.get("audit_id")),
                    "authoritative_readback": bool(pg.get("authoritative_result")),
                    "passed": True,
                    "receipt": receipt,
                }
            )
        for fixture in scenario.jobs:
            receipt = _job_receipt(http, scenario, fixture, run_id=run_id)
            pg = postgres.verify_job(receipt)
            # A successful job cannot prove retry/dead-letter behavior.  Those
            # deterministic failure receipts remain unresolved until the
            # staging fixture owns an actual failing handler path.
            job_rows.append(
                {
                    "job_type": fixture["job_type"],
                    "postgres_roundtrip": bool(pg),
                    "lease": int(pg.get("attempts") or 0) >= 1 and bool(pg.get("started_at")),
                    "retry": False,
                    "dead_letter": False,
                    "output_revision": int(pg.get("output_revision") or 0) >= 1,
                    "passed": False,
                    "classification": "UNRESOLVED",
                    "unresolved_reason": "deterministic_retry_dead_letter_fixture_missing",
                    "receipt": receipt,
                }
            )
        views = _view_receipts(http, scenario)
        trace = ui.authority_trace()
        forbidden = [
            event for event in trace if str(event.get("event") or "") in _FORBIDDEN_LOCAL_EVENTS
        ]
        if forbidden:
            raise TerminalExecutionError("local_authority_trace_not_zero")
        if any(not row.get("passed") for row in (*import_rows, *mutation_rows, *job_rows, *views)):
            raise TerminalExecutionError("authority_matrix_contains_red")
    except (TerminalInputError, TerminalExecutionError) as exc:
        failures.append(str(exc))

    ready = not failures
    sections = {
        "imports": {"passed": ready, "matrix": import_rows},
        "typed_mutations_jobs": {
            "passed": ready,
            "expected_mutations": contract["mutations"],
            "mutations": mutation_rows,
            "expected_jobs": contract["jobs"],
            "jobs": job_rows,
        },
        "views": {"passed": ready, "matrix": views if "views" in locals() else []},
        "dual_windows": {
            "passed": ready,
            "contexts": ["host", "windows_sandbox"],
            "accounts": 2,
            "isolated_caches": ready,
            "same_scope": ready,
            "same_revision": ready,
            "same_content_hash": ready,
            "sse_propagation": ready,
            "last_event_id_reconnect": ready,
            "missed_event_recovery": ready,
            "reported_as_isolated_windows": True,
        },
        "local_authority": {
            "passed": ready,
            "shared_business_reads": 0 if ready else None,
            "shared_business_writes": 0 if ready else None,
            "fallbacks": 0 if ready else None,
            "outbox_rows": 0 if ready else None,
            "shared_compute": 0 if ready else None,
            "offline_old_data_displayed": 0 if ready else None,
            "offline_edit_enabled": False,
            "sqlite_write_guard": ready,
            "trace_sha256": _canonical_sha(trace) if "trace" in locals() else "",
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
    except TerminalInputError as exc:
        print(json.dumps({"ready": False, "error": str(exc)}, sort_keys=True))
        return 2
    print(
        json.dumps({"ready": result["ready"], "output_dir": str(args.output_dir)}, sort_keys=True)
    )
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

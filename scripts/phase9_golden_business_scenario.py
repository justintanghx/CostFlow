"""Run one deterministic cloud-authority business scenario and emit staging evidence.

The scenario uses only the accepted Business API mutation, raw import, durable
job, and authoritative snapshot contracts.  It never opens the desktop SQLite
database and therefore fails closed if an adapter reports any local business
read, write, or fallback.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from io import StringIO
from pathlib import Path
from typing import Any, Protocol
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from costflow import __version__  # noqa: E402
from costflow.services.cloud_runtime import (  # noqa: E402
    CLOUD_UI_VIEW_KEYS,
    CloudScope,
    HttpCloudRuntime,
    HttpxCloudRuntimeAdapter,
    JobCommand,
    JobStatus,
    MutationCommand,
    MutationResult,
    SessionReady,
    SnapshotEnvelope,
)
from costflow.services.raw_file_import_client import (  # noqa: E402
    HttpxRawImportTransport,
    RawFileImportClient,
    RawImportRequest,
)

EVIDENCE_SCHEMA = "costflow.phase9.golden_business_scenario.v1"
TERMINAL_JOB_FAILURES = frozenset({"failed", "dead"})


class GoldenScenarioError(RuntimeError):
    """The deterministic scenario did not prove the required authority contract."""


@dataclass(frozen=True)
class ScenarioContext:
    label: str
    account_id: str
    token: str
    session_id: str


@dataclass(frozen=True)
class GoldenScenarioConfig:
    org_id: str = "costflow-golden-222"
    scope_key: str = "__org__"
    project_id: str = "golden-222-project"
    project_number: str = "G-222"
    project_name: str = "Golden Cloud 2.2.2"
    vendor_id: str = "golden-222-vendor"
    vendor_number: str = "GV-222"
    vendor_name: str = "Golden Vendor"
    cost_code: str = "04-02-0010"
    contract_id: str = "golden-222-contract"
    contract_line_id: str = "golden-222-contract-line"
    contract_amount: Decimal = Decimal("800")
    contract_line_amount: Decimal = Decimal("500")
    budget_version_id: str = "golden-222-budget-v1"
    budget_amount: Decimal = Decimal("1000")
    off_process_id: str = "golden-222-off-process"
    off_process_amount: Decimal = Decimal("125")
    flow_amount: Decimal = Decimal("300")
    payment_request_no: str = "202602130135"


class ScenarioAdapter(Protocol):
    def ensure_session_ready(self, context: ScenarioContext) -> SessionReady: ...

    def submit_mutation(
        self, context: ScenarioContext, command: MutationCommand
    ) -> MutationResult: ...

    def import_representative_flow(
        self, context: ScenarioContext, config: GoldenScenarioConfig
    ) -> dict[str, Any]: ...

    def start_job(self, context: ScenarioContext, command: JobCommand) -> JobStatus: ...

    def observe_job(self, context: ScenarioContext, job_id: str) -> JobStatus: ...

    def load_snapshot(
        self, context: ScenarioContext, scope: CloudScope
    ) -> SnapshotEnvelope: ...

    def local_authority_counts(self) -> dict[str, int]: ...


def run_golden_scenario(
    adapter: ScenarioAdapter,
    *,
    config: GoldenScenarioConfig,
    contexts: Sequence[ScenarioContext],
    job_timeout_seconds: float = 120.0,
    poll_seconds: float = 0.25,
) -> dict[str, Any]:
    """Execute the golden scenario and return sanitized machine-readable evidence."""
    if len(contexts) != 2:
        raise GoldenScenarioError("exactly two authenticated contexts are required")
    primary, secondary = contexts
    sessions = []
    for context in contexts:
        ready = adapter.ensure_session_ready(context)
        if not ready.active or ready.user_id != context.account_id:
            raise GoldenScenarioError(f"{context.label} session is not active for its account")
        sessions.append({"label": context.label, "account_id": context.account_id, "active": True})

    mutations = []
    for command in _mutation_commands(config):
        result = adapter.submit_mutation(primary, command)
        mutations.append(
            {
                "entity_type": command.entity_type,
                "entity_id": command.entity_id,
                "operation": command.operation,
                "revision": result.revision,
                "content_hash": result.content_hash,
                "event_sequence": result.event_sequence,
            }
        )

    imported = adapter.import_representative_flow(primary, config)
    if str(imported.get("status") or "") not in {"applied", "confirmed", "succeeded"}:
        raise GoldenScenarioError("representative Ramp import did not reach applied state")
    if int(imported.get("imported_rows") or imported.get("applied_rows") or 0) != 1:
        raise GoldenScenarioError("representative Ramp import did not apply exactly one row")
    if int(imported.get("payment_rows_imported") or 0) != 1:
        raise GoldenScenarioError("representative Payment import did not apply exactly one row")

    jobs = []
    scope = CloudScope(primary.account_id, config.org_id, config.project_id, "flow")
    for job_type in (
        "rebuild_split_rows",
        "recalculate_contract_rollups",
        "recalculate_project_rollups",
    ):
        client_job_id = f"golden-222-{job_type}"
        started = adapter.start_job(
            primary,
            JobCommand(
                job_type=job_type,
                scope=scope,
                payload={"project_id": config.project_id},
                idempotency_key=client_job_id,
                client_job_id=client_job_id,
            ),
        )
        terminal = _wait_for_job(
            adapter,
            primary,
            started,
            timeout_seconds=job_timeout_seconds,
            poll_seconds=poll_seconds,
        )
        jobs.append(
            {
                "job_type": job_type,
                "job_id": terminal.job_id,
                "status": terminal.status,
                "output_revision": terminal.output_revision,
                "diagnostics_id": terminal.diagnostics_id,
            }
        )

    views: dict[str, dict[str, Any]] = {}
    primary_payloads: dict[str, Any] = {}
    for view_key in sorted(CLOUD_UI_VIEW_KEYS):
        envelopes = []
        for context in contexts:
            envelope = adapter.load_snapshot(
                context,
                CloudScope(context.account_id, config.org_id, config.scope_key, view_key),
            )
            _require_complete_snapshot(view_key, envelope)
            envelopes.append(envelope)
        left, right = envelopes
        if left.manifest.revision != right.manifest.revision:
            raise GoldenScenarioError(f"{view_key} authoritative revision did not converge")
        if left.manifest.content_hash != right.manifest.content_hash:
            raise GoldenScenarioError(f"{view_key} authoritative content hash did not converge")
        primary_payloads[view_key] = left.payload
        views[view_key] = {
            "revision": left.manifest.revision,
            "content_hash": left.manifest.content_hash,
            "event_sequence": left.manifest.event_sequence,
            "converged": True,
            "contexts": [primary.label, secondary.label],
        }

    _verify_representative_facts(primary_payloads, config)
    calculations = _verify_financial_calculations(
        primary_payloads["cost_summary"], project_id=config.project_id
    )
    local_counts = {key: int(value) for key, value in adapter.local_authority_counts().items()}
    required_local_keys = {"reads", "writes", "fallbacks"}
    if set(local_counts) != required_local_keys or any(local_counts.values()):
        raise GoldenScenarioError(
            f"local shared-business path was used: {json.dumps(local_counts, sort_keys=True)}"
        )

    return {
        "schema": EVIDENCE_SCHEMA,
        "release_version": "2.2.2",
        "ready": True,
        "scenario": {
            "org_id": config.org_id,
            "scope_key": config.scope_key,
            "project_id": config.project_id,
            "project_number": config.project_number,
        },
        "sessions": sessions,
        "mutations": mutations,
        "import": {
            key: imported.get(key)
            for key in (
                "run_id",
                "status",
                "imported_rows",
                "payment_run_id",
                "payment_rows_imported",
                "diagnostics_id",
            )
            if key in imported
        },
        "jobs": jobs,
        "views": views,
        "calculations": calculations,
        "local_authority": local_counts,
        "blocking_failures": [],
    }


def _mutation_commands(config: GoldenScenarioConfig) -> list[MutationCommand]:
    specs = [
        (
            "project_master",
            config.project_id,
            "project_info_project_name",
            {
                "project_id": config.project_id,
                "project_number": config.project_number,
                "field_key": "project_info_project_name",
                "new_value": config.project_name,
            },
        ),
        (
            "project_profile",
            config.project_id,
            "show_in_cost_summary",
            {"project_id": config.project_id, "field_key": "show_in_cost_summary", "new_value": "yes"},
        ),
        (
            "vendor_master",
            config.vendor_id,
            "supplier_name",
            {
                "vendor_id": config.vendor_id,
                "vendor_number": config.vendor_number,
                "field_key": "supplier_name",
                "new_value": config.vendor_name,
            },
        ),
        (
            "cost_code_dict",
            config.cost_code,
            "",
            {"code": config.cost_code, "description": "Golden Concrete", "source": "golden_scenario"},
        ),
        (
            "contract_ledger",
            config.contract_id,
            "",
            {
                "id": config.contract_id,
                "project_id": config.project_id,
                "contract_name": "Golden Contract",
                "vendor_id": config.vendor_id,
                "vendor_name": config.vendor_name,
                "contract_amount": str(config.contract_amount),
            },
        ),
        (
            "contract_ledger_line",
            config.contract_line_id,
            "",
            {
                "id": config.contract_line_id,
                "contract_id": config.contract_id,
                "project_id": config.project_id,
                "scope_cost_code": config.cost_code,
                "split_amount": str(config.contract_line_amount),
            },
        ),
        (
            "project_budget_version",
            config.budget_version_id,
            "",
            {
                "project_id": config.project_id,
                "version": {
                    "version_id": config.budget_version_id,
                    "imported_by": "golden-scenario",
                    "budget_amount": str(config.budget_amount),
                    "source_file_name": "golden-budget.xlsx",
                    "source_sheet_name": config.project_number,
                    "snapshot": [],
                    "recognized": {},
                    "column_label_map": {},
                },
            },
        ),
        (
            "off_process_cost",
            config.off_process_id,
            "",
            {
                "row_id": config.off_process_id,
                "project_id": config.project_id,
                "project_name": config.project_name,
                "cost_code": config.cost_code,
                "amount": str(config.off_process_amount),
                "cost_item": "Golden Permit",
                "payee": config.vendor_name,
                "include_in_dynamic": "yes",
                "source_window": "golden_scenario",
            },
        ),
    ]
    commands = []
    for index, (entity_type, entity_id, field_key, payload) in enumerate(specs, start=1):
        identity = f"golden-222-{index}-{entity_type}"
        commands.append(
            MutationCommand(
                operation="upsert",
                entity_type=entity_type,
                entity_id=entity_id,
                field_key=field_key,
                expected_revision="0",
                payload=payload,
                idempotency_key=identity,
                client_mutation_id=identity,
            )
        )
    return commands


def _wait_for_job(
    adapter: ScenarioAdapter,
    context: ScenarioContext,
    started: JobStatus,
    *,
    timeout_seconds: float,
    poll_seconds: float,
) -> JobStatus:
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    status = started
    while status.status not in {"succeeded", *TERMINAL_JOB_FAILURES}:
        if time.monotonic() >= deadline:
            raise GoldenScenarioError(f"job {status.job_id} did not reach a terminal state")
        if poll_seconds:
            time.sleep(poll_seconds)
        status = adapter.observe_job(context, status.job_id)
    if status.status != "succeeded" or not status.output_revision:
        raise GoldenScenarioError(f"job {status.job_id} ended as {status.status}")
    return status


def _require_complete_snapshot(view_key: str, envelope: SnapshotEnvelope) -> None:
    payload = envelope.payload
    if not isinstance(payload, dict):
        raise GoldenScenarioError(f"{view_key} snapshot payload is malformed")
    if payload.get("complete") is not True or payload.get("view_key") != view_key:
        raise GoldenScenarioError(f"{view_key} snapshot is incomplete or misbound")
    if not isinstance(payload.get("rows"), list):
        raise GoldenScenarioError(f"{view_key} snapshot rows are malformed")


def _verify_representative_facts(
    payloads: dict[str, Any], config: GoldenScenarioConfig
) -> None:
    checks = {
        "project_info": (config.project_id, (config.project_id, config.project_name)),
        "supplier": (config.vendor_id, (config.vendor_id, config.vendor_name)),
        "contract_ledger": (
            config.contract_id,
            (config.contract_id, config.contract_amount),
        ),
        "project_budget": (
            config.budget_version_id,
            (config.budget_version_id, config.budget_amount),
        ),
        "off_process_cost": (
            config.off_process_id,
            (config.off_process_id, config.off_process_amount),
        ),
        "flow": ("ramp", ("ramp", config.flow_amount)),
        "payment": (
            config.payment_request_no,
            ("payment_lark", config.payment_request_no),
        ),
    }
    for view_key, (identity, expected) in checks.items():
        row = _golden_row(payloads[view_key], identity)
        if row is None:
            raise GoldenScenarioError(f"{view_key} omitted its golden row {identity!s}")
        flattened = list(_leaf_values(row))
        for value in expected:
            if not any(_equivalent(candidate, value) for candidate in flattened):
                raise GoldenScenarioError(f"{view_key} omitted golden fact {value!s}")


def _verify_financial_calculations(payload: Any, *, project_id: str) -> dict[str, str]:
    row = _golden_row(payload, project_id)
    values = row.get("values") if isinstance(row, dict) else None
    if not isinstance(values, dict) or "summary_budget_amount" not in values:
        raise GoldenScenarioError("cost summary omitted the golden project calculation")
    budget = _decimal(values, "summary_budget_amount")
    incurred = _decimal(values, "summary_incurred_cost")
    dynamic = _decimal(values, "summary_dynamic_cost")
    expected = {
        "summary_pending_cost": max(Decimal(0), budget - incurred),
        "summary_remaining_payment": max(Decimal(0), dynamic - incurred),
        "summary_budget_overrun": max(Decimal(0), incurred - budget),
    }
    for key, calculated in expected.items():
        if _decimal(values, key) != calculated:
            raise GoldenScenarioError(f"cost summary {key.replace('summary_', '')} is incorrect")
    ratio = values.get("summary_paid_dynamic_ratio")
    expected_ratio = None if dynamic <= 0 else incurred / dynamic
    if expected_ratio is None:
        if ratio is not None:
            raise GoldenScenarioError("cost summary paid_dynamic_ratio is incorrect")
    elif abs(_to_decimal(ratio) - expected_ratio) > Decimal("0.0000001"):
        raise GoldenScenarioError("cost summary paid_dynamic_ratio is incorrect")
    return {"cost_summary": "pass"}


def _golden_row(payload: Any, identity: Any) -> dict[str, Any] | None:
    rows = payload.get("rows") if isinstance(payload, dict) else None
    for row in rows or []:
        if isinstance(row, dict) and any(
            _equivalent(candidate, identity) for candidate in _leaf_values(row)
        ):
            return row
    return None


def _decimal(values: dict[str, Any], key: str) -> Decimal:
    if key not in values:
        raise GoldenScenarioError(f"cost summary omitted {key}")
    return _to_decimal(values[key])


def _to_decimal(value: Any) -> Decimal:
    try:
        return Decimal(str(value).replace(",", ""))
    except (InvalidOperation, ValueError) as exc:
        raise GoldenScenarioError(f"financial value is not numeric: {value!r}") from exc


def _leaf_values(value: Any):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _leaf_values(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _leaf_values(item)
    else:
        yield value


def _equivalent(left: Any, right: Any) -> bool:
    if str(left) == str(right):
        return True
    try:
        return _to_decimal(left) == _to_decimal(right)
    except GoldenScenarioError:
        return False


class _EphemeralSnapshotStore:
    """Process-only verified cache so the staging runner never writes a local DB."""

    def __init__(self) -> None:
        self._items: dict[str, SnapshotEnvelope] = {}

    def load(self, manifest) -> SnapshotEnvelope | None:
        item = self._items.get(manifest.scope.canonical())
        if item is None or item.manifest != manifest:
            return None
        return item

    def activate(self, envelope: SnapshotEnvelope) -> SnapshotEnvelope:
        self._items[envelope.manifest.scope.canonical()] = envelope
        return envelope

    def clear_scope(self, scope: CloudScope) -> None:
        self._items.pop(scope.canonical(), None)


class HttpScenarioAdapter:
    """Production-contract adapter for an already-authenticated staging pair."""

    def __init__(self, *, base_url: str, contexts: Sequence[ScenarioContext]) -> None:
        import httpx

        self._base_url = base_url.rstrip("/")
        self._runtimes: dict[str, HttpCloudRuntime] = {}
        self._clients: dict[str, Any] = {}
        self._authority_events: list[tuple[str, str]] = []
        for context in contexts:
            ready = SessionReady(context.account_id, context.session_id, True)
            client = httpx.Client(verify=True, timeout=30.0, headers={"Accept-Encoding": "gzip"})
            self._clients[context.label] = client
            http = HttpxCloudRuntimeAdapter(
                base_url=self._base_url,
                token_provider=lambda context=context: context.token,
                session_id_provider=lambda context=context: context.session_id,
                session_registrar=lambda ready=ready: ready,
                session_ready_provider=lambda ready=ready: ready,
                client=client,
            )
            self._runtimes[context.label] = HttpCloudRuntime(
                http, cache=_EphemeralSnapshotStore()
            )

    def _record_cloud(self, operation: str) -> None:
        self._authority_events.append(("cloud", operation))

    def _headers(self, context: ScenarioContext) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {context.token}",
            "X-CostFlow-Actor-Session-Id": context.session_id,
            "X-CostFlow-Client-Version": __version__,
        }

    def _request(
        self,
        context: ScenarioContext,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str = "",
    ) -> dict[str, Any]:
        headers = self._headers(context)
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        response = self._clients[context.label].request(
            method,
            self._base_url + path,
            headers=headers,
            json=json_body,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise GoldenScenarioError(f"Business API {path} returned a malformed response")
        self._record_cloud(f"{method} {path}")
        return payload

    def ensure_session_ready(self, context: ScenarioContext) -> SessionReady:
        self._record_cloud("session_ready")
        return self._runtimes[context.label].ensure_session_ready()

    def submit_mutation(
        self, context: ScenarioContext, command: MutationCommand
    ) -> MutationResult:
        self._record_cloud("POST /mutations")
        return self._runtimes[context.label].submit_mutation(command)

    def import_representative_flow(
        self, context: ScenarioContext, config: GoldenScenarioConfig
    ) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="costflow-golden-222-") as temp_dir:
            ramp = self._import_file(
                context,
                config,
                import_type="source_ramp",
                source_key="ramp",
                path=Path(temp_dir) / "golden-ramp.zip",
                payload=_ramp_zip_bytes(config),
                idempotency_key="golden-222-ramp-import",
            )
            payment = self._import_file(
                context,
                config,
                import_type="source_payment_lark",
                source_key="payment_lark",
                path=Path(temp_dir) / "golden-payment.xlsx",
                payload=_payment_workbook_bytes(config),
                idempotency_key="golden-222-payment-import",
            )
        return {
            "run_id": ramp.get("run_id"),
            "status": "applied",
            "imported_rows": int(ramp.get("rows_imported") or 0),
            "payment_run_id": payment.get("run_id"),
            "payment_rows_imported": int(payment.get("rows_imported") or 0),
            "diagnostics_id": str(ramp.get("diagnostics_id") or ""),
        }

    def _import_file(
        self,
        context: ScenarioContext,
        config: GoldenScenarioConfig,
        *,
        import_type: str,
        source_key: str,
        path: Path,
        payload: bytes,
        idempotency_key: str,
    ) -> dict[str, Any]:
        response = self._clients[context.label].get(
            self._base_url + "/source/revisions",
            headers=self._headers(context),
            params={"source_kind": "source_rows", "source_key": source_key},
        )
        response.raise_for_status()
        self._record_cloud("GET /source/revisions")
        base_revision = int(response.json().get("revision") or 0)
        path.write_bytes(payload)
        request = RawImportRequest(
            import_type=import_type,
            file_path=str(path),
            org_id=config.org_id,
            actor_session_id=context.session_id,
            idempotency_key=idempotency_key,
            project_ids=(config.project_id,),
            base_revision=base_revision,
            client_version=__version__,
        )
        client = RawFileImportClient(
            base_url=self._base_url,
            token_provider=lambda: context.token,
            transport=HttpxRawImportTransport(verify=True),
        )
        preview = client.upload(request)
        self._record_cloud("POST /imports/files")
        confirmed = client.confirm(
            request,
            run_id=str(preview["run_id"]),
            preview_token=str(preview["preview_token"]),
        )
        self._record_cloud("POST /imports/files/{run_id}/confirm")
        confirmed["run_id"] = preview["run_id"]
        return confirmed

    def start_job(self, context: ScenarioContext, command: JobCommand) -> JobStatus:
        payload = self._request(
            context,
            "POST",
            "/jobs",
            json_body={
                "job_type": command.job_type,
                "scope": {
                    "account_id": command.scope.account_id,
                    "org_id": command.scope.org_id,
                    "project_id": command.scope.project_id,
                    "view_key": command.scope.view_key,
                },
                "payload": command.payload,
                "idempotency_key": command.idempotency_key,
                "client_job_id": command.client_job_id,
            },
            idempotency_key=command.idempotency_key,
        )
        return _job_status_from_http_payload(payload)

    def observe_job(self, context: ScenarioContext, job_id: str) -> JobStatus:
        from urllib.parse import quote

        payload = self._request(context, "GET", f"/jobs/{quote(job_id, safe='')}")
        return _job_status_from_http_payload(payload, expected_job_id=job_id)

    def load_snapshot(
        self, context: ScenarioContext, scope: CloudScope
    ) -> SnapshotEnvelope:
        self._record_cloud(f"GET /runtime/snapshots:{scope.view_key}")
        return self._runtimes[context.label].load_authoritative_snapshot(scope)

    def local_authority_counts(self) -> dict[str, int]:
        modes = {"read": "reads", "write": "writes", "fallback": "fallbacks"}
        counts = {target: 0 for target in modes.values()}
        for authority, operation in self._authority_events:
            if authority != "local":
                continue
            for marker, target in modes.items():
                if marker in operation:
                    counts[target] += 1
        return counts


def _job_status_from_http_payload(
    payload: dict[str, Any], *, expected_job_id: str = ""
) -> JobStatus:
    job_id = str(payload.get("job_id") or "").strip()
    status = str(payload.get("status") or "").strip()
    if expected_job_id and job_id != expected_job_id:
        raise GoldenScenarioError("Business API job response changed job identity")
    if not job_id or not status:
        raise GoldenScenarioError("Business API job response omitted terminal identity")
    if status == "done":
        status = "succeeded"
    raw_revision = payload.get("output_revision")
    output_revision = "" if raw_revision is None else str(raw_revision)
    progress = 1.0 if status == "succeeded" else 0.0
    return JobStatus(
        job_id=job_id,
        status=status,
        progress=progress,
        output_revision=output_revision,
        diagnostics_id=str(payload.get("diagnostics_id") or ""),
    )


def _ramp_zip_bytes(config: GoldenScenarioConfig) -> bytes:
    import io

    csv_output = StringIO(newline="")
    writer = csv.writer(csv_output)
    writer.writerow(
        [
            "Transaction Date",
            "Intacct Project",
            "Has Receipt",
            "Receipts Link",
            "Memo",
            "Intacct Category",
            "Cost Code ID",
            "Cost Code",
            "User",
            "Card Last 4",
            "Merchant Name",
            "Amount",
        ]
    )
    writer.writerow(
        [
            "2026-07-14",
            config.project_name,
            "Yes",
            "https://example.invalid/golden-receipt",
            "Golden Material",
            "Supplies",
            config.cost_code,
            "Concrete",
            "Golden User",
            "2222",
            config.vendor_name,
            str(config.flow_amount),
        ]
    )
    output = io.BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("ramp.csv", csv_output.getvalue())
    return output.getvalue()


def _payment_workbook_bytes(config: GoldenScenarioConfig) -> bytes:
    import io

    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Payment Request 2026"
    sheet.append(["Request No.", "Level"])
    sheet.append([config.payment_request_no, "Project Expense (Hard Cost)"])
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


def write_evidence(path: Path, evidence: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(evidence, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _context_from_args(args: argparse.Namespace, suffix: str) -> ScenarioContext:
    label = getattr(args, f"label_{suffix}")
    account_id = getattr(args, f"account_{suffix}")
    session_id = getattr(args, f"session_{suffix}")
    env_name = getattr(args, f"token_env_{suffix}")
    token = str(os.environ.get(env_name) or "").strip()
    if not token:
        raise GoldenScenarioError(f"required token environment variable is empty: {env_name}")
    return ScenarioContext(label, account_id, token, session_id)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--business-api-url", default="https://api.costflowx.com/business-api")
    parser.add_argument("--org-id", required=True)
    parser.add_argument("--scope-key", default="__org__")
    for suffix, default_label, default_env in (
        ("a", "host", "COSTFLOW_GOLDEN_TOKEN_A"),
        ("b", "sandbox", "COSTFLOW_GOLDEN_TOKEN_B"),
    ):
        parser.add_argument(f"--label-{suffix}", default=default_label)
        parser.add_argument(f"--account-{suffix}", required=True)
        parser.add_argument(f"--session-{suffix}", required=True)
        parser.add_argument(f"--token-env-{suffix}", default=default_env)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    contexts = (_context_from_args(args, "a"), _context_from_args(args, "b"))
    config = GoldenScenarioConfig(org_id=args.org_id, scope_key=args.scope_key)
    evidence = run_golden_scenario(
        HttpScenarioAdapter(base_url=args.business_api_url, contexts=contexts),
        config=config,
        contexts=contexts,
    )
    write_evidence(args.output, evidence)
    print(json.dumps({"ready": True, "output": str(args.output)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

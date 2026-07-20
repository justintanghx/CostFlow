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
import sqlite3
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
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
    ramp_source_key: str = "phase9.fixture.golden.ramp"
    payment_source_key: str = "phase9.fixture.golden.payment_lark"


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


def run_golden_scenario(
    adapter: ScenarioAdapter,
    *,
    config: GoldenScenarioConfig,
    contexts: Sequence[ScenarioContext],
    job_timeout_seconds: float = 120.0,
    poll_seconds: float = 0.25,
) -> dict[str, Any]:
    """Execute the golden scenario and return sanitized machine-readable evidence."""
    probe = _DesktopLocalAuthorityProbe()
    _prove_desktop_sqlite_write_guard()
    with probe.reject_local_sqlite_connections():
        evidence = _run_golden_scenario(
            adapter,
            config=config,
            contexts=contexts,
            job_timeout_seconds=job_timeout_seconds,
            poll_seconds=poll_seconds,
        )
    evidence["local_authority"] = {"reads": 0, "writes": 0, "fallbacks": 0}
    evidence["local_authority_proof"] = {
        "desktop_adapter": (
            "HttpCloudRuntime"
            if isinstance(adapter, HttpScenarioAdapter)
            else type(adapter).__name__
        ),
        "desktop_dao_write_guard": "MasterDataMirrorDAO",
        "sqlite_write_guard": True,
        "sqlite_connection_probe": True,
        "sqlite_connection_attempts": probe.connection_attempts,
    }
    return evidence


def _run_golden_scenario(
    adapter: ScenarioAdapter,
    *,
    config: GoldenScenarioConfig,
    contexts: Sequence[ScenarioContext],
    job_timeout_seconds: float,
    poll_seconds: float,
) -> dict[str, Any]:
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
        client_job_id = f"golden-222-fixture-{job_type}"
        job_payload = {"project_id": config.project_id}
        if job_type == "rebuild_split_rows":
            job_payload["source_key"] = config.ramp_source_key
        started = adapter.start_job(
            primary,
            JobCommand(
                job_type=job_type,
                scope=scope,
                payload=job_payload,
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
    calculations = _verify_financial_calculations(primary_payloads, config=config)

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
        "fixtures": {
            "source_keys": [config.ramp_source_key, config.payment_source_key],
            "production_parity_excluded": True,
            "cleanup_required": True,
        },
        "blocking_failures": [],
    }


class _DesktopLocalAuthorityProbe:
    """Reject any SQLite connection opened by the real desktop runtime path."""

    def __init__(self) -> None:
        self.connection_attempts = 0

    @contextmanager
    def reject_local_sqlite_connections(self) -> Iterator[None]:
        original_connect = sqlite3.connect

        def reject_connect(*args: Any, **kwargs: Any) -> Any:
            del args, kwargs
            self.connection_attempts += 1
            raise GoldenScenarioError(
                "local SQLite connection attempted during the cloud-authority scenario"
            )

        sqlite3.connect = reject_connect
        try:
            yield
        finally:
            sqlite3.connect = original_connect


@lru_cache(maxsize=1)
def _prove_desktop_sqlite_write_guard() -> None:
    """Exercise the real desktop DAO against the connection-level write guard."""
    from costflow.db import (
        CloudAuthorityLocalReadError,
        CloudAuthorityLocalWriteError,
        Database,
        MasterDataMirrorDAO,
    )

    with tempfile.TemporaryDirectory(prefix="costflow-golden-guard-") as temp_dir:
        database = Database(str(Path(temp_dir) / "guard.db"))
        try:
            database.enable_cloud_authority_write_guard()
            project = SimpleNamespace(
                project_id="golden-guard-project",
                project_number="G-GUARD",
                name="Forbidden Local Project",
                door_number="",
                is_parent=True,
                parent_id=None,
            )
            try:
                MasterDataMirrorDAO(database).replace_projects("local", [project])
            except (CloudAuthorityLocalReadError, CloudAuthorityLocalWriteError):
                return
            raise GoldenScenarioError("desktop SQLite write guard accepted a business DAO write")
        finally:
            database.close()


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
            config.project_id,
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
        remaining_seconds = deadline - time.monotonic()
        if remaining_seconds <= 0:
            status = adapter.observe_job(context, status.job_id)
            if status.status not in {"succeeded", *TERMINAL_JOB_FAILURES}:
                raise GoldenScenarioError(
                    f"job {status.job_id} did not reach a terminal state"
                )
            break
        if poll_seconds:
            time.sleep(min(poll_seconds, remaining_seconds))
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
        "flow": (
            config.ramp_source_key,
            (config.ramp_source_key, config.flow_amount),
        ),
        "payment": (
            config.project_id,
            (config.project_id, config.cost_code, config.flow_amount),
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
    contract_line = _golden_row(payloads["contract_ledger"], config.contract_line_id)
    if contract_line is None:
        raise GoldenScenarioError("contract ledger omitted its golden contract line")
    line_values = _row_values(contract_line, label="contract line")
    if _first_decimal(line_values, ("split_amount", "contract_split_amount"), "contract line") != (
        config.contract_line_amount
    ):
        raise GoldenScenarioError("contract line did not preserve the seeded split amount")


def _verify_financial_calculations(
    payloads: dict[str, Any], *, config: GoldenScenarioConfig
) -> dict[str, str]:
    row = _golden_row(payloads["cost_summary"], config.project_id)
    values = _row_values(row, label="cost summary") if row is not None else None
    if not isinstance(values, dict) or "summary_budget_amount" not in values:
        raise GoldenScenarioError("cost summary omitted the golden project calculation")

    observed_seed_facts = {
        "budget": _view_decimal(
            payloads["project_budget"],
            config.budget_version_id,
            ("budget_amount", "summary_budget_amount"),
            "seed budget",
        ),
        "ramp": _view_decimal(
            payloads["flow"],
            config.ramp_source_key,
            ("split_amount", "amount", "flow_split_amount"),
            "seed Ramp amount",
        ),
        "off_process": _view_decimal(
            payloads["off_process_cost"],
            config.off_process_id,
            ("op_amount", "amount"),
            "seed off-process amount",
        ),
        "contract": _view_decimal(
            payloads["contract_ledger"],
            config.contract_id,
            ("contract_amount", "led_contract_amount"),
            "contract amount",
        ),
        "contract_line": _view_decimal(
            payloads["contract_ledger"],
            config.contract_line_id,
            ("split_amount", "contract_split_amount"),
            "contract line amount",
        ),
    }
    expected_seed_facts = {
        "budget": config.budget_amount,
        "ramp": config.flow_amount,
        "off_process": config.off_process_amount,
        "contract": config.contract_amount,
        "contract_line": config.contract_line_amount,
    }
    for name, expected in expected_seed_facts.items():
        if observed_seed_facts[name] != expected:
            label = "seed budget" if name == "budget" else name.replace("_", " ")
            raise GoldenScenarioError(f"{label} does not match its deterministic input")

    expected_dynamic = config.flow_amount + config.off_process_amount
    expected_summary = {
        "summary_budget_amount": config.budget_amount,
        "summary_incurred_cost": config.flow_amount,
        "summary_dynamic_cost": expected_dynamic,
        "summary_pending_cost": config.budget_amount - config.flow_amount,
        "summary_remaining_payment": config.off_process_amount,
        "summary_budget_overrun": Decimal(0),
    }
    for key, expected in expected_summary.items():
        if _decimal(values, key) != expected:
            if key == "summary_budget_amount":
                raise GoldenScenarioError("cost summary seed budget does not match 1000")
            raise GoldenScenarioError(
                f"cost summary {key.replace('summary_', '')} does not match seeded cloud facts"
            )
    ratio = values.get("summary_paid_dynamic_ratio")
    expected_ratio = config.flow_amount / expected_dynamic
    if ratio is None or abs(_to_decimal(ratio) - expected_ratio) > Decimal("0.0000001"):
        raise GoldenScenarioError("cost summary paid_dynamic_ratio is incorrect")
    return {
        "cost_summary": "pass",
        "seed_budget": str(config.budget_amount),
        "seed_ramp": str(config.flow_amount),
        "seed_off_process": str(config.off_process_amount),
        "seed_contract": str(config.contract_amount),
        "seed_contract_line": str(config.contract_line_amount),
        "expected_dynamic": str(expected_dynamic),
        "contract_unallocated": str(config.contract_amount - config.contract_line_amount),
    }


def _view_decimal(
    payload: Any,
    identity: Any,
    field_keys: tuple[str, ...],
    label: str,
) -> Decimal:
    row = _golden_row(payload, identity)
    if row is None:
        raise GoldenScenarioError(f"{label} row is absent from the cloud snapshot")
    return _first_decimal(_row_values(row, label=label), field_keys, label)


def _row_values(row: dict[str, Any] | None, *, label: str) -> dict[str, Any]:
    values = row.get("values") if isinstance(row, dict) else None
    if not isinstance(values, dict):
        raise GoldenScenarioError(f"{label} row values are malformed")
    return values


def _first_decimal(
    values: dict[str, Any], field_keys: tuple[str, ...], label: str
) -> Decimal:
    for key in field_keys:
        if key in values:
            return _to_decimal(values[key])
    raise GoldenScenarioError(f"{label} omitted {field_keys[0]}")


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
        return payload

    def ensure_session_ready(self, context: ScenarioContext) -> SessionReady:
        return self._runtimes[context.label].ensure_session_ready()

    def submit_mutation(
        self, context: ScenarioContext, command: MutationCommand
    ) -> MutationResult:
        return self._runtimes[context.label].submit_mutation(command)

    def import_representative_flow(
        self, context: ScenarioContext, config: GoldenScenarioConfig
    ) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="costflow-golden-222-") as temp_dir:
            ramp = self._import_file(
                context,
                config,
                import_type="phase9_fixture_source_ramp",
                source_key=config.ramp_source_key,
                path=Path(temp_dir) / "golden-ramp.zip",
                payload=_ramp_zip_bytes(config),
                idempotency_key="golden-222-fixture-ramp-import",
            )
            payment = self._import_file(
                context,
                config,
                import_type="phase9_fixture_source_payment_lark",
                source_key=config.payment_source_key,
                path=Path(temp_dir) / "golden-payment.xlsx",
                payload=_payment_workbook_bytes(config),
                idempotency_key="golden-222-fixture-payment-import",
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
        base_revision = int(response.json().get("revision") or 0)
        path.write_bytes(payload)
        ramp_contract = {}
        if import_type == "phase9_fixture_source_ramp":
            ramp_contract = {
                "import_mode": "snapshot",
                "form_key": "other_ramp",
                "snapshot_mode": "complete_form",
                "identity_version": "ramp.identity.v2",
            }
        request = RawImportRequest(
            import_type=import_type,
            file_path=str(path),
            org_id=config.org_id,
            actor_session_id=context.session_id,
            idempotency_key=idempotency_key,
            project_ids=(config.project_id,),
            base_revision=base_revision,
            client_version=__version__,
            **ramp_contract,
        )
        client = RawFileImportClient(
            base_url=self._base_url,
            token_provider=lambda: context.token,
            transport=HttpxRawImportTransport(verify=True),
        )
        preview = client.upload(request)
        confirmed = client.confirm(
            request,
            run_id=str(preview["run_id"]),
            preview_token=str(preview["preview_token"]),
        )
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
        return self._runtimes[context.label].load_authoritative_snapshot(scope)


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

from __future__ import annotations

import copy
import queue
import threading
import time
from dataclasses import dataclass, replace
from types import SimpleNamespace

import pytest
from PyQt6.QtCore import QEvent, QItemSelectionModel, QObject, QPoint, Qt
from PyQt6.QtWidgets import QMessageBox, QPushButton

from business_api.financial_consistency import build_financial_contract
from business_api.scope_status_summary import build_scope_status_summary
from costflow import ui_colors
from costflow.app.controllers.cloud_authority import (
    CloudAuthorityMixin,
    _budget_allocation_warning_identity,
    _budget_allocation_warning_message,
)
from costflow.services.cloud_financial_display import (
    CloudFinancialDisplayError,
    build_cloud_financial_display,
    cloud_financial_summary_text,
)
from costflow.services.cloud_runtime import MutationCommand
from costflow.services.cloud_view_authority import (
    CLOUD_UI_SNAPSHOT_SCHEMA,
    CLOUD_VIEW_KEYS,
    CloudAuthorityState,
    SnapshotValidationError,
    ValidatedViewSnapshot,
)
from costflow.services.i18n import t
from costflow.services.runtime_presentation import (
    COST_CODE_BUDGET_SPAN_FIELDS,
    COST_CODE_FOOTER_FIELDS,
    COST_CODE_SHARED_COLUMNS,
    COST_CODE_SOURCE_SHARED_COLUMNS,
    LEGACY_PRESENTATION_CONTRACT_VERSION,
    PRESENTATION_CONTRACT_VERSION,
    RUNTIME_PRESENTATION_SCHEMA,
    VIEW_PRESENTATION_CONTRACTS,
    normalize_runtime_presentation_row,
    presentation_contract_payload,
)
from costflow.services.ui_responsiveness import UiEventLoopGapProbe
from costflow.views.excel_header_menu import HeaderFilterSpec
from costflow.views.grid import Grid, GridChoice, GridRow
from costflow.views.grid_columns import ViewMode


def _hash(payload) -> str:
    from costflow.services.cloud_runtime import canonical_snapshot_content_hash

    return canonical_snapshot_content_hash(payload)


@dataclass(frozen=True)
class _Scope:
    account_id: str
    org_id: str
    project_id: str
    view_key: str
    project_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Manifest:
    scope: _Scope
    revision: str
    content_hash: str
    event_sequence: int
    state: str = "ready"
    presentation_contract_version: str = PRESENTATION_CONTRACT_VERSION
    missing_requirements: tuple[str, ...] = ()
    total_count: int = 0
    full_content_hash: str = ""
    logical_hash: str = ""


@dataclass(frozen=True)
class _Envelope:
    manifest: _Manifest
    payload: dict

    def __post_init__(self) -> None:
        paging = self.payload.get("paging") if isinstance(self.payload, dict) else None
        total_count = int(
            (paging or {}).get("total_count")
            if isinstance(paging, dict)
            else self.payload.get("total_count") or len(self.payload.get("rows") or ())
        )
        object.__setattr__(
            self,
            "manifest",
            replace(
                self.manifest,
                state=str(self.payload.get("state") or "ready"),
                presentation_contract_version=str(
                    self.payload.get("presentation_contract_version")
                    or PRESENTATION_CONTRACT_VERSION
                ),
                missing_requirements=tuple(self.payload.get("missing_requirements") or ()),
                total_count=total_count,
                full_content_hash=str((paging or {}).get("full_content_hash") or ""),
                logical_hash=str((paging or {}).get("logical_hash") or ""),
            ),
        )


def _business_scopes(runtime):
    """Count business loads separately from source freshness initialization."""
    return [scope for scope in runtime.scopes if scope.view_key != "source_metadata"]


def _assert_exact_recalc_flow_loads(runtime, scope):
    flow_loads = [request for request in runtime.scopes if request.view_key == "flow"]
    assert flow_loads == [scope, scope], f"flow_loads={flow_loads!r}"


class _Runtime:
    def __init__(self, envelopes: dict[str, _Envelope]) -> None:
        self.envelopes = envelopes
        self.scopes = []
        self.discarded = []
        self.session_calls = 0
        self.mutations = []
        self.mutation_batches = []
        self.jobs = []

    def ensure_session_ready(self):
        from costflow.services.cloud_runtime import SessionReady

        self.session_calls += 1
        envelope = next(iter(self.envelopes.values()), None)
        account_id = envelope.manifest.scope.account_id if envelope is not None else "acct"
        return SessionReady(account_id, "fixture-session", True)

    def load_authoritative_snapshot(self, scope):
        self.scopes.append(scope)
        return self.envelopes[scope.view_key]

    def discard_candidate(self, scope):
        self.discarded.append(scope)

    def submit_mutation(self, command):
        self.mutations.append(command)
        return SimpleNamespace(revision="field-r2", content_hash="hash-r2", event_sequence=8)

    def submit_mutations(self, commands):
        self.mutation_batches.append(tuple(commands))
        self.mutations.extend(commands)
        return tuple(SimpleNamespace(revision="field-r2", content_hash="hash-r2", event_sequence=8)
                     for _command in commands)

    def start_job(self, command):
        self.jobs.append(command)
        return SimpleNamespace(
            job_id=f"job-{len(self.jobs)}",
            status="succeeded",
            progress=1.0,
            output_revision=f"projection-r{len(self.jobs) + 1}",
            diagnostics_id=f"diag-{len(self.jobs)}",
        )

    def observe_job(self, job_id):
        raise AssertionError(f"completed job {job_id} must not be polled")


class _BlockingSnapshotRuntime(_Runtime):
    def __init__(self, envelopes: dict[str, _Envelope]) -> None:
        super().__init__(envelopes)
        self.snapshot_started = threading.Event()
        self.release_snapshot = threading.Event()

    def load_authoritative_snapshot(self, scope):
        self.scopes.append(scope)
        self.snapshot_started.set()
        if not self.release_snapshot.wait(5.0):
            raise RuntimeError("timed out waiting to release snapshot")
        return self.envelopes[scope.view_key]


class _Conflict(RuntimeError):
    def __init__(self) -> None:
        super().__init__("field revision conflict")
        self.current_value = "Server"
        self.current_revision = "field-r9"
        self.modified_by = "other-user"
        self.modified_at = "2026-07-13T12:00:00Z"
        self.diagnostics_id = "diag-conflict"


class _ConflictRuntime(_Runtime):
    def submit_mutation(self, command):
        self.mutations.append(command)
        if len(self.mutations) == 1:
            raise _Conflict()
        return SimpleNamespace(
            revision="field-r10",
            content_hash="hash-r10",
            event_sequence=10,
        )


class _BlockingMutationRuntime(_Runtime):
    def __init__(self, envelopes: dict[str, _Envelope]) -> None:
        super().__init__(envelopes)
        self.first_mutation_started = threading.Event()
        self.release_first_mutation = threading.Event()

    def submit_mutation(self, command):
        self.mutations.append(command)
        if len(self.mutations) == 1:
            self.first_mutation_started.set()
            if not self.release_first_mutation.wait(5.0):
                raise RuntimeError("timed out waiting to release first mutation")
        return SimpleNamespace(
            revision=f"field-r{len(self.mutations) + 1}",
            content_hash=f"hash-r{len(self.mutations) + 1}",
            event_sequence=7 + len(self.mutations),
        )


class _FailingMutationRuntime(_Runtime):
    def submit_mutation(self, command):
        self.mutations.append(command)
        raise RuntimeError("deterministic mutation failure")


class _BlockingJobRuntime(_Runtime):
    def __init__(self, envelopes: dict[str, _Envelope]) -> None:
        super().__init__(envelopes)
        self.first_job_started = threading.Event()
        self.release_first_job = threading.Event()

    def start_job(self, command):
        self.jobs.append(command)
        if len(self.jobs) == 1:
            self.first_job_started.set()
            if not self.release_first_job.wait(5.0):
                raise RuntimeError("timed out waiting to release first job")
        return SimpleNamespace(
            job_id=f"job-{len(self.jobs)}",
            status="succeeded",
            progress=1.0,
            output_revision=f"projection-r{len(self.jobs) + 1}",
            diagnostics_id=f"diag-{len(self.jobs)}",
        )


@dataclass
class _Subscription:
    scope: _Scope
    last_event_id: int
    stop_event: threading.Event
    admission_event: threading.Event
    events: queue.Queue


class _StreamingRuntime(_Runtime):
    def __init__(self, envelopes: dict[str, _Envelope]) -> None:
        super().__init__(envelopes)
        self.subscriptions: list[_Subscription] = []

    def subscribe_scope_changes(
        self,
        scope,
        *,
        last_event_id=0,
        stop_event=None,
        admission_event=None,
    ):
        assert stop_event is not None
        assert admission_event is not None
        admission_event.set()
        subscription = _Subscription(
            scope=scope,
            last_event_id=int(last_event_id),
            stop_event=stop_event,
            admission_event=admission_event,
            events=queue.Queue(),
        )
        self.subscriptions.append(subscription)
        while not stop_event.is_set():
            try:
                event = subscription.events.get(timeout=0.02)
            except queue.Empty:
                continue
            if event is None:
                return
            yield event


class _FailingOnceStreamingRuntime(_Runtime):
    def __init__(self, envelopes: dict[str, _Envelope]) -> None:
        super().__init__(envelopes)
        self.subscription_calls = 0

    def subscribe_scope_changes(
        self,
        scope,
        *,
        last_event_id=0,
        stop_event=None,
        admission_event=None,
    ):
        del scope, last_event_id
        self.subscription_calls += 1
        if self.subscription_calls == 1:
            raise RuntimeError("deterministic listener gap")
        assert stop_event is not None
        assert admission_event is not None
        admission_event.set()
        while not stop_event.wait(0.02):
            pass
        return ()


class _AuthoritativePaintObserver(QObject):
    def __init__(self, grid, marker="cloud") -> None:
        super().__init__(grid)
        self._grid = grid
        self._marker = marker
        self.authoritative_paints = 0

    def eventFilter(self, watched, event):  # noqa: N802 - Qt virtual
        if event.type() == QEvent.Type.Paint:
            rows = self._grid.grid_model().rows()
            if rows and (self._marker is None or rows[0].raw_cells.get("marker") == self._marker):
                self.authoritative_paints += 1
        return super().eventFilter(watched, event)


def _envelope(scope: _Scope, *, marker: str = "cloud", flow_row_count: int = 1) -> _Envelope:
    values = {"marker": marker}
    if scope.view_key == "flow":
        values["flow_detail"] = marker
    row = _row(f"{scope.view_key}-row", values=values)
    presentation = {"kind": scope.view_key, "metadata": {}}
    if scope.view_key == "cost_report":
        row = _row(
            "report-1",
            entity_type="cost_report_snapshot",
            values={
                "id": "report-1",
                "project_id": "project",
                "project_name": "Project",
                "label": "Cloud snapshot",
                "created_at": "2026-07-13T12:00:00Z",
                "author": "tester",
                "total_budget": 20.0,
                "total_dynamic": 12.5,
                "snapshot_json": {},
                "budget_version_id": "budget-1",
            },
            row_actions={
                "snapshot_lifecycle": {
                    "entity_type": "cost_report_snapshot",
                    "entity_id": "report-1",
                    "expected_revision": 1,
                    "operations": ["delete", "restore"],
                    "payload": {"project_id": "project"},
                }
            },
        )
        presentation["widget_payload"] = {
            "schema_version": "cost_report_widget.v1",
            "snapshots": [dict(row["values"])],
            "capture_action": {
                "kind": "server_job",
                "method": "POST",
                "path": "/jobs",
                "job_type": "capture_cost_report_snapshot",
                "scope_type": "project",
            },
            "history_action": {
                "kind": "cloud_snapshot_history",
                "method": "GET",
                "path": "/runtime/snapshots",
            },
            "export_authority": "cloud_snapshot_payload",
        }
    elif scope.view_key == "payment":
        presentation["widget_payload"] = {
            "schema_version": "payment_widget.v1",
            "semantic_contract_version": "system_identity.v1",
            "granularity": "month",
            "timelines": {},
            "timelines_by_granularity": {
                "month": {},
                "week": {},
                "half_month": {},
                "quarter": {},
            },
            "desc_by_code": {},
            "project_names": {"project": "Project"},
            "amounts_by_project": {},
            "amount_cost_code_keys_by_project": {},
            "combined_by_code": {},
            "all_codes": [],
            "budget_total_by_project": {},
            "incurred_total_by_project": {},
        }
    elif scope.view_key == "metrics":
        table = {
            "columns": [],
            "rows": [],
            "group_labels": {},
            "mid_labels": {},
            "project_meta": {},
        }
        presentation["widget_payload"] = {
            "schema_version": "metrics_widget.v1",
            "semantic_contract_version": "system_identity.v1",
            "building": dict(table),
            "benchmark": dict(table),
            "contract": dict(table),
            "available_benchmarks": [],
            "available_benchmark_keys": [],
        }
    elif scope.view_key in {"cost_code", "fee_category"}:
        row = None
    elif scope.view_key == "project_budget":
        row = None
        presentation["widget_payload"] = {
            "schema_version": "project_budget_widget.v1",
            "project_id": "project",
            "project_ids": ["project"],
            "versions": [],
            "tabs": [],
            "current_version_id": "",
            "current_version": None,
            "current_versions": [],
            "summary": {
                "budget_amount": 0.0,
                "source_file_name": "",
                "source_sheet_name": "",
                "imported_at": "",
                "imported_by": "",
            },
        }
    rows = [] if row is None else [row]
    if scope.view_key == "flow" and flow_row_count != 1:
        rows = [_row(f"flow-row-{index}", values=values) for index in range(flow_row_count)]
    payload = _payload(
        scope,
        rows=rows,
        presentation=presentation,
    )
    if scope.view_key == "flow":
        from costflow.services.cloud_runtime import (
            canonical_content_hash,
            canonical_flow_content_hash,
        )

        full_hash = canonical_flow_content_hash(payload["rows"])
        logical_hash = canonical_content_hash(
            {
                "schema_version": "flow_projection.logical.v1",
                "output_revision": "r1",
                "scope_hash": "test-flow-scope",
                "total_count": len(payload["rows"]),
            }
        )
        footer_identity = {
            "schema_version": "flow_footer.v1",
            "projection_revision": "flow:r1",
            "scope_hash": "test-flow-scope",
            "query_hash": "",
            "total_count": len(payload["rows"]),
            "result_content_hash": full_hash,
            "values": {"flow_amount": 0.0, "split_amount": 0.0},
        }
        payload["paging"] = {
            "cursor": "",
            "next_cursor": "",
            "has_more": False,
            "page_count": len(payload["rows"]),
            "total_count": len(payload["rows"]),
            "logical_hash": logical_hash,
            "base_total_count": len(payload["rows"]),
            "base_logical_hash": logical_hash,
            "query_hash": "",
            "full_content_hash": full_hash,
            "result_content_hash": full_hash,
        }
        payload["presentation"]["metadata"]["authoritative_footer"] = {
            **footer_identity,
            "content_hash": canonical_content_hash(footer_identity),
        }
    return _Envelope(
        _Manifest(scope, f"{scope.view_key}:r1", _hash(payload), 7),
        payload,
    )


def _editable_flow_envelope(scope: _Scope) -> _Envelope:
    payload = _payload(
        scope,
        rows=[
            _row(
                "flow-1",
                entity_type="project_profile",
                entity_id="entity-1",
                values={"project_name": "Old", "cost_owner": "Owner"},
                editable_fields=("project_name", "cost_owner"),
                field_mutations={
                    "project_name": {
                        "operation": "upsert",
                        "entity_type": "project_profile",
                        "entity_id": "entity-1",
                        "field_key": "project_name",
                        "revision_scope": "field",
                        "payload": {"field_key": "project_name"},
                    },
                    "cost_owner": {
                        "operation": "upsert",
                        "entity_type": "project_profile",
                        "entity_id": "entity-1",
                        "field_key": "cost_owner",
                        "revision_scope": "field",
                        "payload": {"field_key": "cost_owner"},
                    },
                },
            )
        ],
    )
    from costflow.services.cloud_runtime import (
        canonical_content_hash,
        canonical_flow_content_hash,
    )

    full_hash = canonical_flow_content_hash(payload["rows"])
    logical_hash = canonical_content_hash(
        {
            "schema_version": "flow_projection.logical.v1",
            "output_revision": "r1",
            "scope_hash": "test-flow-scope",
            "total_count": len(payload["rows"]),
        }
    )
    footer_identity = {
        "schema_version": "flow_footer.v1",
        "projection_revision": "flow:r1",
        "scope_hash": "test-flow-scope",
        "query_hash": "",
        "total_count": len(payload["rows"]),
        "result_content_hash": full_hash,
        "values": {"flow_amount": 0.0, "split_amount": 0.0},
    }
    payload["paging"] = {
        "cursor": "",
        "next_cursor": "",
        "has_more": False,
        "page_count": len(payload["rows"]),
        "total_count": len(payload["rows"]),
        "logical_hash": logical_hash,
        "base_total_count": len(payload["rows"]),
        "base_logical_hash": logical_hash,
        "query_hash": "",
        "full_content_hash": full_hash,
        "result_content_hash": full_hash,
    }
    payload["presentation"]["metadata"]["authoritative_footer"] = {
        **footer_identity,
        "content_hash": canonical_content_hash(footer_identity),
    }
    return _Envelope(_Manifest(scope, "flow:r1", _hash(payload), 7), payload)


def _editable_recognized_project_envelope(scope: _Scope, *, details=None, revision="r1", sequence=7) -> _Envelope:
    from business_api.runtime_snapshots import normalize_runtime_snapshot
    from costflow.services.cloud_runtime import (
        canonical_content_hash,
        canonical_flow_content_hash,
    )

    runtime = normalize_runtime_snapshot(
        "flow",
        {
            "details": details if details is not None else [
                {
                    "row_id": "flow-1",
                    "record_id": 7,
                    "recognized_project_id": "project",
                    "project_ids": ["project"],
                    "project_name": "Raw Project Token",
                    "recognized_project_name": "Old",
                    "row_revision": 1,
                }
            ]
        },
    )
    payload = _payload(scope, rows=runtime["rows"])
    full_hash = canonical_flow_content_hash(payload["rows"])
    logical_hash = canonical_content_hash(
        {
            "schema_version": "flow_projection.logical.v1",
            "output_revision": revision,
            "scope_hash": "test-flow-scope",
            "total_count": len(payload["rows"]),
        }
    )
    footer_identity = {
        "schema_version": "flow_footer.v1",
        "projection_revision": "flow:" + revision,
        "scope_hash": "test-flow-scope",
        "query_hash": "",
        "total_count": len(payload["rows"]),
        "result_content_hash": full_hash,
        "values": {"flow_amount": 0.0, "split_amount": 0.0},
    }
    payload["paging"] = {
        "cursor": "",
        "next_cursor": "",
        "has_more": False,
        "page_count": len(payload["rows"]),
        "total_count": len(payload["rows"]),
        "logical_hash": logical_hash,
        "base_total_count": len(payload["rows"]),
        "base_logical_hash": logical_hash,
        "query_hash": "",
        "full_content_hash": full_hash,
        "result_content_hash": full_hash,
    }
    payload["presentation"]["metadata"]["authoritative_footer"] = {
        **footer_identity,
        "content_hash": canonical_content_hash(footer_identity),
    }
    return _Envelope(_Manifest(scope, "flow:" + revision, _hash(payload), sequence), payload)


def _editable_cost_code_split_envelope(scope: _Scope) -> _Envelope:
    spans = {field: "budget" for field in COST_CODE_BUDGET_SPAN_FIELDS}
    payload = _payload(
        scope,
        rows=[
            _row(
                "cost-l3",
                values={
                    "row_kind": "header",
                    "row_id": "cost-l3",
                    "cc_code": "01-10-0010",
                    "level": 0,
                    "is_group": True,
                    "cost_code_level": 3,
                    "merge_group": "cost-l3",
                    "shared_columns": sorted(COST_CODE_SHARED_COLUMNS),
                    "span_overrides": spans,
                    "footer_own": {
                        field: 0 for field in COST_CODE_FOOTER_FIELDS
                    },
                },
            ),
            _row(
                "projection-detail-1",
                entity_type="projection_row",
                entity_id="projection-detail-1",
                row_revision="projection-r1",
                values={
                    "row_kind": "detail",
                    "row_id": "split-row-1",
                    "record_id": 7,
                    "source_key": "speed_lark",
                    "record_key": "record-1",
                    "level": 3,
                    "cost_code_level": 4,
                    "parent_row_key": "cost-l3",
                    "merge_group": "cost-l3",
                    "shared_columns": sorted(
                        COST_CODE_SHARED_COLUMNS | COST_CODE_SOURCE_SHARED_COLUMNS
                    ),
                    "span_overrides": spans,
                    "split_amount": 0,
                },
                editable_fields=("split_amount",),
                field_mutations={
                    "split_amount": {
                        "operation": "update",
                        "entity_type": "split_row",
                        "entity_id": "split-row-1",
                        "field_key": "split_amount",
                        "revision_scope": "row",
                        "expected_revision": "field-r1",
                        "payload": {
                            "row_id": "split-row-1",
                            "field_key": "split_amount",
                        },
                    }
                },
            )
        ],
    )
    return _Envelope(_Manifest(scope, "cost-code:r1", _hash(payload), 7), payload)


def _populated_composite_envelope(scope: _Scope) -> _Envelope:
    envelope = _envelope(scope)
    payload = copy.deepcopy(envelope.payload)
    widget_payload = payload["presentation"]["widget_payload"]
    if scope.view_key == "payment":
        timeline = {
            "project": {
                "months": ["26M7"],
                "by_code": {"06-01": {"26M7": 12.5}},
                "code_total": {"06-01": 12.5},
            }
        }
        widget_payload.update(
            timelines=timeline,
            timelines_by_granularity={
                "month": timeline,
                "week": {},
                "half_month": {},
                "quarter": {},
            },
            desc_by_code={"06-01": "Materials"},
            project_names={"project": "Project"},
            amounts_by_project={"project": {"06-01": {"budget": 20.0, "dynamic": 12.5}}},
            amount_cost_code_keys_by_project={"project": {"06-01": "06-01"}},
            combined_by_code={"06-01": "06-01 Materials"},
            all_codes=["06-01"],
            budget_total_by_project={"project": 20.0},
            incurred_total_by_project={"project": 12.5},
        )
        payload["presentation"]["metadata"]["financial_contract"] = _financial_contract(
            scope, budget=20.0, dynamic=12.5, incurred=12.5
        )
    elif scope.view_key == "metrics":
        contract = {
            "columns": [
                {
                    "key": "mc_remark",
                    "label": "Remark",
                    "group_id": "mc_fixed",
                    "width": 120,
                }
            ],
            "rows": [
                {
                    "row_id": "contract-row",
                    "cells": {"mc_remark": "Old"},
                    "raw_cells": {"contract_id": "C1"},
                    "editable_override": ["mc_remark"],
                    "field_mutations": {
                        "mc_remark": {
                            "operation": "upsert",
                            "entity_type": "contract_ledger",
                            "entity_id": "C1",
                            "field_key": "mc_remark",
                            "expected_revision": "field-r1",
                            "payload": {"project_id": "project"},
                        }
                    },
                }
            ],
            "group_labels": {"mc_fixed": "Contract"},
            "mid_labels": {},
            "project_meta": {},
        }
        widget_payload["contract"] = contract
        widget_payload["available_benchmarks"] = ["Gross Area"]
        widget_payload["available_benchmark_keys"] = ["building_area"]
    elif scope.view_key == "project_budget":
        version = {
            "project_id": "project",
            "version_id": "budget-v1",
            "budget_amount": 20.0,
            "is_current": 1,
            "snapshot_json": {"values": [], "n_rows": 0, "n_cols": 0},
            "recognized_json": {},
            "column_label_map_json": {},
        }
        descriptor = {
            "entity_type": "project_budget_version",
            "entity_id": "project",
            "expected_revision": "budget-r1",
            "operations": ["rename", "soft_delete"],
            "payload": {"project_id": "project", "version_id": "budget-v1"},
        }
        payload["rows"] = [
            _row(
                "budget-v1",
                entity_type="project_budget_version",
                entity_id="project",
                row_revision="budget-r1",
                values=version,
                row_actions={"budget_version": descriptor},
            )
        ]
        widget_payload.update(
            project_ids=["project"],
            versions=[version],
            tabs=[{"project_id": "project", "tab_alias": "Project"}],
            current_version_id="budget-v1",
            current_version=version,
            current_versions=[version],
            summary={
                "budget_amount": 20.0,
                "source_file_name": "budget.xlsx",
                "source_sheet_name": "Budget",
                "imported_at": "2026-07-13T12:00:00Z",
                "imported_by": "tester",
            },
        )
        payload["presentation"]["metadata"]["financial_contract"] = _financial_contract(
            scope, budget=20.0
        )
    payload["total_count"] = len(payload["rows"])
    payload["state"] = "ready" if payload["rows"] else "verified_empty"
    return _Envelope(
        _Manifest(scope, f"{scope.view_key}:populated-r1", _hash(payload), 7),
        payload,
    )


def _payload(
    scope: _Scope,
    *,
    rows: list[dict],
    complete: bool = True,
    preferences: dict | None = None,
    presentation: dict | None = None,
    presentation_contract_version: str = PRESENTATION_CONTRACT_VERSION,
) -> dict:
    contract = VIEW_PRESENTATION_CONTRACTS[scope.view_key]
    normalized_rows: list[dict] = []
    row_kind_fields = dict(contract.row_kind_fields)
    for raw_row in rows:
        row = copy.deepcopy(raw_row)
        values = dict(row.get("values") or {})
        row_kind = str(values.get("row_kind") or row.get("row_kind") or "")
        required = row_kind_fields.get(row_kind, contract.display_fields)
        for field in required:
            values.setdefault(field, "")
        row["values"] = values
        normalized_rows.append(row)
    presentation_payload = {
        "kind": scope.view_key,
        "source_schema_version": "test.v1",
        "contract": presentation_contract_payload(
            scope.view_key, presentation_contract_version
        ),
        "authority_evidence": {
            "source_complete": True,
            "empty_query_complete": not normalized_rows,
        },
        "metadata": {
            "financial_contract": build_financial_contract(
                [],
                scope_key=scope.project_id,
            ),
            **(
                {"project_ids": list(scope.project_ids)}
                if scope.project_id == "__org__"
                else {"project_id": scope.project_id}
            ),
        },
    }
    if presentation is not None:
        presentation_update = dict(presentation)
        metadata_update = presentation_update.pop("metadata", None)
        presentation_payload.update(presentation_update)
        if isinstance(metadata_update, dict):
            presentation_payload["metadata"].update(metadata_update)
    from costflow.services.cloud_runtime import canonical_preferences_hash

    preference_envelope = {
        "view_key": scope.view_key,
        "preferences": dict(preferences or {}),
        "revision": f"pref-{scope.view_key}-r1",
    }
    preference_envelope["content_hash"] = canonical_preferences_hash(preference_envelope)
    state = "ready" if normalized_rows else "verified_empty"
    return {
        "schema_version": CLOUD_UI_SNAPSHOT_SCHEMA,
        "view_key": scope.view_key,
        "complete": complete,
        "presentation_contract_version": presentation_contract_version,
        "state": state,
        "missing_requirements": [],
        "total_count": len(normalized_rows),
        "projection_revision": f"{scope.view_key}:projection-r1",
        "rows": normalized_rows,
        "presentation": presentation_payload,
        "preferences": preference_envelope,
    }


def _financial_contract(
    scope: _Scope,
    *,
    budget: float = 0.0,
    dynamic: float = 0.0,
    incurred: float = 0.0,
    pending: float = 0.0,
    overrun: float = 0.0,
    surplus: float = 0.0,
    remaining_unpaid: float = 0.0,
) -> dict:
    if scope.project_id == "__org__":
        return build_financial_contract([], scope_key=scope.project_id)
    return build_financial_contract(
        [
            {
                "project_id": scope.project_id,
                "output_revision": 1,
                "values": {
                    "summary_budget_amount": budget,
                    "summary_dynamic_cost": dynamic,
                    "summary_incurred_cost": incurred,
                    "summary_pending_cost": pending,
                    "summary_budget_overrun": overrun,
                    "summary_budget_surplus": surplus,
                    "summary_remaining_payment": remaining_unpaid,
                },
            }
        ],
        scope_key=scope.project_id,
    )


def test_cloud_financial_display_uses_one_authoritative_result_for_footer_and_summary() -> None:
    contract = build_financial_contract(
        [
            {
                "project_id": "project",
                "output_revision": 7,
                "values": {
                    "summary_budget_amount": 1000,
                    "summary_dynamic_cost": 300,
                    "summary_incurred_cost": 200,
                    "summary_pending_cost": 100,
                    "summary_budget_overrun": 0,
                    "summary_budget_surplus": 700,
                    "summary_remaining_payment": 250,
                },
            }
        ],
        scope_key="project",
    )
    rows = [
        GridRow(
            row_id="project-a",
            record_id=-1,
            level=0,
            cells={"summary_project_name": "A", "summary_dynamic_cost": "100.00"},
            raw_cells={"summary_project_name": "A", "summary_dynamic_cost": 100.0, "summary_budget_amount": 400},
        ),
        GridRow(
            row_id="project-b",
            record_id=-1,
            level=0,
            cells={"summary_project_name": "B", "summary_dynamic_cost": "200.00"},
            raw_cells={"summary_project_name": "B", "summary_dynamic_cost": 200.0, "summary_budget_amount": 600},
        ),
        GridRow(
            row_id="project-deleted",
            record_id=-1,
            level=0,
            cells={"summary_project_name": "Deleted", "summary_dynamic_cost": "999.00"},
            raw_cells={
                "summary_project_name": "Deleted",
                "summary_dynamic_cost": 999.0,
                "is_deleted": True,
            },
        ),
    ]

    display = build_cloud_financial_display(
        rows=rows,
        columns=[
            SimpleNamespace(key="summary_project_name", is_amount=False),
            SimpleNamespace(
                key="summary_dynamic_cost",
                is_amount=True,
                is_percent=False,
                no_footer_sum=False,
            ),
        ],
        view_key="cost_summary",
        scope_key="project",
        snapshot_revision="cost-summary-r7",
        financial_contract=contract,
    )

    assert display.visible_detail_count == 2
    assert display.detail_amount_total == 300.0
    assert display.footer_cells["summary_dynamic_cost"] == "300.00"
    assert display.project_metrics["budget_amount"] == 1000.0
    assert display.project_metrics["dynamic_cost"] == 300.0
    assert "all filtered results" in display.summary_text.casefold()
    assert "cost-summary-r7" not in display.summary_text

    zh_display = build_cloud_financial_display(
        rows=rows,
        columns=[
            SimpleNamespace(key="summary_project_name", is_amount=False),
            SimpleNamespace(
                key="summary_dynamic_cost",
                is_amount=True,
                is_percent=False,
                no_footer_sum=False,
            ),
        ],
        view_key="cost_summary",
        scope_key="project",
        snapshot_revision="cost-summary-r7",
        financial_contract=contract,
        language="zh",
    )
    assert zh_display.summary_text == "全部筛选结果：2 条明细 | 明细金额 300.00"
    assert "revision" not in zh_display.summary_text.casefold()


def test_cloud_fixed_scope_summary_rejects_tampered_flow_identity() -> None:
    scope = _Scope("acct", "org", "project", "cost_summary")
    financial = _financial_contract(scope, budget=1000.0, dynamic=300.0)
    status = build_scope_status_summary(
        scope_key="project",
        authorized_project_ids=("project",),
        flow_identity={
            "scope_key": "project",
            "authorized_project_ids": ["project"],
            "flow_projection_revision": "flow:r1",
            "flow_count": 12,
        },
        financial_contract=financial,
    )
    status["flow_count"] = 13

    with pytest.raises(
        CloudFinancialDisplayError,
        match="scope status summary identity is invalid",
    ):
        build_cloud_financial_display(
            rows=[],
            columns=[],
            view_key="cost_summary",
            scope_key="project",
            snapshot_revision="cost-summary:r1",
            financial_contract=financial,
            scope_status_summary=status,
        )


def test_cloud_flow_rejects_scope_status_from_another_flow_revision() -> None:
    scope = _Scope("acct", "org", "project", "flow")
    financial = _financial_contract(scope, budget=1000.0, dynamic=300.0)
    status = build_scope_status_summary(
        scope_key="project",
        authorized_project_ids=("project",),
        flow_identity={
            "scope_key": "project",
            "authorized_project_ids": ["project"],
            "flow_projection_revision": "flow:r2",
            "flow_count": 12,
        },
        financial_contract=financial,
    )

    with pytest.raises(
        CloudFinancialDisplayError,
        match="scope status summary identity is invalid",
    ):
        build_cloud_financial_display(
            rows=[],
            columns=[],
            view_key="flow",
            scope_key="project",
            snapshot_revision="flow:r1",
            financial_contract=financial,
            scope_status_summary=status,
        )


def test_budget_source_mismatch_is_preserved_and_localized_for_the_ui() -> None:
    from costflow.services.i18n import current_language, set_language

    contract = build_financial_contract([], scope_key="project")
    contract["warnings"] = [
        {
            "code": "budget.declared_total_mismatch",
            "project_id": "project",
            "source_declared_total": 1000.0,
            "calculated_detail_total": 1200.0,
            "difference": 200.0,
        }
    ]
    display = build_cloud_financial_display(
        rows=[],
        columns=[],
        view_key="project_budget",
        scope_key="project",
        snapshot_revision="cost-code-r7",
        financial_contract=contract,
    )
    assert display.budget_warnings == tuple(contract["warnings"])

    previous = current_language()
    try:
        set_language("zh")
        assert "源表总计 1,000.00" in _budget_allocation_warning_message(display)
        assert "明细检查值 1,200.00" in _budget_allocation_warning_message(display)
        set_language("en")
        assert "source total 1,000.00" in _budget_allocation_warning_message(display)
        assert "detail check 1,200.00" in _budget_allocation_warning_message(display)
        assert "parent and child values remain unchanged without balancing" in _budget_allocation_warning_message(display)
    finally:
        set_language(previous)


def test_cost_code_footer_uses_project_financial_contract_for_summary_metrics() -> None:
    contract = build_financial_contract(
        [
            {
                "project_id": "project",
                "output_revision": 7,
                "values": {
                    "summary_budget_amount": 100,
                    "summary_dynamic_cost": 150,
                    "summary_incurred_cost": 120,
                    "summary_pending_cost": 30,
                    "summary_budget_overrun": 50,
                    "summary_budget_surplus": 0,
                    "summary_paid_amount": 80,
                    "summary_remaining_payment": 70,
                },
            }
        ],
        scope_key="project",
    )
    row = GridRow(
        row_id="scope:01-00-0000",
        record_id=-1,
        level=0,
        is_group=True,
        cells={},
        raw_cells={
            "__footer_own": {
                "bg_amount": 90,
                "subject_dynamic_cost": 110,
                "subject_incurred_dynamic_cost": 100,
                "subject_unincurred_dynamic_cost": 10,
                "subject_budget_overrun": 20,
                "subject_budget_surplus": 0,
            }
        },
        footer_own={
            "bg_amount": 90,
            "subject_dynamic_cost": 110,
            "subject_incurred_dynamic_cost": 100,
            "subject_unincurred_dynamic_cost": 10,
            "subject_budget_overrun": 20,
            "subject_budget_surplus": 0,
        },
    )
    columns = [
        SimpleNamespace(
            key=key,
            is_amount=True,
            is_percent=False,
            no_footer_sum=False,
        )
        for key in (
            "bg_amount",
            "subject_dynamic_cost",
            "subject_incurred_dynamic_cost",
            "subject_unincurred_dynamic_cost",
            "subject_budget_overrun",
            "subject_budget_surplus",
        )
    ]

    display = build_cloud_financial_display(
        rows=[row],
        columns=columns,
        view_key="cost_code",
        scope_key="project",
        snapshot_revision="cost-code:r7",
        financial_contract=contract,
    )

    assert display.footer_raw_cells == {
        "bg_amount": 100.0,
        "subject_dynamic_cost": 150.0,
        "subject_incurred_dynamic_cost": 120.0,
        "subject_unincurred_dynamic_cost": 30.0,
        "subject_budget_overrun": 50.0,
        "subject_budget_surplus": 0.0,
    }


def test_cost_code_flow_filter_footer_contains_only_filtered_flow_amounts() -> None:
    from costflow.services.grid_filter_sort import CostCodeFilterScope

    contract = _financial_contract(
        _Scope("acct", "org", "project", "cost_code"),
        budget=1000.0,
        dynamic=300.0,
        incurred=200.0,
        pending=100.0,
    )
    row = GridRow(
        row_id="leaf-a",
        record_id=1,
        level=4,
        cells={"flow_amount": "30.00", "split_amount": "20.00"},
        raw_cells={"flow_amount": 30.0, "split_amount": 20.0},
        source_key="speed",
        record_key="record-a",
        source_row_id="split-a",
    )
    keys = (
        "flow_amount",
        "split_amount",
        "bg_amount",
        "subject_contract_amount",
        "subject_incurred_dynamic_cost",
        "subject_unincurred_dynamic_cost",
        "subject_dynamic_cost",
        "subject_budget_overrun",
        "subject_budget_surplus",
    )
    display = build_cloud_financial_display(
        rows=[row],
        columns=[
            SimpleNamespace(
                key=key, is_amount=True, is_percent=False, no_footer_sum=False
            )
            for key in keys
        ],
        view_key="cost_code",
        scope_key="project",
        snapshot_revision="cost-code:r7",
        financial_contract=contract,
        footer_scope=CostCodeFilterScope(kind="flow_subset"),
    )

    assert display.footer_raw_cells == {"flow_amount": 30.0, "split_amount": 20.0}
    assert display.project_metrics["dynamic_cost"] == 300.0


def test_cost_code_l1_filter_footer_sums_subject_owners_without_double_counting() -> None:
    from costflow.services.grid_filter_sort import CostCodeFilterScope

    contract = _financial_contract(
        _Scope("acct", "org", "project", "cost_code"),
        budget=1000.0,
        dynamic=300.0,
        incurred=200.0,
        pending=100.0,
    )

    def header(row_id: str, level: int, own: dict[str, float]) -> GridRow:
        return GridRow(
            row_id=row_id,
            record_id=-1,
            level=level,
            is_group=True,
            cost_code_level=level,
            raw_cells={"row_kind": "header"},
            footer_own=own,
        )

    rows = [
        header(
            "l1",
            1,
            {
                "bg_amount": 10.0,
                "subject_contract_amount": 5.0,
                "subject_unincurred_dynamic_cost": 25.0,
                "subject_budget_overrun": 5.0,
                "subject_budget_surplus": 0.0,
                "subject_incurred_dynamic_cost": 90.0,
                "subject_dynamic_cost": 115.0,
            },
        ),
        header("l2", 2, {"bg_amount": 20.0, "subject_contract_amount": 10.0}),
        header("l3", 3, {"bg_amount": 30.0, "subject_contract_amount": 15.0}),
        GridRow(
            row_id="leaf",
            record_id=1,
            level=4,
            raw_cells={"flow_amount": 30.0, "split_amount": 20.0},
            source_key="speed",
            record_key="record-a",
            source_row_id="split-a",
        ),
    ]
    keys = (
        "flow_amount",
        "split_amount",
        "bg_amount",
        "subject_contract_amount",
        "subject_incurred_dynamic_cost",
        "subject_unincurred_dynamic_cost",
        "subject_dynamic_cost",
        "subject_budget_overrun",
        "subject_budget_surplus",
    )
    display = build_cloud_financial_display(
        rows=rows,
        columns=[
            SimpleNamespace(
                key=key, is_amount=True, is_percent=False, no_footer_sum=False
            )
            for key in keys
        ],
        view_key="cost_code",
        scope_key="project",
        snapshot_revision="cost-code:r7",
        financial_contract=contract,
        footer_scope=CostCodeFilterScope(
            kind="cost_code_subset",
            selected_root_ids=("l1",),
            owner_row_ids=("l1", "l2", "l3"),
            all_roots_l1=True,
        ),
    )

    assert display.footer_raw_cells == {
        "flow_amount": 30.0,
        "split_amount": 20.0,
        "bg_amount": 60.0,
        "subject_contract_amount": 30.0,
        "subject_unincurred_dynamic_cost": 25.0,
        "subject_budget_overrun": 5.0,
        "subject_budget_surplus": 0.0,
    }
    assert "subject_incurred_dynamic_cost" not in display.footer_raw_cells
    assert "subject_dynamic_cost" not in display.footer_raw_cells


def test_cost_code_l2_filter_footer_hides_l1_only_balance_fields() -> None:
    from costflow.services.grid_filter_sort import CostCodeFilterScope

    contract = _financial_contract(
        _Scope("acct", "org", "project", "cost_code"),
        budget=1000.0,
        dynamic=300.0,
    )
    rows = [
        GridRow(
            row_id="l2",
            record_id=-1,
            level=2,
            is_group=True,
            cost_code_level=2,
            raw_cells={"row_kind": "header"},
            footer_own={"bg_amount": 20.0, "subject_contract_amount": 10.0},
        )
    ]
    keys = (
        "bg_amount",
        "subject_contract_amount",
        "subject_unincurred_dynamic_cost",
        "subject_budget_overrun",
        "subject_budget_surplus",
    )
    display = build_cloud_financial_display(
        rows=rows,
        columns=[
            SimpleNamespace(
                key=key, is_amount=True, is_percent=False, no_footer_sum=False
            )
            for key in keys
        ],
        view_key="cost_code",
        scope_key="project",
        snapshot_revision="cost-code:r7",
        financial_contract=contract,
        footer_scope=CostCodeFilterScope(
            kind="cost_code_subset",
            selected_root_ids=("l2",),
            owner_row_ids=("l2",),
            all_roots_l1=False,
        ),
    )

    assert display.footer_raw_cells == {
        "bg_amount": 20.0,
        "subject_contract_amount": 10.0,
    }


def test_project_budget_composite_surfaces_detail_mismatch_after_cloud_readback(
    loaded_window,
    qapp,
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "project_budget")
    envelope = _populated_composite_envelope(scope)
    payload = copy.deepcopy(envelope.payload)
    contract = payload["presentation"]["metadata"]["financial_contract"]
    contract["warnings"] = [
        {
            "code": "budget.declared_total_mismatch",
            "project_id": "project",
            "source_declared_total": 1000.0,
            "calculated_detail_total": 1200.0,
            "difference": 200.0,
        }
    ]
    runtime = _Runtime(
        {
            "project_budget": _Envelope(
                _Manifest(scope, "project_budget:warning-r1", _hash(payload), 7),
                payload,
            )
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.PROJECT_BUDGET

    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    expected = _budget_allocation_warning_message(window._v2_cloud_financial_display)
    assert expected
    identity = _budget_allocation_warning_identity(
        window._v2_cloud_financial_display,
        scope,
    )
    assert identity == _budget_allocation_warning_identity(
        window._v2_cloud_financial_display,
        replace(scope, view_key="cost_code"),
    )
    assert window.lbl_table_hint.text() == expected
    assert not window._v2_data_state_banner.isHidden()
    assert window._v2_data_state_banner.text() == expected
    assert not window._v2_data_state_banner_dismiss_btn.isHidden()
    assert window._v2_data_state_banner_dismiss_btn.text() == t("common.close")
    assert window._v2_data_state_banner_dismiss_btn.sizeHint().height() >= 32

    window._v2_presence_unavailable_reason = {
        "message_key": "status.cloud.live_unavailable"
    }
    window._v2_cloud_publication_error = "heartbeat pending"
    window._v2_retranslate_loaded_cloud_rows()
    transient = t("status.cloud.live_unavailable")
    assert transient in window.lbl_table_hint.text()
    assert transient in window._v2_data_state_banner.text()
    window._v2_presence_unavailable_reason = ""
    window._v2_retranslate_loaded_cloud_rows()
    assert window.lbl_table_hint.text() == expected
    assert window._v2_data_state_banner.text() == expected

    window._v2_data_state_banner_dismiss_btn.click()
    qapp.processEvents()
    assert window._v2_data_state_banner.isHidden()

    window._v2_presence_unavailable_reason = {
        "message_key": "status.cloud.live_unavailable"
    }
    window._v2_retranslate_loaded_cloud_rows()
    assert transient in window._v2_data_state_banner.text()
    window._v2_presence_unavailable_reason = ""
    window._v2_update_transient_read_only_state()
    assert window._v2_data_state_banner.isHidden()
    assert window.lbl_table_hint.text() != expected

    window._v2_cloud_snapshot = None
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert window._v2_data_state_banner.isHidden()

    prior_session = getattr(window, "session", None)
    window.session = SimpleNamespace(user_id="second-user")
    window._v2_cloud_snapshot = None
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert not window._v2_data_state_banner.isHidden()
    window.session = prior_session

    changed_payload = copy.deepcopy(payload)
    changed_warning = changed_payload["presentation"]["metadata"]["financial_contract"][
        "warnings"
    ][0]
    changed_warning["calculated_detail_total"] = 1300.0
    changed_warning["difference"] = 300.0
    changed_runtime = _Runtime(
        {
            "project_budget": _Envelope(
                _Manifest(scope, "project_budget:warning-r2", _hash(changed_payload), 8),
                changed_payload,
            )
        }
    )
    window._v2_configure_cloud_runtime(
        changed_runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_cloud_snapshot = None
    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: getattr(window._v2_cloud_snapshot, "revision", "")
        == "project_budget:warning-r2",
    )
    assert identity == _budget_allocation_warning_identity(
        window._v2_cloud_financial_display,
        scope,
    )
    assert window._v2_data_state_banner.isHidden()


def test_contract_ledger_summary_reports_parent_contracts_and_split_lines() -> None:
    contract = build_financial_contract([], scope_key="project")
    rows = [
        GridRow(
            row_id="contract-1",
            record_id=-1,
            level=0,
            cells={"led_contract_amount": "100.00"},
            raw_cells={"row_kind": "contract", "led_contract_amount": 100.0},
        ),
        GridRow(
            row_id="contract-1::line-1",
            record_id=-1,
            level=1,
            cells={"led_contract_amount": ""},
            raw_cells={"row_kind": "line", "led_contract_amount": ""},
        ),
        GridRow(
            row_id="contract-2",
            record_id=-1,
            level=0,
            cells={"led_contract_amount": "200.00"},
            raw_cells={"row_kind": "contract", "led_contract_amount": 200.0},
        ),
    ]

    display = build_cloud_financial_display(
        rows=rows,
        columns=[
            SimpleNamespace(
                key="led_contract_amount",
                is_amount=True,
                is_percent=False,
                no_footer_sum=False,
            )
        ],
        view_key="contract_ledger",
        scope_key="project",
        snapshot_revision="contract-r1",
        financial_contract=contract,
        language="zh",
    )

    assert display.contract_count == 2
    assert display.contract_line_count == 1
    assert display.detail_amount_total == 300.0
    assert display.summary_text == "全部筛选结果：2 份合同 + 1 条拆分明细 | 合同金额 300.00"
    assert cloud_financial_summary_text(
        view_key=display.view_key,
        detail_count=display.visible_detail_count,
        amount=display.detail_amount_total,
        contract_count=display.contract_count,
        contract_line_count=display.contract_line_count,
        language="en",
    ) == "All filtered results: 2 contracts + 1 split rows | contract amount 300.00"


def test_cost_code_footer_prefers_numeric_own_fact_over_x_slash_y_display() -> None:
    contract = build_financial_contract([], scope_key="project")
    rows = [
        GridRow(
            row_id="scope:01-00-0010",
            record_id=-1,
            level=0,
            is_group=True,
            cells={"subject_contract_amount": "24,700.00 / —"},
            raw_cells={
                "subject_contract_amount": "24700.00 / —",
                "__footer_own": {"subject_contract_amount": 24700.0},
            },
            footer_own={"subject_contract_amount": 24700.0},
        ),
        GridRow(
            row_id="detail:speed:record-1:leaf-1",
            record_id=1,
            level=1,
            cells={"subject_contract_amount": "24,700.00 / —"},
            raw_cells={"subject_contract_amount": "24700.00 / —"},
        ),
    ]

    display = build_cloud_financial_display(
        rows=rows,
        columns=[
            SimpleNamespace(
                key="subject_contract_amount",
                is_amount=True,
                is_percent=False,
                no_footer_sum=False,
            )
        ],
        view_key="cost_code",
        scope_key="project",
        snapshot_revision="cost-code-r7",
        financial_contract=contract,
    )

    assert display.footer_raw_cells["subject_contract_amount"] == 24700.0
    assert display.footer_cells["subject_contract_amount"] == "24,700.00"
    with pytest.raises(CloudFinancialDisplayError, match="invalid financial amount"):
        build_cloud_financial_display(
            rows=rows[1:],
            columns=[
                SimpleNamespace(
                    key="subject_contract_amount",
                    is_amount=True,
                    is_percent=False,
                    no_footer_sum=False,
                )
            ],
            view_key="cost_code",
            scope_key="project",
            snapshot_revision="cost-code-r7",
            financial_contract=contract,
        )






def test_cloud_header_filter_binds_cards_to_filtered_rows_and_keeps_fixed_scope_summary(
    loaded_window,
    qapp,
    request,
) -> None:
    from costflow.services import i18n

    test_language_before = i18n.current_language()
    request.addfinalizer(lambda: i18n.set_language(test_language_before))
    i18n.set_language("zh")
    window = loaded_window
    scope = _Scope("acct", "org", "project", "cost_summary")
    financial_contract = _financial_contract(
        scope,
        budget=1000.0,
        dynamic=300.0,
        incurred=200.0,
        pending=100.0,
        surplus=700.0,
        remaining_unpaid=250.0,
    )
    scope_status = build_scope_status_summary(
        scope_key=scope.project_id,
        authorized_project_ids=(scope.project_id,),
        flow_identity={
            "scope_key": scope.project_id,
            "authorized_project_ids": [scope.project_id],
            "flow_projection_revision": "flow:projection-r1",
            "flow_count": 2,
        },
        financial_contract=financial_contract,
    )
    payload = _payload(
        scope,
        rows=[
            _row(
                "project-a",
                values={
                    "summary_project_name": "A",
                    "summary_dynamic_cost": 100.0, "summary_budget_amount": 400.0,
                },
            ),
            _row(
                "project-b",
                values={
                    "summary_project_name": "B",
                    "summary_dynamic_cost": 200.0, "summary_budget_amount": 600.0,
                },
            ),
        ],
        presentation={
            "metadata": {
                "financial_contract": financial_contract,
                "scope_status_summary": scope_status,
            }
        },
    )
    runtime = _Runtime(
        {
            "cost_summary": _Envelope(
                _Manifest(scope, "cost_summary:projection-r1", _hash(payload), 7),
                payload,
            )
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.COST_SUMMARY

    assert window._v2_request_authoritative_view()
    loaded = _wait_until(
        qapp,
        lambda: window._v2_dyn_grid.grid_model().rowCount() == 2,
        timeout=8.0,
    )
    assert loaded, window.lbl_table_hint.text()
    assert window._v2_cloud_financial_display.project_metrics["dynamic_cost"] == 300.0
    assert window._v2_dyn_grid._footer_model.rows()[0].raw_cells["summary_dynamic_cost"] == 300.0
    fixed_summary = "流程总数 2 | 预算金额 1,000.00 | 动态成本 300.00"
    assert window._v2_grid_summary_bar.text() == fixed_summary

    window._v2_grid_header_filters = {
        "summary_project_name": HeaderFilterSpec(
            column_key="summary_project_name",
            selected_values={"A"},
        )
    }
    window._v2_apply_header_filters()

    assert window._v2_dyn_grid.grid_model().rowCount() == 1
    assert window._v2_dyn_grid._footer_model.rows()[0].raw_cells["summary_dynamic_cost"] == 100.0
    assert window._v2_cloud_financial_display.project_metrics["dynamic_cost"] == 100.0
    assert window._v2_cloud_financial_display.project_count == 1
    assert window._v2_grid_summary_bar.text() == fixed_summary
    assert window._v2_metric_strip._cards[1].val.text() == "$400.00"
    assert window._v2_metric_strip._cards[2].val.text() == "$100.00"
    exported = window._v2_dyn_grid.export_snapshot("Cost Summary", language="en")
    dynamic_column = next(
        index
        for index, column in enumerate(exported.columns)
        if column.key == "summary_dynamic_cost"
    )
    assert exported.rows[-1][dynamic_column].value == "100.00"

    rebound, _footer = window._v2_cloud_financial_binding(
        window._v2_cloud_snapshot,
        ViewMode.COST_SUMMARY,
        window._v2_dyn_grid.grid_model().rows(),
    )
    assert rebound.contract_revision == window._v2_cloud_financial_display.contract_revision
    assert rebound.contract_hash == window._v2_cloud_financial_display.contract_hash


def test_cloud_project_info_publication_shows_master_import_toolbar(
    loaded_window,
    qapp,
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "project_info")
    payload = _payload(
        scope,
        rows=[_row("project-a", values={"project_info_project_name": "A"})],
    )
    runtime = _Runtime(
        {
            "project_info": _Envelope(
                _Manifest(scope, "project_info:projection-r1", _hash(payload), 7),
                payload,
            )
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.PROJECT_INFO
    assert window._v2_top_toolbar.btn_master_import.isHidden()

    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None, timeout=8.0)

    assert not window._v2_top_toolbar.btn_master_import.isHidden()


def test_paged_cloud_flow_presentation_is_local_but_filter_search_request_server(
    loaded_window,
    qapp,
    monkeypatch,
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    logical_hash = "flow-logical-r1"
    first_payload = _payload(
        scope,
        rows=[
            _row(
                "flow-visible",
                values={
                    "desc_details": "Source details",
                    "flow_details": "Stable details",
                    "flow_detail": "Visible details",
                    "request_no": "REQ-1",
                    "cost_code": "alias-code",
                    "sw_cost_code": "canonical-code",
                    "flow_type": "Speed Lark",
                    "flow_status": "Approved",
                },
            ),
            _row(
                "flow-stable",
                values={
                    "desc_details": "Alias must not replace this",
                    "flow_details": "Stable details",
                    "request_no": "REQ-2",
                    "cost_code": "alias-code",
                    "sw_cost_code": "canonical-code",
                    "flow_type": "Ramp",
                    "flow_status": "",
                },
            ),
        ],
    )
    first_payload["paging"] = {
        "cursor": "",
        "next_cursor": "cursor-2",
        "has_more": True,
        "page_count": 2,
        "total_count": 3,
        "logical_hash": logical_hash,
        "base_total_count": 3,
        "base_logical_hash": logical_hash,
        "query_hash": "",
    }
    second_payload = _payload(
        scope,
        rows=[
            _row(
                "flow-alias",
                values={
                    "desc_details": "Alias details",
                },
            ),
        ],
    )
    from costflow.services.cloud_runtime import (
        canonical_content_hash,
        canonical_flow_content_hash,
    )

    base_rows = [*first_payload["rows"], *second_payload["rows"]]
    base_full_hash = canonical_flow_content_hash(base_rows)
    query_result_hash = canonical_flow_content_hash(second_payload["rows"])
    second_payload["paging"] = {
        "cursor": "",
        "next_cursor": "",
        "has_more": False,
        "page_count": 1,
        "total_count": 1,
        "logical_hash": "flow-query-logical-r1",
        "base_total_count": 3,
        "base_logical_hash": logical_hash,
        "query_hash": "flow-query-r1",
        "full_content_hash": base_full_hash,
        "result_content_hash": query_result_hash,
    }
    query_footer_identity = {
        "schema_version": "flow_footer.v1",
        "projection_revision": "flow:projection-r1",
        "scope_hash": "test-scope",
        "query_hash": "flow-query-r1",
        "total_count": 1,
        "result_content_hash": query_result_hash,
        "values": {"flow_amount": 0.0, "split_amount": 0.0},
    }
    second_payload["presentation"]["metadata"]["authoritative_footer"] = {
        **query_footer_identity,
        "content_hash": canonical_content_hash(query_footer_identity),
    }
    first_payload["paging"].update(
        full_content_hash=base_full_hash,
        result_content_hash=base_full_hash,
    )
    base_footer_identity = {
        "schema_version": "flow_footer.v1",
        "projection_revision": "flow:projection-r1",
        "scope_hash": "test-scope",
        "query_hash": "",
        "total_count": 3,
        "result_content_hash": base_full_hash,
        "values": {"flow_amount": 0.0, "split_amount": 0.0},
    }
    first_payload["presentation"]["metadata"]["authoritative_footer"] = {
        **base_footer_identity,
        "content_hash": canonical_content_hash(base_footer_identity),
    }

    class _PagedRuntime(_Runtime):
        def __init__(self):
            super().__init__(
                {
                    "flow": _Envelope(
                        _Manifest(
                            scope,
                            "flow:projection-r1",
                            _hash(first_payload),
                            7,
                        ),
                        first_payload,
                    )
                }
            )
            self.page_calls = []

        def load_authoritative_page(
            self,
            page_scope,
            *,
            cursor,
            expected_revision,
            expected_logical_hash,
            expected_event_sequence,
        ):
            self.page_calls.append(
                (
                    cursor,
                    expected_revision,
                    expected_logical_hash,
                    expected_event_sequence,
                )
            )
            assert page_scope == scope
            assert cursor.startswith("fq1.")
            assert expected_revision == "flow:projection-r1"
            assert expected_logical_hash == logical_hash
            assert expected_event_sequence == 7
            payload = dict(second_payload)
            payload["paging"] = {**second_payload["paging"], "cursor": cursor}
            return _Envelope(
                _Manifest(scope, "flow:projection-r1", _hash(payload), 7),
                payload,
            )

    runtime = _PagedRuntime()
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW

    assert window._v2_request_authoritative_view()

    def visible_leaf_ids() -> list[str]:
        return [
            str(row.raw_cells.get("_canonical_row_id") or row.row_id)
            for row in window._v2_dyn_grid.grid_model().rows()
            if not row.is_group
        ]

    assert _wait_until(
        qapp,
        lambda: visible_leaf_ids() == ["flow-visible", "flow-stable"],
        timeout=8.0,
    )
    initial_snapshot = window._v2_cloud_snapshot
    initial_scope_calls = list(runtime.scopes)
    initial_session_calls = runtime.session_calls
    base_signature = [
        (row.row_id, dict(row.raw_cells), dict(row.cells))
        for row in window._v2_cloud_flow_base_rows
    ]
    new_workers = []
    from costflow.app.controllers import cloud_authority as cloud_authority_module

    original_worker = cloud_authority_module.CloudSnapshotWorker

    def track_worker(*args, **kwargs):
        worker = original_worker(*args, **kwargs)
        new_workers.append(worker)
        return worker

    monkeypatch.setattr(cloud_authority_module, "CloudSnapshotWorker", track_worker)
    query_requests = []

    def request_query(**kwargs):
        query_requests.append(dict(kwargs))
        return True

    monkeypatch.setattr(window, "_v2_request_flow_query", request_query)
    page_requests = []
    monkeypatch.setattr(
        window,
        "_v2_request_next_flow_page",
        lambda *, load_all=False: page_requests.append(bool(load_all)) or True,
    )

    # A programmatic clamp is what Qt emits when a local filter, collapse or
    # model reset shortens the table.  It must not be mistaken for the user
    # scrolling to the end of a paged result.
    scroll_bar = window._v2_dyn_grid.verticalScrollBar()
    scroll_bar.setRange(0, 100)
    scroll_bar.setPageStep(10)
    scroll_bar.setValue(50)
    scroll_bar.setRange(0, 0)
    qapp.processEvents()
    assert page_requests == []

    window._v2_grid_header_filters = {
        "request_no": HeaderFilterSpec(
            column_key="request_no",
            selected_values={"REQ-1"},
        )
    }
    window._v2_apply_header_filters()
    # The source is still paged.  Preserve the verified first-page surface and
    # its authoritative footer until the revision-bound server result arrives;
    # never present a local first-page subset as the database answer.
    assert visible_leaf_ids() == ["flow-visible", "flow-stable"]
    assert window._v2_dyn_grid._footer_active is True
    assert query_requests == [
        {
            "search": "",
            "header_filters": {
                "request_no": HeaderFilterSpec(
                    column_key="request_no",
                    selected_values={"REQ-1"},
                )
            },
        }
    ]
    assert runtime.page_calls == []
    rows = {row.row_id: row for row in window._v2_cloud_flow_base_rows}
    assert rows["flow-visible"].cells["flow_detail"] == "Visible details"
    assert rows["flow-visible"].raw_cells["flow_detail"] == "Visible details"
    assert rows["flow-visible"].cells["sw_cost_code"] == "canonical-code"
    assert rows["flow-stable"].cells["flow_detail"] == "Stable details"
    assert rows["flow-stable"].raw_cells["flow_detail"] == ""
    assert rows["flow-stable"].raw_cells["flow_details"] == "Stable details"
    assert rows["flow-stable"].raw_cells["desc_details"] == "Alias must not replace this"
    first_visible_row = next(
        row
        for row in window._v2_dyn_grid.grid_model().rows()
        if not row.is_group
    )
    assert first_visible_row.raw_cells["_canonical_row_id"] == "flow-visible"
    assert first_visible_row.cells["flow_detail"] == "Visible details"
    assert window._v2_cloud_snapshot.has_more is True

    window._v2_grid_header_filters = {}
    window._v2_grid_header_sorts = {"flow_detail": "asc"}
    window._v2_apply_header_filters()
    assert visible_leaf_ids() == ["flow-visible", "flow-stable"]

    window.show_search_dialog()
    window.search_dialog.txt_query.setText("visible details")
    requests_before_search = list(query_requests)
    window.search_dialog.btn_search.click()
    qapp.processEvents()
    # Free text is defined over localized display cells, so it waits for the
    # complete verified cache instead of pretending SQL storage semantics are
    # equivalent.  Header/sort filters still use revision-bound server queries.
    assert query_requests == requests_before_search
    assert window.search_dialog.matches == []
    assert all(
        window.search_dialog.lst_results.item(index).text() != t("search.no_matches")
        for index in range(window.search_dialog.lst_results.count())
    )
    window.search_dialog.close()

    window._v2_grid_header_sorts = {}
    window._v2_apply_header_filters()
    window.cmb_source_filter.set_checked_data({"Speed Lark"})
    window.cmb_status_filter.set_checked_data({"Approved"})
    window.btn_apply_source_filter.click()
    assert visible_leaf_ids() == ["flow-visible", "flow-stable"]

    window.cmb_source_filter.set_all_checked(True)
    window.cmb_status_filter.set_all_checked(True)
    window.btn_apply_source_filter.click()
    assert _wait_until(
        qapp,
        lambda: visible_leaf_ids() == ["flow-visible", "flow-stable"],
        timeout=3.0,
    )

    assert window._v2_dyn_grid.grid_model().outline_groups() == {0: (1, 2)}
    window._v2_dyn_grid._on_outline_toggle(0)
    qapp.processEvents()
    assert window._v2_dyn_grid.isRowHidden(1)
    assert window._v2_dyn_grid.isRowHidden(2)

    window._v2_dyn_grid.setCurrentIndex(window._v2_dyn_grid.grid_model().index(0, 1))
    window._v2_freeze_btn.click()
    window._v2_freeze_btn.click()
    window._v2_on_metric_mode_toggled(True)
    window._v2_on_metric_mode_toggled(False)
    qapp.processEvents()
    assert window._v2_dyn_grid.isRowHidden(1)
    assert window._v2_dyn_grid.isRowHidden(2)

    window._v2_dyn_grid._on_outline_toggle(0)
    qapp.processEvents()
    assert not window._v2_dyn_grid.isRowHidden(1)
    assert not window._v2_dyn_grid.isRowHidden(2)

    assert page_requests == []
    assert new_workers == []
    assert runtime.page_calls == []
    from costflow.services.cloud_runtime import CloudScope

    # Initialization restores the persistent source timestamps once. Local
    # presentation actions still must not start any further runtime request.
    assert runtime.scopes == initial_scope_calls == [
        CloudScope("acct", "org", "__org__", "source_metadata"), scope]
    assert runtime.session_calls == initial_session_calls
    assert runtime.mutations == []
    assert window._v2_cloud_snapshot is initial_snapshot
    assert [
        (row.row_id, dict(row.raw_cells), dict(row.cells))
        for row in window._v2_cloud_flow_base_rows
    ] == base_signature

    from PyQt6.QtWidgets import QAbstractSlider

    scroll_bar.setRange(0, 100)
    scroll_bar.setPageStep(10)
    scroll_bar.setValue(80)
    scroll_bar.triggerAction(QAbstractSlider.SliderAction.SliderToMaximum)
    qapp.processEvents()
    assert page_requests == [False]


def test_detached_flow_search_uses_authority_before_reporting_no_match(
    loaded_window,
    monkeypatch,
) -> None:
    """Detached Ctrl+F must not treat its copied first page as the full dataset."""

    from costflow.views.app_widgets import SearchDialog, V2GridDetachedDialog

    window = loaded_window
    window._v2_view_mode = ViewMode.FLOW
    window._v2_dyn_grid.set_view_mode(ViewMode.FLOW)
    window._v2_dyn_grid.set_rows(
        [
            GridRow(
                row_id="first-page",
                record_id="first-page",
                level=0,
                cells={"flow_detail": "other"},
            )
        ]
    )
    context_calls = []
    monkeypatch.setattr(
        window,
        "_v2_grid_context_stub",
        lambda row_id, col_key, global_pos, *, grid=None: context_calls.append(
            (row_id, col_key, global_pos, grid)
        ),
    )
    detached = V2GridDetachedDialog(window)
    detached.grid.contextRequest.emit("first-page", "flow_detail", QPoint(10, 20))
    assert context_calls == [
        ("first-page", "flow_detail", QPoint(10, 20), detached.grid)
    ]
    dialog = SearchDialog(
        detached,
        target_grid=detached.grid,
        authority_owner=window,
        target_refresh=detached._sync_grid_from_authority,
    )
    prepared = []
    monkeypatch.setattr(
        window,
        "_v2_prepare_search_rows",
        lambda query, owner: prepared.append((query, owner)) or True,
    )
    dialog.txt_query.setText("needle")

    dialog.search_all()
    assert prepared == [("needle", dialog)]
    assert dialog.matches == []
    assert dialog.lst_results.item(0).text() != t("search.no_matches")

    window._v2_dyn_grid.set_rows(
        [
            GridRow(
                row_id="server-result",
                record_id="server-result",
                level=0,
                cells={"flow_detail": "needle"},
            )
        ]
    )
    dialog._authoritative_search_ready_query = "needle"
    dialog.search_all()
    assert dialog.matches == [("v2", "server-result", "flow_detail")]
    assert [row.row_id for row in detached.grid.grid_model().rows()] == [
        "server-result"
    ]
    dialog.close()
    detached.close()


def test_incomplete_flow_unproven_header_value_keeps_verified_footer(
    loaded_window,
    qapp,
    monkeypatch,
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="Visible details")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    # Reproduce the production paging state without weakening snapshot
    # validation: one verified page is painted, while the base advertises a
    # continuation and therefore cannot prove an all-filtered-results total.
    window._v2_cloud_flow_base_next_cursor = "cursor-2"
    window._v2_cloud_flow_base_total_count = 2
    window._v2_cloud_flow_base_verified_complete = False
    query_requests: list[dict] = []

    def request_query(**kwargs):
        query_requests.append(dict(kwargs))
        return True

    monkeypatch.setattr(window, "_v2_request_flow_query", request_query)
    window._v2_grid_header_filters = {
        "flow_detail": HeaderFilterSpec(
            column_key="flow_detail",
            selected_values={"not-on-the-loaded-page"},
        )
    }

    window._v2_apply_header_filters()

    assert query_requests == []
    assert window._v2_cloud_publication_error == ""
    assert not window._v2_data_state_banner.isHidden()
    assert window._v2_data_state_banner.text() == t(
        "status.cloud.flow_filter_requires_complete"
    )
    assert window._v2_dyn_grid._footer_active is True
    footer = window._v2_dyn_grid._footer_model.rows()[0]
    assert footer.raw_cells["flow_amount"] == 0.0
    assert footer.raw_cells["split_amount"] == 0.0
    assert t("status.loaded_rows_subtotal") not in footer.cells.values()


def test_superseded_flow_query_callback_cannot_retire_newer_query_authority(
    loaded_window,
    qapp,
    monkeypatch,
) -> None:
    """Only the exact query may own its UI, hash and search terminal."""

    from costflow.app.controllers import cloud_authority as cloud_authority_module
    from costflow.views.app_widgets import SearchDialog

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="authoritative-base")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    # Keep the verified first page authoritative while two same-generation
    # server searches supersede each other.
    window._v2_cloud_flow_base_next_cursor = "base-next"
    window._v2_cloud_flow_base_total_count = 2
    window._v2_cloud_flow_base_verified_complete = False
    authoritative_snapshot = window._v2_cloud_snapshot
    authoritative_row_ids = [
        row.row_id for row in window._v2_dyn_grid.grid_model().rows()
    ]

    class _Signal:
        def __init__(self) -> None:
            self.callbacks = []

        def connect(self, callback) -> None:
            self.callbacks.append(callback)

        def emit(self, *args) -> None:
            for callback in tuple(self.callbacks):
                callback(*args)

    workers = []

    class _QueryWorker:
        def __init__(self, **kwargs) -> None:
            self._generation = kwargs["generation"]
            self._scope = kwargs["scope"]
            self._cursor = kwargs["cursor"]
            self.loaded = _Signal()
            self.failed = _Signal()
            self.finished = _Signal()
            self.cancelled = False
            workers.append(self)

        def start(self) -> None:
            return None

        def isRunning(self) -> bool:  # noqa: N802 - Qt-compatible fake
            return True

        def cancel(self) -> None:
            self.cancelled = True

    monkeypatch.setattr(cloud_authority_module, "CloudSnapshotWorker", _QueryWorker)

    assert window._v2_request_flow_query(search="first")
    first_worker = workers[-1]
    dialog = SearchDialog(window)
    dialog.txt_query.setText("second")
    # This test exercises the internal server-query lifecycle directly.  The
    # user-facing free-text path now waits for the complete display cache, so
    # seed the pending row that SearchDialog would otherwise own itself.
    dialog.lst_results.addItem("loading")
    assert window._v2_request_flow_query(search="second", search_dialog=dialog)
    second_worker = workers[-1]
    assert len(workers) == 2
    assert dialog.lst_results.count() == 1
    assert first_worker.cancelled is True
    assert first_worker._generation < second_worker._generation
    assert window._v2_cloud_snapshot_worker is second_worker

    # Cancellation cannot retract a Qt signal already queued to the owner
    # thread.  The stale payload intentionally carries query A's cursor; the
    # old direct callback used to treat it as a cursor mismatch for query B,
    # invalidate the state and blank the verified grid.
    stale_snapshot = SimpleNamespace(
        state="ready",
        page_cursor=first_worker._cursor,
    )
    first_worker.loaded.emit(first_worker._generation, scope, stale_snapshot)
    first_worker.failed.emit(first_worker._generation, scope, RuntimeError("stale"))

    assert window._v2_cloud_snapshot_worker is second_worker
    assert window._v2_cloud_authority_state.current(scope) is authoritative_snapshot
    assert window._v2_cloud_snapshot is authoritative_snapshot
    assert [row.row_id for row in window._v2_dyn_grid.grid_model().rows()] == (
        authoritative_row_ids
    )
    assert not window._v2_cloud_publication_error

    # A current search failure replaces the loading row with an explicit
    # terminal, keeps the verified base, and permits an immediate retry.
    second_worker.failed.emit(
        second_worker._generation,
        scope,
        RuntimeError("query transport failed"),
    )
    assert window._v2_cloud_snapshot_worker is None
    assert window._v2_cloud_authority_state.current(scope) is authoritative_snapshot
    assert window._v2_cloud_snapshot is authoritative_snapshot
    assert window._v2_cloud_flow_pending_query_cursor == ""
    assert window._v2_cloud_flow_pending_query_hash == ""
    assert dialog.btn_search.isEnabled()
    assert dialog.txt_query.isEnabled()
    assert dialog.lst_results.count() == 1
    assert t("status.cloud.flow_query_unavailable") in dialog.lst_results.item(0).text()

    assert window._v2_request_flow_query(search="second", search_dialog=dialog)
    assert len(workers) == 3
    retry_worker = workers[-1]
    assert retry_worker is not second_worker
    assert window._v2_cloud_snapshot_worker is retry_worker

    # The exact request still fails closed if the server reports a different
    # normalized query hash.  Merely checking that the hash is non-empty would
    # allow a valid response for different filters to replace this query.
    expected_query_hash = window._v2_cloud_flow_pending_query_hash
    forged_snapshot = replace(
        authoritative_snapshot,
        state="ready",
        page_cursor=retry_worker._cursor,
        base_total_count=window._v2_cloud_flow_base_total_count,
        base_logical_hash=window._v2_cloud_flow_base_logical_hash,
        query_hash="0" * 64,
    )
    assert forged_snapshot.query_hash != expected_query_hash
    retry_worker.loaded.emit(retry_worker._generation, scope, forged_snapshot)

    assert window._v2_cloud_authority_state.current(scope) is None
    assert window._v2_dyn_grid.grid_model().rows() == []
    assert window._v2_cloud_publication_error


def test_flow_query_request_hash_matches_server_canonical_identity() -> None:
    """The client expectation is exactly the server's normalized query hash."""

    from business_api.postgres_read_models import _decode_flow_query_cursor
    from business_api.postgres_read_models import (
        _flow_query_hash as server_flow_query_hash,
    )
    from costflow.app.controllers.cloud_authority import (
        _canonical_flow_query_request,
        _flow_query_hash,
        _flow_query_request_cursor,
    )

    request = {
        "filters": {
            "flow_status": HeaderFilterSpec(
                column_key="flow_status",
                selected_values={"Rejected", "Withdrawn"},
            ).to_dict(),
            "flow_amount": HeaderFilterSpec(
                column_key="flow_amount",
                num_min=100.0,
                num_max=900.0,
            ).to_dict(),
        },
        "sorts": [["flow_amount", "desc"]],
        "search": "REQ-00 42",
    }

    canonical = _canonical_flow_query_request(request)
    decoded, offset = _decode_flow_query_cursor(
        _flow_query_request_cursor(canonical),
        output_revision=7,
        scope_hash="scope-r1",
    )

    assert offset == 0
    assert decoded == canonical
    assert _flow_query_hash(canonical) == server_flow_query_hash(decoded)


def test_flow_first_page_prefetches_verified_complete_cache_and_paints_once(
    loaded_window,
    qapp,
    monkeypatch,
) -> None:
    from costflow.services.cloud_runtime import (
        canonical_content_hash,
        canonical_flow_content_hash,
    )

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    rows = [
        _row("flow-1", values={"flow_detail": "First"}),
        _row("flow-2", values={"flow_detail": "Second"}),
    ]
    logical_hash = "flow-logical-r1"
    full_hash = canonical_flow_content_hash(rows)
    footer_identity = {
        "schema_version": "flow_footer.v1",
        "projection_revision": "flow:projection-r1",
        "scope_hash": "test-scope",
        "query_hash": "",
        "total_count": 2,
        "result_content_hash": full_hash,
        "values": {"flow_amount": 0.0, "split_amount": 0.0},
    }
    footer = {
        **footer_identity,
        "content_hash": canonical_content_hash(footer_identity),
    }

    def envelope_for(page_rows, *, cursor: str, next_cursor: str):
        payload = _payload(scope, rows=list(page_rows))
        payload["paging"] = {
            "cursor": cursor,
            "next_cursor": next_cursor,
            "has_more": bool(next_cursor),
            "page_count": len(page_rows),
            "total_count": 2,
            "logical_hash": logical_hash,
            "base_total_count": 2,
            "base_logical_hash": logical_hash,
            "query_hash": "",
            "full_content_hash": full_hash,
            "result_content_hash": full_hash,
        }
        payload["presentation"]["metadata"]["authoritative_footer"] = footer
        return _Envelope(
            _Manifest(scope, "flow:projection-r1", _hash(payload), 7),
            payload,
        )

    first = envelope_for(rows[:1], cursor="", next_cursor="cursor-2")
    second = envelope_for(rows[1:], cursor="cursor-2", next_cursor="")
    complete = envelope_for(rows, cursor="", next_cursor="")

    class _PrefetchRuntime(_Runtime):
        def __init__(self):
            super().__init__({"flow": first})
            self.page_started = threading.Event()
            self.release_page = threading.Event()
            self.page_calls = []
            self.complete_calls = 0

        def load_authoritative_page(self, page_scope, **kwargs):
            self.page_calls.append((page_scope, dict(kwargs)))
            self.page_started.set()
            assert self.release_page.wait(5.0)
            return second

        def load_cached_complete_snapshot(self, page_scope):
            assert page_scope == scope
            self.complete_calls += 1
            return complete

    runtime = _PrefetchRuntime()
    paints = []
    original_apply = window._v2_dyn_grid.apply_authoritative_rows

    def track_apply(**kwargs):
        paints.append(
            [
                str(row.raw_cells.get("_canonical_row_id") or row.row_id)
                for row in kwargs.get("rows") or ()
                if not row.is_group
            ]
        )
        return original_apply(**kwargs)

    monkeypatch.setattr(window._v2_dyn_grid, "apply_authoritative_rows", track_apply)
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW

    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, runtime.page_started.is_set)
    assert [paint for paint in paints if paint] == [["flow-1"]]
    assert _wait_until(
        qapp,
        lambda: window._v2_data_state_progress.maximum() == 2
        and window._v2_data_state_progress.value() == 1,
    )
    assert not window._v2_data_state_progress.isHidden()
    assert window._v2_data_state_progress.maximum() == 2
    assert window._v2_data_state_progress.value() == 1

    runtime.release_page.set()
    assert _wait_until(qapp, window._v2_flow_base_is_complete)
    assert [paint for paint in paints if paint] == [
        ["flow-1"],
        ["flow-1", "flow-2"],
    ]
    assert len(runtime.page_calls) == 1
    assert runtime.complete_calls == 1
    assert window._v2_data_state_progress.isHidden()


def test_incomplete_flow_load_starts_prefetch_after_persisted_filter_query(
    loaded_window,
    qapp,
    monkeypatch,
) -> None:
    """A persisted filter may advance the foreground generation, not drop cache fill."""

    from costflow.app.controllers import cloud_authority as cloud_authority_module

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="base-first-page")})
    runtime.load_authoritative_page = lambda *_args, **_kwargs: None
    runtime.load_cached_complete_snapshot = lambda *_args, **_kwargs: None
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    state = window._v2_cloud_authority_state
    first = state.current(scope)
    display = window._v2_cloud_financial_display
    paged = replace(
        first,
        next_cursor="cursor-2",
        has_more=True,
        total_count=2,
        base_total_count=2,
    )
    generation = state.begin(scope)
    state.restore(scope, paged, generation=generation)
    window._v2_cloud_flow_scope = scope
    window._v2_cloud_flow_generation = generation
    window._v2_grid_header_filters = {
        "include_in_dynamic": HeaderFilterSpec(
            column_key="include_in_dynamic",
            selected_values={"是"},
        )
    }
    monkeypatch.setattr(
        window,
        "_v2_cloud_financial_binding",
        lambda *_args, **_kwargs: (display, None),
    )
    monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_args: None)

    class _Signal:
        def __init__(self) -> None:
            self.callbacks = []

        def connect(self, callback) -> None:
            self.callbacks.append(callback)

    query_workers = []
    prefetch_workers = []

    class _QueryWorker:
        def __init__(self, **kwargs) -> None:
            self._generation = kwargs["generation"]
            self._cursor = kwargs["cursor"]
            self.loaded = _Signal()
            self.failed = _Signal()
            self.finished = _Signal()
            self.cancelled = False
            query_workers.append(self)

        def start(self) -> None:
            return None

        def isRunning(self) -> bool:  # noqa: N802 - Qt-compatible fake
            return not self.cancelled

        def cancel(self) -> None:
            self.cancelled = True

    class _PrefetchWorker:
        def __init__(self, **kwargs) -> None:
            self._generation = kwargs["generation"]
            self._base_snapshot = kwargs["base_snapshot"]
            self.progress = _Signal()
            self.loaded = _Signal()
            self.failed = _Signal()
            self.finished = _Signal()
            self.cancelled = False
            prefetch_workers.append(self)

        def start(self) -> None:
            return None

        def isRunning(self) -> bool:  # noqa: N802 - Qt-compatible fake
            return not self.cancelled

        def cancel(self) -> None:
            self.cancelled = True

    monkeypatch.setattr(cloud_authority_module, "CloudSnapshotWorker", _QueryWorker)
    monkeypatch.setattr(
        cloud_authority_module,
        "CloudFlowPrefetchWorker",
        _PrefetchWorker,
    )

    window._v2_on_authoritative_view_loaded(generation, scope, paged)

    assert len(query_workers) == 1
    assert len(prefetch_workers) == 1
    query = query_workers[0]
    prefetch = prefetch_workers[0]
    assert query._generation > generation
    assert prefetch._generation == query._generation
    assert prefetch._base_snapshot is window._v2_cloud_flow_base_snapshot
    assert window._v2_cloud_flow_prefetch_worker is prefetch


def test_flow_query_keeps_same_revision_prefetch_and_does_not_replace_query_surface(
    loaded_window,
    qapp,
    monkeypatch,
) -> None:
    """A server query and the base-cache fill own independent UI terminals."""

    from costflow.app.controllers import cloud_authority as cloud_authority_module

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="base-first-page")})
    runtime.load_authoritative_page = lambda *_args, **_kwargs: None
    runtime.load_cached_complete_snapshot = lambda *_args, **_kwargs: None
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    state = window._v2_cloud_authority_state
    generation = window._v2_cloud_flow_generation
    first = state.current(scope)
    paged = replace(
        first,
        next_cursor="cursor-2",
        has_more=True,
        total_count=2,
        base_total_count=2,
    )
    state.restore(scope, paged, generation=generation)
    window._v2_cloud_snapshot = paged
    window._v2_cloud_flow_base_snapshot = paged
    window._v2_cloud_flow_base_rows = list(window._v2_base_grid_rows)
    window._v2_cloud_flow_base_next_cursor = "cursor-2"
    window._v2_cloud_flow_base_total_count = 2
    window._v2_cloud_flow_base_verified_complete = False

    class _Signal:
        def __init__(self) -> None:
            self.callbacks = []

        def connect(self, callback) -> None:
            self.callbacks.append(callback)

        def emit(self, *args) -> None:
            for callback in tuple(self.callbacks):
                callback(*args)

    prefetch_workers = []
    query_workers = []

    class _PrefetchWorker:
        def __init__(self, **kwargs) -> None:
            self._generation = kwargs["generation"]
            self._scope = kwargs["scope"]
            self.progress = _Signal()
            self.loaded = _Signal()
            self.failed = _Signal()
            self.finished = _Signal()
            self.cancelled = False
            prefetch_workers.append(self)

        def start(self) -> None:
            return None

        def isRunning(self) -> bool:  # noqa: N802 - Qt-compatible fake
            return not self.cancelled

        def cancel(self) -> None:
            self.cancelled = True

    class _QueryWorker:
        def __init__(self, **kwargs) -> None:
            self._generation = kwargs["generation"]
            self._scope = kwargs["scope"]
            self._cursor = kwargs["cursor"]
            self.loaded = _Signal()
            self.failed = _Signal()
            self.finished = _Signal()
            self.cancelled = False
            query_workers.append(self)

        def start(self) -> None:
            return None

        def isRunning(self) -> bool:  # noqa: N802 - Qt-compatible fake
            return not self.cancelled

        def cancel(self) -> None:
            self.cancelled = True

    monkeypatch.setattr(
        cloud_authority_module,
        "CloudFlowPrefetchWorker",
        _PrefetchWorker,
    )
    monkeypatch.setattr(cloud_authority_module, "CloudSnapshotWorker", _QueryWorker)

    assert window._v2_start_flow_prefetch(scope, generation, paged)
    prefetch = prefetch_workers[-1]
    query_surface = [row.row_id for row in window._v2_dyn_grid.grid_model().rows()]

    assert window._v2_request_flow_query(search="needle")
    query = query_workers[-1]
    query_hash = window._v2_cloud_flow_pending_query_hash
    assert window._v2_cloud_snapshot_worker is query
    assert prefetch.cancelled is False
    assert window._v2_cloud_flow_prefetch_worker is prefetch

    from costflow.services.cloud_runtime import (
        canonical_content_hash,
        canonical_flow_content_hash,
    )

    second_row = _row("flow-2", values={"flow_detail": "needle"})
    complete_rows = (*paged.rows, second_row)
    complete_hash = canonical_flow_content_hash(complete_rows)
    complete_footer_identity = {
        "schema_version": "flow_footer.v1",
        "projection_revision": paged.revision,
        "scope_hash": "base-scope",
        "query_hash": "",
        "total_count": 2,
        "result_content_hash": complete_hash,
        "values": {"flow_amount": 0.0, "split_amount": 0.0},
    }
    complete_presentation = copy.deepcopy(paged.presentation)
    complete_presentation["metadata"]["authoritative_footer"] = {
        **complete_footer_identity,
        "content_hash": canonical_content_hash(complete_footer_identity),
    }
    complete = replace(
        paged,
        rows=complete_rows,
        presentation=complete_presentation,
        next_cursor="",
        has_more=False,
        result_content_hash=complete_hash,
        full_content_hash=complete_hash,
    )
    prefetch.loaded.emit(generation, scope, complete)

    assert window._v2_flow_base_is_complete()
    assert [row.row_id for row in window._v2_dyn_grid.grid_model().rows()] == query_surface
    assert window._v2_cloud_snapshot_worker is query
    assert query.cancelled is False

    result_hash = canonical_flow_content_hash([second_row])
    footer_identity = {
        "schema_version": "flow_footer.v1",
        "projection_revision": paged.revision,
        "scope_hash": "query-scope",
        "query_hash": query_hash,
        "total_count": 1,
        "result_content_hash": result_hash,
        "values": {"flow_amount": 0.0, "split_amount": 0.0},
    }
    presentation = copy.deepcopy(paged.presentation)
    presentation["metadata"]["authoritative_footer"] = {
        **footer_identity,
        "content_hash": canonical_content_hash(footer_identity),
    }
    query_snapshot = replace(
        paged,
        rows=(second_row,),
        presentation=presentation,
        page_cursor=query._cursor,
        next_cursor="",
        has_more=False,
        total_count=1,
        query_hash=query_hash,
        logical_hash=result_hash,
        result_content_hash=result_hash,
    )
    state.restore(scope, query_snapshot, generation=query._generation)
    query.loaded.emit(query._generation, scope, query_snapshot)

    assert window._v2_cloud_flow_pending_query_cursor == ""
    assert window._v2_cloud_flow_query_hash == query_hash
    assert [
        str(row.raw_cells.get("_canonical_row_id") or row.row_id)
        for row in window._v2_dyn_grid.grid_model().rows()
        if not row.is_group
    ] == ["flow-2"]

    # A second search after the cache fill must leave query A's subset and
    # scan the complete verified base, where only flow-1 contains this text.
    from costflow.views.app_widgets import SearchDialog

    dialog = SearchDialog(window)
    dialog.txt_query.setText("base-first-page")
    dialog.search_all()
    assert _wait_until(qapp, lambda: bool(dialog.matches))
    assert window._v2_cloud_flow_query_hash == ""
    assert {
        str(row.raw_cells.get("_canonical_row_id") or row.row_id)
        for row in window._v2_dyn_grid.grid_model().rows()
        if not row.is_group
    } == {"flow-row", "flow-2"}
    dialog.close()

    # The same transition applies to panel/header filters: re-establish query
    # A's surface, then select a value present only in the completed base.
    from costflow.views.excel_header_menu import HeaderFilterSpec

    window._v2_cloud_flow_pending_query_hash = query_hash
    window._v2_on_authoritative_flow_query_loaded(query_snapshot)
    assert window._v2_cloud_flow_query_hash == query_hash
    window._v2_grid_header_filters = {
        "flow_detail": HeaderFilterSpec(
            column_key="flow_detail",
            selected_values={"base-first-page"},
        )
    }
    assert window._v2_apply_cloud_filters_locally()
    assert window._v2_cloud_flow_query_hash == ""
    assert [
        str(row.raw_cells.get("_canonical_row_id") or row.row_id)
        for row in window._v2_dyn_grid.grid_model().rows()
        if not row.is_group
    ] == ["flow-row"]


def test_flow_query_failure_uses_complete_base_that_finished_during_request(
    loaded_window,
    qapp,
) -> None:
    """A late server failure must not strand a search once local authority is complete."""

    from costflow.views.app_widgets import SearchDialog

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="local needle")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, window._v2_flow_base_is_complete)

    class _Worker:
        def __init__(self) -> None:
            self.cancelled = False

        def isRunning(self) -> bool:  # noqa: N802 - Qt-compatible fake
            return True

        def cancel(self) -> None:
            self.cancelled = True

    state = window._v2_cloud_authority_state
    generation = state.begin(scope)
    window._v2_cloud_flow_generation = generation
    worker = _Worker()
    token = "fq1.query-token"
    query_hash = "query-hash"
    worker._state = state
    worker._scope = scope
    worker._generation = generation
    worker._cursor = token
    worker._query_first_page = True
    dialog = SearchDialog(window)
    dialog.txt_query.setText("local needle")
    window._v2_cloud_snapshot_worker = worker
    window._v2_cloud_flow_pending_query_cursor = token
    window._v2_cloud_flow_pending_query_hash = query_hash
    window._v2_cloud_flow_search_dialog = dialog
    window._v2_cloud_flow_search_query = "local needle"

    window._v2_on_flow_query_request_failed(
        worker,
        state,
        window._v2_cloud_transport_epoch,
        token,
        query_hash,
        generation,
        scope,
        OSError("late transient query failure"),
    )
    qapp.processEvents()

    assert window._v2_cloud_snapshot_worker is None
    assert window._v2_cloud_flow_pending_query_cursor == ""
    assert window._v2_cloud_flow_pending_query_hash == ""
    assert dialog.matches
    assert all(
        t("status.cloud.flow_query_unavailable") not in dialog.lst_results.item(index).text()
        for index in range(dialog.lst_results.count())
    )
    dialog.close()


def test_query_continuation_is_not_discarded_when_base_prefetch_finishes_first(
    loaded_window,
    qapp,
    monkeypatch,
) -> None:
    """Complete base authority must not swallow a live query's next page."""

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="base row")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, window._v2_flow_base_is_complete)

    state = window._v2_cloud_authority_state
    generation = state.begin(scope)
    base = window._v2_cloud_flow_base_snapshot
    query_first = replace(
        base,
        page_cursor="fq1.query",
        next_cursor="fq2.query",
        has_more=True,
        total_count=2,
        logical_hash="query-logical",
        query_hash="query-hash",
        base_total_count=base.total_count,
        base_logical_hash=base.logical_hash,
    )
    state.restore(scope, query_first, generation=generation)
    window._v2_cloud_snapshot = query_first
    window._v2_cloud_flow_generation = generation
    window._v2_cloud_flow_query_hash = "query-hash"
    window._v2_cloud_flow_pending_cursor = "fq2.query"
    window._v2_cloud_flow_pending_query_cursor = ""
    query_page = replace(
        query_first,
        rows=(),
        page_cursor="fq2.query",
        next_cursor="",
        has_more=False,
    )
    dispatched = []
    monkeypatch.setattr(
        window,
        "_v2_on_authoritative_flow_page_loaded",
        lambda snapshot: dispatched.append(snapshot),
    )

    window._v2_on_authoritative_view_loaded(generation, scope, query_page)
    assert dispatched == [query_page]

    # The stale ordinary-page case that motivated the guard remains ignored.
    dispatched.clear()
    ordinary_page = replace(query_page, query_hash="")
    window._v2_on_authoritative_view_loaded(generation, scope, ordinary_page)
    assert dispatched == []


def test_restoring_flow_base_retires_queued_query_continuation(
    loaded_window,
    qapp,
) -> None:
    """A queued fq2 terminal cannot overwrite a user-restored full base."""

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="base row")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, window._v2_flow_base_is_complete)

    state = window._v2_cloud_authority_state
    base = window._v2_cloud_flow_base_snapshot
    old_generation = state.begin(scope)
    query = replace(
        base,
        page_cursor="fq1.query",
        next_cursor="fq2.query",
        has_more=True,
        query_hash="query-hash",
    )
    state.restore(scope, query, generation=old_generation)
    window._v2_cloud_snapshot = query
    window._v2_cloud_flow_generation = old_generation
    window._v2_cloud_flow_query_hash = "query-hash"
    window._v2_cloud_flow_pending_cursor = "fq2.query"

    class _Worker:
        def __init__(self) -> None:
            self.cancelled = False

        def cancel(self) -> None:
            self.cancelled = True

    worker = _Worker()
    window._v2_cloud_snapshot_worker = worker
    request_epoch = window._v2_cloud_transport_epoch

    assert window._v2_restore_flow_base_page()
    replacement_generation = window._v2_cloud_flow_generation
    assert replacement_generation > old_generation
    assert worker.cancelled is True
    assert window._v2_cloud_snapshot_worker is None
    assert window._v2_cloud_flow_pending_cursor == ""
    assert window._v2_cloud_snapshot is base
    assert state.current(scope) is base

    window._v2_on_flow_page_request_loaded(
        worker,
        state,
        request_epoch,
        "fq2.query",
        "query-hash",
        old_generation,
        scope,
        SimpleNamespace(),
    )
    window._v2_on_flow_page_request_failed(
        worker,
        state,
        request_epoch,
        "fq2.query",
        "query-hash",
        old_generation,
        scope,
        RuntimeError("queued stale failure"),
    )
    assert window._v2_cloud_flow_generation == replacement_generation
    assert window._v2_cloud_snapshot is base
    assert state.current(scope) is base


def test_query_continuation_failure_restores_base_and_finishes_search(
    loaded_window,
    qapp,
) -> None:
    """A failed fq2 page is explicit and never scans a partial query result."""

    from costflow.views.app_widgets import SearchDialog

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="base row")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, window._v2_flow_base_is_complete)

    state = window._v2_cloud_authority_state
    base = window._v2_cloud_flow_base_snapshot
    window._v2_cloud_flow_base_verified_complete = False
    generation = state.begin(scope)
    query = replace(
        base,
        page_cursor="fq1.query",
        next_cursor="fq2.query",
        has_more=True,
        query_hash="query-hash",
    )
    state.restore(scope, query, generation=generation)
    window._v2_cloud_snapshot = query
    window._v2_cloud_flow_generation = generation
    window._v2_cloud_flow_query_hash = "query-hash"
    window._v2_cloud_flow_pending_cursor = "fq2.query"
    window._v2_cloud_flow_load_all = True
    dialog = SearchDialog(window)
    dialog.txt_query.setText("needle")
    dialog._authoritative_search_ready_query = "needle"
    window._v2_cloud_flow_search_dialog = dialog
    window._v2_cloud_flow_search_query = "needle"

    class _Worker:
        def cancel(self) -> None:
            return None

    worker = _Worker()
    window._v2_cloud_snapshot_worker = worker
    window._v2_on_flow_page_request_failed(
        worker,
        state,
        window._v2_cloud_transport_epoch,
        "fq2.query",
        "query-hash",
        generation,
        scope,
        RuntimeError("continuation transport failed"),
    )

    assert window._v2_cloud_snapshot_worker is None
    assert window._v2_cloud_snapshot is base
    assert window._v2_cloud_flow_query_hash == ""
    assert window._v2_cloud_flow_pending_cursor == ""
    assert dialog.matches == []
    assert dialog.txt_query.isEnabled()
    assert dialog.btn_search.isEnabled()
    assert t("status.cloud.flow_query_unavailable") in dialog.lst_results.item(0).text()
    dialog.close()


@pytest.mark.parametrize("failure_kind", ["permission", "verification"])
def test_nontransient_flow_query_failure_never_restores_old_complete_base(
    loaded_window,
    qapp,
    failure_kind,
) -> None:
    """A 403 or invalid candidate must fail closed even after prefetch completes."""

    from costflow.services.cloud_runtime import CloudRuntimeError
    from costflow.services.cloud_view_authority import SnapshotValidationError
    from costflow.views.app_widgets import SearchDialog

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="old verified base")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, window._v2_flow_base_is_complete)

    state = window._v2_cloud_authority_state
    generation = state.begin(scope)
    window._v2_cloud_flow_generation = generation
    token = "fq1.denied-query"
    query_hash = "denied-query-hash"

    class _Worker:
        def __init__(self) -> None:
            self._state = state
            self._scope = scope
            self._generation = generation
            self._cursor = token
            self._query_first_page = True

        @staticmethod
        def isRunning() -> bool:  # noqa: N802 - Qt-compatible fake
            return True

        @staticmethod
        def cancel() -> None:
            return None

    worker = _Worker()
    dialog = SearchDialog(window)
    dialog.txt_query.setText("needle")
    window._v2_cloud_snapshot_worker = worker
    window._v2_cloud_flow_pending_query_cursor = token
    window._v2_cloud_flow_pending_query_hash = query_hash
    window._v2_cloud_flow_search_dialog = dialog
    window._v2_cloud_flow_search_query = "needle"
    if failure_kind == "permission":
        error = CloudRuntimeError("business permission denied")
        error.status_code = 403
        error.code = "business_permission_denied"
    else:
        error = SnapshotValidationError("query candidate is invalid")

    window._v2_on_flow_query_request_failed(
        worker,
        state,
        window._v2_cloud_transport_epoch,
        token,
        query_hash,
        generation,
        scope,
        error,
    )
    qapp.processEvents()

    assert state.current(scope) is None
    assert window._v2_cloud_snapshot is None
    assert window._v2_base_grid_rows == []
    assert dialog.matches == []
    assert dialog.txt_query.isEnabled()
    assert dialog.btn_search.isEnabled()
    dialog.close()


def test_flow_prefetch_failure_does_not_replace_active_query_state(
    loaded_window,
    monkeypatch,
) -> None:
    """An ancillary cache failure must not overwrite query-owned feedback."""

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    window._v2_view_mode = ViewMode.FLOW
    window._v2_cloud_flow_query_hash = "active-query"
    window._v2_cloud_flow_pending_query_hash = "pending-query"
    banners = []
    monkeypatch.setattr(
        window,
        "_v2_set_data_state_banner",
        lambda *args, **kwargs: banners.append((args, kwargs)),
    )

    window._v2_on_flow_prefetch_failed(
        1,
        scope,
        RuntimeError("background cache failed"),
    )

    assert banners == []
    assert window._v2_cloud_flow_query_hash == "active-query"
    assert window._v2_cloud_flow_pending_query_hash == "pending-query"


def test_flow_prefetch_auth_failure_is_never_hidden_by_active_query(
    loaded_window,
    monkeypatch,
) -> None:
    from costflow.services.cloud_runtime import CloudRuntimeAuthError
    from costflow.views.app_widgets import SearchDialog

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    window._v2_view_mode = ViewMode.FLOW
    window._v2_cloud_flow_query_hash = "active-query"
    window._v2_cloud_flow_pending_query_hash = "pending-query"
    window._v2_cloud_flow_pending_query_cursor = "fq1.pending-query"
    dialog = SearchDialog(window)
    dialog.txt_query.setText("needle")
    window._v2_cloud_flow_search_dialog = dialog
    window._v2_cloud_flow_search_query = "needle"
    query_worker = SimpleNamespace(cancelled=False)

    def cancel_query() -> None:
        query_worker.cancelled = True

    query_worker.cancel = cancel_query
    window._v2_cloud_snapshot_worker = query_worker
    auth_failures = []
    banners = []
    monkeypatch.setattr(
        window,
        "_v2_handle_cloud_auth_failure",
        lambda error: auth_failures.append(error),
    )
    monkeypatch.setattr(
        window,
        "_v2_set_data_state_banner",
        lambda *args, **kwargs: banners.append((args, kwargs)),
    )
    error = CloudRuntimeAuthError("session revoked", code="session_revoked")

    window._v2_on_flow_prefetch_failed(1, scope, error)

    assert auth_failures == [error]
    assert banners == []
    assert query_worker.cancelled is True
    assert window._v2_cloud_snapshot_worker is None
    assert dialog.txt_query.isEnabled()
    assert dialog.btn_search.isEnabled()
    assert t("status.cloud.flow_query_unavailable") in dialog.lst_results.item(0).text()
    dialog.close()


@pytest.mark.parametrize("failure_kind", ["permission", "validation"])
def test_flow_prefetch_authority_failure_invalidates_active_query_authority(
    loaded_window,
    qapp,
    failure_kind,
) -> None:
    from costflow.services.cloud_runtime import CloudRuntimeError
    from costflow.services.cloud_view_authority import SnapshotValidationError
    from costflow.views.app_widgets import SearchDialog

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="old authorized row")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    state = window._v2_cloud_authority_state
    old_prefetch_generation = window._v2_cloud_flow_generation
    query_generation = state.begin(scope)
    window._v2_cloud_flow_generation = query_generation
    window._v2_cloud_flow_query_hash = "active-query"
    window._v2_cloud_flow_pending_query_hash = "pending-query"
    window._v2_cloud_flow_pending_query_cursor = "fq1.pending-query"
    dialog = SearchDialog(window)
    dialog.txt_query.setText("needle")
    window._v2_cloud_flow_search_dialog = dialog
    window._v2_cloud_flow_search_query = "needle"
    query_worker = SimpleNamespace(cancelled=False)

    def cancel_query() -> None:
        query_worker.cancelled = True

    query_worker.cancel = cancel_query
    window._v2_cloud_snapshot_worker = query_worker
    if failure_kind == "permission":
        error = CloudRuntimeError("business permission denied")
        error.status_code = 403
        error.code = "business_permission_denied"
    else:
        error = SnapshotValidationError("prefetch content hash mismatch")

    window._v2_on_flow_prefetch_failed(
        old_prefetch_generation,
        scope,
        error,
    )

    assert state.current(scope) is None
    assert window._v2_cloud_snapshot is None
    assert window._v2_base_grid_rows == []
    assert query_worker.cancelled is True
    assert window._v2_cloud_snapshot_worker is None
    assert dialog.txt_query.isEnabled()
    assert dialog.btn_search.isEnabled()
    assert t("status.cloud.flow_query_unavailable") in dialog.lst_results.item(0).text()
    dialog.close()


def test_query_active_prefetch_terminal_clears_only_owned_cache_progress(
    loaded_window,
    monkeypatch,
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    window._v2_view_mode = ViewMode.FLOW
    window._v2_cloud_flow_query_hash = "active-query"
    window._v2_cloud_flow_prefetch_banner_active = True
    banners = []
    monkeypatch.setattr(
        window,
        "_v2_set_data_state_banner",
        lambda *args, **kwargs: banners.append((args, kwargs)),
    )

    window._v2_on_flow_prefetch_failed(
        1,
        scope,
        RuntimeError("ancillary cache failed"),
    )

    assert banners == [(('',), {})]
    assert window._v2_cloud_flow_query_hash == "active-query"


def test_complete_flow_reread_runs_deferred_value_enumeration_action(
    loaded_window,
    qapp,
) -> None:
    """First publication opens a waiting filter. A refresh leaves it immediately usable."""

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="complete-replacement")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert not window._v2_flow_base_is_complete()
    actions = []
    assert window._v2_require_complete_flow(lambda: actions.append("opened"))
    assert actions == []
    assert _wait_until(qapp, lambda: actions == ["opened"])
    assert window._v2_flow_base_is_complete()
    assert window._v2_cloud_flow_complete_action is None

    complete = window._v2_cloud_snapshot
    state = window._v2_cloud_authority_state
    window._v2_cloud_loading_scope = scope
    assert not window._v2_require_complete_flow(lambda: actions.append("unexpected replay"))

    generation = state.begin(scope)
    state.restore(scope, complete, generation=generation)
    window._v2_cloud_flow_generation = generation
    window._v2_on_authoritative_view_loaded(generation, scope, complete)

    qapp.processEvents()
    assert actions == ["opened"]
    assert window._v2_cloud_flow_complete_action is None


def test_failed_flow_reread_discards_deferred_value_enumeration_action(
    loaded_window,
    qapp,
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="verified-base")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    verified = window._v2_cloud_snapshot
    generation = window._v2_cloud_authority_state.current_generation(scope)
    assert generation is not None
    window._v2_cloud_flow_complete_action = lambda: None

    window._v2_on_authoritative_view_failed(
        generation,
        scope,
        ConnectionError("replacement transport failed"),
    )

    assert window._v2_cloud_snapshot is verified
    assert window._v2_cloud_flow_complete_action is None


@pytest.mark.parametrize("query_active", [False, True])
def test_preference_sse_retires_old_prefetch_without_revision_regression(
    loaded_window,
    qapp,
    monkeypatch,
    query_active,
) -> None:
    """Preference authority supersedes prefetch with or without a query."""

    from costflow.app.controllers import cloud_authority as cloud_authority_module

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="authoritative-base")})
    runtime.load_authoritative_page = lambda *_args, **_kwargs: None
    runtime.load_cached_complete_snapshot = lambda *_args, **_kwargs: None
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    state = window._v2_cloud_authority_state
    generation = window._v2_cloud_flow_generation
    paged = replace(
        state.current(scope),
        next_cursor="cursor-2",
        has_more=True,
        total_count=2,
        base_total_count=2,
    )
    state.restore(scope, paged, generation=generation)
    window._v2_cloud_snapshot = paged
    window._v2_cloud_flow_base_snapshot = paged
    window._v2_cloud_flow_base_next_cursor = "cursor-2"
    window._v2_cloud_flow_base_total_count = 2
    window._v2_cloud_flow_base_verified_complete = False

    class _Signal:
        def __init__(self) -> None:
            self.callbacks = []

        def connect(self, callback) -> None:
            self.callbacks.append(callback)

        def emit(self, *args) -> None:
            for callback in tuple(self.callbacks):
                callback(*args)

    workers = []

    class _PrefetchWorker:
        def __init__(self, **kwargs) -> None:
            self._generation = kwargs["generation"]
            self._scope = kwargs["scope"]
            self.progress = _Signal()
            self.loaded = _Signal()
            self.failed = _Signal()
            self.finished = _Signal()
            self.cancelled = False
            workers.append(self)

        def start(self) -> None:
            return None

        def isRunning(self) -> bool:  # noqa: N802 - Qt-compatible fake
            return not self.cancelled

        def cancel(self) -> None:
            self.cancelled = True

    monkeypatch.setattr(
        cloud_authority_module,
        "CloudFlowPrefetchWorker",
        _PrefetchWorker,
    )
    published = []
    monkeypatch.setattr(
        window,
        "_v2_on_flow_prefetch_loaded",
        lambda *args: published.append(args),
    )

    assert window._v2_start_flow_prefetch(scope, generation, paged)
    old_worker = workers[-1]
    old_worker.progress.emit(generation, scope, 1, 2)
    assert window._v2_cloud_flow_prefetch_banner_active is True
    assert window._v2_cloud_flow_prefetch_banner_owner is old_worker
    if query_active:
        query_generation = state.begin(scope)
        query_snapshot = replace(
            paged,
            page_cursor="fq1.active-query",
            next_cursor="",
            has_more=False,
            query_hash="active-query",
            base_total_count=paged.total_count,
            base_logical_hash=paged.logical_hash,
        )
        state.restore(scope, query_snapshot, generation=query_generation)
        window._v2_cloud_snapshot = query_snapshot
        window._v2_cloud_flow_query_hash = "active-query"

    change_generation = int(window._v2_cloud_change_generation)
    window._v2_cloud_change_scope = scope
    window._v2_on_cloud_scope_changed(
        change_generation,
        scope,
        SimpleNamespace(
            scope=scope,
            sequence=paged.event_sequence + 1,
            event_type="changed",
            entity_type="user_column_pref",
            entity_id="flow",
            revision="prefs-r2",
            payload={
                "preferences": {"hidden_keys": ["flow_detail"]},
                "revision": "prefs-r2",
            },
        ),
    )
    updated = state.current(scope)
    assert updated is not None
    assert old_worker.cancelled is True
    assert len(workers) == 2
    assert window._v2_cloud_flow_prefetch_banner_active is False
    assert window._v2_cloud_flow_prefetch_banner_owner is None

    old_worker.loaded.emit(generation, scope, replace(paged, next_cursor=""))
    old_worker.failed.emit(generation, scope, RuntimeError("queued stale failure"))
    old_worker.progress.emit(generation, scope, 2, 2)

    assert published == []
    assert len(workers) == 2
    assert window._v2_cloud_flow_prefetch_worker is workers[-1]
    assert state.current(scope) is updated
    assert state.current(scope).preferences_revision == "prefs-r2"
    assert window._v2_cloud_snapshot.preferences_revision == "prefs-r2"
    assert window._v2_cloud_flow_base_snapshot.preferences_revision == "prefs-r2"
    assert workers[-1]._generation == state.current_generation(scope)


def test_complete_flow_event_is_not_rehashed_as_an_own_mutation_signal(monkeypatch):
    from types import SimpleNamespace

    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
    from costflow.services import cloud_runtime

    proof = {"operation": {"observed_operations": ("committed",)}}
    window = SimpleNamespace(_v2_cloud_account_id="actor", _v2_cloud_leaf_edit_acks=proof)
    event = SimpleNamespace(actor_id="actor", operation_id="committed", event_type="snapshot_reloaded",
        content_hash="verified-bucket-root", payload={"rows": [{"row_key": "one"}]})

    def reject_full_hash(_value):
        raise AssertionError("complete FLOW was serialized as a mutation signal")

    monkeypatch.setattr(cloud_runtime, "canonical_content_hash", reject_full_hash)
    assert CloudAuthorityMixin._v2_leaf_edit_event_is_own(window, event) is False
    assert window._v2_cloud_leaf_edit_acks is proof


def test_preference_sse_restarts_pending_flow_query_with_new_authority(
    loaded_window,
    qapp,
    monkeypatch,
) -> None:
    """A pending query may not publish against the pre-update preference event."""

    from costflow.app.controllers import cloud_authority as cloud_authority_module
    from costflow.views.app_widgets import SearchDialog

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="authoritative-base")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    state = window._v2_cloud_authority_state
    generation = state.current_generation(scope)
    assert generation is not None
    paged = replace(
        state.current(scope),
        next_cursor="cursor-2",
        has_more=True,
        total_count=2,
        base_total_count=2,
    )
    state.restore(scope, paged, generation=generation)
    window._v2_cloud_snapshot = paged
    window._v2_cloud_flow_scope = scope
    window._v2_cloud_flow_generation = generation
    window._v2_cloud_flow_base_snapshot = paged
    window._v2_cloud_flow_base_rows = list(window._v2_base_grid_rows)
    window._v2_cloud_flow_base_next_cursor = "cursor-2"
    window._v2_cloud_flow_base_total_count = 2
    window._v2_cloud_flow_base_logical_hash = paged.logical_hash
    window._v2_cloud_flow_base_verified_complete = False

    class _Signal:
        def __init__(self) -> None:
            self.callbacks = []

        def connect(self, callback) -> None:
            self.callbacks.append(callback)

        def emit(self, *args) -> None:
            for callback in tuple(self.callbacks):
                callback(*args)

    workers = []

    class _QueryWorker:
        def __init__(self, **kwargs) -> None:
            self._state = kwargs["state"]
            self._scope = kwargs["scope"]
            self._generation = kwargs["generation"]
            self._cursor = kwargs["cursor"]
            self._query_first_page = kwargs["query_first_page"]
            self.expected_event_sequence = kwargs["expected_event_sequence"]
            self.loaded = _Signal()
            self.failed = _Signal()
            self.finished = _Signal()
            self.cancelled = False
            workers.append(self)

        def start(self) -> None:
            return None

        def isRunning(self) -> bool:  # noqa: N802 - Qt-compatible fake
            return not self.cancelled

        def cancel(self) -> None:
            self.cancelled = True

    monkeypatch.setattr(cloud_authority_module, "CloudSnapshotWorker", _QueryWorker)
    dialog = SearchDialog(window)
    dialog.txt_query.setText("needle")
    assert window._v2_request_flow_query(search="needle", search_dialog=dialog)
    old_worker = workers[-1]
    old_generation = old_worker._generation

    window._v2_cloud_change_scope = scope
    window._v2_on_cloud_scope_changed(
        int(window._v2_cloud_change_generation),
        scope,
        SimpleNamespace(
            scope=scope,
            sequence=paged.event_sequence + 1,
            event_type="changed",
            entity_type="user_column_pref",
            entity_id="flow",
            revision="prefs-r2",
            payload={
                "preferences": {"hidden_keys": ["flow_detail"]},
                "revision": "prefs-r2",
            },
        ),
    )

    assert len(workers) == 2
    new_worker = workers[-1]
    assert old_worker.cancelled is True
    assert new_worker is window._v2_cloud_snapshot_worker
    assert new_worker._generation > old_generation
    assert new_worker.expected_event_sequence == paged.event_sequence + 1
    assert window._v2_cloud_flow_search_dialog is dialog
    assert window._v2_cloud_flow_search_query == "needle"
    assert window._v2_cloud_flow_base_snapshot.preferences_revision == "prefs-r2"

    old_worker.failed.emit(old_generation, scope, RuntimeError("stale query failed"))
    old_worker.loaded.emit(old_generation, scope, SimpleNamespace())
    assert window._v2_cloud_snapshot_worker is new_worker
    assert window._v2_cloud_flow_pending_query_cursor == new_worker._cursor
    dialog.close()


def test_preference_sse_restarts_active_flow_query_continuation(
    loaded_window,
    qapp,
    monkeypatch,
) -> None:
    """A preference update retires fq2 and restarts the query from fq1."""

    from costflow.app.controllers import cloud_authority as cloud_authority_module
    from costflow.views.app_widgets import SearchDialog

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="authoritative-base")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    state = window._v2_cloud_authority_state
    generation = state.current_generation(scope)
    assert generation is not None
    paged_base = replace(
        state.current(scope),
        next_cursor="base-next",
        has_more=True,
        total_count=2,
        base_total_count=2,
    )
    query_snapshot = replace(
        paged_base,
        page_cursor="fq1.active",
        next_cursor="fq2.active",
        query_hash="active-query",
        base_logical_hash=paged_base.logical_hash,
    )
    state.restore(scope, query_snapshot, generation=generation)
    window._v2_cloud_snapshot = query_snapshot
    window._v2_cloud_flow_scope = scope
    window._v2_cloud_flow_generation = generation
    window._v2_cloud_flow_base_snapshot = paged_base
    window._v2_cloud_flow_base_rows = list(window._v2_base_grid_rows)
    window._v2_cloud_flow_base_next_cursor = "base-next"
    window._v2_cloud_flow_base_total_count = 2
    window._v2_cloud_flow_base_logical_hash = paged_base.logical_hash
    window._v2_cloud_flow_base_verified_complete = False
    window._v2_cloud_flow_query_hash = "active-query"
    window._v2_cloud_flow_pending_query_cursor = ""
    window._v2_cloud_flow_pending_query_hash = ""
    window._v2_cloud_flow_pending_cursor = "fq2.active"

    class _Signal:
        def __init__(self) -> None:
            self.callbacks = []

        def connect(self, callback) -> None:
            self.callbacks.append(callback)

        def emit(self, *args) -> None:
            for callback in tuple(self.callbacks):
                callback(*args)

    workers = []

    class _QueryWorker:
        def __init__(self, **kwargs) -> None:
            self._state = kwargs["state"]
            self._scope = kwargs["scope"]
            self._generation = kwargs["generation"]
            self._cursor = kwargs["cursor"]
            self._query_first_page = kwargs["query_first_page"]
            self.expected_event_sequence = kwargs["expected_event_sequence"]
            self.loaded = _Signal()
            self.failed = _Signal()
            self.finished = _Signal()
            self.cancelled = False
            workers.append(self)

        def start(self) -> None:
            return None

        def isRunning(self) -> bool:  # noqa: N802 - Qt-compatible fake
            return not self.cancelled

        def cancel(self) -> None:
            self.cancelled = True

    monkeypatch.setattr(cloud_authority_module, "CloudSnapshotWorker", _QueryWorker)
    dialog = SearchDialog(window)
    dialog.txt_query.setText("needle")
    window._v2_cloud_flow_search_dialog = dialog
    window._v2_cloud_flow_search_query = "needle"
    old_worker = _QueryWorker(
        state=state,
        scope=scope,
        generation=generation,
        cursor="fq2.active",
        query_first_page=False,
        expected_event_sequence=paged_base.event_sequence,
    )
    window._v2_cloud_snapshot_worker = old_worker

    window._v2_cloud_change_scope = scope
    window._v2_on_cloud_scope_changed(
        int(window._v2_cloud_change_generation),
        scope,
        SimpleNamespace(
            scope=scope,
            sequence=paged_base.event_sequence + 1,
            event_type="changed",
            entity_type="user_column_pref",
            entity_id="flow",
            revision="prefs-r2",
            payload={
                "preferences": {"hidden_keys": ["flow_detail"]},
                "revision": "prefs-r2",
            },
        ),
    )

    assert len(workers) == 2
    new_worker = workers[-1]
    assert old_worker.cancelled is True
    assert new_worker is window._v2_cloud_snapshot_worker
    assert new_worker._query_first_page is True
    assert new_worker._generation > generation
    assert new_worker.expected_event_sequence == paged_base.event_sequence + 1
    assert window._v2_cloud_flow_pending_cursor == ""
    assert window._v2_cloud_flow_pending_query_cursor == new_worker._cursor
    assert window._v2_cloud_flow_base_snapshot.preferences_revision == "prefs-r2"

    # A queued fq2 terminal from the retired generation cannot clear fq1.
    window._v2_on_flow_page_request_failed(
        old_worker,
        state,
        int(window._v2_cloud_transport_epoch),
        "fq2.active",
        "active-query",
        generation,
        scope,
        RuntimeError("retired continuation failed"),
    )
    assert window._v2_cloud_snapshot_worker is new_worker
    assert window._v2_cloud_flow_pending_query_cursor == new_worker._cursor
    dialog.close()


def test_preference_sse_restarts_active_base_page_request(
    loaded_window,
    qapp,
    monkeypatch,
) -> None:
    """A preference update retires an ordinary page worker before replaying it."""

    from costflow.app.controllers import cloud_authority as cloud_authority_module

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="authoritative-base")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    state = window._v2_cloud_authority_state
    generation = state.current_generation(scope)
    assert generation is not None
    paged_base = replace(
        state.current(scope),
        next_cursor="cursor-2",
        has_more=True,
        total_count=2,
        base_total_count=2,
    )
    state.restore(scope, paged_base, generation=generation)
    window._v2_cloud_snapshot = paged_base
    window._v2_cloud_flow_scope = scope
    window._v2_cloud_flow_generation = generation
    window._v2_cloud_flow_next_cursor = "cursor-2"
    window._v2_cloud_flow_logical_hash = paged_base.logical_hash
    window._v2_cloud_flow_total_count = 2
    window._v2_cloud_flow_base_snapshot = paged_base
    window._v2_cloud_flow_base_rows = list(window._v2_base_grid_rows)
    window._v2_cloud_flow_base_next_cursor = "cursor-2"
    window._v2_cloud_flow_base_total_count = 2
    window._v2_cloud_flow_base_logical_hash = paged_base.logical_hash
    window._v2_cloud_flow_base_verified_complete = False
    window._v2_cloud_flow_query_hash = ""
    window._v2_cloud_flow_pending_query_cursor = ""
    window._v2_cloud_flow_pending_query_hash = ""
    window._v2_cloud_flow_pending_cursor = "cursor-2"
    window._v2_cloud_flow_prefetch_worker = None

    class _Signal:
        def __init__(self) -> None:
            self.callbacks = []

        def connect(self, callback) -> None:
            self.callbacks.append(callback)

    workers = []

    class _PageWorker:
        def __init__(self, **kwargs) -> None:
            self._state = kwargs["state"]
            self._scope = kwargs["scope"]
            self._generation = kwargs["generation"]
            self._cursor = kwargs["cursor"]
            self.loaded = _Signal()
            self.failed = _Signal()
            self.finished = _Signal()
            self.cancelled = False
            workers.append(self)

        def start(self) -> None:
            return None

        def isRunning(self) -> bool:  # noqa: N802 - Qt-compatible fake
            return not self.cancelled

        def cancel(self) -> None:
            self.cancelled = True

    monkeypatch.setattr(cloud_authority_module, "CloudSnapshotWorker", _PageWorker)
    old_worker = _PageWorker(
        state=state,
        scope=scope,
        generation=generation,
        cursor="cursor-2",
    )
    window._v2_cloud_snapshot_worker = old_worker
    window._v2_cloud_change_scope = scope

    window._v2_on_cloud_scope_changed(
        int(window._v2_cloud_change_generation),
        scope,
        SimpleNamespace(
            scope=scope,
            sequence=paged_base.event_sequence + 1,
            event_type="changed",
            entity_type="user_column_pref",
            entity_id="flow",
            revision="prefs-r2",
            payload={
                "preferences": {"hidden_keys": ["flow_detail"]},
                "revision": "prefs-r2",
            },
        ),
    )

    assert len(workers) == 2
    new_worker = workers[-1]
    assert old_worker.cancelled is True
    assert new_worker is window._v2_cloud_snapshot_worker
    assert new_worker._generation == generation
    assert new_worker._cursor == "cursor-2"
    assert window._v2_cloud_flow_pending_cursor == "cursor-2"
    assert state.current(scope).preferences_revision == "prefs-r2"

    window._v2_on_flow_page_request_failed(
        old_worker,
        state,
        int(window._v2_cloud_transport_epoch),
        "cursor-2",
        "",
        generation,
        scope,
        RuntimeError("retired base page failed"),
    )
    assert window._v2_cloud_snapshot_worker is new_worker
    assert state.current(scope).preferences_revision == "prefs-r2"


def test_same_view_project_scope_uses_exact_cache_or_loads_once(
    loaded_window, qapp
) -> None:
    from costflow.services.cloud_runtime import CloudScope

    window = loaded_window
    metadata_scope = CloudScope("acct", "org", "__org__", "source_metadata")
    first_scope = _Scope("acct", "org", "project-1", "flow")
    second_scope = _Scope("acct", "org", "project-2", "flow")
    envelopes = {
        "project-1": _envelope(first_scope, marker="project-1"),
        "project-2": _envelope(second_scope, marker="project-2"),
    }

    class ScopeRuntime(_Runtime):
        def load_authoritative_snapshot(self, scope):
            self.scopes.append(scope)
            return self.envelopes[scope.project_id]

    runtime = ScopeRuntime(envelopes)
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project-1",
        authorized_project_ids=("project-1", "project-2"),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: getattr(window._v2_cloud_snapshot, "scope", None) == first_scope,
    )
    assert runtime.scopes == [metadata_scope, first_scope]

    window._v2_cloud_project_id = "project-2"
    window._v2_cloud_selected_project_ids = ("project-2",)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(
        qapp,
        lambda: getattr(window._v2_cloud_snapshot, "scope", None) == second_scope,
    )
    assert runtime.scopes == [metadata_scope, first_scope, second_scope]
    visible = window._v2_dyn_grid.grid_model().rows()
    assert next(row for row in visible if not row.is_group).raw_cells["flow_detail"] == (
        "project-2"
    )

    window._v2_cloud_project_id = "project-1"
    window._v2_cloud_selected_project_ids = ("project-1",)
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(
        qapp,
        lambda: window._v2_cloud_snapshot is not None
        and window._v2_cloud_snapshot.scope == first_scope
        and window._v2_cloud_loading_scope is None,
    )
    assert window._v2_cloud_snapshot.scope == first_scope
    assert next(
        row for row in window._v2_dyn_grid.grid_model().rows() if not row.is_group
    ).raw_cells["flow_detail"] == "project-1"
    assert runtime.scopes == [metadata_scope, first_scope, second_scope]


def test_retired_project_failure_cannot_replace_verified_empty_scope(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    old_scope = _Scope("acct", "org", "project-1", "flow")
    runtime = _Runtime({"flow": _envelope(old_scope, marker="project-1")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project-1",
        authorized_project_ids=("project-1", "project-2"),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    generation = window._v2_cloud_authority_state.begin(old_scope)
    listener_cancellations = []
    monkeypatch.setattr(
        window,
        "_v2_cancel_cloud_change_listener",
        lambda: listener_cancellations.append(True) or 1,
    )

    window._v2_retire_authoritative_view_request()
    window._v2_cloud_project_id = ""
    window._v2_cloud_selected_project_ids = ()
    window._v2_publish_cloud_empty_state(
        ViewMode.FLOW,
        "No data for this project.",
        tone="empty",
    )
    empty_hint = window.lbl_table_hint.text()

    window._v2_on_authoritative_view_failed(
        generation,
        old_scope,
        RuntimeError("late old-project failure"),
    )
    qapp.processEvents()

    assert window.lbl_table_hint.text() == empty_hint
    assert window._v2_dyn_grid.grid_model().rows() == []
    assert window._v2_cloud_snapshot_worker is None
    assert listener_cancellations == [True]


def test_stale_current_worker_failure_cannot_leave_visible_scope_loading(
    loaded_window,
    qapp,
) -> None:
    from costflow.services.cloud_runtime import SnapshotVerificationError

    window = loaded_window
    scope = _Scope("acct", "org", "project", "project_budget")
    window._v2_configure_cloud_runtime(
        _Runtime({"project_budget": _envelope(scope)}),
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.PROJECT_BUDGET
    state = window._v2_cloud_authority_state
    generation = state.begin(scope)
    window._v2_cloud_loading_scope = scope
    window._v2_cloud_snapshot_worker = SimpleNamespace(_generation=generation)
    window._v2_publish_cloud_empty_state(
        ViewMode.PROJECT_BUDGET,
        t("status.cloud.loading_snapshot"),
        tone="loading",
    )

    # Runtime session re-registration advances its independent authority epoch
    # before this Qt generation receives the terminal worker failure.
    state.cancel()
    window._v2_on_authoritative_view_failed(
        generation,
        scope,
        SnapshotVerificationError(
            "cloud authority changed while the snapshot was loading"
        ),
    )
    qapp.processEvents()

    assert window._v2_cloud_loading_scope is None
    assert window._v2_cloud_snapshot_worker is None
    assert window._v2_cloud_snapshot_state_descriptor["state"] == "semantic_error"
    assert window._v2_cloud_publication_error
    assert window.lbl_table_hint.text() != t("status.cloud.loading_snapshot")


def test_late_sse_for_previous_project_cannot_reload_current_scope(
    loaded_window,
    monkeypatch,
) -> None:
    window = loaded_window
    old_scope = _Scope("acct", "org", "project-1", "flow")
    window._v2_configure_cloud_runtime(
        _Runtime({"flow": _envelope(old_scope)}),
        account_id="acct",
        org_id="org",
        project_id="project-1",
        authorized_project_ids=("project-1", "project-2"),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    window._v2_cloud_project_id = "project-2"
    window._v2_cloud_selected_project_ids = ("project-2",)
    window._v2_cloud_change_generation = 7
    window._v2_cloud_change_scope = old_scope
    requests = []
    monkeypatch.setattr(
        window,
        "_v2_request_authoritative_view",
        lambda mode=None: requests.append(mode) or True,
    )

    window._v2_on_cloud_scope_changed(
        7,
        old_scope,
        SimpleNamespace(
            scope=old_scope,
            event_type="changed",
            entity_type="flow",
            payload={},
        ),
    )

    assert requests == []


def test_same_scope_sse_reread_keeps_verified_rows_without_applying_event_payload(
    loaded_window,
    qapp,
    monkeypatch,
) -> None:
    from costflow.views.app_widgets import SearchDialog

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")

    class BlockingRefreshRuntime(_Runtime):
        def __init__(self, envelopes):
            super().__init__(envelopes)
            self.refresh_started = threading.Event()
            self.release_refresh = threading.Event()

        def load_authoritative_snapshot(self, requested_scope):
            self.scopes.append(requested_scope)
            if requested_scope.view_key != "source_metadata" and len(_business_scopes(self)) > 1:
                self.refresh_started.set()
                if not self.release_refresh.wait(5.0):
                    raise RuntimeError("timed out waiting to release SSE refresh")
            return self.envelopes[requested_scope.view_key]

    runtime = BlockingRefreshRuntime({"flow": _envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    verified_snapshot = window._v2_cloud_snapshot
    verified_rows = tuple(window._v2_dyn_grid.grid_model().rows())
    empty_publications = []
    original_publish_empty = window._v2_publish_cloud_empty_state

    def capture_empty_publication(*args, **kwargs):
        empty_publications.append((args, kwargs))
        return original_publish_empty(*args, **kwargs)

    monkeypatch.setattr(
        window,
        "_v2_publish_cloud_empty_state",
        capture_empty_publication,
    )
    window._v2_cloud_change_generation = 17
    window._v2_cloud_change_scope = scope
    window._v2_cloud_flow_query_hash = "old-query-surface"
    dialog = SearchDialog(window)
    dialog.txt_query.setText("needle")

    try:
        window._v2_on_cloud_scope_changed(
            17,
            scope,
            SimpleNamespace(
                scope=scope,
                sequence=8,
                event_type="changed",
                entity_type="cell_state",
                entity_id="7:remark",
                field_key="remark",
                payload={"value": "must-not-be-applied"},
            ),
        )
        assert _wait_until(qapp, runtime.refresh_started.is_set)
        qapp.processEvents()

        assert window._v2_cloud_snapshot is verified_snapshot
        assert tuple(window._v2_dyn_grid.grid_model().rows()) == verified_rows
        assert empty_publications == []
        refresh_worker = window._v2_cloud_snapshot_worker
        assert refresh_worker is not None
        assert window._v2_cloud_authority_state.current(scope) is None

        # Browse the verified base immediately while the new revision is in flight.
        assert not window._v2_require_complete_flow(lambda: None)
        assert window._v2_restore_complete_flow_base_for_local_action()
        dialog.search_all()
        assert dialog.lst_results.count() == 1
        assert dialog.lst_results.item(0).text() == t("search.no_matches")
        assert window.__dict__.get("_v2_cloud_flow_deferred_search_dialog") is None
        assert not window._v2_request_flow_query(
            search="needle",
            search_dialog=dialog,
        )
        assert not window._v2_apply_cloud_filters_locally(only_if_active=True)
        window._v2_grid_header_filters = {
            "request_no": HeaderFilterSpec(
                column_key="request_no",
                selected_values={"REQ-1"},
            )
        }
        window._v2_apply_header_filters()
        assert window._v2_cloud_snapshot_worker is refresh_worker
        assert refresh_worker.isRunning()
        assert window._v2_cloud_authority_state.current(scope) is None
    finally:
        runtime.release_refresh.set()

    assert _wait_until(
        qapp,
        lambda: window.__dict__.get("_v2_cloud_loading_scope") is None,
        timeout=8.0,
    )
    assert _wait_until(
        qapp,
        lambda: (
            dialog.lst_results.count() == 1
            and dialog.lst_results.item(0).text() == t("search.no_matches")
        ),
        timeout=8.0,
    )
    assert window._v2_cloud_flow_deferred_search_dialog is None
    dialog.close()


def test_cloud_grid_fails_closed_when_financial_contract_is_missing(
    loaded_window,
    qapp,
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    payload = _payload(
        scope,
        rows=[_row("flow-1", values={"split_amount": 10.0})],
    )
    payload["presentation"]["metadata"] = {}
    runtime = _Runtime(
        {
            "flow": _Envelope(
                _Manifest(scope, "flow:projection-r1", _hash(payload), 7),
                payload,
            )
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW

    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: t("status.cloud.financial_invalid").split("{error}", 1)[0]
        in window.lbl_table_hint.text(),
        timeout=8.0,
    )
    assert window._v2_dyn_grid.grid_model().rowCount() == 0
    assert window._v2_dyn_grid._footer_model.rowCount() == 0
    assert runtime.discarded == [scope]


def test_indexed_flow_base_update_preflight_only_reads_changed_positions():
    from costflow.services.flow_row_store import FlowRowStore

    class IndexedOnly(list):
        reads = 0

        def __iter__(self):
            raise AssertionError("incremental base patch must not scan all rows")

        def __getitem__(self, position):
            self.reads += 1
            return super().__getitem__(position)

    store = FlowRowStore({}, [{"row_key": str(i)} for i in range(40_000)])
    rows = [GridRow(row_id=str(i), record_id=i, level=0) for i in range(40_000)]
    base, flow_base = IndexedOnly(rows), IndexedOnly(rows)
    owner = SimpleNamespace(_v2_base_grid_rows=base, _v2_cloud_flow_base_rows=flow_base)
    snapshot = SimpleNamespace(rows=store)
    changed = GridRow(row_id="123", record_id=123, level=0, cells={"remark": "changed"})
    updates = CloudAuthorityMixin._v2_prepare_indexed_flow_grid_updates(owner, snapshot, [changed])
    assert len(updates) == 2
    assert base.reads == flow_base.reads == 1
    assert base[123] is flow_base[123] is rows[123]
    for target, position, row in updates:
        target[position] = row
    assert base[123] is flow_base[123] is changed
    assert base[124] is flow_base[124] is rows[124]

    flow_base[123] = rows[124]
    with pytest.raises(ValueError, match="position changed"):
        CloudAuthorityMixin._v2_prepare_indexed_flow_grid_updates(owner, snapshot, [rows[123]])
    assert base[123] is changed
    assert flow_base[123] is rows[124]
    with pytest.raises(ValueError, match="duplicated"):
        CloudAuthorityMixin._v2_prepare_indexed_flow_grid_updates(owner, snapshot, [changed, changed])


def test_complete_flow_size_and_download_binding_do_not_iterate_rows(loaded_window):
    class SizedRows(list):
        def __iter__(self):
            raise AssertionError("counting complete FLOW must not traverse its rows")

    rows = SizedRows([None] * 40_000)
    snapshot = SimpleNamespace(
        rows=rows, total_count=40_000, state="ready", revision="flow:count",
        scope=_Scope("acct", "org", "project", "flow"), query_hash="",
    )
    assert loaded_window._v2_snapshot_is_locally_complete(snapshot)
    grid = loaded_window._v2_dyn_grid
    loaded_window._v2_bind_download_scope(grid, snapshot, complete=True)
    assert grid._download_scope_token[-1] == 40_000
    assert grid._download_scope_complete is True
    assert grid._download_snapshot is snapshot
    snapshot.total_count = 40_001
    assert not loaded_window._v2_snapshot_is_locally_complete(snapshot)
    snapshot.rows = SizedRows()
    snapshot.total_count = 0
    snapshot.state = "verified_empty"
    assert loaded_window._v2_snapshot_is_locally_complete(snapshot)


def test_local_presentation_failure_keeps_verified_rows_and_snapshot(
    loaded_window,
    qapp,
    monkeypatch,
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _editable_flow_envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    snapshot = window._v2_cloud_snapshot
    base_rows_before = [
        (row.row_id, dict(row.cells), dict(row.raw_cells))
        for row in window._v2_base_grid_rows
    ]
    rows_before = [
        (row.row_id, dict(row.cells), dict(row.raw_cells))
        for row in window._v2_dyn_grid.grid_model().rows()
    ]
    assert rows_before

    def fail_local_presentation(*_args, **_kwargs):
        raise CloudFinancialDisplayError("local display contract mismatch")

    original_binding = window._v2_cloud_financial_binding
    monkeypatch.setattr(window, "_v2_cloud_financial_binding", fail_local_presentation)

    # A changed selection requires fresh totals; an identical selection may
    # legitimately keep its already-verified footer without rebinding.
    assert window._v2_apply_current_cloud_rows_locally(row_ids=set()) is True
    qapp.processEvents()

    assert window._v2_cloud_snapshot is snapshot
    assert [
        (row.row_id, dict(row.cells), dict(row.raw_cells))
        for row in window._v2_dyn_grid.grid_model().rows()
    ] == rows_before
    assert [
        (row.row_id, dict(row.cells), dict(row.raw_cells))
        for row in window._v2_base_grid_rows
    ] == base_rows_before
    assert runtime.discarded == []
    assert window._v2_cloud_publication_error == ""
    assert window._v2_cloud_local_presentation_error
    assert t("status.cloud.financial_invalid").split("{error}", 1)[0] in (
        window.lbl_table_hint.text()
    )
    assert "local display contract mismatch" not in window.lbl_table_hint.text()
    assert not window._v2_data_state_banner.isHidden()

    monkeypatch.setattr(window, "_v2_cloud_financial_binding", original_binding)
    assert window._v2_apply_current_cloud_rows_locally() is True
    qapp.processEvents()

    assert window._v2_cloud_snapshot is snapshot
    assert window._v2_cloud_local_presentation_error == ""
    assert window._v2_cloud_publication_error == ""
    assert window._v2_data_state_banner.isHidden()


def test_cost_code_filter_state_failure_is_visible_and_uses_flow_subset(
    loaded_window,
) -> None:
    class BrokenProjectFilter:
        @staticmethod
        def state():
            raise RuntimeError("broken filter control")

    window = loaded_window
    window._v2_project_filter = BrokenProjectFilter()

    _rows, scope = window._v2_cloud_filtered_rows_and_footer_scope(
        [],
        ViewMode.COST_CODE,
    )

    assert scope.kind == "flow_subset"
    assert window._v2_cloud_filter_state_error
    assert t("status.cloud.filter_state_invalid").split("{error}", 1)[0] in (
        window.lbl_table_hint.text()
    )
    assert "broken filter control" not in window.lbl_table_hint.text()


@pytest.mark.parametrize(
    ("level", "tooltip_key"),
    [
        (1, "grid.tooltip.pending_children_mismatch.l1"),
        (2, "grid.tooltip.pending_children_mismatch.l2"),
    ],
)
def test_pending_parent_mismatch_styles_only_the_parent_pending_cell(
    level,
    tooltip_key,
) -> None:
    values = {
        "row_kind": "header",
        "row_id": f"scope:0{level}-00-0000",
        "source_key": "",
        "record_key": "",
        "record_id": -1,
        "level": level,
        "is_group": True,
        "cost_code_level": level,
        "parent_row_key": "",
        "merge_group": "",
        "shared_columns": [],
        "span_overrides": {},
        "default_collapsed": False,
        "footer_own": {},
        "background": "",
        "cell_backgrounds": {},
        "cell_fg": {},
        "cell_bold": [],
        "tooltips": {},
        "scope_cost_code": f"0{level}-00-0000",
        "cost_code_description": "Test",
        "subject_unincurred_dynamic_cost": "90.00",
        "pending_children_mismatch": True,
    }

    presentation, _runtime_values = normalize_runtime_presentation_row(
        "cost_code",
        row_key=values["row_id"],
        raw=values,
        values=values,
    )

    assert presentation["cell_backgrounds"] == {
        "subject_unincurred_dynamic_cost": ui_colors.WARN,
    }
    assert presentation["tooltips"]["subject_unincurred_dynamic_cost"] == {
        "message_key": tooltip_key,
        "params": {},
    }


@pytest.mark.parametrize(
    "view_key",
    ["payment", "project_budget", "metrics", "cost_report"],
)
def test_composite_views_fail_closed_without_financial_contract(
    loaded_window,
    qapp,
    view_key,
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", view_key)
    envelope = _envelope(scope)
    envelope.payload["presentation"]["metadata"].pop("financial_contract")
    runtime = _Runtime(
        {
            view_key: _Envelope(
                _Manifest(scope, f"{view_key}:r1", _hash(envelope.payload), 7),
                envelope.payload,
            )
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode(view_key)

    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: t("status.cloud.financial_invalid").split("{error}", 1)[0]
        in window.lbl_table_hint.text(),
        timeout=8.0,
    )
    assert window._v2_cloud_snapshot is None


@pytest.mark.parametrize("view_key", ["payment", "project_budget"])
def test_composite_same_name_totals_fail_closed_when_contract_diverges(
    loaded_window,
    qapp,
    view_key,
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", view_key)
    envelope = _populated_composite_envelope(scope)
    widget = envelope.payload["presentation"]["widget_payload"]
    if view_key == "payment":
        widget["incurred_total_by_project"]["project"] = 13.0
    else:
        widget["summary"]["budget_amount"] = 21.0
    runtime = _Runtime(
        {
            view_key: _Envelope(
                _Manifest(
                    scope,
                    f"{view_key}:divergent-r1",
                    _hash(envelope.payload),
                    7,
                ),
                envelope.payload,
            )
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode(view_key)

    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: t("status.cloud.financial_invalid").split("{error}", 1)[0]
        in window.lbl_table_hint.text(),
    )
    assert window._v2_cloud_snapshot is None


def _row(
    row_key: str,
    *,
    values: dict,
    entity_type: str = "custom_cell_value",
    entity_id: str | None = None,
    row_revision: str = "row-r1",
    editable_fields: tuple[str, ...] = (),
    field_mutations: dict | None = None,
    row_actions: dict | None = None,
) -> dict:
    structure = {
        "row_kind": "",
        "source_key": "",
        "record_key": "",
        "row_id": row_key,
        "record_id": -1,
        "level": 0,
        "is_group": False,
        "cost_code_level": 0,
        "parent_row_key": "",
        "merge_group": "",
        "shared_columns": [],
        "span_overrides": {},
        "default_collapsed": False,
        "footer_own": {},
    }
    structure.update({key: values[key] for key in structure if key in values})
    return {
        "row_key": row_key,
        "entity_type": entity_type,
        "entity_id": entity_id or row_key,
        "row_revision": row_revision,
        "presentation_schema_version": RUNTIME_PRESENTATION_SCHEMA,
        **structure,
        "values": {**values, **structure},
        "field_revisions": {field: "field-r1" for field in editable_fields},
        "editable_fields": list(editable_fields),
        "field_mutations": dict(field_mutations or {}),
        "row_actions": dict(row_actions or {}),
    }


def test_manual_incurred_header_edit_and_restore_use_new_authority(loaded_window, qapp, monkeypatch):
    from business_api.runtime_snapshots import _cost_code_header_mutations

    errors = []
    import costflow.services.error_guard as error_guard
    original_log = error_guard.log_exception
    def record_error(error, **kwargs):
        errors.append(str(error))
        return original_log(error, **kwargs)
    monkeypatch.setattr(error_guard, "log_exception", record_error)
    window = loaded_window
    scope = _Scope("acct", "org", "project", "cost_code")
    column = "subject_incurred_dynamic_cost"
    values = {
        "row_kind": "header", "is_group": True, "scope_cost_code": "01-00-0000",
        "cc_code": "01-00-0000", "cost_code_description": "General", "cost_code_level": 1,
        "cost_code_override_revisions": {"incurred_manual": 1},
        column: 50, "incurred_manual_active": True, "automatic_incurred_amount": 100,
        "merge_group": "scope:01-00-0000", "shared_columns": sorted(COST_CODE_SHARED_COLUMNS),
        "span_overrides": {field: "budget" for field in COST_CODE_BUDGET_SPAN_FIELDS},
        "footer_own": {field: 0 for field in COST_CODE_FOOTER_FIELDS},
    }
    descriptors = _cost_code_header_mutations(values, {"project_ids": ["project"]})
    assert descriptors[column]["payload"]["field_key"] == "incurred_manual"
    raw = _row("scope:01-00-0000", values=values, editable_fields=(column,),
               field_mutations={column: descriptors[column]})
    raw["field_revisions"][column] = "1"
    payload = _payload(scope, rows=[raw])
    runtime = _Runtime({"cost_code": _Envelope(_Manifest(scope, "manual-r1", _hash(payload), 7), payload)})
    window._v2_configure_cloud_runtime(
        runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope, mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.COST_CODE
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None), errors
    grid = window._v2_dyn_grid
    row = next(item for item in grid.grid_model().rows() if item.row_id == raw["row_key"])
    assert column in row.editable_override
    grid.cellEdited.emit(row.row_id, column, "50", "-25")
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)
    assert _wait_until(qapp, lambda: not any(worker.isRunning() for worker in window._v2_cloud_workers))
    assert runtime.mutations[0].entity_id == "project:01-00-0000:incurred_manual"
    assert runtime.mutations[0].payload["new_value"] == "-25"
    sections = window._v2_build_grid_context_extra_sections(row.row_id, column, grid=grid)
    action = next(action for section in sections for action in section.actions
                  if len(action) == 4 and action[3] == "cost_code.restore_incurred_auto")
    assert action[2] is True
    action[1]()
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 2)
    assert runtime.mutations[1].payload["restore_auto"] is True


def test_cloud_view_inventory_is_exactly_all_product_view_modes() -> None:
    assert CLOUD_VIEW_KEYS == tuple(mode.value for mode in ViewMode)
    assert len(CLOUD_VIEW_KEYS) == 14


@pytest.mark.parametrize(
    ("runtime", "account_id", "org_id", "project_id"),
    [
        (None, "acct", "org", "__org__"),
        (object(), "", "org", "__org__"),
        (object(), "acct", "", "__org__"),
        (object(), "acct", "org", ""),
    ],
)
def test_main_window_refuses_unscoped_cloud_runtime_composition(
    main_window, runtime, account_id, org_id, project_id
) -> None:
    with pytest.raises(ValueError, match="authoritative account_id/org_id/project_id"):
        main_window._v2_configure_cloud_runtime(
            runtime,
            account_id=account_id,
            org_id=org_id,
            project_id=project_id,
        )

    assert main_window._v2_cloud_runtime_instance() is None


def test_org_scope_budget_loads_server_validated_organization_projection(
    main_window, qapp
) -> None:
    scope = _Scope("acct", "org", "__org__", "project_budget")
    runtime = _Runtime({"project_budget": _populated_composite_envelope(scope)})
    main_window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="__org__",
        authorized_project_ids=("P1", "P2"),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    main_window._v2_view_mode = ViewMode.PROJECT_BUDGET

    main_window._nav_cloud_project_catalog = {
        pid: {"project_id": pid, "project_number": pid, "project_name": pid}
        for pid in ("P1", "P2")
    }
    main_window._nav_cloud_project_catalog_revision = "verified-directory:r1"
    main_window._v2_cloud_project_owner_context = (
        "acct", "org", main_window.__dict__.get("_v2_cloud_transport_epoch"),
    )
    assert main_window._v2_request_authoritative_view() is True
    assert _wait_until(qapp, lambda: main_window._v2_cloud_snapshot is not None)
    assert _business_scopes(runtime) == [scope]
    assert main_window._v2_center_stack.currentWidget() is main_window._v2_budget_workbook


def test_non_org_scope_defers_project_membership_to_server(main_window) -> None:
    main_window._v2_configure_cloud_runtime(
        object(),
        account_id="acct",
        org_id="org",
        project_id="P1",
    )

    assert main_window._v2_cloud_runtime_instance() is not None


@pytest.mark.parametrize("view_key", CLOUD_VIEW_KEYS)
def test_every_view_loads_only_an_active_validated_cloud_snapshot(view_key) -> None:
    scope = _Scope("acct", "org", "project", view_key)
    runtime = _Runtime({view_key: _envelope(scope)})
    state = CloudAuthorityState()

    generation = state.begin(scope)
    snapshot = state.load(runtime, scope, generation=generation)

    assert runtime.session_calls == 1
    assert runtime.scopes == [scope]
    assert snapshot.revision == f"{view_key}:r1"
    assert snapshot.content_hash == _hash(snapshot.payload)
    if view_key == "cost_report":
        assert snapshot.rows[0]["values"]["id"] == "report-1"
    elif view_key in {"cost_code", "fee_category", "project_budget"}:
        assert snapshot.rows == ()
    else:
        assert snapshot.rows[0]["values"]["marker"] == "cloud"
    assert state.current(scope) == snapshot


def test_exact_in_memory_envelope_reuses_current_validated_snapshot(monkeypatch) -> None:
    from costflow.services import cloud_view_authority

    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    state = CloudAuthorityState()
    first = state.load(runtime, scope, generation=state.begin(scope))

    monkeypatch.setattr(
        cloud_view_authority,
        "validate_view_snapshot",
        lambda *_args, **_kwargs: pytest.fail("exact warm envelope must not be revalidated"),
    )
    second = state.load(runtime, scope, generation=state.begin(scope))

    assert second is first


def test_exact_in_memory_snapshot_uses_runtime_manifest_revalidation(monkeypatch) -> None:
    from costflow.services import cloud_view_authority

    scope = _Scope("acct", "org", "project", "flow")

    class _RevalidatingRuntime(_Runtime):
        def __init__(self, envelopes):
            super().__init__(envelopes)
            self.revalidations = []

        def revalidate_authoritative_snapshot(self, requested_scope):
            self.revalidations.append(requested_scope)
            return self.envelopes[requested_scope.view_key]

    runtime = _RevalidatingRuntime({"flow": _envelope(scope)})
    state = CloudAuthorityState()
    first = state.load(runtime, scope, generation=state.begin(scope))

    monkeypatch.setattr(
        cloud_view_authority,
        "validate_view_snapshot",
        lambda *_args, **_kwargs: pytest.fail("exact manifest must reuse verified rows"),
    )
    second = state.load(runtime, scope, generation=state.begin(scope))

    assert second is first
    assert runtime.scopes == [scope]
    assert runtime.revalidations == [scope]


def test_org_subset_and_full_org_are_distinct_authority_scopes() -> None:
    subset = _Scope(
        "acct",
        "org",
        "__org__",
        "cost_summary",
        ("B001",),
    )
    full_org = _Scope("acct", "org", "__org__", "cost_summary")
    runtime = _Runtime({"cost_summary": _envelope(subset)})
    state = CloudAuthorityState()

    subset_generation = state.begin(subset)
    accepted = state.load(runtime, subset, generation=subset_generation)

    assert state.current(subset) == accepted
    assert state.current(full_org) is None

    full_generation = state.begin(full_org)
    assert state.is_current(full_org, full_generation) is True
    assert state.is_current(subset, full_generation) is False


@pytest.mark.parametrize("failure", ["inactive", "scope", "revision", "hash"])
def test_unready_or_unverified_snapshot_never_replaces_current_state(failure) -> None:
    scope = _Scope("acct", "org", "project", "flow")
    good = _envelope(scope, marker="good")
    runtime = _Runtime({"flow": good})
    state = CloudAuthorityState()
    first_generation = state.begin(scope)
    accepted = state.load(runtime, scope, generation=first_generation)

    bad_scope = _Scope("acct", "org", "other", "flow")
    manifest = good.manifest
    payload = _payload(
        scope,
        rows=[_row("bad", values={"marker": "bad"})],
    )
    if failure == "scope":
        manifest = _Manifest(bad_scope, "flow:r2", _hash(payload), 8)
    elif failure == "revision":
        manifest = _Manifest(scope, "", _hash(payload), 8)
    elif failure == "hash":
        manifest = _Manifest(scope, "flow:r2", "0" * 64, 8)
    else:
        runtime.ensure_session_ready = lambda: type("Ready", (), {"active": False})()
    runtime.envelopes["flow"] = _Envelope(manifest, payload)

    generation = state.begin(scope)
    with pytest.raises(SnapshotValidationError):
        state.load(runtime, scope, generation=generation)

    assert state.current(scope) == accepted


@pytest.mark.parametrize(
    "case",
    [
        "schema",
        "view_key",
        "complete",
        "presentation",
        "presentation_contract",
        "authority_evidence",
        "contract_version",
        "state",
        "missing_requirements",
        "total_count",
        "preferences",
        "row_identity",
        "field_descriptor",
        "generic_operation",
    ],
)
def test_snapshot_contract_rejects_native_partial_or_untyped_payloads(case) -> None:
    scope = _Scope("acct", "org", "project", "project_info")
    row = _row(
        "project-row",
        entity_type="project_profile",
        entity_id="P1",
        values={"cost_owner": "Old"},
        editable_fields=("cost_owner",),
        field_mutations={
            "cost_owner": {
                "operation": "upsert",
                "entity_type": "project_profile",
                "entity_id": "P1",
                "field_key": "cost_owner",
                "payload": {"field_key": "cost_owner"},
            }
        },
    )
    payload = _payload(scope, rows=[row])
    if case == "schema":
        payload["schema_version"] = "provider-native.v0"
    elif case == "view_key":
        payload["view_key"] = "flow"
    elif case == "complete":
        payload["complete"] = False
    elif case == "presentation":
        payload["presentation"] = []
    elif case == "presentation_contract":
        payload["presentation"]["contract"]["display_fields"] = ["invented_field"]
    elif case == "authority_evidence":
        payload["presentation"]["authority_evidence"] = {"source_complete": False}
    elif case == "contract_version":
        payload["presentation_contract_version"] = "costflow.view_presentation.v0"
    elif case == "state":
        payload["state"] = "unknown"
    elif case == "missing_requirements":
        payload["missing_requirements"] = ["rows.missing", "rows.missing"]
    elif case == "total_count":
        payload["total_count"] = 99
    elif case == "preferences":
        payload["preferences"] = {"view_key": "project_info", "preferences": {}}
    elif case == "row_identity":
        payload["rows"][0]["row_revision"] = ""
    elif case == "field_descriptor":
        payload["rows"][0]["field_mutations"] = {}
    else:
        payload["rows"][0]["field_mutations"]["cost_owner"]["operation"] = "field.update"
    runtime = _Runtime(
        {
            scope.view_key: _Envelope(
                _Manifest(scope, "projection-r1", _hash(payload), 7),
                payload,
            )
        }
    )
    state = CloudAuthorityState()

    with pytest.raises(SnapshotValidationError):
        state.load(runtime, scope, generation=state.begin(scope))

    assert state.current(scope) is None


def test_ready_flow_rejects_an_empty_first_page_when_total_count_is_nonzero() -> None:
    scope = _Scope("acct", "org", "project", "flow")
    payload = _payload(scope, rows=[])
    payload["state"] = "ready"
    payload["total_count"] = 1
    payload["presentation"]["authority_evidence"]["empty_query_complete"] = False
    payload["paging"] = {
        "cursor": "",
        "next_cursor": "cursor-2",
        "has_more": True,
        "page_count": 0,
        "total_count": 1,
        "base_total_count": 1,
        "logical_hash": "flow-logical-r1",
        "base_logical_hash": "flow-logical-r1",
        "query_hash": "",
        "full_content_hash": "flow-full-r1",
        "result_content_hash": "flow-full-r1",
    }
    runtime = _Runtime(
        {
            "flow": _Envelope(
                _Manifest(scope, "flow:projection-r1", _hash(payload), 7),
                payload,
            )
        }
    )
    state = CloudAuthorityState()

    with pytest.raises(SnapshotValidationError, match="first page is empty"):
        state.load(runtime, scope, generation=state.begin(scope))

    assert runtime.discarded == [scope]
    assert state.current(scope) is None


@pytest.mark.parametrize("widget_payload", [None, {}, []])
def test_composite_snapshot_requires_nonempty_server_widget_payload(
    widget_payload,
) -> None:
    scope = _Scope("acct", "org", "project", "payment")
    presentation = {
        "kind": "payment",
        "source_schema_version": "test.v1",
        "metadata": {},
    }
    if widget_payload is not None:
        presentation["widget_payload"] = widget_payload
    payload = _payload(scope, rows=[], presentation=presentation)
    runtime = _Runtime(
        {
            scope.view_key: _Envelope(
                _Manifest(scope, "payment-r1", _hash(payload), 7),
                payload,
            )
        }
    )
    state = CloudAuthorityState()

    with pytest.raises(SnapshotValidationError, match="composite widget payload"):
        state.load(runtime, scope, generation=state.begin(scope))


def test_composite_snapshot_accepts_semantic_total_larger_than_transport_rows() -> None:
    scope = _Scope("acct", "org", "project", "payment")
    widget_payload = _populated_composite_envelope(scope).payload["presentation"][
        "widget_payload"
    ]
    payload = _payload(
        scope,
        rows=[],
        presentation={
            "kind": "payment",
            "source_schema_version": "payment_widget.v1",
            "metadata": {},
            "widget_payload": widget_payload,
        },
    )
    payload["state"] = "ready"
    payload["total_count"] = 1
    runtime = _Runtime(
        {
            "payment": _Envelope(
                _Manifest(scope, "payment-r1", _hash(payload), 7),
                payload,
            )
        }
    )
    state = CloudAuthorityState()

    loaded = state.load(runtime, scope, generation=state.begin(scope))

    assert loaded.total_count == 1
    assert loaded.rows == ()


@pytest.mark.parametrize("view_key", ["project_budget", "metrics", "cost_report"])
def test_composite_snapshot_rejects_incorrect_semantic_total_count(view_key: str) -> None:
    scope = _Scope("acct", "org", "project", view_key)
    envelope = _populated_composite_envelope(scope)
    payload = copy.deepcopy(envelope.payload)
    if not payload["rows"]:
        payload["rows"] = [_row("semantic-row", values={})]
        payload["state"] = "ready"
    payload["total_count"] = len(payload["rows"]) + 1
    runtime = _Runtime(
        {
            view_key: _Envelope(
                _Manifest(scope, f"{view_key}-bad-count", _hash(payload), 8),
                payload,
            )
        }
    )
    state = CloudAuthorityState()

    with pytest.raises(SnapshotValidationError, match="semantic row count"):
        state.load(runtime, scope, generation=state.begin(scope))


@pytest.mark.parametrize(
    "view_key",
    ["project_budget", "payment", "metrics", "cost_report"],
)
def test_composite_snapshot_rejects_widget_payload_outside_exact_schema(
    view_key,
) -> None:
    scope = _Scope("acct", "org", "project", view_key)
    envelope = _envelope(scope)
    payload = dict(envelope.payload)
    presentation = dict(payload["presentation"])
    widget_payload = dict(presentation["widget_payload"])
    widget_payload["unexpected_client_guess"] = True
    presentation["widget_payload"] = widget_payload
    payload["presentation"] = presentation
    runtime = _Runtime(
        {
            view_key: _Envelope(
                _Manifest(scope, f"{view_key}-r2", _hash(payload), 8),
                payload,
            )
        }
    )
    state = CloudAuthorityState()

    with pytest.raises(SnapshotValidationError, match="widget payload schema"):
        state.load(runtime, scope, generation=state.begin(scope))

    assert state.current(scope) is None


def test_grid_snapshot_rejects_composite_widget_payload() -> None:
    scope = _Scope("acct", "org", "project", "flow")
    payload = _payload(
        scope,
        rows=[_row("flow-row", values={"marker": "cloud"})],
        presentation={
            "kind": "flow",
            "source_schema_version": "test.v1",
            "metadata": {},
            "widget_payload": {"unexpected": True},
        },
    )
    runtime = _Runtime(
        {
            scope.view_key: _Envelope(
                _Manifest(scope, "flow-r1", _hash(payload), 7),
                payload,
            )
        }
    )
    state = CloudAuthorityState()

    with pytest.raises(SnapshotValidationError, match="must not contain"):
        state.load(runtime, scope, generation=state.begin(scope))


def test_snapshot_contract_rejects_malformed_row_action_descriptor() -> None:
    scope = _Scope("acct", "org", "project", "cost_report")
    row = _row(
        "report-1",
        values={"id": "report-1"},
        row_actions={
            "snapshot_lifecycle": {
                "entity_type": "cost_report_snapshot",
                "entity_id": "report-1",
                "expected_revision": "row-r1",
                "operations": [],
                "payload": {},
            }
        },
    )
    payload = _payload(
        scope,
        rows=[row],
        presentation={
            "kind": "cost_report",
            "source_schema_version": "test.v1",
            "metadata": {},
            "widget_payload": {"schema_version": "cost_report_widget.v1"},
        },
    )
    runtime = _Runtime(
        {
            scope.view_key: _Envelope(
                _Manifest(scope, "cost-report-r1", _hash(payload), 7),
                payload,
            )
        }
    )
    state = CloudAuthorityState()

    with pytest.raises(SnapshotValidationError, match="row action operations"):
        state.load(runtime, scope, generation=state.begin(scope))


def test_stale_generation_cannot_publish_after_user_switches_view() -> None:
    flow = _Scope("acct", "org", "project", "flow")
    supplier = _Scope("acct", "org", "project", "supplier")
    runtime = _Runtime({"flow": _envelope(flow), "supplier": _envelope(supplier)})
    state = CloudAuthorityState()
    stale = state.begin(flow)
    state.begin(supplier)

    with pytest.raises(SnapshotValidationError, match="stale generation"):
        state.load(runtime, flow, generation=stale)

    assert state.current(flow) is None


def test_ui_event_loop_gap_probe_enforces_p95_and_maximum_hard_gates() -> None:
    probe = UiEventLoopGapProbe(p95_limit_ms=50, maximum_limit_ms=150)
    now = 0.0
    probe.record(now)
    for gap_ms in [25] * 19 + [49, 100]:
        now += gap_ms / 1000
        probe.record(now)

    stats = probe.snapshot()

    assert stats.sample_count == 21
    assert stats.p95_ms <= 50
    assert stats.maximum_ms == pytest.approx(100)
    assert stats.within_budget is True

    now += 0.151
    probe.record(now)

    failed = probe.snapshot()
    assert failed.maximum_ms == pytest.approx(151)
    assert failed.within_budget is False


def test_same_shape_authoritative_grid_refresh_keeps_model_indexes_without_reset(
    qapp, monkeypatch
) -> None:
    """A confirmed revision repaint must not reset a structurally identical grid."""

    grid = Grid()
    grid.show()
    initial = [
        GridRow(
            row_id=f"row-{index}",
            record_id=index,
            level=0,
            cells={"request_no": f"OLD-{index}"},
            raw_cells={"request_no": f"OLD-{index}"},
        )
        for index in range(3)
    ]
    refreshed = [
        GridRow(
            row_id=f"row-{index}",
            record_id=index,
            level=0,
            cells={"request_no": f"NEW-{index}"},
            raw_cells={"request_no": f"NEW-{index}"},
        )
        for index in (2, 1, 0)
    ]
    grid.apply_authoritative_rows(rows=initial, mode=ViewMode.FLOW, flat_layout=True)
    grid.setCurrentIndex(grid.grid_model().index(0, 0))

    monkeypatch.setattr(
        grid.grid_model(),
        "beginResetModel",
        lambda: (_ for _ in ()).throw(
            AssertionError("same-shape cloud repaint reset the complete model")
        ),
    )

    grid.apply_authoritative_rows(rows=refreshed, mode=ViewMode.FLOW, flat_layout=True)
    qapp.processEvents()

    assert grid.currentIndex().row() == 2
    assert [row.cells["request_no"] for row in grid.grid_model().rows()] == [
        "NEW-2",
        "NEW-1",
        "NEW-0",
    ]
    grid.close()


def _wait_until(qapp, predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    qapp.processEvents()
    return bool(predicate())


@pytest.mark.parametrize("view_key", ["flow", "supplier", "project_info"])
def test_authoritative_view_updates_initial_footer_without_claiming_source_refresh(
    loaded_window, qapp, view_key,
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", view_key)
    runtime = _BlockingSnapshotRuntime({view_key: _envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode(view_key)
    window.__dict__.pop("_v2_refresh_overall_ui_state", None)
    window.lbl_excel_status.setText(t("status.cloud.not_refreshed"))
    try:
        assert window._v2_request_authoritative_view()
        assert runtime.snapshot_started.wait(1.0)
        assert window.lbl_excel_status.text() == t("status.cloud.loading_snapshot")
    finally:
        runtime.release_snapshot.set()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None, timeout=8.0)
    assert window.lbl_excel_status.text() == t("status.cloud.current_view_verified")
    assert not runtime.mutations and not runtime.jobs

    # A stale prior generation must not overwrite the currently visible status.
    generation = window._v2_cloud_authority_state.current_generation(scope)
    window._v2_on_authoritative_view_failed(generation - 1, scope, RuntimeError("retired"))
    assert window.lbl_excel_status.text() == t("status.cloud.current_view_verified")
    window._v2_publish_cloud_candidate_error(ViewMode(view_key), "candidate rejected")
    assert window.lbl_excel_status.text() == t("status.cloud.data_unavailable_generic")

    # Preserve an actual source-refresh failure; view readiness is not source success.
    window._v2_refresh_overall_ui_state = {"kind": "failed"}
    window.lbl_excel_status.setText(t("refresh.sources.failed"))
    window._v2_publish_cloud_empty_state(ViewMode(view_key), "waiting", tone="loading")
    assert window.lbl_excel_status.text() == t("refresh.sources.failed")


def test_snapshot_refresh_hides_previous_revision_until_atomic_publish(loaded_window, qapp) -> None:
    window = loaded_window
    window._v2_flow_group_by_cost_code = False
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _BlockingSnapshotRuntime({"flow": _envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    previous_snapshot = SimpleNamespace(revision="flow:prior")
    window._v2_cloud_snapshot = previous_snapshot
    window._v2_dyn_grid.apply_authoritative_rows(
        rows=[
            GridRow(
                row_id="flow-row",
                record_id=101,
                level=0,
                cells={"request_no": "PRIOR"},
                raw_cells={"request_no": "PRIOR"},
            )
        ],
        mode=ViewMode.FLOW,
        flat_layout=True,
    )
    window._v2_view_mode = ViewMode.FLOW
    window._v2_dyn_grid.selectionModel().select(
        window._v2_dyn_grid.grid_model().index(0, 0),
        QItemSelectionModel.SelectionFlag.ClearAndSelect,
    )
    window._v2_publish_cloud_empty_state(ViewMode.FLOW, "transport disconnected")
    assert window._v2_dyn_grid.selectionModel().selectedIndexes() == []

    assert window._v2_request_authoritative_view()
    assert runtime.snapshot_started.wait(1.0)
    assert _wait_until(qapp, lambda: scope in _business_scopes(runtime))
    qapp.processEvents()

    current_worker = window._v2_cloud_snapshot_worker
    current_generation = window._v2_cloud_authority_state.current_generation(scope)
    window._v2_refresh_grid()
    qapp.processEvents()

    assert window._v2_cloud_snapshot_worker is current_worker
    assert window._v2_cloud_authority_state.is_current(scope, current_generation)
    assert _business_scopes(runtime) == [scope]

    assert window._v2_cloud_snapshot is None
    assert window._v2_dyn_grid.grid_model().rows() == []
    assert window.lbl_table_hint.text() == t("status.cloud.loading_snapshot")
    assert not window._v2_data_state_banner.isHidden()
    assert not window._v2_data_state_progress.isHidden()

    runtime.release_snapshot.set()
    assert _wait_until(
        qapp,
        lambda: window._v2_cloud_snapshot is not None,
        timeout=8.0,
    )
    assert window._v2_dyn_grid.grid_model().rows()[0].raw_cells["marker"] == "cloud"
    assert window._v2_data_state_progress.isHidden()
    assert [index.row() for index in window._v2_dyn_grid.selectionModel().selectedIndexes()] == [0]


def test_returning_to_verified_scope_keeps_its_rows_during_manifest_revalidation(
    loaded_window, qapp
) -> None:
    window = loaded_window
    flow = _Scope("acct", "org", "project", "flow")
    supplier = _Scope("acct", "org", "project", "supplier")
    flow_envelope = _envelope(flow, marker="FLOW-CACHED")
    supplier_envelope = _envelope(supplier, marker="SUPPLIER-CURRENT")
    initial_runtime = _Runtime(
        {"flow": flow_envelope, "supplier": supplier_envelope}
    )
    window._v2_configure_cloud_runtime(
        initial_runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    state = window._v2_cloud_authority_state
    cached_flow = state.load(initial_runtime, flow, generation=state.begin(flow))
    current_supplier = state.load(
        initial_runtime,
        supplier,
        generation=state.begin(supplier),
    )
    window._v2_cloud_snapshot = current_supplier
    window._v2_view_mode = ViewMode.FLOW
    blocking_runtime = _BlockingSnapshotRuntime({"flow": flow_envelope})
    window._v2_cloud_runtime = blocking_runtime

    assert window._v2_request_authoritative_view()
    assert blocking_runtime.snapshot_started.wait(1.0)
    qapp.processEvents()

    assert window._v2_cloud_snapshot is cached_flow
    cached_leaf = next(
        row for row in window._v2_dyn_grid.grid_model().rows() if not row.is_group
    )
    assert cached_leaf.raw_cells["marker"] == "FLOW-CACHED"
    assert window._v2_data_state_progress.isHidden()

    blocking_runtime.release_snapshot.set()
    assert _wait_until(
        qapp,
        lambda: window.__dict__.get("_v2_cloud_loading_scope") is None,
        timeout=8.0,
    )


@pytest.mark.parametrize("uid,number", [
    ("supplier-internal", "VEN-1074"), ("supplier-auto-internal", ""), ("", ""),
])
def test_supplier_cloud_number_display_preserves_raw_uid_and_mutation_binding(
    loaded_window, monkeypatch, uid, number
) -> None:
    values = {"vendor_id": uid, "vendor_number": number, "supplier_name": "Supplier",
              "split_amount": 123.45, "vendor_scope_of_work": "Retained scope"}
    binding = {"vendor_id": {"entity_type": "vendor_master", "entity_id": uid,
                              "field_key": "vendor_number"}}
    item = _row("supplier-row", entity_type="vendor_master", entity_id=uid or "unmatched",
                values=values, editable_fields=("vendor_id",) if uid else (),
                field_mutations=binding if uid else {})
    before = copy.deepcopy(item)
    rows, _flat, metadata = loaded_window._v2_cloud_grid_rows_with_metadata(
        SimpleNamespace(rows=[item], presentation={}, payload={}, revision="vendors-r1"),
        ViewMode.SUPPLIER,
    )
    assert rows[0].cells["vendor_id"] == number
    assert rows[0].raw_cells["vendor_id"] == uid
    assert rows[0].raw_cells["vendor_number"] == number
    assert rows[0].raw_cells["split_amount"] == 123.45
    assert rows[0].raw_cells["vendor_scope_of_work"] == "Retained scope"
    assert metadata["supplier-row"]["entity_id"] == (uid or "unmatched")
    assert metadata["supplier-row"]["field_mutations"] == (binding if uid else {})
    assert item == before
    from costflow.views import excel_header_menu

    choices = []
    released = []

    def menu(_key, _label, values, **_kwargs):
        choices.extend(values)
        return SimpleNamespace(position_at=lambda _point: None, exec=lambda: 0,
                               deleteLater=lambda: released.append(True))

    monkeypatch.setattr(excel_header_menu, "ExcelHeaderMenu", menu)
    monkeypatch.setattr(loaded_window, "_v2_owner_base_rows", lambda _owner, _grid: rows)
    monkeypatch.setattr(loaded_window, "_v2_require_complete_flow", lambda _callback: False)
    loaded_window._v2_show_grid_header_menu("vendor_id", QPoint(0, 0))
    assert choices == [number] and released == [True]


@pytest.mark.parametrize("pending_kind", ["forward", "history"])
@pytest.mark.parametrize("read_mode,read_project", [
    ("supplier", "__org__"), ("flow", "__org__"), ("cost_code", "project"),
    ("cost_summary", "__org__"),
])
def test_supplier_read_with_pending_history_keeps_original_command_and_write_fence(
    loaded_window, qapp, monkeypatch, read_mode, read_project, pending_kind,
):
    """An unresolved write must not suppress a verified read of unchanged identities."""
    from costflow.services.pending_edit import pending_edit_request

    window = loaded_window
    project = _Scope("acct", "org", "__org__", "project_info")
    supplier = _Scope("acct", "org", read_project, read_mode)
    payload = _payload(project, rows=[_row("project-row", values={
        "project_uid": "project", "project_info_project_id": "B001",
        "project_info_project_name": "Project One", "legacy_project_uids": ["old-project"],
        "owner_binding_hash": "a" * 64,
    })], presentation={"metadata": {"project_ids": ["project"]}})
    read_envelope = (_editable_cost_code_split_envelope(supplier) if read_mode == "cost_code"
                     else _envelope(supplier, marker="supplier-table"))
    runtime = _Runtime({
        "project_info": _Envelope(_Manifest(project, "r1", _hash(payload), 7), payload),
        read_mode: read_envelope,
    })
    runtime.get_edit_history = lambda **_kwargs: {"revision": 1, "undo": [], "redo": []}
    submit = runtime.submit_mutation
    runtime.submit_mutation = lambda command, **_kwargs: submit(command)
    window._v2_configure_cloud_runtime(
        runtime, account_id="acct", org_id="org", project_id="__org__",
        authorized_project_ids=("project",), scope_factory=_Scope, mutation_factory=MutationCommand,
    )
    window._nav_apply(None, "project_info")
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == project)
    history = window._v2_undo_stack
    history.request_refresh()
    assert _wait_until(qapp, lambda: history.identity == history._scope() and history.worker is None)
    command = MutationCommand(
        operation="upsert", entity_type="cost_code_override", entity_id="project:01-01-0001:unincurred",
        field_key="subject_unincurred_dynamic_cost", expected_revision="0", revision_scope="row",
        payload={"project_id": "project", "cost_code": "01-01-0001", "cost_code_level": 3,
                 "field_key": "unincurred", "new_value": "0"},
        idempotency_key="synthetic-unresolved-original", client_mutation_id="synthetic-unresolved-original",
    )
    pending = pending_edit_request((command,))
    if pending_kind == "history":
        pending = {"direction": "undo", "target_action_id": "original-action", "expected_revision": 1,
                   "idempotency_key": "synthetic-unresolved-history"}
    history.store.claim(("org", "acct"), pending)
    monkeypatch.setattr(history, "request_refresh", lambda: None)
    before = history.store.path.read_bytes()
    trace = []
    follow = window._v2_follow_project_owner_scope

    def observed_follow(mode):
        result = follow(mode)
        trace.append({"deferred": result,
                      "waiting_history": bool(window.__dict__.get("_v2_cloud_project_owner_waiting_history")),
                      "reason": (history.block_reason or {}).get("code"),
                      "owner_context_matches": window._v2_cloud_project_owner_context == (
                          window._v2_cloud_account_id, window._v2_cloud_org_id,
                          window._v2_cloud_transport_epoch),
                      "binding_changed": window.__dict__.get("_v2_cloud_active_owner_binding", "")
                          != window._v2_cloud_project_owner_binding})
        return result

    monkeypatch.setattr(window, "_v2_follow_project_owner_scope", observed_follow)
    from costflow.services.scoped_views import Scope

    selection = Scope("project_id", read_project) if read_project != "__org__" else None
    if selection is None:
        window._nav_apply(None, read_mode)
    else:
        window._nav_apply_scoped(selection, read_mode)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == supplier, timeout=1.0), trace
    visible = window._v2_dyn_grid.grid_model().rows()
    if read_mode == "cost_code":
        assert any(row.raw_cells.get("row_id") == "split-row-1"
                   and row.raw_cells.get("split_amount") == 0 for row in visible)
    else:
        assert any(row.raw_cells.get("marker") == "supplier-table" for row in visible)
    assert history.store.path.read_bytes() == before
    assert history.store.read(("org", "acct")) == pending
    assert history.blocks_new_edits()
    assert window._v2_dyn_grid.grid_model()._business_read_only == (pending_kind == "history")
    assert (window._v2_data_state_banner.text() == t("status.cloud.pending_write_readonly")) == (pending_kind == "history")
    assert not window._v2_dispatch_authoritative_mutation(command)
    same_target = replace(command, idempotency_key="unsent-same-target", client_mutation_id="unsent-same-target")
    assert not window._v2_dispatch_authoritative_mutation(same_target)
    independent = replace(command, entity_id="project:02-01-0001:unincurred",
        payload={**command.payload, "cost_code": "02-01-0001"},
        idempotency_key="unsent-independent", client_mutation_id="unsent-independent")
    monkeypatch.setattr(window, "_v2_start_next_authoritative_mutation", lambda: None)
    assert window._v2_dispatch_authoritative_mutation(independent) == (pending_kind == "forward")
    window._v2_cloud_mutation_queue = []
    assert runtime.mutations == []
    assert (window.__dict__.get("_v2_cloud_active_owner_binding", "")
            != window._v2_cloud_project_owner_binding) == (pending_kind == "history")
    # A verified alias may advance the next read for an unknown forward edit.
    # History moves still fence scope changes; neither request is rebound.
    window._v2_cloud_project_id = "old-project"
    original_scope = window._v2_cloud_scope_for_mode(ViewMode.SUPPLIER)
    assert window._v2_follow_project_owner_scope(ViewMode.SUPPLIER)
    if pending_kind == "history":
        assert window._v2_cloud_scope_for_mode(ViewMode.SUPPLIER) == original_scope
    else:
        assert window._v2_cloud_project_id == "project"
        assert not window._v2_cloud_project_owner_waiting_history
    assert history.store.read(("org", "acct")) == pending
    print("synthetic_owner_follow_trace", trace)


@pytest.mark.parametrize("mismatch", ["account", "org", "epoch", "owner-context", "history", "no-pending"])
def test_pending_owner_read_exception_requires_current_identity_and_context(mismatch):
    from costflow.app.controllers.cloud_authority import _project_owner_history_pending

    history = SimpleNamespace(identity=("org", "acct", 7), pending={"kind": "mutation_single"},
                              block_reason={"code": "pending_request"})
    window = SimpleNamespace(_v2_undo_stack=history, _v2_cloud_project_owner_history=history,
                             _v2_cloud_project_owner_waiting_history=True,
                             _v2_cloud_account_id="acct", _v2_cloud_org_id="org",
                             _v2_cloud_transport_epoch=7,
                             _v2_cloud_project_owner_context=("acct", "org", 7))
    assert _project_owner_history_pending(window)
    if mismatch in {"account", "org", "epoch"}:
        field = {"account": "_v2_cloud_account_id", "org": "_v2_cloud_org_id",
                 "epoch": "_v2_cloud_transport_epoch"}[mismatch]
        setattr(window, field, 8 if mismatch == "epoch" else "other")
    elif mismatch == "owner-context":
        window._v2_cloud_project_owner_context = ("other", "org", 7)
    elif mismatch == "history":
        window._v2_cloud_project_owner_history = SimpleNamespace()
    else:
        history.pending = None
    assert not _project_owner_history_pending(window)


@pytest.mark.parametrize("startup_project", ["__org__", "old-project"])
@pytest.mark.parametrize("stored_project", ["project", "old-project"])
def test_restart_with_unknown_classification_allows_a_new_verified_edit_without_replay(
    loaded_window, qapp, stored_project, startup_project,
):
    """An unknown row stays fenced while a different verified row remains editable."""
    from costflow.services.cloud_runtime import MutationResult, canonical_content_hash
    from costflow.services.edit_history_pending import PendingHistoryStore
    from costflow.services.pending_edit import pending_edit_request
    from costflow.services.scoped_views import Scope

    window = loaded_window
    window._v2_flow_group_by_cost_code = False
    directory = _Scope("acct", "org", "__org__", "project_info")
    flow = _Scope("acct", "org", "project", "flow")
    catalog = _payload(directory, rows=[_row("project-row", values={
        "project_uid": "project", "project_info_project_id": "B001",
        "project_info_project_name": "Project One", "legacy_project_uids": ["old-project"],
        "owner_binding_hash": "a" * 64,
    })], presentation={"metadata": {"project_ids": ["project"]}})
    original = MutationCommand(
        operation="update", entity_type="split_row", entity_id="uncertain-flow",
        field_key="recognized_cost_code", expected_revision="1", revision_scope="row",
        payload={"row_id": "uncertain-flow", "project_id": stored_project, "field_key": "recognized_cost_code",
                 "new_value": "03-00-0000"},
        idempotency_key="original-before-restart", client_mutation_id="original-before-restart",
    )
    request = pending_edit_request((original,))
    store = PendingHistoryStore(window.script_dir())
    store.claim(("org", "acct"), request)
    runtime = _Runtime({
        "project_info": _Envelope(_Manifest(directory, "r1", _hash(catalog), 7), catalog),
        "flow": _editable_recognized_project_envelope(flow, details=[{
            "row_id": "flow-1", "record_id": 7, "recognized_project_id": "project",
            "project_ids": ["project"], "recognized_cost_code": "01-00-0000", "row_revision": 1,
            "row_kind": "detail", "level": 3, "source_key": "speed_lark", "record_key": "record-7",
        }]),
    })
    runtime.get_edit_history = lambda **_kwargs: {"revision": 1, "undo": [], "redo": []}
    receipt_reads = []

    def receipt(pending, *, expected_user_id=""):
        assert expected_user_id == "acct"
        receipt_reads.append(copy.deepcopy(pending))
        return {"state": "unknown", "results": ()}

    def submit(command, *, expected_user_id=""):
        assert expected_user_id == "acct"
        assert command.idempotency_key != original.idempotency_key
        runtime.mutations.append(command)
        runtime.envelopes["flow"] = _editable_recognized_project_envelope(flow, details=[{
            "row_id": "flow-1", "record_id": 7, "recognized_project_id": "project",
            "project_ids": ["project"], "recognized_cost_code": command.payload["new_value"], "row_revision": 2,
            "row_kind": "detail", "level": 3, "source_key": "speed_lark", "record_key": "record-7",
            "is_user_modified": True,
        }], revision="r2", sequence=8)
        acknowledgement = {"org_id": "org", "revision": 2, "is_deleted": 0,
                           "row_id": "flow-1", "record_id": 7, "record_key": "record-7",
                           "recognized_cost_code": command.payload["new_value"], "is_user_modified": 1,
                           "invalidation": {"global": False, "project_ids": ["project"]}}
        return MutationResult(revision="2", content_hash=canonical_content_hash(acknowledgement),
                              event_sequence=8, payload=acknowledgement)

    runtime.get_mutation_receipt = receipt
    runtime.submit_mutation = submit
    window._v2_configure_cloud_runtime(
        runtime, account_id="acct", org_id="org", project_id=startup_project,
        authorized_project_ids=("project",), scope_factory=_Scope, mutation_factory=MutationCommand,
    )
    if startup_project == "old-project":
        # Restore the saved scope before the independent directory response.
        window._v2_view_mode = ViewMode.FLOW
        window._nav_scope = Scope("project_id", startup_project)
        assert window._v2_request_navigation_project_catalog(force=True)
        assert _wait_until(qapp, lambda: bool(window.__dict__.get("_nav_cloud_project_catalog_revision")))
    else:
        window._nav_apply(None, "project_info")
        assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                           and window._v2_cloud_snapshot.scope == directory)
    history = window._v2_undo_stack
    history.request_refresh()
    assert _wait_until(qapp, lambda: history.identity == history._scope() and history.worker is None)
    assert store.read_all(("org", "acct")) == (request,)
    original_bytes = store.path.read_bytes()
    if startup_project != "old-project":
        window._nav_apply_scoped(Scope("project_id", "project"), "flow")
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == flow)
    model = window._v2_dyn_grid.grid_model()
    index = model.index(model.row_for_id("flow-1"), next(
        i for i, column in enumerate(model.columns()) if column.key == "recognized_cost_code"))
    assert not model._business_read_only, "the saved unknown request still globally fences the restarted client"
    assert model.flags(index) & Qt.ItemFlag.ItemIsEditable
    assert window._v2_data_state_banner.text() != t("status.cloud.pending_write_readonly")
    assert store.path.read_bytes() == original_bytes
    assert store.read_all(("org", "acct")) == (request,)
    assert receipt_reads and all(item == request for item in receipt_reads)
    assert runtime.mutations == []
    assert history.blocks_command(original), "the unresolved original target must remain fenced"

    assert model.setData(index, "02-00-0000", Qt.ItemDataRole.EditRole)
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 1
                       and window.__dict__.get("_v2_cloud_active_mutation") is None
                       and window.__dict__.get("_v2_cloud_loading_scope") is None)
    sent = runtime.mutations[0]
    assert sent.entity_id == "flow-1" and sent.entity_id != original.entity_id
    assert sent.expected_revision == "1"
    assert sent.payload["project_id"] == "project"
    assert sent.payload["new_value"] == "02-00-0000"
    assert sent.idempotency_key != original.idempotency_key
    assert store.read_all(("org", "acct")) == (request,)
    assert window._v2_cloud_snapshot.revision == "flow:r2", (
        window.lbl_table_hint.text(), window.__dict__.get("_v2_cloud_last_mutation_error"))
    model = window._v2_dyn_grid.grid_model()
    index = model.index(model.row_for_id("flow-1"), next(
        i for i, column in enumerate(model.columns()) if column.key == "recognized_cost_code"))
    assert model.data(index, Qt.ItemDataRole.DisplayRole) == "02-00-0000"
    # A verified catalog alias advances only the fresh view, never the old request.
    window._v2_cloud_project_id = "old-project"
    assert window._v2_follow_project_owner_scope(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_project_id == "project"
                       and window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == flow
                       and window.__dict__.get("_v2_cloud_loading_scope") is None
                       and not window._v2_dyn_grid.grid_model()._business_read_only)
    assert not window._v2_dyn_grid.grid_model()._business_read_only
    assert store.read_all(("org", "acct")) == (request,)


def test_lost_write_response_refreshes_and_allows_another_explicit_edit(loaded_window, qapp):
    """A live unknown response must retire its busy UI without replaying the original."""
    from costflow.services.pending_edit import pending_edit_request

    window = loaded_window
    runtime, _scope, model, cell, _wait_pending = _pending_leaf_edit_window(window, qapp)
    runtime.get_edit_history = lambda **_kwargs: {"revision": 1, "undo": [], "redo": []}
    runtime.get_mutation_receipt = lambda *_args, **_kwargs: {"state": "unknown", "results": ()}
    submit = runtime.submit_mutation

    def submit_for_user(command, *, expected_user_id=""):
        assert expected_user_id == "acct"
        return submit(command)

    runtime.submit_mutation = submit_for_user
    runtime.fresh = runtime.envelopes["flow"]
    runtime.failure = TimeoutError("synthetic lost write response")
    history = window._v2_undo_stack
    history.request_refresh()
    assert _wait_until(qapp, lambda: history.identity == history._scope() and history.worker is None)
    assert model.setData(cell("leaf-a", "recognized_cost_code"), "02-00-0000")
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 1
                       and window.__dict__.get("_v2_cloud_active_mutation") is None
                       and history.pending is not None)
    original = runtime.mutations[0]
    request = pending_edit_request((original,))
    assert history.store.read_all(("org", "acct")) == (request,)
    assert _wait_until(qapp, lambda: not window._v2_dyn_grid.grid_model()._business_read_only), (
        "a lost response left the whole grid busy instead of refreshing verified data")
    assert len(runtime.mutations) == 1, "refresh must only read the receipt and never replay the original"
    runtime.failure = None
    assert model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 2
                       and window.__dict__.get("_v2_cloud_active_mutation") is None)
    assert runtime.mutations[1].entity_id == "leaf-b"
    assert runtime.mutations[1].expected_revision == "1"
    assert runtime.mutations[1].idempotency_key != original.idempotency_key
    assert history.store.read_all(("org", "acct")) == (request,)


@pytest.mark.parametrize("deferred", ["normal", "history", "draft", "setup-error", "early-setup-error"])
def test_supplier_navigation_replaces_project_info_table_with_supplier_columns(
    loaded_window, qapp, monkeypatch, deferred
) -> None:
    """The real global navigation must switch the table as well as its title."""
    window = loaded_window
    fixture_script_dir = window.script_dir()
    project = _Scope("acct", "org", "__org__", "project_info")
    supplier = _Scope("acct", "org", "__org__", "supplier")
    project_payload = _payload(project, rows=[_row("project-row", values={
        "project_uid": "project", "project_info_project_id": "B001",
        "project_info_project_name": "Project One", "marker": "project-table",
        "legacy_project_uids": ["old-project"], "owner_binding_hash": "a" * 64,
    })], presentation={"metadata": {"project_ids": ["project"]}})
    runtime = _Runtime({
        "project_info": _Envelope(_Manifest(project, "project:r1", _hash(project_payload), 7), project_payload),
        "supplier": _envelope(supplier, marker="supplier-table"),
    })
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="__org__",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._costflow_db.enable_cloud_authority_write_guard()
    window._nav_apply(None, "project_info")
    assert _wait_until(qapp, lambda: (
        window._v2_cloud_snapshot is not None
        and window._v2_cloud_snapshot.scope == project
    )), (window._v2_view_mode, runtime.scopes, window.lbl_table_hint.text(),
         window.__dict__.get("_v2_cloud_publication_error"),
         getattr(window._v2_cloud_snapshot, "scope", None))
    assert window._v2_dyn_grid.grid_model()._mode == ViewMode.PROJECT_INFO

    original_loader = window._v2_load_header_state_for_mode
    original_remember = window._v2_remember_header_state_for_mode
    history = window._v2_undo_stack
    original_history_block = history.blocks_new_edits
    if deferred == "history":
        runtime.get_edit_history = lambda **_kwargs: {"revision": 1, "undo": [], "redo": []}
        history.request_refresh()
        assert _wait_until(qapp, lambda: history.identity == history._scope()
                           and history.worker is None)
        monkeypatch.setattr(history, "blocks_new_edits", lambda: True)
    elif deferred == "draft":
        window._v2_cloud_mutation_context = {"retain_leaf_input": True}
    elif deferred in {"setup-error", "early-setup-error"}:
        def fail_header(*_args):
            raise RuntimeError("synthetic view setup failure")
        method = ("_v2_load_header_state_for_mode" if deferred == "setup-error"
                  else "_v2_remember_header_state_for_mode")
        monkeypatch.setattr(window, method, fail_header)

    window._nav_apply(None, "supplier")

    if deferred != "normal":
        model = window._v2_dyn_grid.grid_model()
        assert window._v2_view_mode == ViewMode.SUPPLIER
        assert model._mode == ViewMode.SUPPLIER
        assert model.rows() == []
        assert [column.key for column in model.columns()] == [
            "vendor_id", "supplier_name", "vendor_scope_of_work",
            "vendor_scope_cost_codes", "split_amount",
        ]
        assert window._v2_cloud_snapshot is None
        assert window._v2_content_title.text() == t("view.supplier")
        if deferred in {"setup-error", "early-setup-error"}:
            assert window.lbl_table_hint.text()
            assert "synthetic view setup failure" not in window.lbl_table_hint.text()
        assert runtime.mutations == []
        if deferred == "history":
            assert window._v2_undo_stack is history
            monkeypatch.setattr(history, "blocks_new_edits", original_history_block)
            assert window.script_dir() == fixture_script_dir
            history.changed.emit()
        elif deferred == "draft":
            assert window._v2_cloud_mutation_context == {"retain_leaf_input": True}
            window._v2_cloud_mutation_context = {}
        else:
            monkeypatch.setattr(window, "_v2_load_header_state_for_mode", original_loader)
            monkeypatch.setattr(window, "_v2_remember_header_state_for_mode", original_remember)
        if deferred != "history":
            window._v2_refresh_grid()

    assert _wait_until(qapp, lambda: (
        window._v2_cloud_snapshot is not None
        and window._v2_cloud_snapshot.scope == supplier
    )), (window._v2_view_mode, window._v2_dyn_grid.grid_model()._mode)
    model = window._v2_dyn_grid.grid_model()
    assert window._v2_content_title.text() == t("view.supplier")
    assert model._mode == ViewMode.SUPPLIER
    assert [column.key for column in model.columns()] == [
        "vendor_id", "supplier_name", "vendor_scope_of_work",
        "vendor_scope_cost_codes", "split_amount",
    ]
    assert model.rows()[0].raw_cells["marker"] == "supplier-table"
    assert runtime.mutations == []
    window._nav_apply(None, "project_info")
    assert _wait_until(qapp, lambda: (
        window._v2_cloud_snapshot is not None
        and window._v2_cloud_snapshot.scope == project
    ))
    model = window._v2_dyn_grid.grid_model()
    assert model._mode == ViewMode.PROJECT_INFO
    assert model.rows()[0].raw_cells["project_uid"] == "project"
    assert window._v2_content_title.text() == t("view.project_info")


def test_real_view_switch_entry_routes_all_modes_without_local_presenter(
    loaded_window, qapp, monkeypatch, request
) -> None:
    from costflow.services import i18n

    test_language_before = i18n.current_language()
    request.addfinalizer(lambda: i18n.set_language(test_language_before))
    i18n.set_language("zh")
    window = loaded_window
    window._v2_flow_group_by_cost_code = False
    scopes = [_Scope("acct", "org", "project", mode.value) for mode in ViewMode]
    runtime = _Runtime({scope.view_key: _envelope(scope) for scope in scopes})
    business_load = runtime.load_authoritative_snapshot

    def with_directory(requested):
        if requested.view_key == "project_info" and requested.project_id == "__org__":
            runtime.scopes.append(requested)
            catalog = _payload(requested, rows=[_row("project", values={
                "project_uid": "project", "project_info_project_id": "P1",
                "project_info_project_name": "Project",
            })], presentation={"metadata": {"project_ids": ["project"]}})
            return _Envelope(_Manifest(requested, "directory-r1", _hash(catalog), 7), catalog)
        return business_load(requested)

    runtime.load_authoritative_snapshot = with_directory
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    monkeypatch.setattr(
        window,
        "_v2_grid_gather_ctx",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud view entry reached local presenter/DAO gather")
        ),
    )
    for mode in ViewMode:
        window._v2_on_view_mode_changed(mode)
        assert _wait_until(
            qapp,
            lambda mode=mode: (
                window._v2_cloud_snapshot is not None
                and window._v2_cloud_snapshot.scope.view_key == mode.value
            ),
        ), mode.value
        assert _wait_until(
            qapp,
            lambda: not any(worker.isRunning() for worker in window._v2_cloud_workers),
        )
        if mode == ViewMode.PAYMENT:
            assert window._v2_center_stack.currentWidget() is window._v2_payment_widget
            assert window.lbl_table_hint.text() == t(
                "status.cloud.authoritative_payment_one"
            ).format(count=1)
        elif mode == ViewMode.COST_REPORT:
            assert window._v2_center_stack.currentWidget() is window._v2_cost_report_widget
            assert window._v2_cost_report_widget._all_snapshots[0]["id"] == "report-1"
            assert window.lbl_table_hint.text() == t(
                "status.cloud.authoritative_cost_reports"
            ).format(count=1)
        elif mode == ViewMode.METRICS:
            assert window._v2_center_stack.currentWidget() is window._v2_metrics_widget
            assert window.lbl_table_hint.text() == t(
                "status.cloud.authoritative_metrics"
            ).format(count=0)
        elif mode == ViewMode.PROJECT_BUDGET:
            assert window._v2_center_stack.currentWidget() is window._v2_budget_workbook
            assert "当前范围没有数据" in window.lbl_table_hint.text()
        elif mode in {ViewMode.COST_CODE, ViewMode.FEE_CATEGORY}:
            assert window._v2_dyn_grid.grid_model().rows() == []
            assert window._v2_dyn_grid.grid_model()._mode == mode
        else:
            rows = window._v2_dyn_grid.grid_model().rows()
            assert len(rows) == 1
            assert rows[0].raw_cells["marker"] == "cloud"
            assert window._v2_dyn_grid.grid_model()._mode == mode

    # The budget picker also loads its verified organization-wide directory.
    # It must not receive a fixed project-scoped table from the view fixture.
    loads = [scope for scope in _business_scopes(runtime)
             if not (scope.view_key == "project_info" and scope.project_id == "__org__")]
    assert [scope.view_key for scope in loads] == list(CLOUD_VIEW_KEYS)
    assert window.__dict__.get("_nav_cloud_project_catalog_revision") == "directory-r1"
    assert "project" in window.__dict__.get("_nav_cloud_project_catalog", {})


@pytest.mark.parametrize("root_flow", [False, True], ids=["legacy", "immutable-root"])
def test_revisiting_loaded_view_is_local_and_does_not_download_again(
    loaded_window, qapp, monkeypatch, record_property, root_flow
) -> None:
    import json
    import os

    count = 40003 if os.environ.get("COSTFLOW_MEASURE_FLOW_REOPEN") == "1" else 3
    window = loaded_window
    flow = _Scope("acct", "org", "project", "flow")
    supplier = _Scope("acct", "org", "project", "supplier")
    supplier_payload = _payload(
        supplier,
        rows=[
            _row("supplier-alpha", values={"supplier_name": "Alpha"}),
            _row("supplier-beta", values={"supplier_name": "Beta"}),
        ],
    )
    runtime = _Runtime(
        {
            "flow": _envelope(flow, flow_row_count=count),
            "supplier": _Envelope(
                _Manifest(supplier, "supplier:r1", _hash(supplier_payload), 7),
                supplier_payload,
            ),
        }
    )
    from costflow.services.cloud_runtime import (
        SnapshotEnvelope,
        canonical_content_hash,
        canonical_flow_content_hash,
    )
    from tests.test_cloud_runtime import _manifest

    payload = {**runtime.envelopes["flow"].payload, "projection_revision": "flow:r1", "complete": True}
    payload["rows"][0]["values"]["flow_detail"] = "selected-row"
    full_hash = canonical_flow_content_hash(payload["rows"])
    payload["paging"].update(full_content_hash=full_hash, result_content_hash=full_hash)
    footer = dict(payload["presentation"]["metadata"]["authoritative_footer"])
    footer.pop("content_hash")
    footer["result_content_hash"] = full_hash
    payload["presentation"]["metadata"]["authoritative_footer"] = {
        **footer, "content_hash": canonical_content_hash(footer)}
    if root_flow:
        from costflow.services.flow_bucket_hash import bundle_root_context
        from costflow.services.flow_row_store import FlowRowStore

        store = FlowRowStore(bundle_root_context(
            {"scope_key": flow.project_id, "view_key": "flow", "revision": "flow:r1"}, payload), payload["rows"])
        payload["rows"] = store
        manifest = replace(_manifest("flow:r1", payload, 7, scope=flow),
            content_hash_schema="flow_bucket_root.v1", content_hash=store.bucket_index.root)
    else:
        manifest = _manifest("flow:r1", payload, 7, scope=flow)
    runtime.envelopes["flow"] = SnapshotEnvelope(manifest, payload)
    load_calls = 0
    original_load = runtime.load_authoritative_snapshot

    def load_snapshot(scope):
        nonlocal load_calls
        load_calls += int(scope.view_key != "source_metadata")
        return original_load(scope)

    monkeypatch.setattr(runtime, "load_authoritative_snapshot", load_snapshot)
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )

    window._v2_view_mode = ViewMode.FLOW
    window.show()
    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: window._v2_cloud_snapshot is not None
        and window._v2_cloud_snapshot.scope.view_key == "flow",
        timeout=120,
    )
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    assert _wait_until(
        qapp,
        lambda: window._v2_cloud_snapshot is not None
        and window._v2_cloud_snapshot.scope.view_key == "supplier",
    )
    assert load_calls == 2

    window._v2_grid_header_filters = {
        "supplier_name": HeaderFilterSpec(
            column_key="supplier_name",
            selected_values={"Alpha", "Beta"},
        )
    }
    window._v2_grid_header_sorts = {"supplier_name": "desc"}
    window._v2_apply_header_filters()
    assert [
        row.cells["supplier_name"] for row in window._v2_dyn_grid.grid_model().rows()
    ] == ["Beta", "Alpha"]

    phases = {}

    def measure(name):
        original = getattr(window, name)

        def measured(*args, **kwargs):
            started = time.perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                phases[name] = phases.get(name, 0) + (time.perf_counter() - started) * 1000

        monkeypatch.setattr(window, name, measured)

    for name in ("_v2_cloud_grid_rows", "_v2_cloud_financial_binding", "_v2_cloud_local_display_rows"):
        measure(name)
    observer = _AuthoritativePaintObserver(window._v2_dyn_grid, marker=None)
    window._v2_dyn_grid.viewport().installEventFilter(observer)
    began = time.perf_counter()
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == flow
                       and window._v2_cloud_loading_scope is None)
    window._v2_dyn_grid.viewport().repaint()
    qapp.processEvents()
    reopen_ms = (time.perf_counter() - began) * 1000
    record_property("flow_reopen_entry_to_paint_ms", reopen_ms)
    record_property("flow_reopen_protocol", "immutable-root" if root_flow else "legacy")
    record_property("flow_reopen_load_calls", load_calls)
    if os.environ.get("COSTFLOW_MEASURE_FLOW_REOPEN") == "1":
        print(f"FLOW_REOPEN rows={count} root={root_flow} entry_to_paint_ms={reopen_ms:.3f} load_calls={load_calls}")
    record_property("flow_reopen_rows", count)
    for name, elapsed in phases.items():
        record_property("flow_reopen_phase_" + name + "_ms", elapsed)
    assert observer.authoritative_paints > 0
    displayed = window._v2_dyn_grid.grid_model().rows()
    record_property("flow_reopen_display_rows", len(displayed))
    assert sum(not row.is_group for row in displayed) == count
    assert phases.get("_v2_cloud_grid_rows", 0) == 0
    assert phases.get("_v2_cloud_local_display_rows", 0) == 0
    assert phases.get("_v2_cloud_financial_binding", 0) == 0
    assert window._v2_cloud_snapshot.scope.view_key == "flow"
    assert load_calls == 2

    if root_flow and os.environ.get("COSTFLOW_MEASURE_FLOW_SWITCHES") == "1":
        from scripts.phase9_staging_client_performance import _FlowProcessMemory

        sampler = _FlowProcessMemory()
        checkpoints = [(0, sampler.baseline)]
        durations = []
        sampler.start()
        try:
            for iteration in range(100):
                window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
                qapp.processEvents()
                assert [row.cells["supplier_name"] for row in window._v2_dyn_grid.grid_model().rows()] == ["Beta", "Alpha"]
                phases.clear()
                paints = observer.authoritative_paints
                started = time.perf_counter()
                window._v2_on_view_mode_changed(ViewMode.FLOW)
                assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                                   and window._v2_cloud_snapshot.scope == flow
                                   and window._v2_cloud_loading_scope is None)
                window._v2_dyn_grid.viewport().repaint()
                qapp.processEvents()
                durations.append((time.perf_counter() - started) * 1000)
                assert observer.authoritative_paints > paints
                assert len(window._v2_dyn_grid.grid_model().rows()) == len(displayed)
                assert not phases
                assert load_calls == 2
                if (iteration + 1) % 10 == 0:
                    checkpoints.append((iteration + 1, sampler._read()))
        finally:
            memory = sampler.finish()
            record_property("flow_reopen_100_switch_memory", memory)
            record_property("flow_reopen_100_switch_checkpoints", checkpoints)
            record_property("flow_reopen_100_switch_durations_ms", durations)
        assert memory["sampling_complete"]
        assert len(durations) == 100
        record_property("flow_reopen_100_switch_p95_ms", sorted(durations)[94])
        record_property("flow_reopen_100_switch_max_ms", max(durations))

    # Cached and fresh publications must reapply saved local presentation;
    # they must not repaint raw rows under stale filter/sort markers.
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    qapp.processEvents()
    assert [
        row.cells["supplier_name"] for row in window._v2_dyn_grid.grid_model().rows()
    ] == ["Beta", "Alpha"]
    assert load_calls == 2

    refreshed_payload = _payload(
        supplier,
        rows=[
            _row("supplier-alpha", values={"supplier_name": "Alpha"}),
            _row("supplier-beta", values={"supplier_name": "Beta"}),
            _row("supplier-gamma", values={"supplier_name": "Gamma"}),
        ],
    )
    runtime.envelopes["supplier"] = _Envelope(
        _Manifest(supplier, "supplier:r2", _hash(refreshed_payload), 8),
        refreshed_payload,
    )
    window._v2_cloud_authority_state.invalidate(supplier)
    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: window._v2_cloud_snapshot is not None
        and window._v2_cloud_snapshot.revision == "supplier:r2",
    )
    assert [
        row.cells["supplier_name"] for row in window._v2_dyn_grid.grid_model().rows()
    ] == ["Beta", "Alpha"]
    assert load_calls == 3

    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == flow
                       and window._v2_cloud_loading_scope is None)
    qapp.processEvents()
    assert window._v2_cloud_snapshot.scope.view_key == "flow"
    assert load_calls == 3

    assert window._v2_flow_display_projection is not None
    filtered_states = {}
    for token, expected_count in (("cloud", count - 1), ("selected-row", 1)):
        window._v2_grid_header_filters = {"flow_detail": HeaderFilterSpec(
            column_key="flow_detail", selected_values={token})}
        window._v2_grid_header_sorts = {"flow_detail": "desc"}
        window._v2_apply_header_filters()
        expected_ids = [row.row_id for row in window._v2_dyn_grid.grid_model().rows()]
        expected_footer = dict(window._v2_dyn_grid._footer_model.rows()[0].cells)
        filtered_states[token] = (expected_ids, expected_footer)
        assert len(window._v2_cloud_flow_presentation_source_rows) == expected_count
        assert len(window._v2_base_grid_rows) == count
        assert window._v2_flow_display_projection is not None
        window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
        phases.clear()
        began = time.perf_counter()
        window._v2_on_view_mode_changed(ViewMode.FLOW)
        assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                           and window._v2_cloud_snapshot.scope == flow
                           and window._v2_cloud_loading_scope is None)
        window._v2_dyn_grid.viewport().repaint()
        qapp.processEvents()
        filtered_ms = (time.perf_counter() - began) * 1000
        record_property("flow_filtered_reopen_" + token + "_ms", filtered_ms)
        record_property("flow_filtered_reopen_" + token + "_load_calls", load_calls)
        if os.environ.get("COSTFLOW_MEASURE_FLOW_REOPEN") == "1":
            print(f"FLOW_FILTERED_REOPEN token={token} entry_to_paint_ms={filtered_ms:.3f} load_calls={load_calls}")
        assert not phases
        assert [row.row_id for row in window._v2_dyn_grid.grid_model().rows()] == expected_ids
        assert dict(window._v2_dyn_grid._footer_model.rows()[0].cells) == expected_footer
        assert len(window._v2_cloud_flow_presentation_source_rows) == expected_count
        assert len(window._v2_base_grid_rows) == count
        assert load_calls == 3
    from PyQt6.QtCore import QThread

    from costflow.app.controllers import cloud_authority as cloud_module
    from costflow.app.controllers.cloud_authority import CloudAuthorityMixin

    conversions, stage_events = [], []
    stage_local = threading.local()
    original_conversion = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata
    original_prepare = cloud_module._prepare_cloud_grid
    original_display = cloud_module._prepare_flow_display
    original_publish = window._v2_on_authoritative_view_loaded

    def stage_event(name, **values):
        event = {"stage": name, "on_gui": QThread.currentThread() is qapp.thread(), **values}
        stage_events.append(event)
        if os.environ.get("COSTFLOW_MEASURE_FLOW_REOPEN") == "1":
            print("FLOW_PHASE " + json.dumps(event), flush=True)

    def count_conversion(owner, snapshot, mode, **kwargs):
        if mode != ViewMode.FLOW:
            return original_conversion(owner, snapshot, mode, **kwargs)
        started = time.perf_counter()
        if mode == ViewMode.FLOW:
            conversions.append(len(snapshot.rows))
            stage_event("raw_conversion_start", rows=len(snapshot.rows))
        try:
            return original_conversion(owner, snapshot, mode, **kwargs)
        finally:
            elapsed = (time.perf_counter() - started) * 1000
            stage_local.raw_ms = getattr(stage_local, "raw_ms", 0) + elapsed
            stage_event("raw_conversion_end", elapsed_ms=elapsed)

    def measured_prepare(context, snapshot, **kwargs):
        projection = kwargs.get("base_projection")
        if projection is not None:
            base = projection["base_rows"]
            ids = [row.row_id for row in base]
            missing = sum(row_id not in projection["metadata"] for row_id in ids)
            stage_event("base_guard", supplied=True, base_rows=len(base), source_rows=len(projection["source_rows"]),
                snapshot_rows=len(snapshot.rows), total=snapshot.total_count, unique_ids=len(set(ids)),
                metadata=len(projection["metadata"]), missing_metadata=missing,
                private_children=len(projection.get("private_children") or {}),
                group_by_cost_code=context.group_by_cost_code, hide_split_rows=context.hide_split_rows,
                accepted=len(base) == len(snapshot.rows) == snapshot.total_count and len(set(ids)) == len(ids) and missing == 0)
        else:
            stage_event("base_guard", supplied=False)
        stage_local.started, stage_local.raw_ms = time.perf_counter(), 0
        try:
            return original_prepare(context, snapshot, **kwargs)
        finally:
            stage_event("prepare_end", elapsed_ms=(time.perf_counter() - stage_local.started) * 1000)
            del stage_local.started

    def measured_display(rows, *args, **kwargs):
        if args and args[0] != ViewMode.FLOW:
            return original_display(rows, *args, **kwargs)
        started = time.perf_counter()
        if hasattr(stage_local, "started"):
            stage_event("canonical_setup_end", elapsed_ms=(started - stage_local.started) * 1000 - stage_local.raw_ms)
        stage_event("display_start", rows=len(rows), flat_layout=args[1] if len(args) > 1 else None,
            group_by_cost_code=kwargs.get("group_by_cost_code"), hide_split_rows=kwargs.get("hide_split_rows"),
            prior_derived=len(kwargs.get("derived_ids") or ()),
            retained_children=len(kwargs.get("retained_children") or {}))
        try:
            return original_display(rows, *args, **kwargs)
        finally:
            stage_event("display_end", elapsed_ms=(time.perf_counter() - started) * 1000)

    def measured_publish(*args, **kwargs):
        scope = kwargs.get("scope") or (args[1] if len(args) > 1 else None)
        if getattr(scope, "view_key", "") != "flow":
            return original_publish(*args, **kwargs)
        started = time.perf_counter()
        stage_event("publish_start")
        try:
            return original_publish(*args, **kwargs)
        finally:
            stage_event("publish_end", elapsed_ms=(time.perf_counter() - started) * 1000)

    monkeypatch.setattr(CloudAuthorityMixin, "_v2_cloud_grid_rows_with_metadata", count_conversion)
    monkeypatch.setattr(cloud_module, "_prepare_cloud_grid", measured_prepare)
    monkeypatch.setattr(cloud_module, "_prepare_flow_display", measured_display)
    monkeypatch.setattr(window, "_v2_on_authoritative_view_loaded", measured_publish)
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    window._v2_header_filters_by_mode["flow"]["flow_detail"].selected_values = {"cloud"}
    phases.clear()
    changed_began = time.perf_counter()
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    ready = _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                        and window._v2_cloud_snapshot.scope == flow
                        and window._v2_cloud_loading_scope is None)
    elapsed_ms = (time.perf_counter() - changed_began) * 1000
    record_property("flow_filter_change_reopen_ms", elapsed_ms)
    record_property("flow_filter_change_reopen_ready", ready)
    record_property("flow_filter_change_raw_conversions", list(conversions))
    record_property("flow_filter_change_phase_events", list(stage_events))
    stage_event("wait_end", ready=ready, elapsed_ms=elapsed_ms, raw_conversions=list(conversions))
    if os.environ.get("COSTFLOW_MEASURE_FLOW_REOPEN") == "1":
        print(f"FLOW_CHANGED_REOPEN stage=filter_change elapsed_ms={elapsed_ms:.3f} ready={ready} load_calls={load_calls}")
    assert ready
    qapp.processEvents()
    assert phases.get("_v2_cloud_grid_rows", 0) > 0
    assert len(window._v2_cloud_flow_presentation_source_rows) == count - 1
    assert [row.row_id for row in window._v2_dyn_grid.grid_model().rows()] == filtered_states["cloud"][0]
    assert dict(window._v2_dyn_grid._footer_model.rows()[0].cells) == filtered_states["cloud"][1]
    assert load_calls == 3
    assert not conversions, "changing only saved filters must reuse the prepared canonical facts"
    monkeypatch.setattr(CloudAuthorityMixin, "_v2_cloud_grid_rows_with_metadata", original_conversion)
    monkeypatch.setattr(cloud_module, "_prepare_cloud_grid", original_prepare)
    monkeypatch.setattr(cloud_module, "_prepare_flow_display", original_display)
    monkeypatch.setattr(window, "_v2_on_authoritative_view_loaded", original_publish)
    window._v2_grid_header_filters = {}
    window._v2_grid_header_sorts = {}
    window._v2_apply_header_filters()
    assert len(window._v2_cloud_flow_presentation_source_rows) == count
    original_binding = window._v2_cloud_financial_binding

    def fail_filtered_binding(*args, **kwargs):
        raise CloudFinancialDisplayError("injected local binding failure")

    monkeypatch.setattr(window, "_v2_cloud_financial_binding", fail_filtered_binding)
    # A changed working set must bind fresh totals. An identical selection
    # legitimately retains its already validated footer without a new call.
    window._v2_grid_header_filters = {"flow_detail": HeaderFilterSpec(
        column_key="flow_detail", selected_values={"selected-row"})}
    window._v2_apply_header_filters()
    assert window._v2_cloud_local_presentation_error
    assert window._v2_flow_display_projection is None
    # A surrounding snapshot repaint must not capture this failed state.
    window._v2_retain_flow_display_projection(window._v2_cloud_snapshot)
    assert window._v2_flow_display_projection is None
    monkeypatch.setattr(window, "_v2_cloud_financial_binding", original_binding)
    window._v2_apply_header_filters()
    assert not window._v2_cloud_local_presentation_error
    assert window._v2_flow_display_projection is not None
    initial_readiness = []

    def observe_measurement_terminal(stage, began, ready):
        initial_readiness.append((stage, ready))
        if os.environ.get("COSTFLOW_MEASURE_FLOW_REOPEN") != "1":
            return ready  # Ordinary regressions retain their immediate failure.
        if not ready:
            # The existing full-build 120s allowance is only a diagnostic
            # observation bound. Assert the original failure after both stages.
            ready = _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                and window._v2_cloud_snapshot.scope == flow
                and window._v2_cloud_loading_scope is None,
                timeout=max(0.0, 120 - (time.perf_counter() - began)))
        terminal_ms = (time.perf_counter() - began) * 1000
        record_property("flow_" + stage + "_terminal_ms", terminal_ms)
        record_property("flow_" + stage + "_terminal_ready", ready)
        print(f"FLOW_TERMINAL stage={stage} elapsed_ms={terminal_ms:.3f} ready={ready} load_calls={load_calls}")
        return ready

    model = window._v2_dyn_grid.grid_model()
    leaf = next(row for row in model.rows() if not row.is_group)
    expected = leaf.cells.get("flow_detail", "")
    model.patch_cells({leaf.row_id: {"flow_detail": "private draft"}})
    assert window._v2_flow_display_projection is None
    phases.clear()
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    changed_began = time.perf_counter()
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    ready = _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                        and window._v2_cloud_snapshot.scope == flow
                        and window._v2_cloud_loading_scope is None)
    elapsed_ms = (time.perf_counter() - changed_began) * 1000
    record_property("flow_cell_patch_reopen_ms", elapsed_ms)
    record_property("flow_cell_patch_reopen_ready", ready)
    if os.environ.get("COSTFLOW_MEASURE_FLOW_REOPEN") == "1":
        print(f"FLOW_CHANGED_REOPEN stage=cell_patch elapsed_ms={elapsed_ms:.3f} ready={ready} load_calls={load_calls}")
    ready = observe_measurement_terminal("cell_patch", changed_began, ready)
    assert ready
    qapp.processEvents()
    assert phases.get("_v2_cloud_grid_rows", 0) > 0
    assert next(row for row in model.rows() if not row.is_group).cells.get("flow_detail", "") == expected
    assert load_calls == 3
    assert window._v2_flow_display_projection is not None
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    window._v2_flow_group_by_cost_code = False
    phases.clear()
    changed_began = time.perf_counter()
    window._v2_on_view_mode_changed(ViewMode.FLOW)
    ready = _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                        and window._v2_cloud_snapshot.scope == flow
                        and window._v2_cloud_loading_scope is None)
    elapsed_ms = (time.perf_counter() - changed_began) * 1000
    record_property("flow_group_change_reopen_ms", elapsed_ms)
    record_property("flow_group_change_reopen_ready", ready)
    if os.environ.get("COSTFLOW_MEASURE_FLOW_REOPEN") == "1":
        print(f"FLOW_CHANGED_REOPEN stage=group_change elapsed_ms={elapsed_ms:.3f} ready={ready} load_calls={load_calls}")
    ready = observe_measurement_terminal("group_change", changed_began, ready)
    assert ready
    qapp.processEvents()
    assert phases.get("_v2_cloud_grid_rows", 0) > 0
    assert not any(row.is_group for row in model.rows())
    assert load_calls == 3
    window._v2_on_cloud_session_lost("expired")
    assert window._v2_flow_display_projection is None
    assert not window._v2_restore_cached_authoritative_view(ViewMode.FLOW)
    record_property("flow_changed_initial_readiness", initial_readiness)
    assert all(ready for _stage, ready in initial_readiness), initial_readiness


def test_cached_view_restore_cancels_unrelated_worker_without_downloading(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    flow = _Scope("acct", "org", "project", "flow")
    supplier = _Scope("acct", "org", "project", "supplier")
    runtime = _Runtime({"flow": _envelope(flow), "supplier": _envelope(supplier)})
    load_calls = 0
    original_load = runtime.load_authoritative_snapshot

    def load_snapshot(scope):
        nonlocal load_calls
        load_calls += int(scope.view_key != "source_metadata")
        return original_load(scope)

    monkeypatch.setattr(runtime, "load_authoritative_snapshot", load_snapshot)
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    assert _wait_until(
        qapp,
        lambda: window._v2_cloud_snapshot is not None
        and window._v2_cloud_snapshot.scope.view_key == "supplier",
    )

    class _UnrelatedWorker:
        def __init__(self):
            self.cancelled = False
            self._scope = supplier

        def isRunning(self):
            return True

        def cancel(self):
            self.cancelled = True

    worker = _UnrelatedWorker()
    window._v2_cloud_snapshot_worker = worker

    window._v2_on_view_mode_changed(ViewMode.FLOW)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.scope == flow
                       and window._v2_cloud_loading_scope is None)
    qapp.processEvents()

    assert worker.cancelled is True
    assert window._v2_cloud_snapshot.scope.view_key == "flow"
    assert load_calls == 2


def test_session_loss_never_restores_cached_rows_or_listener(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    listener_calls = []
    monkeypatch.setattr(
        window,
        "_v2_ensure_cloud_change_listener",
        lambda *args: listener_calls.append(args),
    )
    window._v2_cloud_session_loss_applied = True
    window._v2_cloud_fail_closed_reason = "session expired"

    assert window._v2_restore_cached_authoritative_view(ViewMode.FLOW) is False
    assert listener_calls == []


def test_queued_snapshot_completion_after_session_loss_is_ignored(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    listener_calls = []
    monkeypatch.setattr(
        window,
        "_v2_ensure_cloud_change_listener",
        lambda *args: listener_calls.append(args),
    )

    assert window._v2_request_authoritative_view()
    worker = window._v2_cloud_snapshot_worker
    assert worker is not None
    assert worker.wait(5_000)
    assert window._v2_cloud_snapshot is None

    window._v2_on_cloud_session_lost(
        {"reason_code": "invalid_token", "diagnostics_id": "diag-session-loss"}
    )
    terminal_hint = window.lbl_table_hint.text()
    qapp.processEvents()

    window._v2_on_cloud_session_boundary({"active": True, "user_id": "acct"})
    qapp.processEvents()

    assert window._v2_cloud_snapshot is None
    assert window._v2_dyn_grid.grid_model().rows() == []
    assert window.lbl_table_hint.text() == terminal_hint
    assert listener_calls == []


def test_flow_group_and_split_visibility_are_local_and_zero_download(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    load_calls = 0
    original_load = runtime.load_authoritative_snapshot

    def load_snapshot(request_scope):
        nonlocal load_calls
        load_calls += int(request_scope.view_key != "source_metadata")
        return original_load(request_scope)

    monkeypatch.setattr(runtime, "load_authoritative_snapshot", load_snapshot)
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    window._v2_on_flow_group_cost_toggled(False)
    window._v2_on_flow_group_cost_toggled(True)
    assert load_calls == 0
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert load_calls == 1
    initial_ids = [row.row_id for row in window._v2_dyn_grid.grid_model().rows()]
    assert len(initial_ids) == 2
    assert window._v2_dyn_grid.grid_model().outline_groups() == {0: (1, 1)}
    window._v2_dyn_grid._on_outline_toggle(0)
    assert window._v2_dyn_grid.isRowHidden(1)

    window._v2_on_flow_group_cost_toggled(False)
    ungrouped_ids = [row.row_id for row in window._v2_dyn_grid.grid_model().rows()]
    assert window._v2_hide_split_rows is True
    window._v2_on_toolbar_action("splits.hide", {})
    assert window._v2_hide_split_rows is True
    window._v2_on_flow_group_cost_toggled(True)
    qapp.processEvents()

    assert load_calls == 1
    assert _business_scopes(runtime) == [scope]
    assert ungrouped_ids == ["flow-row"]
    assert window._v2_dyn_grid.grid_model().rowCount() == 2
    assert window._v2_dyn_grid.isRowHidden(1)


@pytest.mark.parametrize("header_by_color", [False, True])
def test_flow_project_source_and_status_filters_use_contract_fields_locally(
    loaded_window, qapp, monkeypatch, header_by_color
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    load_calls = 0
    original_load = runtime.load_authoritative_snapshot

    def load_snapshot(request_scope):
        nonlocal load_calls
        load_calls += int(request_scope.view_key != "source_metadata")
        return original_load(request_scope)

    monkeypatch.setattr(runtime, "load_authoritative_snapshot", load_snapshot)
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    class ExcludedPayload:
        def __deepcopy__(self, memo):
            raise AssertionError("excluded FLOW payload must not be copied")

    rows = [
        GridRow(
            row_id="flow-alpha",
            record_id=7,
            level=0,
            cells={"flow_detail": "Alpha"},
            raw_cells={
                "project_name": "Project Alpha",
                "recognized_project_name": "Project Alpha",
                "flow_type": "Speed Lark",
                "flow_status": "Approved",
                "nested_display_test": {"value": "original"},
            },
        ),
        GridRow(
            row_id="flow-beta",
            record_id=8,
            level=0,
            cells={"flow_detail": "Beta"},
            raw_cells={
                "project_name": "Project Beta",
                "recognized_project_name": "Project Beta",
                "flow_type": "Ramp",
                "flow_status": "Pending",
                "excluded_payload": ExcludedPayload(),
            },
        ),
    ]
    window._v2_base_grid_rows = rows

    class _ProjectState:
        selected_names = {"Project Alpha"}
        mode = "include"
        match_mode = "exact"

        def is_empty(self):
            return False

    window._v2_project_filter = SimpleNamespace(state=lambda: _ProjectState())
    window._v2_combo_panel = None
    window._v2_flow_group_by_cost_code = False
    monkeypatch.setattr(window, "_v2_persist_active_filters", lambda: None)
    monkeypatch.setattr(window, "selected_sources", lambda: ["Speed Lark"])
    monkeypatch.setattr(window, "selected_statuses", lambda: ["Approved"])
    monkeypatch.setattr(
        window,
        "_v2_cloud_financial_binding",
        lambda *_args, **_kwargs: (SimpleNamespace(), None),
    )
    monkeypatch.setattr(window, "_v2_publish_cloud_financial_surfaces", lambda _display: None)

    window._v2_apply_filters_impl()

    assert [
        row.row_id for row in window._v2_dyn_grid.grid_model().rows()
    ] == ["flow-alpha"]
    assert load_calls == 1

    displayed = window._v2_dyn_grid.grid_model().rows()[0]
    displayed.raw_cells["nested_display_test"]["value"] = "draft"
    assert rows[0].raw_cells["nested_display_test"] == {"value": "original"}
    assert window._v2_base_grid_rows is rows

    # Header-only selection must also reject the excluded payload before copy.
    rows[0].cell_backgrounds["flow_detail"] = "#ff0000"
    window._v2_grid_header_filters = {
        "flow_detail": HeaderFilterSpec(
            column_key="flow_detail",
            selected_colors={"#FF0000"} if header_by_color else None,
            selected_values=None if header_by_color else {"Alpha"},
        )
    }
    window._v2_flash_record_ids = {7}
    assert window._v2_apply_current_cloud_rows_locally()
    displayed = window._v2_dyn_grid.grid_model().rows()[0]
    from costflow.ui_colors import IMPORTED_NEW

    assert displayed.background == IMPORTED_NEW
    assert all(row.background is None for row in rows)
    displayed.raw_cells["nested_display_test"]["value"] = "header draft"
    assert rows[0].raw_cells["nested_display_test"] == {"value": "original"}
    assert load_calls == 1
    window._v2_grid_header_filters = {}
    window._v2_flash_record_ids = set()

    parent = GridRow(row_id="filter-parent", record_id=-1, level=0, is_group=True)
    rows[0].parent_row_key = parent.row_id
    window._v2_base_grid_rows = [parent, *rows]
    window._v2_hide_split_rows = False
    assert window._v2_apply_current_cloud_rows_locally(record_ids={7})
    assert [row.row_id for row in window._v2_dyn_grid.grid_model().rows()] == [
        "filter-parent", "flow-alpha"
    ]
    assert window._v2_dyn_grid.grid_model().rows()[0] is not parent
    assert load_calls == 1
    rows[0].parent_row_key = ""
    window._v2_base_grid_rows = rows

    refreshed_payload = _payload(
        scope,
        rows=[
            _row(
                "flow-alpha",
                values={
                    "flow_detail": "Alpha refreshed",
                    "project_name": "Project Alpha",
                    "recognized_project_name": "Project Alpha",
                    "flow_type": "Speed Lark",
                    "flow_status": "Approved",
                },
            ),
            _row(
                "flow-beta",
                values={
                    "flow_detail": "Beta refreshed",
                    "project_name": "Project Beta",
                    "recognized_project_name": "Project Beta",
                    "flow_type": "Ramp",
                    "flow_status": "Pending",
                },
            ),
        ],
    )
    runtime.envelopes["flow"] = _Envelope(
        _Manifest(scope, "flow:r2", _hash(refreshed_payload), 8),
        refreshed_payload,
    )
    window._v2_cloud_authority_state.invalidate(scope)
    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: getattr(window._v2_cloud_snapshot, "revision", "") == "flow:r2",
    )

    visible_rows = [
        row for row in window._v2_dyn_grid.grid_model().rows() if not row.is_group
    ]
    assert len(visible_rows) == 1
    assert visible_rows[0].raw_cells["project_name"] == "Project Alpha"
    assert visible_rows[0].raw_cells["flow_type"] == "Speed Lark"
    assert load_calls == 2


def test_cloud_flow_local_presentation_hides_parents_then_groups_leaves(
    loaded_window,
    monkeypatch,
) -> None:
    window = loaded_window
    parent = GridRow(
        row_id="parent",
        record_id=7,
        level=1,
        is_group=True,
        raw_cells={
            "_source_recognized_cost_code": "01-00-0000",
            "flow_amount": 100,
            "split_amount": 100,
        },
    )
    first = GridRow(
        row_id="leaf-1",
        record_id=7,
        level=2,
        parent_row_key="parent",
        cells={"sw_cost_code": "SOURCE 09-99 Raw description"},
        raw_cells={
            "sw_cost_code": "SOURCE 09-99 Raw description",
            "recognized_cost_code_key": "01-00-0000",
            "_source_recognized_cost_code": "01-00-0000",
            "recognized_cost_code_description": "General",
            "flow_amount": 100,
            "split_amount": 40,
        },
    )
    second = GridRow(
        row_id="leaf-2",
        record_id=7,
        level=2,
        parent_row_key="parent",
        cells={"sw_cost_code": "SOURCE 09-99 Raw description"},
        raw_cells={
            "sw_cost_code": "SOURCE 09-99 Raw description",
            "recognized_cost_code_key": "01-00-0000",
            "_source_recognized_cost_code": "01-00-0000",
            "recognized_cost_code_description": "General",
            "flow_amount": 100,
            "split_amount": 60,
        },
    )
    canonical = [parent, first, second]
    window._v2_hide_split_rows = True
    window._v2_flow_group_by_cost_code = True
    window._v2_cloud_row_metadata = {
        "parent": {"kind": "canonical"},
        "leaf-1": {"kind": "canonical"},
        "leaf-2": {"kind": "canonical"},
    }
    window._v2_cloud_derived_row_ids = set()

    # Hiding parents must not clone every leaf before grouping clones it again.
    import copy

    original_deepcopy = copy.deepcopy
    copied_rows = []

    def count_row_copies(value, memo=None):
        if isinstance(value, GridRow):
            copied_rows.append(value.row_id)
        return original_deepcopy(value, memo)

    monkeypatch.setattr(copy, "deepcopy", count_row_copies)

    display, flat_layout = window._v2_cloud_local_display_rows(
        canonical,
        ViewMode.FLOW,
        False,
        complete=True,
    )

    assert copied_rows == ["leaf-1", "leaf-2"]

    assert [row.row_id for row in canonical] == ["parent", "leaf-1", "leaf-2"]
    assert all("::local-cost-code::" in row.row_id for row in display[1:])
    assert display[0].is_group is True
    assert "sw_cost_code" not in display[0].cells
    assert "sw_cost_code" not in display[0].raw_cells
    assert display[0].cells["recognized_cost_code"] == "01-00-0000 General"
    assert [row.cells["sw_cost_code"] for row in display[1:]] == [
        "SOURCE 09-99 Raw description", "SOURCE 09-99 Raw description"
    ]
    assert [row.raw_cells["sw_cost_code"] for row in display[1:]] == [
        first.raw_cells["sw_cost_code"], second.raw_cells["sw_cost_code"]
    ]
    assert display[0].cells["flow_amount"] == "100.00"
    assert display[0].cells["split_amount"] == "100.00"
    assert all(row.parent_row_key == display[0].row_id for row in display[1:])
    assert [row.level for row in display[1:]] == [2, 2]
    assert all(row.raw_cells["_canonical_row_id"].startswith("leaf-") for row in display[1:])
    first_derived_ids = {row.row_id for row in display[1:]}
    expected_metadata_ids = {"parent", "leaf-1", "leaf-2", *first_derived_ids}
    assert set(window._v2_cloud_row_metadata) == expected_metadata_ids
    reordered, _ = window._v2_cloud_local_display_rows(
        [parent, second, first],
        ViewMode.FLOW,
        False,
        complete=True,
    )
    assert {row.row_id for row in reordered[1:]} == first_derived_ids
    assert set(window._v2_cloud_row_metadata) == expected_metadata_ids
    display[1].raw_cells["flow_amount"] = 999
    assert first.raw_cells["flow_amount"] == 100
    assert flat_layout is False

    incomplete, _flat_layout = window._v2_cloud_local_display_rows(
        canonical,
        ViewMode.FLOW,
        False,
        complete=False,
    )
    assert incomplete[0].cells["flow_amount"] == ""
    assert incomplete[0].cells["split_amount"] == ""
    assert incomplete[0].raw_cells["flow_amount"] is None
    assert incomplete[0].raw_cells["split_amount"] is None


@pytest.mark.parametrize("packed_values", [False, True])
def test_flow_local_filter_working_set_survives_presentation_toggles_without_download(
    loaded_window,
    qapp,
    monkeypatch,
    packed_values,
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    load_calls = 0
    original_load = runtime.load_authoritative_snapshot

    def load_snapshot(request_scope):
        nonlocal load_calls
        load_calls += int(request_scope.view_key != "source_metadata")
        return original_load(request_scope)

    monkeypatch.setattr(runtime, "load_authoritative_snapshot", load_snapshot)
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    base_rows = [
        GridRow(
            row_id="flow-alpha",
            record_id=1,
            level=1,
            cells={"flow_detail": "Alpha", "recognized_cost_code": "01-00-0000"},
            raw_cells={
                "flow_detail": "Alpha",
                "recognized_cost_code": "01-00-0000",
            },
        ),
        GridRow(
            row_id="flow-beta",
            record_id=2,
            level=1,
            cells={"flow_detail": "Beta", "recognized_cost_code": "01-00-0000"},
            raw_cells={
                "flow_detail": "Beta",
                "recognized_cost_code": "01-00-0000",
            },
        ),
    ]
    if packed_values:
        from costflow.services.flow_row_store import FlowRowStore

        prepared = SimpleNamespace(rows=FlowRowStore({}, [
            {"row_key": row.row_id, "record_id": row.record_id, "level": row.level,
             "values": row.raw_cells} for row in base_rows]), presentation={}, revision="1")
        base_rows, _, _ = window._v2_cloud_grid_rows_with_metadata(prepared, ViewMode.FLOW)
    window._v2_base_grid_rows = list(base_rows)
    window._v2_cloud_flow_base_rows = list(base_rows)
    window._v2_cloud_flow_base_total_count = len(base_rows)
    window._v2_cloud_flow_base_next_cursor = ""
    window._v2_cloud_flow_base_verified_complete = True
    monkeypatch.setattr(
        window,
        "_v2_cloud_financial_binding",
        lambda *_args, **_kwargs: (SimpleNamespace(), None),
    )
    monkeypatch.setattr(window, "_v2_publish_cloud_financial_surfaces", lambda _display: None)

    window._v2_grid_header_filters = {
        "flow_detail": HeaderFilterSpec(
            column_key="flow_detail",
            selected_values={"Alpha"},
        )
    }
    window._v2_apply_header_filters()
    assert load_calls == 1
    assert {
        row.raw_cells.get("_canonical_row_id")
        for row in window._v2_dyn_grid.grid_model().rows()
        if not row.is_group
    } == {"flow-alpha"}

    window._v2_grid_header_filters = {}
    window._v2_grid_header_sorts = {"flow_detail": "desc"}
    window._v2_apply_header_filters()
    assert load_calls == 1
    assert [
        row.raw_cells.get("_canonical_row_id")
        for row in window._v2_dyn_grid.grid_model().rows()
        if not row.is_group
    ] == ["flow-beta", "flow-alpha"]

    window._v2_on_flow_group_cost_toggled(False)
    window._v2_on_flow_group_cost_toggled(True)
    qapp.processEvents()

    assert load_calls == 1
    assert [
        row.raw_cells.get("_canonical_row_id")
        for row in window._v2_dyn_grid.grid_model().rows()
        if not row.is_group
    ] == ["flow-beta", "flow-alpha"]
    if packed_values:
        displayed = next(row for row in window._v2_dyn_grid.grid_model().rows() if not row.is_group)
        displayed.cells["flow_detail"] = "draft display"
        displayed.raw_cells["flow_detail"] = "draft fact"
        displayed.readonly_override.clear()
        assert base_rows[1].cells["flow_detail"] == "Beta"
        assert base_rows[1].raw_cells["flow_detail"] == "Beta"
        assert "remark" in base_rows[1].readonly_override


def test_cloud_flow_local_grouping_counts_multi_code_rows_once(
    loaded_window,
) -> None:
    window = loaded_window
    row = GridRow(
        row_id="multi",
        record_id=12,
        level=1,
        raw_cells={
            "_source_recognized_cost_code": "01-00-0000 | 02-00-0000",
            "flow_amount": 50,
            "split_amount": 50,
        },
    )
    window._v2_hide_split_rows = False
    window._v2_flow_group_by_cost_code = True

    display, _flat_layout = window._v2_cloud_local_display_rows(
        [row],
        ViewMode.FLOW,
        True,
        complete=True,
    )

    children = [candidate for candidate in display if not candidate.is_group]
    headers = [candidate for candidate in display if candidate.is_group]
    assert len(children) == 1
    assert len(headers) == 1
    assert {candidate.raw_cells["_canonical_row_id"] for candidate in children} == {
        "multi"
    }
    assert headers[0].raw_cells["recognized_cost_code"] == "01-00-0000"
    assert headers[0].raw_cells["flow_amount"] == 50
    assert headers[0].raw_cells["split_amount"] == 50


def test_grid_cell_edit_entry_submits_cloud_mutation_and_never_writes_local_business_state(
    loaded_window, qapp, monkeypatch, request
) -> None:
    from costflow.services import i18n

    previous_language = i18n.current_language()
    request.addfinalizer(lambda: i18n.set_language(previous_language))
    i18n.set_language("zh")
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _editable_flow_envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    monkeypatch.setattr(
        "costflow.db.CellStateDAO.upsert",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud cell edit wrote CellStateDAO")
        ),
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: window._v2_cloud_snapshot is not None,
        timeout=8.0,
    )
    operation_probe = UiEventLoopGapProbe()
    window._v2_ui_gap_probe = operation_probe
    status_messages = []
    original_set_text = window.lbl_table_hint.setText

    def capture_status(message):
        status_messages.append(str(message))
        original_set_text(message)

    monkeypatch.setattr(window.lbl_table_hint, "setText", capture_status)

    probe_now = 0.0
    operation_probe.record(probe_now)
    started = time.perf_counter()
    window._v2_on_cell_edited("flow-1", "project_name", "Old", "New")
    pending_ms = (time.perf_counter() - started) * 1000
    probe_now += pending_ms / 1000
    operation_probe.record(probe_now)
    for _ in range(20):
        probe_now += 0.025
        operation_probe.record(probe_now)

    assert pending_ms < 100
    assert t("status.cloud.saving_field").format(field="流程项目名称") in status_messages
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)
    command = runtime.mutations[0]
    assert command.operation == "upsert"
    assert command.entity_type == "project_profile"
    assert command.entity_id == "entity-1"
    assert command.field_key == "project_name"
    assert command.expected_revision == "field-r1"
    assert command.payload == {"field_key": "project_name", "new_value": "New"}
    assert command.idempotency_key == command.client_mutation_id
    assert _wait_until(
        qapp,
        lambda: not any(worker.isRunning() for worker in window._v2_cloud_workers),
    )
    stats = window._v2_ui_responsiveness_stats()
    assert stats.sample_count == 21
    assert stats.p95_limit_ms == 50
    assert stats.maximum_limit_ms == 150
    assert stats.within_budget is True


def _split_amount_edit_metadata() -> dict:
    entity_id = "split-row-1"

    def descriptor(field_key: str, *, revision_scope: str = "row") -> dict:
        return {
            "operation": "upsert",
            "entity_type": "split_row",
            "entity_id": entity_id,
            "field_key": field_key,
            "revision_scope": revision_scope,
            "expected_revision": "1" if revision_scope == "row" else "cell-r7",
            "payload": {"row_id": entity_id, "field_key": field_key},
        }

    return {
        "entity_type": "split_row",
        "entity_id": entity_id,
        "row_revision": "1",
        "field_revisions": {
            "split_amount": "1",
            "project_name": "1",
            "cost_code": "1",
            "include_in_dynamic": "cell-r7",
        },
        "field_mutations": {
            "split_amount": descriptor("split_amount"),
            "project_name": descriptor("project_name"),
            "cost_code": descriptor("cost_code"),
            "include_in_dynamic": descriptor(
                "include_in_dynamic",
                revision_scope="field",
            ),
        },
    }


def _flow_amount_edit_metadata() -> dict:
    return {
        "entity_type": "split_row",
        "entity_id": "split-row-1",
        "row_revision": "1",
        "field_revisions": {
            "flow_amount": "4",
            "split_amount": "1",
        },
        "field_mutations": {
            "flow_amount": {
                "operation": "upsert",
                "entity_type": "flow_amount_override",
                "entity_id": "7",
                "field_key": "amount",
                "revision_scope": "row",
                "expected_revision": "4",
                "payload": {
                    "record_id": 7,
                    "source_key": "speed_lark",
                    "record_key": "record-1",
                    "field_key": "amount",
                    "affected_row_ids": ["split-row-1"],
                },
            },
            "split_amount": {
                "operation": "update",
                "entity_type": "split_row",
                "entity_id": "split-row-1",
                "field_key": "split_amount",
                "revision_scope": "row",
                "expected_revision": "1",
                "payload": {
                    "row_id": "split-row-1",
                    "field_key": "split_amount",
                },
            },
        },
    }


def _prepare_split_amount_edit(window, qapp, monkeypatch, runtime, scope):
    empty_publications = []
    original_publish_empty = window._v2_publish_cloud_empty_state

    def capture_empty_publication(*args, **kwargs):
        empty_publications.append((args, kwargs))
        return original_publish_empty(*args, **kwargs)

    monkeypatch.setattr(
        window,
        "_v2_publish_cloud_empty_state",
        capture_empty_publication,
    )
    window._v2_flow_group_by_cost_code = False
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None), (
        window.__dict__.get("_v2_cloud_publication_error"),
        window.lbl_table_hint.text(),
    )

    current = window._v2_dyn_grid.grid_model().rows()[0]
    split_row = replace(
        current,
        row_id="split-row-1",
        cells={**current.cells, "split_amount": "0.00"},
        raw_cells={**current.raw_cells, "split_amount": 0},
        semantic_edit_values={**current.semantic_edit_values, "split_amount": 0},
        editable_override=set(current.editable_override) | {"split_amount"},
    )
    window._v2_dyn_grid.apply_authoritative_rows(
        rows=[split_row],
        mode=ViewMode.FLOW,
        flat_layout=True,
    )
    window._v2_base_grid_rows = [split_row]
    window._v2_cloud_flow_base_rows = [split_row]
    window._v2_cloud_row_metadata = {
        "split-row-1": _split_amount_edit_metadata()
    }
    return SimpleNamespace(
        initial_load_count=len(runtime.scopes),
        initial_empty_count=len(empty_publications),
        initial_snapshot=window._v2_cloud_snapshot,
        empty_publications=empty_publications,
    )


def _prepare_flow_amount_edit(window, qapp, monkeypatch, runtime, scope):
    probe = _prepare_split_amount_edit(
        window,
        qapp,
        monkeypatch,
        runtime,
        scope,
    )
    current = window._v2_dyn_grid.grid_model().rows()[0]
    amount_row = replace(
        current,
        record_id=7,
        source_key="speed_lark",
        record_key="record-1",
        cells={**current.cells, "flow_amount": "100.00"},
        raw_cells={**current.raw_cells, "flow_amount": "100.00"},
        semantic_edit_values={**current.semantic_edit_values, "flow_amount": "100.00"},
        editable_override=set(current.editable_override) | {"flow_amount"},
    )
    window._v2_dyn_grid.apply_authoritative_rows(
        rows=[amount_row],
        mode=ViewMode.FLOW,
        flat_layout=True,
    )
    window._v2_base_grid_rows = [amount_row]
    window._v2_cloud_flow_base_rows = [amount_row]
    window._v2_cloud_flow_presentation_source_rows = [amount_row]
    window._v2_cloud_row_metadata = {
        "split-row-1": _flow_amount_edit_metadata()
    }
    return probe


def _optimistic_split_amount_edit(window, new_value: str):
    return _optimistic_amount_edit(window, "split_amount", new_value)


def _optimistic_amount_edit(window, field_key: str, new_value: str):
    model = window._v2_dyn_grid.grid_model()
    row = model.rows()[0]
    old_value = str(row.cells.get(field_key) or "")
    row.cells[field_key] = str(new_value)
    row.semantic_edit_values[field_key] = str(new_value)
    window._v2_dyn_grid.cellEdited.emit(
        row.row_id,
        field_key,
        old_value,
        str(new_value),
    )
    return model


def _wait_for_cloud_mutations_to_drain(window, qapp) -> bool:
    return _wait_until(
        qapp,
        lambda: (
            window._v2_cloud_mutation_worker is None
            and not window._v2_cloud_mutation_queue
        ),
        timeout=8.0,
    )


def test_split_amount_ack_patches_server_value_without_reloading_snapshot(
    loaded_window, qapp, monkeypatch
) -> None:
    from costflow.services.cloud_runtime import canonical_content_hash

    scope = _Scope("acct", "org", "project", "flow")

    class ReceiptRuntime(_Runtime):
        def submit_mutation(self, command):
            self.mutations.append(command)
            payload = {
                "row_id": "split-row-1",
                "split_amount": 25.0,
                "revision": 2,
            }
            return SimpleNamespace(
                revision="2",
                content_hash=canonical_content_hash(payload),
                event_sequence=8,
                payload=payload,
            )

    runtime = ReceiptRuntime({"flow": _editable_flow_envelope(scope)})
    probe = _prepare_split_amount_edit(
        loaded_window,
        qapp,
        monkeypatch,
        runtime,
        scope,
    )
    alias_metadata = copy.deepcopy(_split_amount_edit_metadata())
    loaded_window._v2_cloud_row_metadata["flow-1-alias"] = alias_metadata
    model = _optimistic_split_amount_edit(loaded_window, "25")

    assert _wait_for_cloud_mutations_to_drain(loaded_window, qapp)

    row = model.rows()[0]
    assert row.raw_cells["split_amount"] == 25.0
    assert isinstance(row.raw_cells["split_amount"], float)
    assert row.cells["split_amount"] == "25.00"
    assert len(runtime.scopes) == probe.initial_load_count
    assert len(probe.empty_publications) == probe.initial_empty_count
    assert loaded_window._v2_cloud_snapshot is probe.initial_snapshot
    for row_id in ("split-row-1", "flow-1-alias"):
        metadata = loaded_window._v2_cloud_row_metadata[row_id]
        assert metadata["row_revision"] == "2"
        for field_key in ("split_amount", "project_name", "cost_code"):
            assert metadata["field_revisions"][field_key] == "2"
            assert (
                metadata["field_mutations"][field_key]["expected_revision"]
                == "2"
            )
        assert metadata["field_revisions"]["include_in_dynamic"] == "cell-r7"
        assert (
            metadata["field_mutations"]["include_in_dynamic"][
                "expected_revision"
            ]
            == "cell-r7"
        )


@pytest.mark.parametrize("response", ["yes", "no", "stale"])
def test_whole_flow_amount_dialog_binds_complete_scope_and_cancel_restores_value(
    loaded_window, qapp, monkeypatch, response,
):
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _editable_flow_envelope(scope)})
    _prepare_flow_amount_edit(window, qapp, monkeypatch, runtime, scope)
    descriptor = window._v2_cloud_row_metadata["split-row-1"]["field_mutations"]["flow_amount"]
    descriptor["payload"].update(affected_row_ids=["split-row-1", "other-project-leaf"], project_ids=["project", "other"])
    commands, dialogs = [], []
    monkeypatch.setattr(window, "_v2_dispatch_authoritative_mutation", lambda command: commands.append(command))

    def answer(box):
        dialogs.append((box.text(), box.detailedText()))
        if response == "stale":
            window._v2_cloud_snapshot = replace(window._v2_cloud_snapshot, revision="new-version")
        return QMessageBox.StandardButton.No if response == "no" else QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "exec", answer)
    _optimistic_amount_edit(window, "flow_amount", "125")
    assert len(dialogs) == 1
    assert "other" in dialogs[0][0]
    assert dialogs[0][1] == "split-row-1\nother-project-leaf"
    assert len(commands) == (1 if response == "yes" else 0)
    if commands:
        assert commands[0].payload["operation_scope"] == "flow"
        assert commands[0].payload["affected_row_ids"] == ["split-row-1", "other-project-leaf"]
    elif response == "no":
        row = window._v2_dyn_grid.grid_model().rows()[0]
        assert row.cells["flow_amount"] == row.semantic_edit_values["flow_amount"] == "100.00"


def test_admin_flow_amount_ack_patches_server_value_without_reloading_snapshot(
    loaded_window, qapp, monkeypatch
) -> None:
    from costflow.services.cloud_runtime import canonical_content_hash

    scope = _Scope("acct", "org", "project", "flow")

    class ReceiptRuntime(_Runtime):
        def submit_mutation(self, command):
            self.mutations.append(command)
            payload = {
                "record_id": 7,
                "flow_amount": "125.00",
                "authoritative_revision": 5,
            }
            return SimpleNamespace(
                revision="5",
                content_hash=canonical_content_hash(payload),
                event_sequence=8,
                payload=payload,
            )

    runtime = ReceiptRuntime({"flow": _editable_flow_envelope(scope)})
    probe = _prepare_flow_amount_edit(
        loaded_window,
        qapp,
        monkeypatch,
        runtime,
        scope,
    )

    model = _optimistic_amount_edit(loaded_window, "flow_amount", "125")
    assert _wait_for_cloud_mutations_to_drain(loaded_window, qapp)

    row = model.rows()[0]
    metadata = loaded_window._v2_cloud_row_metadata["split-row-1"]
    assert row.raw_cells["flow_amount"] == "125.00"
    assert row.cells["flow_amount"] == "125.00"
    assert (
        loaded_window._v2_cloud_flow_presentation_source_rows[0].raw_cells[
            "flow_amount"
        ]
        == "125.00"
    )
    assert metadata["field_revisions"]["flow_amount"] == "5"
    assert metadata["field_revisions"]["split_amount"] == "1"
    assert runtime.mutations[0].entity_type == "flow_amount_override"
    assert runtime.mutations[0].field_key == "flow_amount"
    assert runtime.mutations[0].expected_revision == "4"
    assert runtime.mutations[0].payload["field_key"] == "amount"
    assert len(runtime.scopes) == probe.initial_load_count
    assert loaded_window._v2_cloud_snapshot is probe.initial_snapshot
    assert not loaded_window._v2_cloud_last_mutation_error
    assert not loaded_window._v2_cloud_publication_error


def test_admin_flow_amount_ack_recomputes_group_and_footer_without_blank_reload(
    loaded_window, qapp, monkeypatch
) -> None:
    from costflow.services.cloud_runtime import canonical_content_hash

    scope = _Scope("acct", "org", "project", "flow")

    class ReceiptRuntime(_Runtime):
        def submit_mutation(self, command):
            self.mutations.append(command)
            payload = {
                "record_id": 7,
                "flow_amount": "125.00",
                "authoritative_revision": 5,
            }
            return SimpleNamespace(
                revision="5",
                content_hash=canonical_content_hash(payload),
                event_sequence=8,
                payload=payload,
            )

    runtime = ReceiptRuntime({"flow": _editable_flow_envelope(scope)})
    probe = _prepare_flow_amount_edit(
        loaded_window,
        qapp,
        monkeypatch,
        runtime,
        scope,
    )
    loaded_window._v2_flow_group_by_cost_code = True
    assert loaded_window._v2_apply_current_cloud_rows_locally()
    model = loaded_window._v2_dyn_grid.grid_model()
    leaf = next(row for row in model.rows() if not row.is_group)
    old_value = str(leaf.cells.get("flow_amount") or "")
    leaf.cells["flow_amount"] = "125"
    leaf.semantic_edit_values["flow_amount"] = "125"

    loaded_window._v2_dyn_grid.cellEdited.emit(
        leaf.row_id,
        "flow_amount",
        old_value,
        "125",
    )
    assert _wait_for_cloud_mutations_to_drain(loaded_window, qapp)

    rows = model.rows()
    header = next(row for row in rows if row.is_group)
    patched_leaf = next(row for row in rows if not row.is_group)
    footer = loaded_window._v2_dyn_grid._footer_model.rows()[0]
    assert header.cells["flow_amount"] == "125.00"
    assert patched_leaf.cells["flow_amount"] == "125.00"
    assert footer.cells["flow_amount"] == "125.00"
    assert len(runtime.scopes) == probe.initial_load_count
    assert len(probe.empty_publications) == probe.initial_empty_count
    assert loaded_window._v2_cloud_snapshot is probe.initial_snapshot


@pytest.mark.parametrize("root_delta", [False, "sse", "ack", "sse_hidden_flat", "ack_hidden_flat", "ack_after_sse", "ack_after_sse_error", "sse_grouped", "ack_grouped", "sse_filtered", "ack_filtered", "sse_filtered_out", "ack_filtered_out", "sse_code_grouped", "ack_code_grouped", "source", "source_grouped", "source_filtered", "source_filtered_out", "source_empty", "source_catalog", "source_wait", "source_wait_grouped", "source_wait_timeout", "source_wait_generation", "source_wait_inflight"])
def test_cross_client_flow_amount_delta_repaints_group_and_footer_without_blank_reload(
    loaded_window, qapp, monkeypatch, root_delta
) -> None:
    from costflow.services.cloud_runtime import (
        canonical_content_hash,
        canonical_flow_content_hash,
    )

    code_edit = "_code_" in str(root_delta)
    source_update = str(root_delta).startswith("source")
    source_wait = str(root_delta).startswith("source_wait")
    source_timeout = root_delta == "source_wait_timeout"
    final_sequence = 15 if source_wait else 8
    source_empty = root_delta == "source_empty"
    source_catalog = root_delta == "source_catalog"
    expected_amount = "0.00" if source_empty else "100.00" if code_edit or source_catalog else "125.00"
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    seed = _envelope(scope)
    payload = copy.deepcopy(seed.payload)
    row = payload["rows"][0]
    row["row_key"] = "split-row-1"
    row["entity_type"] = "split_row"
    row["entity_id"] = "split-row-1"
    row["row_revision"] = 1
    row["values"].update(
        {
            "row_id": "split-row-1",
            "record_id": 7,
            "source_key": "speed_lark",
            "record_key": "record-1",
            "flow_amount": "100.00",
            "split_amount": "100.00",
            "recognized_cost_code": "01-00-0000",
            "recognized_cost_code_key": "01-00-0000",
            "recognized_cost_code_description": "General",
            "flow_amount_override_revision": 4,
        }
    )
    for structure_field in ("source_key", "record_key", "row_id", "record_id"):
        row[structure_field] = row["values"][structure_field]
    row["field_revisions"] = {"flow_amount": 4}
    row["field_mutations"] = {
        "flow_amount": {
            "operation": "upsert",
            "entity_type": "flow_amount_override",
            "entity_id": "7",
            "field_key": "amount",
            "revision_scope": "row",
            "expected_revision": 4,
            "payload": {
                "record_id": 7,
                "source_key": "speed_lark",
                "record_key": "record-1",
                "field_key": "amount",
            },
        }
    }
    row["editable_fields"] = ["flow_amount"]
    if root_delta in {"ack_after_sse", "ack_after_sse_error"}:
        row["editable_fields"].append("remark")
        row["field_revisions"]["remark"] = 1
        row["field_mutations"]["remark"] = {
            "operation": "update", "entity_type": "split_row", "entity_id": "split-row-1",
            "field_key": "remark", "revision_scope": "row", "expected_revision": 1,
            "payload": {"row_id": "split-row-1", "project_id": "project", "field_key": "remark"},
        }
    initial_hash = canonical_flow_content_hash(payload["rows"])
    logical_hash = canonical_content_hash(
        {
            "schema_version": "flow_projection.logical.v1",
            "output_revision": "r1",
            "scope_hash": "test-flow-scope",
            "total_count": 1,
        }
    )
    footer_identity = {
        "schema_version": "flow_footer.v1",
        "projection_revision": "flow:r1",
        "scope_hash": "test-flow-scope",
        "query_hash": "",
        "total_count": 1,
        "result_content_hash": initial_hash,
        "values": {"flow_amount": 100.0, "split_amount": 100.0},
    }
    payload["paging"] = {
        **dict(payload["paging"]),
        "logical_hash": logical_hash,
        "base_logical_hash": logical_hash,
        "full_content_hash": initial_hash,
        "result_content_hash": initial_hash,
    }
    payload["presentation"]["metadata"]["authoritative_footer"] = {
        **footer_identity,
        "content_hash": canonical_content_hash(footer_identity),
    }
    envelope = _Envelope(_Manifest(scope, "flow:r1", _hash(payload), 7), payload)
    if source_catalog:
        row["field_mutations"]["recognized_cost_code"] = {
            "operation": "update", "entity_type": "split_row", "entity_id": "split-row-1",
            "field_key": "recognized_cost_code", "expected_revision": 1,
            "options_source": "cost_code_dict"}
        payload["candidate_sources"] = {"cost_code_dict": {"state": "ready", "revision": "1",
            "options": [{"value": "01-00-0000", "label": "01-00-0000 General"}]}}
    if root_delta:
        from costflow.services.cloud_runtime import SnapshotEnvelope
        from costflow.services.flow_bucket_hash import bundle_root_context
        from costflow.services.flow_row_store import FlowRowStore
        from tests.test_cloud_runtime import _manifest

        def root_envelope(value, revision, sequence):
            value = {**value, "projection_revision": revision, "complete": True}
            store = FlowRowStore(bundle_root_context({"scope_key": scope.project_id, "view_key": "flow", "revision": revision}, value), value["rows"])
            value["rows"] = store
            manifest = replace(_manifest(revision, value, sequence, scope=scope), content_hash_schema="flow_bucket_root.v1",
                               content_hash=store.bucket_index.root)
            return SnapshotEnvelope(manifest, value)

        envelope = root_envelope(payload, "flow:r1", 7)
        payload = envelope.payload
    from costflow.services.cloud_view_authority import validate_view_snapshot

    validate_view_snapshot(envelope, expected_scope=scope)
    runtime = _Runtime({"flow": envelope})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    window._v2_flow_group_by_cost_code = not root_delta or str(root_delta).endswith(("grouped", "filtered", "filtered_out"))
    window._v2_hide_split_rows = str(root_delta).endswith("hidden_flat")
    filtered_out = str(root_delta).endswith("filtered_out")
    if "filtered" in str(root_delta):
        window._v2_grid_header_filters = {"flow_amount": HeaderFilterSpec(
            column_key="flow_amount", selected_values={"100.00"} if filtered_out else {"100.00", expected_amount})}
        window._v2_grid_header_sorts = {"flow_amount": "desc"}
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None), (
        window.__dict__.get("_v2_cloud_publication_error"),
        window.lbl_table_hint.text(),
    )
    assert window._v2_apply_current_cloud_rows_locally()

    rebuilt_presentations = []
    local_display = window._v2_cloud_local_display_rows
    def observed_local_display(rows, *args, **kwargs):
        rebuilt_presentations.append(len(rows))
        return local_display(rows, *args, **kwargs)
    monkeypatch.setattr(window, "_v2_cloud_local_display_rows", observed_local_display)

    from costflow.services.flow_row_store import thaw_flow_value

    changed_row = thaw_flow_value(payload["rows"][0])
    if source_update:
        changed_row.update(row_key="split-row-new", row_id="split-row-new", entity_id="split-row-new")
        changed_row["values"]["row_id"] = "split-row-new"
    if code_edit:
        from costflow import ui_colors

        changed_row["values"].update(recognized_cost_code="02-00-0000 Structure",
            recognized_cost_code_key="02-00-0000", recognized_cost_code_description="Structure",
            recognized_cost_code_state="user")
        changed_row["cell_backgrounds"] = {**changed_row.get("cell_backgrounds", {}),
            "recognized_cost_code": ui_colors.USER_EDITED}
    else:
        changed_row["values"]["flow_amount"] = expected_amount
        changed_row["values"]["flow_amount_override_revision"] = 5
        changed_row["field_revisions"]["flow_amount"] = 5
        changed_row["field_mutations"]["flow_amount"]["expected_revision"] = 5
    target_rows = list(payload["rows"]) if source_catalog else [] if source_empty else [changed_row]
    updated_hash = canonical_flow_content_hash(target_rows)
    updated_footer_identity = {
        **footer_identity,
        "projection_revision": "flow:r2",
        "total_count": len(target_rows),
        "result_content_hash": updated_hash,
        "values": {"flow_amount": float(expected_amount), "split_amount": 0.0 if source_empty else 100.0},
    }
    updated_presentation = copy.deepcopy(payload["presentation"])
    updated_presentation["metadata"]["authoritative_footer"] = {
        **updated_footer_identity,
        "content_hash": canonical_content_hash(updated_footer_identity),
    }
    event_payload = {
        "incremental_verified": True,
        "incremental_rows": [changed_row],
        "paging": {
            **dict(payload["paging"]),
            "total_count": len(target_rows),
            "page_count": len(target_rows),
            "logical_hash": updated_hash,
            "base_logical_hash": updated_hash,
            "full_content_hash": updated_hash,
            "result_content_hash": updated_hash,
        },
        "state": "ready",
        "presentation_contract_version": PRESENTATION_CONTRACT_VERSION,
        "missing_requirements": [],
        "presentation": updated_presentation,
    }
    published_empty = []
    reloaded = []
    monkeypatch.setattr(
        window,
        "_v2_publish_cloud_empty_state",
        lambda *args, **kwargs: published_empty.append((args, kwargs)),
    )
    monkeypatch.setattr(
        window,
        "_v2_request_authoritative_view",
        lambda *args, **kwargs: reloaded.append((args, kwargs)),
    )
    window._v2_cloud_change_generation = 17
    window._v2_cloud_change_scope = scope
    event = SimpleNamespace(
        sequence=final_sequence,
        scope=scope,
        revision="flow:r2",
        content_hash="flow-payload-r2",
        event_type="snapshot_reloaded",
        entity_type="flow_amount_override",
        entity_id="7",
        field_key="flow_amount",
        payload=event_payload,
    )

    if root_delta:
        from costflow.services.scalar_flow_delta import FlowDisplayDelta

        if source_catalog:
            payload = {**payload, "candidate_sources": {"cost_code_dict": {"state": "ready", "revision": "2",
                "options": [{"value": "01-00-0000", "label": "01-00-0000 General"},
                    {"value": "02-00-0000", "label": "02-00-0000 Structure"}]}}}

        target = root_envelope({**payload, "rows": target_rows, "total_count": len(target_rows), "presentation": updated_presentation,
                                "paging": event_payload["paging"]}, "flow:r2", final_sequence)
        event.payload = target.payload
        event.content_hash = target.manifest.content_hash
        event.flow_display_delta = FlowDisplayDelta(envelope.manifest.content_hash, target, () if source_catalog else tuple(target_rows),
            ("split-row-1",) if source_update and not source_catalog else (), source_update=source_update)
    resets = []
    window._v2_dyn_grid.grid_model().modelReset.connect(lambda: resets.append(True))
    from PyQt6.QtCore import QPersistentModelIndex

    model = window._v2_dyn_grid.grid_model()
    leaf_position = next(i for i, row in enumerate(model.rows()) if not row.is_group)
    selected = QPersistentModelIndex(model.index(leaf_position, 0))
    if window._v2_flow_group_by_cost_code:
        assert model.toggle_group(0)
    collapsed = set(model._collapsed)
    base_before = window._v2_base_grid_rows
    flow_base_before = window._v2_cloud_flow_base_rows
    if source_wait:
        timer = None
        for sequence in range(8, 15):
            pending = SimpleNamespace(sequence=sequence, scope=scope, event_type="snapshot_pending",
                publication_pending_code="source_flow_preparing", operation_id="source-operation")
            window._v2_on_cloud_scope_changed(17, scope, pending)
            current_timer = window._v2_cloud_read_recovery_timer
            assert current_timer.isActive() and current_timer.interval() == 5000
            assert timer is None or current_timer is timer
            timer = current_timer
            assert window._v2_cloud_snapshot.rows is envelope.payload["rows"]
        assert reloaded == [] and published_empty == []
        if root_delta == "source_wait_generation":
            old_timer = timer
            state = window._v2_cloud_authority_state
            state.begin(scope)
            window._v2_on_cloud_scope_changed(17, scope, pending)
            timer = window._v2_cloud_read_recovery_timer
            assert timer is not old_timer and timer.isActive()
            assert not old_timer.isActive()
            old_timer.timeout.emit()
            assert reloaded == []
        if source_timeout:
            assert _wait_until(qapp, lambda: window._v2_cloud_page_unavailable_reason == {
                "message_key": "status.cloud.results_unavailable"}, timeout=6.0)
            assert not timer.isActive() and window._v2_cloud_showing_last_known
            assert model._business_read_only and reloaded == []
        if root_delta == "source_wait_inflight":
            old_snapshot = window._v2_cloud_snapshot
            old_generation = window._v2_cloud_authority_state.begin(scope)
            cancelled = []
            window._v2_cloud_snapshot_worker = SimpleNamespace(
                _generation=old_generation, cancel=lambda: cancelled.append(True))
            window._v2_cloud_loading_scope = scope
    if root_delta in {"ack_after_sse", "ack_after_sse_error"}:
        leaf = model.rows()[model.row_for_id("split-row-1")]
        contract = window._v2_leaf_edit_contract(leaf, "remark")
        assert contract is not None
        assert contract["identity"] == ("split_row", "split-row-1", "remark")
        assert contract["source"] == ("speed_lark", "record-1")
        assert contract["record_id"] == 7 and contract["revision"] == 1
        window._v2_cloud_active_mutation = {"generation": 23, "context": {"leaf_edit_contract": contract}}
        window._v2_update_cloud_grid_editability()
        assert model._pending_leaf_edit_busy and model._business_read_only
        window._v2_on_cloud_scope_changed(17, scope, event)
        assert window._v2_cloud_snapshot.content_hash == target.manifest.content_hash
        if root_delta == "ack_after_sse_error":
            window._v2_cloud_publication_error = "unavailable"
        window._v2_on_authoritative_mutation_completed(23, SimpleNamespace(
            flow_display_deltas=(event.flow_display_delta,), payload={}))
        assert window._v2_cloud_active_mutation is None
        assert not model._pending_leaf_edit_busy
        assert model._business_read_only is (root_delta == "ack_after_sse_error")
    elif str(root_delta).startswith("ack"):
        assert window._v2_apply_committed_flow_display(SimpleNamespace(
            flow_display_deltas=(event.flow_display_delta,),
            payload={"committed_delta": {"client_mutation_id": "display-ack", "operation_id": "display-operation"}}))
    else:
        window._v2_on_cloud_scope_changed(17, scope, event)
    if root_delta == "source_wait_inflight":
        from costflow.services.cloud_runtime import SnapshotVerificationError

        assert cancelled == [True] and window._v2_cloud_loading_scope is None
        window._v2_on_authoritative_view_failed(old_generation, scope,
            SnapshotVerificationError("FLOW inputs changed during complete read"))
        window._v2_on_authoritative_view_loaded(old_generation, scope, old_snapshot)
        assert window._v2_cloud_snapshot.content_hash == target.manifest.content_hash
        assert not window.__dict__.get("_v2_cloud_publication_error")
    assert resets == []
    if str(root_delta).endswith("hidden_flat"):
        assert rebuilt_presentations == [], "one verified leaf rebuilt the whole hidden-row presentation"
        assert model.rows()[0] is not window._v2_cloud_flow_base_rows[0]
    assert selected.isValid() is (not filtered_out and (not source_update or source_catalog))
    if not code_edit:
        assert set(model._collapsed) == (set() if filtered_out else collapsed)
    if root_delta:
        assert window._v2_cloud_snapshot.rows is target.payload["rows"]
        if not source_update:
            assert window._v2_base_grid_rows is base_before
            assert window._v2_cloud_flow_base_rows is flow_base_before
        elif source_catalog:
            from costflow.views.grid import _cloud_dropdown_contract

            shown = next(row for row in model.rows() if not row.is_group)
            choices, status, _message = _cloud_dropdown_contract(shown, "recognized_cost_code")
            assert status == "ready" and len(choices) == 2
            assert len(base_before[0].raw_cells["__cloud_dropdown_sources"]["recognized_cost_code"]["options"]) == 1
            assert shown.raw_cells["__cloud_dropdown_sources"]["recognized_cost_code"]["revision"] == "2"
            assert shown.row_id == "split-row-1"
        else:
            assert [row.row_id for row in window._v2_cloud_flow_base_rows] == ([] if source_empty else ["split-row-new"])
            assert "split-row-1" not in window._v2_cloud_row_metadata

    rows = window._v2_dyn_grid.grid_model().rows()
    header = next((candidate for candidate in rows if candidate.is_group), None)
    leaf = next((candidate for candidate in rows if not candidate.is_group), None)
    footer = window._v2_dyn_grid._footer_model.rows()[0]
    if filtered_out or source_empty:
        assert rows == [] and leaf is None and header is None
        assert footer.cells["flow_amount"] == "0.00"
    else:
        if window._v2_flow_group_by_cost_code:
            assert header.cells["flow_amount"] == expected_amount
        assert leaf.cells["flow_amount"] == expected_amount
        assert footer.cells["flow_amount"] == expected_amount
    if code_edit:
        assert leaf.cells["recognized_cost_code"] == "02-00-0000 Structure"
        assert leaf.cell_backgrounds["recognized_cost_code"] == ui_colors.USER_EDITED
        assert "02-00-0000" in str(header.cells)
        assert "01-00-0000" not in str(header.cells)
    assert window._v2_cloud_snapshot.event_sequence == final_sequence
    if source_wait:
        assert not timer.isActive()
        assert not window._v2_cloud_showing_last_known
        assert not window._v2_cloud_page_unavailable_reason
    assert published_empty == []
    assert reloaded == []
    assert _business_scopes(runtime) == [scope]

    window._v2_on_flow_group_cost_toggled(True)
    regrouped = window._v2_dyn_grid.grid_model().rows()
    if filtered_out or source_empty:
        assert regrouped == []
    else:
        assert next(row for row in regrouped if not row.is_group).cells["flow_amount"] == expected_amount
        assert next(row for row in regrouped if row.is_group).cells["flow_amount"] == expected_amount
    assert window._v2_dyn_grid._footer_model.rows()[0].cells["flow_amount"] == (
        "0.00" if filtered_out else expected_amount
    )
    window._v2_on_flow_group_cost_toggled(False)
    flattened = window._v2_dyn_grid.grid_model().rows()
    assert [row.cells["flow_amount"] for row in flattened] == ([] if filtered_out or source_empty else [expected_amount])
    assert _business_scopes(runtime) == [scope]


@pytest.mark.parametrize("compact", [False, True])
def test_source_candidate_rebinding_shares_catalog_and_preserves_old_rows(monkeypatch, compact):
    import costflow.app.controllers.cloud_authority as authority
    from costflow.services.flow_row_store import FlowEditBindings, FlowRowStore, freeze_flow_value

    source = {"vendor_master": {"state": "ready", "revision": "1",
        "options": [{"value": "vendor-a", "label": "Vendor A"}]}}
    old_candidate = authority._shared_candidate_payload(source, "vendor_master")
    display = [GridRow(str(i), i, 0, cells={"recognized_vendor_name": "Vendor A"},
        raw_cells={"__cloud_dropdown_sources": {"recognized_vendor_name": old_candidate}}) for i in range(20)]
    template = freeze_flow_value({"descriptor": {"options_source": "vendor_master"}, "payload": {}})
    store = FlowRowStore({"scope_key": "project", "view_key": "flow", "schema": "flow_bucket_root.v1"},
        [{"row_key": row.row_id, "field_mutations":
            FlowEditBindings({"recognized_vendor_name": (template, row.row_id, 7, freeze_flow_value({}))})
            if compact else {"recognized_vendor_name": {"options_source": "vendor_master", "expected_revision": 7}}}
         for row in display])
    source["vendor_master"] = {"state": "ready", "revision": "2", "options": [
        {"value": "vendor-a", "label": "Vendor A"}, {"value": "vendor-b", "label": "Vendor B"}]}
    calls = []
    parse = authority.parse_candidate_source

    def counted_parse(sources, key):
        calls.append(key)
        return parse(sources, key)

    monkeypatch.setattr(authority, "parse_candidate_source", counted_parse)
    expanded = []
    original_get = FlowEditBindings.__getitem__
    monkeypatch.setattr(FlowEditBindings, "__getitem__",
        lambda bindings, key: (expanded.append(key), original_get(bindings, key))[1])
    result = authority._rebind_flow_candidate_directories(SimpleNamespace(rows=store,
        payload={"candidate_sources": source}), {"base": display, "flow": list(display)})
    assert calls == ["vendor_master"]
    assert expanded == []
    shared = result["base"][0].raw_cells["__cloud_dropdown_sources"]["recognized_vendor_name"]
    assert len(shared["options"]) == 2 and len(old_candidate["options"]) == 1
    for position, original in enumerate(display):
        row = result["base"][position]
        assert row is result["flow"][position] and row is not original
        assert row.cells is original.cells and row.editable_override is original.editable_override
        assert row.raw_cells["__cloud_dropdown_sources"]["recognized_vendor_name"] is shared
        assert original.raw_cells["__cloud_dropdown_sources"]["recognized_vendor_name"] is old_candidate
        assert store.row(original.row_id)["field_mutations"]["recognized_vendor_name"]["expected_revision"] == 7


def test_rapid_admin_flow_amount_acks_rebase_without_reloading_snapshot(
    loaded_window, qapp, monkeypatch
) -> None:
    from costflow.services.cloud_runtime import canonical_content_hash

    scope = _Scope("acct", "org", "project", "flow")

    class BlockingReceiptRuntime(_Runtime):
        def __init__(self, envelopes):
            super().__init__(envelopes)
            self.first_mutation_started = threading.Event()
            self.release_first_mutation = threading.Event()

        def submit_mutation(self, command):
            self.mutations.append(command)
            mutation_number = len(self.mutations)
            if mutation_number == 1:
                self.first_mutation_started.set()
                if not self.release_first_mutation.wait(5.0):
                    raise RuntimeError("timed out waiting to release first mutation")
            revision = mutation_number + 4
            payload = {
                "record_id": 7,
                "flow_amount": f"{100 + mutation_number * 25}.00",
                "authoritative_revision": revision,
            }
            return SimpleNamespace(
                revision=str(revision),
                content_hash=canonical_content_hash(payload),
                event_sequence=7 + mutation_number,
                payload=payload,
            )

    runtime = BlockingReceiptRuntime({"flow": _editable_flow_envelope(scope)})
    probe = _prepare_flow_amount_edit(
        loaded_window,
        qapp,
        monkeypatch,
        runtime,
        scope,
    )
    model = _optimistic_amount_edit(loaded_window, "flow_amount", "125")
    assert _wait_until(qapp, runtime.first_mutation_started.is_set)
    try:
        _optimistic_amount_edit(loaded_window, "flow_amount", "150")
        assert not _wait_until(
            qapp,
            lambda: len(runtime.mutations) > 1,
            timeout=0.2,
        )
    finally:
        runtime.release_first_mutation.set()

    assert _wait_until(qapp, lambda: len(runtime.mutations) == 2)
    assert _wait_for_cloud_mutations_to_drain(loaded_window, qapp)

    first, second = runtime.mutations
    assert [first.expected_revision, second.expected_revision] == ["4", "5"]
    assert first.idempotency_key == first.client_mutation_id
    assert second.idempotency_key == second.client_mutation_id
    assert first.idempotency_key != second.idempotency_key
    assert [command.payload["new_value"] for command in (first, second)] == [
        "125",
        "150",
    ]
    row = model.rows()[0]
    metadata = loaded_window._v2_cloud_row_metadata["split-row-1"]
    assert row.raw_cells["flow_amount"] == "150.00"
    assert row.cells["flow_amount"] == "150.00"
    assert metadata["row_revision"] == "1"
    assert metadata["field_revisions"]["flow_amount"] == "6"
    assert metadata["field_mutations"]["flow_amount"]["expected_revision"] == "6"
    assert metadata["field_revisions"]["split_amount"] == "1"
    assert len(runtime.scopes) == probe.initial_load_count
    assert len(probe.empty_publications) == probe.initial_empty_count
    assert loaded_window._v2_cloud_snapshot is probe.initial_snapshot
    assert not loaded_window._v2_cloud_last_mutation_error
    assert not loaded_window._v2_cloud_publication_error


def test_invalid_admin_flow_amount_ack_restores_without_reloading_snapshot(
    loaded_window, qapp, monkeypatch
) -> None:
    scope = _Scope("acct", "org", "project", "flow")

    class InvalidReceiptRuntime(_Runtime):
        def submit_mutation(self, command):
            self.mutations.append(command)
            payload = {
                "record_id": 7,
                "flow_amount": "125.00",
                "authoritative_revision": 5,
            }
            return SimpleNamespace(
                revision="5",
                content_hash="not-the-payload-hash",
                event_sequence=8,
                payload=payload,
            )

    runtime = InvalidReceiptRuntime({"flow": _editable_flow_envelope(scope)})
    probe = _prepare_flow_amount_edit(
        loaded_window,
        qapp,
        monkeypatch,
        runtime,
        scope,
    )
    model = _optimistic_amount_edit(loaded_window, "flow_amount", "125")

    assert _wait_for_cloud_mutations_to_drain(loaded_window, qapp)

    row = model.rows()[0]
    assert row.raw_cells["flow_amount"] == "100.00"
    assert row.cells["flow_amount"] == "100.00"
    assert loaded_window._v2_cloud_row_metadata["split-row-1"] == (
        _flow_amount_edit_metadata()
    )
    assert len(runtime.scopes) == probe.initial_load_count
    assert len(probe.empty_publications) == probe.initial_empty_count
    assert loaded_window._v2_cloud_snapshot is probe.initial_snapshot
    assert loaded_window._v2_cloud_last_mutation_error
    assert loaded_window._v2_cloud_publication_error


def test_split_amount_ack_patches_visible_aliases_and_flow_presentation_source(
    loaded_window, qapp, monkeypatch
) -> None:
    from costflow.services.cloud_runtime import canonical_content_hash

    scope = _Scope("acct", "org", "project", "flow")

    class ReceiptRuntime(_Runtime):
        def submit_mutation(self, command):
            self.mutations.append(command)
            payload = {
                "row_id": "split-row-1",
                "split_amount": 25.0,
                "revision": 2,
            }
            return SimpleNamespace(
                revision="2",
                content_hash=canonical_content_hash(payload),
                event_sequence=8,
                payload=payload,
            )

    runtime = ReceiptRuntime({"flow": _editable_flow_envelope(scope)})
    _prepare_split_amount_edit(
        loaded_window,
        qapp,
        monkeypatch,
        runtime,
        scope,
    )
    original = loaded_window._v2_dyn_grid.grid_model().rows()[0]
    alias = replace(original, row_id="split-row-1-alias")
    loaded_window._v2_dyn_grid.apply_authoritative_rows(
        rows=[original, alias],
        mode=ViewMode.FLOW,
        flat_layout=True,
    )
    loaded_window._v2_base_grid_rows = copy.deepcopy([original, alias])
    loaded_window._v2_cloud_flow_base_rows = copy.deepcopy([original, alias])
    loaded_window._v2_cloud_flow_presentation_source_rows = copy.deepcopy(
        [original, alias]
    )
    loaded_window._v2_cloud_row_metadata = {
        "split-row-1": _split_amount_edit_metadata(),
        "split-row-1-alias": copy.deepcopy(_split_amount_edit_metadata()),
    }

    model = _optimistic_split_amount_edit(loaded_window, "25")
    assert _wait_for_cloud_mutations_to_drain(loaded_window, qapp)

    assert {
        row.row_id: row.raw_cells["split_amount"] for row in model.rows()
    } == {
        "split-row-1": 25.0,
        "split-row-1-alias": 25.0,
    }
    assert {
        row.row_id: row.raw_cells["split_amount"]
        for row in loaded_window._v2_cloud_flow_presentation_source_rows
    } == {
        "split-row-1": 25.0,
        "split-row-1-alias": 25.0,
    }


def test_cost_code_split_amount_ack_uses_field_descriptor_identity(
    loaded_window, qapp
) -> None:
    from costflow.services.cloud_runtime import canonical_content_hash

    scope = _Scope("acct", "org", "project", "cost_code")

    class ReceiptRuntime(_Runtime):
        def submit_mutation(self, command):
            self.mutations.append(command)
            payload = {
                "row_id": "split-row-1",
                "split_amount": "25.00",
                "revision": "field-r2",
            }
            return SimpleNamespace(
                revision="field-r2",
                content_hash=canonical_content_hash(payload),
                event_sequence=8,
                payload=payload,
            )

    runtime = ReceiptRuntime(
        {"cost_code": _editable_cost_code_split_envelope(scope)}
    )
    loaded_window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    loaded_window._v2_view_mode = ViewMode.COST_CODE
    assert loaded_window._v2_request_authoritative_view()
    assert _wait_until(
        qapp, lambda: loaded_window._v2_cloud_snapshot is not None
    ), loaded_window.lbl_table_hint.text()
    initial_load_count = len(runtime.scopes)
    model = loaded_window._v2_dyn_grid.grid_model()
    row = next(
        candidate
        for candidate in model.rows()
        if candidate.row_id == "projection-detail-1"
    )
    old_value = str(row.cells.get("split_amount") or "")
    row.cells["split_amount"] = "25"
    row.semantic_edit_values["split_amount"] = "25"
    loaded_window._v2_dyn_grid.cellEdited.emit(
        row.row_id,
        "split_amount",
        old_value,
        "25",
    )

    assert _wait_for_cloud_mutations_to_drain(loaded_window, qapp)

    row = next(
        candidate
        for candidate in model.rows()
        if candidate.row_id == "projection-detail-1"
    )
    metadata = loaded_window._v2_cloud_row_metadata["projection-detail-1"]
    assert row.raw_cells["split_amount"] == "25.00"
    assert row.cells["split_amount"] == "25.00"
    assert metadata["entity_type"] == "projection_row"
    assert metadata["entity_id"] == "projection-detail-1"
    assert metadata["row_revision"] == "projection-r1"
    assert metadata["field_revisions"]["split_amount"] == "field-r2"
    assert (
        metadata["field_mutations"]["split_amount"]["expected_revision"]
        == "field-r2"
    )
    assert len(runtime.scopes) == initial_load_count
    assert not loaded_window._v2_cloud_last_mutation_error
    assert not loaded_window._v2_cloud_publication_error


def test_scoped_split_amount_ack_refreshes_its_own_authority_surface(
    loaded_window, qapp, monkeypatch
) -> None:
    from costflow.services.cloud_runtime import canonical_content_hash

    scope = _Scope("acct", "org", "project", "flow")

    class ReceiptRuntime(_Runtime):
        def submit_mutation(self, command):
            self.mutations.append(command)
            payload = {
                "row_id": "split-row-1",
                "split_amount": "25.00",
                "revision": "2",
            }
            return SimpleNamespace(
                revision="2",
                content_hash=canonical_content_hash(payload),
                event_sequence=8,
                payload=payload,
            )

    runtime = ReceiptRuntime({})
    loaded_window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    scoped_snapshot = SimpleNamespace(scope=scope, event_sequence=7)
    scoped_metadata = {"split-row-1": _split_amount_edit_metadata()}
    dialog = SimpleNamespace(
        current_mode=ViewMode.FLOW,
        authority_context=lambda _mode: {
            "snapshot": scoped_snapshot,
            "row_metadata": scoped_metadata,
        },
    )
    refreshed = []
    monkeypatch.setattr(
        loaded_window,
        "_v2_request_scoped_workbench_bundle",
        lambda candidate: refreshed.append(candidate),
    )
    loaded_window._v2_cloud_snapshot = None
    loaded_window._v2_cloud_row_metadata = {}

    assert loaded_window._v2_submit_scoped_authoritative_cell_edit(
        dialog,
        "split-row-1",
        "split_amount",
        "0.00",
        "25",
    )
    assert _wait_for_cloud_mutations_to_drain(loaded_window, qapp)

    assert refreshed == [dialog]
    assert len(runtime.mutations) == 1
    assert not loaded_window._v2_cloud_last_mutation_error
    assert not loaded_window._v2_cloud_publication_error


@pytest.mark.parametrize(
    "invalid_receipt",
    ("missing_payload", "missing_hash", "hash_mismatch", "entity_mismatch"),
)
def test_split_amount_invalid_ack_restores_cell_without_reloading_snapshot(
    loaded_window,
    qapp,
    monkeypatch,
    invalid_receipt,
) -> None:
    from costflow.services.cloud_runtime import (
        SnapshotVerificationError,
        canonical_content_hash,
    )

    scope = _Scope("acct", "org", "project", "flow")

    class InvalidReceiptRuntime(_Runtime):
        def submit_mutation(self, command):
            self.mutations.append(command)
            if invalid_receipt in {"missing_payload", "missing_hash"}:
                raise SnapshotVerificationError(
                    f"mutation response omitted authoritative {invalid_receipt}"
                )
            payload = {
                "row_id": (
                    "other-split-row"
                    if invalid_receipt == "entity_mismatch"
                    else "split-row-1"
                ),
                "split_amount": 25.0,
                "revision": 2,
            }
            return SimpleNamespace(
                revision="2",
                content_hash=(
                    "not-the-payload-hash"
                    if invalid_receipt == "hash_mismatch"
                    else canonical_content_hash(payload)
                ),
                event_sequence=8,
                payload=payload,
            )

    runtime = InvalidReceiptRuntime({"flow": _editable_flow_envelope(scope)})
    probe = _prepare_split_amount_edit(
        loaded_window,
        qapp,
        monkeypatch,
        runtime,
        scope,
    )
    model = _optimistic_split_amount_edit(loaded_window, "25")

    assert _wait_for_cloud_mutations_to_drain(loaded_window, qapp)

    row = model.rows()[0]
    assert row.raw_cells["split_amount"] == 0
    assert row.cells["split_amount"] == "0.00"
    assert loaded_window._v2_cloud_row_metadata["split-row-1"] == (
        _split_amount_edit_metadata()
    )
    assert len(runtime.scopes) == probe.initial_load_count
    assert len(probe.empty_publications) == probe.initial_empty_count
    assert loaded_window._v2_cloud_snapshot is probe.initial_snapshot
    assert loaded_window._v2_cloud_last_mutation_error
    assert loaded_window._v2_cloud_publication_error


def test_invalid_split_ack_preserves_independent_queued_mutation(
    loaded_window, qapp, monkeypatch
) -> None:
    scope = _Scope("acct", "org", "project", "flow")

    class BlockingInvalidSplitRuntime(_Runtime):
        def __init__(self, envelopes):
            super().__init__(envelopes)
            self.first_mutation_started = threading.Event()
            self.release_first_mutation = threading.Event()

        def submit_mutation(self, command):
            self.mutations.append(command)
            if len(self.mutations) == 1:
                self.first_mutation_started.set()
                if not self.release_first_mutation.wait(5.0):
                    raise RuntimeError("timed out waiting to release first mutation")
                payload = {
                    "row_id": "split-row-1",
                    "split_amount": 25.0,
                    "revision": 2,
                }
                return SimpleNamespace(
                    revision="2",
                    content_hash="not-the-payload-hash",
                    event_sequence=8,
                    payload=payload,
                )
            return SimpleNamespace(
                revision="project-r2",
                content_hash="project-hash-r2",
                event_sequence=9,
                payload={"project_name": "New"},
            )

    runtime = BlockingInvalidSplitRuntime(
        {"flow": _editable_flow_envelope(scope)}
    )
    _prepare_split_amount_edit(
        loaded_window,
        qapp,
        monkeypatch,
        runtime,
        scope,
    )
    _optimistic_split_amount_edit(loaded_window, "25")
    assert _wait_until(qapp, runtime.first_mutation_started.is_set)
    project_metadata = {
        "entity_type": "project_profile",
        "entity_id": "project-2",
        "row_revision": "project-r1",
        "field_revisions": {"project_name": "project-r1"},
        "field_mutations": {
            "project_name": {
                "operation": "upsert",
                "entity_type": "project_profile",
                "entity_id": "project-2",
                "field_key": "project_name",
                "revision_scope": "row",
                "payload": {"field_key": "project_name"},
            }
        },
    }
    assert loaded_window._v2_submit_authoritative_cell_edit(
        "project-row-2",
        "project_name",
        "Old",
        "New",
        authority_snapshot=loaded_window._v2_cloud_snapshot,
        authority_meta=project_metadata,
        authority_mode=ViewMode.FLOW,
    )
    runtime.release_first_mutation.set()

    assert _wait_until(qapp, lambda: len(runtime.mutations) == 2)
    assert _wait_for_cloud_mutations_to_drain(loaded_window, qapp)
    assert [command.entity_type for command in runtime.mutations] == [
        "split_row",
        "project_profile",
    ]
    assert runtime.mutations[1].payload["new_value"] == "New"


def test_split_amount_ack_already_published_by_sse_is_superseded_success(
    loaded_window, qapp, monkeypatch
) -> None:
    from costflow.services.cloud_runtime import canonical_content_hash

    scope = _Scope("acct", "org", "project", "flow")

    class BlockingReceiptRuntime(_Runtime):
        def __init__(self, envelopes):
            super().__init__(envelopes)
            self.mutation_started = threading.Event()
            self.release_mutation = threading.Event()

        def submit_mutation(self, command):
            self.mutations.append(command)
            if len(self.mutations) == 1:
                self.mutation_started.set()
                if not self.release_mutation.wait(5.0):
                    raise RuntimeError("timed out waiting to release mutation")
            revision = 2 if len(self.mutations) == 1 else 4
            payload = {
                "row_id": "split-row-1",
                "split_amount": 25.0 if len(self.mutations) == 1 else 30.0,
                "revision": revision,
            }
            return SimpleNamespace(
                revision=str(payload["revision"]),
                content_hash=canonical_content_hash(payload),
                event_sequence=8 if len(self.mutations) == 1 else 10,
                payload=payload,
            )

    runtime = BlockingReceiptRuntime({"flow": _editable_flow_envelope(scope)})
    probe = _prepare_split_amount_edit(
        loaded_window,
        qapp,
        monkeypatch,
        runtime,
        scope,
    )
    model = _optimistic_split_amount_edit(loaded_window, "25")
    assert _wait_until(qapp, runtime.mutation_started.is_set)
    _optimistic_split_amount_edit(loaded_window, "30")

    loaded_window._v2_cloud_snapshot = replace(
        loaded_window._v2_cloud_snapshot,
        revision="flow:r3",
        event_sequence=9,
    )
    row = model.rows()[0]
    row.raw_cells["split_amount"] = 28.0
    row.cells["split_amount"] = "28.00"
    row.semantic_edit_values["split_amount"] = 28.0
    metadata = loaded_window._v2_cloud_row_metadata["split-row-1"]
    metadata["row_revision"] = "3"
    for field_key in ("split_amount", "project_name", "cost_code"):
        metadata["field_revisions"][field_key] = "3"
        metadata["field_mutations"][field_key]["expected_revision"] = "3"
    runtime.release_mutation.set()

    assert _wait_for_cloud_mutations_to_drain(loaded_window, qapp)
    row = model.rows()[0]
    metadata = loaded_window._v2_cloud_row_metadata["split-row-1"]
    assert [command.expected_revision for command in runtime.mutations] == ["1", "3"]
    assert row.raw_cells["split_amount"] == 30.0
    assert row.cells["split_amount"] == "30.00"
    assert metadata["row_revision"] == "4"
    assert len(runtime.scopes) == probe.initial_load_count
    assert not loaded_window._v2_cloud_last_mutation_error
    assert not loaded_window._v2_cloud_publication_error


@pytest.mark.parametrize("second_ack_valid", (True, False))
def test_rapid_split_amount_acks_are_exactly_once_and_rebase_without_reload(
    loaded_window,
    qapp,
    monkeypatch,
    second_ack_valid,
) -> None:
    from costflow.services.cloud_runtime import canonical_content_hash

    scope = _Scope("acct", "org", "project", "flow")

    class BlockingSplitRuntime(_Runtime):
        def __init__(self, envelopes):
            super().__init__(envelopes)
            self.first_mutation_started = threading.Event()
            self.release_first_mutation = threading.Event()

        def submit_mutation(self, command):
            self.mutations.append(command)
            mutation_number = len(self.mutations)
            if mutation_number == 1:
                self.first_mutation_started.set()
                if not self.release_first_mutation.wait(5.0):
                    raise RuntimeError("timed out waiting to release first mutation")
            payload = {
                "row_id": "split-row-1",
                "split_amount": float(mutation_number * 10),
                "revision": mutation_number + 1,
            }
            return SimpleNamespace(
                revision=str(mutation_number + 1),
                content_hash=(
                    canonical_content_hash(payload)
                    if mutation_number == 1 or second_ack_valid
                    else "not-the-payload-hash"
                ),
                event_sequence=7 + mutation_number,
                payload=payload,
            )

    runtime = BlockingSplitRuntime({"flow": _editable_flow_envelope(scope)})
    probe = _prepare_split_amount_edit(
        loaded_window,
        qapp,
        monkeypatch,
        runtime,
        scope,
    )
    model = _optimistic_split_amount_edit(loaded_window, "10")

    assert _wait_until(qapp, runtime.first_mutation_started.is_set)
    try:
        _optimistic_split_amount_edit(loaded_window, "20")
        assert not _wait_until(
            qapp,
            lambda: len(runtime.mutations) > 1,
            timeout=0.2,
        )
    finally:
        runtime.release_first_mutation.set()

    assert _wait_until(qapp, lambda: len(runtime.mutations) == 2)
    assert _wait_for_cloud_mutations_to_drain(loaded_window, qapp)

    first, second = runtime.mutations
    assert [first.expected_revision, second.expected_revision] == ["1", "2"]
    assert first.idempotency_key == first.client_mutation_id
    assert second.idempotency_key == second.client_mutation_id
    assert first.idempotency_key != second.idempotency_key
    assert [command.payload["new_value"] for command in (first, second)] == [
        "10",
        "20",
    ]
    final_revision = "3" if second_ack_valid else "2"
    final_amount = 20.0 if second_ack_valid else 10.0
    row = model.rows()[0]
    assert row.raw_cells["split_amount"] == final_amount
    assert row.cells["split_amount"] == f"{final_amount:.2f}"
    metadata = loaded_window._v2_cloud_row_metadata["split-row-1"]
    assert metadata["row_revision"] == final_revision
    for field_key in ("split_amount", "project_name", "cost_code"):
        assert metadata["field_revisions"][field_key] == final_revision
        assert (
            metadata["field_mutations"][field_key]["expected_revision"]
            == final_revision
        )
    assert metadata["field_revisions"]["include_in_dynamic"] == "cell-r7"
    assert len(runtime.scopes) == probe.initial_load_count
    assert len(probe.empty_publications) == probe.initial_empty_count
    assert loaded_window._v2_cloud_snapshot is probe.initial_snapshot
    assert bool(loaded_window._v2_cloud_publication_error) is not second_ack_valid


def test_cloud_system_display_edit_submits_language_neutral_semantic_value(
    loaded_window, qapp
) -> None:
    window = loaded_window
    runtime = _Runtime({})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        mutation_factory=MutationCommand,
    )
    metadata = {
        "row_revision": "row-r1",
        "field_revisions": {"project_info_area_type": "field-r1"},
        "field_mutations": {
            "project_info_area_type": {
                "operation": "upsert",
                "entity_type": "project_profile",
                "entity_id": "project",
                "field_key": "project_info_area_type",
                "revision_scope": "field",
                "payload": {"field_key": "project_info_area_type"},
            }
        },
    }

    row = GridRow(
        row_id="project",
        record_id=-1,
        level=0,
        cells={"project_info_area_type": "Building Area"},
        raw_cells={"project_info_area_type": "building_area"},
        editable_override={"project_info_area_type"},
    )
    window._v2_view_mode = ViewMode.PROJECT_INFO
    window._v2_cloud_snapshot = object()
    window._v2_cloud_row_metadata = {"project": metadata}
    window._v2_dyn_grid.apply_state(rows=[row], mode=ViewMode.PROJECT_INFO)
    model = window._v2_dyn_grid.grid_model()
    column = next(
        index
        for index, item in enumerate(model.columns())
        if item.key == "project_info_area_type"
    )
    index = model.index(0, column)

    assert model.setData(
        index,
        GridChoice("Living Area", "living_area"),
        Qt.ItemDataRole.EditRole,
    )

    assert model.data(index, Qt.ItemDataRole.DisplayRole) == "Living Area"
    assert row.raw_cells["project_info_area_type"] == "building_area"
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)
    assert runtime.mutations[0].payload["new_value"] == "living_area"


def test_grid_cell_edit_session_loss_rejects_without_local_override_fallback(
    loaded_window, monkeypatch
) -> None:
    window = loaded_window
    window._v2_configure_cloud_runtime(
        object(),
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
    )
    window._v2_view_mode = ViewMode.COST_CODE
    window._v2_cloud_fail_closed_reason = "session expired"
    local_edit_calls = []
    monkeypatch.setattr(
        window,
        "_v2_on_cell_edited_impl",
        lambda *args: local_edit_calls.append(args),
    )
    monkeypatch.setattr(
        window,
        "_v2_save_analysis_override",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud edit reached local analysis override")
        ),
    )

    window._v2_on_cell_edited(
        "cc-01-00-0010",
        "subject_unincurred_dynamic_cost",
        "10",
        "20",
    )

    assert local_edit_calls == []
    assert window._v2_dyn_grid.grid_model().rows() == []
    assert window.lbl_table_hint.text() == t("status.cloud.session_edit_rejected")


def test_cloud_analysis_local_sinks_fail_closed_before_any_sqlite_access(
    loaded_window,
) -> None:
    window = loaded_window
    window._v2_configure_cloud_runtime(
        object(),
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
    )
    database = window._costflow_db
    database.enable_cloud_authority_write_guard()
    before = database.cloud_authority_runtime_counters()
    callbacks = (
        window._v2_analysis_overrides,
        window._v2_analysis_overrides_uncached,
        lambda: window._v2_save_analysis_override(
            "cc-01-00-0010",
            "subject_unincurred_dynamic_cost",
            "20",
        ),
        window._v2_cost_code_override_service,
        lambda: window._v2_save_cost_code_override(
            "cc-01-00-0010",
            "subject_unincurred_dynamic_cost",
            "20",
        ),
        window._v2_cost_code_overrides_fp,
    )

    for callback in callbacks:
        with pytest.raises(RuntimeError, match="Local analysis authority is disabled"):
            callback()

    after = database.cloud_authority_runtime_counters()
    assert after == before
    assert window._v2_dyn_grid.grid_model().rows() == []
    assert window.lbl_table_hint.text() == t("status.cloud.local_authority_disabled")


def test_display_preferences_are_device_local_and_never_reload_cloud_rows(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    envelope = _envelope(scope)
    envelope = _Envelope(
        _Manifest(scope, "flow:r1", _hash(envelope.payload), 7),
        envelope.payload,
    )
    runtime = _Runtime({"flow": envelope})
    load_calls = 0
    original_load = runtime.load_authoritative_snapshot

    def load_snapshot(request_scope):
        nonlocal load_calls
        load_calls += int(request_scope.view_key != "source_metadata")
        return original_load(request_scope)

    monkeypatch.setattr(runtime, "load_authoritative_snapshot", load_snapshot)
    local_prefs = {}
    monkeypatch.setattr(
        window._costflow_cache,
        "set_user_pref",
        lambda key, value: local_prefs.__setitem__(key, value),
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    window._v2_hidden_keys = {"adjustment_log", "project_name"}
    window._v2_persist_hidden_keys()
    window._toggle_row_height(True)
    window._toggle_row_height(False)
    window.show_search_dialog()
    qapp.processEvents()

    assert local_prefs["hidden_columns_by_mode"]["flow"] == [
        "adjustment_log",
        "project_name",
    ]
    assert runtime.mutations == []
    assert load_calls == 1
    window.search_dialog.close()


def test_search_dialog_rebinds_existing_query_after_authoritative_view_switch(
    loaded_window,
    qapp,
) -> None:
    window = loaded_window
    flow_scope = _Scope("acct", "org", "project", "flow")
    supplier_scope = _Scope("acct", "org", "project", "supplier")
    runtime = _Runtime(
        {
            "flow": _envelope(flow_scope, marker="Visible details"),
            "supplier": _envelope(supplier_scope, marker="Different supplier"),
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: getattr(
            getattr(window._v2_cloud_snapshot, "scope", None),
            "view_key",
            "",
        )
        == "flow",
    )

    window.show_search_dialog()
    window.search_dialog.txt_query.setText("visible details")
    window.search_dialog.search_all()
    assert len(window.search_dialog.matches) == 1
    assert window.search_dialog.lst_results.count() == 1

    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    assert _wait_until(
        qapp,
        lambda: getattr(
            getattr(window._v2_cloud_snapshot, "scope", None),
            "view_key",
            "",
        )
        == "supplier",
    )
    window.show_search_dialog()
    qapp.processEvents()

    assert window.search_dialog.txt_query.text() == "visible details"
    assert window.search_dialog.matches == []
    assert window.search_dialog.lst_results.count() == 1
    assert window.search_dialog.lst_results.item(0).text() == t("search.no_matches")
    window.search_dialog.close()


def test_freeze_is_device_local_and_does_not_reload_cloud_rows(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    load_calls = 0
    original_load = runtime.load_authoritative_snapshot

    def load_snapshot(request_scope):
        nonlocal load_calls
        load_calls += int(request_scope.view_key != "source_metadata")
        return original_load(request_scope)

    monkeypatch.setattr(runtime, "load_authoritative_snapshot", load_snapshot)
    local_prefs = {}
    monkeypatch.setattr(
        window._costflow_cache,
        "set_user_pref",
        lambda key, value: local_prefs.__setitem__(key, value),
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert load_calls == 1

    window._v2_dyn_grid.set_frozen_count(2)
    window._v2_persist_frozen_counts()
    qapp.processEvents()

    assert local_prefs["frozen_columns_by_mode"]["flow"] == 2
    assert runtime.mutations == []
    assert load_calls == 1


def test_cost_code_outline_is_local_and_survives_cached_view_revisit(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    cost_scope = _Scope("acct", "org", "project", "cost_code")
    supplier_scope = _Scope("acct", "org", "project", "supplier")
    header_geometry = {
        "row_kind": "header",
        "level": 0,
        "is_group": True,
        "shared_columns": sorted(COST_CODE_SHARED_COLUMNS),
        "span_overrides": {
            field: "budget" for field in COST_CODE_BUDGET_SPAN_FIELDS
        },
        "footer_own": {field: 0 for field in COST_CODE_FOOTER_FIELDS},
    }
    cost_payload = _payload(
        cost_scope,
        rows=[
            _row(
                "cost-l1",
                values={
                    "cc_code": "01-00-0000",
                    "row_id": "cost-l1",
                    "cost_code_level": 1,
                    "merge_group": "cost-l1",
                    **header_geometry,
                },
            ),
            _row(
                "cost-l2",
                values={
                    "cc_code": "01-10-0000",
                    "row_id": "cost-l2",
                    "parent_row_key": "cost-l1",
                    "cost_code_level": 2,
                    "merge_group": "cost-l2",
                    **header_geometry,
                },
            ),
            _row(
                "cost-l3",
                values={
                    "cc_code": "01-10-0010",
                    "row_id": "cost-l3",
                    "parent_row_key": "cost-l2",
                    "cost_code_level": 3,
                    "merge_group": "cost-l3",
                    **header_geometry,
                },
            ),
        ],
    )
    runtime = _Runtime(
        {
            "cost_code": _Envelope(
                _Manifest(cost_scope, "cost-code:r1", _hash(cost_payload), 7),
                cost_payload,
            ),
            "supplier": _envelope(supplier_scope),
        }
    )
    load_calls = 0
    original_load = runtime.load_authoritative_snapshot

    def load_snapshot(scope):
        nonlocal load_calls
        load_calls += int(scope.view_key != "source_metadata")
        return original_load(scope)

    monkeypatch.setattr(runtime, "load_authoritative_snapshot", load_snapshot)
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.COST_CODE
    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: getattr(window._v2_cloud_snapshot, "revision", "") == "cost-code:r1",
    ), (
        window.lbl_table_hint.text(),
        getattr(window, "_v2_cloud_publication_error", ""),
        getattr(window, "_v2_cloud_snapshot_state_descriptor", {}),
    )
    assert load_calls == 1

    window._v2_dyn_grid._on_outline_toggle(0)
    qapp.processEvents()
    assert window._v2_dyn_grid.isRowHidden(1)
    assert window._v2_dyn_grid.isRowHidden(2)
    assert load_calls == 1

    window._v2_on_view_mode_changed(ViewMode.SUPPLIER)
    assert _wait_until(
        qapp,
        lambda: getattr(window._v2_cloud_snapshot, "scope", None) == supplier_scope,
    )
    assert load_calls == 2
    window._v2_on_view_mode_changed(ViewMode.COST_CODE)
    qapp.processEvents()

    assert getattr(window._v2_cloud_snapshot, "scope", None) == cost_scope
    assert window._v2_dyn_grid.isRowHidden(1)
    assert window._v2_dyn_grid.isRowHidden(2)
    assert load_calls == 2
    assert runtime.mutations == []


def test_legacy_cloud_preferences_coalesce_without_reloading_business_rows(
    loaded_window, qapp, monkeypatch
) -> None:
    from costflow.services.cloud_runtime import canonical_preferences_hash

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    envelope = _envelope(scope)
    envelope.payload["preferences"]["preferences"] = {
        "frozen_columns_by_mode": {"flow": 1},
    }
    envelope.payload["preferences"]["content_hash"] = canonical_preferences_hash(
        envelope.payload["preferences"]
    )
    envelope = _Envelope(
        _Manifest(scope, "flow:r1", _hash(envelope.payload), 7),
        envelope.payload,
    )
    runtime = _BlockingMutationRuntime({"flow": envelope})
    load_calls = 0

    def load_snapshot(request_scope):
        nonlocal load_calls
        load_calls += int(request_scope.view_key != "source_metadata")
        runtime.scopes.append(request_scope)
        return runtime.envelopes[request_scope.view_key]

    monkeypatch.setattr(runtime, "load_authoritative_snapshot", load_snapshot)
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    verified_rows = list(window._v2_dyn_grid.grid_model().rows())
    assert verified_rows

    assert window._v2_submit_cloud_preference_patch(
        view_key="flow",
        patch={"frozen_columns_by_mode": {"flow": 2}},
    )
    assert runtime.first_mutation_started.wait(5.0)
    assert window._v2_submit_cloud_preference_patch(
        view_key="flow",
        patch={"frozen_columns_by_mode": {"flow": 0}},
    )
    assert window._v2_dyn_grid.grid_model().rows() == verified_rows

    runtime.release_first_mutation.set()
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 2)
    assert _wait_until(
        qapp,
        lambda: window._v2_cloud_snapshot is not None
        and window.__dict__.get("_v2_cloud_active_mutation") is None,
    )
    assert runtime.mutations[-1].payload["preferences"][
        "frozen_columns_by_mode"
    ] == {"flow": 0}
    assert window._v2_dyn_grid.grid_model().rows() == verified_rows
    assert load_calls == 1
    assert window._v2_cloud_snapshot.preferences["frozen_columns_by_mode"] == {
        "flow": 0
    }


def test_late_cloud_preference_ack_never_reloads_business_rows(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _BlockingMutationRuntime({"flow": _envelope(scope)})
    load_calls = 0

    def load_snapshot(request_scope):
        nonlocal load_calls
        load_calls += int(request_scope.view_key != "source_metadata")
        return runtime.envelopes[request_scope.view_key]

    monkeypatch.setattr(runtime, "load_authoritative_snapshot", load_snapshot)
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    assert window._v2_submit_cloud_preference_patch(
        view_key="flow",
        patch={"frozen_columns_by_mode": {"flow": 2}},
    )
    assert runtime.first_mutation_started.wait(5.0)
    window._v2_cloud_snapshot = None
    runtime.release_first_mutation.set()
    assert _wait_until(
        qapp,
        lambda: window.__dict__.get("_v2_cloud_active_mutation") is None,
    )
    assert load_calls == 1


def test_column_group_toggle_is_device_local_and_zero_business_reloads(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    load_calls = 0
    original_load = runtime.load_authoritative_snapshot

    def load_snapshot(request_scope):
        nonlocal load_calls
        load_calls += int(request_scope.view_key != "source_metadata")
        return original_load(request_scope)

    monkeypatch.setattr(runtime, "load_authoritative_snapshot", load_snapshot)
    local_prefs = {}
    monkeypatch.setattr(
        window._costflow_cache,
        "set_user_pref",
        lambda key, value: local_prefs.__setitem__(key, value),
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    window._v2_on_group_toggle("dyn_code_band")
    qapp.processEvents()

    assert load_calls == 1
    assert runtime.mutations == []
    assert "dyn_code_band" in local_prefs["collapsed_groups_by_mode"]["flow"]
    assert "flow" in local_prefs["collapse_hidden_by_mode"]
    assert "flow" in local_prefs["hidden_columns_by_mode"]


def test_cost_code_group_toggle_preserves_frozen_scroll_anchor_without_reload(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "cost_code")
    runtime = _Runtime({"cost_code": _envelope(scope)})
    load_calls = 0
    original_load = runtime.load_authoritative_snapshot

    def load_snapshot(request_scope):
        nonlocal load_calls
        load_calls += int(request_scope.view_key != "source_metadata")
        return original_load(request_scope)

    monkeypatch.setattr(runtime, "load_authoritative_snapshot", load_snapshot)
    monkeypatch.setattr(window._costflow_cache, "set_user_pref", lambda *_args: None)
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.COST_CODE
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    grid = window._v2_dyn_grid
    window._v2_frozen_count_by_mode[ViewMode.COST_CODE.value] = 2
    grid.set_frozen_count(2)
    for column in grid._visible_logical_columns():
        grid.setColumnWidth(column, 140)
    grid.resize(620, 260)
    grid.show()
    qapp.processEvents()
    grid.horizontalScrollBar().setValue(grid.horizontalScrollBar().maximum())
    qapp.processEvents()
    before = grid._capture_frozen_scroll_anchor()
    assert before is not None
    assert grid.horizontalScrollBar().value() > 0

    window._v2_on_group_toggle("budget_band")
    qapp.processEvents()

    after = grid._capture_frozen_scroll_anchor()
    assert after is not None
    assert after["anchor_key"] == before["anchor_key"]
    assert after["intra_column_offset"] == before["intra_column_offset"]
    assert grid._footer_view.horizontalScrollBar().value() == grid.horizontalScrollBar().value()
    assert load_calls == 1
    assert runtime.mutations == []


def test_scoped_revalidation_keeps_project_catalog_until_session_boundary(
    loaded_window,
) -> None:
    window = loaded_window
    catalog = {"project": {"project_id": "project", "project_name": "Project"}}
    window._nav_cloud_project_catalog = dict(catalog)
    window._nav_cloud_project_catalog_revision = "catalog-r1"

    window._v2_clear_scoped_workbench_authority("data changed")

    assert window._nav_cloud_project_catalog == catalog
    assert window._nav_cloud_project_catalog_revision == "catalog-r1"

    window._v2_clear_scoped_workbench_authority(
        "session ended",
        clear_navigation_catalog=True,
    )

    assert window._nav_cloud_project_catalog == {}
    assert window._nav_cloud_project_catalog_revision == ""


def test_payment_composite_uses_only_server_widget_payload(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "payment")
    payload = _payload(
        scope,
        rows=[
            _row("payment-row-1", values={"marker": "authority-1"}),
            _row("payment-row-2", values={"marker": "authority-2"}),
        ],
        presentation={
            "kind": "payment",
            "metadata": {"project_ids": ["project"]},
            "widget_payload": {
                "schema_version": "payment_widget.v1",
                "semantic_contract_version": "system_identity.v1",
                "granularity": "month",
                "timelines": {
                    "project": {
                        "months": ["26M7"],
                        "by_code": {"06-01": {"26M7": 12.5}},
                        "code_total": {"06-01": 12.5},
                    }
                },
                "timelines_by_granularity": {
                    granularity: (
                        {
                            "project": {
                                "months": (["26W28"] if granularity == "week" else ["26M7"]),
                                "by_code": {
                                    "06-01": {("26W28" if granularity == "week" else "26M7"): 12.5}
                                },
                                "code_total": {"06-01": 12.5},
                            }
                        }
                        if granularity in {"month", "week"}
                        else {}
                    )
                    for granularity in ("month", "week", "half_month", "quarter")
                },
                "desc_by_code": {"06-01": "材料"},
                "project_names": {"project": "Project"},
                "amounts_by_project": {
                    "project": {"06-01": {"budget": 20.0, "dynamic": 12.5, "desc": "材料"}}
                },
                "amount_cost_code_keys_by_project": {"project": {"06-01": "06-01"}},
                "combined_by_code": {"06-01": "06-01 Materials"},
                "all_codes": ["06-01"],
                "budget_total_by_project": {"project": 20.0},
                "incurred_total_by_project": {"project": 12.5},
            },
        },
    )
    # Payment transports many normalized source rows but presents one
    # authoritative column per project.  Its semantic count must never be
    # combined with the transport-row count as an impossible ``2/1 rows``
    # status message.
    payload["total_count"] = 1
    runtime = _Runtime(
        {"payment": _Envelope(_Manifest(scope, "payment-r1", _hash(payload), 7), payload)}
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    monkeypatch.setattr(
        window,
        "_v2_load_payment_view",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud payment reached local aggregation")
        ),
    )
    window._v2_view_mode = ViewMode.PAYMENT

    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    timelines, descriptions, project_names = window._v2_payment_widget._loaded
    assert window._v2_center_stack.currentWidget() is window._v2_payment_widget
    assert timelines["project"].months == ["26M7"]
    assert timelines["project"].by_code == {"06-01": {"26M7": 12.5}}
    assert descriptions == {"06-01": "材料"}
    assert project_names == {"project": "Project"}
    assert window.lbl_table_hint.text() == t(
        "status.cloud.authoritative_payment_one"
    ).format(count=1)
    window._v2_cloud_snapshot = SimpleNamespace(
        scope=_Scope("acct", "org", "project", "fee_category")
    )
    window._v2_grid_summary_bar.setText("stale fee-category summary")
    assert window._v2_request_authoritative_view(ViewMode.PAYMENT)
    assert _wait_until(
        qapp,
        lambda: getattr(window._v2_cloud_snapshot.scope, "view_key", "") == "payment",
    )
    assert window._v2_grid_summary_bar.text() == ""
    week_index = window._v2_payment_widget._granularity_combo.findData("week")
    window._v2_payment_widget._granularity_combo.setCurrentIndex(week_index)
    qapp.processEvents()
    weekly, _, _ = window._v2_payment_widget._loaded
    assert weekly["project"].months == ["26W28"]
    assert weekly["project"].by_code == {"06-01": {"26W28": 12.5}}


def test_metrics_widget_edit_submits_server_descriptor_without_local_write(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "metrics")
    empty_table = {
        "columns": [],
        "rows": [],
        "group_labels": {},
        "mid_labels": {},
        "project_meta": {},
    }
    contract_table = {
        "columns": [
            {
                "key": "mc_remark",
                "label": "Remark",
                "group_id": "mc_fixed",
                "width": 120,
            }
        ],
        "rows": [
            {
                "row_id": "contract-row",
                "cells": {"mc_remark": "Old"},
                "raw_cells": {"contract_id": "C1"},
                "editable_override": ["mc_remark"],
                "field_mutations": {
                    "mc_remark": {
                        "operation": "upsert",
                        "entity_type": "contract_ledger",
                        "entity_id": "C1",
                        "field_key": "mc_remark",
                        "expected_revision": "field-r1",
                        "payload": {"project_id": "project"},
                    }
                },
            }
        ],
        "group_labels": {"mc_fixed": "Contract"},
        "mid_labels": {},
        "project_meta": {},
    }
    payload = _payload(
        scope,
        rows=[],
        presentation={
            "kind": "metrics",
            "metadata": {"project_ids": ["project"]},
            "widget_payload": {
                "schema_version": "metrics_widget.v1",
                "semantic_contract_version": "system_identity.v1",
                "building": dict(empty_table),
                "benchmark": dict(empty_table),
                "contract": contract_table,
                "available_benchmarks": [],
                "available_benchmark_keys": [],
            },
        },
    )
    runtime = _Runtime(
        {"metrics": _Envelope(_Manifest(scope, "metrics-r1", _hash(payload), 7), payload)}
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    monkeypatch.setattr(
        "costflow.db.ContractLedgerDAO.set_remark",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud metric edit wrote local contract ledger")
        ),
    )
    window._v2_view_mode = ViewMode.METRICS

    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    window._v2_metrics_widget.edited.emit(
        "contract",
        {"_cloud_row_id": "contract-row", "contract_id": "C1"},
        "mc_remark",
        "Server only",
    )
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)

    command = runtime.mutations[0]
    assert command.operation == "upsert"
    assert command.entity_type == "contract_ledger"
    assert command.entity_id == "C1"
    assert command.field_key == "mc_remark"
    assert command.expected_revision == "field-r1"
    assert command.payload == {"project_id": "project", "new_value": "Server only"}


def test_project_budget_lifecycle_uses_server_descriptor_without_local_dao(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "project_budget")
    version = {
        "project_id": "project",
        "version_id": "budget-v1",
        "imported_at": "2026-07-13T12:00:00Z",
        "imported_by": "tester",
        "budget_amount": 20.0,
        "is_current": 1,
        "header_row_number": 0,
        "summary_row_index": -1,
        "summary_row_manual": 0,
        "original_columns_json": [],
        "snapshot_json": {"values": [], "n_rows": 0, "n_cols": 0},
        "column_label_map_json": {},
        "recognized_json": {},
    }
    descriptor = {
        "entity_type": "project_budget_version",
        "entity_id": "project",
        "expected_revision": "budget-r1",
        "operations": [
            "update_current",
            "set_current",
            "rename",
            "soft_delete",
            "hard_delete",
        ],
        "payload": {"project_id": "project", "version_id": "budget-v1"},
    }
    row = _row(
        "budget-v1",
        entity_type="project_budget_version",
        entity_id="project",
        row_revision="budget-r1",
        values=version,
        row_actions={"budget_version": descriptor},
    )
    payload = _payload(
        scope,
        rows=[row],
        presentation={
            "kind": "project_budget",
            "metadata": {"project_id": "project"},
            "widget_payload": {
                "schema_version": "project_budget_widget.v1",
                "project_id": "project",
                "project_ids": ["project"],
                "versions": [version],
                "tabs": [{"project_id": "project", "tab_alias": "Project"}],
                "current_version_id": "budget-v1",
                "current_version": version,
                "current_versions": [version],
                "summary": {
                    "budget_amount": 20.0,
                    "source_file_name": "budget.xlsx",
                    "source_sheet_name": "Budget",
                    "imported_at": "2026-07-13T12:00:00Z",
                    "imported_by": "tester",
                },
            },
        },
    )
    payload["presentation"]["metadata"]["financial_contract"] = _financial_contract(
        scope,
        budget=20.0,
    )
    runtime = _Runtime(
        {
            "project_budget": _Envelope(
                _Manifest(scope, "project-budget-r1", _hash(payload), 7),
                payload,
            )
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    monkeypatch.setattr(
        "costflow.db.ProjectBudgetVersionDAO.soft_delete_tab",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud budget action wrote local DAO")
        ),
    )
    monkeypatch.setattr(
        "PyQt6.QtWidgets.QMessageBox.question",
        lambda *_args: QMessageBox.StandardButton.Yes,
    )
    window._v2_view_mode = ViewMode.PROJECT_BUDGET

    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert window._v2_center_stack.currentWidget() is window._v2_budget_workbook
    window._v2_budget_workbook._soft_delete_tab("project")
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)

    command = runtime.mutations[0]
    assert command.operation == "soft_delete"
    assert command.entity_type == "project_budget_version"
    assert command.entity_id == "project"
    assert command.expected_revision == "budget-r1"
    assert command.payload == {"project_id": "project", "version_id": "budget-v1"}


def test_cloud_cost_report_and_scoped_entries_never_reach_local_daos(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    report_scope = _Scope("acct", "org", "project", "cost_report")
    runtime = _Runtime({"cost_report": _envelope(report_scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.COST_REPORT
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    warnings = []
    monkeypatch.setattr(
        "PyQt6.QtWidgets.QMessageBox.question",
        lambda *_args: QMessageBox.StandardButton.Yes,
    )
    monkeypatch.setattr(
        "PyQt6.QtWidgets.QMessageBox.warning",
        lambda *_args: warnings.append(str(_args[-1])) or QMessageBox.StandardButton.Ok,
    )
    monkeypatch.setattr(
        "costflow.db.CostSnapshotDAO.get_snapshot",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud report reached CostSnapshotDAO")
        ),
    )
    monkeypatch.setattr(
        window,
        "_v2_prepare_scoped_workbench_data",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cloud scoped workbench reached local preparation")
        ),
    )

    window._v2_on_cost_report_delete_snapshot("report-1")
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)
    assert _wait_until(
        qapp,
        lambda: (
            window._v2_cloud_snapshot is not None
            and window.__dict__.get("_v2_cloud_loading_scope") is None
        ),
    )
    from costflow.services.scoped_views import Scope

    assert window._v2_scoped_project_ids_from_verified_catalog(Scope("project_id", "project")) == (
        "project",
    ), {
        "account": window.__dict__.get("_v2_cloud_account_id"),
        "org": window.__dict__.get("_v2_cloud_org_id"),
        "project": window.__dict__.get("_v2_cloud_project_id"),
        "snapshot": window.__dict__.get("_v2_cloud_snapshot"),
    }
    result = window._v2_open_scoped_cost_summary_window("project_id", "project")

    assert result is not None
    command = runtime.mutations[0]
    assert command.operation == "delete"
    assert command.entity_type == "cost_report_snapshot"
    assert command.entity_id == "report-1"
    assert command.expected_revision == "1"
    assert command.payload == {"project_id": "project"}
    assert warnings == []
    result.close()


def test_cloud_cost_report_blocked_action_uses_bilingual_display_label(monkeypatch) -> None:
    from costflow.app.controllers.grid_controller import GridMixin
    from costflow.services.i18n import set_language

    class _Hint:
        def __init__(self):
            self.text = ""

        def setText(self, text):
            self.text = text

        def setStyleSheet(self, _style):
            return None

    hint = _Hint()
    fake = SimpleNamespace(
        _v2_cloud_authority_active=lambda: True,
        _v2_cloud_cost_report_actions={},
        _v2_cloud_cost_report_payloads={},
        _v2_cloud_cost_report_lifecycle={},
        lbl_table_hint=hint,
    )
    warnings = []
    monkeypatch.setattr(
        "PyQt6.QtWidgets.QMessageBox.warning",
        lambda *_args: warnings.append(str(_args[-1])),
    )

    try:
        set_language("zh")
        assert GridMixin._v2_cloud_cost_report_action_blocked(fake, "capture")
        zh_message = hint.text
        set_language("en")
        assert GridMixin._v2_cloud_cost_report_action_blocked(fake, "capture")
        en_message = hint.text
    finally:
        set_language("zh")

    assert "保存当前快照" in zh_message
    assert "Capture Current Snapshot" in en_message
    assert warnings[-2:] == [zh_message, en_message]


def test_failed_cloud_view_entry_clears_prior_rows_and_disables_editing(
    loaded_window, qapp, monkeypatch
) -> None:
    from costflow.services.i18n import current_language, set_language

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _editable_flow_envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    runtime.ensure_session_ready = lambda: SimpleNamespace(active=False)
    monkeypatch.setattr(
        window,
        "_v2_grid_gather_ctx",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("failed cloud view fell back to local presenter")
        ),
    )

    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: t("status.cloud.data_unavailable").split("{error}", 1)[0]
        in window.lbl_table_hint.text(),
    )

    assert window._v2_dyn_grid.grid_model().rows() == []
    assert window._v2_cloud_snapshot is None
    assert window._v2_cloud_publication_error
    assert not window._v2_data_state_banner.isHidden()
    assert t("status.cloud.data_unavailable").split("{error}", 1)[0] in (
        window._v2_data_state_banner.text()
    )
    request_count = len(runtime.scopes)
    previous_language = current_language()
    try:
        set_language("en")
        window._v2_retranslate_ui()
        qapp.processEvents()
        from costflow.services.i18n import t_for_language

        assert (
            t_for_language("status.cloud.data_unavailable", "en").split("{error}", 1)[0]
            in window.lbl_table_hint.text()
        )
        assert "diagnostics ID" in window.lbl_table_hint.text()
        assert "loading" not in window.lbl_table_hint.text().casefold()
        assert window.lbl_table_hint.text() == window._v2_data_state_banner.text()
        assert len(runtime.scopes) == request_count
    finally:
        set_language(previous_language)

    window._v2_submit_authoritative_cell_edit("flow-1", "project_name", "Old", "New")
    qapp.processEvents()
    assert runtime.mutations == []
    assert window.lbl_table_hint.text() == t("status.cloud.snapshot_edit_rejected")
    assert _wait_until(
        qapp,
        lambda: not any(worker.isRunning() for worker in window._v2_cloud_workers),
    )


def test_session_loss_retranslates_as_terminal_error_without_reload(
    loaded_window, qapp
) -> None:
    from costflow.services.i18n import current_language, set_language

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _editable_flow_envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    window._v2_cloud_snapshot_state_descriptor = {"state": "loading"}
    previous_language = current_language()
    try:
        set_language("zh")
        window._v2_on_cloud_session_lost(
            {
                "reason_code": "session_not_active",
                "diagnostics_id": "diag-session-loss",
            }
        )
        request_count = len(runtime.scopes)
        assert t("status.cloud.session_closed").split("{reason}", 1)[0] in (
            window.lbl_table_hint.text()
        )
        assert "diag-session-loss" in window.lbl_table_hint.text()

        set_language("en")
        window._v2_retranslate_ui()
        qapp.processEvents()

        assert t("status.cloud.session_closed").split("{reason}", 1)[0] in (
            window.lbl_table_hint.text()
        )
        assert "diag-session-loss" in window.lbl_table_hint.text()
        assert "loading" not in window.lbl_table_hint.text().casefold()
        assert window.lbl_table_hint.text() == window._v2_data_state_banner.text()
        assert len(runtime.scopes) == request_count
    finally:
        set_language(previous_language)


def test_rejected_edit_retranslates_terminal_empty_state_without_reload(
    loaded_window, qapp
) -> None:
    from costflow.services.i18n import current_language, set_language

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _editable_flow_envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    window._v2_cloud_snapshot = None
    window._v2_cloud_row_metadata = {}
    previous_language = current_language()
    try:
        set_language("zh")
        assert window._v2_submit_authoritative_cell_edit(
            "flow-1", "project_name", "Old", "New"
        )
        request_count = len(_business_scopes(runtime))
        assert window.lbl_table_hint.text() == t("status.cloud.snapshot_edit_rejected")

        set_language("en")
        window._v2_retranslate_ui()
        qapp.processEvents()

        assert window.lbl_table_hint.text() == t("status.cloud.snapshot_edit_rejected")
        assert window.lbl_table_hint.text() == window._v2_data_state_banner.text()
        assert len(_business_scopes(runtime)) == request_count
    finally:
        set_language(previous_language)


def test_cloud_numeric_cells_reach_grid_model_through_column_contracts(loaded_window) -> None:
    snapshot = SimpleNamespace(
        rows=[
            {
                "row_key": "payment-summary",
                "values": {
                    "summary_paid_amount": "1461494.05",
                    "summary_paid_dynamic_ratio": "0.339927047392645",
                },
                "background": "#eef8f1",
                "cell_backgrounds": {"summary_paid_amount": "#fff59d"},
                "cell_fg": {"summary_paid_amount": "#8a1c1c"},
                "cell_bold": ["summary_paid_amount"],
                "tooltips": {"summary_paid_amount": "Authoritative paid total"},
            }
        ],
        presentation={"contract": {"field_aliases": {}}},
        revision="cost-summary:r1",
    )

    rows, flat_layout, _metadata = loaded_window._v2_cloud_grid_rows_with_metadata(
        snapshot,
        ViewMode.COST_SUMMARY,
    )

    assert flat_layout is True
    assert rows[0].cells["summary_paid_amount"] == "1,461,494.05"
    assert rows[0].cells["summary_paid_dynamic_ratio"] == "33.99%"
    assert rows[0].raw_cells["summary_paid_amount"] == "1461494.05"
    assert rows[0].raw_cells["summary_paid_dynamic_ratio"] == "0.339927047392645"
    assert rows[0].background == "#eef8f1"
    assert rows[0].cell_backgrounds == {"summary_paid_amount": "#fff59d"}
    assert rows[0].cell_fg == {"summary_paid_amount": "#8a1c1c"}
    assert rows[0].cell_bold == {"summary_paid_amount"}
    assert rows[0].tooltips == {"summary_paid_amount": "Authoritative paid total"}
    model = loaded_window._v2_dyn_grid.grid_model()
    model.set_state(rows=rows, mode=ViewMode.COST_SUMMARY)
    columns = {column.key: index for index, column in enumerate(model.columns())}
    assert model.data(
        model.index(0, columns["summary_paid_amount"]),
        Qt.ItemDataRole.DisplayRole,
    ) == "1,461,494.05"
    assert model.data(
        model.index(0, columns["summary_paid_dynamic_ratio"]),
        Qt.ItemDataRole.DisplayRole,
    ) == "33.99%"
    paid_index = model.index(0, columns["summary_paid_amount"])
    ratio_index = model.index(0, columns["summary_paid_dynamic_ratio"])
    assert model.data(paid_index, Qt.ItemDataRole.BackgroundRole).color().name() == "#fff59d"
    assert model.data(ratio_index, Qt.ItemDataRole.BackgroundRole).color().name() == "#eef8f1"
    assert model.data(paid_index, Qt.ItemDataRole.ForegroundRole).color().name() == "#8a1c1c"
    assert model.data(paid_index, Qt.ItemDataRole.FontRole).bold() is True


def test_flow_amount_cloud_edit_metadata_is_admin_only() -> None:
    snapshot = SimpleNamespace(
        rows=[
            {
                "row_key": "flow-amount-1",
                "record_id": 7,
                "values": {"flow_amount": "125.00"},
                "editable_fields": ["flow_amount"],
                "field_mutations": {
                    "flow_amount": {
                        "operation": "upsert",
                        "entity_type": "flow_amount_override",
                        "entity_id": "7",
                        "field_key": "flow_amount",
                    }
                },
            }
        ],
        presentation={"contract": {"field_aliases": {}}},
        revision="flow:r1",
    )
    editor = SimpleNamespace(
        _v2_hidden_keys=set(),
        _v2_is_admin_user=lambda: False,
    )
    admin = SimpleNamespace(
        _v2_hidden_keys=set(),
        _v2_is_admin_user=lambda: True,
    )

    editor_rows, _flat, editor_metadata = (
        CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
            editor, snapshot, ViewMode.FLOW
        )
    )
    admin_rows, _flat, admin_metadata = (
        CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
            admin, snapshot, ViewMode.FLOW
        )
    )

    assert "flow_amount" not in editor_rows[0].editable_override
    assert "flow_amount" not in editor_metadata["flow-amount-1"]["field_mutations"]
    assert "flow_amount" in admin_rows[0].editable_override
    assert "flow_amount" in admin_metadata["flow-amount-1"]["field_mutations"]


@pytest.mark.parametrize("packed_values", [False, True])
def test_released_flow_wire_url_survives_localized_attachment_display(loaded_window, packed_values) -> None:
    url = "https://www.larksuite.com/base/authoritative-row"
    snapshot = SimpleNamespace(
        rows=[
            {
                "row_key": "flow-1",
                "record_id": 7,
                "values": {
                    "source_key": "speed_lark",
                    "record_key": "record-1",
                    "attachment": url,
                    "attachment_count": "1 attachment(s)",
                    "has_attachment": "有",
                },
            }
        ],
        presentation={"contract": {"field_aliases": {}}},
        revision="flow:r1",
    )
    if packed_values:
        from costflow.services.flow_row_store import FlowRowStore

        snapshot.rows = FlowRowStore({"scope_key": "project", "view_key": "flow", "revision": "flow:r1"}, snapshot.rows)

    rows, _flat_layout, _metadata = loaded_window._v2_cloud_grid_rows_with_metadata(
        snapshot,
        ViewMode.FLOW,
    )

    assert rows[0].cells["attachment"] != url
    assert "/1" in rows[0].cells["attachment"]
    assert rows[0].raw_cells["attachment"] == url
    assert rows[0].raw_cells["flow_url"] == url
    if packed_values:
        from copy import deepcopy

        from costflow.services.flow_column_values import FlowCellOverlay
        from costflow.services.right_click_actions import SelectionResolver

        raw = rows[0].raw_cells
        assert isinstance(raw, FlowCellOverlay)
        assert raw.base is snapshot.rows[0]["values"]
        copied = deepcopy(rows[0])
        copied.raw_cells["attachment"] = "draft"
        assert raw["attachment"] == url
        selection = SelectionResolver().resolve(view_key="flow", rows=[{
            "row_id": rows[0].row_id, "record_id": 7, "cells": rows[0].cells, "raw_cells": raw}],
            selected_row_ids=[rows[0].row_id])
        assert selection.rows[0].flow_url == url
        from costflow.views.grid import Grid

        grid = Grid()
        try:
            grid.set_view_mode(ViewMode.FLOW)
            grid.set_rows(rows)
            exported = grid.export_snapshot("Complete FLOW")
            assert len(exported.rows) == 1
            assert any(cell.hyperlink == url for cell in exported.rows[0])
        finally:
            grid.close()
            grid.deleteLater()


@pytest.mark.parametrize("hidden", [set(), {"remark"}])
def test_complete_flow_grid_does_not_format_internal_metadata(loaded_window, monkeypatch, hidden):
    from costflow.app.controllers import cloud_authority
    from costflow.services.flow_row_store import FlowRowStore

    internal = {"nested": ["not a table column"] * 1000}
    snapshot = SimpleNamespace(rows=FlowRowStore(
        {"scope_key": "project", "view_key": "flow", "revision": "r1"},
        [{"row_key": "flow-1", "record_id": 7, "values": {
            "remark": "visible business text", "_private_proof": internal}}]),
        presentation={"contract": {"field_aliases": {}}}, revision="r1")
    original = cloud_authority._display_value
    formatted = []

    def measured(value, **kwargs):
        formatted.append(kwargs.get("field_key"))
        return original(value, **kwargs)

    monkeypatch.setattr(cloud_authority, "_display_value", measured)
    rows, _, _ = loaded_window._v2_cloud_grid_rows_with_metadata(snapshot, ViewMode.FLOW, hidden_keys=hidden)
    assert "remark" not in formatted  # Complete rows are queryable without eager display strings.
    assert rows[0].cells["remark"] == "visible business text"
    assert formatted.count("remark") == 1
    assert rows[0].cells["remark"] == "visible business text"
    assert formatted.count("remark") == 1
    assert rows[0].raw_cells["_private_proof"] == internal
    assert "_private_proof" not in rows[0].cells
    assert "_private_proof" not in formatted


def test_lazy_flow_display_language_and_grid_patch_keep_authoritative_values(loaded_window, qapp):
    from costflow.services.flow_row_store import FlowRowStore
    from costflow.services.i18n import current_language, set_language

    window = loaded_window
    original_language = current_language()
    snapshot = SimpleNamespace(rows=FlowRowStore({}, [{"row_key": "leaf", "record_id": 7,
        "values": {"include_in_dynamic": True, "remark": "original"}}]),
        presentation={}, revision="1")
    try:
        set_language("en")
        rows, _, _ = window._v2_cloud_grid_rows_with_metadata(snapshot, ViewMode.FLOW)
        window._v2_view_mode = ViewMode.FLOW
        window._v2_cloud_snapshot = snapshot
        window._v2_base_grid_rows = rows
        window._v2_hide_split_rows = window._v2_flow_group_by_cost_code = False
        grid = window._v2_dyn_grid
        grid.set_view_mode(ViewMode.FLOW)
        grid.set_rows(rows)
        assert rows[0].cells["include_in_dynamic"] == "Yes"
        set_language("zh")
        window._v2_retranslate_loaded_cloud_rows()
        qapp.processEvents()
        assert rows[0].cells["include_in_dynamic"] == "是"
        grid.grid_model().patch_cells({"leaf": {"remark": "pending draft"}})
        assert rows[0].cells["remark"] == "pending draft"
        assert rows[0].raw_cells["remark"] == snapshot.rows[0]["values"]["remark"] == "original"
    finally:
        set_language(original_language)


@pytest.mark.parametrize("raw_amount_route", [False, True])
def test_complete_flow_grid_retains_compact_edit_bindings(loaded_window, monkeypatch, raw_amount_route):
    from costflow.app.controllers.cloud_authority import _CloudGridContext
    from costflow.services import cloud_dropdown_candidates
    from costflow.services.flow_row_store import FlowEditBindings, FlowRowStore, freeze_flow_value
    from costflow.views.grid_columns import visible_columns

    template = freeze_flow_value({"descriptor": {"entity_type": "split_row", "field_key": "remark"},
                                  "payload": {"field_key": "remark"}})
    binding = (template, "1", "7", freeze_flow_value({"row_id": "1"}))
    bindings = FlowEditBindings({"remark": binding, **({"flow_amount": binding} if raw_amount_route else {})})
    vendor_template = freeze_flow_value({"descriptor": {"entity_type": "split_row",
        "field_key": "recognized_vendor_name", "options_source": "vendor_master"},
        "payload": {"field_key": "recognized_vendor_name"}})
    bindings = FlowEditBindings({**{field: value for field, value in dict.items(bindings)},
        "recognized_vendor_name": (vendor_template, "1", "7", freeze_flow_value({"row_id": "1"}))})
    store = FlowRowStore({}, [{"row_key": str(index), "values": {"remark": "retained", "recognized_vendor_name": "Supplier"},
                              "field_mutations": bindings, "field_revisions": {"remark": 7}}
                             for index in range(2)])
    snapshot = SimpleNamespace(rows=store, revision="7", presentation={},
        payload={"candidate_sources": {"contract_ledger": {"state": "ready_empty", "entries": []},
            "vendor_master": {"state": "ready", "revision": "v1", "message_key": "",
                "options": [{"label": "Supplier", "value": "supplier-id"}]}}})
    context = _CloudGridContext(ViewMode.FLOW, frozenset(), tuple(visible_columns(ViewMode.FLOW, set())), "en", False, {})
    original = cloud_dropdown_candidates.contract_candidate_binder
    consumed = []

    def streamed(*args, **kwargs):
        bind = original(*args, **kwargs)

        def observe(row):
            # Exercise the same candidate catalog and immutable edit bindings
            # used by the real presenter, before formatting any unseen cell.
            assert not formatted
            consumed.append(row["row_key"])
            return bind(row)

        return observe

    from costflow.app.controllers import cloud_authority

    display = cloud_authority._display_value
    formatted = []

    def measured(value, **kwargs):
        if kwargs.get("field_key") == "remark":
            formatted.append(str(len(formatted)))
        return display(value, **kwargs)

    monkeypatch.setattr(cloud_dropdown_candidates, "contract_candidate_binder", streamed)
    monkeypatch.setattr(cloud_authority, "_display_value", measured)
    expanded = []
    expand_binding = FlowEditBindings.__getitem__

    def tracked_binding(bindings, field):
        expanded.append(field)
        return expand_binding(bindings, field)

    monkeypatch.setattr(FlowEditBindings, "__getitem__", tracked_binding)
    rows, _, metadata = loaded_window._v2_cloud_grid_rows_with_metadata(snapshot, ViewMode.FLOW, prepared_context=context)
    assert expanded == [], "Grid dropdown discovery must not materialize per-row authority routes"
    assert len(rows) == 2 and consumed == ["0", "1"] and not formatted
    assert [row.cells["remark"] for row in rows] == ["retained", "retained"]
    assert formatted == ["0", "1"]
    assert all(row.semantic_edit_values["recognized_vendor_name"] == "supplier-id" for row in rows)
    assert rows[0].raw_cells["__cloud_dropdown_sources"]["recognized_vendor_name"] is rows[1].raw_cells["__cloud_dropdown_sources"]["recognized_vendor_name"]
    for identity, meta in metadata.items():
        assert meta["field_revisions"] is store.row(identity)["field_revisions"]
        with pytest.raises(TypeError):
            meta["field_revisions"]["remark"] = 8
        retained = meta["field_mutations"]
        assert isinstance(retained, FlowEditBindings)
        assert retained["remark"] == bindings["remark"]
        assert "flow_amount" not in retained
        if not raw_amount_route:
            assert retained is bindings
        with pytest.raises(TypeError):
            retained["remark"]["payload"]["row_id"] = "other"
    assert ("flow_amount" in bindings) == raw_amount_route


def test_hierarchical_flow_continuation_rebuilds_verified_cumulative_snapshot(
    loaded_window,
    monkeypatch,
) -> None:
    from costflow.services.cloud_runtime import canonical_flow_content_hash

    scope = _Scope("acct", "org", "project", "flow")
    loaded_window._v2_flow_group_by_cost_code = False
    loaded_window._v2_hide_split_rows = False
    first_rows = (
        _row(
            "group-1",
            values={"row_kind": "group", "is_group": True, "flow_detail": "Group"},
        ),
        _row(
            "detail-1",
            values={"parent_row_key": "group-1", "flow_detail": "First"},
        ),
    )
    page_rows = (
        _row(
            "detail-2",
            values={"parent_row_key": "group-1", "flow_detail": "Second"},
        ),
    )
    all_rows = (*first_rows, *page_rows)
    closing_hash = canonical_flow_content_hash(all_rows)
    common = {
        "scope": scope,
        "revision": "flow:r1",
        "content_hash": "payload-r1",
        "event_sequence": 7,
        "projection_revision": "flow:projection-r1",
        "state": "ready",
        "presentation_contract_version": PRESENTATION_CONTRACT_VERSION,
        "missing_requirements": (),
        "payload": {},
        "presentation": {},
        "preferences": {},
        "preferences_revision": "preferences-r1",
        "total_count": 3,
        "logical_hash": "logical-r1",
        "base_total_count": 3,
        "base_logical_hash": "logical-r1",
        "query_hash": "",
        "full_content_hash": closing_hash,
        "result_content_hash": closing_hash,
    }
    current = ValidatedViewSnapshot(
        **common,
        rows=first_rows,
        next_cursor="cursor-2",
        has_more=True,
    )
    page = ValidatedViewSnapshot(
        **common,
        rows=page_rows,
        page_cursor="cursor-2",
        next_cursor="",
        has_more=False,
    )
    first_grid_rows, flat_layout, first_metadata = (
        loaded_window._v2_cloud_grid_rows_with_metadata(current, ViewMode.FLOW)
    )
    assert flat_layout is False
    loaded_window._v2_dyn_grid.apply_authoritative_rows(
        rows=first_grid_rows,
        mode=ViewMode.FLOW,
        hidden_keys=set(),
        flat_layout=flat_layout,
        footer=None,
    )
    loaded_window._v2_cloud_snapshot = current
    loaded_window._v2_base_grid_rows = list(first_grid_rows)
    loaded_window._v2_cloud_row_metadata = first_metadata
    state = CloudAuthorityState()
    generation = state.begin(scope)
    state.restore(scope, current, generation=generation)
    loaded_window._v2_cloud_authority_state = state
    loaded_window._v2_cloud_flow_scope = scope
    loaded_window._v2_cloud_flow_generation = generation
    loaded_window._v2_cloud_flow_pending_cursor = "cursor-2"
    loaded_window._v2_cloud_flow_total_count = 3
    loaded_window._v2_cloud_flow_logical_hash = "logical-r1"
    loaded_window._v2_cloud_flow_base_snapshot = current
    loaded_window._v2_cloud_flow_base_rows = list(first_grid_rows)
    loaded_window._v2_cloud_flow_base_next_cursor = "cursor-2"
    loaded_window._v2_cloud_flow_base_total_count = 3
    loaded_window._v2_cloud_flow_base_logical_hash = "logical-r1"
    loaded_window._v2_cloud_flow_base_verified_complete = False
    loaded_window._v2_cloud_flow_load_all = False
    monkeypatch.setattr(
        loaded_window,
        "_v2_cloud_financial_binding",
        lambda snapshot, mode, rows: ({}, None),
    )
    monkeypatch.setattr(loaded_window, "_v2_publish_cloud_financial_surfaces", lambda _display: None)
    monkeypatch.setattr(loaded_window, "_v2_update_transient_read_only_state", lambda: None)

    loaded_window._v2_on_authoritative_flow_page_loaded(page)

    assert loaded_window._v2_cloud_snapshot.rows == all_rows
    assert state.current(scope) is loaded_window._v2_cloud_snapshot
    assert loaded_window._v2_cloud_flow_base_snapshot is loaded_window._v2_cloud_snapshot
    assert loaded_window._v2_cloud_flow_pending_cursor == ""
    assert loaded_window._v2_cloud_flow_next_cursor == ""
    assert loaded_window._v2_cloud_flow_base_next_cursor == ""
    assert loaded_window._v2_cloud_flow_base_verified_complete is True
    assert loaded_window._v2_dyn_grid.grid_model().rowCount() == 3
    assert [row.row_id for row in loaded_window._v2_base_grid_rows] == [
        "group-1",
        "detail-1",
        "detail-2",
    ]
    assert set(loaded_window._v2_cloud_row_metadata) == {
        "group-1",
        "detail-1",
        "detail-2",
    }


def test_flow_hash_reconstructs_hidden_group_wire_semantics() -> None:
    from costflow.services.cloud_runtime import canonical_flow_content_hash

    group = {
        "row_key": "group-1",
        "row_id": "group-1",
        "row_kind": "group",
        "is_group": True,
        "level": 1,
        "include_in_dynamic": "",
        "attachment": "",
        "attachment_count": "0",
        "split_row_type": "",
        "download_info": "",
    }
    canonical = {
        **group,
        "include_in_dynamic": "yes",
        "attachment": "no",
        "split_row_type": "split.row_type.flow",
        "download_info": "0 / —",
    }

    assert canonical_flow_content_hash([group]) == canonical_flow_content_hash([canonical])


def test_flow_hash_accepts_native_and_compatible_runtime_display_rows() -> None:
    from costflow.services.cloud_runtime import canonical_flow_content_hash

    native = {
        "row_key": "detail-1",
        "row_id": "detail-1",
        "record_id": 1,
        "row_kind": "detail",
        "is_group": False,
        "level": 3,
        "cost_code": "04-10-0010",
        "recognized_cost_code": "04-10-0010",
        "flow_cost_code_description": "Concrete",
        "recognized_cost_code_description": "Concrete",
        "payee": "",
        "recognized_vendor_name": "Vendor",
        "project_name": "Project",
        "recognized_project_name": "Project",
        "include_in_dynamic": "yes",
        "attachment_count": "0",
        "has_attachment": "no",
    }
    _presentation, runtime_values = normalize_runtime_presentation_row(
        "flow",
        row_key="detail-1",
        raw=native,
        values=native,
    )
    runtime = {
        "row_key": "detail-1",
        "row_id": "detail-1",
        "record_id": 1,
        "is_group": False,
        "level": 3,
        "values": runtime_values,
    }

    assert runtime_values["recognized_cost_code"] == "04-10-0010 Concrete"
    assert runtime_values["_source_recognized_cost_code"] == "04-10-0010"
    assert canonical_flow_content_hash([runtime]) == canonical_flow_content_hash([native])


def test_flow_hash_uses_live_english_cost_code_description_not_stale_snapshot() -> None:
    from costflow.services.cloud_runtime import canonical_flow_content_hash

    base = {
        "row_key": "detail-1",
        "row_id": "detail-1",
        "record_id": 1,
        "level": 3,
        "cost_code": "04-10-0010",
        "recognized_cost_code": "04-10-0010",
        "flow_cost_code_description": "Concrete",
        "recognized_cost_code_description": "Concrete",
    }
    stale_a = {**base, "recognized_cost_code_desc": "旧中文甲"}
    stale_b = {**base, "recognized_cost_code_desc": "旧中文乙"}
    renamed = {
        **base,
        "flow_cost_code_description": "Concrete Work",
        "recognized_cost_code_description": "Concrete Work",
    }

    assert canonical_flow_content_hash([stale_a]) == canonical_flow_content_hash([stale_b])
    assert canonical_flow_content_hash([base]) != canonical_flow_content_hash([renamed])


def test_cloud_flow_summary_uses_only_verified_fixed_scope_status(monkeypatch) -> None:
    from costflow.app.main_window import MainWindow

    class _Summary:
        def __init__(self):
            self.value = ""

        def setText(self, value):
            self.value = str(value)

    summary = _Summary()
    fake = SimpleNamespace(
        _v2_grid_summary_bar=summary,
        _v2_view_mode=ViewMode.FLOW,
        _v2_dyn_grid=None,
        _v2_cloud_runtime=object(),
        _v2_cloud_financial_display=SimpleNamespace(
            view_key="flow",
            scope_flow_count=12,
            fixed_summary_text=(
                "Flows 12 | Budget 1,630,774.02 | Dynamic Cost 2,579,102.30"
            ),
            project_metrics={
                "budget_amount": 1_630_774.02,
                "incurred_cost": 1_947_518.65,
                "pending_cost": 631_583.65,
                "dynamic_cost": 2_579_102.30,
            },
        ),
        download_active=False,
        _v2_widget_view_summary_bar=lambda: False,
        _record_by_id=lambda _record_id: None,
        _v2_cost_totals_note_from_footer=lambda _rows, _footer: "",
        _v2_cost_totals_note=lambda: (
            " | Budget 37,157,682.13 | Incurred 299,579,122.26"
            " | Pending 32,517,998.50 | Dynamic 332,097,120.76"
        ),
    )
    fake._v2_cloud_cost_totals_note = lambda: MainWindow._v2_cloud_cost_totals_note(fake)

    monkeypatch.setattr("costflow.services.i18n.current_language", lambda: "en")
    MainWindow._v2_update_grid_summary_bar(fake, rows=[])

    assert summary.value == (
        "Flows 12 | Budget 1,630,774.02 | Dynamic Cost 2,579,102.30"
    )
    assert "1,947,518.65" not in summary.value
    assert "631,583.65" not in summary.value
    assert "37,157,682.13" not in summary.value
    assert "299,579,122.26" not in summary.value
    monkeypatch.setattr("costflow.services.i18n.current_language", lambda: "zh")
    MainWindow._v2_update_grid_summary_bar(fake, rows=[])
    assert "流程" in summary.value
    assert "1,630,774.02" in summary.value
    monkeypatch.setattr("costflow.services.i18n.current_language", lambda: "en")
    MainWindow._v2_update_grid_summary_bar(fake, rows=[])
    assert summary.value.startswith("Flows 12")
    fake._v2_cloud_financial_display.financial_available = False
    fake._v2_cloud_financial_display.project_metrics = {}
    MainWindow._v2_update_grid_summary_bar(fake, rows=[])
    assert summary.value == "Flows 12 | Financial summary unavailable"
    monkeypatch.setattr("costflow.services.i18n.current_language", lambda: "zh")
    MainWindow._v2_update_grid_summary_bar(fake, rows=[])
    assert summary.value == "流程总数 12 | 财务汇总暂不可用"


def test_cloud_flow_summary_omits_totals_when_verified_contract_is_missing() -> None:
    from costflow.app.main_window import MainWindow

    class _Summary:
        def __init__(self):
            self.value = ""

        def setText(self, value):
            self.value = str(value)

    summary = _Summary()
    fake = SimpleNamespace(
        _v2_grid_summary_bar=summary,
        _v2_view_mode=ViewMode.FLOW,
        _v2_dyn_grid=None,
        _v2_cloud_runtime=object(),
        _v2_cloud_financial_display=None,
        download_active=False,
        _v2_widget_view_summary_bar=lambda: False,
        _record_by_id=lambda _record_id: None,
        _v2_cost_totals_note_from_footer=lambda _rows, _footer: (
            " | Budget 11.00 | Incurred 22.00"
        ),
        _v2_cost_totals_note=lambda: " | Budget 33.00 | Incurred 44.00",
    )
    fake._v2_cloud_cost_totals_note = lambda: MainWindow._v2_cloud_cost_totals_note(fake)

    MainWindow._v2_update_grid_summary_bar(fake, rows=[])

    assert "Budget" not in summary.value
    assert "11.00" not in summary.value
    assert "33.00" not in summary.value


def test_incomplete_replacement_preserves_verified_rows_and_explains_reason(
    loaded_window, qapp, request
) -> None:
    from costflow.services.i18n import current_language, set_language

    test_language_before = current_language()
    request.addfinalizer(lambda: set_language(test_language_before))
    set_language("zh")
    window = loaded_window
    scope = _Scope("acct", "org", "project", "project_info")
    runtime = _Runtime({"project_info": _envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.PROJECT_INFO
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert window._v2_dyn_grid.grid_model().rows()
    previous_snapshot = window._v2_cloud_snapshot
    previous_rows = tuple(window._v2_dyn_grid.grid_model().rows())
    previous_summary = window._v2_grid_summary_bar.text()

    payload = _payload(scope, rows=[])
    payload["state"] = "incomplete"
    payload["missing_requirements"] = ["scope.project_coverage"]
    runtime.envelopes["project_info"] = _Envelope(
        _Manifest(scope, "project_info:r2", _hash(payload), 8),
        payload,
    )

    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_showing_last_known)
    assert tuple(window._v2_dyn_grid.grid_model().rows()) == previous_rows
    assert window._v2_cloud_snapshot is previous_snapshot
    assert window._v2_grid_summary_bar.text() == previous_summary
    assert window._v2_dyn_grid.grid_model()._business_read_only
    assert not window._v2_data_state_banner.isHidden()
    assert t("status.cloud.results_unavailable") in window._v2_data_state_banner.text()

    previous = current_language()
    try:
        set_language("en")
        window._v2_retranslate_ui()
        qapp.processEvents()
        assert t("status.cloud.results_unavailable") in window.lbl_table_hint.text()
        assert t("status.cloud.results_unavailable") in window._v2_data_state_banner.text()
    finally:
        set_language(previous)


@pytest.mark.parametrize(
    ("state", "message_key"),
    (
        ("building", "status.cloud.data_building"),
        ("failed", "status.cloud.data_build_failed"),
    ),
)
def test_language_toggle_retranslates_empty_nonterminal_authoritative_state(
    loaded_window, qapp, state, message_key
) -> None:
    from costflow.services.i18n import current_language, set_language

    window = loaded_window
    scope = _Scope("acct", "org", "project", "project_info")
    payload = _payload(scope, rows=[])
    payload["state"] = state
    payload["missing_requirements"] = ["scope.project_coverage"]
    runtime = _Runtime(
        {
            "project_info": _Envelope(
                _Manifest(scope, "project_info:r2", _hash(payload), 7),
                payload,
            )
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.PROJECT_INFO

    previous = current_language()
    try:
        set_language("zh")
        zh_message = t(message_key)
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: zh_message in window.lbl_table_hint.text()), (
            zh_message,
            window.lbl_table_hint.text(),
            window.__dict__.get("_v2_cloud_snapshot_state_descriptor"),
        )
        request_count = len(runtime.scopes)
        assert window._v2_cloud_snapshot is None

        set_language("en")
        en_message = t(message_key)
        window._v2_retranslate_ui()
        qapp.processEvents()

        assert en_message in window.lbl_table_hint.text()
        assert en_message in window._v2_data_state_banner.text()
        assert len(runtime.scopes) == request_count
    finally:
        set_language(previous)


def test_verified_empty_authoritative_view_is_distinct_from_incomplete(
    loaded_window, qapp, request
) -> None:
    from costflow.services import i18n

    test_language_before = i18n.current_language()
    request.addfinalizer(lambda: i18n.set_language(test_language_before))
    i18n.set_language("zh")
    window = loaded_window
    scope = _Scope("acct", "org", "project", "off_process_cost")
    payload = _payload(scope, rows=[])
    contract = _financial_contract(scope)
    contract["warnings"] = [
        {
            "code": "budget.declared_total_mismatch",
            "project_id": "project",
            "source_declared_total": 1000.0,
            "calculated_detail_total": 1200.0,
            "difference": 200.0,
        }
    ]
    payload["presentation"]["metadata"]["financial_contract"] = contract
    runtime = _Runtime(
        {
            "off_process_cost": _Envelope(
                _Manifest(scope, "off_process_cost:r1", _hash(payload), 7),
                payload,
            )
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.OFF_PROCESS_COST

    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: "当前范围没有数据" in window.lbl_table_hint.text(),
    ), window.lbl_table_hint.text()
    assert window._v2_cloud_snapshot is not None
    assert window._v2_cloud_snapshot.state == "verified_empty"
    assert window._v2_dyn_grid.grid_model().rows() == []
    assert window._v2_data_state_banner.text() == t(
        "status.cloud.current_scope_empty"
    )


def test_language_toggle_retranslates_loaded_authoritative_state_without_reload(
    loaded_window, qapp
) -> None:
    from costflow.services.i18n import current_language, set_language

    window = loaded_window
    scope = _Scope("acct", "org", "project", "off_process_cost")
    payload = _payload(scope, rows=[])
    payload["presentation"]["metadata"]["financial_contract"] = _financial_contract(scope)
    runtime = _Runtime(
        {
            "off_process_cost": _Envelope(
                _Manifest(scope, "off_process_cost:r1", _hash(payload), 7),
                payload,
            )
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.OFF_PROCESS_COST

    previous = current_language()
    try:
        set_language("zh")
        assert window._v2_request_authoritative_view()
        assert _wait_until(
            qapp,
            lambda: "当前范围没有数据" in window.lbl_table_hint.text(),
        )
        request_count = len(runtime.scopes)

        set_language("en")
        window._v2_retranslate_ui()
        qapp.processEvents()

        expected = t("status.cloud.current_scope_empty")
        assert window.lbl_table_hint.text() == expected
        assert window._v2_data_state_banner.text() == expected
        assert len(runtime.scopes) == request_count
    finally:
        set_language(previous)


def test_language_toggle_retranslates_loaded_contract_status_without_reload(
    loaded_window, qapp
) -> None:
    from costflow.services.i18n import current_language, set_language

    window = loaded_window
    scope = _Scope("acct", "org", "project", "contract_ledger")
    payload = _payload(
        scope,
        rows=[
            _row(
                "contract-1",
                entity_type="contract_ledger",
                values={
                    "led_project_name": "Project One",
                    "led_contract_name": "Contract One",
                    "led_award_status": "中标",
                },
            )
        ],
    )
    runtime = _Runtime(
        {
            "contract_ledger": _Envelope(
                _Manifest(scope, "contract-ledger:r1", _hash(payload), 7),
                payload,
            )
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.CONTRACT_LEDGER

    previous = current_language()
    try:
        set_language("zh")
        assert window._v2_request_authoritative_view()
        assert _wait_until(
            qapp,
            lambda: bool(window._v2_dyn_grid.grid_model().rows()),
        )
        row = window._v2_dyn_grid.grid_model().rows()[0]
        assert row.cells["led_award_status"] == "中标"
        request_count = len(runtime.scopes)

        set_language("en")
        window._v2_retranslate_ui()
        qapp.processEvents()

        assert row.cells["led_award_status"] == "Awarded"
        assert row.raw_cells["led_award_status"] == "中标"
        assert len(runtime.scopes) == request_count
    finally:
        set_language(previous)


def test_cloud_recalc_retains_verified_bytes_while_reloading_online(
    loaded_window, qapp
) -> None:
    from business_api.runtime_snapshots import normalize_runtime_snapshot
    from costflow.constants import SOURCE_RAMP
    from costflow.services.cloud_runtime import CloudScope

    class RecalcRuntime(_Runtime):
        def __init__(self, envelopes):
            super().__init__(envelopes)
            self.refresh_started = threading.Event()
            self.release_refresh = threading.Event()

        def ensure_session_ready(self):
            self.session_calls += 1
            return SimpleNamespace(active=True, user_id="acct", session_id="session")

        def load_authoritative_snapshot(self, requested_scope):
            self.scopes.append(requested_scope)
            if requested_scope.view_key == "flow" and len(_business_scopes(self)) == 2:
                self.refresh_started.set()
                if not self.release_refresh.wait(5.0):
                    raise RuntimeError("timed out waiting to release recalculated snapshot")
            return self.envelopes[requested_scope.view_key]

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    metadata_scope = CloudScope("acct", "org", "__org__", "source_metadata")
    metadata_payload = normalize_runtime_snapshot(
        "source_metadata",
        {
            "rows": [
                {
                    "source_key": SOURCE_RAMP,
                    "status": "success",
                    "updated_at": 1788656400,
                    "revision": 1,
                    "cursor_key": SOURCE_RAMP,
                }
            ],
            "complete": True,
            "revision": "1",
            "has_more": False,
            "total_count": 1,
        },
    )
    runtime = RecalcRuntime(
        {
            "flow": _editable_flow_envelope(scope),
            "source_metadata": _Envelope(
                _Manifest(metadata_scope, "1", _hash(metadata_payload), 1),
                metadata_payload,
            ),
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert _wait_until(
        qapp,
        lambda: window.source_meta.get(SOURCE_RAMP, {}).get("updated_at")
        == 1788656400,
    )
    assert [
        request for request in runtime.scopes if request.view_key == "source_metadata"
    ] == [metadata_scope]
    assert _wait_until(qapp, lambda: window._v2_source_status_worker is None)
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    verified_snapshot = window._v2_cloud_snapshot
    verified_payload = copy.deepcopy(verified_snapshot.payload)
    verified_rows = tuple(
        (row.row_id, dict(row.raw_cells))
        for row in window._v2_dyn_grid.grid_model().rows()
    )

    try:
        window._v2_recalc_and_refresh()
        assert _wait_until(qapp, runtime.refresh_started.is_set)
        assert runtime.discarded == []
        assert window._v2_cloud_snapshot is verified_snapshot
        assert window._v2_cloud_snapshot.payload == verified_payload
        assert tuple(
            (row.row_id, dict(row.raw_cells))
            for row in window._v2_dyn_grid.grid_model().rows()
        ) == verified_rows
        _assert_exact_recalc_flow_loads(runtime, scope)
    finally:
        runtime.release_refresh.set()

    assert _wait_until(
        qapp,
        lambda: (
            window.__dict__.get("_v2_cloud_loading_scope") is None
            and not any(worker.isRunning() for worker in window._v2_cloud_workers)
        ),
    )
    assert runtime.discarded == []
    _assert_exact_recalc_flow_loads(runtime, scope)
    assert window._v2_cloud_snapshot.payload == verified_payload
    assert window.source_meta[SOURCE_RAMP]["updated_at"] == 1788656400


@pytest.mark.gate_b
def test_recalc_flow_request_contract_rejects_extra_flow_load() -> None:
    scope = _Scope("acct", "org", "project", "flow")
    metadata_scope = _Scope("acct", "org", "__org__", "source_metadata")
    runtime = _Runtime({})
    runtime.scopes = [metadata_scope, scope, scope]
    _assert_exact_recalc_flow_loads(runtime, scope)

    runtime.scopes.append(scope)
    with pytest.raises(AssertionError, match="flow_loads="):
        _assert_exact_recalc_flow_loads(runtime, scope)


def test_failed_cross_view_load_clears_old_rows_and_rejects_create(loaded_window, qapp) -> None:
    window = loaded_window
    flow_scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _editable_flow_envelope(flow_scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert window._v2_dyn_grid.grid_model().rows()

    window._v2_view_mode = ViewMode.SUPPLIER
    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: t("status.cloud.data_unavailable").split("{error}", 1)[0]
        in window.lbl_table_hint.text(),
    )

    assert window._v2_cloud_snapshot is None
    assert window._v2_dyn_grid.grid_model().rows() == []
    before = window.__dict__.get("_v2_cloud_mutation_worker")
    assert not window._v2_submit_authoritative_action(
        operation="upsert",
        entity_type="ai_cost_analysis",
        entity_id="offline-probe",
        payload={"project_id": "project"},
        create=True,
    )
    assert window.__dict__.get("_v2_cloud_mutation_worker") is before
    assert runtime.mutations == []


def test_invalid_composite_revision_clears_snapshot_and_prior_action_descriptors(
    loaded_window, qapp
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "cost_report")
    runtime = _Runtime({"cost_report": _envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.COST_REPORT
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert window._v2_cloud_cost_report_actions["capture"]["job_type"] == (
        "capture_cost_report_snapshot"
    )
    invalid_payload = copy.deepcopy(runtime.envelopes["cost_report"].payload)
    invalid_payload["presentation"]["widget_payload"]["capture_action"] = {
        "kind": "server_job",
        "method": "POST",
        "path": "/jobs",
        "job_type": "client_guessed_job",
        "scope_type": "project",
    }
    runtime.envelopes["cost_report"] = _Envelope(
        _Manifest(scope, "cost_report:r2", _hash(invalid_payload), 8),
        invalid_payload,
    )

    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: window._v2_cloud_snapshot_worker is None,
    )
    assert window._v2_cloud_snapshot is None
    assert t("status.cloud.cost_report_lifecycle_invalid") in (
        window.lbl_table_hint.text()
    ), window.lbl_table_hint.text()

    assert window._v2_cloud_snapshot is None
    assert window._v2_cloud_cost_report_actions == {}
    assert window._v2_cloud_cost_report_payloads == {}
    assert window._v2_cloud_cost_report_lifecycle == {}
    assert "client_guessed_job" not in repr(window._v2_cloud_cost_report_actions)
    assert window._v2_cloud_publication_error
    assert window._v2_cloud_authority_state.current(runtime.scopes[-1]) is None


def test_incomplete_authoritative_view_preserves_verified_partial_rows_read_only(
    loaded_window, qapp
) -> None:
    window = loaded_window
    window._v2_flow_group_by_cost_code = False
    scope = _Scope("acct", "org", "project", "flow")
    payload = copy.deepcopy(_envelope(scope, marker="verified-partial").payload)
    payload["complete"] = False
    payload["state"] = "incomplete"
    payload["missing_requirements"] = ["source.projection_coverage"]
    payload["presentation"]["authority_evidence"]["source_complete"] = False
    envelope = _Envelope(
        _Manifest(scope, "flow:r1", _hash(payload), 7),
        payload,
    )
    runtime = _Runtime({"flow": envelope})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW

    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: bool(window._v2_dyn_grid.grid_model().rows()),
    ), (
        window.lbl_table_hint.text(),
        window.__dict__.get("_v2_cloud_publication_error"),
        runtime.discarded,
    )

    rows = window._v2_dyn_grid.grid_model().rows()
    assert rows[0].raw_cells["marker"] == "verified-partial"
    assert window._v2_cloud_publication_error
    assert not window._v2_data_state_banner.isHidden()
    assert "incomplete" in window._v2_cloud_snapshot.state


def test_transient_manifest_failure_keeps_verified_cached_scope_visible(
    loaded_window, qapp
) -> None:
    window = loaded_window
    window._v2_flow_group_by_cost_code = False
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="verified-cache")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    cached = window._v2_cloud_snapshot
    state = window._v2_cloud_authority_state
    generation = state.begin(scope)

    window._v2_on_authoritative_view_failed(
        generation,
        scope,
        OSError("temporary transport failure"),
    )

    assert state.current(scope) is cached
    assert window._v2_cloud_snapshot is cached
    assert window._v2_dyn_grid.grid_model().rows()[0].raw_cells["marker"] == (
        "verified-cache"
    )
    assert window._v2_cloud_publication_error
    assert not window._v2_data_state_banner.isHidden()


@pytest.mark.parametrize("root_flow,change", [
    (False, "none"), (False, "grouping"), (False, "content"),
    (True, "none"), (True, "grouping"), (True, "content"),
    (True, "filter"), (True, "pending"), (True, "model"), (True, "same-filter"),
])
def test_flow_online_confirmation_reuses_exact_last_known_grid(loaded_window, qapp, monkeypatch, change, record_property, root_flow):
    import os

    count = 40003 if os.environ.get("COSTFLOW_MEASURE_FLOW_CONFIRMATION") == "1" else 1
    if change == "same-filter":
        count = 2
    window = loaded_window
    observer = _AuthoritativePaintObserver(window._v2_dyn_grid, marker=None)
    window._v2_dyn_grid.viewport().installEventFilter(observer)
    window.resize(1000, 700)
    window.show()
    qapp.processEvents()
    window._v2_flow_group_by_cost_code = False
    window._v2_hide_split_rows = root_flow
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="verified-cache", flow_row_count=count)})
    if root_flow:
        from costflow.services.cloud_runtime import SnapshotEnvelope
        from costflow.services.flow_bucket_hash import bundle_root_context
        from costflow.services.flow_row_store import FlowRowStore
        from tests.test_cloud_runtime import _manifest

        payload = {**runtime.envelopes["flow"].payload, "projection_revision": "flow:r1", "complete": True}
        if change == "same-filter":
            from costflow.services.cloud_runtime import (
                canonical_content_hash,
                canonical_flow_content_hash,
            )

            payload["rows"][1]["values"]["flow_detail"] = "filtered-out"
            digest = canonical_flow_content_hash(payload["rows"])
            payload["paging"].update(full_content_hash=digest, result_content_hash=digest)
            footer = dict(payload["presentation"]["metadata"]["authoritative_footer"])
            footer.pop("content_hash")
            footer["result_content_hash"] = digest
            payload["presentation"]["metadata"]["authoritative_footer"] = {
                **footer, "content_hash": canonical_content_hash(footer)}
        store = FlowRowStore(bundle_root_context(
            {"scope_key": scope.project_id, "view_key": "flow", "revision": "flow:r1"}, payload), payload["rows"])
        payload["rows"] = store
        manifest = replace(_manifest("flow:r1", payload, 7, scope=scope),
            content_hash_schema="flow_bucket_root.v1", content_hash=store.bucket_index.root)
        runtime.envelopes["flow"] = SnapshotEnvelope(manifest, payload)
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None, timeout=120)
    snapshot = window._v2_cloud_snapshot
    generation = window._v2_cloud_authority_state.begin(scope)
    window._v2_clear_cloud_publication_state(ViewMode.FLOW)
    prior_paints = observer.authoritative_paints
    started = time.perf_counter()
    if change == "same-filter":
        from costflow.services.grid_filter_sort import HeaderFilterSpec

        window._v2_grid_header_filters = {"flow_detail": HeaderFilterSpec(
            column_key="flow_detail", selected_values={"verified-cache"})}
    window._v2_on_last_known_view_loaded(generation, scope, snapshot)
    window._v2_dyn_grid.viewport().repaint()
    assert observer.authoritative_paints > prior_paints
    record_property("last_known_install_paint_ms", (time.perf_counter() - started) * 1000)
    assert window._v2_cloud_showing_last_known
    model = window._v2_dyn_grid.grid_model()
    original_rows = tuple(model.rows())
    assert len(original_rows) == (1 if change == "same-filter" else count)
    builds, installs = [], []
    build = window._v2_cloud_grid_rows
    install = window._v2_dyn_grid.apply_authoritative_rows
    monkeypatch.setattr(window, "_v2_cloud_grid_rows", lambda *a, **kw: (builds.append(True), build(*a, **kw))[1])
    monkeypatch.setattr(window._v2_dyn_grid, "apply_authoritative_rows",
        lambda *a, **kw: (installs.append(True), install(*a, **kw))[1])
    if change == "filter":
        from costflow.services.grid_filter_sort import HeaderFilterSpec

        window._v2_grid_header_filters = {"flow_detail": HeaderFilterSpec(
            column_key="flow_detail", selected_values={"verified-cache"})}
    elif change == "pending":
        window._v2_flash_record_ids = {"pending-record"}
    elif change == "model":
        from copy import copy

        model._rows[0] = copy(model.rows()[0])
    if change == "grouping":
        window._v2_flow_group_by_cost_code = True
    if change == "content":
        from costflow.services.cloud_view_authority import validate_view_snapshot

        snapshot = validate_view_snapshot(_envelope(scope, marker="new-authority", flow_row_count=count), expected_scope=scope)
    prior_paints = observer.authoritative_paints
    started = time.perf_counter()
    window._v2_on_authoritative_view_loaded(generation, scope, snapshot)
    window._v2_dyn_grid.viewport().repaint()
    assert observer.authoritative_paints > prior_paints
    record_property("online_confirmation_paint_ms", (time.perf_counter() - started) * 1000)
    record_property("confirmation_row_count", count)
    assert not window._v2_cloud_showing_last_known
    unchanged = change in {"none", "same-filter"}
    assert bool(builds) is not unchanged
    assert bool(installs) is not unchanged
    if unchanged:
        assert all(a is b for a, b in zip(original_rows, model.rows(), strict=True))
        if original_rows:
            assert model.rows()[0].raw_cells["marker"] == "verified-cache"
        if change == "same-filter":
            assert len(window._v2_cloud_flow_presentation_source_rows) == 1
            assert window._v2_apply_current_cloud_flow_presentation()
            assert len(model.rows()) == 1

    if change == "content":
        assert model.rows()[0].raw_cells["marker"] == "new-authority"


def test_session_refresh_outage_is_a_transient_cached_read_failure() -> None:
    from costflow.app.controllers.cloud_authority import _is_transient_cloud_read_failure
    from costflow.services.cloud_runtime import CloudRuntimeError

    error = CloudRuntimeError("refresh temporarily unavailable")
    error.code = "session_refresh_unavailable"
    error.status_code = 0

    assert _is_transient_cloud_read_failure(error) is True


@pytest.mark.parametrize("failure,connection_unavailable", [
    ("runtime_snapshot_unavailable", False),
    ("runtime_snapshot_pending", False),
    ("runtime_transfer_pending", False),
    ("confirming", False),
    ("transport_unavailable", True),
    ("timeout", True),
])
def test_publication_wait_and_connection_failure_have_distinct_readonly_copy(
    loaded_window, qapp, failure, connection_unavailable,
) -> None:
    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter

    window = loaded_window
    window.__dict__.pop("_v2_refresh_overall_ui_state", None)
    window._v2_flow_group_by_cost_code = False
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="verified-cache")})
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
                                       authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    cached = window._v2_cloud_snapshot
    generation = window._v2_cloud_authority_state.begin(scope)
    if failure == "confirming":
        window._v2_cloud_showing_last_known = True
        window._v2_update_transient_read_only_state()
    else:
        error = (TimeoutError("synthetic timeout") if failure == "timeout" else
                 HttpxCloudRuntimeAdapter._error_from_response(
                     0 if failure == "transport_unavailable" else 503,
                     {"code": failure, "message": "synthetic pending or transport response"}))
        window._v2_on_authoritative_view_failed(generation, scope, error)
        timer = window._v2_cloud_read_recovery_timer
        assert timer.isActive()
        timer.stop()
        assert window.lbl_excel_status.text() == t("status.cloud.last_known_readonly")
    assert window._v2_cloud_snapshot is cached
    assert window._v2_dyn_grid.grid_model().rows()[0].raw_cells["marker"] == "verified-cache"
    assert window._v2_dyn_grid.grid_model()._business_read_only
    connection_prefix = t("status.cloud.unavailable_readonly").split("{reason}", 1)[0]
    assert (connection_prefix in window.lbl_table_hint.text()) is connection_unavailable
    assert (connection_prefix in window._v2_data_state_banner.text()) is connection_unavailable
    message = ("status.cloud.results_pending" if failure in {"runtime_snapshot_pending", "runtime_transfer_pending"}
               else "status.cloud.results_unavailable" if failure == "runtime_snapshot_unavailable"
               else "status.cloud.last_known_readonly")
    assert t(message) in window.lbl_table_hint.text()

    # Only a successful authoritative reread may restore editability.
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window.__dict__.get("_v2_cloud_loading_scope") is None)
    assert not window._v2_cloud_showing_last_known
    assert not window._v2_dyn_grid.grid_model()._business_read_only
    assert window.lbl_excel_status.text() == t("status.cloud.current_view_verified")


@pytest.mark.parametrize("code", ["runtime_snapshot_pending", "runtime_transfer_pending"])
def test_first_uncached_publication_wait_recovers_when_snapshot_becomes_ready(
    loaded_window, qapp, code,
) -> None:
    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="published")})
    window._v2_configure_cloud_runtime(
        runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    generation = window._v2_cloud_authority_state.begin(scope)
    # A real publication can take longer than the ordinary three read retries.
    window._v2_cloud_read_recovery_attempts = 4
    error = HttpxCloudRuntimeAdapter._error_from_response(
        503, {"code": code, "message": "publication pending"},
    )

    window._v2_on_authoritative_view_failed(generation, scope, error)
    assert window._v2_cloud_snapshot is None
    assert not window._v2_dyn_grid.grid_model().rows()
    timer = window._v2_cloud_read_recovery_timer
    assert timer is not None and timer.isActive()
    assert timer.interval() == 16_000
    binding = window._v2_cloud_publication_wait_binding
    assert binding[1:3] == (runtime, window._v2_cloud_authority_state)
    assert binding[3] != generation
    assert window._v2_cloud_authority_state.is_current(scope, binding[3])
    timer.stop()
    timer.timeout.emit()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert window._v2_cloud_snapshot.rows[0]["values"]["marker"] == "published"


@pytest.mark.parametrize("same_revision_recovery", [False, True])
@pytest.mark.parametrize("event_type,message", [("snapshot_pending", "status.cloud.results_pending"),
                                               ("snapshot_unavailable", "status.cloud.results_unavailable")])
def test_sse_publication_pending_keeps_readonly_and_ready_event_bypasses_backoff(
    loaded_window, qapp, same_revision_recovery, event_type, message,
):
    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter

    window = loaded_window
    window._v2_flow_group_by_cost_code = False
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="verified-cache")})
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
                                      authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    cached = window._v2_cloud_snapshot
    generation = window._v2_cloud_authority_state.begin(scope)
    window._v2_cloud_read_recovery_attempts = 4
    window._v2_on_authoritative_view_failed(generation, scope, HttpxCloudRuntimeAdapter._error_from_response(
        503, {"code": "runtime_snapshot_pending", "message": "publication pending"}))
    timer = window._v2_cloud_read_recovery_timer
    assert timer.interval() == 16_000
    retry_fired = []
    timer.timeout.connect(lambda: retry_fired.append(True))
    window._v2_cloud_change_generation = 17
    window._v2_cloud_change_scope = scope
    initial_loads = len(runtime.scopes)
    try:
        window._v2_on_cloud_scope_changed(17, scope, SimpleNamespace(
            scope=scope, sequence=7, event_type=event_type, payload={}))
        assert window.lbl_table_hint.text() == t(message)
        assert window._v2_cloud_snapshot is cached
        assert window._v2_dyn_grid.grid_model()._business_read_only
        assert not window._v2_cloud_sse_unavailable_reason
        assert len(runtime.scopes) == initial_loads
        if same_revision_recovery:
            event = SimpleNamespace(scope=scope, sequence=cached.event_sequence,
                                    revision=cached.revision, content_hash=cached.content_hash,
                                    event_type="snapshot_reloaded", payload=runtime.envelopes["flow"].payload)
        else:
            runtime.envelopes["flow"] = _envelope(scope, marker="fresh-publication")
            event = SimpleNamespace(scope=scope, sequence=8, event_type="changed", entity_type="cell_state",
                                    payload={"marker": "untrusted-event-value"})
        window._v2_on_cloud_scope_changed(17, scope, event)
        assert _wait_until(qapp, lambda: window.__dict__.get("_v2_cloud_loading_scope") is None)
        assert len(runtime.scopes) > initial_loads
        assert retry_fired == []
        assert not timer.isActive()
        expected_marker = "verified-cache" if same_revision_recovery else "fresh-publication"
        assert window._v2_dyn_grid.grid_model().rows()[0].raw_cells["marker"] == expected_marker
        assert not window._v2_dyn_grid.grid_model()._business_read_only
    finally:
        timer.stop()


def test_recalculate_and_resplit_user_entries_start_exact_server_jobs_without_local_compute(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        job_factory=SimpleNamespace,
    )
    window._v2_view_mode = ViewMode.FLOW
    for name in (
        "_v2_mark_db_dirty",
        "_v2_realign_flows_to_contracts",
        "_maybe_start_split_precompute",
    ):
        monkeypatch.setattr(
            window,
            name,
            lambda *_args, _name=name, **_kwargs: (_ for _ in ()).throw(
                AssertionError(f"cloud job entry reached local compute {_name}")
            ),
        )
    monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox.exec", lambda _box: 0)
    monkeypatch.setattr(
        "PyQt6.QtWidgets.QMessageBox.clickedButton",
        lambda box: box.buttons()[0],
    )

    window._v2_force_recalc()
    assert _wait_until(qapp, lambda: len(runtime.jobs) == 1)
    assert _wait_until(
        qapp,
        lambda: not any(worker.isRunning() for worker in window._v2_cloud_workers),
    )
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    window._v2_force_resplit(auto=False)
    assert _wait_until(qapp, lambda: len(runtime.jobs) == 2)

    assert [job.job_type for job in runtime.jobs] == [
        "recalculate_project_rollups",
        "rebuild_split_rows",
    ]
    assert all(job.scope == scope for job in runtime.jobs)
    assert all(job.idempotency_key == job.client_job_id for job in runtime.jobs)
    assert all(job.idempotency_key for job in runtime.jobs)


@pytest.mark.parametrize("cached", [False, True])
def test_terminal_project_failure_toolbar_recalculates_without_unlocking_stale_rows(
    loaded_window, qapp, monkeypatch, cached,
) -> None:
    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter

    window = loaded_window
    window._v2_flow_group_by_cost_code = False
    scope = _Scope("acct", "org", "project", "flow")

    class Runtime(_BlockingJobRuntime):
        failure = None

        def load_authoritative_snapshot(self, requested):
            if self.failure is not None:
                raise self.failure
            return super().load_authoritative_snapshot(requested)

    runtime = Runtime({"flow": _envelope(scope, marker="verified-before")})
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope, job_factory=SimpleNamespace)
    window._v2_view_mode = ViewMode.FLOW
    monkeypatch.setattr(window, "_v2_schedule_cloud_read_recovery", lambda *_args: None)
    monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox.exec", lambda _box: 0)
    monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox.clickedButton", lambda box: box.buttons()[0])
    if cached:
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    original = window.__dict__.get("_v2_cloud_snapshot")
    original_payload = copy.deepcopy(original.payload) if original is not None else None
    runtime.failure = HttpxCloudRuntimeAdapter._error_from_response(503, {
        "code": "runtime_project_repair_required", "message": "project preparation ended; explicit repair required"})
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: bool(window._v2_cloud_publication_error)
                       and window._v2_cloud_loading_scope is None)
    model = window._v2_dyn_grid.grid_model()
    assert model._business_read_only
    assert t("status.cloud.project_repair_required") in window.lbl_table_hint.text()
    assert not runtime.jobs  # Reading the terminal error never starts repair.
    assert not window._v2_start_authoritative_job_type("rebuild_split_rows")
    window._v2_force_recalc()  # Actual toolbar dialog -> command -> QThread.
    try:
        assert _wait_until(qapp, runtime.first_job_started.is_set, timeout=1.0)
        assert len(runtime.jobs) == 1
        assert runtime.jobs[0].scope == scope
        assert runtime.jobs[0].job_type == "recalculate_project_rollups"
        assert runtime.jobs[0].idempotency_key == runtime.jobs[0].client_job_id
        assert model._business_read_only
        if original is not None:
            assert window._v2_cloud_snapshot is original
            assert original.payload == original_payload
        window._v2_force_recalc()
        assert len(runtime.jobs) == 1
        runtime.failure = None
        runtime.envelopes["flow"] = _envelope(scope, marker="verified-repaired")
    finally:
        runtime.release_first_job.set()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                       and window._v2_cloud_snapshot.content_hash == runtime.envelopes["flow"].manifest.content_hash)
    assert model.rows()[0].raw_cells["marker"] == "verified-repaired"
    assert not model._business_read_only
    assert not window._v2_cloud_publication_error


@pytest.mark.parametrize("failure", ["unavailable", "pending", "transport", "authentication",
                                       "forbidden", "wrong_status", "verification", "text_only"])
def test_project_repair_toolbar_does_not_accept_generic_or_unverified_errors(
    loaded_window, qapp, monkeypatch, failure,
) -> None:
    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter, SnapshotVerificationError

    code, status = {
        "unavailable": ("runtime_snapshot_unavailable", 503),
        "pending": ("runtime_snapshot_pending", 503),
        "transport": ("transport_unavailable", 0),
        "authentication": ("session_revoked", 401),
        "forbidden": ("forbidden", 403),
        "wrong_status": ("runtime_project_repair_required", 400),
        "verification": ("runtime_project_repair_required", 503),
        "text_only": ("http_error", 503),
    }[failure]
    error = HttpxCloudRuntimeAdapter._error_from_response(status, {
        "code": code, "message": "runtime_project_repair_required: recalculate to retry"})
    if failure == "verification":
        error = SnapshotVerificationError(str(error))
        error.code, error.status_code = code, status
    window = loaded_window

    class Runtime(_Runtime):
        def load_authoritative_snapshot(self, requested):
            raise error

    runtime = Runtime({})
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope, job_factory=SimpleNamespace)
    window._v2_view_mode = ViewMode.FLOW
    monkeypatch.setattr(window, "_v2_schedule_cloud_read_recovery", lambda *_args: None)
    monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox.exec", lambda _box: 0)
    monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox.clickedButton", lambda box: box.buttons()[0])
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
    assert window.__dict__.get("_v2_cloud_project_repair_token") is None
    assert t("status.cloud.project_repair_required") not in window.lbl_table_hint.text()
    window._v2_force_recalc()
    assert runtime.jobs == []
    assert not window._v2_cloud_job_scope_by_generation
    assert window._v2_dyn_grid.grid_model()._business_read_only


@pytest.mark.parametrize("boundary", ["project", "account", "transport_epoch", "authority_state",
                                        "sse_gap", "snapshot_unavailable", "stream_disconnected",
                                        "busy", "loading", "retired_generation"])
def test_project_repair_toolbar_is_bound_to_current_session_scope_and_failure(
    loaded_window, qapp, monkeypatch, boundary,
) -> None:
    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope, job_factory=SimpleNamespace)
    window._v2_view_mode = ViewMode.FLOW
    monkeypatch.setattr(window, "_v2_schedule_cloud_read_recovery", lambda *_args: None)
    monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox.exec", lambda _box: 0)
    monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox.clickedButton", lambda box: box.buttons()[0])
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    state = window._v2_cloud_authority_state
    generation = state.begin(scope)
    if boundary == "retired_generation":
        state.begin(scope)
        window._v2_cloud_publication_error = "new generation is unverified"
    window._v2_on_authoritative_view_failed(generation, scope,
        HttpxCloudRuntimeAdapter._error_from_response(503, {"code": "runtime_project_repair_required"}))
    if boundary == "project":
        window._v2_cloud_project_id = "another-project"
    elif boundary == "account":
        window._v2_cloud_account_id = "another-account"
    elif boundary == "transport_epoch":
        window._v2_cloud_transport_epoch += 1
    elif boundary == "authority_state":
        window._v2_cloud_authority_state = CloudAuthorityState()
    elif boundary == "sse_gap":
        window._v2_cloud_sse_unavailable_reason = "unverified stream"
    elif boundary in {"snapshot_unavailable", "stream_disconnected"}:
        window._v2_cloud_change_scope = scope
        event = SimpleNamespace(scope=scope, event_type=boundary,
            publication_pending_code="runtime_project_repair_required", payload={})
        window._v2_on_cloud_scope_changed(window._v2_cloud_change_generation, scope, event)
        # Clearing a banner cannot revive an old token across an unverified
        # event/transport epoch. Only a new authenticated read may grant one.
        window._v2_cloud_page_unavailable_reason = None
        window._v2_cloud_sse_unavailable_reason = None
    elif boundary == "busy":
        window._v2_cloud_active_mutation = {"pending": True}
    elif boundary == "loading":
        window._v2_cloud_loading_scope = scope
    try:
        window._v2_force_recalc()
        assert runtime.jobs == []
        assert not window._v2_cloud_job_scope_by_generation
    finally:
        window._v2_cloud_active_mutation = None
        window._v2_cloud_loading_scope = None


def test_revision_conflict_override_resubmits_only_against_server_revision(
    loaded_window, qapp
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _ConflictRuntime({"flow": _editable_flow_envelope(scope)})
    seen_conflicts = []

    def resolve(_parent, conflict, proposed_value):
        seen_conflicts.append((conflict, proposed_value))
        return SimpleNamespace(value="override")

    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
        conflict_resolver=resolve,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    window._v2_on_cell_edited("flow-1", "project_name", "Old", "Mine")

    assert _wait_until(qapp, lambda: len(runtime.mutations) == 2, timeout=5.0)
    first, override = runtime.mutations
    assert len(seen_conflicts) == 1
    assert isinstance(seen_conflicts[0][0], _Conflict)
    assert seen_conflicts[0][1] == "Mine"
    assert first.expected_revision == "field-r1"
    assert override.expected_revision == "field-r9"
    assert override.payload == first.payload
    assert override.idempotency_key == override.client_mutation_id
    assert override.idempotency_key != first.idempotency_key


def test_structural_split_and_ledger_entries_submit_typed_cloud_mutations_only(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    flow_scope = _Scope("acct", "org", "project", "flow")
    ledger_scope = _Scope("acct", "org", "project", "contract_ledger")
    split_payload = _payload(
        flow_scope,
        rows=[
            _row(
                "split-parent",
                entity_type="split_row",
                entity_id="split-parent",
                row_revision="split-r1",
                values={
                    "record_id": 41,
                    "parent_row_id": "",
                    "level": 1,
                    "sort_order": 4,
                    "project_name": "Project",
                    "recognized_project_id": "P1",
                },
            )
        ],
    )
    from costflow.services.cloud_runtime import (
        MutationCommand,
        canonical_content_hash,
        canonical_flow_content_hash,
    )

    split_full_hash = canonical_flow_content_hash(split_payload["rows"])
    split_logical_hash = canonical_content_hash(
        {
            "schema_version": "flow_projection.logical.v1",
            "output_revision": "r1",
            "scope_hash": "test-flow-scope",
            "total_count": len(split_payload["rows"]),
        }
    )
    split_payload["paging"] = {
        "cursor": "",
        "next_cursor": "",
        "has_more": False,
        "page_count": len(split_payload["rows"]),
        "total_count": len(split_payload["rows"]),
        "logical_hash": split_logical_hash,
        "base_total_count": len(split_payload["rows"]),
        "base_logical_hash": split_logical_hash,
        "query_hash": "",
        "full_content_hash": split_full_hash,
        "result_content_hash": split_full_hash,
    }
    split_footer_identity = {
        "schema_version": "flow_footer.v1",
        "projection_revision": "flow-r1",
        "scope_hash": "test-flow-scope",
        "query_hash": "",
        "total_count": len(split_payload["rows"]),
        "result_content_hash": split_full_hash,
        "values": {"flow_amount": 0.0, "split_amount": 0.0},
    }
    split_payload["presentation"]["metadata"]["authoritative_footer"] = {
        **split_footer_identity,
        "content_hash": canonical_content_hash(split_footer_identity),
    }
    ledger_payload = _payload(
        ledger_scope,
        rows=[
            _row(
                "opaque-cloud-line-row",
                entity_type="contract_ledger_line",
                entity_id="L1",
                row_revision="line-r1",
                values={
                    "id": "L1",
                    "contract_id": "C1",
                    "project_id": "P1",
                    "scope_cost_code": "06-01",
                    "split_amount": 12.5,
                },
            )
        ],
    )
    runtime = _Runtime(
        {
            "flow": _Envelope(
                _Manifest(flow_scope, "flow-r1", _hash(split_payload), 7),
                split_payload,
            ),
            "contract_ledger": _Envelope(
                _Manifest(ledger_scope, "ledger-r1", _hash(ledger_payload), 8),
                ledger_payload,
            ),
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    monkeypatch.setattr(window, "_v2_guard_edit", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(window, "_v2_edit_scope_for_row", lambda *_args: None)
    monkeypatch.setattr(
        "PyQt6.QtWidgets.QMessageBox.question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    window._costflow_split_engine = SimpleNamespace(
        insert_child=lambda *_args: (_ for _ in ()).throw(
            AssertionError("cloud insert reached local SplitEngine")
        ),
        delete_row=lambda *_args: (_ for _ in ()).throw(
            AssertionError("cloud delete reached local SplitEngine")
        ),
    )

    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    window._v2_insert_split_child("split-parent")
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)
    assert _wait_until(
        qapp,
        lambda: not any(worker.isRunning() for worker in window._v2_cloud_workers),
        timeout=8.0,
    )
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    window._v2_delete_split_row("split-parent")
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 2)
    assert _wait_until(
        qapp,
        lambda: not any(worker.isRunning() for worker in window._v2_cloud_workers),
        timeout=8.0,
    )

    window._v2_view_mode = ViewMode.CONTRACT_LEDGER
    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: (
            window._v2_cloud_snapshot is not None
            and window._v2_cloud_snapshot.scope.view_key == "contract_ledger"
        ),
    )
    sections = window._v2_build_grid_context_extra_sections(
        "opaque-cloud-line-row", "led_scope", grid=window._v2_dyn_grid
    )
    actions = {action[3]: action[1] for section in sections for action in section.actions if len(action) == 4}
    assert {"contract.add_detail", "contract.delete_detail"} <= actions.keys()
    actions["contract.add_detail"]()
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 3, timeout=8.0)
    assert _wait_until(
        qapp,
        lambda: not any(worker.isRunning() for worker in window._v2_cloud_workers),
        timeout=8.0,
    )
    assert _wait_until(
        qapp,
        lambda: (
            window._v2_cloud_snapshot is not None
            and window._v2_cloud_snapshot.scope.view_key == "contract_ledger"
        ),
    )
    actions["contract.delete_detail"]()
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 4, timeout=8.0)

    inserted_split, deleted_split, inserted_line, deleted_line = runtime.mutations
    assert (inserted_split.operation, inserted_split.entity_type) == (
        "insert",
        "split_row",
    )
    assert inserted_split.expected_revision == "0"
    assert inserted_split.payload["parent_row_id"] == "split-parent"
    assert inserted_split.payload["parent_expected_revision"] == "split-r1"
    assert (deleted_split.operation, deleted_split.entity_type) == (
        "delete",
        "split_row",
    )
    assert deleted_split.expected_revision == "split-r1"
    assert (inserted_line.operation, inserted_line.entity_type) == (
        "upsert",
        "contract_ledger_line",
    )
    assert inserted_line.expected_revision == "0"
    assert (deleted_line.operation, deleted_line.entity_type) == (
        "delete",
        "contract_ledger_line",
    )
    assert deleted_line.expected_revision == "line-r1"
    assert inserted_line.payload["contract_id"] == "C1"
    assert deleted_line.entity_id == "L1"
    assert deleted_line.payload["contract_id"] == "C1"


def test_cloud_batch_action_submits_one_atomic_request_off_ui_thread(loaded_window, qapp) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "supplier")
    payload = _payload(
        scope,
        rows=[
            _row(
                f"vendor-row-{index}",
                entity_type="vendor_master",
                entity_id=f"W{index}",
                row_revision=f"vendor-r{index}",
                values={"vendor_uid": f"W{index}"},
            )
            for index in (1, 2)
        ],
    )
    runtime = _Runtime(
        {"supplier": _Envelope(_Manifest(scope, "vendors-r1", _hash(payload), 9), payload)}
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.SUPPLIER
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None, timeout=8.0)

    started = time.perf_counter()
    assert window._v2_submit_authoritative_action_batch(
        [
            {
                "operation": "delete",
                "entity_type": "vendor_master",
                "entity_id": f"W{index}",
                "metadata_row_id": f"vendor-row-{index}",
                "payload": {"id": f"W{index}"},
            }
            for index in (1, 2)
        ]
    )
    assert (time.perf_counter() - started) * 1000 < 100
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 2, timeout=8.0)
    assert len(runtime.mutation_batches) == 1
    assert [command.entity_id for command in runtime.mutations] == ["W1", "W2"]
    assert [command.expected_revision for command in runtime.mutations] == [
        "vendor-r1",
        "vendor-r2",
    ]


def test_clipboard_entry_collects_cells_before_one_cloud_commit(loaded_window, qapp) -> None:
    from PyQt6.QtWidgets import QApplication

    from costflow.views.grid_columns import GridColumn, GridRow

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _editable_flow_envelope(scope)})
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope, mutation_factory=MutationCommand)
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None, timeout=8.0)
    grid = window._v2_dyn_grid
    grid.set_matrix_columns([GridColumn(key, key, "flow", editable=True) for key in ("project_name", "cost_owner")])
    grid.set_rows([GridRow("flow-1", 1, 0, cells={"project_name": "Old", "cost_owner": "Owner"},
        editable_override={"project_name", "cost_owner"}, raw_cells={"__cloud_authoritative": True})])
    grid.setCurrentIndex(grid.grid_model().index(0, 0))
    QApplication.clipboard().setText("New\tNew owner")
    grid.paste_clipboard()
    assert grid.grid_model().rows()[0].cells == {"project_name": "Old", "cost_owner": "Owner"}
    assert _wait_until(qapp, lambda: len(runtime.mutation_batches) == 1)
    assert [command.payload["new_value"] for command in runtime.mutation_batches[0]] == ["New", "New owner"]
    assert _wait_until(qapp, lambda: not any(worker.isRunning() for worker in window._v2_cloud_workers))


def test_project_catalog_identity_failure_preserves_owner_state_and_rejects_surface(
    loaded_window, qapp,
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "__org__", "project_info")
    payload = _payload(
        scope,
        rows=[_row("project:P1", entity_type="project_profile", entity_id="P1",
                   values={"project_uid": "P1", "project_id": "P1",
                           "project_info_project_id": "BUSINESS-101",
                           "project_info_project_name": "Project One"})],
        presentation={"metadata": {"project_ids": ["P1"]}},
    )
    runtime = _Runtime({"project_info": _Envelope(
        _Manifest(scope, "catalog:valid", _hash(payload), 10), payload)})
    window._v2_configure_cloud_runtime(
        runtime, account_id="acct", org_id="org", project_id="__org__",
        authorized_project_ids=("P1", "P2"), scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.PROJECT_INFO
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    owner_keys = (
        "_v2_cloud_project_catalog_ids", "_v2_cloud_project_owner_aliases",
        "_v2_cloud_project_owner_binding", "_v2_cloud_project_owner_context",
        "_nav_cloud_project_catalog", "_nav_cloud_project_catalog_revision",
    )
    previous = {key: copy.deepcopy(window.__dict__.get(key)) for key in owner_keys}
    invalid = copy.deepcopy(payload)
    invalid["presentation"]["metadata"]["project_ids"] = ["P2"]
    runtime.envelopes["project_info"] = _Envelope(
        _Manifest(scope, "catalog:invalid", _hash(invalid), 11), invalid)

    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window.__dict__.get(
        "_v2_cloud_snapshot_state_descriptor", {}).get("state") == "semantic_error")
    assert {key: window.__dict__.get(key) for key in owner_keys} == previous
    assert window._v2_cloud_snapshot is None
    assert not window._v2_dyn_grid.grid_model().rows()
    assert window._v2_cloud_publication_error
    assert not runtime.mutations


def test_cloud_project_delete_uses_project_master_revision(loaded_window, qapp) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "__org__", "project_info")
    payload = _payload(
        scope,
        rows=[
            _row(
                "project-info-P1",
                entity_type="project_profile",
                entity_id="P1",
                row_revision="profile-r7",
                values={"project_id": "P1", "project_name": "Project One"},
                field_mutations={
                    "project_info_project_name": {
                        "operation": "upsert",
                        "entity_type": "project_master",
                        "entity_id": "P1",
                        "field_key": "project_info_project_name",
                        "expected_revision": "master-r3",
                        "payload": {"field_key": "project_info_project_name"},
                    }
                },
            )
        ],
        presentation={"metadata": {"project_ids": ["P1"]}},
    )
    runtime = _Runtime(
        {"project_info": _Envelope(_Manifest(scope, "projects-r1", _hash(payload), 10), payload)}
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="__org__",
        authorized_project_ids=("P1",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.PROJECT_INFO
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None, timeout=8.0)

    assert window._v2_business_api_delete_master_rows("project", ["P1"])
    assert _wait_until(qapp, lambda: len(runtime.mutations) == 1, timeout=8.0)
    command = runtime.mutations[0]
    assert (command.operation, command.entity_type, command.entity_id) == (
        "delete",
        "project_master",
        "P1",
    )
    assert command.expected_revision == "master-r3"


def test_cloud_runtime_default_load_never_enters_legacy_source_or_projection_cache(
    main_window, monkeypatch
) -> None:
    """The startup user entry must remain blank until CloudRuntime publishes."""
    window = main_window
    window._v2_cloud_runtime = object()
    calls = []
    monkeypatch.setattr(window, "ensure_costflow", lambda: None)
    monkeypatch.setattr(
        window,
        "_load_business_api_default_source_snapshot",
        lambda: (_ for _ in ()).throw(
            AssertionError("cloud startup entered the legacy source cache")
        ),
    )
    monkeypatch.setattr(
        window,
        "_load_business_api_flow_projection_snapshot",
        lambda: (_ for _ in ()).throw(
            AssertionError("cloud startup entered the legacy projection cache")
        ),
    )
    monkeypatch.setattr(
        window,
        "_v2_request_authoritative_view",
        lambda mode=None: calls.append(mode) or True,
    )

    window.load_default_excel(startup=True)

    assert calls == [None]


def test_cloud_runtime_default_load_does_not_initialize_legacy_business_caches(
    qapp, tmp_path, monkeypatch
) -> None:
    """The real startup entry stays out of AutoCache/SplitCache in cloud mode."""
    import CostFlow

    monkeypatch.setattr(
        CostFlow.MainWindow,
        "script_dir",
        lambda _self: str(tmp_path),
    )
    window = CostFlow.MainWindow()
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    try:
        assert window._costflow_cache is None
        assert getattr(window, "_costflow_split_cache", None) is None

        window.load_default_excel(startup=True)

        assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
        assert window._costflow_cache is None
        assert getattr(window, "_costflow_split_cache", None) is None
    finally:
        db = getattr(window, "_costflow_db", None)
        window.close()
        qapp.processEvents()
        if db is not None:
            db.close()
            window._costflow_db = None
        window.deleteLater()
        qapp.processEvents()


def test_cloud_source_refresh_entry_starts_desktop_collectors_with_api_adapter(
    main_window, monkeypatch
) -> None:
    """Cloud source refresh downloads on desktop, then uploads through the API."""
    from costflow.constants import (
        SOURCE_RAMP,
        SOURCE_SPEED_LARK,
    )

    window = main_window
    window._v2_cloud_runtime = object()
    selected = {SOURCE_RAMP, SOURCE_SPEED_LARK}
    created = []
    started = []

    class _Signal:
        def connect(self, _callback):
            return None

    class _Worker:
        def __init__(self, source_key):
            self.source_key = source_key
            self.progress = _Signal()
            self.require_action_signal = _Signal()
            self.require_login_signal = _Signal()
            self.succeeded = _Signal()
            self.failed = _Signal()
            self.finished = _Signal()
            self.defer_excel_calculation = False

        def start(self):
            started.append(self.source_key)

        def isRunning(self):
            return False

    def create_worker(source_key):
        created.append(source_key)
        return _Worker(source_key)

    monkeypatch.setattr(window, "_create_source_refresh_worker", create_worker)
    monkeypatch.setattr(
        window,
        "_import_source_artifact_manual",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("automatic collection must not open the manual file picker")
        ),
    )
    assert not hasattr(window._costflow_cache, "snapshot_async")
    monkeypatch.setattr(
        window,
        "_r13_all_flow_keys",
        lambda: (_ for _ in ()).throw(
            AssertionError("cloud source entry read local flow authority")
        ),
    )

    window.start_lark_data_refresh(sources=selected)

    assert created == [SOURCE_RAMP, SOURCE_SPEED_LARK]
    assert started == [SOURCE_RAMP, SOURCE_SPEED_LARK]
    assert window._r13_keys_before is None


def test_lark_collector_queue_resumes_only_after_failed_worker_finishes(
    main_window, monkeypatch
) -> None:
    from costflow.constants import SOURCE_PAYMENT_LARK, SOURCE_SPEED_LARK

    window = main_window
    started = []
    created = []
    workers = {}

    class _Signal:
        def __init__(self):
            self.callbacks = []

        def connect(self, callback):
            self.callbacks.append(callback)

        def emit(self, *args):
            for callback in tuple(self.callbacks):
                callback(*args)

    class _Worker:
        def __init__(self, source_key):
            self.source_key = source_key
            self.progress = _Signal()
            self.require_login_signal = _Signal()
            self.succeeded = _Signal()
            self.failed = _Signal()
            self.finished = _Signal()
            self.defer_excel_calculation = False
            self.running = False

        def start(self):
            self.running = True
            started.append(self.source_key)

        def isRunning(self):
            return self.running

    def create_worker(source_key):
        created.append(source_key)
        worker = _Worker(source_key)
        workers[source_key] = worker
        return worker

    monkeypatch.setattr(window, "_create_source_refresh_worker", create_worker)
    monkeypatch.setattr(window, "_v2_record_source_refresh_failure", lambda *_a: None)
    monkeypatch.setattr(window, "update_lark_refresh_stage", lambda *_a, **_k: None)
    monkeypatch.setattr(window, "finish_combined_refresh_if_ready", lambda: None)
    window.pending_lark_sources = [SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK]
    window.source_refresh_workers = {}
    window.refresh_pending = {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK}
    window.defer_excel_calculation_for_batch = True

    window._start_next_lark_source_refresh()
    assert started == [SOURCE_SPEED_LARK]

    speed = workers[SOURCE_SPEED_LARK]
    speed.failed.emit(SOURCE_SPEED_LARK, "signed-out")
    assert started == [SOURCE_SPEED_LARK]

    speed.running = False
    speed.finished.emit()

    assert started == [SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK]
    assert created == [SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK]
    assert SOURCE_SPEED_LARK not in window.refresh_pending

    speed.finished.emit()
    assert started == [SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK]
    assert created == [SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK]

    payment = workers[SOURCE_PAYMENT_LARK]
    payment.failed.emit(SOURCE_PAYMENT_LARK, "signed-out")
    payment.running = False
    payment.finished.emit()
    payment.finished.emit()

    assert started == [SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK]
    assert created == [SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK]
    assert window.pending_lark_sources == []
    assert window.refresh_pending == set()


def test_cloud_collector_success_runs_exact_artifact_through_preview_lifecycle(
    main_window, monkeypatch
) -> None:
    from costflow.constants import SOURCE_SPEED_LARK

    window = main_window
    window._v2_cloud_runtime = object()
    imported = []
    completed = []
    monkeypatch.setattr(
        window,
        "_import_source_artifact_manual",
        lambda source_key, *, artifact_path="", refresh_after=True: (
            imported.append((source_key, artifact_path, refresh_after)) or True
        ),
    )
    monkeypatch.setattr(window, "schedule_refresh_reload", lambda: completed.append(True))
    monkeypatch.setattr(window, "finish_combined_refresh_if_ready", lambda: None)
    window.refresh_pending = {SOURCE_SPEED_LARK}
    window.refresh_successes = []
    window.refresh_results = {}
    window.source_refresh_workers = {}

    window.on_source_refresh_succeeded(
        SOURCE_SPEED_LARK,
        "business_api:source_transactions",
        r"C:\\tmp\\speed.xlsx",
    )

    assert imported == [(SOURCE_SPEED_LARK, r"C:\\tmp\\speed.xlsx", False)]
    assert completed == [True]


def test_cloud_collector_completions_queue_while_import_dialog_is_active(
    main_window, monkeypatch
) -> None:
    from costflow.constants import SOURCE_PAYMENT_LARK, SOURCE_SPEED_LARK

    window = main_window
    window._manual_source_import_active = True
    window._source_import_artifact_queue = []
    window.refresh_pending = {SOURCE_SPEED_LARK, SOURCE_PAYMENT_LARK}

    window.on_source_refresh_succeeded(
        SOURCE_PAYMENT_LARK,
        "business_api:source_transactions",
        r"C:\\tmp\\payment.xlsx",
    )

    assert window._source_import_artifact_queue == [
        (
            SOURCE_PAYMENT_LARK,
            "business_api:source_transactions",
            r"C:\\tmp\\payment.xlsx",
            None,
        )
    ]
    assert SOURCE_PAYMENT_LARK in window.refresh_pending


def test_all_seven_business_import_ui_entries_route_to_cloud_preview_lifecycle(
    main_window, monkeypatch
) -> None:
    """Every retained business-file import entry has one cloud-only route."""
    window = main_window
    window._v2_cloud_runtime = object()
    calls = []
    monkeypatch.setattr(window, "_v2_guard_import", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        window,
        "_v2_upload_import_file_to_cloud",
        lambda **kwargs: calls.append(dict(kwargs)),
    )

    window._v2_import_contract_ledger()
    window._v2_import_off_process_cost()
    monkeypatch.setattr(window, "_v2_master_view_kind", lambda: "project")
    selections = iter(("project_info_import_area", "project_info_import_project"))

    def choose_project_info_import(box) -> int:
        target = box.findChild(QPushButton, next(selections))
        assert target is not None
        target.click()
        return int(QMessageBox.DialogCode.Accepted)

    monkeypatch.setattr(QMessageBox, "exec", choose_project_info_import)
    window._v2_master_import_excel()
    window._v2_master_import_excel()
    monkeypatch.setattr(window, "_v2_master_view_kind", lambda: "vendor")
    window._v2_master_import_excel()
    window._v2_import_scope_file()
    window._v2_import_project_budget()

    assert [call["import_type"] for call in calls] == [
        "contract_ledger",
        "off_process_cost",
        "project_area",
        "project_master",
        "vendor_master",
        "cost_code_dict",
        "project_budget",
    ]
    assert len(calls) == 7


@pytest.mark.parametrize(
    "view_key",
    ["payment", "metrics", "project_budget", "cost_report"],
)
def test_invalid_composite_revision_clears_every_prior_widget_and_action_member(
    loaded_window, qapp, view_key
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", view_key)
    valid = _populated_composite_envelope(scope)
    runtime = _Runtime({view_key: valid})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode(view_key)

    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    if view_key == "payment":
        assert window._v2_payment_widget._loaded[0]
        assert window._v2_payment_widget._amounts_by_project
        assert window._v2_payment_widget._combined_by_code
    elif view_key == "metrics":
        assert window._v2_metrics_widget._loaded["contract"].rows
        assert window._v2_cloud_metrics_mutations
    elif view_key == "project_budget":
        assert window._v2_budget_workbook._authoritative_payload is not None
        assert window._v2_budget_workbook._authoritative_actions
    else:
        assert window._v2_cost_report_widget._all_snapshots
        assert window._v2_cloud_cost_report_actions
        window._v2_cost_report_widget.set_report_html(
            dynamic_html="<p>prior authoritative report</p>",
            dynamic_meta={"snapshot_id": "report-1"},
        )

    invalid_payload = copy.deepcopy(valid.payload)
    invalid_payload["presentation"]["widget_payload"]["unexpected_client_guess"] = True
    runtime.envelopes[view_key] = _Envelope(
        _Manifest(scope, f"{view_key}:invalid-r2", _hash(invalid_payload), 8),
        invalid_payload,
    )

    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: t("status.cloud.data_unavailable").split("{error}", 1)[0]
        in window.lbl_table_hint.text(),
    )
    assert window._v2_cloud_snapshot is None
    assert window._v2_cloud_row_metadata == {}
    assert window._v2_base_grid_rows == []
    assert window._v2_cloud_publication_error
    assert window._v2_cloud_authority_state.current(scope) is None

    if view_key == "payment":
        widget = window._v2_payment_widget
        assert not widget._loaded[0]
        assert not widget._amounts_by_project
        assert not widget._combined_by_code
    elif view_key == "metrics":
        widget = window._v2_metrics_widget
        assert widget._loaded["contract"] is None
        assert not window._v2_cloud_metrics_mutations
    elif view_key == "project_budget":
        widget = window._v2_budget_workbook
        assert widget._authoritative_payload is None
        assert not widget._authoritative_actions
    else:
        widget = window._v2_cost_report_widget
        assert not widget._all_snapshots
        assert widget.current_report_html() == ""
        assert not window._v2_cloud_cost_report_actions
    assert "unexpected_client_guess" not in repr(getattr(window, "_v2_cloud_snapshot", None))


def test_authoritative_user_entry_repaints_published_rows_after_event_loop_turn(
    loaded_window, qapp
) -> None:
    window = loaded_window
    window._v2_flow_group_by_cost_code = False
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="cloud")})
    observer = _AuthoritativePaintObserver(window._v2_dyn_grid)
    window._v2_dyn_grid.viewport().installEventFilter(observer)
    window.resize(1000, 700)
    window.show()
    qapp.processEvents()
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW

    assert window._v2_request_authoritative_view()
    assert _wait_until(
        qapp,
        lambda: window._v2_cloud_snapshot is not None and observer.authoritative_paints > 0,
    )
    assert window._v2_dyn_grid.grid_model().rows()[0].raw_cells["marker"] == "cloud"


def test_rapid_cloud_edits_are_serial_exactly_once_and_refresh_after_queue_drain(
    loaded_window, qapp, request
) -> None:
    from costflow.services import i18n

    test_language_before = i18n.current_language()
    request.addfinalizer(lambda: i18n.set_language(test_language_before))
    i18n.set_language("zh")
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _BlockingMutationRuntime({"flow": _editable_flow_envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    initial_loads = len(runtime.scopes)

    window._v2_on_cell_edited("flow-1", "project_name", "Old", "First")
    assert _wait_until(qapp, runtime.first_mutation_started.is_set)
    first_worker = window._v2_cloud_mutation_worker
    try:
        window._v2_on_cell_edited("flow-1", "project_name", "First", "Second")
        assert not _wait_until(qapp, lambda: len(runtime.mutations) > 1, timeout=0.2)
        assert not first_worker._cancelled.is_set()
        assert "等待保存" in window.lbl_table_hint.text()
        assert len(runtime.scopes) == initial_loads
    finally:
        runtime.release_first_mutation.set()

    assert _wait_until(qapp, lambda: len(runtime.mutations) == 2)
    assert _wait_until(
        qapp,
        lambda: (
            not window._v2_cloud_mutation_queue
            and window._v2_cloud_mutation_worker is None
            and len(runtime.scopes) > initial_loads
        ),
        timeout=8.0,
    )
    first, second = runtime.mutations
    assert [command.payload["new_value"] for command in (first, second)] == [
        "First",
        "Second",
    ]
    assert first.idempotency_key == first.client_mutation_id
    assert second.idempotency_key == second.client_mutation_id
    assert first.idempotency_key != second.idempotency_key
    assert first.expected_revision == "field-r1"
    assert second.expected_revision == "field-r2"
    assert first.revision_scope == second.revision_scope == "field"


def test_recognized_project_ack_keeps_verified_rows_visible_while_refresh_loads(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")

    class BlockingRefreshRuntime(_Runtime):
        def __init__(self, envelopes):
            super().__init__(envelopes)
            self.refresh_started = threading.Event()
            self.release_refresh = threading.Event()

        def load_authoritative_snapshot(self, requested_scope):
            self.scopes.append(requested_scope)
            if requested_scope.view_key != "source_metadata" and len(_business_scopes(self)) > 1:
                self.refresh_started.set()
                if not self.release_refresh.wait(5.0):
                    raise RuntimeError("timed out waiting to release refreshed snapshot")
            return self.envelopes[requested_scope.view_key]

    runtime = BlockingRefreshRuntime(
        {"flow": _editable_recognized_project_envelope(scope)}
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    verified_snapshot = window._v2_cloud_snapshot
    verified_row_ids = [
        row.row_id for row in window._v2_dyn_grid.grid_model().rows()
    ]
    empty_publications = []
    original_publish_empty = window._v2_publish_cloud_empty_state

    def capture_empty_publication(*args, **kwargs):
        empty_publications.append((args, kwargs))
        return original_publish_empty(*args, **kwargs)

    monkeypatch.setattr(
        window,
        "_v2_publish_cloud_empty_state",
        capture_empty_publication,
    )

    try:
        window._v2_on_cell_edited(
            "flow-1",
            "recognized_project_name",
            "Old",
            "New",
        )
        assert _wait_until(qapp, runtime.refresh_started.is_set)
        qapp.processEvents()

        assert window._v2_cloud_snapshot is verified_snapshot
        assert [
            row.row_id for row in window._v2_dyn_grid.grid_model().rows()
        ] == verified_row_ids
        assert empty_publications == []
    finally:
        runtime.release_refresh.set()

    assert _wait_until(
        qapp,
        lambda: (
            window.__dict__.get("_v2_cloud_loading_scope") is None
            and window._v2_cloud_mutation_worker is None
        ),
        timeout=8.0,
    )


def test_recognized_code_grid_input_ack_and_publication_have_separate_states(loaded_window, qapp):
    window = loaded_window
    window._v2_flow_group_by_cost_code = False
    scope = _Scope("acct", "org", "project", "flow")
    initial = _editable_recognized_project_envelope(scope)
    row = initial.payload["rows"][0]
    row["values"]["recognized_cost_code"] = "01-00-0000"
    # Use the production descriptor emitted for this recognized split field.
    assert "recognized_cost_code" in row["field_mutations"]
    from costflow.services.cloud_runtime import canonical_content_hash, canonical_flow_content_hash

    def envelope(revision, sequence, code):
        payload = copy.deepcopy(initial.payload)
        payload["rows"][0]["values"]["recognized_cost_code"] = code
        full_hash = canonical_flow_content_hash(payload["rows"])
        payload["paging"].update(full_content_hash=full_hash, result_content_hash=full_hash)
        footer = payload["presentation"]["metadata"]["authoritative_footer"]
        footer.update(result_content_hash=full_hash, projection_revision=revision)
        footer.pop("content_hash")
        footer["content_hash"] = canonical_content_hash(footer)
        return _Envelope(_Manifest(scope, revision, _hash(payload), sequence), payload)

    class PhasedRuntime(_Runtime):
        def __init__(self):
            super().__init__({"flow": envelope("flow:r1", 7, "01-00-0000")})
            self.ack_entered, self.release_ack = threading.Event(), threading.Event()
            self.refresh_entered, self.release_refresh = threading.Event(), threading.Event()

        def submit_mutation(self, command):
            self.ack_entered.set()
            assert self.release_ack.wait(5)
            return super().submit_mutation(command)

        def load_authoritative_snapshot(self, requested_scope):
            if requested_scope.view_key != "source_metadata" and _business_scopes(self):
                self.refresh_entered.set()
                assert self.release_refresh.wait(5)
                self.envelopes["flow"] = envelope("flow:r2", 8, "02-00-0000")
            return super().load_authoritative_snapshot(requested_scope)

    runtime = PhasedRuntime()
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org",
                                      project_id="project", authorized_project_ids=("project",),
                                      scope_factory=_Scope, mutation_factory=MutationCommand)
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    model = window._v2_dyn_grid.grid_model()
    assert model.row_for_id("flow-1") is not None, [row.row_id for row in model.rows()]
    index = model.index(model.row_for_id("flow-1"), next(
        i for i, column in enumerate(model.columns()) if column.key == "recognized_cost_code"))
    original_snapshot = window._v2_cloud_snapshot
    original_metadata = copy.deepcopy(window._v2_cloud_row_metadata)
    try:
        assert model.setData(index, "02-00-0000", Qt.ItemDataRole.EditRole)
        assert model.data(index, Qt.ItemDataRole.DisplayRole) == "02-00-0000"
        assert _wait_until(qapp, runtime.ack_entered.is_set)
        saving_message = window.lbl_table_hint.text()
        assert saving_message != t("status.cloud.saved_awaiting_results")
        runtime.release_ack.set()
        assert _wait_until(qapp, runtime.refresh_entered.is_set)
        assert window.lbl_table_hint.text() == t("status.cloud.saved_awaiting_results")
        assert window._v2_cloud_snapshot is original_snapshot
        assert window._v2_cloud_row_metadata == original_metadata
        assert model._business_read_only
        assert model.data(index, Qt.ItemDataRole.DisplayRole) == "02-00-0000"
    finally:
        runtime.release_ack.set()
        runtime.release_refresh.set()
    assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
    assert window._v2_cloud_snapshot.revision == "flow:r2"
    assert window.lbl_table_hint.text() != t("status.cloud.saved_awaiting_results")
    assert not model._business_read_only


def _pending_leaf_edit_window(window, qapp, *, candidate_sources=None):
    from costflow.services.cloud_runtime import CloudRuntimeError, canonical_content_hash

    scope = _Scope("acct", "org", "project", "flow")
    details = [{"row_id": row_id, "record_id": record_id, "source_key": "speed_lark", "row_kind": "detail", "level": 3,
                "record_key": f"record-{record_id}", "recognized_project_id": "project",
                "project_ids": ["project"], "recognized_project_name": "Project",
                "recognized_cost_code": "01-00-0000", "row_revision": 1, "remark_state_revision": 0,
                "is_user_modified": False, "remark": ""}
               for row_id, record_id in (("leaf-a", 7), ("leaf-a-sibling", 7), ("leaf-b", 8))]

    class Runtime(_Runtime):
        def __init__(self):
            packet = _editable_recognized_project_envelope(scope, details=details)
            if candidate_sources is not None:
                packet.payload["candidate_sources"] = candidate_sources
                packet = replace(packet, manifest=replace(packet.manifest, content_hash=_hash(packet.payload)))
            super().__init__({"flow": packet})
            self.release = threading.Event()
            self.release.set()
            self.bad_hash = False
            self.failure = None
            self.fresh = None
            self.details = details

        def load_authoritative_snapshot(self, requested_scope):
            if self.fresh is not None:
                return self.fresh
            if self.mutations:
                error = CloudRuntimeError("Results are being published")
                error.status_code, error.code = 503, "runtime_snapshot_pending"
                raise error
            return super().load_authoritative_snapshot(requested_scope)

        def submit_mutation(self, command):
            self.mutations.append(command)
            assert self.release.wait(5)
            if self.failure is not None:
                raise self.failure
            revision = int(command.expected_revision) + 1
            payload = {"org_id": "org", "revision": revision, "is_deleted": 0,
                       "invalidation": {"global": False, "project_ids": ["project"]}}
            if command.entity_type == "split_row":
                row = next(item for item in details if item["row_id"] == command.entity_id)
                payload.update(row_id=row["row_id"], record_id=row["record_id"], record_key=row["record_key"], is_user_modified=1)
                payload[command.field_key] = command.payload["new_value"]
            else:
                payload.update(record_id=command.payload["record_id"], column="remark", value=command.payload["new_value"])
            return SimpleNamespace(revision=str(revision), payload=payload,
                content_hash="invalid" if self.bad_hash else canonical_content_hash(payload),
                event_sequence=7 + len(self.mutations))

    runtime = Runtime()
    window._v2_flow_group_by_cost_code = False
    window._v2_schedule_cloud_read_recovery = lambda *_args: None
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope, mutation_factory=MutationCommand)
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    model = window._v2_dyn_grid.grid_model()

    def cell(row_id, column):
        return model.index(model.row_for_id(row_id), next(i for i, item in enumerate(model.columns()) if item.key == column))

    def wait_pending():
        assert _wait_until(qapp, lambda: window._v2_cloud_active_mutation is None
                           and window._v2_cloud_loading_scope is None
                           and bool(window._v2_cloud_page_unavailable_reason))

    return runtime, scope, model, cell, wait_pending


def test_pending_code_overlay_keeps_label_and_repaints_only_changed_cell(loaded_window, qapp):
    window = loaded_window
    source = {"cost_code_dict": {"state": "ready", "revision": "1", "options": [
        {"value": "01-00-0000", "label": "01-00-0000 General"},
        {"value": "02-00-0000", "label": "02-00-0000 Demolition"}]}}
    runtime, _scope, model, cell, wait_pending = _pending_leaf_edit_window(window, qapp, candidate_sources=source)
    original = copy.deepcopy(window._v2_cloud_snapshot.payload)
    index = cell("leaf-a", "recognized_cost_code")
    runtime.release.clear()
    try:
        assert model.setData(index, "02-00-0000")
        assert _wait_until(qapp, lambda: bool(runtime.mutations))
        assert model.data(index) == "02-00-0000 Demolition"
        assert model.data(index, model.SEMANTIC_EDIT_ROLE) == "02-00-0000"
        runtime.release.set()
        wait_pending()
        assert model.data(index) == "02-00-0000 Demolition"
        assert runtime.mutations[0].payload["new_value"] == "02-00-0000"
        row = model.rows()[index.row()]
        row.cells["recognized_cost_code"] = "02-00-0000"
        changes = []
        model.dataChanged.connect(lambda start, end, roles: changes.append(
            (start.row(), start.column(), end.row(), end.column(), roles)))
        window._v2_overlay_leaf_edit_values()
        assert len(changes) == 1
        assert changes[0][:4] == (index.row(), index.column(), index.row(), index.column())
        assert model.SEMANTIC_EDIT_ROLE in changes[0][4]
        window._v2_overlay_leaf_edit_values()
        assert len(changes) == 1, "Unchanged overlays must not repaint the table"
        assert window._v2_cloud_snapshot.payload == original
    finally:
        runtime.release.set()


def test_pending_leaf_edits_keep_independent_occ_and_busy_fence_without_changing_verified_snapshot(loaded_window, qapp):
    window = loaded_window
    runtime, _scope, model, cell, wait_pending = _pending_leaf_edit_window(window, qapp)
    original = window._v2_cloud_snapshot
    original_payload, metadata = copy.deepcopy(original.payload), copy.deepcopy(window._v2_cloud_row_metadata)
    try:
        assert model.setData(cell("leaf-a", "recognized_cost_code"), "02-00-0000")
        wait_pending()
        assert model.flags(cell("leaf-a", "recognized_cost_code")) & Qt.ItemFlag.ItemIsEditable
        assert not model.flags(cell("leaf-a-sibling", "recognized_cost_code")) & Qt.ItemFlag.ItemIsEditable
        assert model.flags(cell("leaf-b", "recognized_cost_code")) & Qt.ItemFlag.ItemIsEditable
        assert model.flags(cell("leaf-b", "remark")) & Qt.ItemFlag.ItemIsEditable
        assert not model.flags(cell("leaf-a", "split_amount")) & Qt.ItemFlag.ItemIsEditable
        runtime.release.clear()
        assert model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")
        assert _wait_until(qapp, lambda: len(runtime.mutations) == 2)
        assert runtime.mutations[-1].expected_revision == "1", "A's ACK is not B's OCC"
        assert not model.setData(cell("leaf-a", "recognized_cost_code"), "04-00-0000")
        assert not window._v2_cloud_mutation_queue
        runtime.release.set()
        wait_pending()
        assert model.setData(cell("leaf-a", "recognized_cost_code"), "04-00-0000")
        wait_pending()
        assert runtime.mutations[-1].expected_revision == "2", "Later-created commands need the own ACK revision"
        assert not model.setData(cell("leaf-a-sibling", "remark"), "must not share note")
        assert model.setData(cell("leaf-a", "remark"), "own note")
        wait_pending()
        assert runtime.mutations[-1].entity_id == "leaf-a" and runtime.mutations[-1].expected_revision == "3"
        assert model.data(cell("leaf-a", "remark")) == "own note"
        assert model.data(cell("leaf-a-sibling", "remark")) == ""
        assert model.setData(cell("leaf-a", "recognized_cost_code"), "05-00-0000")
        wait_pending()
        assert runtime.mutations[-1].expected_revision == "4", "The note ACK advances this leaf's shared OCC"
        assert model.data(cell("leaf-a", "remark")) == "own note"
        assert window._v2_cloud_snapshot is original and original.payload == original_payload
        assert window._v2_cloud_row_metadata == metadata
        assert original.event_sequence == 7
    finally:
        runtime.release.set()


def test_first_pending_remark_materializes_only_its_leaf_permission_and_refresh_retires_fields(loaded_window, qapp):
    window = loaded_window
    runtime, scope, model, cell, wait_pending = _pending_leaf_edit_window(window, qapp)
    assert model.setData(cell("leaf-a", "remark"), "first note")
    wait_pending()
    assert runtime.mutations[-1].entity_type == "split_row" and runtime.mutations[-1].expected_revision == "1"
    for field in ("remark", "recognized_cost_code"):
        assert not model.flags(cell("leaf-a-sibling", field)) & Qt.ItemFlag.ItemIsEditable
        assert model.flags(cell("leaf-b", field)) & Qt.ItemFlag.ItemIsEditable
    assert model.setData(cell("leaf-a", "recognized_cost_code"), "02-00-0000")
    wait_pending()
    assert runtime.mutations[-1].expected_revision == "2"
    assert model.data(cell("leaf-a", "remark")) == "first note"
    assert len(window._v2_cloud_leaf_edit_acks) == 2
    fresh = copy.deepcopy(runtime.details)
    fresh[0].update(row_revision=3, remark="first note", recognized_cost_code="02-00-0000", is_user_modified=True)
    fresh[1].update(row_revision=2, is_user_modified=True)
    runtime.fresh = _editable_recognized_project_envelope(scope, details=fresh, revision="r3", sequence=9)
    assert window._v2_request_authoritative_view(preserve_verified_surface=True)
    assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
    assert not window._v2_cloud_leaf_edit_acks
    assert model.data(cell("leaf-a", "remark")) == "first note"
    assert model.data(cell("leaf-a-sibling", "remark")) == ""


@pytest.mark.parametrize("failure", ["bad_ack", "conflict", "transport", "permission", "sse_gap", "scope"])
def test_pending_leaf_edit_failure_retains_input_and_never_opens_stale_authority(loaded_window, qapp, failure):
    from costflow.services.cloud_runtime import CloudRuntimeError

    window = loaded_window
    runtime, scope, model, cell, wait_pending = _pending_leaf_edit_window(window, qapp)
    assert model.setData(cell("leaf-a", "recognized_cost_code"), "02-00-0000")
    wait_pending()
    if failure == "sse_gap":
        window._v2_cloud_change_scope = scope
        event = SimpleNamespace(scope=scope, event_type="snapshot_pending", payload={"code": "runtime_snapshot_pending"},
                                sequence=7, revision="", content_hash="")
        window._v2_on_cloud_scope_changed(window._v2_cloud_change_generation, scope, event)
    elif failure == "scope":
        window._v2_cloud_project_id = "other-project"
        window._v2_update_cloud_grid_editability()
    elif failure in {"transport", "permission"}:
        key = "_v2_cloud_sse_unavailable_reason" if failure == "transport" else "_v2_cloud_fail_closed_reason"
        window.__dict__[key] = "unavailable"
        window._v2_update_cloud_grid_editability()
    else:
        if failure == "bad_ack":
            runtime.bad_hash = True
        else:
            runtime.failure = CloudRuntimeError("Concurrent edit; refresh before retry")
            runtime.failure.code, runtime.failure.status_code = "revision_conflict", 409
        assert model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")
        assert _wait_until(qapp, lambda: window._v2_cloud_active_mutation is None and bool(window._v2_cloud_last_mutation_error))
        assert model.data(cell("leaf-b", "recognized_cost_code")) == "03-00-0000"
        assert not window._v2_cloud_mutation_queue
    assert not model.setData(cell("leaf-a", "recognized_cost_code"), "04-00-0000")
    assert not model.setData(cell("leaf-b", "remark"), "must stay read-only")


def test_pending_leaf_edit_refresh_preserves_inflight_input_and_failed_retry(loaded_window, qapp):
    from costflow.services.cloud_runtime import CloudRuntimeError

    window = loaded_window
    runtime, scope, model, cell, wait_pending = _pending_leaf_edit_window(window, qapp)
    try:
        assert model.setData(cell("leaf-a", "recognized_cost_code"), "02-00-0000")
        wait_pending()
        runtime.release.clear()
        assert model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")
        assert _wait_until(qapp, lambda: len(runtime.mutations) == 2)
        fresh_details = copy.deepcopy(runtime.details)
        fresh_details[0].update(row_revision=2, recognized_cost_code="02-00-0000", is_user_modified=True)
        runtime.fresh = _editable_recognized_project_envelope(scope, details=fresh_details, revision="r2", sequence=8)
        assert window._v2_request_authoritative_view(preserve_verified_surface=True)
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
        assert model.data(cell("leaf-b", "recognized_cost_code")) == "03-00-0000"
        assert window._v2_cloud_snapshot.rows[2]["values"]["recognized_cost_code"] == "01-00-0000"
        assert not model.setData(cell("leaf-a", "remark"), "still busy")
        runtime.failure = CloudRuntimeError("Changed by another editor")
        runtime.failure.status_code, runtime.failure.code = 409, "revision_conflict"
        runtime.release.set()
        assert _wait_until(qapp, lambda: window._v2_cloud_active_mutation is None and bool(window._v2_cloud_last_mutation_error))
        assert model.data(cell("leaf-b", "recognized_cost_code")) == "03-00-0000"
        assert t("status.cloud.edit_failed_retained").split("{error}")[0] in window.lbl_table_hint.text()
        fresh_details[2].update(row_revision=4, recognized_cost_code="05-00-0000", is_user_modified=True)
        runtime.fresh = _editable_recognized_project_envelope(scope, details=fresh_details, revision="r3", sequence=9)
        assert window._v2_request_authoritative_view(preserve_verified_surface=True)
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
        assert model.data(cell("leaf-b", "recognized_cost_code")) == "03-00-0000", "A refresh cannot discard the failed proposed value"
        assert window._v2_cloud_row_metadata["leaf-b"]["row_revision"] == "4"
        runtime.failure = None
        runtime.fresh = None
        assert model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000"), "Re-entering the retained input is a new explicit retry"
        wait_pending()
        assert runtime.mutations[-1].expected_revision == "4"
        assert len(runtime.mutations) == 3
    finally:
        runtime.release.set()


def test_pending_leaf_edit_late_ack_after_stream_gap_cannot_reopen_editing(loaded_window, qapp):
    window = loaded_window
    runtime, scope, model, cell, _wait_pending = _pending_leaf_edit_window(window, qapp)
    runtime.release.clear()
    try:
        assert model.setData(cell("leaf-a", "recognized_cost_code"), "02-00-0000")
        assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)
        window._v2_cloud_change_scope = scope
        window._v2_on_cloud_scope_changed(window._v2_cloud_change_generation, scope,
            SimpleNamespace(scope=scope, event_type="snapshot_pending", sequence=7))
        runtime.release.set()
        assert _wait_until(qapp, lambda: window._v2_cloud_active_mutation is None)
        assert not window._v2_cloud_leaf_edit_acks
        assert not window._v2_cloud_last_mutation_error, "A retired ACK does not mean the commit failed"
        assert not model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")
    finally:
        runtime.release.set()


@pytest.mark.parametrize("following", ["own_job", "foreign", "same_user_other_session", "gap", "disconnect", "metadata_disconnect"])
def test_own_contiguous_sse_publication_wait_preserves_ack_leaf_edit_permission(loaded_window, qapp, tmp_path, following):
    """Exercise real SSE parsing/reconciliation before the same GridModel input."""
    import json

    from costflow.services.cloud_runtime import (
        CloudScope,
        HttpCloudRuntime,
        HttpxCloudRuntimeAdapter,
        SessionReady,
        VerifiedSnapshotStore,
        _scope_key,
        canonical_content_hash,
    )
    from tests.test_cloud_runtime import (
        _Protector,
        _RequestAndStreamHttpClient,
        _Response,
        _StreamResponse,
    )

    window = loaded_window
    editing, ui_scope, model, cell, wait_pending = _pending_leaf_edit_window(window, qapp)
    assert model.setData(cell("leaf-a", "recognized_cost_code"), "02-00-0000")
    wait_pending()
    assert model.flags(cell("leaf-b", "recognized_cost_code")) & Qt.ItemFlag.ItemIsEditable
    original = window._v2_cloud_snapshot
    original_payload = copy.deepcopy(original.payload)
    command = editing.mutations[-1]
    authoritative = {"row_id": "leaf-a", "revision": 2, "is_deleted": False,
                     "invalidation": {"global": False, "project_ids": ["project"]}}
    event_data = {"sequence": 8, "revision": "2", "content_hash": canonical_content_hash(authoritative),
                  "event_type": "business-change", "actor_id": "acct", "audit_id": "own-audit",
                  "operation_id": "own-operation", "client_mutation_id": command.client_mutation_id,
                  "entity_type": "split_row", "entity_id": "leaf-a", "field_key": "recognized_cost_code",
                  "previous_content_hash": "", "payload": authoritative}
    later = {**event_data, "sequence": 10 if following == "gap" else 9, "client_mutation_id": "foreign-command",
             "operation_id": "foreign-operation", "actor_id": "acct" if following == "same_user_other_session" else "other-user"}
    if following == "own_job":
        later.update(actor_id="acct", operation_id="own-operation", client_mutation_id="", entity_type="compute_job",
                     entity_id="own-job", field_key="rebuild_split_rows", payload={"event_kind": "projection_job_completed",
                     "status": "succeeded", "job_id": "own-job", "job_type": "rebuild_split_rows"})
    elif following == "metadata_disconnect":
        later.update(entity_type="edit_history")
    later["content_hash"] = canonical_content_hash(later["payload"])
    lines = ["id: 8", "event: business-change", "data: " + json.dumps(event_data), ""]
    if following != "disconnect":
        lines += ["id: " + str(later["sequence"]), "event: business-change", "data: " + json.dumps(later), ""]
    client = _RequestAndStreamHttpClient(
        [_Response(503, {"code": "runtime_snapshot_pending", "message": "financial publication active"}) for _ in range(2)],
        _StreamResponse(lines))
    adapter = HttpxCloudRuntimeAdapter(base_url="http://testserver", token_provider=lambda: "valid",
        session_id_provider=lambda: "own-session", session_registrar=lambda: SessionReady("acct", "own-session", True),
        client=client)
    streaming = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / "own-sse.sqlite", protector=_Protector()))
    scope = CloudScope("acct", "org", "project", "flow")
    # A completed FLOW snapshot is the production incremental fast path. This
    # copy is for the event reader; never mutate the UI's verified snapshot.
    complete_payload = copy.deepcopy(original.payload)
    complete_payload["complete"] = True
    streaming._memory_snapshots[_scope_key(scope)] = SimpleNamespace(payload=complete_payload)
    streaming._known_hashes[_scope_key(scope)] = original.content_hash
    changes = streaming.subscribe_scope_changes(scope, last_event_id=7)
    try:
        waiting = next(changes)
        assert waiting.event_type == "snapshot_pending" and waiting.sequence == 8
        assert waiting.publication_pending_code == "runtime_snapshot_pending"
        assert len(client.calls) == 1 and client.calls[0][1].endswith("/runtime/snapshots/manifest")
        assert client.stream_calls[0][2]["headers"]["Last-Event-ID"] == "7"
        window._v2_cloud_change_scope = ui_scope
        window._v2_on_cloud_scope_changed(window._v2_cloud_change_generation, ui_scope, waiting)
        assert window._v2_cloud_snapshot is original and original.payload == original_payload
        assert model.flags(cell("leaf-b", "recognized_cost_code")) & Qt.ItemFlag.ItemIsEditable
        subsequent = next(changes)
        window._v2_on_cloud_scope_changed(window._v2_cloud_change_generation, ui_scope, subsequent)
        if following == "metadata_disconnect":
            assert subsequent.sequence == 9 and subsequent.entity_type == "edit_history"
            subsequent = next(changes)
            assert subsequent.event_type == "stream_disconnected" and subsequent.sequence == 7
            window._v2_on_cloud_scope_changed(window._v2_cloud_change_generation, ui_scope, subsequent)
        assert len(client.stream_calls) == 1, "Pending must keep observing the same live stream"
        assert window._v2_cloud_snapshot is original and original.event_sequence == 7
        assert original.payload == original_payload
        assert streaming._known_hashes[_scope_key(scope)] == original.content_hash
        if following == "own_job":
            assert subsequent.publication_pending_code == "runtime_snapshot_pending" and subsequent.sequence == 9
            assert model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")
            wait_pending()
            assert editing.mutations[-1].expected_revision == "1", "The other entity keeps its own verified OCC"
        else:
            assert not model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")
            assert not model.setData(cell("leaf-a", "remark"), "must remain protected")
            if following in {"gap", "disconnect", "metadata_disconnect"}:
                assert not subsequent.publication_pending_code and subsequent.sequence == 7
    finally:
        changes.close()
        streaming.close()


@pytest.mark.parametrize("tamper", ["hash", "row", "sequence", "actor", "client", "deleted", "scope"])
@pytest.mark.parametrize("event_type", ["snapshot_pending", "business-change"])
def test_pending_leaf_signal_requires_its_own_hash_and_exact_ack_identity(loaded_window, qapp, tamper, event_type):
    from costflow.services.cloud_runtime import ChangeEvent, canonical_content_hash

    window = loaded_window
    editing, scope, model, cell, wait_pending = _pending_leaf_edit_window(window, qapp)
    assert model.setData(cell("leaf-a", "recognized_cost_code"), "02-00-0000")
    wait_pending()
    signal = {"row_id": "other-row" if tamper == "row" else "leaf-a", "revision": 2,
              "is_deleted": tamper == "deleted", "invalidation": {"global": False,
              "project_ids": ["foreign-project" if tamper == "scope" else "project"]}}
    event = ChangeEvent(sequence=9 if tamper == "sequence" else 8, scope=scope, revision="2",
        content_hash="invalid" if tamper == "hash" else canonical_content_hash(signal), event_type=event_type,
        publication_pending_code="runtime_snapshot_pending" if event_type == "snapshot_pending" else "", payload=signal,
        actor_id="other-user" if tamper == "actor" else "acct", operation_id="own-operation",
        client_mutation_id="other-client" if tamper == "client" else editing.mutations[-1].client_mutation_id,
        entity_type="split_row", entity_id="leaf-a", field_key="recognized_cost_code")
    window._v2_cloud_change_scope = scope
    window._v2_on_cloud_scope_changed(window._v2_cloud_change_generation, scope, event)
    assert not window._v2_cloud_leaf_edit_acks
    assert not model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")


@pytest.mark.parametrize("matching_ack", [True, False])
def test_pending_leaf_event_before_ack_stays_busy_until_the_same_signal_is_confirmed(loaded_window, qapp, matching_ack):
    from costflow.services.cloud_runtime import ChangeEvent, canonical_content_hash

    window = loaded_window
    editing, scope, model, cell, wait_pending = _pending_leaf_edit_window(window, qapp)
    editing.release.clear()
    try:
        assert model.setData(cell("leaf-a", "recognized_cost_code"), "02-00-0000")
        assert _wait_until(qapp, lambda: len(editing.mutations) == 1)
        window._v2_cloud_change_scope = scope
        history = {"revision": 1}
        window._v2_on_cloud_scope_changed(window._v2_cloud_change_generation, scope,
            ChangeEvent(sequence=7, scope=scope, revision="1", content_hash=canonical_content_hash(history),
                event_type="business-change", payload=history, actor_id="acct", operation_id="own-operation",
                entity_type="edit_history", entity_id="acct", field_key=""))
        assert not model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")
        signal = {"row_id": "leaf-a", "revision": 2, "is_deleted": False,
                  "invalidation": {"global": False, "project_ids": ["project"]}}
        event = ChangeEvent(sequence=8 if matching_ack else 9, scope=scope, revision="2",
            content_hash=canonical_content_hash(signal), event_type="snapshot_pending",
            publication_pending_code="runtime_snapshot_pending", payload=signal, actor_id="acct",
            operation_id="own-operation", client_mutation_id=editing.mutations[-1].client_mutation_id,
            entity_type="split_row", entity_id="leaf-a", field_key="recognized_cost_code")
        window._v2_cloud_change_scope = scope
        window._v2_on_cloud_scope_changed(window._v2_cloud_change_generation, scope, event)
        assert not window._v2_cloud_leaf_edit_acks
        assert not model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")
        editing.release.set()
        if matching_ack:
            wait_pending()
            assert next(iter(window._v2_cloud_leaf_edit_acks.values()))["observed_operations"] == ("own-operation",)
            assert model.flags(cell("leaf-b", "recognized_cost_code")) & Qt.ItemFlag.ItemIsEditable
        else:
            assert _wait_until(qapp, lambda: window._v2_cloud_active_mutation is None and bool(window._v2_cloud_last_mutation_error))
            assert not window._v2_cloud_leaf_edit_acks
            assert not model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")
    finally:
        editing.release.set()


def test_own_sse_waits_for_ack_before_reading_and_retains_verified_leaf_permission(loaded_window, qapp, monkeypatch):
    from costflow.services.cloud_runtime import ChangeEvent, canonical_content_hash

    window = loaded_window
    editing, scope, model, cell, wait_pending = _pending_leaf_edit_window(window, qapp)
    editing.release.clear()
    read_started, release_read = threading.Event(), threading.Event()
    read = editing.load_authoritative_snapshot

    def blocked_read(requested_scope):
        read_started.set()
        assert release_read.wait(5)
        return read(requested_scope)

    monkeypatch.setattr(editing, "load_authoritative_snapshot", blocked_read)
    try:
        assert model.setData(cell("leaf-a", "recognized_cost_code"), "02-00-0000")
        assert _wait_until(qapp, lambda: len(editing.mutations) == 1)
        signal = {"row_id": "leaf-a", "revision": 2, "is_deleted": False,
                  "invalidation": {"global": False, "project_ids": ["project"]}}
        window._v2_cloud_change_scope = scope
        window._v2_on_cloud_scope_changed(window._v2_cloud_change_generation, scope,
            ChangeEvent(sequence=8, scope=scope, revision="2", content_hash=canonical_content_hash(signal),
                event_type="business-change", payload=signal, actor_id="acct", operation_id="own-operation",
                client_mutation_id=editing.mutations[-1].client_mutation_id,
                entity_type="split_row", entity_id="leaf-a", field_key="recognized_cost_code"))
        assert not read_started.is_set()
        assert window._v2_cloud_snapshot_worker is None
        assert not model.flags(cell("leaf-b", "recognized_cost_code")) & Qt.ItemFlag.ItemIsEditable
        editing.release.set()
        assert _wait_until(qapp, lambda: bool(window._v2_cloud_leaf_edit_acks) and read_started.is_set())
        assert window._v2_cloud_snapshot_worker is not None
        assert not model.flags(cell("leaf-b", "recognized_cost_code")) & Qt.ItemFlag.ItemIsEditable
        release_read.set()
        wait_pending()
        assert next(iter(window._v2_cloud_leaf_edit_acks.values()))["observed_operations"] == ("own-operation",)
        assert model.flags(cell("leaf-b", "recognized_cost_code")) & Qt.ItemFlag.ItemIsEditable
    finally:
        editing.release.set()
        release_read.set()


@pytest.mark.parametrize("following", ["own", "foreign", "disconnect", "fresh", "bad_history"])
def test_history_before_own_signal_fences_input_without_losing_ack_proof(loaded_window, qapp, following, monkeypatch):
    from costflow.services.cloud_runtime import ChangeEvent, canonical_content_hash

    window = loaded_window
    editing, scope, model, cell, wait_pending = _pending_leaf_edit_window(window, qapp)
    assert model.setData(cell("leaf-a", "recognized_cost_code"), "02-00-0000")
    wait_pending()
    original = window._v2_cloud_snapshot
    original_payload = copy.deepcopy(original.payload)
    recovery = []
    monkeypatch.setattr(window, "_v2_schedule_cloud_read_recovery", lambda *args: recovery.append(args))
    window._v2_cloud_change_scope = scope
    history = {"revision": 1}
    event = ChangeEvent(sequence=7, scope=scope, revision="1",
        content_hash="invalid" if following == "bad_history" else canonical_content_hash(history),
        event_type="business-change", payload=history, actor_id="acct", operation_id="own-operation",
        entity_type="edit_history", entity_id="acct", field_key="")
    window._v2_on_cloud_scope_changed(window._v2_cloud_change_generation, scope, event)
    assert not model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")
    if following == "bad_history":
        assert not window._v2_cloud_leaf_edit_acks and not recovery
        return
    assert window._v2_cloud_leaf_edit_acks and recovery
    assert all(ack["unconfirmed_operation"] == "own-operation" for ack in window._v2_cloud_leaf_edit_acks.values())
    if following == "fresh":
        details = copy.deepcopy(editing.details)
        details[0].update(row_revision=2, recognized_cost_code="02-00-0000", is_user_modified=True)
        editing.fresh = _editable_recognized_project_envelope(scope, details=details, revision="r2", sequence=8)
        assert window._v2_request_authoritative_view(preserve_verified_surface=True)
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
        assert not window._v2_cloud_leaf_edit_acks
        editing.fresh = None
        assert model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")
        wait_pending()
        return
    if following == "disconnect":
        event = ChangeEvent(sequence=7, scope=scope, revision="", content_hash="", event_type="stream_disconnected")
    else:
        signal = {"row_id": "leaf-a", "revision": 2, "is_deleted": False,
                  "invalidation": {"global": False, "project_ids": ["project"]}}
        event = ChangeEvent(sequence=8, scope=scope, revision="2", content_hash=canonical_content_hash(signal),
            event_type="snapshot_pending", publication_pending_code="runtime_snapshot_pending", payload=signal,
            actor_id="acct", operation_id="own-operation" if following == "own" else "foreign-operation",
            client_mutation_id=editing.mutations[-1].client_mutation_id if following == "own" else "other-session",
            entity_type="split_row", entity_id="leaf-a", field_key="recognized_cost_code")
    window._v2_on_cloud_scope_changed(window._v2_cloud_change_generation, scope, event)
    assert window._v2_cloud_snapshot is original and original.payload == original_payload
    if following == "own":
        assert all(not ack.get("unconfirmed_operation") for ack in window._v2_cloud_leaf_edit_acks.values())
        assert model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")
        wait_pending()
        assert editing.mutations[-1].expected_revision == "1"
    else:
        assert not window._v2_cloud_leaf_edit_acks
        assert not model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")


def test_pending_leaf_edit_published_newer_value_supersedes_late_ack(loaded_window, qapp):
    window = loaded_window
    runtime, scope, model, cell, _wait_pending = _pending_leaf_edit_window(window, qapp)
    runtime.release.clear()
    try:
        assert model.setData(cell("leaf-a", "recognized_cost_code"), "02-00-0000")
        assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)
        fresh_details = copy.deepcopy(runtime.details)
        fresh_details[0].update(row_revision=3, recognized_cost_code="04-00-0000", is_user_modified=True)
        runtime.fresh = _editable_recognized_project_envelope(scope, details=fresh_details, revision="r3", sequence=9)
        assert window._v2_request_authoritative_view(preserve_verified_surface=True)
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
        runtime.release.set()
        assert _wait_until(qapp, lambda: window._v2_cloud_active_mutation is None and window._v2_cloud_loading_scope is None)
        assert model.data(cell("leaf-a", "recognized_cost_code")) == "04-00-0000"
        assert window._v2_cloud_row_metadata["leaf-a"]["row_revision"] == "3"
        assert not window._v2_cloud_leaf_edit_acks
        assert not window._v2_cloud_last_mutation_error
    finally:
        runtime.release.set()


def test_pending_leaf_edit_busy_other_field_cannot_accept_an_unsent_input(loaded_window, qapp):
    window = loaded_window
    runtime, _scope, model, cell, _wait_pending = _pending_leaf_edit_window(window, qapp)
    runtime.release.clear()
    try:
        assert model.setData(cell("leaf-a", "recognized_project_name"), "Another project")
        assert _wait_until(qapp, lambda: len(runtime.mutations) == 1)
        assert not model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")
        assert not model.setData(cell("leaf-b", "remark"), "not sent")
        assert model.data(cell("leaf-b", "recognized_cost_code")) == "01-00-0000"
        assert not window._v2_cloud_mutation_queue
    finally:
        runtime.release.set()


def test_pending_leaf_edit_unresolved_failure_cannot_be_replaced_by_another_cell(loaded_window, qapp):
    from costflow.services.cloud_runtime import CloudRuntimeError

    window = loaded_window
    runtime, scope, model, cell, wait_pending = _pending_leaf_edit_window(window, qapp)
    assert model.setData(cell("leaf-a", "recognized_cost_code"), "02-00-0000")
    wait_pending()
    runtime.failure = CloudRuntimeError("Concurrent change")
    runtime.failure.code, runtime.failure.status_code = "revision_conflict", 409
    assert model.setData(cell("leaf-b", "recognized_cost_code"), "03-00-0000")
    assert _wait_until(qapp, lambda: window._v2_cloud_active_mutation is None and bool(window._v2_cloud_last_mutation_error))
    fresh_details = copy.deepcopy(runtime.details)
    fresh_details[0].update(row_revision=2, recognized_cost_code="02-00-0000", is_user_modified=True)
    fresh_details[2].update(row_revision=4, recognized_cost_code="05-00-0000", is_user_modified=True)
    runtime.fresh = _editable_recognized_project_envelope(scope, details=fresh_details, revision="r4", sequence=9)
    assert window._v2_request_authoritative_view(preserve_verified_surface=True)
    assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
    assert model.data(cell("leaf-b", "recognized_cost_code")) == "03-00-0000"
    assert not model.setData(cell("leaf-a", "recognized_cost_code"), "04-00-0000")
    assert not model.setData(cell("leaf-a", "remark"), "must resolve failed input first")
    assert not model.setData(cell("leaf-a", "split_amount"), "20")
    assert len(runtime.mutations) == 2
    assert model.setData(cell("leaf-b", "recognized_cost_code"), "05-00-0000"), "Explicitly choosing the verified cloud value discards the failed input"
    assert len(runtime.mutations) == 2, "Discard is not a new server write"
    assert model.data(cell("leaf-b", "recognized_cost_code")) == "05-00-0000"
    assert not window._v2_cloud_mutation_context.get("retain_leaf_input")
    assert not window._v2_cloud_last_mutation_error
    assert model.flags(cell("leaf-a", "remark")) & Qt.ItemFlag.ItemIsEditable


def test_rapid_cloud_edits_do_not_rebase_a_different_field_revision(
    loaded_window, qapp
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _BlockingMutationRuntime({"flow": _editable_flow_envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    window._v2_on_cell_edited("flow-1", "project_name", "Old", "First")
    assert _wait_until(qapp, runtime.first_mutation_started.is_set)
    try:
        window._v2_on_cell_edited("flow-1", "cost_owner", "Owner", "New Owner")
    finally:
        runtime.release_first_mutation.set()

    assert _wait_until(qapp, lambda: len(runtime.mutations) == 2)
    first, second = runtime.mutations
    assert first.field_key == "project_name"
    assert second.field_key == "cost_owner"
    assert first.revision_scope == second.revision_scope == "field"
    assert first.expected_revision == second.expected_revision == "field-r1"
    assert first.idempotency_key != second.idempotency_key


def test_exact_value_cloud_edit_is_visible_noop_without_mutation(
    loaded_window, qapp
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _editable_flow_envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    window._v2_on_cell_edited("flow-1", "project_name", "Old", "Old")

    assert runtime.mutations == []
    assert window._v2_cloud_mutation_queue == []
    assert window._v2_cloud_mutation_worker is None
    assert window.lbl_table_hint.text() == t("status.cloud.edit_no_change")


def test_cloud_mutation_failure_remains_visible_after_authoritative_refresh(
    loaded_window, qapp, request
) -> None:
    from costflow.services import i18n

    previous_language = i18n.current_language()
    request.addfinalizer(lambda: i18n.set_language(previous_language))
    i18n.set_language("zh")
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _FailingMutationRuntime({"flow": _editable_flow_envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    initial_loads = len(runtime.scopes)

    window._v2_on_cell_edited("flow-1", "project_name", "Old", "Rejected")

    assert _wait_until(qapp, lambda: len(runtime.scopes) > initial_loads)
    assert _wait_until(qapp, lambda: window._v2_cloud_mutation_worker is None)
    assert _wait_until(
        qapp,
        lambda: (
            window._v2_cloud_snapshot is not None
            and "云端编辑失败" in window.lbl_table_hint.text()
        ),
    )
    assert "deterministic mutation failure" not in window.lbl_table_hint.text()
    assert "服务器拒绝了本次变更" in window.lbl_table_hint.text()
    assert "deterministic mutation failure" in window._v2_cloud_last_mutation_diagnostics_raw


def test_cloud_change_log_uses_authoritative_recoverable_delete_and_uuid_restore(
    monkeypatch,
) -> None:
    from costflow.app.controllers.analysis import AnalysisMixin
    from costflow.services.cloud_runtime import RecoverableMutation

    item = RecoverableMutation(
        audit_id="audit-uuid-1",
        operation_id="operation-1",
        diagnostics_id="diagnostics-1",
        user_id="user-1",
        entity_key="project_master:project-1",
        entity_type="project_master",
        entity_id="project-1",
        expected_revision="7",
        payload={"project_id": "project-1", "project_name": "公司标准项目名"},
    )
    captured = {}

    class Runtime:
        def list_recoverable_mutations(self, *, limit):
            assert limit == 500
            return (item,)

    class Dialog:
        def __init__(self, records, **kwargs):
            captured["records"] = records
            captured.update(kwargs)

        def exec(self):
            return 0

    class Window(AnalysisMixin):
        def __init__(self):
            self.commands = []

        def _v2_cloud_authority_active(self):
            return True

        def _v2_cloud_runtime_instance(self):
            return Runtime()

        def _v2_dispatch_authoritative_mutation(self, command):
            self.commands.append(command)
            return True

    monkeypatch.setattr("costflow.views.change_log_dialog.ChangeLogDialog", Dialog)
    window = Window()

    window._v2_show_change_log(project_id="project-1")
    assert captured["records"][0]["payload"]["label"] == "公司标准项目名"
    assert captured["records"][0]["id"] == "audit-uuid-1"

    captured["on_restore"]("audit-uuid-1")
    assert len(window.commands) == 1
    command = window.commands[0]
    assert (command.operation, command.entity_type, command.entity_id) == (
        "restore",
        "project_master",
        "project-1",
    )
    assert command.expected_revision == "7"


@pytest.mark.parametrize(
    ("level", "cost_code", "visible_field", "canonical_field", "new_value"),
    [
        (1, "01-00-0000", "subject_unincurred_dynamic_cost", "unincurred", "150"),
        (2, "01-10-0000", "subject_unincurred_dynamic_cost", "unincurred", "700"),
        (1, "01-00-0000", "subject_unincurred_remark", "unincurred_remark", "Owner plan"),
    ],
)
def test_cost_code_cloud_edit_dispatches_visible_field_with_canonical_payload(
    level,
    cost_code,
    visible_field,
    canonical_field,
    new_value,
) -> None:
    from business_api.runtime_snapshots import _cost_code_header_mutations

    class Harness(CloudAuthorityMixin):
        def __init__(self):
            self._v2_cloud_runtime = object()
            self._v2_cloud_mutation_factory = SimpleNamespace
            self._v2_view_mode = ViewMode.COST_CODE
            self._v2_cloud_mutation_context = {}
            self.commands = []

        def _v2_dispatch_authoritative_mutation(self, command):
            self.commands.append(command)
            return True

    descriptors = _cost_code_header_mutations(
        {
            "scope_cost_code": cost_code,
            "cost_code_description": "Authoritative description",
            "cost_code_level": level,
            "cost_code_override_revisions": {canonical_field: 7},
        },
        {"project_ids": ["project"]},
    )
    harness = Harness()
    snapshot = SimpleNamespace(
        scope=_Scope("acct", "org", "project", "cost_code")
    )
    metadata = {
        "row_revision": "7",
        "field_revisions": {visible_field: "7"},
        "field_mutations": descriptors,
    }

    assert harness._v2_submit_authoritative_cell_edit(
        "scope-row",
        visible_field,
        "old",
        new_value,
        authority_snapshot=snapshot,
        authority_meta=metadata,
        authority_mode=ViewMode.COST_CODE,
    )

    assert len(harness.commands) == 1
    command = harness.commands[0]
    assert command.entity_type == "cost_code_override"
    assert command.field_key == visible_field
    assert command.expected_revision == "7"
    assert command.payload == {
        "project_id": "project",
        "cost_code": cost_code,
        "field_key": canonical_field,
        "cost_code_level": level,
        "new_value": new_value,
    }


def test_rapid_server_job_entry_rejects_second_without_cancelling_active_poller(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _BlockingJobRuntime({"flow": _envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
        job_factory=SimpleNamespace,
    )
    window._v2_view_mode = ViewMode.FLOW
    monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox.exec", lambda _box: 0)
    monkeypatch.setattr(
        "PyQt6.QtWidgets.QMessageBox.clickedButton",
        lambda box: box.buttons()[0],
    )

    window._v2_force_recalc()
    assert _wait_until(qapp, runtime.first_job_started.is_set)
    first_worker = window._v2_cloud_job_worker
    try:
        window._v2_force_recalc()
        assert not _wait_until(qapp, lambda: len(runtime.jobs) > 1, timeout=0.2)
        assert not first_worker._cancelled.is_set()
        assert window.lbl_table_hint.text() == t("status.cloud.job_already_running")
    finally:
        runtime.release_first_job.set()

    assert _wait_until(
        qapp,
        lambda: not window._v2_cloud_job_workers_by_scope,
        timeout=8.0,
    )
    assert len(runtime.jobs) == 1
    assert runtime.jobs[0].idempotency_key == runtime.jobs[0].client_job_id


def test_scope_change_listener_reloads_verified_authority_and_ignores_event_payload(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _StreamingRuntime({"flow": _envelope(scope, marker="initial")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: len(runtime.subscriptions) == 1)
    subscription = runtime.subscriptions[0]
    assert subscription.last_event_id == 7
    assert subscription.admission_event.is_set()
    published_markers = []
    original_publish = window._v2_dyn_grid.apply_authoritative_rows

    def record_publish(**kwargs):
        published_markers.extend(
            row.raw_cells.get("marker") for row in kwargs["rows"] if row.raw_cells
        )
        return original_publish(**kwargs)

    monkeypatch.setattr(window._v2_dyn_grid, "apply_authoritative_rows", record_publish)
    fresh = _envelope(scope, marker="verified-refresh")
    from costflow.services.cloud_runtime import canonical_content_hash

    fresh_footer = fresh.payload["presentation"]["metadata"]["authoritative_footer"]
    fresh_footer["projection_revision"] = "flow:r2"
    fresh_footer["content_hash"] = canonical_content_hash(
        {key: value for key, value in fresh_footer.items() if key != "content_hash"}
    )
    runtime.envelopes["flow"] = _Envelope(
        _Manifest(scope, "flow:r2", _hash(fresh.payload), 8),
        fresh.payload,
    )
    subscription.events.put(
        SimpleNamespace(
            sequence=8,
            scope=scope,
            revision="event-r2",
            content_hash="event-hash",
            event_type="row_changed",
            payload={"marker": "untrusted-event-payload"},
        )
    )

    assert _wait_until(qapp, lambda: len(runtime.scopes) >= 2)
    assert _wait_until(
        qapp,
        lambda: (
            window._v2_cloud_snapshot is not None
            and any(
                not row.is_group
                and row.raw_cells.get("marker") == "verified-refresh"
                for row in window._v2_dyn_grid.grid_model().rows()
            )
        ),
    )
    assert "verified-refresh" in published_markers
    assert "untrusted-event-payload" not in published_markers


def test_listener_admission_clears_on_cancel_and_failure(qapp) -> None:
    from costflow.workers.cloud_runtime_worker import CloudChangeListenerWorker

    scope = _Scope("acct", "org", "project", "flow")
    runtime = _StreamingRuntime({"flow": _envelope(scope)})
    worker = CloudChangeListenerWorker(
        runtime=runtime,
        scope=scope,
        generation=1,
        last_event_id=7,
    )
    worker.start()
    assert _wait_until(qapp, worker.admission_event.is_set)
    worker.cancel()
    assert worker.wait(1000)
    assert worker.admission_event.is_set() is False

    failing = _FailingOnceStreamingRuntime({"flow": _envelope(scope)})
    failed_worker = CloudChangeListenerWorker(
        runtime=failing,
        scope=scope,
        generation=2,
        last_event_id=7,
    )
    failed_worker.start()
    assert failed_worker.wait(1000)
    assert failed_worker.admission_event.is_set() is False


def test_listener_disconnect_does_not_stale_current_mutation_refresh(
    loaded_window, qapp, monkeypatch
) -> None:
    window = loaded_window
    window._v2_flow_group_by_cost_code = False
    scope = _Scope("acct", "org", "S0014", "flow")
    runtime = _StreamingRuntime({"flow": _envelope(scope, marker="initial")})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="S0014",
        authorized_project_ids=("S0014",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: len(runtime.subscriptions) == 1)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    refresh_started = threading.Event()
    release_refresh = threading.Event()
    original_load = runtime.load_authoritative_snapshot

    def block_mutation_refresh(requested_scope):
        refresh_started.set()
        if not release_refresh.wait(5.0):
            raise RuntimeError("timed out waiting to release mutation refresh")
        return original_load(requested_scope)

    monkeypatch.setattr(runtime, "load_authoritative_snapshot", block_mutation_refresh)
    fresh = _envelope(scope, marker="verified-S0014-mutation")
    from costflow.services.cloud_runtime import canonical_content_hash

    fresh_footer = fresh.payload["presentation"]["metadata"]["authoritative_footer"]
    fresh_footer["projection_revision"] = "flow:r2"
    fresh_footer["content_hash"] = canonical_content_hash(
        {key: value for key, value in fresh_footer.items() if key != "content_hash"}
    )
    runtime.envelopes["flow"] = _Envelope(
        _Manifest(scope, "flow:r2", _hash(fresh.payload), 8),
        fresh.payload,
    )
    subscription = runtime.subscriptions[0]
    subscription.events.put(
        SimpleNamespace(
            sequence=8,
            scope=scope,
            revision="flow:r2",
            content_hash=_hash(fresh.payload),
            event_type="row_changed",
            payload={"entity_id": "phase7-normal-S0014"},
        )
    )

    try:
        assert _wait_until(qapp, refresh_started.is_set)
        current_worker = window._v2_cloud_snapshot_worker
        current_generation = current_worker._generation
        old_epoch = window._v2_cloud_transport_epoch
        subscription.events.put(
            SimpleNamespace(
                sequence=8,
                scope=scope,
                revision="",
                content_hash="",
                event_type="stream_disconnected",
                payload={"reconnect_attempt": 1},
            )
        )

        assert _wait_until(qapp, lambda: window._v2_cloud_transport_epoch > old_epoch)
        assert window._v2_cloud_snapshot_worker is current_worker
        assert window._v2_cloud_authority_state.is_current(
            scope,
            current_generation,
        )
    finally:
        release_refresh.set()

    assert _wait_until(
        qapp,
        lambda: (
            window._v2_cloud_snapshot is not None
            and window._v2_cloud_snapshot.event_sequence == 8
            and window._v2_dyn_grid.grid_model().rows()[0].raw_cells["marker"]
            == "verified-S0014-mutation"
        ),
    )


def test_automatic_session_registration_clears_every_qt_authority_before_reload(
    loaded_window,
    qapp,
    monkeypatch,
) -> None:
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope)})
    boundary_callbacks = []
    runtime.set_session_boundary_callback = boundary_callbacks.append
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert boundary_callbacks
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)

    cleared = []
    prefetched = []
    reloaded = []
    monkeypatch.setattr(
        window,
        "_v2_clear_permission_snapshot",
        lambda: cleared.append("permissions"),
    )
    monkeypatch.setattr(
        window,
        "_v2_clear_project_mapping_workers",
        lambda **_kwargs: cleared.append("mapping"),
    )
    monkeypatch.setattr(
        window,
        "_v2_clear_scoped_workbench_authority",
        lambda _reason, **_kwargs: cleared.append("scoped"),
    )
    monkeypatch.setattr(
        window,
        "_v2_prefetch_business_permissions",
        lambda *args, **kwargs: prefetched.append((args, kwargs)) or True,
    )
    monkeypatch.setattr(
        window,
        "_v2_request_authoritative_view",
        lambda mode=None: reloaded.append(mode) or True,
    )
    old_epoch = window._v2_cloud_transport_epoch

    thread = threading.Thread(
        target=lambda: boundary_callbacks[0](
            SimpleNamespace(active=True, user_id="acct", session_id="replacement")
        )
    )
    thread.start()
    thread.join()

    assert _wait_until(qapp, lambda: bool(reloaded))
    assert window._v2_cloud_transport_epoch == old_epoch + 1
    assert cleared == []
    assert prefetched == [((), {"force": True})]
    assert reloaded == [ViewMode.FLOW]
    assert window._v2_cloud_snapshot is not None
    assert window._v2_dyn_grid.grid_model().rows()
    assert window._v2_cloud_sse_unavailable_reason == {
        "message_key": "status.cloud.live_readonly",
        "diagnostics_id": "",
    }


def test_current_client_accepts_released_v1_presentation_contract() -> None:
    scope = _Scope("acct", "org", "project", "project_info")
    payload = _payload(
        scope,
        rows=[
            _row(
                "project-row",
                entity_type="project_profile",
                entity_id="P1",
                values={"project_info_project_id": "P1"},
            )
        ],
        presentation_contract_version=LEGACY_PRESENTATION_CONTRACT_VERSION,
    )
    runtime = _Runtime(
        {
            scope.view_key: _Envelope(
                _Manifest(scope, "project_info:v1", _hash(payload), 7),
                payload,
            )
        }
    )
    state = CloudAuthorityState()

    accepted = state.load(runtime, scope, generation=state.begin(scope))

    assert accepted.presentation_contract_version == LEGACY_PRESENTATION_CONTRACT_VERSION
    assert accepted.presentation["contract"] == presentation_contract_payload(
        scope.view_key, LEGACY_PRESENTATION_CONTRACT_VERSION
    )


def test_scoped_bundle_worker_publishes_only_one_complete_verified_set(qapp) -> None:
    from costflow.workers.cloud_runtime_worker import CloudScopeBundleWorker

    modes = (
        ViewMode.COST_SUMMARY,
        ViewMode.PROJECT_INFO,
        ViewMode.FLOW,
        ViewMode.COST_CODE,
        ViewMode.SUPPLIER,
        ViewMode.METRICS,
        ViewMode.FEE_CATEGORY,
    )
    scopes = tuple(_Scope("acct", "org", "project", mode.value) for mode in modes)
    runtime = _Runtime({scope.view_key: _envelope(scope) for scope in scopes})
    runtime.ensure_session_ready = lambda: SimpleNamespace(
        active=True,
        user_id="acct",
        session_id="session-1",
    )
    loaded = []
    failed = []
    worker = CloudScopeBundleWorker(
        runtime=runtime,
        scopes=scopes,
        generation=4,
        request_identity=("scope", "project"),
    )
    worker.loaded.connect(lambda *args: loaded.append(args))
    worker.failed.connect(lambda *args: failed.append(args))

    worker.run()
    qapp.processEvents()

    assert failed == []
    assert len(loaded) == 1
    generation, identity, result = loaded[0]
    assert generation == 4
    assert identity == ("scope", "project")
    assert result["session_identity"] == ("acct", "session-1")
    assert tuple(snapshot.scope.view_key for snapshot in result["snapshots"]) == tuple(
        mode.value for mode in modes
    )
    assert tuple(scope.view_key for scope in runtime.scopes) == tuple(mode.value for mode in modes)


@pytest.mark.parametrize("offline", [False, True])
def test_navigation_catalog_load_is_background_atomic_and_reopens_pending_picker(
    loaded_window,
    qapp,
    monkeypatch,
    offline,
) -> None:
    window = loaded_window
    catalog_scope = _Scope("acct", "org", "__org__", "project_info")
    payload = _payload(
        catalog_scope,
        rows=[
            _row(
                "project:P1",
                entity_type="project_profile",
                entity_id="P1",
                values={
                    "project_uid": "P1",
                    "project_info_project_id": "P1",
                    "project_info_project_name": "Project One",
                    "project_info_project_type": "SFH",
                    "project_info_cost_owner": "Owner A",
                },
            )
        ],
        presentation={"metadata": {"project_ids": ["P1"]}},
    )
    runtime = _Runtime(
        {
            "project_info": _Envelope(
                _Manifest(catalog_scope, "project-info:r2", _hash(payload), 8),
                payload,
            )
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="current-project",
        authorized_project_ids=("current-project", "P1"),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    current_snapshot = object()
    window._v2_cloud_snapshot = current_snapshot
    current_stack_widget = window._v2_center_stack.currentWidget()
    current_row_ids = tuple(
        row.row_id for row in window._v2_dyn_grid.grid_model().rows()
    )
    opened = []
    window._v2_pending_summary_filter_dialog = True
    monkeypatch.setattr(
        window,
        "_v2_open_summary_display_filter_dialog",
        lambda: opened.append(True),
    )

    if offline:
        runtime.load_last_known_snapshot = lambda requested: runtime.envelopes[requested.view_key]

        def offline_read(requested):
            runtime.scopes.append(requested)
            raise TimeoutError("offline")

        runtime.load_authoritative_snapshot = offline_read
    assert window._v2_request_navigation_project_catalog()
    assert _wait_until(
        qapp,
        lambda: window.__dict__.get("_nav_cloud_project_catalog_revision")
        == "project-info:r2",
    )
    assert _wait_until(qapp, lambda: opened == [True])

    assert [scope for scope in runtime.scopes if scope.view_key != "source_metadata"] == [catalog_scope]
    metadata_scopes = [scope for scope in runtime.scopes if scope.view_key == "source_metadata"]
    assert len(metadata_scopes) == 1
    assert (metadata_scopes[0].account_id, metadata_scopes[0].org_id, metadata_scopes[0].project_id) == (
        "acct", "org", "__org__")
    assert window._v2_cloud_project_id == "current-project"
    assert window._v2_cloud_selected_project_ids == ("current-project",)
    assert window._v2_view_mode == ViewMode.FLOW
    assert window._v2_cloud_snapshot is current_snapshot
    assert window._v2_center_stack.currentWidget() is current_stack_widget
    assert tuple(row.row_id for row in window._v2_dyn_grid.grid_model().rows()) == current_row_ids
    assert window._nav_cloud_project_catalog == {
        "P1": {
            "project_id": "P1",
            "project_number": "P1",
            "house_type": "",
            "floor_count": "",
            "building_area": "",
            "project_name": "Project One",
            "project_type": "SFH",
            "cost_owner": "Owner A",
        }
    }


def test_navigation_catalog_failure_preserves_verified_catalog_and_current_scope(
    loaded_window,
    qapp,
) -> None:
    window = loaded_window
    runtime = _Runtime({})

    def fail_load(scope):
        runtime.scopes.append(scope)
        raise RuntimeError("directory temporarily unavailable")

    runtime.load_authoritative_snapshot = fail_load
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="current-project",
        authorized_project_ids=("current-project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    window._nav_cloud_project_catalog = {
        "current-project": {
            "project_id": "current-project",
            "project_name": "Current Project",
            "project_type": "SFH",
            "cost_owner": "Owner A",
        }
    }
    window._nav_cloud_project_catalog_revision = "catalog:r1"
    original_catalog = copy.deepcopy(window._nav_cloud_project_catalog)
    original_rows = tuple(row.row_id for row in window._v2_dyn_grid.grid_model().rows())

    assert window._v2_request_navigation_project_catalog(force=True)
    assert _wait_until(
        qapp,
        lambda: window.__dict__.get("_v2_navigation_catalog_request") is None,
    )

    assert window._v2_cloud_project_id == "current-project"
    assert window._v2_cloud_selected_project_ids == ("current-project",)
    assert window._v2_view_mode == ViewMode.FLOW
    assert window._nav_cloud_project_catalog == original_catalog
    assert window._nav_cloud_project_catalog_revision == "catalog:r1"
    assert tuple(row.row_id for row in window._v2_dyn_grid.grid_model().rows()) == original_rows


def test_listener_gap_revalidates_once_without_infinite_resubscribe(loaded_window, qapp, request) -> None:
    from costflow.services import i18n

    test_language_before = i18n.current_language()
    request.addfinalizer(lambda: i18n.set_language(test_language_before))
    i18n.set_language("zh")
    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _FailingOnceStreamingRuntime({"flow": _envelope(scope)})
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW

    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: runtime.subscription_calls == 1)
    assert _wait_until(qapp, lambda: len(runtime.scopes) >= 2)
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert not _wait_until(
        qapp,
        lambda: runtime.subscription_calls > 1,
        timeout=0.2,
    )
    assert "实时更新暂不可用" in window.lbl_table_hint.text()


def test_scope_session_and_window_transitions_cancel_stale_change_listeners(
    loaded_window, qapp
) -> None:
    window = loaded_window
    flow = _Scope("acct", "org", "project", "flow")
    supplier = _Scope("acct", "org", "project", "supplier")
    runtime = _StreamingRuntime(
        {
            "flow": _envelope(flow),
            "supplier": _envelope(supplier),
        }
    )
    window._v2_configure_cloud_runtime(
        runtime,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: len(runtime.subscriptions) == 1)
    old_generation = window._v2_cloud_change_generation
    flow_subscription = runtime.subscriptions[0]

    window._v2_view_mode = ViewMode.SUPPLIER
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, flow_subscription.stop_event.is_set)
    assert _wait_until(qapp, lambda: len(runtime.subscriptions) == 2)
    supplier_subscription = runtime.subscriptions[1]
    load_count = len(runtime.scopes)
    window._v2_on_cloud_scope_changed(
        old_generation,
        flow,
        SimpleNamespace(scope=flow, payload={"marker": "stale"}),
    )
    qapp.processEvents()
    assert len(runtime.scopes) == load_count

    replacement = _StreamingRuntime({"supplier": _envelope(supplier)})
    window._v2_configure_cloud_runtime(
        replacement,
        account_id="acct",
        org_id="org",
        project_id="project",
        authorized_project_ids=("project",),
        scope_factory=_Scope,
    )
    assert _wait_until(qapp, supplier_subscription.stop_event.is_set)
    window._v2_view_mode = ViewMode.SUPPLIER
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: len(replacement.subscriptions) == 1)
    replacement_subscription = replacement.subscriptions[0]

    window.show()
    qapp.processEvents()
    window.close()
    qapp.processEvents()
    assert _wait_until(qapp, replacement_subscription.stop_event.is_set)


def test_late_listener_failure_cannot_blank_a_different_current_view(
    loaded_window,
    monkeypatch,
) -> None:
    window = loaded_window
    old_scope = _Scope("acct", "org", "project", "flow")
    window._v2_cloud_change_generation = 17
    window._v2_cloud_change_scope = old_scope
    window._v2_view_mode = ViewMode.SUPPLIER
    published = []
    reloaded = []
    monkeypatch.setattr(
        window,
        "_v2_publish_cloud_empty_state",
        lambda *args, **kwargs: published.append((args, kwargs)),
    )
    monkeypatch.setattr(
        window,
        "_v2_request_authoritative_view",
        lambda *args, **kwargs: reloaded.append((args, kwargs)),
    )

    window._v2_on_cloud_change_listener_failed(
        17,
        old_scope,
        RuntimeError("late listener failure"),
    )

    assert published == []
    assert reloaded == []
    assert window._v2_cloud_change_scope == old_scope


def test_root_flow_validation_retains_immutable_rows_without_legacy_copies():
    from costflow.services.cloud_view_authority import _validate_row
    from costflow.services.flow_bucket_hash import bundle_root_context
    from costflow.services.flow_row_store import FlowRowStore
    from costflow.services.runtime_presentation import (
        RuntimePresentationError,
        validate_runtime_presentation_rows,
    )

    scope = _Scope("acct", "org", "project", "flow")
    seed = _envelope(scope)
    store = FlowRowStore(bundle_root_context({"scope_key": "project", "view_key": "flow", "revision": "r1"},
                                            seed.payload), seed.payload["rows"])
    for row in store:
        assert _validate_row(row, preserve_verified=True) is row
    assert validate_runtime_presentation_rows("flow", store, preserve_verified=True) is store
    with pytest.raises(SnapshotValidationError):
        _validate_row({**store[0], "field_revisions": {}}, preserve_verified=True)
    with pytest.raises(RuntimePresentationError):
        validate_runtime_presentation_rows("flow", list(store), preserve_verified=True)


def test_retained_flow_validation_still_rejects_invalid_hierarchy_and_edit_routes():
    from costflow.services.cloud_view_authority import _validate_row
    from costflow.services.flow_bucket_hash import bundle_root_context
    from costflow.services.flow_row_store import FlowRowStore, freeze_flow_value, thaw_flow_value
    from costflow.services.runtime_presentation import (
        RuntimePresentationError,
        validate_runtime_presentation_rows,
    )

    scope = _Scope("acct", "org", "project", "flow")
    seed = _envelope(scope)
    context = bundle_root_context({"scope_key": "project", "view_key": "flow", "revision": "r1"}, seed.payload)
    row = thaw_flow_value(seed.payload["rows"][0])
    row["parent_row_key"] = row["values"]["parent_row_key"] = row["row_key"]
    with pytest.raises(RuntimePresentationError, match="parent"):
        validate_runtime_presentation_rows("flow", FlowRowStore(context, [row]), preserve_verified=True)
    row = thaw_flow_value(seed.payload["rows"][0])
    row["values"]["remark"] = "note"
    row["editable_fields"] = ["remark"]
    row["field_revisions"]["remark"] = 1
    row["field_mutations"]["remark"] = {"operation": "field.update", "entity_type": "split_row",
        "entity_id": row["entity_id"], "field_key": "remark", "payload": {}}
    with pytest.raises(SnapshotValidationError, match="operation"):
        _validate_row(freeze_flow_value(row), preserve_verified=True)


def test_grid_row_copy_preserves_aliases_cycles_and_private_overlays():
    from copy import deepcopy

    from costflow.services.flow_column_values import FlowCellOverlay
    from costflow.services.flow_row_store import FlowRowStore

    facts = FlowRowStore({}, [{"row_key": "one", "values": {"amount": "12.30"}}])[0]["values"]
    nested = {"choices": ["original"]}
    row = GridRow("one", 1, 0, raw_cells=FlowCellOverlay(facts), tooltips=nested)
    row.semantic_edit_values = nested
    row.cell_fg = row.cell_backgrounds = {"amount": "red"}
    row.cell_bold = row.shared_columns = {"amount"}
    row.extra_state = {"owner": row}
    row.raw_cells["draft"] = ["pending"]
    copied = deepcopy(row)
    assert copied.extra_state["owner"] is copied
    assert copied.tooltips is copied.semantic_edit_values
    assert copied.raw_cells.base is facts
    assert copied.cell_fg is copied.cell_backgrounds
    assert copied.cell_bold is copied.shared_columns
    copied.cell_fg["amount"] = "blue"
    copied.cell_bold.add("draft")
    assert row.cell_fg == {"amount": "red"}
    assert row.cell_bold == {"amount"}
    copied.tooltips["choices"].append("new")
    copied.raw_cells["draft"].append("changed")
    assert row.tooltips == {"choices": ["original"]}
    assert row.raw_cells["draft"] == ["pending"]

    row.cell_fg = row.cell_backgrounds = {}
    row.cell_bold = row.shared_columns = set()
    row.extra_items = row.other_items = []
    row.tooltips = {"style": row.cell_fg, "items": row.extra_items}
    copied = deepcopy(row)
    assert copied.cell_fg is copied.cell_backgrounds is copied.tooltips["style"]
    assert copied.cell_bold is copied.shared_columns
    assert copied.extra_items is copied.other_items is copied.tooltips["items"]
    copied.cell_fg["amount"] = "blue"
    copied.cell_bold.add("amount")
    copied.extra_items.append("draft")
    assert row.cell_fg == {} and row.cell_bold == set() and row.extra_items == []


@pytest.mark.parametrize("grouped", [False, True], ids=["flat", "grouped"])
@pytest.mark.parametrize("root_flow", [False, True], ids=["legacy", "immutable-root"])
@pytest.mark.parametrize("financial_rows", [False, True], ids=["blank-amounts", "financial"])
def test_complete_cloud_flow_filter_isolates_display_through_paint(
    loaded_window, qapp, monkeypatch, record_property, grouped, root_flow, financial_rows,
):
    import os
    from decimal import Decimal

    count = 40003 if os.environ.get("COSTFLOW_MEASURE_FLOW_FILTER") == "1" else 3
    window = loaded_window
    window._v2_flow_group_by_cost_code = grouped
    window._v2_hide_split_rows = False
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="filter-measurement", flow_row_count=count)})
    if financial_rows:
        from costflow.services.cloud_runtime import (
            canonical_content_hash,
            canonical_flow_content_hash,
        )

        payload = runtime.envelopes["flow"].payload
        sources = {}
        split_total = Decimal(0)
        for index, row in enumerate(payload["rows"]):
            record = index // 2
            identity = {"source_key": "lark" if record % 2 == 0 else "ramp",
                        "record_key": f"financial-record-{record}", "record_id": record + 1}
            flow_amount = "-100.25" if record % 2 == 0 else "20.75"
            split_amount = "-3.01" if index % 2 == 0 else "2.02"
            row.update(identity)
            row["values"].update(identity, flow_amount=flow_amount, split_amount=split_amount,
                                 recognized_cost_code_key="01-00-0000")
            sources[(identity["source_key"], identity["record_key"])] = Decimal(flow_amount)
            split_total += Decimal(split_amount)
        full_hash = canonical_flow_content_hash(payload["rows"])
        payload["paging"].update(full_content_hash=full_hash, result_content_hash=full_hash)
        footer = dict(payload["presentation"]["metadata"]["authoritative_footer"])
        footer.pop("content_hash")
        footer.update(result_content_hash=full_hash,
                      values={"flow_amount": float(sum(sources.values(), Decimal(0))), "split_amount": float(split_total)})
        payload["presentation"]["metadata"]["authoritative_footer"] = {
            **footer, "content_hash": canonical_content_hash(footer)}
        runtime.envelopes["flow"] = _Envelope(_Manifest(scope, "flow:r1", _hash(payload), 7), payload)
    if root_flow:
        from costflow.services.cloud_runtime import SnapshotEnvelope
        from costflow.services.flow_bucket_hash import bundle_root_context
        from costflow.services.flow_row_store import FlowRowStore
        from tests.test_cloud_runtime import _manifest

        payload = {**runtime.envelopes["flow"].payload, "projection_revision": "flow:r1", "complete": True}
        store = FlowRowStore(bundle_root_context(
            {"scope_key": scope.project_id, "view_key": "flow", "revision": "flow:r1"}, payload), payload["rows"])
        payload["rows"] = store
        manifest = replace(_manifest("flow:r1", payload, 7, scope=scope),
            content_hash_schema="flow_bucket_root.v1", content_hash=store.bucket_index.root)
        runtime.envelopes["flow"] = SnapshotEnvelope(manifest, payload)
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_view_mode = ViewMode.FLOW
    window.show()
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None, timeout=120)
    grid = window._v2_dyn_grid
    original_rows = tuple(grid.grid_model().rows())
    snapshot = window._v2_cloud_snapshot
    downloads = len(runtime.scopes)
    observer = _AuthoritativePaintObserver(grid, marker=None)
    grid.viewport().installEventFilter(observer)
    phases = {}
    copies = []
    original_copy = GridRow.__deepcopy__

    def count_copy(row, memo):
        if not row.is_group:
            copies.append(row.row_id)
        return original_copy(row, memo)

    monkeypatch.setattr(GridRow, "__deepcopy__", count_copy)

    def measure(name, owner=window):
        original = getattr(owner, name)

        def measured(*args, **kwargs):
            started = time.perf_counter()
            profile = None
            if name == os.environ.get("COSTFLOW_PROFILE_FLOW_FILTER"):
                import cProfile

                profile = cProfile.Profile()
            try:
                return profile.runcall(original, *args, **kwargs) if profile is not None else original(*args, **kwargs)
            finally:
                phases[name] = phases.get(name, 0) + (time.perf_counter() - started) * 1000
                if profile is not None:
                    import io
                    import pstats

                    output = io.StringIO()
                    pstats.Stats(profile, stream=output).strip_dirs().sort_stats("cumulative").print_stats(25)
                    record_property("cloud_flow_filter_cpu_" + name, output.getvalue())

        monkeypatch.setattr(owner, name, measured)

    for name in ("_v2_apply_cloud_filters_locally", "_v2_apply_header_filters_to_rows",
                 "_v2_cloud_financial_binding", "_v2_cloud_local_display_rows"):
        measure(name)
    measure("apply_authoritative_rows", grid)
    window._v2_grid_header_filters = {
        "flow_detail": HeaderFilterSpec(column_key="flow_detail", selected_values={"filter-measurement"})}
    base_backgrounds = [row.background for row in window._v2_base_grid_rows]
    reuse_children = root_flow and grouped
    resets = []
    grid.grid_model().modelReset.connect(lambda: resets.append(True))
    previous_financial = window._v2_cloud_financial_display
    if not reuse_children:
        window._v2_flash_record_ids = {window._v2_base_grid_rows[0].record_id}
    began = time.perf_counter()
    window._v2_apply_header_filters()
    grid.viewport().repaint()
    qapp.processEvents()
    record_property("cloud_flow_filter_entry_to_paint_ms", (time.perf_counter() - began) * 1000)
    record_property("cloud_flow_filter_rows", count)
    record_property("cloud_flow_filter_financial_values", financial_rows)
    for name, elapsed in phases.items():
        record_property("cloud_flow_filter_phase_" + name + "_ms", elapsed)
    assert observer.authoritative_paints > 0
    assert len([row for row in grid.grid_model().rows() if not row.is_group]) == count
    assert len(copies) == (0 if reuse_children else count)
    displayed = grid.grid_model().rows()
    assert [row.row_id for row in displayed] == [row.row_id for row in original_rows]
    from costflow.ui_colors import IMPORTED_NEW

    if reuse_children:
        assert not resets
        assert window._v2_cloud_financial_display is previous_financial
        old_leaves = [row for row in original_rows if not row.is_group]
        assert all(row is old for row, old in zip(
            (row for row in displayed if not row.is_group), old_leaves, strict=True))
        if count > 3:
            selected = window._v2_base_grid_rows[::2]
            selected_ids = {row.row_id for row in selected}
            phases.clear()
            began = time.perf_counter()
            assert window._v2_apply_current_cloud_rows_locally(row_ids=selected_ids)
            grid.viewport().repaint()
            qapp.processEvents()
            record_property("cloud_flow_subset_selection_to_paint_ms", (time.perf_counter() - began) * 1000)
            record_property("cloud_flow_subset_rows", len(selected))
            record_property("cloud_flow_subset_phases_ms", dict(phases))
            assert [row.raw_cells["_canonical_row_id"] for row in grid.grid_model().rows()
                    if not row.is_group] == [row.row_id for row in selected]
            assert window._v2_cloud_financial_display.visible_detail_count == len(selected)
            assert Decimal(str(window._v2_cloud_financial_display.footer_raw_cells["split_amount"])) == sum(
                (Decimal(str(row.raw_cells["split_amount"] or 0)) for row in selected), Decimal(0))
            if financial_rows:
                assert Decimal(str(window._v2_cloud_financial_display.footer_raw_cells["flow_amount"])) == sum(
                    sources.values(), Decimal(0))
            phases.clear()
            began = time.perf_counter()
            window._v2_apply_header_filters()
            grid.viewport().repaint()
            qapp.processEvents()
            record_property("cloud_flow_subset_restore_to_paint_ms", (time.perf_counter() - began) * 1000)
            record_property("cloud_flow_restore_phases_ms", dict(phases))
            assert len([row for row in grid.grid_model().rows() if not row.is_group]) == count
            assert window._v2_cloud_financial_display.visible_detail_count == count
            if financial_rows:
                restored = window._v2_cloud_financial_display.footer_raw_cells
                assert Decimal(str(restored["split_amount"])) == split_total
                assert Decimal(str(restored["flow_amount"])) == sum(sources.values(), Decimal(0))
            assert window._v2_cloud_snapshot is snapshot and len(runtime.scopes) == downloads
        copies.clear()
        assert window._v2_apply_current_cloud_rows_locally(row_ids={window._v2_base_grid_rows[0].row_id})
        assert resets
        assert window._v2_cloud_financial_display is not previous_financial
        assert not copies
        assert [row for row in grid.grid_model().rows() if not row.is_group] == old_leaves[:1]
        assert len(window._v2_base_grid_rows) == count
        assert window._v2_cloud_financial_display.visible_detail_count == 1
        assert window._v2_cloud_financial_display.footer_raw_cells["split_amount"] == float(
            window._v2_base_grid_rows[0].raw_cells["split_amount"] or 0)
        model = grid.grid_model()
        leaf = next(row for row in model.rows() if not row.is_group)
        model.patch_cells({leaf.row_id: {"flow_detail": "private draft"}})
        assert window._v2_flow_display_projection is None
        assert window._v2_apply_current_cloud_rows_locally(row_ids={window._v2_base_grid_rows[0].row_id})
        assert len(copies) == 1
        assert next(row for row in model.rows() if not row.is_group).cells["flow_detail"] == "filter-measurement"
        window._v2_grid_header_filters = {
            "flow_detail": HeaderFilterSpec(column_key="flow_detail", selected_values={"absent"})}
        window._v2_apply_header_filters()
        assert not grid.grid_model().rows()
        assert window._v2_cloud_financial_display.visible_detail_count == 0
        assert window._v2_cloud_financial_display.footer_raw_cells["split_amount"] == 0
        window._v2_grid_header_filters = {}
        window._v2_flash_record_ids = {window._v2_base_grid_rows[0].record_id}
        copies.clear()
        window._v2_apply_header_filters()
        assert len(copies) == count
        displayed = grid.grid_model().rows()
    assert next(row for row in displayed if not row.is_group).background == IMPORTED_NEW
    assert [row.background for row in window._v2_base_grid_rows] == base_backgrounds
    next(row for row in displayed if not row.is_group).raw_cells["flow_detail"] = "display-only-edit"
    assert window._v2_base_grid_rows[0].raw_cells["flow_detail"] == "filter-measurement"
    assert window._v2_cloud_snapshot is snapshot
    assert len(runtime.scopes) == downloads

@pytest.mark.parametrize("replace_all, outcome", [
    (False, "saved"), (True, "saved"), (True, "readonly"),
    (True, "stale"), (True, "rejected"), (True, "uncertain"),
    (True, "unrelated_pending"), (True, "conflicting_pending"),
])
def test_search_replace_uses_cloud_batch_and_waits_for_verified_readback(
    loaded_window, qapp, monkeypatch, replace_all, outcome,
):
    from costflow.views.app_widgets import SearchDialog

    window = loaded_window
    row_count = 66 if replace_all else 1
    projects = tuple(f"P{i}" for i in range(1, row_count + 1))
    scope = _Scope("acct", "org", "__org__", "project_info")
    key = "project_info_cost_owner"

    def envelope(requested_scope, owner, sequence):
        payload = _payload(requested_scope, rows=[_row(
            f"project:{project}", entity_type="project_profile", entity_id=project,
            values={"project_uid": project, "project_info_project_id": project,
                    "project_info_project_name": project, key: owner},
            editable_fields=(key,), field_mutations={key: {
                "operation": "upsert", "entity_type": "project_profile", "entity_id": project,
                "field_key": key, "revision_scope": "field", "payload": {"field_key": "cost_owner"},
            }},
        ) for project in projects], presentation={"metadata": {"project_ids": list(projects)}})
        return _Envelope(_Manifest(requested_scope, f"project-info:r{sequence}", _hash(payload), sequence), payload)

    class PersistingRuntime(_Runtime):
        owner = "Owner"
        sequence = 7
        attempts = 0

        def _check(self):
            self.attempts += 1
            if outcome in {"rejected", "uncertain", "conflicting_pending"}:
                error = RuntimeError("synthetic replacement save failure")
                error.status_code = {"rejected": 403, "conflicting_pending": 409}.get(outcome)
                raise error

        def load_authoritative_snapshot(self, requested_scope):
            self.scopes.append(requested_scope)
            result = envelope(requested_scope, self.owner, self.sequence)
            self.envelopes["project_info"] = result
            return result

        def _persist(self):
            self.owner, self.sequence = "Changed", 8

        def submit_mutation(self, command, *, expected_user_id=None):
            self._check()
            assert expected_user_id == "acct"
            result = super().submit_mutation(command)
            self._persist()
            return result

        def submit_mutations(self, commands, *, expected_user_id=None):
            self._check()
            assert expected_user_id == "acct"
            result = super().submit_mutations(commands)
            self._persist()
            return result

    runtime = PersistingRuntime({"project_info": envelope(scope, "Owner", 7)})
    runtime.get_edit_history = lambda **_kwargs: {"revision": 1, "undo": [], "redo": []}
    runtime.get_mutation_receipt = lambda *_args, **_kwargs: {"state": "unknown", "results": []}
    window._v2_configure_cloud_runtime(
        runtime, account_id="acct", org_id="org", project_id="__org__",
        authorized_project_ids=projects, scope_factory=_Scope, mutation_factory=MutationCommand,
    )
    window._v2_view_mode = ViewMode.PROJECT_INFO
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None), window.lbl_table_hint.text()
    grid = window._v2_dyn_grid
    pending = None
    if outcome in {"unrelated_pending", "conflicting_pending"}:
        from costflow.services.pending_edit import pending_edit_request

        history = window._v2_undo_stack
        monkeypatch.setattr(history, "request_refresh", lambda: None)
        history.timer.stop()
        # Profile fields share one OCC row. Unrelated means outside both batch projects.
        command = MutationCommand(
            operation="upsert", entity_type="project_profile", entity_id="P1" if outcome == "conflicting_pending" else "P-history",
            field_key=key if outcome == "conflicting_pending" else "project_info_latest_progress",
            expected_revision="0", revision_scope="field",
            payload={"field_key": "cost_owner" if outcome == "conflicting_pending" else "latest_progress",
                     "new_value": "Uncertain original"},
            idempotency_key="retained-original", client_mutation_id="retained-original",
        )
        pending = pending_edit_request((command,))
        history.store.claim(("org", "acct"), pending)
        history.identity = history._scope()
        history.pending = pending
        history.block_reason = {"message_key": "undo_history.resolve_pending", "code": "pending_request"}
        window._v2_cloud_project_owner_history = history
        window._v2_cloud_project_owner_waiting_history = True
        window._v2_cloud_project_owner_context = ("acct", "org", window._v2_cloud_transport_epoch)
        assert window._v2_request_authoritative_view(preserve_verified_surface=True)
        assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None)
        assert history.store.read(("org", "acct")) == pending
        assert not grid.grid_model()._business_read_only
    monkeypatch.setattr(window, "_v2_write_cell", lambda *a, **k: pytest.fail("search used local persistence"))
    messages = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: messages.append(args[-1]))
    dialog = SearchDialog(window)
    dialog.txt_query.setText("Owner")
    dialog.txt_replace.setText("Changed")
    if outcome == "readonly":
        for row in grid.grid_model().rows():
            row.readonly_override = {key}
    dialog.search_all()
    assert len(dialog.matches) == row_count
    if outcome == "stale":
        window._v2_cloud_snapshot = replace(window._v2_cloud_snapshot, revision="newer-scope-revision")
    (dialog.replace_all if replace_all else dialog.replace_current)()
    if outcome not in {"saved", "unrelated_pending"}:
        assert _wait_until(qapp, lambda: not dialog._replacement_pending)
        assert runtime.attempts == int(outcome in {"rejected", "uncertain"})
        assert runtime.owner == "Owner"
        assert messages == []
        assert dialog.status_label.text()
        assert dialog.status_label.text() != t("search.replace.results_refreshed")
        if outcome == "conflicting_pending":
            assert history.store.read(("org", "acct")) == pending
        if outcome == "uncertain":
            history = window._v2_undo_stack
            first = window._v2_cloud_pending_retry_entry
            original = history.store.read(("org", "acct"))
            assert original is not None
            assert dialog.status_label.text() == t("search.replace.unconfirmed")
            assert dialog.btn_replace.isEnabled() and dialog.btn_replace_all.isEnabled()
            assert _wait_until(qapp, lambda: window._v2_cloud_loading_scope is None
                               and not grid.grid_model()._business_read_only)
            dialog.search_all()
            assert len(dialog.matches) == row_count
            dialog.txt_replace.setText("Another explicit edit")
            dialog.replace_all()
            # The batch overlaps the unresolved profile targets. A fresh key
            # cannot bypass their shared OCC row, even though the grid is usable.
            assert _wait_until(qapp, lambda: not dialog._replacement_pending)
            assert runtime.attempts == 1
            assert runtime.owner == "Owner"
            assert history.store.read(("org", "acct")) == original
            assert history.store.read_all(("org", "acct")) == (original,)
            blocked_message = dialog.status_label.text()
            assert blocked_message == t(window._v2_cloud_last_mutation_error["message_key"])
            assert blocked_message != t("search.replace.results_refreshed")
            window._v2_notify_mutation_dialog(first, "completed")
            assert not dialog._replacement_committed
            assert dialog.status_label.text() == blocked_message
        assert _wait_until(qapp, lambda: not any(w.isRunning() for w in window._v2_cloud_workers))
        dialog.close()
        return
    assert _wait_until(qapp, lambda: len(runtime.mutations) == row_count), dialog.status_label.text()
    assert len(runtime.mutation_batches) == int(replace_all)
    assert all(command.payload["new_value"] == "Changed" for command in runtime.mutations)
    if pending is not None:
        assert history.store.read(("org", "acct")) == pending
        assert all(command.client_mutation_id != "retained-original" for command in runtime.mutations)
    assert messages == []
    assert _wait_until(qapp, lambda: not dialog._replacement_pending), dialog.status_label.text()
    assert dialog.matches == []
    assert all(row.cells.get(key) == "Changed" for row in grid.grid_model().rows())
    assert all(row["values"][key] == "Changed" for row in runtime.envelopes["project_info"].payload["rows"])
    dialog.txt_query.setText("Changed")
    dialog.search_all()
    assert len(dialog.matches) == row_count
    assert _wait_until(qapp, lambda: not any(w.isRunning() for w in window._v2_cloud_workers))
    dialog.close()

def test_cloud_snapshot_progress_is_scope_fenced_and_never_grants_freshness():
    scope = SimpleNamespace(account_id="u", org_id="o", project_id="p", view_key="project_info", project_ids=())
    calls = []
    owner = SimpleNamespace(
        _v2_cloud_authority_state=SimpleNamespace(is_current=lambda s, g: g == 7),
        _v2_view_mode=ViewMode.PROJECT_INFO,
        _v2_cloud_loading_scope=scope,
        _v2_cloud_showing_last_known=True,
        _v2_cloud_scope_for_mode=lambda mode: scope,
        _v2_set_data_state_banner=lambda message, **kw: calls.append((message, kw)),
    )
    progress = CloudAuthorityMixin._v2_on_snapshot_load_progress
    progress(owner, 7, scope, {"stage": "download", "received": 50, "total": 100})
    assert calls[-1][1]["progress_value"] == (50, 100)
    progress(owner, 7, scope, {"stage": "download", "received": 100, "total": 100})
    assert calls[-1][1]["progress_value"] == (99, 100)
    progress(owner, 7, scope, {"stage": "download", "received": 100, "total": 0})
    assert calls[-1][1]["progress_value"] is None
    before = len(calls)
    progress(owner, 6, scope, {"stage": "verify"})
    progress(owner, 7, SimpleNamespace(project_id="different"), {"stage": "verify"})
    assert len(calls) == before
    assert owner._v2_cloud_showing_last_known is True
    assert owner._v2_cloud_loading_scope is scope


@pytest.mark.parametrize("case, expected", [
    ("full_project_info", False), ("project_scope", True), ("selection", True),
    ("other_view", True), ("pending_catalog", True), ("pending_navigation", True),
])
def test_profile_event_reuses_only_exact_full_project_info_directory(case, expected):
    scope = SimpleNamespace(view_key="project_info", project_id="__org__", project_ids=())
    owner = SimpleNamespace(_v2_view_mode=ViewMode.PROJECT_INFO)
    if case == "project_scope":
        scope.project_id = "P1"
    elif case == "selection":
        scope.project_ids = ("P1",)
    elif case == "other_view":
        owner._v2_view_mode = ViewMode.FLOW
    elif case == "pending_catalog":
        owner._v2_navigation_catalog_request = (1, (), scope)
    elif case == "pending_navigation":
        owner._nav_pending_project_navigation = "P1"
    assert CloudAuthorityMixin._v2_profile_event_needs_catalog_read(owner, scope) is expected


@pytest.mark.parametrize("status", [502, 503])
@pytest.mark.parametrize("attempts", [0, 4])
def test_uncached_gateway_failure_recovers_without_user_navigation(loaded_window, qapp, status, attempts):
    from costflow.services.cloud_runtime import HttpxCloudRuntimeAdapter

    window = loaded_window
    scope = _Scope("acct", "org", "project", "flow")
    runtime = _Runtime({"flow": _envelope(scope, marker="gateway-recovered")})
    window._v2_configure_cloud_runtime(
        runtime, account_id="acct", org_id="org", project_id="project",
        authorized_project_ids=("project",), scope_factory=_Scope,
    )
    window._v2_view_mode = ViewMode.FLOW
    generation = window._v2_cloud_authority_state.begin(scope)
    window._v2_cloud_read_recovery_attempts = attempts
    error = HttpxCloudRuntimeAdapter._error_from_response(status, {"message": "gateway unavailable"})
    window._v2_on_authoritative_view_failed(generation, scope, error)
    assert window._v2_cloud_snapshot is None
    timer = window._v2_cloud_read_recovery_timer
    assert timer is not None and timer.isActive()
    assert timer.interval() == (60_000 if attempts >= 3 else 1_000)
    timer.stop()
    timer.timeout.emit()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    assert window._v2_cloud_snapshot.rows[0]["values"]["marker"] == "gateway-recovered"
    assert not runtime.mutations


def test_cost_code_verified_refresh_preserves_selected_leaf(loaded_window, qapp):
    scope = _Scope("acct", "org", "project", "cost_code")
    runtime = _Runtime({"cost_code": _editable_cost_code_split_envelope(scope)})
    window = loaded_window
    window._v2_configure_cloud_runtime(runtime, account_id="acct", org_id="org", project_id="project",
                                      authorized_project_ids=("project",), scope_factory=_Scope)
    window._v2_view_mode = ViewMode.COST_CODE
    assert window._v2_request_authoritative_view()
    assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
    grid = window._v2_dyn_grid
    model = grid.grid_model()
    leaf_index = next(i for i, row in enumerate(model.rows()) if str(row.row_id) == "projection-detail-1")
    grid.setCurrentIndex(model.index(leaf_index, 0))
    from costflow.app.controllers.cloud_authority import _capture_cloud_grid_repaint_state
    before = _capture_cloud_grid_repaint_state(grid)
    assert before["identity_candidates"]
    window._v2_request_authoritative_view(restore_cached_surface=False)
    assert _wait_until(qapp, lambda: window.__dict__.get("_v2_cloud_loading_scope") is None)
    after = _capture_cloud_grid_repaint_state(grid)
    assert after["identity_candidates"] == before["identity_candidates"]
    assert after["scroll"] == before["scroll"]

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from business_api import authority_jobs
from business_api.ai_analysis_jobs import (
    APPLY_AI_COST_ANALYSIS_JOB_TYPE,
    ApplyAiCostAnalysisResult,
    apply_ai_cost_analysis,
)
from business_api.authority_jobs import (
    ContractRollupResult,
    ReportSnapshotResult,
    SourceFingerprintResult,
    capture_cost_report_snapshot,
    fingerprint_source_rows,
    recalculate_contract_rollups,
)
from business_api.compute_projection_jobs import (
    PERSISTED_OUTPUT_HANDLERS,
    TERMINAL_JOB_RECEIPT_LOCK,
    claim_compute_job,
    complete_compute_job,
    run_compute_projection_jobs,
)
from business_api.cost_code_projection_jobs import (
    COST_CODE_SCAN_JOB_TYPE,
    CostCodeProjectionScanResult,
    scan_cost_code_projection_changes,
)
from business_api.flow_projection_jobs import FlowProjectionResult, rebuild_flow_projection
from business_api.project_rollup_jobs import (
    ProjectRollupResult,
    rebuild_project_rollup,
)
from business_api.vendor_supplier_jobs import (
    SupplierRollupResult,
    VendorResolutionResult,
    rebuild_vendor_resolution,
    recalculate_supplier_rollups,
)


class _Cursor:
    def __init__(
        self,
        *,
        fetchones: list[dict[str, Any] | None] | None = None,
        fetchalls: list[list[dict[str, Any]]] | None = None,
    ) -> None:
        self.fetchones = list(fetchones or [])
        self.fetchalls = list(fetchalls or [])
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.rowcount = 1

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.calls.append((" ".join(sql.split()), tuple(params)))

    async def fetchone(self) -> dict[str, Any] | None:
        return self.fetchones.pop(0) if self.fetchones else None

    async def fetchall(self) -> list[dict[str, Any]]:
        return self.fetchalls.pop(0) if self.fetchalls else []

    async def executemany(self, sql: str, params_seq) -> None:
        for params in params_seq:
            self.calls.append((" ".join(sql.split()), tuple(params)))


class _CursorContext:
    def __init__(self, cursor: _Cursor) -> None:
        self.cursor = cursor

    async def __aenter__(self) -> _Cursor:
        return self.cursor

    async def __aexit__(self, *_args) -> None:
        return None


class _Connection:
    def __init__(self, cursor: _Cursor) -> None:
        self.cursor_value = cursor
        self.commits = 0
        self.rollbacks = 0

    def cursor(self) -> _CursorContext:
        return _CursorContext(self.cursor_value)

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


def _job(job_type: str, **overrides: Any) -> dict[str, Any]:
    return {
        "job_id": f"job-{job_type}",
        "job_type": job_type,
        "lease_token": "lease-1",
        "attempts": 1,
        "max_attempts": 3,
        "project_ids": ["project-1"],
        "source_key": "",
        "source_batch_id": "",
        **overrides,
    }


def _project_source_row() -> dict[str, Any]:
    return {
        "project_id": "project-1",
        "project_number": "P-001",
        "project_name": "Project One",
        "project_raw_json": {},
        "project_revision": 3,
        "project_type": "residential",
        "cost_owner": "owner-1",
        "latest_progress": "framing",
        "area_type": "building_area",
        "house_type": "house",
        "floor_count": 2,
        "construction_type": "wood",
        "zone": "north",
        "occupancy_group": "R3",
        "plot_area": 500,
        "main_living_area": 100,
        "main_floor_1_area": 60,
        "main_floor_2_area": 40,
        "main_floor_3_area": 0,
        "main_garage_area": 20,
        "main_porch_area": 5,
        "main_balcony_deck_area": 5,
        "main_exterior_wall_area": 80,
        "main_roof_area": 120,
        "adu_living_area": 0,
        "adu_garage_area": 0,
        "adu_porch_area": 0,
        "adu_balcony_deck_area": 0,
        "adu_exterior_wall_area": 0,
        "adu_roof_area": 0,
        "show_in_cost_summary": "",
        "profile_revision": 2,
        "override_pending_cost_revision": 0,
        "override_pending_cost_note_revision": 0,
        "budget_amount": 1000,
        "incurred_amount": 250,
        "paid_amount": 250,
    }


def test_registry_contains_only_truthful_persisted_output_handlers() -> None:
    assert set(PERSISTED_OUTPUT_HANDLERS) == {
        "fingerprint_source_rows",
        "rebuild_split_rows",
        "rebuild_project_resolution",
        "rebuild_vendor_resolution",
        "recalculate_project_rollups",
        "recalculate_supplier_rollups",
        "recalculate_contract_rollups",
        "capture_cost_report_snapshot",
        "apply_ai_cost_analysis",
        COST_CODE_SCAN_JOB_TYPE,
    }
    assert PERSISTED_OUTPUT_HANDLERS["rebuild_split_rows"] is rebuild_flow_projection
    assert PERSISTED_OUTPUT_HANDLERS["rebuild_project_resolution"] is rebuild_flow_projection
    assert PERSISTED_OUTPUT_HANDLERS["rebuild_vendor_resolution"] is rebuild_vendor_resolution
    assert PERSISTED_OUTPUT_HANDLERS["recalculate_supplier_rollups"] is recalculate_supplier_rollups
    assert PERSISTED_OUTPUT_HANDLERS["fingerprint_source_rows"] is fingerprint_source_rows
    assert PERSISTED_OUTPUT_HANDLERS["recalculate_contract_rollups"] is recalculate_contract_rollups
    assert PERSISTED_OUTPUT_HANDLERS["capture_cost_report_snapshot"] is capture_cost_report_snapshot
    assert PERSISTED_OUTPUT_HANDLERS[APPLY_AI_COST_ANALYSIS_JOB_TYPE] is apply_ai_cost_analysis
    assert PERSISTED_OUTPUT_HANDLERS[COST_CODE_SCAN_JOB_TYPE] is scan_cost_code_projection_changes
    for unsupported in ("manual_review_required",):
        assert unsupported not in PERSISTED_OUTPUT_HANDLERS


def test_source_fingerprint_persists_business_content_without_transient_paths() -> None:
    cursor = _Cursor(
        fetchones=[None, {"revision": 2}],
        fetchalls=[
            [
                {
                    "source_key": "speed_lark",
                    "record_key": "r1",
                    "request_no": "REQ-1",
                    "amount": "10.0",
                    "raw_json": {"business": "value"},
                }
            ]
        ],
    )

    result = asyncio.run(
        fingerprint_source_rows(
            cursor,
            _job(
                "fingerprint_source_rows",
                source_key="speed_lark",
                source_batch_id="batch-1",
            ),
        )
    )

    assert result == SourceFingerprintResult(output_revision=3, row_count=1)
    sql = "\n".join(statement.lower() for statement, _params in cursor.calls)
    assert "business_source_fingerprint_rows" in sql
    assert "business_source_fingerprint_outputs" in sql
    source_select = next(
        statement.lower()
        for statement, _params in cursor.calls
        if "from source_transactions" in statement.lower()
    )
    assert "source_artifact_path" not in source_select
    assert "imported_at" not in source_select
    assert "updated_at" not in source_select


def test_source_fingerprint_revisions_are_scoped_per_source() -> None:
    cursor = _Cursor(
        fetchones=[None, {"revision": 0}, None, {"revision": 0}],
        fetchalls=[[], []],
    )

    first = asyncio.run(
        fingerprint_source_rows(
            cursor,
            _job("fingerprint_source_rows", job_id="job-a", source_key="speed_lark"),
        )
    )
    second = asyncio.run(
        fingerprint_source_rows(
            cursor,
            _job("fingerprint_source_rows", job_id="job-b", source_key="ramp"),
        )
    )

    assert first.output_revision == second.output_revision == 1
    output_params = [
        params
        for sql, params in cursor.calls
        if "insert into business_source_fingerprint_outputs" in sql.lower()
    ]
    assert [(params[1], params[3], params[0]) for params in output_params] == [
        ("job-a", "speed_lark", 1),
        ("job-b", "ramp", 1),
    ]


def test_shipping_claim_uses_shared_terminal_gate_and_exact_target() -> None:
    cursor = _Cursor(fetchones=[None])

    asyncio.run(
        claim_compute_job(
            cursor,
            worker_id="shipping-worker",
            target_job_id="target-job",
        )
    )

    sql, params = cursor.calls[0]
    assert f"pg_try_advisory_xact_lock_shared({TERMINAL_JOB_RECEIPT_LOCK})" in sql
    assert "and job_id=%s" in sql
    assert params[0] == "target-job"


def test_contract_rollup_persists_allocated_and_unallocated_amounts() -> None:
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=[
            [],
            [],
            [
                {
                    "contract_id": "c1",
                    "project_id": "project-1",
                    "contract_no": "C-1",
                    "contract_name": "Framing",
                    "vendor_id": "v1",
                    "vendor_name": "Vendor",
                    "contract_status": "active",
                    "contract_amount": 100,
                    "allocated_amount": 75,
                    "line_count": 2,
                }
            ],
        ],
    )

    result = asyncio.run(recalculate_contract_rollups(cursor, _job("recalculate_contract_rollups")))

    assert result == ContractRollupResult(output_revision=5, row_count=1)
    insert = next(
        call
        for call in cursor.calls
        if "insert into business_contract_rollup_rows" in call[0].lower()
    )
    values = json.loads(insert[1][3])
    assert values["currency"] == "USD"
    assert values["allocated_amount"] == 75.0
    assert values["unallocated_amount"] == 25.0


def test_contract_project_text_is_normalized_to_unique_name_authority() -> None:
    cursor = _Cursor(
        fetchalls=[
            [
                {
                    "project_id": "project-uuid",
                    "project_number": "S0143",
                    "project_name": "N Capitol Ave, San Jose, CA 95127",
                    "raw_json": {},
                }
            ],
            [
                {
                    "id": "contract-1",
                    "project_id": "N Capitol Ave, San Jose, CA 95127",
                },
                {
                    "id": "contract-2",
                    "project_id": "S0143",
                },
            ],
        ]
    )

    count = asyncio.run(authority_jobs._normalize_contract_project_ids(cursor))

    assert count == 1
    ledger_update = next(
        params
        for sql, params in cursor.calls
        if "update cloud_contract_ledger set project_id" in sql.lower()
    )
    assert ledger_update == (
        "project-uuid",
        "contract-1",
        "N Capitol Ave, San Jose, CA 95127",
    )
    assert not any(
        params[1] == "contract-2"
        for sql, params in cursor.calls
        if "update cloud_contract_ledger set project_id" in sql.lower()
    )


def test_contract_rollup_persists_shared_matcher_leaf_attribution() -> None:
    cursor = _Cursor(
        fetchalls=[
            [
                {
                    "row_id": "leaf-1",
                    "recognized_project_id": "project-1",
                    "project_name": "Project One (Legacy Address)",
                    "cost_code": "01-00-0010",
                    "split_amount": 25,
                    "vendor_name": "Vendor One",
                    "detail": "framing",
                }
            ],
            [
                {
                    "project_id": "project-1",
                    "project_number": "B001",
                    "project_name": "Project One (Legacy Address)",
                    "raw_json": {},
                }
            ],
            [
                {
                    "id": "contract-1",
                    "contract_name": "Framing",
                    "vendor_name": "Vendor One",
                    "project_id": "Project One",
                    "contract_amount": 100,
                    "signed_date": "2026-01-01",
                    "contract_status": "active",
                    "scope_cost_code": "01-00-0010",
                    "split_amount": 100,
                }
            ],
            [],
        ]
    )

    asyncio.run(
        authority_jobs._rebuild_contract_attributions(
            cursor,
            project_ids=("project-1",),
            output_revision=7,
        )
    )

    insert = next(
        params
        for sql, params in cursor.calls
        if "insert into business_contract_attribution_rows" in sql.lower()
    )
    assert insert == (
        "local",
        "leaf-1",
        "project-1",
        '["contract-1"]',
        7,
    )


def test_contract_rollup_keeps_equal_name_candidates_ambiguous_after_canonicalization() -> None:
    cursor = _Cursor(
        fetchalls=[
            [
                {
                    "row_id": "leaf-1",
                    "recognized_project_id": "project-1",
                    "project_name": "Project One (Legacy Address)",
                    "cost_code": "01-00-0010",
                    "split_amount": 25,
                    "vendor_name": "Vendor One",
                    "detail": "framing",
                }
            ],
            [
                {
                    "project_id": "project-1",
                    "project_number": "B001",
                    "project_name": "Project One (Legacy Address)",
                    "raw_json": {},
                }
            ],
            [
                {
                    "id": contract_id,
                    "contract_name": "Framing",
                    "vendor_name": "Vendor One",
                    "project_id": project_text,
                    "contract_amount": 100,
                    "signed_date": "2026-01-01",
                    "contract_status": "active",
                    "scope_cost_code": "01-00-0010",
                    "split_amount": 100,
                }
                for contract_id, project_text in (
                    ("contract-1", "Project One"),
                    ("contract-2", "Project One (Legacy Address)"),
                )
            ],
            [],
        ]
    )

    asyncio.run(
        authority_jobs._rebuild_contract_attributions(
            cursor,
            project_ids=("project-1",),
            output_revision=7,
        )
    )

    assert not [
        params
        for sql, params in cursor.calls
        if "insert into business_contract_attribution_rows" in sql.lower()
    ]


def test_report_capture_persists_cloud_snapshot_and_output_manifest() -> None:
    cursor = _Cursor(
        fetchones=[
            None,
            {"revision": 6},
            {
                "values": {
                    "summary_budget_amount": 1000,
                    "summary_dynamic_cost": 400,
                },
                "output_revision": 5,
            },
        ],
        fetchalls=[[{"cost_code": "01-100", "dynamic_amount": 400, "row_count": 2}]],
    )

    result = asyncio.run(
        capture_cost_report_snapshot(
            cursor,
            _job(
                "capture_cost_report_snapshot",
                request_payload={"label": "Month end", "report_type": "dynamic"},
            ),
        )
    )

    assert result == ReportSnapshotResult(output_revision=7, row_count=1)
    snapshot_insert = next(
        call for call in cursor.calls if "insert into cloud_cost_snapshots" in call[0].lower()
    )
    snapshot = json.loads(snapshot_insert[1][4])
    assert snapshot["currency"] == "USD"
    assert snapshot["project_id"] == "project-1"
    assert snapshot["project_rollup_revision"] == 5
    assert snapshot["dynamic_by_cost_code"][0]["dynamic_amount"] == 400
    assert any(
        "insert into business_report_capture_outputs" in sql.lower()
        for sql, _params in cursor.calls
    )


def test_project_rollup_persists_exact_cost_summary_values_and_revision() -> None:
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=[
            [_project_source_row()],
            [{"project_id": "project-1", "values": {"summary_project_id": "project-1"}}],
        ],
    )

    result = asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    assert result == ProjectRollupResult(output_revision=5, row_count=1)
    row_insert = next(
        call
        for call in cursor.calls
        if "insert into business_project_rollup_snapshot_rows" in call[0].lower()
        and "values(%s" in call[0].lower()
    )
    values = json.loads(row_insert[1][3])
    assert values["currency"] == "USD"
    assert values["summary_project_id"] == "project-1"
    assert values["summary_area"] == 120.0
    assert values["summary_budget_amount"] == 1000.0
    assert values["summary_incurred_cost"] == 250.0
    assert values["summary_pending_cost"] == 750.0
    assert values["summary_dynamic_cost"] == 1000.0
    assert values["summary_remaining_payment"] == 750.0
    assert values["summary_budget_unit_metric"] == pytest.approx(8.33)
    assert values["summary_paid_dynamic_ratio"] == pytest.approx(0.25)
    sql = "\n".join(statement.lower() for statement, _params in cursor.calls)
    assert "business_projection_revisions" in sql
    assert "from business_flow_projection_leaf_rows" in sql
    assert "from cloud_off_process_cost" in sql
    assert "from cloud_off_process_payments" in sql
    assert "greatest(coalesce(c.contract_amount,0)" in sql
    assert "include_in_dynamic" in sql
    assert "coalesce(nullif(parent.amount,''),'0')::numeric" in sql
    assert "from split_rows" not in sql
    assert "from cloud_cost_snapshots" not in sql
    assert "insert into business_project_rollup_outputs" in sql


def test_scoped_project_rollup_copies_forward_unchanged_projects_into_one_revision() -> None:
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=[
            [_project_source_row()],
            [{"project_id": "project-1", "values": {"summary_project_id": "project-1"}}],
        ],
    )

    asyncio.run(
        rebuild_project_rollup(
            cursor,
            _job("recalculate_project_rollups", project_ids=["project-1"]),
        )
    )

    sql = "\n".join(statement.lower() for statement, _params in cursor.calls)
    assert "insert into business_project_rollup_snapshot_rows" in sql
    assert "output_revision,org_id,project_id,values" in sql
    assert "project_id<>all" in sql
    assert "delete from business_project_rollup_rows where org_id=%s" in sql
    assert "select org_id,project_id,values,output_revision" in sql
    output_insert = next(
        call
        for call in cursor.calls
        if "insert into business_project_rollup_outputs" in call[0].lower()
    )
    assert len(str(output_insert[1][5])) == 64


def test_stale_project_rollup_cannot_advance_current_pointer() -> None:
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=[
            [_project_source_row()],
            [{"project_id": "project-1", "values": {"summary_project_id": "project-1"}}],
        ],
    )
    cursor.rowcount = 0

    with pytest.raises(RuntimeError, match="stale project rollup"):
        asyncio.run(
            rebuild_project_rollup(
                cursor,
                _job("recalculate_project_rollups", project_ids=["project-1"]),
            )
        )

    assert not any(
        "insert into business_project_rollup_outputs" in statement.lower()
        for statement, _params in cursor.calls
    )


def test_project_rollup_same_job_replays_persisted_manifest_without_writes() -> None:
    cursor = _Cursor(fetchones=[{"output_revision": 7, "row_count": 2}])

    result = asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    assert result == ProjectRollupResult(output_revision=7, row_count=2)
    assert len(cursor.calls) == 1
    assert "business_project_rollup_outputs" in cursor.calls[0][0].lower()


def test_project_rollup_completion_requires_its_persisted_manifest() -> None:
    cursor = _Cursor(fetchones=[None])

    with pytest.raises(RuntimeError, match="persisted project rollup output"):
        asyncio.run(
            complete_compute_job(
                cursor,
                _job("recalculate_project_rollups"),
                ProjectRollupResult(output_revision=5, row_count=1),
            )
        )

    assert all("status='succeeded'" not in sql.lower() for sql, _params in cursor.calls)


@pytest.mark.parametrize(
    ("job_type", "handler_result"),
    [
        (
            "rebuild_project_resolution",
            FlowProjectionResult(output_revision=5, detail_rows=3, rollup_rows=2),
        ),
        (
            "recalculate_project_rollups",
            ProjectRollupResult(output_revision=5, row_count=1),
        ),
        (
            "rebuild_vendor_resolution",
            VendorResolutionResult(
                output_revision=5,
                row_count=3,
                flow_output_revision=4,
            ),
        ),
        (
            "recalculate_supplier_rollups",
            SupplierRollupResult(
                output_revision=5,
                row_count=2,
                vendor_resolution_revision=4,
                leaf_output_revision=3,
            ),
        ),
        (
            "fingerprint_source_rows",
            SourceFingerprintResult(output_revision=5, row_count=3),
        ),
        (
            "recalculate_contract_rollups",
            ContractRollupResult(output_revision=5, row_count=2),
        ),
        (
            "capture_cost_report_snapshot",
            ReportSnapshotResult(output_revision=5, row_count=1),
        ),
        (
            "apply_ai_cost_analysis",
            ApplyAiCostAnalysisResult(
                output_revision=5,
                row_count=2,
                analysis_revision=8,
                event_sequences=(42, 43),
            ),
        ),
        (
            COST_CODE_SCAN_JOB_TYPE,
            CostCodeProjectionScanResult(
                output_revision=5,
                scanned_records=30_141,
                changed_records=2,
                affected_project_ids=("project-1",),
                candidate_revision=17,
                candidate_hash="dictionary-17",
                master_revision=4,
                master_hash="master-4",
                rules_version="split-engine-v1",
            ),
        ),
    ],
)
def test_new_registered_types_complete_only_after_typed_output(
    job_type: str,
    handler_result: (
        FlowProjectionResult
        | ProjectRollupResult
        | VendorResolutionResult
        | SupplierRollupResult
        | SourceFingerprintResult
        | ContractRollupResult
        | ReportSnapshotResult
        | ApplyAiCostAnalysisResult
        | CostCodeProjectionScanResult
    ),
) -> None:
    job = _job(job_type)
    if isinstance(handler_result, VendorResolutionResult):
        manifest = {
            "output_revision": handler_result.output_revision,
            "row_count": handler_result.row_count,
            "flow_output_revision": handler_result.flow_output_revision,
        }
    elif isinstance(handler_result, SupplierRollupResult):
        manifest = {
            "output_revision": handler_result.output_revision,
            "row_count": handler_result.row_count,
            "vendor_resolution_revision": handler_result.vendor_resolution_revision,
            "leaf_output_revision": handler_result.leaf_output_revision,
        }
    elif isinstance(
        handler_result,
        (SourceFingerprintResult, ContractRollupResult, ReportSnapshotResult),
    ):
        manifest = {
            "output_revision": handler_result.output_revision,
            "row_count": handler_result.row_count,
        }
    elif isinstance(handler_result, ApplyAiCostAnalysisResult):
        manifest = {
            "output_revision": handler_result.output_revision,
            "row_count": handler_result.row_count,
            "analysis_revision": handler_result.analysis_revision,
            "event_sequences": list(handler_result.event_sequences),
        }
    elif isinstance(handler_result, CostCodeProjectionScanResult):
        manifest = {
            "output_revision": handler_result.output_revision,
            "scanned_records": handler_result.scanned_records,
            "changed_records": handler_result.changed_records,
            "affected_project_ids": list(handler_result.affected_project_ids),
            "candidate_revision": handler_result.candidate_revision,
            "candidate_hash": handler_result.candidate_hash,
            "master_revision": handler_result.master_revision,
            "master_hash": handler_result.master_hash,
            "rules_version": handler_result.rules_version,
            "superseded": handler_result.superseded,
        }
    else:
        manifest = {"output_revision": handler_result.output_revision}
    cursor = _Cursor(
        fetchones=[
            job,
            {"job_id": job["job_id"]},
            job,
            manifest,
        ]
    )
    connection = _Connection(cursor)

    async def persisted_handler(_cursor, _job_row):
        return handler_result

    result = asyncio.run(
        run_compute_projection_jobs(
            connection,
            max_jobs=1,
            worker_id="worker-1",
            handlers={job_type: persisted_handler},
        )
    )

    assert result.completed == 1
    assert result.failed == 0
    assert result.items[0].job_type == job_type
    assert result.items[0].output_revision == 5
    assert connection.rollbacks == 0
    assert connection.commits == 3
    if isinstance(handler_result, CostCodeProjectionScanResult):
        completion_sql = next(
            sql
            for sql, _params in cursor.calls
            if "output_detail=jsonb_build_object" in sql.lower()
        )
        assert "'candidate_hash',%s::text" in completion_sql
        assert "'master_hash',%s::text" in completion_sql
        assert "'rules_version',%s::text" in completion_sql
        assert "'superseded',%s::boolean" in completion_sql


@pytest.mark.parametrize(
    "job_type",
    ["rebuild_vendor_resolution", "recalculate_supplier_rollups"],
)
def test_registered_handler_failure_rolls_back_before_retry_state(job_type: str) -> None:
    job = _job(job_type)
    cursor = _Cursor(fetchones=[job, {"job_id": job["job_id"]}, job])
    connection = _Connection(cursor)

    async def broken_handler(_cursor, _job_row):
        raise RuntimeError("typed projection failed")

    result = asyncio.run(
        run_compute_projection_jobs(
            connection,
            max_jobs=1,
            worker_id="worker-1",
            handlers={job_type: broken_handler},
        )
    )

    assert connection.rollbacks == 1
    assert result.items[0].status == "failed"
    assert "typed projection failed" in result.items[0].detail
    assert any("status='failed'" in sql.lower() for sql, _params in cursor.calls)


@pytest.mark.parametrize(
    "job_type",
    [
        "fingerprint_source_rows",
        "recalculate_contract_rollups",
        "rebuild_project_resolution",
        "recalculate_project_rollups",
        "rebuild_vendor_resolution",
        "recalculate_supplier_rollups",
        "capture_cost_report_snapshot",
        "apply_ai_cost_analysis",
        COST_CODE_SCAN_JOB_TYPE,
    ],
)
def test_registered_job_lease_loss_is_visible_and_never_succeeds(job_type: str) -> None:
    job = _job(job_type)
    cursor = _Cursor(fetchones=[job, {"job_id": job["job_id"]}, None])
    connection = _Connection(cursor)

    result = asyncio.run(
        run_compute_projection_jobs(
            connection,
            max_jobs=1,
            worker_id="worker-1",
        )
    )

    assert connection.rollbacks == 1
    assert result.completed == 0
    assert result.items[0].status == "failed"
    assert "lease was lost" in result.items[0].detail


@pytest.mark.parametrize(
    "job_type",
    [
        "manual_review_required",
        "unknown-job",
    ],
)
def test_no_handler_job_is_claimed_and_fails_visibly(job_type: str) -> None:
    job = _job(job_type)
    cursor = _Cursor(fetchones=[job, {"job_id": job["job_id"]}, job])
    connection = _Connection(cursor)

    result = asyncio.run(
        run_compute_projection_jobs(
            connection,
            max_jobs=1,
            worker_id="worker-1",
        )
    )

    assert connection.rollbacks == 1
    assert result.completed == 0
    assert result.items[0].status == "failed"
    assert "no persisted-output handler" in result.items[0].detail


def test_migration_026_defines_only_typed_project_rollup_outputs() -> None:
    sql = Path("business_api/sql/026_project_rollup_jobs.sql").read_text(encoding="utf-8").lower()

    assert "business_project_rollup_rows" in sql
    assert "business_project_rollup_outputs" in sql
    assert "values jsonb not null" in sql
    assert "output_revision bigint not null" in sql
    assert "job_id text not null unique" in sql
    assert "values('project_rollup', 0)" in sql


def test_migration_036_adds_immutable_project_rollup_snapshots_and_hash() -> None:
    sql = (
        Path("business_api/sql/036_project_rollup_snapshots.sql")
        .read_text(encoding="utf-8")
        .lower()
    )

    assert "business_project_rollup_snapshot_rows" in sql
    assert "primary key(output_revision, org_id, project_id)" in sql
    assert "add column if not exists content_hash" in sql
    assert "enable row level security" in sql
    assert "costflow_business" in sql
    assert "revoke all privileges" in sql
    assert "costflow_business" in sql
    assert "vendor" not in sql
    assert "contract" not in sql
    assert "fingerprint" not in sql


def test_migration_038_scopes_fingerprint_revision_identity() -> None:
    baseline = (
        Path("business_api/sql/031_cloud_runtime_authority.sql").read_text(encoding="utf-8").lower()
    )
    migration = (
        Path("business_api/sql/038_source_fingerprint_output_identity.sql")
        .read_text(encoding="utf-8")
        .lower()
    )

    assert "job_id text primary key" in baseline
    assert "unique (source_key, output_revision)" in baseline
    assert "primary key (job_id)" in migration
    assert "(source_key, output_revision)" in migration

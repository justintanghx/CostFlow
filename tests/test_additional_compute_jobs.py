from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from decimal import Decimal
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
from business_api.change_events import canonical_content_hash
from business_api.compute_projection_jobs import (
    PERSISTED_OUTPUT_HANDLERS,
    TERMINAL_JOB_RECEIPT_LOCK,
    _projection_bootstrap_recheck_due,
    claim_compute_job,
    complete_compute_job,
    ensure_required_projection_bootstrap_jobs,
    run_compute_projection_jobs,
    validate_compute_job_target_set,
)
from business_api.cost_code_projection_jobs import (
    COST_CODE_SCAN_JOB_TYPE,
    CostCodeProjectionScanResult,
    scan_cost_code_projection_changes,
)
from business_api.financial_authority import (
    FinancialAuthorityError,
    calculate_p1_project_financial_facts,
)
from business_api.flow_projection_jobs import FlowProjectionResult, rebuild_flow_projection
from business_api.postgres_mutations import source_project_tokens
from business_api.project_rollup_jobs import (
    COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION,
    ProjectRollupResult,
    _apply_p1_cost_code_overrides,
    _cost_code_index,
    _legacy_budget_rows_by_project,
    _load_summary_source_project_tokens,
    rebuild_project_rollup,
)
from business_api.vendor_supplier_jobs import (
    SupplierRollupResult,
    VendorResolutionResult,
    rebuild_vendor_resolution,
    recalculate_supplier_rollups,
)


@pytest.fixture(autouse=True)
def _unit_dependency_guard(monkeypatch):
    """These SQL-script cursors test handlers; real guards have the PG lane."""
    from business_api import (
        dependency_scopes,
        flow_projection_jobs,
        project_rollup_jobs,
        vendor_supplier_jobs,
    )

    async def lock_scope(_cur, job):
        return job.setdefault("_dependency_guard", object())

    async def validate_scope(_cur, guard):
        assert guard is not None

    for module in (dependency_scopes, flow_projection_jobs, project_rollup_jobs, vendor_supplier_jobs):
        monkeypatch.setattr(module, "lock_projection_scope", lock_scope)
        monkeypatch.setattr(module, "validate_projection_scope", validate_scope)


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
        self.claim_mutex_pending = "costflow:compute-job-claim" in sql
        self.publication_inputs_pending = " as publication_inputs_ready " in sql
        self.fingerprint_capability_pending = sql == authority_jobs.SOURCE_FINGERPRINT_BINDING_CAPABILITY_SQL

    async def fetchone(self) -> dict[str, Any] | None:
        if self.calls and self.calls[-1][0].startswith("select source_batch_id from business_source_snapshot_manifests "):
            return None
        if self.calls and self.calls[-1][0].startswith("insert into business_mutations") and "returning audit_id" in self.calls[-1][0]:
            return {"audit_id": self.calls[-1][1][0]}
        if self.calls and self.calls[-1][1] == ("costflow-dependency:local:gate",):
            return {"acquired": True}
        if self.calls and self.calls[-1][0].startswith("select exists(select 1 from business_compute_jobs job "):
            return {"foundational_job_active": False}
        if getattr(self, "fingerprint_capability_pending", False):
            self.fingerprint_capability_pending = False
            # These historical source fixtures omit the optional input-binding
            # columns; this capability read must not consume their identity row.
            return {"enabled": False}
        if getattr(self, "claim_mutex_pending", False):
            self.claim_mutex_pending = False
            return {"acquired": True}
        if getattr(self, "publication_inputs_pending", False):
            self.publication_inputs_pending = False
            return {"publication_inputs_ready": True}
        return self.fetchones.pop(0) if self.fetchones else None

    async def fetchall(self) -> list[dict[str, Any]]:
        if self.calls and self.calls[-1][0].startswith(("select caption as original_name", "select s.source_key,s.record_key,item->>'project' caption")):
            return []  # These fixtures have no historical raw captions or reference witnesses.
        if self.calls and self.calls[-1][0].startswith("select 'project' as kind,count(*)"):
            return []  # Stable empty candidate-directory fingerprint in these unit fixtures.
        if self.calls and "/* empty_flow_candidates */" in self.calls[-1][0]:
            # These fixtures have no deliberately deleted final leaves.
            # The new coverage-proof query must not consume project/source rows.
            return []
        return self.fetchalls.pop(0) if self.fetchalls else []

    async def executemany(self, sql: str, params_seq) -> None:
        for params in params_seq:
            self.calls.append((" ".join(sql.split()), tuple(params)))


def _inserted_rows(cursor, table, width):
    rows = []
    for sql, params in cursor.calls:
        if sql.lower().startswith("insert into " + table + "(") or sql.lower().startswith("insert into " + table + " ("):
            assert "values(" in sql.lower() and len(params) % width == 0
            rows.extend(tuple(params[i:i + width]) for i in range(0, len(params), width))
    return rows


def _published_project_values(cursor, project_id="project-1"):
    """Read the actual version and presentation referenced by the publication."""
    mappings = _inserted_rows(cursor, "business_project_financial_publications", 6)
    mapping, = [row for row in mappings if row[2] == project_id]
    versions = _inserted_rows(cursor, "business_project_financial_versions", 7)
    version, = [row for row in versions if (row[1], row[2]) == (project_id, mapping[3])]
    values = copy.deepcopy(version[3].obj)
    assert canonical_content_hash(values) == version[6]
    presentations = _inserted_rows(cursor, "business_project_financial_presentations", 3)
    presentation, = [row[2].obj for row in presentations if row[1] == mapping[5]]
    assert canonical_content_hash(presentation) == mapping[5]
    values.update(presentation["summary"])
    for index, notes in presentation["cost_codes"].items():
        values["financial_by_cost_code"][int(index)].update(notes)
    return values


def _assert_publication_identity(cursor):
    mappings = _inserted_rows(cursor, "business_project_financial_publications", 6)
    versions = {(row[1], row[2]): row for row in _inserted_rows(cursor, "business_project_financial_versions", 7)}
    entries = [{"project_id": row[2], "financial_revision": row[3],
                "financial_hash": versions[row[2], row[3]][6], "presentation_hash": row[5]}
               for row in mappings]
    output, = [params for sql, params in cursor.calls if sql.startswith("insert into business_project_rollup_outputs ")]
    assert output[2].obj == sorted(row[2] for row in mappings)
    assert output[3] == len(mappings)
    assert output[4] == canonical_content_hash({"schema": "project_refs.v1", "projects": entries})
    assert all(row[1] == output[0] for row in mappings)
    return {row[2]: row[3] for row in mappings}


def test_total_only_budget_survives_cost_code_projection_enrichment() -> None:
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("20000"),
        budget_by_code={},
        incurred_by_code={
            "01-10-0010": Decimal("8000"),
            "02-10-0010": Decimal("6500"),
            "golden-cost-code": Decimal("3000"),
        },
        paid_by_code={
            "01-10-0010": Decimal("6000"),
            "02-10-0010": Decimal("6500"),
            "golden-cost-code": Decimal("1500"),
        },
    )

    enriched = _apply_p1_cost_code_overrides(
        facts,
        {},
        parent_codes=set(),
    )

    assert enriched.incurred == Decimal("17500.00")
    assert enriched.pending == Decimal("2500.00")
    assert enriched.dynamic == Decimal("20000.00")
    assert enriched.remaining == Decimal("6000.00")
    assert enriched.overrun == Decimal("0.00")
    assert enriched.surplus == Decimal("0.00")
    assert all(row["budget_overrun"] is None for row in enriched.cost_codes)
    assert all(row["budget_surplus"] is None for row in enriched.cost_codes)


def test_zero_budget_l1_uses_formula_overrun() -> None:
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("0"),
        budget_by_code={},
        incurred_by_code={"01-10-0010": Decimal("100")},
        paid_by_code={},
    )

    enriched = _apply_p1_cost_code_overrides(
        facts,
        {},
        parent_codes=set(),
        budget_allocation_state="verified_total_only",
    )

    assert enriched.overrun == Decimal("100")
    assert enriched.surplus == Decimal("0")
    # Each subject level displays its own net result; only L1 contributes to
    # the footer. Summing visible parent and child cells would count it thrice.
    assert {row["level"] for row in enriched.cost_codes} == {1, 2, 3}
    assert all(row["budget_overrun"] == 100.0 for row in enriched.cost_codes if row["level"] in {1, 2})
    assert all(row["budget_overrun"] is None and row["pending_amount"] is None
               for row in enriched.cost_codes if row["level"] == 3)
    assert sum(row["footer_budget_overrun"] for row in enriched.cost_codes) == 100.0
    assert all(row["budget_surplus"] is None for row in enriched.cost_codes)


def test_historical_incurred_override_is_retained_but_does_not_change_facts() -> None:
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("200"),
        budget_by_code={},
        incurred_by_code={"01-10-0010": Decimal("100")},
        paid_by_code={},
    )

    enriched = _apply_p1_cost_code_overrides(
        facts,
        {
            "01-10-0010": {
                "incurred": {"value": "70", "revision": 3},
            }
        },
        parent_codes=set(),
        budget_allocation_state="verified_total_only",
    )

    leaf = next(
        row for row in enriched.cost_codes if row["cost_code"] == "01-10-0010"
    )
    assert leaf["incurred_override_value"] == "70"
    assert leaf["incurred_override_revision"] == 3
    assert leaf["own_incurred_amount"] == 100.0
    assert leaf["footer_incurred_amount"] == 100.0
    assert enriched.incurred == Decimal("100.0")
    assert enriched.pending == Decimal("100.0")
    assert enriched.dynamic == Decimal("200.0")
    assert enriched.remaining == Decimal("200.0")
    assert enriched.overrun == Decimal("0.0")
    assert enriched.surplus == Decimal("0")


@pytest.mark.parametrize(
    "invalid_value",
    ["not-a-number", "NaN", "Infinity", "1,2", "12,34.56", "1,,234", "1,234.NaN"],
)
def test_persisted_pending_override_must_be_finite_numeric(invalid_value: str) -> None:
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("100"),
        budget_by_code={"01-00-0000": Decimal("100")},
        incurred_by_code={"01-00-0000": Decimal("20")},
        paid_by_code={},
    )

    with pytest.raises(ValueError, match="pending override must be a finite number"):
        _apply_p1_cost_code_overrides(
            facts,
            {
                "01-00-0000": {
                    "unincurred": {"value": invalid_value, "revision": 1},
                }
            },
            parent_codes=set(),
        )


@pytest.mark.parametrize(
    ("stored_value", "expected"),
    [("4,691.63", 4691.63), ("1,234,567.89", 1234567.89), (" +4,691.63 ", 4691.63)],
)
def test_project_rollup_preserves_grouped_pending_amount(
    stored_value: str, expected: float
) -> None:
    fetchalls = _project_rollup_fetchalls()
    fetchalls[6] = [{
        "project_id": "project-1",
        "cost_code": "01-00-0000",
        "field_key": "unincurred",
        "override_value": stored_value,
        "revision": 7,
    }]
    cursor = _Cursor(fetchones=[None, {"revision": 4}], fetchalls=fetchalls)

    result = asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    assert result == ProjectRollupResult(output_revision=5, row_count=1)
    values = _published_project_values(cursor)
    assert values["financial_by_cost_code_schema_version"] == COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
    assert values["summary_pending_cost"] == expected
    assert values["summary_dynamic_cost"] == expected + 250.0
    parent = next(
        row for row in values["financial_by_cost_code"] if row["cost_code"] == "01-00-0000"
    )
    assert parent["pending_override_value"] == stored_value
    assert parent["pending_override_revision"] == 7
    assert parent["pending_children_mismatch"] is True


def test_pending_parent_lock_marks_only_nonzero_direct_child_mismatches() -> None:
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("100"),
        budget_by_code={"01-10-0010": Decimal("100")},
        incurred_by_code={},
        paid_by_code={},
    )

    mismatched = _apply_p1_cost_code_overrides(
        facts,
        {
            "01-00-0000": {"unincurred": {"value": "90", "revision": 1}},
            "01-10-0000": {"unincurred": {"value": "80", "revision": 2}},
        },
        parent_codes={"01-00-0000", "01-10-0000"},
    )
    by_code = {row["cost_code"]: row for row in mismatched.cost_codes}
    assert by_code["01-00-0000"]["pending_children_mismatch"] is True
    # L1 compares active L2 scopes; inactive L3 does not create an L2 warning.
    assert by_code["01-10-0000"]["pending_children_mismatch"] is False
    assert by_code["01-00-0000"]["pending_amount"] == 90.0
    assert by_code["01-10-0000"]["pending_amount"] == 80.0
    assert by_code["01-10-0010"]["pending_children_mismatch"] is False

    cleared = _apply_p1_cost_code_overrides(
        facts,
        {
            "01-00-0000": {"unincurred": {"value": "90", "revision": 1}},
            "01-10-0000": {"unincurred": {"value": "0", "revision": 2}},
            "01-10-0010": {"unincurred": {"value": "0", "revision": 3}},
        },
        parent_codes={"01-00-0000", "01-10-0000"},
    )
    cleared_by_code = {row["cost_code"]: row for row in cleared.cost_codes}
    assert cleared_by_code["01-00-0000"]["pending_children_mismatch"] is False
    assert cleared_by_code["01-10-0000"]["pending_children_mismatch"] is False
    assert cleared_by_code["01-00-0000"]["pending_amount"] == 90.0
    assert cleared_by_code["01-10-0000"]["pending_amount"] == 0.0
    assert cleared_by_code["01-10-0010"]["pending_amount"] is None


def test_pending_parent_lock_compares_only_remaining_nonzero_direct_children() -> None:
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("100"),
        budget_by_code={
            "01-10-0010": Decimal("60"),
            "01-20-0010": Decimal("40"),
        },
        incurred_by_code={},
        paid_by_code={},
    )

    matching = _apply_p1_cost_code_overrides(
        facts,
        {
            "01-00-0000": {"unincurred": {"value": "30", "revision": 1}},
            "01-10-0000": {"unincurred": {"value": "0", "revision": 2}},
            "01-20-0000": {"unincurred": {"value": "30", "revision": 3}},
        },
        parent_codes={"01-00-0000", "01-10-0000"},
    )
    matching_by_code = {row["cost_code"]: row for row in matching.cost_codes}
    assert matching_by_code["01-00-0000"]["pending_children_mismatch"] is False
    assert matching_by_code["01-10-0000"]["pending_amount"] == 0.0
    assert matching_by_code["01-20-0000"]["pending_amount"] == 30.0

    mismatched = _apply_p1_cost_code_overrides(
        facts,
        {
            "01-00-0000": {"unincurred": {"value": "30", "revision": 1}},
            "01-10-0000": {"unincurred": {"value": "0", "revision": 2}},
            "01-20-0000": {"unincurred": {"value": "35", "revision": 4}},
        },
        parent_codes={"01-00-0000", "01-10-0000"},
    )
    mismatched_by_code = {row["cost_code"]: row for row in mismatched.cost_codes}
    assert mismatched_by_code["01-00-0000"]["pending_children_mismatch"] is True
    assert mismatched_by_code["01-00-0000"]["pending_amount"] == 30.0
    assert mismatched_by_code["01-20-0000"]["pending_amount"] == 35.0


def test_explicit_zero_parent_lock_warns_when_direct_children_remain_nonzero() -> None:
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("100"),
        budget_by_code={"01-10-0010": Decimal("100")},
        incurred_by_code={"01-10-0010": Decimal("25")},
        paid_by_code={},
    )

    locked = _apply_p1_cost_code_overrides(
        facts,
        {"01-00-0000": {"unincurred": {"value": "0", "revision": 1}}},
        parent_codes={"01-00-0000", "01-10-0000"},
    )
    by_code = {row["cost_code"]: row for row in locked.cost_codes}
    assert by_code["01-00-0000"]["pending_override_value"] == "0"
    assert by_code["01-00-0000"]["pending_amount"] == 0.0
    assert by_code["01-00-0000"]["dynamic_amount"] == 25.0
    assert by_code["01-00-0000"]["pending_children_mismatch"] is True
    assert locked.pending == Decimal("0")
    assert locked.dynamic == Decimal("25")


def test_project_rollup_passes_only_active_l1_l2_pending_overrides_to_shared_calculator(
    monkeypatch,
) -> None:
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("1000"),
        budget_by_code={"01-10-0010": Decimal("1000")},
        incurred_by_code={"01-10-0010": Decimal("200")},
        paid_by_code={},
    )
    captured: dict[str, object] = {}

    def _capture_three_cols(
        displayed_incurred,
        displayed_budget,
        *,
        unincurred_override_by_code,
        target_codes,
        **_kwargs,
    ):
        captured["overrides"] = dict(unincurred_override_by_code)
        return {
            code: (None, None, None, float(displayed_incurred.get(code, 0)))
            for code in target_codes
        }

    monkeypatch.setattr(
        "costflow.cost_rollup.three_cols_by_level",
        _capture_three_cols,
    )
    enriched = _apply_p1_cost_code_overrides(
        facts,
        {
            "01-00-0000": {"unincurred": {"value": "150", "revision": 1}},
            "01-10-0000": {"unincurred": {"value": "600", "revision": 2}},
            "01-10-0010": {"unincurred": {"value": 0, "revision": 3}},
        },
        parent_codes={"01-00-0000", "01-10-0000"},
    )

    assert captured["overrides"] == {
        "01-00-0000": "150",
        "01-10-0000": "600",
    }
    by_code = {row["cost_code"]: row for row in enriched.cost_codes}
    assert by_code["01-00-0000"]["pending_override_value"] == "150"
    assert by_code["01-10-0000"]["pending_override_value"] == "600"
    assert by_code["01-10-0010"]["pending_override_value"] is None
    assert by_code["01-10-0010"]["pending_override_revision"] == 3


@pytest.mark.parametrize(
    ("cost_code", "override", "expected_pending", "expected_dynamic", "expected_overrun"),
    [
        ("01-00-0000", "150", Decimal("150"), Decimal("2050"), Decimal("50")),
        ("01-10-0000", "700", Decimal("700"), Decimal("2600"), Decimal("600")),
        # Historical L3 locks do not replace the source project fallback:
        # 2,000 budget - 1,900 incurred = 100 pending, no overrun.
        ("01-10-0010", "900", Decimal("100"), Decimal("2000"), Decimal("0")),
    ],
)
def test_total_only_budget_pending_lock_uses_project_budget_for_variance(
    cost_code: str,
    override: str,
    expected_pending: Decimal,
    expected_dynamic: Decimal,
    expected_overrun: Decimal,
) -> None:
    facts = calculate_p1_project_financial_facts(
        budget_amount=Decimal("2000"),
        budget_by_code={},
        incurred_by_code={
            "01-00-0000": Decimal("400"),
            "01-10-0000": Decimal("300"),
            "01-10-0010": Decimal("1200"),
        },
        paid_by_code={},
    )

    enriched = _apply_p1_cost_code_overrides(
        facts,
        {cost_code: {"unincurred": {"value": override, "revision": 1}}},
        parent_codes={"01-00-0000", "01-10-0000"},
        budget_allocation_state="verified_total_only",
    )

    assert enriched.incurred == Decimal("1900.0")
    assert enriched.pending == expected_pending
    assert enriched.dynamic == expected_dynamic
    assert enriched.overrun == expected_overrun
    assert enriched.surplus == Decimal("0")
    # The project budget is exact, but its L1 allocation is not.  Do not
    # fabricate a row-level balance merely to display the project variance.
    assert all(row["budget_overrun"] is None for row in enriched.cost_codes)
    assert all(row["budget_surplus"] is None for row in enriched.cost_codes)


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
        "override_pending_cost": None,
        "override_pending_cost_note": None,
        "budget_amount": 1000,
        "incurred_amount": 250,
        "paid_amount": 250,
    }


def _project_budget_version(*, budget_amount: float = 1000) -> dict[str, Any]:
    return {
        "project_id": "project-1",
        "version_id": "budget-current",
        "budget_amount": budget_amount,
        "snapshot_json": {
            "values": [["01-10-0010", str(budget_amount)]],
        },
        "column_label_map_json": {"0": "cost_code", "1": "budget"},
        "recognized_json": {"0": {"cost_code": "01-10-0010"}},
        "summary_row_index": -1,
        "summary_row_manual": 0,
        "is_current": 1,
        "is_deleted": 0,
    }


def _project_rollup_fetchalls(
    source: dict[str, Any] | None = None,
    *,
    budget_rows: list[dict[str, Any]] | None = None,
    legacy_budget_rows: list[dict[str, Any]] | None = None,
    source_token_rows: list[dict[str, Any]] | None = None,
    snapshot_rows: list[dict[str, Any]] | None = None,
) -> list[list[dict[str, Any]]]:
    return [
        [source or _project_source_row()],
        [_project_budget_version()] if budget_rows is None else budget_rows,
        [
            {
                "project_id": "project-1",
                "cost_code": "01-10-0010",
                "paid_amount": 250,
                "row_count": 1,
            }
        ],
        [],
        [{"code": code, "description": code, "level": level}
         for code, level in (("01-00-0000", 1), ("01-10-0000", 2), ("01-10-0010", 3))],
        [],
        [],
        legacy_budget_rows or [],
        source_token_rows or [],
        snapshot_rows
        or [{"project_id": "project-1", "values": {"summary_project_id": "project-1"}}],
    ]


def test_registry_contains_only_truthful_persisted_output_handlers() -> None:
    from business_api.deferred_project_publication import MATERIALIZE_PROJECT_FACTS_JOB
    from business_api.project_analysis_outputs import materialize_project_facts

    assert set(PERSISTED_OUTPUT_HANDLERS) == {
        "publish_runtime_transfer",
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
        MATERIALIZE_PROJECT_FACTS_JOB,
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
    assert PERSISTED_OUTPUT_HANDLERS[MATERIALIZE_PROJECT_FACTS_JOB] is materialize_project_facts
    for unsupported in ("manual_review_required",):
        assert unsupported not in PERSISTED_OUTPUT_HANDLERS


def test_source_fingerprint_persists_business_content_without_transient_paths() -> None:
    cursor = _Cursor(
        fetchones=[
            None,
            {"revision": 2},
            {
                "extra_count": 0,
                "missing_count": 0,
                "source_count": 1,
                "fingerprint_count": 1,
            },
        ],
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
                request_scope={
                    "source_records": [{"source_key": "speed_lark", "record_key": "r1"}]
                },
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
    assert "join scoped" in source_select
    assert "full join" in sql
    identity_sql, identity_params = next(
        (statement.lower(), params)
        for statement, params in cursor.calls
        if "count(*) filter(where source.record_key is null)" in statement.lower()
    )
    assert identity_sql.count("join scoped using(source_key,record_key)") == 2
    assert identity_params == (["speed_lark"], ["r1"], authority_jobs.ORG_ID)

    empty = _Cursor(
        fetchones=[
            None,
            {"revision": 0},
            {
                "extra_count": 0,
                "missing_count": 0,
                "source_count": 0,
                "fingerprint_count": 0,
            },
        ]
    )
    empty_result = asyncio.run(
        fingerprint_source_rows(
            empty,
            _job(
                "fingerprint_source_rows",
                source_key="speed_lark",
                request_scope={"source_records": []},
            ),
        )
    )
    assert empty_result == SourceFingerprintResult(output_revision=1, row_count=0)
    empty_identity_sql, empty_identity_params = next(
        (statement.lower(), params)
        for statement, params in empty.calls
        if "count(*) filter(where source.record_key is null)" in statement.lower()
    )
    assert "unnest(%s::text[],%s::text[])" in empty_identity_sql
    assert empty_identity_params == ([], [], authority_jobs.ORG_ID)

    mismatch = _Cursor(
        fetchones=[
            None,
            {"revision": 2},
            {
                "extra_count": 0,
                "missing_count": 1,
                "source_count": 1,
                "fingerprint_count": 0,
            },
        ],
        fetchalls=[[]],
    )
    with pytest.raises(RuntimeError, match="identity verification failed"):
        asyncio.run(
            fingerprint_source_rows(
                mismatch,
                _job("fingerprint_source_rows", source_key="speed_lark"),
            )
        )


def test_source_fingerprint_revisions_are_scoped_per_source() -> None:
    cursor = _Cursor(
        fetchones=[
            None,
            {"revision": 0},
            {
                "extra_count": 0,
                "missing_count": 0,
                "source_count": 0,
                "fingerprint_count": 0,
            },
            None,
            {"revision": 0},
            {
                "extra_count": 0,
                "missing_count": 0,
                "source_count": 0,
                "fingerprint_count": 0,
            },
        ],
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

    assert "costflow:compute-job-claim" in cursor.calls[0][0]
    sql, params = cursor.calls[1]
    assert f"pg_try_advisory_xact_lock_shared({TERMINAL_JOB_RECEIPT_LOCK})" in sql
    assert "and candidate_job.job_id=%s" in sql
    assert params[0] == "target-job"


def test_shipping_claim_orders_projection_dependencies_before_uuid_ties() -> None:
    cursor = _Cursor(fetchones=[None])

    asyncio.run(claim_compute_job(cursor, worker_id="shipping-worker"))

    sql, _params = cursor.calls[1]
    fingerprint = sql.index("when 'fingerprint_source_rows'")
    split = sql.index("when 'rebuild_split_rows'")
    vendor = sql.index("when 'rebuild_vendor_resolution'")
    supplier = sql.index("when 'recalculate_supplier_rollups'")
    project = sql.index("when 'recalculate_project_rollups'")

    assert fingerprint < split < vendor < supplier < project
    assert "dependency.operation_id=candidate_job.operation_id" in sql
    assert "dependency.status not in ('succeeded','done')" in sql


def test_projection_worker_bootstrap_enqueues_missing_required_outputs_once() -> None:
    cursor = _Cursor(
        fetchones=[
            {"summary": {"completed": True}},
            {
                "foundational_job_active": False,
                "vendor_missing": False,
                "supplier_missing": False,
                "project_rollup_missing": False,
                "contract_rollup_missing": True,
            }
        ],
        fetchalls=[[], [], [{"project_id": "project-1"}]],
    )

    queued = asyncio.run(ensure_required_projection_bootstrap_jobs(cursor))

    assert queued == ("recalculate_contract_rollups", "recalculate_project_rollups")
    sql = "\n".join(call[0].lower() for call in cursor.calls)
    assert "pg_advisory_xact_lock" in sql
    assert "business_source_snapshot_manifests" in sql
    assert "business_flow_projection_outputs" in sql
    assert "business_flow_projection_rows" not in sql
    assert "business_flow_projection_leaf_rows flow" in sql
    assert "count(distinct flow.record_key)" in sql
    assert "flow_missing_count<>empty_source_count" in sql
    assert "flow_extra_count<>0" in sql
    assert "flow_stale_count<>0" in sql
    assert "active_source_count<>active_leaf_count" in sql
    assert "leaf_missing_count<>empty_source_count" in sql
    assert "leaf_extra_count<>0" in sql
    assert "leaf_stale_count<>0" in sql
    assert "business_vendor_resolution_outputs" in sql
    assert "count(distinct (resolution.source_key,resolution.record_key))" in sql
    assert "business_supplier_rollup_outputs" in sql
    assert "business_project_rollup_outputs" in sql
    assert "financial_by_cost_code_schema_version" in sql
    assert "business_contract_rollup_outputs" in sql
    assert "where project_ids='[]'::jsonb" in sql
    assert "insert into business_mutations" in sql
    assert "insert into business_compute_jobs" in sql
    assert sum("insert into business_compute_jobs" in call[0].lower() for call in cursor.calls) == 2
    contract_job = next(
        params
        for statement, params in cursor.calls
        if "insert into business_compute_jobs" in statement.lower()
    )
    assert contract_job[6].obj == []


def test_old_project_policy_replays_unchanged_sources_once_with_financial_dependents() -> None:
    state = {"project_policy_stale": True, "foundational_job_active": False}
    def cursor(*responses):
        return _Cursor(fetchones=[{"summary": {"completed": True}}, state, *responses],
                       fetchalls=[[], [], [{"project_id": "old"}]])

    first = cursor()
    assert asyncio.run(ensure_required_projection_bootstrap_jobs(first)) == (
        "rebuild_project_resolution", "rebuild_vendor_resolution", "recalculate_contract_rollups",
        "recalculate_supplier_rollups", "recalculate_project_rollups",
    )
    jobs = [args for sql, args in first.calls if sql.startswith("insert into business_compute_jobs")]
    assert len(jobs) == 5 and len({args[2] for args in jobs}) == 1
    assert all(args[6].obj == [] for args in jobs)
    assert asyncio.run(ensure_required_projection_bootstrap_jobs(cursor({"audit_id": "retained"}))) == ()


def test_projection_worker_bootstrap_repairs_source_and_full_dependent_chain() -> None:
    cursor = _Cursor(
        fetchones=[
            {"summary": {"completed": True}},
            {
                "foundational_job_active": False,
                "vendor_missing": False,
                "supplier_missing": False,
                "project_rollup_missing": False,
                "contract_rollup_missing": False,
            }
        ],
        fetchalls=[
            [],
            [
                {
                    "source_key": "speed_lark",
                    "source_batch_id": "batch-1",
                    "row_count": 24958,
                }
            ],
            [{"project_id": "project-1"}],
        ],
    )

    queued = asyncio.run(ensure_required_projection_bootstrap_jobs(cursor))

    assert queued == (
        "fingerprint_source_rows",
        "rebuild_split_rows",
        "rebuild_vendor_resolution",
        "recalculate_supplier_rollups",
        "recalculate_project_rollups",
    )
    job_calls = [
        params
        for sql, params in cursor.calls
        if "insert into business_compute_jobs" in sql.lower()
    ]
    assert [params[4] for params in job_calls] == list(queued)
    assert job_calls[0][7:11] == ("speed_lark", "batch-1", "missing or inconsistent source projection coverage", 24958)
    assert all(params[6] for params in job_calls)


def test_projection_worker_periodically_rechecks_work_deferred_to_another_worker() -> None:
    assert not _projection_bootstrap_recheck_due(
        checked_since_work=True,
        next_check=15.0,
        now=14.999,
    )
    assert _projection_bootstrap_recheck_due(
        checked_since_work=True,
        next_check=15.0,
        now=15.0,
    )
    assert _projection_bootstrap_recheck_due(
        checked_since_work=False,
        next_check=100.0,
        now=1.0,
    )


def test_shipping_exact_target_set_preflight_is_read_only() -> None:
    rows = [
        {"job_id": "target-a", "job_exists": True, "claimable": True},
        {"job_id": "target-b", "job_exists": True, "claimable": True},
    ]
    cursor = _Cursor(fetchalls=[rows])

    ready = asyncio.run(
        validate_compute_job_target_set(
            cursor,
            target_job_ids=("target-a", "target-b"),
        )
    )

    assert ready is True
    sql, params = cursor.calls[0]
    assert "from unnest(%s::text[]) with ordinality" in sql
    assert f"pg_try_advisory_xact_lock_shared({TERMINAL_JOB_RECEIPT_LOCK})" in sql
    assert "left join business_compute_jobs job using(job_id)" in sql
    assert "update business_compute_jobs" not in sql.lower()
    assert "for update" not in sql.lower()
    assert params[0] == ["target-a", "target-b"]


def test_shipping_exact_target_set_preflight_rejects_partial_result() -> None:
    cursor = _Cursor(fetchalls=[[{"job_id": "target-a", "job_exists": True, "claimable": True}]])

    assert (
        asyncio.run(
            validate_compute_job_target_set(
                cursor,
                target_job_ids=("target-a", "target-b"),
            )
        )
        is False
    )


def test_exact_target_runner_never_falls_back_to_global_claim_after_race() -> None:
    cursor = _Cursor(
        fetchones=[
            None,
            _job("unknown-job", job_id="target-b"),
            {"job_id": "target-b"},
        ],
        fetchalls=[
            [
                {
                    "job_id": "target-a",
                    "job_exists": True,
                    "claimable": True,
                },
                {
                    "job_id": "target-b",
                    "job_exists": True,
                    "claimable": True,
                },
            ]
        ],
    )
    connection = _Connection(cursor)

    result = asyncio.run(
        run_compute_projection_jobs(
            connection,
            max_jobs=2,
            worker_id="exact-worker",
            target_job_ids=("target-a", "target-b"),
        )
    )

    assert [item.job_id for item in result.items] == ["target-b"]
    claim_calls = [
        (sql, params) for sql, params in cursor.calls if "from candidate" in sql.lower() and "returning job.*" in sql.lower()
    ]
    assert [params[0] for _sql, params in claim_calls] == [
        "target-a",
        "target-b",
    ]
    assert all("and candidate_job.job_id=%s" in sql for sql, _params in claim_calls)
    assert not any(
        "with candidate as" in sql.lower() and "and candidate_job.job_id=%s" not in sql
        for sql, _params in cursor.calls
    )


def test_exact_target_runner_uses_persisted_dependency_order() -> None:
    cursor = _Cursor(
        fetchones=[None, None],
        fetchalls=[
            [
                {
                    "job_id": "job-vendor",
                    "job_exists": True,
                    "claimable": True,
                },
                {
                    "job_id": "job-supplier",
                    "job_exists": True,
                    "claimable": True,
                },
            ]
        ],
    )
    connection = _Connection(cursor)

    asyncio.run(
        run_compute_projection_jobs(
            connection,
            max_jobs=2,
            worker_id="exact-worker",
            target_job_ids=("job-supplier", "job-vendor"),
        )
    )

    claim_calls = [
        (sql, params) for sql, params in cursor.calls if "from candidate" in sql.lower() and "returning job.*" in sql.lower()
    ]
    assert [params[0] for _sql, params in claim_calls] == [
        "job-vendor",
        "job-supplier",
    ]


def test_cancellation_monitor_stop_is_cooperative_and_leaves_no_task() -> None:
    from business_api.compute_projection_jobs import (
        _monitor_compute_job_cancellation,
        _stop_cancellation_monitor,
    )

    class Control:
        def __init__(self) -> None:
            self.started = asyncio.Event()
            self.release = asyncio.Event()
            self.cancelled = False
            self.finished = False

        async def observe_cancellation(self, _job_row) -> bool:
            self.started.set()
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
            self.finished = True
            return False

    async def exercise() -> tuple[Control, set[asyncio.Task]]:
        control = Control()
        cancel_observed = asyncio.Event()
        stop_requested = asyncio.Event()
        monitor = asyncio.create_task(
            _monitor_compute_job_cancellation(
                control,
                _job("recalculate_project_rollups"),
                cancel_observed,
                stop_requested,
            )
        )
        await control.started.wait()
        asyncio.get_running_loop().call_later(0.01, control.release.set)
        await _stop_cancellation_monitor(monitor, stop_requested=stop_requested)
        residual = {task for task in asyncio.all_tasks() if task is not asyncio.current_task()}
        return control, residual

    control, residual = asyncio.run(exercise())

    assert control.cancelled is False
    assert control.finished is True
    assert residual == set()


def test_contract_rollup_persists_allocated_and_unallocated_amounts() -> None:
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=[
            [
                {
                    "project_id": "project-1",
                    "project_number": "S0143",
                    "project_name": "N Capitol Ave, San Jose, CA 95127",
                    "raw_json": {},
                }
            ],
            [],  # No resubmissions.
            [
                {
                    "contract_id": "c1",
                    "project_id": "N Capitol Ave, San Jose, CA 95127",
                    "contract_no": "C-1",
                    "contract_name": "Framing",
                    "vendor_id": "v1",
                    "vendor_name": "Vendor",
                    "contract_status": "active",
                    "contract_amount": 100,
                    "allocated_amount": 75,
                    "line_count": 2,
                },
                {"contract_id": "bound", "project_id": "raw:N Capitol Ave, San Jose, CA 95127",
                 "source_bound": True, "allocated_amount": 1, "contract_amount": 1},
            ],
            [],
            [],
            [],
            [],  # Exact cost-code dictionary read for the source-aware matcher.
            [
                {
                    "contract_id": "removed-contract",
                    "project_id": "N Capitol Ave, San Jose, CA 95127",
                },
                {"contract_id": "bound", "project_id": "raw:N Capitol Ave, San Jose, CA 95127"},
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
    assert values["project_id"] == "project-1"
    assert values["allocated_amount"] == 75.0
    assert values["unallocated_amount"] == 25.0
    scoped_delete = next(
        call
        for call in cursor.calls
        if "delete from business_contract_rollup_rows" in call[0].lower()
    )
    assert "contract_id=any" in scoped_delete[0].lower()
    assert scoped_delete[1] == (
        "local",
        ["project-1"],
        ["c1", "removed-contract"],
    )
    assert not any(
        "update cloud_contract_ledger" in sql.lower()
        or "update cloud_contract_ledger_lines" in sql.lower()
        for sql, _params in cursor.calls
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
            [],  # No resubmissions.
            [
                {
                    "id": "contract-1",
                    "contract_name": "Framing",
                    "vendor_name": "Vendor One",
                    "project_id": "Project One",
                    "contract_amount": 100,
                    "signed_date": "2026-01-01",
                    "award_status": "中标",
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
        '[]',
        7,
    )
    attribution_query = next(
        sql.lower()
        for sql, _params in cursor.calls
        if "from business_flow_projection_leaf_rows leaf" in sql.lower()
    )
    assert "coalesce(source.is_deleted,0)=0" in attribution_query
    assert "cell.column='include_in_dynamic'" in attribution_query
    assert "'confirmed','suggested','manual_override','user'" in attribution_query
    assert "nullif(vendor.recognized_vendor_name,'')" in attribution_query
    assert "speed request" in attribution_query
    assert "as participates_in_cost" in attribution_query
    assert "not in ('rejected','recalled')" not in attribution_query


def test_contract_attribution_groups_one_contract_by_each_line_project() -> None:
    cursor = _Cursor(
        fetchalls=[
            [
                {
                    "row_id": "leaf-project-2",
                    "recognized_project_id": "project-2",
                    "project_name": "Project Two",
                    "cost_code": "01-00-0010",
                    "split_amount": 25,
                    "vendor_name": "Vendor One",
                    "detail": "framing",
                }
            ],
            [
                {
                    "project_id": "project-1",
                    "project_number": "P001",
                    "project_name": "Project One",
                    "raw_json": {},
                },
                {
                    "project_id": "project-2",
                    "project_number": "P002",
                    "project_name": "Project Two",
                    "raw_json": {},
                },
            ],
            [],  # No resubmissions.
            [
                {
                    "id": "contract-multi-project",
                    "contract_name": "Framing",
                    "vendor_name": "Vendor One",
                    "project_id": "project-1",
                    "line_project_id": "project-2",
                    "contract_amount": 100,
                    "signed_date": "2026-01-01",
                    "award_status": "中标",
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
            project_ids=("project-2",),
            output_revision=8,
        )
    )

    insert = next(
        params
        for sql, params in cursor.calls
        if "insert into business_contract_attribution_rows" in sql.lower()
    )
    assert insert == (
        "local",
        "leaf-project-2",
        "project-2",
        '["contract-multi-project"]',
        '[]',
        8,
    )
    contract_query = next(
        sql.lower()
        for sql, _params in cursor.calls
        if "from cloud_contract_ledger c" in sql.lower()
        and "business_contract_attribution_rows" not in sql.lower()
    )
    assert "l.project_id as line_project_id" in contract_query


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
                    "award_status": "中标",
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
                    "financial_authority_profile": "calculation_2_2_0_p1",
                    "budget_version_id": "budget-current",
                    "financial_by_cost_code_schema_version": COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION,
                    "financial_by_cost_code": [
                        {
                            "cost_code": "01-100",
                            "level": 2,
                            "budget_amount": 1000,
                            "incurred_amount": 400,
                            "paid_amount": 400,
                            "pending_amount": 600,
                            "dynamic_amount": 1000,
                        }
                    ],
                },
                "output_revision": 5,
            },
        ],
        fetchalls=[[{"cost_code": "WRONG", "dynamic_amount": 999, "row_count": 99}]],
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
    assert snapshot_insert[1][5] == "budget-current"
    assert snapshot["currency"] == "USD"
    assert snapshot["project_id"] == "project-1"
    assert snapshot["project_rollup_revision"] == 5
    assert snapshot["dynamic_by_cost_code"][0]["cost_code"] == "01-100"
    assert snapshot["dynamic_by_cost_code"][0]["dynamic_amount"] == 1000
    assert not any(
        "from business_flow_projection_leaf_rows" in sql.lower() for sql, _params in cursor.calls
    )
    assert any(
        "insert into business_report_capture_outputs" in sql.lower()
        for sql, _params in cursor.calls
    )


@pytest.mark.parametrize(
    ("values", "message"),
    [
        (
            {
                "budget_version_id": "budget-current",
                "financial_by_cost_code": [{"cost_code": "01-100"}],
            },
            "P1 financial profile",
        ),
        (
            {
                "financial_authority_profile": "calculation_2_2_0_p1",
                "financial_by_cost_code": [{"cost_code": "01-100"}],
            },
            "current budget version",
        ),
        (
            {
                "financial_authority_profile": "calculation_2_2_0_p1",
                "budget_version_id": "budget-current",
            },
            "cost-code financial facts",
        ),
    ],
)
def test_report_capture_rejects_non_authoritative_rollup_facts(
    values: dict[str, Any],
    message: str,
) -> None:
    values = {**values, "financial_by_cost_code_schema_version": COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION}
    cursor = _Cursor(
        fetchones=[
            None,
            {"revision": 6},
            {"values": values, "output_revision": 5},
        ],
    )

    with pytest.raises(ValueError, match=message):
        asyncio.run(
            capture_cost_report_snapshot(
                cursor,
                _job("capture_cost_report_snapshot"),
            )
        )

    assert not any(
        "insert into cloud_cost_snapshots" in sql.lower() for sql, _params in cursor.calls
    )


def test_project_rollup_persists_exact_cost_summary_values_and_revision() -> None:
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=_project_rollup_fetchalls(),
    )

    result = asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    assert result == ProjectRollupResult(output_revision=5, row_count=1)
    values = _published_project_values(cursor)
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
    assert values["financial_authority_profile"] == "calculation_2_2_0_p1"
    assert values["budget_version_id"] == "budget-current"
    assert values["financial_by_cost_code"]
    assert values["summary_show_in_cost_summary"] is True
    sql = "\n".join(statement.lower() for statement, _params in cursor.calls)
    assert "business_projection_revisions" in sql
    assert "scoped_flow as materialized" in sql
    assert "canonical_flow_cost_facts.v1" in sql
    assert "from canonical_flow_cost_facts fact" in sql
    assert "fact.include_in_dynamic='yes'" in sql
    assert "from business_flow_projection_leaf_rows" in sql
    assert "from cloud_off_process_cost" in sql
    assert "from cloud_off_process_payments" in sql
    assert "from cloud_project_budget_versions" in sql
    assert "is_current=1" in sql
    assert "max(budget_amount)" not in sql
    assert "speed request" in sql
    assert "'speed lark','ramp','payment - project expense (hard cost)'" in sql
    assert "not in ('rejected','recalled')" not in sql
    assert "'confirmed','suggested','manual_override','user'" in sql
    assert "from cloud_contract_ledger c" in sql
    assert "cloud_contract_ledger_lines l" in sql
    assert "vendor_override.column_key='recognized_vendor_id'" in sql
    assert "override_vendor.vendor_name" in sql
    assert "include_in_dynamic" in sql
    assert "not in ('no','false','0','否')" in sql
    assert "coalesce(nullif(parent.amount,''),'0')::numeric" in sql
    assert "from split_rows" not in sql
    assert "from cloud_cost_snapshots" not in sql
    assert "insert into business_project_rollup_outputs" in sql


def test_hidden_project_retains_source_without_creating_a_financial_value() -> None:
    source = _project_source_row()
    source["cost_owner"] = ""
    source["show_in_cost_summary"] = "否"
    cursor = _Cursor(
        fetchones=[None, {"revision": 0}],
        fetchalls=[[source]],
    )

    result = asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    assert result == ProjectRollupResult(output_revision=1, row_count=0)
    statements = [sql.lower() for sql, _ in cursor.calls]
    assert any("insert into business_project_rollup_outputs" in sql for sql in statements)
    assert not any("insert into business_project_financial_versions" in sql or
                   "delete from source_transactions" in sql for sql in statements)


def test_project_rollup_fails_closed_with_multiple_current_budget_versions() -> None:
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=[
            [_project_source_row()],
            [_project_budget_version(), _project_budget_version()],
        ],
    )

    with pytest.raises(
        FinancialAuthorityError,
        match="at most one active current budget version",
    ):
        asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    assert not any(
        any("insert into " + table in sql.lower() for table in (
            "business_project_rollup_snapshot_rows", "business_project_financial_versions",
            "business_project_financial_publications"))
        for sql, _params in cursor.calls
    )


def test_project_rollup_uses_legacy_budget_when_workbook_version_is_missing() -> None:
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=_project_rollup_fetchalls(
            budget_rows=[],
            legacy_budget_rows=[
                {
                    "project_id": "project-1",
                    "scope_cost_code": "01-10-0010",
                    "budget_amount": 400,
                }
            ],
        ),
    )

    asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    values = _published_project_values(cursor)
    assert values["summary_budget_amount"] == 400.0
    assert values["budget_version_id"] == ""


def test_legacy_budget_fallback_distinguishes_blank_from_explicit_zero() -> None:
    result = _legacy_budget_rows_by_project(
        [
            {
                "project_id": "project-blank",
                "scope_cost_code": "01-10-0010",
                "budget_amount": 0,
                "budget_value_count": 0,
            },
            {
                "project_id": "project-zero",
                "scope_cost_code": "01-10-0010",
                "budget_amount": 0,
                "budget_value_count": 1,
            },
        ],
        _cost_code_index([{"code": "01-10-0010", "level": 3, "sort_index": 1}]),
    )

    assert "project-blank" not in result
    assert result == {"project-zero": {"01-10-0010": Decimal("0")}}


def test_project_rollup_prefers_current_workbook_budget_over_legacy_rows() -> None:
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=_project_rollup_fetchalls(
            legacy_budget_rows=[
                {
                    "project_id": "project-1",
                    "scope_cost_code": "01-10-0010",
                    "budget_amount": 400,
                }
            ],
        ),
    )

    asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    values = _published_project_values(cursor)
    assert values["summary_budget_amount"] == 1000.0
    assert values["budget_version_id"] == "budget-current"


def test_project_rollup_uses_zero_budget_without_any_budget_authority_row() -> None:
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=_project_rollup_fetchalls(budget_rows=[]),
    )

    asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    values = _published_project_values(cursor)
    assert values["summary_budget_amount"] == 0.0
    assert values["budget_version_id"] == ""


def test_project_rollup_explicit_zero_detail_preserves_source_parent_and_project_total() -> None:
    budget = _project_budget_version(budget_amount=1000)
    budget["snapshot_json"] = {
        "values": [
            ["01-10-0000", "1000"],
            ["01-10-0010", "0"],
        ],
        "outline": [1, 2],
    }
    budget["recognized_json"] = {
        "0": {"cost_code": "01-10-0000"},
        "1": {"cost_code": "01-10-0010"},
    }
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=_project_rollup_fetchalls(budget_rows=[budget]),
    )

    asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    values = _published_project_values(cursor)
    assert values["summary_budget_amount"] == 1000.0
    assert values["budget_source_declared_total"] == 1000.0
    assert values["budget_cost_code_allocation_total"] == 0.0
    assert values["budget_cost_code_allocation_strategy"] == "source_preserved"
    assert values["summary_pending_cost"] == 750.0
    assert values["summary_dynamic_cost"] == 1000.0
    assert values["summary_budget_overrun"] == 0.0
    by_code = {row["cost_code"]: row for row in values["financial_by_cost_code"]}
    assert by_code["01-10-0010"]["own_budget_amount"] == 0.0
    assert by_code["01-10-0010"]["budget_amount"] == 0.0
    assert by_code["01-10-0000"]["budget_amount"] == 1000.0
    assert by_code["01-10-0000"]["own_budget_amount"] == 1000.0
    assert by_code["01-00-0000"]["budget_amount"] == 1000.0
    assert by_code["01-00-0000"]["budget_overrun"] is None


def test_project_rollup_uses_one_p1_fact_set_for_contract_flow_and_off_process() -> None:
    budget = _project_budget_version(budget_amount=200)
    budget["snapshot_json"] = {
        "values": [
            ["01-10-0010", "100"],
            ["02-20-0010", "100"],
        ]
    }
    budget["recognized_json"] = {
        "0": {"cost_code": "01-10-0010"},
        "1": {"cost_code": "02-20-0010"},
    }
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=[
            [_project_source_row()],
            [budget],
            [
                {
                    "project_id": "project-1",
                    "cost_code": "01-10-0010 Contract work",
                    "contract_ids_json": '["contract-1"]',
                    "paid_amount": 120,
                    "row_count": 3,
                }
            ],
            [
                {
                    "project_id": "project-1",
                    "cost_code": "02-20-0010",
                    "incurred_amount": 50,
                    "paid_amount": 20,
                    "row_count": 1,
                }
            ],
            [
                {
                    "code": "01-10-0010",
                    "description": "Contract work",
                    "level": 3,
                    "sort_index": 1,
                },
                {
                    "code": "02-20-0010",
                    "description": "Direct work",
                    "level": 3,
                    "sort_index": 2,
                },
            ],
            [
                {
                    "contract_id": "contract-1",
                    "contract_name": "Contract work",
                    "vendor_name": "Vendor",
                    "contract_amount": 100,
                    "signed_date": "2026-01-01",
                    "contracting_method": "",
                    "award_status": "已中标",
                    "contract_project_id": "project-1",
                    "line_id": "line-1",
                    "line_project_id": "project-1",
                    "scope_cost_code": "01-10-0010",
                    "split_amount": 100,
                }
            ],
            [],
            [{"project_id": "project-1", "values": {"summary_project_id": "project-1"}}],
        ],
    )

    asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    values = _published_project_values(cursor)
    assert values["summary_budget_amount"] == 200.0
    assert values["summary_incurred_cost"] == 170.0
    assert values["summary_paid_amount"] == 140.0
    assert values["summary_pending_cost"] == 50.0
    assert values["summary_dynamic_cost"] == 220.0
    assert values["summary_remaining_payment"] == 80.0
    assert values["summary_budget_overrun"] == 20.0
    by_code = {
        row["cost_code"]: row for row in values["financial_by_cost_code"] if row["level"] == 3
    }
    assert by_code["01-10-0010"]["incurred_amount"] == 120.0
    assert by_code["01-10-0010"]["paid_amount"] == 120.0
    assert by_code["01-10-0010"]["row_count"] == 3
    assert by_code["02-20-0010"]["incurred_amount"] == 50.0
    assert by_code["02-20-0010"]["paid_amount"] == 20.0
    assert by_code["02-20-0010"]["row_count"] == 1


def test_project_rollup_applies_cost_code_overrides_with_exact_l1_precedence() -> None:
    budget = _project_budget_version(budget_amount=200)
    budget["snapshot_json"] = {
        "values": [
            ["01-10-0010", "100"],
            ["01-20-0010", "100"],
        ]
    }
    budget["recognized_json"] = {
        "0": {"cost_code": "01-10-0010"},
        "1": {"cost_code": "01-20-0010"},
    }
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=[
            [_project_source_row()],
            [budget],
            [
                {
                    "project_id": "project-1",
                    "cost_code": "01-10-0010",
                    "paid_amount": 40,
                    "row_count": 1,
                },
                {
                    "project_id": "project-1",
                    "cost_code": "01-20-0010",
                    "paid_amount": 10,
                    "row_count": 1,
                },
            ],
            [],
            [
                {"code": "01-00-0000", "level": 1, "sort_index": 1},
                {"code": "01-10-0000", "level": 2, "sort_index": 2},
                {"code": "01-10-0010", "level": 3, "sort_index": 3},
                {"code": "01-20-0000", "level": 2, "sort_index": 4},
                {"code": "01-20-0010", "level": 3, "sort_index": 5},
                {"code": "02-30-0010", "level": 3, "sort_index": 6},
                {"code": "03-40-0000", "level": 2, "sort_index": 7},
            ],
            [],
            [
                {
                    "project_id": "project-1",
                    "cost_code": "01-10-0010",
                    "field_key": "incurred",
                    "override_value": "70",
                    "revision": 3,
                },
                {
                    "project_id": "project-1",
                    "cost_code": "01-00-0000",
                    "field_key": "unincurred",
                    "override_value": "300",
                    "revision": 4,
                },
                {
                    "project_id": "project-1",
                    "cost_code": "01-00-0000",
                    "field_key": "unincurred_remark",
                    "override_value": "Owner plan",
                    "revision": 5,
                },
                {
                    "project_id": "project-1",
                    "cost_code": "01-10-0000",
                    "field_key": "unincurred",
                    "override_value": "25",
                    "revision": 6,
                },
                {
                    "project_id": "project-1",
                    "cost_code": "02-30-0010",
                    "field_key": "unincurred",
                    "override_value": "0",
                    "revision": 7,
                },
                {
                    "project_id": "project-1",
                    "cost_code": "03-40-0000",
                    "field_key": "unincurred",
                    "override_value": "0",
                    "revision": 8,
                },
            ],
            [{"project_id": "project-1", "values": {"summary_project_id": "project-1"}}],
        ],
    )

    asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    values = _published_project_values(cursor)
    assert (
        values["financial_by_cost_code_schema_version"]
        == COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
    )
    assert values["summary_incurred_cost"] == 50.0
    assert values["summary_pending_cost"] == 300.0
    assert values["summary_dynamic_cost"] == 350.0
    assert values["summary_remaining_payment"] == 300.0
    assert values["summary_budget_overrun"] == 150.0
    assert values["summary_budget_surplus"] == 0.0
    by_code = {row["cost_code"]: row for row in values["financial_by_cost_code"]}
    leaf = by_code["01-10-0010"]
    assert leaf["incurred_amount"] == 40.0
    assert leaf["own_incurred_amount"] == 40.0
    assert leaf["incurred_override_value"] == "70"
    assert leaf["incurred_override_revision"] == 3
    l1 = by_code["01-00-0000"]
    assert l1["pending_amount"] == 300.0
    assert l1["pending_override_value"] == "300"
    assert l1["pending_remark"] == "Owner plan"
    assert l1["pending_remark_override_value"] == "Owner plan"
    assert l1["pending_footer_owner"] is True
    assert l1["footer_pending_amount"] == 300.0
    # Formula-incurred history remains audit-only.  The locked L1 amount is a
    # cascade boundary, so the independently retained L2 lock stays visible
    # without replacing its locked ancestor.
    assert l1["budget_overrun"] == 150.0
    assert l1["budget_surplus"] is None
    assert l1["footer_budget_overrun"] == 150.0
    assert l1["footer_budget_surplus"] == 0.0
    l2 = by_code["01-10-0000"]
    assert l2["pending_override_value"] == "25"
    assert l2["pending_amount"] == 25.0
    assert l2["pending_footer_owner"] is False
    assert l2["footer_pending_amount"] == 0.0
    # An otherwise empty L3 historical lock is not a current financial row.
    assert "02-30-0010" not in by_code
    assert by_code["03-40-0000"]["pending_override_value"] == "0"
    assert by_code["03-40-0000"]["pending_override_revision"] == 8
    override_query = next(
        sql.lower()
        for sql, params in cursor.calls
        if "from cloud_cost_code_overrides" in sql.lower() and params == ("local", ["project-1"])
    )
    assert "field_key in ('incurred','incurred_manual','unincurred','unincurred_remark')" in (override_query)
    assert "coalesce(is_deleted,0)=0" in override_query


def test_project_rollup_preserves_blank_pending_override_with_l1_footer() -> None:
    budget = _project_budget_version(budget_amount=200)
    budget["snapshot_json"] = {
        "values": [
            ["01-10-0010", "100"],
            ["01-20-0010", "100"],
        ]
    }
    budget["recognized_json"] = {
        "0": {"cost_code": "01-10-0010"},
        "1": {"cost_code": "01-20-0010"},
    }
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=[
            [_project_source_row()],
            [budget],
            [
                {
                    "project_id": "project-1",
                    "cost_code": "01-10-0010",
                    "paid_amount": 40,
                    "row_count": 1,
                },
                {
                    "project_id": "project-1",
                    "cost_code": "01-20-0010",
                    "paid_amount": 10,
                    "row_count": 1,
                },
            ],
            [],
            [
                {"code": "01-00-0000", "level": 1, "sort_index": 1},
                {"code": "01-10-0000", "level": 2, "sort_index": 2},
                {"code": "01-10-0010", "level": 3, "sort_index": 3},
                {"code": "01-20-0000", "level": 2, "sort_index": 4},
                {"code": "01-20-0010", "level": 3, "sort_index": 5},
            ],
            [],
            [
                {
                    "project_id": "project-1",
                    "cost_code": "01-00-0000",
                    "field_key": "unincurred",
                    "override_value": "",
                    "revision": 4,
                },
                {
                    "project_id": "project-1",
                    "cost_code": "01-10-0000",
                    "field_key": "unincurred",
                    "override_value": "",
                    "revision": 5,
                },
            ],
            [{"project_id": "project-1", "values": {"summary_project_id": "project-1"}}],
        ],
    )

    asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    values = _published_project_values(cursor)
    by_code = {row["cost_code"]: row for row in values["financial_by_cost_code"]}
    assert by_code["01-10-0000"]["pending_override_value"] == ""
    assert by_code["01-10-0000"]["pending_amount"] == 60.0
    assert by_code["01-10-0000"]["footer_pending_amount"] == 0.0
    assert by_code["01-00-0000"]["pending_override_value"] == ""
    assert by_code["01-00-0000"]["pending_amount"] == 150.0
    assert by_code["01-00-0000"]["pending_footer_owner"] is True
    assert by_code["01-00-0000"]["footer_pending_amount"] == 150.0
    assert values["summary_pending_cost"] == 150.0


def test_project_rollup_restores_blank_incurred_and_rolls_pending_to_l1() -> None:
    budget = _project_budget_version(budget_amount=100)
    budget["snapshot_json"] = {"values": [["01-10-0010", "100"]]}
    budget["recognized_json"] = {"0": {"cost_code": "01-10-0010"}}
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=[
            [_project_source_row()],
            [budget],
            [
                {
                    "project_id": "project-1",
                    "cost_code": "01-10-0010",
                    "paid_amount": 40,
                    "row_count": 1,
                }
            ],
            [],
            [
                {"code": "01-00-0000", "level": 1, "sort_index": 1},
                {"code": "01-10-0000", "level": 2, "sort_index": 2},
                {"code": "01-10-0010", "level": 3, "sort_index": 3},
            ],
            [],
            [
                {
                    "project_id": "project-1",
                    "cost_code": "01-10-0010",
                    "field_key": "incurred",
                    "override_value": "",
                    "revision": 7,
                },
                {
                    "project_id": "project-1",
                    "cost_code": "01-10-0000",
                    "field_key": "unincurred",
                    "override_value": "25",
                    "revision": 8,
                },
            ],
            [{"project_id": "project-1", "values": {"summary_project_id": "project-1"}}],
        ],
    )

    asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    values = _published_project_values(cursor)
    by_code = {row["cost_code"]: row for row in values["financial_by_cost_code"]}
    leaf = by_code["01-10-0010"]
    assert leaf["incurred_override_value"] == ""
    assert leaf["incurred_override_revision"] == 7
    assert leaf["incurred_amount"] == 40.0
    assert leaf["own_incurred_amount"] == 40.0
    l2 = by_code["01-10-0000"]
    assert l2["pending_override_value"] == "25"
    assert l2["pending_override_revision"] == 8
    assert l2["pending_amount"] == 25.0
    assert l2["pending_footer_owner"] is False
    assert l2["footer_pending_amount"] == 0.0
    l1 = by_code["01-00-0000"]
    assert l1["pending_amount"] == 25.0
    assert l1["pending_footer_owner"] is True
    assert l1["footer_pending_amount"] == 25.0
    assert values["summary_incurred_cost"] == 40.0
    assert values["summary_pending_cost"] == 25.0
    assert values["summary_dynamic_cost"] == 65.0


def test_project_rollup_rejects_cross_project_cost_code_override_rows() -> None:
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=[
            [_project_source_row()],
            [_project_budget_version()],
            [],
            [],
            [{"code": "01-10-0010", "level": 3, "sort_index": 1}],
            [],
            [
                {
                    "project_id": "project-2",
                    "cost_code": "01-10-0010",
                    "field_key": "incurred",
                    "override_value": "999",
                    "revision": 1,
                }
            ],
        ],
    )

    with pytest.raises(
        FinancialAuthorityError,
        match="cost-code override project scope",
    ):
        asyncio.run(
            rebuild_project_rollup(
                cursor,
                _job("recalculate_project_rollups"),
            )
        )

    assert not any(
        any("insert into " + table in sql.lower() for table in (
            "business_project_rollup_snapshot_rows", "business_project_financial_versions",
            "business_project_financial_publications"))
        for sql, _params in cursor.calls
    )


def test_project_rollup_ignores_project_pending_amount_but_preserves_note() -> None:
    source = _project_source_row()
    source.update(
        override_pending_cost="125.50",
        override_pending_cost_note="User forecast",
        override_pending_cost_revision=7,
        override_pending_cost_note_revision=8,
    )
    budget_version = {
        **_project_budget_version(budget_amount=200),
        "snapshot_json": {
            "values": [
                ["01-10-0010", "100"],
                ["02-20-0010", "100"],
            ],
        },
        "recognized_json": {
            "0": {"cost_code": "01-10-0010"},
            "1": {"cost_code": "02-20-0010"},
        },
    }
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=[
            [source],
            [budget_version],
            [
                {
                    "project_id": "project-1",
                    "cost_code": "01-10-0010",
                    "paid_amount": 120,
                    "row_count": 1,
                },
                {
                    "project_id": "project-1",
                    "cost_code": "02-20-0010",
                    "paid_amount": 20,
                    "row_count": 1,
                },
            ],
            [],
            [
                {"code": "01-00-0000", "level": 1, "sort_index": 1},
                {"code": "01-10-0000", "level": 2, "sort_index": 2},
                {"code": "01-10-0010", "level": 3, "sort_index": 3},
                {"code": "02-00-0000", "level": 1, "sort_index": 4},
                {"code": "02-20-0000", "level": 2, "sort_index": 5},
                {"code": "02-20-0010", "level": 3, "sort_index": 6},
            ],
            [],
            [
                {
                    "project_id": "project-1",
                    "cost_code": "02-00-0000",
                    "field_key": "unincurred",
                    "override_value": "10",
                    "revision": 9,
                }
            ],
            [],
            [],
            [{"project_id": "project-1", "values": {"summary_project_id": "project-1"}}],
        ],
    )

    asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    values = _published_project_values(cursor)
    assert values["summary_pending_cost"] == 10.0
    assert values["summary_pending_cost_note"] == "User forecast"
    assert values["summary_dynamic_cost"] == 150.0
    assert values["summary_remaining_payment"] == 10.0
    assert values["summary_budget_overrun"] == 20.0
    assert values["summary_budget_surplus"] == 70.0
    by_code = {row["cost_code"]: row for row in values["financial_by_cost_code"]}
    assert by_code["01-00-0000"]["budget_overrun"] == 20.0
    assert by_code["01-00-0000"]["budget_surplus"] is None
    assert by_code["02-00-0000"]["budget_overrun"] is None
    assert by_code["02-00-0000"]["budget_surplus"] == 70.0
    level_one = [row for row in by_code.values() if row["level"] == 1]
    assert sum(float(row["footer_budget_overrun"] or 0) for row in level_one) == 20.0
    assert sum(float(row["footer_budget_surplus"] or 0) for row in level_one) == 70.0
    sql = "\n".join(statement.lower() for statement, _params in cursor.calls)
    assert "cloud_project_cost_overrides pending_override" in sql
    assert "cloud_project_cost_overrides pending_note_override" in sql


def test_project_rollup_persists_source_tokens_from_authoritative_flow_rows() -> None:
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=_project_rollup_fetchalls(
            source_token_rows=[
                {
                    "project_id": "project-1",
                    "desc_project": "Project Token",
                    "desc_project_addr": "Project Token|Alternate Token",
                    "sw_project_addr": "",
                    "raw_json": {},
                },
                {
                    "project_id": "project-1",
                    "desc_project": "project token",
                    "desc_project_addr": "",
                    "sw_project_addr": "",
                    "raw_json": {},
                },
            ]
        ),
    )

    asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups")))

    values = _published_project_values(cursor)
    assert values["summary_source_project_tokens"] == [
        "Alternate Token",
        "Project Token",
    ]
    source_query = next(
        sql for sql, _params in cursor.calls if "scoped_flow as materialized" in sql.lower()
    )
    assert "from business_flow_projection_leaf_rows" in source_query.lower()
    assert "from business_flow_projection_rows" not in source_query.lower()
    assert "select distinct" in source_query.lower()
    assert "is_leaf=true" in source_query.lower()
    assert "recognized_project_state in" in source_query.lower()
    assert "include_in_dynamic" not in source_query.lower()
    assert "output_revision" not in source_query.lower()
    assert "join source_transactions source" in source_query.lower()
    assert "source.org_id=flow.org_id" in source_query.lower()
    assert "source.source_key=flow.source_key" in source_query.lower()
    assert "source.record_key=flow.record_key" in source_query.lower()
    assert "where coalesce(source.is_deleted,0)=0" in source_query.lower()
    assert "order by flow.recognized_project_id,flow.source_key,flow.record_key" in source_query.lower()
    projection = """case when jsonb_typeof(source.raw_json)='object' then jsonb_build_object(
          'source_project_token',source.raw_json->'source_project_token',
          'source_project_text',source.raw_json->'source_project_text')
          else source.raw_json end as raw_json"""
    assert " ".join(projection.split()) in source_query


@pytest.mark.parametrize("raw", [
    {},
    {"source_project_token": None, "source_project_text": None},
    {"source_project_token": "", "source_project_text": False},
    {"source_project_token": " Raw Token | Unicode 项目 ", "source_project_text": "Text Token|Raw Token"},
    {"source_project_token": 0, "source_project_text": 123},
    {"source_project_token": ["Array Token", None, True], "source_project_text": {"address": "Object Token"}},
    '{"source_project_token":"Legacy Token","source_project_text":"Legacy Text|Raw Token"}',
    '"Scalar Text"',
    "invalid json",
    "",
    None,
    ["Not a token", {"source_project_token": "Not top-level"}],
    True,
    123,
])
def test_summary_source_token_projection_preserves_consumer_semantics(raw) -> None:
    # Only these two top-level raw values reach source_project_tokens. In
    # particular, a JSON string containing an object must still be decoded by
    # that consumer, rather than treated as an object by the SQL projection.
    if isinstance(raw, dict):
        raw = {**raw, "_original_form": {"source_project_token": "Nested ignored token"},
               "__payment_capture_new_only": None, "__payment_capture_file": "capture/path",
               "capture": ["ignored payload"] * 1000}
        projected = {key: raw.get(key) for key in ("source_project_token", "source_project_text")}
        assert len(json.dumps(projected)) < len(json.dumps(raw)) / 10
    else:
        projected = raw
    source = {"project_id": "project-1", "desc_project": "Typed Token",
              "desc_project_addr": "Address Token|Typed Token", "sw_project_addr": "SW Token",
              "raw_json": raw}
    expected = tuple(sorted(source_project_tokens(source), key=str.casefold))
    cursor = _Cursor(fetchalls=[[{**source, "raw_json": projected}]])

    actual = asyncio.run(_load_summary_source_project_tokens(cursor, ("project-1",)))

    assert actual == {"project-1": expected}
    assert len(cursor.calls) == 1
    assert cursor.calls[0][1] == ("local", ["project-1"])


def test_summary_source_tokens_empty_scope_never_reads_sources() -> None:
    cursor = _Cursor()
    assert asyncio.run(_load_summary_source_project_tokens(cursor, ())) == {}
    assert cursor.calls == []


def test_scoped_project_rollup_copies_forward_unchanged_projects_into_one_revision() -> None:
    copied_values = {"summary_project_id": "project-2", "summary_dynamic_cost": "200.25"}
    prior_rows = [{"project_id": "project-2", "values": copied_values}]
    prior_output = {"storage_schema": "legacy", "content_hash_schema": "project_values.v1",
                    "row_count": 1, "content_hash": canonical_content_hash(prior_rows)}
    cursor = _Cursor(fetchones=[None, {"revision": 4}, prior_output],
                     fetchalls=_project_rollup_fetchalls(snapshot_rows=prior_rows))
    result = asyncio.run(rebuild_project_rollup(cursor,
        _job("recalculate_project_rollups", project_ids=["project-1"])))
    assert result == ProjectRollupResult(output_revision=5, row_count=2)
    assert _assert_publication_identity(cursor) == {"project-1": 5, "project-2": 4}
    assert _published_project_values(cursor, "project-2") == {**copied_values, "financial_output_revision": 4}
    assert _published_project_values(cursor)["summary_dynamic_cost"] == 1000.0
    deletes = [(sql, params) for sql, params in cursor.calls if sql.startswith("delete from business_project_financial_heads")]
    assert len(deletes) == 1 and "project_id<>all(%s::text[])" in deletes[0][0]
    assert deletes[0][1] == ("local", ["project-1", "project-2"])
    assert not any(sql.startswith("delete from business_project_financial_versions") for sql, _ in cursor.calls)

    no_project_cursor = _Cursor(
        fetchones=[None, {"output_revision": 9},
                   {"project_ids": [], "request_scope": {"source_records": [{"source_key": "speed_lark", "record_key": "row-1"}]}},
                   {"revision": 4}, prior_output],
        fetchalls=[prior_rows])
    no_project_result = asyncio.run(rebuild_project_rollup(no_project_cursor,
        _job("recalculate_project_rollups", operation_id="operation-1", project_ids=[],
             request_scope={"source_records": [{"source_key": "speed_lark", "record_key": "row-1"}]})))
    assert no_project_result == ProjectRollupResult(output_revision=5, row_count=1)
    sql = "\n".join(statement.lower() for statement, _ in no_project_cursor.calls)
    assert "job_type='recalculate_supplier_rollups'" in sql
    assert "select project_ids,request_scope from business_compute_jobs" in sql
    assert _assert_publication_identity(no_project_cursor) == {"project-2": 4}
    assert _published_project_values(no_project_cursor, "project-2") == {**copied_values, "financial_output_revision": 4}


def test_full_project_rollup_replaces_all_current_rows_and_preserves_snapshot_identity() -> None:
    retired = [{"project_id": "project-2", "values": {"summary_dynamic_cost": "200.25"}}]
    prior = {"storage_schema": "legacy", "content_hash_schema": "project_values.v1",
             "row_count": 1, "content_hash": canonical_content_hash(retired)}
    cursor = _Cursor(fetchones=[None, {"revision": 4}, prior],
                     fetchalls=_project_rollup_fetchalls(snapshot_rows=retired))
    result = asyncio.run(rebuild_project_rollup(cursor, _job("recalculate_project_rollups", project_ids=[])))
    assert result == ProjectRollupResult(output_revision=5, row_count=1)
    assert _assert_publication_identity(cursor) == {"project-1": 5}
    assert _published_project_values(cursor)["summary_dynamic_cost"] == 1000.0
    current_delete, = [(sql, params) for sql, params in cursor.calls
                       if sql.startswith("delete from business_project_financial_heads")]
    assert "project_id<>all(%s::text[])" in current_delete[0]
    assert current_delete[1] == ("local", ["project-1"])
    assert not any(sql.startswith("delete from business_project_financial_versions") for sql, _ in cursor.calls)


def test_stale_project_rollup_cannot_advance_current_pointer() -> None:
    cursor = _Cursor(
        fetchones=[None, {"revision": 4}],
        fetchalls=_project_rollup_fetchalls(),
    )
    cursor.rowcount = 0

    with pytest.raises(RuntimeError, match="stale financial publication cannot advance the current pointer"):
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
    ("cache_scopes", "project_ids", "expected_scope"),
    [
        (["source", "project", "global"], ["project-1"], "__org__"),
        (["project"], ["project-1"], "project-1"),
        (["vendor", "project"], ["project-1"], "__org__"),
        ([], [], "__org__"),
    ],
)
def test_projection_completion_publishes_one_atomic_scope_event(
    cache_scopes: list[str],
    project_ids: list[str],
    expected_scope: str,
) -> None:
    job = _job(
        "recalculate_project_rollups",
        project_ids=project_ids,
        audit_id="audit-source",
        operation_id="operation-source",
        diagnostics_id="diagnostics-source",
        cache_scopes=cache_scopes,
        source_key="ramp",
        source_batch_id="batch-ramp",
    )
    cursor = _Cursor(
        fetchones=[
            {"output_revision": 5},
            {"event_sequence": 51},
        ]
    )

    asyncio.run(
        complete_compute_job(
            cursor,
            job,
            ProjectRollupResult(output_revision=5, row_count=2),
        )
    )

    event_sql, event_params = next(
        (sql, params)
        for sql, params in cursor.calls
        if "insert into business_change_events" in sql.lower()
    )
    assert "pg_notify(" in event_sql.lower()
    assert "on conflict(event_id) do nothing" in event_sql.lower()
    assert "do update" not in event_sql.lower()
    assert event_params[0] == "audit-source"
    event_identity = json.dumps(
        [job["job_id"], 5, expected_scope],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    assert event_params[1] == (
        "projection-" + hashlib.sha256(event_identity.encode("utf-8")).hexdigest()
    )
    assert event_params[2] == expected_scope
    assert event_params[3] == f"job:{job['job_id']}:{expected_scope}"
    assert event_params[4:9] == (
        "operation-source",
        "diagnostics-source",
        job["job_id"],
        "recalculate_project_rollups",
        5,
    )
    authoritative = getattr(event_params[9], "obj", None)
    assert authoritative == {
        "event_kind": "projection_job_completed",
        "job_id": job["job_id"],
        "job_type": "recalculate_project_rollups",
        "status": "succeeded",
        "output_revision": 5,
        "source_key": "ramp",
        "source_batch_id": "batch-ramp",
        "cache_scopes": sorted(set(cache_scopes)),
        "project_ids": sorted(set(project_ids)),
    }
    assert event_params[10] == canonical_content_hash(authoritative)


def _persisted_projection_event(
    job: dict[str, Any],
    *,
    scope_key: str = "__org__",
    output_revision: int = 5,
) -> dict[str, Any]:
    authoritative = {
        "event_kind": "projection_job_completed",
        "job_id": job["job_id"],
        "job_type": job["job_type"],
        "status": "succeeded",
        "output_revision": output_revision,
        "source_key": str(job.get("source_key") or ""),
        "source_batch_id": str(job.get("source_batch_id") or ""),
        "cache_scopes": sorted(set(job.get("cache_scopes") or [])),
        "project_ids": sorted(set(job.get("project_ids") or [])),
    }
    identity = json.dumps(
        [job["job_id"], output_revision, scope_key],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return {
        "event_id": "projection-" + hashlib.sha256(identity.encode("utf-8")).hexdigest(),
        "org_id": "local",
        "scope_key": scope_key,
        "audit_id": f"job:{job['job_id']}:{scope_key}",
        "operation_id": str(job.get("operation_id") or ""),
        "diagnostics_id": str(job.get("diagnostics_id") or ""),
        "operation": "projection_job_completed",
        "entity_type": "compute_job",
        "entity_id": job["job_id"],
        "field_key": job["job_type"],
        "revision_scope": "collection",
        "revision": output_revision,
        "actor_id": "actor-1",
        "actor_display_name": "actor-1",
        "authoritative_result": authoritative,
        "content_hash": canonical_content_hash(authoritative),
        "is_deleted": False,
        "expected_actor_id": "actor-1",
    }


def test_projection_completion_reuses_identical_immutable_event_without_notify() -> None:
    job = _job(
        "recalculate_project_rollups",
        audit_id="audit-source",
        operation_id="operation-source",
        diagnostics_id="diagnostics-source",
        cache_scopes=["source", "project", "global"],
        source_key="ramp",
        source_batch_id="batch-ramp",
    )
    existing = _persisted_projection_event(job)
    cursor = _Cursor(
        fetchones=[
            {"output_revision": 5},
            None,
            existing,
        ]
    )

    asyncio.run(
        complete_compute_job(
            cursor,
            job,
            ProjectRollupResult(output_revision=5, row_count=2),
        )
    )

    event_calls = [
        sql.lower() for sql, _params in cursor.calls if "business_change_events" in sql.lower()
    ]
    assert len(event_calls) == 2
    assert "on conflict(event_id) do nothing" in event_calls[0]
    assert "where event_id=%s" in event_calls[1]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("scope_key", "wrong-project"),
        ("audit_id", "wrong-audit"),
        ("operation", "wrong-operation"),
        ("actor_id", "wrong-actor"),
        ("content_hash", "0" * 64),
        ("is_deleted", True),
    ],
)
def test_projection_completion_rejects_conflicting_immutable_event(
    field: str,
    value: Any,
) -> None:
    job = _job(
        "recalculate_project_rollups",
        audit_id="audit-source",
        operation_id="operation-source",
        diagnostics_id="diagnostics-source",
        cache_scopes=["source", "project", "global"],
        source_key="ramp",
        source_batch_id="batch-ramp",
    )
    existing = _persisted_projection_event(job)
    existing[field] = value
    cursor = _Cursor(
        fetchones=[
            {"output_revision": 5},
            None,
            existing,
        ]
    )

    with pytest.raises(
        RuntimeError,
        match="projection change event replay mismatch",
    ):
        asyncio.run(
            complete_compute_job(
                cursor,
                job,
                ProjectRollupResult(output_revision=5, row_count=2),
            )
        )


def test_ai_projection_completion_does_not_duplicate_handler_change_events() -> None:
    result = ApplyAiCostAnalysisResult(
        output_revision=5,
        row_count=2,
        analysis_revision=8,
        event_sequences=(42, 43),
    )
    cursor = _Cursor(
        fetchones=[
            {
                "output_revision": 5,
                "row_count": 2,
                "analysis_revision": 8,
                "event_sequences": [42, 43],
            }
        ]
    )

    asyncio.run(
        complete_compute_job(
            cursor,
            _job(APPLY_AI_COST_ANALYSIS_JOB_TYPE),
            result,
        )
    )

    assert not any(
        "insert into business_change_events" in sql.lower() for sql, _params in cursor.calls
    )


def test_cost_code_no_change_scan_does_not_publish_positive_old_revision() -> None:
    result = CostCodeProjectionScanResult(
        output_revision=5,
        scanned_records=30_685,
        changed_records=0,
        affected_project_ids=(),
        candidate_revision=17,
        candidate_hash="dictionary-17",
        master_revision=4,
        master_hash="master-4",
        rules_version="split-engine-v1",
        superseded=True,
    )
    cursor = _Cursor(
        fetchones=[
            {
                "output_revision": 5,
                "scanned_records": 30_685,
                "changed_records": 0,
                "affected_project_ids": [],
                "candidate_revision": 17,
                "candidate_hash": "dictionary-17",
                "master_revision": 4,
                "master_hash": "master-4",
                "rules_version": "split-engine-v1",
                "superseded": True,
            }
        ]
    )

    asyncio.run(
        complete_compute_job(
            cursor,
            _job(COST_CODE_SCAN_JOB_TYPE),
            result,
        )
    )

    assert not any(
        "insert into business_change_events" in sql.lower() for sql, _params in cursor.calls
    )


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
    fetchones = [
        job,
        {"job_id": job["job_id"]},
        job,
        manifest,
    ]
    if isinstance(handler_result, (ProjectRollupResult, VendorResolutionResult, SupplierRollupResult)):
        # No prior typed output; the following job row is the separate live-lease read.
        fetchones.insert(2, None)
    if not isinstance(handler_result, ApplyAiCostAnalysisResult):
        fetchones.append({"event_sequence": 51})
    cursor = _Cursor(fetchones=fetchones)
    connection = _Connection(cursor)
    handler_calls = []

    async def persisted_handler(_cursor, _job_row):
        assert _cursor is cursor
        handler_calls.append(_job_row["job_id"])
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
    assert handler_calls == [job["job_id"]]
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
    # Typed replay is absent, then the independent lease check succeeds.
    cursor = _Cursor(fetchones=[job, {"job_id": job["job_id"]}, None, job])
    connection = _Connection(cursor)
    handler_calls = []

    async def broken_handler(_cursor, _job_row):
        assert _cursor is cursor
        handler_calls.append(_job_row["job_id"])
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
    assert handler_calls == [job["job_id"]]
    assert result.items[0].status == "failed"
    assert "typed projection failed" in result.items[0].detail
    assert any("status='failed'" in sql.lower() for sql, _params in cursor.calls)
    assert not any(
        "insert into business_change_events" in sql.lower() for sql, _params in cursor.calls
    )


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
    fetchones = [job, {"job_id": job["job_id"]}, None]
    if job_type in {"rebuild_vendor_resolution", "recalculate_supplier_rollups"}:
        # Missing replay and missing live lease are distinct database reads.
        fetchones.insert(2, None)
    cursor = _Cursor(fetchones=fetchones)
    connection = _Connection(cursor)
    handler_calls = []

    async def unexpected_handler(_cursor, _job_row):
        handler_calls.append(_job_row["job_id"])
        raise AssertionError("lost lease must prevent handler execution")

    result = asyncio.run(
        run_compute_projection_jobs(
            connection,
            max_jobs=1,
            worker_id="worker-1",
            handlers={job_type: unexpected_handler},
        )
    )

    assert connection.rollbacks == 1
    assert handler_calls == []
    assert cursor.fetchones == []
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

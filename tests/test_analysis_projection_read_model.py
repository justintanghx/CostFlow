from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

import business_api.analysis_projections as analysis_projections
import costflow.services.project_fact_views as project_fact_views
from business_api import create_app
from business_api.analysis_projections import (
    _build_empty_flow_cost_code_rows,
    _cost_code_parent_key,
    _financial_facts_by_code,
    _load_supplier_rows,
    _p1_ledger_contracts,
    _scope_cost_code,
    _supplier_row,
    read_analysis_projection,
)
from business_api.config import Settings
from business_api.financial_consistency import build_financial_contract
from business_api.models import TokenResponse, UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.project_rollup_jobs import COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
from business_api.runtime_snapshots import (
    COST_CODE_DISPLAY_FIELDS,
    attach_financial_contract,
    merge_runtime_pages,
    normalize_runtime_snapshot,
)
from business_api.semantic_view_surface import _semantic_details
from costflow.app.controllers.cloud_authority import CloudAuthorityMixin
from costflow.constants import (
    EMPTY_VENDOR_BUCKET_ID,
    LEGACY_EMPTY_VENDOR_LABEL,
    UNCATEGORIZED_COST_CODE_BUCKET_ID,
)
from costflow.cost_logic import FEE_SUBCONTRACTOR, classify_fee_category, fee_category_key
from costflow.services.analysis_views import build_cost_metrics_analysis_view
from costflow.services.cloud_financial_display import (
    _sum_authoritative_column,
    build_cloud_financial_display,
)
from costflow.services.cloud_runtime import canonical_snapshot_content_hash
from costflow.services.cloud_view_authority import (
    SnapshotValidationError,
    validate_view_snapshot,
)
from costflow.services.runtime_presentation import (
    COST_CODE_SHARED_COLUMNS,
    COST_CODE_SOURCE_SHARED_COLUMNS,
    LEGACY_PRESENTATION_CONTRACT_VERSION,
    cost_code_display_aliases,
    fee_category_display_aliases,
    missing_presentation_requirements,
    normalize_runtime_presentation_row,
    presentation_contract_payload,
)
from costflow.views.grid_columns import ViewMode, visible_columns


class _ScopedAnalysisProvider(PostgresReadModelProvider):
    """Retained scope/record-filter builders; published project routing has a real PG test."""

    analysis_projection = PostgresReadModelProvider._scoped_analysis_projection


def test_supplier_projection_uses_exact_p1_display_rounding() -> None:
    row = _supplier_row(
        {
            "sort_key": "0:vendor:v-1",
            "group_key": "master:V-1",
            "section": "confirmed",
            "vendor_id": "V-1",
            "vendor_name": "Vendor",
            "flow_count": 198,
            "split_amount": "117211.775",
        }
    )

    assert row["values"]["split_amount"] == 117211.78


def test_supplier_projection_query_is_limited_to_the_selected_projects() -> None:
    observed: list[tuple[str, tuple[Any, ...]]] = []

    def runner(query: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        normalized = " ".join(query.casefold().split())
        observed.append((normalized, params))
        return []

    assert _load_supplier_rows(
        runner,
        org_id="local",
        project_ids=("project-1",),
    ) == []

    sql, params = observed[-1]
    assert "fact.project_id=any(%s)" in sql
    assert ["project-1"] in params
    assert "vendor.org_id=%s and vendor.vendor_id=grouped.vendor_id" in sql
    assert "canonical_flow_cost_facts.v1" in sql
    assert "fact.include_in_dynamic='yes'" in sql


def test_cost_code_display_keeps_description_that_is_a_code_substring() -> None:
    aliases = cost_code_display_aliases(
        {
            "row_kind": "detail",
            "flow_cost_code": "12-30-0020",
            "flow_cost_code_description": "Framing Material",
            "recognized_cost_code": "12-30-0010",
            "recognized_cost_code_description": "Framing Labor",
        }
    )

    assert aliases["recognized_cost_code"] == "12-30-0010 Framing Labor"
    assert aliases["sw_cost_code"] == "12-30-0020"
    assert aliases["download_info"] == "0 / —"


def test_cost_code_display_preserves_explicit_unrecognized_detail() -> None:
    aliases = cost_code_display_aliases(
        {
            "row_kind": "detail",
            "recognized_cost_code": "",
            "flow_cost_code": "99-99-9999",
            "scope_cost_code": "(unrecognized)",
        }
    )

    assert aliases["recognized_cost_code"] == "99-99-9999"
    assert aliases["sw_cost_code"] == "99-99-9999"


def test_exact_p1_cost_code_cells_are_rebound_to_live_english_descriptions() -> None:
    aliases = cost_code_display_aliases(
        {
            "_exact_p1_display": True,
            "row_kind": "detail",
            "scope_cost_code": "12-30-0010",
            "cost_code_description": "Framing Labor",
            "cc_code": "12-30-0010",
            "flow_cost_code": "12-30-0020",
            "flow_cost_code_description": "Framing Material",
            "sw_cost_code": "12-30-0020",
            "recognized_cost_code_key": "12-30-0010",
            "recognized_cost_code_description": "Framing Labor",
            "recognized_cost_code": "12-30-0010",
        }
    )

    assert aliases["cc_code"] == "12-30-0010 Framing Labor"
    assert aliases["sw_cost_code"] == "12-30-0020"
    assert aliases["recognized_cost_code"] == "12-30-0010 Framing Labor"


def test_exact_p1_fee_code_uses_live_english_description() -> None:
    aliases = fee_category_display_aliases(
        {
            "_exact_p1_display": True,
            "scope_cost_code": "12-30-0010",
            "cost_code_description": "Framing Labor",
            "fee_cc_code": "12-30-0010",
            "fee_unincurred_dynamic_cost": "75.00",
            "fee_dynamic_cost": "100.00",
            "fee_budget_overrun": "5.00",
            "fee_budget_surplus": "10.00",
        }
    )

    assert aliases["fee_cc_code"] == "12-30-0010 Framing Labor"
    assert aliases["fee_unincurred_dynamic_cost"] == ""
    assert aliases["fee_dynamic_cost"] == ""
    assert aliases["fee_budget_overrun"] == ""
    assert aliases["fee_budget_surplus"] == ""


def test_legacy_fee_category_cache_cannot_republish_unallocated_forecast() -> None:
    aliases = fee_category_display_aliases(
        {
            "scope_cost_code": "12-30-0010",
            "fee_budget_amount": "100.00",
            "fee_incurred_dynamic_cost": "25.00",
            "fee_unincurred_dynamic_cost": "75.00",
            "fee_dynamic_cost": "100.00",
            "fee_budget_overrun": "5.00",
            "fee_budget_surplus": "10.00",
        }
    )

    assert aliases["fee_budget_amount"] == "100.00"
    assert aliases["fee_incurred_dynamic_cost"] == "25.00"
    assert aliases["fee_unincurred_dynamic_cost"] == ""
    assert aliases["fee_dynamic_cost"] == ""
    assert aliases["fee_budget_overrun"] == ""
    assert aliases["fee_budget_surplus"] == ""


def test_cost_code_view_never_uses_stale_recognition_snapshot_as_description() -> None:
    runner = _AnalysisRunner()
    unmatched = runner.flow_rows[-1]
    unmatched["recognized_cost_code_desc"] = "旧中文说明"

    payload = read_analysis_projection(
        runner,
        org_id="local",
        view_key="cost_code",
        project_ids=("project-1",),
        limit=250,
        cursor="",
    )

    runtime_payload = normalize_runtime_snapshot("cost_code", payload)
    detail = next(
        row
        for row in runtime_payload["rows"]
        if row["values"].get("request_no") == "REQ-3"
    )
    assert detail["values"]["sw_cost_code"] == "99-99-9999"
    assert detail["values"]["recognized_cost_code"] == "99-99-9999"
    assert detail["values"]["recognized_cost_code_description"] == ""
    assert "sw_cost_code" not in detail["cell_backgrounds"]
    assert detail["cell_backgrounds"]["recognized_cost_code"] == "#FFF59D"


def test_cost_code_scope_requires_complete_dictionary_identity() -> None:
    entries = {
        "01-21-0000": {"description": "Allowances", "desc_zh": "预留金"},
        "02-00-0000": {"description": "Existing Conditions", "desc_zh": "现状"},
        "32-17-0000": {"description": "Driveway Approach", "desc_zh": "车道入口"},
    }

    assert _scope_cost_code("001-2100 Allowances", entries) == "(unrecognized)"
    assert _scope_cost_code("legacy 预留金", entries) == "(unrecognized)"
    assert _cost_code_parent_key("cc-001-2100 Allowances", entries) == (
        "scope:__costflow_bucket__:cost_code:uncategorized"
    )
    assert _scope_cost_code(
        "32-17-0030 Exterior Improvements - Driveway Approach - Driveway Approach Subcontractor",
        entries,
    ) == "(unrecognized)"
    assert _scope_cost_code(
        "010-1400 Signage",
        {"10-14-0000": {"description": "Signage"}, "10-14-0030": {"description": "Signage"}},
    ) == "(unrecognized)"


def test_cost_code_scope_alias_does_not_publish_a_duplicate_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def group(
        row_id: str,
        code: str,
        *,
        level: int,
        span_overrides: dict[str, str] | None = None,
    ) -> SimpleNamespace:
        return SimpleNamespace(
            row_id=row_id,
            is_group=True,
            raw_cells={"cc_code": code},
            cost_code_level=level,
            level=level,
            merge_group=f"cc-{code}",
            cells={},
            span_overrides=dict(span_overrides or {}),
            default_collapsed=False,
            background="",
            cell_backgrounds={},
            cell_fg={},
            cell_bold=set(),
            tooltips={},
        )

    detail = SimpleNamespace(
        row_id="leaf-allowance",
        is_group=False,
        raw_cells={},
        cost_code_level=4,
        level=3,
        merge_group="cc-01-21-0000 | Allowances",
        cells={},
        span_overrides={"legacy_alias": "legacy_alias"},
        default_collapsed=False,
        background="",
        cell_backgrounds={},
        cell_fg={},
        cell_bold=set(),
        tooltips={},
    )
    flow = {
        "source_key": "speed",
        "record_key": "allowance-record",
        "record_id": 1,
        "row_id": "leaf-allowance",
        "project_id": "project-1",
        "recognized_cost_code": "01-21-0000",
        "scope_cost_code": "01-21-0000",
        "cost_code": "01-21-0000 | Allowances",
        "split_amount": 10,
    }

    monkeypatch.setattr(
        project_fact_views,
        "_p1_presenter_rows",
        lambda _scope, *, view_key: (
            [
                group(
                    "cc-01-21-0000",
                    "01-21-0000",
                    level=2,
                    span_overrides={"bg_amount": "scope:01-21-0000"},
                ),
                group("cc-01-21-0000 | Allowances", "01-21-0000 | Allowances", level=3),
                detail,
            ],
            {"leaf-allowance": flow},
        ),
    )
    rows = analysis_projections._build_cost_code_rows(
        {
            "flows": [flow],
            "entries": {
                "01-21-0000": {
                    "description": "Allowances",
                    "desc_zh": "预留金",
                }
            },
            "facts": {
                "01-21-0000": {
                    "level": 2,
                    "budget_amount": 0,
                    "dynamic_amount": 0,
                    "incurred_amount": 0,
                    "pending_amount": 0,
                    "budget_overrun": 0,
                    "budget_surplus": 0,
                }
            },
            "contract_displays": {},
        }
    )

    assert [row["row_key"] for row in rows] == [
        "scope:01-21-0000",
        "detail:01-21-0000:speed:allowance-record:leaf-allowance",
    ]
    assert rows[1]["values"]["parent_row_key"] == "scope:01-21-0000"
    assert rows[1]["values"]["merge_group"] == "cc-01-21-0000"
    assert rows[1]["values"]["span_overrides"] == {
        "bg_amount": "scope:01-21-0000"
    }


def test_cost_code_runtime_binds_description_suffix_to_existing_financial_fact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    group = SimpleNamespace(
        row_id="cc-04-1400 Material",
        is_group=True,
        raw_cells={"cc_code": "04-1400 Material"},
        cost_code_level=0,
        level=0,
        merge_group="cc-04-1400 Material",
        cells={},
        span_overrides={},
        default_collapsed=False,
        background="",
        cell_backgrounds={},
        cell_fg={},
        cell_bold=set(),
        tooltips={},
    )
    detail = SimpleNamespace(
        row_id="material-leaf",
        is_group=False,
        raw_cells={},
        cost_code_level=0,
        level=1,
        merge_group="cc-04-1400 Material",
        cells={},
        span_overrides={},
        default_collapsed=False,
        background="",
        cell_backgrounds={},
        cell_fg={},
        cell_bold=set(),
        tooltips={},
    )
    flow = {
        "source_key": "speed_lark",
        "record_key": "material-record",
        "record_id": 1,
        "row_id": "material-leaf",
        "project_id": "project-1",
        "recognized_cost_code": "04-1400",
        "scope_cost_code": "04-1400",
        "cost_code": "04-1400 Material",
        "split_amount": 1560.42,
    }
    monkeypatch.setattr(
        project_fact_views,
        "_p1_presenter_rows",
        lambda _scope, *, view_key: ([group, detail], {"material-leaf": flow}),
    )

    rows = analysis_projections._build_cost_code_rows(
        {
            "flows": [flow],
            "entries": {"04-1400": {"description": "Material"}},
            "facts": {
                "04-1400": {
                    "level": 0,
                    "budget_amount": 0,
                    "dynamic_amount": 1560.42,
                    "incurred_amount": 1560.42,
                    "pending_amount": None,
                    "budget_overrun": None,
                    "budget_surplus": None,
                    "footer_incurred_amount": 1560.42,
                    "footer_pending_amount": 0,
                    "footer_budget_overrun": 0,
                    "footer_budget_surplus": 0,
                    "footer_dynamic_amount": 1560.42,
                }
            },
            "contract_displays": {},
        }
    )

    assert [row["row_key"] for row in rows] == [
        "scope:04-1400",
        "detail:04-1400:speed_lark:material-record:material-leaf",
    ]
    assert rows[0]["values"]["subject_incurred_dynamic_cost"] == "1,560.42"
    assert rows[1]["values"]["parent_row_key"] == "scope:04-1400"
    assert rows[1]["values"]["cc_code"] == rows[0]["values"]["cc_code"]


def test_cost_code_hierarchy_does_not_attach_same_level_code_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def group(code: str) -> SimpleNamespace:
        return SimpleNamespace(
            row_id=f"cc-{code}",
            is_group=True,
            raw_cells={"cc_code": code},
            cost_code_level=3,
            level=0,
            merge_group=f"cc-{code}",
            cells={},
            span_overrides={},
            default_collapsed=False,
            background="",
            cell_backgrounds={},
            cell_fg={},
            cell_bold=set(),
            tooltips={},
        )

    facts = {
        code: {
            "level": 3,
            "row_count": 1,
            "budget_amount": 0,
            "dynamic_amount": 0,
            "incurred_amount": 0,
            "pending_amount": 0,
            "budget_overrun": 0,
            "budget_surplus": 0,
        }
        for code in ("99-11-0000", "99-11-0108")
    }
    monkeypatch.setattr(
        project_fact_views,
        "_p1_presenter_rows",
        lambda _scope, *, view_key: (
            [group("99-11-0000"), group("99-11-0108")],
            {},
        ),
    )

    populated = analysis_projections._build_cost_code_rows(
        {
            "flows": [{"row_id": "not-presented"}],
            "entries": {code: {"level": 3} for code in facts},
            "facts": facts,
            "contract_displays": {},
        }
    )
    empty = _build_empty_flow_cost_code_rows(
        {
            "entries": {code: {"level": 3} for code in facts},
            "facts": facts,
            "contract_displays": {},
        }
    )

    for rows in (populated, empty):
        child = next(row for row in rows if row["row_key"] == "scope:99-11-0108")
        assert child["values"]["cost_code_level"] == 3
        assert child["values"]["parent_row_key"] == ""


def test_cost_code_v1_wire_keeps_released_display_while_v2_uses_semantics() -> None:
    values = {
        "_exact_p1_display": True,
        "row_kind": "detail",
        "level": 2,
        "flow_reason": "Approved work",
        "flow_details": "Framing",
        "flow_project": "Alpha",
        "flow_detail": "Approved work\nFraming\nAlpha",
        "include_in_dynamic": "no",
        "has_attachment": True,
        "attachment_count": "3 files",
    }

    legacy = cost_code_display_aliases(
        values,
        presentation_contract_version=LEGACY_PRESENTATION_CONTRACT_VERSION,
    )
    current = cost_code_display_aliases(values)

    assert legacy["flow_detail"] == "【原因】Approved work\n【明细】Framing\n【归属】Alpha"
    assert legacy["include_in_dynamic"] == "否"
    assert legacy["attachment"] == "有/3"
    assert legacy["split_row_type"] == "拆分项目行"
    assert current["flow_detail"] == "Approved work\nFraming\nAlpha"
    assert current["include_in_dynamic"] == "no"
    assert current["attachment"] == "yes"
    assert current["split_row_type"] == "split.row_type.project"

    for status, override, legacy_flag, current_flag in (
        ("Rejected", "", "否", "no"),
        ("Rejected", "yes", "是", "yes"),
        ("Recalled", "yes", "是", "yes"),
        ("Approved", "no", "否", "no"),
        ("Approved", "", "是", "yes"),
    ):
        compatible_values = {
            **values,
            "flow_type": "Speed Lark",
            "flow_status": status,
            "_source_include_in_dynamic": override,
        }
        assert cost_code_display_aliases(
            compatible_values,
            presentation_contract_version=LEGACY_PRESENTATION_CONTRACT_VERSION,
        )["include_in_dynamic"] == legacy_flag
        assert cost_code_display_aliases(compatible_values)["include_in_dynamic"] == current_flag

    legacy_snapshot = normalize_runtime_snapshot(
        "flow",
        {
            "details": [
                {
                    "row_id": "flow-1",
                    "record_id": 1,
                    **values,
                }
            ]
        },
        presentation_contract_version=LEGACY_PRESENTATION_CONTRACT_VERSION,
    )
    assert legacy_snapshot["rows"][0]["values"]["flow_detail"] == (
        "【原因】Approved work\n【明细】Framing\n【归属】Alpha"
    )


def test_flow_runtime_presentation_derives_hierarchy_and_recognition_styles() -> None:
    snapshot = normalize_runtime_snapshot(
        "flow",
        {
            "details": [
                {
                    "row_id": "flow-1-L1",
                    "record_id": 1,
                    "level": 1,
                },
                {
                    "row_id": "flow-1-L3-1",
                    "record_id": 1,
                    "level": 3,
                    "recognized_project_id": "",
                    "recognized_project_name": "",
                    "recognized_project_state": "unmatched",
                    "sw_cost_code": "04-10-0010",
                    "recognized_cost_code": "",
                    "recognized_vendor_id": "vendor-1",
                    "recognized_vendor_name": "Vendor",
                    "recognized_vendor_state": "user",
                    "warning_flags": "split_amount_total_mismatch",
                },
            ]
        },
    )

    parent, detail = snapshot["rows"]
    assert parent["background"] == "#E3F2FD"
    assert "recognized_project_name" not in parent["cell_backgrounds"]
    assert detail["background"] == "#C8E6C9"
    assert detail["cell_backgrounds"] == {
        "recognized_project_name": "#E0E0E0",
        "recognized_cost_code": "#FFF59D",
        "recognized_vendor_name": "#E1BEE7",
        "split_amount": "#FFCDD2",
    }
    assert detail["tooltips"]["recognized_project_name"]["message_key"] == (
        "grid.tooltip.project.empty"
    )


def test_cost_code_footer_uses_source_row_identity_for_leaf_only_sum() -> None:
    rows = [
        SimpleNamespace(
            row_id="transport:scope-a:100-L1",
            record_id=100,
            level=1,
            is_group=False,
            raw_cells={"row_id": "100-L1", "split_amount": "100"},
            cells={},
            shared_columns=set(),
            span_overrides={},
        ),
        SimpleNamespace(
            row_id="transport:scope-a:100-L3-0",
            record_id=100,
            level=3,
            is_group=False,
            raw_cells={"row_id": "100-L3-0", "split_amount": "60"},
            cells={},
            shared_columns=set(),
            span_overrides={},
        ),
        SimpleNamespace(
            row_id="transport:scope-a:100-L3-1",
            record_id=100,
            level=3,
            is_group=False,
            raw_cells={"row_id": "100-L3-1", "split_amount": "40"},
            cells={},
            shared_columns=set(),
            span_overrides={},
        ),
    ]

    assert (
        _sum_authoritative_column(
            rows,
            key="split_amount",
            view_key="cost_code",
        )
        == 100
    )


class _Auth:
    async def sign_in(self, username: str, password: str) -> TokenResponse:
        raise AssertionError("sign-in is outside this read-model contract")

    async def user_from_bearer(self, token: str) -> UserContext:
        scopes = {
            "user-1": ["project-1", "project-2"],
            "user-2": ["project-2"],
            "no-projects": [],
        }
        return UserContext(user_id=token, role="editor", project_ids=scopes[token])


def _financial_fact(
    cost_code: str,
    *,
    level: int,
    own_budget: float,
    own_incurred: float,
    own_paid: float,
    budget: float,
    incurred: float,
    paid: float,
    pending: float | None,
    overrun: float | None,
    surplus: float | None,
    row_count: int,
    has_own_budget: bool | None = None,
    has_budget: bool | None = None,
) -> dict[str, Any]:
    footer_pending = pending if level == 1 and pending is not None else 0.0
    footer_overrun = overrun if level == 1 and overrun is not None else 0.0
    footer_surplus = surplus if level == 1 and surplus is not None else 0.0
    return {
        "cost_code": cost_code,
        "level": level,
        "own_budget_amount": own_budget,
        "has_own_budget": bool(own_budget) if has_own_budget is None else has_own_budget,
        "own_incurred_amount": own_incurred,
        "own_paid_amount": own_paid,
        "own_contract_amount": 0.0,
        "budget_amount": budget,
        "has_budget": bool(budget) if has_budget is None else has_budget,
        "incurred_amount": incurred,
        "paid_amount": paid,
        "contract_amount": 0.0,
        "pending_amount": pending,
        "budget_overrun": overrun,
        "budget_surplus": surplus,
        "dynamic_amount": incurred + (pending or 0.0),
        "row_count": row_count,
        "footer_incurred_amount": own_incurred,
        "footer_pending_amount": footer_pending,
        "footer_budget_overrun": footer_overrun,
        "footer_budget_surplus": footer_surplus,
        "footer_dynamic_amount": own_incurred + footer_pending,
        "pending_footer_owner": level == 1,
        "pending_children_mismatch": False,
    }


def _cost_scope_flow_calls(runner):
    return [(sql, params) for sql, params in runner.calls
            if "from scoped_records scope join canonical_flow_cost_facts fact" in sql]


class _AnalysisRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.flow_metadata = {
            "output_revision": 7,
            "flow_generated_at": "2026-07-11T10:00:00+00:00",
            "project_rollup_revision": 9,
            "project_generated_at": "2026-07-11T10:05:00+00:00",
            "contract_rollup_revision": 13,
            "contract_revision_sum": 0,
            "contract_override_revision_sum": 0,
            "cost_code_count": 4,
            "cost_code_revision_sum": 6,
            "project_count": 2,
            "project_revision_sum": 5,
        }
        self.rollup_metadata = {
            "output_revision": 9,
            "generated_at": "2026-07-11T10:05:00+00:00",
            "project_count": 2,
            "project_revision_sum": 5,
        }
        self.supplier_metadata = {
            "output_revision": 12,
            "generated_at": "2026-07-11T10:10:00+00:00",
            "vendor_resolution_revision": 11,
            "vendor_master_count": 2,
            "vendor_master_revision_sum": 7,
            "project_count": 2,
            "project_revision_sum": 5,
        }
        self.cost_code_rows = [
            {
                "code": "01",
                "description": "Framing",
                "desc_zh": "框架",
                "scope_en": "",
                "scope_zh": "",
                "level": 1,
                "sort_index": 1,
            },
            {
                "code": "01-00",
                "description": "Framing scope",
                "desc_zh": "框架范围",
                "scope_en": "",
                "scope_zh": "",
                "level": 2,
                "sort_index": 2,
            },
            {
                "code": "01-00-0010",
                "description": "Framing Labor",
                "desc_zh": "框架人工",
                "scope_en": "",
                "scope_zh": "",
                "level": 3,
                "sort_index": 3,
            },
            {
                "code": "01-00-0020",
                "description": "Framing Material",
                "desc_zh": "框架材料",
                "scope_en": "",
                "scope_zh": "",
                "level": 3,
                "sort_index": 4,
            },
        ]
        self.cost_code_override_rows: list[dict[str, Any]] = []
        self.project_financial_rows = {
            project_id: {
                "project_id": project_id,
                "output_revision": 9,
                "values": {
                    "financial_authority_profile": "calculation_2_2_0_p1",
                    "financial_by_cost_code_schema_version": (
                        COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
                    ),
                    "budget_cost_code_allocation_state": "verified",
                    "budget_version_id": f"budget-{project_id}",
                    "summary_budget_amount": 50,
                    "summary_dynamic_cost": 55,
                    "summary_incurred_cost": 55,
                    "summary_pending_cost": 0,
                    "summary_budget_overrun": 5,
                    "summary_budget_surplus": 0,
                    "summary_paid_amount": 55,
                    "summary_remaining_payment": 0,
                    "financial_by_cost_code": [
                        _financial_fact(
                            "01",
                            level=1,
                            own_budget=0,
                            own_incurred=0,
                            own_paid=0,
                            budget=50,
                            incurred=50,
                            paid=50,
                            pending=0,
                            overrun=0,
                            surplus=0,
                            row_count=0,
                        ),
                        _financial_fact(
                            "01-00",
                            level=2,
                            own_budget=0,
                            own_incurred=0,
                            own_paid=0,
                            budget=50,
                            incurred=50,
                            paid=50,
                            pending=0,
                            overrun=0,
                            surplus=0,
                            row_count=0,
                        ),
                        _financial_fact(
                            "01-00-0010",
                            level=3,
                            own_budget=30,
                            own_incurred=30,
                            own_paid=30,
                            budget=30,
                            incurred=30,
                            paid=30,
                            pending=None,
                            overrun=None,
                            surplus=None,
                            row_count=2,
                        ),
                        _financial_fact(
                            "01-00-0020",
                            level=3,
                            own_budget=20,
                            own_incurred=20,
                            own_paid=20,
                            budget=20,
                            incurred=20,
                            paid=20,
                            pending=None,
                            overrun=None,
                            surplus=None,
                            row_count=1,
                        ),
                        _financial_fact(
                            "99-99-9999",
                            level=1,
                            own_budget=0,
                            own_incurred=5,
                            own_paid=5,
                            budget=0,
                            incurred=5,
                            paid=5,
                            pending=None,
                            overrun=None,
                            surplus=None,
                            row_count=1,
                        ),
                    ],
                },
            }
            for project_id in ("project-1", "project-2")
        }
        self.flow_rows = [
            {
                "project_id": "project-1",
                "source_key": "speed",
                "record_key": "record-labor",
                "record_id": 101,
                "row_id": "leaf-labor-1",
                "recognized_cost_code": "01-00-0010",
                "cost_code": "01-00-0010",
                "flow_cost_code": "01-00-0010",
                "split_amount": 10,
                "output_revision": 7,
                "project_name": "Project One",
                "flow_amount": 30,
                "request_no": "REQ-1",
                "flow_type": "Speed Lark",
                "flow_status": "Approved",
                "flow_reason": "Labor",
                "flow_details": "First split",
                "vendor_name": "Worker A",
                "contract_ids_json": "[]",
            },
            {
                "project_id": "project-1",
                "source_key": "speed",
                "record_key": "record-labor",
                "record_id": 101,
                "row_id": "leaf-labor-2",
                "recognized_cost_code": "01-00-0010",
                "cost_code": "01-00-0010",
                "split_amount": 20,
                "output_revision": 7,
                "project_name": "Project One",
                "flow_amount": 30,
                "request_no": "REQ-1",
                "flow_type": "Speed Lark",
                "flow_status": "Approved",
                "flow_reason": "Labor",
                "flow_details": "Second split",
                "vendor_name": "Worker A",
                "contract_ids_json": "[]",
            },
            {
                "project_id": "project-1",
                "source_key": "ramp",
                "record_key": "record-material",
                "record_id": 102,
                "row_id": "leaf-material",
                "recognized_cost_code": "01-00-0020",
                "cost_code": "01-00-0020",
                "split_amount": 20,
                "output_revision": 7,
                "project_name": "Project One",
                "flow_amount": 20,
                "request_no": "REQ-2",
                "flow_type": "Ramp",
                "flow_status": "Ramp",
                "flow_reason": "Material",
                "flow_details": "",
                "vendor_name": "Vendor B",
                "contract_ids_json": "[]",
            },
            {
                "project_id": "project-1",
                "source_key": "payment",
                "record_key": "record-unmatched",
                "record_id": 103,
                "row_id": "leaf-unmatched",
                "recognized_cost_code": "99-99-9999",
                "cost_code": "99-99-9999",
                "split_amount": 5,
                "output_revision": 7,
                "project_name": "Project One",
                "flow_amount": 5,
                "request_no": "REQ-3",
                "flow_type": "Payment - Project Expense (Hard Cost)",
                "flow_status": "Approved",
                "flow_reason": "Unknown",
                "flow_details": "",
                "vendor_name": "Vendor C",
                "contract_ids_json": "[]",
            },
        ]
        self.contract_rows: list[dict[str, Any]] = []
        self.project_master_rows = [
            {
                "project_id": "project-1",
                "project_number": "P-001",
                "project_name": "Project One",
                "raw_json": {},
            },
            {
                "project_id": "project-2",
                "project_number": "P-002",
                "project_name": "Project Two",
                "raw_json": {},
            },
        ]
        self.global_contract_context_rows = list(self.flow_rows)
        self.metric_rows = [
            {
                "sort_key": "metrics:project-1",
                "project_id": "project-1",
                "project_name": "Project One",
                "area": 120,
                "budget_amount": 1000,
                "dynamic_cost": 400,
                "budget_unit_metric": 1000 / 120,
                "dynamic_unit_metric": 400 / 120,
            },
            {
                "sort_key": "metrics:project-2",
                "project_id": "project-2",
                "project_name": "Project Two",
                "area": 0,
                "budget_amount": 500,
                "dynamic_cost": 0,
                "budget_unit_metric": None,
                "dynamic_unit_metric": None,
            },
        ]
        self.supplier_rows = [
            {
                "sort_key": "0:Home Depot:V-1",
                "project_id": "project-1",
                "group_key": "master:V-1",
                "section": "confirmed",
                "vendor_id": "V-1",
                "vendor_number": "V-001",
                "vendor_name": "Home Depot",
                "vendor_scope_of_work": "Materials",
                "vendor_scope_cost_codes": "",
                "retirement_notes": [],
                "flow_count": 2,
                "split_amount": 15,
            },
            {
                "sort_key": "0:Zero Flow Vendor:V-2",
                "project_id": "project-2",
                "group_key": "master:V-2",
                "section": "confirmed",
                "vendor_id": "V-2",
                "vendor_number": "V-002",
                "vendor_name": "Zero Flow Vendor",
                "vendor_scope_of_work": "Other",
                "vendor_scope_cost_codes": "",
                "retirement_notes": [],
                "flow_count": 0,
                "split_amount": 0,
            },
            {
                "sort_key": "0:Window Vendor:V-3",
                "project_id": "project-1",
                "group_key": "master:V-3",
                "section": "confirmed",
                "vendor_id": "V-3",
                "vendor_number": "V-003",
                "vendor_name": "Window Vendor",
                "vendor_scope_of_work": "Windows",
                "vendor_scope_cost_codes": "",
                "retirement_notes": [],
                "flow_count": 1,
                "split_amount": 3,
            },
            {
                "sort_key": "1:Mystery Payee",
                "project_id": "project-1",
                "group_key": "unmatched:Mystery Payee",
                "section": "unconfirmed",
                "vendor_id": "",
                "vendor_number": "",
                "vendor_name": "Mystery Payee",
                "vendor_scope_of_work": "",
                "vendor_scope_cost_codes": "",
                "retirement_notes": [],
                "flow_count": 1,
                "split_amount": 7,
            },
        ]

    def __call__(self, query: str, params: tuple[Any, ...]):
        normalized = " ".join(query.lower().split())
        self.calls.append((normalized, params))
        if normalized.startswith("select project_id from (") and "original_name_group" in normalized:
            return list(self.project_master_rows)
        if "from business_project_rollup_rows" in normalized and "incurred_total" in normalized:
            return []
        if "from business_supplier_rollup_outputs" in normalized:
            row = dict(self.supplier_metadata)
            project_ids = next((set(value) for value in params if isinstance(value, list)), set())
            row["project_count"] = len(project_ids)
            row["project_revision_sum"] = len(project_ids) * 2
            return [row]
        if "from business_flow_projection_outputs" in normalized:
            row = dict(self.flow_metadata)
            project_ids = next((set(value) for value in params if isinstance(value, list)), set())
            row["project_count"] = len(project_ids)
            row["project_revision_sum"] = len(project_ids) * 2
            return [row]
        if "from business_project_rollup_outputs" in normalized:
            row = dict(self.rollup_metadata)
            project_ids = next((set(value) for value in params if isinstance(value, list)), set())
            row["project_count"] = len(project_ids)
            row["project_revision_sum"] = len(project_ids) * 2
            return [row]
        if (
            any(table in normalized for table in (
                "from business_project_rollup_rows", "from business_project_financial_current_read",
            ))
            and "select project_id,values,output_revision" in normalized
        ):
            project_ids = next(
                (set(value) for value in params if isinstance(value, list)),
                set(),
            )
            return [
                dict(self.project_financial_rows[project_id]) for project_id in sorted(project_ids)
            ]
        if ("from business_project_rollup_rows" in normalized
                or "from business_project_financial_current_read rollup" in normalized
                and "as dynamic_unit_metric" in normalized):
            return self._page(self.metric_rows, params)
        if "leaf_groups as" in normalized and "grouped as" in normalized:
            return self._page(self.supplier_rows, params)
        if "from cloud_cost_code_overrides" in normalized:
            return [dict(row) for row in self.cost_code_override_rows]
        if "from cloud_cost_code_dict" in normalized:
            return list(self.cost_code_rows)
        if "from cloud_contract_ledger contract" in normalized:
            if "coalesce(nullif(line.project_id,''),contract.project_id)=any(%s)" in normalized:
                project_ids = next(
                    (set(value) for value in params if isinstance(value, list)),
                    set(),
                )
                return [
                    dict(row)
                    for row in self.contract_rows
                    if str(row.get("line_project_id") or row.get("contract_project_id") or "")
                    in project_ids
                ]
            return list(self.contract_rows)
        if (
            "select coalesce(" in normalized
            and "as cost_code" in normalized
            and "order by coalesce(" in normalized
        ):
            return [
                {"cost_code": code}
                for code in sorted(
                    {
                        str(row.get("recognized_cost_code") or row.get("cost_code") or "")
                        for row in self.global_contract_context_rows
                        if str(row.get("recognized_cost_code") or row.get("cost_code") or "")
                    }
                )
            ]
        if "select leaf.source_key,leaf.record_key,leaf.row_id,leaf.level" in normalized:
            if "selected.recognized_project_id=any(%s)" in normalized:
                project_ids = next(
                    (
                        set(value)
                        for value in params
                        if isinstance(value, list)
                        and value
                        and all(str(item).startswith("project-") for item in value)
                    ),
                    set(),
                )
                return [
                    dict(row)
                    for row in self.global_contract_context_rows
                    if str(row.get("project_id") or row.get("recognized_project_id") or "")
                    in project_ids
                ]
            return [dict(row) for row in self.global_contract_context_rows]
        if "from business_flow_projection_leaf_rows" in normalized:
            project_ids = next(
                (set(value) for value in params if isinstance(value, list)),
                set(),
            )
            return [dict(row) for row in self.flow_rows if row["project_id"] in project_ids]
        if "from cloud_project_master" in normalized:
            return list(self.project_master_rows)
        if any(
            table in normalized
            for table in (
                "from cloud_contract_ledger",
                "from cloud_custom_cell_values",
                "from cloud_custom_columns",
                "from cloud_off_process_payments",
                "from cloud_project_budget_versions",
                "from cloud_user_column_preferences",
            )
        ):
            return []
        if "from business_financial_ledger_comparisons" in normalized:
            return list(getattr(self, "ledger_comparisons", ()))
        if "from cloud_off_process_cost cost" in normalized:
            return list(getattr(self, "off_process_costs", ()))
        raise AssertionError(f"unexpected analysis query: {normalized}")

    @staticmethod
    def _page(rows: list[dict[str, Any]], params: tuple[Any, ...]):
        project_ids = next((set(value) for value in params if isinstance(value, list)), set())
        cursor_key = next(
            (str(value) for value in params if str(value).startswith(("0:", "1:", "metrics:"))),
            "",
        )
        limit = int(params[-1])
        return [
            row
            for row in rows
            if row["sort_key"] > cursor_key
            and (not project_ids or not row.get("project_id") or row["project_id"] in project_ids)
        ][:limit]


def _client(runner: _AnalysisRunner) -> TestClient:
    provider = _ScopedAnalysisProvider("postgresql://offline", query_runner=runner)
    app = create_app(
        Settings(
            api_version="0.1.0",
            min_client_version="2.2.0",
            supabase_url="http://kong:8000",
            supabase_anon_key="anon",
        ),
        auth_backend=_Auth(),
        read_model_provider=provider,
    )
    return TestClient(app)


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "X-CostFlow-Client-Version": "2.2.0",
    }


def test_analysis_projection_requires_auth_and_fails_closed_unknown_view() -> None:
    runner = _AnalysisRunner()
    client = _client(runner)

    missing_auth = client.get(
        "/read-models/analysis/cost_code",
        headers={"X-CostFlow-Client-Version": "2.2.0"},
    )
    unknown = client.get(
        "/read-models/analysis/vendor",
        headers=_headers("user-1"),
    )
    cross_project = client.get(
        "/read-models/analysis/supplier",
        params={"project_ids": "project-1"},
        headers=_headers("user-2"),
    )

    assert missing_auth.status_code == 401
    assert missing_auth.json()["code"] == "missing_bearer_token"
    assert unknown.status_code == 404
    assert unknown.json()["code"] == "unknown_analysis_projection"
    assert cross_project.status_code == 200
    assert cross_project.json()["payload"]["project_ids"] == ["project-1"]
    assert runner.calls


def test_supplier_projection_is_scoped_keyset_revisioned_and_cacheable() -> None:
    runner = _AnalysisRunner()
    client = _client(runner)
    params = {"project_ids": "project-1", "limit": 2, "org_id": "other-org"}

    first = client.get(
        "/read-models/analysis/supplier",
        params=params,
        headers=_headers("user-1"),
    )

    assert first.status_code == 200
    payload = first.json()["payload"]
    assert payload["view_key"] == "supplier"
    assert payload["project_ids"] == ["project-1"]
    assert payload["authority"] == {
        "scope": "PROJECTS",
        "membership": "costflow.dynamic_cost.record_in_dynamic",
        "unmatched": "INCLUDE",
        "money": "numeric_decimal_round_half_up_after_aggregation",
    }
    assert payload["component_revisions"] == {
        "supplier_rollup": 12,
        "vendor_resolution": 11,
        "vendor_master_count": 2,
        "vendor_master_revision_sum": 7,
        "project_count": 1,
        "project_revision_sum": 2,
    }
    assert payload["has_more"] is True
    assert payload["next_cursor"]
    assert first.json()["snapshot_version"] == payload["projection_revision"]
    assert payload["rows"] == [
        {
            "row_key": "supplier:master:V-1",
            "section": "confirmed",
            "group_key": "master:V-1",
            "values": {
                "vendor_id": "V-1",
                "vendor_number": "V-001",
                "vendor_name": "Home Depot",
                "vendor_scope_of_work": "Materials",
                "vendor_scope_cost_codes": "",
                "retirement_notes": [],
                "flow_count": 2,
                "split_amount": 15.0,
            },
        },
        {
            "row_key": "supplier:master:V-3",
            "section": "confirmed",
            "group_key": "master:V-3",
            "values": {
                "vendor_id": "V-3",
                "vendor_number": "V-003",
                "vendor_name": "Window Vendor",
                "vendor_scope_of_work": "Windows",
                "vendor_scope_cost_codes": "",
                "retirement_notes": [],
                "flow_count": 1,
                "split_amount": 3.0,
            },
        },
    ]
    etag = first.headers["etag"]
    assert etag == f'"{payload["canonical_hash"]}"'
    cached = client.get(
        "/read-models/analysis/supplier",
        params=params,
        headers=_headers("user-1") | {"If-None-Match": etag},
    )
    assert cached.status_code == 304

    second = client.get(
        "/read-models/analysis/supplier",
        params={
            "project_ids": "project-1",
            "limit": 2,
            "cursor": payload["next_cursor"],
        },
        headers=_headers("user-1"),
    )
    assert second.status_code == 200
    assert second.json()["snapshot_version"] == payload["projection_revision"]
    assert second.json()["payload"]["rows"] == [
        {
            "row_key": "supplier:unmatched:Mystery Payee",
            "section": "unconfirmed",
            "group_key": "unmatched:Mystery Payee",
            "values": {
                "vendor_id": "",
                "vendor_number": "",
                "vendor_name": "Mystery Payee",
                "vendor_scope_of_work": "",
                "vendor_scope_cost_codes": "",
                "retirement_notes": [],
                "flow_count": 1,
                "split_amount": 7.0,
            },
        }
    ]
    cross_scope = client.get(
        "/read-models/analysis/supplier",
        params={
            "project_ids": "project-2",
            "limit": 2,
            "cursor": payload["next_cursor"],
        },
        headers=_headers("user-1"),
    )
    assert cross_scope.status_code == 400
    assert cross_scope.json()["code"] == "invalid_cursor"
    supplier_sql = next(
        sql for sql, _params in runner.calls if "leaf_groups as" in sql and "grouped as" in sql
    )
    assert "from business_supplier_rollup_rows" not in supplier_sql
    assert "from business_flow_projection_leaf_rows leaf" in supplier_sql
    assert "from cloud_project_master" in supplier_sql
    assert "original_name_group" in supplier_sql
    assert "project.project_id=fact.project_id" in supplier_sql
    assert "canonical_flow_cost_facts.v1" in supplier_sql
    assert "fact.include_in_dynamic='yes'" in supplier_sql
    assert "dynamic.column='include_in_dynamic'" not in supplier_sql
    # Rejected/Recalled default to no, but an explicit user override may opt
    # them back in.  The canonical effective flag is the only membership gate;
    # a second hard-coded status exclusion would silently discard that choice.
    assert "not in ('rejected','recalled')" not in supplier_sql
    assert "sum(split_amount)" in supplier_sql
    assert "fact.project_id=any(%s)" in supplier_sql
    assert " offset " not in f" {supplier_sql} "
    assert " limit %s" in supplier_sql


    assert all("other-org" not in str(call_params) for _sql, call_params in runner.calls)

    stale_runner = _AnalysisRunner()
    stale_runner.supplier_metadata["output_revision"] = 13
    stale_client = _client(stale_runner)
    stale = stale_client.get(
        "/read-models/analysis/supplier",
        params={
            "project_ids": "project-1",
            "limit": 2,
            "cursor": payload["next_cursor"],
        },
        headers=_headers("user-1"),
    )
    assert stale.status_code == 400
    assert stale.json()["code"] == "invalid_cursor"

    tied_runner = _AnalysisRunner()
    tied_runner.supplier_rows.append(
        {
            **tied_runner.supplier_rows[-1],
            "group_key": "unmatched:Mystery Payee 2",
            "vendor_name": "Mystery Payee 2",
        }
    )
    tied_client = _client(tied_runner)
    cursor = ""
    row_keys = []
    for _page in range(4):
        page = tied_client.get(
            "/read-models/analysis/supplier",
            params={
                "project_ids": "project-1",
                "limit": 1,
                "cursor": cursor,
            },
            headers=_headers("user-1"),
        )
        assert page.status_code == 200
        page_payload = page.json()["payload"]
        row_keys.extend(row["row_key"] for row in page_payload["rows"])
        cursor = page_payload["next_cursor"]
        if not page_payload["has_more"]:
            break
    assert row_keys == [
        "supplier:master:V-1",
        "supplier:master:V-3",
        "supplier:unmatched:Mystery Payee",
        "supplier:unmatched:Mystery Payee 2",
    ]
    assert len(row_keys) == len(set(row_keys))


def test_supplier_runtime_presentation_accepts_named_unmatched_rows_without_vendor_id() -> None:
    payload = {
        "view_key": "supplier",
        "rows": [
            {
                "row_key": "supplier:unmatched:Mystery Payee",
                "section": "unconfirmed",
                "group_key": "unmatched:Mystery Payee",
                "values": {
                    "vendor_id": "",
                    "vendor_number": "",
                    "vendor_name": "Mystery Payee",
                    "vendor_scope_of_work": "",
                    "vendor_scope_cost_codes": "",
                "retirement_notes": [],
                    "flow_count": 1,
                    "split_amount": 7.0,
                },
            }
        ],
        "project_ids": ["project-1"],
        "component_revisions": {"project_count": 1},
        "source_complete": True,
        "empty_authority_verified": False,
        "projection_revision": "supplier:12",
    }

    normalized = normalize_runtime_snapshot("supplier", payload)
    legacy = normalize_runtime_snapshot(
        "supplier",
        payload,
        presentation_contract_version=LEGACY_PRESENTATION_CONTRACT_VERSION,
    )

    assert normalized["state"] == "ready"
    assert normalized["missing_requirements"] == []
    assert normalized["presentation"]["contract"]["nonempty_fields"] == ["supplier_name"]
    assert legacy["state"] == "ready"
    assert legacy["missing_requirements"] == []
    assert legacy["presentation"]["contract"]["nonempty_fields"] == ["vendor_id"]
    assert "supplier_name" in legacy["presentation"]["contract"]["optional_value_fields"]
    assert "vendor_id" not in legacy["presentation"]["contract"]["optional_value_fields"]
    values = normalized["rows"][0]["values"]
    assert values["vendor_id"] == ""
    assert values["supplier_name"] == "Mystery Payee"

    empty_bucket = {
        **payload,
        "rows": [
            {
                **payload["rows"][0],
                "row_key": "supplier:empty:",
                "group_key": "empty:",
                "values": {**payload["rows"][0]["values"], "vendor_name": ""},
            }
        ],
    }
    normalized_empty_bucket = normalize_runtime_snapshot("supplier", empty_bucket)
    legacy_empty_bucket = normalize_runtime_snapshot(
        "supplier",
        empty_bucket,
        presentation_contract_version=LEGACY_PRESENTATION_CONTRACT_VERSION,
    )
    assert normalized_empty_bucket["state"] == "ready"
    assert normalized_empty_bucket["missing_requirements"] == []
    assert normalized_empty_bucket["rows"][0]["values"]["supplier_name"] == (
        EMPTY_VENDOR_BUCKET_ID
    )
    assert legacy_empty_bucket["state"] == "ready"
    assert legacy_empty_bucket["missing_requirements"] == []
    assert legacy_empty_bucket["rows"][0]["values"]["supplier_name"] == (
        LEGACY_EMPTY_VENDOR_LABEL
    )

    unnamed = {
        **empty_bucket,
        "rows": [
            {
                **empty_bucket["rows"][0],
                "row_key": "supplier:unmatched:",
                "group_key": "unmatched:",
            }
        ],
    }
    invalid = normalize_runtime_snapshot("supplier", unnamed)
    invalid_legacy = normalize_runtime_snapshot(
        "supplier",
        unnamed,
        presentation_contract_version=LEGACY_PRESENTATION_CONTRACT_VERSION,
    )
    assert invalid["state"] == "incomplete"
    assert invalid["missing_requirements"] == ["rows.supplier_name.empty"]
    assert invalid_legacy["state"] == "incomplete"
    assert invalid_legacy["missing_requirements"] == ["rows.supplier_name.empty"]


@pytest.mark.parametrize(
    ("view_key", "id_field", "name_field"),
    [
        ("cost_summary", "summary_project_id", "summary_project_name"),
        ("project_info", "project_info_project_id", "project_info_project_name"),
    ],
)
def test_project_views_require_authoritative_names_instead_of_displaying_numbers(
    view_key: str,
    id_field: str,
    name_field: str,
) -> None:
    contract = presentation_contract_payload(view_key)
    values = {field: 0 for field in contract["required_fields"]}
    values[id_field] = "S0062"
    values[name_field] = ""

    missing = missing_presentation_requirements(
        view_key,
        [{"row_key": "S0062", "values": values}],
        {},
        {
            "source_complete": True,
            "project_ids": ["S0062"],
            "eligible_project_ids": ["S0062"],
        },
    )

    assert f"rows.{name_field}.empty" in missing


def test_cost_code_analysis_projection_is_bounded_revisioned_and_keyset_paginated() -> None:
    runner = _AnalysisRunner()
    runner.flow_rows[0]["recognized_cost_code"] = "01-00-0010 Framing Labor"
    client = _client(runner)

    first = client.get(
        "/read-models/analysis/cost_code",
        params={"project_ids": "project-1", "limit": 2, "org_id": "other-org"},
        headers=_headers("user-1"),
    )
    replay = client.get(
        "/read-models/analysis/cost_code",
        params={"project_ids": "project-1", "limit": 2},
        headers=_headers("user-1"),
    )

    assert first.status_code == 200
    payload = first.json()["payload"]
    assert payload["schema_version"] == "analysis_projection.v2"
    assert payload["view_key"] == "cost_code"
    assert payload["project_ids"] == ["project-1"]
    assert payload["component_revisions"]["flow"] == 7
    assert payload["component_revisions"]["project_rollup"] == 9
    assert payload["component_revisions"]["contract_rollup"] == 13
    assert payload["component_revisions"]["project_count"] == 1
    assert payload["projection_revision"] == replay.json()["payload"]["projection_revision"]
    assert payload["canonical_hash"] == replay.json()["payload"]["canonical_hash"]
    assert payload["has_more"] is True
    assert payload["next_cursor"]
    assert [row["row_key"] for row in payload["rows"]] == [
        "scope:01",
        "scope:01-00",
    ]
    assert payload["rows"][0]["values"]["row_kind"] == "header"
    assert payload["rows"][0]["values"]["cost_code_level"] == 1
    assert payload["rows"][0]["values"]["background"]
    assert payload["rows"][0]["values"]["cell_bold"]
    # Flow presence must not bypass the authoritative project-rollup facts.
    assert payload["rows"][0]["values"]["bg_amount"] == "50.00"
    assert payload["rows"][0]["values"]["subject_incurred_dynamic_cost"] == "50.00"
    assert payload["rows"][0]["values"]["footer_own"]["subject_incurred_dynamic_cost"] == 0.0

    second = client.get(
        "/read-models/analysis/cost_code",
        params={
            "project_ids": "project-1",
            "limit": 2,
            "cursor": payload["next_cursor"],
        },
        headers=_headers("user-1"),
    )
    assert second.status_code == 200
    second_rows = second.json()["payload"]["rows"]
    assert [row["row_key"] for row in second_rows] == [
        "scope:01-00-0010",
        "detail:01-00-0010:speed:record-labor:leaf-labor-1",
    ]
    detail = second_rows[1]["values"]
    assert detail["parent_row_key"] == "scope:01-00-0010"
    assert detail["cost_code_level"] == 4
    assert detail["source_key"] == "speed"
    assert detail["record_key"] == "record-labor"
    assert detail["row_id"] == "leaf-labor-1"
    assert detail["flow_amount"] == "30"
    assert detail["bg_amount"] == "30.00"
    assert detail["footer_own"] == {}
    normalized = normalize_runtime_snapshot("cost_code", payload)
    normalized_header = normalized["rows"][0]
    assert normalized_header["background"] == payload["rows"][0]["values"]["background"]
    assert normalized_header["cell_bold"] == payload["rows"][0]["values"]["cell_bold"]
    data_calls = _cost_scope_flow_calls(runner)
    data_sql = [sql for sql, _params in data_calls]
    assert len(data_sql) == 1
    assert data_calls[0][1][:5] == ("local", ["project-1"], "local", "local", ["project-1"])
    assert "canonical_flow_cost_facts_project_leaves as materialized" in data_sql[0]
    from business_api.project_grouping import project_group_sql

    assert ("where org_id=%s and is_leaf=true and " +
            " ".join(project_group_sql("business_flow_projection_leaf_rows").casefold().split()) + "=any(%s)") in data_sql[0]
    assert any(
        "select project_id,values,output_revision" in sql for sql, _params in runner.calls
    )
    assert (
        sum(
            "select code,description,desc_zh,scope_en,scope_zh,level,sort_index "
            "from cloud_cost_code_dict" in sql
            for sql, _params in runner.calls
        )
        == 1
    )
    assert all(" offset " not in f" {sql} " for sql in data_sql)
    assert all(" limit %s" in sql for sql in data_sql)
    assert all("org_id=%s" in sql.replace(" ", "") for sql in data_sql)
    assert all("canonical_flow_cost_facts.v1" in sql for sql in data_sql)
    assert all("include_state.column='include_in_dynamic'" in sql for sql in data_sql)
    assert all("amount_state.column='amount'" in sql for sql in data_sql)
    assert all(
        "coalesce(nullif(amount_state.value,''),source.amount) as flow_amount"
        in sql
        for sql in data_sql
    )
    assert all(
        "'flow_amount_override:' || fact.record_id::text" in sql
        for sql in data_sql
    )
    assert all("scoped_records as materialized" in sql for sql in data_sql)
    assert all("selected_scope_rows as" in sql for sql in data_sql)
    assert all("scoped.row_id as origin_row_id" in sql for sql in data_sql)
    assert all("sum(selected_split_amount) as scoped_split_amount" in sql for sql in data_sql)
    assert all(
        "fact.split_amount" in sql
        for sql in data_sql
    )
    assert all("fact.org_id=scope.org_id" in sql for sql in data_sql)
    assert all("fact.project_id=scope.project_id" in sql for sql in data_sql)
    assert all("fact.source_key=scope.source_key" in sql for sql in data_sql)
    assert all("fact.record_key=scope.record_key" in sql for sql in data_sql)
    assert all("fact.row_id=scope.row_id" in sql for sql in data_sql)
    assert all("fact.recognized_project_id" in sql for sql in data_sql)
    assert all(
        "fact.recognized_project_name" in sql
        for sql in data_sql
    )
    assert all(
        "fact.recognized_project_state" in sql
        for sql in data_sql
    )
    assert all("join cloud_project_master scoped_project" not in sql for sql in data_sql)
    assert all("where scoped.org_id=%s" in sql for sql in data_sql)
    assert all("scoped.is_leaf=true" in sql for sql in data_sql)
    assert all("fact.include_in_dynamic='yes'" in sql for sql in data_sql)
    assert all(
        "not in ('yes','true','1','是','no','false','0','否')" not in sql
        for sql in data_sql
    )
    assert all("leaf.output_revision=%s" not in sql for sql in data_sql)
    assert all("other-org" not in str(params) for _sql, params in runner.calls)
    metadata_params = next(
        params for sql, params in runner.calls if "business_flow_projection_outputs" in sql
    )
    assert ["project-1"] in metadata_params
    assert ["project-2"] not in metadata_params

    runner.flow_metadata["output_revision"] = 8
    for flow_row in runner.flow_rows:
        flow_row["output_revision"] = 8
    refreshed = client.get(
        "/read-models/analysis/cost_code",
        params={"project_ids": "project-1", "limit": 2},
        headers=_headers("user-1"),
    )
    assert refreshed.status_code == 200
    assert (
        refreshed.json()["payload"]["base_projection_revision"]
        != payload["base_projection_revision"]
    )
    assert len(_cost_scope_flow_calls(runner)) == 2


def test_cost_code_preserves_total_flow_project_fields_without_reanalysis() -> None:
    runner = _AnalysisRunner()
    for flow in runner.flow_rows:
        flow["recognized_project_name"] = "Project Two"
        flow["flow_project"] = "Project Two | Project Three"
        flow["flow_cost_code"] = "99-77-0000"
    client = _client(runner)

    response = client.get(
        "/read-models/analysis/cost_code",
        params={"project_ids": "project-1", "limit": 100},
        headers=_headers("user-1"),
    )

    assert response.status_code == 200
    details = [
        row["values"]
        for row in response.json()["payload"]["rows"]
        if row["values"]["row_kind"] == "detail"
    ]
    assert {str(row.get("project_name") or "") for row in details} == {
        "Project Two | Project Three"
    }
    assert {str(row.get("recognized_project_name") or "") for row in details} == {
        "Project Two"
    }
    assert {str(row.get("flow_project") or "") for row in details} == {
        "Project Two | Project Three"
    }
    assert all(
        "Project Two | Project Three" in str(row.get("flow_detail") or "")
        for row in details
    )
    assert {str(row.get("_source_flow_project") or "") for row in details} == {
        "Project Two | Project Three"
    }
    assert {str(row.get("flow_cost_code") or "") for row in details} == {
        "99-77-0000"
    }
    flow_sql = [
        sql
        for sql, _params in runner.calls
        if "from business_flow_projection_leaf_rows" in sql
        and "source.desc_reason as flow_reason" in sql
    ]
    assert flow_sql
    assert all("source.sw_project_addr" in sql for sql in flow_sql)
    assert all("source.sw_cost_code" in sql for sql in flow_sql)


def test_contract_ledger_runtime_rows_keep_each_split_under_its_contract() -> None:
    normalized = normalize_runtime_snapshot(
        "contract_ledger",
        {
            "contracts": [
                {"id": "contract-a", "project_name": "Alpha", "revision": 1},
                {"id": "contract-b", "project_name": "Beta", "revision": 1},
            ],
            "lines": [
                {
                    "id": "line-b",
                    "contract_id": "contract-b",
                    "project_name": "Beta",
                    "revision": 1,
                },
                {
                    "id": "line-a",
                    "contract_id": "contract-a",
                    "project_name": "Alpha",
                    "revision": 1,
                },
            ],
            "source_complete": True,
            "empty_authority_verified": False,
            "projection_revision": "contract-ledger:1",
        },
    )

    assert [
        (
            row["values"]["row_kind"],
            row["values"].get("contract_id", row["entity_id"]),
            row["level"],
            row["cost_code_level"],
            row["parent_row_key"],
        )
        for row in normalized["rows"]
    ] == [
        ("contract", "contract-a", 0, 1, ""),
        ("line", "contract-a", 1, 2, "contract-a"),
        ("contract", "contract-b", 0, 1, ""),
        ("line", "contract-b", 1, 2, "contract-b"),
    ]
    assert normalized["rows"][0]["is_group"] is False
    assert normalized["rows"][0]["background"] != normalized["rows"][1]["background"]


def test_empty_flow_scope_uses_project_rollup_facts_instead_of_publishing_blank_views() -> None:
    runner = _AnalysisRunner()
    runner.flow_rows.clear()

    cost_code = read_analysis_projection(
        runner,
        org_id="local",
        view_key="cost_code",
        project_ids=("project-1",),
        limit=250,
        cursor="",
    )
    fee_category = read_analysis_projection(
        runner,
        org_id="local",
        view_key="fee_category",
        project_ids=("project-1",),
        limit=250,
        cursor="",
    )

    cost_rows = {row["row_key"]: row["values"] for row in cost_code["rows"]}
    assert cost_rows["scope:01-00-0010"]["bg_amount"] == "30.00"
    assert cost_rows["scope:01-00-0010"]["flow_count"] == 0
    assert cost_rows["scope:01-00-0010"]["row_kind"] == "header"
    assert fee_category["rows"]
    assert any(
        row["values"]["scope_cost_code"] == "01-00-0010"
        for row in fee_category["rows"]
    )
    from business_api.runtime_snapshots import merge_runtime_pages, normalize_runtime_snapshot

    cost_native = merge_runtime_pages("cost_code", [cost_code])
    cost_native.update(
        {
            "project_id": "project-1",
            "source_complete": True,
            "empty_authority_verified": True,
        }
    )
    fee_native = merge_runtime_pages("fee_category", [fee_category])
    fee_native.update(
        {
            "project_id": "project-1",
            "source_complete": True,
            "empty_authority_verified": True,
        }
    )
    normalized_cost = normalize_runtime_snapshot("cost_code", cost_native)
    normalized_fee = normalize_runtime_snapshot("fee_category", fee_native)
    assert normalized_cost["state"] == "ready"
    assert normalized_fee["state"] == "ready"
    assert sum(
        "select project_id,values,output_revision" in sql
        for sql, _params in runner.calls
    ) == 2

    runner.project_financial_rows["project-1"]["values"].update(
        {"budget_version_id": "", "financial_by_cost_code": []}
    )
    dictionary_only = read_analysis_projection(
        runner,
        org_id="local",
        view_key="cost_code",
        project_ids=("project-1",),
        limit=250,
        cursor="",
    )
    assert len(dictionary_only["rows"]) == len(runner.cost_code_rows)
    assert all(row["values"]["flow_count"] == 0 for row in dictionary_only["rows"])


def test_fee_category_keeps_explicit_zero_budget_presence() -> None:
    rows = analysis_projections._build_empty_flow_fee_category_rows(
        {
            "entries": {
                "01-00-0000": {
                    "description": "Framing Labor",
                    "desc_zh": "框架人工",
                }
            },
            "cost_code_rows": [
                {
                    "code": "01-00-0000",
                    "description": "Framing Labor",
                    "desc_zh": "框架人工",
                }
            ],
            "facts": {
                "01-00-0000": {
                    "cost_code": "01-00-0000",
                    "level": 1,
                    "has_own_budget": True,
                    "own_budget_amount": 0,
                    "own_incurred_amount": 25,
                    "own_paid_amount": 0,
                    "own_contract_amount": 0,
                    "budget_overrun": 25,
                    "budget_surplus": None,
                    "row_count": 1,
                }
            },
        }
    )

    header = next(row["values"] for row in rows if row["values"]["row_kind"] == "header")
    assert header["fee_incurred_dynamic_cost"] == "25.00"
    for field in (
        "fee_unincurred_dynamic_cost",
        "fee_dynamic_cost",
        "fee_budget_overrun",
        "fee_budget_surplus",
    ):
        assert header[field] == ""


def test_fee_category_keeps_own_budget_and_incurred_without_allocating_forecast() -> None:
    entries = {
        "01-00-0000": {"description": "Framing Labor", "level": 1},
        "03-00-0000": {"description": "Concrete", "level": 1},
        "03-10-0000": {"description": "Concrete Labor", "level": 2},
        "06-00-0000": {"description": "Framing Material", "level": 1},
    }
    facts = {
        "01-00-0000": {
            "cost_code": "01-00-0000",
            "level": 1,
            "has_own_budget": True,
            "own_budget_amount": 100,
            "own_incurred_amount": 150,
            "budget_overrun": 50,
            "budget_surplus": None,
            "pending_amount": None,
            "row_count": 1,
        },
        "03-00-0000": {
            "cost_code": "03-00-0000",
            "level": 1,
            "pending_amount": 300,
            "budget_overrun": None,
            "budget_surplus": None,
        },
        "03-10-0000": {
            "cost_code": "03-10-0000",
            "level": 2,
            "has_own_budget": True,
            "own_budget_amount": 400,
            "own_incurred_amount": 100,
            "pending_amount": 300,
            # Historical snapshots may carry stale non-L1 variance values.
            # They are audit data, not a display authority.
            "budget_overrun": 999,
            "budget_surplus": 888,
            "row_count": 1,
        },
        "06-00-0000": {
            "cost_code": "06-00-0000",
            "level": 1,
            "has_own_budget": True,
            "own_budget_amount": 100,
            "own_incurred_amount": 50,
            "pending_amount": 0,
            "budget_overrun": None,
            "budget_surplus": 50,
            "row_count": 1,
        },
    }
    rows = analysis_projections._build_empty_flow_fee_category_rows(
        {
            "entries": entries,
            "cost_code_rows": [
                {"code": code, **entry} for code, entry in entries.items()
            ],
            "facts": facts,
        }
    )
    headers = [row["values"] for row in rows if row["values"]["row_kind"] == "header"]

    assert round(sum(float(row["fee_budget_amount"] or 0) for row in headers), 2) == 600
    assert (
        round(sum(float(row["fee_incurred_dynamic_cost"] or 0) for row in headers), 2)
        == 300
    )
    for row in [item["values"] for item in rows]:
        for field in (
            "fee_unincurred_dynamic_cost",
            "fee_dynamic_cost",
            "fee_budget_overrun",
            "fee_budget_surplus",
        ):
            assert row[field] == ""

    presentation, _normalized = normalize_runtime_presentation_row(
        "fee_category",
        row_key=rows[0]["row_key"],
        raw=rows[0]["values"],
        values=rows[0]["values"],
    )
    for field in (
        "fee_unincurred_dynamic_cost",
        "fee_dynamic_cost",
        "fee_budget_overrun",
        "fee_budget_surplus",
    ):
        assert presentation["tooltips"][field]["message_key"] == (
            "grid.tooltip.fee_category.unallocated_financial"
        )


def test_uncategorized_cost_code_keeps_legacy_display_and_adds_semantic_identity() -> None:
    assert _scope_cost_code(UNCATEGORIZED_COST_CODE_BUCKET_ID, {}) == "(unrecognized)"
    assert _cost_code_parent_key(
        f"cc-{UNCATEGORIZED_COST_CODE_BUCKET_ID}", {}
    ) == f"scope:{UNCATEGORIZED_COST_CODE_BUCKET_ID}"

    rows = _build_empty_flow_cost_code_rows(
        {
            "entries": {"(unrecognized)": {}},
            "facts": {"(unrecognized)": {"cost_code": "(unrecognized)"}},
            "contract_displays": {},
        }
    )

    assert len(rows) == 1
    values = rows[0]["values"]
    assert values["cc_code"] == "(未分类)"
    assert values["cost_code_key"] == UNCATEGORIZED_COST_CODE_BUCKET_ID
    assert values["scope_cost_code_key"] == UNCATEGORIZED_COST_CODE_BUCKET_ID


def test_presented_uncategorized_flow_gets_zero_fact_when_excluded_from_dynamic() -> None:
    facts = _financial_facts_by_code(
        [
            {
                "project_id": "B014",
                "output_revision": 7,
                "values": {
                    "financial_authority_profile": "calculation_2_2_0_p1",
                    "financial_by_cost_code_schema_version": (
                        COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION
                    ),
                    "budget_cost_code_allocation_state": "verified",
                    "financial_by_cost_code": [],
                },
            }
        ],
        project_ids=("B014",),
        entries={},
        expected_revision=7,
        presented_codes=("(unrecognized)",),
    )

    assert facts["(unrecognized)"]["row_count"] == 0.0
    assert facts["(unrecognized)"]["footer_dynamic_amount"] == 0.0


def test_empty_flow_mixed_directory_renders_parent_before_older_child() -> None:
    codes = ("01-56-0011", "01-00-0000", "01-56-0000")
    rows = _build_empty_flow_cost_code_rows({
        "entries": {code: {"sort_index": n} for n, code in enumerate(codes)},
        "facts": {code: {"cost_code": code, "level": level}
                  for code, level in zip(codes, (3, 1, 2), strict=True)},
    })
    assert [row["row_key"] for row in rows] == ["scope:01-00-0000", "scope:01-56-0000", "scope:01-56-0011"]
    assert [row["values"]["parent_row_key"] for row in rows] == ["", "scope:01-00-0000", "scope:01-56-0000"]
    assert [row["_sort_key"] for row in rows] == ["00000000", "00000001", "00000002"]


def test_empty_flow_cost_code_preserves_zero_lock_and_parent_mismatch_signal() -> None:
    rows = _build_empty_flow_cost_code_rows(
        {
            "entries": {
                "01-00-0000": {
                    "level": 1,
                    "description": "General Requirements",
                }
            },
            "facts": {
                "01-00-0000": {
                    "level": 1,
                    "pending_amount": 0,
                    "dynamic_amount": 25,
                    "incurred_amount": 25,
                    "pending_children_mismatch": True,
                }
            },
            "cost_code_override_revisions": {
                ("01-00-0000", "unincurred"): 7,
            },
        }
    )

    values = rows[0]["values"]
    assert values["subject_unincurred_dynamic_cost"] == ""
    assert values["pending_children_mismatch"] is True
    assert values["cost_code_override_revisions"]["unincurred"] == 7


def test_cost_code_projection_leaves_missing_immediate_parent_unbound() -> None:
    runner = _AnalysisRunner()
    runner.cost_code_rows.extend(
        [
            {
                "code": "04-00-0000",
                "description": "Masonry",
                "desc_zh": "砌体",
                "scope_en": "",
                "scope_zh": "",
                "level": 1,
                "sort_index": 53,
            },
            {
                "code": "04-02-0010",
                "description": "Fixture leaf without imported L2",
                "desc_zh": "",
                "scope_en": "",
                "scope_zh": "",
                "level": 3,
                "sort_index": 0,
            },
        ]
    )
    runner.flow_metadata["cost_code_count"] = 6
    runner.flow_metadata["cost_code_revision_sum"] = 8

    payload = read_analysis_projection(
        runner,
        org_id="local",
        view_key="cost_code",
        project_ids=("project-1",),
        limit=250,
        cursor="",
    )
    rows = {row["row_key"]: row["values"] for row in payload["rows"]}

    assert rows["scope:04-00-0000"]["parent_row_key"] == ""
    assert rows["scope:04-02-0010"]["cost_code_level"] == 3
    assert rows["scope:04-02-0010"]["parent_row_key"] == ""


def test_fee_category_analysis_projection_matches_local_no_contract_oracle() -> None:
    runner = _AnalysisRunner()
    runner.project_financial_rows["project-1"]["values"]["financial_by_cost_code"][-1][
        "cost_code"
    ] = "99-99-9999"
    client = _client(runner)

    response = client.get(
        "/read-models/analysis/fee_category",
        params={"project_ids": "project-1", "limit": 10},
        headers=_headers("user-1"),
    )

    assert response.status_code == 200
    payload = response.json()["payload"]
    assert payload["view_key"] == "fee_category"
    expected = [
        classify_fee_category("01-00-0010", "Framing Labor"),
        classify_fee_category("01-00-0020", "Framing Material"),
        classify_fee_category("99-99-9999", "Unknown"),
    ]
    headers = [row["values"] for row in payload["rows"] if row["values"]["row_kind"] == "header"]
    details = [row["values"] for row in payload["rows"] if row["values"]["row_kind"] == "detail"]
    assert [row["fee_category"] for row in headers] == expected
    assert [row["fee_category_key"] for row in headers] == [
        fee_category_key(value) for value in expected
    ]
    assert all(row["fee_leaf_code_count"] == 1 for row in headers)
    assert [row["fee_incurred_dynamic_cost"] for row in headers] == [
        "30.00",
        "20.00",
        "5.00",
    ]
    assert [row["scope_cost_code"] for row in details] == [
        "01-00-0010",
        "01-00-0020",
        "",  # Unknown code has no dictionary scope.
    ]
    assert all(row["parent_row_key"].startswith("fee:") for row in details)
    assert FEE_SUBCONTRACTOR not in expected
    fee_sql = next(
        sql for sql, _params in runner.calls if "canonical_flow_cost_facts.v1" in sql
    )
    assert "business_flow_projection_leaf_rows" in fee_sql
    assert "include_state.column='include_in_dynamic'" in fee_sql
    assert "fact.include_in_dynamic='yes'" in fee_sql
    assert "scoped_records as materialized" in fee_sql
    assert "fact.org_id=scope.org_id" in fee_sql
    assert "fact.project_id=scope.project_id" in fee_sql
    assert "fact.source_key=scope.source_key" in fee_sql
    assert "fact.record_key=scope.record_key" in fee_sql
    assert "fact.row_id=scope.row_id" in fee_sql
    assert " offset " not in f" {fee_sql} "


def test_fee_category_uses_leaf_description_for_preserved_raw_cost_code() -> None:
    runner = _AnalysisRunner()
    runner.project_financial_rows["project-1"]["values"]["financial_by_cost_code"][-1][
        "cost_code"
    ] = "12-30-0010"
    runner.flow_rows[-1]["recognized_cost_code"] = "12-30-0010"
    runner.flow_rows[-1]["recognized_cost_code_desc"] = "Labor"
    client = _client(runner)

    response = client.get(
        "/read-models/analysis/fee_category",
        params={"project_ids": "project-1", "limit": 10},
        headers=_headers("user-1"),
    )

    assert response.status_code == 200
    details = [
        row["values"]
        for row in response.json()["payload"]["rows"]
        if row["values"]["row_kind"] == "detail"
    ]
    raw_detail = next(row for row in details if row["scope_cost_code"] == "")
    # P1 classifies preserved raw codes from the live dictionary entry only;
    # a recognition snapshot description is not a dictionary substitute.
    assert raw_detail["parent_row_key"] == (
        f"fee:{fee_category_key(classify_fee_category('12-30-0010', ''))}"
    )


def test_cost_code_contract_display_excludes_foreign_project_contracts() -> None:
    runner = _AnalysisRunner()
    runner.contract_rows = [
        {
            "contract_id": "contract-z",
            "contract_name": " Framing Contract",
            "vendor_name": "Worker A",
            "contract_amount": 100,
            "signed_date": "2026-01-01",
            "contracting_method": "Lump sum",
            "award_status": "已中标",
            "contract_project_id": "project-1",
            "contract_project_name": "Project One",
            "line_id": "line-1",
            "line_project_id": "project-1",
            "scope_cost_code": "01-00-0010",
            "split_amount": 75,
        },
        {
            "contract_id": "contract-a",
            "contract_name": "Global Framing Contract",
            "vendor_name": "Worker Global",
            "contract_amount": 50,
            "signed_date": "2026-01-02",
            "contracting_method": "Lump sum",
            "award_status": "已中标",
            "contract_project_id": "project-2",
            "contract_project_name": "Project Two",
            "line_id": "line-global",
            "line_project_id": "project-2",
            "scope_cost_code": "01-00-0010",
            "split_amount": 50,
        },
    ]
    for fact in runner.project_financial_rows["project-1"]["values"]["financial_by_cost_code"]:
        if fact["cost_code"] in {"01", "01-00", "01-00-0010"}:
            fact["contract_amount"] = 75.0
        if fact["cost_code"] == "01-00-0010":
            fact["own_contract_amount"] = 75.0
        for flow in runner.flow_rows[:2]:
            flow["contract_ids_json"] = '["contract-z"]'
            flow["recognized_project_name"] = "Project One"
    client = _client(runner)

    response = client.get(
        "/read-models/analysis/cost_code",
        params={"project_ids": "project-1", "limit": 20},
        headers=_headers("user-1"),
    )

    assert response.status_code == 200
    rows = {row["row_key"]: row["values"] for row in response.json()["payload"]["rows"]}
    labor = rows["scope:01-00-0010"]
    contract_names = labor["subject_contract_names"]
    assert "Framing Contract" in contract_names
    assert "Global Framing Contract" not in contract_names
    assert labor["subject_contract_amount"] == "75.00 / 30.00"
    assert labor["subject_contract_commitment"] == 75.0
    assert labor["footer_own"]["subject_contract_amount"] == 75.0
    detail = rows["detail:01-00-0010:speed:record-labor:leaf-labor-1"]
    assert detail["subject_contract_amount"] == "75.00 / 30.00"
    assert detail["subject_contract_commitment"] == 0.0
    assert detail["footer_own"] == {}
    contract_sql = next(
        sql
        for sql, _params in runner.calls
        if "from cloud_contract_ledger contract" in sql and "order by contract.created_at" in sql
    )
    assert "order by contract.created_at,contract.id,line.created_at,line.id" in contract_sql
    assert "coalesce(nullif(line.project_id,''),contract.project_id)=any(%s)" in contract_sql
    assert "vendor_override.column_key='recognized_vendor_id'" in contract_sql
    assert "override_vendor.vendor_name" in contract_sql
    assert not any(
        "with candidate_row_ids as materialized" in sql
        for sql, _params in runner.calls
    )


def test_cost_code_view_uses_total_flow_contract_attribution_without_rematching(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from costflow.services import contract_matching

    runner = _AnalysisRunner()
    runner.flow_rows[0]["contract_ids_json"] = '["live-contract"]'
    runner.contract_rows = [
        {
            "contract_id": "live-contract",
            "contract_name": "Live Contract",
            "award_status": "中标",
            "vendor_name": "Worker A",
            "contract_amount": 20,
            "contract_project_id": "project-1",
            "contract_project_name": "Project One",
            "line_id": "line-1",
            "line_project_id": "project-1",
            "scope_cost_code": "01-00-0010",
            "split_amount": 20,
        }
    ]
    monkeypatch.setattr(
        contract_matching,
        "match_contracts",
        lambda *_args, **_kwargs: pytest.fail("Cost Code view must not re-match Flow rows"),
    )

    payload = read_analysis_projection(
        runner,
        org_id="local",
        view_key="cost_code",
        project_ids=("project-1",),
        limit=250,
        cursor="",
    )

    detail = next(
        row["values"]
        for row in payload["rows"]
        if row["values"].get("row_id") == "leaf-labor-1"
    )
    assert detail["contract_ids"] == ["live-contract"]
    assert "Live Contract" in detail["attributed_contract"]
    assert "live-contract" not in detail["attributed_contract"]
    assert detail["attributed_contract_entries"][0]["id"] == "live-contract"


@pytest.mark.parametrize("with_flows", [True, False])
def test_cost_code_budget_details_survive_actual_analysis_and_cloud_grid(with_flows) -> None:
    runner = _AnalysisRunner()
    if not with_flows:
        runner.flow_rows = []
    original = runner.__call__
    version = {
        "project_id": "project-1", "version_id": "budget-current", "is_current": 1,
        "budget_amount": 100, "summary_row_index": -1, "summary_row_manual": 0,
        "snapshot_json": {"values": [["01-00-0010", "Framing labor", 4, "SF", 25, 100]]},
        "column_label_map_json": {"0": "cost_code", "1": "item", "2": "quantity", "3": "unit", "4": "unit_price", "5": "budget"},
        "recognized_json": {"0": {"cost_code": "01-00-0010 Framing Labor"}},
    }

    def fetchall(sql, params):
        if "from cloud_project_budget_versions" in sql:
            return [version]
        return original(sql, params)

    native = read_analysis_projection(fetchall, org_id="local", view_key="cost_code",
                                     project_ids=("project-1",), limit=250, cursor="")
    header = next(row["values"] for row in native["rows"] if row["row_key"] == "scope:01-00-0010")
    assert header["bg_qty"] == "4.0"
    assert header["bg_unit"] == "SF"
    assert header["bg_price"] == "25.00"
    assert header["__budget_detail"][0]["item"] == "Framing labor"
    # The workbook supplies detail; the persisted rollup remains money authority.
    assert header["bg_amount"] == "30.00"
    runtime = normalize_runtime_snapshot("cost_code", native)
    snapshot = SimpleNamespace(rows=tuple(runtime["rows"]), presentation=runtime["presentation"],
                               revision="r1", payload=runtime)
    host = SimpleNamespace(_v2_hidden_keys=set(), _v2_is_admin_user=lambda: True)
    from costflow.views.grid_columns import ViewMode
    rows, _flat, _metadata = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(host, snapshot, ViewMode.COST_CODE)
    displayed = next(row for row in rows if row.row_id == "scope:01-00-0010")
    assert displayed.cells["bg_qty"] in {"4.0", "4.00"}
    assert displayed.cells["bg_price"] == "25.00"
    assert displayed.raw_cells["__budget_detail"][0]["quantity"] == 4


def test_p1_contract_matching_uses_contract_header_project_and_keeps_all_lines() -> None:
    rows = [
        {
            "contract_id": "contract-1",
            "contract_name": " Framing Contract",
            "vendor_name": "Worker A",
            "contract_amount": 100,
            "signed_date": "2026-01-01",
            "contracting_method": "Lump sum",
            "contract_project_id": "project-1",
            "contract_project_name": "Project One",
            "line_id": "line-1",
            "line_project_id": "project-2",
            "scope_cost_code": "01-00-0010",
            "split_amount": 75,
        },
        {
            "contract_id": "contract-1",
            "contract_name": " Framing Contract",
            "vendor_name": "Worker A",
            "contract_amount": 100,
            "signed_date": "2026-01-01",
            "contracting_method": "Lump sum",
            "contract_project_id": "project-1",
            "contract_project_name": "Project One",
            "line_id": "line-2",
            "line_project_id": "project-3",
            "scope_cost_code": "01-00-0020",
            "split_amount": 25,
        },
    ]

    contracts = _p1_ledger_contracts(
        rows,
        project_rows=[
            {
                "project_id": "project-1",
                "project_number": "1",
                "project_name": "Project One",
            }
        ],
    )

    assert len(contracts) == 1
    assert contracts[0].name == " Framing Contract"
    assert contracts[0].project == "Project One"
    assert contracts[0].lines == [
        ("01-00-0010", 75.0),
        ("01-00-0020", 25.0),
    ]


def test_metrics_analysis_projection_matches_local_cost_summary_mapping() -> None:
    runner = _AnalysisRunner()
    client = _client(runner)

    response = client.get(
        "/read-models/analysis/metrics",
        params={"project_ids": "project-1", "limit": 10},
        headers=_headers("user-1"),
    )

    assert response.status_code == 200
    payload = response.json()["payload"]
    assert payload["view_key"] == "metrics"
    assert payload["component_revisions"]["project_rollup"] == 9
    oracle_summary = SimpleNamespace(
        confirmed_rows=(
            SimpleNamespace(
                row_key="project-1",
                values={
                    "summary_project_id": "project-1",
                    "summary_project_name": "Project One",
                    "summary_area": 120,
                    "summary_budget_amount": 1000,
                    "summary_dynamic_cost": 400,
                    "summary_budget_unit_metric": 1000 / 120,
                    "summary_dynamic_unit_metric": 400 / 120,
                },
            ),
        )
    )
    expected = dict(build_cost_metrics_analysis_view(oracle_summary).rows[0].values)
    assert payload["rows"] == [
        {
            "row_key": "metrics:project-1",
            "section": "confirmed",
            "group_key": "project-1",
            "values": expected,
        }
    ]
    metric_sql = next(sql for sql, _params in runner.calls if "business_project_financial_current_read rollup" in sql)
    assert "cloud_project_master" in metric_sql
    assert " offset " not in f" {metric_sql} "
    assert " limit %s" in metric_sql


def test_analysis_projection_etag_and_cursor_fail_closed_across_scope_and_revision() -> None:
    runner = _AnalysisRunner()
    client = _client(runner)
    params = {"project_ids": "project-1", "limit": 2}

    first = client.get(
        "/read-models/analysis/cost_code",
        params=params,
        headers=_headers("user-1"),
    )

    assert first.status_code == 200
    payload = first.json()["payload"]
    expected_etag = f'"{payload["canonical_hash"]}"'
    assert first.headers["etag"] == expected_etag
    assert first.headers["x-projection-revision"] == payload["projection_revision"]

    conditional_headers = _headers("user-1") | {"If-None-Match": expected_etag}
    not_modified = client.get(
        "/read-models/analysis/cost_code",
        params=params,
        headers=conditional_headers,
    )
    assert not_modified.status_code == 304
    assert not_modified.content == b""
    assert not_modified.headers["etag"] == expected_etag

    cross_scope = client.get(
        "/read-models/analysis/cost_code",
        params={
            "project_ids": "project-2",
            "limit": 2,
            "cursor": payload["next_cursor"],
        },
        headers=_headers("user-1"),
    )
    assert cross_scope.status_code == 400
    assert cross_scope.json()["code"] == "invalid_cursor"

    runner.flow_metadata["output_revision"] = 8
    stale_revision = client.get(
        "/read-models/analysis/cost_code",
        params={**params, "cursor": payload["next_cursor"]},
        headers=_headers("user-1"),
    )
    assert stale_revision.status_code == 400
    assert stale_revision.json()["code"] == "invalid_cursor"


def test_analysis_projection_empty_edit_scope_retains_organization_read_access() -> None:
    runner = _AnalysisRunner()
    client = _client(runner)

    response = client.get(
        "/read-models/analysis/metrics",
        headers=_headers("no-projects"),
    )

    assert response.status_code == 200
    payload = response.json()["payload"]
    assert payload["project_ids"] == ["project-1", "project-2"]
    assert [(row["group_key"], row["values"]["project_name"]) for row in payload["rows"]] == [
        ("project-1", "Project One"), ("project-2", "Project Two"),
    ]
    assert any("business_project_financial_current_read rollup" in sql for sql, _params in runner.calls)


def test_payment_projection_is_flat_zero_filled_and_revision_scoped() -> None:
    flow_sql = ""

    def payment_runner(query: str, _params: tuple[Any, ...]):
        nonlocal flow_sql
        normalized = " ".join(query.lower().split())
        if "from business_flow_projection_outputs" in normalized:
            return [
                {
                    "output_revision": 7,
                    "generated_at": "2026-07-11T10:00:00+00:00",
                    "project_rollup_revision": 3,
                }
            ]
        if "from business_flow_projection_leaf_rows" in normalized:
            flow_sql = normalized
            assert "canonical_flow_cost_facts.v1" in normalized
            assert "fact.cost_code" in normalized
            assert "fact.include_in_dynamic='yes'" in normalized
            return [
                {
                    "project_id": "project-1",
                    "cost_code": "01 Raw Scope",
                    "split_amount": 10,
                    "record_key": "r1",
                    "flow_type": "Speed Lark",
                    "status": "Approved",
                    "request_no": "20260105",
                    "dynamic_override": "",
                    "project_name": "Project One",
                    "cost_code_description": "Labor",
                    "cost_code_description_zh": "人工",
                    "budget_amount": "100",
                    "dynamic_cost": "20",
                    "incurred_cost": "10",
                }
            ]
        if "from cloud_off_process_payments" in normalized:
            return []
        raise AssertionError(normalized)

    payload = read_analysis_projection(
        payment_runner,
        org_id="local",
        view_key="payment",
        project_ids=("project-1",),
        limit=10,
        cursor="",
        granularity="month",
        record_keys=("r1",),
    )
    assert payload["rows"] == [
        {
            "row_key": "payment:project-1\x1f01 Raw Scope\x1f2026-01-01",
            "section": "confirmed",
            "group_key": "project-1",
            "values": {
                "project_id": "project-1",
                "project_name": "Project One",
                "cost_code": "01 Raw Scope",
                "cost_code_key": "01 Raw Scope",
                "cost_code_description": "Labor",
                "cost_code_description_zh": "人工",
                "budget_amount": 100.0,
                "dynamic_cost": 20.0,
                "incurred_cost": 10.0,
                "period_start": "2026-01-01",
                "period_label": "26M1",
                "period_key": "26M1",
                "granularity": "month",
                "payment_amount": 10.0,
            },
        }
    ]
    assert payload["component_revisions"] == {"flow": 7, "project_rollup": 3}
    assert "sum(fact.split_amount) as split_amount" in flow_sql
    assert "group by fact.project_id,fact.cost_code" in flow_sql


def test_payment_uncached_page_reads_bounded_project_batches() -> None:
    flow_batches: list[tuple[str, ...]] = []

    def payment_runner(query: str, params: tuple[Any, ...]):
        normalized = " ".join(query.lower().split())
        if "from business_flow_projection_outputs" in normalized:
            return [
                {
                    "output_revision": 7,
                    "generated_at": "2026-07-11T10:00:00+00:00",
                    "project_rollup_revision": 3,
                }
            ]
        if "from business_flow_projection_leaf_rows" in normalized:
            projects = tuple(params[1])
            flow_batches.append(projects)
            if "project-17" not in projects:
                return []
            return [
                {
                    "project_id": "project-17",
                    "cost_code": "01",
                    "split_amount": 10,
                    "flow_type": "Speed Lark",
                    "status": "Approved",
                    "request_no": "20260105",
                    "dynamic_override": "",
                    "project_name": "Project 17",
                }
            ]
        if "from cloud_off_process_payments" in normalized:
            return []
        raise AssertionError(normalized)

    payload = read_analysis_projection(
        payment_runner,
        org_id="local",
        view_key="payment",
        project_ids=tuple(f"project-{index:02d}" for index in range(1, 21)),
        limit=1,
        cursor="",
        derived_rows_cache=None,
    )

    assert payload["rows"][0]["values"]["project_id"] == "project-17"
    assert flow_batches == [
        tuple(f"project-{index:02d}" for index in range(1, 17)),
        tuple(f"project-{index:02d}" for index in range(17, 21)),
    ]


def test_payment_provider_reuses_revision_bound_widget_across_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from business_api import postgres_read_models

    widget_calls: list[tuple[str, tuple[str, ...]]] = []

    def payment_widget(_fetchall, *, org_id: str, project_ids: tuple[str, ...]):
        widget_calls.append((org_id, project_ids))
        return {
            "schema_version": "payment_widget.v1",
            "project_ids": list(project_ids),
        }

    revision = 7

    def payment_runner(query: str, _params: tuple[Any, ...]):
        normalized = " ".join(query.lower().split())
        if "from business_flow_projection_outputs" in normalized:
            return [
                {
                    "output_revision": revision,
                    "generated_at": "2026-07-11T10:00:00+00:00",
                    "project_rollup_revision": 3,
                }
            ]
        if "from business_flow_projection_leaf_rows" in normalized:
            return [
                {
                    "project_id": "project-1",
                    "cost_code": "01",
                    "split_amount": 10,
                    "record_key": "r1",
                    "flow_type": "Speed Lark",
                    "status": "Approved",
                    "request_no": "20260105",
                    "dynamic_override": "",
                    "project_name": "Project One",
                },
                {
                    "project_id": "project-1",
                    "cost_code": "01",
                    "split_amount": 20,
                    "record_key": "r2",
                    "flow_type": "Speed Lark",
                    "status": "Approved",
                    "request_no": "20260205",
                    "dynamic_override": "",
                    "project_name": "Project One",
                },
            ]
        if "from cloud_off_process_payments" in normalized:
            return []
        raise AssertionError(normalized)

    monkeypatch.setattr(postgres_read_models, "payment_widget_payload", payment_widget)
    provider = _ScopedAnalysisProvider(
        "",
        org_id="local",
        query_runner=payment_runner,
    )

    first = provider.analysis_projection(
        view_key="payment",
        project_ids=("project-1",),
        limit=1,
    )
    second = provider.analysis_projection(
        view_key="payment",
        project_ids=("project-1",),
        limit=1,
        cursor=first["next_cursor"],
    )
    revision = 8
    provider.analysis_projection(
        view_key="payment",
        project_ids=("project-1",),
        limit=1,
    )
    provider.analysis_projection(
        view_key="payment",
        project_ids=("project-2",),
        limit=1,
    )
    revision = 9
    complete_first = provider.complete_analysis_projection(
        view_key="payment",
        project_ids=("project-1",),
        limit=1,
    )
    complete_second = provider.complete_analysis_projection(
        view_key="payment",
        project_ids=("project-1",),
        limit=1,
        cursor=complete_first["next_cursor"],
    )

    assert first["widget_payload"] == second["widget_payload"]
    assert complete_first["widget_payload"]["schema_version"] == "payment_widget.v1"
    assert "widget_payload" not in complete_second
    assert widget_calls == [
        ("local", ("project-1",)),
        ("local", ("project-1",)),
        ("local", ("project-2",)),
        ("local", ("project-1",)),
    ]


def test_payment_projection_uses_off_process_child_payments_only() -> None:
    queries: list[str] = []

    def payment_runner(query: str, _params: tuple[Any, ...]):
        normalized = " ".join(query.lower().split())
        queries.append(normalized)
        if "from business_flow_projection_outputs" in normalized:
            return [
                {
                    "output_revision": 7,
                    "generated_at": "2026-07-11T10:00:00+00:00",
                    "project_rollup_revision": 3,
                }
            ]
        if "from business_flow_projection_leaf_rows" in normalized:
            assert "canonical_flow_cost_facts.v1" in normalized
            assert "include_state.org_id=leaf.org_id" in normalized
            assert "fact.include_in_dynamic='yes'" in normalized
            return []
        if "from cloud_off_process_payments" in normalized:
            assert "parent.org_id=payment.org_id" in normalized
            assert "parent.include_in_dynamic" in normalized
            return [
                {
                    "project_id": "project-1",
                    "cost_code": "01",
                    "amount": 25,
                    "pay_date": "2026-01-05",
                    "project_name": "Project One",
                },
                {
                    "project_id": "project-1",
                    "cost_code": "01",
                    "amount": -5,
                    "pay_date": "2026-02-10",
                    "project_name": "Project One",
                },
            ]
        raise AssertionError(normalized)

    payload = read_analysis_projection(
        payment_runner,
        org_id="local",
        view_key="payment",
        project_ids=("project-1",),
        limit=10,
        cursor="",
        granularity="month",
    )

    assert [row["values"]["payment_amount"] for row in payload["rows"]] == [
        25.0,
        -5.0,
    ]
    assert [row["values"]["period_start"] for row in payload["rows"]] == [
        "2026-01-01",
        "2026-02-01",
    ]
    assert not any("from cloud_off_process_cost where" in query for query in queries)


def test_payment_projection_parent_without_child_payment_is_zero() -> None:
    def payment_runner(query: str, _params: tuple[Any, ...]):
        normalized = " ".join(query.lower().split())
        if "from business_flow_projection_outputs" in normalized:
            return [
                {
                    "output_revision": 7,
                    "generated_at": "2026-07-11T10:00:00+00:00",
                    "project_rollup_revision": 3,
                }
            ]
        if "from business_flow_projection_leaf_rows" in normalized:
            return []
        if "from cloud_off_process_payments" in normalized:
            return []
        raise AssertionError(normalized)

    payload = read_analysis_projection(
        payment_runner,
        org_id="local",
        view_key="payment",
        project_ids=("project-1",),
        limit=10,
        cursor="",
    )

    assert payload["rows"] == []


def test_cost_scope_reads_total_flow_contract_ids_without_secondary_query() -> None:
    runner = _AnalysisRunner()
    runner.flow_metadata["contract_rollup_revision"] = 99
    runner.flow_rows[0]["contract_ids_json"] = '["contract-from-current-row"]'
    runner.flow_rows[0]["attachment"] = "https://example.test/persisted-flow"
    runner.flow_rows[0]["attributed_contract_entries"] = [{
        "id": "contract-from-current-row", "name": "Demolition",
        "vendor": "Randazzo", "contract_method": "Labor and Materials", "total_amount": 51000,
    }]

    payload = read_analysis_projection(
        runner,
        org_id="local",
        view_key="cost_code",
        project_ids=("project-1",),
        limit=250,
        cursor="",
    )

    detail = next(
        row
        for row in payload["rows"]
        if row["row_key"] == "detail:01-00-0010:speed:record-labor:leaf-labor-1"
    )
    assert detail["values"]["contract_ids"] == ["contract-from-current-row"]
    assert "Demolition" in detail["values"]["attributed_contract"]
    assert "contract-from-current-row" not in detail["values"]["attributed_contract"]
    assert detail["values"]["flow_url"] == "https://example.test/persisted-flow"
    assert detail["values"]["attributed_contract_entries"] == runner.flow_rows[0]["attributed_contract_entries"]
    assert not any(
        "with candidate_row_ids as materialized" in query
        for query, _params in runner.calls
    )


def test_cost_code_financial_headers_do_not_leak_summary_values_into_details() -> None:
    runner = _AnalysisRunner()
    facts = {
        str(fact["cost_code"]): fact
        for fact in runner.project_financial_rows["project-1"]["values"][
            "financial_by_cost_code"
        ]
    }
    facts["01"].update(
        {
            "budget_overrun": 6,
            "budget_surplus": 4,
        }
    )
    facts["01-00-0010"].update(
        {
            "pending_amount": 8,
            "dynamic_amount": 38,
            # Every subject level now publishes its own authoritative variance.
            "budget_overrun": 9,
            "budget_surplus": 7,
        }
    )

    payload = read_analysis_projection(
        runner,
        org_id="local",
        view_key="cost_code",
        project_ids=("project-1",),
        limit=250,
        cursor="",
    )
    rows = [row["values"] for row in payload["rows"]]
    l1_header = next(
        row
        for row in rows
        if row["row_kind"] == "header" and row["scope_cost_code"] == "01"
    )
    l3_header = next(
        row
        for row in rows
        if row["row_kind"] == "header"
        and row["scope_cost_code"] == "01-00-0010"
    )
    l3_details = [
        row
        for row in rows
        if row["row_kind"] == "detail"
        and row["parent_row_key"] == "scope:01-00-0010"
    ]

    assert l1_header["subject_budget_overrun"] == "6.00"
    assert l1_header["subject_budget_surplus"] == "4.00"
    assert l3_header["subject_unincurred_dynamic_cost"] == "8.00"
    assert l3_header["subject_dynamic_cost"] == "38.00"
    assert l3_header["subject_budget_overrun"] == "9.00"
    assert l3_header["subject_budget_surplus"] == "7.00"
    assert l3_details
    assert all(row["subject_unincurred_dynamic_cost"] == "" for row in l3_details)
    assert all(row["subject_budget_overrun"] == "" for row in l3_details)
    assert all(row["subject_budget_surplus"] == "" for row in l3_details)
    assert all(row["subject_dynamic_cost"] == "38.00" for row in l3_details)
    detail_only_fields = {
        "subject_unincurred_dynamic_cost",
        "subject_budget_overrun",
        "subject_budget_surplus",
    }
    assert detail_only_fields.issubset(COST_CODE_SHARED_COLUMNS)
    assert all(
        detail_only_fields.issubset(row["shared_columns"])
        for row in (l1_header, l3_header, *l3_details)
    )


def test_cost_code_provider_runtime_qt_footer_contract_is_end_to_end(request) -> None:
    from costflow.services.i18n import current_language, set_language

    previous = current_language()
    set_language("zh")
    request.addfinalizer(lambda: set_language(previous))
    runner = _AnalysisRunner()
    runner.project_financial_rows["project-1"]["values"]["financial_by_cost_code"][-1][
        "cost_code"
    ] = "99-99-9999"
    for sort_order, flow in enumerate(runner.flow_rows[:2], start=1):
        flow.update(
            {
                "source_row": 4,
                "sort_order": 3 - sort_order,
                "cost_code": "01-00-0020",
                "recognized_cost_code_desc": "Framing Labor",
                "flow_project": "Project detail",
                "has_attachment": True,
                "attachment_count": 2,
                "include_in_dynamic": "",
                "payee": "Worker Payee",
                "level": 3 if sort_order == 2 else 0,
                "split_row_type": "",
            }
        )
    native = read_analysis_projection(
        runner,
        org_id="local",
        view_key="cost_code",
        project_ids=("project-1",),
        limit=250,
        cursor="",
    )
    merged = merge_runtime_pages("cost_code", [native])
    financial = build_financial_contract(
        [runner.project_financial_rows["project-1"]],
        scope_key="project-1",
    )
    runtime_payload = normalize_runtime_snapshot(
        "cost_code",
        attach_financial_contract(
            merged,
            financial,
            scope_key="project-1",
            project_ids=("project-1",),
        ),
    )
    scope = SimpleNamespace(
        account_id="acct",
        org_id="local",
        project_id="project-1",
        view_key="cost_code",
    )
    envelope = SimpleNamespace(
        manifest=SimpleNamespace(
            scope=scope,
            revision="cost-code:r1",
            content_hash=canonical_snapshot_content_hash(runtime_payload),
            event_sequence=7,
        ),
        payload=runtime_payload,
    )

    snapshot = validate_view_snapshot(envelope, expected_scope=scope)
    window = SimpleNamespace(_v2_hidden_keys=set())
    rows, flat_layout, _metadata = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
        window,
        snapshot,
        ViewMode.COST_CODE,
    )
    display = build_cloud_financial_display(
        rows=rows,
        columns=visible_columns(ViewMode.COST_CODE, set()),
        view_key="cost_code",
        scope_key="project-1",
        snapshot_revision=snapshot.revision,
        financial_contract=financial,
    )

    assert flat_layout is False
    assert len(rows) == len(native["rows"])
    assert all(set(COST_CODE_DISPLAY_FIELDS).issubset(row.raw_cells) for row in rows)
    labor_header = next(row for row in rows if row.row_id == "scope:01-00-0010")
    labor_details = [row for row in rows if row.parent_row_key == "scope:01-00-0010"]
    assert labor_header.is_group is True
    assert labor_header.level == 0
    assert labor_header.cost_code_level == 3
    assert labor_header.footer_own["subject_incurred_dynamic_cost"] == 30.0
    assert labor_header.raw_cells["include_in_dynamic"] == ""
    assert labor_header.raw_cells["attachment"] == ""
    assert labor_header.raw_cells["split_row_type"] == ""
    assert [row.source_row_id for row in labor_details] == [
        "leaf-labor-2",
        "leaf-labor-1",
    ]
    assert {(row.source_key, row.record_key) for row in labor_details} == {
        ("speed", "record-labor")
    }
    assert all(row.merge_group == labor_header.merge_group for row in labor_details)
    first_detail = labor_details[0]
    assert first_detail.raw_cells["flow_detail"] == "Labor\nSecond split\nProject detail"
    assert first_detail.raw_cells["flow_project"] == "Project detail"
    assert first_detail.raw_cells["_source_flow_project"] == "Project detail"
    assert first_detail.raw_cells["attachment"] == "yes"
    assert first_detail.raw_cells["include_in_dynamic"] == "yes"
    assert first_detail.raw_cells["split_row_type"] == "split.row_type.cost_code"
    assert first_detail.cells["flow_detail"] == (
        "【原因】Labor\n【明细】Second split\n【归属】Project detail"
    )
    assert first_detail.cells["attachment"] == "有/2"
    assert first_detail.cells["include_in_dynamic"] == "是"
    assert first_detail.cells["split_row_type"] == "拆分科目行"

    from costflow.services.i18n import set_language

    raw_before = deepcopy(first_detail.raw_cells)
    window._v2_cloud_snapshot = snapshot
    window._v2_view_mode = ViewMode.COST_CODE
    window._v2_base_grid_rows = rows
    window._v2_cloud_flow_base_rows = []
    window._v2_dyn_grid = None
    window._v2_cloud_financial_display = None
    window._v2_update_transient_read_only_state = lambda: ""
    window._v2_set_data_state_banner = lambda *_args, **_kwargs: None
    try:
        set_language("en")
        CloudAuthorityMixin._v2_retranslate_loaded_cloud_rows(window)
        assert first_detail.raw_cells == raw_before
        assert first_detail.cells["flow_detail"] == (
            "[Reason] Labor\n[Details] Second split\n[Project] Project detail"
        )
        assert first_detail.cells["attachment"] == "Yes/2"
        assert first_detail.cells["include_in_dynamic"] == "Yes"
        assert first_detail.cells["split_row_type"] == "Cost Code Split Row"

        set_language("zh")
        CloudAuthorityMixin._v2_retranslate_loaded_cloud_rows(window)
        assert first_detail.raw_cells == raw_before
        assert first_detail.cells["flow_detail"] == (
            "【原因】Labor\n【明细】Second split\n【归属】Project detail"
        )
        assert first_detail.cells["attachment"] == "有/2"
        assert first_detail.cells["include_in_dynamic"] == "是"
        assert first_detail.cells["split_row_type"] == "拆分科目行"
    finally:
        set_language("zh")
    assert first_detail.raw_cells["recognized_cost_code"] == "01-00-0010 Framing Labor"
    assert first_detail.raw_cells["payee"] == "Worker Payee"
    assert first_detail.raw_cells["download_info"] == "0 / —"
    assert first_detail.raw_cells["sw_cost_code"] == "01-00-0020"
    assert COST_CODE_SOURCE_SHARED_COLUMNS.issubset(first_detail.shared_columns)
    assert labor_header.shared_columns == COST_CODE_SHARED_COLUMNS
    assert labor_details[1].shared_columns == COST_CODE_SHARED_COLUMNS
    assert all(
        row.raw_cells["subject_dynamic_cost"] == labor_header.raw_cells["subject_dynamic_cost"]
        for row in labor_details
    )
    assert all(
        row.raw_cells["subject_incurred_dynamic_cost"]
        == labor_header.raw_cells["subject_incurred_dynamic_cost"]
        for row in labor_details
    )
    assert "cc_desc" not in labor_header.shared_columns
    cost_scope_calls = _cost_scope_flow_calls(runner)
    assert len(cost_scope_calls) == 1
    cost_scope_sql = cost_scope_calls[0][0]
    assert "canonical_flow_cost_facts.v1" in cost_scope_sql
    assert "fact.raw_json::jsonb->'canonical_fields'->>'attachment_count'" in cost_scope_sql
    compact_cost_scope_sql = "".join(cost_scope_sql.split())
    expected_attachment_count_sql = (
        "nullif(substring(fact.attachment_countfrom'[0-9]+')::integer,0)"
    )
    assert expected_attachment_count_sql in compact_cost_scope_sql
    assert display.footer_raw_cells["bg_amount"] == 50.0
    assert display.footer_raw_cells["subject_incurred_dynamic_cost"] == 55.0
    assert display.footer_raw_cells["flow_amount"] == 55.0
    assert display.footer_raw_cells["split_amount"] == 55.0


def test_language_repaint_relocalizes_published_budget_warning() -> None:
    from costflow.services.i18n import current_language, set_language

    financial = build_financial_contract([], scope_key="project")
    financial["warnings"] = [
        {
            "code": "budget.declared_total_mismatch",
            "project_id": "project-1",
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
        snapshot_revision="cost-summary-warning-r1",
        financial_contract=financial,
    )
    scope = SimpleNamespace(
        account_id="account",
        org_id="org",
        project_id="project-1",
        project_ids=(),
    )
    hint = SimpleNamespace(text="", style="")
    hint.setText = lambda value: setattr(hint, "text", value)
    hint.setStyleSheet = lambda value: setattr(hint, "style", value)
    banner_calls: list[tuple[str, str, str]] = []
    window = SimpleNamespace(
        _v2_cloud_snapshot=SimpleNamespace(
            presentation={},
            scope=scope,
            state="ready",
            missing_requirements=(),
        ),
        _v2_view_mode=ViewMode.COST_SUMMARY,
        _v2_hidden_keys=set(),
        _v2_dyn_grid=None,
        _v2_base_grid_rows=[],
        _v2_cloud_flow_base_rows=[],
        _v2_cloud_financial_display=display,
        lbl_table_hint=hint,
    )
    window._v2_publish_cloud_financial_surfaces = lambda _display: None
    window._v2_update_transient_read_only_state = lambda: ""
    window._v2_data_state_warning_is_dismissed = lambda _identity: False
    window._v2_set_data_state_banner = (
        lambda message, *, tone="error", dismissal_identity="": banner_calls.append(
            (message, tone, dismissal_identity)
        )
    )

    previous = current_language()
    try:
        set_language("en")
        CloudAuthorityMixin._v2_retranslate_loaded_cloud_rows(window)
        assert "source total 1,000.00" in hint.text
        assert banner_calls[-1][1] == "warning"
        assert banner_calls[-1][2]
        assert "source total 1,000.00" in banner_calls[-1][0]

        set_language("zh")
        CloudAuthorityMixin._v2_retranslate_loaded_cloud_rows(window)
        assert "源表总计 1,000.00" in hint.text
        assert "源表总计 1,000.00" in banner_calls[-1][0]
    finally:
        set_language(previous)


def test_subject_off_process_detail_uses_own_mutation_and_disappears_after_source_deletion():
    runner = _AnalysisRunner()
    runner.off_process_costs = [{
        "id": "ledger-cost", "project_id": "project-1", "project_name": "Project One",
        "cost_code": "01-00-0010", "amount": "25.00", "revision": 1,
        "cost_item": "Permit", "cost_desc": "Imported payment",
        "payee": "ABC", "pay_date": "2026-08-31", "include_in_dynamic": "yes",
    }]
    runner.ledger_comparisons = [{
        "row_kind": "off_process", "row_id": "ledger-cost", "status": "no_flow_number",
        "ledger_amount": "25", "flow_amount": None, "project_names": [],
        "line_refs": [{"line_id": "payment-9", "sheet": "Payments", "row_number": 9}],
    }]
    def load():
        native = read_analysis_projection(
            runner, org_id="local", view_key="cost_code", project_ids=("project-1",),
            limit=250, cursor="",
        )
        return normalize_runtime_snapshot(
            "cost_code", attach_financial_contract(
                merge_runtime_pages("cost_code", [native]),
                build_financial_contract([runner.project_financial_rows["project-1"]], scope_key="project-1"),
                scope_key="project-1", project_ids=("project-1",),
            ),
        )
    payload = load()
    row = next(row for row in payload["rows"] if row["values"].get("off_process_id") == "ledger-cost")
    assert row["values"]["flow_count"] == 0
    assert row["values"]["ledger_comparison"]["line_refs"][0]["row_number"] == 9
    assert row["field_mutations"]["recognized_cost_code"]["entity_type"] == "off_process_cost"
    assert row["field_mutations"]["recognized_cost_code"]["entity_id"] == "ledger-cost"
    assert row["field_mutations"]["recognized_cost_code"]["field_key"] == "recognized_cost_code"
    assert row["field_mutations"]["recognized_cost_code"]["payload"]["field_key"] == "cost_code"
    contract_mutation = row["field_mutations"]["attributed_contract"]
    assert contract_mutation["entity_type"] == "off_process_cost"
    assert contract_mutation["entity_id"] == "ledger-cost"
    assert contract_mutation["expected_revision"] == 1
    assert contract_mutation["payload"] == {
        "row_id": "ledger-cost", "project_id": "project-1", "field_key": "contract_ids",
    }
    assert "flow_ledger_comparison" not in row["field_mutations"]
    runner.off_process_costs = []
    assert not any(row["values"].get("off_process_id") for row in load()["rows"])


def test_cost_code_runtime_keeps_ambiguous_unsplit_source_in_one_unclassified_scope() -> None:
    runner = _AnalysisRunner()
    flow = runner.flow_rows[0]
    flow["recognized_cost_code"] = ""
    flow["cost_code"] = "01-00-0010 | 01-00-0020"
    flow["flow_cost_code"] = flow["cost_code"]

    native = read_analysis_projection(
        runner,
        org_id="local",
        view_key="cost_code",
        project_ids=("project-1",),
        limit=250,
        cursor="",
    )
    source_rows = [row for row in native["rows"] if row["values"]["row_id"] == "leaf-labor-1"]
    assert {row["values"]["parent_row_key"] for row in source_rows} == {
        f"scope:{UNCATEGORIZED_COST_CODE_BUCKET_ID}",
    }
    assert len({row["row_key"] for row in source_rows}) == 1

    financial = build_financial_contract(
        [runner.project_financial_rows["project-1"]],
        scope_key="project-1",
    )
    runtime_payload = normalize_runtime_snapshot(
        "cost_code",
        attach_financial_contract(
            merge_runtime_pages("cost_code", [native]),
            financial,
            scope_key="project-1",
            project_ids=("project-1",),
        ),
    )
    runtime_source_rows = [
        row for row in runtime_payload["rows"] if row["values"]["row_id"] == "leaf-labor-1"
    ]
    assert len(runtime_source_rows) == 1
    for row in runtime_source_rows:
        assert {
            "recognized_project_name",
            "recognized_cost_code",
            "recognized_vendor_name",
            "split_amount",
        } <= set(row["field_mutations"])
        assert row["field_mutations"]["recognized_project_name"]["entity_type"] == (
            "split_row"
        )
        assert row["field_mutations"]["recognized_project_name"]["entity_id"] == (
            "leaf-labor-1"
        )
        assert {"project_name", "sw_cost_code", "payer", "payee", "split_basis"}.isdisjoint(
            row["field_mutations"]
        )
    details = _semantic_details(
        view_key="cost_code",
        rows=runtime_payload["rows"],
        financial=financial,
        widget={},
        scope_key="project-1",
    )
    assert sum(row["record_identity"] == "leaf-labor-1:split_amount" for row in details) == 1

    scope = SimpleNamespace(
        account_id="acct",
        org_id="local",
        project_id="project-1",
        view_key="cost_code",
    )
    envelope = SimpleNamespace(
        manifest=SimpleNamespace(
            scope=scope,
            revision="cost-code:r1",
            content_hash=canonical_snapshot_content_hash(runtime_payload),
            event_sequence=7,
        ),
        payload=runtime_payload,
    )
    snapshot = validate_view_snapshot(envelope, expected_scope=scope)
    window = SimpleNamespace(_v2_hidden_keys=set())
    rows, _flat_layout, _metadata = CloudAuthorityMixin._v2_cloud_grid_rows_with_metadata(
        window,
        snapshot,
        ViewMode.COST_CODE,
    )
    display = build_cloud_financial_display(
        rows=rows,
        columns=visible_columns(ViewMode.COST_CODE, set()),
        view_key="cost_code",
        scope_key="project-1",
        snapshot_revision=snapshot.revision,
        financial_contract=financial,
    )
    assert display.footer_raw_cells["split_amount"] == 55.0


def test_cost_code_runtime_rejoins_description_alias_details_to_canonical_parent() -> None:
    runner = _AnalysisRunner()
    replacements = {
        "01": "01",
        "01-00": "01-21",
        "01-00-0010": "01-21-0000",
        "01-00-0020": "01-21-0016",
    }
    for row in runner.cost_code_rows:
        row["code"] = replacements[row["code"]]
    for project in runner.project_financial_rows.values():
        for fact in project["values"]["financial_by_cost_code"]:
            if fact["cost_code"] in replacements:
                fact["cost_code"] = replacements[fact["cost_code"]]
    runner.flow_rows[0]["recognized_cost_code"] = "01-21-0000 | Allowances"
    runner.flow_rows[0]["cost_code"] = "01-21-0000 | Allowances"
    runner.flow_rows[0]["flow_cost_code"] = "01-21-0000 | Allowances"
    runner.flow_rows[1]["recognized_cost_code"] = "01-21-0016"
    runner.flow_rows[1]["cost_code"] = "01-21-0016"
    runner.flow_rows[2]["recognized_cost_code"] = "01-21-0016"
    runner.flow_rows[2]["cost_code"] = "01-21-0016"

    native = read_analysis_projection(
        runner,
        org_id="local",
        view_key="cost_code",
        project_ids=("project-1",),
        limit=250,
        cursor="",
    )
    rows = native["rows"]
    parent_index = next(
        index for index, row in enumerate(rows) if row["row_key"] == "scope:01-21-0000"
    )
    detail = next(
        row for row in rows if row["values"].get("row_id") == "leaf-labor-1"
    )
    detail_index = rows.index(detail)
    assert detail_index == parent_index + 1
    assert detail["values"]["parent_row_key"] == "scope:01-21-0000"
    assert detail["values"]["scope_cost_code"] == "01-21-0000"
    assert detail["values"]["cc_code"].startswith("01-21-0000")
    assert not detail["values"]["cc_code"].startswith("001-")


@pytest.mark.parametrize("same_page", [True, False])
def test_runtime_page_merge_rejects_same_and_cross_page_duplicate_rows(
    same_page: bool,
) -> None:
    runner = _AnalysisRunner()
    native = read_analysis_projection(
        runner,
        org_id="local",
        view_key="cost_code",
        project_ids=("project-1",),
        limit=250,
        cursor="",
    )
    first_row = deepcopy(native["rows"][0])
    first_page = {**native, "rows": [first_row]}
    if same_page:
        first_page["rows"].append(deepcopy(first_row))
        pages = [first_page]
    else:
        pages = [first_page, {**native, "rows": [deepcopy(first_row)]}]

    with pytest.raises(ValueError, match="duplicate identity"):
        merge_runtime_pages("cost_code", pages)


@pytest.mark.parametrize(
    "case",
    [
        "duplicate_row",
        "source_identity_conflict",
        "orphan_parent",
        "reverse_parent",
        "invalid_level",
        "merge_mismatch",
    ],
)
def test_validated_cost_code_snapshot_rejects_identity_and_hierarchy_drift(
    case: str,
) -> None:
    runner = _AnalysisRunner()
    native = read_analysis_projection(
        runner,
        org_id="local",
        view_key="cost_code",
        project_ids=("project-1",),
        limit=250,
        cursor="",
    )
    financial = build_financial_contract(
        [runner.project_financial_rows["project-1"]],
        scope_key="project-1",
    )
    payload = normalize_runtime_snapshot(
        "cost_code",
        attach_financial_contract(
            merge_runtime_pages("cost_code", [native]),
            financial,
            scope_key="project-1",
            project_ids=("project-1",),
        ),
    )
    rows = payload["rows"]
    labor_header_index = next(
        index for index, row in enumerate(rows) if row["row_key"] == "scope:01-00-0010"
    )
    labor_detail_indexes = [
        index for index, row in enumerate(rows) if row["parent_row_key"] == "scope:01-00-0010"
    ]
    assert len(labor_detail_indexes) == 2
    detail_index = labor_detail_indexes[0]

    if case == "duplicate_row":
        rows.append(deepcopy(rows[detail_index]))
    elif case == "source_identity_conflict":
        target = rows[labor_detail_indexes[1]]
        target["record_id"] = 999
        target["values"]["record_id"] = 999
    elif case == "orphan_parent":
        target = rows[detail_index]
        target["parent_row_key"] = "scope:missing"
        target["values"]["parent_row_key"] = "scope:missing"
    elif case == "reverse_parent":
        detail = rows.pop(detail_index)
        header_index = next(
            index for index, row in enumerate(rows) if row["row_key"] == "scope:01-00-0010"
        )
        rows.insert(header_index, detail)
    elif case == "invalid_level":
        target = rows[labor_header_index]
        target["level"] = 1
        target["values"]["level"] = 1
    else:
        target = rows[detail_index]
        target["merge_group"] = "cc-wrong"
        target["values"]["merge_group"] = "cc-wrong"

    scope = SimpleNamespace(
        account_id="acct",
        org_id="local",
        project_id="project-1",
        view_key="cost_code",
    )
    envelope = SimpleNamespace(
        manifest=SimpleNamespace(
            scope=scope,
            revision="cost-code:r2",
            content_hash=canonical_snapshot_content_hash(payload),
            event_sequence=8,
        ),
        payload=payload,
    )

    with pytest.raises(SnapshotValidationError):
        validate_view_snapshot(envelope, expected_scope=scope)


@pytest.mark.parametrize("view", ["cost_code", "fee_category"])
def test_analysis_binds_requested_directory_and_financial_members_independently(monkeypatch, view):
    expected = ("hidden", "visible")
    def metadata(fetch, *, project_ids, **kwargs):
        assert project_ids == expected
        return {"component_revisions": {"project_count": 2}, "generated_at": "2026-12-05T00:00:00Z"}

    financial_scopes = []
    def rows(fetch, *, project_ids, **kwargs):
        financial_scopes.append(project_ids)
        return []

    monkeypatch.setattr(analysis_projections, "_metadata", metadata)
    monkeypatch.setattr(analysis_projections, f"_{view}_rows", rows)
    options = dict(org_id="local", view_key=view, project_ids=expected, limit=10, cursor="")
    mixed = read_analysis_projection(None, **options, financial_project_ids=("visible",))
    both = read_analysis_projection(None, **options)
    assert mixed["project_ids"] == list(expected)
    assert mixed["component_revisions"]["project_count"] == 2
    assert financial_scopes == [("visible",), expected]
    assert mixed["projection_revision"] != both["projection_revision"]
    with pytest.raises(analysis_projections.ReadModelUnavailable):
        read_analysis_projection(None, **options, financial_project_ids=("other",))

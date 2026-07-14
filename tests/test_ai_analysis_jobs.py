from __future__ import annotations

import pytest

from business_api.ai_analysis_jobs import (
    ApplyAiCostAnalysisRequestError,
    affected_ai_project_scopes,
    build_ai_split_rows,
    validate_apply_ai_request_payload,
)
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.project_map import Project, ProjectIndex
from costflow.schema import record_id_for_key


def _source(*, amount: str = "1000") -> dict[str, object]:
    return {
        "source_key": "speed_lark",
        "record_key": "request_no:req-1",
        "source_batch_id": "batch-1",
        "source_row": 2,
        "amount": amount,
        "sw_project_addr": "924 Magnolia Dr",
        "desc_project_addr": "924 Magnolia Dr",
        "raw_json": {},
    }


def _projects() -> ProjectIndex:
    return ProjectIndex(
        [
            Project(
                project_id="p1",
                project_number="P-001",
                name="924 Magnolia Dr",
                is_parent=True,
            ),
            Project(
                project_id="p2",
                project_number="P-002",
                name="9 Oak Avenue",
                is_parent=True,
            ),
        ]
    )


def _cost_codes() -> CostCodeIndex:
    return CostCodeIndex(
        [
            CostCodeEntry(
                code="03-30-0010",
                description="Concrete",
                desc_zh="混凝土",
                scope_en="",
                scope_zh="",
                level=3,
                sort_index=1,
            ),
            CostCodeEntry(
                code="06-11-0010",
                description="Framing",
                desc_zh="木作",
                scope_en="",
                scope_zh="",
                level=3,
                sort_index=2,
            ),
        ]
    )


def test_apply_ai_request_payload_is_exact_and_revision_guarded() -> None:
    assert validate_apply_ai_request_payload(
        {"analysis_id": "analysis-1", "expected_analysis_revision": 7}
    ) == ("analysis-1", 7)

    for payload in (
        {"analysis_id": "analysis-1", "expected_analysis_revision": 7, "rows": []},
        {"analysis_id": "", "expected_analysis_revision": 7},
        {"analysis_id": "analysis-1", "expected_analysis_revision": 0},
        {"analysis_id": "analysis-1", "expected_analysis_revision": True},
    ):
        with pytest.raises(ApplyAiCostAnalysisRequestError):
            validate_apply_ai_request_payload(payload)


def test_ai_apply_emits_each_affected_project_scope_or_org_fallback() -> None:
    assert affected_ai_project_scopes({"p2", "p1"}, "p1") == ("p1", "p2")
    assert affected_ai_project_scopes(set(), "") == ("__org__",)


def test_build_ai_split_rows_uses_authoritative_hierarchy_and_anchors_amount() -> None:
    source = _source()
    record_id = record_id_for_key(str(source["record_key"]))

    rows = build_ai_split_rows(
        analysis_record_id=record_id,
        analysis_rows=[
            {"project": "924 Magnolia Dr", "code": "03-30-0010", "amount": 600},
            {"project": "9 Oak Avenue", "code": "06-11-0010", "amount": 390},
        ],
        source=source,
        project_index=_projects(),
        cost_code_index=_cost_codes(),
    )

    assert [row.level for row in rows] == [1, 3, 3]
    assert rows[0].row_id == f"{record_id}-L1"
    assert rows[1].parent_row_id == rows[0].row_id
    assert rows[2].split_amount == 400.0
    assert sum(row.split_amount for row in rows if row.level == 3) == 1000.0
    assert {row.recognized_project_id for row in rows if row.level == 3} == {"p1", "p2"}
    assert {row.recognized_cost_code for row in rows if row.level == 3} == {
        "03-30-0010",
        "06-11-0010",
    }
    assert all(row.recognized_cost_code_state == "user" for row in rows if row.level == 3)


def test_build_ai_split_rows_keeps_unknown_code_and_rejects_wrong_record() -> None:
    source = _source(amount="25")
    record_id = record_id_for_key(str(source["record_key"]))

    rows = build_ai_split_rows(
        analysis_record_id=record_id,
        analysis_rows=[{"project": "924 Magnolia Dr", "code": "XX", "amount": 25}],
        source=source,
        project_index=_projects(),
        cost_code_index=_cost_codes(),
    )

    assert len(rows) == 1
    assert rows[0].level == 0
    assert rows[0].cost_code == "XX"
    assert rows[0].recognized_cost_code == ""
    assert rows[0].recognized_cost_code_state == "unmatched"
    assert rows[0].warning_flags == ["unknown_cost_code"]

    with pytest.raises(RuntimeError, match="record_id does not match"):
        build_ai_split_rows(
            analysis_record_id=record_id + 1,
            analysis_rows=[{"code": "03-30-0010", "amount": 25}],
            source=source,
            project_index=_projects(),
            cost_code_index=_cost_codes(),
        )

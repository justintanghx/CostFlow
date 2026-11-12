import pytest

from tests.contract_business_oracle import assert_source_conservation, minor


@pytest.mark.parametrize("fault", [None, "missing", "zero", "wrong", "duplicate", "unexpected"])
def test_source_oracle_rejects_bad_projection(fault):
    sources = [{"source_key": "s", "record_key": "r", "amount": "12.34"}]
    leaves = [
        {"source_key": "s", "record_key": "r", "row_id": "a", "split_amount": "6.17"},
        {"source_key": "s", "record_key": "r", "row_id": "b", "split_amount": "6.17"},
    ]
    if fault == "missing":
        leaves = []
    if fault == "zero":
        for row in leaves:
            row["split_amount"] = "0"
    if fault == "wrong":
        leaves[0]["split_amount"] = "6.18"
    if fault == "duplicate":
        leaves[1]["row_id"] = "a"
    if fault == "unexpected":
        leaves[1]["record_key"] = "other"
    if fault:
        with pytest.raises(AssertionError):
            assert_source_conservation(sources, [], leaves)
    else:
        assert assert_source_conservation(sources, [], leaves)["independent_expected_minor"] == 1234


def test_protected_manual_difference_is_explicit_not_rewritten():
    source = [{"source_key": "s", "record_key": "r", "amount": "12"}]
    manual = [{"record_key": "r", "row_id": "m", "parent_row_id": None, "split_amount": "11"}]
    actual = [{"source_key": "s", "record_key": "r", "row_id": "m", "split_amount": "11"}]
    out = assert_source_conservation(source, manual, actual)
    assert out["source_minor_before_protected_exceptions"] == 1200
    assert out["protected_manual_amount_exceptions"][0]["protected_manual_minor"] == 1100


@pytest.mark.parametrize("value", ["", "NaN", "Infinity", "1.001", None])
def test_missing_or_invalid_amount_never_becomes_zero(value):
    with pytest.raises(ValueError):
        minor(value)


@pytest.mark.parametrize("fault", [None, "wrong_project", "wrong_share", "missing", "all_zero"])
def test_independent_multicontract_reference_detects_wrong_distribution(fault):
    from dataclasses import asdict

    from costflow.services.contract_source_allocation import (
        ContractDetail,
        ContractEligibility,
        FlowDetail,
        SourceContract,
        allocate_source_detail,
    )
    from tests.contract_business_oracle import assert_project_contract_allocations

    contracts = tuple(
        ContractEligibility(
            SourceContract(
                cid,
                "table",
                cid,
                "vendor",
                100,
                True,
                ("P",),
                ("01",),
                (ContractDetail(cid + "line", "P", "01", 100, "original"),),
                True,
            ),
            (),
        )
        for cid in ("A", "B")
    )
    detail = FlowDetail("original-item", "P", "vendor", 101, "01")
    actual = [asdict(row) for row in allocate_source_detail(detail, contracts)]
    if fault == "wrong_project":
        actual[0]["project_id"] = "elsewhere"
    if fault == "wrong_share":
        actual[0]["amount_minor"] -= 1
        actual[1]["amount_minor"] += 1
    if fault == "missing":
        actual.pop()
    if fault == "all_zero":
        for r in actual:
            r["amount_minor"] = 0
    if fault:
        with pytest.raises(AssertionError):
            assert_project_contract_allocations("1.01", [detail], contracts, actual)
    else:
        assert (
            assert_project_contract_allocations("1.01", [detail], contracts, actual)[
                "multi_contract_details"
            ]
            == 1
        )


@pytest.mark.parametrize(
    "fault", [None, "summary_zero", "detail_zero", "missing_code", "footer_zero"]
)
def test_native_view_oracle_rejects_missing_or_corrupt_financial_consumers(fault):
    from copy import deepcopy

    from tests.contract_business_oracle import assert_native_financial_views

    values = {"summary_budget_amount": 100, "summary_dynamic_cost": 120}
    fact = {
        "budget_amount": 100,
        "dynamic_amount": 120,
        "own_budget_amount": 100,
        "footer_incurred_amount": 90,
        "footer_pending_amount": 30,
        "footer_dynamic_amount": 120,
        "footer_budget_overrun": 20,
        "footer_budget_surplus": 0,
        "own_contract_amount": 80,
    }
    scope = {
        "entries": {"01": {"level": 1}},
        "facts": {"01": fact},
        "project_financial_rows": [{"project_id": "P", "values": values}],
    }
    views = {
        "cost_summary": {"rows": [{"row_key": "P", "values": deepcopy(values)}]},
        "cost_summary_detail": {
            "rows": [
                {
                    "values": {
                        "csd_code": "01",
                        "csd_budget": 100,
                        "csd_cost": 120,
                        "csd_difference": 20,
                    }
                }
            ]
        },
        "cost_code": {
            "rows": [
                {
                    "values": {
                        "row_kind": "header",
                        "scope_cost_code_key": "01",
                        "footer_own": {
                            "bg_amount": 100,
                            "subject_incurred_dynamic_cost": 90,
                            "subject_unincurred_dynamic_cost": 30,
                            "subject_dynamic_cost": 120,
                            "subject_budget_overrun": 20,
                            "subject_budget_surplus": 0,
                            "subject_contract_amount": 80,
                        },
                    }
                }
            ]
        },
    }
    if fault == "summary_zero":
        views["cost_summary"]["rows"][0]["values"]["summary_dynamic_cost"] = 0
    if fault == "detail_zero":
        views["cost_summary_detail"]["rows"][0]["values"]["csd_cost"] = 0
    if fault == "missing_code":
        views["cost_summary_detail"]["rows"] = []
    if fault == "footer_zero":
        views["cost_code"]["rows"][0]["values"]["footer_own"]["subject_dynamic_cost"] = 0
    if fault:
        with pytest.raises(AssertionError):
            assert_native_financial_views(scope, views)
    else:
        assert assert_native_financial_views(scope, views)["footer_codes"] == 1


@pytest.mark.parametrize("fault", [None, "invented_attribution", "missing_leaf", "missing_warning"])
def test_real_multi_readback_preserves_unmapped_tree_without_invented_final_attribution(
    monkeypatch, fault
):
    import asyncio
    from types import SimpleNamespace

    from costflow.services.contract_source_allocation import (
        ContractDetail,
        ContractEligibility,
        FlowDetail,
        SourceContract,
    )
    from tests.contract_business_oracle import allocation_reference
    from tests.contract_captured_business_work import supplemental_multicontract_readback

    contracts = tuple(
        ContractEligibility(
            SourceContract(
                cid,
                "table",
                cid,
                "vendor",
                100,
                True,
                ("P",),
                ("01",),
                (ContractDetail(cid + "line", "P", "01", 100, "original"),),
                True,
            ),
            (),
        )
        for cid in ("A", "B", "C")
    )
    details = [FlowDetail(str(i), "P", "vendor", 3, "01") for i in range(9)]
    ref = allocation_reference(details, contracts)
    case = {
        "source": {"amount": "0.27", "raw_json": {"_original_form": {}}},
        "independent_automatic_reference": [[list(k), v] for k, v in sorted(ref.items())],
        "selected_packets": [{"source_contract": {"contract_id": cid}} for cid in ("A", "B", "C")],
        "split_rows": [
            {
                "row_id": rid,
                "split_amount": "0.12",
                "recognized_project_id": "P",
                "recognized_cost_code": "01",
            }
            for rid in ("x", "y")
        ],
    }
    monkeypatch.setattr(
        "costflow.integrations.source_flow_evidence.source_form_flow_result",
        lambda *a, **kw: SimpleNamespace(ready=True, details=details),
    )
    projected = [
        {**r, "warning_flags": ["manual_source_item_mapping_required"]} for r in case["split_rows"]
    ]
    if fault == "missing_leaf":
        projected.pop()
    if fault == "missing_warning":
        projected[0]["warning_flags"] = []

    class Cursor:
        async def execute(self, query, params):
            self.query = query

        async def fetchall(self):
            if "business_flow_projection_leaf_rows" in self.query:
                return projected
            return (
                [{"row_id": "x", "allocations_json": [{"contract_id": "A", "amount_minor": 12}]}]
                if fault == "invented_attribution"
                else []
            )

    engine = SimpleNamespace(
        _source_project_resolver=None,
        cost_code_index=None,
        contract_index=SimpleNamespace(source_eligibilities=contracts),
    )
    if fault:
        with pytest.raises(AssertionError):
            asyncio.run(supplemental_multicontract_readback(Cursor(), case, engine, None))
    else:
        result = asyncio.run(supplemental_multicontract_readback(Cursor(), case, engine, None))
        assert (
            result["protected_difference_minor"] == -3
            and result["automatic_reference_contract_count"] == 3
        )


@pytest.mark.parametrize("fault", ["missing_nonempty_header", "extra_header"])
def test_footer_membership_not_just_values_of_surviving_headers(fault):
    from tests.contract_business_oracle import assert_native_financial_views

    # Preserve valid summary/detail totals, corrupt only the header set.
    scope = {
        "entries": {"01": {"level": 1}},
        "facts": {
            "01": {"budget_amount": 0, "dynamic_amount": 1},
            "01-01": {"footer_dynamic_amount": 1},
        },
        "project_financial_rows": [
            {"project_id": "P", "values": {"summary_budget_amount": 0, "summary_dynamic_cost": 1}}
        ],
    }
    footer = {
        "bg_amount": 0,
        "subject_incurred_dynamic_cost": 0,
        "subject_unincurred_dynamic_cost": 0,
        "subject_dynamic_cost": 0,
        "subject_budget_overrun": 0,
        "subject_budget_surplus": 0,
        "subject_contract_amount": 0,
    }
    headers = [
        {"values": {"row_kind": "header", "scope_cost_code_key": "01", "footer_own": footer}}
    ]
    if fault == "extra_header":
        headers.extend(
            [
                {
                    "values": {
                        "row_kind": "header",
                        "scope_cost_code_key": "01-01",
                        "footer_own": {**footer, "subject_dynamic_cost": 1},
                    }
                },
                {
                    "values": {
                        "row_kind": "header",
                        "scope_cost_code_key": "extra",
                        "footer_own": footer,
                    }
                },
            ]
        )
    views = {
        "cost_summary": {
            "rows": [{"row_key": "P", "values": dict(scope["project_financial_rows"][0]["values"])}]
        },
        "cost_summary_detail": {
            "rows": [
                {"values": {"csd_code": "01", "csd_budget": 0, "csd_cost": 1, "csd_difference": 1}}
            ]
        },
        "cost_code": {"rows": headers},
    }
    with pytest.raises(AssertionError, match="header membership"):
        assert_native_financial_views(scope, views)

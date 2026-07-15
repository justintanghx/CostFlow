from __future__ import annotations

import pytest

from business_api.financial_consistency import (
    FinancialConsistencyError,
    build_financial_contract,
    compare_financial_contracts,
)
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.runtime_snapshots import attach_financial_contract, normalize_runtime_snapshot


def _rollup(
    project_id: str,
    *,
    revision: int,
    budget: float,
    dynamic: float,
    incurred: float,
    pending: float,
    overrun: float,
    surplus: float,
    unpaid: float,
) -> dict[str, object]:
    return {
        "project_id": project_id,
        "output_revision": revision,
        "values": {
            "summary_project_id": project_id,
            "summary_budget_amount": budget,
            "summary_dynamic_cost": dynamic,
            "summary_incurred_cost": incurred,
            "summary_pending_cost": pending,
            "summary_budget_overrun": overrun,
            "summary_budget_surplus": surplus,
            "summary_remaining_payment": unpaid,
        },
    }


def test_financial_contract_counts_each_project_budget_once_and_is_order_stable() -> None:
    rows = [
        _rollup(
            "P-2",
            revision=9,
            budget=500,
            dynamic=450,
            incurred=300,
            pending=200,
            overrun=0,
            surplus=200,
            unpaid=150,
        ),
        _rollup(
            "P-1",
            revision=7,
            budget=1000,
            dynamic=900,
            incurred=600,
            pending=400,
            overrun=0,
            surplus=400,
            unpaid=300,
        ),
    ]

    first = build_financial_contract(rows, scope_key="__org__")
    second = build_financial_contract(reversed(rows), scope_key="__org__")

    assert first == second
    assert first["scope"] == {"scope_key": "__org__", "project_ids": ["P-1", "P-2"]}
    assert first["metrics"] == {
        "budget_amount": 1500.0,
        "dynamic_cost": 1350.0,
        "incurred_cost": 900.0,
        "pending_cost": 600.0,
        "budget_overrun": 0.0,
        "budget_surplus": 600.0,
        "remaining_unpaid": 450.0,
    }
    assert first["project_count"] == 2
    assert first["revision"].startswith("financial:")
    assert len(first["content_hash"]) == 64


def test_financial_contract_fails_closed_on_duplicate_project_rollups() -> None:
    duplicate = _rollup(
        "P-1",
        revision=8,
        budget=999,
        dynamic=900,
        incurred=600,
        pending=399,
        overrun=0,
        surplus=399,
        unpaid=300,
    )

    with pytest.raises(FinancialConsistencyError) as caught:
        build_financial_contract(
            [
                _rollup(
                    "P-1",
                    revision=7,
                    budget=1000,
                    dynamic=900,
                    incurred=600,
                    pending=400,
                    overrun=0,
                    surplus=400,
                    unpaid=300,
                ),
                duplicate,
            ],
            scope_key="P-1",
        )

    assert caught.value.evidence == {
        "view": "financial_authority",
        "metric": "project_identity",
        "scope": "P-1",
        "revision": "7/8",
        "detail_total": 2,
        "summary_total": 1,
        "record_keys": ["P-1"],
    }


def test_cross_view_contract_difference_is_structured_and_names_first_record_keys() -> None:
    authority = build_financial_contract(
        [
            _rollup(
                "P-1",
                revision=7,
                budget=1000,
                dynamic=900,
                incurred=600,
                pending=400,
                overrun=0,
                surplus=400,
                unpaid=300,
            )
        ],
        scope_key="P-1",
    )
    drifted = {**authority, "metrics": {**authority["metrics"], "dynamic_cost": 899.0}}

    differences = compare_financial_contracts({"cost_summary": authority, "supplier": drifted})

    assert differences == [
        {
            "view": "supplier",
            "metric": "dynamic_cost",
            "scope": "P-1",
            "revision": authority["revision"],
            "detail_total": 899.0,
            "summary_total": 900.0,
            "record_keys": ["P-1"],
        }
    ]


def test_cross_view_contract_difference_reports_revision_drift() -> None:
    authority = build_financial_contract([], scope_key="P-1")
    drifted = {**authority, "revision": "financial:stale"}

    differences = compare_financial_contracts({"cost_summary": authority, "payment": drifted})

    assert differences == [
        {
            "view": "payment",
            "metric": "revision",
            "scope": "P-1",
            "revision": "financial:stale",
            "detail_total": "financial:stale",
            "summary_total": authority["revision"],
            "record_keys": [],
        }
    ]


def test_postgres_provider_reads_one_persisted_rollup_contract_for_the_scope() -> None:
    calls: list[tuple[str, tuple[object, ...]]] = []

    def runner(sql: str, params: tuple[object, ...]):
        calls.append((sql, params))
        return [
            _rollup(
                "P-1",
                revision=17,
                budget=1000,
                dynamic=900,
                incurred=600,
                pending=400,
                overrun=0,
                surplus=400,
                unpaid=300,
            )
        ]

    contract = PostgresReadModelProvider(
        "postgresql://example",
        org_id="org-1",
        query_runner=runner,
    ).financial_summary(project_ids=("P-1",), scope_key="P-1")

    assert contract["metrics"]["budget_amount"] == 1000.0
    assert contract["project_revisions"] == {"P-1": 17}
    assert len(calls) == 1
    sql, params = calls[0]
    assert "business_project_rollup_rows" in sql
    assert "cloud_project_master" in sql
    assert "coalesce(project.is_deleted,0)=0" in sql.replace(" ", "")
    assert params == ("org-1", ["P-1"], ["P-1"])


@pytest.mark.parametrize(
    "view_key",
    (
        "cost_summary",
        "project_info",
        "cost_code",
        "flow",
        "supplier",
        "metrics",
        "fee_category",
        "cost_code_dict",
        "project_budget",
        "contract_ledger",
        "worker_roster",
        "payment",
        "cost_report",
        "off_process_cost",
    ),
)
def test_every_runtime_view_carries_the_same_financial_revision_and_hash(view_key: str) -> None:
    contract = build_financial_contract(
        [
            _rollup(
                "P-1",
                revision=17,
                budget=1000,
                dynamic=900,
                incurred=600,
                pending=400,
                overrun=0,
                surplus=400,
                unpaid=300,
            )
        ],
        scope_key="P-1",
    )
    native = attach_financial_contract(
        {"rows": [], "projection_revision": "view:9"},
        contract,
        scope_key="P-1",
        project_ids=("P-1",),
    )

    snapshot = normalize_runtime_snapshot(view_key, native)

    published = snapshot["presentation"]["metadata"]["financial_contract"]
    assert published["revision"] == contract["revision"]
    assert published["content_hash"] == contract["content_hash"]
    assert published["metrics"] == contract["metrics"]


def test_runtime_rejects_financial_contract_from_another_project_scope() -> None:
    contract = build_financial_contract(
        [
            _rollup(
                "P-2",
                revision=17,
                budget=1000,
                dynamic=900,
                incurred=600,
                pending=400,
                overrun=0,
                surplus=400,
                unpaid=300,
            )
        ],
        scope_key="P-2",
    )

    with pytest.raises(ValueError, match="financial contract scope mismatch"):
        attach_financial_contract(
            {"rows": []},
            contract,
            scope_key="P-1",
            project_ids=("P-1",),
        )


def test_runtime_rejects_tampered_financial_contract_content() -> None:
    contract = build_financial_contract([], scope_key="__org__")
    tampered = {**contract, "metrics": {**contract["metrics"], "dynamic_cost": 1.0}}

    with pytest.raises(FinancialConsistencyError, match="identity is invalid"):
        attach_financial_contract(
            {"rows": []},
            tampered,
            scope_key="__org__",
            project_ids=(),
        )

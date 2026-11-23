from __future__ import annotations

import pytest

from business_api.financial_consistency import build_financial_contract
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.read_models import ReadModelUnavailable
from business_api.scope_status_summary import (
    ScopeStatusSummaryError,
    build_scope_status_summary,
    validate_scope_status_summary,
)


def _financial_contract(*, scope_key: str = "P-1") -> dict:
    return build_financial_contract(
        [
            {
                "project_id": "P-1",
                "output_revision": 23,
                "values": {
                    "summary_budget_amount": 1000,
                    "summary_dynamic_cost": 750,
                },
            }
        ],
        scope_key=scope_key,
    )


def test_scope_status_contract_binds_distinct_flow_and_financial_identities() -> None:
    financial = _financial_contract()

    contract = build_scope_status_summary(
        scope_key="P-1",
        authorized_project_ids=("P-1",),
        flow_identity={
            "scope_key": "P-1",
            "authorized_project_ids": ["P-1"],
            "flow_projection_revision": "41",
            "flow_count": 7,
        },
        financial_contract=financial,
    )

    assert contract["schema_version"] == "scope_status_summary.v1"
    assert contract["scope"] == {
        "scope_key": "P-1",
        "authorized_project_ids": ["P-1"],
    }
    assert contract["flow_projection_revision"] == "41"
    assert contract["financial_contract_revision"] == financial["revision"]
    assert contract["financial_contract_content_hash"] == financial["content_hash"]
    assert contract["flow_count"] == 7
    assert validate_scope_status_summary(contract) == contract


def test_scope_status_contract_rejects_tampered_count() -> None:
    contract = build_scope_status_summary(
        scope_key="P-1",
        authorized_project_ids=("P-1",),
        flow_identity={
            "scope_key": "P-1",
            "authorized_project_ids": ["P-1"],
            "flow_projection_revision": "41",
            "flow_count": 7,
        },
        financial_contract=_financial_contract(),
    )
    contract["flow_count"] = 8

    with pytest.raises(ScopeStatusSummaryError, match="identity is invalid"):
        validate_scope_status_summary(contract)


def test_scope_status_contract_fails_closed_on_wrong_flow_scope() -> None:
    with pytest.raises(ScopeStatusSummaryError, match="flow scope identity mismatch"):
        build_scope_status_summary(
            scope_key="P-1",
            authorized_project_ids=("P-1",),
            flow_identity={
                "scope_key": "P-2",
                "authorized_project_ids": ["P-2"],
                "flow_projection_revision": "41",
                "flow_count": 7,
            },
            financial_contract=_financial_contract(),
        )


def test_postgres_scope_status_project_count_is_distinct_source_record_identity() -> None:
    calls: list[tuple[str, tuple[object, ...]]] = []

    def runner(sql: str, params: tuple[object, ...]):
        calls.append((" ".join(sql.casefold().split()), params))
        if "business_project_analysis_heads" in sql:
            return [{"project_id": "P-1", "revision": 41, "generated_at": "2026-09-07"}]
        return [{"output_revision": 41, "flow_count": 6}]

    identity = PostgresReadModelProvider(
        "postgresql://offline",
        org_id="org-1",
        query_runner=runner,
    ).scope_status_flow_identity(
        scope_key="P-1",
        authorized_project_ids=("P-1",),
    )

    assert identity == {
        "scope_key": "P-1",
        "authorized_project_ids": ["P-1"],
        "flow_projection_revision": "41",
        "flow_count": 6,
    }
    assert len(calls) == 2
    assert calls[1][1] == ("org-1", ["P-1"])
    sql, params = calls[0]
    assert "count(distinct (leaf.source_key, leaf.record_key))" in sql
    from business_api.project_grouping import project_group_sql

    assert project_group_sql() + "=any" in sql
    assert "include_in_dynamic" not in sql
    assert "flow_type" not in sql
    assert "status" not in sql
    assert params == ("org-1", ["P-1"])


def test_postgres_scope_status_org_count_includes_unrecognized_global_flows() -> None:
    calls: list[tuple[str, tuple[object, ...]]] = []

    def runner(sql: str, params: tuple[object, ...]):
        calls.append((" ".join(sql.casefold().split()), params))
        return [{"output_revision": 42, "flow_count": 9}]

    identity = PostgresReadModelProvider(
        "postgresql://offline",
        org_id="org-1",
        query_runner=runner,
    ).scope_status_flow_identity(
        scope_key="__org__",
        authorized_project_ids=("P-1", "P-2"),
    )

    assert identity["flow_count"] == 9
    assert identity["authorized_project_ids"] == ["P-1", "P-2"]
    sql, params = calls[0]
    assert "count(distinct (leaf.source_key, leaf.record_key))" in sql
    assert "recognized_project_id=any" not in sql
    assert params == ("org-1",)


def test_postgres_scope_status_rejects_a_newer_flow_output_than_the_snapshot() -> None:
    provider = PostgresReadModelProvider(
        "postgresql://offline",
        org_id="org-1",
        query_runner=lambda sql, _params: (
            [{"project_id": "P-1", "revision": 42, "generated_at": "2026-09-07"}]
            if "business_project_analysis_heads" in sql else [{"output_revision": 42, "flow_count": 9}]
        ),
    )

    with pytest.raises(ReadModelUnavailable, match="flow projection revision changed"):
        provider.scope_status_flow_identity(
            scope_key="P-1",
            authorized_project_ids=("P-1",),
            expected_output_revision="41",
        )


@pytest.mark.parametrize(
    "row",
    (
        {"output_revision": 0, "flow_count": 1},
        {"output_revision": 41, "flow_count": -1},
        {"output_revision": 41},
        {},
    ),
)
def test_postgres_scope_status_fails_closed_on_missing_identity(row: dict) -> None:
    provider = PostgresReadModelProvider(
        "postgresql://offline",
        query_runner=lambda _sql, _params: [row] if row else [],
    )

    with pytest.raises(Exception, match="scope status flow identity is unavailable"):
        provider.scope_status_flow_identity(
            scope_key="P-1",
            authorized_project_ids=("P-1",),
        )


def test_publication_flow_identities_require_an_explicit_transaction_reader() -> None:
    with pytest.raises(ValueError, match="transaction-owned"):
        PostgresReadModelProvider("postgresql://offline").publication_flow_identities(project_ids=("P-1",))
    calls = []
    provider = PostgresReadModelProvider("", query_runner=lambda sql, params: calls.append((sql, params)))
    assert provider.publication_flow_identities(project_ids=("", " ")) == {}
    with pytest.raises(ReadModelUnavailable, match="identity is unavailable"):
        provider.publication_flow_identities(project_ids=("__org__",))
    assert calls == []


@pytest.mark.parametrize("head_revision", [None, 0, -1, 7])
def test_publication_flow_identities_match_singleton_revision_fallback(head_revision) -> None:
    def runner(sql, params):
        if "counts as materialized" in sql:
            assert params == ("org-1", ["P-1"], ["P-1"], "org-1")
            return [{"project_id": "P-1", "output_revision": 11, "project_revision": head_revision, "flow_count": 3}]
        if "business_project_analysis_heads" in sql:
            return ([] if head_revision is None else
                    [{"project_id": "P-1", "revision": head_revision, "generated_at": "2026-09-08"}])
        return [{"output_revision": 11, "flow_count": 3}]

    provider = PostgresReadModelProvider("", org_id="org-1", query_runner=runner)
    singleton = provider.scope_status_flow_identity(scope_key="P-1", authorized_project_ids=("P-1",))
    assert provider.publication_flow_identities(project_ids=(" P-1 ", "P-1")) == {"P-1": singleton}


@pytest.mark.parametrize("rows", [
    [],
    [{"project_id": "P-2", "output_revision": 11, "flow_count": 3}],
    [{"project_id": "P-1", "output_revision": 0, "flow_count": 3}],
    [{"project_id": "P-1", "output_revision": 11, "flow_count": True}],
    [{"project_id": "P-1", "output_revision": 11, "flow_count": None}],
    [{"project_id": "P-1", "output_revision": 11, "flow_count": -1}],
    [{"project_id": "P-1", "output_revision": 11, "flow_count": 1.5}],
    [{"project_id": "P-1", "output_revision": 11, "flow_count": "bad"}],
])
def test_publication_flow_identities_reject_incomplete_or_invalid_rows(rows) -> None:
    provider = PostgresReadModelProvider("", query_runner=lambda _sql, _params: rows)
    with pytest.raises(ReadModelUnavailable, match="identity is unavailable"):
        provider.publication_flow_identities(project_ids=("P-1",))


def test_publication_flow_identities_validate_membership_independently_of_database_collation() -> None:
    first = {"project_id": "P-1", "output_revision": 11, "flow_count": 2}
    second = {"project_id": "P-2", "output_revision": 11, "flow_count": 3}
    provider = PostgresReadModelProvider("", query_runner=lambda _sql, _params: [second, first])
    assert list(provider.publication_flow_identities(project_ids=("P-2", "P-1"))) == ["P-1", "P-2"]
    provider = PostgresReadModelProvider("", query_runner=lambda _sql, _params: [first, first])
    with pytest.raises(ReadModelUnavailable, match="identity is unavailable"):
        provider.publication_flow_identities(project_ids=("P-1", "P-2"))

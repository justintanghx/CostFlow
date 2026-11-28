from __future__ import annotations

import pytest

from business_api.change_events import canonical_content_hash
from business_api.financial_consistency import (
    FinancialConsistencyError,
    build_financial_contract,
    compare_financial_contracts,
)
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.read_models import ReadModelUnavailable
from business_api.runtime_snapshots import (
    attach_financial_contract,
    merge_runtime_pages,
    normalize_runtime_snapshot,
)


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
    paid: float | None = None,
) -> dict[str, object]:
    paid_amount = dynamic - unpaid if paid is None else paid
    return {
        "project_id": project_id,
        "output_revision": revision,
        "values": {
            "summary_project_id": project_id,
            "summary_budget_amount": budget,
            "summary_dynamic_cost": dynamic,
            "summary_incurred_cost": incurred,
            "summary_pending_cost": pending,
            "summary_paid_amount": paid_amount,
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
        "paid_amount": 900.0,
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


def test_financial_contract_preserves_budget_total_mismatch_as_warning() -> None:
    row = _rollup(
        "P-1",
        revision=7,
        budget=1200,
        dynamic=900,
        incurred=600,
        pending=300,
        overrun=0,
        surplus=300,
        unpaid=300,
    )
    row["values"].update(
        {
            "budget_source_declared_total": 1000,
            "budget_cost_code_allocation_total": 1200,
        }
    )

    source_values = dict(row["values"])
    contract = build_financial_contract([row], scope_key="P-1")

    assert row["values"] == source_values
    assert contract["metrics"]["budget_amount"] == 1200.0
    assert contract["warnings"] == [
        {
            "code": "budget.declared_total_mismatch",
            "project_id": "P-1",
            "source_declared_total": 1000.0,
            "calculated_detail_total": 1200.0,
            "difference": 200.0,
            "parent_difference_count": 0,
        }
    ]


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


@pytest.mark.parametrize("scoped", [False, True])
def test_postgres_provider_reads_one_persisted_rollup_contract_for_the_scope(scoped) -> None:
    calls: list[tuple[str, tuple[object, ...]]] = []
    rollup = _rollup(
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
    snapshot_rows = [{"project_id": "P-1", "values": rollup["values"]}]

    def runner(sql: str, params: tuple[object, ...]):
        calls.append((sql, params))
        if "from cloud_project_master m" in sql:
            return [{"project_id": "P-1", "show_in_cost_summary": "yes", "cost_owner": ""}]
        return [
            {
                **rollup,
                "row_count": 1,
                "content_hash": canonical_content_hash(snapshot_rows),
                "generated_at": "2026-07-15T00:00:00Z",
            }
        ]

    contract = PostgresReadModelProvider(
        "postgresql://example",
        org_id="org-1",
        query_runner=runner,
    ).financial_summary(project_ids=("P-1",) if scoped else (), scope_key="P-1" if scoped else "__org__")

    assert contract["metrics"]["budget_amount"] == 1000.0
    assert contract["project_revisions"] == {"P-1": 17}
    assert len(calls) == 2
    assert "from cloud_project_master m" in calls[1][0]
    assert calls[1][1] == ("org-1", ["P-1"])
    sql, params = calls[0]
    assert "business_project_financial_snapshot_read" in sql
    assert "business_project_rollup_outputs" in sql
    assert "business_project_financial_heads" in sql
    assert params == (("org-1", ["P-1"], "org-1", ["P-1"]) if scoped else ("org-1", "org-1"))


def test_postgres_provider_fails_closed_when_requested_project_is_missing() -> None:
    """A missing persisted rollup is unavailable, never a fabricated zero project."""

    snapshot_rows = [
        {
            "project_id": "P-WITH-ROLLUP",
            "values": _rollup(
                "P-WITH-ROLLUP",
                revision=19,
                budget=1000,
                dynamic=900,
                incurred=600,
                pending=300,
                overrun=0,
                surplus=100,
                unpaid=300,
            )["values"],
        }
    ]

    def runner(_sql: str, _params: tuple[object, ...]):
        return [
            {
                "output_revision": 19,
                "row_count": 1,
                "content_hash": canonical_content_hash(snapshot_rows),
                "generated_at": "2026-07-16T00:00:00Z",
                **snapshot_rows[0],
            }
        ]

    with pytest.raises(
        ReadModelUnavailable,
        match="incomplete for requested projects: P-NO-ROLLUP",
    ):
        PostgresReadModelProvider(
            "postgresql://example",
            org_id="org-1",
            query_runner=runner,
        ).financial_summary(
            project_ids=("P-NO-ROLLUP",),
            scope_key="P-NO-ROLLUP",
        )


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


def test_runtime_org_scope_accepts_financial_project_subset_only_when_declared() -> None:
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
        scope_key="__org__",
    )

    attached = attach_financial_contract(
        {"rows": []},
        contract,
        scope_key="__org__",
        project_ids=("P-1", "P-2"),
        allow_financial_project_subset=True,
    )
    assert attached["financial_contract"] == contract

    with pytest.raises(ValueError, match="financial contract scope mismatch"):
        attach_financial_contract(
            {"rows": []},
            contract,
            scope_key="__org__",
            project_ids=("P-2",),
            allow_financial_project_subset=True,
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


def test_cost_summary_rejects_projection_and_financial_contract_revision_drift() -> None:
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

    with pytest.raises(ValueError, match="revision mismatch"):
        attach_financial_contract(
            {"rows": [], "projection_revision": "cost_summary:16"},
            contract,
            scope_key="P-1",
            project_ids=("P-1",),
        )


def test_financial_identity_ignores_unrelated_project_catalog_revision() -> None:
    row = _rollup("P-1", revision=17, budget=1000, dynamic=900, incurred=600,
                  pending=300, overrun=0, surplus=100, unpaid=300)
    before = build_financial_contract([row], scope_key="P-1")
    row["values"]["financial_output_revision"] = 17
    row["output_revision"] = 18
    after = build_financial_contract([row], scope_key="P-1")
    assert before == after
    payload = {"rows": [], "projection_revision": "cost_summary:18",
               "project_financial_revisions": {"P-1": 17}}
    assert attach_financial_contract(payload, after, scope_key="P-1", project_ids=("P-1",))["financial_contract"] == before
    payload["project_financial_revisions"]["P-1"] = 16
    with pytest.raises(ValueError, match="revision mismatch"):
        attach_financial_contract(payload, after, scope_key="P-1", project_ids=("P-1",))


def test_cost_code_projection_publishes_revision_bound_postgres_contract_links(monkeypatch, qapp) -> None:
    from business_api.project_analysis_outputs import (
        SCHEMA_VERSION,
        read_contract_links,
    )
    from costflow.services.contract_source_links import contract_source_record_url
    from tests.test_contract_source_links import evidence

    cid, raw = evidence()
    source_url = contract_source_record_url(raw, cid)
    calls = []
    expected = {
        "contract_id": cid, "contract_name": "A",
        "preview_url": "https://api.costflowx.com/contracts/1/preview",
        "download_url": "https://api.costflowx.com/contracts/1/download", "revision": 9,
        "source_record_url": source_url, "has_source_proposals": False,
    }

    def source_runner(sql, params):
        calls.append((sql, params))
        assert "from cloud_contract_ledger" in sql
        return [{**expected, "raw_json": raw}]

    # Publication reads the contract once and persists its revision-bound extra.
    published_links = read_contract_links(source_runner, org_id="org-1", project_ids=("project-1",))
    assert len(calls) == 1
    assert calls[0][1] == ("org-1", ["project-1"], ["project-1"])
    from costflow.services.project_facts import project_facts_content_hash
    from tests.test_project_fact_views import _fixture

    _, facts = _fixture()
    facts["org_id"] = "org-1"
    facts["contract_links"] = published_links
    digest = project_facts_content_hash(facts)
    calls.clear()

    def published_runner(sql, params):
        calls.append((sql, params))
        from business_api.project_grouping import project_directory_sql

        directory = project_directory_sql()
        assert directory in sql
        # The directory may expose original-name groups, but contract links
        # must still come from the one revision-bound fact snapshot.
        assert "cloud_contract_ledger" not in sql.replace(directory, "")
        assert "from business_project_analysis_heads" in sql
        return [{"project_id": "project-1", "schema_version": SCHEMA_VERSION, "payload": facts,
                 "pending": False, "terminal_blocked": terminal_blocked, "content_hash": digest}]

    terminal_blocked = False
    provider = PostgresReadModelProvider("postgresql://example", org_id="org-1")
    provider._fetchall = published_runner  # JSON-native published facts, like psycopg JSONB.
    payload = provider.analysis_projection(view_key="cost_code", project_ids=("project-1",))
    snapshot = normalize_runtime_snapshot("cost_code", payload)
    links = snapshot["presentation"]["metadata"]["contract_links"]
    assert len(calls) == 1, "links travel inside the same verified project fact generation"
    assert links["projection_revision"] == snapshot["projection_revision"]
    assert links["items"] == [expected]
    assert links["revision"] == published_links["revision"] and len(links["revision"]) == 24
    assert len(payload["canonical_hash"]) == 64

    # Use the real publication envelope at the actual desktop consumer boundary.
    from types import SimpleNamespace

    from tests.test_contract_link_opening import _Grid, _Window

    window = _Window()
    window._v2_cloud_authority_active = lambda: True
    window._v2_cloud_snapshot = SimpleNamespace(
        presentation=snapshot["presentation"], projection_revision=snapshot["projection_revision"])
    window._v2_resolve_source_proposals = lambda *a: pytest.fail("media resolver must not run")
    opened, errors = [], []
    monkeypatch.setattr("costflow.services.link_opening.dispatch_authoritative_links",
                        lambda urls: opened.extend(urls) or SimpleNamespace(ok=True))
    monkeypatch.setattr("PyQt6.QtWidgets.QMessageBox.information", lambda *a: errors.append(a))
    assert window._v2_open_contract_links(_Grid(), "cc-1", "subject_contract_names", "preview_url")
    assert opened == [expected["preview_url"]]
    assert window._v2_open_contract_links(_Grid(), "cc-1", "subject_contract_names", "source_record_url")
    assert opened[-1] == source_url
    # Republish a source-only contract, rather than manufacturing a list snapshot.
    expected["preview_url"] = ""
    facts["contract_links"] = read_contract_links(source_runner, org_id="org-1", project_ids=("project-1",))
    digest = project_facts_content_hash(facts)
    refreshed = normalize_runtime_snapshot("cost_code", provider.analysis_projection(
        view_key="cost_code", project_ids=("project-1",)))
    window._v2_cloud_snapshot = SimpleNamespace(
        presentation=refreshed["presentation"], projection_revision=refreshed["projection_revision"])
    for _ in range(2):
        assert window._v2_open_contract_links(_Grid(), "cc-1", "subject_contract_names", "preview_url")
    assert opened[-2:] == [source_url, source_url] and not errors
    window._v2_cloud_snapshot.projection_revision = "stale"
    before = list(opened)
    assert not window._v2_open_contract_links(_Grid(), "cc-1", "subject_contract_names", "preview_url")
    assert opened == before and errors
    window._v2_cloud_snapshot.projection_revision = refreshed["projection_revision"]
    envelope = window._v2_cloud_snapshot.presentation["metadata"]["contract_links"]
    for key, invalid in (("schema_version", "unknown"), ("revision", ""), ("items", {})):
        original = envelope[key]
        envelope[key] = invalid
        assert not window._v2_open_contract_links(_Grid(), "cc-1", "subject_contract_names", "preview_url")
        assert opened == before
        envelope[key] = original
    calls_before_failure = len(calls)

    terminal_blocked = True
    with pytest.raises(ReadModelUnavailable, match="failed or cancelled"):
        provider.analysis_projection(view_key="cost_code", project_ids=("project-1",))
    assert len(calls) == calls_before_failure + 1, "terminal failure must be checked even after a successful read"


def test_cost_code_pagination_rejects_contract_link_revision_drift() -> None:
    first = {
        "projection_revision": "combined:1",
        "rows": [],
        "contract_links": {"revision": "links:1", "items": []},
    }
    second = {
        **first,
        "contract_links": {"revision": "links:2", "items": []},
    }

    with pytest.raises(ValueError, match="contract links changed"):
        merge_runtime_pages("cost_code", [first, second])

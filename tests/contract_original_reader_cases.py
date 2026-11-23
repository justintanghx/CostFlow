"""Cases run inside the extracted original reader process."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import contract_publication_queries as query


def test_catalog_matches_original_active_catalog_call_and_rejects_changes():
    import inspect

    from business_api.postgres_read_models import PostgresReadModelProvider

    catalog = query._compile_calls(query.verify_original_sources())
    seen = []

    def runner(sql, params):
        frame = inspect.currentframe().f_back
        seen.append(query._match_original_pair(catalog, frame, sql, params))
        with pytest.raises(ValueError):
            query._match_original_pair(catalog, frame, sql + " ", params)
        with pytest.raises(ValueError):
            query._match_original_pair(catalog, frame, sql, ("other-org",))
        return []

    provider = PostgresReadModelProvider("", org_id="local", query_runner=runner)
    assert provider.active_project_ids() == ()
    assert seen == [("active_project_ids", 3579)]
    with pytest.raises(ValueError):
        query._match_original_pair(catalog, inspect.currentframe(), "select 1", ())


class _Observed(BaseException):
    pass


@pytest.mark.parametrize("method,args,kwargs,site", [
    ("project_input_coverage", (), {"project_ids": ("S0047",)}, ("project_input_coverage", 209)),
    ("_project_financial_snapshot_rows", ((),), {}, ("_project_financial_snapshot_rows", 1146)),
    ("_project_financial_snapshot_rows", (("S0047",),), {}, ("_project_financial_snapshot_rows", 1146)),
    ("_custom_columns", ("cost_summary",), {}, ("_custom_columns", 3923)),
    ("_custom_columns", ("cost_summary",), {"include_deleted": True}, ("_custom_columns", 3923)),
    ("_custom_cell_values", ("cost_summary",), {"row_keys": ("row",), "column_keys": ("column",)}, ("_custom_cell_values", 3945)),
    ("_hidden_columns", ("owner", "cost_summary"), {}, ("_hidden_columns", 3964)),
    ("_revision_map", (["key"],), {}, ("_revision_map", 4059)),
    ("scope_status_flow_identity", (), {"scope_key": "S0047", "authorized_project_ids": ("S0047",)}, ("scope_status_flow_identity", 1807)),
])
def test_original_summary_call_expansion(method, args, kwargs, site):
    import inspect

    from business_api.postgres_read_models import PostgresReadModelProvider

    catalog = query._compile_calls(query.verify_original_sources())

    def runner(sql, params):
        assert query._match_original_pair(catalog, inspect.currentframe().f_back, sql, params) == site
        query._render_read(sql, params)
        raise _Observed

    provider = PostgresReadModelProvider("", org_id="local", query_runner=runner)
    with pytest.raises(_Observed):
        getattr(provider, method)(*args, **kwargs)


def test_original_deferred_global_and_status_stages():
    import inspect

    from business_api.deferred_project_publication import read_project_input_status

    catalog = query._compile_calls(query.verify_original_sources())
    seen = []

    def runner(sql, params):
        site = query._match_original_pair(catalog, inspect.currentframe().f_back, sql, params)
        seen.append(site)
        query._render_read(sql, params)
        if site == ("global_financial_repair_required", 201):
            assert params == ("local", "local")
            return [{"required": False}]
        assert site == ("read_project_input_statuses", 88)
        assert params[0] is False and params[2:] == ("local", ["S0047"], "local", ["S0047"])
        raise _Observed

    with pytest.raises(_Observed):
        read_project_input_status(runner, org_id="local", project_id="S0047")
    assert len(seen) == 2


def test_original_published_target_is_exact_not_eager_branch():
    import inspect

    from business_api.project_runtime_outputs import _published_rows

    catalog = query._compile_calls(query.verify_original_sources())

    def runner(sql, params):
        query._match_original_pair(catalog, inspect.currentframe().f_back, sql, params)
        assert params[0:3] == ("local", ["S0047"], "project_facts")
        assert params[-1] == "a" * 64
        raise _Observed

    with pytest.raises(_Observed):
        _published_rows(runner, org_id="local", project_ids=("S0047",), full=False, encoded=True, input_target="a" * 64)
    with pytest.raises(ValueError, match="Unregistered"):
        _published_rows(runner, org_id="local", project_ids=("S0047",), full=False, encoded=True)


@pytest.mark.parametrize("mode", ["eager", "deferred_v1"])
def test_original_full_async_summary_with_fake_database_rows(monkeypatch, mode):
    """Real async builder/threadpool/provider, fake DB rows only; no PG proof."""
    import asyncio
    import inspect

    from business_api.models import UserContext
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.runtime_snapshot_builder import _runtime_complete_snapshot_payload
    from costflow.services.financial_contract import METRIC_FIELDS

    monkeypatch.setenv("BUSINESS_PROJECT_PUBLICATION_MODE", mode)
    catalog = query._compile_calls(query.verify_original_sources())
    seen = []

    def runner(sql, params):
        site = query._match_original_pair(catalog, inspect.currentframe().f_back, sql, params)
        seen.append((site, query.parameter_keys(params)))
        query._render_read(sql, params)
        name, line = site
        if name == "active_project_ids":
            return [{"project_id": "S0047"}, {"project_id": "other"}]
        if name == "_project_financial_snapshot_rows":
            projects = ["S0047", "other"] if params == ("local", "local") else ["S0047"]
            return [{"project_id": project, "output_revision": 10, "generated_at": "2026-11-16T00:00:00Z",
                     "row_count": 2, "content_hash": "a" * 64,
                     "values": {**{key: 0 for key in METRIC_FIELDS.values()},
                                "summary_project_id": project, "summary_project_name": project,
                                "summary_project_type": "", "summary_cost_owner": "",
                                "summary_latest_progress": "", "summary_area_type": "building_area",
                                "financial_output_revision": 10, "summary_area": 0,
                                "summary_budget_unit_metric": 0, "summary_dynamic_unit_metric": 0,
                                "summary_paid_dynamic_ratio": 0, "summary_pending_cost_note": ""}}
                    for project in projects]
        if name == "cost_summary":
            assert params == (["S0047", "other"], "local", "local")
            return [{"project_id": project, "revision": 1} for project in params[0]]
        if name == "project_input_coverage" and line == 219:
            return [{"enabled": True}]
        if name == "project_input_coverage" and line == 376:
            return [{"pending_count": 0}]
        if name == "scope_status_flow_identity":
            return [{"output_revision": 10, "flow_count": 0}]
        if name == "_flow_scope_generation":
            return [{"project_id": "S0047", "revision": 10, "generated_at": "2026-11-16T00:00:00Z"}]
        return []

    provider = PostgresReadModelProvider("", org_id="local", query_runner=runner, query_runner_trust_jsonb=True)
    payload = asyncio.run(_runtime_complete_snapshot_payload(
        provider, view_key="cost_summary", scope_key="S0047",
        user=UserContext(user_id="owner", org_id="local", role="admin"),
        project_ids=("S0047",), preferences={}))
    assert payload["state"] == "ready" and payload["complete"] is True, payload.get("missing_requirements")
    assert payload["projection_revision"] == "cost_summary:10"
    sites = {site for site, _ in seen}
    assert ("project_input_coverage", 237) in sites
    assert ("scope_status_flow_identity", 1807) in sites
    assert (("_flow_scope_generation", 1942) in sites) == (mode == "eager")
    assert ("empty_flow_coverage.py", "candidate") not in sites


def test_fixed_operation_rechecks_full_receipt_in_new_snapshot(monkeypatch):
    import asyncio
    from contextlib import contextmanager
    from types import SimpleNamespace

    import contract_transition_readback as readback
    from contract_production_sessions import ExistingPsqlSession

    identity = {"org_id": "local", "user_id": "owner"}
    receipt = {"receipt": {"audit_id": "original"}, "source_hash": "a" * 64}
    session = ExistingPsqlSession.__new__(ExistingPsqlSession)
    session.read_only = True
    session._publication_mode = "eager"
    session._publication_identity = identity
    session.info = SimpleNamespace(transaction_status=0)
    events = []
    session.register_contract_publication = lambda *a: events.append("registered_original_receipt")

    @contextmanager
    def transaction(*, read_only):
        assert read_only and session.info.transaction_status == 0
        session.info.transaction_status = 2
        events.append("new_ro_snapshot")
        try:
            yield
        finally:
            session.info.transaction_status = 0
            events.append("rollback")

    session.transaction = transaction
    session.execute = lambda sql: SimpleNamespace(fetchall=lambda: [{"readonly": "on", "isolation": "repeatable read"}])
    monkeypatch.setattr(readback, "read_receipt", lambda *a, **kw: {**receipt, "source_hash": "b" * 64})
    with pytest.raises(ValueError, match="receipt changed"):
        asyncio.run(session.read_contract_export_inputs(identity, receipt, {}))
    assert events == ["registered_original_receipt", "new_ro_snapshot", "rollback"]

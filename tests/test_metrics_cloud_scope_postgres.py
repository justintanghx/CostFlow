"""Shipping API and shadow PostgreSQL through the actual metrics filter button."""
import asyncio
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from business_api.app import create_app
from business_api.models import UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import rebuild_project_analysis
from costflow.services.cloud_runtime import (
    CloudRuntimeError,
    CloudScope,
    HttpCloudRuntime,
    HttpxCloudRuntimeAdapter,
    SessionReady,
    VerifiedSnapshotStore,
)
from costflow.views.grid_columns import ViewMode
from tests.test_business_api_contracts import FakeSessionChecker, _settings
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn
from tests.test_cloud_view_authority import _wait_until
from tests.test_metrics_cloud_scope import click_filter
from tests.test_project_analysis_outputs_postgres import _seed
from tests.test_projection_replay_postgres import _business_hashes

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
def test_metrics_real_api_three_tables_scoped_read_only(loaded_window, qapp, postgres_dsn, tmp_path, monkeypatch, record_property):
    user = UserContext(user_id="metrics-reader", role="editor", project_ids=["project-1", "B", "C"])
    class Auth:
        async def user_from_bearer(self, _token):
            return user
    repository = PostgresBusinessRepository(postgres_dsn)
    checker = FakeSessionChecker()
    app = create_app(_settings(), auth_backend=Auth(), repository=repository,
        session_checker=checker, read_model_provider=PostgresReadModelProvider(postgres_dsn))

    async def seed():
        await _seed(repository, seed_profile=False)
        async with repository._pool.connection() as conn:
            await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) values "
                               "('local','B','Beta'),('local','C','Gamma'),('foreign','D','Denied')")
            for pid, kind, owner in (("project-1", "SFH", "Ann"), ("B", "ADU", "Ben"),
                                     ("C", "SFH", "Ben")):
                await conn.execute("insert into cloud_project_profile(org_id,project_id,project_type,cost_owner,"
                    "main_living_area,main_garage_area) values('local',%s,%s,%s,10,10)", (pid,kind,owner))
            await conn.execute("insert into cloud_contract_ledger(id,org_id,project_id,contract_name,contract_amount,award_status) "
                               "values('shared','local','project-1','Shared contract',600,'中标')")
            for pid, amount in (("project-1",60),("B",120),("C",180),("D",240)):
                await conn.execute("insert into cloud_contract_ledger_lines(id,org_id,contract_id,project_id,scope_cost_code,split_amount) "
                                   "values(%s,'local','shared',%s,'01-01-0010',%s)", (pid,pid,amount))
            async with conn.cursor() as cur:
                await rebuild_project_analysis(cur, {"job_id": uuid.uuid4().hex, "project_ids": ["project-1","B","C"]})

    async def state():
        async with repository._pool.connection() as conn:
            rows = await (await conn.execute("select tablename from pg_tables "
                "where schemaname=current_schema() order by tablename")).fetchall()
        return await _business_hashes(repository, [row["tablename"] for row in rows])

    requests = []
    with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}) as http:
        http.portal.call(seed)
        before = http.portal.call(state)
        def ready():
            return SessionReady(user.user_id, "metrics-test", True)
        adapter = HttpxCloudRuntimeAdapter(base_url="http://testserver", token_provider=lambda: user.user_id,
            session_id_provider=lambda: "metrics-test", session_registrar=ready, session_ready_provider=ready,
            client=http, project_facts_schema="project_facts.v3")
        runtime = HttpCloudRuntime(adapter, cache=VerifiedSnapshotStore(tmp_path / "metrics.sqlite"))
        window = loaded_window
        # No SSE transport in TestClient; this test covers reads, separate existing
        # two-process HTTP/SSE regression covers the shared request lifecycle.
        monkeypatch.setattr(window, "_v2_ensure_cloud_change_listener", lambda *_: None)
        window._v2_configure_cloud_runtime(runtime, account_id=user.user_id, org_id="local", project_id="__org__",
            authorized_project_ids=tuple(user.project_ids), scope_factory=CloudScope)
        window._v2_view_mode = ViewMode.METRICS
        original_request = http.request
        def counted(method, url, **kwargs):
            requests.append((method, str(url), dict(kwargs.get("params") or {})))
            return original_request(method, url, **kwargs)
        monkeypatch.setattr(http, "request", counted)
        assert window._v2_request_authoritative_view()
        assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None), window.lbl_table_hint.text()
        assert window._v2_request_navigation_project_catalog()
        assert _wait_until(qapp, lambda: bool(window._nav_cloud_project_catalog_revision)), window.lbl_table_hint.text()
        assert set(window._nav_cloud_project_catalog) == {"project-1", "B", "C"}
        click_filter(window, monkeypatch, "project_type", ["SFH"])
        assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                           and tuple(window._v2_cloud_snapshot.scope.project_ids) == ("C", "project-1")), window.lbl_table_hint.text()
        def assert_actual_tables(ids):
            widget = window._v2_metrics_widget
            tables = widget._loaded
            expected_amounts = {"project-1": Decimal(60), "B": Decimal(120), "C": Decimal(180)}
            for kind in ("building", "benchmark"):
                table = tables[kind]
                assert set(table.project_meta) == set(ids)
                columns = {col.key for col in table.columns}
                assert all(key.split("::")[0] in ids for key in columns if "::" in key)
                for row in table.rows[:-1]:
                    if "project-1" in ids:
                        assert row.cells["project-1::dynamic"] == "180.00"
                        suffix = "dynamic_per_building" if kind == "building" else "dynamic_per_benchmark"
                        assert row.cells["project-1::" + suffix] == "9.00"
                        if kind == "building":
                            assert row.cells["project-1::dynamic_per_living"] == "18.00"
                        else:
                            assert row.cells["project-1::qty"] == "20.00"
                    for pid in set(ids) - {"project-1"}:
                        assert row.cells[pid + "::dynamic"] == f"{expected_amounts[pid]:.2f}"
                if "project-1" in ids:
                    assert table.rows[-1].cells["project-1::dynamic"] == "180.00"  # $120 paid plus $60 unlinked award, counted once
                for col in table.columns:
                    if col.no_footer_sum:
                        assert not table.rows[-1].cells.get(col.key)
            contract = tables["contract"]
            rows = [r for r in contract.rows if r.row_id != "__metric_total__"]
            assert {r.raw_cells["project_id"] for r in rows} == set(ids)
            for row in rows:
                amount = expected_amounts[row.raw_cells["project_id"]]
                assert Decimal(row.cells["mc_amount"]) == amount
                assert Decimal(row.cells["mc_building"]) == 20
                assert Decimal(row.cells["mc_living"]) == 10
                assert Decimal(row.cells["mc_per_building"]) == amount / 20
                assert Decimal(row.cells["mc_per_living"]) == amount / 10
            assert Decimal(contract.rows[-1].cells["mc_amount"].replace(",", "")) == sum(expected_amounts[pid] for pid in ids)
            assert not contract.rows[-1].cells.get("mc_building")
            assert not contract.rows[-1].cells.get("mc_per_building")
            # Inspect actual rendered models, not only the incoming payload.
            for kind, table in tables.items():
                model = widget._frozen_ctls[kind].model().sourceModel()
                assert model.rowCount() == len(table.rows)
                keys = [col.key for col in model._costflow_columns]
                for row_index, row in enumerate(table.rows):
                    for key, value in row.cells.items():
                        if key in keys and ("::" in key or key.startswith("mc_amount") or key.startswith("mc_per")):
                            assert model.item(row_index, keys.index(key)).text() == value
            assert window._v2_center_stack.currentWidget() is widget

        assert_actual_tables(("C", "project-1"))
        for dimension, chosen, ids in (("cost_owner", ["Ben"], ("B", "C")),
                                       ("project_id", ["B"], ("B",))):
            click_filter(window, monkeypatch, dimension, chosen)
            assert _wait_until(qapp, lambda ids=ids: window._v2_cloud_snapshot is not None
                and tuple(window._v2_cloud_snapshot.scope.project_ids) == ids), window.lbl_table_hint.text()
            assert_actual_tables(ids)
        prior = window._v2_cloud_snapshot
        click_filter(window, monkeypatch, "project_id", None)
        assert window._v2_cloud_snapshot is prior
        click_filter(window, monkeypatch, "clear", None)
        assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None
                           and not window._v2_cloud_snapshot.scope.project_ids)
        assert_actual_tables(("project-1", "B", "C"))
        for selected in ([], ["D"]):
            count = len(requests)
            click_filter(window, monkeypatch, "project_id", selected)
            assert window._v2_metrics_scope_pids == set()
            assert window._v2_cloud_snapshot is None
            assert all(value is None for value in window._v2_metrics_widget._loaded.values())
            assert len(requests) == count
        # A forged request cannot include a project outside this organization's directory.
        with pytest.raises(CloudRuntimeError):
            runtime.load_authoritative_snapshot(CloudScope(user.user_id, "local", "__org__", "metrics", ("D",)))
        assert http.portal.call(state) == before
        record_property("unchanged_business_table_count", len(before))
        record_property("read_requests", repr(requests))
        assert not any('/jobs' in url or '/mutations' in url or 'flow_snapshot' in url
                       or (params or {}).get("view_key") == "flow" for _, url, params in requests)
        click_filter(window, monkeypatch, "project_id", ["B"])
        assert _wait_until(qapp, lambda: window._v2_cloud_snapshot is not None)
        checker.revoked = True
        click_filter(window, monkeypatch, "project_id", ["C"])
        assert _wait_until(qapp, lambda: window.__dict__.get("_v2_cloud_session_loss_applied")), (
            window.lbl_table_hint.text(), checker.calls, requests[-3:])
        assert window._v2_cloud_snapshot is None
        assert all(value is None for value in window._v2_metrics_widget._loaded.values())
        assert http.portal.call(state) == before

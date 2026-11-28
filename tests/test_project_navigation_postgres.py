"""Actual summary grid double-click through API, PostgreSQL and installed target rows."""
import asyncio
import uuid

import pytest
from fastapi.testclient import TestClient

from business_api.app import create_app
from business_api.models import UserContext
from business_api.postgres_read_models import PostgresReadModelProvider
from business_api.postgres_repository import PostgresBusinessRepository
from business_api.project_analysis_outputs import rebuild_project_analysis
from costflow.services.cloud_runtime import (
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
from tests.test_project_analysis_outputs_postgres import _seed
from tests.test_projection_replay_postgres import _business_hashes

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("postgres_dsn", ["086"], indirect=True)
@pytest.mark.parametrize("cold", [True, False])
def test_summary_double_click_installs_project_data_and_cascade(loaded_window, qapp, postgres_dsn, tmp_path, monkeypatch, cold):
    user = UserContext(user_id="navigation-test", role="super_admin")
    class Auth:
        async def user_from_bearer(self, _token):
            return user
    repository = PostgresBusinessRepository(postgres_dsn)
    app = create_app(_settings(), auth_backend=Auth(), repository=repository,
        session_checker=FakeSessionChecker(), read_model_provider=PostgresReadModelProvider(postgres_dsn))
    async def seed():
        await _seed(repository, seed_profile=False)
        async with repository._pool.connection() as conn:
            await conn.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','B','Other Project')")
            await conn.execute("insert into cloud_project_profile(org_id,project_id,project_type,cost_owner) "
                               "values('local','project-1','SFH','Ann'),('local','B','ADU','Ben')")
            async with conn.cursor() as cur:
                await rebuild_project_analysis(cur, {"job_id":uuid.uuid4().hex,"project_ids":["project-1","B"]})
    async def db_state():
        async with repository._pool.connection() as conn:
            rows = await (await conn.execute("select tablename from pg_tables where schemaname=current_schema() order by tablename")).fetchall()
        return await _business_hashes(repository, [r["tablename"] for r in rows])
    with TestClient(app, backend_options={"loop_factory":asyncio.SelectorEventLoop}) as http:
        http.portal.call(seed)
        before = http.portal.call(db_state)
        def ready():
            return SessionReady(user.user_id,"navigation-test",True)
        runtime = HttpCloudRuntime(HttpxCloudRuntimeAdapter(base_url="http://testserver",
            token_provider=lambda:user.user_id,session_id_provider=lambda:"navigation-test",
            session_registrar=ready,session_ready_provider=ready,client=http,project_facts_schema="project_facts.v3"),
            cache=VerifiedSnapshotStore(tmp_path/'navigation.sqlite'))
        w = loaded_window
        monkeypatch.setattr(w,"_v2_ensure_cloud_change_listener",lambda *_:None)
        w._v2_configure_cloud_runtime(runtime,account_id=user.user_id,org_id="local",project_id="__org__",scope_factory=CloudScope)
        w._v2_view_mode = ViewMode.COST_SUMMARY
        w.resize(1280,720)
        w.show()
        assert w._v2_request_authoritative_view()
        assert _wait_until(qapp,lambda:w._v2_cloud_snapshot is not None), w.lbl_table_hint.text()
        if not cold:
            assert w._v2_request_navigation_project_catalog()
            assert _wait_until(qapp,lambda:bool(w._nav_cloud_project_catalog_revision))
        for pid, branch, amount in (("B","ADU","0.00"),("project-1","SFH","120.00")):
            if w._v2_view_mode != ViewMode.COST_SUMMARY:
                w._nav_on_primary("cost_summary")
                assert _wait_until(qapp,lambda:w._v2_cloud_snapshot is not None and w._v2_cloud_snapshot.scope.view_key=="cost_summary")
            w._v2_sidebar.set_collapsed(cold)
            grid = w._v2_dyn_grid
            model = grid.grid_model()
            row = next(i for i,r in enumerate(model.rows()) if r.raw_cells.get("summary_project_id")==pid or r.raw_cells.get("project_id")==pid)
            col = next(i for i,c in enumerate(model.columns()) if c.key=="summary_project_name")
            grid.doubleClicked.emit(model.index(row,col))
            assert _wait_until(qapp,lambda pid=pid:w._v2_cloud_snapshot is not None
                and w._v2_cloud_snapshot.scope.project_id==pid and w._v2_cloud_snapshot.scope.view_key=="cost_code"), w.lbl_table_hint.text()
            assert w._nav_active_cascade["secondary_key"]==pid
            assert w._nav_active_cascade["branch"]==("project_type",branch)
            assert w._v2_sidebar._active_key=="project_type"
            assert w._v2_second_sidebar._active==pid
            assert w._v2_view_mode==ViewMode.COST_CODE
            rows = grid.grid_model().rows()
            assert rows
            if pid=="project-1":
                assert any(r.cells.get("subject_dynamic_cost")==amount for r in rows)
            w._v2_sidebar.set_collapsed(False)
            assert w._v2_second_sidebar._active==pid
            assert w._nav_active_cascade["view_mode"]=="cost_code"
        assert http.portal.call(db_state)==before

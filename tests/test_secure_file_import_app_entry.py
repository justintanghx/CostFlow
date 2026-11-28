from __future__ import annotations

import asyncio
import json
import os
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook

from business_api.app import create_app
from business_api.auth import AuthError
from business_api.config import Settings
from business_api.file_imports import ParsedImportFile
from business_api.models import TokenResponse, UserContext
from business_api.sessions import NoopSessionChecker
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


class _Auth:
    async def sign_in(self, username: str, password: str) -> TokenResponse:
        del username, password
        return TokenResponse(access_token="token")

    async def user_from_bearer(self, token: str) -> UserContext:
        if token != "valid":
            raise AuthError("invalid")
        return UserContext(user_id="user-1", role="admin")

    async def change_password(self, token: str, new_password: str) -> None:
        del token, new_password


class _ReceiveSpy:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.calls = 0

    async def __call__(self) -> dict[str, Any]:
        self.calls += 1
        return {"type": "http.request", "body": self.body, "more_body": False}


def _app():
    return create_app(
        Settings(supabase_anon_key="test"),
        auth_backend=_Auth(),
        session_checker=NoopSessionChecker(),
    )


def _xlsx() -> bytes:
    workbook = Workbook()
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _headers(**overrides: str) -> dict[str, str]:
    headers = {
        "Authorization": "Bearer valid",
        "X-CostFlow-Actor-Session-Id": "session-1",
        "X-CostFlow-Org-Id": "local",
        "X-CostFlow-Import-Type": "project_master",
        "X-CostFlow-Filename": "project.xlsx",
        "X-CostFlow-Project-Ids": "",
        "X-CostFlow-Base-Revision": "0",
        "Idempotency-Key": "import-1",
        "X-CostFlow-Client-Version": "2.2.1",
        "X-CostFlow-Operation-Id": "op-import",
        "X-CostFlow-Diagnostics-Id": "diag-import",
    }
    headers.update(overrides)
    return headers


async def _request(app, *, headers: dict[str, str], body: bytes = b"raw-file"):
    receive = _ReceiveSpy(body)
    start: dict[str, Any] = {}
    response_body = bytearray()

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            start.update(message)
        elif message["type"] == "http.response.body":
            response_body.extend(message.get("body", b""))

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/imports/files",
            "raw_path": b"/imports/files",
            "query_string": b"",
            "root_path": "",
            "headers": [(key.lower().encode(), value.encode()) for key, value in headers.items()],
            "client": ("test", 1),
            "server": ("test", 80),
        },
        receive,
        send,
    )
    return start["status"], json.loads(response_body), receive.calls


def test_real_app_secure_import_authorizes_before_first_body_read(monkeypatch) -> None:
    app = _app()
    status, _payload, reads = asyncio.run(
        _request(app, headers=_headers(Authorization="Bearer invalid"))
    )
    assert status == 401
    assert reads == 0

    monkeypatch.setattr(
        "business_api.secure_file_imports.parse_import_path",
        lambda **_: ParsedImportFile(import_type="project_master", entity_type="projects", rows=[]),
    )
    status, payload, reads = asyncio.run(
        _request(app, headers=_headers(**{"X-CostFlow-Base-Revision": "1"}))
    )
    assert status == 409
    assert payload["code"] == "revision_conflict"
    assert reads == 0


def test_real_app_raw_business_import_is_idempotent_and_keeps_request_ids(monkeypatch) -> None:
    monkeypatch.setattr(
        "business_api.secure_file_imports.parse_import_path",
        lambda **_: ParsedImportFile(
            import_type="project_master", entity_type="project_master", rows=[{"id": "p1"}]
        ),
    )
    app = _app()
    first = asyncio.run(_request(app, headers=_headers(), body=_xlsx()))
    duplicate = asyncio.run(_request(app, headers=_headers(), body=_xlsx()))

    assert first[0] == duplicate[0] == 200
    assert first[1]["status"] == duplicate[1]["status"] == "awaiting_confirmation"
    assert first[2] == duplicate[2] == 1
    repository = app.state.repository
    assert not hasattr(repository, "file_import_audits")


def test_real_app_has_one_raw_import_route() -> None:
    app = _app()
    routes = [
        route
        for mounted_route in app.routes
        for route in getattr(
            getattr(mounted_route, "original_router", None), "routes", (mounted_route,)
        )
        if getattr(route, "path", "") == "/imports/files"
    ]
    assert [(route.path, route.methods) for route in routes] == [("/imports/files", {"POST"})]
    assert all(not route.dependant.body_params for route in routes)


@pytest.mark.parametrize("case", ["missing_bearer", "invalid_bearer", "missing_session", "revoked_session", "account_changed"])
def test_contract_json_entry_rejects_unproven_identity_before_upload(case):
    """Boundary doubles test rejection, not the existence of a live user session."""
    from business_api.sessions import SessionCheckError

    class Sessions:
        async def require_active(self, *, user, session_id):
            if case == "revoked_session" or session_id != "session-1":
                raise SessionCheckError("session_revoked", "Session is not active")

    app = create_app(Settings(supabase_anon_key="test"),
                     auth_backend=_Auth(), session_checker=Sessions())
    headers = _headers(**{"X-CostFlow-Import-Type": "contract_ledger",
                          "X-CostFlow-Filename": "captured-contracts.json"})
    if case == "missing_bearer":
        headers.pop("Authorization")
    elif case == "invalid_bearer":
        headers["Authorization"] = "Bearer invalid"
    elif case == "missing_session":
        headers.pop("X-CostFlow-Actor-Session-Id")
    elif case == "account_changed":
        headers["X-CostFlow-Expected-User-Id"] = "another-account"
    status, _payload, reads = asyncio.run(_request(app, headers=headers))
    assert status == 401
    assert reads == 0


def test_contract_json_confirmation_passes_current_server_identity(monkeypatch):
    """Mounted router and real parser; no real-login or PostgreSQL claim is made."""
    import httpx

    from business_api.sessions import SessionCheckError
    from business_api.source_contract_import import SOURCE_KIND
    from tests.test_source_contract_import import manifest

    class Auth(_Auth):
        user = UserContext(user_id="user-1", org_id="local", role="admin")

        async def user_from_bearer(self, token):
            await super().user_from_bearer(token)
            return self.user

    class Sessions:
        active = True

        async def require_active(self, *, user, session_id):
            if not self.active or session_id != "session-1":
                raise SessionCheckError("session_revoked", "Session is not active")

    auth, sessions, received = Auth(), Sessions(), []

    async def apply(repository, parsed, **kwargs):
        assert parsed.source_kind == SOURCE_KIND
        assert parsed.source_key == "sfh_contracts" and len(parsed.rows) == 1
        received.append(kwargs)
        return {"status": "succeeded", "rows_imported": 1}

    monkeypatch.setattr("business_api.app.apply_business_file_import", apply)
    app = create_app(Settings(supabase_anon_key="test"),
                     auth_backend=auth, session_checker=sessions)
    headers = _headers(**{"X-CostFlow-Import-Type": "contract_ledger",
                          "X-CostFlow-Filename": "captured-contracts.json",
                          "X-CostFlow-Expected-User-Id": "user-1"})

    async def scenario():
        status, preview, reads = await _request(
            app, headers=headers, body=json.dumps(manifest()).encode())
        assert status == 200 and reads == 1, preview
        assert preview["status"] == "awaiting_confirmation" and not received
        path = f"/imports/files/{preview['run_id']}/confirm"
        body = {"preview_token": preview["preview_token"], "base_revision": 0,
                "user": {"user_id": "forged", "role": "super_admin"}}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            sessions.active = False
            denied = await client.post(path, headers=headers, json=body)
            assert denied.status_code == 401 and not received
            sessions.active = True
            auth.user = auth.user.model_copy(update={"role": "super_admin"})
            confirmed = await client.post(path, headers=headers, json=body)
            assert confirmed.status_code == 200, confirmed.text
            assert confirmed.json()["status"] == "succeeded"
        assert len(received) == 1
        assert received[0]["user"] is auth.user
        assert received[0]["actor_session_id"] == "session-1"
        assert received[0]["idempotency_key"] == headers["Idempotency-Key"]

    asyncio.run(scenario())


def _master_workbook(import_type, *, changed=False):
    rows = {
        "vendor_master": [
            ["Vendor ID", "Vendor Number", "Vendor Name", "Scope of Work"],
            ["A", "V-A", "Recipient A renamed" if changed else "Recipient A", ""],
            ["B", "V-B", "Recipient B", ""],
        ],
        "project_master": [
            ["Project Number", "Project Name"],
            ["P-1-new" if changed else "P-1", "Published project"],
            ["P-2", "Synthetic peer"],
        ],
        "cost_code_dict": [
            ["Scope"], ["Cost Code", "Description"],
            ["01-01-0010", "Labor renamed" if changed else "Labor"],
            ["01-01-0020", "Synthetic second code"],
        ],
    }[import_type]
    book = Workbook()
    for row in rows:
        book.active.append(row)
    output = BytesIO()
    book.save(output)
    book.close()
    return output.getvalue()


def _master_import_app(dsn):
    """Real parsing, durable confirmation, production OCC and publication seams."""
    from psycopg import Connection, conninfo, sql

    from business_api.import_lifecycle import PostgresImportLifecycleStore
    from business_api.postgres_repository import PostgresBusinessRepository
    from business_api.project_analysis_outputs import rebuild_project_analysis
    from tests.test_business_api_postgres_roundtrip import _run_async
    from tests.test_project_analysis_outputs_postgres import _seal_source_inputs, _seed

    with Connection.connect(dsn) as connection:
        schema = connection.execute("select current_schema()").fetchone()[0]
    admin_dsn = conninfo.make_conninfo(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"], options=f"-c search_path={schema}")
    with Connection.connect(admin_dsn) as admin:
        # The retained general fixture omits these original master-import
        # columns; mirror their nullable production shape for this real entry.
        admin.execute("alter table cloud_project_master add column if not exists source text, "
                      "add column if not exists created_at timestamptz")
        for name in ("020_secure_file_import_runs.sql", "023_import_lifecycle.sql", "024_import_lifecycle_payload.sql"):
            admin.execute(Path("business_api/sql", name).read_text(encoding="utf-8").replace("public.", f'"{schema}".'))
        admin.execute(sql.SQL("grant select,insert,update on {}.file_import_runs to costflow_business").format(sql.Identifier(schema)))

    async def seed():
        repository = PostgresBusinessRepository(dsn)
        try:
            await _seed(repository, seed_profile=False)
            async with repository._pool.connection() as connection:
                async with connection.cursor() as cursor:
                    await cursor.execute("insert into cloud_project_master(org_id,project_id,project_name) values('local','peer','Synthetic peer')")
                    await cursor.execute("insert into cloud_project_profile(org_id,project_id,show_in_cost_summary) "
                                         "values('local','project-1','yes'),('local','peer','yes')")
                    await cursor.execute("update source_transactions set desc_project='Published project',desc_cost_code='01-01-0010'")
                    await _seal_source_inputs(cursor)
                    await rebuild_project_analysis(cursor, {"job_id": uuid.uuid4().hex, "project_ids": []})
        finally:
            await repository._pool.close()

    _run_async(seed())

    class Auth:
        async def user_from_bearer(self, token):
            assert token == "valid"
            return UserContext(user_id="master-import-user", role="super_admin")

    return create_app(Settings(business_db_dsn=dsn, active_session_enforcement_enabled=False),
                      auth_backend=Auth(), session_checker=NoopSessionChecker(),
                      import_lifecycle_store=PostgresImportLifecycleStore(dsn))


@pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
@pytest.mark.parametrize("import_type", ["vendor_master", "project_master", "cost_code_dict"])
def test_equal_master_file_import_preserves_revisions_and_published_clients(postgres_dsn, import_type):
    import gzip

    from fastapi.testclient import TestClient
    from psycopg import Connection, sql
    from psycopg.rows import dict_row

    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.runtime_snapshot_transfer import PAYLOAD_GZIP_KEY
    from costflow.services.project_facts import project_facts_content_hash

    table, identity, first_id, second_id = {
        "vendor_master": ("cloud_vendor_master", "vendor_id", "A", "B"),
        "project_master": ("cloud_project_master", "project_id", "project-1", "peer"),
        "cost_code_dict": ("cloud_cost_code_dict", "code", "01-01-0010", "01-01-0020"),
    }[import_type]
    app = _master_import_app(postgres_dsn)
    headers = _headers(**{"X-CostFlow-Import-Type": import_type})

    def stored():
        with Connection.connect(postgres_dsn, row_factory=dict_row) as connection:
            rows = connection.execute(sql.SQL("select {identity} as id,revision,to_jsonb(master)-'revision'-'updated_at' as business from {table} master order by {identity}").format(identity=sql.Identifier(identity), table=sql.Identifier(table))).fetchall()
            heads = connection.execute("select project_id,revision,manifest from business_project_analysis_heads order by project_id").fetchall()
            audits = connection.execute("select audit_id,payload,revision from business_mutations where entity_key=%s order by created_at,audit_id", (f"file_import:{import_type}",)).fetchall()
            sources = connection.execute("select to_jsonb(source) as row from source_transactions source order by source_key,record_key").fetchall()
            dependencies = connection.execute("select scope_key,revision from business_dependency_revisions where org_id='local' order by scope_key").fetchall()
            return {"masters": {row["id"]: row for row in rows}, "heads": heads, "audits": audits, "sources": sources, "dependencies": dependencies}

    def read_clients():
        providers = [PostgresReadModelProvider(postgres_dsn), PostgresReadModelProvider(postgres_dsn)]
        result = {}
        try:
            for project in ("project-1", "peer"):
                raw, digest, revision, _ = providers[0].project_runtime_snapshot(project_id=project, view_key="project_facts", metadata_only=False)
                packed, other_digest, other_revision, _ = providers[1].project_runtime_snapshot(project_id=project, view_key="project_facts", metadata_only=False, encoded=True)
                decoded = json.loads(gzip.decompress(packed[PAYLOAD_GZIP_KEY]))
                assert raw == decoded and revision == other_revision
                assert project_facts_content_hash(raw) == project_facts_content_hash(decoded) == digest == other_digest
                result[project] = (raw, digest, revision)
            return result
        finally:
            for provider in providers:
                provider.close()

    with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
        def preview(payload):
            revision = client.get("/source/revisions", headers=headers, params={"source_kind": "file_import", "source_key": import_type}).json()["revision"]
            before = stored()
            response = client.post("/imports/files", content=payload, headers={**headers, "Idempotency-Key": uuid.uuid4().hex, "X-CostFlow-Base-Revision": str(revision)})
            assert response.status_code == 200, response.text
            assert stored() == before
            return response.json(), revision

        def confirm(previewed, revision):
            response = client.post(f"/imports/files/{previewed['run_id']}/confirm", headers=headers,
                                   json={"preview_token": previewed["preview_token"], "base_revision": revision})
            assert response.status_code == 200, response.text
            return response.json()

        def importing(payload, *, changed_rows, imported_rows=2):
            previewed, revision = preview(payload)
            result = confirm(previewed, revision)
            after = stored()
            assert result["rows_imported"] == imported_rows
            assert result["rows_changed"] == changed_rows
            assert result["business_changed"] is bool(changed_rows)
            assert result["receipt_status"] == ("applied" if changed_rows else "audit_only")
            assert result["revision"] == revision + bool(changed_rows)
            assert bool(result["queued_jobs"]) is bool(changed_rows)
            audit = next(row for row in after["audits"] if row["audit_id"] == result["audit_id"])
            assert all(audit["payload"][key] == result[key] for key in ("rows_changed", "business_changed", "receipt_status"))
            if import_type == "project_master" and changed_rows == 1:
                assert all(job["project_ids"] == ["project-1"] for job in result["queued_jobs"])
            assert confirm(previewed, revision) == result
            assert stored() == after, "retrying a successful logical import is audit/job neutral"
            async def drain():
                total = 0
                for _ in range(10):
                    outcome = await app.state.repository.run_queued_compute_jobs(max_jobs=50)
                    assert outcome.failed == 0, outcome.model_dump()
                    total += outcome.completed
                    if not outcome.attempted:
                        return total
                raise AssertionError("master import did not reach its worker terminal")
            completed = client.portal.call(drain)
            assert bool(completed) is bool(changed_rows)
            with Connection.connect(postgres_dsn, row_factory=dict_row) as connection:
                lifecycle = connection.execute("select status,apply_attempt_count,result from file_import_runs where run_id=%s", (previewed["run_id"],)).fetchone()
            assert lifecycle == {"status": "succeeded", "apply_attempt_count": 1, "result": result}
            return result

        original, changed = _master_workbook(import_type), _master_workbook(import_type, changed=True)
        importing(original, changed_rows=2)
        first, first_clients = stored(), read_clients()
        importing(original, changed_rows=0)
        equal = stored()
        assert equal["masters"] == first["masters"] and equal["heads"] == first["heads"]
        assert equal["dependencies"] == first["dependencies"]
        assert len(equal["audits"]) == len(first["audits"]) + 1
        assert equal["sources"] == first["sources"] and read_clients() == first_clients

        stale_preview, stale_revision = preview(original)
        importing(changed, changed_rows=1)
        actual = stored()
        assert actual["masters"][second_id] == equal["masters"][second_id]
        assert actual["masters"][first_id]["revision"] == equal["masters"][first_id]["revision"] + 1
        assert actual["masters"][first_id]["business"] != equal["masters"][first_id]["business"]
        read_clients()
        stale = client.post(f"/imports/files/{stale_preview['run_id']}/confirm", headers=headers,
                            json={"preview_token": stale_preview["preview_token"], "base_revision": stale_revision})
        assert stale.status_code == 409, stale.text
        assert stored() == actual, "an intervening real write cannot be overwritten by a stale preview"

        with Connection.connect(postgres_dsn) as connection:
            connection.execute(sql.SQL("update {} set is_deleted=1,deleted_at=now(),revision=revision+1 where {}=%s").format(sql.Identifier(table), sql.Identifier(identity)), (first_id,))
        importing(changed, changed_rows=1)
        restored = stored()
        assert restored["masters"][first_id]["business"]["is_deleted"] == 0
        assert restored["masters"][first_id]["business"]["deleted_at"] is None
        assert restored["masters"][second_id] == actual["masters"][second_id]
        read_clients()

        # NULL -> file-owned source is an actual persisted normalization, while
        # the subsequent equal final row is a no-op. No coalesce erases it.
        with Connection.connect(postgres_dsn) as connection:
            connection.execute(sql.SQL("update {} set source=null,revision=revision+1 where {}=%s").format(sql.Identifier(table), sql.Identifier(identity)), (first_id,))
        importing(changed, changed_rows=1)
        normalized = stored()
        importing(changed, changed_rows=0)
        assert stored()["masters"] == normalized["masters"]
        assert stored()["heads"] == normalized["heads"]
        read_clients()
        if import_type == "project_master":
            with Connection.connect(postgres_dsn) as connection:
                connection.execute("update cloud_project_master set source='manual',project_number='MANUAL',revision=revision+1 where project_id='project-1'")
            manual = stored()
            importing(original, changed_rows=0, imported_rows=1)
            assert stored()["masters"] == manual["masters"]
            assert stored()["dependencies"] == manual["dependencies"]
        else:
            # Identical repeated applied rows keep their established ordered
            # importer semantics. Do not collapse conflicting duplicates.
            from business_api.file_imports import _apply_cost_code_dict, _apply_vendor_master

            before_duplicate = stored()
            raw = before_duplicate["masters"][second_id]["business"]["raw_json"]
            raw = json.loads(raw) if isinstance(raw, str) else dict(raw)
            if import_type == "cost_code_dict":
                assert raw["sort_index"] > 0  # Existing zero sort-index fallback is order-dependent.
            async def duplicate():
                changed_ids = []
                apply = _apply_vendor_master if import_type == "vendor_master" else _apply_cost_code_dict
                async with app.state.repository._pool.connection() as connection:
                    async with connection.cursor() as cursor:
                        assert await apply(cursor, [raw, dict(raw)], changed_rows=changed_ids) == 2
                assert changed_ids == []
            client.portal.call(duplicate)
            assert stored() == before_duplicate

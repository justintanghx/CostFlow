"""Business differences must be known before the import confirmation."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from costflow.services.source_delta import SourceDeltaWorker
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


@pytest.mark.parametrize("source", ["speed_lark", "payment_lark"])
def test_delta_worker_previews_business_counts_before_confirm(monkeypatch, source):
    from costflow.app.controllers.refresh import format_source_import_preview

    rows = [{"record_key": "new-parent", "amount": "25.00"}]
    monkeypatch.setattr("costflow.integrations.source_ingestion.transform_artifact_to_flow_rows", lambda *_: rows)
    calls = []

    class Client:
        def _send_json(self, request, *, path, body):
            calls.append((path, json.loads(body)))
            if path == "/source/inventory":
                return {"upload_record_keys": ["new-parent"], "inventory_hash": "a" * 64,
                        "removed_record_keys": [], "unchanged_count": 0, "preview_supported": True}
            assert path == "/source/delta?preview=true"
            return {"status": "awaiting_confirmation", "preview_hash": "b" * 64,
                    "source_key": source, "base_revision": 0,
                    "counts": {"added_rows": 1, "content_changed_rows": 0, "provenance_only_rows": 0,
                               "unchanged_rows": 0, "restored_rows": 0, "removed_rows": 0},
                    "source_conflicts": []}

    request = SimpleNamespace(file_path="source.xlsx", base_revision=0, idempotency_key="preview",
                              actor_session_id="session", import_mode="incremental")
    worker = SourceDeltaWorker(Client(), request, source_key=source)
    result = worker.preview()
    assert result["report"]["source_change_counts"]["added_rows"] == 1
    assert worker.commit_body["preview_hash"] == "b" * 64
    assert calls[-1][1]["preview_only"] is True
    assert "preview_only" not in worker.commit_body
    assert len(calls) == 2 and all(path != "/source/delta" for path, _ in calls)
    text = format_source_import_preview(source, result)
    assert "1" in text
    worker.cancel_preview()
    assert len(calls) == 2


@pytest.mark.parametrize("postgres_dsn", ["086_production_occ"], indirect=True)
@pytest.mark.parametrize("source", ["speed_lark", "payment_lark"])
def test_preview_is_read_only_and_commit_matches_counts(postgres_dsn, source):
    from fastapi.testclient import TestClient
    from psycopg import connect

    from business_api.app import create_app
    from business_api.config import Settings
    from business_api.models import UserContext
    from business_api.postgres_repository import PostgresBusinessRepository
    from costflow.services.source_delta import build_source_inventory, normalized_source_row

    class Auth:
        async def user_from_bearer(self, token):
            return UserContext(user_id="preview-owner", role="super_admin" if token == "admin" else "viewer")

    repo = PostgresBusinessRepository(postgres_dsn)
    app = create_app(Settings(), auth_backend=Auth(), repository=repo)
    headers = {"Authorization": "Bearer admin", "X-CostFlow-Client-Version": "2.4.5",
               "X-CostFlow-Actor-Session-Id": "preview-session", "Idempotency-Key": "preview-commit"}
    rows = [normalized_source_row({"record_key": "new-parent", "amount": "25.00", "payee": "Acme"})]
    inventory = build_source_inventory(rows, source_key=source, base_revision=0, import_mode="incremental")

    def state():
        with connect(postgres_dsn) as conn:
            conn.execute("set transaction read only")
            return {table: conn.execute(f"select count(*) from {table}").fetchone()[0]
                    for table in ("source_transactions", "business_mutations", "business_compute_jobs", "business_revisions")}

    with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}) as http:
        checked = http.post("/source/inventory", json=inventory, headers=headers).json()
        body = {"source_kind": "source_rows", "source_key": source, "base_revision": 0,
                "import_mode": "incremental", "client_import_id": "preview-commit",
                "rows": rows, "inventory": inventory, "inventory_hash": checked["inventory_hash"],
                "removed_record_keys": []}
        before = state()
        response = http.post("/source/delta?preview=true", json={**body, "preview_only": True}, headers=headers)
        assert response.status_code == 200, response.text
        preview = response.json()
        assert preview["status"] == "awaiting_confirmation"
        assert preview["counts"]["added_rows"] == 1
        assert state() == before, "preview/cancel must not import, queue jobs or advance versions"
        assert http.post("/source/delta?preview=true", json=body, headers=headers).status_code == 400
        assert http.post("/source/delta", json={**body, "preview_only": True}, headers=headers).status_code == 400
        assert http.post("/source/delta?preview=true", json={**body, "preview_only": True},
                         headers={**headers, "Authorization": "Bearer viewer"}).status_code == 403
        assert http.post("/source/delta?preview=true", json={**body, "rows": [], "preview_only": True}, headers=headers).status_code == 400
        assert http.post("/source/delta", json={**body, "preview_hash": "0" * 64}, headers=headers).status_code == 409
        assert state() == before
        body["preview_hash"] = preview["preview_hash"]
        committed = http.post("/source/delta", json=body, headers=headers)
        assert committed.status_code == 200, committed.text
        assert committed.json()["business_changed"] is True
        assert state()["source_transactions"] == before["source_transactions"] + 1
        assert http.post("/source/delta", json=body, headers=headers).json() == committed.json()
        assert http.post("/source/delta?preview=true", json={**body, "preview_only": True}, headers=headers).status_code == 409

        # The next export contains one changed parent, one new parent and one
        # ambiguous workflow. The conflict cannot inflate the new-row count.
        next_rows = [normalized_source_row({**rows[0], "amount": "30.00"}),
                     normalized_source_row({"record_key": "second-parent", "amount": "15.00"}),
                     normalized_source_row({"record_key": "conflicted", "request_no": "202503040006",
                                            "amount": "50.00", "raw_json": {
                                                "__lark_identity_conflict": {"reason": "source_version_ambiguous"}}})]
        revision = committed.json()["revision"]
        next_inventory = build_source_inventory(next_rows, source_key=source, base_revision=revision, import_mode="incremental")
        checked = http.post("/source/inventory", json=next_inventory, headers=headers).json()
        next_body = {**body, "preview_hash": "", "base_revision": revision, "rows": next_rows,
                     "inventory": next_inventory, "inventory_hash": checked["inventory_hash"],
                     "client_import_id": "next-import"}
        next_headers = {**headers, "Idempotency-Key": "next-import"}
        before = state()
        response = http.post("/source/delta?preview=true", json={**next_body, "preview_only": True}, headers=next_headers)
        assert response.status_code == 200, response.text
        next_preview = response.json()
        assert next_preview["counts"]["added_rows"] == 1
        assert next_preview["counts"]["content_changed_rows"] == 1
        assert len(next_preview["source_conflicts"]) == 1
        assert state() == before
        next_body["preview_hash"] = next_preview["preview_hash"]
        final = http.post("/source/delta", json=next_body, headers=next_headers)
        assert final.status_code == 200, final.text
        assert len(final.json()["source_conflicts"]) == 1
        with connect(postgres_dsn) as conn:
            assert conn.execute("select amount from source_transactions where record_key='new-parent'").fetchone()[0] == "30.00"
            assert conn.execute("select count(*) from source_transactions where record_key='conflicted'").fetchone()[0] == 0


@pytest.mark.parametrize("source", ["Speed Lark", "Payment Lark", "Ramp"])
def test_absent_new_count_is_unknown_but_explicit_zero_is_preserved(source):
    from costflow.app.controllers.refresh import format_source_import_preview
    from costflow.services.i18n import t

    preview = {"report": {"rows": 5, "identity_reconciliation": {"counts": {}}}}
    assert t("import.preview.not_checked") in format_source_import_preview(source, preview)
    preview["report"]["identity_reconciliation"]["counts"]["new"] = 0
    assert t("import.preview.not_checked") not in format_source_import_preview(source, preview)

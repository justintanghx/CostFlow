from __future__ import annotations

from fastapi.testclient import TestClient

from business_api import create_app
from business_api.config import Settings
from business_api.models import TokenResponse, UserContext
from business_api.postgres_read_models import PostgresReadModelProvider


class _Auth:
    async def sign_in(self, username: str, password: str) -> TokenResponse:
        raise AssertionError("sign-in is outside this contract")

    async def user_from_bearer(self, token: str) -> UserContext:
        return UserContext(
            user_id=token,
            role="editor",
            project_ids=["project-allowed"] if token == "allowed" else ["project-other"],
        )


class _Runner:
    def __call__(self, query: str, params: tuple[object, ...]):
        normalized = " ".join(query.lower().split())
        if "from cloud_project_mapping" in normalized:
            return [
                {
                    "source_project_token": "Project Two",
                    "project_id": "project-allowed",
                    "mapping_state": "manual_override",
                    "mapping_method": "manual",
                    "confidence": 1,
                    "flow_count": 1,
                    "split_amount_total": 20,
                    "revision": 4,
                    "is_deleted": 0,
                    "updated_at": "2026-07-11T12:00:00+00:00",
                }
            ]
        if "from source_transactions" in normalized:
            return [
                {
                    "source_key": "speed",
                    "record_key": "record-1",
                    "desc_project": "",
                    "desc_project_addr": "",
                    "sw_project_addr": "Project Two",
                    "raw_json": {},
                }
            ]
        if "from business_flow_projection_outputs" in normalized:
            return [
                {
                    "output_revision": 9,
                    "created_at": "2026-07-11T12:01:00+00:00",
                    "source_key": "speed",
                    "source_batch_id": "batch-1",
                }
            ]
        raise AssertionError(normalized)


def _client() -> TestClient:
    app = create_app(
        Settings(api_version="0.1.0", min_client_version="2.2.0", supabase_url="x", supabase_anon_key="x"),
        auth_backend=_Auth(),
        read_model_provider=PostgresReadModelProvider("postgresql://offline", query_runner=_Runner()),
    )
    return TestClient(app)


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-CostFlow-Client-Version": "2.2.0"}


def test_project_mapping_read_model_is_scoped_revisioned_and_cacheable() -> None:
    client = _client()
    first = client.get("/read-models/project-mappings/Project%20Two", headers=_headers("allowed"))
    assert first.status_code == 200
    payload = first.json()["payload"]
    assert payload["mapping"]["revision"] == 4
    assert payload["affected_sources"] == [{"source_key": "speed", "record_key": "record-1"}]
    assert payload["projection_refresh"]["output_revision"] == 9
    assert client.get(
        "/read-models/project-mappings/Project%20Two",
        headers=_headers("allowed") | {"If-None-Match": first.headers["etag"]},
    ).status_code == 304
    denied = client.get("/read-models/project-mappings/Project%20Two", headers=_headers("denied"))
    assert denied.status_code == 403


from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from io import BytesIO
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException, Request
from openpyxl import Workbook

from business_api.file_imports import ParsedImportFile
from business_api.models import UserContext
from business_api.repository import InMemoryBusinessRepository
from business_api.secure_file_import_router import create_secure_file_import_router
from business_api.secure_file_imports import SecureImportService


class _ReceiveSpy:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.calls = 0

    async def __call__(self) -> dict[str, Any]:
        self.calls += 1
        return {"type": "http.request", "body": self.body, "more_body": False}


def _xlsx() -> bytes:
    workbook = Workbook()
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _headers(**overrides: str) -> dict[str, str]:
    headers = {
        "Authorization": "Bearer valid",
        "X-CostFlow-Actor-Session-Id": " session-1 ",
        "X-CostFlow-Org-Id": " org-1 ",
        "X-CostFlow-Import-Type": " project_master ",
        "X-CostFlow-Filename": " fixture.xlsx ",
        "X-CostFlow-Project-Ids": " project-1, project-2 ",
        "X-CostFlow-Base-Revision": " 3 ",
        "Idempotency-Key": " import-1 ",
        "X-CostFlow-Client-Version": "2.2.1",
    }
    headers.update(overrides)
    return headers


async def _request(
    app: FastAPI, *, headers: dict[str, str], body: bytes = b"raw-file"
) -> tuple[int, dict[str, Any], int]:
    receive = _ReceiveSpy(body)
    response_start: dict[str, Any] = {}
    response_body = bytearray()

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            response_start.update(message)
        elif message["type"] == "http.response.body":
            response_body.extend(message.get("body", b""))

    scope = {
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
    }
    await app(scope, receive, send)
    return response_start["status"], json.loads(response_body), receive.calls


def _app(
    *,
    resolve_user: Callable[[Request], Awaitable[UserContext]],
    current_revision: int = 3,
) -> tuple[FastAPI, list[str]]:
    applied: list[str] = []

    async def revision(_request):
        return current_revision

    repository = InMemoryBusinessRepository()
    repository.revisions["source_rows:ramp"] = current_revision
    service = SecureImportService(
        repository=repository,
        org_id="org-1",
        current_revision=revision,
    )

    async def require_session(user: UserContext, session_id: str) -> None:
        assert user.user_id == "u1"
        assert session_id == "session-1"

    async def apply(parsed, run, idempotency_key):
        applied.append(idempotency_key)
        return {"run_id": run.run_id, "rows": len(parsed.rows)}

    app = FastAPI()
    app.include_router(
        create_secure_file_import_router(
            service,
            resolve_user=resolve_user,
            require_session=require_session,
            apply=apply,
        )
    )
    return app, applied


def test_unauthorized_and_stale_requests_do_not_read_asgi_body(monkeypatch) -> None:
    async def unauthorized(_request: Request) -> UserContext:
        raise HTTPException(status_code=401, detail={"code": "invalid_token"})

    unauthorized_app, _ = _app(resolve_user=unauthorized)
    status, _payload, reads = asyncio.run(_request(unauthorized_app, headers=_headers()))
    assert status == 401
    assert reads == 0

    async def user(_request: Request) -> UserContext:
        return UserContext(user_id="u1", role="admin")

    monkeypatch.setattr(
        "business_api.secure_file_imports.parse_import_path",
        lambda **_: ParsedImportFile(import_type="project_master", entity_type="projects", rows=[]),
    )
    stale_app, _ = _app(resolve_user=user, current_revision=4)
    status, payload, reads = asyncio.run(_request(stale_app, headers=_headers()))
    assert status == 409
    assert payload["detail"]["code"] == "revision_conflict"
    assert reads == 0


def test_raw_body_preview_defers_apply_until_confirmation(monkeypatch) -> None:
    async def user(_request: Request) -> UserContext:
        return UserContext(user_id="u1", role="admin")

    monkeypatch.setattr(
        "business_api.secure_file_imports.parse_import_path",
        lambda **_: ParsedImportFile(
            import_type="project_master", entity_type="projects", rows=[{"id": "1"}]
        ),
    )
    app, applied = _app(resolve_user=user)
    preview = asyncio.run(_request(app, headers=_headers(), body=_xlsx()))
    assert preview[0] == 200
    assert preview[1]["status"] == "awaiting_confirmation"
    assert preview[2] == 1
    assert applied == []


def test_invalid_base_revision_is_400_without_reading_body() -> None:
    async def user(_request: Request) -> UserContext:
        return UserContext(user_id="u1", role="admin")

    app, _ = _app(resolve_user=user)
    status, payload, reads = asyncio.run(
        _request(app, headers=_headers(**{"X-CostFlow-Base-Revision": "not-an-int"}))
    )
    assert status == 400
    assert payload["detail"]["code"] == "invalid_import_file"
    assert reads == 0


@pytest.mark.parametrize("filename", ["contract.xlsx", "literal%20+name.xlsx"])
def test_unmarked_legacy_filename_is_not_decoded(filename) -> None:
    from business_api.secure_file_import_router import _import_request_from_headers

    headers = _headers(**{"X-CostFlow-Filename": filename})
    request = Request({
        "type": "http",
        "headers": [(key.lower().encode(), value.encode()) for key, value in headers.items()],
    })
    assert _import_request_from_headers(request).filename == filename


@pytest.mark.parametrize("encoding, filename", [
    ("unknown", "contract.xlsx"),
    ("percent-utf-8", "%FF.xlsx"),
    ("percent-utf-8", "%broken.xlsx"),
])
def test_invalid_filename_encoding_rejected_before_body(encoding, filename) -> None:
    async def user(_request: Request) -> UserContext:
        return UserContext(user_id="u1", role="admin")

    app, applied = _app(resolve_user=user)
    status, payload, reads = asyncio.run(_request(app, headers=_headers(**{
        "X-CostFlow-Filename": filename,
        "X-CostFlow-Filename-Encoding": encoding,
    })))
    assert status == 400
    assert payload["detail"]["code"] == "invalid_import_file"
    assert reads == 0
    assert applied == []


def test_ramp_contract_is_validated_before_body_and_reaches_parser(monkeypatch) -> None:
    async def user(_request: Request) -> UserContext:
        return UserContext(user_id="u1", role="admin")

    app, _ = _app(resolve_user=user, current_revision=3)
    base_headers = _headers(
        **{
            "X-CostFlow-Import-Type": "source_ramp",
            "X-CostFlow-Filename": "ramp.csv",
            "X-CostFlow-Import-Mode": "snapshot",
        }
    )
    status, payload, reads = asyncio.run(_request(app, headers=base_headers, body=b"ramp"))
    assert status == 400
    assert payload["detail"]["code"] == "invalid_import_file"
    assert reads == 0

    seen = {}

    def parse(**kwargs):
        seen.update(kwargs)
        return ParsedImportFile(
            import_type="source_ramp",
            entity_type="source_rows",
            source_kind="source_rows",
            source_key="ramp",
            form_key="other_ramp",
            snapshot_mode="complete_form",
            identity_version="ramp.identity.v2",
            rows=[
                {
                    "record_key": "ramp:provisional:one",
                    "record_key_provisional": True,
                    "transaction_parent_hash": "a" * 64,
                    "canonical_fingerprint": "b" * 64,
                    "canonical_content_hash": "c" * 64,
                    "raw_row_hash": "d" * 64,
                    "canonical_fields": {"amount": "1.00", "memo": "fixture"},
                    "amount": "1.00",
                }
            ],
        )

    monkeypatch.setattr("business_api.secure_file_imports.parse_import_path", parse)
    status, payload, reads = asyncio.run(
        _request(
            app,
            headers={
                **base_headers,
                "X-CostFlow-Form-Key": "other_ramp",
                "X-CostFlow-Snapshot-Mode": "complete_form",
                "X-CostFlow-Identity-Version": "ramp.identity.v2",
            },
            body=b"ramp",
        )
    )

    assert status == 200
    assert reads == 1
    assert seen["form_key"] == "other_ramp"
    assert seen["snapshot_mode"] == "complete_form"
    assert seen["identity_version"] == "ramp.identity.v2"
    assert payload["report"]["form_key"] == "other_ramp"
    assert payload["report"]["snapshot_mode"] == "complete_form"
    assert payload["report"]["identity_version"] == "ramp.identity.v2"


def test_secure_router_exposes_only_raw_body_import_path() -> None:
    async def user(_request: Request) -> UserContext:
        return UserContext(user_id="u1", role="admin")

    app, _ = _app(resolve_user=user)
    import_routes = [
        route
        for mounted_route in app.routes
        for route in getattr(
            getattr(mounted_route, "original_router", None), "routes", (mounted_route,)
        )
        if getattr(route, "path", "").startswith("/imports/")
    ]
    assert [(route.path, route.methods) for route in import_routes] == [
        ("/imports/files", {"POST"}),
        ("/imports/files/resume", {"POST"}),
        ("/imports/files/cancel-by-idempotency", {"POST"}),
    ]
    assert all(not getattr(route, "dependant", None).body_params for route in import_routes)


@pytest.mark.parametrize("change", ["", "identity", "session"])
def test_resume_route_supplies_current_identity_and_session_recheck(change):
    """HTTP boundary with explicit doubles; not evidence of a live user session."""
    from fastapi.testclient import TestClient

    from business_api.secure_file_imports import ImportAuthorizationError

    events = []
    owner = UserContext(user_id="owner", org_id="local", role="admin")

    async def resolve_user(_request):
        events.append("identity")
        if change == "identity" and events.count("identity") == 2:
            return UserContext(user_id="other", org_id="local", role="admin")
        return owner

    async def require_session(_user, session_id):
        assert session_id == "session-1"
        events.append("session")
        if change == "session" and events.count("session") == 2:
            raise ImportAuthorizationError("session revoked")

    class Service:
        async def resume_preview(self, *, user, request, reauthorize):
            assert user == owner and request.import_type == "contract_ledger"
            assert await reauthorize() == owner
            events.append("rotate")
            return {"status": "recovery_confirmation_required"}

    app = FastAPI()
    app.include_router(create_secure_file_import_router(
        Service(), resolve_user=resolve_user, require_session=require_session, apply=None))
    with TestClient(app) as client:
        response = client.post("/imports/files/resume", headers=_headers(**{
            "X-CostFlow-Org-Id": "local", "X-CostFlow-Import-Type": "contract_ledger",
        }))
    assert response.status_code == (403 if change else 200)
    assert events[:4] == ["identity", "session", "identity", "session"]
    assert ("rotate" in events) is (not change)

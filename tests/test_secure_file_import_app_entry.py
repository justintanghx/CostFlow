from __future__ import annotations

import asyncio
import json
from io import BytesIO
from typing import Any

from openpyxl import Workbook

from business_api.app import create_app
from business_api.auth import AuthError
from business_api.config import Settings
from business_api.file_imports import ParsedImportFile
from business_api.models import TokenResponse, UserContext
from business_api.sessions import NoopSessionChecker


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
    included_routers = [
        route.original_router for route in app.router.routes if hasattr(route, "original_router")
    ]
    routes = [
        route
        for router in included_routers
        for route in router.routes
        if getattr(route, "path", "") == "/imports/files"
    ]
    assert [(route.path, route.methods) for route in routes] == [("/imports/files", {"POST"})]
    assert all(not route.dependant.body_params for route in routes)

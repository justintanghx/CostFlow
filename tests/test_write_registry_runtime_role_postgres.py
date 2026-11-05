"""Every typed write route must commit under the restricted runtime role."""

import asyncio
import os
import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from psycopg import Connection, conninfo

from business_api.app import create_app
from business_api.authority_mutation_scenarios import mutation_scenarios
from business_api.models import UserContext
from business_api.postgres_mutations import MUTATION_HANDLERS
from business_api.postgres_repository import PostgresBusinessRepository
from scripts.phase9_authority_mutation_scenarios import RealMutationPostgres, _execute_one
from scripts.phase9_authority_mutation_setup import prepare_fixture
from tests.test_business_api_contracts import FakeSessionChecker, _settings
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn
pytestmark = pytest.mark.parametrize("postgres_dsn", ["production_occ"], indirect=True)
_CASES = mutation_scenarios()
assert {(item["operation"], item["entity_type"]) for item in _CASES} == set(MUTATION_HANDLERS)


@pytest.mark.parametrize("case", _CASES, ids=lambda item: item["operation"] + ":" + item["entity_type"])
def test_registered_write_reaches_runtime_transaction_with_occ_and_denial(postgres_dsn, case):
    options = conninfo.conninfo_to_dict(postgres_dsn)["options"]
    assert re.fullmatch(r"-c search_path=costflow_lane_a_[0-9a-f]+", options)
    with Connection.connect(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"], options=options) as connection:
        prepare_fixture(connection, case, user_id="write-owner")

    class Auth:
        async def user_from_bearer(self, token):
            return UserContext(user_id=token, role="guest" if token == "denied" else "super_admin",
                               project_ids=["authority-project"])

    repository = PostgresBusinessRepository(postgres_dsn)
    app = create_app(_settings(), repository=repository, auth_backend=Auth(), session_checker=FakeSessionChecker())
    with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
        trace = []
        class Http:
            def request(self, method, path, *, token, session_id, body, idempotency_key=""):
                response = client.request(method, path, json=body, headers={
                    "Authorization": "Bearer " + token, "X-CostFlow-Actor-Session-Id": session_id,
                    "X-CostFlow-Client-Version": "2.4.7", "Idempotency-Key": idempotency_key})
                payload = response.json()
                detail = payload.get("detail", payload)
                trace.append((path, response.status_code,
                    detail.get("code", "") if isinstance(detail, dict) else "",
                    str(detail.get("message", ""))[:250] if isinstance(detail, dict) else str(detail)[:250]))
                return response.status_code, payload

        scenario = SimpleNamespace(token_a="write-owner", token_denied="denied",
                                   session_a="write-session", session_denied="denied-session")
        try:
            result = _execute_one(Http(), RealMutationPostgres(postgres_dsn), scenario, case, run_id="hotfix-write-registry")
        except Exception as error:
            raise AssertionError(f"{error}; HTTP status/code/message trace: {trace}") from error
        assert result["status"] == "passed" and result["postgres_roundtrip"]

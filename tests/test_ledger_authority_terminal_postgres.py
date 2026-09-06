import asyncio
import os
import re
from types import SimpleNamespace

from fastapi.testclient import TestClient
from psycopg import Connection, conninfo

from business_api.app import create_app
from business_api.authority_mutation_scenarios import mutation_scenarios
from business_api.models import UserContext
from business_api.postgres_repository import PostgresBusinessRepository
from scripts.phase9_authority_mutation_scenarios import RealMutationPostgres, _execute_one
from scripts.phase9_authority_mutation_setup import prepare_fixture
from tests.test_business_api_contracts import FakeSessionChecker, _settings
from tests.test_business_api_postgres_roundtrip import postgres_dsn as _postgres_dsn

postgres_dsn = _postgres_dsn


def test_ledger_terminal_gets_real_preview_and_verifies_api_postgres_guards(postgres_dsn):
    fixture = next(row for row in mutation_scenarios() if row["entity_type"] == "financial_ledger")
    options = conninfo.conninfo_to_dict(postgres_dsn)["options"]
    assert re.fullmatch(r"-c search_path=costflow_lane_a_[0-9a-f]+", options)
    with Connection.connect(os.environ["COSTFLOW_TEST_POSTGRES_ADMIN_DSN"], options=options) as connection:
        prepare_fixture(connection, fixture, user_id="alice")

    class Auth:
        async def user_from_bearer(self, token):
            return UserContext(user_id=token, role="guest" if token == "denied" else "super_admin", project_ids=["authority-project"])

    repository = PostgresBusinessRepository(postgres_dsn)
    app = create_app(_settings(), repository=repository, auth_backend=Auth(), session_checker=FakeSessionChecker())
    calls = []
    with TestClient(app, backend_options={"loop_factory": asyncio.SelectorEventLoop}) as client:
        class Http:
            def request(self, method, path, *, token, session_id, body, idempotency_key=""):
                calls.append(path)
                response = client.request(method, path, json=body, headers={
                    "Authorization": "Bearer " + token, "X-CostFlow-Actor-Session-Id": session_id,
                    "X-CostFlow-Client-Version": "2.2.6", "Idempotency-Key": idempotency_key})
                return response.status_code, response.json()

        scenario = SimpleNamespace(token_a="alice", token_denied="denied", session_a="session-a", session_denied="session-denied")
        result = _execute_one(Http(), RealMutationPostgres(postgres_dsn), scenario, fixture, run_id="ledger-terminal")
        assert result["status"] == "passed" and result["postgres_roundtrip"]
        assert calls == ["/financial-ledgers/preview", "/mutations/validate", *(["/mutations"] * 4)]

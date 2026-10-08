"""Offline owner/statistics and timing contracts for the isolated FLOW fixtures."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from tests import test_publication_flow_identity_postgres as flow

SCHEMA = "costflow_lane_a_abcdef"
RUNTIME = f"host=127.0.0.1 port=55439 dbname=costflow_shadow user=costflow_business options='-c search_path={SCHEMA}'"
ADMIN = "host=127.0.0.1 port=55439 dbname=costflow_shadow user=postgres"
TABLES = {"source_transactions": 40000, "business_flow_projection_leaf_rows": 40000,
          "business_adjustment_history": 10004}


class StatisticsConnection:
    def __init__(self, *, identity=(SCHEMA, "costflow_shadow", "postgres"), before=40004,
                 after=40004, estimate=40004):
        self.identity = identity
        self.before, self.after, self.estimate = before, after, estimate
        self.analyzed = set()
        self.statements = []
        self.result = None
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, kind, *_):
        self.committed = kind is None

    async def execute(self, query, params=()):
        query = query.as_string(None) if isinstance(query, sql.Composable) else query
        self.statements.append((query, params))
        if query.startswith("select current_schema()"):
            self.result = self.identity
        elif query.startswith("select count(*)"):
            table = query.split('"')[-2]
            self.result = (self.after if table in self.analyzed else self.before,)
        elif query.startswith("select reltuples"):
            table = params[0].split(".")[-1]
            self.result = (self.estimate if table in self.analyzed else -1,)
        elif query.startswith("analyze "):
            assert query.startswith(f'analyze "{SCHEMA}".')
            self.analyzed.add(query.split('"')[-2])
        return self

    async def fetchone(self):
        return self.result


def install_connection(monkeypatch, connection):
    import psycopg

    bindings = []

    async def connect(dsn):
        bindings.append(conninfo_to_dict(dsn))
        return connection

    monkeypatch.setenv("COSTFLOW_TEST_POSTGRES_ADMIN_DSN", ADMIN)
    monkeypatch.setattr(psycopg.AsyncConnection, "connect", connect)
    return bindings


def test_owner_analyze_records_before_after_scale_without_row_changes(monkeypatch):
    conn = StatisticsConnection()
    bindings = install_connection(monkeypatch, conn)
    properties = []
    asyncio.run(flow._analyze_flow_fixture(RUNTIME, TABLES, lambda *value: properties.append(value)))
    assert bindings == [conninfo_to_dict(make_conninfo(ADMIN, options=f"-c search_path={SCHEMA}"))]
    assert conn.analyzed == set(TABLES) and conn.committed
    assert ("set local statement_timeout='15s'", ()) in conn.statements
    assert ("set local lock_timeout='2s'", ()) in conn.statements
    for table in TABLES:
        assert dict(properties)[table + "_statistics"] == {
            "rows_before": 40004, "rows_after": 40004, "estimate_before": -1, "estimate_after": 40004,
        }
    assert dict(properties)["fixture_analyze_ms"] >= 0


@pytest.mark.parametrize("binding,changes", [
    ("runtime", {"host": "remote.invalid"}), ("admin", {"host": "localhost"}),
    ("admin", {"port": "55440"}), ("admin", {"dbname": "other"}),
    ("runtime", {"dbname": "production"}), ("runtime", {"user": "postgres"}),
    ("admin", {"user": "costflow_business"}), ("runtime", {"hostaddr": "192.0.2.1"}),
    ("admin", {"hostaddr": "192.0.2.1"}), ("runtime", {"service": "other"}),
    ("runtime", {"options": "-c search_path=public"}),
    ("runtime", {"options": f"-c search_path={SCHEMA} -c role=postgres"}),
    ("runtime", {"options": "-c search_path=costflow_lane_a_bad,public"}),
])
def test_unsafe_statistics_bindings_fail_before_connect(monkeypatch, binding, changes):
    conn = StatisticsConnection()
    bindings = install_connection(monkeypatch, conn)
    runtime = make_conninfo(RUNTIME, **changes) if binding == "runtime" else RUNTIME
    if binding == "admin":
        monkeypatch.setenv("COSTFLOW_TEST_POSTGRES_ADMIN_DSN", make_conninfo(ADMIN, **changes))
    with pytest.raises(AssertionError):
        asyncio.run(flow._analyze_flow_fixture(runtime, TABLES))
    assert bindings == [] and conn.statements == []


@pytest.mark.parametrize("identity", [
    ("public", "costflow_shadow", "postgres"),
    (SCHEMA, "production", "postgres"),
    (SCHEMA, "costflow_shadow", "costflow_business"),
])
def test_connected_identity_mismatch_never_analyzes(monkeypatch, identity):
    conn = StatisticsConnection(identity=identity)
    install_connection(monkeypatch, conn)
    with pytest.raises(AssertionError):
        asyncio.run(flow._analyze_flow_fixture(RUNTIME, TABLES))
    assert not conn.analyzed and not conn.committed


@pytest.mark.parametrize("counts", [
    {"before": 39999}, {"after": 40003}, {"estimate": -1}, {"estimate": 39999},
])
def test_incomplete_or_stale_scale_is_rejected(monkeypatch, counts):
    conn = StatisticsConnection(**counts)
    install_connection(monkeypatch, conn)
    with pytest.raises(AssertionError):
        asyncio.run(flow._analyze_flow_fixture(RUNTIME, {"source_transactions": 40000}))
    assert not conn.committed
    if "before" in counts:
        assert not conn.analyzed


class ExplainConnection:
    def __init__(self, actual=None):
        self.settings = {"jit": "on", "enable_nestloop": "on", "statement_timeout": "0",
                         "transaction_isolation": "read committed", "transaction_read_only": "off"}
        self.actual = actual
        self.statements = []
        self.result = None

    async def execute(self, query, params=()):
        self.statements.append((query, params))
        if query.startswith("set transaction"):
            self.settings.update(transaction_isolation="repeatable read", transaction_read_only="on")
        elif query.startswith("select set_config"):
            self.settings[params[0]] = params[1]
        elif query.startswith("select current_setting"):
            self.result = self.actual or self.settings
        elif query.startswith("explain"):
            self.result = {"QUERY PLAN": [{"Execution Time": 1.0}]}
        return self

    async def fetchone(self):
        return self.result


SETTINGS = {"jit": "off", "enable_nestloop": "off", "statement_timeout": "15s",
            "transaction_isolation": "repeatable read", "transaction_read_only": "on"}


def test_diagnostic_explain_matches_actual_complete_transaction_and_timeout():
    conn = ExplainConnection()
    plan = asyncio.run(flow._explain_complete_flow(conn, "select %s", (1,), SETTINGS))
    assert conn.settings == SETTINGS
    assert conn.statements[0] == ("set transaction isolation level repeatable read read only", ())
    assert conn.statements[-1] == ("explain (analyze, format json) select %s", (1,))
    assert plan == {"QUERY PLAN": [{"Execution Time": 1.0}]}


def test_diagnostic_settings_mismatch_blocks_explain():
    conn = ExplainConnection(actual={**SETTINGS, "statement_timeout": "0"})
    with pytest.raises(AssertionError):
        asyncio.run(flow._explain_complete_flow(conn, "select 1", (), SETTINGS))
    assert not any(query.startswith("explain") for query, _ in conn.statements)


@pytest.mark.parametrize("fails", [False, True])
def test_phase_timings_record_terminal_outcome_on_success_and_failure(capsys, fails):
    properties = []
    def run():
        with flow._flow_fixture_stage(lambda *value: properties.append(value), "fixture_seed"):
            if fails:
                raise RuntimeError("injected seed failure")
    if fails:
        with pytest.raises(RuntimeError, match="injected"):
            run()
    else:
        run()
    start, finish = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert start == {"flow_fixture_stage": "fixture_seed", "state": "start"}
    assert finish["state"] == ("failed" if fails else "passed")
    assert properties == [("fixture_seed_ms", finish["wall_ms"])]
    assert finish["wall_ms"] >= 0


def test_schema_wrapper_retains_function_scoped_setup_and_cleanup(monkeypatch):
    events = []
    def original_fixture(request):
        events.append(("setup", request.param))
        try:
            yield "isolated-binding"
        finally:
            events.append(("teardown", request.param))
    monkeypatch.setattr(flow, "_postgres_dsn", SimpleNamespace(__wrapped__=original_fixture))
    properties = []
    request = SimpleNamespace(param="086", node=SimpleNamespace(
        originalname="test_flow_content_index_scoped_updates_and_rollback"))
    wrapped = flow.postgres_dsn.__wrapped__(request, lambda *value: properties.append(value))
    assert next(wrapped) == "isolated-binding"
    assert events == [("setup", "086")]
    wrapped.close()
    assert events == [("setup", "086"), ("teardown", "086")]
    assert [key for key, _ in properties] == ["schema_migration_setup_ms", "schema_teardown_ms"]


@pytest.mark.parametrize("analyze_seed", [False, True])
def test_shared_seed_commits_before_owner_statistics_and_keeps_no_statistics_control(monkeypatch, analyze_seed):
    from business_api import authority_jobs, vendor_supplier_jobs

    events = []

    class RuntimeConnection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            events.append("commit")

        async def execute(self, query, params):
            assert not query.lower().startswith("analyze")
            assert params == (40000,)
            events.append("seed-write")

        def cursor(self):
            return self

    class Pool:
        def connection(self):
            return RuntimeConnection()

        async def close(self):
            events.append("pool-close")

    async def seed(*_):
        events.append("base-seed")

    async def job(*_):
        events.append("seed-job")

    async def analyze(dsn, tables):
        assert dsn == RUNTIME
        assert events[-1] == "pool-close"
        assert tables == {"source_transactions": 40000, "business_flow_projection_leaf_rows": 40000}
        events.append("owner-analyze")

    monkeypatch.setattr(flow, "PostgresBusinessRepository", lambda _: SimpleNamespace(_pool=Pool()))
    monkeypatch.setattr(flow, "_seed", seed)
    monkeypatch.setattr(flow, "_analyze_flow_fixture", analyze)
    monkeypatch.setattr(authority_jobs, "fingerprint_source_rows", job)
    monkeypatch.setattr(vendor_supplier_jobs, "rebuild_vendor_resolution", job)
    asyncio.run(flow._seed_complete_flow_rows(RUNTIME, 40000, analyze_seed=analyze_seed))
    assert events.count("seed-write") == 2 and events.count("seed-job") == 2
    assert ("owner-analyze" in events) is analyze_seed


def test_rejected_secret_bindings_do_not_leak_in_real_pytest_failure_output(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    # Uncaught failures exercise assertion rewriting, tracebacks and --showlocals.
    # All bindings are synthetic; connect is replaced before any guard executes.
    child = tmp_path / "test_secret_binding_failures.py"
    child.write_text('''import asyncio
import os
import pytest
from psycopg import AsyncConnection
from psycopg.conninfo import make_conninfo
pytest.register_assert_rewrite("tests.test_publication_flow_identity_postgres")
from tests import test_publication_flow_identity_postgres as flow

CASES = ["endpoint", "host", "port", "database", "runtime_role", "admin_role",
         "route", "schema", "missing_schema", "invalid_runtime", "invalid_admin"]

@pytest.fixture
def binding(case, monkeypatch):
    runtime = dict(host="127.0.0.1", port="55439", dbname="costflow_shadow",
                   user="costflow_business", options="-c search_path=costflow_lane_a_abcdef",
                   password=os.environ["FLOW_RUNTIME_FAKE_SECRET"])
    admin = dict(host="127.0.0.1", port="55439", dbname="costflow_shadow",
                 user="postgres", password=os.environ["FLOW_ADMIN_FAKE_SECRET"])
    if case == "endpoint":
        admin["port"] = "55440"
    elif case == "host":
        runtime["host"] = admin["host"] = "remote.invalid"
    elif case == "port":
        runtime["port"] = admin["port"] = "0"
    elif case == "database":
        runtime["dbname"] = admin["dbname"] = "production"
    elif case == "runtime_role":
        runtime["user"] = "postgres"
    elif case == "admin_role":
        admin["user"] = "costflow_business"
    elif case == "route":
        admin["hostaddr"] = "192.0.2.1"
    elif case == "schema":
        runtime["options"] = "-c search_path=public"
    elif case == "missing_schema":
        runtime.pop("options")
    runtime_dsn = make_conninfo(**runtime)
    admin_dsn = make_conninfo(**admin)
    if case == "invalid_runtime":
        runtime_dsn += " " + os.environ["FLOW_RUNTIME_FAKE_SECRET"] + "=bad"
    elif case == "invalid_admin":
        admin_dsn += " " + os.environ["FLOW_ADMIN_FAKE_SECRET"] + "=bad"
    monkeypatch.setenv("FLOW_REJECTED_RUNTIME_DSN", runtime_dsn)
    monkeypatch.setenv("COSTFLOW_TEST_POSTGRES_ADMIN_DSN", admin_dsn)
    async def forbidden_connect(*args, **kwargs):
        raise AssertionError("UnexpectedStatisticsConnection")
    monkeypatch.setattr(AsyncConnection, "connect", forbidden_connect)

@pytest.mark.parametrize("case", CASES)
def test_rejected_binding(case, binding):
    asyncio.run(flow._analyze_flow_fixture(os.environ["FLOW_REJECTED_RUNTIME_DSN"],
                                          {"source_transactions": 40000}))
''', encoding="utf-8")
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    sentinels = ("FLOW_SYNTHETIC_RUNTIME_PASSWORD_7193", "FLOW_SYNTHETIC_ADMIN_PASSWORD_4721")
    environment.update(FLOW_RUNTIME_FAKE_SECRET=sentinels[0], FLOW_ADMIN_FAKE_SECRET=sentinels[1])
    result = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "--showlocals",
                             "-o", "addopts=", str(child)], env=environment,
                            capture_output=True, text=True, timeout=30)
    output = result.stdout + result.stderr
    assert result.returncode == 1
    assert "11 failed" in output
    assert "UnexpectedStatisticsConnection" not in output
    assert not any(secret in output for secret in sentinels)
    for code in ("BindingInvalid", "EndpointMismatch", "HostRefused", "PortRefused",
                 "DatabaseRefused", "RoleRefused", "AlternateRouteRefused", "SchemaRefused"):
        assert "FlowFixture" + code in output
    (tmp_path / "actual-pytest-failure-output.log").write_text(output, encoding="utf-8")

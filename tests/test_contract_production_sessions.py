"""Protocol/target fakes only. No Docker, credentials or PostgreSQL are used."""

import io
import queue
import re
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from contract_production_sessions import (  # noqa: E402
    ExistingPsqlSession,
    SessionOutcomeUnknown,
    fixed_statement_package,
    launch_existing_session,
    runtime_endpoint,
)


class Output:
    def __init__(self):
        self.q = queue.Queue()

    def readline(self, limit):
        return self.q.get()


class Process:
    def __init__(self, *, answer=True, block=False):
        self.stdout, self.stderr = Output(), io.BytesIO()
        self.stdin = self
        self.returncode = None
        self.writes, self.args = [], []
        self.answer, self.block = answer, block
        self.released = threading.Event()
        self.killed = False

    def write(self, raw):
        self.writes.append(raw)
        if self.block:
            self.released.wait()
        match = re.search(rb"\\echo (__contract_[0-9a-f]+)", raw)
        if match and self.answer:
            if raw.startswith(b"select coalesce(jsonb_agg"):
                self.stdout.q.put(b'[{"v":1}]\n')
            self.stdout.q.put(match[1] + b"\n")

    def flush(self):
        pass

    def close(self):
        self.returncode = self.returncode or 0
        self.stdout.q.put(b"")

    def poll(self):
        return self.returncode

    def wait(self, timeout):
        return self.returncode

    def kill(self):
        self.returncode = -9
        self.killed = True
        self.released.set()
        self.stdout.q.put(b"")


def session(process, *, readonly=True, seconds=2):
    return ExistingPsqlSession(
        process,
        endpoint=dict(host="db", port=5432, dbname="postgres"),
        guard=lambda: None,
        deadline=time.monotonic() + seconds,
        allowed=["select 1 as v", "delete from forbidden", "select %s as v"],
        parameters=[("org'quoted",)],
        read_only=readonly,
    )


def test_readonly_session_uses_same_process_and_always_rolls_back():
    p = Process()
    c = session(p)
    with c.transaction():
        assert c.execute("select 1 as v").fetchone() == {"v": 1}
    assert c.info.transaction_status == 0
    wire = b"".join(p.writes)
    assert b"BEGIN READ ONLY" in wire and b"ROLLBACK" in wire and b"COMMIT" not in wire
    c.close()


def test_fixed_ddl_preflight_returns_a_row_through_the_maintenance_protocol():
    from contract_schema_executor import FIXED_DDL_PRIVILEGES

    allowed, parameters = fixed_statement_package(ROOT, ["local"])
    process = Process()
    connection = ExistingPsqlSession(
        process, endpoint={"host": None, "port": None, "dbname": "postgres"}, guard=lambda: None,
        deadline=time.monotonic() + 5, allowed=allowed, parameters=parameters, read_only=False,
    )
    try:
        assert connection.execute(FIXED_DDL_PRIVILEGES).fetchone() == {"v": 1}
    finally:
        connection.close()


def test_unlisted_sql_parameters_and_readonly_mutations_are_rejected():
    p = Process()
    c = session(p)
    for sql, params in [
        ("select password from secrets", None),
        ("delete from forbidden", None),
        ("select %s as v", ("other-org",)),
    ]:
        with pytest.raises(ValueError):
            c.execute(sql, params)
    assert not p.writes
    c.execute("select %s as v", ("org'quoted",))
    assert b"E'org''quoted'" in p.writes[-1]
    c.close()


@pytest.mark.parametrize("block", [False, True])
def test_missing_read_or_blocked_write_is_unknown_and_never_replayed(block):
    p = Process(answer=False, block=block)
    c = session(p, seconds=0.03)
    with pytest.raises(SessionOutcomeUnknown):
        c.execute("select 1 as v")
    assert c.unknown and c.info.transaction_status == 4
    with pytest.raises(SessionOutcomeUnknown):
        c.execute("select 1 as v")
    assert len(p.writes) == 1
    with pytest.raises(SessionOutcomeUnknown):
        c.close()
    assert p.killed


def test_commit_reply_loss_does_not_send_rollback_or_second_commit():
    p = Process()
    c = session(p, readonly=False, seconds=0.03)
    with pytest.raises(SessionOutcomeUnknown), c.transaction():
        p.answer = False
    assert sum(b"COMMIT" in value for value in p.writes) == 1
    assert not any(b"ROLLBACK" in value for value in p.writes)
    with pytest.raises(SessionOutcomeUnknown):
        c.close()


def test_runtime_dsn_only_enters_private_stdin_not_argv():
    p = Process()
    dsn = "postgresql://costflow_business:synthetic-only@db:5432/postgres?sslmode=prefer"

    def launch(args, **kwargs):
        p.args = args
        return p

    c = launch_existing_session(
        container_id="a" * 64,
        maintenance=False,
        runtime_dsn=dsn,
        runtime_options="-c jit=off",
        endpoint=runtime_endpoint(dsn),
        guard=lambda: None,
        deadline=time.monotonic() + 2,
        allowed=["select 1 as v"],
        parameters=[],
        popen=launch,
    )
    assert p.writes[0].splitlines() == [b"db", b"5432", b"postgres", b"costflow_business", b"synthetic-only", b"prefer", b"-c jit=off", b"5"]
    assert b"postgresql://" not in p.writes[0]
    assert not any("synthetic-only" in value for value in p.args)
    assert p.args[:3] == ["docker", "exec", "-i"]
    assert "a" * 64 in p.args and "PGCONNECT_TIMEOUT=5" in p.args
    c.close()


@pytest.mark.parametrize(
    "suffix", ["?sslrootcert=/api/cert", "?host=wrong", "?connect_timeout=500", "\nextra"]
)
def test_no_silent_tls_path_endpoint_or_connect_timeout_rewrite(suffix):
    with pytest.raises(ValueError):
        runtime_endpoint("postgresql://costflow_business:fake@db/postgres" + suffix)


def test_fixed_package_includes_pair_and_scope_but_never_093():
    statements, params = fixed_statement_package(ROOT, ["org-a"])
    assert ("org-a",) in params
    assert {row[0] for row in params if len(row) == 3} == {"091", "092"}
    assert not any("scheduled_contract_import" in sql for sql in statements)
    assert any(sql.startswith("lock table public.cloud_contract_ledger") for sql in statements)


def test_runtime_channel_preserves_dns_and_checks_actual_ip_separately():
    from test_contract_production_admission import admitted

    plan, admission, owner, release_io = admitted()
    admission.qualification["database_target"] = {"database": "postgres", "host": "172.18.0.2"}
    admission.qualification["connection_channels"] = {
        "maintenance": {
            "kind": "existing-container-unix-socket",
            "role": "postgres",
            "database": "postgres",
        },
        "runtime": {
            "kind": "existing-dsn-tcp",
            "role": "costflow_business",
            "database": "postgres",
            "host": "db",
            "port": 5432,
            "ssl": False,
        },
    }
    assert admission.session_endpoint(maintenance=True) == dict(
        host=None, port=None, dbname="postgres"
    )
    assert admission.server_endpoint(maintenance=True) == dict(
        host=None, port=None, database="postgres"
    )
    assert admission.session_endpoint(maintenance=False)["host"] == "db"
    assert admission.server_endpoint(maintenance=False)["host"] == "172.18.0.2"


def provider_fixture():
    from test_contract_production_admission import admitted

    plan, admission, owner, release_io = admitted()
    target = dict(
        container_id="a" * 64,
        database="postgres",
        host="172.18.0.2",
        port=5432,
        system_identifier="42",
    )
    admission.target = lambda io, owner: target
    admission.qualification.update(
        database_target=target,
        creator_metadata={},
        runtime_origin={"container_id": "b" * 64, "image": "old", "source_commit": "old-source"},
        connection_channels={
            "maintenance": {
                "kind": "existing-container-unix-socket",
                "role": "postgres",
                "database": "postgres",
            },
            "runtime": {
                "kind": "existing-dsn-tcp",
                "role": "costflow_business",
                "database": "postgres",
                "host": "db",
                "port": 5432,
                "ssl": False,
                "sslmode": "prefer",
                "pgoptions": "",
            },
        },
    )
    release_io.contract_admission = admission
    release_io.cfg = {"managed_names": ["api", "worker"]}
    release_io.inspect = lambda name: {
        "Id": "b" * 64,
        "Image": "old",
        "State": {"Running": True},
        "Config": {
            "Labels": {"com.costflow.source.commit": "old-source"},
            "Env": [
                "BUSINESS_DB_DSN=postgresql://costflow_business:synthetic@db/postgres?sslmode=prefer"
            ],
        },
    }
    return admission, owner, release_io


class ProviderConnection:
    def __init__(self, maintenance):
        self.maintenance = maintenance
        self.transactions = []
        self.closed = False

    @contextmanager
    def transaction(self, *, read_only=True):
        self.transactions.append(read_only)
        yield

    def execute(self, sql, params=None):
        result = {}
        if sql.startswith("select current_database()"):
            result = dict(
                database="postgres",
                host=None if self.maintenance else "172.18.0.2",
                port=None if self.maintenance else 5432,
            )
        elif sql == "select current_user as role,session_user":
            user = "postgres" if self.maintenance else "costflow_business"
            result = dict(role=user, session_user=user)
        elif sql.startswith("select ssl "):
            result = {"ssl": False}
        elif sql.startswith("select system_identifier"):
            result = {"system_identifier": "42"}
        elif sql.startswith("select pg_backend_pid()"):
            result = {"backend_pid": 1, "backend_start": "fixed-start"}
        elif sql == "select current_setting('jit') as jit":
            result = {"jit": "off"}
        elif "json_build_object" in sql:
            result = {"json_build_object": {}}
        return SimpleNamespace(fetchone=lambda: result, fetchall=lambda: [])

    def close(self):
        self.closed = True


@pytest.mark.parametrize("options", ["", "-c jit=off"])
def test_actual_provider_opens_both_sessions_in_db_not_drained_api(monkeypatch, options):
    import contract_production_sessions as provider

    admission, owner, release_io = provider_fixture()
    admission.qualification["connection_channels"]["runtime"]["pgoptions"] = options
    api = release_io.inspect("api")
    api["Config"]["Env"].append("PGOPTIONS=" + options)
    release_io.inspect = lambda name: api
    calls = []

    def launch(**kwargs):
        calls.append(kwargs)
        return ProviderConnection(kwargs["maintenance"])

    monkeypatch.setattr(provider, "launch_existing_session", launch)
    maintenance, runtime, metadata = provider.open_contract_sessions(owner, release_io)
    assert metadata == {}
    assert [call["container_id"] for call in calls] == ["a" * 64, "a" * 64]
    assert calls[0]["endpoint"]["host"] is None and calls[1]["endpoint"]["host"] == "db"
    assert calls[1]["runtime_sslmode"] == "prefer"
    assert calls[1]["runtime_options"] == options
    assert calls[0]["read_only"] is False and calls[1]["read_only"] is True
    assert maintenance.transactions == runtime.transactions == [True]


@pytest.mark.parametrize(
    "state", ["active", "idle", "idle in transaction", "idle in transaction (aborted)"]
)
def test_reconciliation_cannot_mistake_running_writer_for_rolled_back_baseline(monkeypatch, state):
    import contract_production_sessions as provider

    admission, owner, release_io = provider_fixture()
    old = SimpleNamespace(
        unknown=True, backend_identity={"backend_pid": 1, "backend_start": "fixed-start"},
        seal_sender=lambda: None, sender_sealed=True
    )
    reader = ProviderConnection(True)
    execute = reader.execute

    def query(sql, params=None):
        if sql == provider.RECONCILE_BACKEND:
            return SimpleNamespace(fetchall=lambda: [{"state": state, "xact_start": None if state == "idle" else "still-open"}])
        return execute(sql, params)

    reader.execute = query
    monkeypatch.setattr(provider, "launch_existing_session", lambda **kwargs: reader)
    db = SimpleNamespace(maintenance=old, admission=admission, release_io=release_io, owner=owner)
    with pytest.raises(SessionOutcomeUnknown, match="proven gone"):
        provider.open_reconciliation_session(db)
    assert reader.closed


@pytest.mark.parametrize("rows", [[]])
def test_reconciliation_uses_new_readonly_channel_only_after_writer_quiescence(monkeypatch, rows):
    import contract_production_sessions as provider

    admission, owner, release_io = provider_fixture()
    release_io.active_contract_sessions = ()
    reader = ProviderConnection(True)
    old = SimpleNamespace(
        unknown=True, backend_identity={"backend_pid": 1, "backend_start": "fixed-start"},
        seal_sender=lambda: None, sender_sealed=True
    )
    execute = reader.execute

    def query(sql, params=None):
        if sql == provider.RECONCILE_BACKEND:
            assert params == ("1", "fixed-start")
            return SimpleNamespace(fetchall=lambda: rows)
        return execute(sql, params)

    reader.execute = query
    calls = []

    def launch(**kwargs):
        calls.append(kwargs)
        return reader

    monkeypatch.setattr(provider, "launch_existing_session", launch)
    db = SimpleNamespace(maintenance=old, admission=admission, release_io=release_io, owner=owner)
    assert provider.open_reconciliation_session(db) is reader
    assert calls[0]["read_only"] is True
    assert release_io.active_contract_sessions == (reader,)


def test_blocked_writer_is_joined_before_sender_sealed():
    p = Process(block=True)
    c = session(p, seconds=0.02)
    with pytest.raises(SessionOutcomeUnknown):
        c.execute("select 1 as v")
    assert any(t.is_alive() for t in c._writers)
    c.seal_sender()
    assert p.killed and c.sender_sealed
    assert all(not t.is_alive() for t in c._writers)
    with pytest.raises(SessionOutcomeUnknown):
        c.execute("select 1 as v")


def test_reconciliation_never_reads_idle_if_sender_close_failed(monkeypatch):
    import contract_production_sessions as provider
    admission, owner, release_io = provider_fixture()
    def failed():
        raise SessionOutcomeUnknown("Sender closure is unconfirmed")
    old = SimpleNamespace(unknown=True, backend_identity={"backend_pid": 1, "backend_start": "old"},
                          seal_sender=failed, sender_sealed=False)
    monkeypatch.setattr(provider, "launch_existing_session", lambda **kw: pytest.fail("must not open reader"))
    with pytest.raises(SessionOutcomeUnknown, match="closure"):
        provider.open_reconciliation_session(SimpleNamespace(maintenance=old, admission=admission,
                                                             release_io=release_io, owner=owner))


def test_sender_close_failure_never_sets_sealed():
    p = Process()
    c = session(p)
    def failed():
        raise OSError("fake")
    p.kill = failed
    with pytest.raises(SessionOutcomeUnknown, match="closure"):
        c.seal_sender()
    assert not c.sender_sealed


def test_reconcile_identity_includes_start_to_reject_pid_reuse():
    from contract_production_sessions import RECONCILE_BACKEND
    assert "where pid=%s::integer and backend_start::text=%s" in RECONCILE_BACKEND


@pytest.mark.parametrize("value", ["-c jit=on", "-c jit=off -c role=postgres", "-c search_path=public", "-cjit=off", "-c jit=off\n"])
def test_pgoptions_rejects_every_unqualified_setting(value):
    from contract_production_sessions import runtime_pgoptions
    with pytest.raises(ValueError):
        runtime_pgoptions(value)


def test_pgoptions_exact_observed_bytes_hash_and_empty():
    import hashlib

    from contract_production_sessions import runtime_pgoptions
    assert runtime_pgoptions("") == ""
    value = runtime_pgoptions("-c jit=off")
    assert hashlib.sha256(value.encode()).hexdigest() == "6e3b815b3867ed530f372e0bb5b42de44d3daefa44e548ee15bf8e7f96953f37"


def test_diagnostic_keeps_only_fixed_categories_and_sqlstates():
    import json
    p = Process()
    p.stderr = io.BytesIO(b'psql: FATAL: database "postgresql://synthetic-secret@db/postgres" does not exist\nERROR: 42501: sensitive detail\nERROR: ABCDE: not approved\n')
    c = session(p)
    c._errors.join(timeout=1)
    result = c.diagnostic()
    assert result['sqlstates'] == ['42501']
    assert {'fatal', 'database_diagnostic', 'object_does_not_exist'} <= set(result['stderr_categories'])
    assert 'synthetic-secret' not in json.dumps(result)
    assert 'sensitive detail' not in json.dumps(result)
    c.close()


def test_private_fields_decode_password_without_uri_or_shell_evaluation():
    from contract_production_sessions import runtime_private_fields
    raw = runtime_private_fields('postgresql://costflow_business:p%40ss%24%28x%29@db/postgres?sslmode=prefer', 'prefer', '-c jit=off')
    assert raw.splitlines()[4] == b'p@ss$(x)'
    assert raw.splitlines()[2] == b'postgres'
    assert b'postgresql://' not in raw


@pytest.mark.parametrize('dsn', [
    'postgresql://costflow_business:x%0aBAD@db/postgres',
    'postgresql://costflow_business:x%00BAD@db/postgres',
    'postgresql://costflow_business:x@db/postgres?application_name=unknown',
    'postgresql://costflow_business:x@db/postgres?sslmode=prefer&sslmode=prefer',
    'postgresql://costflow_business:x@db/postgres?connect_timeout=',
    'postgresql://costflow_business@db/postgres',
])
def test_private_fields_reject_unsupported_or_unsafe_semantics(dsn):
    from contract_production_sessions import runtime_private_fields
    with pytest.raises(ValueError):
        runtime_private_fields(dsn, 'prefer', '-c jit=off')


def transition_identity():
    from contract_transition_identity import ContractTransitionIdentity
    return ContractTransitionIdentity(bearer='private-bearer', actor_session_id='private-session',
        user_id='owner', org_id='local', run_id='a4ed0514-7d8f-4e93-8293-b59417049d27',
        preview_token='private-preview', base_revision=0, rebuild_id='a' * 64)


def test_transition_package_extends_only_fixed_public_identity_scope():
    from contract_transition_readback import snapshot_statement_package
    who = transition_identity()
    base, base_params = fixed_statement_package(ROOT, ['local'])
    statements, params = fixed_statement_package(ROOT, ['local'], transition_identity=who)
    public = {key: getattr(who, key) for key in ('org_id', 'user_id', 'run_id', 'rebuild_id')}
    extra, extra_params = snapshot_statement_package(public)
    assert statements == base + extra and params == base_params + extra_params
    assert not any(secret in repr((statements, params)) for secret in
                   (who.bearer, who.actor_session_id, who.preview_token))
    for invalid in (public, SimpleNamespace(**public), True):
        with pytest.raises(ValueError, match='Exact bound'):
            fixed_statement_package(ROOT, ['local'], transition_identity=invalid)
    with pytest.raises(ValueError, match='outside admitted'):
        fixed_statement_package(ROOT, ['other'], transition_identity=who)


def test_bound_transition_package_is_runtime_only(monkeypatch):
    import contract_production_sessions as provider
    from contract_transition_readback import RUN, SET_REPEATABLE_READ
    admission, owner, release_io = provider_fixture()
    admission.qualification['business_fence']['org_ids'] = ['local']
    release_io.contract_transition_identity = transition_identity()
    calls = []
    def launch(**kwargs):
        calls.append(kwargs)
        return ProviderConnection(kwargs['maintenance'])
    monkeypatch.setattr(provider, 'launch_existing_session', launch)
    provider.open_contract_sessions(owner, release_io)
    assert RUN not in calls[0]['allowed'] and RUN in calls[1]['allowed']
    assert SET_REPEATABLE_READ in calls[1]['allowed']
    assert ('local', 'owner', release_io.contract_transition_identity.run_id) in calls[1]['parameters']
    assert calls[1]['read_only'] is True


def test_reconciliation_does_not_expand_to_runtime_transition_reads(monkeypatch):
    import contract_production_sessions as provider
    from contract_transition_readback import RUN
    admission, owner, release_io = provider_fixture()
    release_io.contract_transition_identity = transition_identity()
    release_io.active_contract_sessions = ()
    old = SimpleNamespace(unknown=True, backend_identity={'backend_pid': 1, 'backend_start': 'old'},
                          sender_sealed=True, seal_sender=lambda: None)
    reader = ProviderConnection(True)
    original = reader.execute
    reader.execute = lambda statement, params=None: (SimpleNamespace(fetchall=lambda: [])
        if statement == provider.RECONCILE_BACKEND else original(statement, params))
    calls = []
    def launch(**kwargs):
        calls.append(kwargs)
        return reader
    monkeypatch.setattr(provider, 'launch_existing_session', launch)
    provider.open_reconciliation_session(SimpleNamespace(maintenance=old, admission=admission,
        release_io=release_io, owner=owner))
    assert RUN not in calls[0]['allowed'] and calls[0]['read_only'] is True


def test_multiline_response_remains_poisoned_and_diagnostic_has_no_content():
    process = Process(answer=False)
    value = session(process)
    process.stdout.q.put(b'[{"secret":"do-not-log"},\n')
    process.stdout.q.put(b'{"secret":"also-private"}]\n')
    with pytest.raises(SessionOutcomeUnknown):
        value._request('select fixture_only', rows=True)
    diagnostic = value.diagnostic()
    assert diagnostic['response_lines'] == 2
    assert diagnostic['response_failure'] == 'multiple_physical_response_lines'
    assert diagnostic['unknown'] is True
    assert 'do-not-log' not in repr(diagnostic) and 'also-private' not in repr(diagnostic)
    with pytest.raises(SessionOutcomeUnknown):
        value._request('select fixture_only', rows=True)
    with pytest.raises(SessionOutcomeUnknown):
        value.close()


def test_jsonb_single_line_transport_preserves_embedded_newline_decimal_and_rows():
    from decimal import Decimal
    process = Process(answer=False)
    value = session(process)
    def write(raw):
        process.writes.append(raw)
        marker = re.search(rb"\\echo (__contract_[0-9a-f]+)", raw)[1]
        assert raw.startswith(b"select coalesce(jsonb_agg(__contract_row),'[]'::jsonb)")
        process.stdout.q.put(b'[{"s":"first\\nsecond","n":1.2500},{"s":"next","n":2.5}]\n')
        process.stdout.q.put(marker + b'\n')
    process.write = write
    rows = value.execute('select 1 as v').fetchall()
    assert rows == [{'s': 'first\nsecond', 'n': Decimal('1.2500')},
                    {'s': 'next', 'n': Decimal('2.5')}]
    assert all(type(row['n']) is Decimal for row in rows)
    assert value.diagnostic()['response_lines'] == 1
    assert not value.unknown
    value.close()

"""Synthetic driver tests; they do not qualify actual PostgreSQL execution."""
import copy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from contract_schema_executor import (  # noqa: E402
    BASELINE_ABSENT,
    FIXED_DDL_PRIVILEGES,
    LEDGER,
    RECLAIMED_ROLE_SQL,
    FixedContractDatabase,
    bind_existing_baseline,
    safe_creator_defaults,
)
from contract_schema_metadata import metadata_sql  # noqa: E402
from phase9_business_api_deploy import _source_contract_preparation  # noqa: E402
from release_io import LocalReleaseIO  # noqa: E402

from business_api import source_contract_schema as schema  # noqa: E402


class Owner:
    def assert_owned(self):
        pass


class IsolatedIO:
    def contract_database_target(self, owner):
        owner.assert_owned()
        return dict(host='owned', port=5432, database='fixture', system_identifier='12345',
                    container_id='fixture-id', image='fixture-image')


class Connection:
    def __init__(self, metadata, ledger):
        self.metadata, self.ledger = metadata, ledger
        self.info = SimpleNamespace(host='owned', port=5432, dbname='fixture', transaction_status=0)
        self.calls, self.transactions = [], 0

    def transaction(self):
        return self

    def __enter__(self):
        self.transactions += 1
        self.info.transaction_status = 2
        self.before = copy.deepcopy(self.ledger)

    def __exit__(self, kind, value, tb):
        if kind:
            self.ledger = self.before
        self.info.transaction_status = 0

    def execute(self, sql, args=None):
        assert self.info.transaction_status == 2
        self.calls.append(sql)
        if sql == metadata_sql():
            return SimpleNamespace(fetchone=lambda: {'json_build_object': self.metadata})
        if sql == LEDGER:
            return SimpleNamespace(fetchall=lambda: copy.deepcopy(self.ledger))
        if sql == RECLAIMED_ROLE_SQL:
            return SimpleNamespace(fetchall=lambda: [dict(name=n, oid=str(i)) for n, i in
                [('anon', 30), ('authenticated', 31), ('service_role', 32)]])
        if sql == BASELINE_ABSENT:
            return SimpleNamespace(fetchone=lambda: {'absent': True})
        if sql.startswith('select current_database() as database'):
            assert 'host(inet_server_addr()) as host' in sql
            assert 'inet_server_addr()::text' not in sql
            return SimpleNamespace(fetchone=lambda: dict(database='fixture', host='owned', port=5432))
        if sql == 'select system_identifier::text from pg_control_system()':
            return SimpleNamespace(fetchone=lambda: {'system_identifier': '12345'})
        if sql.startswith('select current_user as role'):
            return SimpleNamespace(fetchone=lambda: dict(role='costflow_business', rolsuper=False, rolbypassrls=False))
        if sql == schema.schema_readback_sql():
            checks = dict.fromkeys(schema.schema_checks(), True)
            checks.update(restricted_role=False, journal_runtime_rls_active=False)
            return SimpleNamespace(fetchone=lambda: checks)
        if sql.startswith('select prosrc from pg_proc'):
            body = schema.migration_contracts(ROOT)[1]['sql'].split('language plpgsql as $$', 1)[1].split('$$;', 1)[0]
            return SimpleNamespace(fetchone=lambda: {'prosrc': body})
        if sql.startswith('insert into'):
            self.ledger.append(dict(migration_version=args[0], filename=args[1], sha256=args[2]))
        return SimpleNamespace()


def inputs():
    ledger = [dict(migration_version=r['version'], filename=r['filename'], sha256=r['ledger_sha256'])
              for r in _source_contract_preparation()['baseline']]
    metadata = dict(session=dict(current_user='creator', session_user='creator', database='fixture',
                                server_version='15.8', row_security='on'),
                    roles=[{'name': 'creator', 'oid': 10}, {'name': 'costflow_business', 'oid': 20}],
                    memberships=[], creator_defaults=[], journal=None,
                    ledger=[dict(version=r['migration_version'], filename=r['filename'], sha256=r['sha256']) for r in ledger],
                    runtime_rls_proven=False, migration_authorized=False)
    return metadata, Connection(metadata, ledger)


def make(metadata, maintenance):
    return FixedContractDatabase(maintenance, Connection(metadata, []), root=ROOT,
                                 scope='isolated-rehearsal', reviewed_metadata=metadata, owner=Owner(),
                                 release_io=IsolatedIO())


@pytest.mark.parametrize('owner', [True, False])
def test_pre_drain_requires_alter_privilege_without_issuing_ddl(owner, monkeypatch):
    metadata, maintenance = inputs()
    database = make(metadata, maintenance)
    execute = maintenance.execute

    def observe(sql, args=None):
        if sql == FIXED_DDL_PRIVILEGES:
            return SimpleNamespace(fetchone=lambda: {'alter_targets': owner})
        return execute(sql, args)

    monkeypatch.setattr(maintenance, 'execute', observe)
    if owner:
        database.preflight_fixed_ddl()
    else:
        with pytest.raises(ValueError, match='alter_targets'):
            database.preflight_fixed_ddl()
    assert not database.attempted
    assert all(item['sql'] not in maintenance.calls for item in schema.migration_contracts(ROOT))


def test_fixed_pair_and_ledger_share_one_creator_metadata_transaction():
    metadata, maintenance = inputs()
    executor = make(metadata, maintenance)
    executor.apply_fixed_091_092(schema.migration_contracts(ROOT))
    assert maintenance.transactions == 1
    assert maintenance.calls.index(metadata_sql()) < maintenance.calls.index(schema.migration_contracts(ROOT)[0]['sql'])
    assert [r['migration_version'] for r in maintenance.ledger][-2:] == ['091', '092']
    assert not any('set role' in command or 'create table if not exists public.phase9_shadow_migrations' in command for command in maintenance.calls)
    with pytest.raises(ValueError, match='retried'):
        executor.apply_fixed_091_092(schema.migration_contracts(ROOT))


def test_current_creator_drift_is_checked_before_sql_and_transaction_rolls_back():
    metadata, maintenance = inputs()
    executor = make(metadata, maintenance)
    maintenance.metadata = copy.deepcopy(metadata)
    maintenance.metadata['session']['current_user'] = 'other'
    with pytest.raises((ValueError, KeyError)):
        executor.apply_fixed_091_092(schema.migration_contracts(ROOT))
    assert not any(row['migration_version'] == '091' for row in maintenance.ledger)
    assert schema.migration_contracts(ROOT)[0]['sql'] not in maintenance.calls


def test_historical_broad_defaults_fail_closed_without_revoke():
    metadata, _ = inputs()
    metadata['creator_defaults'] = [dict(creator=10, object_type='r', entries=[
        dict(grantee=30, privilege='TRUNCATE', grantable=False)])]
    with pytest.raises(ValueError, match='exceed'):
        safe_creator_defaults(metadata)


def test_only_named_grants_removed_by_fixed_092_may_enter_create_phase():
    metadata, _ = inputs()
    metadata['creator_defaults'] = [dict(creator=10, object_type='r', entries=[
        dict(grantee=30, privilege='TRUNCATE', grantable=False)])]
    mapping = [dict(name=n, oid=str(i)) for n, i in
               [('anon', 30), ('authenticated', 31), ('service_role', 32)]]
    safe_creator_defaults(metadata, mapping)
    metadata['creator_defaults'][0]['entries'][0]['grantee'] = 999
    with pytest.raises(ValueError, match='exceed'):
        safe_creator_defaults(metadata, mapping)


def test_executor_resolves_nonmember_grantee_names_in_same_transaction():
    metadata, maintenance = inputs()
    assert not any(r['name'] == 'anon' for r in metadata['roles'])
    metadata['creator_defaults'] = [dict(creator=10, object_type='r', entries=[
        dict(grantee=30, privilege='TRUNCATE', grantable=False)])]
    executor = make(metadata, maintenance)
    executor.apply_fixed_091_092(schema.migration_contracts(ROOT))
    assert maintenance.transactions == 1
    assert maintenance.calls.index(metadata_sql()) < maintenance.calls.index(RECLAIMED_ROLE_SQL)
    assert maintenance.calls.index(RECLAIMED_ROLE_SQL) < maintenance.calls.index(schema.migration_contracts(ROOT)[0]['sql'])


def test_explicit_empty_default_acl_is_not_confused_with_missing_evidence():
    metadata, _ = inputs()
    metadata['creator_defaults'] = [dict(creator=10, object_type='r', acl='{}', entries=None)]
    safe_creator_defaults(metadata)
    del metadata['creator_defaults'][0]['acl']
    with pytest.raises(ValueError, match='incomplete'):
        safe_creator_defaults(metadata)


def test_nested_session_and_production_are_rejected():
    metadata, maintenance = inputs()
    executor = make(metadata, maintenance)
    maintenance.info.transaction_status = 2
    with pytest.raises(ValueError, match='nested'):
        executor.apply_fixed_091_092(schema.migration_contracts(ROOT))
    with pytest.raises(ValueError, match='production'):
        FixedContractDatabase(maintenance, Connection(metadata, []), root=ROOT,
                              scope='production', reviewed_metadata=metadata, owner=Owner(), release_io=IsolatedIO())


def test_existing_legacy_checksum_is_bound_exactly_without_ledger_rewrite():
    from phase9_shadow_gate import discover_migrations

    _, maintenance = inputs()
    migration = next(m for m in discover_migrations(ROOT) if m.version == '013')
    assert migration.compatible_sha256
    maintenance.ledger[0]['sha256'] = migration.compatible_sha256[0]
    bound = bind_existing_baseline(maintenance.ledger, ROOT)
    assert bound[0]['ledger_sha256'] == migration.compatible_sha256[0]
    schema.validate_ledger(maintenance.ledger, bound, applied=False)
    maintenance.ledger[0]['sha256'] = '0' * 64
    with pytest.raises(ValueError, match='existing catalog'):
        bind_existing_baseline(maintenance.ledger, ROOT)


def test_two_connections_to_same_wrong_or_production_target_are_rejected():
    metadata, maintenance = inputs()
    runtime = Connection(metadata, [])
    maintenance.info.host = runtime.info.host = 'production.example'
    with pytest.raises(ValueError, match='reviewed isolated'):
        FixedContractDatabase(maintenance, runtime, root=ROOT, scope='isolated-rehearsal',
                              reviewed_metadata=metadata, owner=Owner(), release_io=IsolatedIO())
    assert maintenance.calls == runtime.calls == []


def test_live_system_identifier_mismatch_stops_before_fixed_sql():
    metadata, maintenance = inputs()
    executor = make(metadata, maintenance)
    original = maintenance.execute
    def execute(sql, args=None):
        if sql == 'select system_identifier::text from pg_control_system()':
            return SimpleNamespace(fetchone=lambda: {'system_identifier': 'wrong'})
        return original(sql, args)
    maintenance.execute = execute
    with pytest.raises(ValueError, match='system identifier'):
        executor.apply_fixed_091_092(schema.migration_contracts(ROOT))
    assert metadata_sql() not in maintenance.calls
    assert not any(row['migration_version'] == '091' for row in maintenance.ledger)


def test_unrestricted_runtime_is_rejected_before_maintenance_write_transaction():
    metadata, maintenance = inputs()
    executor = make(metadata, maintenance)
    original = executor.runtime.execute
    def execute(sql, args=None):
        if sql.startswith('select current_user as role'):
            return SimpleNamespace(fetchone=lambda: dict(role='postgres', rolsuper=True, rolbypassrls=True))
        return original(sql, args)
    executor.runtime.execute = execute
    with pytest.raises(ValueError, match='runtime identity'):
        executor.apply_fixed_091_092(schema.migration_contracts(ROOT))
    assert maintenance.transactions == 0 and maintenance.calls == []


@pytest.mark.parametrize('drift', ['external_network', 'published_port', 'host_bind', 'container', 'daemon'])
def test_docker_isolation_binding_rejects_network_and_target_drift(drift):
    import json

    identity = dict(database='fixture', server_version='15.8', system_identifier='12345')
    actual = dict(Id='fixture-id', Image='fixture-image', State={'Running': True},
                  HostConfig={'PortBindings': {}, 'Binds': None},
                  NetworkSettings={'Networks': {'fixture': {'NetworkID': 'network-id', 'IPAddress': '172.25.0.2'}}})
    if drift == 'published_port':
        actual['HostConfig']['PortBindings'] = {'5432/tcp': [{'HostPort': '5432'}]}
    if drift == 'host_bind':
        actual['HostConfig']['Binds'] = ['/host:/data']
    if drift == 'container':
        actual['Id'] = 'different-id'
    io = SimpleNamespace(
        plan={'target_kind': 'isolated-local-rehearsal'},
        cfg={'scope': 'isolated-rehearsal', 'daemon_id': 'fixture-daemon',
             'database': {'container': 'costflow-2426-rehearsal-db'}},
        target_binding={'target': {'database': identity, 'containers': [dict(
            name='costflow-2426-rehearsal-db', container_id='fixture-id', image='fixture-image')]}},
        guard=lambda owner: owner.assert_owned(), inspect=lambda name: actual,
        backup=SimpleNamespace(read_database_identity=lambda: identity),
        docker=lambda *args: ('wrong-daemon' if drift == 'daemon' else 'fixture-daemon')
            if args[0] == 'info' else json.dumps([{'Internal': drift != 'external_network'}]))
    with pytest.raises(RuntimeError):
        LocalReleaseIO.contract_database_target(io, Owner())


@pytest.mark.parametrize('key,value',[('host','wrong'),('host',None),('database','wrong'),('port',5433)])
def test_normalized_host_query_still_rejects_every_actual_target_mismatch(key,value):
    metadata, maintenance = inputs()
    executor = make(metadata, maintenance)
    original = maintenance.execute
    def execute(sql,args=None):
        result = original(sql,args)
        if sql.startswith('select current_database() as database'):
            row = result.fetchone()
            row[key] = value
            return SimpleNamespace(fetchone=lambda:row)
        return result
    maintenance.execute = execute
    with pytest.raises(ValueError,match='Actual connection server'):
        executor.read_ledger()
    assert not any('alter table' in sql for sql in maintenance.calls)

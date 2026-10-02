"""Synthetic recovery offline guards and actual owned Admin TLS transport only.

No Docker, PostgreSQL, provider or restored-session acceptance in these tests.
"""
import copy
import json
import socket
import ssl
import sys
import time
from types import SimpleNamespace

import httpx
import pytest

from scripts import real_auth_recovery as recovery
from scripts import real_auth_rehearsal as contract
from scripts import real_auth_stack as runtime


@pytest.mark.parametrize('probe,diagnostic,approval', [
    (False, False, None), (False, False, 1), (False, False, 'true'),
    (True, False, True), (True, True, True),
])
def test_recovery_approval_before_tools(monkeypatch, tmp_path, probe, diagnostic, approval):
    def forbidden(*args, **kwargs):
        pytest.fail('unapproved recovery invoked an external tool')
    monkeypatch.setattr(runtime, 'verify_source', forbidden)
    monkeypatch.setattr(runtime, 'local_images', forbidden)
    with pytest.raises(contract.RehearsalBlocked, match='recovery:explicit_approval_required'):
        runtime.execute({'synthetic_restore_tls_approved': approval}, tmp_path/'evidence',
            compatibility_probe=probe, diagnose_kong_startup=diagnostic, synthetic_restore_tls=True)
    assert not (tmp_path/'evidence').exists()


@pytest.mark.parametrize('flags', [[], ['--compatibility-probe', '--run'],
                                   ['--diagnose-kong-startup', '--compatibility-probe', '--run']])
def test_cli_recovery_requires_explicit_full_run(monkeypatch, capsys, flags):
    monkeypatch.setattr(sys, 'argv', ['rehearsal', '--synthetic-restore-tls', *flags])
    assert contract.main() == 2
    assert json.loads(capsys.readouterr().out)['reason'] == 'recovery_explicit_full_run_required'


def synthetic_snapshot():
    return {'tables': [('public','cloud_sessions','postgres',None,True,False)],
            'rows': [('public','cloud_sessions',1,'private-row-hash')],
            'metadata': {'roles': [('service_role',False,False)], 'policies': ['synthetic-policy']},
            'migration': {'schema_sha256': 'schema-hash'}, 'ledger': [('086','file','sha')]}


@pytest.mark.parametrize('field', ['tables','rows','metadata','migration','ledger'])
def test_any_restored_snapshot_drift_stays_red(field):
    before = synthetic_snapshot()
    after = copy.deepcopy(before)
    after[field] = []
    with pytest.raises(contract.RehearsalBlocked, match='recovery:restored_snapshot_mismatch'):
        recovery.require_equal_snapshot(before, after)


def test_snapshot_proof_exports_no_private_row_or_policy_hash():
    proof = recovery.require_equal_snapshot(synthetic_snapshot(), synthetic_snapshot())
    assert proof['row_count'] == proof['table_count'] == proof['migration_count'] == 1
    assert 'private' not in json.dumps(proof) and 'synthetic-policy' not in json.dumps(proof)


@pytest.mark.parametrize('dsn', [
    'postgresql://postgres:private@127.0.0.1:12345/costflow_shadow?connect_timeout=5&host=production.invalid',
    'postgresql://postgres:private@127.0.0.1:12345/costflow_shadow?connect_timeout=5&hostaddr=192.0.2.1',
    'postgresql://postgres:private@127.0.0.1:12345/costflow_shadow?service=private',
    'postgresql://postgres:private@127.0.0.1:12345/costflow_shadow?connect_timeout=5&options=private',
    'postgresql://postgres:private@127.0.0.1:12345/other?connect_timeout=5',
    'postgresql://postgres:private@localhost:12345/costflow_shadow?connect_timeout=5',
    'postgresql://postgres:private@127.0.0.1:12346/costflow_shadow?connect_timeout=5',
    'postgresql://postgres:private@127.0.0.1:12345/costflow_shadow?connect_timeout=5#private',
])
def test_restore_rejects_routing_and_unowned_target_before_tools(monkeypatch, dsn):
    stack = SimpleNamespace(ports=[('postgres-relay',12345)])
    def forbidden(*args, **kwargs):
        pytest.fail('unsafe restore DSN reached SQL')
    import psycopg
    monkeypatch.setattr(psycopg,'connect',forbidden)
    with pytest.raises(contract.RehearsalBlocked,match='recovery:owned_database_required') as error:
        recovery.restore_database(stack,dsn)
    assert 'private' not in str(error.value)


def test_restore_accepts_only_generated_owned_dsn():
    recovery.require_owned_dsn(SimpleNamespace(ports=[('postgres-relay',12345)]),
        runtime.dsn(12345,'postgres','synthetic!password'))


def restore_double(monkeypatch, failure=None):
    """Record the real restore sequence; no SQL/Docker operation is executed."""
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    events = []
    state = {'swapped': False, 'snapshots': 0, 'hash_reads': 0}
    class Connection:
        def __init__(self, database):
            self.database = database
            self.started = False
            self.value = None
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def rollback(self):
            events.append('rollback_identity')
            self.started = False
        def execute(self, query, parameters=None):
            text = query if isinstance(query,str) else query.as_string()
            self.started = True
            events.append(text)
            if text.startswith('select current_database'):
                self.value = (self.database,'postgres','150009' if failure == 'version' else '150008')
            elif text.startswith('select oid'):
                self.value = (123 if self.database == recovery.SOURCE_DB and not state['swapped'] else
                              123 if failure == 'same_oid' else 456,)
            elif 'from pg_database where datname in' in text:
                self.value = (1 if failure == 'collision' else 0,)
            elif 'from pg_tables' in text:
                self.value = (1 if failure == 'nonempty' else 0,)
            elif 'from pg_stat_activity' in text:
                self.value = (1 if failure == 'clients' else 0,)
            elif text.startswith('alter database') and recovery.RESTORED_DB in text:
                state['swapped'] = True
            return self
        def fetchone(self):
            return self.value
    monkeypatch.setattr(psycopg,'connect',lambda dsn,**kw: Connection(conninfo_to_dict(dsn)['dbname']))
    def snapshot(connection):
        # Emulate PG's real rule: transaction isolation cannot follow a query.
        assert not connection.started, 'Isolation changed after first query'
        connection.started = True
        events.append('snapshot_'+connection.database)
        state['snapshots'] += 1
        result = synthetic_snapshot()
        if failure == 'snapshot' and state['snapshots'] == 2:
            result['rows'] = []
        return result
    monkeypatch.setattr(recovery,'database_snapshot',snapshot)
    monkeypatch.setattr(recovery,'owned_container',lambda stack,service: 'owned-'+service)
    def docker(*args):
        events.append(tuple(args))
        if args[0] == 'exec' and args[2] == 'sha256sum':
            state['hash_reads'] += 1
            digest = ('b' if failure == 'dump_changed' and state['hash_reads'] == 2 else 'a')*64
            return digest+'  '+args[-1]+'\n'
        if args[0] == 'exec' and args[2] == 'stat':
            return str(recovery.MAX_DUMP_BYTES+1 if failure == 'oversize' else 12345)+'\n'
        if args[0] == 'exec' and args[2] == 'pg_restore' and failure == 'restore':
            raise contract.RehearsalBlocked('docker:command_rejected')
        return ''
    stack = SimpleNamespace(run_id='1'*32,ports=[('postgres-relay',12345)],processes=[],sockets=[],
        set_stage=lambda stage: events.append(stage),verify_relays=lambda: events.append('verified_relays'),
        docker=docker,inspect=lambda *args: {'State': {'Running': events[-1][0] == 'start'}},
        require_container=lambda *args: None)
    return stack,events,state


def test_restore_quiesces_preserves_acl_checks_snapshot_then_swaps(monkeypatch):
    stack,events,state = restore_double(monkeypatch)
    proof = recovery.restore_database(stack,runtime.dsn(12345,'postgres','synthetic'))
    dump = next(event for event in events if isinstance(event,tuple) and 'pg_dump' in event)
    restore = next(event for event in events if isinstance(event,tuple) and 'pg_restore' in event)
    stops = [event for event in events if isinstance(event,tuple) and event[0] == 'stop']
    assert len(stops) == 2 and all(events.index(stop) < events.index('snapshot_costflow_shadow') for stop in stops)
    assert events.index('rollback_identity') < events.index('snapshot_costflow_shadow') < events.index(dump)
    assert events.index(dump) < events.index(restore) < events.index('snapshot_costflow_recovered')
    assert not {'--clean','--no-owner','--no-acl'} & set(restore)
    assert state['swapped'] and proof['owners_and_acls_preserved']
    assert proof['scope'].endswith('not_production_or_fresh_server')


@pytest.mark.parametrize('failure', ['version','collision','nonempty','same_oid','snapshot',
                                    'dump_changed','oversize','restore','clients'])
def test_failed_restore_never_activates_target(monkeypatch,failure):
    stack,events,state = restore_double(monkeypatch,failure)
    with pytest.raises(contract.RehearsalBlocked):
        recovery.restore_database(stack,runtime.dsn(12345,'postgres','synthetic'))
    assert not state['swapped']
    assert not any(isinstance(event,str) and event.startswith('alter database') for event in events)


@pytest.mark.parametrize('cleanup_complete',[True,False])
def test_recovery_failure_cleans_owner_and_never_accepts(monkeypatch,tmp_path,cleanup_complete):
    manifest = json.loads((runtime.ROOT/'docs/rehearsal/container-auth-qualified-20261002/full-manifest.json').read_text())
    manifest['synthetic_restore_tls_approved'] = True
    calls = []
    class Owner:
        run_id = 'offline-only'
        private = None
        def __init__(self, images):
            pass
        def snapshot(self):
            return {'scope':'offline lifecycle double'}
        def cleanup(self):
            calls.append('cleanup')
            return {'complete':cleanup_complete}
    async def failure(stack,manifest,**options):
        assert options['synthetic_restore_tls'] is True
        raise RuntimeError('postgresql://private-secret@private.invalid/db')
    monkeypatch.setattr(runtime,'verify_source',lambda manifest: {})
    monkeypatch.setattr(runtime,'local_images',lambda manifest: {})
    monkeypatch.setattr(runtime,'OwnedStack',Owner)
    monkeypatch.setattr(runtime,'exercise_stack',failure)
    receipt = runtime.execute(manifest,tmp_path/'evidence',synthetic_restore_tls=True)
    assert calls == ['cleanup']
    assert receipt['status'] == ('failed' if cleanup_complete else 'cleanup_incomplete')
    assert receipt['real_auth_accepted'] is receipt['synthetic_restore_tls_accepted'] is False
    assert receipt['failure'] == 'runtime:execution_failed'
    assert 'private' not in json.dumps(receipt)


def test_tls_requires_exact_owned_material(tmp_path):
    stack = runtime.OwnedStack({})
    unowned = tmp_path/'unowned.pem'
    unowned.write_text('not a certificate')
    with pytest.raises(contract.RehearsalBlocked, match='tls:owned_private_files'):
        stack.start_native('admin', {}, tls=(unowned, unowned))
    with pytest.raises(contract.RehearsalBlocked, match='tls:caller_configuration'):
        stack.start_native('admin', {'COSTFLOW_AUTH_TLS_KEY': str(unowned)})
    assert not stack.processes and not stack.sockets


@pytest.mark.skipif(sys.platform != 'linux', reason='Owned POSIX TLS lifecycle; no Windows acceptance')
def test_actual_owned_admin_tls_versions_denials_and_cleanup():
    stack = runtime.OwnedStack({})
    try:
        cert, key = recovery.tls_material(stack)
        assert cert.stat().st_mode & 0o777 == key.stat().st_mode & 0o777 == 0o600
        port = stack.start_native('admin', {}, tls=(cert,key))
        endpoint = f'https://127.0.0.1:{port}'
        with httpx.Client(verify=recovery.verified_context(cert), trust_env=False, timeout=1) as client:
            deadline = time.monotonic()+12
            while True:
                try:
                    response = client.get(endpoint+'/health')
                    break
                except httpx.HTTPError:
                    assert time.monotonic() < deadline, 'Owned Admin TLS startup failed'
                    time.sleep(0.1)
            assert response.status_code == 200 and response.json()['configured'] is False
        for version in (ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3):
            with httpx.Client(verify=recovery.verified_context(cert,version), trust_env=False, timeout=2) as client:
                assert client.get(endpoint+'/health').status_code == 200
            with socket.create_connection(('127.0.0.1',port),timeout=2) as sock:
                with recovery.verified_context(cert,version).wrap_socket(sock,server_hostname='127.0.0.1') as tls:
                    assert tls.version() == ('TLSv1.2' if version == ssl.TLSVersion.TLSv1_2 else 'TLSv1.3')
        recovery.tls_rejections(port,cert)
        process, created = stack.processes[-1]
        stack.stop_native(process,created)
        assert process.poll() is not None
    finally:
        cleanup = stack.cleanup()
    assert cleanup['complete'] and all(row['absent'] for row in cleanup['resources']['processes'])
    assert all(row['closed'] for row in cleanup['resources']['ports'])
    assert not cert.exists() and not key.exists() and not stack.private.exists()

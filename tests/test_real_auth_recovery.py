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

if sys.platform != "linux":
    pytest.skip("owned Docker auth recovery requires Linux signals and rlimits", allow_module_level=True)

from scripts import real_auth_recovery as recovery  # noqa: E402 -- Linux-only owner APIs
from scripts import real_auth_rehearsal as contract  # noqa: E402
from scripts import real_auth_stack as runtime  # noqa: E402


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
            'metadata': {'roles': [('service_role',False,False)], 'policies': [
                ('public','cloud_sessions','synthetic_policy','PERMISSIVE',['service_role'],'ALL','private-policy','private-check')]},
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


def column_snapshot(physical=(1,3), order=(1,2)):
    value = synthetic_snapshot()
    value['schema'] = [('column','auth.users.'+name,json.dumps({
        'position':position,'type':'text','not_null':False,'default':None,'acl':'',
        'identity':'','generated':''})) for name,position in zip(('id','email'),order,strict=True)]
    value['physical_columns'] = [('auth.users.'+name,position)
                                for name,position in zip(('id','email'),physical,strict=True)]
    return value


def test_only_physical_column_gaps_are_ignored():
    before,after = column_snapshot(),column_snapshot(physical=(1,2))
    proof = recovery.require_equal_snapshot(before,after)
    assert proof['physical_columns']['count'] == 1
    assert proof['physical_columns']['examples'] == [{'object':'auth.users.email','before':3,'after':2}]
    assert proof['schema_comparison'] == 'logical_surviving_column_order_all_other_fields_unchanged'


@pytest.mark.parametrize('field,value', [('position',1),('type','integer'),('default','private-secret'),
    ('not_null',True),('identity','a'),('generated','s'),('acl','private-grant')])
def test_surviving_column_contract_drift_remains_red_and_actionable(field,value):
    before,after = column_snapshot(),column_snapshot(physical=(1,2))
    payload = json.loads(after['schema'][1][2])
    payload[field] = value
    after['schema'][1] = ('column','auth.users.email',json.dumps(payload))
    with pytest.raises(recovery.SnapshotMismatch) as error:
        recovery.require_equal_snapshot(before,after)
    evidence = error.value.evidence
    changed = next(item for item in evidence['differences'] if item['component'] == 'schema')
    assert changed['object'] == 'auth.users.email' and changed['fields'] == [field]
    assert 'private' not in json.dumps(evidence)


def test_reordered_columns_fail_even_when_data_and_physical_numbers_match():
    with pytest.raises(recovery.SnapshotMismatch) as error:
        recovery.require_equal_snapshot(column_snapshot(order=(1,2)),column_snapshot(order=(2,1)))
    assert {item['object'] for item in error.value.evidence['differences']} == {'auth.users.id','auth.users.email'}


@pytest.mark.parametrize('kind,field', [('constraint','definition'),('function','definition'),
    ('policy','using'),('index','definition'),('relation','force_row_security'),('extension','version')])
def test_other_schema_contract_fields_are_never_normalized(kind,field):
    before,after = column_snapshot(),column_snapshot()
    before['schema'].append((kind,'public.fixture',json.dumps({field:'private-original'})))
    after['schema'].append((kind,'public.fixture',json.dumps({field:'private-changed'})))
    with pytest.raises(recovery.SnapshotMismatch) as error:
        recovery.require_equal_snapshot(before,after)
    assert any(item['kind'] == kind and item['fields'] == [field] for item in error.value.evidence['differences'])
    assert 'private' not in json.dumps(error.value.evidence)


def test_data_mismatch_reports_table_counts_and_valid_hashes_only():
    before,after = column_snapshot(),column_snapshot()
    before['rows'] = [('auth','users',1,'a'*64)]
    after['rows'] = [('auth','users',2,'b'*64)]
    with pytest.raises(recovery.SnapshotMismatch) as error:
        recovery.require_equal_snapshot(before,after)
    item = next(item for item in error.value.evidence['differences'] if item['component'] == 'rows')
    assert item == {'component':'rows','object':'auth.users','fields':['row_count','data_sha256'],
                    'before':{'row_count':1,'data_sha256':'a'*64},'after':{'row_count':2,'data_sha256':'b'*64}}


@pytest.mark.parametrize('category,old,new,field', [
    ('roles',('service_role',False,False),('service_role',False,True),'superuser'),
    ('default_acls',('postgres','public','r','private-before'),('postgres','public','r','private-after'),'acl'),
    ('sequences',('auth','counter','postgres','bigint',1,1,100,1,False,1,2),
                 ('auth','counter','postgres','bigint',1,1,100,1,False,1,3),'last_value'),
    ('functions',('public','probe','private_signature','postgres','private_acl','private-before'),
                 ('public','probe','private_signature','postgres','private_acl','private-after'),'definition'),
])
def test_metadata_reports_field_names_without_private_values(category,old,new,field):
    before,after = column_snapshot(),column_snapshot()
    before['metadata'][category]=[old]
    after['metadata'][category]=[new]
    with pytest.raises(recovery.SnapshotMismatch) as error:
        recovery.require_equal_snapshot(before,after)
    item = next(item for item in error.value.evidence['differences'] if item['component'] == 'metadata:'+category)
    assert item['fields'] == [field] and 'private' not in json.dumps(error.value.evidence)


def test_diagnostic_bounds_and_secret_looking_names_are_redacted():
    before,after = column_snapshot(),column_snapshot()
    before['schema'] = [('column','public.table.col_'+str(i),json.dumps({'default':'secret-original'})) for i in range(1000)]
    after['schema'] = [('column','public.table.col_'+str(i),json.dumps({'default':'secret-changed'})) for i in range(1000)]
    after['schema'].append(('function','public.'+'f'*48,json.dumps({'definition':'private DSN JWT secret'})))
    evidence = recovery.snapshot_differences(before,after)
    assert evidence['difference_count'] == 1001 and evidence['truncated']
    assert len(evidence['differences']) == recovery.MAX_DIFFERENCES
    assert len(json.dumps(evidence).encode()) < 32768
    for name in ('public.'+'f'*48,'rehearsal_'+'a'*32,'postgresql://secret@host/db','public.func(secret-signature)'):
        assert 'secret' not in recovery.safe_object(name)
    assert recovery.safe_object('public.'+'f'*48) == 'redacted_object'


def test_logical_sql_reuses_exact_migration_contract_with_one_position_change():
    from scripts.phase9_migration_rollback_reapply import SCHEMA_CONTRACT_SQL
    logical = recovery.logical_schema_sql()
    assert "'position', a.attnum" in SCHEMA_CONTRACT_SQL
    assert logical.replace("'position', row_number() over (partition by a.attrelid order by a.attnum)",
                           "'position', a.attnum") == SCHEMA_CONTRACT_SQL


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
@pytest.mark.parametrize('snapshot_failure',[True,False])
def test_recovery_failure_cleans_owner_and_never_accepts(monkeypatch,tmp_path,cleanup_complete,snapshot_failure):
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
        if snapshot_failure:
            after = column_snapshot(order=(2,1))
            raise recovery.SnapshotMismatch(column_snapshot(),after)
        raise RuntimeError('postgresql://private-secret@private.invalid/db')
    monkeypatch.setattr(runtime,'verify_source',lambda manifest: {})
    monkeypatch.setattr(runtime,'local_images',lambda manifest: {})
    monkeypatch.setattr(runtime,'OwnedStack',Owner)
    monkeypatch.setattr(runtime,'exercise_stack',failure)
    receipt = runtime.execute(manifest,tmp_path/'evidence',synthetic_restore_tls=True)
    assert calls == ['cleanup']
    assert receipt['status'] == ('failed' if cleanup_complete else 'cleanup_incomplete')
    assert receipt['real_auth_accepted'] is receipt['synthetic_restore_tls_accepted'] is False
    assert receipt['failure'] == ('recovery:restored_snapshot_mismatch' if snapshot_failure else 'runtime:execution_failed')
    if snapshot_failure:
        assert receipt['snapshot_mismatch']['differing_components'] == ['schema']
        assert json.loads((tmp_path/'evidence/result.json').read_text())['snapshot_mismatch'] == receipt['snapshot_mismatch']
    else:
        assert 'snapshot_mismatch' not in receipt
    assert 'postgresql://private:secret' not in json.dumps(receipt)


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


@pytest.mark.parametrize(
    "approval,flags",
    [
        (None, {}),
        (1, {}),
        ("true", {}),
        (True, {"compatibility_probe": True}),
        (True, {"synthetic_restore_tls": True}),
    ],
)
def test_fresh_approval_precedes_any_tools(monkeypatch, tmp_path, approval, flags):
    monkeypatch.setattr(
        runtime, "verify_source", lambda *args: pytest.fail("unapproved external access")
    )
    with pytest.raises(contract.RehearsalBlocked):
        runtime.execute(
            {"synthetic_fresh_cluster_approved": approval},
            tmp_path / "absent",
            synthetic_fresh_cluster=True,
            **flags,
        )
    assert not (tmp_path / "absent").exists()


@pytest.mark.parametrize(
    "flags", [[], ["--run", "--compatibility-probe"], ["--run", "--synthetic-restore-tls"]]
)
def test_fresh_cli_requires_exclusive_full_run(monkeypatch, capsys, flags):
    monkeypatch.setattr(sys, "argv", ["rehearsal", "--synthetic-fresh-cluster", *flags])
    assert contract.main() == 2
    assert (
        json.loads(capsys.readouterr().out)["reason"] == "fresh_cluster_explicit_full_run_required"
    )


@pytest.mark.parametrize(
    "component",
    [
        "roles",
        "memberships",
        "tablespaces",
        "parameter_acls",
        "replication_slots",
        "subscriptions",
        "database_settings",
        "databases",
        "database_security",
    ],
)
def test_unknown_globals_fail_closed(component):
    value = recovery.expected_globals(seeded=True)
    value[component].append(("unapproved-private-input",))
    with pytest.raises(contract.RehearsalBlocked, match="unknown_or_changed_globals") as error:
        recovery.require_globals(value, seeded=True)
    assert "private" not in str(error.value)


@pytest.mark.parametrize(
    "field,value",
    [
        (1, False),
        (2, True),
        (3, True),
        (4, True),
        (5, True),
        (6, True),
        (7, True),
        (8, 5),
        (9, "future"),
        (10, ["unsafe=setting"]),
    ],
)
def test_synthetic_role_attributes_are_exact(field, value):
    inventory = recovery.expected_globals(seeded=True)
    index = next(i for i, row in enumerate(inventory["roles"]) if row[0] == "authenticator")
    row = list(inventory["roles"][index])
    row[field] = value
    inventory["roles"][index] = tuple(row)
    with pytest.raises(contract.RehearsalBlocked):
        recovery.require_globals(inventory, seeded=True)


def fresh_restore_double(monkeypatch, failure=None):
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    events = []
    state = {
        "target_seeded": False,
        "source_running": True,
        "source_snapshot": False,
        "target_snapshot": False,
    }

    def connection(dsn, **kwargs):
        role = conninfo_to_dict(dsn).get("user")
        target = conninfo_to_dict(dsn)["port"] == "23456"

        class Connection:
            started = False
            value = None

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def rollback(self):
                self.started = False

            def execute(self, query, parameters=None):
                text = query if isinstance(query, str) else query.as_string()
                events.append(("target" if target else "source", text))
                self.started = True
                if "pg_control_system" in text:
                    self.value = (
                        recovery.SOURCE_DB,
                        "postgres",
                        "150008",
                        "100" if not target or failure == "same_cluster" else "200",
                    )
                elif text == "select current_user":
                    self.value = (role if failure != "login" else "wrong",)
                elif "select count(*) from pg_class" in text:
                    self.value = (int(failure == "nonempty"),)
                elif text.startswith("create role"):
                    state["target_seeded"] = True
                elif "from public.cloud_sessions" in text:
                    self.value = [("user", "session", target)]
                elif text.startswith("select"):
                    inventory = recovery.expected_globals(
                        seeded=not target or state["target_seeded"]
                    )
                    mappings = {
                        "roles": "from pg_roles order",
                        "memberships": "from pg_auth_members",
                        "tablespaces": "from pg_tablespace",
                        "parameter_acls": "from pg_parameter_acl",
                        "replication_slots": "from pg_replication_slots",
                        "subscriptions": "from pg_subscription",
                        "database_settings": "from pg_db_role_setting",
                        "databases": "select datname from pg_database",
                        "database_security": "select d.datname,r.rolname",
                    }
                    key = next(key for key, needle in mappings.items() if needle in text)
                    self.value = inventory[key]
                    if failure == "unknown_globals" and not target and key == "roles":
                        self.value.append(("unknown",))
                return self

            def fetchone(self):
                return self.value

            def fetchall(self):
                return self.value

        return Connection()

    monkeypatch.setattr(psycopg, "connect", connection)

    def snapshot(connection):
        assert not connection.started
        is_target = state["source_snapshot"]
        state["target_snapshot" if is_target else "source_snapshot"] = True
        events.append("target_snapshot" if is_target else "source_snapshot")
        result = synthetic_snapshot()
        if failure == "snapshot" and is_target:
            result["rows"] = []
        return result

    monkeypatch.setattr(recovery, "database_snapshot", snapshot)

    def docker(owner, *args):
        events.append((owner, *args))
        if args[0] == "stop":
            state["source_running"] = False
        if args[0] == "start":
            state["source_running"] = True
        if args[0] == "exec" and args[2] == "sha256sum":
            return "a" * 64 + "  " + args[-1]
        if args[0] == "exec" and args[2] == "stat" and args[4] == "%a":
            return "600"
        if args[0] == "exec" and args[2] == "stat":
            return str(recovery.MAX_DUMP_BYTES + 1 if failure == "oversize" else 100)
        if args[0] == "exec" and args[2] == "pg_restore" and failure == "restore":
            raise contract.RehearsalBlocked("docker:command_rejected")
        return ""

    def owner(name, port):
        return SimpleNamespace(
            run_id=name * 32,
            network="network-" + name,
            image_ids={"postgres": runtime.PG_ID},
            ports=[] if name == "b" else [("postgres-relay", port)],
            containers=[],
            processes=[],
            sockets=[],
            process_ports={},
            set_stage=lambda stage: events.append((name, stage)),
            verify_relays=lambda: events.append((name, "verified")),
            docker=lambda *args: docker(name, *args),
            inspect=lambda *args: {"State": {"Running": state["source_running"]}},
            require_container=lambda *args: None,
            create_network=lambda: events.append("target_network"),
            create=lambda *args: events.append("target_pg"),
            owned_loopback_port=lambda *args: port,
        )

    source, target = owner("a", 12345), owner("b", 23456)
    target.owned_loopback_port = lambda *args: (
        target.ports.append(("postgres-relay", 23456)) or 23456
    )
    monkeypatch.setattr(recovery, "owned_container", lambda stack, service: stack.run_id + service)

    def transfer(*args):
        events.append("transfer")
        if failure == "transfer":
            raise contract.RehearsalBlocked("fresh_cluster:target_dump_changed")
        return "/tmp/owned-target.dump"

    monkeypatch.setattr(recovery, "transfer_dump", transfer)

    def providers(*args):
        assert state["target_snapshot"]
        events.append("target_providers")
        return "http://127.0.0.1:34567"

    monkeypatch.setattr(runtime, "start_providers", providers)
    return source, target, events, state


def test_fresh_restore_requires_new_cluster_no_seed_and_snapshot_before_provider(monkeypatch):
    import asyncio

    source, target, events, state = fresh_restore_double(monkeypatch)
    receipt = {}
    dsn, gateway = asyncio.run(
        recovery.restore_fresh_cluster(
            source,
            target,
            {"images": {"postgres": {"digest": runtime.PG_DIGEST}}},
            {role: "a" * 48 for role in ("postgres", *recovery.FIXTURE_ROLES[:3])},
            "secret",
            "anon",
            "service",
            runtime.dsn(12345, "postgres", "a" * 48),
            receipt,
        )
    )
    assert ":23456/" in dsn and gateway == "http://127.0.0.1:34567"
    assert (
        events.index("source_snapshot")
        < events.index("transfer")
        < events.index("target_snapshot")
        < events.index("target_providers")
    )
    assert (
        state["source_running"]
        and receipt["source_system_identifier"] != receipt["target_system_identifier"]
    )
    assert (
        receipt["reconstructed_cluster_roles_match"]
        and receipt["three_way_dump_integrity_verified"]
    )
    sql = [event[1] for event in events if isinstance(event, tuple) and event[0] == "target"]
    assert len([q for q in sql if q.startswith("create role")]) == 6
    assert not any("pg_authid" in q or "rolpassword" in q or "alter database" in q for q in sql)
    assert "fresh_server" not in receipt["scope"] and "production_globals" in receipt["scope"]
    assert recovery.verify_fresh_revocation(
        target,
        dsn,
        source,
        runtime.dsn(12345, "postgres", "a" * 48),
        source_id="100",
        target_id="200",
    )["restored_session_revoked_and_source_cluster_session_still_active"]


@pytest.mark.parametrize(
    "failure",
    [
        "unknown_globals",
        "same_cluster",
        "nonempty",
        "login",
        "oversize",
        "transfer",
        "restore",
        "snapshot",
    ],
)
def test_fresh_restore_failure_never_starts_target_provider(monkeypatch, failure):
    import asyncio

    source, target, events, _ = fresh_restore_double(monkeypatch, failure)
    with pytest.raises(contract.RehearsalBlocked):
        asyncio.run(
            recovery.restore_fresh_cluster(
                source,
                target,
                {"images": {"postgres": {"digest": runtime.PG_DIGEST}}},
                {role: "a" * 48 for role in ("postgres", *recovery.FIXTURE_ROLES[:3])},
                "secret",
                "anon",
                "service",
                runtime.dsn(12345, "postgres", "a" * 48),
                {},
            )
        )
    assert "target_providers" not in events
    if failure in {"unknown_globals", "oversize"}:
        assert "target_network" not in events


@pytest.mark.parametrize("target_failure", [False, True])
@pytest.mark.parametrize("failure", ["foreign", "missing_proof"])
def test_two_owner_journal_and_independent_cleanup(monkeypatch, tmp_path, target_failure, failure):
    from contextlib import nullcontext

    manifest = json.loads(
        (
            runtime.ROOT / "docs/rehearsal/container-auth-qualified-20261002/full-manifest.json"
        ).read_text()
    )
    manifest["synthetic_fresh_cluster_approved"] = True
    owners = []
    cleaned = []

    class Owner:
        private = None
        files = []

        def __init__(self, ids):
            self.run_id = str(len(owners))
            self.network = "network-" + self.run_id
            owners.append(self)

        def snapshot(self):
            return {"run_id": self.run_id}

        def cleanup(self):
            cleaned.append(self.run_id)
            if self.run_id == "1" and target_failure:
                raise RuntimeError("private foreign diagnostic")
            return {"complete": True}

    async def exercise(*args, **kwargs):
        journal = json.loads((tmp_path / "evidence/owned-resources.json").read_text())
        assert journal["run_id"] == "0" and journal["fresh_cluster_target"]["run_id"] == "1"
        assert kwargs["fresh_target"] is owners[1]
        if failure == "missing_proof":
            return {"synthetic_recovery": {}}
        raise RuntimeError("postgresql://private:secret@foreign.invalid")

    monkeypatch.setattr(runtime, "verify_source", lambda *args: {})
    monkeypatch.setattr(runtime, "local_images", lambda *args: {})
    monkeypatch.setattr(recovery, "fresh_headroom", lambda: {})
    monkeypatch.setattr(runtime, "OwnedStack", Owner)
    monkeypatch.setattr(runtime, "exercise_stack", exercise)
    monkeypatch.setattr(runtime, "bounded_signals", lambda *args: nullcontext())
    monkeypatch.setattr(runtime.signal, "setitimer", lambda *args: None)
    receipt = runtime.execute(manifest, tmp_path / "evidence", synthetic_fresh_cluster=True)
    assert cleaned == ["1", "0"]
    assert receipt["real_auth_accepted"] is receipt["synthetic_fresh_cluster_accepted"] is False
    assert receipt["cleanup"]["complete"] is (not target_failure)
    assert "postgresql://private:secret" not in json.dumps(receipt)


def test_cgroup_parent_limit_overrides_host_headroom(monkeypatch, tmp_path):
    proc = tmp_path / "proc"
    group = tmp_path / "group"
    parent = group / "limited"
    leaf = parent / "task"
    (proc / "self").mkdir(parents=True)
    leaf.mkdir(parents=True)
    (proc / "self/cgroup").write_text("0::/limited/task\n")
    (proc / "self/mountinfo").write_text(f"1 0 0:1 / {group} rw - cgroup2 cgroup rw\n")
    for path, limit, usage in [(leaf, "max", 0), (parent, str(3 * 1024**3), 1024**3)]:
        (path / "memory.max").write_text(limit)
        (path / "memory.current").write_text(str(usage))
    (group / "cgroup.controllers").write_text("cpu memory pids")
    monkeypatch.setattr(
        runtime.psutil, "virtual_memory", lambda: SimpleNamespace(available=20 * 1024**3)
    )
    measured = recovery.memory_headroom(proc)
    assert measured["effective_available_bytes"] == 2 * 1024**3
    actual_measure = recovery.memory_headroom
    monkeypatch.setattr(recovery, "memory_headroom", lambda: measured)
    with pytest.raises(contract.RehearsalBlocked, match="insufficient_headroom"):
        recovery.fresh_headroom()
    (parent / "memory.current").unlink()
    with pytest.raises(contract.RehearsalBlocked, match="memory_controls_unverified"):
        actual_measure(proc)


@pytest.mark.parametrize("free,fd", [(512 * 1024**2, 256), (4 * 1024**3, 64)])
def test_fresh_disk_and_fd_bounds(monkeypatch, free, fd):
    monkeypatch.setattr(
        recovery, "memory_headroom", lambda: {"effective_available_bytes": 8 * 1024**3}
    )
    monkeypatch.setattr(recovery.shutil, "disk_usage", lambda *args: SimpleNamespace(free=free))
    monkeypatch.setattr(recovery.resource, "getrlimit", lambda *args: (fd, fd))
    monkeypatch.setattr(runtime.psutil, "Process", lambda: SimpleNamespace(num_fds=lambda: 10))
    with pytest.raises(contract.RehearsalBlocked, match="insufficient_headroom"):
        recovery.fresh_headroom()


def test_fresh_timer_preserves_earlier_alarm_and_elapsed(monkeypatch):
    import signal

    clocks = iter([100.0, 130.0])
    settings = []
    handlers = []
    monkeypatch.setattr(recovery.time, "monotonic", lambda: next(clocks))
    monkeypatch.setattr(signal, "getitimer", lambda *args: (150.0, 7.0))
    monkeypatch.setattr(signal, "setitimer", lambda *args: settings.append(args))
    monkeypatch.setattr(
        signal, "signal", lambda sig, handler: handlers.append((sig, handler)) or "previous"
    )
    monkeypatch.setattr(signal, "sigtimedwait", lambda *args: None)
    with recovery.fresh_signals(400.0):
        pass
    assert settings[0] == (signal.ITIMER_REAL, 150.0)
    assert settings[-1] == (signal.ITIMER_REAL, 120.0, 7.0)
    assert all(handler == "previous" for _, handler in handlers[-3:])


@pytest.mark.parametrize(
    "failure",
    [None, "host_hash", "target_hash", "source_hash", "oversize", "fast_child", "timeout", "spawn"],
)
def test_actual_bounded_binary_transfer_no_docker(monkeypatch, failure):
    import hashlib
    import subprocess

    source, target = runtime.OwnedStack({}), runtime.OwnedStack({})
    payload = b"private\x00synthetic\xffdump" * 100
    digest = hashlib.sha256(payload).hexdigest()
    actual_popen = subprocess.Popen
    actual_process = runtime.psutil.Process
    spawned = []
    captured = []

    def popen(command, **kwargs):
        assert command[:3] == ["docker", "--host", "unix:///var/run/docker.sock"]
        captured.append(command)
        if failure == "spawn":
            raise OSError("private foreign diagnostic")
        source_copy = "cat" in command
        if source_copy:
            body = (
                "import sys;sys.stdout.buffer.write("
                + repr(payload if failure != "host_hash" else b"changed")
                + ")"
            )
            if failure == "oversize":
                body = "import sys;sys.stdout.buffer.write(b'x'*8192)"
        else:
            body = "import sys;sys.stdin.buffer.read()"
        if failure == "timeout":
            body = "import time;time.sleep(20)"
        process = actual_popen([sys.executable, "-c", body], **kwargs)
        spawned.append(process)
        return process

    def docker(stack, *args):
        if args[2] == "sha256sum":
            return (
                (
                    "b" * 64
                    if failure == ("target_hash" if stack is target else "source_hash")
                    else digest
                )
                + "  "
                + args[-1]
            )
        if args[2] == "stat":
            return str(len(payload))
        return ""

    for stack in (source, target):
        stack.inspect = lambda *args, **kwargs: {"State": {"Running": True}}
        stack.require_container = lambda *args: None
        stack.docker = lambda *args, owner=stack: docker(owner, *args)
    target.command_timeout = lambda maximum=20: 0.1 if failure == "timeout" else 5
    if failure == "oversize":
        monkeypatch.setattr(recovery, "MAX_DUMP_BYTES", 4096)
    if failure == "fast_child":
        first = True

        def inspect_process(pid):
            nonlocal first
            if first:
                first = False
                raise runtime.psutil.NoSuchProcess(pid)
            return actual_process(pid)

        monkeypatch.setattr(runtime.psutil, "Process", inspect_process)
    monkeypatch.setattr(subprocess, "Popen", popen)
    try:
        if failure in {None, "fast_child"}:
            result = recovery.transfer_dump(
                source,
                target,
                "source-owned-id",
                "target-owned-id",
                "/tmp/source.dump",
                digest,
                len(payload),
            )
            assert result == "/tmp/costflow-" + target.run_id + ".dump"
            assert (
                target.files[0].read_bytes() == payload
                and target.files[0].stat().st_mode & 0o777 == 0o600
            )
        else:
            with pytest.raises((contract.RehearsalBlocked, OSError, subprocess.TimeoutExpired)):
                recovery.transfer_dump(
                    source,
                    target,
                    "source-owned-id",
                    "target-owned-id",
                    "/tmp/source.dump",
                    digest,
                    len(payload),
                )
        assert all(process.poll() is not None for process in spawned)
        assert len(target.processes) == len(spawned)
        assert all(
            payload.decode("utf8", errors="ignore") not in str(command) for command in captured
        )
    finally:
        cleanup = target.cleanup()
    assert cleanup["complete"] and all(row["absent"] for row in cleanup["resources"]["processes"])
    assert target.private is None or not target.private.exists()


def test_protocol_sql_reader_switches_to_verified_target(monkeypatch):
    import asyncio

    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    sql_ports = []

    class Connection:
        def __init__(self, dsn):
            self.port = int(conninfo_to_dict(dsn)["port"])

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, query, parameters=None):
            self.value = ("uuid",) if "data_type" in query else (0,)
            if query.startswith("select user_id::text,revoked_at"):
                sql_ports.append(self.port)
                self.value = ("user", self.port == 23456)
            return self

        def fetchone(self):
            return self.value

    monkeypatch.setattr(psycopg, "connect", Connection)

    class Client:
        def __init__(self, *args, **kwargs):
            self.base_url = httpx.URL(kwargs["base_url"])

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, *args, **kwargs):
            return SimpleNamespace(status_code=401)

    monkeypatch.setattr(runtime.httpx, "AsyncClient", Client)

    async def wait(client, path, **kwargs):
        return SimpleNamespace(
            status_code=200, json=lambda: [] if "/rest/" in path else {"configured": True}
        )

    monkeypatch.setattr(runtime, "wait_http", wait)

    class Owner:
        def __init__(self, name):
            self.name = name

        def set_stage(self, *args):
            pass

        def create_network(self):
            pass

        def create(self, *args):
            pass

        def owned_loopback_port(self, *args):
            return 12345

        def verify_relays(self):
            pass

        def start_native(self, *args):
            return 41234

    source, target = Owner("source"), Owner("target")
    monkeypatch.setattr(
        runtime,
        "database_seed",
        lambda port, passwords: runtime.dsn(port, "postgres", passwords["postgres"]),
    )
    monkeypatch.setattr(runtime, "start_providers", lambda *args: "http://127.0.0.1:31000")

    async def restore(*args):
        assert args[0] is source and args[1] is target and sql_ports == [12345]
        args[-1].update(source_system_identifier="100", target_system_identifier="200")
        return runtime.dsn(23456, "postgres", "a" * 48), "http://127.0.0.1:32000"

    async def recover(owner, **kwargs):
        assert owner is target and kwargs["database_restored"] is True
        assert (
            ":23456/" in kwargs["admin_dsn"]
            and ":23456/" in kwargs["business_env"]["BUSINESS_DB_DSN"]
        )
        assert (
            kwargs["business_env"]["SUPABASE_URL"]
            == kwargs["admin_env"]["SUPABASE_URL"]
            == "http://127.0.0.1:32000"
        )
        return Client(base_url="https://127.0.0.1:42000"), Client(
            base_url="https://127.0.0.1:42001"
        )

    monkeypatch.setattr(recovery, "restore_fresh_cluster", restore)
    monkeypatch.setattr(recovery, "recover_active_session", recover)
    monkeypatch.setattr(recovery, "verify_fresh_revocation", lambda *args, **kwargs: {})

    async def protocol(client, **kwargs):
        assert await kwargs["read_session"]("user", "session") == {
            "user_id": "user",
            "revoked": False,
        }
        await kwargs["on_active_session"]("user", SimpleNamespace(session_id="session"), "token")
        assert await kwargs["read_session"]("user", "session") == {
            "user_id": "user",
            "revoked": True,
        }
        return {"scope": "offline routing only"}

    monkeypatch.setattr(contract, "protocol", protocol)
    asyncio.run(
        runtime.exercise_stack(
            source, {"images": {"postgres": {"digest": runtime.PG_DIGEST}}}, compatibility_probe=False, fresh_target=target
        )
    )
    assert sql_ports == [12345, 23456]


@pytest.mark.parametrize("private_root", [False, True])
def test_hidden_cgroup_ancestors_block_preflight(monkeypatch, tmp_path, private_root):
    proc = tmp_path / "proc"
    base = tmp_path / "cgroup"
    (proc / "self").mkdir(parents=True)
    base.mkdir()
    (proc / "self/cgroup").write_text("0::/\n")
    root = "/tenant" if private_root else "/"
    (proc / "self/mountinfo").write_text(f"1 0 0:1 {root} {base} rw - cgroup2 cgroup rw\n")
    (base / "memory.max").write_text("max")
    (base / "memory.current").write_text("0")
    monkeypatch.setattr(
        runtime.psutil, "virtual_memory", lambda: SimpleNamespace(available=20 * 1024**3)
    )
    with pytest.raises(contract.RehearsalBlocked, match="hidden_memory_ancestors"):
        recovery.memory_headroom(proc)


def test_initial_v2_root_has_no_nonroot_memory_files(monkeypatch, tmp_path):
    proc = tmp_path / "proc"
    base = tmp_path / "cgroup"
    (proc / "self").mkdir(parents=True)
    base.mkdir()
    (proc / "self/cgroup").write_text("0::/\n")
    (proc / "self/mountinfo").write_text(f"1 0 0:1 / {base} rw - cgroup2 cgroup rw\n")
    (base / "cgroup.controllers").write_text("cpu memory pids")
    monkeypatch.setattr(
        runtime.psutil, "virtual_memory", lambda: SimpleNamespace(available=20 * 1024**3)
    )
    measured = recovery.memory_headroom(proc)
    assert measured["effective_available_bytes"] == 20 * 1024**3
    assert measured["bounded_cgroup_headrooms_bytes"] == []
    (base / "cgroup.controllers").unlink()
    with pytest.raises(contract.RehearsalBlocked, match="memory_controls_unverified"):
        recovery.memory_headroom(proc)


def test_v1_memory_view_does_not_claim_hidden_parent_headroom(tmp_path):
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "self/cgroup").write_text("2:memory:/\n")
    (proc / "self/mountinfo").write_text(
        "1 0 0:1 / /sys/fs/cgroup/memory rw - cgroup cgroup rw,memory\n"
    )
    with pytest.raises(contract.RehearsalBlocked, match="unsupported_memory_hierarchy"):
        recovery.memory_headroom(proc)

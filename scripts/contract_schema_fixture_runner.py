"""One combined owned fixture. Preparation only unless run(plan_path) is called.

No production target, image pull/build, host port/mount, delete or business replay.
The caller must obtain the coordinated resource window and independent review.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from backup_collector import BackupCollector
from contract_fixture_rpc import FixtureRPC, render_client
from contract_schema_executor import (
    BASELINE_ABSENT,
    LEDGER,
    RECLAIMED_ROLE_SQL,
    FixedContractDatabase,
)
from contract_schema_metadata import metadata_sql
from phase9_business_api_deploy import _source_contract_preparation
from release_io import FixedContractSchemaPhase, LocalReleaseIO

from business_api import source_contract_schema as schema

ROOT = Path(__file__).resolve().parents[1]
OWNER = 'contract-091092-acl-executor-20261112-r2'
NETWORK = 'costflow-contract-091092-internal-20261112-r2'
SUBNET = '10.254.92.0/28'
GATEWAY = '10.254.92.1'
DATABASE = 'contract_schema_fixture'
DB_NAME = 'costflow-2426-rehearsal-contract-db-20261112-r2'
CLIENT_NAME = 'costflow-2426-rehearsal-contract-client-20261112-r2-cont2'
DB_IMAGE = 'sha256:8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809'
CLIENT_IMAGE = 'sha256:7c19d591fc56f1eed9ba000f6d6f61bbff0abbbb6123bfcbb23f1eba5815612f'
OLD_092_SHA = 'c7ec0967e2b7cf2e2984278200ca02b6fddf422cad6bf2c7f57171154cfe252e'
SOURCES = ('scripts/contract_schema_fixture_runner.py', 'scripts/contract_fixture_rpc.py',
           'scripts/contract_schema_executor.py', 'scripts/contract_schema_metadata.py',
           'scripts/release_io.py', 'scripts/single_lock_release.py',
           'scripts/phase9_shadow_gate.py', 'scripts/phase9_business_api_deploy.py',
           'business_api/source_contract_schema.py', 'business_api/contract_maintenance_acl.py',
           'business_api/sql/091_source_contract_allocations.sql',
           'business_api/sql/092_source_contract_rebuilds.sql')


def source_hashes():
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in SOURCES}


def prepare_plan(directory, old_092, baseline):
    """Pure local files only. The caller supplies already verified old SQL."""
    if hashlib.sha256(old_092.encode()).hexdigest() != OLD_092_SHA:
        raise ValueError('Original 092 proof input changed')
    from contract_schema_executor import bind_existing_baseline

    bound = bind_existing_baseline(baseline, ROOT)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    (directory / 'old-092.sql').write_text(old_092, encoding='utf-8', newline='\n')
    plan = dict(owner=OWNER, network=NETWORK, subnet=SUBNET, gateway=GATEWAY, db_name=DB_NAME, client_name=CLIENT_NAME,
                db_image=DB_IMAGE, client_image=CLIENT_IMAGE, db_memory_bytes=512 * 1024**2,
                client_memory_bytes=256 * 1024**2, db_cpus=1, client_cpus=.5,
                timeout_seconds=180, execution_seconds=90, worker_cleanup_seconds=30,
                supervisor_cleanup_seconds=60, source_sha256=source_hashes(), baseline=bound,
                scope='pure synthetic fixture; baseline ledger seeded, not business migration proof')
    (directory / 'plan.json').write_text(json.dumps(plan, indent=2), encoding='utf-8')
    return plan


class OwnerLock:
    def __init__(self, path, expected_sources):
        import msvcrt

        self.handle = path.open('x+b')
        self.handle.write(b'1')
        self.handle.flush()
        self.handle.seek(0)
        msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
        self.pid = os.getpid()
        self.expected_sources = expected_sources
        self.deadline = time.monotonic() + 90

    def remaining(self, maximum=20):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Fixture execution budget exhausted")
        return min(maximum, remaining)

    def assert_owned(self):
        if self.handle.closed or self.pid != os.getpid() or time.monotonic() >= self.deadline:
            raise RuntimeError('Owned fixture lock or deadline lost')
        if source_hashes() != self.expected_sources:
            raise RuntimeError('Reviewed fixture source changed during execution')


class FixtureIO(LocalReleaseIO):
    """Actual inherited target guard, not synthetic target facts.

    Only the collector/target portion is instantiated. This is not a production
    deployment/recovery qualification and does not impersonate its Linux flock.
    """
    def __init__(self, owner, command, container, daemon, identity):
        self.owner, self.command = owner, command
        self.plan = {'target_kind': 'isolated-local-rehearsal'}
        self.cfg = dict(scope='isolated-rehearsal', daemon_id=daemon,
                        database=dict(container=DB_NAME, user='postgres', database=DATABASE))
        self.target_binding = {'target': {'database': identity, 'containers': [dict(
            name=DB_NAME, container_id=container['Id'], image=container['Image'])]}}
        self.backup = BackupCollector(dict(self.cfg['database'], timeout_seconds=15, statement_timeout_seconds=10))

    def guard(self, owner, seconds=0):
        if owner is not self.owner:
            raise RuntimeError('Wrong fixture owner')
        owner.assert_owned()

    def docker(self, *args):
        self.owner.assert_owned()
        return self.command(['docker', *args]).decode()


def allowed_sql(old):
    contracts = schema.migration_contracts(ROOT)
    return [old, *(m['sql'] for m in contracts), metadata_sql(), LEDGER, BASELINE_ABSENT, RECLAIMED_ROLE_SQL,
            schema.schema_readback_sql(), 'set transaction read only',
            "set local lock_timeout='2s'", "set local statement_timeout='30s'",
            "set local statement_timeout='10s'",
            'select current_database() as database,host(inet_server_addr()) as host,inet_server_port() as port',
            'select system_identifier::text from pg_control_system()',
            'select current_user as role,rolsuper,rolbypassrls from pg_roles where rolname=current_user',
            "select prosrc from pg_proc where oid=to_regprocedure('public.protect_source_contract_recovery()')",
            'insert into public.phase9_shadow_migrations (migration_version,filename,sha256) values (%s,%s,%s)']


def _run_worker(plan_path):
    """Explicit coordinated-window invocation only; never called on import."""
    plan_path = Path(plan_path).resolve()
    directory = plan_path.parent
    plan = json.loads(plan_path.read_bytes())
    if plan['owner'] != OWNER or plan['source_sha256'] != source_hashes():
        raise ValueError('Reviewed fixture sources changed')
    if (plan['network'], plan['db_name'], plan['client_name'], plan['db_image'], plan['client_image']) != (
            NETWORK, DB_NAME, CLIENT_NAME, DB_IMAGE, CLIENT_IMAGE):
        raise ValueError('Fixed fixture targets changed')
    if (plan['subnet'], plan['gateway']) != (SUBNET, GATEWAY):
        raise ValueError('Fixed internal IPAM changed')
    old = (directory / 'old-092.sql').read_text(encoding='utf-8')
    if hashlib.sha256(old.encode()).hexdigest() != OLD_092_SHA:
        raise ValueError('Original 092 input changed')
    if plan.get('reuse_cont1_trial'):
        verify_cont1_trial(plan['reuse_cont1_trial'])
    evidence = directory / 'execution'
    evidence.mkdir(exist_ok=False)
    owner = OwnerLock(evidence / 'owner.lock', plan['source_sha256'])
    created = []
    attempted_names = []
    rpc = process = None
    started = time.monotonic()
    stage = 'admission'

    def save(name, value):
        with (evidence / name).open('x', encoding='utf-8') as stream:
            json.dump(value, stream, indent=2)

    def command(argv, input=None, cleanup=False):
        if not cleanup:
            owner.assert_owned()
        result = subprocess.run(argv, input=input, capture_output=True, timeout=owner.remaining(20))
        if result.returncode:
            if argv[:3] == ['docker', 'network', 'create']:
                save('network-create-error.json', dict(exit_code=result.returncode,
                    stderr=result.stderr[:4096].decode('utf-8', errors='replace'), truncated=len(result.stderr)>4096))
            raise RuntimeError('Bounded fixture command failed')
        return result.stdout

    def inspect(cid):
        return json.loads(command(['docker', 'inspect', cid], cleanup=True))[0]

    try:
        for image in (DB_IMAGE, CLIENT_IMAGE):
            command(['docker', 'image', 'inspect', image])
        names = command(['docker', 'ps', '-a', '--format', '{{.Names}}']).decode().splitlines()
        networks = command(['docker', 'network', 'ls', '--format', '{{.Name}}']).decode().splitlines()
        if plan.get('resume_r2'):
            if CLIENT_NAME in names:
                raise RuntimeError('Continuation client already exists')
            db = plan['resume_r2']['container_id']
            actual = inspect(db)
            validate_retained_database(actual, plan['resume_r2'])
            network_id = plan['resume_r2']['network_id']
            network = json.loads(command(['docker', 'network', 'inspect', network_id]))[0]
            validate_network(network, network_id)
            save('network.json', network)
            attempted_names.append(DB_NAME)
        else:
            if DB_NAME in names or CLIENT_NAME in names or NETWORK in networks:
                raise RuntimeError('Fixture target already exists; do not reuse or delete')
            network_id = command(['docker', 'network', 'create', '--internal', '--subnet', SUBNET, '--gateway', GATEWAY, '--label', 'costflow.test.owner=' + OWNER,
                                  NETWORK]).decode().strip()
            network = json.loads(command(['docker', 'network', 'inspect', network_id]))[0]
            validate_network(network, network_id)
            save('network.json', network)
            stage = 'create_database'
            attempted_names.append(DB_NAME)
            db = command(['docker', 'create', '--pull', 'never', '--name', DB_NAME, '--network', NETWORK,
                          '--label', 'costflow.test.owner=' + OWNER, '--memory', '512m', '--memory-swap', '512m',
                          '--cpus', '1', '--pids-limit', '128', '-e', 'POSTGRES_HOST_AUTH_METHOD=trust',
                          '-e', 'POSTGRES_DB=' + DATABASE, DB_IMAGE, 'postgres', '-c', 'listen_addresses=*',
                          '-c', 'shared_buffers=64MB', '-c', 'max_connections=12', '-c', 'max_worker_processes=0',
                          '-c', 'max_parallel_workers=0']).decode().strip()
        created.append(db)
        command(['docker', 'start', db])
        for _ in range(30):
            owner.assert_owned()
            ready = subprocess.run(['docker', 'exec', db, 'pg_isready', '-U', 'postgres'], capture_output=True, timeout=owner.remaining(5))
            if ready.returncode == 0:
                break
            time.sleep(.2)
        else:
            raise RuntimeError('Fixture database not ready')
        if plan.get('resume_r2'):
            stage = 'retained_baseline_readback'
            readback = command(['docker', 'exec', '-i', db, 'psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1',
                               '-U', 'postgres', '-d', DATABASE], retained_baseline_sql().encode())
            observed = json.loads(readback)
            validate_retained_baseline(observed, plan)
            save('retained-baseline.json', observed)
        else:
            setup = """create role costflow_business login nosuperuser nobypassrls;
                create role anon nologin; create role authenticated nologin;
                create role service_role nologin bypassrls;
                alter default privileges for role postgres in schema public grant all on tables to anon,authenticated,service_role;
                create table business_flow_projection_leaf_rows(fixture_id text primary key);
                create table business_contract_attribution_rows(fixture_id text primary key);
                create table phase9_shadow_migrations(migration_version text primary key,filename text not null,sha256 text not null);
            """
            # Pure synthetic ledger identities, never a replay of baseline business SQL.
            for row in plan['baseline']:
                if any("'" in row[key] for key in ('version', 'filename', 'ledger_sha256')):
                    raise ValueError('Unexpected fixture ledger character')
                setup += (f"insert into phase9_shadow_migrations values ('{row['version']}',"
                          f"'{row['filename']}','{row['ledger_sha256']}');\n")
            command(['docker', 'exec', '-i', db, 'psql', '-X', '-qAt', '-v', 'ON_ERROR_STOP=1', '-U', 'postgres',
                     '-d', DATABASE], setup.encode())
        actual = inspect(db)
        host = actual['NetworkSettings']['Networks'][NETWORK]['IPAddress']
        collector = BackupCollector(dict(container=DB_NAME, user='postgres', database=DATABASE,
                                         timeout_seconds=15, statement_timeout_seconds=10))
        identity = collector.read_database_identity()
        daemon = command(['docker', 'info', '--format', '{{.ID}}']).decode().strip()
        release_io = FixtureIO(owner, command, actual, daemon, identity)
        target = release_io.contract_database_target(owner)
        save('target.json', dict(target=target, container=actual, scope=plan['scope']))
        client_source = render_client(allowed_sql(old), [[v, n, h] for v, n, h in schema.MIGRATIONS])
        client_path = evidence / 'client.py'
        client_path.write_text(client_source, encoding='utf-8', newline='\n')
        stage = 'create_client'
        attempted_names.append(CLIENT_NAME)
        client = command(['docker', 'create', '-i', '--pull', 'never', '--name', CLIENT_NAME, '--network', NETWORK,
                          '--label', 'costflow.test.owner=' + OWNER, '--memory', '256m', '--memory-swap', '256m',
                          '--cpus', '.5', '--pids-limit', '64', '--read-only', '--user', '65534:65534',
                          '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--tmpfs', '/tmp:rw,nosuid,nodev,size=16m',
                          '--entrypoint', 'python', CLIENT_IMAGE, '-B', '-u', '-c', client_source, host, DATABASE]).decode().strip()
        created.append(client)
        with (evidence / 'client-stderr').open('xb') as stderr:
            process = subprocess.Popen(['docker', 'start', '-ai', client], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=stderr, text=True, encoding='utf-8')
            save('process.json', dict(parent_pid=os.getpid(), child_pid=process.pid, container_id=client))
            rpc = FixtureRPC(process, remaining=owner.remaining)
            stage = 'actual_connections_and_wrong_target'
            maintenance, runtime = rpc.connection('maintenance'), rpc.connection('runtime')
            with maintenance.transaction():
                maintenance.execute('set transaction read only')
                before = maintenance.execute(metadata_sql()).fetchone()['json_build_object']
            save('metadata-before.json', before)
            rpc.request('maintenance', 'open_wrong_database')
            try:
                FixedContractDatabase(rpc.connection('wrong_maintenance'), rpc.connection('wrong_runtime'),
                    root=ROOT, scope='isolated-rehearsal', reviewed_metadata=before, owner=owner, release_io=release_io)
            except ValueError as exc:
                if 'reviewed isolated' not in str(exc):
                    raise
            else:
                raise AssertionError('Actual same-wrong-database pair was accepted')

            if plan.get('reuse_cont1_trial'):
                save('reused-trial.json', verify_cont1_trial(plan['reuse_cont1_trial']))
            else:
                class ExpectedTrialRollback(Exception):
                    pass

                stage = 'original_092_rollback_trial'
                try:
                    with maintenance.transaction():
                        maintenance.execute(schema.migration_contracts(ROOT)[0]['sql'])
                        maintenance.execute(old)
                        checks = maintenance.execute(schema.schema_readback_sql()).fetchone()
                        failed = {name for name, value in checks.items() if value is not True}
                        save('old-092-rejected.json', dict(checks=checks, sql_sha256=OLD_092_SHA))
                        if failed != {'restricted_role', 'journal_runtime_rls_active', 'journal_table_acl'}:
                            raise AssertionError('Old default ACL failure attribution differs')
                        raise ExpectedTrialRollback()
                except ExpectedTrialRollback:
                    pass
            database = FixedContractDatabase(maintenance, runtime, root=ROOT, scope='isolated-rehearsal',
                                              reviewed_metadata=before, owner=owner, release_io=release_io)
            phase = FixedContractSchemaPhase(_source_contract_preparation(), database, root=ROOT, scope='isolated-rehearsal')
            stage = 'new_091_092_executor_once'
            phase.apply(owner)
            if phase.progress.state != 'additive_schema_verified':
                raise AssertionError('Concrete executor did not prove additive schema')
            result = database.read_runtime_schema()
            save('runtime-schema.json', result)
            with maintenance.transaction():
                maintenance.execute('set transaction read only')
                after = maintenance.execute(metadata_sql()).fetchone()['json_build_object']
            if before['creator_defaults'] != after['creator_defaults']:
                raise AssertionError('Fixture default ACL changed during migration')
            save('metadata-after.json', after)
            save('rpc-trace.json', rpc.trace)
            save('qualification.json', dict(passed=True, source_sha256=source_hashes(),
                source_scope=plan['scope'], state=phase.progress.state, production_qualified=False))
            rpc.request('maintenance', 'close')
            process.wait(timeout=owner.remaining(10))
            if process.returncode != 0:
                raise RuntimeError('Client did not exit successfully')
    except BaseException as exc:
        save('failure.json', dict(stage=stage, error_type=type(exc).__name__, automatic_retry=False))
        raise
    finally:
        try:
            stops = stop_owned(attempted_names, created, time.monotonic() + 30, directory / "stop-intents")
            save('stopped-retained.json', stops)
            if rpc is not None and not (evidence / 'rpc-trace.json').exists():
                save('rpc-trace.json', rpc.trace)
            save('timing.json', dict(elapsed_seconds=time.monotonic() - started, resources_deleted=False))
            if not stops['confirmed']:
                raise RuntimeError('Owned fixture stopping is unconfirmed')
        finally:
            owner.handle.close()


def stop_owned(names, known_cids, deadline, intent_directory):
    """Independent per-target cleanup; no delete, broad enumeration, or retry.

    A stopped container is only observed, never stopped again. An absent target
    is accepted only with Docker's specific not-found response, not daemon error.
    Every failure is retained and does not prevent checking the other target.
    """
    intent_directory = Path(intent_directory)
    intent_directory.mkdir(exist_ok=True)
    records = []
    for name in reversed(list(names)):
        record = dict(name=name, confirmed=False)
        records.append(record)
        target_deadline = min(deadline, time.monotonic() + 25)
        def call(argv, cap, target_deadline=target_deadline):
            remaining = min(cap, target_deadline - time.monotonic())
            if remaining <= 0:
                raise TimeoutError('Owned target cleanup budget exhausted')
            return subprocess.run(argv, capture_output=True, timeout=remaining)
        try:
            probe = call(['docker', 'inspect', name], 4)
            if probe.returncode:
                if b'no such object:' in probe.stderr.lower() and name.encode() in probe.stderr:
                    record.update(confirmed=True, absent=True)
                    continue
                raise RuntimeError('Target inspection failed')
            actual = json.loads(probe.stdout)[0]
            cid = actual['Id']
            if (actual['Config']['Labels'].get('costflow.test.owner') != OWNER
                    or actual['Name'] != '/' + name):
                raise RuntimeError('Target ownership mismatch')
            if known_cids and cid not in known_cids:
                # Response-lost create may have no returned CID; exact fresh name
                # plus unique owner is the authorized reconciliation identity.
                record['reconciled_create_response'] = True
            record['id'] = cid
            if actual['State']['Running']:
                intent = intent_directory / (hashlib.sha256(cid.encode()).hexdigest() + '.json')
                try:
                    # Exclusive creation is the cross-process claim. Even an
                    # empty/partial file after worker termination forbids replay.
                    with intent.open('xb') as stream:
                        stream.write(json.dumps(dict(id=cid, name=name, owner=OWNER,
                            pid=os.getpid(), action='stop', outcome='unknown')).encode())
                        stream.flush()
                        os.fsync(stream.fileno())
                except FileExistsError:
                    record['stop_previously_claimed'] = True
                else:
                    try:
                        stopped = call(['docker', 'stop', '--time', '5', cid], 10)
                        record['stop_exit_code'] = stopped.returncode
                    except BaseException as exc:
                        record['stop_error_type'] = type(exc).__name__
                # Even a failed/unknown stop must be read back, never replayed.
            probe = call(['docker', 'inspect', cid], 4)
            if probe.returncode:
                raise RuntimeError('Stop readback failed')
            after = json.loads(probe.stdout)[0]
            record.update(state=after['State'], image=after['Image'], host_config=after['HostConfig'])
            record['confirmed'] = (after['Id'] == cid and not after['State']['Running']
                                   and after['State']['Pid'] == 0)
        except BaseException as exc:
            record['error_type'] = type(exc).__name__
    return dict(confirmed=all(r['confirmed'] for r in records), targets=records, resources_deleted=False)


def verify_cont1_trial(binding):
    expected = {
        'old-092-rejected.json':'034c862d54e4fb8eb71b44f24dbea0b5f3ecc3844dfe49e3ddb731c4bfc02a44',
        'rpc-trace.json':'81ff1dabb3f98b84d2a6708f252deb22e8232cdefdf30815462789eb7966c2d2',
        'retained-baseline.json':'c4dcb95ed088ce61b8e12863651d29aa01becaf754bf1cfc6f028d6ca066405d',
        'stopped-retained.json':'9e2b01637b7ffc223fe72375cb4b7b42a2923d965d0a6221ba92e9f2a002a58b'}
    if binding['sha256'] != expected:
        raise ValueError('Fixed prior trial receipts changed')
    directory = Path(binding['directory'])
    for name, digest in expected.items():
        if hashlib.sha256((directory / name).read_bytes()).hexdigest() != digest:
            raise ValueError('Prior trial receipt bytes changed')
    old = json.loads((directory/'old-092-rejected.json').read_bytes())
    if old['sql_sha256'] != OLD_092_SHA:
        raise ValueError('Prior trial SQL differs')
    return dict(directory=str(directory), sha256=expected, old_sql_sha256=OLD_092_SHA,
                reused=True, trial_reexecuted=False)


def validate_retained_database(actual, bound):
    if bound != dict(container_id='d0a82edb3d3831f146b31526de924f9e766575058eb4edc7e74f6571a20ef45a',
                     network_id='7234495f828579f5477a5fc32d27264d06162f43b715181ff0d7cb89fc16ecc0',
                     system_identifier='7707095087916482601'):
        raise ValueError('Only the retained r2 fixture may continue')
    if (actual['Id'] != bound['container_id'] or actual['Name'] != '/' + DB_NAME
            or actual['Image'] != DB_IMAGE or actual['State']['Running'] or actual['State']['Pid'] != 0
            or actual['Config']['Labels'].get('costflow.test.owner') != OWNER
            or actual['HostConfig']['Memory'] != 512*1024**2
            or actual['HostConfig']['NanoCpus'] != 1000000000
            or actual['HostConfig']['Binds'] or actual['HostConfig']['PortBindings']
            or set(actual['NetworkSettings']['Networks']) != {NETWORK}
            or actual['NetworkSettings']['Networks'][NETWORK]['NetworkID'] != bound['network_id']):
        raise ValueError('Retained database identity or isolation differs')


def retained_baseline_sql():
    return """BEGIN READ ONLY; SET LOCAL statement_timeout='5s';
    SELECT json_build_object(
      'system_identifier',(select system_identifier::text from pg_control_system()),
      'ledger',(select json_agg(x order by migration_version) from phase9_shadow_migrations x),
      'journal_absent',to_regclass('public.business_source_contract_rebuilds') is null,
      'leaf_empty',not exists(select 1 from business_flow_projection_leaf_rows),
      'attribution_empty',not exists(select 1 from business_contract_attribution_rows),
      'columns',(select json_agg(table_name||'.'||column_name order by table_name,column_name)
        from information_schema.columns where table_schema='public' and table_name in
        ('business_flow_projection_leaf_rows','business_contract_attribution_rows')));
    ROLLBACK;"""


def validate_retained_baseline(observed, plan):
    expected = [dict(migration_version=x['version'],filename=x['filename'],sha256=x['ledger_sha256'])
                for x in plan['baseline']]
    if (observed['system_identifier'] != plan['resume_r2']['system_identifier']
            or observed['ledger'] != expected or observed['journal_absent'] is not True
            or observed['leaf_empty'] is not True or observed['attribution_empty'] is not True
            or observed['columns'] != ['business_contract_attribution_rows.fixture_id',
                                       'business_flow_projection_leaf_rows.fixture_id']):
        raise ValueError('Retained baseline is not the exact unmodified synthetic fixture')


def validate_network(network, network_id):
    if (network['Id'] != network_id or network['Name'] != NETWORK
            or network['Internal'] is not True or network['Driver'] != 'bridge'
            or network['Labels'].get('costflow.test.owner') != OWNER
            or network['IPAM']['Config'] != [{'Subnet': SUBNET, 'Gateway': GATEWAY}]):
        raise ValueError('Fixed internal network identity or IPAM differs')


def run(plan_path):
    """Hard outer worker bound plus independent owned Docker stop/readback.

    90s execution + <=30s worker cleanup; outer waits at most 120s, then kills
    only its own process tree if needed. Remaining 60s is reserved for that
    termination and independent Docker cleanup. Daemon unavailability is an
    explicit unconfirmed failure, never a claim that resources were stopped.
    """
    plan_path = Path(plan_path).resolve()
    plan = json.loads(plan_path.read_bytes())
    if plan['source_sha256'] != source_hashes() or plan['owner'] != OWNER:
        raise ValueError('Reviewed supervisor inputs changed')
    directory = plan_path.parent / 'supervision'
    directory.mkdir(exist_ok=False)
    # Worker admission also rejects existing targets. Supervisor must not stop
    # pre-existing targets even if worker admission never reached that check.
    probe = subprocess.run(['docker', 'ps', '-a', '--format', '{{.Names}}'], capture_output=True, timeout=5)
    if probe.returncode or set(probe.stdout.decode().splitlines()) & ({CLIENT_NAME} if plan.get('resume_r2') else {DB_NAME, CLIENT_NAME}):
        raise RuntimeError('Cannot admit fresh owned fixture targets')
    started = time.monotonic()
    deadline = started + 180
    process = None
    report = dict(passed=False, automatic_retry=False)
    try:
        with (directory / 'stdout').open('xb') as out, (directory / 'stderr').open('xb') as err:
            code = "import sys;sys.path.insert(0,sys.argv[1]);from contract_schema_fixture_runner import _run_worker;_run_worker(sys.argv[2])"
            process = subprocess.Popen([sys.executable, '-B', '-c', code, str(ROOT / 'scripts'), str(plan_path)],
                                       cwd=ROOT, stdout=out, stderr=err)
            report['worker_pid'] = process.pid
            try:
                report['worker_exit_code'] = process.wait(timeout=120)
            except subprocess.TimeoutExpired:
                report['worker_timed_out'] = True
                # Windows exact child process tree only; no name-based kill.
                killed = subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                                        capture_output=True, timeout=5)
                report['tree_termination_exit_code'] = killed.returncode
                process.wait(timeout=3)
    except BaseException as exc:
        report['error_type'] = type(exc).__name__
    finally:
        report['cleanup'] = stop_owned([DB_NAME, CLIENT_NAME], [], deadline, plan_path.parent / "stop-intents")
        report['elapsed_seconds'] = time.monotonic() - started
        report['worker_gone'] = process is None or process.poll() is not None
        report['passed'] = (report.get('worker_exit_code') == 0 and report['worker_gone']
                            and report['cleanup']['confirmed'] and report['elapsed_seconds'] <= 180)
        (directory / 'result.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    if not report['passed']:
        raise RuntimeError('Combined fixture failed or termination is unconfirmed')
    return report

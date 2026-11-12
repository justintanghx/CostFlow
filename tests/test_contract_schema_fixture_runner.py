"""Plan/renderer only. No resource creation or database invocation."""
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from contract_fixture_rpc import render_client  # noqa: E402
from contract_schema_fixture_runner import (  # noqa: E402
    CLIENT_IMAGE,
    DB_IMAGE,
    OLD_092_SHA,
    allowed_sql,
    prepare_plan,
)
from phase9_business_api_deploy import _source_contract_preparation  # noqa: E402

from business_api import source_contract_schema as schema  # noqa: E402


def test_prepare_complete_combined_fixture_without_running_any_process(tmp_path, monkeypatch):
    import subprocess

    def forbidden(*args, **kwargs):
        raise AssertionError('preparation must never execute a process')
    monkeypatch.setattr(subprocess, 'run', forbidden)
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    new = schema.migration_contracts(ROOT)[1]['sql']
    old = new.replace('revoke all on public.business_source_contract_rebuilds from anon, authenticated, service_role;\n', '')
    assert hashlib.sha256(old.encode()).hexdigest() == OLD_092_SHA
    baseline = [dict(migration_version=r['version'], filename=r['filename'], sha256=r['ledger_sha256'])
                for r in _source_contract_preparation()['baseline']]
    plan = prepare_plan(tmp_path / 'prepared', old, baseline)
    assert plan['db_image'] == DB_IMAGE and plan['client_image'] == CLIENT_IMAGE
    assert plan['db_memory_bytes'] + plan['client_memory_bytes'] == 768 * 1024**2
    assert plan['timeout_seconds'] == 180
    assert json.loads((tmp_path / 'prepared/plan.json').read_text())['owner'] == plan['owner']
    client = render_client(allowed_sql(old), [[v, n, h] for v, n, h in schema.MIGRATIONS])
    compile(client, '<fixture-client>', 'exec')


def test_client_stdin_and_outer_deadline_are_wired():
    import inspect

    import contract_schema_fixture_runner as runner
    source = inspect.getsource(runner._run_worker)
    assert "client = command(['docker', 'create', '-i'" in source
    assert 'FixtureRPC(process, remaining=owner.remaining)' in source
    assert 'finally:\n            owner.handle.close()' in source
    assert 'process.wait(timeout=120)' in inspect.getsource(runner.run)


def test_cleanup_continues_after_first_inspect_timeout(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace

    import contract_schema_fixture_runner as runner
    calls = []
    def fake(argv, **kwargs):
        calls.append(argv)
        if argv[-1] == runner.CLIENT_NAME:
            raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
        return SimpleNamespace(returncode=1, stdout=b'', stderr=b'Error: No such object: ' + argv[-1].encode())
    monkeypatch.setattr(subprocess, 'run', fake)
    result = runner.stop_owned([runner.DB_NAME, runner.CLIENT_NAME], [], runner.time.monotonic()+30, tmp_path / "intents")
    assert not result['confirmed']
    assert result['targets'][0]['error_type'] == 'TimeoutExpired'
    assert result['targets'][1]['absent']
    assert len(calls) == 2


def test_cleanup_unknown_stop_reads_back_and_still_checks_other_target(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace

    import contract_schema_fixture_runner as runner
    calls = []
    def fake(argv, **kwargs):
        calls.append(argv)
        if argv[1] == 'stop':
            raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
        name = argv[-1]
        if name == runner.DB_NAME:
            return SimpleNamespace(returncode=1, stdout=b'', stderr=b'No such object: '+name.encode())
        item = dict(Id='owned-cid', Name='/'+runner.CLIENT_NAME,
                    Config={'Labels': {'costflow.test.owner': runner.OWNER}},
                    State=dict(Running=name != 'owned-cid', Pid=0 if name == 'owned-cid' else 42),
                    Image=runner.CLIENT_IMAGE, HostConfig={})
        return SimpleNamespace(returncode=0, stdout=json.dumps([item]).encode(), stderr=b'')
    monkeypatch.setattr(subprocess, 'run', fake)
    result = runner.stop_owned([runner.DB_NAME, runner.CLIENT_NAME], [], runner.time.monotonic()+30, tmp_path / "intents")
    assert result['confirmed']  # Exact readback proves stop despite lost reply.
    assert result['targets'][0]['stop_error_type'] == 'TimeoutExpired'
    assert [c[1] for c in calls].count('stop') == 1
    assert calls[-1][-1] == runner.DB_NAME


def test_cleanup_owner_mismatch_never_stops(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace

    import contract_schema_fixture_runner as runner
    calls = []
    def fake(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=json.dumps([dict(Id='not-ours', Name='/'+runner.DB_NAME,
            Config={'Labels': {'costflow.test.owner': 'another-owner'}})]).encode())
    monkeypatch.setattr(subprocess, 'run', fake)
    result = runner.stop_owned([runner.DB_NAME], [], runner.time.monotonic()+30, tmp_path / "intents")
    assert not result['confirmed'] and len(calls) == 1


def test_outer_timeout_terminates_only_worker_tree_then_stops_owned(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace

    import contract_schema_fixture_runner as runner
    import pytest
    plan = tmp_path / 'plan.json'
    plan.write_text(json.dumps(dict(owner=runner.OWNER, source_sha256=runner.source_hashes())))
    calls = []
    class Worker:
        pid = 987654
        returncode = None
        def wait(self, timeout):
            calls.append(('wait', timeout))
            if timeout == 120:
                raise subprocess.TimeoutExpired('worker', timeout)
            self.returncode = 1
            return 1
        def poll(self):
            return self.returncode
    def command(argv, **kwargs):
        calls.append(tuple(argv))
        return SimpleNamespace(returncode=0, stdout=b'')
    def cleanup(names, cids, deadline, intent_directory):
        calls.append(('cleanup', tuple(names)))
        return dict(confirmed=True, targets=[])
    monkeypatch.setattr(subprocess, 'run', command)
    monkeypatch.setattr(subprocess, 'Popen', lambda *a, **k: Worker())
    monkeypatch.setattr(runner, 'stop_owned', cleanup)
    with pytest.raises(RuntimeError, match='failed'):
        runner.run(plan)
    assert ('taskkill', '/PID', '987654', '/T', '/F') in calls
    assert calls[-1] == ('cleanup', (runner.DB_NAME, runner.CLIENT_NAME))
    report = json.loads((tmp_path / 'supervision/result.json').read_text())
    assert report['worker_gone'] and report['worker_timed_out'] and not report['passed']


def test_cross_layer_timeout_stop_is_not_replayed(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace

    import contract_schema_fixture_runner as runner

    stops = []
    cid = 'a' * 64
    def command(argv, **kwargs):
        if argv[1] == 'stop':
            stops.append(argv)
            raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
        item = dict(Id=cid, Name='/'+runner.DB_NAME,
                    Config={'Labels': {'costflow.test.owner': runner.OWNER}},
                    State=dict(Running=True, Pid=42), Image=runner.DB_IMAGE, HostConfig={})
        return SimpleNamespace(returncode=0, stdout=json.dumps([item]).encode())
    monkeypatch.setattr(subprocess, 'run', command)
    intents = tmp_path / 'intents'
    worker = runner.stop_owned([runner.DB_NAME], [cid], runner.time.monotonic()+30, intents)
    outer = runner.stop_owned([runner.DB_NAME], [], runner.time.monotonic()+30, intents)
    assert not worker['confirmed'] and not outer['confirmed']
    assert len(stops) == 1
    assert outer['targets'][0]['stop_previously_claimed']
    assert outer['targets'][0]['id'] == cid


def test_worker_killed_after_atomic_intent_creation_outer_only_reads(monkeypatch, tmp_path):
    import subprocess
    from types import SimpleNamespace

    import contract_schema_fixture_runner as runner

    cid = 'b' * 64
    intents = tmp_path / 'intents'
    intents.mkdir()
    # Worker can die after exclusive creation and before writing/fsync or after
    # stop dispatch: neither partial nor complete intent permits outer replay.
    (intents / (hashlib.sha256(cid.encode()).hexdigest()+'.json')).write_bytes(b'')
    calls = []
    def command(argv, **kwargs):
        calls.append(argv)
        assert argv[1] == 'inspect'
        item = dict(Id=cid, Name='/'+runner.DB_NAME,
                    Config={'Labels': {'costflow.test.owner': runner.OWNER}},
                    State=dict(Running=True, Pid=42), Image=runner.DB_IMAGE, HostConfig={})
        return SimpleNamespace(returncode=0, stdout=json.dumps([item]).encode())
    monkeypatch.setattr(subprocess, 'run', command)
    result = runner.stop_owned([runner.DB_NAME], [], runner.time.monotonic()+30, intents)
    assert not result['confirmed'] and len(calls) == 2
    assert result['targets'][0]['id'] == cid
    assert result['targets'][0]['stop_previously_claimed']


def test_fixed_internal_ipam_rejects_expansion_and_wrong_isolation():
    import copy

    import contract_schema_fixture_runner as runner
    import pytest
    network = dict(Id='fixed',Name=runner.NETWORK,Internal=True,Driver='bridge',
                   Labels={'costflow.test.owner':runner.OWNER},
                   IPAM={'Config':[{'Subnet':runner.SUBNET,'Gateway':runner.GATEWAY}]})
    runner.validate_network(network,'fixed')
    for field, value in [('Internal',False),('Id','other')]:
        changed=copy.deepcopy(network)
        changed[field]=value
        with pytest.raises(ValueError):
            runner.validate_network(changed,'fixed')
    changed=copy.deepcopy(network)
    changed['IPAM']['Config'][0]['Subnet']='10.254.92.0/24'
    with pytest.raises(ValueError):
        runner.validate_network(changed,'fixed')


def test_lowercase_daemon_absence_is_confirmed_without_stop(monkeypatch,tmp_path):
    import subprocess
    from types import SimpleNamespace

    import contract_schema_fixture_runner as runner
    calls=[]
    def command(argv,**kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=1,stdout=b'',stderr=b'error: no such object: '+argv[-1].encode())
    monkeypatch.setattr(subprocess,'run',command)
    result=runner.stop_owned([runner.DB_NAME],[],runner.time.monotonic()+30,tmp_path/'intents')
    assert result['confirmed'] and len(calls)==1


def test_driver_is_fixed_argument_without_rootfs_write():
    import inspect

    import contract_schema_fixture_runner as runner
    code = inspect.getsource(runner._run_worker)
    assert "CLIENT_IMAGE, '-B', '-u', '-c', client_source, host, DATABASE]" in code
    assert "['docker', 'cp'" not in code
    assert "'--read-only'" in code and "'--user', '65534:65534'" in code


def test_retained_baseline_requires_exact_ledger_and_no_migration_columns():
    import copy

    import contract_schema_fixture_runner as runner
    import pytest
    plan={'baseline':[{'version':'090','filename':'fixed.sql','ledger_sha256':'h'}],
          'resume_r2':{'system_identifier':'fixed-system'}}
    observed={'system_identifier':'fixed-system','ledger':[{'migration_version':'090','filename':'fixed.sql','sha256':'h'}],
              'journal_absent':True,'leaf_empty':True,'attribution_empty':True,
              'columns':['business_contract_attribution_rows.fixture_id','business_flow_projection_leaf_rows.fixture_id']}
    runner.validate_retained_baseline(observed,plan)
    for key,value in [('ledger',[]),('journal_absent',False),('system_identifier','other'),('columns',[])]:
        changed=copy.deepcopy(observed)
        changed[key]=value
        with pytest.raises(ValueError):
            runner.validate_retained_baseline(changed,plan)


def test_reuse_trial_rejects_unreviewed_receipts_before_reading_files(tmp_path):
    import contract_schema_fixture_runner as runner
    import pytest
    with pytest.raises(ValueError,match='Fixed prior trial'):
        runner.verify_cont1_trial({'directory':str(tmp_path),'sha256':{}})

# Adapted fixture only from original operator contract tests SHA256 5a23b89a9fbbe11052e3ad189706f9cad4e2616704fb9fa415ceb8eab3ba9fb8; original test functions/assertions unchanged.
"""Pure temporary fixtures test refusal boundaries, never production evidence."""
import base64
import copy
import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(os.environ['COSTFLOW_OPERATOR_ROOT']).resolve()))
_spec = importlib.util.spec_from_file_location('mapped_receipts_contract', Path(__file__).resolve().parents[1] / 'scripts/release_2426_receipts.py')
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


@pytest.fixture
def case(tmp_path, monkeypatch):
    now = datetime(2026, 11, 10, 16, 0, tzinfo=timezone.utc)  # noqa: UP017 - Python 3.10 fixture compatibility
    def at(seconds):
        return (now + timedelta(seconds=seconds)).isoformat()
    def file(name, value):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value if isinstance(value, bytes) else json.dumps(value).encode())
        return m.descriptor(path)
    archive = file('archive.zip', b'unit test source, never released')
    source = m.SOURCE[:2] + [archive['sha256']]
    monkeypatch.setattr(m, 'SOURCE', source)
    binding = dict(zip(('commit', 'tree', 'source_archive_sha256'), source, strict=True))
    binding['source_archive_path'] = archive['path']
    signed = file('signed.json', {'unit_fixture': True})
    signed.update(full_gate={'status': 'passed'})
    aset = 'b' * 64
    monkeypatch.setattr(m, 'ASSET_SET', aset)
    monkeypatch.setattr(m.tail, '_validate_signed_build', lambda _: (signed, binding, [], aset))
    modules = {n: file('modules/' + n, n.encode())['sha256'] for n in m.MODULES}
    roles = file('roles.json', {'unit_fixture': True})
    roles_review = file('roles-review.json', {'unit_fixture': True})
    old, gateway = 'sha256:' + '1' * 64, 'sha256:' + '2' * 64
    plan = {'operation': 'deployment', 'migration_free': True, 'source': source,
            'candidate_image': m.CANDIDATE, 'recovery_image': m.RECOVERY,
            'recovery_source': ['3' * 40, '4' * 40, '5' * 64],
            'transaction_deadline': at(600),
            'io': {'scope': 'production', 'engine_mode': 'classic', 'daemon_id': 'test-daemon',
                   'managed_names': [m.API, m.WORKER], 'gateway_name': m.GATEWAY},
            'probes': {k: {'sha256': k[0] * 64} for k in ('internal', 'external')},
            'protected_inventory': {'scope': 'all-installed-images-and-running-services',
                'source_report_sha256': roles['sha256'], 'review_sha256': roles_review['sha256'],
                'service_images': {m.API: old, m.WORKER: old, m.GATEWAY: gateway}}}
    plan['observer_code'] = {'path': '/unit-test-only/scripts/release_2426_observe.py'}
    plan['receipt_directory'] = '/unit-test-only-receipts'
    pd = file('plan.json', plan)
    review = {'kind': 'independently-reviewed-real-rehearsal', 'result': 'passed',
              'plan_sha256': pd['sha256'], 'operational_commit': m.OPERATIONAL,
              'application_candidate': source[0], 'candidate_image': m.CANDIDATE,
              'recovery_image': m.RECOVERY, 'recovery_source': plan['recovery_source'],
              'operational_modules': modules, 'controller_sha256': modules['image_only_controller.py'],
              'target_local_input_root': '/unit-test-only'}
    rd = file('review.json', review)
    observer = file('observer.py', b'unit test only')
    monkeypatch.setattr(m, 'OBSERVER_SHA256', observer['sha256'])
    mapping = {'remote_root': '/unit-test-only/observations', 'local_root': str(tmp_path.resolve()), 'files': []}
    def probe_file(name, raw):
        local = file(name, raw)
        remote = dict(local, path='/unit-test-only/observations/' + name)
        mapping['files'].append({'remote': remote, 'local': local})
        return remote
    def obs(phase, start, end):
        before = phase == 'before_deploy'
        services = {name: {'id': (str(i + 1) if before else str(i + 5)) * 64,
                          'image': plan['protected_inventory']['service_images'][name] if before else m.CANDIDATE,
                          'running': True, 'source': source}
                    for i, name in enumerate((m.API, m.WORKER, m.GATEWAY))}
        services[m.GATEWAY].update(id='9' * 64, image=gateway, source=None)
        services[m.API]['min_client_version'] = '2.4.0'
        probes = {k: {'script_sha256': v['sha256'], 'exit_code': 0,
                      'started_at': at(start), 'finished_at': at(end),
                      'stdout': probe_file(phase + k + '.out', b'PASS\n'),
                      'stderr': probe_file(phase + k + '.err', b'')}
                  for k, v in plan['probes'].items()}
        return {'schema': 'costflow.release_tail_observation.v1', 'scope': 'production',
                'phase': phase, 'plan_sha256': pd['sha256'], 'producer_sha256': observer['sha256'],
                'daemon_id': 'test-daemon', 'started_at': at(start), 'finished_at': at(end),
                'captured_at': at(end), 'services': services, 'probes': probes,
                'business_api_min_client_version': '2.4.0',
                'public_version': {'url': 'https://api.costflowx.com/business-api/meta/version',
                     'status': 200, 'tls_verified': True, 'min_client_version': '2.4.0', 'captured_at': at(end)}}
    before = file('before.json', obs('before_deploy', -240, -200))
    after = file('after.json', obs('after_deploy', -80, -60))
    state = file('state.json', {'status': 'deployed', 'source': source, 'candidate': m.CANDIDATE,
                'recovery': m.RECOVERY, 'recovery_source': plan['recovery_source'],
                'current': old, 'time': (now - timedelta(seconds=110)).timestamp()})
    execution = file('execution.json', {'schema': 'costflow.production_controller_execution.v1',
        'scope': 'production', 'producer': 'actual_process_supervisor', 'synthetic': False,
        'exit_code': 0, 'outcome': 'completed', 'plan_sha256': pd['sha256'], 'review_sha256': rd['sha256'],
        'operational_modules': modules, 'operational_commit': m.OPERATIONAL, 'daemon_id': 'test-daemon',
        'argv': ['python3', '-B', '/unit-test-only/scripts/image_only_controller.py',
                 '--plan', '/unit-test-only/plan.json', '--plan-sha256', pd['sha256'],
                 '--rehearsal', '/unit-test-only/review.json', '--rehearsal-sha256', rd['sha256'], '--apply'],
        'started_at': at(-180), 'finished_at': at(-100),
        'stdout': file('execution.out', b''), 'stderr': file('execution.err', b'')})
    inputs = {'signed_build': signed['path'], 'plan': pd, 'review': rd, 'roles': roles,
              'roles_review': roles_review, 'module_root': str(tmp_path / 'modules'),
              'observer_code': observer, 'execution': execution, 'state': state,
              'before': before, 'after': after, 'probe_materialization': mapping}
    # New clock-domain evidence fixtures. No original assertions below change.
    helper = file('envelope.py', b'unit test envelope only')
    monkeypatch.setattr(m, 'ENVELOPE_SHA256', helper['sha256'])
    inputs.update(envelope_code=helper, server_envelopes={}, observer_executions={})
    fetched = {}
    def fetch(local, remote):
        raw = Path(local['path']).read_bytes()
        fetched[remote] = dict(path=remote, bytes=len(raw), sha256=m.hashlib.sha256(raw).hexdigest(),
                               base64=base64.b64encode(raw).decode())
    def clock(seconds):
        center = 10**15 + int(seconds * 10**9)
        return dict(utc=at(seconds), monotonic_before_ns=center - 100000, monotonic_after_ns=center + 100000)
    def local_run(name, start, end, **extra):
        return dict(started_at=at(start), finished_at=at(end), exit_code=0, outcome='completed',
                    transport_status='success', readback_required=False, timeout=False, stream_errors=[],
                    stdout=file(name + '.out', b''), stderr=file(name + '.err', b''), **extra)
    def transport(common):
        command = ['sudo', '-n', 'python3', '-B', '/unit-test-only/scripts/release_2426_envelope.py',
            '--role', common['role'], '--root', '/unit-test-only', '--plan-sha256', pd['sha256'],
            '--review-sha256', rd['sha256'], '--output-dir', common['output_dir'], '--timeout', '300.0',
            '--expected-helper-sha256', helper['sha256']]
        if common['role'] == 'observer':
            command += ['--phase', common['phase'], '--observation-output', common['argv'][-1]]
        return m.SSH_PREFIX + [m.shlex.join(command)]
    def envelope(key, start, end, raw_observation=None):
        role, phase = ('controller', None) if key == 'controller' else ('observer', key)
        root = '/unit-test-only'
        argv = json.loads(Path(execution['path']).read_bytes())['argv'] if role == 'controller' else [
            'python3', '-I', '-B', root + '/scripts/release_2426_observe.py', '--plan', root + '/plan.json',
            '--plan-sha256', pd['sha256'], '--phase', key, '--output', root + '/observations/' + key + '.json']
        common = dict(scope='production', role=role, phase=phase, target_root=root, daemon_id='test-daemon',
                      plan_sha256=pd['sha256'], review_sha256=rd['sha256'], source=source,
                      operational_commit=m.OPERATIONAL, producer_sha256=helper['sha256'], argv=argv,
                      started_clock=clock(start), child_pid=123, envelope_pid=122, boot_id='unit-boot',
                      output_dir=root + '/process-envelopes/' + key, timeout_seconds=300.0)
        sd = file(key + '-started.json', dict(common, schema='costflow.server_process_started.v1'))
        fd = file(key + '-final.json', dict(common, schema='costflow.server_process_final.v1',
            started_sha256=sd['sha256'], finished_clock=clock(end), exit_code=0, outcome='completed', readback_required=False))
        inputs['server_envelopes'][key] = dict(started=sd, final=fd)
        for name, desc in [('started', sd), ('final', fd)]:
            fetch(desc, common['output_dir'] + '/' + name + '.json')
        if raw_observation is not None:
            fetch(raw_observation, argv[-1])
        return common
    def observer_run(key, start, end, common):
        record = local_run(key, start, end, schema='costflow.observer_execution.v1',
            scope='production', producer='actual_process_supervisor', synthetic=False, argv=common['argv'],
            transport_argv=transport(common),
            server_envelope_output=common['output_dir'], envelope_sha256=helper['sha256'])
        inputs['observer_executions'][key] = file(key + '-transport.json', record)
    common = envelope('controller', -181, -99)
    old_execution = json.loads(Path(execution['path']).read_bytes())
    old_execution.update(local_run('execution', -180, -100))
    old_execution.update(envelope_helper=helper, envelope_output_dir=common['output_dir'], transport_argv=transport(common))
    inputs['execution'] = file('execution.json', old_execution)
    observer_run('before_deploy', -250, -190, envelope('before_deploy', -241, -199, before))
    observer_run('after_deploy', -90, -50, envelope('after_deploy', -81, -59, after))
    fetch(state, plan['receipt_directory'] + '/state.json')
    def current_readback(name='readback', captured=-0.5):
        for entry in mapping['files']:
            fetch(entry['local'], entry['remote']['path'])
        script = file(name + '.py', b'# test-only fetch, never a real server call\n')
        payload = dict(schema='costflow.server_evidence_readback.v1', target_root='/unit-test-only',
                       plan_sha256=pd['sha256'], review_sha256=rd['sha256'], daemon_id='test-daemon',
                       boot_id='unit-boot', captured_clock=clock(captured), captured_at=at(captured), files=fetched)
        record = local_run(name, -5, -1, schema='costflow.server_evidence_readback_execution.v1',
                           scope='production', producer='actual_process_supervisor', synthetic=False,
                           script=script, script_sha256=script['sha256'], bytes_written_to_pipe=script['bytes'],
                           transport_argv=m.SSH_PREFIX + ['sudo -n python3 -I -B -'])
        record['stdout'] = file(name + '.out', payload)
        inputs['current_readback'] = file(name + '.json', record)
    current_readback()
    file.envelope, file.observer_run, file.current_readback, file.local_run = envelope, observer_run, current_readback, local_run
    file.fetch, file.clock = fetch, clock
    return inputs, now, file, obs, at


def test_valid_bounded_envelopes_retain_real_tail_contract(case):
    inputs, now, file, _, _ = case
    deploy, smoke = m.prepare_receipts(inputs, now=now)
    assert smoke['full_entry_smoke'] is False
    assert smoke['remote_writes'] is False and deploy['remote_writes'] is True
    assert 'no new login' in smoke['coverage_limits']
    for phase, value in [('deploy', deploy), ('smoke', smoke)]:
        d = file(phase + '.json', value)
        m.tail._validate_phase(m.Path(d['path']), phase=phase, binding=value['binding'],
                              asset_set_sha256=value['asset_set_sha256'])


@pytest.mark.parametrize('document,keys,value', [
    ('execution', ['exit_code'], 1), ('execution', ['exit_code'], False),
    ('execution', ['scope'], 'fixture'), ('execution', ['synthetic'], True),
    ('execution', ['outcome'], 'uncertain'), ('execution', ['producer'], 'handwritten'),
    ('execution', ['daemon_id'], 'other'), ('execution', ['plan_sha256'], 'f' * 64),
    ('execution', ['operational_modules'], {}), ('execution', ['argv'], ['echo', 'passed']),
    ('state', ['status'], 'rolled_back'), ('state', ['status'], 'uncertain_operation_manual_readback_required'),
    ('state', ['candidate'], m.RECOVERY), ('state', ['source'], ['0' * 40, '0' * 40, '0' * 64]),
    ('after', ['scope'], 'fixture'), ('after', ['phase'], 'before_deploy'),
    ('after', ['daemon_id'], 'other'), ('after', ['services', m.API, 'running'], False),
    ('after', ['services', m.WORKER, 'image'], m.RECOVERY),
    ('after', ['services', m.WORKER, 'source'], None),
    ('after', ['services', m.GATEWAY, 'id'], '8' * 64),
    ('after', ['business_api_min_client_version'], '2.4.26'),
    ('after', ['public_version', 'tls_verified'], False),
    ('after', ['probes', 'internal', 'exit_code'], 1),
    ('after', ['probes', 'external', 'script_sha256'], '0' * 64),
    ('after', ['captured_at'], '2020-01-01T00:00:00Z'),
    ('after', ['started_at'], '2026-11-10T15:56:00Z'),
    ('before', ['finished_at'], '2026-11-10T15:59:00Z'),
])
def test_boundaries_refuse(case, document, keys, value):
    inputs, now, file, _, _ = case
    data = json.loads(m.Path(inputs[document]['path']).read_text())
    target = data
    for key in keys[:-1]:
        target = target[key]
    target[keys[-1]] = value
    inputs[document] = file(document + '-changed.json', data)
    with pytest.raises((ValueError, KeyError)):
        m.prepare_receipts(inputs, now=now)


def test_missing_input_and_digest_drift_refuse(case):
    inputs, now, _, _, _ = case
    broken = copy.deepcopy(inputs)
    del broken['after']
    with pytest.raises(KeyError):
        m.prepare_receipts(broken, now=now)
    inputs['after']['sha256'] = '0' * 64
    with pytest.raises(ValueError, match='digest drift'):
        m.prepare_receipts(inputs, now=now)


def test_stale_execution_refuses(case):
    inputs, now, _, _, _ = case
    with pytest.raises(ValueError, match='stale'):
        m.prepare_receipts(inputs, now=now + timedelta(hours=1))


def test_same_source_different_assets_refuse(case, monkeypatch):
    inputs, now, _, _, _ = case
    monkeypatch.setattr(m, 'ASSET_SET', 'c' * 64)
    with pytest.raises(ValueError, match='asset-set|asset set'):
        m.prepare_receipts(inputs, now=now)


def test_unreviewed_observer_refuses(case):
    inputs, now, file, _, _ = case
    inputs['observer_code'] = file('old-observer.py', b'old observer without closing sample')
    with pytest.raises(ValueError, match='Unreviewed observer'):
        m.prepare_receipts(inputs, now=now)


@pytest.fixture
def floor_case(case, monkeypatch):
    inputs, now, file, obs, at = case
    deploy, _ = m.prepare_receipts(inputs, now=now)
    dd = file('deploy.json', deploy)
    dd.update(schema=deploy['schema'], release_version='2.4.26')
    prepared = {'binding': deploy['binding'], 'asset_set_sha256': deploy['asset_set_sha256'],
                'evidence': {'deploy': dd}, 'feed': {'sha256': 'a' * 64}}
    pd = file('prepared.json', prepared)
    canary = file('canary.json', {'verified_at': at(-40), 'unit_fixture': True})
    inputs.update(prepared_manifest=pd['path'], feed_readback=file('feed.json', {})['path'],
                  canary=canary['path'], after_canary=file('after-canary.json', obs('after_canary', -30, -10)))
    env = file.envelope('after_canary', -31, -9, inputs['after_canary'])
    file.observer_run('after_canary', -32, -8, env)
    inputs['canary_execution'] = file('canary-execution.json', file.local_run('canary', -45, -35,
        schema='costflow.local_canary_execution.v1', producer='actual_process_supervisor', synthetic=False, canary=canary))
    file.current_readback('floor-readback')
    calls = []
    monkeypatch.setattr(m.tail, 'load_prepared_manifest', lambda _: prepared)
    monkeypatch.setattr(m.tail, '_validate_feed_readback', lambda *a, **k: calls.append('feed'))
    monkeypatch.setattr(m.tail, '_validate_canary', lambda *a, **k: calls.append('canary'))
    return inputs, now, file, prepared, calls


def test_floor_uses_official_canary_then_real_post_canary_observation(floor_case):
    inputs, now, file, prepared, calls = floor_case
    receipt = m.prepare_floor(inputs, now=now)
    assert calls == ['feed', 'canary']
    assert receipt['requested'] == '2.4.0' and receipt['remote_writes'] is False
    assert receipt['deployment_evidence'] == prepared['evidence']['deploy']
    d = file('floor.json', receipt)
    m.tail._validate_floor(m.Path(d['path']), prepared=prepared, canary_path=m.Path(inputs['canary']))


def test_floor_missing_or_rejected_canary_refuses(floor_case, monkeypatch):
    inputs, now, _, _, _ = floor_case
    def refuse(*a, **k):
        raise ValueError('official canary rejected')
    monkeypatch.setattr(m.tail, '_validate_canary', refuse)
    with pytest.raises(ValueError, match='official canary'):
        m.prepare_floor(inputs, now=now)
    del inputs['canary']
    with pytest.raises(KeyError):
        m.prepare_floor(inputs, now=now)


def test_floor_old_canary_or_service_replacement_refuses(floor_case):
    inputs, now, file, _, _ = floor_case
    inputs['canary'] = file('old-canary.json', {'verified_at': (now - timedelta(hours=1)).isoformat()})['path']
    with pytest.raises(ValueError, match='predates canary'):
        m.prepare_floor(inputs, now=now)


def test_create_only_output(case):
    inputs, _, _, _, _ = case
    with pytest.raises(FileExistsError):
        m.write_new(inputs['state']['path'], {'overwrite': 'forbidden'})


@pytest.mark.parametrize('offset', [-3600, -2, 2, 3600])
def test_server_local_offsets_do_not_change_acceptance(case, offset):
    inputs, now, file, _, _ = case
    def shift(desc, name):
        record = json.loads(Path(desc['path']).read_bytes())
        for key in ('started_at', 'finished_at'):
            record[key] = (m.timestamp(record[key]) + timedelta(seconds=offset)).isoformat()
        return file(name + '-offset.json', record)
    inputs['execution'] = shift(inputs['execution'], 'execution')
    inputs['current_readback'] = shift(inputs['current_readback'], 'readback')
    for phase, desc in inputs['observer_executions'].items():
        inputs['observer_executions'][phase] = shift(desc, phase)
    deploy, smoke = m.prepare_receipts(inputs, now=now + timedelta(seconds=offset))
    assert deploy['ready'] and smoke['ready']


@pytest.mark.parametrize('mutation', [
    lambda d: d.update(exit_code=1, outcome='failed', readback_required=True),
    lambda d: d.update(exit_code=None, outcome='unknown', readback_required=True),
    lambda d: d.update(outcome='unknown', readback_required=True),
    lambda d: d.update(started_sha256='0' * 64),
    lambda d: d.update(child_pid=0),
    lambda d: d.update(boot_id='rebooted'),
    lambda d: d['finished_clock'].update(utc='2026-11-10T15:56:00+00:00'),
    lambda d: d['finished_clock'].update(utc='2026-11-10T15:58:22+00:00'),
    lambda d: d['finished_clock'].update(monotonic_before_ns=1, monotonic_after_ns=2),
])
def test_corrupt_or_unfinished_server_envelopes_refuse(case, mutation):
    inputs, now, file, _, _ = case
    pair = inputs['server_envelopes']['controller']
    obj = json.loads(Path(pair['final']['path']).read_bytes())
    mutation(obj)
    pair['final'] = file('changed-controller-final.json', obj)
    file.fetch(pair['final'], obj['output_dir'] + '/final.json')
    file.current_readback('changed-readback')
    with pytest.raises((ValueError, KeyError)):
        m.prepare_receipts(inputs, now=now)


@pytest.mark.parametrize('missing', ['started', 'final'])
def test_partial_server_envelope_never_means_success(case, missing):
    inputs, now, _, _, _ = case
    del inputs['server_envelopes']['controller'][missing]
    with pytest.raises(KeyError):
        m.prepare_receipts(inputs, now=now)


@pytest.mark.parametrize('field,value', [
    ('timeout', True), ('outcome', 'uncertain'), ('transport_status', 'unknown'),
    ('readback_required', True), ('bytes_written_to_pipe', 0),
    ('transport_argv', ['ssh', 'other-target']),
])
def test_failed_or_unbound_current_readback_refuses(case, field, value):
    inputs, now, file, _, _ = case
    record = json.loads(Path(inputs['current_readback']['path']).read_bytes())
    record[field] = value
    inputs['current_readback'] = file('broken-readback.json', record)
    with pytest.raises(ValueError):
        m.prepare_receipts(inputs, now=now)


def test_missing_current_readback_refuses(case):
    inputs, now, _, _, _ = case
    del inputs['current_readback']
    with pytest.raises(KeyError):
        m.prepare_receipts(inputs, now=now)


def test_readback_clock_before_actual_process_refuses(case):
    inputs, now, file, _, _ = case
    file.current_readback('past-readback', captured=-200)
    with pytest.raises(ValueError, match='Reversed'):
        m.prepare_receipts(inputs, now=now)


def test_fresh_local_read_cannot_make_old_server_execution_fresh(case):
    inputs, now, file, _, _ = case
    file.current_readback('future-readback', captured=1000)
    with pytest.raises(ValueError, match='stale'):
        m.prepare_receipts(inputs, now=now)


@pytest.mark.parametrize('kind', ['before_canary_start', 'after_canary_finish', 'missing'])
def test_floor_requires_actual_local_transport_causality(floor_case, kind):
    inputs, now, file, _, _ = floor_case
    if kind == 'missing':
        del inputs['canary_execution']
    else:
        record = json.loads(Path(inputs['canary_execution']['path']).read_bytes())
        if kind == 'before_canary_start':
            record['started_at'] = (now - timedelta(seconds=60)).isoformat()
        else:
            record['finished_at'] = (now - timedelta(seconds=20)).isoformat()
        inputs['canary_execution'] = file('unordered-canary.json', record)
    with pytest.raises((ValueError, KeyError)):
        m.prepare_floor(inputs, now=now)


def test_envelope_does_not_hide_transport_interruption(case):
    inputs, now, file, _, _ = case
    record = json.loads(Path(inputs['execution']['path']).read_bytes())
    record.update(timeout=True, readback_required=True, transport_status='unknown')
    inputs['execution'] = file('interrupted-execution.json', record)
    with pytest.raises(ValueError, match='unknown/readback'):
        m.prepare_receipts(inputs, now=now)


def test_server_clock_rejects_even_submicrosecond_order_reversal():
    sample = dict(utc='2026-11-10T16:00:00+00:00', monotonic_before_ns=1000, monotonic_after_ns=1100)
    backwards = dict(utc='2026-11-10T15:59:59.999999+00:00', monotonic_before_ns=1200, monotonic_after_ns=1300)
    with pytest.raises(ValueError, match='Reversed'):
        m.clock_interval(sample, backwards)


@pytest.mark.parametrize('offset', [-3600, 3600])
def test_floor_uses_local_causality_despite_server_offset(floor_case, offset):
    inputs, now, file, prepared, _ = floor_case
    def shift(desc, name):
        record = json.loads(Path(desc['path']).read_bytes())
        for key in ('started_at', 'finished_at'):
            record[key] = (m.timestamp(record[key]) + timedelta(seconds=offset)).isoformat()
        return file(name + '-offset.json', record)
    inputs['current_readback'] = shift(inputs['current_readback'], 'floor-readback')
    inputs['observer_executions']['after_canary'] = shift(inputs['observer_executions']['after_canary'], 'after-canary')
    deployment = json.loads(Path(prepared['evidence']['deploy']['path']).read_bytes())
    deployment['evidence']['observer_executions']['after_deploy'] = shift(
        deployment['evidence']['observer_executions']['after_deploy'], 'prior-observer')
    prepared['evidence']['deploy'] = file('deployment-offset.json', deployment)
    canary = json.loads(Path(inputs['canary']).read_bytes())
    canary['verified_at'] = (m.timestamp(canary['verified_at']) + timedelta(seconds=offset)).isoformat()
    canary_desc = file('canary-offset.json', canary)
    inputs['canary'] = canary_desc['path']
    execution = json.loads(Path(shift(inputs['canary_execution'], 'canary-process')['path']).read_bytes())
    execution['canary'] = canary_desc
    inputs['canary_execution'] = file('bound-canary-offset.json', execution)
    assert m.prepare_floor(inputs, now=now + timedelta(seconds=offset))['ready']


def test_readonly_null_review_can_validate_observer_but_not_deployment(case):
    inputs, now, file, _, _ = case
    pair = inputs['server_envelopes']['before_deploy']
    started = json.loads(Path(pair['started']['path']).read_bytes())
    final = json.loads(Path(pair['final']['path']).read_bytes())
    started['review_sha256'] = final['review_sha256'] = None
    pair['started'] = file('readonly-started.json', started)
    final['started_sha256'] = pair['started']['sha256']
    pair['final'] = file('readonly-final.json', final)
    for name in ('started', 'final'):
        file.fetch(pair[name], final['output_dir'] + '/' + name + '.json')
    file.current_readback('readonly-readback')
    record = json.loads(Path(inputs['current_readback']['path']).read_bytes())
    raw = json.loads(Path(record['stdout']['path']).read_bytes())
    raw['review_sha256'] = None
    record['stdout'] = file('readonly-null-review.out', raw)
    inputs['current_readback'] = file('readonly-null-review.json', record)
    plan = json.loads(Path(inputs['plan']['path']).read_bytes())
    context = m.readback_context(inputs['current_readback'], plan=plan, plan_digest=inputs['plan']['sha256'],
        review_digest=None, target_root='/unit-test-only', now=now)
    actual, _, _ = m.server_envelope(pair, role='observer', phase='before_deploy', plan=plan,
        plan_digest=inputs['plan']['sha256'], review_digest=None, target_root='/unit-test-only',
        envelope_digest=inputs['envelope_code']['sha256'], readback=context)
    assert actual['role'] == 'observer' and actual['review_sha256'] is None
    with pytest.raises(ValueError, match='Readback target/plan'):
        m.prepare_receipts(inputs, now=now)

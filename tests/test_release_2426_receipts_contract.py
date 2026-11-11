# Adapted fixture only from original operator contract tests SHA256 5a23b89a9fbbe11052e3ad189706f9cad4e2616704fb9fa415ceb8eab3ba9fb8; original test functions/assertions unchanged.
"""Pure temporary fixtures test refusal boundaries, never production evidence."""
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

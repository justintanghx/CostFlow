"""Focused public owner wiring checks; no native tools, credentials or network."""
from __future__ import annotations

import base64
import datetime as dt
import importlib.util
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
PREVIOUS = HERE.parent / 'exact-disabled-install-20261010/owner-source-71a3d52c'
RAW_PROFILE = (PREVIOUS / 'profile.disabled.json').read_bytes()
spec = importlib.util.spec_from_file_location('owner_public_wiring', HERE / 'stage_derived_owner_inputs.py')
wiring = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wiring)
WORKFLOW = yaml.load((HERE / 'derived-workflow.disabled.yml').read_text(), Loader=yaml.BaseLoader)
JOB = WORKFLOW['jobs']['derived_package']
STEPS = JOB['steps']


def profile():
    return json.loads(RAW_PROFILE)


def identity():
    value = profile()
    value['stage']['commit'] = '1' * 40
    value['stage']['ref'] = 'refs/tags/review-only-fixture'
    env = {'APPROVED_WORKFLOW_SHA': '1' * 40, 'GITHUB_WORKFLOW_SHA': '1' * 40,
        'GITHUB_SHA': '1' * 40, 'GITHUB_REF': value['stage']['ref'],
        'GITHUB_REPOSITORY': 'justintanghx/CostFlow-Signing',
        'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_ACTOR': 'justintanghx',
        'GITHUB_TRIGGERING_ACTOR': 'justintanghx', 'GITHUB_RUN_ATTEMPT': '1',
        'GITHUB_ACTIONS': 'true', 'RUNNER_OS': 'Windows', 'RUNNER_ENVIRONMENT': 'github-hosted',
        'GITHUB_RUN_ID': '12345',
        'SOURCE_READ_SECRET_NAME': wiring.SOURCE_SECRET_NAME}
    return value, env


def test_disabled_dispatch_readonly_and_ordered_entry():
    assert set(WORKFLOW['on']) == {'workflow_dispatch'}
    assert JOB['if'] == '${{ false }}' and JOB['timeout-minutes'] == '22'
    assert WORKFLOW['permissions'] == {'contents': 'read', 'actions': 'read'}
    order = [step.get('id') for step in STEPS if 'id' in step]
    assert order == ['admission', 'python', 'profile', 'validate', 'time_reserve', 'supervisor', 'public_cleanup']
    assert JOB['env']['OWNER_CUSTODY_WIRING_ENABLED'] == 'false'
    assert all(JOB['env'][name] == '' for name in JOB['env'] if name.startswith('FROZEN_'))
    assert STEPS[0]['run'].index('OWNER_RESOURCE_POLICY_UNCONFIGURED') < STEPS[0]['run'].index('Process]::Start')
    assert STEPS[1]['with']['python-version'] == '3.13.7'
    text = (HERE / 'derived-workflow.disabled.yml').read_text()
    assert 'dotnet tool install' not in text and 'setup-dotnet' not in text
    assert all(re.fullmatch(r'[^@]+@[0-9a-f]{40}', step['uses']) for step in STEPS if 'uses' in step)


def test_exact_existing_admission_engine_and_read_mapping_source_evidence():
    encoded = re.search(r"FromBase64String\('([^']+)'\)", STEPS[0]['run']).group(1)
    engine = base64.b64decode(encoded, validate=True)
    assert engine == (REPO / 'scripts/cloud_shipping_admission.py').read_bytes()
    assert wiring.sha(engine) == '79859ff8ad00e7f62dd2c2d939ea80f2520f95bdd3ae2e19ed4085bb16d284bd'
    original = Path('/workspace/costflow-signing-v8-input/signing-v7-official-20261010/verified-source/.github/workflows/cloud-signing-fixed.yml').read_text()
    assert 'token: ${{ secrets.COSTFLOW_FIXED_SOURCE_READ_TOKEN }}' in original
    checkout = next(s for s in STEPS if s['name'] == 'Reviewed immutable CostFlow owner source')
    assert checkout['with']['ref'] == profile()['implementation']['commit']
    assert checkout['with']['persist-credentials'] == 'false'
    assert checkout['with']['token'] == '${{ secrets.COSTFLOW_FIXED_SOURCE_READ_TOKEN }}'


@pytest.mark.parametrize('encoded,expected,code', [
    ('', '0' * 64, 'PROFILE_UNCONFIGURED'),
    ('e30=', '', 'PROFILE_HASH_UNCONFIGURED'),
    ('!', '0' * 64, 'PROFILE_ENCODING'),
    ('e30=', '0' * 64, 'PROFILE_HASH'),
])
def test_bad_profile_rejected_without_writes(tmp_path, encoded, expected, code):
    with pytest.raises(wiring.WiringError, match='OWNER_' + code):
        wiring.materialize(encoded, expected, str(tmp_path), ())
    assert list(tmp_path.iterdir()) == []


def test_profile_original_bytes_replay_and_location(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    scratch = tmp_path / 'runner'
    scratch.mkdir()
    encoded, digest = base64.b64encode(RAW_PROFILE).decode(), wiring.sha(RAW_PROFILE)
    target = wiring.materialize(encoded, digest, str(scratch), (source,))
    assert target.read_bytes() == RAW_PROFILE
    assert wiring.sha(RAW_PROFILE) == '7e142c419e6539b5526dbfb4edcb50dbed26655678e8deac3ec42c1b383c7d23'
    with pytest.raises(wiring.WiringError, match='ALREADY_PRESENT'):
        wiring.materialize(encoded, digest, str(scratch), (source,))
    with pytest.raises(wiring.WiringError, match='PROFILE_LOCATION'):
        wiring.materialize(encoded, digest, str(source), (source,))
    link = tmp_path / 'linked'
    link.symlink_to(scratch, target_is_directory=True)
    with pytest.raises(wiring.WiringError, match='PROFILE_LOCATION'):
        wiring.materialize(encoded, digest, str(link), (source,))
    raw = b'{"enabled":false,"enabled":true}'
    with pytest.raises(wiring.WiringError, match='PROFILE_JSON'):
        wiring.materialize(base64.b64encode(raw).decode(), wiring.sha(raw), str(tmp_path), (source,))


@pytest.mark.parametrize('key,value', [('APPROVED_WORKFLOW_SHA', ''),
    ('GITHUB_WORKFLOW_SHA', '2' * 40), ('GITHUB_SHA', '2' * 40),
    ('GITHUB_REF', 'refs/tags/other'), ('GITHUB_RUN_ATTEMPT', '2'),
    ('GITHUB_EVENT_NAME', 'push'), ('GITHUB_TRIGGERING_ACTOR', 'other'),
    ('GITHUB_ACTIONS', 'false'), ('RUNNER_ENVIRONMENT', 'self-hosted'), ('GITHUB_RUN_ID', 'bad')])
def test_workflow_wrong_source_and_replay_reject(key, value):
    p, env = identity()
    wiring.workflow_identity(p, env, env['APPROVED_WORKFLOW_SHA'])
    env[key] = value
    with pytest.raises(wiring.WiringError):
        wiring.workflow_identity(p, env, env['APPROVED_WORKFLOW_SHA'])


def test_mapping_and_closed_approval_reject_before_public_process(tmp_path, monkeypatch):
    p, env = identity()
    path = tmp_path / 'profile.json'
    path.write_text(json.dumps(p))
    monkeypatch.setattr(wiring.subprocess, 'run', lambda *a, **k: pytest.fail('public process started'))
    with pytest.raises(wiring.WiringError, match='PROFILE_APPROVAL_PENDING'):
        wiring.validate_inputs(path, wiring.sha(path.read_bytes()), tmp_path, tmp_path, env)
    env['SOURCE_READ_SECRET_NAME'] = 'UNREVIEWED_SECRET'
    with pytest.raises(wiring.WiringError, match='READ_MAPPING_UNCONFIGURED'):
        wiring.validate_inputs(path, wiring.sha(path.read_bytes()), tmp_path, tmp_path, env)


def test_wrong_active_python_or_pwsh_path_rejects_before_dotnet(tmp_path, monkeypatch):
    p, env = identity()
    for flag in wiring.AUTHORITY_FLAGS:
        p[flag] = True  # Isolated non-operational fixture only; never saved as an approval.
    p['pending'] = []
    p['verification_tools'] = {name: {'path': str(tmp_path / (name + '.exe')), 'bytes': 1,
        'sha256': '0' * 64} for name in ('python', 'pwsh', 'signtool')}
    path = tmp_path / 'profile.json'
    path.write_text(json.dumps(p))
    owner, signing = tmp_path / 'owner', tmp_path / 'signing'
    owner.mkdir()
    signing.mkdir()
    monkeypatch.setattr(wiring, 'descriptor', lambda *a: None)
    monkeypatch.setattr(wiring.shutil, 'which', lambda *a: pytest.fail('dotnet lookup started'))
    with pytest.raises(wiring.WiringError, match='EXECUTABLE_PATH'):
        wiring.validate_inputs(path, wiring.sha(path.read_bytes()), owner, signing, env)


@pytest.mark.parametrize('change,code', [({'path': ''}, 'TOOL_PATH'),
    ({'path': 'relative.exe'}, 'TOOL_PATH'), ({'path': r'\\host\share\x.exe'}, 'TOOL_PATH'),
    ({'path': r'C:\tools\..\x.exe'}, 'TOOL_PATH'), ({'sha256': ''}, 'UNCONFIGURED'),
    ({'sha256': '0' * 64}, 'TOOL_HASH'), ({'bytes': 0}, 'UNCONFIGURED')])
def test_precise_executable_descriptor_failure(tmp_path, change, code):
    path = tmp_path / 'x.exe'
    path.write_bytes(b'public tool fixture')
    row = {'path': r'C:\tools\x.exe', 'bytes': path.stat().st_size, 'sha256': wiring.sha(path.read_bytes())}
    wiring.descriptor(row, path)
    row.update(change)
    with pytest.raises(wiring.WiringError, match=code):
        wiring.descriptor(row, path)


def test_credential_sentinels_absent_from_public_environment_and_steps():
    sentinels = {name: 'ISOLATION_SENTINEL_' + name for name in (
        'GITHUB_TOKEN', 'COSTFLOW_SOURCE_READ_TOKEN', 'GH_TOKEN',
        'COSTFLOW_SIGNING_LEAF_PFX_B64', 'COSTFLOW_SIGNING_LEAF_PFX_PASSWORD')}
    env = wiring.public_environment({**sentinels, 'PATH': 'public-path', 'APPROVED_WORKFLOW_SHA': '1' * 40})
    assert not (set(env) & set(sentinels)) and env['PATH'] == 'public-path'
    assert not (set(JOB['env']) & set(sentinels))
    for step in STEPS:
        if step.get('id') != 'supervisor':
            assert not (set(step.get('env', {})) & set(sentinels))
            assert 'secrets.' not in step.get('run', '')
    supervisor = next(s for s in STEPS if s.get('id') == 'supervisor')
    assert supervisor['env']['GITHUB_TOKEN'] == '${{ github.token }}'
    assert supervisor['env']['COSTFLOW_SOURCE_READ_TOKEN'] == '${{ secrets.COSTFLOW_FIXED_SOURCE_READ_TOKEN }}'
    assert 'stage_derived_owner_inputs.py' not in supervisor['run']
    assert 'COSTFLOW_SIGNING_LEAF_PFX' not in str(WORKFLOW)
    assert supervisor['run'].index('OWNER_CUSTODY_WIRING_PENDING') < supervisor['run'].index('Invoke-DerivedPackageOwner.ps1')


@pytest.fixture
def bundle(tmp_path):
    owner, signing = tmp_path / 'owner', tmp_path / 'signing'
    (owner / 'scripts').mkdir(parents=True)
    signing.mkdir()
    p = profile()
    contents = {'compiler/a.exe': b'compiler fixture', 'extractor/b.exe': b'extractor fixture'}
    for prefix, filename in [('compiler', 'cloud_inno_compiler_lock.json'), ('extractor', 'cloud_inno_extract_windows_lock.json')]:
        name, raw = next((name, raw) for name, raw in contents.items() if name.startswith(prefix + '/'))
        value = {'ready': False, 'enabled': False, 'windows_qualified': False,
            'members': [{'path': name.split('/')[1], 'bytes': len(raw), 'sha256': wiring.sha(raw)}]}
        path = owner / 'scripts' / filename
        path.write_text(json.dumps(value))
        p['implementation']['code']['scripts/' + filename] = wiring.sha(path.read_bytes())
    delivery = tmp_path / 'delivery'
    delivery.mkdir()
    archive = delivery / 'public-tools.zip'
    with zipfile.ZipFile(archive, 'w') as output:
        for name, raw in contents.items():
            output.writestr(name, raw)
    return owner, signing, p, archive, tmp_path / 'tools', tmp_path / 'owned.json'


def test_full_material_inventory_and_closed_native_locks_before_writes(bundle):
    owner, signing, p, archive, root, ledger = bundle
    args = (p, owner, signing, str(root), ledger)
    with pytest.raises(wiring.WiringError, match='TOOL_MATERIAL_UNCONFIGURED'):
        wiring.stage_material(archive, '', 0, *args)
    with pytest.raises(wiring.WiringError, match='OPERATIONAL_TOOL_QUALIFICATION_PENDING'):
        wiring.stage_material(archive, wiring.sha(archive.read_bytes()), archive.stat().st_size, *args)
    assert not root.exists() and not ledger.exists()


def test_material_archive_and_member_hash_drift_reject_before_writes(bundle):
    owner, signing, p, archive, root, ledger = bundle
    args = (p, owner, signing, str(root), ledger)
    with pytest.raises(wiring.WiringError, match='TOOL_MATERIAL_HASH'):
        wiring.stage_material(archive, '0' * 64, archive.stat().st_size, *args)
    with zipfile.ZipFile(archive, 'w') as output:
        output.writestr('compiler/a.exe', b'compiler altered')
        output.writestr('extractor/b.exe', b'extractor fixture')
    with pytest.raises(wiring.WiringError, match='MATERIAL_MEMBER'):
        wiring.stage_material(archive, wiring.sha(archive.read_bytes()), archive.stat().st_size, *args)
    assert not root.exists() and not ledger.exists()
    with zipfile.ZipFile(archive, 'a') as output:
        output.writestr('extra.exe', b'extra')
    with pytest.raises(wiring.WiringError, match='MATERIAL_INVENTORY'):
        wiring.stage_material(archive, wiring.sha(archive.read_bytes()), archive.stat().st_size, *args)
    assert not root.exists() and not ledger.exists()


def test_literal_cleanup_changed_file_refuses_all_deletion(tmp_path):
    root = tmp_path / 'tools'
    root.mkdir()
    paths = [root / 'a.exe', root / 'b.exe']
    rows = []
    for path in paths:
        path.write_bytes(b'public')
        rows.append({'path': str(path), 'bytes': 6, 'sha256': wiring.sha(b'public')})
    ledger = tmp_path / 'owned.json'
    ledger.write_text(json.dumps({'root': str(root), 'files': rows}))
    paths[1].write_bytes(b'changed')
    with pytest.raises(wiring.WiringError, match='TOOL_HASH'):
        wiring.cleanup_material(ledger, str(root), rows)
    assert all(path.exists() for path in paths) and ledger.exists()
    paths[1].write_bytes(b'public')
    changed = json.loads(ledger.read_bytes())
    changed['files'][0]['path'] = str(root / 'unowned.exe')
    ledger.write_text(json.dumps(changed))
    with pytest.raises(wiring.WiringError, match='CLEANUP_MANIFEST'):
        wiring.cleanup_material(ledger, str(root), rows)
    assert all(path.exists() for path in paths)
    ledger.write_text(json.dumps({'root': str(root), 'files': rows}))
    wiring.cleanup_material(ledger, str(root), rows)
    assert not root.exists() and not ledger.exists()


@pytest.mark.parametrize('seconds,accepted', [(0, True), (60, True), (60.001, False), (-1, False)])
def test_unchanged_timeout_reserves_supervisor_and_cleanup(seconds, accepted):
    start = dt.datetime(2026, 10, 10, tzinfo=dt.UTC)
    if accepted:
        wiring.time_reserve(start.isoformat(), start + dt.timedelta(seconds=seconds))
    else:
        with pytest.raises(wiring.WiringError, match='JOB_TIME_RESERVE'):
            wiring.time_reserve(start.isoformat(), start + dt.timedelta(seconds=seconds))


def test_failure_and_unconfirmed_native_cleanup_withhold_upload():
    cleanup = next(s for s in STEPS if s.get('id') == 'public_cleanup')
    assert cleanup['if'] == "${{ always() && steps.profile.outcome == 'success' }}"
    upload = STEPS[-1]
    assert upload['if'] == "${{ success() && steps.supervisor.outputs.cleanup_confirmed == 'true' && steps.public_cleanup.outcome == 'success' }}"
    assert upload['with']['retention-days'] == '1'
    native = (REPO / 'scripts/Invoke-DerivedPackageOwner.ps1').read_text()
    assert native.index('Invoke-Public @(\'controller-preflight\') $false') < native.index('$githubRead = $env:GITHUB_TOKEN')
    assert '$success = $success -and $stopped -and $jobEmpty -and $jobClosed -and $privateReleased -and $rootCleanup.confirmed' in native
    assert "if (-not $success)" in native and 'package withheld' in native


def test_original_profile_and_operational_locks_remain_closed_actual_entry(tmp_path):
    p = profile()
    assert all(p[key] is False for key in (*wiring.AUTHORITY_FLAGS, 'promotion_allowed'))
    for filename in ('cloud_derived_package_owner.py', 'Invoke-DerivedPackageOwner.ps1'):
        assert wiring.sha((REPO / 'scripts' / filename).read_bytes()) == p['implementation']['code']['scripts/' + filename]
    for filename in ('cloud_inno_compiler_lock.json', 'cloud_inno_extract_windows_lock.json'):
        raw = subprocess.check_output(['git', '-C', str(REPO), 'show', p['implementation']['commit'] + ':scripts/' + filename], timeout=10)
        assert wiring.sha(raw) == p['implementation']['code']['scripts/' + filename]
        lock = json.loads(raw)
        assert lock['ready'] is False and lock['enabled'] is False
        if 'windows_qualified' in lock:
            assert lock['windows_qualified'] is False
    temp = tmp_path / 'runner'
    (temp / 'costflow-derived-approval').mkdir(parents=True)
    path = temp / 'costflow-derived-approval/profile.json'
    path.write_bytes(RAW_PROFILE)
    env = wiring.public_environment(os.environ)
    env['RUNNER_TEMP'] = str(temp)
    result = subprocess.run([sys.executable, '-I', '-B', str(REPO / 'scripts/cloud_derived_package_owner.py'),
        'controller-preflight', '--policy', str(path), '--policy-sha256', wiring.sha(RAW_PROFILE)],
        env=env, capture_output=True, timeout=15)
    assert result.returncode == 2 and json.loads(result.stdout)['reason_code'] == 'DERIVED_DISABLED'
    assert not (temp / 'costflow-derived-owner').exists()


def test_precise_two_file_patch_manifest_and_unchanged_profile():
    meta = json.loads((HERE / 'sourcehash.json').read_bytes())
    assert len(meta['targets']) == 2
    for row in meta['targets']:
        raw = (HERE / row['candidate_filename']).read_bytes()
        assert row['candidate'] == {'bytes': len(raw), 'sha256': wiring.sha(raw)}
    assert meta['profile']['sha256'] == wiring.sha(RAW_PROFILE)
    patch = (HERE / meta['patch']['filename']).read_bytes()
    assert meta['patch']['bytes'] == len(patch) and meta['patch']['sha256'] == wiring.sha(patch)
    assert patch.count(b'diff --git ') == 2
    assert meta['installed_next_version_commit'] is None and meta['fixed_tag'] is None
    assert meta['execution_enabled'] is False and meta['qa_files_changed'] is False

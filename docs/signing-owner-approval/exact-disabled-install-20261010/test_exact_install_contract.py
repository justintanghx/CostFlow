"""Retained EXE rebind contracts plus disabled installation boundaries only."""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
spec = importlib.util.spec_from_file_location('exact_install_retained_contracts',
    HERE.parent / 'fixed-producer-ci-rebind-20261009/test_rebind_contract.py')
retained = importlib.util.module_from_spec(spec)
spec.loader.exec_module(retained)
# Keep the actual existing rejection tests and fixtures, not another framework.
globals().update({name: value for name, value in vars(retained).items()
    if name.startswith('test_') or name == 'rebound'})


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture(scope='module')
def modules(tmp_path_factory):
    reference = Path(os.environ['COSTFLOW_SIGNING_TEXT_REFERENCE'])
    producer = Path(os.environ['COSTFLOW_PRODUCER_TEXT_REFERENCE'])
    evidence = json.loads((HERE / 'sourcehash.json').read_bytes())
    original = json.loads((HERE / 'original-files.json').read_bytes())
    before = {row['path']: (reference / row['path']).read_bytes() for row in original['files']}
    assert len(before) == 41 and all(len(before[row['path']]) == row['bytes']
        and sha(before[row['path']]) == row['sha256'] for row in original['files'])
    assert subprocess.check_output(['git', '-C', str(producer), 'rev-parse', 'HEAD', 'HEAD^{tree}'],
        timeout=10).decode().splitlines() == ['7e628f5a8d036beeee997f8f3596d487ddab11ec',
            'fecfd6b37488d2ca11f9b782c9ab9e61fd7fb1d9']
    for name, digest in {
        'tests/test_generic_signing_integration.py': 'a4ae268fcbbd42ed08a21e7020f493f0eb99960f9fd0e962e76aa875b2fc3391',
        'tests/test_cloud_fixed_signing.py': 'aee6102b0de1f3967d094bcb7a63a1eb9c2637f42da71c5dbdcf6e9fbe64353b',
    }.items():
        assert sha((producer / name).read_bytes()) == digest
    candidate = tmp_path_factory.mktemp('exact-disabled-install') / 'candidate'
    shutil.copytree(reference, candidate)
    patch = HERE / evidence['patch']['filename']
    assert sha(patch.read_bytes()) == evidence['patch']['sha256']
    result = subprocess.run(['patch', '--batch', '--forward', '--fuzz=0', '-p1', '-i', str(patch)],
        cwd=candidate, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert all(sha((candidate / row['path']).read_bytes()) == row['candidate_sha256']
        for row in evidence['changes'])
    sys.path.insert(0, str(candidate))
    fixed = retained.load_module('scripts.cloud_fixed_signing', candidate / 'scripts/cloud_fixed_signing.py')
    old_source = retained.load_module('exact_original_source', reference / 'scripts/fixed_signing_runtime/source_contract.py')
    old_fixed = retained.load_module('exact_original_fixed', reference / 'scripts/cloud_fixed_signing.py')
    old_fixed.source_contract = old_source
    policy = json.loads((candidate / 'scripts/cloud_fixed_signing_policy.json').read_bytes())
    current_ci = subprocess.check_output(['git', '-C', str(REPO), 'show',
        evidence['owner']['commit'] + ':.github/workflows/ci.yml'], timeout=10)
    workflow = (producer / 'docs/generic-producer/registration-v7.prepared.yml').read_bytes()
    assert sha(current_ci) == policy['required_ci'][0]['workflow_sha256']
    assert sha(workflow) == policy['producer_policy']['workflow_sha256']
    yield dict(reference=reference, producer=producer, candidate=candidate, manifest=evidence,
        fixed=fixed, source=fixed.source_contract,
        runtime=retained.load_module('exact_disabled_runtime', candidate / 'scripts/cloud_fixed_signing_runtime.py'),
        old_source=old_source, old_fixed=old_fixed,
        integration=retained.load_module('exact_retained_integration', producer / 'tests/test_generic_signing_integration.py'),
        byte_tests=retained.load_module('exact_retained_bytes', producer / 'tests/test_cloud_fixed_signing.py'),
        policy=policy, current_ci=current_ci, workflow=workflow)
    assert all((reference / name).read_bytes() == raw for name, raw in before.items())


def test_all_execution_approvals_revoked_without_weakening_safety(modules):
    before = json.loads((modules['reference'] / 'scripts/cloud_signing_approval.json').read_bytes())
    expected = copy.deepcopy(before)
    for scope in ('custody', 'signing', 'confirmation'):
        assert before[scope]['approved'] is True
        expected[scope]['approved'] = False
    assert json.loads((modules['candidate'] / 'scripts/cloud_signing_approval.json').read_bytes()) == expected
    audit = json.loads((HERE / 'true-flags-audit.json').read_bytes())
    assert sum(len(row['revoked_execution_approvals']) for row in audit) == 12
    assert expected['signing']['trust']['remove_only_new_exact_context'] is True
    assert expected['confirmation']['unknown_dialogs_stop'] is True
    assert expected['confirmation']['preserve_windows_protection'] is True


def test_derived_installation_has_one_disabled_job_exact_owner_and_no_qa(modules):
    candidate = modules['candidate']
    path = '.github/workflows/cloud-derived-package-owner.disabled.yml'
    wf = yaml.load((candidate / path).read_text(), Loader=yaml.BaseLoader)
    assert set(wf['jobs']) == {'derived_package'} and wf['jobs']['derived_package']['if'] == '${{ false }}'
    assert wf['permissions'] == {'contents': 'read', 'actions': 'read'}
    assert set(wf['on']) == {'workflow_dispatch'}
    checkout = wf['jobs']['derived_package']['steps'][0]
    assert checkout['with']['repository'] == 'justintanghx/CostFlow'
    assert checkout['with']['ref'] == '4268ad541802060756a2989e4da46fb5d2c16357'
    assert checkout['with']['persist-credentials'] == 'false'
    assert 'secrets.' not in (candidate / path).read_text()
    assert json.loads((HERE / 'sourcehash.json').read_bytes())['qa_workflow_added'] is False
    for name in ('cloud-signing-fixed.yml', 'cloud-signing-prepared.yml'):
        original = yaml.load((modules['reference'] / '.github/workflows' / name).read_text(), Loader=yaml.BaseLoader)
        wf = yaml.load((candidate / '.github/workflows' / name).read_text(), Loader=yaml.BaseLoader)
        assert wf['jobs']['sign']['if'].startswith('false &&') and wf['permissions'] == original['permissions']


def test_external_profile_has_real_owner_pins_but_no_invented_registration(modules):
    profile = json.loads((modules['candidate'] / 'docs/derived-package-owner/profile.disabled.json').read_bytes())
    assert all(profile[key] is False for key in ('enabled', 'signing_allowed', 'key_handoff_approved',
        'package_assembly_approved', 'fixed_stage_approved', 'windows_rehearsal_qualified',
        'temporary_root_approved', 'promotion_allowed'))
    assert profile['pending'] and profile['producer']['commit'] == profile['producer']['tree'] == profile['producer']['ref'] == ''
    assert profile['producer']['workflow_sha256'] == sha(modules['workflow'])
    assert profile['root_signing']['commit'] == profile['stage']['commit'] == ''
    implementation = profile['implementation']
    assert implementation['commit'] == '4268ad541802060756a2989e4da46fb5d2c16357'
    assert implementation['tree'] == 'fbf48495b96e2463ae8dbb5c0d1fc2836486ce5a'
    assert all(sha(subprocess.check_output(['git', '-C', str(REPO), 'show',
        implementation['commit'] + ':' + name])) == digest for name, digest in implementation['code'].items())


def test_actual_derived_entry_rejects_candidate_profile_before_native_work(modules, tmp_path):
    scratch = tmp_path / 'public-temp'
    path = scratch / 'costflow-derived-approval/profile.json'
    path.parent.mkdir(parents=True)
    shutil.copyfile(modules['candidate'] / 'docs/derived-package-owner/profile.disabled.json', path)
    result = subprocess.run([sys.executable, '-I', '-B', str(REPO / 'scripts/cloud_derived_package_owner.py'),
        'controller-preflight', '--policy', str(path), '--policy-sha256', sha(path.read_bytes())],
        env={'PATH': os.environ['PATH'], 'RUNNER_TEMP': str(scratch), 'PYTHONDONTWRITEBYTECODE': '1'},
        capture_output=True, timeout=20)
    assert result.returncode == 2 and json.loads(result.stdout)['reason_code'] == 'DERIVED_DISABLED'
    assert list(path.parent.iterdir()) == [path] and not (scratch / 'costflow-derived-owner').exists()

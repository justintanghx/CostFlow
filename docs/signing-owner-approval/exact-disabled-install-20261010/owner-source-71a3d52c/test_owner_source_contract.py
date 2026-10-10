"""Focused owner pins/false gates plus existing producer binding contracts."""
from __future__ import annotations

import copy
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
EXACT = HERE.parent
spec = importlib.util.spec_from_file_location('owner_existing_producer_contracts',
    EXACT / 'producer-registration-disabled/test_disabled_registration_contract.py')
producer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(producer)
sha = producer.sha
MANIFEST = json.loads((HERE / 'sourcehash.json').read_bytes())
REPO = producer.existing.REPO
rebound = producer.rebound
test_retained_positive_contract_with_exact_v7_and_current_ci_bytes = (
    producer.test_retained_positive_contract_with_exact_v7_and_current_ci_bytes)
test_old_uninstalled_proposal_is_rejected_even_with_rehashed_git_blob = (
    producer.test_old_uninstalled_proposal_is_rejected_even_with_rehashed_git_blob)
test_pending_installation_pin_and_disabled_execution_fail_closed = (
    producer.test_pending_installation_pin_and_disabled_execution_fail_closed)


@pytest.fixture(scope='module')
def modules(tmp_path_factory):
    generator = producer.modules.__wrapped__(tmp_path_factory)
    values = next(generator)
    patch = HERE / MANIFEST['overlay']['filename']
    assert sha(patch.read_bytes()) == MANIFEST['overlay']['sha256']
    for row in MANIFEST['overlay']['files']:
        raw = (values['candidate'] / row['path']).read_bytes()
        assert {'bytes': len(raw), 'sha256': sha(raw)} == row['before_owner_overlay']
    producer.apply_exact(patch, values['candidate'])
    for row in MANIFEST['overlay']['files']:
        raw = (values['candidate'] / row['path']).read_bytes()
        assert {'bytes': len(raw), 'sha256': sha(raw)} == row['candidate']
        assert raw == (HERE / row['candidate_filename']).read_bytes()
    yield values
    with pytest.raises(StopIteration):
        next(generator)


def test_all_25_pins_match_exact_published_source_with_only_two_changes():
    owner = MANIFEST['owner_source']
    ids = subprocess.check_output(['git', '-C', str(REPO), 'show', '-s',
        '--format=%H%n%T%n%P', owner['commit']], timeout=10).decode().splitlines()
    assert ids == [owner['commit'], owner['tree'], owner['sole_parent']]
    old = json.loads((EXACT / 'profile.disabled.json').read_bytes())['implementation']['code']
    actual = {name: sha(subprocess.check_output(['git', '-C', str(REPO), 'show',
        owner['commit'] + ':' + name], timeout=10)) for name in old}
    assert len(actual) == 25 and actual == owner['code_sha256']
    changed = {name for name in old if old[name] != actual[name]}
    assert changed == {'scripts/cloud_release_assets.py', 'scripts/cloud_windows_acceptance.py'}
    assert sum(old[name] == actual[name] for name in old) == 23


def test_owner_overlay_only_updates_identity_and_two_hashes(modules):
    owner = MANIFEST['owner_source']
    old = json.loads((EXACT / 'profile.disabled.json').read_bytes())
    expected = copy.deepcopy(old)
    expected['producer']['workflow_sha256'] = MANIFEST['producer_workflow_sha256']
    expected['implementation']['commit'] = owner['commit']
    expected['implementation']['tree'] = owner['tree']
    for row in owner['changed_owner_code_pins']:
        expected['implementation']['code'][row['path']] = row['after_sha256']
    actual = json.loads((HERE / 'profile.disabled.json').read_bytes())
    assert actual == expected
    before = (EXACT / 'derived-workflow.disabled.yml').read_bytes()
    after = (HERE / 'derived-workflow.disabled.yml').read_bytes()
    assert after == before.replace(owner['sole_parent'].encode(), owner['commit'].encode(), 1)
    workflow = yaml.load(after, Loader=yaml.BaseLoader)
    assert workflow['jobs']['derived_package']['if'] == '${{ false }}'
    assert workflow['jobs']['derived_package']['steps'][0]['with']['ref'] == owner['commit']
    assert workflow['permissions'] == {'contents': 'read', 'actions': 'read'}
    assert 'secrets.' not in after.decode()
    assert modules['policy']['producer_policy']['workflow_sha256'] == actual['producer']['workflow_sha256']


def test_all_authority_flags_false_and_installation_fields_still_blank(modules):
    profile = json.loads((HERE / 'profile.disabled.json').read_bytes())
    assert all(profile[key] is False for key in ('enabled', 'signing_allowed', 'key_handoff_approved',
        'package_assembly_approved', 'fixed_stage_approved', 'windows_rehearsal_qualified',
        'temporary_root_approved', 'promotion_allowed'))
    assert all(profile[key]['commit'] == profile[key]['tree'] == profile[key]['ref'] == ''
        for key in ('producer', 'root_signing', 'stage'))
    assert modules['policy']['execution_enabled'] is False
    assert all(v is False for v in modules['policy']['authorizations'].values())
    assert modules['policy']['required_ci'][0]['workflow_sha256'] == MANIFEST['owner_source']['ci_sha256']
    assert modules['policy']['required_ci'][0]['required_job_names'] == [
        'windows-a', 'windows-b', 'windows-c', 'postgres-server', 'postgres-publication', 'postgres-coverage']


def test_shared_actual_controller_entry_rejects_new_disabled_profile_before_native_work(tmp_path):
    entry = REPO / 'scripts/cloud_derived_package_owner.py'
    assert sha(entry.read_bytes()) == MANIFEST['owner_source']['code_sha256']['scripts/cloud_derived_package_owner.py']
    scratch = tmp_path / 'public-temp'
    path = scratch / 'costflow-derived-approval/profile.json'
    path.parent.mkdir(parents=True)
    path.write_bytes((HERE / 'profile.disabled.json').read_bytes())
    result = subprocess.run([sys.executable, '-I', '-B', str(entry), 'controller-preflight',
        '--policy', str(path), '--policy-sha256', sha(path.read_bytes())],
        env={'PATH': os.environ['PATH'], 'RUNNER_TEMP': str(scratch), 'PYTHONDONTWRITEBYTECODE': '1'},
        capture_output=True, timeout=20)
    assert result.returncode == 2 and json.loads(result.stdout)['reason_code'] == 'DERIVED_DISABLED'
    assert list(path.parent.iterdir()) == [path] and not (scratch / 'costflow-derived-owner').exists()


def test_layer_provenance_is_immutable_and_has_no_future_self_pin():
    parent = json.loads((EXACT / 'sourcehash.json').read_bytes())
    assert parent['owner_source_successor']['sha256'] == sha((HERE / 'sourcehash.json').read_bytes())
    for row in MANIFEST['immutable_prior_layers'].values():
        if isinstance(row, dict):
            raw = (HERE / row['filename']).read_bytes()
            assert {'bytes': len(raw), 'sha256': sha(raw)} == {k: row[k] for k in ('bytes', 'sha256')}
    assert MANIFEST['producer_workflow_sha256'] == 'e53066c044c9c817c921098c24c2a53c12df32a32efa777cfae6e9c2bf8d7a39'
    assert all(MANIFEST[key] is None for key in ('installed_producer_commit', 'installed_producer_tree',
        'installed_signing_commit', 'installed_signing_tree'))
    assert MANIFEST['is_signing_or_producer_installation_identity'] is False
    assert MANIFEST['native_or_activation_approval_supplied'] is False

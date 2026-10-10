"""Reuse existing rejection contracts on an inert registration/hash successor."""
from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
EXACT = HERE.parent
spec = importlib.util.spec_from_file_location('disabled_registration_existing_tests',
    EXACT / 'test_exact_install_contract.py')
existing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(existing)
retained = existing.retained
globals().update({name: value for name, value in vars(retained).items()
    if name.startswith('test_') or name == 'rebound'})
sha = existing.sha
MANIFEST = json.loads((HERE / 'sourcehash.json').read_bytes())


def apply_exact(patch, destination):
    result = subprocess.run(['patch', '--batch', '--forward', '--fuzz=0', '-p1', '-i', str(patch)],
        cwd=destination, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    output = (result.stdout + result.stderr).lower()
    assert all(word not in output for word in (b'offset', b'fuzz', b'reject', b'failed'))


@pytest.fixture(scope='module')
def modules(tmp_path_factory):
    # The existing fixture verifies all 41 originals and the accepted patch's
    # ten output hashes before this separate two-value overlay is applied.
    generator = existing.modules.__wrapped__(tmp_path_factory)
    values = next(generator)
    overlay = HERE / MANIFEST['signing_binding_overlay']['filename']
    assert sha(overlay.read_bytes()) == MANIFEST['signing_binding_overlay']['sha256']
    apply_exact(overlay, values['candidate'])
    for row in MANIFEST['signing_binding_overlay']['changes']:
        raw = (values['candidate'] / row['path']).read_bytes()
        assert {'bytes': len(raw), 'sha256': sha(raw)} == row['successor']
    values['policy'] = json.loads((values['candidate'] / 'scripts/cloud_fixed_signing_policy.json').read_bytes())
    values['workflow'] = (HERE / MANIFEST['producer_source']['candidate_filename']).read_bytes()
    assert sha(values['workflow']) == values['policy']['producer_policy']['workflow_sha256']
    yield values
    with pytest.raises(StopIteration):
        next(generator)


def test_exact_producer_patch_preserves_original_eligibility_and_permissions(modules, tmp_path):
    producer = modules['producer']
    source = MANIFEST['producer_source']
    before = (producer / source['path']).read_bytes()
    assert {'bytes': len(before), 'sha256': sha(before)} == source['base']
    target = tmp_path / source['path']
    target.parent.mkdir(parents=True)
    target.write_bytes(before)
    patch = HERE / MANIFEST['producer_registration_patch']['filename']
    assert sha(patch.read_bytes()) == MANIFEST['producer_registration_patch']['sha256']
    apply_exact(patch, tmp_path)
    after = target.read_bytes()
    assert after == modules['workflow']
    assert after.replace(b'    if: >-\n      false &&\n', b'    if: >-\n', 1) == before
    old = yaml.load(before, Loader=yaml.BaseLoader)
    candidate = yaml.load(after, Loader=yaml.BaseLoader)
    expression = candidate['jobs']['unsigned_product']['if']
    assert expression == 'false && ' + old['jobs']['unsigned_product']['if']
    candidate['jobs']['unsigned_product']['if'] = old['jobs']['unsigned_product']['if']
    assert candidate == old  # Inputs, steps, eligibility, permissions and limits.


def test_old_uninstalled_proposal_is_rejected_even_with_rehashed_git_blob(modules, rebound):
    integration, _ = rebound
    values = integration.sample(modules['source'])
    integration.derive(modules['source'], values)  # Exact new bytes accepted as an inert fixture.
    old = (modules['producer'] / MANIFEST['producer_source']['path']).read_bytes()
    values[3]['producer_workflow'] = integration.blob(integration.PRODUCER_PATH, old)
    with pytest.raises(modules['source'].gate.PreparationError) as caught:
        integration.derive(modules['source'], values)
    assert caught.value.code == 'FIXED_SOURCE_WORKFLOW_CHANGED'


def test_separate_overlay_changes_only_two_hashes_and_preserves_all_false_authorities(modules):
    digest = sha(modules['workflow'])
    policy = modules['policy']
    old_policy = json.loads((EXACT / 'exe-policy.disabled.json').read_bytes())
    expected = copy.deepcopy(old_policy)
    expected['producer_policy']['workflow_sha256'] = digest
    assert policy == expected
    assert policy['execution_enabled'] is False and all(v is False for v in policy['authorizations'].values())
    assert policy['producer_policy']['code_commit'] == ''
    profile = json.loads((modules['candidate'] / 'docs/derived-package-owner/profile.disabled.json').read_bytes())
    old_profile = json.loads((EXACT / 'profile.disabled.json').read_bytes())
    expected = copy.deepcopy(old_profile)
    expected['producer']['workflow_sha256'] = digest
    assert profile == expected
    assert all(profile[k] is False for k in ('enabled', 'signing_allowed', 'key_handoff_approved',
        'package_assembly_approved', 'fixed_stage_approved', 'windows_rehearsal_qualified',
        'temporary_root_approved', 'promotion_allowed'))
    assert all(profile[k]['commit'] == profile[k]['tree'] == '' for k in ('producer', 'root_signing', 'stage'))
    assert policy['required_ci'][0]['workflow_sha256'] == MANIFEST['required_ci_sha256']
    assert policy['required_ci'][0]['required_job_names'] == MANIFEST['required_ci_jobs']


def test_existing_disabled_producer_policy_stops_before_control_or_native_io(modules, monkeypatch):
    producer = retained.load_module('disabled_registration_producer',
        modules['producer'] / 'scripts/generic_producer/producer.py')
    policy = json.loads((modules['producer'] / 'scripts/generic_producer/policy.json').read_bytes())

    def forbidden(*args, **kwargs):
        raise AssertionError('disabled policy reached control or native work')

    monkeypatch.setattr(producer, 'verify_preimport_code', forbidden)
    request = {'source_commit': 'e' * 40, 'authorization_batch': 'f' * 64}
    with pytest.raises(producer.ProducerError) as caught:
        producer.verify_authority(policy, {}, request, {}, platform='win32')
    assert caught.value.code == 'GENERIC_EXECUTION_DISABLED'


def test_manifests_reconcile_successor_without_self_referential_identity():
    parent = json.loads((EXACT / 'sourcehash.json').read_bytes())
    successor = parent['producer_registration_successor']
    assert successor['sha256'] == sha((HERE / 'sourcehash.json').read_bytes())
    assert successor['candidate_workflow'] == MANIFEST['producer_source']['candidate']
    assert all(MANIFEST[key] is None for key in ('installed_producer_commit', 'installed_producer_tree',
        'installed_producer_ref', 'installed_signing_commit', 'installed_signing_tree'))
    assert MANIFEST['review_base']['commit'] == 'a56431b8168c18f7cba99a70d3e821e7a99c9717'
    assert MANIFEST['producer_policy_unchanged']['pins_include_own_policy_or_workflow'] is False
    accepted = (EXACT / 'disabled-next-install.patch').read_bytes()
    assert len(accepted) == 16647 and sha(accepted) == MANIFEST['signing_base']['accepted_patch_unchanged']['sha256']
    assert parent['patch']['sha256'] == '8c5dcf835aef93bcf5decf83c368f6536c97193c6f208262cfa685aaf8a70896'
    assert len(MANIFEST['signing_binding_overlay']['changes']) == 2

"""Preparation contracts only; fixture bytes are never launched or signed."""
import copy
import hashlib
import json
import zipfile

import pytest
import yaml

from scripts import cloud_unsigned_product as product
from scripts import release_226_feed as feed
from scripts import release_signing_preflight as signing


def test_prepared_workflow_remains_disabled_and_one_bounded_job():
    workflow = yaml.safe_load((product.ROOT / '.github/workflows/cloud-unsigned-product.yml').read_text())
    assert workflow['on'] == {'push': {'branches': [product.REF.removeprefix('refs/heads/')]}}
    assert workflow['permissions'] == {'contents': 'read', 'actions': 'read'}
    assert set(workflow['jobs']) == {'unsigned_product'}
    job = workflow['jobs']['unsigned_product']
    assert job['if'].startswith('false &&')
    assert job['runs-on'] == 'windows-2025' and job['timeout-minutes'] == 40
    assert all(value == '' for name, value in job['env'].items() if name.startswith('FROZEN_'))
    uploads = [step for step in job['steps'] if step.get('uses', '').startswith('actions/upload-artifact@')]
    assert len(uploads) == 1 and uploads[0]['with']['retention-days'] == 1
    assert uploads[0]['with']['compression-level'] == 0
    serialized = json.dumps(workflow)
    assert 'secrets.' not in serialized and 'cache@' not in serialized
    assert 'build-unsigned' in serialized and '--staging-dir' not in serialized
    approval = json.loads((product.ROOT / 'scripts/cloud_unsigned_product_approval.json').read_text())
    assert approval['enabled'] is False and approval['zero_spend_approved'] is False
    assert approval['source'] == {'commit': '', 'tree': ''}


@pytest.fixture
def allocation(tmp_path, monkeypatch):
    packet = {'schema': 'costflow.unsigned_product_approval.v1', 'enabled': False,
              'source': {'commit': 'a'*40, 'tree': 'b'*40}, 'limits': product.LIMITS,
              'zero_spend_approved': False, 'billing_evidence_sha256': ''}
    monkeypatch.setattr(product, 'packet', lambda: copy.deepcopy(packet))
    monkeypatch.setattr(product.sys, 'platform', 'win32')
    monkeypatch.setattr(product, 'verify_run_once', lambda context: None)
    event = tmp_path / 'event.json'
    event.write_text(json.dumps({'created': True, 'deleted': False, 'forced': False,
                                'before': '0'*40, 'after': 'c'*40, 'ref': product.REF}))
    context = {'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': signing.REPOSITORY,
               'GITHUB_EVENT_NAME': 'push', 'GITHUB_REF': product.REF, 'GITHUB_ACTOR': 'justintanghx',
               'GITHUB_TRIGGERING_ACTOR': 'justintanghx', 'GITHUB_RUN_ATTEMPT': '1',
               'RUNNER_OS': 'Windows', 'RUNNER_ENVIRONMENT': 'github-hosted',
               'GITHUB_SHA': 'c'*40, 'GITHUB_EVENT_PATH': str(event)}
    approved = copy.deepcopy(packet)
    approved.update(enabled=True, zero_spend_approved=True, billing_evidence_sha256='d'*64)
    return approved, context, event


def test_exact_future_allocation_is_consistency_only(allocation):
    product.verify_packet(*allocation[:2])
    assert not any(product.FALSE_FLAGS.values())


@pytest.mark.parametrize('change', ['disabled', 'spend', 'billing', 'limits', 'source', 'extra',
                                  'actor', 'retry', 'ref', 'workflow', 'created', 'before', 'forced'])
def test_unapproved_or_repeated_native_allocation_is_refused(allocation, change):
    approval, context, path = allocation
    if change in {'disabled', 'spend'}:
        approval['enabled' if change == 'disabled' else 'zero_spend_approved'] = False
    elif change == 'billing':
        approval['billing_evidence_sha256'] = ''
    elif change == 'limits':
        approval['limits']['max_runs'] = 2
    elif change == 'source':
        approval['source']['commit'] = 'f'*40
    elif change == 'extra':
        approval['allow_install'] = True
    elif change in {'actor', 'retry', 'ref', 'workflow'}:
        key = {'actor': 'GITHUB_TRIGGERING_ACTOR', 'retry': 'GITHUB_RUN_ATTEMPT',
               'ref': 'GITHUB_REF', 'workflow': 'GITHUB_SHA'}[change]
        context[key] = 'wrong'
    else:
        event = json.loads(path.read_text())
        event[change] = {'created': False, 'before': 'e'*40, 'forced': True}[change]
        path.write_text(json.dumps(event))
    with pytest.raises(RuntimeError):
        product.verify_packet(approval, context)


@pytest.fixture
def transport(tmp_path):
    payload = tmp_path / 'payload'
    payload.mkdir()
    (payload / 'CostFlow.exe').write_bytes(b'MZ synthetic, never executed')
    (payload / 'data.dat').write_bytes(b'public synthetic data')
    source = tmp_path / 'source.zip'
    with zipfile.ZipFile(source, 'w') as archive:
        archive.writestr('public.txt', 'synthetic source')
    metadata = {'experiment.json': b'{"signing_intake_eligible":false}\n'}
    return tmp_path / 'transport.zip', payload, source, metadata, signing.inventory_rows(payload)


def test_complete_transport_is_read_back_with_exact_provenance(transport):
    result = product.make_transport(*transport)
    assert result['all_members_reopened'] is True
    assert result['sha256'] == hashlib.sha256(transport[0].read_bytes()).hexdigest()
    with zipfile.ZipFile(transport[0]) as archive:
        assert set(archive.namelist()) == {'source.zip', 'experiment.json', 'payload/CostFlow.exe', 'payload/data.dat'}


def test_transport_rejects_mutation_during_final_input_readback(transport, monkeypatch):
    destination, payload, *_ = transport
    original = signing.inventory_rows
    calls = 0

    def reread(path):
        nonlocal calls
        rows = original(path)
        if path == payload:
            calls += 1
            if calls == 2:
                with zipfile.ZipFile(destination) as archive:
                    members = {name: archive.read(name) for name in archive.namelist()}
                members['payload/data.dat'] = b'changed after member readback'
                with zipfile.ZipFile(destination, 'w') as archive:
                    for name, raw in members.items():
                        archive.writestr(name, raw)
        return rows

    monkeypatch.setattr(signing, 'inventory_rows', reread)
    with pytest.raises(product.ProductError):
        product.make_transport(*transport)


@pytest.mark.parametrize('change', ['payload', 'source_cap', 'payload_cap', 'transport_cap', 'metadata', 'private', 'link'])
def test_transport_caps_and_unsafe_inputs_block_upload(transport, monkeypatch, change):
    destination, payload, source, metadata, rows = transport
    if change == 'payload':
        (payload / 'data.dat').write_bytes(b'changed')
    elif change in {'source_cap', 'payload_cap', 'transport_cap'}:
        key = {'source_cap': 'source_archive_bytes', 'payload_cap': 'payload_bytes', 'transport_cap': 'transport_bytes'}[change]
        monkeypatch.setitem(product.LIMITS, key, 1)
    elif change == 'metadata':
        metadata['secret.log'] = b'excluded'
    elif change == 'private':
        (payload / 'synthetic.pfx').write_bytes(b'no key material')
    else:
        (payload / 'alias').symlink_to(payload / 'data.dat')
    with pytest.raises((RuntimeError, signing.PreparationError)):
        product.make_transport(destination, payload, source, metadata, rows)


def test_candidate_version_is_explicit_and_production_feed_remains_strict():
    row = {'PackageId': 'CostFlow', 'Version': product.VERSION, 'Type': 'Full',
           'FileName': 'CostFlow-'+product.VERSION+'-full.nupkg', 'Size': 1,
           'SHA1': 'a'*40, 'SHA256': 'b'*64}
    assert feed._validate_asset(row, label='candidate', candidate_prerelease=True)['Version'] == product.VERSION
    with pytest.raises(feed.FeedReadbackError):
        feed._validate_asset(row, label='production')
    with pytest.raises(ValueError):
        feed.release_versions(product.VERSION, '2.4.6')
    assert feed.release_versions() == ('2.4.6', '2.4.5')


def test_rc_policy_only_extends_preparation_version():
    policy = json.loads((product.ROOT / 'scripts/cloud_signing_policy.json').read_text())
    policy['source']['release_version'] = product.VERSION
    signing.check_policy(policy)
    for version in ['2.4.7-beta.1', '2.4.7-rc.0', '2.4.7-rc.01', '2.4.7-rc.1+secret']:
        policy['source']['release_version'] = version
        with pytest.raises(signing.PreparationError):
            signing.check_policy(policy)


@pytest.mark.parametrize('change', ['none', 'duplicate', 'retry', 'head', 'actor', 'token', 'api'])
def test_run_history_blocks_ref_recreation_before_dependencies(monkeypatch, change):
    context = {'GITHUB_TOKEN': 'SYNTHETIC_ONLY', 'GITHUB_RUN_ID': '123', 'GITHUB_SHA': 'c'*40}
    run = {'id': 123, 'run_attempt': 1, 'event': 'push', 'head_sha': 'c'*40,
           'head_branch': product.REF.removeprefix('refs/heads/'),
           'path': '.github/workflows/cloud-unsigned-product.yml',
           'actor': {'login': 'justintanghx'}, 'triggering_actor': {'login': 'justintanghx'}}
    runs = {'total_count': 1, 'workflow_runs': [run]}
    if change == 'duplicate':
        runs['total_count'] = 2
    elif change in {'retry', 'head', 'actor'}:
        run[{'retry': 'run_attempt', 'head': 'head_sha', 'actor': 'actor'}[change]] = {
            'retry': 2, 'head': 'd'*40, 'actor': {'login': 'someone'}}[change]
    elif change == 'token':
        context.pop('GITHUB_TOKEN')
    def response(transport, url, headers, deadline, *, stage, retries):
        assert url.endswith('branch=cloud%2Funsigned-product-activation-v5&per_page=2')
        assert stage == 'unsigned-run-history' and retries == []
        if change == 'api':
            raise RuntimeError('SYNTHETIC_TOKEN_MUST_NOT_LEAK')
        return runs
    monkeypatch.setattr(product.acquisition, '_json_response', response)
    if change == 'none':
        product.verify_run_once(context)
    else:
        with pytest.raises(product.ProductError) as error:
            product.verify_run_once(context)
        assert 'SYNTHETIC' not in str(error.value)


def test_combined_artifact_budget_reserves_outer_zip_within_240_mib():
    assert product.LIMITS["transport_bytes"] == 238 * 1024 * 1024
    assert product.LIMITS["upload_reserved_bytes"] == 240 * 1024 * 1024
    assert product.LIMITS["upload_reserved_bytes"] - product.LIMITS["transport_bytes"] == 2 * 1024 * 1024
    workflow = (product.ROOT / ".github/workflows/cloud-unsigned-product.yml").read_text()
    assert "$limit = 249561088" in workflow


@pytest.mark.parametrize('count', [1, 2])
def test_run_history_uses_real_bounded_reader_and_rejects_consumed_allocation(monkeypatch, count):
    """Exercise the integrated reader contract with no network or real token."""
    run = {'id': 123, 'run_attempt': 1, 'event': 'push', 'head_sha': 'c' * 40,
           'head_branch': product.REF.removeprefix('refs/heads/'),
           'path': '.github/workflows/cloud-unsigned-product.yml',
           'actor': {'login': 'justintanghx'}, 'triggering_actor': {'login': 'justintanghx'}}
    payload = json.dumps({'total_count': count, 'workflow_runs': [run] * count}).encode()
    calls = []

    class Response:
        status = 200
        headers = {}

        def __init__(self):
            self.remaining = payload

        def read(self, limit):
            chunk, self.remaining = self.remaining[:limit], self.remaining[limit:]
            return chunk

        def close(self):
            pass

    class Transport:
        def open(self, url, headers, timeout):
            assert url.endswith('branch=cloud%2Funsigned-product-activation-v5&per_page=2')
            assert 0 < timeout <= 30
            calls.append(url)
            return Response()

    monkeypatch.setattr(product.acquisition, 'HttpTransport', Transport)
    context = {'GITHUB_TOKEN': 'SYNTHETIC_ONLY', 'GITHUB_RUN_ID': '123', 'GITHUB_SHA': 'c' * 40}
    if count == 1:
        product.verify_run_once(context)
    else:
        with pytest.raises(product.ProductError) as caught:
            product.verify_run_once(context)
        assert caught.value.code == 'UNSIGNED_PRODUCT_RUN_ALLOCATION_ALREADY_CONSUMED'
    assert len(calls) == 1

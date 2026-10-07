"""New static-install/control/admission contracts; all Git/API/finance is synthetic."""
import base64
import copy
import datetime as dt
import json
import math
import re
import socket
import subprocess
import sys

import pytest
import test_cloud_shipping_observation as prior
import yaml

from scripts import cloud_shipping_admission as admission
from scripts import cloud_shipping_observation as qa


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(socket.socket, 'connect', lambda *a: pytest.fail('Real network forbidden'))


@pytest.fixture
def prepared(monkeypatch):
    monkeypatch.setattr(qa.cloud_dev, 'check_source', lambda *a: {'clean': True})
    return qa.prepare_static(prior.SOURCE, prior.SOURCE_TREE)


def budget(prepared, **changes):
    value = dict(prepared.plan['admission_policy']['fixed_fields'])
    value.update(checked_utc=prior.NOW.strftime('%Y-%m-%dT%H:%M:%SZ'),
                 fresh_free_units_remaining=541.7,
                 artifact_existing_bytes=prepared.plan['retained_ledger_preparation']['artifact_cumulative_floor_bytes'],
                 reservation_ledger={'schema': 'costflow.resource_reservation_ledger.v1',
                     'source': 'owner-reviewed-actual-ledger', 'owner_login': qa.OWNER,
                     'checked_utc': prior.NOW.strftime('%Y-%m-%dT%H:%M:%SZ'),
                     'basis': 'official-remaining-before-reservations',
                     'entries': [{'reservation_id': 'synthetic-approved-reservation',
                                  'free_units': prepared.plan['admission_policy']['existing_reservations_floor_units'],
                                  'purpose': 'approved-existing-work'},
                                 {'reservation_id': qa.BRANCH, 'free_units': 40, 'purpose': 'this-observation'}]})
    value.update(changes)
    return json.dumps(value, indent=2).encode()


class InstalledApi(prior.FakeApi):
    def __init__(self, prepared, clock, fault=None):
        super().__init__(prepared, clock, fault)
        self.old_refs_hash = qa.sha256(json.dumps(self.refs, sort_keys=True).encode())
        self.refs[qa.BRANCH_REF] = ('commit', prior.NEW_COMMIT)
        self.tag = True
        self.static_blob = qa.git_blob_sha(prepared.template)
        self.blobs[self.static_blob] = prepared.template
        self.entries[qa.PREPARED_PATH] = ('100644', 'blob', self.static_blob)
        self.sent_inputs = None

    def request(self, method, path, body=None, allowed=(200,)):
        if path.endswith('/attempts/1/jobs?per_page=100&page=1'):
            status, value = super().request(method, path, body, allowed)
            value['jobs'][0]['steps'].insert(0, {'name': 'Original clock and externally reviewed free resource admission', 'conclusion': 'success'})
            return status, value
        if method == 'GET' and path.startswith(qa.ROOT + '/git/trees/'):
            self.calls.append((method, path, None))
            sha = path.rsplit('/', 1)[1].split('?')[0]
            entries = self.base_entries if sha == qa.BASE_TREE else copy.deepcopy(self.entries)
            if self.fault == 'installed_drift' and sha != qa.BASE_TREE:
                entries['authority.json'] = ('100644', 'blob', 'a' * 40)
            return 200, {'sha': sha, 'truncated': self.fault == 'truncated',
                         'tree': [{'path': p, 'mode': v[0], 'type': v[1], 'sha': v[2]} for p, v in entries.items()]}
        if method == 'POST':
            assert path == qa.ROOT + f'/actions/workflows/{qa.WORKFLOW_ID}/dispatches'
            assert set(body) == {'ref', 'inputs'} and body['ref'] == qa.BRANCH
            assert set(body['inputs']) == {'resource_admission_json', 'resource_admission_sha256'}
            raw = body['inputs']['resource_admission_json'].encode()
            assert qa.sha256(raw) == body['inputs']['resource_admission_sha256']
            self.sent_inputs = copy.deepcopy(body['inputs'])
            try:
                # The retained legacy fixture consumes its historical tag shape.
                # The real new branch and exact inputs were asserted above.
                return super().request(method, path, {'ref': qa.TAG, 'inputs': {}}, allowed)
            finally:
                self.calls[-1] = (method, path, copy.deepcopy(body))
        return super().request(method, path, body, allowed)

    def run(self, run_id=prior.RUN_ID):
        value = super().run(run_id)
        value['head_branch'] = qa.BRANCH
        value['path'] = qa.PREPARED_PATH + '@' + qa.BRANCH_REF
        return value

    def binding(self):
        return json.dumps({'schema': 'costflow.shipping_observation_installation.v2',
            'repository': qa.REPO, 'workflow_id': qa.WORKFLOW_ID, 'ref_type': 'branch', 'ref_name': qa.BRANCH, 'ref': qa.BRANCH_REF,
            'base_commit': qa.BASE_COMMIT, 'base_tree': qa.BASE_TREE,
            'source_commit': self.prepared.source_commit, 'source_tree': self.prepared.source_tree,
            'template_sha256': qa.STATIC_TEMPLATE_SHA256, 'owner_reviewed': True,
            'input_registration_one_attempt_approved': True, 'installed_commit': prior.NEW_COMMIT,
            'installed_tree': prior.NEW_TREE, 'installed_blob': self.static_blob,
            'old_refs_sha256': self.old_refs_hash}).encode()


def run(prepared, tmp_path, fault=None, raw=None, reader=True, clock=None):
    clock = clock or prior.Clock()
    api = InstalledApi(prepared, clock, fault)
    if reader is True:
        git_api = qa.ReadOnlyPreflightApi(api)
    else:
        git_api = reader
    receipt = tmp_path / 'dispatch.json'
    state = qa.dispatch_installed(prepared, budget(prepared) if raw is None else raw,
        api.binding(), api, receipt, git_api=git_api, confirmed=True, clock=clock)
    assert json.loads(receipt.read_bytes()) == state
    return state, api, receipt


def test_installed_static_branch_dispatches_once_with_exact_env_inputs(prepared, tmp_path):
    state, api, _ = run(prepared, tmp_path)
    assert state['status'] == 'completed' and state['observed_goal_workflow_succeeded']
    assert state['posts_attempted'] == state['posts_confirmed'] == ['dispatch'] and len(api.posts) == 1
    assert api.sent_inputs['resource_admission_json'].encode() == budget(prepared)
    assert state['admission_sha256'] == state['budget_raw_sha256'] == qa.sha256(budget(prepared))
    assert all(not state[k] for k in ('functional_passed', 'formal_trust_acceptance_qualified', 'release_qualified'))
    assert state['main_and_old_refs_unchanged']
    assert all(not path.startswith(qa.SOURCE_ROOT + '/') for _, path, _ in api.calls)
    assert sum(path == qa.ROOT + '/git/matching-refs/' for _, path, _ in api.calls) >= 3
    assert state['ref_type'] == 'branch' and state['ref_name'] == qa.BRANCH and state['ref'] == qa.BRANCH_REF
    assert 'tag' not in state


@pytest.mark.parametrize('fault', ['missing-branch', 'moved-branch', 'same-name-tag', 'extra-ref', 'old-ref-drift'])
def test_exact_branch_and_all_old_refs_required_before_post(prepared, tmp_path, fault):
    clock = prior.Clock()
    api = InstalledApi(prepared, clock)
    binding = api.binding()
    if fault == 'missing-branch':
        api.refs.pop(qa.BRANCH_REF)
    elif fault == 'moved-branch':
        api.refs[qa.BRANCH_REF] = ('commit', 'a' * 40)
    elif fault == 'same-name-tag':
        api.refs['refs/tags/' + qa.BRANCH] = ('commit', prior.NEW_COMMIT)
        # Even a binding that counted the ambiguous tag cannot permit it.
        value = json.loads(binding)
        value['old_refs_sha256'] = qa.sha256(json.dumps({k: v for k, v in api.refs.items() if k != qa.BRANCH_REF}, sort_keys=True).encode())
        binding = json.dumps(value).encode()
    elif fault == 'extra-ref':
        api.refs['refs/heads/extra-installation-branch'] = ('commit', prior.NEW_COMMIT)
    else:
        api.refs['refs/tags/costflow-signing-fixed-v4'] = ('commit', 'a' * 40)
    state = qa.dispatch_installed(prepared, budget(prepared), binding, api, tmp_path / 'blocked.json',
        git_api=qa.ReadOnlyPreflightApi(api), confirmed=True, clock=clock)
    assert state['failure'] == 'refs-drift' and api.posts == []


@pytest.mark.parametrize('fault', ['branch-moved', 'branch-deleted', 'same-name-tag'])
def test_ref_drift_after_uncertain_post_never_redispatches(prepared, tmp_path, fault):
    clock = prior.Clock()
    api = InstalledApi(prepared, clock, 'uncertain_dispatch')
    original = api.request

    def request(method, path, *a, **k):
        if path.endswith('/git/matching-refs/') and api.dispatched:
            if fault == 'branch-moved':
                api.refs[qa.BRANCH_REF] = ('commit', 'a' * 40)
            elif fault == 'branch-deleted':
                api.refs.pop(qa.BRANCH_REF, None)
            else:
                api.refs['refs/tags/' + qa.BRANCH] = ('commit', prior.NEW_COMMIT)
        return original(method, path, *a, **k)

    api.request = request
    receipt = tmp_path / 'uncertain.json'
    state = qa.dispatch_installed(prepared, budget(prepared), api.binding(), api, receipt,
        git_api=qa.ReadOnlyPreflightApi(api), confirmed=True, clock=clock)
    assert state['failure'] == 'refs-drift' and len(api.posts) == 1
    before = len(api.calls)
    resumed = qa.resume_dispatch(prepared, api, receipt, git_api=qa.ReadOnlyPreflightApi(api), clock=clock)
    assert resumed['failure'] == 'refs-drift' and len(api.posts) == 1
    assert all(method == 'GET' for method, _, _ in api.calls[before:])


@pytest.mark.parametrize(('field', 'value'), [('schema', 'costflow.shipping_observation_installation.v1'),
    ('ref_type', 'tag'), ('ref', qa.TAG_REF), ('ref', 'refs/heads/main'), ('ref_name', 'other'),
    ('ref', 'refs/heads/qa-shipping-observed-unqualified-20261007-v4')])
def test_old_or_other_ref_installation_binding_rejected_without_requests(prepared, tmp_path, field, value):
    clock = prior.Clock()
    api = InstalledApi(prepared, clock)
    binding = json.loads(api.binding())
    binding[field] = value
    if field == 'schema':
        for key in ('ref_type', 'ref_name', 'ref'):
            binding.pop(key)
        binding['tag'] = qa.TAG
    state = qa.dispatch_installed(prepared, budget(prepared), json.dumps(binding).encode(), api,
        tmp_path / 'binding.json', git_api=qa.ReadOnlyPreflightApi(api), confirmed=True, clock=clock)
    assert state['failure'] == 'installation' and api.calls == []


@pytest.mark.parametrize('fault', ['legacy-tag', 'tag-ref', 'main-ref', 'consumed-v4', 'other-name'])
def test_old_or_other_ref_receipt_rejected_before_get(prepared, tmp_path, fault):
    _, api, receipt = run(prepared, tmp_path)
    value = json.loads(receipt.read_bytes())
    if fault == 'legacy-tag':
        value['schema'] = 'costflow.shipping_observation_dispatch.v1'
        for key in ('ref_type', 'ref_name', 'ref'):
            value.pop(key)
        value['tag'] = qa.TAG
    elif fault == 'tag-ref':
        value['ref'] = qa.TAG_REF
    elif fault == 'main-ref':
        value['ref'] = 'refs/heads/main'
    elif fault == 'consumed-v4':
        value['ref'] = 'refs/heads/qa-shipping-observed-unqualified-20261007-v4'
    else:
        value['ref_name'] = 'other'
    raw = json.dumps(value).encode()
    receipt.write_bytes(raw)
    before = len(api.calls)
    with pytest.raises(qa.Blocked, match='journal'):
        qa.resume_dispatch(prepared, api, receipt, git_api=qa.ReadOnlyPreflightApi(api), clock=prior.Clock())
    assert len(api.calls) == before and receipt.read_bytes() == raw


@pytest.mark.parametrize(('field', 'value'), [('path', qa.PREPARED_PATH + '@' + qa.TAG_REF),
    ('path', qa.PREPARED_PATH + '@refs/heads/main'), ('head_branch', 'main'), ('head_branch', 'other'),
    ('head_branch', 'qa-shipping-observed-unqualified-20261007-v4')])
def test_tag_or_other_branch_run_identity_cannot_qualify(prepared, tmp_path, field, value):
    clock = prior.Clock()
    api = InstalledApi(prepared, clock)
    original = api.run

    def wrong(run_id=prior.RUN_ID):
        result = original(run_id)
        result[field] = value
        return result

    api.run = wrong
    state = qa.dispatch_installed(prepared, budget(prepared), api.binding(), api, tmp_path / 'wrong-run.json',
        git_api=qa.ReadOnlyPreflightApi(api), confirmed=True, clock=clock)
    assert state['failure'] == 'run-identity' and len(api.posts) == 1 and not state['observed_goal_workflow_succeeded']


@pytest.mark.parametrize('status', [401, 403, 404, None])
def test_missing_contents_read_fails_closed_without_fallback_or_post(prepared, tmp_path, status):
    class Denied:
        calls = []

        def request(self, method, path, **kwargs):
            self.calls.append((method, path))
            raise qa.ApiFailure(status)

    denied = Denied()
    state, api, _ = run(prepared, tmp_path, reader=qa.ReadOnlyPreflightApi(denied))
    assert state['status'] == 'blocked' and state['failure'] == 'git-read-unavailable'
    assert state['http_status'] == status and api.posts == [] and state['posts_attempted'] == []
    assert len(denied.calls) == 1 and denied.calls[0][0] == 'GET'


def test_read_adapter_is_required_and_owner_receipt_cannot_replace_it(prepared, tmp_path):
    state, api, _ = run(prepared, tmp_path, reader=None)
    assert state['failure'] == 'git-read-adapter-required' and api.calls == [] and api.posts == []


def test_git_read_failure_after_dispatch_can_only_resume_gets(prepared, tmp_path):
    clock = prior.Clock()
    api = InstalledApi(prepared, clock)

    class Reader:
        def request(self, method, path, **kwargs):
            if api.dispatched:
                raise qa.ApiFailure(403)
            return api.request(method, path, **kwargs)

    receipt = tmp_path / 'accepted-then-read-failed.json'
    state = qa.dispatch_installed(prepared, budget(prepared), api.binding(), api, receipt,
        git_api=qa.ReadOnlyPreflightApi(Reader()), confirmed=True, clock=clock)
    assert state['failure'] == 'git-read-unavailable' and len(api.posts) == 1
    before = len(api.calls)
    resumed = qa.resume_dispatch(prepared, api, receipt, git_api=qa.ReadOnlyPreflightApi(api), clock=clock)
    assert resumed['status'] == 'completed' and len(api.posts) == 1
    assert all(method == 'GET' for method, _, _ in api.calls[before:])


@pytest.mark.parametrize('conclusion', ['failure', 'skipped', None])
def test_observed_goal_requires_first_step_admission_success(prepared, tmp_path, conclusion):
    clock = prior.Clock()
    api = InstalledApi(prepared, clock)
    original = api.request

    def request(method, path, *a, **k):
        status, value = original(method, path, *a, **k)
        if path.endswith('/attempts/1/jobs?per_page=100&page=1'):
            value['jobs'][0]['steps'][0]['conclusion'] = conclusion
        return status, value

    api.request = request
    state = qa.dispatch_installed(prepared, budget(prepared), api.binding(), api, tmp_path / 'admission.json',
        git_api=qa.ReadOnlyPreflightApi(api), confirmed=True, clock=clock)
    assert state['status'] == 'completed' and not state['observed_goal_workflow_succeeded']
    assert len(api.posts) == 1 and not state['release_qualified']


@pytest.mark.parametrize('fault', ['installed_drift', 'parent_drift', 'truncated', 'main_drift', 'existing_run', 'expired_artifact', 'stale_after_preflight'])
def test_live_installation_preflight_blocks_all_posts(prepared, tmp_path, fault):
    state, api, _ = run(prepared, tmp_path, fault)
    assert state['status'] == 'blocked' and api.posts == []


@pytest.mark.parametrize('path', ['/git/blobs', '/git/trees', '/git/commits', '/git/refs'])
def test_control_and_read_adapter_both_refuse_git_writes(path):
    class Never:
        def request(self, *a, **k):
            pytest.fail('Forbidden path reached transport')

    with pytest.raises(qa.Blocked, match='control-api-path'):
        qa.ControlApi(Never()).request('POST', qa.ROOT + path, {})
    with pytest.raises(qa.Blocked, match='git-read-path'):
        qa.ReadOnlyPreflightApi(Never()).request('POST', qa.ROOT + path, {})


@pytest.mark.parametrize('fault', ['uncertain_dispatch', 'dispatch204', 'dispatch_body', 'duplicate_run', 'wrong_run', 'switch_run', 'terminal_main_drift'])
def test_new_control_preserves_single_attempt_and_run_identity(prepared, tmp_path, fault):
    state, api, receipt = run(prepared, tmp_path, fault)
    assert len(api.posts) == 1 and state['posts_attempted'] == ['dispatch']
    assert not state['release_qualified']
    if fault in {'uncertain_dispatch', 'dispatch204', 'dispatch_body'}:
        assert state['status'] == 'completed'
        before = len(api.posts)
        resumed = qa.resume_dispatch(prepared, api, receipt, git_api=qa.ReadOnlyPreflightApi(api), clock=prior.Clock())
        assert resumed['status'] == 'completed' and len(api.posts) == before
    else:
        assert not state['observed_goal_workflow_succeeded']


@pytest.mark.parametrize(('elapsed', 'failure'), [(301, 'admission-age'), (1500, 'deadline')])
def test_static_dispatch_rechecks_after_intent_fsync(prepared, tmp_path, monkeypatch, elapsed, failure):
    clock = prior.Clock()
    original = qa.Journal.save
    errors = []
    original_post = qa.DispatchCoordinator.post
    delayed = False

    def save(journal):
        nonlocal delayed
        original(journal)
        if not delayed and journal.state['uncertain_post'] == 'dispatch':
            delayed = True
            clock.sleep(elapsed)

    def post(worker, *a, **k):
        try:
            return original_post(worker, *a, **k)
        except qa.Blocked as error:
            errors.append(str(error))
            raise

    monkeypatch.setattr(qa.Journal, 'save', save)
    monkeypatch.setattr(qa.DispatchCoordinator, 'post', post)
    state, api, receipt = run(prepared, tmp_path, 'no_run', clock=clock)
    assert delayed and errors == [failure] and api.posts == []
    assert state['posts_attempted'] == ['dispatch'] and state['uncertain_post'] == 'dispatch'
    with pytest.raises(qa.Blocked, match='journal-exists'):
        qa.dispatch_installed(prepared, budget(prepared), api.binding(), api, receipt,
                             git_api=qa.ReadOnlyPreflightApi(api), confirmed=True, clock=clock)
    clock.seconds = 0
    resumed = qa.resume_dispatch(prepared, api, receipt, git_api=qa.ReadOnlyPreflightApi(api), clock=clock)
    assert resumed['status'] == 'uncertain' and api.posts == [] and not api.dispatched


def test_static_template_uses_identical_admission_engine_before_checkout(prepared):
    workflow = yaml.load(prepared.template, Loader=yaml.BaseLoader)
    gate = workflow['jobs']['observed_unqualified']['steps'][0]
    code = base64.b64decode(re.search(r"FromBase64String\('([^']+)'\)", gate['run'])[1])
    assert qa.sha256(code) == prepared.plan['admission_engine']['sha256']
    assert json.loads(gate['env']['COSTFLOW_ADMISSION_POLICY_JSON']) == prepared.plan['admission_policy']
    assert '${{' not in gate['run'] and set(workflow['on']) == {'workflow_dispatch'}
    assert '__C_FRESH' not in prepared.template.decode()
    assert workflow['jobs']['observed_unqualified']['steps'][1]['uses'].startswith('actions/checkout@')
    guard = workflow['jobs']['observed_unqualified']['if']
    assert "github.ref == '" + qa.BRANCH_REF + "'" in guard
    assert "github.workflow_ref == '" + qa.REPO + '/' + qa.PREPARED_PATH + '@' + qa.BRANCH_REF + "'" in guard
    assert 'refs/tags/' not in guard and 'github.workflow_sha == github.sha' in guard


def test_v5_pins_diagnostic_code_and_preserves_complete_consumed_ledger(prepared):
    plan = prepared.plan
    assert qa.BRANCH == 'qa-shipping-observed-unqualified-20261007-v5'
    controls = plan['controls']
    workflow = yaml.load(prepared.template, Loader=yaml.BaseLoader)
    env = workflow['jobs']['observed_unqualified']['env']
    assert env['FROZEN_SOURCE_SHA'] == controls['commit'] and env['FROZEN_SOURCE_TREE'] == controls['tree']
    diagnostic_commit = '68acd28b14f438219d27017eb4775cf1c0d3cdbd'
    assert controls['commit'] == 'a329ca08e151e491cdaa859d4f5df772fd648768'
    assert controls['tree'] == '5c5752d83a70c64df19e18d34fd7fdecc4137ea5'
    ledger = plan['retained_ledger_preparation']
    units = {entry['reservation_id']: entry['free_units'] for entry in ledger['entries']}
    assert units == {'approved-existing-other-reservations-20261006': 252.7,
        'signing-retained-22-windows-minutes-20261006': 44,
        'consumed-v1-pending-official-charge-37560214001': 2,
        'consumed-v2-pending-official-charge-37562285388': 6,
        'consumed-v3-pending-official-charge-37564573983': 8,
        'consumed-v4-pending-official-charge-37567103511': 8}
    assert math.fsum(units.values()) == plan['admission_policy']['existing_reservations_floor_units'] == 320.7
    assert ledger['new_observation_units_reserved_once'] == 40
    assert ledger['total_units_including_new_observation'] == 360.7
    assert ledger['artifact_cumulative_floor_bytes'] == 470096535
    assert plan['consumed_v4_observation']['new_artifact_bytes'] == 940
    assert plan['consumed_v4_observation']['repeat_or_branch_update_allowed'] is False
    assert plan['diagnostic_goal']['source_fix_commit'] == diagnostic_commit
    assert plan['diagnostic_goal']['root_cause_fix_claimed'] is False


def embedded_validator(prepared):
    gate = yaml.load(prepared.template, Loader=yaml.BaseLoader)['jobs']['observed_unqualified']['steps'][0]
    code = base64.b64decode(re.search(r"FromBase64String\('([^']+)'\)", gate['run'])[1])
    namespace = {'__name__': 'embedded_validation_test'}
    exec(compile(code, '<static-runner-admission>', 'exec'), namespace)
    return namespace


@pytest.mark.parametrize(('field', 'value'), [
    ('owner_reviewed', 1), ('old_signing_triggers_disjoint', 'true'), ('signing_minutes_cap', 35.0),
    ('observation_free_units_required', True), ('official_stop_usage', 'No'), ('official_budget_usd', 1),
    ('official_billable_usd', True), ('usage_source', 'invented'), ('artifact_existing_bytes', 1.0),
    ('artifact_existing_bytes', True), ('artifact_existing_bytes', 486539264),
    ('fresh_free_units_remaining', 292.6), ('fresh_free_units_remaining', '541.7'),
    ('fresh_free_units_remaining', float('inf')), ('fresh_free_units_remaining', float('nan')),
    ('checked_utc', '2026-10-06T17:54:59Z'), ('checked_utc', '2026-10-06T18:00:01Z'),
    ('checked_utc', '2026-10-06T18:00:00+00:00'), ('checked_utc', '2026-02-30T18:00:00Z')])
def test_runner_and_client_reject_same_bad_fields(prepared, tmp_path, field, value):
    raw = budget(prepared, **{field: value})
    runner = embedded_validator(prepared)
    with pytest.raises(admission.AdmissionError) as client_error:
        admission.validate(raw, prior.NOW, prepared.plan['admission_policy'])
    with pytest.raises(runner['AdmissionError']) as runner_error:
        runner['validate'](raw, prior.NOW, prepared.plan['admission_policy'])
    assert str(client_error.value) == str(runner_error.value)
    state, api, _ = run(prepared, tmp_path, raw=raw)
    assert state['failure'] == str(client_error.value) and api.calls == []


@pytest.mark.parametrize('fault', ['duplicate-id', 'missing-observation', 'double-observation', 'below-floor', 'wrong-owner',
    'wrong-source', 'wrong-utc', 'wrong-basis', 'bool-units', 'extra-entry-field'])
def test_live_ledger_cannot_double_count_or_reduce_retained_floor(prepared, fault):
    value = json.loads(budget(prepared))
    ledger = value['reservation_ledger']
    entries = ledger['entries']
    if fault == 'duplicate-id':
        entries.append(copy.deepcopy(entries[0]))
    elif fault == 'missing-observation':
        entries.pop()
    elif fault == 'double-observation':
        entries[1]['free_units'] = 80
    elif fault == 'below-floor':
        entries[0]['free_units'] = prepared.plan['admission_policy']['existing_reservations_floor_units'] - 0.1
    elif fault == 'bool-units':
        entries[0]['free_units'] = True
    elif fault == 'extra-entry-field':
        entries[0]['secret'] = 'synthetic-sensitive'
    else:
        key = {'wrong-owner': 'owner_login', 'wrong-source': 'source', 'wrong-utc': 'checked_utc', 'wrong-basis': 'basis'}[fault]
        ledger[key] = 'invalid'
    raw = json.dumps(value).encode()
    runner = embedded_validator(prepared)
    with pytest.raises(admission.AdmissionError) as client_error:
        admission.validate(raw, prior.NOW, prepared.plan['admission_policy'])
    with pytest.raises(runner['AdmissionError']) as runner_error:
        runner['validate'](raw, prior.NOW, prepared.plan['admission_policy'])
    assert str(client_error.value) == str(runner_error.value)


def test_real_ledger_can_increase_reservations_without_historical_balance_constant(prepared):
    value = json.loads(budget(prepared))
    increased = prepared.plan['admission_policy']['existing_reservations_floor_units'] + 47.3
    value['reservation_ledger']['entries'][0]['free_units'] = increased
    value['fresh_free_units_remaining'] = increased + 40
    raw = json.dumps(value).encode()
    assert admission.validate(raw, prior.NOW, prepared.plan['admission_policy']) == value
    value['fresh_free_units_remaining'] = increased + 39.9
    with pytest.raises(admission.AdmissionError, match='admission-budget'):
        admission.validate(json.dumps(value).encode(), prior.NOW, prepared.plan['admission_policy'])


@pytest.mark.parametrize('mutation', ['duplicate-root', 'duplicate-ledger', 'nonfinite', 'unknown-field', 'utf16', 'oversized'])
def test_both_engines_reject_invalid_json_and_encoding(prepared, mutation):
    raw = budget(prepared)
    if mutation == 'duplicate-root':
        raw = raw.replace(b'{', b'{"owner_reviewed":true,', 1)
    elif mutation == 'duplicate-ledger':
        raw = raw.replace(b'"reservation_ledger": {', b'"reservation_ledger": {"schema":"invalid",', 1)
    elif mutation == 'nonfinite':
        raw = raw.replace(b'541.7', b'1e999')
    elif mutation == 'unknown-field':
        raw = raw.replace(b'{', b'{"secret":"synthetic-sensitive",', 1)
    elif mutation == 'utf16':
        raw = raw.decode().encode('utf-16')
    else:
        raw = b' ' * 8193
    runner = embedded_validator(prepared)
    with pytest.raises(admission.AdmissionError) as client_error:
        admission.validate(raw, prior.NOW, prepared.plan['admission_policy'])
    with pytest.raises(runner['AdmissionError']) as runner_error:
        runner['validate'](raw, prior.NOW, prepared.plan['admission_policy'])
    assert str(client_error.value) == str(runner_error.value)


@pytest.mark.parametrize('bad_hash', [False, True])
def test_actual_embedded_entry_reads_only_env_and_sanitizes_output(prepared, bad_hash):
    gate = yaml.load(prepared.template, Loader=yaml.BaseLoader)['jobs']['observed_unqualified']['steps'][0]
    code = base64.b64decode(re.search(r"FromBase64String\('([^']+)'\)", gate['run'])[1]).decode()
    value = json.loads(budget(prepared))
    now = dt.datetime.now(dt.UTC)
    value['checked_utc'] = value['reservation_ledger']['checked_utc'] = now.strftime('%Y-%m-%dT%H:%M:%SZ')
    policy = copy.deepcopy(prepared.plan['admission_policy'])
    policy['artifact_expiry_utc'] = (now + dt.timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
    raw = json.dumps(value).encode()
    environment = {'RESOURCE_ADMISSION_JSON': raw.decode(), 'RESOURCE_ADMISSION_SHA256': '0' * 64 if bad_hash else qa.sha256(raw),
                   'COSTFLOW_ADMISSION_POLICY_JSON': json.dumps(policy)}
    result = subprocess.run([sys.executable, '-c', code], env=environment, capture_output=True, text=True, timeout=10)
    output = json.loads(result.stdout)
    assert result.returncode == (1 if bad_hash else 0) and output['admission_validated'] is not bad_hash
    assert 'synthetic-approved-reservation' not in result.stdout and 'fresh_free_units_remaining' not in result.stdout


def test_legacy_live_apply_is_blocked_before_credentials_or_api(monkeypatch, capsys):
    monkeypatch.setattr(qa.os, 'environ', {})
    assert qa.main(['--source-commit', prior.SOURCE, '--source-tree', prior.SOURCE_TREE, '--apply']) == 1
    assert json.loads(capsys.readouterr().out)['failure'] == 'owner-installation-required-use-dispatch-only'


def test_legacy_tag_observe_cli_is_retired_before_credentials(monkeypatch, capsys):
    monkeypatch.setattr(qa.os, 'environ', {})
    monkeypatch.setattr(qa, 'GitHubApi', lambda *_: pytest.fail('No credential adapter'))
    assert qa.main(['--source-commit', prior.SOURCE, '--source-tree', prior.SOURCE_TREE, '--observe-only']) == 1
    assert json.loads(capsys.readouterr().out)['failure'] == 'legacy-tag-observation-retired-use-dispatch-only'


def test_static_prepare_is_credential_free_and_does_not_claim_live_readiness(prepared, monkeypatch, capsys):
    monkeypatch.setattr(qa.os, 'environ', {})
    monkeypatch.setattr(qa, 'GitHubApi', lambda *a: pytest.fail('API constructed during offline preparation'))
    assert qa.main(['--source-commit', prior.SOURCE, '--source-tree', prior.SOURCE_TREE, '--dispatch-only']) == 0
    output = json.loads(capsys.readouterr().out)
    assert output['offline_prepared'] and output['network_requests'] == 0 and not output['ready_for_fresh_budget']


def test_retired_legacy_preparation_cannot_claim_budget_readiness(prepared, monkeypatch, capsys):
    monkeypatch.setattr(qa.os, 'environ', {})
    monkeypatch.setattr(qa, 'GitHubApi', lambda *a: pytest.fail('API constructed for historical preparation'))
    assert qa.main(['--source-commit', prior.SOURCE, '--source-tree', prior.SOURCE_TREE]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output['legacy_apply_retired'] and output['use_dispatch_only'] and not output['ready_for_fresh_budget']


def test_invalid_dispatch_budget_never_reads_credential_or_constructs_adapter(prepared, tmp_path, monkeypatch, capsys):
    api = InstalledApi(prepared, prior.Clock())
    binding = tmp_path / 'owner-installation.json'
    binding.write_bytes(api.binding())
    raw = budget(prepared, checked_utc='2026-10-06T17:00:00Z')
    budget_path = tmp_path / 'stale.json'
    budget_path.write_bytes(raw)
    receipt = tmp_path / 'no-journal.json'
    monkeypatch.setattr(qa.Clock, 'now', lambda: prior.NOW)
    monkeypatch.setattr(qa.os, 'environ', {})
    monkeypatch.setattr(qa, 'GitHubApi', lambda *a: pytest.fail('Invalid budget constructed adapter'))
    assert qa.main(['--source-commit', prior.SOURCE, '--source-tree', prior.SOURCE_TREE, '--dispatch-only',
        '--installation', str(binding), '--budget', str(budget_path), '--receipt', str(receipt),
        '--confirm', qa.DISPATCH_CONFIRM, '--apply']) == 1
    assert json.loads(capsys.readouterr().out)['failure'] == 'admission-age' and not receipt.exists()


@pytest.mark.parametrize('status', [400, 401, 403, 404, 409, 422])
def test_definite_dispatch_rejection_blocks_and_cannot_resume(prepared, tmp_path, status):
    clock = prior.Clock()
    api = InstalledApi(prepared, clock)
    original = api.request

    def rejected(method, path, *a, **k):
        if method == 'POST':
            api.calls.append((method, path, None))
            api.posts.append(path)
            raise qa.ApiFailure(status)
        return original(method, path, *a, **k)

    api.request = rejected
    receipt = tmp_path / 'rejection.json'
    state = qa.dispatch_installed(prepared, budget(prepared), api.binding(), api, receipt,
        git_api=qa.ReadOnlyPreflightApi(api), confirmed=True, clock=clock)
    assert state['status'] == 'blocked' and state['dispatch_http_status'] == status and len(api.posts) == 1
    before = len(api.calls)
    with pytest.raises(qa.Blocked, match='dispatch-rejected'):
        qa.resume_dispatch(prepared, api, receipt, git_api=qa.ReadOnlyPreflightApi(api), clock=clock)
    assert len(api.calls) == before


def test_dispatch_process_interrupt_resumes_only_gets(prepared, tmp_path):
    clock = prior.Clock()
    api = InstalledApi(prepared, clock)
    original = api.request

    def interrupted(method, path, *a, **k):
        result = original(method, path, *a, **k)
        if method == 'POST':
            raise KeyboardInterrupt('synthetic interruption')
        return result

    api.request = interrupted
    receipt = tmp_path / 'interrupted.json'
    with pytest.raises(KeyboardInterrupt):
        qa.dispatch_installed(prepared, budget(prepared), api.binding(), api, receipt,
            git_api=qa.ReadOnlyPreflightApi(api), confirmed=True, clock=clock)
    api.request = original
    state = json.loads(receipt.read_bytes())
    assert state['uncertain_post'] == 'dispatch' and state['posts_attempted'] == ['dispatch'] and len(api.posts) == 1
    before = len(api.calls)
    resumed = qa.resume_dispatch(prepared, api, receipt, git_api=qa.ReadOnlyPreflightApi(api), clock=clock)
    assert resumed['status'] == 'completed' and all(method == 'GET' for method, _, _ in api.calls[before:])
    assert len(api.posts) == 1

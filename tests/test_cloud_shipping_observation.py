"""Offline only: synthetic API/Git objects/UTC, never real credentials or Signing."""
import base64
import copy
import datetime as dt
import io
import json
import socket

import pytest
import yaml

from scripts import cloud_shipping_observation as qa

SOURCE = 'c' * 40
SOURCE_TREE = 'd' * 40
NOW = dt.datetime(2026, 10, 6, 18, 0, tzinfo=dt.UTC)
NEW_TREE = 'e' * 40
NEW_COMMIT = 'f' * 40
RUN_ID = 123456


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    monkeypatch.setattr(socket.socket, 'connect', lambda *args: pytest.fail('Real network forbidden in coordinator tests'))


class Clock:
    def __init__(self):
        self.seconds = 0

    def now(self):
        return NOW + dt.timedelta(seconds=self.seconds)

    def monotonic(self):
        return self.seconds

    def sleep(self, seconds):
        self.seconds += seconds


@pytest.fixture
def prepared(monkeypatch):
    monkeypatch.setattr(qa.cloud_dev, 'check_source', lambda *args: {'clean': True})
    return qa.prepare(SOURCE, SOURCE_TREE)


def budget(prepared, **changes):
    value = dict(prepared.plan['resource_admission_required_schema'])
    value.update(checked_utc=NOW.strftime('%Y-%m-%dT%H:%M:%SZ'), fresh_free_units_remaining=541.7,
                 artifact_existing_bytes=470095595, official_billable_usd=0, official_budget_usd=0,
                 official_stop_usage='Yes', unledgered_conservative_reserve_units_kept=252.7,
                 this_observation_units_reserved_once=40)
    value.update(changes)
    return json.dumps(value, indent=2).encode()


class FakeApi:
    def __init__(self, prepared, clock, fault=None):
        self.prepared, self.clock, self.fault = prepared, clock, fault
        self.calls, self.posts = [], []
        self.blobs, self.tag, self.rendered, self.dispatched, self.jobs_read, self.list_reads = {}, False, None, False, False, 0
        self.refs = {'refs/heads/main': ('commit', qa.BASE_COMMIT), 'refs/tags/costflow-signing-fixed-v4': ('commit', '1' * 40)}
        old = {
            qa.FIXED_PATH: b'name: Old fixed\non: workflow_dispatch\njobs:\n  sign:\n    if: owner\n',
            qa.PREPARED_PATH: b'name: Old prepared\non:\n  workflow_dispatch: {}\njobs:\n  sign:\n    if: ${{ false && owner }}\n',
            '.github/workflows/.gitattributes': b'*.yml text eol=lf\n',
            'authority.json': b'{"immutable":true}',
        }
        self.entries = {'.github': ('040000', 'tree', '2' * 40), '.github/workflows': ('040000', 'tree', '3' * 40)}
        for path, raw in old.items():
            sha = qa.git_blob_sha(raw)
            self.blobs[sha] = raw
            self.entries[path] = ('100644', 'blob', sha)
        self.base_entries = copy.deepcopy(self.entries)

    def tree(self, sha):
        return {'sha': sha, 'truncated': False, 'tree': [{'path': p, 'mode': v[0], 'type': v[1], 'sha': v[2]} for p, v in self.entries.items()]}

    def blob(self, sha):
        raw = self.blobs[sha]
        return {'sha': sha, 'size': len(raw), 'encoding': 'base64', 'content': base64.b64encode(raw).decode()}

    def run(self, run_id=RUN_ID):
        actor = {'login': qa.OWNER, 'id': qa.OWNER_ID}
        return {'id': run_id, 'workflow_id': qa.WORKFLOW_ID, 'run_attempt': 1, 'event': 'workflow_dispatch',
                'head_sha': NEW_COMMIT, 'head_branch': qa.TAG, 'path': qa.PREPARED_PATH,
                'repository': {'full_name': qa.REPO}, 'head_repository': {'full_name': qa.REPO},
                'actor': actor, 'triggering_actor': actor, 'created_at': NOW.isoformat(),
                'status': 'completed', 'conclusion': 'failure' if self.fault == 'run_failed' else 'success'}

    def request(self, method, path, body=None, allowed=(200,)):
        self.calls.append((method, path, copy.deepcopy(body)))
        if method == 'POST':
            self.posts.append(path)
            stage = {'/git/blobs': 'blob', '/git/trees': 'tree', '/git/commits': 'commit', '/git/refs': 'tag'}.get(path.removeprefix(qa.ROOT), 'dispatch')
            if self.fault == 'uncertain_' + stage:
                if stage == 'dispatch':
                    self.dispatched = True
                raise qa.ApiFailure()
            if stage == 'blob':
                self.rendered = base64.b64decode(body['content'])
                sha = qa.git_blob_sha(self.rendered)
                self.blobs[sha] = self.rendered
                return 201, {'sha': sha if self.fault != 'blob_drift' else 'a' * 40}
            if stage == 'tree':
                assert body['base_tree'] == qa.BASE_TREE and len(body['tree']) == 1
                row = body['tree'][0]
                assert row['path'] == qa.PREPARED_PATH and row['mode'] == '100644' and row['type'] == 'blob'
                self.entries[qa.PREPARED_PATH] = ('100644', 'blob', row['sha'])
                if self.fault == 'tree_drift':
                    self.entries['authority.json'] = ('100644', 'blob', 'a' * 40)
                return 201, {'sha': NEW_TREE}
            if stage == 'commit':
                assert body['parents'] == [qa.BASE_COMMIT] and body['tree'] == NEW_TREE
                return 201, {'sha': NEW_COMMIT}
            if stage == 'tag':
                assert body == {'ref': qa.TAG_REF, 'sha': NEW_COMMIT}
                self.tag = True
                self.refs[qa.TAG_REF] = ('commit', NEW_COMMIT)
                return 201, self.ref()
            assert path == qa.ROOT + f'/actions/workflows/{qa.WORKFLOW_ID}/dispatches'
            assert body == {'ref': qa.TAG, 'inputs': {}}
            self.dispatched = True
            if self.fault == 'dispatch204':
                return 204, None
            if self.fault == 'dispatch_body':
                return 200, {'workflow_run_id': True}
            return 200, {'workflow_run_id': RUN_ID, 'run_url': 'https://api.github.com' + qa.ROOT + f'/actions/runs/{RUN_ID}',
                         'html_url': f'https://github.com/{qa.REPO}/actions/runs/{RUN_ID}'}
        if self.fault == '404' and path == '/user':
            raise qa.ApiFailure(404)
        if path == '/user':
            return 200, {'login': qa.OWNER, 'id': qa.OWNER_ID if self.fault != 'actor' else 1}
        if path == qa.ROOT:
            return 200, {'full_name': qa.REPO, 'default_branch': 'main', 'owner': {'id': qa.OWNER_ID}}
        if path == qa.ROOT + '/actions/workflows?per_page=100&page=1':
            value = {'total_count': 2, 'workflows': [{'id': 374600393, 'path': qa.FIXED_PATH, 'state': 'active'}, {'id': qa.WORKFLOW_ID, 'path': qa.PREPARED_PATH, 'state': 'active'}]}
            if self.fault == 'workflow_inventory':
                value['total_count'] = 3
            return 200, value
        if path == qa.ROOT + f'/actions/workflows/{qa.WORKFLOW_ID}':
            return 200, {'id': qa.WORKFLOW_ID, 'path': qa.PREPARED_PATH if self.fault != 'registration' else qa.FIXED_PATH, 'state': 'active'}
        if path.startswith(qa.SOURCE_ROOT + '/git/commits/'):
            sha = path.rsplit('/', 1)[1]
            tree = {qa.MATERIAL_COMMIT: qa.MATERIAL_TREE, SOURCE: SOURCE_TREE, self.prepared.plan['controls']['commit']: self.prepared.plan['controls']['tree']}[sha]
            return 200, {'sha': sha, 'tree': {'sha': tree if self.fault != 'remote_source' else 'a' * 40}}
        if path.startswith(qa.ROOT + '/git/commits/'):
            sha = path.rsplit('/', 1)[1]
            if sha == qa.BASE_COMMIT:
                return 200, {'sha': sha, 'tree': {'sha': qa.BASE_TREE if self.fault != 'base' else 'a' * 40}}
            return 200, {'sha': sha, 'tree': {'sha': NEW_TREE}, 'parents': [{'sha': qa.BASE_COMMIT if self.fault != 'parent_drift' else 'a' * 40}]}
        if path.startswith(qa.ROOT + '/git/trees/'):
            sha = path.rsplit('/', 1)[1].split('?')[0]
            value = self.tree(sha)
            if self.fault == 'truncated':
                value['truncated'] = True
            if self.fault in {'automatic_trigger', 'false_or_true'}:
                raw = b'on:\n  push: {}\njobs: {}\n' if self.fault == 'automatic_trigger' else b'on: workflow_dispatch\njobs:\n  sign:\n    if: false || true\n'
                key = qa.git_blob_sha(raw)
                self.blobs[key] = raw
                for row in value['tree']:
                    if row['path'] == (qa.FIXED_PATH if self.fault == 'automatic_trigger' else qa.PREPARED_PATH):
                        row['sha'] = key
            return 200, value
        if path.startswith(qa.ROOT + '/git/blobs/'):
            return 200, self.blob(path.rsplit('/', 1)[1])
        if path == qa.ROOT + '/git/matching-refs/':
            if self.fault == 'stale_after_preflight':
                self.clock.seconds = 301
            refs = dict(self.refs)
            if self.fault == 'main_drift' or self.fault == 'late_main_drift' and self.posts or self.fault == 'terminal_main_drift' and self.jobs_read:
                refs['refs/heads/main'] = ('commit', 'a' * 40)
            if self.fault == 'existing_tag':
                refs[qa.TAG_REF] = ('commit', NEW_COMMIT)
            return 200, [{'ref': p, 'object': {'type': obj[0], 'sha': obj[1]}} for p, obj in refs.items()]
        if path == qa.ROOT + '/git/ref/tags/' + qa.TAG:
            return 200, self.ref()
        if path.startswith(qa.ROOT + '/actions/runs?'):
            return 200, {'total_count': 1 if self.fault == 'existing_run' else 0, 'workflow_runs': []}
        if path == qa.ROOT + '/actions/artifacts/11406935685':
            frozen = self.prepared.plan['frozen_existing_inputs']['artifact']
            return 200, {'id': frozen['artifact_id'], 'expired': self.fault == 'expired_artifact', 'expires_at': frozen['expiry_utc'], 'name': frozen['artifact_name']}
        if path.startswith(qa.ROOT + f'/actions/workflows/{qa.WORKFLOW_ID}/runs?'):
            self.list_reads += 1
            if self.fault == 'delayed_listing' and self.list_reads == 1:
                return 200, {'total_count': 0, 'workflow_runs': []}
            if self.fault == 'no_run':
                self.clock.seconds = 1495
                return 200, {'total_count': 0, 'workflow_runs': []}
            runs = [self.run()]
            if self.fault == 'duplicate_run' or self.fault == 'terminal_duplicate' and self.jobs_read:
                runs.append(self.run(RUN_ID + 1))
            if self.fault == 'wrong_run':
                runs[0]['head_sha'] = 'a' * 40
            if self.fault == 'wrong_actor':
                runs[0]['actor'] = {'id': 7, 'login': 'other'}
            if self.fault == 'bool_attempt':
                runs[0]['run_attempt'] = True
            return 200, {'total_count': len(runs), 'workflow_runs': runs}
        if path == qa.ROOT + f'/actions/runs/{RUN_ID}':
            value = self.run()
            if self.fault == 'switch_run':
                value['id'] += 1
            if self.fault == 'run_failed':
                value['conclusion'] = 'failure'
            return 200, value
        if path.endswith('/attempts/1/jobs?per_page=100&page=1'):
            self.jobs_read = True
            names = ['Shipping observation; functional result remains unqualified',
                     'Check observed diagnostic goal without changing functional acceptance',
                     'Select the one bounded generated safe summary']
            return 200, {'total_count': 2 if self.fault == 'two_jobs' else 1,
                'jobs': [{'run_id': RUN_ID, 'name': 'observed_unqualified', 'status': 'completed', 'conclusion': 'success',
                          'labels': ['windows-2025'], 'steps': [{'name': n, 'conclusion': 'failure' if self.fault == 'goal_failed' else 'success'} for n in names]}]}
        raise AssertionError('Unexpected synthetic API path')

    def ref(self):
        return {'ref': qa.TAG_REF, 'object': {'type': 'commit', 'sha': NEW_COMMIT}}


def run(prepared, tmp_path, fault=None, raw=None, confirmed=True, clock=None):
    clock = clock or Clock()
    api = FakeApi(prepared, clock, fault)
    path = tmp_path / 'one-shot.json'
    state = qa.coordinate(prepared, budget(prepared) if raw is None else raw, api, path, confirmed=confirmed, clock=clock)
    assert json.loads(path.read_bytes()) == state
    return state, api, path


def test_full_fake_chain_changes_only_prepared_and_dispatches_once(prepared, tmp_path):
    state, api, _ = run(prepared, tmp_path)
    assert state['status'] == 'completed' and state['observed_goal_workflow_succeeded'] is True
    assert len(api.posts) == 5 and state['posts_attempted'] == list(qa.STAGES) == state['posts_confirmed']
    assert state['run_id'] == RUN_ID and state['main_and_old_refs_unchanged'] is True
    assert not state['functional_passed'] and not state['formal_trust_acceptance_qualified'] and not state['release_qualified']
    assert api.refs['refs/heads/main'] == ('commit', qa.BASE_COMMIT)
    assert api.entries[qa.FIXED_PATH] == api.base_entries[qa.FIXED_PATH]
    assert api.entries['authority.json'] == api.base_entries['authority.json']
    workflow = yaml.load(api.rendered, Loader=yaml.BaseLoader)
    raw = workflow['jobs']['observed_unqualified']['steps'][0]['env']['RESOURCE_ADMISSION_JSON'].encode()
    assert qa.sha256(raw) == state['admission_sha256']
    assert json.loads(raw) == json.loads(budget(prepared))
    assert all('/secrets' not in p and '/environments' not in p for _, p, _ in api.calls)
    assert all(method in {'GET', 'POST'} for method, _, _ in api.calls)


@pytest.mark.parametrize('fault', ['404', 'actor', 'workflow_inventory', 'registration', 'remote_source', 'base', 'truncated',
    'automatic_trigger', 'false_or_true', 'main_drift', 'existing_tag', 'existing_run', 'expired_artifact', 'stale_after_preflight'])
def test_preflight_failure_is_zero_post(prepared, tmp_path, fault):
    state, api, _ = run(prepared, tmp_path, fault)
    assert state['status'] == 'blocked' and api.posts == [] and state['posts_attempted'] == []


@pytest.mark.parametrize('stage', ['blob', 'dispatch'])
@pytest.mark.parametrize(('elapsed', 'failure'), [(301, 'budget-age'), (1500, 'deadline')])
def test_fsync_exhausts_write_window_without_sending_or_reposting(prepared, tmp_path, monkeypatch, stage, elapsed, failure):
    clock = Clock()
    original_fsync = qa.os.fsync
    original_post = qa.Coordinator.post
    delayed = False
    write_failures = []

    def delayed_fsync(fd):
        nonlocal delayed
        original_fsync(fd)
        persisted = json.loads(qa.os.pread(fd, 65536, 0))
        if not delayed and persisted['stage'] == stage and persisted['uncertain_post'] == stage:
            delayed = True
            clock.sleep(elapsed)

    def tracked_post(worker, *args, **kwargs):
        try:
            return original_post(worker, *args, **kwargs)
        except qa.Blocked as error:
            write_failures.append(str(error))
            raise

    monkeypatch.setattr(qa.os, 'fsync', delayed_fsync)
    monkeypatch.setattr(qa.Coordinator, 'post', tracked_post)
    state, api, receipt = run(prepared, tmp_path, fault='no_run' if stage == 'dispatch' else None, clock=clock)
    sent = qa.STAGES.index(stage)
    assert delayed and write_failures == [failure] and state['status'] == 'uncertain'
    assert state['failure'] == ('observation-deadline' if stage == 'dispatch' else failure)
    assert len(api.posts) == sent and not api.dispatched
    assert state['posts_attempted'] == list(qa.STAGES[:sent + 1])
    assert state['posts_confirmed'] == list(qa.STAGES[:sent]) and state['uncertain_post'] == stage
    assert state['run_id'] is None and not state['observed_goal_workflow_succeeded']
    before = len(api.calls)
    with pytest.raises(qa.Blocked, match='journal-exists'):
        qa.coordinate(prepared, budget(prepared), api, receipt, confirmed=True, clock=clock)
    assert len(api.calls) == before
    if stage == 'blob':
        with pytest.raises(qa.Blocked, match='journal'):
            qa.resume_observation(prepared, api, receipt, clock=clock)
        assert len(api.calls) == before
    else:
        api.fault = 'no_run'
        clock.seconds = 0
        resumed = qa.resume_observation(prepared, api, receipt, clock=clock)
        assert resumed['status'] == 'uncertain' and resumed['failure'] == 'observation-deadline'
        assert all(method == 'GET' for method, _, _ in api.calls[before:])
    assert len(api.posts) == sent and not api.dispatched


@pytest.mark.parametrize(('field', 'value'), [('checked_utc', '2026-10-06T17:54:59Z'), ('checked_utc', '2026-10-06T18:00:01Z'),
    ('checked_utc', 'not-utc'), ('fresh_free_units_remaining', 292.6), ('fresh_free_units_remaining', float('nan')),
    ('artifact_existing_bytes', True), ('artifact_existing_bytes', 470095595.0), ('artifact_existing_bytes', 486539264),
    ('observation_windows_minutes_cap', 20.0), ('owner_reviewed', 1), ('official_billable_usd', 1),
    ('official_budget_usd', 1), ('official_stop_usage', 'No'), ('this_observation_units_reserved_once', 80)])
def test_bad_budget_blocks_even_gets(prepared, tmp_path, field, value):
    state, api, _ = run(prepared, tmp_path, raw=budget(prepared, **{field: value}))
    assert state['status'] == 'blocked' and api.calls == []


@pytest.mark.parametrize('raw', [b'{}', b'{"a":1,"a":2}', b'x' * 8193])
def test_missing_duplicate_or_oversized_budget_is_zero_network(prepared, tmp_path, raw):
    state, api, _ = run(prepared, tmp_path, raw=raw)
    assert state['status'] == 'blocked' and api.calls == []


def test_invalid_approval_and_dirty_source_are_zero_network(prepared, tmp_path, monkeypatch):
    state, api, _ = run(prepared, tmp_path, confirmed=False)
    assert state['failure'] == 'approval' and api.calls == []
    monkeypatch.setattr(qa.cloud_dev, 'check_source', lambda *args: (_ for _ in ()).throw(RuntimeError('synthetic-secret')))
    api = FakeApi(prepared, Clock())
    state = qa.coordinate(prepared, budget(prepared), api, tmp_path / 'source-dirty.json', confirmed=True, clock=Clock())
    assert state['status'] == 'blocked' and state['failure'] == 'source' and api.calls == []
    with pytest.raises(qa.Blocked, match='source'):
        prepared.source_check()


@pytest.mark.parametrize(('fault', 'posts'), [('uncertain_blob', 1), ('uncertain_tree', 2), ('uncertain_commit', 3),
    ('uncertain_tag', 4), ('blob_drift', 1), ('tree_drift', 2), ('parent_drift', 3), ('late_main_drift', 1)])
def test_uncertain_or_drift_never_repeats_a_post(prepared, tmp_path, fault, posts):
    state, api, path = run(prepared, tmp_path, fault)
    assert len(api.posts) == posts and len(set(api.posts)) == posts and not api.dispatched
    assert state['status'] in {'uncertain', 'blocked'}
    before = len(api.calls)
    with pytest.raises(qa.Blocked, match='journal-exists'):
        qa.coordinate(prepared, budget(prepared), api, path, confirmed=True, clock=Clock())
    assert len(api.calls) == before


@pytest.mark.parametrize('fault', ['uncertain_dispatch', 'dispatch204', 'dispatch_body'])
def test_dispatch_uncertainty_recovers_by_get_only(prepared, tmp_path, fault):
    state, api, _ = run(prepared, tmp_path, fault)
    assert state['status'] == 'completed' and state['run_id'] == RUN_ID
    assert len(api.posts) == 5 and api.posts.count(qa.ROOT + f'/actions/workflows/{qa.WORKFLOW_ID}/dispatches') == 1
    last_post = max(i for i, call in enumerate(api.calls) if call[0] == 'POST')
    assert all(c[0] == 'GET' for c in api.calls[last_post + 1:])


@pytest.mark.parametrize('fault', ['duplicate_run', 'wrong_run', 'wrong_actor', 'bool_attempt', 'switch_run', 'two_jobs', 'no_run', 'terminal_main_drift', 'terminal_duplicate'])
def test_observer_never_switches_or_redispatches(prepared, tmp_path, fault):
    state, api, _ = run(prepared, tmp_path, fault)
    assert state['status'] in {'blocked', 'uncertain'} and not state['observed_goal_workflow_succeeded']
    assert len(api.posts) == 5 and not state['release_qualified']
    if fault == 'terminal_main_drift':
        assert state['main_and_old_refs_unchanged'] is False


@pytest.mark.parametrize('fault', ['goal_failed', 'run_failed'])
def test_completed_failure_remains_unqualified(prepared, tmp_path, fault):
    state, api, _ = run(prepared, tmp_path, fault)
    assert state['status'] == 'completed' and not state['observed_goal_workflow_succeeded']
    assert len(api.posts) == 5 and not state['functional_passed']


class Response(io.BytesIO):
    def __init__(self, raw=b'{}', status=200, close_fails=False):
        super().__init__(raw)
        self.status, self.close_fails = status, close_fails
        self.headers = {}

    __del__ = io.BytesIO.close

    def close(self):
        super().close()
        if self.close_fails:
            raise RuntimeError('synthetic-sensitive-provider-value')


class Transport:
    def __init__(self, response):
        self.response, self.calls = response, []

    def request(self, *args):
        self.calls.append(args)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def test_normal_adapter_preserves_opaque_bearer_and_proxy(monkeypatch):
    monkeypatch.setenv('HTTPS_PROXY', 'http://synthetic-existing-proxy:8080')
    transport = Transport(Response())
    api = qa.GitHubApi('NETWORK_SECRET_PLACEHOLDER', transport)
    assert api.request('GET', qa.ROOT) == (200, {})
    method, url, headers, _, data = transport.calls[0]
    assert method == 'GET' and url == 'https://api.github.com' + qa.ROOT and data is None
    assert headers['Authorization'] == 'Bearer NETWORK_SECRET_PLACEHOLDER'
    assert qa.os.environ['HTTPS_PROXY'] == 'http://synthetic-existing-proxy:8080'


@pytest.mark.parametrize('response', [Response(status=302), Response(status=202), Response(status=201.0), Response(b'{"x":1,"x":2}', status=201),
    Response(b'{"x":NaN}', status=201), Response(b'x' * (qa.MAX_BODY + 1), status=201), Response(status=201, close_fails=True), RuntimeError('synthetic-sensitive-provider-value')])
def test_adapter_never_retries_or_exposes_provider_error(response):
    transport = Transport(response)
    api = qa.GitHubApi('NETWORK_SECRET_PLACEHOLDER', transport)
    with pytest.raises(qa.ApiFailure) as error:
        api.request('POST', qa.ROOT + '/git/blobs', {'content': 'safe'}, allowed=(201,))
    assert len(transport.calls) == 1 and str(error.value) == 'api'


@pytest.mark.parametrize(('method', 'path'), [('PATCH', qa.ROOT + '/git/refs/heads/main'),
    ('POST', qa.ROOT + '/actions/secrets/example'), ('POST', qa.ROOT + '/actions/workflows/374600393/dispatches'),
    ('GET', '/repos/other/repo'), ('GET', qa.ROOT + '/environments/production')])
def test_adapter_refuses_extra_authority(method, path):
    transport = Transport(Response())
    with pytest.raises(qa.Blocked):
        qa.GitHubApi('NETWORK_SECRET_PLACEHOLDER', transport).request(method, path)
    assert transport.calls == []


def test_shared_transport_keeps_existing_get_and_normal_post(monkeypatch):
    requests = []

    class Opener:
        def open(self, request, timeout):
            requests.append((request, timeout))
            return Response()

    monkeypatch.setattr(qa.cloud_release_assets.urllib.request, 'build_opener', lambda handler: Opener())
    transport = qa.cloud_release_assets.HttpTransport()
    transport.open('https://api.github.com/example', {}, 2)
    transport.request('POST', 'https://api.github.com/example', {}, 2, b'{}')
    assert [request.get_method() for request, _ in requests] == ['GET', 'POST']
    assert requests[0][0].data is None and requests[1][0].data == b'{}'


def test_prepare_cli_does_not_read_credential_or_construct_api(prepared, monkeypatch, capsys):
    existing_get = qa.os.environ.get
    monkeypatch.setattr(qa.os.environ, 'get', lambda key, *args: pytest.fail('No credential lookup during preparation') if key == 'GITHUB_TOKEN' else existing_get(key, *args))
    monkeypatch.setattr(qa, 'GitHubApi', lambda *args: pytest.fail('No live transport during preparation'))
    assert qa.main(['--source-commit', SOURCE, '--source-tree', SOURCE_TREE]) == 0
    assert json.loads(capsys.readouterr().out)['network_requests'] == 0


def test_partial_ref_inventory_is_rejected_without_following_link():
    response = Response(b'[]')
    response.headers['Link'] = '<https://api.github.com/anything?page=2>; rel="next"'
    transport = Transport(response)
    with pytest.raises(qa.ApiFailure):
        qa.GitHubApi('NETWORK_SECRET_PLACEHOLDER', transport).request('GET', qa.ROOT + '/git/matching-refs/')
    assert len(transport.calls) == 1


@pytest.mark.parametrize('path', ['/tmp/../workspace/CostFlow-windows-release-path-20261002/journal', '//synthetic-server/journal'])
def test_nonliteral_journal_path_is_rejected_before_writing(prepared, path):
    with pytest.raises(qa.Blocked, match='journal'):
        qa.Journal(path, qa.initial_state(prepared))


def test_changed_journal_device_or_inode_blocks_write(prepared, tmp_path, monkeypatch):
    journal = qa.Journal(tmp_path / 'identity.json', qa.initial_state(prepared))
    held = qa.os.fstat(journal.fd)
    fake = type('Stat', (), {'st_ino': held.st_ino, 'st_dev': held.st_dev + 1})()
    monkeypatch.setattr(qa.os, 'stat', lambda *args, **kwargs: fake)
    try:
        with pytest.raises(qa.Blocked, match='journal'):
            journal.save()
    finally:
        journal.close()


def test_platform_interrupt_records_dispatch_intent_and_resume_is_get_only(prepared, tmp_path):
    clock = Clock()
    api = FakeApi(prepared, clock)
    original = api.request

    def interrupted(method, path, *args, **kwargs):
        result = original(method, path, *args, **kwargs)
        if method == 'POST' and path.endswith('/dispatches'):
            raise KeyboardInterrupt('synthetic platform interruption after acceptance')
        return result

    api.request = interrupted
    receipt = tmp_path / 'interrupted.json'
    with pytest.raises(KeyboardInterrupt):
        qa.coordinate(prepared, budget(prepared), api, receipt, confirmed=True, clock=clock)
    state = json.loads(receipt.read_bytes())
    assert state['posts_attempted'] == list(qa.STAGES) and state['uncertain_post'] == 'dispatch'
    api.request = original
    before = len(api.posts)
    resumed = qa.resume_observation(prepared, api, receipt, clock=clock)
    assert resumed['status'] == 'completed' and resumed['run_id'] == RUN_ID and len(api.posts) == before == 5
    with pytest.raises(qa.Blocked, match='journal-exists'):
        qa.coordinate(prepared, budget(prepared), api, receipt, confirmed=True, clock=clock)
    assert len(api.posts) == 5


def test_response_close_failure_leaves_durable_uncertainty(prepared, tmp_path):
    fake = FakeApi(prepared, Clock())

    class AdapterTransport:
        def request(self, method, url, headers, timeout, data):
            status, value = fake.request(method, url.removeprefix('https://api.github.com'), None if data is None else json.loads(data))
            return Response(json.dumps(value).encode(), status, close_fails=method == 'POST')

    api = qa.GitHubApi('NETWORK_SECRET_PLACEHOLDER', AdapterTransport())
    receipt = tmp_path / 'close-failure.json'
    state = qa.coordinate(prepared, budget(prepared), api, receipt, confirmed=True, clock=fake.clock)
    assert state['status'] == 'uncertain' and state['uncertain_post'] == 'blob' and state['posts_attempted'] == ['blob']
    assert len(fake.posts) == 1
    assert 'synthetic-sensitive' not in receipt.read_text() and 'NETWORK_SECRET_PLACEHOLDER' not in receipt.read_text()


def test_zero_monetary_decimal_values_are_valid_real_json(prepared, tmp_path):
    state, _, _ = run(prepared, tmp_path, raw=budget(prepared, official_billable_usd=0.0, official_budget_usd=0.0,
        spending_hard_stop_usd=0.0, incremental_monetary_budget_usd=0.0))
    assert state['status'] == 'completed' and not state['functional_passed']


def test_invalid_apply_budget_never_reads_credential_or_builds_adapter(prepared, tmp_path, monkeypatch, capsys):
    path = tmp_path / 'expired-owner-budget.json'
    path.write_bytes(budget(prepared, checked_utc='2026-10-06T17:00:00Z'))
    monkeypatch.setattr(qa.Clock, 'now', lambda: NOW)
    existing_get = qa.os.environ.get
    monkeypatch.setattr(qa.os.environ, 'get', lambda key, *args: pytest.fail('Invalid budget must not access credential') if key == 'GITHUB_TOKEN' else existing_get(key, *args))
    monkeypatch.setattr(qa, 'GitHubApi', lambda *args: pytest.fail('Invalid budget must not construct adapter'))
    assert qa.main(['--source-commit', SOURCE, '--source-tree', SOURCE_TREE, '--budget', str(path), '--receipt', str(tmp_path / 'state.json'), '--apply', '--confirm', qa.CONFIRM]) == 1
    assert json.loads(capsys.readouterr().out)['failure'] == 'owner-installation-required-use-dispatch-only'
    assert not (tmp_path / 'state.json').exists()


@pytest.mark.parametrize(('key', 'bad'), [('budget_raw_sha256', 'synthetic-sensitive'), ('admission_sha256', 'synthetic-sensitive'),
    ('checked_utc', 'synthetic-sensitive'), ('workflow_conclusion', 'synthetic-sensitive'), ('run_id', 'synthetic-sensitive'),
    ('run_id', True), ('run_id', float(RUN_ID)), ('workflow_id', float(qa.WORKFLOW_ID)),
    ('posts_confirmed', ['synthetic-sensitive']), ('main_and_old_refs_unchanged', 'synthetic-sensitive'), ('failure', 'synthetic-sensitive')])
def test_resume_rejects_edited_public_fields_without_get_or_echo(prepared, tmp_path, key, bad):
    state, api, path = run(prepared, tmp_path)
    state[key] = bad
    path.write_text(json.dumps(state))
    before = len(api.calls)
    with pytest.raises(qa.Blocked) as error:
        qa.resume_observation(prepared, api, path, clock=Clock())
    assert str(error.value) == 'journal' and len(api.calls) == before


def test_resume_rejects_link_before_opening_or_reading(prepared, tmp_path, monkeypatch):
    path = tmp_path / 'link.json'
    path.symlink_to(tmp_path / 'synthetic-sensitive.json')
    api = FakeApi(prepared, Clock())
    monkeypatch.setattr(qa.os, 'open', lambda *args, **kwargs: pytest.fail('Link must not be opened'))
    with pytest.raises(qa.Blocked, match='journal'):
        qa.resume_observation(prepared, api, path, clock=Clock())
    assert api.calls == []


@pytest.mark.parametrize('status', [400, 401, 403, 404, 409, 422])
def test_definite_dispatch_rejection_cannot_become_success(prepared, tmp_path, status):
    api = FakeApi(prepared, Clock())
    original = api.request

    def reject(method, path, *args, **kwargs):
        if method == 'POST' and path.endswith('/dispatches'):
            api.calls.append((method, path, None))
            api.posts.append(path)
            raise qa.ApiFailure(status)
        return original(method, path, *args, **kwargs)

    api.request = reject
    receipt = tmp_path / 'rejected-dispatch.json'
    result = qa.coordinate(prepared, budget(prepared), api, receipt, confirmed=True, clock=api.clock)
    assert result['status'] == 'blocked' and result['dispatch_definitively_rejected'] is True
    assert result['dispatch_http_status'] == status and not result['observed_goal_workflow_succeeded']
    assert len(api.posts) == 5 and api.calls[-1][0] == 'POST'
    before = len(api.calls)
    with pytest.raises(qa.Blocked, match='dispatch-rejected'):
        qa.resume_observation(prepared, api, receipt, clock=api.clock)
    assert len(api.calls) == before


def test_normal_post_adapter_uses_json_content_type_without_token_inspection():
    transport = Transport(Response(b'{"sha":"synthetic"}', status=201))
    api = qa.GitHubApi('NETWORK_SECRET_PLACEHOLDER', transport)
    api.request('POST', qa.ROOT + '/git/blobs', {'content': 'safe', 'encoding': 'utf-8'}, allowed=(201,))
    method, _, headers, _, raw = transport.calls[0]
    assert method == 'POST' and headers['Content-Type'] == 'application/json'
    assert headers['Authorization'] == 'Bearer NETWORK_SECRET_PLACEHOLDER'
    assert json.loads(raw) == {'content': 'safe', 'encoding': 'utf-8'}


def test_relative_journal_path_is_rejected_before_creation(prepared):
    with pytest.raises(qa.Blocked, match='journal'):
        qa.Journal('relative-journal.json', qa.initial_state(prepared))


@pytest.mark.parametrize('flag', [False, None])
def test_recorded_dispatch_rejection_blocks_resume_even_if_flag_changed(prepared, tmp_path, flag):
    state, api, receipt = run(prepared, tmp_path)
    state['dispatch_http_status'] = 403
    if flag is None:
        state.pop('dispatch_definitively_rejected', None)
    else:
        state['dispatch_definitively_rejected'] = flag
    receipt.write_text(json.dumps(state))
    before = len(api.calls)
    with pytest.raises(qa.Blocked, match='dispatch-rejected'):
        qa.resume_observation(prepared, api, receipt, clock=Clock())
    assert len(api.calls) == before


def test_known_run_id_stays_fixed_while_list_index_is_pending(prepared, tmp_path):
    state, api, _ = run(prepared, tmp_path, 'delayed_listing')
    assert state['status'] == 'completed' and state['run_id'] == RUN_ID and len(api.posts) == 5
    assert api.list_reads >= 3
    assert all(str(RUN_ID + 1) not in path for _, path, _ in api.calls)

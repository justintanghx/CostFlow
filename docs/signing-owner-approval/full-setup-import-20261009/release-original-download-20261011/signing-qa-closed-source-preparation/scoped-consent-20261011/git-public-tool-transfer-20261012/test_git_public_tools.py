"""Fixed Git public bytes; actual supplier, inert GETs, no process/network/native mutation."""

import ast
import copy
import datetime as dt
import hashlib
import importlib.util
import io
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

PACKET = Path(__file__).parents[1]
SOURCE = PACKET / "candidate/scripts/stage_derived_owner_inputs.py"
spec = importlib.util.spec_from_file_location("fixed_git_public_supplier", SOURCE)
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
PUBLIC_BYTES = Path(os.environ.get('COSTFLOW_TEST_PUBLIC_BUNDLE', '/workspace/CostFlow-cloud-review-deliverables-20261012/closure-object-readbacks/public-tools-bbcbb30.original.zip'))


@pytest.fixture(autouse=True)
def no_external_effects(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError('Network, subprocess, native or DB execution is forbidden')
    monkeypatch.setattr(socket, 'socket', deny)
    monkeypatch.setattr(socket, 'create_connection', deny)
    monkeypatch.setattr(subprocess, 'run', deny)
    monkeypatch.setattr(subprocess, 'Popen', deny)


class Fixture:
    def __init__(self, tmp):
        self.root = tmp / 'runner'; self.root.mkdir()
        self.owner = tmp / 'workspace' / 'source'; self.owner.mkdir(parents=True)
        self.start = dt.datetime(2026, 10, 12, 8, tzinfo=dt.UTC)
        self.t = 0
        self.raw = PUBLIC_BYTES.read_bytes()
        assert len(self.raw) == g.GIT_PUBLIC_BYTES and g.sha(self.raw) == g.GIT_PUBLIC_SHA256
        self.env = {'RUNNER_TEMP': str(self.root), 'BATCH_STARTED_UTC': self.start.isoformat(),
                    'FROZEN_PUBLIC_TOOL_BUNDLE_BYTES': str(g.GIT_PUBLIC_BYTES),
                    'FROZEN_PUBLIC_TOOL_BUNDLE_SHA256': g.GIT_PUBLIC_SHA256,
                    'COSTFLOW_SOURCE_READ_TOKEN': 'inert-source-token'}
        self.repo = {'id': g.GIT_PUBLIC_REPOSITORY_ID, 'full_name': g.GIT_PUBLIC_REPOSITORY, 'private': True}
        self.commit = {'sha': g.GIT_PUBLIC_COMMIT, 'tree': {'sha': g.GIT_PUBLIC_TREE}}
        self.item = {'type': 'file', 'path': g.GIT_PUBLIC_PATH, 'name': 'public-tools.zip', 'sha': g.GIT_PUBLIC_BLOB,
                     'size': g.GIT_PUBLIC_BYTES, 'git_url': g.GIT_PUBLIC_API + '/git/blobs/' + g.GIT_PUBLIC_BLOB}
        self.requests = []; self.closed = []; self.read_counts = []; self.contents_calls = 0
        self.status = 200; self.raw_length = True; self.delay = 0; self.drift = False
        self.http = SimpleNamespace(_bounded_io=self.bounded, _read=self.read, _close=self.close, HttpTransport=lambda: self)

    def clock(self): return self.t
    def now(self): return self.start + dt.timedelta(seconds=self.t)
    def bounded(self, fn, deadline, **kwargs):
        assert self.t < deadline
        return fn(min(30, deadline - self.t))
    def read(self, response, count, deadline):
        assert 0 < count <= 1024 * 1024 and self.t < deadline
        self.read_counts.append(count)
        return response.stream.read(count)
    def close(self, response):
        self.closed.append(response); return True
    def open(self, url, headers, timeout):
        assert url.startswith(g.GIT_PUBLIC_API) and timeout > 0
        assert headers['Authorization'] == 'Bearer inert-source-token'
        self.requests.append((url, dict(headers)))
        route = url[len(g.GIT_PUBLIC_API):]
        raw = False
        if route == '': body = json.dumps(self.repo).encode()
        elif route == '/git/commits/' + g.GIT_PUBLIC_COMMIT: body = json.dumps(self.commit).encode()
        elif route == '/contents/' + g.GIT_PUBLIC_PATH + '?ref=' + g.GIT_PUBLIC_COMMIT:
            self.contents_calls += 1
            item = copy.deepcopy(self.item)
            if self.drift and self.contents_calls == 2: item['sha'] = '0' * 40
            body = json.dumps(item).encode()
        elif route == '/git/blobs/' + g.GIT_PUBLIC_BLOB:
            body = self.raw; raw = True; self.t += self.delay
            assert headers['Accept'] == 'application/vnd.github.raw+json'
        else: raise AssertionError('Unpinned route or mutation')
        meta = {} if raw and not self.raw_length else {'Content-Length': str(len(body))}
        return SimpleNamespace(status=self.status if raw else 200, headers=meta, stream=io.BytesIO(body))

    def fetch(self):
        return g.git_public_tools(self.env, self.owner, self.http, transport=self, clock=self.clock, now=self.now)


def test_exact_real_zip_and_distinct_git_provenance(tmp_path):
    f = Fixture(tmp_path); proof = f.fetch()
    destination = f.root / 'costflow-derived-public-delivery'
    assert [p.name for p in destination.iterdir()] == ['public-tools.zip']
    assert (destination / 'public-tools.zip').read_bytes() == f.raw
    assert proof['transport'] == 'github_git_blob' and proof['commit'] == g.GIT_PUBLIC_COMMIT
    assert proof['actions_artifact'] is proof['approval'] is proof['execution_authorized'] is False
    assert not {'run_id', 'artifact_id', 'artifact_name', 'attempt'} & proof.keys()
    assert json.loads((f.root / 'costflow-public-tool-git-source.json').read_text()) == proof
    assert len(f.requests) == len(f.closed) == 7 and f.contents_calls == 2
    assert max(f.read_counts) <= 1024 * 1024


@pytest.mark.parametrize('case', ['repo','repo_id','commit','tree','path','name','blob','size','git_url','symlink_metadata'])
def test_wrong_source_path_identity_rejects_before_write(tmp_path, case):
    f = Fixture(tmp_path)
    if case == 'repo': f.repo['full_name'] = 'justintanghx/Other'
    if case == 'repo_id': f.repo['id'] = True
    if case == 'commit': f.commit['sha'] = '0' * 40
    if case == 'tree': f.commit['tree'] = None
    if case == 'path': f.item['path'] = '../public-tools.zip'
    if case == 'name': f.item['name'] = 'other.zip'
    if case == 'blob': f.item['sha'] = '0' * 40
    if case == 'size': f.item['size'] = 1
    if case == 'git_url': f.item['git_url'] = 'https://other.example/public-tools.zip'
    if case == 'symlink_metadata': f.item['type'] = 'symlink'
    with pytest.raises(g.WiringError): f.fetch()
    assert not (f.root / 'costflow-derived-public-delivery').exists()
    assert not any('/git/blobs/' in u for u, _ in f.requests)


@pytest.mark.parametrize('case', ['wrong_hash','truncated','extra','redirect','http_failure','metadata_drift','timeout','batch_timeout'])
def test_body_drift_http_and_original_deadline_fail_closed(tmp_path, case):
    f = Fixture(tmp_path)
    if case == 'wrong_hash': f.raw = b'\0' + f.raw[1:]
    if case == 'truncated': f.raw = f.raw[:-1]; f.raw_length = False
    if case == 'extra': f.raw += b'X'; f.raw_length = False
    if case == 'redirect': f.status = 302
    if case == 'http_failure': f.status = 500
    if case == 'metadata_drift': f.drift = True
    if case == 'timeout': f.delay = 60
    if case == 'batch_timeout':
        f.env['BATCH_STARTED_UTC'] = (f.start - dt.timedelta(seconds=1169)).isoformat(); f.delay = 1
    with pytest.raises(g.WiringError): f.fetch()
    assert not (f.root / 'costflow-derived-public-delivery').exists()
    assert not (f.root / 'costflow-public-tool-git-source.json').exists()
    assert len([u for u, _ in f.requests if '/git/blobs/' in u]) == 1


@pytest.mark.parametrize('case', ['wrong_expected_size','wrong_expected_sha','private_env','inside_source','symlink_temp','replay'])
def test_input_and_path_guards_before_token_or_io(tmp_path, case):
    f = Fixture(tmp_path)
    if case == 'wrong_expected_size': f.env['FROZEN_PUBLIC_TOOL_BUNDLE_BYTES'] = '1'
    if case == 'wrong_expected_sha': f.env['FROZEN_PUBLIC_TOOL_BUNDLE_SHA256'] = '0' * 64
    if case == 'private_env': f.env['COSTFLOW_SIGNING_LEAF_PFX_B64'] = 'never-read'
    if case == 'inside_source': f.env['RUNNER_TEMP'] = str(f.owner)
    if case == 'symlink_temp':
        link = tmp_path / 'alias'; link.symlink_to(f.root); f.env['RUNNER_TEMP'] = str(link)
    if case == 'replay':
        folder = f.root / 'costflow-derived-public-delivery'; folder.mkdir(); (folder / 'sentinel').write_text('preserve')
    class Guarded(dict):
        def get(self, key, default=None):
            if key == 'COSTFLOW_SOURCE_READ_TOKEN': raise AssertionError('Token must not be read')
            return super().get(key, default)
    f.env = Guarded(f.env)
    with pytest.raises(g.WiringError): f.fetch()
    assert f.requests == []
    if case == 'replay': assert (f.root / 'costflow-derived-public-delivery/sentinel').read_text() == 'preserve'


def test_contents_object_media_type_before_and_after_blob(tmp_path):
    f = Fixture(tmp_path)
    f.item.update(content='', encoding='none')  # GitHub object metadata for files between 1 and 100 MB.
    f.fetch()
    repo = g.GIT_PUBLIC_API
    commit = repo + '/git/commits/' + g.GIT_PUBLIC_COMMIT
    contents = repo + '/contents/' + g.GIT_PUBLIC_PATH + '?ref=' + g.GIT_PUBLIC_COMMIT
    blob = repo + '/git/blobs/' + g.GIT_PUBLIC_BLOB
    json_type = 'application/vnd.github+json'
    object_type = 'application/vnd.github.object+json'
    raw_type = 'application/vnd.github.raw+json'
    expected = [(repo, json_type), (commit, json_type), (contents, object_type),
                (blob, raw_type), (repo, json_type), (commit, json_type), (contents, object_type)]
    assert f.requests == [(url, {'Authorization': 'Bearer inert-source-token',
                                'X-GitHub-Api-Version': '2026-03-10', 'Accept': media})
                          for url, media in expected]


def test_legacy_validation_and_cleanup_functions_unchanged():
    workflow = yaml.safe_load((PACKET.parent / 'immutable-file-delivery-20261011/candidate/.github/workflows/cloud-signing-prepared.yml').read_text())
    step = next(s for s in next(iter(workflow['jobs'].values()))['steps'] if s.get('name') == 'Prepare identical public byte supplier outside the frozen controller')
    tree = ast.parse(step['run']); raw_node = next(n for n in tree.body if isinstance(n,ast.Assign) and n.targets[0].id == 'raw')
    import base64
    old = ast.parse(base64.b64decode(raw_node.value.args[0].value)); new = ast.parse(SOURCE.read_text())
    before = {n.name:n for n in old.body if isinstance(n,ast.FunctionDef) and n.name != 'main'}
    after = {n.name:n for n in new.body if isinstance(n,ast.FunctionDef)}
    assert all(ast.dump(node,include_attributes=False) == ast.dump(after[name],include_attributes=False) for name,node in before.items())


def test_actual_emitted_supplier_entry_and_closed_step_wiring(tmp_path, monkeypatch, capsys):
    f = Fixture(tmp_path)
    workflow = yaml.safe_load((PACKET/'candidate/.github/workflows/cloud-signing-prepared.yml').read_text()); job = workflow['jobs']['completed_package_qa']
    assert job['if'] is False and workflow['permissions'] == {} and job['permissions'] == {'actions':'read'}
    assert not any('download-artifact' in s.get('uses','') for s in job['steps'])
    assert 'FROZEN_PUBLIC_TOOL_RUN_ID' not in job['env'] and 'FROZEN_PUBLIC_TOOL_ARTIFACT_NAME' not in job['env']
    assert job['env']['FROZEN_PUBLIC_TOOL_BUNDLE_BYTES'] == str(g.GIT_PUBLIC_BYTES)
    assert job['env']['FROZEN_PUBLIC_TOOL_BUNDLE_SHA256'] == g.GIT_PUBLIC_SHA256
    fetch = next(s for s in job['steps'] if s.get('name','').startswith('Read exact fixed Git'))
    assert fetch['env'] == {'COSTFLOW_SOURCE_READ_TOKEN':'${{ secrets.COSTFLOW_FIXED_SOURCE_READ_TOKEN }}'}
    assert 'git-public-tools --owner-root $source --apply' in fetch['run']
    assert str(SOURCE.stat().st_size) in fetch['run'] and hashlib.sha256(SOURCE.read_bytes()).hexdigest() in fetch['run']
    assert 'ReparsePoint' in fetch['run'] and fetch['run'].index('Get-FileHash') < fetch['run'].index('git-public-tools')
    for key,value in f.env.items(): monkeypatch.setenv(key,value)
    monkeypatch.setenv('GITHUB_WORKSPACE',str(f.owner.parent))
    for step in job['steps']:
        assert len(step.get('run','')) <= 21000
        if step.get('name','').startswith('Stage fixed costflow-public-tool-delivery.py part ') or step.get('name') == 'Prepare identical public byte supplier outside the frozen controller':
            exec(compile(step['run'],'<actual-public-supplier-emission>','exec'),{})
    path = f.root/'costflow-public-tool-delivery.py'
    assert path.read_bytes() == SOURCE.read_bytes()
    spec = importlib.util.spec_from_file_location('emitted_public_supplier',path); actual=importlib.util.module_from_spec(spec);spec.loader.exec_module(actual)
    monkeypatch.setattr(actual,'load_public_git_http',lambda root:f.http)
    # Real CLI, real fetch and real17MB fixed bundle; all I/O is the inert fake transport.
    monkeypatch.setattr(f.http,'HttpTransport',lambda:f)
    monkeypatch.setattr(actual.time,'monotonic',f.clock)
    real = actual.git_public_tools
    monkeypatch.setattr(actual,'git_public_tools',lambda env,owner,http:real(env,owner,http,clock=f.clock,now=f.now))
    monkeypatch.setattr(sys,'argv',['supplier','git-public-tools','--owner-root',str(f.owner),'--apply'])
    assert actual.main() == 0
    output = capsys.readouterr().out
    assert 'inert-source-token' not in output and 'execution_authorized' in output
    assert (f.root/'costflow-derived-public-delivery/public-tools.zip').read_bytes() == f.raw


def test_cli_git_mode_remains_disabled_without_apply(tmp_path, monkeypatch, capsys):
    f=Fixture(tmp_path)
    def deny_load(root): raise AssertionError('Disabled mode must not load controller or read credentials')
    monkeypatch.setattr(g,'load_public_git_http',deny_load)
    monkeypatch.setattr(sys,'argv',['supplier','git-public-tools','--owner-root',str(f.owner)])
    assert g.main() == 2 and 'OWNER_GIT_DISABLED' in capsys.readouterr().out

"""Controlled executors only: no sudo, /opt creation, hosted/native execution."""
import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import ci_native_prerequisites as native


def test_exact_native_manifest_preserves_all_71_nodes_and_nonroot_groups():
    groups = native.groups()
    root = set(groups['root4'] + groups['filesystem7'])
    assert len(root) == 11
    assert not root & set(groups['pg9'] + groups['compose7'] + groups['ordinary_docker2'])
    assert sum(map(len, groups.values())) == 71


@pytest.mark.parametrize('path', ['relative', '/tmp/fixture', '/opt/costflow-ci-bad',
                                   '/opt/costflow-ci-123-2-' + 'a' * 32])
def test_external_fixture_parent_refuses_unreviewed_names_without_touching_them(path):
    with pytest.raises(native.Blocked, match='^CF_ROOT_FIXTURE$'):
        native.fixture_parent(Path(path))


@pytest.mark.parametrize('uid,mode', [(1001, 0o40700), (0, 0o40777), (0, 0o120700)])
def test_external_fixture_parent_preserves_real_ancestor_owner_and_type_policy(monkeypatch, uid, mode):
    path = Path('/opt/costflow-ci-123-1-' + 'a' * 32)
    monkeypatch.setattr(Path, 'resolve', lambda self: self)
    monkeypatch.setattr(Path, 'lstat', lambda self: SimpleNamespace(st_uid=uid, st_mode=mode))
    with pytest.raises(native.Blocked, match='^CF_ROOT_FIXTURE$'):
        native.fixture_parent(path)


class PGExecutor:
    def __init__(self, task, fail=False, version='16.15'):
        self.task, self.fail, self.version, self.calls = task, fail, version, []

    def run(self, stage, args, **kwargs):
        self.calls.append((stage, args, kwargs))
        if stage.startswith('version_'):
            return 'PostgreSQL ' + self.version
        if stage == 'pg_start':
            (self.task / 'data').mkdir()
            (self.task / 'data/postmaster.pid').write_text('fake executor only')
        if stage == 'pg_sql':
            if self.fail:
                raise RuntimeError('private-input-must-not-return')
            return 'CREATE EXTENSION\n160015|'
        if stage == 'pg_stop':
            (self.task / 'data/postmaster.pid').unlink()
        return ''


@pytest.mark.parametrize('fail', [False, True])
def test_pg16_probe_stops_controlled_cluster_on_sql_failure(tmp_path, fail):
    executor = PGExecutor(tmp_path, fail)
    if fail:
        with pytest.raises(RuntimeError):
            native.pg_probe(executor)
    else:
        result = native.pg_probe(executor)
        assert result == {'version': '16.15', 'supabase_pg15_image_qualified': False,
                          'oci_isolation_qualified': False, 'production_data_used': False}
    assert executor.calls[-1][0] == 'pg_stop'
    assert not (tmp_path / 'data/postmaster.pid').exists()
    start = next(args for stage, args, _ in executor.calls if stage == 'pg_start')
    assert '-h ""' in start[start.index('-o') + 1]
    assert all(call[2]['env'] == native.clean_env() for call in executor.calls)


def test_pg16_probe_has_no_version_fallback(tmp_path):
    executor = PGExecutor(tmp_path, version='17.11')
    with pytest.raises(native.Blocked, match='^CF_PG_LOCAL_VERSION$'):
        native.pg_probe(executor)
    assert not any(stage == 'initdb' for stage, *_ in executor.calls)


@pytest.mark.parametrize('failed_run', [False, True])
def test_cached_compose_probe_keeps_no_pull_mount_and_owned_cleanup(tmp_path, failed_run):
    calls = []
    def run(stage, args, **kwargs):
        calls.append((stage, args))
        if stage == 'image_inspect':
            return json.dumps([{'Architecture': 'amd64', 'Os': 'linux',
                                'RepoDigests': [native.IMAGE], 'Id': 'sha256:' + 'a' * 64}])
        if stage == 'image_tools' and failed_run:
            raise RuntimeError('controlled Docker failure')
        if stage == 'container_owned':
            return 'abcdef'
        if stage == 'container_identity':
            before = next(argv for name, argv in calls if name == 'container_before')
            name = before[before.index('--filter') + 1][7:-1]
            return json.dumps([{'Name': '/' + name, 'Image': 'sha256:' + 'a' * 64}])
        return ''
    executor = SimpleNamespace(task=tmp_path, run=run)
    if failed_run:
        with pytest.raises(RuntimeError):
            native.compose_probe(executor, '/usr/bin/docker')
    else:
        assert native.compose_probe(executor, '/usr/bin/docker')['owned_container_absent']
    command = next(args for stage, args in calls if stage == 'image_tools')
    assert command[command.index('--pull') + 1] == 'never'
    assert '--mount' not in command and '--volume' not in command
    assert command[command.index('--network') + 1] == 'none'
    assert [stage for stage, _ in calls][-2:] == ['container_remove', 'container_after']


@pytest.mark.parametrize('probe_fails,cleanup_fails', [(False, False), (True, False), (False, True)])
def test_prepare_failures_always_keep_false_result_and_cleanup_evidence(tmp_path, monkeypatch,
                                                                      probe_fails, cleanup_fails):
    from scripts import private_postgres_source as pg
    monkeypatch.setenv('RUNNER_TEMP', str(tmp_path))
    monkeypatch.setattr(native, 'source', lambda: {'commit': 'a' * 40, 'tree': 'b' * 40})
    monkeypatch.setattr(native, 'host_checks', lambda: {'uid': 1001, 'gid': 1001})
    monkeypatch.setattr(pg, 'bounded_execution', lambda *_: nullcontext())
    monkeypatch.setattr(pg, 'bounded_resources', lambda: nullcontext())
    cleaned = []
    def cleanup(task, nonce, commands):
        cleaned.append(task)
        if cleanup_fails:
            raise RuntimeError('private-cleanup-argument')
        return {'complete': True, 'processes_absent': True}
    monkeypatch.setattr(native, 'cleanup_task', cleanup)
    def probe(commands):
        if probe_fails:
            raise RuntimeError('private-probe-argument')
        return {'controlled_executor_only': True}
    report = tmp_path / 'linux-native-prerequisites.json'
    def factory(task, receipt):
        return SimpleNamespace(task=task)
    if probe_fails or cleanup_fails:
        with pytest.raises(native.Blocked):
            native.prepare(report, commands_factory=factory, probes=probe)
    else:
        assert native.prepare(report, commands_factory=factory, probes=probe)['passed']
    result = json.loads(report.read_text())
    assert result['passed'] is (not probe_fails and not cleanup_fails)
    assert result['cleanup']['complete'] is (not cleanup_fails)
    assert cleaned and 'private-' not in report.read_text()

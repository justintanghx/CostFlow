"""Controlled executors only: no sudo, /opt creation, hosted/native execution."""
import json
import subprocess
import sys
import textwrap
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import ci_native_prerequisites as native
from scripts import private_postgres_source as pg


def compose_output_double(stage, args, *, defect=None):
    """Model the v2.38.2 argv routes; stdout may contain a non-JSON warning."""
    model = json.loads(Path(args[args.index('-f') + 1]).read_text())
    probe = model['services']['probe']
    raw = Path(probe['env_file'][0]['path']).read_text()
    assert raw == "CF_RAW='$CF_MUST_STAY_LITERAL'\n"
    if '--no-interpolate' not in args and '--no-env-resolution' not in args:
        probe.pop('env_file')
        probe['environment'] = {'CF_RAW': "'$$CF_MUST_STAY_LITERAL'"}
    if defect == 'parser':
        probe['env_file'][0]['format'] = 'wrong'
    elif defect == 'missing_environment':
        probe.pop('environment', None)
    elif defect == 'missing_CF_RAW':
        probe['environment'] = {}
    elif defect in {'single_dollar', 'host_replaced', 'quotes_removed', 'double_escape'}:
        probe['environment'] = {'CF_RAW': {
            'single_dollar': "'$CF_MUST_STAY_LITERAL'", 'host_replaced': "'HOST_VALUE'",
            'quotes_removed': '$$CF_MUST_STAY_LITERAL',
            'double_escape': "'$$$$CF_MUST_STAY_LITERAL'"}[defect]}
    output = Path(args[args.index('--output') + 1])
    if defect == 'stderr_only':
        return json.dumps(model)
    data = ('private-malformed-json' if defect == 'malformed' else
            'x' * (native.REPORT_BYTES + 1) if defect == 'oversized' else json.dumps(model))
    output.write_text(data)
    return 'private-stderr-warning; never a JSON source'


@pytest.fixture
def pg_double(monkeypatch):
    import scripts
    double = SimpleNamespace(bounded_execution=pg.bounded_execution,
                             bounded_resources=lambda: nullcontext(),
                             defer_cancellation=pg.defer_cancellation, cleanup_owned=None,
                             Blocked=pg.Blocked, CANCEL_SIGNALS=pg.CANCEL_SIGNALS)
    monkeypatch.setitem(sys.modules, 'scripts.private_postgres_source', double)
    monkeypatch.setattr(scripts, 'private_postgres_source', double, raising=False)
    return double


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
        self.deadline = native.time.monotonic() + 120
        self.work_deadline = self.deadline - 30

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
        if stage == 'pg_dump':
            Path(args[-1]).write_bytes(b'PGDMPcontrolled fixture')
        if stage == 'pg_list':
            return '123; 1259 456 TABLE public cf_native_probe postgres'
        if stage == 'pg_stop':
            (self.task / 'data/postmaster.pid').unlink()
        return ''


@pytest.mark.parametrize('fail', [False, True])
def test_pg16_probe_stops_controlled_cluster_on_sql_failure(tmp_path, pg_double, fail):
    executor = PGExecutor(tmp_path, fail)
    if fail:
        with pytest.raises(RuntimeError):
            native.pg_probe(executor)
    else:
        result = native.pg_probe(executor)
        assert result == {'version': '16.15', 'dump_list_smoke_passed': True,
                          'supabase_pg15_image_qualified': False,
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
def test_cached_compose_probe_keeps_no_pull_mount_and_owned_cleanup(tmp_path, monkeypatch, pg_double, failed_run):
    monkeypatch.setattr(native.os, 'geteuid', lambda: 1001, raising=False)
    monkeypatch.setattr(native.os, 'getegid', lambda: 1001, raising=False)
    calls = []
    def run(stage, args, **kwargs):
        assert kwargs['env']['DOCKER_HOST'] == 'unix:///var/run/docker.sock'
        assert kwargs['env']['DOCKER_CONFIG'] == str(tmp_path / 'docker-config')
        assert set(kwargs['env']) == set(native.clean_env()) | {'DOCKER_HOST', 'DOCKER_CONFIG'}
        calls.append((stage, args))
        if stage == 'image_inspect':
            return json.dumps([{'Architecture': 'amd64', 'Os': 'linux',
                                'RepoDigests': [native.IMAGE], 'Id': 'sha256:' + 'a' * 64}])
        if stage in {'compose_parser', 'compose_raw'}:
            return compose_output_double(stage, args)
        if stage == 'image_tools' and failed_run:
            raise RuntimeError('controlled Docker failure')
        if stage == 'container_owned':
            return 'abcdef'
        if stage == 'container_identity':
            before = next(argv for name, argv in calls if name == 'container_before')
            name = before[before.index('--filter') + 1][7:-1]
            return json.dumps([{'Name': '/' + name, 'Image': 'sha256:' + 'a' * 64}])
        return ''
    executor = SimpleNamespace(task=tmp_path, run=run,
                               deadline=native.time.monotonic() + 120,
                               work_deadline=native.time.monotonic() + 90)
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
    parser = next(args for stage, args in calls if stage == 'compose_parser')
    resolved = next(args for stage, args in calls if stage == 'compose_raw')
    assert '--no-interpolate' in parser and '--no-env-resolution' in parser
    assert '--no-interpolate' not in resolved and '--no-env-resolution' not in resolved
    assert parser[parser.index('--output') + 1] != resolved[resolved.index('--output') + 1]


@pytest.mark.parametrize('probe_fails,cleanup_fails', [(False, False), (True, False), (False, True), (True, True)])
def test_prepare_failures_always_keep_false_result_and_cleanup_evidence(tmp_path, monkeypatch, pg_double,
                                                                      probe_fails, cleanup_fails):
    monkeypatch.setenv('RUNNER_TEMP', str(tmp_path))
    monkeypatch.setattr(native, 'source', lambda: {'commit': 'a' * 40, 'tree': 'b' * 40})
    monkeypatch.setattr(native, 'host_checks', lambda: {'uid': 1001, 'gid': 1001})
    cleaned = []
    def cleanup(task, nonce, commands):
        cleaned.append(task)
        if cleanup_fails:
            raise RuntimeError('private-cleanup-argument')
        return {'complete': True, 'processes_absent': True, 'task_absent': True}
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
    assert report.with_suffix('.pending').exists() is (probe_fails or cleanup_fails)
    assert result['cleanup']['complete'] is (not cleanup_fails)
    assert cleaned and 'private-' not in report.read_text()
    if probe_fails and cleanup_fails:
        assert result['code'] == 'CF_NATIVE_PROBE' and result['cleanup_code'] == 'CF_CLEANUP_INCOMPLETE'


def test_root_command_has_only_fixed_serial_entrypoint_and_no_credentials(tmp_path, monkeypatch):
    app = tmp_path / 'costflow-ci-app/bin/python'
    app.parent.mkdir(parents=True)
    app.touch()
    for key, value in {'RUNNER_TEMP': str(tmp_path), 'COSTFLOW_TEST_APPLICATION_PYTHON': str(app),
                       'GITHUB_ACTIONS': 'true', 'GITHUB_REPOSITORY': 'justintanghx/CostFlow',
                       'GITHUB_RUN_ID': '123', 'GITHUB_RUN_ATTEMPT': '1',
                       'COSTFLOW_CI_SOURCE_COMMIT': 'a' * 40, 'GITHUB_TOKEN': 'SECRET',
                       'COSTFLOW_TEST_POSTGRES_DSN': 'SECRET', 'TENCENTCLOUD_SECRET_KEY': 'SECRET'}.items():
        monkeypatch.setenv(key, value)
    command = native.root_command(tmp_path / 'costflow-lane-a-linux/lane-a')
    assert command[:9] == ['/usr/bin/sudo', '-n', '--', '/usr/bin/timeout', '--signal=TERM',
                          '--kill-after=5s', '120s', '/usr/bin/env', '-i']
    assert command[command.index(str(app)) + 1:][:2] == ['-I', '-B']
    assert '--root-run' in command and '-n' not in command[9:]
    assert 'SECRET' not in ' '.join(command)
    assert not any('SDK' in item or 'POSTGRES_DSN=' in item or 'TOKEN=' in item for item in command)


@pytest.mark.parametrize('failure', [None, 'timeout', 'cleanup', 'receipt'])
def test_native_three_slices_preserve_union_and_fail_closed_without_execution(tmp_path, monkeypatch, pg_double, failure):
    from xml.etree import ElementTree as ET

    from scripts import phase7s_pytest_lanes as lanes
    identity = {'commit': 'a' * 40, 'tree': 'b' * 40, 'attempt': 1}
    monkeypatch.setattr(native, 'prepared', lambda: identity)
    monkeypatch.setattr(native, 'root_command', lambda output: ['controlled-root-entrypoint'])
    other_task = tmp_path / 'controlled-other-device'
    other_task.mkdir()
    monkeypatch.setattr(native, 'new_other_fixture', lambda: (other_task, 'nonce'))
    cleaned = []
    def cleanup(task, nonce, **kwargs):
        cleaned.append((task, nonce))
        if failure == 'cleanup':
            raise RuntimeError('private-data')
        return {'complete': True}
    monkeypatch.setattr(pg_double, 'cleanup_owned', cleanup)
    manifest = native.groups()
    roots = sorted(manifest['root4'] + manifest['filesystem7'])
    extra = ('tests/test_ci_native_prerequisites.py::'
             'test_exact_native_manifest_preserves_all_71_nodes_and_nonroot_groups')
    mandatory = [node for nodes in manifest.values() for node in nodes]
    assert extra not in mandatory and len(mandatory) == 71
    selected = sorted([*mandatory, extra])
    calls, executed = [], []
    def execute(command, repo, **kwargs):
        calls.append((command, kwargs))
        if command == ['controlled-root-entrypoint']:
            assert kwargs == {'timeout': 135, 'env': native.clean_env()}
            nodes = roots
            assert extra not in nodes
            if failure == 'receipt':
                raise RuntimeError('private-root-input')
            (tmp_path / 'root-execution.json').write_text(json.dumps({
                'source': identity, 'uid': 0, 'selected_nodeids': nodes,
                'passed': True, 'cleanup': {'complete': True}}))
            for stream in ('stdout', 'stderr'):
                (tmp_path / f'root.pytest.{stream}.txt').write_text('')
            junit = tmp_path / 'root.junit.xml'
        else:
            selection = next(arg[1:] for arg in command if arg.startswith('@'))
            nodes = Path(selection).read_text().splitlines()
            assert not set(nodes) & set(roots)
            if command[0] == '/usr/bin/timeout':
                assert nodes == manifest['other_device1'] and '-n' not in command
                assert extra not in nodes
                if failure == 'timeout':
                    raise subprocess.TimeoutExpired(command, 135, output='private-timeout')
            else:
                assert '-n' in command
                assert extra in nodes
            junit = Path(next(arg.split('=', 1)[1] for arg in command if arg.startswith('--junitxml=')))
        executed.extend(nodes)
        suite = ET.Element('testsuite', tests=str(len(nodes)), failures='0', errors='0', skipped='0')
        for node in nodes:
            module, *classes, function = node.split('::')
            ET.SubElement(suite, 'testcase', classname='.'.join([module[:-3].replace('/', '.'), *classes]), name=function)
        ET.ElementTree(suite).write(junit)
        return subprocess.CompletedProcess(command, 0, '', '')
    result = native.run_slices(tmp_path, tmp_path, selected,
                               ['--strict-markers', '-m', 'gate_a', '-n', '2'], execute=execute)
    assert cleaned == [(other_task, 'nonce')]
    assert result['exit_code'] == (0 if failure is None else 2)
    assert 'private-' not in ''.join(result['stderr'])
    if failure is None:
        assert len(calls) == 3 and set(executed) == set(selected)
        assert len(executed) == len(set(executed)) == 72 and executed.count(extra) == 1
        combined = tmp_path / 'combined.xml'
        lanes._merge_junit_reports(result['junits'], combined)
        assert all(lanes.junit_coverage_checks(combined, selected, subtests_passed=0).values())
    else:
        assert len(result['junits']) < 3
        assert result['cleanup_complete'] is (failure == 'timeout')


def test_native_partition_requires_preflight_before_collection(tmp_path, monkeypatch):
    from scripts import ci_postgres_partition as partition
    monkeypatch.delenv('PYTEST_ADDOPTS', raising=False)
    def blocked():
        raise native.Blocked('CF_PREFLIGHT_REQUIRED')
    monkeypatch.setattr(native, 'prepared', blocked)
    monkeypatch.setattr(partition.subprocess, 'run', lambda *a, **k: pytest.fail('collection started'))
    with pytest.raises(native.Blocked, match='^CF_PREFLIGHT_REQUIRED$'):
        partition.run_partition('linux', tmp_path / 'output', collect_only=False,
                                lane='a', native_linux=True)
    assert not (tmp_path / 'output').exists()


@pytest.mark.parametrize('failure', [None, 'pytest', 'cleanup'])
def test_root_receipt_never_qualifies_failed_execution_or_cleanup(tmp_path, monkeypatch, pg_double, failure):
    monkeypatch.setenv('RUNNER_TEMP', str(tmp_path))
    monkeypatch.setattr(native, 'source', lambda: {'commit': 'a' * 40, 'tree': 'b' * 40, 'attempt': 1})
    monkeypatch.setattr(native.os, 'geteuid', lambda: 0, raising=False)
    output = tmp_path / 'costflow-lane-a-linux/lane-a'
    output.mkdir(parents=True)
    # Ownership is observed on a real ordinary-user temporary directory. Only
    # execution identity, fixture creation and privileged operations are doubles.
    assert output.stat().st_uid != 0
    task = tmp_path / 'controlled-root-fixture'
    task.mkdir()
    monkeypatch.setattr(native, 'new_root_fixture', lambda: (task, 'nonce'))
    pg_double.Commands = lambda *args: SimpleNamespace()
    seen = []
    def pytest_double(destination, fixture, selected):
        assert destination == output and fixture == task and len(selected) == 11
        assert set(selected) == set(native.groups()['root4'] + native.groups()['filesystem7'])
        seen.append('pytest')
        if failure == 'pytest':
            raise RuntimeError('private-pytest-output')
        return 0
    def cleanup(*args):
        seen.append('cleanup')
        if failure == 'cleanup':
            raise RuntimeError('private-cleanup-output')
        return {'complete': True}
    monkeypatch.setattr(native, 'root_pytest', pytest_double)
    monkeypatch.setattr(native, 'cleanup_task', cleanup)
    changed = []
    monkeypatch.setattr(native.os, 'chown', lambda path, uid, gid: changed.append(Path(path)), raising=False)
    result = native.root_run(output)
    assert seen == ['pytest', 'cleanup']
    assert result['passed'] is (failure is None)
    assert result['cleanup']['complete'] is (failure != 'cleanup')
    assert changed == [output / 'root-execution.json']
    assert 'private-' not in (output / 'root-execution.json').read_text()


@pytest.mark.parametrize('defect', ['failed', 'source', 'root', 'cleanup', 'oversized'])
def test_prepared_rejects_unqualified_preflight(tmp_path, monkeypatch, defect):
    monkeypatch.setenv('RUNNER_TEMP', str(tmp_path))
    identity = {'commit': 'a' * 40, 'tree': 'b' * 40, 'attempt': 1}
    monkeypatch.setattr(native, 'source', lambda: identity)
    monkeypatch.setattr(native.os, 'geteuid', lambda: 1001, raising=False)
    record = {'passed': True, 'source': identity.copy(), 'uid': 1001, 'cleanup': {'complete': True}}
    if defect == 'failed':
        record['passed'] = False
    elif defect == 'source':
        record['source']['commit'] = 'c' * 40
    elif defect == 'root':
        record['uid'] = 0
    elif defect == 'cleanup':
        record['cleanup']['complete'] = False
    else:
        record['extra'] = 'x' * native.REPORT_BYTES
    (tmp_path / 'linux-native-prerequisites.json').write_text(json.dumps(record))
    with pytest.raises(native.Blocked, match='^CF_PREFLIGHT_REQUIRED$'):
        native.prepared()


@pytest.mark.parametrize('outer_failure', [False, True])
def test_main_keeps_inner_source_and_real_cleanup_but_records_outer_failure(tmp_path, monkeypatch, pg_double, outer_failure):
    monkeypatch.setenv('RUNNER_TEMP', str(tmp_path))
    report = tmp_path / 'linux-native-prerequisites.json'
    monkeypatch.setattr(sys, 'argv', ['native', '--prepare', '--output', str(report)])
    identity = {'commit': 'a' * 40, 'tree': 'b' * 40, 'attempt': 1}
    def source():
        if outer_failure:
            raise native.Blocked('CF_SOURCE_BINDING')
        return identity
    monkeypatch.setattr(native, 'source', source)
    monkeypatch.setattr(native, 'host_checks', lambda: {'uid': 1001, 'gid': 1001})
    monkeypatch.setattr(native, 'cleanup_task', lambda *args: {'complete': True, 'task_absent': True})
    original = native.prepare
    def fail_probe(commands):
        raise RuntimeError('private-inner-failure')
    monkeypatch.setattr(native, 'prepare', lambda path: original(path,
        commands_factory=lambda *args: SimpleNamespace(), probes=fail_probe))
    assert native.main() == 2
    result = json.loads(report.read_text())
    assert result['passed'] is False
    assert result['cleanup']['complete'] is (not outer_failure)
    if not outer_failure:
        assert result['source'] == identity and result['code'] == 'CF_NATIVE_PROBE'
    else:
        assert result['code'] == 'CF_SOURCE_BINDING'
    assert 'private-inner-failure' not in report.read_text()


@pytest.mark.parametrize('cancelled,expired', [(False, False), (True, False), (False, True)])
@pytest.mark.parametrize('kind', ['pg', 'compose'])
def test_owned_native_cleanup_uses_reserve_after_work_expiry(tmp_path, monkeypatch, pg_double, kind, cancelled, expired):
    monkeypatch.setattr(native.time, 'monotonic', lambda: 100)
    monkeypatch.setattr(native.os, 'geteuid', lambda: 1001, raising=False)
    monkeypatch.setattr(native.os, 'getegid', lambda: 1001, raising=False)
    executor = PGExecutor(tmp_path)
    executor.deadline, executor.work_deadline = 120, 90
    original = executor.run
    calls = []
    name = None
    def run(stage, args, **kwargs):
        nonlocal name
        calls.append(stage)
        if stage == 'image_inspect':
            return json.dumps([{'Architecture': 'amd64', 'Os': 'linux',
                                'RepoDigests': [native.IMAGE], 'Id': 'sha256:' + 'a' * 64}])
        if stage in {'compose_parser', 'compose_raw'}:
            return compose_output_double(stage, args)
        if stage == 'container_before':
            name = args[args.index('--filter') + 1][7:-1]
            return ''
        if stage in {'pg_sql', 'image_tools'}:
            if expired:
                executor.deadline = 99
            raise KeyboardInterrupt() if cancelled else RuntimeError('work exhausted')
        if stage in {'pg_stop', 'container_owned', 'container_identity', 'container_remove', 'container_after'}:
            assert executor.work_deadline == executor.deadline == 120
            if stage == 'container_owned':
                return 'owned-id'
            if stage == 'container_identity':
                return json.dumps([{'Name': '/' + name, 'Image': 'sha256:' + 'a' * 64}])
            if kind == 'compose':
                return ''
        return original(stage, args, **kwargs)
    executor.run = run
    error = native.Blocked if expired and kind == 'pg' else KeyboardInterrupt if cancelled else RuntimeError
    with pytest.raises(error):
        if kind == 'pg':
            native.pg_probe(executor)
        else:
            native.compose_probe(executor, '/usr/bin/docker')
    assert executor.work_deadline == 90
    if expired:
        assert not any(stage in {'pg_stop', 'container_owned', 'container_remove'} for stage in calls)
    else:
        assert calls[-1] == ('pg_stop' if kind == 'pg' else 'container_after')
        if kind == 'compose':
            assert 'container_remove' in calls


@pytest.mark.parametrize('stage', ['version_pg_isready', 'version_createdb', 'version_pg_dumpall',
                                 'version_pg_ctl', 'pg_dump', 'pg_list'])
def test_pg_functional_preflight_rejects_tool_and_archive_defects(tmp_path, pg_double, stage):
    executor = PGExecutor(tmp_path)
    original = executor.run
    def run(name, args, **kwargs):
        if name == stage:
            if name.startswith('version_'):
                return 'PostgreSQL 17.11'
            if name == 'pg_dump':
                Path(args[-1]).write_bytes(b'broken')
                return ''
            return 'missing synthetic table'
        return original(name, args, **kwargs)
    executor.run = run
    with pytest.raises(native.Blocked):
        native.pg_probe(executor)
    if stage.startswith('version_'):
        assert not any(name == 'initdb' for name, *_ in executor.calls)
    else:
        assert executor.calls[-1][0] == 'pg_stop'


@pytest.mark.parametrize('defect', ['shim', 'roundtrip'])
def test_kernel_shim_and_compression_functional_probe_rejects_failure(tmp_path, defect):
    calls = []
    def run(stage, args, **kwargs):
        calls.append((stage, args))
        if stage == 'pwsh':
            assert 'DllImport(' in args[-1] and 'shim.so' in args[-1]
            assert '[CostFlowProbe]::Value()' in args[-1]
            if defect == 'shim':
                raise native.Blocked('CF_NATIVE_PROBE')
        if stage == 'kernel':
            assert 'os.sched_setaffinity(' in args[-1] and 'os.sched_getaffinity(0)==set(' in args[-1]
        if stage == 'zstd_decompress':
            Path(args[-1]).write_bytes(b'damaged roundtrip')
        return ''
    executor = SimpleNamespace(task=tmp_path, run=run)
    with pytest.raises(native.Blocked):
        native.kernel_and_shim_probe(executor, {'gcc': 'controlled-gcc', 'pwsh': 'controlled-pwsh',
                                              'zstd': 'controlled-zstd'})
    assert calls[-1][0] == ('pwsh' if defect == 'shim' else 'zstd_decompress')


@pytest.mark.parametrize('stage,defect', [
    ('compose_parser', 'parser'), ('compose_raw', 'missing_environment'),
    ('compose_raw', 'missing_CF_RAW'), ('compose_raw', 'single_dollar'),
    ('compose_raw', 'host_replaced'), ('compose_raw', 'quotes_removed'),
    ('compose_raw', 'double_escape'), ('compose_raw', 'malformed'),
    ('compose_raw', 'oversized'), ('compose_raw', 'stderr_only'),
    ('compose_raw', 'old_argv'), ('compose_raw', 'unresolved_argv')])
def test_compose_parser_and_raw_environment_are_required_before_container_creation(tmp_path, pg_double, stage, defect):
    calls = []
    def run(name, args, **kwargs):
        calls.append(name)
        if name == 'image_inspect':
            return json.dumps([{'Architecture': 'amd64', 'Os': 'linux',
                                'RepoDigests': [native.IMAGE], 'Id': 'sha256:' + 'a' * 64}])
        if name in {'compose_parser', 'compose_raw'}:
            flags = (['--no-interpolate'] if defect == 'old_argv' else
                     ['--no-env-resolution'] if defect == 'unresolved_argv' else [])
            return compose_output_double(name, [*args, *(flags if name == stage else [])],
                                         defect=defect if name == stage else None)
        return ''
    executor = SimpleNamespace(task=tmp_path, run=run)
    with pytest.raises((native.Blocked, json.JSONDecodeError)):
        native.compose_probe(executor, 'controlled-docker')
    assert 'image_tools' not in calls and 'container_before' not in calls
    diagnostic = executor.native_diagnostic
    assert diagnostic['probe'] == 'compose' and diagnostic['substage'] == stage
    assert diagnostic['returncode'] == 0 and diagnostic['timeout'] is False
    assert diagnostic['sentinel_match'] is False
    assert 'private-' not in json.dumps(diagnostic)


@pytest.mark.parametrize('defect', ['nonzero', 'timeout', 'interrupted', 'malformed', 'missing_environment'])
def test_prepare_persists_safe_compose_substage_without_command_or_output(tmp_path, monkeypatch, defect):
    monkeypatch.setenv('RUNNER_TEMP', str(tmp_path))
    monkeypatch.setattr(native, 'source', lambda: {'commit': 'a' * 40, 'tree': 'b' * 40})
    monkeypatch.setattr(native, 'host_checks', lambda: {'uid': 1001, 'gid': 1001})
    class ControlledConfig(pg.Commands):
        def run(self, stage, args, **kwargs):
            if stage == 'compose_raw':
                if defect == 'nonzero':
                    self.receipt['commands'] = [{'stage': stage, 'returncode': 7,
                        'argv': ['private-argument'], 'tail': 'private-stderr'}]
                    raise pg.Blocked(stage + ':command_failed')
                if defect == 'timeout':
                    raise subprocess.TimeoutExpired(['private-command'], 5, output='private-output')
                if defect == 'interrupted':
                    raise pg.Blocked(stage + ':timeout_or_interrupted')
            return compose_output_double(stage, args, defect=defect if stage == 'compose_raw' else None)
    report = tmp_path / 'linux-native-prerequisites.json'
    def probe(commands):
        return native.compose_config_probe(commands, 'controlled-docker', native.clean_env())
    with pytest.raises(native.Blocked):
        native.prepare(report, commands_factory=ControlledConfig, probes=probe)
    result = json.loads(report.read_text())
    diagnostic = result['failure_diagnostic']
    assert not result['passed'] and result['cleanup']['complete']
    assert diagnostic['probe'] == 'compose' and diagnostic['substage'] == 'compose_raw'
    assert diagnostic['returncode'] == (7 if defect == 'nonzero' else
                                       0 if defect in {'malformed', 'missing_environment'} else None)
    assert diagnostic['timeout'] is (True if defect == 'timeout' else
                                     None if defect == 'interrupted' else False)
    expected_type = {'timeout': 'TimeoutExpired', 'malformed': 'JSONDecodeError'}.get(defect, 'Blocked')
    assert diagnostic['exception_type'] == expected_type
    assert 'private-' not in report.read_text()
    assert result['cleanup']['resources']['docker']['state'] == 'not_created'


@pytest.mark.parametrize('wrong_device', [False, True])
def test_other_device_probe_requires_payload_readback_and_owned_cleanup(tmp_path, monkeypatch, pg_double, wrong_device):
    # Controlled device metadata, ordinary temporary bytes; never /dev/shm.
    def fixture(*, resource, persist=None):
        native.owned_directory(resource, tmp_path, 'nonce')
        return tmp_path, 'nonce'
    monkeypatch.setattr(native, 'new_other_fixture', fixture)
    original = Path.stat
    root_device = Path('/').stat().st_dev
    def stat_double(path, **kwargs):
        if path == tmp_path / 'payload':
            return SimpleNamespace(st_dev=root_device + (not wrong_device))
        return original(path, **kwargs)
    monkeypatch.setattr(Path, 'stat', stat_double)
    cleaned = []
    def cleanup(task, nonce, **kwargs):
        assert task == tmp_path and nonce == 'nonce'
        assert (task / 'payload').read_bytes() == b'actual other-device fixture'
        cleaned.append(task)
        return {'complete': True, 'task_absent': True}
    monkeypatch.setattr(pg_double, 'cleanup_owned', cleanup)
    commands = PGExecutor(tmp_path)
    if wrong_device:
        with pytest.raises(native.Blocked, match='^CF_OTHER_DEVICE$'):
            native.other_device_probe(commands)
    else:
        assert native.other_device_probe(commands)['device'] != root_device
    assert cleaned == [tmp_path]


@pytest.fixture
def prepare_identity(tmp_path, monkeypatch):
    monkeypatch.setenv('RUNNER_TEMP', str(tmp_path))
    identity = {'commit': 'a' * 40, 'tree': 'b' * 40, 'attempt': 1}
    monkeypatch.setattr(native, 'source', lambda: identity)
    monkeypatch.setattr(native, 'host_checks', lambda: {'uid': 1000, 'gid': 1000})
    return tmp_path / 'linux-native-prerequisites.json'


@pytest.mark.parametrize('cleanup_failure', ['container_remove', 'container_after'])
@pytest.mark.parametrize('payload_failure', [False, True])
def test_prepare_docker_failure_keeps_container_identity_and_task_evidence(
        tmp_path, prepare_identity, cleanup_failure, payload_failure):
    class ControlledDocker(pg.Commands):
        def run(self, stage, args, **kwargs):
            if stage == 'image_inspect':
                return json.dumps([{'Architecture': 'amd64', 'Os': 'linux',
                                    'RepoDigests': [native.IMAGE], 'Id': 'sha256:' + 'a' * 64}])
            if stage in {'compose_parser', 'compose_raw'}:
                return compose_output_double(stage, args)
            if stage == 'container_before':
                self.name = args[args.index('--filter') + 1][7:-1]
            if stage == 'image_tools' and payload_failure:
                raise native.Blocked('CF_CONTROLLED_PAYLOAD')
            if stage == 'container_owned':
                return 'abcdef'
            if stage == 'container_identity':
                return json.dumps([{'Name': '/' + self.name, 'Image': 'sha256:' + 'a' * 64}])
            if stage == cleanup_failure:
                raise native.Blocked('CF_CONTROLLED_CLEANUP')
            return ''
    with pytest.raises(native.Blocked) as raised:
        native.prepare(prepare_identity, commands_factory=ControlledDocker,
                       probes=lambda c: native.compose_probe(c, 'controlled-docker'))
    saved = json.loads(prepare_identity.read_text())
    assert saved['passed'] is False and saved['cleanup']['complete'] is False
    assert saved['code'] == ('CF_CONTROLLED_PAYLOAD' if payload_failure else 'CF_CONTROLLED_CLEANUP')
    assert raised.value.recorded_report == prepare_identity
    resources = saved['cleanup']['resources']
    docker = resources['docker']
    assert docker['state'] == 'created' and docker['id'] == 'abcdef'
    assert docker['image_id'] == 'sha256:' + 'a' * 64 and docker['identity_verified']
    assert docker['name'].startswith('costflow-ci-tool-probe-')
    assert docker.get('remove_succeeded', False) is (cleanup_failure == 'container_after')
    assert docker['cleanup_code'] == 'CF_COMPOSE_CLEANUP' and not docker.get('absent')
    assert resources['processes']['state'] == resources['other_device']['state'] == 'not_created'
    task = resources['task']
    assert task['preserved'] and Path(task['path']).is_dir()
    assert (Path(task['path']) / '.owner').read_text() == task['nonce']
    assert task['inode'] == Path(task['path']).stat().st_ino


@pytest.mark.parametrize('payload_failure,cleanup_failure', [(False, False), (True, False),
                                                            (False, True), (True, True)])
def test_prepare_other_device_payload_and_cleanup_are_independent(
        tmp_path, monkeypatch, prepare_identity, payload_failure, cleanup_failure):
    other = tmp_path / 'controlled-other'
    def fixture(*, resource, persist=None):
        other.mkdir(mode=0o700)
        native.owned_directory(resource, other, 'controlled-nonce')
        if persist is not None:
            persist()
        (other / '.owner').write_text('controlled-nonce')
        return other, 'controlled-nonce'
    monkeypatch.setattr(native, 'new_other_fixture', fixture)
    original_stat, original_cleanup = Path.stat, pg.cleanup_owned
    root_device = Path('/').stat().st_dev
    def metadata(path, **kwargs):
        if path == other / 'payload':
            return SimpleNamespace(st_dev=root_device + (not payload_failure),
                                   st_mode=original_stat(path, **kwargs).st_mode)
        return original_stat(path, **kwargs)
    monkeypatch.setattr(Path, 'stat', metadata)
    def cleanup(task, nonce, **kwargs):
        if task == other and cleanup_failure:
            raise native.Blocked('CF_CONTROLLED_OTHER_CLEANUP')
        return original_cleanup(task, nonce, **kwargs)
    monkeypatch.setattr(pg, 'cleanup_owned', cleanup)
    if payload_failure or cleanup_failure:
        with pytest.raises(native.Blocked):
            native.prepare(prepare_identity, probes=native.other_device_probe)
    else:
        native.prepare(prepare_identity, probes=native.other_device_probe)
    saved = json.loads(prepare_identity.read_text())
    assert saved['passed'] is (not payload_failure and not cleanup_failure)
    assert saved['cleanup']['complete'] is (not cleanup_failure)
    resources = saved['cleanup']['resources']
    owned = resources['other_device']
    assert owned['path'] == str(other) and owned['nonce'] == 'controlled-nonce'
    assert owned['state'] == ('created' if cleanup_failure else 'absent')
    assert owned.get('absent', False) is (not cleanup_failure)
    assert resources['docker']['state'] == resources['processes']['state'] == 'not_created'
    if payload_failure:
        assert saved['code'] == owned['probe_code'] == 'CF_OTHER_DEVICE'
    if cleanup_failure:
        assert other.is_dir() and owned['cleanup_code'] == 'CF_OTHER_DEVICE_CLEANUP'
        assert resources['task']['preserved'] and Path(resources['task']['path']).is_dir()
    else:
        assert not other.exists() and resources['task']['evidence']['task_absent']


@pytest.mark.parametrize('stage', ['work', 'cleanup_processes', 'cleanup_owned', 'report_before', 'report_after'])
@pytest.mark.parametrize('repeated,prior_failure', [(False, False), (True, False), (True, True)])
def test_actual_sigterm_keeps_complete_report_and_first_failure(tmp_path, stage, repeated, prior_failure):
    # Fresh ordinary subprocess; real signal handlers, mask, timer, Commands
    # cleanup and literal file cleanup. No native prerequisite is executed.
    code = r'''
        import json, os, signal, sys
        from pathlib import Path
        from scripts import ci_native_prerequisites as native
        from scripts import private_postgres_source as pg
        root, stage, repeated, prior = Path(sys.argv[2]), sys.argv[3], sys.argv[4] == 'True', sys.argv[5] == 'True'
        assert os.geteuid() != 0
        os.environ['RUNNER_TEMP'] = str(root)
        identity = {'commit': 'a' * 40, 'tree': 'b' * 40, 'attempt': 1}
        native.source = lambda: identity
        native.host_checks = lambda: {'uid': os.geteuid(), 'gid': os.getegid()}
        old_handlers = {s: signal.getsignal(s) for s in pg.CANCEL_SIGNALS}
        old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, [])
        old_timer = signal.getitimer(signal.ITIMER_REAL)
        original_processes, original_owned, original_write = pg.Commands.cleanup_processes, pg.cleanup_owned, native.write_report
        sent, writes, tracked = [], [], []
        def cancel(at):
            if at in sent:
                return
            if at == stage or repeated and at in ('cleanup_processes', 'cleanup_owned', 'report_after'):
                sent.append(at)
                os.kill(os.getpid(), signal.SIGTERM)
                if at != 'work':
                    assert signal.SIGTERM in signal.sigpending()
                    os.kill(os.getpid(), signal.SIGTERM)
        def processes(self):
            cancel('cleanup_processes')
            return original_processes(self)
        def owned(*args, **kwargs):
            cancel('cleanup_owned')
            return original_owned(*args, **kwargs)
        def write(path, record, **kwargs):
            assert tracked and kwargs['deadline'] == tracked[0].deadline
            assert tracked[0].work_deadline == tracked[0].deadline - 30
            cancel('report_before')
            result = original_write(path, record, **kwargs)
            writes.append(path.read_bytes())
            cancel('report_after')
            return result
        pg.Commands.cleanup_processes, pg.cleanup_owned, native.write_report = processes, owned, write
        def probe(commands):
            tracked.append(commands)
            commands.run('controlled_python', [sys.executable, '-I', '-B', '-c', 'pass'], timeout=2, env=native.clean_env())
            if prior:
                raise native.Blocked('CF_CONTROLLED_PAYLOAD')
            cancel('work')
            return {'controlled_python_only': True}
        original_prepare = native.prepare
        native.prepare = lambda path: original_prepare(path, probes=probe)
        report = root / 'linux-native-prerequisites.json'
        sys.argv = ['native', '--prepare', '--output', str(report)]
        assert native.main() == 2
        saved = json.loads(report.read_text())
        assert not saved['passed'] and saved['source'] == identity
        assert saved['code'] == ('CF_CONTROLLED_PAYLOAD' if prior else 'CF_CANCELLED')
        assert saved['cancellation']['requested'] and saved['cancellation']['signals'] == ['SIGTERM']
        assert saved['cleanup']['complete']
        resources = saved['cleanup']['resources']
        assert resources['task']['absent'] and not Path(resources['task']['path']).exists()
        assert resources['docker']['state'] == resources['other_device']['state'] == 'not_created'
        proc = resources['processes']
        assert proc['state'] == 'absent' and proc['absent']
        assert proc['owned_processes_absent'] and proc['owned_process_groups_absent'] and proc['owned_detached_processes_absent']
        assert len(proc['registered']) == 1 and proc['registered'][0]['start_ticks']
        pid = proc['registered'][0]['pid']
        assert not Path('/proc', str(pid)).exists() and tracked[0].group_absent(pid)
        assert writes and writes[-1] == report.read_bytes()
        # An outer main fallback would lose source and every resource identity.
        assert all('resources' in json.loads(raw)['cleanup'] for raw in writes)
        assert signal.getitimer(signal.ITIMER_REAL) == old_timer
        assert signal.pthread_sigmask(signal.SIG_BLOCK, []) == old_mask
        assert all(signal.getsignal(s) == h for s, h in old_handlers.items())
        assert not signal.sigpending().intersection(pg.CANCEL_SIGNALS)
    '''
    invocation = ('import sys;sys.path.insert(0,sys.argv[1]);\n' + textwrap.dedent(code))
    completed = subprocess.run([sys.executable, '-I', '-B', '-c', invocation, str(native.ROOT),
                                str(tmp_path), stage, str(repeated), str(prior_failure)],
                               env=native.clean_env(), capture_output=True, text=True, timeout=10)
    assert completed.returncode == 0, completed.stderr


def test_actual_work_alarm_leaves_reserved_cleanup_and_full_report(tmp_path):
    code = r'''
        import json, os, signal, sys, time
        from pathlib import Path
        from scripts import ci_native_prerequisites as native
        from scripts import private_postgres_source as pg
        root = Path(sys.argv[2])
        os.environ['RUNNER_TEMP'] = str(root)
        assert os.geteuid() != 0
        native.source = lambda: {'commit': 'a' * 40, 'tree': 'b' * 40}
        native.host_checks = lambda: {'uid': os.geteuid(), 'gid': os.getegid()}
        assert native.PROBE_SECONDS == native.ROOT_SECONDS == 120
        native.PROBE_SECONDS, native.CLEANUP_RESERVE_SECONDS = 1.5, 1.35
        original = pg.cleanup_owned
        def cleanup(task, nonce, **kwargs):
            assert 0 < kwargs['deadline'] - time.monotonic() <= 1.5
            time.sleep(.2)
            return original(task, nonce, **kwargs)
        pg.cleanup_owned = cleanup
        report = root / 'linux-native-prerequisites.json'
        started = time.monotonic()
        try:
            native.prepare(report, probes=lambda commands: time.sleep(2))
        except native.Blocked as error:
            assert error.recorded_report == report
        else:
            raise AssertionError('work alarm did not interrupt')
        saved = json.loads(report.read_text())
        assert saved['code'] == 'CF_PREFLIGHT_TIMEOUT' and not saved['passed']
        assert saved['cancellation']['signals'] == ['SIGALRM']
        assert saved['cleanup']['complete'] and saved['cleanup']['resources']['task']['absent']
        assert time.monotonic() - started < 1.5
        assert not signal.sigpending().intersection(pg.CANCEL_SIGNALS)
    '''
    completed = subprocess.run([sys.executable, '-I', '-B', '-c',
                                'import sys;sys.path.insert(0,sys.argv[1]);\n' + textwrap.dedent(code),
                                str(native.ROOT), str(tmp_path)],
                               env=native.clean_env(), capture_output=True, text=True, timeout=5)
    assert completed.returncode == 0, completed.stderr


def test_native_module_has_exact_linux_owner_and_no_windows_collection_or_skip(request):
    from scripts import ci_postgres_partition as partition
    from tests import conftest
    module = 'tests/test_ci_native_prerequisites.py'
    assert module in partition.LINUX_OWNER_MODULES
    assert module.rsplit('/', 1)[1] in conftest._non_linux_owner_collect_ignore('win32')
    assert conftest._non_linux_owner_collect_ignore('linux') == []
    collected = [item.nodeid for item in request.session.items if item.nodeid.startswith(module + '::')]
    assert collected and len(collected) == len(set(collected))
    assert any('test_root_receipt_never_qualifies_failed_execution_or_cleanup' in node for node in collected)
    for node in collected:
        for lane in ('a', 'b', 'c'):
            assert partition.node_platform(node, lane) == 'linux'
    manifest = native.groups()
    nodes = [node for values in manifest.values() for node in values]
    assert len(nodes) == len(set(nodes)) == 71
    root = manifest['root4'] + manifest['filesystem7']
    assert len(root) == len(set(root)) == 11
    assert set(root) <= set(nodes)
    assert all(partition.node_platform(node, 'a') == 'linux' for node in nodes)


@pytest.mark.parametrize('timing', ['replace_then_deadline', 'late_sigterm_rewrite_denied'])
def test_prepared_refuses_green_snapshot_after_finalization_failure(tmp_path, timing):
    # Exactly two failure timings; ordinary bytes and real cancellation handlers.
    # Neither the retained full cleanup proof nor the green JSON is overwritten.
    code = r'''
        import json, os, signal, sys, time
        from pathlib import Path
        from scripts import ci_native_prerequisites as native
        root, timing = Path(sys.argv[2]), sys.argv[3]
        assert os.geteuid() != 0
        os.environ['RUNNER_TEMP'] = str(root)
        identity = {'commit': 'a' * 40, 'tree': 'b' * 40, 'attempt': 1}
        native.source = lambda: identity
        native.host_checks = lambda: {'uid': os.geteuid(), 'gid': os.getegid()}
        report = root / 'linux-native-prerequisites.json'
        monotonic, original_replace, original_write = time.monotonic, Path.replace, native.write_report
        expired, commands, writes = [], [], []
        time.monotonic = lambda: expired[0] if expired else monotonic()
        def replace(path, target):
            result = original_replace(path, target)
            if Path(target) == report and timing == 'replace_then_deadline':
                expired.append(commands[0].deadline + .01)
            return result
        def write(path, record, **kwargs):
            result = original_write(path, record, **kwargs)
            writes.append(path.read_bytes())
            if timing == 'late_sigterm_rewrite_denied' and not expired:
                expired.append(kwargs['deadline'] + .01)
                os.kill(os.getpid(), signal.SIGTERM)
                os.kill(os.getpid(), signal.SIGTERM)
                assert signal.SIGTERM in signal.sigpending()
            return result
        Path.replace, native.write_report = replace, write
        def probe(value):
            commands.append(value)
            return {'controlled_bytes_only': True}
        prepare = native.prepare
        native.prepare = lambda path: prepare(path, probes=probe)
        sys.argv = ['native', '--prepare', '--output', str(report)]
        assert native.main() == 2
        green = report.read_bytes()
        saved = json.loads(green)
        assert saved['passed'] is True and saved['source'] == identity
        assert saved['cleanup']['complete'] and saved['cleanup']['resources']['task']['absent']
        assert not Path(saved['cleanup']['resources']['task']['path']).exists()
        assert report.with_suffix('.pending').is_file()
        try:
            native.prepared()
        except native.Blocked as error:
            assert str(error) == 'CF_PREFLIGHT_REQUIRED'
        else:
            raise AssertionError('unfinished green snapshot qualified')
        assert report.read_bytes() == green
        if timing == 'late_sigterm_rewrite_denied':
            assert len(writes) == 1 and writes[0] == green
        print(json.dumps({'timing': timing, 'prepare_exit_code': 2, 'snapshot_passed': True,
                          'cleanup_evidence_preserved': True, 'pending_marker': True,
                          'prepared_rejected': True, 'native_executed': False}))
    '''
    completed = subprocess.run([sys.executable, '-I', '-B', '-c',
                                'import sys;sys.path.insert(0,sys.argv[1]);\n' + textwrap.dedent(code),
                                str(native.ROOT), str(tmp_path), timing],
                               env=native.clean_env(), capture_output=True, text=True, timeout=5)
    assert completed.returncode == 0, completed.stderr
    assert ('CF_REPORT_TIMEOUT' if timing == 'replace_then_deadline' else 'CF_CANCELLED') in completed.stderr
    print(completed.stdout.strip())

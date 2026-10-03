"""Synthetic probe-controller contracts; never run DPAPI, Setup, UI or CI."""

import copy
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from scripts import cloud_windows_historical_diagnostic as diagnostic


def test_regular_handles_and_safe_structured_child_failure(monkeypatch):
    def child(args, **kwargs):
        assert kwargs['stdin'] == subprocess.DEVNULL and not kwargs['check']
        assert 'capture_output' not in kwargs
        assert kwargs['stdout'].fileno() >= 0 and kwargs['stderr'].fileno() >= 0
        kwargs['stderr'].write(b'SECRET stderr/path\nCOSTFLOW_PROBE_PHASE:cache_protect\n')
        kwargs['stdout'].write(json.dumps({'schema': diagnostic.PROBE_SCHEMA, 'passed': False,
            'failure': {'phase': 'cache_protect', 'exception_kind': 'PermissionError', 'os_error': 5}}).encode())
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(diagnostic.subprocess, 'run', child)
    with pytest.raises(diagnostic.HistoricalChildFailure) as caught:
        diagnostic.run_json('SECRET-command', role='probe')
    receipt = caught.value.receipt
    assert receipt['diagnostic_code'] == 'child.probe_failed'
    assert receipt['child_process']['exit_code'] == 1
    assert receipt['child_process']['probe_phase'] == 'cache_protect'
    assert receipt['child_process']['os_error'] == 5
    assert 'SECRET' not in json.dumps(receipt) + str(caught.value)


@pytest.mark.parametrize('mode,code', [('timeout', 'child.timeout'), ('start', 'child.start_failed'),
    ('cap', 'child.output_limit'), ('nonjson', 'child.exit'), ('json', 'child.json_invalid'),
    ('unknownphase', 'child.exit'), ('listphase', 'child.exit'), ('secretfield', 'child.exit')])
def test_child_failures_are_bounded_fixed_and_sanitized(monkeypatch, mode, code):
    def child(args, **kwargs):
        kwargs['stderr'].write(b'SECRET\nCOSTFLOW_PROBE_PHASE:ownership_before\n')
        if mode == 'timeout':
            raise subprocess.TimeoutExpired('SECRET-command', 30, output=b'SECRET')
        if mode == 'start':
            raise FileNotFoundError(2, 'SECRET', '/SECRET')
        if mode == 'cap':
            kwargs['stdout'].write(b'x' * (256 * 1024 + 1))
        elif mode in {'nonjson', 'json'}:
            kwargs['stdout'].write(b'SECRET-invalid')
        else:
            failure = {'phase': 'SECRET' if mode == 'unknownphase' else 'ownership_before',
                       'exception_kind': 'RuntimeError', 'os_error': None}
            if mode == 'listphase':
                failure['phase'] = []
            if mode == 'secretfield':
                failure['secret'] = 'SECRET'
            kwargs['stdout'].write(json.dumps({'schema': diagnostic.PROBE_SCHEMA,
                'passed': False, 'failure': failure}).encode())
        return SimpleNamespace(returncode=0 if mode == 'json' else 1)
    monkeypatch.setattr(diagnostic.subprocess, 'run', child)
    with pytest.raises(diagnostic.HistoricalChildFailure) as caught:
        diagnostic.run_json('SECRET', role='probe')
    assert caught.value.receipt['diagnostic_code'] == code
    assert 'SECRET' not in json.dumps(caught.value.receipt) + str(caught.value)
    if mode == 'timeout':
        assert caught.value.receipt['child_process']['timed_out']
        assert caught.value.receipt['child_process']['probe_phase'] == 'ownership_before'


def test_unknown_child_metadata_cannot_enter_receipt():
    error = diagnostic.HistoricalChildFailure('child.exit', {'raw_error': 'SECRET', 'role': 'SECRET',
        'probe_phase': [], 'exception_kind': 'SECRET', 'os_error': True, 'exit_code': 1})
    assert error.receipt['child_process'] == {'exit_code': 1}


@pytest.fixture
def ancestry(tmp_path, monkeypatch):
    base = tmp_path / 'base-python.exe'
    launcher = tmp_path / 'venv-python.exe'
    base.write_bytes(b'synthetic-base-python')
    launcher.write_bytes(b'synthetic-venv-launcher')
    base_image, launcher_image = diagnostic.python_image(str(base)), diagnostic.python_image(str(launcher))
    rows = {10: {'pid': 10, 'parent_pid': 1, 'created': 100., 'image': base_image},
            20: {'pid': 20, 'parent_pid': 10, 'created': 101., 'image': launcher_image},
            30: {'pid': 30, 'parent_pid': 20, 'created': 102., 'image': base_image}}
    commands = {20: [str(launcher), str(Path(diagnostic.__file__).resolve()), '--probe', 'seed'],
                30: [str(launcher), str(Path(diagnostic.__file__).resolve()), '--probe', 'seed']}
    monkeypatch.setattr(diagnostic, 'os', SimpleNamespace(getpid=lambda: 30, getppid=lambda: rows[30]['parent_pid']))
    monkeypatch.setattr(diagnostic.sys, 'platform', 'win32')
    monkeypatch.setattr(diagnostic.sys, 'version_info', (3, 13, 7))
    monkeypatch.setattr(diagnostic.sys, 'executable', str(launcher))
    monkeypatch.setattr(diagnostic.sys, '_base_executable', str(base))
    monkeypatch.setattr(diagnostic.sys, 'argv', commands[30][1:].copy())
    monkeypatch.setattr(diagnostic, 'python_process', lambda pid: copy.deepcopy(rows[pid]))
    monkeypatch.setattr(psutil, 'Process', lambda pid: SimpleNamespace(cmdline=lambda: commands[pid].copy()))
    owner = {'parent_pid': 10, 'python_identity': {'controller': copy.deepcopy(rows[10]),
                                                'launcher': launcher_image, 'base': base_image}}
    return owner, rows, commands


def test_only_exact_single_locked_venv_hop_is_accepted(ancestry):
    owner, rows, _ = ancestry
    witness = {}
    diagnostic.verify_python_parent(owner, witness)
    assert witness['launcher_hops'] == 1 and witness['images_verified'] and witness['arguments_verified']
    assert witness['controller_pid'] == 10 and witness['parent_pid'] == 20 and witness['child_pid'] == 30
    rows[30]['parent_pid'] = 10
    witness = {}
    diagnostic.verify_python_parent(owner, witness)
    assert witness['launcher_hops'] == 0


@pytest.mark.parametrize('mutation', ['controller-birth', 'controller-hash', 'launcher-hash', 'base-hash',
    'parent-image', 'sibling', 'two-hops', 'parent-birth', 'child-image', 'child-arguments',
    'launcher-arguments', 'runtime', 'platform', 'identity-recheck'])
def test_venv_ownership_rejects_every_unrelated_or_drifting_identity(ancestry, monkeypatch, mutation):
    owner, rows, commands = ancestry
    if mutation == 'controller-birth':
        rows[10]['created'] += 1
    elif mutation in {'controller-hash', 'launcher-hash', 'base-hash'}:
        field = {'controller-hash': 'controller', 'launcher-hash': 'launcher', 'base-hash': 'base'}[mutation]
        image = owner['python_identity'][field]
        if field == 'controller':
            image = image['image']
        image['sha256'] = '0' * 64
    elif mutation == 'parent-image':
        rows[20]['image'] = rows[30]['image']
    elif mutation in {'sibling', 'two-hops'}:
        rows[20]['parent_pid'] = 99
    elif mutation == 'parent-birth':
        rows[20]['created'] = 99.
    elif mutation == 'child-image':
        rows[30]['image'] = rows[20]['image']
    elif mutation in {'child-arguments', 'launcher-arguments'}:
        commands[30 if mutation == 'child-arguments' else 20][-1] = 'read'
    elif mutation == 'runtime':
        monkeypatch.setattr(diagnostic.sys, 'version_info', (3, 13, 8))
    elif mutation == 'platform':
        monkeypatch.setattr(diagnostic.sys, 'platform', 'linux')
    else:
        calls = {}
        def drift(pid):
            calls[pid] = calls.get(pid, 0) + 1
            row = copy.deepcopy(rows[pid])
            if pid == 20 and calls[pid] > 1:
                row['created'] += 1
            return row
        monkeypatch.setattr(diagnostic, 'python_process', drift)
    with pytest.raises(RuntimeError):
        diagnostic.verify_python_parent(owner, {})


@pytest.fixture
def probe_boundary(tmp_path, monkeypatch):
    data = tmp_path / 'CostFlow'
    args = SimpleNamespace(data=data, ownership=tmp_path / 'owner.json', ownership_sha256='a' * 64,
                           source_commit='1' * 40, source_tree='2' * 40, probe='seed')
    monkeypatch.setattr(diagnostic, 'os', SimpleNamespace(name='nt', environ={'APPDATA': str(tmp_path),
        'GITHUB_ACTIONS': 'true', 'RUNNER_OS': 'Windows', 'GITHUB_RUN_ATTEMPT': '1'}))
    monkeypatch.setattr(diagnostic.cloud_dev, 'check_python', lambda: None)
    monkeypatch.setattr(diagnostic.cloud_dev, 'check_locks', lambda: None)
    monkeypatch.setattr(diagnostic.cloud_dev, 'check_source', lambda **_: None)
    monkeypatch.setattr(diagnostic.sys, 'argv', [str(Path(diagnostic.__file__).resolve()), '--probe', 'seed',
        '--data', str(data), '--source-commit', args.source_commit, '--source-tree', args.source_tree,
        '--ownership', str(args.ownership), '--ownership-sha256', args.ownership_sha256])
    def owned(*_, witness, **__):
        witness.update(parent_pid=10, launcher_hops=1)
        return {'challenge': 'a' * 32, 'python_identity': {}}
    monkeypatch.setattr(diagnostic, 'profile_ownership', owned)
    return args


@pytest.mark.parametrize('phase', ['python', 'locks', 'ownership_before', 'source_before', 'cache_protect',
                                 'cache_unprotect', 'ownership_after'])
def test_exact_probe_failure_phase_retains_no_exception_text(probe_boundary, monkeypatch, capsys, phase):
    args = probe_boundary
    def fail(*_, **__):
        raise PermissionError(5, 'SECRET-error', '/SECRET-path')
    def probe(data, seed, checkpoint):
        checkpoint('cache_protect')
        if phase == 'cache_protect':
            fail()
        checkpoint('cache_unprotect')
        if phase == 'cache_unprotect':
            fail()
        data.mkdir()
        return {'pid': 30}
    monkeypatch.setattr(diagnostic, 'probe', probe)
    if phase in {'python', 'locks'}:
        monkeypatch.setattr(diagnostic.cloud_dev, 'check_' + phase, fail)
    elif phase == 'source_before':
        monkeypatch.setattr(diagnostic.cloud_dev, 'check_source', fail)
    elif phase in {'ownership_before', 'ownership_after'}:
        original = diagnostic.profile_ownership
        calls = []
        def ownership(*pos, **kw):
            calls.append(1)
            if len(calls) == (1 if phase == 'ownership_before' else 2):
                fail()
            return original(*pos, **kw)
        monkeypatch.setattr(diagnostic, 'profile_ownership', ownership)
    result = diagnostic.execute_probe(args)
    assert result == {'schema': diagnostic.PROBE_SCHEMA, 'passed': False,
        'failure': {'phase': phase, 'exception_kind': 'PermissionError', 'os_error': 5}}
    assert 'SECRET' not in json.dumps(result) + capsys.readouterr().err


def test_probe_rechecks_ownership_after_synthetic_database_access(probe_boundary, monkeypatch):
    def probe(data, seed, checkpoint):
        data.mkdir()
        return {'pid': 30}
    monkeypatch.setattr(diagnostic, 'probe', probe)
    calls = []
    def changed(*_, witness, **__):
        calls.append(1)
        witness.update(parent_pid=10 if len(calls) == 1 else 99)
        return {'challenge': 'a' * 32, 'python_identity': {}}
    monkeypatch.setattr(diagnostic, 'profile_ownership', changed)
    result = diagnostic.execute_probe(probe_boundary)
    assert not result['passed'] and result['failure']['phase'] == 'ownership_after'


def test_full_driver_retains_seed_witness_if_reader_fails(tmp_path, monkeypatch):
    appdata = tmp_path / 'appdata'
    appdata.mkdir()
    monkeypatch.setattr(diagnostic, 'os', SimpleNamespace(name='nt', getpid=os.getpid,
        environ={'APPDATA': str(appdata), 'GITHUB_ACTIONS': 'true', 'RUNNER_OS': 'Windows', 'GITHUB_RUN_ATTEMPT': '1'}))
    monkeypatch.setattr(diagnostic, 'python_ownership', lambda: {})
    monkeypatch.setattr(diagnostic.cloud_dev, 'check_source', lambda **_: None)
    monkeypatch.setattr(psutil, 'process_iter', lambda *_, **__: [])
    monkeypatch.setattr(diagnostic, 'verify_public_provenance', lambda *_, **__: None)
    monkeypatch.setattr(diagnostic, 'default_desktop', lambda *_: None)
    baseline = {'session_id': 2, 'active': True, 'desktop': 'WinSta0/Default', 'windows': {},
                'processes': {}, 'security': {role: [] for role in diagnostic.SECURITY_PROCESSES},
                'passive': {'context': {}, 'windows': {}, 'signers': {}}}
    monkeypatch.setattr(diagnostic, 'observe_windows', lambda *_: baseline)
    monkeypatch.setattr(diagnostic, 'desktop_context', lambda: {'session_query_succeeded': True,
        'station_available': True, 'station_is_winsta0': True, 'thread_desktop_available': True,
        'thread_desktop_is_default': True})
    monkeypatch.setattr(diagnostic, 'local_process_session', lambda *_: 2)
    writer = {'pid': 30, 'dpapi_default_protector': True, 'settings_preserved': True, 'cache_canonical_hash': 'a' * 64}
    calls = []
    def run(*_, **kwargs):
        assert kwargs['role'] == 'probe'
        calls.append(1)
        if len(calls) == 1:
            return writer
        raise diagnostic.HistoricalChildFailure('child.probe_failed', {'role': 'probe', 'probe_phase': 'cache_unprotect',
            'exit_code': 1, 'exception_kind': 'ReadCacheProtectionError'})
    monkeypatch.setattr(diagnostic, 'run_json', run)
    context = {'freeze': {'source': {'commit': '1' * 40, 'tree': '2' * 40}}, 'freeze_sha256': 'a' * 64,
               'files': {}, 'proof': {'files': {'image': {'sha256': 'c' * 64}}}}
    root = tmp_path / 'full'
    result = diagnostic.execute(context, str(root), diagnostic.CONFIRM)
    assert result['steps']['dpapi_cold_persistence'] == {'writer': writer, 'reader': None}
    assert result['failure']['child_process']['probe_phase'] == 'cache_unprotect'
    assert not result['packaged_code_executed']
    assert json.loads((root / 'evidence/receipt.json').read_text()) == result


@pytest.mark.parametrize('mutation', [None, 'secret', 'truthy', 'hash', 'unknown-witness', 'pid', 'birth', 'two-hops'])
def test_probe_success_receipt_is_exact_sanitized_and_image_bound(monkeypatch, mutation):
    witness = {'controller_pid': 10, 'controller_created': 100., 'parent_pid': 20, 'parent_created': 101.,
               'child_pid': 30, 'child_created': 102., 'launcher_hops': 1,
               'images_verified': True, 'arguments_verified': True}
    value = {'schema': diagnostic.PROBE_SCHEMA, 'passed': True, 'ownership_process': witness, 'pid': 30,
             'dpapi_default_protector': True, 'settings_preserved': True, 'cache_canonical_hash': 'a' * 64,
             'sqlite_integrity': 'ok'}
    if mutation == 'secret':
        value['SECRET'] = 'SECRET'
    elif mutation == 'truthy':
        value['dpapi_default_protector'] = 1
    elif mutation == 'hash':
        value['cache_canonical_hash'] = 'SECRET'
    elif mutation == 'unknown-witness':
        witness['SECRET'] = 'SECRET'
    elif mutation == 'pid':
        witness['child_pid'] = 99
    elif mutation == 'birth':
        witness['parent_created'] = 99.
    elif mutation == 'two-hops':
        witness['launcher_hops'] = 2
    def child(*_, **kwargs):
        kwargs['stdout'].write(json.dumps(value).encode())
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(diagnostic.subprocess, 'run', child)
    if mutation is None:
        assert diagnostic.run_json('synthetic', role='probe') == value
    else:
        with pytest.raises(diagnostic.HistoricalChildFailure) as caught:
            diagnostic.run_json('synthetic', role='probe')
        assert caught.value.receipt['diagnostic_code'] == 'child.json_invalid'
        assert 'SECRET' not in json.dumps(caught.value.receipt)


def test_controller_capture_failure_still_writes_fixed_receipt(tmp_path, monkeypatch):
    appdata = tmp_path / 'appdata'
    appdata.mkdir()
    monkeypatch.setattr(diagnostic, 'os', SimpleNamespace(name='nt', getpid=os.getpid,
        environ={'APPDATA': str(appdata), 'GITHUB_ACTIONS': 'true', 'RUNNER_OS': 'Windows', 'GITHUB_RUN_ATTEMPT': '1'}))
    monkeypatch.setattr(psutil, 'process_iter', lambda *_, **__: [])
    monkeypatch.setattr(diagnostic.cloud_dev, 'check_source', lambda **_: None)
    def fail():
        raise PermissionError(5, 'SECRET', '/SECRET')
    monkeypatch.setattr(diagnostic, 'python_ownership', fail)
    monkeypatch.setattr(diagnostic, 'verify_public_provenance', lambda *_, **__: pytest.fail('Unreached provenance'))
    context = {'freeze': {'source': {'commit': '1' * 40, 'tree': '2' * 40}}, 'freeze_sha256': 'a' * 64, 'files': {}}
    root = tmp_path / 'controller-failure'
    result = diagnostic.execute(context, str(root), diagnostic.CONFIRM)
    assert result['failure']['step'] == 'probe_controller_identity'
    assert result['failure']['infrastructure_code'] == 'controller.identity'
    assert result['failure']['exception_kind'] == 'PermissionError'
    assert result['failure']['os_error'] == 5
    assert not result['packaged_code_executed'] and not result['profile_accessed']
    assert 'SECRET' not in (root / 'evidence/receipt.json').read_text()
    assert json.loads((root / 'evidence/receipt.json').read_text()) == result

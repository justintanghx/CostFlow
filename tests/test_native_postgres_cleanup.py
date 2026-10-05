"""Actual cleanup CLI failures retain strict evidence without running PostgreSQL."""

import errno
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci_postgres_partition import stage_report

HELPER = Path(__file__).resolve().parents[1] / '.github/diagnostics/native-postgres-cleanup.py'


@pytest.mark.parametrize('state', ['occupied', 'pid_present', 'stop_failed', 'closed'])
def test_real_cli_preserves_positive_and_negative_cleanup(tmp_path, state):
    pid = tmp_path / 'postmaster.pid'
    report = tmp_path / 'cleanup.json'
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        listener.listen(1)
        if state != 'occupied':
            listener.close()
        if state == 'pid_present':
            pid.write_text('owned PID-presence contract\n')
        stop_code = 7 if state == 'stop_failed' else 0
        command = [sys.executable, '-B', str(HELPER), '--pid-file', str(pid), '--port', str(port),
                   '--stop-exit-code', str(stop_code), '--stop-attempted', 'true', '--output', str(report)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=20)
        record = json.loads(report.read_bytes())
        assert json.loads(result.stdout) == record
        assert record['pg_ctl_exit_code'] == stop_code and record['pg_ctl_stop_attempted'] is True
        assert (result.returncode == 0) is (state == 'closed')
        assert record['complete'] is (state == 'closed')
        if state == 'pid_present':
            assert record['owned_pid_file_absent'] is False and record['probe'] is None
        else:
            assert record['owned_pid_file_absent'] is True
            assert record['probe']['connect_ex_return'] == (0 if state == 'occupied' else errno.ECONNREFUSED)
            assert record['probe']['timeout_seconds'] == 10.0
        # A second invocation may not replace either passing or failed evidence.
        original = report.read_bytes()
        repeated = subprocess.run(command, capture_output=True, text=True, timeout=10)
        assert repeated.returncode != 0 and report.read_bytes() == original


def test_source_readback_failure_persists_socket_observation(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('cleanup_contract', HELPER)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    report = tmp_path / 'failed-binding.json'
    monkeypatch.setattr(sys, 'argv', [str(HELPER), '--pid-file', str(tmp_path/'postmaster.pid'), '--port', str(port),
                                    '--stop-exit-code', '0', '--stop-attempted', 'true', '--output', str(report)])
    def failed_git(*args, **kwargs):
        raise subprocess.TimeoutExpired('git', 3)
    monkeypatch.setattr(helper.subprocess, 'check_output', failed_git)
    assert helper.main() == 1
    record = json.loads(report.read_bytes())
    assert record['complete'] is False and record['source_binding_error'] == 'source_readback_unverified'
    assert record['probe']['connect_ex_return'] == errno.ECONNREFUSED and record['probe']['positive_refusal'] is True


def test_windows_report_retains_failed_cleanup_bytes(tmp_path):
    raw = b'{"schema":"costflow.native_postgres_cleanup.v1","complete":false,"pg_ctl_exit_code":7}\n'
    source = tmp_path / 'costflow-ci-postgres-cleanup.json'
    source.write_bytes(raw)
    staged = tmp_path / 'staged'
    result = stage_report('windows', tmp_path, staged)
    assert result['files'] == 1 and (staged/source.name).read_bytes() == raw
    assert json.loads((staged/source.name).read_bytes())['complete'] is False


@pytest.mark.parametrize('workflow,step,data_name', [
    ('ci.yml', 'Stop task PostgreSQL', 'costflow-ci-postgres'),
    ('native-minimum-diagnostic.yml', 'Shared bounded stop and positive PID and port readback', 'costflow-native-cleanup-postgres'),
])
@pytest.mark.parametrize('owned,pid_present,expected_calls', [(False, True, 0), (True, True, 1), (True, False, 0)])
def test_actual_stop_control_flow_preserves_unowned_paths(tmp_path, workflow, step, data_name, owned, pid_present, expected_calls):
    """Execute each real PowerShell caller with only its external commands injected."""
    pwsh = os.environ.get('COSTFLOW_TEST_PWSH') or shutil.which('pwsh')
    assert pwsh, 'PowerShell required for the retained Windows cleanup contract'
    lines = (HELPER.parents[1]/'workflows'/workflow).read_text().splitlines()
    start = lines.index('      - name: '+step)
    end = next((i for i in range(start+1, len(lines)) if lines[i].startswith('      - ')), len(lines))
    run = next(i for i in range(start, end) if lines[i] == '        run: |')
    body = '\n'.join(line[10:] for line in lines[run+1:end] if line.strip())
    assert body.count('& "$env:PGBIN/pg_ctl.exe"') == 1
    body = body.replace('& "$env:PGBIN/pg_ctl.exe"', 'Invoke-ContractPgCtl')
    script = ('$calls=@(); $probeArgs=@(); '
              'function Invoke-ContractPgCtl { $script:calls += ,@($args); $global:LASTEXITCODE=7 }; '
              'function python { $script:probeArgs=@($args); $global:LASTEXITCODE=0 };\n'+body+
              '\n@{calls=@($calls); probe_args=@($probeArgs)} | ConvertTo-Json -Depth 5 -Compress')
    data = tmp_path/data_name
    data.mkdir()
    if pid_present:
        (data/'postmaster.pid').write_text('pre-existing contract PID\n')
    env = dict(os.environ, RUNNER_TEMP=str(tmp_path), PGBIN=str(tmp_path/'bin'),
               GITHUB_WORKSPACE=str(tmp_path/'checkout'), CF_OWNED_PG_DATA='true' if owned else '')
    result = subprocess.run([pwsh, '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script],
                            env=env, capture_output=True, text=True, timeout=15, check=True)
    record = json.loads(result.stdout)
    assert len(record['calls']) == expected_calls
    args = record['probe_args']
    assert args[args.index('--stop-attempted')+1] == ('true' if expected_calls else 'false')
    assert int(args[args.index('--stop-exit-code')+1]) == (7 if expected_calls else 0)
    if expected_calls:
        assert record['calls'][0][-3:] == ['-t', 30, 'stop']
    if pid_present:
        assert (data/'postmaster.pid').read_text() == 'pre-existing contract PID\n'

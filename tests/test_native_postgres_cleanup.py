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


@pytest.mark.parametrize('state,expected_exit,expected_codes', [
    ('initdb_failed', 7, {'initdb': 7, 'pg_ctl_start': None, 'psql_version': None}),
    ('start_failed', 11, {'initdb': 0, 'pg_ctl_start': 11, 'psql_version': None}),
    ('psql_failed', 13, {'initdb': 0, 'pg_ctl_start': 0, 'psql_version': 13}),
    ('success', 0, {'initdb': 0, 'pg_ctl_start': 0, 'psql_version': 0}),
    ('acl_read_denied', 0, {'initdb': 0, 'pg_ctl_start': 0, 'psql_version': 0}),
    ('initdb_failed_write_denied', 7, {'initdb': None, 'pg_ctl_start': None, 'psql_version': None}),
    ('start_failed_write_denied', 11, {'initdb': 0, 'pg_ctl_start': None, 'psql_version': None}),
    ('success_write_denied', 1, {'initdb': None, 'pg_ctl_start': None, 'psql_version': None}),
])
def test_actual_start_caller_retains_process_codes_and_readonly_acl_observations(tmp_path, state, expected_exit, expected_codes):
    """Run real PowerShell flow; PG, ACL and final server probe are explicit models."""
    pwsh = os.environ.get('COSTFLOW_TEST_PWSH') or shutil.which('pwsh')
    assert pwsh, 'PowerShell required for the retained Windows startup contract'
    lines = (HELPER.parents[1]/'workflows/native-minimum-diagnostic.yml').read_text().splitlines()
    start = lines.index('      - name: Start only new owned native PostgreSQL 17.11')
    end = next(i for i in range(start+1, len(lines)) if lines[i].startswith('      - '))
    run = lines.index('        run: |', start, end)
    body = '\n'.join(line[10:] for line in lines[run+1:end] if line.strip())
    # The preceding Python preflight is injected; all PowerShell after it is real.
    body = body[body.index("$pgTask = Join-Path"):]
    for command, replacement in (('initdb', 'Invoke-ContractInitdb'), ('pg_ctl', 'Invoke-ContractPgCtl'), ('psql', 'Invoke-ContractPsql')):
        body = body.replace('& "$env:PGBIN/'+command+'.exe"', replacement)
    report_root = tmp_path/'costflow-native-refusal-check'
    report_root.mkdir(mode=0o700)
    (tmp_path/'costflow-native-minimum').mkdir()
    report = report_root/'postgres-start.json'
    record = {'schema': 'costflow.native_postgres_start.v1', 'postgres_started': False,
              'process_exit_codes': dict.fromkeys(expected_codes), 'acl_causality_proven': False,
              'restricted_token_effective_access_observed': False}
    report.write_text(json.dumps(record))
    binary = tmp_path/'bin'
    binary.mkdir()
    (binary/'initdb.exe').write_text('synthetic existence fixture; never executed')
    output = tmp_path/'github-output'
    output.write_text('')
    trace = tmp_path/'native-command-trace'
    trace.write_text('')
    if state in {'initdb_failed_write_denied', 'success_write_denied'}:
        report.chmod(0o400)  # Only this test-owned literal report.
    prologue = r'''
    $ErrorActionPreference='Stop'
    function Invoke-ContractInitdb {
      Add-Content -LiteralPath $env:CF_START_CONTRACT_TRACE -Value 'initdb' -Encoding utf8
      if ($env:CF_START_CONTRACT_STATE -like 'initdb_failed*') { $global:LASTEXITCODE=7; return }
      [void][IO.Directory]::CreateDirectory((Join-Path $env:RUNNER_TEMP 'costflow-native-cleanup-postgres'))
      $global:LASTEXITCODE=0
    }
    function Invoke-ContractPgCtl {
      Add-Content -LiteralPath $env:CF_START_CONTRACT_TRACE -Value 'pg_ctl' -Encoding utf8
      $global:LASTEXITCODE=0
      if ($env:CF_START_CONTRACT_STATE -like 'start_failed*') { $global:LASTEXITCODE=11 }
      if ($env:CF_START_CONTRACT_STATE -eq 'start_failed_write_denied') {
        [IO.File]::SetAttributes((Join-Path $env:RUNNER_TEMP 'costflow-native-refusal-check/postgres-start.json'), [IO.FileAttributes]::ReadOnly)
      }
    }
    function Invoke-ContractPsql { Add-Content -LiteralPath $env:CF_START_CONTRACT_TRACE -Value 'psql' -Encoding utf8; $global:LASTEXITCODE=0; if ($env:CF_START_CONTRACT_STATE -eq 'psql_failed') { $global:LASTEXITCODE=13 }; '170011' }
    function Get-Acl {
      if ($env:CF_START_CONTRACT_STATE -eq 'acl_read_denied') { throw [ComponentModel.Win32Exception]::new(5) }
      $model=[pscustomobject]@{Sddl='O:S-1-5-21-1-2-3-4D:P(A;OICI;FA;;;OW)';AreAccessRulesProtected=$true}
      $model | Add-Member -MemberType ScriptMethod -Name GetOwner -Value { param($type) [pscustomobject]@{Value='S-1-5-21-1-2-3-4'} }
      return $model
    }
    function python { $global:LASTEXITCODE=0 } # No final real server probe/qualification.
    '''
    env = dict(os.environ, RUNNER_TEMP=str(tmp_path), PGBIN=str(binary), GITHUB_OUTPUT=str(output),
               CF_START_CONTRACT_STATE=state, CF_START_CONTRACT_TRACE=str(trace))
    result = subprocess.run([pwsh, '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', prologue+body],
                            env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == expected_exit, result.stderr
    expected_calls = ['initdb'] if state.startswith('initdb_failed') or state == 'success_write_denied' else (
        ['initdb', 'pg_ctl'] if state.startswith('start_failed') else ['initdb', 'pg_ctl', 'psql'])
    assert trace.read_text().splitlines() == expected_calls
    saved = json.loads(report.read_bytes())
    assert saved['process_exit_codes'] == expected_codes
    assert saved['postgres_started'] is False and saved['acl_causality_proven'] is False
    assert saved['restricted_token_effective_access_observed'] is False
    assert not (tmp_path/'costflow-native-minimum/postgres.log').exists()
    assert ('owned_pg_data=true' in output.read_text()) is (not state.startswith('initdb_failed'))
    assert report.stat().st_size <= 16384
    if state.endswith('write_denied'):
        actual_code = 11 if state.startswith('start_failed') else 7 if state.startswith('initdb_failed') else 0
        assert 'native_exit_code='+str(actual_code) in result.stdout
        report.chmod(0o600)  # Restore only this test-owned literal report.
    if state in {'initdb_failed_write_denied', 'success_write_denied'}:
        assert saved == record
        return
    assert saved['log_file_existed_before_pg_ctl'] is False
    rows = {row['role']: row for row in saved['directory_acl_observations']}
    assert set(rows) == {'runner_temp', 'log_directory', 'private_report_directory', 'data_directory'}
    if state == 'acl_read_denied':
        assert all(row['status'] == 'unavailable' and row['native_error_code'] == 5 for row in rows.values())
    else:
        assert rows['log_directory']['owner_sid'] == 'S-1-5-21-1-2-3-4'
        assert rows['log_directory']['status'] == 'observed' and rows['log_directory']['sddl'].startswith('O:')

"""Real PowerShell semantics with synthetic PATH apps; no Actions or finance."""
import base64
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def steps():
    raw = (ROOT / 'scripts/qa/shipping-observation/signing-shipping-dispatch-only.yml').read_bytes()
    return yaml.load(raw, Loader=yaml.BaseLoader)['jobs']['observed_unqualified']['steps']


@pytest.fixture
def powershell(tmp_path):
    executable = os.environ.get('COSTFLOW_TEST_PWSH') or shutil.which('pwsh')
    if not executable:
        pytest.skip('Real PowerShell required; no shell emulation')

    def run(code, env=None):
        path = tmp_path / 'step.ps1'
        path.write_text(code, encoding='utf-8')
        runtime_env = dict(os.environ,
                           XDG_CACHE_HOME=str(tmp_path / 'pwsh-cache'),
                           XDG_CONFIG_HOME=str(tmp_path / 'pwsh-config'),
                           XDG_DATA_HOME=str(tmp_path / 'pwsh-data'))
        runtime_env.update(env or {})
        return subprocess.run([executable, '-NoLogo', '-NoProfile', '-File', str(path)],
                              env=runtime_env, cwd=tmp_path, capture_output=True, text=True, timeout=20)

    return run


def path_apps(tmp_path, order):
    if os.name != 'posix':
        pytest.skip('Synthetic Application fixture uses POSIX executables; Windows qualification is separate')
    cache = tmp_path / 'hostedtoolcache'
    folders = {'approved': cache / 'Python/3.13.7/x64',
               'second': cache / 'Python/3.11.9/x64',
               'alias': tmp_path / 'Microsoft/WindowsApps',
               'nested-alias': cache / 'Python/Microsoft/WindowsApps',
               'other': tmp_path / 'unapproved-python'}
    markers = {}
    for name in order:
        directory = folders[name]
        directory.mkdir(parents=True, exist_ok=True)
        marker = tmp_path / (name + '-called')
        markers[name] = marker
        executable = directory / 'python'
        executable.write_text('#!/bin/sh\n' +
                              'printf called > ' + shlex.quote(str(marker)) + '\n' +
                              'exec ' + shlex.quote(sys.executable) + ' "$@"\n', encoding='utf-8')
        executable.chmod(0o755)
    return {'PATH': os.pathsep.join(str(folders[name]) for name in order),
            'RUNNER_TOOL_CACHE': str(cache), 'GITHUB_ENV': str(tmp_path / 'github-env'),
            'GITHUB_OUTPUT': str(tmp_path / 'github-output')}, markers


def runtime_probe(code):
    # Execute the real template selector/call/catch, replacing only the finance engine
    # with a harmless Python marker. This never creates an actual admission.
    probe = base64.b64encode(b'import json,sys; print(json.dumps({"runtime_probe":True,"version":list(sys.version_info[:3])}))').decode()
    return re.sub(r"FromBase64String\('[A-Za-z0-9+/=]+'\)",
                  "FromBase64String('" + probe + "')", code, count=1)


def test_old_multiple_application_source_fails_before_python(powershell, tmp_path):
    env, markers = path_apps(tmp_path, ['approved', 'alias'])
    result = powershell("""$ErrorActionPreference = 'Stop'
$runtime = Get-Command python -CommandType Application -ErrorAction Stop
$failure = $null
try { & $runtime.Source -c "print('unexpected-python-start')" } catch { $failure = $_.FullyQualifiedErrorId }
[ordered]@{ candidates=@($runtime).Count; failure=$failure } | ConvertTo-Json -Compress
""", env)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {'candidates': 2, 'failure': 'CommandNotFoundException'}
    assert not any(path.exists() for path in markers.values())


@pytest.mark.parametrize('order', [['approved', 'alias'], ['alias', 'approved'],
                                  ['second', 'approved', 'alias'], ['nested-alias', 'approved']])
def test_admission_selects_one_approved_scalar_and_never_alias(steps, powershell, tmp_path, order):
    env, markers = path_apps(tmp_path, order)
    result = powershell(runtime_probe(steps[0]['run']) +
                        '\n"scalar=$($runtime -is [string])"\n', env)
    assert result.returncode == 0, result.stderr
    output = result.stdout.splitlines()
    assert json.loads(output[0])['runtime_probe'] is True and output[1] == 'scalar=True'
    selected = next(name for name in order if name in {'approved', 'second'})
    assert {name for name, path in markers.items() if path.exists()} == {selected}
    assert 'BATCH_STARTED_UTC=' in (tmp_path / 'github-env').read_text()
    assert not (tmp_path / 'github-output').exists()


@pytest.mark.parametrize('candidate', ['alias', 'nested-alias', 'other'])
def test_admission_refuses_unapproved_apps_without_invocation(steps, powershell, tmp_path, candidate):
    env, markers = path_apps(tmp_path, [candidate])
    result = powershell(runtime_probe(steps[0]['run']), env)
    assert result.returncode != 0
    assert not any(path.exists() for path in markers.values())
    assert (tmp_path / 'github-output').read_text().strip() == 'failure=resource-admission-python-selection-failed'
    assert 'runtime_probe' not in result.stdout


@pytest.mark.parametrize(('outcome', 'failure', 'stage', 'expected'), [
    ('failure', 'resource-admission-python-selection-failed', 'resource-admission', 'resource-admission-python-selection-failed'),
    ('failure', 'resource-admission-failed', 'resource-admission', 'resource-admission-failed'),
    ('failure', 'unsafe-private-error', 'resource-admission', 'resource-admission-not-completed'),
    ('success', '', 'checkout', 'source-checkout-not-completed')])
def test_missing_source_records_first_failure_without_product_or_upload(steps, powershell, tmp_path,
                                                                        outcome, failure, stage, expected):
    step = next(value for value in steps if value.get('id') == 'safe_report')
    assert 'working-directory' not in step and step['if'] == 'always()'
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    summary = tmp_path / 'job-summary'
    result = powershell(step['run'], {'GITHUB_WORKSPACE': str(workspace), 'RUNNER_TEMP': str(tmp_path),
                        'GITHUB_STEP_SUMMARY': str(summary), 'GITHUB_OUTPUT': str(tmp_path / 'github-output'),
                        'ADMISSION_OUTCOME': outcome, 'ADMISSION_FAILURE': failure, 'QA_PYTHON': 'must-not-run'})
    assert result.returncode == 0, result.stderr
    raw = summary.read_bytes()
    value = json.loads(raw.decode().splitlines()[1])
    assert value['first_failure_stage'] == stage and value['failure'] == expected
    assert all(value[key] is False for key in ['functional_passed', 'formal_trust_acceptance_qualified', 'release_qualified'])
    assert len(raw) < 65536 and 'unsafe-private-error' not in raw.decode()
    assert not (tmp_path / 'github-output').exists() and not (workspace / 'source').exists()


@pytest.mark.parametrize('validator_exit', [0, 1])
def test_existing_source_keeps_projection_check_and_failure_blocks_upload(steps, powershell, tmp_path, validator_exit):
    step = next(value for value in steps if value.get('id') == 'safe_report')
    workspace = tmp_path / 'workspace with space'
    source = workspace / 'source'
    scripts = source / 'scripts'
    scripts.mkdir(parents=True)
    called = tmp_path / 'validator-called.json'
    validator = scripts / 'cloud_windows_acceptance.py'
    validator.write_text('import json,sys\nfrom pathlib import Path\n' +
                         'Path(' + repr(str(called)) + ').write_text(json.dumps({"cwd":str(Path.cwd()),"args":sys.argv[1:]}))\n' +
                         'raise SystemExit(' + str(validator_exit) + ')\n', encoding='utf-8')
    summary = tmp_path / 'costflow-shipping-observation/reports/summary.json'
    summary.parent.mkdir(parents=True)
    summary.write_text('{}', encoding='utf-8')
    output = tmp_path / 'github-output'
    result = powershell(step['run'], {'GITHUB_WORKSPACE': str(workspace), 'RUNNER_TEMP': str(tmp_path),
                        'GITHUB_STEP_SUMMARY': str(tmp_path / 'job-summary'), 'GITHUB_OUTPUT': str(output),
                        'QA_PYTHON': sys.executable, 'FROZEN_SOURCE_SHA': 'a' * 40,
                        'FROZEN_SOURCE_TREE': 'b' * 40, 'OWNER_BINDING_SHA256': 'c' * 64})
    invocation = json.loads(called.read_text())
    assert invocation['cwd'] == str(source)
    assert '--check-safe-summary' in invocation['args'] and '--summary-sha256' in invocation['args']
    assert (result.returncode == 0) is (validator_exit == 0)
    assert output.exists() is (validator_exit == 0)
    if validator_exit == 0:
        assert 'upload=true' in output.read_text()

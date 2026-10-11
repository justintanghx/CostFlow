"""Exact acb workflow integration; public-byte preparation only."""
from __future__ import annotations

import ast
import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
OLD_RAW = (HERE / 'qa-workflow-source-acb.yml').read_bytes()
OLD = yaml.load(OLD_RAW, Loader=yaml.BaseLoader)
NEW = yaml.load((HERE / 'qa-workflow.disabled.yml').read_bytes(), Loader=yaml.BaseLoader)
JOB = NEW['jobs']['completed_package_qa']
STEPS = JOB['steps']
HELPER = (HERE / 'stage_derived_owner_inputs.py').read_bytes()


def step(name):
    return next(s for s in STEPS if s.get('id') == name)


def decoded_assignment(code, name):
    node = next(n for n in ast.parse(code).body if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == name for t in n.targets))
    assert isinstance(node.value, ast.Call) and node.value.func.attr == 'b64decode'
    return base64.b64decode(ast.literal_eval(node.value.args[0]), validate=True)


def test_exact_baselines_and_original_bridge_input_bytes():
    assert len(OLD_RAW) == 83090
    assert hashlib.sha256(OLD_RAW).hexdigest() == '9d0d29b8edc69a79093c9dd8fb6d5f2dd979371d3f39d31a17d8066ad004924a'
    bridge_step = step('bridge_prepare')
    original = next(s for s in OLD['jobs']['completed_package_qa']['steps'] if s.get('id') == 'bridge_prepare')
    assert bridge_step == original
    assert decoded_assignment(bridge_step['run'], 'raw_input') == (HERE / 'qa-input-source.py').read_bytes()
    assert hashlib.sha256(decoded_assignment(bridge_step['run'], 'raw')).hexdigest() == 'df9b790588ea32c33bf2695471e143d1cbc3a7143ff1df0618eb43f4068c6c8a'


def test_preserved_job_permissions_source_clocks_and_original_steps():
    old_job = OLD['jobs']['completed_package_qa']
    assert NEW['permissions'] == OLD['permissions'] == {}
    assert JOB['permissions'] == old_job['permissions'] == {'actions': 'read'}
    assert JOB['if'] == old_job['if'] == 'false'
    assert JOB['timeout-minutes'] == old_job['timeout-minutes'] == '20'
    assert JOB['env'] == {**old_job['env'], **{name: '' for name in (
        'FROZEN_PUBLIC_TOOL_RUN_ID', 'FROZEN_PUBLIC_TOOL_ARTIFACT_NAME', 'FROZEN_PUBLIC_TOOL_BUNDLE_SHA256',
        'FROZEN_PUBLIC_TOOL_BUNDLE_BYTES', 'FROZEN_PUBLIC_TOOL_ROOT')}}
    retained = [s for s in STEPS if s.get('id') not in ('public_prepare', 'public_materialize', 'public_cleanup')
        and s.get('name') != 'Frozen public compiler and extractor distributions']
    assert len(retained) == len(old_job['steps']) == 16
    for new, old in zip(retained, old_job['steps'], strict=True):
        if old.get('id') == 'safe_report' or old is old_job['steps'][-1]:
            assert new['if'] == old['if'] + " && steps.public_cleanup.outcome == 'success'"
            new = {**new, 'if': old['if']}
        assert new == old


def test_public_materialization_precedes_exact_input_and_original_challenge():
    ids = [s.get('id') for s in STEPS]
    assert ids.index('public_prepare') < ids.index('public_materialize') < ids.index('bridge_prepare') < ids.index('qa_input_delivery')
    clock = next(i for i, s in enumerate(STEPS) if s.get('name', '').startswith('Retain original challenge clock'))
    assert ids.index('qa_input_delivery') < clock < ids.index('exact_run_delivery')
    assert ids.index('completed_qa') < ids.index('public_cleanup') < ids.index('safe_report')
    assert decoded_assignment(step('public_prepare')['run'], 'raw') == HELPER
    for name in ('public_materialize', 'public_cleanup'):
        s = step(name)
        assert s['env'] == {'OWNER_PROFILE_B64': '${{ inputs.derived_profile_base64 }}',
            'PROFILE_SHA256': '${{ env.DERIVED_PROFILE_SHA256 }}'}
        assert '--owner-root $source' in s['run'] and 'costflow-public-tool-delivery.py' in s['run']
        assert hashlib.sha256(HELPER).hexdigest() in s['run']
        assert 'ReparsePoint' in s['run'] and f'$item.Length -ne {len(HELPER)}' in s['run']
        assert s['run'].index('Get-FileHash') < s['run'].index('& $env:QA_PYTHON')
    assert '--signing-root $source' in step('public_materialize')['run']


def test_cancelled_partial_supply_still_cleans_and_failure_withholds_final_report():
    cleanup = step('public_cleanup')
    assert cleanup['if'] == "always() && (steps.public_materialize.outcome == 'success' || steps.public_materialize.outcome == 'failure' || steps.public_materialize.outcome == 'cancelled')"
    assert "steps.public_cleanup.outcome == 'success'" in step('safe_report')['if']
    assert "steps.public_cleanup.outcome == 'success'" in STEPS[-1]['if']
    assert STEPS[-1]['with'] == OLD['jobs']['completed_package_qa']['steps'][-1]['with']


def test_only_existing_read_token_at_download_action_no_private_public_step_env():
    owner = yaml.load((HERE / 'derived-workflow.disabled.yml').read_bytes(), Loader=yaml.BaseLoader)
    original_download = next(s for s in owner['jobs']['derived_package']['steps']
        if s.get('name') == 'Frozen public compiler and extractor distributions')
    download = next(s for s in STEPS if s.get('name') == original_download['name'])
    assert download == original_download
    old_checkout = next(s for s in OLD['jobs']['completed_package_qa']['steps'] if s.get('uses', '').startswith('actions/checkout@'))
    assert download['with']['github-token'] == old_checkout['with']['token']
    for name in ('public_prepare', 'public_materialize', 'public_cleanup'):
        s = step(name)
        assert not set(s.get('env', {})) & {'GITHUB_TOKEN', 'COSTFLOW_SOURCE_READ_TOKEN',
            'COSTFLOW_SIGNING_LEAF_PFX_B64', 'COSTFLOW_SIGNING_LEAF_PFX_PASSWORD'}
        assert 'secrets.' not in s['run']


def test_real_public_helper_preparation_preserves_exact_code_and_refuses_replay(tmp_path):
    runner, workspace = tmp_path / 'runner', tmp_path / 'workspace'
    runner.mkdir()
    (workspace / 'source').mkdir(parents=True)
    env = {'PATH': os.environ['PATH'], 'RUNNER_TEMP': str(runner), 'GITHUB_WORKSPACE': str(workspace),
        'PYTHONDONTWRITEBYTECODE': '1'}
    command = [sys.executable, '-I', '-B', '-c', step('public_prepare')['run']]
    first = subprocess.run(command, env=env, capture_output=True, timeout=10)
    assert first.returncode == 0 and first.stdout == b''
    path = runner / 'costflow-public-tool-delivery.py'
    assert path.read_bytes() == HELPER
    second = subprocess.run(command, env=env, capture_output=True, timeout=10)
    assert second.returncode != 0 and path.read_bytes() == HELPER


@pytest.mark.parametrize('kind', ['link', 'source'])
def test_real_public_preparation_refuses_unsafe_location_without_writes(tmp_path, kind):
    workspace, runner = tmp_path / 'workspace', tmp_path / 'runner'
    source = workspace / 'source'
    source.mkdir(parents=True)
    if kind == 'link':
        real = tmp_path / 'real'
        real.mkdir()
        runner.symlink_to(real, target_is_directory=True)
    else:
        runner = source
    env = {'PATH': os.environ['PATH'], 'RUNNER_TEMP': str(runner), 'GITHUB_WORKSPACE': str(workspace),
        'PYTHONDONTWRITEBYTECODE': '1'}
    result = subprocess.run([sys.executable, '-I', '-B', '-c', step('public_prepare')['run']],
        env=env, capture_output=True, timeout=10)
    assert result.returncode != 0 and not (runner / 'costflow-public-tool-delivery.py').exists()


def test_frozen_costflow_public_ca_is_identical_to_signing_reference():
    repo = HERE.parents[2]
    raw = subprocess.check_output(['git', '-C', str(repo), 'show',
        '71a3d52c83fd0a7b42e6476c72949b80859b972e:scripts/public/costflow_ca.cer'], timeout=10)
    assert len(raw) == 1382 and hashlib.sha256(raw).hexdigest() == '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9'
    assert raw == Path('/workspace/costflow-signing-v8-input/signing-v7-official-20261010/verified-source/scripts/public/costflow_ca.cer').read_bytes()
    profile = json.loads((HERE.parent / 'exact-disabled-install-20261010/owner-source-71a3d52c/profile.disabled.json').read_bytes())
    assert profile['signer']['root_sha256'] == hashlib.sha256(raw).hexdigest()

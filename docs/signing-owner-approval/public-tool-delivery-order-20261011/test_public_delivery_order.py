"""Focused delivery ordering and exact cleanup; inert files, no native execution."""
from __future__ import annotations

import base64
import importlib.util
import json
import zipfile
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
PROFILE = HERE.parent / 'exact-disabled-install-20261010/owner-source-71a3d52c/profile.disabled.json'
spec = importlib.util.spec_from_file_location('repaired_public_delivery', HERE / 'stage_derived_owner_inputs.py')
wiring = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wiring)


def encoded(value):
    raw = json.dumps(value, indent=2).encode() + b'\n'
    return raw, base64.b64encode(raw).decode(), wiring.sha(raw)


def write_zip(path, members, link=False):
    with zipfile.ZipFile(path, 'w') as output:
        for name, raw in members.items():
            row = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            row.external_attr = (0o120777 if link and name == 'compiler/ISCC.exe' else 0o100644) << 16
            output.writestr(row, raw)


@pytest.fixture
def sample(tmp_path, monkeypatch):
    owner, signing, runner, delivery = [tmp_path / name for name in ('owner', 'signing', 'runner', 'delivery')]
    (owner / 'scripts').mkdir(parents=True)
    (signing / 'scripts/public').mkdir(parents=True)
    runner.mkdir()
    delivery.mkdir()
    root = tmp_path / 'CostFlowPublicTools/inno-6.4.0-666bbba8'
    monkeypatch.setattr(wiring, 'PUBLIC_TOOL_ROOT', str(root))  # Inert Linux path fixture only.
    p = json.loads(PROFILE.read_bytes())
    members = {'compiler/ISCC.exe': b'inert compiler', 'compiler/sub/data.txt': b'inert data',
        'extractor/innoextract.exe': b'inert extractor'}
    for role, name in [('compiler', 'cloud_inno_compiler_lock.json'), ('extractor', 'cloud_inno_extract_windows_lock.json')]:
        lock = {'ready': False, 'enabled': False, 'windows_qualified': False, 'members': [
            {'path': path.split('/', 1)[1], 'bytes': len(raw), 'sha256': wiring.sha(raw)}
            for path, raw in members.items() if path.startswith(role + '/')]}
        path = owner / 'scripts' / name
        path.write_text(json.dumps(lock))
        p['implementation']['code']['scripts/' + name] = wiring.sha(path.read_bytes())
    ca = b'inert public CA'
    (signing / 'scripts/public/costflow_ca.cer').write_bytes(ca)
    p['signer']['root_sha256'] = wiring.sha(ca)
    p['assembly'] = {'compiler_root': str(root / 'compiler'),
        'extractor': {'path': str(root / 'extractor/innoextract.exe'),
            'bytes': len(members['extractor/innoextract.exe']), 'sha256': wiring.sha(members['extractor/innoextract.exe'])},
        'ca': {'path': str(root / 'ca/costflow_ca.cer'), 'bytes': len(ca), 'sha256': wiring.sha(ca)}}
    bundle = delivery / 'public-tools.zip'
    write_zip(bundle, members)
    env = {'FROZEN_PUBLIC_TOOL_ROOT': str(root), 'PUBLIC_TOOL_BUNDLE_PATH': str(bundle),
        'FROZEN_PUBLIC_TOOL_BUNDLE_SHA256': wiring.sha(bundle.read_bytes()),
        'FROZEN_PUBLIC_TOOL_BUNDLE_BYTES': str(bundle.stat().st_size)}
    return p, owner, signing, runner, root, bundle, env, members


def stage(sample):
    p, owner, signing, runner, _, _, env, _ = sample
    raw, b64, digest = encoded(p)
    wiring.public_inputs(b64, digest, str(runner), owner, signing, env)
    return raw, b64, digest


def cleanup(sample, b64, digest):
    _, owner, _, runner, root, _, _, _ = sample
    wiring.cleanup_inputs(b64, digest, str(runner), owner, str(root))


def test_public_files_precede_profile_delivery_and_do_not_grant_qualification(sample):
    p, owner, signing, runner, root, _, _, members = sample
    raw, b64, digest = stage(sample)
    assert root.parent.is_dir() and not (runner / 'costflow-derived-approval').exists()
    assert sorted(str(path.relative_to(root)) for path in root.rglob('*') if path.is_file()) == sorted([
        *members, 'ca/costflow_ca.cer'])
    for name, expected in members.items():
        assert (root / name).read_bytes() == expected
    target = wiring.materialize(b64, digest, str(runner), (owner, signing))
    assert target.read_bytes() == raw
    assert all(json.loads(raw)[key] is False for key in (*wiring.AUTHORITY_FLAGS, 'promotion_allowed'))
    with pytest.raises(wiring.WiringError, match='OPERATIONAL_TOOL_QUALIFICATION_PENDING'):
        wiring.operational_tools(p, owner)
    cleanup(sample, b64, digest)
    assert not root.exists() and root.parent.is_dir()  # Container is never a deletion target.
    assert target.read_bytes() == raw


def test_input_delivery_failure_can_clean_without_profile_output(sample):
    _, _, _, runner, root, _, _, _ = sample
    _, b64, digest = stage(sample)
    assert not (runner / 'costflow-derived-approval/profile.json').exists()
    cleanup(sample, b64, digest)
    assert not root.exists() and not (runner / 'costflow-derived-public-owned.json').exists()


def test_replay_preserves_existing_files_and_ledger(sample):
    _, _, _, runner, root, _, _, _ = sample
    _, b64, digest = stage(sample)
    before = (runner / 'costflow-derived-public-owned.json').read_bytes()
    with pytest.raises(wiring.WiringError, match='TOOL_DESTINATION|TOOL_ALREADY_PRESENT'):
        stage(sample)
    assert (runner / 'costflow-derived-public-owned.json').read_bytes() == before
    assert (root / 'compiler/ISCC.exe').read_bytes() == b'inert compiler'
    cleanup(sample, b64, digest)


@pytest.mark.parametrize('change,reason', [('profile_hash', 'PROFILE_HASH'), ('layout', 'FIXED_TOOL_LAYOUT'),
    ('bundle_hash', 'TOOL_MATERIAL_HASH'), ('lock', 'LOCK_HASH'), ('extractor', 'EXTRACTOR_IDENTITY'),
    ('ca', 'TOOL_HASH'), ('extra', 'MATERIAL_INVENTORY'), ('directory', 'MATERIAL_INVENTORY'),
    ('member', 'MATERIAL_MEMBER_HASH'), ('link', 'MATERIAL_LINK')])
def test_rejection_before_creating_parent_or_files(sample, change, reason):
    p, owner, _, runner, root, bundle, env, members = sample
    if change == 'profile_hash':
        raw, b64, _ = encoded(p)
        with pytest.raises(wiring.WiringError, match=reason):
            wiring.public_inputs(b64, '0' * 64, str(runner), owner, sample[2], env)
    else:
        if change == 'layout':
            p['assembly']['compiler_root'] += '-other'
        elif change == 'bundle_hash':
            env['FROZEN_PUBLIC_TOOL_BUNDLE_SHA256'] = '0' * 64
        elif change == 'lock':
            (owner / 'scripts/cloud_inno_compiler_lock.json').write_bytes(b'{}')
        elif change == 'extractor':
            p['assembly']['extractor']['sha256'] = '0' * 64
        elif change == 'ca':
            p['assembly']['ca']['sha256'] = '0' * 64
        else:
            changed = dict(members)
            if change == 'extra':
                changed['extra.exe'] = b'extra'
            elif change == 'directory':
                changed['compiler/'] = b''
            elif change == 'member':
                changed['compiler/ISCC.exe'] = b'x' * len(members['compiler/ISCC.exe'])
            write_zip(bundle, changed, link=change == 'link')
            env['FROZEN_PUBLIC_TOOL_BUNDLE_SHA256'] = wiring.sha(bundle.read_bytes())
            env['FROZEN_PUBLIC_TOOL_BUNDLE_BYTES'] = str(bundle.stat().st_size)
        with pytest.raises(wiring.WiringError, match=reason):
            stage(sample)
    assert not root.parent.exists() and not (runner / 'costflow-derived-public-owned.json').exists()


@pytest.mark.parametrize('location', ['parent', 'root', 'ancestor_missing'])
def test_parent_safety_and_single_level_creation(sample, tmp_path, location):
    _, _, _, runner, root, _, _, _ = sample
    if location == 'parent':
        root.parent.symlink_to(tmp_path / 'missing', target_is_directory=True)
    elif location == 'root':
        root.parent.mkdir()
        root.symlink_to(tmp_path / 'missing', target_is_directory=True)
    else:
        p, _, _, _, _, _, env, _ = sample
        new = tmp_path / 'missing/CostFlowPublicTools' / root.name
        wiring.PUBLIC_TOOL_ROOT = str(new)
        env['FROZEN_PUBLIC_TOOL_ROOT'] = str(new)
        p['assembly']['compiler_root'] = str(new / 'compiler')
        p['assembly']['extractor']['path'] = str(new / 'extractor/innoextract.exe')
        p['assembly']['ca']['path'] = str(new / 'ca/costflow_ca.cer')
    with pytest.raises(wiring.WiringError, match='TOOL_ROOT'):
        stage(sample)
    assert not (runner / 'costflow-derived-public-owned.json').exists()


def test_changed_file_withholds_cleanup_and_preserves_all(sample):
    _, _, _, runner, root, _, _, _ = sample
    _, b64, digest = stage(sample)
    target = root / 'extractor/innoextract.exe'
    target.write_bytes(b'x' * target.stat().st_size)
    with pytest.raises(wiring.WiringError, match='TOOL_HASH'):
        cleanup(sample, b64, digest)
    assert (root / 'compiler/ISCC.exe').exists() and (runner / 'costflow-derived-public-owned.json').exists()


def test_partial_write_failure_uses_literal_cleanup(sample, monkeypatch):
    _, _, _, runner, root, _, _, _ = sample
    original = Path.open
    def fail(self, *args, **kwargs):
        if self == root / 'compiler/sub/data.txt' and args and args[0] == 'xb':
            raise OSError('inert write failure')
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', fail)
    with pytest.raises(OSError):
        stage(sample)
    assert (runner / 'costflow-derived-public-owned.json').exists()
    _, b64, digest = encoded(sample[0])
    cleanup(sample, b64, digest)
    assert not root.exists()


def test_workflow_order_failure_cleanup_and_unchanged_private_gates():
    value = yaml.load((HERE / 'derived-workflow.disabled.yml').read_text(), Loader=yaml.BaseLoader)
    job = value['jobs']['derived_package']
    assert job['if'] == '${{ false }}' and job['timeout-minutes'] == '22'
    assert value['permissions'] == {'contents': 'read', 'actions': 'read'}
    assert set(value['on']) == {'workflow_dispatch'}
    order = [step.get('id') for step in job['steps'] if 'id' in step]
    assert order == ['admission', 'python', 'public', 'profile', 'validate', 'time_reserve', 'supervisor', 'public_cleanup']
    cleanup_step = next(s for s in job['steps'] if s.get('id') == 'public_cleanup')
    assert "steps.public.outcome == 'failure'" in cleanup_step['if'] and 'steps.profile' not in cleanup_step['if']
    old = yaml.load((HERE.parent / 'owner-wiring-closed-20261010/derived-workflow.disabled.yml').read_text(), Loader=yaml.BaseLoader)
    old_job = old['jobs']['derived_package']
    assert job['env'] == old_job['env'] and job['env']['OWNER_CUSTODY_WIRING_ENABLED'] == 'false'
    for step_id in ('admission', 'supervisor', 'time_reserve'):
        assert next(s for s in job['steps'] if s.get('id') == step_id) == next(s for s in old_job['steps'] if s.get('id') == step_id)
    assert job['steps'][-1] == old_job['steps'][-1]
    for step in job['steps']:
        if step.get('id') != 'supervisor':
            assert 'secrets.' not in step.get('run', '')
            assert not set(step.get('env', {})) & {'GITHUB_TOKEN', 'COSTFLOW_SOURCE_READ_TOKEN',
                'COSTFLOW_SIGNING_LEAF_PFX_B64', 'COSTFLOW_SIGNING_LEAF_PFX_PASSWORD'}


def test_original_profile_and_actual_controller_stay_disabled():
    raw = PROFILE.read_bytes()
    assert wiring.sha(raw) == '7e142c419e6539b5526dbfb4edcb50dbed26655678e8deac3ec42c1b383c7d23'
    p = json.loads(raw)
    assert all(p[key] is False for key in (*wiring.AUTHORITY_FLAGS, 'promotion_allowed'))
    for name in ('scripts/cloud_derived_package_owner.py', 'scripts/Invoke-DerivedPackageOwner.ps1',
        'scripts/cloud_full_setup.py', 'scripts/cloud_inno_compiler_lock.json', 'scripts/cloud_inno_extract_windows_lock.json'):
        assert wiring.sha((REPO / name).read_bytes()) == p['implementation']['code'][name]
    for name in ('cloud_inno_compiler_lock.json', 'cloud_inno_extract_windows_lock.json'):
        lock = json.loads((REPO / 'scripts' / name).read_bytes())
        assert lock['ready'] is lock['enabled'] is False
    with pytest.raises(wiring.WiringError, match='OPERATIONAL_TOOL_QUALIFICATION_PENDING'):
        wiring.operational_tools(p, REPO)


@pytest.mark.parametrize('env_name', ['GITHUB_TOKEN', 'COSTFLOW_SOURCE_READ_TOKEN', 'COSTFLOW_FIXED_SOURCE_READ_TOKEN',
    'COSTFLOW_SIGNING_LEAF_PFX_B64', 'COSTFLOW_SIGNING_LEAF_PFX_PASSWORD'])
def test_public_environment_drops_each_private_variable(env_name):
    assert env_name not in wiring.public_environment({env_name: 'inert sentinel', 'PATH': 'public path'})

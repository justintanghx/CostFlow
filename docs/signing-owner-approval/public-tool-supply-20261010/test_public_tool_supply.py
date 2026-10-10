"""Focused real ZIP supply boundaries; no native tool execution or network."""
from __future__ import annotations

import copy
import importlib.util
import json
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('public_tool_supplier', HERE / 'build_public_tool_bundle.py')
supply = importlib.util.module_from_spec(spec)
spec.loader.exec_module(supply)


@pytest.fixture
def sample(tmp_path, monkeypatch):
    repo = tmp_path / 'repo'
    (repo / 'scripts').mkdir(parents=True)
    roots = {}
    pins = {}
    for role in ('compiler', 'extractor'):
        roots[role] = tmp_path / role
        roots[role].mkdir()
        raw = (role + ' public fixture').encode()
        (roots[role] / 'tool.exe').write_bytes(raw)
        row = {'path': 'tool.exe', 'bytes': len(raw), 'sha256': supply.digest(raw)}
        value = {'ready': False, 'enabled': False, 'windows_qualified': False,
            'signing_allowed': False, 'installer_execution_allowed': False, 'members': [row],
            'provenance': {'native_tool_diagnostic': {'run_id': 38000991945}}}
        filename = 'scripts/' + role + '.json'
        path = repo / filename
        path.write_text(json.dumps(value))
        pins[role] = (filename, supply.digest(path.read_bytes()))
    monkeypatch.setattr(supply, 'REPO', repo)
    monkeypatch.setattr(supply, 'LOCK_PINS', pins)
    output = tmp_path / 'delivery' / 'public-tools.zip'
    output.parent.mkdir()
    receipt = tmp_path / 'receipt.json'
    return roots, output, receipt


def test_real_zip_is_deterministic_and_keeps_flags_closed(sample, tmp_path):
    roots, output, receipt = sample
    result = supply.build(roots['compiler'], roots['extractor'], output, receipt)
    assert result['executables_run'] is False and result['downloaded'] is False
    assert result['ready'] is result['enabled'] is result['windows_qualified'] is False
    assert result['existing_native_qualification_repeated'] is False
    second = tmp_path / 'second' / 'public-tools.zip'
    second.parent.mkdir()
    other = supply.build(roots['compiler'], roots['extractor'], second, tmp_path / 'second.json')
    assert second.read_bytes() == output.read_bytes() and result['bundle'] == other['bundle']
    with zipfile.ZipFile(output) as archive:
        assert archive.namelist() == ['compiler/tool.exe', 'extractor/tool.exe']
        assert all(row.compress_type == zipfile.ZIP_STORED and row.date_time == (1980, 1, 1, 0, 0, 0)
            and row.external_attr == 0o100644 << 16 for row in archive.infolist())
    assert json.loads(receipt.read_bytes()) == result


@pytest.mark.parametrize('name', ['/absolute', '../escape', 'a/../escape', 'a\\b',
    'C:/drive', 'a//b', 'a.', 'a ', 'CON.txt', 'a\x00b', 'bad?.exe'])
def test_ambiguous_windows_member_paths_rejected(name):
    lock = {'members': [{'path': name, 'bytes': 1, 'sha256': '0' * 64}]}
    with pytest.raises(supply.SupplyError, match='MEMBER_PATH'):
        supply.inventory(lock)


def test_case_collision_rejected():
    row = {'path': 'tool.exe', 'bytes': 1, 'sha256': '0' * 64}
    other = {**row, 'path': 'Tool.exe'}
    with pytest.raises(supply.SupplyError, match='MEMBER_DUPLICATE'):
        supply.inventory({'members': [row, other]})


@pytest.mark.parametrize('change,reason', [('extra', 'INVENTORY'), ('missing', 'INVENTORY'),
    ('size', 'MEMBER_SIZE'), ('bytes', 'MEMBER_HASH'), ('link', 'LINK')])
def test_material_failure_happens_before_output(sample, change, reason):
    roots, output, receipt = sample
    source = roots['compiler'] / 'tool.exe'
    raw = source.read_bytes()
    if change == 'extra':
        (roots['compiler'] / 'extra.exe').write_bytes(b'extra')
    elif change == 'missing':
        source.unlink()
    elif change == 'size':
        source.write_bytes(raw + b'extra')
    elif change == 'bytes':
        source.write_bytes(b'x' * len(raw))
    else:
        outside = roots['compiler'].parent / 'other.exe'
        outside.write_bytes(raw)
        source.unlink()
        source.symlink_to(outside)
    with pytest.raises(supply.SupplyError, match=reason):
        supply.build(roots['compiler'], roots['extractor'], output, receipt)
    assert not output.exists() and not receipt.exists()


def test_lock_drift_and_duplicate_json_refused(sample):
    roots, output, receipt = sample
    path = supply.REPO / supply.LOCK_PINS['compiler'][0]
    original = path.read_bytes()
    path.write_bytes(original + b' ')
    with pytest.raises(supply.SupplyError, match='LOCK_HASH'):
        supply.build(roots['compiler'], roots['extractor'], output, receipt)
    assert not output.exists() and not receipt.exists()
    with pytest.raises(supply.SupplyError, match='LOCK_JSON'):
        supply.decode(b'{"enabled":false,"enabled":true}')


def test_existing_output_is_preserved_and_receipt_not_in_artifact(sample):
    roots, output, receipt = sample
    output.write_bytes(b'preserve existing')
    with pytest.raises(supply.SupplyError, match='OUTPUT_EXISTS'):
        supply.build(roots['compiler'], roots['extractor'], output, receipt)
    assert output.read_bytes() == b'preserve existing'
    output.unlink()
    with pytest.raises(supply.SupplyError, match='DELIVERY_DIRECTORY'):
        supply.build(roots['compiler'], roots['extractor'], output, output.parent / 'receipt.json')
    assert not output.exists()


def test_closed_lock_shape_cannot_be_silently_changed(sample):
    roots, output, receipt = sample
    path = supply.REPO / supply.LOCK_PINS['compiler'][0]
    value = json.loads(path.read_bytes())
    value['enabled'] = True  # Isolated fixture only; does not modify any real lock.
    path.write_text(json.dumps(value))
    supply.LOCK_PINS = copy.deepcopy(supply.LOCK_PINS)
    supply.LOCK_PINS['compiler'] = (supply.LOCK_PINS['compiler'][0], supply.digest(path.read_bytes()))
    with pytest.raises(supply.SupplyError, match='CLOSED_LOCK_SCOPE'):
        supply.build(roots['compiler'], roots['extractor'], output, receipt)
    assert not output.exists() and not receipt.exists()


def test_write_failure_removes_only_own_new_files(sample, monkeypatch):
    roots, output, receipt = sample
    before = (roots['compiler'] / 'tool.exe').read_bytes()
    original = zipfile.ZipFile.writestr
    calls = []
    def fail_second(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise OSError('inert write failure')
        return original(self, *args, **kwargs)
    monkeypatch.setattr(zipfile.ZipFile, 'writestr', fail_second)
    with pytest.raises(OSError):
        supply.build(roots['compiler'], roots['extractor'], output, receipt)
    assert not output.exists() and not receipt.exists()
    assert (roots['compiler'] / 'tool.exe').read_bytes() == before


def test_layout_has_explicit_paths_without_profile_or_authority_rewrite():
    value = json.loads((HERE / 'public-tools.layout.disabled.json').read_bytes())
    assert all(value[key] is False for key in ('enabled', 'ready', 'windows_qualified', 'signing_allowed', 'execution_authorized'))
    assert value['compiler_root'] == value['root'] + '\\compiler'
    assert value['extractor'] == value['root'] + '\\extractor\\innoextract.exe'
    assert value['profile_rewritten'] is False
    assert value['verification_tools']['python']['sha256'] == value['verification_tools']['pwsh']['sha256'] == ''
    assert value['verification_tools']['signtool']['current_host_qualified'] is False


@pytest.mark.parametrize('approved,code', [(False, 'NATIVE_INSPECTION_NOT_APPROVED'), (True, 'NATIVE_HOST')])
def test_native_entry_rejects_on_linux_before_reading_inputs(tmp_path, approved, code):
    pwsh = Path('/workspace/costflow-signing-v8-input/powershell-linux-validation-20261009/runtime/pwsh')
    command = [str(pwsh), '-NoLogo', '-NoProfile', '-NonInteractive', '-File',
        str(HERE / 'Inspect-PublicVerificationTools.ps1'),
        '-OwnerProfilePath', str(tmp_path / 'missing-owner.json'),
        '-QaProfilePath', str(tmp_path / 'missing-qa.json'), '-ProfileSha256', '0' * 64,
        '-PythonPath', str(tmp_path / 'missing.exe'), '-LayoutPath', str(tmp_path / 'missing-layout.json'),
        '-LayoutSha256', '0' * 64, '-OutputPath', str(tmp_path / 'report.json'),
        '-SourceRoots', str(tmp_path / 'source')]
    if approved:
        command.append('-PublicInspectionApproved')
    env = {'PATH': os.environ['PATH'], 'XDG_CACHE_HOME': '/tmp/costflow-derived-ps-cache',
        'XDG_CONFIG_HOME': '/tmp/costflow-derived-ps-config', 'XDG_DATA_HOME': '/tmp/costflow-derived-ps-data'}
    result = subprocess.run(command, env=env, capture_output=True, timeout=10)
    assert result.returncode == 2
    assert json.loads(result.stdout)['reason_code'] == 'PUBLIC_TOOL_' + code
    assert not (tmp_path / 'report.json').exists()


def test_native_child_has_no_credentials_and_observation_is_not_qualification():
    raw = (HERE / 'Inspect-PublicVerificationTools.ps1').read_text()
    assert '$start.Environment.Clear()' in raw
    assert all(name not in raw for name in ('GITHUB_TOKEN', 'COSTFLOW_SOURCE_READ_TOKEN',
        'COSTFLOW_SIGNING_LEAF_PFX_B64', 'COSTFLOW_SIGNING_LEAF_PFX_PASSWORD'))
    assert "'--list-runtimes'" in raw and 'WaitForExit(10000)' in raw and 'Kill($true)' in raw
    assert 'windows_qualified=$false' in raw and 'profile_rewritten=$false' in raw
    assert 'trust_imported=$false' in raw and 'signing_performed=$false' in raw
    assert 'ConvertTo-Json' in raw and 'CreateNew' in raw and 'if ($mismatches.Count -ne 0) { exit 2 }' in raw


def test_prepared_real_bundle_fits_current_owner_inventory_but_authority_stays_closed(tmp_path):
    repo = HERE.parents[2]
    owner_path = HERE.parent / 'owner-wiring-closed-20261010/stage_derived_owner_inputs.py'
    owner_spec = importlib.util.spec_from_file_location('accepted_owner_material_gate', owner_path)
    owner = importlib.util.module_from_spec(owner_spec)
    owner_spec.loader.exec_module(owner)
    manifest = json.loads((HERE / 'public-tools.manifest.json').read_bytes())
    bundle = Path('/workspace/costflow-signing-v8-input/public-tool-supply-20261010/delivery/public-tools.zip')
    assert len(manifest['members']) == 104
    assert supply.digest(bundle.read_bytes()) == manifest['bundle']['sha256']
    profile_path = HERE.parent / 'exact-disabled-install-20261010/owner-source-71a3d52c/profile.disabled.json'
    original = profile_path.read_bytes()
    profile = json.loads(original)
    target = tmp_path / 'tools'
    ledger = tmp_path / 'owned.json'
    with pytest.raises(owner.WiringError, match='OPERATIONAL_TOOL_QUALIFICATION_PENDING'):
        owner.stage_material(bundle, manifest['bundle']['sha256'], manifest['bundle']['bytes'],
            profile, repo, Path('/workspace/costflow-signing-v8-input/signing-v7-official-20261010/verified-source'),
            str(target), ledger)
    assert not target.exists() and not ledger.exists()
    assert profile_path.read_bytes() == original

"""Focused offline byte/cleanup checks; never execute the Windows binaries."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
import sys
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
DRIVER = HERE / "native-public-tool-material-check.py"
WORKFLOW = HERE / "native-minimum-diagnostic.disabled.yml"
if not DRIVER.is_file():
    DRIVER = HERE.parent / ".github/diagnostics/native-public-tool-material-check.py"
if not WORKFLOW.is_file():
    WORKFLOW = HERE.parents[1] / ".github/workflows/native-minimum-diagnostic.yml"
spec = importlib.util.spec_from_file_location("public_material_candidate", DRIVER)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


@pytest.fixture(scope="module")
def material_locations():
    repo = os.environ.get("CF_PUBLIC_SUPPLY_CHECKOUT")
    archive = os.environ.get("CF_PUBLIC_TOOL_ZIP")
    if not repo or not archive:
        pytest.fail("Explicit public-material diagnostic execution requires CF_PUBLIC_SUPPLY_CHECKOUT and CF_PUBLIC_TOOL_ZIP.")
    return Path(repo), Path(archive)


@pytest.fixture
def inputs(tmp_path, material_locations):
    REPO, _ = material_locations
    helper = check.load_helper(REPO)
    raw = check.pinned(REPO / check.PROFILE, check.PROFILE_SHA)
    original = helper.decode(raw)
    controller = tmp_path / "controller"
    for name in ("scripts/cloud_inno_compiler_lock.json", "scripts/cloud_inno_extract_windows_lock.json",
                 "scripts/public/costflow_ca.cer"):
        target = controller / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((REPO / name).read_bytes())
    compiler = helper.decode((controller / "scripts/cloud_inno_compiler_lock.json").read_bytes())
    extractor = helper.decode((controller / "scripts/cloud_inno_extract_windows_lock.json").read_bytes())
    return helper, raw, original, controller, compiler, extractor


def test_real_locked_zip_materializes_all_members_and_ca_then_literal_cleanup(tmp_path, inputs, material_locations):
    REPO, ZIP = material_locations
    helper, raw, original, controller, compiler, extractor = inputs
    parent = tmp_path / "work"
    parent.mkdir()
    root = parent / "owned"
    ledger = parent / "ledger.json"
    boundary = parent / "boundary.txt"
    boundary.write_bytes(b"sentinel")
    value = check.material_input(helper, original, root, extractor)
    helper.stage_material(ZIP, check.BUNDLE_SHA, 17983993, value, controller, controller, str(root), ledger)
    sys.path.insert(0, str(REPO))
    from scripts import cloud_wrapper_checkpoint as wrapper
    from scripts import read_inno_payload as inno
    assert inno.extracted_inventory(root / 'compiler') == inno.known_inventory(compiler['members'])
    assert inno.extracted_inventory(root / 'extractor') == inno.known_inventory(extractor['members'])
    for path in (root / 'compiler/ISCC.exe', root / 'extractor/innoextract.exe'):
        assert wrapper.bound({'path': str(path), **wrapper.identity(path)}) == path
    expected = check.material_rows(helper, value, compiler, extractor)
    assert len(expected) == 105 and len(list(root.rglob('*'))) > 105
    for row in expected:
        data = Path(row['path']).read_bytes()
        assert len(data) == row['bytes'] and hashlib.sha256(data).hexdigest() == row['sha256']
    assert all(value[key] is False for key in check.AUTHORITY)
    assert helper.decode(raw) == original and check.sha((REPO / check.PROFILE).read_bytes()) == check.PROFILE_SHA
    with pytest.raises(helper.WiringError, match="OWNER_OPERATIONAL_TOOL_QUALIFICATION_PENDING"):
        helper.operational_tools(original, controller)
    helper.cleanup_material(ledger, str(root), expected)
    helper.cleanup_material(ledger, str(root), expected)
    assert not root.exists() and not ledger.exists() and boundary.read_bytes() == b"sentinel"


def test_actual_cleanup_exception_drift_repeat_and_outside_boundary(tmp_path, inputs):
    helper = inputs[0]
    sentinel = tmp_path / "sentinel.txt"
    sentinel.write_bytes(b"outside public sentinel")
    results = check.cleanup_cases(helper, tmp_path, sentinel)
    assert set(results) == {'controlled_exception', 'changed_file', 'outside_boundary'}
    assert all(row['passed'] and row['repeat_cleanup'] == 'no-op' for row in results.values())
    assert sorted(p.name for p in tmp_path.iterdir()) == ['controller', 'sentinel.txt']
    assert sentinel.read_bytes() == b"outside public sentinel"


@pytest.mark.parametrize('change', ['zip_sha', 'zip_bytes', 'extractor_identity', 'source_lock'])
def test_real_supplier_rejects_drift_before_materialization(tmp_path, inputs, change, material_locations):
    _, ZIP = material_locations
    helper, _, original, controller, _, extractor = inputs
    parent = tmp_path / 'work'
    parent.mkdir()
    root = parent / 'owned'
    ledger = parent / 'ledger.json'
    value = check.material_input(helper, original, root, extractor)
    digest, size = check.BUNDLE_SHA, 17983993
    if change == 'zip_sha':
        digest = '0' * 64
    elif change == 'zip_bytes':
        size -= 1
    elif change == 'extractor_identity':
        value['assembly']['extractor']['sha256'] = '0' * 64
    else:
        (controller / 'scripts/cloud_inno_compiler_lock.json').write_bytes(b'{}')
    with pytest.raises(helper.WiringError):
        helper.stage_material(ZIP, digest, size, value, controller, controller, str(root), ledger)
    assert not root.exists() and not ledger.exists()


def test_changed_helper_rejects_before_import(tmp_path):
    path = tmp_path / check.HELPER
    path.parent.mkdir(parents=True)
    path.write_text('raise RuntimeError("must never import")\n')
    with pytest.raises(ValueError, match='PUBLIC_MATERIAL_INPUT_HASH'):
        check.load_helper(tmp_path)


def test_public_child_environment_never_reads_private_values(material_locations):
    REPO, _ = material_locations
    sys.path.insert(0, str(REPO))
    from scripts.cloud_velopack_fixture import child_environment
    class PublicOnly(dict):
        def __getitem__(self, key):
            assert key not in {'GITHUB_TOKEN', 'PFX_PATH', 'SIGNING_PASSWORD'}
            return super().__getitem__(key)
    env = PublicOnly(SystemRoot='C:\\Windows', PATH='C:\\Windows\\System32',
                     GITHUB_TOKEN='inert-test-value', PFX_PATH='inert-test-path', SIGNING_PASSWORD='inert-test-value')
    result = child_environment(env)
    assert result['SystemRoot'] == 'C:\\Windows'
    assert not any(key in result for key in ('GITHUB_TOKEN', 'PFX_PATH', 'SIGNING_PASSWORD'))


def test_linux_host_refuses_before_any_output(tmp_path):
    if sys.platform == 'win32':
        pytest.skip('Linux refusal check')
    output = tmp_path / 'output'
    options = argparse.Namespace(supply_root=tmp_path, controller_root=tmp_path, output=output, pwsh_path=tmp_path/'pwsh.exe')
    with pytest.raises(ValueError, match='PUBLIC_MATERIAL_HOST'):
        check.run(options, {})
    assert not output.exists()


def test_candidate_single_job_closed_fixed_channel_and_eight_minute_cap():
    workflow = yaml.safe_load(WORKFLOW.read_bytes())
    event = workflow.get('on', workflow.get(True))
    assert set(event) == {'workflow_dispatch'} and workflow['permissions'] == {'contents': 'read'}
    assert len(workflow['jobs']) == 1
    job = workflow['jobs']['native_inno_tool']
    assert job['if'].lstrip().startswith('false &&') and job['runs-on'] == 'windows-2025'
    assert job['timeout-minutes'] == 8 and 'strategy' not in job
    steps = job['steps']
    supplied = [s for s in steps if s.get('with', {}).get('path') == 'supply']
    assert len(supplied) == 1 and supplied[0]['with']['ref'] == check.SUPPLY
    assert supplied[0]['with']['persist-credentials'] is False
    assert '${{ secrets.' not in WORKFLOW.read_text()
    assert job['env']['CF_DIAGNOSTIC_SCRIPT_SHA256'] == check.sha(DRIVER.read_bytes())
    assert event['workflow_dispatch']['inputs']['confirm_native_tool_check']['default'] is False
    assert all(flag is False for flag in check.FLAGS.values())

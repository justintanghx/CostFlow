"""Ordinary project collection must not require external public tool materials."""
from __future__ import annotations

import fnmatch
import importlib.util
import os
import re
import struct
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ENTRY = HERE / "public_tool_material_check_cases.py"
if not ENTRY.is_file():
    ENTRY = HERE.parent / ".github/diagnostics/public_tool_material_check_cases.py"
DRIVER = HERE / "native-public-tool-material-check.py"
if not DRIVER.is_file():
    DRIVER = HERE.parent / ".github/diagnostics/native-public-tool-material-check.py"
spec = importlib.util.spec_from_file_location("public_material_collection_check", DRIVER)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def test_collection_without_external_public_material_environment():
    # The complete ten-case byte/cleanup diagnostic has an explicit entry;
    # ordinary pytest's test_*.py selection does not collect it implicitly.
    assert ENTRY.is_file() and not fnmatch.fnmatch(ENTRY.name, "test_*.py")
    names = ("SystemRoot", "WINDIR", "SystemDrive", "PATH", "COMSPEC", "TEMP", "TMP", "USERPROFILE",
             "APPDATA", "LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)")
    public = {key: os.environ[key] for key in names if key in os.environ}
    public.update(PYTHONDONTWRITEBYTECODE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    assert "CF_PUBLIC_SUPPLY_CHECKOUT" not in public and "CF_PUBLIC_TOOL_ZIP" not in public
    result = subprocess.run([sys.executable, "-I", "-B", "-m", "pytest", "--collect-only", "-q",
                             "-p", "no:cacheprovider", str(Path(__file__).resolve()), str(ENTRY)],
                            env=public, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    assert re.search(r"\b16 tests collected\b", result.stdout), result.stdout
    assert "KeyError" not in result.stdout + result.stderr


def sdk_file(base, version="10.0.26100.0", machine=0x8664):
    path = base / "Windows Kits/10/bin" / version / "x64/signtool.exe"
    path.parent.mkdir(parents=True)
    data = bytearray(256)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 64)
    data[64:68] = b"PE\0\0"
    struct.pack_into("<H", data, 68, machine)
    struct.pack_into("<H", data, 88, 0x20B if machine == 0x8664 else 0x10B)
    path.write_bytes(data)
    return path


def measured_version(_path):
    # Explicit unit fixture, not a Windows observation or approved identity.
    return {"file_version": "11.22.33.44", "version_resource_present": True}


def test_zero_valid_sdk_identity_fails_total_while_preserving_phase_results(tmp_path):
    sdk_file(tmp_path, machine=0x14C)
    discovery = check.scan_signtool(str(tmp_path), measured_version)
    report = {"identity_discovery": discovery, "materialization": {"passed": True},
              "cleanup": {"normal": {"passed": True}}}
    assert discovery['passed'] is False and discovery['candidates'] == []
    assert check.discovery_result(report) is False
    assert report['materialization']['passed'] and report['cleanup']['normal']['passed']


def test_one_sdk_identity_records_actual_bytes_without_approval(tmp_path):
    path = sdk_file(tmp_path)
    result = check.scan_signtool(str(tmp_path), measured_version)
    assert result['passed'] and result['enumeration_complete']
    assert len(result['candidates']) == 1 and result['selected_candidate'] is None
    row = result['candidates'][0]
    assert row['path'] == str(path) and row['bytes'] == 256 and row['sha256'] == check.sha(path.read_bytes())
    assert row['pe_machine'] == '0x8664' and row['file_version'] == '11.22.33.44'


def test_multiple_sdk_identities_are_all_recorded_and_left_for_review(tmp_path):
    paths = [sdk_file(tmp_path, version) for version in ('10.0.19041.0', '10.0.26100.0')]
    result = check.scan_signtool(str(tmp_path), measured_version)
    assert result['passed'] and result['selection_review_pending'] and result['selected_candidate'] is None
    assert {row['path'] for row in result['candidates']} == {str(path) for path in paths}


def test_sdk_link_never_reads_outside_version_or_changes_sentinel(tmp_path):
    outside = tmp_path / 'outside'
    path = sdk_file(outside)
    base = tmp_path / 'system'
    root = base / 'Windows Kits/10/bin'
    root.mkdir(parents=True)
    try:
        (root / '10.0.26100.0').symlink_to(path.parents[1], target_is_directory=True)
    except OSError as error:
        pytest.fail(f"Test fixture could not create its owned link: {error.errno}")
    before = path.read_bytes()
    def must_not_read(_path):
        raise AssertionError('unsafe SDK path reached version reader')
    result = check.scan_signtool(str(base), must_not_read)
    assert result['passed'] is False and result['candidates'] == []
    assert path.read_bytes() == before


def test_sdk_enumeration_stops_at_the_fixed_bound(tmp_path):
    root = tmp_path / 'Windows Kits/10/bin'
    root.mkdir(parents=True)
    for index in range(33):
        (root / f'10.0.{19041 + index}.0').mkdir()
    result = check.scan_signtool(str(tmp_path), measured_version)
    assert result['passed'] is False and result['enumeration_complete'] is False
    assert result['reason'] == 'SDK_ENUMERATION_LIMIT' and result['candidates'] == []

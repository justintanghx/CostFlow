"""Bounded public Windows tool diagnostic; never install or sign its outputs."""
from __future__ import annotations

import argparse
import ctypes
import datetime
import hashlib
import json
import os
import platform
import re
import stat
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts import cloud_dev  # noqa: E402
from scripts import cloud_wrapper_checkpoint as wrapper  # noqa: E402
from scripts import read_inno_payload as inno  # noqa: E402
from scripts.cloud_velopack_fixture import child_environment  # noqa: E402

BRANCH = 'refs/heads/prep/inno-windows-tool-qualification-20261009'
CANDIDATE = '.github/diagnostics/inno-tool-candidate-20261009'
PACKET = 'docs/signing-owner-approval/full-setup-import-20261009/'
CANDIDATE_LOCK = PACKET + 'windows-extractor-candidate-20261009/candidate.windows.disabled.json'
READBACK = PACKET + 'tool-byte-locks-20261009/official-compiler-byte-readback.json'
COMPILER_LOCK = 'scripts/cloud_inno_compiler_lock.json'
INPUTS = '.github/diagnostics/inno-tool-qualification.inputs.json'
PROBE = '.github/diagnostics/inno-tool-probe'
INSTALLER_URL = 'https://github.com/jrsoftware/issrc/releases/download/is-6_4_0/innosetup-6.4.0.exe'
INSTALLER = {'bytes': 6225328, 'sha256': 'a360db165cfb1d42d195b020700181e7eaf5db45c1249a24edb51c3c33e9d659'}
VERSION = '6.4.0.1 (unicode)'
OUTPUT_NAME = 'CostFlow-Unsigned-Tool-Probe.exe'
FLAGS = dict(ready=False, signing_allowed=False, private_key_used=False, signing_performed=False,
             installer_executed=False, generated_setup_executed=False, trust_store_changed=False,
             production_accessed=False, costflow_install_upgrade_qualified=False,
             full_setup_qualified=False, full_signing_chain_qualified=False, promotion_allowed=False)


def require(condition, code):
    inno.require(condition, 'NATIVE_INNO_' + code)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def failure(error):
    code = getattr(error, 'code', '')
    if isinstance(error, subprocess.TimeoutExpired):
        code = 'NATIVE_INNO_PROCESS_TIMEOUT'
    if not isinstance(code, str) or not re.fullmatch('[A-Z0-9_]{1,96}', code):
        code = 'NATIVE_INNO_REJECTED'
    return {'failure_code': code, 'error_type': type(error).__name__[:64]}


def budget_review(env, now=None):
    require(env.get('CF_ZERO_INCREMENTAL_SPEND') == 'true', 'BUDGET_CONFIRMATION')
    require(re.fullmatch('[0-9a-f]{64}', env.get('CF_ZERO_SPEND_SHA256', '')), 'BUDGET_HASH')
    stamp = datetime.datetime.fromisoformat(env['CF_BUDGET_REVIEWED_AT'].replace('Z', '+00:00'))
    now = now or datetime.datetime.now(datetime.UTC)
    require(stamp.tzinfo is not None and stamp.utcoffset().total_seconds() == 0
            and 0 <= (now - stamp).total_seconds() <= 3600, 'BUDGET_AGE')
    for key, minimum, maximum in (('CF_INCLUDED_MINUTES', 20, 100000),
                                  ('CF_INCLUDED_ARTIFACT_BYTES', 2097152, 2**60)):
        value = env.get(key, '')
        require(re.fullmatch('[0-9]+', value) and minimum <= int(value) <= maximum, 'BUDGET_ALLOWANCE')


def host(env):
    require(sys.platform == 'win32' and os.name == 'nt' and sys.version.split()[0] == '3.13.7', 'HOST')
    require(all(env.get(k) == v for k, v in {
        'GITHUB_ACTIONS': 'true', 'RUNNER_OS': 'Windows', 'RUNNER_ARCH': 'X64',
        'RUNNER_ENVIRONMENT': 'github-hosted', 'GITHUB_REPOSITORY': 'justintanghx/CostFlow',
        'GITHUB_ACTOR': 'justintanghx', 'GITHUB_TRIGGERING_ACTOR': 'justintanghx',
        'GITHUB_RUN_ATTEMPT': '1', 'GITHUB_EVENT_NAME': 'workflow_dispatch',
        'GITHUB_REF': BRANCH, 'CF_CONFIRM_TOOL_CHECK': 'true'}.items()), 'AUTHORITY')
    require(re.fullmatch('[0-9a-f]{40}', env.get('GITHUB_SHA', ''))
            and env.get('GITHUB_SHA') == env.get('CF_WORKFLOW_SHA'), 'SOURCE')
    budget_review(env)


def pins(diagnostics=None):
    path = ROOT / INPUTS
    require(wrapper.identity(path)['sha256'] == os.environ['CF_INPUTS_SHA256'], 'INPUT_MANIFEST')
    value = json.loads(path.read_text())
    require(value['schema'] == 'costflow.native_inno_tool_inputs.v1' and value['ready'] is False
            and value['signing_allowed'] is False, 'INPUT_SCOPE')
    for name, row in inno.known_inventory(value['files']).items():
        require(wrapper.identity(ROOT / name) == row, 'SOURCE_BYTES')
    candidate = json.loads((ROOT / CANDIDATE_LOCK).read_text())
    compiler = json.loads((ROOT / COMPILER_LOCK).read_text())
    readback = json.loads((ROOT / READBACK).read_text())
    require(candidate['ready'] is False and candidate['windows_qualified'] is False
            and candidate['enabled'] is False and candidate['signing_allowed'] is False
            and candidate['installer_execution_allowed'] is False and len(candidate['members']) == 11,
            'CANDIDATE_SCOPE')
    require(compiler['ready'] is False and compiler['signing_allowed'] is False
            and compiler['installer_execution_allowed'] is False and compiler['version'] == '6.4.0'
            and len(compiler['members']) == 93, 'COMPILER_SCOPE')
    require(readback['installer'] == INSTALLER and compiler['source']['sha256'] == INSTALLER['sha256']
            and readback['setup_data_version'] == VERSION and len(readback['payload_members']) == 95,
            'OFFICIAL_INPUT')
    inventory = inno.known_inventory(readback['payload_members'])
    compiler_inventory = inno.known_inventory(compiler['members'])
    require({k[4:]: v for k, v in inventory.items() if k.startswith('app/')} == compiler_inventory,
            'COMPILER_PAYLOAD')
    exact_inventory(ROOT / CANDIDATE, inno.known_inventory(candidate['members']), diagnostics, 'candidate')
    require(wrapper.identity(ROOT / CANDIDATE / 'innoextract.exe') == candidate['binary'], 'CANDIDATE_BINARY')
    return candidate, inventory, compiler_inventory


def directories(names):
    return {parent.as_posix() for name in names for parent in Path(name).parents if parent.as_posix() != '.'}


def inventory_difference(actual, expected, actual_dirs, expected_dirs):
    """Counts and at most six public relative names/hashes; never host paths."""
    def public(name):
        try:
            return (0 < len(name) <= 240 and all(32 <= ord(char) < 127 for char in name)
                    and not name.endswith('/') and inno._safe_member(inno.ZipInfo(name)) == name
                    and Path(name).suffix.lower() not in wrapper.gate.PRIVATE_SUFFIXES)
        except ValueError:
            return False

    missing, extra = sorted(expected.keys() - actual.keys()), sorted(actual.keys() - expected.keys())
    common = expected.keys() & actual.keys()
    sizes = sorted(name for name in common if actual[name]['bytes'] != expected[name]['bytes'])
    hashes = sorted(name for name in common if actual[name]['sha256'] != expected[name]['sha256'])
    by_case = {name.casefold(): name for name in expected}
    case_pairs = [(name, by_case[name.casefold()]) for name in extra if name.casefold() in by_case]
    result = {'comparison': 'exact_name_size_sha256_and_directories', 'sample_limit': 6,
              'expected_count': len(expected), 'actual_count': len(actual),
              'missing_count': len(missing), 'unexpected_count': len(extra),
              'size_mismatch_count': len(sizes), 'sha256_mismatch_count': len(hashes),
              'case_name_pairs': len(case_pairs), 'actual_inventory_sha256': digest(actual),
              'missing_directory_count': len(expected_dirs - actual_dirs),
              'unexpected_directory_count': len(actual_dirs - expected_dirs),
              'withheld_nonpublic_names': sum(not public(name) for name in set(actual) | set(expected))}
    for label, names in (('missing', missing), ('unexpected', extra),
                         ('size_mismatches', sizes), ('sha256_mismatches', hashes)):
        result[label] = [{'path': name,
                          **({'expected': expected[name]} if name in expected else {}),
                          **({'actual': actual[name]} if name in actual else {})}
                         for name in names if public(name)][:6]
    result['case_examples'] = [{'actual_path': a, 'expected_path': b} for a, b in sorted(case_pairs)
                               if public(a) and public(b)][:6]
    result['missing_directories'] = [name for name in sorted(expected_dirs - actual_dirs) if public(name)][:6]
    result['unexpected_directories'] = [name for name in sorted(actual_dirs - expected_dirs) if public(name)][:6]
    for key in ('missing', 'unexpected', 'size_mismatches', 'sha256_mismatches', 'case_examples',
                'missing_directories', 'unexpected_directories'):
        if len(json.dumps(result).encode()) > 12288:
            result[key] = result[key][:1]
            result['samples_truncated_for_bytes'] = True
    require(len(json.dumps(result).encode()) <= 12288, 'INVENTORY_DIAGNOSTIC_CAP')
    return result


def exact_inventory(root, expected, diagnostics=None, role=None):
    try:
        require(not root.is_symlink() and not root.is_junction(), 'INPUT_LINK')
        # Keep the existing ordinary-file/link/private-material checks before hashing.
        actual = inno.extracted_inventory(root)
        actual_dirs = {p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_dir()}
        expected_dirs = directories(expected)
        if diagnostics is not None and (actual != expected or actual_dirs != expected_dirs):
            diagnostics['inventory_difference'] = inventory_difference(actual, expected, actual_dirs, expected_dirs)
        require(actual == expected, 'INVENTORY')
        require(actual_dirs == expected_dirs, 'DIRECTORY_SCOPE')
    except Exception as error:
        if diagnostics is not None:
            diagnostics['inventory_failure'] = {'scope': role, **failure(error)}
        raise


def listing_difference(rows, expected, raw_rows=None):
    """Bounded public differences after validation; raw separator examples only."""
    def public_name(name):
        parts = name.replace('\\', '/').split('/')
        return (len(name) <= 240 and len(parts) >= 2 and parts[0] in {'app', 'tmp'}
                and all(part not in {'', '.', '..'} and ':' not in part for part in parts)
                and Path(parts[-1]).suffix.lower() not in wrapper.gate.PRIVATE_SUFFIXES
                and all(32 <= ord(char) < 127 for char in name))

    safe = {name: size for name, size in rows.items()
            if public_name(name) and 0 <= size <= inno.MAX_BYTES}
    missing = sorted(expected.keys() - rows.keys())
    extra = sorted(rows.keys() - expected.keys())
    sizes = sorted(name for name in expected.keys() & rows.keys() if rows[name] != expected[name])
    source = raw_rows if raw_rows is not None else rows
    separator_pairs = [(name, name.replace('\\', '/')) for name in source
                       if public_name(name) and 0 <= source[name] <= inno.MAX_BYTES
                       if '\\' in name and name.replace('\\', '/') in expected]
    by_case = {name.casefold(): name for name in expected}
    case_pairs = [(name, by_case[name.replace('\\', '/').casefold()]) for name in safe
                  if name.replace('\\', '/') not in expected
                  and name.replace('\\', '/').casefold() in by_case]
    result = {'comparison': 'exact_name_and_size', 'expected_count': len(expected), 'actual_count': len(rows),
              'missing_count': len(missing), 'unexpected_count': len(extra), 'size_mismatch_count': len(sizes),
              'separator_name_pairs': len(separator_pairs),
              'separator_same_size_pairs': sum(source[a] == expected[b] for a, b in separator_pairs),
              'case_name_pairs': len(case_pairs), 'withheld_nonpublic_or_out_of_range_count': len(rows) - len(safe),
              'sample_limit': 6, 'normalization_accepted': raw_rows is not None,
              'missing': [{'path': name, 'expected_bytes': expected[name]} for name in missing[:6]],
              'unexpected': [{'path': name, 'actual_bytes': safe[name]} for name in extra if name in safe][:6],
              'size_mismatches': [{'path': name, 'expected_bytes': expected[name], 'actual_bytes': safe[name]}
                                  for name in sizes if name in safe][:6]}
    for label, pairs in (('separator_examples', separator_pairs), ('case_examples', case_pairs)):
        actual = source if label == 'separator_examples' else rows
        result[label] = [{'actual_path': a, 'expected_path': b, 'actual_bytes': actual[a], 'expected_bytes': expected[b]}
                         for a, b in sorted(pairs)[:6]]
    members = [{'path': name, 'bytes': size} for name, size in sorted(safe.items())]
    # The fixed 95-file installer fits; anomalous large input only gets samples.
    result['actual_members_complete'] = len(safe) == len(rows) and len(json.dumps(members).encode()) <= 8192
    if result['actual_members_complete']:
        result['actual_members'] = members
    if len(json.dumps(result).encode()) > 12288:
        result.pop('actual_members', None)
        result['actual_members_complete'] = False
    return result


def listing(text, expected, diagnostics=None, role=None):
    require(len(text) <= inno.MAX_LOG and all(char in '\r\n' or 32 <= ord(char) < 127 for char in text)
            and re.search(r'\r(?!\n)', text) is None, 'LIST_FORMAT')
    rows, raw_rows, folded, spellings = {}, {}, set(), {}
    for line in text.splitlines():
        match = re.fullmatch(r'([0-9]+) (.+)', line)
        require(match is not None, 'LIST_FORMAT')
        raw = match[2]
        # Validate the raw components before the only permitted transform.
        # Never strip, collapse, resolve, lowercase or remove dot components.
        parts = re.split(r'[/\\]', raw)
        require(len(raw) <= 240 and ':' not in raw and not any(char in raw for char in '<>"|?*')
                and all(part not in {'', '.', '..'} for part in parts), 'LIST_PATH')
        name = '/'.join(parts)
        try:
            require(not name.endswith('/') and inno._safe_member(inno.ZipInfo(name)) == name, 'LIST_PATH')
        except ValueError:
            raise inno.ExtractionError('NATIVE_INNO_LIST_PATH') from None
        require(name.casefold() not in folded, 'LIST_COLLISION')
        for index in range(1, len(parts) + 1):
            prefix = '/'.join(parts[:index])
            require(spellings.get(prefix.casefold(), prefix) == prefix, 'LIST_COLLISION')
            spellings[prefix.casefold()] = prefix
        size = int(match[1])
        require(0 <= size <= inno.MAX_BYTES and len(rows) < inno.MAX_FILES, 'LIST_CAP')
        rows[name], raw_rows[raw] = size, size
        folded.add(name.casefold())
    require(sum(rows.values()) <= inno.MAX_BYTES, 'LIST_CAP')
    require(not any('/'.join(name.split('/')[:index]).casefold() in folded
                    for name in rows for index in range(1, len(name.split('/')))), 'LIST_COLLISION')
    sizes = {name: row['bytes'] for name, row in expected.items()}
    if rows != sizes and diagnostics is not None:
        diagnostics.setdefault('listing_differences', {})[role] = listing_difference(rows, sizes, raw_rows)
    require(rows == sizes, 'LIST_COVERAGE')
    return rows


def unsigned_pe(path):
    # Same conservative header/security-directory check as wrapper.verify_signed_image.
    with path.open('rb') as stream:
        header = stream.read(4096)
    require(len(header) >= 64 and header[:2] == b'MZ', 'PE_HEADER')
    pe = struct.unpack_from('<I', header, 60)[0]
    require(64 <= pe <= 3072 and header[pe:pe + 4] == b'PE\0\0', 'PE_HEADER')
    optional = pe + 24
    magic = struct.unpack_from('<H', header, optional)[0]
    offset = {0x10B: 96, 0x20B: 112}.get(magic)
    require(offset is not None and optional + offset + 40 <= len(header), 'PE_HEADER')
    require(struct.unpack_from('<II', header, optional + offset + 32) == (0, 0), 'UNSIGNED_PE')
    return {'machine': struct.unpack_from('<H', header, pe + 4)[0], 'optional_magic': magic,
            'coff_timestamp': struct.unpack_from('<I', header, pe + 8)[0], 'certificate_table_absent': True}


def system_identity():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetSystemDirectoryW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint]
    kernel.GetSystemDirectoryW.restype = ctypes.c_uint
    buffer = ctypes.create_unicode_buffer(32768)
    length = kernel.GetSystemDirectoryW(buffer, len(buffer))
    require(0 < length < len(buffer), 'SYSTEM_DIRECTORY')
    root = Path(buffer.value)
    rows = {}
    for name in ('KERNEL32.dll', 'msvcrt.dll', 'SHELL32.dll'):
        path = root / name
        before = path.stat()
        require(stat.S_ISREG(before.st_mode) and not path.is_symlink() and not path.is_junction()
                and not (getattr(before, 'st_file_attributes', 0) & 0x400)
                and 0 < before.st_size <= 32 * 1024**2, 'SYSTEM_DLL')
        # Windows system DLLs may legitimately be hard-linked into WinSxS.
        hasher = hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024**2), b''):
                hasher.update(block)
        after = path.stat()
        require(all(getattr(after, key) == getattr(before, key) for key in
                    ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')), 'SYSTEM_DLL_DRIFT')
        rows[name] = {'bytes': before.st_size, 'sha256': hasher.hexdigest(), 'origin': 'GetSystemDirectoryW'}
    return {'windows': list(sys.getwindowsversion()), 'platform_version': platform.version(),
            'python': sys.version.split()[0], 'direct_import_system_dlls': rows}


def registry_guard():
    # ISCC 6.4 reads IDE SignTools automatically. Refuse the public config root
    # before starting ISCC, without reading any registry value or tool definition.
    import winreg
    name = r'Software\Jordan Russell\Inno Setup'
    absent_parents = []
    for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, name, 0, winreg.KEY_READ | view):
                require(False, 'ISCC_CONFIG_PRESENT')
        except FileNotFoundError:
            pass
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Jordan Russell', 0, winreg.KEY_READ | view):
                pass
        except FileNotFoundError:
            absent_parents.append(view)
    return absent_parents


def registry_cleanup(absent_parents):
    # TRegIniFile may create this empty public root. It was absent in both views
    # before this invocation; only the literal empty root/subkey may be removed.
    import winreg
    name = r'Software\Jordan Russell\Inno Setup'
    for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        keys = [name + r'\SignTools', name]
        if view in absent_parents:
            keys.append(r'Software\Jordan Russell')
        for key in keys:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_READ | view) as handle:
                    subkeys, values, _ = winreg.QueryInfoKey(handle)
                    require(subkeys == values == 0, 'ISCC_CONFIG_CLEANUP_SCOPE')
                winreg.DeleteKeyEx(winreg.HKEY_CURRENT_USER, key, view, 0)
            except FileNotFoundError:
                pass
    registry_guard()


class OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        from urllib.parse import urlsplit
        target = urlsplit(newurl)
        require(req.full_url == INSTALLER_URL and target.scheme == 'https'
                and target.hostname == 'release-assets.githubusercontent.com'
                and target.username is None and target.password is None, 'DOWNLOAD_REDIRECT')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(path, deadline):
    end = min(deadline, time.monotonic() + 60)
    request = urllib.request.Request(INSTALLER_URL, headers={'Accept': 'application/octet-stream'})
    opener = urllib.request.build_opener(OfficialRedirect())  # Public HTTPS only; no auth headers.
    with opener.open(request, timeout=wrapper.budget(end, 15)) as response, path.open('xb') as stream:
        require(response.status == 200, 'DOWNLOAD_HTTP')
        declared = response.headers.get('Content-Length')
        require(declared is None or declared == str(INSTALLER['bytes']), 'DOWNLOAD_LENGTH')
        total = 0
        while True:
            wrapper.budget(end)
            chunk = response.read1(65536)
            wrapper.budget(end)
            if not chunk:
                break
            total += len(chunk)
            require(total <= INSTALLER['bytes'], 'DOWNLOAD_CAP')
            stream.write(chunk)
    require(wrapper.identity(path) == INSTALLER, 'INSTALLER_BYTES')
    wrapper.budget(end)


def cleanup(work, expected, report):
    # Existing full_setup.cleanup literal-file/manifest pattern; preserve foreign/link state.
    paths = list(work.rglob('*'))
    require(not any(p.is_symlink() or p.is_junction() for p in (work, *paths)), 'CLEANUP_LINK')
    dirs = directories(expected)
    require(all(p.relative_to(work).as_posix() in (dirs if p.is_dir() else expected) for p in paths),
            'CLEANUP_SCOPE')
    rows = [{'path': str(work / name), **row} for name, row in inno.extracted_inventory(work).items()]
    for row in rows:
        path = Path(row['path'])
        wrapper.gate._ordinary(path)
        require(path.stat().st_size == row['bytes'] and wrapper.gate._sha256(path) == row['sha256'],
                'CLEANUP_DRIFT')
        path.unlink()
    for path in sorted((p for p in paths if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        path.rmdir()
    work.rmdir()
    require(not work.exists(), 'CLEANUP_INCOMPLETE')
    # Public aggregate of the literal deletion list, not raw files or local absolute paths.
    public_rows = [{**row, 'path': Path(row['path']).relative_to(work).as_posix()} for row in rows]
    report['cleanup'] = {'complete': True, 'files': len(rows), 'manifest_sha256': digest(public_rows)}


def qualify(output):
    host(os.environ)  # Refuse before output, downloading or native tool execution.
    candidate, expected, compiler = pins()
    output = cloud_dev.fresh_output(str(output))
    work = output / 'owned'
    work.mkdir()
    started = time.monotonic()
    finish = datetime.datetime.fromisoformat(os.environ['CF_DIAGNOSTIC_DEADLINE'])
    remaining = (finish - datetime.datetime.now(datetime.UTC)).total_seconds()
    # The first workflow step fixes a 390s window, leaving a conservative target
    # reserve within the 10m hard job cap. Earlier setup consumes this window.
    deadline = started + min(300, max(0, remaining))
    report = {'schema': 'costflow.native_inno_tool_qualification.v1', 'passed': False,
              'native_tool_qualified': False, 'stage': 'source', 'commands': [],
              'cleanup': {'complete': False}, 'source': {'commit': os.environ['GITHUB_SHA'],
              'workflow_sha': os.environ['CF_WORKFLOW_SHA'], 'ref': BRANCH,
              'run_id': os.environ['GITHUB_RUN_ID'], 'attempt': 1},
              'budget': {'owner_evidence_sha256': os.environ['CF_ZERO_SPEND_SHA256'],
                        'reviewed_at': os.environ['CF_BUDGET_REVIEWED_AT'], 'reserved_standard_units': 20,
                        'artifact_upload_reserve_bytes': 65536, 'retention_days': 1}, **FLAGS}
    report['budget']['diagnostic_deadline_utc'] = finish.isoformat()
    registry_owned = False
    owned = {'official-innosetup-6.4.0.exe', 'compiled/' + OUTPUT_NAME}
    for phase in ('extract-a', 'extract-b'):
        owned.update(phase + '/' + name for name in expected)
    probe_expected = {'app/payload.txt': wrapper.identity(ROOT / PROBE / 'payload.txt')}
    owned.update('probe-readback/' + name for name in probe_expected)
    tool = ROOT / CANDIDATE / 'innoextract.exe'
    installer = work / 'official-innosetup-6.4.0.exe'

    def run(label, args):
        pins(report)
        if installer.exists():
            require(wrapper.identity(installer) == INSTALLER, 'INSTALLER_DRIFT')
        compiler_root = work / 'extract-a/app'
        if compiler_root.exists():
            exact_inventory(compiler_root, compiler, report, 'compiler-before-' + label)
        timeout_seconds = wrapper.budget(deadline, 60)
        log = work / (label + '.txt')
        owned.add(log.name)
        observation = {'role': label, 'exit_code': None, 'tree_cleanup_complete': False}
        report['commands'].append(observation)
        with log.open('xb') as stream:
            env = child_environment(os.environ)
            if label == 'official-download':
                public = ('GITHUB_ACTIONS', 'RUNNER_OS', 'RUNNER_ARCH', 'RUNNER_ENVIRONMENT',
                          'GITHUB_REPOSITORY', 'GITHUB_ACTOR', 'GITHUB_TRIGGERING_ACTOR',
                          'GITHUB_RUN_ATTEMPT', 'GITHUB_EVENT_NAME', 'GITHUB_REF', 'GITHUB_SHA',
                          'CF_WORKFLOW_SHA', 'CF_CONFIRM_TOOL_CHECK', 'CF_ZERO_INCREMENTAL_SPEND',
                          'CF_ZERO_SPEND_SHA256', 'CF_BUDGET_REVIEWED_AT', 'CF_INCLUDED_MINUTES',
                          'CF_INCLUDED_ARTIFACT_BYTES', 'CF_INPUTS_SHA256', 'RUNNER_TEMP')
                env.update({key: os.environ[key] for key in public})
            observation['exit_code'] = wrapper.owned_command(args, work, env, stream,
                timeout_seconds, diagnostics=observation)
        require(log.stat().st_size <= inno.MAX_LOG, 'LOG_CAP')
        if label == 'official-download' and observation['exit_code'] != 0 and log.stat().st_size <= 4096:
            try:
                value = json.loads(log.read_text(encoding='utf-8'))
            except ValueError:
                value = {}
            if isinstance(value, dict):
                code, kind = value.get('failure_code'), value.get('error_type')
                if (value.get('passed') is False and isinstance(code, str)
                    and re.fullmatch('[A-Z0-9_]{1,96}', code) and isinstance(kind, str)
                    and re.fullmatch('[A-Za-z0-9_]{1,64}', kind)):
                    observation.update(worker_failure_code=code, worker_error_type=kind)
                    raise inno.ExtractionError(code)
        require(observation['exit_code'] == 0 and observation['tree_cleanup_complete'] is True, 'COMMAND')
        wrapper.budget(deadline)
        pins(report)
        if compiler_root.exists():
            exact_inventory(compiler_root, compiler, report, 'compiler-after-' + label)
        return log.read_text(encoding='utf-8', errors='strict')

    def readback(path, inventory, phase):
        require(run(phase + '-version', [str(tool), '--data-version', str(path)]).strip() == VERSION,
                'DATA_VERSION')
        text = run(phase + '-listing', [str(tool), '--silent', '--list', '--list-sizes',
                   '--no-extract-unknown', '--collisions', 'error', '--', str(path)])
        listing(text, inventory, report, phase + '-listing')
        destination = work / phase
        destination.mkdir(exist_ok=False)
        run(phase + '-crc', [str(tool), '--silent', '--extract', '--test', '--no-extract-unknown',
            '--collisions', 'error', '--timestamps', 'none', '--output-dir', str(destination), '--', str(path)])
        exact_inventory(destination, inventory, report, phase + '-payload')
        return destination

    try:
        require(finish.tzinfo is not None and finish.utcoffset().total_seconds() == 0
                and 60 <= remaining <= 390, 'JOB_REMAINING_BUDGET')
        commit = run('source-commit', ['git', '-C', str(ROOT), 'rev-parse', 'HEAD']).strip()
        require(commit == os.environ['GITHUB_SHA'], 'SOURCE_COMMIT')
        report['source']['tree'] = run('source-tree', ['git', '-C', str(ROOT), 'rev-parse', 'HEAD^{tree}']).strip()
        require(not run('source-clean', ['git', '-C', str(ROOT), 'status', '--porcelain',
                                       '--untracked-files=all']).strip(), 'SOURCE_DIRTY')
        report['system'] = system_identity()
        report['candidate'] = {'binary': candidate['binary'], 'files': 11,
                               'inventory_sha256': digest(inno.known_inventory(candidate['members'])),
                               'pe': unsigned_pe(tool), 'fixed_bytes_candidate': True,
                               'byte_reproducible_build_proven': False, 'git_self_contained_build': False}
        report['stage'] = 'official-download'
        run('official-download', [sys.executable, '-I', '-B', str(Path(__file__).resolve()),
                                  '--download-official', str(installer)])
        require(wrapper.identity(installer) == INSTALLER, 'INSTALLER_BYTES')
        banner = run('candidate-version', [str(tool), '--version']).splitlines()
        require(banner and banner[0] == 'innoextract 1.10-dev', 'BANNER')
        report['candidate']['version_first_line'] = banner[0]
        report['stage'] = 'two-official-readbacks'
        a = readback(installer, expected, 'extract-a')
        b = readback(installer, expected, 'extract-b')
        exact_inventory(a / 'app', compiler, report, 'extract-a-compiler')
        exact_inventory(b / 'app', compiler, report, 'extract-b-compiler')
        report['official'] = {'installer': INSTALLER, 'data_version': VERSION, 'files': 95,
                              'compiler_files': 93, 'crc_passes': 2, 'independent_directories': 2,
                              'inventory_sha256': digest(expected), 'compiler_inventory_sha256': digest(compiler)}
        report['stage'] = 'unsigned-compile'
        compiled = work / 'compiled'
        compiled.mkdir(exist_ok=False)
        registry_parents = registry_guard()
        registry_owned = True
        report['iscc_public_registry_config'] = {'absent_before': True, 'values_read': False, 'cleanup_complete': False}
        text = run('iscc-compile', [str(a / 'app/ISCC.exe'), '/O' + str(compiled), str(ROOT / PROBE / 'probe.iss')])
        require(re.search(r'(?m)^Compiler engine version: Inno Setup 6\.4\.0\s*$', text), 'COMPILER_VERSION')
        require({p.name for p in compiled.iterdir()} == {OUTPUT_NAME}, 'COMPILE_OUTPUT_SCOPE')
        result = compiled / OUTPUT_NAME
        require(0 < result.stat().st_size <= 4 * 1024**2, 'COMPILE_OUTPUT_CAP')
        probe_pin = wrapper.identity(result)
        pe = unsigned_pe(result)
        report['stage'] = 'probe-readback'
        probe = readback(result, probe_expected, 'probe-readback')
        require(wrapper.identity(result) == probe_pin, 'PROBE_DRIFT')
        report['probe'] = {'unsigned_output': probe_pin, 'pe': pe, 'files': 1,
                           'inventory_sha256': digest(probe_expected), 'crc_passes': 1}
        exact_inventory(a, expected, report, 'extract-a-final')
        exact_inventory(b, expected, report, 'extract-b-final')
        exact_inventory(probe, probe_expected, report, 'probe-final')
        pins(report)
        require(wrapper.identity(installer) == INSTALLER, 'FINAL_INSTALLER_DRIFT')
        require(not run('final-source-clean', ['git', '-C', str(ROOT), 'status', '--porcelain',
                                             '--untracked-files=all']).strip(), 'FINAL_SOURCE_DIRTY')
        report['inputs_unchanged'] = True
        report['checks_passed'] = True
    except Exception as error:
        report['failed_stage'] = report['stage']
        report.update(failure(error))
    finally:
        report['stage'] = 'cleanup'
        try:
            require(all(row['tree_cleanup_complete'] is True for row in report['commands']),
                    'OWNED_PROCESS_CLEANUP')
            if registry_owned:
                registry_cleanup(registry_parents)
                report['iscc_public_registry_config']['cleanup_complete'] = True
            cleanup(work, owned, report)
        except Exception as error:
            report['cleanup'].update(failure(error))
        report['passed'] = report.get('checks_passed') is True and report['cleanup']['complete'] is True
        report['native_tool_qualified'] = report['passed']
        report['finished_utc'] = datetime.datetime.now(datetime.UTC).isoformat()
        report['elapsed_seconds'] = round(time.monotonic() - started, 3)
        require(len(json.dumps(report).encode()) <= 32768, 'REPORT_CAP')
        wrapper.write_json(output / 'summary.json', report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--output', type=Path)
    mode.add_argument('--download-official', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.download_official is not None:
        # Fixed public acquisition worker only, bounded by its parent's existing Job.
        host(os.environ)
        pins()
        path = args.download_official
        expected = Path(os.environ['RUNNER_TEMP']) / 'costflow-native-inno-tool-check/owned/official-innosetup-6.4.0.exe'
        require(path.is_absolute() and path == expected and not path.exists()
                and not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)), 'DOWNLOAD_PATH')
        download(path, time.monotonic() + 60)
        return 0
    report = qualify(args.output)
    print(json.dumps({'passed': report['passed'], 'failure_code': report.get('failure_code'),
                      'cleanup_complete': report['cleanup']['complete']}))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        print(json.dumps({'passed': False, **failure(error)}))
        raise SystemExit(1) from None

"""Public owner input delivery; never reads credentials or grants authority."""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path, PureWindowsPath

SOURCE_SECRET_NAME = 'COSTFLOW_FIXED_SOURCE_READ_TOKEN'
AUTHORITY_FLAGS = ('enabled', 'signing_allowed', 'key_handoff_approved',
    'package_assembly_approved', 'fixed_stage_approved', 'windows_rehearsal_qualified',
    'temporary_root_approved')
PUBLIC_TOOL_ROOT = r'C:\CostFlowPublicTools\inno-6.4.0-666bbba8'


class WiringError(RuntimeError):
    pass


def require(value, code):
    if not value:
        raise WiringError('OWNER_' + code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def decode(raw):
    def pairs(items):
        value = {}
        for key, item in items:
            require(key not in value, 'PROFILE_JSON')
            value[key] = item
        return value
    try:
        return json.loads(raw, object_pairs_hook=pairs,
            parse_constant=lambda _: require(False, 'PROFILE_JSON'))
    except (ValueError, UnicodeError):
        raise WiringError('OWNER_PROFILE_JSON') from None


def ordinary(path):
    require(path.is_file() and not path.is_symlink(), 'FILE')
    require(all(not p.is_symlink() and not getattr(p.stat(), 'st_file_attributes', 0) & 0x400
        for p in (path, *path.parents)), 'FILE_LINK')
    return path


def file_identity(row, path):
    require(type(row['bytes']) is int and row['bytes'] > 0 and
        isinstance(row['sha256'], str) and re.fullmatch('[0-9a-f]{64}', row['sha256']), 'TOOL_IDENTITY_UNCONFIGURED')
    actual = ordinary(path)
    require(actual.stat().st_size == row['bytes'] and sha(actual.read_bytes()) == row['sha256'], 'TOOL_HASH')


def descriptor(raw, path):
    require(isinstance(raw, dict) and set(raw) == {'path', 'bytes', 'sha256'}, 'TOOL_DESCRIPTOR')
    require(type(raw['bytes']) is int and raw['bytes'] > 0 and
        isinstance(raw['sha256'], str) and re.fullmatch('[0-9a-f]{64}', raw['sha256']), 'TOOL_IDENTITY_UNCONFIGURED')
    require(isinstance(raw['path'], str) and '\x00' not in raw['path'], 'TOOL_PATH')
    name = PureWindowsPath(raw['path'])
    require(name.is_absolute() and bool(name.drive) and not name.drive.startswith('\\\\')
        and '..' not in name.parts, 'TOOL_PATH')
    file_identity(raw, path)


def profile_bytes(encoded, expected):
    require(isinstance(encoded, str) and 0 < len(encoded) <= 65536, 'PROFILE_UNCONFIGURED')
    require(isinstance(expected, str) and re.fullmatch('[0-9a-f]{64}', expected), 'PROFILE_HASH_UNCONFIGURED')
    try:
        raw = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise WiringError('OWNER_PROFILE_ENCODING') from None
    require(0 < len(raw) <= 49152 and sha(raw) == expected, 'PROFILE_HASH')
    require(isinstance(decode(raw), dict), 'PROFILE_JSON')
    return raw


def materialize(encoded, expected, runner_temp, source_roots):
    raw = profile_bytes(encoded, expected)
    root = Path(runner_temp)
    require(root.is_absolute() and root.is_dir() and '..' not in root.parts and
        all(not p.is_symlink() and not getattr(p.stat(), 'st_file_attributes', 0) & 0x400
            for p in (root, *root.parents)), 'PROFILE_LOCATION')
    require(all(isinstance(source, Path) and source.is_absolute() and source.is_dir()
        for source in source_roots), 'SOURCE_ROOT_UNCONFIGURED')
    require(all(not root.is_relative_to(source.resolve()) for source in source_roots), 'PROFILE_LOCATION')
    parent = root / 'costflow-derived-approval'
    require(not parent.exists(), 'PROFILE_ALREADY_PRESENT')
    parent.mkdir()
    target = parent / 'profile.json'
    with target.open('xb') as output:
        output.write(raw)
    require(target.read_bytes() == raw, 'PROFILE_COPY')
    return target


def workflow_identity(profile, environ, approved):
    require(isinstance(approved, str) and re.fullmatch('[0-9a-f]{40}', approved), 'WORKFLOW_IDENTITY_UNCONFIGURED')
    stage = profile.get('stage', {})
    require(stage.get('commit') == approved == environ.get('GITHUB_WORKFLOW_SHA')
        == environ.get('GITHUB_SHA') and stage.get('ref') == environ.get('GITHUB_REF'), 'WORKFLOW_IDENTITY')
    require(environ.get('GITHUB_REPOSITORY') == 'justintanghx/CostFlow-Signing'
        and environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch'
        and environ.get('GITHUB_ACTOR') == environ.get('GITHUB_TRIGGERING_ACTOR') == 'justintanghx'
        and environ.get('GITHUB_RUN_ATTEMPT') == '1'
        and environ.get('GITHUB_ACTIONS') == 'true' and environ.get('RUNNER_OS') == 'Windows'
        and environ.get('RUNNER_ENVIRONMENT') == 'github-hosted'
        and re.fullmatch('[1-9][0-9]{0,19}', environ.get('GITHUB_RUN_ID', '')), 'WORKFLOW_HOST')


def public_environment(environ):
    allowed = ('SystemRoot', 'WINDIR', 'SystemDrive', 'PATH', 'COMSPEC', 'TEMP', 'TMP',
        'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'ProgramFiles', 'ProgramFiles(x86)',
        'GITHUB_ACTIONS', 'RUNNER_OS', 'RUNNER_ENVIRONMENT', 'RUNNER_TEMP', 'GITHUB_REPOSITORY',
        'GITHUB_EVENT_NAME', 'GITHUB_ACTOR', 'GITHUB_TRIGGERING_ACTOR', 'GITHUB_RUN_ATTEMPT',
        'GITHUB_RUN_ID', 'GITHUB_REF', 'GITHUB_SHA', 'GITHUB_WORKFLOW_SHA', 'APPROVED_WORKFLOW_SHA')
    return {**{key: environ[key] for key in allowed if key in environ}, 'PYTHONDONTWRITEBYTECODE': '1'}


def time_reserve(started, now=None):
    try:
        start = dt.datetime.fromisoformat(started.replace('Z', '+00:00'))
    except (AttributeError, ValueError):
        raise WiringError('OWNER_JOB_CLOCK') from None
    now = now or dt.datetime.now(dt.UTC)
    require(start.tzinfo is not None and start.utcoffset() == dt.timedelta(0), 'JOB_CLOCK')
    elapsed = (now - start).total_seconds()
    # 22 minutes is unchanged. The 1200-second supervisor envelope includes its
    # existing native cleanup; keep another 60 seconds for final cleanup/upload.
    require(0 <= elapsed <= 60, 'JOB_TIME_RESERVE')


def inventory(lock):
    result = {}
    for row in lock['members']:
        name = row['path']
        require(isinstance(name, str) and name not in result and '\\' not in name
            and not name.startswith('/') and ':' not in name and '\x00' not in name
            and all(part not in ('', '.', '..') for part in name.split('/')), 'MATERIAL_PATH')
        require(type(row['bytes']) is int and row['bytes'] > 0
            and re.fullmatch('[0-9a-f]{64}', row['sha256']), 'MATERIAL_IDENTITY')
        result[name] = (row['bytes'], row['sha256'])
    return result


def stage_material(bundle, expected, size, profile, owner_root, signing_root, tool_root, ledger):
    require(isinstance(expected, str) and re.fullmatch('[0-9a-f]{64}', expected)
        and type(size) is int and size > 0, 'TOOL_MATERIAL_UNCONFIGURED')
    raw = ordinary(bundle).read_bytes()
    require(len(raw) == size and sha(raw) == expected, 'TOOL_MATERIAL_HASH')
    require(bundle.name == 'public-tools.zip'
        and {path.name for path in bundle.parent.iterdir()} == {'public-tools.zip'}, 'TOOL_DELIVERY_INVENTORY')
    root = Path(tool_root)
    require(root.is_absolute() and root != Path(root.anchor) and root.parent != Path(root.anchor)
        and root.parent.parent.is_dir()
        and '..' not in root.parts and
        not root.is_symlink() and (not root.parent.exists() or root.parent.is_dir()) and
        all(not p.is_symlink() and (not p.exists() or not getattr(p.stat(), 'st_file_attributes', 0) & 0x400)
            for p in root.parents) and
        all(not root.is_relative_to(source.resolve()) for source in (owner_root, signing_root)), 'TOOL_ROOT')
    compiler = decode(ordinary(owner_root / 'scripts/cloud_inno_compiler_lock.json').read_bytes())
    extractor = decode(ordinary(owner_root / 'scripts/cloud_inno_extract_windows_lock.json').read_bytes())
    locks = {'compiler': compiler, 'extractor': extractor}
    for filename in ('cloud_inno_compiler_lock.json', 'cloud_inno_extract_windows_lock.json'):
        path = 'scripts/' + filename
        require(sha((owner_root / path).read_bytes()) == profile['implementation']['code'][path], 'LOCK_HASH')
    expected_members = {prefix + '/' + path: identity for prefix, lock in locks.items()
        for path, identity in inventory(lock).items()}
    extractor_pin = profile['assembly']['extractor']
    require(isinstance(extractor_pin, dict) and set(extractor_pin) == {'path', 'bytes', 'sha256'}
        and (extractor_pin['bytes'], extractor_pin['sha256']) == expected_members.get('extractor/innoextract.exe'), 'EXTRACTOR_IDENTITY')
    with zipfile.ZipFile(bundle) as archive:
        files = archive.infolist()
        require(len(files) == len(expected_members) and {row.filename for row in files} == set(expected_members), 'MATERIAL_INVENTORY')
        for row in files:
            require(not row.is_dir() and row.external_attr == 0o100644 << 16
                and row.compress_type == zipfile.ZIP_STORED and not row.flag_bits & 1, 'MATERIAL_LINK')
            amount, digest = expected_members[row.filename]
            require(row.file_size == amount, 'MATERIAL_MEMBER_SIZE')
            require(sha(archive.read(row)) == digest, 'MATERIAL_MEMBER_HASH')
    destinations = {'compiler': Path(profile['assembly']['compiler_root']),
        'extractor': Path(profile['assembly']['extractor']['path']).parent}
    require(all(path.is_absolute() and path.is_relative_to(root) and path != root
        and '..' not in path.parts and not path.exists()
        for path in destinations.values()), 'TOOL_DESTINATION')
    require(not destinations['compiler'].is_relative_to(destinations['extractor'])
        and not destinations['extractor'].is_relative_to(destinations['compiler']), 'TOOL_DESTINATION')
    require(not root.exists(), 'TOOL_ALREADY_PRESENT')
    ca = profile['assembly']['ca']
    ca_target = Path(ca['path'])
    require(ca_target.is_absolute() and ca_target.is_relative_to(root) and not ca_target.exists(), 'CA_DESTINATION')
    ca_source = signing_root / 'scripts/public/costflow_ca.cer'
    require(isinstance(ca, dict) and set(ca) == {'path', 'bytes', 'sha256'}, 'TOOL_DESCRIPTOR')
    file_identity(ca, ca_source)
    require(ca['sha256'] == profile['signer']['root_sha256'], 'CA_IDENTITY')
    require(not any(ca_target.is_relative_to(path) for path in destinations.values()), 'CA_DESTINATION')
    rows = []
    for name, (amount, digest) in sorted(expected_members.items()):
        prefix, relative = name.split('/', 1)
        rows.append({'path': str(destinations[prefix] / relative), 'bytes': amount, 'sha256': digest})
    rows.sort(key=lambda row: row['path'])
    rows.append(ca)
    require(not ledger.exists() and ledger.parent.is_dir(), 'TOOL_LEDGER')
    # The literal manifest is created before writes; failure cleanup removes only
    # these public files after exact hash checks, never recursively deleting roots.
    with ledger.open('xb') as output:
        output.write(json.dumps({'root': str(root), 'files': rows}, sort_keys=True).encode())
    # Create only this one reviewed container level. Never create an ancestor
    # chain or reuse a link/reparse point. The container is not a deletion target.
    if not root.parent.exists():
        root.parent.mkdir()
    require(root.parent.is_dir() and not root.parent.is_symlink()
        and not getattr(root.parent.stat(), 'st_file_attributes', 0) & 0x400, 'TOOL_ROOT')
    root.mkdir()
    with zipfile.ZipFile(bundle) as archive:
        for name in sorted(expected_members):
            prefix, relative = name.split('/', 1)
            target = destinations[prefix] / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as output:
                output.write(archive.read(name))
    ca_target.parent.mkdir(parents=True, exist_ok=True)
    with ca_target.open('xb') as output:
        output.write(ca_source.read_bytes())


def cleanup_material(ledger, tool_root, expected_rows):
    if not ledger.exists():
        return
    value = decode(ordinary(ledger).read_bytes())
    root = Path(tool_root)
    require(root.is_absolute() and root != Path(root.anchor) and '..' not in root.parts
        and value['root'] == str(root), 'CLEANUP_ROOT')
    rows = value['files']
    require(isinstance(rows, list) and 1 <= len(rows) <= 4096
        and rows == expected_rows, 'CLEANUP_MANIFEST')
    directories = {root}
    paths = set()
    # Verify the complete literal deletion list before deleting its first file.
    for row in rows:
        path = Path(row['path'])
        require(path.is_absolute() and path.is_relative_to(root) and path != root
            and '..' not in path.parts and path not in paths, 'CLEANUP_PATH')
        paths.add(path)
        if path.exists():
            file_identity(row, path)
        for directory in path.parents:
            if directory.is_relative_to(root):
                directories.add(directory)
    for path in sorted(paths):
        if path.exists():
            path.unlink()
    for path in sorted(directories, key=lambda p: len(p.parts), reverse=True):
        if path.exists():
            require(path.is_dir() and not path.is_symlink(), 'CLEANUP_DIRECTORY')
            path.rmdir()  # Extra or changed contents refuse cleanup; never recurse.
    ledger.unlink()


def public_inputs(encoded, expected, runner_temp, owner_root, signing_root, environ):
    profile = decode(profile_bytes(encoded, expected))
    root = environ.get('FROZEN_PUBLIC_TOOL_ROOT', '')
    require(root == PUBLIC_TOOL_ROOT, 'FIXED_TOOL_LAYOUT')
    assembly = profile['assembly']
    require(assembly['compiler_root'] == str(Path(root) / 'compiler')
        and assembly['extractor']['path'] == str(Path(root) / 'extractor/innoextract.exe')
        and assembly['ca']['path'] == str(Path(root) / 'ca/costflow_ca.cer'), 'FIXED_TOOL_LAYOUT')
    temp = Path(runner_temp)
    require(temp.is_absolute() and temp.is_dir() and '..' not in temp.parts
        and all(not p.is_symlink() and not getattr(p.stat(), 'st_file_attributes', 0) & 0x400
            for p in (temp, *temp.parents))
        and all(not temp.is_relative_to(source.resolve()) for source in (owner_root, signing_root)), 'TOOL_LEDGER')
    stage_material(Path(environ.get('PUBLIC_TOOL_BUNDLE_PATH', '')),
        environ.get('FROZEN_PUBLIC_TOOL_BUNDLE_SHA256', ''),
        int(environ.get('FROZEN_PUBLIC_TOOL_BUNDLE_BYTES') or 0), profile,
        owner_root, signing_root, root, temp / 'costflow-derived-public-owned.json')


def cleanup_inputs(encoded, expected, runner_temp, owner_root, tool_root):
    ledger = Path(runner_temp) / 'costflow-derived-public-owned.json'
    if not ledger.exists():
        return
    require(tool_root == PUBLIC_TOOL_ROOT, 'FIXED_TOOL_LAYOUT')
    profile = decode(profile_bytes(encoded, expected))
    destinations = {'compiler': Path(profile['assembly']['compiler_root']),
        'extractor': Path(profile['assembly']['extractor']['path']).parent}
    rows = []
    for prefix, filename in (('compiler', 'cloud_inno_compiler_lock.json'),
        ('extractor', 'cloud_inno_extract_windows_lock.json')):
        name = 'scripts/' + filename
        raw = ordinary(owner_root / name).read_bytes()
        require(sha(raw) == profile['implementation']['code'][name], 'LOCK_HASH')
        for relative, (amount, digest) in inventory(decode(raw)).items():
            rows.append({'path': str(destinations[prefix] / relative), 'bytes': amount, 'sha256': digest})
    rows.sort(key=lambda row: row['path'])
    rows.append(profile['assembly']['ca'])
    cleanup_material(ledger, tool_root, rows)


def operational_tools(profile, owner_root):
    locks = []
    for name in ('scripts/cloud_inno_compiler_lock.json', 'scripts/cloud_inno_extract_windows_lock.json'):
        raw = ordinary(owner_root / name).read_bytes()
        require(sha(raw) == profile['implementation']['code'][name], 'LOCK_HASH')
        locks.append(decode(raw))
    compiler, extractor = locks
    # Public byte delivery never grants operational qualification.
    require(compiler.get('ready') is True and compiler.get('enabled') is True
        and extractor.get('ready') is True and extractor.get('enabled') is True
        and extractor.get('windows_qualified') is True, 'OPERATIONAL_TOOL_QUALIFICATION_PENDING')


def validate_inputs(profile_path, expected, owner_root, signing_root, environ):
    raw = ordinary(profile_path).read_bytes()
    require(sha(raw) == expected, 'PROFILE_HASH')
    profile = decode(raw)
    workflow_identity(profile, environ, environ.get('APPROVED_WORKFLOW_SHA', ''))
    require(environ.get('SOURCE_READ_SECRET_NAME') == SOURCE_SECRET_NAME, 'READ_MAPPING_UNCONFIGURED')
    require(all(profile.get(flag) is True for flag in AUTHORITY_FLAGS)
        and profile.get('promotion_allowed') is False and profile.get('pending') == [], 'PROFILE_APPROVAL_PENDING')
    operational_tools(profile, owner_root)
    require(sys.version_info[:3] == (3, 13, 7), 'PYTHON_VERSION')
    tools = profile['verification_tools']
    require(set(tools) == {'python', 'pwsh', 'signtool'}, 'TOOL_SCOPE')
    for row in tools.values():
        path = Path(row['path'])
        require(all(not path.is_relative_to(source.resolve()) for source in (owner_root, signing_root)), 'TOOL_IN_CHECKOUT')
        descriptor(row, path)
    require(Path(tools['python']['path']) == Path(sys.executable)
        and tools['pwsh']['path'] == environ.get('CURRENT_PWSH_PATH'), 'EXECUTABLE_PATH')
    dotnet = shutil.which('dotnet.exe')
    require(dotnet is not None, 'DOTNET_UNCONFIGURED')
    dotnet_path = ordinary(Path(dotnet))
    require(dotnet_path.is_absolute() and all(not dotnet_path.is_relative_to(source.resolve())
        for source in (owner_root, signing_root)), 'DOTNET_PATH')
    result = subprocess.run([dotnet, '--list-runtimes'], env=public_environment(environ),
        stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    require(result.returncode == 0 and len(result.stdout) <= 65536
        and any(line.startswith('Microsoft.NETCore.App 8.0.') for line in result.stdout.decode().splitlines()), 'DOTNET8')
    descriptor(profile['assembly']['extractor'], Path(profile['assembly']['extractor']['path']))
    descriptor(profile['assembly']['ca'], Path(profile['assembly']['ca']['path']))
    time_reserve(environ.get('BATCH_STARTED_UTC', ''))
    return profile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=('public', 'materialize', 'validate', 'time', 'cleanup'))
    parser.add_argument('--owner-root', type=Path)
    parser.add_argument('--signing-root', type=Path)
    args = parser.parse_args()
    try:
        if args.mode == 'public':
            public_inputs(os.environ.get('OWNER_PROFILE_B64', ''), os.environ.get('PROFILE_SHA256', ''),
                os.environ.get('RUNNER_TEMP', ''), args.owner_root, args.signing_root, os.environ)
        elif args.mode == 'materialize':
            materialize(os.environ.get('OWNER_PROFILE_B64', ''), os.environ.get('PROFILE_SHA256', ''),
                os.environ.get('RUNNER_TEMP', ''), (args.owner_root, args.signing_root))
        elif args.mode == 'validate':
            validate_inputs(Path(os.environ.get('RUNNER_TEMP', '')) / 'costflow-derived-approval/profile.json',
                os.environ.get('PROFILE_SHA256', ''), args.owner_root, args.signing_root, os.environ)
        elif args.mode == 'cleanup':
            cleanup_inputs(os.environ.get('OWNER_PROFILE_B64', ''), os.environ.get('PROFILE_SHA256', ''),
                os.environ.get('RUNNER_TEMP', ''),
                args.owner_root, os.environ.get('FROZEN_PUBLIC_TOOL_ROOT', ''))
        else:
            time_reserve(os.environ.get('BATCH_STARTED_UTC', ''))
        print(json.dumps({'operation_completed': True, 'mode': args.mode, 'execution_authorized': False}))
        return 0
    except Exception as error:
        print(json.dumps({'owner_wiring_validated': False,
            'reason_code': str(error) if isinstance(error, WiringError) else 'OWNER_WIRING_OPERATION'}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())

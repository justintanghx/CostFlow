"""Build the existing public distributions into a deterministic owner/QA ZIP.

Reads only existing local material; never downloads, executes or qualifies tools.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LOCK_PINS = {
    'compiler': ('scripts/cloud_inno_compiler_lock.json',
        'c44e4bc9d2993bba84b68fede783b7f6e0a772df9a1811445b6af0f776e9776e'),
    'extractor': ('scripts/cloud_inno_extract_windows_lock.json',
        '5e5ce0cad603feade8b7a3d2eecd0a1fad0c39c24c6be99d66395932cd04f7b5'),
}
MAXIMUM_BYTES = 33554432


class SupplyError(RuntimeError):
    pass


def require(value, code):
    if not value:
        raise SupplyError('PUBLIC_TOOL_' + code)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def ordinary(path, directory=False):
    require(path.is_absolute() and '..' not in path.parts, 'PATH')
    require(path.is_dir() if directory else path.is_file(), 'MISSING')
    for item in (path, *path.parents):
        require(not item.is_symlink()
            and not getattr(item.stat(), 'st_file_attributes', 0) & 0x400, 'LINK')


def decode(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, 'LOCK_JSON')
            result[key] = value
        return result
    try:
        return json.loads(raw, object_pairs_hook=pairs,
            parse_constant=lambda _: require(False, 'LOCK_JSON'))
    except (ValueError, UnicodeError):
        raise SupplyError('PUBLIC_TOOL_LOCK_JSON') from None


def inventory(lock):
    result = {}
    folded = set()
    for row in lock['members']:
        name = row['path']
        require(isinstance(name, str) and name and '\\' not in name
            and ':' not in name and '\x00' not in name
            and all(part not in ('', '.', '..') and not part.endswith(('.', ' '))
                and not re.fullmatch(r'(?i)(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?', part)
                and not any(c in part for c in '<>"|?*') for part in name.split('/')), 'MEMBER_PATH')
        require(name.casefold() not in folded, 'MEMBER_DUPLICATE')
        require(type(row['bytes']) is int and row['bytes'] > 0
            and isinstance(row['sha256'], str) and re.fullmatch('[0-9a-f]{64}', row['sha256']), 'MEMBER_IDENTITY')
        folded.add(name.casefold())
        result[name] = {'bytes': row['bytes'], 'sha256': row['sha256']}
    require(result and sum(row['bytes'] for row in result.values()) <= MAXIMUM_BYTES, 'SIZE')
    return result


def inputs(roots):
    payload = {}
    locks = {}
    for role, (filename, expected) in LOCK_PINS.items():
        path = REPO / filename
        ordinary(path)
        raw = path.read_bytes()
        require(digest(raw) == expected, 'LOCK_HASH')
        lock = decode(raw)
        require(lock['ready'] is False and lock['enabled'] is False
            and lock['signing_allowed'] is False and lock['installer_execution_allowed'] is False,
            'CLOSED_LOCK_SCOPE')
        if role == 'extractor':
            require(lock['windows_qualified'] is False, 'CLOSED_LOCK_SCOPE')
        expected_files = inventory(lock)
        root = roots[role]
        ordinary(root, directory=True)
        found = {}
        for child in root.rglob('*'):
            ordinary(child, directory=child.is_dir())
            if child.is_file():
                found[child.relative_to(root).as_posix()] = child
        require(set(found) == set(expected_files), 'INVENTORY')
        for relative, row in sorted(expected_files.items()):
            path = found[relative]
            require(path.stat().st_size == row['bytes'], 'MEMBER_SIZE')
            raw = path.read_bytes()
            # This checks the new bundle's source bytes while copying them once;
            # it does not repeat the accepted extraction or native qualification.
            require(digest(raw) == row['sha256'], 'MEMBER_HASH')
            payload[role + '/' + relative] = raw
        locks[role] = {'path': filename, 'sha256': expected,
            'files': len(expected_files), 'unpacked_bytes': sum(row['bytes'] for row in expected_files.values()),
            'accepted_native_run_id': lock['provenance']['native_tool_diagnostic']['run_id'],
            'consumer_qualified': False}
    require(sum(map(len, payload.values())) <= MAXIMUM_BYTES, 'SIZE')
    return payload, locks


def build(compiler, extractor, output, receipt):
    roots = {'compiler': compiler, 'extractor': extractor}
    require(output.name == 'public-tools.zip' and output != receipt, 'OUTPUT_NAME')
    for target in (output, receipt):
        ordinary(target.parent, directory=True)
        require(not target.exists() and not target.is_symlink(), 'OUTPUT_EXISTS')
        require(all(not target.is_relative_to(root) for root in (*roots.values(), REPO)), 'OUTPUT_IN_SOURCE')
    require(not list(output.parent.iterdir()) and not receipt.is_relative_to(output.parent), 'DELIVERY_DIRECTORY')
    payload, locks = inputs(roots)
    created = []
    try:
        with output.open('xb') as stream:
            created.append((output, os.fstat(stream.fileno())))
            with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_STORED) as archive:
                for name, raw in sorted(payload.items()):
                    row = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                    row.create_system = 3
                    row.external_attr = 0o100644 << 16
                    row.compress_type = zipfile.ZIP_STORED
                    archive.writestr(row, raw)
        with zipfile.ZipFile(output) as archive:
            require(archive.namelist() == sorted(payload)
                and archive.testzip() is None, 'ZIP_READBACK')
            members = [{'path': name, 'bytes': len(raw), 'sha256': digest(raw)}
                for name, raw in sorted(payload.items())]
            require(all(archive.read(row['path']) == payload[row['path']] for row in members), 'ZIP_READBACK')
        report = {'schema': 'costflow.public_tool_supply.v1',
            'bundle': {'name': output.name, 'bytes': output.stat().st_size, 'sha256': digest(output.read_bytes())},
            'format': 'ZIP_STORED; sorted names; DOS epoch; Unix regular file 0644; no directories',
            'locks': locks, 'members': members, 'ready': False, 'enabled': False,
            'windows_qualified': False, 'signing_allowed': False, 'consumer_qualified': False,
            'existing_native_qualification_repeated': False, 'downloaded': False,
            'executables_run': False, 'profile_rewritten': False}
        with receipt.open('xb') as stream:
            created.append((receipt, os.fstat(stream.fileno())))
            stream.write((json.dumps(report, indent=2) + '\n').encode())
        return report
    except Exception:
        # Only the two files created by this call, with the same file identity.
        for path, identity in reversed(created):
            if path.exists() and (path.stat().st_dev, path.stat().st_ino) == (identity.st_dev, identity.st_ino):
                path.unlink()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('compiler-root', 'extractor-root', 'output', 'receipt'):
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    try:
        result = build(args.compiler_root, args.extractor_root, args.output, args.receipt)
        print(json.dumps({'public_supply_prepared': True, **result['bundle'], 'execution_authorized': False}))
        return 0
    except Exception as error:
        print(json.dumps({'public_supply_prepared': False,
            'reason_code': str(error) if isinstance(error, SupplyError) else 'PUBLIC_TOOL_OPERATION'}))
        return 2


if __name__ == '__main__':
    sys.exit(main())

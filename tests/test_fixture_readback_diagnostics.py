"""Offline predicate audit and corrupted public fixtures; no native execution."""
import ast
import hashlib
import json
import struct
import zipfile
from pathlib import Path

import pytest

from costflow.services import package_content
from scripts import cloud_dev
from scripts import cloud_velopack_fixture as fixture
from scripts import release_226_feed as feed
from scripts import release_signing_preflight as signing
from tests import test_cloud_velopack_fixture as fixture_contracts

ROOT = Path(__file__).resolve().parents[1]
CONTENT_TYPES, RELATIONSHIPS = fixture_contracts.CONTENT_TYPES, fixture_contracts.RELATIONSHIPS


@pytest.fixture
def packaged_fixture(tmp_path):
    return fixture_contracts.packaged_fixture.__wrapped__(tmp_path)


def test_all_reachable_readback_predicates_have_whitelisted_explicit_codes():
    selected = {
        'scripts/cloud_velopack_fixture.py': None,
        'scripts/release_signing_preflight.py': {'_ordinary', '_unique_object', '_json', '_nonfinite_json',
            '_declared_inventory', '_inventory', 'inventory_rows', 'verify_packaged_tree',
            'verify_velopack_setup_bound', '_bound_public_file'},
        'costflow/services/package_content.py': {'_safe_member', 'package_content_digest'},
        'scripts/release_226_feed.py': {'_load_feed', '_validate_asset', '_local_identity', '_require_matching_row'},
        'scripts/cloud_dev.py': {'check_source'},
    }
    counted = 0
    for path, names in selected.items():
        for fn in ast.parse((ROOT/path).read_text()).body:
            if not isinstance(fn, ast.FunctionDef) or (names is not None and fn.name not in names):
                continue
            for call in ast.walk(fn):
                if not isinstance(call, ast.Call):
                    continue
                name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, 'id', '')
                if name == '_require':
                    assert len(call.args) == 3, (path, fn.name, call.lineno)
                    code = call.args[2]
                elif name in {'PreparationError', 'PackageContentError', 'FeedReadbackError', 'SourceBindingError'}:
                    assert len(call.args) == 2, (path, fn.name, call.lineno)
                    code = call.args[1]
                else:
                    continue
                counted += 1
                if isinstance(code, ast.Constant):
                    assert code.value in fixture.FAILURE_CODES, (path, fn.name, code.value)
                else:
                    assert isinstance(code, ast.Name) and code.id == 'code'
                    # Loop-specific codes must come only from literal reviewed tuples.
                    dynamic_codes = {n.value for n in ast.walk(fn) if isinstance(n, ast.Constant)
                        and isinstance(n.value, str) and n.value.startswith(('FIXTURE_', 'FEED_'))}
                    assert dynamic_codes and dynamic_codes <= fixture.FAILURE_CODES
    assert counted > 100


@pytest.mark.parametrize('change,code', [('pin', 'SOURCE_PIN_FORMAT_REJECTED'),
    ('attempt', 'SOURCE_ATTEMPT_REJECTED'), ('identity', 'SOURCE_COMMIT_TREE_DIFFER'),
    ('dirty', 'SOURCE_DIRTY_REJECTED')])
def test_source_binding_failures_keep_specific_codes(monkeypatch, change, code):
    def read_git(_, *args, phase):
        if phase == 'source.commit':
            return '3' * 40 if change == 'identity' else '1' * 40
        if phase == 'source.tree':
            return '2' * 40
        return 'PRIVATE_SENTINEL' if change == 'dirty' else ''
    monkeypatch.setattr(cloud_dev, 'git_preflight', read_git)
    with pytest.raises(cloud_dev.SourceBindingError) as error:
        cloud_dev.check_source('wrong' if change == 'pin' else '1' * 40,
                               '2' * 40, '2' if change == 'attempt' else '1')
    assert fixture.failure_code(error.value) == code


@pytest.mark.parametrize('change,code', [('size', 'INVENTORY_SIZE_REJECTED'),
    ('hash', 'INVENTORY_HASH_REJECTED'), ('descriptor', 'INVENTORY_DESCRIPTOR_REJECTED'),
    ('device', 'INVENTORY_DEVICE_PATH_REJECTED'), ('collision', 'INVENTORY_PATH_COLLISION')])
def test_inventory_rejections_are_specific(change, code):
    rows = [{'path': 'fixture.exe', 'bytes': 1, 'sha256': 'a' * 64}]
    if change == 'size':
        rows[0]['bytes'] = 0
    elif change == 'hash':
        rows[0]['sha256'] = 'PRIVATE_SENTINEL'
    elif change == 'descriptor':
        rows[0]['extra'] = True
    elif change == 'device':
        rows[0]['path'] = 'NUL'
    else:
        rows.append({**rows[0], 'path': 'FIXTURE.EXE'})
    with pytest.raises(signing.PreparationError) as error:
        signing._declared_inventory(rows)
    assert fixture.failure_code(error.value) == code


@pytest.mark.parametrize('change,code', [
    ('id', 'FIXTURE_PACKAGE_ID_REJECTED'), ('version', 'FIXTURE_PACKAGE_VERSION_REJECTED'),
    ('metadata', 'FIXTURE_PACKAGE_METADATA_MISSING'), ('nuspec_cap', 'FIXTURE_PACKAGE_NUSPEC_SIZE_REJECTED'),
    ('types_xml', 'FIXTURE_CONTENT_TYPES_XML_REJECTED'), ('types_root', 'FIXTURE_CONTENT_TYPES_ROOT_REJECTED'),
    ('types_descriptor', 'FIXTURE_CONTENT_TYPES_DESCRIPTOR_REJECTED'),
    ('types_coverage', 'FIXTURE_CONTENT_TYPES_COVERAGE_REJECTED'),
    ('types_value', 'FIXTURE_CONTENT_TYPES_VALUE_REJECTED'),
    ('rels_xml', 'FIXTURE_RELATIONSHIPS_XML_REJECTED'), ('rels_root', 'FIXTURE_RELATIONSHIPS_ROOT_REJECTED'),
    ('rels_target', 'FIXTURE_RELATIONSHIPS_MANIFEST_REJECTED'), ('metadata_cap', 'FIXTURE_METADATA_BYTES_CAP'),
])
def test_metadata_branch_failures_identify_exact_predicate_without_private_text(packaged_fixture, change, code):
    payload, full, portable, setup, generated, _ = packaged_fixture
    with zipfile.ZipFile(full) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    spec = fixture.PACKAGE_ID + '.nuspec'
    if change in {'id', 'version', 'metadata', 'nuspec_cap'}:
        files[spec] = {
            'id': files[spec].replace(b'CostFlowPackagingFixture', b'Other'),
            'version': files[spec].replace(b'0.0.2', b'0.0.3'),
            'metadata': b'<package/>', 'nuspec_cap': b'x' * 65537,
        }[change]
    elif change.startswith('types') or change == 'metadata_cap':
        files['[Content_Types].xml'] = {
            'types_xml': b'PRIVATE_SENTINEL<',
            'types_root': CONTENT_TYPES.replace(b'Types', b'Wrong'),
            'types_descriptor': CONTENT_TYPES.replace(b'Default', b'Other'),
            'types_coverage': CONTENT_TYPES.replace(b'Extension="bin"', b'Extension="missing"'),
            'types_value': CONTENT_TYPES.replace(b'application/octet', b'private-sentinel'),
            'metadata_cap': b'x' * 65537,
        }[change]
    else:
        files['_rels/.rels'] = {'rels_xml': b'PRIVATE_SENTINEL<',
            'rels_root': RELATIONSHIPS.replace(b'Relationships', b'Wrong'),
            'rels_target': RELATIONSHIPS.replace(b'CostFlowPackagingFixture.nuspec', b'Other.nuspec')}[change]
    with zipfile.ZipFile(full, 'w') as archive:
        for name, raw in files.items():
            archive.writestr(name, raw)
    diagnostics = {}
    with pytest.raises(signing.PreparationError) as error:
        fixture.validate_fixture_assets(payload, full, portable, setup, '0.0.2',
            hashlib.sha256(generated['Squirrel.exe']).hexdigest(), diagnostics)
    assert fixture.failure_code(error.value) == code
    assert diagnostics['readback']['check'] != 'complete'
    assert 'PRIVATE_' not in json.dumps(diagnostics)


@pytest.mark.parametrize('field,value,code', [
    ('PackageId', 'wrong', 'FEED_PACKAGE_ID_REJECTED'), ('Version', 'wrong', 'FEED_VERSION_REJECTED'),
    ('Type', 'Installer', 'FEED_TYPE_REJECTED'), ('FileName', '../private', 'FEED_NAME_REJECTED'),
    ('SHA1', 'private', 'FEED_SHA1_FORMAT_REJECTED'), ('SHA256', 'private', 'FEED_SHA256_FORMAT_REJECTED'),
    ('Size', True, 'FEED_SIZE_REJECTED'),
])
def test_feed_field_codes_are_specific(field, value, code):
    row = {'PackageId': 'CostFlow', 'Version': '0.0.1', 'Type': 'Full', 'FileName': 'fixture.nupkg',
           'SHA1': 'a' * 40, 'SHA256': 'b' * 64, 'Size': 1}
    row[field] = value
    with pytest.raises(feed.FeedReadbackError) as error:
        feed._validate_asset(row, label='PRIVATE_SENTINEL')
    assert fixture.failure_code(error.value) == code


@pytest.mark.parametrize('field,code', [('Size', 'FEED_MATCH_SIZE_REJECTED'),
    ('SHA1', 'FEED_MATCH_SHA1_REJECTED'), ('SHA256', 'FEED_MATCH_SHA256_REJECTED')])
def test_feed_byte_bindings_keep_separate_size_sha1_sha256_codes(field, code):
    row = {'Version': '0.0.1', 'Type': 'Full', 'FileName': 'fixture.nupkg',
           'Size': 1, 'SHA1': 'a' * 40, 'SHA256': 'b' * 64}
    local = dict(row)
    local[field] = 2 if field == 'Size' else 'PRIVATE_SENTINEL'
    with pytest.raises(feed.FeedReadbackError) as error:
        feed._require_matching_row([row], version='0.0.1', package_type='Full', local=local)
    assert fixture.failure_code(error.value) == code


@pytest.mark.parametrize('change,code', [('pe', 'VELOPACK_SETUP_PE_HEADER_REJECTED'),
    ('offset', 'VELOPACK_SETUP_OFFSET_REJECTED'), ('length', 'VELOPACK_SETUP_LENGTH_REJECTED'),
    ('bounds', 'VELOPACK_SETUP_BOUNDS_REJECTED')])
def test_setup_each_range_branch_has_own_code(packaged_fixture, change, code):
    _, full, _, setup, _, _ = packaged_fixture
    raw = bytearray(setup.read_bytes())
    if change == 'pe':
        raw[:2] = b'NO'
    elif change == 'offset':
        raw[64:72] = struct.pack('<q', -1)
    elif change == 'length':
        raw[72:80] = struct.pack('<q', -1)
    else:
        raw[64:72] = struct.pack('<q', len(raw) + 1)
    setup.write_bytes(raw)
    with pytest.raises(signing.PreparationError) as error:
        signing.verify_velopack_setup_bound(setup, full)
    assert fixture.failure_code(error.value) == code


@pytest.mark.parametrize('change,code', [('unsafe', 'PACKAGE_PATH_UNSAFE'),
    ('collision', 'PACKAGE_PATH_COLLISION'), ('directory_collision', 'PACKAGE_FILE_DIRECTORY_COLLISION'),
    ('special', 'PACKAGE_ENTRY_SPECIAL'), ('count', 'PACKAGE_MEMBER_COUNT_CAP'),
    ('bytes', 'PACKAGE_UNPACKED_BYTES_CAP')])
def test_shared_zip_safety_codes_survive_fixture_sanitization(tmp_path, monkeypatch, change, code):
    path = tmp_path/'fixture.zip'
    with zipfile.ZipFile(path, 'w') as archive:
        if change == 'special':
            item = zipfile.ZipInfo('private-sentinel')
            item.create_system = 3
            item.external_attr = 0o120777 << 16
            archive.writestr(item, b'target')
        else:
            archive.writestr('../private' if change == 'unsafe' else 'file', b'fixture')
            if change == 'collision':
                archive.writestr('FILE', b'fixture')
            if change == 'directory_collision':
                archive.writestr('file/child', b'fixture')
    if change == 'count':
        monkeypatch.setattr(package_content, 'MAX_FILES', 0)
    if change == 'bytes':
        monkeypatch.setattr(package_content, 'MAX_BYTES', 1)
    with pytest.raises(package_content.PackageContentError) as error:
        package_content.package_content_digest(path)
    assert fixture.failure_code(error.value) == code

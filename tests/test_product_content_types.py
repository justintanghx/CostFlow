"""Locked producer rules plus byte-bound public failure evidence; no CI/key calls."""
import hashlib
import json
import os
import shutil
import struct
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import certifi
import pytest

from scripts import cloud_unsigned_product as product
from scripts import cloud_velopack_fixture as fixture
from scripts import release_signing_preflight as signing
from tests import test_cloud_velopack_fixture as contracts


@pytest.mark.parametrize("name,expected", [
    ("_internal/.gitignore", "gitignore"), ("_internal/.load-order", "load-order"),
    ("_internal/.gitkeep", "gitkeep"), ("_internal/LICENSE", ""),
    ("_internal/tzdata/zoneinfo/Etc/UTC", ""), ("folder.dot/README", ""),
    ("_internal/a.DLL", "dll"), ("_internal/py.typed", "typed"),
    ("_internal/icon@2x.PNG", "png"), ("_internal/..config", "config"),
    ("_internal/.config.JSON", "json"), ("_internal/[Content_Types].xml", "xml"),
    ("_internal/.rels", "rels"), ("_rels/.rels", "rels"),
    ("CostFlow.nuspec", "nuspec"), ("lib/app/sq.version", "version"),
])
def test_locked_dotnet_extension_rules_include_dotfiles_and_omit_extensionless(name, expected):
    assert fixture.locked_vpk_extension(name) == expected


def test_reference_samples_cover_all_85_real_resource_extension_classes():
    report = json.loads((product.ROOT / 'docs/unsigned-product-approval/content-types-corpus-audit-20261003.json').read_text())
    assert report['corpus_rows'] == 5144 and report['unique_extensions'] == 85
    for sample in report['extension_samples'] + report['first_old_rule_mismatches']:
        assert fixture.locked_vpk_extension(sample['path']) == sample['en_us'] == sample['invariant']


def producer_xml(names):
    # The pinned upstream AddContentTypesAndRel lowercases distinct extensions
    # before generating XML/rels, then prepends its own relationships default.
    extensions = sorted({fixture.locked_vpk_extension(name) for name in names if fixture.locked_vpk_extension(name)})
    return (b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        b'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        + b''.join(('<Default Extension="' + ext + '" ContentType="application/octet"/>').encode() for ext in extensions)
        + b'</Types>')


@pytest.fixture
def expanded_product(tmp_path):
    payload, full, portable, setup, generated, portable_files = contracts.packaged_fixture.__wrapped__(tmp_path)
    resources = {
        '_internal/.gitignore': b'', '_internal/.load-order': b'public library load order',
        '_internal/LICENSE': b'public license', '_internal/zoneinfo/Etc/UTC': b'time zone',
        '_internal/icon@2x.PNG': b'icon', '_internal/py.typed': b'',
        '_internal/font.TTF': b'font', '_internal/style.mplstyle': b'style',
        '_internal/[Content_Types].xml': b'ordinary resource bytes',
    }
    for name, raw in resources.items():
        path = payload / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        portable_files['current/' + name] = raw
    with zipfile.ZipFile(full) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    files.update({'lib/app/' + name: raw for name, raw in resources.items()})
    before_metadata = set(files) - {'[Content_Types].xml', '_rels/.rels'}
    files['[Content_Types].xml'] = producer_xml(before_metadata)
    rewrite_archives(full, portable, setup, files, portable_files)
    return payload, full, portable, setup, generated, files, portable_files


def rewrite_archives(full, portable, setup, files, portable_files):
    for path, members in ((full, files), (portable, portable_files)):
        with zipfile.ZipFile(path, 'w') as archive:
            for name, raw in members.items():
                archive.writestr(name, raw)
    prefix = b'MZ' + b'SYNTHETIC HEADER'.ljust(62, b'\0')
    header = struct.pack('<qq', 128, full.stat().st_size) + signing.VELOPACK_BUNDLE_MARKER
    setup.write_bytes(prefix + header + b'\0' * 16 + full.read_bytes())


def readback(expanded, diagnostics, metadata_output):
    return fixture.validate_fixture_assets(*expanded[:4], '0.0.2',
        hashlib.sha256(expanded[4]['Squirrel.exe']).hexdigest(), diagnostics, metadata_output=metadata_output)


def test_resource_names_use_real_producer_rules_and_every_member_remains_bound(expanded_product, tmp_path):
    metadata_output = tmp_path / 'package-metadata'
    metadata_output.mkdir()
    diagnostics = {}
    result = readback(expanded_product, diagnostics, metadata_output)
    assert result['full']['packaged_tree_matches'] and result['portable']['packaged_tree_matches']
    assert result['setup']['embedded_package_matches']
    assert diagnostics['readback']['content_types_difference']['missing_count'] == 0
    assert (metadata_output / '[Content_Types].xml').read_bytes() == expanded_product[5]['[Content_Types].xml']
    # This corpus reproduces the previous pathlib predicate's false rejection.
    old_extensions = {Path(name).suffix[1:].lower() for name in expanded_product[5]
                      if name.startswith('lib/app/') and Path(name).suffix} | {'nuspec', 'rels'}
    assert 'gitignore' not in old_extensions and 'load-order' not in old_extensions


@pytest.mark.parametrize('change', ['missing', 'extra', 'duplicate', 'uppercase_descriptor', 'override', 'wrong_mime'])
def test_metadata_ambiguity_and_wrong_declared_rules_still_fail(expanded_product, tmp_path, change):
    payload, full, portable, setup, _, files, portable_files = expanded_product
    raw = files['[Content_Types].xml']
    descriptor = b'<Default Extension="gitignore" ContentType="application/octet"/>'
    if change == 'missing':
        raw = raw.replace(descriptor, b'')
    elif change == 'extra':
        raw = raw.replace(b'</Types>', b'<Default Extension="unexpected" ContentType="application/octet"/></Types>')
    elif change == 'duplicate':
        raw = raw.replace(b'</Types>', descriptor + b'</Types>')
    elif change == 'uppercase_descriptor':
        raw = raw.replace(b'Extension="png"', b'Extension="PNG"')
    elif change == 'override':
        raw = raw.replace(b'</Types>', b'<Override PartName="/lib/app/Fixture.exe" ContentType="application/octet"/></Types>')
    elif change == 'wrong_mime':
        raw = raw.replace(b'application/octet', b'application/unexpected', 1)
    files['[Content_Types].xml'] = raw
    rewrite_archives(full, portable, setup, files, portable_files)
    metadata_output = tmp_path / 'package-metadata'
    metadata_output.mkdir()
    diagnostics = {}
    with pytest.raises(signing.PreparationError) as error:
        readback(expanded_product, diagnostics, metadata_output)
    assert error.value.code == {'override': 'FIXTURE_CONTENT_TYPES_DESCRIPTOR_REJECTED',
        'wrong_mime': 'FIXTURE_CONTENT_TYPES_VALUE_REJECTED'}.get(change, 'FIXTURE_CONTENT_TYPES_COVERAGE_REJECTED')
    result = product.failure_result(error.value, diagnostics)
    transport = product.make_failure_transport(tmp_path, result, diagnostics)
    assert transport['bytes'] <= product.LIMITS['failure_receipt_bytes']
    assert transport['all_members_reopened']
    with zipfile.ZipFile(tmp_path / 'failure.zip') as archive:
        assert archive.read('[Content_Types].xml') == raw
        assert json.loads(archive.read('failure.json')) == result
    if change == 'missing':
        difference = result['readback_diagnostic']['content_types_difference']
        assert difference['missing'] == [{'extension': 'gitignore'}]
        assert difference['first_missing_members'][0]['relative_path'] == 'lib/app/_internal/.gitignore'
        assert difference['first_missing_members'][0]['actual_bytes'] == 0
        assert difference['first_missing_members'][0]['reason'] == 'missing_content_type'


@pytest.fixture
def rels_product(expanded_product):
    payload, full, portable, setup, _, files, portable_files = expanded_product
    name = '_internal/ordinary.rels'
    (payload / name).write_bytes(b'public rels resource')
    files['lib/app/' + name] = b'public rels resource'
    portable_files['current/' + name] = b'public rels resource'
    files['[Content_Types].xml'] = producer_xml(set(files) - {'[Content_Types].xml', '_rels/.rels'})
    rewrite_archives(full, portable, setup, files, portable_files)
    return expanded_product


def test_exact_locked_producer_rels_pair_preserves_full_portable_and_embedded_bytes(rels_product, tmp_path):
    before = [path.read_bytes() for path in rels_product[1:4]]
    metadata = tmp_path / 'metadata'
    metadata.mkdir()
    diagnostics = {}
    result = readback(rels_product, diagnostics, metadata)
    assert result['full']['packaged_tree_matches'] and result['portable']['packaged_tree_matches']
    assert result['setup']['embedded_package_matches']
    assert [path.read_bytes() for path in rels_product[1:4]] == before
    difference = diagnostics['readback']['content_types_difference']
    assert difference['duplicate_count'] == 1
    assert difference['locked_producer_rels_pair_accepted'] is True
    assert (metadata / '[Content_Types].xml').read_bytes() == rels_product[5]['[Content_Types].xml']


@pytest.mark.parametrize('change', ['third_rels', 'two_relationships', 'two_octet', 'wrong_mime',
    'reversed', 'not_first', 'other_duplicate', 'missing', 'extra', 'uppercase', 'single_rels', 'override'])
def test_rels_compatibility_rejects_every_other_combination(rels_product, tmp_path, change):
    _, full, portable, setup, _, files, portable_files = rels_product
    relationship = b'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    generic = b'<Default Extension="rels" ContentType="application/octet"/>'
    ordinary = b'<Default Extension="gitignore" ContentType="application/octet"/>'
    raw = files['[Content_Types].xml']
    if change == 'third_rels':
        raw = raw.replace(b'</Types>', generic + b'</Types>')
    elif change == 'two_relationships':
        raw = raw.replace(generic, relationship)
    elif change == 'two_octet':
        raw = raw.replace(relationship, generic)
    elif change == 'wrong_mime':
        raw = raw.replace(generic, generic.replace(b'application/octet', b'text/plain'))
    elif change == 'reversed':
        raw = raw.replace(relationship, b'REPLACEMENT').replace(generic, relationship).replace(b'REPLACEMENT', generic)
    elif change == 'not_first':
        raw = raw.replace(ordinary, b'').replace(relationship, ordinary + relationship)
    elif change == 'other_duplicate':
        raw = raw.replace(b'</Types>', ordinary + b'</Types>')
    elif change == 'missing':
        raw = raw.replace(ordinary, b'')
    elif change == 'extra':
        raw = raw.replace(b'</Types>', b'<Default Extension="unknown" ContentType="application/octet"/></Types>')
    elif change == 'uppercase':
        raw = raw.replace(b'Extension="rels"', b'Extension="RELS"')
    elif change == 'single_rels':
        raw = raw.replace(generic, b'')
    else:
        raw = raw.replace(b'</Types>', b'<Override PartName="/lib/app/a.rels" ContentType="application/octet"/></Types>')
    files['[Content_Types].xml'] = raw
    rewrite_archives(full, portable, setup, files, portable_files)
    metadata = tmp_path / 'metadata'
    metadata.mkdir()
    with pytest.raises(signing.PreparationError):
        readback(rels_product, {}, metadata)


def test_exact_rels_pair_without_payload_rels_is_rejected(expanded_product, tmp_path):
    _, full, portable, setup, _, files, portable_files = expanded_product
    files['[Content_Types].xml'] = files['[Content_Types].xml'].replace(b'</Types>',
        b'<Default Extension="rels" ContentType="application/octet"/></Types>')
    rewrite_archives(full, portable, setup, files, portable_files)
    metadata = tmp_path / 'metadata'
    metadata.mkdir()
    with pytest.raises(signing.PreparationError, match='Content type extensions differ'):
        readback(expanded_product, {}, metadata)


def test_exact_retained_windows_xml_passes_with_all_60_extensions_and_bound_members(tmp_path):
    payload, full, portable, setup, generated, portable_files = contracts.packaged_fixture.__wrapped__(tmp_path)
    with zipfile.ZipFile(full) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    # Match the retained Windows extension corpus, using public synthetic bytes.
    (payload / '_internal/data.bin').rename(payload / '_internal/data.dll')
    files['lib/app/_internal/data.dll'] = files.pop('lib/app/_internal/data.bin')
    portable_files['current/_internal/data.dll'] = portable_files.pop('current/_internal/data.bin')
    raw = (product.ROOT / 'docs/unsigned-product-approval/run-37152993809.Content_Types.xml').read_bytes()
    extensions = {row.get('Extension') for row in ET.fromstring(raw)}
    assert len(extensions) == 60 and len(list(ET.fromstring(raw))) == 61
    for extension in sorted(extensions):
        name = '_internal/certifi/cacert.pem' if extension == 'pem' else '_internal/public.' + extension
        content = ('public synthetic resource ' + extension).encode()
        if extension == 'pem':
            content = Path(certifi.where()).read_bytes()
        (payload / name).parent.mkdir(parents=True, exist_ok=True)
        (payload / name).write_bytes(content)
        files['lib/app/' + name] = content
        portable_files['current/' + name] = content
    files['[Content_Types].xml'] = raw
    rewrite_archives(full, portable, setup, files, portable_files)
    expanded = payload, full, portable, setup, generated, files, portable_files
    metadata = tmp_path / 'metadata'
    metadata.mkdir()
    diagnostics = {}
    result = readback(expanded, diagnostics, metadata)
    assert result['full']['packaged_tree_matches'] and result['setup']['embedded_package_matches']
    assert result['portable']['packaged_tree_matches']
    assert (metadata / '[Content_Types].xml').read_bytes() == raw
    assert diagnostics['readback']['content_types_difference']['locked_producer_rels_pair_accepted']


@pytest.mark.parametrize('drift', ['full_payload', 'portable_payload', 'stale_setup', 'traversal', 'collision'])
def test_rels_pair_does_not_bypass_package_and_embedded_safety(rels_product, tmp_path, drift):
    _, full, portable, setup, _, files, portable_files = rels_product
    old_setup = setup.read_bytes()
    if drift in {'full_payload', 'stale_setup'}:
        files['lib/app/_internal/ordinary.rels'] = b'changed payload'
    elif drift == 'portable_payload':
        portable_files['current/_internal/ordinary.rels'] = b'changed payload'
    elif drift == 'traversal':
        files['lib/app/../outside.rels'] = b'unsafe'
    else:
        files['lib/app/_internal/ORDINARY.rels'] = b'case collision'
    rewrite_archives(full, portable, setup, files, portable_files)
    if drift == 'stale_setup':
        setup.write_bytes(old_setup)
    metadata = tmp_path / 'metadata'
    metadata.mkdir()
    with pytest.raises((signing.PreparationError, ValueError)):
        readback(rels_product, {}, metadata)


def test_locked_actual_nuget_and_velopack_consumers_read_retained_xml(tmp_path):
    archive_path = os.environ.get('COSTFLOW_VPK_ARCHIVE')
    if not archive_path or not shutil.which('pwsh'):
        pytest.skip('Explicit already-downloaded locked vpk archive and PowerShell required; never download in tests')
    lock = json.loads((product.ROOT / fixture.LOCK_NAME).read_text())
    raw_archive = Path(archive_path).read_bytes()
    assert len(raw_archive) == lock['package']['bytes']
    assert hashlib.sha256(raw_archive).hexdigest() == lock['package']['sha256']
    with zipfile.ZipFile(archive_path) as archive:
        for name in ['NuGet.Common', 'NuGet.Versioning', 'NuGet.Frameworks', 'NuGet.Packaging', 'Velopack']:
            (tmp_path / (name + '.dll')).write_bytes(archive.read('tools/net8.0/any/' + name + '.dll'))
    raw_xml = (product.ROOT / 'docs/unsigned-product-approval/run-37152993809.Content_Types.xml').read_bytes()
    for label, metadata in [('actual', raw_xml), ('unexpected', raw_xml.replace(
            b'Extension="rels" ContentType="application/octet"', b'Extension="exe" ContentType="application/octet"'))]:
        with zipfile.ZipFile(tmp_path / (label + '.nupkg'), 'w') as archive:
            archive.writestr('[Content_Types].xml', metadata)
            archive.writestr('CostFlow.nuspec', '<package><metadata><id>CostFlow</id><version>2.4.7-rc.1</version>'
                '<authors>CostFlow</authors><description>Public offline sample</description>'
                '<mainExe>CostFlow.exe</mainExe><os>win</os><rid>win-x64</rid></metadata></package>')
            archive.writestr('lib/app/_internal/ordinary.rels', b'public rels resource')
    command = r'''
param([string]$Directory)
$ErrorActionPreference='Stop'
foreach($name in 'NuGet.Common','NuGet.Versioning','NuGet.Frameworks','NuGet.Packaging','Velopack') {
    $null=[Reflection.Assembly]::LoadFrom((Join-Path $Directory ($name+'.dll')))
}
$cases=@()
foreach($label in 'actual','unexpected') {
    $path=Join-Path $Directory ($label+'.nupkg')
    $n=[NuGet.Packaging.PackageArchiveReader]::new($path)
    try {
        $stream=$n.GetStream('lib/app/_internal/ordinary.rels');$ms=[IO.MemoryStream]::new()
        try {$stream.CopyTo($ms);$hash=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($ms.ToArray())).ToLowerInvariant()}
        finally {$stream.Dispose();$ms.Dispose()}
        $id=$n.NuspecReader.GetId();$version=$n.NuspecReader.GetVersion().ToNormalizedString()
    } finally {$n.Dispose()}
    $v=[Velopack.NuGet.ZipPackage]::new($path,$false)
    $cases+=@{case=$label;nuget_id=$id;nuget_version=$version;rels_sha256=$hash;
        velopack_id=$v.Id;velopack_version=$v.Version.ToString();files=@($v.Files|ForEach-Object {$_.Path})}
}
ConvertTo-Json -InputObject $cases -Depth 5 -Compress
'''
    script = tmp_path / 'read-consumers.ps1'
    script.write_text(command)
    result = subprocess.run(['pwsh', '-NoProfile', '-File', str(script), str(tmp_path)],
        capture_output=True, text=True, timeout=30, check=True)
    cases = json.loads(result.stdout)
    assert [row['case'] for row in cases] == ['actual', 'unexpected']
    for row in cases:
        assert row['nuget_id'] == row['velopack_id'] == 'CostFlow'
        assert row['nuget_version'] == row['velopack_version'] == '2.4.7-rc.1'
        assert row['rels_sha256'] == hashlib.sha256(b'public rels resource').hexdigest()
        assert row['files'] == ['lib/app/_internal/ordinary.rels']
    # Consumers ignore the content-type table; their acceptance is deliberately
    # insufficient to accept arbitrary duplicates in our package validator.


def test_public_xml_retained_even_when_later_member_identity_fails(expanded_product, tmp_path):
    expanded_product[5]['lib/app/unexpected.txt'] = b'public extra bytes'
    rewrite_archives(expanded_product[1], expanded_product[2], expanded_product[3],
                     expanded_product[5], expanded_product[6])
    metadata_output = tmp_path / 'package-metadata'
    metadata_output.mkdir()
    diagnostics = {}
    with pytest.raises(signing.PreparationError, match='coverage'):
        readback(expanded_product, diagnostics, metadata_output)
    assert (metadata_output / '[Content_Types].xml').exists()


@pytest.mark.parametrize('change', ['altered_xml', 'extra_host_file', 'cap', 'exception_text'])
def test_failure_transport_binds_only_public_xml_and_fixed_fields(tmp_path, monkeypatch, change):
    directory = tmp_path / 'package-metadata'
    directory.mkdir()
    raw = contracts.CONTENT_TYPES
    path = directory / '[Content_Types].xml'
    path.write_bytes(raw)
    diagnostics = {'readback': {'check': 'content-types', 'content_types_metadata': {
        'path': '[Content_Types].xml', 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}},
        'commands': {'pack': {'exit_code': 0, 'log_bytes': 1}}, 'raw_exception': 'PRIVATE_SENTINEL'}
    error = RuntimeError('PRIVATE_SENTINEL')
    result = product.failure_result(error, diagnostics)
    assert 'PRIVATE_' not in json.dumps(result)
    if change == 'altered_xml':
        path.write_bytes(raw + b'altered')
    elif change == 'cap':
        monkeypatch.setitem(product.LIMITS, 'failure_receipt_bytes', 1)
    elif change == 'extra_host_file':
        (tmp_path / 'private.txt').write_text('PRIVATE_SENTINEL')
    if change in {'altered_xml', 'cap'}:
        with pytest.raises(product.ProductError):
            product.make_failure_transport(tmp_path, result, diagnostics)
    else:
        transport = product.make_failure_transport(tmp_path, result, diagnostics)
        assert transport['members'] == ['[Content_Types].xml', 'failure.json']


def test_inventory_size_failure_keeps_actual_size_without_stringifying_private_input():
    for size, expected in ((0, 0), (-1, -1), ('PRIVATE_SENTINEL', None), (True, None)):
        with pytest.raises(signing.PreparationError) as error:
            signing._declared_inventory([{'path': 'resource.dll', 'bytes': size, 'sha256': 'a' * 64}])
        result = product.failure_result(error.value)
        assert result['inventory_diagnostic']['actual_bytes'] == expected
        assert 'PRIVATE_' not in json.dumps(result)


def test_real_main_failure_path_uploads_measured_xml_and_receipt(tmp_path, monkeypatch):
    output = tmp_path / 'fresh-output'
    approval = tmp_path / 'approval.json'
    approval.write_text('{}')
    monkeypatch.setattr(product, 'verify_packet', lambda *_: None)
    def packaging(_, build, destination, diagnostics):
        directory = destination / 'package-metadata'
        directory.mkdir()
        raw = contracts.CONTENT_TYPES
        (directory / '[Content_Types].xml').write_bytes(raw)
        diagnostics.update(readback={'check': 'content-types', 'content_types_metadata': {
            'path': '[Content_Types].xml', 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}})
        raise signing.PreparationError('PRIVATE_SENTINEL', 'FIXTURE_CONTENT_TYPES_COVERAGE_REJECTED')
    monkeypatch.setattr(product, 'package_product', packaging)
    assert product.main(['--approval', str(approval), '--approval-sha256', hashlib.sha256(b'{}').hexdigest(),
        '--build', str(tmp_path / 'build'), '--output', str(output)]) == 1
    with zipfile.ZipFile(output / 'failure.zip') as archive:
        assert archive.read('[Content_Types].xml') == contracts.CONTENT_TYPES
        receipt = json.loads(archive.read('failure.json'))
        assert receipt['failure_code'] == 'FIXTURE_CONTENT_TYPES_COVERAGE_REJECTED'
        assert not receipt['real_signing_qualified']
        assert 'PRIVATE_' not in json.dumps(receipt)


def test_dotfile_rule_change_keeps_full_member_hash_and_crc_checks(expanded_product, tmp_path):
    files = expanded_product[5]
    files['lib/app/_internal/icon@2x.PNG'] = b'ICON'
    rewrite_archives(expanded_product[1], expanded_product[2], expanded_product[3], files, expanded_product[6])
    directory = tmp_path / 'package-metadata'
    directory.mkdir()
    with pytest.raises(signing.PreparationError) as error:
        readback(expanded_product, {}, directory)
    assert error.value.code == 'PACKAGED_MEMBER_BYTES'
    raw = expanded_product[1].read_bytes()
    token = b'public library load order'
    assert token in raw
    expanded_product[1].write_bytes(raw.replace(token, b'Public library load order', 1))
    with pytest.raises(zipfile.BadZipFile):
        readback(expanded_product, {}, directory)

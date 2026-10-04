"""Public archived writer samples and synthetic inputs; never execute/sign inputs or import keys."""
import argparse
import ast
import copy
import json
import os
import stat
import struct
import subprocess
import types
import zipfile
from pathlib import Path

import pytest
import yaml

from scripts import cloud_signing_input_inspection as consumer
from scripts import release_signing_preflight as gate


def frozen_shared_gate():
    """Execute public frozen definitions only, never CLI/signing/build operations."""
    name = "scripts/release_signing_preflight.py"
    raw = subprocess.check_output(['git', 'show', consumer.SOURCE['commit'] + ':' + name], cwd=consumer.ROOT)
    module = types.ModuleType('costflow_frozen_producer_gate')
    module.__file__ = str(consumer.ROOT / name)
    exec(compile(raw, '<frozen-producer-shared-gate>', 'exec'), module.__dict__)
    return module


def test_complete_actual_producer_shared_dependency_closure_is_aligned():
    def definitions(raw):
        return {n.name: n for n in ast.parse(raw).body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    frozen_raw = subprocess.check_output(['git', 'show', consumer.SOURCE['commit'] + ':scripts/release_signing_preflight.py'], cwd=consumer.ROOT)
    frozen, current = definitions(frozen_raw), definitions(Path(gate.__file__).read_bytes())
    def constants(raw):
        return [ast.dump(n, include_attributes=False) for n in ast.parse(raw).body if isinstance(n, ast.Assign)]
    assert constants(frozen_raw) == constants(Path(gate.__file__).read_bytes())
    roots = {'inventory_rows', '_inventory', '_sha256', '_ordinary', '_declared_inventory',
             'check_policy', 'verify_source_archive', 'verify_packaged_tree', '_json', '_unique_object', '_nonfinite_json'}
    closure = set()
    pending = list(roots)
    while pending:
        name = pending.pop()
        if name in closure:
            continue
        closure.add(name)
        pending.extend(n.func.id for n in ast.walk(frozen[name]) if isinstance(n, ast.Call)
                       and isinstance(n.func, ast.Name) and n.func.id in frozen and n.func.id not in closure)
    assert {'_inventory_diagnostic', '_inventory_size_error', '_inventory_path_reason', '_require', '_hex',
            '_same', 'PreparationError'} <= closure
    for name in closure:
        node = copy.deepcopy(current[name])
        if name == 'verify_packaged_tree':
            removed = 0
            for nested in ast.walk(node):
                if isinstance(nested, ast.Set):
                    before = len(nested.elts)
                    nested.elts = [n for n in nested.elts if not isinstance(n, ast.Constant) or n.value != 'transport']
                    removed += before - len(nested.elts)
                if isinstance(nested, ast.Dict):
                    pairs = [(k, v) for k, v in zip(nested.keys, nested.values, strict=True)
                             if not isinstance(k, ast.Constant) or k.value != 'transport']
                    if len(pairs) != len(nested.keys):
                        removed += len(nested.keys) - len(pairs)
                        nested.keys, nested.values = map(list, zip(*pairs, strict=True))
            assert removed == 2
        assert ast.dump(node, include_attributes=False) == ast.dump(frozen[name], include_attributes=False), name
    package = 'costflow/services/package_content.py'
    source_bytes = subprocess.check_output(['git', 'show', consumer.SOURCE['commit'] + ':' + package], cwd=consumer.ROOT)
    assert source_bytes == (consumer.ROOT / package).read_bytes()
    assert consumer.LIMITS['experiment_bytes'] == frozen_shared_gate().MAX_JSON == 4194304


def test_sealed_dependency_audit_and_native_sdk_success_have_exact_public_origins():
    public = consumer.ROOT / 'docs/signing-owner-approval'
    audit = json.loads((public / 'v5-input-consumer-dependency-alignment-20261004.json').read_bytes())
    assert audit['producer_source'] == consumer.SOURCE and audit['shared_closure_count'] == 20
    assert audit['shared_global_assignments_ast_equal'] and audit['computed_policy_equals_consumer']
    assert audit['computed_producer_policy'] == json.loads((consumer.ROOT / 'scripts/cloud_signing_policy.json').read_bytes())
    for name, identity in audit['module_identities'].items():
        # This immutable audit describes the already-qualified v5 source. The
        # current signing adapter may extend other entry points; its retained
        # shared dependency closure is compared above, without rewriting v5.
        raw = subprocess.check_output(['git', 'show',
            'd32fc2f3047186a798e19dd55917cd991d84b211:' + name], cwd=consumer.ROOT)
        assert identity['consumer_sha256'] == consumer.digest(raw)
    saved = json.loads((public / 'run-37174955746.sdk-observation.json').read_bytes())
    assert saved['native_sdk_measurement_passed'] is True and saved['native_input_passed'] is False
    origin = saved['origin']
    for key in ('outcome', 'receipt', 'log_observations'):
        assert gate._sha256(public / origin[key + '_file']) == origin[key + '_sha256']
    assert saved['observer_sha256'] == gate._sha256(consumer.ROOT / saved['observer_file'])
    bundle = json.loads((public / origin['receipt_file']).read_bytes())
    assert saved['sdk_stage'] == bundle['sdk'] and bundle['input']['passed'] is False
    assert saved['canonical_public_stage_sha256'] == consumer.digest(consumer.encoded(bundle['sdk']))
    consumer.verify_sdk(saved['sdk_stage']['tool'])
    assert not any(saved['qualification'].values()) and saved['tool_or_input_executed'] is False


def unsigned_pe():
    raw = bytearray(512)
    raw[:2] = b"MZ"
    struct.pack_into("<I", raw, 60, 64)
    raw[64:68] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", raw, 68, 0x8664, 1, 0, 0, 0, 240, 2)
    struct.pack_into("<H", raw, 88, 0x20B)
    struct.pack_into("<I", raw, 88 + 108, 16)
    return bytes(raw)


@pytest.fixture
def archive(tmp_path, monkeypatch):
    policy = json.loads((consumer.ROOT / "scripts/cloud_signing_policy.json").read_text())
    source = tmp_path / "fixture-source.zip"
    with zipfile.ZipFile(source, "w") as z:
        z.comment = consumer.SOURCE["commit"].encode()
        for name in (".python-version", "costflow/__init__.py", "CostFlow.spec",
                     "scripts/cloud_dev.py", "requirements/cloud-locks.json"):
            z.writestr(name, subprocess.check_output(["git", "show", consumer.SOURCE["commit"] + ":" + name], cwd=consumer.ROOT))
    payload = {"CostFlow.exe": unsigned_pe(), "_internal/_baked_version.txt": b"2.4.7-rc.1\n", "data.bin": b"public synthetic fixture"}
    rows = [{"path": name, "bytes": len(raw), "sha256": consumer.digest(raw)} for name, raw in sorted(payload.items())]
    main = next(r for r in rows if r["path"] == "CostFlow.exe")
    selftest = b"Synthetic retained test\nSELFTEST_OK\n"
    build = {"repository": gate.REPOSITORY, "event": "push", "workflow_commit": consumer.PRODUCER["workflow_commit"],
             "actor": "justintanghx", "run_id": str(consumer.PRODUCER["run_id"]), "run_attempt": 1,
             "python": "3.13.7", "pyinstaller": "6.11.1", "image_os": "synthetic", "image_version": "synthetic"}
    experiment = {"schema": "costflow.unsigned_product_result.v1", "passed": True, "source": consumer.SOURCE,
                  "version": "2.4.7-rc.1", "product_code_used": True, "self_test_executed": True,
                  "build": build, "payload": rows}
    experiment.update({k: False for k in ("release_qualified", "signed_qualified", "real_signing_qualified", "product_acceptance_qualified",
                                         "inno_full_setup_qualified", "installer_executed", "trust_store_changed", "key_operations_performed",
                                         "signing_allowed", "signing_intake_eligible", "production_changed")})
    identity = {"head": consumer.SOURCE["commit"], "tree": consumer.SOURCE["tree"], "dirty": False,
                "release_qualified": False, "command": "build-unsigned", "platform": "win32", "python": "3.13.7"}
    unsigned = {"schema": "costflow.unsigned_build.v1", "source": consumer.SOURCE, "release_qualified": False,
                "executable": {"name": "CostFlow.exe", "bytes": main["bytes"], "sha256": main["sha256"]},
                "self_test_sha256": consumer.digest(selftest)}
    members = {"payload/" + name: raw for name, raw in payload.items()}
    members.update({"source.zip": source.read_bytes(), "experiment.json": consumer.encoded(experiment),
                    "policy.json": consumer.encoded(policy), "evidence/identity.json": consumer.encoded(identity),
                    "evidence/unsigned-build.json": consumer.encoded(unsigned), "evidence/self-test.txt": selftest,
                    "package-metadata/[Content_Types].xml": b"<Types />"})
    outer = tmp_path / "fixture-outer.zip"

    def reframe(new_members=None):
        if new_members is not None:
            members.clear()
            members.update(new_members)
        inner = tmp_path / "fixture-inner.zip"
        with zipfile.ZipFile(inner, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for name, raw in members.items():
                z.writestr(name, raw)
        with zipfile.ZipFile(outer, "w", compression=zipfile.ZIP_STORED) as z:
            z.write(inner, "unsigned-product.zip")
        monkeypatch.setitem(consumer.ARTIFACT, "bytes", outer.stat().st_size)
        monkeypatch.setitem(consumer.ARTIFACT, "sha256", gate._sha256(outer))
        monkeypatch.setitem(consumer.TRANSPORT, "bytes", inner.stat().st_size)
        monkeypatch.setitem(consumer.TRANSPORT, "sha256", gate._sha256(inner))
        monkeypatch.setitem(consumer.TRANSPORT, "members", len(members))
    reframe()
    return outer, tmp_path / "fresh-scratch", policy, members, reframe


def test_actual_shared_zip_checker_and_deterministic_internal_manifest(archive, monkeypatch):
    called = []
    original = gate.verify_packaged_tree
    def verify(*args, **kwargs):
        called.append(True)
        return original(*args, **kwargs)
    monkeypatch.setattr(gate, "verify_packaged_tree", verify)
    a = consumer.inspect_archive(*archive[:3])
    b = consumer.inspect_archive(archive[0], archive[1].with_name("second-scratch"), archive[2])
    assert called == [True, True]
    assert consumer.encoded(a[0]) == consumer.encoded(b[0])
    assert a[0]["schema"] == "costflow.internal_test_signing_input.v1"
    assert a[0]["sign_targets"] == ["CostFlow.exe"] and not any(a[0]["qualification"].values())
    assert a[1]["pe"]["certificate_table_absent"] is True


@pytest.mark.parametrize('case', ['valid', 'wrong-empty-hash', 'length-mismatch', 'content-mismatch',
    'empty.exe', 'empty.dll', 'empty.pyd', 'empty.sys', 'empty-xml'])
def test_empty_resources_require_exact_inventory_and_all_packaged_bytes(archive, case):
    outer, scratch, policy, members, reframe = archive
    name = case if case.startswith('empty.') else 'nested/empty.txt'
    raw = b''
    if case == 'empty-xml':
        members['package-metadata/[Content_Types].xml'] = b''
    else:
        members['payload/' + name] = raw
        value = json.loads(members['experiment.json'])
        value['payload'].append({'path': name, 'bytes': 1 if case in {'length-mismatch', 'content-mismatch'} else 0,
                                'sha256': consumer.digest(b'x') if case != 'valid' else consumer.digest(raw)})
        if case == 'content-mismatch':
            members['payload/' + name] = b'y'
        members['experiment.json'] = consumer.encoded(value)
    reframe()
    if case == 'valid':
        manifest, _ = consumer.inspect_archive(outer, scratch, policy)
        assert {'path': name, 'bytes': 0, 'sha256': consumer.digest(b'')} in manifest['files']
        assert not any(manifest['qualification'].values())
    else:
        with pytest.raises(gate.PreparationError) as rejected:
            consumer.inspect_archive(outer, scratch, policy)
        expected = {'wrong-empty-hash': 'INVENTORY_HASH_REJECTED', 'length-mismatch': 'PACKAGED_MEMBER_LENGTH',
                    'content-mismatch': 'PACKAGED_MEMBER_BYTES'}.get(case, 'INSPECTION_ZIP_EMPTY_MEMBER')
        assert rejected.value.code == expected


@pytest.mark.parametrize('length', [232, 233, 240, 241])
def test_transport_prefix_preserves_source_relative_length_contract_end_to_end(archive, length):
    outer, scratch, policy, members, reframe = archive
    name = 'r/' + 'a' * (length - 12) + '/empty.txt'
    assert len(name) == length
    members['payload/' + name] = b''
    experiment = json.loads(members['experiment.json'])
    experiment['payload'].append({'path': name, 'bytes': 0, 'sha256': consumer.digest(b'')})
    members['experiment.json'] = consumer.encoded(experiment)
    reframe()
    if length <= 240:
        manifest, _ = consumer.inspect_archive(outer, scratch, policy)
        assert manifest['files'][-1]['bytes'] == 0
    else:
        with pytest.raises(gate.PreparationError) as rejected:
            consumer.inspect_archive(outer, scratch, policy)
        assert rejected.value.code == 'INSPECTION_ZIP_PATH'


def test_experiment_inventory_uses_source_proven_four_mib_cap_only(archive):
    outer, scratch, policy, members, reframe = archive
    experiment = json.loads(members['experiment.json'])
    rows = experiment['payload']
    for i in range(2400):
        name = f'_internal/resources/{i:04}/' + 'a' * 195 + '/empty.txt'
        assert len(name) <= 240
        members['payload/' + name] = b''
        rows.append({'path': name, 'bytes': 0, 'sha256': consumer.digest(b'')})
    experiment['readback'] = {'fixture_files': copy.deepcopy(rows)}
    members['experiment.json'] = consumer.encoded(experiment)
    assert consumer.LIMITS['metadata_bytes'] < len(members['experiment.json']) < frozen_shared_gate().MAX_JSON
    reframe()
    manifest, _ = consumer.inspect_archive(outer, scratch, policy)
    assert len(manifest['files']) == 2403 and not any(manifest['qualification'].values())


@pytest.mark.parametrize("case", ["outer_hash", "inner_hash", "payload_hash", "extra", "missing", "case_alias", "traversal",
                                 "private", "source", "dirty", "build", "selftest", "qualified", "policy", "baked",
                                 "signed_pe", "wrong_machine", "not_executable", "metadata_cap", "payload_cap"])
def test_original_input_mutations_never_become_ready(archive, monkeypatch, case):
    outer, scratch, policy, members, reframe = archive
    if case == "outer_hash":
        monkeypatch.setitem(consumer.ARTIFACT, "sha256", "f" * 64)
    elif case == "inner_hash":
        monkeypatch.setitem(consumer.TRANSPORT, "sha256", "f" * 64)
    elif case == "payload_hash":
        members["payload/data.bin"] += b"mutated"
    elif case in {"extra", "case_alias", "traversal", "private"}:
        members[{"extra": "unexpected.txt", "case_alias": "payload/costflow.exe", "traversal": "../outside",
                 "private": "payload/synthetic.pfx"}[case]] = b"synthetic never a real key"
    elif case == "missing":
        members.pop("evidence/identity.json")
    elif case in {"source", "dirty"}:
        value = json.loads(members["evidence/identity.json"])
        value["head" if case == "source" else "dirty"] = "f" * 40 if case == "source" else True
        members["evidence/identity.json"] = consumer.encoded(value)
    elif case in {"build", "qualified"}:
        value = json.loads(members["experiment.json"])
        if case == "build":
            value["build"]["run_id"] = "other"
        else:
            value["product_acceptance_qualified"] = True
        members["experiment.json"] = consumer.encoded(value)
    elif case == "selftest":
        members["evidence/self-test.txt"] = b"SELFTEST_FAILED\nSELFTEST_OK\n"
    elif case == "policy":
        value = json.loads(members["policy.json"])
        value["enabled"] = True
        members["policy.json"] = consumer.encoded(value)
    elif case == "baked":
        members["payload/_internal/_baked_version.txt"] = b"other-version"
    elif case in {"signed_pe", "wrong_machine", "not_executable"}:
        raw = bytearray(members["payload/CostFlow.exe"])
        if case == "signed_pe":
            struct.pack_into("<II", raw, 88 + 112 + 32, 512, 32)
        elif case == "wrong_machine":
            struct.pack_into("<H", raw, 68, 0x14C)
        else:
            struct.pack_into("<H", raw, 86, 0x2000)
        members["payload/CostFlow.exe"] = bytes(raw)
        experiment = json.loads(members["experiment.json"])
        row = next(r for r in experiment["payload"] if r["path"] == "CostFlow.exe")
        row["sha256"] = consumer.digest(bytes(raw))
        members["experiment.json"] = consumer.encoded(experiment)
        unsigned = json.loads(members["evidence/unsigned-build.json"])
        unsigned["executable"]["sha256"] = row["sha256"]
        members["evidence/unsigned-build.json"] = consumer.encoded(unsigned)
    elif case == "metadata_cap":
        monkeypatch.setitem(consumer.LIMITS, "metadata_bytes", 2)
    else:
        monkeypatch.setitem(consumer.LIMITS, "payload_bytes", 1)
    if case not in {"outer_hash", "inner_hash", "metadata_cap", "payload_cap"}:
        reframe()
    with pytest.raises((gate.PreparationError, ValueError, KeyError)):
        consumer.inspect_archive(outer, scratch, policy)


@pytest.mark.parametrize("case", ["duplicate", "symlink", "normalized", "device"])
def test_shared_zip_path_and_type_rejection_before_member_reads(tmp_path, case):
    path = tmp_path / "bad.zip"
    with zipfile.ZipFile(path, "w") as z:
        name = {"duplicate": "same", "symlink": "link", "normalized": "nul_hidden", "device": "CON.txt"}[case]
        info = zipfile.ZipInfo(name)
        if case == "symlink":
            info.create_system = 3
            info.external_attr = 0o120777 << 16
        z.writestr(info, b"x")
        if case == "duplicate":
            z.writestr("same", b"y")
    if case == "normalized":
        path.write_bytes(path.read_bytes().replace(b"nul_hidden", b"nul\x00hidden"))
    with pytest.raises(ValueError):
        consumer.bounded_zip(path, 2 if case == "duplicate" else 1, 1024)


def test_real_pinned_official_windows_upload_archive_and_crc():
    path = consumer.ROOT / 'tests/fixtures/signing_input_compatibility/official-windows-upload.zip'
    assert path.stat().st_size == 3232
    assert gate._sha256(path) == '3791f400fd372eaf4fbc23ea6d6bd86854c1ed03e72f6de762e861b5bc632ec9'
    rows = consumer.bounded_zip(path, 1, 3064, 'outer')
    info = rows['costflow-public-upload.json']
    assert info.create_system == 3 and info.external_attr == 0x81b60020
    assert info.compress_type == zipfile.ZIP_STORED and info.flag_bits == 8
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None
        raw = z.read(info)
    assert consumer.digest(raw) == '05a5d9afd1bf8424de1a5cb278c74684505dba035ed8aa086763d1351720fceb'
    assert raw == (consumer.ROOT / 'docs/signing-owner-approval/run-37173361915.receipt.json').read_bytes()


def test_fixed_actual_producer_and_official_action_writer_fixture_full_pipeline(tmp_path, monkeypatch):
    fixtures = consumer.ROOT / 'tests/fixtures/signing_input_compatibility'
    provenance = json.loads((fixtures / 'provenance.json').read_bytes())
    name = 'frozen-producer-official-wrapper.zip'
    measured = provenance['samples'][name]
    outer = fixtures / name
    assert gate._sha256(outer) == measured['sha256'] and outer.stat().st_size == measured['bytes']
    monkeypatch.setitem(consumer.ARTIFACT, 'bytes', measured['bytes'])
    monkeypatch.setitem(consumer.ARTIFACT, 'sha256', measured['sha256'])
    monkeypatch.setitem(consumer.TRANSPORT, 'bytes', measured['transport_bytes'])
    monkeypatch.setitem(consumer.TRANSPORT, 'sha256', measured['transport_sha256'])
    monkeypatch.setitem(consumer.TRANSPORT, 'members', measured['transport_members'])
    policy = json.loads((consumer.ROOT / 'scripts/cloud_signing_policy.json').read_bytes())
    result, main = consumer.inspect_archive(outer, tmp_path / 'actual-writer-readback', policy)
    assert result['source']['commit'] == consumer.SOURCE['commit']
    assert len(result['files']) == 3 and main['pe']['certificate_table_absent'] is True
    assert not any(result['qualification'].values())
    with zipfile.ZipFile(tmp_path / 'actual-writer-readback/unsigned-product.zip') as z:
        assert {row.create_system for row in z.infolist()} == {0}
        assert z.getinfo('package-metadata/[Content_Types].xml').external_attr == 0x01800000
        assert z.getinfo('payload/CostFlow.exe').external_attr == 0x81b60000
    assert provenance['official_upload']['action_startup_executed'] is False
    assert provenance['native_windows_execution_performed'] is False


def test_git_source_directories_and_empty_source_files_keep_existing_source_contract(archive, tmp_path):
    source = tmp_path / 'source-with-empty-code.zip'
    with zipfile.ZipFile(source, 'w') as target, zipfile.ZipFile(tmp_path / 'fixture-source.zip') as original:
        target.comment = original.comment
        for row in original.infolist():
            target.writestr(row, original.read(row))
        target.writestr('public-source-dir/', b'')
        target.writestr('public-source-dir/__init__.py', b'')
    archive[3]['source.zip'] = source.read_bytes()
    archive[4]()
    assert consumer.inspect_archive(*archive[:3])[1]['pe']['certificate_table_absent'] is True


@pytest.mark.parametrize('creator', [0, 3])
@pytest.mark.parametrize('resource', ['data.bin', '_internal/empty.txt', '_internal/empty.py',
    '_internal/资源[shared]@2x+😀.txt', 'r/' + 'a' * 228 + '/empty.txt'])
def test_exact_frozen_producer_writer_metadata_and_full_consumer(archive, tmp_path, monkeypatch, creator, resource):
    """Execute only the immutable producer's actual make_transport AST, never its build entrypoint.

    Windows creator metadata is simulated on Linux; public files and actual 3.13.7
    write/writestr methods are used. This does not qualify native Windows output.
    """
    raw = subprocess.check_output(['git', 'show', consumer.SOURCE['commit'] + ':scripts/cloud_unsigned_product.py'], cwd=consumer.ROOT)
    tree = ast.parse(raw)
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'make_transport')
    limits = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == 'LIMITS' for t in n.targets))
    from costflow.services.package_content import package_content_digest
    from scripts.cloud_unsigned_product import ProductError
    producer_gate = frozen_shared_gate()
    namespace = {'Path': Path, 'zipfile': zipfile, 'hashlib': __import__('hashlib'), 'signing': producer_gate,
                 'LIMITS': limits, 'ProductError': ProductError, 'package_content_digest': package_content_digest}
    exec(compile(ast.Module(body=[function], type_ignores=[]), '<frozen-producer-make_transport>', 'exec'), namespace)
    if resource != 'data.bin':
        archive[3]['payload/' + resource] = b''
    experiment = json.loads(archive[3]['experiment.json'])
    payload = tmp_path / 'actual-writer-payload'
    for name, value in archive[3].items():
        if name.startswith('payload/'):
            target = payload / name.removeprefix('payload/')
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(value)
            target.chmod(0o666)
    source = tmp_path / 'fixture-source.zip'
    source.chmod(0o666)
    rows = producer_gate.inventory_rows(payload)
    experiment['payload'] = rows
    archive[3]['experiment.json'] = consumer.encoded(experiment)
    metadata_bytes = {name: value for name, value in archive[3].items() if name in consumer.METADATA}
    inner = tmp_path / 'actual-frozen-producer.zip'
    with monkeypatch.context() as scope:
        scope.setattr(zipfile.sys, 'platform', 'win32' if creator == 0 else 'linux')
        measured = namespace['make_transport'](inner, payload, source, metadata_bytes, rows)
    assert measured['all_members_reopened'] is True and measured['files'] == len(archive[3])
    infos = consumer.bounded_zip(inner, measured['files'], 1048576, 'transport')
    assert {r.create_system for r in infos.values()} == {creator}
    assert stat.S_IFMT(infos['source.zip'].external_attr >> 16) == stat.S_IFREG
    assert stat.S_IFMT(infos['payload/CostFlow.exe'].external_attr >> 16) == stat.S_IFREG
    assert infos['package-metadata/[Content_Types].xml'].external_attr == 0x01800000
    outer = tmp_path / 'actual-producer-wrapper.zip'
    with zipfile.ZipFile(outer, 'w', compression=zipfile.ZIP_STORED) as z:
        z.write(inner, 'unsigned-product.zip')
    monkeypatch.setitem(consumer.ARTIFACT, 'bytes', outer.stat().st_size)
    monkeypatch.setitem(consumer.ARTIFACT, 'sha256', gate._sha256(outer))
    monkeypatch.setitem(consumer.TRANSPORT, 'bytes', inner.stat().st_size)
    monkeypatch.setitem(consumer.TRANSPORT, 'sha256', gate._sha256(inner))
    monkeypatch.setitem(consumer.TRANSPORT, 'members', measured['files'])
    result, main = consumer.inspect_archive(outer, tmp_path / 'producer-readback', archive[2])
    assert result['files'] == rows and main['pe']['certificate_table_absent'] is True
    assert not any(result['qualification'].values())


@pytest.mark.parametrize('creator,attr', [
    (0, 0x01800000), (0, 0x81b60000), (3, 0x01800000), (3, 0x81b60020),
    (0, 0x00000020), (0, 0x00000080), (0, 0x01800027), (3, 0x81b60027)])
def test_supported_producer_dos_permissions_and_windows_attribute_combinations(tmp_path, creator, attr):
    path = tmp_path / 'supported.zip'
    with zipfile.ZipFile(path, 'w') as z:
        info = zipfile.ZipInfo('payload/CostFlow.exe')
        info.create_system = creator
        info.external_attr = attr
        z.writestr(info, b'public-data')
    assert set(consumer.bounded_zip(path, 1, 1024, 'transport')) == {'payload/CostFlow.exe'}


ZIP_REJECTIONS = [
    ('unix-link', 3, 0xa1ff0000, 'PACKAGE_ENTRY_SPECIAL'),
    ('dos-link', 0, 0xa1ff0000, 'INSPECTION_ZIP_SPECIAL_TYPE'),
    ('fifo', 0, 0x11800000, 'INSPECTION_ZIP_SPECIAL_TYPE'),
    ('char-device', 0, 0x21800000, 'INSPECTION_ZIP_SPECIAL_TYPE'),
    ('block-device', 0, 0x61800000, 'INSPECTION_ZIP_SPECIAL_TYPE'),
    ('socket', 0, 0xc1800000, 'INSPECTION_ZIP_SPECIAL_TYPE'),
    ('abnormal-type', 0, 0xe1800000, 'INSPECTION_ZIP_SPECIAL_TYPE'),
    ('directory-mode', 0, 0x41b60000, 'INSPECTION_ZIP_DIRECTORY'),
    ('dos-directory', 0, 0x81b60010, 'INSPECTION_ZIP_DOS_DIRECTORY'),
    ('dos-volume', 0, 0x81b60008, 'INSPECTION_ZIP_DOS_VOLUME'),
    ('dos-device', 0, 0x81b60040, 'INSPECTION_ZIP_DOS_DEVICE'),
    ('dos-reparse', 0, 0x81b60400, 'INSPECTION_ZIP_DOS_REPARSE'),
    ('unknown-attribute', 0, 0x81b60100, 'INSPECTION_ZIP_DOS_ATTRIBUTES_UNSUPPORTED'),
    ('normal-combination', 0, 0x81b600a0, 'INSPECTION_ZIP_DOS_ATTRIBUTES_UNSUPPORTED'),
    ('unknown-creator', 7, 0x81b60020, 'INSPECTION_ZIP_CREATOR_UNSUPPORTED'),
    ('empty', 0, 0x01800000, 'INSPECTION_ZIP_EMPTY_MEMBER'),
    ('compression', 0, 0x01800000, 'INSPECTION_ZIP_COMPRESSION_UNSUPPORTED'),
    ('traversal', 0, 0x01800000, 'PACKAGE_PATH_UNSAFE'),
    ('duplicate', 0, 0x01800000, 'INSPECTION_ZIP_DUPLICATE'),
    ('encrypted', 0, 0x01800000, 'PACKAGE_MEMBER_ENCRYPTED'),
    ('private', 0, 0x01800000, 'INSPECTION_PRIVATE_MEMBER'),
    ('normalized', 0, 0x01800000, 'PACKAGE_PATH_NORMALIZED'),
    ('unpacked-cap', 0, 0x01800000, 'INSPECTION_ZIP_UNPACKED_CAP')]


@pytest.mark.parametrize('case,creator,attr,predicate', ZIP_REJECTIONS)
def test_every_zip_header_rejection_preserves_safe_exact_member_facts(tmp_path, case, creator, attr, predicate):
    path = tmp_path / 'rejected.zip'
    name = 'payload/CostFlow.exe'
    if case == 'traversal':
        name = '../' + PRIVATE_MARKER
    elif case == 'private':
        name = 'payload/' + PRIVATE_MARKER + '.pfx'
    elif case == 'normalized':
        name = 'nul_hidden'
    with zipfile.ZipFile(path, 'w') as z:
        info = zipfile.ZipInfo(name)
        info.create_system = creator
        info.external_attr = attr
        info.compress_type = zipfile.ZIP_BZIP2 if case == 'compression' else zipfile.ZIP_STORED
        z.writestr(info, b'' if case == 'empty' else b'public-data')
        if case == 'duplicate':
            z.writestr(info, b'other')
    if case == 'normalized':
        path.write_bytes(path.read_bytes().replace(b'nul_hidden', b'nul\x00hidden'))
    elif case == 'encrypted':
        raw = bytearray(path.read_bytes())
        struct.pack_into('<H', raw, raw.index(b'PK\x01\x02') + 8, 1)
        path.write_bytes(raw)
    with pytest.raises(gate.PreparationError) as observed:
        consumer.bounded_zip(path, 2 if case == 'duplicate' else 1, 1 if case == 'unpacked-cap' else 1024, 'transport')
    result = consumer.failed_result('archive', observed.value)
    facts = result['zip_rejection']
    consumer.verify_zip_facts(facts, predicate)
    assert result['failure_code'] == predicate == facts['predicate']
    assert facts['archive_kind'] == 'transport' and facts['create_system'] == creator
    assert facts['external_attr_hex'] == f'0x{attr:08x}'
    assert facts['mode_hex'] == f'0x{attr >> 16:04x}'
    assert facts['type_hex'] == f'0x{stat.S_IFMT(attr >> 16):04x}'
    assert facts['safe_basename'] == (None if case in {'traversal', 'private', 'normalized'} else 'CostFlow.exe')
    assert facts['member_index'] == int(case == 'duplicate')
    assert PRIVATE_MARKER not in consumer.encoded(result).decode()
    assert not any(result[k] for k in consumer.FALSE)


@pytest.mark.parametrize('case,predicate', [('damaged', 'INSPECTION_ZIP_READ_FAILED'), ('count', 'INSPECTION_ZIP_COUNT')])
def test_unlocatable_archive_rejection_is_explicit_and_never_invents_a_member(tmp_path, case, predicate):
    path = tmp_path / 'unlocatable.zip'
    if case == 'damaged':
        path.write_bytes(PRIVATE_MARKER.encode())
    else:
        with zipfile.ZipFile(path, 'w') as z:
            z.writestr('source.zip', b'public')
    with pytest.raises(gate.PreparationError) as observed:
        consumer.bounded_zip(path, 2, 1024, 'outer')
    facts = consumer.failed_result('archive', observed.value)['zip_rejection']
    consumer.verify_zip_facts(facts, predicate)
    assert facts['archive_kind'] == 'outer' and facts['member_category'] == 'none'
    assert facts['create_system'] is None and facts['external_attr_hex'] is None
    assert facts['safe_basename'] is None and facts['member_index'] is None


def test_member_crc_rejection_retains_actual_header_without_exception_message(tmp_path):
    path = tmp_path / 'crc.zip'
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('source.zip', b'public-original-body')
    path.write_bytes(path.read_bytes().replace(b'public-original-body', b'public-damaged--body'))
    consumer.bounded_zip(path, 1, 1024, 'transport')
    with zipfile.ZipFile(path) as z, pytest.raises(gate.PreparationError) as observed:
        consumer.copy_member(z, 'source.zip', tmp_path / 'copy.zip', 1024)
    facts = consumer.failed_result('archive', observed.value)['zip_rejection']
    assert facts['predicate'] == 'INSPECTION_ZIP_READ_FAILED'
    assert facts['safe_basename'] == 'source.zip' and facts['member_category'] == 'source'
    assert facts['create_system'] == 3 and facts['external_attr_hex'] == '0x01800000'


@pytest.mark.parametrize('failure', ['reopen', 'close'])
def test_outer_zip_reopen_and_close_failure_records_container_only_facts(archive, monkeypatch, failure):
    original = zipfile.ZipFile
    opens = 0
    class FaultedArchive(original):
        def __init__(self, path, *args, **kwargs):
            nonlocal opens
            self.inject = False
            if Path(path) == archive[0]:
                opens += 1
                if opens == 2:
                    if failure == 'reopen':
                        raise zipfile.BadZipFile(PRIVATE_MARKER)
                    self.inject = True
            super().__init__(path, *args, **kwargs)

        def __exit__(self, *args):
            result = super().__exit__(*args)
            if self.inject:
                raise zipfile.BadZipFile(PRIVATE_MARKER)
            return result
    monkeypatch.setattr(consumer.zipfile, 'ZipFile', FaultedArchive)
    with pytest.raises(gate.PreparationError) as observed:
        consumer.inspect_archive(*archive[:3])
    result = consumer.failed_result('archive', observed.value)
    facts = result['zip_rejection']
    assert facts['predicate'] == 'INSPECTION_ZIP_READ_FAILED'
    assert facts['archive_kind'] == 'outer' and facts['member_category'] == 'none'
    assert facts['member_index'] is None and facts['safe_basename'] is None
    assert facts['create_system'] is None and facts['external_attr_hex'] is None
    assert PRIVATE_MARKER not in consumer.encoded(result).decode()


def metadata():
    run = {"id": consumer.PRODUCER["run_id"], "run_attempt": 1, "event": "push", "status": "completed",
           "conclusion": "success", "head_sha": consumer.PRODUCER["workflow_commit"], "head_branch": consumer.PRODUCER["branch"],
           "path": consumer.PRODUCER["workflow_path"], "actor": {"login": "justintanghx"}, "triggering_actor": {"login": "justintanghx"},
           "repository": {"full_name": gate.REPOSITORY, "id": 1250301815}, "head_repository": {"full_name": gate.REPOSITORY, "id": 1250301815}}
    artifact = {"id": consumer.ARTIFACT["id"], "name": consumer.ARTIFACT["name"], "size_in_bytes": consumer.ARTIFACT["bytes"],
                "digest": "sha256:" + consumer.ARTIFACT["sha256"], "expired": False,
                "workflow_run": {"id": run["id"], "head_sha": run["head_sha"], "head_branch": run["head_branch"],
                                 "repository_id": 1250301815, "head_repository_id": 1250301815}}
    source = {"sha": consumer.SOURCE["commit"], "tree": {"sha": consumer.SOURCE["tree"]}}
    return run, artifact, source


def test_fixed_api_provenance():
    consumer.verify_provenance(*metadata())


@pytest.mark.parametrize("case", ["run", "attempt", "event", "actor", "repo", "expired", "artifact", "digest", "head", "tree"])
def test_api_identity_drift_blocks_download(case):
    run, artifact, source = metadata()
    if case in {"run", "attempt", "event"}:
        run[{"run": "id", "attempt": "run_attempt", "event": "event"}[case]] = {"run": 42, "attempt": 2, "event": "pull_request"}[case]
    elif case == "actor":
        run["actor"]["login"] = "other"
    elif case == "repo":
        run["head_repository"]["id"] = 42
    elif case in {"expired", "artifact", "digest"}:
        artifact[{"expired": "expired", "artifact": "id", "digest": "digest"}[case]] = {"expired": True, "artifact": 42, "digest": "sha256:" + "f" * 64}[case]
    elif case == "head":
        artifact["workflow_run"]["head_sha"] = "f" * 40
    else:
        source["tree"]["sha"] = "f" * 40
    with pytest.raises(gate.PreparationError):
        consumer.verify_provenance(run, artifact, source)


@pytest.fixture
def allocation(tmp_path, monkeypatch):
    disabled = {"enabled": False, "implementation": {"commit": "a" * 40, "tree": "b" * 40},
                "files": {"scripts/cloud_signing_policy.json": gate._sha256(consumer.ROOT / "scripts/cloud_signing_policy.json")},
                "zero_spend": {"approved": False, "evidence_sha256": ""}, "limits": copy.deepcopy(consumer.LIMITS)}
    monkeypatch.setattr(consumer, "packet", lambda root: copy.deepcopy(disabled))
    monkeypatch.setattr(consumer.sys, "platform", "win32")
    approval = copy.deepcopy(disabled)
    approval.update(enabled=True, zero_spend={"approved": True, "evidence_sha256": "d" * 64})
    event = tmp_path / "event.json"
    event.write_bytes(consumer.encoded({"created": True, "deleted": False, "forced": False, "before": "0" * 40,
                                       "after": "c" * 40, "ref": consumer.REF}))
    context = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": gate.REPOSITORY, "GITHUB_EVENT_NAME": "push",
               "GITHUB_REF": consumer.REF, "GITHUB_JOB": "input_inspection", "GITHUB_ACTOR": "justintanghx",
               "GITHUB_TRIGGERING_ACTOR": "justintanghx", "GITHUB_RUN_ATTEMPT": "1", "RUNNER_OS": "Windows",
               "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_SHA": "c" * 40, "GITHUB_WORKFLOW_SHA": "c" * 40,
               "GITHUB_EVENT_PATH": str(event), "GITHUB_RUN_ID": "123", "FROZEN_IMPLEMENTATION_SHA": "a" * 40,
               "FROZEN_IMPLEMENTATION_TREE": "b" * 40}
    history = {"total_count": 1, "workflow_runs": [{"id": 123, "run_attempt": 1, "event": "push", "head_sha": "c" * 40,
               "head_branch": consumer.REF.removeprefix("refs/heads/"), "path": consumer.WORKFLOW,
               "actor": {"login": "justintanghx"}, "triggering_actor": {"login": "justintanghx"}}]}
    return approval, context, history, event


def test_exact_allocation_is_only_no_key_inspection(allocation):
    consumer.verify_allocation(*allocation[:3])


@pytest.mark.parametrize("case", ["disabled", "spend", "limit", "extra", "actor", "attempt", "ref", "checkout",
                                 "workflow", "consumed", "rerun", "created", "forced", "before"])
def test_repeated_or_widened_inspection_allocation_is_rejected(allocation, case):
    approval, context, history, event_path = allocation
    if case == "disabled":
        approval["enabled"] = False
    elif case == "spend":
        approval["zero_spend"]["approved"] = False
    elif case == "limit":
        approval["limits"]["max_runs"] = 2
    elif case == "extra":
        approval["key"] = True
    elif case in {"actor", "attempt", "ref", "checkout", "workflow"}:
        context[{"actor": "GITHUB_ACTOR", "attempt": "GITHUB_RUN_ATTEMPT", "ref": "GITHUB_REF",
                 "checkout": "FROZEN_IMPLEMENTATION_TREE", "workflow": "GITHUB_WORKFLOW_SHA"}[case]] = "other"
    elif case == "consumed":
        history["total_count"] = 2
    elif case == "rerun":
        history["workflow_runs"][0]["run_attempt"] = 2
    else:
        event = json.loads(event_path.read_text())
        event[case] = {"created": False, "forced": True, "before": "f" * 40}[case]
        event_path.write_bytes(consumer.encoded(event))
    with pytest.raises(gate.PreparationError):
        consumer.verify_allocation(approval, context, history)


def sdk():
    text = b"Microsoft Corporation"
    attribute = b"\x06\x03\x55\x04\x0a" + bytes([12, len(text)]) + text
    sequence = bytes([48, len(attribute)]) + attribute
    rdn = bytes([49, len(sequence)]) + sequence
    der = bytes([48, len(rdn)]) + rdn
    return {"schema": "costflow.signing_sdk_observation.v1", "path": consumer.SDK_PATH, "bytes": 10,
            "sha256_before": "a" * 64, "sha256_after": "a" * 64, "status": "Valid", "signature_type": "Catalog",
            "subject": "CN=Microsoft Windows, O=Microsoft Corporation, C=US", "issuer": "public synthetic issuer",
            "thumbprint": "A" * 40, "certificate_sha256": "b" * 64, "code_signing_eku": True,
            "file_version": "10.0.26100.1", "product_version": "10.0.26100.1", "machine": "x64",
            "image_os": "win25", "image_version": "synthetic-observation", "subject_der_hex": der.hex(),
            "organization": "Microsoft Corporation", "organization_count": 1}


def test_sdk_observation_preserves_catalog_type_without_claiming_execution():
    assert consumer.verify_sdk(sdk())["signature_type"] == "Catalog"


@pytest.mark.parametrize('version', ['10.0.26100.8249', '10.0.26100.0', '10.0.26100.65535'])
def test_sdk_actual_microsoft_display_and_product_version_have_distinct_meanings(version):
    value = sdk()
    value.update(file_version='4.00 (WinBuild.160101.0800)', product_version=version)
    observed = consumer.verify_sdk(value)
    assert observed['file_version'] == '4.00 (WinBuild.160101.0800)'
    assert observed['sha256_before'] == observed['sha256_after']


@pytest.mark.parametrize('version', ['10.0.26100.', '10.0.26100.1junk', '10.0.26100.1\n',
    '10.0.26100.1 ', '10.0.26100.١', '10.0.26100.65536', '10.0.26100.999999',
    '10.0.26101.8249', '10.0.26100.-1'])
def test_sdk_product_family_is_exact_bounded_ascii_four_part_version(version):
    value = sdk()
    value['product_version'] = version
    with pytest.raises(gate.PreparationError):
        consumer.verify_sdk(value)


@pytest.mark.parametrize("case", ["hash", "status", "publisher", "suffix_publisher", "eku", "path", "version", "machine", "signature", "extra"])
def test_sdk_vendor_hash_and_version_drift_is_rejected(case):
    value = sdk()
    key, change = {"hash": ("sha256_after", "c" * 64), "status": ("status", "NotTrusted"),
                   "publisher": ("subject_der_hex", "3000"), "suffix_publisher": ("organization", "Microsoft Corporation-Untrusted"),
                   "eku": ("code_signing_eku", False), "path": ("path", "other.exe"),
                   "version": ("product_version", "other"), "machine": ("machine", "x86"),
                   "signature": ("signature_type", "None"), "extra": ("key", "forbidden")}[case]
    value[key] = change
    with pytest.raises(gate.PreparationError):
        consumer.verify_sdk(value)


def test_workflow_is_inert_and_official_download_hard_fails_raw_hash():
    value = yaml.safe_load((consumer.ROOT / consumer.WORKFLOW).read_text())
    branch = consumer.REF.removeprefix("refs/heads/")
    assert value["on"] == {"push": {"branches": [branch]}}
    scaffold = json.loads((consumer.ROOT / "scripts/cloud_signing_input_inspection_approval.json").read_bytes())
    assert scaffold["activation"] == {"ref": consumer.REF, "workflow_path": consumer.WORKFLOW}
    assert scaffold["enabled"] is False and scaffold["zero_spend"]["approved"] is False
    assert value["permissions"] == {"contents": "read", "actions": "read"}
    job = value["jobs"]["input_inspection"]
    assert job["if"].startswith("false &&") and job["runs-on"] == "windows-2025" and job["timeout-minutes"] == 10
    assert "github.ref == '" + consumer.REF + "'" in job["if"]
    api = next(s["run"] for s in job["steps"] if "Read exact producer" in s.get("name", ""))
    assert "branch=" + branch.replace("/", "%2F") + "&per_page=2" in api
    assert all(v == "" for k, v in job["env"].items() if k.startswith("FROZEN_"))
    download = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/download-artifact@"))
    assert download["uses"] == "actions/download-artifact@3e5f45b2cfb9172054b4087a40e8e0b5a5461e7c"
    assert download["with"]["skip-decompress"] is True and download["with"]["digest-mismatch"] == "error"
    upload = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert upload["with"]["retention-days"] == 1 and "receipt" in upload["with"]["name"]
    authorization = next(s for s in job["steps"] if s.get("with", {}).get("path") == "authorization")
    assert set(authorization["with"]["sparse-checkout"].splitlines()) == {
        ".gitattributes", "scripts/cloud_signing_input_inspection_approval.json"}
    preflight = next(s["run"] for s in job["steps"] if " preflight " in s.get("run", ""))
    assert '--receipt "$env:RUNNER_TEMP/costflow-preflight-result.json"' in preflight
    input_step = next(s for s in job["steps"] if s.get("id") == "input")
    sdk_step = next(s for s in job["steps"] if s.get("id") == "sdk")
    assert "always()" in input_step["if"] and "sdk" not in input_step["if"]
    assert "always()" in sdk_step["if"] and "input" not in sdk_step["if"]
    assert "--sdk" not in input_step["run"]
    assert next(s for s in job["steps"] if s.get("id") == "receipt")["if"] == "always()"
    text = json.dumps(value)
    assert "secrets." not in text and "build-unsigned" not in text and "release.ps1" not in text


@pytest.mark.parametrize("mode", ["false", "true"])
def test_pinned_consumer_bytes_survive_actual_git_checkout_modes(tmp_path, mode):
    index = tmp_path / "synthetic-index"
    index.mkdir()
    names = [".gitattributes", "scripts/cloud_signing_input_inspection_approval.json", *sorted(consumer.FILES)]
    for name in names:
        target = index / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((consumer.ROOT / name).read_bytes())
    subprocess.run(["git", "init", "--quiet", str(index)], check=True, capture_output=True, timeout=10)
    subprocess.run(["git", "-C", str(index), "-c", "core.autocrlf=false", "add", "--", *names],
                   check=True, capture_output=True, timeout=10)
    checkout = tmp_path / "synthetic-checkout"
    checkout.mkdir()
    subprocess.run(["git", "-C", str(index), "-c", "core.autocrlf=" + mode, "checkout-index", "--all",
                    "--prefix=" + str(checkout) + "/"], check=True, capture_output=True, timeout=10)
    for name in names[1:]:
        raw = (checkout / name).read_bytes()
        assert raw == (consumer.ROOT / name).read_bytes(), name
        assert b"\r\n" not in raw, name


@pytest.mark.parametrize("failure", [False, True])
def test_preflight_failure_receipt_preserves_raw_hash_refusal(allocation, monkeypatch, tmp_path, failure):
    approval, context, history, _ = allocation
    for key, value in context.items():
        monkeypatch.setenv(key, value)
    api = tmp_path / "api"
    api.mkdir()
    for name, value in zip(("run", "artifact", "source", "history"), (*metadata(), history), strict=True):
        (api / (name + ".json")).write_bytes(consumer.encoded(value))
    approved_raw = (json.dumps(approval, indent=2) + "\n").encode()
    approval_path = tmp_path / "approved.json"
    approval_path.write_bytes(approved_raw.replace(b"\n", b"\r\n") if failure else approved_raw)
    receipt = tmp_path / "preflight-result.json"
    code = consumer.main(["preflight", "--approval", str(approval_path),
                          "--approval-sha256", consumer.digest(approved_raw), "--api-root", str(api),
                          "--receipt", str(receipt)])
    assert code == int(failure)
    if failure:
        value = json.loads(receipt.read_bytes())
        assert value["passed"] is False and value["internal_input_inspection_ready"] is False
        assert value["failure_code"] == "JSON_SHA256_MISMATCH"
        assert not any(value[k] for k in consumer.FALSE)
        assert receipt.stat().st_size < 65536
    else:
        # Only inspect writes a successful receipt; preflight cannot block it by creating a file.
        assert not receipt.exists()


def test_sdk_script_parses_and_refuses_non_windows_before_any_observation(tmp_path):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH")
    if not pwsh:
        pytest.fail("Retained PowerShell parser required for SDK inspection verification")
    result = subprocess.run([pwsh, "-NoProfile", "-NonInteractive", "-File", str(consumer.ROOT / "scripts/Measure-CostFlowSigningSdk.ps1"),
                             "-Output", str(tmp_path / "sdk.json")], text=True, capture_output=True, timeout=20)
    assert result.returncode == 1
    value = json.loads((tmp_path / "sdk.json").read_bytes())
    assert value["passed"] is False and value["diagnostic"]["predicate"] == "SDK_HOSTED_WINDOWS_REQUIRED"
    assert value["diagnostic"]["exception_type"] and type(value["diagnostic"]["hresult"]) is int
    assert value["tool"] == {"path": consumer.SDK_PATH}


def test_receipt_is_bounded_and_cannot_overwrite(tmp_path):
    p = tmp_path / "receipt.json"
    consumer.write_receipt(p, {"passed": False, **consumer.FALSE})
    assert not any(json.loads(p.read_text())[k] for k in consumer.FALSE)
    with pytest.raises(FileExistsError):
        consumer.write_receipt(p, {})
    with pytest.raises(gate.PreparationError):
        consumer.write_receipt(tmp_path / "too-big.json", {"large": "x" * consumer.LIMITS["receipt_bytes"]})


@pytest.mark.parametrize("failure", [False, True])
def test_actual_cli_emits_small_receipt_without_qualifying_signing(archive, allocation, monkeypatch, tmp_path, failure):
    approval, context, history, _ = allocation
    for key, value in context.items():
        monkeypatch.setenv(key, value)
    api = tmp_path / "api"
    api.mkdir()
    for name, value in zip(("run", "artifact", "source", "history"), (*metadata(), history), strict=True):
        (api / (name + ".json")).write_bytes(consumer.encoded(value))
    approval_path = tmp_path / "approved.json"
    approval_path.write_bytes(consumer.encoded(approval))
    sdk_path = tmp_path / "sdk.json"
    sdk_path.write_bytes(consumer.encoded(sdk()))
    receipt = tmp_path / "result.json"
    if failure:
        monkeypatch.setitem(consumer.ARTIFACT, "sha256", "f" * 64)
        value = metadata()[1]
        (api / "artifact.json").write_bytes(consumer.encoded(value))
    code = consumer.main(["inspect", "--approval", str(approval_path), "--approval-sha256", gate._sha256(approval_path),
                          "--api-root", str(api), "--outer", str(archive[0]), "--scratch", str(archive[1]),
                          "--sdk", str(sdk_path), "--receipt", str(receipt)])
    assert code == int(failure)
    value = json.loads(receipt.read_bytes())
    assert value["passed"] is (not failure) and value["internal_input_inspection_ready"] is False
    assert not any(value[k] for k in consumer.FALSE)
    assert receipt.stat().st_size < 65536
    if not failure:
        raw = (archive[1] / "internal-input.json").read_bytes()
        assert value["internal_manifest_sha256"] == consumer.digest(raw)
        assert value["sign_targets"][0]["path"] == "CostFlow.exe"


PRIVATE_MARKER = 'synthetic-private-value-never-export-this'
STEPS = ('pins', 'authorization', 'implementation', 'python', 'api', 'preflight', 'download', 'input', 'sdk')


def run_ps(tmp_path, code, extra_env=None):
    """Run retained production PowerShell blocks against explicit public-only doubles."""
    pwsh = os.environ.get('COSTFLOW_TEST_PWSH')
    assert pwsh, 'Retained PowerShell runtime is required'
    script = tmp_path / 'fixture-harness.ps1'
    script.write_text(code)
    env = dict(os.environ, **(extra_env or {}))
    return subprocess.run([pwsh, '-NoProfile', '-NonInteractive', '-File', str(script)],
                          cwd=tmp_path, env=env, text=True, capture_output=True, timeout=20)


@pytest.fixture
def prepared(archive, allocation, tmp_path, monkeypatch):
    approval, context, history, _ = allocation
    for key, value in context.items():
        monkeypatch.setenv(key, value)
    api = tmp_path / 'api'
    api.mkdir()
    for name, value in zip(('run', 'artifact', 'source', 'history'), (*metadata(), history), strict=True):
        (api / (name + '.json')).write_bytes(consumer.encoded(value))
    path = tmp_path / 'approved.json'
    path.write_bytes(consumer.encoded(approval))
    context['FROZEN_APPROVAL_SHA256'] = gate._sha256(path)
    monkeypatch.setenv('FROZEN_APPROVAL_SHA256', context['FROZEN_APPROVAL_SHA256'])
    args = ['--approval', str(path), '--approval-sha256', gate._sha256(path), '--api-root', str(api)]
    return approval, context, args


def inspect_cli(archive, prepared, tmp_path):
    path = tmp_path / 'costflow-input-result.json'
    code = consumer.main(['inspect', *prepared[2], '--outer', str(archive[0]), '--scratch', str(archive[1]), '--receipt', str(path)])
    return code, path


def sdk_receipt(prepared, passed=True):
    return {'schema': 'costflow.signing_sdk_receipt.v1', 'passed': passed, 'tool': sdk(),
            'consumer': {'run_id': prepared[1]['GITHUB_RUN_ID'], 'workflow_sha': prepared[1]['GITHUB_WORKFLOW_SHA']},
            'implementation': prepared[0]['implementation'], 'diagnostic': consumer.diagnostic(
                'complete' if passed else 'authenticode', None if passed else OSError(5, PRIVATE_MARKER),
                'SDK_ALL_CHECKS_PASSED' if passed else 'SDK_VALID_SIGNATURE_REQUIRED'),
            'cleanup_diagnostic': None, 'key_operations_performed': False,
            'input_application_executed': False, 'trust_store_changed': False}


@pytest.mark.parametrize('input_ok,sdk_ok,step_ok', [(True, True, True), (True, False, True),
                                                   (False, True, True), (False, False, True), (True, True, False)])
def test_actual_inspect_combine_independent_results(archive, prepared, tmp_path, monkeypatch, input_ok, sdk_ok, step_ok):
    if not input_ok:
        monkeypatch.setattr(consumer, 'inspect_archive', lambda *a: (_ for _ in ()).throw(OSError(5, PRIVATE_MARKER)))
    code, input_path = inspect_cli(archive, prepared, tmp_path)
    assert code == int(not input_ok)
    sdk_path = tmp_path / 'costflow-input-sdk.json'
    sdk_path.write_bytes(consumer.encoded(sdk_receipt(prepared, sdk_ok)))
    outcomes = {s: 'success' for s in STEPS}
    if not input_ok:
        outcomes['input'] = 'failure'
    if not sdk_ok or not step_ok:
        outcomes['sdk'] = 'failure'
    outcomes_path = tmp_path / 'outcomes.json'
    outcomes_path.write_bytes(consumer.encoded(outcomes))
    combined = tmp_path / 'costflow-input-receipt.json'
    result_code = consumer.main(['combine', *prepared[2], '--input-receipt', str(input_path), '--sdk', str(sdk_path),
                                '--outcomes', str(outcomes_path), '--receipt', str(combined)])
    value = json.loads(combined.read_bytes())
    ready = input_ok and sdk_ok and step_ok
    assert result_code == int(not ready) and value['passed'] is ready and value['internal_input_inspection_ready'] is ready, value
    assert value['input']['passed'] is input_ok and value['sdk']['passed'] is sdk_ok
    if input_ok:
        assert value['input']['sign_targets'][0]['pe']['certificate_table_absent'] is True
        assert gate._hex(value['input']['internal_manifest_sha256'])
    assert PRIVATE_MARKER not in combined.read_text()
    assert not any(value[k] for k in consumer.FALSE)


@pytest.mark.parametrize('stage', ['approval', 'api-records', 'allocation', 'provenance', 'archive', 'manifest-write', 'input-receipt'])
def test_actual_cli_failure_stage_diagnostics_survive_writer_failure(archive, prepared, tmp_path, monkeypatch, capsys, stage):
    def fail(*a, **k):
        raise OSError(5, PRIVATE_MARKER)
    if stage in {'approval', 'api-records'}:
        original = gate._json
        read_count = 0
        def read(*a, **k):
            nonlocal read_count
            read_count += 1
            if read_count == (1 if stage == 'approval' else 2):
                fail()
            return original(*a, **k)
        monkeypatch.setattr(gate, '_json', read)
    elif stage in {'allocation', 'provenance', 'archive'}:
        monkeypatch.setattr(consumer, {'allocation': 'verify_allocation', 'provenance': 'verify_provenance',
                                     'archive': 'inspect_archive'}[stage], fail)
    elif stage == 'manifest-write':
        original = consumer.inspect_archive
        def inspect(*a):
            result = original(*a)
            (archive[1] / 'internal-input.json').write_text('exclusive output collision')
            return result
        monkeypatch.setattr(consumer, 'inspect_archive', inspect)
    original_writer = consumer.write_receipt
    count = 0
    def writer(*a):
        nonlocal count
        count += 1
        if stage == 'input-receipt' or count == 1:
            fail()
        return original_writer(*a)
    monkeypatch.setattr(consumer, 'write_receipt', writer)
    code, _ = inspect_cli(archive, prepared, tmp_path)
    assert code == 1
    output = capsys.readouterr().out
    assert PRIVATE_MARKER not in output
    rows = [json.loads(line) for line in output.splitlines()]
    assert rows[0]['diagnostic']['stage'] == stage
    assert rows[0]['diagnostic']['exception_type'] in {'builtins.OSError', 'builtins.FileExistsError'}
    assert rows[0]['diagnostic']['os_error_code'] in {5, 17}
    assert rows[1]['receipt_write_diagnostic']['predicate'] == 'INSPECTION_RECEIPT_WRITE_FAILED'
    if stage == 'input-receipt':
        assert rows[-1]['diagnostic']['predicate'] == 'INSPECTION_FALLBACK_WRITE_FAILED'
    else:
        value = json.loads((tmp_path / 'costflow-input-result.json.failure.json').read_bytes())
        assert value['passed'] is False and value['diagnostic']['stage'] == stage


def test_cli_bad_arguments_do_not_print_argument_or_environment_values(capsys, monkeypatch):
    monkeypatch.setenv('UNRELATED_SECRET_FIXTURE', PRIVATE_MARKER)
    assert consumer.main(['inspect', '--unexpected', PRIVATE_MARKER]) == 1
    output = capsys.readouterr()
    assert PRIVATE_MARKER not in output.out + output.err
    assert json.loads(output.out)['diagnostic']['stage'] == 'arguments'


@pytest.mark.parametrize('kind', ['input', 'sdk'])
@pytest.mark.parametrize('damage', ['missing', 'truncated', 'oversize', 'symlink', 'stale', 'message', 'scope', 'numeric_passed'])
def test_stage_readback_rejects_damage_without_exporting_messages(archive, prepared, tmp_path, kind, damage):
    _, path = inspect_cli(archive, prepared, tmp_path)
    if kind == 'sdk':
        path = tmp_path / 'costflow-input-sdk.json'
        path.write_bytes(consumer.encoded(sdk_receipt(prepared)))
    value = json.loads(path.read_bytes())
    if damage == 'missing':
        path.unlink()
    elif damage == 'truncated':
        path.write_text('{')
    elif damage == 'oversize':
        path.write_text(' ' * 32769)
    elif damage == 'symlink':
        target = path.with_name('ordinary-' + path.name)
        path.rename(target)
        path.symlink_to(target)
    else:
        if damage == 'stale':
            value['consumer']['run_id'] = 'other-run'
        elif damage == 'message':
            value['diagnostic']['message'] = PRIVATE_MARKER
        elif damage == 'scope':
            value['key_operations_performed'] = True
        else:
            value['passed'] = 1
        path.write_bytes(consumer.encoded(value))
    result = consumer.read_stage_receipt(path, kind, prepared[0], prepared[1])
    assert result['passed'] is False and result['diagnostic']['stage'] == kind + '-result-read'
    assert PRIVATE_MARKER not in json.dumps(result)


def synthetic_sdk(tmp_path, case):
    """Only replace the OS predicate in a fixture copy; production observation code is exercised unchanged.

    No Windows SDK, executable launch, cert/key generation, trust mutation or network.
    Public certificate/Authenticode objects are deliberately synthetic doubles.
    """
    production = (consumer.ROOT / 'scripts/Measure-CostFlowSigningSdk.ps1').read_text()
    assert production.count('$IsWindows') == 1
    (tmp_path / 'fixture-sdk.ps1').write_text(production.replace('$IsWindows', '$SyntheticWindows'))
    binary = tmp_path / consumer.SDK_PATH
    binary.parent.mkdir(parents=True)
    binary.write_bytes(unsigned_pe() if case != 'pe' else b'X' * 512)
    if case == 'lock':
        binary.unlink()
    code = r'''
$SyntheticWindows=$true;$script:hashes=0
function Get-Item([string]$LiteralPath) {
 if($LiteralPath -ceq $env:SDK_FIXTURE_PATH) {
  if($env:SDK_FIXTURE_CASE -ceq 'path') {throw $env:SDK_PRIVATE_MARKER}
  $item=[pscustomobject]@{Parent=$null;Attributes=[IO.FileAttributes]::Normal;Length=512;PSIsContainer=$false;
    VersionInfo=[pscustomobject]@{FileVersion='4.00 (WinBuild.160101.0800)';ProductVersion='10.0.26100.8249'}}
  if($env:SDK_FIXTURE_CASE -ceq 'link') {$item.Attributes=[IO.FileAttributes]::ReparsePoint}
  if($env:SDK_FIXTURE_CASE -ceq 'bytes') {$item.Length=16777217}
  if($env:SDK_FIXTURE_CASE -ceq 'version') {$item.VersionInfo.ProductVersion='other'}
  if($env:SDK_FIXTURE_CASE -ceq 'version-lf') {$item.VersionInfo.ProductVersion="10.0.26100.8249`n"}
  if($env:SDK_FIXTURE_CASE -ceq 'version-suffix') {$item.VersionInfo.ProductVersion='10.0.26100.8249junk'}
  if($env:SDK_FIXTURE_CASE -ceq 'version-family') {$item.VersionInfo.ProductVersion='10.0.26101.8249'}
  if($env:SDK_FIXTURE_CASE -ceq 'version-range') {$item.VersionInfo.ProductVersion='10.0.26100.65536'}
  if($env:SDK_FIXTURE_CASE -ceq 'file-version-empty') {$item.VersionInfo.FileVersion=''}
  if($env:SDK_FIXTURE_CASE -ceq 'path-zero') {return}
  $item
  if($env:SDK_FIXTURE_CASE -ceq 'path-two') {$item}
 } else {Microsoft.PowerShell.Management\Get-Item -LiteralPath $LiteralPath}
}
function Get-FileHash([string]$LiteralPath,[string]$Algorithm) {
 $script:hashes++
 if($env:SDK_FIXTURE_CASE -ceq 'hash-before') {throw $env:SDK_PRIVATE_MARKER}
 if($env:SDK_FIXTURE_CASE -ceq 'hash-after' -and $script:hashes -eq 2) {return @{Hash=('F'*64)}}
 @{Hash=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([IO.File]::ReadAllBytes($LiteralPath)))}
}
function Get-AuthenticodeSignature([string]$LiteralPath) {
 if($env:SDK_FIXTURE_CASE -ceq 'auth-throw') {throw $env:SDK_PRIVATE_MARKER}
 if($env:SDK_FIXTURE_CASE -ceq 'auth-zero') {return}
 $subject='CN=Windows, O=Microsoft Corporation, C=US'
 if($env:SDK_FIXTURE_CASE -ceq 'organization') {$subject='CN="Other, O=Microsoft Corporation, Else", O=Untrusted Corporation, C=US'}
 if($env:SDK_FIXTURE_CASE -ceq 'missing-organization') {$subject='CN=Microsoft Corporation, C=US'}
 if($env:SDK_FIXTURE_CASE -ceq 'duplicate-organization') {$subject='O=Microsoft Corporation, O=Microsoft Corporation, C=US'}
 $oids=[Security.Cryptography.OidCollection]::new()
 if($env:SDK_FIXTURE_CASE -cne 'eku') {[void]$oids.Add([Security.Cryptography.Oid]::new('1.3.6.1.5.5.7.3.3'))}
 $certificate=[pscustomobject]@{Subject=$subject;Issuer='synthetic public issuer';Thumbprint=('A'*40);
 RawData=[Text.Encoding]::UTF8.GetBytes('public-synthetic-certificate-datum');
 SubjectName=[Security.Cryptography.X509Certificates.X500DistinguishedName]::new($subject);
 Extensions=@([Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]::new($oids,$false))}
 $value=[pscustomobject]@{Status='Valid';SignatureType='Catalog';SignerCertificate=$certificate}
 if($env:SDK_FIXTURE_CASE -ceq 'status') {$value.Status='NotTrusted'}
 if($env:SDK_FIXTURE_CASE -ceq 'signature-type') {$value.SignatureType='None'}
 if($env:SDK_FIXTURE_CASE -ceq 'no-signer') {$value.SignerCertificate=$null}
 $value
 if($env:SDK_FIXTURE_CASE -ceq 'auth-two') {$value}
}
& ./fixture-sdk.ps1 -Output $env:SDK_FIXTURE_OUTPUT
exit $LASTEXITCODE
'''
    output = tmp_path / 'sdk.json'
    if case in {'write', 'fallback-write'}:
        output.write_text('do not overwrite')
    if case == 'fallback-write':
        output.with_name(output.name + '.failure.json').write_text('do not overwrite either')
    env = {'SDK_FIXTURE_CASE': case, 'SDK_FIXTURE_PATH': consumer.SDK_PATH, 'SDK_FIXTURE_OUTPUT': str(output),
           'SDK_PRIVATE_MARKER': PRIVATE_MARKER, 'RUNNER_ENVIRONMENT': 'github-hosted', 'RUNNER_OS': 'Windows',
           'ImageOS': 'win25', 'ImageVersion': 'synthetic', 'GITHUB_RUN_ID': '123', 'GITHUB_WORKFLOW_SHA': 'c' * 40,
           'FROZEN_IMPLEMENTATION_SHA': 'a' * 40, 'FROZEN_IMPLEMENTATION_TREE': 'b' * 40}
    if case == 'public-cap':
        env['ImageVersion'] = 'x' * 513
    result = run_ps(tmp_path, code, env)
    target = output.with_name(output.name + '.failure.json') if case == 'write' else output
    return result, target


@pytest.mark.parametrize('case,predicate', [
    ('positive', 'SDK_ALL_CHECKS_PASSED'), ('path', 'SDK_PATH_AND_CARDINALITY_REQUIRED'),
    ('path-zero', 'SDK_PATH_AND_CARDINALITY_REQUIRED'), ('path-two', 'SDK_PATH_AND_CARDINALITY_REQUIRED'),
    ('link', 'SDK_LINK_REFUSED'), ('bytes', 'SDK_BYTES_CAP'), ('lock', 'SDK_READ_LOCK_REQUIRED'),
    ('hash-before', 'SDK_HASH_BEFORE_REQUIRED'), ('auth-throw', 'SDK_SIGNATURE_CARDINALITY_REQUIRED'),
    ('auth-zero', 'SDK_SIGNATURE_CARDINALITY_REQUIRED'), ('auth-two', 'SDK_SIGNATURE_CARDINALITY_REQUIRED'),
    ('status', 'SDK_VALID_SIGNATURE_REQUIRED'), ('signature-type', 'SDK_SIGNATURE_TYPE_REQUIRED'),
    ('no-signer', 'SDK_SIGNER_REQUIRED'), ('organization', 'SDK_MICROSOFT_ORGANIZATION_REQUIRED'),
    ('missing-organization', 'SDK_MICROSOFT_ORGANIZATION_REQUIRED'), ('duplicate-organization', 'SDK_MICROSOFT_ORGANIZATION_REQUIRED'),
    ('eku', 'SDK_CODE_SIGNING_PURPOSE_REQUIRED'), ('pe', 'SDK_PE_DOS'), ('hash-after', 'SDK_CHANGED_DURING_OBSERVATION'),
    ('version', 'SDK_VERSION_REQUIRED'), ('version-lf', 'SDK_VERSION_REQUIRED'), ('version-suffix', 'SDK_VERSION_REQUIRED'),
    ('version-family', 'SDK_VERSION_REQUIRED'), ('version-range', 'SDK_VERSION_REQUIRED'),
    ('file-version-empty', 'SDK_PUBLIC_IDENTITY_CAP'), ('public-cap', 'SDK_PUBLIC_IDENTITY_CAP'), ('write', 'SDK_RECEIPT_WRITE_FAILED')])
def test_production_sdk_observer_synthetic_fault_injection(tmp_path, case, predicate):
    result, path = synthetic_sdk(tmp_path, case)
    assert result.returncode == int(case != 'positive'), result.stderr
    assert PRIVATE_MARKER not in result.stdout + result.stderr
    value = json.loads(path.read_bytes())
    key = 'receipt_write_diagnostic' if case == 'write' else 'diagnostic'
    assert value[key]['predicate'] == predicate, value
    assert value['passed'] is (case == 'positive')
    assert not any(value[k] for k in ('key_operations_performed', 'input_application_executed', 'trust_store_changed'))
    assert path.stat().st_size <= 16384
    if case == 'positive':
        consumer.verify_sdk(value['tool'])
        assert value['tool']['signature_type'] == 'Catalog'
        assert value['tool']['file_version'] == '4.00 (WinBuild.160101.0800)'
        assert value['tool']['product_version'] == '10.0.26100.8249'
    else:
        assert value[key]['exception_type'] and type(value[key]['hresult']) is int
    if case in {'organization', 'status', 'hash-after'}:
        assert gate._hex(value['tool']['certificate_sha256'])
        assert value['tool']['thumbprint'] == 'A' * 40


def test_sdk_double_write_failure_still_emits_typed_public_cause(tmp_path):
    result, _ = synthetic_sdk(tmp_path, 'fallback-write')
    assert result.returncode == 1 and PRIVATE_MARKER not in result.stdout + result.stderr
    rows = [json.loads(s) for s in result.stdout.splitlines() if s.strip()]
    assert rows[0]['predicate'] == 'SDK_FALLBACK_RECEIPT_WRITE_FAILED'
    assert rows[0]['exception_type'] and type(rows[0]['hresult']) is int
    assert rows[-1]['receipt_write_diagnostic']['predicate'] == 'SDK_RECEIPT_WRITE_FAILED'


def collector(tmp_path, prepared, outcomes, changes=None, approved_hash=None):
    """Execute the exact always block even when implementation checkout/Python failed."""
    workflow = yaml.safe_load((consumer.ROOT / consumer.WORKFLOW).read_text())
    script = next(s['run'] for s in workflow['jobs']['input_inspection']['steps'] if s.get('id') == 'receipt')
    output = tmp_path / 'github-output.txt'
    env = {**prepared[1], 'RUNNER_TEMP': str(tmp_path), 'GITHUB_OUTPUT': str(output),
           'STEP_CONTEXT': json.dumps({s: {'outcome': value, 'outputs': ({'receipt_sha256': approved_hash} if s == 'combine' and approved_hash else {})} for s, value in outcomes.items()})}
    result = run_ps(tmp_path, script, dict(env, **(changes or {})))
    paths = dict(line.split('=', 1) for line in output.read_text().splitlines()) if output.exists() else {}
    target = paths.get('path')
    value = json.loads(Path(target).read_bytes()) if target else None
    if value:
        assert Path(target).stat().st_size <= 65536
        assert not any(value[k] for k in consumer.FALSE)
        assert PRIVATE_MARKER not in json.dumps(value)
    assert PRIVATE_MARKER not in result.stdout + result.stderr
    return result, value, paths


@pytest.mark.parametrize('failed', [*STEPS, 'combine'])
def test_exact_always_collector_covers_every_early_step_failure_without_python(prepared, tmp_path, failed):
    outcomes = {s: 'skipped' for s in (*STEPS, 'combine')}
    outcomes[failed] = 'failure'
    result, value, paths = collector(tmp_path, prepared, outcomes)
    assert result.returncode == 0, result.stderr
    assert paths['ready'] == 'true' and value['passed'] is False and value['internal_input_inspection_ready'] is False
    assert value['step_outcomes'][failed] == 'failure'
    assert value['input']['passed'] is False and value['sdk']['passed'] is False


@pytest.mark.parametrize('damage', ['absent', 'truncated', 'oversize', 'symlink', 'message', 'sdk-failed', 'combine-failed', 'ready-number', 'scope-number', 'stale-input', 'stale-sdk', 'stage-number', 'target-collision'])
def test_exact_always_collector_retains_original_result_and_blocks_false_success(archive, prepared, tmp_path, damage):
    assert inspect_cli(archive, prepared, tmp_path)[0] == 0
    sdk_path = tmp_path / 'costflow-input-sdk.json'
    sdk_path.write_bytes(consumer.encoded(sdk_receipt(prepared, damage != 'sdk-failed')))
    outcomes = {s: 'success' for s in (*STEPS, 'combine')}
    if damage in {'sdk-failed', 'combine-failed'}:
        outcomes[damage.removesuffix('-failed')] = 'failure'
    combined = tmp_path / 'costflow-input-receipt.json'
    args = argparse.Namespace(input_receipt=tmp_path / 'costflow-input-result.json', sdk=sdk_path,
                                         outcomes=tmp_path / 'outcomes.json')
    args.outcomes.write_bytes(consumer.encoded({s: outcomes[s] for s in STEPS}))
    value = consumer.combine_receipts(args, prepared[0], prepared[1])
    if damage == 'message':
        value['sdk']['diagnostic']['message'] = PRIVATE_MARKER
    elif damage == 'ready-number':
        value['internal_input_inspection_ready'] = 1
    elif damage == 'scope-number':
        value['key_operations_performed'] = 0
    elif damage in {'stale-input', 'stale-sdk'}:
        value[damage.removeprefix('stale-')]['consumer']['run_id'] = 'old-run'
    elif damage == 'stage-number':
        value['sdk']['passed'] = 1
    elif damage == 'combine-failed':
        value['passed'] = value['internal_input_inspection_ready'] = True
    if damage != 'absent':
        combined.write_bytes(consumer.encoded(value))
    if damage == 'truncated':
        combined.write_text('{')
    elif damage == 'oversize':
        combined.write_text(' ' * 65537)
    elif damage == 'symlink':
        target = tmp_path / 'fixture-combined.json'
        combined.rename(target)
        combined.symlink_to(target)
    elif damage == 'target-collision':
        (tmp_path / 'costflow-public-upload.json').write_text('do not overwrite')
    result, bundle, paths = collector(tmp_path, prepared, outcomes)
    assert result.returncode == 0, result.stderr
    assert paths['ready'] == 'true' and bundle['passed'] is False and bundle['internal_input_inspection_ready'] is False
    if damage == 'target-collision':
        assert paths['path'].endswith('costflow-public-upload-failure.json')
        assert bundle['diagnostic']['predicate'] == 'PUBLIC_UPLOAD_RECEIPT_WRITE_FAILED'
    else:
        assert bundle['input']['passed'] is True and bundle['input']['sign_targets'][0]['pe']['certificate_table_absent'] is True


def test_exact_always_collector_can_upload_only_a_valid_positive_bundle(archive, prepared, tmp_path):
    assert inspect_cli(archive, prepared, tmp_path)[0] == 0
    sdk_path = tmp_path / 'costflow-input-sdk.json'
    sdk_path.write_bytes(consumer.encoded(sdk_receipt(prepared)))
    outcomes = {s: 'success' for s in (*STEPS, 'combine')}
    args = argparse.Namespace(input_receipt=tmp_path / 'costflow-input-result.json', sdk=sdk_path,
                                         outcomes=tmp_path / 'outcomes.json')
    args.outcomes.write_bytes(consumer.encoded({s: outcomes[s] for s in STEPS}))
    expected = consumer.encoded(consumer.combine_receipts(args, prepared[0], prepared[1]))
    (tmp_path / 'costflow-input-receipt.json').write_bytes(expected)
    result, bundle, paths = collector(tmp_path, prepared, outcomes, approved_hash=consumer.digest(expected))
    assert result.returncode == 0, result.stderr
    assert paths['ready'] == 'true' and bundle['passed'] is True and bundle['internal_input_inspection_ready'] is True


def test_exact_always_collector_reports_both_write_failures_without_messages(prepared, tmp_path):
    for name in ('costflow-public-upload.json', 'costflow-public-upload-failure.json'):
        (tmp_path / name).write_text('preserve existing output')
    result, value, paths = collector(tmp_path, prepared, {s: 'failure' for s in (*STEPS, 'combine')})
    assert result.returncode == 1 and not paths and value is None
    rows = [json.loads(s) for s in result.stdout.splitlines() if s.strip()]
    assert rows[0]['diagnostic']['predicate'] == 'PUBLIC_UPLOAD_RECEIPT_WRITE_FAILED'
    assert rows[1]['predicate'] == 'PUBLIC_UPLOAD_FALLBACK_WRITE_FAILED'


@pytest.mark.parametrize('id', ['pins', 'api'])
def test_exact_bootstrap_catch_keeps_typed_failure_and_never_credential_message(prepared, tmp_path, id):
    workflow = yaml.safe_load((consumer.ROOT / consumer.WORKFLOW).read_text())
    code = next(s['run'] for s in workflow['jobs']['input_inspection']['steps'] if s.get('id') == id)
    if id == 'api':
        code = 'function Invoke-RestMethod {throw $env:FIXTURE_PRIVATE}\n' + code
    env = {**prepared[1], 'RUNNER_TEMP': str(tmp_path), 'GH_TOKEN': PRIVATE_MARKER, 'FIXTURE_PRIVATE': PRIVATE_MARKER}
    if id == 'pins':
        env['FROZEN_IMPLEMENTATION_SHA'] = ''
    result = run_ps(tmp_path, code, env)
    assert result.returncode == 1 and PRIVATE_MARKER not in result.stdout + result.stderr
    name = 'pin' if id == 'pins' else id
    value = json.loads((tmp_path / ('costflow-' + name + '-failure.json')).read_bytes())
    assert value['exception_type'] and type(value['hresult']) is int
    assert value['stage'] == 'pins' if id == 'pins' else value['stage'].startswith('api-')
    result, bundle, _ = collector(tmp_path, prepared, {s: 'failure' for s in (*STEPS, 'combine')})
    assert result.returncode == 0 and bundle['diagnostics'][0]['hresult'] == value['hresult']


@pytest.mark.parametrize('id', ['pins', 'api', 'input', 'combine'])
def test_all_workflow_bootstrap_catches_keep_diagnostics_when_their_writer_fails(prepared, tmp_path, id):
    workflow = yaml.safe_load((consumer.ROOT / consumer.WORKFLOW).read_text())
    code = next(s['run'] for s in workflow['jobs']['input_inspection']['steps'] if s.get('id') == id)
    names = {'pins': 'costflow-pin-failure.json', 'api': 'costflow-api-failure.json',
             'input': 'costflow-input-result.json.failure.json', 'combine': 'costflow-combine-failure.json'}
    # A directory collision injects WriteAllText failure without mocking the production writer.
    (tmp_path / names[id]).mkdir()
    env = {**prepared[1], 'RUNNER_TEMP': str(tmp_path), 'GH_TOKEN': PRIVATE_MARKER, 'FIXTURE_PRIVATE': PRIVATE_MARKER,
           'STEP_CONTEXT': '{'}
    if id == 'pins':
        env['FROZEN_IMPLEMENTATION_SHA'] = ''
    elif id == 'api':
        code = 'function Invoke-RestMethod {throw $env:FIXTURE_PRIVATE}\n' + code
    result = run_ps(tmp_path, code, env)
    assert result.returncode == 1 and PRIVATE_MARKER not in result.stdout + result.stderr
    rows = [json.loads(s) for s in result.stdout.splitlines() if s.strip()]
    first = rows[0].get('diagnostic', rows[0])
    assert first['exception_type'] and type(first['hresult']) is int
    assert rows[1]['predicate'] in {'PIN_DIAGNOSTIC_WRITE_FAILED', 'API_DIAGNOSTIC_WRITE_FAILED', 'INSPECTION_BOOTSTRAP_RECEIPT_WRITE_FAILED'}
    assert rows[1]['exception_type'] and type(rows[1]['hresult']) is int


@pytest.mark.parametrize('name', ['costflow-preflight-result.json', 'costflow-combine-failure.json', 'costflow-input-receipt.json.failure.json'])
def test_exact_always_collector_includes_original_preflight_and_combination_diagnostic(prepared, tmp_path, name):
    failure = consumer.failed_result('approval', gate.PreparationError(PRIVATE_MARKER, 'JSON_SHA256_MISMATCH'))
    (tmp_path / name).write_bytes(consumer.encoded(failure['diagnostic'] if name.endswith('-failure.json') else failure))
    result, value, _ = collector(tmp_path, prepared, {s: 'failure' for s in (*STEPS, 'combine')})
    assert result.returncode == 0, result.stderr
    assert any(d['predicate'] == 'JSON_SHA256_MISMATCH' and d['stage'] == 'approval' for d in value['diagnostics'])


def test_collector_invalid_step_context_and_output_file_failure_are_public(prepared, tmp_path):
    result, value, _ = collector(tmp_path, prepared, {}, {'STEP_CONTEXT': '{'})
    assert result.returncode == 0 and value['passed'] is False
    assert value['diagnostics'][0]['stage'] == 'always-collector'
    (tmp_path / 'costflow-public-upload.json').unlink()
    output = tmp_path / 'unwritable-output'
    output.mkdir()
    result, _, _ = collector(tmp_path, prepared, {}, {'GITHUB_OUTPUT': str(output)})
    assert result.returncode == 1 and 'PUBLIC_UPLOAD_PATH_OUTPUT_FAILED' in result.stdout


@pytest.mark.parametrize('case', ['absent', 'duplicate', 'quoted-cn', 'trailing', 'wrong-tag', 'malformed'])
def test_subject_der_rejects_non_organization_display_spoof(case):
    def tlv(tag, value):
        return bytes([tag, len(value)]) + value
    def rdn(oid, value):
        return tlv(49, tlv(48, tlv(6, oid) + tlv(12, value)))
    microsoft = rdn(b'\x55\x04\x0a', b'Microsoft Corporation')
    der = {'absent': tlv(48, rdn(b'\x55\x04\x03', b'Microsoft Corporation')),
           'duplicate': tlv(48, microsoft + microsoft),
           'quoted-cn': tlv(48, rdn(b'\x55\x04\x03', b'Other, O=Microsoft Corporation, Else') + rdn(b'\x55\x04\x0a', b'Untrusted Corporation')),
           'trailing': tlv(48, microsoft) + b'\x00', 'wrong-tag': tlv(49, microsoft),
           'malformed': b'\x30\x82\xff\xff'}[case]
    with pytest.raises(gate.PreparationError):
        consumer.sdk_organization(der.hex())


@pytest.mark.parametrize('damage', ['minimal', 'nested-scope', 'changed-after-combine'])
def test_collector_requires_the_trusted_combiner_original_bytes(archive, prepared, tmp_path, damage):
    assert inspect_cli(archive, prepared, tmp_path)[0] == 0
    sdk_path = tmp_path / 'costflow-input-sdk.json'
    sdk_path.write_bytes(consumer.encoded(sdk_receipt(prepared)))
    outcomes = {s: 'success' for s in (*STEPS, 'combine')}
    args = argparse.Namespace(input_receipt=tmp_path / 'costflow-input-result.json', sdk=sdk_path, outcomes=tmp_path / 'outcomes.json')
    args.outcomes.write_bytes(consumer.encoded({s: outcomes[s] for s in STEPS}))
    value = consumer.combine_receipts(args, prepared[0], prepared[1])
    expected_hash = consumer.digest(consumer.encoded(value))
    if damage == 'minimal':
        for kind in ('input', 'sdk'):
            value[kind] = {k: v for k, v in value[kind].items() if k in {'passed', 'implementation', 'consumer', 'approval_sha256'}}
    elif damage == 'nested-scope':
        value['sdk']['key_operations_performed'] = True
    else:
        value['sdk']['tool']['sha256_before'] = 'f' * 64
    (tmp_path / 'costflow-input-receipt.json').write_bytes(consumer.encoded(value))
    result, bundle, _ = collector(tmp_path, prepared, outcomes, approved_hash=expected_hash)
    assert result.returncode == 0 and bundle['passed'] is False and bundle['internal_input_inspection_ready'] is False
    assert bundle['sdk']['key_operations_performed'] is False


@pytest.mark.parametrize('value', [PRIVATE_MARKER, 'CODE_WITH_BAD_PREDICATE'])
def test_negative_input_failure_code_is_fixed_and_matches_predicate_in_both_readbacks(prepared, tmp_path, value):
    negative = consumer.failed_result('archive', OSError(5, PRIVATE_MARKER))
    negative['failure_code'] = value
    path = tmp_path / 'costflow-input-result.json'
    path.write_bytes(consumer.encoded(negative))
    observed = consumer.read_stage_receipt(path, 'input', prepared[0], prepared[1])
    assert observed['passed'] is False and observed['diagnostic']['predicate'] == 'INSPECTION_FAILURE_CODE_REJECTED'
    assert PRIVATE_MARKER not in json.dumps(observed)
    result, bundle, _ = collector(tmp_path, prepared, {s: 'failure' for s in (*STEPS, 'combine')})
    assert result.returncode == 0 and bundle['input']['passed'] is False
    assert 'failure_code' not in bundle['input']


@pytest.mark.parametrize('damage', [None, 'basename', 'category', 'creator-number', 'creator-cap', 'attr-secret',
    'mode-disagrees', 'type-disagrees', 'derived-disagrees', 'dos-disagrees', 'predicate', 'message', 'missing',
    'compression-number', 'flags', 'name-hash', 'index', 'null-creator', 'path-number', 'path-absolute',
    'path-traversal', 'path-drive', 'path-control', 'path-private', 'path-device', 'path-too-long',
    'path-hash-disagrees', 'path-category-disagrees', 'path-basename-disagrees', 'path-private-hidden'])
def test_zip_rejection_facts_survive_both_public_readbacks_and_block_injection(prepared, tmp_path, damage):
    info = zipfile.ZipInfo('payload/CostFlow.exe')
    info.create_system = 0
    info.external_attr = 0xa1ff0000
    error = gate.PreparationError('INSPECTION_ZIP_SPECIAL_TYPE', 'INSPECTION_ZIP_SPECIAL_TYPE')
    error.public_zip_diagnostic = consumer.zip_facts('transport', info, 37, error.code)
    negative = consumer.failed_result('archive', error)
    facts = negative['zip_rejection']
    mutations = {'basename': ('safe_basename', PRIVATE_MARKER), 'category': ('member_category', PRIVATE_MARKER),
        'creator-number': ('create_system', True), 'creator-cap': ('create_system', 256),
        'attr-secret': ('external_attr_hex', PRIVATE_MARKER), 'mode-disagrees': ('mode_hex', '0x8180'),
        'type-disagrees': ('type_hex', '0x8000'), 'derived-disagrees': ('derived_type', 'regular'),
        'dos-disagrees': ('dos_attributes_hex', '0x0020'), 'predicate': ('predicate', 'OTHER_PREDICATE'),
        'message': ('message', PRIVATE_MARKER), 'compression-number': ('compression_method', False),
        'flags': ('flag_bits_hex', '0x00000'), 'name-hash': ('member_name_sha256', PRIVATE_MARKER),
        'index': ('member_index', -1), 'null-creator': ('create_system', None),
        'path-number': ('member_relative_path', True), 'path-absolute': ('member_relative_path', '/outside'),
        'path-traversal': ('member_relative_path', 'payload/../outside'),
        'path-drive': ('member_relative_path', 'payload/C:/outside'),
        'path-control': ('member_relative_path', 'payload/a\n.txt'),
        'path-private': ('member_relative_path', 'payload/private.pfx'),
        'path-private-hidden': ('member_relative_path', 'payload/.key'),
        'path-device': ('member_relative_path', 'payload/NUL.txt'),
        'path-too-long': ('member_relative_path', 'payload/' + 'a' * 241),
        'path-hash-disagrees': ('member_relative_path', 'payload/Other.exe'),
        'path-category-disagrees': ('member_category', 'source'),
        'path-basename-disagrees': ('safe_basename', 'source.zip')}
    if damage == 'missing':
        del facts['mode_hex']
    elif damage:
        key, value = mutations[damage]
        facts[key] = value
    path = tmp_path / 'costflow-input-result.json'
    path.write_bytes(consumer.encoded(negative))
    observed = consumer.read_stage_receipt(path, 'input', prepared[0], prepared[1])
    result, bundle, _ = collector(tmp_path, prepared, {s: 'failure' for s in (*STEPS, 'combine')})
    assert result.returncode == 0 and bundle['passed'] is False and bundle['internal_input_inspection_ready'] is False
    if damage is None:
        assert observed['zip_rejection'] == facts == bundle['input']['zip_rejection']
        assert facts['member_index'] == 37 and facts['derived_type'] == 'symlink'
    else:
        assert 'zip_rejection' not in observed and 'zip_rejection' not in bundle['input']
        assert bundle['input']['diagnostic']['predicate'] == 'STAGE_RECEIPT_UNAVAILABLE_OR_REJECTED'
    assert PRIVATE_MARKER not in consumer.encoded(observed).decode()


@pytest.mark.parametrize('name', ['payload/_internal/empty.txt', 'payload/_internal/资源 [shared]@2x+😀.png',
    'payload/' + '😀' * 230 + '/empty.txt', 'payload/r/' + 'a' * 228 + '/empty.txt',
    'source.zip', 'evidence/identity.json', 'package-metadata/[Content_Types].xml'])
def test_public_resource_paths_remain_locatable_in_both_negative_readbacks(prepared, tmp_path, name):
    info = zipfile.ZipInfo(name)
    info.create_system = 0
    info.external_attr = 0x81b60000
    error = gate.PreparationError('PACKAGED_MEMBER_BYTES', 'PACKAGED_MEMBER_BYTES')
    error.public_zip_diagnostic = consumer.zip_facts('transport', info, 987, error.code)
    negative = consumer.failed_result('archive', error)
    assert negative['zip_rejection']['member_relative_path'] == name
    path = tmp_path / 'costflow-input-result.json'
    path.write_bytes(consumer.encoded(negative))
    observed = consumer.read_stage_receipt(path, 'input', prepared[0], prepared[1])
    result, bundle, _ = collector(tmp_path, prepared, {s: 'failure' for s in (*STEPS, 'combine')})
    assert result.returncode == 0
    assert observed['zip_rejection'] == bundle['input']['zip_rejection'] == negative['zip_rejection']


@pytest.mark.parametrize('name', ['payload/../CostFlow.exe', 'payload/C:/CostFlow.exe', 'payload/a\n.txt',
    'payload/a\x00b.txt', 'payload/private.PFX', 'payload/private.pem', 'payload/NUL.txt',
    'payload/.pfx', 'payload/_internal/.key', 'payload/.pem',
    'payload/a. ', 'payload/' + 'a' * 241, 'arbitrary-user-content.txt'])
def test_unsafe_private_or_unrecognized_member_names_are_never_exported(name):
    info = zipfile.ZipInfo(name)
    facts = consumer.zip_facts('transport', info, 987, 'INSPECTION_ZIP_PATH')
    assert facts['member_relative_path'] is None and facts['safe_basename'] is None
    consumer.verify_zip_facts(facts, facts['predicate'])


@pytest.mark.parametrize('name', ['payload/.pfx', 'payload/_internal/.key', 'payload/.pem'])
def test_hidden_private_suffixes_are_rejected_before_reads_and_survive_both_sanitized_readbacks(prepared, tmp_path, name):
    path = tmp_path / 'private-synthetic.zip'
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr(name, b'public synthetic never a key')
    with pytest.raises(gate.PreparationError) as rejected:
        consumer.bounded_zip(path, 1, 1024, 'transport')
    assert rejected.value.code == 'INSPECTION_PRIVATE_MEMBER'
    negative = consumer.failed_result('archive', rejected.value)
    assert negative['zip_rejection']['member_relative_path'] is None
    stage = tmp_path / 'costflow-input-result.json'
    stage.write_bytes(consumer.encoded(negative))
    observed = consumer.read_stage_receipt(stage, 'input', prepared[0], prepared[1])
    result, bundle, _ = collector(tmp_path, prepared, {s: 'failure' for s in (*STEPS, 'combine')})
    assert result.returncode == 0
    assert observed['zip_rejection'] == bundle['input']['zip_rejection'] == negative['zip_rejection']


def test_actual_python_combine_emits_only_its_original_verified_byte_hash(archive, prepared, tmp_path, capsys):
    assert inspect_cli(archive, prepared, tmp_path)[0] == 0
    capsys.readouterr()
    sdk_path = tmp_path / 'costflow-input-sdk.json'
    sdk_path.write_bytes(consumer.encoded(sdk_receipt(prepared)))
    outcomes = tmp_path / 'outcomes.json'
    outcomes.write_bytes(consumer.encoded({s: 'success' for s in STEPS}))
    path = tmp_path / 'costflow-input-receipt.json'
    assert consumer.main(['combine', *prepared[2], '--input-receipt', str(tmp_path / 'costflow-input-result.json'),
                          '--sdk', str(sdk_path), '--outcomes', str(outcomes), '--receipt', str(path)]) == 0
    seal = json.loads(capsys.readouterr().out)
    assert seal == {'combined_receipt_sha256': gate._sha256(path)}


def test_exact_combine_step_publishes_python_expectation_and_never_reseals_a_later_file(prepared, tmp_path):
    workflow = yaml.safe_load((consumer.ROOT / consumer.WORKFLOW).read_text())
    code = next(s['run'] for s in workflow['jobs']['input_inspection']['steps'] if s.get('id') == 'combine')
    # Deliberately different later file contents: shell must carry the producer's expected digest.
    original = b'public-original-verified-combined-result'
    harness = '''function python {
      [IO.File]::WriteAllText((Join-Path $env:RUNNER_TEMP 'costflow-input-receipt.json'),'public-later-corrupt-file')
      $global:LASTEXITCODE=0
      Write-Output ('{"combined_receipt_sha256":"'+$env:EXPECTED_COMBINED_HASH+'"}')
    }
    ''' + code
    output = tmp_path / 'step-output.txt'
    result = run_ps(tmp_path, harness, {**prepared[1], 'RUNNER_TEMP': str(tmp_path), 'GITHUB_OUTPUT': str(output),
                    'EXPECTED_COMBINED_HASH': consumer.digest(original),
                    'STEP_CONTEXT': json.dumps({s: {'outcome': 'success'} for s in STEPS})})
    assert result.returncode == 0, result.stderr
    assert output.read_text().strip() == 'receipt_sha256=' + consumer.digest(original)
    assert consumer.digest(original) != gate._sha256(tmp_path / 'costflow-input-receipt.json')

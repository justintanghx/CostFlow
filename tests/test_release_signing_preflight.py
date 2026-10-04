"""Offline synthetic counterexamples; no key, signature or runtime CI qualification."""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

from scripts import release_signing_preflight as gate

ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = ROOT / "scripts/cloud_signing_policy.json"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def row(path, root):
    return {"path": path.relative_to(root).as_posix(), "bytes": path.stat().st_size,
            "sha256": digest(path)}


@pytest.fixture
def prepared(tmp_path):
    policy = json.loads(POLICY_PATH.read_text())
    directory = tmp_path / "unsigned"
    directory.mkdir()
    main = directory / "CostFlow.exe"
    main.write_bytes(b"synthetic unsigned PE placeholder; never executed")
    data = directory / "data.json"
    data.write_text('{"synthetic":true}')
    archive = tmp_path / "source.zip"
    archive.write_bytes(b"synthetic source archive placeholder; no source qualification")
    manifest = {
        "schema": "costflow.cloud_signing_input.v1", "source": copy.deepcopy(policy["source"]),
        "recipe_sha256": copy.deepcopy(policy["recipe_sha256"]),
        "build": {"repository": gate.REPOSITORY, "event": "workflow_dispatch", "actor": "justintanghx",
                  "workflow_commit": "a" * 40, "run_id": "123", "run_attempt": 1, "platform": "win32",
                  "tools": {"python": "3.13.7", "pyinstaller": "6.15.0", "vpk": "0.0.1298",
                            "inno_setup": "6.4.0"}},
        "source_archive": {"bytes": archive.stat().st_size, "sha256": digest(archive)},
        "files": [row(main, directory), row(data, directory)], "sign_targets": ["CostFlow.exe"],
    }
    return policy, manifest, directory, archive


def test_exact_reviewed_input_stays_disabled(prepared):
    result = gate.verify_input(*prepared)
    assert result["unsigned_bytes_match"] is True and result["file_count"] == 2
    assert result["build_provenance_authenticated"] is False
    assert all(result[key] is False for key in gate._disabled())


@pytest.mark.parametrize('name', ['empty.txt', 'nested/empty.py', '资源 [shared]@2x+.png'])
def test_empty_resource_retains_exact_empty_hash_in_signing_and_package_readback(prepared, tmp_path, name):
    policy, manifest, directory, archive = prepared
    resource = directory / name
    resource.parent.mkdir(parents=True, exist_ok=True)
    resource.write_bytes(b'')
    manifest['files'].append(row(resource, directory))
    assert gate.verify_input(policy, manifest, directory, archive)['unsigned_bytes_match']
    package = tmp_path / 'transport.zip'
    with zipfile.ZipFile(package, 'w') as z:
        for item in manifest['files']:
            z.write(directory / item['path'], 'payload/' + item['path'])
    result = gate.verify_packaged_tree(manifest, package, 'transport')
    assert result['packaged_tree_matches'] and not result['receipt_authenticated']
    assert not any(result[k] for k in gate._disabled())
    manifest['files'][-1]['sha256'] = 'f' * 64
    with pytest.raises(gate.PreparationError) as rejected:
        gate.verify_packaged_tree(manifest, package, 'transport')
    assert rejected.value.code == 'INVENTORY_HASH_REJECTED'


@pytest.mark.parametrize('name,size', [('empty.EXE', 0), ('empty.dll', 0), ('empty.pyd', 0),
    ('empty.sys', 0), ('resource.txt', -1), ('resource.txt', True), ('resource.txt', 0.0)])
def test_empty_native_and_invalid_sizes_keep_fixed_locatable_rejections(name, size):
    with pytest.raises(gate.PreparationError) as rejected:
        gate._declared_inventory([{'path': name, 'bytes': size, 'sha256': hashlib.sha256(b'').hexdigest()}])
    assert rejected.value.code == 'INVENTORY_SIZE_REJECTED'
    facts = rejected.value.public_inventory_diagnostic
    assert facts['relative_path'] == name
    assert facts['actual_bytes'] == (size if type(size) is int else None)


def test_source_proven_inventory_helpers_and_unrelated_trust_extensions_preserved():
    source = '550d14fbfb4d90867b66c639fff75237c456020d'
    raw = subprocess.check_output(['git', 'show', source + ':scripts/release_signing_preflight.py'], cwd=ROOT)
    baseline = subprocess.check_output(['git', 'show', '2d4fb0e181bd8ab12d9b206a2d17b911bd06611d:scripts/release_signing_preflight.py'], cwd=ROOT)
    def definitions(text):
        return {node.name: ast.dump(node, include_attributes=False) for node in ast.parse(text).body
                if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
    before, frozen, current = definitions(baseline), definitions(raw), definitions(Path(gate.__file__).read_bytes())
    for name in ('_inventory_path_error', '_inventory_diagnostic', '_inventory_size_error', '_declared_inventory', '_input_contract'):
        assert current[name] == frozen[name], name
    # The internal adapter mechanically shares the original native authority
    # and readback conditions. Product wrappers retain their strict input gate;
    # expand the helpers and compare every original assertion, rather than
    # requiring the old functions to remain physically monolithic.
    nodes = {n.name: n for n in ast.parse(Path(gate.__file__).read_bytes()).body if isinstance(n, ast.FunctionDef)}
    old_nodes = {n.name: n for n in ast.parse(baseline).body if isinstance(n, ast.FunctionDef)}
    class ProductDefaults(ast.NodeTransformer):
        def visit_Name(self, node):
            return ast.Constant('refs/heads/cloud/signing-owner-activation' if node.id == 'expected_ref'
                                else 'costflow.cloud_signing_readback.v2') if node.id in {'expected_ref', 'internal_schema'} else node
    def conditions(node):
        return {ast.dump(ProductDefaults().visit(ast.parse(ast.unparse(n)).body[0]), include_attributes=False)
                for n in ast.walk(node) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
                and isinstance(n.value.func, ast.Name) and n.value.func.id == '_require'}
    for name, shared in [('verify_approval', 'verify_owner_authority'), ('verify_readback', '_verify_readback_records')]:
        assert conditions(old_nodes[name]) <= conditions(nodes[name]) | conditions(nodes[shared]), name
        assert '_input_contract' in ast.unparse(nodes[name])
    changes = {name for name in current if before.get(name) != current[name]}
    assert changes == {'_inventory_path_error', '_inventory_diagnostic', '_inventory_size_error',
                       '_declared_inventory', '_input_contract', 'verify_packaged_tree', 'verify_approval',
                       'verify_readback', 'verify_publication', 'verify_owner_authority',
                       '_verify_readback_records', '_verify_publication_result'}


@pytest.mark.parametrize("field,value", [
    ("commit", "a" * 40), ("tree", "a" * 40), ("release_version", "2.4.7"),
    ("python", "3.13.8"), ("lock_manifest_sha256", "a" * 64),
])
def test_other_source_or_lock_cannot_be_relabelled(prepared, field, value):
    prepared[1]["source"][field] = value
    with pytest.raises(gate.PreparationError, match="binding"):
        gate.verify_input(*prepared)


@pytest.mark.parametrize("field,value", [
    ("event", "pull_request"), ("event", "pull_request_target"), ("event", "workflow_run"),
    ("actor", "collaborator"), ("repository", "other/CostFlow"), ("run_attempt", 2),
    ("run_attempt", True), ("run_id", "latest"), ("platform", "linux"), ("workflow_commit", "main"),
])
def test_untrusted_or_mutable_build_identity_refused(prepared, field, value):
    prepared[1]["build"][field] = value
    with pytest.raises(gate.PreparationError):
        gate.verify_input(*prepared)


@pytest.mark.parametrize("change", ["tamper", "extra", "missing", "archive", "recipe", "target"])
def test_exact_bytes_inventory_recipe_and_target_gate(prepared, change):
    _, manifest, directory, archive = prepared
    if change == "tamper":
        (directory / "CostFlow.exe").write_bytes(b"changed")
    elif change == "extra":
        (directory / "unexpected.dll").write_bytes(b"extra")
    elif change == "missing":
        (directory / "data.json").unlink()
    elif change == "archive":
        archive.write_bytes(b"other archive")
    elif change == "recipe":
        manifest["recipe_sha256"]["CostFlow.spec"] = "a" * 64
    else:
        manifest["sign_targets"] = ["data.json"]
    with pytest.raises(gate.PreparationError):
        gate.verify_input(*prepared)


@pytest.mark.parametrize("name", ["../CostFlow.exe", "/CostFlow.exe", "C:/CostFlow.exe",
                                "file:stream", "./CostFlow.exe", "dir//a", "dir\\a", "a. "])
def test_windows_path_escape_and_aliases_refused(prepared, name):
    prepared[1]["files"][0]["path"] = name
    with pytest.raises(gate.PreparationError):
        gate.verify_input(*prepared)


def test_case_collision_and_private_file_refused(prepared):
    policy, manifest, directory, archive = prepared
    manifest["files"].append({**manifest["files"][0], "path": "costflow.EXE"})
    with pytest.raises(gate.PreparationError, match="overlap"):
        gate.verify_input(policy, manifest, directory, archive)
    manifest["files"].pop()
    private = directory / "synthetic.pfx"
    private.write_bytes(b"fake test bytes only")
    manifest["files"].append(row(private, directory))
    with pytest.raises(gate.PreparationError, match="Private"):
        gate.verify_input(policy, manifest, directory, archive)


def test_symlink_and_hardlink_inputs_refused(prepared, tmp_path):
    policy, manifest, directory, archive = prepared
    link = directory / "link.exe"
    link.symlink_to(directory / "CostFlow.exe")
    with pytest.raises(gate.PreparationError):
        gate.verify_input(policy, manifest, directory, archive)
    link.unlink()
    os.link(directory / "CostFlow.exe", tmp_path / "alias.exe")
    with pytest.raises(gate.PreparationError, match="Ordinary"):
        gate.verify_input(policy, manifest, directory, archive)


@pytest.mark.parametrize("change", ["enable", "budget", "key", "environment", "signer", "root",
                                   "timestamp", "bool_alias", "promotion"])
def test_policy_cannot_enable_actions_or_replace_identity(prepared, change):
    policy = prepared[0]
    if change == "enable":
        policy["enabled"] = True
    elif change == "budget":
        policy["execution"]["max_incremental_usd"] = 1
    elif change == "key":
        policy["execution"]["key_handoff_approved"] = True
    elif change == "environment":
        policy["execution"]["environment_reviewers_assumed"] = True
    elif change == "signer":
        policy["signer"]["thumbprint"] = "A" * 40
    elif change == "root":
        policy["signer"]["root_sha256"] = "a" * 64
    elif change == "timestamp":
        policy["timestamp"]["required"] = False
    elif change == "bool_alias":
        policy["execution"]["workflow_enabled"] = 0
    else:
        policy["promotion"]["enabled"] = True
    with pytest.raises(gate.PreparationError):
        gate.verify_input(*prepared)


@pytest.fixture
def readback(prepared, tmp_path):
    directory = tmp_path / "readback"
    directory.mkdir()
    main = directory / "CostFlow.exe"
    main.write_bytes(b"synthetic signed PE placeholder; no cryptography performed")
    (directory / "data.json").write_bytes((prepared[2] / "data.json").read_bytes())
    signature = {
        "path": "CostFlow.exe", "sha256": digest(main), "signer": copy.deepcopy(gate.SIGNER),
        "code_signing_eku": True, "authenticode": "Valid", "native_trust": True,
        "signtool_exit_code": 0, "timestamp": {"protocol": "RFC3161", "digest": "sha256",
        "verified": True, "authority_certificate_sha256": "b" * 64, "utc": "2026-10-03T00:00:00Z"},
    }
    receipt = {"schema": "costflow.cloud_signing_readback.v1", "source": prepared[0]["source"],
               "unsigned_manifest_sha256": "c" * 64,
               "files": [row(main, directory), row(directory / "data.json", directory)],
               "signatures": [signature]}
    return prepared[0], receipt, directory, prepared[1], "c" * 64


def test_readback_consistency_is_not_native_qualification(readback):
    result = gate.verify_readback(*readback)
    assert result["signed_bytes_match"] is True
    assert result["signature_receipt_consistent"] is True and result["receipt_authenticated"] is False
    assert all(result[key] is False for key in gate._disabled())


@pytest.mark.parametrize("change", ["digest", "signer", "cms_only", "native_trust", "warning",
                                   "no_timestamp", "bad_timestamp", "date_only", "no_signature",
                                   "uncovered", "omission", "non_target", "substitute"])
def test_readback_rejects_wrong_bytes_signer_trust_or_timestamp(readback, change):
    _, receipt, directory, _, _ = readback
    signature = receipt["signatures"][0]
    if change == "digest":
        (directory / "CostFlow.exe").write_bytes(b"tampered")
    elif change == "signer":
        signature["signer"] = {**signature["signer"], "certificate_sha256": "a" * 64}
    elif change == "cms_only":
        signature["authenticode"] = "CMS passed"
    elif change == "native_trust":
        signature["native_trust"] = False
    elif change == "warning":
        signature["signtool_exit_code"] = 2
    elif change == "no_timestamp":
        signature["timestamp"]["verified"] = False
    elif change == "bad_timestamp":
        signature["timestamp"]["utc"] = "badZ"
    elif change == "date_only":
        signature["timestamp"]["utc"] = "2026-10-03Z"
    elif change == "no_signature":
        receipt["signatures"] = []
    elif change == "uncovered":
        extra = directory / "Setup.exe"
        extra.write_bytes(b"uncovered PE")
        receipt["files"].append(row(extra, directory))
    elif change == "omission":
        (directory / "data.json").unlink()
        receipt["files"].pop()
    elif change == "non_target":
        data = directory / "data.json"
        data.write_bytes(b"changed data")
        receipt["files"][1] = row(data, directory)
    else:
        (directory / "CostFlow.exe").rename(directory / "Other.exe")
        receipt["files"][0]["path"] = "Other.exe"
        signature["path"] = "Other.exe"
    with pytest.raises(ValueError):
        gate.verify_readback(*readback)


def test_every_approved_target_requires_its_own_signature(readback, prepared):
    _, receipt, directory, unsigned, _ = readback
    target = prepared[2] / "Owned.dll"
    target.write_bytes(b"synthetic second owned PE")
    unsigned["files"].append(row(target, prepared[2]))
    unsigned["sign_targets"].append("Owned.dll")
    signed = directory / "Owned.dll"
    signed.write_bytes(b"synthetic second signed PE")
    receipt["files"].append(row(signed, directory))
    with pytest.raises(gate.PreparationError, match="target coverage"):
        gate.verify_readback(*readback)


def test_unchanged_dependency_is_preserved_without_counter_signing(readback, prepared):
    _, receipt, directory, unsigned, _ = readback
    dependency = prepared[2] / "Dependency.dll"
    dependency.write_bytes(b"synthetic unchanged third party dependency")
    unsigned["files"].append(row(dependency, prepared[2]))
    signed = directory / "Dependency.dll"
    signed.write_bytes(dependency.read_bytes())
    receipt["files"].append(row(signed, directory))
    assert gate.verify_readback(*readback)["signed_bytes_match"] is True
    receipt["signatures"].append({**copy.deepcopy(receipt["signatures"][0]),
                                  "path": "Dependency.dll", "sha256": digest(signed)})
    with pytest.raises(gate.PreparationError, match="target coverage"):
        gate.verify_readback(*readback)


def test_cli_readback_reloads_hash_selected_unsigned_manifest(readback, tmp_path, capsys):
    policy, receipt, directory, unsigned, _ = readback
    policy_path = tmp_path / "policy.json"
    unsigned_path = tmp_path / "unsigned.json"
    receipt_path = tmp_path / "receipt.json"
    policy_path.write_text(json.dumps(policy))
    unsigned_path.write_text(json.dumps(unsigned))
    receipt["unsigned_manifest_sha256"] = digest(unsigned_path)
    receipt_path.write_text(json.dumps(receipt))
    args = ["readback", "--policy", str(policy_path), "--policy-sha256", digest(policy_path),
            "--manifest", str(receipt_path), "--manifest-sha256", digest(receipt_path),
            "--artifact-root", str(directory), "--unsigned-manifest", str(unsigned_path),
            "--unsigned-manifest-sha256", digest(unsigned_path)]
    assert gate.main(args) == 0
    assert json.loads(capsys.readouterr().out)["receipt_authenticated"] is False
    unsigned["sign_targets"].append("Dependency.dll")
    unsigned_path.write_text(json.dumps(unsigned))
    assert gate.main(args) == 2
    assert json.loads(capsys.readouterr().out)["signing_allowed"] is False


def test_cli_checks_independently_selected_hashes_and_never_exposes_payload(prepared, tmp_path, capsys):
    policy, manifest, directory, archive = prepared
    policy_path = tmp_path / "policy.json"
    manifest_path = tmp_path / "unsigned.json"
    policy_path.write_text(json.dumps(policy))
    manifest_path.write_text(json.dumps(manifest))
    args = ["input", "--policy", str(policy_path), "--policy-sha256", digest(policy_path),
            "--manifest", str(manifest_path), "--manifest-sha256", digest(manifest_path),
            "--artifact-root", str(directory), "--source-archive", str(archive)]
    assert gate.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["unsigned_bytes_match"] is True and result["signing_allowed"] is False
    manifest_path.write_text('{"sensitive-test-sentinel":true}')
    assert gate.main(args) == 2
    output = capsys.readouterr().out
    assert "sensitive-test-sentinel" not in output and str(tmp_path) not in output


def test_duplicate_json_fields_rejected(tmp_path):
    path = tmp_path / "duplicate.json"
    path.write_text('{"enabled":true,"enabled":false}')
    with pytest.raises(gate.PreparationError, match="Duplicate"):
        gate._json(path, digest(path))


def test_policy_pins_match_exact_integration_git_objects():
    policy = json.loads(POLICY_PATH.read_text())
    gate.check_policy(policy)
    source = policy["source"]
    commit = source["commit"]
    tree = subprocess.check_output(["git", "rev-parse", f"{commit}^{{tree}}"], cwd=ROOT).decode().strip()
    assert tree == source["tree"]
    for name, expected in {**policy["recipe_sha256"],
                           "requirements/cloud-locks.json": source["lock_manifest_sha256"]}.items():
        raw = subprocess.check_output(["git", "show", f"{commit}:{name}"], cwd=ROOT)
        assert hashlib.sha256(raw).hexdigest() == expected
    assert POLICY_PATH.parent == ROOT / "scripts"  # Outside Actions' recognized workflow directory.
    # The later prepared-byte path is manual-only and literally disabled.
    workflow = (ROOT / ".github/workflows/cloud-signing-prepared.yml").read_text()
    assert "false && github.repository" in workflow and "  workflow_dispatch:" in workflow
    approval = json.loads((ROOT / "scripts/cloud_signing_approval.json").read_text())
    assert approval["enabled"] is False and approval["custody"]["approved"] is False


@pytest.mark.parametrize("name", ["_internal/PyQt6/Qt6/qml/QtQuick/Controls/designer/images/button-icon@2x.png", "_internal/PyQt6/Qt6/qml/QtQuick/Dialogs/quickimpl/qml/+Fusion/ColorDialog.qml", "_internal/public/资源 (1) [shared]@2x+.png"])
def test_real_qt_resources_keep_exact_names_and_full_transport_readback(tmp_path, name):
    from scripts import cloud_unsigned_product as product

    payload = tmp_path / "payload"
    resource = payload / name
    resource.parent.mkdir(parents=True)
    resource.write_bytes(b"synthetic contents at an actual locked Qt filename")
    source = tmp_path / "source.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("public.txt", "synthetic source")
    rows = gate.inventory_rows(payload)
    transport = tmp_path / "transport.zip"
    product.make_transport(transport, payload, source, {"experiment.json": b"{}"}, rows)
    with zipfile.ZipFile(transport) as archive:
        assert archive.read("payload/" + name) == resource.read_bytes()


@pytest.mark.parametrize("name,reason", [("C:/private/place", "absolute_drive_stream_or_separator"), ("../private/place", "empty_or_traversal_component"), ("dir/file:stream", "absolute_drive_stream_or_separator"), ("dir/NUL .txt", "windows_device_name"), ("dir/name. ", "trailing_dot_or_space"), ("dir/name?@2x.png", "windows_reserved_character"), ("dir/name\n.png", "windows_reserved_character")])
def test_public_inventory_diagnostic_keeps_windows_rejections_and_hides_host_paths(name, reason):
    from scripts import cloud_unsigned_product as product

    with pytest.raises(gate.PreparationError) as caught:
        gate._declared_inventory([{"path": name, "bytes": 1, "sha256": "a" * 64}])
    result = product.failure_result(caught.value)
    assert result["inventory_diagnostic"]["reason"] == reason
    if "private/place" in name or ":" in name or "\n" in name:
        assert result["inventory_diagnostic"]["relative_path"] is None
        assert name not in json.dumps(result)
    else:
        assert result["inventory_diagnostic"]["relative_path"] == name
    assert result["passed"] is False and not any(result[key] for key in product.FALSE_FLAGS)


@pytest.mark.parametrize("name", ["dir/COM¹.txt", "dir/LPT³.dll", "dir/file|name", 'dir/file"name', "dir/<name>", "dir/file*.dll", "dir/file\x00name"])
def test_windows_forbidden_characters_and_superscript_devices_remain_blocked(name):
    with pytest.raises(gate.PreparationError):
        gate._declared_inventory([{"path": name, "bytes": 1, "sha256": "a" * 64}])

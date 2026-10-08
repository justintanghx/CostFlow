"""New synthetic contracts only; no Windows, installer, store, network or owner key."""

import base64
import copy
import datetime
import hashlib
import json
import os
import subprocess
import zipfile
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives.serialization import Encoding, pkcs7
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from scripts import cloud_windows_historical_diagnostic as diagnostic


def descriptor(path):
    return {"name": path.name, "bytes": path.stat().st_size,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


@pytest.fixture
def proof(monkeypatch):
    root = b"synthetic-public-root-not-a-certificate"
    monkeypatch.setattr(diagnostic, "ROOT_SHA256", hashlib.sha256(root).hexdigest())
    row = {"bytes": 10, "sha256": "a" * 64, **dict.fromkeys(diagnostic.CHECKS, True)}
    return {"schema": diagnostic.PROOF_SCHEMA, "product_source": diagnostic.PRODUCT_SOURCE,
            "root_der_base64": base64.b64encode(root).decode(),
            "files": {role: copy.deepcopy(row) for role in ("setup", "image", "updater")}}


def test_requires_positive_external_proof_for_every_executed_pe(proof):
    assets = {"setup": {"bytes": 10, "sha256": "a" * 64}}
    assert diagnostic.validate_proof(proof, assets) is proof


@pytest.mark.parametrize("mutation", ["wrong-source", "unknown-role", "missing-image", "size-bool",
                                     "hash", "wrong-setup", "root", "base64", *sorted(diagnostic.CHECKS)])
def test_rejects_unbound_or_incomplete_public_proof(proof, mutation):
    assets = {"setup": {"bytes": 10, "sha256": "a" * 64}}
    if mutation == "wrong-source":
        proof["product_source"] = "6" * 40
    elif mutation == "unknown-role":
        proof["files"]["new-candidate"] = proof["files"]["image"]
    elif mutation == "missing-image":
        del proof["files"]["image"]
    elif mutation == "size-bool":
        proof["files"]["updater"]["bytes"] = True
    elif mutation == "hash":
        proof["files"]["image"]["sha256"] = "not-a-hash"
    elif mutation == "wrong-setup":
        assets["setup"]["sha256"] = "b" * 64
    elif mutation == "root":
        proof["root_der_base64"] = base64.b64encode(b"other-root").decode()
    elif mutation == "base64":
        proof["root_der_base64"] = "not base64"
    else:
        proof["files"]["image"][mutation] = 1
    with pytest.raises(RuntimeError):
        diagnostic.validate_proof(proof, assets)


def test_separate_acquired_paths_preserve_original_binary_and_do_not_copy(tmp_path, proof, monkeypatch):
    acquired = tmp_path / "acquired"
    acquired.mkdir()
    assets = {}
    for role in diagnostic.ROLE_IDS:
        path = acquired / (role + ".bin")
        path.write_bytes(b"synthetic-" + role.encode())
        assets[role] = descriptor(path)
    known = {asset_id: copy.deepcopy(assets[role]) for role, asset_id in diagnostic.ROLE_IDS.items()}
    monkeypatch.setattr(diagnostic.cloud_release_assets, "known_asset", lambda asset_id: known[asset_id])
    for key in ("bytes", "sha256"):
        proof["files"]["setup"][key] = assets["setup"][key]
    proof_file = tmp_path / "public-proof.json"
    proof_file.write_text(json.dumps(proof))
    assets["proof"] = descriptor(proof_file)
    freeze = tmp_path / "freeze.json"
    freeze.write_text(json.dumps({"schema": diagnostic.SCHEMA, "ready": True,
                                 "source": {"commit": "1" * 40, "tree": "2" * 40},
                                 "product_source": diagnostic.PRODUCT_SOURCE, "assets": assets}))
    context = diagnostic.validate(freeze, descriptor(freeze)["sha256"], acquired)
    assert context["files"]["setup"] == acquired / "setup.bin"
    assert not (tmp_path / "setup.bin").exists()
    assets["setup"]["name"] = "CostFlow-Full-Setup-2.4.6.exe"
    freeze.write_text(json.dumps({**context["freeze"], "assets": assets}))
    with pytest.raises(RuntimeError, match="immutable inventory"):
        diagnostic.validate(freeze, descriptor(freeze)["sha256"], acquired)


@pytest.mark.parametrize("invalid", ["symlink", "oversized", "sha"])
def test_freeze_rejected_before_digest_reads_input(tmp_path, monkeypatch, invalid):
    freeze = tmp_path / "freeze.json"
    sha = "a" * 64
    if invalid == "symlink":
        target = tmp_path / "synthetic-target"
        target.write_text("{}")
        freeze.symlink_to(target)
    else:
        freeze.write_bytes(b" " * (65537 if invalid == "oversized" else 2))
        if invalid == "sha":
            sha = "not-a-sha"
    monkeypatch.setattr(diagnostic.acceptance, "digest",
                        lambda _: pytest.fail("Invalid freeze must not be read or hashed"))
    with pytest.raises(RuntimeError, match="Bounded literal freeze"):
        diagnostic.validate(freeze, sha)


@pytest.mark.parametrize("mutation", [None, "runtime", "version", "duplicate", "size", "missing"])
def test_package_identity_and_no_runtime_installer_are_checked_before_setup(tmp_path, mutation):
    manifest = ("<package xmlns='urn:synthetic'><metadata><id>CostFlow</id><version>2.4.6</version>"
                "<mainExe>CostFlow.exe</mainExe><runtimeDependencies></runtimeDependencies></metadata></package>")
    if mutation == "runtime":
        manifest = manifest.replace("<runtimeDependencies>", "<runtimeDependencies>synthetic-runtime")
    elif mutation == "version":
        manifest = manifest.replace("2.4.6", "2.4.5")
    elif mutation == "duplicate":
        manifest = manifest.replace("</metadata>", "<id>CostFlow</id></metadata>")
    elif mutation == "size":
        manifest += " " * 65537
    archive_file = tmp_path / "synthetic.nupkg"
    with zipfile.ZipFile(archive_file, "w") as archive:
        if mutation != "missing":
            archive.writestr("CostFlow.nuspec", manifest)
    with zipfile.ZipFile(archive_file) as archive:
        if mutation is None:
            assert diagnostic.package_manifest(archive)["runtime_dependencies"] == "none"
        else:
            with pytest.raises(RuntimeError):
                diagnostic.package_manifest(archive)


@pytest.mark.parametrize("version", ["2.4.6", "2.4.5"])
def test_namespaced_installed_version_metadata_does_not_hide_version(tmp_path, version):
    path = tmp_path / "sq.version"
    path.write_text(f'<package xmlns="urn:synthetic"><metadata><version>{version}</version></metadata></package>')
    if version == "2.4.6":
        assert diagnostic.installed_version(path) == version
    else:
        with pytest.raises(RuntimeError, match="install.version"):
            diagnostic.installed_version(path)


def test_child_environment_never_inherits_credentials_or_qt_offscreen(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic-secret")
    monkeypatch.setenv("COSTFLOW_AUTH_TOKEN", "synthetic-secret")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("PATH", "synthetic-path")
    env = diagnostic.environment()
    assert env["PATH"] == "synthetic-path"
    assert "GITHUB_TOKEN" not in env and "COSTFLOW_AUTH_TOKEN" not in env
    assert "QT_QPA_PLATFORM" not in env


def element(**changes):
    return {"type": "Edit", "selector": "txt-synthetic-1234", "isOffscreen": False,
            "isEnabled": True, "width": 120, "height": 32, **changes}


def tree(elements):
    return {"windows": [{"hwnd": 123, "elements": elements}]}


def test_discovers_real_value_in_nested_uia_children():
    data = tree([{"children": [{"children": [element()]}]}])
    result = diagnostic.select_username(data, lambda selector, *_: {"elementId": selector, "text": diagnostic.acceptance.USERNAME})
    assert result["selector"] == "txt-synthetic-1234" and result["hwnd"] == 123


@pytest.mark.parametrize("change", [{"isOffscreen": True}, {"isEnabled": False}, {"isPassword": True},
                                   {"width": True}, {"width": float("nan")}, {"height": float("inf")},
                                   {"width": "120"}, {"height": 0}, {"type": "Button"}])
def test_hidden_ambiguous_or_invalid_controls_do_not_establish_selector(change):
    with pytest.raises(LookupError):
        diagnostic.select_username(tree([element(**change)]), lambda selector, *_: {"elementId": selector, "text": diagnostic.acceptance.USERNAME})


def test_duplicate_prefilled_controls_fail_without_positional_fallback():
    with pytest.raises(RuntimeError, match="uia.unique"):
        diagnostic.select_username(tree([element(), element()]), lambda selector, *_: {"elementId": selector, "text": diagnostic.acceptance.USERNAME})


@pytest.mark.parametrize("data", [{}, {"windows": None}, {"windows": [None]},
                                 tree([None]), tree([{"children": None}]),
                                 {"windows": [{"hwnd": True, "elements": []}]}])
def test_malformed_native_envelopes_raise_classified_failure(data):
    with pytest.raises(RuntimeError):
        list(diagnostic.tree_elements(data))


def test_nested_native_tree_is_bounded():
    data = element()
    for _ in range(34):
        data = {"children": [data]}
    with pytest.raises(RuntimeError, match="uia.tree_depth"):
        list(diagnostic.tree_elements(tree([data])))


@pytest.mark.parametrize("mutation", [None, "wrong-parent", "wrong-source", "wrong-profile",
                                     "wrong-challenge", "existing-seed", "unowned-read"])
def test_profile_ownership_rejects_unrelated_profile_before_database_access(tmp_path, mutation):
    data = tmp_path / "synthetic-profile"
    source = {"commit": "1" * 40, "tree": "2" * 40}
    owner = {"source": source, "parent_pid": os.getppid(), "data": str(data), "challenge": "a" * 32}
    if mutation == "wrong-parent":
        owner["parent_pid"] += 1
    elif mutation == "wrong-source":
        owner["source"] = {"commit": "3" * 40, "tree": "2" * 40}
    elif mutation == "wrong-profile":
        owner["data"] = str(tmp_path / "unrelated-profile")
    elif mutation == "wrong-challenge":
        owner["challenge"] = "not-a-task-owner"
    if mutation in {"existing-seed", "unowned-read"}:
        data.mkdir()
        (data / "unrelated-user-file").write_text("synthetic unrelated marker")
    marker = tmp_path / "owner.json"
    marker.write_text(json.dumps(owner))
    sha256 = descriptor(marker)["sha256"]
    if mutation is None:
        assert diagnostic.profile_ownership(data, marker, sha256, source, True) == owner
        data.mkdir()
        (data / ".historical-diagnostic-owner").write_text(owner["challenge"])
        assert diagnostic.profile_ownership(data, marker, sha256, source, False) == owner
    else:
        with pytest.raises(RuntimeError):
            diagnostic.profile_ownership(data, marker, sha256, source, mutation != "unowned-read")


def test_linux_cannot_execute_historical_native_profile_or_touch_output(tmp_path):
    if os.name == "nt":
        pytest.skip("This contract verifies the Linux preparation boundary")
    destination = tmp_path / "must-not-exist"
    with pytest.raises(RuntimeError, match="native hosted historical"):
        diagnostic.execute({}, str(destination), diagnostic.CONFIRM)
    assert not destination.exists()


def synthetic_chain(monkeypatch, *, leaf_ca=False, expired=False, wrong_issuer=False, root_cert_sign=True,
                    leaf_digital_signature=True, code_signing=True, leaf_constraints=True,
                    leaf_cert_sign=False):
    """Ephemeral fake certificate keys stay in memory; no product code is signed."""
    root_key, leaf_key = ed25519.Ed25519PrivateKey.generate(), ed25519.Ed25519PrivateKey.generate()
    root_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic Root")])
    leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic Leaf")])
    now = datetime.datetime.now(datetime.UTC)

    def certificate(subject, issuer, public_key, ca, usage, signer, old=False):
        builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(public_key)
                .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=2))
                .not_valid_after(now - datetime.timedelta(days=1) if old else now + datetime.timedelta(days=2))
                .add_extension(usage, critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CODE_SIGNING if code_signing
                                                     else ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                )
        if subject == root_name or leaf_constraints:
            builder = builder.add_extension(x509.BasicConstraints(ca=ca, path_length=1 if ca else None), critical=True)
        return builder.sign(signer, algorithm=None)

    root_usage = x509.KeyUsage(False, False, False, False, False, root_cert_sign, True, None, None)
    leaf_usage = x509.KeyUsage(leaf_digital_signature, False, False, False, False,
                              leaf_ca or leaf_cert_sign, False, None, None)
    root = certificate(root_name, root_name, root_key.public_key(), True, root_usage, root_key)
    signer = ed25519.Ed25519PrivateKey.generate() if wrong_issuer else root_key
    leaf = certificate(leaf_name, root_name, leaf_key.public_key(), leaf_ca, leaf_usage, signer, expired)
    der = root.public_bytes(Encoding.DER)
    monkeypatch.setattr(diagnostic, "ROOT_SHA256", hashlib.sha256(der).hexdigest())
    monkeypatch.setattr(diagnostic, "ROOT_SHA1", root.fingerprint(hashes.SHA1()).hex().upper())
    monkeypatch.setattr(diagnostic.signatures, "SIGNER", leaf.fingerprint(hashes.SHA1()).hex().upper())
    return pkcs7.serialize_certificates([leaf], Encoding.DER), {"root_der_base64": base64.b64encode(der).decode()}


def test_verifies_issued_leaf_against_separate_pinned_root_without_os_trust(monkeypatch):
    payload, proof = synthetic_chain(monkeypatch)
    result = diagnostic.public_chain(payload, proof)
    assert result["issued_leaf_signature"] and result["root_self_signature"]
    assert result["os_store_trust"] == "not-implied" and result["revocation"] == "not-checked"


def test_issued_end_entity_without_basic_constraints_confers_no_ca_authority(monkeypatch):
    payload, proof = synthetic_chain(monkeypatch, leaf_constraints=False)
    assert diagnostic.public_chain(payload, proof)["issued_leaf_signature"]


def test_leaf_cert_sign_usage_rejected_even_when_constraints_absent(monkeypatch):
    payload, proof = synthetic_chain(monkeypatch, leaf_constraints=False, leaf_cert_sign=True)
    with pytest.raises(RuntimeError, match="public chain verification failed"):
        diagnostic.public_chain(payload, proof)


@pytest.mark.parametrize("options", [{"leaf_ca": True}, {"expired": True}, {"wrong_issuer": True},
                                    {"root_cert_sign": False}, {"leaf_digital_signature": False},
                                    {"code_signing": False}])
def test_public_chain_rejects_bad_issuer_validity_constraints_usage_and_eku(monkeypatch, options):
    payload, proof = synthetic_chain(monkeypatch, **options)
    with pytest.raises(RuntimeError, match="public chain verification failed"):
        diagnostic.public_chain(payload, proof)


@pytest.mark.parametrize("options,code", [
    ({"leaf_ca": True}, "image.chain.leaf_constraints"),
    ({"expired": True}, "image.chain.validity"),
    ({"wrong_issuer": True}, "image.chain.leaf_signature"),
    ({"root_cert_sign": False}, "image.chain.root_constraints"),
    ({"leaf_digital_signature": False}, "image.chain.leaf_constraints"),
    ({"code_signing": False}, "image.chain.eku"),
])
def test_failed_cryptographic_chain_replay_identifies_exact_constraint_without_message(monkeypatch, options, code):
    payload, proof = synthetic_chain(monkeypatch, **options)
    checks = {}
    with pytest.raises(diagnostic.ProvenanceFailure) as caught:
        diagnostic.public_chain(payload, proof, checks=checks)
    assert caught.value.receipt["code"] == code
    assert checks[code]["state"] == "failed"


@pytest.mark.parametrize("mutation,code", [("der", "image.chain.root_decode"),
                                         ("identity", "image.chain.root_identity"),
                                         ("leaf", "image.chain.leaf_identity")])
def test_root_and_leaf_identities_still_fail_closed_with_detailed_checkpoints(monkeypatch, mutation, code):
    payload, proof = synthetic_chain(monkeypatch)
    if mutation == "der":
        proof["root_der_base64"] = "not-der"
    elif mutation == "identity":
        monkeypatch.setattr(diagnostic, "ROOT_SHA256", "0" * 64)
    else:
        monkeypatch.setattr(diagnostic.signatures, "SIGNER", "0" * 40)
    checks = {}
    with pytest.raises(diagnostic.ProvenanceFailure) as caught:
        diagnostic.public_chain(payload, proof, checks=checks)
    assert caught.value.receipt["code"] == code
    assert checks[code]["state"] == "failed"


def test_new_lane_is_disabled_and_existing_release_gate_unchanged():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/cloud-windows-historical-diagnostic.yml").read_text()
    assert "false && github.repository == 'justintanghx/CostFlow'" in workflow
    assert "timeout-minutes: 18" in workflow and "timeout-minutes: 12" in workflow
    assert "retention-days: 1" in workflow
    assert "workflow_dispatch" not in workflow and "compression-level: 0" in workflow
    assert "cloud/windows-coherent-guard-activation-20261003" in workflow
    assert "github.event.created == true" in workflow and "github.run_attempt == 1" in workflow
    assert "paths:" not in workflow
    assert "path: source" in workflow and "path: public-fixture" in workflow
    assert "sparse-checkout:" not in workflow and "filter:" not in workflow
    assert "FROZEN_FIXTURE_BLOB" in workflow and "FROZEN_FIXTURE_SHA256" in workflow
    assert "FROZEN_INPUT_ARTIFACT_ID" not in workflow and "actions/download-artifact" not in workflow
    for forbidden in ("Unblock-File", "certutil", "Import-Certificate", "-Verb RunAs", "cloud_windows_acceptance.py --apply"):
        assert forbidden not in workflow


@pytest.fixture
def repository_inputs(tmp_path, monkeypatch, proof):
    checkout = tmp_path / "repository"
    checkout.mkdir()
    source = {"commit": "1" * 40, "tree": "2" * 40}
    monkeypatch.setattr(diagnostic.cloud_dev, "check_source", lambda *_: None)
    known = [diagnostic.cloud_release_assets.known_asset(asset_id) for asset_id in diagnostic.ROLE_IDS.values()]
    assets = {role: {key: row[key] for key in ("name", "bytes", "sha256")}
              for role, row in zip(diagnostic.ROLE_IDS, known, strict=True)}
    proof["files"]["setup"].update({key: assets["setup"][key] for key in ("bytes", "sha256")})
    proof_data = json.dumps(proof).encode()
    canonical = b'{"synthetic":true}\n'
    monkeypatch.setattr(diagnostic, "PROOF_SHA256", hashlib.sha256(proof_data).hexdigest())
    monkeypatch.setattr(diagnostic, "CANONICAL_SHA256", hashlib.sha256(canonical).hexdigest())
    assets["proof"] = {"name": "public-proof.json", "bytes": len(proof_data),
                       "sha256": diagnostic.PROOF_SHA256}
    freeze = {"schema": diagnostic.SCHEMA, "ready": True, "source": source,
              "product_source": diagnostic.PRODUCT_SOURCE, "assets": assets}
    acquisition = {"schema": diagnostic.cloud_release_assets.SCHEMA, "ready": True,
                   "repository": diagnostic.cloud_release_assets.REPOSITORY, "source": source, "assets": known}
    contents = {"freeze.json": json.dumps(freeze).encode(), "acquisition.json": json.dumps(acquisition).encode(),
                "public-proof.json": proof_data, "canonical-public-evidence-246.json": canonical}
    bundle = checkout / diagnostic.FIXTURE_PATH
    bundle.parent.mkdir(parents=True)

    def git(*args):
        return subprocess.check_output(["git", "-C", str(checkout), *args], text=True).strip()

    git("init", "-q")

    def save_and_commit():
        with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_STORED) as archive:
            for name, data in contents.items():
                archive.writestr(name, data)
        git("add", diagnostic.FIXTURE_PATH)
        git("-c", "user.name=Synthetic Fixture", "-c", "user.email=synthetic@example.invalid",
            "commit", "-qm", "Synthetic fixture")
        return {"checkout": checkout, "commit": git("rev-parse", "HEAD"), "tree": git("rev-parse", "HEAD^{tree}"),
                "blob": git("rev-parse", "HEAD:" + diagnostic.FIXTURE_PATH),
                "sha256": hashlib.sha256(bundle.read_bytes()).hexdigest(),
                "freeze_sha256": hashlib.sha256(contents["freeze.json"]).hexdigest(),
                "acquisition_sha256": hashlib.sha256(contents["acquisition.json"]).hexdigest(),
                "source": source, "output": str(tmp_path / "prepared")}

    return checkout, bundle, contents, save_and_commit


@pytest.mark.parametrize("mutation", [None, "commit", "tree", "blob", "sha256", "freeze_sha256",
                                     "acquisition_sha256", "extra-member", "source", "dirty"])
def test_repository_fixture_requires_every_identity_before_extracting(repository_inputs, mutation, capsys):
    checkout, bundle, contents, save_and_commit = repository_inputs
    if mutation == "extra-member":
        contents["unreviewed.json"] = b"{}"
    elif mutation == "source":
        data = json.loads(contents["freeze.json"])
        data["source"]["commit"] = "3" * 40
        contents["freeze.json"] = json.dumps(data).encode()
    args = save_and_commit()
    if mutation in {"commit", "tree", "blob"}:
        args[mutation] = "0" * 40
    elif mutation in {"sha256", "freeze_sha256", "acquisition_sha256"}:
        args[mutation] = "0" * 64
    elif mutation == "dirty":
        (checkout / "unrelated-file").write_text("synthetic")
    if mutation is None:
        result = diagnostic.repository_fixture(**args)
        assert result["prepared"] and result["fixture_blob"] == args["blob"]
        assert result["network_executed"] is False and result["windows_executed"] is False
        for name, content in contents.items():
            assert (Path(args["output"]) / name).read_bytes() == content
        assert bundle.exists()
        phases = capsys.readouterr().err
        assert '"historical_fixture":"source.before"' in phases
        assert '"historical_fixture":"source.after"' in phases
        assert '"git_preflight": "fixture.blob"' in phases
    else:
        with pytest.raises(RuntimeError):
            diagnostic.repository_fixture(**args)
        assert not Path(args["output"]).exists()


@pytest.mark.parametrize("entry", ["historical", "selfcheck"])
@pytest.mark.parametrize("mutation", [None, "unknown_codes", "malformed_child", "truthy_booleans"])
def test_applied_cli_failure_stdout_keeps_only_fixed_fields(monkeypatch, capsys, entry, mutation):
    from types import SimpleNamespace

    source = {"commit": "1" * 40, "tree": "2" * 40}
    failure = {"step": "desktop_preparation", "type": "InfrastructureFailure",
               "infrastructure_code": "guard.observe", "diagnostic_code": "child.start_failed",
               "exception_kind": "RuntimeError", "conditions": {"pid": 123456, "hwnd": 123456},
               "message": "SECRET-raw-error", "subprocess": {"command": "SECRET-command"},
               "child_process": {"observer_primitive": "image.stable_before.ctime", "observer_stage": "runtime",
                   "worker_pid": 123456, "worker_image_path": "SECRET-VM-path",
                   "worker_created": 123456.789, "worker_image_sha256": "SECRET-image-hash",
                   "timed_out": False, "worker_reaped": True, "output_measured": True}}
    if mutation == "unknown_codes":
        for key in ("step", "type", "infrastructure_code", "diagnostic_code", "exception_kind"):
            failure[key] = "SECRET-unknown-code"
        failure["child_process"]["observer_primitive"] = "SECRET-unknown-primitive"
        failure["child_process"]["observer_stage"] = "SECRET-unknown-stage"
    elif mutation == "malformed_child":
        failure["child_process"] = ["SECRET-child"]
    elif mutation == "truthy_booleans":
        failure["child_process"].update(timed_out=1, worker_reaped="SECRET-truthy", output_measured=[True])
    retained = copy.deepcopy(failure)
    result = {"passed": False, "failure": failure, "diagnostic_mode": "historical-infrastructure"}
    if entry == "selfcheck":
        monkeypatch.setattr(diagnostic, "os", SimpleNamespace(name="nt", environ={"GITHUB_ACTIONS": "true",
                             "RUNNER_OS": "Windows", "GITHUB_RUN_ATTEMPT": "1"}))
        argv = ["diagnostic", "--observer-launch-selfcheck", "--output", "/synthetic/output",
                "--source-commit", source["commit"], "--source-tree", source["tree"]]
        monkeypatch.setattr(diagnostic, "observer_launch_selfcheck", lambda *_: result)
    else:
        argv = ["diagnostic", "--freeze", "/synthetic/freeze", "--freeze-sha256", "a" * 64,
                "--output", "/synthetic/output", "--apply", "--confirm", diagnostic.CONFIRM]
        monkeypatch.setattr(diagnostic.cloud_dev, "check_python", lambda: None)
        monkeypatch.setattr(diagnostic.cloud_dev, "check_locks", lambda: None)
        monkeypatch.setattr(diagnostic.cloud_dev, "check_source", lambda **_: None)
        monkeypatch.setattr(diagnostic, "validate", lambda *_: {"freeze": {"source": source}})
        monkeypatch.setattr(diagnostic, "execute", lambda *_a, **_k: result)
    monkeypatch.setattr(diagnostic.sys, "argv", argv)
    assert diagnostic.main() == 1
    out = capsys.readouterr().out
    assert "SECRET" not in out and "123456" not in out
    public = json.loads(out)["failure"]
    assert failure == retained  # Private receipt and first failure remain unchanged.
    assert "conditions" not in public and "child_process" not in public and "subprocess" not in public
    if mutation is None:
        assert public["observer_primitive"] == "image.stable_before.ctime"
        assert public["observer_stage"] == "runtime" and public["worker_reaped"] is True
    if mutation == "truthy_booleans":
        assert not {"timed_out", "worker_reaped", "output_measured"} & public.keys()


@pytest.mark.parametrize("failure", ["SECRET-failure", 123456, True, ["SECRET-failure"], {},
                                     {"observer_primitive": ["SECRET-field"]}])
def test_public_failure_summary_malformed_input_has_fixed_fallback(failure):
    assert diagnostic.public_failure_summary(failure) == {"exception_kind": "other"}


def test_public_success_summary_keeps_null_failure():
    assert diagnostic.public_failure_summary(None) is None


@pytest.mark.parametrize("extra", ["--apply", "--provenance-only", "--observe-windows", "--observer-launch-selfcheck", "--observer-selfcheck-worker"])
def test_snapshot_only_cli_rejects_other_execution_modes(monkeypatch, extra):
    from types import SimpleNamespace

    monkeypatch.setattr(diagnostic, "os", SimpleNamespace(name="nt", environ={"GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows", "GITHUB_RUN_ATTEMPT": "1"}))
    monkeypatch.setattr(diagnostic.sys, "argv", ["diagnostic", "--window-snapshot-diagnostic", "--output", "/synthetic/output", extra])
    with pytest.raises(SystemExit) as caught:
        diagnostic.main()
    assert caught.value.code == 2


def test_snapshot_only_cli_stdout_is_fixed_and_private_receipt_is_preserved(monkeypatch, capsys):
    from types import SimpleNamespace

    failure = {"infrastructure_code": "guard.observe", "child_process": {"observer_primitive": "snapshot.names.read",
        "observer_stage": "snapshot-first", "worker_pid": 999999, "worker_image_path": "PRIVATE-VM", "worker_reaped": True}}
    retained = copy.deepcopy(failure)
    monkeypatch.setattr(diagnostic, "os", SimpleNamespace(name="nt", environ={"GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows", "GITHUB_RUN_ATTEMPT": "1"}))
    monkeypatch.setattr(diagnostic, "window_snapshot_diagnostic", lambda *args: {"passed": False, "failure": failure})
    monkeypatch.setattr(diagnostic.sys, "argv", ["diagnostic", "--window-snapshot-diagnostic", "--output", "/synthetic/output"])
    assert diagnostic.main() == 1
    out = capsys.readouterr().out
    assert "PRIVATE" not in out and "999999" not in out and failure == retained
    assert json.loads(out)["failure"]["observer_primitive"] == "snapshot.names.read"

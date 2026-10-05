"""Offline contracts only; fake signed bytes do not qualify Windows acceptance."""

import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts import cloud_windows_acceptance as acceptance

COMMIT = "a" * 40
TREE = "b" * 40


def write_json(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")


@pytest.fixture
def freeze(tmp_path, monkeypatch):
    def descriptor(path):
        return {"name": path.name, "bytes": path.stat().st_size, "sha256": acceptance.digest(path)}

    files = {}
    for role in ("baseline_setup", "candidate_setup", "baseline_updater"):
        path = tmp_path / (role + ".exe")
        path.write_bytes(b"synthetic unsigned test bytes")
        files[role] = path
    for role in ("baseline_full", "candidate_full"):
        path = tmp_path / (role + ".nupkg")
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("lib/app/CostFlow.exe", b"synthetic never executed " + role.encode())
            archive.writestr("lib/app/_internal/fixture.txt", b"synthetic dependency")
        files[role] = path
    files["source_archive"] = tmp_path / "source.zip"
    files["source_archive"].write_bytes(b"synthetic source archive")
    files["feed"] = tmp_path / "releases.win.json"
    row = descriptor(files["candidate_full"])
    write_json(files["feed"], {"Assets": [{"PackageId": "CostFlow", "Version": "2.4.6", "Type": "Full",
                                          "FileName": row["name"], "Size": row["bytes"], "SHA256": row["sha256"]}]})
    files["signed_build"] = tmp_path / "signed-build.json"
    write_json(files["signed_build"], {
        "schema": "costflow.product_recovery_signed_build.v1", "ready": True, "release_version": "2.4.6",
        "signer_thumbprint": acceptance.SIGNER, "remote_writes": False, "pfx_used": False,
        "binding": {"commit": COMMIT, "tree": TREE,
                    "source_archive_sha256": acceptance.digest(files["source_archive"])},
        "assets": [{"label": label, **descriptor(files[role])} for role, label in
                   (("candidate_setup", "setup"), ("candidate_full", "full_nupkg"), ("feed", "feed"))],
    })
    # Substitute synthetic baseline constants in tests only; shipped constants remain retained real hashes.
    monkeypatch.setattr(acceptance.release_226_canary, "BASELINE_SETUP_BYTES", files["baseline_setup"].stat().st_size)
    monkeypatch.setattr(acceptance.release_226_canary, "BASELINE_SETUP_SHA256", acceptance.digest(files["baseline_setup"]))
    monkeypatch.setattr(acceptance.release_226_canary, "BASELINE_FULL_BYTES", files["baseline_full"].stat().st_size)
    monkeypatch.setattr(acceptance.release_226_canary, "BASELINE_FULL_SHA256", acceptance.digest(files["baseline_full"]))
    payload = {"schema": acceptance.SCHEMA, "ready": True, "source": {"commit": COMMIT, "tree": TREE},
               "package_type": "velopack-exe", "baseline_version": "2.4.5", "candidate_version": "2.4.6",
               "signer_thumbprint": acceptance.SIGNER, "trust": "existing-native-trusted-chain-no-import",
               "network": "loopback-feed-no-authentication", "recovery": "old-version-reinstall-fresh-root",
               "winapp_version": "v0.7.0", "uia": {"username": "SyntheticUsernameField", "update": "立即更新"},
               "assets": {role: descriptor(path) for role, path in files.items()}}
    path = tmp_path / "freeze.json"
    write_json(path, payload)
    return path, payload, files


def validate(freeze):
    path, _, _ = freeze
    return acceptance.validate_freeze(path, acceptance.digest(path))


def test_complete_synthetic_freeze_is_prepared_only(freeze):
    context = validate(freeze)
    assert context["freeze"]["source"] == {"commit": COMMIT, "tree": TREE}
    assert context["local_feed"]["Assets"][0]["Version"] == "2.4.6"
    assert context["images"]["candidate_full"]["bytes"] > 0
    assert "passed" not in context


@pytest.mark.parametrize("field,value", [
    ("ready", False), ("ready", "true"), ("package_type", "msi"), ("package_type", "inno-bootstrap"),
    ("trust", "import-self-signed-root"), ("signer_thumbprint", "C" * 40),
    ("network", "production-feed"), ("recovery", "true-rollback"),
    ("winapp_version", "latest"), ("source", {"commit": "main", "tree": TREE}),
    ("uia", {"username": "", "update": "立即更新"}),
])
def test_incomplete_or_unsafe_freeze_refused_before_execution(freeze, field, value, monkeypatch):
    path, payload, _ = freeze
    payload[field] = value
    write_json(path, payload)
    monkeypatch.setattr(acceptance, "command", lambda *a, **k: pytest.fail("No native command permitted"))
    with pytest.raises(RuntimeError):
        validate(freeze)


@pytest.mark.parametrize("corruption", ["missing", "hash", "size", "symlink"])
def test_changed_asset_refused(freeze, corruption):
    _, payload, files = freeze
    path = files["candidate_setup"]
    if corruption == "missing":
        path.unlink()
    elif corruption == "hash":
        path.write_bytes(b"x" * path.stat().st_size)
    elif corruption == "size":
        path.write_bytes(b"drift")
    else:
        target = path.with_name("linked.exe")
        path.rename(target)
        path.symlink_to(target)
    with pytest.raises(RuntimeError):
        validate(freeze)
    assert payload["ready"] is True  # declared success cannot override actual bytes


@pytest.mark.parametrize("name", ["../escape.exe", "dir/file.exe", "file:stream.exe", "bad\\file.exe", "..exe"])
def test_asset_name_cannot_escape_root(tmp_path, name):
    with pytest.raises(RuntimeError):
        acceptance.bound_file(tmp_path, {"name": name, "bytes": 1, "sha256": "a" * 64})


def test_manifest_hash_required(freeze):
    with pytest.raises(RuntimeError):
        acceptance.validate_freeze(freeze[0], "0" * 64)


@pytest.mark.parametrize("field,value", [("signer_thumbprint", "C" * 40), ("pfx_used", True),
                                         ("binding", {"commit": "c" * 40, "tree": TREE})])
def test_signed_provenance_mismatch_refused(freeze, field, value):
    path, payload, files = freeze
    signed = json.loads(files["signed_build"].read_text())
    signed[field] = value
    write_json(files["signed_build"], signed)
    payload["assets"]["signed_build"].update(bytes=files["signed_build"].stat().st_size,
                                            sha256=acceptance.digest(files["signed_build"]))
    write_json(path, payload)
    with pytest.raises(RuntimeError, match="provenance"):
        validate(freeze)


def test_extra_feed_rows_never_exposed_locally(freeze):
    path, payload, files = freeze
    feed = json.loads(files["feed"].read_text())
    feed["Assets"].append({"Version": "2.4.6", "Type": "Delta", "FileName": "unbound.nupkg"})
    write_json(files["feed"], feed)
    payload["assets"]["feed"].update(bytes=files["feed"].stat().st_size, sha256=acceptance.digest(files["feed"]))
    signed = json.loads(files["signed_build"].read_text())
    signed["assets"][-1].update(payload["assets"]["feed"])
    write_json(files["signed_build"], signed)
    payload["assets"]["signed_build"].update(bytes=files["signed_build"].stat().st_size,
                                            sha256=acceptance.digest(files["signed_build"]))
    write_json(path, payload)
    context = validate(freeze)
    assert len(context["local_feed"]["Assets"]) == 1
    assert context["local_feed"]["Assets"][0]["Type"] == "Full"


@pytest.mark.parametrize("name", ["lib/app/../escape.exe", "lib/app/C:/escape.exe", "lib/app/bad\\file.exe"])
def test_package_traversal_rejected_before_extraction(tmp_path, name):
    path = tmp_path / "package.nupkg"
    with zipfile.ZipFile(path, "w") as archive:
        entry = zipfile.ZipInfo(name)
        entry.filename = name  # Keep the malformed wire path on Windows too.
        archive.writestr(entry, b"bad")
    destination = tmp_path / "app"
    with pytest.raises(RuntimeError, match="Unsafe"):
        acceptance.extract_app(path, destination)
    assert not destination.exists()


@pytest.fixture
def windows_zip_separators(monkeypatch):
    real_os = zipfile.os

    class WindowsSeparators:
        sep = chr(92)
        altsep = "/"

        def __getattr__(self, attribute):
            return getattr(real_os, attribute)

    monkeypatch.setattr(zipfile, "os", WindowsSeparators())


@pytest.mark.parametrize("name", [
    'lib/app/bad\\file.exe', 'lib\\app\\CostFlow.exe', 'lib/app/CostFlow.exe\x00foreign',
], ids=["relative-backslash", "prefix-backslash", "nul"])
def test_raw_archive_path_rejected_before_windows_normalization(tmp_path, windows_zip_separators, name):
    path = tmp_path / "package.nupkg"
    with zipfile.ZipFile(path, "w") as archive:
        entry = zipfile.ZipInfo(name)
        entry.filename = name
        archive.writestr(entry, b"bad")
    with zipfile.ZipFile(path) as archive:
        entry = archive.infolist()[0]
        assert entry.orig_filename == name
        assert entry.filename != name
    destination = tmp_path / "app"
    with pytest.raises(RuntimeError, match="Unsafe"):
        acceptance.extract_app(path, destination)
    assert not destination.exists()


@pytest.mark.parametrize("name", ['lib/app/CostFlow.exe', 'lib\\app\\CostFlow.exe'],
                         ids=["forward-slash-writer", "windows-separator-writer"])
def test_valid_windows_written_package_keeps_raw_forward_slashes(
        tmp_path, windows_zip_separators, name):
    path = tmp_path / "package.nupkg"
    payload = b"synthetic never executed package image"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(name, payload)
        archive.writestr("lib/app/_internal/fixture.txt", b"dependency")
    with zipfile.ZipFile(path) as archive:
        assert all(entry.orig_filename == entry.filename for entry in archive.infolist())
        assert archive.infolist()[0].orig_filename == "lib/app/CostFlow.exe"
    destination = tmp_path / "app"
    assert acceptance.extract_app(path, destination) == destination / "CostFlow.exe"
    assert (destination / "CostFlow.exe").read_bytes() == payload
    assert (destination / "_internal/fixture.txt").read_bytes() == b"dependency"


def test_package_extracts_only_app_files(freeze, tmp_path):
    package = freeze[2]["candidate_full"]
    with zipfile.ZipFile(package, "a") as archive:
        archive.writestr("unrelated/metadata.txt", b"not executable inputs")
    output = tmp_path / "portable"
    assert acceptance.extract_app(package, output) == output / "CostFlow.exe"
    assert not (output / "metadata.txt").exists()


def test_ambiguous_casefold_package_path_refused(tmp_path):
    path = tmp_path / "package.nupkg"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("lib/app/CostFlow.exe", b"one")
        archive.writestr("lib/app/costflow.exe", b"two")
    with pytest.raises(RuntimeError, match="Ambiguous"):
        acceptance.extract_app(path, tmp_path / "app")


@pytest.mark.parametrize("response", [{"status": "UnknownError", "signer": acceptance.SIGNER},
                                      {"status": "Valid", "signer": "C" * 40}])
def test_native_trust_and_exact_signer_both_required(monkeypatch, response):
    monkeypatch.setattr(acceptance, "command", lambda *a, **kw: json.dumps(response))
    with pytest.raises(RuntimeError, match="Authenticode"):
        acceptance.signature(Path("synthetic.exe"))


@pytest.mark.parametrize("verb,response", [("inspect", {"windows": []}), ("search", {"matchCount": 0}),
                                           ("search", {"matchCount": 2}), ("wait-for", {"found": False}),
                                           ("wait-for", {"found": True, "timedOut": True})])
def test_absent_or_ambiguous_native_uia_cannot_pass(monkeypatch, verb, response):
    monkeypatch.setattr(acceptance, "command", lambda *a, **kw: json.dumps(response))
    with pytest.raises(RuntimeError):
        acceptance.uia(verb, 123, "synthetic control")


def test_linux_execution_refused_before_output(tmp_path, monkeypatch):
    monkeypatch.setattr(acceptance, "os", SimpleNamespace(name="posix", environ={}))
    output = tmp_path / "execution"
    with pytest.raises(RuntimeError, match="native hosted"):
        acceptance.execute({}, str(output), acceptance.CONFIRMATION)
    assert not output.exists()


def test_workflow_disabled_before_runner_and_strict_cost_scope():
    path = acceptance.cloud_dev.ROOT / ".github/workflows/cloud-windows-acceptance.yml"
    text = path.read_text()
    workflow = yaml.load(text, Loader=yaml.BaseLoader)
    assert set(workflow["jobs"]) == {"windows"}
    job = workflow["jobs"]["windows"]
    assert job["if"].lstrip().startswith("false &&")
    assert "github.run_attempt == 1" in job["if"]
    assert job["runs-on"] == "windows-2025" and job["timeout-minutes"] == "45"
    assert "services" not in job and "QT_QPA_PLATFORM" not in job["env"]
    assert all(value == "" for name, value in job["env"].items() if name.startswith("FROZEN_"))
    assert workflow["on"]["push"]["branches"] == ["cloud/windows-unified-activation-20261002"]
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    assert text.count("scripts/cloud_windows_acceptance.py") == 2
    assert "build-unsigned" not in text and "PyInstaller" not in text
    assert "Import-Certificate" not in text and "signtool" not in text
    upload = job["steps"][-1]["with"]
    assert upload["retention-days"] == "1" and upload["compression-level"] == "0"
    assert upload["path"].endswith("/evidence/receipt.json")
    assert "dist" not in upload["path"]
    assert "setup-WinAppCli@07e45eaf0aaadc0334d061257805477991612ce6" in text
    assert "version: v0.7.0" in text


def test_checked_in_example_is_explicitly_blocked():
    path = acceptance.cloud_dev.ROOT / "scripts/cloud_windows_acceptance.example.json"
    assert json.loads(path.read_text())["ready"] is False
    with pytest.raises(RuntimeError, match="prerequisites incomplete"):
        acceptance.validate_freeze(path, acceptance.digest(path))


def test_original_baseline_constants_are_not_placeholder():
    assert acceptance.release_226_canary.BASELINE_SETUP_BYTES == 184104448
    assert acceptance.release_226_canary.BASELINE_FULL_BYTES == 179634551
    assert acceptance.release_226_canary.BASELINE_SETUP_SHA256 == "93668959de068b78ea93143ae84fec8eecd05a8b8162fd7438e892dbbbd1d200"


@pytest.mark.parametrize("field,value", [("source", None), ("source", []), ("source", {"commit": 1, "tree": TREE}),
                                         ("assets", None), ("assets", []), ("uia", None)])
def test_nonmapping_freeze_metadata_refused(freeze, field, value):
    path, payload, _ = freeze
    payload[field] = value
    write_json(path, payload)
    with pytest.raises(RuntimeError):
        validate(freeze)


@pytest.mark.parametrize("root", [None, [], "wrong type"])
def test_nonmapping_root_refused(freeze, root):
    path = freeze[0]
    write_json(path, root)
    with pytest.raises(RuntimeError):
        validate(freeze)


def test_native_trust_failure_preserves_receipt_without_install_or_data_access(freeze, tmp_path, monkeypatch):
    import psutil

    context = validate(freeze)
    output = tmp_path / "task"
    user_root = tmp_path / "fresh-profile"
    user_root.mkdir()
    monkeypatch.setattr(acceptance, "os", SimpleNamespace(name="nt", environ={
        "GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows", "GITHUB_RUN_ATTEMPT": "1", "APPDATA": str(user_root),
    }))
    monkeypatch.setattr(psutil, "process_iter", lambda *a: [])
    monkeypatch.setattr(acceptance.cloud_dev, "check_source", lambda **kwargs: {})
    monkeypatch.setattr(acceptance, "signature", lambda *a: (_ for _ in ()).throw(RuntimeError("Untrusted")))
    monkeypatch.setattr(acceptance, "command", lambda *a, **kw: pytest.fail("No executable may run"))
    monkeypatch.setattr(acceptance, "profile", lambda *a, **kw: pytest.fail("No profile may be read"))
    result = acceptance.execute(context, str(output), acceptance.CONFIRMATION)
    assert result["passed"] is False
    assert result["failure"] == {"step": "signatures", "type": "RuntimeError"}
    assert not (user_root / "CostFlow").exists()
    receipt = json.loads((output / "evidence/receipt.json").read_text())
    assert receipt == result
    assert receipt["true_rollback"] == "unverified" and receipt["release_qualified"] is False
    assert (output / "evidence/receipt.json").stat().st_size <= 1024 * 1024


def test_existing_profile_blocks_even_read_access_before_execution(freeze, tmp_path, monkeypatch):
    import psutil

    context = validate(freeze)
    root = tmp_path / "existing"
    root.mkdir()
    data = root / "CostFlow"
    data.mkdir()
    private = data / "preserve.txt"
    private.write_text("synthetic preservation witness")
    monkeypatch.setattr(acceptance, "os", SimpleNamespace(name="nt", environ={
        "GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows", "GITHUB_RUN_ATTEMPT": "1", "APPDATA": str(root),
    }))
    monkeypatch.setattr(psutil, "process_iter", lambda *a: [])
    monkeypatch.setattr(acceptance.cloud_dev, "check_source", lambda **kwargs: {})
    monkeypatch.setattr(acceptance, "signature", lambda *a: pytest.fail("No signature execution"))
    with pytest.raises(RuntimeError, match="Pre-existing CostFlow profile"):
        acceptance.execute(context, str(tmp_path / "output"), acceptance.CONFIRMATION)
    assert private.read_text() == "synthetic preservation witness"
    assert not (tmp_path / "output").exists()


def test_dry_preflight_checks_actual_source_before_reporting_prepared(freeze, monkeypatch):
    calls = []
    monkeypatch.setattr(acceptance.cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(acceptance.cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(acceptance.sys, "argv", ["acceptance", "--freeze", str(freeze[0]),
                                              "--freeze-sha256", acceptance.digest(freeze[0])])

    def mismatch(**kwargs):
        calls.append(kwargs)
        raise RuntimeError("Source mismatch")

    monkeypatch.setattr(acceptance.cloud_dev, "check_source", mismatch)
    with pytest.raises(RuntimeError, match="Source mismatch"):
        acceptance.main()
    assert calls == [{"commit": COMMIT, "tree": TREE}]


@pytest.mark.parametrize("element", [{}, {"isOffscreen": True, "width": 100, "height": 20},
                                     {"isOffscreen": False, "width": 0, "height": 20}])
def test_hidden_or_empty_native_control_cannot_qualify(monkeypatch, element):
    monkeypatch.setattr(acceptance, "command", lambda *a, **kw: json.dumps({"element": element}))
    with pytest.raises(RuntimeError, match="visibly rendered"):
        acceptance.uia("get-property", 123, "synthetic control")


@pytest.mark.parametrize("setting,value", [("GITHUB_ACTIONS", "false"), ("GITHUB_RUN_ATTEMPT", "2"),
                                           ("QT_QPA_PLATFORM", "offscreen"), ("QT_QPA_PLATFORM", "minimal")])
def test_native_execution_scope_refused_before_work(tmp_path, monkeypatch, setting, value):
    env = {"GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows", "GITHUB_RUN_ATTEMPT": "1"}
    env[setting] = value
    monkeypatch.setattr(acceptance, "os", SimpleNamespace(name="nt", environ=env))
    output = tmp_path / "execution"
    with pytest.raises(RuntimeError, match="native hosted"):
        acceptance.execute({}, str(output), acceptance.CONFIRMATION)
    assert not output.exists()

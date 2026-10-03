"""Upgrade-preparation contracts with fake data; no Windows or updater runs.

These exercise the existing retention assertions, not an actual 2.4.4 install,
shipping upgrade, DPAPI operation, or native signature acceptance.
"""

import copy
import hashlib
import inspect
import json
import sqlite3
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_business_api_read_cache import _TestProtector
from test_cloud_windows_acceptance import freeze  # noqa: F401 -- shared synthetic fixture
from test_cloud_windows_historical_diagnostic import proof, repository_inputs  # noqa: F401
from test_cloud_windows_setup_lifecycle_evidence import direct_driver, driver  # noqa: F401

from costflow.services import business_api_read_cache as cache_module
from scripts import cloud_windows_acceptance as acceptance
from scripts import cloud_windows_historical_diagnostic as historical
from scripts import cloud_windows_signature as signatures


@pytest.fixture
def synthetic_profile(tmp_path, monkeypatch):
    """The fake protector is confined to this test, never to a native driver."""
    instances = []

    class FakeProtector(_TestProtector):
        def __init__(self):
            instances.append(self)

    monkeypatch.setattr(cache_module, "DpapiPayloadProtector", FakeProtector)
    data = tmp_path / "fake-profile"
    before = historical.probe(data, True)
    return SimpleNamespace(data=data, before=before, protector_instances=instances)


def retained_cache(data):
    return cache_module.BusinessApiReadCache(data / "state/business_api_read_cache.sqlite", ttl_seconds=3600)


def cache_key():
    return cache_module.ReadCacheKey(account_id="synthetic-user", org_id="synthetic-org",
                                   read_model="synthetic-acceptance")


def test_independent_cold_retention_reads_preserve_settings_and_fake_data(synthetic_profile):
    data, before = synthetic_profile.data, synthetic_profile.before
    first = historical.probe(data, False)
    second = historical.probe(data, False)
    assert len(synthetic_profile.protector_instances) == 3
    assert first["cache_canonical_hash"] == second["cache_canonical_hash"] == before["cache_canonical_hash"]
    assert first["settings_preserved"] is True and second["sqlite_integrity"] == "ok"
    cache = retained_cache(data)
    assert cache.get(cache_key()).envelope == {"revision": "synthetic-revision-1",
                                             "rows": [{"id": 1, "value": "preserve"}]}
    with sqlite3.connect(data / "costflow.db") as connection:
        actual = dict(connection.execute("SELECT key,value FROM settings WHERE key LIKE 'cloud.%'"))
    assert all(actual[k] == value for k, value in acceptance.SETTINGS.items() if k.startswith("cloud."))
    assert b'"value":"preserve"' not in (data / "state/business_api_read_cache.sqlite").read_bytes()


@pytest.mark.parametrize("name,value", [
    ("cloud.username", "synthetic-changed"), ("cloud.user_id", "synthetic-other-user"),
    ("cloud.user_email", "other@example.invalid"), ("cloud.remember", "0"),
    ("cloud.remember_pw", "1"), ("cloud.password_enc", "synthetic-not-a-credential"),
    ("ui.language", "en"),
])
def test_readback_rejects_setting_drift_without_reseeding(synthetic_profile, name, value):
    data = synthetic_profile.data
    with sqlite3.connect(data / "costflow.db") as connection:
        connection.execute("UPDATE settings SET value=? WHERE key=?", (value, name))
    with pytest.raises(RuntimeError, match="settings changed"):
        historical.probe(data, False)
    with sqlite3.connect(data / "costflow.db") as connection:
        assert connection.execute("SELECT value FROM settings WHERE key=?", (name,)).fetchone() == (value,)


def test_readback_rejects_deleted_remembered_user(synthetic_profile):
    data = synthetic_profile.data
    with sqlite3.connect(data / "costflow.db") as connection:
        connection.execute("DELETE FROM settings WHERE key='cloud.username'")
    with pytest.raises(RuntimeError, match="settings changed"):
        historical.probe(data, False)


@pytest.mark.parametrize("change", ["row_value", "revision", "missing", "ciphertext"])
def test_readback_rejects_lost_or_changed_fake_cache_data(synthetic_profile, change):
    data = synthetic_profile.data
    cache = retained_cache(data)
    if change in {"row_value", "revision"}:
        envelope = {"revision": "synthetic-revision-1", "rows": [{"id": 1, "value": "preserve"}]}
        if change == "row_value":
            envelope["rows"][0]["value"] = "changed"
        else:
            envelope["revision"] = "synthetic-revision-2"
        cache.put(cache_key(), envelope, revision=envelope["revision"])
    else:
        with sqlite3.connect(cache.path) as connection:
            if change == "missing":
                connection.execute("DELETE FROM read_cache")
            else:
                connection.execute("UPDATE read_cache SET payload=?", (b"synthetic-corrupt-ciphertext",))
    with pytest.raises(RuntimeError, match="cold persistence failed"):
        historical.probe(data, False)
    assert cache.get(cache_key()) is None or cache.get(cache_key()).canonical_hash != synthetic_profile.before["cache_canonical_hash"]


def test_sqlite_integrity_failure_cannot_be_called_retention_success(synthetic_profile):
    (synthetic_profile.data / "costflow.db").write_bytes(b"synthetic not a SQLite database")
    with pytest.raises(sqlite3.DatabaseError):
        historical.probe(synthetic_profile.data, False)


def test_actual_default_protector_has_no_linux_plaintext_fallback(tmp_path, monkeypatch):
    # No injected protector: headless preparation cannot qualify Windows DPAPI.
    monkeypatch.setattr(cache_module, "os", SimpleNamespace(name="posix"))
    with pytest.raises(cache_module.ReadCacheProtectionError, match="DPAPI is required"):
        historical.probe(tmp_path / "unqualified-profile", True)


@pytest.mark.parametrize("status", ["UnknownError", "NotTrusted", "HashMismatch", "NotSigned"])
def test_formal_gate_rejects_native_nonvalid_even_with_positive_custom_diagnostic(
        freeze, tmp_path, monkeypatch, status):  # noqa: F811 -- imported pytest fixture
    import psutil

    context = acceptance.validate_freeze(freeze[0], acceptance.digest(freeze[0]))
    user_root = tmp_path / "synthetic-user-root"
    user_root.mkdir()
    monkeypatch.setattr(acceptance, "os", SimpleNamespace(name="nt", environ={
        "GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows", "GITHUB_RUN_ATTEMPT": "1", "APPDATA": str(user_root)}))
    monkeypatch.setattr(psutil, "process_iter", lambda *_args: [])
    monkeypatch.setattr(acceptance.cloud_dev, "check_source", lambda **_kwargs: {})
    monkeypatch.setattr(signatures, "inspect", lambda *_args, **_kwargs: {
        "native_os_trust": {"qualified": False, "status": "0x800b010a"},
        "process_local": {"qualified": True, "cms_signature": True}})
    calls = []

    def only_signature_read(*args, **_kwargs):
        calls.append(args[0])
        assert args[0] == "pwsh", "No installer, app, patch or updater may execute"
        return json.dumps({"status": status, "signer": acceptance.SIGNER})

    monkeypatch.setattr(acceptance, "command", only_signature_read)
    monkeypatch.setattr(acceptance, "profile", lambda *_a, **_k: pytest.fail("No profile access before native trust"))
    result = acceptance.execute(context, str(tmp_path / "blocked-formal"), acceptance.CONFIRMATION)
    assert result["passed"] is False and result["release_qualified"] is False
    assert result["failure"] == {"step": "signatures", "type": "RuntimeError"}
    assert len(calls) == 1 and not (user_root / "CostFlow").exists()
    assert all(row["process_local"]["qualified"] is True
               for row in result["steps"]["signature_assessment"].values())


@pytest.fixture
def upgrade_driver(direct_driver, tmp_path, monkeypatch):  # noqa: F811
    state = direct_driver
    candidate = copy.deepcopy(inspect.getclosurevars(state.execute).nonlocals["context"])
    baseline = copy.deepcopy(candidate)
    candidate["freeze"]["product_source"] = historical.PRODUCT_SOURCE
    baseline["freeze"]["product_source"] = historical.BASELINE_SOURCE
    baseline_setup = tmp_path / "synthetic-baseline-setup.exe"
    baseline_setup.write_bytes(b"baseline-setup")
    baseline["files"]["setup"] = baseline_setup
    state.phase_order, state.install_directories, state.profile_operations = [], [], []
    state.feed_versions, state.bound_reads = [], []
    state.version = None
    state.fault = None
    state.baseline_completed = False
    image_bytes = {"2.4.4": b"baseline-image", "2.4.6": b"image"}
    updater_bytes = {"2.4.4": b"baseline-updater", "2.4.6": b"updater"}
    for version, context in (("2.4.4", baseline), ("2.4.6", candidate)):
        for role, data in (("setup", context["files"]["setup"].read_bytes()),
                           ("image", image_bytes[version]), ("updater", updater_bytes[version])):
            context["proof"]["files"][role] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    original_popen, original_run = historical.subprocess.Popen, historical.run_json
    original_payloads = historical.loopback_payloads
    original_read_handle = historical.read_owned_handle

    def provenance(context, root, result):
        version = "2.4.4" if context["freeze"]["product_source"] == historical.BASELINE_SOURCE else "2.4.6"
        state.phase_order.append("proof-" + version)
        if state.fault == "proof-" + version:
            raise historical.ProvenanceFailure("image.bound_before", "RuntimeError")
        result["provenance_checks"]["image.bound_before"] = {"state": "complete"}

    def popen(args, **kwargs):
        is_baseline = Path(args[0]) == baseline_setup
        is_setup = is_baseline or Path(args[0]) == candidate["files"]["setup"]
        actual = list(args)
        if is_setup:
            state.version = "2.4.4" if is_baseline else "2.4.6"
            state.phase_order.append("setup-" + state.version)
            state.install_directories.append(args[args.index("--installto") + 1])
            if state.version == "2.4.6" and state.fault in {"setup.exit", "setup.timeout"}:
                state.mode = state.fault
            actual[0] = str(candidate["files"]["setup"])
        else:
            state.phase_order.append("cold-" + state.version)
        child = original_popen(actual, **kwargs)
        original_poll = child.poll

        def poll():
            return child.returncode if type(child.returncode) is int else original_poll()

        child.poll = poll
        if is_baseline:
            state.processes[child.pid].path = baseline_setup
        state.image.write_bytes(image_bytes[state.version])
        (state.root / "install/Update.exe").write_bytes(updater_bytes[state.version])
        version = "2.4.4" if state.fault == "installed-version" and state.version == "2.4.6" else state.version
        (state.image.parent / "sq.version").write_text("<package><version>" + version + "</version></package>")
        return child

    def bound(path, size, digest):
        state.bound_reads.append((state.version, Path(path).name, digest))
        data = Path(path).read_bytes()
        if state.fault == "image-drift" and state.version == "2.4.6" and Path(path) == state.image:
            raise RuntimeError("synthetic installed image drift")
        if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
            raise RuntimeError("synthetic image drift")
        if state.version == "2.4.4" and state.phase == "app.hash_after":
            state.baseline_completed = True

    def run(*args, **kwargs):
        value = original_run(*args, **kwargs)
        if kwargs.get("role") == "probe":
            operation = args[args.index("--probe") + 1]
            state.profile_operations.append((operation, args[args.index("--data") + 1], state.version))
            if state.fault == "retention" and state.version == "2.4.6":
                value["cache_canonical_hash"] = "b" * 64
        return value

    def payloads(*args, **kwargs):
        state.feed_versions.append(kwargs.get("version", "2.4.6"))
        return original_payloads(*args, **kwargs)

    def read_handle(api, handle, *, include_image=True):
        value = original_read_handle(api, handle, include_image=include_image)
        if (not include_image and state.fault == "old-object-live" and state.version == "2.4.4"
                and state.baseline_completed):
            value["exited"] = False
        return value

    monkeypatch.setattr(historical, "verify_public_provenance", provenance)
    monkeypatch.setattr(historical.subprocess, "Popen", popen)
    monkeypatch.setattr(historical.signatures, "_bound_file", bound)
    monkeypatch.setattr(historical, "run_json", run)
    monkeypatch.setattr(historical, "loopback_payloads", payloads)
    monkeypatch.setattr(historical, "read_owned_handle", read_handle)
    state.candidate, state.baseline = candidate, baseline
    state.execute_upgrade = lambda: historical.execute(candidate, str(state.root), historical.CONFIRM,
                                                       baseline_context=baseline)
    return state


def test_phased_upgrade_uses_same_install_and_profile_with_one_seed(upgrade_driver):
    result = upgrade_driver.execute_upgrade()
    assert result["passed"], result["failure"]
    assert result["schema"] == historical.UPGRADE_SCHEMA
    assert result["functional_inplace_upgrade_qualified"] is True
    assert result["upgrade_qualified"] is result["release_qualified"] is False
    assert result["shipping_update_now_executed"] is False
    assert upgrade_driver.phase_order == ["proof-2.4.4", "proof-2.4.6", "setup-2.4.4", "cold-2.4.4",
                                          "setup-2.4.6", "cold-2.4.6", "cold-2.4.6"]
    assert len(upgrade_driver.install_directories) == 2 and len(set(upgrade_driver.install_directories)) == 1
    assert [row[0] for row in upgrade_driver.profile_operations] == ["seed", "read", "read", "read", "read"]
    assert len({row[1] for row in upgrade_driver.profile_operations}) == 1
    assert upgrade_driver.feed_versions == ["2.4.4", "2.4.6"]
    assert len(result["steps"]["baseline_cold_native_launch"]) == 1
    assert len(result["steps"]["post_upgrade_cold_native_launches"]) == 2
    assert result["steps"]["baseline_exit_before_upgrade"]["all_baseline_owned_objects_exited"] is True
    assert all(row["handle_closed"] for row in result["owned_process_bindings"])
    assert result.get("forced_cleanup", False) is False
    assert "cleanup.terminate" not in result["infrastructure_checks"]
    baseline_hash = upgrade_driver.baseline["proof"]["files"]["image"]["sha256"]
    assert not any(version == "2.4.6" and name == "CostFlow.exe" and digest == baseline_hash
                   for version, name, digest in upgrade_driver.bound_reads)


@pytest.mark.parametrize("fault,step", [
    ("proof-2.4.4", "public_provenance"), ("proof-2.4.6", "public_provenance"),
    ("old-object-live", "baseline_exit_before_upgrade"), ("setup.exit", "upgrade_setup_install"),
    ("setup.timeout", "upgrade_setup_install"), ("installed-version", "upgrade_setup_install"),
    ("image-drift", "upgrade_setup_install"),
    ("retention", "post_upgrade_cold_native_launches"),
])
def test_failed_upgrade_phase_cannot_qualify_functional_or_security_acceptance(upgrade_driver, fault, step):
    upgrade_driver.fault = fault
    result = upgrade_driver.execute_upgrade()
    assert result["passed"] is result["functional_inplace_upgrade_qualified"] is False
    assert result["release_qualified"] is result["upgrade_qualified"] is False
    assert result["failure"]["step"] == step
    if step == "public_provenance":
        assert upgrade_driver.profile_operations == []
        assert result["packaged_code_executed"] is result["profile_accessed"] is False
    if fault == "old-object-live":
        assert "setup-2.4.6" not in upgrade_driver.phase_order
    if step == "upgrade_setup_install":
        assert "post_upgrade_cold_native_launches" not in result["steps"]
    if fault == "setup.exit":
        before, after = (result["steps"][name] for name in ("baseline_setup_install", "upgrade_setup_install"))
        assert before["pid"] == after["pid"], "Fixture deliberately reuses a numeric PID"
        assert before["process_exit_observation"]["exit_code"] == before["process_status"]["exit_code"] == 0
        assert after["process_exit_observation"]["exit_code"] == after["process_status"]["exit_code"] == 9


@pytest.mark.parametrize("fault", ["wrong-baseline", "wrong-candidate", "different-source"])
def test_upgrade_pair_rejects_wrong_version_or_harness_before_profile_access(upgrade_driver, fault):
    if fault == "wrong-baseline":
        upgrade_driver.baseline["freeze"]["product_source"] = historical.PRODUCT_SOURCE
    elif fault == "wrong-candidate":
        upgrade_driver.candidate["freeze"]["product_source"] = historical.BASELINE_SOURCE
    else:
        upgrade_driver.baseline["freeze"]["source"]["commit"] = "3" * 40
    with pytest.raises(RuntimeError, match="fixed source-bound"):
        upgrade_driver.execute_upgrade()
    assert upgrade_driver.phase_order == []
    assert upgrade_driver.profile_operations == []


def test_244_needs_its_own_proof_and_immutable_asset_inventory(proof, tmp_path, monkeypatch):  # noqa: F811
    proof["product_source"] = historical.BASELINE_SOURCE
    assets = {}
    for role, asset_id in historical.BASELINE_ROLE_IDS.items():
        known = historical.cloud_release_assets.known_asset(asset_id)
        assets[role] = {key: known[key] for key in ("name", "bytes", "sha256")}
    proof["files"]["setup"].update({key: assets["setup"][key] for key in ("bytes", "sha256")})
    public = tmp_path / "synthetic-public-proof.json"
    public.write_text(json.dumps(proof))
    assets["proof"] = {"name": public.name, "bytes": public.stat().st_size, "sha256": historical.acceptance.digest(public)}
    freeze_path = tmp_path / "freeze.json"
    freeze_value = {"schema": historical.SCHEMA, "ready": True,
                    "source": {"commit": "1" * 40, "tree": "2" * 40},
                    "product_source": historical.BASELINE_SOURCE, "assets": assets}
    freeze_path.write_text(json.dumps(freeze_value))
    # Only synthetic filesystem binding is replaced; inventory/proof checks are real.
    monkeypatch.setattr(historical.acceptance, "bound_file", lambda parent, row: parent / row["name"])
    assert historical.validate(freeze_path, historical.acceptance.digest(freeze_path), version="2.4.4")["proof"] == proof
    with pytest.raises(RuntimeError, match="Separate exact historical profile"):
        historical.validate(freeze_path, historical.acceptance.digest(freeze_path))
    known = historical.cloud_release_assets.known_asset(historical.ROLE_IDS["setup"])
    assets["setup"] = {key: known[key] for key in ("name", "bytes", "sha256")}
    freeze_path.write_text(json.dumps(freeze_value))
    with pytest.raises(RuntimeError, match="immutable inventory"):
        historical.validate(freeze_path, historical.acceptance.digest(freeze_path), version="2.4.4")


@pytest.mark.parametrize("check", sorted(historical.CHECKS))
def test_244_external_pe_proof_must_be_positive_independently_for_all_roles(proof, check):  # noqa: F811
    proof["product_source"] = historical.BASELINE_SOURCE
    assets = {"setup": {"bytes": 10, "sha256": "a" * 64}}
    historical.validate_proof(proof, assets, version="2.4.4")
    for role in ("setup", "image", "updater"):
        bad = copy.deepcopy(proof)
        bad["files"][role][check] = False
        with pytest.raises(RuntimeError, match="positive external cryptographic proof"):
            historical.validate_proof(bad, assets, version="2.4.4")
    with pytest.raises(RuntimeError, match="Actual historical public inspection"):
        historical.validate_proof(proof, assets)


@pytest.mark.parametrize("version", ["2.4.5", "2.4.7", "", None])
def test_historical_version_extension_remains_fixed_not_a_generic_upgrader(version):
    with pytest.raises(RuntimeError, match="fixed public"):
        historical.historical_identity(version)


@pytest.mark.parametrize("mutation", [None, "wrong-version", "runtime-prerequisite"])
def test_244_manifest_rejects_wrong_version_and_runtime_install_before_setup(tmp_path, mutation):
    package = tmp_path / "synthetic.nupkg"
    version = "2.4.6" if mutation == "wrong-version" else "2.4.4"
    runtime = "<runtimeDependencies>synthetic-prerequisite</runtimeDependencies>" if mutation == "runtime-prerequisite" else ""
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("CostFlow.nuspec", "<package><metadata><id>CostFlow</id><version>" + version
                         + "</version><mainExe>CostFlow.exe</mainExe>" + runtime + "</metadata></package>")
    with zipfile.ZipFile(package) as archive:
        if mutation is None:
            assert historical.package_manifest(archive, version="2.4.4")["runtime_dependencies"] == "none"
        else:
            with pytest.raises(RuntimeError):
                historical.package_manifest(archive, version="2.4.4")


@pytest.mark.parametrize("actual", ["2.4.4", "2.4.6"])
def test_installed_baseline_version_is_measured_not_inferred_from_asset_name(tmp_path, actual):
    path = tmp_path / "sq.version"
    path.write_text("<package><version>" + actual + "</version></package>")
    if actual == "2.4.4":
        assert historical.installed_version(path, version="2.4.4") == actual
    else:
        with pytest.raises(historical.InfrastructureFailure):
            historical.installed_version(path, version="2.4.4")


@pytest.mark.parametrize("arguments", [
    ["--baseline-freeze", "synthetic.json"],
    ["--baseline-freeze-sha256", "a" * 64],
    ["--baseline-freeze", "synthetic.json", "--baseline-freeze-sha256", "a" * 64],
    ["--baseline-freeze", "synthetic.json", "--baseline-freeze-sha256", "a" * 64,
     "--apply", "--observe-preexisting-paging-notice", "--probe", "seed"],
])
def test_incomplete_or_mixed_cli_cannot_enter_upgrade_work(monkeypatch, arguments):
    monkeypatch.setattr(historical.sys, "argv", ["synthetic-driver", *arguments])
    monkeypatch.setattr(historical.cloud_dev, "check_python", lambda: pytest.fail("No work before boundary"))
    with pytest.raises(SystemExit) as caught:
        historical.main()
    assert caught.value.code == 2


@pytest.mark.parametrize("fault", [None, "source", "asset", "proof", "extra-member", "wrong-hash", "missing-pin"])
def test_seven_member_upgrade_fixture_binds_every_version_before_extraction(repository_inputs, fault):  # noqa: F811
    import subprocess

    checkout, old_bundle, contents, save_and_commit = repository_inputs
    baseline_known = [historical.cloud_release_assets.known_asset(asset_id)
                      for asset_id in historical.BASELINE_ROLE_IDS.values()]
    assets = {role: {key: row[key] for key in ("name", "bytes", "sha256")}
              for role, row in zip(historical.BASELINE_ROLE_IDS, baseline_known, strict=True)}
    baseline_proof = json.loads(contents["public-proof.json"])
    baseline_proof["product_source"] = historical.BASELINE_SOURCE
    baseline_proof["files"]["setup"].update({key: assets["setup"][key] for key in ("bytes", "sha256")})
    if fault == "proof":
        baseline_proof["files"]["image"]["pe_image_digest_verified"] = False
    contents["baseline-public-proof.json"] = json.dumps(baseline_proof).encode()
    contents["canonical-public-evidence-244.json"] = b'{"synthetic":true,"version":"2.4.4"}\n'
    assets["proof"] = {"name": "baseline-public-proof.json", "bytes": len(contents["baseline-public-proof.json"]),
                       "sha256": hashlib.sha256(contents["baseline-public-proof.json"]).hexdigest()}
    baseline = copy.deepcopy(json.loads(contents["freeze.json"]))
    baseline.update(product_source=historical.BASELINE_SOURCE, assets=assets)
    if fault == "source":
        baseline["source"]["commit"] = "3" * 40
    elif fault == "asset":
        assets["full"]["sha256"] = "b" * 64
    contents["baseline-freeze.json"] = json.dumps(baseline).encode()
    acquisition = json.loads(contents["acquisition.json"])
    acquisition["assets"] = baseline_known + acquisition["assets"]
    contents["acquisition.json"] = json.dumps(acquisition).encode()
    if fault == "extra-member":
        contents["unreviewed.json"] = b"{}"
    arguments = save_and_commit()
    bundle = checkout / historical.UPGRADE_FIXTURE_PATH
    bundle.parent.mkdir(parents=True)
    bundle.write_bytes(old_bundle.read_bytes())

    def git(*args):
        return subprocess.check_output(["git", "-C", str(checkout), *args], text=True).strip()

    git("add", historical.UPGRADE_FIXTURE_PATH)
    git("-c", "user.name=Synthetic Fixture", "-c", "user.email=synthetic@example.invalid",
        "commit", "-qm", "Synthetic upgrade fixture")
    arguments.update(commit=git("rev-parse", "HEAD"), tree=git("rev-parse", "HEAD^{tree}"),
                     blob=git("rev-parse", "HEAD:" + historical.UPGRADE_FIXTURE_PATH))
    pins = {name: hashlib.sha256(contents[name]).hexdigest() for name in
            ("baseline-freeze.json", "baseline-public-proof.json", "canonical-public-evidence-244.json")}
    if fault == "wrong-hash":
        pins["canonical-public-evidence-244.json"] = "0" * 64
    elif fault == "missing-pin":
        del pins["baseline-public-proof.json"]
    if fault is None:
        result = historical.repository_fixture(**arguments, baseline_pins=pins)
        assert result["prepared"] is True and result["windows_executed"] is False
        assert {path.name for path in Path(arguments["output"]).iterdir()} == set(contents)
    else:
        with pytest.raises(RuntimeError):
            historical.repository_fixture(**arguments, baseline_pins=pins)
        assert not Path(arguments["output"]).exists()

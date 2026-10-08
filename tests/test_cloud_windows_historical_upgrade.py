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


def native_input(public_proof, version="2.4.6"):
    return {"schema": historical.NATIVE_INPUT_SCHEMA,
            "product_source": historical.historical_identity(version)[0],
            "root_der_base64": public_proof["root_der_base64"]}


@pytest.mark.parametrize("version", ["2.4.4", "2.4.6"])
def test_native_input_needs_explicit_policy_and_never_asserts_external_crypto(proof, version):  # noqa: F811
    public = native_input(proof, version)
    assert historical.validate_proof(public, {}, version=version, native_trust_required=True) is public
    with pytest.raises(RuntimeError):
        historical.validate_proof(public, {}, version=version)
    proof["product_source"] = public["product_source"]
    with pytest.raises(RuntimeError):
        historical.validate_proof(proof, {}, version=version, native_trust_required=True)


@pytest.mark.parametrize("mutation", ["source", "root", "extra-files", "positive-flags", "policy-bool"])
def test_native_input_rejects_wrong_identity_or_self_asserted_proof(proof, mutation):  # noqa: F811
    public = native_input(proof)
    if mutation == "source":
        public["product_source"] = historical.BASELINE_SOURCE
    elif mutation == "root":
        public["root_der_base64"] = "c3ludGhldGljLW90aGVyLXJvb3Q="
    elif mutation == "extra-files":
        public["files"] = proof["files"]
    elif mutation == "positive-flags":
        public.update(dict.fromkeys(historical.CHECKS, True))
    with pytest.raises(RuntimeError):
        historical.validate_proof(public, {}, native_trust_required=1 if mutation == "policy-bool" else True)


@pytest.fixture
def native_provider(tmp_path, monkeypatch):
    path = tmp_path / "synthetic-public-image.exe"
    path.write_bytes(b"synthetic-public-PE-not-executable")
    identity = {"bytes": path.stat().st_size, "sha256": acceptance.digest(path)}
    state = SimpleNamespace(path=path, identity=identity, checks={}, native_calls=0,
                            native={"status": "0x00000000", "trusted": True, "state_closed": True,
                                    "policy": "cache-only-no-revocation", "acceptance_gate": "not-evaluated"})
    monkeypatch.setattr(signatures, "_cms_payload", lambda _p: b"synthetic-cms")
    monkeypatch.setattr(historical, "public_chain", lambda *_a, **_k: {"issued_leaf_signature": True})
    monkeypatch.setattr(signatures, "_cms_assessment", lambda *_a, **_k: {
        "cms_signature": True, "code_signing_eku": True, "signer_thumbprint": signatures.SIGNER})
    monkeypatch.setattr(historical, "native_signature_selection", lambda _p: {
        "single_primary_signature": True, "secondary_signatures_absent": True})

    def native(_path):
        state.native_calls += 1
        return state.native

    monkeypatch.setattr(signatures, "_native_trust", native)
    state.assess = lambda: historical.assess(path, identity, {}, checks=state.checks, native_trust_required=True)
    return state


@pytest.mark.parametrize("mutation", [None, "untrusted-root", "hash-mismatch", "trusted-bool", "status",
                                     "close", "close-bool", "policy"])
def test_native_provider_requires_zero_trust_and_closed_offline_state(native_provider, mutation):
    state = native_provider
    if mutation == "untrusted-root":
        state.native.update(status="0x800b010a", trusted=False)
    elif mutation == "hash-mismatch":
        state.native.update(status="0x80096010", trusted=False)
    elif mutation == "trusted-bool":
        state.native["trusted"] = 1
    elif mutation == "status":
        state.native["status"] = "0x800b010a"
    elif mutation in {"close", "close-bool"}:
        state.native["state_closed"] = False if mutation == "close" else 1
    elif mutation == "policy":
        state.native["policy"] = "online-trust"
    if mutation is None:
        result = state.assess()
        assert result["pe_image_binding"] == "windows-authenticode-policy"
        assert result["timestamp_imprint_signature"] == "not-separately-qualified"
        assert result["release_gate_satisfied"] is False
        assert state.checks["image.bound_after"]["state"] == "complete"
    else:
        with pytest.raises(historical.ProvenanceFailure) as failure:
            state.assess()
        assert failure.value.receipt["code"] == "image.native_policy"
        assert state.checks["image.native_trust"]["result"] == state.native
        assert "image.bound_after" not in state.checks


@pytest.mark.parametrize("failure", ["signer", "secondary", "changed-bytes"])
def test_pinned_signer_signature_selection_and_stable_bytes_are_required(native_provider, monkeypatch, failure):
    state = native_provider
    if failure == "signer":
        monkeypatch.setattr(signatures, "_cms_assessment", lambda *_a, **_k: {
            "cms_signature": True, "code_signing_eku": True, "signer_thumbprint": "A" * 40})
    elif failure == "secondary":
        def blocked(_payload):
            raise RuntimeError("synthetic secondary signature")
        monkeypatch.setattr(historical, "native_signature_selection", blocked)
    else:
        def changed(_path):
            state.path.write_bytes(b"changed synthetic image")
            return state.native
        monkeypatch.setattr(signatures, "_native_trust", changed)
    with pytest.raises(historical.ProvenanceFailure) as error:
        state.assess()
    assert error.value.receipt["code"] == "image." + {
        "signer": "cms_policy", "secondary": "signature_selection", "changed-bytes": "bound_after"}[failure]
    if failure != "changed-bytes":
        assert state.native_calls == 0


@pytest.mark.parametrize("output", [None, "truthy", "extra", "malformed", "oversized"])
def test_single_signature_reader_has_bounded_owned_input_and_no_inherited_credentials(monkeypatch, output):
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic-secret")
    monkeypatch.setenv("GH_TOKEN", "synthetic-secret")
    inputs = []

    monkeypatch.setattr(historical.shutil, "which", lambda *_a, **_k: "/synthetic/pwsh")

    def command(args, **kwargs):
        assert args[:4] == ["/synthetic/pwsh", "-NoLogo", "-NoProfile", "-NonInteractive"]
        assert kwargs["timeout"] == signatures.CMS_TIMEOUT_SECONDS
        assert "GITHUB_TOKEN" not in kwargs["env"] and "GH_TOKEN" not in kwargs["env"]
        assert kwargs["stdin"] == historical.subprocess.DEVNULL
        assert hasattr(kwargs["stdout"], "fileno") and hasattr(kwargs["stderr"], "fileno")
        path = Path(kwargs["env"]["COSTFLOW_NATIVE_CMS_FILE"])
        inputs.append(path)
        assert path.read_bytes() == b"synthetic-CMS"
        if output == "malformed":
            kwargs["stdout"].write(b"synthetic-invalid-json")
            return SimpleNamespace(returncode=0)
        if output == "oversized":
            kwargs["stdout"].write(b"a" * 4097)
            return SimpleNamespace(returncode=0)
        value = {"single_primary_signature": True, "secondary_signatures_absent": True}
        if output == "truthy":
            value["secondary_signatures_absent"] = 1
        elif output == "extra":
            value["unbounded-certificate"] = "synthetic-private-output"
        kwargs["stdout"].write(json.dumps(value).encode())
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(historical.subprocess, "run", command)
    if output is None:
        assert historical.native_signature_selection(b"synthetic-CMS")["secondary_signatures_absent"] is True
    else:
        with pytest.raises((RuntimeError, ValueError)):
            historical.native_signature_selection(b"synthetic-CMS")
    assert len(inputs) == 1 and not inputs[0].exists()
    code = historical.NATIVE_SIGNATURE_SELECTION
    assert "UnsignedAttributes" in code and "-notin" in code
    assert "1.2.840.113549.1.9.6" in code and "1.3.6.1.4.1.311.3.3.1" in code


@pytest.mark.parametrize("failure", ["timeout", "child-exit", "json"])
def test_signature_selection_failures_keep_only_fixed_provenance_fields(monkeypatch, failure):
    def command(*args, **kwargs):
        if failure == "timeout":
            raise historical.subprocess.TimeoutExpired("synthetic-private-command", 30,
                                                        stderr=b"synthetic-private-certificate-path")
        if failure == "child-exit":
            kwargs["stderr"].write(b"synthetic-private-certificate-path")
            return SimpleNamespace(returncode=1)
        kwargs["stdout"].write(b"synthetic-private-json")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(historical.shutil, "which", lambda *_a, **_k: "/synthetic/pwsh")
    monkeypatch.setattr(historical.subprocess, "run", command)
    checks = {}
    with pytest.raises(historical.ProvenanceFailure) as error:
        historical.provenance_check(checks, "image.signature_selection",
                                   lambda: historical.native_signature_selection(b"synthetic-cms"))
    assert error.value.receipt["code"] == {
        "timeout": "cms.timeout", "child-exit": "cms.child_exit", "json": "cms.json_invalid"}[failure]
    assert error.value.receipt["subprocess"]["timed_out"] is (failure == "timeout")
    assert "synthetic-private" not in json.dumps(checks) + str(error.value)


@pytest.mark.parametrize("failure", ["child-exit", "json", "timeout", "success"])
def test_signature_selection_preserves_first_failure_when_owned_cleanup_also_fails(monkeypatch, failure):
    original = historical.tempfile.TemporaryDirectory

    def directory(*args, **kwargs):
        owned = original(*args, **kwargs)
        cleanup = owned.cleanup

        def failed_cleanup():
            cleanup()  # Do not leave even synthetic inputs behind in this regression.
            raise OSError("synthetic-private-cleanup-path")

        owned.cleanup = failed_cleanup
        return owned

    def child(args, **kwargs):
        if failure == "timeout":
            raise historical.subprocess.TimeoutExpired("synthetic-private-command", 30)
        kwargs["stdout"].write(b"invalid" if failure == "json" else
            b'{"single_primary_signature":true,"secondary_signatures_absent":true}')
        return SimpleNamespace(returncode=1 if failure == "child-exit" else 0)

    monkeypatch.setattr(historical.tempfile, "TemporaryDirectory", directory)
    monkeypatch.setattr(historical.shutil, "which", lambda *_a, **_k: "/synthetic/pwsh")
    monkeypatch.setattr(historical.subprocess, "run", child)
    with pytest.raises(RuntimeError) as error:
        historical.native_signature_selection(b"synthetic-cms")
    if failure == "success":
        assert type(error.value) is RuntimeError
        assert "input cleanup failed" in str(error.value)
    else:
        assert isinstance(error.value, signatures.SignatureDiagnosticError)
        assert error.value.code == {"child-exit": "cms.child_exit", "json": "cms.json_invalid",
                                    "timeout": "cms.timeout"}[failure]
    assert "synthetic-private" not in str(error.value)


def test_output_measurement_failure_cannot_replace_signature_selection_timeout(monkeypatch):
    monkeypatch.setattr(historical.shutil, "which", lambda *_a, **_k: "/synthetic/pwsh")

    def child(*args, **kwargs):
        raise historical.subprocess.TimeoutExpired("synthetic-private-command", 30)

    def fstat(_fd):
        raise OSError("synthetic-private-output-fd")

    monkeypatch.setattr(historical.subprocess, "run", child)
    monkeypatch.setattr(historical.os, "fstat", fstat)
    with pytest.raises(signatures.SignatureDiagnosticError) as error:
        historical.native_signature_selection(b"synthetic-cms")
    assert error.value.code == "cms.timeout" and error.value.process["timed_out"] is True
    assert "stdout_bytes" not in error.value.process and "stderr_bytes" not in error.value.process


@pytest.mark.parametrize("payload", [b"", "synthetic-string", b"a" * (signatures.MAX_CERTIFICATE_BYTES + 1)],
                         ids=["empty", "wrong-type", "over-certificate-byte-cap"])
def test_single_signature_reader_rejects_unbounded_input_before_child(payload, monkeypatch):
    monkeypatch.setattr(acceptance, "command", lambda *_a, **_k: pytest.fail("No child for invalid input"))
    with pytest.raises(RuntimeError, match="Bounded actual CMS"):
        historical.native_signature_selection(payload)


@pytest.mark.parametrize("version", ["2.4.4", "2.4.6"])
def test_native_member_hashes_come_from_bound_original_full_before_execution(
        tmp_path, monkeypatch, proof, native_provider, version):  # noqa: F811
    full = tmp_path / "synthetic-original-full.nupkg"
    members = {"image": b"synthetic-primary-image", "updater": b"synthetic-primary-updater"}
    with zipfile.ZipFile(full, "w") as archive:
        archive.writestr("CostFlow.nuspec", "<package><metadata><id>CostFlow</id><version>" + version +
                         "</version><mainExe>CostFlow.exe</mainExe></metadata></package>")
        archive.writestr("lib/app/CostFlow.exe", members["image"])
        archive.writestr("lib/app/Squirrel.exe", members["updater"])
    monkeypatch.setattr(historical, "SETUP_PACKAGE_OFFSET", 16)
    setup = tmp_path / "synthetic-original-Setup.exe"
    setup.write_bytes(b"s" * 16 + full.read_bytes())
    assets = {role: {"name": path.name, "bytes": path.stat().st_size, "sha256": acceptance.digest(path)}
              for role, path in (("setup", setup), ("full", full))}
    public = native_input(proof, version)
    input_file = tmp_path / "public-native-input.json"
    input_file.write_text(json.dumps(public))
    assets["proof"] = {"name": input_file.name, "bytes": input_file.stat().st_size,
                       "sha256": acceptance.digest(input_file)}
    known = {asset_id: assets[role] for role, asset_id in historical.historical_identity(version)[1].items()}
    monkeypatch.setattr(historical.cloud_release_assets, "known_asset", known.__getitem__)
    native_freeze = tmp_path / "freeze-native.json"
    native_freeze.write_text(json.dumps({"schema": historical.SCHEMA, "ready": True,
        "source": {"commit": "1" * 40, "tree": "2" * 40},
        "product_source": historical.historical_identity(version)[0], "assets": assets}))
    context = historical.validate(native_freeze, acceptance.digest(native_freeze), version=version, native_trust_required=True)
    assert "files" not in context["proof"]
    result = {"steps": {}, "provenance_checks": {}}
    historical.verify_public_provenance(context, tmp_path, result)
    for role, content in members.items():
        assert context["proof"]["files"][role] == {"bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
        assert not historical.CHECKS.intersection(context["proof"]["files"][role])
    assert native_provider.native_calls == 3
    assert result["provenance_checks"]["setup.embedded_package"]["state"] == "complete"
    assert result["steps"]["public_provenance"]["member_identity_origin"] == "sha256-bound-original-full-package"
    assert result["steps"]["public_provenance"]["timestamp_separately_qualified"] is False


@pytest.mark.parametrize("blocked_version", ["2.4.4", "2.4.6"])
def test_native_failure_in_either_version_stops_upgrade_before_profile_or_setup(
        upgrade_driver, native_provider, monkeypatch, blocked_version):
    state = upgrade_driver
    state.baseline["native_trust_required"] = state.candidate["native_trust_required"] = True

    def provenance(context, root, result):
        version = "2.4.4" if context["freeze"]["product_source"] == historical.BASELINE_SOURCE else "2.4.6"
        state.phase_order.append("proof-" + version)
        if version == blocked_version:
            native_provider.native.update(status="0x800b010a", trusted=False)
        historical.assess(native_provider.path, native_provider.identity, {},
                          checks=result["provenance_checks"], native_trust_required=True)

    # Keep real file hashing for provider test; upgrade_driver patches _bound_file.
    monkeypatch.setattr(signatures, "_bound_file", lambda p, n, h: (
        acceptance.digest(p) == h and p.stat().st_size == n) or pytest.fail("Synthetic file binding changed"))
    monkeypatch.setattr(historical, "verify_public_provenance", provenance)
    result = state.execute_upgrade()
    assert result["passed"] is result["functional_inplace_upgrade_qualified"] is False
    assert result["failure"]["step"] == "public_provenance"
    assert result["packaged_code_executed"] is result["profile_accessed"] is False
    assert state.profile_operations == []
    assert all(not phase.startswith("setup-") for phase in state.phase_order)
    assert result["signature_policy"] == "native-success-required"


@pytest.mark.parametrize("blocked", [None, "2.4.4-image", "2.4.4-updater", "2.4.6-image", "2.4.6-updater"])
def test_actual_installed_native_trust_is_checked_before_each_cold_stage(upgrade_driver, monkeypatch, blocked):
    state = upgrade_driver
    state.baseline["native_trust_required"] = state.candidate["native_trust_required"] = True
    measured = []

    def installed(path, identity, public, *, checks, role, native_trust_required):
        assert native_trust_required is True
        assert Path(path) == (state.image if role == "image" else state.root / "install/Update.exe")
        assert acceptance.digest(path) == identity["sha256"]
        measured.append(state.version + "-" + role)
        if blocked == measured[-1]:
            raise historical.ProvenanceFailure(role + ".native_policy", "RuntimeError")
        return {"native_os_trust": {"status": "0x00000000", "trusted": True, "state_closed": True},
                "release_gate_satisfied": False}

    monkeypatch.setattr(historical, "assess", installed)
    result = state.execute_upgrade()
    if blocked is None:
        assert result["passed"] and result["native_functional_body_passed"]
        assert result["functional_inplace_upgrade_qualified"] is False
        assert result["root_scope_finalization"] == "pending-supervisor"
        assert measured == ["2.4.4-image", "2.4.4-updater", "2.4.6-image", "2.4.6-updater"]
    else:
        version = blocked.split("-")[0]
        assert result["passed"] is result["functional_inplace_upgrade_qualified"] is False
        assert "cold-" + version not in state.phase_order
        assert result["failure"]["step"] == (
            "baseline_installed_native_trust" if version == "2.4.4" else "upgrade_installed_native_trust")
    assert result["release_qualified"] is result["upgrade_qualified"] is False


@pytest.fixture
def native_repository_inputs(tmp_path, monkeypatch, proof):  # noqa: F811
    checkout = tmp_path / "native-fixture-checkout"
    checkout.mkdir()
    source = {"commit": "1" * 40, "tree": "2" * 40}
    monkeypatch.setattr(historical.cloud_dev, "check_source", lambda *_: None)
    contents = {}
    known = []
    for version, freeze_name, proof_name in (
            ("2.4.4", "baseline-freeze.json", "baseline-public-native-input.json"),
            ("2.4.6", "freeze.json", "public-native-input.json")):
        contents[proof_name] = json.dumps(native_input(proof, version)).encode()
        product, role_ids = historical.historical_identity(version)
        rows = [historical.cloud_release_assets.known_asset(asset_id) for asset_id in role_ids.values()]
        known.extend(rows)
        assets = {role: {key: row[key] for key in ("name", "bytes", "sha256")}
                  for role, row in zip(role_ids, rows, strict=True)}
        assets["proof"] = {"name": proof_name, "bytes": len(contents[proof_name]),
                           "sha256": hashlib.sha256(contents[proof_name]).hexdigest()}
        contents[freeze_name] = json.dumps({"schema": historical.SCHEMA, "ready": True, "source": source,
                                          "product_source": product, "assets": assets}).encode()
    contents["acquisition.json"] = json.dumps({"schema": historical.cloud_release_assets.SCHEMA,
        "ready": True, "repository": historical.cloud_release_assets.REPOSITORY, "source": source,
        "assets": known}).encode()
    bundle = checkout / historical.NATIVE_UPGRADE_FIXTURE_PATH
    bundle.parent.mkdir(parents=True)

    def git(*args):
        return historical.subprocess.check_output(["git", "-C", str(checkout), *args], text=True).strip()

    git("init", "-q")

    def save():
        with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_STORED) as archive:
            for name, data in contents.items():
                archive.writestr(name, data)
        git("add", historical.NATIVE_UPGRADE_FIXTURE_PATH)
        git("-c", "user.name=Synthetic Fixture", "-c", "user.email=synthetic@example.invalid",
            "commit", "-qm", "Synthetic native upgrade fixture")
        return {"checkout": checkout, "commit": git("rev-parse", "HEAD"), "tree": git("rev-parse", "HEAD^{tree}"),
            "blob": git("rev-parse", "HEAD:" + historical.NATIVE_UPGRADE_FIXTURE_PATH),
            "sha256": hashlib.sha256(bundle.read_bytes()).hexdigest(),
            "freeze_sha256": hashlib.sha256(contents["freeze.json"]).hexdigest(),
            "acquisition_sha256": hashlib.sha256(contents["acquisition.json"]).hexdigest(),
            "source": source, "output": str(tmp_path / "native-inputs"),
            "native_input_pins": {name: hashlib.sha256(contents[name]).hexdigest() for name in
                ("baseline-freeze.json", "public-native-input.json", "baseline-public-native-input.json")}}

    return contents, save


@pytest.mark.parametrize("mutation", [None, "extra", "root", "source", "external-flags", "missing-role",
                                     "input-pin", "fixture-pin", "mixed-profile"])
def test_five_json_native_fixture_binds_all_bytes_before_extracting(native_repository_inputs, mutation):
    contents, save = native_repository_inputs
    if mutation == "extra":
        contents["external-proof.json"] = b"{}"
    elif mutation in {"root", "external-flags"}:
        public = json.loads(contents["baseline-public-native-input.json"])
        if mutation == "root":
            public["root_der_base64"] = "c3ludGhldGljLW90aGVy"
        else:
            public["pe_image_digest_verified"] = True
        contents["baseline-public-native-input.json"] = json.dumps(public).encode()
        baseline = json.loads(contents["baseline-freeze.json"])
        baseline["assets"]["proof"].update(bytes=len(contents["baseline-public-native-input.json"]),
            sha256=hashlib.sha256(contents["baseline-public-native-input.json"]).hexdigest())
        contents["baseline-freeze.json"] = json.dumps(baseline).encode()
    elif mutation in {"source", "missing-role"}:
        plan = json.loads(contents["acquisition.json"])
        if mutation == "source":
            plan["source"]["commit"] = "3" * 40
        else:
            plan["assets"].pop(0)
        contents["acquisition.json"] = json.dumps(plan).encode()
    args = save()
    if mutation == "input-pin":
        args["native_input_pins"]["public-native-input.json"] = "0" * 64
    elif mutation == "fixture-pin":
        args["blob"] = "0" * 40
    elif mutation == "mixed-profile":
        args["baseline_pins"] = {}
    if mutation is None:
        result = historical.repository_fixture(**args)
        output = Path(args["output"])
        assert result["prepared"] and result["windows_executed"] is result["network_executed"] is False
        assert len(list(output.iterdir())) == 6  # Five frozen JSONs plus only derived public DER.
        assert hashlib.sha256((output / "costflow_ca.cer").read_bytes()).hexdigest() == historical.ROOT_SHA256
        assert all((output / name).read_bytes() == content for name, content in contents.items())
    else:
        with pytest.raises(RuntimeError):
            historical.repository_fixture(**args)
        assert not Path(args["output"]).exists()


def test_native_workflow_requires_separate_disabled_approval_before_transfer_and_bounds_root_time():
    text = (historical.ROOT / ".github/workflows/cloud-windows-native-upgrade.yml").read_text()
    assert "false &&" in text and "workflow_dispatch" not in text
    assert "branches: [cloud/windows-native-upgrade-activation-20261004]" in text
    assert "github.event.forced == false" in text and "github.run_attempt == 1" in text
    assert "github.actor == 'justintanghx'" in text and "github.triggering_actor == 'justintanghx'" in text
    assert "runs-on: windows-2025" in text and "timeout-minutes: 18" in text
    assert "persist-credentials: false" in text and "sparse-checkout:" not in text and "filter:" not in text
    assert text.index("Reject disabled or mismatched trust allocation") < text.index("Acquire four original")
    assert "-Mode HistoricalUpgrade" in text and "timeout-minutes: 12" in text
    assert "elapsed -gt 330" in text and "[DateTime]::UtcNow.Ticks" in text
    assert "--fixture-native-input-sha256" in text and "--fixture-baseline-native-input-sha256" in text
    assert "--fixture-baseline-freeze-sha256" in text
    assert "FROZEN_BASELINE_MANIFEST_SHA256" in text and "FROZEN_APPROVAL_SHA256" in text
    assert "contents: read" in text and "actions: read" in text and "contents: write" not in text
    upload = text[text.index("Bound uploaded evidence only"):]
    assert "cap=1048576L" in upload and "cap=131072L" in upload and "251658240L" in upload
    assert "retention-days: 1" in upload and "compression-level: 0" in upload
    assert "costflow-historical-assets" not in upload and "install" not in upload
    assert "cloud_windows_acceptance.py --apply" not in text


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

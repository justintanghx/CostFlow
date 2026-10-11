"""New offline carrier wiring contracts; never launch native tools or install a wheel."""
import copy
import hashlib
import importlib.util
import json
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts import cloud_unsigned_product as product
from scripts import cloud_wrapper_checkpoint as wrapper

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def driver():
    spec = importlib.util.spec_from_file_location("retained_unsigned_carrier_test", ROOT / ".github/diagnostics/native-retained-full-setup-driver.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_closed_carrier_refuses_before_source_or_output_access(driver, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Closed entry must refuse before reads or mutations")
    monkeypatch.setattr(driver, "DRIVER_ENABLED", False)
    monkeypatch.setattr(driver, "source", forbidden)
    output = tmp_path / "not-created"
    with pytest.raises(driver.WiringError, match="RETAINED_CARRIER_DISABLED"):
        driver.run(SimpleNamespace(output=output), {})
    assert not output.exists() and product.FULL_CONSTRUCTION_ENABLED is True


def test_actual_reviewed_controller_and_shared_wrapper_imports(driver):
    actual_product, actual_wrapper = driver.imported_controller(ROOT)
    assert actual_product is product and actual_wrapper is wrapper
    assert driver.CONTROLLER == "bab047bb00a6b48bd33ef30dedd9f13353af5796"
    assert driver.SOURCE_PINS["scripts/cloud_wrapper_checkpoint.py"] == {
        "bytes": 42817, "sha256": "26e1757a084749884868f9f09893d6e20777c32dc0d85a25c49e7da20f7129ed"}


def test_cached_wrapper_from_another_source_is_rejected(driver, monkeypatch):
    monkeypatch.setattr(wrapper, "__file__", "/old-controller/scripts/cloud_wrapper_checkpoint.py")
    with pytest.raises(driver.WiringError, match="IMPORTED_ROOT"):
        driver.imported_controller(ROOT)


def test_byte_drift_refused_before_any_import(driver, tmp_path, monkeypatch):
    name = "scripts/cloud_wrapper_checkpoint.py"
    path = tmp_path / name
    path.parent.mkdir()
    raw = bytearray((ROOT / name).read_bytes())
    raw[-2] ^= 1
    path.write_bytes(raw)
    monkeypatch.setattr(driver, "SOURCE_PINS", {name: driver.SOURCE_PINS[name]})
    monkeypatch.setattr(driver.importlib, "import_module", lambda *a: pytest.fail("Import preceded byte binding"))
    with pytest.raises(driver.WiringError, match="INPUT_HASH"):
        driver.imported_controller(tmp_path)


def test_public_measurement_uses_current_locks_without_formal_profile_code(driver):
    helper = SimpleNamespace(PUBLIC_TOOL_ROOT="/fixed-public-tools", decode=json.loads)
    value, encoded, digest = driver.measurement(helper, ROOT)
    assert value["schema"] == "costflow.retained_unsigned_public_measurement.v1"
    assert set(value["implementation"]["code"]) == {
        "scripts/cloud_inno_compiler_lock.json", "scripts/cloud_inno_extract_windows_lock.json"}
    assert all(value[flag] is False for flag in driver.PROFILE_AUTHORITY)
    assert value["signer"] == {"root_sha256": driver.CA["sha256"]}
    assert encoded and len(digest) == 64


def test_adapter_receives_exact_original_source_paths_and_deadline(driver, tmp_path):
    calls = []
    fake = SimpleNamespace(construct_retained_full_setup=lambda *args, **kwargs: calls.append((args, kwargs)) or {"passed": True})
    helper = SimpleNamespace(PUBLIC_TOOL_ROOT=str(tmp_path / "public"), decode=json.loads)
    value, _, _ = driver.measurement(helper, ROOT)
    outer, output = tmp_path / driver.PRODUCT_NAME, tmp_path / "owned-construction"
    assert driver.construct(fake, outer, output, value, 123.5) == {"passed": True}
    args, kwargs = calls[0]
    assert len(calls) == 1 and args[:5] == (outer, output, driver.PRODUCER, "38016567437", driver.PRODUCT["sha256"])
    assert args[5:] == (tmp_path / "public/ca/costflow_ca.cer", tmp_path / "public/compiler", tmp_path / "public/extractor/innoextract.exe")
    assert kwargs == {"deadline": 123.5} and product.FULL_CONSTRUCTION_ENABLED is True


def receipt_model(driver):
    inner = {"schema": "costflow.retained_unsigned_readback.v1", "passed": True, "source": driver.PRODUCER,
             "all_transport_members_reopened": True, "all_full_members_reopened": True, **product.FALSE_FLAGS}
    read = {"schema": "costflow.actual_artifact_readback.v1", "passed": True, "source": driver.PRODUCER,
            "run_id": driver.PRODUCER_RUN, "artifact": driver.PRODUCT, "outer_zip_crc_and_all_members_read": True,
            "cleanup": {"complete": True}, "inner": inner, **product.FALSE_FLAGS}
    return {"schema": "costflow.unsigned_artifact_terminal.v1", "passed": True, "source": driver.PRODUCER,
            "artifact_id": 123, "artifact_sha256": driver.PRODUCT["sha256"], "commands": [{"tree_cleanup_complete": True, "exit_code": 0, "timed_out": False, "cancel_requests": 0}],
            "readback": read, **product.FALSE_FLAGS}


def write_receipt(path, value, extra=False):
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("artifact-readback.json", json.dumps(value, sort_keys=True))
        if extra:
            archive.writestr("extra.txt", "unexpected")
    assert path.stat().st_size < 1003
    with zipfile.ZipFile(path, "a") as archive:
        archive.comment = b"p" * (1003 - path.stat().st_size)
    assert path.stat().st_size == 1003
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("change", [None, "source", "run", "authority", "extra", "hash"])
def test_original_peer_receipt_binding_and_rejections(driver, tmp_path, monkeypatch, change):
    value = copy.deepcopy(receipt_model(driver))
    if change == "source":
        value["source"]["commit"] = "0" * 40
    if change == "run":
        value["readback"]["run_id"] = "38016567438"
    if change == "authority":
        value["readback"]["inner"]["signing_allowed"] = True
    path = tmp_path / driver.RECEIPT_NAME
    digest = write_receipt(path, value, extra=change == "extra")
    monkeypatch.setattr(driver, "RECEIPT", {"bytes": 1003, "sha256": digest})  # Synthetic bytes only.
    if change == "hash":
        digest = "0" * 64
    if change is None:
        assert driver.receipt(path, digest, product) == {"bytes": 1003, "sha256": digest}
    else:
        with pytest.raises(driver.WiringError):
            driver.receipt(path, digest, product)


def test_workflow_reviewed_controller_budget_original_delivery_and_small_summary(driver):
    workflow = yaml.safe_load((ROOT / ".github/workflows/native-minimum-diagnostic.yml").read_text())
    job = workflow["jobs"]["native_inno_tool"]
    assert not job["if"].startswith("false &&") and "github.run_attempt == 1" in job["if"]
    assert driver.DRIVER_ENABLED is True and product.FULL_CONSTRUCTION_ENABLED is True
    assert driver.REF in job["if"] and job["timeout-minutes"] == 8 and job["runs-on"] == "windows-2025"
    assert workflow["permissions"] == {"contents": "read"}
    steps = job["steps"]
    refs = {row["with"]["path"]: row["with"]["ref"] for row in steps if row.get("uses", "").startswith("actions/checkout@")}
    assert refs == {"control": "${{ github.workflow_sha }}", "supply": driver.SUPPLY, "controller": driver.CONTROLLER}
    assert job["env"]["CF_DIAGNOSTIC_SCRIPT_SHA256"] == hashlib.sha256((ROOT / ".github/diagnostics/native-retained-full-setup-driver.py").read_bytes()).hexdigest()
    all_runs = "\n".join(row.get("run", "") for row in steps)
    assert "20 <= int(e['CF_INCLUDED_MINUTES'])" in all_runs and "2097152 <= int(e['CF_INCLUDED_ARTIFACT_BYTES'])" in all_runs
    assert "AddSeconds(390)" in all_runs and "<= 3600" in all_runs
    assert "--no-index --no-cache-dir" in all_runs and "--require-hashes" in all_runs
    assert driver.PRODUCT_NAME in all_runs and driver.RECEIPT_NAME in all_runs
    assert "--controller-root" in all_runs and "native-retained-full-setup-driver.py" in all_runs
    upload = steps[-1]["with"]
    assert upload["path"] == "${{ steps.report.outputs.summary_path }}" and upload["retention-days"] == 1
    assert "32768" in all_runs and "secrets." not in json.dumps(workflow)


@pytest.mark.parametrize("tree_clean", [True, False])
def test_complete_offline_carrier_routes_and_preserves_unreaped_evidence(driver, tmp_path, monkeypatch, tree_clean):
    # Public byte/host/source fixtures and native interface doubles only. Shared
    # product inventory cleanup remains real; original inputs stay outside it.
    supply = tmp_path / "supply"
    supply.mkdir()
    def put(name, raw):
        path = supply / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(driver, "HELPER_SHA", put(driver.HELPER, b"public helper interface double"))
    profile_raw = json.dumps({flag: False for flag in driver.PROFILE_AUTHORITY}).encode()
    profile_raw += b" " * (6821 - len(profile_raw))
    monkeypatch.setattr(driver, "PROFILE_SHA", put(driver.PROFILE, profile_raw))
    bundle_raw = b"fixed public bundle interface double"
    bundle = {**driver.BUNDLE, "bytes": len(bundle_raw), "sha256": put(driver.BUNDLE["path"], bundle_raw)}
    monkeypatch.setattr(driver, "BUNDLE", bundle)
    manifest_raw = json.dumps({"bundle": bundle, "controller_source": driver.HISTORICAL_CONTROLLER,
                               "locks": [{"path": name, "sha256": driver.SOURCE_PINS[name]["sha256"]} for name in
                                         ("scripts/cloud_inno_compiler_lock.json", "scripts/cloud_inno_extract_windows_lock.json")]}).encode()
    monkeypatch.setattr(driver, "MANIFEST_SHA", put(driver.PREFIX + "manifest.json", manifest_raw))
    monkeypatch.setattr(driver, "PRODUCT", {"bytes": 3, "sha256": hashlib.sha256(b"zip").hexdigest()})
    originals = tmp_path / "costflow-retained-originals"
    originals.mkdir()
    outer = originals / driver.PRODUCT_NAME
    outer.write_bytes(b"zip")
    peer = originals / driver.RECEIPT_NAME
    peer_digest = write_receipt(peer, receipt_model(driver))
    monkeypatch.setattr(driver, "RECEIPT", {"bytes": 1003, "sha256": peer_digest})  # Synthetic bytes only.
    monkeypatch.setenv("CF_ORIGINAL_RECEIPT_SHA256", peer_digest)
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("CF_WORKFLOW_SHA", "a" * 40)
    monkeypatch.setenv("CF_WORKFLOW_TREE", "b" * 40)
    monkeypatch.setenv("GITHUB_RUN_ID", "12345")
    monkeypatch.setenv("CF_DIAGNOSTIC_SCRIPT_SHA256", hashlib.sha256((ROOT / ".github/diagnostics/native-retained-full-setup-driver.py").read_bytes()).hexdigest())
    source_calls = []
    monkeypatch.setattr(driver, "source", lambda root, commit, tree: source_calls.append((root, commit, tree)))
    monkeypatch.setattr(driver, "authority", lambda: (time.monotonic() + 60, time.monotonic() + 90))
    monkeypatch.setattr(driver, "verify_controller", lambda root: None)
    public = tmp_path / "fixed-public-tools"
    stages = []
    def stage(encoded, expected, work, owner_root, signing_root, environment):
        assert owner_root == signing_root == ROOT
        assert environment["FROZEN_PUBLIC_TOOL_BUNDLE_SHA256"] == bundle["sha256"]
        public.mkdir()
        (public / "public.txt").write_bytes(b"public")
        (Path(work) / "costflow-derived-public-owned.json").write_bytes(b"public ledger")
        stages.append("public")
    def clean(encoded, expected, work, owner_root, tool_root):
        assert Path(tool_root) == public
        (public / "public.txt").unlink()
        public.rmdir()
        (Path(work) / "costflow-derived-public-owned.json").unlink()
        stages.append("public-cleanup")
    fake_helper = SimpleNamespace(PUBLIC_TOOL_ROOT=str(public), decode=json.loads, public_inputs=stage, cleanup_inputs=clean)
    monkeypatch.setattr(driver.importlib.util, "spec_from_file_location", lambda *args: SimpleNamespace(
        loader=SimpleNamespace(exec_module=lambda module: module.__dict__.update(fake_helper.__dict__))))
    monkeypatch.setattr(driver.importlib.util, "module_from_spec", lambda spec: SimpleNamespace())
    adapter_calls = []
    def adapter(*args, **kwargs):
        adapter_calls.append((args, kwargs))
        output = args[1]
        output.mkdir()
        observed = {"passed": True, "temporary_cleanup_complete": tree_clean,
                    "processes": [{"tree_cleanup_complete": tree_clean}], "extracted_files": 3,
                    "compiler_executed": None, "extractor_executed": None, **product.FULL_PREPARATION_FLAGS}
        observed.update(compiler_executed=None, extractor_executed=None)
        (output / "construction.json").write_text(json.dumps(observed))
        (output / "unsigned-candidate.exe").write_bytes(b"inert data")
        return observed
    fake_product = SimpleNamespace(FULL_CONSTRUCTION_ENABLED=True, LIMITS=product.LIMITS,
        FALSE_FLAGS=product.FALSE_FLAGS, file_identity=product.file_identity, failure_code=product.failure_code,
        diagnostic_cleanup=product.diagnostic_cleanup, construct_retained_full_setup=adapter)
    fake_wrapper = SimpleNamespace(process_identity_preflight=lambda: "7.2.2")
    monkeypatch.setattr(driver, "imported_controller", lambda root: (fake_product, fake_wrapper))
    output = tmp_path / "costflow-retained-full-setup-check"
    report = {"schema": "costflow.retained_unsigned_native_carrier.v1", "passed": False, **driver.FLAGS}
    options = SimpleNamespace(supply_root=supply, controller_root=ROOT, output=output)
    if tree_clean:
        driver.run(options, report)
        assert report["passed"] and report["cleanup"]["complete"]
        assert not (output / "work").exists() and not public.exists()
        assert stages == ["public", "public-cleanup"]
        assert (ROOT, driver.CONTROLLER, driver.CONTROLLER_TREE) in source_calls
    else:
        with pytest.raises(driver.WiringError, match="RETAINED_CARRIER_RESULT"):
            driver.run(options, report)
        assert report["passed"] is False and report["cleanup_failure_code"] == "RETAINED_CARRIER_PROCESS_CLEANUP"
        assert public.is_dir() and (output / "work/construction/unsigned-candidate.exe").exists()
        assert stages == ["public"]
    assert len(adapter_calls) == 1 and adapter_calls[0][0][:5] == (outer, output / "work/construction", driver.PRODUCER, driver.PRODUCER_RUN, driver.PRODUCT["sha256"])
    assert outer.read_bytes() == b"zip" and hashlib.sha256(peer.read_bytes()).hexdigest() == peer_digest
    assert (supply / driver.PROFILE).read_bytes() == profile_raw
    assert all(report[flag] is False for flag in driver.FLAGS)


def test_real_receipt_digest_is_fixed_in_driver_and_reviewed_workflow(driver):
    expected = "19578cb4721f5b53d2169d44b6d138296926b1221fc2bf128b604a24580bab84"
    assert driver.RECEIPT == {"bytes": 1003, "sha256": expected}
    workflow = yaml.safe_load((ROOT / ".github/workflows/native-minimum-diagnostic.yml").read_text())
    job = workflow["jobs"]["native_inno_tool"]
    assert job["env"]["CF_ORIGINAL_RECEIPT_SHA256"] == expected
    events = workflow.get("on", workflow.get(True))
    assert "original_receipt_sha256" not in events["workflow_dispatch"]["inputs"]
    assert not job["if"].startswith("false &&") and driver.DRIVER_ENABLED is True
    assert job["env"]["CF_DIAGNOSTIC_SCRIPT_SHA256"] == hashlib.sha256((ROOT / ".github/diagnostics/native-retained-full-setup-driver.py").read_bytes()).hexdigest()


def test_receipt_peer_hash_override_is_refused_before_file_access(driver, tmp_path):
    with pytest.raises(driver.WiringError, match="RECEIPT_BINDING"):
        driver.receipt(tmp_path / "absent-original-receipt.zip", "0" * 64, product)
    assert not (tmp_path / "absent-original-receipt.zip").exists()


@pytest.mark.parametrize("change", [None, "attempt", "completion", "exit", "count"])
def test_runnable_workflow_requires_complete_attempt_receipts(driver, tmp_path, monkeypatch, change):
    workflow = yaml.safe_load((ROOT / ".github/workflows/native-minimum-diagnostic.yml").read_text())
    step = next(row for row in workflow["jobs"]["native_inno_tool"]["steps"]
                if row["name"] == "Require bounded actual unsigned report")
    block = step["run"].split("@'\n", 1)[1].split("\n'@", 1)[0]
    rows = [{"stage": stage, "attempted": True, "completed": True, "target_started": None,
             "exit_code": 0, "tree_cleanup_complete": True}
            for stage in ("compile", "extract-1", "extract-2", "extract-3")]
    observed = {"passed": True, "temporary_cleanup_complete": True, "extracted_files": 3,
                "processes": rows, "compiler_executed": None, "extractor_executed": None,
                "tool_execution": {role: {"attempted": True, "completed_calls": count, "target_started": None}
                                   for role, count in (("compiler", 1), ("extractor", 3))},
                **{flag: False for flag in ("enabled", "execution_authorized", "signing_allowed",
                                           "installer_executed", "trust_store_changed")}}
    if change == "attempt":
        rows[0]["attempted"] = False
    elif change == "completion":
        rows[1]["completed"] = False
    elif change == "exit":
        rows[2]["exit_code"] = 1
    elif change == "count":
        observed["tool_execution"]["extractor"]["completed_calls"] = 2
    report = {"schema": "costflow.retained_unsigned_native_carrier.v1", "passed": True,
              **driver.FLAGS,
              "source": {"workflow_sha": "a" * 40, "workflow_tree": "b" * 40, "run_id": "123",
                         "attempt": 1, "controller_commit": driver.CONTROLLER,
                         "controller_tree": driver.CONTROLLER_TREE, "supply_commit": driver.SUPPLY},
              "original_profile_sha256": driver.PROFILE_SHA,
              "imported_wrapper_sha256": driver.SOURCE_PINS["scripts/cloud_wrapper_checkpoint.py"]["sha256"],
              "construction": observed, "cleanup": {"complete": True}}
    target = tmp_path / "costflow-retained-full-setup-check"
    target.mkdir()
    (target / "summary.json").write_text(json.dumps(report))
    for key, value in {"RUNNER_TEMP": str(tmp_path), "GITHUB_OUTPUT": str(tmp_path / "output"),
                       "GITHUB_SHA": "a" * 40, "CF_WORKFLOW_SHA": "a" * 40,
                       "CF_WORKFLOW_TREE": "b" * 40, "GITHUB_RUN_ID": "123"}.items():
        monkeypatch.setenv(key, value)
    if change is None:
        exec(compile(block, "workflow-report", "exec"), {})
    else:
        with pytest.raises(AssertionError):
            exec(compile(block, "workflow-report", "exec"), {})

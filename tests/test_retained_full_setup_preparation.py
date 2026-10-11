"""Data-only Full Setup input contracts using the existing synthetic package model."""
import json
import shutil
import subprocess
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_cloud_unsigned_package_diagnostic import retained as retained
from test_cloud_velopack_fixture import packaged_fixture as packaged_fixture

from scripts import cloud_full_setup as full
from scripts import cloud_unsigned_product as product
from scripts import cloud_wrapper_checkpoint as wrapper
from scripts import read_inno_payload as inno


@pytest.fixture
def full_model(retained, tmp_path, monkeypatch):
    transport, _, source, setup, _ = retained
    outer = tmp_path / "outer.zip"
    summary = {"source": source, "run_id": "123", "attempt": 1, "passed": True,
               "checks_passed": True, "cleanup": {"complete": True},
               "transport": product.file_identity(transport), **product.FALSE_FLAGS}
    with zipfile.ZipFile(outer, "x") as archive:
        archive.write(transport, "unsigned-package.zip")
        archive.writestr("summary.json", json.dumps(summary))
    original_root = product.ROOT
    root = tmp_path / "controller-inputs"
    for name in product.FULL_INPUT_PINS:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original_root / name, path)
    monkeypatch.setattr(product, "ROOT", root)
    monkeypatch.setattr(product.full_builder, "__file__", str(root / "scripts/build_full_setup.py"))
    ca = tmp_path / "synthetic-public.cer"
    ca.write_bytes(b"synthetic public certificate bytes; never installed")
    monkeypatch.setattr(product, "FULL_PUBLIC_CA", product.file_identity(ca))
    return outer, source, setup, ca, root


def prepare(model, output, **kwargs):
    outer, source, _, ca, _ = model
    return product.prepare_retained_full_setup(outer, output, kwargs.get("source", source), "123",
        kwargs.get("digest", product.file_identity(outer)["sha256"]), ca)


def test_exact_source_bound_unsigned_construction_preview_and_no_authority(full_model, tmp_path, monkeypatch):
    outer, source, setup, ca, root = full_model
    original = outer.read_bytes()
    pins = {name: product.file_identity(root / name) for name in product.FULL_INPUT_PINS}
    def forbidden(*args, **kwargs):
        pytest.fail("Data-only preparation must not acquire, launch, sign or install")
    monkeypatch.setattr(product.subprocess, "run", forbidden)
    monkeypatch.setattr(product, "diagnostic_command", forbidden)
    monkeypatch.setattr(product.acquisition, "HttpTransport", forbidden)
    monkeypatch.setattr(product.full_builder, "find_iscc", forbidden)
    monkeypatch.setattr(product.full_builder, "find_signtool", forbidden)
    monkeypatch.setattr(product.full_builder, "main", forbidden)
    output = tmp_path / "prepared"
    report = prepare(full_model, output)
    preview = json.loads((output / "full-setup-inputs.preview.json").read_bytes())
    assert report["passed"] is True and report["staged_files"] == 4
    assert preview["producer_source"] == source and preview["producer_run_id"] == "123"
    assert preview["inner_setup_kind"] == "unsigned_retained_product"
    assert preview["compiled_installer"] is None
    assert preview["expected_output_name"] == "CostFlow-Full-Setup-0.0.2.exe"
    assert {row["path"] for row in preview["extracted_files"]} == {
        "tmp/CostFlow-Setup.exe", "tmp/costflow_ca.cer", "tmp/InstallCert.ps1"}
    assert (output / "staged/dist_full/CostFlow-Setup.exe").read_bytes() == setup.read_bytes()
    assert (output / "staged/dist_full/costflow_ca.cer").read_bytes() == ca.read_bytes()
    product.signing._inventory(preview["files"], output / "staged")
    assert all(report[key] is preview[key] is False for key in product.FULL_PREPARATION_FLAGS)
    assert {name: product.file_identity(root / name) for name in pins} == pins
    assert outer.read_bytes() == original


@pytest.mark.parametrize("change", ["source", "digest", "ca", "controller"])
def test_independent_origin_and_public_input_pins_reject_mismatch(full_model, tmp_path, change):
    _, source, _, ca, root = full_model
    kwargs = {}
    if change == "source":
        kwargs["source"] = {**source, "commit": "c" * 40}
    elif change == "digest":
        kwargs["digest"] = "f" * 64
    elif change == "ca":
        ca.write_bytes(b"different public certificate")
    else:
        (root / "velopack_poc/InstallCert.ps1").write_bytes(b"different script")
    output = tmp_path / "blocked"
    with pytest.raises((product.ProductError, product.signing.PreparationError)):
        prepare(full_model, output, **kwargs)
    if output.exists():
        report = json.loads((output / "preparation.json").read_bytes())
        assert report["passed"] is False and report["execution_authorized"] is False
    assert not (output / "full-setup-inputs.preview.json").exists()


def test_extra_staged_target_is_refused(full_model, tmp_path, monkeypatch):
    stage = product.full_builder.stage_public_inputs
    def extra(root, *args):
        result = stage(root, *args)
        (root / "dist_full/Unexpected.exe").write_bytes(b"never executed")
        return result
    monkeypatch.setattr(product.full_builder, "stage_public_inputs", extra)
    output = tmp_path / "extra-target"
    with pytest.raises(product.signing.PreparationError):
        prepare(full_model, output)
    assert json.loads((output / "preparation.json").read_bytes())["passed"] is False
    assert not (output / "full-setup-inputs.preview.json").exists()


@pytest.mark.parametrize("change", ["staged", "preview"])
def test_post_staging_drift_never_receives_success(full_model, tmp_path, monkeypatch, change):
    write = product._write_diagnostic_json
    output = tmp_path / "mutated"
    def mutate(path, value):
        write(path, value)
        if path.name == "full-setup-inputs.preview.json":
            if change == "staged":
                (output / "staged/dist_full/CostFlow-Setup.exe").write_bytes(b"changed after staging")
            else:
                path.write_bytes(path.read_bytes().replace(b'"enabled": false', b'"enabled": true'))
    monkeypatch.setattr(product, "_write_diagnostic_json", mutate)
    with pytest.raises((product.ProductError, product.signing.PreparationError)):
        prepare(full_model, output)
    report = json.loads((output / "preparation.json").read_bytes())
    assert report["passed"] is False and all(report[k] is False for k in product.FULL_PREPARATION_FLAGS)


def test_replay_preserves_existing_output(full_model, tmp_path):
    output = tmp_path / "existing"
    output.mkdir()
    sentinel = output / "keep.txt"
    sentinel.write_bytes(b"existing consumer data")
    with pytest.raises(FileExistsError):
        prepare(full_model, output)
    assert sentinel.read_bytes() == b"existing consumer data"
    assert list(output.iterdir()) == [sentinel]


def test_native_adapter_is_closed_before_input_or_child(full_model, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Committed native entry must stop before inputs, credentials or children")
    monkeypatch.setattr(product, "FULL_CONSTRUCTION_ENABLED", False)
    monkeypatch.setattr(product, "prepare_retained_full_setup", forbidden)
    monkeypatch.setattr(wrapper, "owned_command", forbidden)
    monkeypatch.setattr(product.acquisition, "HttpTransport", forbidden)
    with pytest.raises(product.ProductError, match="FULL_CONSTRUCTION_DISABLED"):
        product.construct_retained_full_setup(None, tmp_path / "closed", None, None, None, None,
            None, None, deadline=0)
    assert not (tmp_path / "closed").exists()


@pytest.fixture
def native_model(full_model, tmp_path, monkeypatch):
    """Only observed-command doubles; actual retained/nested/shared readers run."""
    outer, source, setup, ca, root = full_model
    source_root = Path(product.__file__).resolve().parents[1]
    for name in ("scripts/cloud_unsigned_product.py", "scripts/cloud_full_setup.py", "scripts/read_inno_payload.py"):
        shutil.copyfile(source_root / name, root / name)
    compiler_root = tmp_path / "fixed-compiler"
    compiler_root.mkdir()
    for name in ("ISCC.exe", "ISCmplr.dll", "ISPP.dll", "Default.isl"):
        (compiler_root / name).write_bytes(("inert fixed " + name).encode())
    extractor_root = tmp_path / "fixed-extractor"
    extractor_root.mkdir()
    extractor = extractor_root / "innoextract.exe"
    extractor.write_bytes(b"inert extractor; never launched")
    compiler_path = root / full.COMPILER_LOCK
    compiler_lock = json.loads(compiler_path.read_bytes())
    compiler_lock["members"] = [{"path": p.name, **product.file_identity(p)} for p in sorted(compiler_root.iterdir())]
    compiler_path.write_text(json.dumps(compiler_lock))
    extractor_path = root / full.EXTRACTOR_LOCK
    extractor_lock = json.loads(extractor_path.read_bytes())
    extractor_lock.update(binary=product.file_identity(extractor),
        members=[{"path": extractor.name, **product.file_identity(extractor)}])
    extractor_path.write_text(json.dumps(extractor_lock))
    assert compiler_lock["enabled"] is compiler_lock["ready"] is False
    assert extractor_lock["enabled"] is extractor_lock["ready"] is extractor_lock["windows_qualified"] is False
    monkeypatch.setattr(product, "FULL_INPUT_PINS", {name: product.file_identity(root / name)
                                                  for name in product.FULL_INPUT_PINS})
    monkeypatch.setattr(full, "ROOT", root)
    monkeypatch.setattr(inno, "ROOT", root)
    monkeypatch.setattr(product, "FULL_CONSTRUCTION_ENABLED", True)  # Explicit test-only closed-entry double.
    monkeypatch.setattr(product, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(inno, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_OS", "Windows")
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    native_nested_reader = product.signing.verify_inno_payload_bound
    def nested_reader(*args):
        # Substitute only this synthetic public CA comparison, after the real
        # original/source reader has checked its unchanged signer contract.
        with monkeypatch.context() as patch:
            patch.setitem(product.signing.SIGNER, "root_sha256", product.FULL_PUBLIC_CA["sha256"])
            return native_nested_reader(*args)
    monkeypatch.setattr(product.signing, "verify_inno_payload_bound", nested_reader)
    state = {"mode": "", "calls": [], "compiled": b"MZ inert unsigned outer; never executed",
             "original": outer.read_bytes(), "locks": {str(p): p.read_bytes() for p in (compiler_path, extractor_path)}}

    def forbidden(*args, **kwargs):
        pytest.fail("Native preparation must not sign, acquire, trust, repack or use the legacy CLI")
    monkeypatch.setattr(product.acquisition, "HttpTransport", forbidden)
    monkeypatch.setattr(wrapper, "verify_signature", forbidden)
    monkeypatch.setattr(product.mechanics, "pack_verified_payload", forbidden)
    monkeypatch.setattr(product.full_builder, "main", forbidden)
    monkeypatch.setattr(product.full_builder, "find_iscc", forbidden)
    monkeypatch.setattr(product.full_builder, "find_signtool", forbidden)

    def observed_command(args, cwd, env, stream, timeout_seconds, context=None, diagnostics=None):
        assert context is None and 0 < timeout_seconds <= 120
        assert not any(k.startswith(("COSTFLOW_SIGNING_", "SIGNING_")) for k in env)
        assert not {"GH_TOKEN", "GITHUB_TOKEN", "COSTFLOW_SOURCE_READ_TOKEN"} & set(env)
        assert Path(args[0]) in {compiler_root / "ISCC.exe", extractor}
        assert str(setup) not in args and str(ca) not in args
        state["calls"].append(tuple(args))
        diagnostics["tree_cleanup_complete"] = state["mode"] != "tree"
        if state["mode"] == "timeout":
            raise subprocess.TimeoutExpired("explicit inert owned-process timeout", timeout_seconds)
        if Path(args[0]).name == "ISCC.exe":
            assert f"/dMyAppVersion={product.VERSION}" in args
            assert not any("signtool" in str(arg).lower() or str(arg).startswith("/S") for arg in args)
            destination = Path(next(a.split("=", 1)[1] for a in args if a.startswith("/dOutputDir=")))
            (destination / ("CostFlow-Full-Setup-" + product.VERSION + ".exe")).write_bytes(state["compiled"])
            if state["mode"] == "extra":
                (destination / "Unexpected.exe").write_bytes(b"unknown output; preserved on refusal")
            elif state["mode"] == "cap":
                monkeypatch.setitem(product.LIMITS, "package_total_bytes", 4)
            elif state["mode"] == "tool_drift":
                (compiler_root / "Default.isl").write_bytes(b"changed tool distribution")
            elif state["mode"] == "staging_drift":
                (cwd / "dist_full/CostFlow-Setup.exe").write_bytes(b"changed staged Setup")
            text = "explicit inert compile\n"
        elif "--data-version" in args:
            text = "unknown" if state["mode"] == "version" else "6.4.0.1 (unicode)\n"
        elif "--list" in args:
            text = "".join(f"{p.stat().st_size} tmp\\{p.name}\r\n" for p in sorted((cwd / "dist_full").iterdir()))
        else:
            destination = Path(args[args.index("--output-dir") + 1]) / "tmp"
            destination.mkdir()
            for p in (cwd / "dist_full").iterdir():
                shutil.copyfile(p, destination / p.name)
            if state["mode"] == "extracted_drift":
                (destination / "CostFlow-Setup.exe").write_bytes(b"different extracted bytes")
            text = "explicit inert extract\n"
        stream.write(text.encode())
        return 0
    monkeypatch.setattr(wrapper, "owned_command", observed_command)
    return {"model": full_model, "state": state, "compiler": compiler_root, "extractor": extractor,
            "lock": extractor_lock, "root": root}


def native_construct(fixture, output, **kwargs):
    outer, source, _, ca, _ = fixture["model"]
    return product.construct_retained_full_setup(outer, output, kwargs.get("source", source), "123",
        kwargs.get("digest", product.file_identity(outer)["sha256"]), ca,
        fixture["compiler"], fixture["extractor"], deadline=time.monotonic() + 120)


def test_native_adapter_reuses_readers_compiles_once_and_cleans_exact_files(native_model, tmp_path):
    output = tmp_path / "native-success"
    report = native_construct(native_model, output)
    state = native_model["state"]
    assert report["passed"] is report["temporary_cleanup_complete"] is True
    assert len(state["calls"]) == 4 and sum(Path(call[0]).name == "ISCC.exe" for call in state["calls"]) == 1
    assert report["extraction"]["file_count"] == report["nested"]["file_count"] == 3
    assert report["nested"]["velopack_setup"]["embedded_package_matches"] is True
    assert report["extraction"]["setup_data_version"] == "6.4.0.1 (unicode)"
    assert all(row["tree_cleanup_complete"] is True for row in report["processes"])
    assert all(report[key] is False for key in product.FULL_PREPARATION_FLAGS
               if key not in {"compiler_executed", "extractor_executed"})
    assert list((output / "unsigned").iterdir())[0].read_bytes() == state["compiled"]
    cleanup = json.loads((output / "cleanup-manifest.json").read_bytes())
    assert len(cleanup["files"]) == 8 and not Path(cleanup["owned_root"]).exists()
    assert native_model["model"][0].read_bytes() == state["original"]
    assert all(Path(path).read_bytes() == raw for path, raw in state["locks"].items())
    # Sharing the byte implementation must not weaken the existing production entry.
    with pytest.raises(inno.ExtractionError, match="INNO_PLATFORM_REJECTED"):
        inno.extract_known(native_model["extractor"], native_model["lock"], None, {}, tmp_path / "production",
                           run=lambda *_: pytest.fail("pending production reader must never launch"))


@pytest.mark.parametrize("change", ["source", "digest", "replay"])
def test_native_adapter_origin_and_replay_reject_before_child(native_model, tmp_path, change):
    output = tmp_path / ("origin-" + change)
    kwargs = {}
    if change == "source":
        kwargs["source"] = {**native_model["model"][1], "commit": "c" * 40}
    elif change == "digest":
        kwargs["digest"] = "f" * 64
    else:
        output.mkdir()
        (output / "keep.txt").write_bytes(b"existing data")
    with pytest.raises((product.ProductError, FileExistsError)):
        native_construct(native_model, output, **kwargs)
    assert native_model["state"]["calls"] == []
    if change == "replay":
        assert (output / "keep.txt").read_bytes() == b"existing data"


@pytest.mark.parametrize("mode", ["version", "cap", "tool_drift", "staging_drift", "extracted_drift", "timeout"])
def test_native_adapter_failed_readback_or_owned_child_never_publishes(native_model, tmp_path, mode):
    native_model["state"]["mode"] = mode
    output = tmp_path / ("failed-" + mode)
    with pytest.raises((product.ProductError, product.signing.PreparationError, inno.ExtractionError, subprocess.TimeoutExpired)):
        native_construct(native_model, output)
    report = json.loads((output / "construction.json").read_bytes())
    assert report["passed"] is False and report["temporary_cleanup_complete"] is True
    assert not (output / "unsigned").exists() and not list(output.glob("inno-owned-*"))
    assert native_model["model"][0].read_bytes() == native_model["state"]["original"]


@pytest.mark.parametrize("mode", ["extra", "tree"])
def test_native_adapter_unknown_files_and_incomplete_job_are_preserved_on_refusal(native_model, tmp_path, mode):
    native_model["state"]["mode"] = mode
    output = tmp_path / ("preserved-" + mode)
    with pytest.raises(product.ProductError):
        native_construct(native_model, output)
    report = json.loads((output / "construction.json").read_bytes())
    assert report["passed"] is report["temporary_cleanup_complete"] is False
    assert "cleanup_failure_code" in report and not (output / "unsigned").exists()
    assert list(output.glob("inno-owned-*"))
    if mode == "extra":
        assert list(output.glob("inno-owned-*/compiled/Unexpected.exe"))[0].read_bytes() == b"unknown output; preserved on refusal"


def test_native_adapter_post_copy_drift_removes_only_its_unsigned_candidate(native_model, tmp_path, monkeypatch):
    output = tmp_path / "post-copy-drift"
    identity = product.file_identity
    candidate = output / "unsigned" / ("CostFlow-Full-Setup-" + product.VERSION + ".exe")
    def mutate_after_copy(path):
        value = identity(path)
        if Path(path) == candidate:
            (output / "inputs/preparation.json").write_bytes(b"changed after public copy")
        return value
    monkeypatch.setattr(product, "file_identity", mutate_after_copy)
    with pytest.raises(product.ProductError, match="FULL_CONSTRUCTION_INPUT_DRIFT"):
        native_construct(native_model, output)
    report = json.loads((output / "construction.json").read_bytes())
    cleanup = json.loads((output / "cleanup-manifest.json").read_bytes())
    assert report["passed"] is False and report["temporary_cleanup_complete"] is True
    assert not candidate.exists() and len(cleanup["files"]) == 9
    assert str(candidate) in {row["path"] for row in cleanup["files"]}
    assert (output / "inputs/preparation.json").read_bytes() == b"changed after public copy"
    assert native_model["model"][0].read_bytes() == native_model["state"]["original"]


def test_native_dependency_preflight_precedes_inputs_tools_and_output(tmp_path, monkeypatch):
    monkeypatch.setattr(product, "FULL_CONSTRUCTION_ENABLED", True)
    monkeypatch.setattr(product, "sys", SimpleNamespace(platform="win32"))
    for name, value in {"GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows",
                        "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_RUN_ATTEMPT": "1"}.items():
        monkeypatch.setenv(name, value)
    def missing_dependency():
        wrapper.require(False, "PROCESS_IDENTITY_DEPENDENCY")
    def forbidden(*args, **kwargs):
        pytest.fail("Dependency import must precede input/tool/output work")
    monkeypatch.setattr(wrapper, "process_identity_preflight", missing_dependency)
    monkeypatch.setattr(product, "file_identity", forbidden)
    monkeypatch.setattr(wrapper, "owned_command", forbidden)
    with pytest.raises(product.signing.PreparationError, match="PROCESS_IDENTITY_DEPENDENCY"):
        product.construct_retained_full_setup(None, tmp_path / "missing-dependency", None, None, None, None,
            None, None, deadline=0)
    assert not (tmp_path / "missing-dependency").exists()


@pytest.mark.parametrize("mode", ["timeout", "tool_drift", "version"])
def test_native_attempt_receipts_never_claim_no_execution_after_launch_request(native_model, tmp_path, mode):
    native_model["state"]["mode"] = mode
    output = tmp_path / ("execution-evidence-" + mode)
    with pytest.raises((product.ProductError, inno.ExtractionError, subprocess.TimeoutExpired)):
        native_construct(native_model, output)
    report = json.loads((output / "construction.json").read_bytes())
    compiler = report["tool_execution"]["compiler"]
    extractor = report["tool_execution"]["extractor"]
    assert compiler["attempted"] is True and compiler["target_started"] is None
    assert report["compiler_executed"] is None and report["passed"] is False
    assert report["processes"][0]["attempted"] is True
    if mode == "timeout":
        assert compiler["completed_calls"] == 0 and report["processes"][0]["exit_code"] is None
    else:
        assert compiler["completed_calls"] == 1 and report["processes"][0]["exit_code"] == 0
    if mode == "version":
        assert report["extractor_executed"] is None and extractor["attempted"] is True
        assert extractor["target_started"] is None and extractor["completed_calls"] == 1
    else:
        assert report["extractor_executed"] is False and extractor["attempted"] is False
    assert all(report[key] is False for key in product.FULL_PREPARATION_FLAGS
               if key not in {"compiler_executed", "extractor_executed"})

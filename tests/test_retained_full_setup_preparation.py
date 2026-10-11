"""Data-only Full Setup input contracts using the existing synthetic package model."""
import json
import shutil
import zipfile

import pytest
from test_cloud_unsigned_package_diagnostic import retained as retained
from test_cloud_velopack_fixture import packaged_fixture as packaged_fixture

from scripts import cloud_unsigned_product as product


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

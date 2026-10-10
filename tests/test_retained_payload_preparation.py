"""Portable retained-payload preparation; synthetic bytes never execute or sign."""
import hashlib
import json
import struct
import zipfile

import pytest
from test_cloud_unsigned_package_diagnostic import retained as retained
from test_cloud_velopack_fixture import packaged_fixture as packaged_fixture

from scripts import cloud_unsigned_product as product


@pytest.fixture
def model(retained, tmp_path):
    transport, _, source, setup, old_full = retained
    with zipfile.ZipFile(transport) as z:
        metadata = {name: z.read(name) for name in product.RETAINED_METADATA}
        source_archive = tmp_path / "source-original.zip"
        source_archive.write_bytes(z.read("source.zip"))
    with zipfile.ZipFile(old_full) as z:
        members = {name.replace("Fixture.exe", "CostFlow.exe").replace("Fixture_ExecutionStub.exe", "CostFlow_ExecutionStub.exe"):z.read(name)
                   for name in z.namelist()}
    return {"source":source, "source_archive":source_archive, "metadata":metadata,
            "members":members, "setup_prefix":setup.read_bytes()[:64]}


def outer_model(model, root, change=None):
    root.mkdir()
    members = model["members"].copy()
    if change == "extra_full_member":
        members["lib/app/Unexpected.exe"] = b"synthetic extra role; never executed"
    full = root / "full.nupkg"
    with zipfile.ZipFile(full, "x") as z:
        for name, body in members.items():
            z.writestr(name, body)
    setup = root / "setup.exe"
    setup.write_bytes(model["setup_prefix"] + struct.pack("<qq",128,full.stat().st_size)
        + product.signing.VELOPACK_BUNDLE_MARKER + b"\0"*16 + full.read_bytes() + b"synthetic trailer")
    generated = {"Squirrel.exe", "CostFlow_ExecutionStub.exe", "sq.version", "Unexpected.exe"}
    rows = [{"path":name.removeprefix("lib/app/"), "bytes":len(body), "sha256":hashlib.sha256(body).hexdigest()}
            for name,body in members.items() if name.startswith("lib/app/") and name.removeprefix("lib/app/") not in generated]
    if change == "payload_hash":
        rows[0]["sha256"] = "f"*64
    elif change == "extra_target":
        rows.append({"path":"Setup.exe", "bytes":1, "sha256":hashlib.sha256(b"x").hexdigest()})
    elif change == "missing_baked":
        rows = [r for r in rows if r["path"] != "_internal/_baked_version.txt"]
    elif change == "alias":
        rows.append({**rows[0], "path":rows[0]["path"].swapcase()})
    metadata = model["metadata"].copy()
    experiment = json.loads(metadata["experiment.json"])
    experiment.update(payload=rows, packages=[{"path":p.name,**product.file_identity(p)} for p in (setup,full)],
        readback={"full":{"content_digest":product.package_content_digest(full)}})
    if change == "activation":
        experiment["signing_allowed"] = True
    metadata["experiment.json"] = json.dumps(experiment).encode()
    transport = root / "transport.zip"
    product.make_retained_transport(transport,model["source_archive"],setup,full,metadata,experiment)
    summary = {"source":model["source"],"run_id":"123","attempt":1,"passed":True,"checks_passed":True,
               "cleanup":{"complete":True},"transport":product.file_identity(transport),**product.FALSE_FLAGS}
    outer = root / "outer.zip"
    with zipfile.ZipFile(outer,"x") as z:
        z.write(transport,"unsigned-package.zip")
        z.writestr("summary.json",json.dumps(summary))
    return outer,rows


def test_exact_original_payload_and_existing_inventory_shape_without_rebuild_or_authority(model,tmp_path,monkeypatch):
    outer,rows = outer_model(model,tmp_path/"model")
    def forbidden(*args,**kwargs):
        pytest.fail("Data preparation must not launch or acquire anything")
    monkeypatch.setattr(product.subprocess,"run",forbidden)
    monkeypatch.setattr(product,"diagnostic_command",forbidden)
    monkeypatch.setattr(product.acquisition,"HttpTransport",forbidden)
    output = tmp_path / "prepared"
    original = outer.read_bytes()
    result = product.prepare_retained_payload(outer,output,model["source"],"123",product.file_identity(outer)["sha256"])
    inventory = json.loads((output/"normalized-inventory.preview.json").read_text())
    assert (output/"normalized-inventory.preview.json").read_bytes() == json.dumps(
        inventory,sort_keys=True,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()
    assert inventory["schema"] == "costflow.fixed_signing_inventory.v1"
    assert inventory["sign_targets"] == ["CostFlow.exe"] and inventory["files"] == sorted(rows,key=lambda r:r["path"])
    assert product.signing.inventory_rows(output/"payload") == sorted(rows,key=lambda r:r["path"])
    assert not any((output/"payload"/name).exists() for name in ("Squirrel.exe","CostFlow_ExecutionStub.exe","sq.version"))
    assert result["passed"] and result["signer_intake_accepted"] is False and result["execution_enabled"] is False
    assert result["authenticated_api_provenance_verified"] is False
    assert all(result[key] is False for key in product.FALSE_FLAGS)
    assert outer.read_bytes() == original


@pytest.mark.parametrize("change",["payload_hash","extra_target","missing_baked","alias","extra_full_member","activation"])
def test_self_consistent_outer_metadata_cannot_expand_roles_or_override_payload_proofs(model,tmp_path,change):
    outer,_ = outer_model(model,tmp_path/"model",change)
    output = tmp_path / "blocked"
    with pytest.raises((product.ProductError,product.signing.PreparationError)):
        product.prepare_retained_payload(outer,output,model["source"],"123",product.file_identity(outer)["sha256"])
    result = json.loads((output/"preparation.json").read_text())
    assert result["passed"] is False and result["signer_intake_accepted"] is False
    assert not (output/"normalized-inventory.preview.json").exists()


def test_existing_output_refused_and_original_artifact_hash_is_independent(model,tmp_path):
    outer,_ = outer_model(model,tmp_path/"model")
    output = tmp_path / "existing"
    output.mkdir()
    (output/"keep.txt").write_text("preserve")
    with pytest.raises(FileExistsError):
        product.prepare_retained_payload(outer,output,model["source"],"123",product.file_identity(outer)["sha256"])
    assert (output/"keep.txt").read_text() == "preserve"
    with pytest.raises(product.ProductError,match="OUTER_HASH"):
        product.prepare_retained_payload(outer,tmp_path/"wrong-hash",model["source"],"123","f"*64)


def test_final_payload_mutation_is_failure_after_preview_creation(model,tmp_path,monkeypatch):
    outer,_ = outer_model(model,tmp_path/"model")
    output = tmp_path / "changed"
    identity = product.file_identity
    def mutate(path):
        value = identity(path)
        if path.name == "normalized-inventory.preview.json":
            (output/"payload/CostFlow.exe").write_bytes(b"changed after first payload readback")
        return value
    monkeypatch.setattr(product,"file_identity",mutate)
    with pytest.raises(product.signing.PreparationError):
        product.prepare_retained_payload(outer,output,model["source"],"123",identity(outer)["sha256"])
    assert json.loads((output/"preparation.json").read_text())["passed"] is False

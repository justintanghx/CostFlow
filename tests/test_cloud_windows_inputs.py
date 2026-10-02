"""Bounded input assembly contracts, with synthetic files only."""

import json

import pytest
import yaml

from scripts import cloud_windows_inputs as inputs


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    artifact = tmp_path / "artifact"
    acquired = tmp_path / "acquired"
    artifact.mkdir()
    acquired.mkdir()
    local = artifact / "metadata.json"
    remote = acquired / "synthetic.nupkg"
    local.write_bytes(b"synthetic metadata")
    remote.write_bytes(b"synthetic package never executed")
    rows = {str(index): {"name": path.name, "bytes": path.stat().st_size,
                         "sha256": inputs.acceptance.digest(path)} for index, path in enumerate((local, remote))}
    freeze = artifact / "freeze.json"
    value = {"ready": True, "source": {"commit": "a" * 40, "tree": "b" * 40}, "assets": rows}
    freeze.write_text(json.dumps(value))
    monkeypatch.setattr(inputs.cloud_dev, "check_source", lambda **kwargs: {})
    return freeze, acquired, tmp_path / "assembled", value


def apply(fixture):
    freeze, acquired, output, _ = fixture
    return inputs.assemble(freeze, inputs.acceptance.digest(freeze), acquired, str(output))


def test_assemble_only_frozen_files_and_exact_manifest(fixture):
    freeze, acquired, output, _ = fixture
    (acquired / "unlisted.exe").write_bytes(b"do not copy")
    result = apply(fixture)
    assert result["prepared"] is True and result["executed"] is False
    assert result["files"] == 2 and result["uploaded_binaries"] is False
    assert {path.name for path in output.iterdir()} == {"metadata.json", "synthetic.nupkg", "freeze.json"}
    assert (output / "freeze.json").read_bytes() == freeze.read_bytes()


@pytest.mark.parametrize("corruption", ["missing", "duplicate", "size", "hash", "symlink"])
def test_drift_refused_before_output_created(fixture, corruption):
    freeze, acquired, output, _ = fixture
    package = acquired / "synthetic.nupkg"
    if corruption == "missing":
        package.unlink()
    elif corruption == "duplicate":
        (freeze.parent / package.name).write_bytes(package.read_bytes())
    elif corruption == "size":
        package.write_bytes(b"changed")
    elif corruption == "hash":
        package.write_bytes(b"x" * package.stat().st_size)
    else:
        target = acquired / "actual.nupkg"
        package.rename(target)
        package.symlink_to(target)
    with pytest.raises(RuntimeError):
        apply(fixture)
    assert not output.exists()


@pytest.mark.parametrize("name", ["../outside", "dir/input", "bad\\name", "file:stream", "freeze.json"])
def test_names_cannot_escape_or_overlap_manifest(fixture, name):
    freeze, _, output, value = fixture
    value["assets"]["0"]["name"] = name
    freeze.write_text(json.dumps(value))
    with pytest.raises(RuntimeError):
        apply(fixture)
    assert not output.exists()


def test_existing_output_is_preserved(fixture):
    output = fixture[2]
    output.mkdir()
    witness = output / "preserve"
    witness.write_bytes(b"owned elsewhere")
    with pytest.raises(FileExistsError):
        apply(fixture)
    assert witness.read_bytes() == b"owned elsewhere"


def test_total_cap_refused_before_output(fixture, monkeypatch):
    monkeypatch.setattr(inputs, "MAX_INPUT_BYTES", 1)
    monkeypatch.setattr(inputs.acceptance, "bound_file", lambda *args: pytest.fail("Must cap before hashing"))
    with pytest.raises(RuntimeError, match="1GiB"):
        apply(fixture)
    assert not fixture[2].exists()


@pytest.mark.parametrize("size", [True, -1, 0, 256 * 1024**2 + 1, "10"])
def test_file_caps_precede_body_hash(fixture, monkeypatch, size):
    freeze, _, output, value = fixture
    value["assets"]["0"]["bytes"] = size
    freeze.write_text(json.dumps(value))
    monkeypatch.setattr(inputs.acceptance, "bound_file", lambda *args: pytest.fail("Must cap before hashing"))
    with pytest.raises(RuntimeError):
        apply(fixture)
    assert not output.exists()


@pytest.mark.parametrize("root_index", [0, 1])
def test_output_never_modifies_input_root(fixture, root_index):
    freeze, acquired, _, _ = fixture
    root = (freeze.parent, acquired)[root_index]
    output = root / "new-inputs"
    with pytest.raises(RuntimeError, match="separate"):
        inputs.assemble(freeze, inputs.acceptance.digest(freeze), acquired, str(output))
    assert not output.exists()


def test_source_drift_refused_before_copy(fixture, monkeypatch):
    def reject(**kwargs):
        raise RuntimeError("Source changed")
    monkeypatch.setattr(inputs.cloud_dev, "check_source", reject)
    with pytest.raises(RuntimeError, match="Source changed"):
        apply(fixture)
    assert not fixture[2].exists()


def test_manifest_hash_and_parent_symlink_refused(fixture, tmp_path):
    freeze, acquired, output, _ = fixture
    with pytest.raises(RuntimeError, match="SHA differs"):
        inputs.assemble(freeze, "0" * 64, acquired, str(output))
    alias = tmp_path / "alias"
    alias.symlink_to(freeze.parent, target_is_directory=True)
    with pytest.raises(RuntimeError, match="symlink ancestors"):
        inputs.assemble(alias / freeze.name, inputs.acceptance.digest(freeze), acquired, str(output))
    assert not output.exists()


def test_workflow_token_scope_and_exact_asset_assembly():
    path = inputs.cloud_dev.ROOT / ".github/workflows/cloud-windows-acceptance.yml"
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    job = workflow["jobs"]["windows"]
    assert job["if"].lstrip().startswith("false &&")
    assert "GITHUB_TOKEN" not in job["env"]
    token_steps = [step for step in job["steps"] if "GITHUB_TOKEN" in step.get("env", {})]
    assert len(token_steps) == 1 and "scripts/cloud_release_assets.py" in token_steps[0]["run"]
    assert "--manifest-sha256" in token_steps[0]["run"]
    assembly = [step for step in job["steps"] if "scripts/cloud_windows_inputs.py" in step.get("run", "")]
    assert len(assembly) == 1 and "--freeze-sha256" in assembly[0]["run"]
    assert all(value == "" for key, value in job["env"].items() if key.startswith("FROZEN_"))
    assert job["steps"][-1]["with"]["path"].endswith("/evidence/receipt.json")


def test_acquisition_example_preserves_original_setup_absence():
    from scripts import cloud_release_assets

    path = inputs.cloud_dev.ROOT / "scripts/cloud_release_assets.example.json"
    value = json.loads(path.read_text())
    assert value["ready"] is False
    assert {row["asset_id"] for row in value["assets"]} == {597402415, 597402411, 597830626}
    assert not any(row["name"] == "CostFlow-win-Setup-2.4.5.exe" for row in value["assets"])
    for row in value["assets"]:
        assert row == cloud_release_assets.known_asset(row["asset_id"])

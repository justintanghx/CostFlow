"""Keep reviewed material hashes bound to repository bytes, independently per reference."""
from __future__ import annotations

import hashlib
import shutil

import pytest

from scripts import server_rebuild_reference as mod

DEFINITION = mod.read_definition(mod.DEFAULT)
MATERIALS = [
    pytest.param(row, id=f"{group}:{row['path']}")
    for group, rows in (
        ("upstream", DEFINITION["upstream"]["files"]),
        ("numbered_business", DEFINITION["migrations"]["numbered_business"]),
        ("project_artifacts", DEFINITION["migrations"]["project_artifacts"]),
    )
    for row in rows
]


@pytest.mark.parametrize("row", MATERIALS)
def test_repository_material_matches_protected_manifest(row):
    # Read the checked-in binding unchanged; never derive expected hashes from
    # the current file. Each node names the material whose binding has drifted.
    mod.checked_artifact(row, mod.ROOT)


@pytest.mark.parametrize("dockerfile", ["business_api/Dockerfile", "admin_service/Dockerfile", "ai_gateway/Dockerfile"])
def test_complete_reference_rejects_single_dockerfile_byte_drift(tmp_path, dockerfile):
    definition = mod.read_definition(mod.DEFAULT)
    rows = (definition["upstream"]["files"] + definition["migrations"]["numbered_business"]
            + definition["migrations"]["project_artifacts"])
    for row in rows:
        target = tmp_path / row["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(mod.ROOT / row["path"], target)
    validated = mod.validate(definition, root=tmp_path)
    assert validated["definition_valid"] is True and validated["ready"] is False
    assert validated["execution_supported"] is False
    assert len(definition["production_parameters"]) == 152
    assert all(row["value"] is None for row in definition["production_parameters"].values())
    target = tmp_path / dockerfile
    data = bytearray(target.read_bytes())
    data[0] ^= 1
    target.write_bytes(data)
    with pytest.raises(mod.ReferenceError, match="^artifact_changed$"):
        mod.validate(definition, root=tmp_path)


@pytest.fixture
def complete_audit_source(tmp_path):
    definition = mod.read_definition(mod.DEFAULT)
    paths = {row["path"] for row in (definition["upstream"]["files"]
             + definition["migrations"]["numbered_business"] + definition["migrations"]["project_artifacts"])}
    paths |= {service["source_definition"] for service in definition["services"].values()}
    paths.add("admin_service/backup.sh")
    for service in ("business_api", "admin_service", "ai_gateway"):
        paths |= {service + "/" + name for name in mod.service_inputs.verified_inputs(mod.ROOT / service)["source_files"]}
    for path in paths:
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(mod.ROOT / path, target)
    return tmp_path, definition


def test_source_audit_lists_and_checks_declared_build_inputs(complete_audit_source):
    root, definition = complete_audit_source
    result = mod.recovery_audit(definition, root=root)
    for service in ("business_api", "admin_service", "ai_gateway", "projection_job_executor", "diagnostics_retention"):
        build = "business_api" if service in {"projection_job_executor", "diagnostics_retention"} else service
        expected = {build + "/" + name for name in mod.service_inputs.verified_inputs(root / build)["source_files"]}
        row = result["services"][service]
        assert expected <= {file["path"] for file in row["source_files"]}
        assert all(file["sha256"] == hashlib.sha256((root / file["path"]).read_bytes()).hexdigest()
                   for file in row["source_files"])
        assert row["image_identity_verified"] is False and row["production_reconstructable"] is False
    assert result["production_calls"] == 0 and result["production_recovery_qualified"] is False


@pytest.mark.parametrize("path", [
    "business_api/requirements.lock", "admin_service/requirements.txt", "ai_gateway/build-constraints.txt",
    "admin_service/base-image.manifest.json", "business_api/base-image.amd64.manifest.json",
    "ai_gateway/base-image.amd64.config.json", "admin_service/build-lock.json",
])
def test_source_audit_rejects_declared_build_input_drift(complete_audit_source, path):
    root, definition = complete_audit_source
    target = root / path
    raw = bytearray(target.read_bytes())
    raw[0] ^= 1
    target.write_bytes(raw)
    with pytest.raises(mod.ReferenceError, match="^service_build_inputs_changed$"):
        mod.recovery_audit(definition, root=root)


@pytest.mark.parametrize("path,stale_sha256", [
    ("scripts/phase9_local_dump_restore.py",
     "a153b4074bf7f71d3c50ed6b496f53aeae8b6c429f59d4413287244ec65b559a"),
    ("scripts/staging_restore_binding.py",
     "17c4727a2ac5e5514dd13f0227a94fb39106402b6cd6c6e66427b31c0b9bb09e"),
])
@pytest.mark.parametrize("mutation", ["stale_hash", "wrong_hash", "changed_bytes"])
def test_repaired_project_binding_rejects_drift(tmp_path, path, stale_sha256, mutation):
    definition = mod.read_definition(mod.DEFAULT)
    row = next(row for row in definition["migrations"]["project_artifacts"]
               if row["path"] == path)
    mod.checked_artifact(row, mod.ROOT)
    root = mod.ROOT
    if mutation == "changed_bytes":
        root = tmp_path
        target = root / path
        target.parent.mkdir(parents=True)
        target.write_bytes((mod.ROOT / path).read_bytes() + b"\n# inert test-only drift\n")
    else:
        row["sha256"] = stale_sha256 if mutation == "stale_hash" else "0" * 64
    with pytest.raises(mod.ReferenceError, match="^artifact_changed$"):
        mod.checked_artifact(row, root)

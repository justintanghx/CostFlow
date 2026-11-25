"""Only synthetic files/runner outputs. No daemon, network, shell or acceptance."""

import copy
import hashlib
import io
import json
import sys
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import release_io as r
from artifact_identity import file_sha, inspect_archive, verify_engine_image

NOW = datetime(2026, 11, 10, 12, tzinfo=UTC)


def test_target_mount_order_changes_preserve_all_identity_fields_and_approved_encoding():
    approved = [
        {"source": "/data", "destination": "/db", "rw": True},
        {"source": "/init", "destination": "/init.sql", "rw": False},
    ]
    assert r.ordered_target_mounts(list(reversed(approved)), approved) == approved
    assert r.ordered_target_mounts([], []) == []


@pytest.mark.parametrize("change", ["missing", "extra", "source", "rw", "bool_type", "duplicate"])
def test_target_mount_order_normalization_does_not_hide_drift(change):
    approved = [{"source": "/data", "destination": "/db", "rw": True}]
    observed = copy.deepcopy(approved)
    if change == "missing":
        observed = []
    elif change == "extra":
        observed.append({"source": "/other", "destination": "/other", "rw": True})
    elif change == "duplicate":
        observed.append(dict(observed[0]))
    elif change == "bool_type":
        observed[0]["rw"] = 1
    else:
        observed[0][change] = "/other" if change == "source" else False
    with pytest.raises(RuntimeError):
        r.ordered_target_mounts(observed, approved)


def tar_bytes(files):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return output.getvalue()


def make_archive(path, content=b"one", *, corrupt_platform=False):
    layer = tar_bytes({"app/file": content})
    blobs = {}

    def blob(raw):
        digest = hashlib.sha256(raw).hexdigest()
        blobs["blobs/sha256/" + digest] = raw
        return "sha256:" + digest

    layer_id = blob(layer)
    config_id = blob(
        json.dumps(
            {
                "architecture": "amd64",
                "os": "linux",
                "rootfs": {"diff_ids": [layer_id]},
                "config": {"Labels": {"test": "synthetic"}, "Env": ["A=B"]},
            }
        ).encode()
    )
    platform = blob(
        json.dumps(
            {
                "config": {"digest": config_id},
                "layers": [{"digest": "sha256:" + "0" * 64 if corrupt_platform else layer_id}],
            }
        ).encode()
    )
    index = blob(
        json.dumps(
            {
                "manifests": [
                    {"digest": platform, "platform": {"architecture": "amd64", "os": "linux"}}
                ]
            }
        ).encode()
    )
    files = {
        **blobs,
        "index.json": json.dumps({"manifests": [{"digest": index}]}).encode(),
        "manifest.json": json.dumps(
            [
                {
                    "Config": "blobs/sha256/" + config_id[7:],
                    "Layers": ["blobs/sha256/" + layer_id[7:]],
                    "RepoTags": ["synthetic:test"],
                }
            ]
        ).encode(),
    }
    path.write_bytes(tar_bytes(files))
    return inspect_archive(path, file_sha(path), path.stat().st_size)


def bare_io(tmp_path):
    value = r.LocalReleaseIO.__new__(r.LocalReleaseIO)
    value.clock = lambda: NOW
    value.deadline = NOW + timedelta(hours=1)
    value.owner = None
    value.archives, value.loaded, value.descriptors = {}, {}, {}
    value.cfg = {
        "stage_directory": str(tmp_path / "costflow-2426-test"),
        "paths": {"staging": str(tmp_path), "temporary": str(tmp_path)},
        "artifacts": {},
        "engine_mode": "oci",
        "load_timeout_seconds": 100,
    }
    value.plan = {"artifact_sha256": {}}
    value.latest = {"phase": "before_stage"}
    value.assert_reserve = lambda: None
    owner = SimpleNamespace(
        assert_owned=lambda: None, owner_sha256="a" * 64, acquired_at=NOW, path="/test-lock"
    )
    return value, owner


def actual_image(descriptor):
    return {
        "Id": descriptor["oci_index"],
        "Os": "linux",
        "Architecture": "amd64",
        "RootFS": {"Layers": descriptor["diff_ids"]},
        "Config": descriptor["config"],
    }


@pytest.mark.parametrize("fault", ["none", "partial", "archive", "incoming"])
@pytest.mark.parametrize("operation", ["contract-091092", "sfh-receipt-092"])
def test_restored_archive_pair_is_verified_without_rewriting(tmp_path, monkeypatch, fault, operation):
    obj, owner = bare_io(tmp_path)
    obj.plan.update(operation=operation, pristine_resume={})
    if operation == "contract-091092":
        obj.plan["contract_release_only"] = True
        obj.contract_admission = SimpleNamespace(release_only=True)
        obj.contract_input_phase = "archives"
    obj.restored_containers = {"original": {"id": "original-id"}}
    obj.input_stream = io.BytesIO(b"x" if fault == "incoming" else b"")
    directory = Path(obj.cfg["stage_directory"])
    directory.mkdir(mode=0o700)
    # This test uses caller-owned temporary files on Windows and POSIX.
    monkeypatch.setattr(r, "require_private_release_directory", lambda path: None)
    for role in ("candidate", "recovery"):
        obj.descriptors[role] = make_archive(directory / (role + ".tar"), role.encode())
    if fault == "partial":
        (directory / "candidate.tar.partial").touch()
    if fault == "archive":
        (directory / "candidate.tar").write_bytes(b"changed")
    def contents():
        return {f.name: (file_sha(f), f.stat().st_mtime_ns) for f in directory.iterdir()}
    before = contents()
    if fault == "none":
        obj.stage_and_verify(owner)
        assert getattr(obj, "contract_input_phase", None) == ("complete" if operation == "contract-091092" else None)
        assert set(obj.archives) == {"recovery", "candidate"}
    else:
        with pytest.raises(RuntimeError):
            obj.stage_and_verify(owner)
        assert getattr(obj, "contract_input_phase", None) == ("archives" if operation == "contract-091092" else None)
    assert contents() == before


@pytest.mark.parametrize("fault", ["none", "stopped-candidate", "new-container", "stopped-original"])
def test_restored_container_set_includes_stopped_references(tmp_path, fault):
    obj, _owner = bare_io(tmp_path)
    obj.plan["candidate_image"] = "new"
    obj.restored_containers = {"api": {"id": "original", "image": "old"}}
    rows = [{"Name": "/api", "Id": "original", "Image": "old", "State": {"Running": True}}]
    if fault == "stopped-candidate":
        rows.append({"Name": "/other", "Id": "other", "Image": "new", "State": {"Running": False}})
    elif fault == "new-container":
        rows[0]["Id"] = "other"
    elif fault == "stopped-original":
        rows[0]["State"]["Running"] = False
    if fault == "none":
        obj.verify_restored_containers(rows)
    else:
        with pytest.raises(RuntimeError):
            obj.verify_restored_containers(rows)


def test_archive_proves_dual_identity_not_string_substitution(tmp_path):
    d = make_archive(tmp_path / "a.tar")
    a = actual_image(d)
    assert verify_engine_image(a, d, "oci") == d["oci_index"]
    with pytest.raises(RuntimeError, match="identity"):
        verify_engine_image(a, d, "classic")
    a["Id"] = d["config_id"]
    assert verify_engine_image(a, d, "classic") == d["config_id"]
    a["RootFS"]["Layers"] = []
    with pytest.raises(RuntimeError, match="layer"):
        verify_engine_image(a, d, "classic")


def test_archive_rejects_unconnected_platform_layers(tmp_path):
    with pytest.raises(RuntimeError, match="platform/archive"):
        make_archive(tmp_path / "bad.tar", corrupt_platform=True)


@pytest.mark.parametrize("fault", ["none", "early-eof", "extra", "wrong-order", "changed-hash"])
def test_bounded_stream_direct_staging(tmp_path, fault):
    obj, owner = bare_io(tmp_path)
    stream = []
    for role, content in [("recovery", b"recovery"), ("candidate", b"candidate")]:
        p = tmp_path / (role + ".source")
        d = make_archive(p, content)
        obj.descriptors[role] = d
        obj.cfg["artifacts"][role] = {}
        stream.append(p.read_bytes())
    raw = b"".join(stream)
    if fault == "early-eof":
        raw = raw[:-1]
    if fault == "extra":
        raw += b"EXTRA"
    if fault == "wrong-order":
        raw = b"".join(reversed(stream))
    if fault == "changed-hash":
        raw = b"X" + raw[1:]
    obj.input_stream = io.BytesIO(raw)
    if fault == "none":
        obj.stage_and_verify(owner)
        assert all(
            file_sha(obj.archives[k]) == d["archive_sha256"] for k, d in obj.descriptors.items()
        )
    else:
        with pytest.raises(RuntimeError):
            obj.stage_and_verify(owner)
        assert list(Path(obj.cfg["stage_directory"]).glob("*.partial"))


def test_production_rejects_second_target_source_copy(tmp_path):
    obj, owner = bare_io(tmp_path)
    obj.descriptors["recovery"] = make_archive(tmp_path / "source.tar")
    obj.cfg["artifacts"]["recovery"] = {"source_path": str(tmp_path / "source.tar")}
    with pytest.raises(RuntimeError, match="source copies"):
        obj.stage_and_verify(owner)


@pytest.mark.parametrize("fault", ["none", "tag-conflict", "chain-drift", "load-failure"])
def test_real_load_call_existing_image_is_bounded_and_tag_safe(tmp_path, fault):
    obj, owner = bare_io(tmp_path)
    directory = Path(obj.cfg["stage_directory"])
    directory.mkdir()
    descriptor = make_archive(directory / "candidate.tar")
    obj.descriptors["candidate"] = descriptor
    obj.cfg.update(scope="isolated-rehearsal", rehearsal_idempotent_load=True)
    obj.latest = {"phase": "before_candidate_load"}
    row = {
        "id": descriptor["oci_index"],
        "layers": descriptor["diff_ids"],
        "tags": ["synthetic:test"],
    }
    inventory = [row]
    if fault == "tag-conflict":
        inventory.append({"id": "sha256:" + "b" * 64, "layers": [], "tags": ["synthetic:test"]})
    obj.latest["installed_image_ids"] = [i["id"] for i in inventory]
    calls = []

    def get_inventory():
        rows = copy.deepcopy(inventory)
        if fault == "chain-drift" and any(c[1] == "load" for c in calls):
            rows[0]["layers"] = []
        return {"images": rows}

    def docker(*args, **kwargs):
        calls.append(args)
        if args[1] == "load":
            if fault == "load-failure":
                raise RuntimeError("uncertain load")
            return b"loaded"
        return json.dumps([actual_image(descriptor)]).encode()

    obj.inventory, obj.docker = get_inventory, docker
    if fault == "none":
        obj.load_and_verify("candidate", descriptor["oci_index"], owner)
        assert obj.loaded["candidate"] == "idempotently-loaded-and-read-back"
        assert sum(c[1] == "load" for c in calls) == 1
    else:
        with pytest.raises(RuntimeError):
            obj.load_and_verify("candidate", descriptor["oci_index"], owner)
        assert obj.loaded.get("candidate") != "idempotently-loaded-and-read-back"
        if fault == "tag-conflict":
            assert not any(c[1] == "load" for c in calls)
        if fault == "load-failure":
            marker = json.loads((directory / "load-uncertain.json").read_text())
            assert marker["automatic_retry_allowed"] is False
            assert marker["terminal_state_proven"] is False


def test_pipe_read_deadline_checked_before_os_read(monkeypatch):
    pipe = r.BoundedInputPipe(NOW, fd=1, clock=lambda: NOW)
    monkeypatch.setattr(r.os, "read", lambda *_: pytest.fail("read must not occur"))
    with pytest.raises(RuntimeError, match="deadline"):
        pipe.read(1)


def test_bound_document_rejects_arbitrary_hash(tmp_path):
    p = tmp_path / "source.json"
    p.write_text("{}")
    with pytest.raises(RuntimeError, match="changed"):
        r.bound_document({"path": str(p), "sha256": "f" * 64})


def test_configuration_derives_hash_from_runtime_and_actual_files(tmp_path):
    obj, owner = bare_io(tmp_path)
    p = tmp_path / "compose.json"
    p.write_text("{}")
    labels = {
        "com.docker.compose.project.working_dir": str(tmp_path),
        "com.docker.compose.project": "synthetic",
        "com.docker.compose.project.config_files": str(p),
    }
    d = {"Config": {"Labels": labels, "Env": []}, "HostConfig": {}}
    obj.cfg.update(
        managed_names=["api"],
        gateway_name="gateway",
        config_dependency_paths=[],
        config_dependency_sha256={},
    )
    obj.inspect = lambda _: d
    obj.run = lambda *_: b"{}"
    obj.config_binding = {
        "runtime_sha256": dict.fromkeys(
            ["api", "gateway"], r.fingerprint({"config": d["Config"], "host": {}})
        ),
        "file_sha256": {str(p): file_sha(p)},
        "compose_sha256": {"api": r.fingerprint({})},
    }
    assert obj.configuration()["file_sha256"][str(p)] == file_sha(p)
    p.write_text('{"changed":1}')
    with pytest.raises(RuntimeError, match="configuration drift"):
        obj.configuration()


def test_target_hash_is_recomputed_from_real_identity(tmp_path):
    obj, owner = bare_io(tmp_path)
    obj.cfg["managed_names"] = ["api"]
    row = {
        "name": "api",
        "container_id": "old",
        "image": "fixed",
        "state": "running",
        "mounts": [],
        "networks": {},
        "source_labels": {},
    }
    target = {
        "schema": "s",
        "ssh_alias": "test",
        "database": {"database": "db"},
        "containers": [row],
    }
    obj.target_binding = {"target": target, "target_sha256": r.canonical(target)}
    actual = {
        "Id": "old",
        "Image": "fixed",
        "State": {"Running": False},
        "Mounts": [],
        "NetworkSettings": {"Networks": {}},
        "Config": {},
    }
    obj.inspect = lambda _: actual
    assert obj.target({"database": "db"}, drained=True) == r.canonical(target)
    actual["Id"] = "other"
    with pytest.raises(RuntimeError, match="identity"):
        obj.target({"database": "db"}, drained=True)

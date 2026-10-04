"""Actual ZIP boundaries and production-sized synthetic data, without signing.

The 3106/421692477 case reproduces observed scale, not original artifact bytes.
"""

import hashlib
import io
import json
import random
import shutil
import ssl
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import cloud_fixed_signing_controller as controller
from scripts import cloud_fixed_signing_runtime as runtime


def fixture_root(root, payload):
    rows = []
    for name, data in payload.items():
        path = root / "costflow-prepared-signing/payload" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        rows.append({"path": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    return receipt_files(root, rows)


def receipt_files(root, rows):
    for name, relative in runtime.RESULT_RECEIPTS.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        value = {"schema": runtime.READBACK, "files": rows} if name == "readback.json" else {"name": name}
        path.write_bytes(runtime.fixed.encoded(value))
    return root


def actions_wrapper(path):
    # The upload action uses a level-0 ZIP wrapper around our compressed file.
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=0) as archive:
        with path.open("rb") as source, archive.open(runtime.RESULT_ARCHIVE, "w") as target:
            shutil.copyfileobj(source, target, length=1024 * 1024)
    return stream.getvalue()


@pytest.fixture
def small(tmp_path):
    cert = Path(runtime.ROOT / "scripts/public/costflow_ca.cer").read_bytes()
    return fixture_root(tmp_path / "runner", {
        "CostFlow.exe": b"MZ" + b"data" * 1000,
        "_internal/certifi/cacert.pem": ssl.DER_cert_to_PEM_cert(cert).encode(),
        "_internal/py.typed": b"",
    })


def test_archive_exact_payload_receipts_no_staging_copy(small, tmp_path):
    result = runtime.pack_result(small)
    path = small / runtime.RESULT_ARCHIVE
    assert result["bytes"] == path.stat().st_size < runtime.RESULT_ARCHIVE_CAP
    assert not (small / "costflow-fixed-result").exists()
    raw = actions_wrapper(path)
    assert len(raw) + runtime.DIAGNOSTIC_RESERVE <= runtime.UPLOAD_BYTES
    extracted = controller.checked_zip(raw, tmp_path / "accepted", result_archive=True)
    actual = {p.relative_to(extracted).as_posix() for p in extracted.rglob("*") if p.is_file()}
    assert actual == set(runtime.RESULT_RECEIPTS) | {
        "payload/CostFlow.exe", "payload/_internal/certifi/cacert.pem", "payload/_internal/py.typed"}
    for p in extracted.rglob("*"):
        if p.is_file():
            name = p.relative_to(extracted).as_posix()
            source = (small / "costflow-prepared-signing" / name) if name.startswith("payload/") else small / runtime.RESULT_RECEIPTS[name]
            assert p.read_bytes() == source.read_bytes()
    assert result["retention_days"] == 1 and result["promotion_allowed"] is False


def test_actual_compressed_boundary_and_one_byte_over_cleanup(small, monkeypatch):
    first = runtime.pack_result(small)
    output = small / runtime.RESULT_ARCHIVE
    output.unlink()
    monkeypatch.setattr(runtime, "RESULT_ARCHIVE_CAP", first["bytes"])
    assert runtime.pack_result(small)["bytes"] == first["bytes"]
    output.unlink()
    monkeypatch.setattr(runtime, "RESULT_ARCHIVE_CAP", first["bytes"] - 1)
    with pytest.raises(runtime.fixed.gate.PreparationError, match="FIXED_RESULT_UPLOAD_CAP"):
        runtime.pack_result(small)
    assert not output.exists()
    assert (small / "costflow-prepared-signing/payload/CostFlow.exe").is_file()


def test_incompressible_bytes_are_rejected_by_compressed_budget(tmp_path, monkeypatch):
    root = fixture_root(tmp_path / "runner", {"CostFlow.exe": random.Random(3).randbytes(128 * 1024)})
    monkeypatch.setattr(runtime, "RESULT_ARCHIVE_CAP", 32 * 1024)
    with pytest.raises(runtime.fixed.gate.PreparationError, match="FIXED_RESULT_UPLOAD_CAP"):
        runtime.pack_result(root)
    assert not (root / runtime.RESULT_ARCHIVE).exists()


def test_real_240_mib_budget_rejects_compressed_overflow_and_cleans(tmp_path):
    root = tmp_path / "runner"
    path = root / "costflow-prepared-signing/payload/CostFlow.exe"
    path.parent.mkdir(parents=True)
    chunk = random.Random(240).randbytes(1024 * 1024)
    size, digest = 0, hashlib.sha256()
    with path.open("xb") as stream:
        while size < runtime.RESULT_ARCHIVE_CAP:
            data = chunk[:min(len(chunk), runtime.RESULT_ARCHIVE_CAP - size)]
            stream.write(data)
            digest.update(data)
            size += len(data)
    receipt_files(root, [{"path": "CostFlow.exe", "bytes": size, "sha256": digest.hexdigest()}])
    # Incompressible deflate framing + receipts/ZIP directory exceed the actual
    # unchanged cap, even though the raw payload alone equals the archive cap.
    with pytest.raises(runtime.fixed.gate.PreparationError, match="FIXED_RESULT_UPLOAD_CAP"):
        runtime.pack_result(root)
    assert not (root / runtime.RESULT_ARCHIVE).exists()
    assert path.stat().st_size == size == 250478592


def test_existing_output_never_overwritten(small):
    output = small / runtime.RESULT_ARCHIVE
    output.write_bytes(b"owner evidence")
    with pytest.raises(runtime.fixed.gate.PreparationError, match="FIXED_RESULT_EXISTS"):
        runtime.pack_result(small)
    assert output.read_bytes() == b"owner evidence"


def test_compression_failure_removes_only_new_archive(small, monkeypatch):
    unrelated = small / "keep.txt"
    unrelated.write_bytes(b"keep")
    original = runtime.BoundedArchiveWriter.write
    writes = 0

    def failed(writer, data):
        nonlocal writes
        writes += 1
        if writes == 4:
            raise OSError("synthetic disk failure")
        return original(writer, data)

    monkeypatch.setattr(runtime.BoundedArchiveWriter, "write", failed)
    with pytest.raises(OSError):
        runtime.pack_result(small)
    assert not (small / runtime.RESULT_ARCHIVE).exists()
    assert unrelated.read_bytes() == b"keep"
    assert (small / "costflow-prepared-signing/payload/CostFlow.exe").exists()


@pytest.mark.parametrize("which", ["pack", "extract"])
def test_disk_headroom_is_separate_from_upload_budget(small, tmp_path, monkeypatch, which):
    if which == "extract":
        runtime.pack_result(small)
        raw = actions_wrapper(small / runtime.RESULT_ARCHIVE)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    if which == "pack":
        with pytest.raises(runtime.fixed.gate.PreparationError, match="FIXED_RESULT_DISK_CAP"):
            runtime.pack_result(small)
        assert not (small / runtime.RESULT_ARCHIVE).exists()
    else:
        with pytest.raises(controller.ControllerError, match="CONTROLLER_ZIP_DISK_CAP"):
            controller.checked_zip(raw, tmp_path / "accepted", result_archive=True)
        assert not (tmp_path / "accepted").exists()


def test_raw_limit_remains_independent_and_rejects_before_archive(small, monkeypatch):
    monkeypatch.setitem(runtime.fixed.LIMITS, "unpacked_bytes", 1)
    with pytest.raises(runtime.fixed.gate.PreparationError, match="FIXED_RESULT_UNPACKED_CAP"):
        runtime.pack_result(small)
    assert not (small / runtime.RESULT_ARCHIVE).exists()


def test_payload_changed_while_packing_cleans_partial_archive(small, monkeypatch):
    original = runtime.BoundedArchiveWriter.write
    changed = False

    def changing(writer, data):
        nonlocal changed
        if not changed:
            changed = True
            path = small / "costflow-prepared-signing/payload/CostFlow.exe"
            path.write_bytes(b"X" * path.stat().st_size)
        return original(writer, data)

    monkeypatch.setattr(runtime.BoundedArchiveWriter, "write", changing)
    with pytest.raises(runtime.fixed.gate.PreparationError, match="FIXED_RESULT_SOURCE_CHANGED"):
        runtime.pack_result(small)
    assert not (small / runtime.RESULT_ARCHIVE).exists()


def test_crc_failure_removes_extracted_owned_entries(tmp_path):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("payload/first", b"first")
        archive.writestr("payload/second", b"UNIQUE-corrupt-marker")
    raw = data.getvalue().replace(b"UNIQUE-corrupt-marker", b"UNIQUE-corrupt-markeX", 1)
    keep = tmp_path / "keep"
    keep.write_bytes(b"keep")
    with pytest.raises(zipfile.BadZipFile):
        controller.checked_zip(raw, tmp_path / "accepted")
    assert not (tmp_path / "accepted").exists()
    assert keep.read_bytes() == b"keep"


def test_actual_upload_metadata_budget_counts_all_artifacts_and_duplicate():
    value = controller.Controller(None)
    cap = runtime.UPLOAD_BYTES

    def artifact(size, run_id):
        return {"size_in_bytes": size, "expired": False, "workflow_run": {"id": run_id}}

    value.record_upload_budget([artifact(cap - 1, 300)], 300)
    value.record_upload_budget([artifact(1, 301)], 301)
    assert value.uploaded == cap
    with pytest.raises(controller.ControllerError, match="CONTROLLER_UPLOAD_CAP"):
        value.record_upload_budget([artifact(1, 302)], 302)
    failure = controller.Controller(None)
    with pytest.raises(controller.ControllerError, match="CONTROLLER_UPLOAD_CAP"):
        failure.record_upload_budget([artifact(cap, 300), artifact(1, 300)], 300)


def test_raw_file_directory_collision_stops_before_extraction(tmp_path):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("payload/name", b"file")
        archive.writestr("payload/Name/child", b"child")
    with pytest.raises(controller.ControllerError, match="CONTROLLER_ZIP_PATH"):
        controller.checked_zip(stream.getvalue(), tmp_path / "accepted")
    assert not (tmp_path / "accepted").exists()


def test_streamed_extraction_failure_removes_only_new_entries(small, tmp_path, monkeypatch):
    runtime.pack_result(small)
    raw = actions_wrapper(small / runtime.RESULT_ARCHIVE)
    original = Path.open
    writes = 0

    def failed(path, mode="r", *args, **kwargs):
        nonlocal writes
        if mode == "xb" and path.is_relative_to(tmp_path / "accepted"):
            writes += 1
            if writes == 3:
                raise OSError("synthetic extraction failure")
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", failed)
    with pytest.raises(OSError):
        controller.checked_zip(raw, tmp_path / "accepted", result_archive=True)
    assert not (tmp_path / "accepted").exists()
    assert (small / runtime.RESULT_ARCHIVE).exists()


def test_observed_3106_file_421692477_byte_scale_passes_actual_compressed_budget(tmp_path):
    """Full scale, actual deflate/readback/extraction; explicitly synthetic bytes."""
    root = tmp_path / "runner"
    payload = root / "costflow-prepared-signing/payload"
    payload.mkdir(parents=True)
    count, total = 3106, 421692477
    unit, remainder = divmod(total, count)
    random_half = random.Random(20261004).randbytes(64 * 1024)
    rows = []
    for index in range(count):
        name = "CostFlow.exe" if index == 0 else f"_internal/resources/{index:04d}.bin"
        path = payload / name
        path.parent.mkdir(parents=True, exist_ok=True)
        size = unit + (index < remainder)
        data = random_half + bytes(size - len(random_half))
        path.write_bytes(data)
        rows.append({"path": name, "bytes": size, "sha256": hashlib.sha256(data).hexdigest()})
    receipt_files(root, rows)
    result = runtime.pack_result(root)
    assert sum(row["bytes"] for row in rows) == total > runtime.UPLOAD_BYTES
    raw = actions_wrapper(root / runtime.RESULT_ARCHIVE)
    assert len(raw) + runtime.DIAGNOSTIC_RESERVE <= runtime.UPLOAD_BYTES
    extracted = controller.checked_zip(raw, tmp_path / "accepted", result_archive=True)
    actual = list((extracted / "payload").rglob("*.bin")) + [extracted / "payload/CostFlow.exe"]
    assert len(actual) == count and sum(path.stat().st_size for path in actual) == total
    for row in rows:
        with (extracted / "payload" / row["path"]).open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == row["sha256"]
    print(json.dumps({"synthetic_scale_only": True, "payload_files": count, "payload_bytes": total,
                      "compressed_archive_bytes": result["bytes"], "actual_wrapper_bytes": len(raw),
                      "aggregate_with_diagnostic_reserve": len(raw) + runtime.DIAGNOSTIC_RESERVE}))

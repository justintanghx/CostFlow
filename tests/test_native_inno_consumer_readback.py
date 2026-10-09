"""Offline doubles for the prepared native phase; no Windows/tool qualification."""
import importlib.util
import json
import shutil
import struct
import zipfile
from pathlib import Path

import pytest

from scripts import read_inno_payload as inno
from scripts import release_signing_preflight as signing
from tests import test_cloud_full_setup as full_tests
from tests import test_read_inno_payload as reader_tests

assembled = full_tests.assembled
prepared = full_tests.prepared
extracted = reader_tests.extracted
descriptor = reader_tests.descriptor
ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "native_inno_consumer_readback", ROOT / ".github/diagnostics/native-inno-consumer-readback.py")
phase = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(phase)


def windows_fixture(value, monkeypatch):
    tool, lock, installer, manifest, output, calls = value
    lock.update(platform="windows-x86_64", ready=True, windows_qualified=True)
    (inno.ROOT / "scripts/cloud_inno_extract_windows_lock.json").write_text(json.dumps(lock))
    monkeypatch.setattr(inno, "sys", type("Platform", (), {"platform": "win32"}))
    expected = inno.known_inventory(manifest["files"])
    return tool, lock, installer, expected, output, calls


def invoke(value, run, *, label="probe-readback", inner_package=None):
    return phase.readback(*value[:5], run=run, label=label, inner_package=inner_package)


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_phase_calls_actual_integrated_reader_with_windows_separators(extracted, monkeypatch, ending):
    value = windows_fixture(extracted, monkeypatch)
    real_reader, tool_run, actual_calls, roles = inno.extract_known, inno.run_read, [], []

    def actual_reader(*args, **kwargs):
        actual_calls.append(True)
        return real_reader(*args, **kwargs)

    def run(label, arguments):
        roles.append(label)
        if "--list" in arguments:
            return "3 tmp\\CostFlow-Setup.exe" + ending
        return tool_run(Path(arguments[0]), arguments[1:])

    monkeypatch.setattr(inno, "extract_known", actual_reader)
    proof = invoke(value, run)
    assert actual_calls == [True]
    assert proof["actual_reader_calls"] == 1 and proof["windows_backslash_listing_observed"]
    assert proof["extraction"]["passed"] and proof["extraction"]["file_count"] == 1
    assert roles == ["probe-readback-version", "probe-readback-listing", "probe-readback-crc"]
    args = value[5][-1]
    assert args[args.index("--timestamps") + 1] == "utc"
    assert (value[4] / "tmp/CostFlow-Setup.exe").read_bytes() == b"MZ!"
    assert not proof["native_consumer_qualified"] and not proof["signature_verified"]
    assert not proof["cleanup_verified_by_this_phase"]


@pytest.mark.parametrize("change", ["bytes", "separator", "output_cap", "source"])
def test_phase_refuses_incomplete_or_wrong_scenario(extracted, monkeypatch, tmp_path, change):
    value = windows_fixture(extracted, monkeypatch)
    tool_run = inno.run_read
    if change == "source":
        alternate = tmp_path / "different-reader.py"
        alternate.write_bytes(b"not the integrated source")
        monkeypatch.setattr(inno, "__file__", str(alternate))

    def run(_label, arguments):
        if "--list" in arguments and change == "separator":
            return "3 tmp/CostFlow-Setup.exe\n"
        if "--list" in arguments and change == "output_cap":
            return "x" * (inno.MAX_LOG + 1)
        text = tool_run(Path(arguments[0]), arguments[1:])
        if "--extract" in arguments and change == "bytes":
            (value[4] / "tmp/CostFlow-Setup.exe").write_bytes(b"MZ?")
        return text

    with pytest.raises(inno.ExtractionError):
        invoke(value, run)
    if change != "bytes":
        assert not value[4].exists()


def test_committed_disabled_lock_still_refuses_before_any_command(extracted, monkeypatch):
    value = list(windows_fixture(extracted, monkeypatch))
    monkeypatch.setattr(inno, "ROOT", ROOT)
    value[1] = json.loads((ROOT / "scripts/cloud_inno_extract_windows_lock.json").read_text())
    calls = []
    with pytest.raises(inno.ExtractionError, match="INNO_PLATFORM_REJECTED"):
        invoke(value, lambda *args: calls.append(args))
    assert not calls and not value[4].exists()


def test_no_runner_or_unapproved_phase_cannot_create_output(extracted, monkeypatch):
    value = windows_fixture(extracted, monkeypatch)
    for run, label in ((None, "probe-readback"), (lambda *_: "", "other")):
        with pytest.raises(inno.ExtractionError):
            invoke(value, run, label=label)
    assert not value[4].exists() and not value[5]


def test_reader_source_is_rechecked_after_commands(extracted, monkeypatch, tmp_path):
    value = windows_fixture(extracted, monkeypatch)
    selected = tmp_path / "pinned-reader.py"
    shutil.copyfile(inno.__file__, selected)
    monkeypatch.setattr(inno, "__file__", str(selected))
    tool_run = inno.run_read

    def run(_label, arguments):
        text = tool_run(Path(arguments[0]), arguments[1:])
        if "--extract" in arguments:
            selected.write_bytes(b"changed after tool command")
        return text

    with pytest.raises(inno.ExtractionError, match="NATIVE_INNO_CONSUMER_SOURCE_BYTES"):
        invoke(value, run)


@pytest.fixture
def outer_content(extracted, monkeypatch, tmp_path):
    value = list(windows_fixture(extracted, monkeypatch))
    package = tmp_path / "fixture-full.nupkg"
    with zipfile.ZipFile(package, "x") as archive:
        archive.writestr("lib/app/fixture.txt", b"public inert nested payload")
    bundle = b"MZ" + b"\x00" * 14 + struct.pack("<qq", 64, package.stat().st_size)
    bundle += signing.VELOPACK_BUNDLE_MARKER + package.read_bytes()
    payloads = {"tmp/CostFlow-Setup.exe": bundle,
                "tmp/costflow_ca.cer": b"inert public CA placeholder; not authenticated",
                "tmp/InstallCert.ps1": b"# inert public fixture, never executed"}
    sources = tmp_path / "public-inputs"
    sources.mkdir()
    value[3] = {}
    for name, raw in payloads.items():
        path = sources / Path(name).name
        path.write_bytes(raw)
        value[3][name] = descriptor(path)
    calls = []

    def run(label, arguments):
        calls.append(label)
        if "--data-version" in arguments:
            return "6.4.0.1 (unicode)\n"
        if "--list" in arguments:
            return "".join(f"{len(raw)} {name.replace('/', chr(92))}\r\n"
                           for name, raw in payloads.items())
        destination = Path(arguments[arguments.index("--output-dir") + 1])
        (destination / "tmp").mkdir()
        for name, raw in payloads.items():
            (destination / name).write_bytes(raw)
        return ""

    return value, package, run, payloads, calls


def test_unsigned_outer_and_actual_inner_content_need_no_signer_override(outer_content):
    value, package, run, payloads, calls = outer_content
    root_pin = signing.SIGNER["root_sha256"]
    proof = invoke(value, run, label="outer-readback", inner_package=package)
    assert signing.SIGNER["root_sha256"] == root_pin
    assert proof["extraction"]["file_count"] == 3
    assert proof["nested_content"]["embedded_package_matches"] is True
    assert proof["nested_content"]["signature_verified"] is False
    assert proof["nested_content"]["installer_executed"] is False
    assert all((value[4] / name).read_bytes() == raw for name, raw in payloads.items())
    assert len(calls) == 3 and proof["full_setup_qualified"] is False
    with pytest.raises(signing.PreparationError, match="Bundled public root differs"):
        signing.verify_inno_payload_bound(value[4], value[4] / "tmp/CostFlow-Setup.exe",
            value[4] / "tmp/costflow_ca.cer", value[4] / "tmp/InstallCert.ps1", package)


def test_outer_final_inventory_is_checked_after_inner_proof(outer_content, monkeypatch):
    value, package, run, _, _ = outer_content
    actual_inner = signing.verify_velopack_setup_bound

    def mutate_after_inner(*args):
        proof = actual_inner(*args)
        (value[4] / "tmp/InstallCert.ps1").write_bytes(b"changed after nested proof")
        return proof

    monkeypatch.setattr(signing, "verify_velopack_setup_bound", mutate_after_inner)
    with pytest.raises(inno.ExtractionError, match="INNO_FINAL_OUTPUT_CHANGED"):
        invoke(value, run, label="outer-readback", inner_package=package)


def test_existing_full_setup_fixture_calls_real_reader_and_cleanup_with_explicit_doubles(assembled, monkeypatch):
    original, calls = inno.extract_known, []

    def spy(*args, **kwargs):
        calls.append(args[4].name)
        return original(*args, **kwargs)

    monkeypatch.setattr(inno, "extract_known", spy)
    proof = full_tests.run(assembled)
    assert calls == ["unsigned-readback", "signed-readback", "final-readback"]
    assert proof["temporary_cleanup_complete"] is True
    assert not any(assembled["output"].glob("inno-owned-*"))
    assert proof["readback"]["nested"]["inno_payload"]["embedded_files_match"] is True
    assert all(proof[key] is False for key in full_tests.full.FLAGS)
    # Existing fixture uses native signature doubles; this field is no native evidence.
    assert proof["full_setup_signature_import_verified"] is True
    assert [c for c in assembled["calls"] if c[0] == "native"] == [
        ("native", "setup"), ("native", "full_setup"), ("native", "full_setup")]

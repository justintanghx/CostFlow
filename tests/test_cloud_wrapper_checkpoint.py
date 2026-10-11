"""Offline synthetic PE/ZIP contracts; no native tool, key or executable runs."""

import copy
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from scripts import cloud_velopack_fixture as packer
from scripts import cloud_wrapper_checkpoint as wrapper
from scripts import release_signing_preflight as gate
from tests.test_cloud_velopack_fixture import CONTENT_TYPES, RELATIONSHIPS

VERSION = "0.0.2"
SOURCE = {"commit": "1" * 40, "tree": "2" * 40, "release_version": VERSION}
NATIVE_VERIFIER = wrapper.verify_signature


def put(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return {"path": str(path.absolute()), **wrapper.identity(path)}


def document(path, value):
    return put(path, json.dumps(value, sort_keys=True).encode())


def pe(body=b"synthetic inert PE", full=None):
    raw = bytearray(512)
    raw[:2] = b"MZ"
    struct.pack_into("<I", raw, 60, 128)
    raw[128:132] = b"PE\0\0"
    struct.pack_into("<H", raw, 134, 1)
    struct.pack_into("<H", raw, 148, 240)
    struct.pack_into("<H", raw, 152, 0x20B)
    struct.pack_into("<I", raw, 260, 16)
    if full is not None:
        struct.pack_into("<qq", raw, 64, 512, len(full))
        raw[80:112] = gate.VELOPACK_BUNDLE_MARKER
        return bytes(raw) + full
    return bytes(raw) + body


def synthetic_signature(raw):
    # Not a usable signature, certificate or executable. The native verifier is
    # replaced explicitly by a test double only in this offline fixture.
    value = bytearray(raw)
    offset = (len(value) + 7) & ~7
    value.extend(b"\0" * (offset - len(value)))
    certificate = struct.pack("<IHH", 16, 0x200, 2) + b"FAKECMS!"
    struct.pack_into("<II", value, 296, offset, len(certificate))
    struct.pack_into("<I", value, 216, 12345)
    return bytes(value) + certificate


def archive(path, files):
    with zipfile.ZipFile(path, "w") as stream:
        for name, raw in files.items():
            entry = zipfile.ZipInfo(name, date_time=(2000, 1, 1, 0, 0, 0))
            stream.writestr(entry, raw)
    return path


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    payload = tmp_path / "payload"
    put(payload / "CostFlow.exe", synthetic_signature(pe(b"synthetic first-stage app")))
    put(payload / "_internal/_baked_version.txt", VERSION.encode())
    put(payload / "_internal/data.bin", b"synthetic resource")
    inventory = gate.inventory_rows(payload)
    parent = put(
        tmp_path / "parent.json", b"synthetic original app handoff; not an authentic receipt"
    )
    monkeypatch.setattr(
        gate,
        "verify_prepared_handoff",
        lambda *_: ({}, {"policy": {"source": SOURCE}, "readback": {"files": inventory}}),
    )
    control = tmp_path / "control"
    updater = b"synthetic locked updater"
    document(
        control / packer.LOCK_NAME,
        {
            "members": {
                "vendor/update.exe": {
                    "bytes": len(updater),
                    "sha256": hashlib.sha256(updater).hexdigest(),
                }
            }
        },
    )
    monkeypatch.setattr(packer, "ROOT", control)
    monkeypatch.setattr(packer, "LOCK_NAME", str(control / packer.LOCK_NAME))
    monkeypatch.setattr(packer, "validate_lock", lambda _: None)
    nuspec = (
        f"<package><metadata><id>CostFlow</id><version>{VERSION}</version><os>win</os>"
        "<rid>win-x64</rid><machineArchitecture>x64</machineArchitecture><mainExe>CostFlow.exe</mainExe>"
        "</metadata></package>"
    ).encode()
    stub_raw = pe(b"synthetic generated stub")
    stub_signed = synthetic_signature(stub_raw)
    files = {"lib/app/" + row["path"]: (payload / row["path"]).read_bytes() for row in inventory}
    files.update(
        {
            "lib/app/" + wrapper.STUB: stub_signed,
            "lib/app/Squirrel.exe": updater,
            "lib/app/sq.version": nuspec,
            "CostFlow.nuspec": nuspec,
            "[Content_Types].xml": CONTENT_TYPES,
            "_rels/.rels": RELATIONSHIPS.replace(
                b"CostFlowPackagingFixture.nuspec", b"CostFlow.nuspec"
            ),
        }
    )
    expected_full = archive(tmp_path / "expected-full.nupkg", files)
    setup_raw = pe(full=expected_full.read_bytes())
    stages = {}
    for role, raw in (("stub", stub_raw), ("setup", setup_raw)):
        unsigned = {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        signed = put(tmp_path / "signed" / (role + ".exe"), synthetic_signature(raw))
        dependency = (
            wrapper.identity(Path(parent["path"]))
            if role == "stub"
            else wrapper.identity(expected_full)
        )
        value = {
            "schema": "costflow.wrapper_signed_result.v1",
            "source": SOURCE,
            "role": role,
            "unsigned": unsigned,
            "signed": {key: signed[key] for key in ("bytes", "sha256")},
            "dependency": dependency,
            "cleanup": wrapper.CLEANUP,
            "native_codes": wrapper.NATIVE_CODES,
            "succeeded": True,
            "release_qualified": False,
            "promotion_allowed": False,
        }
        result = document(tmp_path / "results" / (role + ".json"), value)
        stages[role] = {
            "unsigned": unsigned,
            "signed": signed,
            "result": result,
            "dependency": dependency,
        }
    plan = {
        "schema": wrapper.SCHEMA,
        "enabled": True,
        "import_approved": True,
        "signing_allowed": False,
        "promotion_allowed": False,
        "source": SOURCE,
        "version": VERSION,
        "parent_handoff": parent,
        "code": {
            name: gate._sha256(wrapper.ROOT / name) for name in (wrapper.MODULE, wrapper.VERIFIER)
        },
        "verification_tools": {
            name: put(tmp_path / (name + ".exe"), b"synthetic tool; never executed")
            for name in ("pwsh", "signtool")
        },
        "stages": stages,
    }
    plan_descriptor = document(tmp_path / "plan.json", plan)
    output = tmp_path / "pack"
    context = wrapper.prepare(
        plan_descriptor["path"], plan_descriptor["sha256"], payload, VERSION, inventory, output
    )
    output.mkdir()
    args, environment = wrapper.attach(context)
    temporary = output / "vpk-temp/temp.1"
    preprocess = temporary / "PreprocessPackDirWin"
    shutil.copytree(payload, preprocess)
    put(preprocess / wrapper.STUB, stub_raw)
    put(preprocess / "Squirrel.exe", updater)
    put(preprocess / "sq.version", nuspec)
    calls = []

    def native(path, role, _plan, *, deadline):
        wrapper.budget(deadline)
        calls.append((role, wrapper.identity(path)))
        return {"verified": True, "role": role, **wrapper.identity(path)}

    monkeypatch.setattr(wrapper, "verify_signature", native)
    return {
        "context": context,
        "payload": payload,
        "plan": plan,
        "plan_path": Path(plan_descriptor["path"]),
        "stub": preprocess / wrapper.STUB,
        "temporary": temporary,
        "setup_raw": setup_raw,
        "files": files,
        "full": expected_full,
        "calls": calls,
        "args": args,
        "env": environment,
    }


def start_stub(prepared):
    return wrapper.callback(prepared["context"], prepared["stub"])


def start_setup(prepared):
    full = prepared["temporary"] / f"CostFlow-{VERSION}-full.nupkg"
    shutil.copyfile(prepared["full"], full)
    setup = prepared["temporary"] / wrapper.SETUP
    put(setup, prepared["setup_raw"])
    return wrapper.callback(prepared["context"], setup)


def finish_pack(prepared):
    packages = Path(prepared["context"]["output"]) / "packages"
    packages.mkdir(exist_ok=True)
    for name in (f"CostFlow-{VERSION}-full.nupkg", wrapper.SETUP):
        shutil.copyfile(prepared["temporary"] / name, packages / name)
    files = {
        "current/" + row["path"]: (prepared["payload"] / row["path"]).read_bytes()
        for row in prepared["context"]["inventory"]
    }
    files.update(
        {
            ".portable": b"",
            "CostFlow.exe": prepared["stub"].read_bytes(),
            "Update.exe": prepared["files"]["lib/app/Squirrel.exe"],
            "current/sq.version": prepared["files"]["lib/app/sq.version"],
        }
    )
    archive(packages / "CostFlow-win-Portable.zip", files)
    full = packages / f"CostFlow-{VERSION}-full.nupkg"
    row = {key: value for key, value in packer.feed._local_identity(full).items() if key != "path"}
    row.update(PackageId="CostFlow", Version=VERSION, Type="Full", FileName=full.name)
    document(packages / "releases.win.json", {"Assets": [row]})
    # Synthetic lifecycle stands in for the owned command's exit/cleanup only;
    # the real subprocess tests below exercise its protected completion path.
    prepared["context"]["_invocation"].completed = True
    return packages, wrapper.finish(prepared["context"], packages)


def test_official_callback_is_single_file_and_excludes_original_app_and_updater(prepared):
    args = prepared["args"]
    assert args[-2:] == ["--signParallel", "1"]
    assert "{{file}}" in args[1] and "{{file...}}" not in args[1]
    expression = __import__("re").compile(wrapper.SIGN_EXCLUDE)
    assert not expression.search(r"C:\scratch\PreprocessPackDirWin\CostFlow_ExecutionStub.exe")
    assert all(
        expression.search("C:/scratch/" + name)
        for name in ("CostFlow.exe", "Squirrel.exe", "extra.dll")
    )
    assert set(prepared["env"]) == {"VELOPACK_TEMP"}


def test_signed_stub_and_setup_are_bound_without_claiming_signing_or_release(prepared):
    unsigned = wrapper.identity(prepared["stub"])
    start_stub(prepared)
    assert wrapper.identity(prepared["stub"]) != unsigned
    start_setup(prepared)
    packages, reply = finish_pack(prepared)
    assert reply["signature_import_verified"] is True
    assert (
        reply["signing_performed"]
        is reply["release_qualified"]
        is reply["promotion_allowed"]
        is False
    )
    assert [row[0] for row in prepared["calls"]] == ["stub", "stub", "setup", "setup"]
    result = packer.validate_fixture_assets(
        prepared["payload"],
        packages / f"CostFlow-{VERSION}-full.nupkg",
        packages / "CostFlow-win-Portable.zip",
        packages / wrapper.SETUP,
        VERSION,
        hashlib.sha256(prepared["files"]["lib/app/Squirrel.exe"]).hexdigest(),
        package_id="CostFlow",
        main_exe="CostFlow.exe",
    )
    assert result["generated_stub_sha256"] == wrapper.identity(prepared["stub"])["sha256"]


@pytest.mark.parametrize(
    "change",
    ["disabled", "integer_enabled", "import_disabled", "signing", "code", "source", "extra_target"],
)
def test_default_disabled_and_contract_drift_reject_before_import(prepared, change):
    plan = copy.deepcopy(prepared["plan"])
    if change == "disabled":
        plan["enabled"] = False
    elif change == "integer_enabled":
        plan["enabled"] = 1
    elif change == "import_disabled":
        plan["import_approved"] = False
    elif change == "signing":
        plan["signing_allowed"] = True
    elif change == "code":
        plan["code"][wrapper.MODULE] = "0" * 64
    elif change == "source":
        plan["source"]["commit"] = "9" * 40
    else:
        plan["stages"]["arbitrary"] = plan["stages"]["stub"]
    descriptor = document(prepared["plan_path"], plan)
    with pytest.raises(gate.PreparationError):
        wrapper.load_plan(
            descriptor["path"],
            descriptor["sha256"],
            prepared["payload"],
            VERSION,
            prepared["context"]["inventory"],
        )
    assert not prepared["calls"]


@pytest.mark.parametrize("name", ["CostFlow.exe", "Squirrel.exe", "Setup.exe", "extra.dll"])
def test_arbitrary_targets_cannot_enter_the_official_callback(prepared, name):
    target = prepared["temporary"] / "PreprocessPackDirWin" / name
    if not target.exists():
        put(target, pe())
    with pytest.raises(gate.PreparationError, match="TARGET_SCOPE"):
        wrapper.callback(prepared["context"], target)


@pytest.mark.parametrize(
    "change", ["hash", "native_false", "cleanup", "native_codes", "receipt", "pe_content"]
)
def test_only_bound_native_verified_results_can_release_stub_checkpoint(
    prepared, monkeypatch, change
):
    stage = prepared["context"]["plan_value"]["stages"]["stub"]
    if change == "hash":
        prepared["stub"].write_bytes(pe(b"changed generated stub"))
    elif change == "native_false":
        monkeypatch.setattr(wrapper, "verify_signature", lambda *_, **__: {"verified": False})
    elif change in {"cleanup", "native_codes", "receipt"}:
        result = json.loads(Path(stage["result"]["path"]).read_text())
        if change == "cleanup":
            result["cleanup"]["key_container_absent"] = False
        elif change == "native_codes":
            result["native_codes"]["ProviderFree"] = "0x00000001"
        else:
            result["unsigned"]["sha256"] = "0" * 64
        stage["result"] = document(Path(stage["result"]["path"]), result)
    else:
        path = Path(stage["signed"]["path"])
        value = bytearray(path.read_bytes())
        value[513] ^= 1
        stage["signed"] = put(path, value)
        result = json.loads(Path(stage["result"]["path"]).read_text())
        result["signed"] = {key: stage["signed"][key] for key in ("bytes", "sha256")}
        stage["result"] = document(Path(stage["result"]["path"]), result)
    with pytest.raises(gate.PreparationError):
        start_stub(prepared)
    assert not (Path(prepared["context"]["output"]) / "wrapper-events/stub.json").exists()


def test_replay_and_setup_before_stub_reject(prepared):
    with pytest.raises(gate.PreparationError, match="PHASE_ORDER"):
        start_setup(prepared)
    start_stub(prepared)
    with pytest.raises(gate.PreparationError, match="REPLAY"):
        start_stub(prepared)


def test_old_unsigned_package_rejected_even_if_dependency_hash_is_rebound(prepared):
    start_stub(prepared)
    old_files = dict(prepared["files"])
    old_files["lib/app/" + wrapper.STUB] = pe(b"synthetic generated stub")
    full = archive(prepared["temporary"] / f"CostFlow-{VERSION}-full.nupkg", old_files)
    stage = prepared["context"]["plan_value"]["stages"]["setup"]
    stage["dependency"] = wrapper.identity(full)
    target = prepared["temporary"] / wrapper.SETUP
    stage["unsigned"] = {
        key: value
        for key, value in put(target, pe(full=full.read_bytes())).items()
        if key != "path"
    }
    with pytest.raises(gate.PreparationError, match="Packaged member (bytes|length)"):
        wrapper.callback(prepared["context"], target)


@pytest.mark.parametrize("change", ["full", "portable", "feed", "setup", "event"])
def test_signed_stub_invalidates_old_package_feed_and_receipt_bindings(prepared, change):
    start_stub(prepared)
    start_setup(prepared)
    packages, _ = finish_pack(prepared)
    if change == "event":
        path = Path(prepared["context"]["output"]) / "wrapper-events/stub.json"
        value = json.loads(path.read_text())
        value["signed"]["sha256"] = "0" * 64
        document(path, value)
    elif change == "feed":
        path = packages / "releases.win.json"
        value = json.loads(path.read_text())
        value["Assets"][0]["SHA256"] = "0" * 64
        document(path, value)
    elif change == "setup":
        put(packages / wrapper.SETUP, prepared["setup_raw"])
    else:
        path = packages / (
            f"CostFlow-{VERSION}-full.nupkg" if change == "full" else "CostFlow-win-Portable.zip"
        )
        with zipfile.ZipFile(path) as stream:
            files = {name: stream.read(name) for name in stream.namelist()}
        files["lib/app/" + wrapper.STUB if change == "full" else "CostFlow.exe"] = pe(
            b"synthetic generated stub"
        )
        archive(path, files)
    with pytest.raises((gate.PreparationError, ValueError)):
        wrapper.finish(prepared["context"], packages)


def test_tool_skipping_callback_cannot_be_inferred_as_signed(prepared):
    with pytest.raises(gate.PreparationError, match="PHASE_ORDER"):
        wrapper.finish(prepared["context"], Path(prepared["context"]["output"]) / "packages")


def test_full_setup_requires_finalized_signed_setup_and_fresh_pack_receipt(
    prepared, tmp_path, monkeypatch
):
    context = prepared["context"]
    with pytest.raises(gate.PreparationError, match="OUTPUT_BINDING"):
        wrapper.full_setup_inputs(context, tmp_path, {}, tmp_path, tmp_path, tmp_path)
    start_stub(prepared)
    start_setup(prepared)
    packages, sealed = finish_pack(prepared)
    ca = tmp_path / "public-ca.cer"
    ca.write_bytes(b"synthetic public CA; never imported")
    helper = tmp_path / "InstallCert.ps1"
    helper.write_bytes(b"synthetic public helper; never executed")
    monkeypatch.setattr(gate, "SIGNER", {**gate.SIGNER, "root_sha256": gate._sha256(ca)})
    extracted = tmp_path / "extracted"
    for name, path in (
        ("CostFlow-Setup.exe", packages / wrapper.SETUP),
        ("costflow_ca.cer", ca),
        ("InstallCert.ps1", helper),
    ):
        put(extracted / "tmp" / name, path.read_bytes())
    reply = wrapper.full_setup_inputs(context, packages, sealed, extracted, ca, helper)
    assert reply["inno_payload"]["embedded_files_match"] is True
    assert reply["full_setup_signature_verified"] is False
    stale = {**sealed, "stub_event_sha256": "0" * 64}
    with pytest.raises(gate.PreparationError, match="STALE_PACK_RECEIPT"):
        wrapper.full_setup_inputs(context, packages, stale, extracted, ca, helper)
    put(extracted / "tmp/CostFlow-Setup.exe", prepared["setup_raw"])
    with pytest.raises(gate.PreparationError, match="embedded payload"):
        wrapper.full_setup_inputs(context, packages, sealed, extracted, ca, helper)


@pytest.mark.parametrize("path", ["C:/unsafe/%PATH%/x", "C:/a&b/x", "C:/a!b/x", "C:/a^b/x"])
def test_cmd_expansion_cannot_be_introduced_into_template(path):
    with pytest.raises(gate.PreparationError, match="COMMAND_PATH"):
        wrapper.safe_command_path(path)


def test_complete_json_claims_do_not_replace_actual_native_verification(prepared, monkeypatch):
    monkeypatch.setattr(wrapper, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(wrapper, "verify_signature", NATIVE_VERIFIER)
    with pytest.raises(gate.PreparationError, match="NATIVE_WINDOWS_REQUIRED"):
        start_stub(prepared)
    assert not (Path(prepared["context"]["output"]) / "wrapper-events/stub.json").exists()


def test_committed_disabled_plan_blocks_pack_before_download_or_output_creation(
    prepared, monkeypatch, tmp_path
):
    output = tmp_path / "disabled-pack"
    monkeypatch.setattr(packer, "sys", SimpleNamespace(platform="win32"))
    for key, value in {
        "GITHUB_ACTIONS": "true",
        "RUNNER_OS": "Windows",
        "RUNNER_ENVIRONMENT": "github-hosted",
        "GITHUB_RUN_ATTEMPT": "1",
        "RUNNER_TEMP": str(tmp_path),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        packer.shutil, "which", lambda _: pytest.fail("disabled plan reached tool discovery")
    )
    plan = (
        wrapper.ROOT
        / "docs/signing-owner-approval/wrapper-checkpoint-20261009/checkpoint.disabled.json"
    )
    value = json.loads(plan.read_text())
    assert all(
        value[key] is False
        for key in ("enabled", "import_approved", "signing_allowed", "promotion_allowed")
    )
    with pytest.raises(gate.PreparationError, match="DISABLED"):
        packer.pack_verified_payload(
            prepared["payload"],
            VERSION,
            output,
            prepared["context"]["inventory"],
            wrapper_checkpoint=plan,
            wrapper_checkpoint_sha256=gate._sha256(plan),
        )
    assert not output.exists() and not prepared["calls"]


def test_existing_pack_entry_uses_one_official_pack_and_returns_bound_wrapper_readback(
    prepared, monkeypatch, tmp_path
):
    output = tmp_path / "entry-pack"
    monkeypatch.setattr(packer, "sys", SimpleNamespace(platform="win32"))
    for key, value in {
        "GITHUB_ACTIONS": "true",
        "RUNNER_OS": "Windows",
        "RUNNER_ENVIRONMENT": "github-hosted",
        "GITHUB_RUN_ATTEMPT": "1",
        "RUNNER_TEMP": str(tmp_path),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(packer.shutil, "which", lambda _: "synthetic-dotnet")
    raw_tool = b"synthetic public tool; never executed"
    raw_archive = b"synthetic public tool archive"
    lock = json.loads(Path(packer.LOCK_NAME).read_text())
    lock["members"]["tools/net8.0/any/vpk.dll"] = {
        "bytes": len(raw_tool),
        "sha256": hashlib.sha256(raw_tool).hexdigest(),
    }
    lock["package"] = {"sha256": hashlib.sha256(raw_archive).hexdigest()}
    document(Path(packer.LOCK_NAME), lock)
    monkeypatch.setattr(packer, "download_tool", lambda path, _: path.write_bytes(raw_archive))

    def extract(_archive, destination, _lock):
        put(destination / "vendor/update.exe", prepared["files"]["lib/app/Squirrel.exe"])
        put(destination / "tools/net8.0/any/vpk.dll", raw_tool)
        return destination / "tools/net8.0/any/vpk.dll"

    monkeypatch.setattr(packer, "extract_locked_tool", extract)
    commands = []

    def command(args, cwd, *_args, **_kwargs):
        commands.append(args)
        if args[-1] == "--list-runtimes":
            return "Microsoft.NETCore.App 8.0.1"
        config = cwd / "wrapper-context.json"
        context = wrapper.read_context(config, gate._sha256(config))
        temporary = cwd / "vpk-temp/temp.1"
        shutil.copytree(prepared["temporary"], temporary)
        local = {
            **prepared,
            "context": context,
            "temporary": temporary,
            "stub": temporary / "PreprocessPackDirWin" / wrapper.STUB,
        }
        start_stub(local)
        start_setup(local)
        finish_pack(local)
        return "synthetic official pack lifecycle; no tool executed"

    monkeypatch.setattr(packer, "command", command)
    reply = packer.pack_verified_payload(
        prepared["payload"],
        VERSION,
        output,
        prepared["context"]["inventory"],
        wrapper_checkpoint=prepared["plan_path"],
        wrapper_checkpoint_sha256=gate._sha256(prepared["plan_path"]),
    )
    assert reply["pack_calls"] == 1 and reply["patch_calls"] == 0
    assert len([args for args in commands if "pack" in args]) == 1
    assert "--signTemplate" in commands[-1] and "--signParams" not in commands[-1]
    assert reply["wrapper_import"]["signature_import_verified"] is True
    assert reply["generated_setup_signing_qualified"] is reply["private_key_used"] is False


def test_old_events_and_packages_cannot_restore_a_fresh_invocation(prepared, tmp_path):
    start_stub(prepared)
    start_setup(prepared)
    packages, old_receipt = finish_pack(prepared)
    old = prepared["context"]
    output = tmp_path / "replay-pack"
    fresh = wrapper.prepare(old["plan"]["path"], old["plan"]["sha256"],
                            Path(old["payload"]), VERSION, old["inventory"], output)
    output.mkdir()
    wrapper.attach(fresh)
    for role in ("stub", "setup"):
        source = Path(old["output"]) / "wrapper-events" / (role + ".json")
        shutil.copyfile(source, output / "wrapper-events" / source.name)
    shutil.copytree(packages, output / "packages")
    assert fresh["invocation"] != old_receipt["invocation"]
    with pytest.raises(gate.PreparationError, match="EVENT_NOT_OBSERVED"):
        wrapper.finish(fresh, output / "packages")
    with pytest.raises(gate.PreparationError, match="EVENT_NOT_OBSERVED"):
        wrapper.full_setup_inputs(fresh, output / "packages", old_receipt,
                                  tmp_path, tmp_path, tmp_path)
    # Even rewriting the public run ID and recomputing file hashes cannot
    # manufacture the controller's in-memory callback completion evidence.
    for path in (output / "wrapper-events").glob("*.json"):
        value = json.loads(path.read_text())
        value["invocation"] = fresh["invocation"]
        path.write_text(json.dumps(value))
    with pytest.raises(gate.PreparationError, match="EVENT_NOT_OBSERVED"):
        wrapper.finish(fresh, output / "packages")


def test_disk_context_alone_cannot_finish_or_accept_old_sealed_readback(prepared):
    start_stub(prepared)
    start_setup(prepared)
    packages, sealed = finish_pack(prepared)
    public = {key: value for key, value in prepared["context"].items() if key != "_invocation"}
    with pytest.raises(gate.PreparationError, match="INVOCATION_REQUIRED"):
        wrapper.finish(public, packages)
    altered = {**sealed, "invocation": "0" * 32}
    with pytest.raises(gate.PreparationError, match="STALE_PACK_RECEIPT"):
        wrapper.full_setup_inputs(prepared["context"], packages, altered,
                                  packages, packages, packages)


def test_old_sealed_readback_rejects_after_both_callbacks_in_a_new_invocation(prepared, tmp_path):
    start_stub(prepared)
    start_setup(prepared)
    _, old_receipt = finish_pack(prepared)
    old = prepared["context"]
    output = tmp_path / "second-pack"
    fresh = wrapper.prepare(old["plan"]["path"], old["plan"]["sha256"],
                            Path(old["payload"]), VERSION, old["inventory"], output)
    output.mkdir()
    wrapper.attach(fresh)
    temporary = output / "vpk-temp/temp.1"
    shutil.copytree(prepared["temporary"], temporary)
    stub = temporary / "PreprocessPackDirWin" / wrapper.STUB
    put(stub, pe(b"synthetic generated stub"))
    local = {**prepared, "context": fresh, "temporary": temporary, "stub": stub}
    start_stub(local)
    start_setup(local)
    packages, new_receipt = finish_pack(local)
    assert new_receipt["full"] == old_receipt["full"]
    assert new_receipt["invocation"] != old_receipt["invocation"]
    with pytest.raises(gate.PreparationError, match="STALE_PACK_RECEIPT"):
        wrapper.full_setup_inputs(fresh, packages, old_receipt, tmp_path, tmp_path, tmp_path)


def test_native_timeout_prevents_import_and_event_even_if_verifier_returns_true(prepared, monkeypatch):
    unsigned = prepared["stub"].read_bytes()

    def expired(_path, _role, _plan, *, deadline):
        prepared["context"]["_invocation"].deadline = time.monotonic() - 1
        return {"verified": True}

    monkeypatch.setattr(wrapper, "verify_signature", expired)
    with pytest.raises(gate.PreparationError, match="DEADLINE"):
        start_stub(prepared)
    assert prepared["stub"].read_bytes() == unsigned
    assert not (Path(prepared["context"]["output"]) / "wrapper-events/stub.json").exists()


def test_cleanup_failure_invalidates_completed_in_memory_events(prepared, monkeypatch):
    packages = Path(prepared["context"]["output"]) / "packages"

    class Owner:
        process = SimpleNamespace(poll=lambda: 0, returncode=0)

        def close(self):
            wrapper.require(False, "TREE_CLEANUP_INCOMPLETE")

    monkeypatch.setattr(wrapper, "OwnedCommand", lambda *_: Owner())
    diagnostics = {}
    with pytest.raises(gate.PreparationError, match="TREE_CLEANUP_INCOMPLETE"):
        wrapper.owned_command([], packages, {}, None, 1, prepared["context"], diagnostics)
    assert diagnostics == {"tree_cleanup_complete": False}
    with pytest.raises(gate.PreparationError, match="INVOCATION"):
        wrapper.finish(prepared["context"], packages)


def test_events_do_not_seal_pack_before_owned_command_has_exited(prepared):
    start_stub(prepared)
    start_setup(prepared)
    packages, _ = finish_pack(prepared)
    prepared["context"]["_invocation"].completed = False
    with pytest.raises(gate.PreparationError, match="COMMAND_INCOMPLETE"):
        wrapper.finish(prepared["context"], packages)


@pytest.mark.skipif(os.name == "nt", reason="Linux inert owned-group evidence only")
def test_real_timeout_reaps_owned_descendant_and_prevents_late_write(tmp_path):
    late = tmp_path / "late.txt"
    pid_file = tmp_path / "child.pid"
    worker = tmp_path / "inert.py"
    worker.write_text(
        "import pathlib,subprocess,sys,time\n"
        "child=subprocess.Popen([sys.executable,'-c',"
        "'import pathlib,time; time.sleep(0.6); pathlib.Path('+repr(sys.argv[1])+').write_text(\"late\")'])\n"
        "pathlib.Path(sys.argv[2]).write_text(str(child.pid))\n"
        "try: child.wait()\n"
        "except KeyboardInterrupt: child.wait()\n"
    )
    diagnostics = {}
    with (tmp_path / "log.txt").open("xb") as stream:
        with pytest.raises(subprocess.TimeoutExpired):
            wrapper.owned_command([sys.executable, str(worker), str(late), str(pid_file)],
                                  tmp_path, os.environ.copy(), stream, 0.2,
                                  diagnostics=diagnostics)
    assert diagnostics["tree_cleanup_complete"] is True
    assert not Path("/proc/" + pid_file.read_text()).exists()
    time.sleep(0.5)
    assert not late.exists()


@pytest.mark.skipif(os.name == "nt", reason="Linux ownership rejection evidence only")
def test_public_fresh_nonce_cannot_ack_a_callback_outside_the_owned_tree(prepared, tmp_path):
    context = prepared["context"]
    state = context["_invocation"]
    wrapper.write_json(Path(context["output"]) / "wrapper-events/stub.ready.json", {
        "invocation": state.id, "pid": os.getpid(), "role": "stub",
        "config_sha256": state.config_sha,
    })
    diagnostics = {}
    with (tmp_path / "ownership-log.txt").open("xb") as stream:
        with pytest.raises(gate.PreparationError, match="CALLBACK_OWNER"):
            wrapper.owned_command([sys.executable, "-c", "import time; time.sleep(3)"],
                                  tmp_path, os.environ.copy(), stream, 1, context, diagnostics)
    assert not state.accepted and state.cancelled
    assert not (Path(context["output"]) / "wrapper-events/stub.start.json").exists()
    assert diagnostics["tree_cleanup_complete"] is True


@pytest.mark.skipif(os.name == "nt", reason="Linux inert callback handshake evidence only")
def test_owned_callback_handshake_records_completion_only_while_child_is_alive(
    prepared, tmp_path, monkeypatch
):
    worker = tmp_path / "inert-callback.py"
    worker.write_text(
        "import json,sys\n"
        f"sys.path.insert(0,{str(wrapper.ROOT)!r})\n"
        "from pathlib import Path\n"
        "from scripts import cloud_wrapper_checkpoint as w\n"
        "c=json.loads(Path(sys.argv[2]).read_text()); c['_config_sha']=sys.argv[4]\n"
        "reply=w.barrier(c,'stub','ready',{'config_sha256':sys.argv[4]})\n"
        "c['deadline']=reply['deadline']\n"
        "p=Path(c['output'])/'wrapper-events/stub.json'\n"
        "w.write_json(p,{'inert_test':True})\n"
        "w.barrier(c,'stub','done',{'event_sha256':w.gate._sha256(p)})\n"
    )
    monkeypatch.setattr(wrapper, "MODULE", str(worker))
    context = prepared["context"]
    config = Path(context["output"]) / "wrapper-context.json"
    args = [sys.executable, "-I", "-B", str(worker), "--context", str(config),
            "--context-sha256", gate._sha256(config), "--target", str(prepared["stub"])]
    diagnostics = {}
    with (tmp_path / "callback-log.txt").open("xb") as stream:
        assert wrapper.owned_command(args, tmp_path, os.environ.copy(), stream, 2,
                                     context, diagnostics) == 0
    assert set(context["_invocation"].started) == set(context["_invocation"].accepted) == {"stub"}
    assert diagnostics["tree_cleanup_complete"] is True


@pytest.mark.parametrize("failure", ["terminate", "query", "active", "close"])
def test_windows_job_cleanup_never_reports_success_without_membership_zero(monkeypatch, failure):
    calls = []

    def terminate(*_):
        calls.append("terminate")
        return failure != "terminate"

    def query(_handle, _kind, row, *_):
        calls.append("query")
        row.active = 1 if failure == "active" else 0
        return failure != "query"

    def close(*_):
        calls.append("close")
        return failure != "close"

    job = wrapper.WindowsJob.__new__(wrapper.WindowsJob)
    job.handle = 123  # Fake handle only; no Windows API runs on Linux.
    job.api = SimpleNamespace(TerminateJobObject=terminate, QueryInformationJobObject=query,
                              CloseHandle=close)
    job.ctypes = SimpleNamespace(byref=lambda value: value, sizeof=lambda _: 48)
    job.accounting = lambda: SimpleNamespace(active=None)
    clock = iter(range(0, 20, 2))
    monkeypatch.setattr(wrapper.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(wrapper.time, "sleep", lambda _: None)
    with pytest.raises(gate.PreparationError, match="JOB_TERMINATE|JOB_QUERY|TREE_CLEANUP_INCOMPLETE"):
        job.close()
    assert calls[-1] == "close" and job.handle is None


@pytest.mark.parametrize("assignment_succeeds", [True, False])
def test_windows_launcher_cannot_start_tool_before_job_assignment(monkeypatch, assignment_succeeds):
    calls = []

    class Job:
        def assign(self, _):
            calls.append("assign")
            wrapper.require(assignment_succeeds, "JOB_ASSIGN")

        def close(self):
            calls.append("close_job")

    class Process:
        pid = os.getpid()
        stdin = SimpleNamespace(write=lambda _: calls.append("ack"), close=lambda: None)
        poll = lambda _: None  # noqa: E731
        kill = lambda _: calls.append("kill_launcher")  # noqa: E731
        wait = lambda _, **__: calls.append("reap_launcher")  # noqa: E731

    monkeypatch.setattr(wrapper, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(wrapper, "WindowsJob", Job)
    monkeypatch.setattr(wrapper.subprocess, "Popen", lambda *_, **__: Process())
    if assignment_succeeds:
        owner = wrapper.OwnedCommand(["inert-tool"], Path.cwd(), {}, None)
        assert calls == ["assign", "ack"]
        owner.close()
    else:
        with pytest.raises(gate.PreparationError, match="JOB_ASSIGN"):
            wrapper.OwnedCommand(["inert-tool"], Path.cwd(), {}, None)
        assert "ack" not in calls
    assert calls[-3:] == ["close_job", "kill_launcher", "reap_launcher"]


def test_windows_fast_exit_launcher_identity_is_frozen_before_release(monkeypatch):
    from scripts import phase7s_pytest_lanes as lanes

    calls = []
    state = {"exited": False}
    class Pipe:
        closed = False
        def write(self, value):
            calls.append("release")
            state["exited"] = True  # Deterministic target/launcher immediate exit.
        def close(self):
            calls.append("close_stdin")
            self.closed = True
    class Process:
        pid = 4242
        stdin = Pipe()
        def poll(self):
            return 0 if state["exited"] else None
        def wait(self, **kwargs):
            calls.append("reap_launcher")
            return 0
    class Job:
        def assign(self, process):
            calls.append("assign")
        def close(self):
            calls.append("close_job")
            state["exited"] = True
    def identity(pid):
        calls.append("identity")
        return {"pid": pid, **({"identity_error": "NoSuchProcess"} if state["exited"]
                                else {"creation_time": 123.0})}
    monkeypatch.setattr(wrapper, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(wrapper, "WindowsJob", Job)
    monkeypatch.setattr(wrapper.subprocess, "Popen", lambda *a, **k: Process())
    monkeypatch.setattr(wrapper, "process_identity_preflight", lambda: calls.append("dependency"), raising=False)
    monkeypatch.setattr(lanes, "_lane_process_identity", identity)
    owner = wrapper.OwnedCommand(["inert-fast-extractor"], Path.cwd(), {}, None)
    assert calls == ["dependency", "assign", "identity", "release", "close_stdin"]
    assert owner.birth == {"pid": 4242, "creation_time": 123.0}
    owner.close()
    assert calls[-2:] == ["close_job", "reap_launcher"]


@pytest.mark.parametrize("failure", ["assign", "identity", "release"])
def test_windows_launcher_pre_release_failure_closes_owned_job_and_pipe(monkeypatch, failure):
    from scripts import phase7s_pytest_lanes as lanes

    calls = []
    state = {"exited": False}
    class Pipe:
        closed = False
        def write(self, value):
            calls.append("release")
            if failure == "release":
                raise BrokenPipeError("explicit inert release failure")
        def close(self):
            calls.append("close_stdin")
            self.closed = True
    class Process:
        pid = 4242
        stdin = Pipe()
        def poll(self):
            return 0 if state["exited"] else None
        def wait(self, **kwargs):
            calls.append("reap_launcher")
            return 0
    class Job:
        def assign(self, process):
            calls.append("assign")
            wrapper.require(failure != "assign", "JOB_ASSIGN")
        def close(self):
            calls.append("close_job")
            state["exited"] = True
    def identity(pid):
        calls.append("identity")
        return {"pid": pid, **({"identity_error": "AccessDenied"} if failure == "identity"
                                else {"creation_time": 123.0})}
    monkeypatch.setattr(wrapper, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(wrapper, "WindowsJob", Job)
    monkeypatch.setattr(wrapper.subprocess, "Popen", lambda *a, **k: Process())
    monkeypatch.setattr(wrapper, "process_identity_preflight", lambda: None)
    monkeypatch.setattr(lanes, "_lane_process_identity", identity)
    with pytest.raises((gate.PreparationError, BrokenPipeError)):
        wrapper.OwnedCommand(["inert-tool"], Path.cwd(), {}, None)
    if failure != "release":
        assert "release" not in calls
    else:
        assert calls.index("identity") < calls.index("release")
    assert calls[-3:] == ["close_job", "reap_launcher", "close_stdin"]


def test_missing_locked_psutil_stops_before_job_or_launcher(monkeypatch):
    monkeypatch.setattr(wrapper, "os", SimpleNamespace(name="nt"))
    monkeypatch.setitem(sys.modules, "psutil", None)
    def forbidden(*args, **kwargs):
        pytest.fail("Missing psutil must reject before Job/Popen")
    monkeypatch.setattr(wrapper, "WindowsJob", forbidden)
    monkeypatch.setattr(wrapper.subprocess, "Popen", forbidden)
    with pytest.raises(gate.PreparationError) as rejected:
        wrapper.OwnedCommand(["inert-tool"], Path.cwd(), {}, None)
    assert rejected.value.code == "WRAPPER_PROCESS_IDENTITY_DEPENDENCY"


@pytest.fixture
def paused_json(monkeypatch):
    @contextmanager
    def pause(path, value):
        reached, release = Event(), Event()
        dump = wrapper.json.dump

        def slow_dump(other, stream, **kwargs):
            if other != value:
                return dump(other, stream, **kwargs)
            raw = json.dumps(other, **kwargs)
            stream.write(raw[:1])
            stream.flush()
            reached.set()
            assert release.wait(2), "paused test writer was not released"
            stream.write(raw[1:])

        with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as pool:
            patch.setattr(wrapper.json, "dump", slow_dump)
            future = pool.submit(wrapper.write_json, path, value)
            try:
                assert reached.wait(2), "writer did not reach partial JSON"
                yield future, release
            finally:
                release.set()
    return pause


@pytest.mark.parametrize("phase", ["ready", "start", "done", "accepted"])
def test_handshake_json_first_visibility_is_complete_and_single_link(
    tmp_path, monkeypatch, paused_json, phase
):
    path = tmp_path / ("stub." + phase + ".json")
    value = {"invocation": "current invocation", "phase": phase}
    observed = []
    publish = wrapper.publish_json

    def read_at_publication(pending, target):
        publish(pending, target)
        # Read synchronously at the publication boundary, before write_json
        # returns or removes its pending pathname.
        observed.append(gate._json(target, gate._sha256(target)))
        assert target.stat().st_nlink == 1

    monkeypatch.setattr(wrapper, "publish_json", read_at_publication)
    with paused_json(path, value) as (future, release):
        assert not path.exists()
        pending, = tmp_path.glob("*.pending")
        assert pending.read_text() == "{"
        release.set()
        future.result(timeout=2)
    assert observed == [value]
    assert not list(tmp_path.glob("*.pending"))


@pytest.mark.parametrize("phase", ["ready", "done"])
def test_controller_poll_waits_for_complete_child_handshake(prepared, paused_json, phase):
    context = prepared["context"]
    state = context["_invocation"]
    directory = Path(context["output"]) / "wrapper-events"
    birth = {"pid": os.getpid()}
    owner = SimpleNamespace(callback_identity=lambda *_: birth)
    value = {"invocation": state.id, "role": "stub", **birth}
    if phase == "ready":
        value["config_sha256"] = state.config_sha
    else:
        state.started["stub"] = birth
        event_path = directory / "stub.json"
        wrapper.write_json(event_path, {"inert_test": True})
        value["event_sha256"] = gate._sha256(event_path)
    path = directory / ("stub." + phase + ".json")
    with paused_json(path, value) as (future, release):
        state.poll(context, owner)  # Partial JSON is still unpublished.
        assert not state.accepted and not (directory / "stub.accepted.json").exists()
        if phase == "ready":
            assert not state.started
        release.set()
        future.result(timeout=2)
    state.poll(context, owner)
    assert "stub" in (state.started if phase == "ready" else state.accepted)


@pytest.mark.parametrize("phase", ["ready", "done"])
def test_callback_barrier_waits_for_complete_controller_reply(prepared, paused_json, phase):
    context = {**prepared["context"], "deadline": time.monotonic() + 1}
    directory = Path(context["output"]) / "wrapper-events"
    reply = directory / ("stub.start.json" if phase == "ready" else "stub.accepted.json")
    value = {"invocation": context["invocation"]}
    with paused_json(reply, value) as (writer, release), ThreadPoolExecutor(max_workers=1) as pool:
        reader = pool.submit(wrapper.barrier, context, "stub", phase, {})
        # Observe the real reader's wait, without relying on scheduling sleeps.
        request = directory / ("stub." + phase + ".json")
        until = time.monotonic() + 1
        while not request.exists() and time.monotonic() < until:
            time.sleep(0.001)
        assert request.exists() and not reply.exists() and not reader.done()
        release.set()
        writer.result(timeout=2)
        assert reader.result(timeout=2) == value


@pytest.mark.parametrize("kind", ["file", "symlink"])
def test_atomic_publication_refuses_destination_created_while_writer_is_paused(
    tmp_path, paused_json, kind
):
    path = tmp_path / "stub.ready.json"
    hostile = b'{"invocation":"another invocation"}'
    with paused_json(path, {"invocation": "current invocation"}) as (future, release):
        if kind == "file":
            path.write_bytes(hostile)
        else:
            victim = tmp_path / "existing.json"
            victim.write_bytes(hostile)
            path.symlink_to(victim)
        release.set()
        with pytest.raises(FileExistsError):
            future.result(timeout=2)
    assert path.read_bytes() == hostile
    assert not list(tmp_path.glob("*.pending"))


def test_unpublished_reply_wait_remains_bounded_by_shared_deadline(prepared, paused_json):
    context = {**prepared["context"], "deadline": time.monotonic() + 0.05}
    reply = Path(context["output"]) / "wrapper-events/stub.start.json"
    with paused_json(reply, {"invocation": context["invocation"]}) as (future, release):
        with pytest.raises(gate.PreparationError, match="DEADLINE"):
            wrapper.barrier(context, "stub", "ready", {})
        assert not reply.exists()
        release.set()
        future.result(timeout=2)
    assert not context["_invocation"].accepted


@pytest.mark.parametrize("hostile", ['{"invocation":', '{"invocation":"another invocation"}'])
def test_attacker_reply_is_rejected_without_json_retry(prepared, hostile):
    context = prepared["context"]
    reply = Path(context["output"]) / "wrapper-events/stub.start.json"
    reply.write_text(hostile)
    with pytest.raises((json.JSONDecodeError, gate.PreparationError)):
        wrapper.barrier(context, "stub", "ready", {})
    assert not context["_invocation"].accepted

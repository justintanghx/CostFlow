"""Offline synthetic PE/ZIP contracts; no native tool, key or executable runs."""

import copy
import hashlib
import json
import shutil
import struct
import zipfile
from pathlib import Path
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

    def native(path, role, _plan):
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
        monkeypatch.setattr(wrapper, "verify_signature", lambda *_: {"verified": False})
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
    with pytest.raises(gate.PreparationError, match="PHASE_ORDER"):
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

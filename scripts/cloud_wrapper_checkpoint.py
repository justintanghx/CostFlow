"""Disabled public signed-wrapper import at locked vpk's official signTemplate.

No signer, credentials, key/store mutation, installer, network API or publisher.
The caller still authenticates the first-stage producer/CI and native result
artifacts. Hash-consistent JSON alone never verifies a wrapper signature: each
import runs the separately pinned read-only native verifier against actual PE
bytes. Real signature production/authority is deliberately outside this module.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import release_signing_preflight as gate  # noqa: E402

STUB, SETUP = "CostFlow_ExecutionStub.exe", "CostFlow-win-Setup.exe"
# CodeSign(packDir) applies this to all PE paths; CreateSetupPackage does not.
SIGN_EXCLUDE = r"(?i)^(?!.*[\\/]CostFlow_ExecutionStub\.exe$).*$"
MODULE = "scripts/cloud_wrapper_checkpoint.py"
VERIFIER = "scripts/Verify-CostFlowWrapperSignature.ps1"
SCHEMA = "costflow.wrapper_checkpoint.v1"
CLEANUP = {
    "certificate_absent": True,
    "key_container_absent": True,
    "mutation_outcome_known": True,
    "key_creation_confirmed": True,
    "certificate_creation_confirmed": True,
    "ownership_identity_verified": True,
    "key_handle_delete_succeeded": True,
    "certificate_context_delete_succeeded": True,
    "provider_release_succeeded": True,
    "key_finalized": True,
    "script_private_blob_file_created": False,
    "buffer_clear_attempted": True,
    "secret_references_released": True,
    "abrupt_termination_proved": False,
}
NATIVE_CODES = {
    "ProviderOpen": "0x00000000",
    "Create": "0x00000000",
    "NativeCreate": "0x00000000",
    "LoadPrivateBlob": "0x00000000",
    "ExportPolicy": "0x00000000",
    "Finalize": "0x00000000",
    "KeyDelete": "0x00000000",
    "KeyFree": None,
    "ProviderFree": "0x00000000",
    "CertificateAdd": True,
    "CertificateAddError": "0x00000000",
    "CertificateDelete": True,
    "CertificateDeleteError": "0x00000000",
    "ExceptionOperations": [],
}


def require(condition, code):
    gate._require(condition, "Wrapper checkpoint rejected: " + code, "WRAPPER_" + code)


def identity(path: Path) -> dict:
    gate._ordinary(path)
    size = path.stat().st_size
    require(0 < size <= gate.MAX_BYTES, "BYTES_CAP")
    return {"bytes": size, "sha256": gate._sha256(path)}


def bound(value: dict) -> Path:
    require(isinstance(value, dict) and set(value) == {"path", "bytes", "sha256"}, "DESCRIPTOR")
    require(isinstance(value["path"], str), "PATH")
    path = Path(value["path"])
    require(path.is_absolute() and ".." not in path.parts, "PATH")
    require(
        gate._same(identity(path), {key: value[key] for key in ("bytes", "sha256")}), "BYTE_DRIFT"
    )
    return path


def content(value):
    require(
        isinstance(value, dict)
        and set(value) == {"bytes", "sha256"}
        and type(value["bytes"]) is int
        and 0 < value["bytes"] <= gate.MAX_BYTES
        and gate._hex(value["sha256"]),
        "CONTENT_DESCRIPTOR",
    )
    return value


def load_plan(path, sha256, payload, version, inventory):
    plan = gate._json(Path(path), sha256)
    require(
        set(plan)
        == {
            "schema",
            "enabled",
            "import_approved",
            "signing_allowed",
            "promotion_allowed",
            "source",
            "version",
            "parent_handoff",
            "code",
            "verification_tools",
            "stages",
        }
        and plan["schema"] == SCHEMA,
        "PLAN_SCHEMA",
    )
    require(plan["enabled"] is True and plan["import_approved"] is True, "DISABLED")
    require(plan["signing_allowed"] is False and plan["promotion_allowed"] is False, "AUTHORITY")
    require(plan["version"] == version, "VERSION")
    require(set(plan["code"]) == {MODULE, VERIFIER}, "CODE_PINS")
    for name, expected in plan["code"].items():
        require(gate._hex(expected) and gate._sha256(ROOT / name) == expected, "CODE_DRIFT")
    require(set(plan["verification_tools"]) == {"pwsh", "signtool"}, "VERIFIER_TOOLS")
    for item in plan["verification_tools"].values():
        bound(item)
    parent = bound(plan["parent_handoff"])
    _, loaded = gate.verify_prepared_handoff(parent, plan["parent_handoff"]["sha256"], payload)
    require(gate._same(plan["source"], loaded["policy"]["source"]), "SOURCE")
    require(gate._same(inventory, loaded["readback"]["files"]), "PAYLOAD")
    require(set(plan["stages"]) == {"stub", "setup"}, "TARGET_SCOPE")
    for role, stage in plan["stages"].items():
        require(
            isinstance(stage, dict)
            and set(stage) == {"unsigned", "signed", "result", "dependency"},
            "STAGE",
        )
        content(stage["unsigned"])
        content(stage["dependency"])
        bound(stage["signed"])
        bound(stage["result"])
        if role == "stub":
            require(stage["dependency"] == identity(parent), "PARENT_BINDING")
    return plan


def safe_command_path(path):
    # vpk quotes files, then runs its template through cmd.exe. Never accept
    # cmd expansions/metacharacters in any literal generated command path.
    value = str(path)
    require(re.fullmatch(r"[A-Za-z0-9_ :./\\-]+", value) is not None, "COMMAND_PATH")
    return '"' + value + '"'


def prepare(path, sha256, payload, version, inventory, output):
    plan = load_plan(path, sha256, payload, version, inventory)
    require(not output.exists(), "OUTPUT_EXISTS")
    return {
        "schema": SCHEMA,
        "plan": {"path": str(Path(path).absolute()), "sha256": sha256},
        "payload": str(payload),
        "inventory": inventory,
        "version": version,
        "output": str(output),
        "plan_value": plan,
    }


def attach(context):
    output = Path(context["output"])
    (output / "wrapper-events").mkdir()
    (output / "vpk-temp").mkdir()
    config = output / "wrapper-context.json"
    with config.open("x", encoding="utf-8") as stream:
        json.dump({key: value for key, value in context.items() if key != "plan_value"}, stream)
    config_sha = gate._sha256(config)
    template = (
        f"{safe_command_path(sys.executable)} -I -B {safe_command_path(ROOT / MODULE)} "
        f"--context {safe_command_path(config)} --context-sha256 {config_sha} --target {{{{file}}}}"
    )
    return ["--signTemplate", template, "--signExclude", SIGN_EXCLUDE, "--signParallel", "1"], {
        "VELOPACK_TEMP": str(output / "vpk-temp")
    }


def read_context(path, sha256):
    context = gate._json(Path(path), sha256)
    require(
        set(context) == {"schema", "plan", "payload", "inventory", "version", "output"}
        and context["schema"] == SCHEMA,
        "CONTEXT",
    )
    require(
        Path(context["output"]).is_absolute() and Path(context["output"]) == Path(path).parent,
        "CONTEXT_PATH",
    )
    context["plan_value"] = load_plan(
        context["plan"]["path"],
        context["plan"]["sha256"],
        Path(context["payload"]),
        context["version"],
        context["inventory"],
    )
    return context


def event(context, role):
    path = Path(context["output"]) / "wrapper-events" / (role + ".json")
    require(path.exists(), "PHASE_ORDER")
    value = gate._json(path, gate._sha256(path))
    require(
        value["plan_sha256"] == context["plan"]["sha256"]
        and value["role"] == role
        and value["signature_verified"] is True,
        "EVENT_BINDING",
    )
    require(
        value["signed"]
        == content(
            {
                key: context["plan_value"]["stages"][role]["signed"][key]
                for key in ("bytes", "sha256")
            }
        ),
        "EVENT_SIGNATURE",
    )
    return value, gate._sha256(path)


def verify_result(plan, role):
    stage = plan["stages"][role]
    result = gate._json(bound(stage["result"]), stage["result"]["sha256"])
    require(
        set(result)
        == {
            "schema",
            "source",
            "role",
            "unsigned",
            "signed",
            "dependency",
            "cleanup",
            "native_codes",
            "succeeded",
            "release_qualified",
            "promotion_allowed",
        }
        and result["schema"] == "costflow.wrapper_signed_result.v1"
        and result["role"] == role
        and gate._same(result["source"], plan["source"])
        and result["unsigned"] == stage["unsigned"]
        and result["dependency"] == stage["dependency"]
        and result["signed"] == {key: stage["signed"][key] for key in ("bytes", "sha256")}
        and result["succeeded"] is True
        and result["release_qualified"] is False
        and result["promotion_allowed"] is False,
        "RESULT_BINDING",
    )
    require(gate._same(result["cleanup"], CLEANUP), "CLEANUP")
    require(gate._same(result["native_codes"], NATIVE_CODES), "NATIVE_CLEANUP")


def verify_signature(path, role, plan):
    """Read-only PE/SIP, pinned leaf/root, strict chains and RFC3161 verification."""
    require(sys.platform == "win32", "NATIVE_WINDOWS_REQUIRED")
    from scripts.cloud_velopack_fixture import child_environment
    from scripts.cloud_windows_signature import _cms_payload

    tools = {name: bound(value) for name, value in plan["verification_tools"].items()}
    before = identity(path)
    request = {
        "role": role,
        "file": str(path),
        **before,
        "cms": base64.b64encode(_cms_payload(path)).decode("ascii"),
        "signtool": str(tools["signtool"]),
        "signer": gate.SIGNER,
    }
    with tempfile.TemporaryFile() as incoming, tempfile.TemporaryFile() as outgoing:
        incoming.write(json.dumps(request).encode())
        incoming.seek(0)
        result = subprocess.run(
            [
                str(tools["pwsh"]),
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(ROOT / VERIFIER),
            ],
            stdin=incoming,
            stdout=outgoing,
            stderr=subprocess.DEVNULL,
            timeout=90,
            check=False,
            env=child_environment(os.environ),
        )
        require(
            result.returncode == 0 and os.fstat(outgoing.fileno()).st_size <= 4096,
            "NATIVE_REJECTED",
        )
        outgoing.seek(0)
        reply = json.load(outgoing)
    require(
        gate._same(
            reply,
            {
                "verified": True,
                "role": role,
                **before,
                "signer_thumbprint": gate.SIGNER["thumbprint"],
            },
        ),
        "NATIVE_REPLY",
    )
    require(identity(path) == before, "NATIVE_BYTE_DRIFT")
    for name, descriptor in plan["verification_tools"].items():
        require(bound(descriptor) == tools[name], "VERIFIER_DRIFT")
    return reply


def verify_signed_image(unsigned, signed):
    """Allow only checksum/security-directory edits and one appended signature.

    This conservative byte comparison is not an Authenticode implementation;
    the pinned native verifier still verifies the PE/SIP/CMS/timestamp. No resource,
    section, overlay or embedded package replacement is accepted as 'signing'.
    """
    size = unsigned.stat().st_size
    with unsigned.open("rb") as before, signed.open("rb") as after:
        header = before.read(4096)
        require(len(header) >= 64 and header[:2] == b"MZ", "PE_HEADER")
        pe = struct.unpack_from("<I", header, 60)[0]
        require(64 <= pe <= 3072 and header[pe : pe + 4] == b"PE\0\0", "PE_HEADER")
        optional = pe + 24
        magic = struct.unpack_from("<H", header, optional)[0]
        directories = {0x10B: 96, 0x20B: 112}.get(magic)
        require(directories is not None, "PE_HEADER")
        security, checksum = optional + directories + 32, optional + 64
        require(
            security + 8 <= len(header) and struct.unpack_from("<II", header, security) == (0, 0),
            "UNSIGNED_PE_REQUIRED",
        )
        after.seek(security)
        offset, length = struct.unpack("<II", after.read(8))
        require(
            offset == (size + 7) & ~7
            and 8 < length <= 1048576
            and offset + length == signed.stat().st_size,
            "SIGNATURE_RANGE",
        )
        before.seek(0)
        after.seek(0)
        for start in range(0, size, 1024 * 1024):
            left, right = (
                bytearray(before.read(min(1024 * 1024, size - start))),
                bytearray(after.read(min(1024 * 1024, size - start))),
            )
            for skip, count in ((checksum, 4), (security, 8)):
                lower, upper = max(start, skip), min(start + len(left), skip + count)
                if lower < upper:
                    left[lower - start : upper - start] = right[lower - start : upper - start] = (
                        b"\0" * (upper - lower)
                    )
            require(left == right, "PE_CONTENT_DIFFER")
        require(after.read(offset - size) == b"\0" * (offset - size), "SIGNATURE_PADDING")


def callback(context, target):
    plan, output = context["plan_value"], Path(context["output"])
    target = Path(target)
    gate._ordinary(target)
    require(target.is_absolute() and ".." not in target.parts, "PATH")
    relative = target.relative_to(output / "vpk-temp").parts
    require(bool(relative), "VPK_PATH")
    require(re.fullmatch(r"temp\.[1-9][0-9]{0,2}", relative[0]) is not None, "VPK_PATH")
    role = "stub" if relative[1:] == ("PreprocessPackDirWin", STUB) else "setup"
    require(role == "stub" or relative[1:] == (SETUP,), "TARGET_SCOPE")
    stage = plan["stages"][role]
    require(not (output / "wrapper-events" / (role + ".json")).exists(), "REPLAY")
    require(identity(target) == stage["unsigned"], "UNSIGNED_DRIFT")
    if role == "stub":
        from scripts.cloud_velopack_fixture import LOCK_NAME, validate_lock

        lock = json.loads((ROOT / LOCK_NAME).read_text())
        validate_lock(lock)
        updater = target.parent / "Squirrel.exe"
        require(identity(updater) == lock["members"]["vendor/update.exe"], "UPDATER_DRIFT")
        generated = [
            {"path": name, **identity(target.parent / name)}
            for name in (STUB, "Squirrel.exe", "sq.version")
        ]
        rows = sorted(context["inventory"] + generated, key=lambda row: row["path"])
        gate._inventory(rows, target.parent)
        dependency_sha = context["plan"]["sha256"]
    else:
        previous, dependency_sha = event(context, "stub")
        require(previous["vpk_root"] == relative[0], "PHASE_ORDER")
        full = target.parent / f"CostFlow-{context['version']}-full.nupkg"
        require(identity(full) == stage["dependency"], "PACKAGE_DRIFT")
        package_tree(previous["inventory"], full)
        gate.verify_velopack_setup_bound(target, full)
    verify_result(plan, role)
    signed = bound(stage["signed"])
    verify_signed_image(target, signed)
    reply = verify_signature(signed, role, plan)
    require(reply.get("verified") is True, "NATIVE_REJECTED")
    # Never publish a success event before native checks and final byte readback.
    require(identity(target) == stage["unsigned"], "UNSIGNED_DRIFT")
    shutil.copyfile(signed, target)
    require(
        identity(target) == {key: stage["signed"][key] for key in ("bytes", "sha256")},
        "SIGNED_DRIFT",
    )
    require(verify_signature(target, role, plan).get("verified") is True, "NATIVE_REJECTED")
    if role == "stub":
        rows = [{**row, **identity(target)} if row["path"] == STUB else row for row in rows]
        gate._inventory(rows, target.parent)
    else:
        require(identity(full) == stage["dependency"], "PACKAGE_DRIFT")
        gate.verify_velopack_setup_bound(target, full)
    result = {
        "role": role,
        "plan_sha256": context["plan"]["sha256"],
        "vpk_root": relative[0],
        "signed": identity(target),
        "dependency_sha256": dependency_sha,
        "signature_verified": True,
    }
    if role == "stub":
        result["inventory"] = rows
    with (output / "wrapper-events" / (role + ".json")).open("x", encoding="utf-8") as stream:
        json.dump(result, stream, sort_keys=True)
    return result


def package_tree(rows, full):
    import zipfile

    from costflow.services.package_content import package_content_digest

    package_content_digest(full)
    with zipfile.ZipFile(full) as archive:
        require(
            all(
                item.file_size <= gate.MAX_JSON
                for item in archive.infolist()
                if not item.is_dir() and not item.filename.startswith("lib/app/")
            ),
            "METADATA_CAP",
        )
        additions = [
            {
                "path": item.filename,
                "bytes": item.file_size,
                "sha256": hashlib.sha256(archive.read(item)).hexdigest(),
            }
            for item in archive.infolist()
            if not item.is_dir() and not item.filename.startswith("lib/app/")
        ]
    return gate.verify_packaged_tree({"files": rows}, full, "full_nupkg", additions)


def finish(context, packages):
    current_plan = load_plan(
        context["plan"]["path"],
        context["plan"]["sha256"],
        Path(context["payload"]),
        context["version"],
        context["inventory"],
    )
    require(gate._same(current_plan, context["plan_value"]), "PLAN_DRIFT")
    stub, stub_sha = event(context, "stub")
    setup, setup_sha = event(context, "setup")
    require(setup["dependency_sha256"] == stub_sha, "PHASE_ORDER")
    full = packages / f"CostFlow-{context['version']}-full.nupkg"
    require(
        identity(full) == context["plan_value"]["stages"]["setup"]["dependency"], "PACKAGE_DRIFT"
    )
    package_tree(stub["inventory"], full)
    gate.verify_packaged_tree(
        {"files": stub["inventory"]}, packages / "CostFlow-win-Portable.zip", "velopack_portable"
    )
    require(identity(packages / SETUP) == setup["signed"], "SETUP_DRIFT")
    gate.verify_velopack_setup_bound(packages / SETUP, full)
    from scripts.cloud_velopack_fixture import feed, signing

    row = signing._json(
        packages / "releases.win.json", signing._sha256(packages / "releases.win.json")
    )
    require(
        isinstance(row.get("Assets"), list)
        and len(row["Assets"]) == 1
        and isinstance(row["Assets"][0], dict)
        and row["Assets"][0].get("PackageId") == "CostFlow",
        "FEED_SCOPE",
    )
    feed._require_matching_row(
        row["Assets"],
        version=context["version"],
        package_type="Full",
        local=feed._local_identity(full),
        expected_name=full.name,
    )
    return {
        "schema": "costflow.wrapper_pack_readback.v1",
        "plan_sha256": context["plan"]["sha256"],
        "stub_event_sha256": stub_sha,
        "setup_event_sha256": setup_sha,
        "full": identity(full),
        "setup": setup["signed"],
        "portable": identity(packages / "CostFlow-win-Portable.zip"),
        "feed": identity(packages / "releases.win.json"),
        "signature_import_verified": True,
        "signing_performed": False,
        "release_qualified": False,
        "promotion_allowed": False,
    }


def full_setup_inputs(context, packages, sealed_pack, extracted, ca, install_script):
    """Require finalized signed Setup before independently extracted Inno input proof."""
    current = finish(context, packages)
    require(gate._same(current, sealed_pack), "STALE_PACK_RECEIPT")
    full = packages / f"CostFlow-{context['version']}-full.nupkg"
    reply = gate.verify_inno_payload_bound(extracted, packages / SETUP, ca, install_script, full)
    return {
        "pack_readback": current,
        "inno_payload": reply,
        "full_setup_signature_verified": False,
        "release_qualified": False,
        "promotion_allowed": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True, type=Path)
    parser.add_argument("--context-sha256", required=True)
    parser.add_argument("--target", required=True, type=Path)
    args = parser.parse_args()
    try:
        require(sys.platform == "win32", "NATIVE_WINDOWS_REQUIRED")
        context = read_context(args.context, args.context_sha256)
        callback(context, args.target)
    except Exception as error:
        code = getattr(error, "code", "WRAPPER_CHECKPOINT_REJECTED")
        if not isinstance(code, str) or re.fullmatch(r"[A-Z_]{1,80}", code) is None:
            code = "WRAPPER_CHECKPOINT_REJECTED"
        print(
            json.dumps(
                {"wrapper_checkpoint_passed": False, "release_qualified": False, "code": code}
            )
        )
        return 2
    print('{"wrapper_checkpoint_passed":true,"release_qualified":false}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

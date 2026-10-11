"""One closed public diagnostic using the existing supplier, parsers and cleanup."""
from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import importlib.util
import json
import os
import re
import stat
import struct
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

SUPPLY = "bbcbb30cf33f0b19efba64eb3623d8948dfb2273"
SUPPLY_TREE = "2f58307b3b0b05d12e3753eb86f630eca772de8a"
CONTROLLER = "71a3d52c83fd0a7b42e6476c72949b80859b972e"
CONTROLLER_TREE = "26914ff1c82be4893ae3a3f84feacd29c1faea7e"
PREFIX = "tools/public-supply/inno-6.4.0-666bbba8/"
BUNDLE_SHA = "5c8e195119d0a98004d392ecd2e88bce22a71528b057ea2fba1f4354c24ed662"
MANIFEST_SHA = "fe115e3f296450c748be76244d0a738e4ebcd8c4498d378ae2ed020092823bd0"
HELPER = "docs/signing-owner-approval/public-tool-delivery-order-20261011/stage_derived_owner_inputs.py"
HELPER_SHA = "2585e23eea3b5564f1761ae293afe162f2977640bebb4790b0497994556133c8"
PROFILE = "docs/signing-owner-approval/exact-disabled-install-20261010/owner-source-71a3d52c/profile.disabled.json"
PROFILE_SHA = "7e142c419e6539b5526dbfb4edcb50dbed26655678e8deac3ec42c1b383c7d23"
LAYOUT = "docs/signing-owner-approval/public-tool-supply-20261010/public-tools.layout.disabled.json"
LAYOUT_SHA = "0c9f4bbab2b57bbfc0df20061817878ab6a57086c8e44fdf0d08e99722b2cea6"
AUTHORITY = ("enabled", "signing_allowed", "key_handoff_approved", "package_assembly_approved",
             "fixed_stage_approved", "windows_rehearsal_qualified", "temporary_root_approved", "promotion_allowed")
FLAGS = dict(ready=False, enabled=False, execution_authorized=False, windows_qualified=False, consumer_qualified=False,
             signing_allowed=False, signing_performed=False, private_key_used=False,
             installer_executed=False, trust_store_changed=False, promotion_allowed=False,
             full_signing_chain_qualified=False, original_profile_rewritten=False,
             platform_cancellation_proved=False, compiler_executed=False, extractor_executed=False,
             signtool_executed=False, process_tree_cleanup_tested=False)


def require(ok, code):
    if not ok:
        raise ValueError("PUBLIC_MATERIAL_" + code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def public_env():
    names = ("SystemRoot", "WINDIR", "SystemDrive", "PATH", "COMSPEC", "TEMP", "TMP", "USERPROFILE",
             "APPDATA", "LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)")
    return {key: os.environ[key] for key in names if key in os.environ}


def source(root, commit, tree):
    require(root.is_absolute() and root.is_dir() and not any(p.is_symlink() or p.is_junction()
            for p in (root, *root.parents)), "SOURCE_PATH")
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], env=public_env(), timeout=10).decode().strip()
    require(git("rev-parse", "HEAD") == commit and git("rev-parse", "HEAD^{tree}") == tree, "SOURCE")
    require(not git("status", "--porcelain", "--untracked-files=all"), "SOURCE_DIRTY")


def pinned(path, digest):
    require(path.is_file() and not any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)), "INPUT_PATH")
    raw = path.read_bytes()
    require(sha(raw) == digest, "INPUT_HASH")
    return raw


def load_helper(supply):
    path = supply / HELPER
    pinned(path, HELPER_SHA)
    spec = importlib.util.spec_from_file_location("accepted_public_supplier", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def material_input(helper, original, root, extractor):
    # Separate public measurement input; never overwrite or approve the original policy.
    value = {"schema": "costflow.public_material_measurement.v1", **{key: False for key in AUTHORITY},
             "implementation": original["implementation"], "signer": original["signer"],
             "assembly": {"compiler_root": str(root / "compiler"),
                          "extractor": {"path": str(root / "extractor/innoextract.exe"), **extractor["binary"]},
                          "ca": {"path": str(root / "ca/costflow_ca.cer"),
                                 "bytes": original["assembly"]["ca"]["bytes"],
                                 "sha256": original["assembly"]["ca"]["sha256"]}}}
    raw = json.dumps(value, sort_keys=True).encode()
    return helper.decode(helper.profile_bytes(base64.b64encode(raw).decode(), sha(raw)))


def material_rows(helper, value, compiler, extractor):
    rows = []
    for prefix, lock in (("compiler", compiler), ("extractor", extractor)):
        for relative, (amount, digest) in helper.inventory(lock).items():
            rows.append({"path": str(Path(value["assembly"]["compiler_root"]).parent / prefix / relative),
                         "bytes": amount, "sha256": digest})
    rows.sort(key=lambda row: row["path"])
    rows.append(value["assembly"]["ca"])
    return rows


def cleanup_cases(helper, work, sentinel):
    before = sha(sentinel.read_bytes())
    results = {}
    for case in ("controlled_exception", "changed_file", "outside_boundary"):
        parent = work / case
        parent.mkdir()
        root = parent / "owned"
        root.mkdir()
        file = root / "first.txt"
        second = root / "second.txt"
        data = b"owned public cleanup fixture\n"
        file.write_bytes(data)
        second.write_bytes(data)
        rows = [{"path": str(path), "bytes": len(data), "sha256": sha(data)} for path in (file, second)]
        ledger = parent / "ledger.json"
        ledger.write_bytes(json.dumps({"root": str(root), "files": rows}).encode())
        if case == "controlled_exception":
            try:
                raise RuntimeError("controlled_public_exception")
            except RuntimeError:
                helper.cleanup_material(ledger, str(root), rows)
            require(not root.exists() and not ledger.exists(), "EXCEPTION_CLEANUP")
        elif case == "changed_file":
            second.write_bytes(b"x" * len(data))
            try:
                helper.cleanup_material(ledger, str(root), rows)
            except helper.WiringError as error:
                require(str(error) == "OWNER_TOOL_HASH", "DRIFT_REASON")
            else:
                require(False, "DRIFT_ACCEPTED")
            require(file.read_bytes() == data and second.read_bytes() == b"x" * len(data)
                    and ledger.is_file(), "DRIFT_PRESERVATION")
            second.write_bytes(data)  # Only this diagnostic's deliberately changed fixture.
            helper.cleanup_material(ledger, str(root), rows)
        else:
            escaped = [{"path": str(sentinel), "bytes": len(sentinel.read_bytes()), "sha256": before}]
            ledger.write_bytes(json.dumps({"root": str(root), "files": escaped}).encode())
            try:
                helper.cleanup_material(ledger, str(root), escaped)
            except helper.WiringError as error:
                require(str(error) == "OWNER_CLEANUP_PATH", "BOUNDARY_REASON")
            else:
                require(False, "BOUNDARY_ACCEPTED")
            require(file.read_bytes() == data and sha(sentinel.read_bytes()) == before, "BOUNDARY_PRESERVATION")
            ledger.write_bytes(json.dumps({"root": str(root), "files": rows}).encode())
            helper.cleanup_material(ledger, str(root), rows)
        helper.cleanup_material(ledger, str(root), rows)  # Real absent-ledger repeat.
        require(not root.exists() and not ledger.exists() and sha(sentinel.read_bytes()) == before, "REPEAT")
        parent.rmdir()
        results[case] = {"passed": True, "repeat_cleanup": "no-op", "outside_sentinel_unchanged": True}
    return results


def native_file_version(path):
    library = ctypes.WinDLL("version", use_last_error=True)
    library.GetFileVersionInfoSizeW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32)]
    library.GetFileVersionInfoSizeW.restype = ctypes.c_uint32
    library.GetFileVersionInfoW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    library.VerQueryValueW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p),
                                     ctypes.POINTER(ctypes.c_uint32)]
    size = library.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        return {"file_version": None, "version_resource_present": False, "win32_error": ctypes.get_last_error()}
    buffer = ctypes.create_string_buffer(size)
    require(library.GetFileVersionInfoW(str(path), 0, size, buffer), "VERSION_READ")
    pointer, amount = ctypes.c_void_p(), ctypes.c_uint32()
    require(library.VerQueryValueW(buffer, "\\", ctypes.byref(pointer), ctypes.byref(amount))
            and amount.value >= 52, "VERSION_QUERY")
    fields = struct.unpack("<13I", ctypes.string_at(pointer, 52))
    require(fields[0] == 0xFEEF04BD, "VERSION_SIGNATURE")
    return {"file_version": ".".join(str(n) for n in (fields[2] >> 16, fields[2] & 65535,
                                                     fields[3] >> 16, fields[3] & 65535)),
            "version_resource_present": True}


def no_link(path):
    for part in reversed((path, *path.parents)):
        info = part.lstat()
        require(not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
                "SDK_LINK")
    require(path.stat().st_nlink == 1 if path.is_file() else True, "SDK_HARDLINK")


def pe_identity(path):
    with path.open("rb") as stream:
        dos = stream.read(64)
        require(len(dos) == 64 and dos[:2] == b"MZ", "PE_DOS")
        offset = struct.unpack_from("<I", dos, 60)[0]
        require(64 <= offset <= 1048576, "PE_OFFSET")
        stream.seek(offset)
        header = stream.read(26)
    require(len(header) == 26 and header[:4] == b"PE\0\0", "PE_HEADER")
    machine, magic = struct.unpack_from("<H", header, 4)[0], struct.unpack_from("<H", header, 24)[0]
    require((machine, magic) in ((0x14C, 0x10B), (0x8664, 0x20B)), "PE_MACHINE")
    return {"pe_machine": f"0x{machine:04x}", "optional_header_magic": f"0x{magic:04x}"}


def scan_signtool(program_files_x86, version_reader=native_file_version):
    result = {"passed": False, "candidates": [], "selected_candidate": None,
              "selection_review_pending": False, "enumeration_complete": False,
              "entry_limit": 32, "rejected_candidates": 0}
    if not program_files_x86:
        return {**result, "reason": "SYSTEM_PROGRAMFILES_X86_UNAVAILABLE"}
    root = Path(program_files_x86) / "Windows Kits/10/bin"
    try:
        require(root.is_absolute() and ".." not in root.parts, "SDK_ROOT")
        no_link(root)
        require(root.is_dir(), "SDK_ROOT")
        entries = []
        with os.scandir(root) as iterator:
            for entry in iterator:
                if len(entries) == 32:
                    return {**result, "reason": "SDK_ENUMERATION_LIMIT"}
                entries.append(entry.name)
    except (OSError, ValueError):
        return {**result, "reason": "SDK_ROOT_UNAVAILABLE_OR_UNSAFE"}
    for name in sorted(entries):
        if not re.fullmatch(r"10\.0\.[1-9][0-9]{3,5}\.(?:0|[1-9][0-9]{0,5})", name):
            continue
        path = root / name / "x64/signtool.exe"
        try:
            no_link(path)
            require(path.is_file() and 0 < path.stat().st_size <= 16777216, "SDK_SIZE")
            pe = pe_identity(path)
            require(pe["pe_machine"] == "0x8664", "SDK_ARCH")
            version = version_reader(path)
            require(version.get("version_resource_present") is True
                    and isinstance(version.get("file_version"), str), "SDK_VERSION")
            result["candidates"].append({"path": str(path), "sdk_directory_version": name,
                                         "bytes": path.stat().st_size, "sha256": sha(path.read_bytes()),
                                         **pe, **version})
        except (OSError, ValueError):
            result["rejected_candidates"] += 1
    result["enumeration_complete"] = True
    result["passed"] = bool(result["candidates"])
    result["selection_review_pending"] = len(result["candidates"]) > 1
    if not result["passed"]:
        result["reason"] = "NO_VALID_SIGNSDK_IDENTITY"
    return result


def discovery_result(report):
    return (report["identity_discovery"]["passed"] and report["materialization"]["passed"]
            and all(row["passed"] for row in report["cleanup"].values()))


def discover(helper, wrapper, value, python, pwsh, layout, version_reader=native_file_version):
    paths = {"compiler": Path(value["assembly"]["compiler_root"]) / "ISCC.exe",
             "extractor": Path(value["assembly"]["extractor"]["path"]), "python": python, "pwsh": pwsh}
    observations = {}
    for name, path in paths.items():
        descriptor = {"path": str(path), **wrapper.identity(path)}
        require(wrapper.bound(descriptor) == path, "CONSUMER_PATH")
        helper.descriptor(descriptor, path)  # The unchanged consumer descriptor parser.
        observations[name] = {**descriptor, "present": True, **pe_identity(path), **version_reader(path)}
    observations["python"]["runtime_version"] = sys.version.split()[0]
    sdk = scan_signtool(os.environ.get("ProgramFiles(x86)"), version_reader)
    for candidate in sdk["candidates"]:
        descriptor = {key: candidate[key] for key in ("path", "bytes", "sha256")}
        require(wrapper.bound(descriptor) == Path(candidate["path"]), "SDK_CONSUMER_PATH")
        helper.descriptor(descriptor, Path(candidate["path"]))
        candidate["matches_historical_reference"] = (
            candidate["sha256"] == layout["verification_tools"]["signtool"]["historical_sha256"])
    return observations, sdk


def run(options, report):
    supply, controller, output = options.supply_root, options.controller_root, options.output
    require(sys.platform == "win32" and os.name == "nt" and sys.version.split()[0] == "3.13.7"
            and sys.flags.isolated and sys.dont_write_bytecode, "HOST")
    expected = {"GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64",
                "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_REPOSITORY": "justintanghx/CostFlow",
                "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx",
                "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "workflow_dispatch",
                "GITHUB_REF": "refs/heads/prep/inno-windows-tool-qualification-20261009",
                "CF_CONFIRM_TOOL_CHECK": "true", "CF_ZERO_INCREMENTAL_SPEND": "true"}
    require(all(os.environ.get(key) == value for key, value in expected.items()), "AUTHORITY")
    deadline = datetime.fromisoformat(os.environ["CF_DIAGNOSTIC_DEADLINE"].replace("Z", "+00:00"))
    require(deadline.tzinfo is not None and deadline.utcoffset().total_seconds() == 0
            and 60 <= (deadline - datetime.now(UTC)).total_seconds() <= 390, "DEADLINE")
    source(supply, SUPPLY, SUPPLY_TREE)
    source(controller, CONTROLLER, CONTROLLER_TREE)
    diagnostic = Path(__file__).resolve().parents[2]
    source(diagnostic, os.environ["CF_WORKFLOW_SHA"], os.environ["CF_WORKFLOW_TREE"])
    require(os.environ["GITHUB_SHA"] == os.environ["CF_WORKFLOW_SHA"], "WORKFLOW_SOURCE")
    helper = load_helper(supply)
    profile_raw = pinned(supply / PROFILE, PROFILE_SHA)
    original = helper.decode(helper.profile_bytes(base64.b64encode(profile_raw).decode(), PROFILE_SHA))
    require(all(original[key] is False for key in AUTHORITY), "ORIGINAL_POLICY_SCOPE")
    for relative, digest in original["implementation"]["code"].items():
        pinned(controller / relative, digest)
    sys.path.insert(0, str(controller))
    from scripts import cloud_derived_package_owner as owner
    from scripts import cloud_full_setup as full_setup
    from scripts import cloud_wrapper_checkpoint as wrapper
    from scripts import read_inno_payload as inno
    manifest = helper.decode(pinned(supply / PREFIX / "manifest.json", MANIFEST_SHA))
    bundle = supply / PREFIX / "public-tools.zip"
    require(manifest["bundle"] == {"path": PREFIX + "public-tools.zip", "bytes": 17983993,
            "sha256": BUNDLE_SHA, "files": 104}, "SUPPLY_MANIFEST")
    bundle_raw = pinned(bundle, BUNDLE_SHA)
    require(len(bundle_raw) == 17983993, "BUNDLE_SIZE")
    layout = helper.decode(pinned(supply / LAYOUT, LAYOUT_SHA))
    require(output.is_absolute() and output.parent == Path(os.environ["RUNNER_TEMP"])
            and not output.exists() and not any(output.is_relative_to(root) for root in (supply, controller, diagnostic)), "OUTPUT")
    require(not any(p.is_symlink() or p.is_junction() for p in (output.parent, *output.parents)), "OUTPUT_LINK")
    require((deadline - datetime.now(UTC)).total_seconds() >= 60, "CLEANUP_RESERVE")
    output.mkdir()
    report["_owned_output"] = True
    work = output / "work"
    work.mkdir()
    delivery = work / "delivery"
    delivery.mkdir()
    copied = delivery / "public-tools.zip"
    with copied.open("xb") as stream:
        stream.write(bundle_raw)
    sentinel = work / "outside-sentinel.txt"
    sentinel.write_bytes(b"public cleanup boundary sentinel\n")
    sentinel_sha = sha(sentinel.read_bytes())
    root = Path(helper.PUBLIC_TOOL_ROOT)
    ledger = work / "costflow-derived-public-owned.json"
    compiler = helper.decode((controller / "scripts/cloud_inno_compiler_lock.json").read_bytes())
    extractor = helper.decode((controller / "scripts/cloud_inno_extract_windows_lock.json").read_bytes())
    value = material_input(helper, original, root, extractor)
    measurement_raw = json.dumps(value, sort_keys=True).encode()
    encoded, measurement_sha = base64.b64encode(measurement_raw).decode(), sha(measurement_raw)
    public_supply = {"FROZEN_PUBLIC_TOOL_ROOT": str(root), "PUBLIC_TOOL_BUNDLE_PATH": str(copied),
                     "FROZEN_PUBLIC_TOOL_BUNDLE_SHA256": BUNDLE_SHA, "FROZEN_PUBLIC_TOOL_BUNDLE_BYTES": "17983993"}
    try:
        helper.public_inputs(encoded, measurement_sha, str(work), controller, controller, public_supply)
        require(inno.extracted_inventory(root / "compiler") == inno.known_inventory(compiler["members"])
                and inno.extracted_inventory(root / "extractor") == inno.known_inventory(extractor["members"]), "MATERIAL_READBACK")
        report["materialization"] = {"passed": True, "zip_members": 104, "public_ca_files": 1,
                                      "measurement_input_is_authority": False, "helper_sha256": HELPER_SHA,
                                      "entry": "public_inputs", "fixed_root": str(root)}
        report["tools"], report["identity_discovery"] = discover(
            helper, wrapper, value, Path(sys.executable), options.pwsh_path, layout)
        report["negative_checks"] = {}
        for name, call, wanted in (("owner_policy", lambda: owner.check_policy(original), "DERIVED_DISABLED"),
                                   ("operational_tools", lambda: helper.operational_tools(original, controller), "OWNER_OPERATIONAL_TOOL_QUALIFICATION_PENDING"),
                                   ("full_setup", lambda: full_setup.tools({}), "FULL_SETUP_COMPILER_PIN_PENDING")):
            try:
                call()
            except (ValueError, helper.WiringError) as error:
                reason = getattr(error, "code", str(error))
                require(reason == wanted, "NEGATIVE_REASON")
                report["negative_checks"][name] = reason
            else:
                require(False, "NEGATIVE_ACCEPTED")
    finally:
        helper.cleanup_inputs(encoded, measurement_sha, str(work), controller, str(root))
    require(not root.exists() and not ledger.exists(), "NORMAL_CLEANUP")
    helper.cleanup_inputs(encoded, measurement_sha, str(work), controller, str(root))
    report["cleanup"] = {"normal": {"passed": True, "literal_files": 105, "repeat_cleanup": "no-op"},
                         **cleanup_cases(helper, work, sentinel)}
    require(sha(sentinel.read_bytes()) == sentinel_sha, "SENTINEL_CHANGED")
    require(pinned(supply / PROFILE, PROFILE_SHA) == profile_raw and pinned(bundle, BUNDLE_SHA) == bundle_raw, "SOURCE_CHANGED")
    pinned(supply / HELPER, HELPER_SHA)
    for relative, digest in original["implementation"]["code"].items():
        pinned(controller / relative, digest)
    for path, identity in ((sentinel, {"bytes": 33, "sha256": sentinel_sha}),
                           (copied, {"bytes": 17983993, "sha256": BUNDLE_SHA})):
        if path.exists():
            helper.file_identity(identity, path)
            path.unlink()
    delivery.rmdir()
    work.rmdir()
    report["passed"] = discovery_result(report)
    report["pending"] = ["Original owner/QA profile and operational tool admission remain closed.",
                         "Measured Windows verifier identities are observations, not an approved shared profile."]
    sdk = report["identity_discovery"]
    if not sdk["passed"]:
        report["pending"].append(sdk["reason"])
    if sdk["selection_review_pending"]:
        report["pending"].append("multiple_signtool_identities_require_independent_selection_review")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("supply-root", "controller-root", "output", "pwsh-path"):
        parser.add_argument("--" + name, required=True, type=Path)
    options = parser.parse_args()
    report = {"schema": "costflow.public_material_native_check.v1", "passed": False, **FLAGS,
              "source": {"workflow_sha": os.environ.get("CF_WORKFLOW_SHA"), "supply_commit": SUPPLY,
                         "controller_commit": CONTROLLER, "run_id": os.environ.get("GITHUB_RUN_ID"), "attempt": 1},
              "original_profile_sha256": PROFILE_SHA, "controlled_exception_is_platform_cancel": False}
    try:
        run(options, report)
    except Exception as error:
        code = getattr(error, "code", str(error))
        report["failure_code"] = code if re.fullmatch("[A-Z0-9_]{1,96}", code) else "PUBLIC_MATERIAL_REJECTED"
    owned_output = report.pop("_owned_output", False)
    raw = (json.dumps(report, sort_keys=True, indent=2) + "\n").encode()
    require(len(raw) <= 32768, "REPORT_SIZE")
    if owned_output and options.output.is_dir() and not (options.output / "summary.json").exists():
        with (options.output / "summary.json").open("xb") as stream:
            stream.write(raw)
    print(json.dumps({"passed": report["passed"], "failure_code": report.get("failure_code"), **FLAGS}))
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

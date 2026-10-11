"""Retained unsigned diagnostic; historical signing policy is evidence only."""
from __future__ import annotations

import argparse
import base64
import hashlib
import importlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path

DRIVER_ENABLED = True  # Immutable unsigned diagnostic source, never an input/environment switch.
CONTROLLER = "bab047bb00a6b48bd33ef30dedd9f13353af5796"
CONTROLLER_TREE = "2a7897da634054b494b5c64d67040396eb551072"
SUPPLY = "bbcbb30cf33f0b19efba64eb3623d8948dfb2273"
SUPPLY_TREE = "2f58307b3b0b05d12e3753eb86f630eca772de8a"
HISTORICAL_CONTROLLER = {"commit": "71a3d52c83fd0a7b42e6476c72949b80859b972e",
                         "tree": "26914ff1c82be4893ae3a3f84feacd29c1faea7e"}
REF = "refs/heads/prep/full-setup-retained-inputs-20261011"
PREFIX = "tools/public-supply/inno-6.4.0-666bbba8/"
BUNDLE = {"path": PREFIX + "public-tools.zip", "bytes": 17983993,
          "sha256": "5c8e195119d0a98004d392ecd2e88bce22a71528b057ea2fba1f4354c24ed662", "files": 104}
MANIFEST_SHA = "fe115e3f296450c748be76244d0a738e4ebcd8c4498d378ae2ed020092823bd0"
HELPER = "docs/signing-owner-approval/public-tool-delivery-order-20261011/stage_derived_owner_inputs.py"
HELPER_SHA = "2585e23eea3b5564f1761ae293afe162f2977640bebb4790b0497994556133c8"
PROFILE = "docs/signing-owner-approval/exact-disabled-install-20261010/owner-source-71a3d52c/profile.disabled.json"
PROFILE_SHA = "7e142c419e6539b5526dbfb4edcb50dbed26655678e8deac3ec42c1b383c7d23"
PROFILE_AUTHORITY = ("enabled", "signing_allowed", "key_handoff_approved", "package_assembly_approved",
                     "fixed_stage_approved", "windows_rehearsal_qualified", "temporary_root_approved", "promotion_allowed")
PRODUCT_NAME = "costflow-unsigned-package-38016567437-attempt1.zip"
RECEIPT_NAME = "costflow-unsigned-package-readback-38016567437-attempt1.zip"
PRODUCT = {"bytes": 209733641, "sha256": "aec8ddf17335a4ac609a41e9708226b229c2e62fb283c6bf0bec8388facca77a"}
RECEIPT = {"bytes": 1003, "sha256": "19578cb4721f5b53d2169d44b6d138296926b1221fc2bf128b604a24580bab84"}
PRODUCER = {"commit": "e1753a97b95ced195fe2ccb958d3cdc44ae0fe9d", "tree": "8ecb5d37db7643e8ae795536a4a84cde1944d805"}
PRODUCER_RUN = "38016567437"
CA = {"bytes": 1382, "sha256": "5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9"}
# Exact unsigned controller bytes, including every imported module and owned-launcher dependency.
SOURCE_PINS = {'costflow/__init__.py': {'bytes': 237,
                          'sha256': '93b7979db1cd3be54d4baa90b8329454cc40c85fd6da77c349cf73dea98331a7'},
 'costflow/services/__init__.py': {'bytes': 1,
                                   'sha256': '01ba4719c80b6fe911b091a7c05124b64eeece964e09c058ef8f9805daca546b'},
 'costflow/services/package_content.py': {'bytes': 6311,
                                          'sha256': 'c0a3659ad7f5a9c1211dca860d54a747587bfedb0467b067b975390c4d53775a'},
 'installer/CostFlow-Full-Setup.iss': {'bytes': 10206,
                                       'sha256': '4313c1a5680fe6c28a736734321c0efab175f3bf92131cc9f1cbae54cdef8d6d'},
 'scripts/build_full_setup.py': {'bytes': 11598,
                                 'sha256': '16b8fd7f2f8198b2bf34aa86ead43ef659fe8f4118257272918385739148fe35'},
 'scripts/cloud_dev.py': {'bytes': 112739,
                          'sha256': '3a66777ee4ac91a251f6d6ddcc7c2cb3cd25940a3bbf97f5f8c1abcd56b432f4'},
 'scripts/cloud_full_setup.py': {'bytes': 20133,
                                 'sha256': 'aff8e73076aa4e62259841cb74770d436378221f1e581b5e6878d018b86c606b'},
 'scripts/cloud_inno_compiler_lock.json': {'bytes': 16988,
                                           'sha256': 'c44e4bc9d2993bba84b68fede783b7f6e0a772df9a1811445b6af0f776e9776e'},
 'scripts/cloud_inno_extract_windows_lock.json': {'bytes': 4179,
                                                  'sha256': '5e5ce0cad603feade8b7a3d2eecd0a1fad0c39c24c6be99d66395932cd04f7b5'},
 'scripts/cloud_release_assets.py': {'bytes': 58487,
                                     'sha256': 'a45bd3b4a5d7009b09613d26308ab3499a9535b437169df39f6d5f96f0b3b599'},
 'scripts/cloud_unsigned_product.py': {'bytes': 84601,
                                       'sha256': '14ca7f4cd1f6887e96beff8e93ab6204b6f42fe7e46636b095cada7a5d412703'},
 'scripts/cloud_velopack_fixture.py': {'bytes': 65643,
                                       'sha256': '00ae39d8b02ec9fbccc7c0b3e82afbb2760370bf97f601e16a3365f97a1ebc28'},
 'scripts/cloud_wrapper_checkpoint.py': {'bytes': 42817,
                                         'sha256': '26e1757a084749884868f9f09893d6e20777c32dc0d85a25c49e7da20f7129ed'},
 'scripts/phase7s_pytest_lanes.py': {'bytes': 39881,
                                     'sha256': '282022633c32805cf633bb7b3e6ccda6ba7027aa74919fbcfe9a9f2276253c3d'},
 'scripts/public/costflow_ca.cer': {'bytes': 1382,
                                    'sha256': '5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9'},
 'scripts/read_inno_payload.py': {'bytes': 13164,
                                  'sha256': 'ca863d5df8c6dbae8b3dc6983ea9180a22bc80d8f06b5fde6e22bd6de75e0a2f'},
 'scripts/release_226_feed.py': {'bytes': 12004,
                                 'sha256': '8c1b8ee4d0d5bac7ad142ed400d721e7f2cbbc927b51ab1ba7886416e3bce0c1'},
 'scripts/release_signing_preflight.py': {'bytes': 82209,
                                          'sha256': 'c6962fa13d16cf3a159925cec13a27232269e3815360423476797bc6d4f6afce'},
 'velopack_poc/InstallCert.ps1': {'bytes': 2664,
                                  'sha256': '162af7974c774d68a3ba84f9e97ddd9a06bdbcadd5c643d075d6a942a5070ae9'}}
MODULE_PATHS = {
    "costflow": "costflow/__init__.py", "costflow.services": "costflow/services/__init__.py",
    "costflow.services.package_content": "costflow/services/package_content.py",
    **{"scripts." + name: "scripts/" + name + ".py" for name in (
        "cloud_unsigned_product", "cloud_full_setup", "cloud_wrapper_checkpoint", "read_inno_payload",
        "build_full_setup", "cloud_dev", "cloud_release_assets", "cloud_velopack_fixture",
        "release_226_feed", "release_signing_preflight", "phase7s_pytest_lanes")}}
FLAGS = dict(ready=False, enabled=False, execution_authorized=False, windows_qualified=False,
             consumer_qualified=False, signing_allowed=False, signing_performed=False, private_key_used=False,
             installer_executed=False, trust_store_changed=False, promotion_allowed=False,
             full_signing_chain_qualified=False, authenticated_api_provenance_verified=False,
             original_profile_rewritten=False, platform_cancellation_proved=False)


class WiringError(ValueError):
    pass


def require(value, code):
    if not value:
        raise WiringError("RETAINED_CARRIER_" + code)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def ordinary(path):
    require(path.is_absolute() and ".." not in path.parts and path.is_file()
            and stat.S_ISREG(path.stat().st_mode) and path.stat().st_nlink == 1 and not any(p.is_symlink() or p.is_junction()
            for p in (path, *path.parents)), "INPUT_PATH")


def pinned(path, pin):
    ordinary(path)
    require(path.stat().st_size == pin["bytes"], "INPUT_SIZE")
    raw = path.read_bytes()
    require(len(raw) == pin["bytes"] and digest(raw) == pin["sha256"], "INPUT_HASH")
    return raw


def source(root, commit, tree):
    require(root.is_absolute() and root.is_dir() and ".." not in root.parts
            and not any(p.is_symlink() or p.is_junction() for p in (root, *root.parents)), "SOURCE_PATH")
    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "PATH", "COMSPEC", "TEMP", "TMP") if key in os.environ}
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], env=env, timeout=10).decode().strip()
    require(git("rev-parse", "HEAD") == commit and git("rev-parse", "HEAD^{tree}") == tree, "SOURCE")
    require(not git("status", "--porcelain", "--untracked-files=all"), "SOURCE_DIRTY")


def verify_controller(root):
    for name, pin in SOURCE_PINS.items():
        pinned(root / name, pin)


def imported_controller(root):
    verify_controller(root)
    sys.path.insert(0, str(root))
    modules = {name: importlib.import_module(name) for name in MODULE_PATHS}
    # Cached modules or a different scripts namespace must fail, not silently shadow the checkout.
    for name, module in modules.items():
        require(Path(module.__file__).absolute() == root / MODULE_PATHS[name], "IMPORTED_ROOT")
        if hasattr(module, "ROOT"):
            require(module.ROOT == root, "IMPORTED_ROOT")
    scripts = importlib.import_module("scripts")
    require(set(scripts.__path__) == {str(root / "scripts")}, "IMPORTED_NAMESPACE")
    product, full, wrapper, inno, builder, gate = (modules["scripts." + name] for name in (
        "cloud_unsigned_product", "cloud_full_setup", "cloud_wrapper_checkpoint", "read_inno_payload", "build_full_setup", "release_signing_preflight"))
    require(product.full_builder is builder and full.builder is builder and full.wrapper is wrapper
            and full.inno is inno and inno.signing is gate and wrapper.gate is gate and product.signing is gate,
            "IMPORTED_OBJECT")
    verify_controller(root)
    return product, wrapper


def measurement(helper, controller):
    # Only current public lock hashes/CA feed the unchanged materialization helper.
    # No signer policy code binding, owner admission or operational-tools call.
    root = Path(helper.PUBLIC_TOOL_ROOT)
    extractor = helper.decode((controller / "scripts/cloud_inno_extract_windows_lock.json").read_bytes())
    code = {name: SOURCE_PINS[name]["sha256"] for name in (
        "scripts/cloud_inno_compiler_lock.json", "scripts/cloud_inno_extract_windows_lock.json")}
    value = {"schema": "costflow.retained_unsigned_public_measurement.v1",
             **{flag: False for flag in PROFILE_AUTHORITY}, "implementation": {"code": code},
             "signer": {"root_sha256": CA["sha256"]},
             "assembly": {"compiler_root": str(root / "compiler"),
                          "extractor": {"path": str(root / "extractor/innoextract.exe"), **extractor["binary"]},
                          "ca": {"path": str(root / "ca/costflow_ca.cer"), **CA}}}
    raw = json.dumps(value, sort_keys=True).encode()
    return value, base64.b64encode(raw).decode(), digest(raw)


def receipt(path, expected_sha, product):
    require(expected_sha == RECEIPT["sha256"], "RECEIPT_BINDING")
    before = pinned(path, RECEIPT)
    with zipfile.ZipFile(path) as archive:
        require(len(archive.infolist()) == 1 and archive.namelist() == ["artifact-readback.json"], "RECEIPT_MEMBERS")
        row = archive.infolist()[0]
        require(not row.flag_bits & 1 and not row.is_dir() and row.file_size <= 32768, "RECEIPT_CAP")
        value = json.loads(archive.read(row), object_pairs_hook=unique_pairs)
    require(value.get("schema") == "costflow.unsigned_artifact_terminal.v1" and value.get("passed") is True
            and value.get("source") == PRODUCER and type(value.get("artifact_id")) is int and value["artifact_id"] > 0
            and value.get("artifact_sha256") == PRODUCT["sha256"], "RECEIPT_ORIGIN")
    read = value.get("readback", {})
    require(read.get("schema") == "costflow.actual_artifact_readback.v1" and read.get("passed") is True
            and read.get("source") == PRODUCER and read.get("run_id") == PRODUCER_RUN
            and read.get("artifact") == PRODUCT and read.get("outer_zip_crc_and_all_members_read") is True
            and read.get("cleanup", {}).get("complete") is True, "RECEIPT_READBACK")
    inner = read.get("inner", {})
    require(inner.get("schema") == "costflow.retained_unsigned_readback.v1" and inner.get("passed") is True
            and inner.get("source") == PRODUCER and inner.get("all_transport_members_reopened") is True
            and inner.get("all_full_members_reopened") is True, "RECEIPT_INNER")
    require(value.get("commands") and all(row.get("tree_cleanup_complete") is True and row.get("exit_code") == 0
            and row.get("timed_out") is False and row.get("cancel_requests") == 0 for row in value["commands"]), "RECEIPT_CLEANUP")
    require(all(part.get(flag) is False for part in (value, read, inner) for flag in product.FALSE_FLAGS), "RECEIPT_AUTHORITY")
    require(path.read_bytes() == before, "RECEIPT_DRIFT")
    return {"bytes": len(before), "sha256": expected_sha}


def unique_pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, "DUPLICATE_JSON")
        result[key] = value
    return result


def authority():
    require(DRIVER_ENABLED is True, "DISABLED")
    require(sys.platform == "win32" and os.name == "nt" and sys.version.split()[0] == "3.13.7"
            and sys.flags.isolated and sys.dont_write_bytecode, "HOST")
    expected = {"GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64",
                "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_REPOSITORY": "justintanghx/CostFlow",
                "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx",
                "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": REF,
                "CF_CONFIRM_RETAINED_CONSTRUCTION": "true", "CF_ZERO_INCREMENTAL_SPEND": "true"}
    require(all(os.environ.get(key) == value for key, value in expected.items()), "AUTHORITY")
    require(os.environ.get("GITHUB_SHA") == os.environ.get("CF_WORKFLOW_SHA")
            and re.fullmatch("[0-9a-f]{40}", os.environ.get("CF_WORKFLOW_SHA", ""))
            and re.fullmatch("[0-9a-f]{40}", os.environ.get("CF_WORKFLOW_TREE", "")), "WORKFLOW_SOURCE")
    stamp = datetime.fromisoformat(os.environ["CF_BUDGET_REVIEWED_AT"].replace("Z", "+00:00"))
    require(stamp.tzinfo is not None and stamp.utcoffset().total_seconds() == 0
            and 0 <= (datetime.now(UTC) - stamp).total_seconds() <= 3600, "BUDGET_AGE")
    require(re.fullmatch("[0-9a-f]{64}", os.environ.get("CF_ZERO_SPEND_SHA256", ""))
            and re.fullmatch("[0-9]+", os.environ.get("CF_INCLUDED_MINUTES", ""))
            and 20 <= int(os.environ["CF_INCLUDED_MINUTES"]) <= 100000
            and re.fullmatch("[0-9]+", os.environ.get("CF_INCLUDED_ARTIFACT_BYTES", ""))
            and 2097152 <= int(os.environ["CF_INCLUDED_ARTIFACT_BYTES"]) <= 2**60, "BUDGET")
    end = datetime.fromisoformat(os.environ["CF_DIAGNOSTIC_DEADLINE"].replace("Z", "+00:00"))
    remaining = (end - datetime.now(UTC)).total_seconds()
    require(end.tzinfo is not None and end.utcoffset().total_seconds() == 0 and 60 <= remaining <= 390, "DEADLINE")
    # Keep 30s of the existing 390s envelope for literal cleanup; 90s remains for summary/post.
    return time.monotonic() + remaining - 30, time.monotonic() + remaining


def construct(product, outer, output, value, deadline):
    return product.construct_retained_full_setup(outer, output, PRODUCER, PRODUCER_RUN, PRODUCT["sha256"],
        Path(value["assembly"]["ca"]["path"]), Path(value["assembly"]["compiler_root"]),
        Path(value["assembly"]["extractor"]["path"]), deadline=deadline)


def run(options, report):
    deadline, cleanup_deadline = authority()  # Host/source/budget admission precedes reads or directory creation.
    control = Path(__file__).absolute().parents[2]
    source(control, os.environ["CF_WORKFLOW_SHA"], os.environ["CF_WORKFLOW_TREE"])
    ordinary(Path(__file__).absolute())
    require(digest(Path(__file__).read_bytes()) == os.environ.get("CF_DIAGNOSTIC_SCRIPT_SHA256"), "DRIVER_HASH")
    source(options.controller_root, CONTROLLER, CONTROLLER_TREE)
    source(options.supply_root, SUPPLY, SUPPLY_TREE)
    product, wrapper = imported_controller(options.controller_root)
    require(product.FULL_CONSTRUCTION_ENABLED is True, "ADAPTER_DISABLED")
    require(wrapper.process_identity_preflight() == "7.2.2", "PROCESS_IDENTITY_VERSION")
    supply = options.supply_root
    helper_path = supply / HELPER
    ordinary(helper_path)
    require(digest(helper_path.read_bytes()) == HELPER_SHA, "HELPER_HASH")
    spec = importlib.util.spec_from_file_location("accepted_public_supplier", helper_path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    original_raw = pinned(supply / PROFILE, {"bytes": 6821, "sha256": PROFILE_SHA})
    original = helper.decode(original_raw)
    require(all(original.get(flag) is False for flag in PROFILE_AUTHORITY), "HISTORICAL_PROFILE_AUTHORITY")
    manifest_path = supply / PREFIX / "manifest.json"
    ordinary(manifest_path)
    require(digest(manifest_path.read_bytes()) == MANIFEST_SHA, "MANIFEST_HASH")
    manifest = helper.decode(manifest_path.read_bytes())
    require(manifest["bundle"] == BUNDLE and manifest["controller_source"] == HISTORICAL_CONTROLLER, "SUPPLY_MANIFEST")
    for row in manifest["locks"]:
        require(SOURCE_PINS[row["path"]]["sha256"] == row["sha256"], "CURRENT_TOOL_LOCK")
    temp = Path(os.environ["RUNNER_TEMP"])
    require(temp.is_absolute() and temp.is_dir() and not any(p.is_symlink() or p.is_junction()
            for p in (temp, *temp.parents)), "TEMP_PATH")
    reserve = 4 * product.LIMITS["package_total_bytes"] + 4 * PRODUCT["bytes"] + 2 * BUNDLE["bytes"]
    require(shutil.disk_usage(temp).free >= reserve, "EPHEMERAL_DISK_RESERVE")
    report["ephemeral_disk_reservation_bytes"] = reserve
    originals = temp / "costflow-retained-originals"
    outer, peer = originals / PRODUCT_NAME, originals / RECEIPT_NAME
    ordinary(outer)
    require(outer.stat().st_size == PRODUCT["bytes"] and product.file_identity(outer) == PRODUCT, "PRODUCT_IDENTITY")
    peer_pin = receipt(peer, os.environ.get("CF_ORIGINAL_RECEIPT_SHA256"), product)
    output = options.output
    require(output == temp / "costflow-retained-full-setup-check" and not output.exists()
            and not any(p.is_symlink() or p.is_junction() for p in (output, *output.parents))
            and all(not output.is_relative_to(root) for root in (control, supply, options.controller_root)), "OUTPUT")
    output.mkdir(mode=0o700)
    work = output / "work"
    work.mkdir(mode=0o700)
    report.update(source={"workflow_sha": os.environ["CF_WORKFLOW_SHA"], "workflow_tree": os.environ["CF_WORKFLOW_TREE"],
                         "run_id": os.environ["GITHUB_RUN_ID"], "attempt": 1,
                         "controller_commit": CONTROLLER, "controller_tree": CONTROLLER_TREE,
                         "supply_commit": SUPPLY, "supply_tree": SUPPLY_TREE},
                  original_artifact=PRODUCT, original_receipt=peer_pin,
                  producer_source=PRODUCER, producer_run_id=PRODUCER_RUN,
                  original_profile_sha256=PROFILE_SHA,
                  imported_wrapper_sha256=SOURCE_PINS["scripts/cloud_wrapper_checkpoint.py"]["sha256"])
    value, encoded, measurement_sha = measurement(helper, options.controller_root)
    construction = work / "construction"
    try:
        delivery = work / "delivery"
        delivery.mkdir()
        copied = delivery / "public-tools.zip"
        copied.write_bytes(pinned(supply / BUNDLE["path"], BUNDLE))
        public_supply = {"FROZEN_PUBLIC_TOOL_ROOT": helper.PUBLIC_TOOL_ROOT, "PUBLIC_TOOL_BUNDLE_PATH": str(copied),
                         "FROZEN_PUBLIC_TOOL_BUNDLE_SHA256": BUNDLE["sha256"], "FROZEN_PUBLIC_TOOL_BUNDLE_BYTES": str(BUNDLE["bytes"])}
        helper.public_inputs(encoded, measurement_sha, str(work), options.controller_root, options.controller_root, public_supply)
        report["construction"] = construct(product, outer, construction, value, deadline)
        require(report["construction"]["passed"] is True, "CONSTRUCTION_RESULT")
        report["checks_passed"] = True
    except BaseException as error:
        report["failure_code"] = str(error) if isinstance(error, WiringError) else product.failure_code(error)
    finally:
        try:
            if construction.exists():
                detail = construction / "construction.json"
                ordinary(detail)
                require(detail.stat().st_size <= 32768, "CONSTRUCTION_REPORT_CAP")
                observed = json.loads(detail.read_bytes(), object_pairs_hook=unique_pairs)
                report["construction"] = observed
                require("cleanup_failure_code" not in observed
                        and all(row.get("tree_cleanup_complete") is True for row in observed["processes"]), "PROCESS_CLEANUP")
            require(time.monotonic() < cleanup_deadline, "CLEANUP_TIMEOUT")
            verify_controller(options.controller_root)
            helper.cleanup_inputs(encoded, measurement_sha, str(work), options.controller_root, helper.PUBLIC_TOOL_ROOT)
            require(not Path(helper.PUBLIC_TOOL_ROOT).exists() and not (work / "costflow-derived-public-owned.json").exists(), "PUBLIC_CLEANUP")
            product.diagnostic_cleanup(work, cleanup_deadline, report)
            require(product.file_identity(outer) == PRODUCT and peer.read_bytes() == pinned(peer, peer_pin), "ORIGINAL_DRIFT")
            pinned(supply / PROFILE, {"bytes": 6821, "sha256": PROFILE_SHA})
            source(options.controller_root, CONTROLLER, CONTROLLER_TREE)
            source(supply, SUPPLY, SUPPLY_TREE)
            source(control, os.environ["CF_WORKFLOW_SHA"], os.environ["CF_WORKFLOW_TREE"])
        except BaseException as error:
            report["cleanup_failure_code"] = str(error) if isinstance(error, WiringError) else product.failure_code(error)
        report["passed"] = report.get("checks_passed") is True and report.get("cleanup", {}).get("complete") is True and "cleanup_failure_code" not in report
        raw = (json.dumps(report, sort_keys=True) + "\n").encode()
        require(len(raw) <= 32768, "SUMMARY_CAP")
        (output / "summary.json").write_bytes(raw)
    require(report["passed"], "RESULT")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--supply-root", type=Path, required=True)
    parser.add_argument("--controller-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    options = parser.parse_args()
    report = {"schema": "costflow.retained_unsigned_native_carrier.v1", "passed": False, **FLAGS}
    try:
        run(options, report)
        return 0
    except BaseException as error:
        print(json.dumps({"passed": False, "reason_code": str(error) if isinstance(error, WiringError) else "RETAINED_CARRIER_OPERATION", **FLAGS}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

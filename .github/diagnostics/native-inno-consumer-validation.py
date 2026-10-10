"""Disabled native-only fixed-public consumer check using existing owned primitives."""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib
import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INPUTS = ".github/diagnostics/inno-consumer-validation.inputs.json"
BRANCH = "refs/heads/prep/inno-consumer-combined-20261010"
OUTPUT = "costflow-native-inno-consumer-check"
REQUIRED_MODULES = (
    "costflow", "costflow.services", "costflow.services.package_content",
    "scripts.cloud_dev", "scripts.cloud_release_assets", "scripts.cloud_velopack_fixture",
    "scripts.cloud_wrapper_checkpoint", "scripts.read_inno_payload",
    "scripts.release_226_feed", "scripts.release_signing_preflight", "scripts.phase7s_pytest_lanes",
)
FLAGS = dict(ready=False, signing_allowed=False, signing_performed=False, private_key_used=False,
             installer_executed=False, trust_store_changed=False, full_setup_qualified=False,
             signature_verified=False, promotion_allowed=False, costflow_install_upgrade_qualified=False,
             standalone_cli_qualified=False, production_lock_admission_qualified=False,
             shared_extraction_body_qualified=False)


def require(condition, code):
    if not condition:
        raise ValueError("NATIVE_INNO_CONSUMER_" + code)


def ordinary(path):
    require(path.is_file() and path.stat().st_nlink == 1
            and all(not p.is_symlink() and not p.is_junction() for p in (path, *path.parents)), "SOURCE_PATH")


def identity(path):
    ordinary(path)
    return {"bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def cached_roots():
    # Reject cached alternate-root modules even when their bytes are identical.
    for name, module in tuple(sys.modules.items()):
        if name == "scripts" or name.startswith("scripts.") or name == "costflow" or name.startswith("costflow."):
            if getattr(module, "__file__", None):
                path = Path(module.__file__).absolute()
                require(path.is_relative_to(ROOT), "CACHED_MODULE_ROOT")
            if hasattr(module, "__path__"):
                require(all(Path(p).absolute() == ROOT / name.replace(".", "/")
                            for p in module.__path__), "CACHED_NAMESPACE_ROOT")


def read_inputs():
    path = ROOT / INPUTS
    ordinary(path)
    raw = path.read_bytes()
    require(0 < len(raw) <= 32768 and hashlib.sha256(raw).hexdigest() == os.environ["CF_INPUTS_SHA256"],
            "INPUTS_HASH")
    value = json.loads(raw)
    require(value["schema"] == "costflow.native_inno_consumer_inputs.v1"
            and value["ready"] is value["signing_allowed"] is value["outer_included"] is False,
            "INPUTS_SCOPE")
    require({row["module"] for row in value["modules"]} == set(REQUIRED_MODULES), "IMPORT_COVERAGE")
    for row in value["files"]:
        relative = Path(row["path"])
        require(not relative.is_absolute() and ".." not in relative.parts, "SOURCE_MEMBER")
        require(identity(ROOT / relative) == {key: row[key] for key in ("bytes", "sha256")}, "SOURCE_BYTES")
    return value


def load_file(name, relative):
    path = ROOT / relative
    ordinary(path)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_control():
    cached_roots()
    pins = read_inputs()
    sys.path.insert(0, str(ROOT))
    for name in REQUIRED_MODULES:
        importlib.import_module(name)
    cached_roots()
    phase = load_file("native_inno_consumer_phase", ".github/diagnostics/native-inno-consumer-readback.py")
    base = load_file("fixed_native_inno_helpers", ".github/diagnostics/native-inno-tool-qualification-base.py")
    phase.source_bytes()
    return pins, phase, base


def native_host():
    require(sys.platform == "win32" and os.name == "nt" and sys.flags.isolated == 1
            and sys.version.split()[0] == "3.13.7", "HOST")
    require(ROOT == Path(os.environ["GITHUB_WORKSPACE"]) / "control", "CONTROL_ROOT")
    require(all(os.environ.get(k) == v for k, v in {
        "GITHUB_ACTIONS": "true", "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64",
        "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_REPOSITORY": "justintanghx/CostFlow",
        "GITHUB_ACTOR": "justintanghx", "GITHUB_TRIGGERING_ACTOR": "justintanghx",
        "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_REF": BRANCH, "CF_CONFIRM_CONSUMER_CHECK": "true"}.items()), "AUTHORITY")
    require(re.fullmatch("[0-9a-f]{40}", os.environ.get("GITHUB_SHA", ""))
            and os.environ["GITHUB_SHA"] == os.environ.get("CF_WORKFLOW_SHA"), "SOURCE")


def tool_distribution(pins, inno):
    tool_root = Path(os.environ["GITHUB_WORKSPACE"]) / "fixed-tools"
    root = tool_root / ".github/diagnostics/inno-tool-candidate-20261009"
    require(inno.extracted_inventory(root) == inno.known_inventory(pins["tool_members"]), "TOOL_DISTRIBUTION")
    return root / "innoextract.exe", tool_root


def deadline_window(finish, started, now):
    require(finish.tzinfo is not None and finish.utcoffset().total_seconds() == 0, "DEADLINE_FORMAT")
    remaining = (finish - now).total_seconds()
    require(90 <= remaining <= 390, "REMAINING_BUDGET")
    diagnostic_end = started + min(300, remaining)
    return diagnostic_end - 60, diagnostic_end


def final_pass(report):
    report["passed"] = (report.get("checks_passed") is True and report["cleanup"]["complete"] is True
                        and report["cleanup"].get("within_window") is True)
    report["native_consumer_qualified"] = (
        report["passed"] and sys.platform == "win32" and os.name == "nt")
    report["shared_extraction_body_qualified"] = report["native_consumer_qualified"]
    return report["passed"]


def qualify(output):
    native_host()
    pins, phase, base = load_control()
    base.budget_review(os.environ)
    from scripts import cloud_dev
    from scripts import cloud_wrapper_checkpoint as wrapper
    from scripts import read_inno_payload as inno
    from scripts.cloud_velopack_fixture import child_environment
    tool, tool_root = tool_distribution(pins, inno)
    require(output == Path(os.environ["RUNNER_TEMP"]) / OUTPUT, "OUTPUT_PATH")
    output = cloud_dev.fresh_output(str(output))
    work = output / "owned"
    work.mkdir()
    started = time.monotonic()
    diagnostic_end = started + 300
    report = {"schema": "costflow.native_inno_consumer_validation.v1", "passed": False,
              "native_consumer_qualified": False, "checks_passed": False, "stage": "source",
              "cleanup": {"complete": False}, "commands": [], "outer_included": False,
              "qualification_scope": "fixed_public_shared_extraction_body",
              "source": {"commit": os.environ["GITHUB_SHA"], "workflow_sha": os.environ["CF_WORKFLOW_SHA"],
                         "run_id": os.environ["GITHUB_RUN_ID"], "attempt": 1, "ref": BRANCH},
              "consumer_origin": phase.ORIGIN,
              "tool_source": {"commit": pins["tool_commit"], "tree": pins["tool_tree"]}, **FLAGS}
    owned = {"official-innosetup-6.4.0.exe"}
    approved_readback = json.loads((ROOT / pins["readback_path"]).read_text())
    expected = inno.known_inventory(approved_readback["payload_members"])
    owned.update("extract-a/" + name for name in expected)
    installer = work / "official-innosetup-6.4.0.exe"

    def recheck():
        require(read_inputs() == pins, "FINAL_INPUTS")
        phase.source_bytes()
        selected, _ = tool_distribution(pins, inno)
        require(selected == tool, "FINAL_TOOL")
        if installer.exists():
            require(identity(installer) == inno.DIAGNOSTIC_INSTALLER, "APPROVED_INSTALLER")

    try:
        finish = datetime.datetime.fromisoformat(os.environ["CF_DIAGNOSTIC_DEADLINE"])
        operation_end, diagnostic_end = deadline_window(finish, started, datetime.datetime.now(datetime.UTC))
        report["budget"] = {"operation_window_max_seconds": 240, "cleanup_reserve_seconds": 60,
                            "diagnostic_window_max_seconds": 300, "job_hard_seconds": 600,
                            "owner_evidence_sha256": os.environ["CF_ZERO_SPEND_SHA256"],
                            "report_cap_bytes": 32768, "retention_days": 1}
        worker_finish = datetime.datetime.now(datetime.UTC) + datetime.timedelta(
            seconds=max(0, operation_end - time.monotonic()))
        worker_deadline = worker_finish.isoformat()

        def run(label, args):
            recheck()
            timeout_seconds = wrapper.budget(operation_end, 60)
            log = work / (label + ".txt")
            owned.add(log.name)
            observation = {"role": label, "exit_code": None, "tree_cleanup_complete": False}
            report["commands"].append(observation)
            with log.open("xb") as stream:
                env = child_environment(os.environ)
                if label == "official-download":
                    public = ("GITHUB_ACTIONS", "RUNNER_OS", "RUNNER_ARCH", "RUNNER_ENVIRONMENT",
                              "GITHUB_REPOSITORY", "GITHUB_ACTOR", "GITHUB_TRIGGERING_ACTOR",
                              "GITHUB_EVENT_NAME", "GITHUB_RUN_ATTEMPT", "GITHUB_REF", "GITHUB_SHA",
                              "GITHUB_RUN_ID", "GITHUB_WORKSPACE", "RUNNER_TEMP", "CF_WORKFLOW_SHA",
                              "CF_CONFIRM_CONSUMER_CHECK", "CF_ZERO_INCREMENTAL_SPEND",
                              "CF_ZERO_SPEND_SHA256", "CF_BUDGET_REVIEWED_AT", "CF_INCLUDED_MINUTES",
                              "CF_INCLUDED_ARTIFACT_BYTES", "CF_INPUTS_SHA256")
                    env.update({key: os.environ[key] for key in public})
                    env["CF_WORK_DEADLINE"] = worker_deadline
                observation["exit_code"] = wrapper.owned_command(
                    args, work, env, stream, timeout_seconds, diagnostics=observation)
            require(log.stat().st_size <= inno.MAX_LOG, "LOG_CAP")
            require(observation["exit_code"] == 0 and observation["tree_cleanup_complete"] is True, "COMMAND")
            wrapper.budget(operation_end)
            recheck()
            return log.read_bytes().decode("utf-8", errors="strict")

        require(run("source-commit", ["git", "-C", str(ROOT), "rev-parse", "HEAD"]).strip()
                == os.environ["GITHUB_SHA"], "SOURCE_COMMIT")
        report["source"]["tree"] = run("source-tree", ["git", "-C", str(ROOT), "rev-parse", "HEAD^{tree}"]).strip()
        require(not run("source-clean", ["git", "-C", str(ROOT), "status", "--porcelain",
                                       "--untracked-files=all"]).strip(), "SOURCE_DIRTY")
        require(run("tool-commit", ["git", "-C", str(tool_root), "rev-parse", "HEAD"]).strip()
                == pins["tool_commit"], "TOOL_COMMIT")
        require(run("tool-tree", ["git", "-C", str(tool_root), "rev-parse", "HEAD^{tree}"]).strip()
                == pins["tool_tree"], "TOOL_TREE")
        require(not run("tool-clean", ["git", "-C", str(tool_root), "status", "--porcelain",
                                     "--untracked-files=all"]).strip(), "TOOL_SOURCE_DIRTY")
        report["stage"] = "official-download"
        run("official-download", [sys.executable, "-I", "-B", str(Path(__file__).absolute()),
                                  "--download-official", str(installer)])
        # Fixed approved pin is established before entering the consumer phase.
        require(identity(installer) == inno.DIAGNOSTIC_INSTALLER, "APPROVED_INSTALLER")
        report["stage"] = "consumer-readback"
        lock = json.loads((ROOT / "scripts/cloud_inno_extract_windows_lock.json").read_text())
        intake = next(row for row in pins["files"] if row["path"] == inno.DIAGNOSTIC_INTAKE)
        report["consumer"] = phase.readback(tool, lock, installer, expected, work / "extract-a",
            run=run, label="extract-a", installer_pin=inno.DIAGNOSTIC_INSTALLER,
            diagnostic_intake_sha256=intake["sha256"])
        base.exact_inventory(work / "extract-a", expected)
        base.exact_inventory(work / "extract-a/app", inno.known_inventory(approved_readback["compiler_members"]))
        report["stage"] = "final-readbacks"
        recheck()
        require(not run("final-source-clean", ["git", "-C", str(ROOT), "status", "--porcelain",
                                             "--untracked-files=all"]).strip(), "FINAL_SOURCE_DIRTY")
        require(not run("final-tool-clean", ["git", "-C", str(tool_root), "status", "--porcelain",
                                           "--untracked-files=all"]).strip(), "FINAL_TOOL_SOURCE_DIRTY")
        base.exact_inventory(work / "extract-a", expected)
        recheck()
        report["checks_passed"] = True
    except Exception as error:
        report["failed_stage"] = report["stage"]
        report.update(base.failure(error))
    finally:
        report["stage"] = "cleanup"
        try:
            require(all(row["tree_cleanup_complete"] is True for row in report["commands"]), "PROCESS_CLEANUP")
            base.cleanup(work, owned, report)
            report["cleanup"]["within_window"] = time.monotonic() <= diagnostic_end
        except Exception as error:
            report["cleanup"].update(base.failure(error))
        final_pass(report)
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        require(len(json.dumps(report).encode()) <= 32768, "REPORT_CAP")
        wrapper.write_json(output / "summary.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--download-official", type=Path)
    args = parser.parse_args()
    if args.download_official:
        native_host()
        pins, phase, base = load_control()
        base.budget_review(os.environ)
        from scripts import cloud_wrapper_checkpoint as wrapper
        from scripts import read_inno_payload as inno
        tool_distribution(pins, inno)
        expected = Path(os.environ["RUNNER_TEMP"]) / OUTPUT / "owned/official-innosetup-6.4.0.exe"
        require(args.download_official == expected and not expected.exists()
                and all(not p.is_symlink() and not p.is_junction() for p in (expected, *expected.parents)),
                "DOWNLOAD_PATH")
        finish = datetime.datetime.fromisoformat(os.environ["CF_WORK_DEADLINE"])
        require(finish.tzinfo is not None and finish.utcoffset().total_seconds() == 0, "WORK_DEADLINE")
        deadline = time.monotonic() + min(60, (finish - datetime.datetime.now(datetime.UTC)).total_seconds())
        wrapper.budget(deadline)
        base.download(expected, deadline)
        phase.source_bytes()
        require(read_inputs() == pins, "FINAL_INPUTS")
        return 0
    report = qualify(args.output)
    print(json.dumps({"passed": report["passed"], "cleanup_complete": report["cleanup"]["complete"],
                      "native_consumer_qualified": report["native_consumer_qualified"]}))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        print(json.dumps({"passed": False, "failure_code": "NATIVE_INNO_CONSUMER_REJECTED", **FLAGS}))
        raise SystemExit(1) from None

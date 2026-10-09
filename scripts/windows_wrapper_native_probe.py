"""Manual inert Windows prerequisite only; default plan allocates no runner.

No vpk, PE execution, signing/verifier calls, keys, certificates, trust stores,
installation, production access or full-CI qualification. Native execution needs
separate immutable-source, included-budget and first-attempt hosted approval.
"""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import re
import runpy
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import cloud_dev  # noqa: E402
from scripts.pytest_file_checkpoint_plugin import write_progress  # noqa: E402

CONFIRM = "RUN ONE INERT WINDOWS WRAPPER PREREQUISITE"
BRANCH = "refs/heads/prep/windows-native-prerequisite-20261009"
WORKFLOW = "justintanghx/CostFlow/.github/workflows/native-minimum-diagnostic.yml@" + BRANCH
TEST_FILE = ROOT / "tests/native_windows_wrapper_prerequisite.py"
CAP = 16 * 1024


def require(ok, code):
    if not ok:
        raise ValueError(code)


def prepare_lock(output):
    cloud_dev.check_python()
    cloud_dev.check_locks()
    rows = re.findall(r"(?m)^psutil==[^\n]*(?:\n[ \t]+[^\n]*)*", cloud_dev.LOCK.read_text())
    require(len(rows) == 1 and rows[0].startswith("psutil==7.2.2 ") and "--hash=sha256:" in rows[0], "locked-psutil-required")
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(rows[0] + "\n")


def source_check(commit, tree):
    require(all(re.fullmatch(r"[0-9a-f]{40}", value) for value in (commit, tree)), "exact-source-required")
    observed = []
    for args, expected in ((["rev-parse", "HEAD"], commit), (["rev-parse", "HEAD^{tree}"], tree),
                           (["status", "--porcelain", "--untracked-files=all"], "")):
        result = subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=ROOT,
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=5, check=False)
        require(result.returncode == 0 and len(result.stdout) <= 65536 and result.stdout.strip() == expected,
                "source-binding-rejected")
        observed.append(result.stdout.strip())
    return {"commit": observed[0], "tree": observed[1], "clean": not observed[2]}


def run(commit, tree, output, confirm, included_budget):
    require(sys.platform == "win32" and os.environ.get("RUNNER_OS") == "Windows"
            and os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == "justintanghx/CostFlow"
            and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1"
            and os.environ.get("GITHUB_REF") == BRANCH
            and os.environ.get("GITHUB_SHA") == commit and os.environ.get("GITHUB_WORKFLOW_SHA") == commit
            and os.environ.get("GITHUB_WORKFLOW_REF") == WORKFLOW and os.environ.get("RUNNER_ARCH") == "X64"
            and re.fullmatch(r"[1-9][0-9]{0,19}", os.environ.get("GITHUB_RUN_ID", "")), "first-attempt-hosted-source-required")
    require(confirm == CONFIRM and included_budget, "separate-included-budget-and-run-approval-required")
    cloud_dev.check_python()
    cloud_dev.check_locks()
    require(importlib.metadata.version("psutil") == "7.2.2", "locked-psutil-required")
    source = source_check(commit, tree)
    require(output.is_absolute() and ".." not in output.parts and not output.is_relative_to(ROOT)
            and not any(path.is_symlink() or path.is_junction() for path in (output, *output.parents)), "new-external-output-required")
    output.mkdir()
    work = output / "private-work"
    work.mkdir()
    module = runpy.run_path(str(TEST_FILE))
    cases, cls = module["CASES"], module["NativePrerequisite"]
    cls.root, cls.deadline = work, time.monotonic() + 120
    identity_keys = ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_WORKFLOW_REF", "GITHUB_WORKFLOW_SHA",
                     "GITHUB_REPOSITORY", "GITHUB_REF", "GITHUB_SHA", "RUNNER_OS", "RUNNER_ARCH", "RUNNER_ENVIRONMENT")
    record = {"source": source, "source_rechecked_after": False, "status": "running", "cases": [],
              "run_identity": {key.lower().removeprefix("github_"): os.environ[key] for key in identity_keys},
              "test_budget": {"seconds": 120, "mode": "cooperative", "overrun": False},
              "runtime": {"python": sys.version.split()[0], "psutil": importlib.metadata.version("psutil")},
              "native_prerequisite_verified": False,
              "atomic_publication_verified": False, "job_object_tree_cleanup_verified": False,
              "real_signing_qualified": False, "vpk_callback_qualified": False,
              "full_setup_qualified": False, "full_ci_qualified": False, "production_qualified": False}
    report = output / "safe-summary.json"
    def publish():
        require(len(json.dumps(record).encode()) <= CAP, "safe-report-cap")
        write_progress(report, record)
    class Result(unittest.TestResult):
        def startTest(self, test):
            super().startTest(test)
            self.started = time.monotonic()
            record["cases"].append({"case": test._testMethodName, "status": "running", "seconds": 0, "failure_code": None})
            publish()
        def stopTest(self, test):
            record["cases"][-1]["seconds"] = round(time.monotonic() - self.started, 3)
            super().stopTest(test)
            publish()
        def addSuccess(self, test):
            super().addSuccess(test)
            record["cases"][-1]["status"] = "passed"
        def addError(self, test, error):
            super().addError(test, error)
            record["cases"][-1]["status"] = "failed"
            code = getattr(error[1], "code", None)
            record["cases"][-1]["failure_code"] = code if type(code) is str and re.fullmatch(r"WRAPPER_[A-Z_]+", code) else "case-assertion-or-runtime-failed"
        addFailure = addError
        def addSkip(self, test, reason):
            super().addSkip(test, reason)
            record["cases"][-1]["status"] = "skipped"
            record["cases"][-1]["failure_code"] = "unexpected-native-skip"
    publish()
    try:
        result = Result()
        for name in cases:
            require(time.monotonic() < cls.deadline, "test-work-deadline")
            cls(name).run(result)
            require(time.monotonic() < cls.deadline, "test-work-deadline")
        require(source_check(commit, tree) == source, "source-binding-changed")
        record["source_rechecked_after"] = True
        passed = result.testsRun == len(cases) and result.wasSuccessful() and not result.skipped
        require(passed and [row["case"] for row in record["cases"]] == list(cases), "exact-native-cases-required")
        require(time.monotonic() < cls.deadline, "test-work-deadline")
        record.update(status="passed", native_prerequisite_verified=True,
                      atomic_publication_verified=True, job_object_tree_cleanup_verified=True)
    except (Exception, KeyboardInterrupt, SystemExit):
        overrun = time.monotonic() >= cls.deadline
        record["test_budget"]["overrun"] = overrun
        record.update(status="failed", failure_code="cooperative-test-budget-exceeded" if overrun else "entry-or-case-gate-failed")
    finally:
        publish()
    return 0 if record["status"] == "passed" else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--prepare-lock", type=Path)
    parser.add_argument("--source-commit")
    parser.add_argument("--source-tree")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--confirm", default="")
    parser.add_argument("--included-budget-confirmed", action="store_true")
    args = parser.parse_args(argv)
    if args.prepare_lock:
        prepare_lock(args.prepare_lock)
        return 0
    if not args.execute:
        module = runpy.run_path(str(TEST_FILE))
        print(json.dumps({"status": "planned", "cases": list(module["CASES"]), "host": "windows-2025",
            "test_work_seconds": 120, "test_budget_mode": "cooperative", "step_hard_minutes": 3,
            "job_minutes": 10, "artifact_bytes": CAP, "artifact_retention_days": 1,
            "dependencies": {"python": "3.13.7", "psutil": "7.2.2"}, "max_incremental_usd": 0,
            "actions_started": False, "vpk_included": False, "real_signing_qualified": False}))
        return 0
    try:
        return run(args.source_commit, args.source_tree, args.output, args.confirm, args.included_budget_confirmed)
    except Exception:
        print(json.dumps({"status": "blocked", "native_prerequisite_verified": False}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

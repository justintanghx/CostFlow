"""Inert prerequisite cases only; no signature verifier, keys, trust or vpk.

Run through scripts/windows_wrapper_native_probe.py. Portable publication cases
can also run with unittest on Linux; that evidence is never Windows acceptance.
The publication assertions reuse test_cloud_wrapper_checkpoint.py's boundaries.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

from scripts import cloud_wrapper_checkpoint as wrapper

CASES = (
    "test_atomic_first_visibility_four_phases",
    "test_atomic_raced_destination_is_preserved",
    "test_atomic_concurrent_writers_have_one_winner",
    "test_native_normal_tree_completion",
    "test_native_timeout_reaps_tree_and_blocks_late_writes",
    "test_native_parent_exit_reaps_live_descendants",
    "test_native_assignment_rejection_prevents_tool_start",
)

# Each inert actor has a finite wait, writes only fixed synthetic markers and
# is created inside the retained wrapper-owned job. No executable payload runs.
_WORKER = r'''
import json, os, subprocess, sys, time
from pathlib import Path
import psutil
root, role, mode = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
def put(name, value):
    pending=root/(name+'.pending')
    with pending.open('x') as stream:
        json.dump(value, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.rename(pending,root/name)
def wait(name):
    until=time.monotonic()+10
    while not (root/name).exists():
        if time.monotonic()>=until: raise RuntimeError('fixture_deadline')
        time.sleep(0.01)
put(role+'.json', {'pid':os.getpid(), 'creation_time':psutil.Process().create_time()})
child=None
if role!='grandchild':
    child=subprocess.Popen([sys.executable,'-I','-B',__file__,str(root),
                            'child' if role=='root' else 'grandchild',mode])
if role=='root':
    wait('grandchild.json')
    put('ready.json',{'monotonic':time.monotonic()})
wait('release')
if mode=='normal':
    if child is not None: child.wait(timeout=10)
elif role=='root' and mode=='parent-exit':
    pass
else:
    time.sleep(6)
    put(role+'.late',{'synthetic':True})
    if child is not None: child.wait(timeout=10)
'''


class NativePrerequisite(unittest.TestCase):
    root = None
    deadline = float("inf")

    def setUp(self):
        root = self.root or Path(tempfile.mkdtemp(prefix="costflow-wrapper-portable-"))
        self.area = root / self._testMethodName
        self.area.mkdir()

    def wait(self, predicate, seconds=4):
        until = min(time.monotonic() + seconds, self.deadline)
        while not predicate():
            self.assertLess(time.monotonic(), until, "bounded fixture wait")
            time.sleep(0.01)

    def paused_write(self, path, value, inspect):
        reached, release = Event(), Event()
        original = wrapper.json.dump
        def slow_dump(other, stream, **kwargs):
            if other != value:
                return original(other, stream, **kwargs)
            raw = json.dumps(other, **kwargs)
            stream.write(raw[:1])
            stream.flush()
            reached.set()
            if not release.wait(3):
                raise AssertionError("bounded partial-writer wait")
            stream.write(raw[1:])
        with patch.object(wrapper.json, "dump", slow_dump), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(wrapper.write_json, path, value)
            try:
                self.assertTrue(reached.wait(3))
                self.assertFalse(path.exists())
                pending, = self.area.glob("*.pending")
                self.assertEqual(pending.read_text(), "{")
                inspect(future, release)
            finally:
                release.set()

    def test_atomic_first_visibility_four_phases(self):
        publish = wrapper.publish_json
        for phase in ("ready", "start", "done", "accepted"):
            path, value = self.area / (phase + ".json"), {"phase": phase, "synthetic": True}
            observed = []
            def read_at_publication(pending, target, observed=observed):
                publish(pending, target)  # Actual Windows rename, never a stub.
                observed.append(wrapper.gate._json(target, wrapper.gate._sha256(target)))
                self.assertEqual(target.stat().st_nlink, 1)
            def finish(future, release):
                release.set()
                future.result(timeout=3)
            with patch.object(wrapper, "publish_json", read_at_publication):
                self.paused_write(path, value, finish)
            self.assertEqual(observed, [value])
            self.assertFalse(list(self.area.glob("*.pending")))

    def test_atomic_raced_destination_is_preserved(self):
        path, hostile = self.area / "ready.json", b'{"synthetic":"previous"}'
        def collision(future, release):
            path.write_bytes(hostile)
            release.set()
            with self.assertRaises(FileExistsError):
                future.result(timeout=3)
        self.paused_write(path, {"synthetic": "current"}, collision)
        self.assertEqual(path.read_bytes(), hostile)
        self.assertFalse(list(self.area.glob("*.pending")))

    def test_atomic_concurrent_writers_have_one_winner(self):
        path = self.area / "ready.json"
        def write(number):
            try:
                wrapper.write_json(path, {"synthetic": number})
                return "published"
            except FileExistsError:
                return "refused"
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(write, 1), pool.submit(write, 2)
            self.assertCountEqual([first.result(timeout=3), second.result(timeout=3)], ["published", "refused"])
        self.assertIn(json.loads(path.read_bytes()), [{"synthetic": 1}, {"synthetic": 2}])
        self.assertEqual(path.stat().st_nlink, 1)
        self.assertFalse(list(self.area.glob("*.pending")))

    def tree(self, mode):
        import psutil

        worker = self.area / "inert-tree.py"
        worker.write_text(_WORKER)
        actors, owners, final_counts = [], [], []
        original = wrapper.OwnedCommand
        def observe(*args):
            owner = original(*args)
            owners.append(owner)
            try:
                self.wait(lambda: (self.area / "ready.json").exists())
                self.assertFalse(owner.job.contains(os.getpid()))
                for role in ("root", "child", "grandchild"):
                    row = json.loads((self.area / (role + ".json")).read_bytes())
                    self.assertEqual(psutil.Process(row["pid"]).create_time(), row["creation_time"])
                    self.assertTrue(owner.job.contains(row["pid"]))
                    actors.append(row)
                query = owner.job.api.QueryInformationJobObject
                def counted_query(handle, kind, row, size, returned):
                    result = query(handle, kind, row, size, returned)
                    if result:
                        current = owner.job.ctypes.cast(row, owner.job.ctypes.POINTER(owner.job.accounting)).contents
                        final_counts.append(current.active)
                    return result
                # Observe real API results; never replace membership/cleanup
                # success with fabricated values.
                owner.job.api.QueryInformationJobObject = counted_query
                (self.area / "release").write_text(json.dumps({"monotonic": time.monotonic()}))
                return owner
            except BaseException:
                owner.close()
                raise
        env = {name: os.environ[name] for name in ("SystemRoot", "WINDIR", "TEMP", "TMP") if name in os.environ}
        env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
        diagnostics = {}
        with patch.object(wrapper, "OwnedCommand", observe), (self.area / "private-log.txt").open("xb") as stream:
            args = [sys.executable, "-I", "-B", str(worker), str(self.area), "root", mode]
            if mode == "timeout":
                with self.assertRaises(subprocess.TimeoutExpired):
                    wrapper.owned_command(args, self.area, env, stream, 2, diagnostics=diagnostics)
            else:
                self.assertEqual(wrapper.owned_command(args, self.area, env, stream, 6, diagnostics=diagnostics), 0)
        self.assertTrue(diagnostics["tree_cleanup_complete"])
        self.assertEqual(final_counts[-1], 0)
        self.assertIsNone(owners[0].job.handle)
        self.assertIsNotNone(owners[0].process.poll())
        for row in actors:
            def gone(row=row):
                try:
                    return psutil.Process(row["pid"]).create_time() != row["creation_time"]
                except psutil.NoSuchProcess:
                    return True
            self.wait(gone, seconds=3)
        if mode != "normal":
            released = json.loads((self.area / "release").read_bytes())["monotonic"]
            self.wait(lambda: time.monotonic() >= released + 6.5, seconds=7)
            self.assertFalse(list(self.area.glob("*.late")))

    @unittest.skipUnless(os.name == "nt", "Windows Job Object required")
    def test_native_normal_tree_completion(self):
        self.tree("normal")

    @unittest.skipUnless(os.name == "nt", "Windows Job Object required")
    def test_native_timeout_reaps_tree_and_blocks_late_writes(self):
        self.tree("timeout")

    @unittest.skipUnless(os.name == "nt", "Windows Job Object required")
    def test_native_parent_exit_reaps_live_descendants(self):
        self.tree("parent-exit")

    @unittest.skipUnless(os.name == "nt", "Windows Job Object required")
    def test_native_assignment_rejection_prevents_tool_start(self):
        launched, jobs = [], []
        marker = self.area / "tool-started"
        def reject(job, process):
            jobs.append(job)
            launched.append(process)
            self.assertIsNone(process.poll())
            wrapper.require(False, "JOB_ASSIGN")  # Deliberate negative injection.
        with patch.object(wrapper.WindowsJob, "assign", reject):
            with self.assertRaisesRegex(wrapper.gate.PreparationError, "JOB_ASSIGN"):
                with (self.area / "private-log.txt").open("xb") as stream:
                    env = {name: os.environ[name] for name in ("SystemRoot", "WINDIR", "TEMP", "TMP") if name in os.environ}
                    wrapper.OwnedCommand([sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).write_text('synthetic')"],
                                         self.area, env, stream)
        self.assertEqual(len(launched), 1)
        self.assertIsNotNone(launched[0].poll())
        self.assertIsNone(jobs[0].handle)
        self.assertFalse(marker.exists())


class OfflineEntryContracts(unittest.TestCase):
    """Preparation contracts only; never included in the seven native cases."""

    def test_default_plan_has_exact_cases_and_no_execution(self):
        from contextlib import redirect_stdout

        from scripts import windows_wrapper_native_probe as entry
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(entry.main([]), 0)
        plan = json.loads(output.getvalue())
        self.assertEqual(plan["cases"], list(CASES))
        self.assertFalse(plan["actions_started"])
        self.assertFalse(plan["vpk_included"])
        self.assertEqual(plan["job_minutes"], 10)
        self.assertEqual(plan["test_budget_mode"], "cooperative")
        self.assertEqual(plan["step_hard_minutes"], 3)

    def test_execute_without_hosted_authority_creates_no_output(self):
        from scripts import windows_wrapper_native_probe as entry
        root = Path(tempfile.mkdtemp(prefix="costflow-wrapper-guard-"))
        output = root / "must-not-exist"
        result = subprocess.run([sys.executable, "-I", "-B", str(Path(entry.__file__)), "--execute",
            "--source-commit", "1" * 40, "--source-tree", "2" * 40, "--output", str(output)],
            env={"PATH": os.defpath}, capture_output=True, text=True, timeout=10, check=False)
        self.assertEqual(result.returncode, 2)
        self.assertFalse(output.exists())
        self.assertFalse(json.loads(result.stdout)["native_prerequisite_verified"])

    def test_psutil_lock_reuses_exact_existing_hash_block(self):
        import re

        from scripts import windows_wrapper_native_probe as entry
        root = Path(tempfile.mkdtemp(prefix="costflow-wrapper-lock-"))
        output = root / "psutil.lock"
        entry.prepare_lock(output)
        rows = re.findall(r"(?m)^psutil==[^\n]*(?:\n[ \t]+[^\n]*)*", entry.cloud_dev.LOCK.read_text())
        self.assertEqual(output.read_text(), rows[0] + "\n")
        with self.assertRaises(FileExistsError):
            entry.prepare_lock(output)

    def test_manual_workflow_has_one_capped_job_and_only_public_result(self):
        from scripts import windows_wrapper_native_probe as entry
        raw = (entry.ROOT / ".github/workflows/native-minimum-diagnostic.yml").read_text()
        self.assertFalse((entry.ROOT / ".github/workflows/windows-wrapper-native-prerequisite.yml").exists())
        self.assertIn("  workflow_dispatch:", raw)
        self.assertNotIn("  push:", raw)
        self.assertNotIn("  pull_request:", raw)
        self.assertEqual(raw.count("runs-on: windows-2025"), 1)
        self.assertIn("timeout-minutes: 10", raw)
        self.assertIn("github.run_attempt == 1", raw)
        self.assertIn("inputs.included_budget_confirmed == true", raw)
        self.assertIn("retention-days: 1", raw)
        self.assertIn("/wrapper-native-probe/safe-summary.json", raw)
        self.assertNotIn("secrets.", raw)
        self.assertNotIn("Import-Certificate", raw)

    def test_cooperative_overrun_never_qualifies_and_report_binds_identity(self):
        from scripts import windows_wrapper_native_probe as entry
        commit, tree = "1" * 40, "2" * 40
        env = {"RUNNER_OS": "Windows", "RUNNER_ARCH": "X64", "RUNNER_ENVIRONMENT": "github-hosted",
               "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "justintanghx/CostFlow",
               "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "123456",
               "GITHUB_REF": entry.BRANCH, "GITHUB_SHA": commit, "GITHUB_WORKFLOW_SHA": commit,
               "GITHUB_WORKFLOW_REF": entry.WORKFLOW}
        for phase in ("case-end", "final-check"):
            with self.subTest(phase=phase):
                clock, checked = [0.0], []
                source = {"commit": commit, "tree": tree, "clean": True}
                def source_check(*args, checked=checked, phase=phase, clock=clock, source=source):
                    checked.append(args)
                    if phase == "final-check" and len(checked) == 2:
                        clock[0] = 121.0
                    return source.copy()
                class InertBudgetCase(unittest.TestCase):
                    def test_synthetic_budget(self, phase=phase, clock=clock):
                        if phase == "case-end":
                            clock[0] = 121.0
                # Offline entry failure contracts only: no native API is mocked
                # into successful cleanup or published as Windows acceptance.
                module = {"CASES": ("test_synthetic_budget",), "NativePrerequisite": InertBudgetCase}
                output = Path(tempfile.mkdtemp(prefix="costflow-wrapper-budget-")) / "report"
                with patch.dict(entry.os.environ, env, clear=True), patch.object(entry.sys, "platform", "win32"), \
                     patch.object(entry.cloud_dev, "check_python"), patch.object(entry.cloud_dev, "check_locks"), \
                     patch.object(entry.importlib.metadata, "version", return_value="7.2.2"), \
                     patch.object(entry, "source_check", side_effect=source_check), \
                     patch.object(entry.runpy, "run_path", return_value=module), \
                     patch.object(entry.time, "monotonic", side_effect=lambda clock=clock: clock[0]):
                    self.assertEqual(entry.run(commit, tree, output, entry.CONFIRM, True), 1)
                record = json.loads((output / "safe-summary.json").read_bytes())
                self.assertEqual(record["source"], source)
                self.assertEqual(record["status"], "failed")
                self.assertTrue(record["test_budget"]["overrun"])
                self.assertFalse(record["native_prerequisite_verified"])
                self.assertFalse(record["atomic_publication_verified"])
                self.assertFalse(record["job_object_tree_cleanup_verified"])
                for key in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_WORKFLOW_REF", "GITHUB_WORKFLOW_SHA",
                            "RUNNER_OS", "RUNNER_ARCH"):
                    self.assertEqual(record["run_identity"][key.lower().removeprefix("github_")], env[key])
                self.assertNotIn("secret", json.dumps(record).lower())

    def test_mismatched_workflow_identity_blocks_before_output(self):
        from scripts import windows_wrapper_native_probe as entry
        commit, tree = "1" * 40, "2" * 40
        env = {"RUNNER_OS": "Windows", "RUNNER_ARCH": "X64", "RUNNER_ENVIRONMENT": "github-hosted",
               "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "justintanghx/CostFlow",
               "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "123456",
               "GITHUB_REF": entry.BRANCH, "GITHUB_SHA": commit, "GITHUB_WORKFLOW_SHA": commit,
               "GITHUB_WORKFLOW_REF": entry.WORKFLOW}
        for key in ("GITHUB_WORKFLOW_SHA", "GITHUB_WORKFLOW_REF"):
            with self.subTest(key=key):
                output = Path(tempfile.mkdtemp(prefix="costflow-wrapper-identity-")) / "must-not-exist"
                with patch.dict(entry.os.environ, {**env, key: "mismatch"}, clear=True), \
                     patch.object(entry.sys, "platform", "win32"):
                    with self.assertRaisesRegex(ValueError, "first-attempt-hosted-source-required"):
                        entry.run(commit, tree, output, entry.CONFIRM, True)
                self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()

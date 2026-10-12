"""Native Git fixtures and actual optional pinned SDK, with no live connection.

Only newly owned temporary refs are mutated. SDK transport is intercepted below
the retained signing/Protocol/response bounds; SDK tests never silently mock its
imports. Run these with the separate, hash-locked optional SDK environment.
"""

from __future__ import annotations

import base64
import copy
import ctypes
import functools
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


tool = load("costflow_native_git_report_test", ROOT / "scripts/host_report_git_orchestration.py")
fixtures = load("costflow_native_git_report_fixtures", ROOT / "tests/test_host_report_git_custody.py")
EPOCH, CUTOVER, START = fixtures.EPOCH, fixtures.CUTOVER, fixtures.START
SDK_AVAILABLE = importlib.util.find_spec("tencentcloud") is not None
SDK_ONLY = unittest.skipUnless(SDK_AVAILABLE, "optional pinned Tencent SDK not installed")
SYNTHETIC_KEYS = ("synthetic-test-key-id", "synthetic-test-key-value")


def clock(utc=START):
    return tool.custody.ClockSample(utc, True)


class FixtureClock:
    def __init__(self, utc=START):
        self.utc = utc

    def sample(self):
        return clock(self.utc)


def settings():
    command = SimpleNamespace(
        CommandId=tool.report.COMMAND, CommandName="costflow-host-report-v2", CommandType="SHELL",
        Username="root", WorkingDirectory="/", Timeout=50, EnableParameter=False,
        DefaultParameters="", DefaultParameterConfs=[], OutputCOSBucketUrl="", OutputCOSKeyPrefix="",
        Content=base64.b64encode(tool.report.reader.BODY).decode(),
    )
    return SimpleNamespace(TotalCount=1, CommandSet=[command], RequestId="synthetic-request")


def reply(utc=START, status="SUCCESS", task_id="invt-synthetic1"):
    value = fixtures.success_reply(utc)
    value.InvocationTaskSet[0].TaskStatus = status
    value.InvocationTaskSet[0].InvocationTaskId = task_id
    value.RequestId = "synthetic-request"
    return value


class InterceptedSDK:
    """Intercept HTTPAdapter only; keep actual SDK models, signing and guards."""

    def __init__(self, case, owner, replies=None):
        self.case, self.owner = case, owner
        self.actions, self.poll_network_counts = [], []
        self.settings = settings()
        self.replies = list(replies or [reply()])
        self.invoke_error = None

    def send(self, adapter, prepared, **options):
        import requests

        action = prepared.headers["X-TC-Action"]
        payload = json.loads(prepared.body)
        self.actions.append(action)
        self.case.assertTrue(prepared.headers["Authorization"].startswith("TC3-HMAC-SHA256"))
        self.case.assertEqual(options["verify"], str(tool.report.reader.SYSTEM_CA))
        self.case.assertEqual(options["timeout"], tool.report.reader.REQUEST_TIMEOUT)
        self.case.assertTrue(options["stream"])
        self.case.assertEqual(adapter.max_retries.total, 0)
        if action == "DescribeCommands":
            self.case.assertEqual(payload, tool.report.reader.payload_for())
            value = self.settings
        elif action == "InvokeCommand":
            self.case.assertEqual(payload, tool.report.invoke_payload())
            self.case.assertEqual(self.owner.snapshot().record["phase"], "invoke_reserved")
            self.case.assertTrue(self.owner.permit_consumed)
            self.case.assertEqual(self.actions.count(action), 1)
            if self.invoke_error:
                raise self.invoke_error
            value = SimpleNamespace(InvocationId="inv-synthetic1", RequestId="synthetic-request")
        else:
            self.case.assertEqual(action, "DescribeInvocationTasks")
            self.case.assertEqual(payload, tool.report.task_payload("inv-synthetic1"))
            self.poll_network_counts.append(copy.deepcopy(self.owner.store.network_counts))
            value = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps({"Response": value}, default=vars).encode()
        response._content_consumed = True
        return response


class NativeGitReportTests(unittest.TestCase):
    def setUp(self):
        self.assertNotEqual(os.geteuid(), 0, "Non-root fixtures only")
        network = patch.object(socket, "socket", side_effect=AssertionError("No live network"))
        network.start()
        self.addCleanup(network.stop)
        self.temp = tempfile.TemporaryDirectory(prefix="costflow-native-report-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.local, self.remote = self.root / "local.git", self.root / "remote.git"
        for path in (self.local, self.remote):
            self.command(path, "init", "--bare", "--quiet", str(path), in_repo=False)
        self.objects = tool.custody.OfflineGit(self.local, offline_root=self.root)
        self.remote_objects = tool.custody.OfflineGit(self.remote, offline_root=self.root)
        self.objects.git("remote", "add", "origin", str(self.remote))
        lock_dir = self.local / "requirements"
        lock_dir.mkdir()
        for name in tool.LOCK_HASHES:
            shutil.copyfile(ROOT / "requirements" / name, lock_dir / name)
        seed = tool.custody.seed_record(EPOCH, clock(CUTOVER))
        blob = self.objects.git("hash-object", "-w", "--stdin", data=tool.custody.canonical(seed)).strip()
        tree = self.objects.git("mktree", data=b"100644 blob " + blob + b"\t" + tool.custody.STATE_FILE.encode() + b"\n").strip()
        self.anchor = self.objects.git("commit-tree", tree.decode(), data=b"Temporary approved fixture anchor\n").decode().strip()
        self.objects.git("push", "--quiet", "origin", self.anchor + ":" + tool.custody.REF)
        for name, value in (("ROOT", self.local), ("ORIGIN_URL", str(self.remote))):
            change = patch.object(tool, name, value)
            change.start()
            self.addCleanup(change.stop)
        self.store = self.new_store()
        self.owner = self.new_owner()

    def command(self, path, *args, in_repo=True):
        return subprocess.run([shutil.which("git"), *(["-C", str(path)] if in_repo else []), *args],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=10).stdout

    def new_store(self, path=None, fetch=False):
        with patch.object(tool, "ROOT", self.local if path is None else path):
            store = tool.NativeGit(deadline=time.monotonic() + 90, authorized=True)
            store.refresh(fetch=fetch)
        return store

    def new_owner(self, store=None):
        return tool.custody.Custody(store or self.store, epoch=EPOCH, anchor_sha=self.anchor)

    def pending(self):
        self.owner.reserve(clock())
        self.owner.prepare_invoke(clock())
        self.owner.invoke_plan()
        self.owner.record_invocation("inv-synthetic1", clock())

    def run_sdk(self, *, owner=None, replies=None, query=False, invoke_error=None, settings_change=None, utc=START):
        owner = self.owner if owner is None else owner
        protocol = tool.report.Protocol(deadline=owner.store.deadline)
        transport = InterceptedSDK(self, owner, replies)
        transport.invoke_error = invoke_error
        if settings_change:
            settings_change(transport.settings.CommandSet[0])
        sleeps = []
        with (patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=transport.send),
              patch("requests.sessions.get_netrc_auth", side_effect=AssertionError("No netrc discovery"))):
            models = tool.sdk_models()
            client = tool.report.make_client(*SYNTHETIC_KEYS, protocol)
            result = tool.run_fixed_report(owner, client, models, protocol, FixtureClock(utc),
                                           query_only=query, secrets=SYNTHETIC_KEYS, sleep=sleeps.append)
        return result, protocol, transport, sleeps

    def test_default_transport_construction_refuses_before_process(self):
        with patch.object(tool.subprocess, "Popen", side_effect=AssertionError("No process")):
            with self.assertRaisesRegex(tool.custody.CustodyError, "CustodyActivationBlocked"):
                tool.NativeGit(deadline=time.monotonic() + 90)

    def test_native_nonforce_exact_readback_and_stale_parent(self):
        other = self.new_owner(self.new_store())
        first = self.owner.reserve(clock())
        self.assertEqual(self.remote_objects.head(), first.sha)
        self.assertEqual(self.store.record(first.sha), first.record)
        with self.assertRaisesRegex(tool.custody.CustodyError, "CASConflict"):
            other.reserve(clock())
        self.assertIsNone(other.unconfirmed)
        self.assertEqual(self.remote_objects.head(), first.sha)

    def test_advertised_ancestor_rewind_is_rejected_before_push(self):
        reserved = self.owner.reserve(clock())
        self.remote_objects.git("update-ref", tool.custody.REF, self.anchor, reserved.sha)
        with self.assertRaisesRegex(tool.custody.CustodyError, "CASConflict"):
            self.owner.prepare_invoke(clock())
        self.assertEqual(self.remote_objects.head(), self.anchor)
        self.assertFalse(self.owner.permit_consumed)

    def test_after_advertisement_race_is_rejected_by_atomic_receive_pack(self):
        sibling_record = tool.custody.seed_record(EPOCH, clock(CUTOVER))
        sibling_record.update(phase="reserved", sequence=1, request_id="b" * 32,
                              executor_id="c" * 32, reserved_at=START, updated_at=START)
        sibling = self.objects.child(self.anchor, sibling_record)
        self.objects.git("push", "--quiet", "origin", sibling + ":refs/heads/fixture-transfer")
        original = self.store._process

        def race(args, **kwargs):
            if kwargs.get("network") == "push":
                hook_dir = args[1].removeprefix("core.hooksPath=")
                hook = Path(hook_dir) / "pre-push"
                with hook.open("a") as stream:
                    stream.write("\nimport subprocess\nsubprocess.run(" + repr([
                        shutil.which("git"), "-C", str(self.remote), "update-ref", tool.custody.REF,
                        sibling, self.anchor]) + ",check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)\n")
            return original(args, **kwargs)

        with patch.object(self.store, "_process", side_effect=race):
            with self.assertRaises(tool.custody.WriteUncertain):
                self.owner.reserve(clock())
        self.assertEqual(self.remote_objects.head(), sibling)
        self.assertIsNotNone(self.owner.unconfirmed)
        self.assertFalse(self.owner.permit_consumed)

    def test_cold_cache_needs_explicit_read_only_fetch_without_ref_updates(self):
        cold = self.root / "cold.git"
        self.command(cold, "init", "--bare", "--quiet", str(cold), in_repo=False)
        self.command(cold, "remote", "add", "origin", str(self.remote))
        with patch.object(tool, "ROOT", cold):
            store = tool.NativeGit(deadline=time.monotonic() + 90, authorized=True)
        with self.assertRaisesRegex(tool.custody.CustodyError, "CachePreparationRequired"):
            store.refresh()
        self.assertEqual(store.network_counts["fetch"], 0)
        self.assertEqual(store.refresh(fetch=True), self.anchor)
        self.assertEqual(self.command(cold, "for-each-ref"), b"")
        self.assertFalse((cold / "FETCH_HEAD").exists())
        self.assertEqual(store.network_counts, {"ls-remote": 2, "fetch": 1, "push": 0})

    def test_missing_ref_and_wrong_route_never_initialize(self):
        self.remote_objects.git("update-ref", "-d", tool.custody.REF)
        with self.assertRaisesRegex(tool.custody.CustodyError, "RefRejected"):
            self.store.refresh(fetch=True)
        self.assertEqual(self.store.network_counts["push"], 0)
        self.objects.git("remote", "set-url", "origin", str(self.root / "foreign.git"))
        with self.assertRaisesRegex(tool.custody.CustodyError, "RouteRejected"):
            tool.NativeGit(deadline=time.monotonic() + 90, authorized=True)

    def test_advertised_symbolic_ref_and_oversized_state_reject(self):
        self.remote_objects.git("update-ref", "refs/heads/fixture-target", self.anchor)
        self.remote_objects.git("symbolic-ref", tool.custody.REF, "refs/heads/fixture-target")
        with self.assertRaisesRegex(tool.custody.CustodyError, "RefRejected"):
            self.store.refresh()
        blob = self.objects.git("hash-object", "-w", "--stdin", data=b"x" * 2049).strip()
        tree = self.objects.git("mktree", data=b"100644 blob " + blob + b"\t" + tool.custody.STATE_FILE.encode() + b"\n").strip()
        bad = self.objects.git("commit-tree", tree.decode(), "-p", self.anchor, data=b"Malformed fixture\n").decode().strip()
        with self.assertRaisesRegex(tool.custody.CustodyError, "LedgerRejected"):
            self.store.record(bad)

    def test_uncertain_each_write_is_preserved_without_automatic_retry(self):
        for phase in ("reserved", "invoke_reserved", "pending", "blocked", "completed"):
            with self.subTest(phase=phase):
                self.remote_objects.git("update-ref", tool.custody.REF, self.anchor)
                store, original_owner = self.new_store(), self.owner
                self.owner = self.new_owner(store)
                original = store.update_ref

                def lose_reply(original=original, store=store, phase=phase, **kwargs):
                    original(**kwargs)
                    if store.record(kwargs["sha"])["phase"] == phase:
                        raise TimeoutError("synthetic private diagnostic")

                with patch.object(store, "update_ref", side_effect=lose_reply):
                    if phase == "reserved":
                        operation = functools.partial(self.owner.reserve, clock())
                    elif phase == "invoke_reserved":
                        self.owner.reserve(clock())
                        operation = functools.partial(self.owner.prepare_invoke, clock())
                    elif phase == "pending":
                        self.owner.reserve(clock())
                        self.owner.prepare_invoke(clock())
                        self.owner.invoke_plan()
                        operation = functools.partial(self.owner.record_invocation, "inv-synthetic1", clock())
                    else:
                        self.pending()
                        operation = functools.partial(self.owner.finish, reply(), clock())
                    with self.assertRaises(tool.custody.WriteUncertain):
                        operation()
                proposal = self.owner.unconfirmed
                self.assertIsNotNone(proposal)
                self.assertEqual(self.remote_objects.head(), proposal.sha)
                writes = store.network_counts["push"]
                self.owner.confirm(proposal)  # Exact reads only, never repeat a mutation.
                self.assertEqual(store.network_counts["push"], writes)
                successor = self.new_owner(store)
                with self.assertRaises(tool.custody.CustodyError):
                    successor.invoke_plan()
                self.owner = original_owner

    def test_readback_failure_does_not_grant_permit(self):
        original = self.store.readback
        self.owner.reserve(clock())
        with patch.object(self.store, "readback", side_effect=TimeoutError("private diagnostic")):
            with self.assertRaises(tool.custody.WriteUncertain):
                self.owner.prepare_invoke(clock())
        with self.assertRaisesRegex(tool.custody.CustodyError, "InvocationNotOwned"):
            self.owner.invoke_plan()
        proposal = self.owner.unconfirmed
        original(proposal.sha)
        self.owner.confirm(proposal)
        self.owner.invoke_plan()
        with self.assertRaisesRegex(tool.custody.CustodyError, "InvocationNotOwned"):
            self.owner.invoke_plan()

    def test_original_pid_is_required_even_with_confirmed_native_permit(self):
        self.owner.reserve(clock())
        self.owner.prepare_invoke(clock())
        with patch.object(tool.custody.os, "getpid", return_value=self.owner.claimant_pid + 100000):
            with self.assertRaisesRegex(tool.custody.CustodyError, "InvocationNotOwned"):
                self.owner.invoke_plan()
        self.assertFalse(self.owner.permit_consumed)

    def test_owned_silent_child_timeout_reaps_and_retains_cleanup_failure(self):
        wrapper = self.root / "controlled-git"
        wrapper.write_text("#!" + sys.executable + "\nimport time\ntime.sleep(60)\n")
        wrapper.chmod(0o700)
        self.store.executable = str(wrapper)
        self.store.deadline = time.monotonic() + 4.2
        with self.assertRaisesRegex(tool.custody.CustodyError, "GitDeadline") as stopped:
            self.store.git("ignored-fixture-argument")
        self.assertTrue(self.store.cleanup["cleanup_complete"])
        self.assertEqual(self.store.cleanup["group_after_cleanup"]["members"], [])
        self.assertTrue(tool.error_result(stopped.exception)["git_cleanup"]["cleanup_complete"])
        self.assertNotIn("ignored-fixture-argument", json.dumps(tool.error_result(stopped.exception)))
        pid = self.store.cleanup["spawn_identity"]["pid"]
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        original = tool.runner._terminate_lane_process

        def injected_failure(process, **kwargs):
            receipt = original(process, **kwargs)
            receipt["cleanup_complete"] = False  # Still reap the actual owned fixture.
            return receipt

        self.store.deadline = time.monotonic() + 4.2
        with patch.object(tool.runner, "_terminate_lane_process", side_effect=injected_failure):
            with self.assertRaisesRegex(tool.custody.CustodyError, "GitCleanupFailed"):
                self.store.git("ignored-fixture-argument")
        self.assertFalse(self.store.cleanup["cleanup_complete"])

    def test_git_output_bound_and_expired_deadline(self):
        with self.assertRaisesRegex(tool.custody.CustodyError, "GitUnavailable"):
            self.store.git("cat-file", "commit", self.anchor, limit=10)
        self.store.deadline = time.monotonic()
        with patch.object(tool.subprocess, "Popen", side_effect=AssertionError("No child after deadline")):
            with self.assertRaisesRegex(tool.custody.CustodyError, "GitDeadline"):
                self.store.refresh()

    @SDK_ONLY
    def test_actual_sdk_one_submit_and_five_confirmed_native_writes(self):
        result, protocol, transport, sleeps = self.run_sdk()
        self.assertEqual(result["result"], "success")
        self.assertEqual(result["verified_command_sha256"], tool.report.reader.BODY_HASH)
        self.assertEqual(transport.actions, ["DescribeCommands", "InvokeCommand", "DescribeInvocationTasks"])
        self.assertEqual(protocol.counts, {"DescribeCommands": 1, "InvokeCommand": 1, "DescribeInvocationTasks": 1})
        self.assertEqual(self.owner.snapshot().record["phase"], "completed")
        self.assertEqual(self.store.network_counts, {"ls-remote": 7, "fetch": 0, "push": 5})
        self.assertEqual(sleeps, [])
        self.assertNotIn("synthetic-test-key", json.dumps(result))

    @SDK_ONLY
    def test_actual_sdk_unknown_accepted_invoke_is_never_retried(self):
        import requests

        result, protocol, transport, _ = self.run_sdk(invoke_error=requests.ReadTimeout("synthetic private diagnostic"))
        self.assertEqual(result["result"], "error")
        self.assertEqual(transport.actions, ["DescribeCommands", "InvokeCommand"])
        self.assertEqual(protocol.counts["InvokeCommand"], 1)
        self.assertEqual(self.owner.snapshot().record["phase"], "invoke_reserved")
        self.assertIsNone(self.owner.snapshot().record["invocation_id"])
        writes = self.store.network_counts["push"]
        queried, _, reads, _ = self.run_sdk(owner=self.new_owner(), query=True)
        self.assertEqual(queried["error"]["code"], "UnknownSubmissionBlocked")
        self.assertNotIn("InvokeCommand", reads.actions)
        self.assertEqual(self.store.network_counts["push"], writes)
        self.assertNotIn("private diagnostic", json.dumps(result))

    @SDK_ONLY
    def test_query_known_uses_existing_sdk_and_never_reserves_adopts_or_writes(self):
        self.pending()
        before = self.remote_objects.head()
        store = self.new_store()
        owner = self.new_owner(store)
        result, protocol, transport, _ = self.run_sdk(owner=owner, query=True)
        self.assertEqual(result["result"], "success")
        self.assertEqual(result["task_status"], "SUCCESS")
        self.assertTrue(result["report_qualified"])
        self.assertEqual(result["verified_command_sha256"], tool.report.reader.BODY_HASH)
        self.assertIn("report", result)
        self.assertFalse(result["custody_written"])
        self.assertEqual(transport.actions, ["DescribeCommands", "DescribeInvocationTasks"])
        self.assertEqual(protocol.counts["InvokeCommand"], 0)
        self.assertEqual(store.network_counts, {"ls-remote": 1, "fetch": 0, "push": 0})
        self.assertEqual(self.remote_objects.head(), before)
        self.assertIsNone(owner.owned_request)
        with self.assertRaisesRegex(tool.custody.CustodyError, "TerminalNotOwned"):
            owner.finish(reply(), clock())

    @SDK_ONLY
    def test_actual_sdk_poll_limit_uses_no_git_poll_reads_or_retries(self):
        result, protocol, transport, sleeps = self.run_sdk(replies=[reply(status="RUNNING")])
        self.assertEqual(result["error"]["code"], "PollLimit")
        self.assertEqual(protocol.counts["DescribeInvocationTasks"], 12)
        self.assertEqual(sleeps, [5] * 11)
        self.assertTrue(all(row == transport.poll_network_counts[0] for row in transport.poll_network_counts))
        self.assertEqual(self.store.network_counts, {"ls-remote": 5, "fetch": 0, "push": 3})
        self.assertEqual(self.owner.snapshot().record["phase"], "pending")

    @SDK_ONLY
    def test_actual_sdk_settings_and_task_scope_reject(self):
        result, _, transport, _ = self.run_sdk(settings_change=lambda value: setattr(value, "EnableParameter", True))
        self.assertEqual(result["result"], "error")
        self.assertEqual(transport.actions, ["DescribeCommands"])
        self.assertEqual(self.remote_objects.head(), self.anchor)
        bad = reply()
        bad.InvocationTaskSet[0].InstanceId = "lhins-foreign"
        result, _, _, _ = self.run_sdk(replies=[bad])
        self.assertEqual(result["error"]["code"], "TaskRejected")
        self.assertEqual(self.owner.snapshot().record["phase"], "pending")

    @SDK_ONLY
    def test_terminal_rejection_is_sticky_and_query_does_not_clear_it(self):
        bad = reply()
        bad.InvocationTaskSet[0].TaskResult.Dropped = 1
        result, _, _, _ = self.run_sdk(replies=[bad])
        self.assertEqual(result["error"]["code"], "TerminalRejected")
        self.assertEqual(self.owner.snapshot().record["reason"], "terminal_rejected")
        before = self.remote_objects.head()
        result, _, _, _ = self.run_sdk(owner=self.new_owner(), query=True, replies=[bad])
        self.assertEqual(result["task_status"], "SUCCESS")
        self.assertFalse(result["report_qualified"])
        self.assertNotIn("report", result)
        self.assertEqual(self.remote_objects.head(), before)

    @SDK_ONLY
    def test_query_terminal_facts_survive_stale_failed_and_damaged_report(self):
        self.pending()
        before = self.remote_objects.head()
        damaged = reply()
        damaged.InvocationTaskSet[0].TaskResult.Output = "damaged-output"
        dropped = reply()
        dropped.InvocationTaskSet[0].TaskResult.Dropped = 1
        wrong_content = reply()
        wrong_content.InvocationTaskSet[0].CommandDocument.Content = base64.b64encode(b"foreign body").decode()
        cases = [("fresh-boundary", reply(), START + 300, True),
                 ("stale-success", reply(), START + 301, False),
                 ("known-failed", reply(status="FAILED"), START, False),
                 ("damaged", damaged, START, False), ("dropped", dropped, START, False),
                 ("wrong-content", wrong_content, START, False)]
        for label, response, utc, qualified in cases:
            with self.subTest(case=label):
                store = self.new_store()
                owner = self.new_owner(store)
                result, protocol, transport, _ = self.run_sdk(owner=owner, query=True, replies=[response], utc=utc)
                self.assertEqual(result["result"], "success")  # Query succeeded, independent of task/report.
                self.assertEqual(result["invocation_id"], "inv-synthetic1")
                self.assertEqual(result["task_id"], "invt-synthetic1")
                self.assertEqual(result["task_status"], response.InvocationTaskSet[0].TaskStatus)
                self.assertEqual(result["report_qualified"], qualified)
                self.assertEqual("report" in result, qualified)
                self.assertEqual("verified_command_sha256" in result, qualified)
                self.assertFalse(result["custody_written"])
                self.assertEqual(protocol.counts["InvokeCommand"], 0)
                self.assertEqual(transport.actions, ["DescribeCommands", "DescribeInvocationTasks"])
                self.assertEqual(store.network_counts, {"ls-remote": 1, "fetch": 0, "push": 0})
                self.assertIsNone(owner.owned_request)
                self.assertEqual(self.remote_objects.head(), before)

    @SDK_ONLY
    def test_query_terminal_facts_require_exact_scope_and_stable_task_id(self):
        self.pending()
        before = self.remote_objects.head()
        for field, foreign in (("InstanceId", "lhins-foreign"), ("CommandId", "cmd-foreign"),
                               ("InvocationId", "inv-foreign"), ("InvocationTaskId", "invt-changed")):
            with self.subTest(field=field):
                terminal = reply(status="FAILED")
                setattr(terminal.InvocationTaskSet[0], field, foreign)
                responses = [reply(status="RUNNING"), terminal] if field == "InvocationTaskId" else [terminal]
                store = self.new_store()
                result, protocol, _, _ = self.run_sdk(owner=self.new_owner(store), query=True, replies=responses)
                self.assertEqual(result["error"]["code"], "TaskRejected")
                self.assertNotIn("task_status", result)
                self.assertNotIn("report", result)
                self.assertEqual(protocol.counts["InvokeCommand"], 0)
                self.assertEqual(store.network_counts["push"], 0)
                self.assertEqual(self.remote_objects.head(), before)

    @SDK_ONLY
    def test_same_epoch_next_request_obeys_confirmed_terminal_plus_hour(self):
        result, _, _, _ = self.run_sdk()
        self.assertEqual(result["result"], "success")
        owner = self.new_owner()
        denied, _, transport, _ = self.run_sdk(owner=owner, utc=START + 3599)
        self.assertEqual(denied["error"]["code"], "HourlyLimit")
        self.assertNotIn("InvokeCommand", transport.actions)
        accepted, _, _, _ = self.run_sdk(owner=owner, utc=START + 3600, replies=[reply(START + 3600)])
        self.assertEqual(accepted["result"], "success")
        self.assertEqual(owner.snapshot().record["installation_epoch"], EPOCH)
        self.assertEqual(owner.snapshot().record["sequence"], 2)

    @SDK_ONLY
    def test_actual_execute_constructs_existing_client_under_one_shared_deadline(self):
        transport = InterceptedSDK(self, self.owner)
        deadlines = []
        original_store, original_protocol = tool.NativeGit, tool.report.Protocol
        original_owner = tool.custody.Custody

        def observe_owner(*args, **kwargs):
            owner = original_owner(*args, **kwargs)
            transport.owner = owner
            return owner

        def store(**kwargs):
            deadlines.append(kwargs["deadline"])
            return original_store(**kwargs)

        def protocol(**kwargs):
            deadlines.append(kwargs["deadline"])
            return original_protocol(**kwargs)

        with (patch.object(tool, "activation", return_value={"installation_epoch": EPOCH, "anchor_sha": self.anchor}),
              patch.object(tool, "credentials", return_value=SYNTHETIC_KEYS),
              patch.object(tool, "KernelClock", FixtureClock), patch.object(tool, "NativeGit", side_effect=store),
              patch.object(tool.custody, "Custody", side_effect=observe_owner),
              patch.object(tool.report, "Protocol", side_effect=protocol),
              patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=transport.send)):
            result = tool.execute("live-report")
        self.assertEqual(result["result"], "success")
        self.assertEqual(deadlines[0], deadlines[1])
        self.assertEqual(result["request_counts"]["InvokeCommand"], 1)

    def test_actual_execute_query_unknown_and_unresolved_live_reject_before_credentials(self):
        self.owner.reserve(clock())
        with (patch.object(tool, "activation", return_value={"installation_epoch": EPOCH, "anchor_sha": self.anchor}),
              patch.object(tool, "credentials", side_effect=AssertionError("No credential read")),
              patch.object(tool, "sdk_models", side_effect=AssertionError("No SDK import"))):
            self.assertEqual(tool.execute("query-known")["error"]["code"], "UnknownSubmissionBlocked")
            self.assertEqual(tool.execute("live-report")["error"]["code"], "RequestUnresolved")
            prepared = tool.execute("prepare-cache")
        self.assertEqual(prepared["result"], "success")
        self.assertFalse(prepared["remote_written"])
        self.assertEqual(prepared["network_counts"]["push"], 0)

    @SDK_ONLY
    def test_actual_cli_main_known_query_is_read_only_and_fixed_id(self):
        import io
        from contextlib import redirect_stdout

        self.pending()
        before = self.remote_objects.head()
        transport = InterceptedSDK(self, self.owner)
        output = io.StringIO()
        with (patch.object(tool, "activation", return_value={"installation_epoch": EPOCH, "anchor_sha": self.anchor}),
              patch.object(tool, "credentials", return_value=SYNTHETIC_KEYS),
              patch.object(tool, "KernelClock", FixtureClock),
              patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=transport.send),
              redirect_stdout(output)):
            status = tool.main(["--query-known"])
        value = json.loads(output.getvalue())
        self.assertEqual(status, 0)
        self.assertEqual(value["request_counts"]["InvokeCommand"], 0)
        self.assertEqual(value["network_counts"], {"ls-remote": 1, "fetch": 0, "push": 0})
        self.assertFalse(value["custody_written"])
        self.assertEqual(self.remote_objects.head(), before)


class FixedCLIAndClockTests(unittest.TestCase):
    def test_full_process_deadline_includes_gate_before_any_credentials_or_git(self):
        def slow_gate():
            time.sleep(1)

        with (patch.object(tool.report, "PROCESS_SECONDS", 0.05),
              patch.object(tool, "activation", side_effect=slow_gate),
              patch.object(tool, "NativeGit", side_effect=AssertionError("No Git after gate timeout")),
              patch.object(tool, "credentials", side_effect=AssertionError("No credentials"))):
            result = tool.execute("live-report")
        self.assertEqual(result["error"]["code"], "ReportDeadline")

    def test_actual_cli_argument_and_closed_gate_processes(self):
        cases = [([], 0, None), (["--help"], 0, None), (["--live-report"], 1, "CustodyActivationBlocked"),
                 (["--query-known"], 1, "CustodyActivationBlocked"),
                 (["--prepare-cache"], 1, "CustodyActivationBlocked"),
                 (["--query-known", "inv-other"], 1, "InvalidArguments"),
                 (["--live-report", "--query-known"], 1, "InvalidArguments")]
        for args, status, code in cases:
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "scripts/host_report_git_orchestration.py"), *args],
                                        env={"PATH": os.defpath, "LANG": "C", "LC_ALL": "C"},
                                        capture_output=True, timeout=10)
                self.assertEqual(result.returncode, status, result.stdout)
                self.assertEqual(result.stderr, b"")
                if code:
                    self.assertEqual(json.loads(result.stdout)["error"]["code"], code)

    @SDK_ONLY
    def test_actual_isolated_sdk_cli_doctor_imports_all_pins_without_credentials(self):
        result = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "scripts/host_report_git_orchestration.py"), "--doctor"],
                                env={"PATH": os.defpath, "LANG": "C", "LC_ALL": "C"},
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout)
        value = json.loads(result.stdout)
        self.assertEqual(value["sdk_pins"], tool.SDK_PINS)
        self.assertFalse(value["credentials_read"])
        self.assertFalse(value["live_authorized"])
        self.assertEqual(value["network_calls"], 0)

    def test_kernel_getter_synchronization_error_and_rollback_gates(self):
        provider = tool.KernelClock()

        def getter(pointer):
            value = ctypes.cast(pointer, ctypes.POINTER(tool._NtpTimeval)).contents
            value.time.seconds, value.time.microseconds = START, 0
            value.maxerror, value.esterror = 1000, 1000
            return 0

        provider.getter = getter
        self.assertTrue(provider.sample().trusted)
        for state in (5, -1):
            provider.getter = lambda pointer, state=state: state
            with self.assertRaisesRegex(tool.custody.CustodyError, "ClockUntrusted"):
                provider.sample()
        provider.getter = getter
        provider.previous = (START + 1, time.monotonic())
        with self.assertRaisesRegex(tool.custody.CustodyError, "ClockUntrusted"):
            provider.sample()
        provider.previous = (START - 30, time.monotonic())
        with self.assertRaisesRegex(tool.custody.CustodyError, "ClockUntrusted"):
            provider.sample()

    def test_kernel_error_estimate_and_getter_latency_are_bounded(self):
        for bad_field, bad_value in (("maxerror", 1_000_001), ("esterror", -1), ("microseconds", 1_000_000)):
            with self.subTest(field=bad_field):
                provider = tool.KernelClock()

                def getter(pointer, bad_field=bad_field, bad_value=bad_value):
                    value = ctypes.cast(pointer, ctypes.POINTER(tool._NtpTimeval)).contents
                    value.time.seconds, value.maxerror, value.esterror = START, 1000, 1000
                    setattr(value.time if bad_field == "microseconds" else value, bad_field, bad_value)
                    return 0

                provider.getter = getter
                with self.assertRaisesRegex(tool.custody.CustodyError, "ClockUntrusted"):
                    provider.sample()
        provider = tool.KernelClock()
        def slow_getter(pointer):
            value = ctypes.cast(pointer, ctypes.POINTER(tool._NtpTimeval)).contents
            value.time.seconds, value.maxerror, value.esterror = START, 1000, 1000
            return 0
        provider.getter = slow_getter
        with patch.object(tool.time, "monotonic", side_effect=[0, 2]):
            with self.assertRaisesRegex(tool.custody.CustodyError, "ClockUntrusted"):
                provider.sample()

    @SDK_ONLY
    def test_sdk_lock_and_installed_pin_cannot_be_substituted(self):
        with tempfile.TemporaryDirectory(prefix="costflow-sdk-lock-fixture-") as directory:
            root = Path(directory)
            (root / "requirements").mkdir()
            for name in tool.LOCK_HASHES:
                shutil.copyfile(ROOT / "requirements" / name, root / "requirements" / name)
            with (patch.object(tool, "ROOT", root),
                  patch.object(tool.importlib.metadata, "version", return_value="wrong-version")):
                with self.assertRaisesRegex(tool.custody.CustodyError, "SDKLockRejected"):
                    tool.sdk_models()
            (root / "requirements/tencent-tat-readonly-sdk.txt").write_bytes(b"different lock")
            with patch.object(tool, "ROOT", root):
                with self.assertRaisesRegex(tool.custody.CustodyError, "SDKLockRejected"):
                    tool.sdk_models()

    def test_activation_exact_clean_source_binding_and_owner_file(self):
        with tempfile.TemporaryDirectory(prefix="costflow-source-gate-fixture-") as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()

            def git(*args):
                return subprocess.run([shutil.which("git"), "-c", "core.hooksPath=" + os.devnull,
                                       "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                       "-c", "commit.gpgsign=false", "-C", str(source), *args],
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=10).stdout.decode().strip()

            git("init", "--quiet")
            (source / "source.txt").write_text("Reviewed fixture source\n")
            git("add", "source.txt")
            git("commit", "--quiet", "-m", "Source fixture")
            value = json.loads((ROOT / "deployment/server-reference/host-report-git-custody.activation.template.json").read_text())
            value.update(enabled=True, source_commit=git("rev-parse", "HEAD"), source_tree=git("rev-parse", "HEAD^{tree}"),
                         installation_epoch=EPOCH, anchor_sha="a" * 40)
            value.update({name: "fixture-owner-reference" for name in tool.REFERENCES})
            activation = root / "activation.json"
            activation.write_text(json.dumps(value))
            activation.chmod(0o600)
            with patch.object(tool, "ROOT", source), patch.object(tool, "ACTIVATION", activation):
                self.assertEqual(tool.activation(), value)
                activation.chmod(0o644)
                with self.assertRaisesRegex(tool.custody.CustodyError, "ActivationRejected"):
                    tool.activation()
                activation.chmod(0o600)
                (source / "source.txt").write_text("Unreviewed source\n")
                with self.assertRaisesRegex(tool.custody.CustodyError, "SourceBindingRejected"):
                    tool.activation()
    def test_activation_missing_disabled_symlink_and_bad_binding_closed(self):
        with tempfile.TemporaryDirectory(prefix="costflow-activation-fixture-") as directory:
            path = Path(directory) / "activation.json"
            with patch.object(tool, "ACTIVATION", path):
                with self.assertRaisesRegex(tool.custody.CustodyError, "CustodyActivationBlocked"):
                    tool.activation()
                value = json.loads((ROOT / "deployment/server-reference/host-report-git-custody.activation.template.json").read_text())
                path.write_text(json.dumps(value))
                path.chmod(0o600)
                with self.assertRaisesRegex(tool.custody.CustodyError, "CustodyActivationBlocked"):
                    tool.activation()
                value["enabled"] = True
                path.write_text(json.dumps(value))
                with self.assertRaisesRegex(tool.custody.CustodyError, "ActivationRejected"):
                    tool.activation()
                linked = Path(directory) / "linked.json"
                linked.symlink_to(path)
                with patch.object(tool, "ACTIVATION", linked):
                    with self.assertRaisesRegex(tool.custody.CustodyError, "CustodyActivationBlocked"):
                        tool.activation()


if __name__ == "__main__":
    unittest.main()

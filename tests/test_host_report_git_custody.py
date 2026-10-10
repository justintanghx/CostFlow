"""Real temporary bare Git and retained result models; no network, SDK, DB or root."""

from __future__ import annotations

import ast
import base64
import copy
import importlib.util
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("costflow_custody_test_module", ROOT / "scripts/host_report_git_custody.py")
tool = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = tool
spec.loader.exec_module(tool)

EPOCH = "a" * 32
CUTOVER = 1791630000
START = CUTOVER + tool.report.HOUR_SECONDS


def clock(utc=START, trusted=True):
    return tool.ClockSample(utc, trusted)


def success_reply(utc=START):
    report = {
        "schema": "costflow.read_only_host_inventory.v2", "status": "observed",
        "routine_sha256": tool.report.HELPER_HASH, "instance_id": tool.report.INSTANCE,
        "observed_at": datetime.fromtimestamp(utc, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "host": {"uptime_seconds": 100, "cpu_count": 4, "cpu_sample_seconds": 1,
                 "cpu_percent": 12, "memory_bytes": {"MemTotal": 10000, "MemAvailable": 5000,
                                                     "SwapTotal": 1000, "SwapFree": 900},
                 "root_disk_bytes": {"total": 100000, "available": 90000}},
        "containers": [{"name": name, "image_id": "sha256:" + "a" * 64,
                        "status": "running", "health": "healthy", "cpu_percent": 10,
                        "memory_bytes": {"used": 100, "limit": 1000}}
                       for name in tool.report.CONTAINERS],
        "recovery_metadata": {"status": "not_supplied", "coverage_verified": False},
    }
    document = SimpleNamespace(
        CommandType="SHELL", Username="root", WorkingDirectory="/", Timeout=50,
        OutputCOSBucketUrl="", OutputCOSKeyPrefix="",
        Content=base64.b64encode(tool.report.reader.BODY).decode(),
    )
    result = SimpleNamespace(ExitCode=0, Dropped=0, OutputUrl="", OutputUploadCOSErrorInfo="",
                             Output=base64.b64encode(tool.canonical(report) + b"\n").decode())
    task = SimpleNamespace(InvocationId="inv-synthetic1", InvocationTaskId="invt-synthetic1",
                           CommandId=tool.report.COMMAND, InstanceId=tool.report.INSTANCE,
                           TaskStatus="SUCCESS", CommandDocument=document, TaskResult=result)
    return SimpleNamespace(TotalCount=1, InvocationTaskSet=[task])


class GitCustodyTests(unittest.TestCase):
    def setUp(self):
        self.assertNotEqual(os.geteuid(), 0, "Never run these regressions as actual root")
        network = patch.object(socket, "socket", side_effect=AssertionError("No network or live API"))
        network.start()
        self.addCleanup(network.stop)
        self.temp = tempfile.TemporaryDirectory(prefix="costflow-offline-custody-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "custody.git"
        subprocess.run(["git", "init", "--bare", "--quiet", str(self.repo)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.store = tool.OfflineGit(self.repo, offline_root=self.root)
        self.seed = tool.seed_record(EPOCH, clock(CUTOVER))
        # Fixture-only bootstrap. Product code has no branch/anchor initializer.
        blob = self.store.git("hash-object", "-w", "--stdin", data=tool.canonical(self.seed)).strip()
        tree = self.store.git("mktree", data=b"100644 blob " + blob + b"\t" + tool.STATE_FILE.encode() + b"\n").strip()
        self.anchor = self.store.git("commit-tree", tree.decode(), data=b"Offline approved anchor\n").decode().strip()
        self.store.git("update-ref", tool.REF, self.anchor)
        self.client = self.new_client()

    def new_client(self, store=None):
        return tool.Custody(self.store if store is None else store, epoch=EPOCH, anchor_sha=self.anchor)

    def pending(self):
        self.client.reserve(clock())
        self.client.prepare_invoke(clock())
        self.assertEqual(self.client.invoke_plan(), {"action": "InvokeCommand", "payload": tool.report.invoke_payload()})
        self.client.record_invocation("inv-synthetic1", clock())

    def forbidden(self, code, function, *args):
        with self.assertRaisesRegex(tool.CustodyError, "^" + code + "$"):
            function(*args)

    def test_two_same_parent_reservations_only_one_wins_actual_git_cas(self):
        barrier = threading.Barrier(2)

        class RacingGit(tool.OfflineGit):
            def update_ref(self, **kwargs):
                barrier.wait(timeout=5)
                return super().update_ref(**kwargs)

        clients = [self.new_client(RacingGit(self.repo, offline_root=self.root)) for _ in range(2)]

        def reserve(client):
            try:
                return client.reserve(clock())
            except tool.CustodyError as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, clients))
        winners = [result for result in results if isinstance(result, tool.Snapshot)]
        self.assertEqual(len(winners), 1)
        self.assertEqual([result for result in results if isinstance(result, str)], ["CASConflict"])
        head = self.client.snapshot()
        self.assertEqual(head.sha, winners[0].sha)
        self.assertEqual(head.record["phase"], "reserved")
        self.assertEqual(self.store.parents(head.sha), [self.anchor])

    def test_connector_boundary_has_exact_repo_lease_and_force_false(self):
        state = copy.deepcopy(self.seed)
        state.update(phase="reserved", sequence=1, request_id="b" * 32, executor_id="c" * 32,
                     reserved_at=START, updated_at=START)
        sha = self.store.child(self.anchor, state)
        proposal = tool.Proposal(self.anchor, sha, state)
        self.assertEqual(self.store.connector_update_request(proposal), {
            "repository_full_name": "justintanghx/CostFlow", "branch_name": tool.BRANCH,
            "sha": sha, "expected_sha": self.anchor, "force": False,
        })
        commit = self.store.connector_commit_request(proposal)
        self.assertEqual(commit["parent_sha"], self.anchor)
        self.assertEqual(commit["additional_parent_shas"], [])
        self.assertEqual(commit["repository_full_name"], tool.REPOSITORY)
        self.assertTrue(tool.hex_value(commit["tree_sha"], 40))
        self.store.update_ref(sha=sha, expected_sha=self.anchor, force=False)
        with self.assertRaisesRegex(tool.CustodyError, "CASConflict"):
            self.store.update_ref(sha=sha, expected_sha=self.anchor, force=False)
        with self.assertRaisesRegex(tool.CustodyError, "ParentRejected"):
            self.store.update_ref(sha=sha, expected_sha=self.anchor, force=True)

    def test_unknown_reservation_write_requires_exact_read_only_confirmation(self):
        real = self.store.update_ref

        def accepted_then_lost(**kwargs):
            real(**kwargs)
            raise TimeoutError("No raw exception may be retained")

        with patch.object(self.store, "update_ref", side_effect=accepted_then_lost) as boundary:
            with self.assertRaises(tool.WriteUncertain) as result:
                self.client.reserve(clock())
            proposal = result.exception.proposal
            self.forbidden("InvocationNotOwned", self.client.prepare_invoke, clock())
            self.forbidden("WriteUnconfirmed", self.client.reserve, clock())
            confirmed = self.client.confirm(proposal)
            self.assertEqual(confirmed.record["request_id"], proposal.record["request_id"])
            self.assertEqual(boundary.call_count, 1)
        self.client.prepare_invoke(clock())
        self.client.invoke_plan()

    def test_unaccepted_unknown_write_never_retries_or_grants_invoke(self):
        with patch.object(self.store, "update_ref", side_effect=TimeoutError()) as boundary:
            with self.assertRaises(tool.WriteUncertain) as result:
                self.client.reserve(clock())
            self.forbidden("WriteUnconfirmed", self.client.confirm, result.exception.proposal)
            self.forbidden("InvocationNotOwned", self.client.prepare_invoke, clock())
            self.forbidden("InvocationNotOwned", self.client.invoke_plan)
            self.assertEqual(boundary.call_count, 1)
        self.assertEqual(self.store.head(), self.anchor)

    def test_unknown_claim_write_can_confirm_only_in_original_process(self):
        self.client.reserve(clock())
        real = self.store.update_ref

        def lost(**kwargs):
            real(**kwargs)
            raise OSError()

        with patch.object(self.store, "update_ref", side_effect=lost) as boundary:
            with self.assertRaises(tool.WriteUncertain) as result:
                self.client.prepare_invoke(clock())
            self.forbidden("InvocationNotOwned", self.client.invoke_plan)
            self.client.confirm(result.exception.proposal)
            self.client.invoke_plan()
            self.assertEqual(boundary.call_count, 1)
        successor = self.new_client()
        self.forbidden("InvocationNotOwned", successor.invoke_plan)
        self.forbidden("InvocationNotOwned", successor.prepare_invoke, clock())

    def test_unknown_invoke_is_durably_blocked_and_never_expires(self):
        self.client.reserve(clock())
        self.client.prepare_invoke(clock())
        self.client.invoke_plan()
        # Simulate an API response lost after the one-use plan was consumed.
        self.assertEqual(self.client.snapshot().record["phase"], "invoke_reserved")
        for client in (self.client, self.new_client()):
            self.forbidden("InvocationNotOwned", client.invoke_plan)
            self.forbidden("InvocationNotOwned", client.prepare_invoke, clock(START + 365 * 86400))
            self.forbidden("RequestUnresolved", client.reserve, clock(START + 365 * 86400))
            self.forbidden("UnknownSubmissionBlocked", client.poll_plan)

    def test_paused_owner_is_not_taken_over_after_reservation_age(self):
        self.client.reserve(clock())
        successor = self.new_client()
        self.forbidden("RequestUnresolved", successor.reserve, clock(START + 86400))
        self.forbidden("InvocationNotOwned", successor.prepare_invoke, clock(START + 86400))
        # The old owner can resume; no second client's reservation replaced it.
        self.client.prepare_invoke(clock(START + 86400))
        self.client.invoke_plan()

    def test_known_invocation_recovers_query_after_losing_entire_client_workspace(self):
        self.pending()
        successor = self.new_client()
        with patch.object(self.store, "update_ref", side_effect=AssertionError("Query must not write")):
            self.assertEqual(successor.poll_plan(), {
                "action": "DescribeInvocationTasks", "payload": tool.report.task_payload("inv-synthetic1"),
            })
            self.forbidden("InvocationNotOwned", successor.invoke_plan)
            self.forbidden("InvocationNotOwned", successor.prepare_invoke, clock())
            self.forbidden("RequestUnresolved", successor.reserve, clock(START + 86400))
            self.forbidden("TerminalNotOwned", successor.finish, success_reply(), clock())

    def test_unknown_write_of_known_response_never_resubmits(self):
        self.client.reserve(clock())
        self.client.prepare_invoke(clock())
        self.client.invoke_plan()
        real = self.store.update_ref

        def lost(**kwargs):
            real(**kwargs)
            raise TimeoutError()

        with patch.object(self.store, "update_ref", side_effect=lost):
            with self.assertRaises(tool.WriteUncertain) as result:
                self.client.record_invocation("inv-synthetic1", clock())
            self.forbidden("InvocationNotOwned", self.client.invoke_plan)
            self.client.confirm(result.exception.proposal)
        self.assertEqual(self.new_client().poll_plan()["action"], "DescribeInvocationTasks")

    def test_success_allows_new_request_same_installation_after_terminal_plus_hour(self):
        self.pending()
        completed = self.client.finish(success_reply(), clock(START + 10))
        self.assertEqual(completed.record["phase"], "completed")
        self.assertEqual(completed.record["installation_epoch"], EPOCH)
        self.assertEqual(completed.record["history_continuity"], "broken")
        self.forbidden("HourlyLimit", self.client.reserve, clock(START + 3600))
        self.forbidden("HourlyLimit", self.client.reserve, clock(START + 3609))
        next_request = self.client.reserve(clock(START + 3610))
        self.assertEqual(next_request.record["sequence"], 2)
        self.assertNotEqual(next_request.record["request_id"], completed.record["request_id"])
        self.assertEqual(next_request.record["installation_epoch"], EPOCH)
        self.client.prepare_invoke(clock(START + 3610))
        self.client.invoke_plan()

    def test_reservation_and_submission_time_are_distinct_for_resumed_owner(self):
        self.client.reserve(clock())
        self.client.prepare_invoke(clock(START + 86400))
        state = self.client.snapshot().record
        self.assertEqual(state["reserved_at"], START)
        self.assertEqual(state["submitted_at"], START + 86400)
        self.client.invoke_plan()
        self.client.record_invocation("inv-synthetic1", clock(START + 86400))
        self.assertEqual(self.client.finish(success_reply(START + 86400), clock(START + 86400)).record["phase"], "completed")

    def test_terminal_is_durably_blocked_before_retained_validator_runs(self):
        self.pending()
        real = tool.report.validate_report

        def validate(*args):
            state = self.new_client().snapshot().record
            self.assertEqual((state["phase"], state["reason"]), ("blocked", "terminal_unvalidated"))
            self.forbidden("RequestUnresolved", self.new_client().reserve, clock(START + 86400))
            return real(*args)

        with patch.object(tool.report, "validate_report", side_effect=validate) as validator:
            self.assertEqual(self.client.finish(success_reply(), clock()).record["phase"], "completed")
            self.assertEqual(validator.call_count, 1)

    def test_confirmation_read_failure_after_write_keeps_pending_proposal(self):
        real = self.store.update_ref

        def accepted(**kwargs):
            real(**kwargs)
            # Only the next confirmation read fails, after the actual Git update.
            self.store.head = lambda: (_ for _ in ()).throw(TimeoutError())

        with patch.object(self.store, "update_ref", side_effect=accepted):
            with self.assertRaises(tool.WriteUncertain) as result:
                self.client.reserve(clock())
        del self.store.head
        self.forbidden("InvocationNotOwned", self.client.prepare_invoke, clock())
        self.client.confirm(result.exception.proposal)
        self.client.prepare_invoke(clock())

    def test_failed_terminal_and_output_rejection_remain_blocked(self):
        for failure in ("failed", "dropped", "output_url", "wrong_body", "bad_report"):
            with self.subTest(failure=failure):
                # Each variant uses an independent genuine Git fixture.
                case = GitCustodyTests(methodName="runTest")
                case.setUp()
                try:
                    case.pending()
                    response = success_reply()
                    task = response.InvocationTaskSet[0]
                    if failure == "failed":
                        task.TaskStatus = "FAILED"
                    elif failure == "dropped":
                        task.TaskResult.Dropped = 1
                    elif failure == "output_url":
                        task.TaskResult.OutputUrl = "https://example.invalid/forbidden"
                    elif failure == "wrong_body":
                        task.CommandDocument.Content = "d3Jvbmc="
                    else:
                        task.TaskResult.Output = "e30K"
                    case.forbidden("TerminalRejected", case.client.finish, response, clock())
                    state = case.client.snapshot().record
                    self.assertEqual((state["phase"], state["reason"]), ("blocked", "terminal_rejected"))
                    case.forbidden("RequestUnresolved", case.new_client().reserve, clock(START + 86400))
                finally:
                    case.doCleanups()

    def test_wrong_task_scope_is_rejected_before_any_output_read_or_write(self):
        self.pending()
        before = self.store.head()
        response = success_reply()
        response.InvocationTaskSet[0].CommandId = "cmd-unrelated"
        with patch.object(tool.report, "validate_report", side_effect=AssertionError("No unrelated output")):
            self.forbidden("TaskRejected", self.client.finish, response, clock())
        self.assertEqual(self.store.head(), before)

    def test_clock_trust_types_rollback_and_hourly_boundary(self):
        before = self.store.head()
        for sample in (clock(START, False), clock(START - 1), clock(True), clock(-1),
                       clock(START + 30 * 365 * 86400, False)):
            with self.subTest(sample=sample):
                code = "HourlyLimit" if sample.utc_seconds == START - 1 else "ClockUntrusted"
                self.forbidden(code, self.client.reserve, sample)
                self.assertEqual(self.store.head(), before)
        self.client.reserve(clock())
        self.forbidden("ClockUntrusted", self.client.prepare_invoke, clock(START - 1))

    def test_wrong_operation_hash_or_epoch_stops_even_with_a_valid_git_commit(self):
        for field, value in (("operation_sha256", "0" * 64), ("installation_epoch", "b" * 32)):
            with self.subTest(field=field):
                state = copy.deepcopy(self.seed)
                state[field] = value
                bad = self.store.child(self.anchor, state)
                self.store.git("update-ref", tool.REF, bad, self.anchor)
                self.forbidden("LedgerRejected", self.new_client().snapshot)
                # Fixture corruption restore; adapter has no repair path.
                self.store.git("update-ref", tool.REF, self.anchor, bad)

    def test_observed_ref_rewind_missing_and_symbolic_refs_stop(self):
        reserved = self.client.reserve(clock())
        self.store.git("update-ref", tool.REF, self.anchor, reserved.sha)  # Corruption fixture only.
        self.forbidden("RefRewritten", self.client.snapshot)
        self.store.git("update-ref", "-d", tool.REF, self.anchor)  # Corruption fixture only.
        self.forbidden("GitUnavailable", self.new_client().snapshot)
        self.store.git("symbolic-ref", tool.REF, "refs/heads/unrelated")
        self.forbidden("RefRejected", self.new_client().snapshot)

    def test_unrelated_anchor_merge_and_extra_tree_are_rejected(self):
        state = copy.deepcopy(self.seed)
        state.update(phase="reserved", sequence=1, request_id="b" * 32, executor_id="c" * 32,
                     reserved_at=START, updated_at=START)
        child = self.store.child(self.anchor, state)
        tree = self.store.git("rev-parse", child + "^{tree}").decode().strip()
        unrelated = self.store.git("commit-tree", tree, data=b"Unrelated\n").decode().strip()
        self.store.git("update-ref", tool.REF, unrelated, self.anchor)
        self.forbidden("RefRewritten", self.new_client().snapshot)
        merge = self.store.git("commit-tree", tree, "-p", self.anchor, "-p", unrelated,
                               data=b"Forbidden merge\n").decode().strip()
        self.store.git("update-ref", tool.REF, merge, unrelated)
        self.forbidden("ParentRejected", self.new_client().snapshot)
        blob = self.store.git("hash-object", "-w", "--stdin", data=b"workflow\n").strip()
        extra_tree = self.store.git("mktree", data=b"100644 blob " + blob + b"\tworkflow.yml\n").strip()
        extra = self.store.git("commit-tree", extra_tree.decode(), "-p", self.anchor,
                               data=b"Forbidden tree\n").decode().strip()
        self.store.git("update-ref", tool.REF, extra, merge)
        self.forbidden("TreeRejected", self.new_client().snapshot)

    def test_oversized_duplicate_key_and_history_budget_stop_without_reset(self):
        for raw in (b" " * (tool.MAX_STATE_BYTES + 1), b'{"schema":"one","schema":"two"}'):
            with self.subTest(raw_bytes=len(raw)):
                blob = self.store.git("hash-object", "-w", "--stdin", data=raw).strip()
                tree = self.store.git("mktree", data=b"100644 blob " + blob + b"\t" + tool.STATE_FILE.encode() + b"\n").strip()
                bad = self.store.git("commit-tree", tree.decode(), "-p", self.anchor,
                                     data=b"Corrupt fixture\n").decode().strip()
                self.store.git("update-ref", tool.REF, bad, self.anchor)
                self.forbidden("LedgerRejected", self.new_client().snapshot)
                self.store.git("update-ref", tool.REF, self.anchor, bad)
        self.client.reserve(clock())
        self.client.prepare_invoke(clock())
        before = self.store.head()
        with patch.object(tool, "MAX_OFFLINE_HISTORY", 1):
            self.forbidden("HistoryBudget", self.new_client().snapshot)
        self.assertEqual(self.store.head(), before)

    def test_live_boundary_is_closed_and_linux_collection_registration_retained(self):
        for args in ((), (self.store,)):
            self.forbidden("LiveCustodyDisabled", tool.live_custody, *args)
        parsed = ast.parse((ROOT / "scripts/ci_postgres_partition.py").read_text())
        assignment = next(x for x in parsed.body if isinstance(x, ast.Assign)
                          and any(isinstance(y, ast.Name) and y.id == "LINUX_OWNER_MODULES" for y in x.targets))
        self.assertIn("tests/test_host_report_git_custody.py", ast.literal_eval(assignment.value.args[0]))
        self.assertEqual(self.store.head(), self.anchor)


if __name__ == "__main__":
    unittest.main()

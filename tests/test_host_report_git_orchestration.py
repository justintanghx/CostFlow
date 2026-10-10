"""Executable tool bridge and fixed TAT path against non-root temporary bare Git.

No live SDK, credentials, actual state ref, Docker, DB or network. The bridge
implements the available tool signatures using actual local Git object/ref I/O.
"""

from __future__ import annotations

import ast
import base64
import copy
import hashlib
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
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


tool = load("costflow_git_report_test", ROOT / "scripts/host_report_git_orchestration.py")
fixtures = load("costflow_git_report_fixtures", ROOT / "tests/test_host_report_git_custody.py")
EPOCH, CUTOVER, START = fixtures.EPOCH, fixtures.CUTOVER, fixtures.START


def clock(utc=START):
    return tool.custody.ClockSample(utc, True)


def settings():
    command = SimpleNamespace(
        CommandId=tool.report.COMMAND, CommandName="costflow-host-report-v2", CommandType="SHELL",
        Username="root", WorkingDirectory="/", Timeout=50, EnableParameter=False,
        DefaultParameters="", DefaultParameterConfs=[], OutputCOSBucketUrl="", OutputCOSKeyPrefix="",
        Content=base64.b64encode(tool.report.reader.BODY).decode(),
    )
    return SimpleNamespace(TotalCount=1, CommandSet=[command])


def reply(utc=START, status="SUCCESS", task_id="invt-synthetic1"):
    value = fixtures.success_reply(utc)
    value.InvocationTaskSet[0].TaskStatus = status
    value.InvocationTaskSet[0].InvocationTaskId = task_id
    value.RequestId = "synthetic-request"
    return value


class Request:
    def from_json_string(self, value):
        self.payload = json.loads(value)


MODELS = SimpleNamespace(**{action + "Request": Request for action in
                           ("DescribeCommands", "InvokeCommand", "DescribeInvocationTasks")})


class BareToolBridge:
    """Real Git SHAs at each supported tool boundary, with lost-response injection."""

    def __init__(self, local):
        self.local = local
        self.calls = []
        self.fault = None
        self.failed = False
        self.fail_read = False
        self.bad_commit = False

    def __call__(self, name, args):
        self.calls.append((name, copy.deepcopy(args)))
        short = name.removeprefix("mcp__codex_apps__github_")
        assert name == tool.TOOLS[short]
        if short == "fetch":
            assert set(args) == {"url"} and args["url"].startswith(tool.API + "/git/")
            suffix = args["url"][len(tool.API):]
            if suffix == "/git/ref/heads/" + tool.custody.BRANCH:
                if self.fail_read:
                    self.fail_read = False
                    raise TimeoutError("private provider diagnostic must never be rendered")
                result = {"ref": tool.custody.REF, "object": {"type": "commit", "sha": self.local.head()}}
            elif suffix.startswith("/git/commits/"):
                sha = suffix.removeprefix("/git/commits/")
                tree = self.local.git("rev-parse", sha + "^{tree}").decode().strip()
                result = {"sha": sha, "tree": {"sha": tree},
                          "parents": [{"sha": p} for p in self.local.parents(sha)]}
            elif suffix.startswith("/git/trees/"):
                sha = suffix.removeprefix("/git/trees/")
                rows = []
                for entry in self.local.git("ls-tree", "-z", sha).split(b"\0"):
                    if entry:
                        metadata, path = entry.split(b"\t")
                        mode, kind, oid = metadata.decode().split(" ")
                        rows.append({"path": path.decode(), "mode": mode, "type": kind, "sha": oid,
                                     "size": int(self.local.git("cat-file", "-s", oid))})
                result = {"sha": sha, "tree": rows, "truncated": False}
            else:
                assert suffix.startswith("/git/blobs/")
                sha = suffix.removeprefix("/git/blobs/")
                result = self.local.git("cat-file", "blob", sha).decode("ascii")
        else:
            assert args["repository_full_name"] == tool.custody.REPOSITORY
            if short == "create_blob":
                assert args["encoding"] == "utf-8"
                sha = self.local.git("hash-object", "-w", "--stdin", data=args["content"].encode()).decode().strip()
                result = {"sha": sha}
            elif short == "create_tree":
                assert args["base_tree_sha"] is None and len(args["tree_elements"]) == 1
                row = args["tree_elements"][0]
                assert (row["path"], row["mode"], row["type"]) == (tool.custody.STATE_FILE, "100644", "blob")
                raw = b"100644 blob " + row["sha"].encode() + b"\t" + row["path"].encode() + b"\n"
                result = {"sha": self.local.git("mktree", data=raw).decode().strip()}
            elif short == "create_commit":
                assert args["additional_parent_shas"] == []
                sha = self.local.git("commit-tree", args["tree_sha"], "-p", args["parent_sha"],
                                     data=args["message"].encode()).decode().strip()
                result = {"sha": self.local.head() if self.bad_commit else sha}
            else:
                assert short == "update_ref" and args["branch_name"] == tool.custody.BRANCH
                assert args["force"] is False
                phase = self.local.record(args["sha"])["phase"]
                fault = self.fault and self.fault[0] == phase and not self.failed
                if fault and self.fault[1] == "before":
                    self.failed = True
                    raise TimeoutError("unconfirmed write")
                self.local.update_ref(sha=args["sha"], expected_sha=args["expected_sha"], force=False)
                if fault:
                    self.failed = True
                    if self.fault[1] == "readback":
                        self.fail_read = True
                    else:
                        raise TimeoutError("accepted but response lost")
                result = {"ref": tool.custody.REF, "object": {"type": "commit", "sha": self.local.head()}}
        content = result if type(result) is str else json.dumps(result)
        return {"isError": False, "structuredContent": {"content": content}}

    def mutations(self):
        return [(name, args) for name, args in self.calls if name != tool.TOOLS["fetch"]]


class FakeTAT:
    def __init__(self, protocol, store, replies=None):
        self.protocol, self.store = protocol, store
        self.settings = settings()
        self.replies = list(replies or [reply()])
        self.actions = []
        self.invoke_error = None

    def call(self, action, request):
        self.protocol.consume()  # Same consumption point as make_client's guarded send.
        self.actions.append(action)
        assert self.protocol.action == action and request.payload == self.protocol.payload
        if action == "DescribeCommands":
            return self.settings
        if action == "InvokeCommand":
            assert self.store.record(self.store.head())["phase"] == "invoke_reserved"
            assert self.actions.count(action) == 1
            if self.invoke_error:
                raise self.invoke_error
            return SimpleNamespace(InvocationId="inv-synthetic1")
        assert self.store.record(self.store.head())["phase"] == "pending"
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]

    def DescribeCommands(self, request):
        return self.call("DescribeCommands", request)

    def InvokeCommand(self, request):
        return self.call("InvokeCommand", request)

    def DescribeInvocationTasks(self, request):
        return self.call("DescribeInvocationTasks", request)


class GitReportOrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.assertNotEqual(os.geteuid(), 0)
        self.network = patch.object(socket, "socket", side_effect=AssertionError("No network"))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.temp = tempfile.TemporaryDirectory(prefix="costflow-git-report-")
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        path = root / "state.git"
        subprocess.run(["git", "init", "--bare", "--quiet", str(path)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.local = tool.custody.OfflineGit(path, offline_root=root)
        seed = tool.custody.seed_record(EPOCH, clock(CUTOVER))
        blob = self.local.git("hash-object", "-w", "--stdin", data=tool.custody.canonical(seed)).strip()
        tree = self.local.git("mktree", data=b"100644 blob " + blob + b"\t" + tool.custody.STATE_FILE.encode() + b"\n").strip()
        self.anchor = self.local.git("commit-tree", tree.decode(), data=b"Fixture only anchor\n").decode().strip()
        self.local.git("update-ref", tool.custody.REF, self.anchor)
        self.bridge = BareToolBridge(self.local)
        # Patching the source gate is confined to local fixture tests, never activation.
        with patch.object(tool, "LIVE_CONNECTION_ENABLED", True):
            self.store = tool.GitHubToolStore(self.bridge, authorized=True)
        self.owner = self.owner_for(self.store)
        self.protocol = tool.report.Protocol()
        self.client = FakeTAT(self.protocol, self.local)
        self.sleeps = []

    def owner_for(self, store):
        return tool.custody.Custody(store, epoch=EPOCH, anchor_sha=self.anchor)

    def run_report(self, utc=START):
        return tool.run_fixed_report(self.owner, self.client, MODELS, self.protocol,
                                     lambda: clock(utc), sleep=self.sleeps.append)

    def test_real_tool_signatures_return_actual_git_objects_and_complete_report(self):
        result = self.run_report()
        self.assertEqual(result["result"], "success", result)
        state = self.owner.snapshot()
        self.assertEqual(state.record["phase"], "completed")
        self.assertEqual(state.sha, self.local.head())
        self.assertEqual(state.record["report_sha256"],
                         hashlib.sha256(tool.custody.canonical(result['report'])).hexdigest())
        self.assertNotIn("report", self.local.record(state.sha))
        self.assertEqual(self.client.actions, ["DescribeCommands", "InvokeCommand", "DescribeInvocationTasks"])
        updates = [args for name, args in self.bridge.calls if name == tool.TOOLS["update_ref"]]
        self.assertEqual(len(updates), 5)
        for args in updates:
            self.assertEqual(self.local.parents(args["sha"]), [args["expected_sha"]])
            self.assertIs(args["force"], False)

    def test_default_live_gate_refuses_before_factory_bridge_or_clock_io(self):
        def forbidden(*_args, **_kwargs):
            self.fail("No live I/O")
        with self.assertRaisesRegex(tool.custody.CustodyError, '^LiveCustodyDisabled$'):
            tool.live_fixed_report(authorized=True, bridge=forbidden, client_factory=forbidden, clock=forbidden)
        with self.assertRaisesRegex(tool.custody.CustodyError, '^LiveCustodyDisabled$'):
            tool.GitHubToolStore(forbidden, authorized=True)
        with patch.object(tool, "LIVE_CONNECTION_ENABLED", True):
            with self.assertRaisesRegex(tool.custody.CustodyError, '^LiveCustodyDisabled$'):
                tool.live_fixed_report(bridge=forbidden, client_factory=forbidden, clock=forbidden)
        self.assertEqual(self.bridge.calls, [])

    def test_definition_mismatch_stops_before_reservation_or_invoke(self):
        self.client.settings.CommandSet[0].EnableParameter = True
        result = self.run_report()
        self.assertEqual(result["error"]["code"], "SettingsRejected")
        self.assertEqual(self.local.head(), self.anchor)
        self.assertEqual(self.bridge.mutations(), [])
        self.assertEqual(self.client.actions, ["DescribeCommands"])

    def test_unknown_reservation_or_prepare_write_never_invokes_or_retries(self):
        for phase in ("reserved", "invoke_reserved"):
            for when in ("before", "after", "readback"):
                with self.subTest(phase=phase, when=when):
                    case = GitReportOrchestrationTests(methodName="runTest")
                    case.setUp()
                    try:
                        case.bridge.fault = (phase, when)
                        result = case.run_report()
                        self.assertEqual(result["error"]["code"], "WriteUnconfirmed")
                        self.assertEqual(case.client.actions, ["DescribeCommands"])
                        proposal = case.owner.unconfirmed
                        self.assertIsNotNone(proposal)
                        writes = len(case.bridge.mutations())
                        if when == "before":
                            with self.assertRaises(tool.custody.CustodyError):
                                case.owner.confirm(proposal)
                        else:
                            case.owner.confirm(proposal)
                            if phase == "invoke_reserved":
                                self.assertEqual(case.owner.invoke_plan()["action"], "InvokeCommand")
                                with self.assertRaises(tool.custody.CustodyError):
                                    case.owner.invoke_plan()
                        self.assertEqual(len(case.bridge.mutations()), writes)
                        successor = case.owner_for(case.store)
                        with self.assertRaises(tool.custody.CustodyError):
                            successor.invoke_plan()
                    finally:
                        case.doCleanups()

    def test_unknown_invoke_stays_reserved_and_new_process_cannot_adopt(self):
        self.client.invoke_error = TimeoutError("private accepted response was lost")
        result = self.run_report()
        self.assertEqual(result["result"], "error")
        self.assertNotIn("private", json.dumps(result))
        state = self.owner.snapshot().record
        self.assertEqual(state["phase"], "invoke_reserved")
        self.assertIsNone(state["invocation_id"])
        self.assertEqual(self.client.actions.count("InvokeCommand"), 1)
        with self.assertRaises(tool.custody.CustodyError):
            self.owner.invoke_plan()
        successor = self.owner_for(self.store)
        with self.assertRaises(tool.custody.CustodyError):
            successor.reserve(clock(START + 86400))
        with self.assertRaisesRegex(tool.custody.CustodyError, '^UnknownSubmissionBlocked$'):
            successor.poll_plan()

    def test_record_invocation_write_loss_preserves_known_id_without_second_invoke(self):
        self.bridge.fault = ("pending", "after")
        result = self.run_report()
        self.assertEqual(result["error"]["code"], "WriteUnconfirmed")
        self.assertEqual(result["invocation_id"], "inv-synthetic1")
        self.owner.confirm(self.owner.unconfirmed)
        successor = self.owner_for(self.store)
        self.assertEqual(successor.poll_plan()["payload"], tool.report.task_payload("inv-synthetic1"))
        with self.assertRaises(tool.custody.CustodyError):
            successor.finish(reply(), clock())
        self.assertEqual(self.client.actions.count("InvokeCommand"), 1)
        self.assertEqual(self.client.actions.count("DescribeInvocationTasks"), 0)

    def test_terminal_block_and_completion_write_loss_never_reports_success(self):
        for phase in ("blocked", "completed"):
            with self.subTest(phase=phase):
                case = GitReportOrchestrationTests(methodName="runTest")
                case.setUp()
                try:
                    case.bridge.fault = (phase, "readback")
                    result = case.run_report()
                    self.assertEqual(result["error"]["code"], "WriteUnconfirmed")
                    self.assertNotIn("report", result)
                    self.assertEqual(case.local.record(case.local.head())["phase"], phase)
                    case.owner.confirm(case.owner.unconfirmed)
                    self.assertEqual(case.client.actions.count("InvokeCommand"), 1)
                finally:
                    case.doCleanups()

    def test_confirmation_rereads_new_object_after_update_despite_creation_cache(self):
        base = self.bridge
        updated = False

        def changed_readback(name, args):
            nonlocal updated
            result = base(name, args)
            if name == tool.TOOLS['update_ref']:
                updated = True
            if updated and '/git/blobs/' in args.get('url', ''):
                result['structuredContent']['content'] += ' '
            return result

        with patch.object(tool, 'LIVE_CONNECTION_ENABLED', True):
            self.store = tool.GitHubToolStore(changed_readback, authorized=True)
        self.owner = self.owner_for(self.store)
        result = self.run_report()
        self.assertEqual(result['error']['code'], 'WriteUnconfirmed')
        self.assertEqual(self.local.record(self.local.head())['phase'], 'reserved')
        self.assertEqual(self.client.actions, ['DescribeCommands'])
        self.assertIsNotNone(self.owner.unconfirmed)

    def test_failure_output_secret_and_wrong_scope_keep_custody_blocked(self):
        for failure in ("failed", "dropped", "wrong_scope", "secret"):
            with self.subTest(failure=failure):
                case = GitReportOrchestrationTests(methodName="runTest")
                case.setUp()
                try:
                    terminal = reply()
                    if failure == "failed":
                        terminal.InvocationTaskSet[0].TaskStatus = "FAILED"
                    elif failure == "dropped":
                        terminal.InvocationTaskSet[0].TaskResult.Dropped = 1
                    elif failure == "wrong_scope":
                        terminal.InvocationTaskSet[0].CommandId = "cmd-unrelated"
                    case.client.replies = [terminal]
                    result = tool.run_fixed_report(case.owner, case.client, MODELS, case.protocol, clock,
                                                   secrets=("healthy",) if failure == "secret" else (),
                                                   sleep=case.sleeps.append)
                    self.assertEqual(result["result"], "error")
                    state = case.owner.snapshot().record
                    self.assertEqual(state["phase"], "pending" if failure == "wrong_scope" else "blocked")
                    if failure != "wrong_scope":
                        self.assertEqual(state["reason"], "terminal_rejected")
                    with self.assertRaises(tool.custody.CustodyError):
                        case.owner_for(case.store).reserve(clock(START + 86400))
                finally:
                    case.doCleanups()

    def test_poll_limit_retains_twelve_polls_eleven_five_second_waits(self):
        self.client.replies = [reply(status="RUNNING")]
        result = self.run_report()
        self.assertEqual(result["error"]["code"], "PollLimit")
        self.assertEqual(self.protocol.counts, {"DescribeCommands": 1, "InvokeCommand": 1,
                                             "DescribeInvocationTasks": 12})
        self.assertEqual(self.sleeps, [5] * 11)
        self.assertEqual(self.owner.snapshot().record["phase"], "pending")

    def test_task_identity_switch_and_unrelated_output_are_rejected(self):
        self.client.replies = [reply(status="RUNNING"), reply(task_id="invt-different")]
        result = self.run_report()
        self.assertEqual(result["error"]["code"], "TaskRejected")
        self.assertEqual(self.owner.snapshot().record["phase"], "pending")

    def test_returned_commit_must_match_actual_parent_and_state_before_ref_update(self):
        self.bridge.bad_commit = True
        result = self.run_report()
        self.assertEqual(result["result"], "error")
        self.assertEqual(self.local.head(), self.anchor)
        self.assertEqual(self.client.actions, ["DescribeCommands"])
        self.assertFalse(any(name == tool.TOOLS["update_ref"] for name, _args in self.bridge.calls))

    def test_tool_backed_contenders_have_one_actual_git_cas_winner(self):
        barrier = threading.Barrier(2)
        local = self.local

        class ContenderBridge(BareToolBridge):
            def __call__(self, name, args):
                if name == tool.TOOLS['update_ref']:
                    barrier.wait(timeout=5)
                return super().__call__(name, args)

        with patch.object(tool, 'LIVE_CONNECTION_ENABLED', True):
            stores = [tool.GitHubToolStore(ContenderBridge(local), authorized=True) for _ in range(2)]
        owners = [self.owner_for(store) for store in stores]

        def reserve(owner):
            try:
                return owner.reserve(clock())
            except tool.custody.CustodyError as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(reserve, owners))
        self.assertEqual(sum(isinstance(item, tool.custody.Snapshot) for item in results), 1)
        self.assertEqual([item for item in results if isinstance(item, str)], ['CASConflict'])
        self.assertEqual(self.local.parents(self.local.head()), [self.anchor])

    def test_tool_object_bounds_and_provider_errors_stop_without_mutation(self):
        for bad in ('wrong_ref', 'truncated_tree', 'tree_mode', 'size_limit', 'blob_hash', 'provider_error'):
            with self.subTest(bad=bad):
                base = BareToolBridge(self.local)

                def corrupt(name, args, base=base, bad=bad):
                    result = base(name, args)
                    content = result['structuredContent']['content']
                    if '/git/ref/' in args.get('url', '') and bad == 'wrong_ref':
                        value = json.loads(content)
                        value['ref'] = 'refs/heads/main'
                        result['structuredContent']['content'] = json.dumps(value)
                    if '/git/trees/' in args.get('url', '') and bad in ('truncated_tree', 'tree_mode', 'size_limit'):
                        value = json.loads(content)
                        if bad == 'truncated_tree':
                            value['truncated'] = True
                        elif bad == 'tree_mode':
                            value['tree'][0]['mode'] = '120000'
                        else:
                            value['tree'][0]['size'] = tool.custody.MAX_STATE_BYTES + 1
                        result['structuredContent']['content'] = json.dumps(value)
                    if '/git/blobs/' in args.get('url', '') and bad == 'blob_hash':
                        result['structuredContent']['content'] = content + ' '
                    if bad == 'provider_error':
                        return {'isError': True, 'content': [{'type': 'text', 'text': 'private provider error'}]}
                    return result

                with patch.object(tool, 'LIVE_CONNECTION_ENABLED', True):
                    store = tool.GitHubToolStore(corrupt, authorized=True)
                with self.assertRaises(tool.custody.CustodyError):
                    self.owner_for(store).reserve(clock())
                self.assertEqual(self.local.head(), self.anchor)
                self.assertEqual(base.mutations(), [])

    def test_expired_transport_budget_after_permit_never_dispatches_invoke(self):
        calls = 0

        def expiring_clock():
            nonlocal calls
            calls += 1
            if calls == 2:
                self.protocol.deadline = 0
            return clock()

        result = tool.run_fixed_report(self.owner, self.client, MODELS, self.protocol, expiring_clock,
                                       sleep=self.sleeps.append)
        self.assertEqual(result['error']['code'], 'ReportDeadline')
        self.assertEqual(self.client.actions, ['DescribeCommands'])
        self.assertEqual(self.owner.snapshot().record['phase'], 'invoke_reserved')
        self.assertTrue(self.owner.permit_consumed)

    def test_forked_claimant_cannot_reserve_prepare_consume_record_or_finish(self):
        self.owner.reserve(clock())
        self.owner.prepare_invoke(clock())
        with patch.object(tool.custody.os, "getpid", return_value=os.getpid() + 1):
            for method, args in ((self.owner.reserve, (clock(),)), (self.owner.prepare_invoke, (clock(),)),
                                 (self.owner.invoke_plan, ()), (self.owner.record_invocation, ("inv-synthetic1", clock())),
                                 (self.owner.finish, (reply(), clock()))):
                with self.subTest(method=method.__name__):
                    with self.assertRaisesRegex(tool.custody.CustodyError, '^InvocationNotOwned$'):
                        method(*args)
        self.assertFalse(self.owner.permit_consumed)

    def test_same_epoch_and_fixed_helper_support_later_successful_request(self):
        self.assertEqual(self.run_report()["result"], "success")
        self.owner = self.owner_for(self.store)
        self.protocol = tool.report.Protocol()
        self.client = FakeTAT(self.protocol, self.local, [reply(START + 3600)])
        self.assertEqual(self.run_report(START + 3600)["result"], "success")
        state = self.owner.snapshot().record
        self.assertEqual((state["sequence"], state["installation_epoch"]), (2, EPOCH))
        self.assertEqual(tool.report.HELPER_HASH,
                         '13d581e1267786686892eb89667334473622715cf587fd4f2770191d78c02f6e')

    def test_expanded_protocol_binding_or_poll_budget_is_rejected_without_io(self):
        for protocol in (tool.report.Protocol(binding=object()), tool.report.Protocol(max_polls=13)):
            with self.subTest(protocol=protocol):
                self.protocol = protocol
                result = self.run_report()
                self.assertEqual(result["error"]["code"], "ScopeRejected")
                self.assertEqual(self.bridge.calls, [])
                self.assertEqual(self.client.actions, [])

    def test_prepared_entry_executes_fixture_bridge_factory_with_retained_transport(self):
        def factory(protocol):
            return FakeTAT(protocol, self.local), MODELS

        with patch.object(tool, 'LIVE_CONNECTION_ENABLED', True), \
                patch.object(tool.report, 'collect', side_effect=AssertionError('No old Guard path')), \
                patch.object(tool.report, 'live_report', side_effect=AssertionError('No old activation bypass')):
            result = tool.live_fixed_report(authorized=True, bridge=self.bridge, client_factory=factory,
                                            clock=clock, epoch=EPOCH, anchor_sha=self.anchor)
        self.assertEqual(result['result'], 'success', result)
        with patch.object(tool.report, 'make_client', return_value=object()) as retained:
            tool.fixed_client('synthetic-id', 'synthetic-key', self.protocol)
            retained.assert_called_once_with('synthetic-id', 'synthetic-key', self.protocol)

    def test_client_factory_failure_is_sanitized_without_git_or_tat_io(self):
        def failed_factory(_protocol):
            raise RuntimeError('private credential or provider details')

        with patch.object(tool, 'LIVE_CONNECTION_ENABLED', True):
            result = tool.live_fixed_report(authorized=True, bridge=self.bridge, client_factory=failed_factory,
                                            clock=clock, epoch=EPOCH, anchor_sha=self.anchor)
        self.assertEqual(result['result'], 'error')
        self.assertNotIn('private', json.dumps(result))
        self.assertEqual(self.bridge.calls, [])
        self.assertEqual(self.local.head(), self.anchor)

    def test_new_test_is_owned_by_linux_and_activation_constant_is_literal_false(self):
        parsed = ast.parse((ROOT / 'scripts/ci_postgres_partition.py').read_text())
        assignment = next(x for x in parsed.body if isinstance(x, ast.Assign)
                          and any(isinstance(y, ast.Name) and y.id == 'LINUX_OWNER_MODULES' for y in x.targets))
        self.assertIn('tests/test_host_report_git_orchestration.py', ast.literal_eval(assignment.value.args[0]))
        self.assertIs(tool.LIVE_CONNECTION_ENABLED, False)
        self.assertEqual(self.local.head(), self.anchor)


if __name__ == '__main__':
    unittest.main()

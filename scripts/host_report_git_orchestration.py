"""Fixed report execution prepared for an explicitly authorized tool connection.

The source gate is closed. No bootstrap, credential discovery, old Guard bypass,
automatic retry, schedule or background service. Inject the existing authenticated
GitHub tool dispatcher and existing TAT client factory only after activation review.
Offline callers exercise exactly the same orchestration with a local bare store.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import sys
import time
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "costflow_git_report_custody", Path(__file__).with_name("host_report_git_custody.py")
)
custody = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = custody
_spec.loader.exec_module(custody)
report = custody.report

LIVE_CONNECTION_ENABLED = False
API = "https://api.github.com/repos/" + custody.REPOSITORY
TOOLS = {
    name: "mcp__codex_apps__github_" + name
    for name in ("fetch", "create_blob", "create_tree", "create_commit", "update_ref")
}


def git_oid(kind, raw):
    return hashlib.sha1(kind.encode() + b" " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


def tool_value(result):
    """Unwrap the existing connector's CallToolResult without retaining diagnostics."""
    if type(result) is dict and "isError" in result and result["isError"] is not False:
        custody.stop("GitUnavailable")
    if type(result) is dict and "structuredContent" in result:
        result = result["structuredContent"]
        if type(result) is not dict:
            custody.stop("GitUnavailable")
        if "content" in result and "sha" not in result:
            result = result["content"]
    return result


class GitHubToolStore:
    """Execute supported tools and audit their returned objects; never create a ref.

    call(tool_name, arguments) is the existing authenticated tool bridge. It must
    return the actual CallToolResult, not a parameter model or fixture SHA. A bridge
    failure is uncertain; no mutation is retried. update_ref uses the connector's
    mandatory expected_sha lease, never a substitute raw REST fast-forward update.
    """

    def __init__(self, call, *, authorized=False, within_deadline=lambda: None):
        if LIVE_CONNECTION_ENABLED is not True or authorized is not True:
            custody.stop("LiveCustodyDisabled")
        if not callable(call) or not callable(within_deadline):
            custody.stop("BridgeRejected")
        self.call, self.within_deadline = call, within_deadline
        self._commits, self._trees = {}, {}

    def _remember(self, cache, sha, value):
        if sha not in cache and len(cache) >= custody.MAX_OFFLINE_HISTORY + 2:
            custody.stop("HistoryBudget")
        cache[sha] = copy.deepcopy(value)
        return copy.deepcopy(value)

    def _call(self, name, args, *, raw=False):
        self.within_deadline()
        try:
            result = tool_value(self.call(TOOLS[name], copy.deepcopy(args)))
            if not raw and type(result) is str:
                result = report.strict_json(result)
        except (custody.CustodyError, report.ReportError):
            raise
        except Exception:
            custody.stop("GitUnavailable")
        self.within_deadline()
        if (raw and type(result) is not str) or (not raw and type(result) is not dict):
            custody.stop("GitUnavailable")
        return result

    def _get(self, suffix, *, raw=False):
        return self._call("fetch", {"url": API + suffix}, raw=raw)

    def head(self):
        ref = self._get("/git/ref/heads/" + custody.BRANCH)
        obj = ref.get("object", {})
        if (ref.get("ref") != custody.REF or type(obj) is not dict
                or obj.get("type") != "commit" or not custody.hex_value(obj.get("sha"), 40)):
            custody.stop("RefRejected")
        return obj["sha"]

    def _commit(self, sha, *, refresh=False):
        if not custody.hex_value(sha, 40):
            custody.stop("RefRejected")
        if not refresh and sha in self._commits:
            return copy.deepcopy(self._commits[sha])
        commit = self._get("/git/commits/" + sha)
        tree, parents = commit.get("tree", {}), commit.get("parents")
        if (commit.get("sha") != sha or type(tree) is not dict
                or not custody.hex_value(tree.get("sha"), 40) or type(parents) is not list
                or len(parents) > 2 or any(type(p) is not dict or not custody.hex_value(p.get("sha"), 40)
                                          for p in parents)):
            custody.stop("ParentRejected")
        return self._remember(self._commits, sha, commit)

    def parents(self, sha):
        return [parent["sha"] for parent in self._commit(sha)["parents"]]

    def _blob(self, sha):
        if not custody.hex_value(sha, 40):
            custody.stop("TreeRejected")
        text = self._get("/git/blobs/" + sha, raw=True)
        try:
            raw = text.encode("ascii")
        except UnicodeError:
            custody.stop("LedgerRejected")
        if not 0 < len(raw) <= custody.MAX_STATE_BYTES or git_oid("blob", raw) != sha:
            custody.stop("LedgerRejected")
        return raw

    def _record_at_tree(self, sha, *, refresh=False):
        if not refresh and sha in self._trees:
            return copy.deepcopy(self._trees[sha])
        tree = self._get("/git/trees/" + sha)
        rows = tree.get("tree")
        if (tree.get("sha") != sha or tree.get("truncated") is not False
                or type(rows) is not list or len(rows) != 1 or type(rows[0]) is not dict):
            custody.stop("TreeRejected")
        row = rows[0]
        if (row.get("path") != custody.STATE_FILE or row.get("type") != "blob"
                or row.get("mode") != "100644" or not custody.hex_value(row.get("sha"), 40)
                or type(row.get("size")) is not int or not 0 < row["size"] <= custody.MAX_STATE_BYTES):
            custody.stop("TreeRejected")
        raw_tree = b"100644 " + custody.STATE_FILE.encode() + b"\0" + bytes.fromhex(row["sha"])
        if git_oid("tree", raw_tree) != sha:
            custody.stop("TreeRejected")
        raw = self._blob(row["sha"])
        if len(raw) != row["size"]:
            custody.stop("LedgerRejected")
        try:
            value = report.strict_json(raw)
        except report.ReportError:
            custody.stop("LedgerRejected")
        return self._remember(self._trees, sha, value)

    def record(self, sha):
        return self._record_at_tree(self._commit(sha)["tree"]["sha"])

    def readback(self, sha):
        # The new object must be read after ref update, even if its create receipt
        # was already audited. Only older immutable objects may use the cache.
        commit = self._commit(sha, refresh=True)
        self._record_at_tree(commit["tree"]["sha"], refresh=True)

    def child(self, expected_sha, record):
        if self.head() != expected_sha:
            custody.stop("CASConflict")
        raw = custody.canonical(record)
        if len(raw) > custody.MAX_STATE_BYTES:
            custody.stop("LedgerRejected")
        blob = self._call("create_blob", {
            "repository_full_name": custody.REPOSITORY, "content": raw.decode("ascii"), "encoding": "utf-8",
        }).get("sha")
        if blob != git_oid("blob", raw) or self._blob(blob) != raw:
            custody.stop("LedgerRejected")
        expected_tree = git_oid("tree", b"100644 " + custody.STATE_FILE.encode() + b"\0" + bytes.fromhex(blob))
        tree = self._call("create_tree", {
            "repository_full_name": custody.REPOSITORY, "base_tree_sha": None,
            "tree_elements": [{"path": custody.STATE_FILE, "mode": "100644", "type": "blob", "sha": blob}],
        }).get("sha")
        if tree != expected_tree or custody.canonical(self._record_at_tree(tree)) != raw:
            custody.stop("TreeRejected")
        sha = self._call("create_commit", {
            "repository_full_name": custody.REPOSITORY, "tree_sha": tree, "parent_sha": expected_sha,
            "additional_parent_shas": [], "message": "Host report custody: " + record["phase"] + "\n",
        }).get("sha")
        commit = self._commit(sha)
        if ([parent["sha"] for parent in commit["parents"]] != [expected_sha]
                or commit["tree"]["sha"] != tree or custody.canonical(self.record(sha)) != raw):
            custody.stop("ParentRejected")
        return sha  # The actual connector-created commit SHA, never a local proposal SHA.

    def update_ref(self, *, sha, expected_sha, force=False):
        if force is not False or self.parents(sha) != [expected_sha]:
            custody.stop("ParentRejected")
        if self.head() != expected_sha:
            custody.stop("CASConflict")
        self._call("update_ref", {"repository_full_name": custody.REPOSITORY,
                                  "branch_name": custody.BRANCH, "sha": sha,
                                  "expected_sha": expected_sha, "force": False})
        # Custody.confirm independently reads the actual ref, sole-parent history,
        # tree and blob through this same store before exposing a permit.


def fixed_client(secret_id, secret_key, protocol):
    """Reuse already supplied credentials; this function discovers or reads none."""
    return report.make_client(secret_id, secret_key, protocol)


def run_fixed_report(owner, client, models, protocol, clock, *, secrets=(), sleep=time.sleep):
    """Single synchronous claimant; one Invoke and retained bounded polling.

    No recovery writes or retries are automatic. On uncertainty the caller retains
    this owner for read-only confirm; a new process can only query a known ID.
    clock supplies reviewed ClockSample inputs; wall time is never declared trusted.
    """
    invocation_id = None

    def call(action, payload):
        protocol.expect(action, payload)
        with report.reader._retained._quiet_sdk():
            request = getattr(models, action + "Request")()
            request.from_json_string(json.dumps(payload))
            result = getattr(client, action)(request)
        protocol.within_deadline()
        return result

    try:
        # No alternate binding, expanded transport budget or caller-selected scope.
        if protocol.binding is not None or protocol.max_polls != report.MAX_POLLS:
            report.fail("ScopeRejected")
        protocol.deadline = min(protocol.deadline, time.monotonic() + report.PROCESS_SECONDS)
        settings = report.reader.sanitize_response(call("DescribeCommands", report.reader.payload_for()))
        if settings["settings_accepted"] is not True:
            report.fail("SettingsRejected")
        owner.reserve(clock())
        owner.prepare_invoke(clock())
        plan = owner.invoke_plan()  # This still-live owner consumes it exactly once.
        response = call(plan["action"], plan["payload"])
        invocation_id = report.identifier(response.InvocationId, secrets)
        owner.record_invocation(invocation_id, clock())
        task_id = None
        for index in range(report.MAX_POLLS):
            plan = owner.poll_plan()
            response = call(plan["action"], plan["payload"])
            rows = response.InvocationTaskSet
            if (type(response.TotalCount) is not int or type(rows) is not list
                    or response.TotalCount != len(rows) or len(rows) > 1):
                report.fail("TaskRejected")
            if rows:
                task = rows[0]
                if (task.InvocationId != invocation_id or task.CommandId != report.COMMAND
                        or task.InstanceId != report.INSTANCE):
                    report.fail("TaskRejected")
                observed_id = report.identifier(task.InvocationTaskId, secrets)
                if task_id not in (None, observed_id):
                    report.fail("TaskRejected")
                task_id = observed_id
                if task.TaskStatus in report.TERMINAL:
                    request_id = report.reader._retained._request_id(response.RequestId, secrets)
                    _, validated = owner.finish(response, clock(), secrets=secrets, return_report=True)
                    return {"result": "success", "invocation_id": invocation_id, "task_id": task_id,
                            "verified_command_sha256": report.reader.BODY_HASH, "report": validated,
                            "RequestId": request_id}
                if task.TaskStatus not in report.PENDING:
                    report.fail("TaskRejected")
            if index + 1 < report.MAX_POLLS:
                protocol.within_deadline()
                sleep(min(report.POLL_SECONDS, max(0, protocol.deadline - time.monotonic())))
        report.fail("PollLimit")
    except BaseException as exc:
        if isinstance(exc, custody.CustodyError):
            # Do not render connector diagnostics or an arbitrary exception message.
            code = "WriteUnconfirmed" if isinstance(exc, custody.WriteUncertain) else "CustodyBlocked"
            error = {"code": code, "RequestId": None}
        else:
            error = report.safe_error(exc, secrets)
        return {"result": "error", "action": protocol.action,
                "invocation_id": invocation_id, "error": error,
                "write_unconfirmed": owner.unconfirmed is not None}


def live_fixed_report(*, authorized=False, bridge=None, client_factory=None, clock=None,
                      epoch=None, anchor_sha=None, secrets=()):
    """Prepared real path, gated before any bridge, time or credential factory I/O."""
    if LIVE_CONNECTION_ENABLED is not True or authorized is not True:
        custody.stop("LiveCustodyDisabled")
    if not all(callable(item) for item in (bridge, client_factory, clock)):
        custody.stop("BridgeRejected")
    protocol = report.Protocol()
    store = GitHubToolStore(bridge, authorized=True, within_deadline=protocol.within_deadline)
    owner = custody.Custody(store, epoch=epoch, anchor_sha=anchor_sha)
    # An existing approved factory supplies the current credentials and SDK models
    # and constructs the transport with fixed_client; no environment/netrc read here.
    try:
        with report.process_deadline(deadline=protocol.deadline):
            client, models = client_factory(protocol)
            return run_fixed_report(owner, client, models, protocol, clock, secrets=secrets)
    except BaseException as exc:
        return {"result": "error", "action": protocol.action, "invocation_id": None,
                "error": report.safe_error(exc, secrets), "write_unconfirmed": owner.unconfirmed is not None}


if __name__ == "__main__":
    print('{"mode":"prepared-disabled","live_initialization":false,"invoke_enabled":false}')

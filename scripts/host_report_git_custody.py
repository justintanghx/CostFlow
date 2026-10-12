"""Git custody state machine for the retained fixed TAT report.

This module has no SDK, credentials, remote initialization or Invoke.
The local bare-repository transport exercises real Git object/ref primitives.
A future connector must honor expected_sha, force=False and exact readback.
Only compliant callers are coordinated: Git cannot fence raw TAT credentials.
Unknown submissions never expire. New clients may query known invocations;
they cannot inherit the old process's one-use invocation permit.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "costflow_retained_fixed_report", Path(__file__).with_name("tencent_tat_report.py")
)
report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(report)

REPOSITORY = "justintanghx/CostFlow"
BRANCH = "ops/host-report-custody-v1"  # Proposal only; never created by this module.
REF = "refs/heads/" + BRANCH
STATE_FILE = "host-report-state.json"
SCHEMA = "costflow.host_report_git_custody.v1"
MAX_STATE_BYTES = 2048  # Reuse the retained Guard's state bound.
MAX_OFFLINE_HISTORY = 4096  # Fail closed; no pruning or epoch reset at this bound.
KEYS = frozenset({
    "schema", "installation_epoch", "operation_sha256", "history_continuity",
    "sequence", "phase", "request_id", "executor_id", "reserved_at", "submitted_at", "updated_at",
    "next_request_after", "invocation_id", "task_id", "report_sha256", "reason",
})
PHASES = frozenset({"ready", "reserved", "invoke_reserved", "pending", "completed", "blocked"})
REASONS = frozenset({None, "terminal_unvalidated", "terminal_rejected"})
OPERATION = {
    "action": "InvokeCommand", "payload": report.invoke_payload(),
    "region": report.REGION, "endpoint": report.ENDPOINT, "version": report.VERSION,
    "content_sha256": report.reader.BODY_HASH, "helper_sha256": report.HELPER_HASH,
    "policy_sha256": report.POLICY_HASH, "command_read_policy_sha256": report.reader.POLICY_HASH,
    "username": "root", "working_directory": "/", "timeout": 50,
    "enable_parameter": False, "output_cos": False,
}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


OPERATION_SHA256 = hashlib.sha256(canonical(OPERATION)).hexdigest()


class CustodyError(RuntimeError):
    """Fixed codes only; never publish raw Git errors or report bytes."""


def stop(code):
    raise CustodyError(code)


def hex_value(value, length):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{" + str(length) + r"}", value) is not None


@dataclass(frozen=True)
class ClockSample:
    """Offline input, NOT a live time attestation or a trust boolean to activate."""

    utc_seconds: int
    trusted: bool


def checked_time(sample, floor):
    if (not isinstance(sample, ClockSample) or sample.trusted is not True
            or type(sample.utc_seconds) is not int or not floor <= sample.utc_seconds < 2**63):
        stop("ClockUntrusted")
    return sample.utc_seconds


def seed_record(epoch, sample, *, scope=None):
    """Pure review/fixture data only. Live bootstrap must separately fence old callers."""
    if not hex_value(epoch, 32):
        stop("EpochRejected")
    now = checked_time(sample, 0)
    return {
        "schema": SCHEMA if scope is None else scope.SCHEMA, "installation_epoch": epoch,
        "operation_sha256": OPERATION_SHA256 if scope is None else scope.OPERATION_SHA256,
        "history_continuity": "broken", "sequence": 0, "phase": "ready", "request_id": None,
        "executor_id": None, "reserved_at": None, "submitted_at": None, "updated_at": now,
        "next_request_after": now + getattr(scope, "INITIAL_READY_DELAY_SECONDS", report.HOUR_SECONDS), "invocation_id": None, "task_id": None,
        "report_sha256": None, "reason": None,
    }


def validate_record(record, epoch, *, scope=None):
    if (type(record) is not dict or set(record) != KEYS or len(canonical(record)) > MAX_STATE_BYTES
            or record["schema"] != (SCHEMA if scope is None else scope.SCHEMA) or record["installation_epoch"] != epoch
            or not hex_value(epoch, 32) or record["operation_sha256"] != (OPERATION_SHA256 if scope is None else scope.OPERATION_SHA256)
            or record["history_continuity"] != "broken" or type(record["phase"]) is not str
            or record["phase"] not in PHASES
            or (record["reason"] is not None and type(record["reason"]) is not str)
            or record["reason"] not in REASONS):
        stop("LedgerRejected")
    for field in ("sequence", "updated_at", "next_request_after"):
        if type(record[field]) is not int or not 0 <= record[field] < 2**63:
            stop("LedgerRejected")
    phase = record["phase"]
    if phase == "ready":
        if (record["sequence"] != 0 or any(record[key] is not None for key in
                ("request_id", "executor_id", "reserved_at", "submitted_at", "invocation_id", "task_id", "report_sha256", "reason"))
                or record["next_request_after"] != record["updated_at"] + getattr(scope, "INITIAL_READY_DELAY_SECONDS", report.HOUR_SECONDS)):
            stop("LedgerRejected")
        return
    if (record["sequence"] < 1 or not hex_value(record["request_id"], 32)
            or not hex_value(record["executor_id"], 32) or type(record["reserved_at"]) is not int
            or not 0 <= record["reserved_at"] <= record["updated_at"]):
        stop("LedgerRejected")
    if phase == "reserved":
        if record["submitted_at"] is not None:
            stop("LedgerRejected")
    elif (type(record["submitted_at"]) is not int
          or not record["reserved_at"] <= record["submitted_at"] <= record["updated_at"]):
        stop("LedgerRejected")
    for field, prefix in (("invocation_id", "inv-"), ("task_id", "invt-")):
        value = record[field]
        if value is not None and (type(value) is not str or not re.fullmatch(prefix + r"[a-z0-9]{1,64}", value)):
            stop("LedgerRejected")
    if record["task_id"] is not None and record["invocation_id"] is None:
        stop("LedgerRejected")
    if phase in {"reserved", "invoke_reserved"}:
        if any(record[key] is not None for key in ("invocation_id", "task_id", "report_sha256", "reason")):
            stop("LedgerRejected")
    elif phase == "pending":
        if record["invocation_id"] is None or any(record[key] is not None for key in ("report_sha256", "reason")):
            stop("LedgerRejected")
    elif phase == "blocked":
        if record["invocation_id"] is None or record["task_id"] is None or record["report_sha256"] is not None:
            stop("LedgerRejected")
        if record["reason"] is None:
            stop("LedgerRejected")
    elif (record["invocation_id"] is None or record["task_id"] is None or record["reason"] is not None
            or not hex_value(record["report_sha256"], 64)
            or record["next_request_after"] != record["updated_at"] + report.HOUR_SECONDS):
        stop("LedgerRejected")


def validate_transition(before, after):
    """Closed transitions; no expiry, takeover, state reset or operation migration."""
    changed = {key for key in KEYS if before[key] != after[key]}
    phase, new_phase = before["phase"], after["phase"]
    allowed = {"phase", "updated_at"}
    if after["updated_at"] < before["updated_at"]:
        stop("ClockUntrusted")
    if phase in {"ready", "completed"} and new_phase == "reserved":
        allowed |= {"sequence", "request_id", "executor_id", "reserved_at", "submitted_at", "invocation_id", "task_id", "report_sha256"}
        if (after["sequence"] != before["sequence"] + 1
                or after["reserved_at"] != after["updated_at"]
                or after["updated_at"] < before["next_request_after"]):
            stop("TransitionRejected")
    elif phase == "reserved" and new_phase == "invoke_reserved":
        allowed.add("submitted_at")
        if after["submitted_at"] != after["updated_at"]:
            stop("TransitionRejected")
    elif phase == "invoke_reserved" and new_phase == "pending":
        allowed.add("invocation_id")
    elif phase == "pending" and new_phase == "blocked" and after["reason"] == "terminal_unvalidated":
        allowed |= {"task_id", "reason"}
    elif phase == "blocked" and before["reason"] == "terminal_unvalidated":
        if new_phase == "completed":
            allowed |= {"report_sha256", "reason", "next_request_after"}
        elif new_phase == "blocked" and after["reason"] == "terminal_rejected":
            allowed.add("reason")
        else:
            stop("TransitionRejected")
    else:
        stop("TransitionRejected")
    if not changed <= allowed:
        stop("TransitionRejected")


def validate_terminal(task, submitted_at, now, secrets=(), *, scope=None):
    """Shared read-only terminal validator; state ownership is checked by finish."""
    package = report if scope is None else scope.REPORT
    try:
        document, result = task.CommandDocument, task.TaskResult
        if (task.TaskStatus != "SUCCESS" or document.CommandType != "SHELL" or document.Username != "root"
                or document.WorkingDirectory != "/" or type(document.Timeout) is not int or document.Timeout != 50
                or document.OutputCOSBucketUrl != "" or document.OutputCOSKeyPrefix != ""
                or document.Content != base64.b64encode(package.reader.BODY).decode("ascii")
                or type(result.ExitCode) is not int or result.ExitCode != 0
                or type(result.Dropped) is not int or result.Dropped != 0
                or result.OutputUrl != "" or result.OutputUploadCOSErrorInfo != ""):
            stop("TerminalRejected")
        validated = package.validate_report(result.Output, submitted_at, now)
        if any(secret and secret in canonical(validated).decode("ascii") for secret in secrets):
            stop("TerminalRejected")
        return validated
    except Exception:
        stop("TerminalRejected")


@dataclass(frozen=True)
class Snapshot:
    sha: str
    record: dict


@dataclass(frozen=True)
class Proposal:
    expected_sha: str
    sha: str
    record: dict


class WriteUncertain(CustodyError):
    def __init__(self, proposal):
        super().__init__("WriteUnconfirmed")
        self.proposal = proposal


class OfflineGit:
    """Real local bare Git only. No clone, fetch, push, branch creation or network."""

    def __init__(self, repository, *, offline_root, scope=None):
        self.ref = REF if scope is None else scope.REF
        self.state_file = STATE_FILE if scope is None else scope.STATE_FILE
        self.branch = BRANCH if scope is None else scope.BRANCH
        self.path, root = Path(repository).absolute(), Path(offline_root).absolute()
        if (self.path.resolve() != self.path or root.resolve() != root
                or not self.path.is_relative_to(root) or not self.path.is_dir()):
            stop("OfflinePathRejected")
        self.executable = shutil.which("git")
        if self.executable is None or self.git("rev-parse", "--is-bare-repository") != b"true\n":
            stop("OfflineRepositoryRejected")

    def git(self, *args, data=None, limit=1024 * 1024, check=True):
        env = {"PATH": os.defpath, "LANG": "C", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1",
               "GIT_AUTHOR_NAME": "CostFlow offline custody", "GIT_AUTHOR_EMAIL": "custody@example.invalid",
               "GIT_COMMITTER_NAME": "CostFlow offline custody", "GIT_COMMITTER_EMAIL": "custody@example.invalid"}
        completed = subprocess.run(
            [self.executable, "--no-optional-locks", "-c", "core.hooksPath=" + os.devnull,
             "-C", str(self.path), *args], input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, timeout=10, check=False,
        )
        if len(completed.stdout) > limit or (check and completed.returncode):
            stop("GitUnavailable")
        return completed.stdout if check else completed.returncode

    def head(self):
        if self.git("symbolic-ref", "-q", self.ref, check=False) == 0:
            stop("RefRejected")
        value = self.git("show-ref", "--verify", "--hash", self.ref).decode().strip()
        if not hex_value(value, 40) or self.git("cat-file", "-t", value) != b"commit\n":
            stop("RefRejected")
        return value

    def parents(self, sha):
        if not hex_value(sha, 40):
            stop("RefRejected")
        raw = self.git("cat-file", "-p", sha, limit=8192).split(b"\n\n", 1)[0]
        return [line[7:].decode("ascii") for line in raw.splitlines() if line.startswith(b"parent ")]

    def record(self, sha):
        entries = self.git("ls-tree", "-z", sha, limit=4096).split(b"\0")
        if len(entries) != 2 or entries[-1] or not re.fullmatch(
                rb"100644 blob [0-9a-f]{40}\t" + self.state_file.encode(), entries[0]):
            stop("TreeRejected")
        blob = entries[0].split(b" ")[2].split(b"\t")[0].decode()
        size = int(self.git("cat-file", "-s", blob))
        if not 0 < size <= MAX_STATE_BYTES:
            stop("LedgerRejected")
        try:
            return report.strict_json(self.git("cat-file", "blob", blob, limit=MAX_STATE_BYTES))
        except (report.ReportError, ValueError):
            stop("LedgerRejected")

    def child(self, expected_sha, record):
        raw = canonical(record)
        if not hex_value(expected_sha, 40) or len(raw) > MAX_STATE_BYTES:
            stop("LedgerRejected")
        blob = self.git("hash-object", "-w", "--stdin", data=raw).strip()
        tree = self.git("mktree", data=b"100644 blob " + blob + b"\t" + self.state_file.encode() + b"\n").strip()
        sha = self.git("commit-tree", tree.decode(), "-p", expected_sha,
                       data=("Host report custody: " + record["phase"] + "\n").encode()).decode().strip()
        if self.parents(sha) != [expected_sha]:
            stop("ParentRejected")
        return sha

    def readback(self, sha):
        self.parents(sha)
        self.record(sha)

    def update_ref(self, *, sha, expected_sha, force=False):
        if force is not False or self.parents(sha) != [expected_sha]:
            stop("ParentRejected")
        # Git's old-OID compare is atomic. Both contender children cannot win.
        if self.git("update-ref", "--no-deref", self.ref, sha, expected_sha, check=False):
            stop("CASConflict")

    def connector_update_request(self, proposal):
        """Reviewable mapping to the supported tool; never dispatch it here."""
        if self.parents(proposal.sha) != [proposal.expected_sha]:
            stop("ParentRejected")
        return {"repository_full_name": REPOSITORY, "branch_name": self.branch,
                "sha": proposal.sha, "expected_sha": proposal.expected_sha, "force": False}

    def connector_commit_request(self, proposal):
        if self.parents(proposal.sha) != [proposal.expected_sha]:
            stop("ParentRejected")
        return {"repository_full_name": REPOSITORY,
                "tree_sha": self.git("rev-parse", proposal.sha + "^{tree}").decode().strip(),
                "parent_sha": proposal.expected_sha, "additional_parent_shas": [],
                "message": "Host report custody: " + proposal.record["phase"] + "\n"}


class Custody:
    def __init__(self, store, *, epoch, anchor_sha, scope=None):
        self.scope = scope
        self.report = report if scope is None else scope.REPORT
        if scope is not None and (getattr(store, "ref", None) != scope.REF
                                  or getattr(store, "state_file", None) != scope.STATE_FILE):
            stop("BindingRejected")
        if not hex_value(epoch, 32) or not hex_value(anchor_sha, 40):
            stop("BindingRejected")
        self.store, self.epoch, self.anchor = store, epoch, anchor_sha
        self.executor = uuid.uuid4().hex  # New process identity; never restored from Git.
        self.claimant_pid = os.getpid()
        self.last_seen = None
        self.unconfirmed = None
        self.owned_request = None
        self.permit_sha = None
        self.permit_consumed = False

    def snapshot(self):
        head = self.store.head()
        if self.store.parents(self.anchor):
            stop("AnchorRejected")
        # Walk exact sole-parent objects: works for both local Git and tool-backed
        # stores, without shell access, invented SHAs or an unbounded API query.
        history, cursor = [], head
        visited = {head}
        while cursor != self.anchor:
            if len(history) >= MAX_OFFLINE_HISTORY:
                stop("HistoryBudget")
            parents = self.store.parents(cursor)
            if not parents:
                stop("RefRewritten")
            if len(parents) != 1 or parents[0] in visited:
                stop("ParentRejected")
            history.append(cursor)
            cursor = parents[0]
            visited.add(cursor)
        if self.last_seen and self.last_seen not in visited:
            stop("RefRewritten")
        state = self.store.record(self.anchor)
        validate_record(state, self.epoch, scope=self.scope)
        if state["phase"] != "ready":
            stop("AnchorRejected")
        previous, seen = self.anchor, set()
        for sha in reversed(history):
            if self.store.parents(sha) != [previous]:
                stop("ParentRejected")
            following = self.store.record(sha)
            validate_record(following, self.epoch, scope=self.scope)
            validate_transition(state, following)
            if following["phase"] == "reserved":
                if following["request_id"] in seen:
                    stop("RequestReused")
                seen.add(following["request_id"])
            previous, state = sha, following
        if self.store.head() != head:
            stop("RefMoved")
        self.last_seen = head
        return Snapshot(head, copy.deepcopy(state))

    def _owner_process(self):
        if os.getpid() != self.claimant_pid:
            stop("InvocationNotOwned")  # A fork must not duplicate a one-use permit.

    def _write(self, before, after):
        if self.unconfirmed is not None:
            stop("WriteUnconfirmed")
        validate_record(after, self.epoch, scope=self.scope)
        validate_transition(before.record, after)
        proposal = Proposal(before.sha, self.store.child(before.sha, after), copy.deepcopy(after))
        self.unconfirmed = proposal  # Set before the possibly uncertain external boundary.
        try:
            self.store.update_ref(sha=proposal.sha, expected_sha=before.sha, force=False)
            confirmed = self.confirm(proposal)
        except BaseException as exc:
            if isinstance(exc, CustodyError) and str(exc) == "CASConflict":
                self.unconfirmed = None
                raise
            raise WriteUncertain(proposal) from None
        return confirmed

    def confirm(self, proposal):
        """Read only. A timeout or old head is never permission to repeat a write."""
        if self.unconfirmed != proposal:
            stop("ProposalRejected")
        self.store.readback(proposal.sha)
        current = self.snapshot()
        if current.sha != proposal.sha or canonical(current.record) != canonical(proposal.record):
            stop("WriteUnconfirmed")
        self.unconfirmed = None
        if (current.record["phase"] == "invoke_reserved" and not self.permit_consumed
                and current.record["request_id"] == self.owned_request
                and current.record["executor_id"] == self.executor):
            self.permit_sha = current.sha
        return current

    def reserve(self, sample):
        self._owner_process()
        if self.unconfirmed is not None:
            stop("WriteUnconfirmed")
        current = self.snapshot()
        state = copy.deepcopy(current.record)
        now = checked_time(sample, state["updated_at"])
        if state["phase"] not in {"ready", "completed"}:
            stop("RequestUnresolved")
        if now < state["next_request_after"]:
            stop("HourlyLimit")
        self.owned_request = uuid.uuid4().hex
        self.permit_sha, self.permit_consumed = None, False
        state.update(phase="reserved", sequence=state["sequence"] + 1,
                     request_id=self.owned_request, executor_id=self.executor, reserved_at=now,
                     submitted_at=None, updated_at=now, invocation_id=None, task_id=None, report_sha256=None)
        return self._write(current, state)

    def prepare_invoke(self, sample):
        self._owner_process()
        current = self.snapshot()
        state = copy.deepcopy(current.record)
        if (self.unconfirmed is not None or state["phase"] != "reserved"
                or state["request_id"] != self.owned_request or state["executor_id"] != self.executor):
            stop("InvocationNotOwned")
        now = checked_time(sample, state["updated_at"])
        state.update(phase="invoke_reserved", submitted_at=now, updated_at=now)
        confirmed = self._write(current, state)
        self.permit_sha = confirmed.sha
        return confirmed

    def invoke_plan(self):
        """Consume a process-local, one-use OFFLINE plan. This never calls Invoke."""
        self._owner_process()
        current = self.snapshot()
        state = current.record
        if (self.unconfirmed is not None or self.permit_consumed or current.sha != self.permit_sha
                or state["phase"] != "invoke_reserved" or state["executor_id"] != self.executor
                or state["request_id"] != self.owned_request):
            stop("InvocationNotOwned")
        self.permit_consumed = True
        return {"action": "InvokeCommand", "payload": self.report.invoke_payload()}

    def record_invocation(self, invocation_id, sample):
        self._owner_process()
        current = self.snapshot()
        state = copy.deepcopy(current.record)
        if (not self.permit_consumed or current.sha != self.permit_sha
                or state["phase"] != "invoke_reserved" or state["request_id"] != self.owned_request
                or state["executor_id"] != self.executor):
            stop("InvocationNotOwned")
        state.update(phase="pending", invocation_id=invocation_id,
                     updated_at=checked_time(sample, state["updated_at"]))
        return self._write(current, state)

    def poll_plan(self):
        state = self.snapshot().record
        if state["invocation_id"] is None:
            stop("UnknownSubmissionBlocked")
        return {"action": "DescribeInvocationTasks", "payload": self.report.task_payload(state["invocation_id"])}

    def finish(self, response, sample, *, secrets=(), return_report=False):
        """Persist terminal blocking BEFORE the retained output validator runs."""
        self._owner_process()
        current = self.snapshot()
        state = copy.deepcopy(current.record)
        if state["request_id"] != self.owned_request or state["executor_id"] != self.executor:
            stop("TerminalNotOwned")  # A new process's recovery route is query only.
        now = checked_time(sample, state["updated_at"])
        if not (state["phase"] == "pending" or (
                state["phase"] == "blocked" and state["reason"] == "terminal_unvalidated")):
            stop("TerminalBlocked")
        rows = response.InvocationTaskSet
        if type(response.TotalCount) is not int or response.TotalCount != 1 or type(rows) is not list or len(rows) != 1:
            stop("TaskRejected")
        task = rows[0]
        if (task.InvocationId != state["invocation_id"] or task.CommandId != self.report.COMMAND
                or task.InstanceId != self.report.INSTANCE or type(task.InvocationTaskId) is not str
                or not re.fullmatch(r"invt-[a-z0-9]{1,64}", task.InvocationTaskId)
                or state["task_id"] not in (None, task.InvocationTaskId) or task.TaskStatus not in self.report.TERMINAL):
            stop("TaskRejected")
        if state["phase"] == "pending":
            state.update(phase="blocked", reason="terminal_unvalidated", task_id=task.InvocationTaskId, updated_at=now)
            current = self._write(current, state)
        try:
            validated = validate_terminal(task, state["submitted_at"], now, secrets, scope=self.scope)
        except Exception:
            rejected = copy.deepcopy(current.record)
            rejected.update(reason="terminal_rejected", updated_at=now)
            self._write(current, rejected)
            stop("TerminalRejected")
        completed = copy.deepcopy(current.record)
        completed.update(phase="completed", reason=None, updated_at=now,
                         next_request_after=now + report.HOUR_SECONDS,
                         report_sha256=hashlib.sha256(canonical(validated)).hexdigest())
        confirmed = self._write(current, completed)
        return (confirmed, copy.deepcopy(validated)) if return_report else confirmed


def live_custody(*_args, **_kwargs):
    stop("LiveCustodyDisabled")


if __name__ == "__main__":
    print('{"mode":"offline-only","live_initialization":false,"invoke_enabled":false,"network_calls":0}')

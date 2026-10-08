"""Fixed CostFlow TAT report; offline by default, live gate disabled in source.

Only --live-report may use the owner-approved existing secure cloud channel.
No caller-selected command, instance, fields, paths or credentials. The local
guard is not a CAM/global rate boundary or qualification of agent startup.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import math
import os
import re
import signal
import stat
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

_spec = importlib.util.spec_from_file_location(
    "costflow_fixed_tat_reader", Path(__file__).with_name("tencent_tat_readonly.py")
)
reader = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reader)
COMMAND, REGION, ENDPOINT, VERSION = reader.COMMAND, reader.REGION, reader.ENDPOINT, reader.VERSION
INSTANCE = "lhins-aj1j9uqu"
POLICY_HASH = "be45686b735f491fa5e5030a2a758cc5dcdc93aa9313e7663c2ae0d04bb3c62b"
HELPER_HASH = "13d581e1267786686892eb89667334473622715cf587fd4f2770191d78c02f6e"
EXECUTION_TASK = "01a1012d-4ad2-7008-a73f-5dae611d601c"
STATE_DIR = Path("/workspace/.costflow-ops")
MAX_OUTPUT_BYTES = 24 * 1024
MAX_POLLS = 12
PROCESS_SECONDS = 90
POLL_SECONDS = 5
HOUR_SECONDS = 3600
CONTAINERS = (
    "costflow-projection-job-executor",
    "costflow-diagnostics-retention",
    "costflow-business-api",
    "costflow-admin",
    "ai-gateway",
    "supabase-auth",
    "supabase-kong",
    "supabase-rest",
    "supabase-pooler",
    "supabase-db",
)
TERMINAL = frozenset(
    {
        "SUCCESS",
        "FAILED",
        "TIMEOUT",
        "TASK_TIMEOUT",
        "DELIVER_FAILED",
        "START_FAILED",
        "CANCELLED",
        "TERMINATED",
    }
)
PENDING = frozenset({"PENDING", "DELIVERING", "DELIVER_DELAYED", "RUNNING", "CANCELLING"})
LOCAL_ERRORS = frozenset(
    {
        "ReportActivationBlocked",
        "LiveReportFlagRequired",
        "InvalidArguments",
        "ReportAlreadyRunning",
        "LedgerInvalid",
        "LedgerUnavailable",
        "ClockRollback",
        "HourlyLimit",
        "UnresolvedSubmission",
        "ReportBlocked",
        "ReportDeadline",
        "ReportInterrupted",
        "SettingsRejected",
        "InvocationRejected",
        "TaskRejected",
        "TaskFailed",
        "OutputRejected",
        "ReportInvalid",
        "ReportStale",
        "PollLimit",
        "ActionRejected",
        "ScopeRejected",
        "RequestBudgetExhausted",
        "EndpointRejected",
        "TransportRejected",
        "RedirectRejected",
        "TLSVerificationRequired",
    }
)


class ReportError(Exception):
    """Constant local codes only; never retain raw provider diagnostics."""


def fail(code):
    raise ReportError(code)


def safe_error(exc, secrets=()):
    if isinstance(exc, ReportError) and exc.args and exc.args[0] in LOCAL_ERRORS:
        code = exc.args[0]
        return {
            "code": "SanitizedClientError"
            if any(secret and secret in code for secret in secrets)
            else code,
            "RequestId": None,
        }
    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
        return {"code": "ReportInterrupted", "RequestId": None}
    return reader.safe_error(exc, secrets)


def identifier(value, secrets=()):
    # Provider IDs are opaque: bound their safe alphabet, not guessed prefixes.
    if (
        type(value) is not str
        or re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", value) is None
        or any(secret and secret in value for secret in secrets)
    ):
        fail("InvocationRejected")
    return value


def closed(value, keys):
    if type(value) is not dict or set(value) != set(keys):
        fail("ReportInvalid")
    return value


def strict_json(data):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                fail("ReportInvalid")
            result[key] = value
        return result

    try:
        return json.loads(
            data, object_pairs_hook=pairs, parse_constant=lambda _value: fail("ReportInvalid")
        )
    except ReportError:
        raise
    except Exception:
        fail("ReportInvalid")


def number(value, maximum, *, integer=False, minimum=0):
    kinds = (int,) if integer else (int, float)
    if type(value) not in kinds or not minimum <= value <= maximum or not math.isfinite(value):
        fail("ReportInvalid")


def timestamp(value):
    try:
        if (
            type(value) is not str
            or re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value) is None
        ):
            fail("ReportInvalid")
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
    except (ValueError, OverflowError):
        fail("ReportInvalid")


def validate_report(encoded, submitted_at, now):
    if type(encoded) is not str or len(encoded) > 4 * ((MAX_OUTPUT_BYTES + 2) // 3):
        fail("OutputRejected")
    try:
        data = base64.b64decode(encoded, validate=True)
        if (
            not 0 < len(data) <= MAX_OUTPUT_BYTES
            or data.count(b"\n") != 1
            or not data.endswith(b"\n")
        ):
            fail("OutputRejected")
        report = strict_json(data)
        # The installed helper emits exactly compact ASCII JSON plus one newline.
        if (
            json.dumps(report, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n"
            != data
        ):
            fail("OutputRejected")
    except ReportError:
        raise
    except Exception:
        fail("OutputRejected")
    closed(
        report,
        {
            "schema",
            "status",
            "routine_sha256",
            "instance_id",
            "observed_at",
            "host",
            "containers",
            "recovery_metadata",
        },
    )
    if (
        report["schema"] != "costflow.read_only_host_inventory.v2"
        or report["status"] != "observed"
        or report["routine_sha256"] != HELPER_HASH
        or report["instance_id"] != INSTANCE
    ):
        fail("ReportInvalid")
    observed = timestamp(report["observed_at"])
    if not submitted_at - 60 <= observed <= now + 60 or now - observed > 300:
        fail("ReportStale")
    host = closed(
        report["host"],
        {
            "uptime_seconds",
            "memory_bytes",
            "root_disk_bytes",
            "cpu_count",
            "cpu_sample_seconds",
            "cpu_percent",
        },
    )
    number(host["uptime_seconds"], 1e12)
    number(host["cpu_count"], 4096, integer=True, minimum=1)
    number(host["cpu_sample_seconds"], 1, integer=True, minimum=1)
    number(host["cpu_percent"], 100)
    memory = closed(host["memory_bytes"], {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"})
    disk = closed(host["root_disk_bytes"], {"total", "available"})
    for value in (*memory.values(), *disk.values()):
        number(value, 2**60, integer=True)
    if (
        memory["MemAvailable"] > memory["MemTotal"]
        or memory["SwapFree"] > memory["SwapTotal"]
        or disk["available"] > disk["total"]
    ):
        fail("ReportInvalid")
    containers = report["containers"]
    if type(containers) is not list or len(containers) != len(CONTAINERS):
        fail("ReportInvalid")
    for expected, row in zip(CONTAINERS, containers, strict=True):
        closed(row, {"name", "image_id", "status", "health", "cpu_percent", "memory_bytes"})
        if (
            row["name"] != expected
            or type(row["image_id"]) is not str
            or re.fullmatch(r"sha256:[0-9a-f]{64}", row["image_id"]) is None
            or type(row["status"]) is not str
            or row["status"]
            not in {"created", "running", "paused", "restarting", "removing", "exited", "dead"}
            or type(row["health"]) is not str
            or row["health"] not in {"none", "starting", "healthy", "unhealthy"}
        ):
            fail("ReportInvalid")
        number(row["cpu_percent"], 10000)
        for value in closed(row["memory_bytes"], {"used", "limit"}).values():
            number(value, 2**60, integer=True)
    metadata = closed(report["recovery_metadata"], {"status", "coverage_verified"})
    if metadata["status"] != "not_supplied" or metadata["coverage_verified"] is not False:
        fail("ReportInvalid")  # Metadata publication is a separate future approval.
    return report


def invoke_payload():
    return {"CommandId": COMMAND, "InstanceIds": [INSTANCE]}


def task_payload(invocation_id):
    identifier(invocation_id)
    return {
        "Filters": [
            {"Name": name, "Values": [value]}
            for name, value in (
                ("command-id", COMMAND),
                ("instance-id", INSTANCE),
                ("invocation-id", invocation_id),
            )
        ],
        "Limit": 1,
        "Offset": 0,
        "HideOutput": False,
    }


class Protocol:
    def __init__(self, binding=None, *, deadline=None, max_polls=None, deadline_provider=None):
        self.binding = binding
        self.action = None
        self.payload = None
        self.counts = {"DescribeCommands": 0, "InvokeCommand": 0, "DescribeInvocationTasks": 0}
        self.deadline = time.monotonic() + PROCESS_SECONDS if deadline is None else deadline
        self.max_polls = MAX_POLLS if max_polls is None else max_polls
        self.deadline_provider = deadline_provider
        if (type(self.deadline) not in (int, float) or not math.isfinite(self.deadline)
                or type(self.max_polls) is not int or not 1 <= self.max_polls <= 180):
            fail("ReportDeadline")

    def within_deadline(self):
        if self.deadline_provider is not None:
            self.deadline = min(self.deadline, self.deadline_provider())
        if time.monotonic() >= self.deadline:
            fail("ReportDeadline")

    def expect(self, action, payload):
        self.within_deadline()
        if action not in self.counts:
            fail("ActionRejected")
        expected = self.binding.payload(action, payload) if self.binding is not None else (
            reader.payload_for()
            if action == "DescribeCommands"
            else invoke_payload()
            if action == "InvokeCommand"
            else task_payload(payload["Filters"][2]["Values"][0])
        )
        if type(payload) is not dict or strict_json(json.dumps(payload)) != expected:
            fail("ScopeRejected")
        # Equality alone treats bool as int; compare the serialized closed payload too.
        if json.dumps(payload, sort_keys=True) != json.dumps(expected, sort_keys=True):
            fail("ScopeRejected")
        self.action, self.payload = action, expected

    def guard(self, prepared, options):
        try:
            url = urlsplit(prepared.url)
            if (
                url.scheme != "https"
                or url.netloc not in {ENDPOINT, ENDPOINT + ":443"}
                or url.path not in {"", "/"}
                or url.query
                or url.fragment
                or prepared.method != "POST"
                or prepared.headers.get("Host") != ENDPOINT
            ):
                fail("EndpointRejected")
            if (
                prepared.headers.get("X-TC-Region") != REGION
                or prepared.headers.get("X-TC-Version") != VERSION
                or prepared.headers.get("X-TC-Action") != self.action
                or self.payload is None
                or type(prepared.body) not in (str, bytes)
                or len(prepared.body) > 2048
                or strict_json(prepared.body) != self.payload
                or json.dumps(strict_json(prepared.body), sort_keys=True)
                != json.dumps(self.payload, sort_keys=True)
            ):
                fail("ScopeRejected")
            if options.get("allow_redirects") is not False:
                fail("RedirectRejected")
            if (
                type(options.get("verify")) is not str
                or options["verify"] != reader.trusted_system_ca()
            ):
                fail("TLSVerificationRequired")
            if (
                options.get("stream") is not True
                or options.get("timeout") != reader.REQUEST_TIMEOUT
                or options.get("cert") is not None
            ):
                fail("TransportRejected")
        except ReportError:
            raise
        except Exception:
            fail("TransportRejected")

    def consume(self):
        self.within_deadline()
        limit = self.max_polls if self.action == "DescribeInvocationTasks" else 1
        if self.counts[self.action] >= limit:
            fail("RequestBudgetExhausted")
        self.counts[self.action] += 1


def make_client(secret_id, secret_key, protocol):
    credential, profile_type, http_type, retry_type, client_type, _ = reader._sdk()
    profile = profile_type(
        httpProfile=http_type(
            protocol="https",
            endpoint=ENDPOINT,
            reqMethod="POST",
            reqTimeout=reader.REQUEST_TIMEOUT,
            keepAlive=False,
            certification=reader.trusted_system_ca(),
        ),
        disable_region_breaker=True,
        retryer=retry_type(),
    )
    client = client_type(credential(secret_id, secret_key), REGION, profile)
    client.request.set_debug(False)
    session = client.request.conn._session
    session.trust_env = False  # Retain SDK-captured existing proxy; forbid netrc discovery.
    original_request, original_send = session.request, session.send

    def request(*args, **kwargs):
        return original_request(*args, **{**kwargs, "allow_redirects": False, "stream": True})

    def send(prepared, **kwargs):
        protocol.guard(prepared, kwargs)
        protocol.consume()  # Consumed even if transport fails after acceptance.
        return original_send(prepared, **kwargs)

    def wrap(adapter):
        if adapter.max_retries.total != 0:
            fail("TransportRejected")
        original = adapter.send

        def bounded(prepared, **kwargs):
            protocol.guard(prepared, {**kwargs, "allow_redirects": False})
            return reader.bound_response(original(prepared, **kwargs))

        adapter.send = bounded

    for adapter in session.adapters.values():
        wrap(adapter)
    session.request, session.send = request, send
    return client


class Guard:
    """One permanent lock plus a durable ledger in the designated saved workspace."""

    def __init__(self, *, state_dir=None, stem="host-report", schema="costflow.fixed_report_attempt.v1", lock_stem=None,
                 allow_initialize=True, operation_seconds=None):
        self.state_dir, self.stem, self.schema = STATE_DIR if state_dir is None else state_dir, stem, schema
        self.lock_stem = stem if lock_stem is None else lock_stem
        self.allow_initialize = allow_initialize
        self.operation_seconds = operation_seconds
        if operation_seconds is not None and (type(operation_seconds) is not int or not 1 <= operation_seconds <= 900):
            fail("LedgerInvalid")
        self.fds = []
        self.record = None

    def empty_record(self):
        record = {"schema": self.schema, "submitted_at": None, "invocation_id": None,
                  "task_id": None, "terminal": True, "blocked": False}
        if self.operation_seconds is not None:
            record.update(boot_id_sha256=None, started_boottime_ns=None, deadline_boottime_ns=None)
        return record

    def clock_id(self):
        try:
            value = Path("/proc/sys/kernel/random/boot_id").read_bytes()
            if re.fullmatch(rb"[0-9a-f-]{36}\n", value) is None:
                fail("LedgerInvalid")
            return hashlib.sha256(value).hexdigest()
        except OSError:
            fail("LedgerUnavailable")

    def operation_deadline(self):
        if self.operation_seconds is None or self.record["submitted_at"] is None:
            fail("LedgerInvalid")
        started, deadline = self.record["started_boottime_ns"], self.record["deadline_boottime_ns"]
        if (type(started) is not int or type(deadline) is not int or started < 0
                or deadline != started + self.operation_seconds * 10**9
                or self.record["boot_id_sha256"] != self.clock_id()
                or time.clock_gettime_ns(time.CLOCK_BOOTTIME) < started):
            fail("LedgerInvalid")  # A reboot or clock mismatch cannot start another budget.
        remaining = (deadline - time.clock_gettime_ns(time.CLOCK_BOOTTIME)) / 10**9
        return time.monotonic() + remaining

    def file(self, name, *, initialize):
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        try:
            fd = os.open(
                name,
                flags | (os.O_CREAT | os.O_EXCL if initialize else 0),
                0o600,
                dir_fd=self.directory,
            )
        except OSError:
            fail("LedgerInvalid")
        self.fds.append(fd)
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
            or info.st_size > 2048
        ):
            fail("LedgerInvalid")
        return fd

    def __enter__(self):
        try:
            # No caller path input, symlink or newly fabricated per-turn ledger.
            for path in self.state_dir.parents:
                if not stat.S_ISDIR(path.lstat().st_mode):
                    fail("LedgerInvalid")
            initialize = False
            if self.allow_initialize:
                try:
                    self.state_dir.mkdir(mode=0o700)
                    initialize = True
                except FileExistsError:
                    pass
            if initialize:
                parent = os.open(self.state_dir.parent, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
                try:
                    os.fsync(parent)  # Persist the new directory's name before dispatch.
                finally:
                    os.close(parent)
            try:
                self.directory = os.open(self.state_dir, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            except OSError:
                fail("LedgerInvalid")
            self.fds.append(self.directory)
            info = os.fstat(self.directory)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                fail("LedgerInvalid")
            lock = self.file(self.lock_stem + ".lock", initialize=initialize)
            if initialize:
                os.fsync(lock)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fail("ReportAlreadyRunning")
            self.state = self.file(self.stem + ".state.json", initialize=initialize)
            if initialize:
                self.record = self.empty_record()
                self.save()
            else:
                self.record = strict_json(os.read(self.state, 2049))
            closed(
                self.record,
                self.empty_record(),
            )
            if (
                self.record["schema"] != self.schema
                or type(self.record["terminal"]) is not bool
                or type(self.record["blocked"]) is not bool
            ):
                fail("LedgerInvalid")
            submitted = self.record["submitted_at"]
            if submitted is None:
                if self.record != self.empty_record():
                    fail("LedgerInvalid")
            elif type(submitted) is not int or submitted < 0:
                fail("LedgerInvalid")
            elif time.time() < submitted:
                fail("ClockRollback")
            if submitted is not None and self.operation_seconds is not None:
                self.operation_deadline()
            for key in ("invocation_id", "task_id"):
                if self.record[key] is not None:
                    identifier(self.record[key])
            if self.record["task_id"] is not None and self.record["invocation_id"] is None:
                fail("LedgerInvalid")
            if (
                submitted is not None
                and self.record["terminal"]
                and (self.record["invocation_id"] is None or self.record["task_id"] is None)
            ):
                fail("LedgerInvalid")
            if self.record["blocked"]:
                fail("ReportBlocked")
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def save(self):
        data = json.dumps(self.record, separators=(",", ":")).encode("ascii")
        os.lseek(self.state, 0, os.SEEK_SET)
        position = 0
        while position < len(data):
            written = os.write(self.state, data[position:])
            if written <= 0:
                fail("LedgerUnavailable")
            position += written
        os.ftruncate(self.state, len(data))
        os.fsync(self.state)
        os.fsync(self.directory)

    def reserve(self):
        now = int(time.time())
        if not self.record["terminal"]:
            fail("UnresolvedSubmission")
        last = self.record["submitted_at"]
        if last is not None and now < last:
            fail("ClockRollback")
        if last is not None and now - last < HOUR_SECONDS:
            fail("HourlyLimit")
        self.record.update(submitted_at=now, invocation_id=None, task_id=None, terminal=False)
        if self.operation_seconds is not None:
            started = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
            self.record.update(boot_id_sha256=self.clock_id(), started_boottime_ns=started,
                               deadline_boottime_ns=started + self.operation_seconds * 10**9)
        self.save()  # Must durably succeed before any InvokeCommand request.

    def __exit__(self, *_args):
        for fd in reversed(self.fds):
            os.close(fd)
        self.fds.clear()


def require_activation():
    try:
        if reader.TEMPLATE.stat().st_size > reader.MAX_RESPONSE_BYTES:
            raise ValueError
        record = strict_json(reader.TEMPLATE.read_text())
        expected = {
            "region": REGION,
            "instance_id": INSTANCE,
            "owner_uin": "100049796149",
            "command_id": COMMAND,
            "principal_id": "100053394717",
            "principal_name": "costflow-dot-ops",
        }
        if record["target"] != expected:
            raise ValueError
        policy_hash = hashlib.sha256(
            json.dumps(
                record["proposed_policy_for_owner_review_only"],
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        read_hash = hashlib.sha256(
            json.dumps(
                record["next_permission_proposal"]["command_settings_read_only_policy"],
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        activation = record["pc_off_fixed_report_route_proposal"]["fixed_adapter_activation"]
        if (
            policy_hash != POLICY_HASH
            or read_hash != reader.POLICY_HASH
            or activation["execution_task_id"] != EXECUTION_TASK
        ):
            raise ValueError
        for key in (
            "enabled",
            "owner_approval_confirmed",
            "grant_association_confirmed",
            "network_route_confirmed",
            "designated_state_continuity_confirmed",
        ):
            if activation[key] is not True:
                raise ValueError
        for key in (
            "owner_approval_reference",
            "grant_confirmation_reference",
            "network_confirmation_reference",
            "state_confirmation_reference",
        ):
            if (
                type(activation[key]) is not str
                or re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", activation[key]) is None
            ):
                raise ValueError
    except Exception:
        fail("ReportActivationBlocked")


@contextlib.contextmanager
def process_deadline(*, deadline=None):
    def expired(_signum, _frame):
        fail("ReportDeadline")

    previous = signal.getsignal(signal.SIGALRM)
    old_timer = signal.getitimer(signal.ITIMER_REAL)
    if old_timer != (0.0, 0.0):
        fail("ReportDeadline")  # Do not override another operation's timer.
    remaining = PROCESS_SECONDS if deadline is None else deadline - time.monotonic()
    if not math.isfinite(remaining) or remaining <= 0:
        fail("ReportDeadline")
    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, remaining)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def collect(client, models, protocol, guard, secrets=(), *, binding=None):
    invocation_id = guard.record["invocation_id"]
    target = COMMAND if binding is None else binding.COMMAND
    body = reader.BODY if binding is None else binding.BODY
    body_hash = reader.BODY_HASH if binding is None else binding.BODY_HASH
    describe = reader.payload_for() if binding is None else binding.payload("DescribeCommands")
    invoke = invoke_payload() if binding is None else binding.payload("InvokeCommand")

    def call(action, payload):
        protocol.expect(action, payload)
        with reader._retained._quiet_sdk():
            request = getattr(models, action + "Request")()
            request.from_json_string(json.dumps(payload))
            return getattr(client, action)(request)

    try:
        if (
            guard.record["submitted_at"] is not None
            and not guard.record["terminal"]
            and invocation_id is None
        ):
            fail("UnresolvedSubmission")
        sanitizer = reader.sanitize_response if binding is None else binding.sanitize_response
        settings = sanitizer(call("DescribeCommands", describe))
        if settings["settings_accepted"] is not True:
            fail("SettingsRejected")
        if guard.record["terminal"]:
            guard.reserve()
            response = call("InvokeCommand", invoke)
            invocation_id = identifier(response.InvocationId, secrets)
            guard.record["invocation_id"] = invocation_id
            guard.save()
        identifier(invocation_id, secrets)
        for index in range(MAX_POLLS):
            poll = task_payload(invocation_id) if binding is None else binding.poll_payload(invocation_id)
            response = call("DescribeInvocationTasks", poll)
            rows = response.InvocationTaskSet
            if (
                type(response.TotalCount) is not int
                or type(rows) is not list
                or response.TotalCount != len(rows)
                or len(rows) > 1
            ):
                fail("TaskRejected")
            if rows:
                task = rows[0]
                if (
                    task.InvocationId != invocation_id
                    or task.CommandId != target
                    or task.InstanceId != INSTANCE
                ):
                    fail("TaskRejected")  # Do not inspect unrelated command/output.
                task_id = identifier(task.InvocationTaskId, secrets)
                if guard.record["task_id"] not in (None, task_id):
                    fail("TaskRejected")
                if guard.record["task_id"] is None:
                    guard.record["task_id"] = task_id
                    guard.save()
                if task.TaskStatus in TERMINAL:
                    guard.record.update(terminal=True, blocked=True)
                    guard.save()  # Any terminal validation failure stops further submissions.
                    if task.TaskStatus != "SUCCESS":
                        fail("TaskFailed")
                    document = task.CommandDocument
                    if (
                        document.CommandType != "SHELL"
                        or document.Username != "root"
                        or document.WorkingDirectory != "/"
                        or type(document.Timeout) is not int
                        or document.Timeout != 50
                        or document.OutputCOSBucketUrl != ""
                        or document.OutputCOSKeyPrefix != ""
                        or document.Content != base64.b64encode(body).decode("ascii")
                    ):
                        fail("SettingsRejected")
                    result = task.TaskResult
                    if (
                        type(result.ExitCode) is not int
                        or result.ExitCode != 0
                        or type(result.Dropped) is not int
                        or result.Dropped != 0
                        or result.OutputUrl != ""
                        or result.OutputUploadCOSErrorInfo != ""
                    ):
                        fail("OutputRejected")
                    validator = validate_report if binding is None else binding.validate_report
                    report = validator(
                        result.Output, guard.record["submitted_at"], time.time()
                    )
                    protocol.within_deadline()
                    clean = {
                        "result": "success",
                        "invocation_id": invocation_id,
                        "task_id": task_id,
                        "verified_command_sha256": body_hash,
                        "report": report,
                        "RequestId": reader._retained._request_id(response.RequestId, secrets),
                    }
                    serialized = json.dumps(clean, separators=(",", ":"), allow_nan=False)
                    if any(secret and secret in serialized for secret in secrets):
                        fail("OutputRejected")
                    guard.record["blocked"] = False
                    guard.save()
                    return clean
                if task.TaskStatus not in PENDING:
                    fail("TaskRejected")
            if index + 1 < MAX_POLLS:
                protocol.within_deadline()
                time.sleep(min(POLL_SECONDS, max(0, protocol.deadline - time.monotonic())))
        fail("PollLimit")
    except BaseException as exc:
        return {
            "result": "error",
            "action": protocol.action if protocol.action in protocol.counts else None,
            "invocation_id": invocation_id
            if invocation_id and not any(secret and secret in invocation_id for secret in secrets)
            else None,
            "error": safe_error(exc, secrets),
        }


def dry_run():
    return {
        "mode": "dry-run",
        "network_calls": 0,
        "credentials_accessed": False,
        "execution_activation": "disabled",
        "pre_read": reader.payload_for(),
        "invoke": invoke_payload(),
        "poll_filters": ["command-id", "instance-id", "invocation-id"],
        "max_polls": MAX_POLLS,
        "process_seconds": PROCESS_SECONDS,
        "maximum_decoded_output_bytes": MAX_OUTPUT_BYTES,
        "automatic_invocation_retries": 0,
        "state_directory": str(STATE_DIR),
        "singleflight_scope": "only_processes_sharing_designated_saved_state; unresolved_attempt_blocks_new_submission",
    }


def live_report(*, authorized=False):
    if authorized is not True:
        fail("LiveReportFlagRequired")
    require_activation()  # No SDK import, environment value or state write before this gate.
    with process_deadline(), Guard() as guard:
        reader.trusted_system_ca()
        with reader._retained._quiet_sdk():
            *_, models = reader._sdk()
        if not all(reader.os.environ.get(key) for key in reader.ENV_KEYS):
            raise reader.ReadOnlyError("CredentialsMissing")
        secret_id, secret_key = (reader.os.environ[key] for key in reader.ENV_KEYS)
        secrets = (secret_id, secret_key)
        protocol = Protocol()
        try:
            with reader._retained._quiet_sdk():
                client = make_client(secret_id, secret_key, protocol)
            return {"mode": "live-report", **collect(client, models, protocol, guard, secrets)}
        except BaseException as exc:
            return {"mode": "live-report", "result": "error", "error": safe_error(exc, secrets)}


def main(argv=None):
    try:
        args = list(sys.argv[1:] if argv is None else argv)
        if args in (["--help"], ["-h"]):
            print(__doc__ + "\nUsage: tencent_tat_report.py [--live-report]")
            return 0
        if args not in ([], ["--live-report"]):
            fail("InvalidArguments")
        result = live_report(authorized=True) if args else dry_run()
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return int(result.get("result") == "error")
    except BaseException as exc:
        print(json.dumps({"result": "error", "error": safe_error(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Fixed report CLI using existing native Git authentication; closed by default.

No platform dispatcher, client factory, bootstrap, retry or background service.
Live/query require the fixed nonsecret activation record before SDK credentials.
Cold cache preparation is a separate explicit read-only command.
"""

from __future__ import annotations

import copy
import ctypes
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORIGIN_URL = "https://github.com/justintanghx/CostFlow.git"
ACTIVATION = Path("/workspace/.costflow-host-report-git-custody.activation.json")
ACTIVATION_SCHEMA = "costflow.host_report_git_activation.v1"
SDK_PINS = {
    "tencentcloud-sdk-python-common": "3.1.177", "tencentcloud-sdk-python-lighthouse": "3.1.177",
    "tencentcloud-sdk-python-tat": "3.1.106", "requests": "2.34.2", "certifi": "2026.7.22",
    "charset-normalizer": "3.5.2", "idna": "3.20", "urllib3": "2.8.0",
}
LOCK_HASHES = {
    "tencent-readonly-sdk.txt": "8e1bbb6b092321d87c4905add37a539644af72398a277c6a9f9176d0678b24a9",
    "tencent-tat-readonly-sdk.txt": "70a170d59650e652c3ef971f32ab6da601f46749989ea212e70071525faadac2",
}
REFERENCES = ("owner_approval_reference", "broken_continuity_reference",
              "old_submitters_fenced_reference", "unknown_submissions_resolved_reference", "grant_route_reference")


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


custody = load("costflow_native_report_custody", "host_report_git_custody.py")
runner = load("costflow_native_report_process", "phase7s_pytest_lanes.py")
report = custody.report
LOCAL_CODES = frozenset({
    "CustodyActivationBlocked", "ActivationRejected", "SourceBindingRejected", "SDKLockRejected",
    "ClockUntrusted", "GitUnavailable", "GitDeadline", "GitCleanupFailed", "RouteRejected",
    "RefRejected", "RefRewritten", "ParentRejected", "TreeRejected", "LedgerRejected",
    "HistoryBudget", "CachePreparationRequired", "CASConflict", "WriteUnconfirmed",
    "UnknownSubmissionBlocked", "InvocationNotOwned", "TerminalNotOwned", "RequestUnresolved",
    "HourlyLimit", "TaskRejected", "TerminalRejected", "InvalidArguments",
})


class _Timeval(ctypes.Structure):
    _fields_ = [("seconds", ctypes.c_long), ("microseconds", ctypes.c_long)]


class _NtpTimeval(ctypes.Structure):
    _fields_ = [("time", _Timeval), ("maxerror", ctypes.c_long), ("esterror", ctypes.c_long),
               ("tai", ctypes.c_long), ("reserved", ctypes.c_long * 4)]


class KernelClock:
    """Read-only Linux/glibc NTP getter, not a caller-provided trust boolean."""

    def __init__(self):
        if sys.platform != "linux" or ctypes.sizeof(ctypes.c_long) != 8 or ctypes.sizeof(_NtpTimeval) != 72:
            custody.stop("ClockUntrusted")
        try:
            self.getter = ctypes.CDLL(None, use_errno=True).ntp_gettimex
            self.getter.argtypes = [ctypes.POINTER(_NtpTimeval)]
            self.getter.restype = ctypes.c_int
        except (AttributeError, OSError):
            custody.stop("ClockUntrusted")
        self.previous = None

    def sample(self):
        value = _NtpTimeval()
        before = time.monotonic()
        state = self.getter(ctypes.byref(value))  # Pure getter: no clock adjustment API.
        after = time.monotonic()
        if (state != 0 or not 0 <= value.maxerror <= 1_000_000 or not 0 <= value.esterror <= 1_000_000
                or not 0 <= value.time.microseconds < 1_000_000 or value.time.seconds <= 0
                or after - before > 1):
            custody.stop("ClockUntrusted")
        utc = value.time.seconds + value.time.microseconds / 1_000_000
        if self.previous:
            old_utc, old_mono = self.previous
            if utc < old_utc or abs((utc - old_utc) - (after - old_mono)) > 2:
                custody.stop("ClockUntrusted")
        self.previous = utc, after
        return custody.ClockSample(value.time.seconds, True)


class NativeGit(custody.OfflineGit):
    """Fixed origin/ref transport plus local immutable objects, never a ref initializer.

    Existing Git credentials stay with Git. No credential value/config is copied,
    discovered or logged. The CLI supplies authorization only after its fixed gate.
    head() is the last exact remote observation; writes are fenced by pre-push
    old-OID validation and receive-pack's atomic old-OID transaction.
    """

    def __init__(self, *, deadline, authorized=False, scope=None):
        self.ref = custody.REF if scope is None else scope.REF
        self.state_file = custody.STATE_FILE if scope is None else scope.STATE_FILE
        self.branch = custody.BRANCH if scope is None else scope.BRANCH
        if authorized is not True:
            custody.stop("CustodyActivationBlocked")
        self.path, self.deadline = ROOT, deadline
        self.executable = shutil.which("git")
        self.observed_sha = None
        self._parents, self._records = {}, {}
        self.network_counts = {"ls-remote": 0, "fetch": 0, "push": 0}
        self.cleanup = None
        if self.executable is None or self.git("remote", "get-url", "origin").decode().strip() != ORIGIN_URL:
            custody.stop("RouteRejected")
        if self.git("remote", "get-url", "--push", "origin").decode().strip() != ORIGIN_URL:
            custody.stop("RouteRejected")

    def _process(self, args, *, data=None, limit=1024 * 1024, network=None):
        remaining = self.deadline - time.monotonic()
        if remaining <= 4:
            custody.stop("GitDeadline")
        command = [self.executable, "--no-optional-locks", "--no-replace-objects", "-c", "core.hooksPath=" + os.devnull,
                   "-c", "commit.gpgsign=false", "-c", "user.name=CostFlow report custody",
                   "-c", "user.email=custody@example.invalid", "-C", str(self.path), *args]
        if network:
            self.network_counts[network] += 1
            command = ["/usr/bin/env", "GIT_TERMINAL_PROMPT=0", *command]
        process = subprocess.Popen(command, stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        process._costflow_spawn_identity = runner._lane_process_identity(process.pid)
        try:
            output, _ = process.communicate(data, timeout=min(10, remaining - 4))
        except BaseException:
            self.cleanup = runner._terminate_lane_process(process, grace=0.2)
            error = custody.CustodyError("GitDeadline" if self.cleanup["cleanup_complete"] else "GitCleanupFailed")
            error.cleanup_receipt = self.cleanup
            raise error from None
        finally:
            for stream in (process.stdin, process.stdout):
                if stream is not None:
                    stream.close()
        if len(output) > limit:
            custody.stop("GitUnavailable")
        return subprocess.CompletedProcess([], process.returncode, output)

    def git(self, *args, data=None, limit=1024 * 1024, check=True):
        result = self._process(args, data=data, limit=limit)
        if check and result.returncode:
            custody.stop("GitUnavailable")
        return result.stdout if check else result.returncode

    def refresh(self, *, fetch=False):
        result = self._process(("ls-remote", "--symref", "--refs", "origin", self.ref), limit=256, network="ls-remote")
        match = re.fullmatch(rb"([0-9a-f]{40})\t" + self.ref.encode() + rb"\n", result.stdout)
        if result.returncode or match is None or match[1] == b"0" * 40:
            custody.stop("RefRejected")  # A missing ref never grants creation authority.
        sha = match[1].decode()
        if self.git("cat-file", "-e", sha + "^{commit}", check=False):
            if not fetch:
                custody.stop("CachePreparationRequired")
            result = self._process(("fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
                                    "--refmap=", "origin", sha), network="fetch")
            if result.returncode or self.git("cat-file", "-e", sha + "^{commit}", check=False):
                custody.stop("GitUnavailable")
        self.observed_sha = sha
        return sha

    def head(self):
        if self.observed_sha is None:
            custody.stop("RefRejected")
        return self.observed_sha

    def _remember(self, cache, sha, value):
        if sha not in cache and len(cache) >= custody.MAX_OFFLINE_HISTORY + 2:
            custody.stop("HistoryBudget")
        cache[sha] = copy.deepcopy(value)
        return copy.deepcopy(value)

    def parents(self, sha):
        if sha not in self._parents:
            self._remember(self._parents, sha, super().parents(sha))
        return copy.deepcopy(self._parents[sha])

    def record(self, sha):
        if sha not in self._records:
            self._remember(self._records, sha, super().record(sha))
        return copy.deepcopy(self._records[sha])

    def readback(self, sha):
        if self.refresh() != sha:
            custody.stop("WriteUnconfirmed")
        self._parents.pop(sha, None)
        self._records.pop(sha, None)
        super().readback(sha)  # Exact remote OID binds these immutable local objects.

    def update_ref(self, *, sha, expected_sha, force=False):
        if force is not False or not custody.hex_value(expected_sha, 40) or self.parents(sha) != [expected_sha]:
            custody.stop("ParentRejected")
        with tempfile.TemporaryDirectory(prefix="costflow-fixed-prepush-") as temporary:
            directory = Path(temporary)
            denied = directory / "denied"
            hook = directory / "pre-push"
            text = ("#!" + sys.executable + "\nimport sys\nfrom pathlib import Path\n"
                    + "raw=sys.stdin.read(1025)\nrows=raw.splitlines()\n"
                    + "allowed=len(raw)<=1024 and len(rows)==1 and sys.argv[1:]==" + repr(["origin", ORIGIN_URL]) + "\n"
                    + "fields=rows[0].split() if rows else []\n"
                    + "allowed=allowed and len(fields)==4 and fields[1:]=="
                    + repr([sha, self.ref, expected_sha]) + "\n"
                    + "if not allowed:\n Path(" + repr(str(denied)) + ").write_bytes(b'CASConflict')\n sys.exit(1)\n")
            hook.write_text(text)
            hook.chmod(0o700)  # Only this newly owned temporary transport hook.
            result = self._process(("-c", "core.hooksPath=" + str(directory), "push", "--porcelain",
                                    "--no-force", "--no-follow-tags", "--no-mirror", "--recurse-submodules=no",
                                    "origin", sha + ":" + self.ref), limit=4096, network="push")
            if denied.exists():
                custody.stop("CASConflict")
            if result.returncode:
                custody.stop("GitUnavailable")  # May be accepted: caller keeps WriteUncertain, no retry.


def sdk_models():
    if sys.version_info[:3] != (3, 13, 7):
        custody.stop("SDKLockRejected")
    for name, digest in LOCK_HASHES.items():
        if hashlib.sha256((ROOT / "requirements" / name).read_bytes()).hexdigest() != digest:
            custody.stop("SDKLockRejected")
    for name, version in SDK_PINS.items():
        try:
            installed = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            custody.stop("SDKLockRejected")
        if installed != version:
            custody.stop("SDKLockRejected")
    with report.reader._retained._quiet_sdk():
        *_, models = report.reader._sdk()
    return models


def activation():
    keys = {"schema", "enabled", "repository", "ref", "operation_sha256", "source_commit", "source_tree",
            "installation_epoch", "anchor_sha", *REFERENCES}
    try:
        fd = os.open(ACTIVATION, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        custody.stop("CustodyActivationBlocked")
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1 or not 0 < info.st_size <= 4096):
            custody.stop("ActivationRejected")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            value = report.strict_json(stream.read(4097))
    finally:
        os.close(fd)
    if type(value) is not dict or set(value) != keys or value["enabled"] is not True:
        custody.stop("CustodyActivationBlocked")
    if (value["schema"] != ACTIVATION_SCHEMA or value["repository"] != custody.REPOSITORY
            or value["ref"] != custody.REF or value["operation_sha256"] != custody.OPERATION_SHA256
            or not custody.hex_value(value["source_commit"], 40) or not custody.hex_value(value["source_tree"], 40)
            or not custody.hex_value(value["installation_epoch"], 32) or not custody.hex_value(value["anchor_sha"], 40)
            or any(type(value[key]) is not str or re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", value[key]) is None
                   for key in REFERENCES)):
        custody.stop("ActivationRejected")
    executable = shutil.which("git")
    for args, expected in ((["rev-parse", "HEAD"], value["source_commit"]),
                           (["rev-parse", "HEAD^{tree}"], value["source_tree"]),
                           (["status", "--porcelain=v1", "--untracked-files=all"], "")):
        result = subprocess.run([executable, "-C", str(ROOT), *args], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=3, check=False)
        if result.returncode or result.stdout.decode().strip() != expected:
            custody.stop("SourceBindingRejected")
    return value


def credentials():
    # Same existing secure-channel variables as the retained client, only after
    # activation, source, SDK, trusted time and custody snapshot checks passed.
    try:
        return tuple(os.environ[key] for key in report.reader.ENV_KEYS)
    except KeyError:
        raise report.reader.ReadOnlyError("CredentialsMissing") from None


def error_result(exc, *, owner=None, protocol=None, invocation_id=None, secrets=()):
    if isinstance(exc, custody.CustodyError):
        code = str(exc) if str(exc) in LOCAL_CODES else "CustodyBlocked"
        error = {"code": code, "RequestId": None}
    else:
        error = report.safe_error(exc, secrets)
    result = {"result": "error", "action": protocol.action if protocol else None,
              "invocation_id": invocation_id, "error": error}
    if owner and owner.unconfirmed:
        proposal = owner.unconfirmed
        result["unconfirmed_write"] = {"expected_sha": proposal.expected_sha, "proposed_sha": proposal.sha,
                                       "phase": proposal.record["phase"], "request_id": proposal.record["request_id"]}
    cleanup = getattr(exc, "cleanup_receipt", None)
    if cleanup is None and owner:
        cleanup = getattr(owner.store, "cleanup", None)
    if cleanup is not None:
        result["git_cleanup"] = cleanup
    return result


def sdk_call(client, models, protocol, action, payload):
    protocol.expect(action, payload)
    with report.reader._retained._quiet_sdk():
        request = getattr(models, action + "Request")()
        request.from_json_string(json.dumps(payload))
        response = getattr(client, action)(request)
    protocol.within_deadline()
    return response


def poll_known(owner, client, models, protocol, clock, *, query_only, secrets=(), sleep=time.sleep, package=None):
    package = report if package is None else package
    state = owner.snapshot().record
    invocation_id = state["invocation_id"]
    if invocation_id is None:
        custody.stop("UnknownSubmissionBlocked")
    report.identifier(invocation_id, secrets)
    task_id = state["task_id"]
    for index in range(report.MAX_POLLS):
        response = sdk_call(client, models, protocol, "DescribeInvocationTasks", package.task_payload(invocation_id))
        rows = response.InvocationTaskSet
        if (type(response.TotalCount) is not int or type(rows) is not list
                or response.TotalCount != len(rows) or len(rows) > 1):
            report.fail("TaskRejected")
        if rows:
            task = rows[0]
            if (task.InvocationId != invocation_id or task.CommandId != package.COMMAND
                    or task.InstanceId != report.INSTANCE):
                report.fail("TaskRejected")
            observed_id = report.identifier(task.InvocationTaskId, secrets)
            if not re.fullmatch(r"invt-[a-z0-9]{1,64}", observed_id) or task_id not in (None, observed_id):
                report.fail("TaskRejected")
            task_id = observed_id
            if task.TaskStatus in report.TERMINAL:
                request_id = report.reader._retained._request_id(response.RequestId, secrets)
                now = clock.sample()
                if query_only:
                    custody.checked_time(now, state["updated_at"])
                    result = {"result": "success", "mode": "query-known", "invocation_id": invocation_id,
                              "task_id": task_id, "task_status": task.TaskStatus, "report_qualified": False,
                              "RequestId": request_id, "custody_written": False}
                    try:
                        validated = custody.validate_terminal(task, state["submitted_at"], now.utc_seconds, secrets, scope=owner.scope)
                        if state["report_sha256"] and hashlib.sha256(custody.canonical(validated)).hexdigest() != state["report_sha256"]:
                            custody.stop("TerminalRejected")
                    except custody.CustodyError as exc:
                        if str(exc) != "TerminalRejected":
                            raise
                    else:
                        result.update(report_qualified=True, report=validated,
                                      verified_command_sha256=package.reader.BODY_HASH)
                    protocol.within_deadline()
                    return result
                _, validated = owner.finish(response, now, secrets=secrets, return_report=True)
                protocol.within_deadline()
                return {"result": "success", "mode": "live-report",
                        "invocation_id": invocation_id, "task_id": task_id,
                        "verified_command_sha256": package.reader.BODY_HASH, "report": validated,
                        "RequestId": request_id, "custody_written": True}
            if task.TaskStatus not in report.PENDING:
                report.fail("TaskRejected")
        if index + 1 < report.MAX_POLLS:
            protocol.within_deadline()
            sleep(min(report.POLL_SECONDS, max(0, protocol.deadline - time.monotonic())))
    report.fail("PollLimit")


def run_fixed_report(owner, client, models, protocol, clock, *, query_only=False, secrets=(), sleep=time.sleep, package=None):
    selected = report if package is None else package
    invocation_id = None
    try:
        if selected is not (report if owner.scope is None else owner.scope.REPORT):
            report.fail("ScopeRejected")
        if ((package is None and protocol.binding is not None)
                or (package is not None and protocol.binding is not package)
                or protocol.max_polls != report.MAX_POLLS):
            report.fail("ScopeRejected")
        settings = selected.reader.sanitize_response(sdk_call(client, models, protocol, "DescribeCommands", selected.reader.payload_for()))
        if settings["settings_accepted"] is not True:
            report.fail("SettingsRejected")
        if not query_only:
            owner.reserve(clock.sample())
            owner.prepare_invoke(clock.sample())
            owner.store.refresh()  # Fresh exact ref before consuming the same PID's permit.
            plan = owner.invoke_plan()
            response = sdk_call(client, models, protocol, plan["action"], plan["payload"])
            invocation_id = report.identifier(response.InvocationId, secrets)
            owner.record_invocation(invocation_id, clock.sample())
        else:
            invocation_id = owner.snapshot().record["invocation_id"]
        return poll_known(owner, client, models, protocol, clock, query_only=query_only, secrets=secrets, sleep=sleep, package=selected)
    except BaseException as exc:
        return error_result(exc, owner=owner, protocol=protocol, invocation_id=invocation_id, secrets=secrets)


def execute(mode):
    """Actual CLI driver. One fixed deadline starts before gate/SDK/Git preparation."""
    deadline = time.monotonic() + report.PROCESS_SECONDS
    owner = protocol = None
    secrets = ()
    try:
        with report.process_deadline(deadline=deadline):
            binding = activation()
            store = NativeGit(deadline=deadline, authorized=True)
            store.refresh(fetch=mode == "prepare-cache")
            owner = custody.Custody(store, epoch=binding["installation_epoch"], anchor_sha=binding["anchor_sha"])
            state = owner.snapshot().record
            if mode == "prepare-cache":
                return {"result": "success", "mode": mode, "observed_sha": store.head(), "remote_written": False,
                        "invoke_enabled": False, "network_counts": store.network_counts}
            if mode == "query-known" and state["invocation_id"] is None:
                custody.stop("UnknownSubmissionBlocked")
            if mode == "live-report" and state["phase"] not in {"ready", "completed"}:
                custody.stop("RequestUnresolved")
            models = sdk_models()
            clock = KernelClock()
            custody.checked_time(clock.sample(), state["updated_at"])
            secret_id, secret_key = credentials()
            if not secret_id or not secret_key:
                raise report.reader.ReadOnlyError("CredentialsMissing")
            secrets = secret_id, secret_key
            protocol = report.Protocol(deadline=deadline)
            with report.reader._retained._quiet_sdk():
                client = report.make_client(secret_id, secret_key, protocol)
            result = run_fixed_report(owner, client, models, protocol, clock,
                                      query_only=mode == "query-known", secrets=secrets)
            result["request_counts"] = protocol.counts
            result["network_counts"] = store.network_counts
            return result
    except BaseException as exc:
        return error_result(exc, owner=owner, protocol=protocol, secrets=secrets)


def doctor():
    sdk_models()
    clock = KernelClock()
    sample = clock.sample()
    return {"result": "success", "mode": "offline-doctor", "python": sys.version.split()[0], "sdk_pins": SDK_PINS,
            "kernel_clock_synchronized": sample.trusted, "live_authorized": False,
            "credentials_read": False, "network_calls": 0, "runtime_initialized": False}


def diagnostic_plan():
    """Offline scope review only; never activate or widen the retained v2 route."""
    inventory = load("costflow_prepared_tls_scope", "ops_host_inventory.py")
    versioned = load("costflow_prepared_tls_v1_cli", "tls_diagnostic_cli_v1.py").plan()
    return {
        "mode": "diagnostic-plan", "live_authorized": False, "activation_ready": False,
        "runtime_initialized": False, "credentials_read": False, "network_calls": 0,
        "instance_id": report.INSTANCE, "region": report.REGION,
        "tls_schema": inventory.TLS_SCHEMA, "hostname": inventory.TLS_HOSTNAME,
        "public_certificate_path": str(inventory.TLS_CERTIFICATE),
        "monitor_units": list(inventory.TLS_MONITOR_UNITS),
        "monitor_script_path": str(inventory.TLS_MONITOR_SCRIPT),
        "monitor_identity_verified": True,
        "monitor_binding_observed_at": inventory.TLS_MONITOR_BINDING_OBSERVED_AT,
        "monitor_expected_schedule": inventory.TLS_MONITOR_EXPECTED_SCHEDULE,
        "retained_command_id": report.COMMAND, "new_command_id": None,
        "versioned_cli": "scripts/tls_diagnostic_cli_v1.py",
        "host_entry": "/usr/local/libexec/costflow/tls-diagnostic-v1.py",
        "operation_sha256": versioned["operation_sha256"],
        "helper_sha256": versioned["helper_sha256"],
        "inventory_sha256": versioned["inventory_sha256"],
        "activation_gaps": ["owner_installation_and_source_activation",
                            "new_fixed_command_id_and_owner_grant"],
    }


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if args in (["--help"], ["-h"]):
            print("Usage: host_report_git_orchestration.py [--doctor|--diagnostic-plan|--prepare-cache|--live-report|--query-known]\n"
                  "Closed by default. No automatic state initialization, Invoke retry or scheduling.")
            return 0
        if not args:
            result = {"mode": "prepared-disabled", "live_authorized": False, "runtime_initialized": False}
        elif args == ["--doctor"]:
            result = doctor()
        elif args == ["--diagnostic-plan"]:
            result = diagnostic_plan()
        elif len(args) == 1 and args[0] in {"--prepare-cache", "--live-report", "--query-known"}:
            result = execute(args[0][2:])
        else:
            custody.stop("InvalidArguments")
    except BaseException as exc:
        result = error_result(exc)
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":"), allow_nan=False))
    return int(result.get("result") == "error")


if __name__ == "__main__":
    raise SystemExit(main())

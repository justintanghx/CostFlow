"""Disabled public signed-wrapper import at locked vpk's official signTemplate.

No signer, credentials, key/store mutation, installer, network API or publisher.
The caller still authenticates the first-stage producer/CI and native result
artifacts. Hash-consistent JSON alone never verifies a wrapper signature: each
import runs the separately pinned read-only native verifier against actual PE
bytes. Real signature production/authority is deliberately outside this module.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import release_signing_preflight as gate  # noqa: E402

STUB, SETUP = "CostFlow_ExecutionStub.exe", "CostFlow-win-Setup.exe"
# CodeSign(packDir) applies this to all PE paths; CreateSetupPackage does not.
SIGN_EXCLUDE = r"(?i)^(?!.*[\\/]CostFlow_ExecutionStub\.exe$).*$"
MODULE = "scripts/cloud_wrapper_checkpoint.py"
VERIFIER = "scripts/Verify-CostFlowWrapperSignature.ps1"
SCHEMA = "costflow.wrapper_checkpoint.v1"
CLEANUP = {
    "certificate_absent": True,
    "key_container_absent": True,
    "mutation_outcome_known": True,
    "key_creation_confirmed": True,
    "certificate_creation_confirmed": True,
    "ownership_identity_verified": True,
    "key_handle_delete_succeeded": True,
    "certificate_context_delete_succeeded": True,
    "provider_release_succeeded": True,
    "key_finalized": True,
    "script_private_blob_file_created": False,
    "buffer_clear_attempted": True,
    "secret_references_released": True,
    "abrupt_termination_proved": False,
}
NATIVE_CODES = {
    "ProviderOpen": "0x00000000",
    "Create": "0x00000000",
    "NativeCreate": "0x00000000",
    "LoadPrivateBlob": "0x00000000",
    "ExportPolicy": "0x00000000",
    "Finalize": "0x00000000",
    "KeyDelete": "0x00000000",
    "KeyFree": None,
    "ProviderFree": "0x00000000",
    "CertificateAdd": True,
    "CertificateAddError": "0x00000000",
    "CertificateDelete": True,
    "CertificateDeleteError": "0x00000000",
    "ExceptionOperations": [],
}

# Acceptance lives only in the packing controller. Public files cannot restore it.
_INVOCATIONS = {}


def budget(deadline, cap=90):
    left = deadline - time.monotonic()
    require(left > 0, "DEADLINE")
    return min(cap, left)


class Invocation:
    def __init__(self, output):
        self.id = uuid.uuid4().hex
        self.output = str(output)
        self.pid = os.getpid()
        self.accepted = {}
        self.started = {}
        self.deadline = time.monotonic() + 1200
        self.cancelled = False
        self.completed = False
        self.config_sha = None
        self.runtime_stages = {}
        _INVOCATIONS[self.id] = self

    def check(self, context):
        require(not self.cancelled and self.pid == os.getpid()
                and self.output == context["output"] and self.id == context["invocation"],
                "INVOCATION")
        budget(self.deadline)

    def poll(self, context, owner):
        self.check(context)
        directory = Path(self.output) / "wrapper-events"
        for role in ("stub", "setup"):
            ready = directory / (role + ".ready.json")
            if role not in self.started and ready.exists():
                value = gate._json(ready, gate._sha256(ready))
                require(set(value) == {"invocation", "pid", "role", "config_sha256"}
                        and value["invocation"] == self.id and value["role"] == role
                        and value["config_sha256"] == self.config_sha, "CALLBACK_BINDING")
                require(role == "stub" or "stub" in self.accepted, "PHASE_ORDER")
                birth = owner.callback_identity(value["pid"], context, self.config_sha)
                self.started[role] = birth
                if "_owner" in context:
                    target = owner.callback_target(value["pid"], context, self.config_sha, birth)
                    self.runtime_stages[role] = context["_owner"].wrapper_target(role, target)
                    require(owner.callback_identity(value["pid"], context, self.config_sha) == birth,
                            "CALLBACK_IDENTITY")
                write_json(directory / (role + ".start.json"), {
                    "invocation": self.id, "deadline": self.deadline,
                    "accepted": self.accepted,
                    **({"runtime_stages": self.runtime_stages} if "_owner" in context else {}),
                })
            done = directory / (role + ".done.json")
            if role in self.started and role not in self.accepted and done.exists():
                value = gate._json(done, gate._sha256(done))
                require(set(value) == {"invocation", "pid", "role", "event_sha256"}
                        and value["invocation"] == self.id and value["role"] == role,
                        "CALLBACK_BINDING")
                birth = owner.callback_identity(value["pid"], context, self.config_sha)
                require(birth == self.started[role], "CALLBACK_IDENTITY")
                path = directory / (role + ".json")
                require(gate._sha256(path) == value["event_sha256"], "EVENT_DRIFT")
                self.accepted[role] = value["event_sha256"]
                write_json(directory / (role + ".accepted.json"), {"invocation": self.id})


def publish_json(pending, path):
    """Atomic same-directory rename, refusing every existing destination."""
    if os.name == "nt":
        # Windows rename refuses an existing destination; never use replace.
        os.rename(pending, path)
    else:
        import ctypes

        require(sys.platform == "linux", "ATOMIC_PUBLISH_UNSUPPORTED")
        rename = ctypes.CDLL(None, use_errno=True).renameat2
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
                           ctypes.c_uint]
        rename.restype = ctypes.c_int
        # AT_FDCWD, RENAME_NOREPLACE. No link/unlink window with st_nlink=2.
        if rename(-100, os.fsencode(pending), -100, os.fsencode(path), 1) != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), str(path))


def write_json(path, value):
    fd, name = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".pending", dir=path.parent)
    pending = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        publish_json(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def invocation(context):
    state = context.get("_invocation")
    require(isinstance(state, Invocation), "INVOCATION_REQUIRED")
    state.check(context)
    return state


def barrier(context, role, phase, value):
    directory = Path(context["output"]) / "wrapper-events"
    write_json(directory / (role + "." + phase + ".json"), {
        "invocation": context["invocation"], "pid": os.getpid(), "role": role, **value,
    })
    reply = directory / (role + (".start.json" if phase == "ready" else ".accepted.json"))
    while not reply.exists():
        budget(context["deadline"])
        time.sleep(0.01)
    result = gate._json(reply, gate._sha256(reply))
    require(result["invocation"] == context["invocation"], "INVOCATION")
    return result


class WindowsJob:
    """Unnamed owned job; children inherit membership, with no breakaway flags."""
    def __init__(self):
        import ctypes
        from ctypes import wintypes as w

        class Basic(ctypes.Structure):
            _fields_ = [("per_process", ctypes.c_longlong), ("per_job", ctypes.c_longlong),
                        ("flags", w.DWORD), ("minimum", ctypes.c_size_t),
                        ("maximum", ctypes.c_size_t), ("active_limit", w.DWORD),
                        ("affinity", ctypes.c_size_t), ("priority", w.DWORD),
                        ("scheduling", w.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in
                        ("read_ops", "write_ops", "other_ops", "read", "write", "other")]

        class Extended(ctypes.Structure):
            _fields_ = [("basic", Basic), ("io", IO), ("process_memory", ctypes.c_size_t),
                        ("job_memory", ctypes.c_size_t), ("peak_process", ctypes.c_size_t),
                        ("peak_job", ctypes.c_size_t)]

        class Accounting(ctypes.Structure):
            _fields_ = [(name, ctypes.c_longlong) for name in
                        ("user", "kernel", "period_user", "period_kernel")] + [
                            (name, w.DWORD) for name in ("faults", "total", "active", "terminated")]

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        definitions = {
            "CreateJobObjectW": ([w.LPVOID, w.LPCWSTR], w.HANDLE),
            "SetInformationJobObject": ([w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD], w.BOOL),
            "AssignProcessToJobObject": ([w.HANDLE, w.HANDLE], w.BOOL),
            "QueryInformationJobObject": ([w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, w.LPVOID], w.BOOL),
            "TerminateJobObject": ([w.HANDLE, w.UINT], w.BOOL),
            "IsProcessInJob": ([w.HANDLE, w.HANDLE, ctypes.POINTER(w.BOOL)], w.BOOL),
            "OpenProcess": ([w.DWORD, w.BOOL, w.DWORD], w.HANDLE),
            "CloseHandle": ([w.HANDLE], w.BOOL),
        }
        for name, (args, result) in definitions.items():
            getattr(api, name).argtypes, getattr(api, name).restype = args, result
        self.api, self.ctypes, self.accounting = api, ctypes, Accounting
        self.handle = api.CreateJobObjectW(None, None)
        require(bool(self.handle), "JOB_CREATE")
        limits = Extended()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE only
        if not api.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            api.CloseHandle(self.handle)
            require(False, "JOB_LIMIT")

    def assign(self, process):
        require(bool(self.api.AssignProcessToJobObject(self.handle, int(process._handle))), "JOB_ASSIGN")

    def contains(self, pid):
        from ctypes import wintypes
        handle = self.api.OpenProcess(0x1000, False, pid)
        require(bool(handle), "CALLBACK_HANDLE")
        try:
            answer = wintypes.BOOL()
            require(bool(self.api.IsProcessInJob(handle, self.handle, self.ctypes.byref(answer))), "JOB_QUERY")
            return bool(answer.value)
        finally:
            require(bool(self.api.CloseHandle(handle)), "CALLBACK_HANDLE_CLOSE")

    def close(self):
        complete = False
        try:
            require(bool(self.api.TerminateJobObject(self.handle, 2)), "JOB_TERMINATE")
            until = time.monotonic() + 3
            while True:
                row = self.accounting()
                require(bool(self.api.QueryInformationJobObject(
                    self.handle, 1, self.ctypes.byref(row), self.ctypes.sizeof(row), None)), "JOB_QUERY")
                if row.active == 0:
                    complete = True
                    break
                require(time.monotonic() < until, "TREE_CLEANUP_INCOMPLETE")
                time.sleep(0.01)
        finally:
            closed = bool(self.api.CloseHandle(self.handle))
            self.handle = None
        require(complete and closed, "TREE_CLEANUP_INCOMPLETE")


# The trusted launcher cannot start vpk until its retained handle is assigned.
_LAUNCHER = ("import json,subprocess,sys; request=json.loads(sys.stdin.readline()); "
             "incoming=open(request['stdin_path'],'rb') if request.get('stdin_path') else subprocess.DEVNULL; "
             "sys.exit(subprocess.call(request['args'],stdin=incoming))")


def process_identity_preflight():
    """Import the existing locked Windows dependency before creating a child."""
    try:
        import psutil
    except (ImportError, OSError):
        require(False, "PROCESS_IDENTITY_DEPENDENCY")
    return psutil.__version__


class OwnedCommand:
    def __init__(self, args, cwd, env, stream, stdin_path=None):
        if os.name == "nt":
            process_identity_preflight()
        self.job = WindowsJob() if os.name == "nt" else None
        self.process = None
        try:
            incoming = open(stdin_path, "rb") if stdin_path is not None and not self.job else None
            try:
                self.process = subprocess.Popen(
                    [sys.executable, "-I", "-B", "-c", _LAUNCHER] if self.job else args,
                    cwd=cwd, env=env, stdin=subprocess.PIPE if self.job else (incoming or subprocess.DEVNULL),
                    stdout=stream, stderr=subprocess.STDOUT, start_new_session=self.job is None,
                )
            finally:
                if incoming is not None:
                    incoming.close()
            if self.job:
                self.job.assign(self.process)
            from scripts.phase7s_pytest_lanes import _lane_process_identity
            self.birth = _lane_process_identity(self.process.pid)
            require(not self.birth.get("identity_error"), "PROCESS_IDENTITY")
            if self.job:
                # The launcher is still blocked on stdin: even an immediate
                # target exit cannot precede this retained birth/Job binding.
                self.process.stdin.write((json.dumps({"args": args, "stdin_path": str(stdin_path)
                                                     if stdin_path is not None else None}) + "\n").encode())
                self.process.stdin.close()
        except BaseException:
            self.close()
            raise

    def callback_identity(self, pid, context, config_sha):
        import psutil

        from scripts.phase7s_pytest_lanes import _lane_process_identity
        require(type(pid) is int and pid > 0, "CALLBACK_IDENTITY")
        row = _lane_process_identity(pid)
        require(not row.get("identity_error"), "CALLBACK_IDENTITY")
        require(self.job.contains(pid) if self.job else
                row.get("pgid") == self.process.pid and row.get("sid") == self.process.pid,
                "CALLBACK_OWNER")
        child = psutil.Process(pid)
        expected = [sys.executable, "-I", "-B", str(ROOT / MODULE), "--context",
                    str(Path(context["output"]) / "wrapper-context.json"),
                    "--context-sha256", config_sha, "--target"]
        args = child.cmdline()
        require(len(args) == len(expected) + 1
                and os.path.normcase(child.exe()) == os.path.normcase(str(Path(sys.executable).resolve()))
                and args[:-1] == expected, "CALLBACK_CODE")
        keys = ("pid", "starttime_ticks", "boot_id", "uid", "pgid", "sid") if os.name != "nt" else (
            "pid", "creation_time")
        birth = {key: row[key] for key in keys}
        after = _lane_process_identity(pid)
        require(all(after.get(key) == value for key, value in birth.items()),
                "CALLBACK_IDENTITY")
        return birth

    def callback_target(self, pid, context, config_sha, birth):
        import psutil

        require(self.callback_identity(pid, context, config_sha) == birth, "CALLBACK_IDENTITY")
        target = Path(psutil.Process(pid).cmdline()[-1])
        require(self.callback_identity(pid, context, config_sha) == birth, "CALLBACK_IDENTITY")
        return target

    def close(self):
        if self.job:
            try:
                self.job.close()
            finally:
                if self.process is not None:
                    if self.process.poll() is None:
                        self.process.kill()
                    self.process.wait(timeout=3)
                    incoming = self.process.stdin
                    if incoming is not None and not getattr(incoming, "closed", True):
                        incoming.close()
        elif self.process is not None:
            from scripts.phase7s_pytest_lanes import _terminate_lane_process
            self.process._costflow_spawn_identity = self.birth
            result = _terminate_lane_process(self.process, grace=0.3)
            require(result["cleanup_complete"] is True, "TREE_CLEANUP_INCOMPLETE")


def owned_command(args, cwd, env, stream, timeout_seconds, context=None, diagnostics=None, *, stdin_path=None):
    state = invocation(context) if context is not None else None
    deadline = min(time.monotonic() + timeout_seconds, state.deadline if state else float("inf"))
    if state:
        require(not state.completed and not state.started and not state.accepted, "COMMAND_REPLAY")
        state.deadline = deadline
    if diagnostics is not None:
        diagnostics["tree_cleanup_complete"] = False
    try:
        owner = OwnedCommand(args, cwd, env, stream, stdin_path) if stdin_path is not None else OwnedCommand(args, cwd, env, stream)
    except BaseException:
        if state:
            state.cancelled = True
        raise
    succeeded = False
    try:
        while True:
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired("owned pack command", timeout_seconds)
            if state:
                state.poll(context, owner)
            if owner.process.poll() is not None:
                succeeded = owner.process.returncode == 0
                return owner.process.returncode
            time.sleep(0.01)
    finally:
        if state and not succeeded:
            state.cancelled = True
        if diagnostics is not None:
            diagnostics["tree_cleanup_complete"] = False
        try:
            owner.close()
        except BaseException:
            if state:
                state.cancelled = True
            raise
        if diagnostics is not None:
            diagnostics["tree_cleanup_complete"] = True
        if state and succeeded:
            state.completed = True


def require(condition, code):
    gate._require(condition, "Wrapper checkpoint rejected: " + code, "WRAPPER_" + code)


def identity(path: Path) -> dict:
    gate._ordinary(path)
    size = path.stat().st_size
    require(0 < size <= gate.MAX_BYTES, "BYTES_CAP")
    return {"bytes": size, "sha256": gate._sha256(path)}


def bound(value: dict) -> Path:
    require(isinstance(value, dict) and set(value) == {"path", "bytes", "sha256"}, "DESCRIPTOR")
    require(isinstance(value["path"], str), "PATH")
    path = Path(value["path"])
    require(path.is_absolute() and ".." not in path.parts, "PATH")
    require(
        gate._same(identity(path), {key: value[key] for key in ("bytes", "sha256")}), "BYTE_DRIFT"
    )
    return path


def content(value):
    require(
        isinstance(value, dict)
        and set(value) == {"bytes", "sha256"}
        and type(value["bytes"]) is int
        and 0 < value["bytes"] <= gate.MAX_BYTES
        and gate._hex(value["sha256"]),
        "CONTENT_DESCRIPTOR",
    )
    return value


def load_plan(path, sha256, payload, version, inventory):
    plan = gate._json(Path(path), sha256)
    live = "owner_policy" in plan
    require(
        set(plan) - ({"owner_policy"} if live else set())
        == {
            "schema",
            "enabled",
            "import_approved",
            "signing_allowed",
            "promotion_allowed",
            "source",
            "version",
            "parent_handoff",
            "code",
            "verification_tools",
            "stages",
        }
        and plan["schema"] == SCHEMA,
        "PLAN_SCHEMA",
    )
    require(plan["enabled"] is True and plan["import_approved"] is True, "DISABLED")
    require(plan["signing_allowed"] is False and plan["promotion_allowed"] is False, "AUTHORITY")
    require(plan["version"] == version, "VERSION")
    code = {MODULE, VERIFIER}
    if live:
        from scripts import cloud_wrapper_live_owner as owner

        owner = owner.implementation(plan["owner_policy"])
        native_policy = owner.policy(plan["owner_policy"])
        require({key: plan["source"][key] for key in native_policy["source"]}
                == native_policy["source"], "SOURCE")
        code |= owner.CODE
    require(set(plan["code"]) == code, "CODE_PINS")
    for name, expected in plan["code"].items():
        require(gate._hex(expected) and gate._sha256(ROOT / name) == expected, "CODE_DRIFT")
    require(set(plan["verification_tools"]) == {"pwsh", "signtool"}, "VERIFIER_TOOLS")
    for item in plan["verification_tools"].values():
        bound(item)
    parent = bound(plan["parent_handoff"])
    if live and owner.__name__.endswith("cloud_derived_package_owner"):
        _, loaded = owner.verify_parent(parent, plan["parent_handoff"]["sha256"], payload)
    else:
        _, loaded = gate.verify_prepared_handoff(parent, plan["parent_handoff"]["sha256"], payload)
    require(gate._same(plan["source"], loaded["policy"]["source"]), "SOURCE")
    require(gate._same(inventory, loaded["readback"]["files"]), "PAYLOAD")
    require(set(plan["stages"]) == {"stub", "setup"}, "TARGET_SCOPE")
    for role, stage in plan["stages"].items():
        require(
            isinstance(stage, dict)
            and set(stage) == {"unsigned", "signed", "result", "dependency"},
            "STAGE",
        )
        if live:
            require(stage["unsigned"] is None and stage["signed"] is None and stage["result"] is None,
                    "LIVE_OUTPUT_PREDECLARED")
            require(role == "stub" or stage["dependency"] is None, "LIVE_DEPENDENCY_PREDECLARED")
        else:
            content(stage["unsigned"])
            content(stage["dependency"])
            bound(stage["signed"])
            bound(stage["result"])
        if role == "stub":
            require(stage["dependency"] == identity(parent), "PARENT_BINDING")
    return plan


def safe_command_path(path):
    # vpk quotes files, then runs its template through cmd.exe. Never accept
    # cmd expansions/metacharacters in any literal generated command path.
    value = str(path)
    require(re.fullmatch(r"[A-Za-z0-9_ :./\\-]+", value) is not None, "COMMAND_PATH")
    return '"' + value + '"'


def prepare(path, sha256, payload, version, inventory, output, *, deadline=None, owner=None):
    plan = load_plan(path, sha256, payload, version, inventory)
    require(not output.exists(), "OUTPUT_EXISTS")
    if deadline is not None:
        require(type(deadline) in (int, float) and 0 < deadline - time.monotonic() <= 1200,
                "DEADLINE")
    state = Invocation(output)
    if deadline is not None:
        state.deadline = min(state.deadline, deadline)
    context = {
        "schema": SCHEMA,
        "plan": {"path": str(Path(path).absolute()), "sha256": sha256},
        "payload": str(payload),
        "inventory": inventory,
        "version": version,
        "output": str(output),
        "plan_value": plan,
        "invocation": state.id,
        "deadline": state.deadline,
        "_invocation": state,
    }
    from scripts.cloud_derived_package_owner import DerivedNativeOwner
    from scripts.cloud_wrapper_live_owner import PreparedNativeOwner

    require(("owner_policy" in plan) == (type(owner) in (PreparedNativeOwner, DerivedNativeOwner)), "LIVE_OWNER_REQUIRED")
    if owner is not None:
        owner.bind(context)
        context["_owner"] = owner
    return context


def attach(context):
    from scripts.cloud_derived_package_owner import DerivedNativeOwner, public_temp

    derived_temp = ({"RUNNER_TEMP": public_temp(context["plan_value"]["owner_policy"])}
        if type(context.get("_owner")) is DerivedNativeOwner else {})
    output = Path(context["output"])
    (output / "wrapper-events").mkdir()
    (output / "vpk-temp").mkdir()
    config = output / "wrapper-context.json"
    with config.open("x", encoding="utf-8") as stream:
        json.dump({key: value for key, value in context.items()
                   if key not in ("plan_value", "_invocation", "_owner")}, stream)
    config_sha = gate._sha256(config)
    invocation(context).config_sha = config_sha
    template = (
        f"{safe_command_path(sys.executable)} -I -B {safe_command_path(ROOT / MODULE)} "
        f"--context {safe_command_path(config)} --context-sha256 {config_sha} --target {{{{file}}}}"
    )
    return ["--signTemplate", template, "--signExclude", SIGN_EXCLUDE, "--signParallel", "1"], {
        "VELOPACK_TEMP": str(output / "vpk-temp"), **derived_temp
    }


def read_context(path, sha256):
    context = gate._json(Path(path), sha256)
    require(
        set(context) == {"schema", "plan", "payload", "inventory", "version", "output",
                         "invocation", "deadline"}
        and context["schema"] == SCHEMA,
        "CONTEXT",
    )
    require(
        Path(context["output"]).is_absolute() and Path(context["output"]) == Path(path).parent,
        "CONTEXT_PATH",
    )
    context["plan_value"] = load_plan(
        context["plan"]["path"],
        context["plan"]["sha256"],
        Path(context["payload"]),
        context["version"],
        context["inventory"],
    )
    state = _INVOCATIONS.get(context["invocation"])
    if state is not None:
        require(state.config_sha == sha256, "CONTEXT_DRIFT")
        context["_invocation"] = state
        state.check(context)
    else:
        context["_config_sha"] = sha256
    return context


def current_stage(context, role):
    if "owner_policy" in context["plan_value"]:
        stages = (invocation(context).runtime_stages if "_invocation" in context
                  else context.get("_runtime_stages", {}))
        require(role in stages, "LIVE_RESULT_MISSING")
        return stages[role]
    return context["plan_value"]["stages"][role]


def event(context, role):
    path = Path(context["output"]) / "wrapper-events" / (role + ".json")
    require(path.exists(), "PHASE_ORDER")
    accepted = (invocation(context).accepted if "_invocation" in context
                else context.get("_accepted", {}))
    require(role in accepted and gate._sha256(path) == accepted[role], "EVENT_NOT_OBSERVED")
    value = gate._json(path, gate._sha256(path))
    require(
        value["plan_sha256"] == context["plan"]["sha256"]
        and value["invocation"] == context["invocation"]
        and value["role"] == role
        and value["signature_verified"] is True,
        "EVENT_BINDING",
    )
    require(
        value["signed"]
        == content(
            {
                key: current_stage(context, role)["signed"][key]
                for key in ("bytes", "sha256")
            }
        ),
        "EVENT_SIGNATURE",
    )
    return value, gate._sha256(path)


def verify_result(plan, role):
    stage = plan["stages"][role]
    result = gate._json(bound(stage["result"]), stage["result"]["sha256"])
    require(
        set(result)
        == {
            "schema",
            "source",
            "role",
            "unsigned",
            "signed",
            "dependency",
            "cleanup",
            "native_codes",
            "succeeded",
            "release_qualified",
            "promotion_allowed",
        }
        and result["schema"] == "costflow.wrapper_signed_result.v1"
        and result["role"] == role
        and gate._same(result["source"], plan["source"])
        and result["unsigned"] == stage["unsigned"]
        and result["dependency"] == stage["dependency"]
        and result["signed"] == {key: stage["signed"][key] for key in ("bytes", "sha256")}
        and result["succeeded"] is True
        and result["release_qualified"] is False
        and result["promotion_allowed"] is False,
        "RESULT_BINDING",
    )
    require(gate._same(result["cleanup"], CLEANUP), "CLEANUP")
    require(gate._same(result["native_codes"], NATIVE_CODES), "NATIVE_CLEANUP")


def verify_signature(path, role, plan, *, deadline, owned=False, diagnostics=None):
    """Read-only PE/SIP, pinned leaf/root, strict chains and RFC3161 verification."""
    require(sys.platform == "win32", "NATIVE_WINDOWS_REQUIRED")
    from scripts.cloud_velopack_fixture import child_environment
    from scripts.cloud_windows_signature import _cms_payload

    tools = {name: bound(value) for name, value in plan["verification_tools"].items()}
    before = identity(path)
    request = {
        "role": role,
        "file": str(path),
        **before,
        "cms": base64.b64encode(_cms_payload(path)).decode("ascii"),
        "signtool": str(tools["signtool"]),
        "signer": gate.SIGNER,
        "deadline": deadline,
    }
    if role == "full_setup":
        request["version"] = plan["version"]
    with tempfile.TemporaryFile() as incoming, tempfile.TemporaryFile() as outgoing:
        incoming.write(json.dumps(request).encode())
        incoming.seek(0)
        arguments = [
                str(tools["pwsh"]),
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(ROOT / VERIFIER),
            ]
        if owned:
            fd, name = tempfile.mkstemp(prefix="costflow-public-native-request-", suffix=".json")
            temporary = Path(name)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(json.dumps(request).encode())
                code = owned_command(arguments, ROOT, child_environment(os.environ), outgoing,
                                     budget(deadline), diagnostics=diagnostics, stdin_path=temporary)
            finally:
                temporary.unlink()
        else:
            result = subprocess.run(arguments, stdin=incoming, stdout=outgoing, stderr=subprocess.DEVNULL,
                timeout=budget(deadline), check=False, env=child_environment(os.environ))
            code = result.returncode
        require(
            code == 0 and os.fstat(outgoing.fileno()).st_size <= 4096,
            "NATIVE_REJECTED",
        )
        outgoing.seek(0)
        reply = json.load(outgoing)
    budget(deadline)
    require(
        gate._same(
            reply,
            {
                "verified": True,
                "role": role,
                **before,
                "signer_thumbprint": gate.SIGNER["thumbprint"],
            },
        ),
        "NATIVE_REPLY",
    )
    require(identity(path) == before, "NATIVE_BYTE_DRIFT")
    for name, descriptor in plan["verification_tools"].items():
        require(bound(descriptor) == tools[name], "VERIFIER_DRIFT")
    return reply


def verify_signed_image(unsigned, signed):
    """Allow only checksum/security-directory edits and one appended signature.

    This conservative byte comparison is not an Authenticode implementation;
    the pinned native verifier still verifies the PE/SIP/CMS/timestamp. No resource,
    section, overlay or embedded package replacement is accepted as 'signing'.
    """
    size = unsigned.stat().st_size
    with unsigned.open("rb") as before, signed.open("rb") as after:
        header = before.read(4096)
        require(len(header) >= 64 and header[:2] == b"MZ", "PE_HEADER")
        pe = struct.unpack_from("<I", header, 60)[0]
        require(64 <= pe <= 3072 and header[pe : pe + 4] == b"PE\0\0", "PE_HEADER")
        optional = pe + 24
        magic = struct.unpack_from("<H", header, optional)[0]
        directories = {0x10B: 96, 0x20B: 112}.get(magic)
        require(directories is not None, "PE_HEADER")
        security, checksum = optional + directories + 32, optional + 64
        require(
            security + 8 <= len(header) and struct.unpack_from("<II", header, security) == (0, 0),
            "UNSIGNED_PE_REQUIRED",
        )
        after.seek(security)
        offset, length = struct.unpack("<II", after.read(8))
        require(
            offset == (size + 7) & ~7
            and 8 < length <= 1048576
            and offset + length == signed.stat().st_size,
            "SIGNATURE_RANGE",
        )
        before.seek(0)
        after.seek(0)
        for start in range(0, size, 1024 * 1024):
            left, right = (
                bytearray(before.read(min(1024 * 1024, size - start))),
                bytearray(after.read(min(1024 * 1024, size - start))),
            )
            for skip, count in ((checksum, 4), (security, 8)):
                lower, upper = max(start, skip), min(start + len(left), skip + count)
                if lower < upper:
                    left[lower - start : upper - start] = right[lower - start : upper - start] = (
                        b"\0" * (upper - lower)
                    )
            require(left == right, "PE_CONTENT_DIFFER")
        require(after.read(offset - size) == b"\0" * (offset - size), "SIGNATURE_PADDING")


def target_role(context, target):
    output = Path(context["output"])
    target = Path(target)
    gate._ordinary(target)
    require(target.is_absolute() and ".." not in target.parts, "PATH")
    relative = target.relative_to(output / "vpk-temp").parts
    require(bool(relative), "VPK_PATH")
    require(re.fullmatch(r"temp\.[1-9][0-9]{0,2}", relative[0]) is not None, "VPK_PATH")
    role = "stub" if relative[1:] == ("PreprocessPackDirWin", STUB) else "setup"
    require(role == "stub" or relative[1:] == (SETUP,), "TARGET_SCOPE")
    return role, relative[0]


def stage_input(context, target, expected_role):
    role, vpk_root = target_role(context, target)
    require(role == expected_role, "TARGET_SCOPE")
    declared = context["plan_value"]["stages"][role]["unsigned"]
    require(declared is None or identity(target) == declared, "UNSIGNED_DRIFT")
    dependency = context["plan_value"]["stages"]["stub"]["dependency"]
    if role == "stub":
        from scripts.cloud_velopack_fixture import LOCK_NAME, validate_lock

        lock = json.loads((ROOT / LOCK_NAME).read_text())
        validate_lock(lock)
        updater = target.parent / "Squirrel.exe"
        require(identity(updater) == lock["members"]["vendor/update.exe"], "UPDATER_DRIFT")
        generated = [
            {"path": name, **identity(target.parent / name)}
            for name in (STUB, "Squirrel.exe", "sq.version")
        ]
        rows = sorted(context["inventory"] + generated, key=lambda row: row["path"])
        gate._inventory(rows, target.parent)
        dependency_sha = context["plan"]["sha256"]
    else:
        previous, dependency_sha = event(context, "stub")
        require(previous["vpk_root"] == vpk_root, "PHASE_ORDER")
        full = target.parent / f"CostFlow-{context['version']}-full.nupkg"
        dependency = identity(full)
        declared = context["plan_value"]["stages"][role]["dependency"]
        require(declared is None or dependency == declared, "PACKAGE_DRIFT")
        package_tree(previous["inventory"], full)
        gate.verify_velopack_setup_bound(target, full)
    return {"dependency": dependency, "dependency_sha256": dependency_sha,
            "rows": rows if role == "stub" else None, "vpk_root": vpk_root,
            "full": full if role == "setup" else None}


def callback(context, target):
    plan, output = context["plan_value"], Path(context["output"])
    target = Path(target)
    role, vpk_root = target_role(context, target)
    state = invocation(context) if "_invocation" in context else None
    if state is None:
        reply = barrier(context, role, "ready", {"config_sha256": context["_config_sha"]})
        context["deadline"], context["_accepted"] = reply["deadline"], reply["accepted"]
        if "owner_policy" in plan:
            context["_runtime_stages"] = reply["runtime_stages"]
    else:
        require(role not in state.accepted, "REPLAY")
        context["deadline"] = state.deadline
    budget(context["deadline"])
    stage = current_stage(context, role)
    require(not (output / "wrapper-events" / (role + ".json")).exists(), "REPLAY")
    require(identity(target) == stage["unsigned"], "UNSIGNED_DRIFT")
    info = stage_input(context, target, role)
    dependency_sha, rows, full = info["dependency_sha256"], info["rows"], info["full"]
    verify_result({**plan, "stages": {role: stage}}, role)
    signed = bound(stage["signed"])
    verify_signed_image(target, signed)
    reply = verify_signature(signed, role, plan, deadline=context["deadline"])
    require(reply.get("verified") is True, "NATIVE_REJECTED")
    # Never publish a success event before native checks and final byte readback.
    require(identity(target) == stage["unsigned"], "UNSIGNED_DRIFT")
    budget(context["deadline"])
    if state:
        state.check(context)
    shutil.copyfile(signed, target)
    require(
        identity(target) == {key: stage["signed"][key] for key in ("bytes", "sha256")},
        "SIGNED_DRIFT",
    )
    require(verify_signature(target, role, plan, deadline=context["deadline"]).get("verified") is True,
            "NATIVE_REJECTED")
    if role == "stub":
        rows = [{**row, **identity(target)} if row["path"] == STUB else row for row in rows]
        gate._inventory(rows, target.parent)
    else:
        require(identity(full) == stage["dependency"], "PACKAGE_DRIFT")
        gate.verify_velopack_setup_bound(target, full)
    result = {
        "role": role,
        "invocation": context["invocation"],
        "plan_sha256": context["plan"]["sha256"],
        "vpk_root": vpk_root,
        "signed": identity(target),
        "dependency_sha256": dependency_sha,
        "signature_verified": True,
    }
    if role == "stub":
        result["inventory"] = rows
    budget(context["deadline"])
    if state:
        state.check(context)
    path = output / "wrapper-events" / (role + ".json")
    write_json(path, result)
    if state:
        state.accepted[role] = gate._sha256(path)
    else:
        barrier(context, role, "done", {"event_sha256": gate._sha256(path)})
    return result


def package_tree(rows, full):
    import zipfile

    from costflow.services.package_content import package_content_digest

    package_content_digest(full)
    with zipfile.ZipFile(full) as archive:
        require(
            all(
                item.file_size <= gate.MAX_JSON
                for item in archive.infolist()
                if not item.is_dir() and not item.filename.startswith("lib/app/")
            ),
            "METADATA_CAP",
        )
        additions = [
            {
                "path": item.filename,
                "bytes": item.file_size,
                "sha256": hashlib.sha256(archive.read(item)).hexdigest(),
            }
            for item in archive.infolist()
            if not item.is_dir() and not item.filename.startswith("lib/app/")
        ]
    return gate.verify_packaged_tree({"files": rows}, full, "full_nupkg", additions)


def finish(context, packages):
    state = invocation(context)
    require(packages == Path(state.output) / "packages", "OUTPUT_BINDING")
    current_plan = load_plan(
        context["plan"]["path"],
        context["plan"]["sha256"],
        Path(context["payload"]),
        context["version"],
        context["inventory"],
    )
    require(gate._same(current_plan, context["plan_value"]), "PLAN_DRIFT")
    stub, stub_sha = event(context, "stub")
    setup, setup_sha = event(context, "setup")
    require(state.completed, "COMMAND_INCOMPLETE")
    require(setup["dependency_sha256"] == stub_sha, "PHASE_ORDER")
    full = packages / f"CostFlow-{context['version']}-full.nupkg"
    require(
        identity(full) == current_stage(context, "setup")["dependency"], "PACKAGE_DRIFT"
    )
    package_tree(stub["inventory"], full)
    gate.verify_packaged_tree(
        {"files": stub["inventory"]}, packages / "CostFlow-win-Portable.zip", "velopack_portable"
    )
    require(identity(packages / SETUP) == setup["signed"], "SETUP_DRIFT")
    gate.verify_velopack_setup_bound(packages / SETUP, full)
    from scripts.cloud_velopack_fixture import feed, signing

    row = signing._json(
        packages / "releases.win.json", signing._sha256(packages / "releases.win.json")
    )
    require(
        isinstance(row.get("Assets"), list)
        and len(row["Assets"]) == 1
        and isinstance(row["Assets"][0], dict)
        and row["Assets"][0].get("PackageId") == "CostFlow",
        "FEED_SCOPE",
    )
    feed._require_matching_row(
        row["Assets"],
        version=context["version"],
        package_type="Full",
        local=feed._local_identity(full),
        expected_name=full.name,
    )
    return {
        "schema": "costflow.wrapper_pack_readback.v1",
        "invocation": state.id,
        "plan_sha256": context["plan"]["sha256"],
        "stub_event_sha256": stub_sha,
        "setup_event_sha256": setup_sha,
        "full": identity(full),
        "setup": setup["signed"],
        "portable": identity(packages / "CostFlow-win-Portable.zip"),
        "feed": identity(packages / "releases.win.json"),
        "signature_import_verified": True,
        "signing_performed": "_owner" in context,
        "release_qualified": False,
        "promotion_allowed": False,
    }


def full_setup_inputs(context, packages, sealed_pack, extracted, ca, install_script):
    """Require finalized signed Setup before independently extracted Inno input proof."""
    current = finish(context, packages)
    require(gate._same(current, sealed_pack), "STALE_PACK_RECEIPT")
    full = packages / f"CostFlow-{context['version']}-full.nupkg"
    reply = gate.verify_inno_payload_bound(extracted, packages / SETUP, ca, install_script, full)
    return {
        "pack_readback": current,
        "inno_payload": reply,
        "full_setup_signature_verified": False,
        "release_qualified": False,
        "promotion_allowed": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True, type=Path)
    parser.add_argument("--context-sha256", required=True)
    parser.add_argument("--target", required=True, type=Path)
    args = parser.parse_args()
    try:
        require(sys.platform == "win32", "NATIVE_WINDOWS_REQUIRED")
        context = read_context(args.context, args.context_sha256)
        callback(context, args.target)
    except Exception as error:
        code = getattr(error, "code", "WRAPPER_CHECKPOINT_REJECTED")
        if not isinstance(code, str) or re.fullmatch(r"[A-Z_]{1,80}", code) is None:
            code = "WRAPPER_CHECKPOINT_REJECTED"
        print(
            json.dumps(
                {"wrapper_checkpoint_passed": False, "release_qualified": False, "code": code}
            )
        )
        return 2
    print('{"wrapper_checkpoint_passed":true,"release_qualified":false}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

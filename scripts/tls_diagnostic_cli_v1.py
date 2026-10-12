"""Fixed versioned TLS request/query entry. Unregistered commands stay disabled."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import stat
import sys
import time
from pathlib import Path


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module

engine = load("costflow_tls_v1_engine", "host_report_git_orchestration.py")
contract = load("costflow_tls_v1_contract", "tls_diagnostic_contract_v1.py")
ACTIVATION = Path("/workspace/.costflow-tls-diagnostic-v1.activation.json")


def plan():
    return {"mode": "tls-diagnostic-v1-plan", "activation_ready": False,
            "command_id": contract.COMMAND, "instance_id": contract.INSTANCE,
            "state_ref": contract.REF, "state_file": contract.STATE_FILE,
            "operation_sha256": contract.OPERATION_SHA256,
            "body_sha256": contract.BODY_HASH, "helper_sha256": contract.HELPER_HASH,
            "inventory_sha256": contract.INVENTORY_HASH,
            "public_certificate_path": str(contract.inventory.TLS_CERTIFICATE),
            "monitor_units": list(contract.inventory.TLS_MONITOR_UNITS),
            "monitor_script_path": str(contract.inventory.TLS_MONITOR_SCRIPT),
            "monitor_expected_schedule": contract.inventory.TLS_MONITOR_EXPECTED_SCHEDULE,
            "credentials_read": False, "network_calls": 0}


def activation():
    contract.registered()  # Before any credential, SDK, state or activation-file access.
    fd = os.open(ACTIVATION, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or not 0 < info.st_size <= 4096):
            raise RuntimeError("TLSActivationRejected")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            value = contract.retained.strict_json(stream.read(4097))
    finally:
        os.close(fd)
    keys = {"schema", "enabled", "source_commit", "source_tree", "operation_sha256",
            "installation_epoch", "anchor_sha", *engine.REFERENCES}
    if (type(value) is not dict or set(value) != keys or value["enabled"] is not True
            or value["schema"] != "costflow.tls_diagnostic_activation.v1"
            or value["operation_sha256"] != contract.OPERATION_SHA256):
        raise RuntimeError("TLSActivationRejected")
    if any(type(value[key]) is not str or re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", value[key]) is None
           for key in engine.REFERENCES):
        raise RuntimeError("TLSActivationRejected")
    for field, length in (("source_commit", 40), ("source_tree", 40), ("installation_epoch", 32), ("anchor_sha", 40)):
        if type(value[field]) is not str or re.fullmatch(r"[0-9a-f]{" + str(length) + "}", value[field]) is None:
            raise RuntimeError("TLSActivationRejected")
    # Retain exact clean source verification, without touching the v2 activation file.
    for args, expected in ((["rev-parse", "HEAD"], value["source_commit"]),
                           (["rev-parse", "HEAD^{tree}"], value["source_tree"]),
                           (["status", "--porcelain=v1", "--untracked-files=all"], "")):
        result = engine.subprocess.run(["git", "-C", str(engine.ROOT), *args],
                                      stdout=engine.subprocess.PIPE, stderr=engine.subprocess.DEVNULL, timeout=3)
        if result.returncode or result.stdout.decode().strip() != expected:
            raise RuntimeError("TLSSourceBindingRejected")
    return value


def execute(mode):
    query_only = mode == "query-known"
    deadline = time.monotonic() + engine.report.PROCESS_SECONDS
    with engine.report.process_deadline(deadline=deadline):
        value = activation()
        store = engine.NativeGit(deadline=deadline, authorized=True, scope=contract.SCOPE)
        store.refresh(fetch=mode == "prepare-cache")
        owner = engine.custody.Custody(store, epoch=value["installation_epoch"], anchor_sha=value["anchor_sha"], scope=contract.SCOPE)
        state = owner.snapshot().record
        if mode == "prepare-cache":
            return {"result": "success", "mode": mode, "remote_written": False,
                    "invoke_enabled": False, "observed_sha": store.head()}
        if (query_only and state["invocation_id"] is None) or (not query_only and state["phase"] not in {"ready", "completed"}):
            raise RuntimeError("TLSRequestUnresolved")
        models = engine.sdk_models()
        clock = engine.KernelClock()
        engine.custody.checked_time(clock.sample(), state["updated_at"])
        secrets = engine.credentials()
        protocol = engine.report.Protocol(binding=contract.REPORT, deadline=deadline)
        client = engine.report.make_client(*secrets, protocol)
        return engine.run_fixed_report(owner, client, models, protocol, clock,
                                       query_only=query_only, secrets=secrets, package=contract.REPORT)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if args in ([], ["--plan"]):
        value = plan()
    elif args in (["--live-report"], ["--query-known"], ["--prepare-cache"]):
        try:
            value = execute(args[0][2:])
        except Exception:
            value = {"result": "error", "activation_ready": False,
                     "error": {"code": "TLSActivationNotReady" if contract.COMMAND is None else "TLSActivationBlocked"}}
    else:
        value = {"result": "error", "error": {"code": "InvalidArguments"}}
    print(json.dumps(value, separators=(",", ":"), ensure_ascii=True, allow_nan=False))
    return int(value.get("result") == "error")


if __name__ == "__main__":
    raise SystemExit(main())

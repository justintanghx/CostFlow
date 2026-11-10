"""Read-only tail observations. No release decision, mutation, or import-time IO."""

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

SOURCE = [
    "36f55ef607eb120d8b7337203f5581efa480f212",
    "261a42fe5cce3d27679cd60ba6aa86eaa31de266",
    "13c4bcdaf5854f31128a7a6eef566bf1dd0186967bf495c707c95e6746c0c6af",
]
REVIEWED = {
    "internal.py": "21c79080b043f9903a34de4e89370097dbb92f7967f83a10b53ac196c82e094f",
    "external.py": "cb3a9dcee367a812737dac31b6c06769e535627805e37a29ac4716456546f109",
    "production_probe.py": "6ba43c852ff4dcc031402cd16ab7091622f08a05f5e3cb7d197aff8f76874ad7",
    "config.json": "8d882d46a882ea7e16fa3d893023525d2570eef7a511c268bfcc02c86e507afa",
}
ENV_KEYS = tuple("COSTFLOW_IMAGE_SOURCE_" + key for key in (
    "COMMIT", "TREE", "ARCHIVE_SHA256"))
PUBLIC_URL = "https://api.costflowx.com/business-api/meta/version"
PUBLIC_PROGRAM = '''import datetime,json,urllib.request
url="https://api.costflowx.com/business-api/meta/version"
with urllib.request.urlopen(url,timeout=10) as response:
 if response.status != 200 or response.geturl() != url:
  raise RuntimeError("Public metadata response refused")
 payload=json.load(response)
 value=payload.get("min_client_version")
 if not isinstance(value,str):
  raise RuntimeError("Public minimum client version missing")
 print(json.dumps({"min_client_version":value,"status":response.status,"tls_verified":True,
  "url":url,"captured_at":datetime.datetime.now(datetime.timezone.utc).isoformat()}))
'''


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _run(argv):
    return subprocess.run(argv, capture_output=True, check=False, timeout=150)


def collect(plan_path, plan_sha256, phase, output, runner=None, clock=None):
    """Injected runners always produce fixture scope, never production evidence."""
    scope = "production" if runner is None else "fixture"
    run = runner or _run
    now = clock or (lambda: datetime.now(timezone.utc).isoformat())
    started = now()
    require(phase in {"before_deploy", "after_deploy", "after_canary"}, "Invalid phase")
    raw = Path(plan_path).read_bytes()
    require(digest(raw) == plan_sha256, "Plan hash mismatch")
    plan = json.loads(raw)
    require(plan.get("source") == SOURCE, "Foreign application source")
    io = plan["io"]
    names = io["managed_names"] + [io["gateway_name"]]
    require(io["scope"] == "production" and len(names) == len(set(names)) == 3,
            "Invalid production services")
    require(all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", n) for n in names),
            "Invalid service name")
    require(io["managed_services"] == ["business_api", "projection_job_executor"],
            "Unreviewed managed service order")
    probes = {role: plan["probes"][role] for role in ("internal", "external")}
    for role, spec in probes.items():
        path = Path(spec["path"])
        require(spec["sha256"] == REVIEWED[role + ".py"], "Unreviewed probe")
        require(digest(path.read_bytes()) == spec["sha256"], "Probe hash mismatch")
        for dependency in ("production_probe.py", "config.json"):
            require(digest((path.parent / dependency).read_bytes()) == REVIEWED[dependency],
                    "Probe dependency hash mismatch")
    output = Path(output).absolute()
    paths = {f"{role}.{stream}": output.with_name(output.name + f".{role}.{stream}")
             for role in probes for stream in ("stdout", "stderr")}
    require(not any(p.exists() or p.is_symlink() for p in [output, *paths.values()]),
            "Output already exists")

    def read(argv):
        result = run(argv)
        require(result.returncode == 0, "Read-only command failed (output withheld)")
        return result.stdout

    def sample():
        sample_started = now()
        daemon = read(["docker", "info", "--format", "{{.ID}}"]).decode().strip()
        require(daemon == io["daemon_id"] and bool(daemon), "Foreign daemon")
        services = {}
        for name in names:
            keys = ENV_KEYS + (("MIN_CLIENT_VERSION",) if name == names[0] else ())
            env = "".join('{{if eq (index (split . "=") 0) "' + key +
                          '"}}{{json .}},{{end}}' for key in keys)
            fmt = ('{"id":{{json .Id}},"image":{{json .Image}},'
                   '"running":{{json .State.Running}},"env":[{{range .Config.Env}}' +
                   env + '{{end}}null]}')
            row = json.loads(read(["docker", "inspect", "--type", "container", "--format", fmt, name]))
            selected = dict(value.split("=", 1) for value in row.pop("env") if value is not None)
            require(set(selected) <= set(keys), "Unexpected environment field")
            require(re.fullmatch(r"[0-9a-f]{64}", row["id"]) and
                    re.fullmatch(r"sha256:[0-9a-f]{64}", row["image"]) and
                    type(row["running"]) is bool, "Invalid service identity")
            source = [selected.get(key) for key in ENV_KEYS]
            require(all(v is None or re.fullmatch(r"[0-9a-f]{%d}" % length, v)
                        for v, length in zip(source, (40, 40, 64))), "Invalid source identity")
            row["source"] = source if all(source) else None
            if name == names[0]:
                row["min_client_version"] = selected.get("MIN_CLIENT_VERSION")
            services[name] = row
        public = json.loads(read([sys.executable, "-I", "-B", "-c", PUBLIC_PROGRAM]))
        require(set(public) == {"min_client_version", "status", "url", "captured_at", "tls_verified"} and
                public["status"] == 200 and public["url"] == PUBLIC_URL and public["tls_verified"] is True and
                re.fullmatch(r"\d+\.\d+\.\d+", public["min_client_version"]),
                "Invalid public version readback")
        return dict(started_at=sample_started, finished_at=now(), daemon_id=daemon,
                    services=services, public_version=public)

    before = sample()
    daemon, services, public = (before[key] for key in ("daemon_id", "services", "public_version"))
    receipt = dict(schema="costflow.release_tail_observation.v1", scope=scope, phase=phase,
                   plan_sha256=plan_sha256, producer_sha256=digest(Path(__file__).read_bytes()),
                   started_at=started, daemon_id=daemon, services=services, probes={},
                   business_api_min_client_version=public["min_client_version"],
                   public_version=public)
    # Exclusive opens reserve every file before executing helpers. Failed attempts
    # retain partial files; retries require a new output name, never overwrite.
    with ExitStack() as stack:
        handles = {key: stack.enter_context(path.open("xb")) for key, path in paths.items()}
        target = stack.enter_context(output.open("x", encoding="utf-8"))
        for role, spec in probes.items():
            require(digest(Path(spec["path"]).read_bytes()) == spec["sha256"], "Probe hash drift")
            probe_started = now()
            result = run([sys.executable, "-I", "-B", spec["path"]])
            observed = dict(script_sha256=spec["sha256"], exit_code=result.returncode,
                            started_at=probe_started, finished_at=now())
            for stream in ("stdout", "stderr"):
                data = getattr(result, stream)
                key = f"{role}.{stream}"
                handles[key].write(data)
                observed[stream] = dict(path=str(paths[key]), bytes=len(data), sha256=digest(data))
            receipt["probes"][role] = observed
        after = sample()
        require(before["daemon_id"] == after["daemon_id"] and
                before["services"] == after["services"], "Service identity changed during observation")
        require({k: v for k, v in before["public_version"].items() if k != "captured_at"} ==
                {k: v for k, v in after["public_version"].items() if k != "captured_at"},
                "Public version changed during observation")
        receipt["services"] = after["services"]
        receipt["public_version"] = after["public_version"]
        receipt["snapshots"] = {"before": before, "after": after}
        receipt["finished_at"] = receipt["captured_at"] = now()
        json.dump(receipt, target, indent=2)
        target.write("\n")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("plan", "plan-sha256", "phase", "output"):
        parser.add_argument("--" + flag, required=True)
    args = parser.parse_args()
    try:
        collect(args.plan, args.plan_sha256, args.phase, args.output)
    except Exception:
        parser.exit(1, "Observation incomplete; existing files preserved. No release decision.\n")


if __name__ == "__main__":
    main()

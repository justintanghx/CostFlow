"""SFH peer binding and read-only Compose comparison for the existing Admin release."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path

SFH_SECRET = "/var/lib/costflow/secrets/sfh-source-identity-read.token"
SFH_VENDOR_SECRET = "/var/lib/costflow/secrets/source-identity-read.token"
SFH_MOUNT = "/run/secrets/costflow-sfh-source-identity-read.token"
SFH_ORIGIN = "https://api.costflowx.com"
# Classic Docker loads the manifest's config hash as its image ID.
SFH_ADMIN_IMAGE = "sha256:8bba84836fae58adb4a44680742ec263034163fb42ab4acdac1c2e712627e63e"
SFH_PRIOR_ADMIN = "sha256:d245a792ec0f750eb7e838eec84a9efafea7102cd2bf5543c624f3f82e6196c0"
SFH_API = "sha256:2fe864851c358ee28c5a9fb799b1671639ec422c180c5659fa9942ff9e98a428"


def sfh_identity_verifier(guard):
    """Provision the reviewed server-local file atomically, returning only its verifier."""
    guard()
    if os.name != "posix" or os.geteuid() != 0:
        raise RuntimeError("The SFH peer file requires the existing privileged target")
    path = Path(SFH_SECRET)
    parent = path.parent
    if parent.resolve(strict=True) != parent:
        raise RuntimeError("Unexpected SFH peer directory identity")
    with os.fdopen(os.open(SFH_VENDOR_SECRET, os.O_RDONLY | os.O_NOFOLLOW), "rb") as previous:
        if not stat.S_ISREG(os.fstat(previous.fileno()).st_mode):
            raise RuntimeError("Unexpected original identity file")
        vendor = previous.read(68).rstrip(b"\r\n")
    if not re.fullmatch(b"[a-f0-9]{64}", vendor):
        raise RuntimeError("Original peer file has an unexpected format")
    directory = os.open(parent, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        parent_stat = os.fstat(directory)
        if parent_stat.st_uid != 0 or parent_stat.st_mode & 0o022:
            raise RuntimeError("Unexpected SFH peer directory permissions")
        if not os.path.lexists(path):
            guard()
            temporary = ".sfh-source-peer-" + uuid.uuid4().hex
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb") as secret_file:
                    secret_file.write(secrets.token_hex(32).encode("ascii"))
                    secret_file.flush()
                    os.fsync(secret_file.fileno())
                os.link(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
                os.fsync(directory)
            finally:
                os.unlink(temporary, dir_fd=directory)
        with os.fdopen(os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory), "rb") as secret_file:
            info = os.fstat(secret_file.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o400):
                raise RuntimeError("Unexpected SFH peer file identity")
            raw = secret_file.read(67)
        if not re.fullmatch(b"[a-f0-9]{64}", raw) or secrets.compare_digest(vendor, raw):
            raise RuntimeError("Invalid or shared SFH peer file")
        guard()
        return hashlib.sha256(raw).hexdigest()
    finally:
        os.close(directory)


def sfh_compose_services(actor_id, verifier, *, api_image):
    """Layer the SFH settings on the original effective Compose files for each service."""
    if (str(uuid.UUID(actor_id)) != actor_id or not re.fullmatch(r"[a-f0-9]{64}", verifier)
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", api_image)):
        raise ValueError("Invalid bound SFH actor, peer verifier or service image")
    env = {"BUSINESS_API_SOURCE_CONTRACT_RUNTIME_ENABLED": "1",
           "BUSINESS_API_SFH_IDENTITY_ACTOR_ID": actor_id,
           "BUSINESS_API_SFH_IDENTITY_READ_URL": SFH_ORIGIN + "/admin-api/internal/source-identities/sfh/current",
           "BUSINESS_API_SFH_IDENTITY_PEER_ORIGIN": SFH_ORIGIN,
           "BUSINESS_API_SFH_IDENTITY_READ_TOKEN_FILE": SFH_MOUNT}
    services = {"business_api": {"image": api_image, "environment": env,
        "volumes": [{"type": "bind", "source": SFH_SECRET, "target": SFH_MOUNT, "read_only": True,
                     "bind": {"create_host_path": False}}]}}
    services["admin_service"] = {"image": SFH_ADMIN_IMAGE,
        "environment": {"SOURCE_IDENTITY_SFH_TOKEN_SHA256": verifier, "SOURCE_IDENTITY_SFH_ACTOR_ID": actor_id}}
    return services


def check_sfh_compose_delta(before, after, service, patch):
    """Compare the full resolved models while permitting only the reviewed SFH fields."""
    expected = copy.deepcopy(before)
    observed = copy.deepcopy(after)
    original = expected["services"][service]
    original["image"] = patch["image"]
    original.setdefault("environment", {}).update(patch["environment"])
    if "volumes" in patch:
        volumes = original.setdefault("volumes", [])
        if any(v["target"] == SFH_MOUNT for v in volumes):
            raise ValueError("An SFH mount already exists in the original Compose chain")
        volumes.extend(copy.deepcopy(patch["volumes"]))
        # Compose omits a false create_host_path in its resolved JSON output.
        # Normalize only this new mount. Existing mounts must match exactly.
        for model in (original, observed["services"][service]):
            for mount in model.get("volumes", []):
                if mount["target"] == SFH_MOUNT and mount.get("bind") in (
                    None, {}, {"create_host_path": False}
                ):
                    mount.pop("bind", None)
            model["volumes"].sort(key=lambda item: item["target"])
    if expected != observed:
        raise ValueError(f"Unexpected resolved Compose change for {service}")


def _model_digest(model):
    return hashlib.sha256(json.dumps(model, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def sfh_compose_preview(bindings, overlay):
    """Read each running service's original ordered file list; return no effective env values."""
    actual = overlay["services"]
    admin_env = actual["admin_service"]["environment"]
    patches = sfh_compose_services(admin_env["SOURCE_IDENTITY_SFH_ACTOR_ID"],
        admin_env["SOURCE_IDENTITY_SFH_TOKEN_SHA256"], api_image=bindings["costflow-business-api"]["image"])
    if overlay != {"services": patches}:
        raise ValueError("Unexpected SFH Compose input")

    def read(args, *, content=None):
        response = subprocess.run(args, input=content, capture_output=True, timeout=90, check=False)
        if response.returncode:
            raise RuntimeError("SFH Compose readback command failed")
        return response.stdout.decode().strip()

    result = {}
    for name, service in (("costflow-admin", "admin_service"), ("costflow-business-api", "business_api")):
        bound = bindings[name]
        files = bound["compose_files"]
        if not files or bound["workdir"] != "/home/ubuntu/supabase/docker" or bound["project"] != "supabase":
            raise ValueError("Unexpected original Compose project")
        for key, value in (("project", bound["project"]), ("service", service),
                           ("project.working_dir", bound["workdir"]), ("project.config_files", ",".join(files))):
            label = '{{index .Config.Labels "com.docker.compose.' + key + '"}}'
            if read(["docker", "inspect", "--format", label, name]) != value:
                raise ValueError("Running service Compose binding changed")
        if read(["docker", "inspect", "--format", "{{.Image}} {{.State.Running}}", name]) != bound["image"] + " true":
            raise ValueError("Running service image or state changed")
        args = ["docker", "compose", "--project-directory", bound["workdir"], "-p", bound["project"]]
        for source in files:
            if not source.startswith("/home/ubuntu/") or ".." in Path(source).parts:
                raise ValueError("Unexpected original Compose file")
            args.extend(["-f", source])
        config = ["config", "--format", "json", service]
        before = json.loads(read([*args, *config]))
        original_image = before["services"][service]["image"]
        if read(["docker", "image", "inspect", "--format", "{{.Id}}", original_image]) != bound["image"]:
            raise ValueError("Original Compose image no longer resolves to the running image")
        patch = patches[service]
        content = json.dumps({"services": {service: patch}}).encode()
        after = json.loads(read([*args, "-f", "-", *config], content=content))
        check_sfh_compose_delta(before, after, service, patch)
        result[service] = {"file_count": len(files), "original_image": bound["image"],
            "candidate_image": patch["image"], "environment_keys": sorted(patch["environment"]),
            "original_model_sha256": _model_digest(before), "candidate_model_sha256": _model_digest(after),
            "new_readonly_mount": SFH_MOUNT if "volumes" in patch else None,
            "rollback_argv": [*args, "up", "-d", "--no-deps", "--no-build", "--pull", "never", service]}
    return result


def _receipt(directory, name, value):
    with (directory / name).open("x", encoding="utf-8") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(value, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    descriptor = os.open(directory, os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _controlled_gateway(owner, root, deadline, check):
    # Use the deployed controller's existing Kong 3.9.1 worker fencing,
    # HTTP/SSE reconciliation, bounded Docker calls, and ingress restoration.
    from image_only_controller import GATEWAY, NAMES, DockerBackend

    class CompanionGateway(DockerBackend):
        def __init__(self):
            self.lock_owner, self.root, self.names = owner, root, NAMES
            self.plan = {"transaction_deadline": deadline}
            self.commands = []
            self.gateway = self.inspect(GATEWAY)
            self.old = {NAMES[0]: self.inspect(NAMES[0])}

        def hook(self, name):
            if name != "internal" or check("internal") is not True:
                raise RuntimeError("Protected service readiness failed")

    return CompanionGateway()


def _service_readback(control, name, expected, files, *, patch=None, allow_stopped=False):
    item = control.inspect(name)
    key = "com.docker.compose.project.config_files"
    if ((not allow_stopped and item["State"]["Running"] is not True) or item["Image"] != expected or
            item["Config"]["Labels"].get(key) != ",".join(files)):
        raise RuntimeError("Service image, state or original Compose chain did not match")
    env = dict(row.split("=", 1) for row in item["Config"].get("Env", []))
    if not patch and (any(value for key, value in env.items() if key.startswith(
            ("SOURCE_IDENTITY_SFH_", "BUSINESS_API_SFH_IDENTITY_")))
            or env.get("BUSINESS_API_SOURCE_CONTRACT_RUNTIME_ENABLED", "0") not in ("", "0")):
        raise RuntimeError("Original service retains an unexpected SFH setting")
    for field, value in (patch or {}).get("environment", {}).items():
        if env.get(field) != value:
            raise RuntimeError("Scheduled-source environment readback failed")
    mounts = [m for m in item["Mounts"] if m["Destination"] == SFH_MOUNT]
    if (patch or {}).get("volumes"):
        if (len(mounts) != 1 or mounts[0]["Type"] != "bind" or mounts[0]["Source"] != SFH_SECRET
                or mounts[0]["RW"] is not False):
            raise RuntimeError("Scheduled-source peer mount readback failed")
    elif mounts:
        raise RuntimeError("Unexpected scheduled-source peer file access")
    return item["Id"]


def sfh_internal_ready(owner, stage, actor_id, deadline):
    """Probe loopback HTTP without a token. The public authenticated check stays with the caller."""
    if str(uuid.UUID(actor_id)) != actor_id:
        raise ValueError("Canonical source actor ID required")
    if stage == "internal":
        checks = [("costflow-admin", "/health", "200"), ("costflow-business-api", "/ready", "200")]
    else:
        service, mode = stage.split(":")
        if mode not in ("enabled", "restored") or service not in ("admin_service", "business_api"):
            raise ValueError("Unknown SFH service readiness step")
        enabled = mode == "enabled"
        if service == "admin_service":
            checks = [("costflow-admin", "/health", "200"),
                      ("costflow-admin", "/internal/source-identities/sfh/current", "401" if enabled else "404")]
        else:
            checks = [("costflow-business-api", "/ready", "200"),
                      ("costflow-business-api", "/api-sources/sfh-contracts/nightly", "401,403" if enabled else "404")]
    snippet = """import http.client,json,sys
path,expected,actor=sys.argv[1:]
h=http.client.HTTPConnection('127.0.0.1',8080,timeout=5)
admin=path=='/internal/source-identities/sfh/current'
h.request('POST' if admin else 'GET',path,json.dumps(dict(user_id=actor,org_id='local',source_id='sfh_contracts')) if admin else None,
          {'Content-Type':'application/json','X-CostFlow-Client-Version':'2.4.29'})
raise SystemExit(0 if str(h.getresponse().status) in expected.split(',') else 1)
"""
    limit = datetime.fromisoformat(deadline.replace("Z", "+00:00"))
    end = time.monotonic() + min(90, (limit - datetime.now(limit.tzinfo)).total_seconds() - 1)
    for name, path, statuses in checks:
        while time.monotonic() < end:
            owner.assert_owned()
            try:
                result = subprocess.run(["docker", "exec", name, "python", "-I", "-c", snippet, path, statuses, actor_id],
                                        capture_output=True, timeout=min(8, max(.1, end-time.monotonic())), check=False)
            except subprocess.TimeoutExpired:
                continue
            if result.returncode == 0:
                break
            time.sleep(.5)
        else:
            return False
    return True


def switch_sfh_companion(owner, *, bindings, actor_id, receipt_directory, deadline, preflight, check,
                         restore_from=None):
    """Switch or restore only Admin/API inside the caller's existing, verified production lock.

    preflight verifies the current gate, backup, image inventory, 093, actor, and slot state.
    check(stage) verifies the service readiness appropriate for that stage. Callers handle
    uncertain Docker outcomes using the original receipt and actual daemon state.
    """
    from image_only_controller import UncertainCommandOutcome
    from single_lock_release import LOCK_PATH, ProductionWriteLock

    if type(owner) is not ProductionWriteLock or owner.path != LOCK_PATH:
        raise ValueError("The deployed production write-lock owner is required")
    owner.assert_owned()
    if preflight() is not True:
        raise ValueError("The coordinator's current SFH release qualification is required")
    if (bindings["costflow-admin"]["image"] != SFH_PRIOR_ADMIN
            or bindings["costflow-business-api"]["image"] != SFH_API
            or bindings["costflow-projection-job-executor"]["image"] != SFH_API):
        raise ValueError("Wrong SFH API/Admin production image baseline")
    limit = datetime.fromisoformat(deadline.replace("Z", "+00:00"))
    if limit.tzinfo is None or limit <= datetime.now(limit.tzinfo):
        raise ValueError("A current qualified release deadline is required")
    root = Path(receipt_directory)
    if root.parent != Path("/home/ubuntu") or not re.fullmatch(r"costflow-2429-sfh-[a-z0-9-]{1,75}", root.name):
        raise ValueError("Unexpected SFH receipt path")
    root.mkdir(mode=0o700, exist_ok=False)
    control = _controlled_gateway(owner, root, deadline, check)
    names = {"admin_service": "costflow-admin", "business_api": "costflow-business-api"}
    source = Path(restore_from) if restore_from else root
    if source.parent != root.parent or not re.fullmatch(r"costflow-2429-sfh-[a-z0-9-]{1,75}", source.name):
        raise ValueError("Unexpected saved SFH activation path")
    if source.resolve(strict=True) != source:
        raise ValueError("SFH receipt path is not the original directory")
    if restore_from:
        saved = json.loads((source / "sfh-switch-input.json").read_text())
        patches, targets = saved["patches"], saved["targets"]
        if saved["bindings"] != bindings or patches != sfh_compose_services(
                actor_id, patches["admin_service"]["environment"]["SOURCE_IDENTITY_SFH_TOKEN_SHA256"], api_image=SFH_API):
            raise ValueError("Original SFH switch and rollback scope differ")
    else:
        verifier = sfh_identity_verifier(owner.assert_owned)
        patches = sfh_compose_services(actor_id, verifier, api_image=SFH_API)
        targets = sfh_compose_preview(bindings, {"services": patches})
        for service, patch in patches.items():
            _receipt(root, service + ".sfh.json", {"services": {service: patch}})
        _receipt(root, "sfh-switch-input.json", {"bindings": bindings, "patches": patches, "targets": targets})
    for image_id in (SFH_API, SFH_ADMIN_IMAGE, SFH_PRIOR_ADMIN):
        if control.run(["docker", "image", "inspect", "--format", "{{.Id}}", image_id]).decode().strip() != image_id:
            raise ValueError("Bound runtime or rollback image is unavailable")
    worker = control.inspect("costflow-projection-job-executor")
    if not worker["State"]["Running"] or worker["Image"] != SFH_API:
        raise ValueError("Original projection job executor is unavailable")

    def expected(service, enabled):
        original = bindings[names[service]]
        files = list(original["compose_files"])
        if enabled:
            files.append(str(source / (service + ".sfh.json")))
        return {"expected": patches[service]["image"] if enabled else original["image"],
                "files": files, "patch": patches[service] if enabled else None}

    def change(service, enabled):
        original = bindings[names[service]]
        model = expected(service, enabled)
        args = ["docker", "compose", "--project-directory", original["workdir"], "-p", original["project"]]
        for file in model["files"]:
            args.extend(["-f", file])
        now = json.loads(control.run([*args, "config", "--format", "json", service]))
        field = "candidate_model_sha256" if enabled else "original_model_sha256"
        if _model_digest(now) != targets[service][field]:
            raise ValueError("Bound Compose model changed before service transition")
        prior = control.inspect(names[service])
        chain = prior["Config"]["Labels"].get("com.docker.compose.project.config_files")
        if prior["Image"] == model["expected"] and chain == ",".join(model["files"]):
            if not prior["State"]["Running"]:
                # A failed stop before replacement still owns the original
                # container. Restart that exact ID without recreating it.
                control.run(["docker", "start", prior["Id"]])
        else:
            stop_error = None
            try:
                control.stop(prior["Id"], 60)
            except UncertainCommandOutcome:
                raise
            except RuntimeError as exc:
                stop_error = exc
            stopped = control.inspect(prior["Id"])["State"]
            _receipt(root, service + ("-enable-" if enabled else "-restore-") + prior["Id"] + ".exit.json", {
                "id": prior["Id"], "image": prior["Image"], "running": stopped["Running"],
                "exit_code": stopped["ExitCode"], "oom_killed": stopped["OOMKilled"]})
            if stop_error or stopped["Running"] or stopped["OOMKilled"] or stopped["ExitCode"] not in (0, 143):
                raise RuntimeError("Original service did not complete a controlled exit") from stop_error
            control.run([*args, "up", "-d", "--no-deps", "--no-build", "--pull", "never", service])
        _service_readback(control, names[service], **model)
        if check(service + (":enabled" if enabled else ":restored")) is not True:
            raise RuntimeError("SFH service did not reach the required readiness")

    # Explicit rollback also permits a reconciled, partially completed activation.
    # Every service must have exactly the original or exactly the reviewed overlay.
    changed = []
    for service in names:
        item = control.inspect(names[service])
        overlay_active = item["Config"]["Labels"].get("com.docker.compose.project.config_files", "").split(",")[-1] == str(
            source / (service + ".sfh.json"))
        if overlay_active and not restore_from:
            raise ValueError("Cannot repeat an existing activation")
        _service_readback(control, names[service], allow_stopped=bool(restore_from), **expected(service, overlay_active))
        if overlay_active or not item["State"]["Running"]:
            changed.append(service)
    _receipt(root, "sfh-switch-intent.json", {"direction": "restore" if restore_from else "forward",
             "source": str(source), "actor_id": actor_id, "worker": worker["Id"]})
    fenced = False
    exposed = False
    try:
        ingress = control.kong_proxy_status(control.gateway, "health")
        drained = False
        if ingress == "200":
            retiring = control.fence_kong()
            frozen = control.run(["docker", "exec", control.gateway["Id"], "sha256sum",
                                  "/usr/local/kong/nginx-kong.conf"]).decode().split()[0]
            _receipt(root, "kong-fenced.json", {"container": control.gateway["Id"], "sha256": frozen})
        elif restore_from and ingress == "503":
            # Never take a second "original" nginx snapshot from a fenced gateway.
            intent = json.loads((source / "kong-drain-intent.json").read_text())
            frozen = json.loads((source / "kong-fenced.json").read_text())
            current = control.run(["docker", "exec", control.gateway["Id"], "sha256sum",
                                   "/usr/local/kong/nginx-kong.conf"]).decode().split()[0]
            if (intent["container"] != control.gateway["Id"] or intent["image"] != control.gateway["Image"]
                    or intent["restore_override"] != "" or not re.fullmatch(r"[0-9a-f]{64}", intent["proxy_sha256"])
                    or frozen != {"container": control.gateway["Id"], "sha256": current}):
                raise ValueError("The existing Kong fence is not the original SFH operation")
            control.kong_proxy_before = (intent["proxy_sha256"] + "  /usr/local/kong/nginx-kong.conf\n").encode()
            control.kong_reload_at = intent["reload_at"]
            control.kong_worker_pids = set(intent["namespace_pids"])
            retiring = {tuple(pair): True for pair in intent["workers"]}
            completed = source / "kong-writes-drained.json"
            if completed.exists():
                drained = json.loads(completed.read_text()) == {"gateway": control.gateway["Id"], "workers": intent["workers"]}
        else:
            raise ValueError("Gateway requires read-only reconciliation before the SFH service switch")
        fenced = True
        if not drained:
            control.finish_kong_requests(retiring)
        _receipt(root, "kong-writes-drained.json", {"gateway": control.gateway["Id"], "workers": sorted(retiring)})
        for service in list(reversed(changed)) if restore_from else list(names):
            if not restore_from:
                changed.append(service)
            change(service, not restore_from)
            _receipt(root, service + ".terminal.json", {"direction": "restore" if restore_from else "forward"})
        # Reopening the gateway may expose ordinary writes.
        if control.inspect("costflow-projection-job-executor")["Id"] != worker["Id"]:
            raise RuntimeError("The external projection executor changed")
        exposed = True
        _receipt(root, "ingress-reopening.json", {"gateway": control.gateway["Id"]})
        control.restore_kong_proxy(control.gateway["Id"])
        if check("external") is not True:
            raise RuntimeError("External SFH readiness remains unverified")
        _receipt(root, "sfh-complete.json", {"direction": "restore" if restore_from else "forward",
                                            "verified": True})
    except UncertainCommandOutcome:
        _receipt(root, "sfh-uncertain.json", {"source": str(source), "daemon_readback_required": True})
        raise
    except BaseException:
        if not exposed and not restore_from:
            if fenced:
                for service in reversed(changed):
                    change(service, False)
            if (root / "kong-drain-intent.json").exists():
                control.restore_kong_proxy(control.gateway["Id"])
        raise


def preview_files(bindings_path, overlay_path):
    try:
        bindings, overlay = (json.loads(path.read_text(encoding="utf-8-sig"))
                             for path in (bindings_path, overlay_path))
        report = sfh_compose_preview(bindings, overlay)
    except (OSError, ValueError, KeyError, RuntimeError, TimeoutError, subprocess.SubprocessError):
        print("SFH Compose preview failed. Check the bound service images, files and effective configurations.")
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Read the bound API and Admin Compose models and their rollback commands.")
    parser.add_argument("--sfh-compose-bindings", required=True, type=Path)
    parser.add_argument("--sfh-compose-overlay", required=True, type=Path)
    args = parser.parse_args()
    raise SystemExit(preview_files(args.sfh_compose_bindings, args.sfh_compose_overlay))

"""Durable ownership for the two disposable Gate sidecars, never the main DB.

Each reservation is written before Docker create; the verified CID is fsynced
before start. An outer supervisor can read these records after a killed pytest.
No credentials, stdin protocol, or container environment are recorded here.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

_INSPECT = (
    '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},'
    '"created":{{json .Created}},"labels":{{json .Config.Labels}},'
    '"auto_remove":{{json .HostConfig.AutoRemove}},'
    '"network_mode":{{json .HostConfig.NetworkMode}},"mounts":{{json .Mounts}},'
    '"read_only":{{json .HostConfig.ReadonlyRootfs}},"cap_drop":{{json .HostConfig.CapDrop}},'
    '"memory":{{json .HostConfig.Memory}},"nano_cpus":{{json .HostConfig.NanoCpus}},'
    '"ports":{{json .HostConfig.PortBindings}},'
    '"running":{{json .State.Running}},"exit_code":{{json .State.ExitCode}},'
    '"oom_killed":{{json .State.OOMKilled}}}'
)


def _source_path(value):
    # Docker Desktop may expose a Windows bind source using its Linux VM path.
    value = value.replace("\\", "/").rstrip("/")
    prefix = "/run/desktop/mnt/host/"
    if value.startswith(prefix) and re.match(r"[a-zA-Z]/", value[len(prefix):]):
        value = value[len(prefix)] + ":" + value[len(prefix) + 1:]
    if re.match(r"[a-zA-Z]:/", value):
        value = value.casefold()
    return value


def _mounts(values):
    return sorted(values, key=lambda value: (value["Type"], value["Destination"], value["Source"]))


class OwnedTestContainer:
    @classmethod
    def from_record(cls, path, *, root, run_id, source_commit, runner=None):
        """Reopen this run's durable reservation without invoking __init__."""
        root, path = Path(root).resolve(), Path(path).resolve()
        if path.name != "ownership.json" or path.parent.parent != root or not re.fullmatch(r"[0-9a-f]{32}", path.parent.name):
            raise ValueError("ownership record must be a direct reservation in this evidence root")
        record = json.loads(path.read_text(encoding="utf-8"))
        purpose = record["purpose"]
        prefix = {"policy": "costflow-test-policy-", "recovery": "costflow-restore-recovery230-"}.get(purpose)
        labels = record["labels"]
        cidfile = path.parent / "container.cid"
        cid = record["container_id"]
        if (
            not re.fullmatch(r"[0-9a-f]{40}", source_commit)
            or not re.fullmatch(r"[A-Za-z0-9-]{1,100}", run_id)
            or record["version"] != 1 or record["disposition"] != "remove-disposable"
            or prefix is None or not record["name"].startswith(prefix)
            or not re.fullmatch(r"[A-Za-z0-9-]+", record["name"])
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", record["image_id"])
            or (cid is not None and not re.fullmatch(r"[0-9a-f]{64}", cid))
            or labels.get("costflow.test.owner") != path.parent.name
            or labels.get("costflow.test.purpose") != purpose
            or labels.get("costflow.test.run_id") != run_id
            or labels.get("costflow.test.source_commit") != source_commit
            or record["source_commit"] != source_commit
            or cidfile.is_symlink() or cidfile.resolve().parent != path.parent
            or Path(record["cidfile"]).resolve() != cidfile.resolve()
        ):
            raise ValueError("ownership record does not belong to this disposable run/source")
        instance = object.__new__(cls)
        instance.runner = runner or subprocess.run
        instance.directory, instance.path, instance.cidfile = path.parent, path, cidfile
        instance.record = record
        return instance

    def __init__(self, *, name, image_id, labels, purpose, directory=None, runner=None):
        prefixes = {"policy": "costflow-test-policy-", "recovery": "costflow-restore-recovery230-"}
        if purpose not in prefixes or not name.startswith(prefixes[purpose]):
            raise ValueError("only disposable policy/recovery test containers are supported")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            raise ValueError("pinned image ID required")
        self.runner = runner or subprocess.run
        token = uuid.uuid4().hex
        run_id = os.environ.get("COSTFLOW_TEST_RUN_ID", token)
        source_commit = os.environ.get("COSTFLOW_TEST_SOURCE_COMMIT")
        if not re.fullmatch(r"[A-Za-z0-9-]{1,100}", run_id) or (
            source_commit is not None and not re.fullmatch(r"[0-9a-f]{40}", source_commit)
        ):
            raise ValueError("invalid optional Gate run/source identity")
        root = directory or os.environ.get("COSTFLOW_TEST_CONTAINER_EVIDENCE_DIR")
        self.directory = Path(root) / token if root else Path(tempfile.mkdtemp(prefix="costflow-test-container-")) / token
        self.directory.mkdir(parents=True, exist_ok=False)
        self.cidfile = self.directory / "container.cid"
        self.path = self.directory / "ownership.json"
        self.record = {
            "version": 1, "purpose": purpose, "disposition": "remove-disposable",
            "name": name, "image_id": image_id,
            "labels": {**labels, "costflow.test.owner": token,
                       "costflow.test.purpose": purpose, "costflow.test.run_id": run_id,
                       **({"costflow.test.source_commit": source_commit} if source_commit else {})},
            "source_commit": source_commit,
            # Linux Docker resolves the original omitted network to bridge.
            # Bind that expected mode before create, never learn it from inspect.
            "network_mode": "bridge",
            "mounts": None, "configuration": None,
            "reserved_at": datetime.now(UTC).isoformat(), "owner_pid": os.getpid(),
            "cidfile": str(self.cidfile), "container_id": None,
            "created": None, "status": "reserved",
        }
        self._save("reserved")

    def _save(self, status):
        self.record["status"] = status
        temporary = self.path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(self.record, stream, sort_keys=True, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.path)

    def _run(self, command, *, timeout=45):
        return self.runner(command, text=True, capture_output=True, timeout=timeout, check=False)

    def _bind_configuration(self, command):
        policy = self.record["purpose"] == "policy"
        config = {"bind_source": None, "volume_targets": [], "read_only": policy,
                  "cap_drop": ["ALL"] if policy else [],
                  "memory": (512 if policy else 768) * 1024**2,
                  "nano_cpus": 1_000_000_000}
        if policy:
            for option, value in (("--network", "bridge"), ("--memory", "512m"), ("--cpus", "1"), ("--cap-drop", "ALL")):
                if command[command.index(option) + 1] != value:
                    raise ValueError("policy container configuration changed")
            if "--read-only" not in command or "--mount" in command:
                raise ValueError("policy requires read-only root and no user mounts")
        else:
            for option, value in (("--memory", "768m"), ("--cpus", "1")):
                occurrences = [i for i, token in enumerate(command) if token.split("=", 1)[0] == option]
                if (len(occurrences) != 1 or command[occurrences[0]] != option
                    or occurrences[0] + 1 >= len(command) or command[occurrences[0] + 1] != value):
                    raise ValueError("recovery test container resource limits changed")
            mount = dict(part.split("=", 1) if "=" in part else (part, "")
                         for part in command[command.index("--mount") + 1].split(","))
            if mount.keys() != {"type", "source", "target", "readonly"} or mount["type"] != "bind" or mount["target"] != "/restore/input.dump":
                raise ValueError("original readonly synthetic seed mount required")
            config["bind_source"] = _source_path(mount["source"])
            if command[command.index("--publish") + 1] != "127.0.0.1::5432":
                raise ValueError("original loopback ephemeral publication required")
            result = self._run(["docker", "image", "inspect", "--format", "{{json .Config.Volumes}}", self.record["image_id"]])
            if result.returncode:
                raise RuntimeError("pinned recovery image volume declaration unavailable")
            volumes = json.loads(result.stdout) or {}
            if not isinstance(volumes, dict) or any(not key.startswith("/") for key in volumes):
                raise RuntimeError("invalid pinned image volume declaration")
            config["volume_targets"] = sorted(volumes)
        self.record["configuration"] = config
        self._save("reserved")

    def _configuration_matches(self, actual):
        config = self.record["configuration"]
        if config is None:
            return False
        if any(actual[key] != config[key] for key in ("read_only", "memory", "nano_cpus")):
            return False
        if sorted(actual["cap_drop"] or []) != config["cap_drop"]:
            return False
        ports = actual["ports"] or {}
        if self.record["purpose"] == "policy":
            return not actual["mounts"] and not ports
        if set(ports) != {"5432/tcp"} or len(ports["5432/tcp"]) != 1:
            return False
        port = ports["5432/tcp"][0]
        if port["HostIp"] != "127.0.0.1" or (port["HostPort"] and not (port["HostPort"].isdigit() and 0 < int(port["HostPort"]) < 65536)):
            return False
        binds = [mount for mount in actual["mounts"] if mount["Type"] == "bind"]
        volumes = [mount for mount in actual["mounts"] if mount["Type"] == "volume"]
        return (
            len(binds) == 1 and binds[0]["Destination"] == "/restore/input.dump"
            and binds[0]["RW"] is False
            and _source_path(binds[0]["Source"]) == config["bind_source"]
            and sorted(mount["Destination"] for mount in volumes) == config["volume_targets"]
            and all(mount["RW"] is True and re.fullmatch(r"[0-9a-f]{64}", mount.get("Name", "")) for mount in volumes)
            and len(actual["mounts"]) == len(binds) + len(volumes)
        )

    def _inspect(self, target):
        result = self._run(["docker", "inspect", "--format", _INSPECT, target])
        if result.returncode:
            # Permission/daemon/transport failures are NOT evidence of absence.
            message = (result.stderr or "").removesuffix("\n").removesuffix("\r")
            if (result.returncode == 1 and not (result.stdout or "").strip()
                and re.fullmatch(r"(?i:Error: No such (?:object|container): )" + re.escape(target), message)):
                return None
            raise RuntimeError("owned container inspect failed; outcome unknown")
        actual = json.loads(result.stdout)
        actual["mounts"] = _mounts(actual["mounts"])
        expected = self.record
        cid = actual["id"]
        if (
            not re.fullmatch(r"[0-9a-f]{64}", cid)
            or (expected["container_id"] is not None and cid != expected["container_id"])
            or actual["name"] != "/" + expected["name"]
            or actual["image"] != expected["image_id"]
            or any((actual["labels"] or {}).get(key) != value for key, value in expected["labels"].items())
            or actual["auto_remove"] is not False
            or actual["network_mode"] != expected["network_mode"]
            or not self._configuration_matches(actual)
            or (expected["mounts"] is not None and actual["mounts"] != expected["mounts"])
            or (expected["created"] is not None and actual["created"] != expected["created"])
            or datetime.fromisoformat(actual["created"]) < datetime.fromisoformat(expected["reserved_at"])
        ):
            raise RuntimeError("owned container identity mismatch; no mutation permitted")
        return actual

    def _reconcile(self):
        candidate = self.record["container_id"]
        if self.cidfile.exists():
            value = self.cidfile.read_text(encoding="utf-8").strip()
            complete = re.fullmatch(r"[0-9a-f]{64}", value) is not None
            if candidate and complete and candidate != value:
                raise RuntimeError("owned cidfile mismatch; no mutation permitted")
            # A killed create can leave an empty/partial cidfile. With no CID
            # yet registered, only the reserved name plus all ownership facts
            # may recover it; a malformed value is never used as a Docker ID.
            candidate = value if complete else candidate
            self.record["cidfile_complete"] = complete
        actual = self._inspect(candidate or self.record["name"])
        if actual is not None:
            self.record.update(container_id=actual["id"], created=actual["created"], mounts=actual["mounts"])
            self._save(self.record["status"])
        return actual

    def create(self, command):
        if command[:2] != ["docker", "create"] or "--rm" in command:
            raise ValueError("create without AutoRemove required")
        if command[command.index("--name") + 1] != self.record["name"]:
            raise ValueError("reserved name required")
        if self.record["status"] != "reserved" or self.cidfile.exists():
            raise RuntimeError("creation already attempted; reconcile, never retry")
        self._bind_configuration(command)
        additions = ["--cidfile", str(self.cidfile)]
        for key, value in self.record["labels"].items():
            additions += ["--label", f"{key}={value}"]
        self._save("creating")
        try:
            result = self._run(command[:2] + additions + command[2:])
            actual = self._reconcile()
            if result.returncode or actual is None or result.stdout.strip() != actual["id"]:
                raise RuntimeError("owned container create failed; no start attempted")
            if not self.cidfile.exists() or self.cidfile.read_text(encoding="utf-8").strip() != actual["id"] or actual["running"]:
                raise RuntimeError("owned create did not produce a stopped, registered container")
            self._save("created")
            return actual["id"]
        except BaseException as error:
            # A timeout may have created the container. Resolve only this
            # reservation, without retrying create or attaching another target.
            try:
                self._reconcile()
                self._save("create_failed")
            except Exception as reconcile_error:
                error.add_note(f"Creation reconciliation failed: {type(reconcile_error).__name__}")
            raise

    def start_attached(self):
        if self.record["status"] != "created":
            raise RuntimeError("only a successful, unstarted creation may start")
        actual = self._reconcile()
        if actual is None or actual["running"]:
            raise RuntimeError("owned stopped container required before start")
        self._save("starting")
        return subprocess.Popen(
            ["docker", "start", "--attach", "--interactive", actual["id"]],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )

    def recovery_runner(self, command, **kwargs):
        """Preserve restore options; bound and split its run in tests only."""
        if command[:3] != ["docker", "run", "--detach"]:
            return self.runner(command, **kwargs)
        options = command[3:]
        if not any(token.split("=", 1)[0] in {"--memory", "--cpus"} for token in options):
            options = ["--memory", "768m", "--cpus", "1", *options]
        cid = self.create(["docker", "create", *options])
        self._save("starting")
        started = self._run(["docker", "start", cid])
        if started.returncode:
            raise RuntimeError("owned recovery container start failed")
        return subprocess.CompletedProcess(command, 0, cid + "\n", "")

    def cleanup(self, process=None):
        errors = []
        if process is not None:
            try:
                if process.stdin:
                    process.stdin.close()
                if process.poll() is None:
                    process.wait(timeout=30)
            except (subprocess.TimeoutExpired, BrokenPipeError):
                pass  # Fall through to verified Docker termination, not CLI guessing.
            except Exception as error:
                errors.append(error)
        try:
            actual = self._reconcile()
            if actual is None:
                self._save("absent")
            else:
                if actual["running"]:
                    self._save("stopping")
                    try:
                        self._run(["docker", "stop", "--time", "10", actual["id"]], timeout=30)
                    except subprocess.TimeoutExpired:
                        pass  # Read back the same identity before deciding outcome.
                    actual = self._inspect(actual["id"])
                    if actual is None or actual["running"]:
                        raise RuntimeError("owned container stop not confirmed; final state retained")
                self.record["terminal_state"] = {key: actual[key] for key in ("running", "exit_code", "oom_killed")}
                self._save("removing")
                result = self._run(["docker", "rm", "--force", actual["id"]])
                if result.returncode or self._inspect(actual["id"]) is not None:
                    raise RuntimeError("owned container removal not confirmed")
                self._save("removed")
        except Exception as error:
            errors.append(error)
        if process is not None:
            try:
                self.record["cli_exit_code"] = process.wait(timeout=30)
                self._save(self.record["status"])
            except Exception as error:
                errors.append(error)
        if errors:
            raise ExceptionGroup("owned test container cleanup failed", errors)


def cleanup_containers(children, primary_error=None):
    """One child's failure must not skip another; preserve the original test error."""
    errors = []
    for container, process in children:
        try:
            container.cleanup(process)
        except Exception as error:
            errors.append(error)
    if errors:
        if primary_error is not None:
            for error in errors:
                primary_error.add_note(f"Owned container cleanup also failed: {error}")
        else:
            raise ExceptionGroup("test sidecar cleanup failed", errors)


def cleanup_recorded_containers(root, *, run_id, source_commit, runner=None):
    """Supervisor entry: only this root's records, never Docker inventory/diffs."""
    root = Path(root).resolve(strict=True)
    errors, results = [], []
    # glob suppresses directory-scanning OSError on supported Python versions.
    # An unreadable reservation must report incomplete cleanup, not disappear.
    for directory in sorted(root.iterdir()):
        try:
            container = OwnedTestContainer.from_record(
                directory / "ownership.json", root=root, run_id=run_id,
                source_commit=source_commit, runner=runner,
            )
            container.cleanup()
            results.append({"container_id": container.record["container_id"], "status": container.record["status"]})
        except Exception as error:
            errors.append(error)
    if errors:
        raise ExceptionGroup("recorded test sidecar cleanup incomplete", errors)
    return results

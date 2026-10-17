"""Mock Docker/decoder contracts only; no PG, real dump, pull, or qualification."""
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from scripts import cloud_backend_fixture as public
from scripts import cloud_disk_restore as cloud
from scripts import phase7s_pytest_lanes as lanes
from scripts import phase9_local_dump_restore as retained
from scripts import real_auth_stack as stack
from scripts.real_auth_rehearsal import RehearsalBlocked
from scripts.real_auth_stack import LABEL, OwnedStack

GIB = 1024**3
MIB = 1024**2
PG_IMAGE_ID = cloud.PG_CONFIG_DIGEST
PROBE_IMAGE_ID = "sha256:" + cloud.IMAGE_RECORDS["probe"][3][1]
STARTUP = list(cloud.IMAGE_STARTUP)
PAYLOAD = b"PGDMP-unit-data-not-an-archive"
ORIGINAL_DECODE = cloud.CloudDockerRun.decode
ORIGINAL_PUBLIC_ROUNDTRIP = public._FixedFixtureRun._roundtrip_public_dump
ORIGINAL_PUBLIC_OBSERVER = cloud._StartupObserver
UNIT_POPEN = subprocess.Popen


@pytest.fixture
def packet():
    resource = dict(schema="costflow.single_db_resource_request.v1", metadata_sha256="c" * 64,
        source_bytes=8, source_present_on_target=True, observed_at=datetime.now(UTC).isoformat(),
        memory_available_bytes=16 * GIB, root_available_bytes=None, swap_free_bytes=0, swap_free_floor_bytes=0,
        production_memory_reserve_bytes=4 * GIB, production_root_reserve_bytes=4 * GIB,
        helper_memory_reserve_bytes=5 * GIB, maximum_decoded_bytes=5 * GIB, decoded_bytes=len(PAYLOAD),
        postgres_memory_mib=2048, pgdata_tmpfs_mib=0, heap_bytes=None, wal_bytes=None,
        index_bytes=None, temp_bytes=None, resource_profile="cloud_disk_v1",
        cloud_disk=dict(volume_binding_reference="unit-only-volume-observation", volume_available_bytes=32028762112,
            memory_limit_bytes=16 * GIB, memory_current_bytes=64 * MIB, pgdata_budget_bytes=12 * GIB,
            wal_budget_bytes=2 * GIB, temp_budget_bytes=2 * GIB, image_peak_budget_bytes=8 * GIB,
            log_budget_bytes=64 * MIB, disk_enforcement="reserve_watch_only", source_sizes=None))
    # Synthetic evidence declarations for code tests only, never actual host
    # observations or private restore qualification. Selected limits stay fixed.
    observation = dict(observed_at=resource["observed_at"], available_bytes=32 * GIB, reserve_bytes=4 * GIB)
    methods = dict(maximum_decoded_bytes="bounded_decode_cap", pgdata_budget_bytes="restore_peak_envelope",
                   image_peak_budget_bytes="additional_image_storage_envelope", log_budget_bytes="bounded_log_envelope",
                   helper_memory_reserve_bytes="concurrent_process_envelope",
                   production_memory_reserve_bytes="owner_selected_reserve", production_root_reserve_bytes="owner_selected_reserve")
    resource["cloud_disk"]["capacity"] = dict(schema="costflow.cloud_disk_capacity.v2",
        placements=dict(source_input="unit-controller-fs", controller_scratch="unit-controller-fs",
                        docker_data="unit-docker-fs", docker_images="unit-docker-fs"),
        filesystems={identity: dict(observation, binding_reference="unit-only-" + identity,
                                   windows_host_id=host, backing_reference="unit-only-backing-" + identity)
                     for identity, host in (("unit-controller-fs", "unit-host-D"), ("unit-docker-fs", "unit-host-C"))},
        windows_hosts={identity: dict(observation, binding_reference="unit-only-" + identity)
                       for identity in ("unit-host-C", "unit-host-D")},
        budget_basis={key: dict(selected_bytes=resource.get(key, resource["cloud_disk"].get(key)),
                               reference="unit-only-budget-" + key, evidence_sha256="a" * 64,
                               source_metadata_sha256=resource["metadata_sha256"], method=method)
                      for key, method in methods.items()},
        phase_memory={name: dict(controller_bytes=256 * MIB, client_bytes=2 * GIB, concurrent_clients=2,
                                 probe_bytes=64 * MIB, other_helper_bytes=256 * MIB,
                                 postgres_bytes=2 * GIB if name == "restore_one_db_and_read_only_oracles" else 0,
                                 reference="unit-only-phase-memory", evidence_sha256="b" * 64)
                      for name in ("retrieve_if_separately_authorized", "decode_existing_private_source",
                                   "restore_one_db_and_read_only_oracles")})
    return dict(schema="costflow.cloud_disk_restore_request.v2", resource=resource,
                source_sha256="d" * 64, decoded_sha256=hashlib.sha256(PAYLOAD).hexdigest(),
                decoder_sha256="e" * 64, image_id=PG_IMAGE_ID, probe_image_id=PROBE_IMAGE_ID,
                image_startup_sha256=retained._diagnostic_startup_digest(STARTUP),
                runtime_startup_sha256=cloud._runtime_identity()["startup_sha256"])


def admission(packet):
    return dict(schema="costflow.cloud_disk_restore_admission.v2", request_sha256=cloud.fingerprint(packet),
                apply_authorized=True, observed_at=datetime.now(UTC).isoformat(),
                authorization_reference="unit-simulation-not-real-authorization",
                evidence_reference="unit-simulation-not-real-evidence", **dict.fromkeys(cloud.QUALIFICATIONS, True))


class _DockerModel:
    def __init__(self, failure=None):
        self.failure = failure
        self.calls, self.containers, self.volumes = [], {}, {}
        self.available, self.inodes, self.used, self.count = 29 * GIB, 200000, 0, 0
        self.sequence = 0

    @staticmethod
    def flags(args, name):
        return [args[i + 1] for i, v in enumerate(args) if v == name]

    def result(self, argv, stdout="", code=0, stderr=""):
        return subprocess.CompletedProcess(argv, code, stdout, stderr)

    def container(self, target):
        return next((x for x in self.containers.values() if x["Id"] == target or x["Name"] == "/" + target), None)

    def __call__(self, argv, **kwargs):
        assert argv[:2] == ["docker", "--config"]
        assert Path(argv[2], "config.json").read_bytes() == b"{}\n"
        assert argv[3:5] == ["--host", "unix:///var/run/docker.sock"]
        args = argv[5:]
        self.calls.append(args)
        assert args[0] not in {"pull", "login", "build", "system", "network"}
        if args[:2] == ["image", "inspect"]:
            image = args[-1]
            image_id = PROBE_IMAGE_ID if image == cloud.PROBE_IMAGE else PG_IMAGE_ID
            value = {"{{.Id}}": image_id, "{{json .RepoDigests}}": json.dumps([image]),
                     "{{json .Config}}": json.dumps({"Entrypoint": STARTUP[:1], "Cmd": STARTUP[1:]})}[args[3]]
            return self.result(argv, value)
        if args[:2] == ["volume", "inspect"]:
            value = self.volumes.get(args[-1])
            return self.result(argv, json.dumps([value])) if value else self.result(argv, code=1, stderr="Error: No such volume: " + args[-1])
        if args[:2] == ["volume", "create"]:
            name = args[-1]
            labels = dict(x.split("=", 1) for x in self.flags(args, "--label"))
            self.volumes[name] = dict(Name=name, Labels=labels, Driver="local", Scope="local",
                                      Options=None, CreatedAt=datetime.now(UTC).isoformat())
            if self.failure == "old_volume_creation":
                self.volumes[name]["CreatedAt"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
                raise subprocess.TimeoutExpired(argv, 1)
            if self.failure in ("volume_create", "volume_create_unknown_labels"):
                if self.failure == "volume_create_unknown_labels":
                    self.volumes[name]["Labels"][LABEL] = "someone-else"
                raise subprocess.TimeoutExpired(argv, 1)
            return self.result(argv, name)
        if args[:2] == ["volume", "rm"]:
            name = args[-1]
            if self.failure == "volume_remove" or any(m.get("Name") == name for c in self.containers.values() for m in c["Mounts"]):
                return self.result(argv, code=1, stderr="unit-volume-removal-refused")
            del self.volumes[name]
            return self.result(argv, name)
        if args[:2] == ["container", "inspect"] or args[0] == "inspect":
            info = self.container(args[-1])
            if not info:
                return self.result(argv, code=1, stderr="Error: No such container: " + args[-1])
            return self.result(argv, json.dumps([info]) if args[0] == "container" else json.dumps(info))
        if args[0] == "create":
            name = self.flags(args, "--name")[0]
            pg = name.endswith("-pg")
            image = retained.SUPABASE_DIAGNOSTIC_IMAGE if pg else cloud.PROBE_IMAGE
            image_id = PG_IMAGE_ID if pg else PROBE_IMAGE_ID
            self.sequence += 1
            cid = f"{self.sequence:064x}"
            labels = dict(x.split("=", 1) for x in self.flags(args, "--label"))
            if self.failure == "wrong_container_label":
                labels[LABEL] = "someone-else"
            mounts = []
            for raw in self.flags(args, "--mount"):
                items = raw.split(",")
                values = dict(v.split("=", 1) for v in items if "=" in v)
                mounts.append(dict(Type=values["type"], Source=values["source"], Name=values["source"] if values["type"] == "volume" else "",
                                   Destination=values["target"], RW="readonly" not in items))
            host = dict(NetworkMode="none", ReadonlyRootfs=True, Privileged=False,
                        Memory=int(self.flags(args, "--memory")[0]), MemorySwap=int(self.flags(args, "--memory-swap")[0]),
                        NanoCpus=int(float(self.flags(args, "--cpus")[0]) * 1e9), PidsLimit=int(self.flags(args, "--pids-limit")[0]),
                        CapDrop=["ALL"], CapAdd=None, SecurityOpt=["no-new-privileges:true"],
                        PidMode="", IpcMode="private", UTSMode="", UsernsMode="",
                        CgroupnsMode="private", RestartPolicy={"Name": "no"},
                        Tmpfs=dict(v.split(":", 1) for v in self.flags(args, "--tmpfs")), LogConfig={"Type": "none"})
            config = dict(User="105:106", Labels=labels, Entrypoint=self.flags(args, "--entrypoint"),
                          Cmd=args[args.index(image) + 1:], Env=["PGDATA=/var/lib/postgresql/data"] if pg else [])
            if self.failure == "wrong_expiry":
                config["Cmd"] = ["unit-unbounded"]
            self.containers[name] = dict(Id=cid, Name="/" + name, Image=image_id, Config=config,
                                        HostConfig=host, Mounts=mounts, NetworkSettings={"Ports": {}}, State={"Running": False})
            if self.failure == ("pg_create" if pg else "probe_create"):
                raise subprocess.TimeoutExpired(argv, 1)
            return self.result(argv, cid)
        if args[0] == "start":
            self.container(args[-1])["State"]["Running"] = True
            return self.result(argv, args[-1])
        if args[0] == "rm":
            info = self.container(args[-1])
            assert info and info["Config"]["Labels"].get(LABEL) != "someone-else"
            if self.failure == "container_remove":
                return self.result(argv, code=1, stderr="unit-removal-failed")
            del self.containers[info["Name"].lstrip("/")]
            return self.result(argv, args[-1])
        if args[0] == "exec" and args[2:4] == ["sh", "-c"]:
            assert args[4] == cloud.VOLUME_PROBE
            if self.failure == "disk":
                self.available = 4 * GIB - 1024
            if self.failure == "inode":
                self.inodes = cloud.INODE_RESERVE - 1
            return self.result(argv, f"overlay 99999999 0 {self.available // 1024} 0% /\n"
                               f"overlay 99999999 0 {self.inodes} 0% /\n{self.used // 1024} /work\n{self.count}\n")
        if args[0] == "exec":
            cid = args[2] if args[1] == "--interactive" else args[1]
            if "pg_restore" in args:
                assert args[:3] == ["exec", "--interactive", cid]
                assert "/restore/input.dump" not in args and not any(m["Type"] == "bind" for m in self.container(cid)["Mounts"])
                stream = kwargs["stdin"]
                info = os.fstat(stream)
                assert info.st_uid == os.geteuid() and info.st_mode & 0o777 == 0o600
                assert self.container(cid)["Config"]["User"] == "105:106"
                self.stdin_payload = os.read(stream, 1024)
                assert self.stdin_payload == PAYLOAD
            if "pg_restore" in args and self.failure == "volume_label_changed":
                next(iter(self.volumes.values()))["Labels"]["com.costflow.restore.request_sha256"] = "f" * 64
            if "pg_restore" in args and self.failure == "container_id_changed":
                self.container(cid)["Id"] = "f" * 64
            if "pg_restore" in args and self.failure == "restore_timeout":
                raise subprocess.TimeoutExpired(argv, 1)
            if "pg_restore" in args and self.failure == "restore_failed":
                return self.result(argv, code=1, stderr="unit-restore-failed")
            if "psql" in args:
                return self.result(argv, json.dumps(dict(server_version="15.8", schema_count=4, table_count=7, extension_count=3)))
            return self.result(argv)
        raise AssertionError("Unexpected mocked Docker command: " + repr(args))


@pytest.fixture
def simulation(monkeypatch, tmp_path, packet):
    vault, runs = tmp_path / "inputs", tmp_path / "runs"
    vault.mkdir(mode=0o700)
    runs.mkdir(mode=0o700)
    monkeypatch.setattr(cloud, "INPUT_ROOT", vault)
    monkeypatch.setattr(cloud, "RUN_ROOT", runs)
    monkeypatch.setattr(cloud, "PG_RUN_PARENT", runs)
    proof = admission(packet)
    monkeypatch.setattr(cloud, "ACCEPTED_ADMISSION_SHA256", cloud.fingerprint(proof))
    def forbidden(*args, **kwargs):
        pytest.fail("mock backend attempted a real child process")
    monkeypatch.setattr(retained.subprocess, "Popen", forbidden)
    monkeypatch.setattr(retained, "_default_secret", lambda: "unit-not-production-secret")
    class Observer:
        def __init__(self, run, password):
            assert password == "unit-not-production-secret"
            run.postgres_start_attempted = run.postgres_start_dispatched = True
            run.docker("start", run.pg_id)
            self.record = {"container_id": run.pg_id, "captured_bytes": 0, "excerpt": ""}
            self.error = None
        def finish(self):
            return self.record
    monkeypatch.setattr(cloud, "_StartupObserver", Observer)
    def decoded(run):
        path = run.directory / "decoded.dump"
        run.write_file(path, PAYLOAD)
    monkeypatch.setattr(cloud.CloudDockerRun, "decode", decoded)
    source = vault / cloud.fingerprint(packet)
    source.mkdir(mode=0o700)
    return proof, runs


def test_default_gate_rejects_apply_before_any_file_or_process(monkeypatch, packet):
    monkeypatch.setattr(cloud, "ACCEPTED_ADMISSION_SHA256", None)
    monkeypatch.setattr(cloud, "CloudDockerRun", lambda *a, **k: pytest.fail("side effect before admission"))
    result = cloud.execute(packet, admission(packet), apply=True)
    assert result["error_code"] == "cloud_execution_not_qualified"
    assert not result["execution_performed"] and not result["execution_supported"]
    monkeypatch.setattr(retained, "_diagnostic_record", lambda *a, **k: pytest.fail("file read before admission"))
    out = StringIO()
    assert retained.main(["--cloud-disk-restore", "--request-sha256", "a" * 64, "--apply"], stdout=out) == 2
    assert json.loads(out.getvalue())["ready"] is False


@pytest.mark.parametrize("change", [dict(apply_authorized=False), dict(storage_budget_qualified=False),
    dict(controller_loss_retention_accepted=False), dict(platform_execution_authorization_qualified=False),
    dict(observed_at=(datetime.now(UTC) - timedelta(seconds=301)).isoformat())])
def test_missing_authorization_or_evidence_rejects_before_effects(monkeypatch, packet, change):
    proof = admission(packet)
    proof.update(change)
    monkeypatch.setattr(cloud, "ACCEPTED_ADMISSION_SHA256", cloud.fingerprint(proof))
    monkeypatch.setattr(cloud, "CloudDockerRun", lambda *a, **k: pytest.fail("side effect before admission"))
    assert cloud.execute(packet, proof, apply=True)["status"] == "blocked"


def test_actual_decoded_length_uses_one_five_gib_policy_and_never_grants_execution(packet):
    packet["resource"].update(source_bytes=174770406, decoded_bytes=5000548963)
    limits = cloud.policy(packet)
    assert limits["decode_bytes"] == 5 * GIB and limits["decoded_bytes"] == 5000548963
    assert limits["pgdata_bytes"] == 12 * GIB and limits["swap_bytes"] == 0
    assert limits["cpus"] == 1 and limits["pids"] == 64 and limits["total_seconds"] == 1800
    assert not limits["ready"] and not limits["execution_supported"]


@pytest.mark.parametrize("field", ["pgdata_budget_bytes", "wal_budget_bytes", "image_peak_budget_bytes"])
def test_missing_budget_is_blocked(packet, field):
    packet["resource"]["cloud_disk"][field] = None
    assert cloud.execute(packet)["status"] == "blocked"


@pytest.mark.parametrize("kind,identity,field", [
    ("filesystems", "unit-controller-fs", "available_bytes"),
    ("filesystems", "unit-docker-fs", "windows_host_id"),
    ("windows_hosts", "unit-host-C", "available_bytes"),
])
def test_missing_packet_capacity_domain_is_blocked(packet, kind, identity, field):
    packet["resource"]["cloud_disk"]["capacity"][kind][identity][field] = None
    assert cloud.execute(packet)["status"] == "blocked"


def test_simulated_lifecycle_cleans_exact_owned_ids_and_new_empty_volume(simulation, packet):
    proof, runs = simulation
    docker = FakeDocker()
    result = cloud.execute(packet, proof, apply=True, runner=docker)
    assert result["status"] == "bounded_restore_readback_completed_not_qualified", result
    assert result["cleanup"]["complete"]
    assert not docker.containers and not docker.volumes and not list(runs.iterdir())
    assert not result["ready"] and not result["execution_supported"] and not result["complete_recovery_qualified"]
    assert result["aggregate_disk_hard_quota"] is result["controller_loss_cleanup_guaranteed"] is False
    assert result["soft_disk_budget_overshoot_possible"] is True
    assert docker.stdin_payload == PAYLOAD
    removals = [a[-1] for a in docker.calls if a[0] == "rm"]
    assert len(removals) == 2 and all(retained.CONTAINER_ID_RE.fullmatch(cid) for cid in removals)


@pytest.mark.parametrize("failure", ["disk", "inode", "restore_failed", "restore_timeout", "pg_create", "probe_create", "volume_create"])
def test_failure_and_half_creation_clean_only_verified_owned_resources(simulation, packet, failure):
    proof, runs = simulation
    docker = FakeDocker(failure)
    result = cloud.execute(packet, proof, apply=True, runner=docker)
    assert result["status"] == "blocked"
    assert result["cleanup"]["complete"], result
    assert not docker.containers and not docker.volumes and not list(runs.iterdir())


@pytest.mark.parametrize("failure", ["wrong_container_label", "container_remove", "volume_remove", "old_volume_creation", "volume_create_unknown_labels"])
def test_uncertain_ownership_or_cleanup_failure_is_reported_and_retained(simulation, packet, failure):
    proof, _ = simulation
    docker = FakeDocker(failure)
    result = cloud.execute(packet, proof, apply=True, runner=docker)
    assert result["status"] == "blocked" and not result["cleanup"]["complete"]
    assert result["error_code"] == "cloud_owned_cleanup_unverified"
    assert docker.containers or docker.volumes
    if failure == "wrong_container_label":
        assert not any(c[0] == "rm" for c in docker.calls)


def test_intrinsic_expiry_readback_is_required(simulation, packet):
    proof, _ = simulation
    result = cloud.execute(packet, proof, apply=True, runner=FakeDocker("wrong_expiry"))
    assert result["status"] == "blocked" and not result["execution_performed"]


def test_deadline_and_directory_replacement_stop_work(simulation, packet):
    proof, _ = simulation
    limits = cloud.admit(packet, proof)
    docker = FakeDocker()
    run = cloud.CloudDockerRun(packet, limits, admission=proof, runner=docker, clock=lambda: 100)
    run.deadline = 100
    with pytest.raises(retained.RestoreFailure, match="cloud_deadline_exhausted"):
        run.check_work()
    run.deadline = 1900
    run.config.rename(run.directory / "replaced-config")
    run.config.mkdir(mode=0o700)
    with pytest.raises(retained.RestoreFailure, match="cloud_directory_identity_changed"):
        run.check_paths()
    assert not run.cleanup()["complete"]


def test_legacy_owner_has_no_volume_authority_and_identical_empty_cleanup():
    owner = OwnedStack({}, runner=lambda *a, **k: pytest.fail("legacy empty cleanup accessed Docker"))
    assert owner.cleanup() == {"complete": True, "errors": [], "resources": {"processes": [], "containers": [], "network": None, "ports": []}}
    with pytest.raises(Exception, match="explicit_cloud_scope_required"):
        owner.create_owned_volume()


class FakeProcess:
    pid = 42
    stderr = None
    returncode = 0
    def __init__(self, running=False):
        self.running, self.killed, self.waited = running, False, False
    def poll(self):
        return None if self.running else self.returncode
    def kill(self):
        self.killed, self.running = True, False
    def wait(self, **kwargs):
        self.waited, self.running = True, False
        return self.returncode


def test_retained_capture_timeout_uses_existing_owned_group_cleanup(monkeypatch, tmp_path):
    process, events = FakeProcess(running=True), []
    ticks = iter([0, 2])
    monkeypatch.setattr(retained.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(retained.subprocess, "Popen", lambda *a, **k: process)
    monkeypatch.setattr(lanes, "_lane_process_identity", lambda pid: {"pid": pid, "unit": True})
    def terminate(p, **kwargs):
        assert p is process and p._costflow_spawn_identity["pid"] == 42
        p.kill()
        p.wait()
        return {"cleanup_complete": True}
    monkeypatch.setattr(lanes, "_terminate_lane_process", terminate)
    with pytest.raises(retained.RestoreFailure, match="diagnostic_command_timed_out"):
        retained._diagnostic_run(["unit-no-command"], private_dir=tmp_path, check_capacity=lambda: None,
            timeout=1, env={}, terminate_descendants=True, child_observer=lambda event, p: events.append(event))
    assert process.killed and process.waited and events == ["started", "finished"]


def test_retained_default_capture_preserves_direct_child_behavior(monkeypatch, tmp_path):
    process = FakeProcess()
    monkeypatch.setattr(retained.subprocess, "Popen", lambda *a, **k: process)
    monkeypatch.setattr(lanes, "_terminate_lane_process", lambda *a, **k: pytest.fail("default lane changed"))
    assert retained._diagnostic_run(["unit-no-command"], private_dir=tmp_path, check_capacity=lambda: None,
                                   timeout=1, env={}).returncode == 0
    assert process.waited and not process.killed


def test_decoder_consumes_five_gib_fsize_cap_without_launching_a_binary(monkeypatch, tmp_path):
    import resource
    calls = []
    process = FakeProcess()
    monkeypatch.setattr(resource, "setrlimit", lambda kind, value: calls.append((kind, value)))
    monkeypatch.setattr(retained.os, "nice", lambda value: None)
    def popen(*args, **kwargs):
        kwargs["preexec_fn"]()
        os.write(kwargs["stdout"], PAYLOAD)
        return process
    monkeypatch.setattr(retained.subprocess, "Popen", popen)
    with (tmp_path / "unit-input").open("w+b") as src, (tmp_path / "unit-output").open("w+b") as out:
        retained._bounded_decode(src.fileno(), out.fileno(), binary_fd=src.fileno(), maximum_bytes=5 * GIB,
                                 timeout=1, check_capacity=lambda: None)
    assert (resource.RLIMIT_FSIZE, (5 * GIB, 5 * GIB)) in calls
    assert (resource.RLIMIT_AS, (256 * MIB, 256 * MIB)) in calls
    assert process.waited


def test_failed_group_cleanup_is_never_certified(monkeypatch):
    process, events = FakeProcess(), []
    monkeypatch.setattr(lanes, "_terminate_lane_process", lambda *a, **k: {"cleanup_complete": False})
    with pytest.raises(retained.RestoreFailure, match="process_group_cleanup_unverified"):
        retained._bounded_child_finished(process, lambda e, p: events.append(e), True)
    assert events == ["cleanup_failed"]


def test_runtime_constructor_cannot_bypass_default_admission(monkeypatch, packet):
    limits = cloud.policy(packet)
    monkeypatch.setattr(cloud, "ACCEPTED_ADMISSION_SHA256", None)
    monkeypatch.setattr(cloud, "private_directory", lambda *a: pytest.fail("path before admission"))
    with pytest.raises(retained.RestoreFailure, match="cloud_execution_not_qualified"):
        cloud.CloudDockerRun(packet, limits)


@pytest.mark.parametrize("failure", ["volume_label_changed", "container_id_changed"])
def test_cleanup_rejects_changed_volume_labels_or_verified_container_id(simulation, packet, failure):
    proof, _ = simulation
    docker = FakeDocker(failure)
    result = cloud.execute(packet, proof, apply=True, runner=docker)
    assert result["status"] == "blocked" and not result["cleanup"]["complete"]
    assert docker.volumes
    assert not any(a[0] == "rm" and a[-1] == "f" * 64 for a in docker.calls)
    if failure == "volume_label_changed":
        assert not any(a[:2] == ["volume", "rm"] for a in docker.calls)


def test_unknown_initial_volume_contents_are_preserved(simulation, packet):
    proof, _ = simulation
    docker = FakeDocker()
    docker.count = 1
    result = cloud.execute(packet, proof, apply=True, runner=docker)
    assert not result["execution_performed"] and not result["cleanup"]["complete"]
    assert docker.volumes and not any(a[:2] == ["volume", "rm"] for a in docker.calls)


def test_half_local_setup_removes_only_its_new_private_directory(monkeypatch, simulation, packet):
    proof, runs = simulation
    def failed(*args, **kwargs):
        raise OSError("unit-new-config-write-failure")
    monkeypatch.setattr(cloud.CloudDockerRun, "write_file", failed)
    docker = FakeDocker()
    result = cloud.execute(packet, proof, apply=True, runner=docker)
    assert result["status"] == "blocked" and result["cleanup"]["complete"]
    assert not list(runs.iterdir()) and not docker.calls


def test_existing_operation_is_never_adopted_or_deleted(monkeypatch, simulation, packet):
    proof, runs = simulation
    monkeypatch.setattr(cloud, "uuid4", lambda: SimpleNamespace(hex="1" * 32))
    existing = runs / ("costflow-private-restore-" + "1" * 32)
    existing.mkdir(mode=0o700)
    marker = existing / "user-file"
    marker.write_bytes(b"user-owned-unit-marker")
    result = cloud.execute(packet, proof, apply=True, runner=FakeDocker())
    assert result["status"] == "blocked" and marker.read_bytes() == b"user-owned-unit-marker"


def test_changed_private_config_is_stopped_before_docker(simulation, packet):
    proof, _ = simulation
    docker = FakeDocker()
    run = cloud.CloudDockerRun(packet, cloud.admit(packet, proof), admission=proof, runner=docker)
    (run.config / "config.json").write_bytes(b"unit-changed-private-config")
    with pytest.raises(retained.RestoreFailure, match="cloud_owned_file_content_changed"):
        run.command(["docker", "image", "inspect", cloud.PROBE_IMAGE])
    assert not docker.calls
    assert run.cleanup()["complete"]


@pytest.mark.parametrize("available_gib", [32, 8])
def test_cloud_decode_wires_exact_size_hash_and_five_gib_cap(monkeypatch, simulation, packet, tmp_path, available_gib):
    proof, _ = simulation
    source_bytes, binary_bytes = b"UNIT-ZIP", b"UNIT-DECODER"
    packet["source_sha256"] = hashlib.sha256(source_bytes).hexdigest()
    packet["decoder_sha256"] = hashlib.sha256(binary_bytes).hexdigest()
    proof = admission(packet)
    monkeypatch.setattr(cloud, "ACCEPTED_ADMISSION_SHA256", cloud.fingerprint(proof))
    directory = cloud.INPUT_ROOT / cloud.fingerprint(packet)
    directory.mkdir(mode=0o700)
    (directory / "source.dump.zst").write_bytes(source_bytes)
    (directory / "source.dump.zst").chmod(0o600)
    binary = tmp_path / "unit-decoder-public-binary"
    binary.write_bytes(binary_bytes)
    original_open, original_fstat = os.open, os.fstat
    observed = {}
    def opened(path, flags, *args, **kwargs):
        if str(path) == "/usr/bin/zstd":
            observed["binary_fd"] = original_open(binary, flags, *args, **kwargs)
            return observed["binary_fd"]
        return original_open(path, flags, *args, **kwargs)
    def info(fd):
        if fd == observed.get("binary_fd"):
            return SimpleNamespace(st_mode=0o100555, st_uid=0, st_size=len(binary_bytes))
        return original_fstat(fd)
    def decoded(src, out, **kwargs):
        observed["cap"] = kwargs["maximum_bytes"]
        assert kwargs["terminate_descendants"] is True
        os.write(out, PAYLOAD)
    monkeypatch.setattr(cloud.os, "open", opened)
    monkeypatch.setattr(cloud.os, "fstat", info)
    # Model the declared target, rather than borrowing this runner's /tmp capacity.
    monkeypatch.setattr(cloud.os, "statvfs", lambda path: SimpleNamespace(
        f_bavail=available_gib * GIB // 1024, f_frsize=1024, f_favail=200000))
    monkeypatch.setattr(retained, "_bounded_decode", decoded)
    run = cloud.CloudDockerRun(packet, cloud.admit(packet, proof), admission=proof, runner=FakeDocker())
    if available_gib == 32:
        ORIGINAL_DECODE(run)
        assert observed["cap"] == 5 * GIB and (run.directory / "decoded.dump").read_bytes() == PAYLOAD
    else:
        with pytest.raises(retained.RestoreFailure, match="cloud_private_decode_headroom_insufficient"):
            ORIGINAL_DECODE(run)
        assert "cap" not in observed and not (run.directory / "decoded.dump").exists()
    assert run.cleanup()["complete"]


def test_legacy_decoder_budget_still_rejects_above_four_gib():
    value = dict(schema="costflow.same_host_decode_budget.v1", instance_id=retained.DIAGNOSTIC_INSTANCE,
        accepted_decision_reference="unit-legacy-budget", precheck_sha256="a" * 64,
        source_dump_name="costflow-20261013.dump.zst", source_dump_sha256="b" * 64, source_bytes=8,
        decoder_sha256="c" * 64, maximum_decoded_bytes=4 * GIB, timeout_seconds=180,
        production_memory_reserve_bytes=MIB, helper_memory_reserve_bytes=128 * MIB,
        production_root_reserve_bytes=4 * GIB, additional_root_peak_bytes=4 * GIB + 4 * MIB, swap_free_floor_bytes=0)
    retained._decode_budget_definition(value)
    value["maximum_decoded_bytes"] = 5 * GIB
    with pytest.raises(retained.RestoreFailure):
        retained._decode_budget_definition(value)


def test_private_staging_space_is_checked_without_claiming_daemon_capacity(monkeypatch, simulation, packet):
    proof, _ = simulation
    docker = FakeDocker()
    monkeypatch.setattr(cloud.os, "statvfs", lambda path: SimpleNamespace(f_bavail=1, f_frsize=1024, f_favail=100000))
    result = cloud.execute(packet, proof, apply=True, runner=docker)
    assert result["error_code"] == "cloud_private_space_or_inode_reserve_breached"
    assert not docker.calls and result["cleanup"]["complete"]


def test_plain_reference_text_never_supplies_permission(monkeypatch, packet):
    monkeypatch.setattr(cloud, "ACCEPTED_ADMISSION_SHA256", None)
    for text in ("approved-looking-reference", "prefix192-renamed-reference"):
        proof = admission(packet)
        proof["authorization_reference"] = text
        assert cloud.execute(packet, proof, apply=True)["error_code"] == "cloud_execution_not_qualified"


def test_retained_restore_default_filename_and_opt_in_stdin_are_distinct():
    calls = []
    def runner(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")
    values = dict(runner=runner, container_id="a" * 64, database="unit_db", no_owner=False,
                  no_acl=False, schemas=(), timeout=1)
    retained._restore_dump(**values)
    retained._restore_dump(**values, stdin_archive=True)
    assert calls[0][-1] == "/restore/input.dump" and "--interactive" not in calls[0]
    assert calls[1][:4] == ["docker", "exec", "--interactive", "a" * 64]
    assert "/restore/input.dump" not in calls[1] and calls[1][-1] == "--exit-on-error"


def test_bounded_capture_uses_regular_stdin_fd_without_spooling(monkeypatch, tmp_path):
    source = tmp_path / "unit-private-archive"
    source.write_bytes(PAYLOAD)
    source.chmod(0o600)
    observed = {}
    def popen(argv, **kwargs):
        observed["stdin"] = kwargs["stdin"]
        observed["bytes"] = os.read(kwargs["stdin"], 1024)
        return FakeProcess()
    monkeypatch.setattr(retained.subprocess, "Popen", popen)
    with source.open("rb") as stream:
        retained._diagnostic_run(["unit-not-a-command"], private_dir=tmp_path, check_capacity=lambda: None,
            stdin_fd=stream.fileno(), timeout=1, env={})
        assert observed["stdin"] == stream.fileno() and stream.tell() == len(PAYLOAD)
    assert observed["bytes"] == PAYLOAD and source.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(sys.platform != "linux", reason="Linux ordinary-user rlimit semantics")
def test_real_unprivileged_python_child_can_use_client_as_ceiling():
    # Explicitly authorized native *Python-only* check; no Docker, data, or DB.
    program = '''
import json,os,resource,subprocess,sys
sys.path.insert(0,sys.argv[1])
from scripts import cloud_disk_restore as c
before=resource.getrlimit(resource.RLIMIT_AS)[1]
c.controller_limits()
assert resource.getrlimit(resource.RLIMIT_AS)==(256*c.MIB,before)
body="import json,os,resource; print(json.dumps({'uid':os.geteuid(),'as':resource.getrlimit(resource.RLIMIT_AS),'cpu':resource.getrlimit(resource.RLIMIT_CPU)}))"
child=subprocess.run([sys.executable,'-I','-B','-c',body],capture_output=True,text=True,check=True,timeout=5,preexec_fn=lambda:c.client_limits(5))
facts=json.loads(child.stdout)
resource.setrlimit(resource.RLIMIT_AS,(256*c.MIB,256*c.MIB))
blocked=False
try:
    subprocess.run([sys.executable,'-I','-B','-c','pass'],capture_output=True,timeout=5,preexec_fn=lambda:c.client_limits(5))
except subprocess.SubprocessError:
    blocked=True
print(json.dumps({'parent_hard':before,'child':facts,'old_hard_lowering_fails':blocked}))
'''
    result = subprocess.run([sys.executable, "-I", "-B", "-c", program, str(cloud.retained.ROOT)],
                            capture_output=True, text=True, check=True, timeout=15,
                            env={"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C"})
    facts = json.loads(result.stdout)
    assert facts["child"]["uid"] == os.geteuid() != 0
    assert facts["child"]["as"] == [cloud.CLIENT_AS_BYTES, cloud.CLIENT_AS_BYTES]
    assert facts["child"]["cpu"] == [5, 5] and facts["old_hard_lowering_fails"] is True


def render_json_projection(template, info):
    """Replace the actual json field actions, retaining all literal JSON bytes."""

    def field(match):
        if match[3] is not None:
            parent = info
            if match[2]:
                for key in match[2].split("."):
                    parent = parent[key]
            assert type(parent) is dict
            return json.dumps(parent.get(match[3]))
        value = info
        for key in match[1].split("."):
            value = value[key]
        return json.dumps(value)

    if template == cloud.CONTAINER_FORMAT:
        start, tail = template.split('{{range $i, $m := .Mounts}}', 1)
        _, end = tail.split('{{end}}]', 1)
        mounts = [{k: m.get(k) for k in ("Type", "Name", "RW", "Destination")} for m in info["Mounts"]]
        template = start[:-1] + json.dumps(mounts) + end
    rendered = re.sub(
        r'\{\{json (?:\.([A-Za-z][A-Za-z0-9_.]*)|\(index \.(?:([A-Za-z][A-Za-z0-9_.]*))? "([A-Za-z]+)"\))\}\}',
        field,
        template,
    )
    assert "{{" not in rendered
    return rendered


class PublicDocker(_DockerModel):
    """Fixed fixture simulation only; never a child process or a valid dump."""

    def __init__(self, failure=None, *, store="classic"):
        super().__init__(failure)
        self.store = store

    def image_info(self, kind, *, selected=False):
        definition = cloud._image_definitions()[kind]
        expected = definition["config_digest"] if self.store == "classic" else definition["manifest" if selected else "target"]["digest"]
        value = dict(Id=expected, RepoDigests=[definition["reference"]], Os="linux", Architecture="amd64",
                     RootFS=deepcopy(definition["rootfs"]), Config=deepcopy(definition["config"]))
        if self.store == "containerd":
            value["Descriptor"] = deepcopy(definition["manifest" if selected else "target"])
        if self.failure == "image_volume":
            value["Config"]["Volumes"] = {"/unexpected": {}}
        return value

    def raw_image_info(self, kind, *, selected=False):
        value = self.image_info(kind, selected=selected)
        for key in ("Entrypoint", "Volumes"):
            if value["Config"].get(key) is None:
                del value["Config"][key]
        return value

    def annotate_container(self, value):
        kind = "pg" if value["Name"].endswith("-pg") else "probe"
        definition = cloud._image_definitions()[kind]
        value["Image"] = definition["config_digest"] if self.store == "classic" else definition["target"]["digest"]
        value["Platform"] = "linux"
        value["Config"]["Image"] = definition["reference"]
        value["ImageManifestDescriptor"] = deepcopy(definition["manifest"]) if self.store == "containerd" else None
        value["State"].update(Status="created", ExitCode=0, OOMKilled=False)

    def __call__(self, argv, **kwargs):
        args = argv[5:]
        if args[0] == "info":
            self.calls.append(args)
            return self.result(argv, json.dumps(dict(Driver="overlayfs" if self.store == "containerd" else "overlay2",
                DriverStatus=[["driver-type", "io.containerd.snapshotter.v1"]] if self.store == "containerd" else [],
                OSType="linux", Architecture="x86_64")))
        if args[0] == "version":
            self.calls.append(args)
            return self.result(argv, json.dumps(dict(Client="1.54", Server="1.54")))
        if args[:2] == ["image", "inspect"]:
            self.calls.append(args)
            kind = "pg" if args[-1] == retained.SUPABASE_DIAGNOSTIC_IMAGE else "probe"
            info = self.raw_image_info(kind, selected="--platform" in args)
            return self.result(argv, render_json_projection(args[args.index("--format") + 1], info))
        if args[0] == "exec":
            if args[2:5] == ["sh", "-c", cloud.LAYOUT_PROBE]:
                self.calls.append(args)
                return self.result(argv, "105:106:755\ndirectory\nwritable\nabsent\n")
            if "sha256sum" in args:
                assert args[3:] == ["/etc/postgresql-custom/" + n for n in retained.SUPABASE_IMAGE_DEFAULTS]
                values = [digest + "  " + name for name, digest in zip(args[3:], retained.SUPABASE_IMAGE_DEFAULTS.values(), strict=True)]
                if self.failure == "defaults_changed":
                    values[0] = "0" * 64 + values[0][64:]
                return self.result(argv, "\n".join(values) + "\n")
            if "stat" in args:
                return self.result(argv, "\n".join(["600" if self.failure == "default_mode" else "400"] * len(retained.SUPABASE_IMAGE_DEFAULTS)))
            if "/bin/bash" in args:
                assert args[-1] == public.DUMP_COMMAND
                return self.result(argv, base64.b64encode(PAYLOAD).decode("ascii"))
            if "psql" in args and args[-1] == retained.METADATA_SQL:
                return _DockerModel.__call__(self, argv, **kwargs)
            if "psql" in args:
                assert args[-2] == "--command" and args[-1] in (public.SEED_SQL, public.READBACK_SQL)
                if args[-1] == public.SEED_SQL:
                    assert "cf_micro_seed" in args
                    return self.result(argv)
                assert "cf_micro_restore" in args
                value = deepcopy(public.EXPECTED)
                if self.failure == "extra_row":
                    value["rows"].append([4, "unapproved"])
                if self.failure == "bool_count":
                    value["routines"] = False
                if self.failure == "extra_extension":
                    value["extensions"].append("pg_cron")
                return self.result(argv, json.dumps(value))
        try:
            result = super().__call__(argv, **kwargs)
        except subprocess.TimeoutExpired:
            if args[0] == "create":
                self.annotate_container(self.container(self.flags(args, "--name")[0]))
            raise
        if args[0] == "create":
            value = self.container(result.stdout)
            self.annotate_container(value)
            if self.failure == "bootstrap_changed":
                value["Config"]["Cmd"][-len(cloud.IMAGE_STARTUP) - 2] += "\nfalse"
            if self.failure == "tmpfs_changed":
                del value["HostConfig"]["Tmpfs"]["/etc/postgresql-custom"]
        if args[0] == "start":
            self.container(args[-1])["State"]["Status"] = "running"
        if args[:2] == ["container", "inspect"] and "--format" in args and result.returncode == 0:
            assert args[2:4] == ["--format", cloud.CONTAINER_FORMAT]
            try:
                result.stdout = render_json_projection(cloud.CONTAINER_FORMAT, json.loads(result.stdout)[0])
            except (KeyError, TypeError, AttributeError):
                result = self.result(argv, code=1, stderr="unit-template-error")
        return result


class FakeDocker(PublicDocker):
    """Same fixed backend simulation, entered only through mocked private admission."""


class NonzeroPublicDocker(PublicDocker):
    def __call__(self, argv, **kwargs):
        args = argv[5:]
        if args[:2] == ["volume", "inspect"] and self.failure == "inspect_nonzero":
            self.calls.append(args)
            return self.result(argv, code=1, stderr="UNIT-UNTRUSTED-DOCKER-DETAIL")
        if args[:2] == ["volume", "create"]:
            if self.failure == "volume_create_nonzero":
                self.calls.append(args)
                return self.result(argv, code=1, stderr="UNIT-UNTRUSTED-DOCKER-DETAIL")
            result = super().__call__(argv, **kwargs)
            if self.failure == "volume_create_nonzero_after_creation":
                return self.result(argv, code=1, stderr="UNIT-UNTRUSTED-DOCKER-DETAIL")
            if self.failure == "ownership_rejected":
                self.volumes[args[-1]]["Labels"][LABEL] = "UNIT-UNTRUSTED-OWNER"
            return result
        return super().__call__(argv, **kwargs)


@pytest.fixture
def public_simulation(monkeypatch, tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir(mode=0o700)
    monkeypatch.setattr(public, "PUBLIC_RUN_PARENT", runs)
    monkeypatch.setattr(cloud, "RUN_ROOT", tmp_path / "missing-workspace" / "private-runs")
    monkeypatch.setattr(cloud, "INPUT_ROOT", tmp_path / "must-never-be-read")
    def forbidden(*args, **kwargs):
        pytest.fail("public fixture simulation attempted a child process or private admission")
    monkeypatch.setattr(retained.subprocess, "Popen", forbidden)
    monkeypatch.setattr(cloud, "admit", forbidden)
    monkeypatch.setattr(retained, "_default_secret", lambda: "unit-public-target-only")
    class Observer:
        def __init__(self, run, password):
            assert password == "unit-public-target-only"
            run.postgres_start_attempted = run.postgres_start_dispatched = True
            run.docker("start", run.pg_id)
            self.record = {"container_id": run.pg_id, "captured_bytes": 0, "excerpt": ""}
            self.error = None
        def finish(self):
            return self.record
    monkeypatch.setattr(cloud, "_StartupObserver", Observer)
    def roundtrip(run, raw):
        assert raw == PAYLOAD and len(raw) < public.MAX_BYTES
        run.write_file(run.directory / "decoded.dump", raw)
        return dict(compressed_bytes=20, decoded_bytes=len(raw), decoded_sha256=hashlib.sha256(raw).hexdigest())
    monkeypatch.setattr(public._FixedFixtureRun, "_roundtrip_public_dump", roundtrip)
    assert cloud.ACCEPTED_ADMISSION_SHA256 is None
    return runs


def test_public_plan_has_no_execution_or_private_input_side_effect(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("plan touched a runtime, private path or process")
    monkeypatch.setattr(cloud._CloudOwnedRun, "_init_owned", forbidden)
    monkeypatch.setattr(cloud, "private_directory", forbidden)
    monkeypatch.setattr(retained.subprocess, "Popen", forbidden)
    out = StringIO()
    assert public.entry([], stdout=out, runner=forbidden) == 0
    plan = json.loads(out.getvalue())
    assert plan["maximum_compressed_bytes"] == plan["maximum_decoded_bytes"] == 1024**2
    assert plan["source_scope"] == "compiled_public_fixture_only"
    assert plan["backend_observation_scope"] == "one_new_cluster_two_fresh_databases_one_owned_volume"
    assert not plan["cross_cluster_migration_qualified"] and not plan["pgdata_initialization_fit_qualified"]
    assert plan["pgdata_soft_budget_bytes"] == 256 * MIB
    assert not any(plan[k] for k in ("ready", "execution_supported", "restore_admitted", "backend_qualified", "private_apply_qualified"))
    assert cloud.ACCEPTED_ADMISSION_SHA256 is None


@pytest.mark.parametrize("option", ["--apply", "--request", "--path", "--sql", "--admission-sha256", "--dump"])
def test_public_cli_has_no_private_or_generic_input_options(monkeypatch, option):
    monkeypatch.setattr(cloud, "_bootstrap", lambda: pytest.fail("invalid CLI reached file reads"))
    with pytest.raises(SystemExit) as error:
        public.entry([option, "unapproved-input"], stdout=StringIO())
    assert error.value.code == 2


def test_public_bootstrap_preserves_exact_public_defaults_and_new_identity():
    bootstrap, plan = cloud._bootstrap(), public.preparation()
    assert "pgsodium_root.key" not in bootstrap
    assert bootstrap.endswith('exec "$@"\n') and "umask 077" in bootstrap
    assert hashlib.sha256(bootstrap.encode()).hexdigest() == plan["bootstrap_sha256"]
    assert plan["candidate_startup_sha256"] != retained._diagnostic_startup_digest(cloud.IMAGE_STARTUP)
    for relative, digest in retained.SUPABASE_IMAGE_DEFAULTS.items():
        raw = (retained.ROOT / "deployment/server-reference/vendor/supabase/pg15-image-defaults" / relative).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == digest
        assert base64.b64encode(raw).decode() in bootstrap
        assert "chmod 0400 /etc/postgresql-custom/" + relative in bootstrap
    assert "--mount" not in bootstrap


def test_public_bootstrap_path_resolves_the_pinned_image_entrypoint():
    folder = retained.ROOT / "docs/rehearsal/same-host-recovery-ci-proposal-20261003"
    config_raw = (folder / "linux-amd64.config.json").read_bytes()
    manifest = json.loads((folder / "linux-amd64.manifest.json").read_bytes())
    provenance = json.loads((folder / "public-image-defaults-provenance.json").read_bytes())
    config = json.loads(config_raw)
    assert "sha256:" + hashlib.sha256(config_raw).hexdigest() == cloud.PG_CONFIG_DIGEST == manifest["config"]["digest"]
    assert provenance["image_reference"] == retained.SUPABASE_DIAGNOSTIC_IMAGE
    assert config["config"]["Entrypoint"] + config["config"]["Cmd"] == cloud.IMAGE_STARTUP
    entrypoint = cloud.IMAGE_STARTUP[0]
    record = next(item for item in provenance["files"] if item["filename"] == entrypoint)
    assert record["layer_digest"] == manifest["layers"][record["layer_index"]]["digest"]
    assert record["uncompressed_diff_id"] == config["rootfs"]["diff_ids"][record["layer_index"]]
    script = retained.ROOT / "deployment/server-reference/vendor/supabase/pg15-image-defaults" / entrypoint
    assert hashlib.sha256(script.read_bytes()).hexdigest() == record["sha256"]
    assert record["mode"] == "0755"
    path = next(line.removeprefix("export PATH=") for line in cloud._bootstrap().splitlines()
                if line.startswith("export PATH="))
    # Resolve against the image's bound file inventory, never this host's PATH.
    assert PurePosixPath(record["image_path"]) in [PurePosixPath(directory) / entrypoint for directory in path.split(":")]


def test_public_default_tampering_blocks_before_runtime(monkeypatch):
    monkeypatch.setattr(public.os, "read", lambda *a: b"unapproved-public-default")
    monkeypatch.setattr(cloud._CloudOwnedRun, "_init_owned", lambda *a, **k: pytest.fail("runtime before defaults validation"))
    out = StringIO()
    assert public.entry([], stdout=out) == 2
    assert json.loads(out.getvalue())["status"] == "blocked"


@pytest.mark.parametrize("store", ["classic", "containerd"])
def test_fixed_public_cli_reuses_backend_without_private_admission(public_simulation, store):
    docker, out = PublicDocker(store=store), StringIO()
    assert public.entry(["--run-fixed-public-fixture"], stdout=out, runner=docker) == 0
    result = json.loads(out.getvalue())
    assert result["status"] == "public_fixture_observed_not_qualified" and result["execution_performed"]
    assert not any(result[k] for k in ("backend_qualified", "private_apply_qualified", "complete_recovery_qualified", "application_restore_qualified"))
    assert result["cleanup"]["complete"] and not docker.containers and not docker.volumes
    assert not list(public_simulation.iterdir()) and cloud.ACCEPTED_ADMISSION_SHA256 is None
    pg = next(a for a in docker.calls if a[0] == "create" and docker.flags(a, "--name")[0].endswith("-pg"))
    assert "/etc/postgresql-custom:" + cloud.CUSTOM_TMPFS in docker.flags(pg, "--tmpfs")
    assert not any("type=bind" in a for a in pg)
    assert public._FixedFixtureRun.__mro__[1] is cloud._FixedPGRun
    assert all(row["absent"] for row in result["cleanup"]["resources"]["directories"])
    assert public._FixedFixtureRun.__mro__[1].verify_container is cloud._FixedPGRun.verify_container
    assert result["image_store"] == store
    assert docker.flags(pg, "--platform") == ["linux/amd64"]
    assert public._FixedFixtureRun.command is cloud.CloudDockerRun.command
    assert not hasattr(public._FixedFixtureRun, "decode")


def test_public_output_has_fixed_tmp_parent_without_changing_private_default():
    assert public.PUBLIC_RUN_PARENT == Path("/var/tmp")
    assert cloud.RUN_ROOT == Path("/workspace/CostFlow-Recovery-cloud-runs")


def test_public_task_root_is_new_private_and_removed_after_success(public_simulation):
    class ObserveRoot(PublicDocker):
        def __call__(self, argv, **kwargs):
            root = Path(argv[2]).parents[1]
            assert root.parent == public_simulation
            assert root.name.startswith("costflow-public-fixture-")
            assert root.stat().st_mode & 0o777 == 0o700
            assert root.stat().st_uid == os.geteuid() and not root.is_symlink()
            self.root = root
            return super().__call__(argv, **kwargs)

    docker = ObserveRoot()
    result = public.run_fixed_fixture(runner=docker)
    assert result["cleanup"]["complete"] and not docker.root.exists()
    assert result["cleanup"]["resources"]["directories"] == [
        {"path": str(docker.root), "absent": True}
    ]
    assert not cloud.RUN_ROOT.parent.exists()


@pytest.mark.parametrize("kind", ["directory", "symlink", "file"])
def test_public_task_root_never_adopts_existing_path(
    public_simulation, monkeypatch, tmp_path, kind
):
    monkeypatch.setattr(cloud, "uuid4", lambda: SimpleNamespace(hex="2" * 32))
    target = tmp_path / "existing-owned-directory"
    target.mkdir(mode=0o700)
    marker = target / "keep"
    marker.write_bytes(b"unit-existing-content")
    root = public_simulation / ("costflow-public-fixture-" + "2" * 32)
    if kind == "directory":
        target.rename(root)
        marker = root / "keep"
    elif kind == "symlink":
        root.symlink_to(target, target_is_directory=True)
    else:
        root.write_bytes(b"unit-existing-path")
    docker, out = PublicDocker(), StringIO()
    assert public.entry(["--run-fixed-public-fixture"], stdout=out, runner=docker) == 2
    result = json.loads(out.getvalue())
    assert result["status"] == "blocked" and not result["execution_performed"]
    assert result["cleanup"]["complete"] and not docker.calls
    assert marker.read_bytes() == b"unit-existing-content"
    assert root.is_symlink() if kind == "symlink" else root.exists()


def test_public_partial_setup_removes_only_its_new_task_root(public_simulation, monkeypatch):
    def failed(*args, **kwargs):
        raise OSError("unit-new-config-failure")

    monkeypatch.setattr(public._FixedFixtureRun, "write_file", failed)
    docker = PublicDocker()
    result = public.run_fixed_fixture(runner=docker)
    assert result["status"] == "blocked" and result["cleanup"]["complete"]
    assert not docker.calls and not list(public_simulation.iterdir())


def test_public_root_replacement_blocks_work_and_retains_both_directories(public_simulation):
    run = public._FixedFixtureRun(runner=PublicDocker())
    root = run.public_run_root
    retained_root = root.with_name(root.name + "-retained")
    root.rename(retained_root)
    root.mkdir(mode=0o700)
    marker = root / "foreign-file"
    marker.write_bytes(b"unit-foreign-file")
    with pytest.raises(retained.RestoreFailure, match="cloud_directory_identity_changed"):
        run.check_paths()
    cleanup = run.cleanup()
    assert not cleanup["complete"] and not cleanup["resources"]["directories"][0]["absent"]
    assert marker.read_bytes() == b"unit-foreign-file"
    assert (retained_root / run.directory.name / "config" / "config.json").read_bytes() == b"{}\n"


def test_public_root_unknown_file_retains_directory_and_failed_receipt(public_simulation):
    run = public._FixedFixtureRun(runner=PublicDocker())
    marker = run.public_run_root / "unknown-file"
    marker.write_bytes(b"unit-unknown-file")
    cleanup = run.cleanup()
    assert not cleanup["complete"] and "fixture_temp_root_cleanup_failed" in cleanup["errors"]
    assert marker.read_bytes() == b"unit-unknown-file"
    assert not cleanup["resources"]["directories"][0]["absent"]


@pytest.mark.parametrize("failure", ["volume_create_nonzero", "volume_create_nonzero_after_creation", "inspect_nonzero", "ownership_rejected"])
def test_public_nonzero_backend_errors_emit_sanitized_cleanup_json(public_simulation, failure):
    docker, out = NonzeroPublicDocker(failure), StringIO()
    assert public.entry(["--run-fixed-public-fixture"], stdout=out, runner=docker) == 2
    payload = out.getvalue()
    result = json.loads(payload)
    assert result["status"] == "blocked" and not result["private_apply_qualified"]
    assert "UNIT-UNTRUSTED" not in payload and "Traceback" not in payload
    if failure == "ownership_rejected":
        assert result["error_code"] == "cloud_owned_cleanup_unverified"
        assert not result["cleanup"]["complete"] and docker.volumes
        assert result["cleanup"]["resources"]["volumes"]
        assert not any(args[:2] == ["volume", "rm"] for args in docker.calls)
    else:
        assert result["error_code"] == "fixture_backend_blocked"
        assert result["cleanup"]["complete"]
        assert not docker.containers and not docker.volumes and not list(public_simulation.iterdir())
    print(payload, end="")


def test_public_entry_catches_owned_stack_failure_without_claiming_cleanup(monkeypatch):
    def blocked(**kwargs):
        raise RehearsalBlocked("UNIT-UNTRUSTED-EXCEPTION-DETAIL")
    monkeypatch.setattr(public, "run_fixed_fixture", blocked)
    out = StringIO()
    assert public.entry(["--run-fixed-public-fixture"], stdout=out) == 2
    payload = out.getvalue()
    result = json.loads(payload)
    assert result["status"] == "blocked" and result["error_code"] == "fixture_backend_blocked"
    assert not result["cleanup"]["complete"] and result["cleanup"]["errors"]
    assert not result["execution_performed"] and not result["private_apply_qualified"]
    assert "UNIT-UNTRUSTED" not in payload and "Traceback" not in payload
    print(payload, end="")


def test_public_fixture_preserves_owner_acl_semantics(public_simulation):
    docker = PublicDocker()
    result = public.run_fixed_fixture(runner=docker)
    assert result["status"] == "public_fixture_observed_not_qualified"
    assert "--no-owner" not in public.DUMP_COMMAND and "--no-acl" not in public.DUMP_COMMAND
    restore = next(args for args in docker.calls if "pg_restore" in args)
    assert "--no-owner" not in restore and "--no-acl" not in restore


@pytest.mark.parametrize("failure", ["extra_row", "bool_count", "extra_extension", "defaults_changed", "default_mode", "bootstrap_changed", "tmpfs_changed", "restore_failed", "restore_timeout", "pg_create", "probe_create", "volume_create", "image_volume"])
def test_public_failure_never_qualifies_and_cleans_owned_resources(public_simulation, failure):
    docker = PublicDocker(failure)
    result = public.run_fixed_fixture(runner=docker)
    assert result["status"] == "blocked" and not result["backend_qualified"]
    assert result["cleanup"]["complete"], result
    assert not docker.containers and not docker.volumes and not list(public_simulation.iterdir())
    assert cloud.ACCEPTED_ADMISSION_SHA256 is None


@pytest.mark.parametrize("failure", ["wrong_container_label", "container_remove", "volume_remove", "volume_label_changed", "container_id_changed"])
def test_public_uncertain_ownership_preserves_resources_and_blocks(public_simulation, failure):
    result = public.run_fixed_fixture(runner=PublicDocker(failure))
    assert result["status"] == "blocked" and not result["cleanup"]["complete"]
    assert result["error_code"] == "cloud_owned_cleanup_unverified"
    assert not result["private_apply_qualified"] and cloud.ACCEPTED_ADMISSION_SHA256 is None


@pytest.mark.parametrize("compress", [False, True])
def test_public_codec_mechanics_bound_both_directions_without_child(monkeypatch, tmp_path, compress):
    import resource
    calls, argv = [], []
    monkeypatch.setattr(resource, "setrlimit", lambda kind, value: calls.append((kind, value)))
    monkeypatch.setattr(retained.os, "nice", lambda value: None)
    def popen(command, **kwargs):
        argv.extend(command)
        kwargs["preexec_fn"]()
        os.write(kwargs["stdout"], b"UNIT-PUBLIC-CODEC")
        return FakeProcess()
    monkeypatch.setattr(retained.subprocess, "Popen", popen)
    with (tmp_path / "unit-source").open("w+b") as source, (tmp_path / "unit-output").open("w+b") as out:
        retained._bounded_zstd(source.fileno(), out.fileno(), binary_fd=source.fileno(), maximum_bytes=public.MAX_BYTES,
            timeout=1, check_capacity=lambda: None, compress=compress)
    assert (resource.RLIMIT_FSIZE, (public.MAX_BYTES, public.MAX_BYTES)) in calls
    assert (resource.RLIMIT_AS, (256 * MIB, 256 * MIB)) in calls
    assert ("--compress" if compress else "--decompress") in argv


@pytest.mark.parametrize("raw", [b"", b"not-a-dump", b"PGDMP" + b"x" * public.MAX_BYTES, "PGDMP"])
def test_public_generated_archive_rejects_wrong_format_or_size_before_file(raw, monkeypatch):
    monkeypatch.setattr(public.os, "open", lambda *a, **k: pytest.fail("opened a file before fixed archive validation"))
    with pytest.raises(retained.RestoreFailure, match="fixture_generated_dump_rejected"):
        ORIGINAL_PUBLIC_ROUNDTRIP(object.__new__(public._FixedFixtureRun), raw)


@pytest.mark.parametrize("failure", [None, "mismatch", "oversized_compressed", "oversized_decoded", "changed_source"])
def test_public_roundtrip_owns_files_checks_identity_and_never_launches_codec(public_simulation, monkeypatch, tmp_path, failure):
    binary = tmp_path / "unit-codec-not-executable"
    binary.write_bytes(b"unit-codec")
    original_open, original_stat, original_fstat = os.open, os.stat, os.fstat
    selected = {}
    def opened(path, flags, *args, **kwargs):
        fd = original_open(binary if str(path) == "/usr/bin/zstd" else path, flags, *args, **kwargs)
        if str(path) == "/usr/bin/zstd":
            selected["fd"] = fd
        return fd
    def fstat(fd):
        info = original_fstat(fd)
        if fd == selected.get("fd"):
            values = list(info)
            values[4] = 0  # Model the fixed root-owned binary; no ownership mutation.
            return os.stat_result(values)
        return info
    def stat_path(path, *args, **kwargs):
        return fstat(selected["fd"]) if str(path) == "/usr/bin/zstd" else original_stat(path, *args, **kwargs)
    observed = []
    def compress(src, out, **kwargs):
        assert kwargs["compress"] is True and kwargs["maximum_bytes"] == public.MAX_BYTES
        assert kwargs["terminate_descendants"] is True
        observed.append("compress")
        os.write(out, b"x" * (public.MAX_BYTES + 1) if failure == "oversized_compressed" else b"UNIT-ZST")
        if failure == "changed_source":
            (run.directory / "generated.dump").write_bytes(b"PGDMP-changed")
    def decode(src, out, **kwargs):
        assert kwargs["maximum_bytes"] == public.MAX_BYTES and kwargs["terminate_descendants"] is True
        observed.append("decode")
        os.write(out, b"x" * (public.MAX_BYTES + 1) if failure == "oversized_decoded" else b"PGDMP-mismatch" if failure == "mismatch" else PAYLOAD)
    monkeypatch.setattr(public.os, "open", opened)
    monkeypatch.setattr(public.os, "fstat", fstat)
    monkeypatch.setattr(public.os, "stat", stat_path)
    monkeypatch.setattr(retained, "_bounded_zstd", compress)
    monkeypatch.setattr(retained, "_bounded_decode", decode)
    run = public._FixedFixtureRun(runner=PublicDocker())
    if failure:
        with pytest.raises(retained.RestoreFailure):
            ORIGINAL_PUBLIC_ROUNDTRIP(run, PAYLOAD)
    else:
        result = ORIGINAL_PUBLIC_ROUNDTRIP(run, PAYLOAD)
        assert result["compressed_bytes"] == 8 and result["decoded_bytes"] == len(PAYLOAD)
        assert observed == ["compress", "decode"]
    assert run.cleanup()["complete"] and not list(public_simulation.iterdir())


@pytest.mark.parametrize("store", ["classic", "containerd"])
def test_image_inspect_actual_format_renders_complete_json_with_top_level_descriptor(store):
    observed = []
    images = PublicDocker(store=store)

    def docker(*args):
        if args[0] == "info":
            return json.dumps(
                dict(
                    Driver="overlayfs" if store == "containerd" else "overlay2",
                    DriverStatus=[["driver-type", "io.containerd.snapshotter.v1"]]
                    if store == "containerd"
                    else [],
                    OSType="linux",
                    Architecture="amd64",
                )
            )
        if args[0] == "version":
            return json.dumps(dict(Client="1.49", Server="1.49"))
        assert args[:2] == ("image", "inspect")
        kind = "pg" if args[-1] == retained.SUPABASE_DIAGNOSTIC_IMAGE else "probe"
        info = images.raw_image_info(kind, selected="--platform" in args)
        template = args[args.index("--format") + 1]
        rendered = render_json_projection(template, info)
        parsed = json.loads(rendered)
        assert parsed == images.image_info(kind, selected="--platform" in args)
        assert set(parsed["Config"]) == {"Entrypoint", "Cmd", "Volumes"}
        assert "Descriptor" not in parsed["Config"]
        if store == "containerd":
            assert parsed["Descriptor"] == info["Descriptor"]
        else:
            assert "Descriptor" not in parsed
        observed.append((kind, "--platform" in args))
        return rendered

    run = SimpleNamespace(docker=docker, request={}, image_bindings={})
    assert public._FixedFixtureRun._bind_images(run) == store
    assert observed == (
        [("pg", False), ("probe", False)]
        if store == "classic"
        else [("pg", False), ("pg", True), ("probe", False), ("probe", True)]
    )


@pytest.fixture(scope="session")
def go_template_renderer(tmp_path_factory):
    compiler = os.environ.get("COSTFLOW_TEMPLATE_GO")
    if not compiler:
        pytest.skip("explicit local Go compiler required for the pure template-engine check")
    compiler = Path(compiler)
    assert compiler.is_absolute() and compiler.is_file()
    directory = tmp_path_factory.mktemp("go-template-unit")
    binary = directory / "renderer"
    env = {
        "PATH": os.defpath,
        "GOTOOLCHAIN": "local",
        "GOPROXY": "off",
        "GOSUMDB": "off",
        "GOENV": "off",
        "GOWORK": "off",
        "CGO_ENABLED": "0",
        "GOFLAGS": "-mod=readonly",
        "GOCACHE": str(directory / "cache"),
        "GOPATH": str(directory / "gopath"),
    }
    source = Path(__file__).parent / "fixtures" / "cloud_image_template_renderer.go"
    subprocess.run(
        [str(compiler), "build", "-p=2", "-trimpath", "-o", str(binary), str(source)],
        env=env,
        capture_output=True,
        check=True,
        timeout=60,
    )

    def render(template, data):
        result = subprocess.run(
            [str(binary)],
            input=json.dumps([dict(format=template, data=data)]),
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
            env=env,
        )
        return json.loads(result.stdout)[0]

    return render


@pytest.mark.parametrize("store", ["classic", "containerd"])
@pytest.mark.parametrize("representation", ["missing", "null", "empty"])
def test_real_go_templates_bind_missing_null_and_empty_optional_fields(
    go_template_renderer, store, representation
):
    images = PublicDocker(store=store)

    def docker(*args):
        if args[0] == "info":
            return json.dumps(
                dict(
                    Driver="overlayfs" if store == "containerd" else "overlay2",
                    DriverStatus=[["driver-type", "io.containerd.snapshotter.v1"]]
                    if store == "containerd"
                    else [],
                    OSType="linux",
                    Architecture="amd64",
                )
            )
        if args[0] == "version":
            return json.dumps(dict(Client="1.49", Server="1.49"))
        kind = "pg" if args[-1] == retained.SUPABASE_DIAGNOSTIC_IMAGE else "probe"
        info = images.raw_image_info(kind, selected="--platform" in args)
        for key, empty in (("Entrypoint", []), ("Volumes", {})):
            if key not in info["Config"] and representation != "missing":
                info["Config"][key] = None if representation == "null" else empty
        result = go_template_renderer(args[args.index("--format") + 1], info)
        assert not result["error"]
        parsed = json.loads(result["rendered"])
        assert set(parsed["Config"]) == {"Entrypoint", "Cmd", "Volumes"}
        assert ("Descriptor" in parsed) == (store == "containerd")
        return result["rendered"]

    run = SimpleNamespace(docker=docker, request={}, image_bindings={})
    assert public._FixedFixtureRun._bind_images(run) == store


@pytest.mark.parametrize(
    "path", [("Id",), ("RootFS",), ("Descriptor",), ("Config",), ("Config", "Cmd")]
)
def test_real_go_template_still_rejects_missing_critical_fields(go_template_renderer, path):
    info = PublicDocker(store="containerd").raw_image_info("probe")
    parent = info
    for key in path[:-1]:
        parent = parent[key]
    del parent[path[-1]]
    template = cloud.IMAGE_FORMAT[:-1] + ',"Descriptor":{{json .Descriptor}}}'
    assert go_template_renderer(template, info)["error"]


@pytest.mark.parametrize("key", ["Entrypoint", "Volumes"])
def test_real_go_dot_lookup_reproduces_each_absent_optional_key_failure(go_template_renderer, key):
    info = PublicDocker().raw_image_info("probe")
    assert key not in info["Config"]
    unsafe = cloud.IMAGE_FORMAT.replace('(index .Config "' + key + '")', ".Config." + key)
    assert unsafe != cloud.IMAGE_FORMAT and go_template_renderer(unsafe, info)["error"]


@pytest.mark.parametrize(
    "kind,key,value",
    [
        ("probe", "Entrypoint", ["unapproved"]),
        ("pg", "Entrypoint", None),
        ("probe", "Volumes", {"/unapproved": {}}),
        ("pg", "Volumes", []),
    ],
)
def test_optional_empty_normalization_never_accepts_changed_fixed_config(kind, key, value):
    info = PublicDocker().image_info(kind)
    info["Config"][key] = value
    with pytest.raises(retained.RestoreFailure, match="fixture_image_identity_rejected"):
        cloud._verify_image(cloud._image_definitions()[kind], "classic", info)


@pytest.mark.parametrize("store", ["classic", "containerd"])
def test_image_store_uses_capabilities_not_docker_release(store):
    info = dict(
        Driver="overlayfs" if store == "containerd" else "overlay2",
        DriverStatus=[["driver-type", "io.containerd.snapshotter.v1"]]
        if store == "containerd"
        else [],
        OSType="linux",
        Architecture="x86_64",
        ServerVersion="not-a-store-selector",
    )
    assert cloud._image_store(info, dict(Client="1.49", Server="1.54")) == store


@pytest.mark.parametrize(
    "field,value",
    [
        ("Driver", "unknown"),
        ("DriverStatus", None),
        ("DriverStatus", "unknown"),
        ("DriverStatus", [["driver-type", "unknown"]]),
        ("DriverStatus", [["driver-type", "io.containerd.snapshotter.v1"]] * 2),
        ("OSType", "windows"),
        ("Architecture", "arm64"),
    ],
)
def test_unknown_or_incomplete_store_metadata_is_not_classic(field, value):
    info = dict(Driver="overlay2", DriverStatus=[], OSType="linux", Architecture="amd64")
    info[field] = value
    with pytest.raises(retained.RestoreFailure, match="fixture_image_store_rejected"):
        cloud._image_store(info, dict(Client="1.54", Server="1.54"))


@pytest.mark.parametrize(
    "api",
    [
        dict(Client="1.48", Server="1.54"),
        dict(Client="1.54", Server="1.48"),
        dict(Client="1.54"),
        dict(Client="1.54", Server=None),
        dict(Client="1.49-dev", Server="1.54"),
    ],
)
def test_full_image_binding_requires_negotiable_api149(api):
    with pytest.raises(retained.RestoreFailure, match="fixture_docker_api_rejected"):
        cloud._image_store(
            dict(Driver="overlay2", DriverStatus=[], OSType="linux", Architecture="amd64"), api
        )


@pytest.mark.parametrize("kind", ["pg", "probe"])
@pytest.mark.parametrize(
    "store,selected", [("classic", False), ("containerd", False), ("containerd", True)]
)
def test_fixed_image_chain_binds_one_exact_id_for_each_view(kind, store, selected):
    definition = cloud._image_definitions()[kind]
    info = PublicDocker(store=store).image_info(kind, selected=selected)
    cloud._verify_image(definition, store, info, selected=selected)
    wrong = deepcopy(info)
    wrong["Id"] = (
        definition["config_digest"] if store == "containerd" else definition["target"]["digest"]
    )
    with pytest.raises(retained.RestoreFailure, match="fixture_image_identity_rejected"):
        cloud._verify_image(definition, store, wrong, selected=selected)


@pytest.mark.parametrize(
    "change",
    [
        "config_as_leaf_id",
        "target_as_leaf_id",
        "missing_descriptor",
        "wrong_descriptor",
        "wrong_size",
        "wrong_media",
        "wrong_descriptor_platform",
        "wrong_os",
        "wrong_arch",
        "missing_layers",
        "reordered_layers",
        "changed_layer",
        "wrong_rootfs_type",
        "wrong_startup",
        "wrong_reference",
    ],
)
def test_containerd_leaf_view_rejects_unbound_content(change):
    definition = cloud._image_definitions()["pg"]
    info = PublicDocker(store="containerd").image_info("pg", selected=True)
    if change == "config_as_leaf_id":
        info["Id"] = definition["config_digest"]
    elif change == "target_as_leaf_id":
        info["Id"] = definition["target"]["digest"]
    elif change == "missing_descriptor":
        del info["Descriptor"]
    elif change == "wrong_descriptor":
        info["Descriptor"]["digest"] = definition["config_digest"]
    elif change == "wrong_size":
        info["Descriptor"]["size"] += 1
    elif change == "wrong_media":
        info["Descriptor"]["mediaType"] = "unapproved"
    elif change == "wrong_descriptor_platform":
        info["Descriptor"]["platform"] = dict(os="linux", architecture="arm64")
    elif change == "wrong_os":
        info["Os"] = "windows"
    elif change == "wrong_arch":
        info["Architecture"] = "arm64"
    elif change == "missing_layers":
        del info["RootFS"]["Layers"]
    elif change == "reordered_layers":
        info["RootFS"]["Layers"].reverse()
    elif change == "changed_layer":
        info["RootFS"]["Layers"][0] = "sha256:" + "f" * 64
    elif change == "wrong_rootfs_type":
        info["RootFS"]["Type"] = "unapproved"
    elif change == "wrong_startup":
        info["Config"]["Cmd"] = ["sh"]
    elif change == "wrong_reference":
        info["RepoDigests"] = ["wrong/repository@" + definition["target"]["digest"]]
    with pytest.raises((retained.RestoreFailure, RehearsalBlocked)):
        cloud._verify_image(definition, "containerd", info, selected=True)


@pytest.mark.parametrize(
    "change",
    ["config_mapping", "leaf_mapping", "selected_platform", "config_platform", "layer_count"],
)
def test_source_manifest_config_association_is_checked_independently(monkeypatch, change):
    original = cloud._public_json

    def inconsistent(record):
        value = original(record)
        if record == cloud.IMAGE_RECORDS["pg"][1]:
            if change == "leaf_mapping":
                value["manifests"][0]["digest"] = "sha256:" + "e" * 64
            if change == "selected_platform":
                value["manifests"][0]["platform"]["architecture"] = "arm64"
        if record == cloud.IMAGE_RECORDS["pg"][2] and change == "config_mapping":
            value["config"]["digest"] = "sha256:" + "f" * 64
        if record == cloud.IMAGE_RECORDS["pg"][3]:
            if change == "config_platform":
                value["architecture"] = "arm64"
            if change == "layer_count":
                value["rootfs"]["diff_ids"].pop()
        return value

    monkeypatch.setattr(cloud, "_public_json", inconsistent)
    with pytest.raises(retained.RestoreFailure, match="fixture_image_metadata_chain_rejected"):
        cloud._image_definitions()


def test_public_image_metadata_hash_cannot_be_replaced_by_json_shape(monkeypatch):
    monkeypatch.setattr(public.os, "read", lambda *a: b"{}")
    with pytest.raises(retained.RestoreFailure, match="fixture_image_metadata_rejected"):
        cloud._image_definitions()


@pytest.mark.parametrize(
    "store,change",
    [
        ("containerd", "leaf_as_target"),
        ("containerd", "config_as_target"),
        ("containerd", "missing_leaf"),
        ("containerd", "wrong_leaf"),
        ("containerd", "wrong_platform"),
        ("classic", "target_as_config"),
        ("classic", "wrong_reference"),
        ("classic", "wrong_platform"),
    ],
)
def test_bad_created_image_identity_is_retained_by_typed_cleanup(public_simulation, store, change):
    class WrongIdentity(PublicDocker):
        def annotate_container(self, value):
            super().annotate_container(value)
            if not value["Name"].endswith("-pg"):
                return
            self.bad_id = value["Id"]
            definition = cloud._image_definitions()["pg"]
            if change == "leaf_as_target":
                value["Image"] = definition["manifest"]["digest"]
            elif change == "config_as_target":
                value["Image"] = definition["config_digest"]
            elif change == "target_as_config":
                value["Image"] = definition["target"]["digest"]
            elif change == "missing_leaf":
                del value["ImageManifestDescriptor"]
            elif change == "wrong_leaf":
                value["ImageManifestDescriptor"]["digest"] = definition["config_digest"]
            elif change == "wrong_reference":
                value["Config"]["Image"] = cloud.PROBE_IMAGE
            elif change == "wrong_platform":
                value["Platform"] = "windows"

    docker = WrongIdentity(store=store)
    result = public.run_fixed_fixture(runner=docker)
    assert result["status"] == "blocked" and not result["cleanup"]["complete"]
    assert result["error_code"] == "cloud_owned_cleanup_unverified"
    assert docker.container(docker.bad_id) is not None
    assert not any(args[0] == "rm" and args[-1] == docker.bad_id for args in docker.calls)


@pytest.mark.parametrize("store", ["classic", "containerd"])
@pytest.mark.parametrize(
    "scope,path,value",
    [
        ("readback", ("Config",), None),
        ("readback", ("Config",), []),
        ("readback", ("HostConfig",), None),
        ("readback", ("HostConfig",), []),
        ("readback", ("Config", "Labels"), None),
        ("readback", ("HostConfig", "RestartPolicy"), []),
        ("readback", ("NetworkSettings", "Ports"), {"5432/tcp": [None]}),
        ("readback", ("Mounts",), [None]),
        ("readback", ("ImageManifestDescriptor",), []),
        ("readback", ("ImageManifestDescriptor", "platform"), None),
        ("binding", (), None),
        ("binding", (), []),
        ("binding", ("target",), None),
        ("binding", ("manifest",), []),
        ("binding", ("reference",), None),
        ("binding", ("config_digest",), []),
    ],
)
def test_malformed_public_readback_or_binding_emits_blocked_receipt_and_retains_target(
    public_simulation, monkeypatch, store, scope, path, value
):
    def corrupt(record):
        if not path:
            return deepcopy(value)
        parent = record
        for key in path[:-1]:
            parent = parent[key]
        parent[path[-1]] = deepcopy(value)
        return record

    class MalformedDocker(PublicDocker):
        def annotate_container(self, info):
            super().annotate_container(info)
            if info["Name"].endswith("-pg"):
                self.bad_id = info["Id"]

        def __call__(self, argv, **kwargs):
            result = super().__call__(argv, **kwargs)
            if (
                scope == "readback"
                and argv[5:7] == ["container", "inspect"]
                and result.returncode == 0
            ):
                info = json.loads(result.stdout)
                if not info["Name"].endswith("-pg"):
                    return result
                if path[0] == "ImageManifestDescriptor":
                    info["ImageManifestDescriptor"] = deepcopy(
                        cloud._image_definitions()["pg"]["manifest"]
                    )
                corrupt(info)
                return self.result(argv, json.dumps(info))
            return result

    original_register = public._FixedFixtureRun._register_image_expectation
    original_binding = stack.require_cloud_image_binding
    rejected = []

    def register(run, kind, name, image_id):
        original_register(run, kind, name, image_id)
        if scope == "binding" and kind == "pg":
            run.image_bindings[kind] = corrupt(run.image_bindings[kind])
            run.owner.cloud_image_expectations[name] = corrupt(
                run.owner.cloud_image_expectations[name]
            )

    def binding(info, expected):
        try:
            return original_binding(info, expected)
        except RehearsalBlocked:
            rejected.append(info["Id"])
            raise

    monkeypatch.setattr(public._FixedFixtureRun, "_register_image_expectation", register)
    monkeypatch.setattr(stack, "require_cloud_image_binding", binding)
    docker, out = MalformedDocker(store=store), StringIO()
    assert public.entry(["--run-fixed-public-fixture"], stdout=out, runner=docker) == 2
    payload = out.getvalue()
    result = json.loads(payload)
    assert result["status"] == "blocked" and not result["execution_performed"]
    assert result["error_code"] == "cloud_owned_cleanup_unverified"
    assert not result["backend_qualified"] and not result["private_apply_qualified"]
    assert "Traceback" not in payload and "AttributeError" not in payload
    assert rejected == [docker.bad_id, docker.bad_id]  # Explicit rejection at create and cleanup.
    cleanup = result["cleanup"]
    assert not cleanup["complete"]
    assert {"container_cleanup_failed", "owned_volume_cleanup_failed"} <= set(cleanup["errors"])
    records = cleanup["resources"]["containers"]
    assert any(row["id"] == docker.bad_id and row["absent"] is False for row in records)
    assert cleanup["resources"]["volumes"] and all(
        row["absent"] is False for row in cleanup["resources"]["volumes"]
    )
    assert docker.container(docker.bad_id) is not None and docker.volumes
    assert not any(args[0] == "rm" and args[-1] == docker.bad_id for args in docker.calls)
    assert not list(public_simulation.glob("costflow-public-fixture-*/run-*/decoded.dump"))


@pytest.mark.parametrize("loss", ["empty", "none"])
def test_typed_cleanup_does_not_downgrade_when_expectations_are_lost(
    public_simulation, monkeypatch, loss
):
    original = public._FixedFixtureRun.cleanup

    def cleanup(run):
        run.owner.cloud_image_expectations = {} if loss == "empty" else None
        return original(run)

    monkeypatch.setattr(public._FixedFixtureRun, "cleanup", cleanup)
    docker = PublicDocker(store="containerd")
    result = public.run_fixed_fixture(runner=docker)
    assert result["status"] == "blocked" and not result["cleanup"]["complete"]
    assert len(docker.containers) == 2 and not any(args[0] == "rm" for args in docker.calls)


def test_cleanup_uses_creation_snapshot_not_mutable_run_bindings(public_simulation, monkeypatch):
    original = public._FixedFixtureRun.cleanup

    def cleanup(run):
        run.image_bindings["pg"]["manifest"]["digest"] = "sha256:" + "f" * 64
        return original(run)

    monkeypatch.setattr(public._FixedFixtureRun, "cleanup", cleanup)
    docker = PublicDocker(store="containerd")
    result = public.run_fixed_fixture(runner=docker)
    assert result["cleanup"]["complete"] and not docker.containers and not docker.volumes


def _public_owned_pg():
    docker = PublicDocker()
    run = public._FixedFixtureRun(runner=docker)
    run._bind_images()
    run.volume = run.owner.create_owned_volume()
    run.probe_id = run.create_container("probe", cloud.PROBE_IMAGE, run.request["probe_image_id"])
    run.docker("start", run.probe_id, monitor=False)
    run.observe_volume(require_empty=True)
    run.write_file(run.directory / "postgres.env", b"UNIT-NONSECRET\n")
    run.pg_id = run.create_container("pg", retained.SUPABASE_DIAGNOSTIC_IMAGE,
                                   run.request["image_id"], startup=cloud.IMAGE_STARTUP)
    return run, docker


@pytest.mark.parametrize("state", ["exited", "dead"])
@pytest.mark.parametrize("when", ["before_probe", "during_probe"])
def test_public_readiness_early_exit_preserves_primary_and_cleanup_error(
    public_simulation, state, when
):
    class Exits(PublicDocker):
        def __call__(self, argv, **kwargs):
            args = argv[5:]
            result = super().__call__(argv, **kwargs)
            if ((args[0] == "start" and args[-1].endswith("2") and when == "before_probe")
                    or ("pg_isready" in args and when == "during_probe")):
                self.container(args[-1] if args[0] == "start" else args[1])["State"].update(
                    Status=state, Running=False, ExitCode=1, OOMKilled=False)
                self.failure = "container_remove"
            return result
    docker = Exits()
    result = public.run_fixed_fixture(runner=docker)
    assert result["primary_error"] == {"stage": "postgres_readiness", "code": "fixture_postgres_exited_before_ready"}
    assert result["error_code"] == result["cleanup_error"]["code"] == "cloud_owned_cleanup_unverified"
    assert result["postgres_state"]["exit_code"] == 1 and not result["postgres_state"]["oom_killed"]
    assert not result["cleanup"]["complete"] and not result["backend_qualified"]
    assert sum("pg_isready" in args for args in docker.calls) == (when == "during_probe")


@pytest.mark.parametrize("store", ["classic", "containerd"])
def test_public_container_projection_real_go_keeps_guards_and_optional_compatibility(
    public_simulation, go_template_renderer, store, monkeypatch
):
    def template_only(command, **kwargs):
        assert len(command) == 1 and Path(command[0]).name == "renderer"
        return UNIT_POPEN(command, **kwargs)
    monkeypatch.setattr(subprocess, "Popen", template_only)
    run, docker = _public_owned_pg()
    try:
        info = deepcopy(docker.container(run.pg_id))
        binding = deepcopy(run.image_bindings["pg"])
        binding["store"] = store
        info["Image"] = binding["config_digest"] if store == "classic" else binding["target"]["digest"]
        info["ImageManifestDescriptor"] = binding["manifest"] if store == "containerd" else None
        # Unused full-inspect fields cannot push this finite projection over its cap.
        info["GraphDriver"] = {"Data": {"LowerDir": "x" * 200000}}
        info["Args"] = ["x" * 200000]
        optional = ("CapAdd", "Devices", "DeviceRequests", "VolumesFrom", "PortBindings")
        for representation in ("missing", "null", "empty"):
            value = deepcopy(info)
            for key in optional:
                value["HostConfig"].pop(key, None)
                if representation != "missing":
                    value["HostConfig"][key] = None if representation == "null" else ([] if key != "PortBindings" else {})
            if store == "classic":
                value.pop("ImageManifestDescriptor", None)
            projected = go_template_renderer(cloud.CONTAINER_FORMAT, value)
            assert not projected["error"] and len(projected["rendered"].encode()) < 65536
            parsed = json.loads(projected["rendered"])
            assert "GraphDriver" not in parsed and "Args" not in parsed
            stack.require_cloud_image_binding(parsed, binding)
            # Existing creation/isolation checks run against actual Go-rendered bytes.
            run.image_bindings["pg"] = binding
            run.verify_container(parsed, "pg", info["Image"], run.limits["pg_memory_bytes"], run.limits["pids"])
        for key in ("Id", "Platform", "Config", "HostConfig", "State", "Mounts"):
            value = deepcopy(info)
            del value[key]
            assert go_template_renderer(cloud.CONTAINER_FORMAT, value)["error"]
    finally:
        run.image_bindings["pg"]["store"] = "classic"
        assert run.cleanup()["complete"]


@pytest.mark.parametrize("path,value", [
    (("Name",), "/foreign"), (("Image",), "sha256:" + "f" * 64), (("Platform",), "windows"),
    (("Config", "Image"), cloud.PROBE_IMAGE), (("Config", "User"), "0:0"),
    (("Config", "Labels", LABEL), "foreign"),
    (("Config", "Labels", "com.costflow.restore.request_sha256"), "f" * 64),
    (("Config", "Entrypoint"), ["foreign"]), (("Config", "Cmd"), ["foreign"]),
    (("Config", "Env"), []), (("HostConfig", "NetworkMode"), "host"),
    (("HostConfig", "ReadonlyRootfs"), False), (("HostConfig", "Privileged"), True),
    (("HostConfig", "Memory"), 1), (("HostConfig", "MemorySwap"), 1),
    (("HostConfig", "NanoCpus"), 1), (("HostConfig", "PidsLimit"), 1),
    (("HostConfig", "CapDrop"), []), (("HostConfig", "SecurityOpt"), []),
    (("HostConfig", "CapAdd"), ["SYS_ADMIN"]), (("HostConfig", "Devices"), [{}]),
    (("HostConfig", "DeviceRequests"), [{}]), (("HostConfig", "VolumesFrom"), ["foreign"]),
    (("HostConfig", "PortBindings"), {"5432/tcp": [{}]}),
    *(((("HostConfig", key)), "host") for key in ("PidMode", "IpcMode", "UTSMode", "UsernsMode", "CgroupnsMode")),
    (("HostConfig", "RestartPolicy", "Name"), "always"), (("HostConfig", "Tmpfs"), {}),
    (("HostConfig", "LogConfig", "Type"), "json-file"),
    (("NetworkSettings", "Ports"), {"5432/tcp": [{}]}),
    (("Mounts",), []),
    (("Mounts",), [dict(Type="bind", Name="foreign", RW=True, Destination="/var/lib/postgresql/data")]),
    (("Mounts",), [dict(Type="volume", Name="foreign", RW=True, Destination="/var/lib/postgresql/data")]),
    (("Mounts",), [dict(Type="volume", Name="foreign", RW=False, Destination="/foreign")]),
])
def test_public_projection_preserves_every_isolation_guard(public_simulation, path, value):
    run, docker = _public_owned_pg()
    info = deepcopy(docker.container(run.pg_id))
    parent = info
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = deepcopy(value)
    projected = json.loads(render_json_projection(cloud.CONTAINER_FORMAT, info))
    try:
        with pytest.raises((retained.RestoreFailure, RehearsalBlocked)):
            run.verify_container(projected, "pg", run.request["image_id"], run.limits["pg_memory_bytes"], run.limits["pids"])
    finally:
        assert run.cleanup()["complete"]


@pytest.mark.parametrize("fault", ["stdout_limit", "stderr_limit", "malformed", "nonzero", "timeout"])
def test_public_inspect_output_failures_keep_both_errors_and_retain_target(public_simulation, fault):
    class OutputFailure(PublicDocker):
        def __call__(self, argv, **kwargs):
            args = argv[5:]
            if args[:2] == ["container", "inspect"] and self.container(args[-1]) is not None:
                if self.container(args[-1])["Name"].endswith("-pg"):
                    self.calls.append(args)
                    if fault == "timeout":
                        raise subprocess.TimeoutExpired(argv, 1)
                    if fault == "stdout_limit":
                        return self.result(argv, "x" * 65536)
                    if fault == "stderr_limit":
                        return self.result(argv, stderr="x" * 65536)
                    return self.result(argv, "UNIT-NONSECRET" if fault == "malformed" else "", code=fault == "nonzero")
            return super().__call__(argv, **kwargs)
    docker = OutputFailure()
    result = public.run_fixed_fixture(runner=docker)
    expected = {"stdout_limit": "cloud_client_output_limit", "stderr_limit": "cloud_client_output_limit",
                "malformed": "fixture_container_projection_rejected", "nonzero": "fixture_backend_blocked",
                "timeout": "command_timed_out"}[fault]
    assert result["primary_error"]["code"] == expected
    assert result["cleanup_error"]["code"] == "cloud_owned_cleanup_unverified"
    assert not result["execution_performed"] and not result["cleanup"]["complete"]
    assert not any(a[0] == "rm" and docker.container(a[-1]) and docker.container(a[-1])["Name"].endswith("-pg") for a in docker.calls)
    assert "UNIT-NONSECRET" not in json.dumps(result)


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_actual_capture_cap_remains_64k_without_a_child(monkeypatch, tmp_path, stream):
    process = FakeProcess()
    def popen(*args, **kwargs):
        kwargs[stream].write(b"x" * 65536)
        kwargs[stream].flush()
        return process
    monkeypatch.setattr(retained.subprocess, "Popen", popen)
    with pytest.raises(retained.RestoreFailure, match="diagnostic_command_output_limit"):
        retained._diagnostic_run(["UNIT-NOT-EXECUTED"], private_dir=tmp_path, check_capacity=lambda: None,
                                 timeout=1, env={})
    assert process.waited


@pytest.mark.parametrize("fault", ["byte_ceiling", "deadline", "requested", "read_failure", "stop_failure", "thread_start_failure"])
def test_public_owned_attach_parallel_ready_and_bounded_reaping(public_simulation, monkeypatch, fault):
    import signal
    run, docker = _public_owned_pg()
    created = []
    original_stop = stack.OwnedStack.stop_startup_observer
    original_read = os.read
    original_collect = stack.collect_startup
    captured = threading.Event()
    waiting = threading.Event()
    monkeypatch.setattr(stack, "STARTUP_SECONDS", 0.5)

    def collect(*args, **kwargs):
        assert waiting.wait(2)
        captured.set()
        return original_collect(*args, **kwargs)
    monkeypatch.setattr(stack, "collect_startup", collect)
    def popen(argv, **kwargs):
        assert argv == ["docker", "--config", str(run.config), "--host", "unix:///var/run/docker.sock",
                        "start", "--attach", run.pg_id]
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["start_new_session"]
        assert kwargs["env"]["COSTFLOW_AUTH_RUN_ID"] == run.run_id
        # A pipe-only ordinary Python child stands in for the CLI. No Docker or fixture executes.
        program = ('import os,time;os.write(1,b"FATAL: password=unit-public-target-only /var/tmp/private\\n");'
                   + ('os.write(1,b"x"*48000);os.write(2,b"y"*48000);' if fault == "byte_ceiling" else '')
                   + 'time.sleep(30)')
        process = UNIT_POPEN([sys.executable, "-I", "-B", "-c", program], **kwargs)
        created.append(process)
        docker.container(run.pg_id)["State"].update(Running=True, Status="running")
        return process
    monkeypatch.setattr(retained.subprocess, "Popen", popen)
    def read(fd, size):
        if created and fd in {created[0].stdout.fileno(), created[0].stderr.fileno()}:
            if fault == "read_failure":
                raise OSError("UNIT-UNTRUSTED-ERROR")
            if waiting.is_set():
                captured.set()
        return original_read(fd, size)
    monkeypatch.setattr(stack.os, "read", read)
    def command(argv, **kwargs):
        client = SimpleNamespace(pid=99999999)
        if "pg_isready" in argv:
            assert kwargs["cloud_monitor"] is False
            waiting.set()
            # Main-thread readiness waits for background capture; sequential capture would deadlock.
            assert captured.wait(2)
        run.child_event("started", client)
        try:
            assert len(run.active_children) <= 2
            return cloud._CloudOwnedRun.command(run, argv, **kwargs)
        finally:
            run.child_event("finished", client)
    run.command = command
    if fault == "stop_failure":
        monkeypatch.setattr(run.owner, "stop_startup_observer", lambda *a: (_ for _ in ()).throw(
            RehearsalBlocked("cleanup:startup_observer_ownership")))
    if fault == "thread_start_failure":
        monkeypatch.setattr(cloud.threading.Thread, "start", lambda *a: (_ for _ in ()).throw(
            RuntimeError("UNIT-UNTRUSTED-ERROR")))
    try:
        if fault == "thread_start_failure":
            with pytest.raises(retained.RestoreFailure, match="fixture_startup_observer_start_failed"):
                ORIGINAL_PUBLIC_OBSERVER(run, "unit-public-target-only")
            assert run.startup_observer is not None and run.postgres_start_attempted and run.postgres_start_dispatched
            assert len(run.owner.startup_observers) == 1 and created[0].pid in run.active_children
            assert run.cleanup()["complete"] and not run.active_children
            assert created[0].returncode == -signal.SIGKILL and not stack.psutil.pid_exists(created[0].pid)
            return
        run.startup_observer = ORIGINAL_PUBLIC_OBSERVER(run, "unit-public-target-only")
        observer = run.startup_observer
        run.wait_ready()
        assert waiting.is_set() and len(run.active_children) <= 2
        if fault != "requested":
            observer.thread.join(timeout=3)
        if fault in {"read_failure", "stop_failure"}:
            with pytest.raises(retained.RestoreFailure, match="fixture_startup_observer_failed"):
                observer.finish()
            assert observer.error and "UNIT-UNTRUSTED" not in json.dumps(observer.error)
        else:
            record = observer.finish()
            assert record["capture_limit"] == fault
            assert record["captured_bytes"] <= 65536 and len(record["excerpt"].encode()) <= 4096
            assert "unit-public-target-only" not in record["excerpt"] and "/var/tmp/private" not in record["excerpt"]
            if fault == "byte_ceiling":
                assert record["captured_bytes"] == 65536
        if fault == "stop_failure":
            assert created[0].poll() is None
            assert not run.cleanup()["complete"]
            monkeypatch.setattr(run.owner, "stop_startup_observer", lambda p, c: (original_stop(run.owner, p, c),
                                  run.child_event("finished", p)))
        if fault in {"read_failure", "stop_failure"}:
            # Preserve the diagnostic failure, but independently prove exact-client cleanup.
            observer.error = None
            observer.record = observer.record or {"captured_bytes": 0}
        result = run.cleanup()
        assert result["complete"] and not run.active_children
        assert created[0].returncode == -signal.SIGKILL
        assert created[0].stdout.closed and created[0].stderr.closed
        assert not stack.psutil.pid_exists(created[0].pid)
        assert all(row["absent"] for row in result["resources"]["processes"])
    finally:
        for process in created:
            if process.poll() is None:
                original_stop(run.owner, process, stack.psutil.Process(process.pid).create_time())
            process.stdout.close()
            process.stderr.close()


def test_public_startup_excerpt_redacts_before_utf8_bound_and_truncated_secret():
    secret = "unit-known-target-secret"
    raw = (b"FATAL: " + secret.encode() + b" password=other-secret postgres://unit:secret@host/db "
           + b"aabbccddeeff.gghhiijjkkll.mmnnooppqqrr /var/tmp/task/file\n" + b"x" * 6000)
    record = cloud._startup_excerpt(raw, redactions=(secret,), truncated=False)
    assert len(record["excerpt"].encode()) == 4096 and record["excerpt_truncated"]
    assert not any(text in record["excerpt"] for text in (secret, "other-secret", "://", "/var/tmp", "aabbccddeeff"))
    record = cloud._startup_excerpt(b"FATAL: " + secret[:-3].encode(), redactions=(secret,), truncated=True)
    assert secret[:5] not in record["excerpt"]


def test_public_output_write_failure_happens_after_owned_cleanup(public_simulation):
    class BrokenOutput:
        def write(self, value):
            result = json.loads(value)
            assert result["cleanup"]["complete"]
            raise BrokenPipeError("unit-output-closed")
    docker = PublicDocker()
    with pytest.raises(BrokenPipeError, match="unit-output-closed"):
        public.entry(["--run-fixed-public-fixture"], stdout=BrokenOutput(), runner=docker)
    assert not docker.containers and not docker.volumes and not list(public_simulation.iterdir())


@pytest.mark.parametrize("change", ["id", "already_running"])
def test_public_attach_refuses_changed_identity_or_started_pg_before_spawn(public_simulation, monkeypatch, change):
    run, docker = _public_owned_pg()
    try:
        info = docker.container(run.pg_id)
        if change == "id":
            run.owner.cloud_container_ids[run.names["pg"]] = "f" * 64
        else:
            info["State"].update(Status="running", Running=True)
        with pytest.raises(retained.RestoreFailure, match="fixture_postgres_(identity_changed|already_started)"):
            ORIGINAL_PUBLIC_OBSERVER(run, "unit-public-target-only")
        assert not run.owner.startup_observers
    finally:
        run.owner.cloud_container_ids[run.names["pg"]] = run.pg_id
        assert run.cleanup()["complete"]


def test_requested_observer_drains_queued_bytes_without_waiting_or_a_child():
    streams = []
    try:
        for byte in (b"a", b"b"):
            read_fd, write_fd = os.pipe()
            streams.append(os.fdopen(read_fd, "rb"))
            os.write(write_fd, byte * 3000)
            os.close(write_fd)
        event = threading.Event()
        event.set()
        process = SimpleNamespace(stdout=streams[0], stderr=streams[1], returncode=None)
        def stop():
            process.returncode = -9
        record = stack.collect_startup(process, stop=stop, stop_requested=event, summarize=cloud._startup_excerpt)
        assert record["captured_bytes"] == 6000 and record["capture_limit"] == "requested"
        assert len(record["excerpt"].encode()) == 4096 and record["observer_returncode"] == -9
        assert all(stream.closed for stream in streams)
    finally:
        for stream in streams:
            stream.close()


@pytest.mark.parametrize("target", [0, 1])
@pytest.mark.parametrize("variant", ["plain", "ansi", "truncated_ansi"])
@pytest.mark.parametrize("summary", ["public", "retained_lua"])
def test_startup_reassembles_each_stream_normalizes_then_redacts_interleaved_blocks(monkeypatch, target, variant, summary):
    secret = "unit-public-target-only"
    first = (b"FATAL: " if summary == "public" else b"init_by_lua error: ") + b"unit-public-"
    second = (b"\x1b[0m" if variant == "ansi" else b"") + b"target-only\n"
    if variant == "truncated_ansi":
        first += b"\x1b[0"
    other = 1 - target
    chunks = {target: [first, second, b""], other: [b"NOTICE: interleaved\n", b""]}
    order = [target, other, target, target, other]
    streams = [SimpleNamespace(fileno=lambda i=i: 100 + i, close=lambda: None) for i in (0, 1)]
    class Selector:
        def __init__(self):
            self.keys = {}
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def register(self, stream, events, data):
            self.keys[data] = SimpleNamespace(fd=stream.fileno(), fileobj=stream, data=data)
        def unregister(self, stream):
            self.keys.pop(stream.fileno() - 100)
        def get_map(self):
            return self.keys
        def select(self, timeout):
            return [(self.keys[order.pop(0)], 1)]
    monkeypatch.setattr(stack.selectors, "DefaultSelector", Selector)
    monkeypatch.setattr(stack.os, "set_blocking", lambda *args: None)
    monkeypatch.setattr(stack.os, "read", lambda fd, size: chunks[fd - 100].pop(0)[:size])
    process = SimpleNamespace(stdout=streams[0], stderr=streams[1], returncode=0)
    maximum = len(first) + len(chunks[other][0]) if variant == "truncated_ansi" else 65536
    record = stack.collect_startup(process, stop=lambda: None, redactions=(secret,), maximum_bytes=maximum,
                                   summarize=cloud._startup_excerpt if summary == "public" else None)
    excerpt = record["excerpt"] if summary == "public" else record["lua_cause"]["message"]
    assert secret not in excerpt and "unit-public-" not in excerpt
    assert "<redacted>" in excerpt and (("interleaved" in excerpt) == (summary == "public"))
    assert record["captured_bytes"] <= maximum <= 65536
    assert len(excerpt.encode()) <= 4096


@pytest.mark.parametrize("fault", ["popen_failure", "thread_start_failure", "controller_cancel"])
def test_public_entry_tracks_dispatched_start_and_cancel_reaps_observer_first(public_simulation, monkeypatch, fault):
    import select
    import signal
    original_handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    processes, events = [], []
    class Docker(PublicDocker):
        def __call__(self, argv, **kwargs):
            if argv[5] == "rm" and processes:
                assert not stack.psutil.pid_exists(processes[0].pid)
                events.append("container_remove")
            return super().__call__(argv, **kwargs)
    docker = Docker()
    monkeypatch.setattr(cloud, "_StartupObserver", ORIGINAL_PUBLIC_OBSERVER)
    def popen(argv, **kwargs):
        assert argv[5:7] == ["start", "--attach"] and len(argv) == 8
        assert "--sig-proxy" not in " ".join(argv)
        if fault == "popen_failure":
            raise OSError("UNIT-UNTRUSTED-DETAIL")
        program = ('import os,signal,time;signal.signal(signal.SIGTERM,lambda *a:os.write(2,b"FORWARDED_TERM"));'
                   'os.write(1,b"UNIT-READY");time.sleep(30)')
        process = UNIT_POPEN([sys.executable, "-I", "-B", "-c", program], **kwargs)
        processes.append(process)
        assert select.select([process.stdout], [], [], 3)[0]
        assert os.read(process.stdout.fileno(), 10) == b"UNIT-READY"
        docker.container(argv[-1])["State"].update(Running=True, Status="running")
        return process
    monkeypatch.setattr(retained.subprocess, "Popen", popen)
    if fault == "thread_start_failure":
        monkeypatch.setattr(cloud.threading.Thread, "start", lambda *a: (_ for _ in ()).throw(RuntimeError("UNIT-UNTRUSTED")))
    original_stop = cloud._FixedPGOwner.stop_startup_observer
    def stop(owner, process, created):
        original_stop(owner, process, created)
        events.append("observer_reaped")
    monkeypatch.setattr(cloud._FixedPGOwner, "stop_startup_observer", stop)
    def cancel(run):
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler) and handler != original_handlers[signal.SIGTERM]
        handler(signal.SIGTERM, None)  # Supervisor delivers only to controller; never to descendants.
    monkeypatch.setattr(public._FixedFixtureRun, "wait_ready", cancel)
    try:
        result = public.run_fixed_fixture(runner=docker)
        assert result["postgres_start_attempted"]
        assert result["postgres_start_dispatched"] == result["execution_performed"] == (fault != "popen_failure")
        assert result["status"] == "blocked" and result["cleanup"]["complete"] and result["cleanup_error"] is None
        assert result["primary_error"]["code"] == {"popen_failure": "fixture_operation_failed",
            "thread_start_failure": "fixture_startup_observer_start_failed", "controller_cancel": "fixture_backend_blocked"}[fault]
        assert not docker.containers and not docker.volumes and not list(public_simulation.iterdir())
        if processes:
            assert events.index("observer_reaped") < events.index("container_remove")
            assert processes[0].returncode == -signal.SIGKILL and not stack.psutil.pid_exists(processes[0].pid)
            assert "FORWARDED_TERM" not in result["startup_diagnostics"]["excerpt"]
        assert "UNIT-UNTRUSTED" not in json.dumps(result)
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            process.stdout.close()
            process.stderr.close()
    assert {sig: signal.getsignal(sig) for sig in original_handlers} == original_handlers


@pytest.mark.parametrize("fault,expected", [
    (None, None), ("owner", "fixture_volume_parent_owner_mode_rejected"),
    ("gid", "fixture_volume_parent_owner_mode_rejected"), ("mode", "fixture_volume_parent_owner_mode_rejected"),
    ("readonly", "fixture_volume_parent_not_writable"), ("parent_link", "fixture_volume_parent_not_directory"),
    ("existing_data", "fixture_existing_pgdata_refused"), ("dangling_data_link", "fixture_existing_pgdata_refused"),
    ("copy_up_contents", "fixture_copy_up_target_not_empty"), ("malformed", "fixture_layout_probe_rejected"),
    ("old_mount", "cloud_volume_mount_rejected"), ("wrong_volume", "cloud_volume_mount_rejected"),
    ("readonly_mount", "cloud_volume_mount_rejected"), ("extra_volume", "cloud_volume_mount_rejected"),
])
def test_public_parent_volume_layout_and_fail_closed_preflight(public_simulation, fault, expected):
    class LayoutDocker(PublicDocker):
        def annotate_container(self, value):
            super().annotate_container(value)
            if not value["Name"].endswith("-pg"):
                return
            self.pg = value["Id"]
            mount = value["Mounts"][0]
            if fault == "old_mount":
                mount["Destination"] = "/var/lib/postgresql/data"
            elif fault == "wrong_volume":
                mount["Name"] = "unit-foreign-volume"
            elif fault == "readonly_mount":
                mount["RW"] = False
            elif fault == "extra_volume":
                value["Mounts"].append(dict(Type="volume", Name="unit-anonymous", RW=True, Destination="/other"))
            elif fault == "copy_up_contents":
                self.count = 1

        def __call__(self, argv, **kwargs):
            if argv[5:] == ["exec", getattr(self, "probe", None), "sh", "-c", cloud.LAYOUT_PROBE]:
                self.calls.append(argv[5:])
                fields = ["105:106:755", "directory", "writable", "absent"]
                if fault in {"owner", "gid", "mode"}:
                    fields[0] = {"owner": "0:106:755", "gid": "105:0:755", "mode": "105:106:777"}[fault]
                if fault == "readonly":
                    fields[2] = "rejected"
                if fault == "parent_link":
                    fields[1] = "rejected"
                if fault in {"existing_data", "dangling_data_link"}:
                    fields[3] = "present"
                if fault == "malformed":
                    fields.append("untrusted-extra")
                return self.result(argv, "\n".join(fields) + "\n")
            result = super().__call__(argv, **kwargs)
            if argv[5] == "create" and self.flags(argv[5:], "--name")[0].endswith("-probe"):
                self.probe = result.stdout
            return result
    docker = LayoutDocker()
    result = public.run_fixed_fixture(runner=docker)
    assert not result["backend_qualified"]
    pg = next(args for args in docker.calls if args[0] == "create" and docker.flags(args, "--name")[0].endswith("-pg"))
    volume = next(args[-1] for args in docker.calls if args[:2] == ["volume", "create"])
    assert docker.flags(pg, "--mount") == ["type=volume,source=" + volume + ",target=/var/lib/postgresql"]
    probe = next(args for args in docker.calls if args[0] == "create" and docker.flags(args, "--name")[0].endswith("-probe"))
    assert docker.flags(probe, "--mount")[0].endswith("target=/work,volume-nocopy")
    assert "volume-nocopy" not in docker.flags(pg, "--mount")[0]
    assert all(docker.flags(args, "--user") == ["105:106"] and docker.flags(args, "--cap-drop") == ["ALL"]
               for args in (pg, probe))
    assert not any(any(value in args for value in ("chown", "chmod", "--privileged")) for args in docker.calls)
    if expected is None:
        assert result["status"] == "public_fixture_observed_not_qualified" and result["cleanup"]["complete"]
        assert result["layout_preflight"]["pgdata"] == "/var/lib/postgresql/data"
        assert result["layout_preflight"]["parent_uid"] == 105 and result["layout_preflight"]["pgdata_absent"]
    else:
        assert result["status"] == "blocked" and result["primary_error"]["code"] == expected
        assert not result["postgres_start_attempted"] and not result["execution_performed"]
        assert not any(args[0] == "start" and args[-1] == docker.pg for args in docker.calls)
        if fault in {"existing_data", "dangling_data_link", "copy_up_contents", "old_mount", "readonly_mount", "extra_volume"}:
            assert not result["cleanup"]["complete"] and docker.volumes
        elif fault == "wrong_volume":
            assert not result["cleanup"]["complete"] and docker.container(docker.pg) is not None
        else:
            assert result["cleanup"]["complete"] and not docker.volumes


@pytest.mark.parametrize("change", ["pg_target", "pg_volume", "pg_rw", "probe_target"])
def test_public_cleanup_rejects_mount_changes_against_creation_snapshot(public_simulation, change):
    run, docker = _public_owned_pg()
    info = docker.container(run.probe_id if change == "probe_target" else run.pg_id)
    mount = info["Mounts"][0]
    if change in {"pg_target", "probe_target"}:
        mount["Destination"] = "/var/lib/postgresql/data"
    elif change == "pg_volume":
        mount["Name"] = "unit-foreign-volume"
    else:
        mount["RW"] = False
    result = run.cleanup()
    assert not result["complete"] and docker.container(info["Id"]) is not None
    assert not any(args[0] == "rm" and args[-1] == info["Id"] for args in docker.calls)
    assert any(row.get("code") == "fixture_cleanup_mount_binding_rejected" for row in result["failure_diagnostics"])


@pytest.mark.parametrize("case", ["valid", "owner", "gid", "mode", "readonly", "no_search", "parent_link",
                                  "existing_data", "data_link", "copy_contents", "wrong_pgdata"])
def test_real_bash_layout_guard_uses_mocked_metadata_and_never_repairs_permissions(case):
    # Execute only this read-only guard with all filesystem metadata operations
    # mocked as shell functions. No actual container/image/path is accessed.
    shim = r'''
stat() {
    builtin test "$*" = '-c %u:%g:%a /var/lib/postgresql' || return 99
    printf '%s\n' "$UNIT_STAT"
}
find() {
    builtin test "$*" = '/var/lib/postgresql -mindepth 1 -maxdepth 1' || return 99
    if builtin test "$UNIT_CASE" = copy_contents; then printf '/unit-extra\n'; fi
}
test() {
    case "$1" in
      -d) builtin test "$2" = /var/lib/postgresql && return 0; return 99;;
      -w) builtin test "$2" = /var/lib/postgresql || return 99; builtin test "$UNIT_CASE" != readonly;;
      -x) builtin test "$2" = /var/lib/postgresql || return 99; builtin test "$UNIT_CASE" != no_search;;
      !) case "$2:$3" in
           -L:/var/lib/postgresql) builtin test "$UNIT_CASE" != parent_link;;
           -L:/var/lib/postgresql/data) builtin test "$UNIT_CASE" != data_link;;
           -e:/var/lib/postgresql/data) builtin test "$UNIT_CASE" != existing_data;;
           *) return 99;; esac;;
      *) builtin test "$@";;
    esac
}
'''
    metadata = {"owner": "0:106:755", "gid": "105:0:755", "mode": "105:106:777"}.get(case, "105:106:755")
    result = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-c", "set -euo pipefail\n" + shim +
        cloud.LAYOUT_GUARD + "printf VALID"], capture_output=True, text=True, timeout=3,
        env={"PATH": os.defpath, "UNIT_CASE": case, "UNIT_STAT": metadata,
             "PGDATA": "/other" if case == "wrong_pgdata" else "/var/lib/postgresql/data"})
    assert result.returncode == (0 if case == "valid" else 1)
    assert result.stdout == ("VALID" if case == "valid" else "")
    assert ("fixture_layout_guard_rejected" in result.stderr) == (case != "valid")
    assert not re.search(r"\b(chown|chmod|mkdir)\b", cloud.LAYOUT_GUARD)


def test_public_layout_keeps_pgdata_initdb_and_both_server_paths_aligned():
    root = retained.ROOT / "deployment/server-reference/vendor/supabase/pg15-image-defaults"
    config = (root / "postgresql.conf").read_text()
    entrypoint = (root / "docker-entrypoint.sh").read_text()
    assert re.search(r"^data_directory\s*=\s*'/var/lib/postgresql/data'", config, re.M)
    assert "mkdir -p \"$PGDATA\"" in entrypoint and "initdb --username=" in entrypoint
    assert 'pg_ctl -D "$PGDATA"' in entrypoint
    assert cloud.IMAGE_STARTUP == ["docker-entrypoint.sh", "postgres", "-D", "/etc/postgresql"]
    assert "PGDATA=/var/lib/postgresql/data" in Path(public.__file__).read_text()
    assert 'test "${PGDATA:-}" = /var/lib/postgresql/data' in cloud.LAYOUT_GUARD
    syntax = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-n"], input=cloud._bootstrap(),
                            text=True, capture_output=True, timeout=3, env={"PATH": os.defpath})
    assert syntax.returncode == 0, syntax.stderr


def test_private_caller_uses_shared_parent_destination_after_mock_admission(simulation, packet):
    proof, _ = simulation
    docker = FakeDocker()
    run = cloud.CloudDockerRun(packet, cloud.admit(packet, proof), admission=proof, runner=docker)
    try:
        run._bind_images()
        run.volume = run.owner.create_owned_volume()
        run.pg_id = run.create_container("pg", retained.SUPABASE_DIAGNOSTIC_IMAGE, PG_IMAGE_ID, startup=STARTUP)
        created = next(args for args in docker.calls if args[0] == "create")
        assert docker.flags(created, "--mount") == ["type=volume,source=" + run.volume + ",target=/var/lib/postgresql"]
        assert docker.container(run.pg_id)["Config"]["Env"] == ["PGDATA=/var/lib/postgresql/data"]
    finally:
        assert run.cleanup()["complete"]


def test_shared_backend_preserves_public_runtime_identity_without_reverse_import():
    import ast
    plan = public.preparation()
    assert plan["bootstrap_sha256"] == "a3f3f99d6a7aa05061f8ba81ba3d462187d5f0f3cc98cc2d631add240a75ea38"
    assert plan["candidate_startup_sha256"] == "77aec067ca58efc82b223e99b94e8ccfbf5364e679928320a533badb61373ff0"
    assert public._FixedFixtureRun._bind_images is cloud._FixedPGRun._bind_images
    assert public._FixedFixtureRun._check_public_layout is cloud._FixedPGRun._check_public_layout
    tree = ast.parse(Path(cloud.__file__).read_text())
    assert not any(isinstance(n, ast.ImportFrom) and any(alias.name == "cloud_backend_fixture" for alias in n.names)
                   or isinstance(n, ast.Import) and any("cloud_backend_fixture" in alias.name for alias in n.names)
                   for n in ast.walk(tree))


def test_closed_shared_private_gate_precedes_runtime_reads_signals_and_inputs(monkeypatch, packet):
    limits, proof = cloud.policy(packet), admission(packet)
    monkeypatch.setattr(cloud, "ACCEPTED_ADMISSION_SHA256", None)
    def forbidden(*args, **kwargs):
        pytest.fail("unadmitted shared private backend performed a side effect")
    for name in ("_runtime_identity", "_bootstrap", "private_directory", "_cancel_signals"):
        monkeypatch.setattr(cloud, name, forbidden)
    monkeypatch.setattr(retained, "_default_secret", forbidden)
    monkeypatch.setattr(retained, "_diagnostic_record", forbidden)
    monkeypatch.setattr(retained.subprocess, "Popen", forbidden)
    result = cloud.execute(packet, proof, apply=True, runner=forbidden)
    assert result["primary_error"]["code"] == "cloud_execution_not_qualified"
    assert result["cleanup_error"] is None and result["cleanup"]["complete"]
    with pytest.raises(retained.RestoreFailure, match="cloud_execution_not_qualified"):
        cloud.CloudDockerRun(packet, limits, admission=proof, runner=forbidden)
    assert cloud.execute(packet, runner=forbidden)["status"] == "planned_not_admitted"
    assert cloud.entry(["--request-sha256", "a" * 64, "--apply"], stdout=StringIO(), runner=forbidden) == 2


@pytest.mark.parametrize("change,expected", [
    ("v1_request", "cloud_request_rejected"), ("v1_admission", "cloud_explicit_admission_required"),
    ("missing_runtime", "cloud_request_rejected"), ("wrong_runtime", "cloud_runtime_startup_binding_rejected"),
    ("wrong_vendor", "cloud_startup_binding_rejected"),
])
def test_old_or_unbound_private_approval_is_rejected_before_paths(monkeypatch, packet, change, expected):
    if change == "v1_request":
        packet["schema"] = "costflow.cloud_disk_restore_request.v1"
        del packet["runtime_startup_sha256"]
    elif change == "missing_runtime":
        del packet["runtime_startup_sha256"]
    elif change == "wrong_runtime":
        packet["runtime_startup_sha256"] = "f" * 64
    elif change == "wrong_vendor":
        packet["image_startup_sha256"] = "f" * 64
    proof = admission(packet)
    if change == "v1_admission":
        proof["schema"] = "costflow.cloud_disk_restore_admission.v1"
    monkeypatch.setattr(cloud, "ACCEPTED_ADMISSION_SHA256", cloud.fingerprint(proof))
    def forbidden(*args, **kwargs):
        pytest.fail("old approval reached private inputs, resources or cancellation handlers")
    monkeypatch.setattr(cloud, "private_directory", forbidden)
    monkeypatch.setattr(cloud, "_cancel_signals", forbidden)
    monkeypatch.setattr(retained, "_default_secret", forbidden)
    result = cloud.execute(packet, proof, apply=True, runner=forbidden)
    assert result["primary_error"]["code"] == expected and result["cleanup"]["complete"]
    assert not result["execution_performed"]


def test_shared_private_flow_keeps_limits_serial_order_and_request_identity(simulation, packet, monkeypatch):
    proof, runs = simulation
    before, events = cloud.canonical(packet), []
    original_layout = cloud._FixedPGRun._check_public_layout
    original_ready = cloud._FixedPGRun.wait_ready
    observer = cloud._StartupObserver
    class Docker(FakeDocker):
        def __call__(self, argv, **kwargs):
            if "pg_restore" in argv:
                events.append("restore")
            return super().__call__(argv, **kwargs)
    docker = Docker()
    def layout(run):
        events.append("layout")
        assert docker.container(run.pg_id)["State"]["Running"] is False
        return original_layout(run)
    def decode(run):
        events.append("decode")
        assert run.pg_id is None
        assert run.limits["pg_memory_bytes"] == 2048 * MIB
        assert run.limits["pgdata_bytes"] == 12 * GIB and run.limits["decode_bytes"] == 5 * GIB
        assert run.limits["total_seconds"] == 1800 and run.limits["cleanup_seconds"] == 90
        assert run.limits["decode_seconds"] == 180
        assert run.run_root.parent == runs and run.run_root.name.startswith("costflow-private-restore-")
        assert run.run_root.stat().st_mode & 0o777 == 0o700
        run.write_file(run.directory / "decoded.dump", PAYLOAD)
    def attach(run, password):
        events.append("attach")
        return observer(run, password)
    def ready(run):
        events.append("ready")
        return original_ready(run)
    monkeypatch.setattr(cloud._FixedPGRun, "_check_public_layout", layout)
    monkeypatch.setattr(cloud.CloudDockerRun, "decode", decode)
    monkeypatch.setattr(cloud, "_StartupObserver", attach)
    monkeypatch.setattr(cloud._FixedPGRun, "wait_ready", ready)
    result = cloud.execute(packet, proof, apply=True, runner=docker)
    assert result["status"] == "bounded_restore_readback_completed_not_qualified", result
    assert events == ["decode", "layout", "attach", "ready", "restore"]
    assert cloud.canonical(packet) == before
    assert result["runtime_identity"]["startup_sha256"] == packet["runtime_startup_sha256"]
    assert result["runtime_identity"]["requires_new_private_admission"]
    pg = next(args for args in docker.calls if args[0] == "create" and docker.flags(args, "--name")[0].endswith("-pg"))
    assert docker.flags(pg, "--memory") == docker.flags(pg, "--memory-swap") == [str(2048 * MIB)]
    assert docker.flags(pg, "--pids-limit") == ["64"] and docker.flags(pg, "--cap-drop") == ["ALL"]
    actual = docker.flags(pg, "--entrypoint") + pg[pg.index(retained.SUPABASE_DIAGNOSTIC_IMAGE) + 1:]
    assert result["runtime_identity"]["actual_argv_sha256"] == cloud.fingerprint(actual)
    assert result["primary_error"] is result["cleanup_error"] is None and result["cleanup"]["complete"]
    assert not any(result[key] for key in ("ready", "execution_supported", "restore_admitted", "complete_recovery_qualified", "application_restore_qualified"))
    assert not docker.volumes and not docker.containers and not list(runs.iterdir())


@pytest.mark.parametrize("fault", ["owner", "existing_data"])
def test_private_layout_failure_after_decode_never_starts_pg(simulation, packet, monkeypatch, fault):
    proof, _ = simulation
    decoded = []
    original_decode = cloud.CloudDockerRun.decode
    class Docker(FakeDocker):
        def __call__(self, argv, **kwargs):
            result = super().__call__(argv, **kwargs)
            if argv[5] == "create" and self.flags(argv[5:], "--name")[0].endswith("-pg") and fault == "existing_data":
                self.count = 1
            if argv[-1] == cloud.LAYOUT_PROBE and fault == "owner":
                result.stdout = "0:0:755\ndirectory\nrejected\nabsent\n"
            return result
    def forbidden(*args, **kwargs):
        pytest.fail("private layout rejection reached startup")
    def decode(run):
        assert run.pg_id is None
        original_decode(run)
        decoded.append(True)
    monkeypatch.setattr(cloud.CloudDockerRun, "decode", decode)
    monkeypatch.setattr(cloud, "_StartupObserver", forbidden)
    docker = Docker()
    result = cloud.execute(packet, proof, apply=True, runner=docker)
    assert result["primary_error"]["stage"] == "pg_layout_preflight"
    assert result["primary_error"]["code"] == ("fixture_volume_parent_owner_mode_rejected" if fault == "owner" else "fixture_copy_up_target_not_empty")
    assert not result["execution_performed"] and not result["postgres_start_attempted"]
    assert decoded == [True]
    assert result["cleanup"]["complete"] == (fault == "owner")


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_private_early_exit_keeps_primary_and_cleanup_separate(simulation, packet, cleanup_fails):
    proof, _ = simulation
    class Docker(FakeDocker):
        def __call__(self, argv, **kwargs):
            result = super().__call__(argv, **kwargs)
            if argv[5] == "start" and self.container(argv[-1])["Name"].endswith("-pg"):
                self.container(argv[-1])["State"].update(Status="exited", Running=False, ExitCode=1, OOMKilled=False)
                if cleanup_fails:
                    self.failure = "container_remove"
            return result
    result = cloud.execute(packet, proof, apply=True, runner=Docker())
    assert result["primary_error"]["code"] == "fixture_postgres_exited_before_ready"
    assert result["postgres_state"]["exit_code"] == 1 and not result["postgres_state"]["oom_killed"]
    assert result["cleanup"]["complete"] is not cleanup_fails
    assert (result["cleanup_error"] is not None) == cleanup_fails
    if cleanup_fails:
        assert result["error_code"] == "cloud_owned_cleanup_unverified"


@pytest.mark.parametrize("store", ["classic", "containerd"])
@pytest.mark.parametrize("wrong_id", [False, True])
def test_private_store_specific_ids_are_bound_without_mutating_request(simulation, packet, monkeypatch, store, wrong_id):
    if store == "containerd":
        packet["image_id"] = "sha256:" + cloud.IMAGE_RECORDS["pg"][1][1]
        packet["probe_image_id"] = "sha256:" + cloud.IMAGE_RECORDS["probe"][1][1]
    if wrong_id:
        packet["image_id"] = "sha256:" + "f" * 64
    proof = admission(packet)
    monkeypatch.setattr(cloud, "ACCEPTED_ADMISSION_SHA256", cloud.fingerprint(proof))
    directory = cloud.INPUT_ROOT / cloud.fingerprint(packet)
    directory.mkdir(mode=0o700, exist_ok=True)
    before = cloud.canonical(packet)
    docker = FakeDocker(store=store)
    result = cloud.execute(packet, proof, apply=True, runner=docker)
    assert cloud.canonical(packet) == before
    assert result["cleanup"]["complete"]
    if wrong_id:
        assert result["primary_error"]["code"] == "cloud_cached_image_binding_rejected"
        assert not any(args[:2] == ["volume", "create"] for args in docker.calls)
    else:
        assert result["status"] == "bounded_restore_readback_completed_not_qualified", result


@pytest.fixture
def private_workflow_clock(monkeypatch):
    """Fake controller time with the real offline worksheet and migrated packet."""
    now = [100.25]
    monkeypatch.setattr(cloud.time, "monotonic", lambda: now[0])
    return now


@pytest.mark.parametrize("hash_decode_seconds", [(0.125, 0.75, 0.25, 0.5),
                                                  (11.3, 2.4, 180.0, 17.9),
                                                  (60.125, 7.25, 180.0, 100.5)])
def test_private_pg_expiry_is_sampled_after_decode_and_all_hashes(
        simulation, packet, monkeypatch, private_workflow_clock, hash_decode_seconds):
    import math
    now = private_workflow_clock
    proof, runs = simulation
    events, created_at, cutoffs, starts = [], [], [], []
    observer = cloud._StartupObserver
    original_layout = cloud._FixedPGRun._check_public_layout
    class Docker(FakeDocker):
        def __call__(self, argv, **kwargs):
            args = argv[5:]
            if args[0] == "create" and self.flags(args, "--name")[0].endswith("-pg"):
                events.append("create")
                created_at.append(now[0])
            return super().__call__(argv, **kwargs)
    docker = Docker()
    def decode(run):
        cutoffs.append(run.deadline - run.limits["cleanup_seconds"])
        for phase, elapsed in zip(("source_hash", "decoder_hash", "decode", "result_hash"), hash_decode_seconds, strict=True):
            assert run.pg_id is None and not any(c["Name"].endswith("-pg") for c in docker.containers.values())
            events.append(phase)
            now[0] += elapsed
            run.check_work()  # Owned probe/volume resource checks remain available.
        run.write_file(run.directory / "decoded.dump", PAYLOAD)
    def layout(run):
        events.append("layout")
        assert docker.container(run.pg_id)["State"]["Running"] is False
        now[0] += 2.125  # This residual scheduling/layout interval is not a hard realtime guarantee.
        return original_layout(run)
    def attach(run, password):
        events.append("attach")
        starts.append(now[0])
        return observer(run, password)
    monkeypatch.setattr(cloud.CloudDockerRun, "decode", decode)
    monkeypatch.setattr(cloud._FixedPGRun, "_check_public_layout", layout)
    monkeypatch.setattr(cloud, "_StartupObserver", attach)
    result = cloud.execute(packet, proof, apply=True, runner=docker)
    assert result["status"] == "bounded_restore_readback_completed_not_qualified", result
    assert events == ["source_hash", "decoder_hash", "decode", "result_hash", "create", "layout", "attach"]
    pg = next(a for a in docker.calls if a[0] == "create" and docker.flags(a, "--name")[0].endswith("-pg"))
    seconds = int(pg[pg.index("--kill-after=5s") + 1].removesuffix("s"))
    assert created_at == [pytest.approx(100.25 + sum(hash_decode_seconds))]
    assert seconds == math.floor(cutoffs[0] - created_at[0]) - 5
    assert created_at[0] + seconds + 5 <= cutoffs[0]
    assert 0 <= cutoffs[0] - (created_at[0] + seconds + 5) < 1
    assert starts[0] > created_at[0]  # No assertion equates create-time sampling with actual daemon start.
    assert result["policy"]["total_seconds"] == 1800 and result["policy"]["cleanup_seconds"] == 90
    assert result["primary_error"] is result["cleanup_error"] is None and result["cleanup"]["complete"]
    assert not docker.containers and not docker.volumes and not list(runs.iterdir())


@pytest.mark.parametrize("failure_at", ["source_hash", "decode", "result_hash", "layout", "kill_grace"])
def test_private_decode_or_layout_deadline_never_dispatches_pg_start(
        simulation, packet, monkeypatch, private_workflow_clock, failure_at):
    now = private_workflow_clock
    proof, runs = simulation
    original_layout = cloud._FixedPGRun._check_public_layout
    def decode(run):
        assert run.pg_id is None
        for phase in ("source_hash", "decode", "result_hash"):
            if phase == failure_at:
                now[0] = run.deadline - run.limits["cleanup_seconds"] + 0.125
            run.check_work()
        if failure_at == "kill_grace":
            now[0] = run.deadline - run.limits["cleanup_seconds"] - 5.875
        run.write_file(run.directory / "decoded.dump", PAYLOAD)
    def layout(run):
        now[0] = run.deadline - run.limits["cleanup_seconds"] + 0.125
        return original_layout(run)
    monkeypatch.setattr(cloud.CloudDockerRun, "decode", decode)
    if failure_at == "layout":
        monkeypatch.setattr(cloud._FixedPGRun, "_check_public_layout", layout)
    monkeypatch.setattr(cloud, "_StartupObserver", lambda *a, **k: pytest.fail("expired workflow reached PG attach"))
    docker = FakeDocker()
    result = cloud.execute(packet, proof, apply=True, runner=docker)
    assert result["status"] == "blocked" and not result["execution_performed"]
    assert result["primary_error"]["code"] == ("cloud_intrinsic_expiry_budget_exhausted" if failure_at == "kill_grace" else "cloud_deadline_exhausted")
    assert result["primary_error"]["stage"] == ("pg_layout_preflight" if failure_at == "layout" else
                                                 "create_postgres" if failure_at == "kill_grace" else "decode")
    assert not result["postgres_start_attempted"] and not result["postgres_start_dispatched"]
    assert result["cleanup"]["complete"] and result["cleanup_error"] is None
    assert not docker.containers and not docker.volumes and not list(runs.iterdir())

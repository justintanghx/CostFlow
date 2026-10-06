"""Whole-controller and cleanup contracts. All Docker calls here are model-only."""
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import phase9_synthetic_api_rehearsal as rt
from scripts import real_auth_stack as owners
from scripts import ten_service_cloud_ci as mod

RUN = "e" * 32
BASE, ACQUIRED, CHILD, FOREIGN = ("sha256:" + c * 64 for c in "1234")


def image(identity, *, parent="", owner=None, tags=()):
    return {"Id": identity, "Parent": parent, "RepoTags": list(tags), "RepoDigests": [],
        "Config": {"Labels": {mod.LABEL: owner} if owner else {}}, "Size": 1024,
        "Os": "linux", "Architecture": "amd64"}


def pull(identity=ACQUIRED, reference="fixture:base", completed=True):
    return {"image_id": identity, "reference": reference, "completed": completed}


def graph():
    return {BASE: image(BASE), ACQUIRED: image(ACQUIRED, parent=BASE, tags=["fixture:base"]),
        CHILD: image(CHILD, parent=ACQUIRED, owner=RUN, tags=["costflow-ten-" + RUN + "-business_api:synthetic"])}


def test_new_acquired_base_is_included_before_preserved_baseline_ancestor():
    value = mod.image_cleanup_plan(graph(), {BASE}, [pull()], RUN)
    assert value["order"] == [CHILD, ACQUIRED] and value["protected"] == []


@pytest.mark.parametrize("reference", ["foreign_child", "foreign_container", "foreign_tag"])
def test_shared_images_and_their_ancestors_are_preserved(reference):
    images, containers = graph(), []
    if reference == "foreign_child":
        images[FOREIGN] = image(FOREIGN, parent=ACQUIRED)
    elif reference == "foreign_container":
        containers = [ACQUIRED]
    else:
        images[ACQUIRED]["RepoTags"].append("foreign:alias")
    plan = mod.image_cleanup_plan(images, {BASE}, [pull()], RUN, containers)
    assert plan["order"] == [CHILD] and plan["protected"] == [ACQUIRED]


@pytest.mark.parametrize("bad", ["baseline_owner", "baseline_pull", "unbound_parent", "cycle"])
def test_unknown_or_baseline_ancestry_cannot_be_deleted(bad):
    images, manifest = graph(), [pull()]
    if bad == "baseline_owner":
        images[BASE]["Config"]["Labels"][mod.LABEL] = RUN
    elif bad == "baseline_pull":
        manifest.append(pull(BASE))
    elif bad == "unbound_parent":
        images[CHILD]["Parent"] = FOREIGN
    else:
        images[ACQUIRED]["Parent"] = CHILD
    with pytest.raises(mod.Blocked):
        mod.image_cleanup_plan(images, {BASE}, manifest, RUN)


class ModelDocker:
    def __init__(self, metadata, fail):
        self.metadata, self.fail, self.owner = metadata, fail, None
        self.images = {BASE: image(BASE, tags=["preserved:baseline"])}
        self.removed, self.events = [], []
        self.refs = {row["frozen_ref"]: "sha256:" + row["config_sha256"] for row in metadata["images"]}
        self.refs.update({row["immutable_ref"]: row["image_id"] for row in metadata["python_base_images"]})

    def command(self, argv, **kw):
        args = argv[1:]
        if argv[0] == "git":
            return subprocess.CompletedProcess(argv, int(self.fail == "source_archive"), b"synthetic archive", "")
        if args[:2] == ["--host", "unix:///var/run/docker.sock"]:
            args = args[2:]
        self.events.append(tuple(args))
        if args[0] == "info":
            raw = json.dumps({"Driver": "overlay2", "DriverStatus": [], "NCPU": 2})
        elif args[:2] == ["image", "ls"]:
            raw = "\n".join(self.images)
        elif args[0] in {"container", "volume", "network"} and args[1] == "ls":
            raw = ""
        elif args[:2] == ["image", "inspect"]:
            identity = args[-1]
            if "--format" not in args:
                identity = args[2]
            row = self.images.get(identity) or next((row for row in self.images.values()
                if identity in row["RepoTags"] + row["RepoDigests"]), None)
            if row is None:
                return subprocess.CompletedProcess(argv, 1, "", "Error response from daemon: No such image: " + identity)
            raw = json.dumps(row if "--format" in args else [row])
        elif args[0] == "pull":
            reference, identity = args[-1], self.refs[args[-1]]
            row = image(identity)
            row["RepoDigests"] = [reference]
            self.images[identity] = row
            if self.fail == "pg_pull" and identity == rt.TEN_PG_ID:
                raise mod.Blocked("fixture_pg_pull_failed")
            if self.fail == "auth_pull" and identity == rt.TEN_VENDOR_IDS["auth"]:
                raise mod.Blocked("fixture_auth_pull_failed")
            raw = ""
        elif args[:2] == ["image", "rm"]:
            assert "--no-prune" in args and "--force" not in args
            identity = args[-1]
            assert identity != BASE and not any(row["Parent"] == identity for row in self.images.values())
            if self.fail == "cleanup_reserve":
                old = self.owner.cleanup_monitor.floor
                self.owner.cleanup_monitor.floor = 99 * mod.GIB
                try:
                    self.owner.cleanup_monitor.sample()
                except mod.Blocked:
                    pass
                self.owner.cleanup_monitor.floor = old
            elif self.fail == "cleanup_gap":
                self.owner.cleanup_monitor.values[0]["elapsed_seconds"] = -10
            elif self.fail == "cleanup_deadline":
                self.owner.deadline = time.monotonic() - 0.1
            assert self.owner.cleanup_monitor.thread.is_alive()
            self.images.pop(identity)
            self.removed.append(identity)
            raw = ""
        else:
            pytest.fail("unexpected model command: " + str(args))
        return subprocess.CompletedProcess(argv, 0, raw, "")


@pytest.mark.parametrize("root,seconds,memory,cpu,verified,driver,reason", [
    (13146099712, 1300, 6 * mod.GIB, 2000, True, "overlay2", "initial_root_disk_insufficient"),
    (13 * mod.GIB - 1, 1169, 6 * mod.GIB, 2000, True, "overlay2", "initial_root_disk_insufficient"),
    (20 * mod.GIB - 1, 1300, 6 * mod.GIB, 2000, True, "overlay2", "complete_chain_root_disk_insufficient"),
    (20 * mod.GIB, 1169, 6 * mod.GIB, 2000, True, "overlay2", "initial_time_budget_insufficient"),
    (20 * mod.GIB, 1300, 4544 * mod.MIB - 1, 2000, True, "overlay2", "initial_memory_insufficient"),
    (20 * mod.GIB, 1300, 6 * mod.GIB, None, False, "overlay2", "initial_cpu_hierarchy_unverified"),
    (20 * mod.GIB, 1300, 6 * mod.GIB, 1999, True, "overlay2", "initial_cpu_insufficient"),
    (20 * mod.GIB, 1300, 6 * mod.GIB, 2000, True, "vfs", "cow_driver_required"),
])
def test_preflight_failure_records_actual_limits_and_prints_reason_before_acquisition(
        monkeypatch, tmp_path, capsys, root, seconds, memory, cpu, verified, driver, reason):
    engine = ModelDocker({"images": [], "python_base_images": []}, None)
    recovery = SimpleNamespace(memory_headroom=lambda: {"effective_available_bytes": memory})
    monkeypatch.setattr(mod.shutil, "disk_usage", lambda _: SimpleNamespace(free=root))
    monkeypatch.setattr(rt, "ten_service_cpu_headroom", lambda **kw: {
        "effective_millicores": cpu, "hierarchy_complete": verified})
    monkeypatch.setattr(mod, "verify_source", lambda *a: None)
    monkeypatch.setattr(mod, "load_runtime", lambda *a: (rt, recovery, owners))
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("CF_TEN_ABSOLUTE_DEADLINE", str(time.monotonic() + seconds))
    review = {"CF_SOURCE_SHA": "a" * 40, "CF_SOURCE_TREE": "b" * 40, "CF_CONSTRUCTION_SHA": "c" * 40}
    actual = mod.Acquisition
    def construct(*args):
        owner = actual(*args)
        engine.owner = owner
        def command(argv, **kw):
            result = engine.command(argv, **kw)
            if "info" in argv:
                result.stdout = json.dumps({"Driver": driver, "DriverStatus": [], "NCPU": 2})
            return result
        owner.command = owner.owner.runner = command
        owner.runtime_metadata = lambda: None
        return owner
    monkeypatch.setattr(mod, "Acquisition", construct)
    private, public = tmp_path / "private", tmp_path / "public"
    private.mkdir(mode=0o700)
    public.mkdir(mode=0o700)
    assert mod.run(rt.ROOT, private, public, review) == 1
    record = json.loads((public / "summary.json").read_bytes())
    entry = record["capacity_observations"]["entry"]
    output = capsys.readouterr().out
    assert record["failure"] == reason and record["failed_stage"] == "preflight"
    assert entry["root_available_bytes"] == root and entry["root_required_bytes"] == 20 * mod.GIB
    assert entry["root_deficit_bytes"] == max(0, 20 * mod.GIB - root)
    assert entry["seconds_remaining"] <= seconds and entry["seconds_required"] == 1170
    assert "reason=" + reason in output and "root_available_bytes=" + str(root) in output
    assert record["cleanup"]["complete"] is True and record["cleanup"]["images"]["removed_count"] == 0
    assert record["native_ten_service_qualified"] is False and record["runtime"] is None
    assert engine.events == [("info", "--format", "{{json .}}")]
    assert not engine.owner.cleanup_monitor.thread.is_alive()
    if reason in {"initial_root_disk_insufficient", "initial_time_budget_insufficient", "cow_driver_required"}:
        assert "available_memory_bytes" not in entry and "cpu_millicores" not in entry


@pytest.mark.parametrize("failure", [None, "pg_pull", "auth_pull", "helpers", "source_archive", "build",
    "post_pg_observation", "runtime_observation", "runtime_exception", "runtime_failed", "runtime_unqualified",
    "post_runtime_journal", "cleanup_reserve", "cleanup_gap", "cleanup_deadline", "cleanup_exception", "pending_signal",
    "pg_cache_hit", "post_pg_growth", "runtime_metadata_exception"])
def test_actual_controller_routes_close_owned_images_and_never_promote_failure(monkeypatch, tmp_path, failure, request):
    capacity_path = failure in {"pg_cache_hit", "post_pg_growth"}
    if capacity_path and tmp_path.stat().st_dev != Path("/").stat().st_dev:
        parent = Path(os.environ.get("COSTFLOW_TEST_ROOT_DEVICE_DIR", str(rt.ROOT.parent)))
        assert parent.is_absolute() and parent.resolve() == parent and not parent.is_symlink()
        assert parent.stat().st_dev == Path("/").stat().st_dev and os.access(parent, os.W_OK)
        tmp_path = Path(tempfile.mkdtemp(prefix="costflow-capacity-chain-fixture-", dir=parent))
    metadata = json.loads((rt.ROOT / "docs/rehearsal/ten-service-runner-admission-20261005/image-metadata.json").read_bytes())
    engine = ModelDocker(metadata, failure)
    if failure == "pg_cache_hit":
        engine.images[rt.TEN_PG_ID] = image(rt.TEN_PG_ID)
        engine.images[rt.TEN_PG_ID]["RepoDigests"] = [rt.TEN_PG_REF]
    space = {"free": mod.CAPACITY_TARGET}
    original_command = engine.command
    def command(argv, **kwargs):
        result = original_command(argv, **kwargs)
        if failure == "post_pg_growth" and argv[1:2] == ["pull"] and argv[-1] == rt.TEN_PG_REF:
            space["free"] -= 8 * mod.GIB  # Modeled external/cold-pull growth violates the retained5GiB guard.
        return result
    engine.command = command
    recovery = SimpleNamespace(memory_headroom=lambda: {"effective_available_bytes": 6 * mod.GIB})
    monkeypatch.setattr(mod.shutil, "disk_usage", lambda _: SimpleNamespace(free=space["free"]))
    monkeypatch.setattr(rt, "ten_service_cpu_headroom", lambda **kw: {"effective_millicores": 2000, "hierarchy_complete": True})
    monkeypatch.setattr(mod, "verify_source", lambda *a: None)
    monkeypatch.setattr(mod, "load_runtime", lambda *a: (rt, recovery, owners))
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("CF_TEN_ABSOLUTE_DEADLINE", str(time.monotonic() + (1440 if capacity_path else 1300)))
    monkeypatch.setattr(mod.signal, "sigpending", lambda: {signal.SIGTERM} if failure == "pending_signal" else set())
    review = {"CF_SOURCE_SHA": "a" * 40, "CF_SOURCE_TREE": "b" * 40, "CF_CONSTRUCTION_SHA": "c" * 40,
        "CF_ZERO_SPEND_EVIDENCE_SHA256": "d" * 64, "CF_INCLUDED_MINUTES": "25"}
    observations = 0
    def observe(**kw):
        nonlocal observations
        observations += 1
        if failure == ("post_pg_observation" if observations == 1 else "runtime_observation"):
            raise rt.smoke.SmokeFailure("fixture_observation_failed")
        return dict(schema="costflow.ten-service.observation.v1", observed_at=datetime.now(UTC).isoformat(),
            repository="justintanghx/CostFlow", github_run_id="123", github_job="postgres-linux", source_dirty=False,
            source_commit="a" * 40, source_tree="b" * 40, storage_driver="overlay2", snapshotter_type=None,
            same_filesystem=True, root_available_bytes=space["free"], available_memory_bytes=6 * mod.GIB,
            cpu_millicores=2000, cached_pg=dict(id=rt.TEN_PG_ID, repo_digests=[rt.TEN_PG_REF], os="linux", architecture="amd64"))
    monkeypatch.setattr(rt, "ten_service_observation", observe)
    def runtime(request, *a, **kw):
        assert set(request["admission"]["images"]) == set(rt.TEN_LIMITS)
        if failure == "runtime_exception":
            raise RuntimeError("private_fixture_exception_never_publish")
        return {"status": "failed" if failure == "runtime_failed" else "passed",
                "ten_service_qualified": failure != "runtime_unqualified"}
    monkeypatch.setattr(rt, "ten_service_execute", runtime)
    actual = mod.Acquisition
    def construct(*args):
        owner = actual(*args)
        engine.owner, owner.command, owner.owner.runner = owner, engine.command, engine.command
        owner.runtime_metadata = lambda: None
        if failure == "runtime_metadata_exception":
            owner.runtime_metadata = lambda: (_ for _ in ()).throw(ValueError("private_metadata_exception"))
        def helpers():
            if failure == "helpers":
                raise mod.Blocked("fixture_helper_failed")
            return {}
        owner.helpers = helpers
        def build(service, base, archive):
            if failure == "build":
                raise mod.Blocked("fixture_build_failed")
            identity = "sha256:" + {"business_api": "a", "admin_service": "b", "ai_gateway": "c"}[service] * 64
            tag = "costflow-ten-" + owner.run_id + "-" + service + ":synthetic"
            engine.images[identity] = image(identity, parent=engine.refs[base], owner=owner.run_id, tags=[tag])
            return dict(id=identity, platform="linux/amd64", cache_readback=True, declared_volumes=[], size_bytes=1024,
                source_commit=review["CF_SOURCE_SHA"], source_tree=review["CF_SOURCE_TREE"], source_archive_sha256=archive,
                build_recipe_sha256="1" * 64, dependency_inventory_sha256="2" * 64)
        owner.build = build
        original = owner.journal
        failed = False
        def journal():
            nonlocal failed
            if failure == "post_runtime_journal" and owner.runtime_result is not None and not failed:
                failed = True
                raise mod.Blocked("fixture_post_runtime_journal_failed")
            original()
        owner.journal = journal
        if failure == "cleanup_exception":
            owner.cleanup = lambda: (_ for _ in ()).throw(RuntimeError("private_cleanup_exception"))
        return owner
    monkeypatch.setattr(mod, "Acquisition", construct)
    private, public = tmp_path / "private", tmp_path / "public"
    private.mkdir(mode=0o700)
    public.mkdir(mode=0o700)
    source = rt.ROOT
    if capacity_path:
        # Source identity/loading/builds are already explicit models in this
        # test. Their source directory must still satisfy the real device gate.
        source = tmp_path / "source"
        source.mkdir(mode=0o700)
        metadata_path = Path("docs/rehearsal/ten-service-runner-admission-20261005/image-metadata.json")
        (source / metadata_path).parent.mkdir(parents=True)
        shutil.copyfile(rt.ROOT / metadata_path, source / metadata_path)
        (tmp_path / "control/scripts").mkdir(parents=True)
        with monkeypatch.context() as early:
            early.setenv("GITHUB_WORKSPACE", str(tmp_path))
            early.setenv("CF_BOOTSTRAP_COMPLETED", "true")
            early.setattr(mod, "__file__", str(tmp_path / "control/scripts/ten_service_cloud_ci.py"))
            early.setattr(mod.subprocess, "check_output", lambda *a, **k: "e" * 40)
            early.setattr(mod.resource, "setrlimit", lambda *a: None)  # Isolate pytest's process; real limit cases retained.
            def info(argv, **kwargs):
                assert argv[-3:] == ["info", "--format", "{{json .}}"]
                kwargs["stdout"].write(json.dumps({"Driver": "overlay2", "NCPU": 2, "MemTotal": 6 * mod.GIB,
                    "DockerRootDir": str(tmp_path)}).encode())
                return SimpleNamespace(returncode=0)
            early.setattr(mod.subprocess, "run", info)
            early.setattr(mod.storage, "literal_tree_inventory", lambda *a, **k: pytest.fail("no-op reached SDK"))
            early.setattr(mod, "SDK_ROOT", tmp_path / "sdk-must-not-open")
            assert mod.prepare_capacity(source, private, public, review) == 0
        prepared = json.loads((public / "summary.json").read_bytes())
        assert prepared["capacity_preparation"]["reclamation_required"] is False
        assert prepared["capacity_preparation"]["selected"] == [] and prepared["native_ten_service_qualified"] is False
    old_handler = signal.getsignal(signal.SIGTERM)
    code = mod.run(source, private, public, review)
    record = json.loads((public / "summary.json").read_bytes())
    passed = failure in {None, "pg_cache_hit"}
    assert code == int(not passed) and record["native_ten_service_qualified"] is passed
    assert signal.getsignal(signal.SIGTERM) == old_handler
    assert "private_fixture_exception" not in (public / "summary.json").read_text()
    if failure != "cleanup_exception":
        baseline = {BASE, rt.TEN_PG_ID} if failure == "pg_cache_hit" else {BASE}
        assert set(engine.images) == baseline and record["cleanup"]["images"]["baseline_preserved_count"] == len(baseline)
        assert not engine.owner.cleanup_monitor.thread.is_alive()
        assert record["cleanup"]["resource_sampling"]["count"] >= 2
    if failure == "cleanup_exception":
        diagnostic = record["runtime_evidence"]["outer_cleanup_diagnostic"]
        assert diagnostic["stage"] == "outer_cleanup" and diagnostic["exception_type"] == "RuntimeError"
    if failure == "runtime_metadata_exception":
        assert record["failure"] == "runtime_evidence_readback_failed"
        assert record["runtime_evidence"]["metadata_diagnostic"]["stage"] == "runtime_metadata"
        assert record["runtime_evidence"]["metadata_diagnostic"]["exception_type"] == "ValueError"
        assert "private_metadata_exception" not in json.dumps(record)
    if failure == "cleanup_reserve":
        assert record["cleanup"]["status"] == "cleanup_incomplete" and "cleanup_root_reserve_breached" in record["cleanup"]["errors"]
    if failure == "cleanup_gap":
        assert "cleanup_resource_coverage_unverified" in record["cleanup"]["errors"]
    if failure == "cleanup_deadline":
        assert "cleanup_deadline" in record["cleanup"]["errors"]
    if failure in {"pg_pull", "auth_pull"}:
        assert "partial_pull_cleanup_unverifiable" in record["cleanup"]["errors"]
    if capacity_path:
        assert record["capacity_preparation"]["reclamation_required"] is False
        assert not (private / "sdk-plan.json").exists() and not (public / "sdk-deletion-manifest.json.gz").exists()
    if failure == "pg_cache_hit":
        assert not any(event[0] == "pull" and event[-1] == rt.TEN_PG_REF for event in engine.events)
        assert record["cleanup"]["complete"] is True
    if failure == "post_pg_growth":
        assert record["failure"] in {"live_reserve_breached", "live_sampler_or_reserve_failed"} and record["runtime"] is None
        assert record["failed_stage"] == "exact_pg_acquisition" and record["cleanup"]["complete"] is False
        assert "previous_phase_resource_guard_failed" in record["cleanup"]["errors"]
        assert [event[-1] for event in engine.events if event[0] == "pull"] == [rt.TEN_PG_REF]
        assert record["cleanup"]["images"]["removed_count"] == 1
    if capacity_path:
        request.node.user_properties.append(("capacity_flow_model", json.dumps({
            "fixture_path": str(tmp_path), "model_terminal_status": record["status"], "failure": record.get("failure"),
            "entry_bytes": mod.CAPACITY_TARGET, "post_pg_bytes": space["free"], "sdk_reclamation": False,
            "pg_pulls": sum(event[0] == "pull" and event[-1] == rt.TEN_PG_REF for event in engine.events),
            "removed_images": record["cleanup"]["images"]["removed_count"], "cleanup_complete": record["cleanup"]["complete"],
            "qualification": False, "docker_and_runtime_are_models": True}, sort_keys=True)))


def test_cleanup_sampler_continues_after_read_failure_until_bounded_terminal(monkeypatch):
    calls = 0
    def memory():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("synthetic unavailable control")
        return {"effective_available_bytes": 6 * mod.GIB}
    monkeypatch.setattr(mod.shutil, "disk_usage", lambda _: SimpleNamespace(free=15 * mod.GIB))
    sampler = mod.Samples(SimpleNamespace(memory_headroom=memory), peak=mod.GIB, continue_after_fault=True).begin()
    time.sleep(0.6)
    with pytest.raises(mod.Blocked):
        sampler.end()
    assert len(sampler.values) >= 3 and not sampler.thread.is_alive()
    assert sampler.values[0]["available_memory_bytes"] is None and sampler.values[-1]["available_memory_bytes"] == 6 * mod.GIB
    assert "resource_readback_unverified" in sampler.errors


def test_build_tag_collision_prevents_any_build_or_overwrite(tmp_path):
    owner = mod.Acquisition.__new__(mod.Acquisition)
    owner.source, owner.run_id = rt.ROOT, RUN
    owner.context = lambda *a: tmp_path
    owner.file = lambda path, raw: path
    owner.inspect = lambda *a, **kw: image(BASE)
    owner.docker = lambda *a, **kw: pytest.fail("collision reached build")
    with pytest.raises(mod.Blocked, match="build_tag_collision"):
        owner.build("business_api", "python@" + BASE, "a" * 64)


def test_missing_journal_cannot_report_verified_cleanup_or_hide_resource_failure(tmp_path):
    private, public = tmp_path / "private", tmp_path / "public"
    private.mkdir()
    public.mkdir()
    (public / "summary.json").write_text(json.dumps({"failure": "initial_root_disk_insufficient",
        "failed_stage": "preflight", "capacity_observations": {"entry": {
            "root_available_bytes": 13146099712, "root_required_bytes": 13 * mod.GIB,
            "root_deficit_bytes": 812544000, "untrusted": "private_fixture_value"}},
        "cleanup": {"complete": False, "errors": ["cleanup_memory_reserve_breached"]}}))
    assert mod.recover(tmp_path, private, public, {}) == 1
    value = json.loads((public / "summary.json").read_bytes())
    assert value["cleanup"]["status"] == "cleanup_incomplete" and value["cleanup"]["complete"] is False
    assert value["previous_cleanup_errors"] == ["cleanup_memory_reserve_breached"]
    assert value["failure"] == "initial_root_disk_insufficient" and value["failed_stage"] == "preflight"
    assert value["capacity_observations"]["entry"]["root_deficit_bytes"] == 812544000
    assert "private_fixture_value" not in json.dumps(value)


def test_recovery_monitors_core_and_outer_under_one_deadline_and_preserves_prior_errors(monkeypatch, tmp_path):
    private, public = tmp_path / "private", tmp_path / "public"
    private.mkdir(mode=0o700)
    public.mkdir(mode=0o700)
    review = {"CF_SOURCE_SHA": "a" * 40, "CF_SOURCE_TREE": "b" * 40, "CF_CONSTRUCTION_SHA": "c" * 40}
    expected_core = Path("/srv/costflow-staging/costflow-staging-gh-" + RUN)
    snapshot = {"run_id": RUN, "owned_private_directory": str(private / "inputs"), "network": "cf-auth-" + RUN,
        "network_creation_attempted": False, "containers": [], "owned_private_files": [], "ports": [], "processes": []}
    baseline = {"containers": [], "volumes": [], "images": [BASE], "networks": []}
    state = {"schema": "costflow.ten_cloud_owned.v1", "run_id": RUN, "github_run_id": "123", "review": review,
        "baseline": baseline, "baseline_images": [BASE], "pulls": [], "owned": snapshot,
        "files": [], "dirs": [], "active": None, "runtime_result": None}
    (private / "state-000.json").write_text(json.dumps(state))
    (private / "state-000.json").chmod(0o600)
    (private / "runtime").mkdir(mode=0o700)
    core = dict(snapshot, owned_private_directory=str(expected_core), network="cf-ten-" + RUN)
    (private / "runtime/owned-000.json").write_text(json.dumps(core))
    (private / "runtime/owned-000.json").chmod(0o600)
    causal = mod.redacted_docker_error("failed to initialize logging driver: "
        "compression cannot be enabled when max file count is 1 password=private-secret /srv/private-data")
    (public / "summary.json").write_text(json.dumps({"failure": "fixture_original_failure", "failed_stage": "serial_images",
        "capacity_observations": {"entry": {"root_available_bytes": 15 * mod.GIB}},
        "runtime_evidence": {"exception_type": "OperationalError", "failure_diagnostic": {
            "stage": "db_bootstrap_identity", "exception_type": "OperationalError", "reason": "database_exception",
            "sqlstate": "28P01", "errno": 13, "exit_code": 1, "message": "private-secret",
            "source_frames": [{"file": "phase9_synthetic_api_rehearsal.py", "line": 810}],
            "command": {"operation": "start", "exit_code": 1, "error_structure": causal}},
            "container_diagnostics": [{"service": "db", "scope": "owned_synthetic_only", "exit_code": 128,
                "state_error": causal, "state_status": "created", "state_pid": 0}]},
        "cleanup": {"complete": False, "errors": ["cleanup_memory_reserve_breached"]}}))
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    end = time.monotonic() + 60
    monkeypatch.setenv("CF_TEN_ABSOLUTE_DEADLINE", str(end))
    monkeypatch.setattr(mod, "verify_source", lambda *a: None)
    monkeypatch.setattr(mod.shutil, "disk_usage", lambda _: SimpleNamespace(free=15 * mod.GIB))
    current, calls = {}, []
    reads = 0
    def memory():
        nonlocal reads
        reads += 1
        if reads == 1:
            raise OSError("model unknown resource control")
        return {"effective_available_bytes": 6 * mod.GIB}
    recovery = SimpleNamespace(memory_headroom=memory)
    class TraceOwner(owners.OwnedStack):
        def cleanup(self):
            assert current["owner"].cleanup_monitor.thread.is_alive() and self.deadline == current["owner"].deadline <= end
            calls.append("core" if self.network == "cf-ten-" + RUN else "outer")
            return {"complete": True, "errors": []}
    owner_module = SimpleNamespace(OwnedStack=TraceOwner, psutil=owners.psutil)
    monkeypatch.setattr(mod, "load_runtime", lambda *a: (rt, recovery, owner_module))
    actual = mod.Acquisition
    class Controller(actual):
        def cleanup(self, **kw):
            current["owner"] = self
            engine = ModelDocker({"images": [], "python_base_images": []}, None)
            engine.owner = self
            self.command = self.owner.runner = engine.command
            return super().cleanup(**kw)
    monkeypatch.setattr(mod, "Acquisition", Controller)
    assert mod.recover(rt.ROOT, private, public, review) == 1
    first = json.loads((public / "summary.json").read_bytes())
    assert first["cleanup"]["complete"] is False and calls == ["core", "outer"]
    assert "cleanup_memory_reserve_breached" in first["previous_cleanup_errors"]
    assert mod.recover(rt.ROOT, private, public, review) == 0
    second = json.loads((public / "summary.json").read_bytes())
    assert second["cleanup"]["complete"] is True and second["native_ten_service_qualified"] is False
    assert "cleanup_memory_reserve_breached" in second["previous_cleanup_errors"]
    assert "cleanup_resource_readback_unverified" in second["previous_cleanup_errors"]
    assert second["failure"] == "fixture_original_failure" and second["failed_stage"] == "serial_images"
    assert second["capacity_observations"]["entry"]["root_available_bytes"] == 15 * mod.GIB
    for record in (first, second):
        diagnostic = record["runtime_evidence"]["failure_diagnostic"]
        assert diagnostic["stage"] == "db_bootstrap_identity" and diagnostic["exception_type"] == "OperationalError"
        assert diagnostic["sqlstate"] == "28P01" and diagnostic["errno"] == 13 and diagnostic["exit_code"] == 1
        assert record["runtime_evidence"]["exception_type"] == "OperationalError" and "private-secret" not in json.dumps(record)
        assert diagnostic["command"]["error_structure"] == causal
        assert record["runtime_evidence"]["container_diagnostics"][0]["state_error"] == causal


@pytest.mark.skipif(shutil.which("cc") is None, reason="existing C compiler required; do not install")
def test_real_cleanup_command_ignoring_term_is_killed_and_reaped_within_deadline(monkeypatch, tmp_path):
    source, binary = tmp_path / "fixture.c", tmp_path / "docker"
    source.write_text('#include <signal.h>\n#include <unistd.h>\nint main(void){signal(SIGTERM,SIG_IGN);sleep(30);return 0;}\n')
    subprocess.run([shutil.which("cc"), "-O0", "-o", str(binary), str(source)], capture_output=True, check=True, timeout=20)
    original = owners.clean_env()
    monkeypatch.setattr(owners, "clean_env", lambda: original | {"PATH": str(tmp_path) + os.pathsep + original["PATH"]})
    monkeypatch.setattr(mod.shutil, "disk_usage", lambda _: SimpleNamespace(free=15 * mod.GIB))
    owner = mod.Acquisition.__new__(mod.Acquisition)
    owner.run_id, owner.phase, owner.deadline, owner.docker_config = RUN, None, time.monotonic() + 6, tmp_path
    owner.owners, owner.owner = owners, owners.OwnedStack({})
    owner.owner.run_id, owner.owner.cleanup_mode = RUN, True
    owner.journal = lambda: None
    sampler = mod.Samples(SimpleNamespace(memory_headroom=lambda: {"effective_available_bytes": 6 * mod.GIB}),
        peak=mod.GIB, continue_after_fault=True).begin()
    started = time.monotonic()
    try:
        with pytest.raises(mod.Blocked, match="cleanup_command_timeout"):
            owner.command(["docker", "image", "inspect", BASE], timeout=20)
    finally:
        sampler.end()
    assert time.monotonic() - started < 6
    assert all(proc.poll() is not None and not owners.psutil.pid_exists(proc.pid) for proc, _ in owner.owner.processes)
    assert len(sampler.values) >= 5 and not sampler.thread.is_alive()


def test_cleanup_scope_cannot_start_new_acquisition_or_build(monkeypatch, tmp_path):
    owner = mod.Acquisition.__new__(mod.Acquisition)
    owner.owner = SimpleNamespace(cleanup_mode=True)
    owner.deadline, owner.docker_config = time.monotonic() + 10, tmp_path
    monkeypatch.setattr(mod.subprocess, "Popen", lambda *a, **kw: pytest.fail("cleanup attempted new load"))
    for command in (["pull", "unused"], ["build", "unused"], ["image", "prune"], ["image", "push", "unused"],
                    ["image", "tag", "unused"], ["volume", "create"], ["network", "connect"]):
        with pytest.raises(mod.Blocked, match="cleanup_command_scope_rejected"):
            owner.command(["docker", *command])

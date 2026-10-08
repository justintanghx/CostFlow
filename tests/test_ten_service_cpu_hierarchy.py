"""Actual file/observer/pre-pull CPU regressions; no Docker or cgroup mutation."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import phase9_synthetic_api_rehearsal as rt
from scripts import ten_service_cloud_ci as cloud


@pytest.fixture
def hierarchy(tmp_path, monkeypatch):
    monkeypatch.setattr(rt.os, "sched_getaffinity", lambda _: set(range(4)), raising=False)
    counter = 0
    def make(*, group="/parent/task", quotas=(None, "max 100000", "max 100000"), mount_root="/"):
        nonlocal counter
        folder = tmp_path / str(counter)
        counter += 1
        proc, base = folder / "proc", folder / "cgroup"
        (proc / "self").mkdir(parents=True)
        base.mkdir()
        (proc / "self/cgroup").write_text("0::" + group + "\n")
        (proc / "self/mountinfo").write_text(f"1 0 0:1 {mount_root} {base} rw - cgroup2 cgroup rw\n")
        (base / "cgroup.controllers").write_text("cpu memory pids\n")
        path = base
        for index, quota in enumerate(quotas):
            if index:
                path = path / ("parent" if index == 1 else "task")
                path.mkdir()
            if quota is not None:
                (path / "cpu.max").write_text(quota + "\n")
        return proc, base
    return make


def observe(monkeypatch, proc):
    from scripts import real_auth_recovery as recovery
    cpu_reader = rt.ten_service_cpu_headroom
    monkeypatch.setattr(rt, "ten_service_cpu_headroom", lambda **kw: cpu_reader(proc=proc, **kw))
    monkeypatch.setattr(recovery, "memory_headroom", lambda: {"effective_available_bytes": 6 * rt.TEN_GIB})
    monkeypatch.setattr(rt.shutil, "disk_usage", lambda _: SimpleNamespace(free=14 * rt.TEN_GIB))
    info = dict(DockerRootDir="/", MemTotal=8 * rt.TEN_GIB, NCPU=4, Driver="overlay2", DriverStatus=[])
    image = dict(Id=rt.TEN_PG_ID, RepoDigests=[rt.TEN_PG_REF], Os="linux", Architecture="amd64",
                 Size=123, Config={})
    def runner(command, **kwargs):
        if command[0] == "git":
            value = "" if "status" in command else "b" * 40 if "HEAD^{tree}" in command else "a" * 40
        else:
            assert command[1:3] in (["info", "--format"], ["image", "inspect"])
            value = json.dumps(info if command[1] == "info" else image)
        return SimpleNamespace(returncode=0, stdout=value)
    return rt.ten_service_observation(expected_commit="a" * 40, expected_tree="b" * 40, runner=runner,
        environ=dict(GITHUB_ACTIONS="true", GITHUB_REPOSITORY="justintanghx/CostFlow", GITHUB_RUN_ID="123",
                     GITHUB_JOB="postgres-linux", RUNNER_TEMP="/"))


def test_visible_root_one_cpu_is_read_even_when_group_is_root(hierarchy, monkeypatch):
    proc, _ = hierarchy(group="/", quotas=("100000 100000",))
    value = rt.ten_service_cpu_headroom(docker_cpu_count=4, proc=proc)
    assert value["effective_millicores"] == 1000 and value["bounded_quota_millicores"] == [1000]
    assert value["quota_levels_read"] == 1 and value["visible_root_has_quota"] is True
    assert value["hierarchy_complete"] is False  # Namespace root cannot prove hidden ancestors.
    with pytest.raises(rt.smoke.SmokeFailure, match="cpu_hierarchy_unverified"):
        observe(monkeypatch, proc)


def test_parent_one_cpu_reaches_real_observer_and_blocks_two_cpu_admission(hierarchy, monkeypatch):
    proc, _ = hierarchy(quotas=(None, "100000 100000", "max 100000"))
    observed = observe(monkeypatch, proc)
    assert observed["cpu_millicores"] == 1000 and observed["cpu_hierarchy"]["hierarchy_complete"] is True
    stamp = observed["observed_at"]
    cost = dict(observed_at=stamp, owner_evidence_sha256="d" * 64, repository_visibility="private",
        existing_authorized_job=True, standard_runner=True, github_run_id="123", github_job="postgres-linux",
        max_incremental_usd=0, included_minutes_remaining=25, job_seconds_remaining=1400)
    request = dict(schema="costflow.ten-service.admission.v1", phase="acquisition", observation=observed,
        cost=cost, run_id="e" * 32, target_root="/srv/costflow-staging/costflow-staging-gh-" + "e" * 32)
    with pytest.raises(rt.smoke.SmokeFailure, match="capacity_insufficient"):
        rt.ten_service_plan(request, expected_commit="a" * 40, expected_tree="b" * 40)


@pytest.mark.parametrize("quotas,bound,complete", [
    ((None, "150000 100000", "300000 100000"), 1500, True),
    ((None, "200000 100000", "50000 100000"), 500, True),
    (("100000 100000", "200000 100000", "300000 100000"), 1000, False),
    (("max 100000", "max 100000", "max 100000"), 4000, False),
    ((None, "max 100000", "max 100000"), 4000, True),
])
def test_all_ancestors_and_root_participate_in_effective_minimum(hierarchy, quotas, bound, complete):
    proc, _ = hierarchy(quotas=quotas)
    value = rt.ten_service_cpu_headroom(docker_cpu_count=64, proc=proc)
    assert value["effective_millicores"] == bound and value["hierarchy_complete"] is complete
    assert value["quota_levels_read"] == (2 if quotas[0] is None else 3)


def test_affinity_and_docker_only_reduce_verified_quota_capacity(hierarchy, monkeypatch):
    proc, _ = hierarchy()
    assert rt.ten_service_cpu_headroom(docker_cpu_count=2, proc=proc)["effective_millicores"] == 2000
    monkeypatch.setattr(rt.os, "sched_getaffinity", lambda _: {7})
    assert rt.ten_service_cpu_headroom(docker_cpu_count=64, proc=proc)["effective_millicores"] == 1000


@pytest.mark.parametrize("quota", ["100000 0", "0 100000", "-1 100000", "max -1", "max", "max 100000 extra", "bad 100000"])
def test_invalid_ancestor_quota_never_falls_back_to_host_cpu_count(hierarchy, quota):
    proc, _ = hierarchy(quotas=(None, quota, "max 100000"))
    with pytest.raises(rt.smoke.SmokeFailure, match="cpu_hierarchy_unverified"):
        rt.ten_service_cpu_headroom(docker_cpu_count=64, proc=proc)


@pytest.mark.parametrize("change", ["missing_parent", "missing_root_controller", "v1_cpu", "duplicate_mount",
                                  "hidden_mount_root", "traversal", "symlink", "unreadable"])
def test_unknown_or_misbound_hierarchy_fails_closed(hierarchy, monkeypatch, change):
    proc, base = hierarchy()
    if change == "missing_parent":
        (base / "parent/cpu.max").unlink()
    elif change == "missing_root_controller":
        (base / "cgroup.controllers").write_text("memory pids")
    elif change == "v1_cpu":
        with (proc / "self/cgroup").open("a") as stream:
            stream.write("2:cpu:/\n")
    elif change == "duplicate_mount":
        path = proc / "self/mountinfo"
        path.write_text(path.read_text() * 2)
    elif change == "hidden_mount_root":
        path = proc / "self/mountinfo"
        path.write_text(path.read_text().replace("0:1 / ", "0:1 /hidden "))
    elif change == "traversal":
        (proc / "self/cgroup").write_text("0::/../outside\n")
    elif change == "symlink":
        (base / "parent/cpu.max").unlink()
        (base / "parent/cpu.max").symlink_to(base / "parent/task/cpu.max")
    elif change == "unreadable":
        original = Path.read_text
        def read(path, *a, **kw):
            if path == base / "parent/cpu.max":
                raise PermissionError("synthetic unreadable ancestor")
            return original(path, *a, **kw)
        monkeypatch.setattr(Path, "read_text", read)
    with pytest.raises(rt.smoke.SmokeFailure, match="cpu_hierarchy_unverified"):
        rt.ten_service_cpu_headroom(docker_cpu_count=64, proc=proc)


@pytest.mark.parametrize("namespace_root", [False, True])
def test_cloud_cpu_guard_blocks_before_baseline_journal_or_first_image_pull(hierarchy, monkeypatch, namespace_root):
    proc, _ = hierarchy(group="/" if namespace_root else "/parent/task",
        quotas=("100000 100000",) if namespace_root else (None, "100000 100000", "max 100000"))
    reader = rt.ten_service_cpu_headroom
    monkeypatch.setattr(rt, "ten_service_cpu_headroom", lambda **kw: reader(proc=proc, **kw))
    monkeypatch.setattr(cloud.shutil, "disk_usage", lambda _: SimpleNamespace(free=cloud.CAPACITY_TARGET))
    owner = cloud.Acquisition.__new__(cloud.Acquisition)
    owner.rt, owner.deadline, owner.observations = rt, time.monotonic() + 1200, {}
    owner.recovery = SimpleNamespace(memory_headroom=lambda: {"effective_available_bytes": 6 * cloud.GIB})
    owner.docker = lambda *a, **kw: json.dumps(dict(Driver="overlay2", DriverStatus=[], NCPU=4))
    owner.inventory = owner.journal = owner.pull = lambda *a: pytest.fail("failed CPU admission reached preparation mutation")
    with pytest.raises(cloud.Blocked, match="initial_cpu_hierarchy_unverified" if namespace_root else "initial_cpu_insufficient"):
        owner.execute()


def test_legacy_ad1f_source_without_cpu_hierarchy_gate_is_rejected(monkeypatch):
    legacy = SimpleNamespace(ROOT=rt.ROOT, ten_service_execute=lambda: None)
    monkeypatch.setattr(cloud.importlib, "import_module", lambda _: legacy)
    with pytest.raises(cloud.Blocked, match="source_cpu_hierarchy_gate_missing"):
        cloud.load_runtime(rt.ROOT)


@pytest.mark.skipif(sys.platform != "linux" or not hasattr(os, "sched_setaffinity"), reason="requires Linux process affinity")
def test_real_child_one_cpu_affinity_never_uses_host_count(hierarchy):
    proc, _ = hierarchy()
    child = """import json,os,sys
from pathlib import Path
from scripts.phase9_synthetic_api_rehearsal import ten_service_cpu_headroom
os.sched_setaffinity(0,{min(os.sched_getaffinity(0))})
print(json.dumps(ten_service_cpu_headroom(docker_cpu_count=64,proc=Path(sys.argv[1]))))
"""
    result = subprocess.run([sys.executable, "-B", "-c", child, str(proc)], cwd=rt.ROOT,
        capture_output=True, text=True, timeout=30, check=True)
    value = json.loads(result.stdout)
    assert value["affinity_millicores"] == value["effective_millicores"] == 1000
    assert value["hierarchy_complete"] is True

"""Offline manual-workflow/build/cleanup contracts; no Actions or Docker run."""
import json
import subprocess
import sys
import time
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts import ten_service_cloud_ci as mod

ROOT = Path(__file__).resolve().parents[1]


def test_real_cli_rejects_unapproved_local_execution_with_visible_sanitized_reason(tmp_path):
    private, public = tmp_path / "private", tmp_path / "public"
    private.mkdir(mode=0o700)
    public.mkdir(mode=0o700)
    result = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "scripts/ten_service_cloud_ci.py"),
        "--source-dir", str(ROOT), "--private-dir", str(private), "--public-dir", str(public), "--execute"],
        env={}, capture_output=True, text=True, timeout=10)
    assert result.returncode == 2 and result.stderr == ""
    assert "reason=existing_manual_hosted_job_required" in result.stdout
    assert str(tmp_path) not in result.stdout
    record = json.loads((public / "summary.json").read_bytes())
    assert record["code"] == "existing_manual_hosted_job_required" and record["native_ten_service_qualified"] is False


def test_public_diagnostic_does_not_echo_arbitrary_text_paths_or_non_numeric_values(capsys):
    mod.public_diagnostic({"status": "failed", "failure": "private://fixture-secret\nraw output",
        "failed_stage": "preflight\nprivate_output", "cleanup": {"status": "complete"},
        "capacity_observations": {"entry": {"root_available_bytes": 13146099712,
            "root_deficit_bytes": "fixture_secret", "seconds_remaining": True, "cpu_hierarchy": "raw_output"}}})
    output = capsys.readouterr().out
    assert "root_available_bytes=13146099712" in output and "reason=unavailable" in output
    assert "fixture" not in output and "raw" not in output and output.count("\n") == 1


@pytest.fixture
def env():
    return dict(GITHUB_ACTIONS="true", GITHUB_REPOSITORY="justintanghx/CostFlow", GITHUB_JOB="postgres-linux",
        GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_RUN_ATTEMPT="1", GITHUB_RUN_ID="123",
        RUNNER_ENVIRONMENT="github-hosted", RUNNER_OS="Linux", RUNNER_ARCH="X64",
        CF_SOURCE_SHA="a" * 40, CF_SOURCE_TREE="b" * 40, CF_CONSTRUCTION_SHA="c" * 40,
        CF_ZERO_SPEND_EVIDENCE_SHA256="d" * 64, CF_ZERO_INCREMENTAL_SPEND="true",
        CF_BUDGET_REVIEWED_AT=datetime.now(UTC).isoformat(), CF_INCLUDED_MINUTES="25",
        CF_INCLUDED_ARTIFACT_BYTES=str(2 * mod.MIB))


@pytest.mark.parametrize("key,value", [
    ("RUNNER_ENVIRONMENT", "self-hosted"), ("RUNNER_OS", "Windows"), ("RUNNER_ARCH", "ARM64"),
    ("GITHUB_EVENT_NAME", "push"), ("GITHUB_RUN_ATTEMPT", "2"), ("GITHUB_JOB", "production"),
    ("GITHUB_REPOSITORY", "foreign/CostFlow"), ("CF_ZERO_INCREMENTAL_SPEND", "false"),
    ("CF_INCLUDED_MINUTES", "24"), ("CF_INCLUDED_ARTIFACT_BYTES", "2097151"),
    ("CF_SOURCE_SHA", "$(touch /tmp/never)"), ("CF_CONSTRUCTION_SHA", "main"),
])
def test_manual_hosted_review_guard(env, key, value):
    assert mod.inputs(env)["CF_SOURCE_SHA"] == "a" * 40
    env[key] = value
    with pytest.raises(mod.Blocked):
        mod.inputs(env)


def test_stale_or_naive_owner_cost_review_is_blocked(env):
    for value in ((datetime.now(UTC) - timedelta(hours=2)).isoformat(), "2026-10-05T12:00:00"):
        env["CF_BUDGET_REVIEWED_AT"] = value
        with pytest.raises(mod.Blocked):
            mod.inputs(env)


def test_workflow_is_manual_single_hosted_job_and_bounded_public_only():
    value = yaml.load((ROOT / ".github/workflows/ten-service-cloud-rehearsal.yml").read_text(), Loader=yaml.BaseLoader)
    assert set(value["on"]) == {"workflow_dispatch"} and len(value["on"]["workflow_dispatch"]["inputs"]) == 8
    assert value["permissions"] == {"contents": "read"}
    assert set(value["jobs"]) == {"postgres-linux"}
    job = value["jobs"]["postgres-linux"]
    assert job["runs-on"] == "ubuntu-24.04" and job["timeout-minutes"] == "25"
    assert "services" not in job and "matrix" not in job
    steps = job["steps"]
    assert all(len(step["uses"].split("@")[-1]) == 40 for step in steps if "uses" in step)
    checks = [step for step in steps if step.get("uses", "").startswith("actions/checkout")]
    assert [s["with"]["path"] for s in checks] == ["control", "source"]
    assert all(s["with"]["persist-credentials"] == "false" for s in checks)
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload"))
    assert upload["with"]["retention-days"] == "1"
    assert upload["with"]["path"].endswith("costflow-ten-public/summary.json")
    assert "--recover" in next(s for s in steps if s.get("id") == "evidence")["run"]
    assert steps[-1]["name"].startswith("Require terminal success")
    text = (ROOT / ".github/workflows/ten-service-cloud-rehearsal.yml").read_text()
    assert "secrets." not in text and "workflow_dispatch" in text and "self-hosted" not in text


def test_all_embedded_workflow_python_blocks_compile():
    value = yaml.load((ROOT / ".github/workflows/ten-service-cloud-rehearsal.yml").read_text(), Loader=yaml.BaseLoader)
    for step in value["jobs"]["postgres-linux"]["steps"]:
        body = step.get("run", "")
        if " <<'PY'\n" in body:
            compile(body.split(" <<'PY'\n", 1)[1].split("\nPY", 1)[0], step["name"], "exec")


def test_bound_recipe_keeps_shipping_command_without_mirror_or_tls_exception():
    raw = (ROOT / "business_api/Dockerfile").read_text()
    output = mod.recipe(raw, "python@sha256:" + "a" * 64, "b" * 32)
    assert output.startswith("FROM python@sha256:")
    assert raw.split("\n", 1)[1] in output
    assert "PIP_ONLY_BINARY=:all:" in output and "https://pypi.org/simple" in output
    assert "trusted-host" not in output and "PIP_CERT" not in output
    with pytest.raises(mod.Blocked):
        mod.recipe("FROM python:3.13\nFROM foreign:latest\n", "unused", "b" * 32)


def test_owned_image_graph_deletes_children_and_preserves_baseline():
    images = {"child": {"Parent": "parent"}, "parent": {"Parent": "baseline"}}
    assert mod.image_removal_order(images, {"baseline"}) == ["child", "parent"]
    with pytest.raises(mod.Blocked, match="baseline"):
        mod.image_removal_order(images, {"parent"})
    with pytest.raises(mod.Blocked, match="cycle"):
        mod.image_removal_order({"a": {"Parent": "b"}, "b": {"Parent": "a"}}, set())
    with pytest.raises(mod.Blocked, match="unbound"):
        mod.image_removal_order({"a": {"Parent": "foreign"}}, set())


def test_actual_build_adapter_emits_bounded_shipping_recipe_and_current_labels(tmp_path, env):
    from scripts import phase9_synthetic_api_rehearsal as rt
    owner = mod.Acquisition.__new__(mod.Acquisition)
    owner.source, owner.review, owner.rt, owner.run_id = ROOT, mod.inputs(env), rt, "e" * 32
    context = tmp_path / "context"
    context.mkdir()
    calls = []
    owner.context = lambda *a: context
    def file(path, raw):
        path.write_bytes(raw)
        return path
    owner.file = file
    owner.docker = lambda *a, **k: calls.append((a, k)) or ""
    image = {"Id": "sha256:" + "f" * 64, "Size": 200 * mod.MIB, "Config": {"Labels": {mod.LABEL: owner.run_id}}}
    owner.inspect = lambda kind, target, absent=False: None if absent else image if kind == "image" else {"State": {"Running": False, "ExitCode": 0, "OOMKilled": False}}
    owner.helper = lambda *a, **k: ("0" * 64, '[["fastapi", "0.115.6"]]')
    owner.remove_helper = lambda *a: calls.append(("helper_removed", {}))
    result = owner.build("business_api", "python@sha256:" + "1" * 64, "2" * 64)
    build = calls[0][0]
    assert build[0] == "build" and "--memory" in build and build[build.index("--memory") + 1] == "1024m"
    assert "--memory-swap" in build and "--cpu-quota" in build and "--pull=false" in build
    assert "--no-cache" in build and "--quiet" in build and "--force-rm" in build
    assert result["source_commit"] == env["CF_SOURCE_SHA"] and result["declared_volumes"] == []
    assert result["dependency_inventory_sha256"] == rt.smoke.digest([["fastapi", "0.115.6"]])
    final = (context / "Dockerfile.identity").read_text()
    assert "com.costflow.synthetic.dependency-inventory-sha256" in final
    assert final.startswith("FROM sha256:") and "RUN " not in final


def test_partial_helper_create_is_registered_before_command_fails():
    owner = mod.Acquisition.__new__(mod.Acquisition)
    owner.owner = SimpleNamespace(containers=[])
    owner.run_id = "a" * 32
    owner.owners = SimpleNamespace(LABEL="owner.label")
    owner.inspect = lambda *a, **k: None
    trace = []
    owner.journal = lambda: trace.append(list(owner.owner.containers))
    def fail(*a, **k):
        assert owner.owner.containers == [("owned", "sha256:" + "b" * 64)]
        raise mod.Blocked("ambiguous_create")
    owner.docker = fail
    with pytest.raises(mod.Blocked):
        owner.helper("owned", "sha256:" + "b" * 64, ["/bin/true"])
    assert trace == [[("owned", "sha256:" + "b" * 64)]]


def test_tracked_context_preserves_nonroot_readability_under_private_ancestor(tmp_path):
    import io
    import tarfile
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w") as archive:
        directory = tarfile.TarInfo("business_api")
        directory.type = tarfile.DIRTYPE
        directory.mode = 0o755
        archive.addfile(directory)
        code = tarfile.TarInfo("business_api/app.py")
        raw = b"synthetic_fixture = True\n"
        code.size, code.mode = len(raw), 0o644
        archive.addfile(code, io.BytesIO(raw))
    owner = mod.Acquisition.__new__(mod.Acquisition)
    owner.private, owner.source, owner.files, owner.dirs = tmp_path, ROOT, [], []
    owner.command = lambda *a, **k: SimpleNamespace(returncode=0, stdout=payload.getvalue())
    context = owner.context("source", ["business_api"])
    assert context.stat().st_mode & 0o777 == 0o700
    assert (context / "business_api").stat().st_mode & 0o777 == 0o755
    assert (context / "business_api/app.py").stat().st_mode & 0o777 == 0o644


def test_resource_samples_refuse_floor_and_growth_without_fake_fit(monkeypatch):
    values = {"free": 14 * mod.GIB, "memory": 6 * mod.GIB}
    monkeypatch.setattr(mod.shutil, "disk_usage", lambda p: SimpleNamespace(free=values["free"]))
    recovery = SimpleNamespace(memory_headroom=lambda: {"effective_available_bytes": values["memory"]})
    samples = mod.Samples(recovery, peak=5 * mod.GIB)
    samples.sample()
    values["free"] = 8 * mod.GIB - 1
    with pytest.raises(mod.Blocked, match="reserve"):
        samples.sample()
    values["free"], values["memory"] = 14 * mod.GIB, mod.GIB - 1
    with pytest.raises(mod.Blocked):
        samples.sample()


def test_public_summary_bound_cannot_upload_unbounded_content(tmp_path):
    with pytest.raises(mod.Blocked, match="bound"):
        mod.public_receipt(tmp_path / "summary.json", {"unsafe": "x" * (48 * 1024)})
    assert not (tmp_path / "summary.json").exists()


@pytest.mark.parametrize("failure", [True, False])
def test_current_controller_or_failure_always_runs_cleanup_and_sanitizes(monkeypatch, tmp_path, env, failure):
    import signal
    state = {"cleanup": False}
    monkeypatch.setattr(mod, "verify_source", lambda *a: None)
    rt = SimpleNamespace(smoke=SimpleNamespace(SmokeFailure=type("SmokeFailure", (ValueError,), {})))
    owners = SimpleNamespace(deferred_signals=nullcontext, contract=SimpleNamespace(RehearsalBlocked=type("Blocked", (ValueError,), {})))
    monkeypatch.setattr(mod, "load_runtime", lambda *a: (rt, None, owners))
    class Fake:
        def __init__(self, *a):
            self.run_id, self.stage, self.runtime_result = "a" * 32, "build_business_api", None
        def execute(self):
            if failure:
                raise RuntimeError("private_fixture_never_publish")
            self.runtime_result = {"status": "passed", "ten_service_qualified": True}
        def cleanup(self):
            state["cleanup"] = True
            return {"complete": True}
        def runtime_metadata(self):
            return {"oracles": {"auth_session_cases": 15}}
    monkeypatch.setattr(mod, "Acquisition", Fake)
    monkeypatch.setenv("CF_TEN_ABSOLUTE_DEADLINE", str(time.monotonic() + 1200))
    monkeypatch.setenv("GITHUB_RUN_ID", env["GITHUB_RUN_ID"])
    old = signal.getsignal(signal.SIGTERM)
    result = mod.run(tmp_path, tmp_path, tmp_path, mod.inputs(env))
    assert state["cleanup"] is True and result == int(failure)
    receipt = json.loads((tmp_path / "summary.json").read_text())
    assert receipt["native_ten_service_qualified"] is (not failure)
    assert "private_fixture" not in (tmp_path / "summary.json").read_text()
    assert signal.getsignal(signal.SIGTERM) == old


@pytest.mark.parametrize("foreign_path", [False, True])
def test_always_recovery_accepts_only_same_run_literal_paths(monkeypatch, tmp_path, env, foreign_path):
    from scripts import phase9_synthetic_api_rehearsal as rt
    private, public = tmp_path / "private", tmp_path / "public"
    private.mkdir(mode=0o700)
    public.mkdir(mode=0o700)
    run_id = "e" * 32
    class Owner:
        def __init__(self, *a, **k):
            self.containers, self.processes, self.files, self.ports = [], [], [], []
    owners = SimpleNamespace(OwnedStack=Owner, psutil=SimpleNamespace(pid_exists=lambda pid: False))
    monkeypatch.setattr(mod, "verify_source", lambda *a: None)
    monkeypatch.setattr(mod, "load_runtime", lambda *a: (rt, None, owners))
    monkeypatch.setenv("GITHUB_RUN_ID", env["GITHUB_RUN_ID"])
    review = mod.inputs(env)
    state = {"schema": "costflow.ten_cloud_owned.v1", "run_id": run_id, "github_run_id": env["GITHUB_RUN_ID"],
        "review": review, "baseline": {}, "baseline_images": [], "pulls": [], "files": [], "dirs": [],
        "active": None, "runtime_result": {"status": "passed"},
        "owned": {"run_id": run_id, "owned_private_directory": str(private / "inputs"),
            "owned_private_files": [], "network": "cf-auth-" + run_id, "network_creation_attempted": False,
            "containers": [], "processes": [], "ports": []}}
    if foreign_path:
        state["files"] = [str(tmp_path / "foreign.py")]
    journal = private / "state-000.json"
    journal.write_text(json.dumps(state))
    journal.chmod(0o600)
    called = []
    monkeypatch.setattr(mod.Acquisition, "cleanup", lambda self: called.append(self) or {"complete": True})
    if foreign_path:
        with pytest.raises(mod.Blocked, match="context_path_rejected"):
            mod.recover(ROOT, private, public, review)
        assert not called
    else:
        assert mod.recover(ROOT, private, public, review) == 0 and len(called) == 1
        result = json.loads((public / "summary.json").read_text())
        assert result["native_ten_service_qualified"] is False and result["status"] == "failed"
        assert result["cleanup"]["complete"] is True


def test_completed_controller_receipt_is_not_replayed(tmp_path):
    public = tmp_path / "public"
    public.mkdir()
    (public / "summary.json").write_text(json.dumps({"status": "failed", "cleanup": {"complete": True}}))
    assert mod.recover(tmp_path / "missing-source", tmp_path / "missing-private", public, {}) == 0


def test_real_bounded_command_can_copy_pinned_helper_sized_fixture(tmp_path, monkeypatch):
    from scripts import real_auth_stack as owners
    binary = tmp_path / "docker"
    binary.write_text("#!" + __import__("sys").executable + "\n"
        "import pathlib,sys\npathlib.Path(sys.argv[-1]).write_bytes(b'x'*804616)\n")
    binary.chmod(0o755)
    original = owners.clean_env()
    monkeypatch.setattr(owners, "clean_env", lambda: original | {"PATH": str(tmp_path) + ":" + original["PATH"]})
    owner = mod.Acquisition.__new__(mod.Acquisition)
    owner.run_id, owner.phase, owner.deadline = "e" * 32, None, time.monotonic() + 10
    owner.owners, owner.docker_config = owners, tmp_path
    owner.owner = owners.OwnedStack({})
    owner.owner.run_id = owner.run_id
    owner.journal = lambda: None
    target = tmp_path / "copied-helper"
    result = owner.command(["docker", "cp", "synthetic:/bin/busybox", str(target)], timeout=5)
    assert result.returncode == 0 and target.stat().st_size == 804616
    assert result.stdout == "" and all(process.poll() is not None for process, _ in owner.owner.processes)

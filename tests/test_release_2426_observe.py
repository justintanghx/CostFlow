"""Offline-only collector contracts. No subprocess, Docker, or network access."""

import importlib.util
import json
from pathlib import Path
import subprocess

import pytest

MODULE = Path(__file__).parents[1] / "scripts" / "release_2426_observe.py"
spec = importlib.util.spec_from_file_location("observe2426", MODULE)
observe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(observe)


def test_release_candidate_and_reviewed_probes_are_exact():
    assert observe.SOURCE == [
        "36f55ef607eb120d8b7337203f5581efa480f212",
        "261a42fe5cce3d27679cd60ba6aa86eaa31de266",
        "13c4bcdaf5854f31128a7a6eef566bf1dd0186967bf495c707c95e6746c0c6af",
    ]
    assert observe.REVIEWED == {
        "internal.py": "21c79080b043f9903a34de4e89370097dbb92f7967f83a10b53ac196c82e094f",
        "external.py": "cb3a9dcee367a812737dac31b6c06769e535627805e37a29ac4716456546f109",
        "production_probe.py": "6ba43c852ff4dcc031402cd16ab7091622f08a05f5e3cb7d197aff8f76874ad7",
        "config.json": "8d882d46a882ea7e16fa3d893023525d2570eef7a511c268bfcc02c86e507afa",
    }


def test_old_candidate_refused_before_any_readonly_command(case):
    path, output, runner, calls = case
    plan = json.loads(path.read_text())
    plan["source"][0] = "5f0faa4db928ef81e2c94ce57e791ef8f196de02"
    path.write_text(json.dumps(plan), encoding="utf-8")
    with pytest.raises(ValueError, match="Foreign application source"):
        observe.collect(path, observe.digest(path.read_bytes()), "after_deploy", output,
                        runner=runner)
    assert not calls


@pytest.fixture
def case(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Real subprocess forbidden")
    monkeypatch.setattr(subprocess, "run", forbidden)
    reviewed = {}
    for name in observe.REVIEWED:
        raw = b"# TEST FIXTURE ONLY\n"
        (tmp_path / name).write_bytes(raw)
        reviewed[name] = observe.digest(raw)
    monkeypatch.setattr(observe, "REVIEWED", reviewed)
    plan = {"source": observe.SOURCE, "io": {
        "scope": "production", "daemon_id": "fixture-daemon",
        "managed_names": ["fixture-api", "fixture-worker"], "gateway_name": "fixture-gateway",
        "managed_services": ["business_api", "projection_job_executor"]},
        "probes": {role: {"path": str(tmp_path / (role + ".py")),
                          "sha256": reviewed[role + ".py"]} for role in ("internal", "external")}}
    path = tmp_path / "fixture-plan.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    calls = []

    def runner(argv):
        calls.append(argv)
        code, err = 0, b""
        if argv[:2] == ["docker", "info"]:
            out = b"fixture-daemon\n"
        elif argv[:2] == ["docker", "inspect"]:
            env = [k + "=" + v for k, v in zip(observe.ENV_KEYS, observe.SOURCE)]
            if argv[-1] == "fixture-api":
                env.append("MIN_CLIENT_VERSION=2.4.0")
            out = json.dumps({"id": "1" * 64, "image": "sha256:" + "2" * 64,
                              "running": True, "env": env + [None]}).encode()
        elif "-c" in argv:
            out = json.dumps({"min_client_version": "2.4.0", "status": 200, "tls_verified": True,
                              "url": observe.PUBLIC_URL,
                              "captured_at": "2026-11-10T15:30:00+00:00"}).encode()
        else:
            out = b"PASS\n"
            if argv[-1].endswith("external.py"):
                code, err = 1, b"reviewed helper failure\n"
        return subprocess.CompletedProcess(argv, code, out, err)

    return path, tmp_path / "fixture-observation.json", runner, calls


def collect(case, **kwargs):
    path, output, runner, _ = case
    return observe.collect(path, observe.digest(path.read_bytes()), "after_deploy", output,
                           runner=runner, clock=lambda: "2026-11-10T15:30:00+00:00", **kwargs)


def test_raw_sidecars_and_no_verdict(case):
    receipt = collect(case)
    assert receipt["scope"] == "fixture"
    assert receipt["schema"] == "costflow.release_tail_observation.v1"
    assert receipt["producer_sha256"] == observe.digest(MODULE.read_bytes())
    assert receipt["services"]["fixture-api"]["source"] == observe.SOURCE
    assert receipt["public_version"]["min_client_version"] == "2.4.0"
    assert receipt["snapshots"]["before"]["services"] == receipt["snapshots"]["after"]["services"]
    assert receipt["services"] == receipt["snapshots"]["after"]["services"]
    assert receipt["public_version"] == receipt["snapshots"]["after"]["public_version"]
    assert receipt["probes"]["external"]["exit_code"] == 1
    assert not {"ready", "passed", "status"}.intersection(receipt)
    for probe in receipt["probes"].values():
        for stream in ("stdout", "stderr"):
            descriptor = probe[stream]
            raw = Path(descriptor["path"]).read_bytes()
            assert len(raw) == descriptor["bytes"]
            assert observe.digest(raw) == descriptor["sha256"]
        assert Path(probe["stdout"]["path"]).read_bytes() == b"PASS\n"
    assert all(argv[1] in {"info", "inspect"} for argv in case[3] if argv[0] == "docker")
    for argv in case[3]:
        if argv[:2] == ["docker", "inspect"]:
            assert "{{json .Config.Env}}" not in argv[-2]
            assert "PASSWORD" not in argv[-2]


@pytest.mark.parametrize("change", ["plan", "internal.py", "production_probe.py", "config.json"])
def test_hash_drift_refused_before_runner(case, change):
    path, output, runner, calls = case
    expected = observe.digest(path.read_bytes())
    target = path if change == "plan" else path.parent / change
    target.write_bytes(target.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="hash mismatch"):
        observe.collect(path, expected, "after_deploy", output, runner=runner)
    assert not calls
    assert not output.exists()


@pytest.mark.parametrize("phase", ["before_deploy", "after_deploy", "after_canary"])
def test_supported_phases(case, phase):
    path, output, runner, _ = case
    assert observe.collect(path, observe.digest(path.read_bytes()), phase, output,
                           runner=runner)["phase"] == phase


def test_invalid_phase(case):
    path, output, runner, calls = case
    with pytest.raises(ValueError, match="Invalid phase"):
        observe.collect(path, observe.digest(path.read_bytes()), "passed", output, runner=runner)
    assert not calls


def test_foreign_daemon(case):
    path, output, _, calls = case
    def foreign(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"foreign\n", b"")
    with pytest.raises(ValueError, match="Foreign daemon"):
        observe.collect(path, observe.digest(path.read_bytes()), "after_deploy", output, runner=foreign)
    assert len(calls) == 1
    assert not output.exists()


@pytest.mark.parametrize("suffix", ["", ".internal.stdout", ".external.stderr"])
def test_create_only(case, suffix):
    output = case[1]
    existing = output.with_name(output.name + suffix)
    existing.write_bytes(b"preserve")
    with pytest.raises(ValueError, match="already exists"):
        collect(case)
    assert existing.read_bytes() == b"preserve"
    assert not case[3]


def test_missing_probe(case):
    (case[0].parent / "internal.py").unlink()
    with pytest.raises(FileNotFoundError):
        collect(case)
    assert not case[3]


@pytest.mark.parametrize("field", ["id", "image", "source", "running", "floor", "public", "daemon"])
def test_refuses_change_during_helpers(case, field):
    path, output, runner, _ = case
    changed = False

    def racing(argv):
        nonlocal changed
        result = runner(argv)
        if argv[-1].endswith("internal.py"):
            changed = True
        if not changed:
            return result
        if argv[:2] == ["docker", "info"] and field == "daemon":
            result.stdout = b"foreign\n"
        if argv[:2] == ["docker", "inspect"] and argv[-1] == "fixture-api":
            row = json.loads(result.stdout)
            if field == "id":
                row["id"] = "3" * 64
            elif field == "image":
                row["image"] = "sha256:" + "4" * 64
            elif field == "source":
                row["env"][0] = observe.ENV_KEYS[0] + "=" + "5" * 40
            elif field == "running":
                row["running"] = False
            elif field == "floor":
                row["env"][-2] = "MIN_CLIENT_VERSION=2.4.26"
            result.stdout = json.dumps(row).encode()
        if "-c" in argv and field == "public":
            row = json.loads(result.stdout)
            row["min_client_version"] = "2.4.26"
            result.stdout = json.dumps(row).encode()
        return result

    with pytest.raises(ValueError, match="changed during observation|Foreign daemon"):
        observe.collect(path, observe.digest(path.read_bytes()), "after_deploy", output, runner=racing)
    assert output.read_bytes() == b""
    assert output.with_name(output.name + ".internal.stdout").read_bytes() == b"PASS\n"

"""Synthetic source/artifact/trigger contracts; never execute a Windows binary."""

import hashlib
import io
import json
import re
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts import cloud_dev

COMMIT = "a" * 40
TREE = "b" * 40
REPOSITORY = cloud_dev.ROOT
WORKFLOW = REPOSITORY / ".github/workflows/cloud-foundation.yml"
ACTIVATION = "refs/heads/cloud/windows-unsigned-activation-20261002"


@pytest.fixture
def source(monkeypatch):
    calls = []

    def git(repository, *args, **kwargs):
        calls.append(args)
        if args[0] == "ls-tree":
            return ""  # This legacy metadata fixture has no protected material entries.
        if args[0] == "status":
            return ""
        return COMMIT if args[-1] == "HEAD" else TREE

    monkeypatch.setattr(cloud_dev, "git_preflight", git)
    return calls


def test_clean_immutable_source(source):
    assert cloud_dev.check_source(COMMIT, TREE) == {
        "commit": COMMIT, "tree": TREE, "run_attempt": 1,
        "clean": True, "release_qualified": False,
    }
    assert source[-2] == ("status", "--porcelain", "--untracked-files=all")
    assert source[-1][0] == "ls-tree"


@pytest.mark.parametrize("commit,tree,attempt", [
    ("main", TREE, "1"), (COMMIT[:8], TREE, "1"), (COMMIT.upper(), TREE, "1"),
    (COMMIT, "$(bad)", "1"), (None, TREE, "1"), (COMMIT, TREE, "2"),
])
def test_invalid_source_never_invokes_git(source, commit, tree, attempt):
    with pytest.raises(RuntimeError):
        cloud_dev.check_source(commit, tree, attempt)
    assert source == []


@pytest.mark.parametrize("response", ["c" * 40, " M tracked\n", "?? untracked\n"])
def test_source_drift_refused(monkeypatch, response):
    monkeypatch.setattr(cloud_dev, "git_preflight", lambda *a, **k: response)
    with pytest.raises(RuntimeError):
        cloud_dev.check_source(COMMIT, TREE)


def test_dirty_checkout_refused_after_matching_hashes(source, monkeypatch):
    original = cloud_dev.git_preflight
    monkeypatch.setattr(cloud_dev, "git_preflight", lambda repository, *args, **kw:
                        "?? untracked\n" if args[0] == "status" else original(repository, *args, **kw))
    with pytest.raises(RuntimeError, match="clean checkout"):
        cloud_dev.check_source(COMMIT, TREE)


@pytest.fixture
def build(tmp_path, source):
    directory = tmp_path / "build"
    directory.mkdir()
    executable = directory / "dist/CostFlow/CostFlow.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"synthetic bytes, never executed")
    (directory / "self-test.txt").write_text("synthetic check\nSELFTEST_OK\n")
    (directory / "identity.json").write_text(json.dumps({
        "head": COMMIT, "tree": TREE, "dirty": False, "release_qualified": False,
        "command": "build-unsigned", "platform": "win32",
    }))
    (directory / "unsigned-build.json").write_text(json.dumps({
        "schema": "costflow.unsigned_build.v1", "source": {"commit": COMMIT, "tree": TREE},
        "release_qualified": False,
        "executable": {"name": "CostFlow.exe", "bytes": executable.stat().st_size,
                       "sha256": hashlib.sha256(executable.read_bytes()).hexdigest()},
        "self_test_sha256": hashlib.sha256((directory / "self-test.txt").read_bytes()).hexdigest(),
    }))
    return directory


def stage(build, tmp_path, status="success"):
    return cloud_dev.unsigned_evidence(build, str(tmp_path / "evidence"), COMMIT, TREE, "1", status)


def test_only_bounded_evidence_is_staged(build, tmp_path):
    (build / "private-log.txt").write_text("synthetic excluded log")
    result = stage(build, tmp_path)
    output = tmp_path / "evidence"
    names = {"identity.json", "unsigned-build.json", "self-test.txt", "receipt.json"}
    assert {path.name for path in output.iterdir()} == names
    assert result["passed"] is True
    assert all(result[key] is False for key in ("release_qualified", "signed_qualified", "gui_qualified"))
    assert sum(path.stat().st_size for path in output.iterdir()) <= 1024 * 1024
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as zipped:
        for path in output.iterdir():
            zipped.writestr(path.name, path.read_bytes())
    assert len(archive.getvalue()) <= 2 * 1024 * 1024
    assert result["retention_days"] == 1


@pytest.mark.parametrize("status", ["failure", "cancelled", "skipped"])
def test_failed_or_incomplete_build_never_qualifies(build, tmp_path, status):
    (build / "self-test.txt").unlink()
    receipt = stage(build, tmp_path, status)
    assert receipt["passed"] is False
    assert receipt["build_status"] == status


@pytest.mark.parametrize("name,key,value", [
    ("identity.json", "head", "c" * 40), ("identity.json", "tree", "c" * 40),
    ("identity.json", "platform", "linux"), ("identity.json", "dirty", True),
    ("identity.json", "release_qualified", True), ("identity.json", "command", "smoke"),
    ("unsigned-build.json", "source", {"commit": COMMIT, "tree": "c" * 40}),
    ("unsigned-build.json", "release_qualified", True),
    ("unsigned-build.json", "executable", None),
    ("unsigned-build.json", "executable", {"name": "CostFlow.exe", "bytes": True, "sha256": "d" * 64}),
    ("unsigned-build.json", "self_test_sha256", "d" * 64),
])
def test_misleading_success_receipt_refused(build, tmp_path, name, key, value):
    path = build / name
    data = json.loads(path.read_text())
    data[key] = value
    path.write_text(json.dumps(data))
    with pytest.raises(RuntimeError):
        stage(build, tmp_path)
    assert not (tmp_path / "evidence").exists()


@pytest.mark.parametrize("payload", [b"SELFTEST_OK\nFAILED\n", b"SELFTEST_FAILED\nSELFTEST_OK\n", b"\xff"])
def test_selftest_terminal_must_be_unambiguous_utf8(build, tmp_path, payload):
    (build / "self-test.txt").write_bytes(payload)
    path = build / "unsigned-build.json"
    result = json.loads(path.read_text())
    result["self_test_sha256"] = hashlib.sha256(payload).hexdigest()
    path.write_text(json.dumps(result))
    with pytest.raises(RuntimeError):
        stage(build, tmp_path)


@pytest.mark.parametrize("corruption", ["missing", "invalid-json", "exe-missing", "exe-same-size", "exe-size"])
def test_missing_or_corrupted_artifact_refused(build, tmp_path, corruption):
    if corruption == "missing":
        (build / "identity.json").unlink()
    elif corruption == "invalid-json":
        (build / "identity.json").write_text("{invalid}")
    else:
        executable = build / "dist/CostFlow/CostFlow.exe"
        if corruption == "exe-missing":
            executable.unlink()
        elif corruption == "exe-same-size":
            executable.write_bytes(b"x" * executable.stat().st_size)
        else:
            executable.write_bytes(b"different length")
    with pytest.raises(RuntimeError):
        stage(build, tmp_path)


@pytest.mark.parametrize("relative", ["identity.json", "dist/CostFlow/CostFlow.exe", "dist"])
def test_symlink_artifact_refused(build, tmp_path, relative):
    path = build / relative
    target = tmp_path / "linked"
    path.rename(target)
    path.symlink_to(target, target_is_directory=target.is_dir())
    with pytest.raises(RuntimeError, match="symlink"):
        stage(build, tmp_path)


@pytest.mark.parametrize("aggregate", [False, True])
def test_raw_evidence_limit_enforced_before_output(build, tmp_path, aggregate):
    length = 600_000 if aggregate else cloud_dev.UNSIGNED_RAW_LIMIT + 1
    (build / "identity.json").write_bytes(b"x" * length)
    if aggregate:
        (build / "self-test.txt").write_bytes(b"x" * length)
    with pytest.raises(RuntimeError, match="limit|large"):
        stage(build, tmp_path, "failure")
    assert not (tmp_path / "evidence").exists()


def test_existing_destination_preserved(build, tmp_path):
    output = tmp_path / "evidence"
    output.mkdir()
    (output / "keep.txt").write_text("preserve")
    with pytest.raises(FileExistsError):
        stage(build, tmp_path)
    assert (output / "keep.txt").read_text() == "preserve"


def test_mock_build_invokes_only_freeze_and_selftest(build, tmp_path, source, monkeypatch):
    output = tmp_path / "mock-build"
    calls = []
    monkeypatch.setattr(cloud_dev, "os", SimpleNamespace(name="nt", environ={}))
    monkeypatch.setattr(cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(cloud_dev, "identity", lambda: json.loads((build / "identity.json").read_text()))
    monkeypatch.setattr(cloud_dev.sys, "argv", ["cloud_dev", "build-unsigned", "--output", str(output),
                                              "--expected-commit", COMMIT, "--expected-tree", TREE])

    def run(*args, **kwargs):
        calls.append(args)
        if "PyInstaller" in args:
            path = output / "dist/CostFlow/CostFlow.exe"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"synthetic executable")
        else:
            assert args[1] == "--self-test"
            Path(args[2]).write_text("SELFTEST_OK\n")

    monkeypatch.setattr(cloud_dev, "run", run)
    assert cloud_dev.main() == 0
    assert len(calls) == 2
    assert "PyInstaller" in calls[0]
    assert calls[1][1] == "--self-test"
    receipt = json.loads((output / "unsigned-build.json").read_text())
    assert receipt["source"] == {"commit": COMMIT, "tree": TREE}
    assert receipt["release_qualified"] is False


def test_linux_build_refused_before_output_or_commands(tmp_path, monkeypatch):
    monkeypatch.setattr(cloud_dev, "os", SimpleNamespace(name="posix", environ={}))
    monkeypatch.setattr(cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(cloud_dev, "check_locks", lambda: None)
    output = tmp_path / "linux-build"
    monkeypatch.setattr(cloud_dev.sys, "argv", ["cloud_dev", "build-unsigned", "--output", str(output)])
    monkeypatch.setattr(cloud_dev, "run", lambda *a, **k: pytest.fail("No command may run"))
    with pytest.raises(RuntimeError, match="Windows cloud runner required"):
        cloud_dev.main()
    assert not output.exists()


def condition(expression, event, mode="windows-unsigned", attempt=1, created=True, ref=ACTIVATION,
              before="0" * 40, repository="justintanghx/CostFlow"):
    """Evaluate just this workflow's boolean job predicates, with no external calls."""
    expression = expression.replace("&&", " and ").replace("||", " or ")
    expression = re.sub(r"\btrue\b", "True", expression)
    expression = re.sub(r"\bfalse\b", "False", expression)
    github = SimpleNamespace(event_name=event, run_attempt=attempt, repository=repository, ref=ref,
                             event=SimpleNamespace(created=created, deleted=False, before=before))
    return eval(expression, {"__builtins__": {}},
                {"github": github, "inputs": SimpleNamespace(validation_mode=mode)})


@pytest.mark.parametrize("event,mode,attempt,created,ref,before,linux,windows", [
    ("workflow_dispatch", "windows-unsigned", 1, False, ACTIVATION, "0" * 40, False, True),
    ("workflow_dispatch", "windows-unsigned", 2, False, ACTIVATION, "0" * 40, False, False),
    ("workflow_dispatch", "foundation", 1, False, ACTIVATION, "0" * 40, True, True),
    ("push", "", 1, True, ACTIVATION, "0" * 40, False, True),
    ("push", "", 2, True, ACTIVATION, "0" * 40, False, False),
    ("push", "", 1, False, ACTIVATION, "c" * 40, False, False),
    ("push", "", 1, True, ACTIVATION, "c" * 40, False, False),
    ("push", "", 1, False, ACTIVATION, "0" * 40, False, False),
    ("push", "", 1, True, "refs/heads/cloud/windows-unsigned-preparation-20261002", "0" * 40, False, False),
    ("pull_request", "", 1, True, ACTIVATION, "0" * 40, False, False),
])
def test_job_trigger_isolation(event, mode, attempt, created, ref, before, linux, windows):
    workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
    arguments = dict(event=event, mode=mode, attempt=attempt, created=created, ref=ref, before=before)
    assert condition(workflow["jobs"]["linux"]["if"], **arguments) is linux
    assert condition(workflow["jobs"]["windows"]["if"], **arguments) is windows


def test_foreign_repository_cannot_allocate_windows_job():
    workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
    assert not condition(workflow["jobs"]["windows"]["if"], "push", repository="someone/CostFlow")


def test_workflow_resource_and_publication_contract():
    workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)
    assert workflow["on"]["push"] == {
        "branches": [ACTIVATION.removeprefix("refs/heads/")],
        "paths": [".github/workflows/cloud-foundation.yml"],
    }
    assert set(workflow["on"]) == {"push", "workflow_dispatch"}
    assert workflow["permissions"] == {"contents": "read"}
    windows = workflow["jobs"]["windows"]
    assert windows["runs-on"] == "windows-2025"
    assert windows["timeout-minutes"] == "45"
    assert "services" not in windows
    steps = windows["steps"]
    checkout = next(step for step in steps if step.get("uses", "").startswith("actions/checkout@"))
    assert steps[0]["id"] == "unsigned_inputs"
    assert checkout["with"]["persist-credentials"] == "false"
    assert checkout["with"]["ref"] == "${{ steps.unsigned_inputs.outputs.source_sha || github.sha }}"
    assert steps[3]["id"] == "source"
    setup = next(step for step in steps if step.get("name") == "Locked setup")
    assert " setup --venv " in setup["run"] and " doctor" in setup["run"]
    assert "pytest" not in setup["run"]
    evidence = next(step for step in steps if step.get("id") == "evidence")
    assert "steps.source.outcome == 'success'" in evidence["if"]
    uploads = [step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")]
    bounded = next(step for step in uploads if "== 'true'" in step["if"])
    assert bounded["with"]["retention-days"] == "1"
    assert bounded["with"]["compression-level"] == "0"
    assert bounded["with"]["if-no-files-found"] == "error"
    assert bounded["with"]["path"] == "${{ runner.temp }}/costflow-unsigned-evidence/"
    assert all("dist" not in step["with"]["path"] for step in uploads)
    for step in steps:
        if "uses" in step:
            assert re.fullmatch(r"actions/(checkout|setup-python|upload-artifact|download-artifact)@[0-9a-f]{40}", step["uses"])
        assert "${{" not in step.get("run", "")
    text = WORKFLOW.read_text()
    assert "secrets." not in text and "actions/cache" not in text
    assert "signtool" not in text and "build_full_setup" not in text


def test_prepare_disabled_policy_measures_real_clean_git_source(tmp_path, monkeypatch):
    """A tiny real Git tree with copied public lock inputs; never a build."""
    original = cloud_dev.ROOT
    source_root = tmp_path / "source"
    source_root.mkdir()
    names = [".python-version", "scripts/cloud_signing_policy.json", "CostFlow.spec",
             "scripts/cloud_dev.py", "costflow/__init__.py", "requirements/cloud-locks.json"]
    locks = json.loads((original / "requirements/cloud-locks.json").read_text())
    for name in [*names, *locks["sha256"]]:
        destination = source_root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((original / name).read_bytes())
    subprocess.run(["git", "init", "-q", str(source_root)], check=True)
    subprocess.run(["git", "-C", str(source_root), "add", "."], check=True)
    subprocess.run(["git", "-C", str(source_root), "-c", "user.name=Synthetic Test",
                    "-c", "user.email=test@example.invalid", "commit", "-qm", "public synthetic source"], check=True)
    def git(*args):
        return subprocess.check_output(["git", "-C", str(source_root), *args], text=True).strip()
    commit, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
    monkeypatch.setattr(cloud_dev, "ROOT", source_root)
    before = (source_root / "scripts/cloud_signing_policy.json").read_bytes()
    policy = cloud_dev.prepare_signing_policy(commit, tree)
    assert policy["source"]["commit"] == commit and policy["source"]["tree"] == tree
    assert policy["enabled"] is False and policy["execution"]["workflow_enabled"] is False
    assert policy["promotion"]["enabled"] is False
    for name, expected in policy["recipe_sha256"].items():
        assert hashlib.sha256((source_root / name).read_bytes()).hexdigest() == expected
    assert (source_root / "scripts/cloud_signing_policy.json").read_bytes() == before
    assert git("status", "--porcelain") == ""
    (source_root / "CostFlow.spec").write_text("changed after freeze")
    with pytest.raises(RuntimeError):
        cloud_dev.prepare_signing_policy(commit, tree)


@pytest.mark.parametrize("warning,create", [(2, True), (0, False)])
def test_full_setup_warning_or_missing_output_cannot_claim_success(tmp_path, monkeypatch, warning, create):
    from scripts import build_full_setup
    setup = tmp_path / "CostFlow-Setup.exe"
    setup.write_bytes(b"synthetic setup never executed")
    ca = tmp_path / "approved-public.cer"
    ca.write_bytes(b"synthetic public metadata")
    installer = tmp_path / "CostFlow-Full-Setup.iss"
    installer.write_text("synthetic template")
    output = tmp_path / "assets"
    commands = []
    def call(command):
        commands.append(command)
        if command[0] == "synthetic-iscc" and create:
            (output / "CostFlow-Full-Setup-2.4.6.exe").write_bytes(b"synthetic result")
        return 0
    def verify(command, **kwargs):
        commands.append(command)
        assert command == ["synthetic-signtool", "verify", "/pa", "/all", "/tw",
                           str(output / "CostFlow-Full-Setup-2.4.6.exe")]
        return SimpleNamespace(returncode=warning, stdout="synthetic timestamp warning", stderr="")
    monkeypatch.setattr(build_full_setup, "find_iscc", lambda: "synthetic-iscc")
    monkeypatch.setattr(build_full_setup, "find_signtool", lambda: "synthetic-signtool")
    monkeypatch.setattr(build_full_setup.subprocess, "call", call)
    monkeypatch.setattr(build_full_setup.subprocess, "run", verify)
    code = build_full_setup.main(["build_full_setup", "2.4.6", "--velopack-setup", str(setup),
        "--ca-cer", str(ca), "--installer-iss", str(installer), "--output-dir", str(output),
        "--staging-dir", str(tmp_path / "stage"), "--cert-thumbprint", "A" * 40])
    assert code == (7 if create else 5)
    assert not any(command[0] == "synthetic-signtool" for command in commands) if not create else True

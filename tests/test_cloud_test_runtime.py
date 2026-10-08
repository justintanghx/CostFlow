"""Ordinary Unix installation boundaries; network and Docker operations are faked."""

import json
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from scripts import ci_postgres_partition, cloud_dev


@pytest.fixture(autouse=True)
def controlled_capacity(monkeypatch):
    # /tmp can be a small independent tmpfs; these are offline boundary tests.
    monkeypatch.setattr(cloud_dev.shutil, "disk_usage", lambda path: SimpleNamespace(free=20 * 1024**3))


def test_runtime_module_has_linux_owner():
    assert "tests/test_cloud_test_runtime.py" in ci_postgres_partition.LINUX_OWNER_MODULES


@pytest.mark.parametrize("path", [cloud_dev.ROOT, Path(cloud_dev.sys.prefix), Path("/workspace")])
def test_runtime_refuses_application_interpreter_and_ancestor(path):
    with pytest.raises(RuntimeError, match="independent"):
        cloud_dev.runtime_location(path)


def test_runtime_refuses_symlink_without_touching_target(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (target / "keep").write_text("original")
    link = tmp_path / "CostFlow-cloud-runtime-link"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(RuntimeError, match="independent"):
        cloud_dev.runtime_location(link)
    assert (target / "keep").read_text() == "original"


def test_official_denial_is_saved_and_not_retried(tmp_path, monkeypatch):
    runtime = tmp_path / "CostFlow-cloud-runtime-denied"
    attempts = []
    def denied(url, **kwargs):
        attempts.append(url)
        raise HTTPError(url, 403, "Forbidden", {}, None)
    monkeypatch.setattr(cloud_dev, "urlopen", denied)
    with pytest.raises(HTTPError):
        cloud_dev.prepare_test_runtime(runtime, "pwsh")
    receipt = runtime / "evidence/install-pwsh.json"
    original = receipt.read_bytes()
    assert json.loads(original)["passed"] is False
    assert json.loads(original)["container"]["state"] == "not_created"
    with pytest.raises(RuntimeError, match="attempt already recorded"):
        cloud_dev.prepare_test_runtime(runtime, "pwsh")
    assert receipt.read_bytes() == original and len(attempts) == 1


def test_pull_failure_preserves_failure_and_has_no_container(tmp_path, monkeypatch):
    runtime = tmp_path / "CostFlow-cloud-runtime-space"
    commands = []
    def full_disk(argv, **kwargs):
        commands.append(argv)
        assert kwargs["env"] == {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C",
                                 "LC_ALL": "C", "PYTHONDONTWRITEBYTECODE": "1"}
        kwargs["stdout"].write(b"failed to register layer: no space left on device\n")
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(cloud_dev.subprocess, "run", full_disk)
    with pytest.raises(RuntimeError, match="stage failed: pull"):
        cloud_dev.prepare_test_runtime(runtime, "abi")
    receipt = json.loads((runtime / "evidence/install-abi.json").read_text())
    assert receipt["passed"] is False and receipt["container"]["state"] == "not_created"
    assert len(commands) == 1 and commands[0][1:3] == ["--host", "unix:///var/run/docker.sock"]
    assert receipt["stages"][0]["returncode"] == 1


def test_network_settings_preserved_only_for_dependencies(tmp_path, monkeypatch):
    runtime = tmp_path / "CostFlow-cloud-runtime-dependencies"
    monkeypatch.setenv("HTTPS_PROXY", "https://existing.invalid:443")
    monkeypatch.setenv("PYTHONPATH", "poison")
    monkeypatch.setenv("GITHUB_TOKEN", "private")
    monkeypatch.setenv("PIP_INDEX_URL", "https://unreviewed.invalid")
    def setup(argv, **kwargs):
        assert kwargs["env"]["HTTPS_PROXY"] == "https://existing.invalid:443"
        assert not {"PYTHONPATH", "GITHUB_TOKEN", "PIP_INDEX_URL"} & kwargs["env"].keys()
        assert argv[-4:] == ["setup", "--symlinks", "--venv", str(runtime / "venv-linked")]
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(cloud_dev.subprocess, "run", setup)
    with pytest.raises(RuntimeError, match="stage failed: setup"):
        cloud_dev.prepare_test_runtime(runtime, "dependencies")


def test_smoke_failure_cannot_qualify_and_preserves_first_receipt(tmp_path, monkeypatch):
    runtime = tmp_path / "CostFlow-cloud-runtime-smoke"
    (runtime / "evidence").mkdir(parents=True)
    runtime.chmod(0o700)
    monkeypatch.setattr(cloud_dev.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1))
    with pytest.raises(RuntimeError, match="smoke failed"):
        cloud_dev.test_runtime_smoke(runtime, "python")
    report = runtime / "evidence/smoke-python.json"
    original = report.read_bytes()
    receipt = json.loads(original)
    assert receipt["passed"] is False and receipt["native_nodes_qualified"] is False
    assert receipt["original_host_prepare_qualified"] is False
    with pytest.raises(RuntimeError, match="already recorded"):
        cloud_dev.test_runtime_smoke(runtime, "python")
    assert report.read_bytes() == original


def test_insufficient_capacity_blocks_download(tmp_path, monkeypatch):
    monkeypatch.setattr(cloud_dev.shutil, "disk_usage", lambda path: SimpleNamespace(free=0))
    monkeypatch.setattr(cloud_dev, "urlopen", lambda *args, **kwargs: pytest.fail("download after failed preflight"))
    with pytest.raises(RuntimeError, match="headroom insufficient"):
        cloud_dev.prepare_test_runtime(tmp_path / "CostFlow-cloud-runtime-capacity", "pwsh")


def test_pg9_preserves_existing_output(tmp_path):
    runtime = tmp_path / "CostFlow-cloud-runtime-pg9-existing"
    output = runtime / "evidence/pg9"
    output.mkdir(parents=True)
    (output / "first-failure").write_text("original")
    with pytest.raises(RuntimeError, match="CF_PG9_OUTPUT"):
        cloud_dev.pg9_container(runtime, output)
    assert (output / "first-failure").read_text() == "original"


def test_pg9_refuses_changed_cached_image_before_creation(tmp_path, monkeypatch):
    runtime = tmp_path / "CostFlow-cloud-runtime-pg9-image"
    (runtime / "evidence").mkdir(parents=True)
    output = runtime / "evidence/pg9"
    calls = []
    monkeypatch.setattr(cloud_dev, "git_preflight", lambda *args, **kwargs: "f" * 40)
    def wrong_image(argv, **kwargs):
        calls.append(argv)
        kwargs["stdout"].write(json.dumps([{"Id": "different"}]).encode())
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(cloud_dev.subprocess, "run", wrong_image)
    with pytest.raises(RuntimeError, match="CF_PG9_IMAGE"):
        cloud_dev.pg9_container(runtime, output)
    receipt = json.loads((output / "receipt.json").read_text())
    assert receipt["passed"] is False and receipt["container"]["state"] == "not_created"
    assert len(calls) == 1 and "create" not in calls[0]


def test_pg9_scope_has_original_nodes_and_no_private_source_directories():
    definition = cloud_dev.runtime_definition()
    files = definition["pg9_container"]["source_files"]
    assert len(files) == len(set(files))
    assert all(not name.startswith((".git/", ".aws/", ".codex/", ".agents/")) for name in files)
    nodes = json.loads((cloud_dev.ROOT / "scripts/ci_native_nodeids.json").read_text())["pg9"]
    assert len(nodes) == len(set(nodes)) == 9
    assert all(node.split("::", 1)[0] in files for node in nodes)


def test_pg9_reports_use_running_tmpfs_namespace_and_retain_missing_report(tmp_path):
    calls = []
    def read(stage, argv, **kwargs):
        calls.append(argv)
        if argv[-1].endswith("sql.json"):
            return 1, "missing synthetic SQL report"
        return 0, "{\"original\":true}\n"
    missing = cloud_dev.collect_pg9_reports(read, ["docker"], "owned-container", "one", tmp_path)
    assert missing == ["sql.json"]
    assert (tmp_path / "one/identity.json").read_text() == '{"original":true}\n'
    assert not (tmp_path / "one/sql.json").exists()
    assert all(argv[:4] == ["docker", "exec", "owned-container", "/usr/bin/cat"] for argv in calls)
    assert len(calls) == 4

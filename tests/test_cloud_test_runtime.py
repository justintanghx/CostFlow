"""Ordinary Unix installation boundaries; network and Docker operations are faked."""

import hashlib
import io
import json
import os
import signal
import subprocess
import sys
from contextlib import redirect_stdout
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
    def wrong_image(argv, path, seconds):
        calls.append(argv)
        content = json.dumps([{"Id": "different"}])
        path.write_text(content)
        return 0, content
    monkeypatch.setattr(cloud_dev, "pg9_command", wrong_image)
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


def _frame(tmp_path, phase="identity", code=0, manifest=None):
    manifest = manifest or {"nonce": "controlled-run", "sha256": {}}
    producer = tmp_path / ("producer-" + phase)
    producer.mkdir()
    (producer / "identity.json").write_text('{"original":true}\n')
    (producer / "phase.json").write_text(json.dumps({"exit_code": code}))
    (producer / "process-cleanup.json").write_text('{"remaining_postgres_pids":[]}\n')
    capture = io.StringIO()
    with redirect_stdout(capture):
        cloud_dev.export_pg9_reports(producer, phase, code, manifest, cloud_dev.pg9_selected_nodes(phase))
    return capture.getvalue()


def test_pg9_failed_pytest_exit_exports_missing_junit_without_success(tmp_path, monkeypatch, capsys):
    import pwd

    nodes = json.loads((cloud_dev.ROOT / "scripts/ci_native_nodeids.json").read_text())
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/ci_native_nodeids.json").write_text(json.dumps(nodes))
    manifest = {"nonce": "failed-pytest", "sha256": {}}
    (tmp_path / "source-manifest.json").write_text(json.dumps(manifest))
    monkeypatch.setattr(cloud_dev, "ROOT", tmp_path)
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_name="costflow"))
    monkeypatch.setattr(cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(cloud_dev, "check_runtime", lambda: {"active_locked_requirements": 113})
    calls = []
    def failed_pytest(argv):
        calls.append(argv)
        return 3
    monkeypatch.setattr(pytest, "main", failed_pytest)
    old_handler = signal.getsignal(signal.SIGTERM)
    assert cloud_dev.pg9_container_side("one", tmp_path / "one") == 3
    assert signal.getsignal(signal.SIGTERM) == old_handler
    log = tmp_path / "captured.log"
    log.write_text(capsys.readouterr().out)
    saved = tmp_path / "saved"
    saved.mkdir()
    proof = cloud_dev.collect_pg9_reports(log, saved, manifest)["one"]
    assert proof["exit_code"] == 3 and "junit.xml" in proof["missing_reports"]
    assert json.loads((saved / "one/phase.json").read_text())["pytest_exit"] == 3
    assert calls[0][-1] == nodes["pg9"][4]
    assert not (saved / "one/junit.xml").exists()


@pytest.mark.parametrize("hard_kill", [False, True])
def test_pg9_real_child_exports_before_nonzero_exit_and_retains_partial_frame(tmp_path, hard_kill):
    module = str(Path(cloud_dev.__file__).resolve())
    script = f'''import importlib.util,os,signal
from pathlib import Path
s=importlib.util.spec_from_file_location("controlled_cloud_dev",{module!r})
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
p=Path({str(tmp_path / "producer")!r});p.mkdir()
(p/"identity.json").write_text('{{"original":true}}\\n')
m.export_pg9_reports(p,"identity",{0 if hard_kill else 7},{{"nonce":"controlled-run","sha256":{{}}}},[])
'''
    if hard_kill:
        script += 'print(m.PG9_FRAME_PREFIX+\'{"phase":"qt"\',flush=True)\nos.kill(os.getpid(),signal.SIGKILL)\n'
    else:
        script += "raise SystemExit(7)\n"
    log = tmp_path / "captured.log"
    code, _ = cloud_dev.pg9_command([sys.executable, "-I", "-B", "-c", script], log, 5)
    assert code == (-signal.SIGKILL if hard_kill else 7)
    saved = tmp_path / "saved"
    saved.mkdir()
    proof = cloud_dev.collect_pg9_reports(log, saved, {"nonce": "controlled-run", "sha256": {}})
    assert set(proof) == {"identity"}
    assert (saved / "identity/identity.json").read_bytes() == b'{"original":true}\n'
    assert "junit.xml" in proof["identity"]["missing_reports"]
    if hard_kill:
        assert json.loads((saved / "export-errors.json").read_text())[0]["code"] == "CF_PG9_TRUNCATED_EXPORT"
        assert not (saved / "qt").exists()


@pytest.mark.parametrize("failure", ["bytes", "sha256", "run_id"])
def test_pg9_export_tampering_cannot_qualify_or_change_original_log(tmp_path, failure):
    frame = json.loads(_frame(tmp_path).strip()[len(cloud_dev.PG9_FRAME_PREFIX):])
    if failure == "run_id":
        frame["run_id"] = "foreign-run"
    else:
        frame["files"]["identity.json"][failure] = 9 if failure == "bytes" else "0" * 64
    log = tmp_path / "captured.log"
    original = (cloud_dev.PG9_FRAME_PREFIX + json.dumps(frame) + "\n").encode()
    log.write_bytes(original)
    saved = tmp_path / "saved"
    saved.mkdir()
    with pytest.raises(RuntimeError, match="CF_PG9_EXPORT"):
        cloud_dev.collect_pg9_reports(log, saved, {"nonce": "controlled-run", "sha256": {}})
    assert log.read_bytes() == original
    assert not (saved / "identity/identity.json").exists()


def test_pg9_stream_cap_is_enforced_while_real_child_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(cloud_dev, "PG9_STREAM_LIMIT", 128)
    log = tmp_path / "large.log"
    with pytest.raises(RuntimeError, match="CF_PG9_LOG_LIMIT"):
        cloud_dev.pg9_command([sys.executable, "-I", "-B", "-c", "import os;os.write(1,b'x'*1048576)"], log, 5)
    assert log.read_bytes() == b"x" * 128


def test_pg9_deadline_keeps_stdout_and_stderr_already_received(tmp_path):
    log = tmp_path / "deadline.log"
    with pytest.raises(TimeoutError, match="CF_PG9_COMMAND_DEADLINE"):
        cloud_dev.pg9_command([sys.executable, "-I", "-B", "-c",
            "import os,time;os.write(1,b'original stdout\\n');os.write(2,b'original stderr\\n');time.sleep(5)"], log, .3)
    assert log.read_bytes() == b"original stdout\noriginal stderr\n"


@pytest.mark.parametrize("capture_timeout", [False, True])
def test_pg9_reports_are_read_back_before_exact_cleanup_and_first_failure_survives(tmp_path, monkeypatch, capture_timeout):
    runtime = tmp_path / "CostFlow-cloud-runtime-pg9-order"
    (runtime / "evidence").mkdir(parents=True)
    (runtime / "python").mkdir()
    (runtime / "venv-linked").mkdir()
    output = runtime / "evidence/pg9"
    definition = cloud_dev.runtime_definition()
    image = "sha256:e8538db784b854a9baac5c1be6d059dcf0db257af2d94c8c5807b5fc15f11222"
    calls = []
    monkeypatch.setattr(cloud_dev, "git_preflight", lambda *args, **kwargs: "f" * 40)
    def command(argv, path, seconds):
        stage = path.stem
        calls.append(stage)
        content = ""
        if stage == "image":
            content = json.dumps([{"Id": image, "RepoDigests": [definition["postgres"]["reference"]], "Os": "linux", "Architecture": "amd64"}])
        elif stage == "create":
            content = "c" * 64
            assert "--network" in argv and argv[argv.index("--network") + 1] == "none"
        elif stage == "execution":
            manifest = json.loads((output / "source/source-manifest.json").read_text())
            content = _frame(tmp_path, "identity", 0, manifest)
            if not capture_timeout:
                content += _frame(tmp_path, "qt", 1, manifest)
            path.write_text(content)
            if capture_timeout:
                raise TimeoutError("controlled capture timeout")
            return 1, content
        elif stage == "terminal-state":
            content = json.dumps({"Running": False, "ExitCode": 124 if capture_timeout else 1})
        elif stage == "cleanup-identity":
            receipt = json.loads((output / "receipt.json").read_text())
            assert (output / "identity/export-readback.json").exists()
            assert receipt["phases"]["identity"]["reports_persisted_before_cleanup"] is True
            owned = receipt["container"]
            content = json.dumps([{"Id": "c" * 64, "Image": image, "Name": "/" + owned["name"],
                "Config": {"User": "1000:1000", "Labels": {"costflow.pg9": owned["nonce"]}}}])
        path.write_text(content)
        return 0, content
    monkeypatch.setattr(cloud_dev, "pg9_command", command)
    with pytest.raises((RuntimeError, TimeoutError)):
        cloud_dev.pg9_container(runtime, output)
    receipt = json.loads((output / "receipt.json").read_text())
    assert receipt["passed"] is False and receipt["execution_complete"] is False
    assert receipt["failure"]["code"] == ("CF_PG9_CAPTURE" if capture_timeout else "CF_PG9_QT")
    assert receipt["report_export_complete"] is (not capture_timeout)
    assert receipt["container"]["absent"] is True
    assert calls[-3:] == ["cleanup-identity", "remove", "absence"]
    assert all("collect" not in name for name in calls)


@pytest.mark.parametrize("failure", [None, "size", "escape", "hash"])
def test_private_qt_unpack_real_deb_links_bounds_and_failure_retention(tmp_path, monkeypatch, failure):
    source = tmp_path / "source"
    (source / "requirements").mkdir(parents=True)
    runtime = tmp_path / "CostFlow-cloud-runtime-qt"
    dependency = runtime / "qt-dependencies-test"
    archives = dependency / "cache/archives"
    archives.mkdir(parents=True)
    package = tmp_path / "package"
    (package / "DEBIAN").mkdir(parents=True)
    (package / "DEBIAN").chmod(0o755)
    (package / "DEBIAN/control").write_text(
        "Package: controlled-qt\nVersion: 1\nArchitecture: all\nMaintainer: Test <test@example.invalid>\nDescription: controlled fixture\n")
    (package / "DEBIAN/postinst").write_text("#!/bin/sh\nexit 93\n")
    (package / "DEBIAN/postinst").chmod(0o755)
    library = package / "usr/lib"
    library.mkdir(parents=True)
    (library / "original").write_bytes(b"controlled-library")
    os.link(library / "original", library / "hardlink")
    (library / "symbolic").symlink_to("/usr/lib/original" if failure != "escape" else "../../../../outside")
    archive = archives / "controlled.deb"
    subprocess.run(["/usr/bin/dpkg-deb", "--build", str(package), str(archive)],
                   capture_output=True, check=True, timeout=5)
    original = archive.read_bytes()
    lock = {"packages": [{"package": "controlled-qt", "version": "1", "filename": "controlled.deb",
                           "bytes": len(original), "sha256": hashlib.sha256(original).hexdigest()}],
            "bounds": {"minimum_disk_free_bytes": 1, "maximum_library_unpacked_bytes": 1 if failure == "size" else 100}}
    content = json.dumps(lock).encode()
    (source / "requirements/cloud-qt-dependencies.json").write_bytes(content)
    (dependency / "dependency-plan.json").write_bytes(content)
    monkeypatch.setattr(cloud_dev, "ROOT", source)
    if failure == "hash":
        archive.write_bytes(b"x" + original[1:])
    if failure:
        with pytest.raises(RuntimeError, match="CF_QT_"):
            cloud_dev.unpack_qt_dependencies(runtime, dependency)
        receipt = (dependency / "unpack-receipt.json").read_bytes()
        assert json.loads(receipt)["passed"] is False
        with pytest.raises(RuntimeError, match="CF_QT_UNPACK_EXISTING"):
            cloud_dev.unpack_qt_dependencies(runtime, dependency)
        assert (dependency / "unpack-receipt.json").read_bytes() == receipt
        assert archive.read_bytes() == (b"x" + original[1:] if failure == "hash" else original)
        assert not (tmp_path / "outside").exists()
    else:
        result = cloud_dev.unpack_qt_dependencies(runtime, dependency)
        assert result["passed"] is True
        assert result["tree"]["unique_regular_bytes"] == len(b"controlled-library")
        assert len(result["normalized_absolute_symlinks"]) == 1
        extracted, identity = cloud_dev.pg9_qt_dependencies(runtime, dependency)
        assert (extracted / "usr/lib/symbolic").read_bytes() == b"controlled-library"
        assert identity["postgres_child_environment"] == {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}
        (extracted / "usr/lib/original").chmod(0o600)
        (extracted / "usr/lib/original").write_bytes(b"changed")
        with pytest.raises(RuntimeError, match="CF_PG9_QT_DEPENDENCY_HASH"):
            cloud_dev.pg9_qt_dependencies(runtime, dependency)


def test_qt_dependency_mount_refuses_symlink_and_non_task_child(tmp_path):
    runtime = tmp_path / "CostFlow-cloud-runtime-qt-path"
    runtime.mkdir()
    outside = tmp_path / "qt-dependencies-outside"
    outside.mkdir()
    link = runtime / "qt-dependencies-link"
    link.symlink_to(outside, target_is_directory=True)
    for path in (outside, link, runtime):
        with pytest.raises(RuntimeError, match="CF_QT_DEPENDENCY_PATH"):
            cloud_dev.qt_dependency_location(runtime, path)


def test_pg9_identity_checks_real_tool_commands_without_parent_loader_path(tmp_path, monkeypatch, capsys):
    import pwd

    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/ci_native_nodeids.json").write_bytes((cloud_dev.ROOT / "scripts/ci_native_nodeids.json").read_bytes())
    (tmp_path / "source-manifest.json").write_text('{"nonce":"controlled-run","sha256":{}}')
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_name="costflow"))
    monkeypatch.setattr(cloud_dev, "ROOT", tmp_path)
    monkeypatch.setattr(cloud_dev, "check_python", lambda: None)
    monkeypatch.setattr(cloud_dev, "check_locks", lambda: None)
    monkeypatch.setattr(cloud_dev, "check_runtime", lambda: {"locked_packages": 113})
    tools = ["initdb", "postgres", "psql", "pg_ctl", "pg_dump", "pg_restore", "pg_isready", "createdb", "pg_dumpall"]
    monkeypatch.setattr(cloud_dev, "runtime_definition", lambda: {"postgres": {"tools": tools}})
    monkeypatch.setenv("LD_LIBRARY_PATH", "/private/qt-parent-only")
    calls = []
    def version(argv, **kwargs):
        calls.append(argv)
        assert kwargs["env"] == {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}
        return SimpleNamespace(stdout="PostgreSQL 16.15\n")
    monkeypatch.setattr(cloud_dev.subprocess, "run", version)
    assert cloud_dev.pg9_container_side("identity", tmp_path / "identity") == 0
    assert calls == [["/usr/lib/postgresql/16/bin/" + tool, "--version"] for tool in tools]
    assert json.loads((tmp_path / "identity/identity.json").read_text())["postgres_tool_environment"] == {
        "PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}
    assert "CF_PG9_REPORT_V1" in capsys.readouterr().out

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
    def source_git(repository, *args, **kwargs):
        if args[0] == "rev-parse" and ":" in args[1]:
            data = (cloud_dev.ROOT / args[1].split(":", 1)[1]).read_bytes()
            return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        return "f" * 40
    monkeypatch.setattr(cloud_dev, "git_preflight", source_git)
    def wrong_image(argv, path, seconds):
        calls.append(argv)
        content = json.dumps([{"Id": "different"}])
        path.write_text(content)
        return 0, content
    monkeypatch.setattr(cloud_dev, "pg9_command", wrong_image)
    with pytest.raises(RuntimeError, match="CF_PG9_IMAGE"):
        cloud_dev.pg9_container(runtime, output, legacy_exec=True)
    receipt = json.loads((output / "receipt.json").read_text())
    assert receipt["passed"] is False and receipt["container"]["state"] == "not_created"
    assert len(calls) == 1 and "create" not in calls[0]


def test_pg9_requires_explicit_legacy_exec_before_any_docker_command(tmp_path, monkeypatch):
    runtime = tmp_path / "CostFlow-cloud-runtime-pg9-no-approval"
    (runtime / "evidence").mkdir(parents=True)
    output = runtime / "evidence/pg9"
    monkeypatch.setattr(cloud_dev, "git_preflight", lambda *args, **kwargs: "f" * 40)
    monkeypatch.setattr(cloud_dev, "pg9_command", lambda *args: pytest.fail("Docker called without exec authority"))
    with pytest.raises(RuntimeError, match="CF_PG9_LEGACY_EXEC_APPROVAL_REQUIRED"):
        cloud_dev.pg9_container(runtime, output)
    receipt = json.loads((output / "receipt.json").read_text())
    assert receipt["passed"] is False and receipt["legacy_exec_authorized"] is False
    assert receipt["container"]["state"] == "not_created"
    assert not (output / "source").exists()


def test_pg9_scope_has_original_nodes_and_no_private_source_directories():
    definition = cloud_dev.runtime_definition()
    files = definition["pg9_container"]["source_files"]
    assert len(files) == len(set(files))
    assert "scripts/service_build_inputs.py" in files
    assert all(not name.startswith((".git/", ".aws/", ".codex/", ".agents/")) for name in files)
    nodes = json.loads((cloud_dev.ROOT / "scripts/ci_native_nodeids.json").read_text())["pg9"]
    assert len(nodes) == len(set(nodes)) == 9
    assert all(node.split("::", 1)[0] in files for node in nodes)


@pytest.mark.parametrize("damage", [None, "eager_module", "delayed_module", "delayed_symbol", "coverage_resource"])
def test_pg9_source_preflight_real_child_checks_delayed_symbols_and_all_nine_without_database(tmp_path, damage):
    source = tmp_path / "source"
    source.mkdir(mode=0o700)
    for name in cloud_dev.runtime_definition()["pg9_container"]["source_files"]:
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((cloud_dev.ROOT / name).read_bytes())
    for relative in ("scripts/server_rebuild_reference.py", "scripts/service_build_inputs.py"):
        raw = (source / relative).read_bytes()
        blob = cloud_dev.git_preflight(cloud_dev.ROOT, "rev-parse", "HEAD:" + relative,
                                      phase="test.pg9-source-blob").strip()
        assert hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest() == blob
    if damage == "eager_module":
        (source / "scripts/service_build_inputs.py").unlink()
    elif damage == "delayed_module":
        (source / "scripts/server_rebuild_reference.py").unlink()
    elif damage == "coverage_resource":
        (source / "docs/recovery_coverage_manifest.template.json").unlink()
    output = tmp_path / "preflight"
    output.mkdir(mode=0o700)
    program = f'''import importlib.util,json,sys
from pathlib import Path
s=importlib.util.spec_from_file_location("preflight_cloud_dev",{str(source / "scripts/cloud_dev.py")!r})
m=importlib.util.module_from_spec(s);s.loader.exec_module(m);m.ROOT=Path({str(source)!r})
sys.path.insert(0,str(m.ROOT))
if {damage!r} == "delayed_symbol":
    import scripts.server_rebuild_reference as reference
    del reference.unique_object
def no_database(event,args):
    if event in {{"subprocess.Popen","socket.connect","sqlite3.connect","os.system","os.posix_spawn"}}:
        raise RuntimeError("preflight attempted external execution or database connection")
sys.addaudithook(no_database)
m.pg9_source_preflight(Path({str(output)!r}))
import scripts.server_rebuild_reference as reference
assert Path(reference.service_inputs.__file__).resolve() == m.ROOT / "scripts/service_build_inputs.py"
'''
    child = subprocess.run([sys.executable, "-I", "-B", "-c", program], capture_output=True, timeout=15,
                           env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C", "QT_QPA_PLATFORM": "offscreen"})
    report = json.loads((output / "source-preflight.json").read_text())
    assert report["database_started"] is False and report["fixtures_executed"] is False
    if damage is None:
        assert child.returncode == 0, child.stderr.decode()
        assert report["passed"] is True and report["private_file_adapter_checked"] is True
        assert len(report["collected_nodes"]) == 9 and set(report["collected_nodes"]) == set(cloud_dev.pg9_selected_nodes("nine"))
        assert {"ReferenceError", "_private_parent", "unique_object"} <= {r["symbol"] for r in report["delayed_symbols"]}
    else:
        assert child.returncode != 0 and report["passed"] is False
        expected = "AttributeError" if damage == "delayed_symbol" else "ModuleNotFoundError" if damage == "delayed_module" else "FileNotFoundError"
        assert report["failure"]["type"] == expected


def test_pg9_worktree_drift_cannot_replace_the_pinned_git_blob(tmp_path, monkeypatch):
    relative = "scripts/server_rebuild_reference.py"
    data = (cloud_dev.ROOT / relative).read_bytes()
    source = tmp_path / "source"
    (source / "scripts").mkdir(parents=True)
    (source / relative).write_bytes(data + b"\n# controlled worktree drift\n")
    (source / ".env").write_text("synthetic-untracked-sentinel")
    definition = cloud_dev.runtime_definition()
    definition["pg9_container"]["source_files"] = [relative]
    runtime = tmp_path / "CostFlow-cloud-runtime-git-blob"
    (runtime / "evidence").mkdir(parents=True)
    monkeypatch.setattr(cloud_dev, "ROOT", source)
    monkeypatch.setattr(cloud_dev, "runtime_definition", lambda: definition)
    monkeypatch.setattr(cloud_dev, "git_preflight", lambda repository, *args, **kwargs:
                        "116ae97e2a3780391c9d5681768426b3a7ea033a" if ":" in args[-1] else "f" * 40)
    calls = []
    def image_only(argv, path, seconds):
        calls.append(path.stem)
        assert path.stem == "image"
        raw = json.dumps([{"Id": "sha256:e8538db784b854a9baac5c1be6d059dcf0db257af2d94c8c5807b5fc15f11222",
                           "RepoDigests": [definition["postgres"]["reference"]], "Os": "linux", "Architecture": "amd64"}])
        path.write_text(raw)
        return 0, raw
    monkeypatch.setattr(cloud_dev, "pg9_command", image_only)
    output = runtime / "evidence/stage"
    with pytest.raises(RuntimeError, match="CF_PG9_SOURCE_GIT_BLOB"):
        cloud_dev.pg9_container(runtime, output, legacy_exec=True)
    assert calls == ["image"]
    assert not (output / "source" / relative).exists() and not (output / "source/.env").exists()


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
    def source_git(repository, *args, **kwargs):
        if args[0] == "rev-parse" and ":" in args[1]:
            data = (cloud_dev.ROOT / args[1].split(":", 1)[1]).read_bytes()
            return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        return "f" * 40
    monkeypatch.setattr(cloud_dev, "git_preflight", source_git)
    def command(argv, path, seconds):
        stage = path.stem
        calls.append(stage)
        content = ""
        if stage == "image":
            content = json.dumps([{"Id": image, "RepoDigests": [definition["postgres"]["reference"]], "Os": "linux", "Architecture": "amd64"}])
        elif stage == "create":
            content = "c" * 64
            assert "--network" in argv and argv[argv.index("--network") + 1] == "none"
            template = "docs/recovery_coverage_manifest.template.json"
            manifest = json.loads((output / "source/source-manifest.json").read_text())
            assert (output / "source" / template).read_bytes() == (cloud_dev.ROOT / template).read_bytes()
            assert manifest["sha256"][template] == definition["pg9_container"]["frozen_source_sha256"][template]
            mounts = [argv[i + 1] for i, value in enumerate(argv) if value == "--tmpfs"]
            assert mounts == [
                "/tmp:rw,nosuid,nodev,noexec,size=939524096,mode=1777,uid=0,gid=0",
                "/tmp/costflow-pg9-legacy:rw,nosuid,nodev,exec,size=134217728,mode=0700,uid=1000,gid=1000",
                "/var/lib/postgresql/data:rw,nosuid,nodev,noexec,size=1m,uid=1000,gid=1000"]
            assert 939524096 + cloud_dev.PG9_LEGACY_TMP_BYTES == definition["pg9_container"]["tmp_bytes"]
            assert manifest["legacy_exec"] == {"path": str(cloud_dev.PG9_LEGACY_TMP), "bytes": 134217728}
            for flag, value in (("--user", "1000:1000"), ("--cpus", "2"), ("--memory", "2147483648"), ("--pids-limit", "128")):
                assert argv[argv.index(flag) + 1] == value
            assert "--read-only" in argv and "no-new-privileges" in argv
            assert all("readonly" in argv[i + 1] for i, item in enumerate(argv) if item == "--mount")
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
        cloud_dev.pg9_container(runtime, output, legacy_exec=True)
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
    monkeypatch.setattr(cloud_dev, "pg9_source_preflight", lambda output: None)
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


@pytest.mark.parametrize("damaged", ["missing", "changed"])
def test_pg9_missing_or_changed_frozen_manifest_blocks_creation_without_default(tmp_path, monkeypatch, damaged):
    runtime = tmp_path / "CostFlow-cloud-runtime-manifest"
    (runtime / "evidence").mkdir(parents=True)
    source = tmp_path / "source"
    source.mkdir()
    definition = cloud_dev.runtime_definition()
    relative = "docs/recovery_coverage_manifest.template.json"
    definition["pg9_container"]["source_files"] = [relative]
    if damaged == "changed":
        (source / "docs").mkdir()
        (source / relative).write_text('{"manufactured":true}')
    monkeypatch.setattr(cloud_dev, "ROOT", source)
    monkeypatch.setattr(cloud_dev, "runtime_definition", lambda: definition)
    monkeypatch.setattr(cloud_dev, "git_preflight", lambda *args, **kwargs: "f" * 40)
    calls = []
    def image_only(argv, path, seconds):
        calls.append(path.stem)
        raw = json.dumps([{"Id": "sha256:e8538db784b854a9baac5c1be6d059dcf0db257af2d94c8c5807b5fc15f11222",
                           "RepoDigests": [definition["postgres"]["reference"]], "Os": "linux", "Architecture": "amd64"}])
        path.write_text(raw)
        return 0, raw
    monkeypatch.setattr(cloud_dev, "pg9_command", image_only)
    with pytest.raises(RuntimeError, match="CF_PG9_(SOURCE_PATH|FROZEN_SOURCE)"):
        cloud_dev.pg9_container(runtime, runtime / "evidence/controlled", legacy_exec=True)
    assert calls == ["image"]
    assert not (runtime / "evidence/controlled/source" / relative).exists()
    assert json.loads((runtime / "evidence/controlled/receipt.json").read_text())["container"]["state"] == "not_created"


def _controlled_module_source(tmp_path):
    source = tmp_path / "controlled-source"
    (source / "scripts").mkdir(parents=True)
    (source / "docs").mkdir()
    template = "docs/recovery_coverage_manifest.template.json"
    for relative in ("scripts/ci_native_nodeids.json", template):
        (source / relative).write_bytes((cloud_dev.ROOT / relative).read_bytes())
    manifest = {"nonce": "controlled-modules", "sha256": {template: hashlib.sha256((source / template).read_bytes()).hexdigest()}}
    (source / "source-manifest.json").write_text(json.dumps(manifest))
    return source, manifest


@pytest.mark.parametrize("failed_group", [None, "component8"])
def test_pg9_real_controlled_module_children_preserve_both_sql_and_exact_nine(tmp_path, monkeypatch, failed_group):
    source, manifest = _controlled_module_source(tmp_path)
    output = tmp_path / "producer-nine"
    output.mkdir()
    original_run = subprocess.run
    module = str(Path(cloud_dev.__file__).resolve())
    starts, limits, pids = [], [], []
    def controlled_child(argv, **kwargs):
        group = argv[argv.index("--phase") + 1]
        destination = Path(argv[argv.index("--output") + 1])
        starts.append(group)
        limits.append(float(argv[argv.index("--budget-seconds") + 1]))
        script = f'''import importlib.util,json,os,pwd,sys
from pathlib import Path
from types import SimpleNamespace
import pytest
s=importlib.util.spec_from_file_location("controlled_cloud_dev",{module!r})
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
m.ROOT=Path({str(source)!r})
m.check_python=lambda:None;m.check_locks=lambda:None;m.check_runtime=lambda:{{"controlled_offline":True}}
pwd.getpwuid=lambda uid:SimpleNamespace(pw_name="costflow")
group={group!r};code={7 if failed_group == group else 0}
def controlled_pytest(args):
    selected=m.pg9_selected_nodes(group)
    assert args[-len(selected):]==selected
    path=Path(os.environ["COSTFLOW_TEST_SQL_EVIDENCE"])
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    data={{"controlled_offline":True,"group":group,"pid":os.getpid(),"checks":{{"same_key":group}},"cases":{{group:{{"complete":True}}}},"clusters":[{{"module":group}}]}}
    try:os.write(fd,(json.dumps(data,sort_keys=True)+"\\n").encode());os.fsync(fd)
    finally:os.close(fd)
    report=Path(next(value.split("=",1)[1] for value in args if value.startswith("--junitxml=")))
    suites=m.ET.Element("testsuites");suite=m.ET.SubElement(suites,"testsuite",tests=str(len(selected)))
    for node in selected:
        case=m.ET.SubElement(suite,"testcase",classname=node.split("::")[0][:-3].replace("/","."),name=node.split("::")[-1])
        if code and node==selected[0]:m.ET.SubElement(case,"failure",message="controlled failure")
    m.ET.ElementTree(suites).write(report,encoding="utf-8",xml_declaration=True)
    if group=="legacy1":
        date=path.parent/"pytest/case/valid/bin/date";date.parent.mkdir(parents=True)
        date.write_text("#!"+sys.executable+"\\n# diagnostic fixture; never executed\\n")
    return code
pytest.main=controlled_pytest
raise SystemExit(m.pg9_container_side(group,Path({str(destination)!r})))
'''
        completed = original_run([sys.executable, "-I", "-B", "-c", script], capture_output=True,
                                 text=True, stdin=subprocess.DEVNULL, timeout=kwargs["timeout"], check=False,
                                 env={"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"})
        assert completed.stderr == "", completed.stderr
        print(completed.stdout, end="")
        pids.append(json.loads((destination / "sql.json").read_text())["pid"])
        return completed
    monkeypatch.setattr(cloud_dev.subprocess, "run", controlled_child)
    capture = io.StringIO()
    with redirect_stdout(capture):
        if failed_group:
            with pytest.raises(RuntimeError, match="CF_PG9_GROUP_COMPONENT8_EXIT_7"):
                cloud_dev.pg9_module_sequence(output, 15)
        else:
            assert cloud_dev.pg9_module_sequence(output, 15) == 0
        cloud_dev.export_pg9_reports(output, "nine", 7 if failed_group else 0, manifest, cloud_dev.pg9_selected_nodes("nine"))
    assert starts == (["component8"] if failed_group else ["component8", "legacy1"])
    assert len(pids) == len(set(pids))
    if not failed_group:
        assert 0 < limits[1] < limits[0] < 15
    saved = tmp_path / "saved"
    saved.mkdir()
    prefix = "".join(_frame(tmp_path, phase, 0, manifest) for phase in ("identity", "qt", "one"))
    log = tmp_path / "captured.log"
    log.write_text(prefix + capture.getvalue())
    proofs = cloud_dev.collect_pg9_reports(log, saved, manifest)
    assert cloud_dev.pg9_export_order(proofs)
    index = json.loads((saved / "nine/sql.json").read_text())
    for group in starts:
        original = (output / group / "sql.json").read_bytes()
        assert (saved / "nine" / group / "sql.json").read_bytes() == original
        data = json.loads(original)
        assert data["checks"]["same_key"] == group and data["cases"][group]["complete"]
        assert index["module_reports"][group]["sha256"] == hashlib.sha256(original).hexdigest()
    if failed_group:
        assert index["module_reports"]["legacy1"]["state"] == "missing"
        assert not (output / "legacy1").exists()
        assert proofs["component8"]["exit_code"] == 7
    else:
        assert list(proofs) == list(cloud_dev.PG9_EXPORT_PHASES)
        cloud_dev.pg9_check_module_readback(saved)
        diagnostics = json.loads((saved / "nine/legacy1/legacy-diagnostics.json").read_text())
        assert diagnostics["exec_authorized"] is False and diagnostics["date_files"]


@pytest.mark.parametrize("damage", ["missing", "duplicate", "extra", "skipped", "error"])
def test_pg9_aggregate_rejects_incomplete_or_duplicate_nine_without_merging_sql(tmp_path, damage):
    output = tmp_path / "nine"
    output.mkdir()
    originals = {}
    for group in cloud_dev.PG9_MODULE_GROUPS:
        folder = output / group
        folder.mkdir()
        originals[group] = json.dumps({"checks": {"same_key": group}, "cases": {group: [1, 2, 3]}}).encode()
        (folder / "sql.json").write_bytes(originals[group])
        tree = cloud_dev.ET.Element("testsuites")
        suite = cloud_dev.ET.SubElement(tree, "testsuite")
        nodes = cloud_dev.pg9_selected_nodes(group)
        if group == "component8":
            if damage == "missing":
                nodes = nodes[1:]
            elif damage in {"duplicate", "extra"}:
                nodes = [*nodes, nodes[0] if damage == "duplicate" else "tests/test_extra.py::test_extra"]
        for node in nodes:
            case = cloud_dev.ET.SubElement(suite, "testcase", classname=node.split("::")[0][:-3].replace("/", "."), name=node.split("::")[-1])
            if group == "legacy1" and damage in {"skipped", "error"}:
                cloud_dev.ET.SubElement(case, damage)
        cloud_dev.ET.ElementTree(tree).write(folder / "junit.xml")
    cloud_dev.pg9_aggregate_modules(output)
    with pytest.raises(RuntimeError, match="CF_PG9_JUNIT"):
        cloud_dev.pg9_check_junit(output / "junit.xml", cloud_dev.pg9_selected_nodes("nine"))
    for group in cloud_dev.PG9_MODULE_GROUPS:
        assert (output / group / "sql.json").read_bytes() == originals[group]
    index = json.loads((output / "sql.json").read_text())
    assert set(index["module_reports"]) == set(cloud_dev.PG9_MODULE_GROUPS)


def test_pg9_diagnostics_read_mounts_inode_mode_and_shebang_without_execution(tmp_path, monkeypatch):
    date = tmp_path / "legacy1/pytest/case/valid/bin/date"
    date.parent.mkdir(parents=True)
    date.write_text("#!" + sys.executable + "\nraise SystemExit('must never execute')\n")
    before = (date.stat().st_ino, date.stat().st_mode, date.read_bytes())
    monkeypatch.setattr(cloud_dev.subprocess, "run", lambda *args, **kwargs: pytest.fail("diagnostics executed a process"))
    result = cloud_dev.pg9_legacy_diagnostics(tmp_path / "legacy1")
    assert result["mounts"] and result["exec_authorized"] is False and result["mount_or_mode_changed"] is False
    observed = result["date_files"][0]
    assert observed["inode"] == before[0] and observed["mode"] == oct(before[1])
    assert observed["shebang_targets"][0]["resolved"] == str(Path(sys.executable).resolve())
    assert before == (date.stat().st_ino, date.stat().st_mode, date.read_bytes())


@pytest.mark.parametrize("damage", [None, "legacy_noexec", "parent_exec", "data_exec", "source_rw", "root_rw", "legacy_device", "legacy_suid", "capacity"])
def test_pg9_legacy_scope_requires_exact_private_exec_mount_without_executing_date(tmp_path, monkeypatch, damage):
    scratch = tmp_path / "legacy"
    scratch.mkdir(mode=0o700)
    date = scratch / "pytest/case/valid/bin/date"
    date.parent.mkdir(parents=True)
    date.write_text("#!" + sys.executable + "\nraise SystemExit('must never execute')\n")
    date.chmod(0o700)
    before = (date.stat().st_dev, date.stat().st_ino, date.stat().st_mode, date.read_bytes())
    source = tmp_path / "source"
    source.mkdir()
    mounts = {"/": ("ro", "overlay"), str(source): ("ro", "bind"),
              "/tmp": ("rw,nosuid,nodev,noexec", "tmpfs"),
              "/var/lib/postgresql/data": ("rw,nosuid,nodev,noexec", "tmpfs"),
              str(scratch): ("rw,nosuid,nodev", "tmpfs")}
    if damage == "legacy_noexec":
        mounts[str(scratch)] = ("rw,nosuid,nodev,noexec", "tmpfs")
    elif damage == "legacy_suid":
        mounts[str(scratch)] = ("rw,nodev", "tmpfs")
    elif damage == "legacy_device":
        mounts[str(scratch)] = ("rw,nosuid,nodev", "ext4")
    elif damage in {"parent_exec", "data_exec"}:
        mounts["/tmp" if damage == "parent_exec" else "/var/lib/postgresql/data"] = ("rw,nosuid,nodev", "tmpfs")
    elif damage in {"source_rw", "root_rw"}:
        mounts[str(source) if damage == "source_rw" else "/"] = ("rw", "bind")
    raw = "".join(f"{index} 1 0:1 / {path} {options} - {kind} controlled rw\n"
                  for index, (path, (options, kind)) in enumerate(mounts.items(), 2))
    original_open, original_statvfs = Path.open, os.statvfs
    def read_mounts(path, *args, **kwargs):
        return io.StringIO(raw) if str(path) == "/proc/self/mountinfo" else original_open(path, *args, **kwargs)
    def capacity(path):
        if Path(path) == scratch:
            return SimpleNamespace(f_blocks=32768 if damage != "capacity" else 32769, f_frsize=4096, f_flag=0)
        return original_statvfs(path)
    monkeypatch.setattr(Path, "open", read_mounts)
    monkeypatch.setattr(os, "statvfs", capacity)
    monkeypatch.setattr(cloud_dev, "PG9_LEGACY_TMP", scratch)
    monkeypatch.setattr(cloud_dev, "ROOT", source)
    monkeypatch.setattr(cloud_dev.subprocess, "run", lambda *args, **kwargs: pytest.fail("scope diagnostics executed a process"))
    result = cloud_dev.pg9_legacy_diagnostics(tmp_path / "reports", scratch / "pytest", exec_authorized=True)
    assert result["date_files"][0]["inode"] == before[1]
    if damage is None:
        cloud_dev.pg9_check_legacy_scope(result)
    else:
        with pytest.raises(RuntimeError, match="CF_PG9_LEGACY_EXEC_(SCOPE|MOUNT)"):
            cloud_dev.pg9_check_legacy_scope(result)
    assert before == (date.stat().st_dev, date.stat().st_ino, date.stat().st_mode, date.read_bytes())


def test_pg9_frozen_template_bind_drift_blocks_pytest_and_exports_failure(tmp_path, monkeypatch, capsys):
    import pwd

    source, _manifest = _controlled_module_source(tmp_path)
    (source / "docs/recovery_coverage_manifest.template.json").write_text('{"changed":true}')
    monkeypatch.setattr(cloud_dev, "ROOT", source)
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_name="costflow"))
    monkeypatch.setattr(pytest, "main", lambda *args, **kwargs: pytest.fail("pytest ran after frozen input drift"))
    output = tmp_path / "one"
    assert cloud_dev.pg9_container_side("one", output) == 1
    state = json.loads((output / "phase.json").read_text())
    assert state["failure"]["message"] == "CF_PG9_BIND_CONTENT"
    assert not (output / "sql.json").exists()
    assert cloud_dev.PG9_FRAME_PREFIX in capsys.readouterr().out


def test_pg9_module_budget_exhaustion_preserves_first_sql_and_does_not_start_legacy(tmp_path, monkeypatch):
    output = tmp_path / "nine"
    output.mkdir()
    commands = []
    original = b'{"checks":{"component_only":true},"cases":{"all_eight":true}}\n'
    def controlled(argv, **kwargs):
        commands.append(argv)
        folder = Path(argv[argv.index("--output") + 1])
        folder.mkdir()
        (folder / "sql.json").write_bytes(original)
        (folder / "junit.xml").write_text('<testsuites><testsuite/></testsuites>')
        return SimpleNamespace(returncode=0)
    times = iter([0, 1, 180])
    with monkeypatch.context() as patch:
        patch.setattr(cloud_dev.time, "monotonic", lambda: next(times))
        patch.setattr(cloud_dev.subprocess, "run", controlled)
        with pytest.raises(TimeoutError, match="CF_PG9_MODULE_DEADLINE"):
            cloud_dev.pg9_module_sequence(output, 180)
    assert len(commands) == 1 and commands[0][commands[0].index("--phase") + 1] == "component8"
    assert float(commands[0][commands[0].index("--budget-seconds") + 1]) < 180
    assert (output / "component8/sql.json").read_bytes() == original
    assert not (output / "legacy1").exists()
    assert json.loads((output / "sql.json").read_text())["module_reports"]["legacy1"]["state"] == "missing"

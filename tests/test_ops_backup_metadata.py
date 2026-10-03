"""Local synthetic filesystem checks; never TAT, SSH, Docker or real account data."""

from __future__ import annotations

import ast
import builtins
import io
import json
import os
import signal
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

if sys.platform != "linux":
    pytest.skip("fixed local metadata probe targets Ubuntu Linux", allow_module_level=True)

from scripts import ops_backup_metadata as probe  # noqa: E402 -- Linux-only native APIs

SECRET = "NEVER-RETURN-SYNTHETIC-TOKEN-OR-BUSINESS-BYTES"
NATIVE_SUBPROCESS_RUN = subprocess.run
NATIVE_POPEN = subprocess.Popen


@pytest.fixture(autouse=True)
def no_external_actions(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("metadata probe attempted an external action")

    for target, name in ((subprocess, "Popen"), (socket, "socket"), (os, "system")):
        monkeypatch.setattr(target, name, forbidden)
    previous_alarm = signal.getsignal(signal.SIGALRM)
    yield
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, previous_alarm)


@pytest.fixture
def tree(tmp_path):
    def write(path, data, mode=0o600):
        target = tmp_path / path.lstrip("/")
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        target.write_text(data)
        target.chmod(mode)
        return target

    return tmp_path, write


def view(root):
    return probe.LocalView(str(root), owners={os.getuid()})


def base(tree):
    root, write = tree
    write(
        "/opt/costflow/backup.sh",
        'BACKUP_DIR="${COSTFLOW_BACKUP_DIR:-/opt/costflow/backups}"\nRCLONE_REMOTE="${COSTFLOW_RCLONE_REMOTE:-onedrive:costflow-backups}"\nRCLONE_CONFIG_FILE="${COSTFLOW_RCLONE_CONFIG:-}"\nTOKEN="'
        + SECRET
        + '"\n',
        0o700,
    )
    write(
        "/opt/costflow/onedrive-upload.sh",
        'CFG="${RCLONE_CONFIG:-/home/ubuntu/.config/rclone/rclone.conf}"\nREMOTE="${COSTFLOW_ONEDRIVE_REMOTE:-onedrive:CostFlowBackups}"\n',
        0o700,
    )
    write(
        "/etc/cron.d/costflow-backup",
        '0 * * * * root COSTFLOW_RCLONE_CONFIG=/home/ubuntu/.config/rclone/rclone.conf /opt/costflow/backup.sh >> /private/log 2>&1\nIGNORED_SECRET="'
        + SECRET
        + '"\n',
    )
    write("/etc/cron.d/costflow-onedrive", "30 1 * * * ubuntu /opt/costflow/onedrive-upload.sh\n")
    write(
        "/home/ubuntu/.config/rclone/rclone.conf",
        '[onedrive]\ntype = onedrive\ntoken = {"access_token":"'
        + SECRET
        + '","refresh_token":"'
        + SECRET
        + '"}\nclient_secret = '
        + SECRET
        + "\n[personal]\ntype = local\ndescription = "
        + SECRET
        + "\n",
    )
    dump = write("/opt/costflow/backups/hourly/costflow-20261003-110000.dump.zst", SECRET)
    write(
        "/opt/costflow/backups/hourly/" + dump.name + ".sha256", "1" * 64 + "  " + dump.name + "\n"
    )
    write("/opt/costflow/backups/hourly/costflow-20261003-120000.dump.zst.tmp", SECRET)
    write("/opt/costflow/volumes/db/backup.sh", SECRET)
    write("/home/ubuntu/private-photos/backup.sh", SECRET)
    return root


def test_actual_bounded_filesystem_discovery_redacts_and_never_opens_dump(tree, monkeypatch):
    root = base(tree)
    local = view(root)
    opened = []
    original = local.read
    original_open = os.open

    def readonly_open(path, flags, *args, **kwargs):
        assert not flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC)
        return original_open(path, flags, *args, **kwargs)

    def read(path, *args, **kwargs):
        opened.append(path)
        assert not probe.ARTIFACT.fullmatch(Path(path).name), "dump bytes must never be opened"
        assert "private-photos" not in path and "/volumes/" not in path
        return original(path, *args, **kwargs)

    monkeypatch.setattr(local, "read", read)
    monkeypatch.setattr(os, "open", readonly_open)
    result = probe.collect(local)
    rendered = json.dumps(result)
    assert (
        SECRET not in rendered
        and "access_token" not in rendered
        and "client_secret" not in rendered
    )
    assert len(result["scripts"]) == 2
    routes = {
        route["prefix"] for item in result["scripts"] for route in item["declarations"]["routes"]
    }
    assert routes == {"costflow-backups", "CostFlowBackups"}
    assert result["configs"][0]["selected_remote_types"] == [
        {"alias": "onedrive", "type": "onedrive"}
    ]
    assert "personal" not in rendered
    assert result["matching_cron"][0]["declarations"]["config_paths"] == [
        "/home/ubuntu/.config/rclone/rclone.conf"
    ]
    artifact = result["backups"][0]["latest"][0]
    assert artifact["bytes"] == len(SECRET)
    assert artifact["recorded_sha256_assertion"] == "1" * 64
    assert artifact["hash_verified"] is False and artifact["completed_at"] is None
    assert result["scope"]["dump_contents_read"] is False
    assert result["scope"]["effective_runtime_route_verified"] is False
    assert len(rendered.encode()) < probe.MAX_OUTPUT
    assert not any(".env" in path or "private" in path for path in opened)


def test_discovery_finds_unknown_script_only_in_known_costflow_subtree(tree):
    root, write = tree
    write(
        "/home/ubuntu/costflow-234-abcd/admin_service/backup.sh",
        'RCLONE_REMOTE="onedrive:costflow-backups"\n',
    )
    write(
        "/home/ubuntu/supabase/scripts/cf-backup.sh",
        '#!/bin/bash\nBACKUP_DIR="/home/ubuntu/backups"\n',
    )
    write("/home/ubuntu/photos/admin_service/backup.sh", SECRET)
    write("/home/ubuntu/costflow-234-abcd/admin_service/deeper/backup.sh", SECRET)
    scripts = probe.collect(view(root))["scripts"]
    assert {item["path"] for item in scripts} == {
        "/home/ubuntu/costflow-234-abcd/admin_service/backup.sh",
        "/home/ubuntu/supabase/scripts/cf-backup.sh",
    }


@pytest.mark.parametrize(
    "text",
    [
        'REMOTE="$(touch /tmp/SHOULD-NOT-EXIST):CostFlowBackups"',
        'CFG="/etc/shadow"',
        'CFG="/opt/costflow/../../etc/rclone.conf"',
        'CFG="/opt/supabase/volumes/db/rclone.conf"',
        'BACKUP_DIR="/opt/supabase/volumes/db"',
        'REMOTE="${UNRECOGNIZED_SECRET:-onedrive:CostFlowBackups}"',
        'REMOTE="onedrive:CostFlowBackups"\nREMOTE="onedrive:costflow-backups"',
        'REMOTE="' + SECRET * 20 + '"',
    ],
)
def test_shell_expressions_external_paths_and_duplicate_routes_are_unresolved(text):
    result = probe.declarations(text)
    assert result["unresolved"] is True
    assert SECRET not in json.dumps(result)
    assert not result["config_paths"] and not result["backup_roots"]


@pytest.mark.parametrize(
    "target", ["leaf_symlink", "parent_symlink", "hardlink", "public_config", "writable_parent"]
)
def test_refuses_unsafe_path_boundaries_before_any_sensitive_read(tree, target):
    root, write = tree
    outside = write("/outside/private", SECRET)
    if target == "leaf_symlink":
        config = root / "home/ubuntu/.config/rclone/rclone.conf"
        config.parent.mkdir(mode=0o700, parents=True)
        config.symlink_to(outside)
    elif target == "parent_symlink":
        (root / "home/ubuntu/.config").mkdir(mode=0o700, parents=True)
        (root / "home/ubuntu/.config/rclone").symlink_to(outside.parent, target_is_directory=True)
    elif target == "hardlink":
        config = root / "home/ubuntu/.config/rclone/rclone.conf"
        config.parent.mkdir(mode=0o700, parents=True)
        os.link(outside, config)
    elif target == "public_config":
        write("/home/ubuntu/.config/rclone/rclone.conf", SECRET, 0o644)
    else:
        config = write("/home/ubuntu/.config/rclone/rclone.conf", SECRET)
        config.parent.chmod(0o777)
    with pytest.raises((probe.ProbeError, OSError)):
        probe.collect(view(root))


@pytest.mark.parametrize(
    "content,code",
    [
        ("[onedrive]\ntype=onedrive\n[onedrive]\ntype=local\n", "duplicate_selected_remote"),
        ("[onedrive]\ntype=onedrive\ntype=local\n", "duplicate_remote_type"),
        ("[onedrive]\ntype=" + SECRET + "\n", "remote_type_invalid"),
    ],
)
def test_remote_parser_refuses_ambiguous_types_without_returning_secrets(content, code):
    with pytest.raises(probe.ProbeError, match=code):
        probe.remote_types(content, {"onedrive"})


def test_encrypted_config_is_not_decrypted_or_treated_as_plaintext(tree):
    root = base(tree)
    config = root / "home/ubuntu/.config/rclone/rclone.conf"
    config.write_text("RCLONE_ENCRYPT_V0:\n" + SECRET)
    result = probe.collect(view(root))
    assert result["configs"][0]["encrypted_configuration"] is True
    assert result["configs"][0]["selected_remote_types"] == []
    assert SECRET not in json.dumps(result)


def test_file_size_deadline_and_traversal_budgets_stop_discovery(tree, monkeypatch):
    root, write = tree
    write("/opt/costflow/backup.sh", "#" * (probe.MAX_FILE + 1))
    with pytest.raises(probe.ProbeError, match="input_limit_exceeded"):
        probe.collect(view(root))
    expired = view(root)
    expired.deadline = 0
    with pytest.raises(probe.ProbeError, match="deadline_exceeded"):
        probe.collect(expired)
    monkeypatch.setattr(probe, "MAX_DIRECTORY", 1)
    write("/opt/costflow/extra", "")
    with pytest.raises(probe.ProbeError, match="metadata_traversal_limit"):
        probe.collect(view(root))


def test_read_detects_replacement_race(tree, monkeypatch):
    root, write = tree
    path = write("/opt/costflow/backup.sh", 'REMOTE="onedrive:CostFlowBackups"\n')
    replacement = write("/opt/costflow/replacement", SECRET)
    original = os.read
    changed = False

    def racing(fd, count):
        nonlocal changed
        data = original(fd, count)
        if not changed:
            changed = True
            os.replace(replacement, path)
        return data

    monkeypatch.setattr(os, "read", racing)
    with pytest.raises(probe.ProbeError, match="input_changed_during_read"):
        view(root).read("/opt/costflow/backup.sh")


def owner_metadata():
    return {
        "schema": "costflow.recovery_metadata.v1",
        "instance_id": probe.INSTANCE,
        "captured_at": "2026-10-03T11:00:00Z",
        "source_fingerprint_sha256": "a" * 64,
        "migration_ledger_sha256": "b" * 64,
        "coverage": {
            key: "unknown"
            for key in (
                "all_databases",
                "global_roles",
                "attachments",
                "configuration",
                "decryption_material",
            )
        },
        "backups": {
            "hourly": {
                "completed_at": "2026-10-03T10:59:00Z",
                "artifact_sha256": "c" * 64,
                "bytes": 123,
                "complete": True,
                "readback_verified": True,
                "source_fingerprint_sha256": "a" * 64,
            },
            "daily_secondary": None,
        },
    }


def test_existing_completion_record_stays_an_unbound_owner_assertion(tree):
    root, write = tree
    write(probe.METADATA, json.dumps(owner_metadata()))
    record = probe.collect(view(root))["prior_owner_completion_metadata"]
    assert record["backups"]["hourly"]["bytes"] == 123
    assert record["assertion_only"] is True
    assert record["local_artifact_binding_verified"] is False


@pytest.mark.parametrize(
    "mutation",
    [
        "extra_secret",
        "wrong_type",
        "invalid_date",
        "completion_after_capture",
        "source_mismatch",
        "duplicate_json_key",
    ],
)
def test_malformed_completion_records_never_export_opaque_values(tree, mutation):
    root, write = tree
    record = owner_metadata()
    if mutation == "extra_secret":
        record["token"] = SECRET
    elif mutation == "wrong_type":
        record["backups"]["hourly"]["bytes"] = SECRET
    elif mutation == "invalid_date":
        record["captured_at"] = "2026-99-03T11:00:00Z"
    elif mutation == "completion_after_capture":
        record["backups"]["hourly"]["completed_at"] = "2026-10-04T11:00:00Z"
    elif mutation == "source_mismatch":
        record["backups"]["hourly"]["source_fingerprint_sha256"] = "e" * 64
    content = json.dumps(record)
    if mutation == "duplicate_json_key":
        content = content[:-1] + ',"schema":"' + SECRET + '"}'
    write(probe.METADATA, content)
    with pytest.raises(probe.ProbeError, match="completion_metadata_invalid") as error:
        probe.collect(view(root))
    assert SECRET not in str(error.value)


def test_main_output_limit_and_unknown_errors_emit_only_generic_json(tree, monkeypatch, capsys):
    root = base(tree)
    monkeypatch.setattr(probe, "_preflight", lambda: view(root))
    monkeypatch.setattr(probe, "MAX_OUTPUT", 10)
    assert probe.main() == 1
    assert json.loads(capsys.readouterr().out)["error"] == "output_limit_exceeded"
    monkeypatch.setattr(
        probe, "collect", lambda _view: (_ for _ in ()).throw(probe.ProbeError(SECRET))
    )
    assert probe.main() == 1
    output = capsys.readouterr().out
    assert SECRET not in output and json.loads(output)["error"] == "local_metadata_unavailable"


@pytest.mark.parametrize(
    "failure,code",
    [
        (None, None),
        ("entry", "temporary_fixed_entry_required"),
        ("argument", "temporary_fixed_entry_required"),
        ("runtime", "ubuntu_python310_required"),
        ("flags", "isolated_interpreter_required"),
        ("uid", "owner_root_execution_required"),
        ("env", "unsafe_startup_environment"),
    ],
)
def test_temporary_startup_contract_precedes_sensitive_imports(failure, code):
    entry = probe.ENTRY_PREFIX + "a" * 64 + "/probe.py"
    runtime = SimpleNamespace(
        argv=[entry],
        platform="linux",
        executable="/usr/bin/python3.10",
        version_info=(3, 10, 12),
        flags=SimpleNamespace(isolated=1, no_site=1, dont_write_bytecode=1),
        stdout=io.StringIO(),
    )
    environment = {"HOME": SECRET}
    directories = []
    operating = SimpleNamespace(
        getuid=lambda: 0, geteuid=lambda: 0, environ=environment, chdir=directories.append
    )
    file = entry
    if failure == "entry":
        file = str(probe.__file__)
    elif failure == "argument":
        runtime.argv.append("--arbitrary-path=/etc/shadow")
    elif failure == "runtime":
        runtime.version_info = (3, 13, 7)
    elif failure == "flags":
        runtime.flags.no_site = 0
    elif failure == "uid":
        operating.getuid = lambda: 998
    elif failure == "env":
        environment["LD_PRELOAD"] = SECRET

    class ImportBoundary(Exception):
        pass

    def importing(name, *_args, **_kwargs):
        if name == "sys":
            return runtime
        if name == "os":
            assert failure not in {"entry", "argument", "runtime", "flags"}
            return operating
        assert code is None
        assert environment == {} and directories == ["/"]
        raise ImportBoundary

    source = Path(probe.__file__).read_text()
    ast.parse(source, feature_version=(3, 10))
    namespace = {
        "__name__": "__main__",
        "__file__": file,
        "__builtins__": dict(vars(builtins), __import__=importing),
    }
    with pytest.raises(ImportBoundary if code is None else SystemExit):
        exec(compile(source, file, "exec"), namespace)
    if code is not None:
        assert json.loads(runtime.stdout.getvalue())["error"] == code
        assert SECRET not in runtime.stdout.getvalue()


def test_python310_syntax_and_no_subprocess_network_or_write_capability_imports():
    source = Path(probe.__file__).read_text()
    tree = ast.parse(source, feature_version=(3, 10))
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert imported <= {
        "sys",
        "os",
        "hashlib",
        "json",
        "re",
        "resource",
        "signal",
        "stat",
        "time",
    }
    assert "datetime.UTC" not in source and "os.environ.get" not in source
    assert "subprocess" not in imported and "socket" not in imported


@pytest.mark.parametrize(
    "failure,code",
    [
        (None, None),
        ("hash", "temporary_source_hash_mismatch"),
        ("path", "untrusted_python_path"),
        ("module", "untrusted_python_module"),
        ("distribution", "ubuntu_2204_required"),
        ("namespace", "host_namespace_required"),
        ("limits", "limit_failure"),
    ],
)
def test_preflight_pins_source_runtime_and_enforces_limits_before_target_reads(
    monkeypatch, failure, code
):
    source = Path(probe.__file__).read_text()
    hashlib = __import__("hashlib")
    digest = hashlib.sha256(source.encode()).hexdigest()
    target_reads = []
    limits = {}

    class FakeView:
        def __init__(self, owners=(0,)):
            self.owners = frozenset(owners)

        def info(self, _path):
            return None

        def read(self, path, *_args):
            if path == probe.__file__:
                return source
            assert path == "/usr/lib/os-release"
            return (
                'ID=ubuntu\nVERSION_ID="'
                + ("24.04" if failure == "distribution" else "22.04")
                + '"\n'
            )

        def directory(self, path):
            assert path == "/home"
            assert len(limits) == 5
            target_reads.append(path)
            return 123456789

    operating = SimpleNamespace(
        getuid=lambda: 0,
        geteuid=lambda: 0,
        environ={},
        chdir=lambda _path: None,
        close=lambda fd: None,
    )

    def metadata(path, **_kwargs):
        if path == "ubuntu":
            return SimpleNamespace(st_mode=0o40700, st_uid=1000)
        return SimpleNamespace(
            st_ino=2 if failure == "namespace" and path.endswith("self/ns/net") else 1
        )

    operating.stat = metadata
    runtime = SimpleNamespace(path=["/usr/lib/python3.10"], modules={})
    if failure == "path":
        runtime.path.append("/attacker")
    if failure == "module":
        runtime.modules["attacker"] = SimpleNamespace(__file__="/attacker/SECRET.py")

    def setlimit(kind, bounds):
        if failure == "limits":
            raise RuntimeError("limit_failure")
        limits[kind] = bounds

    monkeypatch.setattr(probe, "LocalView", FakeView)
    monkeypatch.setattr(probe, "sys", runtime)
    monkeypatch.setattr(probe, "os", operating)
    monkeypatch.setattr(probe, "_startup_error", lambda: None)
    monkeypatch.setattr(probe, "_entry_digest", lambda: "0" * 64 if failure == "hash" else digest)
    monkeypatch.setattr(probe.resource, "setrlimit", setlimit)
    monkeypatch.setattr(builtins, "open", lambda *_args, **_kwargs: io.StringIO("systemd\n"))
    if code:
        with pytest.raises((probe.ProbeError, RuntimeError), match=code):
            probe._preflight()
        assert target_reads == []
    else:
        result = probe._preflight()
        assert result.owners == {0, 1000} and target_reads == ["/home"]
        assert limits[probe.resource.RLIMIT_CORE] == (0, 0)
        assert limits[probe.resource.RLIMIT_AS] == (128 * 1024 * 1024,) * 2
        assert limits[probe.resource.RLIMIT_CPU] == (5, 5)
        assert limits[probe.resource.RLIMIT_NOFILE] == (32, 32)
        assert limits[probe.resource.RLIMIT_FSIZE] == (probe.MAX_OUTPUT,) * 2


def test_budget_failures_leave_no_partial_success_output(tree, monkeypatch, capsys):
    root, write = tree
    write("/opt/costflow/backup.sh", "x" * (probe.MAX_FILE + 1))
    monkeypatch.setattr(probe, "_preflight", lambda: view(root))
    assert probe.main() == 1
    output = capsys.readouterr().out
    assert json.loads(output) == {
        "schema": probe.SCHEMA,
        "status": "blocked",
        "error": "input_limit_exceeded",
    }
    assert "scripts" not in output


def test_retained_backup_scripts_parse_without_execution(tree):
    root, write = tree
    repository = Path(probe.__file__).resolve().parents[1]
    for name in ("backup.sh", "onedrive-upload.sh"):
        write("/opt/costflow/" + name, (repository / "admin_service" / name).read_text())
    result = probe.collect(view(root))
    routes = {
        route["prefix"]
        for script in result["scripts"]
        for route in script["declarations"]["routes"]
    }
    assert routes == {"CostFlowBackups", "costflow-backups"}
    assert result["scope"]["subprocesses_started"] == 0


def test_invalid_saved_checksum_is_visible_and_never_accepted(tree):
    root = base(tree)
    receipt = root / "opt/costflow/backups/hourly/costflow-20261003-110000.dump.zst.sha256"
    receipt.write_text(SECRET)
    record = probe.collect(view(root))["backups"][0]["latest"][0]
    assert record["checksum_receipt_status"] == "invalid"
    assert record["recorded_sha256_assertion"] is None
    assert record["hash_verified"] is False
    assert SECRET not in json.dumps(record)


def test_native_linux_budgeted_collector_on_synthetic_files_only(tree, monkeypatch):
    root = base(tree)
    monkeypatch.setattr(subprocess, "Popen", NATIVE_POPEN)
    program = (
        "import json, os, resource, runpy, sys\n"
        "module = runpy.run_path(sys.argv[1], run_name='synthetic_test_only')\n"
        "module['_resource_limits']()\n"
        "assert resource.getrlimit(resource.RLIMIT_AS) == (134217728,134217728)\n"
        "assert resource.getrlimit(resource.RLIMIT_CPU) == (5,5)\n"
        "assert resource.getrlimit(resource.RLIMIT_NOFILE) == (32,32)\n"
        "assert resource.getrlimit(resource.RLIMIT_CORE) == (0,0)\n"
        "assert resource.getrlimit(resource.RLIMIT_FSIZE) == (8192,8192)\n"
        "result = module['collect'](module['LocalView'](sys.argv[2], owners={os.getuid()}))\n"
        "assert not result['scope']['runtime_preflight_verified']\n"
        "print(json.dumps(result, separators=(',',':')))\n"
    )
    completed = NATIVE_SUBPROCESS_RUN(
        [sys.executable, "-I", "-S", "-B", "-c", program, probe.__file__, str(root)],
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert completed.stderr == "" and len(completed.stdout.encode()) <= probe.MAX_OUTPUT
    result = json.loads(completed.stdout)
    assert SECRET not in completed.stdout
    assert len(result["scripts"]) == 2 and result["scope"]["production_restore_accepted"] is False


def test_real_repository_entry_refuses_before_discovery(monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", NATIVE_POPEN)
    completed = NATIVE_SUBPROCESS_RUN(
        [sys.executable, "-I", "-S", "-B", probe.__file__],
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert completed.returncode == 1 and completed.stderr == ""
    assert json.loads(completed.stdout) == {
        "schema": probe.SCHEMA,
        "status": "blocked",
        "error": "temporary_fixed_entry_required",
    }


def test_temporary_operation_artifacts_bind_exact_source_and_no_activation():
    root = Path(probe.__file__).resolve().parents[1]
    hashlib = __import__("hashlib")
    scope = json.loads((root / "docs/ops_backup_metadata_probe.scope.json").read_text())
    source = (root / scope["source_file"]).read_bytes()
    command = (root / scope["command_file"]).read_bytes()
    assert scope["source_sha256"] == hashlib.sha256(source).hexdigest()
    assert scope["command_sha256"] == hashlib.sha256(command).hexdigest()
    assert scope["command_bytes"] == len(command) and not command.endswith(b"\n")
    assert scope["temporary_entry"] == probe.ENTRY_PREFIX + scope["source_sha256"] + "/probe.py"
    assert (
        command.decode()
        == "exec /usr/bin/env -i /usr/bin/timeout --signal=TERM --kill-after=3s 40s /usr/bin/python3.10 -I -S -B "
        + scope["temporary_entry"]
    )
    assert not any(
        scope[key]
        for key in (
            "enabled",
            "execution_approved",
            "temporary_staging_approved",
            "ready_for_server_execution",
            "remote_calls_or_rclone_execution",
            "uploads_or_backup_deletion",
        )
    )
    assert scope["interpreter_sha256"] is None and scope["owner_action_window_utc"] is None
    assert scope["saved_report_command_unchanged"] == "cmd-im4yg8hw"

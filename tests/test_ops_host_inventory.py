"""Synthetic boundary tests only: no Docker, TAT, SSH or server execution."""

from __future__ import annotations

import ast
import builtins
import io
import json
import stat
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from scripts import ops_host_inventory as inventory


@pytest.mark.parametrize(
    "failure,code",
    [
        (None, None),
        ("arguments", "fixed_entry_required"),
        ("user", "root_host_required"),
        ("flags", "isolated_interpreter_required"),
        ("environment", "unsafe_startup_environment"),
    ],
)
def test_direct_entry_guards_before_nonfrozen_imports(failure, code):
    environment = {"OPENSSL_CONF": "/attacker/engine.conf", "HOME": "/attacker"}
    directories = []
    output = io.StringIO()
    runtime = SimpleNamespace(
        argv=[inventory.ENTRY],
        platform="linux",
        executable="/usr/bin/python3.10",
        version_info=(3, 10, 12),
        stdout=output,
        flags=SimpleNamespace(isolated=1, no_site=1, dont_write_bytecode=1),
    )
    operating = SimpleNamespace(
        environ=environment,
        getuid=lambda: 0,
        geteuid=lambda: 0,
        chdir=directories.append,
    )
    if failure == "arguments":
        runtime.argv.append("--target=attacker")
    elif failure == "user":
        operating.getuid = lambda: 1000
    elif failure == "flags":
        runtime.flags.no_site = 0
    elif failure == "environment":
        environment["LD_PRELOAD"] = "SECRET"

    class SafeImportBoundary(Exception):
        pass

    def importing(name, *args, **kwargs):
        if name == "sys":
            return runtime
        if name == "os":
            assert failure not in {"arguments", "flags"}, "Unsafe interpreter reached os import"
            return operating
        assert code is None, "Untrusted entry reached an environment-sensitive import"
        assert environment == {} and directories == ["/"]
        raise SafeImportBoundary

    namespace = {
        "__name__": "__main__",
        "__file__": inventory.ENTRY,
        "__builtins__": dict(vars(builtins), __import__=importing),
    }
    source = Path(inventory.__file__).read_text(encoding="utf-8")
    ast.parse(source, feature_version=(3, 10))
    with pytest.raises(SafeImportBoundary if code is None else SystemExit):
        exec(compile(source, inventory.ENTRY, "exec"), namespace)
    if code is not None:
        assert json.loads(output.getvalue()) == {
            "schema": inventory.SCHEMA,
            "status": "blocked",
            "error": code,
        }
        assert "SECRET" not in output.getvalue()


@pytest.fixture(autouse=True)
def synthetic_posix_metadata(monkeypatch):
    """Model the fixed Linux host boundary without using the caller's filesystem."""
    original_base = (str(inventory.DOCKER), "--config", str(inventory.CONFIG), "--host", "unix:///run/docker.sock")
    assert inventory.BASE == original_base
    assert all(command[:5] == original_base for command in inventory.COMMANDS.values())
    monkeypatch.setattr(inventory, "Path", PurePosixPath)
    for name, path in {
        "SCRIPT": inventory.ENTRY,
        "APPROVAL": "/etc/costflow-host-inventory/approval.json",
        "METADATA": "/etc/costflow-host-inventory/recovery-metadata.json",
        "CONFIG": "/etc/costflow-host-inventory/docker",
        "PYTHON": "/usr/bin/python3.10",
        "DOCKER": "/usr/bin/docker",
        "SOCKET": "/run/docker.sock",
    }.items():
        assert getattr(inventory, name).as_posix() == path
        monkeypatch.setattr(inventory, name, PurePosixPath(path))
    base = (str(inventory.DOCKER), "--config", str(inventory.CONFIG), "--host", "unix:///run/docker.sock")
    monkeypatch.setattr(inventory, "BASE", base)
    monkeypatch.setattr(inventory, "COMMANDS", {
        key: (*base, *command[5:]) for key, command in inventory.COMMANDS.items()
    })
    # Timer wiring is a contract test, not a native alarm execution. Windows has
    # no SIGALRM/setitimer; the alarm test below records and invokes this seam.
    monkeypatch.setattr(inventory, "signal", SimpleNamespace(
        SIGALRM=14, ITIMER_REAL=0, signal=lambda *_: None, setitimer=lambda *_: None,
    ))


@pytest.fixture(autouse=True)
def forbid_real_processes(monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("No real process is permitted in host inventory tests")

    monkeypatch.setattr(inventory.subprocess, "Popen", forbidden)
    for name in ("setgroups", "setresgid", "setresuid"):
        monkeypatch.setattr(inventory.os, name, forbidden, raising=False)


@pytest.fixture
def approved_preflight(monkeypatch):
    runtime = SimpleNamespace(
        argv=[str(inventory.SCRIPT)],
        platform="linux",
        executable=str(inventory.PYTHON),
        version_info=(3, 10, 12),
        path=["/usr/lib/python3.10"],
        modules={},
        flags=SimpleNamespace(isolated=1, no_site=1, dont_write_bytecode=1),
    )
    environment = {"HOME": "/attacker", "PATH": "/attacker", "DOCKER_HOST": "tcp://attacker:2375"}
    directories = []
    operating = SimpleNamespace(
        getuid=lambda: 0,
        geteuid=lambda: 0,
        environ=environment,
        chdir=directories.append,
        stat=lambda _: SimpleNamespace(st_ino=5),
    )
    approval = {
        "schema": "costflow.host_inventory_owner_approval.v2",
        "enabled": True,
        "instance_id": inventory.INSTANCE,
        "script_sha256": "a" * 64,
        "python_sha256": "a" * 64,
        "docker_sha256": "a" * 64,
        "report_uid": 900,
        "report_gid": 901,
        "metadata_sha256": None,
    }
    contents = {
        inventory.APPROVAL: json.dumps(approval),
        PurePosixPath("/usr/lib/os-release"): 'ID=ubuntu\nVERSION_ID="22.04"\n',
        PurePosixPath("/proc/1/comm"): "systemd\n",
    }
    monkeypatch.setattr(inventory, "sys", runtime)
    monkeypatch.setattr(inventory, "os", operating)
    monkeypatch.setattr(inventory, "__file__", str(inventory.SCRIPT))
    monkeypatch.setattr(inventory, "_trusted", lambda *_: SimpleNamespace(st_mode=0o100755))
    monkeypatch.setattr(inventory, "_hash", lambda _: "a" * 64)
    monkeypatch.setattr(inventory, "_read", lambda path, *_: contents[path])
    def config_stat(path, *args, **kwargs):
        assert path == inventory.CONFIG, "Unexpected synthetic filesystem stat"
        return SimpleNamespace(st_mode=0o40700)

    def config_iterdir(path):
        assert path == inventory.CONFIG, "Unexpected synthetic filesystem inventory"
        return iter(())

    # POSIX metadata never patches pathlib's native filesystem implementation,
    # which pytest and actual repository-file reads still use on every platform.
    monkeypatch.setattr(PurePosixPath, "stat", config_stat, raising=False)
    monkeypatch.setattr(PurePosixPath, "iterdir", config_iterdir, raising=False)
    return SimpleNamespace(
        runtime=runtime,
        operating=operating,
        environment=environment,
        directories=directories,
        contents=contents,
        approval=approval,
    )


def test_preflight_discards_environment_and_working_directory(approved_preflight):
    assert inventory.preflight() == approved_preflight.approval
    assert approved_preflight.environment == {}
    assert approved_preflight.directories == ["/"]


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_native_host_execution_rejects_other_platforms_before_privileged_reads(approved_preflight, platform):
    approved_preflight.runtime.platform = platform
    with pytest.raises(inventory.InventoryError, match="^root_host_required$"):
        inventory.collect()
    assert approved_preflight.environment and not approved_preflight.directories


@pytest.mark.parametrize("field,value,code", [
    ("enabled", False, "owner_approval_required"),
    ("instance_id", "lhins-other", "owner_approval_required"),
    ("schema", "costflow.host_inventory_owner_approval.v1", "owner_approval_required"),
    ("report_uid", None, "unprivileged_identity_required"),
    ("report_uid", True, "unprivileged_identity_required"),
    ("report_uid", 0, "unprivileged_identity_required"),
    ("report_gid", 65534, "unprivileged_identity_required"),
    ("metadata_sha256", "SECRET", "owner_hash_mismatch"),
])
def test_disabled_or_unbound_approval_cannot_read_docker(approved_preflight, field, value, code):
    approved_preflight.approval[field] = value
    approved_preflight.contents[inventory.APPROVAL] = json.dumps(approved_preflight.approval)
    with pytest.raises(inventory.InventoryError, match=f"^{code}$"):
        inventory.collect()


def test_repository_template_is_disabled_at_the_host_boundary(approved_preflight):
    path = Path(__file__).resolve().parents[1] / "deployment/server-reference/ops.connection.template.json"
    template = json.loads(path.read_text(encoding="utf-8"))
    assert template["enabled"] is False and template["execution_supported"] is False
    assert template["target"]["command_id"] == "cmd-im4yg8hw"
    assert template["target"]["owner_uin"] == "100049796149"
    assert template["target"]["principal_id"] == "100053394717"
    assert template["target"]["instance_id"] == inventory.INSTANCE
    assert template["target"]["region"] == "ap-shanghai"
    assert template["disabled_policy"]["statement"] == [
        {"effect": "deny", "action": ["tat:*"], "resource": ["*"]},
    ]
    approved_preflight.contents[inventory.APPROVAL] = json.dumps(template["host_approval_candidate"])
    with pytest.raises(inventory.InventoryError, match="^owner_approval_required$"):
        inventory.collect()
    with pytest.raises(inventory.InventoryError, match="^invalid_metadata$"):
        inventory._metadata(json.dumps(template["recovery_metadata_shape_only"]))


@pytest.mark.parametrize(
    "change,code",
    [
        ("arguments", "fixed_entry_required"),
        ("nonroot", "root_host_required"),
        ("flags", "isolated_interpreter_required"),
        ("version", "ubuntu_python_required"),
        ("path", "untrusted_python_path"),
        ("module", "untrusted_python_module"),
        ("namespace", "host_namespace_required"),
        ("approval", "owner_hash_mismatch"),
    ],
)
def test_preflight_failures_before_any_command(approved_preflight, monkeypatch, change, code):
    fixture = approved_preflight
    if change == "arguments":
        fixture.runtime.argv.append("--command=rm -rf /")
    elif change == "nonroot":
        fixture.operating.geteuid = lambda: 1000
    elif change == "flags":
        fixture.runtime.flags.isolated = 0
    elif change == "version":
        fixture.runtime.version_info = (3, 13, 7)
    elif change == "path":
        fixture.runtime.path.append("/attacker")
    elif change == "module":
        fixture.runtime.modules = {"hook": SimpleNamespace(__file__="/attacker/hook.py")}
    elif change == "namespace":
        fixture.operating.stat = lambda path: SimpleNamespace(st_ino=1 if "self" in path else 2)
    elif change == "approval":
        fixture.approval["docker_sha256"] = "b" * 64
        fixture.contents[inventory.APPROVAL] = json.dumps(fixture.approval)
    with pytest.raises(inventory.InventoryError, match=f"^{code}$"):
        inventory.collect()


@pytest.mark.parametrize(
    "key", ["LD_PRELOAD", "LD_LIBRARY_PATH", "PYTHONPATH", "PYTHONHOME", "BASH_ENV", "ENV"]
)
def test_startup_environment_is_rejected(approved_preflight, key):
    approved_preflight.environment[key] = "SECRET_DO_NOT_PRINT"
    with pytest.raises(inventory.InventoryError, match="^unsafe_startup_environment$"):
        inventory.collect()


@pytest.mark.parametrize(
    "mode,owner,code",
    [
        (stat.S_IFREG | 0o666, 0, "writable_path"),
        (stat.S_IFREG | 0o644, 1000, "untrusted_path"),
        (stat.S_IFLNK | 0o777, 0, "untrusted_path"),
        (stat.S_IFDIR | 0o755, 0, "wrong_path_type"),
    ],
)
def test_trusted_files_reject_writers_owners_symlinks_types(monkeypatch, mode, owner, code):
    path = PurePosixPath("/trusted/file")
    monkeypatch.setattr(
        PurePosixPath,
        "lstat",
        lambda item: SimpleNamespace(
            st_uid=owner if item == path else 0,
            st_mode=mode if item == path else stat.S_IFDIR | 0o755,
        ), raising=False,
    )
    with pytest.raises(inventory.InventoryError, match=f"^{code}$"):
        inventory._trusted(path)


def test_trusted_ancestor_and_socket_modes(monkeypatch):
    monkeypatch.setattr(
        PurePosixPath, "lstat", lambda _: SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o777), raising=False,
    )
    with pytest.raises(inventory.InventoryError, match="writable_path"):
        inventory._trusted(PurePosixPath("/trusted/file"))
    monkeypatch.setattr(
        PurePosixPath,
        "lstat",
        lambda path: SimpleNamespace(
            st_uid=0,
            st_mode=stat.S_IFSOCK | 0o666 if path == inventory.SOCKET else stat.S_IFDIR | 0o755,
        ), raising=False,
    )
    with pytest.raises(inventory.InventoryError, match="unsafe_socket_mode"):
        inventory._trusted(inventory.SOCKET, "socket")


def test_empty_docker_config_required(approved_preflight, monkeypatch):
    monkeypatch.setattr(PurePosixPath, "iterdir", lambda _: iter([PurePosixPath("contexts")]), raising=False)
    with pytest.raises(inventory.InventoryError, match="docker_config_not_empty"):
        inventory.collect()


@pytest.fixture
def synthetic_inventory(monkeypatch):
    inspect = [
        {
            "name": "/" + name,
            "image_id": "sha256:" + "d" * 64,
            "status": "running",
            "health": "healthy",
        }
        for name in inventory.CONTAINERS
    ]
    stats = [
        {"name": name, "cpu": "1.25%", "memory": "32MiB / 1GiB"} for name in inventory.CONTAINERS
    ]
    outputs = {
        "version": {"client": "26.1.4", "server": "26.1.4"},
        "names": list(inventory.CONTAINERS),
        "inspect": inspect,
        "stats": stats,
    }
    calls = []

    def run(key, _deadline):
        calls.append(key)
        rows = outputs[key]
        return json.dumps(rows) if key == "version" else "\n".join(json.dumps(row) for row in rows)

    monkeypatch.setattr(inventory, "preflight", lambda: {
        "script_sha256": "a" * 64, "report_uid": 900, "report_gid": 901, "metadata_sha256": None,
    })
    monkeypatch.setattr(inventory, "_drop_privileges", lambda _: calls.append("drop"))
    monkeypatch.setattr(inventory, "_run_fixed", run)
    monkeypatch.setattr(inventory, "_host", lambda: {"uptime_seconds": 10})
    return SimpleNamespace(outputs=outputs, calls=calls)


def test_fixed_success_schema(synthetic_inventory):
    result = inventory.collect()
    assert set(result) == {
        "schema", "status", "routine_sha256", "instance_id", "observed_at", "host", "containers",
        "recovery_metadata",
    }
    assert synthetic_inventory.calls == ["version", "names", "inspect", "stats", "drop"]
    assert [row["name"] for row in result["containers"]] == list(inventory.CONTAINERS)
    assert all(
        set(row) == {"name", "image_id", "status", "health", "cpu_percent", "memory_bytes"}
        for row in result["containers"]
    )
    assert result["containers"][0]["memory_bytes"] == {"used": 33554432, "limit": 1073741824}
    assert result["recovery_metadata"] == {"status": "not_supplied", "coverage_verified": False}


def test_privileged_reads_finish_before_drop_and_host_reads(synthetic_inventory, monkeypatch):
    def host():
        assert synthetic_inventory.calls == ["version", "names", "inspect", "stats", "drop"]
        return {"uptime_seconds": 10}

    monkeypatch.setattr(inventory, "_host", host)
    inventory.collect()


@pytest.mark.parametrize("failure", [None, "uid", "gid", "groups", "capability", "missing", "malformed"])
def test_irreversible_drop_and_capability_readback(monkeypatch, failure):
    operations = []
    operating = SimpleNamespace(
        setgroups=lambda groups: operations.append(("groups", groups)),
        setresgid=lambda *ids: operations.append(("gid", ids)),
        setresuid=lambda *ids: operations.append(("uid", ids)),
        getresuid=lambda: (900, 900, 0) if failure == "uid" else (900, 900, 900),
        getresgid=lambda: (901, 901, 0) if failure == "gid" else (901, 901, 901),
        getgroups=lambda: [0] if failure == "groups" else [],
    )
    capabilities = dict.fromkeys(("CapInh", "CapPrm", "CapEff", "CapAmb"), "0000000000000000")
    if failure == "capability":
        capabilities["CapEff"] = "0000000000000001"
    elif failure == "missing":
        capabilities.pop("CapAmb")
    elif failure == "malformed":
        capabilities["CapInh"] = "SECRET"
    monkeypatch.setattr(inventory, "os", operating)
    monkeypatch.setattr(inventory, "_read", lambda path, *_: (
        "\n".join(key + ":\t" + value for key, value in capabilities.items())
        if path == PurePosixPath("/proc/self/status") else pytest.fail("Unexpected privileged input")
    ))
    approval = {"report_uid": 900, "report_gid": 901}
    if failure:
        with pytest.raises(inventory.InventoryError, match="^privilege_drop_failed$"):
            inventory._drop_privileges(approval)
    else:
        inventory._drop_privileges(approval)
    assert operations == [("groups", []), ("gid", (901, 901, 901)), ("uid", (900, 900, 900))]


def test_failed_drop_never_reaches_host_or_partial_output(synthetic_inventory, monkeypatch, capsys):
    monkeypatch.setattr(inventory, "_drop_privileges", lambda _: inventory._fail("privilege_drop_failed"))
    monkeypatch.setattr(inventory, "_host", lambda: pytest.fail("Host read after failed drop"))
    assert inventory.main() == 1
    assert json.loads(capsys.readouterr().out) == {
        "schema": inventory.SCHEMA, "status": "blocked", "error": "privilege_drop_failed",
    }


@pytest.fixture
def recovery_metadata():
    captured = datetime.now(UTC) - timedelta(minutes=1)
    return {
        "schema": "costflow.recovery_metadata.v1", "instance_id": inventory.INSTANCE,
        "captured_at": captured.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_fingerprint_sha256": "b" * 64, "migration_ledger_sha256": "c" * 64,
        "coverage": dict.fromkeys(("all_databases", "global_roles", "attachments",
                                   "configuration", "decryption_material"), "unknown"),
        "backups": {
            "hourly": {
                "completed_at": (captured - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "artifact_sha256": "d" * 64, "bytes": 1024, "complete": True,
                "readback_verified": True, "source_fingerprint_sha256": "b" * 64,
            },
            "daily_secondary": None,
        },
    }


def test_metadata_remains_owner_assertion_and_reports_age(recovery_metadata):
    result = inventory._metadata(json.dumps(recovery_metadata))
    assert result["status"] == "owner_asserted_unverified" and result["coverage_verified"] is False
    assert 60 <= result["capture_age_seconds"] <= 65 and result["capture_stale"] is False
    assert result["backups"]["hourly"]["within_recommended_age"] is True
    assert result["backups"]["daily_secondary"] is None
    recovery_metadata["captured_at"] = "2000-01-01T00:00:00Z"
    recovery_metadata["backups"]["hourly"]["completed_at"] = "2000-01-01T00:00:00Z"
    result = inventory._metadata(json.dumps(recovery_metadata))
    assert result["capture_stale"] and not result["backups"]["hourly"]["within_recommended_age"]


@pytest.mark.parametrize("change", [
    "unknown", "coverage", "source", "timestamp", "instance", "boolean", "bytes", "hash", "future",
])
def test_metadata_rejects_unknown_secret_fields_and_bad_binding(recovery_metadata, change):
    backup = recovery_metadata["backups"]["hourly"]
    if change == "unknown":
        recovery_metadata["Env"] = "SECRET_DO_NOT_PRINT"
    elif change == "coverage":
        recovery_metadata["coverage"]["attachments"] = "SECRET_DO_NOT_PRINT"
    elif change == "source":
        backup["source_fingerprint_sha256"] = "a" * 64
    elif change == "timestamp":
        recovery_metadata["captured_at"] = "SECRET"
    elif change == "instance":
        recovery_metadata["instance_id"] = "lhins-other"
    elif change == "boolean":
        backup["complete"] = "true"
    elif change == "bytes":
        backup["bytes"] = True
    elif change == "hash":
        backup["artifact_sha256"] = "SECRET"
    else:
        backup["completed_at"] = "2999-01-01T00:00:00Z"
    with pytest.raises(inventory.InventoryError):
        inventory._metadata(json.dumps(recovery_metadata))


def test_metadata_file_requires_owner_hash_and_trusted_fixed_path(monkeypatch):
    monkeypatch.setattr(inventory, "_read", lambda *_: pytest.fail("Unapproved metadata read"))
    assert inventory._metadata_bytes({"metadata_sha256": None}) is None
    reads, trusts = [], []
    monkeypatch.setattr(inventory, "_trusted", trusts.append)
    monkeypatch.setattr(inventory, "_read", lambda path, *_: reads.append(path) or "SECRET")
    with pytest.raises(inventory.InventoryError, match="^owner_hash_mismatch$"):
        inventory._metadata_bytes({"metadata_sha256": "a" * 64})
    assert reads == trusts == [inventory.METADATA]


@pytest.mark.parametrize(
    "change", ["extra", "missing", "duplicate", "inspect_extra", "stats_missing", "version"]
)
def test_unexpected_container_or_runtime_blocks(synthetic_inventory, change):
    outputs = synthetic_inventory.outputs
    if change == "extra":
        outputs["names"].append("other-container-SECRET")
    elif change == "missing":
        outputs["names"].pop()
    elif change == "duplicate":
        outputs["names"][-1] = outputs["names"][0]
    elif change == "inspect_extra":
        outputs["inspect"].append(dict(outputs["inspect"][0], name="/other"))
    elif change == "stats_missing":
        outputs["stats"].pop()
    else:
        outputs["version"]["server"] = "27.0.0"
    with pytest.raises(inventory.InventoryError):
        inventory.collect()


@pytest.mark.parametrize("field", ["Env", "Command", "logs", "labels", "mounts", "ports", "image", "unknown"])
def test_unknown_fields_and_secret_marker_never_print(synthetic_inventory, capsys, field):
    synthetic_inventory.outputs["inspect"][0][field] = "SECRET_DO_NOT_PRINT"
    assert inventory.main() == 1
    printed = capsys.readouterr()
    assert printed.err == ""
    assert json.loads(printed.out) == {
        "schema": inventory.SCHEMA,
        "status": "blocked",
        "error": "unknown_fields",
    }
    assert "SECRET" not in printed.out and "containers" not in printed.out


@pytest.mark.parametrize("text", ['{"a":1,"a":2}', '{"a":NaN}', '{"a":Infinity}'])
def test_duplicate_keys_and_nonfinite_values_rejected(text):
    with pytest.raises(inventory.InventoryError):
        inventory._json(text)


@pytest.mark.parametrize("field,value", [
    ("image_id", "registry.invalid/SECRET:v1"), ("image_id", "sha256:bad"),
    ("health", "SECRET_DO_NOT_PRINT"), ("status", "SECRET_DO_NOT_PRINT"),
])
def test_container_fields_are_closed(synthetic_inventory, capsys, field, value):
    synthetic_inventory.outputs["inspect"][0][field] = value
    assert inventory.main() == 1
    printed = capsys.readouterr().out
    assert "SECRET" not in printed and "containers" not in printed


def test_host_sample_allowlist(monkeypatch):
    readings = iter([([10, 0, 10, 80, 0, 0, 0, 0], 4), ([20, 0, 20, 160, 0, 0, 0, 0], 4)])
    monkeypatch.setattr(inventory, "_cpu", lambda: next(readings))
    monkeypatch.setattr(inventory.time, "sleep", lambda _: None)
    contents = {
        "/proc/meminfo": "MemTotal: 100 kB\nMemAvailable: 50 kB\nSwapTotal: 20 kB\nSwapFree: 0 kB\nSecret: OMIT\n",
        "/proc/uptime": "10.50 1.00",
    }
    monkeypatch.setattr(inventory, "_read", lambda path, *_: contents[str(path)])
    monkeypatch.setattr(
        inventory.os, "statvfs", lambda _: SimpleNamespace(f_blocks=100, f_frsize=4096, f_bavail=10), raising=False,
    )
    host = inventory._host()
    assert set(host) == {
        "uptime_seconds",
        "memory_bytes",
        "root_disk_bytes",
        "cpu_count",
        "cpu_sample_seconds",
        "cpu_percent",
    }
    assert host["cpu_percent"] == 20.0
    assert "secret" not in json.dumps(host).lower()


def mock_process(monkeypatch, chunks, code=0, endless=False):
    monkeypatch.setattr(inventory.os, "geteuid", lambda: 0, raising=False)
    arguments = []
    child = SimpleNamespace(
        stdout=SimpleNamespace(fileno=lambda: 918, close=lambda: None), kills=0, waits=[]
    )

    def wait(timeout):
        child.waits.append(timeout)
        return code

    def kill():
        child.kills += 1

    child.wait, child.kill = wait, kill
    monkeypatch.setattr(
        inventory.subprocess,
        "Popen",
        lambda *args, **kwargs: arguments.append((args, kwargs)) or child,
    )
    stream = iter(chunks)
    monkeypatch.setattr(inventory.os, "read", lambda *_: next(stream))

    class Selector:
        active = True

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def register(self, *_):
            pass

        def unregister(self, *_):
            self.active = False

        def get_map(self):
            return {918: True} if self.active else {}

        def select(self, _remaining):
            if endless:
                inventory._fail("command_timeout")
            return [(SimpleNamespace(fileobj=child.stdout), 1)]

    monkeypatch.setattr(inventory.selectors, "DefaultSelector", Selector)
    return child, arguments


def test_fixed_child_ignores_parent_environment_and_has_no_shell(monkeypatch):
    monkeypatch.setenv("PATH", "/attacker")
    monkeypatch.setenv("DOCKER_HOST", "tcp://attacker:2375")
    child, arguments = mock_process(monkeypatch, [b'"supabase-db"\n', b""])
    assert inventory._run_fixed("names", inventory.time.monotonic() + 5) == '"supabase-db"\n'
    args, kwargs = arguments[0]
    assert args == (inventory.COMMANDS["names"],)
    assert kwargs == {
        "cwd": "/",
        "env": {"LANG": "C", "LC_ALL": "C"},
        "shell": False,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    assert child.kills == 0 and 0 < child.waits[0] <= 5
    assert all(
        command[:5]
        == (
            "/usr/bin/docker",
            "--config",
            str(inventory.CONFIG),
            "--host",
            "unix:///run/docker.sock",
        )
        for command in inventory.COMMANDS.values()
    )


@pytest.mark.parametrize(
    "failure,code",
    [
        ("overflow", "command_output_limit"),
        ("timeout", "command_timeout"),
        ("exit", "command_failed"),
    ],
)
def test_child_bounds_and_sanitized_failures(monkeypatch, failure, code):
    chunks = (
        [b"x" * (inventory.MAX_COMMAND_BYTES + 1)] if failure == "overflow" else [b"SECRET", b""]
    )
    child, _ = mock_process(
        monkeypatch, chunks, code=1 if failure == "exit" else 0, endless=failure == "timeout"
    )
    with pytest.raises(inventory.InventoryError, match=f"^{code}$"):
        inventory._run_fixed("names", inventory.time.monotonic() + 5)
    assert child.kills == 1 and child.waits[-1] == 0.5


def test_no_arbitrary_command_key():
    with pytest.raises(inventory.InventoryError, match="command_not_allowed"):
        inventory._run_fixed("inspect; touch /tmp/x", 999999999)


def test_no_docker_process_after_privilege_drop(monkeypatch):
    monkeypatch.setattr(inventory.os, "geteuid", lambda: 900, raising=False)
    with pytest.raises(inventory.InventoryError, match="^privileged_read_required$"):
        inventory._run_fixed("inspect", inventory.time.monotonic() + 5)


def test_inspect_requests_only_selected_metadata():
    assert inventory.INSPECT == (
        '{"name":{{json .Name}},"image_id":{{json .Image}},'
        '"status":{{json .State.Status}},'
        '"health":{{if .State.Health}}{{json .State.Health.Status}}{{else}}"none"{{end}}}'
    )


def test_oversized_final_output_is_only_blocked_result(monkeypatch, capsys):
    monkeypatch.setattr(inventory, "collect", lambda: {"secret": "x" * inventory.MAX_OUTPUT_BYTES})
    assert inventory.main() == 1
    assert json.loads(capsys.readouterr().out)["error"] == "output_limit"


def test_unexpected_exception_is_sanitized(monkeypatch, capsys):
    def secret_exception():
        raise OSError("SECRET_DO_NOT_PRINT")

    monkeypatch.setattr(inventory, "collect", secret_exception)
    assert inventory.main() == 1
    output = capsys.readouterr().out
    assert json.loads(output)["error"] == "inventory_failed" and "SECRET" not in output


def test_alarm_covers_preflight_and_is_cancelled(monkeypatch, capsys):
    alarms = []
    handlers = []
    monkeypatch.setattr(inventory.signal, "signal", lambda *args: handlers.append(args))
    monkeypatch.setattr(inventory.signal, "setitimer", lambda *args: alarms.append(args))

    def hanging_preflight():
        handlers[0][1](inventory.signal.SIGALRM, None)

    monkeypatch.setattr(inventory, "preflight", hanging_preflight)
    assert inventory.main() == 1
    assert json.loads(capsys.readouterr().out)["error"] == "time_limit"
    assert alarms == [
        (inventory.signal.ITIMER_REAL, inventory.TOTAL_TIMEOUT),
        (inventory.signal.ITIMER_REAL, 0),
    ]

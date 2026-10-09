"""Offline SQL/HTTP samples and real synthetic processes; no Docker or PG acceptance."""
from __future__ import annotations

import base64
import copy
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import ai_database_validation as ai
from scripts import ci_postgres_partition, cloud_dev
from scripts import service_component_validation as component

ROOT = Path(__file__).resolve().parents[1]


def arguments(**changes):
    values = dict(expected_commit="a" * 40, expected_tree="b" * 40, execute=False, output=None,
                  ai_image_id=None, mode="ai-database", build_proxy_config=None, trust_existing_proxy_ca=False,
                  ca_file=None, ca_sha256=None, ca_der_sha256=None, ca_authorization=None)
    return SimpleNamespace(**(values | changes))


def test_plan_and_real_cli_are_read_only_default(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("plan spawned a process"))
    args = arguments(output=tmp_path / "must-not-exist")
    report = ai.plan(args, ROOT)
    assert report["status"] == "planned" and report["plan_network_calls"] == 0
    assert report["limits"]["total_seconds"] == 240 and report["limits"]["cleanup_reserved_seconds"] == 60
    assert report["host_ports"] == 0 and report["database"]["initial_tables"] == []
    assert report["ai"]["command"] == ai.AI_COMMAND and report["ai"]["uvicorn"] == "0.32.1"
    monkeypatch.setattr(sys, "argv", ["cloud_dev.py", "verify-components", "--mode", "ai-database",
        "--expected-commit", args.expected_commit, "--expected-tree", args.expected_tree])
    assert cloud_dev.main() == 0
    assert json.loads(capsys.readouterr().out)["schema"] == "costflow.ai_database_components.v1"
    assert not args.output.exists()


@pytest.mark.parametrize("changes,code", [
    ({"expected_commit": "HEAD"}, "source_pin_format"),
    ({"execute": True}, "execute_fresh_output_required"),
    ({"execute": True, "output": Path("/tmp/unused")}, "ai_cached_image_id_required"),
    ({"ai_image_id": "ai:latest"}, "ai_cached_image_id_format"),
    ({"trust_existing_proxy_ca": True}, "ai_database_ca_or_proxy_refused"),
    ({"ca_file": Path("/never-read")}, "ai_database_ca_or_proxy_refused"),
    ({"build_proxy_config": Path("/never-read")}, "ai_database_ca_or_proxy_refused"),
])
def test_plan_refuses_execution_and_scope_drift(changes, code):
    with pytest.raises(component.ComponentBlocked, match="^" + code + "$"):
        ai.plan(arguments(**changes), ROOT)


def image_sample(args, archive):
    # Real historical Docker JSON field shape, explicitly controlled bindings.
    fixture = json.loads((ROOT / "tests/fixtures/service_component_docker_json.json").read_bytes())
    value = fixture["cached_component_images"]["ai_gateway"]
    value["Id"] = args.ai_image_id
    value["Config"].update(Cmd=ai.AI_COMMAND.copy(), WorkingDir="/app", Entrypoint=None, Env=["PATH=/usr/local/bin:/usr/bin:/bin"])
    value["Config"]["Labels"].update({component.SOURCE_LABEL + key: val for key, val in
        (("commit", args.expected_commit), ("tree", args.expected_tree), ("archive-sha256", archive))})
    return value


@pytest.mark.parametrize("fault,code", [
    ("none", None), ("pg_id", "postgres_cached_image_identity"), ("pg_arch", "postgres_cached_image_identity"),
    ("ai_id", "ai_cached_image_identity"), ("source", "ai_cached_source_identity"),
    ("archive", "ai_cached_source_identity"), ("one_worker", "ai_shipping_command_identity"),
    ("entrypoint", "ai_shipping_command_identity"), ("secret_env", "ai_image_environment_scope"),
])
def test_cached_image_parsing_rejects_historical_source_and_command_drift(fault, code):
    args = arguments(ai_image_id="sha256:" + "d" * 64)
    image, pg = image_sample(args, "c" * 64), {"Id": ai.PG_ID, "Os": "linux", "Architecture": "amd64"}
    if fault == "pg_id":
        pg["Id"] = "sha256:" + "0" * 64
    if fault == "pg_arch":
        pg["Architecture"] = "arm64"
    if fault == "ai_id":
        image["Id"] = "sha256:" + "0" * 64
    if fault in {"source", "archive"}:
        image["Config"]["Labels"][component.SOURCE_LABEL + ("commit" if fault == "source" else "archive-sha256")] = "0" * 64
    if fault == "one_worker":
        image["Config"]["Cmd"][-1] = "1"
    if fault == "entrypoint":
        image["Config"]["Entrypoint"] = ["sh"]
    if fault == "secret_env":
        image["Config"]["Env"].append("DEEPSEEK_API_KEY=controlled-test-string")
    if code:
        with pytest.raises(component.ComponentBlocked, match="^" + code + "$"):
            ai.check_cached_images(image, pg, args, "c" * 64)
    else:
        ai.check_cached_images(image, pg, args, "c" * 64)


def sql_sample(initial=False):
    return {"version": 150008, "role_safe": True, "schema_create": True, "public_create": False, "sessions": 0,
            "tables": [] if initial else [{"name": n, "owner": "ai_gw"} for n in ai.TABLES],
            "indexes": [] if initial else [{"name": n, "owner": "ai_gw", "valid": True, "ready": True} for n in ai.INDEXES]}


@pytest.mark.parametrize("fault,initial,code", [
    ("none", True, None), ("none", False, None), ("preexisting", True, "ai_database_tables"),
    ("missing", False, "ai_database_tables"), ("owner", False, "ai_database_tables"),
    ("index", False, "ai_database_indexes"), ("invalid", False, "ai_database_indexes"),
    ("connections", False, "ai_database_role_or_connections"), ("superuser", True, "ai_database_role_or_connections"),
    ("version", True, "ai_database_role_or_connections"), ("public", True, "ai_database_role_or_connections"),
])
def test_controlled_sql_rows_require_absent_start_and_exact_catalog_terminal(fault, initial, code):
    row = json.loads(json.dumps(sql_sample(initial)))
    if fault == "preexisting":
        row["tables"] = sql_sample()["tables"]
    if fault == "missing":
        row["tables"].pop()
    if fault == "owner":
        row["tables"][0]["owner"] = "postgres"
    if fault == "index":
        row["indexes"].pop()
    if fault == "invalid":
        row["indexes"][0]["valid"] = False
    for name, key, value in (("connections", "sessions", 1), ("superuser", "role_safe", False),
                             ("version", "version", 150009), ("public", "public_create", True)):
        if fault == name:
            row[key] = value
    if code:
        with pytest.raises(component.ComponentBlocked, match="^" + code + "$"):
            ai.check_catalog(row, initial=initial)
    else:
        ai.check_catalog(row, initial=initial)


@pytest.mark.parametrize("status,raw,passed", [(200, b'{"ok":true}', True), (503, b'{"ok":true}', False),
    (200, b'{"ok":false}', False), (200, b'{"ok":1}', False), (200, b"x" * 4097, False)])
def test_controlled_http_samples(status, raw, passed):
    if passed:
        ai.health_response(status, raw)
    else:
        with pytest.raises(component.ComponentBlocked, match="ai_health_response"):
            ai.health_response(status, raw)


def test_sql_transport_uses_exec_only_and_never_puts_password_in_argv():
    calls = []
    run = SimpleNamespace(owner=SimpleNamespace(network="cf-ai-controlled"), docker=lambda *args: calls.append(args) or "0\n")
    sql = "SELECT count(*) FROM ai_gateway.provider_secrets;"
    assert ai.database_sql(run, "cf_ai_controlled", sql) == "0"
    argv = calls[0]
    assert argv[:2] == ("exec", "cf-ai-controlled-postgres")
    assert base64.b64decode(argv[-2]).decode() == sql
    assert 'role_password="$CF_AI_PASSWORD"' in argv[4]
    assert not any("5432" in arg or "postgresql://" in arg for arg in argv)


SYNTHETIC_SUPERVISOR = '''
import http.server,os,signal,subprocess,sys,threading,time
port=int(sys.argv[1]); mode=sys.argv[2]; stopping=False
def stop(*args):
    global stopping
    stopping=True
signal.signal(signal.SIGTERM,stop)
worker="""import os,signal,time
done=False
def stop(*args):
    global done
    done=True
signal.signal(signal.SIGTERM,stop)
print('Started server process [%d]' % os.getpid(),flush=True)
print('Application startup complete.',flush=True)
while not done: time.sleep(.01)
print('Application shutdown complete.',flush=True)
print('Finished server process [%d]' % os.getpid(),flush=True)
"""
print('Started parent process [%d]' % os.getpid(),flush=True)
children=[subprocess.Popen([sys.executable,'-c',worker]) for _ in range(2)]
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"ok":true}')
    def log_message(self,*args): pass
server=http.server.HTTPServer(('127.0.0.1',port),Handler)
threading.Thread(target=server.serve_forever,daemon=True).start()
try:
    while not stopping: time.sleep(.01)
finally:
    server.shutdown(); server.server_close()
    for child in children: child.terminate()
    for child in children: child.wait()
if mode=='hang':
    while True: time.sleep(.01)
print('Stopping parent process [%d]' % os.getpid(),flush=True)
'''


@pytest.mark.parametrize("mode", ["normal", "hang"])
def test_real_synthetic_two_worker_process_capture_and_cleanup(tmp_path, mode, record_property):
    fixture = tmp_path / "synthetic_supervisor.py"
    fixture.write_text(SYNTHETIC_SUPERVISOR)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    record = ai.observe_supervisor([sys.executable, str(fixture), str(port), mode], cwd=tmp_path,
        env={"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"}, port=port, startup_seconds=5,
        shutdown_seconds=1 if mode == "hang" else 3)
    record_property("synthetic_process_observation", json.dumps(record, sort_keys=True))
    assert record["health_passed"] and record["stable_workers"] and record["child_reaped"]
    assert record["worker_identities_gone"] and record["supervisor_identity_gone"]
    assert record["process_group_remaining"] == [] and record["process_group_read_errors"] == 0
    assert record["capture_complete"] and record["startup_count"] == record["shutdown_count"] == 2
    assert "uvicorn_version" not in record  # This fixture is not a real Uvicorn 0.32.1 run.
    controlled = {**record, "uvicorn_version": "0.32.1"}
    assert ai.shutdown_verdict(controlled) is (mode == "normal")
    if mode == "normal":
        for mutation in ({"child_returncode": -15}, {"finished_workers": record["finished_workers"][:1]},
            {"started_workers": record["started_workers"] * 2}, {"worker_identities_gone": False},
            {"stable_workers": False}, {"parent_finished": False}, {"capture_complete": False},
            {"forced_kill": True}, {"shutdown_timeout": True}, {"shutdown_count": 1},
            {"startup_or_shutdown_error": True}, {"uvicorn_version": "0.34.0"},
            {"process_group_read_errors": 1}, {"capture_limit_reached": True}):
            assert ai.shutdown_verdict({**controlled, **mutation}) is False
    else:
        assert record["child_returncode"] == -9 and record["forced_kill"] and record["shutdown_timeout"]


@pytest.mark.parametrize("marker", ["ERROR: controlled failure", "Traceback", "Child process [123] died", "respawn"])
def test_actual_log_parser_classifies_failure_or_respawn(marker):
    assert ai.lifecycle_logs(marker.encode(), 1)["startup_or_shutdown_error"] is True


def test_actual_payload_parser_preserves_observation_on_coded_terminal_failure():
    observed = {"lifecycle": {"shutdown_timeout": True}, "application_bytes": "passed", "active_pins": 9}
    failure = {"status": "failed", "error": "ai_worker_lifecycle_failed"}
    row, passed = ai.payload_result("No broken requirements found.\n" + json.dumps(observed))
    assert row == observed and passed
    row, passed = ai.payload_result(json.dumps(observed) + "\n" + json.dumps(failure))
    assert row == observed and not passed
    for raw in ("", json.dumps({"arbitrary": "private-value"}), json.dumps(failure | {"error": "private value / uri"})):
        with pytest.raises(component.ComponentBlocked, match="ai_payload_record"):
            ai.payload_result(raw)


def test_observer_bounds_refuse_before_spawn(monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("must not spawn"))
    with pytest.raises(component.ComponentBlocked, match="ai_observer_bounds"):
        ai.observe_supervisor(["unused"], shutdown_seconds=16)


@pytest.mark.parametrize("fault,code", [("none", None), ("bytes", "ai_application_bytes"),
    ("extra", "ai_application_bytes"), ("symlink", "ai_application_layout"), ("pin", "ai_active_pin_inventory"),
    ("version", "ai_uvicorn_version_drift")])
def test_real_file_bytes_and_dependency_inventory_before_application_import(monkeypatch, tmp_path, fault, code):
    root = tmp_path / "ai_gateway"
    root.mkdir()
    file = root / "app.py"
    file.write_text("# controlled bytes; never imported\n")
    expected = {"files": {"app.py": component.sha256(file.read_bytes())}, "pins": {"uvicorn": "0.32.1"}}
    version = "0.34.0" if fault in {"pin", "version"} else "0.32.1"
    monkeypatch.setattr(ai.importlib.metadata, "distributions", lambda: [SimpleNamespace(metadata={"Name": "uvicorn"}, version=version)])
    if fault == "bytes":
        file.write_text("# different bytes\n")
    if fault == "extra":
        (root / "extra.py").write_text("# extra source\n")
    if fault == "symlink":
        (root / "extra.py").symlink_to(file)
    if fault == "version":
        expected["pins"]["uvicorn"] = version
    if code:
        with pytest.raises(component.ComponentBlocked, match="^" + code + "$"):
            ai.check_application_inputs(expected, tmp_path)
    else:
        assert ai.check_application_inputs(expected, tmp_path) == {"uvicorn": "0.32.1"}


@pytest.mark.parametrize("fault", ["memory", "missing_image", "foreign_source"])
def test_real_component_capture_context_and_cached_admission_stop_before_network(monkeypatch, tmp_path, fault):
    from scripts import phase7s_pytest_lanes, real_auth_recovery

    original = phase7s_pytest_lanes._run_progress_captured
    calls = []
    args = arguments(ai_image_id="sha256:" + "d" * 64)
    def captured(argv, root, **kwargs):
        if argv[0] != "docker":
            return original(argv, root, **kwargs)  # Real bounded git archive and private cleanup.
        tail = argv[5:]
        calls.append(tail)
        if tail[0] == "info":
            fixture = json.loads((ROOT / "tests/fixtures/service_component_docker_json.json").read_bytes())
            return subprocess.CompletedProcess(argv, 0, json.dumps(fixture["info"]), "")
        if tail[:2] == ["image", "inspect"]:
            if fault == "missing_image":
                return subprocess.CompletedProcess(argv, 1, "", "Error: No such image: controlled")
            if tail[-1] == ai.PG_REF:
                image = {"Id": ai.PG_ID, "Os": "linux", "Architecture": "amd64"}
            else:
                archive = next(run.private.glob("ai_gateway.tar"))
                image = image_sample(args, component.sha256(archive.read_bytes()))
                image["Config"]["Labels"][component.SOURCE_LABEL + "commit"] = "0" * 40
            return subprocess.CompletedProcess(argv, 0, json.dumps([image]), "")
        pytest.fail("mutation reached before cached-only admission")
    monkeypatch.setattr(phase7s_pytest_lanes, "_run_progress_captured", captured)
    monkeypatch.setattr(component.shutil, "disk_usage", lambda _: SimpleNamespace(free=8 * 1024**3))
    monkeypatch.setattr(real_auth_recovery, "memory_headroom", lambda: {"effective_available_bytes": (ai.MEMORY_MIB - (fault == "memory")) * 1024**2})
    run = component.ComponentRun(ROOT, tmp_path, component.time.monotonic() + 240)
    private = run.private
    try:
        run.prepare({})
        with pytest.raises(component.ComponentBlocked, match={"memory": "ai_database_memory_headroom",
            "missing_image": "docker_command_failed", "foreign_source": "ai_cached_source_identity"}[fault]):
            ai.run_checks(run, args, ROOT, {})
        assert not run.owner.network_pending and not run.owner.containers
        assert run.cleanup(discover_builds=False)["complete"]
        assert not private.exists()
        assert all(tail[0] in {"info", "image"} for tail in calls)
    finally:
        if private.exists():
            run.cleanup(discover_builds=False)


def test_unknown_container_identity_is_retained_by_owned_cleanup(monkeypatch, tmp_path):
    from scripts import phase7s_pytest_lanes, real_auth_stack

    fixture = json.loads((ROOT / "tests/fixtures/service_component_docker_json.json").read_bytes())["container"]
    calls = []
    def captured(argv, root, **kwargs):
        calls.append(argv[5:])
        return subprocess.CompletedProcess(argv, 0, json.dumps([fixture]), "")
    monkeypatch.setattr(phase7s_pytest_lanes, "_run_progress_captured", captured)
    run = component.ComponentRun(ROOT, tmp_path, component.time.monotonic() + 240)
    run.prepare({})
    run.owner.containers.append(("cf-ai-known", fixture["Image"]))
    fixture["Config"]["Labels"][real_auth_stack.LABEL] = "foreign-run"
    result = run.cleanup(discover_builds=False)
    assert not result["complete"] and "container_cleanup_failed" in result["errors"]
    assert all(tail[:2] == ["container", "inspect"] for tail in calls)
    assert not run.private.exists()


def test_control_path_uses_owned_pg_and_exec_sql_then_cleans_after_ai_failure(monkeypatch, tmp_path):
    """Real orchestration/parser, controlled Docker/SQL boundary; no fake success payload."""
    from scripts import phase7s_pytest_lanes, real_auth_recovery, real_auth_stack

    original = phase7s_pytest_lanes._run_progress_captured
    fixture = json.loads((ROOT / "tests/fixtures/service_component_docker_json.json").read_bytes())
    args = arguments(ai_image_id="sha256:" + "d" * 64)
    containers, network, commands, sql_inputs = {}, None, [], []
    def reply(argv, value="", code=0, error=""):
        return subprocess.CompletedProcess(argv, code, value, error)
    def captured(argv, root, **kwargs):
        nonlocal network
        if argv[0] != "docker":
            return original(argv, root, **kwargs)
        tail = argv[5:]
        commands.append(tail)
        if tail[0] == "info":
            return reply(argv, json.dumps(fixture["info"]))
        if tail[:2] == ["image", "inspect"]:
            image = ({"Id": ai.PG_ID, "Os": "linux", "Architecture": "amd64"} if tail[-1] == ai.PG_REF
                     else image_sample(args, component.sha256((run.private / "ai_gateway.tar").read_bytes())))
            return reply(argv, json.dumps([image]))
        if tail[:2] == ["network", "inspect"]:
            return reply(argv, json.dumps([network])) if network else reply(argv, code=1, error="Error: No such object: " + tail[-1])
        if tail[:2] == ["network", "create"]:
            assert "--internal" in tail
            network = {"Id": "9" * 64, "Internal": True, "Labels": {real_auth_stack.LABEL: run.run_id}, "Containers": {}}
            return reply(argv, network["Id"])
        if tail[:2] == ["network", "rm"]:
            assert tail[-1] == network["Id"] and not containers
            network = None
            return reply(argv)
        if tail[:2] == ["container", "inspect"]:
            value = next((row for row in containers.values() if tail[-1] in {row["Id"], row["Name"].lstrip("/")}), None)
            return reply(argv, json.dumps([value])) if value else reply(argv, code=1, error="Error: No such object: " + tail[-1])
        if tail[0] == "create":
            def option(name):
                inline = next((v.split("=", 1)[1] for v in tail if v.startswith(name + "=")), None)
                return inline if inline is not None else tail[tail.index(name) + 1]
            postgres = ai.PG_REF in tail
            row = copy.deepcopy(fixture["container"])
            row.update(Id=str(len(containers) + 1) * 64, Name="/" + option("--name"), Image=ai.PG_ID if postgres else args.ai_image_id)
            row["Config"].update(User=option("--user"), Labels={real_auth_stack.LABEL: run.run_id},
                                 Env=Path(option("--env-file")).read_text().splitlines())
            tmpfs = [tail[i + 1] if v == "--tmpfs" else v.partition("=")[2] for i, v in enumerate(tail) if v == "--tmpfs" or v.startswith("--tmpfs=")]
            row["HostConfig"].update(NetworkMode=run.owner.network, Memory=(768 if postgres else 384) * 1024**2,
                MemorySwap=(768 if postgres else 384) * 1024**2, NanoCpus=1000000000 if postgres else 200000000,
                PidsLimit=128 if postgres else 64, ReadonlyRootfs=True, Privileged=False,
                RestartPolicy={"Name": "no"}, LogConfig={"Type": "none"}, Tmpfs=dict(v.split(":", 1) for v in tmpfs))
            row["Mounts"] = []
            for i, arg in enumerate(tail):
                if arg == "--mount":
                    mount = dict(v.split("=", 1) for v in tail[i + 1].split(",") if "=" in v)
                    row["Mounts"].append({"Type": "bind", "Source": mount["source"], "Destination": mount["target"], "RW": False})
            row["NetworkSettings"] = {"Networks": {run.owner.network: {}}, "Ports": {}}
            row["RestartCount"] = 0
            containers[row["Id"]] = row
            if postgres:
                assert option("--cpus") == "1" and option("--user") == "999:999"
                assert any(v.startswith("/var/lib/postgresql/data:rw,nosuid,size=512m,uid=999,gid=999") for v in tmpfs)
                assert any(v.startswith("/var/run/postgresql:rw,nosuid,size=8m,uid=999,gid=999") for v in tmpfs)
            else:
                assert option("--cpus") == "0.2" and "--pull=never" in tail
                assert "--workers" not in tail  # Payload launches the exact shipping two-worker command.
            assert not any(v.startswith("--publish") for v in tail)
            return reply(argv, row["Id"])
        if tail[0] == "start":
            row = next(row for row in containers.values() if tail[-1] in {row["Id"], row["Name"].lstrip("/")})
            if row["Image"] == ai.PG_ID:
                row["State"]["Running"] = True
                return reply(argv)
            return reply(argv, json.dumps({"status": "failed", "error": "controlled_ai_start_failure"}), code=7)
        if tail[0] == "exec":
            if "pg_isready" in tail:
                return reply(argv)
            sql = base64.b64decode(tail[-2]).decode()
            sql_inputs.append(sql)
            if "json_build_object" in sql:
                return reply(argv, json.dumps(sql_sample(initial=True)))
            assert "CREATE ROLE ai_gw" in sql and (ROOT / "admin_service/ai_gateway_role.sql").read_text() in sql
            assert "CREATE TABLE" not in sql
            return reply(argv)
        if tail[0] == "rm":
            del containers[tail[-1]]
            return reply(argv)
        pytest.fail("unrecognized controlled boundary operation")
    monkeypatch.setattr(phase7s_pytest_lanes, "_run_progress_captured", captured)
    monkeypatch.setattr(component.shutil, "disk_usage", lambda _: SimpleNamespace(free=8 * 1024**3))
    monkeypatch.setattr(real_auth_recovery, "memory_headroom", lambda: {"effective_available_bytes": ai.MEMORY_MIB * 1024**2})
    run = component.ComponentRun(ROOT, tmp_path, component.time.monotonic() + 240)
    report = {}
    try:
        run.prepare({})
        with pytest.raises(component.ComponentBlocked, match="^ai_runtime_terminal$"):
            ai.run_checks(run, args, ROOT, report)
        assert report["initial_database"] == sql_sample(initial=True)
        assert report["ai_result"]["status"] == "failed"
        assert len(sql_inputs) == 2
        assert run.cleanup(discover_builds=False)["complete"]
        assert not containers and network is None and not run.private.exists()
        assert not any(tail[0] in {"build", "pull", "run", "rmi"} for tail in commands)
    finally:
        if run.private.exists():
            run.cleanup(discover_builds=False)


@pytest.mark.parametrize("failure", ["cancel", "source_changed", "foreign_private_file"])
def test_execution_finalizer_restores_signals_and_rejects_incomplete_terminal(monkeypatch, tmp_path, failure):
    import signal

    calls, owned = [], []
    original_handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    def source(commit, tree):
        calls.append((commit, tree))
        if len(calls) > 1 and failure == "source_changed":
            raise RuntimeError("controlled source drift")
        return {"commit": commit, "tree": tree}
    def checks(run, args, root, report):
        owned.append(run.private)
        if failure == "foreign_private_file":
            (run.private / "retained-caller-fixture").write_text("controlled caller file")
        raise component.ComponentBlocked("ai_database_interrupted")
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(Path, "is_socket", lambda _: True)
    monkeypatch.setattr(os, "access", lambda *a: True)
    monkeypatch.setattr(component.shutil, "which", lambda *a, **k: "/controlled/docker")
    monkeypatch.setattr(cloud_dev, "check_source", source)
    monkeypatch.setattr(ai, "run_checks", checks)
    args = arguments(execute=True, output=tmp_path / "receipt", ai_image_id="sha256:" + "d" * 64)
    report = ai.execute(args, ROOT, ai.plan(args, ROOT))
    assert report["status"] == "failed" and report["error"] == "ai_database_interrupted"
    assert report["qualification"]["ai_database_live_acceptance"] is False and len(calls) == 2
    assert json.loads((args.output / "ai-database.json").read_bytes()) == report
    assert {sig: signal.getsignal(sig) for sig in original_handlers} == original_handlers
    if failure == "foreign_private_file":
        assert not report["cleanup"]["complete"]
        file = owned[0] / "retained-caller-fixture"
        assert file.read_text() == "controlled caller file"
        file.unlink()  # Explicit fixture disposal after refusal evidence.
        owned[0].rmdir()
    else:
        assert report["cleanup"]["complete"] and not owned[0].exists()
    assert report["source_unchanged"] is (failure != "source_changed")


def test_every_node_is_linux_owned_and_original_optional_native_nodes_unchanged():
    from tests import conftest

    module = "tests/test_ai_database_validation.py"
    for function in (name for name in globals() if name.startswith("test_")):
        for lane in ("a", "b", "c"):
            assert ci_postgres_partition.node_platform(module + "::" + function + "[controlled]", lane) == "linux"
    assert Path(module).name in conftest._non_linux_owner_collect_ignore("win32")
    assert len(ci_postgres_partition.ORIGINAL_OPTIONAL_NODES) == 4


def test_three_component_guard_still_rejects_internal_network():
    fixture = json.loads((ROOT / "tests/fixtures/service_component_docker_json.json").read_bytes())["container"]
    fixture = copy.deepcopy(fixture)
    fixture["HostConfig"]["NetworkMode"] = "cf-ai-controlled"
    with pytest.raises(component.ComponentBlocked, match="runtime_resource_isolation"):
        component.check_runtime_isolation(fixture, fixture["Image"], 192, .1, [])

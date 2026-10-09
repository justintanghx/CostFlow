"""Offline SQL/HTTP samples and real synthetic processes; no Docker or PG acceptance."""
from __future__ import annotations

import base64
import copy
import json
import os
import secrets
import shlex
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
    assert ai.AI_CPUS == report["limits"]["ai_cpus"] == report["limits"]["postgres_cpus"] == 1
    assert "minimum_effective_cpu_millicores" not in report["limits"]
    assert "unknown" in report["limits"]["cpu_capacity"]
    assert "observed visible" in report["limits"]["memory_admission"]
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
    # Historical inspect shape plus exact maintained builder output/pinned OCI
    # Env. Rebind only controlled source labels/ENV; do not drop production keys.
    fixture = json.loads((ROOT / "tests/fixtures/service_component_docker_json.json").read_bytes())
    value = fixture["cached_component_images"]["ai_gateway"]
    value["Id"] = args.ai_image_id
    config = json.loads((ROOT / "tests/fixtures/ai_component_builder_environment.json").read_bytes())["Config"]
    bindings = {"COSTFLOW_IMAGE_SOURCE_COMMIT": args.expected_commit, "COSTFLOW_IMAGE_SOURCE_TREE": args.expected_tree,
                "COSTFLOW_IMAGE_SOURCE_ARCHIVE_SHA256": archive}
    config["Env"] = [row.partition("=")[0] + "=" + bindings.get(row.partition("=")[0], row.partition("=")[2]) for row in config["Env"]]
    value["Config"].update(config)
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
            ai.check_cached_images(image, pg, args, "c" * 64, ROOT)
    else:
        ai.check_cached_images(image, pg, args, "c" * 64, ROOT)


def test_environment_fixture_matches_exact_maintained_builder_and_oci_bytes():
    sample = json.loads((ROOT / "tests/fixtures/ai_component_builder_environment.json").read_bytes())
    base = ROOT / sample["provenance"]["base_config"]
    recipe = component.derived_recipe(ROOT, "ai_gateway", "e" * 32, None)
    assert component.sha256(base.read_bytes()) == sample["provenance"]["base_config_sha256"]
    assert component.sha256(recipe) == sample["provenance"]["derived_recipe_sha256"]
    env = dict(row.split("=", 1) for row in json.loads(base.read_bytes())["config"]["Env"])
    bindings = {"COSTFLOW_SOURCE_COMMIT": "a" * 40, "COSTFLOW_SOURCE_TREE": "b" * 40, "COSTFLOW_SOURCE_ARCHIVE_SHA256": "c" * 64}
    for line in recipe.decode().replace("\\\n", "").splitlines():
        if line.startswith("ENV "):
            for item in shlex.split(line[4:]):
                key, value = item.split("=", 1)
                for name, binding in bindings.items():
                    value = value.replace("${" + name + "}", binding)
                env[key] = value
    assert sample["Config"]["Env"] == [key + "=" + value for key, value in env.items()]
    assert len(env) == 16 and all(env[key] == value for key, value in ai.BUILD_ENV.items())


@pytest.mark.parametrize("key", list(ai.BUILD_ENV))
@pytest.mark.parametrize("fault", ["value", "missing", "duplicate"])
def test_fixed_pip_fields_require_exact_keys_values_and_uniqueness(key, fault):
    args = arguments(ai_image_id="sha256:" + "d" * 64)
    image = image_sample(args, "c" * 64)
    rows = image["Config"]["Env"]
    original = next(row for row in rows if row.startswith(key + "="))
    if fault == "value":
        rows[rows.index(original)] = key + "=unreviewed-value"
    elif fault == "missing":
        rows.remove(original)
    else:
        rows.append(original)
    with pytest.raises(component.ComponentBlocked, match="^ai_image_environment_scope$"):
        ai.check_cached_images(image, {"Id": ai.PG_ID, "Os": "linux", "Architecture": "amd64"}, args, "c" * 64, ROOT)


@pytest.mark.parametrize("key", [*ai.PROVIDER_KEYS, "HTTP_PROXY", "https_proxy", "ALL_PROXY", "NO_PROXY", "PIP_CERT", "PIP_TRUSTED_HOST", "PIP_CONFIG_FILE"])
def test_unreviewed_pip_proxy_and_secret_environment_remains_refused(key):
    args = arguments(ai_image_id="sha256:" + "d" * 64)
    image = image_sample(args, "c" * 64)
    image["Config"]["Env"].append(key + "=unreviewed-test-value")
    with pytest.raises(component.ComponentBlocked, match="^ai_image_environment_scope$"):
        ai.check_cached_images(image, {"Id": ai.PG_ID, "Os": "linux", "Architecture": "amd64"}, args, "c" * 64, ROOT)


def test_old_190_source_image_cannot_qualify_new_candidate():
    args = arguments(ai_image_id="sha256:" + "d" * 64, expected_commit="3563a11ca6a3d5880599c337dc5b98b1eec2a9f4",
                     expected_tree="b1a4f7e0791db2a39ff78346cc11e6758159a6c0")
    old = arguments(ai_image_id=args.ai_image_id, expected_commit="190bb42ba0cfc4a46ab95ca20197cbb31746f349",
                    expected_tree="6e6c8d6e5c3eb37cd4c8c5bd75cc74dca5a6dfc2")
    with pytest.raises(component.ComponentBlocked, match="^ai_cached_source_identity$"):
        ai.check_cached_images(image_sample(old, "c" * 64), {"Id": ai.PG_ID, "Os": "linux", "Architecture": "amd64"}, args, "c" * 64, ROOT)


@pytest.mark.parametrize("case,quota", [("exact", "120000 100000"),
    ("short", "10000 100000"), ("hidden_root", "200000 100000"),
    ("hidden_mount", "400000 100000"), ("affinity", "200000 100000"),
    ("missing_info", "200000 100000")])
def test_cpu_diagnostics_preserve_visible_bounds_without_capacity_admission(monkeypatch, tmp_path, case, quota):
    from scripts import phase9_synthetic_api_rehearsal as runtime
    from tests.test_ten_service_cpu_hierarchy import hierarchy

    make = hierarchy.__wrapped__(tmp_path, monkeypatch)
    hidden = case in {"hidden_root", "hidden_mount"}
    proc, base = make(group="/" if hidden else "/parent/task",
        quotas=(quota,) if hidden else (None, quota, "max 100000"),
        mount_root="/.." if case == "hidden_mount" else "/")
    (base / "cpuset.cpus.effective").write_text("0-4\n")
    if case == "affinity":
        monkeypatch.setattr(runtime.os, "sched_getaffinity", lambda _: {7})
    info = {} if case == "missing_info" else {"NCPU": 64}
    value = ai.cpu_diagnostics(info, proc=proc)
    assert value["capacity"] == "unknown" and value["admission_gate"] is False
    assert "required_millicores" not in value and "verified" not in value
    assert value["visible_controls"][-1]["cpuset.cpus.effective"] == "0-4"
    assert quota in [row["cpu.max"] for row in value["visible_controls"]]
    assert value["ancestors_unverified"] is (hidden or case == "missing_info")
    if case in {"hidden_mount", "missing_info"}:
        assert value["strict_reader"] == "unverified"
    else:
        assert value["strict_reader"]["effective_millicores"] == (
            100 if case == "short" else 1000 if case == "affinity" else 1200 if case == "exact" else 2000)
    if case == "hidden_mount":
        assert value["mount_root"] == "/.." and value["hierarchy_complete"] is False


@pytest.fixture
def memory_view(tmp_path):
    counter = 0
    def make(*, root_limit="max", parent_limit="max", leaf_limit="max", used=0, host_kib=16 * 1024**2, mount_root="/.."):
        nonlocal counter
        folder = tmp_path / ("memory-" + str(counter))
        counter += 1
        proc, base = folder / "proc", folder / "cgroup"
        (proc / "self").mkdir(parents=True)
        (proc / "self/cgroup").write_text("0::/parent/task\n")
        (proc / "self/mountinfo").write_text(f"1 0 0:1 {mount_root} {base} rw - cgroup2 cgroup rw\n")
        (proc / "meminfo").write_text(f"MemTotal: 16777216 kB\nMemAvailable: {host_kib} kB\n")
        for path, limit in ((base, root_limit), (base / "parent", parent_limit), (base / "parent/task", leaf_limit)):
            path.mkdir(parents=True, exist_ok=True)
            (path / "memory.max").write_text(str(limit) + "\n")
            (path / "memory.current").write_text(str(used) + "\n")
        return proc, base
    return make


@pytest.mark.parametrize("bound", ["root", "parent", "leaf", "host", "docker", "usage_exceeds_limit"])
@pytest.mark.parametrize("sufficient", [False, True])
def test_memory_snapshot_checks_all_visible_ancestors_host_and_docker(memory_view, bound, sufficient):
    required = ai.MEMORY_MIB * 1024**2
    remaining = required if sufficient else required - (1024 if bound == "host" else 1)
    values = {"root_limit": 16 * 1024**3} if bound in {"host", "docker"} else {}
    info = {"MemTotal": 16 * 1024**3}
    if bound in {"root", "parent", "leaf"}:
        values[bound + "_limit"] = remaining + 8192
    elif bound == "host":
        values["host_kib"] = remaining // 1024
    elif bound == "docker":
        info["MemTotal"] = remaining
    else:
        values["leaf_limit"] = 8192 + required if sufficient else 1
    proc, _ = memory_view(used=8192, **values)
    capacity = {}
    if sufficient:
        row = ai.check_memory_capacity(info, capacity, proc=proc)
        assert row["threshold_passed"]
    else:
        with pytest.raises(component.ComponentBlocked, match="^ai_database_memory_headroom$"):
            ai.check_memory_capacity(info, capacity, proc=proc)
    row = capacity["memory"]
    assert row["scope"] == "observed_visible_headroom" and row["status"] == "observed"
    assert row["hidden_ancestors"] == "unknown" and row["hierarchy_complete"] is row["guaranteed"] is False
    assert "effective_available_bytes" not in row
    assert row["threshold_passed"] is sufficient
    assert [level["relative_path"] for level in row["visible_controls"]] == ["parent/task", "parent", "."]
    assert all(level["usage_bytes"] == 8192 for level in row["visible_controls"])
    assert row["observed_visible_headroom_bytes"] == (0 if bound == "usage_exceeds_limit" and not sufficient else remaining)
    assert row["mount_root"] == "/.."


@pytest.mark.parametrize("finite_layer", [None, "root", "parent", "leaf"])
def test_memory_snapshot_requires_at_least_one_finite_visible_budget(memory_view, finite_layer):
    required = ai.MEMORY_MIB * 1024**2
    limits = {} if finite_layer is None else {finite_layer + "_limit": required + 8192}
    proc, _ = memory_view(used=8192, **limits)
    capacity = {}
    if finite_layer is None:
        with pytest.raises(component.ComponentBlocked, match="^ai_database_visible_finite_memory_budget_missing$"):
            ai.check_memory_capacity({"MemTotal": 16 * 1024**3}, capacity, proc=proc)
        row = capacity["memory"]
        assert row["status"] == "visible_finite_budget_missing" and row["threshold_passed"] is False
        assert row["finite_visible_budget_count"] == 0 and "observed_visible_headroom_bytes" not in row
        assert all(level["declared_unlimited"] for level in row["visible_controls"])
        assert row["host_mem_available_bytes"] > required and row["docker_mem_total_bytes"] > required
    else:
        row = ai.check_memory_capacity({"MemTotal": 16 * 1024**3}, capacity, proc=proc)
        assert row["finite_visible_budget_count"] == 1 and row["threshold_passed"]
        assert row["observed_visible_headroom_bytes"] == required
    assert row["hierarchy_complete"] is row["guaranteed"] is False and row["hidden_ancestors"] == "unknown"


@pytest.mark.parametrize("fault", ["missing_root_limit", "missing_parent_usage", "missing_leaf_limit", "bad_limit",
    "negative_usage", "missing_memavailable", "duplicate_memavailable", "bad_memavailable_unit", "missing_docker",
    "bool_docker", "zero_docker", "duplicate_mount", "symlink_control", "missing_mountinfo", "traversal"])
def test_memory_snapshot_unknown_or_malformed_inputs_do_not_pass(memory_view, fault):
    proc, base = memory_view()
    info = {"MemTotal": 16 * 1024**3}
    if fault == "missing_root_limit":
        (base / "memory.max").unlink()
    elif fault == "missing_parent_usage":
        (base / "parent/memory.current").unlink()
    elif fault == "missing_leaf_limit":
        (base / "parent/task/memory.max").unlink()
    elif fault == "bad_limit":
        (base / "memory.max").write_text("unknown\n")
    elif fault == "negative_usage":
        (base / "parent/memory.current").write_text("-1\n")
    elif fault == "missing_memavailable":
        (proc / "meminfo").write_text("MemTotal: 16777216 kB\n")
    elif fault == "duplicate_memavailable":
        (proc / "meminfo").write_text("MemAvailable: 16777216 kB\n" * 2)
    elif fault == "bad_memavailable_unit":
        (proc / "meminfo").write_text("MemAvailable: 16777216 bytes\n")
    elif fault == "missing_docker":
        info = {}
    elif fault == "bool_docker":
        info["MemTotal"] = True
    elif fault == "zero_docker":
        info["MemTotal"] = 0
    elif fault == "duplicate_mount":
        path = proc / "self/mountinfo"
        path.write_text(path.read_text() * 2)
    elif fault == "missing_mountinfo":
        (proc / "self/mountinfo").unlink()
    elif fault == "traversal":
        (proc / "self/cgroup").write_text("0::/../outside\n")
    else:
        path = base / "memory.max"
        path.unlink()
        path.symlink_to(base / "parent/memory.max")
    capacity = {}
    with pytest.raises(component.ComponentBlocked, match="^ai_database_memory_snapshot_unverified$"):
        ai.check_memory_capacity(info, capacity, proc=proc)
    row = capacity["memory"]
    assert row["status"] == "unverified" and "threshold_passed" not in row
    assert row["guaranteed"] is False and row["hidden_ancestors"] == "unknown"


@pytest.mark.parametrize("postgres", [False, True])
@pytest.mark.parametrize("fault", ["none", "memory", "swap", "cpu", "unlimited", "malformed"])
def test_container_effective_cpu_memory_controls_are_required(postgres, fault):
    memory = (768 if postgres else 384) * 1024**2
    quota = 100000
    raw = f"{memory}\n0\n{quota} 100000"
    raw = {"memory": f"{memory - 1}\n0\n{quota} 100000",
           "swap": f"{memory}\n1\n{quota} 100000", "cpu": f"{memory}\n0\n{quota + 1} 100000",
           "unlimited": f"{memory}\n0\nmax 100000", "malformed": "missing"}.get(fault, raw)
    if fault == "none":
        assert ai.check_runtime_limits(raw, postgres=postgres)["cpu_quota_us"] == quota
    else:
        with pytest.raises(component.ComponentBlocked, match="^ai_database_effective_limits$"):
            ai.check_runtime_limits(raw, postgres=postgres)


@pytest.mark.parametrize("inputs_only,quota,passes", [(False, 100000, True), (False, 20000, False),
                                                     (True, 20000, True), (True, 100000, False)])
def test_functional_and_input_cpu_profiles_reject_each_others_limit(inputs_only, quota, passes):
    raw = f"{384 * 1024**2}\n0\n{quota} 100000"
    if passes:
        assert ai.check_runtime_limits(raw, postgres=False, inputs_only=inputs_only)["cpu_quota_us"] == quota
    else:
        with pytest.raises(component.ComponentBlocked, match="^ai_database_effective_limits$"):
            ai.check_runtime_limits(raw, postgres=False, inputs_only=inputs_only)
    with pytest.raises(component.ComponentBlocked, match="^ai_database_effective_limits$"):
        ai.check_runtime_limits(f"{768 * 1024**2}\n0\n100000 100000", postgres=True, inputs_only=True)


@pytest.mark.parametrize("cpus,passes", [(1000000000, True), (200000000, False), (1100000000, False)])
def test_functional_host_cpu_cap_is_exactly_one(cpus, passes):
    network, run_id = "cf-ai-" + "e" * 32, "e" * 32
    image = "sha256:" + "d" * 64
    run = SimpleNamespace(run_id=run_id, ai_image_id=image, owner=SimpleNamespace(network=network))
    info = copy.deepcopy(json.loads((ROOT / "tests/fixtures/service_component_docker_json.json").read_bytes())["container"])
    info.update(Image=image, Name="/" + network + "-ai")
    info["Config"].update(User="1000:1000", Labels={"com.costflow.auth-rehearsal": run_id})
    info["HostConfig"].update(NetworkMode=network, Memory=384 * 1024**2, MemorySwap=384 * 1024**2,
        NanoCpus=cpus, PidsLimit=64, ReadonlyRootfs=True, CapDrop=["ALL"], CapAdd=None,
        Privileged=False, SecurityOpt=["no-new-privileges"], LogConfig={"Type": "none"},
        RestartPolicy={"Name": "no"}, PortBindings={}, Tmpfs={"/tmp": "rw,noexec,nosuid,size=16m"})
    info["NetworkSettings"] = {"Networks": {network: {}}, "Ports": {}}
    info["Mounts"] = []
    if passes:
        ai.check_isolation(info, run, postgres=False)
    else:
        with pytest.raises(component.ComponentBlocked, match="^ai_database_runtime_isolation$"):
            ai.check_isolation(info, run, postgres=False)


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
    assert 'role_password="$CF_AI_PASSWORD"' not in argv[4] and "role_password=" not in argv[4]
    assert "-h 127.0.0.1" in argv[4]
    assert not any("5432" in arg or "postgresql://" in arg for arg in argv)


@pytest.fixture
def sql_utilities(tmp_path):
    """Execute the actual inner shell against controlled PG utility samples."""
    from scripts import phase7s_pytest_lanes

    bin_path = tmp_path / "bin"
    bin_path.mkdir()
    audit = tmp_path / "audit.jsonl"
    ready = '''
import json,os,sys
from pathlib import Path
path=Path(os.environ['CF_SQL_AUDIT'])
rows=[json.loads(row) for row in path.read_text().splitlines()] if path.exists() else []
tcp='-h' in sys.argv
previous=sum(row.get('kind')=='tcp' for row in rows)
code=0 if not tcp or previous else 1
if tcp:
    assert sys.argv[sys.argv.index('-h')+1]=='127.0.0.1'
    assert sys.argv[sys.argv.index('-t')+1]=='1'
with path.open('a') as output: output.write(json.dumps({'kind':'tcp' if tcp else 'socket','exit':code,'argv':sys.argv[1:]})+'\\n')
sys.exit(code)
'''
    psql = r'''
import json,os,sys
from pathlib import Path
sql=sys.stdin.read(); password=os.environ['CF_AI_PASSWORD']; admin=os.environ['POSTGRES_PASSWORD']
seed='CREATE ROLE ai_gw' in sql
row={'kind':'seed' if seed else 'identity','argv':[arg.replace(password,'<redacted>').replace(admin,'<redacted>') for arg in sys.argv[1:]],
     'secret_in_argv':any(password in arg or admin in arg for arg in sys.argv[1:]),
     'secret_in_sql':password in sql or admin in sql,
     'getenv_used':r'\getenv role_password CF_AI_PASSWORD' in sql,
     'admin_password_environment_matches':os.environ.get('PGPASSWORD')==admin,
     'error_statement_logging_suppressed':"SET log_min_error_statement = 'panic';" in sql}
with Path(os.environ['CF_SQL_AUDIT']).open('a') as output: output.write(json.dumps(row)+'\n')
if seed:
    if os.environ.get('CF_SQL_FAILURE')=='1':
        print(password); print(admin,file=sys.stderr); sys.exit(9)
    assert row['getenv_used'] and row['error_statement_logging_suppressed']; sys.exit(0)
assert 'current_database()' in sql
print(json.dumps({'database':os.environ.get('CF_SQL_DATABASE',sys.argv[-1]),'version':int(os.environ.get('CF_SQL_VERSION','150008'))}))
'''
    for name, code in (("pg_isready", ready), ("psql", psql)):
        path = bin_path / name
        path.write_text("#!" + sys.executable + "\n" + code)
        path.chmod(0o700)
    env = {"PATH": str(bin_path) + os.pathsep + os.defpath, "PYTHONDONTWRITEBYTECODE": "1",
           "CF_SQL_AUDIT": str(audit), "CF_AI_PASSWORD": secrets.token_hex(24), "POSTGRES_PASSWORD": secrets.token_hex(24)}
    results = []
    def command(argv, **kwargs):
        assert argv[:3] == ["docker", "exec", "cf-ai-controlled-postgres"]
        inner = argv[3:]
        result = phase7s_pytest_lanes._run_progress_captured(inner, tmp_path,
            deadline=component.time.monotonic() + 5, diagnostics=tmp_path / f"process-{len(results)}.json", env=env)
        assert result.execution["child_reaped"] and result.execution["cleanup_complete"]
        results.append(result)
        return result
    def docker(*args):
        result = command(["docker", *args])
        component.require(result.returncode == 0, "docker_command_failed")
        return result.stdout
    run = SimpleNamespace(owner=SimpleNamespace(network="cf-ai-controlled"), command=command, docker=docker)
    return run, env, results, audit


def test_formal_tcp_readiness_waits_past_temporary_socket_and_checks_target_before_seed(sql_utilities):
    run, env, results, audit = sql_utilities
    socket_ready = run.command(["docker", "exec", "cf-ai-controlled-postgres", "pg_isready", "-U", "postgres", "-d", "cf_ai_test"])
    assert socket_ready.returncode == 0
    assert ai.wait_for_database(run, "cf_ai_test") == {"database": "cf_ai_test", "version": 150008}
    ai.database_sql(run, "cf_ai_test", "SELECT format('CREATE ROLE ai_gw LOGIN PASSWORD %L NOINHERIT', :'role_password') \\gexec\n", seed=True)
    rows = [json.loads(row) for row in audit.read_text().splitlines()]
    assert [(row["kind"], row.get("exit")) for row in rows] == [("socket", 0), ("tcp", 1), ("tcp", 0), ("identity", None), ("seed", None)]
    seed = rows[-1]
    assert seed["getenv_used"] and seed["admin_password_environment_matches"] and seed["error_statement_logging_suppressed"]
    assert not seed["secret_in_argv"] and not seed["secret_in_sql"]
    assert seed["argv"] == ["-X", "-qAt", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1", "-U", "postgres", "-d", "cf_ai_test"]
    assert all(env["CF_AI_PASSWORD"] not in result.stdout + result.stderr and env["POSTGRES_PASSWORD"] not in result.stdout + result.stderr for result in results)


@pytest.mark.parametrize("field,value", [("CF_SQL_DATABASE", "unintended_db"), ("CF_SQL_VERSION", "150009")])
def test_tcp_ready_is_insufficient_when_target_database_or_version_is_wrong(sql_utilities, field, value):
    run, env, _, audit = sql_utilities
    env[field] = value
    with pytest.raises(component.ComponentBlocked, match="^postgres_target_database_identity$"):
        ai.wait_for_database(run, "cf_ai_test")
    rows = [json.loads(row) for row in audit.read_text().splitlines()]
    assert [(row["kind"], row.get("exit")) for row in rows] == [("tcp", 1), ("tcp", 0), ("identity", None)]
    assert all(row["kind"] != "seed" for row in rows)


def test_actual_inner_psql_failure_discards_secret_output_and_keeps_passwords_out_of_argv(sql_utilities):
    run, env, results, audit = sql_utilities
    env["CF_SQL_FAILURE"] = "1"
    with pytest.raises(component.ComponentBlocked, match="^docker_command_failed$"):
        ai.database_sql(run, "cf_ai_test", "SELECT format('CREATE ROLE ai_gw LOGIN PASSWORD %L NOINHERIT', :'role_password') \\gexec\n", seed=True)
    row = json.loads(audit.read_text())
    assert row["getenv_used"] and not row["secret_in_argv"] and not row["secret_in_sql"]
    assert results[-1].stdout == "" and results[-1].stderr == "ai_database_seed_failed\n"
    assert env["CF_AI_PASSWORD"] not in results[-1].stderr and env["POSTGRES_PASSWORD"] not in results[-1].stderr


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
    diagnostic = record["diagnostics"]
    assert diagnostic["schema"] == "costflow.ai_observer_diagnostics.v1"
    assert diagnostic["term_sent_seconds"] > 0 and diagnostic["logs"]["first_error"] is None
    assert set(diagnostic["resource_counters"]) == {"before", "after"}
    assert all(set(row) == {"cpu.stat", "memory.events", "pids.events"}
               for row in diagnostic["resource_counters"].values())
    assert {e["pid"] for e in diagnostic["logs"]["events"] if e["event"] == "worker_started"} == set(record["started_workers"])
    assert all(0 <= e["observed_seconds"] for e in diagnostic["logs"]["events"])
    assert len(json.dumps(diagnostic).encode()) <= 16384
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


def test_real_controlled_observer_unknown_exception_is_hashed_and_still_fails(monkeypatch, tmp_path):
    secret = "FixturePassword_UnknownClass"
    fixture = tmp_path / "synthetic_supervisor.py"
    fixture.write_text(SYNTHETIC_SUPERVISOR)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    error = type(secret, (Exception,), {})
    def rejected(*args):
        raise error("postgresql://ai_gw:" + secret + "@postgres/db")
    monkeypatch.setattr(ai, "worker_snapshot", rejected)
    record = ai.observe_supervisor([sys.executable, str(fixture), str(port), "normal"], cwd=tmp_path,
        env={"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"}, port=port, startup_seconds=5,
        shutdown_seconds=3)
    first = record["diagnostics"]["logs"]["first_error"]
    assert record["observer_error"] == first["category"] == "unknown"
    assert first["exception_type_sha256"] == component.sha256(secret.encode())
    assert record["signal_sent"] and record["child_reaped"] and record["supervisor_identity_gone"]
    assert record["process_group_remaining"] == [] and record["process_group_read_errors"] == 0
    assert "health_passed" in record and not record["health_passed"]  # Probe was never issued.
    assert not ai.shutdown_verdict({**record, "uvicorn_version": "0.32.1"})
    assert secret not in json.dumps(record) and "postgresql" not in json.dumps(record)


def test_real_controlled_observer_malformed_pid_keeps_safe_failed_diagnostics(tmp_path):
    fixture = tmp_path / "synthetic_supervisor.py"
    fixture.write_text(SYNTHETIC_SUPERVISOR.replace("children=[subprocess.Popen",
        "print('Started server process ['+'9'*6000+']',flush=True)\nchildren=[subprocess.Popen"))
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    record = ai.observe_supervisor([sys.executable, str(fixture), str(port), "normal"], cwd=tmp_path,
        env={"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1"}, port=port, startup_seconds=5,
        shutdown_seconds=3)
    assert record["observer_error"] == record["diagnostics"]["logs"]["first_error"]["category"] == "unknown"
    assert record["signal_sent"] and record["child_reaped"] and record["capture_complete"]
    assert record["process_group_remaining"] == [] and record["process_group_read_errors"] == 0
    assert not ai.shutdown_verdict({**record, "uvicorn_version": "0.32.1"})
    assert "9" * 100 not in json.dumps(record) and len(json.dumps(record["diagnostics"]).encode()) <= 16384


@pytest.mark.parametrize("marker", ["ERROR: controlled failure", "Traceback", "Child process [123] died", "respawn"])
def test_actual_log_parser_classifies_failure_or_respawn(marker):
    assert ai.lifecycle_logs(marker.encode(), 1)["startup_or_shutdown_error"] is True


# Exact default logger templates from the pinned 0.32.1 server/supervisor/lifespan source.
# This sample is not the deleted 544-byte capture or another real container run.
UVICORN_0321_LOG_SAMPLE = b"""INFO:     Started parent process [10]
INFO:     Started server process [13]
INFO:     Waiting for application startup.
INFO:     Application startup complete.
INFO:     Started server process [14]
INFO:     Waiting for application startup.
INFO:     Application startup complete.
INFO:     Received SIGTERM, exiting.
INFO:     Terminated child process [13]
INFO:     Terminated child process [14]
INFO:     Waiting for application shutdown.
INFO:     Application shutdown complete.
INFO:     Finished server process [13]
INFO:     Waiting for application shutdown.
INFO:     Application shutdown complete.
INFO:     Finished server process [14]
INFO:     Waiting for child process [13]
INFO:     Waiting for child process [14]
INFO:     Stopping parent process [10]
"""


def test_diagnostic_pinned_lifecycle_sample_keeps_normalized_events_and_original_counts():
    first = ai.log_diagnostics(UVICORN_0321_LOG_SAMPLE.splitlines(keepends=True)[0], .125)
    result = ai.log_diagnostics(UVICORN_0321_LOG_SAMPLE, 4.5, first)
    assert result["first_error"] is None and not result["truncated"]
    assert result["events"][0] == {"line": 0, "event": "parent_started", "pid": 10, "observed_seconds": .125}
    assert result["events"][1]["observed_seconds"] == 4.5
    assert [e["pid"] for e in result["events"] if e["event"] == "worker_started"] == [13, 14]
    assert all(e["pid"] is None for e in result["events"] if e["event"] == "startup_complete")
    original = ai.lifecycle_logs(UVICORN_0321_LOG_SAMPLE, 10)
    assert original["started_workers"] == original["finished_workers"] == [13, 14]
    assert original["startup_count"] == original["shutdown_count"] == 2
    assert original["parent_started"] and original["parent_finished"] and not original["startup_or_shutdown_error"]


@pytest.mark.parametrize("message,category", [
    ("INFO:     Child process [12] died", "worker_died"),
    ("ERROR:    Application startup failed. Exiting.", "startup_failed"),
    ("ERROR:    Application shutdown failed. Exiting.", "shutdown_failed"),
    ("INFO:     ASGI 'lifespan' protocol appears unsupported.", "lifespan_unsupported"),
    ("ERROR:    Cancel 2 running task(s), timeout graceful shutdown exceeded", "graceful_shutdown_timeout"),
    ("private text containing respawn", "unknown"),
])
def test_diagnostic_first_error_category_is_fixed_and_keeps_original_failure(message, category):
    raw = message.encode()
    result = ai.log_diagnostics(raw, .25)
    later = ai.log_diagnostics(raw + b"\nINFO:     Child process [17] died", 3, result)
    assert result["first_error"]["category"] == category
    assert later["first_error"] == result["first_error"] and later["first_error"]["observed_seconds"] == .25
    assert ai.lifecycle_logs(raw, 10)["startup_or_shutdown_error"] is True
    assert message not in json.dumps(result)


@pytest.mark.parametrize("colored", [False, True])
def test_diagnostic_secret_messages_source_lines_unknown_paths_and_classes_never_leave_capture(colored):
    secret = "FixturePassword_7319"
    dsn = "postgresql://ai_gw:" + secret + "@postgres/db"
    raw = ("ERROR:    private " + dsn + "\nTraceback (most recent call last):\n"
           '  File "/app/ai_gateway/store.py", line 73, in ' + secret + "\n"
           '    connection.execute("password=' + secret + '")\n'
           '  File "/usr/local/lib/python3.12/site-packages/psycopg/connection_async.py", line 91, in execute\n'
           '  File "/app/ai_gateway/' + secret + '.py", line 12, in private\n'
           '  File "/tmp/' + secret + '/ai_gateway/store.py", line 13, in private\n'
           "psycopg.errors.InsufficientPrivilege: " + dsn + "\n"
           "Private" + secret + "Error: " + dsn + "\n"
           "PASSWORD=" + secret + "\n"
           "{\"events\":[\"" + secret + "\"]}\n").encode()
    if colored:
        raw = b"\x1b[31m" + raw + b"\x1b[0m"
    result = ai.log_diagnostics(raw, .75)
    encoded = json.dumps(result)
    assert all(value not in encoded for value in (secret, dsn, "postgresql", "PASSWORD", "connection.execute", "/app/", "/tmp/"))
    assert result["first_error"]["category"] == "unknown" and len(result["first_error"]["capture_sha256"]) == 64
    assert result["exception_types"] == ["psycopg.errors.InsufficientPrivilege"]
    assert result["frames"] == [{"module": "ai_gateway.store", "line": 73}, {"module": "psycopg.connection_async", "line": 91}]
    assert result["unknown_frames"] == 2 and result["unknown_errors"] >= 2
    assert ai.lifecycle_logs(raw, 10)["startup_or_shutdown_error"] is True


@pytest.mark.parametrize("raw", [b"\xffERROR secret", b"Child process [" + b"9" * 6000 + b"] died",
                                  b"Started server process [9999999999] secret", b"\x00respawn hidden\n"])
def test_diagnostic_malformed_and_unknown_log_input_is_bounded_without_text_fallback(raw):
    result = ai.log_diagnostics(raw, 1)
    assert "secret" not in json.dumps(result) and "hidden" not in json.dumps(result)
    assert result["frames"] == result["exception_types"] == result["events"] == []
    if b"ERROR" in raw or b"died" in raw or b"respawn" in raw:
        assert result["first_error"]["category"] == "unknown"


def test_diagnostic_output_caps_preserve_capture_and_original_respawn_failure():
    raw = (b"INFO:     Child process [12] died\n" * 80
           + b'  File "/app/ai_gateway/store.py", line 73, in init\n' * 40
           + b"unused private content\n" * 6000)
    result = ai.log_diagnostics(raw, 2)
    assert result["truncated"] and len(result["events"]) == 64 and len(result["frames"]) == 32
    assert len(json.dumps(result).encode()) <= 16384 and "private" not in json.dumps(result)
    assert ai.lifecycle_logs(raw[:component.SERVER_CAPTURE_BYTES], 10)["startup_or_shutdown_error"] is True


def test_diagnostic_exception_type_cap_never_emits_messages():
    raw = ("Traceback (most recent call last):\n" + "\n".join(name + ": FixturePassword"
           for name in sorted(ai.DIAGNOSTIC_EXCEPTIONS))).encode()
    result = ai.log_diagnostics(raw, 1)
    assert result["truncated"] and len(result["exception_types"]) == 8
    assert set(result["exception_types"]) <= ai.DIAGNOSTIC_EXCEPTIONS and "FixturePassword" not in json.dumps(result)
    assert ai.lifecycle_logs(raw, 10)["startup_or_shutdown_error"] is True


@pytest.mark.parametrize("fault", ["none", "oversize", "duplicate", "invalid", "missing", "unknown",
                                  "negative", "overflow", "digits", "non_ascii"])
def test_diagnostic_cgroup_counters_only_return_fixed_bounded_integer_fields(tmp_path, fault):
    (tmp_path / "cpu.stat").write_text("usage_usec 100\nnr_periods 2\nnr_throttled 1\nthrottled_usec 7\n")
    (tmp_path / "memory.events").write_text("oom 0\noom_kill 0\n")
    (tmp_path / "pids.events").write_text("max 0\n")
    path = tmp_path / "cpu.stat"
    if fault == "oversize":
        path.write_text("x" * 4097)
    elif fault == "duplicate":
        path.write_text("usage_usec 1\nusage_usec 2\n")
    elif fault == "invalid":
        path.write_text("usage_usec FixturePassword\n")
    elif fault == "missing":
        path.unlink()
    elif fault == "unknown":
        path.write_text("usage_usec 100\nFixturePassword postgresql://private\n")
    elif fault == "negative":
        path.write_text("usage_usec -1\n")
    elif fault == "overflow":
        path.write_text("usage_usec 18446744073709551616\n")
    elif fault == "digits":
        path.write_text("usage_usec " + "9" * 21 + "\n")
    elif fault == "non_ascii":
        path.write_bytes(b"usage_usec 100\n\xff 1\n")
    result = ai.observer_counters(tmp_path)
    assert "FixturePassword" not in json.dumps(result) and "postgresql" not in json.dumps(result)
    if fault in {"none", "unknown"}:
        assert result["cpu.stat"]["status"] == "observed" and result["cpu.stat"]["values"]["usage_usec"] == 100
    else:
        assert result["cpu.stat"]["values"] == {} and result["cpu.stat"]["status"] != "observed"
    assert result["memory.events"]["values"] == {"oom": 0, "oom_kill": 0}


def test_actual_payload_parser_preserves_observation_on_coded_terminal_failure():
    observed = {"lifecycle": {"shutdown_timeout": True}, "application_bytes": "passed", "active_pins": 9,
                "runtime_limits": ai.check_runtime_limits(f"{384 * 1024**2}\n0\n100000 100000", postgres=False)}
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
def test_real_component_capture_context_and_cached_admission_stop_before_network(monkeypatch, tmp_path, memory_view, fault):
    from scripts import phase7s_pytest_lanes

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
            return subprocess.CompletedProcess(argv, 0, json.dumps({**fixture["info"], "NCPU": 4, "MemTotal": 16 * 1024**3}), "")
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
    proc, _ = memory_view(parent_limit=(ai.MEMORY_MIB - (fault == "memory")) * 1024**2)
    run = component.ComponentRun(ROOT, tmp_path, component.time.monotonic() + 240)
    private = run.private
    try:
        run.prepare({})
        with pytest.raises(component.ComponentBlocked, match={"memory": "ai_database_memory_headroom",
            "missing_image": "docker_command_failed", "foreign_source": "ai_cached_source_identity"}[fault]):
            ai.run_checks(run, args, ROOT, {}, proc=proc)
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


@pytest.mark.parametrize("ai_terminal", [(0, False, 0), (137, True, 2)])
def test_control_path_uses_owned_pg_and_exec_sql_then_cleans_after_ai_failure(monkeypatch, tmp_path, memory_view, ai_terminal):
    """Real orchestration/parser, controlled Docker/SQL boundary; no fake success payload."""
    from scripts import phase7s_pytest_lanes, real_auth_stack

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
            return reply(argv, json.dumps({**fixture["info"], "NCPU": 4, "MemTotal": 16 * 1024**3}))
        if tail[:2] == ["image", "inspect"]:
            image = ({"Id": ai.PG_ID, "Os": "linux", "Architecture": "amd64"} if tail[-1] == ai.PG_REF
                     else image_sample(args, component.sha256((run.private / "ai_gateway.tar").read_bytes())))
            return reply(argv, json.dumps([image]))
        if tail[:2] == ["network", "inspect"]:
            return reply(argv, json.dumps([network])) if network else reply(argv, code=1, error="Error: No such object: " + tail[-1])
        if tail[:2] == ["network", "create"]:
            assert "--internal" in tail
            assert run.owner.private is None and run.owner.network_pending
            assert run.owner.network == "cf-ai-" + run.run_id and run.owner.image_ids == {"postgres": ai.PG_ID}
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
            env_path = Path(option("--env-file"))
            assert run.owner.private is not None and run.owner.private != run.private
            assert env_path.parent == run.owner.private and env_path in run.owner.files
            assert env_path.stat().st_mode & 0o777 == 0o600
            assert run.owner.private.stat().st_mode & 0o777 == 0o700
            assert run.owner.run_id == run.run_id and run.owner.runner == run.command
            assert run.owner.deadline == run.deadline and run.owner.cleanup_mode is False
            row = copy.deepcopy(fixture["container"])
            row.update(Id=str(len(containers) + 1) * 64, Name="/" + option("--name"), Image=ai.PG_ID if postgres else args.ai_image_id)
            row["Config"].update(User=option("--user"), Labels={real_auth_stack.LABEL: run.run_id},
                                 Env=Path(option("--env-file")).read_text().splitlines())
            tmpfs = [tail[i + 1] if v == "--tmpfs" else v.partition("=")[2] for i, v in enumerate(tail) if v == "--tmpfs" or v.startswith("--tmpfs=")]
            row["HostConfig"].update(NetworkMode=run.owner.network, Memory=(768 if postgres else 384) * 1024**2,
                MemorySwap=(768 if postgres else 384) * 1024**2, NanoCpus=1000000000,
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
                assert option("--cpus") == "1" and "--pull=never" in tail
                assert "--workers" not in tail  # Payload launches the exact shipping two-worker command.
            assert not any(v.startswith("--publish") for v in tail)
            return reply(argv, row["Id"])
        if tail[0] == "start":
            row = next(row for row in containers.values() if tail[-1] in {row["Id"], row["Name"].lstrip("/")})
            if row["Image"] == ai.PG_ID:
                row["State"]["Running"] = True
                return reply(argv)
            row["State"].update(ExitCode=ai_terminal[0], OOMKilled=ai_terminal[1])
            row["RestartCount"] = ai_terminal[2]
            return reply(argv, json.dumps({"status": "failed", "error": "controlled_ai_start_failure"}), code=7)
        if tail[0] == "exec":
            if tail[-1] == "cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/memory.swap.max /sys/fs/cgroup/cpu.max":
                assert tail[1] in containers and containers[tail[1]]["Image"] == ai.PG_ID
                return reply(argv, f"{768 * 1024**2}\n0\n100000 100000")
            if "pg_isready" in tail:
                assert tail[tail.index("pg_isready") + 1:] == ["-h", "127.0.0.1", "-t", "1", "-U", "postgres", "-d", "cf_ai_" + run.run_id]
                return reply(argv)
            sql = base64.b64decode(tail[-2]).decode()
            sql_inputs.append(sql)
            if "current_database()" in sql:
                return reply(argv, json.dumps({"database": "cf_ai_" + run.run_id, "version": 150008}))
            if "json_build_object" in sql:
                return reply(argv, json.dumps(sql_sample(initial=True)))
            assert "CREATE ROLE ai_gw" in sql and (ROOT / "admin_service/ai_gateway_role.sql").read_text() in sql
            assert "CREATE TABLE" not in sql
            assert "\\getenv role_password CF_AI_PASSWORD" in sql and "role_password=" not in tail[4]
            return reply(argv)
        if tail[0] == "rm":
            del containers[tail[-1]]
            return reply(argv)
        pytest.fail("unrecognized controlled boundary operation")
    monkeypatch.setattr(phase7s_pytest_lanes, "_run_progress_captured", captured)
    monkeypatch.setattr(component.shutil, "disk_usage", lambda _: SimpleNamespace(free=8 * 1024**3))
    proc, _ = memory_view(parent_limit=ai.MEMORY_MIB * 1024**2)
    run = component.ComponentRun(ROOT, tmp_path, component.time.monotonic() + 240)
    assert isinstance(run.owner, real_auth_stack.OwnedStack) and run.owner.private is None
    report = {}
    try:
        run.prepare({})
        with pytest.raises(component.ComponentBlocked, match="^ai_runtime_terminal$"):
            ai.run_checks(run, args, ROOT, report, proc=proc)
        assert report["initial_database"] == sql_sample(initial=True)
        assert report["ai_result"]["status"] == "failed"
        terminal = {"running": False, "exit_code": ai_terminal[0], "oom_killed": ai_terminal[1], "restart_count": ai_terminal[2]}
        assert report["ai_container_terminal"] == terminal
        saved = json.loads((tmp_path / "ai-database.json").read_text())
        assert saved["ai_container_terminal"] == terminal
        assert "Config" not in saved and "Env" not in saved
        assert all(value.partition("=")[2] not in json.dumps(saved) for row in containers.values()
                   for value in row["Config"]["Env"] if value.startswith(("CF_AI_PASSWORD=", "POSTGRES_PASSWORD=")))
        assert len(sql_inputs) == 3 and "current_database()" in sql_inputs[0]
        owned_private = run.owner.private
        assert run.cleanup(discover_builds=False)["complete"]
        assert not containers and network is None and not run.private.exists() and not owned_private.exists()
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

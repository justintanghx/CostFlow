"""Bounded, new-target-only captured business rehearsal (never a release lane).

The reviewed source/input bundle and work module are mandatory. No fallback to
image source, production DSNs, an existing database, or a generic pytest run.
Importing this module does not create or start Docker resources.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.contract_fixture_engine import LocalDocker  # noqa: E402

OWNER = "contract-business-candidate-20261112-r1"
DB = "costflow-contract-business-db-20261112-r1"
CLIENT = "costflow-contract-business-client-20261112-r1"
DATABASE = "costflow_shadow"
NETWORK = "7234495f828579f5477a5fc32d27264d06162f43b715181ff0d7cb89fc16ecc0"
DB_IMAGE = "sha256:8b963ea3038c3b32182ee7f592ccde21242fa7c5fd9d1b72aa333c27f1bfc809"
CLIENT_IMAGE = "sha256:7c19d591fc56f1eed9ba000f6d6f61bbff0abbbb6123bfcbb23f1eba5815612f"
CANDIDATE = "13a41c4aebb636bbf511fd05fcf4398b6adf7c4c"
GIT = r"D:\Program Files\Git\cmd\git.exe"
MIB = 1024**2
INPUTS = {
    "capture": "inputs/capture.json",
    "masters": "inputs/masters.json",
    "manual": "inputs/manual.json",
    "subset": "inputs/subset.json",
    "payment_original": "inputs/payment-original.json",
    "payment_current": "inputs/payment-current.json",
    "allocation_expectations": "inputs/allocation-expectations.json",
    "multi_contract_case": "inputs/multi-contract-case.json",
}
INPUT_HASHES = {
    "inputs/multi-contract-case.json": "3265c44024a762381bc9c91eb19a4adf90e4409a41326add742caef458f521b0",
    "inputs/allocation-expectations.json": "1a22b5cb225636bc95158cd465a7d0f0a33690f9ddcce48794172fe095d59c26",
    "inputs/capture.json": "ae8757cd25d0a776df88bd2da82be152eb21425b8af77382d3d701ddfed363fb",
    "inputs/masters.json": "2140d3a656242c49e1aa82440d52a84450720e2a9386a3a6345ae59c408e59d9",
    "inputs/manual.json": "63b444b4e2801d09d7b225336972271275bfea2494985f3f299ff13cf41b2d16",
    "inputs/subset.json": "1f56b3828ea3818c043b2090ac3ca95489db20ec7462944b762259d0a7f1ca33",
    "inputs/payment-original.json": "893fadd0f360da80e265e4cbda296c2226b5465bb64fc99e2db5999614b8e9f3",
    "inputs/payment-current.json": "f1099acf5eb5a62cb68dfc045ddc0d877b82978216cd089aa49ad36d0f803787",
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def validate_network(item):
    if (
        item["Id"] != NETWORK
        or item["Internal"] is not True
        or item["IPAM"]["Config"] != [{"Gateway": "10.254.92.1", "Subnet": "10.254.92.0/28"}]
    ):
        raise ValueError("fixed internal network changed")


def validate_container(item, name, image, memory, cpu):
    host = item["HostConfig"]
    if (
        item["Name"] != "/" + name
        or item["Image"] != image
        or item["Config"]["Labels"].get("costflow.test.owner") != OWNER
        or host["Memory"] != memory
        or host["MemorySwap"] != memory
        or host["NanoCpus"] != cpu
        or host.get("Privileged")
        or host.get("Binds")
        or host.get("PortBindings")
        or host.get("PublishAllPorts")
        or host.get("NetworkMode") != NETWORK
        or host.get("PidMode")
        or host.get("Devices")
        or host.get("CapAdd")
    ):
        raise ValueError("owned container isolation mismatch")
    networks = list(item["NetworkSettings"]["Networks"].values())
    if len(networks) != 1 or networks[0]["NetworkID"] != NETWORK:
        raise ValueError("owned container network mismatch")
    if name == CLIENT and not host["ReadonlyRootfs"]:
        raise ValueError("client root filesystem is writable")
    if any(m.get("Type") == "bind" for m in item.get("Mounts", [])):
        raise ValueError("host mount forbidden")


def stop_retained(directory, deadline, call=subprocess.run):
    """Per-CID durable intent: an uncertain stop is observed, never replayed."""
    intents = Path(directory) / "stop-intents"
    intents.mkdir(exist_ok=True)
    docker = LocalDocker(directory)
    records = []
    for name in (CLIENT, DB):
        row = {"name": name, "confirmed": False}
        records.append(row)

        def invoke(args):
            remaining = min(8, deadline - time.monotonic())
            if remaining <= 0:
                raise TimeoutError("cleanup budget exhausted")
            return call(docker.args(*args), capture_output=True, timeout=remaining, env=docker.env)

        try:
            probe = invoke(["inspect", name])
            if probe.returncode:
                if b"no such object:" in probe.stderr.lower() and name.encode() in probe.stderr:
                    row.update(confirmed=True, absent=True)
                    continue
                raise RuntimeError("cleanup inspect failed")
            item = json.loads(probe.stdout)[0]
            if (
                item["Name"] != "/" + name
                or item["Config"]["Labels"].get("costflow.test.owner") != OWNER
            ):
                raise ValueError("cleanup owner mismatch")
            cid = item["Id"]
            row["cid"] = cid
            if item["State"]["Running"]:
                try:
                    with (intents / (sha(cid.encode()) + ".json")).open("xb") as out:
                        out.write(
                            json.dumps({"cid": cid, "owner": OWNER, "intent": "stop"}).encode()
                        )
                        out.flush()
                        os.fsync(out.fileno())
                except FileExistsError:
                    row["previous_stop_intent"] = True
                else:
                    try:
                        row["stop_exit"] = invoke(["stop", "--time", "5", cid]).returncode
                    except Exception as exc:
                        row["stop_error"] = type(exc).__name__
            probe = invoke(["inspect", cid])
            if probe.returncode:
                raise RuntimeError("cleanup readback failed")
            after = json.loads(probe.stdout)[0]
            row["state"] = after["State"]
            row["confirmed"] = (
                after["Id"] == cid and not after["State"]["Running"] and after["State"]["Pid"] == 0
            )
        except Exception as exc:
            row["error"] = type(exc).__name__
    return {"confirmed": all(x["confirmed"] for x in records), "targets": records, "deleted": False}


def validate_plan(path):
    path = Path(path).resolve()
    plan = json.loads(path.read_bytes())
    if (
        plan.get("owner") != OWNER
        or plan.get("candidate") != CANDIDATE
        or plan.get("execution_seconds") != 240
        or plan.get("cleanup_seconds") != 60
        or plan.get("entry") != "tests.contract_captured_business_work"
    ):
        raise ValueError("unreviewed business fixture scope")
    if (
        plan.get("inputs") != INPUTS
        or any(plan["bundle_files"].get(name) != digest for name, digest in INPUT_HASHES.items())
        or not {
            "tests/contract_captured_business_work.py",
            "scripts/contract_fixture_engine.py",
            "tests/test_business_api_postgres_roundtrip.py",
            "business_api/sql/091_source_contract_allocations.sql",
            "business_api/sql/092_source_contract_rebuilds.sql",
        }
        <= set(plan["source_sha256"])
    ):
        raise ValueError("captured business input binding changed")
    if plan["runner_sha256"] != sha(Path(__file__).read_bytes()):
        raise ValueError("runner changed")
    bundle = path.parent / "bundle.zip"
    if bundle.stat().st_size > 32 * MIB or sha(bundle.read_bytes()) != plan["bundle_sha256"]:
        raise ValueError("source/input bundle changed")
    # Do not silently run unrelated dirty files or image source. Every file in
    # the bundle is independently bound and the client verifies it again.
    for rel, expected in plan["source_sha256"].items():
        target = (ROOT / rel).resolve()
        if not target.is_relative_to(ROOT) or sha(target.read_bytes()) != expected:
            raise ValueError("candidate source changed")
    return plan, bundle


def client_source(manifest, host, system_id):
    """All inputs are reviewed non-secret identity fields; source arrives stdin."""
    ipaddress.ip_address(host)
    if not str(system_id).isdigit():
        raise ValueError("invalid system identifier")
    manifest_digest = sha(json.dumps(manifest, sort_keys=True).encode())
    return (
        r"""import hashlib,io,json,os,pathlib,sys,zipfile
import psycopg
header=sys.stdin.buffer.readline(1024*1024)
assert header.endswith(b'\n')
manifest=json.loads(header)
assert hashlib.sha256(json.dumps(manifest,sort_keys=True).encode()).hexdigest()==MANIFEST_DIGEST
blob=sys.stdin.buffer.read(32*1024*1024+1)
assert hashlib.sha256(blob).hexdigest()==manifest['bundle_sha256']
root=pathlib.Path('/work/candidate');root.mkdir()
with zipfile.ZipFile(io.BytesIO(blob)) as archive:
    names=archive.namelist()
    assert len(names)==len(set(names)) and set(names)==set(manifest['bundle_files'])
    for name in names:
        target=(root/name).resolve()
        assert target.is_relative_to(root) and not name.startswith('/')
        content=archive.read(name)
        assert hashlib.sha256(content).hexdigest()==manifest['bundle_files'][name]
        target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(content)
os.chdir(root);sys.path.insert(0,str(root))
host=HOST;system_id=SYSTEM_ID
base=dict(host=host,port=5432,dbname='costflow_shadow',connect_timeout=5)
with psycopg.connect(**base,user='postgres') as admin:
    admin.execute('set transaction read only')
    assert admin.execute('select current_database(),current_user,host(inet_server_addr()),inet_server_port()').fetchone()==('costflow_shadow','postgres',host,5432)
    assert admin.execute('select system_identifier::text from pg_control_system()').fetchone()[0]==system_id
    assert admin.execute("select count(*) from pg_namespace where nspname not in ('public','information_schema') and nspname not like 'pg_%'").fetchone()[0]==0
    assert admin.execute("select count(*) from pg_class c join pg_namespace n on c.relnamespace=n.oid where n.nspname='public'").fetchone()[0]==0
    admin.rollback()
with psycopg.connect(**base,user='costflow_business') as runtime:
    runtime.execute('set transaction read only')
    row=runtime.execute('select current_database(),current_user,host(inet_server_addr()),inet_server_port()').fetchone()
    assert row==('costflow_shadow','costflow_business',host,5432)
    runtime.rollback()
os.environ['COSTFLOW_TEST_POSTGRES_TARGET']='shadow'
os.environ['COSTFLOW_TEST_RETAIN_SCHEMAS']='1'
os.environ['COSTFLOW_TEST_POSTGRES_DSN']='postgresql://costflow_business@'+host+':5432/costflow_shadow?connect_timeout=5'
os.environ['COSTFLOW_TEST_POSTGRES_ADMIN_DSN']='postgresql://postgres@'+host+':5432/costflow_shadow?connect_timeout=5'
os.environ.pop('COSTFLOW_TEST_POSTGRES_SCHEMA',None)
from tests.contract_captured_business_work import run
def memory_readback():
    base=pathlib.Path('/sys/fs/cgroup')
    def pairs(name):return {k:int(v) for k,v in (line.split() for line in (base/name).read_text().splitlines())}
    stat=pairs('memory.stat')
    return {'peak_bytes':int((base/'memory.peak').read_text()),'current_bytes':int((base/'memory.current').read_text()),
        'limit_bytes':int((base/'memory.max').read_text()),'events':pairs('memory.events'),
        'stat':{k:stat.get(k) for k in ('anon','file','shmem','slab','kernel')}}
memory_before=memory_readback()
try:
    result=run(manifest)
except Exception:
    print(json.dumps({'passed':False,'memory_before':memory_before,'memory_after':memory_readback()}),flush=True)
    raise
result['memory_before']=memory_before
result['memory_after']=memory_readback()
assert result['passed'] is True and result['live_capture'] is False
import base64
artifacts={}
for name in ('selected-975-facts.json','selected-975-native-views.json'):
    value=(pathlib.Path('/work')/name).read_bytes()
    assert 0<len(value)<=4*1024*1024
    json.loads(value)
    artifacts[name]={'sha256':hashlib.sha256(value).hexdigest(),'bytes':len(value),
                     'base64':base64.b64encode(value).decode('ascii')}
result['artifacts']=artifacts
print(json.dumps(result),flush=True)
""".replace("MANIFEST_DIGEST", repr(manifest_digest))
        .replace("HOST", repr(host))
        .replace("SYSTEM_ID", repr(str(system_id)))
    )


def worker(plan_path):
    plan, bundle = validate_plan(plan_path)
    directory = Path(plan_path).resolve().parent
    docker = LocalDocker(directory)
    deadline = time.monotonic() + 240

    def command(args, data=None):
        remaining = min(15, deadline - time.monotonic())
        if remaining <= 0:
            raise TimeoutError("business fixture execution deadline")
        result = subprocess.run(
            docker.args(*args), input=data, capture_output=True, timeout=remaining, env=docker.env
        )
        if result.returncode:
            raise RuntimeError("fixed Docker command failed")
        return result.stdout

    def inspect(cid):
        return json.loads(command(["inspect", cid]))[0]

    validate_network(json.loads(command(["network", "inspect", NETWORK]))[0])
    for image in (DB_IMAGE, CLIENT_IMAGE):
        if json.loads(command(["image", "inspect", image]))[0]["Id"] != image:
            raise ValueError("image identity changed")
    names = command(["ps", "-a", "--format", "{{.Names}}"]).decode().splitlines()
    if set(names) & {DB, CLIENT}:
        raise ValueError("fixture names already exist")
    db = (
        command(
            [
                "create",
                "--pull",
                "never",
                "--name",
                DB,
                "--network",
                NETWORK,
                "--label",
                "costflow.test.owner=" + OWNER,
                "--memory",
                "512m",
                "--memory-swap",
                "512m",
                "--cpus",
                "1",
                "--pids-limit",
                "128",
                "-e",
                "POSTGRES_HOST_AUTH_METHOD=trust",
                "-e",
                "POSTGRES_DB=" + DATABASE,
                DB_IMAGE,
                "postgres",
                "-c",
                "shared_buffers=64MB",
                "-c",
                "max_connections=12",
                "-c",
                "max_worker_processes=0",
            ]
        )
        .decode()
        .strip()
    )
    command(["start", db])
    while True:
        check = subprocess.run(
            docker.args("exec", db, "pg_isready", "-U", "postgres"),
            env=docker.env,
            capture_output=True,
            timeout=max(0.1, min(5, deadline - time.monotonic())),
        )
        if check.returncode == 0:
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("new database readiness deadline")
        time.sleep(0.2)
    actual = inspect(db)
    validate_container(actual, DB, DB_IMAGE, 512 * MIB, 10**9)
    host = next(iter(actual["NetworkSettings"]["Networks"].values()))["IPAddress"]
    if ipaddress.ip_address(host) not in ipaddress.ip_network("10.254.92.0/28"):
        raise ValueError("database address not in approved network")
    identity_sql = b"begin read only;select system_identifier from pg_control_system();rollback;"
    system_id = (
        command(
            [
                "exec",
                "-i",
                db,
                "psql",
                "-XqAt",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                "postgres",
                "-d",
                DATABASE,
            ],
            identity_sql,
        )
        .decode()
        .strip()
    )
    if not system_id.isdigit():
        raise ValueError("system identifier readback malformed")
    (directory / "target.json").write_text(
        json.dumps(
            dict(
                cid=db,
                system_identifier=system_id,
                address=host,
                network=NETWORK,
                image=DB_IMAGE,
                owner=OWNER,
            )
        ),
        encoding="utf-8",
    )
    # Only four synthetic baseline roles in this freshly created empty cluster.
    command(
        [
            "exec",
            "-i",
            db,
            "psql",
            "-XqAt",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "postgres",
            "-d",
            DATABASE,
        ],
        b"create role anon;create role authenticated;create role service_role;create role costflow_business login;",
    )
    source = client_source(plan, host, system_id)
    client = (
        command(
            [
                "create",
                "-i",
                "--pull",
                "never",
                "--name",
                CLIENT,
                "--network",
                NETWORK,
                "--label",
                "costflow.test.owner=" + OWNER,
                "--memory",
                "512m",
                "--memory-swap",
                "512m",
                "--cpus",
                ".5",
                "--pids-limit",
                "64",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--tmpfs",
                "/work:rw,nosuid,nodev,size=100m",
                "--tmpfs",
                "/tmp:rw,nosuid,nodev,size=32m",
                "-e",
                "PYTHONDONTWRITEBYTECODE=1",
                CLIENT_IMAGE,
                "python",
                "-B",
                "-c",
                source,
            ]
        )
        .decode()
        .strip()
    )
    validate_container(inspect(client), CLIENT, CLIENT_IMAGE, 512 * MIB, 500000000)
    payload = json.dumps(plan, sort_keys=True).encode() + b"\n" + bundle.read_bytes()
    result = subprocess.run(
        docker.args("start", "-ai", client),
        input=payload,
        capture_output=True,
        timeout=max(0.1, deadline - time.monotonic()),
        env=docker.env,
    )
    (directory / "client.stdout").write_bytes(result.stdout)
    (directory / "client.stderr").write_bytes(result.stderr)
    if result.returncode:
        raise RuntimeError("business fixture client failed")
    if len(result.stdout) > 12 * MIB:
        raise ValueError("business evidence envelope exceeds bound")
    report = json.loads(result.stdout)
    export_artifacts(report, directory)
    if report.get("passed") is not True or report.get("live_capture") is not False:
        raise ValueError("business terminal readback absent")


def export_artifacts(report, directory):
    """Persist exact bounded native evidence emitted before tmpfs disappears."""
    import base64

    artifacts = report.get("artifacts", {})
    names = {"selected-975-facts.json", "selected-975-native-views.json"}
    if set(artifacts) != names:
        raise ValueError("native evidence missing or unexpected")
    receipts = {}
    for name in sorted(names):
        item = artifacts[name]
        if not isinstance(item.get("base64"), str) or len(item["base64"]) > 6 * MIB:
            raise ValueError("native evidence encoding exceeds bound")
        raw = base64.b64decode(item["base64"], validate=True)
        if (
            not 0 < len(raw) <= 4 * MIB
            or len(raw) != item.get("bytes")
            or hashlib.sha256(raw).hexdigest() != item.get("sha256")
        ):
            raise ValueError("native evidence identity mismatch")
        json.loads(raw)
        with (directory / name).open("xb") as output:
            output.write(raw)
        if hashlib.sha256((directory / name).read_bytes()).hexdigest() != item["sha256"]:
            raise ValueError("native evidence disk mismatch")
        receipts[name] = {"sha256": item["sha256"], "bytes": len(raw)}
    (directory / "native-artifact-receipt.json").write_text(
        json.dumps(receipts, indent=2), encoding="utf-8"
    )
    return receipts


def available_memory_bytes():
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [
            ("length", ctypes.c_ulong),
            ("load", ctypes.c_ulong),
            ("total_phys", ctypes.c_ulonglong),
            ("avail_phys", ctypes.c_ulonglong),
            ("total_page", ctypes.c_ulonglong),
            ("avail_page", ctypes.c_ulonglong),
            ("total_virtual", ctypes.c_ulonglong),
            ("avail_virtual", ctypes.c_ulonglong),
            ("avail_extended", ctypes.c_ulonglong),
        ]

    status = Status()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise RuntimeError("fresh memory read failed")
    return status.avail_phys


def run(plan_path):
    """240s worker hard bound + 60s exact owned cleanup, including timeout."""
    validate_plan(plan_path)
    if available_memory_bytes() < (512 + 512 + 128 + 1024) * MIB:
        raise RuntimeError("insufficient fresh RAM for fixed DB/client plus host and reserve")
    directory = Path(plan_path).resolve().parent
    (directory / "execution.lock").open("xb").close()
    docker = LocalDocker(directory)
    before_engine = docker.engine(time.monotonic() + 20)
    if (
        subprocess.check_output([GIT, "rev-parse", "HEAD"], cwd=ROOT, timeout=5).decode().strip()
        != CANDIDATE
    ):
        raise ValueError("candidate commit changed")
    probe = subprocess.run(
        docker.args("ps", "-a", "--format", "{{.Names}}"),
        capture_output=True,
        timeout=5,
        env=docker.env,
    )
    if probe.returncode or set(probe.stdout.decode().splitlines()) & {DB, CLIENT}:
        raise ValueError("new names unavailable; no cleanup of existing objects")
    deadline = time.monotonic() + 300
    process = None
    report = {
        "passed": False,
        "production_write": False,
        "scope": "isolated custom schema; not public qualification",
        "before_engine": before_engine,
    }
    try:
        with (
            (directory / "worker.stdout").open("xb") as out,
            (directory / "worker.stderr").open("xb") as err,
        ):
            process = subprocess.Popen(
                [sys.executable, "-B", str(Path(__file__).resolve()), "worker", str(plan_path)],
                cwd=ROOT,
                stdout=out,
                stderr=err,
            )
            report["pid"] = process.pid
            try:
                report["exit"] = process.wait(timeout=240)
            except subprocess.TimeoutExpired:
                report["timed_out"] = True
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    capture_output=True,
                    timeout=5,
                )
                process.wait(timeout=3)
    except Exception as exc:
        report["error"] = type(exc).__name__
    finally:
        report["cleanup"] = stop_retained(directory, deadline)
        try:
            report["after_engine"] = docker.engine(deadline)
        except Exception as exc:
            report["engine_error"] = type(exc).__name__
        report["worker_gone"] = process is None or process.poll() is not None
        report["passed"] = (
            report.get("exit") == 0
            and report["worker_gone"]
            and report["cleanup"]["confirmed"]
            and all(
                not row.get("state", {}).get("OOMKilled", False)
                for row in report["cleanup"]["targets"]
            )
            and time.monotonic() <= deadline
            and report.get("after_engine", {}).get("id") == before_engine["id"]
        )
        (directory / "result.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("worker", "run"):
        raise SystemExit("explicit reviewed plan required")
    if sys.argv[1] == "worker":
        worker(sys.argv[2])
    elif not run(sys.argv[2])["passed"]:
        raise SystemExit(1)

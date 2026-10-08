"""Bounded official-native GoTrue/PostgREST + shipping CostFlow session check.

No acquisition, Kong/container qualification, production or paid resources.
Requires exact clean source, verified local artifacts, and the cached synthetic PG.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import ipaddress
import json
import os
import re
import resource
import secrets
import signal
import socket
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from urllib.parse import quote

import httpx
import psutil
import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import native_auth_artifacts as extraction  # noqa: E402
from scripts import real_auth_stack as retained  # noqa: E402

require = retained.require
AUTH_SHA = "1771cbeb74f247b614b8aba0f1a5dfb603cfe0877e42c0af806868921954272c"
REST_SHA = "3b452073d38d5cb9ffb1cace1ef261afe4fa443a447d74062baf041474a1ec02"
PG_IMAGE = "registry-1.docker.io/library/postgres@" + retained.PG_DIGEST
ARTIFACTS = {
    "gotrue": {"tag": "v2.189.0", "source_commit": "4fa66ba71d8c55b5c95cd5635766ed8bbae6d96a",
        "url": "https://github.com/supabase/auth/releases/download/v2.189.0/auth-v2.189.0-x86.tar.gz",
        "archive_sha256": "5d077774a7e0614d39d17e67b31dc4e39895af9b20fd42a282c97b8f4d4b1db4",
        "binary_sha256": AUTH_SHA},
    "postgrest": {"tag": "v14.12", "source_commit": "6200fbad58b99568c5124657ff43d4f6774c79fe",
        "url": "https://github.com/PostgREST/postgrest/releases/download/v14.12/postgrest-v14.12-linux-static-x86-64.tar.xz",
        "archive_sha256": "086e1ce85b597cd69d8e0ed0969abdecb4bc63572eaa63b162c6cfda993c0487",
        "binary_sha256": REST_SHA},
}
SCHEMAS = ("admin_service/schema.sql", "business_api/sql/015_auth_security_state.sql",
           "business_api/sql/032_runtime_role_acl_closure.sql")

# A real bounded HTTP forwarder, not a provider double or Kong acceptance.
ROUTER_CHILD = r'''
import hmac,os,resource,signal,socket
signal.pthread_sigmask(signal.SIG_SETMASK,set())
resource.setrlimit(resource.RLIMIT_CPU,(90,90))
resource.setrlimit(resource.RLIMIT_AS,(2*1024**3,2*1024**3))
resource.setrlimit(resource.RLIMIT_NOFILE,(256,256))
os.sched_setaffinity(0,{min(os.sched_getaffinity(0))})
from contextlib import asynccontextmanager
import httpx,uvicorn
from fastapi import FastAPI,Request,Response
@asynccontextmanager
async def lifespan(app):
    async with httpx.AsyncClient(trust_env=False,timeout=5,follow_redirects=False,
            limits=httpx.Limits(max_connections=8,max_keepalive_connections=2)) as client:
        app.state.client=client
        yield
app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
@app.get('/health')
async def health(): return {'native_router':True}
@app.api_route('/{route:path}',methods=['GET','POST','PATCH','DELETE'])
async def forward(route:str,request:Request):
    key=request.headers.get('apikey','')
    if not any(hmac.compare_digest(key,os.environ[name]) for name in ('ANON_KEY','SERVICE_KEY')):
        return Response(status_code=401)
    if route.startswith('auth/v1/'):
        base=os.environ['AUTH_URL']; path=route[len('auth/v1/'):]
    elif route.startswith('rest/v1/'):
        base=os.environ['REST_URL']; path=route[len('rest/v1/'):]
    else: return Response(status_code=404)
    if '..' in path.split('/') or '\\' in path: return Response(status_code=400)
    body=bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body)>65536: return Response(status_code=413)
    headers={k:v for k,v in request.headers.items() if k.lower() in
        {'authorization','apikey','content-type','prefer','accept','range'}}
    query=request.scope['query_string'].decode('ascii')
    try:
        rsp=await app.state.client.request(request.method,base+'/'+path+('?' + query if query else ''),
            content=bytes(body),headers=headers)
    except httpx.HTTPError: return Response(status_code=502)
    return Response(content=rsp.content,status_code=rsp.status_code,
        headers={k:v for k,v in rsp.headers.items() if k.lower() in
            {'content-type','content-range','preference-applied','www-authenticate'}})
uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',access_log=False,log_level='critical',
    limit_concurrency=8,timeout_keep_alive=1,timeout_graceful_shutdown=3)).run(
        sockets=[socket.socket(fileno=int(os.environ['COSTFLOW_AUTH_FD']))])
'''


def artifact(binary, expected, command, version):
    require(binary.is_file() and not binary.is_symlink(), "artifact:regular_file")
    require(hashlib.sha256(binary.read_bytes()).hexdigest() == expected, "artifact:binary_hash")
    result = subprocess.run([str(binary), *command], env=retained.clean_env(),
                            capture_output=True, timeout=5)
    require(result.returncode == 0 and result.stdout.decode().strip() == version,
            "artifact:binary_version")


def auth_migrations(auth_dir, archive_path):
    extraction.verify_archive(archive_path, "gotrue")
    with tarfile.open(archive_path) as archive:
        rows = [row for row in extraction.members(archive, "gotrue") if row.name.startswith("migrations/")]
        require({str(p.relative_to(auth_dir)) for p in (auth_dir / "migrations").glob("*.sql")}
                == {row.name for row in rows}, "artifact:migration_files")
        hashes = {}
        for row in rows:
            path = auth_dir / row.name
            expected = hashlib.sha256(archive.extractfile(row).read()).hexdigest()
            require(not path.is_symlink() and hashlib.sha256(path.read_bytes()).hexdigest() == expected,
                    "artifact:migration_hash")
            hashes[row.name] = expected
    return hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


def native_limits():
    signal.pthread_sigmask(signal.SIG_SETMASK, set())
    resource.setrlimit(resource.RLIMIT_CPU, (90, 90))
    resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
    os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})


def start_binary(stack, name, command, env, *, cwd):
    # Native binaries don't accept prebound sockets. Verify PID ownership and
    # sole loopback listener before any synthetic user or session request.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = retained.clean_env() | env | {"COSTFLOW_AUTH_RUN_ID": stack.run_id}
    env["GOTRUE_API_PORT" if name == "gotrue" else "PGRST_SERVER_PORT"] = str(port)
    if name == "gotrue":
        env["API_EXTERNAL_URL"] = f"http://127.0.0.1:{port}"
        env["GOTRUE_SITE_URL"] = env["API_EXTERNAL_URL"]
    stack.ports.append((name, port))
    stack.on_change()
    with retained.deferred_signals():
        process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            preexec_fn=native_limits)
        stack.processes.append((process, None))
        stack.process_ports[process.pid] = port
        stack.processes[-1] = (process, psutil.Process(process.pid).create_time())
        stack.on_change()
    return process, port


def start_router(stack, auth, rest, anon, service):
    sock = socket.socket()
    stack.sockets.append(sock)
    sock.bind(("127.0.0.1", 0))
    sock.listen(16)
    port = sock.getsockname()[1]
    stack.ports.append(("native-router", port))
    stack.on_change()
    env = retained.clean_env() | {"COSTFLOW_AUTH_RUN_ID": stack.run_id,
        "COSTFLOW_AUTH_FD": str(sock.fileno()), "AUTH_URL": auth, "REST_URL": rest,
        "ANON_KEY": anon, "SERVICE_KEY": service}
    with retained.deferred_signals():
        process = subprocess.Popen([sys.executable, "-B", "-c", ROUTER_CHILD], cwd=ROOT,
            env=env, pass_fds=(sock.fileno(),), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        stack.processes.append((process, None))
        stack.process_ports[process.pid] = port
        stack.processes[-1] = (process, psutil.Process(process.pid).create_time())
        stack.on_change()
    return port


def owned_pg_ip(stack):
    owned = stack.inspect("container", stack.containers[-1][0])
    stack.require_container(owned, "postgres")
    network = stack.inspect("network", stack.network)
    require(network["Internal"] is True and network["Driver"] == "bridge"
            and network["Labels"][retained.LABEL] == stack.run_id
            and re.fullmatch(r"[0-9a-f]{64}", network["Id"]) is not None
            and re.fullmatch(r"[0-9a-f]{64}", owned["Id"]) is not None
            and set(network["Containers"]) == {owned["Id"]}, "postgres:owned_internal_endpoint")
    attachment = owned["NetworkSettings"]["Networks"][stack.network]
    endpoint = network["Containers"][owned["Id"]]
    address = ipaddress.ip_address(attachment["IPAddress"])
    subnets = [ipaddress.ip_network(row["Subnet"]) for row in network["IPAM"]["Config"]
               if row.get("Subnet") and ipaddress.ip_network(row["Subnet"]).version == 4]
    require(attachment["NetworkID"] == network["Id"] and address.version == 4
            and address.is_private and not address.is_loopback and len(subnets) == 1
            and address in subnets[0] and address not in (subnets[0].network_address, subnets[0].broadcast_address)
            and str(address) not in {row.get("Gateway") for row in network["IPAM"]["Config"]}
            and endpoint["EndpointID"] == attachment["EndpointID"]
            and endpoint["IPv4Address"] == f"{address}/{attachment['IPPrefixLen']}"
            and not owned["HostConfig"].get("PortBindings")
            and not any(owned["NetworkSettings"].get("Ports", {}).values()), "postgres:private_ipam_no_publication")
    return str(address)


def private_dsn(ip, role, password, *, port=5432):
    return f"postgresql://{role}:{quote(password, safe='')}@{ip}:{port}/costflow_shadow?connect_timeout=3&hostaddr={ip}"


def initialize(admin, passwords):
    with psycopg.connect(admin) as db:
        require(db.execute("select current_database(),current_user,current_setting('server_version_num')").fetchone()
                == ("costflow_shadow", "postgres", "150008"), "postgres:server_identity")
        require(db.execute("select count(*) from pg_tables where schemaname in ('public','auth')").fetchone()
                == (0,), "postgres:not_fresh")
        for role in ("costflow_business", "supabase_auth_admin", "authenticator"):
            db.execute(sql.SQL("create role {} login nosuperuser nocreatedb nocreaterole noreplication nobypassrls password {}").format(sql.Identifier(role), sql.Literal(passwords[role])))
        db.execute("alter role authenticator noinherit")
        for role in ("anon", "authenticated", "service_role"):
            db.execute(sql.SQL("create role {} nologin nosuperuser nocreatedb nocreaterole noreplication nobypassrls").format(sql.Identifier(role)))
        db.execute("create schema auth authorization supabase_auth_admin")
        db.execute("alter role supabase_auth_admin set search_path=auth,public")
        db.execute("create extension pgcrypto")
        for path in SCHEMAS:
            db.execute((ROOT / path).read_text())
        db.execute("grant anon,authenticated,service_role to authenticator")
        db.execute("grant usage on schema public to authenticator,anon,authenticated,costflow_business")
        db.execute("create policy native_service_sessions on public.cloud_sessions for all to service_role using (true) with check (true)")
        require(db.execute("select count(*) from cloud_sessions").fetchone() == (0,), "postgres:empty_sessions")


def verify_listeners(stack):
    for process, created in stack.processes:
        require(process.poll() is None, "native:process_exited")
        identity = psutil.Process(process.pid)
        require(identity.create_time() == created and identity.cmdline() == process.args
                and identity.environ().get("COSTFLOW_AUTH_RUN_ID") == stack.run_id, "native:process_identity")
        listeners = [row.laddr for row in identity.net_connections(kind="inet") if row.status == "LISTEN"]
        require(bool(listeners) and all(row.ip == "127.0.0.1" and row.port == stack.process_ports[process.pid]
                for row in listeners), "native:owned_loopback_listener")


async def exercise(stack, auth_dir, rest_binary, receipt):
    stack.set_stage("cached_postgres_identity")
    image = stack.inspect("image", PG_IMAGE)
    require(image["Id"] == retained.PG_ID and image["Os"] == "linux"
            and image["Architecture"] == "amd64" and PG_IMAGE in image["RepoDigests"], "postgres:cached_image")
    stack.create_network()
    passwords = {role: secrets.token_hex(32) for role in
                 ("postgres", "supabase_auth_admin", "authenticator", "costflow_business")}
    secret = secrets.token_hex(32)
    anon, service = retained.jwt(secret, "anon"), retained.jwt(secret, "service_role")
    stack.set_stage("owned_postgres_starting")
    stack.create("postgres", PG_IMAGE, {"POSTGRES_USER": "postgres", "POSTGRES_PASSWORD": passwords["postgres"],
        "POSTGRES_DB": "costflow_shadow", "POSTGRES_HOST_AUTH_METHOD": "scram-sha-256"})
    ip = owned_pg_ip(stack)
    admin_dsn = private_dsn(ip, "postgres", passwords["postgres"])
    for _ in range(80):
        try:
            with psycopg.connect(admin_dsn):
                break
        except psycopg.OperationalError:
            await asyncio.sleep(0.25)
    else:
        raise retained.contract.RehearsalBlocked("postgres:readiness_timeout")
    await exercise_database(stack, auth_dir, rest_binary, receipt, admin_dsn,
                            passwords, secret, anon, service, ip)


async def exercise_database(stack, auth_dir, rest_binary, receipt, admin_dsn,
                            passwords, secret, anon, service, ip, *, port=5432,
                            verify_database=lambda: None, on_initialized=lambda: None):
    """Shared real provider/shipping checks after an owned database is ready."""
    verify_database()
    stack.set_stage("shipping_auth_schema_initialization")
    initialize(admin_dsn, passwords)
    on_initialized()
    receipt["schema_sha256"] = {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in SCHEMAS}
    stack.set_stage("native_provider_starting")
    auth_process, auth_port = start_binary(stack, "gotrue", [str(auth_dir / "auth")], {
        "GOMAXPROCS": "1", "GOMEMLIMIT": "128MiB", "GOTRUE_API_HOST": "127.0.0.1",
        "API_EXTERNAL_URL": "http://127.0.0.1", "GOTRUE_SITE_URL": "http://127.0.0.1",
        "GOTRUE_DB_DRIVER": "postgres", "GOTRUE_DB_NAMESPACE": "auth",
        # pgx does not consume libpq's hostaddr keyword. The numeric destination
        # has already been bound to the sole exact owned network endpoint.
        "GOTRUE_DB_DATABASE_URL": private_dsn(ip, "supabase_auth_admin", passwords["supabase_auth_admin"], port=port).split("?")[0],
        "GOTRUE_DB_MAX_POOL_SIZE": "2", "GOTRUE_DB_MAX_IDLE_POOL_SIZE": "1",
        "GOTRUE_JWT_SECRET": secret, "GOTRUE_JWT_ADMIN_ROLES": "service_role",
        "GOTRUE_JWT_AUD": "authenticated", "GOTRUE_JWT_DEFAULT_GROUP_NAME": "authenticated",
        "GOTRUE_JWT_EXP": "900", "GOTRUE_DISABLE_SIGNUP": "true",
        "GOTRUE_EXTERNAL_EMAIL_ENABLED": "true", "GOTRUE_MAILER_AUTOCONFIRM": "true",
        "GOTRUE_LOG_LEVEL": "error", "GOTRUE_TRACING_ENABLED": "false", "GOTRUE_METRICS_ENABLED": "false"}, cwd=auth_dir)
    rest_process, rest_port = start_binary(stack, "postgrest", [str(rest_binary), "+RTS", "-N1", "-M128m", "-RTS"], {
        "PGRST_DB_URI": private_dsn(ip, "authenticator", passwords["authenticator"], port=port),
        "PGRST_DB_SCHEMAS": "public", "PGRST_DB_ANON_ROLE": "anon", "PGRST_JWT_SECRET": secret,
        "PGRST_DB_POOL": "2", "PGRST_SERVER_HOST": "127.0.0.1", "PGRST_LOG_LEVEL": "crit"}, cwd=ROOT)
    auth_url, rest_url = f"http://127.0.0.1:{auth_port}", f"http://127.0.0.1:{rest_port}"
    for base, path, proc in ((auth_url, "/health", auth_process), (rest_url, "/cloud_sessions", rest_process)):
        async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=3) as client:
            for _ in range(100):
                require(proc.poll() is None, "provider:process_exited")
                try:
                    rsp = await client.get(path, headers={"Authorization": "Bearer " + service})
                    if rsp.status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.2)
            else:
                raise retained.contract.RehearsalBlocked("provider:readiness_timeout")
    verify_listeners(stack)
    verify_database()
    with psycopg.connect(admin_dsn) as db:
        require(db.execute("select count(*) from auth.schema_migrations").fetchone() == (69,), "gotrue:migrations")
    receipt["gotrue_migration_count"] = 69
    gateway_port = start_router(stack, auth_url, rest_url, anon, service)
    gateway = f"http://127.0.0.1:{gateway_port}"
    common = {"SUPABASE_URL": gateway, "INTERNAL_EMAIL_DOMAIN": "costflow.local"}
    business_port = stack.start_native("business", common | {"SUPABASE_ANON_KEY": anon,
        "BUSINESS_DB_DSN": private_dsn(ip, "costflow_business", passwords["costflow_business"], port=port),
        "BUSINESS_API_ENVIRONMENT": "development", "BUSINESS_API_ACTIVE_SESSION_ENFORCEMENT_ENABLED": "true",
        "BUSINESS_API_POSTGRES_ASYNC_POOL_MAX_SIZE": "2", "BUSINESS_API_POSTGRES_READ_POOL_MAX_SIZE": "2"})
    admin_port = stack.start_native("admin", common | {"SERVICE_ROLE_KEY": service})
    async with httpx.AsyncClient(base_url=gateway, trust_env=False, timeout=5) as gateway_client, \
            httpx.AsyncClient(base_url=f"http://127.0.0.1:{business_port}", trust_env=False, timeout=5) as business, \
            httpx.AsyncClient(base_url=f"http://127.0.0.1:{admin_port}", trust_env=False, timeout=5) as admin:
        await retained.wait_http(gateway_client, "/health")
        require((await retained.wait_http(business, "/health")).json().get("configured") is True, "business:not_configured")
        require((await retained.wait_http(admin, "/health")).json().get("configured") is True, "admin:not_configured")
        verify_listeners(stack)
        for key in (None, "invalid-synthetic-key"):
            rsp = await gateway_client.get("/auth/v1/health", headers={} if key is None else {"apikey": key})
            require(rsp.status_code == 401, "native_router:key_rejection")

        async def read_session(uid, sid):
            with psycopg.connect(admin_dsn) as db:
                db.execute("set transaction read only")
                row = db.execute("select user_id::text,revoked_at is not null from public.cloud_sessions where user_id=%s and session_id=%s", (uid, sid)).fetchone()
            return None if row is None else {"user_id": row[0], "revoked": row[1]}

        stack.set_stage("postgrest_heartbeat_component")
        verify_database()
        component_identity = retained.contract.SyntheticIdentity()
        service_headers = {"apikey": service, "Authorization": "Bearer " + service}
        created = await gateway_client.post("/auth/v1/admin/users", headers=service_headers,
            json={"email": component_identity.email, "password": component_identity.password,
                  "email_confirm": True, "user_metadata": {"username": component_identity.username}})
        require(created.status_code == 200, "postgrest_component:user_creation")
        uid = created.json()["id"]
        login = await gateway_client.post("/auth/v1/token?grant_type=password", headers={"apikey": anon},
            json={"email": component_identity.email, "password": component_identity.password})
        require(login.status_code == 200 and login.json()["user"]["id"] == uid,
                "postgrest_component:provider_login")
        bearer = {"apikey": anon, "Authorization": "Bearer " + login.json()["access_token"]}
        heartbeat = await admin.post("/sessions/heartbeat", headers=bearer,
            json={"session_id": component_identity.session_id, "device_name": "native-component"})
        require(heartbeat.status_code == 200 and heartbeat.json().get("active") is True
                and heartbeat.json().get("user_id") == uid, "postgrest_component:shipping_heartbeat")
        params = {"select": "session_id,user_id,revoked_at", "session_id": "eq." + component_identity.session_id,
                  "user_id": "eq." + uid}
        row = await gateway_client.get("/rest/v1/cloud_sessions", headers=service_headers, params=params)
        require(row.status_code == 200 and row.json() == [{"session_id": component_identity.session_id,
                "user_id": uid, "revoked_at": None}], "postgrest_component:rest_readback")
        require(await read_session(uid, component_identity.session_id) == {"user_id": uid, "revoked": False},
                "postgrest_component:sql_readback")
        for denied in ({"Authorization": "Bearer invalid"}, {"Authorization": "Bearer " + anon},
                       {"Authorization": bearer["Authorization"]}):
            async with httpx.AsyncClient(base_url=rest_url, trust_env=False, timeout=5) as direct_rest:
                response = await direct_rest.get("/cloud_sessions", headers=denied, params=params)
                require(response.status_code in {401, 403}, "postgrest_component:unauthorized_read_denied")
        deleted = await gateway_client.delete("/rest/v1/cloud_sessions", headers=service_headers,
            params={"session_id": "eq." + component_identity.session_id, "user_id": "eq." + uid})
        require(deleted.status_code == 204 and await read_session(uid, component_identity.session_id) is None,
                "postgrest_component:owned_session_removed")
        receipt["postgrest_component_checks"] = ["real_provider_user_and_login", "shipping_admin_heartbeat",
            "real_postgrest_session_readback", "independent_readonly_sql_readback",
            "malformed_jwt_anon_authenticated_read_denied", "owned_component_session_removed"]
        stack.set_stage("shipping_real_auth_session_protocol")
        verify_database()
        receipt["protocol"] = await retained.contract.protocol(gateway_client, anon_key=anon, service_key=service,
            identity=retained.contract.SyntheticIdentity(), read_session=read_session,
            business_client=business, admin_client=admin,
            invalid_token_contract="native_gotrue_403_bad_jwt")
        verify_database()
        with psycopg.connect(admin_dsn) as db:
            db.execute("set transaction read only")
            flags = db.execute("select rolname,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls from pg_roles where rolname in ('supabase_auth_admin','authenticator','costflow_business','service_role','anon','authenticated') order by rolname").fetchall()
            require(len(flags) == 6 and all(not any(row[1:]) for row in flags), "postgres:least_privilege_readback")
        receipt["role_flags"] = [list(row) for row in flags]
        receipt["native_processes_verified"] = 5


def execute(args):
    source = retained.verify_source({"approved_runtime_source": {"commit": args.source_commit, "tree": args.source_tree}})
    auth_dir, rest_binary = args.auth_dir.resolve(), args.postgrest.resolve()
    artifact(auth_dir / "auth", AUTH_SHA, ["version"], "v2.189.0")
    artifact(rest_binary, REST_SHA, ["--version"], "PostgREST 14.12")
    extraction.verify_archive(args.postgrest_archive, "postgrest")
    migration_sha = auth_migrations(auth_dir, args.auth_archive)
    output = args.output.resolve()
    require(output != ROOT and ROOT not in output.parents, "evidence:outside_repository")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    stack = retained.OwnedStack({"postgres": retained.PG_ID})
    receipt = {"schema": "costflow.native_auth_integration.v1", "mode": "official-native-artifacts",
        "source": source, "harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "extraction_verifier_sha256": hashlib.sha256((ROOT / "scripts/native_auth_artifacts.py").read_bytes()).hexdigest(),
        "artifacts": ARTIFACTS, "migration_manifest_sha256": migration_sha,
        "postgres_image": PG_IMAGE, "postgres_image_id": retained.PG_ID, "run_id": stack.run_id,
        "status": "running", "exact_container_gate_qualified": False, "full_auth_stack_accepted": False,
        "production_parity": False, "kong_qualified": False, "local_source_build": False,
        "incremental_spending_usd": 0, "resource_limits": {"wall_seconds": 300,
            "provider_router_cpu_seconds_each": 90, "provider_router_address_space_mib_each": 2048,
            "shipping_api_cpu_seconds_each": 120, "shipping_api_address_space_mib_each": 1024,
            "provider_pool_each": 2, "postgrest_heap_mib": 128,
            "postgres_memory_mib": 768, "postgres_tmpfs_mib": 512},
        "database_transport": "exact owned internal bridge IPv4; no published PG ports"}
    def journal():
        (output / "result.json").write_text(json.dumps(receipt, indent=2) + "\n")
        temporary = output / "owned-resources.next.json"
        temporary.write_text(json.dumps(stack.snapshot(), indent=2) + "\n")
        temporary.replace(output / "owned-resources.json")
    stack.on_change = journal
    journal()
    start = time.monotonic()
    try:
        with retained.bounded_signals():
            try:
                asyncio.run(exercise(stack, auth_dir, rest_binary, receipt))
                receipt["status"] = "native_integration_passed"
            finally:
                private_files = tuple(stack.files)
                private_directory = stack.private
                receipt["cleanup"] = stack.cleanup()
                receipt["cleanup"]["temporary_configuration"] = {
                    "files": [{"path": str(path), "absent": not path.exists()} for path in private_files],
                    "directory": None if private_directory is None else {"path": str(private_directory), "absent": not private_directory.exists()}}
                if any(path.exists() for path in private_files) or (private_directory is not None and private_directory.exists()):
                    receipt["cleanup"]["complete"] = False
                    receipt["cleanup"]["errors"].append("temporary_configuration_remains")
    except BaseException as error:
        receipt["status"] = "failed"
        receipt["error_code"] = str(error) if isinstance(error, retained.contract.RehearsalBlocked) else "native:execution_failed"
    receipt["last_stage"] = stack.stage
    receipt["seconds"] = round(time.monotonic() - start, 2)
    if not receipt.get("cleanup", {}).get("complete"):
        receipt["status"] = "cleanup_incomplete"
    journal()
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-commit", required=True)
    parser.add_argument("--source-tree", required=True)
    parser.add_argument("--auth-dir", type=Path, required=True)
    parser.add_argument("--auth-archive", type=Path, required=True)
    parser.add_argument("--postgrest-archive", type=Path, required=True)
    parser.add_argument("--postgrest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = execute(args)
        print(json.dumps(result, indent=2))
        return 0 if result["status"] == "native_integration_passed" else 2
    except Exception:
        print(json.dumps({"status": "blocked", "error_code": "native:preflight_failed"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

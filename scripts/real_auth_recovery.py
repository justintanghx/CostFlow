"""Opt-in synthetic database restore and real session readback over loopback TLS.

Reuses the approved four-container owner, shipping protocol, retained migration
snapshot and TLS fixture settings. No production restore or fresh-cluster claim.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import socket
import ssl
import subprocess
from urllib.parse import parse_qsl, urlsplit

import httpx

from scripts import real_auth_stack as runtime

SOURCE_DB = "costflow_shadow"
RESTORED_DB = "costflow_recovered"
RETAINED_DB = "costflow_before_restore"
MAX_DUMP_BYTES = 24 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024


def database_snapshot(connection):
    """Compare complete synthetic auth/public rows privately; export no row hashes."""
    from psycopg import sql

    from scripts.phase9_migration_rollback_reapply import FULL_LEDGER_SQL, _capture_state

    connection.execute("set transaction isolation level repeatable read read only")
    connection.execute("set local statement_timeout='15s'")
    tables = connection.execute("""select n.nspname,c.relname,r.rolname,c.relacl::text,
        c.relrowsecurity,c.relforcerowsecurity from pg_class c
        join pg_namespace n on n.oid=c.relnamespace join pg_roles r on r.oid=c.relowner
        where n.nspname in ('public','auth') and c.relkind in ('r','p') order by 1,2""").fetchall()
    runtime.require(0 < len(tables) <= 256, "recovery:table_inventory_limit")
    rows, total = [], 0
    for schema, name, *_ in tables:
        values = connection.execute(sql.SQL("select to_jsonb(t)::text from {} as t order by to_jsonb(t)::text limit 2001").format(
            sql.Identifier(schema, name))).fetchall()
        runtime.require(len(values) <= 2000, "recovery:synthetic_row_limit")
        raw = json.dumps(values, separators=(",", ":")).encode()
        total += len(raw)
        runtime.require(total <= MAX_SNAPSHOT_BYTES, "recovery:snapshot_size_limit")
        rows.append((schema, name, len(values), hashlib.sha256(raw).hexdigest()))
    metadata = {}
    for name, query in {
        "database": """select r.rolname,d.datacl::text,d.encoding,d.datcollate,d.datctype,
            d.datlocprovider,d.daticulocale,d.datcollversion from pg_database d
            join pg_roles r on r.oid=d.datdba where d.datname=current_database()""",
        "database_settings": """select coalesce(r.rolname,'all'),s.setconfig::text from pg_db_role_setting s
            left join pg_roles r on r.oid=s.setrole
            where s.setdatabase=(select oid from pg_database where datname=current_database()) order by 1""",
        "default_acls": """select r.rolname,coalesce(n.nspname,'global'),d.defaclobjtype,d.defaclacl::text
            from pg_default_acl d join pg_roles r on r.oid=d.defaclrole
            left join pg_namespace n on n.oid=d.defaclnamespace order by 1,2,3""",
        "namespaces": """select n.nspname,r.rolname,n.nspacl::text from pg_namespace n
            join pg_roles r on r.oid=n.nspowner where n.nspname in ('public','auth') order by 1""",
        "functions": """select n.nspname,p.proname,pg_get_function_identity_arguments(p.oid),
            r.rolname,p.proacl::text,pg_get_functiondef(p.oid) from pg_proc p
            join pg_namespace n on n.oid=p.pronamespace join pg_roles r on r.oid=p.proowner
            where n.nspname in ('public','auth') and p.prokind='f' order by 1,2,3""",
        "policies": "select schemaname,tablename,policyname,permissive,roles,cmd,qual,with_check from pg_policies where schemaname in ('public','auth') order by 1,2,3",
        "roles": """select rolname,rolcanlogin,rolsuper,rolinherit,rolcreaterole,rolcreatedb,
            rolreplication,rolbypassrls,rolconfig::text from pg_roles order by 1""",
        "memberships": """select a.rolname,b.rolname,m.admin_option from pg_auth_members m
            join pg_roles a on a.oid=m.roleid join pg_roles b on b.oid=m.member order by 1,2""",
        "sequences": """select schemaname,sequencename,sequenceowner,data_type::text,start_value,
            min_value,max_value,increment_by,cycle,cache_size,last_value from pg_sequences
            where schemaname in ('public','auth') order by 1,2""",
    }.items():
        metadata[name] = connection.execute(query).fetchall()
    return {"tables": tables, "rows": rows, "metadata": metadata,
            "migration": _capture_state(connection),
            "ledger": connection.execute(FULL_LEDGER_SQL).fetchall()}


def require_equal_snapshot(before, after):
    runtime.require(before == after, "recovery:restored_snapshot_mismatch")
    return {"all_auth_public_rows_match": True, "table_owner_acl_rls_match": True,
            "schema_function_policy_sequence_match": True, "existing_cluster_roles_match": True,
            "database_owner_acl_settings_and_default_acls_match": True,
            "migration_schema_and_ledger_match": True, "table_count": len(before["tables"]),
            "row_count": sum(row[2] for row in before["rows"]), "migration_count": len(before["ledger"])}


def owned_container(stack, service):
    endpoint = stack.owned_endpoint(service)
    info = stack.inspect("container", endpoint["container_id"])
    stack.require_container(info, service)
    runtime.require(info.get("State", {}).get("Running") is True, "recovery:container_not_running")
    return endpoint["container_id"]


def require_owned_dsn(stack, admin_dsn):
    destination = urlsplit(admin_dsn)
    runtime.require(destination.scheme == "postgresql" and destination.hostname == "127.0.0.1"
        and destination.username == "postgres" and destination.path == "/" + SOURCE_DB
        and not destination.fragment and parse_qsl(destination.query, keep_blank_values=True) == [("connect_timeout", "5")]
        and any(service == "postgres-relay" and port == destination.port for service, port in stack.ports),
        "recovery:owned_database_required")


def restore_database(stack, admin_dsn):
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    require_owned_dsn(stack, admin_dsn)  # Before any SQL or writer mutation.
    stack.set_stage("synthetic_backup_restore")
    stack.verify_relays()
    pg = owned_container(stack, "postgres")
    # Quiesce every writer; retain all resource records for final owner cleanup.
    native_ports = {port for service, port in stack.ports if service in {"business", "admin"}}
    for process, created in stack.processes:
        if stack.process_ports[process.pid] in native_ports:
            stack.stop_native(process, created)
    for sock in stack.sockets:
        if sock.fileno() >= 0 and sock.getsockname()[1] in native_ports:
            sock.close()
    runtime.require(all(runtime.port_closed(port) for port in native_ports), "recovery:old_api_listener_remains")
    providers = {service: owned_container(stack, service) for service in ("gotrue", "postgrest")}
    for service, identifier in providers.items():
        stack.docker("stop", "--time", "5", identifier)
        info = stack.inspect("container", identifier)
        stack.require_container(info, service)
        runtime.require(info.get("State", {}).get("Running") is False, "recovery:provider_not_quiesced")
    with psycopg.connect(admin_dsn) as connection:
        runtime.require(connection.execute("select current_database(),current_user,current_setting('server_version_num')").fetchone()
            == (SOURCE_DB, "postgres", "150008"), "recovery:source_database_identity")
        connection.rollback()  # Snapshot isolation must precede its first query.
        before = database_snapshot(connection)
        source_oid = connection.execute("select oid from pg_database where datname=current_database()").fetchone()[0]
    dump = "/tmp/costflow-" + stack.run_id + ".dump"
    stack.docker("exec", pg, "pg_dump", "--username=postgres", "--dbname=" + SOURCE_DB,
                 "--format=custom", "--file=" + dump)
    checksum = stack.docker("exec", pg, "sha256sum", dump).split()
    size = stack.docker("exec", pg, "stat", "-c", "%s", dump).strip()
    runtime.require(len(checksum) == 2 and checksum[1] == dump
        and re.fullmatch(r"[0-9a-f]{64}", checksum[0]) and size.isdigit()
        and 0 < int(size) <= MAX_DUMP_BYTES, "recovery:dump_identity_limit")
    maintenance = make_conninfo(admin_dsn, dbname="postgres")
    restored_dsn = make_conninfo(admin_dsn, dbname=RESTORED_DB)
    with psycopg.connect(maintenance, autocommit=True) as connection:
        runtime.require(connection.execute("select count(*) from pg_database where datname in (%s,%s)",
            (RESTORED_DB, RETAINED_DB)).fetchone()[0] == 0, "recovery:target_name_collision")
        connection.execute(sql.SQL("create database {} template template0").format(sql.Identifier(RESTORED_DB)))
    with psycopg.connect(restored_dsn) as connection:
        runtime.require(connection.execute("select count(*) from pg_tables where schemaname in ('public','auth')").fetchone()[0] == 0,
                        "recovery:target_not_empty")
        restored_oid = connection.execute("select oid from pg_database where datname=current_database()").fetchone()[0]
        runtime.require(restored_oid != source_oid, "recovery:target_not_fresh")
    stack.docker("exec", pg, "pg_restore", "--username=postgres", "--dbname=" + RESTORED_DB,
                 "--exit-on-error", dump)  # Preserve owners/ACLs; no clean/overwrite flags.
    runtime.require(stack.docker("exec", pg, "sha256sum", dump).split() == checksum, "recovery:dump_changed")
    with psycopg.connect(restored_dsn) as connection:
        proof = require_equal_snapshot(before, database_snapshot(connection))
    with psycopg.connect(maintenance, autocommit=True) as connection:
        runtime.require(connection.execute("select count(*) from pg_stat_activity where datname in (%s,%s)",
            (SOURCE_DB, RESTORED_DB)).fetchone()[0] == 0, "recovery:database_clients_remain")
        connection.execute(sql.SQL("alter database {} rename to {}").format(sql.Identifier(SOURCE_DB), sql.Identifier(RETAINED_DB)))
        connection.execute(sql.SQL("alter database {} rename to {}").format(sql.Identifier(RESTORED_DB), sql.Identifier(SOURCE_DB)))
    with psycopg.connect(admin_dsn) as connection:
        runtime.require(connection.execute("select oid from pg_database where datname=current_database()").fetchone()[0] == restored_oid,
                        "recovery:application_target_not_restored")
    for service, identifier in providers.items():
        stack.docker("start", identifier)
        info = stack.inspect("container", identifier)
        stack.require_container(info, service)
        runtime.require(info.get("State", {}).get("Running") is True, "recovery:provider_restart_failed")
    stack.verify_relays()
    return proof | {"dump_sha256": checksum[0], "dump_bytes": int(size),
        "fresh_database_oid_verified": True, "owners_and_acls_preserved": True,
        "source_database_retained_until_owned_container_cleanup": True,
        "scope": "synthetic_database_restore_on_existing_owned_cluster_not_production_or_fresh_server"}


def verify_restored_revocation(admin_dsn):
    import psycopg
    from psycopg.conninfo import make_conninfo

    rows = []
    for database in (SOURCE_DB, RETAINED_DB):
        with psycopg.connect(make_conninfo(admin_dsn, dbname=database)) as connection:
            connection.execute("set transaction read only")
            rows.append(connection.execute("select user_id::text,session_id::text,revoked_at is not null from public.cloud_sessions").fetchall())
    runtime.require(len(rows[0]) == len(rows[1]) == 1 and rows[0][0][:2] == rows[1][0][:2]
        and rows[0][0][2] is True and rows[1][0][2] is False, "recovery:revocation_target_isolation")
    return {"restored_session_revoked_and_retained_source_session_still_active": True}


def tls_material(stack):
    openssl = shutil.which("openssl", path=runtime.clean_env()["PATH"])
    runtime.require(openssl is not None, "tls:existing_openssl_required")
    cert = stack.private_file("loopback-cert.pem", "")
    key = stack.private_file("loopback-key.pem", "")
    result = subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
        "-keyout", str(key), "-out", str(cert)], env=runtime.clean_env(), capture_output=True, timeout=15)
    runtime.require(result.returncode == 0, "tls:fixture_generation_failed")
    cert.chmod(0o600)
    key.chmod(0o600)
    return cert, key


def verified_context(cert, version=None):
    context = ssl.create_default_context(cafile=str(cert))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = ssl.TLSVersion.TLSv1_3
    if version is not None:
        context.minimum_version = context.maximum_version = version
    return context


def tls_rejections(port, cert):
    for context, hostname in ((ssl.create_default_context(), "127.0.0.1"),
                              (verified_context(cert), "wrong.invalid")):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
                with context.wrap_socket(sock, server_hostname=hostname):
                    pass
        except ssl.SSLCertVerificationError:
            continue
        raise runtime.contract.RehearsalBlocked("tls:certificate_rejection_failed")
    with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
        sock.sendall(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        try:
            response = sock.recv(4096)
        except ConnectionResetError:
            response = b""
        runtime.require(not response, "tls:plaintext_response")


async def recover_active_session(stack, *, admin_dsn, business_env, admin_env, gateway,
                                 anon, service, user_id, identity, token, clients, receipt):
    import psycopg
    receipt.update(restore_database(stack, admin_dsn))
    stack.set_stage("restored_session_tls_readback")
    cert, key = tls_material(stack)
    ports = {name: stack.start_native(name, env, tls=(cert, key))
             for name, env in (("business", business_env), ("admin", admin_env))}
    targets = {}
    for name, port in ports.items():
        targets[name] = await clients.enter_async_context(httpx.AsyncClient(
            base_url=f"https://127.0.0.1:{port}", verify=verified_context(cert), trust_env=False, timeout=5))
        runtime.require((await runtime.wait_http(targets[name], "/health")).json().get("configured") is True,
                        "recovery:restored_api_not_configured")
        tls_rejections(port, cert)
    response = await runtime.wait_http(gateway, "/auth/v1/health", headers={"apikey": anon})
    runtime.require(response.status_code == 200, "recovery:provider_not_ready")
    response = await gateway.get("/auth/v1/user", headers={"apikey": anon, "Authorization": "Bearer " + token})
    runtime.require(response.status_code == 200 and response.json().get("id") == user_id,
                    "recovery:restored_provider_identity")
    response = await runtime.wait_http(gateway, "/rest/v1/cloud_sessions", headers={
        "apikey": service, "Authorization": "Bearer " + service})
    rows = response.json()
    runtime.require(isinstance(rows, list) and len(rows) == 1 and rows[0].get("session_id") == identity.session_id
        and rows[0].get("user_id") == user_id and rows[0].get("revoked_at") is None, "recovery:restored_rest_session")
    with psycopg.connect(admin_dsn) as connection:
        connection.execute("set transaction read only")
        runtime.require(connection.execute("select user_id::text,revoked_at is null from public.cloud_sessions where session_id=%s",
            (identity.session_id,)).fetchone() == (user_id, True), "recovery:restored_sql_session")
    headers = {"X-CostFlow-Client-Version": runtime.contract.CLIENT_VERSION,
        "Authorization": "Bearer " + token, "X-CostFlow-Actor-Session-Id": identity.session_id}
    for version in (ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3):
        for name, port in ports.items():
            async with httpx.AsyncClient(base_url=f"https://127.0.0.1:{port}",
                    verify=verified_context(cert, version), trust_env=False, timeout=5) as client:
                if name == "business":
                    response = await client.get("/auth/me", headers=headers)
                    runtime.require(response.status_code == 200 and response.json().get("user_id") == user_id,
                                    "tls:restored_protected_api")
                else:
                    response = await client.post("/sessions/heartbeat", headers={"Authorization": "Bearer " + token},
                        json={"session_id": identity.session_id, "device_name": "restored-synthetic", "app_version": "rehearsal"})
                    runtime.require(response.status_code == 200 and response.json().get("active") is True
                        and response.json().get("user_id") == user_id, "tls:restored_heartbeat")
    for authorization in (None, "Bearer invalid"):
        denied_headers = headers | {"Authorization": authorization} if authorization else {
            key: value for key, value in headers.items() if key != "Authorization"}
        response = await targets["business"].get("/auth/me", headers=denied_headers)
        runtime.require(response.status_code == 401, "tls:auth_denial_failed")
    receipt.update(restored_provider_user_verified=True, restored_postgrest_and_sql_session_verified=True,
        tls_versions=["TLSv1.2", "TLSv1.3"], protected_business_and_admin_heartbeat_over_tls=True,
        untrusted_certificate_wrong_host_and_plaintext_rejected=True, missing_invalid_bearer_rejected=True,
        certificate_sha256=hashlib.sha256(cert.read_bytes()).hexdigest(),
        tls_scope="native_business_admin_loopback_edge_internal_provider_gateway_remains_http",
        remaining_logout_revocation_checks_use_restored_database_and_tls=True)
    return targets["business"], targets["admin"]

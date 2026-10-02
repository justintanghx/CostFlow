"""Opt-in synthetic database restore and real session readback over loopback TLS.

Reuses the approved container owner, shipping protocol, retained migration
snapshot and TLS fixtures. Fresh-cluster mode is synthetic on the same executor;
neither mode qualifies production backup recovery or a new physical server.
"""
from __future__ import annotations

import hashlib
import json
import re
import resource
import shutil
import signal
import socket
import ssl
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qsl, urlsplit

import httpx

from scripts import real_auth_stack as runtime

SOURCE_DB = "costflow_shadow"
RESTORED_DB = "costflow_recovered"
RETAINED_DB = "costflow_before_restore"
MAX_DUMP_BYTES = 24 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
MAX_DIFFERENCES = 64
FRESH_WORK_SECONDS = 180
FRESH_TOTAL_SECONDS = 300
FRESH_PROOF_FIELDS = ("distinct_owned_clusters_verified", "target_unseeded_empty_before_restore",
    "typed_synthetic_globals_reconstructed", "known_login_credentials_verified",
    "three_way_dump_integrity_verified", "all_auth_public_rows_match", "table_owner_acl_rls_match",
    "schema_function_policy_sequence_match", "reconstructed_cluster_roles_match",
    "database_owner_acl_settings_and_default_acls_match", "migration_schema_and_ledger_match",
    "restored_provider_user_verified", "restored_postgrest_and_sql_session_verified",
    "protected_business_and_admin_heartbeat_over_tls", "untrusted_certificate_wrong_host_and_plaintext_rejected",
    "missing_invalid_bearer_rejected", "restored_session_revoked_and_source_cluster_session_still_active")
BUILTIN_ROLES = ("pg_database_owner", "pg_read_all_data", "pg_write_all_data", "pg_monitor",
    "pg_read_all_settings", "pg_read_all_stats", "pg_stat_scan_tables", "pg_read_server_files",
    "pg_write_server_files", "pg_execute_server_program", "pg_signal_backend", "pg_checkpoint")
FIXTURE_ROLES = ("costflow_business", "supabase_auth_admin", "authenticator", "anon", "authenticated", "service_role")
SNAPSHOT_FIELDS = ("tables", "rows", "metadata", "schema", "migration", "ledger")
META_FIELDS = {
    "database": (0, ("owner", "acl", "encoding", "collation", "ctype", "locale_provider", "icu_locale", "collation_version")),
    "database_settings": (1, ("settings",)),
    "default_acls": (3, ("acl",)),
    "namespaces": (1, ("owner", "acl")),
    "functions": (3, ("owner", "acl", "definition")),
    "policies": (3, ("permissive", "roles", "command", "using", "check")),
    "roles": (1, ("login", "superuser", "inherit", "create_role", "create_database", "replication", "bypass_rls", "settings")),
    "memberships": (2, ("admin_option",)),
    "sequences": (2, ("owner", "type", "start", "minimum", "maximum", "increment", "cycle", "cache", "last_value")),
}


class SnapshotMismatch(runtime.contract.RehearsalBlocked):
    """Only bounded structural evidence, never private snapshot values."""

    def __init__(self, before, after):
        super().__init__("recovery:restored_snapshot_mismatch")
        self.evidence = snapshot_differences(before, after)


def logical_schema_sql():
    from scripts.phase9_migration_rollback_reapply import SCHEMA_CONTRACT_SQL

    # The migration guard still compares physical attnum within one database.
    # Logical restore recreates only surviving columns, preserving their order.
    needle = "'position', a.attnum"
    runtime.require(SCHEMA_CONTRACT_SQL.count(needle) == 1, "recovery:schema_contract_shape")
    return SCHEMA_CONTRACT_SQL.replace(needle,
        "'position', row_number() over (partition by a.attrelid order by a.attnum)")


def safe_object(value):
    """Catalog names only; never print SQL/signatures, synthetic IDs or secrets."""
    if not isinstance(value, str):
        return "redacted_object"
    value = value.split("(", 1)[0]
    if (len(value) > 192 or re.search(r"[0-9a-fA-F]{16,}", value)
            or "rehearsal_" in value or any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", part)
                for part in value.split("."))):
        return "redacted_object"
    return value


def safe_hash(value):
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) else "unavailable"


def physical_column_differences(before, after):
    left, right = dict(before.get("physical_columns", [])), dict(after.get("physical_columns", []))
    changed = []
    for name in sorted(set(left) | set(right)):
        if left.get(name) != right.get(name):
            item = {"object": safe_object(name)}
            for label, values in (("before", left), ("after", right)):
                number = values.get(name)
                item[label] = number if type(number) is int and 0 < number <= 32767 else None
            changed.append(item)
    return {"count": len(changed), "examples": changed[:MAX_DIFFERENCES],
            "truncated": len(changed) > MAX_DIFFERENCES,
            "scope": "physical_column_numbers_are_diagnostic_only"}


def snapshot_differences(before, after):
    """Export object/field changes; data exports only counts and whole-table hashes."""
    differences = []
    count = 0
    def add(category, name, fields, **extra):
        nonlocal count
        count += 1
        if len(differences) < MAX_DIFFERENCES:
            differences.append({"component": category, "object": safe_object(name),
                                "fields": fields, **extra})

    for component, keys, fields in (("tables", 2, ("owner", "acl", "rls", "force_rls")),
                                   ("rows", 2, ("row_count", "data_sha256"))):
        left = {tuple(row[:keys]): row[keys:] for row in before.get(component, [])}
        right = {tuple(row[:keys]): row[keys:] for row in after.get(component, [])}
        for key in sorted(set(left) | set(right)):
            if left.get(key) == right.get(key):
                continue
            changes = [field for i, field in enumerate(fields) if
                (left.get(key, ()) + (None,) * len(fields))[i] != (right.get(key, ()) + (None,) * len(fields))[i]]
            extra = {}
            if component == "rows":
                for label, values in (("before", left), ("after", right)):
                    row = values.get(key, ())
                    extra[label] = {"row_count": row[0] if row and type(row[0]) is int and 0 <= row[0] <= 2000 else None,
                                    "data_sha256": safe_hash(row[1] if len(row) > 1 else None)}
            add(component, ".".join(key), changes or ["presence"], **extra)
    left = {(kind, name): json.loads(payload) for kind, name, payload in before.get("schema", [])}
    right = {(kind, name): json.loads(payload) for kind, name, payload in after.get("schema", [])}
    allowed = {"acl", "kind", "persistence", "row_security", "force_row_security", "view_definition",
        "position", "type", "not_null", "identity", "generated", "default", "definition",
        "deferrable", "deferred", "validated", "permissive", "roles", "command", "using", "check",
        "category", "enum_labels", "version", "schema"}
    kinds = {"schema", "relation", "column", "constraint", "index", "function", "trigger", "policy", "type", "extension"}
    for key in sorted(set(left) | set(right)):
        if left.get(key) != right.get(key):
            old, new = left.get(key, {}), right.get(key, {})
            fields = sorted(field for field in allowed if old.get(field) != new.get(field))
            extra = {}
            if key[0] == "column" and "position" in fields:
                for label, payload in (("before_position", old), ("after_position", new)):
                    value = payload.get("position")
                    extra[label] = value if type(value) is int and 0 < value <= 32767 else None
            add("schema", key[1], fields or ["presence"],
                kind=key[0] if key[0] in kinds else "unclassified", **extra)
    for category, (keys, fields) in META_FIELDS.items():
        old_meta = before.get("metadata", {})
        new_meta = after.get("metadata", {})
        left = {tuple(row[:keys]): tuple(row[keys:]) for row in
                (old_meta.get(category, []) if isinstance(old_meta, dict) else [])}
        right = {tuple(row[:keys]): tuple(row[keys:]) for row in
                 (new_meta.get(category, []) if isinstance(new_meta, dict) else [])}
        for key in sorted(set(left) | set(right)):
            if left.get(key) != right.get(key):
                changes = [field for i, field in enumerate(fields) if
                    (left.get(key, ()) + (None,) * len(fields))[i] != (right.get(key, ()) + (None,) * len(fields))[i]]
                # Function signatures/definitions, policy expressions, settings
                # and ACL contents are private. Expose only catalog field names.
                visible = key[:2] if category == "functions" else key
                add("metadata:" + category, ".".join(str(x) for x in visible) or "database", changes or ["presence"])
    components = [field for field in SNAPSHOT_FIELDS if before.get(field) != after.get(field)]
    if before.get("ledger") != after.get("ledger"):
        add("ledger", "public.phase9_shadow_migrations", ["row_count", "catalog_identity"])
    if before.get("migration") != after.get("migration"):
        add("migration", "logical_schema_and_ledger", ["contract_hash"])
    if ({key: value for key, value in before.items() if key not in {*SNAPSHOT_FIELDS, "physical_columns"}}
            != {key: value for key, value in after.items() if key not in {*SNAPSHOT_FIELDS, "physical_columns"}}):
        components.append("snapshot_shape")
    return {"schema": "costflow.synthetic_restore_snapshot_mismatch.v1", "differing_components": components,
        "difference_count": count, "differences": differences, "truncated": count > MAX_DIFFERENCES,
        "physical_columns": physical_column_differences(before, after),
        "scope": "structural_fields_and_table_counts_hashes_only_no_rows_or_definitions"}


def database_snapshot(connection):
    """Compare complete synthetic auth/public rows privately; export no row hashes."""
    from psycopg import sql

    from scripts.phase9_migration_rollback_reapply import (
        FULL_LEDGER_SQL,
        SCHEMA_CONTRACT_SQL,
        _contract_sha256,
        _normalize_rows,
    )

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
    physical = connection.execute(SCHEMA_CONTRACT_SQL).fetchall()
    schema = connection.execute(logical_schema_sql()).fetchall()
    ledger = connection.execute(FULL_LEDGER_SQL).fetchall()
    return {"tables": tables, "rows": rows, "metadata": metadata, "schema": schema,
            "physical_columns": [(name, json.loads(payload)["position"])
                                 for kind, name, payload in physical if kind == "column"],
            "migration": {"schema_sha256": _contract_sha256(_normalize_rows(schema)),
                          "ledger_sha256": _contract_sha256(_normalize_rows(ledger))}, "ledger": ledger}


def require_equal_snapshot(before, after):
    if ({key: value for key, value in before.items() if key != "physical_columns"}
            != {key: value for key, value in after.items() if key != "physical_columns"}):
        raise SnapshotMismatch(before, after)
    return {"all_auth_public_rows_match": True, "table_owner_acl_rls_match": True,
            "schema_function_policy_sequence_match": True, "existing_cluster_roles_match": True,
            "database_owner_acl_settings_and_default_acls_match": True,
            "migration_schema_and_ledger_match": True,
            "schema_comparison": "logical_surviving_column_order_all_other_fields_unchanged",
            "physical_columns": physical_column_differences(before, after), "table_count": len(before["tables"]),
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


def memory_headroom(proc=Path("/proc")):
    """Include visible cgroup ancestors; unreadable/misbound controls fail closed."""
    host = runtime.psutil.virtual_memory().available
    constraints = []
    checked = set()
    try:
        groups = [line.split(":", 2) for line in (proc / "self/cgroup").read_text().splitlines()]
        mounts = [line.split(" - ", 1) for line in (proc / "self/mountinfo").read_text().splitlines()]
        runtime.require(not any("memory" in row[1].split(",") for row in groups),
                        "fresh_cluster:unsupported_memory_hierarchy")
        for before, after in mounts:
            fields, filesystem = before.split(), after.split()
            kind = filesystem[0]
            if kind != "cgroup2":
                continue
            matches = [row[2] for row in groups if row[1] == ""]
            runtime.require(len(matches) == 1, "fresh_cluster:memory_controls_unverified")
            group, root = PurePosixPath(matches[0]), PurePosixPath(fields[3])
            runtime.require(root == PurePosixPath("/") and group.is_absolute() and ".." not in group.parts,
                            "fresh_cluster:hidden_memory_ancestors")
            relative = PurePosixPath(".") if group == PurePosixPath("/") else group.relative_to(root)
            base = Path(fields[4])
            # These memory files exist only on non-root v2 cgroups. A namespace-private
            # view can spell its root '/', while hiding a tighter outer parent.
            runtime.require(not any((base / name).exists()
                            for name in ("memory.max", "memory.current")),
                            "fresh_cluster:hidden_memory_ancestors")
            path = base / relative
            checked.add("v2")
            while True:
                if path == base:
                    runtime.require("memory" in (base / "cgroup.controllers").read_text().split(),
                                    "fresh_cluster:memory_controls_unverified")
                    break  # Initial hierarchy root has no max/current; use host headroom.
                limit = (path / "memory.max").read_text().strip()
                usage = int((path / "memory.current").read_text().strip())
                runtime.require(usage >= 0 and (limit == "max" or limit.isdigit()), "fresh_cluster:memory_controls_unverified")
                if limit != "max":
                    constraints.append(max(0, int(limit) - usage))
                path = path.parent
        runtime.require("v2" in checked, "fresh_cluster:memory_controls_unverified")
    except (OSError, ValueError, IndexError):
        raise runtime.contract.RehearsalBlocked("fresh_cluster:memory_controls_unverified") from None
    return {"host_available_bytes": host, "bounded_cgroup_headrooms_bytes": constraints,
            "effective_available_bytes": min([host, *constraints])}


def fresh_headroom():
    """Read-only, conservative peak-headroom gate; change no daemon/host settings."""
    memory = memory_headroom()
    available = memory["effective_available_bytes"]
    disk = shutil.disk_usage("/tmp").free
    soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
    descriptors = runtime.psutil.Process().num_fds()
    runtime.require(available >= 4 * 1024**3 and disk >= 1024**3
        and (soft == resource.RLIM_INFINITY or soft >= max(128, descriptors + 32)),
        "fresh_cluster:insufficient_headroom")
    return {"memory": memory, "available_memory_bytes": available, "temporary_free_bytes": disk,
        "open_file_descriptors": descriptors, "descriptor_soft_limit": soft,
        "max_containers": 8, "max_networks": 2, "max_native_handles": 8,
        "max_transfer_children": 2, "work_seconds": FRESH_WORK_SECONDS,
        "overall_seconds_including_cleanup": FRESH_TOTAL_SECONDS}


@contextmanager
def fresh_signals(deadline):
    """Fresh-only alarm lifecycle preserves earlier caller alarms and elapsed time."""
    started = time.monotonic()
    old_timer = signal.getitimer(signal.ITIMER_REAL)
    watched = (signal.SIGINT, signal.SIGTERM, signal.SIGALRM)
    def interrupted(signum, frame):
        raise runtime.contract.RehearsalBlocked("runtime:timeout" if signum == signal.SIGALRM else "runtime:interrupted")
    previous = {sig: signal.signal(sig, interrupted) for sig in watched}
    try:
        delay = deadline - 120 - started
        runtime.require(delay > 0, "runtime:cleanup_reserve_unavailable")
        signal.setitimer(signal.ITIMER_REAL, min(delay, old_timer[0]) if old_timer[0] > 0 else delay)
        yield
    finally:
        with runtime.deferred_signals():
            signal.setitimer(signal.ITIMER_REAL, 0)
            elapsed = time.monotonic() - started
            if not old_timer[0] or elapsed < old_timer[0]:
                while signal.sigtimedwait({signal.SIGALRM}, 0) is not None:
                    pass
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            signal.setitimer(signal.ITIMER_REAL, max(0.000001, old_timer[0] - elapsed) if old_timer[0] else 0, old_timer[1])


def expected_globals(*, seeded):
    # PG15.8 catalog defaults plus exactly the six retained fixture roles.
    names = ("postgres", *BUILTIN_ROLES, *(FIXTURE_ROLES if seeded else ()))
    roles = []
    for name in names:
        superuser = name == "postgres"
        login = superuser or name in FIXTURE_ROLES[:3]
        config = ["search_path=auth, public"] if name == "supabase_auth_admin" else None
        roles.append((name, login, superuser, name != "authenticator", superuser,
            superuser, superuser, superuser, -1, None, config))
    memberships = [(name, "pg_monitor", False, "postgres") for name in
        ("pg_read_all_settings", "pg_read_all_stats", "pg_stat_scan_tables")]
    if seeded:
        memberships.extend((name, "authenticator", False, "postgres") for name in FIXTURE_ROLES[3:])
    database_security = []
    for name in (SOURCE_DB, "postgres", "template0", "template1"):
        template = name.startswith("template")
        acl = ["postgres:PUBLIC:CONNECT:false", "postgres:postgres:CONNECT:false",
               "postgres:postgres:CREATE:false", "postgres:postgres:TEMPORARY:false"] if template else []
        database_security.append((name, "postgres", template, name != "template0", -1, "pg_default", not template, acl))
    return {"roles": sorted(roles), "memberships": sorted(memberships),
        "tablespaces": [("pg_default", "postgres", None, None, ""), ("pg_global", "postgres", None, None, "")],
        "parameter_acls": [], "replication_slots": [], "subscriptions": [],
        "database_settings": [], "databases": [(SOURCE_DB,), ("postgres",), ("template0",), ("template1",)],
        "database_security": database_security}


def cluster_globals(connection):
    # Never select pg_authid or role passwords, and never execute exported SQL.
    connection.execute("set transaction read only")
    connection.execute("set local statement_timeout='5s'")
    queries = {
        "roles": "select rolname,rolcanlogin,rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolreplication,rolbypassrls,rolconnlimit,rolvaliduntil,rolconfig from pg_roles order by 1",
        "memberships": "select a.rolname,b.rolname,m.admin_option,g.rolname from pg_auth_members m join pg_roles a on a.oid=m.roleid join pg_roles b on b.oid=m.member join pg_roles g on g.oid=m.grantor order by 1,2",
        "tablespaces": "select t.spcname,r.rolname,t.spcacl::text,t.spcoptions,pg_tablespace_location(t.oid) from pg_tablespace t join pg_roles r on r.oid=t.spcowner order by 1",
        "parameter_acls": "select parname,paracl::text from pg_parameter_acl order by 1",
        "replication_slots": "select slot_name from pg_replication_slots order by 1",
        "subscriptions": "select subname from pg_subscription order by 1",
        "database_settings": "select setdatabase,setrole,setconfig from pg_db_role_setting where setdatabase<>0 order by 1,2",
        "databases": "select datname from pg_database order by 1",
        "database_security": """select d.datname,r.rolname,d.datistemplate,d.datallowconn,d.datconnlimit,
            t.spcname,d.datacl is null,array(select pg_get_userbyid(x.grantor)||':'||
            case when x.grantee=0 then 'PUBLIC' else pg_get_userbyid(x.grantee) end||':'||
            x.privilege_type||':'||x.is_grantable::text from aclexplode(d.datacl) x
            order by (x.grantee=0) desc,x.privilege_type collate "C")
            from pg_database d join pg_roles r on r.oid=d.datdba
            join pg_tablespace t on t.oid=d.dattablespace order by d.datname""",
    }
    return {name: connection.execute(query + " limit 65").fetchall() for name, query in queries.items()}


def require_globals(value, *, seeded):
    runtime.require(value == expected_globals(seeded=seeded), "fresh_cluster:unknown_or_changed_globals")


def reconstruct_globals(connection, passwords):
    from psycopg import sql
    runtime.require(set(passwords) == {"postgres", *FIXTURE_ROLES[:3]}
        and all(re.fullmatch(r"[0-9a-f]{48}", value) for value in passwords.values()),
        "fresh_cluster:generated_credentials_required")
    for role in FIXTURE_ROLES:
        connection.execute(sql.SQL("create role {} {} nosuperuser nocreatedb nocreaterole noreplication nobypassrls {} connection limit -1").format(
            sql.Identifier(role), sql.SQL("login" if role in FIXTURE_ROLES[:3] else "nologin"),
            sql.SQL("noinherit" if role == "authenticator" else "inherit")))
        if role in FIXTURE_ROLES[:3]:
            connection.execute(sql.SQL("alter role {} password {}").format(sql.Identifier(role), sql.Literal(passwords[role])))
    connection.execute("alter role supabase_auth_admin set search_path=auth,public")
    connection.execute("grant anon,authenticated,service_role to authenticator")


def cluster_identity(connection):
    row = connection.execute("select current_database(),current_user,current_setting('server_version_num'),system_identifier::text from pg_control_system()").fetchone()
    runtime.require(row[:3] == (SOURCE_DB, "postgres", "150008")
        and re.fullmatch(r"[0-9]{1,20}", row[3]) is not None, "fresh_cluster:database_identity")
    return row[3]


def stop_source_writers(stack):
    native_ports = {port for service, port in stack.ports if service in {"business", "admin"}}
    for process, created in stack.processes:
        if stack.process_ports.get(process.pid) in native_ports:
            stack.stop_native(process, created)
    for sock in stack.sockets:
        if sock.fileno() >= 0 and sock.getsockname()[1] in native_ports:
            sock.close()
    runtime.require(all(runtime.port_closed(port) for port in native_ports), "recovery:old_api_listener_remains")
    providers = {service: owned_container(stack, service) for service in ("gotrue", "postgrest")}
    for service, identifier in providers.items():
        stack.docker("stop", "--time", "2", identifier)
        info = stack.inspect("container", identifier)
        stack.require_container(info, service)
        runtime.require(info.get("State", {}).get("Running") is False, "recovery:provider_not_quiesced")
    return providers


def transfer_dump(source, target, source_pg, target_pg, dump, checksum, size):
    """Binary bytes never enter text capture; exact private file and two owned children."""
    private = target.private_file("transfer.dump", "")
    destination = "/tmp/costflow-" + target.run_id + ".dump"
    def child_limits():
        runtime.clear_child_signals()
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_DUMP_BYTES, MAX_DUMP_BYTES))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    def copy(args, *, stdin=None, stdout=None):
        with runtime.deferred_signals():
            process = subprocess.Popen(["docker", "--host", "unix:///var/run/docker.sock", *args],
                env=runtime.clean_env() | {"COSTFLOW_AUTH_RUN_ID": target.run_id},
                stdin=stdin if stdin is not None else subprocess.DEVNULL,
                stdout=stdout if stdout is not None else subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True, preexec_fn=child_limits)
            target.processes.append((process, None))
            try:
                created = runtime.psutil.Process(process.pid).create_time()
            except runtime.psutil.NoSuchProcess:
                created = None
            target.processes[-1] = (process, created)
            target.on_change()
        try:
            runtime.require(process.wait(timeout=target.command_timeout(20)) == 0, "fresh_cluster:dump_transfer_failed")
        finally:
            target.stop_native(process, created)
    # IDs were obtained while every source member ran; validate exact labelled
    # ownership again without requiring quiesced providers to be running.
    for stack, identifier in ((source, source_pg), (target, target_pg)):
        info = stack.inspect("container", identifier)
        stack.require_container(info, "postgres")
        runtime.require(info.get("State", {}).get("Running") is True, "fresh_cluster:pg_not_running")
    with private.open("r+b") as stream:
        copy(("exec", source_pg, "cat", dump), stdout=stream)
    runtime.require(private.is_file() and not private.is_symlink() and private.stat().st_mode & 0o777 == 0o600
        and private.stat().st_size == size and hashlib.sha256(private.read_bytes()).hexdigest() == checksum,
        "fresh_cluster:private_dump_changed")
    with private.open("rb") as stream:
        target.docker("exec", target_pg, "install", "-m", "600", "/dev/null", destination)
        copy(("exec", "-i", target_pg, "tee", destination), stdin=stream)
    target.docker("exec", target_pg, "chmod", "600", destination)
    runtime.require(target.docker("exec", target_pg, "sha256sum", destination).split() == [checksum, destination]
        and target.docker("exec", target_pg, "stat", "-c", "%s", destination).strip() == str(size),
        "fresh_cluster:target_dump_changed")
    runtime.require(source.docker("exec", source_pg, "sha256sum", dump).split() == [checksum, dump],
        "fresh_cluster:source_dump_changed")
    return destination


async def restore_fresh_cluster(source, target, manifest, passwords, secret, anon, service, admin_dsn, receipt):
    import asyncio

    import psycopg
    require_owned_dsn(source, admin_dsn)
    runtime.require(source.run_id != target.run_id and source.network != target.network
        and source.image_ids == target.image_ids and not target.containers and not target.ports,
        "fresh_cluster:separate_empty_owner_required")
    source.set_stage("fresh_cluster_backup")
    source.verify_relays()
    source_pg = owned_container(source, "postgres")
    providers = stop_source_writers(source)
    with psycopg.connect(admin_dsn) as connection:
        source_id = cluster_identity(connection)
        connection.rollback()
        require_globals(cluster_globals(connection), seeded=True)
        connection.rollback()
        before = database_snapshot(connection)
    dump = "/tmp/costflow-" + source.run_id + ".dump"
    source.docker("exec", source_pg, "install", "-m", "600", "/dev/null", dump)
    source.docker("exec", source_pg, "pg_dump", "--username=postgres", "--dbname=" + SOURCE_DB, "--format=custom", "--file=" + dump)
    runtime.require(source.docker("exec", source_pg, "stat", "-c", "%a", dump).strip() == "600",
                    "fresh_cluster:source_dump_not_private")
    checksum = source.docker("exec", source_pg, "sha256sum", dump).split()
    size = source.docker("exec", source_pg, "stat", "-c", "%s", dump).strip()
    runtime.require(len(checksum) == 2 and checksum[1] == dump and re.fullmatch(r"[0-9a-f]{64}", checksum[0])
        and size.isdigit() and 0 < int(size) <= MAX_DUMP_BYTES, "recovery:dump_identity_limit")
    target.set_stage("fresh_cluster_initialization")
    target.create_network()
    target.create("postgres", runtime.image_reference("postgres", manifest["images"]["postgres"]),
        {"POSTGRES_USER": "postgres", "POSTGRES_PASSWORD": passwords["postgres"],
         "POSTGRES_DB": SOURCE_DB, "POSTGRES_HOST_AUTH_METHOD": "scram-sha-256"})
    port = target.owned_loopback_port("postgres", 5432)
    target_dsn = runtime.dsn(port, "postgres", passwords["postgres"])
    require_owned_dsn(target, target_dsn)
    for _ in range(80):
        try:
            with psycopg.connect(target_dsn):
                break
        except psycopg.OperationalError:
            await asyncio.sleep(0.25)
    else:
        raise runtime.contract.RehearsalBlocked("postgres:ready_timeout")
    target_pg = owned_container(target, "postgres")
    runtime.require(target_pg != source_pg, "fresh_cluster:same_container")
    with psycopg.connect(target_dsn) as connection:
        target_id = cluster_identity(connection)
        runtime.require(target_id != source_id, "fresh_cluster:same_system_identifier")
        connection.rollback()
        require_globals(cluster_globals(connection), seeded=False)
        runtime.require(connection.execute("select count(*) from pg_class c join pg_namespace n on n.oid=c.relnamespace where n.nspname not like 'pg_%' and n.nspname<>'information_schema'").fetchone()[0] == 0,
            "fresh_cluster:target_not_empty")
        connection.rollback()
        reconstruct_globals(connection, passwords)
    with psycopg.connect(target_dsn) as connection:
        require_globals(cluster_globals(connection), seeded=True)
    for role in ("postgres", *FIXTURE_ROLES[:3]):
        with psycopg.connect(runtime.dsn(port, role, passwords[role])) as connection:
            runtime.require(connection.execute("select current_user").fetchone() == (role,), "fresh_cluster:login_identity")
    target_dump = transfer_dump(source, target, source_pg, target_pg, dump, checksum[0], int(size))
    target.docker("exec", target_pg, "pg_restore", "--username=postgres", "--dbname=" + SOURCE_DB, "--exit-on-error", target_dump)
    runtime.require(target.docker("exec", target_pg, "sha256sum", target_dump).split() == [checksum[0], target_dump], "recovery:dump_changed")
    with psycopg.connect(target_dsn) as connection:
        proof = require_equal_snapshot(before, database_snapshot(connection))
    proof["reconstructed_cluster_roles_match"] = proof.pop("existing_cluster_roles_match")
    # Resume only after the quiesced dump/equality boundary. Source APIs stay stopped.
    for name, identifier in providers.items():
        source.docker("start", identifier)
        info = source.inspect("container", identifier)
        source.require_container(info, name)
        runtime.require(info.get("State", {}).get("Running") is True, "recovery:provider_restart_failed")
    source.verify_relays()
    gateway = runtime.start_providers(target, manifest, passwords, secret, anon, service)
    target.verify_relays()
    receipt.update(proof | {"source_system_identifier": source_id, "target_system_identifier": target_id,
        "distinct_owned_clusters_verified": True, "target_unseeded_empty_before_restore": True,
        "typed_synthetic_globals_reconstructed": True, "known_login_credentials_verified": True,
        "dump_sha256": checksum[0], "dump_bytes": int(size), "three_way_dump_integrity_verified": True,
        "owners_and_acls_preserved": True,
        "scope": "synthetic_fresh_cluster_on_same_executor_not_new_server_or_production_globals"})
    return target_dsn, gateway


def verify_fresh_revocation(target, target_dsn, source, source_dsn, *, source_id, target_id):
    import psycopg
    rows = []
    runtime.require(source_id != target_id, "fresh_cluster:same_system_identifier")
    for stack, dsn, expected in ((target, target_dsn, target_id), (source, source_dsn, source_id)):
        require_owned_dsn(stack, dsn)
        with psycopg.connect(dsn) as connection:
            runtime.require(cluster_identity(connection) == expected, "fresh_cluster:final_cluster_identity_changed")
            connection.rollback()
            connection.execute("set transaction read only")
            rows.append(connection.execute("select user_id::text,session_id::text,revoked_at is not null from public.cloud_sessions").fetchall())
    runtime.require(len(rows[0]) == len(rows[1]) == 1 and rows[0][0][:2] == rows[1][0][:2]
        and rows[0][0][2] is True and rows[1][0][2] is False, "recovery:revocation_target_isolation")
    return {"restored_session_revoked_and_source_cluster_session_still_active": True}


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
                                 anon, service, user_id, identity, token, clients, receipt,
                                 database_restored=False):
    import psycopg
    if not database_restored:
        receipt.update(restore_database(stack, admin_dsn))
    else:
        require_owned_dsn(stack, admin_dsn)
        runtime.require(receipt.get("distinct_owned_clusters_verified") is True
            and receipt.get("typed_synthetic_globals_reconstructed") is True,
            "fresh_cluster:verified_restore_required")
        stack.verify_relays()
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

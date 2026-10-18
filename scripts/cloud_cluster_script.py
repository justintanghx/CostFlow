"""Trusted, hash-bound native pg_dumpall profile; not an arbitrary SQL sandbox.

No SQL rewriting or parsing. Native clients run only through an existing owned
backend. Source receipts and independent oracle hashes are admission inputs.
"""
from __future__ import annotations

import hashlib
import json
import re

from scripts import phase9_local_dump_restore as retained

NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
BOOTSTRAP = re.compile(r"cf_restore_[0-9a-f]{32}")
SHA = re.compile(r"[0-9a-f]{64}")
CONTRACT_SCHEMA = "costflow.cluster_script.v2"
BOUND_CONTRACT_SCHEMA = "costflow.cluster_script.v3"
SOURCE_MANIFEST_SCHEMA = "costflow.cluster_source_manifest.v1"
ORACLE_SCHEMA = "costflow.cluster_oracle.v2"
BOUND_ORACLE_SCHEMA = "costflow.cluster_oracle.v3"
GLOBAL_SCHEMA = "costflow.cluster_globals.v2"
BASELINE_SCHEMA = "costflow.cluster_initdb_baseline.v2"
SOURCE_BASELINE_SCHEMA = "costflow.cluster_source_initdb_baseline.v1"
LOCALES = {"C.UTF-8", "en_US.UTF-8"}
SETTING_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,127}")
FIXED_SETTINGS = {"shared_preload_libraries", "session_preload_libraries", "local_preload_libraries",
                  "dynamic_library_path", "data_directory", "config_file", "hba_file", "ident_file",
                  "listen_addresses", "unix_socket_directories"}
INITDB_ROLES = ((3374, "pg_read_all_settings"), (3375, "pg_read_all_stats"), (3377, "pg_stat_scan_tables"))
ENTRYPOINT_SHA256 = "1f8ff7a1e55307db27baf8b5b2f9b6fb50c7b12beec65a84e8b4bc2a629fc3bb"
METADATA_KEYS = {"owner", "encoding", "collate", "ctype", "provider", "icu_locale", "tablespace",
                 "acl", "settings", "connection_limit", "allow_connections", "is_template", "comment", "collation_version"}


def require(value, code="cluster_contract_rejected"):
    if not value:
        raise retained.RestoreFailure(code)


def digest(value):
    return hashlib.sha256((json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()).hexdigest()


def source_manifest(value):
    require(type(value) is dict and set(value) == {"schema", "origin", "decoded_sha256", "bootstrap", "database_metadata_sha256"}
            and value["schema"] == SOURCE_MANIFEST_SCHEMA and value["origin"] == "backup_snapshot",
            "cluster_source_manifest_required")
    identity, databases = value["bootstrap"], value["database_metadata_sha256"]
    require(type(identity) is dict and set(identity) == {"oid", "name"}
            and type(identity["oid"]) is int and identity["oid"] == 10
            and type(identity["name"]) is str and NAME.fullmatch(identity["name"]), "cluster_source_bootstrap_rejected")
    require(type(value["decoded_sha256"]) is str and SHA.fullmatch(value["decoded_sha256"])
            and type(databases) is dict and {"postgres", "template1"} <= set(databases)
            and "template0" not in databases and 2 <= len(databases) <= 16
            and all(type(k) is str and NAME.fullmatch(k) and type(v) is str and SHA.fullmatch(v)
                    for k, v in databases.items()), "cluster_source_manifest_incomplete")
    return value


def protect_database_metadata(meta):
    """Resident catalog values become exact digests; never export setting values."""
    require(type(meta) is dict and set(meta) == METADATA_KEYS, "cluster_database_properties_unsupported")
    acl, settings = meta["acl"], meta["settings"]
    require(acl is None or type(acl) is list and len(acl) <= 128
            and all(type(v) is str and len(v) <= 1024 for v in acl), "cluster_database_acl_rejected")
    require(type(settings) is list and len(settings) <= 128, "cluster_database_settings_rejected")
    scopes = {}
    for row in settings:
        require(type(row) is list and len(row) == 2 and (row[0] is None or type(row[0]) is str and NAME.fullmatch(row[0]))
                and row[0] not in scopes and type(row[1]) is list and len(row[1]) <= 128,
                "cluster_database_settings_rejected")
        values = {}
        for item in row[1]:
            require(type(item) is str and len(item) <= 8192 and "=" in item, "cluster_database_settings_rejected")
            key = item.partition("=")[0]
            require(SETTING_KEY.fullmatch(key) and key.lower() not in FIXED_SETTINGS and key not in values,
                    "cluster_database_settings_rejected")
            values[key] = item  # Preserve the complete original key=value bytes; sort records only.
        scopes[row[0]] = values
    ordered = [[role, [values[k] for k in sorted(values)]] for role, values in sorted(scopes.items(), key=lambda x: x[0] or "")]
    return dict(meta, acl=None if acl is None else {"entries": len(acl), "sha256": digest(sorted(acl))},
                settings={"keys": [[role, sorted(values)] for role, values in sorted(scopes.items(), key=lambda x: x[0] or "")],
                          "sha256": digest(ordered)})


def target_locale(value):
    if value["schema"] == CONTRACT_SCHEMA:
        return "C.UTF-8"
    require(value["schema"] == BOUND_CONTRACT_SCHEMA, "cluster_contract_rejected")
    databases = value["oracle"]["databases"]
    locale = databases["postgres"]["metadata"]["collate"]
    require(type(locale) is str and locale in LOCALES and all(databases[n]["metadata"][k] == locale
            for n in ("postgres", "template1") for k in ("collate", "ctype")), "cluster_initdb_locale_rejected")
    return locale


def validate(value, decoded_sha256):
    bound = type(value) is dict and value.get("schema") == BOUND_CONTRACT_SCHEMA
    keys = {"schema", "source_kind", "provenance_sha256", "baseline_receipt_sha256", "oracle_source_sha256", "producer_major", "bootstrap_role", "oracle"}
    require(type(value) is dict and set(value) == keys | ({"source_manifest"} if bound else set())
            and value["schema"] == (BOUND_CONTRACT_SCHEMA if bound else CONTRACT_SCHEMA)
            and value["source_kind"] == "native_pg_dumpall" and type(value["producer_major"]) is int and value["producer_major"] == 15)
    require(type(value["bootstrap_role"]) is str and BOOTSTRAP.fullmatch(value["bootstrap_role"]))
    require(all(type(value[k]) is str and SHA.fullmatch(value[k]) for k in ("provenance_sha256", "baseline_receipt_sha256", "oracle_source_sha256"))
            and value["oracle_source_sha256"] == decoded_sha256)
    oracle = value["oracle"]
    require(type(oracle) is dict and set(oracle) == {"schema", "roles", "globals", "databases"}
            and oracle["schema"] == (BOUND_ORACLE_SCHEMA if bound else ORACLE_SCHEMA)
            and type(oracle["roles"]) is list and 0 < len(oracle["roles"]) <= 128
            and all(type(r) is str and NAME.fullmatch(r) for r in oracle["roles"])
            and len(oracle["roles"]) == len(set(oracle["roles"]))
            and type(oracle["globals"]) is str and SHA.fullmatch(oracle["globals"]))
    require(value["bootstrap_role"] not in oracle["roles"], "cluster_bootstrap_name_collision")
    databases = oracle["databases"]
    require(type(databases) is dict and {"postgres", "template1"} <= set(databases)
            and "template0" not in databases and 2 <= len(databases) <= 16)
    if bound:
        manifest = source_manifest(value["source_manifest"])
        require(manifest["decoded_sha256"] == decoded_sha256 and digest(manifest) == value["provenance_sha256"]
                and set(manifest["database_metadata_sha256"]) == set(databases)
                and manifest["bootstrap"]["name"] in oracle["roles"], "cluster_source_manifest_binding_rejected")
    for name, item in databases.items():
        require(type(name) is str and NAME.fullmatch(name) and type(item) is dict and set(item) == {"metadata", "schema", "data", "catalog"})
        require(all(type(item[k]) is str and SHA.fullmatch(item[k]) for k in ("schema", "data", "catalog")))
        meta = item["metadata"]
        require(type(meta) is dict and set(meta) == METADATA_KEYS and meta["owner"] in oracle["roles"]
                and meta["encoding"] == "UTF8" and type(meta["collate"]) is str and meta["collate"] == meta["ctype"]
                and meta["collate"] in (LOCALES if bound else {"C.UTF-8"})
                and meta["provider"] == "c" and meta["icu_locale"] is None and meta["tablespace"] == "pg_default"
                and (bound or meta["settings"] == []), "cluster_database_properties_unsupported")
        # Explicit support only for initdb's template1 CONNECT/owner ACL, bound
        # to its source owner. Every other non-default database ACL blocks.
        require(bound or meta["acl"] is None or name == "template1" and type(meta["acl"]) is list
                and all(type(x) is str for x in meta["acl"])
                and sorted(meta["acl"]) == sorted(["=c/" + meta["owner"], meta["owner"] + "=CTc/" + meta["owner"]]),
                "cluster_database_properties_unsupported")
        if bound:
            acl, settings = meta["acl"], meta["settings"]
            require(acl is None or type(acl) is dict and set(acl) == {"entries", "sha256"}
                    and type(acl["entries"]) is int and 0 <= acl["entries"] <= 128
                    and type(acl["sha256"]) is str and SHA.fullmatch(acl["sha256"]), "cluster_database_acl_rejected")
            require(type(settings) is dict and set(settings) == {"keys", "sha256"}
                    and type(settings["sha256"]) is str and SHA.fullmatch(settings["sha256"])
                    and type(settings["keys"]) is list and len(settings["keys"]) <= 128,
                    "cluster_database_settings_unbound")
            scopes = set()
            for row in settings["keys"]:
                require(type(row) is list and len(row) == 2 and (row[0] is None or row[0] in oracle["roles"])
                        and row[0] not in scopes and type(row[1]) is list and len(row[1]) <= 128
                        and all(type(k) is str and SETTING_KEY.fullmatch(k) and k.lower() not in FIXED_SETTINGS for k in row[1])
                        and len(row[1]) == len(set(row[1])), "cluster_database_settings_rejected")
                scopes.add(row[0])
            require(digest(meta) == manifest["database_metadata_sha256"][name], "cluster_database_manifest_mismatch")
        require(type(meta["connection_limit"]) is int and meta["connection_limit"] >= -1
                and meta["allow_connections"] is True and type(meta["is_template"]) is bool
                and all(meta[k] is None or type(meta[k]) is str and len(meta[k]) <= 1024 for k in ("comment", "collation_version")))
    if bound:
        target_locale(value)
    return value


def bootstrap(role, layout_guard, *, locale="C.UTF-8"):
    require(type(role) is str and BOOTSTRAP.fullmatch(role))
    require(type(locale) is str and locale in LOCALES, "cluster_initdb_locale_rejected")
    return ("set -euo pipefail\nexport PATH=/usr/local/bin:/usr/bin:/bin\numask 077\n"
            + layout_guard + "\n"
            + f'test "$POSTGRES_USER" = {role}\n'
            + f"printf '%s  %s\\n' {ENTRYPOINT_SHA256} /usr/local/bin/docker-entrypoint.sh | sha256sum -c - >/dev/null\n"
            + "source /usr/local/bin/docker-entrypoint.sh\n"
            + "export POSTGRES_INITDB_ARGS=''\nexport POSTGRES_DB=postgres\nunset POSTGRES_INITDB_WALDIR\n"
            + "docker_setup_env\ntest -z \"$DATABASE_ALREADY_EXISTS\"\ndocker_verify_minimum_env\n"
            + "docker_create_db_directories\n"
            + f"docker_init_database_dir --encoding=UTF8 --locale={locale} --auth-local=trust --auth-host=reject\n"
            + "exec postgres -D /var/lib/postgresql/data -c TimeZone=UTC -c listen_addresses='' "
              "-c unix_socket_directories=/run/postgresql -c shared_preload_libraries=''\n")


def psql(container_id, role, database):
    require(NAME.fullmatch(role) and NAME.fullmatch(database))
    return ["docker", "exec", "-i", container_id, "psql", "-X", "--quiet", "--no-password",
            "--host=/run/postgresql", "--username=" + role, "--dbname=" + database,
            "--set=ON_ERROR_STOP=1", "--set=ECHO=none", "--set=VERBOSITY=sqlstate", "--set=SHOW_CONTEXT=never"]


def sql(run, container_id, database, statement):
    result = run.command([*psql(container_id, run.bootstrap_role, database), "--tuples-only", "--no-align", "--command", statement],
                         timeout=run.remaining(30))
    require(result.returncode == 0, "cluster_sql_failed")
    return result.stdout.strip()


def query(run, container_id, database, statement):
    try:
        return json.loads(sql(run, container_id, database, "BEGIN READ ONLY; SET LOCAL search_path=pg_catalog; " + statement + "; COMMIT;"))
    except (TypeError, ValueError):
        raise retained.RestoreFailure("cluster_oracle_output_rejected") from None


INITDB_SQL = """SELECT json_build_object(
 'bootstrap',(SELECT json_build_array(oid::bigint,rolname) FROM pg_roles WHERE oid=10),
 'memberships',(SELECT json_agg(json_build_array(a.roleid::bigint,r.rolname,a.member::bigint,m.rolname,
 a.grantor::bigint,g.rolname,a.admin_option) ORDER BY a.roleid,a.member)
 FROM pg_auth_members a LEFT JOIN pg_roles r ON r.oid=a.roleid
 LEFT JOIN pg_roles m ON m.oid=a.member LEFT JOIN pg_roles g ON g.oid=a.grantor
 WHERE (a.roleid IN (3374,3375,3377) AND a.member=3373)
 OR (r.rolname IN ('pg_read_all_settings','pg_read_all_stats','pg_stat_scan_tables') AND m.rolname='pg_monitor'))
)"""
GLOBAL_SQL = """SELECT json_build_object(
 'roles',(SELECT json_agg(json_build_array(rolname,rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolcanlogin,
 rolreplication,rolbypassrls,rolconnlimit,rolvaliduntil,rolconfig,shobj_description(oid,'pg_authid')) ORDER BY rolname)
 FROM pg_roles WHERE rolname <> '__TASK__'),
 'memberships',(SELECT coalesce(json_agg(json_build_object('role',r.rolname,'member',m.rolname,
 'grantor',g.rolname,'admin_option',a.admin_option)
 ORDER BY r.rolname,m.rolname,g.rolname),'[]') FROM pg_auth_members a JOIN pg_roles r ON r.oid=a.roleid
 JOIN pg_roles m ON m.oid=a.member JOIN pg_roles g ON g.oid=a.grantor),
 'parameter_acl_count',(SELECT count(*) FROM pg_parameter_acl),
 'role_security_label_count',(SELECT count(*) FROM pg_shseclabel),
 'external_tablespace_count',(SELECT count(*) FROM pg_tablespace WHERE spcname NOT IN ('pg_default','pg_global')),
 'initdb',(""" + INITDB_SQL + "))"
DATABASE_SQL = """SELECT coalesce(json_object_agg(datname,value ORDER BY datname),'{}') FROM (
 SELECT d.datname,json_build_object('owner',pg_get_userbyid(d.datdba),'encoding',pg_encoding_to_char(d.encoding),
 'collate',d.datcollate,'ctype',d.datctype,'provider',d.datlocprovider,'icu_locale',d.daticulocale,
 'tablespace',t.spcname,'acl',d.datacl,'comment',shobj_description(d.oid,'pg_database'),
 'collation_version',d.datcollversion,'connection_limit',d.datconnlimit,'allow_connections',d.datallowconn,
 'is_template',d.datistemplate,'settings',(SELECT coalesce(json_agg(json_build_array(r.rolname,s.setconfig)
 ORDER BY s.setrole),'[]') FROM pg_db_role_setting s LEFT JOIN pg_roles r ON r.oid=s.setrole WHERE s.setdatabase=d.oid)) value
 FROM pg_database d JOIN pg_tablespace t ON t.oid=d.dattablespace WHERE d.datname <> 'template0'
) q"""
TASK_SQL = """SELECT json_build_object('task',(SELECT json_build_array(rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolcanlogin,
 rolreplication,rolbypassrls,rolconnlimit,rolvaliduntil,rolconfig) FROM pg_roles WHERE rolname='__TASK__'),
 'initdb',(""" + INITDB_SQL + "))"
# Compare each target's fixed initdb system objects before/after. Public schema
# and all application objects are covered independently by native pg_dump.
SYSTEM_SQL = """SELECT md5(json_build_array(
 (SELECT json_agg(json_build_array(n.nspname,c.relname,c.relkind,c.relowner,c.relacl) ORDER BY c.oid)
 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.oid<16384 AND n.nspname<>'public'),
 (SELECT json_agg(json_build_array(p.oid,p.proowner,p.proacl,p.prosrc,p.probin,p.proconfig,p.provolatile,p.prosecdef) ORDER BY p.oid)
 FROM pg_proc p WHERE p.oid<16384),
 (SELECT json_agg(json_build_array(n.oid,n.nspname,n.nspowner,n.nspacl) ORDER BY n.oid)
 FROM pg_namespace n WHERE n.oid<16384 AND n.nspname<>'public'),
 (SELECT json_agg(row_to_json(t) ORDER BY t.oid) FROM pg_type t WHERE t.oid<16384),
 (SELECT row_to_json(e) FROM pg_extension e WHERE extname='plpgsql'),
 (SELECT row_to_json(d) FROM pg_database d WHERE datname='template0')
)::text)"""
CATALOG_SQL = """SELECT json_build_object(
 'schemas',(SELECT json_agg(json_build_array(nspname,pg_get_userbyid(nspowner),nspacl) ORDER BY nspname)
 FROM pg_namespace WHERE nspname !~ '^pg_' AND nspname<>'information_schema'),
 'extensions',(SELECT json_agg(json_build_array(e.extname,e.extversion,
 CASE WHEN e.extname='plpgsql' AND n.nspname='pg_catalog' AND e.extowner=10
 AND e.extconfig IS NULL AND e.extcondition IS NULL THEN 'unchanged_initdb_bootstrap' ELSE pg_get_userbyid(e.extowner) END,
 n.nspname,e.extrelocatable,(SELECT array_agg(format('%I.%I',ns.nspname,c.relname) ORDER BY z.ordinality)
 FROM unnest(e.extconfig) WITH ORDINALITY z(id,ordinality) JOIN pg_class c ON c.oid=z.id
 JOIN pg_namespace ns ON ns.oid=c.relnamespace),e.extcondition) ORDER BY e.extname)
 FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace),
 'default_acls',(SELECT json_agg(json_build_array(pg_get_userbyid(d.defaclrole),n.nspname,d.defaclobjtype,d.defaclacl)
 ORDER BY pg_get_userbyid(d.defaclrole),n.nspname,d.defaclobjtype) FROM pg_default_acl d
 LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace))"""
SETTINGS_SQL = """SELECT json_build_array(current_setting('data_directory'),current_setting('config_file'),
 current_setting('hba_file'),current_setting('shared_preload_libraries'),current_setting('listen_addresses'),
 current_setting('unix_socket_directories'))"""
NATIVE_HASH_COMMAND = ('set -euo pipefail; pg_dump --no-password --host=/run/postgresql --username="$1" '
                       '--dbname="$2" --quote-all-identifiers "$3" | sha256sum')


def native_hash(run, container_id, database, section):
    require(section in ("--schema-only", "--data-only") and NAME.fullmatch(database))
    result = run.command(["docker", "exec", container_id, "/bin/bash", "-c", NATIVE_HASH_COMMAND,
                          "costflow-native-oracle", run.bootstrap_role, database, section], timeout=run.remaining(1200))
    require(result.returncode == 0, "cluster_native_oracle_failed")
    value = result.stdout.strip().split()
    require(len(value) == 2 and SHA.fullmatch(value[0]) and value[1] == "-", "cluster_oracle_output_rejected")
    return value[0]


def verify_initdb(value, bootstrap_role, *, diagnostics=None, source=None):
    if source is None:
        require(type(bootstrap_role) is str and BOOTSTRAP.fullmatch(bootstrap_role))
    else:
        require(bootstrap_role == source_manifest(source)["bootstrap"]["name"], "cluster_source_bootstrap_rejected")
    expected = {"bootstrap": [10, bootstrap_role], "memberships": [
        [oid, name, 3373, "pg_monitor", 10, bootstrap_role, False] for oid, name in INITDB_ROLES]}
    matched = digest(value) == digest(expected)
    if not matched and diagnostics is not None:
        try:
            diagnostics(expected, value)
        except Exception:
            pass  # Optional public diagnostics cannot replace the strict rejection.
    require(matched, "cluster_initdb_memberships_rejected")
    return digest({"schema": SOURCE_BASELINE_SCHEMA if source is not None else BASELINE_SCHEMA, "value": value})


def normalize_globals(value, bootstrap_role, *, source=None):
    require(type(value) is dict and set(value) == {"roles", "memberships", "parameter_acl_count",
            "role_security_label_count", "external_tablespace_count", "initdb"}, "cluster_oracle_output_rejected")
    if source is None:
        verify_initdb(value.get("initdb"), bootstrap_role)
    else:
        verify_initdb(value.get("initdb"), bootstrap_role, source=source)
    result = {k: v for k, v in value.items() if k != "initdb"}
    fixed = {(name, "pg_monitor") for _, name in INITDB_ROLES}
    seen, rows = set(), []
    require(type(result.get("memberships")) is list, "cluster_oracle_output_rejected")
    for row in result["memberships"]:
        require(type(row) is dict and set(row) == {"role", "member", "grantor", "admin_option"}
                and all(type(row[k]) is str for k in ("role", "member", "grantor"))
                and type(row["admin_option"]) is bool, "cluster_oracle_output_rejected")
        pair = (row["role"], row["member"])
        if pair in fixed:
            require(pair not in seen and row["grantor"] == bootstrap_role and row["admin_option"] is False,
                    "cluster_initdb_memberships_rejected")
            seen.add(pair)
            row = dict(row, grantor={"verified_initdb_bootstrap_oid": 10})
        rows.append(row)
    require(seen == fixed, "cluster_initdb_memberships_rejected")
    return dict(result, schema=GLOBAL_SCHEMA, memberships=rows)


def capture(run, container_id, excluded_role, *, details=None, manifest=None, source=False):
    require(BOOTSTRAP.fullmatch(excluded_role))
    require(type(source) is bool and (not source or manifest is not None), "cluster_source_manifest_required")
    if manifest is not None:
        source_manifest(manifest)
        require(details is None, "cluster_private_details_forbidden")
    # Source inventory must be complete before checking target-name non-collision.
    globals_ = query(run, container_id, "postgres", GLOBAL_SQL.replace("__TASK__", "" if source else excluded_role))
    require(type(globals_) is dict and globals_.get("parameter_acl_count") == 0
            and globals_.get("external_tablespace_count") == 0 and globals_.get("role_security_label_count") == 0,
            "cluster_globals_unsupported")
    globals_ = normalize_globals(globals_, run.bootstrap_role, source=manifest) if source else normalize_globals(globals_, run.bootstrap_role)
    if source:
        require(excluded_role not in [row[0] for row in globals_["roles"]], "cluster_bootstrap_name_collision")
    databases = query(run, container_id, "postgres", DATABASE_SQL)
    require(type(databases) is dict and 2 <= len(databases) <= 16, "cluster_database_scope_rejected")
    result = {"schema": BOUND_ORACLE_SCHEMA if manifest is not None else ORACLE_SCHEMA,
              "roles": sorted(row[0] for row in globals_["roles"]),
              "globals": digest(globals_), "databases": {}}
    if manifest is not None:
        require(set(databases) == set(manifest["database_metadata_sha256"]), "cluster_database_manifest_mismatch")
    public_observer = None
    if manifest is not None:
        try:
            public_observer = getattr(run, "_observe_public_bound_oracle", None)
        except Exception:
            pass
    public_catalogs = {} if public_observer is not None else None
    catalogs = {} if details is not None else None
    for name, meta in sorted(databases.items()):
        if manifest is not None:
            meta = protect_database_metadata(meta)
            if source:
                require(digest(meta) == manifest["database_metadata_sha256"][name], "cluster_database_manifest_mismatch")
        item = {"metadata": meta, "schema": native_hash(run, container_id, name, "--schema-only"),
                "data": native_hash(run, container_id, name, "--data-only")}
        catalog = query(run, container_id, name, CATALOG_SQL)
        result["databases"][name] = dict(item, catalog=digest(catalog))
        if public_catalogs is not None:
            public_catalogs[name] = catalog
        if catalogs is not None:
            catalogs[name] = dict(item, catalog=catalog)
    if details is not None:
        try:
            snapshot = dict(result, globals=globals_, databases=catalogs)
            details.update(snapshot if len(json.dumps(snapshot).encode()) <= 65536 else {"unavailable": True})
        except Exception:
            details.clear()
            details["unavailable"] = True
    # Only the fixed public run implements this observer. Pass the already
    # protected v3 oracle plus same-query catalogs for its fixed safe projection.
    # Private callers have no observer and collect no public_catalogs.
    if public_observer is not None:
        try:
            snapshot = json.dumps({"oracle": result, "catalogs": public_catalogs})
            if len(snapshot.encode()) <= 65536:
                copied = json.loads(snapshot)
                public_observer(copied["oracle"], catalogs=copied["catalogs"])
            else:
                public_observer(None)
        except Exception:
            pass  # Observation cannot change acceptance or prevent owned cleanup.
    return result


def baseline(run, container_id, *, initdb_diagnostics=None, source=None):
    # SYSTEM_SQL checks template0's shared pg_database row without connecting
    # to template0, which pristine initdb deliberately makes non-connectable.
    system = {db: sql(run, container_id, db, SYSTEM_SQL) for db in ("postgres", "template1")}
    value = query(run, container_id, "postgres", TASK_SQL.replace("__TASK__", run.bootstrap_role))
    proof = (verify_initdb(value["initdb"], run.bootstrap_role, diagnostics=initdb_diagnostics) if source is None
             else verify_initdb(value["initdb"], run.bootstrap_role, source=source))
    return {"schema": SOURCE_BASELINE_SCHEMA if source is not None else BASELINE_SCHEMA,
            "system": system, "task": digest(value["task"]), "initdb_memberships": proof}


def restore(run, container_id, source_fd, expected, before, *, oracle_diagnostics=None, manifest=None):
    require(type(run.bootstrap_role) is str and BOOTSTRAP.fullmatch(run.bootstrap_role), "cluster_target_bootstrap_rejected")
    if manifest is not None:
        source_manifest(manifest)
        require(oracle_diagnostics is None, "cluster_private_details_forbidden")
        require(expected.get("schema") == BOUND_ORACLE_SCHEMA, "cluster_oracle_contract_rejected")
    # Neither EOF nor native psql success establishes restoration completeness.
    result = run.command([*psql(container_id, run.bootstrap_role, "postgres"), "--file=-"],
                         stdin_fd=source_fd, timeout=run.remaining(1200))
    require(result.returncode == 0, "cluster_native_psql_failed")
    for name in ("postgres", "template1"):
        owner = expected["databases"][name]["metadata"]["owner"]
        require(NAME.fullmatch(owner))
        sql(run, container_id, "postgres", f'ALTER DATABASE "{name}" OWNER TO "{owner}"')
    require(baseline(run, container_id) == before, "cluster_initdb_baseline_changed")
    if manifest is not None:
        observed = capture(run, container_id, run.bootstrap_role, manifest=manifest)
    elif oracle_diagnostics is None:
        observed = capture(run, container_id, run.bootstrap_role)
    else:
        details = {}
        observed = capture(run, container_id, run.bootstrap_role, details=details)
        if observed != expected:
            try:
                oracle_diagnostics(details)
            except Exception:
                pass  # Diagnostics cannot replace the strict mismatch or prevent owned cleanup.
    require(observed == expected, "cluster_independent_oracle_mismatch")
    return {"independent_oracles_matched": True, "databases": len(expected["databases"]),
            "original_script_unmodified": True, "credentials_verified": False}

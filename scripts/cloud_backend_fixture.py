"""Preparation-only fixed public fixture; never a private restore admission.

Default CLI use is a pure plan. The explicit public run has no source, request,
SQL or path arguments. No run of this candidate has been qualified.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import stat
import sys
from pathlib import Path

from scripts import cloud_cluster_script as cluster
from scripts import cloud_disk_restore as cloud
from scripts import phase9_local_dump_restore as retained
from scripts.real_auth_rehearsal import RehearsalBlocked

MAX_BYTES = 1024**2
PUBLIC_RUN_PARENT = Path("/var/tmp")
CLUSTER_PHASE_SECONDS = 300
CLUSTER_TOTAL_SECONDS = 600
CLUSTER_CLEANUP_SECONDS = 90
# Both views address the root of the same newly owned volume. No mutation or repair.
SEED_SQL = """CREATE SCHEMA cf_backend_micro;
CREATE TABLE cf_backend_micro.sample (id smallint NOT NULL, label text NOT NULL);
INSERT INTO cf_backend_micro.sample VALUES (1, 'alpha'), (2, 'beta'), (3, 'gamma');
CREATE INDEX sample_label_idx ON cf_backend_micro.sample (label);
"""
# Only this literal SQL enters a new template0 database. Built-in plpgsql is a
# template0 baseline, not an extension created by this fixture.
READBACK_SQL = """WITH user_ns AS (
 SELECT oid,nspname FROM pg_namespace WHERE nspname NOT IN ('pg_catalog','information_schema','public')
 AND nspname NOT LIKE 'pg_toast%' AND nspname NOT LIKE 'pg_temp%'
), object_ns AS (
 SELECT oid FROM pg_namespace WHERE nspname NOT IN ('pg_catalog','information_schema')
 AND nspname NOT LIKE 'pg_toast%' AND nspname NOT LIKE 'pg_temp%'
)
SELECT json_build_object(
 'schemas',(SELECT json_agg(nspname ORDER BY nspname) FROM user_ns),
 'relations',(SELECT json_agg(json_build_array(n.nspname,c.relname,c.relkind) ORDER BY n.nspname,c.relname)
   FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.oid IN (SELECT oid FROM object_ns)),
 'columns',(SELECT json_agg(json_build_array(a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,a.attidentity,a.attgenerated) ORDER BY a.attnum)
   FROM pg_attribute a WHERE a.attrelid='cf_backend_micro.sample'::regclass AND a.attnum>0 AND NOT a.attisdropped),
 'rows',(SELECT json_agg(json_build_array(id,label) ORDER BY id) FROM
   (SELECT id,label FROM cf_backend_micro.sample ORDER BY id LIMIT 4) r),
 'indexes',(SELECT json_agg(pg_get_indexdef(i.indexrelid) ORDER BY i.indexrelid) FROM pg_index i
   JOIN pg_class c ON c.oid=i.indrelid WHERE c.relnamespace IN (SELECT oid FROM object_ns)),
 'routines',(SELECT count(*) FROM pg_proc WHERE pronamespace IN (SELECT oid FROM object_ns)),
 'triggers',(SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
   WHERE c.relnamespace IN (SELECT oid FROM object_ns)),
 'extensions',(SELECT json_agg(extname ORDER BY extname) FROM pg_extension),
 'external_objects',((SELECT count(*) FROM pg_foreign_server)+(SELECT count(*) FROM pg_foreign_data_wrapper)
   +(SELECT count(*) FROM pg_foreign_table)+(SELECT count(*) FROM pg_publication)+(SELECT count(*) FROM pg_subscription)
   +(SELECT count(*) FROM pg_event_trigger)),
 'extra_features',((SELECT count(*) FROM pg_constraint WHERE connamespace IN (SELECT oid FROM object_ns))
   +(SELECT count(*) FROM pg_attrdef d JOIN pg_class c ON c.oid=d.adrelid WHERE c.relnamespace IN (SELECT oid FROM object_ns))
   +(SELECT count(*) FROM pg_rewrite r JOIN pg_class c ON c.oid=r.ev_class WHERE c.relnamespace IN (SELECT oid FROM object_ns))
   +(SELECT count(*) FROM pg_inherits))
)::text;"""
EXPECTED = dict(schemas=["cf_backend_micro"], relations=[
    ["cf_backend_micro", "sample", "r"], ["cf_backend_micro", "sample_label_idx", "i"]],
    columns=[["id", "smallint", True, "", ""], ["label", "text", True, "", ""]],
    rows=[[1, "alpha"], [2, "beta"], [3, "gamma"]],
    indexes=["CREATE INDEX sample_label_idx ON cf_backend_micro.sample USING btree (label)"],
    routines=0, triggers=0, extensions=["plpgsql"], external_objects=0, extra_features=0)
DUMP_COMMAND = ("set -euo pipefail; pg_dump -U supabase_admin -d cf_micro_seed --format=custom "
                "--compress=0 --schema=cf_backend_micro | base64 -w0")


def preparation():
    bootstrap = cloud._bootstrap()
    startup = ["/bin/bash", "-c", bootstrap, "costflow-public-bootstrap", *cloud.IMAGE_STARTUP]
    # Retained startup hashes cap individual argv at 512 bytes. The complete
    # bootstrap is a separate canonical startup identity, never a v1 private pin.
    return dict(schema="costflow.cloud_public_fixture_preparation.v2", status="prepared_not_executed",
        fixture_sha256=hashlib.sha256(SEED_SQL.encode("ascii")).hexdigest(),
        bootstrap_sha256=hashlib.sha256(bootstrap.encode("ascii")).hexdigest(),
        candidate_startup_sha256=cloud.fingerprint(startup), public_defaults=dict(retained.SUPABASE_IMAGE_DEFAULTS),
        images=cloud._image_definitions(),
        maximum_compressed_bytes=MAX_BYTES, maximum_decoded_bytes=MAX_BYTES,
        backend_observation_scope="one_new_cluster_two_fresh_databases_one_owned_volume",
        cross_cluster_migration_qualified=False, pgdata_soft_budget_bytes=256 * cloud.MIB,
        pgdata_initialization_fit_qualified=False,
        public_volume_destination="/var/lib/postgresql", pgdata="/var/lib/postgresql/data",
        source_scope="compiled_public_fixture_only", ready=False, execution_supported=False,
        restore_admitted=False, backend_qualified=False, complete_recovery_qualified=False,
        application_restore_qualified=False, private_apply_qualified=False, storage_budget_qualified=False,
        aggregate_disk_hard_quota=False, controller_loss_cleanup_guaranteed=False,
        soft_disk_budget_overshoot_possible=True)


class _FixedFixtureRun(cloud._FixedPGRun):
    """Fixed public plan and micro roundtrip, with no private inputs."""

    def __init__(self, *, runner=None):
        self.public_run_root = None
        plan = preparation()
        request = {"image_id": None, "probe_image_id": None}
        limits = dict(request_sha256=cloud.fingerprint(plan), total_seconds=300, cleanup_seconds=90,
            pg_memory_bytes=768 * cloud.MIB, pids=64, pgdata_bytes=plan["pgdata_soft_budget_bytes"],
            disk_reserve_bytes=4 * 1024**3, inode_reserve=cloud.INODE_RESERVE)
        self._init_fixed_pg(request, limits, runner=runner)
        cloud.require(hashlib.sha256(self.bootstrap.encode("ascii")).hexdigest() == plan["bootstrap_sha256"],
                      "fixture_bootstrap_changed")

    def _prepare_run_root(self):
        root = PUBLIC_RUN_PARENT / ("costflow-public-fixture-" + self.run_id)
        cloud.require(root.parent.resolve() == root.parent, "cloud_run_parent_rejected")
        root.mkdir(mode=0o700)  # Exclusive: an existing directory or symlink is never adopted.
        self.public_run_root = self.owned_run_root = root
        return root

    def _roundtrip_public_dump(self, raw):
        cloud.require(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES and raw.startswith(b"PGDMP"),
                      "fixture_generated_dump_rejected")
        source = self.directory / "generated.dump"
        self.write_file(source, raw)
        binary_fd = os.open("/usr/bin/zstd", os.O_RDONLY | os.O_NOFOLLOW)
        try:
            binary_info = os.fstat(binary_fd)
            cloud.require(stat.S_ISREG(binary_info.st_mode) and binary_info.st_uid == 0
                and not binary_info.st_mode & 0o022 and 0 < binary_info.st_size <= 16 * cloud.MIB,
                "fixture_codec_rejected")
            codec_sha = self.hash_fd(binary_fd)
            for name, compress in (("generated.dump.zst", True), ("decoded.dump", False)):
                target = self.directory / name
                self.write_file(target, b"")
                del self.immutable_files[target]  # Owned partial output remains identity-bound for cleanup.
                with (os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW), "rb") as src,
                      os.fdopen(os.open(target, os.O_RDWR | os.O_NOFOLLOW), "r+b") as out):
                    cloud.require(_file_same(src.fileno(), source, self) and _file_same(out.fileno(), target, self),
                                  "fixture_owned_stream_changed")
                    kwargs = dict(binary_fd=binary_fd, maximum_bytes=MAX_BYTES,
                        timeout=math.ceil(self.remaining(30)), check_capacity=self.check_work,
                        child_observer=self.child_event, terminate_descendants=True)
                    if compress:
                        retained._bounded_zstd(src.fileno(), out.fileno(), compress=True, **kwargs)
                    else:
                        retained._bounded_decode(src.fileno(), out.fileno(), **kwargs)
                    cloud.require(_file_same(src.fileno(), source, self) and _file_same(out.fileno(), target, self),
                                  "fixture_owned_stream_changed")
                    self.immutable_files[target] = retained._diagnostic_file_identity(os.fstat(out.fileno()))
                cloud.require(0 < target.stat().st_size <= MAX_BYTES, "fixture_codec_output_rejected")
                source = target
            cloud.require(retained._diagnostic_file_identity(os.fstat(binary_fd)) == retained._diagnostic_file_identity(binary_info)
                and retained._diagnostic_file_identity(os.stat("/usr/bin/zstd", follow_symlinks=False)) == retained._diagnostic_file_identity(binary_info),
                "fixture_codec_changed")
            with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
                cloud.require(_file_same(stream.fileno(), source, self), "fixture_owned_stream_changed")
                cloud.require(stream.read(MAX_BYTES + 1) == raw, "fixture_roundtrip_mismatch")
            return dict(compressed_bytes=(self.directory / "generated.dump.zst").stat().st_size,
                decoded_bytes=len(raw), decoded_sha256=hashlib.sha256(raw).hexdigest(), codec_sha256=codec_sha)
        finally:
            os.close(binary_fd)


def _file_same(fd, path, run):
    current = retained._diagnostic_file_identity(os.fstat(fd))
    return (current == retained._diagnostic_file_identity(path.stat(follow_symlinks=False))
        and current == run.immutable_files.get(path, current)
        and cloud.file_identity(path) == run.identities[path])


CLUSTER_SOURCE_BOOTSTRAP = "cf_restore_" + "1" * 32
CLUSTER_TARGET_BOOTSTRAP = "cf_restore_" + "2" * 32
CLUSTER_DATABASES = ("cf_cluster_one", "cf_cluster_two")
CLUSTER_GLOBAL_SEED = """CREATE ROLE cf_owner NOLOGIN;
CREATE ROLE cf_reader NOLOGIN;
CREATE ROLE cf_member NOLOGIN;
GRANT cf_reader TO cf_member;
CREATE DATABASE cf_cluster_one OWNER cf_owner TEMPLATE template0;
CREATE DATABASE cf_cluster_two OWNER cf_owner TEMPLATE template0;
"""
CLUSTER_SEED_SQL = """SET ROLE cf_owner;
CREATE SEQUENCE public.sample_seq;
CREATE TABLE public.sample(id integer PRIMARY KEY DEFAULT nextval('public.sample_seq'),label text NOT NULL);
ALTER SEQUENCE public.sample_seq OWNED BY public.sample.id;
INSERT INTO public.sample(label) VALUES ('alpha'),('beta'),('gamma');
SELECT pg_catalog.setval('public.sample_seq',42,true);
GRANT USAGE ON SCHEMA public TO cf_reader;
REVOKE ALL ON public.sample FROM PUBLIC;
GRANT SELECT,UPDATE ON public.sample TO cf_reader;
REVOKE UPDATE ON public.sample FROM cf_reader;
GRANT USAGE,SELECT ON SEQUENCE public.sample_seq TO cf_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO cf_reader;
CREATE TABLE public.future_sample(id integer);
RESET ROLE;
"""
CLUSTER_READBACK_SQL = """SELECT json_build_array(
 (SELECT json_agg(json_build_array(id,label) ORDER BY id) FROM public.sample),
 (SELECT last_value FROM public.sample_seq),
 pg_get_userbyid((SELECT relowner FROM pg_class WHERE oid='public.sample'::regclass)),
 has_table_privilege('cf_reader','public.sample','SELECT'),
 has_table_privilege('cf_reader','public.sample','UPDATE'),
 has_table_privilege('cf_member','public.sample','SELECT'),
 has_table_privilege('cf_reader','public.future_sample','SELECT'))"""
CLUSTER_READBACK_EXPECTED = [[[1, "alpha"], [2, "beta"], [3, "gamma"]], 42, "cf_owner", True, False, True, True]
CLUSTER_DUMP_COMMAND = ('set -euo pipefail; pg_dumpall --no-password --host=/run/postgresql --username="$1" '
                        '--no-role-passwords --no-tablespaces --quote-all-identifiers | base64 -w0')

# One compiled public v3 sample. These are deliberately fake, public values;
# only their protected metadata digests enter the manifest/oracle/output.
BOUND_SOURCE_BOOTSTRAP = "supabase_admin"
BOUND_PG_NET_DATABASE = CLUSTER_DATABASES[0]
BOUND_CLUSTER_DUMP_COMMAND = ('set -euo pipefail; pg_dumpall --clean --if-exists --no-password '
    '--host=/run/postgresql --username="$1" --no-role-passwords --no-tablespaces --quote-all-identifiers | base64 -w0')
BOUND_EXTENSIONS = (
    ("pg_graphql", "1.5.11", "graphql"), ("pg_net", "0.14.0", "extensions"),
    ("pg_stat_statements", "1.10", "extensions"), ("pgcrypto", "1.3", "extensions"),
    ("pgjwt", "0.2.0", "extensions"), ("supabase_vault", "0.3.1", "vault"),
    ("uuid-ossp", "1.1", "extensions"))
PUBLIC_CATALOG_SCHEMAS = {"public", "extensions", "graphql", "graphql_public", "net", "vault", "pg_catalog"}
PUBLIC_CATALOG_ROLES = {BOUND_SOURCE_BOOTSTRAP, CLUSTER_TARGET_BOOTSTRAP, "cf_owner", "cf_reader", "cf_member",
                        "postgres", "service_role", "pg_database_owner", "unchanged_initdb_bootstrap"}
PUBLIC_CATALOG_VERSIONS = {version for _, version, _ in BOUND_EXTENSIONS} | {"1.0"}
PUBLIC_CATALOG_VALUES = PUBLIC_CATALOG_SCHEMAS | PUBLIC_CATALOG_ROLES | PUBLIC_CATALOG_VERSIONS | {"unknown", "r", "S", "f", "T", "n"}
BOUND_HOOK_ROOT = "/etc/postgresql-custom/extension-custom-scripts"
BOUND_HOOKS = {name: retained.SUPABASE_IMAGE_DEFAULTS["extension-custom-scripts/" + name]
               for name in ("before-create.sql", "supabase_vault/after-create.sql")}
BOUND_EXTENSION_SQL = "\n".join(
    f'CREATE EXTENSION IF NOT EXISTS "{name}" WITH SCHEMA "{schema}" VERSION \'{version}\';'
    for name, version, schema in BOUND_EXTENSIONS) + "\n"
BOUND_GLOBAL_SEED = CLUSTER_GLOBAL_SEED + """CREATE ROLE postgres NOLOGIN;
CREATE ROLE service_role NOLOGIN;
CREATE SCHEMA extensions AUTHORIZATION supabase_admin;
CREATE SCHEMA graphql AUTHORIZATION supabase_admin;
CREATE SCHEMA vault AUTHORIZATION supabase_admin;
""" + "\n".join(
    f"REVOKE ALL ON DATABASE {db} FROM PUBLIC;\n"
    f"GRANT CONNECT ON DATABASE {db} TO cf_reader;\n"
    f"GRANT TEMPORARY ON DATABASE {db} TO cf_reader;\n"
    f"REVOKE TEMPORARY ON DATABASE {db} FROM cf_reader;\n"
    f"ALTER DATABASE {db} SET app.settings.jwt_secret = 'COSTFLOW-PUBLIC-FAKE-JWT-DO-NOT-USE';\n"
    f"ALTER DATABASE {db} SET app.settings.jwt_aud = 'COSTFLOW-PUBLIC-FAKE-AUDIENCE';"
    for db in ("postgres", CLUSTER_DATABASES[1])) + "\n"
BOUND_VAULT_SQL = """INSERT INTO vault.secrets
 (id,name,description,secret,key_id,nonce,created_at,updated_at) VALUES
 ('11111111-1111-4111-8111-111111111111','costflow_public_fixture','public synthetic transport only',
 'COSTFLOW-PUBLIC-FAKE-CIPHERTEXT-NOT-ENCRYPTED',NULL,decode(repeat('00',16),'hex'),
 '2000-01-01T00:00:00Z','2000-01-01T00:00:00Z');
"""
BOUND_READBACK_SQL = """SELECT json_build_object(
 'extensions',(SELECT json_agg(json_build_array(e.extname,e.extversion,pg_get_userbyid(e.extowner),n.nspname)
 ORDER BY e.extname) FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace WHERE e.extname<>'plpgsql'),
 'vault_rows',(SELECT count(*) FROM vault.secrets),
 'vault_row_matches',(SELECT count(*)=1 FROM vault.secrets WHERE
 id='11111111-1111-4111-8111-111111111111' AND name='costflow_public_fixture'
 AND description='public synthetic transport only' AND secret='COSTFLOW-PUBLIC-FAKE-CIPHERTEXT-NOT-ENCRYPTED'
 AND key_id IS NULL AND nonce=decode(repeat('00',16),'hex')
 AND created_at='2000-01-01T00:00:00Z' AND updated_at='2000-01-01T00:00:00Z'),
 'hook_acls',json_build_array(
 has_schema_privilege('postgres','vault','USAGE WITH GRANT OPTION'),
 has_schema_privilege('service_role','vault','USAGE'),
 (SELECT bool_and(has_table_privilege('postgres',r,p||' WITH GRANT OPTION'))
 FROM unnest(ARRAY['vault.secrets','vault.decrypted_secrets']) r
 CROSS JOIN unnest(ARRAY['SELECT','DELETE','TRUNCATE','REFERENCES']) p),
 (SELECT bool_and(has_table_privilege('service_role',r,p))
 FROM unnest(ARRAY['vault.secrets','vault.decrypted_secrets']) r CROSS JOIN unnest(ARRAY['SELECT','DELETE']) p),
 (SELECT bool_and(NOT has_table_privilege('service_role',r,p))
 FROM unnest(ARRAY['vault.secrets','vault.decrypted_secrets']) r
 CROSS JOIN unnest(ARRAY['INSERT','UPDATE','TRUNCATE','REFERENCES']) p),
 (SELECT bool_and(has_function_privilege('postgres',p.oid,'EXECUTE WITH GRANT OPTION')
 AND has_function_privilege('service_role',p.oid,'EXECUTE')) AND count(*)=3
 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
 WHERE n.nspname='vault' AND p.proname IN ('create_secret','update_secret','_crypto_aead_det_decrypt'))))
"""
BOUND_READBACK_EXPECTED = dict(extensions=[[name, version, "supabase_admin", schema]
    for name, version, schema in BOUND_EXTENSIONS], vault_rows=1, vault_row_matches=True, hook_acls=[True] * 6)
BOUND_SETTINGS_SQL = """SELECT json_build_array(current_setting('session_preload_libraries'),
 current_setting('supautils.privileged_extensions'),current_setting('supautils.privileged_extensions_superuser'),
 current_setting('supautils.privileged_extensions_custom_scripts_path'),current_setting('pg_net.database_name'))"""


def _bound_bootstrap(role):
    cloud.require(role in (BOUND_SOURCE_BOOTSTRAP, CLUSTER_TARGET_BOOTSTRAP), "fixture_bootstrap_rejected")
    # Adapt this one compiled public source literal; the shared target builder
    # and every private/target BOOTSTRAP guard keep their cf_restore restriction.
    builder_role = CLUSTER_SOURCE_BOOTSTRAP if role == BOUND_SOURCE_BOOTSTRAP else role
    body = cluster.bootstrap(builder_role, cloud.LAYOUT_GUARD, locale="en_US.UTF-8")
    identity_check = f'test "$POSTGRES_USER" = {builder_role}\n'
    cloud.require(body.count(identity_check) == 1, "fixture_bootstrap_changed")
    body = body.replace(identity_check, f'test "$POSTGRES_USER" = {role}\n', 1)
    tail = "-c shared_preload_libraries=''\n"
    cloud.require(body.endswith(tail), "fixture_bootstrap_changed")
    checks = "".join(f"printf '%s  %s\\n' '{digest}' '{BOUND_HOOK_ROOT}/{name}' | sha256sum -c - >/dev/null\n"
                     for name, digest in BOUND_HOOKS.items())
    # Existing immutable image hooks only: no configuration copy, chmod, key
    # helper, extra mount, broad vendor preload list, or pg_net after hook.
    body = body.replace("source /usr/local/bin/docker-entrypoint.sh\n",
                        checks + "source /usr/local/bin/docker-entrypoint.sh\n", 1)
    return body[:-len(tail)] + (
        "-c shared_preload_libraries=pg_net -c session_preload_libraries=supautils "
        "-c pg_net.database_name=" + BOUND_PG_NET_DATABASE + " "
        "-c supautils.privileged_extensions='" + ",".join(name for name, _, _ in BOUND_EXTENSIONS) + "' "
        "-c supautils.privileged_extensions_superuser=supabase_admin "
        "-c supautils.privileged_extensions_custom_scripts_path=" + BOUND_HOOK_ROOT + "\n")


def cluster_preparation():
    """Fixed definition only; actual container qualification is a later task."""
    return dict(schema="costflow.public_cluster_script_fixture.v2", status="prepared_not_executed",
                contract_schema=cluster.CONTRACT_SCHEMA, oracle_schema=cluster.ORACLE_SCHEMA,
                source_bootstrap=CLUSTER_SOURCE_BOOTSTRAP, target_bootstrap=CLUSTER_TARGET_BOOTSTRAP,
                cluster_sequence=["new_source", "destroy_source", "new_target", "destroy_target"],
                application_databases=list(CLUSTER_DATABASES), rows_per_application_database=3,
                seed_sha256=cloud.fingerprint([CLUSTER_GLOBAL_SEED, CLUSTER_SEED_SQL]),
                dump_command_sha256=cloud.fingerprint(CLUSTER_DUMP_COMMAND),
                source_startup=cloud._runtime_identity(profile="pristine", bootstrap_role=CLUSTER_SOURCE_BOOTSTRAP),
                target_startup=cloud._runtime_identity(profile="pristine", bootstrap_role=CLUSTER_TARGET_BOOTSTRAP),
                independent_native_schema_data_oracles=True, execution_performed=False,
                execution_option="--run-fixed-public-cluster-fixture",
                public_limits=dict(total_seconds=CLUSTER_TOTAL_SECONDS, phase_seconds=CLUSTER_PHASE_SECONDS,
                    cleanup_seconds_per_phase=CLUSTER_CLEANUP_SECONDS, pg_memory_bytes=768 * cloud.MIB,
                    pgdata_soft_budget_bytes=512 * cloud.MIB, disk_reserve_bytes=4 * 1024**3,
                    inode_reserve=cloud.INODE_RESERVE),
                execution_supported=False, restore_admitted=False, complete_recovery_qualified=False,
                private_apply_qualified=False, real_container_execution_qualified=False)


class _PristineFixtureRun(_FixedFixtureRun):
    def __init__(self, role, *, runner=None):
        self.public_run_root = None
        self.owner, self.active_children, self.directory_identity = None, set(), None
        cloud.require(role in (CLUSTER_SOURCE_BOOTSTRAP, CLUSTER_TARGET_BOOTSTRAP), "fixture_bootstrap_rejected")
        limits = dict(request_sha256=cloud.fingerprint([cluster_preparation(), role]),
                      total_seconds=CLUSTER_PHASE_SECONDS, cleanup_seconds=CLUSTER_CLEANUP_SECONDS,
                      pg_memory_bytes=768 * cloud.MIB, pids=64, pgdata_bytes=512 * cloud.MIB,
                      disk_reserve_bytes=4 * 1024**3, inode_reserve=cloud.INODE_RESERVE)
        self._init_fixed_pg({"image_id": None, "probe_image_id": None}, limits, runner=runner,
                            clock=cloud.time.monotonic, profile="pristine", bootstrap_role=role)


def bound_cluster_preparation():
    plan = cluster_preparation()
    plan.update(schema="costflow.public_bound_cluster_script_fixture.v3",
                contract_schema=cluster.BOUND_CONTRACT_SCHEMA, oracle_schema=cluster.BOUND_ORACLE_SCHEMA,
                locale="en_US.UTF-8", source_capture=True, source_bootstrap=BOUND_SOURCE_BOOTSTRAP,
                extension_owner="supabase_admin",
                extensions=[list(row) for row in BOUND_EXTENSIONS], image_hooks=dict(BOUND_HOOKS),
                seed_sha256=cloud.fingerprint([BOUND_GLOBAL_SEED, CLUSTER_SEED_SQL, BOUND_EXTENSION_SQL, BOUND_VAULT_SQL]),
                dump_command_sha256=cloud.fingerprint(BOUND_CLUSTER_DUMP_COMMAND), pg_net_database=BOUND_PG_NET_DATABASE,
                execution_option="--run-fixed-public-bound-cluster-fixture",
                source_startup=cloud._runtime_identity(_bound_bootstrap(BOUND_SOURCE_BOOTSTRAP), profile="pristine"),
                target_startup=cloud._runtime_identity(_bound_bootstrap(CLUSTER_TARGET_BOOTSTRAP), profile="pristine"),
                vault_decryption_qualified=False, pg_stat_statements_statistics_qualified=False)
    return plan


def _public_catalog_projection(catalog):
    """Fixed public names only; ACLs/configuration/conditions are exact digests."""
    def known(value, allowed):
        return {"value": value} if (type(value) is str or value is None) and value in allowed else {
            "value": "unknown", "sha256": cluster.digest(value)}

    def summary(value):
        return {"is_null": value is None, "entries": len(value) if type(value) is list else 0 if value is None else None,
                "sha256": cluster.digest(value)}

    cloud.require(type(catalog) is dict and set(catalog) == {"extensions", "schemas", "default_acls"}
                  and all(v is None or type(v) is list and len(v) <= 128 for v in catalog.values()), "fixture_public_catalog_rejected")
    result = dict(extensions={}, schemas={}, default_acls=[], unknown_extensions=[], unknown_schemas=[])
    for row in catalog["extensions"] or []:
        cloud.require(type(row) is list and len(row) == 7, "fixture_public_catalog_rejected")
        name, version, owner, schema, relocatable, config, conditions = row
        item = dict(version=known(version, PUBLIC_CATALOG_VERSIONS), owner=known(owner, PUBLIC_CATALOG_ROLES),
                    schema=known(schema, PUBLIC_CATALOG_SCHEMAS), relocatable=relocatable if type(relocatable) is bool else known(relocatable, set()),
                    config_tables=summary(config), conditions=summary(conditions))
        if type(name) is str and name in {ext for ext, _, _ in BOUND_EXTENSIONS}:
            result["extensions"][name] = item
        else:
            result["unknown_extensions"].append(dict(name=known(name, set()), **item))
    for row in catalog["schemas"] or []:
        cloud.require(type(row) is list and len(row) == 3, "fixture_public_catalog_rejected")
        name, owner, acl = row
        item = dict(owner=known(owner, PUBLIC_CATALOG_ROLES), acl=summary(acl))
        if type(name) is str and name in PUBLIC_CATALOG_SCHEMAS:
            result["schemas"][name] = item
        else:
            result["unknown_schemas"].append(dict(name=known(name, set()), **item))
    for row in catalog["default_acls"] or []:
        cloud.require(type(row) is list and len(row) == 4, "fixture_public_catalog_rejected")
        owner, schema, kind, acl = row
        result["default_acls"].append(dict(owner=known(owner, PUBLIC_CATALOG_ROLES), schema=known(schema, PUBLIC_CATALOG_SCHEMAS | {None}),
            object_type=known(kind, {"r", "S", "f", "T", "n"}), acl=summary(acl)))
    return result


class _BoundFixtureRun(_PristineFixtureRun):
    def __init__(self, role, *, runner=None):
        self.public_run_root = None
        self._public_bound_oracle = {"unavailable": True}
        self.owner, self.active_children, self.directory_identity = None, set(), None
        body = _bound_bootstrap(role)
        limits = dict(request_sha256=cloud.fingerprint([bound_cluster_preparation(), role]),
                      total_seconds=CLUSTER_PHASE_SECONDS, cleanup_seconds=CLUSTER_CLEANUP_SECONDS,
                      pg_memory_bytes=768 * cloud.MIB, pids=64, pgdata_bytes=512 * cloud.MIB,
                      disk_reserve_bytes=4 * 1024**3, inode_reserve=cloud.INODE_RESERVE)
        self._init_fixed_pg({"image_id": None, "probe_image_id": None}, limits, runner=runner,
                            clock=cloud.time.monotonic, profile="pristine",
                            bootstrap_role=CLUSTER_SOURCE_BOOTSTRAP if role == BOUND_SOURCE_BOOTSTRAP else role,
                            bootstrap_locale="en_US.UTF-8")
        self.bootstrap_role = role
        self.bootstrap = body
        self.runtime_identity = cloud._runtime_identity(body, profile="pristine")

    def _observe_public_bound_oracle(self, value, *, catalogs=None):
        self._public_bound_oracle = {"unavailable": True}
        if (self.bootstrap_role in (BOUND_SOURCE_BOOTSTRAP, CLUSTER_TARGET_BOOTSTRAP)
                and type(value) is dict and value.get("schema") == cluster.BOUND_ORACLE_SCHEMA
                and type(value.get("globals")) is str and cluster.SHA.fullmatch(value["globals"])
                and set(value.get("databases", {})) == {"postgres", "template1", *CLUSTER_DATABASES}
                and all(type(item.get("catalog")) is str and cluster.SHA.fullmatch(item["catalog"])
                        and type(item["metadata"]["settings"]) is dict
                        and set(item["metadata"]["settings"]) == {"keys", "sha256"}
                        for item in value["databases"].values())
                and len(json.dumps(value).encode()) <= 65536):
            if catalogs is not None:
                cloud.require(type(catalogs) is dict and set(catalogs) == set(value["databases"]), "fixture_public_catalog_rejected")
                for db, item in value["databases"].items():
                    item["catalog_details"] = _public_catalog_projection(catalogs[db])
            if len(json.dumps(value).encode()) <= 65536:
                self._public_bound_oracle = value

    def _check_defaults(self):
        cloud.require(cluster.query(self, self.pg_id, "postgres", cluster.SETTINGS_SQL) == [
            "/var/lib/postgresql/data", "/var/lib/postgresql/data/postgresql.conf",
            "/var/lib/postgresql/data/pg_hba.conf", "pg_net", "", "/run/postgresql"], "cluster_bound_settings_rejected")
        cloud.require(cluster.query(self, self.pg_id, "postgres", BOUND_SETTINGS_SQL) == [
            "supautils", ",".join(name for name, _, _ in BOUND_EXTENSIONS), "supabase_admin", BOUND_HOOK_ROOT, BOUND_PG_NET_DATABASE],
            "cluster_bound_settings_rejected")


def _bound_source_baseline(run, *, diagnostics=None):
    """Pre-dump proof for this fixed public source, never a private identity API."""
    cloud.require(run.bootstrap_role == BOUND_SOURCE_BOOTSTRAP, "fixture_bootstrap_rejected")
    system = {db: cluster.sql(run, run.pg_id, db, cluster.SYSTEM_SQL) for db in ("postgres", "template1")}
    value = cluster.query(run, run.pg_id, "postgres", cluster.TASK_SQL.replace("__TASK__", BOUND_SOURCE_BOOTSTRAP))
    expected = {"bootstrap": [10, BOUND_SOURCE_BOOTSTRAP], "memberships": [
        [oid, name, 3373, "pg_monitor", 10, BOUND_SOURCE_BOOTSTRAP, False] for oid, name in cluster.INITDB_ROLES]}
    matched = cluster.digest(value["initdb"]) == cluster.digest(expected)
    if not matched and diagnostics is not None:
        try:
            diagnostics(expected, value["initdb"])
        except Exception:
            pass
    cloud.require(matched, "cluster_initdb_memberships_rejected")
    return dict(schema=cluster.SOURCE_BASELINE_SCHEMA, system=system, task=cluster.digest(value["task"]),
                initdb_memberships=cluster.digest({"schema": cluster.SOURCE_BASELINE_SCHEMA, "value": value["initdb"]}))


def _prepare_pristine_fixture(run, password):
    run.check_work(observe=False)
    run._bind_images()
    run.volume = run.owner.create_owned_volume()
    run.probe_id = run.create_container("probe", cloud.PROBE_IMAGE, run.request["probe_image_id"])
    run.docker("start", run.probe_id, monitor=False)
    run.observe_volume(require_empty=True)
    run.write_file(run.directory / "postgres.env", (
        "POSTGRES_USER=" + run.bootstrap_role + "\nPOSTGRES_DB=postgres\nPGDATA=/var/lib/postgresql/data\n"
        + "POSTGRES_PASSWORD=" + password + "\n").encode())
    run.pg_id = run.create_container("pg", retained.SUPABASE_DIAGNOSTIC_IMAGE, run.request["image_id"], startup=cloud.IMAGE_STARTUP)
    config = run.expected_config["pg"]
    run.runtime_identity["actual_argv_sha256"] = cloud.fingerprint(config["entrypoint"] + config["cmd"])
    run._check_public_layout()
    run.startup_observer = cloud._StartupObserver(run, password)
    run.wait_ready()
    run.startup_observer.finish()
    run._check_defaults()


def _public_cluster_seed(run, database, text, index, *, failure_report=None):
    # Diagnostics never accept private callers, arbitrary SQL or discovered DBs.
    fixed = {("postgres", 0): (CLUSTER_GLOBAL_SEED, BOUND_GLOBAL_SEED),
             (CLUSTER_DATABASES[0], 1): (CLUSTER_SEED_SQL,), (CLUSTER_DATABASES[1], 2): (CLUSTER_SEED_SQL,),
             ("postgres", 3): (BOUND_EXTENSION_SQL + BOUND_VAULT_SQL,), ("postgres", 4): (BOUND_EXTENSION_SQL,)}
    cloud.require(isinstance(run, (_PristineFixtureRun, _BoundFixtureRun)) and type(database) is str
                  and type(index) is int and type(text) is str and text in fixed.get((database, index), ())
                  and (failure_report is None or type(failure_report) is dict), "fixture_seed_scope_rejected")
    path = run.directory / ("public-seed-" + str(index) + ".sql")
    run.write_file(path, text.encode("ascii"))
    with path.open("rb") as source:
        result = run.command([*cluster.psql(run.pg_id, run.bootstrap_role, database),
                              "--set=VERBOSITY=default", "--file=-"],
                             stdin_fd=source.fileno(), timeout=run.remaining(30))
    if result.returncode != 0 and failure_report is not None:
        record = dict(schema="costflow.public_seed_failure.v1", seed_index=index, database=database,
                      returncode=result.returncode, status="unavailable", stdout="", stderr="", truncated=False)
        failure_report["seed_failure"] = record  # Retained before cleanup, even if formatting fails.
        try:
            redactions = getattr(getattr(run, "startup_observer", None), "redactions", ())
            fragments = {name: cloud._startup_excerpt((getattr(result, name) or "").encode("utf-8"),
                redactions=redactions, truncated=False) for name in ("stdout", "stderr")}
            # The existing sanitizer returns ASCII. Keep both streams when
            # large, with stderr priority and 4096 bytes combined after redaction.
            record["stderr"] = fragments["stderr"]["excerpt"][:4096 - min(2048, len(fragments["stdout"]["excerpt"]))]
            record["stdout"] = fragments["stdout"]["excerpt"][:4096 - len(record["stderr"])]
            record["truncated"] = any(fragments[name]["excerpt_truncated"]
                or len(record[name]) < len(fragments[name]["excerpt"]) for name in fragments)
            record["status"] = "captured"
        except Exception:
            pass  # Optional public diagnostics cannot replace primary or prevent cleanup.
    cloud.require(result.returncode == 0, "cluster_fixture_seed_failed")


def run_cluster_fixture(*, runner=None, bound=False):
    with cloud._cancel_signals():
        return _run_cluster_fixture(runner=runner, bound=bound)


def _public_oracle_diff(expected, observed, *, stage=None, bound=False):
    """Fixed public fixture paths/types only; no values or arbitrary key text."""
    report = dict(schema="costflow.public_oracle_diff.v1", status="unavailable", differences=[], truncated=False)
    if stage is not None and stage not in {
            "source_initdb_baseline", "source_baseline_recheck", "target_initdb_baseline"}:
        return report
    if stage is not None:
        report["stage"] = stage
    if bound and stage is not None:
        return report
    schema = cluster.BASELINE_SCHEMA if stage is not None else cluster.BOUND_ORACLE_SCHEMA if bound else cluster.ORACLE_SCHEMA
    if any(type(v) is not dict or v.get("schema") != schema or v.get("unavailable")
           for v in (expected, observed)):
        return report
    report["status"] = "different"
    allowed = cluster.METADATA_KEYS | set(CLUSTER_DATABASES) | {
        "schema", "roles", "globals", "databases", "postgres", "template1", "metadata", "data", "catalog",
        "memberships", "role", "member", "grantor", "admin_option", "schemas", "extensions", "default_acls",
        "parameter_acl_count", "role_security_label_count", "external_tablespace_count", "verified_initdb_bootstrap_oid"}
    if stage is not None:
        allowed = {"schema", "initdb", "bootstrap", "memberships"}
    elif bound:
        allowed |= {"entries", "sha256", "keys", "catalog_details", "owner", "version", "name", "value", "relocatable",
                    "conditions", "config_tables", "object_type", "acl", "is_null", "unknown_extensions", "unknown_schemas"}
        allowed |= PUBLIC_CATALOG_SCHEMAS | {name for name, _, _ in BOUND_EXTENSIONS}
    digest_paths = {"/globals"} | {f"/databases/{db}/{field}" for db in ("postgres", "template1", *CLUSTER_DATABASES)
        for field in ("schema", "data", "catalog", "metadata/acl/sha256", "metadata/settings/sha256")}
    missing, visits = object(), 0

    def typename(value):
        return {type(None): "null", bool: "boolean", int: "integer", float: "number", str: "string",
                list: "array", dict: "object"}.get(type(value), "missing" if value is missing else "unsupported")

    def add(path, kind, left, right):
        row = dict(path=path, kind=kind, expected_type=typename(left), observed_type=typename(right))
        if bound:
            # Existing oracle hashes remain literal hashes. Other mismatching
            # projected fields get a digest; no setting/comment/name value is exported.
            for name, value in (("expected_sha256", left), ("actual_sha256", right)):
                row[name] = (None if value is missing else value
                    if (path in digest_paths or "/catalog_details/" in path and path.endswith("/sha256"))
                    and type(value) is str and cluster.SHA.fullmatch(value) else cluster.digest(value))
            if "/catalog_details/" in path:
                for name, value in (("expected_value", left), ("actual_value", right)):
                    if (value is None or type(value) is bool or type(value) is int and 0 <= value <= 128
                            or type(value) is str and value in PUBLIC_CATALOG_VALUES):
                        row[name] = value
        report["differences"].append(row)
        if len(report["differences"]) > 16 or len(json.dumps(report, sort_keys=True).encode()) > 4096:
            report["differences"].pop()
            report["truncated"] = True

    def walk(left, right, path="", depth=0):
        nonlocal visits
        visits += 1
        if report["truncated"]:
            return
        if bound and left is not missing and right is not missing and cluster.digest(left) == cluster.digest(right):
            return  # Equal catalog subtrees must not spend the fixed visit/output budget.
        if visits > 512 or depth > 12:
            report["truncated"] = True
        elif left is missing or right is missing:
            add(path, "missing", left, right)
        elif type(left) is not type(right):
            add(path, "type", left, right)
        elif type(left) is dict:
            for key in sorted(left.keys() | right.keys()):
                if key not in allowed:
                    a, b = left.get(key, missing), right.get(key, missing)
                    if type(a) is not type(b) or a != b:
                        add(path + "/unexpected_key", "unexpected_key", a, b)
                else:
                    walk(left.get(key, missing), right.get(key, missing), path + "/" + key, depth + 1)
                if report["truncated"]:
                    break
        elif type(left) is list:
            if len(left) != len(right):
                add(path, "length", left, right)
            for index, (a, b) in enumerate(zip(left, right, strict=False)):
                walk(a, b, path + "/" + str(index), depth + 1)
                if report["truncated"]:
                    break
        elif left != right:
            add(path, "value", left, right)

    walk(expected, observed)
    return report


def _run_cluster_fixture(*, runner=None, bound=False):
    """Fixed public source only; runner=None uses the retained bounded backend."""
    cloud.require(type(bound) is bool, "fixture_mode_rejected")
    result = bound_cluster_preparation() if bound else cluster_preparation()
    result.update(status="blocked", primary_error=None, cleanup_error=None, cleanup={"complete": True, "errors": []}, clusters=[])
    stage = "qualification"
    current = None
    source_details = {}

    def diagnose(observed):
        result["oracle_diff"] = dict(schema="costflow.public_oracle_diff.v1", status="unavailable")
        result["oracle_diff"] = _public_oracle_diff(source_details, observed, **({"bound": True} if bound else {}))

    def diagnose_initdb(expected, observed):
        result["oracle_diff"] = dict(schema="costflow.public_oracle_diff.v1", status="unavailable", stage=stage)
        result["oracle_diff"] = _public_oracle_diff(
            dict(schema=cluster.BASELINE_SCHEMA, initdb=expected),
            dict(schema=cluster.BASELINE_SCHEMA, initdb=observed), stage=stage)

    try:
        cloud.require(runner is not cloud.subprocess.run, "fixture_unbounded_runner_rejected")
        finish = cloud.time.monotonic() + CLUSTER_TOTAL_SECONDS
        if runner is None:
            cloud.controller_limits()
        raw = expected = manifest = None
        previous = None
        for index, role in enumerate((BOUND_SOURCE_BOOTSTRAP if bound else CLUSTER_SOURCE_BOOTSTRAP, CLUSTER_TARGET_BOOTSTRAP)):
            stage = "source_prepare" if index == 0 else "target_prepare"
            # Source work/cleanup cannot spend the target cleanup reserve.
            phase_started = cloud.time.monotonic()
            phase_finish = min(phase_started + CLUSTER_PHASE_SECONDS, finish)
            cloud.require(phase_finish - phase_started > CLUSTER_CLEANUP_SECONDS + 5
                          and (index != 0 or phase_finish <= finish - CLUSTER_CLEANUP_SECONDS),
                          "cloud_deadline_exhausted")
            run_type = _BoundFixtureRun if bound else _PristineFixtureRun
            current = run_type.__new__(run_type)
            run_type.__init__(current, role, runner=runner)
            current.deadline = min(current.deadline, phase_finish)
            current.owner.deadline = current.deadline
            _prepare_pristine_fixture(current, retained._default_secret())
            identity = (current.run_id, current.pg_id, current.volume)
            cloud.require(previous is None or all(a != b for a, b in zip(previous, identity, strict=True)), "cluster_fixture_target_reused")
            phase = dict(status="blocked", execution_performed=True, primary_error=None, cleanup_error=None,
                         cleanup={"complete": True, "errors": []}, run_id=current.run_id,
                         runtime_identity=current.runtime_identity)
            result["execution_performed"] = True
            if index == 0:
                stage = "source_initdb_baseline"
                source_baseline = (_bound_source_baseline(current, diagnostics=diagnose_initdb) if bound else
                                   cluster.baseline(current, current.pg_id, initdb_diagnostics=diagnose_initdb))
                stage = "source_seed"
                _public_cluster_seed(current, "postgres", BOUND_GLOBAL_SEED if bound else CLUSTER_GLOBAL_SEED, 0, failure_report=result)
                for ordinal, db in enumerate(CLUSTER_DATABASES, 1):
                    _public_cluster_seed(current, db, CLUSTER_SEED_SQL, ordinal, failure_report=result)
                    cloud.require(cluster.query(current, current.pg_id, db, CLUSTER_READBACK_SQL) == CLUSTER_READBACK_EXPECTED,
                                  "cluster_fixture_source_oracle_failed")
                if bound:
                    stage = "source_extensions"
                    _public_cluster_seed(current, "postgres", BOUND_EXTENSION_SQL + BOUND_VAULT_SQL, 3, failure_report=result)
                    cloud.require(cluster.query(current, current.pg_id, "postgres", BOUND_READBACK_SQL)
                                  == BOUND_READBACK_EXPECTED, "cluster_bound_readback_rejected")
                else:
                    stage = "source_capture"
                    expected = cluster.capture(current, current.pg_id, CLUSTER_TARGET_BOOTSTRAP, details=source_details)
                stage = "source_baseline_recheck"
                cloud.require((_bound_source_baseline(current, diagnostics=diagnose_initdb) if bound else
                               cluster.baseline(current, current.pg_id, initdb_diagnostics=diagnose_initdb)) == source_baseline,
                              "cluster_fixture_source_baseline_changed")
                stage = "source_dump"
                encoded = current.docker("exec", current.pg_id, "/bin/bash", "-c", BOUND_CLUSTER_DUMP_COMMAND if bound else CLUSTER_DUMP_COMMAND,
                                         "costflow-public-pg-dumpall", role, seconds=120)
                raw = base64.b64decode(encoded, validate=True)
                cloud.require(0 < len(raw) <= 49152, "cluster_fixture_dump_limit")
                decoded_sha256 = hashlib.sha256(raw).hexdigest()
                if bound:
                    stage = "source_capture"
                    metadata = cluster.query(current, current.pg_id, "postgres", cluster.DATABASE_SQL)
                    cloud.require(set(metadata) == {"postgres", "template1", *CLUSTER_DATABASES}
                                  and all(meta["encoding"] == "UTF8" and meta["collate"] == meta["ctype"] == "en_US.UTF-8"
                                          for meta in metadata.values()), "cluster_bound_metadata_rejected")
                    for db in ("postgres", CLUSTER_DATABASES[1]):
                        meta = metadata[db]
                        fixed = dict(meta, acl=[meta["owner"] + "=CTc/" + meta["owner"], "cf_reader=c/" + meta["owner"]],
                            settings=[[None, ["app.settings.jwt_secret=COSTFLOW-PUBLIC-FAKE-JWT-DO-NOT-USE",
                                              "app.settings.jwt_aud=COSTFLOW-PUBLIC-FAKE-AUDIENCE"]]])
                        cloud.require(cluster.protect_database_metadata(meta) == cluster.protect_database_metadata(fixed),
                                      "cluster_bound_metadata_rejected")
                    manifest = cluster.source_manifest(dict(schema=cluster.SOURCE_MANIFEST_SCHEMA, origin="backup_snapshot",
                        decoded_sha256=decoded_sha256, bootstrap={"oid": 10, "name": role},
                        database_metadata_sha256={name: cluster.digest(cluster.protect_database_metadata(meta))
                                                  for name, meta in metadata.items()}))
                    # Actual native script hash and resident protected metadata,
                    # then full source inventory/proof through the v3 route.
                    expected = cluster.capture(current, current.pg_id, CLUSTER_TARGET_BOOTSTRAP, manifest=manifest, source=True)
                    source_details.update(current._public_bound_oracle)
                    # The real dump-bound manifest must verify exactly the
                    # same source baseline captured before any seed mutation.
                    cloud.require(cluster.baseline(current, current.pg_id, source=manifest) == source_baseline,
                                  "cluster_fixture_source_baseline_changed")
                    cluster.validate(dict(schema=cluster.BOUND_CONTRACT_SCHEMA, source_kind="native_pg_dumpall",
                        provenance_sha256=cluster.digest(manifest), source_manifest=manifest,
                        oracle_source_sha256=decoded_sha256, baseline_receipt_sha256=cluster.digest(source_baseline),
                        producer_major=15, bootstrap_role=CLUSTER_TARGET_BOOTSTRAP, oracle=expected), decoded_sha256)
                    result["source_manifest"] = manifest
                result["artifact"] = {"kind": "native_pg_dumpall", "bytes": len(raw),
                                      "sha256": decoded_sha256, "oracle_sha256": cloud.fingerprint(expected)}
                if not bound:
                    cluster.validate(dict(schema=cluster.CONTRACT_SCHEMA, source_kind="native_pg_dumpall",
                        provenance_sha256=cloud.fingerprint(cluster_preparation()), oracle_source_sha256=decoded_sha256,
                        baseline_receipt_sha256=cloud.fingerprint(source_baseline),
                        producer_major=15, bootstrap_role=CLUSTER_TARGET_BOOTSTRAP, oracle=expected), decoded_sha256)
                previous = identity
            else:
                stage = "target_restore"
                path = current.directory / "public-cluster.sql"
                current.write_file(path, raw)
                stage = "target_initdb_baseline"
                before = cluster.baseline(current, current.pg_id, initdb_diagnostics=diagnose_initdb)
                stage = "target_restore"
                with path.open("rb") as source:
                    phase["readback"] = cluster.restore(current, current.pg_id, source.fileno(), expected, before,
                                                        **({"manifest": manifest} if bound else {"oracle_diagnostics": diagnose}))
                if bound:
                    stage = "target_extension_noop"
                    cloud.require(cluster.query(current, current.pg_id, "postgres", BOUND_READBACK_SQL)
                                  == BOUND_READBACK_EXPECTED, "cluster_bound_readback_rejected")
                    _public_cluster_seed(current, "postgres", BOUND_EXTENSION_SQL, 4, failure_report=result)
                    cloud.require(cluster.capture(current, current.pg_id, role, manifest=manifest) == expected,
                                  "cluster_independent_oracle_mismatch")
                    phase["extension_if_not_exists_preserved_oracles"] = True
            phase["status"] = "observed_not_qualified"
            cloud._finish_owned_result(current, phase)
            result["clusters"].append(phase)
            current = None
            cloud.require(phase["cleanup"]["complete"], "cluster_fixture_phase_cleanup_failed")
        result["status"] = "public_bound_cluster_fixture_observed_not_qualified" if bound else "public_cluster_fixture_observed_not_qualified"
    except Exception as error:
        result["primary_error"] = cloud._error_record(error, stage)
        result["error_code"] = result["primary_error"]["code"]
        if bound and current is not None and result["error_code"] == "cluster_independent_oracle_mismatch":
            try:
                diagnose(current._public_bound_oracle)
            except Exception:
                pass  # A bounded public diff cannot replace the strict mismatch or cleanup.
    finally:
        if current is not None:
            cloud._finish_owned_result(current, result)
        if any(not phase["cleanup"]["complete"] for phase in result["clusters"]):
            result.update(status="blocked", cleanup_error={"stage": "cleanup", "code": "cluster_fixture_phase_cleanup_failed"},
                          cleanup={"complete": False, "errors": ["cluster_fixture_phase_cleanup_failed"]})
    return result


def run_fixed_fixture(*, runner=None):
    # The external supervisor must signal ONLY this controller on cancellation.
    # Attach clients use a separate session and are killed first during cleanup.
    with cloud._cancel_signals():
        return _run_fixed_fixture(runner=runner)


def _run_fixed_fixture(*, runner=None):
    result = preparation()
    result.update(status="blocked", execution_performed=False, cleanup={"complete": True, "errors": []})
    result.update(primary_error=None, cleanup_error=None, startup_diagnostics=None)
    run = None
    stage = "prepare"
    try:
        if runner is None:
            cloud.controller_limits()
        run = _FixedFixtureRun.__new__(_FixedFixtureRun)
        _FixedFixtureRun.__init__(run, runner=runner)
        stage = "bind_images"
        result["image_store"] = run._bind_images()
        result["image_bindings"] = run.image_bindings
        stage = "create_owned_resources"
        run.volume = run.owner.create_owned_volume()
        run.probe_id = run.create_container("probe", cloud.PROBE_IMAGE, run.request["probe_image_id"])
        run.docker("start", run.probe_id, monitor=False)
        run.observe_volume(require_empty=True)
        password = retained._default_secret()  # New local target only; no existing credential is read.
        run.write_file(run.directory / "postgres.env", ("POSTGRES_USER=supabase_admin\nPOSTGRES_DB=postgres\n"
            "PGDATA=/var/lib/postgresql/data\nPOSTGRES_PASSWORD=" + password + "\nPGPASSWORD=" + password + "\n").encode())
        run.pg_id = run.create_container("pg", retained.SUPABASE_DIAGNOSTIC_IMAGE, run.request["image_id"], startup=cloud.IMAGE_STARTUP)
        stage = "public_layout_preflight"
        result["layout_preflight"] = run._check_public_layout()
        stage = "postgres_startup"
        run.startup_observer = cloud._StartupObserver(run, password)
        result["execution_performed"] = True
        stage = "postgres_readiness"
        run.wait_ready()
        result["startup_diagnostics"] = run.startup_observer.finish()
        stage = "public_roundtrip"
        run._check_defaults()
        for database in ("cf_micro_seed", "cf_micro_restore"):
            retained._create_restore_database(runner=run.command, container_id=run.pg_id, database=database, timeout=run.remaining(15))
        run.docker("exec", run.pg_id, "psql", "-U", "supabase_admin", "-d", "cf_micro_seed",
                   "-XAtq", "--set=ON_ERROR_STOP=1", "--single-transaction", "--command", SEED_SQL)
        # This tighter 64KiB base64 capture cap also bounds the raw custom dump below 1MiB.
        encoded = run.docker("exec", run.pg_id, "/bin/bash", "-c", DUMP_COMMAND)
        raw = base64.b64decode(encoded, validate=True)
        result["artifact"] = run._roundtrip_public_dump(raw)
        path = run.directory / "decoded.dump"
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as archive:
            cloud.require(_file_same(archive.fileno(), path, run), "fixture_owned_stream_changed")
            restored = retained._restore_dump(runner=lambda argv, **kw: run.command(argv, stdin_fd=archive.fileno(), **kw),
                container_id=run.pg_id, database="cf_micro_restore", no_owner=False, no_acl=False, schemas=(),
                timeout=run.remaining(30), stdin_archive=True)
            cloud.require(restored.returncode == 0 and archive.tell() == len(raw), "fixture_restore_incomplete")
            cloud.require(_file_same(archive.fileno(), path, run), "fixture_owned_stream_changed")
        readback = json.loads(run.docker("exec", run.pg_id, "psql", "-U", "supabase_admin", "-d", "cf_micro_restore",
            "-XAtq", "--set=ON_ERROR_STOP=1", "--command", READBACK_SQL))
        cloud.require(cloud.canonical(readback) == cloud.canonical(EXPECTED), "fixture_readback_rejected")
        run._check_defaults()
        result["status"] = "public_fixture_observed_not_qualified"
    except (retained.RestoreFailure, RehearsalBlocked, OSError, ValueError, TypeError, KeyError) as error:
        result["primary_error"] = cloud._error_record(error, stage)
        result["error_code"] = result["primary_error"]["code"]
    finally:
        cloud._finish_owned_result(run, result)
    return result


def entry(argv, *, stdout, runner=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-fixed-public-fixture", action="store_true")
    parser.add_argument("--plan-cluster-script", action="store_true")
    parser.add_argument("--run-fixed-public-cluster-fixture", action="store_true")
    parser.add_argument("--plan-bound-cluster-script", action="store_true")
    parser.add_argument("--run-fixed-public-bound-cluster-fixture", action="store_true")
    args = parser.parse_args(argv)
    try:
        cloud.require(sum((args.run_fixed_public_fixture, args.plan_cluster_script,
                           args.run_fixed_public_cluster_fixture, args.plan_bound_cluster_script,
                           args.run_fixed_public_bound_cluster_fixture)) <= 1, "fixture_mode_rejected")
        if args.plan_bound_cluster_script:
            result = bound_cluster_preparation()
        elif args.run_fixed_public_bound_cluster_fixture:
            result = run_cluster_fixture(runner=runner, bound=True)
        elif args.run_fixed_public_cluster_fixture:
            result = run_cluster_fixture(runner=runner)
        else:
            result = cluster_preparation() if args.plan_cluster_script else run_fixed_fixture(runner=runner) if args.run_fixed_public_fixture else preparation()
    except (retained.RestoreFailure, RehearsalBlocked, OSError, ValueError, TypeError) as error:
        result = {"status": "blocked", "error_code": "fixture_backend_blocked" if isinstance(error, RehearsalBlocked) else "fixture_preparation_rejected",
                  "primary_error": cloud._error_record(error, "entry"),
                  "cleanup_error": {"stage": "entry", "code": "fixture_cleanup_not_reported"},
                  "ready": False, "restore_admitted": False, "execution_performed": False,
                  "private_apply_qualified": False, "backend_qualified": False,
                  "cross_cluster_migration_qualified": False,
                  "cleanup": {"complete": False, "errors": ["fixture_cleanup_not_reported"]}}
    stdout.write(json.dumps(result, sort_keys=True) + "\n")
    return 0 if result["status"] in ("prepared_not_executed", "public_fixture_observed_not_qualified",
                                     "public_cluster_fixture_observed_not_qualified",
                                     "public_bound_cluster_fixture_observed_not_qualified") else 2


if __name__ == "__main__":
    raise SystemExit(entry(sys.argv[1:], stdout=sys.stdout))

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
import time
from pathlib import Path

from scripts import cloud_disk_restore as cloud
from scripts import phase9_local_dump_restore as retained
from scripts.real_auth_rehearsal import RehearsalBlocked

MAX_BYTES = 1024**2
PG_IMAGE_ID = "sha256:8613ba8eab946dff6674a2db6aab75b80aa101da39035fe20f62b0c7591ab35d"
IMAGE_STARTUP = ["docker-entrypoint.sh", "postgres", "-D", "/etc/postgresql"]
CUSTOM_TMPFS = "rw,nosuid,nodev,noexec,size=16m,uid=105,gid=106,mode=0700"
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


def _bootstrap():
    """Only fixed, hash-bound public repository bytes; no host bind or key."""
    folder = retained.ROOT / "deployment/server-reference/vendor/supabase/pg15-image-defaults"
    lines = ["set -euo pipefail", "export PATH=/usr/local/bin:/usr/bin:/bin", "umask 077",
             'test "$(id -u):$(id -g)" = 105:106',
             'test -z "$(ls -A /etc/postgresql-custom)"']
    for relative, digest in retained.SUPABASE_IMAGE_DEFAULTS.items():
        source = folder / relative
        cloud.require(source.resolve() == source, "fixture_public_defaults_rejected")
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            before = os.fstat(fd)
            cloud.require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= 8192,
                          "fixture_public_defaults_rejected")
            raw = os.read(fd, 8193)
            cloud.require(hashlib.sha256(raw).hexdigest() == digest
                and retained._diagnostic_file_identity(before) == retained._diagnostic_file_identity(os.fstat(fd)),
                "fixture_public_defaults_rejected")
        finally:
            os.close(fd)
        target = "/etc/postgresql-custom/" + relative
        # Relative names come exclusively from the retained literal allowlist.
        lines += ["mkdir -p " + str(Path(target).parent),
                  "printf %s '" + base64.b64encode(raw).decode("ascii") + "' | base64 --decode > " + target,
                  "chmod 0400 " + target,
                  "printf '%s  %s\\n' '" + digest + "' '" + target + "' | sha256sum -c - >/dev/null"]
    lines.append('exec "$@"')
    return "\n".join(lines) + "\n"


def preparation():
    bootstrap = _bootstrap()
    startup = ["/bin/bash", "-c", bootstrap, "costflow-public-bootstrap", *IMAGE_STARTUP]
    # Retained startup hashes cap individual argv at 512 bytes. The complete
    # bootstrap is a separate canonical startup identity, never a v1 private pin.
    return dict(schema="costflow.cloud_public_fixture_preparation.v1", status="prepared_not_executed",
        fixture_sha256=hashlib.sha256(SEED_SQL.encode("ascii")).hexdigest(),
        bootstrap_sha256=hashlib.sha256(bootstrap.encode("ascii")).hexdigest(),
        candidate_startup_sha256=cloud.fingerprint(startup), public_defaults=dict(retained.SUPABASE_IMAGE_DEFAULTS),
        image=retained.SUPABASE_DIAGNOSTIC_IMAGE, image_id=PG_IMAGE_ID, probe_image=cloud.PROBE_IMAGE,
        maximum_compressed_bytes=MAX_BYTES, maximum_decoded_bytes=MAX_BYTES,
        backend_observation_scope="one_new_cluster_two_fresh_databases_one_owned_volume",
        cross_cluster_migration_qualified=False, pgdata_soft_budget_bytes=256 * cloud.MIB,
        pgdata_initialization_fit_qualified=False,
        source_scope="compiled_public_fixture_only", ready=False, execution_supported=False,
        restore_admitted=False, backend_qualified=False, complete_recovery_qualified=False,
        application_restore_qualified=False, private_apply_qualified=False, storage_budget_qualified=False,
        aggregate_disk_hard_quota=False, controller_loss_cleanup_guaranteed=False,
        soft_disk_budget_overshoot_possible=True)


class _FixedFixtureRun(cloud._CloudOwnedRun):
    """No private decoder, input directory, request, SQL or path parameters."""

    def __init__(self, *, runner=None):
        self.bootstrap = _bootstrap()
        plan = preparation()
        cloud.require(hashlib.sha256(self.bootstrap.encode("ascii")).hexdigest() == plan["bootstrap_sha256"],
                      "fixture_bootstrap_changed")
        request = {"image_id": PG_IMAGE_ID, "probe_image_id": None}
        limits = dict(request_sha256=cloud.fingerprint(plan), total_seconds=300, cleanup_seconds=90,
            pg_memory_bytes=768 * cloud.MIB, pids=64, pgdata_bytes=plan["pgdata_soft_budget_bytes"],
            disk_reserve_bytes=4 * 1024**3, inode_reserve=cloud.INODE_RESERVE)
        self._init_owned(request, limits, runner=runner)

    def _pg_runtime(self, startup):
        cloud.require(startup == IMAGE_STARTUP, "fixture_image_startup_rejected")
        return ["/bin/bash", "-c", self.bootstrap, "costflow-public-bootstrap", *IMAGE_STARTUP], {
            "/etc/postgresql-custom": CUSTOM_TMPFS}

    def _check_defaults(self):
        names = ["/etc/postgresql-custom/" + n for n in retained.SUPABASE_IMAGE_DEFAULTS]
        hashes = self.docker("exec", self.pg_id, "sha256sum", *names).splitlines()
        modes = self.docker("exec", self.pg_id, "stat", "--format=%a", *names).splitlines()
        cloud.require(hashes == [digest + "  " + name for name, digest in zip(names,
            retained.SUPABASE_IMAGE_DEFAULTS.values(), strict=True)] and modes == ["400"] * len(names),
            "fixture_default_readback_rejected")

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


def run_fixed_fixture(*, runner=None):
    result = preparation()
    result.update(status="blocked", execution_performed=False, cleanup={"complete": True, "errors": []})
    run = None
    try:
        if runner is None:
            cloud.controller_limits()
        run = _FixedFixtureRun.__new__(_FixedFixtureRun)
        _FixedFixtureRun.__init__(run, runner=runner)
        for image, key in ((retained.SUPABASE_DIAGNOSTIC_IMAGE, "image_id"), (cloud.PROBE_IMAGE, "probe_image_id")):
            image_id, _ = retained._image_provenance(runner=run.command, image=image, timeout=run.remaining(10))
            if key == "image_id":
                cloud.require(image_id == PG_IMAGE_ID, "fixture_cached_image_rejected")
            run.request[key] = image_id
            volumes = json.loads(run.docker("image", "inspect", "--format", "{{json .Config.Volumes}}", image))
            allowed = {"/var/lib/postgresql/data", "/tmp", "/run", "/etc/postgresql-custom"} if key == "image_id" else set()
            cloud.require(volumes is None or type(volumes) is dict and set(volumes) <= allowed,
                          "fixture_image_volume_rejected")
        config = json.loads(run.docker("image", "inspect", "--format", "{{json .Config}}", retained.SUPABASE_DIAGNOSTIC_IMAGE))
        cloud.require((config.get("Entrypoint") or []) + (config.get("Cmd") or []) == IMAGE_STARTUP,
                      "fixture_image_startup_rejected")
        run.volume = run.owner.create_owned_volume()
        run.probe_id = run.create_container("probe", cloud.PROBE_IMAGE, run.request["probe_image_id"])
        run.docker("start", run.probe_id, monitor=False)
        run.observe_volume(require_empty=True)
        password = retained._default_secret()  # New local target only; no existing credential is read.
        run.write_file(run.directory / "postgres.env", ("POSTGRES_USER=supabase_admin\nPOSTGRES_DB=postgres\n"
            "PGDATA=/var/lib/postgresql/data\nPOSTGRES_PASSWORD=" + password + "\nPGPASSWORD=" + password + "\n").encode())
        run.pg_id = run.create_container("pg", retained.SUPABASE_DIAGNOSTIC_IMAGE, PG_IMAGE_ID, startup=IMAGE_STARTUP)
        run.observe_volume(require_empty=True)
        run.docker("start", run.pg_id)
        result["execution_performed"] = True
        finish = run.clock() + min(120, run.remaining(120))
        while run.command(["docker", "exec", run.pg_id, "pg_isready", "-U", "supabase_admin", "-t", "1"], timeout=5).returncode:
            cloud.require(run.clock() < finish, "fixture_postgres_ready_timeout")
            time.sleep(0.2)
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
        # The backend's RuntimeError subtype is explicit; never export its text
        # or Docker stderr. finally still supplies the actual owned cleanup receipt.
        result["error_code"] = (error.error_code if isinstance(error, retained.RestoreFailure) else
            "fixture_backend_blocked" if isinstance(error, RehearsalBlocked) else "fixture_operation_failed")
    finally:
        if run is not None:
            try:
                result["cleanup"] = run.cleanup()
            except Exception:
                result["cleanup"] = {"complete": False, "errors": ["cloud_owned_cleanup_unverified"]}
            if not result["cleanup"]["complete"]:
                result.update(status="blocked", error_code="cloud_owned_cleanup_unverified")
    return result


def entry(argv, *, stdout, runner=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-fixed-public-fixture", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = run_fixed_fixture(runner=runner) if args.run_fixed_public_fixture else preparation()
    except (retained.RestoreFailure, RehearsalBlocked, OSError, ValueError, TypeError) as error:
        result = {"status": "blocked", "error_code": "fixture_backend_blocked" if isinstance(error, RehearsalBlocked) else "fixture_preparation_rejected",
                  "ready": False, "restore_admitted": False, "execution_performed": False,
                  "private_apply_qualified": False, "backend_qualified": False,
                  "cross_cluster_migration_qualified": False,
                  "cleanup": {"complete": False, "errors": ["fixture_cleanup_not_reported"]}}
    stdout.write(json.dumps(result, sort_keys=True) + "\n")
    return 0 if result["status"] in ("prepared_not_executed", "public_fixture_observed_not_qualified") else 2


if __name__ == "__main__":
    raise SystemExit(entry(sys.argv[1:], stdout=sys.stdout))

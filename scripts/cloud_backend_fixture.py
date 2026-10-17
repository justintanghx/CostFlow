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
import re
import signal
import stat
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from scripts import cloud_disk_restore as cloud
from scripts import phase9_local_dump_restore as retained
from scripts import real_auth_stack as stack
from scripts.real_auth_rehearsal import RehearsalBlocked

MAX_BYTES = 1024**2
PUBLIC_RUN_PARENT = Path("/var/tmp")
PG_CONFIG_DIGEST = "sha256:8613ba8eab946dff6674a2db6aab75b80aa101da39035fe20f62b0c7591ab35d"
IMAGE_STARTUP = ["docker-entrypoint.sh", "postgres", "-D", "/etc/postgresql"]
CUSTOM_TMPFS = "rw,nosuid,nodev,noexec,size=16m,uid=105,gid=106,mode=0700"
# Both views address the root of the same newly owned volume. No mutation or repair.
LAYOUT_PROBE = ('set -eu; test "$(id -u):$(id -g)" = 105:106; '
    "stat -c '%u:%g:%a' /work; "
    'if test -d /work && test ! -L /work; then echo directory; else echo rejected; fi; '
    'if test -w /work && test -x /work; then echo writable; else echo rejected; fi; '
    'if test ! -e /work/data && test ! -L /work/data; then echo absent; else echo present; fi')
LAYOUT_GUARD = '''fixture_layout_blocked() { printf '%s\\n' fixture_layout_guard_rejected >&2; exit 1; }
test "${PGDATA:-}" = /var/lib/postgresql/data || fixture_layout_blocked
test -d /var/lib/postgresql && test ! -L /var/lib/postgresql || fixture_layout_blocked
test "$(stat -c '%u:%g:%a' /var/lib/postgresql)" = 105:106:755 || fixture_layout_blocked
test -w /var/lib/postgresql && test -x /var/lib/postgresql || fixture_layout_blocked
test ! -e /var/lib/postgresql/data && test ! -L /var/lib/postgresql/data || fixture_layout_blocked
test "$(find /var/lib/postgresql -mindepth 1 -maxdepth 1 | wc -l)" -eq 0 || fixture_layout_blocked
'''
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
METADATA = "deployment/server-reference/vendor/cloud-fixture-image-metadata/"
OLD_METADATA = "docs/rehearsal/same-host-recovery-ci-proposal-20261003/"
IMAGE_RECORDS = {
    "pg": (retained.SUPABASE_DIAGNOSTIC_IMAGE,
        (METADATA + "postgres-index.json", "af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b", 1609),
        (OLD_METADATA + "linux-amd64.manifest.json", "caae3d066f437332d593011e3e7ecf78ab005ce9b89378efd53f97f0410563ad", 9392),
        (OLD_METADATA + "linux-amd64.config.json", PG_CONFIG_DIGEST[7:], 20164)),
    "probe": (cloud.PROBE_IMAGE,
        (METADATA + "busybox-manifest.json", "dc88b80842580654294472735332ec7c7789a4010ec9a68b69f9b88c19abede6", 608),
        (METADATA + "busybox-manifest.json", "dc88b80842580654294472735332ec7c7789a4010ec9a68b69f9b88c19abede6", 608),
        (METADATA + "busybox-config.json", "4b3c3c5fa628f793b84f999b8be30200339beb0a017e8546983af9766480029a", 462)),
}
IMAGE_FORMAT = ('{"Id":{{json .Id}},"RepoDigests":{{json .RepoDigests}},'
    '"Os":{{json .Os}},"Architecture":{{json .Architecture}},"RootFS":{{json .RootFS}},'
    '"Config":{"Entrypoint":{{json (index .Config "Entrypoint")}},"Cmd":{{json .Config.Cmd}},'
    '"Volumes":{{json (index .Config "Volumes")}}}}')
STORE_FORMAT = ('{"Driver":{{json .Driver}},"DriverStatus":{{json .DriverStatus}},'
                '"OSType":{{json .OSType}},"Architecture":{{json .Architecture}}}')
API_FORMAT = '{"Client":{{json .Client.APIVersion}},"Server":{{json .Server.APIVersion}}}'

# Public-only fixed projection: every field consumed by creation, isolation,
# typed identity and cleanup remains present. Never export raw inspect output.
CONTAINER_FORMAT = (
    '{"Id":{{json .Id}},"Name":{{json .Name}},"Image":{{json .Image}},"Platform":{{json .Platform}},'
    '"ImageManifestDescriptor":{{json (index . "ImageManifestDescriptor")}},'
    '"Config":{"Image":{{json .Config.Image}},"Labels":{{json .Config.Labels}},'
    '"User":{{json .Config.User}},"Entrypoint":{{json (index .Config "Entrypoint")}},'
    '"Cmd":{{json .Config.Cmd}},"Env":{{json .Config.Env}}},'
    '"HostConfig":{' + ','.join(
        '"' + key + '":{{json .HostConfig.' + key + '}}' for key in (
            "NetworkMode", "ReadonlyRootfs", "Privileged", "Memory", "MemorySwap", "NanoCpus", "PidsLimit",
            "CapDrop", "SecurityOpt", "PidMode", "IpcMode", "UTSMode", "UsernsMode", "CgroupnsMode")) + ','
    '"RestartPolicy":{"Name":{{json .HostConfig.RestartPolicy.Name}}},'
    '"LogConfig":{"Type":{{json .HostConfig.LogConfig.Type}}},' + ','.join(
        '"' + key + '":{{json (index .HostConfig "' + key + '")}}' for key in (
            "CapAdd", "Devices", "DeviceRequests", "VolumesFrom", "PortBindings", "Tmpfs")) + '},'
    '"Mounts":[{{range $i, $m := .Mounts}}{{if $i}},{{end}}'
    '{"Type":{{json $m.Type}},"Name":{{json (index $m "Name")}},'
    '"RW":{{json $m.RW}},"Destination":{{json $m.Destination}}}{{end}}],'
    '"NetworkSettings":{"Ports":{{json (index .NetworkSettings "Ports")}}},'
    '"State":{"Running":{{json .State.Running}},"Status":{{json .State.Status}},'
    '"ExitCode":{{json .State.ExitCode}},"OOMKilled":{{json .State.OOMKilled}}}}')


def _error_record(error, stage):
    code = (error.error_code if isinstance(error, retained.RestoreFailure) else
            "fixture_backend_blocked" if isinstance(error, RehearsalBlocked) else "fixture_operation_failed")
    record = {"stage": stage, "code": code}
    # Explicit fixed classifications only; never arbitrary exception/provider text.
    if isinstance(error, RehearsalBlocked) and str(error) in {
        "docker:command_failed", "docker:command_rejected", "docker:invalid_inspection",
        "image:container_shape_rejected", "image:container_binding_rejected",
        "image:descriptor_rejected", "cleanup:container_ownership", "cleanup:cloud_container_binding",
        "cleanup:container_id", "cleanup:startup_observer_ownership", "cleanup:startup_observer_remains",
        "cleanup:typed_image_binding_missing", "volume:unexpected_contents_retained",
        "runtime:interrupted",
    }:
        record["reason"] = str(error)
    return record


class _PublicFixtureOwner(stack.OwnedStack):
    def docker(self, *args, absent_ok=False):
        if args[:3] == ("rm", "--force", "--volumes"):
            info = self.inspect("container", args[-1])
            name = info.get("Name", "").removeprefix("/")
            labels = info.get("Config", {}).get("Labels", {})
            cloud.require(info.get("Id") == args[-1] and info.get("Name") == "/" + name
                and name in self.public_mounts and labels.get(stack.LABEL) == self.run_id
                and labels.get("com.costflow.restore.request_sha256") == self.named_volume_request_sha256,
                "fixture_cleanup_container_binding_rejected")
            stack.require_cloud_image_binding(info, self.cloud_image_expectations.get(name))
            expected = self.public_mounts[name]
            mounts = info.get("Mounts")
            cloud.require(info.get("Id") == args[-1] and expected is not None and type(mounts) is list
                and all(type(m) is dict and m.get("Type") in {"volume", "tmpfs"} for m in mounts),
                "fixture_cleanup_mount_binding_rejected")
            volumes = [m for m in mounts if m["Type"] == "volume"]
            cloud.require(len(volumes) == 1 and volumes[0].get("Name") == expected["volume"]
                and volumes[0].get("Destination") == expected["destination"] and volumes[0].get("RW") is True,
                "fixture_cleanup_mount_binding_rejected")
        return super().docker(*args, absent_ok=absent_ok)

    def stop_startup_observer(self, process, created):
        super().stop_startup_observer(process, created)
        self.observer_finished(process)

    def inspect(self, kind, name, *, absent_ok=False):
        if kind != "container":
            return super().inspect(kind, name, absent_ok=absent_ok)
        raw = self.docker("container", "inspect", "--format", CONTAINER_FORMAT, name, absent_ok=absent_ok)
        if raw is None:
            return None
        try:
            value = json.loads(raw)
            cloud.require(type(value) is dict, "fixture_container_projection_rejected")
            return value
        except (ValueError, TypeError):
            raise retained.RestoreFailure("fixture_container_projection_rejected") from None


def _startup_excerpt(raw, *, redactions, truncated):
    if type(raw) is tuple:
        parts = [_startup_excerpt(stream, redactions=redactions, truncated=truncated) for stream in raw]
        value = "\n".join(name + ":\n" + part["excerpt"] for name, part in zip(("stdout", "stderr"), parts, strict=True)
                          if part["excerpt"])
        return {"excerpt": value[:4096], "excerpt_truncated": len(value) > 4096 or any(p["excerpt_truncated"] for p in parts)}
    # Redact the full bounded buffer BEFORE selecting or truncating its excerpt.
    value = bytes(raw).decode("utf-8", errors="replace")
    value = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value)
    if truncated:
        value = re.sub(r"\x1b(?:\[[0-?]*[ -/]*)?$", "", value)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    for private in sorted(set(redactions), key=len, reverse=True):
        cloud.require(type(private) is str and len(private) >= 8, "fixture_startup_redaction_rejected")
        value = value.replace(private, "<redacted>")
        if truncated:
            for size in range(min(len(private) - 1, len(value)), 0, -1):
                if value.endswith(private[:size]):
                    value = value[:-size] + "<redacted>"
                    break
    value = re.sub(r"[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}", "<redacted-jwt>", value)
    value = re.sub(r"(?i)\b[a-z][a-z0-9+.-]{1,20}://[^\s<>\"']+", "<redacted-uri>", value)
    value = re.sub(r"(?im)\b(password|passwd|secret|token|apikey|api_key|authorization)\b"
                   r"[\"']?\s*[:=]\s*(?:\"[^\"\n]*(?:\"|$)|'[^'\n]*(?:'|$)|[^\s,;]+)", r"\1=<redacted>", value)
    value = re.sub(r"/[^\s<>\"'(){}\[\],;]+", "<redacted-path>", value)
    value = "".join(c if c in "\n\t" or 32 <= ord(c) <= 126 else "?" for c in value)
    return {"excerpt": value[:4096], "excerpt_truncated": truncated or len(value) > 4096}


class _PublicStartupObserver:
    """Drain attach pipes concurrently with readiness; only the owned CLI is killed."""

    def __init__(self, run, password):
        self.run, self.record, self.error = run, None, None
        self.process = self.created = self.thread = None
        self.thread_started = False
        self.stop_requested = threading.Event()
        run.check_work()
        state = run.checked_pg_state()  # Validate fixed ID and every existing isolation guard before attach.
        cloud.require(state["status"] == "created" and not state["running"], "fixture_postgres_already_started")
        cloud.require(len(run.active_children) < 2, "cloud_child_count_bound")
        command = ["docker", "--config", str(run.config), "--host", "unix:///var/run/docker.sock",
                   "start", "--attach", run.pg_id]
        self.redactions = (password, run.run_id, str(run.run_root), str(run.directory), str(run.config))
        self.seconds = min(stack.STARTUP_SECONDS, run.remaining(stack.STARTUP_SECONDS))
        run.startup_observer = self  # Publish before Popen or pending cancellation can unwind.
        def limits():
            stack.clear_child_signals()
            cloud.client_limits(stack.STARTUP_SECONDS)
        with stack.deferred_signals():
            run.postgres_start_attempted = True
            self.process = retained.subprocess.Popen(command,
                env=stack.clean_env() | {"COSTFLOW_AUTH_RUN_ID": run.run_id}, stdin=retained.subprocess.DEVNULL,
                stdout=retained.subprocess.PIPE, stderr=retained.subprocess.PIPE,
                start_new_session=True, cwd=retained.ROOT, preexec_fn=limits)
            run.postgres_start_dispatched = True
            run.owner.startup_observers.append((self.process, None))
            run.child_event("started", self.process)
            try:
                created = stack.psutil.Process(self.process.pid).create_time()
            except stack.psutil.NoSuchProcess:
                created = None
            run.owner.startup_observers[-1] = (self.process, created)
            self.created = created
        try:
            with stack.deferred_signals():
                self.thread = threading.Thread(target=self._collect, name="costflow-public-startup", daemon=True)
                self.thread.start()
                self.thread_started = True
        except (OSError, RuntimeError):
            # The CLI is already registered; owned cleanup still reaps it.
            self.error = {"stage": "startup_observer", "code": "fixture_startup_observer_start_failed"}
            raise retained.RestoreFailure("fixture_startup_observer_start_failed") from None

    def _stop(self):
        self.run.owner.stop_startup_observer(self.process, self.created)
        self.run.child_event("finished", self.process)

    def _collect(self):
        try:
            self.record = stack.collect_startup(self.process, stop=self._stop, redactions=self.redactions,
                maximum_seconds=self.seconds, stop_requested=self.stop_requested, summarize=_startup_excerpt)
            self.record.update(service="postgres", container_id=self.run.pg_id)
        except Exception as error:
            self.record = getattr(error, "costflow_startup_summary", None)
            self.error = _error_record(error, "startup_observer")

    def finish(self):
        self.stop_requested.set()
        if not self.thread_started:
            if self.process is not None:
                self._stop()
            self.record = {"service": "postgres", "container_id": self.run.pg_id,
                "captured_bytes": 0, "capture_limit": "collector_not_started", "excerpt": "",
                "excerpt_truncated": True, "observer_returncode": None if self.process is None else self.process.returncode}
            return self.record
        self.thread.join(timeout=6)  # Collector polls at 0.1s; existing precise kill/wait is bounded at 5s.
        cloud.require(not self.thread.is_alive(), "fixture_startup_observer_join_failed")
        cloud.require(self.error is None and self.record is not None, "fixture_startup_observer_failed")
        return self.record


def _public_json(record):
    relative, digest, size = record
    path = retained.ROOT / relative
    cloud.require(path.resolve() == path, "fixture_image_metadata_rejected")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        cloud.require(stat.S_ISREG(before.st_mode) and before.st_size == size <= 65536,
                      "fixture_image_metadata_rejected")
        raw = os.read(fd, size + 1)
        cloud.require(len(raw) == size and hashlib.sha256(raw).hexdigest() == digest
            and retained._diagnostic_file_identity(before) == retained._diagnostic_file_identity(os.fstat(fd)),
            "fixture_image_metadata_rejected")
        return json.loads(raw)
    finally:
        os.close(fd)


def _image_definitions():
    definitions = {}
    for kind, (reference, root_record, leaf_record, config_record) in IMAGE_RECORDS.items():
        root, leaf, config = (_public_json(r) for r in (root_record, leaf_record, config_record))
        target = dict(digest="sha256:" + root_record[1], size=root_record[2], mediaType=root["mediaType"])
        manifest = dict(digest="sha256:" + leaf_record[1], size=leaf_record[2], mediaType=leaf["mediaType"])
        cloud.require(reference.split("@", 1)[1] == target["digest"] and root["schemaVersion"] == leaf["schemaVersion"] == 2,
                      "fixture_image_metadata_chain_rejected")
        if kind == "pg":
            selected = [r for r in root["manifests"] if r.get("platform") == {"os": "linux", "architecture": "amd64"}]
            cloud.require(len(selected) == 1 and all(selected[0].get(k) == v for k, v in manifest.items()),
                          "fixture_image_metadata_chain_rejected")
        else:
            cloud.require(target == manifest, "fixture_image_metadata_chain_rejected")
        cloud.require(leaf["config"] == dict(digest="sha256:" + config_record[1], size=config_record[2],
                mediaType="application/vnd.oci.image.config.v1+json")
            and config["os"] == "linux" and config["architecture"] == "amd64"
            and config["rootfs"]["type"] == "layers"
            and len(config["rootfs"]["diff_ids"]) == len(leaf["layers"])
            and all(type(d) is str and retained.IMAGE_ID_RE.fullmatch(d) for d in config["rootfs"]["diff_ids"]),
            "fixture_image_metadata_chain_rejected")
        cfg = config["config"]
        definitions[kind] = dict(reference=reference, target=target, manifest=manifest,
            config_digest="sha256:" + config_record[1], rootfs={"Type": "layers", "Layers": config["rootfs"]["diff_ids"]},
            config={k: cfg.get(k) for k in ("Entrypoint", "Cmd", "Volumes")}, platform="linux/amd64")
    return definitions


def _image_store(info, api):
    cloud.require(type(info) is dict and type(api) is dict, "fixture_image_store_rejected")
    for key in ("Client", "Server"):
        value = api.get(key)
        cloud.require(type(value) is str and re.fullmatch(r"1\.[0-9]+", value)
            and int(value.split(".")[1]) >= 49, "fixture_docker_api_rejected")
    status = info.get("DriverStatus")
    cloud.require(info.get("OSType") == "linux" and info.get("Architecture") in ("amd64", "x86_64")
        and type(status) is list and all(type(row) is list and len(row) == 2
            and all(type(v) is str for v in row) for row in status), "fixture_image_store_rejected")
    markers = [row[1] for row in status if row[0] == "driver-type"]
    if markers == ["io.containerd.snapshotter.v1"] and info.get("Driver") == "overlayfs":
        return "containerd"
    cloud.require(not markers and info.get("Driver") in ("overlay2", "vfs"), "fixture_image_store_rejected")
    return "classic"


def _verify_image(definition, store, info, *, selected=False):
    cloud.require(type(info) is dict and store in ("classic", "containerd"), "fixture_image_identity_rejected")
    config = info.get("Config")
    if type(config) is dict:
        config = dict(config)
        # Only empty representations of these two bound optional fields agree.
        for key, empty in (("Entrypoint", []), ("Volumes", {})):
            if definition["config"][key] is None and config.get(key) == empty:
                config[key] = None
    expected = definition["config_digest"] if store == "classic" else definition["manifest" if selected else "target"]["digest"]
    cloud.require(store in ("classic", "containerd") and info.get("Id") == expected
        and type(info.get("RepoDigests")) is list and definition["reference"] in info["RepoDigests"]
        and info.get("Os") == "linux" and info.get("Architecture") == "amd64"
        and info.get("RootFS") == definition["rootfs"] and config == definition["config"],
        "fixture_image_identity_rejected")
    if store == "containerd":
        from scripts.real_auth_stack import require_descriptor
        require_descriptor(info.get("Descriptor"), definition["manifest" if selected else "target"])


def _bootstrap():
    """Only fixed, hash-bound public repository bytes; no host bind or key."""
    folder = retained.ROOT / "deployment/server-reference/vendor/supabase/pg15-image-defaults"
    lines = ["set -euo pipefail", "export PATH=/usr/local/bin:/usr/bin:/bin", "umask 077",
             'test "$(id -u):$(id -g)" = 105:106',
             LAYOUT_GUARD.rstrip(),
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
    return dict(schema="costflow.cloud_public_fixture_preparation.v2", status="prepared_not_executed",
        fixture_sha256=hashlib.sha256(SEED_SQL.encode("ascii")).hexdigest(),
        bootstrap_sha256=hashlib.sha256(bootstrap.encode("ascii")).hexdigest(),
        candidate_startup_sha256=cloud.fingerprint(startup), public_defaults=dict(retained.SUPABASE_IMAGE_DEFAULTS),
        images=_image_definitions(),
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


class _FixedFixtureRun(cloud._CloudOwnedRun):
    """No private decoder, input directory, request, SQL or path parameters."""

    def __init__(self, *, runner=None):
        self.public_run_root = None
        self.startup_observer = None
        self.postgres_start_attempted = self.postgres_start_dispatched = False
        self.pg_state = None
        self.bootstrap = _bootstrap()
        plan = preparation()
        cloud.require(hashlib.sha256(self.bootstrap.encode("ascii")).hexdigest() == plan["bootstrap_sha256"],
                      "fixture_bootstrap_changed")
        self.image_bindings = {}
        request = {"image_id": None, "probe_image_id": None}
        limits = dict(request_sha256=cloud.fingerprint(plan), total_seconds=300, cleanup_seconds=90,
            pg_memory_bytes=768 * cloud.MIB, pids=64, pgdata_bytes=plan["pgdata_soft_budget_bytes"],
            disk_reserve_bytes=4 * 1024**3, inode_reserve=cloud.INODE_RESERVE)
        self._init_owned(request, limits, runner=runner)
        # No resources have been created yet; the private owner's factory and
        # caller stay unchanged. Public owner commands cannot nest a probe while
        # attach + readiness already use the existing two-client allowance.
        self.owner = _PublicFixtureOwner({}, runner=self._owner_command,
            named_volume_request_sha256=limits["request_sha256"])
        self.owner.run_id, self.owner.deadline = self.run_id, self.deadline
        self.owner.observer_finished = lambda process: self.child_event("finished", process)
        self.owner.on_cleanup_failure = lambda error: _error_record(error, "owned_cleanup")
        self.owner.cloud_image_expectations = {}
        self.owner.cloud_image_expectations_required = True
        self.owner.public_mounts = {}

    def _prepare_run_root(self):
        root = PUBLIC_RUN_PARENT / ("costflow-public-fixture-" + self.run_id)
        cloud.require(root.parent.resolve() == root.parent, "cloud_run_parent_rejected")
        root.mkdir(mode=0o700)  # Exclusive: an existing directory or symlink is never adopted.
        self.public_run_root = root
        return root

    @stack.deferred_signals()
    def cleanup(self):
        observer_error = None
        if self.startup_observer is not None:
            try:
                self.startup_observer.finish()
            except Exception as error:
                observer_error = _error_record(error, "startup_observer_cleanup")
        result = super().cleanup()
        if observer_error is not None:
            result["complete"] = False
            result["errors"].append(observer_error["code"])
            result.setdefault("diagnostics", []).append(observer_error)
        if self.public_run_root is not None:
            record = {"path": str(self.public_run_root), "absent": False}
            result["resources"]["directories"] = [record]
            if result["complete"]:
                try:
                    cloud.require(cloud.private_directory(self.public_run_root) == getattr(self, "root_identity", None),
                                  "cloud_directory_identity_changed")
                    self.public_run_root.rmdir()  # Unknown files retain this task directory.
                    record["absent"] = True
                except (OSError, retained.RestoreFailure):
                    result["complete"] = False
                    result["errors"].append("fixture_temp_root_cleanup_failed")
        return result

    def _owner_command(self, argv, **kwargs):
        return self.command(argv, cloud_monitor=False, **kwargs)

    def checked_pg_state(self):
        info = self.owner.inspect("container", self.pg_id)
        self.verify_container(info, "pg", self.request["image_id"], self.limits["pg_memory_bytes"], self.limits["pids"])
        cloud.require(info["Id"] == self.pg_id == self.owner.cloud_container_ids[self.names["pg"]],
                      "fixture_postgres_identity_changed")
        state = info["State"]
        cloud.require(state.get("Status") in {"created", "running", "exited", "dead", "restarting", "paused", "removing"}
                      and type(state.get("Running")) is bool and type(state.get("ExitCode")) is int
                      and type(state.get("OOMKilled")) is bool, "fixture_postgres_state_rejected")
        self.pg_state = {"container_id": self.pg_id, "status": state["Status"], "running": state["Running"],
                         "exit_code": state["ExitCode"], "oom_killed": state["OOMKilled"]}
        return self.pg_state

    def wait_ready(self):
        finish = self.clock() + min(120, self.remaining(120))
        while True:
            self.check_work()
            state = self.checked_pg_state()
            cloud.require(state["status"] not in {"exited", "dead", "removing"}, "fixture_postgres_exited_before_ready")
            if self.startup_observer.error is not None:
                raise retained.RestoreFailure("fixture_startup_observer_failed")
            ready = self.command(["docker", "exec", self.pg_id, "pg_isready", "-U", "supabase_admin", "-t", "1"],
                                 timeout=5, cloud_monitor=False)
            state = self.checked_pg_state()
            cloud.require(state["status"] not in {"exited", "dead", "removing"}, "fixture_postgres_exited_before_ready")
            if ready.returncode == 0:
                cloud.require(state["running"] and state["status"] == "running", "fixture_postgres_state_rejected")
                return
            cloud.require(self.clock() < finish, "fixture_postgres_ready_timeout")
            time.sleep(0.2)

    def _create_image_options(self, kind):
        return ["--platform", "linux/amd64"]

    def _volume_destination(self, kind):
        return "/work" if kind == "probe" else "/var/lib/postgresql"

    def _check_public_layout(self):
        state = self.checked_pg_state()
        cloud.require(state["status"] == "created" and not state["running"], "fixture_postgres_already_started")
        # Copy-up must not import any existing contents, including an empty data
        # directory. Preserve the owner's unexpected-content retention marker.
        try:
            self.observe_volume(require_empty=True)
        except RehearsalBlocked as error:
            if str(error) == "volume:unexpected_initial_contents":
                raise retained.RestoreFailure("fixture_copy_up_target_not_empty") from None
            raise
        raw = self.docker("exec", self.probe_id, "sh", "-c", LAYOUT_PROBE, monitor=False)
        lines = raw.splitlines()
        cloud.require(len(lines) == 4, "fixture_layout_probe_rejected")
        cloud.require(lines[0] == "105:106:755", "fixture_volume_parent_owner_mode_rejected")
        cloud.require(lines[1] == "directory", "fixture_volume_parent_not_directory")
        cloud.require(lines[2] == "writable", "fixture_volume_parent_not_writable")
        if lines[3] == "present":
            try:
                self.owner.mark_owned_volume_empty(self.volume, mounted_name=self.volume, empty_entry_count=1)
            except RehearsalBlocked as error:
                if str(error) == "volume:unexpected_initial_contents":
                    raise retained.RestoreFailure("fixture_existing_pgdata_refused") from None
                raise
        cloud.require(lines[3] == "absent", "fixture_existing_pgdata_refused")
        return {"volume_destination": "/var/lib/postgresql", "parent_uid": 105, "parent_gid": 106,
                "parent_mode": "0755", "parent_writable": True, "pgdata": "/var/lib/postgresql/data", "pgdata_absent": True}

    def _register_image_expectation(self, kind, name, image_id):
        binding = self.image_bindings[kind]
        expected = binding["config_digest"] if binding["store"] == "classic" else binding["target"]["digest"]
        cloud.require(image_id == expected, "fixture_container_image_binding_rejected")
        # Separate copy survives any later readback failure or mutable run state.
        self.owner.cloud_image_expectations[name] = json.loads(json.dumps(binding))
        self.owner.public_mounts[name] = {"volume": self.volume, "destination": self._volume_destination(kind)}

    def verify_container(self, info, kind, image_id, memory, pids):
        from scripts.real_auth_stack import require_cloud_image_binding
        require_cloud_image_binding(info, self.image_bindings[kind])
        super().verify_container(info, kind, image_id, memory, pids)

    def _bind_images(self):
        store = _image_store(json.loads(self.docker("info", "--format", STORE_FORMAT)),
                             json.loads(self.docker("version", "--format", API_FORMAT)))
        definitions = _image_definitions()
        for kind, definition in definitions.items():
            fmt = IMAGE_FORMAT if store == "classic" else IMAGE_FORMAT[:-1] + ',"Descriptor":{{json .Descriptor}}}'
            info = json.loads(self.docker("image", "inspect", "--format", fmt, definition["reference"]))
            _verify_image(definition, store, info)
            if store == "containerd":
                selected = json.loads(self.docker("image", "inspect", "--platform", "linux/amd64", "--format", fmt, definition["reference"]))
                _verify_image(definition, store, selected, selected=True)
            binding = {k: definition[k] for k in ("reference", "target", "manifest", "config_digest", "platform")}
            binding["store"] = store
            self.image_bindings[kind] = binding
            self.request["image_id" if kind == "pg" else "probe_image_id"] = (
                binding["config_digest"] if store == "classic" else binding["target"]["digest"])
        return store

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


@contextmanager
def _public_cancel_signals():
    def interrupted(signum, frame):
        raise RehearsalBlocked("runtime:interrupted")
    watched = (signal.SIGINT, signal.SIGTERM)
    previous = {sig: signal.signal(sig, interrupted) for sig in watched}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def run_fixed_fixture(*, runner=None):
    # The external supervisor must signal ONLY this controller on cancellation.
    # Attach clients use a separate session and are killed first during cleanup.
    with _public_cancel_signals():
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
        run.pg_id = run.create_container("pg", retained.SUPABASE_DIAGNOSTIC_IMAGE, run.request["image_id"], startup=IMAGE_STARTUP)
        stage = "public_layout_preflight"
        result["layout_preflight"] = run._check_public_layout()
        stage = "postgres_startup"
        run.startup_observer = _PublicStartupObserver(run, password)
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
        result["primary_error"] = _error_record(error, stage)
        result["error_code"] = result["primary_error"]["code"]
    finally:
        if run is not None:
            result["postgres_start_attempted"] = getattr(run, "postgres_start_attempted", False)
            result["postgres_start_dispatched"] = getattr(run, "postgres_start_dispatched", False)
            result["execution_performed"] = result["execution_performed"] or result["postgres_start_dispatched"]
            try:
                result["cleanup"] = run.cleanup()
            except Exception as error:
                result["cleanup"] = {"complete": False, "errors": ["cloud_owned_cleanup_unverified"]}
                result["cleanup_error"] = _error_record(error, "cleanup")
            if getattr(run, "startup_observer", None) is not None:
                result["startup_diagnostics"] = run.startup_observer.record
                if run.startup_observer.error:
                    result["startup_observer_error"] = run.startup_observer.error
            if getattr(run, "pg_state", None) is not None:
                result["postgres_state"] = run.pg_state
            if not result["cleanup"]["complete"]:
                result["cleanup_error"] = result["cleanup_error"] or {
                    "stage": "cleanup", "code": "cloud_owned_cleanup_unverified",
                    "errors": result["cleanup"]["errors"]}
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
                  "primary_error": _error_record(error, "entry"),
                  "cleanup_error": {"stage": "entry", "code": "fixture_cleanup_not_reported"},
                  "ready": False, "restore_admitted": False, "execution_performed": False,
                  "private_apply_qualified": False, "backend_qualified": False,
                  "cross_cluster_migration_qualified": False,
                  "cleanup": {"complete": False, "errors": ["fixture_cleanup_not_reported"]}}
    stdout.write(json.dumps(result, sort_keys=True) + "\n")
    return 0 if result["status"] in ("prepared_not_executed", "public_fixture_observed_not_qualified") else 2


if __name__ == "__main__":
    raise SystemExit(entry(sys.argv[1:], stdout=sys.stdout))

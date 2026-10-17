"""Restore an exact local pg_dump into one disposable local Docker container.

Plan mode is the default and performs no Docker calls. Apply mode requires an
immutable ``repository@sha256:<digest>`` image reference, verifies the local
image provenance, creates one uniquely named loopback-only container, restores
the explicitly hashed dump, records sanitized evidence, and removes only the
container whose identity and ownership labels were verified by this run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
DIAGNOSTIC_INSTANCE = "lhins-aj1j9uqu"  # Code-only packet replaces this one identity default with None.
UTC = timezone.utc  # noqa: UP017 -- retained server Python3.10 has no datetime.UTC alias.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.staging_restore_binding import (  # noqa: E402
    CURRENT_RESTORE_VERSIONS,
    StagingBindingError,
    validate_recovery_coverage,
    validate_verifier,
)
from scripts.staging_restore_binding import (  # noqa: E402
    validate as validate_staging_binding,
)

DEFAULT_EVIDENCE_DIR = ROOT / "full_gate_out" / "local-dump-restore"
CONTAINER_PREFIX = "costflow-restore-"
FORBIDDEN_CONTAINER_NAME = "costflow-222-server-pg"
CONTAINER_PORT = "5432/tcp"
RESTORE_ROLE = "supabase_admin"
ADMIN_DATABASE = "postgres"
DEFAULT_RESTORE_DATABASE = "costflow_restore"
POSTGRES_INIT_COMPLETE_MARKER = "PostgreSQL init process complete; ready for start up."
POSTGRES_FINAL_READY_MARKER = "database system is ready to accept connections"
READY_ATTEMPTS = 90
READY_POLL_SECONDS = 1.0
DEFAULT_TIMEOUT_SECONDS = 900
DEFAULT_MEMORY_MIB = 1024
DEFAULT_CPUS = 1
RESOURCE_FORMAT = (
    "{{.HostConfig.Memory}}|{{.HostConfig.MemorySwap}}|"
    "{{.HostConfig.NanoCpus}}|{{.HostConfig.PidsLimit}}|"
    "{{.HostConfig.LogConfig.Type}}|"
    '{{index .HostConfig.LogConfig.Config "max-size"}}|'
    '{{index .HostConfig.LogConfig.Config "max-file"}}'
)
APPLICATION_RESTORE_EVIDENCE_TYPE = "costflow.application_restore_gate.v1"
IDENTITY_FORMAT = (
    '{{.Id}}|{{.Name}}|{{.Image}}|'
    '{{index .Config.Labels "costflow.restore.run_id"}}|'
    '{{index .Config.Labels "costflow.restore.dump_sha256"}}'
)
IMAGE_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
GIT_OID_RE = re.compile(r"^[0-9a-f]{40}$")
IMMUTABLE_IMAGE_RE = re.compile(
    r"^(?P<repository>[a-z0-9][a-z0-9._:/-]*)@sha256:(?P<digest>[0-9a-f]{64})$"
)
RUN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{7,62}$")
DATABASE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{64}$")
EXTENSION_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,62}$")
EXTENSION_VERSION_RE = re.compile(r"^[A-Za-z0-9_.+-]{1,64}$")
SETTING_VALUE_RE = re.compile(r"^[^\x00-\x1f\x7f]{0,256}$")
PORTABILITY_SETTINGS = frozenset({
    "server_encoding", "lc_collate", "lc_ctype", "TimeZone",
    "default_text_search_config", "standard_conforming_strings",
    "shared_preload_libraries", "wal_level", "max_connections",
})
METADATA_SQL = """
select json_build_object(
  'server_version', current_setting('server_version'),
  'server_version_num', current_setting('server_version_num')::integer,
  'database', current_database(),
  'role_count', (select count(*) from pg_roles),
  'schema_count', (select count(*) from information_schema.schemata),
  'table_count', (
    select count(*)
      from pg_class c
      join pg_namespace n on n.oid = c.relnamespace
     where c.relkind in ('r', 'p')
       and n.nspname not in ('pg_catalog', 'information_schema')
       and n.nspname not like 'pg_toast%'
  ),
  'extension_count', (select count(*) from pg_extension),
  'extensions', (
    select coalesce(json_agg(json_build_object(
      'name', e.extname, 'version', e.extversion, 'schema', n.nspname
    ) order by e.extname), '[]'::json)
      from pg_extension e join pg_namespace n on n.oid = e.extnamespace
  ),
  'settings', json_build_object(
    'server_encoding', current_setting('server_encoding'),
    'lc_collate', current_setting('lc_collate'),
    'lc_ctype', current_setting('lc_ctype'),
    'TimeZone', current_setting('TimeZone'),
    'default_text_search_config', current_setting('default_text_search_config'),
    'standard_conforming_strings', current_setting('standard_conforming_strings'),
    'shared_preload_libraries', current_setting('shared_preload_libraries'),
    'wal_level', current_setting('wal_level'),
    'max_connections', current_setting('max_connections')
  )
)::text;
""".strip()


class RestoreFailure(RuntimeError):
    """A sanitized, fail-closed restore failure."""

    def __init__(self, error_code: str) -> None:
        super().__init__(error_code)
        self.error_code = error_code


def _default_run_id() -> str:
    timestamp = datetime.now(UTC).strftime("%Y%m%dt%H%M%Sz").lower()
    return f"{timestamp}-{secrets.token_hex(4)}"


def _default_secret() -> str:
    return secrets.token_urlsafe(32)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _stream_summary(value: str | bytes | None) -> dict[str, Any]:
    if value is None:
        raw = b""
    elif isinstance(value, bytes):
        raw = value
    else:
        raw = value.encode("utf-8", errors="replace")
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def _command_summary(completed: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    stdout = _stream_summary(completed.stdout)
    stderr = _stream_summary(completed.stderr)
    return {
        "returncode": int(completed.returncode),
        "stdout_bytes": stdout["bytes"],
        "stdout_sha256": stdout["sha256"],
        "stderr_bytes": stderr["bytes"],
        "stderr_sha256": stderr["sha256"],
    }


def _restore_diagnostic_code(stderr: str | bytes | None) -> str:
    if stderr is None:
        normalized = ""
    elif isinstance(stderr, bytes):
        normalized = stderr.decode("utf-8", errors="replace").lower()
    else:
        normalized = stderr.lower()
    if "role" in normalized and "does not exist" in normalized:
        return "missing_role"
    if "already exists" in normalized:
        return "object_already_exists"
    if "must be member of role" in normalized:
        return "role_membership_required"
    if "permission denied" in normalized:
        return "permission_denied"
    return "unclassified"


def _restore_diagnostic_summary(stderr: str | bytes | None) -> str | None:
    if stderr is None:
        return None
    if isinstance(stderr, bytes):
        text = stderr.decode("utf-8", errors="replace")
    else:
        text = stderr
    if "pg_restore:" not in text.lower():
        return None
    headline = text.split("Command was:", 1)[0]
    headline = re.sub(r'"[^"\r\n]*"', '"<redacted>"', headline)
    headline = re.sub(r"'[^'\r\n]*'", "'<redacted>'", headline)
    headline = re.sub(
        r"postgres(?:ql)?://\S+", "postgresql://<redacted>", headline, flags=re.I
    )
    headline = re.sub(r"password=\S+", "password=<redacted>", headline, flags=re.I)
    return " ".join(headline.split())[:320]


def _server_diagnostic_code(logs: str | bytes | None) -> str:
    if logs is None:
        normalized = ""
    elif isinstance(logs, bytes):
        normalized = logs.decode("utf-8", errors="replace").lower()
    else:
        normalized = logs.lower()
    if "out of memory" in normalized or "oom" in normalized:
        return "out_of_memory"
    if "signal 11" in normalized or "segmentation fault" in normalized:
        return "segmentation_fault"
    if "signal 9" in normalized or "killed" in normalized:
        return "process_killed"
    if "panic" in normalized:
        return "postgres_panic"
    if "fatal" in normalized:
        return "postgres_fatal"
    return "unclassified"


def _server_diagnostic_summary(logs: str | bytes | None) -> str | None:
    if logs is None:
        return None
    if isinstance(logs, bytes):
        text = logs.decode("utf-8", errors="replace")
    else:
        text = logs
    markers = ("fatal:", "panic:", "terminated by signal", "out of memory")
    relevant = [
        line.strip()
        for line in text.splitlines()
        if any(marker in line.lower() for marker in markers)
    ]
    if not relevant:
        return None
    summary = " | ".join(relevant[-4:])
    summary = re.sub(r'"[^"\r\n]*"', '"<redacted>"', summary)
    summary = re.sub(r"'[^'\r\n]*'", "'<redacted>'", summary)
    summary = re.sub(
        r"postgres(?:ql)?://\S+", "postgresql://<redacted>", summary, flags=re.I
    )
    summary = re.sub(r"password=\S+", "password=<redacted>", summary, flags=re.I)
    return " ".join(summary.split())[:640]


def _run(
    runner: Callable[..., subprocess.CompletedProcess[str]],
    command: Sequence[str],
    *,
    timeout: int,
    env: Mapping[str, str] | None = None,
    input_data: bytes | None = None,
) -> subprocess.CompletedProcess[str]:
    argv = [str(part) for part in command]
    try:
        kwargs = {"check": False, "capture_output": True, "text": input_data is None,
                  "timeout": timeout, "env": None if env is None else dict(env)}
        if input_data is None:
            kwargs.update(encoding="utf-8", errors="replace")
        else:
            kwargs["input"] = input_data
        return runner(argv, **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise RestoreFailure("command_timed_out") from exc
    except OSError as exc:
        raise RestoreFailure("command_start_failed") from exc


def _validated_request(
    *,
    dump: Path,
    expected_sha256: str,
    image: str,
    database: str,
    run_id: str,
    apply: bool,
    no_owner: bool,
    no_acl: bool,
    schemas: Sequence[str],
    required_login_least_privilege_roles: Sequence[str],
    required_nologin_owner_roles: Sequence[str],
    required_restore_schemas: Sequence[str],
    verify_command: Sequence[str],
    application_restore_evidence_out: Path | None,
    expected_commit: str,
    expected_tree: str,
    expected_source_archive_sha256: str,
    expected_canonical_snapshot_sha256: str,
    expected_active_source_count: int,
    release_version: str = "2.2.2",
    required_extensions: Sequence[str] = (),
    required_settings: Sequence[str] = (),
) -> tuple[dict[str, Any], Path, Path | None]:
    runtime_requirements = _runtime_requirements(required_extensions, required_settings)
    image_match = IMMUTABLE_IMAGE_RE.fullmatch(image)
    if image_match is None:
        raise RestoreFailure("image_provenance_invalid")
    expected = str(expected_sha256 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise RestoreFailure("dump_sha256_invalid")
    if not DATABASE_RE.fullmatch(database):
        raise RestoreFailure("database_name_invalid")
    normalized_schemas = list(dict.fromkeys(str(schema).strip() for schema in schemas))
    if any(not DATABASE_RE.fullmatch(schema) for schema in normalized_schemas):
        raise RestoreFailure("schema_name_invalid")
    normalized_roles = list(
        dict.fromkeys(
            str(role).strip() for role in required_login_least_privilege_roles
        )
    )
    # Helpers use unquoted SQL identifiers; reject names PostgreSQL would fold.
    if any(
        not DATABASE_RE.fullmatch(role) or role != role.lower()
        for role in normalized_roles
    ):
        raise RestoreFailure("required_role_name_invalid")
    normalized_owner_roles = list(
        dict.fromkeys(str(role).strip() for role in required_nologin_owner_roles)
    )
    if any(
        not DATABASE_RE.fullmatch(role) or role != role.lower()
        for role in normalized_owner_roles
    ):
        raise RestoreFailure("required_owner_role_name_invalid")
    if set(normalized_roles).intersection(normalized_owner_roles):
        raise RestoreFailure("required_role_login_conflict")
    if RESTORE_ROLE in normalized_roles or RESTORE_ROLE in normalized_owner_roles:
        raise RestoreFailure("required_role_restore_executor_reserved")
    normalized_required_schemas = list(
        dict.fromkeys(str(schema).strip() for schema in required_restore_schemas)
    )
    if any(
        not DATABASE_RE.fullmatch(schema) for schema in normalized_required_schemas
    ):
        raise RestoreFailure("required_restore_schema_name_invalid")
    normalized_run_id = str(run_id or "").strip().lower()
    if RUN_ID_RE.fullmatch(normalized_run_id) is None:
        raise RestoreFailure("run_id_invalid")
    container_name = f"{CONTAINER_PREFIX}{normalized_run_id}"
    if container_name == FORBIDDEN_CONTAINER_NAME or len(container_name) > 128:
        raise RestoreFailure("container_name_invalid")
    binding = {
        "release_version": release_version,
        "commit": str(expected_commit or "").strip().lower(),
        "tree": str(expected_tree or "").strip().lower(),
        "source_archive_sha256": str(expected_source_archive_sha256 or "")
        .strip()
        .lower(),
        "canonical_snapshot_sha256": str(
            expected_canonical_snapshot_sha256 or ""
        )
        .strip()
        .lower(),
        "active_source_count": expected_active_source_count,
    }
    if GIT_OID_RE.fullmatch(binding["commit"]) is None:
        raise RestoreFailure("binding_commit_invalid")
    if GIT_OID_RE.fullmatch(binding["tree"]) is None:
        raise RestoreFailure("binding_tree_invalid")
    if re.fullmatch(r"[0-9a-f]{64}", binding["source_archive_sha256"]) is None:
        raise RestoreFailure("binding_source_archive_invalid")
    if re.fullmatch(r"[0-9a-f]{64}", binding["canonical_snapshot_sha256"]) is None:
        raise RestoreFailure("binding_canonical_snapshot_invalid")
    if binding["active_source_count"] != 30_685:
        raise RestoreFailure("binding_active_source_count_invalid")
    if release_version not in {"2.2.2", *CURRENT_RESTORE_VERSIONS}:
        raise RestoreFailure("binding_release_version_invalid")
    try:
        dump_path = dump.expanduser().resolve(strict=True)
    except OSError as exc:
        raise RestoreFailure("dump_not_found") from exc
    if not dump_path.is_file():
        raise RestoreFailure("dump_not_file")
    actual = _sha256_file(dump_path)
    command = [str(part) for part in verify_command]
    if command and command[0] == "--":
        command = command[1:]
    if any("\x00" in part for part in command):
        raise RestoreFailure("verification_command_invalid")
    evidence_path: Path | None = None
    if application_restore_evidence_out is not None:
        if not command:
            raise RestoreFailure("application_restore_command_required")
        try:
            evidence_path = application_restore_evidence_out.expanduser().resolve()
        except OSError as exc:
            raise RestoreFailure("application_restore_evidence_path_invalid") from exc
        if evidence_path.exists():
            raise RestoreFailure("application_restore_evidence_exists")
    command_digest = hashlib.sha256("\x00".join(command).encode("utf-8")).hexdigest()
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "apply" if apply else "plan",
        "status": "validating",
        "production_touched": False,
        "binding": binding,
        "dump": {
            "path": str(dump_path),
            "bytes": dump_path.stat().st_size,
            "expected_sha256": expected,
            "actual_sha256": actual,
        },
        "image": {
            "reference": image,
            "expected_digest": image_match.group("digest"),
            "local_image_id": None,
            "repo_digests": [],
            "provenance_verified": False,
        },
        "container": {
            "run_id": normalized_run_id,
            "name": container_name,
            "id": None,
            "loopback_binding": "127.0.0.1::5432",
            "host": None,
            "port": None,
            "ownership_verified": False,
        },
        "restore": {
            "database": database,
            "schema": normalized_schemas[0] if len(normalized_schemas) == 1 else None,
            "schemas": normalized_schemas,
            "executor_role": RESTORE_ROLE,
            "executor_role_superuser_verified": False,
            "platform_event_triggers_suspended": None,
            "platform_event_triggers_total": None,
            "platform_event_triggers_disabled": None,
            "required_login_least_privilege_roles": [
                {"role": role, "verified": False} for role in normalized_roles
            ],
            "required_nologin_owner_roles": [
                {"role": role, "verified": False} for role in normalized_owner_roles
            ],
            "required_restore_schemas": [
                {"schema": schema, "owner": RESTORE_ROLE, "verified": False}
                for schema in normalized_required_schemas
            ],
            "preserve_owner": not no_owner,
            "preserve_acl": not no_acl,
            "returncode": None,
            "stdout_bytes": 0,
            "stdout_sha256": hashlib.sha256(b"").hexdigest(),
            "stderr_bytes": 0,
            "stderr_sha256": hashlib.sha256(b"").hexdigest(),
        },
        "metadata": None,
        "runtime_requirements": runtime_requirements,
        "verification": {
            "requested": bool(command),
            "command_argc": len(command),
            "command_sha256": command_digest,
            "dsn_delivery": "environment_only",
            "environment_keys": [
                "COSTFLOW_RESTORE_DSN",
                "PGHOST",
                "PGPORT",
                "PGUSER",
                "PGPASSWORD",
                "PGDATABASE",
            ],
            "status": "pending" if command else "not_requested",
            "artifact_bytes": None,
            "artifact_sha256": None,
        },
        "cleanup": {"status": "not_started", "returncode": None},
    }
    if actual != expected:
        raise RestoreFailure("dump_sha256_mismatch")
    return manifest, dump_path, evidence_path


def _runtime_requirements(
    extensions: Sequence[str], settings: Sequence[str],
) -> dict[str, Any]:
    required_extensions: dict[str, dict[str, str]] = {}
    for specification in extensions:
        name, separator, remainder = specification.partition("=")
        version, schema_separator, schema = remainder.partition("@")
        if (not separator or not schema_separator or not EXTENSION_NAME_RE.fullmatch(name)
                or not EXTENSION_VERSION_RE.fullmatch(version)
                or not DATABASE_RE.fullmatch(schema) or name in required_extensions):
            raise RestoreFailure("required_extension_invalid")
        required_extensions[name] = {"name": name, "version": version, "schema": schema}
    required_settings: dict[str, str] = {}
    for specification in settings:
        name, separator, value = specification.partition("=")
        if (not separator or name not in PORTABILITY_SETTINGS
                or not SETTING_VALUE_RE.fullmatch(value) or (value and not value.isprintable())
                or name in required_settings
                or (not value and name != "shared_preload_libraries")):
            raise RestoreFailure("required_setting_invalid")
        required_settings[name] = value
    return {
        "status": "pending" if extensions or settings else "not_requested",
        "requirements_origin": "caller_supplied_not_source_verified",
        "extensions": list(required_extensions.values()),
        "settings": required_settings,
    }


def _verify_runtime_requirements(manifest: dict[str, Any]) -> None:
    requirements = manifest["runtime_requirements"]
    if requirements["status"] == "not_requested":
        return
    requirements["status"] = "failed"
    metadata = manifest["metadata"]
    if requirements["extensions"]:
        observed = metadata.get("extensions")
        if not isinstance(observed, list):
            raise RestoreFailure("portability_metadata_invalid")
        by_name: dict[str, dict[str, Any]] = {}
        for item in observed:
            if (not isinstance(item, dict) or not isinstance(item.get("name"), str)
                    or item["name"] in by_name
                    or not isinstance(item.get("version"), str)
                    or not isinstance(item.get("schema"), str)):
                raise RestoreFailure("portability_metadata_invalid")
            by_name[item["name"]] = item
        for expected in requirements["extensions"]:
            actual = by_name.get(expected["name"])
            if actual is None:
                raise RestoreFailure("required_extension_missing")
            if any(actual.get(key) != expected[key] for key in ("version", "schema")):
                raise RestoreFailure("required_extension_mismatch")
    if requirements["settings"]:
        observed = metadata.get("settings")
        if not isinstance(observed, dict):
            raise RestoreFailure("portability_metadata_invalid")
        for name, expected in requirements["settings"].items():
            if name not in observed:
                raise RestoreFailure("required_setting_missing")
            if not isinstance(observed[name], str):
                raise RestoreFailure("portability_metadata_invalid")
            if observed[name] != expected:
                raise RestoreFailure("required_setting_mismatch")
    requirements["status"] = "passed"


def _validate_application_restore_evidence(
    payload: str | None,
    *,
    output: Path,
    expected_binding: Mapping[str, Any] | None = None,
    expected_database: str | None = None,
) -> dict[str, Any]:
    rendered = payload or ""
    try:
        evidence = json.loads(rendered)
    except json.JSONDecodeError as exc:
        raise RestoreFailure("application_restore_evidence_invalid") from exc
    if (
        not isinstance(evidence, dict)
        or evidence.get("schema_version") != 1
        or evidence.get("evidence_type") != APPLICATION_RESTORE_EVIDENCE_TYPE
        or evidence.get("status") != "passed"
        or evidence.get("ready") is not True
    ):
        raise RestoreFailure("application_restore_evidence_invalid")
    if expected_binding is not None and expected_binding["release_version"] in CURRENT_RESTORE_VERSIONS:
        binding = evidence.get("binding")
        checks = evidence.get("checks")
        target = evidence.get("target")
        outcomes = evidence.get("child_outcomes")
        if (not isinstance(binding, dict) or any(binding.get(key) != expected_binding[key]
                for key in expected_binding if key != "active_source_count")
                or not isinstance(checks, dict) or not all(checks.get(key) is True for key in (
                    "business_verify_passed", "migration_rollback_succeeded",
                    "migration_reapply_succeeded", "migration_contract_pairs_equal", "same_instance"))
                or not isinstance(target, dict) or target.get("database") != expected_database
                or target.get("transport") != "loopback" or target.get("same_instance") is not True
                or evidence.get("execution_performed") is not True
                or evidence.get("migration_rehearsal") != "current-snapshot-086"
                or any(str(evidence.get(key) or "").casefold() == "unverified"
                       for key in ("acceptance_status", "terminal_status"))
                or not isinstance(outcomes, dict) or any(
                    not isinstance(outcomes.get(key), dict) or outcomes[key].get("returncode") != 0
                    or type(outcomes[key].get("returncode")) is not int
                    for key in ("business_verify", "migration_rollback_reapply"))):
            raise RestoreFailure("current_application_restore_binding_unverified")
    raw = rendered.encode("utf-8")
    try:
        artifact = output.read_bytes()
    except OSError as exc:
        raise RestoreFailure("application_restore_evidence_missing") from exc
    if artifact != raw:
        raise RestoreFailure("application_restore_evidence_mismatch")
    return {
        "artifact_bytes": len(artifact),
        "artifact_sha256": hashlib.sha256(artifact).hexdigest(),
    }


def _write_manifest(path: Path, manifest: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _image_provenance(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    image: str,
    timeout: int,
) -> tuple[str, list[str]]:
    image_id_result = _run(
        runner,
        ["docker", "image", "inspect", "--format", "{{.Id}}", image],
        timeout=timeout,
    )
    if image_id_result.returncode != 0:
        raise RestoreFailure("image_inspect_failed")
    image_id = (image_id_result.stdout or "").strip()
    if IMAGE_ID_RE.fullmatch(image_id) is None:
        raise RestoreFailure("image_id_invalid")
    digests_result = _run(
        runner,
        [
            "docker",
            "image",
            "inspect",
            "--format",
            "{{json .RepoDigests}}",
            image,
        ],
        timeout=timeout,
    )
    if digests_result.returncode != 0:
        raise RestoreFailure("image_inspect_failed")
    try:
        repo_digests = json.loads((digests_result.stdout or "").strip())
    except json.JSONDecodeError as exc:
        raise RestoreFailure("image_provenance_invalid") from exc
    if not isinstance(repo_digests, list) or any(
        not isinstance(item, str) for item in repo_digests
    ):
        raise RestoreFailure("image_provenance_invalid")
    if image not in repo_digests:
        raise RestoreFailure("image_provenance_mismatch")
    return image_id, sorted(repo_digests)


def _create_container(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    dump_path: Path,
    dump_sha256: str,
    image: str,
    container_name: str,
    run_id: str,
    password: str,
    timeout: int,
    memory_mib: int = DEFAULT_MEMORY_MIB,
    cpus: int = DEFAULT_CPUS,
    network_none: bool = False,
    pgdata_tmpfs_mib: int = 0,
    diagnostic_startup_argv: list[str] | None = None,
    diagnostic_image_defaults: dict[str, Path] | None = None,
    restore_components: dict | None = None,
) -> str:
    if network_none and (type(pgdata_tmpfs_mib) is not int or not 128 <= pgdata_tmpfs_mib <= 512):
        raise RestoreFailure("diagnostic_tmpfs_budget_invalid")
    with tempfile.TemporaryDirectory(prefix="costflow-restore-env-") as temp_dir:
        env_file = Path(temp_dir) / "postgres.env"
        env_file.write_text(
            (
                f"POSTGRES_USER={RESTORE_ROLE}\n"
                f"POSTGRES_DB={ADMIN_DATABASE}\n"
                f"POSTGRES_PASSWORD={password}\n"
                f"PGPASSWORD={password}\n"
                + ("PGDATA=/var/lib/postgresql/data\n" if network_none else "")
            ),
            encoding="utf-8",
            newline="\n",
        )
        os.chmod(env_file, 0o600)
        command = [
            "docker",
            "run",
            "--detach",
            "--pull",
            "never",
            "--name",
            container_name,
            "--label",
            f"costflow.restore.run_id={run_id}",
            "--label",
            f"costflow.restore.dump_sha256={dump_sha256}",
            "--memory",
            f"{memory_mib}m",
            "--memory-swap",
            f"{memory_mib}m",
            "--cpus",
            str(cpus),
            "--pids-limit",
            "256",
            "--log-driver",
            "json-file",
            "--log-opt",
            "max-size=2m",
            "--log-opt",
            "max-file=1",
            # The image's shell probe can orphan pg_isready when Docker times
            # it out during a database clone. PostgreSQL as PID 1 then mistakes
            # that child's exit 2 for a crashed backend and restarts the cluster.
            "--health-cmd",
            "exec pg_isready -U postgres -h localhost -t 1",
            "--health-timeout",
            "2s",
            "--env-file",
            str(env_file),
            "--mount",
            f"type=bind,source={dump_path},target=/restore/input.dump,readonly",
            image,
        ]
        if network_none:
            command[command.index("--log-driver") + 1] = "none"
            for _ in range(2):
                index = command.index("--log-opt")
                del command[index:index + 2]
            command[-1:-1] = [
                "--network", "none", "--read-only", "--restart", "no",
                "--label", "costflow.restore.same_host=true",
                "--tmpfs", f"/var/lib/postgresql/data:rw,nosuid,nodev,size={pgdata_tmpfs_mib}m",
                "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16m",
                "--tmpfs", "/run:rw,nosuid,nodev,size=16m",
                "--tmpfs", "/etc/postgresql-custom:rw,nosuid,nodev,size=16m",
            ]
            if diagnostic_startup_argv is None:
                raise RestoreFailure("diagnostic_intrinsic_expiry_required")
            command[-1:-1] = ["--entrypoint", "/usr/bin/timeout"]
            for relative, source in (diagnostic_image_defaults or {}).items():
                command[-1:-1] = ["--mount", f"type=bind,source={source},target=/etc/postgresql-custom/{relative},readonly"]
            if restore_components is not None:
                command[-1:-1] = ["--tmpfs", f"/recovery:rw,nosuid,nodev,noexec,size={restore_components['file_tmpfs_mib']}m,mode=0700"]
                for target, source in restore_components["binds"].items():
                    command[-1:-1] = ["--mount", f"type=bind,source={source},target={target},readonly"]
            if image == SUPABASE_DIAGNOSTIC_IMAGE:
                position = command.index("/etc/postgresql-custom:rw,nosuid,nodev,size=16m")
                command[position] += ",mode=0700,uid=105,gid=106"
            command.extend(diagnostic_startup_argv)
        else:
            command[-1:-1] = ["--publish", "127.0.0.1::5432"]
        completed = _run(runner, command, timeout=timeout)
    if completed.returncode != 0:
        raise RestoreFailure("container_create_failed")
    container_id = (completed.stdout or "").strip()
    if CONTAINER_ID_RE.fullmatch(container_id) is None:
        raise RestoreFailure("container_id_invalid")
    return container_id


def _verify_resource_limits(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    container_id: str,
    memory_mib: int,
    cpus: int,
    timeout: int,
    log_none: bool = False,
) -> None:
    template = RESOURCE_FORMAT if not log_none else (
        "{{.HostConfig.Memory}}|{{.HostConfig.MemorySwap}}|"
        "{{.HostConfig.NanoCpus}}|{{.HostConfig.PidsLimit}}|{{.HostConfig.LogConfig.Type}}"
    )
    completed = _run(
        runner, ["docker", "inspect", "--format", template, container_id], timeout=timeout
    )
    memory_bytes = memory_mib * 1024**2
    expected = f"{memory_bytes}|{memory_bytes}|{cpus * 10**9}|256|" + ("none" if log_none else "json-file|2m|1")
    if completed.returncode != 0 or (completed.stdout or "").strip() != expected:
        raise RestoreFailure("container_resource_limits_mismatch")


def _verify_container_identity(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    container_id: str,
    container_name: str,
    image_id: str,
    run_id: str,
    dump_sha256: str,
    timeout: int,
) -> None:
    completed = _run(
        runner,
        ["docker", "inspect", "--format", IDENTITY_FORMAT, container_id],
        timeout=timeout,
    )
    if completed.returncode != 0:
        raise RestoreFailure("container_identity_unavailable")
    parts = (completed.stdout or "").strip().split("|")
    expected = [container_id, f"/{container_name}", image_id, run_id, dump_sha256]
    if parts != expected:
        raise RestoreFailure("container_identity_mismatch")


def _loopback_port(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    container_id: str,
    timeout: int,
) -> int:
    completed = _run(
        runner,
        ["docker", "port", container_id, CONTAINER_PORT],
        timeout=timeout,
    )
    if completed.returncode != 0:
        raise RestoreFailure("container_port_unavailable")
    lines = [line.strip() for line in (completed.stdout or "").splitlines() if line.strip()]
    if len(lines) != 1:
        raise RestoreFailure("container_port_mismatch")
    match = re.fullmatch(r"127\.0\.0\.1:(\d{1,5})", lines[0])
    if match is None:
        raise RestoreFailure("container_port_mismatch")
    port = int(match.group(1))
    if not 1 <= port <= 65535:
        raise RestoreFailure("container_port_mismatch")
    return port


def _wait_ready(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    container_id: str,
    database: str,
    timeout: int,
    sleeper: Callable[[float], None],
    log_none: bool = False,
) -> tuple[int, dict[str, Any]]:
    last_summary: dict[str, Any] = {}
    for attempt in range(1, READY_ATTEMPTS + 1):
        init_logs = (subprocess.CompletedProcess([], 0, stdout="", stderr="") if log_none else
                     _run(runner, ["docker", "logs", "--tail", "200", container_id], timeout=timeout))
        combined_logs = (init_logs.stdout or "") + (init_logs.stderr or "")
        init_marker_index = combined_logs.rfind(POSTGRES_INIT_COMPLETE_MARKER)
        final_ready_index = combined_logs.lower().rfind(POSTGRES_FINAL_READY_MARKER)
        init_complete = init_logs.returncode == 0 and init_marker_index >= 0
        final_server_ready = log_none or init_complete and final_ready_index > init_marker_index
        completed = _run(
            runner,
            [
                "docker",
                "exec",
                container_id,
                "pg_isready",
                "-U",
                RESTORE_ROLE,
                "-d",
                database,
                *(["-h", "127.0.0.1", "-t", "1"] if log_none else []),
            ],
            timeout=timeout,
        )
        last_summary = _command_summary(completed)
        last_summary["init_complete"] = init_complete
        last_summary["final_server_ready"] = final_server_ready
        last_summary["container_log"] = _command_summary(init_logs)
        if final_server_ready and completed.returncode == 0:
            return attempt, last_summary
        if attempt < READY_ATTEMPTS:
            sleeper(READY_POLL_SECONDS)
    raise RestoreFailure("container_not_ready")


def _restore_dump(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    container_id: str,
    database: str,
    no_owner: bool,
    no_acl: bool,
    schemas: Sequence[str],
    timeout: int,
    dump_location: str = "/restore/input.dump",
    stdin_archive: bool = False,
) -> subprocess.CompletedProcess[str]:
    command = [
        "docker",
        "exec",
        container_id,
        "pg_restore",
        "-U",
        RESTORE_ROLE,
        "-d",
        database,
        "--exit-on-error",
    ]
    if stdin_archive:
        command.insert(2, "--interactive")
    if no_owner:
        command.append("--no-owner")
    if no_acl:
        command.append("--no-acl")
    for schema in schemas:
        command.extend(("--schema", schema))
    if dump_location != "/restore/input.dump" and re.fullmatch(r"/restore/components/[0-9]+\.dump", dump_location) is None:
        raise RestoreFailure("component_dump_location_invalid")
    if not stdin_archive:
        command.append(dump_location)
    return _run(runner, command, timeout=timeout)


def _verify_restore_role(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    container_id: str,
    database: str,
    timeout: int,
) -> None:
    completed = _run(
        runner,
        [
            "docker",
            "exec",
            container_id,
            "psql",
            "-U",
            RESTORE_ROLE,
            "-d",
            database,
            "-AtX",
            "--set=ON_ERROR_STOP=1",
            "--command",
            f"select rolsuper from pg_roles where rolname='{RESTORE_ROLE}';",
        ],
        timeout=timeout,
    )
    if completed.returncode != 0 or (completed.stdout or "").strip() != "t":
        raise RestoreFailure("restore_role_not_superuser")


def _create_restore_database(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    container_id: str,
    database: str,
    timeout: int,
) -> None:
    completed = _run(
        runner,
        [
            "docker",
            "exec",
            container_id,
            "createdb",
            "-U",
            RESTORE_ROLE,
            "--template=template0",
            f"--owner={RESTORE_ROLE}",
            database,
        ],
        timeout=timeout,
    )
    if completed.returncode != 0:
        raise RestoreFailure("restore_database_create_failed")


def _ensure_restore_schemas(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    container_id: str,
    database: str,
    schemas: Sequence[str],
    timeout: int,
) -> list[dict[str, Any]]:
    verified: list[dict[str, Any]] = []
    for schema in schemas:
        auth_relations_sql = ""
        if schema == "auth":
            auth_relations_sql = f"""
create table auth.users (id uuid);
alter table auth.users owner to {RESTORE_ROLE};
create table auth.mfa_factors (
    user_id uuid,
    id uuid,
    factor_type text,
    status text
);
alter table auth.mfa_factors owner to {RESTORE_ROLE};
"""
        sql = f"""
create schema if not exists {schema} authorization {RESTORE_ROLE};
{auth_relations_sql}
select role.rolname
  from pg_namespace namespace
  join pg_roles role on role.oid = namespace.nspowner
 where namespace.nspname = '{schema}';
""".strip()
        completed = _run(
            runner,
            [
                "docker",
                "exec",
                container_id,
                "psql",
                "-U",
                RESTORE_ROLE,
                "-d",
                database,
                "-AtX",
                "--set=ON_ERROR_STOP=1",
                "--command",
                sql,
            ],
            timeout=timeout,
        )
        owners = (completed.stdout or "").strip().splitlines()[-1:]
        owner = owners[0].strip() if len(owners) == 1 else ""
        owner_valid = bool(DATABASE_RE.fullmatch(owner))
        if (
            completed.returncode != 0
            or not owner_valid
            or (schema != "public" and owner != RESTORE_ROLE)
        ):
            raise RestoreFailure("required_restore_schema_invalid")
        verified.append(
            {"schema": schema, "owner": owner, "verified": True}
        )
    return verified


def _ensure_login_least_privilege_roles(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    container_id: str,
    roles: Sequence[str],
    timeout: int,
) -> list[dict[str, Any]]:
    verified: list[dict[str, Any]] = []
    for role in roles:
        sql = f"""
do $costflow$
begin
  if exists (select 1 from pg_roles where rolname = '{role}') then
    execute 'alter role {role} login nosuperuser nocreatedb nocreaterole noreplication nobypassrls';
  else
    execute 'create role {role} login nosuperuser nocreatedb nocreaterole noreplication nobypassrls';
  end if;
end
$costflow$;
select concat_ws('|', rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
                 rolreplication, rolbypassrls)
  from pg_roles
 where rolname = '{role}';
""".strip()
        completed = _run(
            runner,
            [
                "docker",
                "exec",
                container_id,
                "psql",
                "-U",
                RESTORE_ROLE,
                "-d",
                ADMIN_DATABASE,
                "-AtX",
                "--set=ON_ERROR_STOP=1",
                "--command",
                sql,
            ],
            timeout=timeout,
        )
        if completed.returncode != 0 or (completed.stdout or "").strip().splitlines()[
            -1:
        ] != ["t|f|f|f|f|f"]:
            raise RestoreFailure("required_login_least_privilege_role_invalid")
        verified.append({"role": role, "verified": True})
    return verified


def _ensure_nologin_owner_roles(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    container_id: str,
    roles: Sequence[str],
    timeout: int,
) -> list[dict[str, Any]]:
    verified: list[dict[str, Any]] = []
    for role in roles:
        sql = f"""
do $costflow$
begin
  if exists (select 1 from pg_roles where rolname = '{role}') then
    execute 'alter role {role} nologin nosuperuser nocreatedb nocreaterole noreplication nobypassrls';
  else
    execute 'create role {role} nologin nosuperuser nocreatedb nocreaterole noreplication nobypassrls';
  end if;
end
$costflow$;
select concat_ws('|', rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
                 rolreplication, rolbypassrls)
  from pg_roles
 where rolname = '{role}';
""".strip()
        completed = _run(
            runner,
            [
                "docker",
                "exec",
                container_id,
                "psql",
                "-U",
                RESTORE_ROLE,
                "-d",
                ADMIN_DATABASE,
                "-AtX",
                "--set=ON_ERROR_STOP=1",
                "--command",
                sql,
            ],
            timeout=timeout,
        )
        if completed.returncode != 0 or (completed.stdout or "").strip().splitlines()[
            -1:
        ] != ["f|f|f|f|f|f"]:
            raise RestoreFailure("required_nologin_owner_role_invalid")
        verified.append({"role": role, "verified": True})
    return verified


def _suspend_platform_event_triggers(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    container_id: str,
    database: str,
    timeout: int,
) -> int:
    sql = """
do $costflow$
declare item record;
begin
  for item in select evtname from pg_event_trigger loop
    execute format('alter event trigger %I disable', item.evtname);
  end loop;
end
$costflow$;
select count(*) from pg_event_trigger where evtenabled = 'D';
""".strip()
    completed = _run(
        runner,
        [
            "docker",
            "exec",
            container_id,
            "psql",
            "-U",
            RESTORE_ROLE,
            "-d",
            database,
            "-AtX",
            "--set=ON_ERROR_STOP=1",
            "--command",
            sql,
        ],
        timeout=timeout,
    )
    if completed.returncode != 0:
        raise RestoreFailure("platform_event_trigger_suspend_failed")
    try:
        return int((completed.stdout or "").strip().splitlines()[-1])
    except (IndexError, ValueError) as exc:
        raise RestoreFailure("platform_event_trigger_suspend_invalid") from exc


def _verify_platform_event_triggers_enabled(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    container_id: str,
    database: str,
    timeout: int,
) -> tuple[int, int]:
    completed = _run(
        runner,
        [
            "docker",
            "exec",
            container_id,
            "psql",
            "-U",
            RESTORE_ROLE,
            "-d",
            database,
            "-AtX",
            "--set=ON_ERROR_STOP=1",
            "--command",
            (
                "select count(*), count(*) filter (where evtenabled = 'D') "
                "from pg_event_trigger;"
            ),
        ],
        timeout=timeout,
    )
    if completed.returncode != 0:
        raise RestoreFailure("platform_event_trigger_verify_failed")
    parts = (completed.stdout or "").strip().split("|")
    try:
        total, disabled = (int(parts[0]), int(parts[1]))
    except (IndexError, ValueError) as exc:
        raise RestoreFailure("platform_event_trigger_verify_invalid") from exc
    if disabled != 0:
        raise RestoreFailure("platform_event_trigger_left_disabled")
    return total, disabled


def _read_metadata(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    container_id: str,
    database: str,
    timeout: int,
) -> dict[str, Any]:
    completed = _run(
        runner,
        [
            "docker",
            "exec",
            container_id,
            "psql",
            "-U",
            RESTORE_ROLE,
            "-d",
            database,
            "-AtX",
            "--set=ON_ERROR_STOP=1",
            "--command",
            METADATA_SQL,
        ],
        timeout=timeout,
    )
    if completed.returncode != 0:
        raise RestoreFailure("metadata_query_failed")
    try:
        metadata = json.loads((completed.stdout or "").strip())
    except json.JSONDecodeError as exc:
        raise RestoreFailure("metadata_invalid") from exc
    if not isinstance(metadata, dict):
        raise RestoreFailure("metadata_invalid")
    result = {key: metadata[key] for key in (
        "server_version", "server_version_num", "database", "role_count",
        "schema_count", "table_count", "extension_count",
    ) if key in metadata}
    for key, value in result.items():
        if key == "database":
            valid = isinstance(value, str) and DATABASE_RE.fullmatch(value) is not None
        elif key == "server_version":
            valid = (isinstance(value, str) and 0 < len(value) <= 256
                     and value.isprintable())
        else:
            valid = type(value) is int and value >= (1 if key == "server_version_num" else 0)
        if not valid:
            raise RestoreFailure("metadata_invalid")
    if "extensions" in metadata:
        extensions = metadata["extensions"]
        if not isinstance(extensions, list):
            raise RestoreFailure("portability_metadata_invalid")
        seen: set[str] = set()
        for item in extensions:
            if (not isinstance(item, dict)
                    or not isinstance(item.get("name"), str)
                    or not EXTENSION_NAME_RE.fullmatch(item["name"])
                    or item["name"] in seen
                    or not isinstance(item.get("version"), str)
                    or not EXTENSION_VERSION_RE.fullmatch(item["version"])
                    or not isinstance(item.get("schema"), str)
                    or not DATABASE_RE.fullmatch(item["schema"])):
                raise RestoreFailure("portability_metadata_invalid")
            seen.add(item["name"])
        result["extensions"] = [
            {key: item[key] for key in ("name", "version", "schema") if key in item}
            for item in extensions
        ]
    if "settings" in metadata:
        settings = metadata["settings"]
        if not isinstance(settings, dict):
            raise RestoreFailure("portability_metadata_invalid")
        if any(not isinstance(settings[key], str) or not SETTING_VALUE_RE.fullmatch(settings[key])
               or (settings[key] and not settings[key].isprintable())
               for key in PORTABILITY_SETTINGS if key in settings):
            raise RestoreFailure("portability_metadata_invalid")
        result["settings"] = {key: settings[key] for key in PORTABILITY_SETTINGS if key in settings}
    return result


def _verify(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    command: Sequence[str],
    password: str,
    port: int,
    database: str,
    timeout: int,
    environ: Mapping[str, str],
) -> subprocess.CompletedProcess[str]:
    child_env = {str(key): str(value) for key, value in environ.items()}
    child_env.update(
        {
            "COSTFLOW_RESTORE_DSN": (
                f"postgresql://{RESTORE_ROLE}:{quote(password, safe='')}@127.0.0.1:{port}/{database}"
            ),
            "PGHOST": "127.0.0.1",
            "PGPORT": str(port),
            "PGUSER": RESTORE_ROLE,
            "PGPASSWORD": password,
            "PGDATABASE": database,
        }
    )
    return _run(runner, command, timeout=timeout, env=child_env)


def _execute(
    *,
    manifest: dict[str, Any],
    manifest_path: Path,
    dump_path: Path,
    image: str,
    database: str,
    no_owner: bool,
    no_acl: bool,
    schemas: Sequence[str],
    required_login_least_privilege_roles: Sequence[str],
    required_nologin_owner_roles: Sequence[str],
    required_restore_schemas: Sequence[str],
    verify_command: Sequence[str],
    application_restore_evidence_out: Path | None,
    timeout: int,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    secret_factory: Callable[[], str],
    sleeper: Callable[[float], None],
    environ: Mapping[str, str],
) -> bool:
    container_id: str | None = None
    identity_verified = False
    failure: RestoreFailure | None = None
    password = secret_factory()
    try:
        if not password or "\n" in password or "\r" in password:
            raise RestoreFailure("generated_secret_invalid")
        image_id, repo_digests = _image_provenance(
            runner=runner,
            image=image,
            timeout=timeout,
        )
        manifest["image"].update(
            {
                "local_image_id": image_id,
                "repo_digests": repo_digests,
                "provenance_verified": True,
            }
        )
        container_id = _create_container(
            runner=runner,
            dump_path=dump_path,
            dump_sha256=manifest["dump"]["actual_sha256"],
            image=image,
            container_name=manifest["container"]["name"],
            run_id=manifest["container"]["run_id"],
            password=password,
            timeout=timeout,
            memory_mib=manifest["resource_budget"]["memory_mib"],
            cpus=manifest["resource_budget"]["cpus"],
        )
        manifest["container"]["id"] = container_id
        _verify_container_identity(
            runner=runner,
            container_id=container_id,
            container_name=manifest["container"]["name"],
            image_id=image_id,
            run_id=manifest["container"]["run_id"],
            dump_sha256=manifest["dump"]["actual_sha256"],
            timeout=timeout,
        )
        identity_verified = True
        manifest["container"]["ownership_verified"] = True
        _verify_resource_limits(
            runner=runner,
            container_id=container_id,
            memory_mib=manifest["resource_budget"]["memory_mib"],
            cpus=manifest["resource_budget"]["cpus"],
            timeout=timeout,
        )
        manifest["resource_budget"]["runtime_verified"] = True
        port = _loopback_port(runner=runner, container_id=container_id, timeout=timeout)
        manifest["container"].update({"host": "127.0.0.1", "port": port})
        attempts, readiness = _wait_ready(
            runner=runner,
            container_id=container_id,
            database=ADMIN_DATABASE,
            timeout=timeout,
            sleeper=sleeper,
        )
        manifest["container"].update(
            {"readiness_attempts": attempts, "readiness": readiness}
        )
        if "staging_binding" in manifest:
            initial_metadata = _read_metadata(
                runner=runner, container_id=container_id, database=ADMIN_DATABASE, timeout=timeout,
            )
            if (type(initial_metadata.get("server_version_num")) is not int
                    or initial_metadata["server_version_num"] != 150008):
                raise RestoreFailure("staging_postgres_version_mismatch")
        _verify_restore_role(
            runner=runner,
            container_id=container_id,
            database=ADMIN_DATABASE,
            timeout=timeout,
        )
        manifest["restore"]["executor_role_superuser_verified"] = True
        manifest["restore"]["required_login_least_privilege_roles"] = (
            _ensure_login_least_privilege_roles(
                runner=runner,
                container_id=container_id,
                roles=required_login_least_privilege_roles,
                timeout=timeout,
            )
        )
        manifest["restore"]["required_nologin_owner_roles"] = (
            _ensure_nologin_owner_roles(
                runner=runner,
                container_id=container_id,
                roles=required_nologin_owner_roles,
                timeout=timeout,
            )
        )
        _create_restore_database(
            runner=runner,
            container_id=container_id,
            database=database,
            timeout=timeout,
        )
        manifest["restore"]["required_restore_schemas"] = _ensure_restore_schemas(
            runner=runner,
            container_id=container_id,
            database=database,
            schemas=required_restore_schemas,
            timeout=timeout,
        )
        manifest["restore"]["platform_event_triggers_suspended"] = (
            _suspend_platform_event_triggers(
                runner=runner,
                container_id=container_id,
                database=database,
                timeout=timeout,
            )
        )
        restored = _restore_dump(
            runner=runner,
            container_id=container_id,
            database=database,
            no_owner=no_owner,
            no_acl=no_acl,
            schemas=schemas,
            timeout=timeout,
        )
        manifest["restore"].update(_command_summary(restored))
        if restored.returncode != 0:
            manifest["restore"]["diagnostic_code"] = _restore_diagnostic_code(
                restored.stderr
            )
            diagnostic_summary = _restore_diagnostic_summary(restored.stderr)
            if diagnostic_summary is not None:
                manifest["restore"]["diagnostic_summary"] = diagnostic_summary
            raise RestoreFailure("restore_failed")
        trigger_total, trigger_disabled = _verify_platform_event_triggers_enabled(
            runner=runner,
            container_id=container_id,
            database=database,
            timeout=timeout,
        )
        manifest["restore"].update(
            {
                "platform_event_triggers_total": trigger_total,
                "platform_event_triggers_disabled": trigger_disabled,
            }
        )
        manifest["metadata"] = _read_metadata(
            runner=runner,
            container_id=container_id,
            database=database,
            timeout=timeout,
        )
        if "staging_binding" in manifest and (
            type(manifest["metadata"].get("server_version_num")) is not int
            or manifest["metadata"]["server_version_num"] != 150008
        ):
            raise RestoreFailure("staging_postgres_version_mismatch")
        _verify_runtime_requirements(manifest)
        command = list(verify_command)
        if command and command[0] == "--":
            command = command[1:]
        if command:
            verified = _verify(
                runner=runner,
                command=command,
                password=password,
                port=port,
                database=database,
                timeout=timeout,
                environ=environ,
            )
            manifest["verification"].update(_command_summary(verified))
            manifest["verification"]["status"] = (
                "passed" if verified.returncode == 0 else "failed"
            )
            if verified.returncode != 0:
                raise RestoreFailure("verification_failed")
            if application_restore_evidence_out is not None:
                manifest["verification"].update(
                    _validate_application_restore_evidence(
                        verified.stdout,
                        output=application_restore_evidence_out,
                        expected_binding=manifest["binding"], expected_database=database,
                    )
                )
    except RestoreFailure as exc:
        failure = exc
        if container_id is not None and identity_verified:
            try:
                logs = _run(
                    runner,
                    ["docker", "logs", "--tail", "80", container_id],
                    timeout=timeout,
                )
            except RestoreFailure:
                manifest["container"]["server_diagnostic_code"] = "unavailable"
            else:
                manifest["container"].update(
                    {
                        "server_diagnostic_code": _server_diagnostic_code(
                            (logs.stdout or "") + (logs.stderr or "")
                        ),
                        "server_log": _command_summary(logs),
                    }
                )
                server_summary = _server_diagnostic_summary(
                    (logs.stdout or "") + (logs.stderr or "")
                )
                if server_summary is not None:
                    manifest["container"]["server_diagnostic_summary"] = server_summary
        manifest["status"] = "failed"
        manifest["error_code"] = exc.error_code
        manifest["cleanup"]["status"] = "pending"
        _write_manifest(manifest_path, manifest)
    finally:
        if container_id is None:
            manifest["cleanup"]["status"] = "not_needed"
        elif not identity_verified:
            manifest["cleanup"]["status"] = "skipped_unverified_identity"
        else:
            try:
                cleaned = _run(
                    runner,
                    ["docker", "rm", "--force", container_id],
                    timeout=timeout,
                )
            except RestoreFailure as exc:
                manifest["cleanup"].update(
                    {"status": "failed", "error_code": exc.error_code}
                )
                if failure is None:
                    failure = RestoreFailure("cleanup_failed")
            else:
                manifest["cleanup"].update(_command_summary(cleaned))
                manifest["cleanup"]["status"] = (
                    "passed" if cleaned.returncode == 0 else "failed"
                )
                if cleaned.returncode != 0 and failure is None:
                    failure = RestoreFailure("cleanup_failed")
    if failure is not None:
        manifest["status"] = "failed"
        manifest["error_code"] = failure.error_code
        return False
    manifest["status"] = "passed"
    return True


DIAGNOSTIC_SQL = """
create function pg_temp.costflow_row_total() returns bigint language plpgsql as $$
declare item record; total bigint := 0; amount bigint;
begin
  for item in select n.nspname, c.relname from pg_class c
    join pg_namespace n on n.oid=c.relnamespace
    where c.relkind in ('r','p') and not c.relispartition
    and n.nspname not in ('pg_catalog','information_schema')
    and n.nspname not like 'pg_toast%'
  loop
    execute format('select count(*) from %I.%I', item.nspname, item.relname) into amount;
    total := total + amount;
  end loop;
  return total;
end $$;
select json_build_object(
  'server_version_num',current_setting('server_version_num')::integer,
  'role_count',(select count(*) from pg_roles),
  'schema_count',(select count(*) from information_schema.schemata),
  'table_count',(select count(*) from pg_class c join pg_namespace n on n.oid=c.relnamespace
    where c.relkind in ('r','p') and not c.relispartition
    and n.nspname not in ('pg_catalog','information_schema') and n.nspname not like 'pg_toast%'),
  'row_count',pg_temp.costflow_row_total(),
  'extension_count',(select count(*) from pg_extension))::text;
""".strip()
DIAGNOSTIC_STATE = Path("/var/lib/costflow-ops/same-host-recovery")
SUPABASE_DIAGNOSTIC_IMAGE = "supabase/postgres@sha256:af083ef64d0408c8f098ee6f5c364a59b26f36fbc0f3a334a62c5c1d57362e9b"
SUPABASE_IMAGE_DEFAULTS = {
    "supautils.conf": "fc6a74c86b808065c9a4b6d7c1a01eae51dcabb29d0e2ca2d4cb3b8a064ca34e",
    "read-replica.conf": "099047dea6265a67dbac3c70a9d7780cce912de6b39d52dc2b64d600cd4ebe88",
    "wal-g.conf": "4f40f09a86e15ea72bb35bed01c4ebcb35d9eaff6fbb708e7f7b8a7bbb8a38be",
    "extension-custom-scripts/before-create.sql": "786b866e0c9d0921d2006e60af0e8f61ae1d40d780bfb010fdb069f24c124d84",
    "extension-custom-scripts/dblink/after-create.sql": "1833f3658f1759c70da8e001abe47062e6917e37ff4e4b393a88fa89d67ced60",
    "extension-custom-scripts/pg_cron/after-create.sql": "dc7901b468699c6b1bca1e26059b3306261953a504c46737b3fd1fa7fb58c415",
    "extension-custom-scripts/pg_repack/after-create.sql": "76ef452c4c0e1b50dec6b62172f4f021282950b81a09082865cadf2669214a33",
    "extension-custom-scripts/pg_tle/after-create.sql": "b1a25ca2a5641a8283131b1b7b10f23ca19926801bd61ae92f978631c8dfec0c",
    "extension-custom-scripts/pgmq/after-create.sql": "6574f6600a4e68227a8e57924e92a739a824f43b7826de4cc255106edbed442c",
    "extension-custom-scripts/pgsodium/after-create.sql": "978152f7a93d0eab0abf3cf654ed8b4d28a702352d2a60719ccf3475475cf651",
    "extension-custom-scripts/pgsodium/before-create.sql": "4692a2a606b3ef378b91fb200bd62fa4cd39d66fb7184bb3ab641c0866faff87",
    "extension-custom-scripts/postgis_tiger_geocoder/after-create.sql": "ed9b18bc428c6996e021303352666237b0795ae903d898736daf74bc49c8358f",
    "extension-custom-scripts/postgres_fdw/after-create.sql": "5b38f0758e4d79f7c2e951fcaa6b1efe9b03ab80d38c651bcec03ff72046790e",
    "extension-custom-scripts/supabase_vault/after-create.sql": "7ad832cac5008e9317c473c6090e8f38d30af2fc93c9d4799b345857d18fde84",
}


def _diagnostic_file_identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
            info.st_uid, info.st_gid, info.st_mode, info.st_nlink)


def _diagnostic_run(command, *, private_dir, check_capacity, synthetic_observer=None, helper_envelope=None,
                    client_limits=None, child_observer=None, terminate_descendants=False, stdin_fd=None,
                    file_size_limit=65536, **kwargs):
    """Bound both output streams and watch reserves while a Docker client runs.

    Files are newly created, private, unlinked TemporaryFiles. Child limits
    apply to the local Docker client; the separately checked container cgroup
    caps PostgreSQL. A client timeout triggers owned-container cleanup. The
    optional observer is used only by the pure synthetic native test and has
    no effect on the normal private/production route's suppressed stderr.
    """
    import resource
    import signal
    from contextlib import nullcontext

    from scripts.real_auth_stack import clear_child_signals, deferred_signals

    if type(file_size_limit) is not int or not 65536 <= file_size_limit <= 64 * 1024**3:
        raise RestoreFailure("diagnostic_file_size_limit_invalid")

    def limits():
        if terminate_descendants:
            clear_child_signals()
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_FSIZE, (file_size_limit, file_size_limit))
        if helper_envelope is not None:
            helper_envelope.client_limits()
        if client_limits is not None:
            client_limits()

    finish = time.monotonic() + kwargs["timeout"]
    with tempfile.TemporaryFile(dir=private_dir) as out, tempfile.TemporaryFile(dir=private_dir) as err, tempfile.TemporaryFile(dir=private_dir) as source:
        input_data = kwargs.get("input")
        if stdin_fd is not None:
            require_stream = os.fstat(stdin_fd)
            if (input_data is not None or not stat.S_ISREG(require_stream.st_mode)
                    or not 0 < require_stream.st_size <= 5 * 1024**3):
                raise RestoreFailure("diagnostic_stdin_stream_rejected")
        if input_data is not None:
            if type(input_data) is not bytes or len(input_data) > 16 * 1024**2:
                raise RestoreFailure("diagnostic_input_limit")
            source.write(input_data)
            source.seek(0)
        # Keep the entire owned-client interval protected, including the
        # transition into finally. Cancellation is polled; the command deadline
        # and existing bounded kill/wait cleanup still apply while masked.
        with deferred_signals() if terminate_descendants else nullcontext():
            process = None
            try:
                try:
                    process = subprocess.Popen(command, stdin=stdin_fd if stdin_fd is not None else source if input_data is not None else subprocess.DEVNULL, stdout=out, stderr=err,
                                               env=kwargs["env"], preexec_fn=limits, start_new_session=True,
                                               **({"pass_fds": (helper_envelope.worker_fd,)} if helper_envelope is not None else {}))
                except (OSError, subprocess.SubprocessError):
                    raise RestoreFailure("diagnostic_client_process_start_failed") from None
                _bounded_child_started(process, child_observer, terminate_descendants)
                while process.poll() is None:
                    if terminate_descendants and signal.sigpending() & {signal.SIGINT, signal.SIGTERM, signal.SIGALRM}:
                        raise RestoreFailure("diagnostic_client_cancelled")
                    if any(os.fstat(stream.fileno()).st_size >= 65536 for stream in (out, err)):
                        raise RestoreFailure("diagnostic_command_output_limit")
                    check_capacity()
                    if time.monotonic() >= finish:
                        raise RestoreFailure("diagnostic_command_timed_out")
                    time.sleep(0.2)
                if terminate_descendants and signal.sigpending() & {signal.SIGINT, signal.SIGTERM, signal.SIGALRM}:
                    raise RestoreFailure("diagnostic_client_cancelled")
                check_capacity()
                if any(os.fstat(stream.fileno()).st_size >= 65536 for stream in (out, err)):
                    raise RestoreFailure("diagnostic_command_output_limit")
                out.seek(0)
                err.seek(0)
                return subprocess.CompletedProcess(command, process.returncode,
                        out.read(65536).decode("utf-8", errors="replace"),
                        err.read(65536).decode("utf-8", errors="replace"))
            finally:
                if process is not None:
                    _bounded_child_finished(process, child_observer, terminate_descendants)
                if process is not None and synthetic_observer is not None:
                    err.seek(0)
                    synthetic_observer(returncode=process.returncode, stderr=err.read(4096),
                        stderr_bytes=os.fstat(err.fileno()).st_size, error=sys.exc_info()[1])


def _diagnostic_record(path: Path, expected_hash: str | None = None) -> dict:
    try:
        if path.resolve() != path.absolute():
            raise ValueError
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            before = os.fstat(stream.fileno())
            if (not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= 16384
                    or before.st_uid != os.geteuid() or before.st_mode & 0o077 or before.st_nlink != 1):
                raise ValueError
            raw = stream.read(16385)
            if (len(raw) != before.st_size
                    or _diagnostic_file_identity(before) != _diagnostic_file_identity(os.fstat(stream.fileno()))
                    or _diagnostic_file_identity(before) != _diagnostic_file_identity(os.stat(path, follow_symlinks=False))):
                raise ValueError
        if expected_hash is not None and hashlib.sha256(raw).hexdigest() != expected_hash:
            raise ValueError

        def pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ValueError
                result[key] = value
            return result

        def constant(_):
            raise ValueError

        record = json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
        if type(record) is not dict:
            raise ValueError
        return record
    except (ValueError, TypeError, OSError, RecursionError):
        raise RestoreFailure("diagnostic_record_rejected") from None


DIAGNOSTIC_BUDGET_FIELDS = {"schema", "instance_id", "accepted_decision_reference", "precheck_sha256",
            "source_dump_sha256", "decoded_dump_sha256", "decoded_bytes",
            "decoded_source_binding_reference", "image", "image_id", "memory_mib",
            "pgdata_tmpfs_mib", "production_memory_reserve_bytes", "helper_memory_reserve_bytes",
            "production_root_reserve_bytes", "additional_root_peak_bytes", "swap_free_floor_bytes",
            "docker_root_dir", "timeout_seconds", "isolated_image_startup_qualification_reference",
            "controller_loss_cleanup_qualification_reference", "image_startup_sha256"}


def single_db_resource_plan(record: dict, *, now=None) -> dict:
    """Offline worksheet for the retained decoder/single-DB diagnostic.

    Null inputs remain unknown; they never select reserves or admit execution.
    An object length is never a compression ratio, PGDATA estimate or permission
    to retrieve it. This entry opens no backup, DSN, Docker or network connection.
    """
    if type(record) is dict and record.get("resource_profile") == "cloud_disk_v1":
        return _single_db_cloud_disk_resource_plan(record, now=now)
    keys = {"schema", "metadata_sha256", "source_bytes", "source_present_on_target",
            "observed_at", "memory_available_bytes", "root_available_bytes", "swap_free_bytes",
            "swap_free_floor_bytes", "production_memory_reserve_bytes", "production_root_reserve_bytes",
            "helper_memory_reserve_bytes", "maximum_decoded_bytes", "decoded_bytes",
            "postgres_memory_mib", "pgdata_tmpfs_mib", "heap_bytes", "wal_bytes", "index_bytes", "temp_bytes"}
    if type(record) is not dict or set(record) != keys or record["schema"] != "costflow.single_db_resource_request.v1":
        raise RestoreFailure("single_db_resource_request_rejected")
    if ((record["metadata_sha256"] is not None and
            (type(record["metadata_sha256"]) is not str
             or not re.fullmatch(r"[0-9a-f]{64}", record["metadata_sha256"])))
            or record["source_present_on_target"] is not None and type(record["source_present_on_target"]) is not bool):
        raise RestoreFailure("single_db_resource_request_rejected")
    optional = {"decoded_bytes", "heap_bytes", "wal_bytes", "index_bytes", "temp_bytes"}
    numbers = keys - {"schema", "metadata_sha256", "source_present_on_target", "observed_at"}
    for key in numbers:
        value = record[key]
        if value is None:
            continue
        if type(value) is not int or not 0 <= value <= 2**60:
            raise RestoreFailure("single_db_resource_request_rejected")
    mib = 1024**2

    def outside(key, low, high):
        return record[key] is not None and not low <= record[key] <= high

    pg_cap = record["postgres_memory_mib"]
    tmpfs = record["pgdata_tmpfs_mib"]
    if (outside("source_bytes", 1, 256 * mib)
            or outside("maximum_decoded_bytes", 1, 4 * 1024**3)
            or outside("postgres_memory_mib", 512, 1024)
            or outside("pgdata_tmpfs_mib", 128, 512)
            or tmpfs is not None and pg_cap is not None and tmpfs > pg_cap - 256
            or outside("helper_memory_reserve_bytes", 128 * mib, 2**60)
            or outside("production_memory_reserve_bytes", 1, 2**60)
            or outside("production_root_reserve_bytes", 1, 2**60)
            or outside("decoded_bytes", 0, 4 * 1024**3)
            or record["decoded_bytes"] is not None and record["maximum_decoded_bytes"] is not None
            and record["decoded_bytes"] > record["maximum_decoded_bytes"]):
        raise RestoreFailure("single_db_retained_limits_rejected")
    try:
        fresh = False
        if record["observed_at"] is not None:
            observed = datetime.fromisoformat(record["observed_at"].replace("Z", "+00:00"))
            if observed.tzinfo is None:
                raise ValueError
            fresh = -60 <= ((now or datetime.now(UTC)) - observed).total_seconds() <= 300
    except (AttributeError, TypeError, ValueError):
        raise RestoreFailure("single_db_observation_time_rejected") from None
    source_added = (None if record["source_present_on_target"] is None else
                    0 if record["source_present_on_target"] else record["source_bytes"])
    decoded = record["decoded_bytes"] if record["decoded_bytes"] is not None else record["maximum_decoded_bytes"]
    spool = 4 * mib
    helper = record["helper_memory_reserve_bytes"]
    memory_reserve, root_reserve = record["production_memory_reserve_bytes"], record["production_root_reserve_bytes"]

    def total(*values):
        return None if any(value is None for value in values) else sum(values)

    def fits(required, available):
        return None if required is None or available is None else required <= available

    pg_bytes = None if pg_cap is None else pg_cap * mib
    tmpfs_bytes = None if tmpfs is None else tmpfs * mib
    phases = {
        "retrieve_if_separately_authorized": (total(source_added, spool), helper),
        "decode_existing_private_source": (total(source_added, record["maximum_decoded_bytes"], spool), total(256 * mib, helper)),
        "restore_one_db_and_read_only_oracles": (total(source_added, decoded, spool), total(pg_bytes, helper)),
    }
    phase_reports = {}
    for name, (disk, memory) in phases.items():
        disk_required, memory_required = total(disk, root_reserve), total(memory, memory_reserve)
        phase_reports[name] = {"additional_root_peak_bytes": disk, "additional_memory_peak_bytes": memory,
            "root_required_with_production_reserve_bytes": disk_required,
            "memory_required_with_production_reserve_bytes": memory_required,
            "fits_observed_root": fits(disk_required, record["root_available_bytes"]),
            "fits_observed_memory": fits(memory_required, record["memory_available_bytes"])}
    components = {key: record[key] for key in ("heap_bytes", "wal_bytes", "index_bytes", "temp_bytes")}
    measured = all(value is not None for value in components.values())
    pgdata = sum(components.values()) if measured else None
    reasons = []
    missing = sorted(key for key in keys if record[key] is None)
    if any(key not in optional for key in missing):
        reasons.append("resource_inputs_missing")
    if not fresh:
        reasons.append("fresh_owner_resource_observation_required")
    if record["decoded_bytes"] is None:
        reasons.append("decoded_length_unmeasured")
    if not measured:
        reasons.append("heap_wal_index_temp_peaks_unmeasured")
    elif tmpfs_bytes is not None and pgdata > tmpfs_bytes:
        reasons.append("pgdata_peak_exceeds_retained_tmpfs_cap")
    if any(p["fits_observed_root"] is False or p["fits_observed_memory"] is False for p in phase_reports.values()):
        reasons.append("phase_exceeds_selected_production_reserve")
    if (record["swap_free_bytes"] is not None and record["swap_free_floor_bytes"] is not None
            and record["swap_free_bytes"] < record["swap_free_floor_bytes"]):
        reasons.append("swap_below_owner_selected_floor")
    return {"schema": "costflow.single_db_resource_plan.v1", "mode": "offline_resource_worksheet",
        "metadata_sha256": record["metadata_sha256"], "source_object_bytes": record["source_bytes"],
        "source_added_to_root_bytes": source_added, "maximum_decoded_bytes": record["maximum_decoded_bytes"],
        "decoded_bytes": record["decoded_bytes"], "pgdata_components": components,
        "combined_pgdata_peak_bytes": pgdata, "pgdata_tmpfs_cap_bytes": tmpfs_bytes,
        "postgres_cgroup_cap_bytes": pg_bytes, "phases": phase_reports,
        "missing_inputs": missing,
        "resource_plan_status": "blocked" if reasons else "arithmetic_complete_not_admitted",
        "diagnostic_verification_scope": "aggregate_counts_only_without_restore_components",
        "independent_oracle_entry": "--same-host-diagnostic --restore-components",
        "component_minimum_additional_root_bytes": total(source_added, decoded, 20 * mib),
        "component_extra_artifacts_and_file_tmpfs_budgeted": False,
        "source_daily_eligibility_verified": False,
        "observed_resource_numbers_fresh": fresh, "resource_blockers": reasons,
        "tmpfs_is_inside_postgres_cap": True, "tmpfs_counted_as_root_disk": False,
        "resident_source_counted_as_additional_disk": False, "decoded_length_inferred_from_object": False,
        "images_must_already_be_cached": True, "deployment_floors_used_as_restore_gate": False,
        "ready": False, "execution_supported": False,
        "transfer_performed": False, "execution_performed": False, "restore_admitted": False,
        "remaining_authority": ["exact_source_custody_and_format", "existing_private_target_and_local_dump_read",
            "current_single_db_owner_decision_and_precheck", "exact_image_startup_and_controller_loss_cleanup",
            "coverage_and_independent_restore_oracles"]}


def _cloud_capacity_plan(record, disk, source_added, decoded, available_memory, *, now=None):
    """Offline, source-bound envelopes across logical and Windows backing disks.

    Identity keys denote actual filesystems, not role aliases. Every additional
    logical byte is conservatively charged once to its declared Windows host;
    logical free space never establishes backing capacity. No evidence is read
    or independently verified here.
    """
    mib, ceiling = 1024**2, 2**60
    phase_names = ("retrieve_if_separately_authorized", "decode_existing_private_source",
                   "restore_one_db_and_read_only_oracles")
    roles = {"source_input", "controller_scratch", "docker_data", "docker_images"}
    reasons, missing = [], []
    overflow = False

    def reject():
        raise RestoreFailure("single_db_capacity_contract_rejected")

    def reference(value):
        return type(value) is str and 0 < len(value) <= 256 and value.isascii() and not any(ord(c) < 32 for c in value)

    def number(value):
        return value is None or type(value) is int and 0 <= value <= ceiling

    def total(*values):
        nonlocal overflow
        result = sum(value for value in values if value is not None)
        if result > ceiling:
            overflow = True
            return None
        return None if any(value is None for value in values) else result

    def fits(required, available):
        return None if required is None or available is None else required <= available

    def fresh(value):
        if value is None:
            return False
        try:
            observed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if observed.tzinfo is None:
                raise ValueError
            return -60 <= ((now or datetime.now(UTC)) - observed).total_seconds() <= 300
        except (AttributeError, TypeError, ValueError):
            raise RestoreFailure("single_db_observation_time_rejected") from None

    capacity = disk.get("capacity")
    if capacity is None:
        return {"phases": {}, "missing_inputs": ["cloud_disk.capacity"],
                "resource_blockers": ["storage_domains_and_budget_basis_required"],
                "observations_fresh": False, "placements": {}, "filesystems": {}, "windows_hosts": {}}
    fields = {"schema", "placements", "filesystems", "windows_hosts", "budget_basis", "phase_memory"}
    if type(capacity) is not dict or set(capacity) != fields or capacity["schema"] != "costflow.cloud_disk_capacity.v2":
        reject()
    placement, filesystems, hosts = (capacity[k] for k in ("placements", "filesystems", "windows_hosts"))
    if (type(placement) is not dict or set(placement) != roles
            or any(v is not None and not reference(v) for v in placement.values())
            or any(type(table) is not dict or len(table) > 4 or any(not reference(k) for k in table)
                   for table in (filesystems, hosts))):
        reject()
    fs_fields = {"binding_reference", "observed_at", "available_bytes", "reserve_bytes",
                 "windows_host_id", "backing_reference"}
    host_fields = {"binding_reference", "observed_at", "available_bytes", "reserve_bytes"}
    freshness = []
    for kind, table, expected in (("filesystems", filesystems, fs_fields), ("windows_hosts", hosts, host_fields)):
        for identity, item in table.items():
            if type(item) is not dict or set(item) != expected:
                reject()
            for key, value in item.items():
                path = "cloud_disk.capacity." + kind + "." + identity + "." + key
                if value is None:
                    missing.append(path)
                elif key in {"available_bytes", "reserve_bytes"}:
                    if not number(value):
                        reject()
                elif key != "observed_at" and not reference(value):
                    reject()
            freshness.append(fresh(item["observed_at"]))
            if (item["reserve_bytes"] is not None and record["production_root_reserve_bytes"] is not None
                    and item["reserve_bytes"] < record["production_root_reserve_bytes"]):
                reasons.append("storage_domain_reserve_below_selected_floor")
        references = [item["binding_reference"] for item in table.values() if item["binding_reference"] is not None]
        if len(references) != len(set(references)):
            reject()  # The same physical observation cannot be aliased into more free space.
    for role, identity in placement.items():
        if identity is None or identity not in filesystems:
            missing.append("cloud_disk.capacity.placements." + role)
    for identity, item in filesystems.items():
        if item["windows_host_id"] not in hosts:
            missing.append("cloud_disk.capacity.filesystems." + identity + ".windows_host_id")
    if not missing and (set(filesystems) - set(placement.values())
                        or set(hosts) - {v["windows_host_id"] for v in filesystems.values()}):
        reject()  # Unused observations must not appear as additional capacity.

    selections = {k: record[k] for k in ("maximum_decoded_bytes", "helper_memory_reserve_bytes",
                                        "production_memory_reserve_bytes", "production_root_reserve_bytes")}
    selections.update({k: disk[k] for k in ("pgdata_budget_bytes", "image_peak_budget_bytes", "log_budget_bytes")})
    methods = {"pgdata_budget_bytes": "restore_peak_envelope", "maximum_decoded_bytes": "bounded_decode_cap",
               "image_peak_budget_bytes": "additional_image_storage_envelope", "log_budget_bytes": "bounded_log_envelope",
               "helper_memory_reserve_bytes": "concurrent_process_envelope",
               "production_memory_reserve_bytes": "owner_selected_reserve", "production_root_reserve_bytes": "owner_selected_reserve"}
    basis = capacity["budget_basis"]
    basis_fields = {"selected_bytes", "reference", "evidence_sha256", "source_metadata_sha256", "method"}
    if type(basis) is not dict or set(basis) != set(selections):
        reject()
    for key, evidence in basis.items():
        if evidence is None:
            missing.append("cloud_disk.capacity.budget_basis." + key)
            continue
        if type(evidence) is not dict or set(evidence) != basis_fields:
            reject()
        if any(value is None for value in evidence.values()):
            missing.append("cloud_disk.capacity.budget_basis." + key)
        if (not number(evidence["selected_bytes"])
                or evidence["selected_bytes"] is not None and selections[key] is not None and evidence["selected_bytes"] != selections[key]
                or evidence["reference"] is not None and not reference(evidence["reference"])
                or evidence["method"] is not None and evidence["method"] != methods[key]
                or any(value is not None and (type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value))
                       for value in (evidence["evidence_sha256"], evidence["source_metadata_sha256"]))
                or evidence["source_metadata_sha256"] is not None and record["metadata_sha256"] is not None
                and evidence["source_metadata_sha256"] != record["metadata_sha256"]):
            reject()

    memory = capacity["phase_memory"]
    memory_numbers = {"controller_bytes", "client_bytes", "concurrent_clients", "probe_bytes", "other_helper_bytes", "postgres_bytes"}
    memory_fields = memory_numbers | {"reference", "evidence_sha256"}
    if type(memory) is not dict or set(memory) != set(phase_names):
        reject()
    reports = {}
    for index, name in enumerate(phase_names):
        selected = memory[name]
        if selected is None:
            selected = dict.fromkeys(memory_fields)
        if type(selected) is not dict or set(selected) != memory_fields:
            reject()
        if any(v is None for v in selected.values()):
            missing.append("cloud_disk.capacity.phase_memory." + name)
        if (any(not number(selected[k]) for k in memory_numbers)
                or selected["reference"] is not None and not reference(selected["reference"])
                or selected["evidence_sha256"] is not None and
                (type(selected["evidence_sha256"]) is not str or not re.fullmatch(r"[0-9a-f]{64}", selected["evidence_sha256"]))):
            reject()
        # Existing private controller/client ceilings and whole-helper reserve;
        # the separate 64MiB probe is already running during bounded decode.
        floors = {"controller_bytes": 256 * mib, "client_bytes": 2048 * mib,
                  "concurrent_clients": 2, "probe_bytes": 64 * mib, "other_helper_bytes": 256 * mib}
        if any(selected[k] is not None and selected[k] < floor for k, floor in floors.items()):
            reasons.append("phase_memory_below_existing_process_envelope")
        clients = None
        if selected["client_bytes"] is not None and selected["concurrent_clients"] is not None:
            clients = total(selected["client_bytes"] * selected["concurrent_clients"])
        helper = total(selected["controller_bytes"], clients, selected["other_helper_bytes"])
        if helper is not None and record["helper_memory_reserve_bytes"] is not None and helper > record["helper_memory_reserve_bytes"]:
            reasons.append("phase_helper_envelope_exceeds_selected_reserve")
        pg = selected["postgres_bytes"]
        expected_pg = 0 if index < 2 else None if record["postgres_memory_mib"] is None else record["postgres_memory_mib"] * mib
        if pg is not None and expected_pg is not None and pg != expected_pg:
            reject()  # Bind the PG phase envelope, including the unstarted decode phase.
        used_memory = total(pg, selected["probe_bytes"], record["helper_memory_reserve_bytes"])
        required_memory = total(used_memory, record["production_memory_reserve_bytes"])
        allocation = {"source_input": source_added, "controller_scratch": total(4 * mib, 0 if index == 0 else
                         record["maximum_decoded_bytes"] if index == 1 else decoded),
                      "docker_data": total(disk["log_budget_bytes"], disk["pgdata_budget_bytes"] if index == 2 else 0),
                      "docker_images": disk["image_peak_budget_bytes"]}
        fs_reports, host_reports = {}, {}
        for identity, item in filesystems.items():
            members = sorted(role for role in roles if placement[role] == identity)
            added = total(*(allocation[role] for role in members))
            required = total(added, item["reserve_bytes"])
            fs_reports[identity] = {"roles": members, "additional_bytes": added, "required_with_reserve_bytes": required,
                                    "fits_observed_available": fits(required, item["available_bytes"])}
        for identity, item in hosts.items():
            members = sorted(k for k, v in filesystems.items() if v["windows_host_id"] == identity)
            added = total(*(fs_reports[k]["additional_bytes"] for k in members))
            # Co-located roles/filesystems share one physical free-space report
            # and one floor, never a sum of duplicate available capacities.
            reserves = [item["reserve_bytes"], *(filesystems[k]["reserve_bytes"] for k in members)]
            reserve = None if any(v is None for v in reserves) else max(reserves)
            required = total(added, reserve)
            host_reports[identity] = {"filesystems": members, "additional_growth_bytes": added,
                                      "required_with_reserve_bytes": required,
                                      "fits_observed_available": fits(required, item["available_bytes"])}
        fits_memory = fits(required_memory, available_memory)
        if (fits_memory is False or any(v["fits_observed_available"] is False for v in [*fs_reports.values(), *host_reports.values()])):
            reasons.append("phase_exceeds_selected_target_reserve")
        reports[name] = {"filesystem_budgets": fs_reports, "windows_host_budgets": host_reports,
                         "helper_process_envelope_bytes": helper, "postgres_running_budget_bytes": pg,
                         "additional_memory_budget_bytes": used_memory, "memory_required_with_reserve_bytes": required_memory,
                         "fits_observed_memory": fits_memory}
    if missing:
        reasons.append("resource_inputs_missing")
    if not freshness or not all(freshness):
        reasons.append("fresh_storage_and_backing_observations_required")
    if overflow:
        reasons.append("resource_arithmetic_overflow")
    return {"phases": reports, "placements": dict(placement), "filesystems": filesystems, "windows_hosts": hosts,
            "missing_inputs": sorted(set(missing)), "resource_blockers": sorted(set(reasons)),
            "observations_fresh": bool(freshness) and all(freshness)}


def _single_db_cloud_disk_resource_plan(record: dict, *, now=None) -> dict:
    """Budget one isolated disk-backed target; never enable a restore lane.

    All budgets require source-bound envelope evidence, not inferred peaks.
    PGDATA includes heap/TOAST, indexes, WAL, temporary files and bootstrap;
    its WAL/temp allowances are subsets and are never added again to disk.
    Source sizes describe the current source, not the dump snapshot or oracle.
    A normal local volume has no verified aggregate byte quota: reserve-watch
    stopping can overshoot, and every reported runtime limit is proposed only.
    """
    keys = {"schema", "metadata_sha256", "source_bytes", "source_present_on_target",
            "observed_at", "memory_available_bytes", "root_available_bytes", "swap_free_bytes",
            "swap_free_floor_bytes", "production_memory_reserve_bytes", "production_root_reserve_bytes",
            "helper_memory_reserve_bytes", "maximum_decoded_bytes", "decoded_bytes",
            "postgres_memory_mib", "pgdata_tmpfs_mib", "heap_bytes", "wal_bytes", "index_bytes", "temp_bytes",
            "resource_profile", "cloud_disk"}
    disk_keys = {"volume_binding_reference", "volume_available_bytes", "memory_limit_bytes",
                 "memory_current_bytes", "pgdata_budget_bytes", "wal_budget_bytes", "temp_budget_bytes",
                 "image_peak_budget_bytes", "log_budget_bytes", "disk_enforcement", "source_sizes"}
    disk = record.get("cloud_disk")
    if (set(record) != keys or record["schema"] != "costflow.single_db_resource_request.v1"
            or type(disk) is not dict or set(disk) not in (disk_keys, disk_keys | {"capacity"})):
        raise RestoreFailure("single_db_resource_request_rejected")
    if ((record["metadata_sha256"] is not None and
            (type(record["metadata_sha256"]) is not str
             or not re.fullmatch(r"[0-9a-f]{64}", record["metadata_sha256"])))
            or record["source_present_on_target"] is not None and type(record["source_present_on_target"]) is not bool
            or disk["volume_binding_reference"] is not None and
            (type(disk["volume_binding_reference"]) is not str
             or not 1 <= len(disk["volume_binding_reference"]) <= 256
             or any(ord(c) < 32 for c in disk["volume_binding_reference"]))
            or disk["disk_enforcement"] not in (None, "reserve_watch_only")):
        raise RestoreFailure("single_db_resource_request_rejected")
    numbers = keys - {"schema", "metadata_sha256", "source_present_on_target", "observed_at",
                      "resource_profile", "cloud_disk"}
    disk_numbers = disk_keys - {"volume_binding_reference", "disk_enforcement", "source_sizes"}
    for values, fields in ((record, numbers), (disk, disk_numbers)):
        for key in fields:
            value = values[key]
            if value is not None and (type(value) is not int or not 0 <= value <= 2**60):
                raise RestoreFailure("single_db_resource_request_rejected")
    mib, gib = 1024**2, 1024**3

    def outside(values, key, low, high):
        return values[key] is not None and not low <= values[key] <= high

    if (outside(record, "source_bytes", 1, 256 * mib)
            or outside(record, "maximum_decoded_bytes", 1, 5 * gib)
            or outside(record, "decoded_bytes", 1, 5 * gib)
            or outside(record, "postgres_memory_mib", 512, 4096)
            or outside(record, "helper_memory_reserve_bytes", 128 * mib, 2**60)
            or outside(record, "production_memory_reserve_bytes", 1, 2**60)
            or outside(record, "production_root_reserve_bytes", 1, 2**60)
            or outside(disk, "memory_limit_bytes", 1, 16 * gib)
            or outside(disk, "pgdata_budget_bytes", 1, 2**60)
            or record["pgdata_tmpfs_mib"] not in (None, 0)
            or record["swap_free_floor_bytes"] not in (None, 0)
            or record["decoded_bytes"] is not None and record["maximum_decoded_bytes"] is not None
            and record["decoded_bytes"] > record["maximum_decoded_bytes"]
            or disk["memory_current_bytes"] is not None and disk["memory_limit_bytes"] is not None
            and disk["memory_current_bytes"] > disk["memory_limit_bytes"]
            or all(disk[k] is not None for k in ("pgdata_budget_bytes", "wal_budget_bytes", "temp_budget_bytes"))
            and disk["wal_budget_bytes"] + disk["temp_budget_bytes"] > disk["pgdata_budget_bytes"]):
        raise RestoreFailure("single_db_cloud_disk_limits_rejected")
    source = disk["source_sizes"]
    source_keys = {"observed_at", "database_bytes", "heap_toast_bytes", "index_bytes",
                   "largest_table_bytes", "largest_index_bytes"}
    if source is not None:
        if type(source) is not dict or set(source) != source_keys:
            raise RestoreFailure("single_db_resource_request_rejected")
        for key in source_keys - {"observed_at"}:
            if source[key] is not None and (type(source[key]) is not int or not 0 <= source[key] <= 2**60):
                raise RestoreFailure("single_db_resource_request_rejected")
        source = dict(source)
    fresh = False
    try:
        for observed_at in (record["observed_at"], None if source is None else source["observed_at"]):
            if observed_at is not None:
                observed = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
                if observed.tzinfo is None:
                    raise ValueError
        if record["observed_at"] is not None:
            observed = datetime.fromisoformat(record["observed_at"].replace("Z", "+00:00"))
            fresh = -60 <= ((now or datetime.now(UTC)) - observed).total_seconds() <= 300
    except (AttributeError, TypeError, ValueError):
        raise RestoreFailure("single_db_observation_time_rejected") from None

    overflow = False

    def total(*values):
        nonlocal overflow
        result = sum(value for value in values if value is not None)
        if result > 2**60:
            overflow = True
            return None
        return None if any(value is None for value in values) else result

    memory_headroom = (None if disk["memory_limit_bytes"] is None or disk["memory_current_bytes"] is None
                       else disk["memory_limit_bytes"] - disk["memory_current_bytes"])
    available_memory = (None if memory_headroom is None or record["memory_available_bytes"] is None
                        else min(memory_headroom, record["memory_available_bytes"]))
    source_added = (None if record["source_present_on_target"] is None else
                    0 if record["source_present_on_target"] else record["source_bytes"])
    pg_bytes = None if record["postgres_memory_mib"] is None else record["postgres_memory_mib"] * mib
    decoded = record["decoded_bytes"] if record["decoded_bytes"] is not None else record["maximum_decoded_bytes"]
    capacity = _cloud_capacity_plan(record, disk, source_added, decoded, available_memory, now=now)
    reports = capacity["phases"]
    components = {k: record[k] for k in ("heap_bytes", "wal_bytes", "index_bytes", "temp_bytes")}
    pgdata_peak = total(*components.values())
    optional = {*components, "root_available_bytes"}
    missing = sorted([k for k in keys - optional if record[k] is None]
                     + ["cloud_disk." + k for k in disk_keys - {"source_sizes", "volume_binding_reference", "volume_available_bytes"}
                        if disk[k] is None] + capacity["missing_inputs"])
    reasons = ["resource_inputs_missing"] if missing else []
    reasons.extend(capacity["resource_blockers"])
    if not fresh:
        reasons.append("fresh_owner_resource_observation_required")
    if record["decoded_bytes"] is None:
        reasons.append("decoded_length_unmeasured")
    source_reference = None
    if source is not None:
        candidates = [] if source["database_bytes"] is None else [source["database_bytes"]]
        known_parts = [source[k] for k in ("heap_toast_bytes", "index_bytes") if source[k] is not None]
        if known_parts:
            parts = total(*known_parts)
            if parts is not None:
                candidates.append(parts)
        source_reference = max(candidates) if candidates else None
    source_lower_bound = total(source_reference, disk["wal_budget_bytes"], disk["temp_budget_bytes"])
    if (source_reference is not None and disk["wal_budget_bytes"] is not None and disk["temp_budget_bytes"] is not None
            and disk["pgdata_budget_bytes"] is not None
            and source_lower_bound is not None and source_lower_bound > disk["pgdata_budget_bytes"]):
        reasons.append("source_sizes_exceed_selected_pgdata_budget")
    if (disk["pgdata_budget_bytes"] is not None and sum(v for v in components.values() if v is not None) > disk["pgdata_budget_bytes"]
            or any(record[k] is not None and disk[b] is not None and record[k] > disk[b]
                   for k, b in (("wal_bytes", "wal_budget_bytes"), ("temp_bytes", "temp_budget_bytes")))):
        reasons.append("observed_components_exceed_selected_budget")
    if overflow:
        reasons.append("resource_arithmetic_overflow")
    return {"schema": "costflow.single_db_resource_plan.v1", "mode": "offline_resource_worksheet",
            "resource_profile": "cloud_disk_v1", "resource_plan_status": "blocked" if reasons else "arithmetic_complete_not_admitted",
            "metadata_sha256": record["metadata_sha256"], "source_object_bytes": record["source_bytes"],
            "source_added_to_source_input_bytes": source_added, "decoded_bytes": record["decoded_bytes"],
            "maximum_decoded_bytes": record["maximum_decoded_bytes"], "pgdata_components": components,
            "combined_pgdata_peak_bytes": pgdata_peak,
            "unmeasured_restore_peaks": sorted(k for k, v in components.items() if v is None),
            "source_sizes": source, "source_storage_reference_bytes": source_reference,
            "source_sizes_match_dump_snapshot": False, "source_sizes_are_restore_oracle": False,
            "budget_basis": "source_bound_restore_envelope_and_per_phase_concurrency",
            "budget_evidence_independently_verified": False,
            "capacity_contract": "costflow.cloud_disk_capacity.v2",
            "storage_placements": capacity["placements"], "filesystem_observations": capacity["filesystems"],
            "windows_host_observations": capacity["windows_hosts"],
            "windows_backing_growth_assumption": "every_additional_logical_byte_may_grow_backing_storage",
            "volume_binding_reference": disk["volume_binding_reference"], "volume_binding_verified": False,
            "legacy_volume_available_bytes_used_for_capacity": False,
            "pgdata_budget_bytes": disk["pgdata_budget_bytes"],
            "pgdata_budget_includes": ["heap_toast", "indexes", "wal", "temp", "bootstrap"],
            "pgdata_subset_budgets": {"wal_bytes": disk["wal_budget_bytes"], "temp_bytes": disk["temp_budget_bytes"]},
            "image_peak_budget_bytes": disk["image_peak_budget_bytes"], "log_budget_bytes": disk["log_budget_bytes"],
            "reserve_scope": "each_filesystem_and_each_windows_host", "effective_memory_available_bytes": available_memory,
            "postgres_cgroup_cap_bytes": pg_bytes, "pgdata_tmpfs_cap_bytes": 0, "phases": reports,
            "missing_inputs": sorted(set(missing)), "resource_blockers": sorted(set(reasons)),
            "observed_resource_numbers_fresh": fresh and capacity["observations_fresh"],
            "disk_enforcement": disk["disk_enforcement"], "aggregate_disk_hard_quota_verified": False,
            "reserve_watch_stop_overshoot_possible": True,
            "proposed_runtime_limits": {"memory_bytes": pg_bytes, "swap_bytes": 0, "cpus": 1,
                                        "pids": 64, "timeout_seconds": 1800, "decoded_file_bytes": record["maximum_decoded_bytes"]},
            "runtime_limits_enforced": False, "owned_failure_cleanup_verified": False,
            "ready": False, "execution_supported": False, "restore_admitted": False,
            "transfer_performed": False, "execution_performed": False}


def _single_db_resource_main(argv, *, stdout):
    parser = argparse.ArgumentParser(description="Offline single-DB resource worksheet; no transfer or restore")
    parser.add_argument("--request-json", type=Path, required=True)
    parser.add_argument("--expected-request-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        record = _diagnostic_record(args.request_json, args.expected_request_sha256)
        stdout.write(json.dumps(single_db_resource_plan(record), sort_keys=True) + "\n")
        return 0
    except (RestoreFailure, OSError, ValueError, TypeError, KeyError):
        stdout.write('{"status":"blocked","code":"single_db_resource_request_rejected","ready":false,"execution_supported":false,"execution_performed":false}\n')
        return 2


def _diagnostic_budget_definition(budget: dict) -> None:
    component_budget = budget.get("schema") == "costflow.same_host_components_budget.v1"
    keys = DIAGNOSTIC_BUDGET_FIELDS | ({"components_plan_sha256"} if component_budget else set())
    if set(budget) != keys or budget["schema"] not in {
            "costflow.same_host_diagnostic_budget.v1", "costflow.same_host_components_budget.v1"}:
        raise RestoreFailure("diagnostic_budget_rejected")
    if component_budget and re.fullmatch(r"[0-9a-f]{64}", str(budget["components_plan_sha256"])) is None:
        raise RestoreFailure("component_budget_binding_rejected")
    for key in ("accepted_decision_reference", "decoded_source_binding_reference",
                "isolated_image_startup_qualification_reference", "controller_loss_cleanup_qualification_reference"):
        if type(budget[key]) is not str or not 1 <= len(budget[key]) <= 256:
            raise RestoreFailure("diagnostic_budget_not_accepted")
    for key in ("precheck_sha256", "source_dump_sha256", "decoded_dump_sha256", "image_startup_sha256"):
        if type(budget[key]) is not str or re.fullmatch(r"[0-9a-f]{64}", budget[key]) is None:
            raise RestoreFailure("diagnostic_budget_rejected")
    if (type(DIAGNOSTIC_INSTANCE) is not str or budget["instance_id"] != DIAGNOSTIC_INSTANCE
            or type(budget["image"]) is not str or not IMMUTABLE_IMAGE_RE.fullmatch(budget["image"])
            or type(budget["image_id"]) is not str or not IMAGE_ID_RE.fullmatch(budget["image_id"])
            or budget["docker_root_dir"] != "/var/lib/docker"):
        raise RestoreFailure("diagnostic_target_rejected")
    for key in ("decoded_bytes", "memory_mib", "pgdata_tmpfs_mib", "production_memory_reserve_bytes",
                "helper_memory_reserve_bytes", "production_root_reserve_bytes", "additional_root_peak_bytes",
                "swap_free_floor_bytes", "timeout_seconds"):
        if type(budget[key]) is not int or not 0 <= budget[key] <= 2**60:
            raise RestoreFailure("diagnostic_budget_rejected")
    if (not 512 <= budget["memory_mib"] <= 1024
            or not 128 <= budget["pgdata_tmpfs_mib"] <= min(512, budget["memory_mib"] - 256)
            or not 1 <= budget["timeout_seconds"] <= 300
            or not 0 < budget["decoded_bytes"] <= 4 * 1024**3
            or budget["helper_memory_reserve_bytes"] < 128 * 1024**2
            or budget["production_memory_reserve_bytes"] <= 0
            or budget["production_root_reserve_bytes"] <= 0
            or budget["additional_root_peak_bytes"] < budget["decoded_bytes"] + 4 * 1024**2):
        raise RestoreFailure("diagnostic_complete_budget_required")
    if component_budget and budget["additional_root_peak_bytes"] < budget["decoded_bytes"] + 20 * 1024**2:
        raise RestoreFailure("component_stdin_root_budget_required")


def _diagnostic_budget(budget: dict, precheck: dict, *, now: datetime) -> dict:
    _diagnostic_budget_definition(budget)
    try:
        observed = datetime.fromisoformat(precheck["observed_at"].replace("Z", "+00:00"))
        age = (now - observed).total_seconds()
        if precheck["schema"] == "costflow.backup_daily_diagnostic.v1":
            host = precheck["host_resources"]
            daily = precheck["daily"]
            if (daily["status"] != "diagnostic_observation"
                    or daily["path_binding"] != "full_parent_directory_and_allowlisted_names_revalidated"
                    or daily["restore_admitted"] is not False
                    or daily["selected"]["name"] not in (daily["today_name"], daily["previous_name"])):
                raise ValueError
            selected = daily["selected"]
        else:
            host = precheck
            selected = precheck["local_backup_check"]["selected_daily"]
        if (host["schema"] != "costflow.same_host_restore_resource_observation.v1"
                or host["status"] != "resource_observation" or precheck["restore_admitted"] is not False
                or not -60 <= age <= 300 or selected["status"] != "hash_observation"
                or selected["stat_unchanged"] is not True
                or selected["sha256"] != budget["source_dump_sha256"]):
            raise ValueError
        root_free = host["root"]["available_bytes"]
        available = host["memory_bytes"]["MemAvailable"]
        swap_free = host["memory_bytes"]["SwapFree"]
        if any(type(v) is not int or not 0 <= v <= 2**60 for v in (root_free, available, swap_free)):
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError):
        raise RestoreFailure("diagnostic_precheck_rejected_or_stale") from None
    memory_required = (budget["memory_mib"] * 1024**2 + budget["helper_memory_reserve_bytes"]
                       + budget["production_memory_reserve_bytes"])
    disk_required = budget["additional_root_peak_bytes"] + budget["production_root_reserve_bytes"]
    if available < memory_required or root_free < disk_required or swap_free < budget["swap_free_floor_bytes"]:
        raise RestoreFailure("diagnostic_headroom_insufficient")
    return {"memory_required_bytes": memory_required, "root_required_bytes": disk_required,
            "deployment_floors_used_as_restore_gate": False}


def _diagnostic_capacity() -> tuple[int, int, int]:
    from scripts.ops_same_host_restore_preflight import parse_meminfo

    with open("/proc/meminfo", "rb") as stream:
        memory = parse_meminfo(stream.read(8193))
    root = os.statvfs("/")
    return memory["MemAvailable"], root.f_bavail * root.f_frsize, memory["SwapFree"]


def _diagnostic_storage_binding(*, include_docker=False):
    """Bind every persistent stage target to the measured root filesystem.

    A different mount needs its own measured and accepted budget; a matching
    DockerRootDir string alone cannot admit it under this root-only contract.
    Recheck directory identities while the child runs to reject mount changes.
    """
    paths = [Path("/"), DIAGNOSTIC_STATE]
    if include_docker:
        paths.append(Path("/var/lib/docker"))
    try:
        identities = []
        for path in paths:
            info = os.stat(path, follow_symlinks=False)
            if (path.resolve() != path.absolute() or not stat.S_ISDIR(info.st_mode)
                    or info.st_uid != 0 or info.st_mode & 0o022
                    or identities and info.st_dev != identities[0][1]):
                raise ValueError
            identities.append((str(path), info.st_dev, info.st_ino))
        return tuple(identities)
    except (OSError, ValueError):
        raise RestoreFailure("diagnostic_storage_not_bound_to_root_budget") from None


def _verify_diagnostic_isolation(*, runner, container_id, dump_path, budget, timeout, restore_components=None):
    result = _run(runner, ["docker", "inspect", "--format", "{{json .}}", container_id], timeout=timeout)
    try:
        item = json.loads(result.stdout or "")
        host, mounts = item["HostConfig"], item["Mounts"]
        expected_tmpfs = {
            "/var/lib/postgresql/data": f"rw,nosuid,nodev,size={budget['pgdata_tmpfs_mib']}m",
            "/tmp": "rw,nosuid,nodev,noexec,size=16m", "/run": "rw,nosuid,nodev,size=16m",
            "/etc/postgresql-custom": "rw,nosuid,nodev,size=16m",
        }
        defaults = _diagnostic_defaults_paths(budget["image"])
        if defaults:
            expected_tmpfs["/etc/postgresql-custom"] += ",mode=0700,uid=105,gid=106"
        if restore_components is not None:
            expected_tmpfs["/recovery"] = f"rw,nosuid,nodev,noexec,size={restore_components['file_tmpfs_mib']}m,mode=0700"
        if (result.returncode != 0 or host["NetworkMode"] != "none"
                or host["ReadonlyRootfs"] is not True or host["Privileged"] is not False
                or host["PidMode"] not in ("", "private") or host["IpcMode"] not in ("", "private")
                or host["UTSMode"] not in ("", "private") or host["UsernsMode"] not in ("", "private")
                or host["RestartPolicy"]["Name"] != "no"
                or host.get("Devices") or host.get("DeviceRequests") or host.get("CapAdd")
                or host.get("VolumesFrom") or host.get("PortBindings")
                or any(value is not None for value in (item["NetworkSettings"].get("Ports") or {}).values())
                or host.get("Tmpfs") != expected_tmpfs
                or item["Config"]["Entrypoint"] != ["/usr/bin/timeout"]
                or item["Config"]["Cmd"][:3] != ["--signal=TERM", "--kill-after=5s", f"{budget['timeout_seconds']}s"]
                or _diagnostic_startup_digest(item["Config"]["Cmd"][3:]) != budget["image_startup_sha256"]
                or item["Config"]["Env"].count("PGDATA=/var/lib/postgresql/data") != 1):
            raise ValueError
        binds = [m for m in mounts if m["Type"] == "bind"]
        expected_binds = {"/restore/input.dump": str(dump_path)}
        expected_binds.update({"/etc/postgresql-custom/" + relative: str(path) for relative, path in defaults.items()})
        if restore_components is not None:
            expected_binds.update({target: str(source) for target, source in restore_components["binds"].items()})
        if (len(binds) != len(expected_binds)
                or {m["Destination"]: m["Source"] for m in binds} != expected_binds
                or any(m["RW"] is not False for m in binds)
                or any(m["Type"] not in ("bind", "tmpfs") for m in mounts)
                or any(m["Type"] == "tmpfs" and m["Destination"] not in expected_tmpfs for m in mounts)):
            raise ValueError
    except (KeyError, ValueError, TypeError, AttributeError):
        raise RestoreFailure("diagnostic_isolation_mismatch") from None


def _diagnostic_defaults_directory():
    # Batch outputs are exclusively new siblings of the existing public inputs.
    base = DIAGNOSTIC_STATE.parent if re.fullmatch(r"batch-[0-9a-f]{64}", DIAGNOSTIC_STATE.name) else DIAGNOSTIC_STATE
    return base / "image-defaults"


def _diagnostic_defaults_paths(image):
    return {relative: _diagnostic_defaults_directory() / relative for relative in SUPABASE_IMAGE_DEFAULTS} if image == SUPABASE_DIAGNOSTIC_IMAGE else {}


def _diagnostic_image_defaults(image):
    """Preserve only hash-bound public defaults obscured by the private tmpfs."""
    from scripts.ops_same_host_restore_preflight import bounded_file

    defaults = _diagnostic_defaults_paths(image)
    try:
        if defaults:
            directory = _diagnostic_defaults_directory()
            info = directory.stat(follow_symlinks=False)
            if (directory.resolve() != directory or not stat.S_ISDIR(info.st_mode)
                    or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o700):
                raise ValueError
        for relative, path in defaults.items():
            facts, _, _ = bounded_file(str(path), limit=8192)
            info = path.stat(follow_symlinks=False)
            if facts["sha256"] != SUPABASE_IMAGE_DEFAULTS[relative] or stat.S_IMODE(info.st_mode) != 0o644:
                raise ValueError
    except (OSError, ValueError):
        raise RestoreFailure("diagnostic_image_defaults_unverified") from None
    return defaults


def _diagnostic_startup_digest(argv):
    if (type(argv) is not list or not 1 <= len(argv) <= 32
            or any(type(arg) is not str or not 1 <= len(arg) <= 512 or not arg.isascii()
                   or any(character in arg for character in "\x00\r\n") for arg in argv)):
        raise RestoreFailure("diagnostic_image_startup_unverified")
    return hashlib.sha256(json.dumps(argv, separators=(",", ":")).encode("ascii")).hexdigest()


def _diagnostic_startup(*, runner, budget):
    result = _run(runner, ["docker", "image", "inspect", "--format", "{{json .Config}}", budget["image"]], timeout=10)
    try:
        config = json.loads(result.stdout or "")
        entrypoint, command = config["Entrypoint"], config["Cmd"]
        if result.returncode != 0 or any(value is not None and type(value) is not list for value in (entrypoint, command)):
            raise ValueError
        argv = (entrypoint or []) + (command or [])
        if _diagnostic_startup_digest(argv) != budget["image_startup_sha256"]:
            raise ValueError
    except (KeyError, ValueError, TypeError, AttributeError):
        raise RestoreFailure("diagnostic_image_startup_unverified") from None
    # This image-local timer remains PID1 after the host controller disappears.
    # The accepted startup qualification must prove this exact image contains
    # GNU timeout and can start with its pinned original argv under these caps.
    return ["--signal=TERM", "--kill-after=5s", f"{budget['timeout_seconds']}s", *argv]


def _diagnostic_cached_image(*, runner, budget):
    image_id, _ = _image_provenance(runner=runner, image=budget["image"], timeout=10)
    if image_id != budget["image_id"]:
        raise RestoreFailure("diagnostic_image_id_mismatch")
    volumes = _run(runner, ["docker", "image", "inspect", "--format", "{{json .Config.Volumes}}", budget["image"]], timeout=10)
    try:
        declared = json.loads(volumes.stdout or "")
        if (volumes.returncode != 0 or declared is not None and
                (type(declared) is not dict or not set(declared) <= {
                    "/var/lib/postgresql/data", "/tmp", "/run", "/etc/postgresql-custom"})):
            raise ValueError
    except (ValueError, TypeError):
        raise RestoreFailure("diagnostic_image_volume_unverified") from None
    return image_id, _diagnostic_startup(runner=runner, budget=budget), _diagnostic_image_defaults(budget["image"])


def _bounded_child_started(process, observer, terminate_descendants):
    if terminate_descendants:
        from scripts.phase7s_pytest_lanes import _lane_process_identity

        process._costflow_spawn_identity = _lane_process_identity(process.pid)
    if observer is not None:
        observer("started", process)


def _bounded_child_finished(process, observer, terminate_descendants):
    finished = False
    try:
        if terminate_descendants:
            from scripts.phase7s_pytest_lanes import _terminate_lane_process

            if not _terminate_lane_process(process, grace=0.5)["cleanup_complete"]:
                raise RestoreFailure("diagnostic_owned_process_group_cleanup_unverified")
        else:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
        finished = True
    finally:
        if observer is not None:
            observer("finished" if finished else "cleanup_failed", process)


def _bounded_decode(source_fd, output_fd, *, binary_fd, maximum_bytes, timeout, check_capacity,
                    synthetic_observer=None, child_observer=None, terminate_descendants=False):
    return _bounded_zstd(source_fd, output_fd, binary_fd=binary_fd, maximum_bytes=maximum_bytes,
        timeout=timeout, check_capacity=check_capacity, synthetic_observer=synthetic_observer,
        child_observer=child_observer, terminate_descendants=terminate_descendants, compress=False)


def _bounded_zstd(source_fd, output_fd, *, binary_fd, maximum_bytes, timeout, check_capacity,
                  synthetic_observer=None, child_observer=None, terminate_descendants=False,
                  compress=False):
    """Stream one already bound source FD to a new private file with hard caps."""
    import resource

    def limits():
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_FSIZE, (maximum_bytes, maximum_bytes))
        resource.setrlimit(resource.RLIMIT_AS, (256 * 1024**2, 256 * 1024**2))
        resource.setrlimit(resource.RLIMIT_CPU, (timeout, timeout))
        os.nice(10)

    os.lseek(source_fd, 0, os.SEEK_SET)
    finish = time.monotonic() + timeout
    mode = (["--compress", "-1", "--threads=1", "--stdout", "--quiet"] if compress else
            ["--decompress", "--stdout", "--quiet", "--memory=128MiB"])
    process = subprocess.Popen([f"/proc/self/fd/{binary_fd}", *mode], stdin=source_fd, stdout=output_fd,
                               stderr=subprocess.PIPE if synthetic_observer is not None else subprocess.DEVNULL,
                               pass_fds=(binary_fd,), preexec_fn=limits,
                               env={"LANG": "C", "LC_ALL": "C"}, start_new_session=True)
    prefix, stderr_bytes = bytearray(), 0
    if process.stderr is not None:
        os.set_blocking(process.stderr.fileno(), False)

    def drain():
        nonlocal stderr_bytes
        if process.stderr is None:
            return
        while True:
            try:
                chunk = os.read(process.stderr.fileno(), 65536)
            except BlockingIOError:
                return
            if not chunk:
                return
            stderr_bytes += len(chunk)
            prefix.extend(chunk[:max(0, 4096 - len(prefix))])
            if stderr_bytes >= 65536:
                raise RestoreFailure("diagnostic_decode_stderr_limit")
    try:
        _bounded_child_started(process, child_observer, terminate_descendants)
        while process.poll() is None:
            check_capacity()
            drain()
            if time.monotonic() >= finish:
                raise RestoreFailure("diagnostic_decode_timeout")
            time.sleep(0.1)
        check_capacity()
        drain()
        if process.returncode != 0:
            raise RestoreFailure("diagnostic_decode_failed_or_limit")
        os.fsync(output_fd)
        size = os.fstat(output_fd).st_size
        if not 0 < size <= maximum_bytes:
            raise RestoreFailure("diagnostic_decoded_size_rejected")
    finally:
        _bounded_child_finished(process, child_observer, terminate_descendants)
        if synthetic_observer is not None:
            synthetic_observer(returncode=process.returncode, stderr=bytes(prefix),
                stderr_bytes=stderr_bytes, error=sys.exc_info()[1])
            process.stderr.close()


def _decode_budget_definition(budget):
    keys = {"schema", "instance_id", "accepted_decision_reference", "precheck_sha256", "source_dump_name",
            "source_dump_sha256", "source_bytes", "decoder_sha256", "maximum_decoded_bytes",
            "timeout_seconds", "production_memory_reserve_bytes", "helper_memory_reserve_bytes",
            "production_root_reserve_bytes", "additional_root_peak_bytes", "swap_free_floor_bytes"}
    try:
        if (set(budget) != keys or budget["schema"] != "costflow.same_host_decode_budget.v1"
                or type(DIAGNOSTIC_INSTANCE) is not str or budget["instance_id"] != DIAGNOSTIC_INSTANCE
                or type(budget["accepted_decision_reference"]) is not str
                or not 1 <= len(budget["accepted_decision_reference"]) <= 256):
            raise ValueError
        for key in ("precheck_sha256", "source_dump_sha256", "decoder_sha256"):
            if type(budget[key]) is not str or re.fullmatch("[0-9a-f]{64}", budget[key]) is None:
                raise ValueError
        for key in keys - {"schema", "instance_id", "accepted_decision_reference", "precheck_sha256",
                           "source_dump_name", "source_dump_sha256", "decoder_sha256"}:
            if type(budget[key]) is not int or not 0 <= budget[key] <= 2**60:
                raise ValueError
        if (not 0 < budget["maximum_decoded_bytes"] <= 4 * 1024**3
                or not 0 < budget["source_bytes"] <= 256 * 1024**2
                or not 1 <= budget["timeout_seconds"] <= 180
                or budget["helper_memory_reserve_bytes"] < 128 * 1024**2
                or min(budget["production_memory_reserve_bytes"], budget["production_root_reserve_bytes"]) <= 0
                or budget["additional_root_peak_bytes"] < budget["maximum_decoded_bytes"] + 4 * 1024**2):
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError):
        raise RestoreFailure("diagnostic_decode_budget_or_precheck_rejected") from None


def _decode_budget(budget, precheck, *, now):
    _decode_budget_definition(budget)
    try:
        captured = datetime.fromisoformat(precheck["observed_at"].replace("Z", "+00:00"))
        if not -60 <= (now - captured).total_seconds() <= 300:
            raise ValueError
        from scripts.ops_backup_daily_diagnostics import allowed_names

        daily, host = precheck["daily"], precheck["host_resources"]
        selected = daily["selected"]
        if (precheck["schema"] != "costflow.backup_daily_diagnostic.v1" or precheck["restore_admitted"] is not False
                or daily["status"] != "diagnostic_observation" or daily["restore_admitted"] is not False
                or daily["path_binding"] != "full_parent_directory_and_allowlisted_names_revalidated"
                or budget["source_dump_name"] not in allowed_names(captured)[:2]
                or selected["name"] != budget["source_dump_name"] or selected["sha256"] != budget["source_dump_sha256"]
                or selected["bytes"] != budget["source_bytes"] or selected["stat_unchanged"] is not True
                or selected["format"] != "zstd_magic" or selected["status"] != "hash_observation"
                or host["schema"] != "costflow.same_host_restore_resource_observation.v1"
                or host["status"] != "resource_observation"):
            raise ValueError
        memory_required = 256 * 1024**2 + budget["helper_memory_reserve_bytes"] + budget["production_memory_reserve_bytes"]
        disk_required = budget["additional_root_peak_bytes"] + budget["production_root_reserve_bytes"]
        memory, disk, swap = host["memory_bytes"]["MemAvailable"], host["root"]["available_bytes"], host["memory_bytes"]["SwapFree"]
        if (any(type(value) is not int or not 0 <= value <= 2**60 for value in (memory, disk, swap))
                or memory < memory_required or disk < disk_required or swap < budget["swap_free_floor_bytes"]):
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError):
        raise RestoreFailure("diagnostic_decode_budget_or_precheck_rejected") from None
    return {"memory_required_bytes": memory_required, "root_required_bytes": disk_required,
            "decoder_address_space_limit_bytes": 256 * 1024**2, "decoder_window_limit_bytes": 128 * 1024**2,
            "maximum_decoded_bytes": budget["maximum_decoded_bytes"], "deployment_floors_used_as_restore_gate": False}


def _decode_main(argv, *, stdout, synthetic_observer=None, helper_envelope=None, shared_lock_fd=None):
    from scripts import ops_backup_daily_diagnostics as daily
    from scripts.ops_same_host_restore_preflight import bounded_file

    parser = argparse.ArgumentParser(description="Bounded private zstd decode; no DB or transfer")
    parser.add_argument("--budget-json", type=Path, required=True)
    parser.add_argument("--expected-budget-sha256", required=True)
    parser.add_argument("--precheck-json", type=Path, required=True)
    parser.add_argument("--json-out", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    record = {"schema": "costflow.same_host_decode_result.v1", "status": "blocked", "mode": "apply" if args.apply else "plan",
              "production_backup_changed": False, "container_or_database_created": False, "offhost_transfer_performed": False,
              "restore_admitted": False, "archive_readability_qualified": False, "cleanup": "not_needed"}
    output_fd = source_fd = directory_fd = binary_fd = decoded_fd = lock_fd = attempt_fd = None
    decoded_path = None
    output = args.json_out.absolute()
    success = False
    stage = "input_validation"
    try:
        if (output.resolve().is_relative_to(ROOT) or output.parent.resolve() != output.parent
                or output.parent.stat().st_uid != os.geteuid() or stat.S_IMODE(output.parent.stat().st_mode) != 0o700):
            raise RestoreFailure("diagnostic_private_new_output_required")
        stage = "output_create"
        output_fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        stage = "budget_read"
        budget = _diagnostic_record(args.budget_json, args.expected_budget_sha256)
        stage = "precheck_read"
        precheck = _diagnostic_record(args.precheck_json, budget.get("precheck_sha256"))
        stage = "budget_admission"
        record["resource_admission"] = _decode_budget(budget, precheck, now=datetime.now(UTC))
        record["budget_sha256"] = args.expected_budget_sha256
        record["status"] = "planned"
        if args.apply:
            import fcntl

            stage = "private_root_route"
            if (os.getuid() != 0 or os.geteuid() != 0 or output.parent != DIAGNOSTIC_STATE
                    or any(path.absolute().parent != DIAGNOSTIC_STATE for path in (args.budget_json, args.precheck_json))):
                raise RestoreFailure("diagnostic_private_root_decode_route_required")
            stage = "root_storage_binding"
            storage_binding = _diagnostic_storage_binding()
            record["root_storage_binding"] = storage_binding
            stage = "lock_acquire"
            lock_fd = (os.dup(shared_lock_fd) if shared_lock_fd is not None else
                       os.open(DIAGNOSTIC_STATE / "same-host-restore.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600))
            lock_info = os.fstat(lock_fd)
            if (not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != 0 or lock_info.st_mode & 0o077 or lock_info.st_nlink != 1):
                raise RestoreFailure("diagnostic_lock_rejected")
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            deadline = time.monotonic() + budget["timeout_seconds"]

            def capacity(initial=False):
                if helper_envelope is not None:
                    helper_envelope.check_work()
                if _diagnostic_storage_binding() != storage_binding:
                    raise RestoreFailure("diagnostic_storage_binding_changed")
                memory, disk, swap = _diagnostic_capacity()
                memory_floor = record["resource_admission"]["memory_required_bytes"] if initial else budget["production_memory_reserve_bytes"] + budget["helper_memory_reserve_bytes"]
                disk_floor = record["resource_admission"]["root_required_bytes"] if initial else budget["production_root_reserve_bytes"]
                if time.monotonic() >= deadline or memory < memory_floor or disk < disk_floor or swap < budget["swap_free_floor_bytes"]:
                    raise RestoreFailure("diagnostic_decode_deadline_or_reserve_breached")

            stage = "live_admission"
            capacity(initial=True)
            stage = "decoder_path_hash"
            decoder, _, _ = bounded_file("/usr/bin/zstd", limit=16 * 1024**2)
            if decoder["sha256"] != budget["decoder_sha256"]:
                raise RestoreFailure("diagnostic_decoder_identity_mismatch")
            stage = "decoder_executable_bind"
            binary_fd = os.open("/usr/bin/zstd", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            binary_before = os.fstat(binary_fd)
            if (not stat.S_ISREG(binary_before.st_mode) or binary_before.st_uid != 0 or binary_before.st_mode & 0o022
                    or binary_before.st_nlink != 1 or not binary_before.st_mode & 0o111
                    or not 0 < binary_before.st_size <= 16 * 1024**2):
                raise RestoreFailure("diagnostic_decoder_identity_mismatch")
            with os.fdopen(os.dup(binary_fd), "rb") as binary:
                binary_digest, binary_bytes = hashlib.sha256(), 0
                for block in iter(lambda: binary.read(65536), b""):
                    capacity()
                    binary_bytes += len(block)
                    if binary_bytes > binary_before.st_size:
                        raise RestoreFailure("diagnostic_decoder_identity_mismatch")
                    binary_digest.update(block)
                if (binary_bytes != binary_before.st_size or binary_digest.hexdigest() != budget["decoder_sha256"]
                        or _diagnostic_file_identity(os.fstat(binary_fd)) != _diagnostic_file_identity(binary_before)):
                    raise RestoreFailure("diagnostic_decoder_identity_mismatch")
            stage = "source_directory_bind"
            directory_fd, parents = daily.open_directory()
            directory_before = os.fstat(directory_fd)
            captured = datetime.fromisoformat(precheck["observed_at"].replace("Z", "+00:00"))
            today, previous, allowed = daily.allowed_names(captured)
            snapshot = daily.names_snapshot(directory_fd, allowed)
            source_name = budget["source_dump_name"]
            if (any(snapshot[name + suffix]["status"] == "present" for name in (today, previous)
                    for suffix in (".partial", ".tmp"))
                    or source_name == previous and snapshot[today]["status"] != "absent"):
                raise RestoreFailure("diagnostic_decode_selection_changed")
            stage = "source_leaf_predicates"
            source_info = daily.leaf_stat(directory_fd, source_name)
            if daily.leaf_predicates(source_info, datetime.now(UTC)) or source_info.st_size != budget["source_bytes"]:
                raise RestoreFailure("diagnostic_decode_source_rejected")
            stage = "source_file_bind"
            source_fd = os.open(source_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOATIME, dir_fd=directory_fd)
            if _diagnostic_file_identity(os.fstat(source_fd)) != _diagnostic_file_identity(source_info):
                raise RestoreFailure("diagnostic_decode_source_changed_before_open")

            def source_hash():
                os.lseek(source_fd, 0, os.SEEK_SET)
                digest, count = hashlib.sha256(), 0
                while True:
                    capacity()
                    block = os.read(source_fd, 65536)
                    if not block:
                        break
                    count += len(block)
                    if count > budget["source_bytes"]:
                        raise RestoreFailure("diagnostic_decode_source_changed")
                    digest.update(block)
                if (count != budget["source_bytes"] or digest.hexdigest() != budget["source_dump_sha256"]
                        or _diagnostic_file_identity(os.fstat(source_fd)) != _diagnostic_file_identity(source_info)):
                    raise RestoreFailure("diagnostic_decode_source_changed")
                daily.recheck_directory(parents, directory_before, snapshot)

            stage = "source_hash_before"
            source_hash()
            stage = "attempt_reserve"
            attempt_fd = os.open(DIAGNOSTIC_STATE / f"decode-attempt-{args.expected_budget_sha256}.json",
                                 os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            os.write(attempt_fd, b'{"state":"reserved_before_decode"}\n')
            os.fsync(attempt_fd)
            state_fd = os.open(DIAGNOSTIC_STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(state_fd)
            finally:
                os.close(state_fd)
            decoded_path = DIAGNOSTIC_STATE / f"decoded-{args.expected_budget_sha256}.dump"
            stage = "decoded_file_create"
            decoded_fd = os.open(decoded_path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            if helper_envelope is not None:
                bound = {"state": "decoded_created", "identity": list(_diagnostic_file_identity(os.fstat(decoded_fd)))}
                os.write(attempt_fd, (json.dumps(bound, sort_keys=True) + "\n").encode("ascii"))
                os.fsync(attempt_fd)
                directory = os.open(DIAGNOSTIC_STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            stage = "decode_process"
            _bounded_decode(source_fd, decoded_fd, binary_fd=binary_fd, maximum_bytes=budget["maximum_decoded_bytes"],
                            timeout=budget["timeout_seconds"], check_capacity=capacity, synthetic_observer=synthetic_observer)
            stage = "source_hash_after"
            source_hash()
            stage = "decoded_readback"
            if (_diagnostic_file_identity(os.fstat(binary_fd)) != _diagnostic_file_identity(binary_before)
                    or _diagnostic_file_identity(os.stat("/usr/bin/zstd", follow_symlinks=False)) != _diagnostic_file_identity(binary_before)):
                raise RestoreFailure("diagnostic_decoder_identity_changed")
            os.lseek(decoded_fd, 0, os.SEEK_SET)
            decoded_before = os.fstat(decoded_fd)
            if os.read(decoded_fd, 5) != b"PGDMP":
                raise RestoreFailure("diagnostic_decoded_format_rejected")
            os.lseek(decoded_fd, 0, os.SEEK_SET)
            digest, decoded_count = hashlib.sha256(), 0
            while True:
                capacity()
                block = os.read(decoded_fd, 65536)
                if not block:
                    break
                decoded_count += len(block)
                if decoded_count > decoded_before.st_size:
                    raise RestoreFailure("diagnostic_decoded_file_changed")
                digest.update(block)
            decoded_info = os.fstat(decoded_fd)
            if (not stat.S_ISREG(decoded_info.st_mode) or decoded_info.st_uid != 0 or decoded_info.st_mode & 0o077
                    or decoded_info.st_nlink != 1 or decoded_count != decoded_before.st_size
                    or _diagnostic_file_identity(decoded_info) != _diagnostic_file_identity(decoded_before)
                    or _diagnostic_file_identity(decoded_info) != _diagnostic_file_identity(os.stat(decoded_path, follow_symlinks=False))):
                raise RestoreFailure("diagnostic_decoded_file_changed")
            record.update(status="decoded_source_bound", source_sha256=budget["source_dump_sha256"],
                          decoded_sha256=digest.hexdigest(), decoded_bytes=decoded_info.st_size,
                          decoded_basename=decoded_path.name, decoder_sha256=budget["decoder_sha256"])
            success = True
    except (RestoreFailure, daily.Rejected, OSError, ValueError, TypeError, AttributeError, KeyError) as error:
        record.update(failure_stage=stage, exception_type=type(error).__name__, errno=error.errno if isinstance(error, OSError) else None)
        if isinstance(error, daily.Rejected):
            record["source_failure"] = error.record
        record.update(status="blocked", error_code=error.error_code if isinstance(error, RestoreFailure) else "diagnostic_decode_local_operation_rejected")
    except (KeyboardInterrupt, SystemExit) as error:
        record.update(failure_stage=stage, exception_type=type(error).__name__, errno=None)
        record.update(status="blocked", error_code="diagnostic_decode_interrupted")
    finally:
        if decoded_fd is not None and not success:
            try:
                if _diagnostic_file_identity(os.fstat(decoded_fd)) != _diagnostic_file_identity(os.stat(decoded_path, follow_symlinks=False)):
                    raise ValueError
                decoded_path.unlink()
                record["cleanup"] = "owned_partial_removed"
            except (OSError, ValueError) as error:
                record["cleanup_failure"] = {"stage": "decode_partial_remove", "exception_type": type(error).__name__,
                                             "errno": error.errno if isinstance(error, OSError) else None}
                record.update(status="blocked", cleanup="unverified_partial_retained")
        if attempt_fd is not None:
            try:
                os.write(attempt_fd, (json.dumps({"state": "terminal", "status": record["status"], "cleanup": record["cleanup"]}) + "\n").encode("ascii"))
                os.fsync(attempt_fd)
            except OSError as error:
                record["terminal_failure"] = {"stage": "decode_terminal_persist", "exception_type": type(error).__name__, "errno": error.errno}
                record.update(status="blocked", error_code="diagnostic_decode_terminal_not_persisted")
        for fd in (attempt_fd, decoded_fd, source_fd, binary_fd, directory_fd, lock_fd):
            if fd is not None:
                os.close(fd)
        raw = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
        if output_fd is not None:
            os.write(output_fd, raw)
            os.fsync(output_fd)
            os.close(output_fd)
        stdout.write(raw.decode("ascii"))
    return 0 if record["status"] in ("planned", "decoded_source_bound") else 2


def _component_read(descriptor, *, maximum, collect=False, check=lambda: None):
    """Hash a private artifact through the retained no-follow directory adapter."""
    from scripts.server_rebuild_reference import ReferenceError, _private_parent

    if (type(descriptor) is not dict or set(descriptor) != {"path", "sha256", "bytes"}
            or type(descriptor["path"]) is not str or re.fullmatch(r"/[A-Za-z0-9_./-]+", descriptor["path"]) is None
            or type(descriptor["bytes"]) is not int
            or not 0 < descriptor["bytes"] <= maximum
            or re.fullmatch(r"[0-9a-f]{64}", str(descriptor["sha256"])) is None):
        raise RestoreFailure("component_artifact_descriptor_rejected")
    path, content, header, digest = Path(descriptor["path"]), bytearray(), b"", hashlib.sha256()
    try:
        with _private_parent(path) as (parent, check_parent):
            check_parent()
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            try:
                before = os.fstat(fd)
                if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.geteuid()
                        or stat.S_IMODE(before.st_mode) != 0o600 or before.st_nlink != 1
                        or before.st_size != descriptor["bytes"]):
                    raise RestoreFailure("component_artifact_private_identity_rejected")
                count = 0
                while True:
                    check()
                    block = os.read(fd, min(65536, descriptor["bytes"] + 1 - count))
                    if not block:
                        break
                    count += len(block)
                    if count > descriptor["bytes"]:
                        raise RestoreFailure("component_artifact_changed")
                    header = (header + block)[:5]
                    digest.update(block)
                    if collect:
                        content.extend(block)
                check_parent()
                if (count != descriptor["bytes"] or digest.hexdigest() != descriptor["sha256"]
                        or any(_diagnostic_file_identity(info) != _diagnostic_file_identity(before) for info in
                               (os.fstat(fd), os.stat(path.name, dir_fd=parent, follow_symlinks=False)))):
                    raise RestoreFailure("component_artifact_changed")
            finally:
                os.close(fd)
    except (ReferenceError, OSError) as exc:
        raise RestoreFailure("component_artifact_path_rejected") from exc
    return header, bytes(content)


def _component_record(path, expected_sha256, *, return_raw=False):
    from scripts.server_rebuild_reference import unique_object

    raw = _component_read({"path": str(path), "sha256": expected_sha256, "bytes": path.stat().st_size},
                          maximum=512 * 1024, collect=True)[1]
    def invalid(_):
        raise RestoreFailure("component_record_rejected")
    value = json.loads(raw, object_pairs_hook=unique_object, parse_constant=invalid)
    if type(value) is not dict:
        raise RestoreFailure("component_record_rejected")
    return (value, raw) if return_raw else value


def _component_sql(descriptor, *, kind, check=lambda: None):
    raw = _component_read(descriptor, maximum=65536, collect=True, check=check)[1]
    try:
        sql = raw.decode("utf-8")
    except UnicodeError as exc:
        raise RestoreFailure("component_sql_rejected") from exc
    # This is reviewed executable SQL, not a general pg_dumpall interpreter.
    # No psql metacommands, database switching, or bootstrap-executor mutation.
    stripped = re.sub(r"(?m)^\s*--[^\n]*", "", sql)
    statements = [value.strip() for value in stripped.split(";") if value.strip()]
    prefixes = {"globals": r"(?:CREATE ROLE|ALTER ROLE|GRANT|REVOKE|COMMENT ON ROLE)\s",
                "metadata": r"(?:ALTER DATABASE|ALTER ROLE|GRANT|REVOKE|COMMENT ON DATABASE)\s", "oracle": r"(?:SELECT|WITH|SHOW)\s"}
    if (not statements or "\\" in stripped or "\x00" in sql or "/*" in sql
            or any(re.match(prefixes[kind], value, re.I) is None for value in statements)
            or kind in {"globals", "metadata"} and re.search(r"\b(?:CURRENT_USER|CURRENT_ROLE|SESSION_USER)\b", stripped, re.I)
            or kind in {"globals", "metadata"} and any(re.match(r"ALTER ROLE\s+ALL(?:\s|$)", value, re.I) for value in statements)
            or kind == "globals" and re.search(r"\bsupabase_admin\b", stripped, re.I)
            or kind == "metadata" and any(re.match(r'^ALTER ROLE\s+(?:"supabase_admin"|supabase_admin)(?:\s|$)', value, re.I) for value in statements)
            or kind == "metadata" and "{target_database}" not in stripped):
        raise RestoreFailure("component_sql_rejected")
    if kind == "metadata" and any(re.match(
            r'(?:ALTER DATABASE \{target_database\} (?:OWNER TO|SET|RESET)|'
            r'ALTER ROLE [A-Za-z_"0-9]+ IN DATABASE \{target_database\} (?:SET|RESET)|'
            r'(?:GRANT|REVOKE) .+ ON DATABASE \{target_database\} |COMMENT ON DATABASE \{target_database\} IS)',
            value, re.I) is None for value in statements):
        raise RestoreFailure("component_database_metadata_rejected")
    return raw


def _component_archive(descriptor, *, maximum_bytes, check=lambda: None):
    import io

    raw = _component_read(descriptor, maximum=16 * 1024**2, collect=True, check=check)[1]
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            return _component_tar_members(archive, maximum_bytes=maximum_bytes, check=check)
    except (tarfile.TarError, OSError, ValueError) as exc:
        raise RestoreFailure("component_archive_rejected") from exc


def _component_tar_members(archive, *, maximum_bytes, check=lambda: None,
                           retain_payload=True, maximum_member_bytes=16 * 1024**2):
    """Retain the component tar rules for bounded, unextracted backup intake too."""
    from pathlib import PurePosixPath

    members, names, total = [], set(), 0
    try:
        for member in archive:
            check()
            name = member.name.removesuffix("/")
            parts = PurePosixPath(name).parts
            if (not parts or name.startswith("/") or "\\" in name or "//" in name
                    or any(part in (".", "..") for part in name.split("/"))
                    or any(ord(char) < 32 or ord(char) == 127 for char in name)
                    or len(name) > 1024 or len(parts) > 16 or name in names or len(names) >= 512
                    or member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE)
                    or member.pax_headers or member.sparse is not None
                    or member.offset_data - member.offset != 512
                    or not 0 <= member.mode <= 0o777 or not 0 <= member.uid <= 2**31 - 1
                    or not 0 <= member.gid <= 2**31 - 1 or not 0 <= member.size <= maximum_member_bytes
                    or member.isdir() and member.size != 0):
                raise RestoreFailure("component_archive_member_rejected")
            names.add(name)
            total += member.size
            if total > maximum_bytes:
                raise RestoreFailure("component_archive_size_exceeded")
            payload, digest, count = bytearray(), hashlib.sha256(), 0
            stream = None if member.isdir() else archive.extractfile(member)
            try:
                while stream is not None and count < member.size:
                    check()
                    chunk = stream.read(min(65536, member.size - count))
                    if not chunk:
                        raise RestoreFailure("component_archive_truncated")
                    count += len(chunk)
                    digest.update(chunk)
                    if retain_payload:
                        payload.extend(chunk)
            finally:
                if stream is not None:
                    stream.close()
            row = {"name": name, "directory": member.isdir(), "bytes": member.size,
                   "sha256": digest.hexdigest(), "mode": member.mode, "uid": member.uid, "gid": member.gid}
            if retain_payload:
                row["payload"] = bytes(payload)
            members.append(row)
        # A file may never act as an ancestor of another member.
        files = {member["name"] for member in members if not member["directory"]}
        if any(any(str(parent) in files for parent in PurePosixPath(name).parents) for name in names):
            raise RestoreFailure("component_archive_path_collision")
    except (tarfile.TarError, OSError, ValueError) as exc:
        raise RestoreFailure("component_archive_rejected") from exc
    return members, total


def _component_plan(path, expected_sha256, *, budget, check=lambda: None, deferred_primary=False):
    plan = _component_record(path, expected_sha256)
    required = {"schema", "coverage", "source_fingerprint_sha256", "canonical_snapshot_sha256",
                "business_manifest_sha256", "globals", "databases", "archives", "file_inventory",
                "file_tmpfs_mib", "maximum_expanded_file_bytes", "restored_pgdata_peak_bytes",
                "independent_oracles", "bootstrap_mapping_review_sha256", "target_adaptation_sha256"}
    if (set(plan) != required or plan["schema"] != "costflow.restore_components.v1"
            or plan["independent_oracles"] is not True
            or any(re.fullmatch(r"[0-9a-f]{64}", str(plan[key])) is None for key in
                   ("source_fingerprint_sha256", "canonical_snapshot_sha256", "business_manifest_sha256",
                    "bootstrap_mapping_review_sha256", "target_adaptation_sha256"))):
        raise RestoreFailure("component_plan_rejected")
    if (type(plan["file_tmpfs_mib"]) is not int or not 1 <= plan["file_tmpfs_mib"] <= 128
            or type(plan["maximum_expanded_file_bytes"]) is not int
            or not 0 <= plan["maximum_expanded_file_bytes"] <= min(32 * 1024**2, plan["file_tmpfs_mib"] * 1024**2)
            or type(plan["restored_pgdata_peak_bytes"]) is not int
            or not 0 < plan["restored_pgdata_peak_bytes"] <= budget["pgdata_tmpfs_mib"] * 1024**2
            or budget["pgdata_tmpfs_mib"] + plan["file_tmpfs_mib"] + 48 > budget["memory_mib"] - 256):
        raise RestoreFailure("component_aggregate_budget_rejected")
    coverage_ref = plan["coverage"]
    if type(coverage_ref) is not dict or set(coverage_ref) != {"path", "sha256"}:
        raise RestoreFailure("component_coverage_rejected")
    coverage, coverage_raw = _component_record(Path(coverage_ref["path"]), coverage_ref["sha256"], return_raw=True)
    validate_recovery_coverage(Path(coverage_ref["path"]), expected_sha256=coverage_ref["sha256"],
        source_fingerprint_sha256=plan["source_fingerprint_sha256"], dump_sha256=budget["decoded_dump_sha256"],
        canonical_snapshot_sha256=plan["canonical_snapshot_sha256"], business_manifest_sha256=plan["business_manifest_sha256"],
        raw_bytes=coverage_raw)
    if coverage["services"]["db"] != {"reference": budget["image"], "image_id": budget["image_id"]}:
        raise RestoreFailure("component_database_image_binding_mismatch")
    def bind(descriptor, expected):
        if descriptor["sha256"] != expected["sha256"] or descriptor["bytes"] != expected["bytes"]:
            raise RestoreFailure("component_coverage_artifact_mismatch")
    def oracle(value):
        if type(value) is not dict or set(value) != {"sql", "expected_stdout_sha256", "source_sha256"}:
            raise RestoreFailure("component_oracle_rejected")
        if any(re.fullmatch(r"[0-9a-f]{64}", str(value[key])) is None for key in ("expected_stdout_sha256", "source_sha256")):
            raise RestoreFailure("component_oracle_rejected")
        value["sql_bytes"] = _component_sql(value["sql"], kind="oracle", check=check)
    globals_ = plan["globals"]
    if type(globals_) is not dict or set(globals_) != {"raw", "reconciled_sql", "oracle"}:
        raise RestoreFailure("component_globals_rejected")
    bind(globals_["raw"], coverage["components"]["globals"])
    _component_read(globals_["raw"], maximum=16 * 1024**2, check=check)
    globals_["sql_bytes"] = _component_sql(globals_["reconciled_sql"], kind="globals", check=check)
    oracle(globals_["oracle"])
    databases = plan["databases"]
    if (type(databases) is not dict or set(databases) != set(coverage["databases"])
            or len(databases) > 16 or set(plan["archives"]) != {"files", "configuration", "attachments"}):
        raise RestoreFailure("component_inventory_rejected")
    binds, targets = {}, set()
    for index, (source, value) in enumerate(sorted(databases.items())):
        if (type(value) is not dict or set(value) != {"target", "dump", "metadata_sql", "oracle", "sequence_values"}
                or type(value["target"]) is not str or re.fullmatch(r"costflow_restore_[a-z0-9_]{1,40}", value["target"]) is None
                or value["target"] in targets):
            raise RestoreFailure("component_database_mapping_rejected")
        targets.add(value["target"])
        bind(value["dump"], coverage["databases"][source])
        if deferred_primary and source == "postgres":
            # The batch has not decoded its immutable source yet. Bind its
            # declared result here; the ordinary restore rehashes actual bytes.
            descriptor = value["dump"]
            if (type(descriptor) is not dict or set(descriptor) != {"path", "sha256", "bytes"}
                    or type(descriptor["path"]) is not str
                    or re.fullmatch(r"/[A-Za-z0-9_./-]+", descriptor["path"]) is None
                    or descriptor["sha256"] != budget["decoded_dump_sha256"]
                    or type(descriptor["bytes"]) is not int or descriptor["bytes"] != budget["decoded_bytes"]):
                raise RestoreFailure("batch_primary_decode_binding_mismatch")
        elif _component_read(value["dump"], maximum=4 * 1024**3, check=check)[0] != b"PGDMP":
            raise RestoreFailure("component_custom_dump_required")
        value["dump_location"] = f"/restore/components/{index}.dump"
        binds[value["dump_location"]] = Path(value["dump"]["path"])
        value["metadata_bytes"] = _component_sql(value["metadata_sql"], kind="metadata", check=check)
        oracle(value["oracle"])
        sequence_ref = value["sequence_values"]
        if coverage["capture"]["mode"] == "coordinated_snapshots":
            sequence_capture = coverage["capture"]["coordinated"]["sequences"][source]
            bind(sequence_ref, sequence_capture["artifact"])
            if value["oracle"]["source_sha256"] != coverage["capture"]["coordinated"]["database_snapshots"][source]["oracle"]["artifact_sha256"]:
                raise RestoreFailure("component_database_oracle_binding_mismatch")
        value["sequences"] = []
        if sequence_ref is not None:
            _component_read(sequence_ref, maximum=512 * 1024, check=check)
            sequences = _component_record(Path(sequence_ref["path"]), sequence_ref["sha256"])
            if (set(sequences) != {"schema", "database", "sequences"}
                    or sequences["schema"] != "costflow.fenced_sequence_values.v1" or sequences["database"] != source
                    or type(sequences["sequences"]) is not list or len(sequences["sequences"]) > 512):
                raise RestoreFailure("component_sequence_artifact_rejected")
            seen = set()
            for row in sequences["sequences"]:
                if (type(row) is not dict or set(row) != {"schema", "name", "last_value", "is_called"}
                        or any(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", str(row[key])) is None for key in ("schema", "name"))
                        or type(row["last_value"]) is not int or not -(2**63) <= row["last_value"] <= 2**63-1
                        or type(row["is_called"]) is not bool or (row["schema"], row["name"]) in seen):
                    raise RestoreFailure("component_sequence_artifact_rejected")
                seen.add((row["schema"], row["name"]))
            value["sequences"] = sequences["sequences"]
        if source == "postgres" and value["oracle"]["source_sha256"] != plan["business_manifest_sha256"]:
            raise RestoreFailure("component_business_oracle_binding_mismatch")
    archive_members, inventory, total = {}, [], 0
    for name, descriptor in plan["archives"].items():
        bind(descriptor, coverage["components"][name])
        members, expanded = _component_archive(descriptor, maximum_bytes=plan["maximum_expanded_file_bytes"], check=check)
        archive_members[name] = members
        total += expanded
        inventory.extend({"component": name, **{key: value for key, value in member.items() if key != "payload"}} for member in members)
    if total > plan["maximum_expanded_file_bytes"] or sorted(inventory, key=lambda row: (row["component"], row["name"])) != plan["file_inventory"]:
        raise RestoreFailure("component_file_inventory_mismatch")
    plan.update(binds=binds, archive_members=archive_members, plan_sha256=expected_sha256)
    return plan


COMPONENT_EXECUTOR_SQL = b"""SELECT pg_catalog.json_build_array(a.rolsuper,a.rolcanlogin,a.rolcreaterole,
a.rolcreatedb,a.rolreplication,a.rolbypassrls,a.rolpassword,s.setconfig)::text
FROM pg_catalog.pg_authid a LEFT JOIN pg_catalog.pg_db_role_setting s
ON s.setrole=a.oid AND s.setdatabase=0 WHERE a.rolname='supabase_admin';"""


def _component_sqlstate(stderr):
    # Only an explicitly reported verbose psql/server SQLSTATE, never prose inference.
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", errors="replace")
    matches = re.findall(r"(?:^|\n)(?:psql:[^\n]*?: )?(?:ERROR|FATAL|PANIC):\s+([0-9A-Z]{5}):", stderr or "")
    return matches[-1] if matches else None


def _restore_components(plan, *, runner, container_id, timeout, check=lambda: None, synthetic_observer=None):
    """Keep safe operation facts on failures; raw stderr is synthetic-callback-only."""
    last = {}
    def remember(event):
        last.clear()
        if event is None:
            return
        last.update({key: value for key, value in event.items() if key != "synthetic_stderr"})
        if synthetic_observer is not None:
            synthetic_observer(event)
    try:
        return _restore_components_checked(plan, runner=runner, container_id=container_id, timeout=timeout,
                                           check=check, observe=remember)
    except RestoreFailure as error:
        if last:
            error.component_failure = dict(last)
        raise


def _restore_components_checked(plan, *, runner, container_id, timeout, check, observe):
    """Restore into this run's disposable cluster/tree; independent readback is fail-stop."""
    def tracked(stage, operation, ordinal=None):
        def invoke(command, **kwargs):
            payload = kwargs.get("input")
            event = {"stage": stage, "operation": operation, "database_ordinal": ordinal,
                     "returncode": None, "sqlstate": None, "stderr_bytes": 0}
            if payload is not None:
                event.update(input_bytes=len(payload), input_sha256=hashlib.sha256(payload).hexdigest())
            try:
                result = runner(command, **kwargs)
                stderr = result.stderr or b""
                if isinstance(stderr, str):
                    stderr = stderr.encode("utf-8", errors="replace")
                event.update(returncode=result.returncode, sqlstate=_component_sqlstate(stderr),
                             stderr_bytes=len(stderr), synthetic_stderr=stderr[:4096].decode("utf-8", errors="replace"))
                return result
            except (OSError, subprocess.TimeoutExpired, RestoreFailure) as error:
                event.update(command_error=getattr(error, "error_code", type(error).__name__),
                             command_exception_type=type(error).__name__, errno=error.errno if isinstance(error, OSError) else None)
                raise
            finally:
                observe(event)
        return invoke
    def sql(database, payload, *, stage, operation, ordinal=None, readonly=False):
        command = ["docker", "exec", "-i", container_id, "psql", "-U", RESTORE_ROLE, "-d", database,
                   "-AtX", "--quiet", "--set=ON_ERROR_STOP=1", "--set=VERBOSITY=verbose", "--single-transaction", "--file=-"]
        if readonly:
            payload = b"SET TRANSACTION READ ONLY;\n" + payload
        result = _run(tracked(stage, operation, ordinal), command, timeout=timeout, input_data=payload)
        if result.returncode:
            raise RestoreFailure("component_sql_execution_failed")
        output = result.stdout or b""
        return output.encode("utf-8") if isinstance(output, str) else output
    def verify(database, value, *, stage, operation, ordinal=None):
        if hashlib.sha256(sql(database, value["sql_bytes"], stage=stage, operation=operation,
                              ordinal=ordinal, readonly=True)).hexdigest() != value["expected_stdout_sha256"]:
            raise RestoreFailure("component_independent_oracle_mismatch")
    def mounted_dump(value):
        size = _run(runner, ["docker", "exec", container_id, "stat", "-c", "%s", "--", value["dump_location"]], timeout=timeout)
        digest = _run(runner, ["docker", "exec", container_id, "sha256sum", "--", value["dump_location"]], timeout=timeout)
        if (size.returncode or digest.returncode or (size.stdout or "").strip() != str(value["dump"]["bytes"])
                or (digest.stdout or "").split(" ", 1)[0] != value["dump"]["sha256"]):
            raise RestoreFailure("component_mounted_dump_binding_mismatch")
    def executor_fingerprint(stage, operation, ordinal=None):
        raw = sql(ADMIN_DATABASE, COMPONENT_EXECUTOR_SQL, stage=stage, operation=operation, ordinal=ordinal, readonly=True)
        try:
            state = json.loads(raw)
            if type(state) is not list or len(state) != 8 or state[:2] != [True, True]:
                raise ValueError
        except (ValueError, TypeError):
            raise RestoreFailure("component_executor_identity_rejected") from None
        return hashlib.sha256(raw).hexdigest()
    executor_before = executor_fingerprint("globals", "executor_before_globals")
    sql(ADMIN_DATABASE, plan["globals"]["sql_bytes"], stage="globals", operation="apply_globals")
    if executor_fingerprint("globals", "executor_after_globals") != executor_before:
        raise RestoreFailure("component_executor_changed")
    verify(ADMIN_DATABASE, plan["globals"]["oracle"], stage="globals", operation="globals_oracle")
    for ordinal, value in enumerate(plan["databases"].values(), 1):
        observe(None)
        check()
        _component_read(value["dump"], maximum=4 * 1024**3, check=check)
        mounted_dump(value)
        # Never drop/reuse bootstrap postgres/_supabase or any pre-existing DB.
        _create_restore_database(runner=tracked("database", "create_database", ordinal), container_id=container_id,
                                 database=value["target"], timeout=timeout)
        result = _restore_dump(runner=tracked("database", "restore_dump", ordinal), container_id=container_id,
                              database=value["target"], no_owner=False, no_acl=False, schemas=[], timeout=timeout,
                              dump_location=value["dump_location"])
        if result.returncode:
            raise RestoreFailure("component_database_restore_failed")
        sql(value["target"], value["metadata_bytes"].replace(b"{target_database}", ('"' + value["target"] + '"').encode("ascii")),
            stage="database", operation="apply_metadata", ordinal=ordinal)
        if executor_fingerprint("database", "executor_after_metadata", ordinal) != executor_before:
            raise RestoreFailure("component_executor_changed")
        for sequence in value["sequences"]:
            name = f'"{sequence["schema"]}"."{sequence["name"]}"'
            called = "true" if sequence["is_called"] else "false"
            sql(value["target"], f"SELECT pg_catalog.setval('{name}'::regclass,{sequence['last_value']},{called});".encode("ascii"),
                stage="database", operation="sequence_replay", ordinal=ordinal)
            output = sql(value["target"], f"SELECT last_value::text || '|' || is_called::text FROM {name};".encode("ascii"),
                         stage="database", operation="sequence_readback", ordinal=ordinal, readonly=True)
            if output.strip() != f"{sequence['last_value']}|{called}".encode("ascii"):
                raise RestoreFailure("component_sequence_readback_mismatch")
        observe(None)
        _component_read(value["dump"], maximum=4 * 1024**3, check=check)
        mounted_dump(value)
        verify(value["target"], value["oracle"], stage="database", operation="database_oracle", ordinal=ordinal)

    observe(None)
    count = 0
    expected_tree = {}
    for component, members in plan["archive_members"].items():
        for member in sorted(members, key=lambda row: (not row["directory"], len(row["name"].split("/")))):
            check()
            target = "/recovery/" + component + "/" + member["name"]
            parent = target if member["directory"] else target.rsplit("/", 1)[0]
            relative = component + "/" + member["name"]
            parts = relative.split("/")
            for depth in range(1, len(parts)):
                expected_tree.setdefault("/".join(parts[:depth]), {"directory": True, "uid": 0, "gid": 0, "mode": 0o700})
            expected_tree[relative] = member
            script = 'umask 077; mkdir -p -- "$1" && cat > "$2" && chown -- "$3" "$2" && chmod -- "$4" "$2"'
            command = ["docker", "exec", "-i", "--user", "0:0", container_id, "sh", "-c", script, "restore-file",
                       parent, target, f"{member['uid']}:{member['gid']}", format(member["mode"], "o")]
            if member["directory"]:
                command[command.index(script)] = 'umask 077; mkdir -p -- "$1" && chown -- "$3" "$2" && chmod -- "$4" "$2"'
            result = _run(runner, command, timeout=timeout, input_data=member["payload"])
            if result.returncode:
                raise RestoreFailure("component_file_write_failed")
            measured = _run(runner, ["docker", "exec", "--user", "0:0", container_id, "stat", "-c", "%u|%g|%a|%s", "--", target], timeout=timeout)
            expected = f"{member['uid']}|{member['gid']}|{member['mode']:o}|{member['bytes']}"
            values = (measured.stdout or "").strip().split("|")
            if measured.returncode or ("|".join(values[:3]) != expected.rsplit("|", 1)[0]
                    or not member["directory"] and "|".join(values) != expected):
                raise RestoreFailure("component_file_metadata_mismatch")
            if not member["directory"]:
                measured = _run(runner, ["docker", "exec", "--user", "0:0", container_id, "sha256sum", "--", target], timeout=timeout)
                if measured.returncode or (measured.stdout or "").split(" ", 1)[0] != member["sha256"]:
                    raise RestoreFailure("component_file_content_mismatch")
            count += 1
    listing = _run(runner, ["docker", "exec", "--user", "0:0", container_id, "find", "/recovery", "-mindepth", "1", "-printf", "%y|%P\n"], timeout=timeout)
    try:
        rows = [line.split("|", 1) for line in (listing.stdout or "").splitlines()]
        found = {name: kind for kind, name in rows}
        if (listing.returncode or len(found) != len(rows) or set(found) != set(expected_tree)
                or any(found[name] != ("d" if member["directory"] else "f") for name, member in expected_tree.items())):
            raise ValueError
    except (ValueError, TypeError):
        raise RestoreFailure("component_complete_file_tree_mismatch") from None
    for name, member in expected_tree.items():
        target = "/recovery/" + name
        measured = _run(runner, ["docker", "exec", "--user", "0:0", container_id, "stat", "-c", "%u|%g|%a|%s", "--", target], timeout=timeout)
        values = (measured.stdout or "").strip().split("|")
        if measured.returncode or values[:3] != [str(member["uid"]), str(member["gid"]), format(member["mode"], "o")]:
            raise RestoreFailure("component_file_final_metadata_mismatch")
        if not member["directory"]:
            measured = _run(runner, ["docker", "exec", "--user", "0:0", container_id, "sha256sum", "--", target], timeout=timeout)
            if measured.returncode or (measured.stdout or "").split(" ", 1)[0] != member["sha256"]:
                raise RestoreFailure("component_file_final_content_mismatch")
    for descriptor in plan["archives"].values():
        _component_read(descriptor, maximum=16 * 1024**2, check=check)
    _component_read(plan["globals"]["raw"], maximum=16 * 1024**2, check=check)
    if executor_fingerprint("final_readback", "executor_final") != executor_before:
        raise RestoreFailure("component_executor_changed")
    verify(ADMIN_DATABASE, plan["globals"]["oracle"], stage="final_readback", operation="globals_oracle_final")
    for ordinal, value in enumerate(plan["databases"].values(), 1):
        observe(None)
        _component_read(value["dump"], maximum=4 * 1024**3, check=check)
        mounted_dump(value)
        for sequence in value["sequences"]:
            name = f'"{sequence["schema"]}"."{sequence["name"]}"'
            output = sql(value["target"], f"SELECT last_value::text || '|' || is_called::text FROM {name};".encode("ascii"),
                         stage="final_readback", operation="sequence_readback_final", ordinal=ordinal, readonly=True)
            if output.strip() != f"{sequence['last_value']}|{str(sequence['is_called']).lower()}".encode("ascii"):
                raise RestoreFailure("component_sequence_readback_mismatch")
        verify(value["target"], value["oracle"], stage="final_readback", operation="database_oracle_final", ordinal=ordinal)
    return {"status": "components_restored_and_oracles_matched", "databases": len(plan["databases"]),
            "file_members": count, "plan_sha256": plan["plan_sha256"], "startup_or_migrations_run": False}


HELPER_MEMORY_BYTES = 384 * 1024**2
HELPER_WORKER_BYTES = 320 * 1024**2
HELPER_WATCHDOG_BYTES = 64 * 1024**2
# Migration does not move charges for already resident pages to the new group.
# RLIMIT_AS bounds those pages separately; reserve both conservative ceilings.
HELPER_RESERVE_BYTES = HELPER_WORKER_BYTES + HELPER_MEMORY_BYTES
HELPER_WORK_SECONDS = 810
HELPER_CLEANUP_SECONDS = 90


def _helper_read(path):
    with open(path, "rb") as stream:
        raw = stream.read(257)
    if len(raw) > 256:
        raise RestoreFailure("helper_control_unbounded")
    return raw.decode("ascii").strip()


def _helper_cgroup_root():
    """Only the initial, fully visible v2 hierarchy; never escape a namespace."""
    root = Path("/sys/fs/cgroup")
    with open("/proc/self/mountinfo", "rb") as stream:
        raw_mounts = stream.read(256 * 1024 + 1)
    if len(raw_mounts) > 256 * 1024:
        raise RestoreFailure("helper_mountinfo_unbounded")
    mounts = [line.split(" - ", 1) for line in raw_mounts.decode("utf-8").splitlines()]
    if not any(len(parts) == 2 and parts[0].split()[3:5] == ["/", str(root)]
               and parts[1].split()[:1] == ["cgroup2"] for parts in mounts):
        raise RestoreFailure("helper_initial_cgroup_unverified")
    if (root / "memory.max").exists():
        raise RestoreFailure("helper_hidden_cgroup_ancestors")
    original = _helper_current_group(root)
    if not {"cpu", "memory", "pids"} <= set(_helper_read(root / "cgroup.subtree_control").split()):
        raise RestoreFailure("helper_controllers_not_delegated")
    return root, original


def _helper_current_group(root):
    rows = _helper_read(Path("/proc/self/cgroup")).splitlines()
    if len(rows) != 1 or not rows[0].startswith("0::/"):
        raise RestoreFailure("helper_cgroup_membership_rejected")
    relative = rows[0][3:]
    if not re.fullmatch(r"/[A-Za-z0-9_./-]*", relative) or ".." in relative.split("/"):
        raise RestoreFailure("helper_cgroup_membership_rejected")
    original = root / relative.lstrip("/")
    if original.resolve() != original:
        raise RestoreFailure("helper_cgroup_membership_rejected")
    return original


def _helper_make_group(path):
    path.mkdir()  # Exclusive owned name; never adopt/reconfigure an existing group.


def _helper_join(fd):
    os.write(fd, str(os.getpid()).encode("ascii"))


def _helper_kill(fd):
    os.write(fd, b"1")  # cgroup.kill covers every owned child, not just one PID.


def _helper_empty(path):
    return "populated 0" in _helper_read(path / "cgroup.events").splitlines()


def _helper_remove_group(path):
    path.rmdir()  # Kernel permits only an empty group; no recursive deletion.


def _helper_address_limit(maximum, *, allow_client=False):
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    limits = [maximum, *(value for value in (soft, hard) if value != resource.RLIM_INFINITY)]
    cap = min(limits)
    # Lowering RLIMIT_AS below current usage does not evict resident pages.
    # Establish the pre-entry ceiling before relying on its reserve allowance.
    fields = _helper_read(Path("/proc/self/statm")).split()
    if (len(fields) != 7 or any(not value.isdecimal() for value in fields)
            or int(fields[0]) * os.sysconf("SC_PAGE_SIZE") > cap):
        raise RestoreFailure("helper_existing_address_space_over_cap")
    resource.setrlimit(resource.RLIMIT_AS, (cap, hard if allow_client else cap))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _supervised_budget(budget, precheck):
    """Narrow opt-in safety policy; never relax the retained default lanes."""
    if budget["helper_memory_reserve_bytes"] < HELPER_RESERVE_BYTES:
        raise RestoreFailure("helper_complete_reserve_required")
    if (budget["production_memory_reserve_bytes"] < 1088 * 1024**2
            or budget["production_root_reserve_bytes"] < 8 * 1024**3
            or budget["swap_free_floor_bytes"] < 32 * 1024**2
            or budget["image"] != SUPABASE_DIAGNOSTIC_IMAGE
            or (budget["memory_mib"], budget["pgdata_tmpfs_mib"]) not in {
                (512, 192), (768, 384), (1024, 512)}
            or budget["additional_root_peak_bytes"] > 4 * 1024**3 + 256 * 1024**2):
        raise RestoreFailure("helper_fixed_resource_policy_required")
    host = precheck["host_resources"] if precheck["schema"] == "costflow.backup_daily_diagnostic.v1" else precheck
    minimum_root = budget["production_root_reserve_bytes"] + 4 * 1024**3 + 256 * 1024**2
    if host["root"]["available_bytes"] < minimum_root:
        raise RestoreFailure("helper_complete_root_headroom_required")
    return {"cgroup_memory_bytes": HELPER_MEMORY_BYTES, "pre_entry_address_space_bytes": HELPER_WORKER_BYTES,
            "reserved_helper_bytes": HELPER_RESERVE_BYTES, "cpu_quota": "100000 100000",
            "minimum_root_available_bytes": minimum_root,
            "pids": 64, "swap_bytes": 0, "work_seconds": HELPER_WORK_SECONDS,
            "cleanup_seconds": HELPER_CLEANUP_SECONDS, "native_enforcement_qualified": False}


class _DiagnosticHelperEnvelope:
    """One fixed root-owned helper cgroup and detached loss/expiry cleanup.

    PostgreSQL retains its separate checked cgroup/intrinsic timeout. This group
    limits Python, decoding/client descendants and the watchdog together. It
    changes only exclusively new groups; existing ancestor controls are reads.
    The kernel path is not a CLI input. No image/source/capture authority is added.
    """

    def __init__(self, budget_path, budget_sha256, *, inherited_fds=(), runner=None,
                 work_deadline=None, batch=False, writes=None):
        self.budget_path, self.budget_sha256 = budget_path, budget_sha256
        self.inherited_fds, self.runner = inherited_fds, runner
        self.fds, self.groups, self.identities = [], [], {}
        self.pid = self.pipe = None
        self.original_fd = None
        self.receipt_fd = None
        self.reaped = False
        self.pipe_fds = set()
        self.work_deadline, self.batch, self.writes = work_deadline, batch, writes

    def check_work(self):
        self.verify()
        if time.monotonic() >= self.deadline:
            raise RestoreFailure("helper_work_deadline")
        if self.writes is not None:
            self.writes.check()

    def client_limits(self):
        """Put the exact local CLI child in worker, including watchdog clients.

        The worker/root cgroup binds resident/kernel memory. A separate larger
        virtual-address ceiling permits Go's address reservation without raising
        the Python controller's soft ceiling or the physical group limits.
        """
        import resource

        _helper_join(self.worker_fd)
        os.close(self.worker_fd)  # Never expose the cgroup control FD to exec.
        _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        cap = 8 * 1024**3 if hard == resource.RLIM_INFINITY else min(8 * 1024**3, hard)
        if cap < 1024**3:
            raise RestoreFailure("helper_client_virtual_limit_unavailable")
        resource.setrlimit(resource.RLIMIT_AS, (cap, cap))

    def control(self, path):
        fd = os.open(path, os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        self.fds.append(fd)
        return fd

    def verify(self):
        if self.pid and not self.reaped:
            child, _status = os.waitpid(self.pid, os.WNOHANG)
            if child:
                self.reaped = True
                raise RestoreFailure("helper_watchdog_lost")
        for path, identity in self.identities.items():
            info = path.lstat()
            if (info.st_dev, info.st_ino) != identity or not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:
                raise RestoreFailure("helper_cgroup_identity_changed")
        for path, controls in self.controls.items():
            for name, value in controls.items():
                if _helper_read(path / name) != value:
                    raise RestoreFailure("helper_cgroup_limit_changed")

    def release_groups(self):
        for path in reversed(self.groups):
            if not path.exists():
                continue
            if not _helper_empty(path):
                raise RestoreFailure("helper_owned_processes_remain")
            info = path.lstat()
            if (info.st_dev, info.st_ino) != self.identities[path] or not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:
                raise RestoreFailure("helper_cgroup_identity_changed")
            _helper_remove_group(path)

    def close_pipe(self, fd):
        if fd in self.pipe_fds:
            self.pipe_fds.remove(fd)
            os.close(fd)

    def wait_owned_child(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            child, status = os.waitpid(self.pid, os.WNOHANG)
            if child:
                self.reaped = True
                return status
            time.sleep(0.05)
        raise RestoreFailure("helper_watchdog_unresolved")

    def start(self):
        try:
            return self._start()
        except BaseException:
            try:
                if self.original_fd is not None:
                    _helper_join(self.original_fd)
                if self.pid:
                    self.close_pipe(self.pipe)
                    if not self.reaped:
                        # Before readiness the child may not have joined its
                        # group. It is still this exact unreaped fork child.
                        import signal

                        os.kill(self.pid, signal.SIGKILL)
                        self.wait_owned_child(5)
                self.release_groups()
            finally:
                for fd in self.fds:
                    os.close(fd)
                for fd in tuple(self.pipe_fds):
                    self.close_pipe(fd)
                if self.receipt_fd is not None:
                    os.close(self.receipt_fd)
            raise

    def _start(self):
        import select

        if os.geteuid() != 0 or re.fullmatch(r"[0-9a-f]{64}", self.budget_sha256) is None:
            raise RestoreFailure("helper_private_root_required")
        if self.budget_path.absolute().parent != DIAGNOSTIC_STATE:
            raise RestoreFailure("helper_private_budget_required")
        # Also bound initialization/final bookkeeping outside the new cgroup.
        # Children in the worker subtree inherit this virtual-address ceiling.
        root, original = _helper_cgroup_root()
        if self.batch:
            import resource

            _soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
            if hard != resource.RLIM_INFINITY and hard < 4 * 1024**3:
                raise RestoreFailure("batch_file_limit_unavailable")
            # Controller/watch metadata and anonymous stdin have one native
            #16MiB file ceiling. Only the decoder child raises its own soft cap.
            resource.setrlimit(resource.RLIMIT_FSIZE, (16 * 1024**2, hard))
        _helper_address_limit(HELPER_WORKER_BYTES, allow_client=True)
        receipt = DIAGNOSTIC_STATE / ("helper-terminal-" + self.budget_sha256 + ".json")
        self.receipt_fd = os.open(receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        self.root = root / ("costflow-recovery-" + self.budget_sha256)
        worker, watchdog = self.root / "worker", self.root / "watchdog"
        self.controls = {
            self.root: {"cpu.max": "100000 100000", "memory.max": str(HELPER_MEMORY_BYTES),
                        "memory.swap.max": "0", "pids.max": "64", "memory.oom.group": "0"},
            worker: {"memory.max": str(HELPER_WORKER_BYTES), "memory.swap.max": "0",
                     "pids.max": "56", "memory.oom.group": "1"},
            watchdog: {"memory.max": str(HELPER_WATCHDOG_BYTES), "memory.swap.max": "0",
                       "pids.max": "8", "memory.oom.group": "1"}}
        for path, controls in self.controls.items():
            _helper_make_group(path)
            self.groups.append(path)
            info = path.lstat()
            self.identities[path] = (info.st_dev, info.st_ino)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:
                raise RestoreFailure("helper_cgroup_owner_rejected")
            for name, value in controls.items():
                fd = self.control(path / name)
                os.write(fd, value.encode("ascii"))
            if path == self.root:
                fd = self.control(path / "cgroup.subtree_control")
                os.write(fd, b"+cpu +memory +pids")
        self.verify()
        self.original_fd = self.control(original / "cgroup.procs")
        worker_fd = self.worker_fd = self.control(worker / "cgroup.procs")
        watchdog_fd = self.control(watchdog / "cgroup.procs")
        self.worker_kill = self.control(worker / "cgroup.kill")
        self.watchdog_kill = self.control(watchdog / "cgroup.kill")
        read_fd, self.pipe = os.pipe()
        ready_read, ready_write = os.pipe()
        self.pipe_fds.update((read_fd, self.pipe, ready_read, ready_write))
        self.deadline = self.work_deadline if self.work_deadline is not None else time.monotonic() + HELPER_WORK_SECONDS
        if not time.monotonic() < self.deadline <= time.monotonic() + HELPER_WORK_SECONDS:
            raise RestoreFailure("helper_work_deadline_rejected")
        self.pid = os.fork()
        if self.pid == 0:
            self.close_pipe(self.pipe)
            self.close_pipe(ready_read)
            for fd in self.inherited_fds:
                os.close(fd)
            try:
                os.setsid()
                null = os.open(os.devnull, os.O_RDWR)
                for fd in (0, 1, 2):
                    os.dup2(null, fd)
                os.close(null)
                _helper_address_limit(HELPER_WATCHDOG_BYTES, allow_client=True)
                _helper_join(watchdog_fd)
                if _helper_current_group(root) != watchdog:
                    raise RestoreFailure("helper_watchdog_membership_unverified")
                self.verify()
                os.write(ready_write, b"R")
                self.close_pipe(ready_write)
                self.watch(read_fd)
                os._exit(0)
            except BaseException:
                os._exit(2)
        self.close_pipe(read_fd)
        self.close_pipe(ready_write)
        os.close(self.receipt_fd)
        self.receipt_fd = None
        try:
            if not select.select([ready_read], [], [], 5)[0] or os.read(ready_read, 1) != b"R":
                raise RestoreFailure("helper_watchdog_not_ready")
            _helper_join(worker_fd)
            if _helper_current_group(root) != worker:
                raise RestoreFailure("helper_worker_membership_unverified")
            self.verify()
        finally:
            self.close_pipe(ready_read)
        return self

    def watch(self, pipe):
        import select
        import signal
        from io import StringIO

        reason, result = "controller_loss", {"status": "blocked"}
        while time.monotonic() < self.deadline:
            try:
                self.verify()
            except (RestoreFailure, OSError):
                reason = "helper_control_changed"
                break
            if select.select([pipe], [], [], 0.2)[0]:
                if os.read(pipe, 1) == b"D":
                    reason = "normal_completion"
                break
        else:
            reason = "helper_work_deadline"

        receipt_fd = self.receipt_fd

        def expired(_signum, _frame):
            os.write(receipt_fd, b'{"status":"blocked","error_code":"helper_cleanup_deadline"}\n')
            os.fsync(receipt_fd)
            _helper_kill(self.watchdog_kill)
            os._exit(2)

        signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, max(0.001, min(HELPER_CLEANUP_SECONDS,
            self.deadline + HELPER_CLEANUP_SECONDS - time.monotonic())))
        try:
            _helper_kill(self.worker_kill)
            empty_deadline = time.monotonic() + 5
            while not _helper_empty(self.root / "worker"):
                if time.monotonic() >= empty_deadline:
                    raise RestoreFailure("helper_owned_processes_remain")
                time.sleep(0.05)
            attempt = DIAGNOSTIC_STATE / ("attempt-" + self.budget_sha256 + ".json")
            if self.batch:
                result = _batch_cleanup(self.budget_path, self.budget_sha256, runner=self.runner, helper_envelope=self)
            elif attempt.exists():
                sink = StringIO()
                cleanup_output = DIAGNOSTIC_STATE / ("helper-cleanup-" + self.budget_sha256 + ".json")
                code = _diagnostic_cleanup_main([
                    "--budget-json", str(self.budget_path), "--expected-budget-sha256", self.budget_sha256,
                    "--json-out", str(cleanup_output), "--supervised-terminal"],
                    runner=self.runner, stdout=sink, helper_envelope=self)
                result = {"status": "passed" if code == 0 else "blocked", "cleanup_exit_code": code}
            else:
                result = {"status": "passed", "cleanup": "no_reserved_container"}
            _helper_kill(self.worker_kill)  # Any cleanup CLI descendants remain in worker, never watchdog.
            _helper_join(self.original_fd)
            _helper_kill(self.watchdog_kill)  # Kill only any leftover owned clients, after leaving it.
            self.release_groups()
            result.update(reason=reason, helper_groups_absent=True, instance_id=DIAGNOSTIC_INSTANCE)
        except (RestoreFailure, OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            result = {"status": "blocked", "reason": reason, "helper_groups_absent": False}
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            raw = (json.dumps(result, sort_keys=True) + "\n").encode("ascii")
            os.write(receipt_fd, raw)
            os.fsync(receipt_fd)
            os.close(receipt_fd)
            os.close(pipe)

    def close(self):
        if self.pid is None:
            return
        try:
            _helper_join(self.original_fd)
            if self.reaped:
                self.release_groups()
                raise RestoreFailure("helper_watchdog_lost")
            try:
                os.write(self.pipe, b"D")
            except BrokenPipeError:
                # The watcher may already be completing a detected drift/expiry.
                pass
            seconds = HELPER_CLEANUP_SECONDS + 5
            if self.batch:
                seconds = max(0, min(seconds, self.deadline + HELPER_CLEANUP_SECONDS - time.monotonic()))
            status = self.wait_owned_child(seconds)
            if status != 0:
                self.release_groups()
                raise RestoreFailure("helper_watchdog_failed")
            result = _diagnostic_record(DIAGNOSTIC_STATE / ("helper-terminal-" + self.budget_sha256 + ".json"))
            if result.get("status") != "passed" or result.get("helper_groups_absent") is not True:
                raise RestoreFailure("helper_cleanup_unverified")
            return result
        finally:
            self.close_pipe(self.pipe)
            for fd in self.fds:
                os.close(fd)


def _diagnostic_main(argv, *, runner, run_id_factory, secret_factory, sleeper, environ, stdout,
                     synthetic_component_observer=None, external_envelope=None, shared_lock_fd=None):
    parser = argparse.ArgumentParser(description="Private decoded-dump diagnostic; no network or production writes")
    parser.add_argument("--dump", type=Path, required=True)
    parser.add_argument("--budget-json", type=Path, required=True)
    parser.add_argument("--expected-budget-sha256", required=True)
    parser.add_argument("--precheck-json", type=Path, required=True)
    parser.add_argument("--json-out", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--supervised", action="store_true")
    parser.add_argument("--restore-components", type=Path)
    parser.add_argument("--expected-restore-components-sha256")
    args = parser.parse_args(argv)
    evidence = {"schema": "costflow.same_host_database_diagnostic.v1", "mode": "apply" if args.apply else "plan",
                "status": "blocked", "complete_recovery_qualified": False, "application_restore_qualified": False,
                "production_database_modified": False, "offhost_transfer_performed": False,
                "cleanup": "not_needed"}
    container_id, identity_verified = None, False
    lock_fd, dump_fd, output_fd = None, None, None
    output = args.json_out.absolute()
    command_runner = runner or subprocess.run
    environment = os.environ if environ is None else environ
    run_id = (run_id_factory or _default_run_id)()
    budget = None
    deadline = time.monotonic() + 300
    creation_attempted = False
    attempt_fd = None
    docker_config = None
    stage = "input_validation"
    storage_binding = None
    components = None
    helper_envelope = external_envelope

    def check_capacity():
        if helper_envelope is not None:
            helper_envelope.check_work()
        if time.monotonic() >= deadline:
            raise RestoreFailure("diagnostic_deadline")
        if storage_binding is not None and _diagnostic_storage_binding(include_docker=True) != storage_binding:
            raise RestoreFailure("diagnostic_storage_binding_changed")
        memory, disk, swap = _diagnostic_capacity()
        if (memory < budget["production_memory_reserve_bytes"] + budget["helper_memory_reserve_bytes"]
                or disk < budget["production_root_reserve_bytes"]
                or swap < budget["swap_free_floor_bytes"]):
            raise RestoreFailure("diagnostic_production_reserve_breached")

    def guarded(command, **kwargs):
        check_capacity()
        argv = ["docker", "--config", docker_config.name, "--host", "unix:///var/run/docker.sock", *command[1:]]
        kwargs["timeout"] = max(0.1, min(kwargs["timeout"], deadline - time.monotonic()))
        kwargs["env"] = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}
        if runner is None:
            return _diagnostic_run(argv, private_dir=output.parent, check_capacity=check_capacity,
                                   helper_envelope=helper_envelope, **kwargs)
        result = command_runner(argv, **kwargs)
        check_capacity()
        return result

    try:
        if (output.is_symlink() or output.resolve().is_relative_to(ROOT)
                or not output.parent.is_dir() or output.parent.is_symlink()
                or stat.S_IMODE(output.parent.stat().st_mode) != 0o700
                or output.parent.stat().st_uid != os.geteuid()):
            raise RestoreFailure("diagnostic_private_new_output_required")
        stage = "output_create"
        output_fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        if args.apply and (args.budget_json.absolute().parent != DIAGNOSTIC_STATE
                           or args.precheck_json.absolute().parent != DIAGNOSTIC_STATE):
            raise RestoreFailure("diagnostic_private_decisions_required")
        stage = "budget_read"
        budget = _diagnostic_record(args.budget_json, args.expected_budget_sha256)
        stage = "precheck_read"
        precheck = _diagnostic_record(args.precheck_json, budget.get("precheck_sha256"))
        stage = "budget_admission"
        evidence["resource_admission"] = _diagnostic_budget(budget, precheck, now=datetime.now(UTC))
        deadline = time.monotonic() + budget["timeout_seconds"]
        evidence["budget_sha256"] = args.expected_budget_sha256
        if args.supervised:
            if external_envelope is not None:
                raise RestoreFailure("helper_nested_envelope_rejected")
            if not args.apply:
                raise RestoreFailure("helper_complete_reserve_required")
            evidence["helper_policy"] = _supervised_budget(budget, precheck)
            evidence["resource_admission"]["root_required_bytes"] = max(
                evidence["resource_admission"]["root_required_bytes"], evidence["helper_policy"]["minimum_root_available_bytes"])
            stage = "helper_envelope"
            helper_envelope = _DiagnosticHelperEnvelope(args.budget_json, args.expected_budget_sha256,
                inherited_fds=(output_fd,), runner=runner).start()
        if bool(args.restore_components) != bool(args.expected_restore_components_sha256):
            raise RestoreFailure("component_arguments_required")
        if ((args.restore_components is None) != (budget.get("components_plan_sha256") is None)
                or args.restore_components is not None and budget.get("components_plan_sha256") != args.expected_restore_components_sha256):
            raise RestoreFailure("component_scope_not_bound_to_budget")
        if args.restore_components is not None:
            stage = "components_preflight"
            components = _component_plan(args.restore_components, args.expected_restore_components_sha256,
                                         budget=budget, check=check_capacity)
            if helper_envelope is not None and components["file_tmpfs_mib"] > 16:
                raise RestoreFailure("helper_fixed_file_tmpfs_required")
            evidence["components_plan_sha256"] = args.expected_restore_components_sha256
        evidence["status"] = "planned"
        if args.apply:
            import fcntl

            if (os.geteuid() != 0 or any(environment.get(key) for key in
                    ("DOCKER_HOST", "DOCKER_CONTEXT", "PGSERVICE", "PGSERVICEFILE", "PGHOSTADDR", "PGOPTIONS"))
                    or not RUN_ID_RE.fullmatch(run_id) or output.parent != DIAGNOSTIC_STATE
                    or DIAGNOSTIC_STATE.resolve() != DIAGNOSTIC_STATE):
                raise RestoreFailure("diagnostic_local_root_route_required")
            stage = "root_storage_binding"
            storage_binding = _diagnostic_storage_binding(include_docker=True)
            evidence["root_storage_binding"] = storage_binding
            docker_config = tempfile.TemporaryDirectory(prefix="docker-config-", dir=DIAGNOSTIC_STATE)
            # The private directory and persistent lock inode must survive attempts.
            stage = "lock_acquire"
            lock_fd = (os.dup(shared_lock_fd) if shared_lock_fd is not None else
                       os.open(output.parent / "same-host-restore.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600))
            info = os.fstat(lock_fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1 or info.st_mode & 0o077:
                raise RestoreFailure("diagnostic_lock_rejected")
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RestoreFailure("diagnostic_already_running") from None
            dump_path = args.dump.absolute()
            if dump_path.resolve() != dump_path or dump_path.parent != DIAGNOSTIC_STATE:
                raise RestoreFailure("diagnostic_private_decoded_path_required")
            stage = "decoded_file_bind"
            dump_fd = os.open(dump_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            before = os.fstat(dump_fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_mode & 0o077
                    or before.st_nlink != 1 or before.st_size != budget["decoded_bytes"]):
                raise RestoreFailure("diagnostic_decoded_file_rejected")
            with os.fdopen(os.dup(dump_fd), "rb") as stream:
                header, digest = stream.read(5), hashlib.sha256()
                stream.seek(0)
                count = 0
                for block in iter(lambda: stream.read(65536), b""):
                    count += len(block)
                    if count > budget["decoded_bytes"] or time.monotonic() >= deadline:
                        raise RestoreFailure("diagnostic_decoded_file_changed_or_deadline")
                    digest.update(block)
            if (header != b"PGDMP" or digest.hexdigest() != budget["decoded_dump_sha256"]
                    or count != before.st_size
                    or _diagnostic_file_identity(os.fstat(dump_fd)) != _diagnostic_file_identity(before)):
                raise RestoreFailure("diagnostic_decoded_identity_mismatch")
            memory, disk, swap = _diagnostic_capacity()
            if (memory < evidence["resource_admission"]["memory_required_bytes"]
                    or disk < evidence["resource_admission"]["root_required_bytes"]
                    or swap < budget["swap_free_floor_bytes"]):
                raise RestoreFailure("diagnostic_live_headroom_insufficient")
            stage = "owned_flight_exclusion"
            active = _run(guarded, ["docker", "ps", "-aq", "--filter", "label=costflow.restore.same_host=true"], timeout=10)
            if active.returncode != 0 or (active.stdout or "").strip():
                raise RestoreFailure("diagnostic_owned_flight_present_or_unverified")
            root = _run(guarded, ["docker", "info", "--format", "{{.DockerRootDir}}"], timeout=10)
            if root.returncode != 0 or (root.stdout or "").strip() != budget["docker_root_dir"]:
                raise RestoreFailure("diagnostic_docker_root_unverified")
            stage = "cached_image_identity"
            image_id, startup, image_defaults = _diagnostic_cached_image(runner=guarded, budget=budget)
            password = (secret_factory or _default_secret)()
            if not password or any(c in password for c in "\n\r"):
                raise RestoreFailure("generated_secret_invalid")
            name = f"{CONTAINER_PREFIX}{run_id}"
            stage = "attempt_reserve"
            try:
                attempt_fd = os.open(DIAGNOSTIC_STATE / f"attempt-{args.expected_budget_sha256}.json",
                                     os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            except FileExistsError:
                raise RestoreFailure("diagnostic_budget_attempt_already_reserved") from None
            reservation_record = {"schema": "costflow.same_host_diagnostic_attempt.v1",
                                      "budget_sha256": args.expected_budget_sha256, "run_id": run_id,
                                      "decoded_basename": dump_path.name,
                                      "state": "reserved_before_container_creation"}
            if components is not None:
                reservation_record["components_plan_sha256"] = args.expected_restore_components_sha256
            reservation = json.dumps(reservation_record, sort_keys=True).encode("ascii") + b"\n"
            os.write(attempt_fd, reservation)
            os.fsync(attempt_fd)
            directory_fd = os.open(DIAGNOSTIC_STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
            evidence["attempt_reserved"] = True
            creation_attempted = True
            stage = "container_create"
            container_id = _create_container(
                runner=guarded, dump_path=dump_path, dump_sha256=budget["decoded_dump_sha256"], image=budget["image"],
                container_name=name, run_id=run_id, password=password, timeout=10,
                memory_mib=budget["memory_mib"], cpus=1, network_none=True, pgdata_tmpfs_mib=budget["pgdata_tmpfs_mib"],
                diagnostic_startup_argv=startup,
                diagnostic_image_defaults=image_defaults,
                **({"restore_components": components} if components is not None else {}),
            )
            _verify_container_identity(runner=guarded, container_id=container_id, container_name=name,
                                       image_id=image_id, run_id=run_id, dump_sha256=budget["decoded_dump_sha256"], timeout=10)
            identity_verified = True
            _verify_resource_limits(runner=guarded, container_id=container_id, memory_mib=budget["memory_mib"], cpus=1, timeout=10, log_none=True)
            _verify_diagnostic_isolation(runner=guarded, container_id=container_id, dump_path=dump_path, budget=budget, timeout=10,
                                        **({"restore_components": components} if components is not None else {}))
            flight_fd = os.open(DIAGNOSTIC_STATE / f"flight-{args.expected_budget_sha256}.json",
                                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                os.write(flight_fd, (json.dumps({"schema": "costflow.same_host_owned_flight.v1",
                    "budget_sha256": args.expected_budget_sha256, "container_id": container_id,
                    "run_id": run_id, "image_id": image_id, "decoded_sha256": budget["decoded_dump_sha256"],
                    "isolation_and_resource_limits_verified": True}, sort_keys=True) + "\n").encode("ascii"))
                os.fsync(flight_fd)
            finally:
                os.close(flight_fd)
            evidence["intrinsic_container_expiry"] = {"timeout_seconds": budget["timeout_seconds"],
                "term_then_kill_grace_seconds": 5, "startup_sha256": budget["image_startup_sha256"],
                "controller_loss_stopped_metadata_cleanup_still_required": True}
            stage = "server_ready"
            _wait_ready(runner=guarded, container_id=container_id, database=ADMIN_DATABASE, timeout=10, sleeper=sleeper or time.sleep, log_none=True)
            stage = "restore_role"
            _verify_restore_role(runner=guarded, container_id=container_id, database=ADMIN_DATABASE, timeout=10)
            stage = "restore_database"
            if components is None:
                _create_restore_database(runner=guarded, container_id=container_id, database=DEFAULT_RESTORE_DATABASE, timeout=10)
            if any(_diagnostic_file_identity(info) != _diagnostic_file_identity(before) for info in
                   (os.stat(dump_path, follow_symlinks=False), os.fstat(dump_fd))):
                raise RestoreFailure("diagnostic_decoded_file_changed")
            stage = "pg_restore"
            if components is None:
                restored = _restore_dump(runner=guarded, container_id=container_id, database=DEFAULT_RESTORE_DATABASE,
                                         no_owner=False, no_acl=False, schemas=[], timeout=budget["timeout_seconds"])
                if restored.returncode != 0:
                    raise RestoreFailure("diagnostic_restore_failed_" + _restore_diagnostic_code(restored.stderr))
            else:
                stage = "restore_components"
                evidence["components"] = _restore_components(components, runner=guarded, container_id=container_id,
                                                              timeout=budget["timeout_seconds"], check=check_capacity,
                                                              synthetic_observer=synthetic_component_observer)
            if any(_diagnostic_file_identity(info) != _diagnostic_file_identity(before) for info in
                   (os.stat(dump_path, follow_symlinks=False), os.fstat(dump_fd))):
                raise RestoreFailure("diagnostic_decoded_file_changed")
            stage = "aggregate_readback"
            aggregate_database = DEFAULT_RESTORE_DATABASE if components is None else components["databases"]["postgres"]["target"]
            measured = _run(guarded, ["docker", "exec", container_id, "psql", "-U", RESTORE_ROLE,
                           "-d", aggregate_database, "-AtX", "--set=ON_ERROR_STOP=1", "--quiet", "--command", DIAGNOSTIC_SQL], timeout=30)
            try:
                counts = json.loads(measured.stdout or "")
                if (measured.returncode != 0 or set(counts) != {"server_version_num", "role_count", "schema_count",
                        "table_count", "row_count", "extension_count"}
                        or any(type(v) is not int or not 0 <= v <= 2**63 - 1 for v in counts.values())
                        or counts["server_version_num"] != 150008):
                    raise ValueError
            except (ValueError, TypeError):
                raise RestoreFailure("diagnostic_aggregate_readback_rejected") from None
            evidence.update(status="database_diagnostic_passed", aggregates=counts)
    except (RestoreFailure, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        evidence.update(failure_stage=stage, exception_type=type(exc).__name__, errno=exc.errno if isinstance(exc, OSError) else None)
        evidence.update(status="blocked", error_code=exc.error_code if isinstance(exc, RestoreFailure) else "diagnostic_local_operation_failed")
        if getattr(exc, "component_failure", None):
            evidence["component_failure"] = exc.component_failure
    except (KeyboardInterrupt, SystemExit) as error:
        evidence.update(failure_stage=stage, exception_type=type(error).__name__, errno=None)
        evidence.update(status="blocked", error_code="diagnostic_interrupted")
    finally:
        def cleanup_runner(command, **kwargs):
            argv = ["docker", "--config", docker_config.name, "--host", "unix:///var/run/docker.sock", *command[1:]]
            kwargs["env"] = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}
            if runner is None:
                return _diagnostic_run(argv, private_dir=output.parent, check_capacity=lambda: None,
                                       helper_envelope=helper_envelope, **kwargs)
            return command_runner(argv, **kwargs)

        if creation_attempted and (container_id is None or not identity_verified):
            evidence["cleanup"] = "unresolved_creation_or_identity"
            try:
                found = _run(cleanup_runner, ["docker", "inspect", "--format", IDENTITY_FORMAT, name], timeout=10)
                parts = (found.stdout or "").strip().split("|")
                if (found.returncode != 0 or len(parts) != 5 or not CONTAINER_ID_RE.fullmatch(parts[0])
                        or parts[1:] != [f"/{name}", image_id, run_id, budget["decoded_dump_sha256"]]):
                    raise RestoreFailure("diagnostic_creation_readback_unverified")
                container_id, identity_verified = parts[0], True
            except RestoreFailure as error:
                evidence["cleanup_failure"] = {"stage": "creation_readback", "exception_type": type(error).__name__,
                                               "errno": None, "error_code": error.error_code}
                evidence.update(status="blocked", error_code="diagnostic_cleanup_unverified")
        if container_id is not None:
            evidence["cleanup"] = "skipped_unverified_identity"
            if identity_verified:
                try:
                    # Cleanup is allowed when admission expires or production reserve is breached.
                    cleanup_stage = "owned_identity_recheck"
                    _verify_container_identity(runner=cleanup_runner,
                        container_id=container_id, container_name=name, image_id=image_id, run_id=run_id,
                        dump_sha256=budget["decoded_dump_sha256"], timeout=10)
                    cleanup_stage = "owned_container_remove"
                    cleaned = _run(cleanup_runner, ["docker", "rm", "--force", container_id], timeout=10)
                    evidence["cleanup"] = "passed" if cleaned.returncode == 0 else "failed"
                    if components is not None and cleaned.returncode == 0:
                        cleanup_stage = "owned_absence_readback"
                        absent = _run(cleanup_runner, ["docker", "ps", "-aq", "--filter", "id=" + container_id], timeout=10)
                        if absent.returncode or (absent.stdout or "").strip():
                            raise RestoreFailure("component_owned_cleanup_absence_unverified")
                except (RestoreFailure, OSError, subprocess.TimeoutExpired) as error:
                    evidence["cleanup_failure"] = {"stage": cleanup_stage, "exception_type": type(error).__name__,
                        "errno": error.errno if isinstance(error, OSError) else None}
                    evidence["cleanup"] = "failed"
            if evidence["cleanup"] != "passed":
                evidence.update(status="blocked", error_code="diagnostic_cleanup_unverified")
        for fd in (dump_fd, lock_fd):
            if fd is not None:
                os.close(fd)
        if attempt_fd is not None:
            try:
                os.write(attempt_fd, (json.dumps({"state": "terminal", "status": evidence["status"],
                                                "cleanup": evidence["cleanup"]}, sort_keys=True) + "\n").encode("ascii"))
                os.fsync(attempt_fd)
            except OSError as error:
                evidence["terminal_failure"] = {"stage": "attempt_terminal_persist", "exception_type": type(error).__name__, "errno": error.errno}
                evidence.update(status="blocked", error_code="diagnostic_attempt_terminal_not_persisted")
            finally:
                os.close(attempt_fd)
        if docker_config is not None:
            docker_config.cleanup()
        if helper_envelope is not None and external_envelope is None:
            try:
                evidence["helper_supervision"] = helper_envelope.close()
            except (RestoreFailure, OSError) as error:
                evidence.update(status="blocked", error_code=getattr(error, "error_code", "helper_cleanup_unverified"))
        raw = (json.dumps(evidence, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
        if output_fd is not None:
            with os.fdopen(output_fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        stdout.write(raw.decode("ascii"))
    return 0 if evidence["status"] in ("planned", "database_diagnostic_passed") else 2


def _diagnostic_cleanup_main(argv, *, runner, stdout, helper_envelope=None, shared_lock_fd=None):
    """Recover one reserved owned attempt after controller loss; no broad sweep."""
    import fcntl

    parser = argparse.ArgumentParser(description="Clean only one private reserved diagnostic attempt")
    parser.add_argument("--budget-json", type=Path, required=True)
    parser.add_argument("--expected-budget-sha256", required=True)
    parser.add_argument("--json-out", type=Path, required=True)
    parser.add_argument("--remove-owned-decoded", action="store_true")
    parser.add_argument("--supervised-terminal", action="store_true")
    args = parser.parse_args(argv)
    evidence = {"schema": "costflow.same_host_owned_cleanup.v1", "status": "blocked",
                "production_database_modified": False, "container_cleanup": "not_attempted",
                "decoded_cleanup": "retained", "complete_recovery_qualified": False}
    lock_fd = attempt_fd = output_fd = decoded_fd = None
    output = args.json_out.absolute()
    config = None
    stage = "cleanup_input_validation"
    cleanup_deadline = time.monotonic() + HELPER_CLEANUP_SECONDS
    try:
        if (os.geteuid() != 0 or output.parent != DIAGNOSTIC_STATE or output.resolve().is_relative_to(ROOT)
                or DIAGNOSTIC_STATE.resolve() != DIAGNOSTIC_STATE or args.budget_json.absolute().parent != DIAGNOSTIC_STATE
                or DIAGNOSTIC_STATE.stat().st_uid != 0 or stat.S_IMODE(DIAGNOSTIC_STATE.stat().st_mode) != 0o700):
            raise RestoreFailure("diagnostic_cleanup_private_root_route_required")
        stage = "cleanup_output_create"
        output_fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        stage = "cleanup_budget_read"
        budget = _diagnostic_record(args.budget_json, args.expected_budget_sha256)
        component_budget = budget.get("schema") == "costflow.same_host_components_budget.v1"
        if (budget.get("schema") not in {"costflow.same_host_diagnostic_budget.v1", "costflow.same_host_components_budget.v1"}
                or set(budget) != DIAGNOSTIC_BUDGET_FIELDS | ({"components_plan_sha256"} if component_budget else set())
                or ("components_plan_sha256" in budget) != component_budget
                or component_budget and re.fullmatch(r"[0-9a-f]{64}", str(budget["components_plan_sha256"])) is None
                or type(DIAGNOSTIC_INSTANCE) is not str or budget.get("instance_id") != DIAGNOSTIC_INSTANCE or not IMAGE_ID_RE.fullmatch(str(budget.get("image_id")))
                or not re.fullmatch("[0-9a-f]{64}", str(budget.get("decoded_dump_sha256")))
                or type(budget.get("decoded_bytes")) is not int or not 0 < budget["decoded_bytes"] <= 4 * 1024**3):
            raise RestoreFailure("diagnostic_cleanup_budget_rejected")
        stage = "cleanup_lock"
        lock_fd = (os.dup(shared_lock_fd) if shared_lock_fd is not None else
                   os.open(DIAGNOSTIC_STATE / "same-host-restore.lock", os.O_RDWR | os.O_NOFOLLOW))
        info = os.fstat(lock_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077 or info.st_nlink != 1:
            raise RestoreFailure("diagnostic_lock_rejected")
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        attempt_path = DIAGNOSTIC_STATE / f"attempt-{args.expected_budget_sha256}.json"
        stage = "cleanup_attempt_bind"
        attempt_fd = os.open(attempt_path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
        before = os.fstat(attempt_fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_mode & 0o077
                or before.st_nlink != 1 or not 0 < before.st_size <= 8192):
            raise RestoreFailure("diagnostic_cleanup_attempt_rejected")
        raw = os.read(attempt_fd, 8193)
        if (len(raw) != before.st_size or _diagnostic_file_identity(before) != _diagnostic_file_identity(os.fstat(attempt_fd))
                or _diagnostic_file_identity(before) != _diagnostic_file_identity(os.stat(attempt_path, follow_symlinks=False))):
            raise RestoreFailure("diagnostic_cleanup_attempt_changed")

        def pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ValueError
                result[key] = value
            return result

        lines = raw.splitlines()
        cleanup_terminal = {"state": "cleanup_terminal", "status": "owned_cleanup_passed"}
        terminals = [json.loads(line, object_pairs_hook=pairs) for line in lines[1:]]

        def normal_terminal(value):
            return (type(value) is dict and set(value) == {"state", "status", "cleanup"}
                    and value["state"] == "terminal" and value["cleanup"] == "passed"
                    and value["status"] in {"database_diagnostic_passed", "blocked"})

        completed = args.supervised_terminal and (
            len(terminals) == 1 and (normal_terminal(terminals[0]) or terminals[0] == cleanup_terminal)
            or len(terminals) == 2 and normal_terminal(terminals[0]) and terminals[1] == cleanup_terminal)
        if (len(lines) != 1 and not completed) or not raw.endswith(b"\n"):
            raise RestoreFailure("diagnostic_cleanup_requires_unfinished_attempt")
        attempt = json.loads(lines[0], object_pairs_hook=pairs)
        attempt_keys = {"schema", "budget_sha256", "run_id", "state", "decoded_basename"}
        component_attempt = "components_plan_sha256" in attempt
        if (set(attempt) != attempt_keys | ({"components_plan_sha256"} if component_attempt else set())
                or component_attempt != component_budget
                or component_attempt and attempt["components_plan_sha256"] != budget["components_plan_sha256"]
                or component_attempt and re.fullmatch(r"[0-9a-f]{64}", str(attempt["components_plan_sha256"])) is None
                or attempt["schema"] != "costflow.same_host_diagnostic_attempt.v1"
                or attempt["budget_sha256"] != args.expected_budget_sha256
                or attempt["state"] != "reserved_before_container_creation"
                or not RUN_ID_RE.fullmatch(str(attempt["run_id"]))
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}", str(attempt["decoded_basename"]))
                or ".." in attempt["decoded_basename"]):
            raise RestoreFailure("diagnostic_cleanup_attempt_rejected")
        config = tempfile.TemporaryDirectory(prefix="cleanup-docker-config-", dir=DIAGNOSTIC_STATE)

        def bounded(command, **kwargs):
            remaining = cleanup_deadline - time.monotonic()
            if remaining <= 0:
                raise RestoreFailure("diagnostic_cleanup_deadline")
            kwargs["timeout"] = min(kwargs["timeout"], remaining)
            arguments = ["docker", "--config", config.name, "--host", "unix:///var/run/docker.sock", *command[1:]]
            kwargs["env"] = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}
            return (_diagnostic_run(arguments, private_dir=DIAGNOSTIC_STATE, check_capacity=lambda: None,
                                    helper_envelope=helper_envelope, **kwargs)
                    if runner is None else runner(arguments, **kwargs))

        name = CONTAINER_PREFIX + attempt["run_id"]
        stage = "cleanup_container_identity"
        found = _run(bounded, ["docker", "inspect", "--format", IDENTITY_FORMAT, name], timeout=10)
        fields = (found.stdout or "").strip().split("|")
        if found.returncode != 0 and args.supervised_terminal:
            absent = _run(bounded, ["docker", "ps", "-aq", "--filter", "name=^/" + re.escape(name) + "$"], timeout=10)
            if absent.returncode or (absent.stdout or "").strip():
                raise RestoreFailure("diagnostic_cleanup_container_identity_unverified")
            evidence["container_cleanup"] = "verified_owned_name_absent"
        else:
            if (found.returncode != 0 or len(fields) != 5 or not CONTAINER_ID_RE.fullmatch(fields[0])
                    or fields[1:] != ["/" + name, budget["image_id"], attempt["run_id"], budget["decoded_dump_sha256"]]):
                raise RestoreFailure("diagnostic_cleanup_container_identity_unverified")
            _verify_container_identity(runner=bounded, container_id=fields[0], container_name=name,
                image_id=budget["image_id"], run_id=attempt["run_id"], dump_sha256=budget["decoded_dump_sha256"], timeout=10)
            stage = "cleanup_owned_container_remove"
            removed = _run(bounded, ["docker", "rm", "--force", fields[0]], timeout=10)
            if removed.returncode != 0:
                raise RestoreFailure("diagnostic_cleanup_container_failed")
            evidence["container_cleanup"] = "verified_owned_container_removed"
        if component_attempt or args.supervised_terminal:
            absent = _run(bounded, ["docker", "ps", "-aq", "--filter", "name=^/" + re.escape(name) + "$"], timeout=10)
            if absent.returncode or (absent.stdout or "").strip():
                raise RestoreFailure("component_owned_cleanup_absence_unverified")
        if component_attempt:
            if evidence["container_cleanup"] == "verified_owned_container_removed":
                absent = _run(bounded, ["docker", "ps", "-aq", "--filter", "id=" + fields[0]], timeout=10)
                if absent.returncode or (absent.stdout or "").strip():
                    raise RestoreFailure("component_owned_cleanup_absence_unverified")
            evidence["components_plan_sha256"] = attempt["components_plan_sha256"]
        if args.remove_owned_decoded:
            decoded = DIAGNOSTIC_STATE / attempt["decoded_basename"]
            stage = "cleanup_decoded_bind"
            decoded_fd = os.open(decoded, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            before = os.fstat(decoded_fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_mode & 0o077
                    or before.st_nlink != 1 or before.st_size != budget["decoded_bytes"]):
                raise RestoreFailure("diagnostic_cleanup_decoded_unverified")
            digest, count, deadline = hashlib.sha256(), 0, min(cleanup_deadline, time.monotonic() + 30)
            while True:
                block = os.read(decoded_fd, 65536)
                if not block:
                    break
                count += len(block)
                if count > before.st_size or time.monotonic() >= deadline:
                    raise RestoreFailure("diagnostic_cleanup_decoded_unverified")
                digest.update(block)
            if (count != before.st_size or digest.hexdigest() != budget["decoded_dump_sha256"]
                    or _diagnostic_file_identity(before) != _diagnostic_file_identity(os.fstat(decoded_fd))
                    or _diagnostic_file_identity(before) != _diagnostic_file_identity(os.stat(decoded, follow_symlinks=False))):
                raise RestoreFailure("diagnostic_cleanup_decoded_unverified")
            stage = "cleanup_decoded_unlink"
            decoded.unlink()
            evidence["decoded_cleanup"] = "verified_owned_decoded_removed"
        evidence["status"] = "owned_cleanup_passed"
        directory_fd = os.open(DIAGNOSTIC_STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        stage = "cleanup_terminal_persist"
        if not terminals or terminals[-1] != cleanup_terminal:
            os.lseek(attempt_fd, 0, os.SEEK_END)
            os.write(attempt_fd, (json.dumps(cleanup_terminal) + "\n").encode("ascii"))
        os.fsync(attempt_fd)
    except (RestoreFailure, OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        evidence.update(failure_stage=stage, exception_type=type(error).__name__, errno=error.errno if isinstance(error, OSError) else None)
        evidence.update(status="blocked", error_code=error.error_code if isinstance(error, RestoreFailure) else "diagnostic_cleanup_local_operation_failed")
    finally:
        for fd in (decoded_fd, attempt_fd, lock_fd):
            if fd is not None:
                os.close(fd)
        if config is not None:
            config.cleanup()
        raw = (json.dumps(evidence, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
        if output_fd is not None:
            os.write(output_fd, raw)
            os.fsync(output_fd)
            os.close(output_fd)
        stdout.write(raw.decode("ascii"))
    return 0 if evidence["status"] == "owned_cleanup_passed" else 2


BATCH_FIELDS = {"schema", "instance_id", "accepted_decision_reference", "decode_budget", "restore_budget",
                "components", "oracle_projection", "capture_artifacts", "expected_capture_sha256",
                "expected_database_names", "docker_metadata_peak_bytes", "docker_metadata_qualification_reference"}


def _batch_bytes(record):
    return (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def _batch_put(name, record, *, maximum=16384):
    raw = _batch_bytes(record)
    if len(raw) > maximum:
        raise RestoreFailure("batch_record_size_exceeded")
    path = DIAGNOSTIC_STATE / name
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        remaining = memoryview(raw)
        while remaining:
            count = os.write(fd, remaining)
            if count <= 0:
                raise RestoreFailure("batch_record_write_failed")
            remaining = remaining[count:]
        os.fsync(fd)
    finally:
        os.close(fd)
    directory = os.open(DIAGNOSTIC_STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return path, hashlib.sha256(raw).hexdigest()


def _batch_policy(record):
    from scripts.staging_restore_binding import RECOVERY_COMPONENTS

    decode_fields = {"schema", "instance_id", "accepted_decision_reference", "source_dump_name", "source_dump_sha256",
        "source_bytes", "decoder_sha256", "maximum_decoded_bytes", "timeout_seconds", "production_memory_reserve_bytes",
        "helper_memory_reserve_bytes", "production_root_reserve_bytes", "additional_root_peak_bytes", "swap_free_floor_bytes"}
    if (type(record) is not dict or set(record) != BATCH_FIELDS or record["schema"] != "costflow.same_host_recovery_batch.v1"
            or type(DIAGNOSTIC_INSTANCE) is not str or record["instance_id"] != DIAGNOSTIC_INSTANCE
            or type(record["accepted_decision_reference"]) is not str
            or not 1 <= len(record["accepted_decision_reference"]) <= 256
            or type(record["decode_budget"]) is not dict or set(record["decode_budget"]) != decode_fields
            or type(record["restore_budget"]) is not dict
            or set(record["restore_budget"]) != (DIAGNOSTIC_BUDGET_FIELDS | {"components_plan_sha256"}) - {"precheck_sha256"}
            or type(record["capture_artifacts"]) is not dict or set(record["capture_artifacts"]) != RECOVERY_COMPONENTS
            or type(record["expected_database_names"]) is not list or not 2 <= len(record["expected_database_names"]) <= 16
            or any(type(name) is not str or DATABASE_RE.fullmatch(name) is None for name in record["expected_database_names"])
            or len(set(record["expected_database_names"])) != len(record["expected_database_names"])
            or not {"postgres", "_supabase"} <= set(record["expected_database_names"])
            or re.fullmatch(r"[0-9a-f]{64}", str(record["expected_capture_sha256"])) is None
            or type(record["docker_metadata_peak_bytes"]) is not int
            or not 0 < record["docker_metadata_peak_bytes"] <= 128 * 1024**2
            or type(record["docker_metadata_qualification_reference"]) is not str
            or not 1 <= len(record["docker_metadata_qualification_reference"]) <= 256):
        raise RestoreFailure("batch_policy_rejected")
    for reference, maximum in ((record["components"], 512 * 1024), (record["oracle_projection"], 16384),
                               *((value, 16 * 1024**2) for value in record["capture_artifacts"].values())):
        if (type(reference) is not dict or set(reference) != {"path", "sha256", "bytes"}
                or type(reference["path"]) is not str or re.fullmatch(r"/[A-Za-z0-9_./-]+", reference["path"]) is None
                or type(reference["bytes"]) is not int or not 0 < reference["bytes"] <= maximum
                or re.fullmatch(r"[0-9a-f]{64}", str(reference["sha256"])) is None):
            raise RestoreFailure("batch_private_reference_rejected")
    decode, restore = record["decode_budget"], record["restore_budget"]
    # Reuse the retained phase definitions before observation or side effects.
    _decode_budget_definition({**decode, "precheck_sha256": "0" * 64})
    _diagnostic_budget_definition({**restore, "precheck_sha256": "0" * 64})
    if type(decode["source_dump_name"]) is not str or re.fullmatch(r"costflow-\d{8}\.dump\.zst", decode["source_dump_name"]) is None:
        raise RestoreFailure("batch_source_name_rejected")
    for budget in (decode, restore):
        if (budget["instance_id"] != record["instance_id"]
                or budget["accepted_decision_reference"] != record["accepted_decision_reference"]
                or budget["helper_memory_reserve_bytes"] != HELPER_RESERVE_BYTES
                or budget["production_memory_reserve_bytes"] != 1088 * 1024**2
                or budget["production_root_reserve_bytes"] != 8 * 1024**3
                or budget["additional_root_peak_bytes"] != 4 * 1024**3 + 256 * 1024**2
                or budget["swap_free_floor_bytes"] != 32 * 1024**2):
            raise RestoreFailure("batch_fixed_reserves_required")
    if (decode["schema"] != "costflow.same_host_decode_budget.v1"
            or restore["schema"] != "costflow.same_host_components_budget.v1"
            or decode["timeout_seconds"] != 180 or restore["timeout_seconds"] != 300
            or decode["maximum_decoded_bytes"] != 4 * 1024**3
            or decode["source_dump_sha256"] != restore["source_dump_sha256"]
            or restore["components_plan_sha256"] != record["components"]["sha256"]
            or restore["image"] != SUPABASE_DIAGNOSTIC_IMAGE
            or (restore["memory_mib"], restore["pgdata_tmpfs_mib"]) not in {(512, 192), (768, 384), (1024, 512)}):
        raise RestoreFailure("batch_fixed_phase_policy_required")
    return {"work_seconds": 810, "cleanup_seconds": 90, "total_seconds": 900,
            "helper_reserve_bytes": HELPER_RESERVE_BYTES, "owned_write_ceiling_bytes": 4 * 1024**3 + 64 * 1024**2,
            "external_docker_metadata_declared_bytes": record["docker_metadata_peak_bytes"],
            "native_aggregate_disk_quota": False, "site_measurements_verified": False}


def _batch_oracle_preflight(record, *, check=lambda: None):
    from scripts.staging_restore_binding import validate_recovery_oracle_bindings

    _component_read(record["components"], maximum=512 * 1024, check=check)
    parsed = _component_plan(Path(record["components"]["path"]), record["components"]["sha256"],
        budget=record["restore_budget"], check=check, deferred_primary=True)
    if parsed["file_tmpfs_mib"] > 16:
        raise RestoreFailure("helper_fixed_file_tmpfs_required")
    # Retain the original declarative shape, without derived private SQL bytes.
    plan = _component_record(Path(record["components"]["path"]), record["components"]["sha256"])
    coverage_ref = plan["coverage"]
    _coverage, coverage_raw = _component_record(Path(coverage_ref["path"]), coverage_ref["sha256"], return_raw=True)
    projection = _component_read(record["oracle_projection"], maximum=16384, collect=True, check=check)[1]
    artifacts = {"components": {}, "databases": {}}
    for name, descriptor in record["capture_artifacts"].items():
        _component_read(descriptor, maximum=16 * 1024**2, check=check)
        artifacts["components"][name] = {key: descriptor[key] for key in ("sha256", "bytes")}
    restore_oracles = {"globals": {}, "databases": {}}
    for name, descriptor in {"globals": plan["globals"]["raw"], **plan["archives"]}.items():
        if {key: descriptor[key] for key in ("sha256", "bytes")} != artifacts["components"][name]:
            raise RestoreFailure("batch_capture_component_mismatch")
    for name, item, is_global in [("globals", plan["globals"], True),
                                 *((name, item, False) for name, item in plan["databases"].items())]:
        oracle = item["oracle"]
        sql = _component_sql(oracle["sql"], kind="oracle", check=check)
        triple = {"sql_sha256": hashlib.sha256(sql).hexdigest(),
                  "expected_stdout_sha256": oracle["expected_stdout_sha256"], "source_sha256": oracle["source_sha256"]}
        if is_global:
            restore_oracles["globals"] = triple
        else:
            restore_oracles["databases"][name] = triple
            dump = item["dump"]
            artifacts["databases"][name] = {key: dump[key] for key in ("sha256", "bytes")}
            if name == "postgres":
                if dump["sha256"] != record["restore_budget"]["decoded_dump_sha256"] or dump["bytes"] != record["restore_budget"]["decoded_bytes"]:
                    raise RestoreFailure("batch_primary_decode_binding_mismatch")
            elif _component_read(dump, maximum=4 * 1024**3, check=check)[0] != b"PGDMP":
                raise RestoreFailure("component_custom_dump_required")
    return plan, validate_recovery_oracle_bindings(Path(coverage_ref["path"]),
        expected_sha256=coverage_ref["sha256"], source_fingerprint_sha256=plan["source_fingerprint_sha256"],
        dump_sha256=record["restore_budget"]["decoded_dump_sha256"], canonical_snapshot_sha256=plan["canonical_snapshot_sha256"],
        business_manifest_sha256=plan["business_manifest_sha256"], expected_capture_sha256=record["expected_capture_sha256"],
        expected_database_names=record["expected_database_names"], artifact_bindings=artifacts,
        source_oracle_projection=projection, expected_projection_sha256=record["oracle_projection"]["sha256"],
        restore_oracles=restore_oracles, raw_bytes=coverage_raw)


def _batch_capacity(packet):
    budget = packet["restore_budget"]
    memory, disk, swap = _diagnostic_capacity()
    required_memory = budget["memory_mib"] * 1024**2 + HELPER_RESERVE_BYTES + 1088 * 1024**2
    required_disk = 8 * 1024**3 + 4 * 1024**3 + 256 * 1024**2
    if (any(type(value) is not int or value < 0 for value in (memory, disk, swap))
            or memory < required_memory or disk < required_disk or swap < 32 * 1024**2):
        raise RestoreFailure("batch_initial_headroom_insufficient")


class _BatchWrites:
    """Closed private operation directory and bounded owned descriptor set.

    Native per-file limits plus these fixed file/count bounds cover helper writes.
    This is not a filesystem quota on the external Docker daemon or root disk.
    """
    def __init__(self, directory, *, outer_lock_fd=None, outer_directory=None):
        self.directory = directory
        self.identity = _diagnostic_file_identity(directory.stat())[:2]
        self.peak = 0
        self.file_identities = {}
        match = re.fullmatch(r"batch-([0-9a-f]{64})", directory.name)
        self.batch_sha256 = match[1] if match else None
        self.outer_lock_fd, self.outer_directory = outer_lock_fd, outer_directory
        self.outer_identity = (_diagnostic_file_identity(outer_directory.stat())[:2]
                               if outer_directory is not None else None)

    def check(self):
        if (self.directory.resolve() != self.directory or self.directory.is_symlink()
                or _diagnostic_file_identity(self.directory.stat())[:2] != self.identity):
            raise RestoreFailure("batch_write_directory_changed")
        if self.outer_lock_fd is not None:
            info = self.outer_directory.stat(follow_symlinks=False)
            lock = self.outer_directory / "same-host-restore.lock"
            held = os.fstat(self.outer_lock_fd)
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o700
                    or _diagnostic_file_identity(info)[:2] != self.outer_identity
                    or not stat.S_ISREG(held.st_mode) or held.st_uid != os.geteuid()
                    or held.st_nlink != 1 or stat.S_IMODE(held.st_mode) != 0o600
                    or _diagnostic_file_identity(held) !=
                       _diagnostic_file_identity(lock.stat(follow_symlinks=False))):
                raise RestoreFailure("batch_outer_lock_binding_changed")
        regular = {"batch.json": 16384, "precheck.json": 8192, "decode-budget.json": 16384,
                   "decode-result.json": 16384, "restore-budget.json": 16384, "restore-result.json": 16384,
                   "components.json": 512 * 1024, "batch-result.json": 8192, "cleanup-result.json": 16384,
                   "same-host-restore.lock": 0}
        total, families, entries, inodes, family_names = 0, set(), 0, set(), {}
        for path in self.directory.iterdir():
            entries += 1
            if entries > 24:
                raise RestoreFailure("batch_write_count_exceeded")
            info = path.lstat()
            if (info.st_uid != os.geteuid() or info.st_nlink != 1 and not stat.S_ISDIR(info.st_mode)
                    or info.st_mode & 0o077 or path.is_symlink()):
                raise RestoreFailure("batch_write_identity_rejected")
            if stat.S_ISDIR(info.st_mode):
                if re.fullmatch(r"(?:docker-config|cleanup-docker-config)-[a-z0-9_]{8}", path.name) is None or any(path.iterdir()):
                    raise RestoreFailure("batch_unexpected_write_directory")
                total += max(info.st_size, info.st_blocks * 512)
                continue
            if not stat.S_ISREG(info.st_mode):
                raise RestoreFailure("batch_unexpected_write_type")
            identity = (info.st_dev, info.st_ino)
            if self.file_identities.setdefault(path.name, identity) != identity:
                raise RestoreFailure("batch_write_file_replaced")
            maximum = regular.get(path.name)
            if maximum is None:
                match = re.fullmatch(r"(decoded|decode-attempt|attempt|flight|helper-terminal|helper-cleanup)-([0-9a-f]{64})\.(dump|json)", path.name)
                if not match or (match[1] == "decoded") != (match[3] == "dump") or match[1] in families:
                    raise RestoreFailure("batch_unexpected_write_path")
                families.add(match[1])
                family_names[match[1]] = match[2]
                maximum = 4 * 1024**3 if match[1] == "decoded" else 16384
            if info.st_size > maximum:
                raise RestoreFailure("batch_write_file_ceiling")
            total += max(info.st_size, info.st_blocks * 512)
            inodes.add((info.st_dev, info.st_ino))
        if self.batch_sha256 is not None:
            _diagnostic_record(self.directory / "batch.json", self.batch_sha256)
            for family, suffix in family_names.items():
                expected = self.batch_sha256 if family == "helper-terminal" else None
                if family in {"decoded", "decode-attempt"} and (self.directory / "decode-budget.json").exists():
                    expected = _sha256_file(self.directory / "decode-budget.json")
                elif family in {"attempt", "flight"} and (self.directory / "restore-budget.json").exists():
                    expected = _sha256_file(self.directory / "restore-budget.json")
                if suffix != expected:
                    raise RestoreFailure("batch_write_family_binding_failed")
        # Anonymous stdlib spool files are private, unlinked, at most three,
        # bounded by the retained16MiB stdin and native CLI64KiB stdout/stderr.
        anonymous = 0
        for leaf in Path("/proc/self/fd").iterdir():
            try:
                target = os.readlink(leaf)
                info = os.stat(leaf)
            except OSError:
                continue
            if target.startswith(str(self.directory) + "/") and target.endswith(" (deleted)") and stat.S_ISREG(info.st_mode):
                identity = (info.st_dev, info.st_ino)
                if identity in inodes:
                    continue
                inodes.add(identity)
                anonymous += 1
                if anonymous > 3 or info.st_size > 16 * 1024**2 or info.st_nlink != 0 or info.st_uid != os.geteuid():
                    raise RestoreFailure("batch_anonymous_write_ceiling")
                total += max(info.st_size, info.st_blocks * 512)
        if total > 4 * 1024**3 + 64 * 1024**2:
            raise RestoreFailure("batch_total_owned_write_ceiling")
        self.peak = max(self.peak, total)
        return total


def _batch_cleanup(batch_path, batch_sha256, *, runner, helper_envelope):
    """Reconcile only this new batch directory; never production/source state."""
    from io import StringIO

    from scripts.server_rebuild_reference import unique_object

    record = _diagnostic_record(batch_path, batch_sha256)
    _batch_policy(record)
    result = {"status": "blocked", "decoded_cleanup": "retained", "container_cleanup": "not_reserved"}
    helper_envelope.writes.check()
    # Derived records grant no independent cleanup authority. Bind them back to
    # the immutable packet and its one allowed primary-path adaptation.
    precheck = DIAGNOSTIC_STATE / "precheck.json"
    precheck_sha = _sha256_file(precheck) if precheck.exists() else None
    if precheck_sha is not None:
        _diagnostic_record(precheck, precheck_sha)
    decode_budget = {**record["decode_budget"], "precheck_sha256": precheck_sha}
    decode_sha = hashlib.sha256(_batch_bytes(decode_budget)).hexdigest()
    decode = DIAGNOSTIC_STATE / "decode-budget.json"
    if decode.exists() and (precheck_sha is None or _diagnostic_record(decode) != decode_budget
                            or _sha256_file(decode) != decode_sha):
        raise RestoreFailure("batch_derived_decode_binding_failed")
    restore = DIAGNOSTIC_STATE / "restore-budget.json"
    if restore.exists():
        budget = _diagnostic_record(restore)
        sha = _sha256_file(restore)
        original = _component_record(Path(record["components"]["path"]), record["components"]["sha256"])
        original["databases"]["postgres"]["dump"]["path"] = str(DIAGNOSTIC_STATE / ("decoded-" + decode_sha + ".dump"))
        component_sha = hashlib.sha256(_batch_bytes(original)).hexdigest()
        component = DIAGNOSTIC_STATE / "components.json"
        expected = {**record["restore_budget"], "precheck_sha256": precheck_sha, "components_plan_sha256": component_sha}
        if (not decode.exists() or precheck_sha is None or budget != expected
                or sha != hashlib.sha256(_batch_bytes(expected)).hexdigest()
                or _component_record(component, component_sha) != original):
            raise RestoreFailure("batch_derived_restore_binding_failed")
        attempt = DIAGNOSTIC_STATE / ("attempt-" + sha + ".json")
        if attempt.exists():
            sink = StringIO()
            code = _diagnostic_cleanup_main(["--budget-json", str(restore), "--expected-budget-sha256", sha,
                "--json-out", str(DIAGNOSTIC_STATE / "cleanup-result.json"), "--supervised-terminal"],
                runner=runner, stdout=sink, helper_envelope=helper_envelope)
            if code != 0:
                return result
            result["container_cleanup"] = "verified_owned_target_absent"
        elif (DIAGNOSTIC_STATE / ("flight-" + sha + ".json")).exists():
            raise RestoreFailure("batch_container_reservation_missing")
    if decode.exists():
        budget, sha = decode_budget, decode_sha
        path = DIAGNOSTIC_STATE / ("decoded-" + sha + ".dump")
        if path.exists() or path.is_symlink():
            attempt = DIAGNOSTIC_STATE / ("decode-attempt-" + sha + ".json")
            with os.fdopen(os.open(attempt, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077
                        or info.st_nlink != 1 or not 0 < info.st_size <= 16384):
                    raise RestoreFailure("batch_decode_ownership_unverified")
                raw = stream.read(16385)
                if (len(raw) != info.st_size or not raw.endswith(b"\n")
                        or any(_diagnostic_file_identity(value) != _diagnostic_file_identity(info) for value in
                               (os.fstat(stream.fileno()), attempt.stat(follow_symlinks=False)))):
                    raise RestoreFailure("batch_decode_ownership_unverified")
                def invalid(_):
                    raise RestoreFailure("batch_decode_ownership_unverified")
                rows = [json.loads(line, object_pairs_hook=unique_object, parse_constant=invalid) for line in raw.splitlines()]
            if (not 2 <= len(rows) <= 3 or rows[0] != {"state": "reserved_before_decode"}
                    or type(rows[1]) is not dict
                    or set(rows[1]) != {"state", "identity"} or rows[1]["state"] != "decoded_created"
                    or type(rows[1]["identity"]) is not list or len(rows[1]["identity"]) != 9
                    or any(type(value) is not int or value < 0 for value in rows[1]["identity"])
                    or rows[1]["identity"][2] != 0 or rows[1]["identity"][5] != os.geteuid()
                    or not stat.S_ISREG(rows[1]["identity"][7])
                    or stat.S_IMODE(rows[1]["identity"][7]) != 0o600 or rows[1]["identity"][8] != 1
                    or len(rows) == 3 and (type(rows[2]) is not dict or set(rows[2]) != {"state", "status", "cleanup"}
                        or rows[2]["state"] != "terminal" or rows[2]["status"] != "decoded_source_bound"
                        or rows[2]["cleanup"] != "not_needed")):
                raise RestoreFailure("batch_decode_ownership_unverified")
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                current = os.fstat(fd)
                if (not stat.S_ISREG(current.st_mode) or current.st_nlink != 1 or current.st_uid != os.geteuid()
                        or stat.S_IMODE(current.st_mode) != 0o600 or current.st_size > budget["maximum_decoded_bytes"]
                        or (current.st_dev, current.st_ino) != tuple(rows[1]["identity"][:2])
                        or _diagnostic_file_identity(current) != _diagnostic_file_identity(path.stat(follow_symlinks=False))):
                    raise RestoreFailure("batch_decode_ownership_unverified")
                path.unlink()
                result["decoded_cleanup"] = "verified_owned_decoded_removed"
            finally:
                os.close(fd)
    elif any(path.name.startswith(("decoded-", "decode-attempt-")) for path in DIAGNOSTIC_STATE.iterdir()):
        raise RestoreFailure("batch_decode_ownership_unverified")
    helper_envelope.writes.check()
    result["status"] = "passed"
    return result


def _batch_main(argv, *, runner, run_id_factory, secret_factory, sleeper, environ, stdout,
                synthetic_decode_observer=None, synthetic_component_observer=None, operation_started=None):
    entered = time.monotonic()
    started = entered if operation_started is None else operation_started
    import fcntl
    import signal
    from io import StringIO


    parser = argparse.ArgumentParser(description="One fixed private observation/decode/component-restore batch")
    parser.add_argument("--batch-json", type=Path, required=True)
    parser.add_argument("--expected-batch-sha256", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    original_state, original_bytecode = DIAGNOSTIC_STATE, sys.dont_write_bytecode
    record = {"schema": "costflow.same_host_recovery_batch_result.v1", "status": "blocked", "phase": "input",
              "production_modified": False, "offhost_transfer": False, "complete_recovery_qualified": False,
              "application_restore_qualified": False, "native_qualification_inferred": False}
    envelope = None
    global_lock = local_lock = None
    previous_handler = None
    previous_timer = None
    operation = None
    previous_file_limit = None
    try:
        if (type(started) not in (int, float) or not 0 < started <= entered
                or entered - started >= 810):
            raise RestoreFailure("batch_original_deadline_exhausted")
        packet = _diagnostic_record(args.batch_json, args.expected_batch_sha256)
        record["policy"] = _batch_policy(packet)
        if hashlib.sha256(_batch_bytes(packet)).hexdigest() != args.expected_batch_sha256:
            raise RestoreFailure("batch_canonical_bytes_required")
        if not args.apply:
            record.update(status="planned", restore_admitted=False)
        else:
            if not sys.dont_write_bytecode:
                raise RestoreFailure("batch_no_bytecode_launcher_required")
            from scripts import ops_backup_daily_diagnostics as daily
            from scripts.ops_same_host_restore_preflight import observe

            if (os.getuid() != 0 or os.geteuid() != 0 or args.batch_json.absolute().parent != original_state
                    or original_state.resolve() != original_state or original_state.stat().st_uid != 0
                    or stat.S_IMODE(original_state.stat().st_mode) != 0o700
                    or any((os.environ if environ is None else environ).get(key) for key in
                           ("DOCKER_HOST", "DOCKER_CONTEXT", "PGSERVICE", "PGSERVICEFILE", "PGHOSTADDR", "PGOPTIONS"))):
                raise RestoreFailure("batch_private_root_route_required")
            def expired(_signum, _frame):
                raise RestoreFailure("batch_phase_deadline")
            previous_handler = signal.signal(signal.SIGALRM, expired)
            previous_timer = signal.setitimer(signal.ITIMER_REAL, max(0.001, started + 810 - time.monotonic()))
            sys.dont_write_bytecode = True
            import resource

            previous_file_limit = resource.getrlimit(resource.RLIMIT_FSIZE)
            record["phase"] = "live_headroom"
            _batch_capacity(packet)
            _diagnostic_storage_binding(include_docker=True)
            global_lock = os.open(original_state / "same-host-restore.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            info = os.fstat(global_lock)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077 or info.st_nlink != 1:
                raise RestoreFailure("diagnostic_lock_rejected")
            fcntl.flock(global_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            operation = original_state / ("batch-" + args.expected_batch_sha256)
            operation.mkdir(mode=0o700)  # New exclusive directory; no adoption/reset/retry.
            globals()["DIAGNOSTIC_STATE"] = operation
            storage_binding = _diagnostic_storage_binding(include_docker=True)
            batch_path = _batch_put("batch.json", packet)[0]
            # Keep the caller's immutable exact bytes/hash, not a re-encoded authority.
            if _sha256_file(batch_path) != args.expected_batch_sha256:
                raise RestoreFailure("batch_canonical_bytes_required")
            local_lock = os.open(operation / "same-host-restore.lock", os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            fcntl.flock(local_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            writes = _BatchWrites(operation, outer_lock_fd=global_lock, outer_directory=original_state)
            envelope = _DiagnosticHelperEnvelope(batch_path, args.expected_batch_sha256,
                inherited_fds=(local_lock,), runner=runner, work_deadline=started + 810, batch=True, writes=writes).start()
            record["phase"] = "source_oracles"
            def source_capacity():
                envelope.check_work()
                _batch_capacity(packet)
                if _diagnostic_storage_binding(include_docker=True) != storage_binding:
                    raise RestoreFailure("diagnostic_storage_binding_changed")
            plan, oracle = _batch_oracle_preflight(packet, check=source_capacity)
            record["oracle_contract"] = oracle
            record["phase"] = "cached_image"
            _diagnostic_image_defaults(packet["restore_budget"]["image"])
            with tempfile.TemporaryDirectory(prefix="docker-config-", dir=operation) as image_config:
                def image_runner(command, **kwargs):
                    source_capacity()
                    arguments = ["docker", "--config", image_config, "--host", "unix:///var/run/docker.sock", *command[1:]]
                    kwargs["env"] = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}
                    kwargs["timeout"] = max(0.001, min(kwargs["timeout"], envelope.deadline-time.monotonic()))
                    result = (_diagnostic_run(arguments, private_dir=operation, check_capacity=source_capacity,
                        helper_envelope=envelope, **kwargs) if runner is None else runner(arguments, **kwargs))
                    source_capacity()
                    return result
                active = _run(image_runner, ["docker", "ps", "-aq", "--filter", "label=costflow.restore.same_host=true"], timeout=10)
                if active.returncode or (active.stdout or "").strip():
                    raise RestoreFailure("diagnostic_owned_flight_present_or_unverified")
                root = _run(image_runner, ["docker", "info", "--format", "{{.DockerRootDir}}"], timeout=10)
                if root.returncode or (root.stdout or "").strip() != packet["restore_budget"]["docker_root_dir"]:
                    raise RestoreFailure("diagnostic_docker_root_unverified")
                _diagnostic_cached_image(runner=image_runner, budget=packet["restore_budget"])
            record["phase"] = "observation"
            signal.setitimer(signal.ITIMER_REAL, max(0.001, min(50, envelope.deadline - time.monotonic())))
            observed = datetime.now(UTC)
            precheck = {"schema": "costflow.backup_daily_diagnostic.v1", "observed_at": observed.isoformat(),
                "host_resources": observe(), "daily": daily.diagnose(observed), "restore_admitted": False}
            envelope.check_work()
            precheck_path, precheck_sha = _batch_put("precheck.json", precheck, maximum=8192)
            decode_budget = {**packet["decode_budget"], "precheck_sha256": precheck_sha}
            restore_budget = {**packet["restore_budget"], "precheck_sha256": precheck_sha}
            _decode_budget(decode_budget, precheck, now=datetime.now(UTC))
            _diagnostic_budget(restore_budget, precheck, now=datetime.now(UTC))
            _supervised_budget(restore_budget, precheck)
            record["phase"] = "decode"
            signal.setitimer(signal.ITIMER_REAL, max(0.001, min(180, envelope.deadline - time.monotonic())))
            decode_path, decode_sha = _batch_put("decode-budget.json", decode_budget)
            sink = StringIO()
            code = _decode_main(["--budget-json", str(decode_path), "--expected-budget-sha256", decode_sha,
                "--precheck-json", str(precheck_path), "--json-out", str(operation / "decode-result.json"), "--apply"],
                stdout=sink, synthetic_observer=synthetic_decode_observer, helper_envelope=envelope, shared_lock_fd=local_lock)
            decoded = _diagnostic_record(operation / "decode-result.json")
            if (code != 0 or decoded["status"] != "decoded_source_bound"
                    or decoded["decoded_sha256"] != restore_budget["decoded_dump_sha256"]
                    or decoded["decoded_bytes"] != restore_budget["decoded_bytes"]):
                raise RestoreFailure("batch_decode_source_binding_failed")
            decoded_path = operation / decoded["decoded_basename"]
            plan["databases"]["postgres"]["dump"]["path"] = str(decoded_path)
            component_path, component_sha = _batch_put("components.json", plan, maximum=512 * 1024)
            restore_budget["components_plan_sha256"] = component_sha
            restore_path, restore_sha = _batch_put("restore-budget.json", restore_budget)
            record["phase"] = "restore"
            signal.setitimer(signal.ITIMER_REAL, max(0.001, min(300, envelope.deadline - time.monotonic())))
            code = _diagnostic_main(["--dump", str(decoded_path), "--budget-json", str(restore_path),
                "--expected-budget-sha256", restore_sha, "--precheck-json", str(precheck_path), "--json-out",
                str(operation / "restore-result.json"), "--restore-components", str(component_path),
                "--expected-restore-components-sha256", component_sha, "--apply"], runner=runner,
                run_id_factory=run_id_factory, secret_factory=secret_factory, sleeper=sleeper, environ=environ,
                stdout=StringIO(), synthetic_component_observer=synthetic_component_observer,
                external_envelope=envelope, shared_lock_fd=local_lock)
            if code != 0:
                raise RestoreFailure("batch_component_restore_blocked")
            envelope.check_work()
            record.update(status="components_restored_and_oracles_matched", phase="cleanup")
    except (RestoreFailure, StagingBindingError, OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        record.update(status="blocked", error_code=getattr(error, "error_code", "batch_local_operation_failed"))
    except (KeyboardInterrupt, SystemExit):
        record.update(status="blocked", error_code="batch_interrupted")
    finally:
        if previous_handler is not None:
            signal.setitimer(signal.ITIMER_REAL, 0)
        if local_lock is not None:
            os.close(local_lock)
        if envelope is not None:
            try:
                record["cleanup"] = envelope.close()
                record["owned_write_peak_observed_bytes"] = envelope.writes.peak
            except (RestoreFailure, OSError) as error:
                record.update(status="blocked", error_code=getattr(error, "error_code", "batch_cleanup_unverified"))
        if global_lock is not None:
            os.close(global_lock)
        raw = _batch_bytes(record)
        if len(raw) > 8192:
            record = {"schema": "costflow.same_host_recovery_batch_result.v1", "status": "blocked", "error_code": "batch_safe_output_limit"}
            raw = _batch_bytes(record)
        if operation is not None:
            try:
                _batch_put("batch-result.json", record, maximum=8192)
            except (RestoreFailure, OSError):
                record.update(status="blocked", error_code="batch_terminal_persist_failed")
                raw = _batch_bytes(record)
        globals()["DIAGNOSTIC_STATE"] = original_state
        sys.dont_write_bytecode = original_bytecode
        if previous_file_limit is not None:
            resource.setrlimit(resource.RLIMIT_FSIZE, previous_file_limit)
        if previous_handler is not None:
            signal.signal(signal.SIGALRM, previous_handler)
            if previous_timer is not None and previous_timer[0] > 0:
                signal.setitimer(signal.ITIMER_REAL, max(0.001, previous_timer[0] - (time.monotonic() - started)), previous_timer[1])
        stdout.write(raw.decode("ascii"))
    return 0 if record["status"] in {"planned", "components_restored_and_oracles_matched"} else 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", type=Path, required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--release-version", choices=("2.2.2", *CURRENT_RESTORE_VERSIONS), default="2.2.2")
    parser.add_argument("--environment", choices=("development", "staging"), default="development")
    parser.add_argument("--staging-manifest", type=Path)
    parser.add_argument("--recovery-coverage-manifest", type=Path)
    parser.add_argument("--expected-recovery-coverage-sha256", default="")
    parser.add_argument("--memory-mib", type=int, default=DEFAULT_MEMORY_MIB)
    parser.add_argument("--cpus", type=int, default=DEFAULT_CPUS)
    parser.add_argument("--database", default=DEFAULT_RESTORE_DATABASE)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--expected-tree", required=True)
    parser.add_argument("--expected-source-archive-sha256", required=True)
    parser.add_argument("--expected-canonical-snapshot-sha256", required=True)
    parser.add_argument("--expected-active-source-count", type=int, required=True)
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--no-owner", action="store_true")
    parser.add_argument("--no-acl", action="store_true")
    parser.add_argument("--schema", action="append", default=[])
    parser.add_argument(
        "--ensure-login-least-privilege-role", action="append", default=[]
    )
    parser.add_argument("--ensure-nologin-owner-role", action="append", default=[])
    parser.add_argument("--ensure-restore-schema", action="append", default=[])
    parser.add_argument("--require-extension", action="append", default=[], metavar="NAME=VERSION@SCHEMA")
    parser.add_argument("--require-setting", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument("--timeout-seconds", type=int, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--application-restore-evidence-out", type=Path)
    parser.add_argument("--verify-command", nargs=argparse.REMAINDER, default=[])
    return parser


def main(
    argv: list[str] | None = None,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    run_id_factory: Callable[[], str] | None = None,
    secret_factory: Callable[[], str] | None = None,
    sleeper: Callable[[float], None] | None = None,
    environ: Mapping[str, str] | None = None,
    stdout: TextIO | None = None,
    synthetic_decode_observer=None,
    synthetic_component_observer=None,
) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments and arguments[0] == "--cloud-disk-restore":
        from scripts.cloud_disk_restore import entry

        return entry(arguments[1:], stdout=stdout or sys.stdout, runner=runner)
    if arguments and arguments[0] == "--single-db-resource-plan":
        return _single_db_resource_main(arguments[1:], stdout=stdout or sys.stdout)
    if arguments and arguments[0] == "--same-host-batch":
        return _batch_main(arguments[1:], runner=runner, run_id_factory=run_id_factory,
            secret_factory=secret_factory, sleeper=sleeper, environ=environ, stdout=stdout or sys.stdout,
            synthetic_decode_observer=synthetic_decode_observer, synthetic_component_observer=synthetic_component_observer)
    if arguments and arguments[0] == "--same-host-cleanup":
        return _diagnostic_cleanup_main(arguments[1:], runner=runner, stdout=stdout or sys.stdout)
    if arguments and arguments[0] == "--same-host-decode":
        return _decode_main(arguments[1:], stdout=stdout or sys.stdout, synthetic_observer=synthetic_decode_observer)
    if arguments and arguments[0] == "--same-host-diagnostic":
        return _diagnostic_main(arguments[1:], runner=runner, run_id_factory=run_id_factory,
                                secret_factory=secret_factory, sleeper=sleeper, environ=environ,
                                stdout=stdout or sys.stdout, synthetic_component_observer=synthetic_component_observer)
    args = _parser().parse_args(argv)
    output_stream = stdout or sys.stdout
    command_runner = runner or subprocess.run
    make_run_id = run_id_factory or _default_run_id
    make_secret = secret_factory or _default_secret
    wait = sleeper or time.sleep
    environment = os.environ if environ is None else environ
    run_id = make_run_id()
    fallback_manifest: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "apply" if args.apply else "plan",
        "status": "failed",
        "production_touched": False,
        "cleanup": {"status": "not_needed", "returncode": None},
    }
    output = args.json_out or DEFAULT_EVIDENCE_DIR / f"local_dump_restore_{run_id}.json"
    if args.environment == "staging":
        resolved_output = output.resolve()
        if args.json_out is None or resolved_output.is_relative_to(ROOT) or output.exists():
            output_stream.write("staging_evidence_output_must_be_new_and_outside_repository\n")
            return 2
    if not 1 <= args.timeout_seconds <= 3600:
        fallback_manifest["error_code"] = "timeout_invalid"
        _write_manifest(output, fallback_manifest)
        output_stream.write(f"{output}\n")
        return 2
    try:
        staging = None
        if not 512 <= args.memory_mib <= 2048 or not 1 <= args.cpus <= 2:
            raise RestoreFailure("resource_budget_invalid")
        if bool(args.recovery_coverage_manifest) != bool(args.expected_recovery_coverage_sha256):
            raise RestoreFailure("recovery_coverage_path_and_hash_required")
        if args.release_version in CURRENT_RESTORE_VERSIONS and args.environment != "staging":
            raise RestoreFailure("current_restore_requires_staging_environment")
        if args.environment == "staging":
            if any(environment.get(name) for name in (
                "DOCKER_HOST", "DOCKER_CONTEXT", "PGSERVICE", "PGSERVICEFILE",
                "PGHOSTADDR", "PGOPTIONS",
            )):
                raise RestoreFailure("staging_alternate_routing_forbidden")
            if args.staging_manifest is None or args.no_owner or args.no_acl:
                raise RestoreFailure("staging_manifest_and_owner_acl_preservation_required")
            staging = validate_staging_binding(
                args.staging_manifest, dump_sha256=args.expected_sha256, image=args.image,
                database=args.database, commit=args.expected_commit, tree=args.expected_tree,
                source_archive_sha256=args.expected_source_archive_sha256,
                release_version=args.release_version,
            )
            product_preflight = validate_verifier(
                args.verify_command, python=sys.executable, root=ROOT, database=args.database,
                commit=args.expected_commit, tree=args.expected_tree,
                archive=args.expected_source_archive_sha256,
                output=args.application_restore_evidence_out,
                release_version=args.release_version,
                canonical_snapshot_sha256=args.expected_canonical_snapshot_sha256,
            )
            if product_preflight is not None:
                staging["product_preflight"] = product_preflight
        elif args.staging_manifest is not None:
            raise RestoreFailure("staging_manifest_requires_staging_environment")
        manifest, dump_path, application_restore_evidence_out = _validated_request(
            dump=args.dump,
            expected_sha256=args.expected_sha256,
            image=args.image,
            database=args.database,
            run_id=run_id,
            apply=args.apply,
            no_owner=args.no_owner,
            no_acl=args.no_acl,
            schemas=args.schema,
            required_login_least_privilege_roles=(
                args.ensure_login_least_privilege_role
            ),
            required_nologin_owner_roles=args.ensure_nologin_owner_role,
            required_restore_schemas=args.ensure_restore_schema,
            verify_command=args.verify_command,
            application_restore_evidence_out=args.application_restore_evidence_out,
            expected_commit=args.expected_commit,
            expected_tree=args.expected_tree,
            expected_source_archive_sha256=args.expected_source_archive_sha256,
            expected_canonical_snapshot_sha256=(
                args.expected_canonical_snapshot_sha256
            ),
            expected_active_source_count=args.expected_active_source_count,
            release_version=args.release_version,
            required_extensions=args.require_extension,
            required_settings=args.require_setting,
        )
        if staging is not None:
            manifest["staging_binding"] = staging
            if "product_preflight" in staging:
                manifest["binding"].update(staging["product_preflight"]["business_identity"])
            manifest["environment"] = "staging"
        manifest["resource_budget"] = {
            "memory_mib": args.memory_mib,
            "cpus": args.cpus,
            "pids_limit": 256,
            "swap_bytes": 0,
            "log_max_size": "2m",
            "log_max_file": 1,
            "runtime_verified": False,
            "host_headroom_verified": False,
        }
        if args.recovery_coverage_manifest is not None:
            if staging is None:
                raise RestoreFailure("recovery_coverage_requires_staging_binding")
            try:
                oracle_path = Path(
                    args.verify_command[args.verify_command.index("--expected-manifest") + 1]
                )
                business_manifest_sha256 = _sha256_file(oracle_path)
            except (OSError, ValueError, IndexError) as exc:
                raise RestoreFailure("recovery_business_oracle_unreadable") from exc
            manifest["recovery_coverage"] = validate_recovery_coverage(
                args.recovery_coverage_manifest,
                expected_sha256=args.expected_recovery_coverage_sha256,
                source_fingerprint_sha256=staging["source_fingerprint_sha256"],
                dump_sha256=args.expected_sha256,
                canonical_snapshot_sha256=args.expected_canonical_snapshot_sha256,
                business_manifest_sha256=business_manifest_sha256,
            )
    except StagingBindingError as exc:
        fallback_manifest["error_code"] = str(exc)
        _write_manifest(output, fallback_manifest)
        output_stream.write(f"{output}\n")
        return 2
    except RestoreFailure as exc:
        fallback_manifest["error_code"] = exc.error_code
        _write_manifest(output, fallback_manifest)
        output_stream.write(f"{output}\n")
        return 2
    if (
        application_restore_evidence_out is not None
        and output.expanduser().resolve() == application_restore_evidence_out
    ):
        fallback_manifest["error_code"] = "application_restore_evidence_path_conflict"
        _write_manifest(output, fallback_manifest)
        output_stream.write(f"{output}\n")
        return 2
    if not args.apply:
        manifest["status"] = "planned"
        manifest["cleanup"]["status"] = "not_needed"
        _write_manifest(output, manifest)
        output_stream.write(f"{output}\n")
        return 0
    if args.environment == "staging":
        original_runner = command_runner

        def staging_runner(command: list[str], **kwargs: Any):
            if command[0] == "docker":
                command = ["docker", "--host", "unix:///var/run/docker.sock", *command[1:]]
            return original_runner(command, **kwargs)

        command_runner = staging_runner
    passed = _execute(
        manifest=manifest,
        manifest_path=output,
        dump_path=dump_path,
        image=args.image,
        database=args.database,
        no_owner=args.no_owner,
        no_acl=args.no_acl,
        schemas=manifest["restore"]["schemas"],
        required_login_least_privilege_roles=[
            entry["role"]
            for entry in manifest["restore"]["required_login_least_privilege_roles"]
        ],
        required_nologin_owner_roles=[
            entry["role"]
            for entry in manifest["restore"]["required_nologin_owner_roles"]
        ],
        required_restore_schemas=[
            entry["schema"] for entry in manifest["restore"]["required_restore_schemas"]
        ],
        verify_command=args.verify_command,
        application_restore_evidence_out=application_restore_evidence_out,
        timeout=args.timeout_seconds,
        runner=command_runner,
        secret_factory=make_secret,
        sleeper=wait,
        environ=environment,
    )
    _write_manifest(output, manifest)
    output_stream.write(f"{output}\n")
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())

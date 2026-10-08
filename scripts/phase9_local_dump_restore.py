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
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.staging_restore_binding import (  # noqa: E402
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
) -> subprocess.CompletedProcess[str]:
    argv = [str(part) for part in command]
    try:
        return runner(
            argv,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=None if env is None else dict(env),
        )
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
    if release_version not in {"2.2.2", "2.4.6"}:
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
    if expected_binding is not None and expected_binding["release_version"] == "2.4.6":
        binding = evidence.get("binding")
        checks = evidence.get("checks")
        target = evidence.get("target")
        outcomes = evidence.get("child_outcomes")
        if (not isinstance(binding, dict) or any(binding.get(key) != expected_binding[key]
                for key in ("release_version", "commit", "tree", "source_archive_sha256",
                            "canonical_snapshot_sha256"))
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
) -> str:
    with tempfile.TemporaryDirectory(prefix="costflow-restore-env-") as temp_dir:
        env_file = Path(temp_dir) / "postgres.env"
        env_file.write_text(
            (
                f"POSTGRES_USER={RESTORE_ROLE}\n"
                f"POSTGRES_DB={ADMIN_DATABASE}\n"
                f"POSTGRES_PASSWORD={password}\n"
                f"PGPASSWORD={password}\n"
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
            "--publish",
            "127.0.0.1::5432",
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
) -> None:
    completed = _run(
        runner, ["docker", "inspect", "--format", RESOURCE_FORMAT, container_id], timeout=timeout
    )
    memory_bytes = memory_mib * 1024**2
    expected = f"{memory_bytes}|{memory_bytes}|{cpus * 10**9}|256|json-file|2m|1"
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
) -> tuple[int, dict[str, Any]]:
    last_summary: dict[str, Any] = {}
    for attempt in range(1, READY_ATTEMPTS + 1):
        init_logs = _run(
            runner,
            ["docker", "logs", "--tail", "200", container_id],
            timeout=timeout,
        )
        combined_logs = (init_logs.stdout or "") + (init_logs.stderr or "")
        init_marker_index = combined_logs.rfind(POSTGRES_INIT_COMPLETE_MARKER)
        final_ready_index = combined_logs.lower().rfind(POSTGRES_FINAL_READY_MARKER)
        init_complete = init_logs.returncode == 0 and init_marker_index >= 0
        final_server_ready = init_complete and final_ready_index > init_marker_index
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
    if no_owner:
        command.append("--no-owner")
    if no_acl:
        command.append("--no-acl")
    for schema in schemas:
        command.extend(("--schema", schema))
    command.append("/restore/input.dump")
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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", type=Path, required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--release-version", choices=("2.2.2", "2.4.6"), default="2.2.2")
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
) -> int:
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
        if args.release_version == "2.4.6" and args.environment != "staging":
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
            validate_verifier(
                args.verify_command, python=sys.executable, root=ROOT, database=args.database,
                commit=args.expected_commit, tree=args.expected_tree,
                archive=args.expected_source_archive_sha256,
                output=args.application_restore_evidence_out,
                release_version=args.release_version,
            )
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

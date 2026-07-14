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
DEFAULT_EVIDENCE_DIR = ROOT / "full_gate_out" / "local-dump-restore"
CONTAINER_PREFIX = "costflow-restore-"
FORBIDDEN_CONTAINER_NAME = "costflow-222-server-pg"
CONTAINER_PORT = "5432/tcp"
READY_ATTEMPTS = 90
READY_POLL_SECONDS = 1.0
DEFAULT_TIMEOUT_SECONDS = 900
IDENTITY_FORMAT = (
    '{{.Id}}|{{.Name}}|{{.Image}}|'
    '{{index .Config.Labels "costflow.restore.run_id"}}|'
    '{{index .Config.Labels "costflow.restore.dump_sha256"}}'
)
IMAGE_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
IMMUTABLE_IMAGE_RE = re.compile(
    r"^(?P<repository>[a-z0-9][a-z0-9._:/-]*)@sha256:(?P<digest>[0-9a-f]{64})$"
)
RUN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{7,62}$")
DATABASE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{64}$")
METADATA_SQL = """
select json_build_object(
  'server_version', current_setting('server_version'),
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
  'extension_count', (select count(*) from pg_extension)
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
    verify_command: Sequence[str],
) -> tuple[dict[str, Any], Path]:
    image_match = IMMUTABLE_IMAGE_RE.fullmatch(image)
    if image_match is None:
        raise RestoreFailure("image_provenance_invalid")
    expected = str(expected_sha256 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise RestoreFailure("dump_sha256_invalid")
    if not DATABASE_RE.fullmatch(database):
        raise RestoreFailure("database_name_invalid")
    normalized_run_id = str(run_id or "").strip().lower()
    if RUN_ID_RE.fullmatch(normalized_run_id) is None:
        raise RestoreFailure("run_id_invalid")
    container_name = f"{CONTAINER_PREFIX}{normalized_run_id}"
    if container_name == FORBIDDEN_CONTAINER_NAME or len(container_name) > 128:
        raise RestoreFailure("container_name_invalid")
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
    command_digest = hashlib.sha256("\x00".join(command).encode("utf-8")).hexdigest()
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "apply" if apply else "plan",
        "status": "validating",
        "production_touched": False,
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
            "preserve_owner": not no_owner,
            "preserve_acl": not no_acl,
            "returncode": None,
            "stdout_bytes": 0,
            "stdout_sha256": hashlib.sha256(b"").hexdigest(),
            "stderr_bytes": 0,
            "stderr_sha256": hashlib.sha256(b"").hexdigest(),
        },
        "metadata": None,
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
        },
        "cleanup": {"status": "not_started", "returncode": None},
    }
    if actual != expected:
        raise RestoreFailure("dump_sha256_mismatch")
    return manifest, dump_path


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
) -> str:
    with tempfile.TemporaryDirectory(prefix="costflow-restore-env-") as temp_dir:
        env_file = Path(temp_dir) / "postgres.env"
        env_file.write_text(
            f"POSTGRES_PASSWORD={password}\nPGPASSWORD={password}\n",
            encoding="utf-8",
            newline="\n",
        )
        os.chmod(env_file, 0o600)
        command = [
            "docker",
            "run",
            "--detach",
            "--name",
            container_name,
            "--label",
            f"costflow.restore.run_id={run_id}",
            "--label",
            f"costflow.restore.dump_sha256={dump_sha256}",
            "--publish",
            "127.0.0.1::5432",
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
        completed = _run(
            runner,
            ["docker", "exec", container_id, "pg_isready", "-U", "postgres", "-d", database],
            timeout=timeout,
        )
        last_summary = _command_summary(completed)
        if completed.returncode == 0:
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
    timeout: int,
) -> subprocess.CompletedProcess[str]:
    command = [
        "docker",
        "exec",
        container_id,
        "pg_restore",
        "-U",
        "postgres",
        "-d",
        database,
        "--exit-on-error",
    ]
    if no_owner:
        command.append("--no-owner")
    if no_acl:
        command.append("--no-acl")
    command.append("/restore/input.dump")
    return _run(runner, command, timeout=timeout)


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
            "postgres",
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
    return metadata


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
                f"postgresql://postgres:{quote(password, safe='')}@127.0.0.1:{port}/{database}"
            ),
            "PGHOST": "127.0.0.1",
            "PGPORT": str(port),
            "PGUSER": "postgres",
            "PGPASSWORD": password,
            "PGDATABASE": database,
        }
    )
    return _run(runner, command, timeout=timeout, env=child_env)


def _execute(
    *,
    manifest: dict[str, Any],
    dump_path: Path,
    image: str,
    database: str,
    no_owner: bool,
    no_acl: bool,
    verify_command: Sequence[str],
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
        port = _loopback_port(runner=runner, container_id=container_id, timeout=timeout)
        manifest["container"].update({"host": "127.0.0.1", "port": port})
        attempts, readiness = _wait_ready(
            runner=runner,
            container_id=container_id,
            database=database,
            timeout=timeout,
            sleeper=sleeper,
        )
        manifest["container"].update(
            {"readiness_attempts": attempts, "readiness": readiness}
        )
        restored = _restore_dump(
            runner=runner,
            container_id=container_id,
            database=database,
            no_owner=no_owner,
            no_acl=no_acl,
            timeout=timeout,
        )
        manifest["restore"].update(_command_summary(restored))
        if restored.returncode != 0:
            raise RestoreFailure("restore_failed")
        manifest["metadata"] = _read_metadata(
            runner=runner,
            container_id=container_id,
            database=database,
            timeout=timeout,
        )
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
    except RestoreFailure as exc:
        failure = exc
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
    parser.add_argument("--database", default="postgres")
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--no-owner", action="store_true")
    parser.add_argument("--no-acl", action="store_true")
    parser.add_argument("--timeout-seconds", type=int, default=DEFAULT_TIMEOUT_SECONDS)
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
    environment = environ or os.environ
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
    if not 1 <= args.timeout_seconds <= 3600:
        fallback_manifest["error_code"] = "timeout_invalid"
        _write_manifest(output, fallback_manifest)
        output_stream.write(f"{output}\n")
        return 2
    try:
        manifest, dump_path = _validated_request(
            dump=args.dump,
            expected_sha256=args.expected_sha256,
            image=args.image,
            database=args.database,
            run_id=run_id,
            apply=args.apply,
            no_owner=args.no_owner,
            no_acl=args.no_acl,
            verify_command=args.verify_command,
        )
    except RestoreFailure as exc:
        fallback_manifest["error_code"] = exc.error_code
        _write_manifest(output, fallback_manifest)
        output_stream.write(f"{output}\n")
        return 2
    if not args.apply:
        manifest["status"] = "planned"
        manifest["cleanup"]["status"] = "not_needed"
        _write_manifest(output, manifest)
        output_stream.write(f"{output}\n")
        return 0
    passed = _execute(
        manifest=manifest,
        dump_path=dump_path,
        image=args.image,
        database=args.database,
        no_owner=args.no_owner,
        no_acl=args.no_acl,
        verify_command=args.verify_command,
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

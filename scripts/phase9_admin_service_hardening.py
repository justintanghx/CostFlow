"""Harden the Phase 9A admin_service deployment.

This script is intentionally narrow. It only makes the Phase 9A release-gate
admin-service controls explicit in production:

- FastAPI docs/OpenAPI disabled
- public account requests disabled
- prebuilt immutable admin image verified before any remote mutation
- production restart forced through Docker Compose ``--no-build``

It does not touch business data, Auth users, COS manifests, or promote state.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import secrets
import shlex
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from phase9_business_api_deploy import (  # noqa: E402
    _deployment_image_ids,
    _docker_cmd,
    _load_production_storage_gate,
    _read_remote_text,
    _require_service_image_bindings,
    _required_apply_value,
    _ssh,
    _upload_text,
    _upsert_env_lines,
)
from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env  # noqa: E402

DEFAULT_PLAN_DIR = ROOT / ".planning" / "2026-07-07-cloud-deploy-cutover"
DEFAULT_ARTIFACT_DIR = DEFAULT_PLAN_DIR / "artifacts"
REMOTE_ENV_FILE = ".env"
ADMIN_IMAGE_ENV_KEY = "PHASE9_ADMIN_SERVICE_IMAGE"
EXPECTED_ADMIN_IMAGE_ID_ENV_KEY = "PHASE9_EXPECTED_ADMIN_IMAGE_ID"
ADMIN_IMAGE_COMPOSE_LINE = (
    '    image: "${PHASE9_ADMIN_SERVICE_IMAGE:?PHASE9_ADMIN_SERVICE_IMAGE is required}"'
)
ADMIN_SERVICE_ENV_DEFAULTS = {
    "ADMIN_API_ENABLE_DOCS": "0",
    "ALLOW_PUBLIC_ACCOUNT_REQUESTS": "0",
}
_IMAGE_ID_PATTERN = re.compile(r"sha256:[0-9a-f]{64}", re.IGNORECASE)
_IMMUTABLE_IMAGE_REFERENCE_PATTERN = re.compile(
    r"(?:[^@\s]+@)?sha256:[0-9a-f]{64}",
    re.IGNORECASE,
)
ADMIN_COMPOSE_ENV_LINES = {
    "ADMIN_API_ENABLE_DOCS": '      ADMIN_API_ENABLE_DOCS: "${ADMIN_API_ENABLE_DOCS:-0}"',
    "ALLOW_PUBLIC_ACCOUNT_REQUESTS": (
        '      ALLOW_PUBLIC_ACCOUNT_REQUESTS: "${ALLOW_PUBLIC_ACCOUNT_REQUESTS:-0}"'
    ),
}
ADMIN_LOGGING_LINES = (
    "    logging:",
    '      driver: "json-file"',
    "      options:",
    '        max-size: "10m"',
    '        max-file: "3"',
)
ADMIN_TRANSACTION_SCHEMA = "costflow.admin_config_transaction.v2"


@dataclass(frozen=True)
class StepResult:
    name: str
    status: str
    detail: str


def _step(name: str, status: str, detail: str) -> StepResult:
    return StepResult(name=name, status=status, detail=detail)


def _remote_paths(values: dict[str, str]) -> dict[str, str]:
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    compose_file = (values.get("PHASE9_SERVER_COMPOSE_FILE") or "docker-compose.yml").strip()
    if not server_dir:
        raise RuntimeError("PHASE9_SERVER_SUPABASE_DIR is missing")
    return {
        "server_dir": server_dir,
        "env_path": f"{server_dir}/{REMOTE_ENV_FILE}",
        "compose_path": f"{server_dir}/{compose_file}",
        "compose_file": compose_file,
    }


def _clean_image_id(value: object, *, field: str) -> str:
    clean = str(value or "").strip().lower()
    if not _IMAGE_ID_PATTERN.fullmatch(clean):
        raise ValueError(f"{field} must be a full sha256 Docker image id")
    return clean


def _immutable_admin_image_reference(values: dict[str, str]) -> str:
    reference = str(values.get(ADMIN_IMAGE_ENV_KEY) or "").strip()
    if not reference:
        raise RuntimeError(f"prebuilt {ADMIN_IMAGE_ENV_KEY} is missing; refusing production deploy")
    if not _IMMUTABLE_IMAGE_REFERENCE_PATTERN.fullmatch(reference):
        raise RuntimeError(f"{ADMIN_IMAGE_ENV_KEY} must be an immutable sha256 image reference")
    return reference


def _expected_admin_image_id(cli_value: object, *, env_value: object) -> str:
    selected = str(cli_value or "").strip() or str(env_value or "").strip()
    if not selected:
        raise SystemExit("--expected-admin-image-id is required with --apply")
    return _clean_image_id(selected, field="expected admin image")


def _find_service_bounds(lines: list[str], service_name: str) -> tuple[int, int] | None:
    start = -1
    marker = f"  {service_name}:"
    for index, line in enumerate(lines):
        if line.rstrip() == marker:
            start = index
            break
    if start < 0:
        return None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if line.startswith("  ") and not line.startswith("    ") and line.strip().endswith(":"):
            end = index
            break
    return start, end


def _find_environment_bounds(lines: list[str], start: int, end: int) -> tuple[int, int] | None:
    env_start = -1
    for index in range(start + 1, end):
        if lines[index].rstrip() == "    environment:":
            env_start = index
            break
    if env_start < 0:
        return None
    env_end = end
    for index in range(env_start + 1, end):
        line = lines[index]
        if line.startswith("    ") and not line.startswith("      "):
            env_end = index
            break
    return env_start, env_end


def _replace_service_build_with_required_image(
    lines: list[str],
    start: int,
    end: int,
) -> list[str]:
    """Remove the service's build definition and bind its required image env."""

    updated = list(lines)
    index = start + 1
    while index < end:
        line = updated[index]
        if line.startswith("    build:") and not line.startswith("      "):
            delete_end = index + 1
            while delete_end < end:
                candidate = updated[delete_end]
                if candidate.strip() and len(candidate) - len(candidate.lstrip()) <= 4:
                    break
                delete_end += 1
            removed = delete_end - index
            del updated[index:delete_end]
            end -= removed
            continue
        index += 1

    image_indexes = [
        index
        for index in range(start + 1, end)
        if updated[index].startswith("    image:") and not updated[index].startswith("      ")
    ]
    if image_indexes:
        updated[image_indexes[0]] = ADMIN_IMAGE_COMPOSE_LINE
        for index in reversed(image_indexes[1:]):
            del updated[index]
    else:
        updated.insert(start + 1, ADMIN_IMAGE_COMPOSE_LINE)
    return updated


def _compose_admin_service_patched(text: str) -> str:
    lines = text.splitlines()
    bounds = _find_service_bounds(lines, "admin_service")
    if bounds is None:
        raise RuntimeError("admin_service service block not found in compose")
    service_start, service_end = bounds
    lines = _replace_service_build_with_required_image(lines, service_start, service_end)
    bounds = _find_service_bounds(lines, "admin_service")
    if bounds is None:  # pragma: no cover - the helper never removes the service marker.
        raise RuntimeError("admin_service service block lost while patching compose")
    service_start, service_end = bounds
    env_bounds = _find_environment_bounds(lines, service_start, service_end)
    if env_bounds is None:
        insert_at = service_start + 1
        lines[insert_at:insert_at] = ["    environment:", *ADMIN_COMPOSE_ENV_LINES.values()]
    else:
        env_start, env_end = env_bounds
        existing: dict[str, int] = {}
        for index in range(env_start + 1, env_end):
            stripped = lines[index].strip()
            key = stripped.split(":", 1)[0].split("=", 1)[0].strip("- ")
            if key:
                existing[key] = index
        insert_at = env_end
        for key, rendered in ADMIN_COMPOSE_ENV_LINES.items():
            if key in existing:
                lines[existing[key]] = rendered
            else:
                lines.insert(insert_at, rendered)
                insert_at += 1

    bounds = _find_service_bounds(lines, "admin_service")
    if bounds is None:  # pragma: no cover - the helper never removes the service marker.
        raise RuntimeError("admin_service service block lost while adding log rotation")
    service_start, service_end = bounds
    logging_start = next(
        (
            index
            for index in range(service_start + 1, service_end)
            if lines[index].rstrip() == "    logging:"
        ),
        None,
    )
    if logging_start is not None:
        logging_end = logging_start + 1
        while logging_end < service_end:
            candidate = lines[logging_end]
            if candidate.strip() and len(candidate) - len(candidate.lstrip()) <= 4:
                break
            logging_end += 1
        del lines[logging_start:logging_end]
    bounds = _find_service_bounds(lines, "admin_service")
    assert bounds is not None
    _, service_end = bounds
    lines[service_end:service_end] = list(ADMIN_LOGGING_LINES)
    output = "\n".join(lines)
    if text.endswith("\n") or not output.endswith("\n"):
        output += "\n"
    return output


def build_plan(values: dict[str, str]) -> dict[str, Any]:
    paths = _remote_paths(values)
    admin_image_reference = _immutable_admin_image_reference(values)
    env_text = _read_remote_text(values, paths["env_path"])
    compose_text = _read_remote_text(values, paths["compose_path"])
    env_new = _upsert_env_lines(
        env_text,
        {**ADMIN_SERVICE_ENV_DEFAULTS, ADMIN_IMAGE_ENV_KEY: admin_image_reference},
    )
    compose_new = _compose_admin_service_patched(compose_text)
    env_changed = env_new != env_text
    compose_changed = compose_new != compose_text
    return {
        **paths,
        "admin_image_reference": admin_image_reference,
        "env_changed": env_changed,
        "compose_changed": compose_changed,
        # Never include a unified .env diff: unchanged context lines can carry
        # DSNs, service-role keys, passwords, or provider credentials.
        "env_changed_keys": sorted({*ADMIN_SERVICE_ENV_DEFAULTS, ADMIN_IMAGE_ENV_KEY}),
        "compose_diff": "".join(
            difflib.unified_diff(
                compose_text.splitlines(keepends=True),
                compose_new.splitlines(keepends=True),
                fromfile=paths["compose_path"],
                tofile=paths["compose_path"],
            )
        ),
        "env_original_sha256": hashlib.sha256(env_text.encode("utf-8")).hexdigest(),
        "compose_original_sha256": hashlib.sha256(compose_text.encode("utf-8")).hexdigest(),
        "env_candidate_sha256": hashlib.sha256(env_new.encode("utf-8")).hexdigest(),
        "compose_candidate_sha256": hashlib.sha256(compose_new.encode("utf-8")).hexdigest(),
        "env_new": env_new,
        "compose_new": compose_new,
    }


def _read_single_remote_image_id(
    values: dict[str, str],
    command: str,
    *,
    label: str,
) -> str:
    completed = _ssh(values, command, timeout=120)
    if completed.returncode != 0:
        raise RuntimeError(f"{label} failed")
    rows = [row.strip().lower() for row in (completed.stdout or "").splitlines() if row.strip()]
    if len(rows) != 1:
        raise RuntimeError(f"{label} must return exactly one image id")
    return _clean_image_id(rows[0], field=label)


def _verify_prebuilt_admin_image(
    values: dict[str, str],
    *,
    image_reference: str,
    expected_image_id: str,
) -> str:
    """Read back the preloaded immutable image before the first mutation."""

    reference = _immutable_admin_image_reference({ADMIN_IMAGE_ENV_KEY: image_reference})
    expected = _clean_image_id(expected_image_id, field="expected admin image")
    inspect = _docker_cmd("image inspect --format '{{.Id}}' " + shlex.quote(reference))
    actual = _read_single_remote_image_id(
        values,
        f"set -eu; {inspect}",
        label="prebuilt admin image readback",
    )
    if actual != expected:
        raise RuntimeError("prebuilt admin image id does not match the approved image")
    return actual


def _verify_running_admin_image(
    values: dict[str, str],
    *,
    server_dir: str,
    compose_file: str,
    expected_image_id: str,
) -> str:
    compose_ps = _docker_cmd(f"compose -f {shlex.quote(compose_file)} ps -q admin_service")
    inspect = _docker_cmd("inspect --format '{{.Image}}' \"$container_id\"")
    command = (
        f"set -eu; cd {shlex.quote(server_dir)}; "
        f'container_id=$({compose_ps}); test -n "$container_id"; {inspect}'
    )
    actual = _read_single_remote_image_id(
        values,
        command,
        label="running admin container image readback",
    )
    expected = _clean_image_id(expected_image_id, field="expected admin image")
    if actual != expected:
        raise RuntimeError("running admin container does not use the approved image")
    return actual


def _capture_admin_runtime(
    values: dict[str, str],
    *,
    server_dir: str,
    compose_file: str,
    approved_image_ids: set[str],
) -> dict[str, Any]:
    approved = {
        _clean_image_id(value, field="approved admin runtime image") for value in approved_image_ids
    }
    if not approved:
        raise ValueError("approved admin runtime images are missing")
    compose = _docker_cmd(f"compose -f {shlex.quote(compose_file)} ps -q admin_service")
    inspect = _docker_cmd("inspect --type container --format '{{json .}}' $container_id")
    command = (
        f"cd {shlex.quote(server_dir)} && "
        f"container_id=$({compose}) && "
        'test -n "$container_id" && test "$(printf \'%s\\n\' "$container_id" | wc -l)" -eq 1 && '
        f"{inspect}"
    )
    completed = _ssh(values, command, timeout=120)
    if completed.returncode != 0:
        raise RuntimeError("cannot inspect the exact running admin container")
    try:
        payload = json.loads((completed.stdout or "").strip())
    except json.JSONDecodeError as exc:
        raise RuntimeError("admin runtime inspect readback is invalid") from exc
    config = payload.get("Config") if isinstance(payload, dict) else None
    labels = config.get("Labels") if isinstance(config, dict) else None
    state = payload.get("State") if isinstance(payload, dict) else None
    image_id = str(payload.get("Image") or "").strip().lower() if isinstance(payload, dict) else ""
    container_name = (
        str(payload.get("Name") or "").strip().removeprefix("/")
        if isinstance(payload, dict)
        else ""
    )
    project = (
        str(labels.get("com.docker.compose.project") or "").strip()
        if isinstance(labels, dict)
        else ""
    )
    working_dir = (
        str(labels.get("com.docker.compose.project.working_dir") or "").strip().rstrip("/")
        if isinstance(labels, dict)
        else ""
    )
    if (
        not isinstance(labels, dict)
        or labels.get("com.docker.compose.service") != "admin_service"
        or not isinstance(state, dict)
        or state.get("Running") is not True
        or image_id not in approved
        or not container_name
        or not project
        or working_dir != server_dir.rstrip("/")
    ):
        raise RuntimeError("admin runtime is not bound to an approved image and Compose identity")
    return {
        "container": container_name,
        "image_id": image_id,
        "running": True,
        "compose_service": "admin_service",
        "compose_project": project,
        "compose_working_dir": working_dir,
    }


def _probe_remote(values: dict[str, str], server_dir: str) -> dict[str, str]:
    remote = f"""
set -eu
cd {shlex.quote(server_dir)}
for path in /admin-api/docs /admin-api/openapi.json /admin-api/account-requests /admin-api/admin/users /business-api/version; do
  method=GET
  data=''
  if [ "$path" = "/admin-api/account-requests" ]; then
    method=POST
    data='-H Content-Type:application/json --data {{"username":"phase9-harden-check"}}'
  fi
  code=$(sh -c "curl -sk -m 15 -o /dev/null -w '%{{http_code}}' -X $method $data https://localhost:8443$path" || true)
  echo "$path=$code"
done
"""
    completed = _ssh(values, remote, timeout=80)
    if completed.returncode != 0:
        raise RuntimeError(
            (completed.stderr or completed.stdout or "").strip() or "remote probes failed"
        )
    result: dict[str, str] = {}
    for line in completed.stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            result[key.strip()] = value.strip()
    return result


def _validate_admin_storage_gate(
    path: Path | None,
    *,
    expected_current_image_ids: set[str],
    expected_rollback_image_ids: set[str],
    restore_trust_policy: Path | None,
    expected_cloud_authority_evidence_sha256: str,
    expected_gpg_recipient_fingerprint: str,
    expected_cloud_authority_signer_fingerprint: str,
    expected_alert_receipt_signer_fingerprint: str,
    expected_production_storage_evidence_sha256: str,
    expected_admin_image_id: str,
    now: datetime,
) -> dict[str, Any]:
    """Validate the shared production storage gate before any remote mutation."""

    normalized = _load_production_storage_gate(
        path,
        expected_current_image_ids=expected_current_image_ids,
        expected_rollback_image_ids=expected_rollback_image_ids,
        restore_trust_policy=restore_trust_policy,
        expected_cloud_authority_evidence_sha256=(expected_cloud_authority_evidence_sha256),
        expected_gpg_recipient_fingerprint=expected_gpg_recipient_fingerprint,
        expected_cloud_authority_signer_fingerprint=(expected_cloud_authority_signer_fingerprint),
        expected_alert_receipt_signer_fingerprint=(expected_alert_receipt_signer_fingerprint),
        expected_production_storage_evidence_sha256=(expected_production_storage_evidence_sha256),
        now=now,
    )
    approved = _clean_image_id(expected_admin_image_id, field="expected admin image")
    current = {
        _clean_image_id(value, field="production storage gate current image")
        for value in normalized.get("images", {}).get("current", [])
    }
    if approved not in current:
        raise ValueError("expected admin image is not in the approved current image set")
    _require_service_image_bindings(normalized, {"admin_service": approved})
    return normalized


def _candidate_paths(
    *,
    env_path: str,
    compose_path: str,
    timestamp: str,
) -> dict[str, str]:
    token = secrets.token_hex(12)
    suffix = f"phase9-admin-{timestamp}-{token}"
    return {
        "env_candidate": f"{env_path}.candidate-{suffix}",
        "compose_candidate": f"{compose_path}.candidate-{suffix}",
        "env_backup": f"{env_path}.bak-{suffix}",
        "compose_backup": f"{compose_path}.bak-{suffix}",
        "env_restore": f"{env_path}.restore-{suffix}",
        "compose_restore": f"{compose_path}.restore-{suffix}",
    }


_ADMIN_TRANSACTION_INSTALL_PY = r"""
import datetime as dt
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path


(
    schema,
    journal_raw,
    env_raw,
    compose_raw,
    env_candidate_raw,
    compose_candidate_raw,
    env_backup_raw,
    compose_backup_raw,
    env_original_sha256,
    compose_original_sha256,
    env_candidate_sha256,
    compose_candidate_sha256,
    prior_runtime_raw,
) = sys.argv[1:]
sha_pattern = re.compile(r"[a-f0-9]{64}\Z")
hashes = {
    "env_original": env_original_sha256,
    "compose_original": compose_original_sha256,
    "env_candidate": env_candidate_sha256,
    "compose_candidate": compose_candidate_sha256,
}
if any(not sha_pattern.fullmatch(value) for value in hashes.values()):
    raise SystemExit("transaction SHA-256 binding is invalid")
try:
    prior_runtime = json.loads(prior_runtime_raw)
except json.JSONDecodeError as exc:
    raise SystemExit("prior runtime binding is invalid") from exc
runtime_keys = {
    "container",
    "image_id",
    "running",
    "compose_service",
    "compose_project",
    "compose_working_dir",
}
if (
    not isinstance(prior_runtime, dict)
    or set(prior_runtime) != runtime_keys
    or not re.fullmatch(r"sha256:[a-f0-9]{64}", str(prior_runtime.get("image_id") or ""))
    or prior_runtime.get("running") is not True
    or prior_runtime.get("compose_service") != "admin_service"
    or not re.fullmatch(r"[A-Za-z0-9_.-]+", str(prior_runtime.get("container") or ""))
    or not re.fullmatch(r"[A-Za-z0-9_.-]+", str(prior_runtime.get("compose_project") or ""))
):
    raise SystemExit("prior runtime binding is incomplete")
paths = {
    "journal": Path(journal_raw),
    "env": Path(env_raw),
    "compose": Path(compose_raw),
    "env_candidate": Path(env_candidate_raw),
    "compose_candidate": Path(compose_candidate_raw),
    "env_backup": Path(env_backup_raw),
    "compose_backup": Path(compose_backup_raw),
}
parent = paths["env"].parent
if (
    paths["compose"].parent != parent
    or paths["journal"] != parent / ".costflow-admin-transaction.json"
    or paths["env_candidate"].parent != parent
    or paths["compose_candidate"].parent != parent
    or paths["env_backup"].parent != parent
    or paths["compose_backup"].parent != parent
    or not paths["env_candidate"].name.startswith(paths["env"].name + ".candidate-phase9-admin-")
    or not paths["compose_candidate"].name.startswith(paths["compose"].name + ".candidate-phase9-admin-")
    or not paths["env_backup"].name.startswith(paths["env"].name + ".bak-phase9-admin-")
    or not paths["compose_backup"].name.startswith(paths["compose"].name + ".bak-phase9-admin-")
):
    raise SystemExit("transaction paths are outside the exact server directory contract")
if str(prior_runtime["compose_working_dir"]).rstrip("/") != str(parent).rstrip("/"):
    raise SystemExit("prior runtime working directory differs from the transaction root")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def copy_exclusive(source: Path, target: Path) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(target, flags, 0o600)
    try:
        with source.open("rb") as reader, os.fdopen(descriptor, "wb") as writer:
            while chunk := reader.read(1024 * 1024):
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())
    except BaseException:
        try:
            target.unlink()
        except OSError:
            pass
        raise


for name in ("env", "compose", "env_candidate", "compose_candidate"):
    info = paths[name].lstat()
    if not stat.S_ISREG(info.st_mode) or paths[name].is_symlink():
        raise SystemExit(f"{name} must be a regular non-symlink file")
for name in ("journal", "env_backup", "compose_backup"):
    if paths[name].exists() or paths[name].is_symlink():
        raise SystemExit(f"{name} already exists")
if (
    digest(paths["env"]) != hashes["env_original"]
    or digest(paths["compose"]) != hashes["compose_original"]
    or digest(paths["env_candidate"]) != hashes["env_candidate"]
    or digest(paths["compose_candidate"]) != hashes["compose_candidate"]
):
    raise SystemExit("transaction input hash readback differs from approval")

copy_exclusive(paths["env"], paths["env_backup"])
copy_exclusive(paths["compose"], paths["compose_backup"])
journal = {
    "schema": schema,
    "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    "paths": {name: str(path) for name, path in paths.items() if name != "journal"},
    "hashes": hashes,
    "prior_runtime": prior_runtime,
    "state": "prepared",
}
rendered = (json.dumps(journal, separators=(",", ":"), sort_keys=True) + "\n").encode()
flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
descriptor = os.open(paths["journal"], flags, 0o600)
with os.fdopen(descriptor, "wb") as handle:
    handle.write(rendered)
    handle.flush()
    os.fsync(handle.fileno())
directory_fd = os.open(parent, os.O_RDONLY)
try:
    os.fsync(directory_fd)
    os.replace(paths["env_candidate"], paths["env"])
    os.fsync(directory_fd)
    os.replace(paths["compose_candidate"], paths["compose"])
    os.fsync(directory_fd)
finally:
    os.close(directory_fd)
if digest(paths["env"]) != hashes["env_candidate"] or digest(paths["compose"]) != hashes["compose_candidate"]:
    raise SystemExit("transaction target readback differs after replacement")
print("prepared")
""".strip()


_ADMIN_TRANSACTION_RECOVER_PY = r"""
import hashlib
import json
import os
import re
import stat
import sys
import uuid
from pathlib import Path


schema, journal_raw, env_raw, compose_raw = sys.argv[1:]
journal_path = Path(journal_raw)
env_path = Path(env_raw)
compose_path = Path(compose_raw)
parent = env_path.parent
state_tmp = parent / ".costflow-admin-transaction.state.tmp"
if not journal_path.exists():
    if state_tmp.exists() or state_tmp.is_symlink():
        raise SystemExit("orphaned transaction state file requires manual inspection")
    print(json.dumps({"status": "none"}, separators=(",", ":"), sort_keys=True))
    raise SystemExit(0)
info = journal_path.lstat()
if not stat.S_ISREG(info.st_mode) or journal_path.is_symlink() or stat.S_IMODE(info.st_mode) != 0o600:
    raise SystemExit("transaction journal is not a protected regular file")
try:
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
except (OSError, UnicodeError, json.JSONDecodeError) as exc:
    raise SystemExit("transaction journal is unreadable") from exc
if not isinstance(journal, dict) or journal.get("schema") != schema:
    raise SystemExit("transaction journal schema is invalid")
paths = journal.get("paths")
hashes = journal.get("hashes")
prior_runtime = journal.get("prior_runtime")
state = journal.get("state")
if not isinstance(paths, dict) or not isinstance(hashes, dict) or not isinstance(prior_runtime, dict):
    raise SystemExit("transaction journal contract is incomplete")
if Path(str(paths.get("env"))) != env_path or Path(str(paths.get("compose"))) != compose_path:
    raise SystemExit("transaction journal targets differ from the requested deployment")
env_backup = Path(str(paths.get("env_backup")))
compose_backup = Path(str(paths.get("compose_backup")))
env_candidate = Path(str(paths.get("env_candidate")))
compose_candidate = Path(str(paths.get("compose_candidate")))
if (
    compose_path.parent != parent
    or journal_path != parent / ".costflow-admin-transaction.json"
    or any(path.parent != parent for path in (env_backup, compose_backup, env_candidate, compose_candidate))
    or not env_backup.name.startswith(env_path.name + ".bak-phase9-admin-")
    or not compose_backup.name.startswith(compose_path.name + ".bak-phase9-admin-")
    or not env_candidate.name.startswith(env_path.name + ".candidate-phase9-admin-")
    or not compose_candidate.name.startswith(compose_path.name + ".candidate-phase9-admin-")
):
    raise SystemExit("transaction journal contains an unsafe path")
sha_pattern = re.compile(r"[a-f0-9]{64}\Z")
required_hashes = {
    "env_original",
    "compose_original",
    "env_candidate",
    "compose_candidate",
}
if set(hashes) != required_hashes or any(
    not sha_pattern.fullmatch(str(hashes.get(key) or "")) for key in required_hashes
):
    raise SystemExit("transaction hashes are invalid")
runtime_keys = {
    "container",
    "image_id",
    "running",
    "compose_service",
    "compose_project",
    "compose_working_dir",
}
if (
    set(prior_runtime) != runtime_keys
    or not re.fullmatch(r"sha256:[a-f0-9]{64}", str(prior_runtime.get("image_id") or ""))
    or prior_runtime.get("running") is not True
    or prior_runtime.get("compose_service") != "admin_service"
    or not re.fullmatch(r"[A-Za-z0-9_.-]+", str(prior_runtime.get("container") or ""))
    or not re.fullmatch(r"[A-Za-z0-9_.-]+", str(prior_runtime.get("compose_project") or ""))
    or str(prior_runtime.get("compose_working_dir") or "").rstrip("/")
    != str(parent).rstrip("/")
):
    raise SystemExit("transaction prior runtime identity is invalid")
if state not in {"prepared", "candidate_verified", "original_verified"}:
    raise SystemExit("transaction state is invalid")
if state_tmp.exists() or state_tmp.is_symlink():
    state_info = state_tmp.lstat()
    if not stat.S_ISREG(state_info.st_mode) or state_tmp.is_symlink():
        raise SystemExit("transaction state temporary is unsafe")
    state_tmp.unlink()


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def regular(path: Path, expected: str, label: str) -> None:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or path.is_symlink() or digest(path) != expected:
        raise SystemExit(f"{label} hash readback failed")


def restore(source: Path, target: Path, expected: str) -> None:
    regular(source, expected, "transaction backup")
    temporary = parent / f".{target.name}.recover-{uuid.uuid4().hex}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(temporary, flags, 0o600)
    try:
        with source.open("rb") as reader, os.fdopen(descriptor, "wb") as writer:
            while chunk := reader.read(1024 * 1024):
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(temporary, target)
    except BaseException:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise


if state in {"candidate_verified", "original_verified"}:
    target = "candidate" if state == "candidate_verified" else "original"
    regular(env_path, str(hashes[f"env_{target}"]), "transaction env target")
    regular(compose_path, str(hashes[f"compose_{target}"]), "transaction compose target")
    print(
        json.dumps(
            {"status": f"finalize_{target}"},
            separators=(",", ":"),
            sort_keys=True,
        )
    )
    raise SystemExit(0)

directory_fd = os.open(parent, os.O_RDONLY)
try:
    restore(env_backup, env_path, str(hashes["env_original"]))
    os.fsync(directory_fd)
    restore(compose_backup, compose_path, str(hashes["compose_original"]))
    os.fsync(directory_fd)
    if (
        digest(env_path) != hashes["env_original"]
        or digest(compose_path) != hashes["compose_original"]
    ):
        raise SystemExit("restored transaction target hash readback failed")
    for candidate, expected in (
        (env_candidate, str(hashes["env_candidate"])),
        (compose_candidate, str(hashes["compose_candidate"])),
    ):
        if candidate.exists() and not candidate.is_symlink():
            regular(candidate, expected, "transaction candidate")
            candidate.unlink()
    os.fsync(directory_fd)
finally:
    os.close(directory_fd)
print(
    json.dumps(
        {"status": "files_restored", "prior_runtime": prior_runtime},
        separators=(",", ":"),
        sort_keys=True,
    )
)
""".strip()


_ADMIN_TRANSACTION_FINALIZE_PY = r"""
import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path


schema, journal_raw, env_raw, compose_raw, expected_target = sys.argv[1:]
journal_path = Path(journal_raw)
env_path = Path(env_raw)
compose_path = Path(compose_raw)
if expected_target not in {"candidate", "original"}:
    raise SystemExit("transaction final target is invalid")
try:
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
except (OSError, UnicodeError, json.JSONDecodeError) as exc:
    raise SystemExit("transaction journal is missing or unreadable") from exc
if not isinstance(journal, dict) or journal.get("schema") != schema:
    raise SystemExit("transaction journal schema is invalid")
paths = journal.get("paths")
hashes = journal.get("hashes")
if not isinstance(paths, dict) or not isinstance(hashes, dict):
    raise SystemExit("transaction journal contract is incomplete")
if Path(str(paths.get("env"))) != env_path or Path(str(paths.get("compose"))) != compose_path:
    raise SystemExit("transaction journal targets differ")
parent = env_path.parent
env_backup = Path(str(paths.get("env_backup")))
compose_backup = Path(str(paths.get("compose_backup")))
env_candidate = Path(str(paths.get("env_candidate")))
compose_candidate = Path(str(paths.get("compose_candidate")))
state_tmp = parent / ".costflow-admin-transaction.state.tmp"
if (
    compose_path.parent != parent
    or journal_path != parent / ".costflow-admin-transaction.json"
    or any(path.parent != parent for path in (env_backup, compose_backup, env_candidate, compose_candidate))
    or not env_backup.name.startswith(env_path.name + ".bak-phase9-admin-")
    or not compose_backup.name.startswith(compose_path.name + ".bak-phase9-admin-")
    or not env_candidate.name.startswith(env_path.name + ".candidate-phase9-admin-")
    or not compose_candidate.name.startswith(compose_path.name + ".candidate-phase9-admin-")
):
    raise SystemExit("transaction journal contains an unsafe path")
required_hashes = {
    "env_original",
    "compose_original",
    "env_candidate",
    "compose_candidate",
}
if set(hashes) != required_hashes or any(
    not re.fullmatch(r"[a-f0-9]{64}", str(hashes.get(key) or ""))
    for key in required_hashes
):
    raise SystemExit("transaction hashes are invalid")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def regular(path: Path, expected: str, label: str) -> None:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or path.is_symlink() or digest(path) != expected:
        raise SystemExit(f"{label} hash readback failed")


target_env_key = f"env_{expected_target}"
target_compose_key = f"compose_{expected_target}"
marker = f"{expected_target}_verified"
state = journal.get("state")
if state == "prepared":
    regular(env_path, str(hashes[target_env_key]), "transaction env target")
    regular(compose_path, str(hashes[target_compose_key]), "transaction compose target")
    regular(env_backup, str(hashes["env_original"]), "transaction env backup")
    regular(compose_backup, str(hashes["compose_original"]), "transaction compose backup")
    if state_tmp.exists() or state_tmp.is_symlink():
        raise SystemExit("transaction state temporary already exists")
    journal["state"] = marker
    rendered = (json.dumps(journal, separators=(",", ":"), sort_keys=True) + "\n").encode()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(state_tmp, flags, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(rendered)
        handle.flush()
        os.fsync(handle.fileno())
    directory_fd = os.open(parent, os.O_RDONLY)
    try:
        os.replace(state_tmp, journal_path)
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
elif state != marker:
    raise SystemExit("transaction final state differs from the requested target")

regular(env_path, str(hashes[target_env_key]), "transaction env target")
regular(compose_path, str(hashes[target_compose_key]), "transaction compose target")
directory_fd = os.open(parent, os.O_RDONLY)
try:
    for path, expected, label in (
        (env_backup, str(hashes["env_original"]), "transaction env backup"),
        (compose_backup, str(hashes["compose_original"]), "transaction compose backup"),
        (env_candidate, str(hashes["env_candidate"]), "transaction env candidate"),
        (compose_candidate, str(hashes["compose_candidate"]), "transaction compose candidate"),
    ):
        if path.exists() or path.is_symlink():
            regular(path, expected, label)
            path.unlink()
    os.fsync(directory_fd)
    journal_path.unlink()
    os.fsync(directory_fd)
finally:
    os.close(directory_fd)
print(f"finalized:{expected_target}")
""".strip()


def _admin_transaction_journal(server_dir: str) -> str:
    return f"{server_dir.rstrip('/')}/.costflow-admin-transaction.json"


def _recover_interrupted_admin_transaction(
    values: dict[str, str],
    *,
    server_dir: str,
    env_path: str,
    compose_path: str,
    compose_file: str,
    expected_prior_runtime: dict[str, Any] | None = None,
) -> str:
    arguments = (
        ADMIN_TRANSACTION_SCHEMA,
        _admin_transaction_journal(server_dir),
        env_path,
        compose_path,
    )
    command = (
        "python3 - "
        + " ".join(shlex.quote(value) for value in arguments)
        + " <<'PY'\n"
        + _ADMIN_TRANSACTION_RECOVER_PY
        + "\nPY"
    )
    completed = _ssh(values, command, timeout=120)
    if completed.returncode != 0:
        raise RuntimeError("cannot recover the persistent admin configuration transaction")
    try:
        result = json.loads((completed.stdout or "").strip())
    except json.JSONDecodeError as exc:
        raise RuntimeError("admin transaction recovery readback is invalid") from exc
    if not isinstance(result, dict):
        raise RuntimeError("admin transaction recovery readback is invalid")
    status = result.get("status")
    if status == "none":
        return "none"
    if status == "finalize_candidate":
        _finalize_admin_transaction(
            values,
            server_dir=server_dir,
            env_path=env_path,
            compose_path=compose_path,
            expected_target="candidate",
        )
        return "committed"
    if status == "finalize_original":
        _finalize_admin_transaction(
            values,
            server_dir=server_dir,
            env_path=env_path,
            compose_path=compose_path,
            expected_target="original",
        )
        return "restored"
    prior_runtime = result.get("prior_runtime")
    if status != "files_restored" or not isinstance(prior_runtime, dict):
        raise RuntimeError("admin transaction recovery readback is invalid")
    if expected_prior_runtime is not None and prior_runtime != expected_prior_runtime:
        raise RuntimeError("transaction journal prior runtime differs from the active rollback")
    _restore_prior_admin_runtime(
        values,
        server_dir=server_dir,
        compose_file=compose_file,
        prior_runtime=prior_runtime,
    )
    _finalize_admin_transaction(
        values,
        server_dir=server_dir,
        env_path=env_path,
        compose_path=compose_path,
        expected_target="original",
    )
    return "restored"


def _cleanup_remote_candidates(values: dict[str, str], paths: dict[str, str]) -> None:
    candidates = [paths["env_candidate"], paths["compose_candidate"]]
    command = "set -eu; rm -f -- " + " ".join(shlex.quote(path) for path in candidates)
    completed = _ssh(values, command, timeout=120)
    if completed.returncode != 0:
        raise RuntimeError("cannot remove exact task-owned remote candidate files")


def _stage_and_validate_candidates(
    values: dict[str, str],
    plan: dict[str, Any],
    paths: dict[str, str],
) -> None:
    env_candidate = paths["env_candidate"]
    compose_candidate = paths["compose_candidate"]
    absent = _ssh(
        values,
        "set -eu; "
        f"test ! -e {shlex.quote(env_candidate)}; "
        f"test ! -e {shlex.quote(compose_candidate)}",
        timeout=120,
    )
    if absent.returncode != 0:
        raise RuntimeError("unique remote candidate path already exists")

    staged = False
    try:
        staged = True
        _upload_text(values, str(plan["env_new"]), env_candidate)
        _upload_text(values, str(plan["compose_new"]), compose_candidate)
        compose = _docker_cmd(
            "compose "
            f"--env-file {shlex.quote(env_candidate)} "
            f"-f {shlex.quote(compose_candidate)} config --services"
        )
        completed = _ssh(values, f"set -eu; {compose}", timeout=120)
        services = {line.strip() for line in (completed.stdout or "").splitlines() if line.strip()}
        if completed.returncode != 0 or "admin_service" not in services:
            raise RuntimeError(
                (completed.stderr or completed.stdout or "").strip()
                or "candidate compose verification failed"
            )
        rendered = _docker_cmd(
            "compose "
            f"--env-file {shlex.quote(env_candidate)} "
            f"-f {shlex.quote(compose_candidate)} config --format json"
        )
        rendered_result = _ssh(values, f"set -eu; {rendered}", timeout=120)
        try:
            rendered_config = json.loads((rendered_result.stdout or "").strip())
            configured_image = rendered_config["services"]["admin_service"]["image"]
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise RuntimeError("candidate admin image binding readback is invalid") from exc
        if rendered_result.returncode != 0 or configured_image != str(
            plan["admin_image_reference"]
        ):
            raise RuntimeError("candidate admin service does not resolve to the approved image")
    except Exception:
        if staged:
            _cleanup_remote_candidates(values, paths)
        raise


def _install_candidates_atomically(
    values: dict[str, str],
    *,
    env_path: str,
    compose_path: str,
    paths: dict[str, str],
    env_original_sha256: str,
    compose_original_sha256: str,
    env_candidate_sha256: str,
    compose_candidate_sha256: str,
    prior_runtime: dict[str, Any],
) -> None:
    expected_hashes = {
        "env_original": str(env_original_sha256).strip().lower(),
        "compose_original": str(compose_original_sha256).strip().lower(),
        "env_candidate": str(env_candidate_sha256).strip().lower(),
        "compose_candidate": str(compose_candidate_sha256).strip().lower(),
    }
    if any(not re.fullmatch(r"[0-9a-f]{64}", value) for value in expected_hashes.values()):
        raise ValueError("admin candidate transaction requires full SHA-256 bindings")
    server_dir = str(Path(env_path).parent).replace("\\", "/")
    arguments = (
        ADMIN_TRANSACTION_SCHEMA,
        _admin_transaction_journal(server_dir),
        env_path,
        compose_path,
        paths["env_candidate"],
        paths["compose_candidate"],
        paths["env_backup"],
        paths["compose_backup"],
        expected_hashes["env_original"],
        expected_hashes["compose_original"],
        expected_hashes["env_candidate"],
        expected_hashes["compose_candidate"],
        json.dumps(prior_runtime, separators=(",", ":"), sort_keys=True),
    )
    command = (
        "python3 - "
        + " ".join(shlex.quote(value) for value in arguments)
        + " <<'PY'\n"
        + _ADMIN_TRANSACTION_INSTALL_PY
        + "\nPY"
    )
    completed = _ssh(values, command, timeout=120)
    if completed.returncode != 0 or (completed.stdout or "").strip() != "prepared":
        try:
            recovery = _recover_interrupted_admin_transaction(
                values,
                server_dir=server_dir,
                env_path=env_path,
                compose_path=compose_path,
                compose_file=compose_path.rsplit("/", 1)[-1],
                expected_prior_runtime=prior_runtime,
            )
        except Exception as recovery_exc:
            raise RuntimeError(
                "persistent candidate transaction failed and recovery is incomplete"
            ) from recovery_exc
        if recovery == "restored":
            raise RuntimeError(
                "persistent candidate transaction failed; original files and runtime were restored"
            )
        if recovery == "committed":
            raise RuntimeError(
                "persistent candidate transaction reached a committed state; cleanup completed but "
                "the deployment requires operator review"
            )
        _cleanup_remote_candidates(values, paths)
        raise RuntimeError(
            "persistent candidate transaction failed before journal creation; originals were unchanged"
        )


def _finalize_admin_transaction(
    values: dict[str, str],
    *,
    server_dir: str,
    env_path: str,
    compose_path: str,
    expected_target: str = "candidate",
) -> None:
    arguments = (
        ADMIN_TRANSACTION_SCHEMA,
        _admin_transaction_journal(server_dir),
        env_path,
        compose_path,
        expected_target,
    )
    command = (
        "python3 - "
        + " ".join(shlex.quote(value) for value in arguments)
        + " <<'PY'\n"
        + _ADMIN_TRANSACTION_FINALIZE_PY
        + "\nPY"
    )
    completed = _ssh(values, command, timeout=120)
    if completed.returncode != 0 or (completed.stdout or "").strip() != (
        f"finalized:{expected_target}"
    ):
        raise RuntimeError("cannot finalize the persistent admin configuration transaction")


def _restore_prior_admin_runtime(
    values: dict[str, str],
    *,
    server_dir: str,
    compose_file: str,
    prior_runtime: dict[str, Any],
) -> dict[str, Any]:
    prior_image_id = _clean_image_id(
        prior_runtime.get("image_id"), field="prior admin runtime image"
    )
    overlay_path = f"{server_dir.rstrip('/')}/.costflow-admin-rollback-{secrets.token_hex(12)}.yml"
    overlay = f'services:\n  admin_service:\n    image: "{prior_image_id}"\n'
    _upload_text(values, overlay, overlay_path)
    try:
        compose_check = _docker_cmd(
            "compose "
            f"-f {shlex.quote(compose_file)} -f {shlex.quote(overlay_path)} "
            "config --services"
        )
        restart = _docker_cmd(
            "compose "
            f"-f {shlex.quote(compose_file)} -f {shlex.quote(overlay_path)} "
            "up -d --no-deps --no-build --pull never --force-recreate admin_service"
        )
        completed = _ssh(
            values,
            f"cd {shlex.quote(server_dir)} && {compose_check} >/dev/null && {restart}",
            timeout=240,
        )
        if completed.returncode != 0:
            raise RuntimeError("automatic prior-image restart failed")
        restored_runtime = _capture_admin_runtime(
            values,
            server_dir=server_dir,
            compose_file=compose_file,
            approved_image_ids={prior_image_id},
        )
        for key in (
            "container",
            "image_id",
            "running",
            "compose_service",
            "compose_project",
            "compose_working_dir",
        ):
            if restored_runtime.get(key) != prior_runtime.get(key):
                raise RuntimeError("restored admin runtime differs from the exact prior identity")
        return restored_runtime
    finally:
        cleanup = _ssh(
            values,
            f"set -eu; rm -f -- {shlex.quote(overlay_path)}",
            timeout=120,
        )
        if cleanup.returncode != 0:
            raise RuntimeError("cannot remove the exact task-owned admin rollback overlay")


def _restore_remote_files(
    values: dict[str, str],
    *,
    server_dir: str,
    compose_file: str,
    env_path: str,
    compose_path: str,
    prior_runtime: dict[str, Any],
) -> dict[str, Any]:
    outcome = _recover_interrupted_admin_transaction(
        values,
        server_dir=server_dir,
        env_path=env_path,
        compose_path=compose_path,
        compose_file=compose_file,
        expected_prior_runtime=prior_runtime,
    )
    if outcome != "restored":
        raise RuntimeError("persistent admin transaction did not restore the exact prior runtime")
    return dict(prior_runtime)


def apply_plan(
    values: dict[str, str],
    plan: dict[str, Any],
    *,
    expected_admin_image_id: str,
    production_storage_gate: dict[str, Any],
) -> list[StepResult]:
    steps: list[StepResult] = []
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    env_path = str(plan["env_path"])
    compose_path = str(plan["compose_path"])
    server_dir = str(plan["server_dir"])
    compose_file = str(plan["compose_file"])

    approved_current = set(production_storage_gate.get("images", {}).get("current", []))
    approved_rollback = set(production_storage_gate.get("images", {}).get("rollback", []))
    expected_image_id = _clean_image_id(expected_admin_image_id, field="expected admin image")
    if expected_image_id not in approved_current:
        raise ValueError("expected admin image is not in the validated current image set")
    steps.append(
        _step(
            "verify:production-storage-gate",
            "pass",
            "disk, dual-cloud freshness, restore and current/rollback images are ready",
        )
    )
    recovery = _recover_interrupted_admin_transaction(
        values,
        server_dir=server_dir,
        env_path=env_path,
        compose_path=compose_path,
        compose_file=compose_file,
    )
    if recovery != "none":
        raise RuntimeError(
            f"resolved an interrupted admin transaction ({recovery}); rebuild the plan before applying"
        )

    prior_runtime = _capture_admin_runtime(
        values,
        server_dir=server_dir,
        compose_file=compose_file,
        approved_image_ids=approved_current | approved_rollback,
    )
    steps.append(
        _step(
            "verify:prior-runtime",
            "pass",
            f"prior admin runtime is bound to {prior_runtime['image_id']}",
        )
    )

    approved_image_id = _verify_prebuilt_admin_image(
        values,
        image_reference=str(plan["admin_image_reference"]),
        expected_image_id=expected_admin_image_id,
    )
    steps.append(
        _step(
            "verify:image:preloaded",
            "pass",
            f"immutable preloaded admin image matches {approved_image_id}",
        )
    )

    paths = _candidate_paths(env_path=env_path, compose_path=compose_path, timestamp=timestamp)
    _stage_and_validate_candidates(values, plan, paths)
    steps.append(
        _step("verify:compose:candidate", "pass", "isolated candidate compose config succeeded")
    )
    _install_candidates_atomically(
        values,
        env_path=env_path,
        compose_path=compose_path,
        paths=paths,
        env_original_sha256=str(plan["env_original_sha256"]),
        compose_original_sha256=str(plan["compose_original_sha256"]),
        env_candidate_sha256=str(plan["env_candidate_sha256"]),
        compose_candidate_sha256=str(plan["compose_candidate_sha256"]),
        prior_runtime=prior_runtime,
    )
    steps.append(
        _step(
            "patch:atomic",
            "pass",
            "validated env and compose candidates atomically replaced the originals",
        )
    )

    try:
        restart = _ssh(
            values,
            f"cd {shlex.quote(server_dir)} && "
            f"{_docker_cmd(f'compose -f {shlex.quote(compose_file)} up -d --no-deps --no-build --pull never --force-recreate admin_service')}",
            timeout=240,
        )
        if restart.returncode != 0:
            raise RuntimeError(
                (restart.stderr or restart.stdout or "").strip() or "admin_service restart failed"
            )
        steps.append(
            _step("restart:admin_service", "pass", "prebuilt admin_service image restarted")
        )
        _capture_admin_runtime(
            values,
            server_dir=server_dir,
            compose_file=compose_file,
            approved_image_ids={approved_image_id},
        )
        steps.append(
            _step(
                "verify:runtime-identity",
                "pass",
                "running admin image, Compose service, project and working directory are exact",
            )
        )

        running_image_id = _verify_running_admin_image(
            values,
            server_dir=server_dir,
            compose_file=compose_file,
            expected_image_id=approved_image_id,
        )
        steps.append(
            _step(
                "verify:image:running",
                "pass",
                f"running admin container uses {running_image_id}",
            )
        )

        probes = _probe_remote(values, server_dir)
        expected = {
            "/admin-api/docs": "404",
            "/admin-api/openapi.json": "404",
            "/admin-api/account-requests": "404",
            "/admin-api/admin/users": "401",
            "/business-api/version": "426",
        }
        mismatches = [
            f"{path}={probes.get(path)} expected {code}"
            for path, code in expected.items()
            if probes.get(path) != code
        ]
        if mismatches:
            raise RuntimeError("post-hardening probes failed: " + "; ".join(mismatches))
        steps.append(
            _step(
                "verify:http",
                "pass",
                "admin docs/account-requests closed and version gate intact",
            )
        )
        _finalize_admin_transaction(
            values,
            server_dir=server_dir,
            env_path=env_path,
            compose_path=compose_path,
        )
        steps.append(
            _step(
                "finalize:configuration-transaction",
                "pass",
                "candidate and rollback hashes were read back before journal finalization",
            )
        )
    except Exception as exc:
        try:
            _restore_remote_files(
                values,
                server_dir=server_dir,
                compose_file=compose_file,
                env_path=env_path,
                compose_path=compose_path,
                prior_runtime=prior_runtime,
            )
        except Exception as restore_exc:
            raise RuntimeError(f"{exc}; additionally, {restore_exc}") from restore_exc
        raise RuntimeError(
            f"{exc}; original env, compose and exact prior admin image runtime were restored"
        ) from exc
    return steps


def _report(
    mode: str,
    steps: list[StepResult],
    plan: dict[str, Any] | None,
    *,
    storage_gate: dict[str, Any] | None = None,
    error: str = "",
) -> dict[str, Any]:
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": mode,
        "ready": not error and all(step.status in {"pass", "skip"} for step in steps),
        "error": error,
        "steps": [asdict(step) for step in steps],
        "production_storage_gate": (
            {
                key: storage_gate[key]
                for key in (
                    "path",
                    "size",
                    "sha256",
                    "restore_trust_policy_path",
                    "restore_trust_policy_size",
                    "restore_trust_policy_sha256",
                )
                if key in storage_gate
            }
            if storage_gate is not None
            else None
        ),
        "plan": {
            key: value
            for key, value in (plan or {}).items()
            if key not in {"env_new", "compose_new"}
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=DEFAULT_ENV_PATH)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--expected-admin-image-id", default="")
    parser.add_argument("--production-storage-evidence", type=Path, default=None)
    parser.add_argument("--restore-trust-policy", type=Path, default=None)
    parser.add_argument("--expected-cloud-authority-evidence-sha256", default="")
    parser.add_argument("--expected-gpg-recipient-fingerprint", default="")
    parser.add_argument("--expected-cloud-authority-signer-fingerprint", default="")
    parser.add_argument("--expected-alert-receipt-signer-fingerprint", default="")
    parser.add_argument("--expected-production-storage-evidence-sha256", default="")
    parser.add_argument("--expected-current-image-id", action="append", default=[])
    parser.add_argument("--expected-rollback-image-id", action="append", default=[])
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args(argv)

    values = _parse_env(args.path)
    steps: list[StepResult] = []
    plan: dict[str, Any] | None = None
    storage_gate: dict[str, Any] | None = None
    error = ""
    try:
        expected_admin_image_id = ""
        if args.apply:
            expected_admin_image_id = _expected_admin_image_id(
                args.expected_admin_image_id,
                env_value=values.get(EXPECTED_ADMIN_IMAGE_ID_ENV_KEY, ""),
            )
            current_image_ids = _deployment_image_ids(
                args.expected_current_image_id,
                env_value=values.get("PHASE9_EXPECTED_CURRENT_IMAGE_IDS", ""),
                option="--expected-current-image-id",
            )
            rollback_image_ids = _deployment_image_ids(
                args.expected_rollback_image_id,
                env_value=values.get("PHASE9_EXPECTED_ROLLBACK_IMAGE_IDS", ""),
                option="--expected-rollback-image-id",
            )
            restore_trust_policy = args.restore_trust_policy or (
                Path(values["PHASE9_RESTORE_TRUST_POLICY"])
                if values.get("PHASE9_RESTORE_TRUST_POLICY")
                else None
            )
            if restore_trust_policy is None:
                raise SystemExit("--restore-trust-policy is required with --apply")
            expected_cloud_authority_evidence_sha256 = _required_apply_value(
                args.expected_cloud_authority_evidence_sha256
                or values.get("PHASE9_EXPECTED_CLOUD_AUTHORITY_EVIDENCE_SHA256", ""),
                option="--expected-cloud-authority-evidence-sha256",
            )
            expected_gpg_recipient_fingerprint = _required_apply_value(
                args.expected_gpg_recipient_fingerprint
                or values.get("PHASE9_EXPECTED_GPG_RECIPIENT_FINGERPRINT", ""),
                option="--expected-gpg-recipient-fingerprint",
            )
            expected_cloud_authority_signer_fingerprint = _required_apply_value(
                args.expected_cloud_authority_signer_fingerprint
                or values.get("PHASE9_EXPECTED_CLOUD_AUTHORITY_SIGNER_FINGERPRINT", ""),
                option="--expected-cloud-authority-signer-fingerprint",
            )
            expected_alert_receipt_signer_fingerprint = _required_apply_value(
                args.expected_alert_receipt_signer_fingerprint
                or values.get("PHASE9_EXPECTED_ALERT_RECEIPT_SIGNER_FINGERPRINT", ""),
                option="--expected-alert-receipt-signer-fingerprint",
            )
            expected_production_storage_evidence_sha256 = _required_apply_value(
                args.expected_production_storage_evidence_sha256
                or values.get("PHASE9_EXPECTED_PRODUCTION_STORAGE_EVIDENCE_SHA256", ""),
                option="--expected-production-storage-evidence-sha256",
            )
            storage_gate = _validate_admin_storage_gate(
                args.production_storage_evidence,
                expected_current_image_ids=current_image_ids,
                expected_rollback_image_ids=rollback_image_ids,
                restore_trust_policy=restore_trust_policy,
                expected_cloud_authority_evidence_sha256=(expected_cloud_authority_evidence_sha256),
                expected_gpg_recipient_fingerprint=expected_gpg_recipient_fingerprint,
                expected_cloud_authority_signer_fingerprint=(
                    expected_cloud_authority_signer_fingerprint
                ),
                expected_alert_receipt_signer_fingerprint=(
                    expected_alert_receipt_signer_fingerprint
                ),
                expected_production_storage_evidence_sha256=(
                    expected_production_storage_evidence_sha256
                ),
                expected_admin_image_id=expected_admin_image_id,
                now=datetime.now(UTC),
            )
            recovery_paths = _remote_paths(values)
            recovery = _recover_interrupted_admin_transaction(
                values,
                server_dir=recovery_paths["server_dir"],
                env_path=recovery_paths["env_path"],
                compose_path=recovery_paths["compose_path"],
                compose_file=recovery_paths["compose_file"],
            )
            if recovery != "none":
                steps.append(
                    _step(
                        "recover:configuration-transaction",
                        "pass",
                        f"an interrupted configuration/runtime transaction was {recovery} before replanning",
                    )
                )
        plan = build_plan(values)
        steps.extend(
            [
                _step("inspect:env", "pass", "read remote env file"),
                _step("inspect:compose", "pass", "read remote compose file"),
                _step(
                    "plan:changes",
                    "pass",
                    f"env_changed={plan['env_changed']} compose_changed={plan['compose_changed']}",
                ),
            ]
        )
        if args.apply:
            assert storage_gate is not None
            steps.extend(
                apply_plan(
                    values,
                    plan,
                    expected_admin_image_id=expected_admin_image_id,
                    production_storage_gate=storage_gate,
                )
            )
        else:
            steps.append(_step("apply", "skip", "dry-run only; no remote files were changed"))
    except Exception as exc:  # noqa: BLE001 - evidence should capture the operational blocker.
        error = str(exc)
    report = _report(
        "apply" if args.apply else "dry-run",
        steps,
        plan,
        storage_gate=storage_gate,
        error=error,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

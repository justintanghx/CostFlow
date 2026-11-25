"""Harden the Phase 9A admin_service deployment.

This script is intentionally narrow. It only makes the Phase 9A release-gate
admin-service controls explicit in production:

- FastAPI docs/OpenAPI disabled
- public account requests disabled

It does not touch business data, Auth users, COS manifests, or promote state.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import shlex
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from phase9_business_api_deploy import (  # noqa: E402
    _copy_remote_file,
    _docker_cmd,
    _read_remote_text,
    _ssh,
    _ssh_base,
    _upload_text,
    _upsert_env_lines,
)
from phase9_prepare_env import DEFAULT_ENV_PATH, _parse_env  # noqa: E402
from production_deploy_gate import (  # noqa: E402
    clean_image_ids,
    load_production_deploy_gate,
)
from sfh_admin_compose import preview_files as sfh_preview_files  # noqa: E402
from sfh_admin_compose import sfh_compose_preview as sfh_compose_preview  # noqa: E402
from sfh_admin_compose import sfh_compose_services as sfh_compose_services  # noqa: E402
from sfh_admin_compose import sfh_identity_verifier as sfh_identity_verifier  # noqa: E402

DEFAULT_PLAN_DIR = ROOT / ".planning" / "2026-07-07-cloud-deploy-cutover"
DEFAULT_ARTIFACT_DIR = DEFAULT_PLAN_DIR / "artifacts"
LOCAL_ADMIN_SERVICE_DIR = ROOT / "admin_service"
REMOTE_ENV_FILE = ".env"
ADMIN_SERVICE_ENV_DEFAULTS = {
    "ADMIN_API_ENABLE_DOCS": "0",
    "ALLOW_PUBLIC_ACCOUNT_REQUESTS": "0",
}
ADMIN_COMPOSE_ENV_LINES = {
    "ADMIN_API_ENABLE_DOCS": '      ADMIN_API_ENABLE_DOCS: "${ADMIN_API_ENABLE_DOCS:-0}"',
    "ALLOW_PUBLIC_ACCOUNT_REQUESTS": (
        '      ALLOW_PUBLIC_ACCOUNT_REQUESTS: "${ALLOW_PUBLIC_ACCOUNT_REQUESTS:-0}"'
    ),
}
ADMIN_IMAGE_ENV_KEY = "PHASE9_ADMIN_SERVICE_IMAGE"
ADMIN_IMAGE_COMPOSE_LINE = (
    '    image: "${PHASE9_ADMIN_SERVICE_IMAGE:?PHASE9_ADMIN_SERVICE_IMAGE is required}"'
)
ADMIN_LOGGING_LINES = (
    "    logging:",
    '      driver: "json-file"',
    "      options:",
    '        max-size: "10m"',
    '        max-file: "3"',
)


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


def _immutable_admin_image_reference(values: dict[str, str]) -> str:
    reference = (values.get(ADMIN_IMAGE_ENV_KEY) or "").strip()
    if not reference or not (
        re.fullmatch(r"sha256:[0-9a-f]{64}", reference)
        or re.fullmatch(r"[A-Za-z0-9._/-]+@sha256:[0-9a-f]{64}", reference)
    ):
        raise RuntimeError("PHASE9_ADMIN_SERVICE_IMAGE must be an immutable sha256 image reference")
    return reference


def _replace_service_build_with_required_image(lines: list[str], start: int, end: int) -> list[str]:
    updated = list(lines)
    build_start = next(
        (index for index in range(start + 1, end) if updated[index].startswith("    build:")),
        None,
    )
    if build_start is not None:
        build_end = build_start + 1
        while build_end < end:
            line = updated[build_end]
            if line.strip() and len(line) - len(line.lstrip()) <= 4:
                break
            build_end += 1
        del updated[build_start:build_end]
        end -= build_end - build_start
    image_indexes = [
        index for index in range(start + 1, end) if updated[index].startswith("    image:")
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
    assert bounds is not None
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
    assert bounds is not None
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


def _sync_admin_service_dir(values: dict[str, str]) -> None:
    server_dir = (values.get("PHASE9_SERVER_SUPABASE_DIR") or "").strip().rstrip("/")
    if not server_dir:
        raise RuntimeError("PHASE9_SERVER_SUPABASE_DIR is missing")
    tar_cmd = ["tar", "-C", str(ROOT), "-czf", "-", "admin_service"]
    ssh_cmd = [*_ssh_base(values), f"cd {shlex.quote(server_dir)} && tar -xzf -"]
    tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE)
    try:
        ssh_proc = subprocess.run(
            ssh_cmd,
            check=False,
            stdin=tar_proc.stdout,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
    finally:
        if tar_proc.stdout is not None:
            tar_proc.stdout.close()
        tar_proc.wait(timeout=60)
    if ssh_proc.returncode != 0:
        raise RuntimeError(
            (ssh_proc.stderr or ssh_proc.stdout or "").strip() or "cannot sync admin_service"
        )


def build_plan(values: dict[str, str]) -> dict[str, Any]:
    paths = _remote_paths(values)
    image_reference = _immutable_admin_image_reference(values)
    env_text = _read_remote_text(values, paths["env_path"])
    compose_text = _read_remote_text(values, paths["compose_path"])
    env_new = _upsert_env_lines(
        env_text,
        {**ADMIN_SERVICE_ENV_DEFAULTS, ADMIN_IMAGE_ENV_KEY: image_reference},
    )
    compose_new = _compose_admin_service_patched(compose_text)
    env_changed = env_new != env_text
    compose_changed = compose_new != compose_text
    return {
        **paths,
        "admin_image_reference": image_reference,
        "env_changed": env_changed,
        "compose_changed": compose_changed,
        "env_diff": "".join(
            difflib.unified_diff(
                env_text.splitlines(keepends=True),
                env_new.splitlines(keepends=True),
                fromfile=paths["env_path"],
                tofile=paths["env_path"],
            )
        ),
        "compose_diff": "".join(
            difflib.unified_diff(
                compose_text.splitlines(keepends=True),
                compose_new.splitlines(keepends=True),
                fromfile=paths["compose_path"],
                tofile=paths["compose_path"],
            )
        ),
        "env_new": env_new,
        "compose_new": compose_new,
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


def apply_plan(
    values: dict[str, str],
    plan: dict[str, Any],
    *,
    production_deploy_gate: Path,
    expected_production_deploy_gate_sha256: str,
    expected_backup_target_sha256: str,
    expected_current_image_ids: set[str],
    expected_rollback_image_ids: set[str],
    expected_admin_image_id: str,
    expected_admin_rollback_image_id: str,
    generated_at: datetime | None = None,
) -> list[StepResult]:
    steps: list[StepResult] = []
    created_at = generated_at or datetime.now(UTC)
    if created_at.tzinfo is None:
        raise ValueError("generated_at must include a timezone")
    created_at = created_at.astimezone(UTC)
    timestamp = created_at.strftime("%Y%m%dT%H%M%SZ")
    env_path = str(plan["env_path"])
    compose_path = str(plan["compose_path"])
    server_dir = str(plan["server_dir"])
    compose_file = str(plan["compose_file"])
    approved_admin_image = next(
        iter(clean_image_ids([expected_admin_image_id], field="expected admin image"))
    )
    approved_admin_rollback_image = next(
        iter(
            clean_image_ids(
                [expected_admin_rollback_image_id], field="expected admin rollback image"
            )
        )
    )
    gate = load_production_deploy_gate(
        production_deploy_gate,
        expected_sha256=expected_production_deploy_gate_sha256,
        expected_current_image_ids=expected_current_image_ids,
        expected_rollback_image_ids=expected_rollback_image_ids,
        required_service_images={"admin_service": approved_admin_image},
        required_rollback_service_images={
            "admin_service": approved_admin_rollback_image
        },
        expected_backup_target_sha256=expected_backup_target_sha256,
        now=created_at,
    )
    steps.append(
        _step(
            "verify:production-deploy-gate",
            "pass",
            "disk, backup freshness and exact current/rollback images are ready",
        )
    )
    image_reference = str(plan["admin_image_reference"])
    inspect_image = _ssh(
        values,
        _docker_cmd("image inspect --format '{{.Id}}' " + shlex.quote(image_reference)),
        timeout=120,
    )
    image_rows = [row.strip().lower() for row in inspect_image.stdout.splitlines() if row.strip()]
    if inspect_image.returncode != 0 or image_rows != [approved_admin_image]:
        raise RuntimeError("prebuilt admin image does not match the approved image")
    steps.append(
        _step(
            "verify:prebuilt-admin-image",
            "pass",
            "immutable image reference resolves to the approved current image",
        )
    )
    rollback_inspect = _ssh(
        values,
        _docker_cmd(
            "image inspect --format '{{.Id}}' "
            + shlex.quote(approved_admin_rollback_image)
        ),
        timeout=120,
    )
    rollback_rows = [
        row.strip().lower()
        for row in rollback_inspect.stdout.splitlines()
        if row.strip()
    ]
    if rollback_inspect.returncode != 0 or rollback_rows != [
        approved_admin_rollback_image
    ]:
        raise RuntimeError("prebuilt admin rollback image is unavailable")
    steps.append(
        _step(
            "verify:prebuilt-admin-rollback",
            "pass",
            "admin_service rollback is bound to an available approved image",
        )
    )

    env_backup = f"{env_path}.bak-phase9-admin-hardening-{timestamp}"
    compose_backup = f"{compose_path}.bak-phase9-admin-hardening-{timestamp}"
    changed = False
    try:
        if plan["env_changed"]:
            _copy_remote_file(values, env_path, env_backup)
            _upload_text(values, str(plan["env_new"]), env_path)
            changed = True
            steps.append(
                _step("patch:env", "pass", f"updated remote env with backup {env_backup}")
            )
        else:
            steps.append(
                _step("patch:env", "skip", "remote env already has Phase 9A admin flags")
            )

        if plan["compose_changed"]:
            _copy_remote_file(values, compose_path, compose_backup)
            _upload_text(values, str(plan["compose_new"]), compose_path)
            changed = True
            steps.append(
                _step(
                    "patch:compose",
                    "pass",
                    f"updated compose with backup {compose_backup}",
                )
            )
        else:
            steps.append(
                _step("patch:compose", "skip", "compose already has Phase 9A admin flags")
            )

        compose = f"compose -f {shlex.quote(compose_file)}"
        verify = _ssh(
            values,
            f"cd {shlex.quote(server_dir)} && {_docker_cmd(f'{compose} config --services')}",
            timeout=120,
        )
        if verify.returncode != 0:
            raise RuntimeError("compose verification failed")
        steps.append(
            _step("verify:compose", "pass", "docker compose config --services succeeded")
        )

        changed = True
        restart = _ssh(
            values,
            f"cd {shlex.quote(server_dir)} && "
            f"{_docker_cmd(f'{compose} up -d --no-deps --no-build --pull never admin_service')}",
            timeout=240,
        )
        if restart.returncode != 0:
            raise RuntimeError("admin_service restart failed")
        steps.append(
            _step("restart:admin_service", "pass", "prebuilt admin_service restarted")
        )

        runtime_command = (
            f"cd {shlex.quote(server_dir)} && "
            f"cid=$( {_docker_cmd(f'{compose} ps -q admin_service')} ); "
            'test -n "$cid" && '
            + _docker_cmd("inspect --format '{{json .}}' \"$cid\"")
        )
        runtime = _ssh(values, runtime_command, timeout=120)
        try:
            runtime_payload = json.loads(runtime.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError("admin_service runtime readback is invalid") from exc
        if not isinstance(runtime_payload, dict):
            raise RuntimeError("admin_service runtime readback is invalid")
        host_config = (
            runtime_payload.get("HostConfig")
        )
        log_config = host_config.get("LogConfig") if isinstance(host_config, dict) else {}
        options = log_config.get("Config") if isinstance(log_config, dict) else {}
        if (
            runtime.returncode != 0
            or runtime_payload.get("Image") != approved_admin_image
            or runtime_payload.get("State", {}).get("Running") is not True
            or log_config.get("Type") != "json-file"
            or options.get("max-size") != "10m"
            or str(options.get("max-file")) != "3"
        ):
            raise RuntimeError("admin_service runtime identity or log rotation is incorrect")
        steps.append(
            _step(
                "verify:runtime",
                "pass",
                "approved admin image is running with 10m x 3 log rotation",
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
    except Exception as exc:
        if not changed:
            raise
        rollback_errors: list[str] = []
        try:
            if plan["env_changed"]:
                _copy_remote_file(values, env_backup, env_path)
            if plan["compose_changed"]:
                _copy_remote_file(values, compose_backup, compose_path)
            overlay_path = f"{server_dir}/.costflow-admin-rollback-{timestamp}.yml"
            overlay = (
                "services:\n"
                "  admin_service:\n"
                f'    image: "{approved_admin_rollback_image}"\n'
                "    logging:\n"
                '      driver: "json-file"\n'
                "      options:\n"
                '        max-size: "10m"\n'
                '        max-file: "3"\n'
            )
            _upload_text(values, overlay, overlay_path)
            rollback_compose = (
                f"compose -f {shlex.quote(compose_file)} "
                f"-f {shlex.quote(overlay_path)}"
            )
            rollback = _ssh(
                values,
                f"cd {shlex.quote(server_dir)} && "
                f"{_docker_cmd(f'{rollback_compose} up -d --no-deps --no-build --pull never admin_service')} && "
                f"cid=$( {_docker_cmd(f'{rollback_compose} ps -q admin_service')} ) && "
                'test -n "$cid" && '
                f"test \"$( {_docker_cmd('inspect --format \'{{.Image}}\' \"$cid\"')} )\" = "
                f"{shlex.quote(approved_admin_rollback_image)}",
                timeout=240,
            )
            if rollback.returncode != 0:
                rollback_errors.append("rollback_restart_failed")
        except Exception:  # noqa: BLE001 - report recovery state without secrets
            rollback_errors.append("rollback_files_or_restart_failed")
        if rollback_errors:
            raise RuntimeError(
                "admin_service deployment failed and rollback was incomplete: "
                + ",".join(rollback_errors)
            ) from None
        raise RuntimeError(
            "admin_service deployment failed; prior files restored and approved rollback image started"
        ) from exc
    steps.append(
        _step(
            "evidence:production-deploy-gate",
            "pass",
            f"validated immutable gate {gate['sha256']}",
        )
    )
    return steps


def _report(
    mode: str, steps: list[StepResult], plan: dict[str, Any] | None, error: str = ""
) -> dict[str, Any]:
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": mode,
        "ready": not error and all(step.status in {"pass", "skip"} for step in steps),
        "error": error,
        "steps": [asdict(step) for step in steps],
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
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--production-deploy-gate", type=Path, default=None)
    parser.add_argument("--expected-production-deploy-gate-sha256", default="")
    parser.add_argument("--expected-backup-target-sha256", default="")
    parser.add_argument("--expected-current-image-id", action="append", default=[])
    parser.add_argument("--expected-rollback-image-id", action="append", default=[])
    parser.add_argument("--expected-admin-image-id", default="")
    parser.add_argument("--expected-admin-rollback-image-id", default="")
    parser.add_argument("--sfh-compose-bindings", type=Path)
    parser.add_argument("--sfh-compose-overlay", type=Path)
    args = parser.parse_args(argv)

    if args.sfh_compose_bindings or args.sfh_compose_overlay:
        if args.apply or not (args.sfh_compose_bindings and args.sfh_compose_overlay):
            parser.error("SFH preview requires both files and only permits readback")
        return sfh_preview_files(args.sfh_compose_bindings, args.sfh_compose_overlay)

    values = _parse_env(args.path)
    steps: list[StepResult] = []
    plan: dict[str, Any] | None = None
    error = ""
    try:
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
            expected_admin_image_id = next(
                iter(clean_image_ids([args.expected_admin_image_id], field="expected admin image"))
            )
            expected_admin_rollback_image_id = next(
                iter(
                    clean_image_ids(
                        [args.expected_admin_rollback_image_id],
                        field="expected admin rollback image",
                    )
                )
            )
            steps.extend(
                apply_plan(
                    values,
                    plan,
                    production_deploy_gate=args.production_deploy_gate,
                    expected_production_deploy_gate_sha256=(
                        args.expected_production_deploy_gate_sha256
                    ),
                    expected_backup_target_sha256=args.expected_backup_target_sha256,
                    expected_current_image_ids=clean_image_ids(
                        args.expected_current_image_id, field="expected current"
                    ),
                    expected_rollback_image_ids=clean_image_ids(
                        args.expected_rollback_image_id, field="expected rollback"
                    ),
                    expected_admin_image_id=expected_admin_image_id,
                    expected_admin_rollback_image_id=expected_admin_rollback_image_id,
                )
            )
        else:
            steps.append(_step("apply", "skip", "dry-run only; no remote files were changed"))
    except Exception as exc:  # noqa: BLE001 - evidence should capture the operational blocker.
        error = str(exc)
    report = _report("apply" if args.apply else "dry-run", steps, plan, error=error)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

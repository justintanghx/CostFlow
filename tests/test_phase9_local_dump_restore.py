from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from io import StringIO
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_local_dump_restore as mod  # noqa: E402

IMAGE_DIGEST = "1" * 64
IMAGE = f"supabase/postgres@sha256:{IMAGE_DIGEST}"
IMAGE_ID = f"sha256:{'a' * 64}"
CONTAINER_ID = "b" * 64
RUN_ID = "20260714t000000z-c0ffee12"
SECRET = "unit-test-secret"


def _dump(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "production.dump"
    path.write_bytes(b"PGDMP\x01bounded-test")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def _completed(command: list[str], stdout: str = "", *, returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess(command, returncode, stdout=stdout, stderr=stderr)


class SuccessfulDocker:
    def __init__(self, *, dump_sha256: str, metadata: dict[str, Any] | None = None) -> None:
        self.dump_sha256 = dump_sha256
        self.metadata = metadata or {
            "server_version": "15.8",
            "database": "postgres",
            "role_count": 17,
            "schema_count": 8,
            "table_count": 43,
            "extension_count": 9,
        }
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        self.container_name = f"costflow-restore-{RUN_ID}"

    def __call__(self, command: list[str], **kwargs: Any):
        assert isinstance(command, list)
        assert kwargs.get("shell") is not True
        self.calls.append((command, kwargs))
        if command[:4] == ["docker", "image", "inspect", "--format"]:
            template = command[4]
            if template == "{{.Id}}":
                return _completed(command, IMAGE_ID + "\n")
            if template == "{{json .RepoDigests}}":
                return _completed(command, json.dumps([IMAGE]) + "\n")
        if command[:2] == ["docker", "run"]:
            return _completed(command, CONTAINER_ID + "\n")
        if command[:3] == ["docker", "inspect", "--format"]:
            identity = "|".join(
                (
                    CONTAINER_ID,
                    f"/{self.container_name}",
                    IMAGE_ID,
                    RUN_ID,
                    self.dump_sha256,
                )
            )
            return _completed(command, identity + "\n")
        if command[:2] == ["docker", "port"]:
            return _completed(command, "127.0.0.1:49152\n")
        if command[:3] == ["docker", "exec", CONTAINER_ID]:
            if "pg_isready" in command:
                return _completed(command, "accepting connections\n")
            if "pg_restore" in command:
                return _completed(command)
            if "psql" in command:
                return _completed(command, json.dumps(self.metadata) + "\n")
        if command[:3] == ["docker", "rm", "--force"]:
            return _completed(command, CONTAINER_ID + "\n")
        if command == ["python", "verify_restore.py"]:
            env = kwargs["env"]
            assert env["COSTFLOW_RESTORE_DSN"].startswith(
                "postgresql://postgres:unit-test-secret@127.0.0.1:49152/"
            )
            assert env["PGPASSWORD"] == SECRET
            return _completed(command, "verification complete\n")
        raise AssertionError(f"unexpected command: {command!r}")


def _main_args(dump_path: Path, dump_sha256: str, json_out: Path) -> list[str]:
    return [
        "--dump",
        str(dump_path),
        "--expected-sha256",
        dump_sha256,
        "--image",
        IMAGE,
        "--json-out",
        str(json_out),
    ]


def test_plan_validates_dump_hash_without_invoking_docker(tmp_path: Path) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    json_out = tmp_path / "plan.json"

    def forbidden_runner(_command: list[str], **_kwargs: Any):
        raise AssertionError("plan mode must not call Docker")

    result = mod.main(
        _main_args(dump_path, dump_sha256, json_out),
        runner=forbidden_runner,
        run_id_factory=lambda: RUN_ID,
        stdout=StringIO(),
    )

    assert result == 0
    evidence = json.loads(json_out.read_text(encoding="utf-8"))
    assert evidence["mode"] == "plan"
    assert evidence["status"] == "planned"
    assert evidence["dump"]["actual_sha256"] == dump_sha256
    assert evidence["container"]["name"] == f"costflow-restore-{RUN_ID}"
    assert evidence["restore"]["preserve_owner"] is True
    assert evidence["restore"]["preserve_acl"] is True
    assert "secret" not in json.dumps(evidence).lower()


def test_hash_mismatch_fails_before_docker(tmp_path: Path) -> None:
    dump_path, _dump_sha256 = _dump(tmp_path)
    json_out = tmp_path / "failed.json"
    calls: list[list[str]] = []

    result = mod.main(
        _main_args(dump_path, "0" * 64, json_out),
        runner=lambda command, **_kwargs: calls.append(command),
        run_id_factory=lambda: RUN_ID,
        stdout=StringIO(),
    )

    assert result == 2
    assert calls == []
    evidence = json.loads(json_out.read_text(encoding="utf-8"))
    assert evidence["status"] == "failed"
    assert evidence["error_code"] == "dump_sha256_mismatch"


def test_apply_preserves_owner_acl_uses_loopback_and_cleans_verified_container(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    json_out = tmp_path / "result.json"
    runner = SuccessfulDocker(dump_sha256=dump_sha256)

    result = mod.main(
        [
            *_main_args(dump_path, dump_sha256, json_out),
            "--apply",
            "--verify-command",
            "python",
            "verify_restore.py",
        ],
        runner=runner,
        run_id_factory=lambda: RUN_ID,
        secret_factory=lambda: SECRET,
        sleeper=lambda _seconds: None,
        stdout=StringIO(),
    )

    assert result == 0
    evidence = json.loads(json_out.read_text(encoding="utf-8"))
    assert evidence["status"] == "passed"
    assert evidence["container"]["ownership_verified"] is True
    assert evidence["container"]["host"] == "127.0.0.1"
    assert evidence["container"]["port"] == 49152
    assert evidence["restore"]["returncode"] == 0
    assert evidence["restore"]["stderr_bytes"] == 0
    assert evidence["verification"]["returncode"] == 0
    assert evidence["cleanup"]["status"] == "passed"
    assert evidence["metadata"]["table_count"] == 43

    commands = [command for command, _kwargs in runner.calls]
    docker_run = next(command for command in commands if command[:2] == ["docker", "run"])
    assert ["--publish", "127.0.0.1::5432"] == docker_run[
        docker_run.index("--publish") : docker_run.index("--publish") + 2
    ]
    assert (
        f"type=bind,source={dump_path.resolve()},target=/restore/input.dump,readonly"
        in docker_run
    )
    assert "costflow-222-server-pg" not in json.dumps(commands)
    restore = next(command for command in commands if "pg_restore" in command)
    assert "--no-owner" not in restore
    assert "--no-acl" not in restore
    assert commands[-1] == ["docker", "rm", "--force", CONTAINER_ID]
    rendered = json_out.read_text(encoding="utf-8")
    assert SECRET not in rendered
    assert SECRET not in json.dumps(commands)


def test_explicit_no_owner_and_no_acl_flags_are_forwarded(tmp_path: Path) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    runner = SuccessfulDocker(dump_sha256=dump_sha256)

    result = mod.main(
        [
            *_main_args(dump_path, dump_sha256, tmp_path / "result.json"),
            "--apply",
            "--no-owner",
            "--no-acl",
        ],
        runner=runner,
        run_id_factory=lambda: RUN_ID,
        secret_factory=lambda: SECRET,
        sleeper=lambda _seconds: None,
        stdout=StringIO(),
    )

    assert result == 0
    restore = next(command for command, _kwargs in runner.calls if "pg_restore" in command)
    assert "--no-owner" in restore
    assert "--no-acl" in restore


def test_image_provenance_mismatch_refuses_container_creation(tmp_path: Path) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    json_out = tmp_path / "failed.json"
    calls: list[list[str]] = []

    def runner(command: list[str], **_kwargs: Any):
        calls.append(command)
        if command[4] == "{{.Id}}":
            return _completed(command, IMAGE_ID + "\n")
        return _completed(
            command,
            json.dumps([f"supabase/postgres@sha256:{'2' * 64}"]) + "\n",
        )

    result = mod.main(
        [*_main_args(dump_path, dump_sha256, json_out), "--apply"],
        runner=runner,
        run_id_factory=lambda: RUN_ID,
        secret_factory=lambda: SECRET,
        stdout=StringIO(),
    )

    assert result == 2
    assert not any(command[:2] == ["docker", "run"] for command in calls)
    evidence = json.loads(json_out.read_text(encoding="utf-8"))
    assert evidence["error_code"] == "image_provenance_mismatch"


def test_container_identity_mismatch_is_not_removed(tmp_path: Path) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    json_out = tmp_path / "failed.json"
    base = SuccessfulDocker(dump_sha256=dump_sha256)

    def runner(command: list[str], **kwargs: Any):
        if command[:3] == ["docker", "inspect", "--format"]:
            base.calls.append((command, kwargs))
            return _completed(
                command,
                "|".join(
                    (CONTAINER_ID, "/wrong-name", IMAGE_ID, RUN_ID, dump_sha256)
                )
                + "\n",
            )
        return base(command, **kwargs)

    result = mod.main(
        [*_main_args(dump_path, dump_sha256, json_out), "--apply"],
        runner=runner,
        run_id_factory=lambda: RUN_ID,
        secret_factory=lambda: SECRET,
        stdout=StringIO(),
    )

    assert result == 2
    commands = [command for command, _kwargs in base.calls]
    assert ["docker", "rm", "--force", CONTAINER_ID] not in commands
    evidence = json.loads(json_out.read_text(encoding="utf-8"))
    assert evidence["error_code"] == "container_identity_mismatch"
    assert evidence["cleanup"]["status"] == "skipped_unverified_identity"


def test_restore_failure_still_cleans_verified_container(tmp_path: Path) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    json_out = tmp_path / "failed.json"
    base = SuccessfulDocker(dump_sha256=dump_sha256)

    def runner(command: list[str], **kwargs: Any):
        if "pg_restore" in command:
            base.calls.append((command, kwargs))
            return _completed(command, returncode=1, stderr="restore failed")
        return base(command, **kwargs)

    result = mod.main(
        [*_main_args(dump_path, dump_sha256, json_out), "--apply"],
        runner=runner,
        run_id_factory=lambda: RUN_ID,
        secret_factory=lambda: SECRET,
        sleeper=lambda _seconds: None,
        stdout=StringIO(),
    )

    assert result == 2
    commands = [command for command, _kwargs in base.calls]
    assert commands[-1] == ["docker", "rm", "--force", CONTAINER_ID]
    evidence = json.loads(json_out.read_text(encoding="utf-8"))
    assert evidence["error_code"] == "restore_failed"
    assert evidence["cleanup"]["status"] == "passed"
    assert "restore failed" not in json.dumps(evidence)

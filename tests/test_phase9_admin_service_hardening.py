from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_admin_service_hardening as hardening  # noqa: E402
from phase9_admin_service_hardening import (  # noqa: E402
    _compose_admin_service_patched,
    _expected_admin_image_id,
    _immutable_admin_image_reference,
)

IMAGE_ID = "sha256:" + "a" * 64
IMAGE_REFERENCE = "registry.example/costflow/admin@" + IMAGE_ID
ROLLBACK_IMAGE_ID = "sha256:" + "b" * 64


def _runtime_inspect(image_id: str = IMAGE_ID) -> str:
    return json.dumps(
        {
            "Name": "/costflow-admin",
            "Image": image_id,
            "State": {"Running": True},
            "Config": {
                "Labels": {
                    "com.docker.compose.service": "admin_service",
                    "com.docker.compose.project": "costflow",
                    "com.docker.compose.project.working_dir": "/opt/costflow",
                }
            },
        }
    )


def _prior_runtime(image_id: str = IMAGE_ID) -> dict[str, object]:
    return {
        "container": "costflow-admin",
        "image_id": image_id,
        "running": True,
        "compose_service": "admin_service",
        "compose_project": "costflow",
        "compose_working_dir": "/opt/costflow",
    }


def _validated_storage_gate() -> dict[str, object]:
    return {
        "images": {
            "current": [IMAGE_ID],
            "rollback": [ROLLBACK_IMAGE_ID],
        }
    }


def _transaction_hashes(env_original: str, compose_original: str, env_new: str, compose_new: str):
    return {
        "env_original_sha256": hashlib.sha256(env_original.encode()).hexdigest(),
        "compose_original_sha256": hashlib.sha256(compose_original.encode()).hexdigest(),
        "env_candidate_sha256": hashlib.sha256(env_new.encode()).hexdigest(),
        "compose_candidate_sha256": hashlib.sha256(compose_new.encode()).hexdigest(),
    }


def test_compose_patch_adds_explicit_phase9a_admin_flags() -> None:
    original = """
services:
  admin_service:
    build: ./admin_service
    environment:
      SUPABASE_URL: "http://kong:8000"
      SERVICE_ROLE_KEY: "${SERVICE_ROLE_KEY}"
      ADMIN_USER_IDS: "${ADMIN_USER_IDS}"
    expose:
      - "8080"
  studio:
    image: supabase/studio:latest
""".lstrip()

    patched = _compose_admin_service_patched(original)

    assert "build:" not in patched
    assert (
        '    image: "${PHASE9_ADMIN_SERVICE_IMAGE:?PHASE9_ADMIN_SERVICE_IMAGE is required}"'
        in patched
    )
    assert 'ADMIN_API_ENABLE_DOCS: "${ADMIN_API_ENABLE_DOCS:-0}"' in patched
    assert 'ALLOW_PUBLIC_ACCOUNT_REQUESTS: "${ALLOW_PUBLIC_ACCOUNT_REQUESTS:-0}"' in patched
    assert patched.index("      ADMIN_USER_IDS") < patched.index("      ADMIN_API_ENABLE_DOCS")
    assert patched.index("      ALLOW_PUBLIC_ACCOUNT_REQUESTS") < patched.index("    expose:")
    assert '      driver: "json-file"' in patched
    assert '        max-size: "10m"' in patched
    assert '        max-file: "3"' in patched


def test_compose_patch_replaces_existing_phase9a_admin_flags() -> None:
    original = """
services:
  admin_service:
    build: ./admin_service
    environment:
      ADMIN_API_ENABLE_DOCS: "1"
      ALLOW_PUBLIC_ACCOUNT_REQUESTS: "1"
    expose:
      - "8080"
""".lstrip()

    patched = _compose_admin_service_patched(original)

    assert 'ADMIN_API_ENABLE_DOCS: "${ADMIN_API_ENABLE_DOCS:-0}"' in patched
    assert 'ALLOW_PUBLIC_ACCOUNT_REQUESTS: "${ALLOW_PUBLIC_ACCOUNT_REQUESTS:-0}"' in patched
    assert 'ADMIN_API_ENABLE_DOCS: "1"' not in patched
    assert 'ALLOW_PUBLIC_ACCOUNT_REQUESTS: "1"' not in patched


def test_compose_patch_removes_mapping_build_and_replaces_mutable_image() -> None:
    original = """
services:
  admin_service:
    build:
      context: ./admin_service
      dockerfile: Dockerfile
    image: costflow-admin:latest
    environment:
      ADMIN_API_ENABLE_DOCS: "1"
    expose:
      - "8080"
  studio:
    image: supabase/studio:latest
""".lstrip()

    patched = _compose_admin_service_patched(original)

    admin_block = patched.split("  studio:", 1)[0]
    assert "build:" not in admin_block
    assert "context:" not in admin_block
    assert "dockerfile:" not in admin_block
    assert "costflow-admin:latest" not in admin_block
    assert admin_block.count("    image:") == 1


def test_compose_patch_adds_environment_section_when_missing() -> None:
    original = """
services:
  admin_service:
    build: ./admin_service
    expose:
      - "8080"
""".lstrip()

    patched = _compose_admin_service_patched(original)

    assert "    environment:\n" in patched
    assert 'ADMIN_API_ENABLE_DOCS: "${ADMIN_API_ENABLE_DOCS:-0}"' in patched
    assert patched.index("    environment:") < patched.index("    expose:")


def test_compose_patch_replaces_existing_logging_with_bounded_json_file_rotation() -> None:
    original = """
services:
  admin_service:
    image: costflow-admin:latest
    logging:
      driver: local
      options:
        max-size: "1g"
        max-file: "99"
""".lstrip()

    patched = _compose_admin_service_patched(original)

    assert patched.count("    logging:") == 1
    assert '      driver: "json-file"' in patched
    assert '        max-size: "10m"' in patched
    assert '        max-file: "3"' in patched
    assert "driver: local" not in patched
    assert 'max-size: "1g"' not in patched


@pytest.mark.parametrize(
    "reference",
    [
        IMAGE_ID,
        IMAGE_REFERENCE,
    ],
)
def test_immutable_admin_image_reference_accepts_digest_bound_values(reference: str) -> None:
    assert _immutable_admin_image_reference({"PHASE9_ADMIN_SERVICE_IMAGE": reference}) == reference


@pytest.mark.parametrize(
    "reference",
    [
        "",
        "costflow-admin:latest",
        "registry.example/costflow/admin:v2.2.5",
        "registry.example/costflow/admin@sha256:short",
    ],
)
def test_immutable_admin_image_reference_rejects_missing_or_mutable_values(
    reference: str,
) -> None:
    with pytest.raises(RuntimeError, match="immutable sha256 image reference|missing"):
        _immutable_admin_image_reference({"PHASE9_ADMIN_SERVICE_IMAGE": reference})


def test_expected_admin_image_id_requires_full_id_for_apply() -> None:
    assert _expected_admin_image_id("", env_value=IMAGE_ID) == IMAGE_ID
    with pytest.raises(SystemExit, match="--expected-admin-image-id is required"):
        _expected_admin_image_id("", env_value="")
    with pytest.raises(ValueError, match="full sha256 Docker image id"):
        _expected_admin_image_id("sha256:abc", env_value="")


def test_apply_cli_requires_expected_image_id_before_remote_plan_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        hardening,
        "_parse_env",
        lambda _path: {"PHASE9_ADMIN_SERVICE_IMAGE": IMAGE_REFERENCE},
    )
    monkeypatch.setattr(
        hardening,
        "build_plan",
        lambda _values: pytest.fail("remote plan read must not run without expected image id"),
    )

    with pytest.raises(SystemExit, match="--expected-admin-image-id is required"):
        hardening.main(["--apply"])


def test_build_plan_persists_immutable_image_and_removes_remote_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    remote_env = "ADMIN_API_ENABLE_DOCS=1\nSERVICE_ROLE_KEY=must-not-leak\n"
    remote_compose = """
services:
  admin_service:
    build: ./admin_service
    environment:
      ADMIN_API_ENABLE_DOCS: "1"
""".lstrip()
    monkeypatch.setattr(
        hardening,
        "_read_remote_text",
        lambda _values, path: remote_env if path.endswith("/.env") else remote_compose,
    )

    plan = hardening.build_plan(
        {
            "PHASE9_SERVER_SUPABASE_DIR": "/opt/costflow",
            "PHASE9_ADMIN_SERVICE_IMAGE": IMAGE_REFERENCE,
        }
    )

    assert f"PHASE9_ADMIN_SERVICE_IMAGE={IMAGE_REFERENCE}" in plan["env_new"]
    assert "build:" not in plan["compose_new"]
    assert "PHASE9_ADMIN_SERVICE_IMAGE is required" in plan["compose_new"]
    report = hardening._report("dry-run", [], plan)
    rendered = json.dumps(report)
    assert "must-not-leak" not in rendered
    assert "env_diff" not in rendered


def test_production_runbooks_forbid_manual_apply_and_require_unified_gate() -> None:
    paths = [
        ROOT / "admin_service" / "README.md",
        ROOT / "admin_service" / "ai_gateway_deploy.md",
        ROOT / "admin_service" / "ai_quota_deploy.md",
    ]
    combined = "\n".join(path.read_text(encoding="utf-8") for path in paths)
    snippet = (ROOT / "admin_service" / "docker-compose.snippet.yml").read_text(encoding="utf-8")

    assert "docker compose up -d --build" not in combined
    assert "ai_gateway_step3_上传到服务器.txt" not in combined
    assert "ai_quota_gateway_update.txt" not in combined
    assert "docker compose up -d" not in combined
    assert "--expected-production-storage-evidence-sha256" in combined
    assert "--expected-alert-receipt-signer-fingerprint" in combined
    assert "scripts/phase9_admin_service_hardening.py --apply" in combined
    assert "AI 网关变更只能停留" in combined
    assert 'max-size: "10m"' in combined
    assert 'max-file: "3"' in combined
    assert "build:" not in snippet
    assert "PHASE9_ADMIN_SERVICE_IMAGE is required" in snippet


def test_apply_verifies_preloaded_image_before_first_remote_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, str]] = []
    commands: list[str] = []

    def fake_ssh(_values, command, timeout):  # noqa: ANN001
        del timeout
        commands.append(command)
        events.append(("ssh", command))
        if hardening._ADMIN_TRANSACTION_RECOVER_PY in command:
            return SimpleNamespace(returncode=0, stdout='{"status":"none"}\n', stderr="")
        if hardening._ADMIN_TRANSACTION_INSTALL_PY in command:
            return SimpleNamespace(returncode=0, stdout="prepared\n", stderr="")
        if hardening._ADMIN_TRANSACTION_FINALIZE_PY in command:
            return SimpleNamespace(returncode=0, stdout="finalized:candidate\n", stderr="")
        if "image inspect --format" in command:
            return SimpleNamespace(returncode=0, stdout=IMAGE_ID + "\n", stderr="")
        if "inspect --format '{{.Image}}'" in command:
            return SimpleNamespace(returncode=0, stdout=IMAGE_ID + "\n", stderr="")
        if "inspect --type container --format '{{json .}}'" in command:
            return SimpleNamespace(returncode=0, stdout=_runtime_inspect() + "\n", stderr="")
        if "config --services" in command:
            return SimpleNamespace(returncode=0, stdout="admin_service\n", stderr="")
        if "config --format json" in command:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"services": {"admin_service": {"image": IMAGE_REFERENCE}}}),
                stderr="",
            )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def fake_upload(_values, _text, target):  # noqa: ANN001
        events.append(("mutation", f"upload:{target}"))

    monkeypatch.setattr(hardening, "_ssh", fake_ssh)
    monkeypatch.setattr(hardening, "_upload_text", fake_upload)
    monkeypatch.setattr(
        hardening,
        "_probe_remote",
        lambda _values, _server_dir: {
            "/admin-api/docs": "404",
            "/admin-api/openapi.json": "404",
            "/admin-api/account-requests": "404",
            "/admin-api/admin/users": "401",
            "/business-api/version": "426",
        },
    )
    env_new = "PHASE9_ADMIN_SERVICE_IMAGE=" + IMAGE_REFERENCE + "\n"
    compose_new = "services: {}\n"
    plan = {
        "server_dir": "/opt/costflow",
        "env_path": "/opt/costflow/.env",
        "compose_path": "/opt/costflow/docker-compose.yml",
        "compose_file": "docker-compose.yml",
        "admin_image_reference": IMAGE_REFERENCE,
        "env_changed": True,
        "compose_changed": True,
        "env_new": env_new,
        "compose_new": compose_new,
        **_transaction_hashes("old-env\n", "old-compose\n", env_new, compose_new),
    }

    steps = hardening.apply_plan(
        {},
        plan,
        expected_admin_image_id=IMAGE_ID,
        production_storage_gate=_validated_storage_gate(),
    )

    first_mutation = next(index for index, event in enumerate(events) if event[0] == "mutation")
    assert first_mutation > 0
    assert any("image inspect --format" in event[1] for event in events[:first_mutation])
    assert any(
        "up -d --no-deps --no-build --pull never --force-recreate admin_service" in item
        for item in commands
    )
    assert not any("tar -x" in item or " up -d --build " in item for item in commands)
    assert any(step.name == "verify:image:preloaded" for step in steps)
    assert any(step.name == "verify:image:running" for step in steps)


def test_apply_rejects_wrong_preloaded_image_without_remote_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mutations: list[str] = []
    wrong_image_id = "sha256:" + "b" * 64

    def fake_ssh(_values, command, timeout):  # noqa: ANN001
        del timeout
        if hardening._ADMIN_TRANSACTION_RECOVER_PY in command:
            return SimpleNamespace(returncode=0, stdout='{"status":"none"}\n', stderr="")
        if "inspect --type container --format '{{json .}}'" in command:
            return SimpleNamespace(returncode=0, stdout=_runtime_inspect() + "\n", stderr="")
        return SimpleNamespace(returncode=0, stdout=wrong_image_id + "\n", stderr="")

    monkeypatch.setattr(hardening, "_ssh", fake_ssh)
    monkeypatch.setattr(
        hardening,
        "_upload_text",
        lambda *_args: mutations.append("upload"),
    )
    plan = {
        "server_dir": "/opt/costflow",
        "env_path": "/opt/costflow/.env",
        "compose_path": "/opt/costflow/docker-compose.yml",
        "compose_file": "docker-compose.yml",
        "admin_image_reference": IMAGE_REFERENCE,
        "env_changed": True,
        "compose_changed": True,
        "env_new": "",
        "compose_new": "",
    }

    with pytest.raises(RuntimeError, match="does not match the approved image"):
        hardening.apply_plan(
            {},
            plan,
            expected_admin_image_id=IMAGE_ID,
            production_storage_gate=_validated_storage_gate(),
        )

    assert mutations == []


def test_apply_cli_storage_gate_failure_has_zero_remote_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    remote_events: list[str] = []
    monkeypatch.setattr(
        hardening,
        "_parse_env",
        lambda _path: {"PHASE9_ADMIN_SERVICE_IMAGE": IMAGE_REFERENCE},
    )
    monkeypatch.setattr(
        hardening,
        "_validate_admin_storage_gate",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("storage gate red")),
    )
    monkeypatch.setattr(
        hardening,
        "build_plan",
        lambda _values: remote_events.append("remote-plan-read"),
    )
    monkeypatch.setattr(
        hardening,
        "_ssh",
        lambda *_args, **_kwargs: remote_events.append("ssh"),
    )
    monkeypatch.setattr(
        hardening,
        "_upload_text",
        lambda *_args, **_kwargs: remote_events.append("upload"),
    )

    result = hardening.main(
        [
            "--apply",
            "--expected-admin-image-id",
            IMAGE_ID,
            "--production-storage-evidence",
            "storage-gate.json",
            "--restore-trust-policy",
            "restore-trust.json",
            "--expected-cloud-authority-evidence-sha256",
            "0" * 64,
            "--expected-gpg-recipient-fingerprint",
            "F" * 40,
            "--expected-cloud-authority-signer-fingerprint",
            "E" * 40,
            "--expected-alert-receipt-signer-fingerprint",
            "D" * 40,
            "--expected-production-storage-evidence-sha256",
            "1" * 64,
            "--expected-current-image-id",
            IMAGE_ID,
            "--expected-rollback-image-id",
            ROLLBACK_IMAGE_ID,
        ]
    )

    assert result == 1
    assert remote_events == []


def test_admin_gate_requires_admin_service_binding_to_approved_image(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        hardening,
        "_load_production_storage_gate",
        lambda *_args, **_kwargs: {
            "images": {"current": [IMAGE_ID], "rollback": [ROLLBACK_IMAGE_ID]},
            "service_image_bindings": {
                "admin_service": "sha256:" + "c" * 64,
            },
        },
    )

    with pytest.raises(ValueError, match="admin_service"):
        hardening._validate_admin_storage_gate(
            Path("storage-gate.json"),
            expected_current_image_ids={IMAGE_ID},
            expected_rollback_image_ids={ROLLBACK_IMAGE_ID},
            restore_trust_policy=Path("restore-trust.json"),
            expected_cloud_authority_evidence_sha256="0" * 64,
            expected_gpg_recipient_fingerprint="F" * 40,
            expected_cloud_authority_signer_fingerprint="E" * 40,
            expected_alert_receipt_signer_fingerprint="D" * 40,
            expected_production_storage_evidence_sha256="1" * 64,
            expected_admin_image_id=IMAGE_ID,
            now=hardening.datetime(2026, 9, 2, tzinfo=hardening.UTC),
        )


def test_candidate_compose_validation_failure_keeps_canonical_files_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[str] = []
    uploads: list[str] = []

    def fake_ssh(_values, command, timeout):  # noqa: ANN001
        del timeout
        commands.append(command)
        if "config --services" in command:
            return SimpleNamespace(returncode=1, stdout="", stderr="invalid compose")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(hardening, "_ssh", fake_ssh)
    monkeypatch.setattr(
        hardening,
        "_upload_text",
        lambda _values, _text, target: uploads.append(target),
    )
    plan = {
        "env_new": "A=1\n",
        "compose_new": "services: {}\n",
    }
    paths = hardening._candidate_paths(
        env_path="/opt/costflow/.env",
        compose_path="/opt/costflow/docker-compose.yml",
        timestamp="20260902T000000Z",
    )

    with pytest.raises(RuntimeError, match="invalid compose"):
        hardening._stage_and_validate_candidates({}, plan, paths)

    assert uploads == [paths["env_candidate"], paths["compose_candidate"]]
    assert any("rm -f --" in command for command in commands)
    assert not any("mv -f --" in command or ".bak-" in command for command in commands)


def test_candidate_compose_rejects_wrong_admin_image_before_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[str] = []

    def fake_ssh(_values, command, timeout):  # noqa: ANN001
        del timeout
        commands.append(command)
        if "config --services" in command:
            return SimpleNamespace(returncode=0, stdout="admin_service\n", stderr="")
        if "config --format json" in command:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(
                    {"services": {"admin_service": {"image": "registry/wrong:latest"}}}
                ),
                stderr="",
            )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(hardening, "_ssh", fake_ssh)
    monkeypatch.setattr(hardening, "_upload_text", lambda *_args: None)
    paths = hardening._candidate_paths(
        env_path="/opt/costflow/.env",
        compose_path="/opt/costflow/docker-compose.yml",
        timestamp="20260902T000000Z",
    )

    with pytest.raises(RuntimeError, match="does not resolve to the approved image"):
        hardening._stage_and_validate_candidates(
            {},
            {
                "env_new": "A=1\n",
                "compose_new": "services: {}\n",
                "admin_image_reference": IMAGE_REFERENCE,
            },
            paths,
        )

    assert not any(hardening._ADMIN_TRANSACTION_INSTALL_PY in command for command in commands)


def test_persistent_transaction_commands_keep_journal_until_hash_bound_finalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[str] = []

    def fake_ssh(_values, command, timeout):  # noqa: ANN001
        del timeout
        commands.append(command)
        if hardening._ADMIN_TRANSACTION_RECOVER_PY in command:
            return SimpleNamespace(returncode=0, stdout='{"status":"none"}\n', stderr="")
        if hardening._ADMIN_TRANSACTION_INSTALL_PY in command:
            return SimpleNamespace(returncode=0, stdout="prepared\n", stderr="")
        if hardening._ADMIN_TRANSACTION_FINALIZE_PY in command:
            return SimpleNamespace(returncode=0, stdout="finalized:candidate\n", stderr="")
        raise AssertionError("unexpected remote command")

    monkeypatch.setattr(hardening, "_ssh", fake_ssh)
    paths = hardening._candidate_paths(
        env_path="/opt/costflow/.env",
        compose_path="/opt/costflow/docker-compose.yml",
        timestamp="20260902T000000Z",
    )
    assert (
        hardening._recover_interrupted_admin_transaction(
            {},
            server_dir="/opt/costflow",
            env_path="/opt/costflow/.env",
            compose_path="/opt/costflow/docker-compose.yml",
            compose_file="docker-compose.yml",
        )
        == "none"
    )
    hardening._install_candidates_atomically(
        {},
        env_path="/opt/costflow/.env",
        compose_path="/opt/costflow/docker-compose.yml",
        paths=paths,
        env_original_sha256="1" * 64,
        compose_original_sha256="2" * 64,
        env_candidate_sha256="3" * 64,
        compose_candidate_sha256="4" * 64,
        prior_runtime=_prior_runtime(),
    )
    hardening._finalize_admin_transaction(
        {},
        server_dir="/opt/costflow",
        env_path="/opt/costflow/.env",
        compose_path="/opt/costflow/docker-compose.yml",
    )

    install = next(item for item in commands if hardening._ADMIN_TRANSACTION_INSTALL_PY in item)
    recover = next(item for item in commands if hardening._ADMIN_TRANSACTION_RECOVER_PY in item)
    finalize = next(item for item in commands if hardening._ADMIN_TRANSACTION_FINALIZE_PY in item)
    assert ".costflow-admin-transaction.json" in install
    assert "os.O_EXCL" in install and "os.fsync" in install and "os.replace" in install
    assert IMAGE_ID in install and "prior_runtime" in install
    assert "restore(env_backup" in recover and "journal_path.unlink()" not in recover
    assert 'marker = f"{expected_target}_verified"' in finalize
    assert " candidate <<'PY'" in finalize
    assert "env_backup" in finalize and "compose_backup" in finalize
    assert "path.unlink()" in finalize and "journal_path.unlink()" in finalize


def test_recovery_finalizes_verified_candidate_without_rolling_back_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    finalized: list[str] = []

    monkeypatch.setattr(
        hardening,
        "_ssh",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout='{"status":"finalize_candidate"}\n',
            stderr="",
        ),
    )
    monkeypatch.setattr(
        hardening,
        "_finalize_admin_transaction",
        lambda *_args, expected_target="candidate", **_kwargs: finalized.append(expected_target),
    )
    monkeypatch.setattr(
        hardening,
        "_restore_prior_admin_runtime",
        lambda *_args, **_kwargs: pytest.fail(
            "a hash-verified candidate must not be rolled back during recovery"
        ),
    )

    outcome = hardening._recover_interrupted_admin_transaction(
        {},
        server_dir="/opt/costflow",
        env_path="/opt/costflow/.env",
        compose_path="/opt/costflow/docker-compose.yml",
        compose_file="docker-compose.yml",
    )

    assert outcome == "committed"
    assert finalized == ["candidate"]


def test_rollback_rejects_wrong_restored_image_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prior = {
        "container": "costflow-admin",
        "image_id": ROLLBACK_IMAGE_ID,
        "running": True,
        "compose_service": "admin_service",
        "compose_project": "costflow",
        "compose_working_dir": "/opt/costflow",
    }
    monkeypatch.setattr(hardening, "_upload_text", lambda *_args: None)
    monkeypatch.setattr(
        hardening,
        "_ssh",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        hardening,
        "_capture_admin_runtime",
        lambda *_args, **_kwargs: {**prior, "image_id": IMAGE_ID},
    )

    with pytest.raises(RuntimeError, match="differs from the exact prior identity"):
        hardening._restore_prior_admin_runtime(
            {},
            server_dir="/opt/costflow",
            compose_file="docker-compose.yml",
            prior_runtime=prior,
        )


def test_post_install_failure_restores_original_files_without_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[str] = []
    recovery_calls = 0

    def fake_ssh(_values, command, timeout):  # noqa: ANN001
        nonlocal recovery_calls
        del timeout
        commands.append(command)
        if hardening._ADMIN_TRANSACTION_RECOVER_PY in command:
            recovery_calls += 1
            outcome = (
                {"status": "none"}
                if recovery_calls == 1
                else {"status": "files_restored", "prior_runtime": _prior_runtime()}
            )
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(outcome) + "\n",
                stderr="",
            )
        if hardening._ADMIN_TRANSACTION_INSTALL_PY in command:
            return SimpleNamespace(returncode=0, stdout="prepared\n", stderr="")
        if hardening._ADMIN_TRANSACTION_FINALIZE_PY in command:
            return SimpleNamespace(returncode=0, stdout="finalized:original\n", stderr="")
        if "image inspect --format" in command:
            return SimpleNamespace(returncode=0, stdout=IMAGE_ID + "\n", stderr="")
        if "inspect --type container --format '{{json .}}'" in command:
            return SimpleNamespace(returncode=0, stdout=_runtime_inspect() + "\n", stderr="")
        if "config --services" in command and ".candidate-" in command:
            return SimpleNamespace(returncode=0, stdout="admin_service\n", stderr="")
        if "config --format json" in command:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"services": {"admin_service": {"image": IMAGE_REFERENCE}}}),
                stderr="",
            )
        if (
            "up -d --no-deps --no-build --pull never --force-recreate admin_service" in command
            and "rollback-" not in command
        ):
            return SimpleNamespace(returncode=1, stdout="", stderr="restart failed")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(hardening, "_ssh", fake_ssh)
    monkeypatch.setattr(hardening, "_upload_text", lambda *_args: None)
    env_new = "PHASE9_ADMIN_SERVICE_IMAGE=" + IMAGE_REFERENCE + "\n"
    compose_new = "services:\n  admin_service:\n    image: x\n"
    plan = {
        "server_dir": "/opt/costflow",
        "env_path": "/opt/costflow/.env",
        "compose_path": "/opt/costflow/docker-compose.yml",
        "compose_file": "docker-compose.yml",
        "admin_image_reference": IMAGE_REFERENCE,
        "env_changed": True,
        "compose_changed": True,
        "env_new": env_new,
        "compose_new": compose_new,
        **_transaction_hashes("old-env\n", "old-compose\n", env_new, compose_new),
    }

    with pytest.raises(RuntimeError, match="exact prior admin image runtime were restored"):
        hardening.apply_plan(
            {},
            plan,
            expected_admin_image_id=IMAGE_ID,
            production_storage_gate=_validated_storage_gate(),
        )

    install = next(
        command for command in commands if hardening._ADMIN_TRANSACTION_INSTALL_PY in command
    )
    recover = [
        command for command in commands if hardening._ADMIN_TRANSACTION_RECOVER_PY in command
    ]
    finalize = next(
        command for command in commands if hardening._ADMIN_TRANSACTION_FINALIZE_PY in command
    )
    rollback = next(command for command in commands if "rollback-" in command and " up " in command)
    assert "os.O_EXCL" in install and "os.replace" in install and "os.fsync" in install
    assert "prior_runtime" in install and IMAGE_ID in install
    assert len(recover) == 2
    assert "restore(env_backup" in recover[-1] and "journal_path.unlink()" not in recover[-1]
    assert "original" in finalize and "journal_path.unlink()" in finalize
    assert "env_backup" in finalize and "path.unlink()" in finalize
    assert "--no-build --pull never" in rollback
    assert not any(" up -d --build " in command for command in commands)


def test_static_admin_compose_snippet_has_bounded_json_file_logging() -> None:
    snippet = (ROOT / "admin_service" / "docker-compose.snippet.yml").read_text(encoding="utf-8")

    assert 'driver: "json-file"' in snippet
    assert 'max-size: "10m"' in snippet
    assert 'max-file: "3"' in snippet

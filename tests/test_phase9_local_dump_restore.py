from __future__ import annotations

import hashlib
import json
import shlex
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_local_dump_restore as mod  # noqa: E402

IMAGE_DIGEST = "1" * 64
IMAGE = f"supabase/postgres@sha256:{IMAGE_DIGEST}"
IMAGE_ID = f"sha256:{'a' * 64}"
CONTAINER_ID = "b" * 64
RUN_ID = "20260714t000000z-c0ffee12"
SECRET = "unit-test-secret"
COMMIT = "c" * 40
TREE = "d" * 40
SOURCE_ARCHIVE_SHA256 = "e" * 64
CANONICAL_SNAPSHOT_SHA256 = "f" * 64
APPLICATION_RESTORE_OUTPUT = (
    json.dumps(
        {
            "schema_version": 1,
            "evidence_type": "costflow.application_restore_gate.v1",
            "status": "passed",
            "ready": True,
        },
        separators=(",", ":"),
    )
    + "\n"
)


def _dump(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "production.dump"
    path.write_bytes(b"PGDMP\x01bounded-test")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def _completed(command: list[str], stdout: str = "", *, returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess(command, returncode, stdout=stdout, stderr=stderr)


class SuccessfulDocker:
    def __init__(
        self,
        *,
        dump_sha256: str,
        metadata: dict[str, Any] | None = None,
        write_verification_artifact: bool = True,
        verification_artifact: str = APPLICATION_RESTORE_OUTPUT,
    ) -> None:
        self.dump_sha256 = dump_sha256
        self.metadata = metadata or {
            "server_version": "15.8",
            "database": "costflow_restore",
            "role_count": 17,
            "schema_count": 8,
            "table_count": 43,
            "extension_count": 9,
        }
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        self.container_name = f"costflow-restore-{RUN_ID}"
        self.write_verification_artifact = write_verification_artifact
        self.verification_artifact = verification_artifact
        self.container_environment = ""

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
            env_file = Path(command[command.index("--env-file") + 1])
            self.container_environment = env_file.read_text(encoding="utf-8")
            return _completed(command, CONTAINER_ID + "\n")
        if command[:3] == ["docker", "inspect", "--format"]:
            if command[3] == mod.RESOURCE_FORMAT:
                creation = next(argv for argv, _ in self.calls if argv[:2] == ["docker", "run"])
                memory = int(creation[creation.index("--memory") + 1][:-1]) * 1024**2
                cpus = int(creation[creation.index("--cpus") + 1])
                return _completed(command, f"{memory}|{memory}|{cpus * 10**9}|256|json-file|2m|1\n")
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
            if "createdb" in command:
                return _completed(command)
            if "pg_restore" in command:
                return _completed(command)
            if "psql" in command:
                if "select rolsuper" in command[-1]:
                    return _completed(command, "t\n")
                if "alter role costflow_business login" in command[-1].lower():
                    return _completed(command, "t|f|f|f|f|f\n")
                if " nologin nosuperuser " in command[-1].lower():
                    return _completed(command, "f|f|f|f|f|f\n")
                if "create schema if not exists auth" in command[-1].lower():
                    return _completed(command, "supabase_admin\n")
                if "alter event trigger" in command[-1].lower():
                    return _completed(command, "6\n")
                if "count(*) filter" in command[-1].lower():
                    return _completed(command, "6|0\n")
                return _completed(command, json.dumps(self.metadata) + "\n")
        if command[:3] == ["docker", "rm", "--force"]:
            return _completed(command, CONTAINER_ID + "\n")
        if command[:2] == ["docker", "logs"]:
            if command[command.index("--tail") + 1] == "200":
                return _completed(
                    command,
                    (
                        "PostgreSQL init process complete; ready for start up.\n"
                        "database system is ready to accept connections\n"
                    ),
                )
            return _completed(
                command,
                'server process terminated by signal 11\nFATAL: database "private_db" failed\n',
            )
        if command[:2] == ["python", "verify_restore.py"]:
            env = kwargs["env"]
            assert env["COSTFLOW_RESTORE_DSN"].startswith(
                "postgresql://supabase_admin:unit-test-secret@127.0.0.1:49152/"
            )
            assert env["PGUSER"] == "supabase_admin"
            assert env["PGPASSWORD"] == SECRET
            evidence_out = Path(command[command.index("--json-out") + 1])
            if self.write_verification_artifact:
                evidence_out.write_bytes(self.verification_artifact.encode("utf-8"))
            return _completed(command, APPLICATION_RESTORE_OUTPUT)
        raise AssertionError(f"unexpected command: {command!r}")


def _main_args(dump_path: Path, dump_sha256: str, json_out: Path) -> list[str]:
    return [
        "--dump",
        str(dump_path),
        "--expected-sha256",
        dump_sha256,
        "--image",
        IMAGE,
        "--expected-commit",
        COMMIT,
        "--expected-tree",
        TREE,
        "--expected-source-archive-sha256",
        SOURCE_ARCHIVE_SHA256,
        "--expected-canonical-snapshot-sha256",
        CANONICAL_SNAPSHOT_SHA256,
        "--expected-active-source-count",
        "30685",
        "--json-out",
        str(json_out),
    ]


def _staging_request(tmp_path: Path, release_version: str = "2.2.2"):
    dump, digest = _dump(tmp_path)
    target = {"id": "costflow-staging-unit0001", "database": "costflow_staging_unit0001",
              "fingerprint_sha256": "1" * 64, "source_fingerprint_sha256": "2" * 64}
    source = {"commit": COMMIT, "tree": TREE, "archive_sha256": SOURCE_ARCHIVE_SHA256}
    canonical_sha = CANONICAL_SNAPSHOT_SHA256
    if release_version != "2.2.2":
        from test_business_performance_binding import _business_inputs
        from test_phase9_restore_business_verify import _manifest_payload

        _scenario, _gate, identity = _business_inputs(tmp_path, release_version=release_version)
        source.update(commit=identity["commit"], tree=identity["tree"],
                      archive_sha256=identity["source_archive_sha256"])
        canonical_sha = identity["canonical_snapshot_sha256"]
        (tmp_path / "expected.json").write_text(json.dumps(_manifest_payload(release_version)))
        source["release_version"] = release_version
    backup = {"schema": "costflow.backup_provenance.v1", "complete": True,
              "readback_verified": True, "source_fingerprint_sha256": "2" * 64,
              "dump_sha256": digest, "completed_at": datetime.now(UTC).isoformat()}

    def record(name, content):
        path = tmp_path / name
        path.write_text(json.dumps(content))
        return {"path": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}

    backup_ref = record("backup.json", backup)
    approval = {"schema": "costflow.staging_restore_approval.v1", "environment": "staging",
                "target": target, "source": source, "image": IMAGE, "postgres_version": "15.8",
                "backup_provenance_sha256": backup_ref["sha256"], "max_incremental_usd": 0,
                "existing_resources_only": True, "preserve_owner": True, "preserve_acl": True}
    payload = {"schema": "costflow.staging_restore_binding.v1", "environment": "staging",
               "source": source, "target": target, "image": IMAGE, "postgres_version": "15.8",
               "backup_provenance": backup_ref, "approval": record("approval.json", approval)}
    path = tmp_path / "staging.json"
    path.write_text(json.dumps(payload))
    application_out = tmp_path / "application.json"
    command = [sys.executable, str(ROOT / "scripts/phase9_application_restore_gate.py"), "--apply",
               "--expected-database", target["database"], "--expected-commit", source["commit"],
               "--expected-tree", source["tree"], "--expected-source-archive-sha256", source["archive_sha256"],
               "--expected-manifest", str(tmp_path / "expected.json"),
               "--business-scenario", str(tmp_path / "scenario.json"),
               "--business-gate", str(tmp_path / "gate.json"),
               "--business-evidence-out", str(tmp_path / "business.json"),
               "--migration-evidence-out", str(tmp_path / "migration.json"),
               "--json-out", str(application_out)]
    if release_version != "2.2.2":
        command += ["--release-version", release_version,
                    "--migration-rehearsal", "current-snapshot-086"]
    args = _main_args(dump, digest, tmp_path / "restore.json") + ["--release-version", release_version] + [
        "--environment", "staging", "--database", target["database"],
        "--staging-manifest", str(path), "--application-restore-evidence-out", str(application_out),
        "--verify-command", *command,
    ]
    for flag, value in (("--expected-commit", source["commit"]), ("--expected-tree", source["tree"]),
                        ("--expected-source-archive-sha256", source["archive_sha256"]),
                        ("--expected-canonical-snapshot-sha256", canonical_sha)):
        args[args.index(flag) + 1] = value
    return args, path, payload


@pytest.mark.parametrize("release_version", mod.CURRENT_RESTORE_VERSIONS)
def test_explicit_current_plan_pins_parent_provenance_and_verifier_release(tmp_path, release_version):
    args, _, _ = _staging_request(tmp_path, release_version)
    assert mod.main(args, runner=_no_external_calls, stdout=StringIO(), environ={}) == 0
    receipt = json.loads((tmp_path / "restore.json").read_text())
    assert receipt["binding"]["release_version"] == release_version
    assert receipt["status"] == "planned"
    assert receipt["staging_binding"]["external_assertions_verified"] is False
    preflight = receipt["staging_binding"]["product_preflight"]
    assert preflight["release_version"] == release_version
    assert preflight["business_table_manifest"]["migration_last"] == "086"
    assert len(preflight["business_identity"]) == 11
    assert preflight["business_identity"]["source_archive_sha256"] == receipt["binding"]["source_archive_sha256"]
    assert preflight["expected_manifest_sha256"] == hashlib.sha256((tmp_path / "expected.json").read_bytes()).hexdigest()


@pytest.mark.parametrize("mutation", ["missing", "wrong"])
@pytest.mark.parametrize("release_version", mod.CURRENT_RESTORE_VERSIONS)
def test_current_staging_verifier_requires_exact_rehearsal_mode_before_external_calls(tmp_path, mutation, release_version):
    args, _, _ = _staging_request(tmp_path, release_version)
    index = args.index("--migration-rehearsal")
    if mutation == "missing":
        del args[index:index + 2]
    else:
        args[index + 1] = "first-apply"
    assert mod.main(args, runner=_no_external_calls, stdout=StringIO(), environ={}) != 0


@pytest.mark.parametrize("mutation", [None, "unexecuted", "missing_execution", "legacy_release",
    "other_current_release", "source_mismatch", "canonical_mismatch", "runtime_mismatch", "rollback_missing", "wrong_target", "child_failed",
    "unverified_status", "missing_rehearsal"])
@pytest.mark.parametrize("release_version", mod.CURRENT_RESTORE_VERSIONS)
def test_current_terminal_receipt_cannot_promote_legacy_or_unverified_restore(tmp_path, mutation, release_version):
    binding = {"release_version": release_version, "commit": COMMIT, "tree": TREE,
               "source_archive_sha256": SOURCE_ARCHIVE_SHA256,
               "canonical_snapshot_sha256": CANONICAL_SNAPSHOT_SHA256,
               "source_archive_path": str(tmp_path / "source.tar"),
               **{key: "1" * 64 for key in ("migration_ledger_hash", "fixture_manifest_sha256",
                   "runtime_manifest_sha256", "oracle_profile_hash", "database_fingerprint")}}
    receipt = json.loads(APPLICATION_RESTORE_OUTPUT)
    receipt.update({"execution_performed": True, "binding": dict(binding),
        "migration_rehearsal": "current-snapshot-086",
        "target": {"database": "costflow_staging_unit0001", "transport": "loopback", "same_instance": True},
        "child_outcomes": {"business_verify": {"returncode": 0}, "migration_rollback_reapply": {"returncode": 0}},
        "checks": {key: True for key in ("business_verify_passed", "migration_rollback_succeeded",
            "migration_reapply_succeeded", "migration_contract_pairs_equal", "same_instance")}})
    if mutation == "unexecuted":
        receipt["execution_performed"] = False
    elif mutation == "missing_execution":
        receipt.pop("execution_performed")
    elif mutation == "legacy_release":
        receipt["binding"]["release_version"] = "2.2.2"
    elif mutation == "other_current_release":
        receipt["binding"]["release_version"] = next(v for v in mod.CURRENT_RESTORE_VERSIONS if v != release_version)
    elif mutation == "source_mismatch":
        receipt["binding"]["commit"] = "0" * 40
    elif mutation == "canonical_mismatch":
        receipt["binding"]["canonical_snapshot_sha256"] = "0" * 64
    elif mutation == "runtime_mismatch":
        receipt["binding"]["runtime_manifest_sha256"] = "0" * 64
    elif mutation == "rollback_missing":
        receipt["checks"].pop("migration_rollback_succeeded")
    elif mutation == "wrong_target":
        receipt["target"]["database"] = "production"
    elif mutation == "child_failed":
        receipt["child_outcomes"]["business_verify"]["returncode"] = 3
    elif mutation == "unverified_status":
        receipt["acceptance_status"] = "UNVERIFIED"
    elif mutation == "missing_rehearsal":
        receipt.pop("migration_rehearsal")
    raw = json.dumps(receipt)
    path = tmp_path / "terminal.json"
    path.write_text(raw)
    if mutation is None:
        assert mod._validate_application_restore_evidence(raw, output=path,
            expected_binding=binding, expected_database="costflow_staging_unit0001")["artifact_bytes"] == len(raw)
    else:
        with pytest.raises(mod.RestoreFailure, match="current_application_restore_binding_unverified"):
            mod._validate_application_restore_evidence(raw, output=path,
                expected_binding=binding, expected_database="costflow_staging_unit0001")


def _no_external_calls(*_args, **_kwargs):
    raise AssertionError("binding failures and plan mode must not invoke Docker or gates")


@pytest.mark.parametrize("mutation", ["old_product", "source", "archive", "canonical",
                                     "producer", "missing_expected", "old_schema"])
@pytest.mark.parametrize("apply", [False, True])
def test_rc_product_inputs_fail_before_any_docker_or_restore(tmp_path, mutation, apply):
    from test_phase9_restore_business_verify import _manifest_payload

    args, _, _ = _staging_request(tmp_path, "2.4.7-rc.1")
    if mutation == "old_product":
        for name in ("scenario.json", "gate.json"):
            path = tmp_path / name
            data = json.loads(path.read_text())
            data["release_identity"]["release_version"] = "2.4.6"
            path.write_text(json.dumps(data))
    elif mutation in {"source", "archive", "canonical"}:
        path = tmp_path / "scenario.json"
        data = json.loads(path.read_text())
        field = {"source": "commit", "archive": "source_archive_sha256",
                 "canonical": "canonical_snapshot_sha256"}[mutation]
        data["release_identity"][field] = "0" * (40 if mutation == "source" else 64)
        path.write_text(json.dumps(data))
    elif mutation == "producer":
        (tmp_path / "runtime_manifest.json").write_text("tampered")
    elif mutation == "missing_expected":
        (tmp_path / "expected.json").unlink()
    else:
        (tmp_path / "expected.json").write_text(json.dumps(_manifest_payload("2.2.2")))
    if apply:
        args.insert(args.index("--verify-command"), "--apply")
    assert mod.main(args, runner=_no_external_calls, stdout=StringIO(), environ={}) == 2
    receipt = json.loads((tmp_path / "restore.json").read_text())
    assert receipt["error_code"] == "staging_verifier_product_inputs_invalid"
    assert receipt["cleanup"]["status"] == "not_needed"


@pytest.mark.parametrize("mutation", ["changed", "missing", "added", "renamed", "crlf"])
def test_rc_full_sql_catalog_checked_before_restore(tmp_path, monkeypatch, mutation):
    import shutil

    args, _, _ = _staging_request(tmp_path, "2.4.7-rc.1")
    source = tmp_path / "source"
    sql = source / "business_api/sql"
    shutil.copytree(ROOT / "business_api/sql", sql)
    gate = source / "scripts/phase9_application_restore_gate.py"
    gate.parent.mkdir()
    gate.write_text("# path assertion only; no child executes\n")
    args[args.index("--verify-command") + 2] = str(gate)
    monkeypatch.setattr(mod, "ROOT", source)
    path = sorted(sql.glob("013_*.sql"))[0]
    if mutation == "changed":
        path.write_text(path.read_text() + "\n-- unreviewed\n")
    elif mutation == "missing":
        path.unlink()
    elif mutation == "added":
        (sql / "unreviewed.sql").write_text("select 1;\n")
    elif mutation == "renamed":
        path.rename(path.with_name("013_unreviewed.sql"))
    else:
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    result = mod.main(args, runner=_no_external_calls, stdout=StringIO(), environ={})
    receipt = json.loads((tmp_path / "restore.json").read_text())
    assert result == (0 if mutation == "crlf" else 2)
    if mutation != "crlf":
        assert receipt["error_code"] == "staging_verifier_product_inputs_invalid"


@pytest.mark.parametrize("release_version", mod.CURRENT_RESTORE_VERSIONS)
def test_current_mocked_complete_dump_carries_all_identity_fields_and_cleanup(tmp_path, monkeypatch, release_version):
    args, _, staging = _staging_request(tmp_path, release_version)
    args.insert(0, "--apply")
    identity = json.loads((tmp_path / "scenario.json").read_text())["release_identity"]
    terminal = json.loads(APPLICATION_RESTORE_OUTPUT)
    terminal.update({"execution_performed": True, "binding": identity,
        "migration_rehearsal": "current-snapshot-086",
        "target": {"database": staging["target"]["database"], "transport": "loopback", "same_instance": True},
        "child_outcomes": {"business_verify": {"returncode": 0}, "migration_rollback_reapply": {"returncode": 0}},
        "checks": {key: True for key in ("business_verify_passed", "migration_rollback_succeeded",
            "migration_reapply_succeeded", "migration_contract_pairs_equal", "same_instance")}})
    raw = json.dumps(terminal)
    fake = SuccessfulDocker(dump_sha256=args[args.index("--expected-sha256") + 1],
        metadata={"server_version": "15.8", "server_version_num": 150008})

    def runner(command, **kwargs):
        if command[0] == sys.executable:
            assert any("pg_restore" in argv for argv, _ in fake.calls)
            assert command[command.index("--release-version") + 1] == release_version
            (tmp_path / "application.json").write_text(raw)
            return _completed(command, stdout=raw)
        assert command[:3] == ["docker", "--host", "unix:///var/run/docker.sock"]
        return fake(["docker", *command[3:]], **kwargs)

    assert _run_portability(args, runner, monkeypatch) == 0
    receipt = json.loads((tmp_path / "restore.json").read_text())
    assert receipt["status"] == receipt["cleanup"]["status"] == "passed"
    assert {key: receipt["binding"][key] for key in identity} == identity
    assert receipt["staging_binding"]["external_assertions_verified"] is False


def test_staging_plan_binds_relative_backup_and_approval_without_execution(tmp_path):
    args, _, _ = _staging_request(tmp_path)
    assert mod.main(args, runner=_no_external_calls, stdout=StringIO(), environ={}) == 0
    result = json.loads((tmp_path / "restore.json").read_text())
    assert result["status"] == "planned"
    assert result["staging_binding"]["external_assertions_verified"] is False
    assert result["staging_binding"]["postgres_version"] == "15.8"


@pytest.mark.parametrize("case", ["valid", "oracle_drift", "dump_drift"])
def test_recovery_coverage_binds_current_restore_before_any_docker_call(tmp_path, case):
    args, _path, _payload = _staging_request(tmp_path, release_version="2.4.6")
    data = json.loads((ROOT / "docs/recovery_coverage_manifest.template.json").read_text())
    data["source_fingerprint_sha256"] = "2" * 64
    now = datetime.now(UTC)
    data["capture"].update(
        started_at=(now - timedelta(minutes=5)).isoformat(),
        completed_at=now.isoformat(),
        all_writers_quiesced=True,
        scope_inventory_sha256="1" * 64,
        quiescence_readback_sha256="2" * 64,
    )
    for group in (data["databases"], data["components"]):
        for descriptor in group.values():
            descriptor.update(sha256="3" * 64, bytes=100, readback_verified=True)
    data["databases"]["postgres"]["sha256"] = args[args.index("--expected-sha256") + 1]
    expected = tmp_path / "expected.json"
    oracle_digest = hashlib.sha256(expected.read_bytes()).hexdigest()
    data["components"]["business_oracle"]["sha256"] = oracle_digest
    data["oracle"].update(
        independently_captured=True,
        canonical_snapshot_sha256=args[args.index("--expected-canonical-snapshot-sha256") + 1],
        business_manifest_sha256=oracle_digest,
    )
    for service in data["services"].values():
        service.update(reference=IMAGE, image_id=IMAGE_ID)
    data["private_transfer"].update(
        destination="existing_onedrive",
        owner_selection_sha256="4" * 64,
        client_side_encrypted=True,
        separate_key_custody=True,
        ciphertext={"sha256": "5" * 64, "bytes": 100, "readback_verified": True},
    )
    data["retention"].update(
        existing_policy_sha256="6" * 64, max_bytes=1000, max_days=7, quota_verified=True
    )
    if case == "oracle_drift":
        expected.write_text('{"changed":true}')
    elif case == "dump_drift":
        data["databases"]["postgres"]["sha256"] = "7" * 64
    coverage_path = tmp_path / "coverage.json"
    coverage_path.write_text(json.dumps(data))
    position = args.index("--verify-command")
    args[position:position] = [
        "--recovery-coverage-manifest",
        str(coverage_path),
        "--expected-recovery-coverage-sha256",
        hashlib.sha256(coverage_path.read_bytes()).hexdigest(),
    ]
    result = mod.main(args, runner=_no_external_calls, stdout=StringIO(), environ={})
    report = json.loads((tmp_path / "restore.json").read_text())
    if case == "valid":
        assert result == 0 and report["status"] == "planned"
        assert report["recovery_coverage"]["production_restore_accepted"] is False
    else:
        assert result == 2
        assert report["error_code"] == (
            "staging_verifier_product_inputs_invalid" if case == "oracle_drift" else "recovery_dump"
        )


@pytest.mark.parametrize("change,code", [
    ("production", "environment"), ("same_target", "distinct_target"),
    ("production_database", "database"), ("backup_tamper", "backup_provenance_sha256"),
    ("approval_tamper", "approval_sha256"), ("path_escape", "backup_provenance"),
    ("floating_image", "image"), ("missing_identity", "source_identity"),
    ("secret_field", "manifest_shape"), ("stale_backup", "backup_stale"),
])
def test_staging_binding_rejections_precede_external_calls(tmp_path, change, code):
    args, path, data = _staging_request(tmp_path)
    if change == "production":
        data["environment"] = "production"
    elif change == "same_target":
        data["target"]["fingerprint_sha256"] = "2" * 64
    elif change == "production_database":
        data["target"]["database"] = "business"
    elif change == "backup_tamper":
        (tmp_path / "backup.json").write_text("tampered")
    elif change == "approval_tamper":
        (tmp_path / "approval.json").write_text("tampered")
    elif change == "path_escape":
        data["backup_provenance"]["path"] = "../backup.json"
    elif change == "floating_image":
        data["image"] = "postgres:15.8"
    elif change == "missing_identity":
        data["source"]["commit"] = ""
    elif change == "secret_field":
        data["password"] = "SENTINEL_DO_NOT_LOG"
    elif change == "stale_backup":
        backup_path = tmp_path / "backup.json"
        backup = json.loads(backup_path.read_text())
        backup["completed_at"] = (datetime.now(UTC) - timedelta(hours=27)).isoformat()
        backup_path.write_text(json.dumps(backup))
        data["backup_provenance"]["sha256"] = hashlib.sha256(backup_path.read_bytes()).hexdigest()
    path.write_text(json.dumps(data))
    assert mod.main(args, runner=_no_external_calls, stdout=StringIO(), environ={}) == 2
    output = (tmp_path / "restore.json").read_text()
    assert json.loads(output)["error_code"] == "staging_" + code
    assert "SENTINEL_DO_NOT_LOG" not in output


@pytest.mark.parametrize("option", ["--no-owner", "--no-acl"])
def test_staging_cannot_weaken_owner_acl_preservation(tmp_path, option):
    args, _, _ = _staging_request(tmp_path)
    args.insert(0, option)
    assert mod.main(args, runner=_no_external_calls, stdout=StringIO(), environ={}) == 2


@pytest.mark.parametrize("name", ["DOCKER_HOST", "DOCKER_CONTEXT", "PGSERVICE", "PGHOSTADDR", "PGOPTIONS"])
def test_staging_rejects_inherited_alternate_routing(tmp_path, name):
    args, _, _ = _staging_request(tmp_path)
    assert mod.main(args, runner=_no_external_calls, stdout=StringIO(),
                    environ={name: "SENTINEL_DO_NOT_LOG"}) == 2
    assert json.loads((tmp_path / "restore.json").read_text())["error_code"] == "staging_alternate_routing_forbidden"


def test_staging_rejects_arbitrary_verifier_and_existing_evidence(tmp_path):
    args, _, _ = _staging_request(tmp_path)
    args[args.index("--verify-command") + 2] = "unreviewed.py"
    assert mod.main(args, runner=_no_external_calls, stdout=StringIO(), environ={}) == 2
    original = (tmp_path / "restore.json").read_bytes()
    assert mod.main(args, runner=_no_external_calls, stdout=StringIO(), environ={}) == 2
    assert (tmp_path / "restore.json").read_bytes() == original


def test_staging_wrong_postgres_version_fails_and_cleans_owned_container(tmp_path):
    args, _, _ = _staging_request(tmp_path)
    args.insert(0, "--apply")
    digest = hashlib.sha256((tmp_path / "production.dump").read_bytes()).hexdigest()
    fake = SuccessfulDocker(dump_sha256=digest, metadata={"server_version": "16.0"})

    def runner(command, **kwargs):
        assert command[:3] == ["docker", "--host", "unix:///var/run/docker.sock"]
        return fake(["docker", *command[3:]], **kwargs)

    assert mod.main(args, runner=runner, run_id_factory=lambda: RUN_ID,
                    sleeper=lambda _: None, stdout=StringIO(), environ={}) != 0
    result = json.loads((tmp_path / "restore.json").read_text())
    assert result["error_code"] == "staging_postgres_version_mismatch"
    assert result["cleanup"]["status"] == "passed"
    assert not any("pg_restore" in command for command, _ in fake.calls)


@pytest.mark.parametrize("artifact_newlines,expected_code", [("lf", 0), ("crlf", 2)])
def test_staging_mocked_apply_retains_gate_and_owner_cleanup(tmp_path, artifact_newlines, expected_code):
    args, _, _ = _staging_request(tmp_path)
    args.insert(0, "--apply")
    digest = hashlib.sha256((tmp_path / "production.dump").read_bytes()).hexdigest()
    fake = SuccessfulDocker(dump_sha256=digest, metadata={
        "server_version": "15.8 (Debian packaging)", "server_version_num": 150008,
    })

    def runner(command, **kwargs):
        if command[0] == "docker":
            assert command[:3] == ["docker", "--host", "unix:///var/run/docker.sock"]
            return fake(["docker", *command[3:]], **kwargs)
        assert command[1] == str(ROOT / "scripts/phase9_application_restore_gate.py")
        assert kwargs["env"]["PGDATABASE"] == "costflow_staging_unit0001"
        artifact = APPLICATION_RESTORE_OUTPUT.encode("utf-8")
        if artifact_newlines == "crlf":
            artifact = artifact.replace(b"\n", b"\r\n")
        (tmp_path / "application.json").write_bytes(artifact)
        return _completed(command, APPLICATION_RESTORE_OUTPUT)

    code = mod.main(args, runner=runner, run_id_factory=lambda: RUN_ID,
                    sleeper=lambda _: None, stdout=StringIO(), environ={})
    result = json.loads((tmp_path / "restore.json").read_text())
    assert code == expected_code, result.get("error_code")
    if expected_code == 0:
        assert result["verification"]["status"] == "passed"
    else:
        assert result["status"] == "failed"
        assert result["error_code"] == "application_restore_evidence_mismatch"
    assert result["cleanup"]["status"] == "passed"
    assert result["restore"]["preserve_owner"] is True
    assert result["restore"]["preserve_acl"] is True


@pytest.mark.parametrize("flag,value", [
    ("--expected-database", "production"), ("--expected-commit", "0" * 40),
    ("--expected-tree", "0" * 40), ("--expected-source-archive-sha256", "0" * 64),
    ("--json-out", "other.json"),
])
def test_staging_rejects_child_gate_identity_drift(tmp_path, flag, value):
    args, _, _ = _staging_request(tmp_path)
    start = args.index("--verify-command")
    args[args.index(flag, start) + 1] = value
    assert mod.main(args, runner=_no_external_calls, stdout=StringIO(), environ={}) == 2


def test_staging_missing_provenance_and_symlink_cannot_execute(tmp_path):
    args, path, _ = _staging_request(tmp_path)
    backup = tmp_path / "backup.json"
    outside = tmp_path.parent / (tmp_path.name + "-private.json")
    outside.write_bytes(backup.read_bytes())
    backup.unlink()
    backup.symlink_to(outside)
    assert mod.main(args, runner=_no_external_calls, stdout=StringIO(), environ={}) == 2
    assert json.loads((tmp_path / "restore.json").read_text())["error_code"] == "staging_backup_provenance"
    args[args.index("--json-out") + 1] = str(tmp_path / "missing.json")
    args[args.index("--staging-manifest") + 1] = str(path.parent / "not-present.json")
    assert mod.main(args, runner=_no_external_calls, stdout=StringIO(), environ={}) == 2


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
    assert evidence["binding"] == {
        "release_version": "2.2.2",
        "commit": COMMIT,
        "tree": TREE,
        "source_archive_sha256": SOURCE_ARCHIVE_SHA256,
        "canonical_snapshot_sha256": CANONICAL_SNAPSHOT_SHA256,
        "active_source_count": 30_685,
    }
    assert evidence["dump"]["actual_sha256"] == dump_sha256
    assert evidence["container"]["name"] == f"costflow-restore-{RUN_ID}"
    assert evidence["restore"]["preserve_owner"] is True
    assert evidence["restore"]["preserve_acl"] is True
    assert evidence["runtime_requirements"]["status"] == "not_requested"
    assert "secret" not in json.dumps(evidence).lower()


@pytest.mark.parametrize(
    "option,value",
    [("--memory-mib", "0"), ("--memory-mib", "2049"), ("--cpus", "0"), ("--cpus", "3")],
)
def test_invalid_restore_resource_budget_stops_before_docker(tmp_path, option, value):
    dump, digest = _dump(tmp_path)
    output = tmp_path / "budget.json"
    assert (
        mod.main(
            [*_main_args(dump, digest, output), option, value],
            runner=_no_external_calls,
            stdout=StringIO(),
        )
        == 2
    )
    assert json.loads(output.read_text())["error_code"] == "resource_budget_invalid"


@pytest.mark.parametrize(
    "limits",
    [
        "0|0|0|0|json-file|2m|1",
        "1073741824|2147483648|1000000000|256|json-file|2m|1",
        "1073741824|1073741824|1000000000|256|json-file|10m|3",
    ],
)
def test_restore_resource_drift_prevents_restore_and_cleans_owned_container(tmp_path, limits):
    dump, digest = _dump(tmp_path)
    output = tmp_path / "budget.json"
    base = SuccessfulDocker(dump_sha256=digest)

    def runner(command, **kwargs):
        if command[:4] == ["docker", "inspect", "--format", mod.RESOURCE_FORMAT]:
            base.calls.append((command, kwargs))
            return _completed(command, limits)
        return base(command, **kwargs)

    assert (
        mod.main(
            [*_main_args(dump, digest, output), "--apply"],
            runner=runner,
            run_id_factory=lambda: RUN_ID,
            stdout=StringIO(),
        )
        == 2
    )
    report = json.loads(output.read_text())
    assert report["error_code"] == "container_resource_limits_mismatch"
    assert report["cleanup"]["status"] == "passed"
    assert not any("pg_restore" in argv for argv, _ in base.calls)


def test_explicit_restore_resource_caps_are_enforced_and_read_back(tmp_path):
    dump, digest = _dump(tmp_path)
    output = tmp_path / "budget.json"
    runner = SuccessfulDocker(dump_sha256=digest)
    assert (
        mod.main(
            [*_main_args(dump, digest, output), "--apply", "--memory-mib", "1536", "--cpus", "2"],
            runner=runner,
            run_id_factory=lambda: RUN_ID,
            sleeper=lambda _: None,
            stdout=StringIO(),
        )
        == 0
    )
    budget = json.loads(output.read_text())["resource_budget"]
    assert budget["memory_mib"] == 1536 and budget["cpus"] == 2
    assert budget["runtime_verified"] is True and budget["host_headroom_verified"] is False
    creation = next(argv for argv, _ in runner.calls if argv[:2] == ["docker", "run"])
    for option, value in (
        ("--memory", "1536m"),
        ("--memory-swap", "1536m"),
        ("--cpus", "2"),
        ("--pids-limit", "256"),
        ("--log-driver", "json-file"),
    ):
        assert creation[creation.index(option) + 1] == value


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


def test_invalid_source_binding_fails_before_docker(tmp_path: Path) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    json_out = tmp_path / "failed-binding.json"
    args = _main_args(dump_path, dump_sha256, json_out)
    args[args.index("--expected-tree") + 1] = "not-a-tree"
    calls: list[list[str]] = []

    result = mod.main(
        args,
        runner=lambda command, **_kwargs: calls.append(command),
        run_id_factory=lambda: RUN_ID,
        stdout=StringIO(),
    )

    assert result == 2
    assert calls == []
    evidence = json.loads(json_out.read_text(encoding="utf-8"))
    assert evidence["error_code"] == "binding_tree_invalid"


def test_application_restore_evidence_path_is_immutable_and_never_overwritten(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    verification_out = tmp_path / "business-restore-verify.json"
    verification_out.write_text("existing immutable evidence", encoding="utf-8")
    calls: list[list[str]] = []

    result = mod.main(
        [
            *_main_args(dump_path, dump_sha256, tmp_path / "failed.json"),
            "--apply",
            "--application-restore-evidence-out",
            str(verification_out),
            "--verify-command",
            "python",
            "verify_restore.py",
        ],
        runner=lambda command, **_kwargs: calls.append(command),
        run_id_factory=lambda: RUN_ID,
        stdout=StringIO(),
    )

    assert result == 2
    assert calls == []
    assert verification_out.read_text(encoding="utf-8") == "existing immutable evidence"
    evidence = json.loads((tmp_path / "failed.json").read_text(encoding="utf-8"))
    assert evidence["error_code"] == "application_restore_evidence_exists"


def test_application_restore_evidence_cannot_alias_restore_manifest(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    shared_out = tmp_path / "shared-output.json"
    calls: list[list[str]] = []

    result = mod.main(
        [
            *_main_args(dump_path, dump_sha256, shared_out),
            "--apply",
            "--application-restore-evidence-out",
            str(shared_out),
            "--verify-command",
            "python",
            "verify_restore.py",
        ],
        runner=lambda command, **_kwargs: calls.append(command),
        run_id_factory=lambda: RUN_ID,
        stdout=StringIO(),
    )

    assert result == 2
    assert calls == []
    evidence = json.loads(shared_out.read_text(encoding="utf-8"))
    assert evidence["error_code"] == "application_restore_evidence_path_conflict"


def test_apply_preserves_owner_acl_uses_loopback_and_cleans_verified_container(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    json_out = tmp_path / "result.json"
    verification_out = tmp_path / "business-restore-verify.json"
    runner = SuccessfulDocker(dump_sha256=dump_sha256)

    result = mod.main(
        [
            *_main_args(dump_path, dump_sha256, json_out),
            "--apply",
            "--application-restore-evidence-out",
            str(verification_out),
            "--verify-command",
            "python",
            "verify_restore.py",
            "--json-out",
            str(verification_out),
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
    assert evidence["restore"]["platform_event_triggers_suspended"] == 6
    assert evidence["restore"]["platform_event_triggers_total"] == 6
    assert evidence["restore"]["platform_event_triggers_disabled"] == 0
    assert evidence["verification"]["returncode"] == 0
    assert verification_out.read_text(encoding="utf-8") == APPLICATION_RESTORE_OUTPUT
    assert evidence["verification"]["artifact_bytes"] == verification_out.stat().st_size
    assert (
        evidence["verification"]["artifact_sha256"]
        == hashlib.sha256(verification_out.read_bytes()).hexdigest()
    )
    assert evidence["cleanup"]["status"] == "passed"
    assert evidence["metadata"]["table_count"] == 43
    assert evidence["container"]["readiness"]["final_server_ready"] is True

    commands = [command for command, _kwargs in runner.calls]
    docker_run = next(command for command in commands if command[:2] == ["docker", "run"])
    assert ["--publish", "127.0.0.1::5432"] == docker_run[
        docker_run.index("--publish") : docker_run.index("--publish") + 2
    ]
    assert (
        f"type=bind,source={dump_path.resolve()},target=/restore/input.dump,readonly" in docker_run
    )
    assert "costflow-222-server-pg" not in json.dumps(commands)
    restore = next(command for command in commands if "pg_restore" in command)
    init_log = next(
        command for command in commands if command[:4] == ["docker", "logs", "--tail", "200"]
    )
    assert commands.index(init_log) < commands.index(restore)
    assert restore[restore.index("-U") : restore.index("-U") + 2] == [
        "-U",
        "supabase_admin",
    ]
    assert "--clean" not in restore
    assert "--if-exists" not in restore
    assert "--no-owner" not in restore
    assert "--no-acl" not in restore
    createdb = next(command for command in commands if "createdb" in command)
    assert createdb[-1] == "costflow_restore"
    assert "--template=template0" in createdb
    assert "--owner=supabase_admin" in createdb
    assert commands[-1] == ["docker", "rm", "--force", CONTAINER_ID]
    rendered = json_out.read_text(encoding="utf-8")
    assert SECRET not in rendered
    assert SECRET not in json.dumps(commands)


def test_apply_fails_if_application_gate_does_not_publish_exact_stdout_artifact(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    verification_out = tmp_path / "application-restore.json"
    runner = SuccessfulDocker(
        dump_sha256=dump_sha256,
        verification_artifact=APPLICATION_RESTORE_OUTPUT.replace('"ready":true', '"ready":false'),
    )

    result = mod.main(
        [
            *_main_args(dump_path, dump_sha256, tmp_path / "result.json"),
            "--apply",
            "--application-restore-evidence-out",
            str(verification_out),
            "--verify-command",
            "python",
            "verify_restore.py",
            "--json-out",
            str(verification_out),
        ],
        runner=runner,
        run_id_factory=lambda: RUN_ID,
        secret_factory=lambda: SECRET,
        sleeper=lambda _seconds: None,
        stdout=StringIO(),
    )

    assert result == 2
    evidence = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert evidence["error_code"] == "application_restore_evidence_mismatch"
    assert evidence["cleanup"]["status"] == "passed"


def test_restore_health_probe_cannot_outlive_its_shell(tmp_path: Path) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    runner = SuccessfulDocker(dump_sha256=dump_sha256)
    mod._create_container(
        runner=runner,
        dump_path=dump_path,
        dump_sha256=dump_sha256,
        image=IMAGE,
        container_name=runner.container_name,
        run_id=RUN_ID,
        password=SECRET,
        timeout=30,
    )
    command = runner.calls[0][0]
    probe = shlex.split(command[command.index("--health-cmd") + 1])
    assert probe[:2] == ["exec", "pg_isready"]
    inner_timeout = float(probe[probe.index("-t") + 1])
    outer_timeout = command[command.index("--health-timeout") + 1]
    assert outer_timeout.endswith("s")
    assert 0 < inner_timeout < float(outer_timeout[:-1])
    assert "--no-healthcheck" not in command


def test_explicit_no_owner_and_no_acl_flags_are_forwarded(tmp_path: Path) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    runner = SuccessfulDocker(dump_sha256=dump_sha256)

    result = mod.main(
        [
            *_main_args(dump_path, dump_sha256, tmp_path / "result.json"),
            "--apply",
            "--no-owner",
            "--no-acl",
            "--schema",
            "public",
            "--schema",
            "auth",
            "--ensure-login-least-privilege-role",
            "costflow_business",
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
    schema_args = [
        restore[index + 1] for index, argument in enumerate(restore) if argument == "--schema"
    ]
    assert schema_args == ["public", "auth"]
    evidence = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert evidence["restore"]["schemas"] == ["public", "auth"]
    assert evidence["restore"]["required_login_least_privilege_roles"] == [
        {"role": "costflow_business", "verified": True}
    ]


def test_apply_creates_nologin_owner_placeholders_before_preserve_owner_restore(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    runner = SuccessfulDocker(dump_sha256=dump_sha256)
    owner_roles = [
        "supabase_auth_admin",
        "supabase_functions_admin",
        "supabase_realtime_admin",
        "supabase_storage_admin",
    ]
    role_args = [
        argument for role in owner_roles for argument in ("--ensure-nologin-owner-role", role)
    ]

    result = mod.main(
        [
            *_main_args(dump_path, dump_sha256, tmp_path / "result.json"),
            "--apply",
            *role_args,
        ],
        runner=runner,
        run_id_factory=lambda: RUN_ID,
        secret_factory=lambda: SECRET,
        sleeper=lambda _seconds: None,
        stdout=StringIO(),
    )

    assert result == 0
    commands = [command for command, _kwargs in runner.calls]
    restore_index = next(index for index, command in enumerate(commands) if "pg_restore" in command)
    role_commands = [
        command
        for command in commands[:restore_index]
        if " nologin nosuperuser " in command[-1].lower()
    ]
    assert len(role_commands) == 4
    for role, command in zip(owner_roles, role_commands, strict=True):
        sql = command[-1].lower()
        assert f"alter role {role} nologin" in sql
        assert f"create role {role} nologin" in sql
        assert "nosuperuser nocreatedb nocreaterole noreplication nobypassrls" in sql

    evidence = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert evidence["restore"]["required_nologin_owner_roles"] == [
        {"role": role, "verified": True} for role in owner_roles
    ]
    assert evidence["restore"]["required_login_least_privilege_roles"] == []


def test_apply_creates_and_verifies_required_schema_before_filtered_restore(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    runner = SuccessfulDocker(dump_sha256=dump_sha256)

    result = mod.main(
        [
            *_main_args(dump_path, dump_sha256, tmp_path / "result.json"),
            "--apply",
            "--schema",
            "public",
            "--schema",
            "auth",
            "--ensure-restore-schema",
            "auth",
        ],
        runner=runner,
        run_id_factory=lambda: RUN_ID,
        secret_factory=lambda: SECRET,
        sleeper=lambda _seconds: None,
        stdout=StringIO(),
    )

    assert result == 0
    commands = [command for command, _kwargs in runner.calls]
    createdb_index = next(index for index, command in enumerate(commands) if "createdb" in command)
    schema_index = next(
        index
        for index, command in enumerate(commands)
        if "create schema if not exists auth" in command[-1].lower()
    )
    restore_index = next(index for index, command in enumerate(commands) if "pg_restore" in command)
    assert createdb_index < schema_index < restore_index
    schema_command = commands[schema_index]
    assert schema_command[schema_command.index("-d") + 1] == "costflow_restore"
    assert "authorization supabase_admin" in schema_command[-1].lower()
    assert "create table auth.users (id uuid);" in schema_command[-1].lower()
    assert "create table auth.mfa_factors" in schema_command[-1].lower()
    assert "user_id uuid" in schema_command[-1].lower()
    assert "factor_type text" in schema_command[-1].lower()
    assert "status text" in schema_command[-1].lower()
    assert runner.container_environment.splitlines() == [
        "POSTGRES_USER=supabase_admin",
        "POSTGRES_DB=postgres",
        f"POSTGRES_PASSWORD={SECRET}",
        f"PGPASSWORD={SECRET}",
    ]
    role_commands = [
        command
        for command in commands
        if command[:3] == ["docker", "exec", CONTAINER_ID]
        and ("pg_isready" in command or "psql" in command)
    ]
    assert role_commands
    assert all(command[command.index("-U") + 1] == "supabase_admin" for command in role_commands)

    evidence = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert evidence["restore"]["required_restore_schemas"] == [
        {"schema": "auth", "owner": "supabase_admin", "verified": True}
    ]


def test_required_restore_schema_identifier_is_validated_before_docker(
    tmp_path: Path,
) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    calls: list[list[str]] = []
    json_out = tmp_path / "invalid-schema.json"

    result = mod.main(
        [
            *_main_args(dump_path, dump_sha256, json_out),
            "--apply",
            "--ensure-restore-schema",
            "auth;drop-schema",
        ],
        runner=lambda command, **_kwargs: calls.append(command),
        run_id_factory=lambda: RUN_ID,
        stdout=StringIO(),
    )

    assert result == 2
    assert calls == []
    evidence = json.loads(json_out.read_text(encoding="utf-8"))
    assert evidence["error_code"] == "required_restore_schema_name_invalid"


def test_public_schema_accepts_existing_platform_owner() -> None:
    calls: list[list[str]] = []

    def runner(command: list[str], **_kwargs: Any):
        calls.append(command)
        return _completed(command, "postgres\n")

    result = mod._ensure_restore_schemas(
        runner=runner,
        container_id="real-path-container",
        database="costflow_restore",
        schemas=["public"],
        timeout=30,
    )

    assert result == [{"schema": "public", "owner": "postgres", "verified": True}]
    assert len(calls) == 1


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
                "|".join((CONTAINER_ID, "/wrong-name", IMAGE_ID, RUN_ID, dump_sha256)) + "\n",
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
        if command[:3] == ["docker", "rm", "--force"]:
            before_cleanup = json.loads(json_out.read_text(encoding="utf-8"))
            assert before_cleanup["error_code"] == "restore_failed"
            assert before_cleanup["cleanup"]["status"] == "pending"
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
    assert evidence["restore"]["diagnostic_code"] == "unclassified"
    assert evidence["container"]["server_diagnostic_code"] == "segmentation_fault"
    assert "private_db" not in json.dumps(evidence)
    assert 'database "<redacted>" failed' in evidence["container"]["server_diagnostic_summary"]
    assert evidence["cleanup"]["status"] == "passed"
    assert "restore failed" not in json.dumps(evidence)


def test_restore_failure_records_only_a_sanitized_diagnostic_code(tmp_path: Path) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    json_out = tmp_path / "failed.json"
    base = SuccessfulDocker(dump_sha256=dump_sha256)

    def runner(command: list[str], **kwargs: Any):
        if "pg_restore" in command:
            base.calls.append((command, kwargs))
            return _completed(
                command,
                returncode=1,
                stderr='ERROR: role "private_role_name" does not exist',
            )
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
    evidence = json.loads(json_out.read_text(encoding="utf-8"))
    assert evidence["restore"]["diagnostic_code"] == "missing_role"
    rendered = json.dumps(evidence)
    assert "private_role_name" not in rendered


def test_structured_restore_error_keeps_only_a_redacted_headline(tmp_path: Path) -> None:
    dump_path, dump_sha256 = _dump(tmp_path)
    json_out = tmp_path / "failed.json"
    base = SuccessfulDocker(dump_sha256=dump_sha256)

    def runner(command: list[str], **kwargs: Any):
        if "pg_restore" in command:
            base.calls.append((command, kwargs))
            return _completed(
                command,
                returncode=1,
                stderr=(
                    "pg_restore: error: could not execute query: ERROR: "
                    'relation "private_table" does not exist\n'
                    'Command was: SELECT * FROM "private_table";'
                ),
            )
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
    evidence = json.loads(json_out.read_text(encoding="utf-8"))
    summary = evidence["restore"]["diagnostic_summary"]
    assert summary == (
        'pg_restore: error: could not execute query: ERROR: relation "<redacted>" does not exist'
    )
    assert "private_table" not in json.dumps(evidence)
    assert "Command was" not in summary


def _portability_fixture(tmp_path: Path):
    dump, digest = _dump(tmp_path)
    output = tmp_path / "runtime-requirements.json"
    fake = SuccessfulDocker(dump_sha256=digest)
    fake.metadata.update({
        "extensions": [{"name": "uuid-ossp", "version": "1.1", "schema": "extensions"}],
        "settings": {"TimeZone": "UTC", "shared_preload_libraries": '"pg_stat_statements", pgaudit'},
    })
    args = [
        *_main_args(dump, digest, output),
        "--require-extension", "uuid-ossp=1.1@extensions",
        "--require-setting", "TimeZone=UTC",
    ]
    return args, fake, output


def _run_portability(args, fake, monkeypatch):
    import socket

    def forbidden(*_args, **_kwargs):
        raise AssertionError("synthetic restore test must not connect or start a process")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    return mod.main(
        args, runner=fake, run_id_factory=lambda: RUN_ID,
        secret_factory=lambda: SECRET, sleeper=lambda _seconds: None,
        stdout=StringIO(), environ={},
    )


def test_portability_plan_preserves_fingerprints_without_runtime_claims(tmp_path, monkeypatch):
    args, fake, output = _portability_fixture(tmp_path)
    args.extend(["--require-setting", 'shared_preload_libraries="pg_stat_statements", pgaudit'])
    assert _run_portability(args, fake, monkeypatch) == 0
    evidence = json.loads(output.read_text())
    assert fake.calls == []
    assert evidence["dump"]["actual_sha256"] == evidence["dump"]["expected_sha256"]
    assert evidence["binding"]["source_archive_sha256"] == SOURCE_ARCHIVE_SHA256
    assert evidence["runtime_requirements"]["status"] == "pending"
    assert evidence["runtime_requirements"]["extensions"] == [
        {"name": "uuid-ossp", "version": "1.1", "schema": "extensions"},
    ]
    assert evidence["runtime_requirements"]["requirements_origin"] == "caller_supplied_not_source_verified"
    assert evidence["verification"]["status"] == "not_requested"


@pytest.mark.parametrize("option,value,code", [
    ("--require-extension", "uuid-ossp=1.1", "required_extension_invalid"),
    ("--require-extension", "uuid-ossp=1.1@bad;schema", "required_extension_invalid"),
    ("--require-extension", "bad;name=1.1@extensions", "required_extension_invalid"),
    ("--require-extension", "uuid-ossp=" + "x" * 65 + "@extensions", "required_extension_invalid"),
    ("--require-extension", "uuid-ossp=1.2@extensions", "required_extension_invalid"),
    ("--require-setting", "TimeZone=Europe/London", "required_setting_invalid"),
    ("--require-setting", "password=synthetic", "required_setting_invalid"),
    ("--require-setting", "TimeZone=", "required_setting_invalid"),
    ("--require-setting", "lc_collate=" + "x" * 257, "required_setting_invalid"),
    ("--require-setting", "lc_collate=bad\nvalue", "required_setting_invalid"),
    ("--require-setting", "lc_collate=bad\u2028value", "required_setting_invalid"),
])
def test_invalid_portability_requirements_fail_before_docker(tmp_path, monkeypatch, option, value, code):
    args, fake, output = _portability_fixture(tmp_path)
    args.extend(["--apply", option, value])
    assert _run_portability(args, fake, monkeypatch) == 2
    assert fake.calls == []
    assert json.loads(output.read_text())["error_code"] == code


def test_matching_runtime_requirements_do_not_imply_business_verification(tmp_path, monkeypatch):
    args, fake, output = _portability_fixture(tmp_path)
    args.extend(["--apply", "--require-setting", 'shared_preload_libraries="pg_stat_statements", pgaudit'])
    assert _run_portability(args, fake, monkeypatch) == 0
    evidence = json.loads(output.read_text())
    assert evidence["runtime_requirements"]["status"] == "passed"
    assert evidence["verification"]["status"] == "not_requested"
    assert evidence["cleanup"]["status"] == "passed"
    sql = next(command[-1] for command, _ in fake.calls if command[-1] == mod.METADATA_SQL)
    assert "uuid-ossp" not in sql
    assert "current_setting('TimeZone')" in sql
    assert "pg_extension" in sql


@pytest.mark.parametrize("requirements", [
    ["--require-extension", "uuid-ossp=1.1@extensions"],
    ["--require-setting", "shared_preload_libraries="],
])
def test_runtime_requirements_verify_only_requested_group(tmp_path, monkeypatch, requirements):
    args, fake, output = _portability_fixture(tmp_path)
    del args[-4:]
    fake.metadata["settings"]["shared_preload_libraries"] = ""
    args.extend(["--apply", *requirements])
    assert _run_portability(args, fake, monkeypatch) == 0
    evidence = json.loads(output.read_text())
    assert evidence["runtime_requirements"]["status"] == "passed"
    assert evidence["verification"]["status"] == "not_requested"
    group = "settings" if requirements[0] == "--require-extension" else "extensions"
    assert not evidence["runtime_requirements"][group]


@pytest.mark.parametrize("key,value,code", [
    ("extensions", [], "required_extension_missing"),
    ("extensions", [{"name": "uuid-ossp", "version": "1.2", "schema": "extensions"}], "required_extension_mismatch"),
    ("extensions", [{"name": "uuid-ossp", "version": "1.1", "schema": "public"}], "required_extension_mismatch"),
    ("settings", {}, "required_setting_missing"),
    ("settings", {"TimeZone": "Europe/London"}, "required_setting_mismatch"),
    ("extensions", None, "portability_metadata_invalid"),
    ("extensions", [{"name": "uuid-ossp", "version": 1, "schema": "extensions"}], "portability_metadata_invalid"),
    ("extensions", [{"name": "uuid-ossp", "version": "1.1", "schema": "extensions"}] * 2, "portability_metadata_invalid"),
    ("settings", {"TimeZone": {"private": "sentinel"}}, "portability_metadata_invalid"),
])
def test_runtime_drift_stops_before_business_and_cleans_only_owned_target(
    tmp_path, monkeypatch, key, value, code,
):
    args, fake, output = _portability_fixture(tmp_path)
    fake.metadata[key] = value
    args.extend([
        "--apply", "--verify-command", "python", "verify_restore.py",
        "--json-out", str(tmp_path / "business.json"),
    ])
    assert _run_portability(args, fake, monkeypatch) == 2
    evidence = json.loads(output.read_text())
    assert evidence["error_code"] == code
    assert evidence["status"] == "failed"
    assert evidence["verification"]["status"] == "pending"
    assert evidence["container"]["ownership_verified"] is True
    assert evidence["cleanup"]["status"] == "passed"
    assert not (tmp_path / "business.json").exists()
    assert not any(command[0] == "python" for command, _ in fake.calls)
    assert [command for command, _ in fake.calls if command[:2] == ["docker", "rm"]] == [
        ["docker", "rm", "--force", CONTAINER_ID],
    ]


def test_runtime_metadata_omits_unknown_fields_even_without_requirements(tmp_path, monkeypatch):
    args, fake, output = _portability_fixture(tmp_path)
    del args[-4:]
    fake.metadata["private"] = "private-sentinel"
    fake.metadata["extensions"][0]["secret"] = "private-sentinel"
    fake.metadata["settings"]["password"] = "private-sentinel"
    args.extend(["--apply"])
    assert _run_portability(args, fake, monkeypatch) == 0
    evidence = json.loads(output.read_text())
    assert evidence["runtime_requirements"]["status"] == "not_requested"
    assert "private-sentinel" not in output.read_text()


def test_malformed_runtime_metadata_fails_without_requested_assertions(tmp_path, monkeypatch):
    args, fake, output = _portability_fixture(tmp_path)
    del args[-4:]
    fake.metadata["settings"]["TimeZone"] = ["private-sentinel"]
    args.extend(["--apply"])
    assert _run_portability(args, fake, monkeypatch) == 2
    evidence = json.loads(output.read_text())
    assert evidence["error_code"] == "portability_metadata_invalid"
    assert evidence["cleanup"]["status"] == "passed"
    assert "private-sentinel" not in output.read_text()


@pytest.mark.parametrize("key", ["extensions", "settings"])
def test_absent_requested_runtime_metadata_blocks_business(tmp_path, monkeypatch, key):
    args, fake, output = _portability_fixture(tmp_path)
    del fake.metadata[key]
    args.extend(["--apply", "--verify-command", "python", "verify_restore.py",
                 "--json-out", str(tmp_path / "business.json")])
    assert _run_portability(args, fake, monkeypatch) == 2
    receipt = json.loads(output.read_text())
    assert receipt["error_code"] == "portability_metadata_invalid"
    assert receipt["runtime_requirements"]["status"] == "failed"
    assert receipt["verification"]["status"] == "pending"
    assert receipt["cleanup"]["status"] == "passed"
    assert not any(command[0] == "python" for command, _ in fake.calls)
    assert not (tmp_path / "business.json").exists()


@pytest.mark.parametrize("field,value", [
    ("name", "private-sentinel;invalid"),
    ("version", "private-sentinel\ninvalid"),
    ("schema", "private-sentinel;invalid"),
    ("schema", None),
    ("version", "x" * 65),
])
def test_malformed_extension_identity_never_enters_receipt(tmp_path, monkeypatch, field, value):
    args, fake, output = _portability_fixture(tmp_path)
    fake.metadata["extensions"][0][field] = value
    args.extend(["--apply"])
    assert _run_portability(args, fake, monkeypatch) == 2
    receipt = json.loads(output.read_text())
    assert receipt["error_code"] == "portability_metadata_invalid"
    assert receipt["cleanup"]["status"] == "passed"
    assert "private-sentinel" not in output.read_text()


@pytest.mark.parametrize("field,value", [
    ("database", ["private-sentinel"]),
    ("database", "private-sentinel;invalid"),
    ("server_version", {"private": "private-sentinel"}),
    ("server_version", "15.8\nprivate-sentinel"),
    ("server_version_num", True),
    ("server_version_num", "150008"),
    ("server_version_num", 0),
    ("role_count", {"private": "private-sentinel"}),
    ("schema_count", True),
    ("table_count", -1),
    ("extension_count", 1.5),
])
def test_invalid_scalar_metadata_blocks_business_without_retaining_values(
    tmp_path, monkeypatch, field, value,
):
    args, fake, output = _portability_fixture(tmp_path)
    fake.metadata[field] = value
    args.extend(["--apply", "--verify-command", "python", "verify_restore.py",
                 "--json-out", str(tmp_path / "business.json")])
    assert _run_portability(args, fake, monkeypatch) == 2
    receipt = json.loads(output.read_text())
    assert receipt["status"] == "failed"
    assert receipt["error_code"] == "metadata_invalid"
    assert receipt["metadata"] is None
    assert receipt["verification"]["status"] == "pending"
    assert receipt["cleanup"]["status"] == "passed"
    assert not any(command[0] == "python" for command, _ in fake.calls)
    assert "private-sentinel" not in output.read_text()
    assert not (tmp_path / "business.json").exists()


@pytest.mark.parametrize("drift", [False, True])
@pytest.mark.parametrize("cleanup_failure", ["nonzero", "timeout"])
def test_runtime_result_cannot_hide_failed_owned_cleanup(
    tmp_path, monkeypatch, drift, cleanup_failure,
):
    args, fake, output = _portability_fixture(tmp_path)
    args.extend(["--apply"])
    if drift:
        fake.metadata["extensions"][0]["version"] = "1.2"

    def runner(command, **kwargs):
        if command[:2] == ["docker", "rm"]:
            fake.calls.append((command, kwargs))
            if drift:
                before_cleanup = json.loads(output.read_text())
                assert before_cleanup["error_code"] == "required_extension_mismatch"
                assert before_cleanup["cleanup"]["status"] == "pending"
            if cleanup_failure == "timeout":
                raise subprocess.TimeoutExpired(command, 1, stderr="private-sentinel")
            return _completed(command, returncode=1, stderr="private-sentinel")
        return fake(command, **kwargs)

    assert _run_portability(args, runner, monkeypatch) == 2
    receipt = json.loads(output.read_text())
    assert receipt["status"] == "failed"
    assert receipt["error_code"] == (
        "required_extension_mismatch" if drift else "cleanup_failed"
    )
    assert receipt["cleanup"]["status"] == "failed"
    assert receipt["runtime_requirements"]["status"] == ("failed" if drift else "passed")
    assert "private-sentinel" not in output.read_text()
    assert [command for command, _ in fake.calls if command[:2] == ["docker", "rm"]] == [
        ["docker", "rm", "--force", CONTAINER_ID],
    ]


@pytest.mark.parametrize("mutation,code", [
    ("match", "verification_failed"),
    ("extension_missing", "required_extension_missing"),
    ("extension_version", "required_extension_mismatch"),
    ("extension_schema", "required_extension_mismatch"),
    ("setting_missing", "required_setting_missing"),
    ("setting_mismatch", "required_setting_mismatch"),
    ("postgres_before", "staging_postgres_version_mismatch"),
    ("postgres_after", "staging_postgres_version_mismatch"),
])
def test_current_restore_portability_precedes_bound_application_child(
    tmp_path, monkeypatch, mutation, code,
):
    args, _, binding = _staging_request(tmp_path, "2.4.6")
    before_child = args.index("--verify-command")
    args[before_child:before_child] = [
        "--apply", "--require-extension", "uuid-ossp=1.1@extensions",
        "--require-setting", "TimeZone=UTC",
    ]
    digest = hashlib.sha256((tmp_path / "production.dump").read_bytes()).hexdigest()
    metadata = {
        "server_version": "15.8", "server_version_num": 150008,
        "database": binding["target"]["database"],
        "extensions": [{"name": "uuid-ossp", "version": "1.1", "schema": "extensions"}],
        "settings": {"TimeZone": "UTC"},
    }
    fake = SuccessfulDocker(dump_sha256=digest, metadata=metadata)
    metadata_reads = 0
    child_calls = []

    def runner(command, **kwargs):
        nonlocal metadata_reads
        if command[0] == sys.executable:
            child_calls.append(command)
            assert mutation == "match"
            assert metadata_reads == 2
            assert command[command.index("--release-version") + 1] == "2.4.6"
            assert command[command.index("--migration-rehearsal") + 1] == "current-snapshot-086"
            assert kwargs["env"]["PGDATABASE"] == binding["target"]["database"]
            # Runtime match only permits the child; it does not supply BUSINESS proof.
            return _completed(command, returncode=3, stderr="private-sentinel")
        assert command[:3] == ["docker", "--host", "unix:///var/run/docker.sock"]
        normalized = ["docker", *command[3:]]
        if normalized[-1] == mod.METADATA_SQL:
            metadata_reads += 1
            if metadata_reads == 2:
                if mutation == "extension_missing":
                    metadata["extensions"] = []
                elif mutation == "extension_version":
                    metadata["extensions"][0]["version"] = "1.2"
                elif mutation == "extension_schema":
                    metadata["extensions"][0]["schema"] = "public"
                elif mutation == "setting_missing":
                    metadata["settings"] = {}
                elif mutation == "setting_mismatch":
                    metadata["settings"]["TimeZone"] = "Europe/London"
            if mutation == "postgres_before" or (mutation == "postgres_after" and metadata_reads == 2):
                metadata["server_version_num"] = 160000
        return fake(normalized, **kwargs)

    assert _run_portability(args, runner, monkeypatch) == 2
    receipt = json.loads((tmp_path / "restore.json").read_text())
    assert receipt["binding"]["release_version"] == "2.4.6"
    assert receipt["status"] == "failed"
    assert receipt["error_code"] == code
    assert receipt["cleanup"]["status"] == "passed"
    assert len(child_calls) == (1 if mutation == "match" else 0)
    assert receipt["verification"]["status"] == ("failed" if mutation == "match" else "pending")
    assert not (tmp_path / "application.json").exists()
    assert not (tmp_path / "business.json").exists()
    assert "private-sentinel" not in (tmp_path / "restore.json").read_text()
    restored = any("pg_restore" in command for command, _ in fake.calls)
    assert restored is (mutation != "postgres_before")


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("roles,code", [
    (["--ensure-login-least-privilege-role", " shared_role ",
      "--ensure-nologin-owner-role", "shared_role"], "required_role_login_conflict"),
    (["--ensure-login-least-privilege-role", " supabase_admin "],
     "required_role_restore_executor_reserved"),
    (["--ensure-nologin-owner-role", "supabase_admin"],
     "required_role_restore_executor_reserved"),
    (["--ensure-login-least-privilege-role", "SUPABASE_ADMIN"],
     "required_role_name_invalid"),
    (["--ensure-nologin-owner-role", "Supabase_Admin"],
     "required_owner_role_name_invalid"),
    (["--ensure-login-least-privilege-role", "Shared_Role",
      "--ensure-nologin-owner-role", "shared_role"], "required_role_name_invalid"),
    (["--ensure-login-least-privilege-role", "shared_role",
      "--ensure-nologin-owner-role", "SHARED_ROLE"], "required_owner_role_name_invalid"),
])
def test_contradictory_restore_roles_refused_before_execution(tmp_path, apply, roles, code):
    dump, digest = _dump(tmp_path)
    output = tmp_path / "result.json"
    args = _main_args(dump, digest, output) + roles
    if apply:
        args.append("--apply")
    assert mod.main(args, runner=_no_external_calls, secret_factory=_no_external_calls,
                    stdout=StringIO(), environ={}) == 2
    assert json.loads(output.read_text())["error_code"] == code


def test_apply_executes_canonical_disjoint_roles_and_schemas_once(tmp_path):
    dump, digest = _dump(tmp_path)
    output = tmp_path / "result.json"
    runner = SuccessfulDocker(dump_sha256=digest)
    args = _main_args(dump, digest, output) + ["--apply"]
    for flag, name in (
        ("--ensure-login-least-privilege-role", "costflow_business"),
        ("--ensure-nologin-owner-role", "supabase_auth_admin"),
        ("--ensure-restore-schema", "auth"),
    ):
        args += [flag, f" {name} ", flag, name]
    assert mod.main(args, runner=runner, run_id_factory=lambda: RUN_ID,
                    secret_factory=lambda: SECRET, sleeper=lambda _: None,
                    stdout=StringIO(), environ={}) == 0
    restore = json.loads(output.read_text())["restore"]
    assert restore["required_login_least_privilege_roles"] == [
        {"role": "costflow_business", "verified": True}]
    assert restore["required_nologin_owner_roles"] == [
        {"role": "supabase_auth_admin", "verified": True}]
    assert restore["required_restore_schemas"] == [
        {"schema": "auth", "owner": "supabase_admin", "verified": True}]
    sql = [command[-1] for command, _ in runner.calls if "psql" in command]
    for marker in ("alter role costflow_business login", "alter role supabase_auth_admin nologin",
                   "create schema if not exists auth"):
        assert sum(marker in statement for statement in sql) == 1
    assert any("where rolname = 'costflow_business'" in statement for statement in sql)
    assert any("where rolname = 'supabase_auth_admin'" in statement for statement in sql)

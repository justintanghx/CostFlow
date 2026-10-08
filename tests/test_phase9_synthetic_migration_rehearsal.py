from __future__ import annotations

import copy
import hashlib
import json
import signal
import subprocess
import sys

import pytest

from scripts import phase9_synthetic_migration_rehearsal as mod


def test_default_dry_run_does_not_touch_docker_or_output(monkeypatch, tmp_path, capsys):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("dry-run attempted an external process")

    monkeypatch.setattr(mod.subprocess, "run", forbidden)
    monkeypatch.setattr(mod.subprocess, "check_output", forbidden)
    output = tmp_path / "unused"
    assert mod.main(["--output", str(output)]) == 0
    assert not output.exists()
    plan = json.loads(capsys.readouterr().out)
    assert plan["status"] == "dry_run" and plan["image_pull"] is False
    assert plan["formal_business_qualified"] is False


@pytest.mark.parametrize("destination", ["inside", "existing"])
def test_execute_rejects_repository_or_existing_output_before_runtime(
    monkeypatch, tmp_path, destination
):
    monkeypatch.setattr(mod, "execute", lambda _: pytest.fail("unsafe output reached runtime"))
    output = mod.ROOT / "forbidden-output" if destination == "inside" else tmp_path
    with pytest.raises(SystemExit) as error:
        mod.main(["--execute", "--output", str(output)])
    assert error.value.code == 2


def test_seed_inputs_work_without_git_history_or_other_files(tmp_path):
    files = {
        mod.LEGACY_FIXTURE,
        "business_api/sql/002_report_snapshots.sql",
        "costflow/db.py",
        "admin_service/audit_sync.sql",
    }
    for name in files:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((mod.ROOT / name).read_bytes())
    declarations = mod.baseline_declarations(tmp_path)
    assert len(declarations) == 7
    assert all((tmp_path / metadata["source"]).is_file() for _, metadata in declarations)
    # Independently pinned exact declarations from the retained historical source.
    legacy_hashes = {
        "cloud_source_batches": "697d271d7fa47c7d12794597cec325ab69bafba2472adc915a3cd6df1317ca5c",
        "cloud_source_rows": "f615aef1360a9f4deb8065d4fe27b2bd544cb6cc7635c82eed5c8c22941a2e3a",
    }
    for declaration, metadata in declarations:
        if metadata["table"] in legacy_hashes:
            assert (
                hashlib.sha256(declaration.encode()).hexdigest() == legacy_hashes[metadata["table"]]
            )
        assert "insert into" not in declaration.lower()
        assert "create role" not in declaration.lower()
    assert not (tmp_path / ".git").exists()


def test_runtime_command_never_pulls_and_bounds_resources(monkeypatch):
    calls = []
    monkeypatch.setattr(mod.subprocess, "run", lambda argv, **kw: calls.append((argv, kw)))
    mod.docker_runner(["docker", "run", "--publish", "127.0.0.1::5432", mod.IMAGE], timeout=30)
    argv, kwargs = calls[0]
    assert argv[:4] == ["docker", "--host", "unix:///var/run/docker.sock", "run"]
    assert "--pull=never" in argv
    assert argv[argv.index("--tmpfs") + 1] == "/var/lib/postgresql/data:rw,size=512m"
    assert argv[argv.index("--memory") + 1] == "768m"
    assert argv[argv.index("--cpus") + 1] == "1"
    assert argv[-1] == mod.IMAGE and kwargs["timeout"] == 30
    with pytest.raises(mod.SmokeFailure, match="immutable_image_mismatch"):
        mod.docker_runner(["docker", "run", "postgres:latest"])
    assert len(calls) == 1


def _cleanup(runner, **changes):
    args = dict(
        runner=runner,
        container_id="a" * 64,
        container_name="owned-synthetic",
        image_id=mod.IMAGE_ID,
        run_id="owned-run",
        marker_sha="b" * 64,
    )
    args.update(changes)
    return mod.cleanup_owned(**args)


def test_cleanup_refuses_mutation_when_container_identity_changed(monkeypatch):
    def mismatch(**_args):
        raise mod.local.RestoreFailure("container_identity_mismatch")

    monkeypatch.setattr(mod.local, "_verify_container_identity", mismatch)
    with pytest.raises(mod.local.RestoreFailure):
        _cleanup(lambda *_args, **_kw: pytest.fail("deleted an unowned container"))


@pytest.mark.parametrize("failed_stage", ["delete", "absence", "lookup"])
def test_cleanup_cannot_treat_daemon_errors_as_verified_absence(monkeypatch, failed_stage):
    monkeypatch.setattr(mod.local, "_verify_container_identity", lambda **_kw: None)

    def runner(argv, **_kwargs):
        if "inspect" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "permission denied")
        if "rm" in argv:
            return subprocess.CompletedProcess(
                argv, int(failed_stage == "delete"), "a" * 64 + "\n", ""
            )
        return subprocess.CompletedProcess(argv, 1, "", "daemon unavailable")

    with pytest.raises(mod.SmokeFailure):
        _cleanup(runner, container_id=None if failed_stage == "lookup" else "a" * 64)


def test_cleanup_success_requires_owned_removal_and_successful_empty_listing(monkeypatch):
    calls = []
    monkeypatch.setattr(
        mod.local, "_verify_container_identity", lambda **kw: calls.append("identity")
    )

    def runner(argv, **_kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "a" * 64 + "\n" if "rm" in argv else "", "")

    result = _cleanup(runner)
    assert calls[0] == "identity"
    assert calls[1] == ["docker", "rm", "--force", "--volumes", "a" * 64]
    assert result["container_absent"] is True and result["owned_tmpfs_data_removed"] is True


@pytest.mark.parametrize(
    "field",
    [
        "manifest",
        "ledger",
        "schema",
        "object_owner_acl_rls",
        "schema_owner_acl",
        "function_owner_acl",
        "roles",
        "database_acl",
        "constraints_with_oid",
        "identity",
    ],
)
def test_independent_readback_rejects_every_identity_drift(monkeypatch, field):
    before = {
        key: ["original"]
        for key in (
            "manifest",
            "ledger",
            "schema",
            "object_owner_acl_rls",
            "schema_owner_acl",
            "function_owner_acl",
            "roles",
            "database_acl",
            "constraints_with_oid",
            "identity",
        )
    }
    after = copy.deepcopy(before)
    after[field] = ["changed"]
    monkeypatch.setattr(mod.rehearsal, "current_snapshot_proof_valid", lambda *_args: True)
    with pytest.raises(mod.SmokeFailure, match="independent_snapshot_drift"):
        mod.verify_readback(before, after, {"status": "passed"}, "a" * 64)


def test_equal_readback_cannot_accept_invalid_child_proof(monkeypatch):
    monkeypatch.setattr(mod.rehearsal, "current_snapshot_proof_valid", lambda *_args: False)
    with pytest.raises(mod.SmokeFailure, match="current_snapshot_proof_invalid"):
        mod.verify_readback({}, {}, {"status": "passed"}, "a" * 64)


def test_sanitized_error_removes_ephemeral_credentials_and_dsns():
    message = (
        "password-only-ephemeral postgresql://supabase_admin:second-secret@127.0.0.1:123/owned"
    )
    output = mod.sanitized(message, ("password-only-ephemeral", "second-secret"))
    assert "password-only-ephemeral" not in output and "second-secret" not in output
    assert "supabase_admin:" not in output


def test_dsn_redaction_preserves_evidence_json_structure():
    receipt = {
        "stderr": "postgresql://supabase_admin:ephemeral@127.0.0.1:123/owned",
        "exit_code": 1,
        "nested": [{"password": "ephemeral"}],
    }
    decoded = json.loads(mod.evidence_json(receipt, ("ephemeral",)))
    assert decoded["stderr"] == "postgresql://<redacted>"
    assert decoded["exit_code"] == 1
    assert decoded["nested"] == [{"password": "<redacted>"}]


def test_wrong_execution_cwd_is_rejected_before_output_or_runtime(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mod, "execute", lambda _: pytest.fail("wrong cwd reached runtime"))
    output = tmp_path / "new-evidence"
    with pytest.raises(SystemExit) as error:
        mod.main(["--execute", "--output", str(output)])
    assert error.value.code == 2 and not output.exists()


@pytest.mark.parametrize("fault", ["creation", "termination", "cleanup"])
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="bounded runtime entry requires Linux")
def test_failed_or_interrupted_execution_always_attempts_owned_cleanup(
    monkeypatch, tmp_path, capsys, fault
):
    calls = []
    previous_term = signal.getsignal(signal.SIGTERM)

    def git_output(argv, **kwargs):
        if "status" in argv:
            return "" if kwargs.get("text") else b""
        if "archive" in argv:
            return b"synthetic source"
        return "a" * 40

    monkeypatch.setattr(mod.subprocess, "check_output", git_output)
    monkeypatch.setattr(mod, "baseline_declarations", lambda: [])
    monkeypatch.setattr(mod.rehearsal, "current_rehearsal_contract", lambda _: {})
    monkeypatch.setattr(mod.local, "_image_provenance", lambda **kw: (mod.IMAGE_ID, [mod.IMAGE]))

    def create(**_kwargs):
        if fault == "termination":
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        raise mod.SmokeFailure("container_create_failed")

    def cleanup(**_kwargs):
        calls.append("owned-cleanup")
        if fault == "cleanup":
            raise mod.SmokeFailure("container_identity_mismatch")
        return {"attempted": True, "container_absent": True}

    monkeypatch.setattr(mod.local, "_create_container", create)
    monkeypatch.setattr(mod, "cleanup_owned", cleanup)
    assert mod.execute(tmp_path) == 1
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["status"] == "failed" and calls == ["owned-cleanup"]
    assert signal.getsignal(signal.SIGTERM) == previous_term
    if fault == "termination":
        assert result["sanitized_error"] == "execution_interrupted"
    if fault == "cleanup":
        assert result["cleanup_error"] == "container_identity_mismatch"
    capsys.readouterr()

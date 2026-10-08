import hashlib
import io
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import phase9_application_restore_gate as mod  # noqa: E402
from phase9_capture_business_restore_expected import (  # noqa: E402
    EXPECTED_BUSINESS_TABLE_MANIFEST,
)

COMMIT = "1" * 40
TREE = "2" * 40
ARCHIVE_SHA256 = "3" * 64
MANIFEST_SHA256 = "4" * 64
DSN = "postgresql://restore_admin:secret@127.0.0.1:55432/costflow_restore_once"
RELEASE_BINDING = {
    "release_version": "2.2.2",
    "commit": COMMIT,
    "tree": TREE,
    "source_archive_path": "C:\\frozen\\CostFlow-2.2.2-source.tar",
    "source_archive_sha256": ARCHIVE_SHA256,
    "migration_ledger_hash": "5" * 64,
    "canonical_snapshot_sha256": "6" * 64,
    "fixture_manifest_sha256": "7" * 64,
    "runtime_manifest_sha256": "8" * 64,
    "oracle_profile_hash": "9" * 64,
    "database_fingerprint": "a" * 64,
}
BUSINESS_HOST_VALIDATION = {
    "producer_inputs_sha256": "b" * 64,
    "producer_files": {"source_archive": {"sha256": ARCHIVE_SHA256}},
    "oracle_roots": {
        "recognition_root": {"profile_id": "recognition_2_1_27"},
        "calculation_root": {"profile_id": "calculation_2_2_0_p1"},
    },
}


def _business_payload(*, status: str = "passed") -> dict:
    passed = status == "passed"
    return {
        "schema_version": 2,
        "evidence_type": "costflow.business_restore_verify.v2",
        "status": status,
        "target": {
            "transport": "loopback",
            "loopback_target_verified": True,
        },
        "expected_manifest": {
            "evidence_type": "costflow.business_restore_expected.v1",
            "sha256": MANIFEST_SHA256,
            "business_table_count": EXPECTED_BUSINESS_TABLE_MANIFEST["business_table_count"],
            "business_table_manifest_sha256": EXPECTED_BUSINESS_TABLE_MANIFEST["sha256"],
            "migration_last": "042",
        },
        "failure_codes": [] if passed else ["business_table_content_mismatch"],
        "summary": {
            "business_table_count": EXPECTED_BUSINESS_TABLE_MANIFEST["business_table_count"],
            "business_table_manifest_sha256": EXPECTED_BUSINESS_TABLE_MANIFEST["sha256"],
            "migration_last": "042",
            "all_table_data_match": passed,
            "costflow_roles_verified": passed,
            "costflow_business_login_least_privilege": passed,
            "row_security_contract_verified": passed,
            "account_uuid_mfa_verified": passed,
            "permissions_verified": passed,
            "loopback_target_verified": True,
        },
    }


def _migration_payload(*, equal_pairs: bool = True) -> dict:
    post_rollback = "a" * 64 if equal_pairs else "e" * 64
    post_reapply = "b" * 64 if equal_pairs else "f" * 64
    return {
        "schema_version": 1,
        "evidence_type": "costflow.migration_rollback_reapply.v1",
        "status": "passed",
        "binding": {
            "commit": COMMIT,
            "tree": TREE,
            "source_archive_sha256": ARCHIVE_SHA256,
        },
        "target": {
            "transport": "loopback",
            "database": "costflow_restore_once",
            "database_exact_match": True,
        },
        "migration_catalog": {
            "versions": {"first": "013", "last": "035"},
            "count": 23,
            "sha256": "9" * 64,
        },
        "contract_sha256": {
            "pre_apply": "a" * 64,
            "pre_rollback": "b" * 64,
            "post_rollback": post_rollback,
            "post_reapply": post_reapply,
        },
        "rollback_succeeded": True,
        "reapply_succeeded": True,
        "ledger_verified": True,
    }


def _args(tmp_path: Path) -> list[str]:
    return [
        "--apply",
        "--expected-manifest",
        str(tmp_path / "expected.json"),
        "--expected-database",
        "costflow_restore_once",
        "--expected-commit",
        COMMIT,
        "--expected-tree",
        TREE,
        "--expected-source-archive-sha256",
        ARCHIVE_SHA256,
        "--business-scenario",
        str(tmp_path / "business-scenario.json"),
        "--business-gate",
        str(tmp_path / "business-gate.json"),
        "--business-evidence-out",
        str(tmp_path / "business.json"),
        "--migration-evidence-out",
        str(tmp_path / "migration.json"),
        "--json-out",
        str(tmp_path / "application-restore.json"),
    ]


def _environment() -> dict[str, str]:
    return {"COSTFLOW_RESTORE_DSN": DSN}


def _current_case(tmp_path, *, mutation=None, release_version="2.4.6"):
    from test_business_performance_binding import _business_inputs
    from test_phase9_restore_business_verify import _manifest_payload

    scenario, gate, identity = _business_inputs(tmp_path, release_version=release_version)
    expected = tmp_path / "expected.json"
    expected.write_text(json.dumps(_manifest_payload(release_version)))
    args = _args(tmp_path) + ["--release-version", release_version,
                              "--migration-rehearsal", "current-snapshot-086"]
    for flag, value in (
        ("--expected-database", "costflow_staging_current01"),
        ("--expected-commit", identity["commit"]), ("--expected-tree", identity["tree"]),
        ("--expected-source-archive-sha256", identity["source_archive_sha256"]),
        ("--business-scenario", str(scenario)), ("--business-gate", str(gate)),
    ):
        args[args.index(flag) + 1] = value
    environment = {"COSTFLOW_RESTORE_DSN": "postgresql://restore_admin:unit@127.0.0.1:55432/costflow_staging_current01"}
    if mutation == "old_schema":
        expected.write_text(json.dumps(_manifest_payload()))
    elif mutation == "unexecuted":
        payload = json.loads(scenario.read_text())
        payload["execution_performed"] = False
        scenario.write_text(json.dumps(payload))
    elif mutation == "source_mismatch":
        args[args.index("--expected-commit") + 1] = "0" * 40
    elif mutation == "production":
        args[args.index("--expected-database") + 1] = "production"
        environment["COSTFLOW_RESTORE_DSN"] = "postgresql://restore_admin:unit@127.0.0.1:55432/production"
    elif mutation == "query_routing":
        environment["COSTFLOW_RESTORE_DSN"] += "?hostaddr=192.0.2.1"
    elif mutation == "service_routing":
        environment["PGSERVICE"] = "must-not-be-used"
    return args, environment, identity


@pytest.mark.parametrize("mutation", ["old_schema", "unexecuted", "source_mismatch", "production",
                                      "query_routing", "service_routing"])
@pytest.mark.parametrize("release_version", ["2.4.6", "2.4.7-rc.1"])
def test_current_adapter_rejects_wrong_or_unexecuted_inputs_before_children(tmp_path, mutation, release_version):
    args, environment, _ = _current_case(tmp_path, mutation=mutation, release_version=release_version)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("current input rejection must precede any DB runner")

    output = io.StringIO()
    assert mod.main(args, environ=environment, business_runner=forbidden,
                    migration_runner=forbidden, stdout=output) == mod.EXIT_CONFIG
    assert json.loads(output.getvalue())["ready"] is False


@pytest.mark.parametrize("release_version", ["2.4.6", "2.4.7-rc.1"])
def test_current_restore_requires_explicit_rehearsal_before_children(tmp_path, release_version):
    args, environment, _ = _current_case(tmp_path, release_version=release_version)
    index = args.index("--migration-rehearsal")
    del args[index:index + 2]

    def forbidden(*_args, **_kwargs):
        pytest.fail("missing authorization must precede children")

    output = io.StringIO()
    assert mod.main(args, environ=environment, business_runner=forbidden,
                    migration_runner=forbidden, stdout=output) == mod.EXIT_CONFIG
    assert json.loads(output.getvalue())["ready"] is False
    assert json.loads(output.getvalue())["error_code"] == "current_snapshot_rehearsal_confirmation_required"


def test_release_candidate_sql_drift_blocks_application_gate_before_children(tmp_path, monkeypatch):
    import shutil

    import phase9_capture_business_restore_expected as capture
    import phase9_restore_business_verify as verify

    args, environment, _ = _current_case(tmp_path, release_version="2.4.7-rc.1")
    changed_root = tmp_path / "source"
    sql = changed_root / "business_api/sql"
    shutil.copytree(ROOT / "business_api/sql", sql)
    path = sorted(sql.glob("013_*.sql"))[0]
    path.write_text(path.read_text() + "\n-- unreviewed SQL change\n")
    monkeypatch.setattr(verify, "restore_contract",
                        lambda version: capture.restore_contract(version, root=changed_root))

    def forbidden(*_args, **_kwargs):
        pytest.fail("SQL provenance drift must precede all child execution")

    output = io.StringIO()
    assert mod.main(args, environ=environment, business_runner=forbidden,
                    migration_runner=forbidden, stdout=output) == mod.EXIT_CONFIG
    result = json.loads(output.getvalue())
    assert result["error_code"] == "current_expected_manifest_invalid"
    assert result["ready"] is False


@pytest.mark.parametrize("mutation", [None, "rollback_failed", "legacy_catalog", "business_hash_changed",
    "forged_noop", "unexecuted_rehearsal", "missing_snapshot", "equal_apply_contracts",
    "wrong_rehearsal_mode", "snapshot_ledger_drift"])
@pytest.mark.parametrize("release_version", ["2.4.6", "2.4.7-rc.1"])
def test_current_adapter_pins_real_business_loader_and_all_child_invariants(tmp_path, mutation, release_version):
    args, environment, identity = _current_case(tmp_path, release_version=release_version)
    _, contract = mod.restore_contract(release_version)
    manifest_digest = hashlib.sha256((tmp_path / "expected.json").read_bytes()).hexdigest()

    def business_runner(*, environ, stdout):
        assert environ["COSTFLOW_BUSINESS_RESTORE_RELEASE_VERSION"] == release_version
        payload = _business_payload()
        payload["expected_manifest"].update({"sha256": manifest_digest,
            "migration_last": "086", "business_table_count": contract["business_table_count"],
            "business_table_manifest_sha256": contract["sha256"]})
        payload["summary"].update({"migration_last": "086",
            "business_table_count": contract["business_table_count"],
            "business_table_manifest_sha256": contract["sha256"]})
        if mutation == "business_hash_changed":
            payload["expected_manifest"]["sha256"] = "0" * 64
        stdout.write(json.dumps(payload))
        return 0

    def migration_runner(argv, *, environ, stdout):
        assert argv[argv.index("--mode") + 1] == "current-snapshot-086"
        assert argv[argv.index("--approve-disposable-target") + 1] == "costflow_staging_current01"
        assert argv[argv.index("--expected-manifest-sha256") + 1] == manifest_digest
        payload = _migration_payload()
        payload["evidence_type"] = mod.CURRENT_SNAPSHOT_EVIDENCE_TYPE
        payload["binding"] = {key: identity[key] for key in ("commit", "tree", "source_archive_sha256")}
        payload["target"]["database"] = "costflow_staging_current01"
        if mutation != "legacy_catalog":
            payload["migration_catalog"] = mod._catalog_contract(mod.discover_migrations(ROOT))
        if mutation == "rollback_failed":
            payload["rollback_succeeded"] = False
        from phase9_migration_rollback_reapply import MIGRATION_VERSIONS, current_rehearsal_contract

        applied = {"applied": ["086"], "already_applied": list(MIGRATION_VERSIONS[:-1])}
        payload["rehearsal"] = {**current_rehearsal_contract(), "first_apply": applied,
                                "second_apply": applied, "execution_performed": True}
        state = {key: "d" * 64 for key in ("schema_sha256", "ledger_sha256", "business_sha256", "contract_sha256")}
        payload["current_snapshot"] = {"expected_manifest_sha256": manifest_digest,
            "initial": state, "final": state, "integrity_verified": True, "outer_rollback_succeeded": True}
        if mutation == "forged_noop":
            payload["rehearsal"]["first_apply"] = {"applied": [], "already_applied": list(MIGRATION_VERSIONS)}
        elif mutation == "unexecuted_rehearsal":
            payload["rehearsal"]["execution_performed"] = False
        elif mutation == "missing_snapshot":
            payload.pop("current_snapshot")
        elif mutation == "equal_apply_contracts":
            payload["contract_sha256"] = {key: "a" * 64 for key in payload["contract_sha256"]}
        elif mutation == "wrong_rehearsal_mode":
            payload["rehearsal"]["mode"] = "first-apply"
        elif mutation == "snapshot_ledger_drift":
            payload["current_snapshot"]["final"] = {**state, "ledger_sha256": "0" * 64}
        stdout.write(json.dumps(payload))
        return 0

    output = io.StringIO()
    result = mod.main(args, environ=environment, business_runner=business_runner,
                      migration_runner=migration_runner, stdout=output)
    payload = json.loads(output.getvalue())
    assert result == (0 if mutation is None else mod.EXIT_CHILD)
    assert payload["ready"] is (mutation is None)
    assert payload["binding"]["release_version"] == release_version
    assert payload["binding"]["commit"] == identity["commit"]
    if mutation is None:
        assert payload["execution_performed"] is True
        assert all(payload["checks"].values())


@pytest.mark.parametrize("fault", [None, "missing_ledger", "wrong_ledger", "extra_ledger",
    "constraint_drift", "initial_data", "rollback_drift", "reapply_drift",
    "reapply_data_drift", "outer_timestamp_drift", "postgres_version", "apply_noop"])
@pytest.mark.parametrize("release_version", ["2.4.6", "2.4.7-rc.1"])
def test_current_restore_composes_real_snapshot_rehearsal_and_preserves_original(tmp_path, monkeypatch, fault, release_version):
    import phase9_migration_rollback_reapply as migration
    import test_phase9_restore_business_verify as business_tests
    from test_phase9_migration_rollback_reapply import _SnapshotConnection

    args, environment, _ = _current_case(tmp_path, release_version=release_version)
    table_names, _ = mod.restore_contract(release_version)
    monkeypatch.setattr(business_tests, "TABLE_NAMES", table_names)
    selected = migration.discover_migrations(ROOT)
    connection = _SnapshotConnection(fault=fault)
    original_ledger = dict(connection.ledger)
    original_times = dict(connection.ledger_times)

    def business_runner(*, environ, stdout):
        return mod._business_main(environ=environ, connector=lambda _dsn: connection, stdout=stdout)

    def migration_runner(argv, *, environ, stdout):
        assert argv[argv.index("--mode") + 1] == migration.CURRENT_SNAPSHOT_MODE
        assert argv[argv.index("--approve-disposable-target") + 1] == connection.database
        assert argv[argv.index("--expected-manifest") + 1] == str(tmp_path / "expected.json")
        return migration.main(argv, root=ROOT, environ=environ,
                              connector=lambda _dsn: connection, stdout=stdout)

    output = io.StringIO()
    result = mod.main(args, environ=environment, business_runner=business_runner,
                      migration_runner=migration_runner, stdout=output)
    evidence = json.loads(output.getvalue())
    child = json.loads((tmp_path / "migration.json").read_text())
    assert result == (0 if fault is None else mod.EXIT_CHILD)
    assert evidence["ready"] is (fault is None)
    assert (evidence.get("execution_performed") is True) is (fault is None)
    assert evidence["checks"]["business_verify_passed"] is (fault != "initial_data")
    assert evidence["checks"]["migration_rollback_succeeded"] is (fault is None)
    assert child["status"] == ("passed" if fault is None else "failed")
    assert child["migration_catalog"] == migration._catalog_contract(selected)
    if fault is None:
        assert connection.apply_calls == 2
        assert child["rehearsal"]["migration_versions"] == ["086"]
        assert migration.current_snapshot_proof_valid(child, child["current_snapshot"]["expected_manifest_sha256"])
        import phase9_acceptance_evidence as acceptance

        for legacy_child in (child, {**child, "evidence_type": migration.EVIDENCE_TYPE}):
            historical_checks = mod._migration_checks(legacy_child, returncode=0,
                binding=child["binding"], database=connection.database, release_version="2.2.2")
            assert not any(historical_checks.values())
            assert acceptance._validate_migration_rollback_reapply(legacy_child,
                expected_binding=child["binding"], expected_database=connection.database)
    else:
        assert child["rollback_succeeded"] is False
        assert child["reapply_succeeded"] is False
        assert not migration.current_snapshot_proof_valid(child, "0" * 64)
    assert connection.closed is True
    assert connection.schema_state == "current-086"
    assert connection.ledger == original_ledger
    if fault != "outer_timestamp_drift":
        assert connection.ledger_times == original_times


def _business_binding_loader(
    scenario_path: Path,
    gate_path: Path,
) -> dict:
    return {
        "binding": dict(RELEASE_BINDING),
        "business_evidence": {
            "scenario": {
                "path": str(scenario_path.resolve()),
                "bytes": 123,
                "sha256": "c" * 64,
            },
            "gate": {
                "path": str(gate_path.resolve()),
                "bytes": 456,
                "sha256": "d" * 64,
            },
            "producer_inputs": {
                "source_archive": {
                    "path": RELEASE_BINDING["source_archive_path"],
                    "bytes": 789,
                    "sha256": ARCHIVE_SHA256,
                }
            },
        },
        "host_validation": dict(BUSINESS_HOST_VALIDATION),
    }


def test_same_instance_gate_sha_binds_both_terminal_child_evidences(
    tmp_path: Path,
) -> None:
    expected_manifest = tmp_path / "expected.json"
    expected_manifest.write_text("{}", encoding="utf-8")
    calls: list[str] = []

    def business_runner(*, environ, stdout) -> int:
        calls.append("business")
        assert environ["COSTFLOW_RESTORE_DSN"] == DSN
        assert environ["COSTFLOW_RESTORE_EXPECTED_MANIFEST"] == str(expected_manifest.resolve())
        stdout.write(json.dumps(_business_payload()) + "\n")
        return 0

    def migration_runner(argv, *, environ, stdout) -> int:
        calls.append("migration")
        assert calls == ["business", "migration"]
        assert environ["COSTFLOW_RESTORE_DSN"] == DSN
        assert argv == [
            "--apply",
            "--dsn-env",
            "COSTFLOW_RESTORE_DSN",
            "--expected-database",
            "costflow_restore_once",
            "--expected-commit",
            COMMIT,
            "--expected-tree",
            TREE,
            "--expected-source-archive-sha256",
            ARCHIVE_SHA256,
        ]
        stdout.write(json.dumps(_migration_payload()) + "\n")
        return 0

    output = io.StringIO()
    result = mod.main(
        _args(tmp_path),
        environ=_environment(),
        stdout=output,
        business_runner=business_runner,
        migration_runner=migration_runner,
        business_binding_loader=_business_binding_loader,
    )

    assert result == 0
    assert calls == ["business", "migration"]
    business_raw = (tmp_path / "business.json").read_bytes()
    migration_raw = (tmp_path / "migration.json").read_bytes()
    evidence = json.loads((tmp_path / "application-restore.json").read_text("utf-8"))
    assert json.loads(output.getvalue()) == evidence
    child_outcomes = evidence.pop("child_outcomes")
    assert set(child_outcomes) == {
        "business_verify",
        "migration_rollback_reapply",
    }
    assert all(item["returncode"] == 0 for item in child_outcomes.values())
    assert evidence == {
        "schema_version": 1,
        "evidence_type": "costflow.application_restore_gate.v1",
        "status": "passed",
        "ready": True,
        "binding": RELEASE_BINDING,
        "business_evidence": _business_binding_loader(
            tmp_path / "business-scenario.json",
            tmp_path / "business-gate.json",
        )["business_evidence"],
        "business_host_validation": BUSINESS_HOST_VALIDATION,
        "target": {
            "transport": "loopback",
            "database": "costflow_restore_once",
            "same_instance": True,
        },
        "artifacts": {
            "business_verify": {
                "path": "business.json",
                "bytes": len(business_raw),
                "sha256": hashlib.sha256(business_raw).hexdigest(),
            },
            "migration_rollback_reapply": {
                "path": "migration.json",
                "bytes": len(migration_raw),
                "sha256": hashlib.sha256(migration_raw).hexdigest(),
            },
        },
        "checks": {
            "business_verify_passed": True,
            "migration_rollback_succeeded": True,
            "migration_reapply_succeeded": True,
            "migration_contract_pairs_equal": True,
            "same_instance": True,
        },
    }


def test_business_and_migration_red_are_both_collected_without_leaking_dsn(
    tmp_path: Path,
) -> None:
    (tmp_path / "expected.json").write_text("{}", encoding="utf-8")
    migration_called = False

    def business_runner(*, environ, stdout) -> int:
        assert environ["COSTFLOW_RESTORE_DSN"] == DSN
        stdout.write(json.dumps(_business_payload(status="failed")) + "\n")
        return 5

    def migration_runner(argv, *, environ, stdout) -> int:
        nonlocal migration_called
        migration_called = True
        assert environ["COSTFLOW_RESTORE_DSN"] == DSN
        stdout.write(json.dumps(_migration_payload(equal_pairs=False)) + "\n")
        return 5

    output = io.StringIO()
    result = mod.main(
        _args(tmp_path),
        environ=_environment(),
        stdout=output,
        business_runner=business_runner,
        migration_runner=migration_runner,
        business_binding_loader=_business_binding_loader,
    )

    assert result == mod.EXIT_CHILD
    assert migration_called is True
    evidence = json.loads(output.getvalue())
    assert evidence["status"] == "failed"
    assert evidence["ready"] is False
    assert evidence["error_code"] == "application_restore_children_failed"
    assert evidence["failure_codes"] == [
        "business_verify_failed",
        "migration_contract_mismatch",
    ]
    assert evidence["artifacts"]["business_verify"]["sha256"]
    assert evidence["artifacts"]["migration_rollback_reapply"]["sha256"]
    assert evidence["checks"]["business_verify_passed"] is False
    assert evidence["checks"]["migration_contract_pairs_equal"] is False
    rendered = json.dumps(evidence)
    assert "restore_admin" not in rendered
    assert "secret" not in rendered
    assert DSN not in rendered


def test_unequal_migration_contract_pairs_are_terminal_red(tmp_path: Path) -> None:
    (tmp_path / "expected.json").write_text("{}", encoding="utf-8")

    def business_runner(*, environ, stdout) -> int:
        stdout.write(json.dumps(_business_payload()) + "\n")
        return 0

    def migration_runner(argv, *, environ, stdout) -> int:
        stdout.write(json.dumps(_migration_payload(equal_pairs=False)) + "\n")
        return 0

    output = io.StringIO()
    result = mod.main(
        _args(tmp_path),
        environ=_environment(),
        stdout=output,
        business_runner=business_runner,
        migration_runner=migration_runner,
        business_binding_loader=_business_binding_loader,
    )

    assert result == mod.EXIT_CHILD
    evidence = json.loads(output.getvalue())
    assert evidence["status"] == "failed"
    assert evidence["ready"] is False
    assert evidence["error_code"] == "migration_contract_mismatch"
    assert evidence["checks"]["migration_contract_pairs_equal"] is False
    assert evidence["artifacts"]["business_verify"]["sha256"]
    assert evidence["artifacts"]["migration_rollback_reapply"]["sha256"]


def test_sanitized_migration_failure_is_preserved_as_child_evidence(
    tmp_path: Path,
) -> None:
    (tmp_path / "expected.json").write_text("{}", encoding="utf-8")

    def business_runner(*, environ, stdout) -> int:
        stdout.write(json.dumps(_business_payload()) + "\n")
        return 0

    def migration_runner(argv, *, environ, stdout) -> int:
        payload = _migration_payload()
        payload.update(
            {
                "status": "failed",
                "error_code": "migration_apply_failed",
                "migration_failure": {
                    "migration_version": "031",
                    "migration_basename": "031_cloud_authority_gap_closure.sql",
                    "sqlstate": "42703",
                    "exception_class": "UndefinedColumn",
                    "operation_category": "migration_sql_apply",
                },
            }
        )
        stdout.write(json.dumps(payload) + "\n")
        return 4

    output = io.StringIO()
    result = mod.main(
        _args(tmp_path),
        environ=_environment(),
        stdout=output,
        business_runner=business_runner,
        migration_runner=migration_runner,
        business_binding_loader=_business_binding_loader,
    )

    assert result == mod.EXIT_CHILD
    evidence = json.loads(output.getvalue())
    assert evidence["error_code"] == "migration_contract_mismatch"
    migration = json.loads((tmp_path / "migration.json").read_text("utf-8"))
    assert migration["migration_failure"]["migration_version"] == "031"


def test_existing_output_fails_before_runners_without_overwrite(tmp_path: Path) -> None:
    (tmp_path / "expected.json").write_text("{}", encoding="utf-8")
    existing = tmp_path / "business.json"
    existing.write_text("sentinel", encoding="utf-8")
    called = False

    def business_runner(*, environ, stdout) -> int:
        nonlocal called
        called = True
        raise AssertionError("must not run")

    output = io.StringIO()
    result = mod.main(
        _args(tmp_path),
        environ=_environment(),
        stdout=output,
        business_runner=business_runner,
        migration_runner=lambda *args, **kwargs: 0,
        business_binding_loader=_business_binding_loader,
    )

    assert result == mod.EXIT_CONFIG
    assert called is False
    assert existing.read_text("utf-8") == "sentinel"
    evidence = json.loads(output.getvalue())
    assert evidence == {
        "schema_version": 1,
        "evidence_type": "costflow.application_restore_gate.v1",
        "status": "failed",
        "ready": False,
        "error_code": "output_exists",
    }


def test_runner_exception_is_sanitized_and_persists_both_child_outcomes(
    tmp_path: Path,
) -> None:
    (tmp_path / "expected.json").write_text("{}", encoding="utf-8")

    def business_runner(*, environ, stdout) -> int:
        raise RuntimeError(f"database exploded at {environ['COSTFLOW_RESTORE_DSN']}")

    output = io.StringIO()
    result = mod.main(
        _args(tmp_path),
        environ=_environment(),
        stdout=output,
        business_runner=business_runner,
        migration_runner=lambda *args, **kwargs: 0,
        business_binding_loader=_business_binding_loader,
    )

    assert result == mod.EXIT_CHILD
    business = json.loads((tmp_path / "business.json").read_text(encoding="utf-8"))
    migration = json.loads((tmp_path / "migration.json").read_text(encoding="utf-8"))
    assert business["execution_failure"]["error_type"] == "RuntimeError"
    assert migration["execution_failure"]["error_type"] in {
        "JSONDecodeError",
        "GateInputError",
    }
    evidence = json.loads(output.getvalue())
    assert evidence["error_code"] == "application_restore_children_failed"
    assert evidence["failure_codes"] == [
        "business_verify_execution_failed",
        "migration_execution_failed",
    ]
    assert set(evidence["child_outcomes"]) == {
        "business_verify",
        "migration_rollback_reapply",
    }
    assert DSN not in output.getvalue()


def test_formal_business_binding_mismatch_stops_before_database_runners(
    tmp_path: Path,
) -> None:
    (tmp_path / "expected.json").write_text("{}", encoding="utf-8")
    called = False

    current_payload = _business_binding_loader(Path("scenario.json"), Path("gate.json"))
    current_payload["binding"]["canonical_snapshot_row_count"] = 30_685
    current_binding, _business_evidence, _host_validation = mod._formal_business_binding(
        current_payload,
        expected_source={
            "commit": COMMIT,
            "tree": TREE,
            "source_archive_sha256": ARCHIVE_SHA256,
        },
    )
    assert current_binding == RELEASE_BINDING

    def mismatched_loader(scenario_path: Path, gate_path: Path) -> dict:
        payload = _business_binding_loader(scenario_path, gate_path)
        payload["binding"]["canonical_snapshot_row_count"] = 30_685
        payload["binding"]["commit"] = "f" * 40
        return payload

    def business_runner(*, environ, stdout) -> int:
        nonlocal called
        called = True
        raise AssertionError("must not run")

    output = io.StringIO()
    result = mod.main(
        _args(tmp_path),
        environ=_environment(),
        stdout=output,
        business_runner=business_runner,
        migration_runner=lambda *args, **kwargs: 0,
        business_binding_loader=mismatched_loader,
    )

    assert result == mod.EXIT_CONFIG
    assert called is False
    evidence = json.loads(output.getvalue())
    assert evidence["error_code"] == "formal_business_source_mismatch"

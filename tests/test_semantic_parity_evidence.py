from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest

from business_api.financial_consistency import build_financial_contract
from business_api.semantic_parity import (
    LEAF_COMPARISON_FIELDS,
    REQUIRED_OPERATION_SEQUENCE,
    REQUIRED_ORACLE_PROFILES,
    REQUIRED_RULE_IDS,
    REQUIRED_VIEW_KEYS,
    SEMANTIC_COMPARISON_FIELDS,
    oracle_rule_audit_metadata,
)
from business_api.semantic_parity_producers import CLOUD_FIXTURE_EVIDENCE
from business_api.semantic_view_surface import (
    COMPOSITE_WIDGET_FIELDS,
    CORRECTNESS_FOOTER_FIELDS,
    CORRECTNESS_VALUE_FIELDS,
    COST_CODE_DISPLAY_FIELDS,
    build_actual_view_evidence,
)
from business_api.semantic_view_surface import (
    canonical_hash as canonical_surface_hash,
)
from scripts import phase9_semantic_parity_legacy_adapter as legacy_adapter

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "phase9_semantic_parity_evidence",
    ROOT / "scripts" / "phase9_semantic_parity_evidence.py",
)
assert SPEC and SPEC.loader
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)

FAKE_DATABASE_FINGERPRINT = hashlib.sha256(
    b"costflow_semantic_exact_h|PostgreSQL disposable"
).hexdigest()


def _calculation_identity() -> dict[str, str]:
    profile = REQUIRED_ORACLE_PROFILES["calculation_2_2_0_p1"]
    return {
        "profile_id": "calculation_2_2_0_p1",
        "version": str(profile["version"]),
        "commit": str(profile["commit"]),
        "tree": str(profile["tree"]),
        "tag": str(profile["tag"]),
    }


@pytest.fixture(autouse=True)
def _bind_test_calculation_root(monkeypatch):
    identity = _calculation_identity()
    monkeypatch.setattr(
        mod,
        "verify_oracle_root",
        lambda _root, *, profile_id: dict(identity) if profile_id == "calculation_2_2_0_p1" else {},
    )


def _formal_release_identity(*, oracle_profile_hash: str = "e" * 64) -> dict[str, object]:
    return {
        "release_version": "2.2.2",
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": "C:/tmp/source.tar",
        "source_archive_sha256": "c" * 64,
        "migration_ledger_hash": "d" * 64,
        "canonical_snapshot_sha256": "f" * 64,
        "canonical_snapshot_row_count": 30_685,
        "fixture_manifest_sha256": "1" * 64,
        "runtime_manifest_sha256": "2" * 64,
        "oracle_profile_hash": oracle_profile_hash,
        "database_fingerprint": FAKE_DATABASE_FINGERPRINT,
    }


def test_evidence_writer_streams_canonical_json_without_whole_payload_buffer(
    tmp_path, monkeypatch
) -> None:
    output = tmp_path / "evidence.json"
    monkeypatch.setattr(
        mod,
        "_canonical_bytes",
        lambda _payload: (_ for _ in ()).throw(AssertionError("whole payload buffered")),
    )

    receipt = mod._write_new(output, {"z": [1, 2], "a": "值"})

    raw = output.read_bytes()
    assert raw == '{"a":"值","z":[1,2]}\n'.encode()
    assert receipt == {
        "path": str(output),
        "bytes": len(raw),
        "sha256": mod._sha256_file(output),
    }


def test_full_active_source_contract_binds_30685_three_sources_and_revisions(tmp_path) -> None:
    source = tmp_path / "active.json"
    records = _active_records()
    source.write_text(json.dumps({"records": records}), encoding="utf-8")

    loaded = mod.load_active_source_manifest(source)
    scenario = mod.build_scenario(
        loaded,
        release_identity=_formal_release_identity(),
        project_master_revision=7,
        cost_code_dict_revision=11,
        parent_amounts={"flow-a": "100.00"},
        source_parent_amounts={"flow-a": "100.00"},
    )

    assert len(loaded) == 30_685
    assert scenario["active_source_manifest"]["source_counts"] == {
        "payment_lark": 2_770,
        "ramp": 3_620,
        "speed_lark": 24_295,
    }
    assert scenario["project_master_revision"] == 7
    assert scenario["project_master_manifest"] == {
        "active_record_count": 438,
        "max_revision": 7,
    }
    assert scenario["cost_code_dict_revision"] == 11
    assert set(scenario["operation_sequence"]) == set(REQUIRED_OPERATION_SEQUENCE)


def test_release_repository_must_be_clean_exact_commit_and_tree(monkeypatch) -> None:
    identity = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": "C:/tmp/source.tar",
        "source_archive_sha256": "c" * 64,
    }

    def clean_run(args, **_kwargs):
        value = identity["commit"] if args[-1] == "HEAD" else identity["tree"]
        if args[1] == "status":
            value = ""
        return type("Completed", (), {"stdout": value})()

    monkeypatch.setattr(mod.subprocess, "run", clean_run)
    mod._verify_repo_identity(identity)

    def dirty_run(args, **_kwargs):
        value = identity["commit"] if args[-1] == "HEAD" else identity["tree"]
        if args[1] == "status":
            value = "?? forged.py"
        return type("Completed", (), {"stdout": value})()

    monkeypatch.setattr(mod.subprocess, "run", dirty_run)
    with pytest.raises(mod.EvidenceInputError, match="release_repository_identity_mismatch"):
        mod._verify_repo_identity(identity)


def test_source_archive_binding_is_calculated_from_actual_file(tmp_path) -> None:
    archive = tmp_path / "source.tar"
    archive.write_bytes(b"exact source bytes")

    binding = mod._source_archive_binding(archive)

    assert binding == {
        "path": str(archive.resolve()),
        "bytes": len(b"exact source bytes"),
        "sha256": hashlib.sha256(b"exact source bytes").hexdigest(),
    }

    snapshot = tmp_path / "snapshot.json"
    snapshot.write_bytes(b'{"records":[]}\n')
    assert mod._input_file_binding(
        snapshot,
        error_code="canonical_snapshot",
    ) == {
        "path": str(snapshot.resolve()),
        "bytes": snapshot.stat().st_size,
        "sha256": hashlib.sha256(snapshot.read_bytes()).hexdigest(),
    }


def test_formal_gate_receipt_carries_the_same_complete_release_identity() -> None:
    identity = _formal_release_identity()

    bound = mod._release_bound_gate(
        {"gate": "BUSINESS_SEMANTIC_PARITY_GATE", "ready": True},
        release_identity=identity,
    )

    assert bound["release_identity"] == identity
    with pytest.raises(mod.EvidenceRuntimeError, match="gate_release_identity_mismatch"):
        mod._release_bound_gate(
            {
                "gate": "BUSINESS_SEMANTIC_PARITY_GATE",
                "ready": True,
                "release_identity": {**identity, "tree": "0" * 40},
            },
            release_identity=identity,
        )


def test_composite_oracle_roots_and_profile_hash_are_bound_together(tmp_path, monkeypatch) -> None:
    recognition_root = tmp_path / "recognition"
    calculation_root = tmp_path / "calculation"
    recognition_root.mkdir()
    calculation_root.mkdir()
    expected = {
        "recognition_2_1_27": {
            "profile_id": "recognition_2_1_27",
            "version": "2.1.27",
            "commit": "08a6e0c0662752ee8797a8a0af288ae02d3932a2",
            "tree": "4edf410f21026441a88e772648a331e3187629db",
        },
        "calculation_2_2_0_p1": {
            "profile_id": "calculation_2_2_0_p1",
            "version": "2.2.0",
            "tag": "v2.2.0-phase9",
            "commit": "265c93fef12035a72bce302b5893c74e7985a879",
            "tree": "bf7be04e6233a6638cdacbd2206dafef0a1e9759",
        },
    }
    calls = []

    def verify(root: Path, *, profile_id: str):
        calls.append((root.resolve(), profile_id))
        return dict(expected[profile_id])

    monkeypatch.setattr(mod, "verify_oracle_root", verify)

    binding = mod._oracle_profile_binding(
        recognition_root=recognition_root,
        calculation_root=calculation_root,
    )
    profile_hash = mod.oracle_profile_contract_hash()

    assert calls == [
        (recognition_root.resolve(), "recognition_2_1_27"),
        (calculation_root.resolve(), "calculation_2_2_0_p1"),
    ]
    assert binding == {
        "recognition_root": {
            "path": str(recognition_root.resolve()),
            **expected["recognition_2_1_27"],
        },
        "calculation_root": {
            "path": str(calculation_root.resolve()),
            **expected["calculation_2_2_0_p1"],
        },
        "oracle_profile_hash": profile_hash,
    }

    identity = mod._release_identity(
        "a" * 40,
        "b" * 40,
        source_archive={"path": "C:/tmp/source.tar", "sha256": "c" * 64},
        canonical_snapshot={"sha256": "f" * 64},
        migration_ledger={"sha256": "d" * 64},
        fixture_manifest={"sha256": "1" * 64},
        runtime_manifest={"sha256": "2" * 64},
        oracle_profile_hash=profile_hash,
        database_fingerprint=FAKE_DATABASE_FINGERPRINT,
        canonical_snapshot_row_count=30_685,
    )
    assert identity["oracle_profile_hash"] == profile_hash
    assert identity == _formal_release_identity(oracle_profile_hash=profile_hash)


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda rows: rows.pop(), "record_count"),
        (lambda rows: rows[0].update(is_deleted=True), "contains_deleted"),
        (lambda rows: rows[1].update(rows[0]), "identity_duplicate"),
        (lambda rows: rows[0].update(source_key="unknown"), "identity_invalid"),
    ],
)
def test_active_source_contract_fails_closed(tmp_path, mutation, message) -> None:
    rows = _active_records()
    mutation(rows)
    source = tmp_path / "active.json"
    source.write_text(json.dumps({"records": rows}), encoding="utf-8")

    with pytest.raises(mod.EvidenceInputError, match=message):
        mod.load_active_source_manifest(source)


def test_parent_amount_contract_keeps_effective_manual_amount_separate_from_source(
    tmp_path,
) -> None:
    canonical = tmp_path / "canonical.json"
    canonical.write_text(
        json.dumps(
            {
                "records": [
                    {
                        "source_key": "payment_lark",
                        "record_key": "payment-1",
                        "canonical_fields": {
                            "amount": "956.48",
                            "flow_split_amount": "500.00|500.00",
                        },
                    },
                    {
                        "source_key": "speed_lark",
                        "record_key": "speed-1",
                        "canonical_fields": {"amount": "100", "flow_split_amount": ""},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    bound = mod.build_parent_amount_binding(
        canonical,
        {
            "payment_lark:payment-1": "999.00",
            "speed_lark:speed-1": "100.00",
        },
    )

    assert bound == {
        "effective_parent_amounts": {
            "payment_lark:payment-1": "999.00",
            "speed_lark:speed-1": "100.00",
        },
        "source_parent_amounts": {
            "payment_lark:payment-1": "956.48",
            "speed_lark:speed-1": "100",
        },
    }


def test_parent_amount_binding_fails_closed_on_identity_drift(tmp_path) -> None:
    canonical = tmp_path / "canonical.json"
    canonical.write_text(
        json.dumps(
            {
                "records": [
                    {
                        "source_key": "ramp",
                        "record_key": "ramp-1",
                        "canonical_fields": {"amount": "10", "flow_split_amount": ""},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(mod.EvidenceInputError, match="identity_mismatch"):
        mod.build_parent_amount_binding(canonical, {"ramp:other": "10"})


def test_parent_amount_binding_uses_mature_speed_payment_leaf_sums(
    tmp_path,
) -> None:
    canonical = tmp_path / "canonical.json"
    canonical.write_text(
        json.dumps(
            {
                "records": [
                    {
                        "source_key": "payment_lark",
                        "record_key": "payment-1",
                        "canonical_fields": {"amount": "10.00"},
                    },
                    {
                        "source_key": "speed_lark",
                        "record_key": "speed-1",
                        "canonical_fields": {"amount": "20.00"},
                    },
                    {
                        "source_key": "ramp",
                        "record_key": "ramp-1",
                        "canonical_fields": {"amount": "30.00"},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    legacy_db = tmp_path / "legacy.sqlite"
    with sqlite3.connect(legacy_db) as db:
        db.executescript(
            """
            create table flow_transactions (
                record_key text primary key,
                source_key text not null
            );
            create table split_rows (
                row_id text primary key,
                parent_row_id text,
                record_key text,
                split_amount real,
                is_deleted integer not null
            );
            insert into flow_transactions values
                ('payment-1', 'payment_lark'),
                ('speed-1', 'speed_lark');
            insert into split_rows values
                ('payment-leaf-1', null, 'payment-1', 5.00, 0),
                ('payment-leaf-2', null, 'payment-1', 5.01, 0),
                ('speed-leaf-1', null, 'speed-1', 20.00, 0);
            """
        )

    bound = mod.build_parent_amount_binding(
        canonical,
        {
            "payment_lark:payment-1": "10.00",
            "speed_lark:speed-1": "20.00",
            "ramp:ramp-1": "30.00",
        },
        legacy_db_path=legacy_db,
    )

    assert bound["effective_parent_amounts"] == {
        "payment_lark:payment-1": "10.01",
        "speed_lark:speed-1": "20.0",
        "ramp:ramp-1": "30.00",
    }
    assert bound["source_parent_amounts"] == {
        "payment_lark:payment-1": "10.00",
        "speed_lark:speed-1": "20.00",
        "ramp:ramp-1": "30.00",
    }
    assert bound["mature_oracle_receipt"]["record_count"] == 2
    assert bound["mature_oracle_receipt"]["declared_difference_count"] == 1
    assert len(bound["mature_oracle_receipt"]["effective_parent_amounts_sha256"]) == 64


def test_adapter_execution_is_real_and_rejects_static_or_sensitive_output(tmp_path) -> None:
    scenario = tmp_path / "scenario.json"
    scenario.write_text("{}", encoding="utf-8")
    output = tmp_path / "legacy.json"
    spec = {
        "argv": ["{python}", "{adapter}", "--scenario", "{scenario}", "--output", "{output}"],
        "timeout_seconds": 10,
        "tracked_script": str(ROOT / "scripts" / "phase9_semantic_parity.py"),
        "tracked_repo_path": "scripts/phase9_semantic_parity.py",
        "tracked_git_blob": "a" * 40,
        "tracked_sha256": "b" * 64,
    }
    payload = {"execution_path": "legacy_canonical_pure"}

    def runner(argv, **kwargs):
        assert kwargs["shell"] is False
        assert str(scenario) in argv
        Path(argv[-1]).write_text(json.dumps(payload), encoding="utf-8")
        return _Completed(0)

    actual = mod.run_adapter(
        spec,
        scenario_path=scenario,
        output_path=output,
        side="legacy",
        runner=runner,
    )
    assert {key: actual[key] for key in payload} == payload
    assert actual["producer_binding"]["returncode"] == 0
    assert len(actual["producer_binding"]["scenario_sha256"]) == 64

    output.unlink()
    payload = {
        "source_project_token": "Project A",
        "source_project_tokens": ["Project A", "Project B"],
        "summary_source_project_tokens": ["Project A"],
    }
    allowed = mod.run_adapter(
        spec,
        scenario_path=scenario,
        output_path=output,
        side="legacy",
        runner=runner,
    )
    assert {key: allowed[key] for key in payload} == payload

    forbidden = (
        "token",
        "access_token",
        "refresh_token",
        "preview_token",
        "lease_token",
        "token_hash",
        "password",
        "secret",
        "dsn",
        "private_key",
    )
    for key in forbidden:
        output.unlink()
        payload = {key: "redacted"}
        with pytest.raises(mod.EvidenceRuntimeError, match="sensitive_evidence_key"):
            mod.run_adapter(
                spec,
                scenario_path=scenario,
                output_path=output,
                side="legacy",
                runner=runner,
            )

    output.unlink()
    payload = {"endpoint": "postgresql://user:private@localhost/db"}
    with pytest.raises(mod.EvidenceRuntimeError, match="sensitive_evidence_value"):
        mod.run_adapter(
            spec,
            scenario_path=scenario,
            output_path=output,
            side="legacy",
            runner=runner,
        )


def test_managed_semantic_loopback_runtime_binds_identity_and_stops_process(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release_identity = {
        "release_version": "2.2.2",
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_path": str(tmp_path / "source.tar"),
        "source_archive_sha256": "c" * 64,
        "migration_ledger_hash": "d" * 64,
        "canonical_snapshot_sha256": "e" * 64,
        "canonical_snapshot_row_count": 30_685,
        "fixture_manifest_sha256": "f" * 64,
        "runtime_manifest_sha256": "1" * 64,
        "oracle_profile_hash": "2" * 64,
        "database_fingerprint": "c" * 64,
    }
    contract_path = tmp_path / "semantic-loopback-runtime.json"
    contract_path.write_text(
        json.dumps(
            {
                "schema": "costflow.semantic_loopback_runtime.v1",
                "formal_terminal": True,
                "release_identity": release_identity,
                "api_url": "http://127.0.0.1:8765",
                "dsn_env": "FORMAL_SEMANTIC_DSN",
                "database_fingerprint": "c" * 64,
                "org_id": "local",
                "project_id": "S0014",
                "identities": {
                    "account_a": {
                        "user_id": "11111111-1111-4111-8111-111111111111",
                        "role": "super_admin",
                        "token_env": "FORMAL_ACCOUNT_A_TOKEN",
                        "session_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                    },
                    "account_b": {
                        "user_id": "22222222-2222-4222-8222-222222222222",
                        "role": "editor",
                        "token_env": "FORMAL_ACCOUNT_B_TOKEN",
                        "session_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("FORMAL_SEMANTIC_DSN", "postgresql://u:secret@127.0.0.1/db")
    monkeypatch.setenv("FORMAL_ACCOUNT_A_TOKEN", "token-a-secret")
    monkeypatch.setenv("FORMAL_ACCOUNT_B_TOKEN", "token-b-secret")
    observed = {}

    class Process:
        pid = 4321

        def poll(self):
            return None

        def terminate(self):
            observed["terminated"] = True

        def wait(self, timeout):
            observed["wait_timeout"] = timeout
            return 0

        def kill(self):
            observed["killed"] = True

    def popen(argv, **kwargs):
        observed["argv"] = argv
        observed["env"] = kwargs["env"]
        return Process()

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    def health_open(request, **_kwargs):
        observed["health_url"] = request.full_url
        return Response()

    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda argv, **_kwargs: (
            observed.__setitem__("taskkill_argv", argv)
            or subprocess.CompletedProcess(argv, 0, b"", b"")
        ),
    )

    monkeypatch.setenv("COSTFLOW_UNRELATED_ADMIN_DSN", "postgresql://admin:secret@host/db")
    monkeypatch.setenv(
        mod.SEMANTIC_CLEANUP_DSN_ENV,
        "postgresql://cleanup@127.0.0.1/costflow_semantic_test",
    )
    monkeypatch.setenv("COSTFLOW_UNRELATED_ACCESS_TOKEN", "unrelated-token")
    monkeypatch.setenv(mod.SEMANTIC_LOOPBACK_SERVER_ENV, "ambient")
    monkeypatch.setenv("SUPABASE_URL", "https://ambient.invalid")
    monkeypatch.setenv("PHASE9_SERVICE_ROLE_KEY", "ambient-role-key")
    monkeypatch.setenv(
        "PHASE9_STAGING_DATABASE_URL",
        "postgresql://ambient:secret@127.0.0.1:5432/other_run",
    )

    with mod.managed_semantic_loopback_runtime(
        contract_path,
        release_identity=release_identity,
        database_fingerprint="c" * 64,
        dsn_env="FORMAL_SEMANTIC_DSN",
        popen=popen,
        health_open=health_open,
    ) as runtime_env:
        assert runtime_env["COSTFLOW_SEMANTIC_API_URL"] == "http://127.0.0.1:8765"
        assert runtime_env["COSTFLOW_SEMANTIC_ACCOUNT_A_SESSION_ID"] == (
            "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        )
        assert runtime_env["COSTFLOW_SEMANTIC_ACCOUNT_B_SESSION_ID"] == (
            "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        )
        assert runtime_env["COSTFLOW_SEMANTIC_LOOPBACK_WORKERS"] == "1"
        assert runtime_env[mod.SEMANTIC_CLEANUP_DSN_ENV].endswith("/costflow_semantic_test")
        assert mod.SEMANTIC_LOOPBACK_SERVER_ENV not in runtime_env
        assert "COSTFLOW_UNRELATED_ADMIN_DSN" not in runtime_env
        assert "COSTFLOW_UNRELATED_ACCESS_TOKEN" not in runtime_env
        assert "SUPABASE_URL" not in runtime_env
        assert "PHASE9_SERVICE_ROLE_KEY" not in runtime_env
        assert "PHASE9_STAGING_DATABASE_URL" not in runtime_env

    command_text = " ".join(observed["argv"])
    assert "token-a-secret" not in command_text
    assert "secret" not in command_text
    assert observed["health_url"] == "http://127.0.0.1:8765/health"
    assert observed["env"][mod.SEMANTIC_LOOPBACK_SERVER_ENV] == "1"
    assert mod.SEMANTIC_CLEANUP_DSN_ENV not in observed["env"]
    assert observed["taskkill_argv"] == ["taskkill", "/PID", "4321", "/T", "/F"]
    assert "terminated" not in observed
    assert observed["wait_timeout"] == 10

    for name in (
        "source.tar",
        "canonical-snapshot.json",
        "migration-ledger.json",
        "fixture-manifest.json",
        "runtime-manifest.json",
        "active-source.json",
    ):
        (tmp_path / name).write_text(f"{name}\n", encoding="utf-8")
    monkeypatch.setattr(mod, "_verify_repo_identity", lambda _identity: None)
    monkeypatch.setattr(
        mod,
        "_oracle_profile_binding",
        lambda **_kwargs: {"oracle_profile_hash": "2" * 64},
    )
    monkeypatch.setattr(
        mod,
        "load_terminal_dsn",
        lambda **_kwargs: type("TerminalDsn", (), {"value": lambda self: "dsn"})(),
    )
    monkeypatch.setattr(mod, "inspect_cloud_database_fingerprint", lambda _dsn: "9" * 64)
    monkeypatch.setattr(
        mod,
        "load_active_source_manifest",
        lambda _path: [None] * mod.PRODUCTION_ACTIVE_ROWS,
    )

    class SessionCursor:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, _sql, _params):
            return None

        def fetchall(self):
            return [
                {"session_id": row["session_id"], "user_id": row["user_id"]}
                for row in json.loads(contract_path.read_text(encoding="utf-8"))[
                    "identities"
                ].values()
            ]

    class SessionConnection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def cursor(self):
            return SessionCursor()

    monkeypatch.setattr(
        mod,
        "_postgres_connect",
        lambda _connect: lambda _dsn: SessionConnection(),
    )
    prepared_path = tmp_path / "prepared-semantic-loopback-runtime.json"
    prepared = mod.prepare_semantic_runtime_contract(
        mod.argparse.Namespace(
            template=contract_path,
            api_url="http://127.0.0.1:8766",
            cloud_dsn_env="FORMAL_SEMANTIC_DSN",
            cloud_dsn_password_file_env="",
            expected_commit="a" * 40,
            expected_tree="b" * 40,
            source_archive=tmp_path / "source.tar",
            active_source_manifest=tmp_path / "active-source.json",
            canonical_snapshot=tmp_path / "canonical-snapshot.json",
            migration_ledger=tmp_path / "migration-ledger.json",
            fixture_manifest=tmp_path / "fixture-manifest.json",
            runtime_manifest=tmp_path / "runtime-manifest.json",
            recognition_root=tmp_path,
            calculation_root=tmp_path,
            output=prepared_path,
        )
    )
    prepared_contract = mod._semantic_runtime_contract(prepared_path)
    assert prepared["ready"] is True
    assert prepared["active_session_count"] == 2
    assert prepared_contract["api_url"] == "http://127.0.0.1:8766"
    assert prepared_contract["database_fingerprint"] == "9" * 64
    assert prepared_contract["release_identity"]["commit"] == "a" * 40
    assert prepared_contract["release_identity"]["tree"] == "b" * 40

    mismatched = dict(release_identity, commit="d" * 40)
    with pytest.raises(mod.EvidenceInputError, match="runtime_release_identity_mismatch"):
        with mod.managed_semantic_loopback_runtime(
            contract_path,
            release_identity=mismatched,
            database_fingerprint="c" * 64,
            dsn_env="FORMAL_SEMANTIC_DSN",
            popen=popen,
            health_open=health_open,
        ):
            pass


def test_semantic_loopback_runtime_uses_tracked_selector_server_entry() -> None:
    command = mod._semantic_loopback_runtime_command("http://127.0.0.1:8765")

    assert command == [
        mod.sys.executable,
        "-m",
        "scripts.phase9_semantic_parity_cloud_adapter",
        "--serve-loopback",
    ]


def test_adapter_failure_retains_only_safe_child_error_code(tmp_path) -> None:
    scenario = tmp_path / "scenario.json"
    scenario.write_text("{}", encoding="utf-8")
    output = tmp_path / "cloud.json"
    spec = {
        "argv": ["{python}", "{adapter}", "--scenario", "{scenario}", "--output", "{output}"],
        "timeout_seconds": 10,
        "tracked_script": str(ROOT / "scripts" / "phase9_semantic_parity.py"),
    }

    def runner(_argv, **_kwargs):
        return _Completed(
            2,
            stdout=('{"ready":false,"error_code":"actual_view_numeric_value_invalid"}\n'),
            stderr="postgresql://runner:private@127.0.0.1/db",
        )

    with pytest.raises(mod.EvidenceRuntimeError, match="cloud_adapter_failed") as caught:
        mod.run_adapter(
            spec,
            scenario_path=scenario,
            output_path=output,
            side="cloud",
            runner=runner,
        )

    assert caught.value.detail_code == "actual_view_numeric_value_invalid"
    assert "private" not in str(caught.value)


def test_adapter_failure_ignores_unsafe_child_error_text(tmp_path) -> None:
    scenario = tmp_path / "scenario.json"
    scenario.write_text("{}", encoding="utf-8")
    output = tmp_path / "cloud.json"
    spec = {
        "argv": ["{python}", "{adapter}", "--scenario", "{scenario}", "--output", "{output}"],
        "timeout_seconds": 10,
        "tracked_script": str(ROOT / "scripts" / "phase9_semantic_parity.py"),
    }

    def runner(_argv, **_kwargs):
        return _Completed(
            2,
            stdout='{"error_code":"postgresql://runner:private@127.0.0.1/db"}\n',
            stderr="token=private",
        )

    with pytest.raises(mod.EvidenceRuntimeError) as caught:
        mod.run_adapter(
            spec,
            scenario_path=scenario,
            output_path=output,
            side="cloud",
            runner=runner,
        )

    assert caught.value.detail_code is None
    assert str(caught.value) == "cloud_adapter_failed"


def test_adapters_are_fixed_tracked_paths_not_caller_specs(monkeypatch) -> None:
    repo_path = mod.LEGACY_ADAPTER_PATH
    script_bytes = (mod.ROOT / repo_path).read_bytes()
    monkeypatch.setattr(
        mod,
        "_git_blob_bytes",
        lambda **_kwargs: ("a" * 40, script_bytes),
    )
    monkeypatch.setattr(mod, "_git_worktree_blob_id", lambda **_kwargs: "a" * 40)

    loaded = mod._tracked_adapter_spec(repo_path, expected_commit="b" * 40)

    assert loaded["tracked_repo_path"] == repo_path
    assert loaded["tracked_git_blob"] == "a" * 40
    assert loaded["argv"][1] == "{adapter}"
    assert not hasattr(mod.main, "legacy_adapter")


def test_adapter_binding_accepts_crlf_checkout_and_rejects_real_mutation(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "--quiet"], cwd=repo, check=True)
    subprocess.run(
        ["git", "config", "user.email", "costflow-test@example.invalid"],
        cwd=repo,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "CostFlow Test"],
        cwd=repo,
        check=True,
    )
    (repo / ".gitattributes").write_text("*.py text\n", encoding="utf-8")
    script = repo / "adapter.py"
    script.write_bytes(b"value = 1\nprint(value)\n")
    subprocess.run(["git", "add", ".gitattributes", "adapter.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "--quiet", "-m", "fixture"], cwd=repo, check=True)
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    script.write_bytes(b"value = 1\r\nprint(value)\r\n")
    spec = mod._tracked_adapter_spec(
        "adapter.py",
        expected_commit=commit,
        root=repo,
    )
    assert (
        spec["tracked_git_blob"]
        == subprocess.run(
            ["git", "rev-parse", f"{commit}:adapter.py"],
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    )

    script.write_bytes(b"value = 2\r\nprint(value)\r\n")
    with pytest.raises(mod.EvidenceInputError, match="adapter_exact_h_binding_mismatch"):
        mod._tracked_adapter_spec(
            "adapter.py",
            expected_commit=commit,
            root=repo,
        )


def test_evidence_requires_every_rule_operation_view_and_real_cloud_trace() -> None:
    scenario = _scenario()
    legacy = _evidence(scenario, side="legacy")
    cloud = _evidence(scenario, side="cloud")

    mod.validate_adapter_evidence(legacy, side="legacy", scenario=scenario)
    mod.validate_adapter_evidence(cloud, side="cloud", scenario=scenario)

    account_preferences = deepcopy(cloud)
    account_b_view = account_preferences["clients"]["account_b"]["actual_views"]["cost_summary"]
    account_b_view["source"]["snapshot"]["payload"]["preferences"] = {
        "view_key": "cost_summary",
        "preferences": {"column_order": ["summary_dynamic_cost"]},
    }
    account_b_view["source"]["snapshot_hash"] = canonical_surface_hash(
        account_b_view["source"]["snapshot"]
    )
    account_preferences["execution_trace"]["raw_view_receipts"]["account_b"]["cost_summary"][
        "response_hash"
    ] = account_b_view["source"]["snapshot_hash"]
    mod.validate_adapter_evidence(
        account_preferences,
        side="cloud",
        scenario=scenario,
    )

    for key, value in (
        ("rule_invocations", legacy["rule_invocations"][:-1]),
        ("operations", {"create": legacy["operations"]["create"]}),
        ("views", {"flow": legacy["views"]["flow"]}),
    ):
        changed = deepcopy(legacy)
        changed[key] = value
        with pytest.raises(mod.EvidenceRuntimeError):
            mod.validate_adapter_evidence(changed, side="legacy", scenario=scenario)

    changed_cloud = deepcopy(cloud)
    changed_cloud["execution_trace"]["jobs"][0]["status"] = "running"
    with pytest.raises(mod.EvidenceRuntimeError, match="job_trace"):
        mod.validate_adapter_evidence(changed_cloud, side="cloud", scenario=scenario)

    missing_actual_view = deepcopy(cloud)
    missing_actual_view["actual_views"].pop("payment")
    with pytest.raises(mod.EvidenceRuntimeError, match="actual_view_set"):
        mod.validate_adapter_evidence(
            missing_actual_view,
            side="cloud",
            scenario=scenario,
        )

    invalid_raw_receipt = deepcopy(cloud)
    invalid_raw_receipt["execution_trace"]["raw_view_receipts"]["account_b"]["cost_summary"][
        "content_hash"
    ] = "not-a-hash"
    with pytest.raises(mod.EvidenceRuntimeError, match="raw_view_receipt_invalid"):
        mod.validate_adapter_evidence(
            invalid_raw_receipt,
            side="cloud",
            scenario=scenario,
        )

    mismatched_raw_response = deepcopy(cloud)
    mismatched_raw_response["execution_trace"]["raw_view_receipts"]["account_a"]["cost_summary"][
        "response_hash"
    ] = "0" * 64
    with pytest.raises(
        mod.EvidenceRuntimeError,
        match="runtime_manifest_snapshot_mismatch",
    ):
        mod.validate_adapter_evidence(
            mismatched_raw_response,
            side="cloud",
            scenario=scenario,
        )

    tampered_actual_view = deepcopy(cloud)
    tampered_actual_view["actual_views"]["cost_summary"]["summary"]["record_count"] = 2
    tampered_actual_view["clients"]["account_a"]["actual_views"] = deepcopy(
        tampered_actual_view["actual_views"]
    )
    tampered_actual_view["clients"]["account_b"]["actual_views"] = deepcopy(
        tampered_actual_view["actual_views"]
    )
    with pytest.raises(mod.EvidenceRuntimeError, match="actual_view_surface_binding_invalid"):
        mod.validate_adapter_evidence(
            tampered_actual_view,
            side="cloud",
            scenario=scenario,
        )

    mismatched_manifest = deepcopy(cloud)
    mismatched_manifest["execution_trace"]["runtime_manifest_receipts"]["account_a"][
        "cost_summary"
    ]["revision"] = "10"
    with pytest.raises(
        mod.EvidenceRuntimeError,
        match="runtime_manifest_snapshot_mismatch",
    ):
        mod.validate_adapter_evidence(
            mismatched_manifest,
            side="cloud",
            scenario=scenario,
        )


def test_cloud_postgres_readback_binds_source_revisions_api_and_jobs() -> None:
    scenario = _scenario()
    cloud = _evidence(scenario, side="cloud")
    cloud["execution_trace"]["api_requests"].append(
        {
            "method": "POST",
            "path": "/jobs/run-once",
            "status_code": 200,
            "operation_id": "operation-1:run",
        }
    )
    connection = _Connection(scenario)
    fingerprint = mod.inspect_cloud_database_fingerprint(
        "postgresql://runner@127.0.0.1:55432/costflow_semantic_exact_h",
        connect=lambda _dsn: connection,
    )
    assert fingerprint == scenario["release_identity"]["database_fingerprint"]

    binding = mod.inspect_cloud_postgres(
        "postgresql://runner@127.0.0.1:55432/costflow_semantic_exact_h",
        scenario=scenario,
        cloud_evidence=cloud,
        connect=lambda _dsn: connection,
    )

    assert binding["engine"] == "postgresql"
    assert binding["mode"] == "shadow"
    assert binding["source_record_count"] == len(scenario["normalized_source_records"])
    assert binding["api_operation_count"] == 1
    assert binding["succeeded_job_count"] == 1
    assert len(binding["database_fingerprint"]) == 64

    wrong_database = deepcopy(scenario)
    wrong_database["release_identity"]["database_fingerprint"] = "0" * 64
    with pytest.raises(mod.EvidenceRuntimeError, match="database_fingerprint_mismatch"):
        mod.inspect_cloud_postgres(
            "postgresql://runner@127.0.0.1:55432/costflow_semantic_exact_h",
            scenario=wrong_database,
            cloud_evidence=cloud,
            connect=lambda _dsn: connection,
        )

    with pytest.raises(mod.EvidenceInputError, match="not_disposable_loopback"):
        mod.inspect_cloud_postgres(
            "postgresql://runner@production.example:5432/postgres",
            scenario=scenario,
            cloud_evidence=cloud,
            connect=lambda _dsn: connection,
        )


def test_cloud_postgres_readback_reports_exact_durable_operation_drift() -> None:
    scenario = _scenario()
    cloud = _evidence(scenario, side="cloud")
    cloud["execution_trace"]["api_requests"][0]["operation_id"] = "operation-missing"

    with pytest.raises(
        mod.EvidenceRuntimeError,
        match="cloud_api_operation_readback_mismatch",
    ) as caught:
        mod.inspect_cloud_postgres(
            "postgresql://runner@localhost:55432/costflow_semantic_exact_h",
            scenario=scenario,
            cloud_evidence=cloud,
            connect=lambda _dsn: _Connection(scenario),
        )

    assert caught.value.child_outcome == {
        "stage": "database_readback",
        "id": "cloud_api_operations",
        "expected_ids": ["operation-missing"],
        "observed_ids": ["operation-1"],
        "missing_ids": ["operation-missing"],
        "extra_ids": ["operation-1"],
    }


def test_cloud_postgres_readback_rejects_source_or_job_drift() -> None:
    scenario = _scenario()
    cloud = _evidence(scenario, side="cloud")
    source_drift = _Connection(scenario)
    source_drift.records[0]["revision"] += 1
    with pytest.raises(mod.EvidenceRuntimeError, match="source_manifest_mismatch"):
        mod.inspect_cloud_postgres(
            "postgresql://runner@localhost:55432/costflow_semantic_exact_h",
            scenario=scenario,
            cloud_evidence=cloud,
            connect=lambda _dsn: source_drift,
        )

    job_drift = _Connection(scenario)
    job_drift.job_status = "running"
    with pytest.raises(mod.EvidenceRuntimeError, match="job_readback_mismatch"):
        mod.inspect_cloud_postgres(
            "postgresql://runner@localhost:55432/costflow_semantic_exact_h",
            scenario=scenario,
            cloud_evidence=cloud,
            connect=lambda _dsn: job_drift,
        )


class _Completed:
    def __init__(
        self,
        returncode: int,
        *,
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class _Cursor:
    def __init__(self, connection) -> None:
        self.connection = connection
        self.sql = ""

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, params=()):
        self.sql = " ".join(str(sql).lower().split())
        self.params = params

    def fetchone(self):
        if "current_database" in self.sql:
            return {
                "database": "costflow_semantic_exact_h",
                "server_version": "PostgreSQL disposable",
            }
        if "cloud_project_master" in self.sql:
            return dict(self.connection.scenario["project_master_manifest"])
        if "cloud_cost_code_dict" in self.sql:
            return {"revision": self.connection.scenario["cost_code_dict_revision"]}
        return None

    def fetchall(self):
        if "from source_transactions" in self.sql:
            return deepcopy(self.connection.records)
        if "from business_mutations" in self.sql:
            return [{"operation_id": "operation-1"}]
        if "from business_compute_jobs" in self.sql:
            return [
                {
                    "job_id": "job-1",
                    "status": self.connection.job_status,
                    "output_revision": 9,
                }
            ]
        return []


class _Connection:
    def __init__(self, scenario) -> None:
        self.scenario = scenario
        self.records = deepcopy(scenario["normalized_source_records"])
        self.job_status = "succeeded"

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return _Cursor(self)


def _active_records() -> list[dict[str, object]]:
    rows = []
    for source, count in mod.PRODUCTION_SOURCE_COUNTS.items():
        rows.extend(
            {
                "source_key": source,
                "record_key": f"{source}:{index:05d}",
                "revision": index % 17,
                "is_deleted": False,
            }
            for index in range(count)
        )
    return rows


def _scenario() -> dict[str, object]:
    records = [
        {"source_key": "payment_lark", "record_key": "p-1", "revision": 1},
        {"source_key": "ramp", "record_key": "r-1", "revision": 2},
        {"source_key": "speed_lark", "record_key": "s-1", "revision": 3},
    ]
    return mod.build_scenario(
        records,
        release_identity=_formal_release_identity(),
        project_master_revision=7,
        cost_code_dict_revision=11,
        parent_amounts={"flow-a": "100.00"},
        source_parent_amounts={"flow-a": "100.00"},
    )


def test_adapter_evidence_rejects_rule_profile_reassignment() -> None:
    scenario = _scenario()
    evidence = _evidence(scenario, side="legacy")
    contract_rule = next(
        item for item in evidence["rule_invocations"] if item["rule_id"] == "contract.attribution"
    )
    contract_rule["oracle_profile"] = "recognition_2_1_27"

    with pytest.raises(mod.EvidenceRuntimeError, match="legacy_oracle_profile_mismatch"):
        mod.validate_adapter_evidence(evidence, side="legacy", scenario=scenario)


def test_adapter_evidence_rejects_public_base_profile_or_approval_drift() -> None:
    scenario = _scenario()
    evidence = _evidence(scenario, side="legacy")
    finance_rule = next(
        item for item in evidence["rule_invocations"] if item["rule_id"] == "finance.six_metrics"
    )
    finance_rule["base_oracle_profile"] = "calculation_2_2_0_p1"

    with pytest.raises(mod.EvidenceRuntimeError, match="legacy_base_oracle_profile_forbidden"):
        mod.validate_adapter_evidence(evidence, side="legacy", scenario=scenario)

    evidence = _evidence(scenario, side="cloud")
    finance_rule = next(
        item for item in evidence["rule_invocations"] if item["rule_id"] == "finance.six_metrics"
    )
    finance_rule["approval_reference"] = "unapproved"

    with pytest.raises(mod.EvidenceRuntimeError, match="cloud_approval_reference_mismatch"):
        mod.validate_adapter_evidence(evidence, side="cloud", scenario=scenario)


@pytest.mark.parametrize(
    ("rule_id", "field", "replacement"),
    [
        ("recognition.project", "oracle_version", "2.2.2"),
        ("recognition.project", "oracle_commit", "0" * 40),
        ("recognition.project", "oracle_tree", "1" * 40),
        ("finance.six_metrics", "reason", "Reason for Payment"),
        (
            "finance.six_metrics",
            "override_order",
            ["approved_2_2_2_override", "calculation_2_2_0_p1"],
        ),
    ],
)
def test_adapter_evidence_rejects_code_owned_oracle_metadata_drift(
    rule_id: str,
    field: str,
    replacement,
) -> None:
    scenario = _scenario()
    evidence = _evidence(scenario, side="cloud")
    rule = next(item for item in evidence["rule_invocations"] if item["rule_id"] == rule_id)
    rule[field] = replacement

    with pytest.raises(
        mod.EvidenceRuntimeError,
        match=rf"cloud_{field}_mismatch",
    ):
        mod.validate_adapter_evidence(evidence, side="cloud", scenario=scenario)


def test_adapter_evidence_requires_explicit_null_non_git_identity_fields() -> None:
    scenario = _scenario()
    evidence = _evidence(scenario, side="legacy")
    rule = next(
        item
        for item in evidence["rule_invocations"]
        if item["rule_id"] == "mutation.revision_idempotency"
    )
    assert rule["oracle_version"] is None
    assert rule["oracle_commit"] is None
    assert rule["oracle_tree"] is None
    rule.pop("oracle_version")

    with pytest.raises(
        mod.EvidenceRuntimeError,
        match="legacy_oracle_version_mismatch",
    ):
        mod.validate_adapter_evidence(evidence, side="legacy", scenario=scenario)


def test_legacy_operations_bind_transport_not_business_oracle() -> None:
    scenario = _scenario()
    evidence = _evidence(scenario, side="legacy")
    evidence["operation_transport_profiles"]["create"] = "calculation_2_2_0_p1"

    with pytest.raises(
        mod.EvidenceRuntimeError,
        match="legacy_operation_transport_profile_invalid",
    ):
        mod.validate_adapter_evidence(evidence, side="legacy", scenario=scenario)

    legacy_field = _evidence(scenario, side="legacy")
    legacy_field["operation_oracle_sources"] = legacy_field.pop("operation_transport_profiles")
    with pytest.raises(
        mod.EvidenceRuntimeError,
        match="legacy_operation_transport_profiles_incomplete",
    ):
        mod.validate_adapter_evidence(legacy_field, side="legacy", scenario=scenario)


def test_legacy_view_section_provenance_rejects_data_or_action_mislabel() -> None:
    scenario = _scenario()
    for section, replacement in (
        (
            "widget.data",
            {
                "oracle_profile": "approved_2_2_2_override",
                "approval_reference": REQUIRED_ORACLE_PROFILES["approved_2_2_2_override"][
                    "approval_reference"
                ],
            },
        ),
        (
            "widget.actions",
            {
                "oracle_profile": "calculation_2_2_0_p1",
                "approval_reference": None,
            },
        ),
    ):
        evidence = _evidence(scenario, side="legacy")
        receipt = evidence["view_oracle_sources"]["cost_report"][section]
        receipt.update(replacement)
        with pytest.raises(
            mod.EvidenceRuntimeError,
            match=(f"legacy_view_oracle_section_receipt_invalid:cost_report:{section}"),
        ):
            mod.validate_adapter_evidence(
                evidence,
                side="legacy",
                scenario=scenario,
            )


def test_evidence_validator_reopens_module_bytes_and_symbols() -> None:
    scenario = _scenario()
    for failure, expected in (
        ("missing_module", "module_bytes_mismatch"),
        ("missing_symbol", "module_symbols_missing"),
    ):
        evidence = _evidence(scenario, side="legacy")
        binding = evidence["views"]["payment"]["widget_oracle_binding"]
        if failure == "missing_module":
            module_receipts = [
                {
                    "module": "costflow.views.missing_oracle_module",
                    "relative_path": "costflow/views/missing_oracle_module.py",
                    "sha256": "0" * 64,
                    "symbols": ["build_rows"],
                }
            ]
        else:
            module_receipts = deepcopy(binding["module_receipts"])
            module_receipts[0]["symbols"] = ["not_a_declared_symbol"]
        binding["module_receipts"] = module_receipts
        binding["worker_receipt_hash"] = legacy_adapter.canonical_hash(
            {
                "input_hashes": binding["input_hashes"],
                "input_descriptors": binding["input_descriptors"],
                "module_receipts": module_receipts,
                "payload_hash": binding["payload_hash"],
            }
        )
        evidence["composite_oracle"]["widget_oracles"]["payment"] = binding
        with pytest.raises(
            mod.EvidenceRuntimeError,
            match=f"legacy_widget_oracle:payment_{expected}",
        ):
            mod.validate_adapter_evidence(
                evidence,
                side="legacy",
                scenario=scenario,
            )


def _record(identity: str) -> dict[str, object]:
    return {
        field: (
            identity
            if field == "record_identity"
            else False
            if field == "deleted"
            else 1
            if field == "revision"
            else "0"
        )
        for field in SEMANTIC_COMPARISON_FIELDS
    }


def _evidence(scenario: dict[str, object], *, side: str) -> dict[str, object]:
    record = _record("record-1")
    binding = {
        "source_content_hash": scenario["active_source_manifest"]["content_hash"],
        "project_master_revision": scenario["project_master_revision"],
        "project_master_manifest": scenario["project_master_manifest"],
        "cost_code_dict_revision": scenario["cost_code_dict_revision"],
        **scenario["release_identity"],
    }
    view = {
        "details": [deepcopy(record)],
        "footer": {"dynamic_cost": "0"},
        "summary": {"dynamic_cost": "0"},
        "revision": "revision-1",
    }
    view["content_hash"] = mod.canonical_hash(
        {
            "details": view["details"],
            "footer": view["footer"],
            "summary": view["summary"],
        }
    )
    payload = {
        "execution_path": (
            "legacy_canonical_pure" if side == "legacy" else "cloud_api_job_postgres"
        ),
        "oracle_profile_hash": scenario["release_identity"]["oracle_profile_hash"],
        "input_binding": binding,
        "rule_invocations": [
            {
                "rule_id": rule_id,
                "status": "passed",
                "result_hash": "d" * 64,
                **oracle_rule_audit_metadata(rule_id),
                **({} if side == "legacy" else {"producer": "postgresql:tracked_readback"}),
            }
            for rule_id in sorted(REQUIRED_RULE_IDS)
        ],
        "differential_fixtures": {
            fixture_id: [deepcopy(record)] for fixture_id in CLOUD_FIXTURE_EVIDENCE
        },
        "leaf_rows": [
            {
                field: (
                    True
                    if field in {"effective", "is_leaf"}
                    else False
                    if field == "deleted"
                    else 0
                    if field == "occurrence"
                    else {}
                    if field
                    in {
                        "recognition_rule",
                        "manual_override_state",
                        "vendor_attribution",
                        "other_attribution",
                    }
                    else []
                    if field == "contract_attribution"
                    else "leaf-1"
                )
                for field in LEAF_COMPARISON_FIELDS
            }
        ],
        "operations": {operation: [deepcopy(record)] for operation in REQUIRED_OPERATION_SEQUENCE},
        "views": {view_key: deepcopy(view) for view_key in REQUIRED_VIEW_KEYS},
    }
    if side == "legacy":
        calculation_identity = _calculation_identity()
        module_path = ROOT / "costflow" / "views" / "presenter.py"
        widget_receipts = {
            view_key: (
                lambda worker_payload, input_payload, input_hash: {
                    "schema_version": "costflow.composite_widget_oracle_worker.v1",
                    "payload": worker_payload,
                    "input_hashes": {"fixture": input_hash},
                    "input_descriptors": {
                        "fixture": {
                            "schema_version": "costflow.canonical_oracle_input.v1",
                            "payload": input_payload,
                            "sha256": input_hash,
                        }
                    },
                    "module_receipts": [
                        {
                            "module": "costflow.views.presenter",
                            "relative_path": "costflow/views/presenter.py",
                            "sha256": mod._sha256_file(module_path),
                            "symbols": ["build_rows"],
                        }
                    ],
                }
            )(
                (
                    {
                        key: value
                        for key, value in dict(_empty_widget(view_key) or {}).items()
                        if key
                        not in {
                            "capture_action",
                            "history_action",
                            "export_authority",
                        }
                    }
                    if view_key == "cost_report"
                    else dict(_empty_widget(view_key) or {})
                ),
                {"view_key": view_key, "fixture": "exact-2.2.0"},
                legacy_adapter.canonical_hash({"view_key": view_key, "fixture": "exact-2.2.0"}),
            )
            for view_key in COMPOSITE_WIDGET_FIELDS
        }
        payment_override_receipt = {
            "approval_id": "D221-023",
            "classification": "APPROVED_2_2_2_OVERRIDE",
            "aggregation_rule": "DECIMAL_SUM_THEN_ROUND_HALF_UP_2DP",
            "detail_surfaces_equal": True,
            "rejected_legacy_total": "5432120.54",
            "approved_total": "5448687.17",
            "input_hash": legacy_adapter.canonical_hash({"incurred_total": "5432120.54"}),
            "output_hash": legacy_adapter.canonical_hash({"incurred_total": "5448687.17"}),
        }
        payment_override_hash = legacy_adapter.canonical_hash(payment_override_receipt)
        widget_receipts["payment"]["input_hashes"]["payment_d221_023_approved_override"] = (
            payment_override_hash
        )
        widget_receipts["payment"]["input_descriptors"]["payment_d221_023_approved_override"] = {
            "schema_version": "costflow.canonical_oracle_input.v1",
            "payload": payment_override_receipt,
            "sha256": payment_override_hash,
        }
        widget_bindings = legacy_adapter._bind_widget_oracles(
            payload["views"],
            widget_receipts,
            calculation_identity=calculation_identity,
            calculation_root=ROOT,
        )
        display_payload = _cost_code_display_oracle_fixture()
        cost_code_view = payload["views"]["cost_code"]
        cost_code_view["footer"] = [_record("__totals__:subject_contract_amount")]
        cost_code_view["content_hash"] = mod.canonical_hash(
            {
                "details": cost_code_view["details"],
                "footer": cost_code_view["footer"],
                "summary": cost_code_view["summary"],
            }
        )
        display_binding = legacy_adapter._bind_cost_code_display_oracle(
            cost_code_view,
            {
                "schema_version": "costflow.cost_code_display_oracle_worker.v1",
                "payload": display_payload,
                "input_hashes": {
                    "fixture": legacy_adapter.canonical_hash({"fixture": "cost-code-display"})
                },
                "input_descriptors": {
                    "fixture": {
                        "schema_version": "costflow.canonical_oracle_input.v1",
                        "payload": {"fixture": "cost-code-display"},
                        "sha256": legacy_adapter.canonical_hash({"fixture": "cost-code-display"}),
                    }
                },
                "module_receipts": [
                    {
                        "module": "costflow.views.presenter",
                        "relative_path": "costflow/views/presenter.py",
                        "sha256": mod._sha256_file(module_path),
                        "symbols": ["build_rows", "build_footer_row"],
                    }
                ],
            },
            calculation_identity=calculation_identity,
            calculation_root=ROOT,
        )
        payload["composite_oracle"] = {
            "calculation": calculation_identity,
            "widget_oracles": widget_bindings,
            "cost_code_display_oracle": display_binding,
        }
        payload["operation_transport_profiles"] = {
            operation: "current_cloud_architecture" for operation in REQUIRED_OPERATION_SEQUENCE
        }
        payload["view_oracle_sources"] = legacy_adapter._view_oracle_section_sources(
            payload["views"],
            widget_bindings,
            approved_finance_views={
                "cost_summary",
                "metrics",
                "payment",
                "cost_report",
                "off_process_cost",
            },
        )
        payload["fixture_oracle_sources"] = {
            fixture_id: "calculation_2_2_0_p1" for fixture_id in CLOUD_FIXTURE_EVIDENCE
        }
    if side == "cloud":
        payload["actual_views"] = {
            view_key: _actual_runtime_view(view_key) for view_key in REQUIRED_VIEW_KEYS
        }
        payload["clients"] = {
            "account_a": {
                "views": deepcopy(payload["views"]),
                "actual_views": deepcopy(payload["actual_views"]),
            },
            "account_b": {
                "views": deepcopy(payload["views"]),
                "actual_views": deepcopy(payload["actual_views"]),
            },
        }
        payload["execution_trace"] = {
            "api_requests": [
                {
                    "method": "POST",
                    "path": "/jobs",
                    "status_code": 200,
                    "operation_id": "operation-1",
                }
            ],
            "jobs": [
                {
                    "job_id": "job-1",
                    "job_type": "rebuild_split_rows",
                    "status": "succeeded",
                    "output_revision": 9,
                }
            ],
            "raw_view_receipts": {
                account: {
                    view_key: {
                        "revision": payload["actual_views"][view_key]["source"]["snapshot"][
                            "revision"
                        ],
                        "content_hash": payload["actual_views"][view_key]["source"]["snapshot"][
                            "content_hash"
                        ],
                        "response_hash": payload["actual_views"][view_key]["source"][
                            "snapshot_hash"
                        ],
                    }
                    for view_key in REQUIRED_VIEW_KEYS
                }
                for account in ("account_a", "account_b")
            },
            "runtime_manifest_receipts": {
                account: {
                    view_key: {
                        "revision": payload["actual_views"][view_key]["source"]["manifest"][
                            "revision"
                        ],
                        "content_hash": payload["actual_views"][view_key]["source"]["manifest"][
                            "content_hash"
                        ],
                        "manifest_hash": payload["actual_views"][view_key]["source"][
                            "manifest_hash"
                        ],
                    }
                    for view_key in REQUIRED_VIEW_KEYS
                }
                for account in ("account_a", "account_b")
            },
        }
    return payload


def _cost_code_display_oracle_fixture() -> dict[str, object]:
    amount_fields = {
        "bg_price",
        "bg_amount",
        "subject_dynamic_cost",
        "subject_incurred_dynamic_cost",
        "subject_unincurred_dynamic_cost",
        "subject_budget_overrun",
        "subject_budget_surplus",
        "subject_contract_amount",
        "flow_amount",
        "split_amount",
    }
    columns = [
        {
            "key": key,
            "label": key,
            "group_id": "cost-code",
            "editable": False,
            "width": 120,
            "align": "right" if key in amount_fields else "left",
            "dropdown": None,
            "multi_select": False,
            "is_amount": key in amount_fields,
            "is_percent": False,
            "no_footer_sum": False,
            "description": "",
            "field_key": key,
        }
        for key in COST_CODE_DISPLAY_FIELDS
    ]
    cells = {key: "" for key in COST_CODE_DISPLAY_FIELDS}
    cells["cc_code"] = "01-00-0000 General"
    cells["subject_contract_names"] = "Contract A"
    cells["subject_contract_amount"] = "0 / —"
    footer_cells = {key: "" for key in COST_CODE_DISPLAY_FIELDS}
    footer_cells["subject_contract_amount"] = "0.00"
    hierarchy_fields = [
        "display_ordinal",
        "identity",
        "parent_identity",
        "source_row_id",
        "record_id",
        "level",
        "is_group",
        "merge_identity",
        "cost_code_level",
        "default_collapsed",
        "shared_columns",
        "span_overrides",
    ]
    return {
        "schema_version": "costflow.cost_code_display_oracle.v1",
        "columns": columns,
        "column_keys": list(COST_CODE_DISPLAY_FIELDS),
        "rows": [
            {
                "display_ordinal": 0,
                "identity": "scope:01-00-0000",
                "parent_identity": "",
                "source_row_id": "cc-01-00-0000",
                "record_id": -1,
                "level": 0,
                "is_group": True,
                "merge_identity": "scope:01-00-0000",
                "cost_code_level": 1,
                "default_collapsed": False,
                "shared_columns": [],
                "span_overrides": {},
                "cells": cells,
                "contract_display": {
                    "scope_text": "Contract A",
                    "amount_text": "0 / —",
                    "scope_lines": ["Contract A"],
                    "amount_lines": [
                        {
                            "ordinal": 1,
                            "contract_amount": "0",
                            "paid_amount": "—",
                            "display": "0 / —",
                        }
                    ],
                },
            }
        ],
        "footer": {
            "identity": "__totals__",
            "cells": footer_cells,
            "numeric_cells": {"subject_contract_amount": "0"},
        },
        "legacy_numeric_oracle_omissions": {
            "nonnumeric_display_fields": [
                column["key"] for column in columns if not column["is_amount"]
            ],
            "structured_display_fields": ["subject_contract_amount"],
            "hierarchy_fields": hierarchy_fields,
        },
    }


def test_actual_view_surface_normalizes_qt_display_amounts() -> None:
    cost_code = _actual_runtime_view(
        "cost_code",
        value_overrides={
            "bg_amount": "1,234.50",
            "flow_amount": "",
        },
    )
    fee_category = _actual_runtime_view(
        "fee_category",
        rows_override=[
            {
                "row_key": "fee-General",
                "entity_type": "fee_category",
                "entity_id": "General",
                "row_revision": 9,
                "values": {
                    "fee_category": "General",
                    "fee_budget_amount": "2,345.60",
                    "fee_incurred_dynamic_cost": "1,234.50",
                    "fee_unincurred_dynamic_cost": "",
                    "fee_dynamic_cost": "",
                    "fee_budget_overrun": "",
                    "fee_budget_surplus": "",
                },
            }
        ],
    )
    worker_roster = _actual_runtime_view(
        "worker_roster",
        rows_override=[
            {
                "row_key": "worker-1",
                "entity_type": "worker_roster",
                "entity_id": "worker-1",
                "row_revision": 9,
                "values": {
                    "id": "worker-1",
                    "worker_name": "Worker",
                    "labor_trade": "",
                    "day_rate": "",
                    "hour_rate": "",
                    "scope_cost_code": "",
                    "recognized_name": "",
                    "wk_applied_amount": "",
                },
            }
        ],
    )

    assert cost_code["surface_error"] == ""
    cost_details = {
        row["record_identity"]: row for row in cost_code["canonical_surface"]["details"]
    }
    assert cost_details["display:scope:01-00-0000"]["amount"] == "0"

    assert fee_category["surface_error"] == ""
    fee_details = {
        row["record_identity"]: row for row in fee_category["canonical_surface"]["details"]
    }
    assert fee_details["fee-General:fee_budget_amount"]["amount"] == "2345.6"
    assert fee_details["fee-General:fee_incurred_dynamic_cost"]["incurred_cost"] == "1234.5"
    assert "fee-General:fee_dynamic_cost" not in fee_details

    assert worker_roster["surface_error"] == ""
    assert worker_roster["canonical_surface"]["details"][0]["paid_amount"] == "0"


@pytest.mark.parametrize("invalid_amount", ["not-an-amount", "12,34"])
def test_actual_view_surface_rejects_non_numeric_qt_display_amount(
    invalid_amount,
) -> None:
    actual = _actual_runtime_view(
        "fee_category",
        rows_override=[
            {
                "row_key": "fee-General",
                "entity_type": "fee_category",
                "entity_id": "General",
                "row_revision": 9,
                "values": {
                    "fee_category": "General",
                    "fee_budget_amount": invalid_amount,
                    "fee_incurred_dynamic_cost": "",
                    "fee_unincurred_dynamic_cost": "",
                    "fee_dynamic_cost": "",
                    "fee_budget_overrun": "",
                    "fee_budget_surplus": "",
                },
            }
        ],
    )

    assert actual["surface_error"] == "actual_view_numeric_value_invalid"


def test_actual_view_surface_rejects_unallocated_fee_category_forecast() -> None:
    actual = _actual_runtime_view(
        "fee_category",
        rows_override=[
            {
                "row_key": "fee-General",
                "entity_type": "fee_category",
                "entity_id": "General",
                "row_revision": 9,
                "values": {
                    "fee_category": "General",
                    "fee_budget_amount": "100.00",
                    "fee_incurred_dynamic_cost": "25.00",
                    "fee_unincurred_dynamic_cost": "75.00",
                    "fee_dynamic_cost": "",
                    "fee_budget_overrun": "",
                    "fee_budget_surplus": "",
                },
            }
        ],
    )

    assert (
        actual["surface_error"]
        == "actual_view_fee_category_unallocated_value_present"
    )


def _actual_runtime_view(
    view_key: str,
    *,
    rows_override: list[dict[str, object]] | None = None,
    value_overrides: dict[str, object] | None = None,
) -> dict[str, object]:
    scope_key = "project-1"
    financial = build_financial_contract([], scope_key=scope_key)
    widget = _empty_widget(view_key)
    presentation = {
        "kind": view_key,
        "source_schema_version": f"{view_key}.test.v1",
        "metadata": {"financial_contract": financial},
    }
    if widget is not None:
        presentation["widget_payload"] = widget
    rows: list[dict[str, object]] = []
    if view_key == "cost_code":
        values = {key: "" for key in COST_CODE_DISPLAY_FIELDS}
        values.update({field: "0" for field in CORRECTNESS_VALUE_FIELDS["cost_code"]})
        values.update(
            {
                "row_kind": "header",
                "parent_row_key": "",
                "row_id": "cc-01-00-0000",
                "record_id": -1,
                "level": 0,
                "cost_code_level": 1,
                "is_group": True,
                "merge_group": "cc-01-00-0000",
                "default_collapsed": False,
                "shared_columns": [],
                "span_overrides": {},
                "scope_cost_code": "01-00-0000",
                "subject_contract_names": "Contract A",
                "subject_contract_amount": "0 / —",
            }
        )
        rows = [
            {
                "row_key": "scope:01-00-0000",
                "entity_type": "cost_code_scope",
                "entity_id": "01-00-0000",
                "row_revision": 9,
                "values": values,
            }
        ]
    if rows_override is not None:
        rows = deepcopy(rows_override)
    if value_overrides:
        assert len(rows) == 1
        rows[0]["values"].update(value_overrides)
    payload = {
        "schema_version": "cloud_ui_snapshot.v1",
        "view_key": view_key,
        "complete": True,
        "projection_revision": f"{view_key}:9",
        "generated_at": "2026-07-19T00:00:00Z",
        "rows": rows,
        "presentation": presentation,
    }
    content_hash = canonical_surface_hash(payload)
    manifest = {
        "scope_key": scope_key,
        "revision": f"{view_key}:9",
        "content_hash": content_hash,
        "event_sequence": 9,
        "generated_at": "2026-07-19T00:00:00Z",
        "projections": [
            {
                "view_key": view_key,
                "revision": f"{view_key}:9",
                "content_hash": content_hash,
                "event_sequence": 9,
            }
        ],
    }
    snapshot = {
        "view_key": view_key,
        "scope_key": scope_key,
        "revision": f"{view_key}:9",
        "content_hash": content_hash,
        "event_sequence": 9,
        "generated_at": "2026-07-19T00:00:00Z",
        "payload": payload,
    }
    footer = {field: 0 for field in CORRECTNESS_FOOTER_FIELDS.get(view_key, ())}
    if view_key == "contract_ledger":
        footer = {
            "led_contract_amount": 0,
            "led_scope_split_amount": 0,
        }
    elif view_key == "worker_roster":
        footer = {"wk_applied_amount": 0}
    elif view_key == "off_process_cost":
        footer = {"op_amount": 0, "op_paid_amount": 0}
    summary = {
        "record_count": len(rows),
        **dict(financial["metrics"]),
        "financial_revision": financial["revision"],
        "financial_content_hash": financial["content_hash"],
        "widget_payload": widget or {},
    }
    return build_actual_view_evidence(
        view_key=view_key,
        scope_key=scope_key,
        snapshot_response=snapshot,
        manifest_response=manifest,
        footer=footer,
        summary=summary,
    )


def _empty_widget(view_key: str) -> dict[str, object] | None:
    if view_key not in COMPOSITE_WIDGET_FIELDS:
        return None
    if view_key == "project_budget":
        return {
            "schema_version": "project_budget_widget.v1",
            "project_id": "project-1",
            "project_ids": ["project-1"],
            "versions": [],
            "tabs": [],
            "current_version_id": "",
            "current_version": None,
            "summary": {},
        }
    if view_key == "payment":
        timelines = {key: {} for key in ("month", "week", "half_month", "quarter")}
        return {
            "schema_version": "payment_widget.v1",
            "granularity": "month",
            "timelines": {},
            "timelines_by_granularity": timelines,
            "desc_by_code": {},
            "project_names": {},
            "amounts_by_project": {},
            "combined_by_code": {},
            "all_codes": [],
            "budget_total_by_project": {},
            "incurred_total_by_project": {},
        }
    if view_key == "metrics":
        return {
            "schema_version": "metrics_widget.v1",
            "building": {"rows": []},
            "benchmark": {"rows": []},
            "contract": {"rows": []},
            "available_benchmarks": [],
        }
    return {
        "schema_version": "cost_report_widget.v1",
        "snapshots": [],
        "capture_action": {},
        "history_action": {},
        "export_authority": "cloud_snapshot_payload",
    }

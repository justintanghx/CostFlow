from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from business_api.jobs import KNOWN_JOB_TYPES
from business_api.postgres_mutations import MUTATION_HANDLERS
from business_api.semantic_parity_producers import CLOUD_VIEW_PATHS
from costflow.services.business_api_source_imports import (
    BUSINESS_FILE_IMPORT_TYPES,
    SOURCE_FILE_IMPORT_TYPES,
)
from scripts import phase9_authority_job_receipts as job_receipts
from scripts import phase9_full_cloud_authority_terminal as authority
from scripts.phase9_full_cloud_authority_terminal import (
    JOB_RECEIPT_SCHEMA,
    RECEIPT_SCHEMA,
    SCHEMA,
    RealPostgres,
    RealUiDriver,
    TerminalExecutionError,
    TerminalInputError,
    _assert_clean_checkout,
    _job_rows_from_actual_receipts,
    _scope_off_process_payload,
    _validate_authority_trace,
    _view_receipts,
    load_scenario,
    main,
    run_terminal,
    source_contract,
    unresolved_contract,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _scenario(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict]:
    fixture = tmp_path / "fixture.csv"
    fixture.write_text("id,amount\n1,1\n", encoding="utf-8")
    archive = tmp_path / "source.tar"
    archive.write_bytes(b"bound-source")
    contract = source_contract()
    raw = {
        "schema": SCHEMA,
        "binding": {
            "release_version": "2.2.2",
            "commit": "a" * 40,
            "tree": "b" * 40,
            "source_archive_path": str(archive),
            "source_archive_sha256": _sha256(archive),
            "migration_ledger_hash": "c" * 64,
            "canonical_snapshot_sha256": "d" * 64,
            "canonical_snapshot_row_count": 30_685,
            "fixture_manifest_sha256": "e" * 64,
            "runtime_manifest_sha256": "f" * 64,
            "oracle_profile_hash": "1" * 64,
            "database_fingerprint": "2" * 64,
        },
        "runtime": {
            "api_url": "http://127.0.0.1:8765",
            "dsn_env": "AUTHORITY_TEST_DSN",
            "token_a_env": "AUTHORITY_TOKEN_A",
            "token_b_env": "AUTHORITY_TOKEN_B",
            "token_denied_env": "AUTHORITY_TOKEN_DENIED",
            "sessions": {
                "a": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "b": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                "denied": "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
            },
            "project_id": "project-1",
        },
        "ui_runtime": {
            "org_id": "local",
            "account_a_env": "COSTFLOW_UI_ACCOUNT_A",
            "account_b_env": "COSTFLOW_UI_ACCOUNT_B",
        },
        "imports": [
            {
                "import_type": identity,
                "file": str(fixture),
                "sha256": _sha256(fixture),
                **(
                    {
                        "import_mode": "snapshot",
                        "form_key": "other_ramp",
                        "snapshot_mode": "complete_form",
                        "identity_version": "ramp.identity.v2",
                    }
                    if identity == "source_ramp"
                    else {}
                ),
            }
            for identity in contract["imports"]
        ],
        "mutations": [
            {**identity, "request": dict(identity)} for identity in contract["mutations"]
        ],
        "jobs": [
            {"job_type": identity, "request": {"job_type": identity}}
            for identity in contract["jobs"]
        ],
    }
    raw["shipping_registry"] = authority._shipping_registry_binding()
    raw["ui_driver_binding"] = authority._fixed_ui_driver_descriptor()
    runtime_contract_path = tmp_path / "semantic-loopback-runtime.json"
    runtime_contract_path.write_text(
        json.dumps(
            {
                "schema": "costflow.semantic_loopback_runtime.v1",
                "formal_terminal": True,
                "release_identity": raw["binding"],
                "api_url": raw["runtime"]["api_url"],
                "dsn_env": raw["runtime"]["dsn_env"],
                "database_fingerprint": raw["binding"]["database_fingerprint"],
                "org_id": "local",
                "project_id": raw["runtime"]["project_id"],
                "identities": {
                    "account_a": {
                        "user_id": "11111111-1111-4111-8111-111111111111",
                        "role": "super_admin",
                        "token_env": raw["runtime"]["token_a_env"],
                        "session_id": raw["runtime"]["sessions"]["a"],
                    },
                    "account_b": {
                        "user_id": "22222222-2222-4222-8222-222222222222",
                        "role": "editor",
                        "token_env": raw["runtime"]["token_b_env"],
                        "session_id": raw["runtime"]["sessions"]["b"],
                    },
                    "denied": {
                        "user_id": "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
                        "role": "guest",
                        "token_env": raw["runtime"]["token_denied_env"],
                        "session_id": raw["runtime"]["sessions"]["denied"],
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    raw["runtime"]["managed_runtime_contract"] = {
        "path": str(runtime_contract_path),
        "sha256": _sha256(runtime_contract_path),
    }
    ramp_contract_path = tmp_path / "phase3-ramp-staging-contract.json"
    ramp_contract_path.write_text(
        json.dumps(
            {
                "contract_id": authority.PHASE3_RAMP_STAGING_CONTRACT_ID,
                "legacy_snapshot_sha256": "3" * 64,
            }
        ),
        encoding="utf-8",
    )
    raw["ramp_staging_contract"] = authority._ramp_staging_contract_descriptor(ramp_contract_path)

    def validate_test_receipt(*, payload, contract, binding, expected_form):
        assert contract == {
            "contract_id": authority.PHASE3_RAMP_STAGING_CONTRACT_ID,
            "legacy_snapshot_sha256": "3" * 64,
        }
        assert payload["binding"] == binding
        assert payload["form_key"] == expected_form
        return payload

    monkeypatch.setattr(
        authority,
        "_validate_ramp_focused_receipt",
        validate_test_receipt,
    )
    raw["ramp_receipts"] = []
    for form_key, expected in authority.RAMP_FORM_INPUTS.items():
        receipt_path = tmp_path / f"{form_key}-receipt.json"
        receipt_path.write_text(
            json.dumps(
                {
                    "schema": authority.RAMP_FOCUSED_RECEIPT_SCHEMA,
                    "ready": True,
                    "form_key": form_key,
                    "import_type": "source_ramp",
                    "source_key": "ramp",
                    "snapshot_mode": "complete_form",
                    "identity_version": "ramp.identity.v2",
                    "receipt_status": "applied",
                    "qt_api_postgres": True,
                    "canonical_snapshot_sha256": raw["binding"]["canonical_snapshot_sha256"],
                    "binding": raw["binding"],
                    "input_row_count": expected["row_count"],
                    "input_file_sha256": expected["file_sha256"],
                }
            ),
            encoding="utf-8",
        )
        raw["ramp_receipts"].append(
            authority._ramp_receipt_descriptor(
                receipt_path,
                expected_form=form_key,
                binding=raw["binding"],
                contract=authority._ramp_contract_payload(raw["ramp_staging_contract"]),
            )
        )
    monkeypatch.setenv("AUTHORITY_TEST_DSN", "postgresql://u:p@127.0.0.1/costflow_staging_gate")
    monkeypatch.setenv(
        "COSTFLOW_SEMANTIC_CLEANUP_DSN",
        "postgresql://admin:p@127.0.0.1/costflow_staging_gate",
    )
    monkeypatch.setenv("AUTHORITY_TOKEN_A", "token-a")
    monkeypatch.setenv("AUTHORITY_TOKEN_B", "token-b")
    monkeypatch.setenv("AUTHORITY_TOKEN_DENIED", "token-denied")
    path = tmp_path / "scenario.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    return path, raw


def test_source_contract_is_derived_from_shipping_registries() -> None:
    contract = source_contract()

    assert contract["imports"] == sorted(
        set(SOURCE_FILE_IMPORT_TYPES.values()) | BUSINESS_FILE_IMPORT_TYPES
    )
    assert contract["mutations"] == [
        {"operation": operation, "entity_type": entity_type}
        for operation, entity_type in sorted(MUTATION_HANDLERS)
    ]
    assert contract["jobs"] == sorted(KNOWN_JOB_TYPES)
    assert contract["views"] == sorted(CLOUD_VIEW_PATHS)
    assert contract["cardinality"] == {"imports": 11, "mutations": len(MUTATION_HANDLERS), "jobs": 10, "views": 14}
    assert contract["currency_authority"] == "USD"


def test_prepare_import_fixture_set_generates_all_real_server_parser_inputs(
    tmp_path: Path,
) -> None:
    output = tmp_path / "full-cloud-import-fixtures"

    manifest = authority.prepare_import_fixture_set(output)

    assert manifest["schema"] == "costflow.full_cloud_import_fixture_set.v1"
    assert [row["import_type"] for row in manifest["imports"]] == source_contract()["imports"]
    assert len(manifest["imports"]) == 11
    assert all(row["parsed_row_count"] == 1 for row in manifest["imports"])
    assert all(Path(row["file"]).is_file() for row in manifest["imports"])
    assert all(_sha256(Path(row["file"])) == row["sha256"] for row in manifest["imports"])
    ramp = next(row for row in manifest["imports"] if row["import_type"] == "source_ramp")
    assert {
        key: ramp[key] for key in ("import_mode", "form_key", "snapshot_mode", "identity_version")
    } == {
        "import_mode": "snapshot",
        "form_key": "other_ramp",
        "snapshot_mode": "complete_form",
        "identity_version": "ramp.identity.v2",
    }
    manifest_path = output / "fixture-manifest.json"
    assert json.loads(manifest_path.read_text(encoding="utf-8")) == manifest

    with pytest.raises(TerminalInputError, match="terminal_output_exists"):
        authority.prepare_import_fixture_set(output)


def test_main_prepares_import_fixture_set_without_terminal_execution(
    tmp_path: Path,
) -> None:
    output = tmp_path / "cli-fixtures"

    assert main(["--prepare-import-fixtures", str(output)]) == 0

    manifest = json.loads((output / "fixture-manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema"] == authority.IMPORT_FIXTURE_SET_SCHEMA
    assert len(manifest["imports"]) == 11


def test_shipping_reachability_receipt_mechanically_proves_cloud_entry_guards() -> None:
    receipt = authority._shipping_reachability_receipt()

    assert receipt["passed"] is True
    assert receipt["sync_engine_shipping_reachable"] is False
    assert receipt["local_authority_shipping_reachable"] is False
    assert receipt["reachable_local_authority_modules"] == []
    assert "costflow.services.cost_code_override_service" in receipt["excluded_modules"]
    entry = receipt["entry_authority"]
    assert entry["passed"] is True
    assert all(entry["checks"].values())
    assert {
        "cloud_edit_guard_precedes_local_edit",
        "cloud_view_guard_precedes_local_grid",
        "login_gate_precedes_window_show",
        "AnalysisMixin._v2_analysis_overrides",
        "AnalysisMixin._v2_analysis_overrides_uncached",
        "AnalysisMixin._v2_save_analysis_override",
        "AnalysisMixin._v2_cost_code_override_service",
        "AnalysisMixin._v2_save_cost_code_override",
        "GridMixin._v2_cost_code_overrides_fp",
    } == set(entry["checks"])
    assert all(source["bytes"] > 0 for source in entry["sources"])
    assert all(len(source["sha256"]) == 64 for source in entry["sources"])
    runtime_audit = receipt["runtime_authority_audit"]
    assert runtime_audit["ready"] is True
    assert runtime_audit["blocking_issues"] == []
    assert runtime_audit["local_raw_source_findings"] == []
    assert len(runtime_audit["contract_sha256"]) == 64


def test_shipping_reachability_fails_when_entry_guard_receipt_is_red(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        authority,
        "_shipping_entry_authority_receipt",
        lambda _root: {"passed": False},
    )

    with pytest.raises(
        TerminalExecutionError,
        match="shipping_local_authority_reachable",
    ):
        authority._shipping_reachability_receipt()


def test_prepare_mode_generates_exact_matrices_from_shipping_registries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _path, raw = _scenario(tmp_path, monkeypatch)
    fixture_root = tmp_path / "generated-fixtures"
    authority.prepare_import_fixture_set(fixture_root)
    fixture_manifest_path = fixture_root / "fixture-manifest.json"
    raw["binding"]["fixture_manifest_sha256"] = _sha256(fixture_manifest_path)
    seed_runtime_path = Path(raw["runtime"]["managed_runtime_contract"]["path"])
    business_runtime = json.loads(seed_runtime_path.read_text(encoding="utf-8"))
    business_runtime["release_identity"] = raw["binding"]
    business_runtime["identities"]["account_a"]["session_id"] = (
        "33333333-3333-4333-8333-333333333333"
    )
    business_runtime["identities"]["account_b"]["session_id"] = (
        "44444444-4444-4444-8444-444444444444"
    )
    business_runtime_path = tmp_path / "business-runtime.json"
    business_runtime_path.write_text(json.dumps(business_runtime), encoding="utf-8")
    monkeypatch.setattr(
        authority,
        "load_business_performance_binding",
        lambda _scenario, _gate: {
            "binding": raw["binding"],
            "business_evidence": {
                "producer_inputs": {
                    "fixture_manifest": {
                        "path": str(fixture_manifest_path),
                        "bytes": fixture_manifest_path.stat().st_size,
                        "sha256": _sha256(fixture_manifest_path),
                    },
                    "cloud_runtime_contract": {
                        "path": str(business_runtime_path),
                        "sha256": _sha256(business_runtime_path),
                    },
                }
            },
        },
    )
    seed = {
        "schema": SCHEMA,
        "binding": raw["binding"],
        "runtime": raw["runtime"],
        "ui_runtime": raw["ui_runtime"],
        "prepare_inputs": {
            "fixture_manifest": {
                "path": str(fixture_manifest_path),
                "sha256": _sha256(fixture_manifest_path),
            }
        },
    }
    seed_path = tmp_path / "prepare-seed.json"
    seed_path.write_text(json.dumps(seed), encoding="utf-8")
    output = tmp_path / "prepared-scenario.json"

    prepared = authority.prepare_scenario(
        seed_path,
        output,
        business_scenario_path=tmp_path / "business-scenario.json",
        business_gate_path=tmp_path / "business-gate.json",
        source_archive_path=Path(raw["binding"]["source_archive_path"]),
        ramp_staging_contract_path=Path(raw["ramp_staging_contract"]["path"]),
        ramp_receipt_paths={row["form_key"]: Path(row["path"]) for row in raw["ramp_receipts"]},
    )

    assert prepared["shipping_registry"] == authority._shipping_registry_binding()
    assert prepared["ui_driver_binding"] == authority._fixed_ui_driver_descriptor()
    assert "ui_driver" not in prepared
    assert len(prepared["imports"]) == 11
    assert len(prepared["mutations"]) == len(MUTATION_HANDLERS)
    assert len(prepared["jobs"]) == 10
    assert prepared["mutations"] == [
        {
            "operation": row["operation"],
            "entity_type": row["entity_type"],
            "request": row["request"],
        }
        for row in sorted(
            authority.mutation_scenarios(),
            key=lambda item: (item["operation"], item["entity_type"]),
        )
    ]
    assert prepared["jobs"] == [
        {"job_type": job_type, "request": {"job_type": job_type}}
        for job_type in sorted(KNOWN_JOB_TYPES)
    ]
    assert prepared["shipping_registry"]["cardinality"]["views"] == 14
    assert prepared["binding"] == raw["binding"]
    runtime_contract = json.loads(
        Path(prepared["runtime"]["managed_runtime_contract"]["path"]).read_text(encoding="utf-8")
    )
    assert runtime_contract["release_identity"] == raw["binding"]
    assert prepared["runtime"]["sessions"] == {
        "a": "33333333-3333-4333-8333-333333333333",
        "b": "44444444-4444-4444-8444-444444444444",
        "denied": raw["runtime"]["sessions"]["denied"],
    }
    assert set(load_scenario(output).ramp_receipts) == set(authority.RAMP_FORM_INPUTS)


def test_prepare_mode_accepts_only_bound_generated_fixture_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _path, raw = _scenario(tmp_path, monkeypatch)
    fixture_root = tmp_path / "generated-fixtures"
    fixture_manifest = authority.prepare_import_fixture_set(fixture_root)
    fixture_manifest_path = fixture_root / "fixture-manifest.json"
    fixture_manifest_sha256 = _sha256(fixture_manifest_path)
    raw["binding"]["fixture_manifest_sha256"] = fixture_manifest_sha256
    monkeypatch.setattr(
        authority,
        "load_business_performance_binding",
        lambda _scenario, _gate: {
            "binding": raw["binding"],
            "business_evidence": {
                "producer_inputs": {
                    "fixture_manifest": {
                        "path": str(fixture_manifest_path),
                        "bytes": fixture_manifest_path.stat().st_size,
                        "sha256": fixture_manifest_sha256,
                    },
                    "cloud_runtime_contract": raw["runtime"]["managed_runtime_contract"],
                }
            },
        },
    )
    runtime_contract_path = Path(raw["runtime"]["managed_runtime_contract"]["path"])
    runtime_contract = json.loads(runtime_contract_path.read_text(encoding="utf-8"))
    runtime_contract["release_identity"] = raw["binding"]
    runtime_contract_path.write_text(json.dumps(runtime_contract), encoding="utf-8")
    raw["runtime"]["managed_runtime_contract"]["sha256"] = _sha256(runtime_contract_path)
    for receipt in raw["ramp_receipts"]:
        receipt_path = Path(receipt["path"])
        payload = json.loads(receipt_path.read_text(encoding="utf-8"))
        payload["binding"] = raw["binding"]
        receipt_path.write_text(json.dumps(payload), encoding="utf-8")
    seed = {
        "schema": SCHEMA,
        "binding": raw["binding"],
        "runtime": raw["runtime"],
        "ui_runtime": raw["ui_runtime"],
        "prepare_inputs": {
            "imports": {row["import_type"]: row for row in fixture_manifest["imports"]}
        },
    }
    seed_path = tmp_path / "prepare-seed-from-fixtures.json"
    seed_path.write_text(json.dumps(seed), encoding="utf-8")
    output = tmp_path / "prepared-from-fixtures.json"

    prepared = authority.prepare_scenario(
        seed_path,
        output,
        business_scenario_path=tmp_path / "business-scenario.json",
        business_gate_path=tmp_path / "business-gate.json",
        source_archive_path=Path(raw["binding"]["source_archive_path"]),
        ramp_staging_contract_path=Path(raw["ramp_staging_contract"]["path"]),
        ramp_receipt_paths={row["form_key"]: Path(row["path"]) for row in raw["ramp_receipts"]},
    )

    assert {row["import_type"] for row in prepared["imports"]} == set(
        authority.source_contract()["imports"]
    )

    assert prepared["imports"] == fixture_manifest["imports"]
    roundtrip_output = tmp_path / "prepared-roundtrip.json"
    roundtrip = authority.prepare_scenario(
        output,
        roundtrip_output,
        business_scenario_path=tmp_path / "business-scenario.json",
        business_gate_path=tmp_path / "business-gate.json",
        source_archive_path=Path(raw["binding"]["source_archive_path"]),
        ramp_staging_contract_path=Path(raw["ramp_staging_contract"]["path"]),
        ramp_receipt_paths={row["form_key"]: Path(row["path"]) for row in raw["ramp_receipts"]},
    )
    assert roundtrip["imports"] == prepared["imports"]
    missing_inputs = dict(prepared)
    missing_inputs.pop("imports")
    missing_inputs_path = tmp_path / "prepared-without-imports.json"
    missing_inputs_path.write_text(json.dumps(missing_inputs), encoding="utf-8")
    with pytest.raises(TerminalInputError, match="prepare_inputs_invalid"):
        authority.prepare_scenario(
            missing_inputs_path,
            tmp_path / "prepared-without-imports-output.json",
            business_scenario_path=tmp_path / "business-scenario.json",
            business_gate_path=tmp_path / "business-gate.json",
            source_archive_path=Path(raw["binding"]["source_archive_path"]),
            ramp_staging_contract_path=Path(raw["ramp_staging_contract"]["path"]),
            ramp_receipt_paths={row["form_key"]: Path(row["path"]) for row in raw["ramp_receipts"]},
        )
    invalid_inputs = dict(prepared)
    invalid_inputs["imports"] = {}
    invalid_inputs_path = tmp_path / "prepared-invalid-imports.json"
    invalid_inputs_path.write_text(json.dumps(invalid_inputs), encoding="utf-8")
    with pytest.raises(TerminalInputError, match="prepare_inputs_invalid"):
        authority.prepare_scenario(
            invalid_inputs_path,
            tmp_path / "prepared-invalid-imports-output.json",
            business_scenario_path=tmp_path / "business-scenario.json",
            business_gate_path=tmp_path / "business-gate.json",
            source_archive_path=Path(raw["binding"]["source_archive_path"]),
            ramp_staging_contract_path=Path(raw["ramp_staging_contract"]["path"]),
            ramp_receipt_paths={row["form_key"]: Path(row["path"]) for row in raw["ramp_receipts"]},
        )
    tampered = json.loads(seed_path.read_text(encoding="utf-8"))
    first_import = next(iter(tampered["prepare_inputs"]["imports"].values()))
    first_import["sha256"] = "0" * 64
    seed_path.write_text(json.dumps(tampered), encoding="utf-8")
    second_output = tmp_path / "prepared-from-tampered-fixtures.json"
    with pytest.raises(TerminalInputError, match="import_fixture_invalid"):
        authority.prepare_scenario(
            seed_path,
            second_output,
            business_scenario_path=tmp_path / "business-scenario.json",
            business_gate_path=tmp_path / "business-gate.json",
            source_archive_path=Path(raw["binding"]["source_archive_path"]),
            ramp_staging_contract_path=Path(raw["ramp_staging_contract"]["path"]),
            ramp_receipt_paths={row["form_key"]: Path(row["path"]) for row in raw["ramp_receipts"]},
        )


def test_scenario_rejects_caller_driver_and_missing_ramp_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path, raw = _scenario(tmp_path, monkeypatch)
    raw["ui_driver"] = ["python", "untracked.py"]
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(TerminalInputError, match="caller_driver_command_forbidden"):
        load_scenario(path)

    raw.pop("ui_driver")
    raw["ramp_receipts"].pop()
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(TerminalInputError, match="ramp_receipts_matrix_mismatch"):
        load_scenario(path)


def test_scenario_binds_managed_loopback_runtime_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path, raw = _scenario(tmp_path, monkeypatch)

    scenario = load_scenario(path)

    assert (
        scenario.runtime_contract_path
        == Path(raw["runtime"]["managed_runtime_contract"]["path"]).resolve()
    )
    assert scenario.ui_account_env == (
        ("COSTFLOW_UI_ACCOUNT_A", "11111111-1111-4111-8111-111111111111"),
        ("COSTFLOW_UI_ACCOUNT_B", "22222222-2222-4222-8222-222222222222"),
    )
    contract_path = scenario.runtime_contract_path
    payload = json.loads(contract_path.read_text(encoding="utf-8"))
    payload["release_identity"]["commit"] = "f" * 40
    contract_path.write_text(json.dumps(payload), encoding="utf-8")
    raw["runtime"]["managed_runtime_contract"]["sha256"] = _sha256(contract_path)
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(TerminalInputError, match="runtime_release_identity_mismatch"):
        load_scenario(path)


def test_scenario_rejects_tampered_independent_ramp_staging_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path, raw = _scenario(tmp_path, monkeypatch)
    contract_path = Path(raw["ramp_staging_contract"]["path"])
    contract_path.write_text(
        json.dumps(
            {
                "contract_id": authority.PHASE3_RAMP_STAGING_CONTRACT_ID,
                "legacy_snapshot_sha256": "4" * 64,
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        TerminalInputError,
        match="ramp_staging_contract_binding_mismatch",
    ):
        load_scenario(path)


def test_ramp_receipt_validation_delegates_to_phase3_validator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []

    def validate(*, contract, receipt, expected_binding):
        calls.append((contract, receipt, expected_binding))
        return {**receipt, "validated": True}

    monkeypatch.setattr(
        authority,
        "validate_phase3_ramp_focused_staging_receipt",
        validate,
    )
    payload = {"form_key": "other_ramp"}
    contract = {
        "contract_id": authority.PHASE3_RAMP_STAGING_CONTRACT_ID,
        "legacy_snapshot_sha256": "3" * 64,
    }
    binding = {"commit": "a" * 40}

    assert authority._validate_ramp_focused_receipt(
        payload=payload,
        contract=contract,
        binding=binding,
        expected_form="other_ramp",
    ) == {"form_key": "other_ramp", "validated": True}
    assert calls == [(contract, payload, binding)]


def test_project_bearing_terminal_views_bind_the_same_project_scope_as_direct_pg() -> None:
    project_scoped = {
        "contract_ledger",
        "cost_code",
        "cost_report",
        "cost_summary",
        "fee_category",
        "flow",
        "metrics",
        "off_process_cost",
        "payment",
        "supplier",
    }

    assert all("project_ids={project_id}" in CLOUD_VIEW_PATHS[key] for key in project_scoped)


def test_unresolved_contract_covers_every_identity_without_claiming_pass() -> None:
    payload = unresolved_contract(reason="payload_semantics_unavailable")

    assert payload["ready"] is False
    assert payload["terminal_status"] == "unresolved"
    assert payload["execution_performed"] is False
    assert payload["evidence_role"] == "unresolved_contract_only"
    assert {row["import_type"] for row in payload["receipts"]["imports"]} == set(
        source_contract()["imports"]
    )
    assert len(payload["receipts"]["mutations"]) == len(MUTATION_HANDLERS)
    assert len(payload["receipts"]["jobs"]) == 10
    assert len(payload["receipts"]["views"]) == 14
    assert all(
        row["classification"] == "UNRESOLVED"
        for rows in payload["receipts"].values()
        for row in rows
    )


def test_unresolved_cli_never_returns_green_or_execution_evidence(
    tmp_path: Path,
) -> None:
    output = tmp_path / "unresolved.json"

    exit_code = main(
        [
            "--write-unresolved-contract",
            str(output),
            "--unresolved-reason",
            "fixture_not_ready",
        ]
    )
    payload = json.loads(output.read_text(encoding="utf-8"))

    assert exit_code == 1
    assert payload["ready"] is False
    assert payload["terminal_status"] == "unresolved"
    assert payload["execution_performed"] is False
    assert payload["evidence_role"] == "unresolved_contract_only"


def test_formal_terminal_rejects_preexisting_output_before_loading_scenario(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario_path = tmp_path / "scenario.json"
    scenario_path.write_text("{}", encoding="utf-8")
    output_dir = tmp_path / "existing-output"
    output_dir.mkdir()
    loaded = False

    def forbidden_load(_path: Path):
        nonlocal loaded
        loaded = True
        raise AssertionError("scenario must not load when output exists")

    monkeypatch.setattr(authority, "load_scenario", forbidden_load)

    assert (
        main(
            [
                "--scenario",
                str(scenario_path),
                "--output-dir",
                str(output_dir),
            ]
        )
        == 2
    )
    assert loaded is False
    assert list(output_dir.iterdir()) == []


def test_run_terminal_rejects_preexisting_output_before_any_runtime_call(
    tmp_path: Path,
) -> None:
    output_dir = tmp_path / "existing-direct-output"
    output_dir.mkdir()

    with pytest.raises(TerminalInputError, match="terminal_output_exists"):
        run_terminal(  # type: ignore[arg-type]
            object(),
            output_dir=output_dir,
            http=object(),
            postgres=object(),
            ui=object(),
        )


def test_formal_cli_checks_checkout_before_runtime_or_output_creation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_dir = tmp_path / "new-output"
    scenario = SimpleNamespace(binding={"commit": "a" * 40, "tree": "b" * 40})
    monkeypatch.setattr(authority, "load_scenario", lambda _path: scenario)
    monkeypatch.setattr(
        authority,
        "_assert_clean_checkout",
        lambda _binding: (_ for _ in ()).throw(TerminalInputError("checkout_commit_mismatch")),
    )
    monkeypatch.setattr(
        authority,
        "run_terminal",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("runtime must not start")),
    )

    assert (
        main(
            [
                "--scenario",
                str(tmp_path / "scenario.json"),
                "--output-dir",
                str(output_dir),
            ]
        )
        == 2
    )
    assert not output_dir.exists()


def test_formal_cli_manages_bound_loopback_runtime_around_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    scenario = SimpleNamespace(
        binding={"database_fingerprint": "c" * 64},
        api_url="http://127.0.0.1:8765",
        dsn="postgresql://u:p@127.0.0.1/costflow_semantic_test",
        runtime_contract_path=tmp_path / "runtime-contract.json",
        runtime_dsn_env="AUTHORITY_TEST_DSN",
        ui_account_env=(
            ("COSTFLOW_UI_ACCOUNT_A", "11111111-1111-4111-8111-111111111111"),
            ("COSTFLOW_UI_ACCOUNT_B", "22222222-2222-4222-8222-222222222222"),
        ),
    )
    monkeypatch.setenv("AUTHORITY_TEST_DSN", scenario.dsn)
    monkeypatch.setenv("COSTFLOW_SEMANTIC_CLEANUP_DSN", scenario.dsn)
    monkeypatch.setattr(authority, "load_scenario", lambda _path: scenario)
    monkeypatch.setattr(authority, "_assert_clean_checkout", lambda _binding: None)

    @contextmanager
    def managed(path, **kwargs):
        assert path == scenario.runtime_contract_path
        assert kwargs["release_identity"] == scenario.binding
        assert kwargs["database_fingerprint"] == "c" * 64
        assert callable(kwargs["failure_recorder"])
        events.append("runtime-start")
        try:
            yield {}
        finally:
            events.append("runtime-stop")

    monkeypatch.setattr(authority, "managed_semantic_loopback_runtime", managed)
    monkeypatch.setattr(authority, "RealHttp", lambda _url: object())
    monkeypatch.setattr(authority, "RealPostgres", lambda _dsn: object())
    monkeypatch.setattr(authority, "RealUiDriver", lambda **_kwargs: object())

    def terminal(*_args, **kwargs):
        assert kwargs["job_timeout_seconds"] == 120.0
        events.append("terminal")
        return {"ready": True}

    monkeypatch.setattr(authority, "run_terminal", terminal)

    assert (
        main(
            [
                "--scenario",
                str(tmp_path / "scenario.json"),
                "--output-dir",
                str(tmp_path / "output"),
            ]
        )
        == 0
    )
    assert events == ["runtime-start", "terminal", "runtime-stop"]


def test_formal_cli_threads_explicit_job_timeout_through_complete_runner_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg

    scenario_path, _ = _scenario(tmp_path, monkeypatch)
    runtime = SimpleNamespace(close_calls=0)
    owner = SimpleNamespace(close_calls=0)
    connections = iter((runtime, owner))
    observed_timeouts: list[float] = []

    async def close_runtime() -> None:
        runtime.close_calls += 1

    async def close_owner() -> None:
        owner.close_calls += 1

    runtime.close = close_runtime
    owner.close = close_owner

    async def connect(_dsn, **_kwargs):
        return next(connections)

    async def collect(
        scenario,
        *,
        http,
        connection,
        fixture_connection,
        run_id,
        job_timeout_seconds,
    ):
        assert http is http_port
        assert connection is runtime
        assert fixture_connection is owner
        assert run_id.endswith(":jobs")
        observed_timeouts.append(job_timeout_seconds)
        return _actual_job_payload(binding=scenario.binding)

    @contextmanager
    def managed(*_args, **_kwargs):
        yield {}

    def mutations(scenario, _http, *, authority_trace, run_id):
        assert authority_trace == _authority_trace()
        return {
            "mutations": [
                {
                    "operation": fixture["operation"],
                    "entity_type": fixture["entity_type"],
                    "status": "passed",
                    "receipt": {
                        "audit_id": f"audit-{fixture['operation']}-{fixture['entity_type']}",
                        "operation_id": run_id,
                        "revision": 1,
                        "content_hash": "a" * 64,
                    },
                }
                for fixture in scenario.mutations
            ]
        }

    class Postgres:
        @staticmethod
        def verify_import(receipt):
            return {"revision": receipt["revision"]}

        @staticmethod
        def verify_phase3_ramp_receipts(_receipts):
            return {"passed": True}

    class Ui:
        @staticmethod
        def startup_canary():
            return {"ready": True}

        @staticmethod
        def import_file(row):
            return {
                "import_type": row["import_type"],
                "revision": 1,
                "second_client_revision": 1,
                "authority_counters": _zero_import_authority_counters(),
            }

        @staticmethod
        def authority_trace():
            return _authority_trace()

    fault_job_ids = [f"fault-{job_type}" for job_type in sorted(KNOWN_JOB_TYPES)]

    class Http:
        @staticmethod
        def request(method, path, **_kwargs):
            if method == "GET" and path == "/compute/queue/status":
                return 200, {
                    "counts": {
                        "queued": 0,
                        "leased": 0,
                        "running": 0,
                        "failed": 0,
                        "dead": len(fault_job_ids),
                        "succeeded": 10,
                        "done": 0,
                        "cancelled": 0,
                    }
                }
            if method == "POST" and path.startswith("/jobs/run-once?"):
                return 200, {
                    "attempted": 0,
                    "completed": 0,
                    "failed": 0,
                    "items": [],
                }
            if method == "GET" and path.startswith("/jobs?"):
                if "status=dead" in path:
                    return 200, {
                        "items": [{"job_id": job_id, "status": "dead"} for job_id in fault_job_ids],
                        "has_more": False,
                    }
                return 200, {"items": [], "has_more": False}
            raise AssertionError((method, path))

    http_port = Http()
    monkeypatch.setattr(authority, "_assert_clean_checkout", lambda _binding: None)
    monkeypatch.setattr(authority, "managed_semantic_loopback_runtime", managed)
    monkeypatch.setattr(authority, "RealHttp", lambda _url: http_port)
    monkeypatch.setattr(authority, "RealPostgres", lambda _dsn: Postgres())
    monkeypatch.setattr(authority, "RealUiDriver", lambda **_kwargs: Ui())
    monkeypatch.setattr(authority, "_shipping_reachability_receipt", lambda: {"passed": True})
    monkeypatch.setattr(authority, "_collect_real_mutation_receipts", mutations)
    monkeypatch.setattr(
        authority,
        "_view_receipts",
        lambda *_args: [
            {"view_key": view_key, "passed": True} for view_key in sorted(CLOUD_VIEW_PATHS)
        ],
    )
    monkeypatch.setattr(
        psycopg.AsyncConnection,
        "connect",
        staticmethod(connect),
    )
    monkeypatch.setattr(
        job_receipts,
        "_cleanup_dsn",
        lambda runtime_dsn: runtime_dsn,
    )
    monkeypatch.setattr(job_receipts, "collect_job_matrix", collect)
    output_dir = tmp_path / "terminal-explicit-timeout"

    assert (
        main(
            [
                "--scenario",
                str(scenario_path),
                "--output-dir",
                str(output_dir),
                "--job-timeout-seconds",
                "300.0",
            ]
        )
        == 0
    )

    manifest = json.loads(
        (output_dir / "full-cloud-authority-terminal.json").read_text(encoding="utf-8")
    )
    typed = manifest["sections"]["typed_mutations_jobs"]
    assert observed_timeouts == [300.0]
    assert runtime.close_calls == 1
    assert owner.close_calls == 1
    assert len(manifest["sections"]["imports"]["matrix"]) == 11
    assert len(typed["mutations"]) == len(MUTATION_HANDLERS)
    assert len(typed["jobs"]) == 10
    assert len(manifest["sections"]["views"]["matrix"]) == 14
    assert manifest["coverage"]["expected_ids"] == manifest["coverage"]["visited_ids"]
    assert manifest["coverage"]["collect_all"] is True


def test_checkout_binding_requires_clean_exact_head_and_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    binding = {"commit": "a" * 40, "tree": "b" * 40}
    results = {
        ("rev-parse", "HEAD"): "a" * 40 + "\n",
        ("rev-parse", "HEAD^{tree}"): "b" * 40 + "\n",
        ("status", "--porcelain=v1", "--untracked-files=all"): "",
    }

    def fake_run(command, **kwargs):
        assert command[:2] == ["git", "-C"]
        key = tuple(command[3:])
        return SimpleNamespace(
            returncode=0,
            stdout=results[key],
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    _assert_clean_checkout(binding, root=tmp_path)

    results[("status", "--porcelain=v1", "--untracked-files=all")] = " M tracked.py\n"
    with pytest.raises(TerminalInputError, match="checkout_not_clean"):
        _assert_clean_checkout(binding, root=tmp_path)

    results[("status", "--porcelain=v1", "--untracked-files=all")] = ""
    results[("rev-parse", "HEAD")] = "c" * 40 + "\n"
    with pytest.raises(TerminalInputError, match="checkout_commit_mismatch"):
        _assert_clean_checkout(binding, root=tmp_path)

    results[("rev-parse", "HEAD")] = "a" * 40 + "\n"
    results[("rev-parse", "HEAD^{tree}")] = "d" * 40 + "\n"
    with pytest.raises(TerminalInputError, match="checkout_tree_mismatch"):
        _assert_clean_checkout(binding, root=tmp_path)


def test_scenario_requires_exact_matrix_and_loopback_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, raw = _scenario(tmp_path, monkeypatch)
    assert len(load_scenario(path).mutations) == len(MUTATION_HANDLERS)

    raw["runtime"]["api_url"] = "https://api.costflowx.com"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(TerminalInputError, match="authority_target_not_loopback"):
        load_scenario(path)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("snapshot_mode", ""),
        ("snapshot_mode", "incremental"),
        ("identity_version", ""),
        ("identity_version", "ramp.identity.v1"),
    ],
)
def test_scenario_requires_complete_ramp_v2_fixture_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: str,
) -> None:
    path, raw = _scenario(tmp_path, monkeypatch)
    ramp = next(row for row in raw["imports"] if row["import_type"] == "source_ramp")
    ramp[field] = value
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(TerminalInputError, match="import_fixture_invalid:source_ramp"):
        load_scenario(path)


@pytest.mark.parametrize(
    "field",
    [
        "release_version",
        "commit",
        "tree",
        "source_archive_path",
        "source_archive_sha256",
        "migration_ledger_hash",
        "canonical_snapshot_sha256",
        "canonical_snapshot_row_count",
        "fixture_manifest_sha256",
        "runtime_manifest_sha256",
        "oracle_profile_hash",
        "database_fingerprint",
    ],
)
def test_scenario_requires_complete_release_binding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
) -> None:
    path, raw = _scenario(tmp_path, monkeypatch)
    raw["binding"].pop(field)
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(TerminalInputError, match="release_binding_invalid"):
        load_scenario(path)


def test_scenario_binds_exact_30685_snapshot_and_source_archive_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path, raw = _scenario(tmp_path, monkeypatch)

    scenario = load_scenario(path)

    assert scenario.binding == raw["binding"]
    assert scenario.binding["canonical_snapshot_row_count"] == 30_685
    assert scenario.binding["source_archive_path"] == str(
        Path(raw["binding"]["source_archive_path"]).resolve()
    )


def test_real_postgres_accepts_terminal_disposable_prefixes_and_redacts_rejections() -> None:
    semantic = RealPostgres(
        "postgresql://runner:canary-view-dsn-secret@127.0.0.1:55432/costflow_semantic_exact_h"
    )
    assert semantic.dsn.endswith("/costflow_semantic_exact_h")

    with pytest.raises(TerminalInputError) as captured:
        RealPostgres("postgresql://runner:canary-view-dsn-secret@127.0.0.1:55432/production")
    assert str(captured.value) == "authority_database_not_disposable_staging"
    assert "canary-view-dsn-secret" not in str(captured.value)


def test_full_terminal_scenario_accepts_isolated_semantic_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, _ = _scenario(tmp_path, monkeypatch)
    monkeypatch.setenv(
        "AUTHORITY_TEST_DSN",
        "postgresql://runner:canary-semantic-secret@127.0.0.1:55432/costflow_semantic_exact_h",
    )

    scenario = load_scenario(path)

    assert scenario.dsn.endswith("/costflow_semantic_exact_h")
    assert "canary-semantic-secret" not in repr(scenario.binding)


def test_scenario_fails_closed_when_one_source_contract_identity_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, raw = _scenario(tmp_path, monkeypatch)
    raw["jobs"].pop()
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(TerminalInputError, match="job_fixture_matrix_mismatch"):
        load_scenario(path)


@pytest.mark.parametrize(
    "self_reported_key",
    ["passed", "postgres_roundtrip", "same_revision", "retry_verified"],
)
def test_scenario_rejects_caller_self_reported_results(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    self_reported_key: str,
) -> None:
    path, raw = _scenario(tmp_path, monkeypatch)
    raw["mutations"][0][self_reported_key] = True
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(TerminalInputError, match="caller_result_field_forbidden"):
        load_scenario(path)


def test_real_ui_driver_dispatches_exact_action_and_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = tmp_path / "scenario.json"
    scenario.write_text("{}", encoding="utf-8")
    captured: list[list[str]] = []
    captured_environments: list[dict[str, str]] = []

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        captured.append(command)
        captured_environments.append(dict(kwargs["env"]))  # type: ignore[arg-type]
        action = command[command.index("--action") + 1]
        output = Path(command[command.index("--output") + 1])
        action_payload = (
            {
                "ready": True,
                "action": "startup-canary",
                "permission_snapshot_state": "ready",
            }
            if action == "startup-canary"
            else {
                "import_type": "source_ramp",
                "events": [
                    {"event": "preview_ready"},
                    {"event": "confirm_submitted"},
                    {"event": "confirmed"},
                ],
                "run_id": "run-1",
                "source_batch_id": "batch-1",
                "source_key": "ramp",
                "operation_id": "operation-1",
                "revision": 1,
            }
        )
        output.write_text(
            json.dumps(
                {
                    "schema": RECEIPT_SCHEMA,
                    "driver": authority._fixed_ui_driver_descriptor(),
                    "runtime_binding": {
                        "commit": "a" * 40,
                        "tree": "b" * 40,
                    },
                    **action_payload,
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    driver = RealUiDriver(
        scenario_path=scenario,
        work_dir=tmp_path,
        binding={"commit": "a" * 40, "tree": "b" * 40},
        account_env=(
            ("COSTFLOW_UI_ACCOUNT_A", "11111111-1111-4111-8111-111111111111"),
            ("COSTFLOW_UI_ACCOUNT_B", "22222222-2222-4222-8222-222222222222"),
        ),
    )

    canary = driver.startup_canary()
    receipt = driver.import_file({"import_type": "source_ramp"})

    assert canary["permission_snapshot_state"] == "ready"
    assert receipt["source_batch_id"] == "batch-1"
    assert all(
        environment["COSTFLOW_UI_ACCOUNT_A"] == "11111111-1111-4111-8111-111111111111"
        and environment["COSTFLOW_UI_ACCOUNT_B"] == "22222222-2222-4222-8222-222222222222"
        for environment in captured_environments
    )
    assert captured == [
        [
            authority.sys.executable,
            "-m",
            authority.REAL_UI_DRIVER_MODULE,
            "--action",
            "startup-canary",
            "--identity",
            "",
            "--scenario",
            str(scenario),
            "--output",
            str(tmp_path / "ui-startup-canary-e3b0c44298fc1c14.json"),
        ],
        [
            authority.sys.executable,
            "-m",
            authority.REAL_UI_DRIVER_MODULE,
            "--action",
            "import",
            "--identity",
            "source_ramp",
            "--scenario",
            str(scenario),
            "--output",
            str(tmp_path / "ui-import-66558a59a09fa1d5.json"),
        ],
    ]


def test_real_ui_driver_rejects_driver_or_checkout_receipt_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = tmp_path / "scenario.json"
    scenario.write_text("{}", encoding="utf-8")

    def fake_run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        output = Path(command[command.index("--output") + 1])
        output.write_text(
            json.dumps(
                {
                    "schema": RECEIPT_SCHEMA,
                    "driver": {
                        **authority._fixed_ui_driver_descriptor(),
                        "sha256": "0" * 64,
                    },
                    "runtime_binding": {
                        "commit": "a" * 40,
                        "tree": "b" * 40,
                    },
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    driver = RealUiDriver(
        scenario_path=scenario,
        work_dir=tmp_path,
        binding={"commit": "a" * 40, "tree": "b" * 40},
        account_env=(("ACCOUNT_A", "account-a"), ("ACCOUNT_B", "account-b")),
    )

    with pytest.raises(TerminalExecutionError, match="ui_driver_identity_mismatch"):
        driver.authority_trace()


def test_real_ui_driver_preserves_child_exception_type_message_and_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = tmp_path / "scenario.json"
    scenario.write_text("{}", encoding="utf-8")

    def fake_run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        output = Path(command[command.index("--output") + 1])
        output.write_text(
            json.dumps(
                {
                    "schema": RECEIPT_SCHEMA,
                    "ready": False,
                    "identity": "contract_ledger",
                    "error_code": "import_ui_warning",
                    "error_type": "RuntimeEvidenceError",
                    "error_detail": "exact child sentinel message",
                }
            ),
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=2, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    driver = RealUiDriver(
        scenario_path=scenario,
        work_dir=tmp_path,
        binding={"commit": "a" * 40, "tree": "b" * 40},
        account_env=(("ACCOUNT_A", "account-a"), ("ACCOUNT_B", "account-b")),
    )

    with pytest.raises(TerminalExecutionError) as captured:
        driver.import_file({"import_type": "contract_ledger"})

    assert captured.value.item_id == "contract_ledger"
    assert captured.value.original_error_type == "RuntimeEvidenceError"
    assert captured.value.original_error_message == "exact child sentinel message"


def test_real_ui_driver_missing_output_preserves_exit_streams_and_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = tmp_path / "scenario.json"
    scenario.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=3221226505,
            stdout="",
            stderr="native failure sentinel",
        ),
    )
    driver = RealUiDriver(
        scenario_path=scenario,
        work_dir=tmp_path,
        binding={"commit": "a" * 40, "tree": "b" * 40},
        account_env=(("ACCOUNT_A", "account-a"), ("ACCOUNT_B", "account-b")),
    )

    with pytest.raises(TerminalExecutionError) as caught:
        driver.import_file({"import_type": "source_payment_lark"})

    assert caught.value.child_outcome["returncode"] == 3221226505
    assert caught.value.child_outcome["stderr"]["sanitized_text"] == ("native failure sentinel")
    assert caught.value.diagnostic["item"] == "import:source_payment_lark"
    assert caught.value.diagnostic["actual"]["output_receipt"] is False
    assert caught.value.first_failure_code_location.endswith("[missing_output]")


def test_real_ui_driver_timeout_uses_last_child_progress_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = tmp_path / "scenario.json"
    scenario.write_text("{}", encoding="utf-8")

    def fake_run(command: list[str], **_kwargs: object) -> SimpleNamespace:
        output = Path(command[command.index("--output") + 1])
        output.write_text(
            json.dumps(
                {
                    "schema": RECEIPT_SCHEMA,
                    "ready": False,
                    "classification": "EVIDENCE_METHOD_RED",
                    "identity": "contract_ledger",
                    "diagnostic": {
                        "item": "import:contract_ledger",
                        "field": "ui_driver_stage",
                        "expected": "confirmed",
                        "actual": "ui_entry_invoking",
                        "provenance": {"events": []},
                        "blocked_by": [],
                    },
                    "first_failure_code_location": (
                        "scripts/phase9_full_cloud_authority_ui_driver.py:_run_import"
                    ),
                }
            ),
            encoding="utf-8",
        )
        raise subprocess.TimeoutExpired(command, 300)

    monkeypatch.setattr(subprocess, "run", fake_run)
    driver = RealUiDriver(
        scenario_path=scenario,
        work_dir=tmp_path,
        binding={"commit": "a" * 40, "tree": "b" * 40},
        account_env=(("ACCOUNT_A", "account-a"), ("ACCOUNT_B", "account-b")),
    )

    with pytest.raises(TerminalExecutionError) as caught:
        driver.import_file({"import_type": "contract_ledger"})

    assert caught.value.diagnostic["actual"] == "ui_entry_invoking"
    assert caught.value.child_outcome["child_output"]["diagnostic"]["item"] == (
        "import:contract_ledger"
    )
    assert caught.value.first_failure_code_location.endswith(":_run_import")


def test_real_postgres_uses_authoritative_projection_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {"projection_revision": "cost_code:42", "rows": []}

    class Provider:
        def __init__(self, _dsn: str) -> None:
            return None

        @staticmethod
        def analysis_projection(**_kwargs: object) -> dict:
            return payload

        def close(self) -> None:
            return None

    monkeypatch.setattr(authority, "PostgresReadModelProvider", Provider)
    postgres = object.__new__(RealPostgres)
    postgres.dsn = "postgresql://redacted/costflow_semantic_real_path"

    receipt = postgres.verify_view(
        view_key="cost_code",
        api_envelope={
            "read_model": "cost_code",
            "snapshot_version": "cost_code:42",
            "generated_at": "2026-07-23T00:00:00Z",
            "scope": {},
            "payload": payload,
        },
        project_id="B001",
    )

    assert receipt["snapshot_version"] == "cost_code:42"


def test_real_postgres_revision_mismatch_preserves_expected_and_actual(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {"projection_revision": "direct:41", "rows": []}

    class Provider:
        def __init__(self, _dsn: str) -> None:
            return None

        @staticmethod
        def cost_summary(**_kwargs: object) -> dict:
            return payload

        def close(self) -> None:
            return None

    monkeypatch.setattr(authority, "PostgresReadModelProvider", Provider)
    postgres = object.__new__(RealPostgres)
    postgres.dsn = "postgresql://redacted/costflow_semantic_real_path"

    with pytest.raises(TerminalExecutionError) as caught:
        postgres.verify_view(
            view_key="cost_summary",
            api_envelope={
                "read_model": "cost_summary",
                "snapshot_version": "api:42",
                "generated_at": "2026-07-23T00:00:00Z",
                "scope": {},
                "payload": payload,
            },
            project_id="B001",
        )

    assert caught.value.diagnostic == {
        "item": "view:cost_summary",
        "field": "snapshot_version",
        "expected": "api:42",
        "actual": "direct:41",
        "provenance": {
            "expected": "api_envelope.snapshot_version",
            "actual": "postgres_direct_payload.projection_revision",
        },
        "blocked_by": [],
    }


def test_views_collect_early_middle_late_failures_without_first_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario_path, _ = _scenario(tmp_path, monkeypatch)
    scenario = load_scenario(scenario_path)
    expected = sorted(CLOUD_VIEW_PATHS)
    failure_types = {
        expected[0]: RuntimeError,
        expected[len(expected) // 2]: LookupError,
        expected[-1]: ValueError,
    }

    class Http:
        @staticmethod
        def request(*_args: object, **_kwargs: object) -> tuple[int, dict]:
            return 200, {"snapshot_version": "revision-1"}

    class Postgres:
        @staticmethod
        def verify_view(*, view_key: str, **_kwargs: object) -> dict:
            error_type = failure_types.get(view_key)
            if error_type is not None:
                raise error_type(f"{view_key} sentinel message")
            return {"snapshot_version": "revision-1", "content_hash": "e" * 64}

    rows = _view_receipts(Http(), Postgres(), scenario)  # type: ignore[arg-type]

    assert [row["view_key"] for row in rows] == expected
    failures = [row["error"] for row in rows if not row["passed"]]
    assert [row["id"] for row in failures] == [
        f"view:{expected[0]}",
        f"view:{expected[len(expected) // 2]}",
        f"view:{expected[-1]}",
    ]
    assert [row["error_type"] for row in failures] == [
        "RuntimeError",
        "LookupError",
        "ValueError",
    ]
    assert all(row["sanitized_error_message"].endswith("sentinel message") for row in failures)


def test_real_postgres_verifies_business_import_by_audit_identity(monkeypatch) -> None:
    postgres = object.__new__(RealPostgres)
    captured = {}

    def one(query, params):
        captured["query"] = query
        captured["params"] = params
        return {
            "audit_id": "audit-1",
            "operation_id": "operation-1",
            "entity_type": "vendor_master",
            "entity_id": "vendor_master",
            "revision": 3,
        }

    monkeypatch.setattr(postgres, "_one", one)
    receipt = {
        "import_type": "vendor_master",
        "audit_id": "audit-1",
        "operation_id": "operation-1",
        "entity_type": "vendor_master",
        "revision": 3,
    }

    assert postgres.verify_import(receipt)["audit_id"] == "audit-1"
    assert "business_mutations" in captured["query"]
    assert captured["params"] == ("audit-1",)


def test_real_postgres_verifies_source_import_against_collection_revision(monkeypatch) -> None:
    postgres = object.__new__(RealPostgres)
    captured = {}

    def one(query, params):
        captured["query"] = query
        captured["params"] = params
        return {
            "source_batch_id": "batch-1",
            "source_key": "ramp",
            "rows_imported": 2,
            "batch_revision": 1,
            "source_revision": 3,
        }

    monkeypatch.setattr(postgres, "_one", one)
    receipt = {
        "import_type": "source_ramp",
        "source_batch_id": "batch-1",
        "source_key": "ramp",
        "revision": 3,
    }

    assert postgres.verify_import(receipt)["source_revision"] == 3
    assert "business_revisions" in captured["query"]
    assert "source_rows:" in captured["query"]
    assert captured["params"] == ("batch-1",)


def _phase3_pg_receipts() -> dict[str, dict]:
    forms = {
        "other_ramp": {
            "revision": 1,
            "file_sha256": authority.RAMP_FORM_INPUTS["other_ramp"]["file_sha256"],
            "raw_hash": "1" * 64,
            "canonical_hash": "2" * 64,
            "collection_hash": "3" * 64,
            "active": 3_100,
            "forms": {"other_ramp": 3_100},
            "record_key": "other-affected",
            "deleted": True,
            "retirement_reason": "complete_form_omission",
        },
        "construction_ramp": {
            "revision": 2,
            "file_sha256": authority.RAMP_FORM_INPUTS["construction_ramp"]["file_sha256"],
            "raw_hash": "4" * 64,
            "canonical_hash": "5" * 64,
            "collection_hash": "6" * 64,
            "active": 3_620,
            "forms": {
                "construction_ramp": 520,
                "other_ramp": 3_100,
            },
            "record_key": "construction-affected",
            "deleted": False,
            "retirement_reason": "",
        },
    }
    result = {}
    for form_key, values in forms.items():
        affected = {
            "record_key": values["record_key"],
            "source_form_key": form_key,
            "identity_version": "ramp.identity.v2",
            "occurrence_ordinal": 1,
            "canonical_content_hash": "7" * 64,
            "raw_row_hash": "8" * 64,
            "is_deleted": values["deleted"],
            "retirement_reason": values["retirement_reason"],
            "manual_overlay_state": "none",
        }
        authoritative = {
            "collection_active_count": values["active"],
            "collection_retired_count": 1,
            "form_active_counts": values["forms"],
            "collection_snapshot_hash": values["collection_hash"],
            "affected_rows": [affected],
        }
        result[form_key] = {
            "validated_receipt": {
                "phase3_staging_binding": {"file_sha256": values["file_sha256"]},
                "preview": {
                    "raw_multiset_hash": values["raw_hash"],
                    "canonical_multiset_hash": values["canonical_hash"],
                },
                "confirm": {
                    "source_batch_id": f"batch-{form_key}",
                    "result_revision": values["revision"],
                    "authoritative_readback": authoritative,
                },
            }
        }
    return result


def test_real_postgres_revalidates_phase3_batches_rows_and_final_collection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    postgres = object.__new__(RealPostgres)
    receipts = _phase3_pg_receipts()

    def one(query, params):
        assert "source_import_batches" in query
        form_key = str(params[0]).removeprefix("batch-")
        payload = receipts[form_key]["validated_receipt"]
        return {
            "source_batch_id": params[0],
            "source_key": "ramp",
            "source_form_key": form_key,
            "file_sha256": payload["phase3_staging_binding"]["file_sha256"],
            "raw_multiset_hash": payload["preview"]["raw_multiset_hash"],
            "canonical_multiset_hash": payload["preview"]["canonical_multiset_hash"],
            "business_changed": True,
            "receipt_status": "applied",
            "revision": payload["confirm"]["result_revision"],
            "raw_json": {
                "receipt": {"authoritative_readback": payload["confirm"]["authoritative_readback"]}
            },
        }

    monkeypatch.setattr(postgres, "_one", one)
    monkeypatch.setattr(
        postgres,
        "_phase3_affected_rows",
        lambda rows: [{**row, "manual_overlay_count": 0} for row in rows],
    )
    monkeypatch.setattr(
        postgres,
        "_phase3_collection_readback",
        lambda: {
            "source_revision": 2,
            "collection_active_count": 3_620,
            "collection_retired_count": 1,
            "form_active_counts": {
                "construction_ramp": 520,
                "other_ramp": 3_100,
            },
            "collection_snapshot_hash": "6" * 64,
        },
    )

    evidence = postgres.verify_phase3_ramp_receipts(receipts)

    assert evidence["passed"] is True
    assert len(evidence["batches"]) == 2
    assert evidence["collection"]["source_revision"] == 2


def test_phase3_affected_rows_uses_explicit_join_aliases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    postgres = object.__new__(RealPostgres)
    captured: dict[str, str] = {}

    def one(query, _params):
        captured["query"] = query
        return {
            "rows": [
                {
                    "record_key": "ramp:test",
                    "source_form_key": "other_ramp",
                    "identity_version": "ramp.identity.v2",
                    "occurrence_ordinal": 1,
                    "canonical_content_hash": "a" * 64,
                    "raw_row_hash": "b" * 64,
                    "is_deleted": False,
                    "retirement_reason": "",
                    "manual_overlay_count": 0,
                }
            ]
        }

    monkeypatch.setattr(postgres, "_one", one)

    rows = postgres._phase3_affected_rows([{"record_key": "ramp:test"}])

    assert len(rows) == 1
    assert "using(record_key)" not in captured["query"].lower()
    assert "split_counts.record_key=expected.record_key" in captured["query"]
    assert "cell_counts.record_key=expected.record_key" in captured["query"]
    assert "history_counts.record_key=expected.record_key" in captured["query"]


def test_real_postgres_recomputes_ramp_collection_hash_from_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    postgres = object.__new__(RealPostgres)
    active_identity = [
        ("other-a", "a" * 64),
        ("construction-b", "b" * 64),
    ]
    monkeypatch.setattr(
        postgres,
        "_one",
        lambda _query, _params: {
            "source_revision": 9,
            "rows": [
                {
                    "record_key": active_identity[0][0],
                    "source_form_key": "other_ramp",
                    "canonical_content_hash": active_identity[0][1],
                    "is_deleted": 0,
                },
                {
                    "record_key": active_identity[1][0],
                    "source_form_key": "construction_ramp",
                    "canonical_content_hash": active_identity[1][1],
                    "is_deleted": 0,
                },
                {
                    "record_key": "retired",
                    "source_form_key": "other_ramp",
                    "canonical_content_hash": "c" * 64,
                    "is_deleted": 1,
                },
            ],
        },
    )

    receipt = postgres._phase3_collection_readback()

    assert receipt == {
        "source_revision": 9,
        "collection_active_count": 2,
        "collection_retired_count": 1,
        "form_active_counts": {
            "construction_ramp": 1,
            "other_ramp": 1,
        },
        "collection_snapshot_hash": authority._canonical_sha(
            ["ramp.authoritative-snapshot.v1", sorted(active_identity)]
        ),
    }


def test_real_postgres_rejects_phase3_batch_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    postgres = object.__new__(RealPostgres)
    receipts = _phase3_pg_receipts()
    monkeypatch.setattr(
        postgres,
        "_one",
        lambda _query, params: {
            "source_batch_id": params[0],
            "source_key": "ramp",
            "source_form_key": "wrong_form",
        },
    )

    with pytest.raises(
        TerminalExecutionError,
        match="ramp_phase3_batch_readback_mismatch",
    ):
        postgres.verify_phase3_ramp_receipts(receipts)


def test_off_process_direct_readback_uses_same_explicit_project_scope_as_api() -> None:
    payload = {
        "rows": [
            {"off_process_cost_id": "in-scope", "project_id": "project-1"},
            {"off_process_cost_id": "other", "project_id": "project-2"},
            {"off_process_cost_id": "unassigned", "project_id": ""},
        ]
    }

    assert _scope_off_process_payload(payload, project_id="project-1") == {
        "rows": [{"off_process_cost_id": "in-scope", "project_id": "project-1"}]
    }
    assert len(payload["rows"]) == 3


def _zero_local_compute_probe() -> dict:
    probe_contract = authority.local_compute_probe_contract()
    return {
        **probe_contract,
        "instrumented_ids": list(probe_contract["expected_ids"]),
        "uncovered_ids": [],
        "covered_categories": sorted(probe_contract["required_categories"]),
        "call_counts": {probe_id: 0 for probe_id in probe_contract["expected_ids"]},
        "category_call_counts": {category: 0 for category in probe_contract["required_categories"]},
    }


def _zero_import_authority_counters() -> dict:
    return {
        "shared_business_reads": 0,
        "shared_business_writes": 0,
        "fallbacks": 0,
        "outbox_rows": 0,
        "shared_compute": 0,
        "sync_engine_calls": 0,
        "local_compute_calls": 0,
        "sqlite_write_guard": True,
        "local_compute_probe": _zero_local_compute_probe(),
    }


def _authority_trace() -> list[dict]:
    content_hash = "c" * 64
    return [
        {"event": "authority_trace_started"},
        {
            "event": "authority_counter_snapshot",
            "counters": {
                "shared_business_reads": 0,
                "shared_business_writes": 0,
                "fallbacks": 0,
                "outbox_rows": 0,
                "shared_compute": 0,
                "sync_engine_calls": 0,
                "local_compute_calls": 0,
                "offline_old_data_displayed": 0,
                "offline_edit_enabled": False,
                "sqlite_write_guard": True,
                "local_compute_probe": _zero_local_compute_probe(),
            },
        },
        {
            "event": "client_snapshot",
            "context": "host",
            "account_id": "account-a",
            "cache_id": "cache-a",
            "scope": "project-1",
            "revision": "revision-1",
            "content_hash": content_hash,
        },
        {
            "event": "client_snapshot",
            "context": "windows_sandbox",
            "account_id": "account-b",
            "cache_id": "cache-b",
            "scope": "project-1",
            "revision": "revision-1",
            "content_hash": content_hash,
        },
        {
            "event": "sse_delivery",
            "event_id": "event-1",
            "source_revision": "revision-1",
            "target_revision": "revision-1",
            "source_hash": content_hash,
            "target_hash": content_hash,
        },
        {
            "event": "last_event_id_reconnect",
            "requested_last_event_id": "event-1",
            "first_replayed_event_id": "event-2",
        },
        {
            "event": "missed_event_recovery",
            "stale_hash": "d" * 64,
            "authoritative_hash": content_hash,
            "recovered_hash": content_hash,
        },
        {"event": "authority_trace_finished"},
    ]


def test_authority_trace_requires_explicit_zero_counter_schema() -> None:
    trace = _authority_trace()
    dual, local, runtime_counters = _validate_authority_trace(trace)
    assert dual["same_revision"] is True
    assert local["shared_business_reads"] == 0
    assert runtime_counters == {
        "sync_engine_calls": 0,
        "local_compute_calls": 0,
        "sync_queue_rows": 0,
        "local_compute_probe": trace[1]["counters"]["local_compute_probe"],
        "passed": True,
        "trace_sha256": local["trace_sha256"],
    }

    trace_without_counters = [
        row for row in trace if row.get("event") != "authority_counter_snapshot"
    ]
    with pytest.raises(TerminalExecutionError, match="authority_trace_event_count"):
        _validate_authority_trace(trace_without_counters)

    forged = _authority_trace()
    forged[1]["counters"]["shared_business_reads"] = 1
    with pytest.raises(TerminalExecutionError, match="local_authority_counter_nonzero"):
        _validate_authority_trace(forged)


def test_authority_trace_rejects_incomplete_or_drifted_compute_probe() -> None:
    uncovered = _authority_trace()
    probe = uncovered[1]["counters"]["local_compute_probe"]
    probe["instrumented_ids"].pop()
    probe["uncovered_ids"] = [probe["expected_ids"][-1]]
    with pytest.raises(
        TerminalExecutionError,
        match="local_compute_probe_coverage_incomplete",
    ):
        _validate_authority_trace(uncovered)

    drifted = _authority_trace()
    drifted[1]["counters"]["local_compute_probe"]["registry_sha256"] = "0" * 64
    with pytest.raises(
        TerminalExecutionError,
        match="local_compute_probe_contract_drift",
    ):
        _validate_authority_trace(drifted)


def test_authority_trace_rejects_specific_compute_call_with_forged_zero_total() -> None:
    trace = _authority_trace()
    probe = trace[1]["counters"]["local_compute_probe"]
    probe_id = probe["expected_ids"][0]
    category = probe["registry"][0]["category"]
    probe["call_counts"][probe_id] = 1
    probe["category_call_counts"][category] = 1
    trace[1]["counters"]["local_compute_calls"] = 0

    with pytest.raises(TerminalExecutionError, match="local_compute_callable_nonzero"):
        _validate_authority_trace(trace)


def test_import_authority_counters_require_full_zero_callable_coverage() -> None:
    counters = _zero_import_authority_counters()

    assert authority._validate_import_authority_counters(counters) == counters

    uncovered = _zero_import_authority_counters()
    probe = uncovered["local_compute_probe"]
    probe["instrumented_ids"].pop()
    probe["uncovered_ids"] = [probe["expected_ids"][-1]]
    with pytest.raises(
        TerminalExecutionError,
        match="local_compute_probe_coverage_incomplete",
    ):
        authority._validate_import_authority_counters(uncovered)

    called = _zero_import_authority_counters()
    called["local_compute_calls"] = 1
    with pytest.raises(
        TerminalExecutionError,
        match="import_local_authority_counter_nonzero",
    ):
        authority._validate_import_authority_counters(called)


def test_view_matrix_rejects_api_revision_not_bound_to_postgres(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario_path, _ = _scenario(tmp_path, monkeypatch)
    scenario = load_scenario(scenario_path)

    class Http:
        def request(self, *args: object, **kwargs: object) -> tuple[int, dict]:
            return 200, {
                "read_model": "cost_summary",
                "snapshot_version": "api-revision",
                "generated_at": "2026-01-01T00:00:00Z",
                "scope": {},
                "payload": {"rows": []},
            }

    class Postgres:
        def verify_view(self, **kwargs: object) -> dict:
            return {"snapshot_version": "pg-revision", "content_hash": "e" * 64}

    rows = _view_receipts(Http(), Postgres(), scenario)  # type: ignore[arg-type]

    assert len(rows) == len(CLOUD_VIEW_PATHS)
    assert all(row["passed"] is False for row in rows)
    assert all(
        row["error"]["sanitized_error_message"].startswith("view_revision_hash_missing")
        for row in rows
    )


def _actual_job_receipt(job_type: str) -> dict[str, object]:
    return {
        "job_type": job_type,
        "passed": True,
        "success": {
            "job_id": f"success-{job_type}",
            "status": "succeeded",
            "attempts": 1,
            "output_revision": 7,
            "lease_verified": True,
            "audit_verified": True,
        },
        "fault_probe": {
            "job_id": f"fault-{job_type}",
            "attempts": 3,
            "max_attempts": 3,
            "retry_verified": True,
            "dead_letter_verified": True,
            "lease_receipts": [
                {"attempt": attempt, "status": "running", "lease_verified": True}
                for attempt in range(1, 4)
            ],
            "durable_states": [
                {"attempt": 1, "status": "failed", "last_error_verified": True},
                {"attempt": 2, "status": "failed", "last_error_verified": True},
                {"attempt": 3, "status": "dead", "last_error_verified": True},
            ],
        },
    }


def _actual_job_payload(*, binding: dict[str, str]) -> dict[str, object]:
    from scripts.phase9_authority_job_receipts import verify_job_matrix

    rows = [_actual_job_receipt(job_type) for job_type in sorted(KNOWN_JOB_TYPES)]
    return {
        "schema": JOB_RECEIPT_SCHEMA,
        "binding": binding,
        "summary": verify_job_matrix(rows),
        "receipts": rows,
    }


def test_terminal_consumes_all_ten_real_job_receipts_without_synthetic_unresolved() -> None:
    binding = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_sha256": "c" * 64,
    }

    rows = _job_rows_from_actual_receipts(
        _actual_job_payload(binding=binding),
        binding=binding,
        expected_jobs=sorted(KNOWN_JOB_TYPES),
    )

    assert len(rows) == 10
    assert {row["job_type"] for row in rows} == set(KNOWN_JOB_TYPES)
    assert all(
        row["passed"]
        and row["matrix_ready"]
        and row["postgres_roundtrip"]
        and row["lease"]
        and row["retry_verified"]
        and row["dead_letter_verified"]
        and row["output_revision"]
        for row in rows
    )
    assert "UNRESOLVED" not in json.dumps(rows, sort_keys=True)


def test_real_job_entry_uses_matching_owner_fixture_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg

    runtime = SimpleNamespace(close_calls=0)
    owner = SimpleNamespace(close_calls=0)

    async def close_runtime() -> None:
        runtime.close_calls += 1

    async def close_owner() -> None:
        owner.close_calls += 1

    runtime.close = close_runtime
    owner.close = close_owner
    connections = iter((runtime, owner))

    async def connect(_dsn, **_kwargs):
        return next(connections)

    async def collect(
        _scenario,
        *,
        http,
        connection,
        fixture_connection,
        run_id,
        job_timeout_seconds,
    ):
        assert http is http_port
        assert connection is runtime
        assert fixture_connection is owner
        assert run_id == "terminal-run:jobs"
        assert job_timeout_seconds == 120.0
        return {"ready": True}

    monkeypatch.setattr(
        psycopg.AsyncConnection,
        "connect",
        staticmethod(connect),
    )
    monkeypatch.setattr(
        job_receipts,
        "_cleanup_dsn",
        lambda runtime_dsn: runtime_dsn.replace("runtime", "owner"),
    )
    monkeypatch.setattr(job_receipts, "collect_job_matrix", collect)
    scenario = SimpleNamespace(dsn="postgresql://runtime@127.0.0.1/db")
    http_port = object()

    payload = asyncio.run(
        authority._collect_real_job_receipts_async(
            scenario,
            http_port,
            run_id="terminal-run",
        )
    )

    assert payload == {"ready": True}
    assert runtime.close_calls == 1
    assert owner.close_calls == 1


def test_full_terminal_uses_real_job_collector_without_changing_import_or_mutation_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario_path, _ = _scenario(tmp_path, monkeypatch)
    scenario = load_scenario(scenario_path)
    job_payload = _actual_job_payload(binding=scenario.binding)
    fault_job_ids = sorted(str(row["fault_probe"]["job_id"]) for row in job_payload["receipts"])
    calls: list[str] = []
    view_calls = 0
    pump_started = authority.threading.Event()
    mutation_started = authority.threading.Event()
    mutation_job_done = authority.threading.Event()

    def collect(actual_scenario, _http, *, run_id, job_timeout_seconds):
        assert actual_scenario is scenario
        assert job_timeout_seconds == 120.0
        calls.append(run_id)
        return job_payload

    def mutations(actual_scenario, _http, *, authority_trace, run_id):
        assert actual_scenario is scenario
        assert authority_trace == _authority_trace()
        assert pump_started.wait(1.0)
        mutation_started.set()
        assert mutation_job_done.wait(1.0)
        return {
            "mutations": [
                {
                    "operation": fixture["operation"],
                    "entity_type": fixture["entity_type"],
                    "status": "passed",
                    "receipt": {
                        "audit_id": f"audit-{fixture['operation']}-{fixture['entity_type']}",
                        "operation_id": run_id,
                        "revision": 1,
                        "content_hash": "a" * 64,
                    },
                }
                for fixture in scenario.mutations
            ]
        }

    class Postgres:
        def verify_import(self, receipt):
            return {"revision": receipt["revision"]}

        def verify_phase3_ramp_receipts(self, _receipts):
            return {"passed": True}

        def verify_mutation(self, receipt):
            return {"authoritative_result": {"revision": receipt["revision"]}}

        def verify_job(self, _receipt):
            raise AssertionError("success-only terminal job path must not run")

    class Ui:
        def startup_canary(self):
            return {"ready": True}

        def import_file(self, row):
            return {
                "import_type": row["import_type"],
                "revision": 1,
                "second_client_revision": 1,
                "authority_counters": _zero_import_authority_counters(),
            }

        def authority_trace(self):
            return _authority_trace()

    class Http:
        def __init__(self):
            self.state = "queued"
            self.run_timeouts: list[float] = []
            self.pump_requests = 0

        def request(self, method, path, **_kwargs):
            if method == "GET" and path == "/compute/queue/status":
                return 200, {
                    "counts": {
                        "queued": int(self.state in {"queued", "transitive"}),
                        "leased": int(self.state == "leased"),
                        "running": int(self.state == "running"),
                        "failed": int(self.state == "failed"),
                        "dead": len(fault_job_ids),
                        "succeeded": 10 + int(self.state == "done"),
                        "done": 0,
                        "cancelled": 0,
                    }
                }
            if method == "GET" and path.startswith("/jobs?"):
                if "status=dead" in path:
                    return 200, {
                        "items": [
                            {
                                "job_id": job_id,
                                "job_type": "fault_probe",
                                "status": "dead",
                            }
                            for job_id in fault_job_ids
                        ],
                        "has_more": False,
                    }
                return 200, {"items": [], "has_more": False}
            if method == "POST" and path.endswith("wait_ms=100"):
                self.pump_requests += 1
                if self.pump_requests == 1:
                    pump_started.set()
                    return 200, {
                        "attempted": 0,
                        "completed": 0,
                        "failed": 0,
                        "items": [],
                    }
                if mutation_started.is_set() and not mutation_job_done.is_set():
                    mutation_job_done.set()
                    return 200, {
                        "attempted": 1,
                        "completed": 1,
                        "failed": 0,
                        "items": [
                            {
                                "job_id": "mutation-job",
                                "job_type": "recalculate_project_rollups",
                                "status": "succeeded",
                                "output_revision": 1,
                            }
                        ],
                    }
                return 200, {
                    "attempted": 0,
                    "completed": 0,
                    "failed": 0,
                    "items": [],
                }
            if method == "POST" and path.startswith("/jobs/run-once?"):
                assert "job_ids=" not in path
                self.run_timeouts.append(float(_kwargs["timeout_seconds"]))
                if self.state == "queued":
                    self.state = "leased"
                    return 200, {
                        "attempted": 0,
                        "completed": 0,
                        "failed": 0,
                        "items": [],
                    }
                if self.state == "leased":
                    self.state = "running"
                    return 200, {
                        "attempted": 0,
                        "completed": 0,
                        "failed": 0,
                        "items": [],
                    }
                if self.state == "running":
                    self.state = "failed"
                    return 200, {
                        "attempted": 0,
                        "completed": 0,
                        "failed": 0,
                        "items": [],
                    }
                if self.state == "failed":
                    self.state = "transitive"
                    return 200, {
                        "attempted": 1,
                        "completed": 1,
                        "failed": 0,
                        "items": [
                            {
                                "job_id": "primary-job",
                                "job_type": "rebuild_project_resolution",
                                "status": "succeeded",
                                "output_revision": 1,
                            }
                        ],
                    }
                if self.state == "transitive":
                    self.state = "done"
                    return 200, {
                        "attempted": 1,
                        "completed": 1,
                        "failed": 0,
                        "items": [
                            {
                                "job_id": "transitive-job",
                                "job_type": "recalculate_project_rollups",
                                "status": "succeeded",
                                "output_revision": 2,
                            }
                        ],
                    }
                return 200, {
                    "attempted": 0,
                    "completed": 0,
                    "failed": 0,
                    "items": [],
                }
            raise AssertionError((method, path))

    monkeypatch.setattr(authority, "_collect_real_job_receipts", collect)
    monkeypatch.setattr(authority, "_collect_real_mutation_receipts", mutations)

    def views(*_args):
        nonlocal view_calls
        view_calls += 1
        return [{"view_key": view_key, "passed": True} for view_key in sorted(CLOUD_VIEW_PATHS)]

    monkeypatch.setattr(authority, "_view_receipts", views)

    http = Http()
    result = run_terminal(
        scenario,
        output_dir=tmp_path / "terminal",
        http=http,
        postgres=Postgres(),
        ui=Ui(),
    )

    section = result["sections"]["typed_mutations_jobs"]
    assert result["ready"] is True
    assert len(result["sections"]["imports"]["matrix"]) == 11
    assert len(section["mutations"]) == len(MUTATION_HANDLERS)
    assert len(section["jobs"]) == 10
    assert all(row["passed"] for row in section["jobs"])
    assert section["mutation_job_pump"]["passed"] is True
    assert section["mutation_job_pump"]["round_count"] == 1
    assert section["mutation_job_pump"]["executed_job_count"] == 1
    assert section["queue_drain"]["passed"] is True
    assert section["queue_drain"]["round_count"] == 6
    assert [row["action"] for row in section["queue_drain"]["rounds"]] == [
        "run_global_once",
        "run_global_once",
        "run_global_once",
        "run_global_once",
        "run_global_once",
        "verify_terminal_identity",
    ]
    assert section["queue_drain"]["final_counts"]["queued"] == 0
    assert section["queue_drain"]["final_counts"]["dead"] == len(fault_job_ids)
    assert http.run_timeouts
    assert http.run_timeouts[0] > 60.0
    assert result["sections"]["shipping_reachability"]["passed"] is True
    assert result["sections"]["runtime_authority_counters"]["sync_engine_calls"] == 0
    assert result["sections"]["runtime_authority_counters"]["local_compute_calls"] == 0
    assert result["sections"]["ramp_focused_receipts"]["passed"] is True
    assert result["coverage"]["expected_ids"] == result["coverage"]["visited_ids"]
    assert result["coverage"]["missing_ids"] == []
    assert result["coverage"]["extra_ids"] == []
    assert result["coverage"]["failed_ids"] == []
    assert result["coverage"]["blocked_ids"] == []
    assert result["coverage"]["collect_all"] is True
    assert len(calls) == 1
    assert view_calls == 1

    class DeadHttp(Http):
        def __init__(self):
            super().__init__()
            self.state = "done"

        def request(self, method, path, **kwargs):
            if method == "GET" and path == "/compute/queue/status":
                return 200, {
                    "counts": {
                        "queued": 0,
                        "leased": 0,
                        "running": 0,
                        "failed": 0,
                        "dead": len(fault_job_ids) + 1,
                        "succeeded": 10,
                        "done": 0,
                        "cancelled": 0,
                    }
                }
            if method == "GET" and "status=dead" in path:
                return 200, {
                    "items": [
                        *[
                            {"job_id": job_id, "job_type": "fault_probe", "status": "dead"}
                            for job_id in fault_job_ids
                        ],
                        {
                            "job_id": "unexpected-dead-job",
                            "job_type": "recalculate_project_rollups",
                            "status": "dead",
                        },
                    ],
                    "has_more": False,
                }
            return super().request(method, path, **kwargs)

    red_result = run_terminal(
        scenario,
        output_dir=tmp_path / "terminal-dead-red",
        http=DeadHttp(),
        postgres=Postgres(),
        ui=Ui(),
    )
    assert red_result["ready"] is False
    assert len(red_result["sections"]["typed_mutations_jobs"]["mutations"]) == len(MUTATION_HANDLERS)
    assert red_result["sections"]["typed_mutations_jobs"]["mutation_job_pump"]["passed"] is True
    assert "job_queue_drain" in red_result["coverage"]["failed_ids"]
    assert red_result["sections"]["typed_mutations_jobs"]["queue_drain"]["round_count"] == 1
    assert view_calls == 1
    assert len(red_result["coverage"]["blocked_ids"]) == len(CLOUD_VIEW_PATHS)

    class PumpTimeoutHttp(Http):
        def __init__(self):
            super().__init__()
            self.pump_timeouts = []

        def request(self, method, path, **kwargs):
            if method == "POST" and path.endswith("wait_ms=100"):
                self.pump_timeouts.append(float(kwargs["timeout_seconds"]))
                self.pump_requests += 1
                if self.pump_requests == 1:
                    pump_started.set()
                    self.state = "done"
                    raise authority.TerminalExecutionError("staging_http_request_timeout")
                if mutation_started.is_set() and not mutation_job_done.is_set():
                    mutation_job_done.set()
                    return 200, {
                        "attempted": 1,
                        "completed": 1,
                        "failed": 0,
                        "items": [
                            {
                                "job_id": "mutation-job",
                                "job_type": "recalculate_project_rollups",
                                "status": "succeeded",
                                "output_revision": 1,
                            }
                        ],
                    }
                return 200, {
                    "attempted": 0,
                    "completed": 0,
                    "failed": 0,
                    "items": [],
                }
            return super().request(method, path, **kwargs)

    class QueuePostgres(Postgres):
        def __init__(self, http):
            self.http = http

        def queue_counts(self):
            return {
                "queued": int(self.http.state in {"queued", "transitive"}),
                "leased": int(self.http.state == "leased"),
                "running": int(self.http.state == "running"),
                "failed": int(self.http.state == "failed"),
                "dead": len(fault_job_ids),
                "succeeded": 10 + int(self.http.state == "done"),
                "done": 0,
                "cancelled": 0,
            }

    pump_started.clear()
    mutation_started.clear()
    mutation_job_done.clear()
    pump_http = PumpTimeoutHttp()
    pump_result = run_terminal(
        scenario,
        output_dir=tmp_path / "terminal-pump-timeout-green",
        http=pump_http,
        postgres=QueuePostgres(pump_http),
        ui=Ui(),
    )
    pump_evidence = pump_result["sections"]["typed_mutations_jobs"]["mutation_job_pump"]
    assert pump_result["ready"] is True
    assert pump_evidence["timeout_reconciled_count"] == 1
    assert pump_evidence["rounds"][0]["action"] == "timeout_reconciled"
    assert pump_evidence["rounds"][0]["durable_progress"] is True
    assert pump_evidence["executed_job_count"] == 1
    assert pump_evidence["request_count"] >= 2
    assert pump_evidence["last_counts"]["succeeded"] == 11
    assert pump_http.pump_timeouts[0] > 119.0
    assert view_calls == 2

    class ReconciledHttp(Http):
        def __init__(self):
            super().__init__()
            self.drain_timeouts = []
            self.drain_timeout_started = False

        def request(self, method, path, **kwargs):
            if (
                method == "POST"
                and path.startswith("/jobs/run-once?")
                and not path.endswith("wait_ms=100")
            ):
                self.drain_timeout_started = True
                self.drain_timeouts.append(float(kwargs["timeout_seconds"]))
                self.state = "done"
                raise authority.TerminalExecutionError("staging_http_request_timeout")
            return super().request(method, path, **kwargs)

    pump_started.clear()
    mutation_started.clear()
    mutation_job_done.clear()
    reconciled_http = ReconciledHttp()
    reconciled_result = run_terminal(
        scenario,
        output_dir=tmp_path / "terminal-drain-timeout-green",
        http=reconciled_http,
        postgres=QueuePostgres(reconciled_http),
        ui=Ui(),
    )
    reconciled_drain = reconciled_result["sections"]["typed_mutations_jobs"]["queue_drain"]
    assert reconciled_result["ready"] is True
    assert reconciled_drain["passed"] is True
    assert reconciled_drain["timeout_reconciled_count"] == 1
    assert reconciled_drain["rounds"][0]["action"] == "timeout_reconciled"
    assert reconciled_drain["rounds"][0]["durable_progress"] is True
    assert reconciled_drain["strict_postgres_partition_verified"] is True
    assert reconciled_http.drain_timeouts[0] > 119.0
    assert view_calls == 3

    class NoProgressHttp(Http):
        def __init__(self):
            super().__init__()
            self.drain_timeout_started = False

        def request(self, method, path, **kwargs):
            if (
                method == "POST"
                and path.startswith("/jobs/run-once?")
                and not path.endswith("wait_ms=100")
            ):
                self.drain_timeout_started = True
                raise authority.TerminalExecutionError("staging_http_request_timeout")
            return super().request(method, path, **kwargs)

    pump_started.clear()
    mutation_started.clear()
    mutation_job_done.clear()
    no_progress_http = NoProgressHttp()
    no_progress_result = run_terminal(
        scenario,
        output_dir=tmp_path / "terminal-drain-timeout-red",
        http=no_progress_http,
        postgres=QueuePostgres(no_progress_http),
        ui=Ui(),
    )
    no_progress_drain = no_progress_result["sections"]["typed_mutations_jobs"]["queue_drain"]
    assert no_progress_result["ready"] is False
    assert no_progress_drain["error"]["stable_error_code"] == "job_queue_drain_timeout"
    assert no_progress_drain["rounds"][-1]["durable_progress"] is False
    assert view_calls == 3
    assert set(no_progress_result["coverage"]["blocked_ids"]) == {
        f"view:{view_key}" for view_key in CLOUD_VIEW_PATHS
    }
    assert no_progress_result["coverage"]["missing_ids"] == []
    assert no_progress_result["coverage"]["collect_all"] is True
    assert not set(no_progress_result["coverage"]["failed_ids"]) & {
        f"view:{view_key}" for view_key in CLOUD_VIEW_PATHS
    }

    class MissingCountsPostgres(QueuePostgres):
        def queue_counts(self):
            counts = super().queue_counts()
            if self.http.drain_timeout_started:
                counts.pop("queued")
            return counts

    missing_http = NoProgressHttp()
    missing_result = run_terminal(
        scenario,
        output_dir=tmp_path / "terminal-drain-missing-count-red",
        http=missing_http,
        postgres=MissingCountsPostgres(missing_http),
        ui=Ui(),
    )
    assert missing_result["ready"] is False
    assert (
        missing_result["sections"]["typed_mutations_jobs"]["queue_drain"]["error"][
            "stable_error_code"
        ]
        == "job_queue_counts_invalid"
    )

    class DisappearedCountsPostgres(QueuePostgres):
        def queue_counts(self):
            counts = super().queue_counts()
            if self.http.drain_timeout_started:
                counts["queued"] = 0
            return counts

    disappeared_http = NoProgressHttp()
    disappeared_result = run_terminal(
        scenario,
        output_dir=tmp_path / "terminal-drain-regressed-count-red",
        http=disappeared_http,
        postgres=DisappearedCountsPostgres(disappeared_http),
        ui=Ui(),
    )
    assert disappeared_result["ready"] is False
    assert (
        disappeared_result["sections"]["typed_mutations_jobs"]["queue_drain"]["error"][
            "stable_error_code"
        ]
        == "job_queue_counts_regressed"
    )

    class UnknownPartitionPostgres(QueuePostgres):
        def queue_counts(self):
            counts = super().queue_counts()
            if self.http.drain_timeout_started:
                counts["unknown"] = 1
            return counts

    unknown_http = ReconciledHttp()
    unknown_result = run_terminal(
        scenario,
        output_dir=tmp_path / "terminal-drain-unknown-status-red",
        http=unknown_http,
        postgres=UnknownPartitionPostgres(unknown_http),
        ui=Ui(),
    )
    assert unknown_result["ready"] is False
    assert (
        unknown_result["sections"]["typed_mutations_jobs"]["queue_drain"]["error"][
            "stable_error_code"
        ]
        == "job_queue_counts_invalid"
    )

    clock = {"value": 0.0}

    class FailedAttemptHttp(Http):
        def request(self, method, path, **kwargs):
            if (
                method == "POST"
                and path.startswith("/jobs/run-once?")
                and not path.endswith("wait_ms=100")
            ):
                self.state = "failed"
                clock["value"] = 121.0
                return 200, {
                    "attempted": 1,
                    "completed": 0,
                    "failed": 1,
                    "items": [
                        {
                            "job_id": "retryable-job",
                            "job_type": "recalculate_project_rollups",
                            "status": "failed",
                            "output_revision": None,
                        }
                    ],
                }
            return super().request(method, path, **kwargs)

    monkeypatch.setattr(authority.time, "monotonic", lambda: clock["value"])
    failed_attempt_result = run_terminal(
        scenario,
        output_dir=tmp_path / "terminal-failed-attempt-red",
        http=FailedAttemptHttp(),
        postgres=Postgres(),
        ui=Ui(),
    )
    assert failed_attempt_result["ready"] is False
    assert (
        failed_attempt_result["sections"]["typed_mutations_jobs"]["queue_drain"]["error"][
            "stable_error_code"
        ]
        == "job_queue_drain_timeout"
    )

    clock["value"] = 0.0

    class LateHttp(Http):
        def request(self, method, path, **kwargs):
            if (
                method == "POST"
                and path.startswith("/jobs/run-once?")
                and not path.endswith("wait_ms=100")
            ):
                self.state = "done"
                clock["value"] = 121.0
                return 200, {
                    "attempted": 1,
                    "completed": 1,
                    "failed": 0,
                    "items": [
                        {
                            "job_id": "late-job",
                            "job_type": "recalculate_project_rollups",
                            "status": "succeeded",
                            "output_revision": 3,
                        }
                    ],
                }
            return super().request(method, path, **kwargs)

    late_result = run_terminal(
        scenario,
        output_dir=tmp_path / "terminal-late-green",
        http=LateHttp(),
        postgres=Postgres(),
        ui=Ui(),
    )
    late_drain = late_result["sections"]["typed_mutations_jobs"]["queue_drain"]
    assert late_result["ready"] is True
    assert late_drain["passed"] is True
    assert late_drain["round_count"] == 2
    assert view_calls == 4


def test_import_loop_visits_all_eleven_and_collects_early_middle_late_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario_path, _ = _scenario(tmp_path, monkeypatch)
    scenario = load_scenario(scenario_path)
    expected = [str(row["import_type"]) for row in scenario.imports]
    failure_types = {
        expected[0]: "RuntimeError",
        expected[len(expected) // 2]: "LookupError",
        expected[-1]: "ValueError",
    }
    visited: list[str] = []
    canary_calls = 0
    job_payload = _actual_job_payload(binding=scenario.binding)

    def mutations(actual_scenario, _http, *, authority_trace, run_id):
        assert actual_scenario is scenario
        assert authority_trace == _authority_trace()
        return {
            "mutations": [
                {
                    "operation": fixture["operation"],
                    "entity_type": fixture["entity_type"],
                    "status": "passed",
                    "receipt": {
                        "audit_id": f"audit-{fixture['operation']}-{fixture['entity_type']}",
                        "operation_id": run_id,
                        "revision": 1,
                        "content_hash": "a" * 64,
                    },
                }
                for fixture in scenario.mutations
            ]
        }

    class Postgres:
        @staticmethod
        def verify_import(receipt):
            return {"revision": receipt["revision"]}

        @staticmethod
        def verify_phase3_ramp_receipts(_receipts):
            return {"passed": True}

    class Ui:
        @staticmethod
        def startup_canary():
            nonlocal canary_calls
            canary_calls += 1
            return {"ready": True}

        @staticmethod
        def authority_trace():
            return _authority_trace()

        @staticmethod
        def import_file(row):
            identity = str(row["import_type"])
            visited.append(identity)
            error_type = failure_types.get(identity)
            if error_type is not None:
                raise TerminalExecutionError(
                    "import_ui_runtime_failed",
                    item_id=f"import:{identity}",
                    original_error_type=error_type,
                    original_error_message=f"{identity} runtime sentinel",
                )
            return {
                "import_type": identity,
                "revision": 1,
                "second_client_revision": 1,
                "authority_counters": _zero_import_authority_counters(),
            }

    monkeypatch.setattr(authority, "_collect_real_mutation_receipts", mutations)
    monkeypatch.setattr(
        authority,
        "_collect_real_job_receipts",
        lambda *_args, **_kwargs: job_payload,
    )
    monkeypatch.setattr(
        authority,
        "_view_receipts",
        lambda *_args: [
            {"view_key": view_key, "passed": True} for view_key in sorted(CLOUD_VIEW_PATHS)
        ],
    )

    result = run_terminal(
        scenario,
        output_dir=tmp_path / "terminal-import-reds",
        http=object(),
        postgres=Postgres(),
        ui=Ui(),
    )

    matrix = result["sections"]["imports"]["matrix"]
    failed = [row for row in matrix if row["passed"] is False]
    import_errors = [
        row for row in result["failure_details"] if str(row.get("id") or "").startswith("import:")
    ]
    assert len(expected) == 11
    assert canary_calls == 1
    assert visited == expected
    assert [row["import_type"] for row in matrix] == expected
    assert [row["import_type"] for row in failed] == list(failure_types)
    assert [row["error"]["id"] for row in failed] == [
        f"import:{identity}" for identity in failure_types
    ]
    assert [row["error_type"] for row in import_errors] == [
        "RuntimeError",
        "LookupError",
        "ValueError",
        "TerminalExecutionError",
        "TerminalExecutionError",
        "TerminalExecutionError",
    ]
    missing_ids = result["coverage"]["missing_ids"]
    blocked_ids = result["coverage"]["blocked_ids"]
    assert result["coverage"]["collect_all"] is not bool(missing_ids or blocked_ids)
    assert not [item for item in missing_ids if item.startswith("import:")]
    assert not [item for item in blocked_ids if item.startswith("import:")]
    assert result["coverage"]["failed_ids"][:3] == [
        f"import:{identity}" for identity in failure_types
    ]
    assert all(
        row["sanitized_error_message"].endswith("runtime sentinel") for row in import_errors[:3]
    )
    assert all(
        row["sanitized_error_message"] and "secret" not in row["sanitized_error_message"].casefold()
        for row in import_errors[3:]
    )
    assert result["ready"] is False

    class BlockedUi(Ui):
        @staticmethod
        def startup_canary():
            raise TerminalExecutionError("shared_startup_sentinel")

        @staticmethod
        def import_file(_row):
            raise AssertionError("blocked imports must not invoke the Qt driver")

    blocked = run_terminal(
        scenario,
        output_dir=tmp_path / "terminal-startup-blocked",
        http=object(),
        postgres=Postgres(),
        ui=BlockedUi(),
    )
    assert all(row["blocked"] is True for row in blocked["sections"]["imports"]["matrix"])
    assert blocked["coverage"]["blocked_ids"][:11] == [
        f"import:{identity}" for identity in expected
    ]


def test_full_terminal_preserves_complete_mutation_red_batch_and_runs_other_sections(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario_path, _ = _scenario(tmp_path, monkeypatch)
    scenario = load_scenario(scenario_path)
    job_payload = _actual_job_payload(binding=scenario.binding)
    mutation_rows = [
        {
            "operation": fixture["operation"],
            "entity_type": fixture["entity_type"],
            "status": "passed",
        }
        for fixture in scenario.mutations
    ]
    mutation_rows[0].update(status="failed", error="first_root")
    mutation_rows[-1].update(status="failed", error="last_root")
    fault_job_ids = sorted(str(row["fault_probe"]["job_id"]) for row in job_payload["receipts"])

    class Postgres:
        def verify_import(self, receipt):
            return {"revision": receipt["revision"]}

        def verify_phase3_ramp_receipts(self, _receipts):
            return {"passed": True}

    class Ui:
        def startup_canary(self):
            return {"ready": True}

        def import_file(self, row):
            return {
                "import_type": row["import_type"],
                "revision": 1,
                "second_client_revision": 1,
                "authority_counters": _zero_import_authority_counters(),
            }

        def authority_trace(self):
            return _authority_trace()

    class Http:
        @staticmethod
        def request(method, path, **_kwargs):
            if method == "POST" and path.endswith("wait_ms=100"):
                return 200, {
                    "attempted": 0,
                    "completed": 0,
                    "failed": 0,
                    "items": [],
                }
            if method == "GET" and path == "/compute/queue/status":
                return 200, {
                    "counts": {
                        "queued": 0,
                        "leased": 0,
                        "running": 0,
                        "failed": 0,
                        "dead": len(fault_job_ids),
                        "succeeded": 10,
                        "done": 0,
                        "cancelled": 0,
                    }
                }
            if method == "GET" and path.startswith("/jobs?"):
                if "status=dead" in path:
                    return 200, {
                        "items": [
                            {"job_id": job_id, "job_type": "fault_probe", "status": "dead"}
                            for job_id in fault_job_ids
                        ],
                        "has_more": False,
                    }
                return 200, {"items": [], "has_more": False}
            raise AssertionError((method, path))

    monkeypatch.setattr(
        authority,
        "_collect_real_mutation_receipts",
        lambda *_args, **_kwargs: {"mutations": mutation_rows},
    )
    monkeypatch.setattr(
        authority,
        "_collect_real_job_receipts",
        lambda *_args, **_kwargs: job_payload,
    )
    monkeypatch.setattr(
        authority,
        "_view_receipts",
        lambda *_args: [
            {"view_key": view_key, "passed": True} for view_key in sorted(CLOUD_VIEW_PATHS)
        ],
    )

    result = run_terminal(
        scenario,
        output_dir=tmp_path / "terminal-red",
        http=Http(),
        postgres=Postgres(),
        ui=Ui(),
    )

    assert result["ready"] is False
    assert result["sections"]["imports"]["passed"] is True
    typed = result["sections"]["typed_mutations_jobs"]
    assert len(typed["mutations"]) == len(MUTATION_HANDLERS)
    assert sum(not row["passed"] for row in typed["mutations"]) == 2
    assert typed["mutation_job_pump"]["passed"] is True
    assert len(typed["jobs"]) == 10
    assert result["sections"]["views"]["passed"] is True
    assert any("first_root" in failure for failure in result["blocking_failures"])
    assert any("last_root" in failure for failure in result["blocking_failures"])


def test_terminal_job_receipts_fail_closed_without_losing_the_complete_batch() -> None:
    binding = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_sha256": "c" * 64,
    }
    payload = _actual_job_payload(binding=binding)
    failed = payload["receipts"][0]
    failed["fault_probe"]["attempts"] = 2
    from scripts.phase9_authority_job_receipts import verify_job_matrix

    payload["summary"] = verify_job_matrix(payload["receipts"])

    rows = _job_rows_from_actual_receipts(
        payload,
        binding=binding,
        expected_jobs=sorted(KNOWN_JOB_TYPES),
    )

    assert len(rows) == 10
    assert sum(row["passed"] is False for row in rows) == 1
    assert all(row["matrix_ready"] is False for row in rows)
    red = next(row for row in rows if not row["passed"])
    assert red["classification"] == "AUTHORITY_VIOLATION"
    assert red["dead_letter"] is True
    assert red["attempts"] == 2
    assert red["max_attempts"] == 3


def test_terminal_job_receipts_reject_forged_summary_or_binding() -> None:
    binding = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_sha256": "c" * 64,
    }
    payload = _actual_job_payload(binding=binding)
    payload["summary"] = {**payload["summary"], "ready": False}
    with pytest.raises(TerminalExecutionError, match="job_receipt_summary_invalid"):
        _job_rows_from_actual_receipts(
            payload,
            binding=binding,
            expected_jobs=sorted(KNOWN_JOB_TYPES),
        )

    payload = _actual_job_payload(binding=binding)
    with pytest.raises(TerminalExecutionError, match="job_receipt_binding_invalid"):
        _job_rows_from_actual_receipts(
            payload,
            binding={**binding, "commit": "d" * 40},
            expected_jobs=sorted(KNOWN_JOB_TYPES),
        )


def test_terminal_job_receipts_reject_malformed_numeric_fields_with_stable_red() -> None:
    binding = {
        "commit": "a" * 40,
        "tree": "b" * 40,
        "source_archive_sha256": "c" * 64,
    }
    payload = _actual_job_payload(binding=binding)
    payload["receipts"][0]["fault_probe"]["max_attempts"] = {"invalid": True}

    with pytest.raises(TerminalExecutionError, match="^job_receipt_matrix_invalid$"):
        _job_rows_from_actual_receipts(
            payload,
            binding=binding,
            expected_jobs=sorted(KNOWN_JOB_TYPES),
        )

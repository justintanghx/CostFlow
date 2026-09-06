from __future__ import annotations

import asyncio
import copy
import gc
import hashlib
import importlib.util
import inspect
import json
import os
import threading
import weakref
from pathlib import Path
from types import SimpleNamespace

import pytest

from business_api.change_events import (
    canonical_content_hash,
    projection_completion_event_id,
    projection_completion_payload,
)
from business_api.source_identity import record_id_for_key
from tests.test_file_import_goldens import GOLDENS

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "phase9_full_cloud_authority_ui_driver.py"
EXPECTED_IMPORT_TYPES = {
    "contract_ledger",
    "cost_code_dict",
    "off_process_cost",
    "project_area",
    "project_budget",
    "project_master",
    "source_payment_lark",
    "source_ramp",
    "source_speed_lark",
    "vendor_master",
    "worker_roster",
}


def _load_module():
    spec = importlib.util.spec_from_file_location("phase9_full_cloud_authority_ui_driver", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_desktop_factory_transfers_optional_preconfigured_http_client(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    mod = _load_module()
    captured = {}

    class FakeLiveDesktop:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(mod, "LiveDesktop", FakeLiveDesktop)
    factory = object.__new__(mod.DesktopFactory)
    factory.app = object()
    factory.active_root = tmp_path
    client = object()
    account = mod.AccountSpec(
        context="test",
        token="token",
        session_id="session",
        account_id="account",
    )
    contract = mod.DriverContract(
        api_url="https://localhost:63487",
        org_id="org",
        project_id="project",
        authority_view_key="flow",
        offline_probe_view_key="flow",
        accounts=(account, account),
        imports={},
        sse_probe_mutations=(),
        timeout_seconds=30,
    )
    business_api_transport = object()

    built = factory.build(
        account=account,
        contract=contract,
        profile_root=tmp_path,
        cache_path=tmp_path / "cache.json",
        http_client=client,
        business_api_transport=business_api_transport,
    )

    assert isinstance(built, FakeLiveDesktop)
    assert captured["http_client"] is client
    assert captured["business_api_transport"] is business_api_transport


def _scenario(tmp_path: Path) -> Path:
    fixtures = []
    for import_type in sorted(EXPECTED_IMPORT_TYPES):
        filename, factory = GOLDENS[import_type]
        fixture = tmp_path / f"{import_type}-{filename}"
        fixture.write_bytes(factory())
        fixtures.append(
            {
                "import_type": import_type,
                "file": str(fixture),
                "sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
                **(
                    {
                        "import_mode": "snapshot",
                        "form_key": "other_ramp",
                        "snapshot_mode": "complete_form",
                        "identity_version": "ramp.identity.v2",
                    }
                    if import_type == "source_ramp"
                    else {}
                ),
            }
        )
    payload = {
        "schema": "costflow.full_cloud_authority_terminal.v1",
        "runtime": {
            "api_url": "http://127.0.0.1:8089",
            "token_a_env": "TOKEN_A",
            "token_b_env": "TOKEN_B",
            "sessions": {"a": "session-a", "b": "session-b"},
            "project_id": "project-1",
        },
        "imports": fixtures,
        "ui_runtime": {
            "org_id": "org-1",
            "authority_view_key": "flow",
            "offline_probe_view_key": "cost_summary",
            "account_a_env": "ACCOUNT_A",
            "account_b_env": "ACCOUNT_B",
            "sse_probe_mutations": [
                {
                    "operation": "upsert",
                    "entity_type": "ai_cost_analysis",
                    "entity_id": f"probe-{index}-{{run_id}}",
                    "expected_revision": "0",
                    "payload": {"project_id": "project-1", "probe": index},
                    "idempotency_key": f"probe-{index}-{{run_id}}",
                    "client_mutation_id": f"probe-{index}-{{run_id}}",
                }
                for index in range(4)
            ],
        },
    }
    path = tmp_path / "scenario.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _ramp_focused_scenario(
    tmp_path: Path,
    *,
    form_key: str = "other_ramp",
) -> Path:
    expected_hash = {
        "other_ramp": ("05f88bbc9a394442f4b34a0528cfc8fae74c7628bfe5694e5bcf657db565c3b6"),
        "construction_ramp": ("e0c16e200573ae6eaa5e371607c3b90e5184de5ee90c68bb3738ed58c4e095aa"),
    }[form_key]
    fixture = tmp_path / f"{form_key}.csv"
    fixture.write_text("Receipts Link,Amount\nhttps://ramp.example/1,1\n", encoding="utf-8")
    payload = {
        "schema": "costflow.ramp_focused_staging.scenario.v1",
        "formal_terminal": False,
        "runtime": {
            "api_url": "http://127.0.0.1:8089",
            "token_a_env": "TOKEN_A",
            "token_b_env": "TOKEN_B",
            "sessions": {
                "a": "11111111-1111-4111-8111-111111111111",
                "b": "22222222-2222-4222-8222-222222222222",
            },
            "project_id": "project-1",
        },
        "imports": [
            {
                "import_type": "source_ramp",
                "file": str(fixture),
                "sha256": expected_hash,
                "import_mode": "snapshot",
                "form_key": form_key,
                "snapshot_mode": "complete_form",
                "identity_version": "ramp.identity.v2",
            }
        ],
        "ui_runtime": {
            "org_id": "local",
            "account_a_env": "ACCOUNT_A",
            "account_b_env": "ACCOUNT_B",
            "timeout_seconds": 30.0,
        },
        "database_scope": {
            "mode": "disposable_ramp_candidate",
            "database_fingerprint": "c" * 64,
            "database_fingerprint_env": "CANDIDATE_DATABASE_FINGERPRINT",
        },
        "phase3_staging_contract": {
            "contract_id": "costflow.2.2.2.ramp.phase3.v1",
            "legacy_snapshot_sha256": "a" * 64,
        },
    }
    path = tmp_path / f"{form_key}-focused-scenario.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _controlled_case_scenario(
    tmp_path: Path,
    *,
    mod,
    case_id: str,
) -> Path:
    case = next(case for case in mod._RAMP_CONTROLLED_CASE_REGISTRY if case.case_id == case_id)
    rows = []
    fixture_rows = mod._controlled_ramp_fixture_rows(case_id)
    for slot in sorted({step.fixture_slot for step in case.steps}):
        fixture = tmp_path / f"{case_id}-{slot}.csv"
        mod._write_controlled_csv(fixture, fixture_rows[slot])
        rows.append(
            {
                "slot": slot,
                "import_type": "source_ramp",
                "file": str(fixture),
                "sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
                "import_mode": "snapshot",
                "form_key": "other_ramp",
                "snapshot_mode": "complete_form",
                "identity_version": "ramp.identity.v2",
            }
        )
    payload = {
        "schema": "costflow.ramp_controlled_case.scenario.v1",
        "formal_terminal": False,
        "case_id": case_id,
        "runtime": {
            "api_url": "http://127.0.0.1:8089",
            "token_a_env": "TOKEN_A",
            "token_b_env": "TOKEN_B",
            "sessions": {
                "a": "11111111-1111-4111-8111-111111111111",
                "b": "22222222-2222-4222-8222-222222222222",
            },
            "project_id": "controlled-project",
        },
        "ui_runtime": {
            "org_id": "local",
            "account_a_env": "ACCOUNT_A",
            "account_b_env": "ACCOUNT_B",
        },
        "validation_scope": {
            "mode": "disposable_ramp_controlled_case",
            "scope_id": f"controlled-{case_id}",
            "database_fingerprint": "a" * 64,
            "database_fingerprint_env": "CONTROLLED_DATABASE_FINGERPRINT",
            "candidate_database_fingerprint": "b" * 64,
            "candidate_source_access": False,
            "require_empty_ramp": True,
        },
        "case_inputs": rows,
    }
    path = tmp_path / f"{case_id}-controlled-scenario.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _ramp_prepare_contract(tmp_path: Path) -> Path:
    other = tmp_path / "download1.csv"
    construction = tmp_path / "download2.csv"
    other.write_text("other fixture", encoding="utf-8")
    construction.write_text("construction fixture", encoding="utf-8")
    payload = {
        "schema": "costflow.ramp_focused_staging.prepare.v1",
        "formal_terminal": False,
        "runtime": {
            "api_url": "http://127.0.0.1:8089",
            "token_a_env": "TOKEN_A",
            "token_b_env": "TOKEN_B",
            "sessions": {
                "a": "11111111-1111-4111-8111-111111111111",
                "b": "22222222-2222-4222-8222-222222222222",
            },
            "project_id": "project-1",
        },
        "ui_runtime": {
            "org_id": "local",
            "account_a_env": "ACCOUNT_A",
            "account_b_env": "ACCOUNT_B",
            "timeout_seconds": 30.0,
        },
        "database_scopes": {
            "candidate": {
                "mode": "disposable_ramp_candidate",
                "database_fingerprint": "c" * 64,
                "database_fingerprint_env": ("CANDIDATE_DATABASE_FINGERPRINT"),
            },
            "controlled": {
                "mode": "disposable_ramp_controlled_case",
                "database_fingerprint": "d" * 64,
                "database_fingerprint_env": ("CONTROLLED_DATABASE_FINGERPRINT"),
            },
        },
        "phase3_staging_contract": {
            "contract_id": "costflow.2.2.2.ramp.phase3.v1",
            "legacy_snapshot_sha256": "a" * 64,
        },
        "real_inputs": [
            {
                "form_key": "other_ramp",
                "file": str(other),
                "sha256": ("05f88bbc9a394442f4b34a0528cfc8fae74c7628bfe5694e5bcf657db565c3b6"),
                "input_row_count": 3_100,
            },
            {
                "form_key": "construction_ramp",
                "file": str(construction),
                "sha256": ("e0c16e200573ae6eaa5e371607c3b90e5184de5ee90c68bb3738ed58c4e095aa"),
                "input_row_count": 520,
            },
        ],
    }
    path = tmp_path / "ramp-prepare.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _configure_phase3_api_factory(
    *,
    mod,
    monkeypatch: pytest.MonkeyPatch,
    contract_path: Path,
    dsn: str = (
        "postgresql://costflow_business:secret@127.0.0.1:51795/"
        "costflow_staging_phase3_candidate_cccccccccccccccc"
    ),
) -> None:
    monkeypatch.setenv(mod._PHASE3_API_CONTRACT_ENV, str(contract_path))
    monkeypatch.setenv("TOKEN_A", "phase3-secret-token-a")
    monkeypatch.setenv("TOKEN_B", "phase3-secret-token-b")
    monkeypatch.setenv("ACCOUNT_A", "33333333-3333-4333-8333-333333333333")
    monkeypatch.setenv("ACCOUNT_B", "44444444-4444-4444-8444-444444444444")
    monkeypatch.setenv("CANDIDATE_DATABASE_FINGERPRINT", "c" * 64)
    monkeypatch.setenv("CONTROLLED_DATABASE_FINGERPRINT", "d" * 64)
    monkeypatch.setenv("BUSINESS_DB_DSN", dsn)
    monkeypatch.setenv("BUSINESS_API_ENVIRONMENT", "phase3_focused")
    monkeypatch.delenv("BUSINESS_READ_DB_PATH", raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_ANON_KEY", raising=False)
    monkeypatch.delenv(
        "COSTFLOW_PHASE3_RAMP_STAGING_CONTRACT",
        raising=False,
    )
    monkeypatch.delenv(
        "COSTFLOW_PHASE3_RAMP_LEGACY_SNAPSHOT_SHA256",
        raising=False,
    )
    monkeypatch.delenv(
        "BUSINESS_API_ACTIVE_SESSION_ENFORCEMENT_ENABLED",
        raising=False,
    )


def _accept_test_phase3_input(mod, raw, *, expected_form_key):
    return {
        "form_key": expected_form_key,
        "file": str(Path(raw["file"]).resolve()),
        "sha256": raw["sha256"],
        "input_row_count": mod._PHASE3_RAMP_FIXED_INPUTS[expected_form_key]["input_row_count"],
    }


def _zero_authority_counters(mod) -> dict:
    contract = mod.local_compute_probe_contract()
    probe = {
        **contract,
        "instrumented_ids": list(contract["expected_ids"]),
        "uncovered_ids": [],
        "covered_categories": sorted(contract["required_categories"]),
        "call_counts": {probe_id: 0 for probe_id in contract["expected_ids"]},
        "category_call_counts": {category: 0 for category in contract["required_categories"]},
    }
    return {
        "shared_business_reads": 0,
        "shared_business_writes": 0,
        "fallbacks": 0,
        "outbox_rows": 0,
        "shared_compute": 0,
        "sync_engine_calls": 0,
        "local_compute_calls": 0,
        "sqlite_write_guard": True,
        "local_compute_probe": probe,
    }


def test_contract_is_loopback_secret_indirect_and_requires_four_sse_mutations(
    tmp_path, monkeypatch
) -> None:
    mod = _load_module()
    path = _scenario(tmp_path)
    monkeypatch.setenv("TOKEN_A", "secret-a")
    monkeypatch.setenv("TOKEN_B", "secret-b")
    monkeypatch.setenv("ACCOUNT_A", "account-a")
    monkeypatch.setenv("ACCOUNT_B", "account-b")

    contract = mod.load_contract(path)

    assert contract.api_url == "http://127.0.0.1:8089"
    assert contract.accounts[0].account_id == "account-a"
    assert contract.accounts[1].account_id == "account-b"
    assert len(contract.sse_probe_mutations) == 4
    assert set(contract.imports) == EXPECTED_IMPORT_TYPES
    assert contract.imports["source_speed_lark"].path.name == "source_speed_lark-speed.xlsx"

    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["runtime"]["api_url"] = "https://api.costflowx.com/business-api"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(mod.DriverContractError, match="authority_target_not_loopback"):
        mod.load_contract(path)


def test_contract_requires_the_exact_eleven_shipping_import_identities(
    tmp_path, monkeypatch
) -> None:
    mod = _load_module()
    from costflow.services.business_api_source_imports import (
        BUSINESS_FILE_IMPORT_TYPES,
        SOURCE_FILE_IMPORT_TYPES,
    )

    assert EXPECTED_IMPORT_TYPES == set(BUSINESS_FILE_IMPORT_TYPES) | set(
        SOURCE_FILE_IMPORT_TYPES.values()
    )
    assert mod._UI_IMPORT_TYPES == EXPECTED_IMPORT_TYPES
    path = _scenario(tmp_path)
    monkeypatch.setenv("TOKEN_A", "secret-a")
    monkeypatch.setenv("TOKEN_B", "secret-b")
    monkeypatch.setenv("ACCOUNT_A", "account-a")
    monkeypatch.setenv("ACCOUNT_B", "account-b")
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["imports"].pop()
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(mod.DriverContractError, match="import_fixture_matrix_incomplete"):
        mod.load_contract(path)


def test_ramp_focused_contract_accepts_one_form_without_terminal_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    monkeypatch.setenv("TOKEN_A", "secret-a")
    monkeypatch.setenv("TOKEN_B", "secret-b")
    monkeypatch.setenv("ACCOUNT_A", "account-a")
    monkeypatch.setenv("ACCOUNT_B", "account-b")
    monkeypatch.setenv("CANDIDATE_DATABASE_FINGERPRINT", "c" * 64)
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: {
            "form_key": expected_form_key,
            "file": str(Path(raw["file"]).resolve()),
            "sha256": raw["sha256"],
            "input_row_count": mod._PHASE3_RAMP_FIXED_INPUTS[expected_form_key]["input_row_count"],
        },
    )

    focused = mod.load_ramp_focused_scenario(path)

    assert set(focused.driver.imports) == {"source_ramp"}
    assert focused.driver.imports["source_ramp"].form_key == "other_ramp"
    assert focused.driver.sse_probe_mutations == ()
    with pytest.raises(mod.DriverContractError, match="scenario_schema_invalid"):
        mod.load_contract(path)


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        (
            lambda raw: raw.update(formal_terminal=True),
            "ramp_focused_terminal_claim_forbidden",
        ),
        (
            lambda raw: raw["imports"].append(dict(raw["imports"][0])),
            "ramp_focused_scenario_incomplete",
        ),
        (
            lambda raw: raw["runtime"].update(api_url="https://api.costflowx.com/business-api"),
            "authority_target_not_loopback",
        ),
    ],
)
def test_ramp_focused_contract_fails_closed_without_exact_minimal_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutation,
    error: str,
) -> None:
    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    mutation(raw)
    path.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setenv("TOKEN_A", "secret-a")
    monkeypatch.setenv("TOKEN_B", "secret-b")
    monkeypatch.setenv("ACCOUNT_A", "account-a")
    monkeypatch.setenv("ACCOUNT_B", "account-b")
    monkeypatch.setenv("CANDIDATE_DATABASE_FINGERPRINT", "c" * 64)
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: {
            "form_key": expected_form_key,
            "file": str(Path(raw["file"]).resolve()),
            "sha256": raw["sha256"],
            "input_row_count": mod._PHASE3_RAMP_FIXED_INPUTS[expected_form_key]["input_row_count"],
        },
    )

    with pytest.raises(mod.DriverContractError, match=error):
        mod.load_ramp_focused_scenario(path)


def test_ramp_focused_loader_rejects_nonfixed_file_path_even_with_plan_hash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    monkeypatch.setenv("TOKEN_A", "secret-a")
    monkeypatch.setenv("TOKEN_B", "secret-b")
    monkeypatch.setenv("ACCOUNT_A", "account-a")
    monkeypatch.setenv("ACCOUNT_B", "account-b")
    monkeypatch.setenv("CANDIDATE_DATABASE_FINGERPRINT", "c" * 64)

    with pytest.raises(
        mod.DriverContractError,
        match="ramp_focused_fixture_invalid",
    ):
        mod.load_ramp_focused_scenario(path)


def test_phase3_loopback_api_factory_uses_strict_postgres_composition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from business_api.account_security import PostgresAccountSecurityStore
    from business_api.auth import AuthError
    from business_api.change_events import PostgresChangeEventStore
    from business_api.import_lifecycle import PostgresImportLifecycleStore
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.postgres_repository import PostgresBusinessRepository
    from business_api.sessions import PostgresSessionChecker

    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )

    app = mod.phase3_loopback_api_app_factory()

    assert isinstance(app.state.repository, PostgresBusinessRepository)
    assert isinstance(app.state.read_model_provider, PostgresReadModelProvider)
    assert isinstance(app.state.session_checker, PostgresSessionChecker)
    assert isinstance(app.state.account_security, PostgresAccountSecurityStore)
    assert isinstance(app.state.change_event_store, PostgresChangeEventStore)
    assert isinstance(
        app.state.import_lifecycle_store,
        PostgresImportLifecycleStore,
    )
    assert app.state.session_checker.enabled is True
    assert app.state.session_checker._pool is app.state.async_postgres_pool
    assert app.state.repository._pool is app.state.async_postgres_pool
    assert app.state.account_security._pool is app.state.async_postgres_pool
    assert app.state.change_event_store._pool is app.state.async_postgres_pool
    assert app.state.import_lifecycle_store._pool is app.state.async_postgres_pool
    assert app.state.secure_import_service._durable_lifecycle is app.state.import_lifecycle_store
    assert app.state.async_postgres_pool._pool is None
    assert app.state.read_model_provider._pool is None
    assert app.state.read_model_provider._dsn == (
        "postgresql://costflow_business:secret@127.0.0.1:51795/"
        "costflow_staging_phase3_candidate_cccccccccccccccc"
    )
    assert app.state.read_model_provider._org_id == "local"
    assert app.state.secure_import_service._org_id == "local"
    assert app.state.read_model_provider._pool_min_size == (
        app.state.settings.postgres_read_pool_min_size
    )
    assert app.state.read_model_provider._pool_max_size == (
        app.state.settings.postgres_read_pool_max_size
    )
    assert app.state.read_model_provider._pool_timeout_seconds == (
        app.state.settings.postgres_read_pool_timeout_seconds
    )
    context_a = asyncio.run(app.state.auth_backend.user_from_bearer("phase3-secret-token-a"))
    context_b = asyncio.run(app.state.auth_backend.user_from_bearer("phase3-secret-token-b"))
    assert (
        context_a.user_id,
        context_a.role,
        context_a.org_id,
        context_a.project_ids,
    ) == (
        "33333333-3333-4333-8333-333333333333",
        "super_admin",
        "local",
        ["project-1"],
    )
    assert (
        context_b.user_id,
        context_b.role,
        context_b.org_id,
        context_b.project_ids,
    ) == (
        "44444444-4444-4444-8444-444444444444",
        "editor",
        "local",
        ["project-1"],
    )
    with pytest.raises(AuthError, match="phase3_password_sign_in_disabled"):
        asyncio.run(app.state.auth_backend.sign_in("account", "password"))
    with pytest.raises(AuthError, match="phase3_password_change_disabled"):
        asyncio.run(
            app.state.auth_backend.change_password(
                "phase3-secret-token-a",
                "replacement",
            )
        )
    with pytest.raises(AuthError, match="phase3_bearer_token_rejected"):
        asyncio.run(app.state.auth_backend.user_from_bearer("unknown"))
    assert app.state.secure_import_service._ramp_staging_contract == {
        "contract_id": "costflow.2.2.2.ramp.phase3.v1",
        "legacy_snapshot_sha256": "a" * 64,
    }
    assert app.state.phase3_loopback_contract["full_cloud_denied_supported"] is False
    assert app.state.phase3_loopback_contract["database"] == (
        "costflow_staging_phase3_candidate_cccccccccccccccc"
    )
    assert "COSTFLOW_PHASE3_RAMP_STAGING_CONTRACT" not in os.environ
    assert "COSTFLOW_PHASE3_RAMP_LEGACY_SNAPSHOT_SHA256" not in os.environ
    safe_state = json.dumps(app.state.phase3_loopback_contract)
    captured = capsys.readouterr()
    for secret in ("phase3-secret-token-a", "phase3-secret-token-b"):
        assert secret not in repr(app.state.auth_backend)
        assert secret not in safe_state
        assert secret not in captured.out
        assert secret not in captured.err


def test_phase3_loopback_api_uses_selector_loop_factory() -> None:
    from uvicorn import Config

    loop_factory = Config(
        ("scripts.phase9_full_cloud_authority_ui_driver:phase3_loopback_api_app_factory"),
        factory=True,
        loop=("scripts.phase9_full_cloud_authority_ui_driver:phase3_selector_loop_factory"),
    ).get_loop_factory()
    loop = loop_factory()
    try:
        assert isinstance(loop, asyncio.SelectorEventLoop)
    finally:
        loop.close()


def test_phase3_loopback_api_factory_constructs_without_database_or_import_io(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg

    from business_api.import_lifecycle import PostgresImportLifecycleStore
    from business_api.postgres_pool import AsyncPostgresPool
    from business_api.postgres_read_models import PostgresReadModelProvider
    from business_api.postgres_repository import PostgresBusinessRepository

    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )
    calls = {
        "direct_connect": 0,
        "async_pool": 0,
        "sync_pool": 0,
        "preview": 0,
        "import": 0,
        "lifecycle": 0,
    }

    def forbidden(name):
        def fail(*args, **kwargs):
            del args, kwargs
            calls[name] += 1
            raise AssertionError(f"unexpected_phase3_factory_io:{name}")

        return fail

    async def forbidden_async(name, *args, **kwargs):
        del args, kwargs
        calls[name] += 1
        raise AssertionError(f"unexpected_phase3_factory_io:{name}")

    monkeypatch.setattr(psycopg, "connect", forbidden("direct_connect"))
    monkeypatch.setattr(
        AsyncPostgresPool,
        "_connection_pool",
        lambda self: forbidden_async("async_pool"),
    )
    monkeypatch.setattr(
        PostgresReadModelProvider,
        "_connection_pool",
        forbidden("sync_pool"),
    )
    monkeypatch.setattr(
        PostgresBusinessRepository,
        "preview_source_import",
        lambda self, *args, **kwargs: forbidden_async(
            "preview",
            *args,
            **kwargs,
        ),
    )
    monkeypatch.setattr(
        PostgresBusinessRepository,
        "import_source",
        lambda self, *args, **kwargs: forbidden_async(
            "import",
            *args,
            **kwargs,
        ),
    )
    monkeypatch.setattr(
        PostgresImportLifecycleStore,
        "persist_preview",
        lambda self, *args, **kwargs: forbidden_async(
            "lifecycle",
            *args,
            **kwargs,
        ),
    )

    app = mod.phase3_loopback_api_app_factory()

    assert app.state.async_postgres_pool._pool is None
    assert app.state.read_model_provider._pool is None
    assert calls == {name: 0 for name in calls}


def test_phase3_loopback_api_factory_accepts_prepare_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    path = _ramp_prepare_contract(tmp_path)
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )

    app = mod.phase3_loopback_api_app_factory()

    assert app.state.phase3_loopback_contract["schema"] == (
        "costflow.ramp_focused_staging.prepare.v1"
    )
    assert app.state.phase3_loopback_contract["formal_terminal"] is False
    assert app.state.phase3_loopback_contract["scope"] == ("phase3_focused_only")


def test_phase3_loopback_api_factory_accepts_controlled_contract_without_staging_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    path = _controlled_case_scenario(
        tmp_path,
        mod=mod,
        case_id="missing_receipts_link",
    )
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
        dsn=(
            "postgresql://costflow_business:secret@127.0.0.1:51795/"
            "costflow_staging_phase3_controlled_aaaaaaaaaaaaaaaa"
        ),
    )
    monkeypatch.setenv("CONTROLLED_DATABASE_FINGERPRINT", "a" * 64)
    monkeypatch.setenv("CANDIDATE_DATABASE_FINGERPRINT", "b" * 64)

    app = mod.phase3_loopback_api_app_factory()

    assert app.state.phase3_loopback_contract["scope"] == ("phase3_controlled_only")
    assert app.state.phase3_loopback_contract["database"] == (
        "costflow_staging_phase3_controlled_aaaaaaaaaaaaaaaa"
    )
    assert app.state.read_model_provider._org_id == "local"
    assert app.state.secure_import_service._org_id == "local"
    assert app.state.secure_import_service._ramp_staging_contract == {}
    assert "COSTFLOW_PHASE3_RAMP_STAGING_CONTRACT" not in os.environ
    assert "COSTFLOW_PHASE3_RAMP_LEGACY_SNAPSHOT_SHA256" not in os.environ


@pytest.mark.parametrize(
    ("environment_name", "environment_value"),
    [
        (
            "COSTFLOW_PHASE3_RAMP_STAGING_CONTRACT",
            "costflow.2.2.2.ramp.phase3.v1",
        ),
        (
            "COSTFLOW_PHASE3_RAMP_LEGACY_SNAPSHOT_SHA256",
            "a" * 64,
        ),
    ],
)
def test_phase3_loopback_api_factory_rejects_controlled_staging_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    environment_name: str,
    environment_value: str,
) -> None:
    mod = _load_module()
    path = _controlled_case_scenario(
        tmp_path,
        mod=mod,
        case_id="missing_receipts_link",
    )
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
        dsn=(
            "postgresql://costflow_business:secret@127.0.0.1:51795/"
            "costflow_staging_phase3_controlled_aaaaaaaaaaaaaaaa"
        ),
    )
    monkeypatch.setenv("CONTROLLED_DATABASE_FINGERPRINT", "a" * 64)
    monkeypatch.setenv("CANDIDATE_DATABASE_FINGERPRINT", "b" * 64)
    monkeypatch.setenv(environment_name, environment_value)

    with pytest.raises(
        mod.DriverContractError,
        match="phase3_ramp_staging_environment_forbidden",
    ):
        mod.phase3_loopback_api_app_factory()


@pytest.mark.parametrize(
    ("environment_name", "environment_value"),
    [
        ("COSTFLOW_PHASE3_RAMP_STAGING_CONTRACT", "wrong-contract"),
        ("COSTFLOW_PHASE3_RAMP_LEGACY_SNAPSHOT_SHA256", "b" * 64),
    ],
)
def test_phase3_loopback_api_factory_rejects_stale_candidate_staging_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    environment_name: str,
    environment_value: str,
) -> None:
    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    monkeypatch.setenv(environment_name, environment_value)
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )

    with pytest.raises(
        mod.DriverContractError,
        match="phase3_ramp_staging_environment_mismatch",
    ):
        mod.phase3_loopback_api_app_factory()

    assert os.environ[environment_name] == environment_value


def test_phase3_loopback_api_factory_rejects_resealed_controlled_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    path = _controlled_case_scenario(
        tmp_path,
        mod=mod,
        case_id="missing_receipts_link",
    )
    raw = json.loads(path.read_text(encoding="utf-8"))
    fixture_path = Path(raw["case_inputs"][0]["file"])
    fixture_path.write_text(
        "Receipts Link,Amount\nhttps://tampered.invalid,99\n",
        encoding="utf-8",
    )
    raw["case_inputs"][0]["sha256"] = hashlib.sha256(fixture_path.read_bytes()).hexdigest()
    path.write_text(json.dumps(raw), encoding="utf-8")
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
        dsn=(
            "postgresql://costflow_business:secret@127.0.0.1:51795/"
            "costflow_staging_phase3_controlled_aaaaaaaaaaaaaaaa"
        ),
    )
    monkeypatch.setenv("CONTROLLED_DATABASE_FINGERPRINT", "a" * 64)
    monkeypatch.setenv("CANDIDATE_DATABASE_FINGERPRINT", "b" * 64)

    with pytest.raises(
        mod.DriverContractError,
        match="ramp_controlled_case_input_invalid",
    ):
        mod.phase3_loopback_api_app_factory()


def test_phase3_loopback_api_factory_rejects_controlled_candidate_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    path = _controlled_case_scenario(
        tmp_path,
        mod=mod,
        case_id="missing_receipts_link",
    )
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    monkeypatch.setenv("CONTROLLED_DATABASE_FINGERPRINT", "a" * 64)
    monkeypatch.setenv("CANDIDATE_DATABASE_FINGERPRINT", "b" * 64)

    with pytest.raises(
        mod.DriverContractError,
        match="phase3_loopback_database_invalid",
    ):
        mod.phase3_loopback_api_app_factory()


def test_phase3_loopback_api_factory_rejects_remote_client_before_database_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )
    app = mod.phase3_loopback_api_app_factory()
    calls = {"session": 0, "read_model": 0}

    async def forbidden_session(*args, **kwargs):
        del args, kwargs
        calls["session"] += 1
        raise AssertionError("remote_request_reached_session_store")

    def forbidden_read_model(*args, **kwargs):
        del args, kwargs
        calls["read_model"] += 1
        raise AssertionError("remote_request_reached_read_model")

    monkeypatch.setattr(
        type(app.state.session_checker),
        "require_active",
        forbidden_session,
    )
    monkeypatch.setattr(
        type(app.state.read_model_provider),
        "project_master",
        forbidden_read_model,
    )

    async def request_from_remote_client():
        transport = httpx.ASGITransport(
            app=app,
            client=("203.0.113.7", 32100),
        )
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://phase3.test",
        ) as client:
            return await client.get(
                "/read-models/projects",
                headers={
                    "Authorization": "Bearer phase3-secret-token-a",
                    "X-CostFlow-Actor-Session-Id": ("11111111-1111-4111-8111-111111111111"),
                    "X-Forwarded-For": "127.0.0.1",
                },
            )

    response = asyncio.run(request_from_remote_client())

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == ("phase3_loopback_client_required")
    assert calls == {"session": 0, "read_model": 0}


@pytest.mark.parametrize(
    ("api_url", "error"),
    [
        (
            "https://api.costflowx.com:443/business-api",
            "phase3_loopback_api_url_invalid",
        ),
        ("http://127.0.0.1", "phase3_loopback_api_url_invalid"),
        ("http://[::1]:8089", "phase3_loopback_api_url_invalid"),
    ],
)
def test_phase3_loopback_api_factory_rejects_non_strict_api_urls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    api_url: str,
    error: str,
) -> None:
    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["runtime"]["api_url"] = api_url
    path.write_text(json.dumps(raw), encoding="utf-8")
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )

    with pytest.raises(mod.DriverContractError, match=error):
        mod.phase3_loopback_api_app_factory()


def test_phase3_loopback_api_factory_rejects_nonlocal_org(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["ui_runtime"]["org_id"] = "other-org"
    path.write_text(json.dumps(raw), encoding="utf-8")
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )

    with pytest.raises(
        mod.DriverContractError,
        match="phase3_loopback_org_invalid",
    ):
        mod.phase3_loopback_api_app_factory()


@pytest.mark.parametrize(
    ("mutate_contract", "mutate_environment", "error"),
    [
        (
            lambda raw: raw["runtime"].update(token_a_env="CANDIDATE_DATABASE_FINGERPRINT"),
            lambda monkeypatch: None,
            "phase3_loopback_identity_env_invalid",
        ),
        (
            lambda raw: None,
            lambda monkeypatch: monkeypatch.setenv(
                "TOKEN_A",
                "33333333-3333-4333-8333-333333333333",
            ),
            "phase3_loopback_identity_values_not_distinct",
        ),
        (
            lambda raw: raw["runtime"].update(token_a_env=" business_db_dsn "),
            lambda monkeypatch: monkeypatch.setenv(
                "business_db_dsn",
                (
                    "postgresql://costflow_business:secret@127.0.0.1:51795/"
                    "costflow_staging_phase3_candidate_cccccccccccccccc"
                ),
            ),
            "phase3_loopback_identity_env_invalid",
        ),
        (
            lambda raw: None,
            lambda monkeypatch: (
                monkeypatch.setenv(
                    "ACCOUNT_A",
                    "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                ),
                monkeypatch.setenv(
                    "TOKEN_A",
                    "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa".upper(),
                ),
            ),
            "phase3_loopback_identity_values_not_distinct",
        ),
        (
            lambda raw: None,
            lambda monkeypatch: monkeypatch.setenv("TOKEN_A", "C" * 64),
            "phase3_loopback_identity_values_not_distinct",
        ),
    ],
)
def test_phase3_loopback_api_factory_rejects_cross_boundary_identity_reuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutate_contract,
    mutate_environment,
    error: str,
) -> None:
    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    mutate_contract(raw)
    path.write_text(json.dumps(raw), encoding="utf-8")
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    mutate_environment(monkeypatch)
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )

    with pytest.raises(mod.DriverContractError, match=error):
        mod.phase3_loopback_api_app_factory()


def test_phase3_loopback_api_factory_rejects_controlled_fingerprint_env_alias(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    path = _controlled_case_scenario(
        tmp_path,
        mod=mod,
        case_id="missing_receipts_link",
    )
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["validation_scope"]["database_fingerprint_env"] = " CONTROLLED_DATABASE_FINGERPRINT "
    raw["runtime"]["token_a_env"] = "CONTROLLED_DATABASE_FINGERPRINT"
    path.write_text(json.dumps(raw), encoding="utf-8")
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
        dsn=(
            "postgresql://costflow_business:secret@127.0.0.1:51795/"
            "costflow_staging_phase3_controlled_aaaaaaaaaaaaaaaa"
        ),
    )
    monkeypatch.setenv("CONTROLLED_DATABASE_FINGERPRINT", "a" * 64)
    monkeypatch.setenv("CANDIDATE_DATABASE_FINGERPRINT", "b" * 64)

    with pytest.raises(
        mod.DriverContractError,
        match="phase3_loopback_identity_env_invalid",
    ):
        mod.phase3_loopback_api_app_factory()


@pytest.mark.parametrize(
    ("contract_kind", "token"),
    [
        ("prepare_controlled_scope", "D" * 64),
        ("controlled_candidate_scope", "B" * 64),
    ],
)
def test_phase3_loopback_api_factory_rejects_any_declared_fingerprint_as_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    contract_kind: str,
    token: str,
) -> None:
    mod = _load_module()
    if contract_kind == "prepare_controlled_scope":
        path = _ramp_prepare_contract(tmp_path)
        dsn = (
            "postgresql://costflow_business:secret@127.0.0.1:51795/"
            "costflow_staging_phase3_candidate_cccccccccccccccc"
        )
    else:
        path = _controlled_case_scenario(
            tmp_path,
            mod=mod,
            case_id="missing_receipts_link",
        )
        dsn = (
            "postgresql://costflow_business:secret@127.0.0.1:51795/"
            "costflow_staging_phase3_controlled_aaaaaaaaaaaaaaaa"
        )
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
        dsn=dsn,
    )
    if contract_kind == "controlled_candidate_scope":
        monkeypatch.setenv("CONTROLLED_DATABASE_FINGERPRINT", "a" * 64)
        monkeypatch.setenv("CANDIDATE_DATABASE_FINGERPRINT", "b" * 64)
    monkeypatch.setenv("TOKEN_A", token)
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )

    with pytest.raises(
        mod.DriverContractError,
        match="phase3_loopback_identity_values_not_distinct",
    ):
        mod.phase3_loopback_api_app_factory()


def test_phase3_loopback_api_factory_rejects_prepare_inactive_fingerprint_env_alias(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    path = _ramp_prepare_contract(tmp_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["runtime"]["token_a_env"] = "controlled_database_fingerprint"
    path.write_text(json.dumps(raw), encoding="utf-8")
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    monkeypatch.setenv(
        "controlled_database_fingerprint",
        "phase3-secret-token-from-inactive-scope",
    )
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )

    with pytest.raises(
        mod.DriverContractError,
        match="phase3_loopback_identity_env_invalid",
    ):
        mod.phase3_loopback_api_app_factory()


@pytest.mark.parametrize("contract_kind", ["focused", "prepare", "controlled"])
def test_phase3_loopback_api_factory_hashes_the_parsed_contract_bytes_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    contract_kind: str,
) -> None:
    mod = _load_module()
    if contract_kind == "focused":
        path = _ramp_focused_scenario(tmp_path)
        dsn = (
            "postgresql://costflow_business:secret@127.0.0.1:51795/"
            "costflow_staging_phase3_candidate_cccccccccccccccc"
        )
    elif contract_kind == "prepare":
        path = _ramp_prepare_contract(tmp_path)
        dsn = (
            "postgresql://costflow_business:secret@127.0.0.1:51795/"
            "costflow_staging_phase3_candidate_cccccccccccccccc"
        )
    else:
        path = _controlled_case_scenario(
            tmp_path,
            mod=mod,
            case_id="missing_receipts_link",
        )
        dsn = (
            "postgresql://costflow_business:secret@127.0.0.1:51795/"
            "costflow_staging_phase3_controlled_aaaaaaaaaaaaaaaa"
        )
    original_payload = path.read_bytes()
    original_sha256 = hashlib.sha256(original_payload).hexdigest()
    replacement = json.loads(original_payload.decode("utf-8"))
    replacement["ui_runtime"]["org_id"] = "replacement-org"
    replacement_payload = json.dumps(replacement).encode("utf-8")
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
        dsn=dsn,
    )
    if contract_kind == "controlled":
        monkeypatch.setenv("CONTROLLED_DATABASE_FINGERPRINT", "a" * 64)
        monkeypatch.setenv("CANDIDATE_DATABASE_FINGERPRINT", "b" * 64)
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )
    original_read_bytes = Path.read_bytes
    contract_reads = 0

    def replace_after_first_read(target: Path) -> bytes:
        nonlocal contract_reads
        payload = original_read_bytes(target)
        if target == path:
            contract_reads += 1
            if contract_reads == 1:
                path.write_bytes(replacement_payload)
        return payload

    monkeypatch.setattr(Path, "read_bytes", replace_after_first_read)

    app = mod.phase3_loopback_api_app_factory()

    assert contract_reads == 1
    assert app.state.phase3_loopback_contract["contract_sha256"] == (original_sha256)
    assert app.state.phase3_loopback_contract["org_id"] == "local"
    assert path.read_bytes() == replacement_payload


@pytest.mark.parametrize(
    "dsn",
    [
        (
            "postgresql://costflow_business:secret@db.example.com:5432/"
            "costflow_staging_phase3_candidate_cccccccccccccccc"
        ),
        ("postgresql://costflow_business:secret@127.0.0.1:5432/costflow_semantic_d69c"),
        (
            "postgresql://costflow_business:secret@127.0.0.1:5432/"
            "costflow_staging_phase3_candidate_dddddddddddddddd"
        ),
        (
            "postgresql://costflow_business:secret@127.0.0.1:5432/"
            "costflow_staging_phase3_candidate_cccccccccccccccc"
            "?host=db.example.com"
        ),
        (
            "postgresql://costflow_business:secret@127.0.0.1:5432//"
            "costflow_staging_phase3_candidate_cccccccccccccccc"
        ),
        (
            "postgresql://costflow_business:secret@127.0.0.1:5432/"
            "%2Fcostflow_staging_phase3_candidate_cccccccccccccccc"
        ),
        (
            "postgresql://costflow_business:secret@127.0.0.1:5432/"
            "costflow_staging_phase3_candidate_cccccccccccccccc"
            "?user=postgres"
        ),
        (
            "postgresql://postgres:secret@127.0.0.1:5432/"
            "costflow_staging_phase3_candidate_cccccccccccccccc"
        ),
        (
            "postgresql://costflow_business:secret@127.0.0.1/"
            "costflow_staging_phase3_candidate_cccccccccccccccc"
        ),
    ],
)
def test_phase3_loopback_api_factory_rejects_remote_or_nondisposable_dsn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dsn: str,
) -> None:
    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
        dsn=dsn,
    )
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )

    with pytest.raises(
        mod.DriverContractError,
        match="phase3_loopback_database_invalid",
    ):
        mod.phase3_loopback_api_app_factory()


@pytest.mark.parametrize(
    ("environment_update", "error"),
    [
        (
            {"TOKEN_A": ""},
            "phase3_loopback_token_missing",
        ),
        (
            {
                "TOKEN_A": "same-token",
                "TOKEN_B": "same-token",
            },
            "phase3_loopback_tokens_not_distinct",
        ),
        (
            {
                "ACCOUNT_A": "33333333-3333-4333-8333-333333333333",
                "ACCOUNT_B": "33333333-3333-4333-8333-333333333333",
            },
            "phase3_loopback_accounts_not_distinct",
        ),
        (
            {"ACCOUNT_A": "not-a-uuid"},
            "phase3_loopback_account_uuid_invalid",
        ),
    ],
)
def test_phase3_loopback_api_factory_rejects_missing_or_shared_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    environment_update: dict[str, str],
    error: str,
) -> None:
    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    for name, value in environment_update.items():
        if value:
            monkeypatch.setenv(name, value)
        else:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )

    with pytest.raises(mod.DriverContractError, match=error):
        mod.phase3_loopback_api_app_factory()


def test_phase3_loopback_api_factory_rejects_non_uuid_session_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["runtime"]["sessions"]["a"] = "not-a-uuid"
    path.write_text(json.dumps(raw), encoding="utf-8")
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )

    with pytest.raises(
        mod.DriverContractError,
        match="phase3_loopback_session_uuid_invalid",
    ):
        mod.phase3_loopback_api_app_factory()


def test_phase3_loopback_api_factory_rejects_shared_session_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["runtime"]["sessions"]["b"] = raw["runtime"]["sessions"]["a"]
    path.write_text(json.dumps(raw), encoding="utf-8")
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )

    with pytest.raises(
        mod.DriverContractError,
        match="ramp_focused_prepare_sessions_invalid",
    ):
        mod.phase3_loopback_api_app_factory()


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        (
            lambda raw: raw.update(schema="costflow.full_cloud_authority_terminal.v1"),
            "phase3_loopback_contract_invalid",
        ),
        (
            lambda raw: raw.update(formal_terminal=True),
            "ramp_focused_terminal_claim_forbidden",
        ),
        (
            lambda raw: raw.update(passed=True),
            "caller_result_field_forbidden",
        ),
    ],
)
def test_phase3_loopback_api_factory_rejects_wrong_or_ad_hoc_scenario(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutation,
    error: str,
) -> None:
    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    mutation(raw)
    path.write_text(json.dumps(raw), encoding="utf-8")
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )

    with pytest.raises(mod.DriverContractError, match=error):
        mod.phase3_loopback_api_app_factory()


@pytest.mark.parametrize(
    ("name", "value", "error"),
    [
        (
            "BUSINESS_API_ENVIRONMENT",
            "production",
            "phase3_production_environment_forbidden",
        ),
        (
            "SUPABASE_URL",
            "https://project.supabase.co",
            "phase3_supabase_target_forbidden",
        ),
        (
            "BUSINESS_API_ACTIVE_SESSION_ENFORCEMENT_ENABLED",
            "0",
            "phase3_postgres_session_checker_required",
        ),
        (
            "BUSINESS_READ_DB_PATH",
            "shared-business.sqlite",
            "phase3_shared_sqlite_forbidden",
        ),
    ],
)
def test_phase3_loopback_api_factory_rejects_unsafe_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str,
    error: str,
) -> None:
    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    monkeypatch.setenv(name, value)
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )

    with pytest.raises(mod.DriverContractError, match=error):
        mod.phase3_loopback_api_app_factory()


def test_phase3_loopback_api_factory_rejects_missing_session_checker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import business_api.app

    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )

    def create_without_session_checker(
        settings,
        *,
        auth_backend,
        repository,
        read_model_provider,
        import_lifecycle_store,
    ):
        del settings
        return SimpleNamespace(
            state=SimpleNamespace(
                auth_backend=auth_backend,
                async_postgres_pool=object(),
                repository=repository,
                read_model_provider=read_model_provider,
                session_checker=None,
                account_security=object(),
                change_event_store=object(),
                import_lifecycle_store=import_lifecycle_store,
                secure_import_service=object(),
            )
        )

    monkeypatch.setattr(
        business_api.app,
        "create_app",
        create_without_session_checker,
    )

    with pytest.raises(
        mod.DriverContractError,
        match="phase3_postgres_app_composition_invalid",
    ):
        mod.phase3_loopback_api_app_factory()


def test_phase3_loopback_api_factory_rejects_secure_import_org_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import business_api.app

    mod = _load_module()
    path = _ramp_focused_scenario(tmp_path)
    _configure_phase3_api_factory(
        mod=mod,
        monkeypatch=monkeypatch,
        contract_path=path,
    )
    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        lambda raw, *, expected_form_key: _accept_test_phase3_input(
            mod,
            raw,
            expected_form_key=expected_form_key,
        ),
    )
    original_create_app = business_api.app.create_app

    def create_with_wrong_secure_import_org(*args, **kwargs):
        app = original_create_app(*args, **kwargs)
        app.state.secure_import_service._org_id = "wrong-org"
        return app

    monkeypatch.setattr(
        business_api.app,
        "create_app",
        create_with_wrong_secure_import_org,
    )

    with pytest.raises(
        mod.DriverContractError,
        match="phase3_postgres_app_composition_invalid",
    ):
        mod.phase3_loopback_api_app_factory()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("snapshot_mode", ""),
        ("snapshot_mode", "incremental"),
        ("identity_version", ""),
        ("identity_version", "ramp.identity.v1"),
    ],
)
def test_contract_requires_complete_ramp_v2_fixture_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: str,
) -> None:
    mod = _load_module()
    path = _scenario(tmp_path)
    monkeypatch.setenv("TOKEN_A", "secret-a")
    monkeypatch.setenv("TOKEN_B", "secret-b")
    monkeypatch.setenv("ACCOUNT_A", "account-a")
    monkeypatch.setenv("ACCOUNT_B", "account-b")
    raw = json.loads(path.read_text(encoding="utf-8"))
    ramp = next(row for row in raw["imports"] if row["import_type"] == "source_ramp")
    ramp[field] = value
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(mod.DriverContractError, match="import_fixture_invalid:source_ramp"):
        mod.load_contract(path)


def test_import_adapter_rejects_hash_valid_but_semantically_invalid_fixture(tmp_path) -> None:
    mod = _load_module()
    fixture_path = tmp_path / "contract-ledger.csv"
    fixture_path.write_text("id,amount\n1,2\n", encoding="utf-8")
    fixture = mod.ImportFixture(
        "contract_ledger",
        fixture_path,
        hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
        "incremental",
    )

    with pytest.raises(
        mod.DriverContractError,
        match="import_fixture_content_invalid:contract_ledger",
    ):
        mod.validate_import_fixture(fixture)


def test_import_adapter_accepts_all_eleven_canonical_source_fixtures(tmp_path) -> None:
    mod = _load_module()
    raw = json.loads(_scenario(tmp_path).read_text(encoding="utf-8"))

    validated = []
    for row in raw["imports"]:
        fixture = mod.ImportFixture(
            row["import_type"],
            Path(row["file"]),
            row["sha256"],
            str(row.get("import_mode") or "incremental"),
            str(row.get("form_key") or ""),
        )
        mod.validate_import_fixture(fixture)
        validated.append(fixture.import_type)

    assert set(validated) == EXPECTED_IMPORT_TYPES


def test_each_shipping_import_identity_invokes_its_real_qt_entry() -> None:
    mod = _load_module()

    class FakeWindow:
        def __init__(self) -> None:
            self.calls: list[str] = []
            self._choose_ramp_form = lambda: "other_ramp"

        def _import_source_artifact_manual(self, source_key):
            form_key = self._choose_ramp_form() if source_key == "ramp" else "unset"
            self.calls.append(f"source:{source_key}:{form_key}")
            return True

        def _v2_import_contract_ledger(self):
            self.calls.append("business:contract_ledger")

        def _v2_import_project_areas(self):
            self.calls.append("business:project_area")

        def _v2_import_worker_roster(self):
            self.calls.append("business:worker_roster")

        def _v2_import_off_process_cost(self):
            self.calls.append("business:off_process_cost")

        def _v2_import_scope_file(self):
            self.calls.append("business:cost_code_dict")

        def _v2_import_project_budget(self):
            self.calls.append("business:project_budget")

        def _v2_master_view_kind(self):
            return "unset"

        def _v2_master_import_excel(self):
            self.calls.append(f"business:{self._v2_master_view_kind()}_master")

    expected = {
        "source_speed_lark": "source:speed_lark:unset",
        "source_payment_lark": "source:payment_lark:unset",
        "source_ramp": "source:ramp:other_ramp",
        "contract_ledger": "business:contract_ledger",
        "project_area": "business:project_area",
        "worker_roster": "business:worker_roster",
        "off_process_cost": "business:off_process_cost",
        "cost_code_dict": "business:cost_code_dict",
        "project_budget": "business:project_budget",
        "project_master": "business:project_master",
        "vendor_master": "business:vendor_master",
    }
    for import_type, expected_call in expected.items():
        window = FakeWindow()
        fixture = mod.ImportFixture(
            import_type,
            Path("unused"),
            "0" * 64,
            "snapshot" if import_type == "source_ramp" else "incremental",
            "other_ramp" if import_type == "source_ramp" else "",
        )

        mod.invoke_import_ui_entry(window, fixture)

        assert window.calls == [expected_call]


def test_phase3_source_import_timeout_contract_propagates_driver_timeout(
    monkeypatch,
) -> None:
    mod = _load_module()
    from costflow.services import business_api_source_imports

    observed: list[dict] = []
    sentinel = object()

    def build_client(*_args, **kwargs):
        observed.append(dict(kwargs))
        return sentinel

    monkeypatch.setattr(
        business_api_source_imports,
        "build_raw_file_import_client_from_cloud",
        build_client,
    )

    with mod._phase3_source_import_timeout_contract(120.0):
        defaulted = business_api_source_imports.build_raw_file_import_client_from_cloud(
            object(),
            object(),
            confirm_timeout_seconds=300.0,
        )
        explicit = business_api_source_imports.build_raw_file_import_client_from_cloud(
            object(),
            object(),
            timeout_seconds=45.0,
            confirm_timeout_seconds=300.0,
        )

    assert defaulted is sentinel
    assert explicit is sentinel
    assert observed == [
        {
            "timeout_seconds": 120.0,
            "confirm_timeout_seconds": 300.0,
        },
        {
            "timeout_seconds": 45.0,
            "confirm_timeout_seconds": 300.0,
        },
    ]


def test_project_master_driver_clicks_real_combined_import_dialog(qapp, monkeypatch, request) -> None:
    mod = _load_module()
    from PyQt6.QtCore import QEventLoop, QTimer
    from PyQt6.QtWidgets import QApplication, QMessageBox, QWidget

    from costflow.app.controllers.analysis import AnalysisMixin
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))
    set_language("en")

    class ProjectImportWindow(AnalysisMixin, QWidget):
        def __init__(self) -> None:
            super().__init__()
            self.imports = []

        def _v2_master_view_kind(self):
            return "project"

        def _v2_guard_import(self, *_args, **_kwargs):
            return True

        def _v2_upload_import_file_to_cloud(self, **kwargs):
            self.imports.append(dict(kwargs))

    window = ProjectImportWindow()
    window.show()
    qapp.processEvents()
    safety_cancelled = []

    def modal_exec(dialog) -> int:
        loop = QEventLoop(dialog)
        dialog.finished.connect(loop.quit)
        dialog.setModal(True)
        dialog.show()
        loop.exec()
        return int(dialog.result())

    monkeypatch.setattr(QMessageBox, "exec", modal_exec)

    def cancel_stuck_dialog() -> None:
        dialog = QApplication.activeModalWidget()
        if dialog is not None and dialog.objectName() == "project_info_import_choice_dialog":
            safety_cancelled.append(True)
            dialog.reject()

    QTimer.singleShot(250, cancel_stuck_dialog)
    fixture = mod.ImportFixture("project_master", Path("unused"), "0" * 64, "incremental")

    mod.invoke_import_ui_entry(window, fixture)
    qapp.processEvents()

    assert not safety_cancelled
    assert window.imports == [
        {
            "import_type": "project_master",
            "title": "Import Project Master",
        }
    ]


def test_cli_releases_qt_cycles_before_disposable_profile_cleanup(tmp_path, monkeypatch) -> None:
    mod = _load_module()
    events = []

    class DisposableProfile:
        def __enter__(self):
            events.append("profile_enter")
            return str(tmp_path / "profile")

        def __exit__(self, *_args):
            events.append("profile_exit")
            assert events[-2] == "resources_released"

    monkeypatch.setattr(mod, "load_contract", lambda _path: object())
    monkeypatch.setattr(
        mod,
        "_runtime_binding",
        lambda _path: {"commit": "a" * 40, "tree": "b" * 40},
    )
    monkeypatch.setattr(
        mod,
        "run_import",
        lambda _contract, _identity, _work_dir, diagnostic_output_path=None: (
            events.append("import_run") or {"ready": True}
        ),
    )
    monkeypatch.setattr(
        mod,
        "_release_ui_runtime_resources",
        lambda: events.append("resources_released"),
    )
    monkeypatch.setattr(mod.tempfile, "TemporaryDirectory", lambda **_kwargs: DisposableProfile())
    monkeypatch.setattr(mod, "_atomic_write", lambda _path, _payload: events.append("written"))

    assert (
        mod.main(
            [
                "--action",
                "import",
                "--identity",
                "project_master",
                "--scenario",
                str(tmp_path / "scenario.json"),
                "--output",
                str(tmp_path / "receipt.json"),
            ]
        )
        == 0
    )
    assert events == [
        "profile_enter",
        "import_run",
        "resources_released",
        "profile_exit",
        "written",
    ]


def test_cli_releases_qt_cycles_after_runner_failure_before_profile_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    events: list[str] = []

    class DisposableProfile:
        def __enter__(self):
            events.append("profile_enter")
            return str(tmp_path / "profile")

        def __exit__(self, *_args):
            events.append("profile_exit")
            assert events[-2] == "resources_released"

    monkeypatch.setattr(
        mod,
        "load_ramp_focused_scenario",
        lambda _path: object(),
    )

    def fail_runner(*_args, **_kwargs):
        events.append("focused_run")
        raise mod.RuntimeEvidenceError("focused_probe_failed")

    monkeypatch.setattr(mod, "run_ramp_focused", fail_runner)
    monkeypatch.setattr(
        mod,
        "_release_ui_runtime_resources",
        lambda: events.append("resources_released"),
    )
    monkeypatch.setattr(
        mod.tempfile,
        "TemporaryDirectory",
        lambda **_kwargs: DisposableProfile(),
    )
    output = tmp_path / "focused-red.json"
    real_atomic_write = mod._atomic_write

    def write_before_cleanup(path, payload):
        events.append("written")
        real_atomic_write(path, payload)

    monkeypatch.setattr(mod, "_atomic_write", write_before_cleanup)

    assert (
        mod.main(
            [
                "--action",
                "ramp-focused-observe",
                "--identity",
                "source_ramp",
                "--scenario",
                str(tmp_path / "scenario.json"),
                "--output",
                str(output),
            ]
        )
        == 2
    )
    assert events == [
        "profile_enter",
        "focused_run",
        "written",
        "resources_released",
        "profile_exit",
    ]
    assert json.loads(output.read_text(encoding="utf-8"))["error_code"] == ("focused_probe_failed")


def test_contract_rejects_caller_results_and_incomplete_probe_matrix(tmp_path, monkeypatch) -> None:
    mod = _load_module()
    path = _scenario(tmp_path)
    monkeypatch.setenv("TOKEN_A", "secret-a")
    monkeypatch.setenv("TOKEN_B", "secret-b")
    monkeypatch.setenv("ACCOUNT_A", "account-a")
    monkeypatch.setenv("ACCOUNT_B", "account-b")
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["ui_runtime"]["sse_probe_mutations"] = raw["ui_runtime"]["sse_probe_mutations"][:3]
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(mod.DriverContractError, match="sse_probe_matrix_incomplete"):
        mod.load_contract(path)

    raw["ui_runtime"]["sse_probe_mutations"].append(
        {
            "operation": "upsert",
            "entity_type": "ai_cost_analysis",
            "entity_id": "probe-3-{run_id}",
            "expected_revision": "0",
            "payload": {"project_id": "project-1"},
            "idempotency_key": "probe-3-{run_id}",
            "client_mutation_id": "probe-3-{run_id}",
            "passed": True,
        }
    )
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(mod.DriverContractError, match="caller_result_field_forbidden"):
        mod.load_contract(path)


def test_local_compute_probe_registry_covers_every_required_category() -> None:
    mod = _load_module()
    contract = mod.local_compute_probe_contract()

    assert contract["schema"] == "costflow.local_compute_probe_contract.v1"
    assert contract["declared_categories"] == sorted(
        [
            "recognition",
            "splitting",
            "contract_attribution",
            "financial_projection",
        ]
    )
    assert contract["declared_categories"] == sorted(contract["required_categories"])
    assert len(contract["expected_ids"]) == len(set(contract["expected_ids"]))
    assert len(contract["registry"]) >= 4


def test_local_compute_instrumentation_reports_calls_and_uncovered_entries(
    monkeypatch,
) -> None:
    mod = _load_module()

    class Probe:
        def run(self):
            return "done"

    original_import = mod.importlib.import_module

    def import_module(name):
        if name == "test.compute_probe":
            return SimpleNamespace(Probe=Probe)
        return original_import(name)

    monkeypatch.setattr(mod.importlib, "import_module", import_module)
    registry = (
        mod.LocalComputeProbeSpec(
            "recognition.test",
            "recognition",
            "test.compute_probe",
            "Probe.run",
        ),
        mod.LocalComputeProbeSpec(
            "splitting.missing",
            "splitting",
            "test.compute_probe",
            "Probe.missing",
        ),
    )

    with mod.AuthorityInstrumentation(registry=registry) as instrumentation:
        assert Probe().run() == "done"
        receipt = instrumentation.local_compute_probe_receipt()

    assert receipt["instrumented_ids"] == ["recognition.test"]
    assert receipt["uncovered_ids"] == ["splitting.missing"]
    assert receipt["call_counts"] == {
        "recognition.test": 1,
        "splitting.missing": 0,
    }
    assert receipt["category_call_counts"]["recognition"] == 1
    assert instrumentation.local_compute_calls == 1


def test_shipping_local_compute_registry_is_fully_instrumentable() -> None:
    mod = _load_module()

    with mod.AuthorityInstrumentation() as instrumentation:
        receipt = instrumentation.local_compute_probe_receipt()

    assert receipt["instrumented_ids"] == receipt["expected_ids"]
    assert receipt["uncovered_ids"] == []
    assert receipt["covered_categories"] == sorted(receipt["required_categories"])


def test_each_import_run_is_wrapped_by_authority_instrumentation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    observed = {}

    def run(
        contract,
        import_type,
        work_dir,
        *,
        instrumentation,
        diagnostic_output_path=None,
    ):
        assert diagnostic_output_path is None
        receipt = instrumentation.local_compute_probe_receipt()
        observed.update(
            {
                "contract": contract,
                "import_type": import_type,
                "work_dir": work_dir,
                "receipt": receipt,
            }
        )
        return {"ready": True}

    monkeypatch.setattr(mod, "_run_import", run)
    fixture = mod.ImportFixture(
        "source_ramp",
        tmp_path / "unused.csv",
        "0" * 64,
        "snapshot",
        "other_ramp",
    )
    contract = SimpleNamespace(imports={"source_ramp": fixture})
    monkeypatch.setattr(mod, "validate_import_fixture", lambda _fixture: None)

    assert mod.run_import(contract, "source_ramp", tmp_path) == {"ready": True}
    assert observed["contract"] is contract
    assert observed["import_type"] == "source_ramp"
    assert observed["work_dir"] == tmp_path
    assert observed["receipt"]["instrumented_ids"] == observed["receipt"]["expected_ids"]
    assert observed["receipt"]["uncovered_ids"] == []


def test_import_receipt_requires_actual_three_event_lifecycle() -> None:
    mod = _load_module()
    preview = {
        "run_id": "run-1",
        "operation_id": "op-1",
        "source_key": "speed_lark",
    }
    confirmed = {
        "source_batch_id": "batch-1",
        "source_key": "speed_lark",
        "revision": 7,
        "operation_id": "op-1",
    }

    receipt = mod.build_import_receipt(
        "source_speed_lark",
        [
            {"event": "preview_ready", "payload": preview},
            {"event": "confirm_submitted", "run_id": "run-1"},
            {"event": "confirmed", "payload": confirmed},
        ],
    )

    assert receipt["schema"] == "costflow.authority_ui_driver_receipt.v1"
    assert [row["event"] for row in receipt["events"]] == [
        "preview_ready",
        "confirm_submitted",
        "confirmed",
    ]
    assert receipt["run_id"] == "run-1"
    assert receipt["source_batch_id"] == "batch-1"
    assert receipt["revision"] == 7

    with pytest.raises(mod.RuntimeEvidenceError, match="import_ui_lifecycle_incomplete"):
        mod.build_import_receipt(
            "source_speed_lark",
            [
                {"event": "preview_ready", "payload": preview},
                {"event": "confirmed", "payload": confirmed},
            ],
        )


def _phase3_projection_job_rows(batch_id: str = "batch-ramp") -> list[dict]:
    job_types = (
        "fingerprint_source_rows",
        "rebuild_split_rows",
        "rebuild_vendor_resolution",
        "recalculate_supplier_rollups",
        "recalculate_project_rollups",
    )
    return [
        {
            "job_id": f"job-{index}",
            "audit_id": f"audit-{index}",
            "operation_id": f"operation-{index}",
            "diagnostics_id": f"diagnostics-{index}",
            "job_type": job_type,
            "status": "queued",
            "source_key": "ramp",
            "source_batch_id": batch_id,
            "cache_scopes": ["source", "project", "global"],
            "project_ids": [],
        }
        for index, job_type in enumerate(job_types, start=1)
    ]


def test_phase3_projection_job_set_is_code_owned_and_batch_bound() -> None:
    mod = _load_module()
    jobs = list(reversed(_phase3_projection_job_rows()))
    for job in jobs:
        job.pop("audit_id")
        job.pop("operation_id")
        job.pop("diagnostics_id")
    confirm = {
        "source_batch_id": "batch-ramp",
        "ramp_reconciliation": {"source_batch_id": "batch-ramp"},
        "queued_jobs": jobs,
    }

    batch_id, validated = mod._phase3_projection_jobs(confirm)

    assert batch_id == "batch-ramp"
    assert [row["job_type"] for row in validated] == list(mod._PHASE3_RAMP_PROJECTION_JOB_TYPES)

    changed = copy.deepcopy(confirm)
    changed["queued_jobs"][0]["project_ids"] = ["caller-project"]
    with pytest.raises(
        mod.RuntimeEvidenceError,
        match="ramp_projection_job_set_invalid",
    ):
        mod._phase3_projection_jobs(changed)


def test_phase3_persisted_projection_replay_coalesces_historical_sse() -> None:
    mod = _load_module()
    observer = object.__new__(mod.Phase3ProjectionObserver)
    observer._expected_projection_job_ids = frozenset({"job-a", "job-b"})
    observer.projection_events = []

    def event(sequence: int, *, event_kind: str, job_id: str):
        return SimpleNamespace(
            sequence=sequence,
            event_id=f"event-{sequence}",
            scope_key="__org__",
            event_type="business-change",
            revision=str(sequence),
            content_hash=f"{sequence:064x}",
            audit_id=f"audit-{sequence}",
            operation_id=f"operation-{sequence}",
            diagnostics_id=f"diagnostics-{sequence}",
            client_mutation_id="",
            operation=event_kind,
            entity_type="compute_job",
            entity_id=job_id,
            field_key="projection",
            revision_scope="collection",
            actor_id="system",
            actor_display_name="system",
            is_deleted=False,
            payload={"event_kind": event_kind, "job_id": job_id},
        )

    assert (
        observer._capture_projection_replay_event(event(1, event_kind="unrelated", job_id="old"))
        is False
    )
    assert observer.projection_events == []
    assert (
        observer._capture_projection_replay_event(
            event(
                231,
                event_kind="projection_job_completed",
                job_id="job-a",
            )
        )
        is False
    )
    assert (
        observer._capture_projection_replay_event(
            event(
                232,
                event_kind="projection_job_completed",
                job_id="job-b",
            )
        )
        is True
    )
    assert [row["payload"]["job_id"] for row in observer.projection_events] == [
        "job-a",
        "job-b",
    ]


def test_phase3_projection_observer_traces_loaded_before_grid_apply() -> None:
    from PyQt6.QtCore import QObject

    mod = _load_module()
    window = SimpleNamespace()

    class Grid(QObject):
        def apply_authoritative_rows(self, *args, **kwargs) -> None:
            return None

        def viewport(self):
            return None

    grid = Grid()
    window._v2_dyn_grid = grid
    window._v2_request_authoritative_view = lambda mode=None: True
    window._v2_on_cloud_scope_changed = lambda generation, scope, event: None
    window._v2_on_cloud_change_listener_failed = lambda generation, scope, error: None

    def loaded(generation, scope, snapshot) -> None:
        grid.apply_authoritative_rows(rows=[], mode=None)
        window._v2_cloud_snapshot = snapshot

    window._v2_on_authoritative_view_loaded = loaded
    observer = mod.Phase3ProjectionObserver(SimpleNamespace(window=window))
    snapshot = SimpleNamespace(revision="flow:17")
    observer.begin()
    try:
        window._v2_on_authoritative_view_loaded(1, object(), snapshot)
        stages = [row["stage"] for row in observer.receipt()["publication_trace"]]
        assert stages[:2] == ["loaded", "grid_apply"]
        assert observer.receipt()["loaded_count"] == 1
    finally:
        observer.close()


def test_phase3_persisted_replay_cursor_uses_target_event_boundary() -> None:
    mod = _load_module()
    scope = SimpleNamespace(project_id="__org__", view_key="cost_summary")
    calls = []

    class Adapter:
        def stream_scope_changes(
            self,
            requested_scope,
            *,
            last_event_id,
            stop_event,
        ):
            calls.append((requested_scope, last_event_id, stop_event))
            yield SimpleNamespace(
                sequence=1,
                payload={"event_kind": "unrelated", "job_id": "old"},
            )
            yield SimpleNamespace(
                sequence=231,
                payload={
                    "event_kind": "projection_job_completed",
                    "job_id": "job-a",
                },
            )
            yield SimpleNamespace(
                sequence=232,
                payload={
                    "event_kind": "projection_job_completed",
                    "job_id": "job-b",
                },
            )

    runtime = SimpleNamespace(_adapter=Adapter())
    desktop = SimpleNamespace(
        window=SimpleNamespace(
            _v2_cloud_runtime_instance=lambda: runtime,
            _v2_cloud_snapshot=SimpleNamespace(scope=scope),
        )
    )

    cursor = mod._phase3_persisted_replay_cursor(
        observer_desktop=desktop,
        scope=scope,
        expected_job_ids=("job-a", "job-b"),
    )

    assert cursor == 230
    assert calls[0][0] is scope
    assert calls[0][1] == 0
    assert calls[0][2].is_set()


def test_phase3_projection_delivery_reads_jobs_sse_and_final_qt_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    jobs = _phase3_projection_job_rows()
    output_by_job = {row["job_id"]: 10 + index for index, row in enumerate(jobs, start=1)}
    events = []
    for index, row in enumerate(jobs, start=6):
        output_revision = output_by_job[row["job_id"]]
        payload = projection_completion_payload(
            row,
            output_revision=output_revision,
        )
        scope_key = "__org__"
        events.append(
            {
                "sequence": index,
                "event_id": projection_completion_event_id(
                    job_id=row["job_id"],
                    output_revision=output_revision,
                    scope_key=scope_key,
                ),
                "scope_key": scope_key,
                "event_type": "business-change",
                "revision": str(output_revision),
                "content_hash": canonical_content_hash(payload),
                "audit_id": f"job:{row['job_id']}:{scope_key}",
                "operation_id": row["operation_id"],
                "diagnostics_id": row["diagnostics_id"],
                "client_mutation_id": "",
                "operation": "projection_job_completed",
                "entity_type": "compute_job",
                "entity_id": row["job_id"],
                "field_key": row["job_type"],
                "revision_scope": "collection",
                "actor_id": "system",
                "actor_display_name": "system",
                "is_deleted": False,
                "payload": payload,
            }
        )
    run_items = [
        {
            "job_id": row["job_id"],
            "job_type": row["job_type"],
            "status": "succeeded",
            "output_revision": output_by_job[row["job_id"]],
        }
        for row in jobs
    ]
    readbacks = {
        row["job_id"]: {
            **row,
            "status": "succeeded",
            "output_revision": output_by_job[row["job_id"]],
        }
        for row in jobs
    }

    class Client:
        def list_jobs(self, **kwargs):
            assert kwargs["limit"] in {50, 200}
            return {"items": jobs}

        def run_jobs_once(self, *, max_jobs, target_job_ids):
            assert max_jobs == 5
            assert tuple(target_job_ids) == tuple(row["job_id"] for row in jobs)
            return {
                "attempted": 5,
                "completed": 5,
                "failed": 0,
                "items": run_items,
            }

        def read_job(self, job_id):
            return readbacks[job_id]

    monkeypatch.setattr(
        mod,
        "_business_client_for_desktop",
        lambda _desktop: Client(),
    )
    baseline = SimpleNamespace(
        scope=SimpleNamespace(
            project_id="__org__",
            view_key="cost_summary",
        ),
        revision="cost_summary:4",
        content_hash="1" * 64,
        event_sequence=5,
        rows=(),
    )
    final = SimpleNamespace(
        scope=SimpleNamespace(
            project_id="__org__",
            view_key="cost_summary",
        ),
        revision="cost_summary:15",
        content_hash="2" * 64,
        event_sequence=10,
        rows=({"row_id": "one"},),
    )
    publication = {
        "ui_thread_only": True,
        "scope_changed_count": 5,
        "request_count": 5,
        "loaded_count": 1,
        "grid_apply_count": 1,
        "paint_count": 1,
        "listener_failure_count": 0,
        "errors": [],
        "loaded_revisions": ["cost_summary:15"],
        "grid_apply_revisions": ["cost_summary:15"],
        "paint_revisions": ["cost_summary:15"],
        "publication_trace": [
            {
                "ordinal": 1,
                "stage": "grid_apply",
                "revision": "cost_summary:15",
            },
            {
                "ordinal": 2,
                "stage": "loaded",
                "revision": "cost_summary:15",
            },
            {
                "ordinal": 3,
                "stage": "paint",
                "revision": "cost_summary:15",
            },
        ],
    }
    observer = SimpleNamespace(
        projection_events=events,
        loaded_count=1,
        grid_apply_count=1,
        paint_count=1,
        receipt=lambda: publication,
    )
    full_org_loads: list[tuple[str, dict[str, object]]] = []
    observer_window = SimpleNamespace(
        _v2_cloud_snapshot=final,
        _v2_cloud_selected_project_ids=("project-1",),
    )
    observer_desktop = SimpleNamespace(
        app=SimpleNamespace(processEvents=lambda: None),
        contract=SimpleNamespace(
            timeout_seconds=0.01,
            project_id="project-1",
        ),
        window=observer_window,
        load_view=lambda view_key, **kwargs: full_org_loads.append((view_key, kwargs)) or final,
    )

    delivery = mod._run_phase3_projection_delivery(
        host=object(),
        observer_desktop=observer_desktop,
        observer=observer,
        baseline_snapshot=baseline,
        confirm_result={
            "source_batch_id": "batch-ramp",
            "ramp_reconciliation": {"source_batch_id": "batch-ramp"},
            "queued_jobs": [
                {
                    key: value
                    for key, value in row.items()
                    if key
                    not in {
                        "audit_id",
                        "operation_id",
                        "diagnostics_id",
                    }
                }
                for row in jobs
            ],
        },
    )

    assert delivery["baseline"]["revision"] == "cost_summary:4"
    assert delivery["final"]["revision"] == "cost_summary:15"
    assert {row["payload"]["job_id"] for row in delivery["sse"]["events"]} == {
        row["job_id"] for row in jobs
    }
    assert delivery["publication"] == publication
    assert delivery["derived_target"] == {
        "view_key": "cost_summary",
        "event_scope": "__org__",
        "observer_scope_key": "__org__",
        "target_basis": "queued_jobs_global_scope",
    }
    assert full_org_loads == [("cost_summary", {"wait_timeout_seconds": 120.0})]
    assert observer_window._v2_cloud_selected_project_ids == ()

    class SucceededClient:
        def list_jobs(self, **kwargs):
            assert kwargs["limit"] == 50
            return {"items": [{**row, "status": "succeeded"} for row in jobs]}

        def run_jobs_once(self, **_kwargs):
            raise AssertionError("persisted recovery must not rerun succeeded jobs")

        def read_job(self, job_id):
            return readbacks[job_id]

    monkeypatch.setattr(
        mod,
        "_business_client_for_desktop",
        lambda _desktop: SucceededClient(),
    )
    recovery_window = SimpleNamespace(
        _v2_cloud_snapshot=final,
        _v2_cloud_selected_project_ids=("project-1",),
    )
    recovery_observer = SimpleNamespace(
        projection_events=events,
        loaded_count=1,
        grid_apply_count=1,
        paint_count=1,
        receipt=lambda: publication,
    )
    recovery_desktop = SimpleNamespace(
        app=SimpleNamespace(processEvents=lambda: None),
        contract=SimpleNamespace(timeout_seconds=0.01, project_id="project-1"),
        window=recovery_window,
        load_view=lambda _view_key, **_kwargs: final,
    )
    replay_calls: list[dict[str, object]] = []

    def start_replay(**kwargs):
        replay_calls.append(kwargs)
        return 5

    monkeypatch.setattr(
        mod,
        "_start_phase3_persisted_sse_replay",
        start_replay,
    )

    recovery = mod._run_phase3_projection_delivery(
        host=object(),
        observer_desktop=recovery_desktop,
        observer=recovery_observer,
        baseline_snapshot=baseline,
        confirm_result={
            "source_batch_id": "batch-ramp",
            "ramp_reconciliation": {"source_batch_id": "batch-ramp"},
            "queued_jobs": [
                {
                    key: value
                    for key, value in row.items()
                    if key not in {"audit_id", "operation_id", "diagnostics_id"}
                }
                for row in jobs
            ],
        },
        continuation_receipt={
            "no_second_upload": True,
            "continuation_payload_sha256": "a" * 64,
        },
    )

    assert recovery["execution_mode"] == "persisted_recovery"
    assert recovery["run_once"]["attempted"] == 0
    assert recovery["run_once"]["skipped_succeeded_job_ids"] == sorted(
        row["job_id"] for row in jobs
    )
    assert replay_calls[0]["historical_job_ids"] == tuple(sorted(row["job_id"] for row in jobs))
    assert replay_calls[0]["expected_job_ids"] == tuple(sorted(row["job_id"] for row in jobs))

    timeout_observer = SimpleNamespace(
        projection_events=events[:-1],
        loaded_count=0,
        grid_apply_count=0,
        paint_count=0,
    )
    timeout_window = SimpleNamespace(
        _v2_cloud_snapshot=SimpleNamespace(revision="cost_summary:14"),
    )
    timeout_desktop = SimpleNamespace(
        app=SimpleNamespace(processEvents=lambda: None),
        contract=SimpleNamespace(timeout_seconds=0.01, project_id="project-1"),
        window=timeout_window,
    )
    monotonic_values = iter((0.0, 121.0))
    monkeypatch.setattr(mod.time, "monotonic", lambda: next(monotonic_values))
    with pytest.raises(
        mod.RuntimeEvidenceError,
        match="ramp_projection_qt_delivery_timeout",
    ) as timeout:
        mod._run_phase3_projection_delivery(
            host=object(),
            observer_desktop=timeout_desktop,
            observer=timeout_observer,
            baseline_snapshot=baseline,
            confirm_result={
                "source_batch_id": "batch-ramp",
                "ramp_reconciliation": {"source_batch_id": "batch-ramp"},
                "queued_jobs": [
                    {
                        key: value
                        for key, value in row.items()
                        if key not in {"audit_id", "operation_id", "diagnostics_id"}
                    }
                    for row in jobs
                ],
            },
            continuation_receipt={
                "no_second_upload": True,
                "continuation_payload_sha256": "a" * 64,
            },
        )
    assert timeout.value.diagnostic["expected"] == {
        "observed_projection_job_ids": sorted(row["job_id"] for row in jobs),
        "candidate_revision": "cost_summary:15",
        "loaded_count_minimum": 1,
        "grid_apply_count_minimum": 1,
        "paint_count_minimum": 1,
    }
    assert timeout.value.diagnostic["actual"] == {
        "observed_projection_job_ids": [row["payload"]["job_id"] for row in events[:-1]],
        "candidate_revision": "cost_summary:14",
        "loaded_count": 0,
        "grid_apply_count": 0,
        "paint_count": 0,
    }

    superseded_baseline = SimpleNamespace(
        scope=baseline.scope,
        revision="cost_summary:16",
        content_hash="3" * 64,
        event_sequence=16,
        rows=(),
    )
    with pytest.raises(
        mod.RuntimeEvidenceError,
        match="ramp_projection_recovery_revision_superseded",
    ):
        mod._run_phase3_projection_delivery(
            host=object(),
            observer_desktop=recovery_desktop,
            observer=recovery_observer,
            baseline_snapshot=superseded_baseline,
            confirm_result={
                "source_batch_id": "batch-ramp",
                "ramp_reconciliation": {"source_batch_id": "batch-ramp"},
                "queued_jobs": [
                    {
                        key: value
                        for key, value in row.items()
                        if key
                        not in {
                            "audit_id",
                            "operation_id",
                            "diagnostics_id",
                        }
                    }
                    for row in jobs
                ],
            },
            continuation_receipt={
                "no_second_upload": True,
                "continuation_payload_sha256": "a" * 64,
            },
        )


def test_live_desktop_load_view_only_retains_listener_when_requested() -> None:
    mod = _load_module()
    cancelled: list[bool] = []
    target_scope = "scope:cost_summary"
    snapshot = SimpleNamespace(scope=target_scope)
    desktop = SimpleNamespace(
        window=SimpleNamespace(
            _v2_view_mode=None,
            _v2_cloud_snapshot=snapshot,
            _v2_cloud_snapshot_worker=None,
            _v2_cloud_scope_for_mode=lambda _mode: target_scope,
            _v2_request_authoritative_view=lambda _mode: True,
            _v2_cancel_cloud_change_listener=lambda: cancelled.append(True),
        ),
        app=SimpleNamespace(processEvents=lambda: None),
        contract=SimpleNamespace(timeout_seconds=0.01),
    )

    assert mod.LiveDesktop.load_view(desktop, "cost_summary") is snapshot
    assert cancelled == [True]
    assert (
        mod.LiveDesktop.load_view(
            desktop,
            "cost_summary",
            keep_change_listener=True,
        )
        is snapshot
    )
    assert cancelled == [True]


def test_live_desktop_load_view_quiesces_prior_snapshot_worker() -> None:
    mod = _load_module()
    order = []
    target_scope = "scope:cost_summary"
    snapshot = SimpleNamespace(scope=target_scope)

    class Worker:
        def isRunning(self):
            return True

        def cancel(self):
            order.append("cancel")

        def wait(self, timeout_ms):
            order.append(("wait", timeout_ms))
            return True

    window = SimpleNamespace(
        _v2_view_mode=None,
        _v2_cloud_snapshot=None,
        _v2_cloud_snapshot_worker=Worker(),
        _v2_cloud_scope_for_mode=lambda _mode: target_scope,
        _v2_cloud_publication_error="",
        _v2_cloud_fail_closed_reason="",
        _v2_cancel_cloud_change_listener=lambda: None,
    )

    def request(_mode):
        assert order == ["cancel", ("wait", 10)]
        window._v2_cloud_snapshot = snapshot
        return True

    window._v2_request_authoritative_view = request
    desktop = SimpleNamespace(
        window=window,
        app=SimpleNamespace(processEvents=lambda *_args: None),
        contract=SimpleNamespace(timeout_seconds=0.1),
    )

    assert mod.LiveDesktop.load_view(desktop, "cost_summary") is snapshot


def test_live_desktop_reuses_scoped_startup_snapshot_without_second_request() -> None:
    mod = _load_module()
    from costflow.views.grid_columns import ViewMode

    requests: list[object] = []
    cancelled: list[bool] = []
    target_scope = "scope:cost_summary"
    snapshot = SimpleNamespace(scope=target_scope)

    class Worker:
        running = True

        def isRunning(self) -> bool:
            return self.running

        def cancel(self) -> None:
            self.running = False

        def wait(self, _timeout_ms: int) -> bool:
            return not self.running

    window = SimpleNamespace(
        _v2_view_mode=ViewMode.COST_SUMMARY,
        _v2_cloud_snapshot=None,
        _v2_cloud_snapshot_worker=Worker(),
        _v2_cloud_loading_scope=target_scope,
        _v2_cloud_scope_for_mode=lambda _mode: target_scope,
        _v2_cloud_publication_error="",
        _v2_cloud_fail_closed_reason="",
        _v2_request_authoritative_view=lambda mode: requests.append(mode),
        _v2_cancel_cloud_change_listener=lambda: cancelled.append(True),
    )
    calls = 0

    def process_events(*_args) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            window._v2_cloud_snapshot = snapshot

    desktop = SimpleNamespace(
        window=window,
        app=SimpleNamespace(processEvents=process_events),
        contract=SimpleNamespace(timeout_seconds=0.2),
    )

    assert (
        mod.LiveDesktop.load_view(
            desktop,
            "cost_summary",
            keep_change_listener=True,
            reuse_inflight=True,
        )
        is snapshot
    )
    assert requests == []
    assert cancelled == []


def test_live_desktop_starts_one_scoped_request_when_no_startup_snapshot_exists() -> None:
    mod = _load_module()

    requests: list[object] = []
    target_scope = "scope:cost_summary"
    snapshot = SimpleNamespace(scope=target_scope)
    window = SimpleNamespace(
        _v2_view_mode=None,
        _v2_cloud_snapshot=None,
        _v2_cloud_snapshot_worker=None,
        _v2_cloud_scope_for_mode=lambda _mode: target_scope,
        _v2_cloud_publication_error="",
        _v2_cloud_fail_closed_reason="",
        _v2_cancel_cloud_change_listener=lambda: None,
    )

    def request(mode) -> bool:
        requests.append(mode)
        window._v2_cloud_snapshot = snapshot
        return True

    window._v2_request_authoritative_view = request
    desktop = SimpleNamespace(
        window=window,
        app=SimpleNamespace(processEvents=lambda: None),
        contract=SimpleNamespace(timeout_seconds=0.2),
    )

    assert (
        mod.LiveDesktop.load_view(
            desktop,
            "cost_summary",
            keep_change_listener=True,
            reuse_inflight=True,
        )
        is snapshot
    )
    assert len(requests) == 1


def test_live_desktop_load_view_preserves_safe_publication_failure_code() -> None:
    mod = _load_module()
    target_scope = "scope:cost_summary"
    window = SimpleNamespace(
        _v2_view_mode=None,
        _v2_cloud_snapshot=None,
        _v2_cloud_snapshot_worker=SimpleNamespace(isRunning=lambda: False),
        _v2_cloud_scope_for_mode=lambda _mode: target_scope,
        _v2_cloud_publication_error=(
            "Cloud data unavailable; local fallback disabled: "
            "financial contract scope mismatch [diagnostics_id=opaque]"
        ),
        _v2_cloud_fail_closed_reason="",
        _v2_request_authoritative_view=lambda _mode: True,
        _v2_cancel_cloud_change_listener=lambda: None,
    )
    desktop = SimpleNamespace(
        window=window,
        app=SimpleNamespace(processEvents=lambda: None),
        contract=SimpleNamespace(timeout_seconds=0.1),
    )

    with pytest.raises(
        mod.RuntimeEvidenceError,
        match=(
            "authority_view_publication_rejected:cost_summary:financial_contract_scope_mismatch"
        ),
    ):
        mod.LiveDesktop.load_view(desktop, "cost_summary")


def test_live_desktop_load_view_drains_queued_loaded_signal_after_worker_stops() -> None:
    mod = _load_module()
    target_scope = "scope:cost_summary"
    snapshot = SimpleNamespace(scope=target_scope)
    window = SimpleNamespace(
        _v2_view_mode=None,
        _v2_cloud_snapshot=None,
        _v2_cloud_snapshot_worker=SimpleNamespace(isRunning=lambda: False),
        _v2_cloud_scope_for_mode=lambda _mode: target_scope,
        _v2_cloud_publication_error="",
        _v2_cloud_fail_closed_reason="",
        _v2_request_authoritative_view=lambda _mode: True,
        _v2_cancel_cloud_change_listener=lambda: None,
    )
    calls = 0

    def process_events() -> None:
        nonlocal calls
        calls += 1
        if calls == 3:
            window._v2_cloud_snapshot = snapshot

    desktop = SimpleNamespace(
        window=window,
        app=SimpleNamespace(processEvents=process_events),
        contract=SimpleNamespace(timeout_seconds=0.2),
    )

    assert mod.LiveDesktop.load_view(desktop, "cost_summary") is snapshot
    assert calls >= 3


def test_live_desktop_close_stops_transport_before_snapshot_worker_join() -> None:
    mod = _load_module()
    order: list[object] = []

    class Worker:
        def __init__(self, label: str) -> None:
            self.label = label
            self.running = True

        def isRunning(self) -> bool:
            return self.running

        def cancel(self) -> None:
            order.append(f"{self.label}.cancel")

        def wait(self, timeout_ms: int) -> bool:
            order.append((f"{self.label}.wait", timeout_ms))
            self.running = False
            return "http.close" in order

    snapshot_worker = Worker("snapshot")
    retained_worker = Worker("retained")
    state = {"visible": True, "close_calls": 0}
    window = SimpleNamespace(
        _v2_cloud_change_worker=None,
        _v2_cloud_snapshot_worker=snapshot_worker,
        _v2_cloud_workers=(retained_worker,),
        _v2_close_pending_workers=(retained_worker,),
        _v2_close_retry_scheduled=False,
        _v2_cloud_runtime=object(),
        _v2_cancel_cloud_change_listener=lambda: order.append("listener.cancel"),
        isVisible=lambda: state["visible"],
        deleteLater=lambda: order.append("window.deleteLater"),
    )

    def close() -> bool:
        state["close_calls"] += 1
        order.append("window.close")
        window._v2_close_retry_scheduled = True
        window._v2_close_pending_workers = (retained_worker,)
        return False

    def process_events(*_args: object) -> None:
        order.append("events")
        if window._v2_close_retry_scheduled and not retained_worker.isRunning():
            window._v2_close_pending_workers = ()
            window._v2_close_retry_scheduled = False
            state["visible"] = False
            order.append("window.retry.close")

    window.close = close
    desktop = SimpleNamespace(
        window=window,
        http=SimpleNamespace(close=lambda: order.append("http.close")),
        app=SimpleNamespace(processEvents=process_events),
        contract=SimpleNamespace(timeout_seconds=0.1),
        sqlite_probe=SimpleNamespace(detach=lambda: order.append("probe.detach")),
        db=SimpleNamespace(close=lambda: order.append("db.close")),
    )

    mod.LiveDesktop.close(desktop)

    assert order[:5] == [
        "listener.cancel",
        "http.close",
        "snapshot.cancel",
        "events",
        ("snapshot.wait", 10),
    ]
    assert order.count("http.close") == 1
    assert order.count("snapshot.cancel") == 1
    assert order.count("retained.cancel") == 1
    assert state["close_calls"] == 1
    assert "window.retry.close" in order
    assert order.index("window.retry.close") < order.index("probe.detach")
    assert order[-2:] == ["window.deleteLater", "events"]
    assert window._v2_cloud_runtime is None


def test_live_desktop_binds_real_account_to_window_session() -> None:
    mod = _load_module()
    from costflow.services.session import SessionContext

    session = SessionContext()
    account = mod.AccountSpec(
        "windows_sandbox",
        "opaque-token",
        "session-id",
        "account-id",
    )

    mod._bind_live_desktop_session(
        SimpleNamespace(session=session),
        account,
    )

    assert session.user_id == "account-id"
    assert session.username == "windows_sandbox"
    assert session.display_name == "windows_sandbox"
    assert session.roles == ()
    assert session.is_offline is False


def test_phase3_live_desktop_http_client_ignores_machine_proxy_environment() -> None:
    mod = _load_module()
    source = inspect.getsource(mod.LiveDesktop.__init__)

    assert "trust_env=False" in source


def test_phase3_cloud_facade_supports_mainwindow_presence_lifecycle() -> None:
    mod = _load_module()
    account = mod.AccountSpec(
        "windows_sandbox",
        "opaque-token",
        "session-id",
        "account-id",
    )
    facade = mod._CloudFacade(account)

    assert facade.is_configured is True
    assert facade.is_logged_in is True
    assert facade.session_heartbeat() == {
        "active": True,
        "session_id": "session-id",
        "others_online": 0,
        "other_devices": [],
    }

    facade.session_end()

    assert facade.is_logged_in is False
    assert facade.session_heartbeat()["active"] is False


def test_live_desktop_write_guard_probe_does_not_read_business_data(
    tmp_path: Path,
) -> None:
    mod = _load_module()
    from costflow.db import Database

    database = Database(str(tmp_path / "guard-probe.db"))
    try:
        database.enable_cloud_authority_write_guard()
        assert mod._require_sqlite_write_guard(database) is True
    finally:
        database.close()


def test_ramp_focused_observation_preserves_raw_cross_layer_evidence() -> None:
    mod = _load_module()
    from tests.test_postgres_ramp_reconciliation import (
        _phase3_focused_receipt_inputs,
    )

    inputs = _phase3_focused_receipt_inputs()
    preview = inputs["qt_preview"]
    confirmed = inputs["confirm_result"]
    fixture = mod.ImportFixture(
        "source_ramp",
        Path("download1.csv"),
        ("05f88bbc9a394442f4b34a0528cfc8fae74c7628bfe5694e5bcf657db565c3b6"),
        "snapshot",
        "other_ramp",
    )
    observation = mod.build_ramp_focused_observation(
        fixture=fixture,
        staging_contract=inputs["contract"],
        events=[
            {"event": "preview_ready", "payload": preview},
            {
                "event": "confirm_submitted",
                "run_id": preview["run_id"],
            },
            {"event": "confirmed", "payload": confirmed},
        ],
        second_client_readback=inputs["second_client_readback"],
        projection_delivery=inputs["projection_delivery"],
        authority_counters=_zero_authority_counters(mod),
    )

    assert observation["schema"] == ("costflow.ramp_focused_staging.observation.v1")
    assert observation["formal_terminal"] is False
    assert observation["release_binding"] is None
    assert observation["qt_preview"] == preview
    assert observation["confirm_result"] == confirmed
    assert observation["qt_entry_receipt"] == inputs["qt_entry_receipt"]
    assert observation["projection_delivery"] == inputs["projection_delivery"]
    assert (
        mod.validate_ramp_focused_observation(
            observation,
            staging_contract=inputs["contract"],
        )
        == observation
    )


def test_ramp_focused_continuation_binds_persisted_run_without_token(
    tmp_path: Path,
) -> None:
    mod = _load_module()
    from tests.test_postgres_ramp_reconciliation import (
        _phase3_focused_receipt_inputs,
    )

    inputs = _phase3_focused_receipt_inputs()
    fixture = mod.ImportFixture(
        "source_ramp",
        Path("download1.csv"),
        ("05f88bbc9a394442f4b34a0528cfc8fae74c7628bfe5694e5bcf657db565c3b6"),
        "snapshot",
        "other_ramp",
    )
    run_id = "6bb2efa8-cbbd-42d6-bef8-e69de29b5872"
    source_batch_id = "batch-other"
    queued_jobs = [dict(row) for row in inputs["projection_delivery"]["queued_jobs"]]
    result = {
        **inputs["confirm_result"],
        "operation_id": "operation-import",
        "source_key": "ramp",
        "business_changed": True,
        "queued_jobs": queued_jobs,
    }
    preview_report = dict(inputs["qt_preview"]["report"])
    preview_report["confirm_allowed"] = True
    continuation = {
        "schema": mod.RAMP_FOCUSED_CONTINUATION_SCHEMA,
        "run_id": run_id,
        "status": "succeeded",
        "import_type": "source_ramp",
        "file_hash": fixture.sha256,
        "base_revision": 0,
        "apply_attempt_count": 1,
        "preview_report": preview_report,
        "result": result,
        "source_batch": {
            "source_batch_id": source_batch_id,
            "source_key": "ramp",
            "source_form_key": "other_ramp",
            "file_sha256": fixture.sha256,
            "rows_imported": 3_100,
            "business_changed": True,
            "receipt_status": "applied",
        },
        "queued_job_readback": queued_jobs,
    }
    path = tmp_path / "continuation.json"
    path.write_text(json.dumps(continuation), encoding="utf-8")

    recovered = mod.load_ramp_focused_continuation(
        path,
        fixture=fixture,
        staging_contract=inputs["contract"],
    )

    assert recovered["events"][0]["payload"] == {
        "run_id": run_id,
        "status": "awaiting_confirmation",
        "report": preview_report,
    }
    assert "preview_token" not in recovered["events"][0]["payload"]
    assert recovered["events"][2]["payload"]["status"] == "succeeded"
    assert recovered["receipt"]["no_second_upload"] is True
    assert recovered["receipt"]["queued_job_ids"] == sorted(row["job_id"] for row in queued_jobs)

    continuation["queued_job_readback"][0]["status"] = "succeeded"
    path.write_text(json.dumps(continuation), encoding="utf-8")
    with pytest.raises(
        mod.DriverContractError,
        match="ramp_focused_continuation_jobs_invalid",
    ):
        mod.load_ramp_focused_continuation(
            path,
            fixture=fixture,
            staging_contract=inputs["contract"],
        )


def test_construction_ramp_continuation_uses_expected_legacy_binding(
    tmp_path: Path,
) -> None:
    mod = _load_module()
    from tests.test_postgres_ramp_reconciliation import (
        _phase3_construction_focused_receipt_inputs,
    )

    inputs = _phase3_construction_focused_receipt_inputs()
    fixture = mod.ImportFixture(
        "source_ramp",
        Path("download2.csv"),
        ("e0c16e200573ae6eaa5e371607c3b90e5184de5ee90c68bb3738ed58c4e095aa"),
        "snapshot",
        "construction_ramp",
    )
    queued_jobs = [dict(row) for row in inputs["projection_delivery"]["queued_jobs"]]
    result = {
        **inputs["confirm_result"],
        "operation_id": "operation-construction",
        "source_key": "ramp",
        "business_changed": True,
        "queued_jobs": queued_jobs,
    }
    preview_report = dict(inputs["qt_preview"]["report"])
    preview_report["confirm_allowed"] = True
    continuation = {
        "schema": mod.RAMP_FOCUSED_CONTINUATION_SCHEMA,
        "run_id": "8383a1d4-0111-4e87-b36f-32a5ae5441cc",
        "status": "succeeded",
        "import_type": "source_ramp",
        "file_hash": fixture.sha256,
        "base_revision": 1,
        "apply_attempt_count": 1,
        "preview_report": preview_report,
        "result": result,
        "source_batch": {
            "source_batch_id": "batch-construction",
            "source_key": "ramp",
            "source_form_key": "construction_ramp",
            "file_sha256": fixture.sha256,
            "rows_imported": 520,
            "business_changed": True,
            "receipt_status": "applied",
        },
        "queued_job_readback": queued_jobs,
    }
    path = tmp_path / "construction-continuation.json"
    path.write_text(json.dumps(continuation), encoding="utf-8")

    recovered = mod.load_ramp_focused_continuation(
        path,
        fixture=fixture,
        staging_contract=inputs["contract"],
    )

    assert recovered["receipt"]["no_second_upload"] is True
    assert recovered["receipt"]["source_batch_id"] == "batch-construction"


def test_ramp_focused_continuation_is_passed_to_existing_driver_action(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    fixture = mod.ImportFixture(
        "source_ramp",
        tmp_path / "download1.csv",
        "a" * 64,
        "snapshot",
        "other_ramp",
    )
    focused = SimpleNamespace(
        driver=SimpleNamespace(imports={"source_ramp": fixture}),
        staging_contract={"contract_id": "contract"},
    )
    continuation = {"events": [], "receipt": {"no_second_upload": True}}
    observed = {}
    monkeypatch.setattr(
        mod,
        "load_ramp_focused_scenario",
        lambda _path: focused,
    )
    monkeypatch.setattr(
        mod,
        "load_ramp_focused_continuation",
        lambda path, **kwargs: (
            observed.update(
                {
                    "path": path,
                    "fixture": kwargs["fixture"],
                    "staging_contract": kwargs["staging_contract"],
                }
            ),
            continuation,
        )[1],
    )

    def run(scenario, _work_dir, *, continuation):
        observed["scenario"] = scenario
        observed["continuation"] = continuation
        return {"schema": "continued"}

    monkeypatch.setattr(mod, "run_ramp_focused", run)
    monkeypatch.setattr(mod, "_release_ui_runtime_resources", lambda: None)
    contract_path = tmp_path / "continuation.json"
    output = tmp_path / "continued.json"

    assert (
        mod.main(
            [
                "--action",
                "ramp-focused-observe",
                "--scenario",
                str(tmp_path / "scenario.json"),
                "--observation",
                str(contract_path),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    assert json.loads(output.read_text(encoding="utf-8")) == {"schema": "continued"}
    assert observed == {
        "path": contract_path,
        "fixture": fixture,
        "staging_contract": focused.staging_contract,
        "scenario": focused,
        "continuation": continuation,
    }


@pytest.mark.parametrize(
    ("mutate", "error"),
    [
        (
            lambda row: row["authority_counters"].update(shared_business_writes=1),
            "ramp_focused_local_authority_nonzero",
        ),
        (
            lambda row: row["driver"].update(sha256="0" * 64),
            "ramp_focused_observation_contract_mismatch",
        ),
        (
            lambda row: row["second_client_readback"].update(collection_snapshot_hash="0" * 64),
            "ramp_focused_cross_layer_invalid",
        ),
    ],
)
def test_ramp_focused_observation_fails_closed_after_resealed_tampering(
    mutate,
    error: str,
) -> None:
    mod = _load_module()
    from tests.test_postgres_ramp_reconciliation import (
        _phase3_focused_receipt_inputs,
    )

    inputs = _phase3_focused_receipt_inputs()
    observation = mod.build_ramp_focused_observation(
        fixture=mod.ImportFixture(
            "source_ramp",
            Path("download1.csv"),
            ("05f88bbc9a394442f4b34a0528cfc8fae74c7628bfe5694e5bcf657db565c3b6"),
            "snapshot",
            "other_ramp",
        ),
        staging_contract=inputs["contract"],
        events=[
            {
                "event": "preview_ready",
                "payload": inputs["qt_preview"],
            },
            {
                "event": "confirm_submitted",
                "run_id": inputs["qt_preview"]["run_id"],
            },
            {
                "event": "confirmed",
                "payload": inputs["confirm_result"],
            },
        ],
        second_client_readback=inputs["second_client_readback"],
        projection_delivery=inputs["projection_delivery"],
        authority_counters=_zero_authority_counters(mod),
    )
    tampered = copy.deepcopy(observation)
    tampered.pop("observation_sha256")
    mutate(tampered)
    tampered["observation_sha256"] = mod._namespaced_sha(
        "ramp.phase3.focused-observation.v1",
        tampered,
    )

    with pytest.raises((mod.DriverContractError, mod.RuntimeEvidenceError), match=error):
        mod.validate_ramp_focused_observation(
            tampered,
            staging_contract=inputs["contract"],
        )


def test_ramp_focused_post_bind_uses_exact_release_identity_without_import(
    tmp_path: Path,
) -> None:
    mod = _load_module()
    from tests.test_postgres_ramp_reconciliation import (
        _phase3_focused_receipt_inputs,
    )

    inputs = _phase3_focused_receipt_inputs()
    observation = mod.build_ramp_focused_observation(
        fixture=mod.ImportFixture(
            "source_ramp",
            Path("download1.csv"),
            ("05f88bbc9a394442f4b34a0528cfc8fae74c7628bfe5694e5bcf657db565c3b6"),
            "snapshot",
            "other_ramp",
        ),
        staging_contract=inputs["contract"],
        events=[
            {
                "event": "preview_ready",
                "payload": inputs["qt_preview"],
            },
            {
                "event": "confirm_submitted",
                "run_id": inputs["qt_preview"]["run_id"],
            },
            {
                "event": "confirmed",
                "payload": inputs["confirm_result"],
            },
        ],
        second_client_readback=inputs["second_client_readback"],
        projection_delivery=inputs["projection_delivery"],
        authority_counters=_zero_authority_counters(mod),
    )
    historical_observation = copy.deepcopy(observation)
    historical_observation.pop("observation_sha256")
    historical_observation["driver"] = {
        **historical_observation["driver"],
        "bytes": historical_observation["driver"]["bytes"] + 1,
        "sha256": "1" * 64,
    }
    historical_observation["observation_sha256"] = mod._namespaced_sha(
        "ramp.phase3.focused-observation.v1",
        historical_observation,
    )
    observation_path = tmp_path / "historical-observation.json"
    observation_path.write_text(
        json.dumps(
            historical_observation,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )
    observation_artifact = {
        "path": str(observation_path.resolve()),
        "bytes": observation_path.stat().st_size,
        "sha256": hashlib.sha256(observation_path.read_bytes()).hexdigest(),
    }

    with pytest.raises(
        mod.DriverContractError,
        match="ramp_focused_observation_contract_mismatch",
    ):
        mod.validate_ramp_focused_observation(
            historical_observation,
            staging_contract=inputs["contract"],
        )

    bound = mod.bind_ramp_focused_observation(
        observation=historical_observation,
        observation_artifact=observation_artifact,
        staging_contract=inputs["contract"],
        release_binding=inputs["release_binding"],
    )

    assert bound["schema"] == "costflow.ramp_focused_staging.receipt.v1"
    assert bound["binding"] == inputs["release_binding"]
    assert bound["qt_entry_receipt"] == inputs["qt_entry_receipt"]
    assert bound["second_client_readback"] == inputs["second_client_readback"]
    assert bound["projection_delivery"] == inputs["projection_delivery"]
    assert bound["staging_provenance"] == {
        "schema": "costflow.ramp_focused_staging.provenance.v1",
        "binding_mode": "dirty_phase3_observation_bound_post_exact_h",
        "raw_observation_artifact": observation_artifact,
        "raw_observation_sha256": historical_observation["observation_sha256"],
        "producer_driver": historical_observation["driver"],
        "binding_driver": mod._driver_descriptor(),
        "semantic_validation": ("current_cross_layer_validator_without_import_replay"),
    }
    from business_api.ramp_legacy_migration import (
        validate_phase3_ramp_focused_staging_receipt,
    )

    assert (
        validate_phase3_ramp_focused_staging_receipt(
            contract=inputs["contract"],
            receipt=bound,
            expected_binding=inputs["release_binding"],
        )
        == bound
    )

    tampered_artifact = {
        **observation_artifact,
        "sha256": "0" * 64,
    }
    with pytest.raises(
        mod.DriverContractError,
        match="ramp_focused_observation_artifact_invalid",
    ):
        mod.bind_ramp_focused_observation(
            observation=historical_observation,
            observation_artifact=tampered_artifact,
            staging_contract=inputs["contract"],
            release_binding=inputs["release_binding"],
        )


def _controlled_snapshot(
    *,
    revision: int,
    count: int,
    marker: str,
) -> dict:
    return {
        "revision": revision,
        "collection_snapshot_hash": hashlib.sha256(marker.encode("utf-8")).hexdigest(),
        "form_active_counts": ({"other_ramp": count} if count else {}),
        "collection_active_count": count,
        "projection_revision": f"source_transactions:{revision}",
        "aggregate_hash": hashlib.sha256(f"aggregate:{marker}".encode()).hexdigest(),
        "page_count": 1,
    }


def _controlled_fake_step(
    mod,
    *,
    case_id: str,
    spec,
    fixture,
    before_revision: int,
    before_count: int,
) -> tuple[dict, int, int]:
    before = _controlled_snapshot(
        revision=before_revision,
        count=before_count,
        marker=f"{case_id}:{spec.step_id}:before",
    )
    if spec.expected_outcome in {
        "rejected_before_preview",
        "blocked_preview",
    }:
        after = copy.deepcopy(before)
        if spec.expected_outcome == "rejected_before_preview":
            events = [
                {
                    "event": "failed",
                    "error": {
                        "code": spec.expected_failure_code,
                        "type": "RawImportFailed",
                        "status": 400,
                    },
                }
            ]
            warnings = [spec.expected_failure_code]
        else:
            counts = dict(spec.expected_counts)
            preview = {
                "report": {
                    "identity_reconciliation": {
                        "counts": counts,
                        "confirm_allowed": False,
                        "ambiguous_matches": [{"ambiguity_id": "a" * 64}],
                    }
                }
            }
            events = [
                {"event": "preview_ready", "payload": preview},
                {"event": "cancelled", "payload": {"status": "cancelled"}},
            ]
            warnings = []
        return (
            {
                "step_id": spec.step_id,
                "fixture_slot": spec.fixture_slot,
                "input_file": {
                    "path": str(fixture.path),
                    "sha256": fixture.sha256,
                    "form_key": fixture.form_key,
                },
                "accepted": False,
                "events": events,
                "warnings": warnings,
                "information": [],
                "setup_errors": [],
                "before_readback": before,
                "after_readback": after,
            },
            before_revision,
            before_count,
        )

    counts = dict(spec.expected_counts)
    next_count = (
        before_count
        + int(counts.get("new") or 0)
        + int(counts.get("reactivate") or 0)
        - int(counts.get("retire") or 0)
    )
    next_revision = before_revision + 1
    after = _controlled_snapshot(
        revision=next_revision,
        count=next_count,
        marker=f"{case_id}:{spec.step_id}:after",
    )
    duplicate = (
        [{"canonical_content_hash": "d" * 64, "count": 2}]
        if spec.expected_duplicate_minimum
        else []
    )
    impacts = (
        [
            {
                "record_key": "ramp:manual",
                "manual_rebase_required": True,
                "manual_rebase_plan": {
                    "old_amount": "100.00",
                    "new_amount": "125.00",
                },
            }
        ]
        if spec.expected_manual_rebase
        else []
    )
    final_reconciliation = {
        "counts": counts,
        "confirm_allowed": True,
        "business_changed": True,
        "receipt_status": "applied",
        "ambiguous_matches": [],
        "resolved_ambiguities": (
            [{"resolution": "all_as_new"}] if spec.resolution_mode == "all_as_new" else []
        ),
        "duplicate_multiset": duplicate,
        "manual_overlay_impacts": impacts,
        "reconciliation_plan_hash": "c" * 64,
    }
    previews = []
    if spec.resolution_mode == "all_as_new":
        previews.append(
            {
                "report": {
                    "identity_reconciliation": {
                        "counts": {"ambiguous": 1},
                        "confirm_allowed": False,
                        "ambiguous_matches": [{"ambiguity_id": "a" * 64}],
                    }
                }
            }
        )
    previews.append({"report": {"identity_reconciliation": final_reconciliation}})
    events = []
    for preview in previews:
        events.extend(
            [
                {"event": "preview_ready", "payload": preview},
                {"event": "confirm_submitted", "run_id": "run"},
            ]
        )
    confirmed = {
        "business_changed": True,
        "receipt_status": "applied",
        "revision": next_revision,
        "source_batch_id": "batch",
        "operation_id": "operation",
        "queued_jobs": [{"job_id": "job"}],
        "ramp_reconciliation": final_reconciliation,
        "authoritative_readback": {
            "collection_active_count": next_count,
            "collection_snapshot_hash": after["collection_snapshot_hash"],
            "form_active_counts": after["form_active_counts"],
        },
    }
    events.append({"event": "confirmed", "payload": confirmed})
    return (
        {
            "step_id": spec.step_id,
            "fixture_slot": spec.fixture_slot,
            "input_file": {
                "path": str(fixture.path),
                "sha256": fixture.sha256,
                "form_key": fixture.form_key,
            },
            "accepted": True,
            "events": events,
            "warnings": [],
            "information": [],
            "setup_errors": [],
            "before_readback": before,
            "after_readback": after,
        },
        next_revision,
        next_count,
    )


def test_ramp_focused_replay_observation_proves_exact_audit_only_state() -> None:
    mod = _load_module()
    fixture = mod.ImportFixture(
        "source_ramp",
        Path("download1.csv"),
        "05f88bbc9a394442f4b34a0528cfc8fae74c7628bfe5694e5bcf657db565c3b6",
        "snapshot",
        "other_ramp",
    )
    snapshot = _controlled_snapshot(
        revision=7,
        count=3,
        marker="replay",
    )
    confirmed = {
        "business_changed": False,
        "receipt_status": "audit_only",
        "revision": 7,
        "source_batch_id": "audit-batch",
        "operation_id": "audit-operation",
        "queued_jobs": [],
        "ramp_reconciliation": {
            "business_changed": False,
            "receipt_status": "audit_only",
            "reconciliation_plan_hash": "c" * 64,
        },
    }
    events = [
        {
            "event": "preview_ready",
            "payload": {
                "run_id": "run",
                "report": {
                    "identity_reconciliation": {
                        "reconciliation_plan_hash": "c" * 64,
                    }
                },
            },
        },
        {"event": "confirm_submitted", "run_id": "run"},
        {"event": "confirmed", "payload": confirmed},
    ]

    observation = mod.build_ramp_focused_replay_observation(
        fixture=fixture,
        events=events,
        before_readback=snapshot,
        after_readback=copy.deepcopy(snapshot),
        authority_counters=_zero_authority_counters(mod),
    )

    assert observation["formal_terminal"] is False
    assert observation["release_binding"] is None
    assert observation["confirm_facts"]["receipt_status"] == "audit_only"
    assert observation["confirm_facts"]["business_changed"] is False
    assert observation["confirm_facts"]["queued_jobs"] == []
    assert observation["before_readback"] == observation["after_readback"]
    assert observation["driver"]["sha256"] == hashlib.sha256(SCRIPT.read_bytes()).hexdigest()

    changed = copy.deepcopy(observation)
    changed.pop("observation_sha256")
    changed["after_readback"]["collection_active_count"] = 4
    changed["after_readback"]["form_active_counts"]["other_ramp"] = 4
    changed["observation_sha256"] = mod._namespaced_sha(
        "ramp.phase3.exact-replay-observation.v1",
        changed,
    )
    with pytest.raises(
        (mod.DriverContractError, mod.RuntimeEvidenceError),
        match="ramp_replay",
    ):
        mod.validate_ramp_focused_replay_observation(changed)


def test_controlled_registry_has_exact_code_owned_ten_cases() -> None:
    mod = _load_module()
    registry = mod.ramp_controlled_case_registry()

    assert registry["case_ids"] == [
        "missing_receipts_link",
        "transaction_link_mismatch",
        "same_link_multi_fee",
        "exact_duplicate_multiset",
        "amount_only_update",
        "duplicate_ambiguity",
        "form_scope_omission_retire",
        "retired_reactivate",
        "manual_amount_proportional_rebase",
        "user_resolution_as_new",
    ]
    assert len(registry["cases"]) == 10
    assert registry["registry_sha256"] == mod._namespaced_sha(
        "ramp.controlled-case-registry.v1",
        registry["cases"],
    )


def test_ramp_prepare_generates_exact_focused_and_controlled_input_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    prepare_path = _ramp_prepare_contract(tmp_path)
    raw_prepare = json.loads(prepare_path.read_text(encoding="utf-8"))
    declared_by_form = {row["form_key"]: row for row in raw_prepare["real_inputs"]}

    def accept_real_input(raw, *, expected_form_key):
        declared = declared_by_form[expected_form_key]
        assert raw == declared
        return {
            "form_key": expected_form_key,
            "file": str(Path(declared["file"]).resolve()),
            "sha256": declared["sha256"],
            "input_row_count": declared["input_row_count"],
        }

    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        accept_real_input,
    )
    monkeypatch.setattr(
        mod,
        "run_ramp_focused",
        lambda *_args, **_kwargs: pytest.fail("prepare ran focused import"),
    )
    monkeypatch.setattr(
        mod,
        "run_ramp_controlled_case",
        lambda *_args, **_kwargs: pytest.fail("prepare ran controlled case"),
    )
    output = tmp_path / "prepared"

    assert (
        mod.main(
            [
                "--action",
                "ramp-focused-prepare",
                "--scenario",
                str(prepare_path),
                "--output",
                str(output),
            ]
        )
        == 0
    )

    manifest = json.loads((output / "prepare-manifest.json").read_text(encoding="utf-8"))
    expected_hash = manifest.pop("manifest_sha256")
    assert expected_hash == mod._namespaced_sha(
        "ramp.phase3.prepared-inputs.v1",
        manifest,
    )
    assert manifest["schema"] == mod.RAMP_FOCUSED_PREPARED_SCHEMA
    assert manifest["formal_terminal"] is False
    assert [row["form_key"] for row in manifest["focused_scenarios"]] == [
        "other_ramp",
        "construction_ramp",
    ]
    assert [row["input_row_count"] for row in manifest["focused_scenarios"]] == [3_100, 520]
    assert manifest["controlled_case_registry"] == (mod.ramp_controlled_case_registry())
    assert [row["case_id"] for row in manifest["controlled_case_scenarios"]] == manifest[
        "controlled_case_registry"
    ]["case_ids"]

    for row in manifest["focused_scenarios"]:
        scenario_path = Path(row["scenario_path"])
        scenario = json.loads(scenario_path.read_text(encoding="utf-8"))
        assert scenario["database_scope"] == {
            "mode": "disposable_ramp_candidate",
            "database_fingerprint": "c" * 64,
            "database_fingerprint_env": ("CANDIDATE_DATABASE_FINGERPRINT"),
        }
        assert scenario["imports"][0]["form_key"] == row["form_key"]
        assert mod._sha256(scenario_path) == row["scenario_sha256"]

    monkeypatch.setenv("TOKEN_A", "secret-a")
    monkeypatch.setenv("TOKEN_B", "secret-b")
    monkeypatch.setenv("ACCOUNT_A", "account-a")
    monkeypatch.setenv("ACCOUNT_B", "account-b")
    monkeypatch.setenv("CONTROLLED_DATABASE_FINGERPRINT", "d" * 64)
    for row in manifest["controlled_case_scenarios"]:
        scenario_path = Path(row["scenario_path"])
        scenario = mod.load_ramp_controlled_case_scenario(
            scenario_path,
            case_id=row["case_id"],
        )
        expected_slots = {step.fixture_slot for step in scenario.case.steps}
        assert set(scenario.fixtures) == expected_slots
        assert {item["slot"] for item in row["case_inputs"]} == expected_slots
        assert mod._sha256(scenario_path) == row["scenario_sha256"]


def test_ramp_prepare_controlled_fixtures_encode_required_case_semantics(
    tmp_path: Path,
) -> None:
    mod = _load_module()
    from costflow.integrations.ramp_canonical import parse_ramp_artifact

    parsed: dict[str, dict[str, list]] = {}
    for case_id in mod.ramp_controlled_case_registry()["case_ids"]:
        parsed[case_id] = {}
        for slot, rows in mod._controlled_ramp_fixture_rows(case_id).items():
            path = tmp_path / case_id / f"{slot}.csv"
            mod._write_controlled_csv(path, rows)
            if case_id == "missing_receipts_link":
                with pytest.raises(ValueError, match="Receipts Link is required"):
                    parse_ramp_artifact(
                        str(path),
                        extract_dir=str(tmp_path / "extract-missing"),
                        form_key="other_ramp",
                    )
                continue
            if case_id == "transaction_link_mismatch":
                with pytest.raises(
                    ValueError,
                    match="Transaction Link must exactly match Receipts Link",
                ):
                    parse_ramp_artifact(
                        str(path),
                        extract_dir=str(tmp_path / "extract-mismatch"),
                        form_key="other_ramp",
                    )
                continue
            canonical, _report = parse_ramp_artifact(
                str(path),
                extract_dir=str(tmp_path / f"extract-{case_id}-{slot}"),
                form_key="other_ramp",
            )
            assert len(canonical) == len(rows)
            parsed[case_id][slot] = canonical

    same_link = parsed["same_link_multi_fee"]["target"]
    assert len({row.transaction_parent_hash for row in same_link}) == 1
    assert len({row.canonical_fingerprint for row in same_link}) == 2
    duplicates = parsed["exact_duplicate_multiset"]["target"]
    assert len({row.canonical_content_hash for row in duplicates}) == 1

    for case_id in (
        "amount_only_update",
        "manual_amount_proportional_rebase",
    ):
        baseline = parsed[case_id]["baseline"][0]
        target = parsed[case_id]["target"][0]
        assert baseline.canonical_fingerprint == target.canonical_fingerprint
        assert baseline.canonical_content_hash != target.canonical_content_hash
        changed = {
            key
            for key in set(baseline.canonical) | set(target.canonical)
            if baseline.canonical.get(key) != target.canonical.get(key)
        }
        assert changed == {"amount"}

    for case_id in ("duplicate_ambiguity", "user_resolution_as_new"):
        baseline = parsed[case_id]["baseline"]
        target = parsed[case_id]["target"]
        assert len(baseline) == 2
        assert len({row.canonical_fingerprint for row in baseline}) == 1
        assert baseline[0].canonical_fingerprint == (target[0].canonical_fingerprint)
        assert len({row.canonical_content_hash for row in baseline}) == 2

    omission = parsed["form_scope_omission_retire"]
    assert omission["target"][0].canonical_content_hash in {
        row.canonical_content_hash for row in omission["baseline"]
    }
    reactivation = parsed["retired_reactivate"]
    assert {row.canonical_content_hash for row in reactivation["restore"]} == {
        row.canonical_content_hash for row in reactivation["baseline"]
    }


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        (
            lambda raw: raw["runtime"].update(api_url="https://api.costflowx.com/business-api"),
            "authority_target_not_loopback",
        ),
        (
            lambda raw: raw["database_scopes"]["controlled"].update(database_fingerprint="c" * 64),
            "ramp_focused_prepare_database_scope_invalid",
        ),
        (
            lambda raw: raw["real_inputs"][0].update(input_row_count=3_099),
            "ramp_focused_prepare_real_input_invalid",
        ),
        (
            lambda raw: raw.update(passed=True),
            "caller_result_field_forbidden",
        ),
    ],
)
def test_ramp_prepare_fails_closed_without_partial_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutation,
    error: str,
) -> None:
    mod = _load_module()
    prepare_path = _ramp_prepare_contract(tmp_path)
    raw = json.loads(prepare_path.read_text(encoding="utf-8"))
    mutation(raw)
    prepare_path.write_text(json.dumps(raw), encoding="utf-8")

    def accept_real_input(raw, *, expected_form_key):
        expected = mod._PHASE3_RAMP_FIXED_INPUTS[expected_form_key]
        if (
            raw.get("input_row_count") != expected["input_row_count"]
            or raw.get("sha256") != expected["sha256"]
        ):
            raise mod.DriverContractError("ramp_focused_prepare_real_input_invalid")
        return {
            **dict(raw),
            "form_key": expected_form_key,
            "file": str(Path(raw["file"]).resolve()),
        }

    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        accept_real_input,
    )
    output = tmp_path / "prepared"

    with pytest.raises(mod.DriverContractError, match=error):
        mod.prepare_ramp_focused_inputs(prepare_path, output)

    assert not output.exists()


def test_ramp_prepare_cli_never_overwrites_existing_directory(
    tmp_path: Path,
) -> None:
    mod = _load_module()
    prepare_path = _ramp_prepare_contract(tmp_path)
    output = tmp_path / "prepared"
    output.mkdir()
    marker = output / "preserved.txt"
    marker.write_text("preserved", encoding="utf-8")

    assert (
        mod.main(
            [
                "--action",
                "ramp-focused-prepare",
                "--scenario",
                str(prepare_path),
                "--output",
                str(output),
            ]
        )
        == 2
    )
    assert marker.read_text(encoding="utf-8") == "preserved"


def test_ramp_prepare_exclusive_claim_is_never_stolen_or_removed(
    tmp_path: Path,
) -> None:
    mod = _load_module()
    prepare_path = _ramp_prepare_contract(tmp_path)
    output = tmp_path / "prepared"
    claim = tmp_path / ".prepared.ramp-focused-prepare.claim"
    claim.write_text("other-runner", encoding="utf-8")

    with pytest.raises(
        mod.DriverContractError,
        match="ramp_focused_prepare_output_claimed",
    ):
        mod.prepare_ramp_focused_inputs(prepare_path, output)

    assert not output.exists()
    assert claim.read_text(encoding="utf-8") == "other-runner"


def test_ramp_prepare_publish_race_preserves_competing_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    prepare_path = _ramp_prepare_contract(tmp_path)
    raw_prepare = json.loads(prepare_path.read_text(encoding="utf-8"))
    declared_by_form = {row["form_key"]: row for row in raw_prepare["real_inputs"]}

    def accept_real_input(raw, *, expected_form_key):
        declared = declared_by_form[expected_form_key]
        assert raw == declared
        return {
            "form_key": expected_form_key,
            "file": str(Path(declared["file"]).resolve()),
            "sha256": declared["sha256"],
            "input_row_count": declared["input_row_count"],
        }

    monkeypatch.setattr(
        mod,
        "_validate_phase3_ramp_real_input",
        accept_real_input,
    )
    output = tmp_path / "prepared"
    marker = output / "competing-owner.txt"

    def race_before_publish(_source, target):
        Path(target).mkdir()
        marker.write_text("preserved", encoding="utf-8")
        raise FileExistsError("simulated publish race")

    monkeypatch.setattr(mod.os, "rename", race_before_publish)

    with pytest.raises(
        mod.DriverContractError,
        match="ramp_focused_prepare_publish_failed",
    ):
        mod.prepare_ramp_focused_inputs(prepare_path, output)

    assert marker.read_text(encoding="utf-8") == "preserved"
    assert not (tmp_path / ".prepared.ramp-focused-prepare.claim").exists()


def test_controlled_case_registry_evaluates_every_step_without_caller_results(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    monkeypatch.setenv("TOKEN_A", "secret-a")
    monkeypatch.setenv("TOKEN_B", "secret-b")
    monkeypatch.setenv("ACCOUNT_A", "account-a")
    monkeypatch.setenv("ACCOUNT_B", "account-b")
    monkeypatch.setenv("CONTROLLED_DATABASE_FINGERPRINT", "a" * 64)

    for case_id in mod.ramp_controlled_case_registry()["case_ids"]:
        scenario = mod.load_ramp_controlled_case_scenario(
            _controlled_case_scenario(
                tmp_path,
                mod=mod,
                case_id=case_id,
            ),
            case_id=case_id,
        )
        revision = 0
        count = 0
        steps = []
        for spec in scenario.case.steps:
            raw, revision, count = _controlled_fake_step(
                mod,
                case_id=case_id,
                spec=spec,
                fixture=scenario.fixtures[spec.fixture_slot],
                before_revision=revision,
                before_count=count,
            )
            steps.append(raw)
            assert (
                mod.evaluate_ramp_controlled_step(
                    spec,
                    raw,
                )["expectations_satisfied"]
                is True
            )
        preparations = (
            [
                {
                    "preparation": "business_api_manual_split_rows",
                    "record_key": "ramp:manual",
                    "record_id": record_id_for_key("ramp:manual"),
                    "source_revision": 1,
                    "leaf_total": "100.00",
                    "mutations": [
                        {
                            "row_id": "00000000-0000-4000-8000-000000000001",
                            "split_amount": "40.00",
                            "revision": 1,
                            "operation_id": "operation-1",
                        },
                        {
                            "row_id": "00000000-0000-4000-8000-000000000002",
                            "split_amount": "60.00",
                            "revision": 1,
                            "operation_id": "operation-2",
                        },
                    ],
                }
            ]
            if any(step.prepare_manual_overlay for step in scenario.case.steps)
            else []
        )
        observation = mod.build_ramp_controlled_case_observation(
            scenario=scenario,
            step_observations=steps,
            preparation_receipts=preparations,
            authority_counters=_zero_authority_counters(mod),
        )
        assert observation["formal_terminal"] is False
        assert observation["expectation_evaluation"]["satisfied"] is True
        assert observation["registry"] == mod.ramp_controlled_case_registry()
        assert (
            mod.validate_ramp_controlled_case_observation(
                observation,
                scenario=scenario,
            )
            == observation
        )


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        (
            lambda raw: raw.update(passed=True),
            "caller_result_field_forbidden",
        ),
        (
            lambda raw: raw["validation_scope"].update(database_fingerprint="b" * 64),
            "ramp_controlled_validation_scope_invalid",
        ),
        (
            lambda raw: raw.update(formal_terminal=True),
            "ramp_controlled_terminal_claim_forbidden",
        ),
    ],
)
def test_controlled_case_scenario_fails_closed_on_claims_or_scope_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutation,
    error: str,
) -> None:
    mod = _load_module()
    path = _controlled_case_scenario(
        tmp_path,
        mod=mod,
        case_id="same_link_multi_fee",
    )
    raw = json.loads(path.read_text(encoding="utf-8"))
    mutation(raw)
    path.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setenv("TOKEN_A", "secret-a")
    monkeypatch.setenv("TOKEN_B", "secret-b")
    monkeypatch.setenv("ACCOUNT_A", "account-a")
    monkeypatch.setenv("ACCOUNT_B", "account-b")
    monkeypatch.setenv("CONTROLLED_DATABASE_FINGERPRINT", "a" * 64)

    with pytest.raises(mod.DriverContractError, match=error):
        mod.load_ramp_controlled_case_scenario(
            path,
            case_id="same_link_multi_fee",
        )


def test_controlled_case_loader_rejects_tampered_fixture_with_resealed_hash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    path = _controlled_case_scenario(
        tmp_path,
        mod=mod,
        case_id="same_link_multi_fee",
    )
    raw = json.loads(path.read_text(encoding="utf-8"))
    fixture_path = Path(raw["case_inputs"][0]["file"])
    fixture_path.write_text(
        fixture_path.read_text(encoding="utf-8").replace(
            "same_link_multi_fee:fee-a",
            "same_link_multi_fee:tampered",
        ),
        encoding="utf-8",
        newline="",
    )
    raw["case_inputs"][0]["sha256"] = hashlib.sha256(fixture_path.read_bytes()).hexdigest()
    path.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setenv("TOKEN_A", "secret-a")
    monkeypatch.setenv("TOKEN_B", "secret-b")
    monkeypatch.setenv("ACCOUNT_A", "account-a")
    monkeypatch.setenv("ACCOUNT_B", "account-b")
    monkeypatch.setenv("CONTROLLED_DATABASE_FINGERPRINT", "a" * 64)

    with pytest.raises(
        mod.DriverContractError,
        match="ramp_controlled_case_input_invalid",
    ):
        mod.load_ramp_controlled_case_scenario(
            path,
            case_id="same_link_multi_fee",
        )


def test_controlled_case_output_fails_closed_on_resealed_registry_or_dirty_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    monkeypatch.setenv("TOKEN_A", "secret-a")
    monkeypatch.setenv("TOKEN_B", "secret-b")
    monkeypatch.setenv("ACCOUNT_A", "account-a")
    monkeypatch.setenv("ACCOUNT_B", "account-b")
    monkeypatch.setenv("CONTROLLED_DATABASE_FINGERPRINT", "a" * 64)
    scenario = mod.load_ramp_controlled_case_scenario(
        _controlled_case_scenario(
            tmp_path,
            mod=mod,
            case_id="same_link_multi_fee",
        ),
        case_id="same_link_multi_fee",
    )
    spec = scenario.case.steps[0]
    raw, _revision, _count = _controlled_fake_step(
        mod,
        case_id=scenario.case.case_id,
        spec=spec,
        fixture=scenario.fixtures[spec.fixture_slot],
        before_revision=0,
        before_count=0,
    )
    observation = mod.build_ramp_controlled_case_observation(
        scenario=scenario,
        step_observations=[raw],
        preparation_receipts=[],
        authority_counters=_zero_authority_counters(mod),
    )
    tampered = copy.deepcopy(observation)
    tampered.pop("observation_sha256")
    tampered["registry"]["case_ids"].pop()
    tampered["observation_sha256"] = mod._namespaced_sha(
        "ramp.phase3.controlled-case-observation.v1",
        tampered,
    )
    with pytest.raises(
        mod.DriverContractError,
        match="ramp_controlled_observation_contract_mismatch",
    ):
        mod.validate_ramp_controlled_case_observation(
            tampered,
            scenario=scenario,
        )

    dirty = copy.deepcopy(raw)
    dirty["before_readback"] = _controlled_snapshot(
        revision=1,
        count=1,
        marker="not-empty",
    )
    with pytest.raises(
        mod.RuntimeEvidenceError,
        match="ramp_controlled_validation_scope_not_empty",
    ):
        mod.build_ramp_controlled_case_observation(
            scenario=scenario,
            step_observations=[dirty],
            preparation_receipts=[],
            authority_counters=_zero_authority_counters(mod),
        )


def test_business_import_receipt_uses_audit_identity_instead_of_source_batch() -> None:
    mod = _load_module()
    receipt = mod.build_import_receipt(
        "vendor_master",
        [
            {"event": "preview_ready", "payload": {"run_id": "run-business"}},
            {"event": "confirm_submitted", "run_id": "run-business"},
            {
                "event": "confirmed",
                "payload": {
                    "audit_id": "audit-business",
                    "operation_id": "operation-business",
                    "entity_type": "vendor_master",
                    "revision": 4,
                },
            },
        ],
    )

    assert receipt["audit_id"] == "audit-business"
    assert receipt["entity_type"] == "vendor_master"
    assert "source_batch_id" not in receipt
    assert "source_key" not in receipt


@pytest.mark.parametrize(
    ("import_type", "receipt", "expected_kind", "expected_key"),
    [
        (
            "source_speed_lark",
            {"source_key": "speed_lark", "revision": 7},
            "source_rows",
            "speed_lark",
        ),
        (
            "vendor_master",
            {"revision": 4},
            "file_import",
            "vendor_master",
        ),
    ],
)
def test_import_revision_is_read_through_real_second_account_client(
    monkeypatch,
    import_type,
    receipt,
    expected_kind,
    expected_key,
) -> None:
    mod = _load_module()
    calls = []

    class Client:
        def source_revision(self, *, source_kind, source_key):
            calls.append((source_kind, source_key))
            return int(receipt["revision"])

    monkeypatch.setattr(
        "costflow.services.business_api_client.build_business_api_client_from_cloud",
        lambda db, facade, **kwargs: Client(),
    )
    desktop = type(
        "SecondDesktop",
        (),
        {
            "db": object(),
            "facade": object(),
            "contract": type("Contract", (), {"timeout_seconds": 30.0})(),
        },
    )()

    revision = mod._second_client_import_revision(
        desktop,
        import_type=import_type,
        receipt=receipt,
    )

    assert revision == receipt["revision"]
    assert calls == [(expected_kind, expected_key)]


def test_import_revision_fails_closed_when_second_account_is_stale(monkeypatch) -> None:
    mod = _load_module()

    class Client:
        def source_revision(self, **_kwargs):
            return 6

    monkeypatch.setattr(
        "costflow.services.business_api_client.build_business_api_client_from_cloud",
        lambda db, facade, **kwargs: Client(),
    )
    desktop = type(
        "SecondDesktop",
        (),
        {
            "db": object(),
            "facade": object(),
            "contract": type("Contract", (), {"timeout_seconds": 30.0})(),
        },
    )()

    with pytest.raises(
        mod.RuntimeEvidenceError,
        match="import_second_client_revision_mismatch:source_ramp",
    ):
        mod._second_client_import_revision(
            desktop,
            import_type="source_ramp",
            receipt={"source_key": "ramp", "revision": 7},
        )


def test_ramp_focused_second_client_recomputes_collection_hash_and_form_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    calls: list[tuple[str, str]] = []

    class Client:
        def source_revision(self, *, source_kind, source_key):
            calls.append((source_kind, source_key))
            return 7

        def read_source_transactions(self, *, source_keys, limit, cursor):
            assert source_keys == ("ramp",)
            assert limit == 1000
            rows = {
                "": [
                    {
                        "record_key": "ramp:other:1",
                        "raw_json": {
                            "source_form_key": "other_ramp",
                            "canonical_content_hash": "1" * 64,
                        },
                    }
                ],
                "cursor-2": [
                    {
                        "record_key": "ramp:construction:1",
                        "raw_json": json.dumps(
                            {
                                "source_form_key": "construction_ramp",
                                "canonical_content_hash": "2" * 64,
                            }
                        ),
                    }
                ],
            }[cursor]
            return {
                "snapshot_version": "source_transactions:7",
                "payload": {
                    "rows": rows,
                    "projection_revision": "source_transactions:7",
                    "aggregate_hash": "a" * 64,
                    "has_more": cursor == "",
                    "next_cursor": "cursor-2" if cursor == "" else "",
                },
            }

    monkeypatch.setattr(
        "costflow.services.business_api_client.build_business_api_client_from_cloud",
        lambda db, facade, **kwargs: Client(),
    )
    desktop = type(
        "SecondDesktop",
        (),
        {
            "db": object(),
            "facade": object(),
            "contract": type("Contract", (), {"timeout_seconds": 30.0})(),
        },
    )()

    readback = mod._second_client_ramp_readback(
        desktop,
        expected_revision=7,
    )

    assert readback["revision"] == 7
    assert readback["form_active_counts"] == {
        "construction_ramp": 1,
        "other_ramp": 1,
    }
    assert readback["collection_snapshot_hash"] == mod._namespaced_sha(
        "ramp.authoritative-snapshot.v1",
        [
            ("ramp:construction:1", "2" * 64),
            ("ramp:other:1", "1" * 64),
        ],
    )
    assert readback["aggregate_hash"] == "a" * 64
    assert readback["page_count"] == 2
    assert calls == [
        ("source_rows", "ramp"),
        ("source_rows", "ramp"),
    ]


def test_cli_writes_structured_red_when_runtime_capability_is_missing(tmp_path) -> None:
    mod = _load_module()
    output = tmp_path / "driver.json"
    missing = tmp_path / "missing.json"

    exit_code = mod.main(
        [
            "--action",
            "authority-trace",
            "--identity",
            "",
            "--scenario",
            str(missing),
            "--output",
            str(output),
        ]
    )

    assert exit_code == 2
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema"] == "costflow.authority_ui_driver_receipt.v1"
    assert payload["ready"] is False
    assert payload["classification"] == "EVIDENCE_METHOD_RED"
    assert payload["error_code"] == "scenario_unreadable"
    assert payload["error_detail"] == "scenario_unreadable"
    assert payload["diagnostic_completeness"] == {
        "complete": True,
        "missing": [],
    }
    assert payload["child_outcome"]["stdout"]["bytes"] == 0
    assert payload["child_outcome"]["stderr"]["bytes"] == 0
    assert "traceback" not in payload


def test_structured_red_sanitizes_secret_bearing_error_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    monkeypatch.setenv("COSTFLOW_PHASE3_TOKEN_A", "local-secret-token")
    monkeypatch.setenv(
        "BUSINESS_DB_DSN",
        "postgresql://actor:local-secret-password@127.0.0.1:5432/db",
    )

    payload = mod._structured_red(
        action="ramp-focused-observe",
        identity="source_ramp",
        error=RuntimeError(
            "Bearer local-secret-token postgresql://actor:local-secret-password@127.0.0.1:5432/db"
        ),
    )

    assert "local-secret-token" not in payload["error_detail"]
    assert "local-secret-password" not in payload["error_detail"]
    assert "[REDACTED]" in payload["error_detail"]


def test_structured_red_preserves_safe_type_message_and_id() -> None:
    mod = _load_module()

    payload = mod._structured_red(
        action="import",
        identity="contract_ledger",
        error=RuntimeError("safe real-path sentinel message"),
    )

    assert payload["identity"] == "contract_ledger"
    assert payload["error_type"] == "RuntimeError"
    assert payload["error_detail"] == "safe real-path sentinel message"


def test_structured_red_preserves_complete_warning_diagnostic() -> None:
    mod = _load_module()
    error = mod.RuntimeEvidenceError(
        "import_ui_warning:cost_code_dict",
        diagnostic={
            "item": "import:cost_code_dict",
            "field": "QMessageBox.warning",
            "expected": [],
            "actual": ["safe warning text"],
            "provenance": "QMessageBox.warning",
            "blocked_by": [],
        },
        first_failure_code_location=("scripts/phase9_full_cloud_authority_ui_driver.py:6745"),
    )

    payload = mod._structured_red(
        action="import",
        identity="cost_code_dict",
        error=error,
    )

    assert payload["diagnostic"]["item"] == "import:cost_code_dict"
    assert payload["diagnostic"]["actual"] == ["safe warning text"]
    assert payload["first_failure_code_location"].endswith(":6745")
    assert payload["diagnostic_completeness"]["complete"] is True


def test_import_readiness_waits_for_permission_and_refresh_before_quiescing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    states = iter(
        (
            ("loading", True, True),
            ("ready", False, False),
        )
    )
    current = {"state": "loading", "worker": True, "refresh": True}
    quiesced: list[str] = []
    progress: list[dict[str, object]] = []

    class Worker:
        def isRunning(self) -> bool:
            return bool(current["worker"])

    class App:
        @staticmethod
        def processEvents(*_args: object) -> None:
            for state, worker, refresh in states:
                current.update(state=state, worker=worker, refresh=refresh)
                window._v2_permission_snapshot_state = state

    class Window:
        _v2_permission_snapshot_state = "loading"
        _v2_permission_snapshot_worker = Worker()

        @staticmethod
        def refresh_active() -> bool:
            return bool(current["refresh"])

    window = Window()
    window._v2_permission_snapshot_state = "loading"
    window._v2_permission_snapshot_worker = Worker()
    desktop = SimpleNamespace(
        window=window,
        app=App(),
        contract=SimpleNamespace(timeout_seconds=1),
    )
    monkeypatch.setattr(
        mod,
        "_quiesce_live_desktop_for_phase3_action",
        lambda _desktop, *, error_code: quiesced.append(error_code),
    )

    mod._wait_live_desktop_import_ready(desktop, progress_callback=progress.append)
    mod._wait_live_desktop_import_ready(desktop, quiesce=False)

    assert quiesced == ["import_startup_worker_timeout"]
    assert progress[0]["startup_step"] == "qt_event_dispatch_start"
    assert progress[0]["permission_worker_running"] is True


def test_import_progress_redacts_ui_messages_before_atomic_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    monkeypatch.setenv("COSTFLOW_UI_TOKEN", "ui-progress-secret")
    output = tmp_path / "progress.json"

    mod._write_import_progress(
        output,
        import_type="cost_code_dict",
        stage="ui_entry_returned",
        warnings=["Bearer ui-progress-secret"],
        critical_messages=["password=ui-progress-secret"],
    )

    payload = json.loads(output.read_text(encoding="utf-8"))
    rendered = json.dumps(payload, sort_keys=True)
    assert "ui-progress-secret" not in rendered
    assert payload["diagnostic_completeness"]["complete"] is True
    assert payload["child_outcome"]["returncode"] is None


def test_ramp_focused_bind_cli_never_runs_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    output = tmp_path / "bound.json"
    observation_path = tmp_path / "observation.json"
    release_path = tmp_path / "release.json"
    observation_path.write_text("{}", encoding="utf-8")
    release_path.write_text("{}", encoding="utf-8")
    contract = {
        "contract_id": "costflow.2.2.2.ramp.phase3.v1",
        "legacy_snapshot_sha256": "a" * 64,
    }
    release_binding = {
        "release_version": "2.2.2",
        "commit": "a" * 40,
        "tree": "b" * 40,
        "canonical_snapshot_sha256": "c" * 64,
    }
    monkeypatch.setattr(
        mod,
        "_load_ramp_focused_staging_contract",
        lambda _path: ({}, contract),
    )
    monkeypatch.setattr(
        mod,
        "_read_json_object",
        lambda _path: {"observation": True},
    )
    monkeypatch.setattr(
        mod,
        "_load_focused_release_binding",
        lambda _path: release_binding,
    )
    monkeypatch.setattr(
        mod,
        "run_ramp_focused",
        lambda *_args, **_kwargs: pytest.fail("bind must not rerun import"),
    )
    monkeypatch.setattr(
        mod,
        "bind_ramp_focused_observation",
        lambda **kwargs: {
            "schema": "costflow.ramp_focused_staging.receipt.v1",
            "binding": kwargs["release_binding"],
        },
    )

    exit_code = mod.main(
        [
            "--action",
            "ramp-focused-bind",
            "--scenario",
            str(tmp_path / "scenario.json"),
            "--observation",
            str(observation_path),
            "--release-binding",
            str(release_path),
            "--output",
            str(output),
        ]
    )

    assert exit_code == 0
    assert json.loads(output.read_text(encoding="utf-8"))["binding"] == (release_binding)


def test_ramp_focused_cli_never_overwrites_existing_output(tmp_path: Path) -> None:
    mod = _load_module()
    output = tmp_path / "existing.json"
    output.write_text('{"preserved":true}\n', encoding="utf-8")

    exit_code = mod.main(
        [
            "--action",
            "ramp-focused-observe",
            "--scenario",
            str(tmp_path / "missing.json"),
            "--output",
            str(output),
        ]
    )

    assert exit_code == 2
    assert output.read_text(encoding="utf-8") == '{"preserved":true}\n'


@pytest.mark.parametrize(
    ("action", "identity"),
    [
        ("ramp-focused-replay-observe", "source_ramp"),
        ("ramp-focused-case-observe", "same_link_multi_fee"),
    ],
)
def test_new_ramp_raw_modes_never_overwrite_existing_output(
    tmp_path: Path,
    action: str,
    identity: str,
) -> None:
    mod = _load_module()
    output = tmp_path / f"{action}.json"
    output.write_text('{"preserved":true}\n', encoding="utf-8")

    exit_code = mod.main(
        [
            "--action",
            action,
            "--identity",
            identity,
            "--scenario",
            str(tmp_path / "missing.json"),
            "--output",
            str(output),
        ]
    )

    assert exit_code == 2
    assert output.read_text(encoding="utf-8") == '{"preserved":true}\n'


def test_new_ramp_raw_cli_modes_dispatch_without_formal_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    calls = []
    focused = SimpleNamespace()
    controlled = SimpleNamespace()
    monkeypatch.setattr(
        mod,
        "load_ramp_focused_scenario",
        lambda _path: calls.append("load_replay") or focused,
    )
    monkeypatch.setattr(
        mod,
        "run_ramp_focused_replay",
        lambda scenario, _work: (
            calls.append(("run_replay", scenario))
            or {
                "schema": mod.RAMP_REPLAY_OBSERVATION_SCHEMA,
                "formal_terminal": False,
            }
        ),
    )
    monkeypatch.setattr(
        mod,
        "load_ramp_controlled_case_scenario",
        lambda _path, *, case_id: calls.append(("load_case", case_id)) or controlled,
    )
    monkeypatch.setattr(
        mod,
        "run_ramp_controlled_case",
        lambda scenario, _work: (
            calls.append(("run_case", scenario))
            or {
                "schema": mod.RAMP_CONTROLLED_CASE_OBSERVATION_SCHEMA,
                "formal_terminal": False,
            }
        ),
    )
    monkeypatch.setattr(
        mod,
        "load_contract",
        lambda _path: pytest.fail("raw modes must not load formal contract"),
    )
    monkeypatch.setattr(mod, "_release_ui_runtime_resources", lambda: None)

    replay_output = tmp_path / "replay.json"
    assert (
        mod.main(
            [
                "--action",
                "ramp-focused-replay-observe",
                "--identity",
                "source_ramp",
                "--scenario",
                str(tmp_path / "scenario.json"),
                "--output",
                str(replay_output),
            ]
        )
        == 0
    )
    case_output = tmp_path / "case.json"
    assert (
        mod.main(
            [
                "--action",
                "ramp-focused-case-observe",
                "--identity",
                "same_link_multi_fee",
                "--scenario",
                str(tmp_path / "controlled.json"),
                "--output",
                str(case_output),
            ]
        )
        == 0
    )

    assert json.loads(replay_output.read_text(encoding="utf-8")) == {
        "formal_terminal": False,
        "schema": mod.RAMP_REPLAY_OBSERVATION_SCHEMA,
    }
    assert json.loads(case_output.read_text(encoding="utf-8")) == {
        "formal_terminal": False,
        "schema": mod.RAMP_CONTROLLED_CASE_OBSERVATION_SCHEMA,
    }
    assert calls == [
        "load_replay",
        ("run_replay", focused),
        ("load_case", "same_link_multi_fee"),
        ("run_case", controlled),
    ]


def test_replay_runner_uses_qt_entry_and_two_client_snapshots_with_fakes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    fixture = mod.ImportFixture(
        "source_ramp",
        tmp_path / "download1.csv",
        "05f88bbc9a394442f4b34a0528cfc8fae74c7628bfe5694e5bcf657db565c3b6",
        "snapshot",
        "other_ramp",
    )
    fixture.path.write_text("fixture", encoding="utf-8")
    contract = mod.DriverContract(
        api_url="http://127.0.0.1:8089",
        org_id="org",
        project_id="project",
        authority_view_key="",
        offline_probe_view_key="",
        accounts=(
            mod.AccountSpec("host", "token-a", "session-a", "account-a"),
            mod.AccountSpec("second", "token-b", "session-b", "account-b"),
        ),
        imports={"source_ramp": fixture},
        sse_probe_mutations=(),
        timeout_seconds=30,
    )
    scenario = mod.RampFocusedScenario(
        driver=contract,
        staging_contract={},
    )
    snapshot = _controlled_snapshot(
        revision=7,
        count=3,
        marker="runner-replay",
    )
    recorded = {}
    closed = []
    quiesced = []
    timeout_contracts = []

    class Window:
        pass

    host = SimpleNamespace(window=Window(), close=lambda: closed.append("host"))
    second = SimpleNamespace(close=lambda: closed.append("second"))

    class Factory:
        def __init__(self, _app):
            self.calls = 0

        def build(self, **_kwargs):
            self.calls += 1
            return host if self.calls == 1 else second

        def close(self):
            closed.append("factory")

    class Instrumentation:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr(mod, "validate_import_fixture", lambda _fixture: None)
    monkeypatch.setattr(mod, "_qt_app", lambda: object())
    monkeypatch.setattr(mod, "DesktopFactory", Factory)
    monkeypatch.setattr(mod, "AuthorityInstrumentation", Instrumentation)
    monkeypatch.setattr(
        mod,
        "_quiesce_live_desktop_for_phase3_action",
        lambda desktop, *, error_code: quiesced.append(
            ("host" if desktop is host else "second", error_code)
        ),
    )
    monkeypatch.setattr(mod, "_ramp_revision_for_desktop", lambda _desktop: 7)
    monkeypatch.setattr(
        mod,
        "_second_client_ramp_readback",
        lambda _desktop, *, expected_revision: copy.deepcopy(snapshot),
    )
    monkeypatch.setattr(
        mod,
        "_record_import_callbacks",
        lambda _window, events: recorded.update(events=events),
    )
    monkeypatch.setattr(
        mod,
        "_authority_runtime_counters",
        lambda *_args, **_kwargs: _zero_authority_counters(mod),
    )

    class TimeoutContract:
        def __init__(self, timeout_seconds):
            self.timeout_seconds = timeout_seconds

        def __enter__(self):
            timeout_contracts.append(self.timeout_seconds)

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr(
        mod,
        "_phase3_source_import_timeout_contract",
        TimeoutContract,
    )

    def invoke(_window, _fixture):
        from PyQt6.QtWidgets import QMessageBox

        events = recorded["events"]
        events.append(
            {
                "event": "preview_ready",
                "payload": {
                    "run_id": "run",
                    "report": {
                        "identity_reconciliation": {
                            "reconciliation_plan_hash": "c" * 64,
                        }
                    },
                },
            }
        )
        QMessageBox.question(None, "confirm", "confirm")
        events.append(
            {
                "event": "confirmed",
                "payload": {
                    "business_changed": False,
                    "receipt_status": "audit_only",
                    "revision": 7,
                    "source_batch_id": "audit-batch",
                    "operation_id": "audit-operation",
                    "queued_jobs": [],
                    "ramp_reconciliation": {
                        "business_changed": False,
                        "receipt_status": "audit_only",
                        "reconciliation_plan_hash": "c" * 64,
                    },
                },
            }
        )

    monkeypatch.setattr(mod, "invoke_import_ui_entry", invoke)

    observation = mod.run_ramp_focused_replay(scenario, tmp_path)

    assert observation["confirm_facts"]["queued_job_count"] == 0
    assert observation["before_readback"] == observation["after_readback"]
    assert quiesced == [
        ("host", "ramp_replay_host_startup_worker_timeout"),
        ("second", "ramp_replay_second_startup_worker_timeout"),
    ]
    assert timeout_contracts == [30]
    assert closed == ["second", "host", "factory"]


def test_controlled_runner_quiesces_unrelated_startup_workers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    closed = []
    quiesced = []
    diagnostics_quiesced = []
    resources_released = []
    host = SimpleNamespace(close=lambda: closed.append("host"))
    second = SimpleNamespace(close=lambda: closed.append("second"))
    scenario = SimpleNamespace(
        driver=SimpleNamespace(
            accounts=(object(), object()),
            timeout_seconds=30,
        ),
        case=SimpleNamespace(case_id="controlled", steps=()),
        fixtures={},
    )

    class Factory:
        def __init__(self, _app):
            self.calls = 0

        def build(self, **_kwargs):
            self.calls += 1
            return host if self.calls == 1 else second

        def close(self):
            closed.append("factory")

    class Instrumentation:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr(mod, "_qt_app", lambda: object())
    monkeypatch.setattr(mod, "DesktopFactory", Factory)
    monkeypatch.setattr(mod, "AuthorityInstrumentation", Instrumentation)
    monkeypatch.setattr(
        mod,
        "_quiesce_phase3_diagnostic_threads",
        lambda *, timeout_seconds: diagnostics_quiesced.append(timeout_seconds),
    )
    monkeypatch.setattr(
        mod,
        "_release_ui_runtime_resources",
        lambda: resources_released.append(True),
    )
    monkeypatch.setattr(
        mod,
        "_quiesce_live_desktop_for_phase3_action",
        lambda desktop, *, error_code: quiesced.append(
            ("host" if desktop is host else "second", error_code)
        ),
    )
    monkeypatch.setattr(mod, "_ramp_revision_for_desktop", lambda _desktop: 0)
    monkeypatch.setattr(
        mod,
        "_second_client_ramp_readback",
        lambda _desktop, *, expected_revision: _controlled_snapshot(
            revision=expected_revision,
            count=0,
            marker="controlled-empty",
        ),
    )
    monkeypatch.setattr(
        mod,
        "_authority_runtime_counters",
        lambda *_args, **_kwargs: _zero_authority_counters(mod),
    )
    monkeypatch.setattr(
        mod,
        "build_ramp_controlled_case_observation",
        lambda **_kwargs: {"controlled": True},
    )

    assert mod.run_ramp_controlled_case(scenario, tmp_path) == {"controlled": True}
    assert quiesced == [
        ("host", "ramp_controlled_host_startup_worker_timeout"),
        ("second", "ramp_controlled_second_startup_worker_timeout"),
    ]
    assert closed == ["second", "host", "factory"]
    assert resources_released == [True]
    assert diagnostics_quiesced == [30]


def test_focused_runner_quiesces_startup_workers_before_projection_baseline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    quiesced: list[tuple[str, str]] = []
    closed: list[str] = []
    resources_released: list[bool] = []
    diagnostics_quiesced: list[float] = []
    fixture = mod.ImportFixture(
        "source_ramp",
        Path("download1.csv"),
        "05f88bbc9a394442f4b34a0528cfc8fae74c7628bfe5694e5bcf657db565c3b6",
        "snapshot",
        "other_ramp",
    )
    contract = SimpleNamespace(
        accounts=(object(), object()),
        imports={"source_ramp": fixture},
        project_id="B001",
        timeout_seconds=30,
    )
    scenario = SimpleNamespace(
        driver=contract,
        staging_contract={"contract_id": "phase3"},
    )

    class Desktop:
        def __init__(self, name: str) -> None:
            self.name = name
            self.app = SimpleNamespace(processEvents=lambda *_args: None)
            self.contract = contract
            self.window = SimpleNamespace(_v2_permission_snapshot_state="ready")

        def load_view(
            self,
            view_key: str,
            *,
            keep_change_listener: bool,
            reuse_inflight: bool,
            wait_timeout_seconds: float,
        ):
            assert self.name == "second"
            assert view_key == "cost_summary"
            assert keep_change_listener is True
            assert reuse_inflight is True
            assert wait_timeout_seconds == 120.0
            assert quiesced == []
            return object()

        def close(self) -> None:
            closed.append(self.name)

    second = Desktop("second")
    host = Desktop("host")

    class Factory:
        def __init__(self, _app) -> None:
            self._desktops = iter((second, host))
            self._build_count = 0

        def build(self, **kwargs):
            self._build_count += 1
            if self._build_count == 1:
                assert kwargs["authority_project_id"] == "__org__"
                assert kwargs["initial_selected_project_ids"] == ("B001",)
            return next(self._desktops)

        def close(self) -> None:
            closed.append("factory")

    class Instrumentation:
        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            return None

    monkeypatch.setattr(mod, "validate_import_fixture", lambda _fixture: None)
    monkeypatch.setattr(mod, "_qt_app", lambda: object())
    monkeypatch.setattr(mod, "DesktopFactory", Factory)
    monkeypatch.setattr(mod, "AuthorityInstrumentation", Instrumentation)

    class ProjectionObserver:
        def __init__(self, desktop) -> None:
            assert desktop is second

        def begin(self) -> None:
            assert quiesced == [
                ("host", "import_startup_worker_timeout"),
                ("host", "ramp_focused_host_startup_worker_timeout"),
            ]
            raise RuntimeError("projection-observer-probe")

        def close(self) -> None:
            return None

    monkeypatch.setattr(mod, "Phase3ProjectionObserver", ProjectionObserver)
    monkeypatch.setattr(
        mod,
        "_quiesce_live_desktop_for_phase3_action",
        lambda desktop, *, error_code: quiesced.append((desktop.name, error_code)),
    )
    monkeypatch.setattr(
        mod,
        "_release_ui_runtime_resources",
        lambda: resources_released.append(True),
    )
    monkeypatch.setattr(
        mod,
        "_quiesce_phase3_diagnostic_threads",
        lambda *, timeout_seconds: diagnostics_quiesced.append(timeout_seconds),
    )

    with pytest.raises(RuntimeError, match="projection-observer-probe"):
        mod.run_ramp_focused(scenario, tmp_path)

    assert closed == ["second", "host", "factory"]
    assert resources_released == [True]
    assert diagnostics_quiesced == [30]


def test_live_desktop_applies_initial_project_scope_after_runtime_configuration() -> None:
    mod = _load_module()
    source = inspect.getsource(mod.LiveDesktop.__init__)

    setting_at = source.index("SettingsDAO(self.db).set(SETTING_BUSINESS_API_URL")
    guard_at = source.index("self.db.enable_cloud_authority_write_guard()")
    configure_at = source.index("self.window._v2_configure_cloud_runtime(")
    initial_scope_at = source.index("self.window._v2_cloud_selected_project_ids = tuple(")
    show_at = source.index("self.window.show()")

    assert setting_at < guard_at < configure_at < initial_scope_at < show_at


def test_live_desktop_binds_loopback_facade_before_database_initialization() -> None:
    mod = _load_module()
    source = inspect.getsource(mod.LiveDesktop.__init__)

    facade_at = source.index("self.window._costflow_cloud = self.facade")
    database_at = source.index("self.window.ensure_db_only()")

    assert facade_at < database_at


def test_persisted_replay_uses_immutable_baseline_scope() -> None:
    mod = _load_module()
    source = inspect.getsource(mod._start_phase3_persisted_sse_replay)
    focused_source = inspect.getsource(mod._run_import)

    assert 'scope = getattr(baseline_snapshot, "scope", None)' in source
    assert "scope_project_ids != (clean_project_id,)" in source
    assert source.index("window._v2_cancel_cloud_change_listener()") < source.index(
        "_phase3_persisted_replay_cursor("
    )
    assert "keep_change_listener=focused_import_continuation is None" in focused_source
    delivery_source = inspect.getsource(mod._run_phase3_projection_delivery)
    assert "historical_job_ids=tuple(sorted(skipped_succeeded_job_ids))" in (delivery_source)
    assert "expected_job_ids=tuple(sorted(expected_ids))" in delivery_source


def test_focused_continuation_does_not_require_a_second_ui_entry() -> None:
    mod = _load_module()
    source = inspect.getsource(mod._run_import)

    initialized_at = source.index("entry_accepted = True")
    continuation_at = source.index("if focused_import_continuation is not None:")
    ui_entry_at = source.index("_record_import_callbacks(window, events)")

    assert initialized_at < continuation_at < ui_entry_at


def test_focused_runner_preserves_rejected_ui_diagnostic() -> None:
    mod = _load_module()
    source = inspect.getsource(mod._run_import)
    compact_source = "".join(source.split())

    assert "information_messages.append(str(text))" in compact_source
    assert "critical_messages.append(str(text))" in compact_source
    assert "ramp_focused_observer_critical:" in source
    assert "import_ui_critical:{import_type}" in source
    assert source.count('"critical",') == 2
    assert 'else "no_ui_diagnostic"' in source
    assert "import_ui_entry_rejected:{import_type}:{detail}" in source


def test_phase3_diagnostic_threads_are_joined_before_evidence_exit() -> None:
    mod = _load_module()
    release = threading.Event()
    worker = threading.Thread(
        target=release.wait,
        name="CostFlowCloudDiagnostics",
        daemon=True,
    )
    worker.start()
    timer = threading.Timer(0.05, release.set)
    timer.start()
    try:
        mod._quiesce_phase3_diagnostic_threads(timeout_seconds=1)
    finally:
        release.set()
        worker.join(1)
        timer.cancel()

    assert not worker.is_alive()


def test_controlled_runner_releases_desktops_before_qt_runtime_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    desktop_refs = []
    released_before_cleanup = []
    scenario = SimpleNamespace(
        driver=SimpleNamespace(
            accounts=(object(), object()),
            timeout_seconds=30,
        ),
        case=SimpleNamespace(case_id="controlled", steps=()),
        fixtures={},
    )

    class Desktop:
        def close(self):
            return None

    class Factory:
        def __init__(self, _app):
            return None

        def build(self, **_kwargs):
            desktop = Desktop()
            desktop_refs.append(weakref.ref(desktop))
            return desktop

        def close(self):
            return None

    class Instrumentation:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    monkeypatch.setattr(mod, "_qt_app", lambda: object())
    monkeypatch.setattr(mod, "DesktopFactory", Factory)
    monkeypatch.setattr(mod, "AuthorityInstrumentation", Instrumentation)
    monkeypatch.setattr(
        mod,
        "_quiesce_live_desktop_for_phase3_action",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(mod, "_ramp_revision_for_desktop", lambda _desktop: 0)
    monkeypatch.setattr(
        mod,
        "_second_client_ramp_readback",
        lambda _desktop, *, expected_revision: _controlled_snapshot(
            revision=expected_revision,
            count=0,
            marker="controlled-empty",
        ),
    )
    monkeypatch.setattr(
        mod,
        "_authority_runtime_counters",
        lambda *_args, **_kwargs: _zero_authority_counters(mod),
    )
    monkeypatch.setattr(
        mod,
        "build_ramp_controlled_case_observation",
        lambda **_kwargs: {"controlled": True},
    )
    monkeypatch.setattr(
        mod,
        "_quiesce_phase3_diagnostic_threads",
        lambda **_kwargs: None,
    )

    def release_resources():
        gc.collect()
        released_before_cleanup.append([reference() is None for reference in desktop_refs])

    monkeypatch.setattr(mod, "_release_ui_runtime_resources", release_resources)

    assert mod.run_ramp_controlled_case(scenario, tmp_path) == {"controlled": True}
    assert released_before_cleanup == [[True, True]]


def test_ramp_qt_entry_preserves_sanitized_worker_failure_code() -> None:
    mod = _load_module()
    fixture = mod.ImportFixture(
        "source_ramp",
        Path("download1.csv"),
        "05f88bbc9a394442f4b34a0528cfc8fae74c7628bfe5694e5bcf657db565c3b6",
        "snapshot",
        "other_ramp",
    )
    failure = RuntimeError("must not appear in evidence")
    failure.code = "network_error"
    worker = SimpleNamespace(failure=failure)

    class Window:
        _manual_source_import_worker = worker

        def _choose_ramp_form(self):
            return ""

        def _import_source_artifact_manual(self, _source_key):
            return False

    with pytest.raises(
        mod.RuntimeEvidenceError,
        match=r"^ramp_import_worker_failed:network_error$",
    ):
        mod._invoke_ramp_ui_entry_result(Window(), fixture)


def test_controlled_qt_step_binds_input_and_code_owned_expectation_with_fakes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    spec = mod._ramp_controlled_case("same_link_multi_fee").steps[0]
    fixture = mod.ImportFixture(
        "source_ramp",
        tmp_path / "same-link.csv",
        "a" * 64,
        "snapshot",
        "other_ramp",
    )
    fixture.path.write_text("fixture", encoding="utf-8")
    before = _controlled_snapshot(revision=0, count=0, marker="step-before")
    after = _controlled_snapshot(revision=1, count=2, marker="step-after")
    recorded = {}

    class Window:
        def _build_flow_source_import_adapter(self):
            return True, object(), None

        def _choose_ramp_ambiguity_resolutions(self, *_args, **_kwargs):
            return None

    host = SimpleNamespace(window=Window())
    second = object()
    revisions = iter((0, 1))
    readbacks = iter((before, after))
    monkeypatch.setattr(
        mod,
        "_ramp_revision_for_desktop",
        lambda _desktop: next(revisions),
    )
    monkeypatch.setattr(
        mod,
        "_second_client_ramp_readback",
        lambda _desktop, *, expected_revision: copy.deepcopy(next(readbacks)),
    )
    monkeypatch.setattr(
        mod,
        "_controlled_source_callback_capture",
        lambda _window, events: (
            recorded.update(events=events)
            or {
                "preview": object(),
                "confirmed": object(),
                "cancelled": object(),
                "failed": object(),
            }
        ),
    )
    monkeypatch.setattr(
        mod,
        "_restore_controlled_source_callbacks",
        lambda *_args, **_kwargs: None,
    )

    preview_reconciliation = {
        "exact_existing_count": 0,
        "new_count": 2,
        "amount_only_change_count": 0,
        "content_change_count": 0,
        "retire_count": 0,
        "reactivate_count": 0,
        "ambiguous_matches": [],
        "confirm_allowed": True,
        "business_changed": True,
        "receipt_status": "applied",
        "resolved_ambiguities": [],
        "duplicate_multiset": [],
        "manual_overlay_impacts": [],
        "reconciliation_plan_hash": "c" * 64,
    }
    confirm_reconciliation = {
        "counts": {"new": 2},
        "confirm_allowed": True,
        "business_changed": True,
        "receipt_status": "applied",
        "ambiguous_matches": [],
        "resolved_ambiguities": [],
        "duplicate_multiset": [],
        "manual_overlay_impacts": [],
        "reconciliation_plan_hash": "c" * 64,
    }

    def invoke(_window, _fixture):
        from PyQt6.QtWidgets import QMessageBox

        QMessageBox.critical(None, "Controlled import", "controlled critical")
        recorded["events"].extend(
            [
                {
                    "event": "preview_ready",
                    "payload": {"report": {"identity_reconciliation": preview_reconciliation}},
                },
                {"event": "confirm_submitted", "run_id": "run"},
                {
                    "event": "confirmed",
                    "payload": {
                        "business_changed": True,
                        "receipt_status": "applied",
                        "revision": 1,
                        "source_batch_id": "batch",
                        "operation_id": "operation",
                        "queued_jobs": [{"job_id": "job"}],
                        "ramp_reconciliation": confirm_reconciliation,
                        "authoritative_readback": {
                            "collection_active_count": 2,
                            "collection_snapshot_hash": after["collection_snapshot_hash"],
                            "form_active_counts": {"other_ramp": 2},
                        },
                    },
                },
            ]
        )
        return True

    monkeypatch.setattr(mod, "_invoke_ramp_ui_entry_result", invoke)

    raw = mod._run_controlled_ramp_step(
        host=host,
        second=second,
        fixture=fixture,
        spec=spec,
    )

    assert raw["input_file"] == {
        "path": str(fixture.path),
        "sha256": fixture.sha256,
        "form_key": "other_ramp",
    }
    assert raw["setup_errors"] == []
    assert raw["critical_messages"] == ["controlled critical"]
    assert (
        mod.evaluate_ramp_controlled_step(
            spec,
            raw,
        )["expectations_satisfied"]
        is True
    )


def test_formal_import_mode_does_not_call_new_ramp_raw_loaders(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_module()
    monkeypatch.setattr(mod, "load_contract", lambda _path: object())
    monkeypatch.setattr(
        mod,
        "_runtime_binding",
        lambda _path: {"commit": "a" * 40, "tree": "b" * 40},
    )
    monkeypatch.setattr(
        mod,
        "run_import",
        lambda *_args, **_kwargs: {"schema": "formal", "ready": True},
    )
    monkeypatch.setattr(
        mod,
        "load_ramp_focused_scenario",
        lambda _path: pytest.fail("formal mode called replay loader"),
    )
    monkeypatch.setattr(
        mod,
        "load_ramp_controlled_case_scenario",
        lambda *_args, **_kwargs: pytest.fail("formal mode called controlled loader"),
    )
    monkeypatch.setattr(mod, "_release_ui_runtime_resources", lambda: None)
    output = tmp_path / "formal.json"

    assert (
        mod.main(
            [
                "--action",
                "import",
                "--identity",
                "source_ramp",
                "--scenario",
                str(tmp_path / "formal-scenario.json"),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema"] == "formal"
    assert payload["runtime_binding"]["commit"] == "a" * 40


def test_drop_first_adapter_forwards_real_events_but_drops_exactly_one() -> None:
    mod = _load_module()

    class Adapter:
        marker = "real-adapter"

        def stream_scope_changes(self, scope, *, last_event_id, stop_event=None):
            assert scope == "scope"
            assert last_event_id == 10
            assert stop_event == "stop"
            yield "event-11"
            yield "event-12"

    adapter = mod.DropFirstEventAdapter(Adapter())

    assert list(adapter.stream_scope_changes("scope", last_event_id=10, stop_event="stop")) == [
        "event-12"
    ]
    assert adapter.dropped == "event-11"
    assert adapter.marker == "real-adapter"


def test_drop_first_adapter_skips_dropped_sequence_after_single_event_reconnect() -> None:
    mod = _load_module()

    class Event:
        def __init__(self, sequence: int) -> None:
            self.sequence = sequence

    calls: list[int] = []

    class Adapter:
        def stream_scope_changes(self, _scope, *, last_event_id, stop_event=None):
            del stop_event
            calls.append(last_event_id)
            yield Event(last_event_id + 1)

    adapter = mod.DropFirstEventAdapter(Adapter())

    assert list(adapter.stream_scope_changes("scope", last_event_id=10)) == []
    replay = list(adapter.stream_scope_changes("scope", last_event_id=10))

    assert [event.sequence for event in replay] == [12]
    assert adapter.dropped.sequence == 11
    assert calls == [10, 11]


def test_offline_edit_counter_is_true_only_when_ui_accepts_or_starts_work() -> None:
    mod = _load_module()
    before = object()

    assert mod.offline_edit_was_enabled(False, before, before) is False
    assert mod.offline_edit_was_enabled(None, before, before) is False
    assert mod.offline_edit_was_enabled(True, before, before) is True
    assert mod.offline_edit_was_enabled(False, before, object()) is True

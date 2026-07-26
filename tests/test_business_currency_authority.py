from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from business_api.currency import (
    BASE_CURRENCY,
    CurrencyAuthorityError,
    normalize_currency,
    normalize_currency_mapping,
)
from business_api.file_imports import _parsed
from business_api.financial_consistency import (
    build_financial_contract,
    validate_financial_contract,
)
from business_api.models import MutationDryRunRequest, SourceImportRequest
from business_api.postgres_repository import _flow_raw_json_payload
from business_api.source_data_read import _source_data_row


def test_missing_and_explicit_usd_inherit_one_authoritative_currency() -> None:
    assert BASE_CURRENCY == "USD"
    assert normalize_currency(None) == "USD"
    assert normalize_currency("") == "USD"
    assert normalize_currency("USD") == "USD"
    assert normalize_currency_mapping({"amount": "12.50"}) == {
        "amount": "12.50",
        "currency": "USD",
    }


@pytest.mark.parametrize("currency", ["EUR", "CAD", "UNSPECIFIED", "usd"])
def test_non_authoritative_currency_fails_closed_with_diagnostic_value(currency: str) -> None:
    with pytest.raises(CurrencyAuthorityError, match=currency):
        normalize_currency(currency)


def test_source_import_and_typed_mutation_reject_non_usd_before_database_io() -> None:
    inherited = SourceImportRequest(
        source_kind="source_rows",
        source_key="ramp",
        base_revision=0,
        import_mode="snapshot",
        form_key="other_ramp",
        snapshot_mode="complete_form",
        identity_version="ramp.identity.v2",
        rows=[{"record_key": "ramp:1", "amount": "10"}],
    )
    assert inherited.rows[0]["currency"] == "USD"

    explicit = inherited.model_copy(
        update={"rows": [{"record_key": "ramp:2", "amount": "20", "currency": "USD"}]}
    )
    assert explicit.rows[0]["currency"] == "USD"

    with pytest.raises(ValidationError, match="unsupported_currency.*EUR"):
        SourceImportRequest(
            source_kind="source_rows",
            source_key="ramp",
            base_revision=0,
            import_mode="snapshot",
            form_key="other_ramp",
            snapshot_mode="complete_form",
            identity_version="ramp.identity.v2",
            rows=[{"record_key": "ramp:3", "amount": "30", "currency": "EUR"}],
        )
    with pytest.raises(ValidationError, match="unsupported_currency.*CAD"):
        MutationDryRunRequest(
            operation="upsert",
            entity_type="off_process_cost",
            entity_id="off-1",
            payload={"amount": "5", "currency": "CAD"},
            client_mutation_id="currency-reject",
        )


def test_source_raw_json_job_input_and_readback_are_usd() -> None:
    raw_json = _flow_raw_json_payload({}, {"record_key": "ramp:1", "amount": "10"})
    assert raw_json["currency"] == "USD"

    rendered = _source_data_row(
        {
            "source_key": "ramp",
            "record_key": "ramp:1",
            "amount": "10",
            "raw_json": raw_json,
            "recognition_rows": [],
            "content_hash": "a" * 64,
            "revision": 2,
            "fingerprint_revision": 3,
        },
        projection_revision=4,
    )
    assert rendered["currency"] == "USD"
    assert rendered["canonical_fields"]["currency"] == "USD"


def test_financial_contract_binds_usd_into_identity_and_rejects_tampering() -> None:
    contract = build_financial_contract(
        [
            {
                "project_id": "project-1",
                "output_revision": 7,
                "values": {"summary_budget_amount": 10},
            }
        ],
        scope_key="project-1",
    )
    assert contract["currency"] == "USD"
    assert validate_financial_contract(contract) == contract

    tampered = dict(contract, currency="EUR")
    with pytest.raises(ValueError, match="currency"):
        validate_financial_contract(tampered)


def test_usd_authority_adds_no_schema_or_split_leaf_currency_column() -> None:
    assert not Path("business_api/sql/038_organization_base_currency.sql").exists()
    schema_sql = "\n".join(
        path.read_text(encoding="utf-8").lower()
        for path in sorted(Path("business_api/sql").glob("*.sql"))
    )
    assert "base_currency" not in schema_sql
    assert "add column currency" not in schema_sql
    assert (
        "currency"
        not in Path("business_api/sql/027_flow_projection_leaf_rows.sql")
        .read_text(encoding="utf-8")
        .lower()
    )


def test_currency_mapping_normalizes_nested_raw_json_without_hiding_foreign_currency() -> None:
    normalized = normalize_currency_mapping(
        {"record_key": "speed:1", "raw_json": json.dumps({"amount": 1})}
    )
    assert normalized["currency"] == "USD"

    with pytest.raises(CurrencyAuthorityError, match="unsupported_currency.*EUR"):
        normalize_currency_mapping(
            {"record_key": "speed:2", "raw_json": {"amount": 1, "currency": "EUR"}}
        )


def test_non_monetary_master_import_identity_is_unchanged_by_org_currency() -> None:
    row = {"project_id": "project-1", "project_name": "One"}

    parsed = _parsed("project_master", "projects.xlsx", [row])

    assert parsed.rows == [row]
    assert "currency" not in parsed.rows[0]


def test_non_monetary_import_still_rejects_an_explicit_foreign_currency() -> None:
    with pytest.raises(CurrencyAuthorityError, match="unsupported_currency.*EUR"):
        _parsed(
            "project_master",
            "projects.xlsx",
            [{"project_id": "project-1", "currency": "EUR"}],
        )

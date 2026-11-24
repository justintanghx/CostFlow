"""SFH scheduling stays opt-in; Payment/Speed runtime remains excluded."""

import asyncio
from types import SimpleNamespace

import pytest

from business_api.file_imports import apply_business_file_import
from business_api.original_form_refresh import refresh_original_forms
from tests.test_source_contract_recovery_entry import app_with_repository


def test_default_off_sfh_and_excluded_original_form_routes(monkeypatch):
    monkeypatch.delenv("BUSINESS_API_SOURCE_CONTRACT_RUNTIME_ENABLED", raising=False)
    monkeypatch.setenv("BUSINESS_API_ORIGINAL_FORM_RUNTIME_ENABLED", "1")
    app = app_with_repository()
    paths = set(app.openapi()["paths"])
    assert "/imports/contracts/rebuilds/{rebuild_id}" in paths
    assert "/contracts/{contract_id}/proposals/resolve" in paths
    assert not any("nightly" in path or path.startswith("/api-sources/sfh-contracts") for path in paths)


def test_unbound_scheduled_contract_argument_is_rejected_before_work():
    parsed = SimpleNamespace(import_type="contract_ledger", source_kind="verified_lark_contract_capture", source_metadata={"mode": "upsert"})
    with pytest.raises(ValueError, match="scheduled_authorization_denied"):
        asyncio.run(apply_business_file_import(
            None, parsed, user=None, impact=None, operation_id="test", diagnostics_id="test",
            scheduled_contract_import=object()))


def test_unreleased_scheduled_original_forms_rejected_before_work():
    with pytest.raises(ValueError, match="scheduled_original_form_refresh_not_enabled"):
        asyncio.run(refresh_original_forms(
            None, user=None, session_id="", source_key="payment_lark", record_keys=["one"],
            begin_key="test", impact=None, operation_id="test", diagnostics_id="test",
            scheduled_original_forms=object()))


def test_sfh_flag_requires_real_durable_backend(monkeypatch):
    monkeypatch.setenv("BUSINESS_API_SOURCE_CONTRACT_RUNTIME_ENABLED", "1")
    with pytest.raises(RuntimeError, match="backend_source_import_binding_required"):
        app_with_repository()

"""The ordinary contract closure must not activate the excluded scheduler."""

import asyncio
from types import SimpleNamespace

import pytest

from business_api.file_imports import apply_business_file_import
from business_api.original_form_refresh import refresh_original_forms
from tests.test_source_contract_recovery_entry import app_with_repository


def test_scheduler_flags_do_not_install_unreleased_routes(monkeypatch):
    monkeypatch.setenv("BUSINESS_API_SOURCE_CONTRACT_RUNTIME_ENABLED", "1")
    monkeypatch.setenv("BUSINESS_API_ORIGINAL_FORM_RUNTIME_ENABLED", "1")
    app = app_with_repository()
    paths = set(app.openapi()["paths"])
    assert "/imports/contracts/rebuilds/{rebuild_id}" in paths
    assert "/contracts/{contract_id}/proposals/resolve" in paths
    assert not any("nightly" in path or path.startswith("/api-sources/sfh-contracts") for path in paths)


def test_unreleased_scheduled_contract_argument_is_rejected_before_work():
    parsed = SimpleNamespace(import_type="contract_ledger", source_kind="verified_lark_contract_capture")
    with pytest.raises(ValueError, match="scheduled_import_not_enabled"):
        asyncio.run(apply_business_file_import(
            None, parsed, user=None, impact=None, operation_id="test", diagnostics_id="test",
            scheduled_contract_import=object()))


def test_unreleased_scheduled_original_forms_rejected_before_work():
    with pytest.raises(ValueError, match="scheduled_original_form_refresh_not_enabled"):
        asyncio.run(refresh_original_forms(
            None, user=None, session_id="", source_key="payment_lark", record_keys=["one"],
            begin_key="test", impact=None, operation_id="test", diagnostics_id="test",
            scheduled_original_forms=object()))

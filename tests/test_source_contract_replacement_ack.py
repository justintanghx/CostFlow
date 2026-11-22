import asyncio
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from business_api.file_imports import ParsedImportFile
from business_api.models import UserContext
from business_api.secure_file_imports import ImportRequest, SecureImportService


OWNER = UserContext(user_id="synthetic-owner", role="admin", org_id="local")
REQUEST = ImportRequest("contract_ledger", "fixture.json", "local", base_revision=1)
ACK = dict(mode="replace_all_recoverable", operation_scope="organization",
           source_kind="verified_lark_contract_capture", source_key="sfh_contracts",
           source_hash="1" * 64, expected_ledger_hash="2" * 64, base_revision=1)


def _parsed(mode="replace_all_recoverable", *, reset=False):
    metadata = {"mode": mode, "operation_scope": "organization",
                "source_hash": ACK["source_hash"], "expected_ledger_hash": ACK["expected_ledger_hash"]}
    if reset:
        metadata["historical_contract_reset"] = {}
    return ParsedImportFile(import_type="contract_ledger", entity_type="contract_ledger",
                            source_kind=ACK["source_kind"], source_key=ACK["source_key"],
                            source_metadata=metadata)


@pytest.mark.parametrize("mode", ["replace_all_recoverable", "upsert", "excel"])
def test_preview_labels_organization_replacement_only(mode):
    service = object.__new__(SecureImportService)
    report = asyncio.run(service._preview_report(
        request=REQUEST, payload=b"synthetic",
        parsed=(_parsed(mode) if mode != "excel" else ParsedImportFile(
            import_type="contract_ledger", entity_type="contract_ledger")),
    ))
    if mode == "replace_all_recoverable":
        assert report["source_contract_replacement"] == ACK
        assert report["import_mode"] == mode
    else:
        assert report["import_mode"] == "incremental"
        assert "source_contract_replacement" not in report


@pytest.mark.parametrize("supplied", [None, {}, dict(ACK, source_hash="3" * 64),
    dict(ACK, expected_ledger_hash="3" * 64), dict(ACK, base_revision=True),
    dict(ACK, base_revision=2), dict(ACK, operation_scope="source"),
    dict(ACK, extra=True)])
def test_legacy_or_mismatched_ack_does_not_reach_claim(monkeypatch, supplied):
    result, calls = _try_confirm(monkeypatch, supplied, error="ack_required")
    assert result is None
    assert calls == ["authorize"]


@pytest.mark.parametrize("mode,supplied", [
    ("replace_all_recoverable", ACK), ("upsert", None), ("excel", None),
])
def test_exact_organisation_ack_and_normal_legacy_requests_reach_existing_claim(
    monkeypatch, mode, supplied,
):
    result, calls = _try_confirm(monkeypatch, supplied, mode=mode)
    assert result == {"terminal": True}
    assert calls == ["authorize", "claim"]


def test_replacement_ack_does_not_authorize_historical_reset(monkeypatch):
    result, calls = _try_confirm(monkeypatch, ACK, reset=True, error="historical_reset")
    assert result is None
    assert calls == []


def _try_confirm(monkeypatch, supplied, *, mode="replace_all_recoverable", reset=False, error=""):
    from business_api import secure_file_imports as module

    service = object.__new__(SecureImportService)
    service._org_id = "local"
    calls = []

    async def load(run_id, *, org_id, user_id):
        assert (run_id, org_id, user_id) == ("synthetic-run", OWNER.org_id, OWNER.user_id)
        parsed = (_parsed(mode, reset=reset) if mode != "excel" else
                  ParsedImportFile(import_type="contract_ledger", entity_type="contract_ledger"))
        # Legacy report does not contain the new binding. Derive from server-owned
        # parsed state, never a report supplied by the client.
        return {"parsed_state": asdict(parsed), "preview_report": {}}

    async def claim_confirmation(**kwargs):
        assert kwargs == {"run_id": "synthetic-run", "token": "synthetic-preview",
                          "base_revision": 1, "org_id": OWNER.org_id, "user_id": OWNER.user_id}
        calls.append("claim")
        return {"status": "succeeded", "result": {"terminal": True}}

    async def authorize(*, user, request):
        assert user == OWNER and request == REQUEST
        calls.append("authorize")

    monkeypatch.setattr(module, "_request_from_durable", lambda row: REQUEST)
    service._durable_lifecycle = SimpleNamespace(load=load, claim_confirmation=claim_confirmation)
    service.authorize = authorize
    confirm = service.confirm(run_id="synthetic-run", token="synthetic-preview", base_revision=1,
                               user=OWNER, org_id=OWNER.org_id, apply=lambda: None,
                               source_contract_replacement=supplied)
    if error:
        with pytest.raises(ValueError, match=error):
            asyncio.run(confirm)
        return None, calls
    return asyncio.run(confirm), calls

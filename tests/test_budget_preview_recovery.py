"""Interrupted budget validation resumes its owned preview, never business apply."""
import asyncio
import hashlib
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from business_api.file_imports import ParsedImportFile
from business_api.secure_file_imports import ImportRequest, SecureImportService
from costflow.services.raw_file_import_client import (
    RawFileImportClient,
    RawFileImportWorker,
    RawImportFailed,
    RawImportRequest,
)


def request():
    return ImportRequest(import_type="project_budget", filename="original.xlsx", org_id="org",
                         actor_session_id="active", idempotency_key="original-key", base_revision=7)


class Store:
    def __init__(self, payload=b"", busy=False):
        self.payload = b"synthetic original budget bytes"
        self.busy = busy
        self.row = dict(run_id="original-run", status="validating", org_id="org", user_id="owner",
                        file_hash=hashlib.sha256(self.payload).hexdigest(), file_bytes=len(self.payload),
                        preview_metadata={"request": asdict(request())}, upload_payload=payload,
                        parsed_state={}, preview_report={}, result=None, apply_attempt_count=0)

    async def find_idempotent_preview(self, **_kwargs):
        return deepcopy(self.row)

    @asynccontextmanager
    async def validation_guard(self, **_kwargs):
        yield None if self.busy else object()

    async def load(self, *_args, **_kwargs):
        return deepcopy(self.row)

    async def retain_validation_input(self, **kwargs):
        self.row["upload_payload"] = kwargs["upload_payload"]
        return deepcopy(self.row)

    async def complete_reserved_preview(self, **kwargs):
        self.row.update(status="awaiting_confirmation", preview_metadata=kwargs["preview_metadata"],
                        parsed_state=kwargs["parsed_state"], preview_report=kwargs["preview_report"])
        return deepcopy(self.row)

    async def fail_reserved_preview(self, **_kwargs):
        pytest.fail("synthetic valid recovery must not fail")


class Service(SecureImportService):
    async def authorize(self, *, user, request):
        assert user.user_id == "owner" and request.org_id == "org"

    async def _preview_report(self, **_kwargs):
        return {"rows": 1}


def test_legacy_budget_preview_requires_original_file_without_changing_its_record():
    store = Store()
    before = deepcopy(store.row)
    service = Service(repository=object(), org_id="org", lifecycle_store=store)
    result = asyncio.run(service.resume_preview(user=SimpleNamespace(user_id="owner"), request=request()))
    assert result["status"] == "validating"
    assert result["recovery"] == "file_required"
    assert result["file_hash"] == before["file_hash"]
    assert store.row == before


def test_resume_validating_budget_rebuilds_only_preview_from_durable_bytes(monkeypatch):
    store = Store(payload=b"synthetic original budget bytes")
    seen = []

    def parse(**kwargs):
        from pathlib import Path
        seen.append(Path(kwargs["upload_path"]).read_bytes())
        return ParsedImportFile(import_type="project_budget", entity_type="project_budget_version")

    monkeypatch.setattr("business_api.secure_file_imports.parse_import_path", parse)
    service = Service(repository=object(), org_id="org", lifecycle_store=store)
    result = asyncio.run(service.resume_preview(user=SimpleNamespace(user_id="owner"), request=request()))
    assert result["status"] == "awaiting_confirmation" and result["preview_token"]
    assert seen == [store.payload]
    assert store.row["run_id"] == "original-run" and store.row["apply_attempt_count"] == 0
    assert store.row["preview_metadata"]["request"] == asdict(request())


def test_live_validation_is_not_reparsed_or_replaced():
    store = Store(payload=b"synthetic original budget bytes", busy=True)
    before = deepcopy(store.row)
    service = Service(repository=object(), org_id="org", lifecycle_store=store)
    result = asyncio.run(service.resume_preview(user=SimpleNamespace(user_id="owner"), request=request()))
    assert result["status"] == "validating" and "recovery" not in result
    assert store.row == before


@pytest.mark.parametrize("changed", [False, True])
def test_explicit_budget_retry_supplies_same_file_and_key_before_confirmation(tmp_path, changed):
    import json
    payload = b"synthetic original budget bytes"
    path = tmp_path / "original.xlsx"
    path.write_bytes(b"a different workbook" if changed else payload)
    seen = []

    def transport(method, url, headers, chunks, timeout):
        seen.append((url, headers["Idempotency-Key"], b"".join(chunks)))
        if url.endswith("/resume"):
            response = {"status": "validating", "run_id": "original-run", "recovery": "file_required",
                        "file_hash": hashlib.sha256(payload).hexdigest(), "file_bytes": len(payload)}
        else:
            response = {"status": "awaiting_confirmation", "run_id": "original-run", "preview_token": "synthetic-token"}
        return 200, json.dumps(response).encode()

    raw = RawImportRequest(import_type="project_budget", file_path=str(path), org_id="org",
                           actor_session_id="active", idempotency_key="original-key", base_revision=7)
    client = RawFileImportClient(base_url="https://synthetic.invalid", token_provider=lambda: "synthetic", transport=transport)
    worker = RawFileImportWorker(client, raw, resume_existing=True)
    if changed:
        with pytest.raises(RawImportFailed) as failure:
            worker.preview()
        assert failure.value.code == "preview_file_mismatch"
        assert len(seen) == 1
        return
    result = worker.preview()
    assert result["run_id"] == "original-run" and result["status"] == "awaiting_confirmation"
    assert [item[1] for item in seen] == ["original-key", "original-key"]
    assert seen[1][2] == payload and all(not item[0].endswith("/confirm") for item in seen)


@pytest.mark.parametrize("uncertain", [{"apply_attempt_count": 1}, {"confirmed_at": "synthetic-time"}, {"result": {"applied": True}}])
def test_uncertain_apply_is_never_restarted_as_validation(uncertain):
    from business_api.secure_file_imports import ImportConflictError
    store = Store(payload=b"synthetic original budget bytes")
    store.row.update(uncertain)
    before = deepcopy(store.row)
    service = Service(repository=object(), org_id="org", lifecycle_store=store)
    with pytest.raises(ImportConflictError, match="uncertain"):
        asyncio.run(service.resume_preview(user=SimpleNamespace(user_id="owner"), request=request()))
    assert store.row == before


@pytest.mark.parametrize("language", ["zh", "en"])
def test_required_file_hint_is_localized_and_does_not_show_raw_error(language):
    from costflow.services.i18n import current_language

    previous_language = current_language()
    from costflow.app.controllers.refresh import _render_source_import_failure
    from costflow.services.i18n import set_language, t
    set_language(language)
    try:
        text = _render_source_import_failure({"code": "preview_file_required", "diagnostics_id": "synthetic-id"})
        assert t("import.failed.budget_original_file") in text
        assert "synthetic-id" in text
    finally:
        set_language(previous_language)

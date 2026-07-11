from __future__ import annotations

import asyncio
from io import BytesIO

import pytest
from openpyxl import Workbook

from business_api.models import ImpactRule, SourceImportRequest, UserContext
from business_api.repository import InMemoryBusinessRepository
from business_api.secure_file_imports import (
    ImportAuthorizationError,
    ImportRequest,
    SecureImportService,
)
from costflow.constants import SOURCE_SPEED_LARK
from costflow.integrations.source_ingestion import SOURCE_TO_EXPECTED_SHEETS


class _UnreadableStream:
    def read(self, size: int = -1) -> bytes:
        raise AssertionError("unauthorized request must not read upload bytes")


def _speed_upload() -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)
    for index, sheet_name in enumerate(SOURCE_TO_EXPECTED_SHEETS[SOURCE_SPEED_LARK]):
        sheet = workbook.create_sheet(sheet_name)
        sheet.append(["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)])
        if index == 0:
            sheet.append(["REQ-1", "Approved"] + [""] * 127)
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _request(*, key: str = "import-1", revision: int = 0) -> ImportRequest:
    return ImportRequest(
        import_type="source_speed_lark",
        filename="speed.xlsx",
        org_id="org-1",
        actor_session_id="session-1",
        idempotency_key=key,
        base_revision=revision,
    )


async def _apply(parsed, run):
    return {"run_id": run.run_id, "rows": len(parsed.rows), "hash": run.file_hash}


def _source_apply(repository: InMemoryBusinessRepository, user: UserContext):
    async def apply(parsed, run):
        response = await repository.import_source(
            SourceImportRequest(
                source_kind=parsed.source_kind,
                source_key=parsed.source_key,
                base_revision=0,
                client_import_id=run.request.idempotency_key,
                actor_session_id=run.request.actor_session_id,
                idempotency_key=run.request.idempotency_key,
                source_detail=parsed.source_detail,
                source_columns=parsed.source_columns,
                matched_columns=parsed.matched_columns,
                rows=parsed.rows,
                rows_skipped=parsed.rows_skipped,
            ),
            user=user,
            impact=ImpactRule(
                operation="import",
                entity_type="source_rows",
                direct_tables=["source_transactions"],
                read_models=[],
                compute_jobs=[],
                cache_scopes=[],
            ),
            operation_id="op-1",
            diagnostics_id="diag-1",
        )
        return response.model_dump()

    return apply


def test_secure_import_golden_parse_apply_and_idempotency() -> None:
    asyncio.run(_golden_parse_apply_and_idempotency())


async def _golden_parse_apply_and_idempotency() -> None:
    repository = InMemoryBusinessRepository()
    service = SecureImportService(repository=repository, org_id="org-1")
    user = UserContext(user_id="u1", role="editor")

    payload = _speed_upload()
    apply = _source_apply(repository, user)
    first = await service.process_bytes(user=user, request=_request(), data=payload, apply=apply)
    duplicate = await service.process_bytes(user=user, request=_request(), data=payload, apply=apply)

    assert first["rows_imported"] == 1
    assert duplicate == first
    assert len(repository.source_imports) == 1
    run = next(iter(service._runs.runs.values()))
    assert run.status == "succeeded"
    assert run.parser_version
    assert len(run.file_hash) == 64


def test_secure_import_denies_before_reading_bytes() -> None:
    asyncio.run(_denies_before_reading_bytes())


async def _denies_before_reading_bytes() -> None:
    service = SecureImportService(repository=InMemoryBusinessRepository(), org_id="org-1")
    user = UserContext(user_id="u1", role="guest")

    with pytest.raises(ImportAuthorizationError):
        await service.process(user=user, request=_request(), stream=_UnreadableStream(), apply=_apply)


def test_secure_import_rejects_oversize_and_parser_failure_without_success() -> None:
    asyncio.run(_rejects_oversize_and_parser_failure_without_success())


async def _rejects_oversize_and_parser_failure_without_success() -> None:
    service = SecureImportService(repository=InMemoryBusinessRepository(), org_id="org-1", max_bytes=4)
    user = UserContext(user_id="u1", role="editor")
    with pytest.raises(ValueError, match="exceeds 50 MB"):
        await service.process_bytes(user=user, request=_request(key="large"), data=b"12345", apply=_apply)
    assert not service._runs.runs

    service = SecureImportService(repository=InMemoryBusinessRepository(), org_id="org-1")
    with pytest.raises(RuntimeError):
        await service.process_bytes(user=user, request=_request(key="bad"), data=b"not-an-xlsx", apply=_apply)
    run = next(iter(service._runs.runs.values()))
    assert run.status == "failed"
    assert run.result is None

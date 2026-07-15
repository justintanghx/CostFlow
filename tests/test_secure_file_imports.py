from __future__ import annotations

import asyncio
from io import BytesIO

import pytest
from openpyxl import Workbook

from business_api.file_imports import (
    BUSINESS_IMPORT_ENTITY_TYPES,
    SOURCE_IMPORT_TYPES,
    ParsedImportFile,
    apply_business_file_import,
)
from business_api.models import ImpactRule, SourceImportRequest, UserContext
from business_api.repository import InMemoryBusinessRepository
from business_api.secure_file_imports import (
    IMPORT_MANIFEST,
    POLICY_REQUIRED_IMPORT_TYPES,
    ImportAuthorizationError,
    ImportConflictError,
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


def _request_for(import_type: str, *, key: str = "import-1", revision: int = 0) -> ImportRequest:
    return ImportRequest(
        import_type=import_type,
        filename="fixture.xlsx",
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
                import_mode=run.request.import_mode,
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


async def _chunks(payload: bytes):
    yield payload


def test_secure_import_golden_parse_apply_and_idempotency() -> None:
    asyncio.run(_golden_parse_apply_and_idempotency())


def test_csv_snapshot_preview_reports_identity_reconciliation(monkeypatch) -> None:
    asyncio.run(_csv_snapshot_preview_reports_identity_reconciliation(monkeypatch))


async def _csv_snapshot_preview_reports_identity_reconciliation(monkeypatch) -> None:
    repository = InMemoryBusinessRepository()
    user = UserContext(user_id="u1", role="editor")
    impact = ImpactRule(
        operation="import",
        entity_type="source_rows",
        direct_tables=["source_transactions"],
        read_models=[],
        compute_jobs=[],
        cache_scopes=[],
    )
    await repository.import_source(
        SourceImportRequest(
            source_kind="source_rows",
            source_key=SOURCE_SPEED_LARK,
            base_revision=0,
            actor_session_id="session-1",
            idempotency_key="seed",
            client_import_id="seed",
            rows=[{"record_key": "keep"}, {"record_key": "missing"}],
        ),
        user=user,
        impact=impact,
        operation_id="seed-op",
        diagnostics_id="seed-diag",
    )
    monkeypatch.setattr(
        "business_api.secure_file_imports.parse_import_path",
        lambda **_: ParsedImportFile(
            import_type="source_speed_lark",
            entity_type="source_rows",
            source_kind="source_rows",
            source_key=SOURCE_SPEED_LARK,
            source_columns=["Request No."],
            matched_columns={"request_no": "Request No."},
            rows=[{"record_key": "keep"}, {"record_key": "new"}],
        ),
    )
    service = SecureImportService(repository=repository, org_id="org-1")
    request = ImportRequest(
        import_type="source_speed_lark",
        filename="speed.csv",
        org_id="org-1",
        actor_session_id="session-1",
        idempotency_key="preview-snapshot",
        base_revision=1,
        import_mode="snapshot",
    )
    preview = await service.preview_async_stream(
        user=user,
        request=request,
        stream=_chunks(b"Request No.\nREQ-1\n"),
        apply=_source_apply(repository, user),
    )

    report = preview["report"]
    assert report["rows"] == 2
    assert report["import_mode"] == "snapshot"
    assert report["matched_columns"] == {"request_no": "Request No."}
    assert report["identity_reconciliation"] == {
        "existing_rows": 2,
        "reliable_matches": 1,
        "new_rows": 1,
        "missing_rows": 1,
        "missing_record_keys": ["missing"],
        "unsafe_manual_state_migrations": [],
    }


async def _golden_parse_apply_and_idempotency() -> None:
    repository = InMemoryBusinessRepository()
    service = SecureImportService(repository=repository, org_id="org-1")
    user = UserContext(user_id="u1", role="editor")

    payload = _speed_upload()
    apply = _source_apply(repository, user)
    first = await service.process_bytes(user=user, request=_request(), data=payload, apply=apply)
    duplicate = await service.process_bytes(
        user=user, request=_request(), data=payload, apply=apply
    )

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
        await service.process(
            user=user, request=_request(), stream=_UnreadableStream(), apply=_apply
        )


def test_secure_import_rejects_oversize_and_parser_failure_without_success() -> None:
    asyncio.run(_rejects_oversize_and_parser_failure_without_success())


async def _rejects_oversize_and_parser_failure_without_success() -> None:
    service = SecureImportService(
        repository=InMemoryBusinessRepository(), org_id="org-1", max_bytes=4
    )
    user = UserContext(user_id="u1", role="editor")
    with pytest.raises(ValueError, match="exceeds 50 MB"):
        await service.process_bytes(
            user=user, request=_request(key="large"), data=b"12345", apply=_apply
        )
    assert not service._runs.runs

    service = SecureImportService(repository=InMemoryBusinessRepository(), org_id="org-1")
    with pytest.raises(RuntimeError):
        await service.process_bytes(
            user=user, request=_request(key="bad"), data=b"not-an-xlsx", apply=_apply
        )
    run = next(iter(service._runs.runs.values()))
    assert run.status == "failed"
    assert run.result is None


@pytest.mark.parametrize("import_type", sorted(IMPORT_MANIFEST))
def test_all_import_types_normal_and_duplicate(monkeypatch, import_type: str) -> None:
    asyncio.run(_all_import_types_normal_and_duplicate(monkeypatch, import_type))


async def _all_import_types_normal_and_duplicate(monkeypatch, import_type: str) -> None:
    spec = IMPORT_MANIFEST[import_type]
    monkeypatch.setattr(
        "business_api.secure_file_imports.parse_import_path",
        lambda **_: ParsedImportFile(
            import_type=import_type, entity_type=spec.entity_type, rows=[{"id": "1"}]
        ),
    )
    service = SecureImportService(repository=InMemoryBusinessRepository(), org_id="org-1")
    user = UserContext(user_id="u1", role="editor")
    applied: list[str] = []

    async def apply(parsed, run):
        applied.append(run.run_id)
        return {"run_id": run.run_id, "entity_type": parsed.entity_type}

    request = _request_for(import_type)
    first = await service.process_bytes(user=user, request=request, data=b"normal", apply=apply)
    duplicate = await service.process_bytes(user=user, request=request, data=b"normal", apply=apply)

    assert first == duplicate
    assert applied == [first["run_id"]]


@pytest.mark.parametrize("import_type", sorted(IMPORT_MANIFEST))
def test_all_import_types_deny_and_stale_before_read(monkeypatch, import_type: str) -> None:
    asyncio.run(_all_import_types_deny_and_stale_before_read(monkeypatch, import_type))


async def _all_import_types_deny_and_stale_before_read(monkeypatch, import_type: str) -> None:
    service = SecureImportService(repository=InMemoryBusinessRepository(), org_id="org-1")
    with pytest.raises(ImportAuthorizationError):
        await service.process(
            user=UserContext(user_id="u1", role="guest"),
            request=_request_for(import_type),
            stream=_UnreadableStream(),
            apply=_apply,
        )

    async def current_revision(_request):
        return 1

    stale = SecureImportService(
        repository=InMemoryBusinessRepository(), org_id="org-1", current_revision=current_revision
    )
    with pytest.raises(ImportConflictError):
        await stale.process(
            user=UserContext(user_id="u1", role="editor"),
            request=_request_for(import_type, key="stale", revision=0),
            stream=_UnreadableStream(),
            apply=_apply,
        )


@pytest.mark.parametrize("import_type", sorted(IMPORT_MANIFEST))
@pytest.mark.parametrize("failure", [ValueError("corrupt file"), RuntimeError("parser failed")])
def test_all_import_types_corrupt_or_parser_failure_leave_no_success(
    monkeypatch, import_type: str, failure: Exception
) -> None:
    asyncio.run(
        _all_import_types_corrupt_or_parser_failure_leave_no_success(
            monkeypatch, import_type, failure
        )
    )


async def _all_import_types_corrupt_or_parser_failure_leave_no_success(
    monkeypatch, import_type: str, failure: Exception
) -> None:
    def fail(**_kwargs):
        raise failure

    monkeypatch.setattr("business_api.secure_file_imports.parse_import_path", fail)
    service = SecureImportService(repository=InMemoryBusinessRepository(), org_id="org-1")
    with pytest.raises(type(failure)):
        await service.process_bytes(
            user=UserContext(user_id="u1", role="editor"),
            request=_request_for(import_type, key=f"failed-{type(failure).__name__}"),
            data=b"broken",
            apply=_apply,
        )
    run = next(iter(service._runs.runs.values()))
    assert run.status == "failed"
    assert run.result is None


def test_import_manifest_covers_current_11_type_registry_without_policy_holes() -> None:
    assert len(IMPORT_MANIFEST) == 11
    assert not POLICY_REQUIRED_IMPORT_TYPES
    assert set(IMPORT_MANIFEST) == set(SOURCE_IMPORT_TYPES) | set(BUSINESS_IMPORT_ENTITY_TYPES)
    assert all(IMPORT_MANIFEST[item].entity_type == "source_rows" for item in SOURCE_IMPORT_TYPES)
    assert all(
        IMPORT_MANIFEST[item].entity_type == entity_type
        for item, entity_type in BUSINESS_IMPORT_ENTITY_TYPES.items()
    )


@pytest.mark.parametrize("import_type,entity_type", sorted(BUSINESS_IMPORT_ENTITY_TYPES.items()))
def test_business_import_apply_records_domain_write_intent(
    import_type: str, entity_type: str
) -> None:
    asyncio.run(_business_import_apply_records_domain_write_intent(import_type, entity_type))


async def _business_import_apply_records_domain_write_intent(
    import_type: str, entity_type: str
) -> None:
    repository = InMemoryBusinessRepository()
    parsed = ParsedImportFile(
        import_type=import_type,
        entity_type=entity_type,
        source_detail="golden.xlsx",
        rows=[{"source": import_type}],
    )
    impact = ImpactRule(
        operation="import",
        entity_type=entity_type,
        direct_tables=[entity_type],
        read_models=[],
        compute_jobs=[],
        cache_scopes=[],
    )
    first = await apply_business_file_import(
        repository,
        parsed,
        user=UserContext(user_id="u1"),
        impact=impact,
        operation_id="op",
        diagnostics_id="diag",
    )
    second = await apply_business_file_import(
        repository,
        parsed,
        user=UserContext(user_id="u1"),
        impact=impact,
        operation_id="op2",
        diagnostics_id="diag2",
    )

    key = f"file_import:{import_type}"
    assert first["rows_imported"] == 1
    assert second["revision"] == 2
    assert repository.file_import_records[key] == [{"source": import_type}]
    assert repository.file_import_audits[-1]["entity_key"] == key


def test_project_budget_import_retires_current_version_with_new_revision(
    monkeypatch,
) -> None:
    from business_api.file_imports import _apply_project_budget

    class Cursor:
        def __init__(self) -> None:
            self.calls: list[tuple[str, object]] = []

        async def execute(self, sql, params=None) -> None:
            self.calls.append((str(sql), params))

        async def fetchall(self):
            return []

        async def fetchone(self):
            return {"project_id": "project-1"}

    monkeypatch.setattr(
        "costflow.services.project_budget_workbook.build_version_payload",
        lambda *_args, **_kwargs: {
            "budget_amount": 10,
            "snapshot": {},
            "recognized": {},
        },
    )
    cursor = Cursor()

    imported = asyncio.run(
        _apply_project_budget(
            cursor,
            [{"project_hint": "Project One"}],
            user=UserContext(user_id="u1"),
        )
    )

    assert imported == 1
    retire_sql = next(
        " ".join(sql.split()).casefold()
        for sql, _params in cursor.calls
        if "update cloud_project_budget_versions" in sql.casefold()
    )
    assert "set is_current = 0, updated_at = %s, revision = revision + 1" in retire_sql

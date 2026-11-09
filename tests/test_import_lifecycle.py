from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from openpyxl import Workbook

from business_api import import_lifecycle
from business_api.import_lifecycle import (
    ImportArchiveRejected,
    ImportLifecycleStore,
    inspect_archive,
)


def _xlsx(*, sheets: int = 1, rows: int = 1, columns: int = 1) -> bytes:
    workbook = Workbook()
    workbook.active.title = "S0"
    for number in range(1, sheets):
        workbook.create_sheet(f"S{number}")
    for sheet in workbook.worksheets:
        for _ in range(rows):
            sheet.append(list(range(columns)))
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def test_preview_confirm_idempotency_and_cancel() -> None:
    store = ImportLifecycleStore()
    run = store.preview(payload=_xlsx(), base_revision=3)
    writes = []
    result = store.confirm(
        run_id=run.run_id,
        token=run.preview_token,
        base_revision=3,
        apply=lambda: writes.append("write") or {"ok": True},
    )
    assert (
        result["ok"]
        and store.confirm(
            run_id=run.run_id, token=run.preview_token, base_revision=3, apply=lambda: {}
        )
        == result
    )
    assert writes == ["write"]
    cancelled = store.preview(payload=_xlsx(), base_revision=3)
    store.cancel(cancelled.run_id)
    with pytest.raises(RuntimeError, match="cancelled"):
        store.confirm(
            run_id=cancelled.run_id,
            token=cancelled.preview_token,
            base_revision=3,
            apply=lambda: {},
        )


@pytest.mark.parametrize(
    "payload,limits",
    [
        (_xlsx(sheets=2), {"sheets": 1}),
        (_xlsx(rows=3), {"rows": 2}),
        (_xlsx(columns=3), {"columns": 2}),
    ],
    ids=("sheets_over_limit", "rows_over_limit", "columns_over_limit"),
)
def test_preview_rejects_sheet_row_column_limits(payload: bytes, limits: dict[str, int]) -> None:
    with pytest.raises(ImportArchiveRejected):
        ImportLifecycleStore().preview(payload=payload, base_revision=0, limits=limits)


def test_archive_limits_ignore_stale_worksheet_dimension_metadata() -> None:
    payload = _xlsx(rows=3, columns=3)
    rewritten = BytesIO()
    with ZipFile(BytesIO(payload), "r") as source, ZipFile(
        rewritten, "w", ZIP_DEFLATED
    ) as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "xl/worksheets/sheet1.xml":
                data = data.replace(b'<dimension ref="A1:C3"/>', b'<dimension ref="A1"/>')
            target.writestr(info, data)

    report = inspect_archive(rewritten.getvalue())

    assert report["rows"] == 3
    assert report["columns"] == 3


def test_default_archive_inspection_budget_accepts_bounded_multisheet_workbook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = _xlsx(sheets=3)
    ticks = iter((0.0, 6.0, 12.0, 18.0))
    monkeypatch.setattr(import_lifecycle.time, "monotonic", lambda: next(ticks))

    report = inspect_archive(payload)

    assert report["sheets"] == 3

    strict_ticks = iter((0.0, 6.0))
    monkeypatch.setattr(
        import_lifecycle.time,
        "monotonic",
        lambda: next(strict_ticks),
    )
    with pytest.raises(ImportArchiveRejected, match="timed out"):
        inspect_archive(payload, limits={"seconds": 5})


def _with_relationship(payload: bytes, relationship: bytes) -> bytes:
    output = BytesIO()
    with ZipFile(BytesIO(payload), "r") as source, ZipFile(
        output, "w", ZIP_DEFLATED
    ) as target:
        for info in source.infolist():
            target.writestr(info, source.read(info.filename))
        target.writestr("xl/worksheets/_rels/sheet1.xml.rels", relationship)
    return output.getvalue()


def test_preview_rejects_zip_ratio_and_external_package_relationship() -> None:
    bomb = BytesIO()
    with ZipFile(bomb, "w", ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", b"x" * 10000)
    with pytest.raises(ImportArchiveRejected, match="compression"):
        ImportLifecycleStore().preview(
            payload=bomb.getvalue(), base_revision=0, limits={"ratio": 2}
        )
    linked = _with_relationship(
        _xlsx(),
        b'<Relationships><Relationship Type="http://schemas.openxmlformats.org/'
        b'officeDocument/2006/relationships/externalLink" Target="https://example.test/'
        b'book.xlsx" TargetMode="External"/></Relationships>',
    )
    with pytest.raises(ImportArchiveRejected, match="external package"):
        ImportLifecycleStore().preview(payload=linked, base_revision=0)


def test_preview_allows_http_hyperlinks_but_rejects_file_hyperlinks() -> None:
    relationship_type = (
        b"http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
    )
    web_linked = _with_relationship(
        _xlsx(),
        b'<Relationships><Relationship Type="'
        + relationship_type
        + b'" Target="https://www.larksuite.com/base/record" '
        b'TargetMode="External"/></Relationships>',
    )
    assert ImportLifecycleStore().preview(
        payload=web_linked, base_revision=0
    ).status == "awaiting_confirmation"

    file_linked = _with_relationship(
        _xlsx(),
        b'<Relationships><Relationship Type="'
        + relationship_type
        + b'" Target="file:///C:/sensitive.xlsx" '
        b'TargetMode="External"/></Relationships>',
    )
    with pytest.raises(ImportArchiveRejected, match="external package"):
        ImportLifecycleStore().preview(payload=file_linked, base_revision=0)


def test_preview_accepts_bounded_non_xlsx_source_archive() -> None:
    payload = BytesIO()
    with ZipFile(payload, "w", ZIP_DEFLATED) as archive:
        archive.writestr("ramp.csv", "Project,Amount\nGolden,300\n")

    run = ImportLifecycleStore().preview(payload=payload.getvalue(), base_revision=0)

    assert run.report["sheets"] == 0
    assert run.report["rows"] == 0
    assert run.report["columns"] == 0


def test_apply_failure_is_not_success() -> None:
    store = ImportLifecycleStore()
    run = store.preview(payload=_xlsx(), base_revision=0)
    with pytest.raises(RuntimeError, match="apply failed"):
        store.confirm(
            run_id=run.run_id,
            token=run.preview_token,
            base_revision=0,
            apply=lambda: (_ for _ in ()).throw(RuntimeError("apply failed")),
        )
    assert store.runs[run.run_id].status == "failed"


def test_validation_guard_bounds_sessions_across_stores_and_releases_on_exit():
    class Cursor:
        async def __aenter__(self): return self
        async def __aexit__(self, *_args): pass
        async def execute(self, *_args): pass
        async def fetchone(self): return {"acquired": True}

    class Connection:
        async def __aenter__(self): return self
        async def __aexit__(self, *_args): closed.append(self)
        def cursor(self): return Cursor()

    opened, closed = [], []

    async def connect(_dsn):
        conn = Connection()
        opened.append(conn)
        return conn

    async def scenario():
        stores = [import_lifecycle.PostgresImportLifecycleStore("synthetic", connect=connect)
                  for _ in range(9)]
        async with AsyncExitStack() as stack:
            for i, store in enumerate(stores[:8]):
                cursor = await stack.enter_async_context(store.validation_guard(
                    run_id=str(i), org_id="org", user_id="user"))
                assert cursor is not None
            async with stores[8].validation_guard(run_id="extra", org_id="org", user_id="user") as cursor:
                assert cursor is None
            assert len(opened) == 8 and closed == []
        assert len(closed) == 8
        async with stores[8].validation_guard(run_id="retry", org_id="org", user_id="user") as cursor:
            assert cursor is not None
        assert len(opened) == len(closed) == 9

    asyncio.run(scenario())


@pytest.mark.parametrize("cancel", [False, True])
def test_validation_guard_releases_admission_on_connect_failure_or_cancellation(cancel):
    async def scenario():
        started = asyncio.Event()

        async def connect(_dsn):
            started.set()
            if cancel:
                await asyncio.Event().wait()
            raise OSError("synthetic connect failure")

        store = import_lifecycle.PostgresImportLifecycleStore("synthetic", connect=connect)

        async def acquire():
            async with store.validation_guard(run_id="run", org_id="org", user_id="user"):
                pytest.fail("failed connection cannot acquire guard")

        for _ in range(10):
            started.clear()
            task = asyncio.create_task(acquire())
            await asyncio.wait_for(started.wait(), 1)
            if cancel:
                task.cancel()
            with pytest.raises(asyncio.CancelledError if cancel else OSError):
                await task

    asyncio.run(scenario())

from __future__ import annotations

from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from openpyxl import Workbook

from business_api.import_lifecycle import ImportArchiveRejected, ImportLifecycleStore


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


def test_preview_rejects_zip_ratio_and_external_link() -> None:
    bomb = BytesIO()
    with ZipFile(bomb, "w", ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", b"x" * 10000)
    with pytest.raises(ImportArchiveRejected, match="compression"):
        ImportLifecycleStore().preview(
            payload=bomb.getvalue(), base_revision=0, limits={"ratio": 2}
        )
    linked = BytesIO()
    with ZipFile(BytesIO(_xlsx()), "r") as source, ZipFile(linked, "w", ZIP_DEFLATED) as target:
        for info in source.infolist():
            target.writestr(info, source.read(info.filename))
        target.writestr(
            "xl/externalLinks/_rels/externalLink1.xml.rels",
            b'<Relationship TargetMode="External"/>',
        )
    with pytest.raises(ImportArchiveRejected):
        ImportLifecycleStore().preview(payload=linked.getvalue(), base_revision=0)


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

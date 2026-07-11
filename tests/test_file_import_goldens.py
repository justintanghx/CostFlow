from __future__ import annotations

import asyncio
import csv
from io import BytesIO, StringIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from openpyxl import Workbook

from business_api.file_imports import apply_business_file_import, parse_import_file
from business_api.models import ImpactRule, SourceImportRequest, UserContext
from business_api.repository import InMemoryBusinessRepository


def _workbook_bytes(rows_by_sheet: dict[str, list[list[object]]]) -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)
    for title, rows in rows_by_sheet.items():
        sheet = workbook.create_sheet(title)
        for row in rows:
            sheet.append(row)
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _ramp_zip() -> bytes:
    output = BytesIO()
    csv_output = StringIO(newline="")
    writer = csv.writer(csv_output)
    writer.writerow(
        [
            "Transaction Date", "Intacct Project", "Has Receipt", "Receipts Link", "Memo",
            "Intacct Category", "Cost Code ID", "Cost Code", "User", "Card Last 4", "Merchant Name", "Amount",
        ]
    )
    writer.writerow(["2026-05-31", "789 Pine Ave", "Yes", "http://receipt", "Material", "Supplies", "04-02-0010", "Concrete", "Alice", "1234", "Store", "300"])
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("ramp.csv", csv_output.getvalue())
    return output.getvalue()


GOLDENS = {
    "source_payment_lark": ("payment.xlsx", lambda: _workbook_bytes({"Payment Request 2026": [["Request No.", "Level"], ["202602130135", "Entity Expense"]]})),
    "source_ramp": ("ramp.zip", _ramp_zip),
    "project_master": ("projects.xlsx", lambda: _workbook_bytes({"Projects": [["Project ID", "Project Number", "Project Name"], ["p1", "P-1", "Project One"]]})),
    "vendor_master": ("vendors.xlsx", lambda: _workbook_bytes({"Vendors": [["Vendor ID", "Vendor Number", "Vendor Name", "Scope of Work"], ["v1", "V-1", "Vendor One", "Concrete"]]})),
    "off_process_cost": ("costs.xlsx", lambda: _workbook_bytes({"Costs": [["Project ID", "Cost Code", "Amount", "Item"], ["p1", "04-02-0010", 12, "Permit"]]})),
    "worker_roster": ("workers.xlsx", lambda: _workbook_bytes({"Workers": [["Name", "Trade", "Hour Rate", "Cost Code"], ["John", "Framing", 45, "06-11-0010"]]})),
    "project_area": ("area.xlsx", lambda: _workbook_bytes({"Area": [["Name", "Notes", "Remarks", "Parent items", "Scope of Work", "Project"], ["Lot Size", "9615 SF", "", "Unit", "", "Project One"]]})),
    "contract_ledger": ("contracts.xlsx", lambda: _workbook_bytes({"Contracts": [["Project", "Scope of Work", "Vendor", "Awarded", "Awarded Bidder", "Amount"], ["Project One", "Concrete", "Vendor One", 1, "Vendor One", 1000]]})),
    "project_budget": ("budget.xlsx", lambda: _workbook_bytes({"P-1": [["Cost Code", "Budget Amount"], ["04-02-0010", 100]]})),
    "cost_code_dict": ("codes.xlsx", lambda: _workbook_bytes({"Codes": [["Scope"], ["Cost Code", "Description"], ["04-02-0010", "Concrete"]]})),
}


def _impact(entity_type: str) -> ImpactRule:
    return ImpactRule(operation="import", entity_type=entity_type, direct_tables=[entity_type], read_models=[], compute_jobs=[], cache_scopes=[])


async def _apply_source(repository: InMemoryBusinessRepository, parsed, key: str):
    return await repository.import_source(
        SourceImportRequest(source_kind=parsed.source_kind, source_key=parsed.source_key, base_revision=0, client_import_id=key, actor_session_id="s", idempotency_key=key, source_detail=parsed.source_detail, rows=parsed.rows, rows_skipped=parsed.rows_skipped),
        user=UserContext(user_id="u1"), impact=_impact("source_rows"), operation_id="op", diagnostics_id="diag",
    )


@pytest.mark.parametrize("import_type", sorted(GOLDENS))
def test_file_import_golden_parse_and_apply(import_type: str) -> None:
    asyncio.run(_file_import_golden_parse_and_apply(import_type))


async def _file_import_golden_parse_and_apply(import_type: str) -> None:
    filename, factory = GOLDENS[import_type]
    payload = factory()
    parsed = parse_import_file(import_type=import_type, filename=filename, stream=BytesIO(payload))
    assert parsed.rows
    repository = InMemoryBusinessRepository()
    if parsed.source_kind:
        first = await _apply_source(repository, parsed, "golden-1")
        duplicate = await _apply_source(repository, parsed, "golden-1")
        assert first.revision == duplicate.revision == 1
        assert first.rows_imported == len(parsed.rows)
        assert repository.source_imports
        return
    first = await apply_business_file_import(repository, parsed, user=UserContext(user_id="u1"), impact=_impact(parsed.entity_type), operation_id="op", diagnostics_id="diag")
    duplicate = await apply_business_file_import(repository, parsed, user=UserContext(user_id="u1"), impact=_impact(parsed.entity_type), operation_id="op2", diagnostics_id="diag2")
    assert first["rows_imported"] == len(parsed.rows)
    assert duplicate["revision"] == 2
    assert repository.file_import_audits

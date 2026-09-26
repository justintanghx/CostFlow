from __future__ import annotations

import asyncio
import csv
import hashlib
import json
from io import BytesIO, StringIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from openpyxl import Workbook

from business_api.file_imports import (
    BUSINESS_IMPORT_ENTITY_TYPES,
    SOURCE_IMPORT_TYPES,
    apply_business_file_import,
    parse_import_file,
)
from business_api.models import ImpactRule, SourceImportRequest, UserContext
from business_api.repository import InMemoryBusinessRepository, MutationRejected
from costflow.constants import SOURCE_SPEED_LARK
from costflow.integrations.source_ingestion import SOURCE_TO_EXPECTED_SHEETS
from scripts.phase9_runtime_authority_audit import EXPECTED_IMPORT_TYPES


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
            "Transaction Date",
            "Intacct Project",
            "Has Receipt",
            "Receipts Link",
            "Memo",
            "Intacct Category",
            "Cost Code ID",
            "Cost Code",
            "User",
            "Card Last 4",
            "Merchant Name",
            "Amount",
        ]
    )
    writer.writerow(
        [
            "2026-05-31",
            "789 Pine Ave",
            "Yes",
            "http://receipt",
            "Material",
            "Supplies",
            "04-02-0010",
            "Concrete",
            "Alice",
            "1234",
            "Store",
            "300",
        ]
    )
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr("ramp.csv", csv_output.getvalue())
    return output.getvalue()


def _speed_lark_workbook() -> bytes:
    rows_by_sheet = {}
    for index, sheet_name in enumerate(SOURCE_TO_EXPECTED_SHEETS[SOURCE_SPEED_LARK]):
        rows = [["Request No.", "Status"] + [f"H{i}" for i in range(3, 130)]]
        if index == 0:
            rows.append(["REQ-1", "Approved"] + [""] * 127)
        rows_by_sheet[sheet_name] = rows
    return _workbook_bytes(rows_by_sheet)


GOLDENS = {
    "source_speed_lark": ("speed.xlsx", _speed_lark_workbook),
    "source_payment_lark": (
        "payment.xlsx",
        lambda: _workbook_bytes(
            {"Payment Request 2026": [["Request No.", "Level"], ["202602130135", "Entity Expense"]]}
        ),
    ),
    "source_ramp": ("ramp.zip", _ramp_zip),
    "project_master": (
        "projects.xlsx",
        lambda: _workbook_bytes(
            {
                "Projects": [
                    ["Project UID", "Project Number", "Project Name"],
                    ["p1", "P-1", "Project One"],
                ]
            }
        ),
    ),
    "vendor_master": (
        "vendors.xlsx",
        lambda: _workbook_bytes(
            {
                "Vendors": [
                    ["Vendor ID", "Vendor Number", "Vendor Name", "Scope of Work"],
                    ["v1", "V-1", "Vendor One", "Concrete"],
                ]
            }
        ),
    ),
    "off_process_cost": (
        "costs.xlsx",
        lambda: _workbook_bytes(
            {
                "Costs": [
                    ["Project ID", "Project Name", "Cost Code", "Amount", "Item"],
                    ["p1", "Project One", "04-02-0010", 12, "Permit"],
                ]
            }
        ),
    ),

    "project_area": (
        "area.xlsx",
        lambda: _workbook_bytes(
            {
                "Area": [
                    ["Name", "Notes", "Remarks", "Parent items", "Scope of Work", "Project"],
                    ["Lot Size", "9615 SF", "", "Unit", "", "Project One"],
                ]
            }
        ),
    ),
    "contract_ledger": (
        "contracts.xlsx",
        lambda: _workbook_bytes(
            {
                "Contracts": [
                    ["Project", "Scope of Work", "Vendor", "Awarded", "Awarded Bidder", "Amount"],
                    ["Project One", "Concrete", "Vendor One", 1, "Vendor One", 1000],
                ]
            }
        ),
    ),
    "project_budget": (
        "budget.xlsx",
        lambda: _workbook_bytes({"P-1": [["Cost Code", "Budget Amount"], ["04-02-0010", 100]]}),
    ),
    "cost_code_dict": (
        "codes.xlsx",
        lambda: _workbook_bytes(
            {"Codes": [["Scope"], ["Cost Code", "Description"], ["04-02-0010", "Concrete"]]}
        ),
    ),
}


def _wrong_header_workbook() -> bytes:
    return _workbook_bytes({"Wrong": [["Unrelated", "Columns"], ["x", "y"]]})


# Speed Lark's actual-parser invalid case already lives in
# tests/test_source_ingestion.py::test_speed_workbook_missing_construction_sheets_fails.
INVALID_FORMAT_GOLDENS = {
    "source_payment_lark": ("broken.xlsx", _wrong_header_workbook),
    "source_ramp": ("broken.zip", lambda: b"not-a-zip"),
    "project_budget": ("broken.xlsx", _wrong_header_workbook),
    "off_process_cost": ("broken.xlsx", _wrong_header_workbook),
    "project_master": ("broken.xlsx", _wrong_header_workbook),
    "vendor_master": ("broken.xlsx", _wrong_header_workbook),
    "project_area": ("broken.xlsx", _wrong_header_workbook),
    "contract_ledger": ("broken.xlsx", _wrong_header_workbook),

    "cost_code_dict": ("broken.xlsx", _wrong_header_workbook),
}

GOLDEN_KEY_FIELDS = {
    "source_speed_lark": {
        "source_key": "speed_lark",
        "request_no": "REQ-1",
        "record_key": "speed_lark:request:req-1",
    },
    "source_payment_lark": {
        "source_key": "payment_lark",
        "request_no": "202602130135",
        "flow_type": "Payment - Entity Expense",
    },
    "source_ramp": {
        "source_key": "ramp",
        "request_no": "20260531",
        "amount": "300",
    },
    "project_master": {
        "project_id": "p1",
        "project_number": "P-1",
        "project_name": "Project One",
    },
    "vendor_master": {
        "vendor_id": "v1",
        "vendor_number": "V-1",
        "vendor_name": "Vendor One",
    },
    "off_process_cost": {
        "project_id": "p1",
        "project_name": "Project One",
        "cost_code": "04-02-0010",
        "amount": 12,
    },

    "project_area": {
        "project_name": "Project One",
        "plot_area": 9615.0,
    },
    "contract_ledger": {
        "project_name": "Project One",
        "contract_name": "Concrete",
        "vendor_name": "Vendor One",
        "contract_amount": 1000.0,
    },
    "project_budget": {
        "sheet_name": "P-1",
        "header_row_number": 1,
        "column_label_map": {"0": "cost_code", "1": "budget"},
    },
    "cost_code_dict": {
        "code": "04-02-0010",
        "description": "Concrete",
        "level": 3,
    },
}

GOLDEN_ROW_SHA256 = {
    "contract_ledger": "fb2e182d9e064e1cf89472dd3154800c6480d10c0bf92382aed236821aafdfc5",
    "cost_code_dict": "322865ed3dee8c91bb39a2070683b6fe71332e43687556609afe70d45354a203",
    "off_process_cost": "f2afe744011f9155f57699ab22f071332ad4429f951113b7c45749c90da9ff64",
    "project_area": "75946b7aaf59ba86e561cb44d4ba0bae711b3c898c41c527449ba56864a2e78c",
    "project_budget": "e26a72a7ffa2ebcc25bb0cfb53e9768c372dae593b542fe0a0e1a6a3114267a1",
    "project_master": "f0389fc9cbbb07f630e36f2926bcd97b7c7cf881baa7685ae02b375ae1fa63f0",
    "source_payment_lark": "dd17f84297a62841772efa098dd4d31ce0c49d8a6a3cf4cc3b690c35bcc8abe9",
    "source_ramp": "b6149bb202aa846364c7ed8a7ab365cfb1aa88b71993e3f17044c0cda2311dc5",
    "source_speed_lark": "a21cbb6033ab4af63c76801609a1b6e6fc6011b7e9a5e7762dbb062a83935e75",
    "vendor_master": "e46ae0b294510c5ffe85b7047d9ac680ea06c77622b7a62f4b0fe3f36f64e089",

}

VOLATILE_SOURCE_ROW_FIELDS = {"source_artifact_path", "imported_at", "updated_at"}


def _stable_rows_sha256(rows: list[dict[str, object]]) -> str:
    stable_rows = [
        {key: value for key, value in row.items() if key not in VOLATILE_SOURCE_ROW_FIELDS}
        for row in rows
    ]
    canonical = json.dumps(
        stable_rows,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _assert_approved_ramp_identity_v2_row(row: dict[str, object]) -> None:
    """Bind the approved v2 identity envelope without rewriting the old Golden."""

    assert row["form_key"] == "other_ramp"
    assert row["identity_version"] == "ramp.identity.v2"
    digests = {
        key: str(row[key])
        for key in (
            "transaction_parent_hash",
            "canonical_fingerprint",
            "raw_row_hash",
            "canonical_content_hash",
        )
    }
    assert all(
        len(value) == 64 and not (set(value.casefold()) - set("0123456789abcdef"))
        for value in digests.values()
    )
    assert row["line_fingerprint"] == digests["canonical_fingerprint"]
    assert row["source_content_hash"] == digests["canonical_content_hash"]
    assert row["occurrence_ordinal"] == 0
    assert row["provisional_occurrence_ordinal"] == 1
    assert row["record_key_provisional"] is True
    assert row["record_key"] == (
        f"ramp:provisional:{digests['transaction_parent_hash']}:"
        f"{digests['canonical_fingerprint']}:occ:1"
    )
    raw_json = json.loads(str(row["raw_json"]))
    assert raw_json["identity_version"] == "ramp.identity.v2"
    assert raw_json["transaction_parent_hash"] == digests["transaction_parent_hash"]
    assert raw_json["canonical_fingerprint"] == digests["canonical_fingerprint"]
    assert raw_json["raw_row_hash"] == digests["raw_row_hash"]
    assert raw_json["canonical_content_hash"] == digests["canonical_content_hash"]


def _assert_approved_lark_parent_row(import_type: str, row: dict[str, object]) -> None:
    """Keep the legacy whole-row Golden and bind each approved provenance addition."""
    legacy_row = dict(row)
    raw = json.loads(str(row["raw_json"]))
    assert raw.pop("__lark_identity_contract") == "lark.parent.v1"
    if import_type == "source_payment_lark":
        assert raw.pop("__lark_source_level") == "Entity Expense"
        assert row["source_sheet"] == "Payment Request 2026"
        legacy_row["source_sheet"] = "legacy_analysis"
    legacy_row["raw_json"] = json.dumps(raw, ensure_ascii=False)
    # Extra fields or changes to any remaining raw/business field still fail.
    assert _stable_rows_sha256([legacy_row]) == GOLDEN_ROW_SHA256[import_type]


def test_golden_manifest_covers_all_authoritative_registered_import_types() -> None:
    expected = set(EXPECTED_IMPORT_TYPES)
    registered = set(SOURCE_IMPORT_TYPES) | set(BUSINESS_IMPORT_ENTITY_TYPES)

    assert len(EXPECTED_IMPORT_TYPES) == 10
    assert registered == expected
    assert set(GOLDENS) == registered


def test_invalid_format_manifest_covers_only_missing_parser_cases() -> None:
    assert set(INVALID_FORMAT_GOLDENS) | {"source_speed_lark"} == set(EXPECTED_IMPORT_TYPES)


@pytest.mark.parametrize("import_type", sorted(INVALID_FORMAT_GOLDENS))
def test_file_import_parser_rejects_invalid_format(import_type: str) -> None:
    filename, factory = INVALID_FORMAT_GOLDENS[import_type]
    with pytest.raises((ValueError, RuntimeError)):
        parse_import_file(
            import_type=import_type,
            filename=filename,
            stream=BytesIO(factory()),
        )


def _impact(entity_type: str) -> ImpactRule:
    return ImpactRule(
        operation="import",
        entity_type=entity_type,
        direct_tables=[entity_type],
        read_models=[],
        compute_jobs=[],
        cache_scopes=[],
    )


async def _source_request(repository: InMemoryBusinessRepository, parsed, key: str):
    base_revision = await repository.source_revision(
        source_kind=parsed.source_kind,
        source_key=parsed.source_key,
    )
    reconciliation_plan_hash = ""
    if parsed.source_key == "ramp":
        preview = await repository.preview_source_import(
            source_key=parsed.source_key,
            import_mode="snapshot",
            incoming_rows=tuple(dict(row) for row in parsed.rows),
            form_key=parsed.form_key,
        )
        reconciliation_plan_hash = str(preview["reconciliation_plan_hash"])
    return SourceImportRequest(
        source_kind=parsed.source_kind,
        source_key=parsed.source_key,
        base_revision=base_revision,
        client_import_id=key,
        actor_session_id="s",
        idempotency_key=key,
        source_detail=parsed.source_detail,
        rows=parsed.rows,
        rows_skipped=parsed.rows_skipped,
        import_mode="snapshot" if parsed.source_key == "ramp" else "incremental",
        form_key=parsed.form_key,
        snapshot_mode=parsed.snapshot_mode,
        identity_version=parsed.identity_version,
        reconciliation_plan_hash=reconciliation_plan_hash,
    )


async def _apply_source(repository: InMemoryBusinessRepository, request: SourceImportRequest):
    return await repository.import_source(
        request,
        user=UserContext(user_id="u1"),
        impact=_impact("source_rows"),
        operation_id="op",
        diagnostics_id="diag",
    )


@pytest.mark.parametrize("import_type", sorted(GOLDENS))
def test_file_import_golden_parse_and_apply(import_type: str) -> None:
    asyncio.run(_file_import_golden_parse_and_apply(import_type))


async def _file_import_golden_parse_and_apply(import_type: str) -> None:
    filename, factory = GOLDENS[import_type]
    payload = factory()
    ramp_contract = {}
    if import_type == "source_ramp":
        ramp_contract = {
            "import_mode": "snapshot",
            "form_key": "other_ramp",
            "snapshot_mode": "complete_form",
            "identity_version": "ramp.identity.v2",
        }
    parsed = parse_import_file(
        import_type=import_type,
        filename=filename,
        stream=BytesIO(payload),
        **ramp_contract,
    )
    assert len(parsed.rows) == 1
    assert {
        field: parsed.rows[0][field] for field in GOLDEN_KEY_FIELDS[import_type]
    } == GOLDEN_KEY_FIELDS[import_type]
    if import_type == "source_ramp":
        _assert_approved_ramp_identity_v2_row(parsed.rows[0])
    elif import_type in {"source_speed_lark", "source_payment_lark"}:
        _assert_approved_lark_parent_row(import_type, parsed.rows[0])
    else:
        assert _stable_rows_sha256(parsed.rows) == GOLDEN_ROW_SHA256[import_type]
    repository = InMemoryBusinessRepository()
    if parsed.source_kind:
        request = await _source_request(repository, parsed, "golden-1")
        first = await _apply_source(repository, request)
        duplicate = await _apply_source(repository, request)
        assert first.revision == duplicate.revision == 1
        assert duplicate.model_dump(mode="json") == first.model_dump(mode="json")
        assert first.rows_imported == len(parsed.rows)
        assert repository.source_imports
        changed_request = request.model_copy(update={"base_revision": first.revision})
        with pytest.raises(MutationRejected) as rejected:
            await _apply_source(repository, changed_request)
        assert rejected.value.status_code == 409
        assert rejected.value.code == "idempotency_key_reused"
        assert await repository.source_revision(
            source_kind=parsed.source_kind, source_key=parsed.source_key
        ) == first.revision
        return
    first = await apply_business_file_import(
        repository,
        parsed,
        user=UserContext(user_id="u1"),
        impact=_impact(parsed.entity_type),
        operation_id="op",
        diagnostics_id="diag",
    )
    duplicate = await apply_business_file_import(
        repository,
        parsed,
        user=UserContext(user_id="u1"),
        impact=_impact(parsed.entity_type),
        operation_id="op2",
        diagnostics_id="diag2",
    )
    assert first["rows_imported"] == len(parsed.rows)
    assert duplicate["revision"] == 2
    assert repository.file_import_audits

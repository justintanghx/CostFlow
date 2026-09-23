from __future__ import annotations

import csv
import hashlib

import pytest
from pydantic import ValidationError

from business_api.file_imports import parse_import_path
from business_api.models import SourceImportRequest
from costflow.integrations.ramp_canonical import (
    RAMP_IDENTITY_VERSION,
    RAMP_RAW_ROW_HASH_VERSION,
    RampFormDetectionError,
    detect_ramp_form,
    parse_ramp_artifact,
)
from costflow.integrations.source_ingestion import (
    transform_ramp_artifact_to_flow_rows,
)

OTHER_HEADERS = [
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
    "Approval Status",
    "External ID",
]

OTHER_ROW = {
    "Transaction Date": "2026-05-31",
    "Intacct Project": "Project A",
    "Has Receipt": "Yes",
    "Receipts Link": "https://example.test/transactions/11111111-2222-4333-8444-555555555555",
    "Memo": "Material",
    "Intacct Category": "Supplies",
    "Cost Code ID": "04-02-0010",
    "Cost Code": "Concrete",
    "User": "Alice",
    "Card Last 4": "1234",
    "Merchant Name": "Store",
    "Amount": "300.00",
    "Approval Status": "Cleared",
    "External ID": "",
}


def _write_csv(path, headers: list[str], rows: list[dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)


def _parse_one(tmp_path, row: dict[str, str], *, suffix: str = ""):
    headers = [*OTHER_HEADERS]
    if "Audit Extra" in row:
        headers.append("Audit Extra")
    path = tmp_path / f"other{suffix}.csv"
    _write_csv(path, headers, [row])
    rows, report = parse_ramp_artifact(
        str(path),
        extract_dir=str(tmp_path / f"extract{suffix}"),
        form_key="other_ramp",
    )
    return rows[0], report


@pytest.mark.parametrize("form", ["other_ramp", "construction_ramp"])
@pytest.mark.parametrize("kind", ["csv", "zip", "xlsx"])
def test_detect_ramp_form_from_headers_without_filename_or_row_values(tmp_path, form, kind):
    import zipfile

    from openpyxl import Workbook

    def rename(header):
        return "Sage Intacct " + header if form == "construction_ramp" and header in {"Cost Code ID", "Cost Code"} else header
    headers = [rename(header) for header in reversed(OTHER_HEADERS)]
    path = tmp_path / ("misleading-construction" if form == "other_ramp" else "misleading-other")
    csv_path = path.with_suffix(".csv")
    _write_csv(csv_path, headers, [{rename(k): v for k, v in OTHER_ROW.items()}])
    selected = csv_path
    if kind == "zip":
        selected = path.with_suffix(".zip")
        with zipfile.ZipFile(selected, "w") as archive:
            archive.write(csv_path, "nested/download.csv")
    elif kind == "xlsx":
        selected = path.with_suffix(".xlsx")
        book = Workbook()
        book.active.append(headers)
        book.active.append(["unrelated values"] * len(headers))
        book.save(selected)
        book.close()
    before = selected.read_bytes()
    assert detect_ramp_form(str(selected)) == form
    assert selected.read_bytes() == before


@pytest.mark.parametrize("case", ["both", "neither", "partial", "duplicate", "mixed_zip", "mixed_workbook"])
def test_auto_ramp_scope_rejects_ambiguous_incomplete_and_mixed_tables(tmp_path, case):
    import zipfile

    from openpyxl import Workbook

    construction = ["Sage Intacct " + h if h in {"Cost Code ID", "Cost Code"} else h for h in OTHER_HEADERS]
    headers = list(OTHER_HEADERS)
    if case == "both":
        headers += ["Sage Intacct Cost Code ID", "Sage Intacct Cost Code"]
    elif case == "neither":
        headers = [h for h in headers if h not in {"Cost Code ID", "Cost Code"}]
    elif case == "partial":
        headers.remove("Amount")
    elif case == "duplicate":
        headers.append("Cost Code")
    path = tmp_path / "input.csv"
    _write_csv(path, headers, [])
    if case == "mixed_zip":
        second = tmp_path / "second.csv"
        _write_csv(second, construction, [])
        selected = tmp_path / "mixed.zip"
        with zipfile.ZipFile(selected, "w") as archive:
            archive.write(path, "other.csv")
            archive.write(second, "construction.csv")
        path = selected
    elif case == "mixed_workbook":
        book = Workbook()
        book.active.title = "Ramp"
        book.active.append(headers)
        book.create_sheet("Construction").append(construction)
        path = tmp_path / "mixed.xlsx"
        book.save(path)
        book.close()
    with pytest.raises(RampFormDetectionError):
        detect_ramp_form(str(path))


def test_auto_ramp_scope_bounds_archive_expansion_before_extracting(tmp_path):
    import zipfile

    path = tmp_path / "large.zip"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("data.csv", b"a" * 100_000)
    with pytest.raises(RampFormDetectionError, match="expansion"):
        detect_ramp_form(str(path))


def test_identity_v2_separates_parent_identity_business_content_and_raw_audit(
    tmp_path,
) -> None:
    base, report = _parse_one(
        tmp_path,
        {**OTHER_ROW, "Audit Extra": "raw-a"},
        suffix="-base",
    )
    amount_changed, _ = _parse_one(
        tmp_path,
        {**OTHER_ROW, "Amount": "301", "Audit Extra": "raw-a"},
        suffix="-amount",
    )
    unknown_changed, _ = _parse_one(
        tmp_path,
        {**OTHER_ROW, "Audit Extra": "raw-b"},
        suffix="-unknown",
    )
    whitespace_changed, _ = _parse_one(
        tmp_path,
        {**OTHER_ROW, "Amount": " 300.00 ", "Audit Extra": "raw-a"},
        suffix="-whitespace",
    )
    external_id_changed, _ = _parse_one(
        tmp_path,
        {**OTHER_ROW, "External ID": "audit-only-id", "Audit Extra": "raw-a"},
        suffix="-external-id",
    )
    link_changed, _ = _parse_one(
        tmp_path,
        {
            **OTHER_ROW,
            "Receipts Link": "https://example.test/transactions/other",
            "Audit Extra": "raw-a",
        },
        suffix="-link",
    )

    assert base.identity_version == RAMP_IDENTITY_VERSION == "ramp.identity.v2"
    assert report.form_key == "other_ramp"
    assert report.raw_row_hash_version == "ramp.raw-row.v1"
    assert report.unknown_columns == ("Audit Extra",)
    assert len(base.transaction_parent_hash) == 64
    assert len(base.canonical_fingerprint) == 64
    assert len(base.raw_row_hash) == 64
    assert len(base.canonical_content_hash) == 64

    assert amount_changed.canonical_fingerprint == base.canonical_fingerprint
    assert amount_changed.transaction_parent_hash == base.transaction_parent_hash
    assert amount_changed.canonical_content_hash != base.canonical_content_hash
    assert amount_changed.raw_row_hash != base.raw_row_hash

    assert unknown_changed.canonical_fingerprint == base.canonical_fingerprint
    assert unknown_changed.transaction_parent_hash == base.transaction_parent_hash
    assert unknown_changed.canonical_content_hash == base.canonical_content_hash
    assert unknown_changed.raw_row_hash != base.raw_row_hash

    assert whitespace_changed.canonical_fingerprint == base.canonical_fingerprint
    assert whitespace_changed.canonical_content_hash == base.canonical_content_hash
    assert whitespace_changed.raw_row_hash != base.raw_row_hash

    assert external_id_changed.transaction_id == "audit-only-id"
    assert external_id_changed.canonical_fingerprint == base.canonical_fingerprint
    assert external_id_changed.canonical_content_hash == base.canonical_content_hash
    assert external_id_changed.raw_row_hash != base.raw_row_hash

    assert link_changed.canonical_fingerprint == base.canonical_fingerprint
    assert link_changed.transaction_parent_hash != base.transaction_parent_hash
    assert link_changed.canonical_content_hash != base.canonical_content_hash


def test_raw_row_hash_preserves_original_header_order(tmp_path) -> None:
    first_path = tmp_path / "first-order.csv"
    second_path = tmp_path / "second-order.csv"
    _write_csv(first_path, OTHER_HEADERS, [OTHER_ROW])
    _write_csv(second_path, list(reversed(OTHER_HEADERS)), [OTHER_ROW])

    first = parse_ramp_artifact(
        str(first_path),
        extract_dir=str(tmp_path / "first-extract"),
        form_key="other_ramp",
    )[0][0]
    second = parse_ramp_artifact(
        str(second_path),
        extract_dir=str(tmp_path / "second-extract"),
        form_key="other_ramp",
    )[0][0]

    assert RAMP_RAW_ROW_HASH_VERSION == "ramp.raw-row.v1"
    assert first.raw_row_hash != second.raw_row_hash
    assert first.canonical_content_hash == second.canonical_content_hash
    assert first.canonical_fingerprint == second.canonical_fingerprint
    assert first.transaction_parent_hash == second.transaction_parent_hash


@pytest.mark.parametrize(
    ("header", "changed"),
    [
        ("Transaction Date", "2026-06-01"),
        ("Intacct Project", "Project B"),
        ("Merchant Name", "Vendor B"),
        ("User", "Bob"),
        ("Card Last 4", "9876"),
        ("Memo", "Changed memo"),
        ("Intacct Category", "Travel"),
        ("Cost Code ID", "05-01"),
        ("Cost Code", "Steel"),
    ],
)
def test_canonical_fingerprint_uses_exactly_the_approved_nine_fields(
    tmp_path,
    header: str,
    changed: str,
) -> None:
    base, _ = _parse_one(tmp_path, dict(OTHER_ROW), suffix="-base")
    different, _ = _parse_one(
        tmp_path,
        {**OTHER_ROW, header: changed},
        suffix=f"-{header.replace(' ', '-')}",
    )

    assert different.canonical_fingerprint != base.canonical_fingerprint


def test_canonical_fingerprint_preimage_and_digest_are_order_locked(tmp_path) -> None:
    row, _ = _parse_one(tmp_path, dict(OTHER_ROW))
    expected_preimage = (
        '{"transaction_date":"2026-05-31","project":"Project A",'
        '"merchant_name":"Store","user":"Alice","card_last_4":"1234",'
        '"memo":"Material","category":"Supplies","cost_code_id":"04-02-0010",'
        '"cost_code":"Concrete"}'
    )
    expected_digest = "dece9d6aa815a1a377a887098e19591c6f7f3fb4769efacf46cfb44c4c64f5be"

    assert hashlib.sha256(expected_preimage.encode("utf-8")).hexdigest() == expected_digest
    assert row.canonical_fingerprint == expected_digest


@pytest.mark.parametrize(
    ("header", "changed"),
    [
        ("Amount", "999.00"),
        ("External ID", "external-2"),
        ("Approval Status", "Pending"),
        (
            "Receipts Link",
            "https://example.test/transactions/22222222-3333-4444-8555-666666666666",
        ),
    ],
)
def test_canonical_fingerprint_excludes_non_identity_fields(
    tmp_path,
    header: str,
    changed: str,
) -> None:
    base, _ = _parse_one(tmp_path, dict(OTHER_ROW), suffix="-base")
    different, _ = _parse_one(
        tmp_path,
        {**OTHER_ROW, header: changed},
        suffix=f"-{header.replace(' ', '-')}",
    )

    assert different.canonical_fingerprint == base.canonical_fingerprint


def test_form_profiles_allow_extra_columns_but_fail_closed_on_wrong_form(tmp_path) -> None:
    other_path = tmp_path / "other.csv"
    _write_csv(
        other_path,
        [*OTHER_HEADERS, "Future Audit Column"],
        [{**OTHER_ROW, "Future Audit Column": "retained"}],
    )
    rows, report = parse_ramp_artifact(
        str(other_path),
        extract_dir=str(tmp_path / "other-extract"),
        form_key="other_ramp",
    )
    assert len(rows) == 1
    assert report.unknown_columns == ("Future Audit Column",)

    with pytest.raises(ValueError, match="construction_ramp.*required identifying headers"):
        parse_ramp_artifact(
            str(other_path),
            extract_dir=str(tmp_path / "wrong-extract"),
            form_key="construction_ramp",
        )


def test_construction_form_accepts_matching_optional_transaction_link(tmp_path) -> None:
    link = "https://example.test/transactions/tx-1"
    headers = [
        header for header in OTHER_HEADERS if header not in {"Cost Code ID", "Cost Code"}
    ] + [
        "Sage Intacct Cost Code ID",
        "Sage Intacct Cost Code",
        "Transaction Link",
    ]
    row = {
        **{
            key: value
            for key, value in OTHER_ROW.items()
            if key not in {"Cost Code ID", "Cost Code"}
        },
        "Sage Intacct Cost Code ID": OTHER_ROW["Cost Code ID"],
        "Sage Intacct Cost Code": OTHER_ROW["Cost Code"],
        "Receipts Link": link,
        "Transaction Link": link,
    }
    path = tmp_path / "construction.csv"
    _write_csv(path, headers, [row])

    rows, report = parse_ramp_artifact(
        str(path),
        extract_dir=str(tmp_path / "construction-extract"),
        form_key="construction_ramp",
    )

    assert len(rows) == 1
    assert report.form_key == "construction_ramp"


def test_optional_transaction_link_is_validation_and_raw_audit_only(tmp_path) -> None:
    link = "https://example.test/transactions/tx-1"
    base_headers = [
        header for header in OTHER_HEADERS if header not in {"Cost Code ID", "Cost Code"}
    ] + [
        "Sage Intacct Cost Code ID",
        "Sage Intacct Cost Code",
    ]
    base_row = {
        **{
            key: value
            for key, value in OTHER_ROW.items()
            if key not in {"Cost Code ID", "Cost Code"}
        },
        "Sage Intacct Cost Code ID": OTHER_ROW["Cost Code ID"],
        "Sage Intacct Cost Code": OTHER_ROW["Cost Code"],
        "Receipts Link": link,
    }
    without_path = tmp_path / "construction-without-transaction-link.csv"
    with_path = tmp_path / "construction-with-transaction-link.csv"
    _write_csv(without_path, base_headers, [base_row])
    _write_csv(
        with_path,
        [*base_headers, "Transaction Link"],
        [{**base_row, "Transaction Link": link}],
    )

    without = parse_ramp_artifact(
        str(without_path),
        extract_dir=str(tmp_path / "without-extract"),
        form_key="construction_ramp",
    )[0][0]
    with_link = parse_ramp_artifact(
        str(with_path),
        extract_dir=str(tmp_path / "with-extract"),
        form_key="construction_ramp",
    )[0][0]

    assert with_link.canonical == without.canonical
    assert with_link.canonical_content_hash == without.canonical_content_hash
    assert with_link.raw_row_hash != without.raw_row_hash


@pytest.mark.parametrize(
    ("receipts_link", "transaction_link", "message"),
    [
        ("", "", "Receipts Link is required"),
        (
            "https://example.test/receipt",
            "https://example.test/different",
            "Transaction Link must exactly match Receipts Link",
        ),
    ],
)
def test_link_contract_fails_closed(
    tmp_path,
    receipts_link: str,
    transaction_link: str,
    message: str,
) -> None:
    headers = [*OTHER_HEADERS, "Transaction Link"]
    path = tmp_path / "invalid-link.csv"
    _write_csv(
        path,
        headers,
        [
            {
                **OTHER_ROW,
                "Receipts Link": receipts_link,
                "Transaction Link": transaction_link,
            }
        ],
    )

    with pytest.raises(ValueError, match=message):
        parse_ramp_artifact(
            str(path),
            extract_dir=str(tmp_path / "invalid-extract"),
            form_key="other_ramp",
        )


def test_link_uuid_is_not_promoted_to_transaction_id_or_authoritative_record_key(
    tmp_path,
) -> None:
    row, _ = _parse_one(tmp_path, dict(OTHER_ROW))

    assert row.transaction_id == ""
    assert row.occurrence_ordinal == 0
    with pytest.raises(RuntimeError, match="authoritative Ramp record key"):
        _ = row.record_key


def test_flow_adapter_marks_compatibility_record_key_as_provisional(tmp_path) -> None:
    path = tmp_path / "other.csv"
    _write_csv(path, OTHER_HEADERS, [OTHER_ROW, OTHER_ROW])

    rows, report = transform_ramp_artifact_to_flow_rows(
        str(path),
        form_key="other_ramp",
    )

    assert report.form_key == "other_ramp"
    assert len(rows) == 2
    assert {row["identity_version"] for row in rows} == {"ramp.identity.v2"}
    assert {row["record_key_provisional"] for row in rows} == {True}
    assert {row["identity_authority"] for row in rows} == {"parser_provisional"}
    assert {row["occurrence_ordinal"] for row in rows} == {0}
    assert {row["provisional_occurrence_ordinal"] for row in rows} == {1, 2}
    assert all(str(row["record_key"]).startswith("ramp:provisional:") for row in rows)
    assert len({row["record_key"] for row in rows}) == 2
    assert rows[0]["canonical_fields"] == {
        "amount": "300",
        "approval_status": "Cleared",
        "card_last_4": "1234",
        "category": "Supplies",
        "cost_code": "Concrete",
        "cost_code_id": "04-02-0010",
        "has_receipt": "yes",
        "memo": "Material",
        "merchant_name": "Store",
        "project": "Project A",
        "receipts_link": OTHER_ROW["Receipts Link"],
        "transaction_date": "2026-05-31",
        "user": "Alice",
    }


def test_provisional_record_key_is_scoped_by_receipts_link_parent(tmp_path) -> None:
    path = tmp_path / "different-parents.csv"
    first = dict(OTHER_ROW)
    second = dict(OTHER_ROW)
    second["Receipts Link"] = "https://example.test/transactions/different-parent"
    _write_csv(path, OTHER_HEADERS, [first, second])

    rows, _report = transform_ramp_artifact_to_flow_rows(
        str(path),
        form_key="other_ramp",
    )

    assert rows[0]["canonical_fingerprint"] == rows[1]["canonical_fingerprint"]
    assert rows[0]["transaction_parent_hash"] != rows[1]["transaction_parent_hash"]
    assert [row["provisional_occurrence_ordinal"] for row in rows] == [1, 1]
    assert len({row["record_key"] for row in rows}) == 2
    assert all(str(row["transaction_parent_hash"]) in str(row["record_key"]) for row in rows)


def test_server_file_parser_binds_ramp_contract_to_parsed_state(tmp_path) -> None:
    path = tmp_path / "other.csv"
    _write_csv(path, OTHER_HEADERS, [OTHER_ROW])

    parsed = parse_import_path(
        import_type="source_ramp",
        filename=path.name,
        upload_path=str(path),
        import_mode="snapshot",
        form_key="other_ramp",
        snapshot_mode="complete_form",
        identity_version="ramp.identity.v2",
    )

    assert parsed.source_key == "ramp"
    assert parsed.form_key == "other_ramp"
    assert parsed.snapshot_mode == "complete_form"
    assert parsed.identity_version == "ramp.identity.v2"
    assert parsed.rows[0]["record_key_provisional"] is True


def test_source_import_model_requires_ramp_contract_and_rejects_it_elsewhere() -> None:
    common = {
        "source_kind": "source_rows",
        "base_revision": 0,
        "rows": [{"record_key": "provisional"}],
    }

    with pytest.raises(ValidationError, match="source_ramp form_key"):
        SourceImportRequest(source_key="ramp", **common)

    request = SourceImportRequest(
        source_key="ramp",
        import_mode="snapshot",
        form_key=" Construction_Ramp ",
        snapshot_mode=" COMPLETE_FORM ",
        identity_version=" ramp.identity.v2 ",
        **common,
    )
    assert request.form_key == "construction_ramp"
    assert request.snapshot_mode == "complete_form"
    assert request.identity_version == "ramp.identity.v2"

    with pytest.raises(ValidationError, match="Ramp-only"):
        SourceImportRequest(
            source_key="speed_lark",
            form_key="other_ramp",
            snapshot_mode="complete_form",
            identity_version="ramp.identity.v2",
            **common,
        )

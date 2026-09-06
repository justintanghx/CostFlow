"""User-selected supplier columns bind the uploaded source and its preview identity."""

import io
import json

import pytest
from openpyxl import Workbook
from starlette.requests import Request

from business_api.file_imports import parse_import_file
from business_api.secure_file_import_router import _import_request_from_headers
from costflow.services.business_api_source_imports import _pending_identity_slot
from costflow.services.supplier_import_mapping import validate_supplier_mapping


def _workbook():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "供应商"
    sheet.append(["Supplier details"])
    sheet.append(["Company", "Trade", "Code choices", "Number"])
    sheet.append(["E Rivas Plumbing, Inc.", "Plumbing", "22-00-0000; 26-00-0000", "S01"])
    sheet.append([None] * 4)
    content = io.BytesIO()
    workbook.save(content)
    content.seek(0)
    return content


def _mapping():
    return {"sheet": "供应商", "header_row": 2,
            "columns": {"vendor_name": 0, "scope_of_work": 1, "scope_cost_codes": 2, "vendor_number": 3}}


def test_explicit_mapping_preserves_source_rows_and_multiple_codes():
    parsed = parse_import_file(import_type="vendor_master", filename="suppliers.xlsx",
                               stream=_workbook(), column_mapping=_mapping())
    assert parsed.rows == [{"vendor_name": "E Rivas Plumbing, Inc.", "scope_of_work": "Plumbing",
                            "scope_cost_codes": "22-00-0000; 26-00-0000", "vendor_number": "S01",
                            "source_sheet": "供应商", "source_row": 3}]


@pytest.mark.parametrize("columns", [{}, {"vendor_name": True}, {"vendor_name": -1},
                                    {"vendor_name": 0, "scope_cost_codes": 0}, {"vendor_name": 0, "raw_json": 1}])
def test_mapping_rejects_missing_duplicated_or_unknown_columns(columns):
    with pytest.raises(ValueError):
        validate_supplier_mapping({**_mapping(), "columns": columns})


def test_mapping_is_transported_as_ascii_and_changes_recoverable_identity(tmp_path):
    headers = [(b"x-costflow-import-type", b"vendor_master"), (b"x-costflow-base-revision", b"0"),
               (b"x-costflow-column-mapping", json.dumps(_mapping(), ensure_ascii=True).encode("ascii"))]
    request = _import_request_from_headers(Request({"type": "http", "headers": headers}))
    assert request.column_mapping == _mapping()
    path = tmp_path / "suppliers.xlsx"
    path.write_bytes(_workbook().getvalue())
    first = _pending_identity_slot(org_id="local", import_type="vendor_master", file_path=str(path), column_mapping=_mapping())
    second = _pending_identity_slot(org_id="local", import_type="vendor_master", file_path=str(path),
                                    column_mapping={**_mapping(), "columns": {"vendor_name": 0}})
    assert first != second


def test_supplier_mapping_dialog_uses_selected_columns_before_upload(qtbot, tmp_path):
    from PyQt6.QtWidgets import QDialogButtonBox

    from costflow.views.supplier_import_dialog import SupplierImportDialog

    path = tmp_path / "suppliers.xlsx"
    path.write_bytes(_workbook().getvalue())
    dialog = SupplierImportDialog(str(path))
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: not dialog.worker.isRunning())
    qtbot.waitUntil(lambda: dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled())
    dialog.header.setValue(2)
    for field, col in _mapping()["columns"].items():
        dialog.columns[field].setCurrentIndex(col + 1)
    assert dialog.selection() == _mapping()
    dialog.accept()
    assert dialog.result() == dialog.DialogCode.Accepted

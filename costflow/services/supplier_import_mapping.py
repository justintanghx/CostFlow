"""Shared, explicit supplier column selection; original workbook bytes stay intact."""

from collections.abc import Mapping

SUPPLIER_IMPORT_ALIASES = {
    "vendor_id": ("vendor id", "vendor_id", "供应商编号", "供应商id"),
    "vendor_number": ("vendor number", "vendor_number", "供应商编号", "编号"),
    "vendor_name": ("vendor name", "supplier", "supplier name", "供应商名称", "供应商", "收款单位"),
    "scope_of_work": ("scope of work", "承包范围", "供应范围"),
    "scope_cost_codes": ("scope cost codes", "cost codes", "cost code", "承包范围对应科目代码", "科目代码"),
}


def validate_supplier_mapping(mapping):
    if not isinstance(mapping, Mapping) or set(mapping) != {"sheet", "header_row", "columns"}:
        raise ValueError("supplier_column_mapping_invalid")
    sheet, header, columns = mapping["sheet"], mapping["header_row"], mapping["columns"]
    if not isinstance(sheet, str) or not sheet or len(sheet) > 255:
        raise ValueError("supplier_mapping_sheet_required")
    if type(header) is not int or not 1 <= header <= 1048575:
        raise ValueError("supplier_mapping_header_row_invalid")
    if not isinstance(columns, Mapping) or "vendor_name" not in columns:
        raise ValueError("supplier_mapping_name_required")
    if set(columns) - set(SUPPLIER_IMPORT_ALIASES) or any(type(col) is not int or not 0 <= col < 16384 for col in columns.values()):
        raise ValueError("supplier_mapping_columns_invalid")
    if len(set(columns.values())) != len(columns):
        raise ValueError("supplier_mapping_columns_duplicated")
    return {"sheet": sheet, "header_row": header, "columns": dict(columns)}


def mapped_supplier_rows(sheets, mapping):
    mapping = validate_supplier_mapping(mapping)
    values = next((rows for name, rows in sheets if name == mapping["sheet"]), None)
    if values is None or len(values) <= mapping["header_row"]:
        raise ValueError("supplier_mapping_detail_rows_missing")
    columns = mapping["columns"]
    if max(columns.values()) >= len(values[mapping["header_row"] - 1]):
        raise ValueError("supplier_mapping_column_outside_sheet")
    rows = []
    for number, source in enumerate(values[mapping["header_row"]:], mapping["header_row"] + 1):
        row = {key: source[col] if col < len(source) else "" for key, col in columns.items()}
        if not any(str(value or "").strip() for value in row.values()):
            continue
        row.update(source_sheet=mapping["sheet"], source_row=number)
        rows.append(row)
    return rows

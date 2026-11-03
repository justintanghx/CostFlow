"""Turn a reviewed live budget grid into the shared manual-import payload.

Selection, amount column and terminal row are evidence supplied by the source
qualification pass. This adapter does not infer them from a tab title, row order
or largest amount. The same shared row classifier produces the recognition and
the source footer remains the authoritative project total.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from costflow.integrations.lark_api_registry import registered_sources
from costflow.integrations.lark_budget_selection import qualify_budget_sheet
from costflow.paths import project_root
from costflow.services.source_values import money_cell


@dataclass(frozen=True)
class QualifiedBudgetProfile:
    project_name: str
    header_row_number: int
    summary_row_index: int
    column_label_map: dict[str, str]
    amount_column: int
    currency: str = "USD"
    tax_basis: str = "source_unspecified"
    approved_current_source: bool = False
    amount_header_key: str = ""
    project_title_cell: tuple[int, int] | None = None


def reviewed_budget_profiles() -> dict[tuple[str, str, str], QualifiedBudgetProfile]:
    """Load reviewed structural locators, never cached financial values."""
    path = Path(project_root()) / "config" / "lark_budget_qualified_profiles.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("api_budget_profile_catalog_unavailable") from exc
    if (data.get("version") != "reviewed-lark-budget-structure-20261022"
            or data.get("financial_publication_accepted") is not False
            or not isinstance(data.get("profiles"), list)
            or len(data["profiles"]) > 128):
        raise ValueError("api_budget_profile_catalog_invalid")
    profiles = {}
    for row in data["profiles"]:
        if not isinstance(row, dict) or row.get("runtime_profile_enabled") is not True:
            continue
        source, token, sheet = (row.get(key) for key in
                                ("source_id", "document_token", "sheet_id"))
        if (source not in {"budget_directory", "sfh_budget"}
                or any(not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value)
                       for value in (token, sheet))):
            raise ValueError("api_budget_profile_catalog_invalid")
        key = source, token, sheet
        if key in profiles:
            raise ValueError("api_budget_profile_catalog_duplicate")
        label_map = row.get("column_label_map")
        if (not isinstance(label_map, dict) or len(label_map) > 32
                or any(not isinstance(k, str) or not k.isdigit() or not isinstance(v, str)
                       for k, v in label_map.items())):
            raise ValueError("api_budget_profile_catalog_invalid")
        title_cell = row.get("project_title_cell")
        if (title_cell is not None
                and (not isinstance(title_cell, list) or len(title_cell) != 2
                     or any(type(part) is not int or not 0 <= part < 256
                            for part in title_cell))):
            raise ValueError("api_budget_profile_catalog_invalid")
        profiles[key] = QualifiedBudgetProfile(
            project_name="", header_row_number=row["header_row_number"],
            summary_row_index=row["summary_row_index"],
            column_label_map=label_map, amount_column=row["amount_column"],
            currency=row["currency"], tax_basis=row["tax_basis"],
            approved_current_source=True,
            amount_header_key="budget" if source == "budget_directory" else "costestimate",
            project_title_cell=tuple(title_cell) if title_cell is not None else None,
        )
    return profiles


def linked_sfh_budget_profile(proof: dict, grid, receipt) -> QualifiedBudgetProfile:
    """Qualify a new SFH tab from a live summary link and direct total reference.

    Only the established A/B, D/E/F and J header layout is accepted here.
    Different layouts remain unpublished until their structure is qualified.
    No observed financial value is pinned into the profile.
    """
    if (not isinstance(proof, dict) or proof.get("kind") != "sfh_summary_link"
            or proof.get("summary_sheet_id") != "8MC0X5"
            or proof.get("target_sheet_id") != getattr(grid, "sheet_id", None)
            or not isinstance(proof.get("linked_project_name"), str)
            or not proof["linked_project_name"].strip()
            or len(proof["linked_project_name"].encode("utf-8")) > 512
            or type(proof.get("summary_total_row")) is not int
            or type(getattr(receipt, "rows", None)) is not int
            or type(getattr(receipt, "columns", None)) is not int
            or not 10 <= receipt.columns <= 256
            or not 2 <= proof["summary_total_row"] <= receipt.rows):
        raise ValueError("api_sfh_linked_profile_unqualified")
    source = grid.complete(rows=receipt.rows, columns=receipt.columns)

    def header_at(row, column, label):
        return (0 <= row < min(receipt.rows, 64)
                and isinstance(source[row][column], str)
                and re.sub(r"[^a-z0-9]", "", source[row][column].casefold()) == label)

    headers = [row for row in range(min(receipt.rows, 64))
               if header_at(row, 9, "costestimate")]
    if len(headers) != 1:
        raise ValueError("api_sfh_linked_profile_header_unqualified")
    header = headers[0]
    required = {0: "costcodes", 1: "description", 3: "quantity",
                4: "unit", 5: "unitprice"}
    if (header >= proof["summary_total_row"] - 1
            or any(not any(header_at(row, column, label)
                           for row in (header - 1, header, header + 1))
                   for column, label in required.items())):
        raise ValueError("api_sfh_linked_profile_header_unqualified")
    column_map = {"0": "cost_code", "1": "description", "3": "quantity",
                  "4": "unit", "5": "unit_price", "9": "budget"}
    if any(header_at(row, 2, "notes") or header_at(row, 2, "remarks")
           for row in (header - 1, header, header + 1)):
        column_map["2"] = "remark"
    return QualifiedBudgetProfile(
        project_name=proof["linked_project_name"].strip(),
        header_row_number=header + 1,
        summary_row_index=proof["summary_total_row"] - 1,
        column_label_map=column_map, amount_column=9,
        approved_current_source=True, amount_header_key="costestimate",
    )


def budget_candidate_from_grid(source_id, document_token, sheet_id, proof, grid,
                               receipt, *, profile: QualifiedBudgetProfile,
                               project_identity, cost_code_index, project_source_name=""):
    """Require source proof, then use the shared budget writer on the full grid."""
    if source_id not in {"budget_directory", "sfh_budget"}:
        raise ValueError("api_budget_source_unqualified")
    if (not isinstance(profile, QualifiedBudgetProfile)
            or not isinstance(proof, dict) or not proof
            or not ((isinstance(project_identity, (list, tuple)) and project_identity
                     and not project_source_name)
                    or (project_identity is None and isinstance(project_source_name, str)
                        and project_source_name.strip()))
            or not profile.approved_current_source
            or profile.currency != "USD"
            or profile.tax_basis not in {"inclusive", "exclusive", "source_unspecified"}):
        raise ValueError("api_budget_profile_unqualified")
    rows, columns = getattr(receipt, "rows", None), getattr(receipt, "columns", None)
    if (type(rows) is not int or type(columns) is not int
            or type(profile.header_row_number) is not int
            or type(profile.summary_row_index) is not int
            or type(profile.amount_column) is not int
            or not 1 <= profile.header_row_number <= 64
            or not profile.header_row_number <= profile.summary_row_index < rows
            or not 0 <= profile.amount_column < columns
            or profile.column_label_map.get(str(profile.amount_column)) != "budget"):
        raise ValueError("api_budget_profile_unqualified")
    # The static user decisions and observed collector proof are separate.
    issues = list(qualify_budget_sheet(source_id, {
        "source_document_token": document_token,
        "scan": {"sheet_name": sheet_id},
        "source_selection": proof,
    }))
    # Sheets values/formulas do not include XLSX outline levels. The shared
    # code-tree projection still runs, but outline-only parent relationships
    # cannot be checked against the original workbook here.
    issues.append("budget_outline_not_captured")
    source = grid.complete(rows=rows, columns=columns)
    header = source[profile.header_row_number - 1]
    amount_header = header[profile.amount_column]
    if not isinstance(amount_header, str) or not amount_header.strip():
        raise ValueError("api_budget_header_unqualified")
    if (profile.amount_header_key
            and re.sub(r"[^a-z0-9]", "", amount_header.casefold()) != profile.amount_header_key):
        raise ValueError("api_budget_header_changed")
    source_total = money_cell({"total": source[profile.summary_row_index][profile.amount_column]},
                              "total", currency=profile.currency)
    if source_total.presence != "value":
        raise ValueError("api_budget_source_total_unqualified")
    version = grid.shared_payload(
        rows=rows, columns=columns, column_label_map=profile.column_label_map,
        header_row_number=profile.header_row_number,
        summary_row_index=profile.summary_row_index,
        project_id="qualification-only", project_name=profile.project_name,
        index=cost_code_index, currency=profile.currency,
        amount_column=profile.amount_column,
    )
    if Decimal(str(version["budget_amount"])) != source_total.amount:
        raise ValueError("api_budget_shared_total_mismatch")
    code_columns = [int(column) for column, role in profile.column_label_map.items()
                    if role == "cost_code"]
    if len(code_columns) != 1 or code_columns[0] >= len(header):
        raise ValueError("api_budget_code_column_unqualified")
    code_column = code_columns[0]
    code_header = header[code_column]
    canonical_code = isinstance(code_header, str) and code_header.strip().casefold() in {
        "cost code", "cost codes", "costcode", "costcodes",
        "成本代码", "成本编码", "成本码",
    }
    if not canonical_code and code_header not in (None, ""):
        raise ValueError("api_budget_item_column_unqualified")
    tenant = next(item.tenant for item in registered_sources() if item.source_id == source_id)
    candidate = {
        "identity": [tenant, "international", document_token, sheet_id],
        "source_document_token": document_token,
        "source_selection": proof,
        "approved_current_source": True,
        "validated_total": str(source_total.amount),
        "summary_row_index": profile.summary_row_index,
        "source_item_is_canonical_cost_code": canonical_code,
        "source_item_column": code_column,
        "qualification_issues": issues,
        "layout": {
            "formal_sheet_ids": [sheet_id], "code_headers": [code_header] if canonical_code else [],
            "amount_headers": [amount_header], "end_labels": ["Total"],
            "code_pattern": ".*", "currency": profile.currency,
            "tax_basis": profile.tax_basis,
        },
        "scan": grid.publication_scan(version, rows=rows, columns=columns,
                                      amount_column=profile.amount_column),
    }
    if project_identity is None:
        candidate["project_source_name"] = project_source_name.strip()
    else:
        candidate["project_identity"] = list(project_identity)
    return candidate

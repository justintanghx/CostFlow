"""Assemble one fully observed Sheets grid for the shared budget importer.

The caller supplies qualified project, column and final-total evidence. This
module neither chooses a workbook tab nor treats API row order as an identity.
"""

from __future__ import annotations

import re
from copy import deepcopy

_RANGE = re.compile(r"(?P<sheet>[A-Za-z0-9_-]+)!(?P<left>[A-Z]+)(?P<first>[1-9]\d*):"
                    r"(?P<right>[A-Z]+)(?P<last>[1-9]\d*)\Z")


def _column(label: str) -> int:
    result = 0
    for letter in label:
        result = result * 26 + ord(letter) - 64
    return result - 1


class LarkBudgetGrid:
    """Page-bounded per-sheet assembly; only one sheet should be active at once."""

    def __init__(self, sheet_id: str):
        if not sheet_id:
            raise ValueError("budget_sheet_id_required")
        self.sheet_id = sheet_id
        self.regions = []
        self.values = {}
        self.formulas = {}
        self.covered_cells = 0
        self.retained_bytes = 0

    def add_page(self, region: str, values: list[list], formulas: list[list]):
        match = _RANGE.fullmatch(region)
        if not match or match["sheet"] != self.sheet_id:
            raise ValueError("budget_range_identity_changed")
        top, bottom = int(match["first"]) - 1, int(match["last"]) - 1
        left, right = _column(match["left"]), _column(match["right"])
        height, width = bottom - top + 1, right - left + 1
        if (height < 1 or width < 1 or bottom >= 100_000 or right >= 256
                or height * width > 1_000_000 or len(values) > height
                or len(formulas) > height
                or any(not isinstance(row, list) or len(row) > width
                       for row in values + formulas)):
            raise ValueError("budget_range_shape_invalid")
        if any(not (bottom < old_top or top > old_bottom or right < old_left
                    or left > old_right)
               for old_top, old_bottom, old_left, old_right in self.regions):
            raise ValueError("budget_range_overlap")
        if len(self.regions) >= 1000 or self.covered_cells + height * width > 1_000_000:
            raise ValueError("budget_grid_capacity")
        added_bytes = sum(len(str(value).encode("utf-8"))
                          for page in (values, formulas) for row in page
                          for value in row if value not in (None, ""))
        if self.retained_bytes + added_bytes > 8 * 1024 * 1024:
            raise ValueError("budget_grid_byte_bound")
        self.regions.append((top, bottom, left, right))
        self.covered_cells += height * width
        self.retained_bytes += added_bytes
        for target, page in ((self.values, values), (self.formulas, formulas)):
            for row_offset, row in enumerate(page):
                for column_offset, value in enumerate(row):
                    if value not in (None, ""):
                        target[top + row_offset, left + column_offset] = value

    def complete(self, *, rows: int, columns: int) -> list[list]:
        if (type(rows) is not int or type(columns) is not int
                or not 1 <= rows <= 100_000 or not 1 <= columns <= 256
                or rows * columns != self.covered_cells
                or any(bottom >= rows or right >= columns
                       for _, bottom, _, right in self.regions)):
            raise ValueError("budget_grid_incomplete")
        grid = [[None] * columns for _ in range(rows)]
        for (row, column), value in self.values.items():
            grid[row][column] = value
        return grid

    def shared_payload(self, *, rows: int, columns: int, column_label_map: dict,
                       header_row_number: int, summary_row_index: int, project_id: str,
                       project_name: str, index, currency: str, amount_column: int,
                       source_file_name: str = "") -> dict:
        """Use the same business row-role and source-total rule as manual import."""
        from costflow.services.project_budget_workbook import build_provider_budget_payload

        grid = self.complete(rows=rows, columns=columns)
        if column_label_map.get(str(amount_column)) != "budget":
            raise ValueError("budget_amount_column_unqualified")
        amount_formulas = [[None] for _ in range(rows)]
        for (row, column), value in self.formulas.items():
            if column == amount_column:
                amount_formulas[row][0] = value
        return build_provider_budget_payload(
            grid, column_label_map=column_label_map,
            header_row_number=header_row_number, summary_row_index=summary_row_index,
            project_id=project_id, project_name=project_name, index=index,
            currency=currency, amount_formulas=amount_formulas,
            source_file_name=source_file_name, source_sheet_name=self.sheet_id,
        )

    def publication_scan(self, version: dict, *, rows: int, columns: int,
                         amount_column: int) -> dict:
        """Keep shared normalized display plus exact unformatted money cells.

        The existing business writer reuses this scan. Currency-formatted
        display strings must not replace the API's numeric footer authority.
        """
        source = self.complete(rows=rows, columns=columns)
        grid = deepcopy(version["snapshot"])
        if (type(amount_column) is not int or not 0 <= amount_column < columns
                or len(grid["values"]) != rows):
            raise ValueError("budget_publication_scan_invalid")
        for row_no, row in enumerate(source):
            if amount_column < len(row) and type(row[amount_column]) in (int, float):
                grid["values"][row_no][amount_column] = row[amount_column]
        return {"sheet_name": self.sheet_id,
                "header_row_number": version["header_row_number"],
                "column_label_map": version["column_label_map"],
                "original_columns": version["original_columns"],
                "grid": grid}

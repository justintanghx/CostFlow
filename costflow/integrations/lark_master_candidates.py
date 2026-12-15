"""Map complete, pinned Lark directory columns into existing master candidates.

Rows are only source observations. Publication still belongs to the shared
entity binding and manual-ownership path, never to this acquisition adapter.
"""

from __future__ import annotations

import re

from .lark_business_mapping import directory_entries, name_key

MASTER_COLUMNS = {
    "project_master": ((2, "B", "Name"), (4, "D", "Category"),
                       (5, "E", "Project status"), (6, "F", "Type/New address")),
    "vendor_master": ((1, "A", "Vendor ID"), (2, "B", "Vendor Name"),
                      (3, "C", "Entity Type")),
}

_REGION = re.compile(r"(?P<sheet>[A-Za-z0-9_-]+)!(?P<col>[A-Z]+)(?P<first>[1-9]\d*):"
                     r"(?P=col)(?P<last>[1-9]\d*)\Z")
_NAME = {"project_master": "Name", "vendor_master": "Vendor Name"}


def _sheet_name(value: object) -> str:
    """Use displayed text from a Sheets hyperlink without treating its URL as identity."""
    if isinstance(value, str):
        result = value
    elif isinstance(value, list) and value and all(
        isinstance(segment, dict)
        and segment.get("type") in {"text", "url"}
        and isinstance(segment.get("text"), str)
        and set(segment) <= {"type", "text", "link", "cellPosition", "segmentStyle"}
        and ("segmentStyle" not in segment
             or (isinstance(segment["segmentStyle"], dict)
                 and len(segment["segmentStyle"]) <= 32))
        and (segment.get("type") != "url" or isinstance(segment.get("link"), str))
        for segment in value
    ):
        result = "".join(segment["text"] for segment in value)
    else:
        raise ValueError("lark_master_name_invalid")
    if not result.strip() or len(result.encode("utf-8")) > 512:
        raise ValueError("lark_master_name_invalid")
    return result


class MasterCandidateMapper:
    """Keep only approved selected columns, with complete row-range evidence."""

    def __init__(self, source_id: str, *, document_token: str, sheet_id: str,
                 tenant: str = "z1wxnr4c1l", stable_project_identity: bool = False,
                 project_hierarchy: bool = False):
        if source_id not in _NAME or not document_token or not sheet_id or not tenant:
            raise ValueError("lark_master_source_invalid")
        self.source_id = source_id
        self.document_token = document_token
        self.sheet_id = sheet_id
        self.tenant = tenant
        self.stable_project_identity = stable_project_identity and source_id == "project_master"
        self.approved_columns = MASTER_COLUMNS[source_id]
        if self.stable_project_identity:
            self.approved_columns = ((1, "A", "Project ID"), *self.approved_columns)
        self.project_hierarchy = project_hierarchy and self.stable_project_identity
        if self.project_hierarchy:
            self.approved_columns = tuple(sorted((*self.approved_columns, (3, "C", "Parent ID"))))
        self.columns = {letter: header for _, letter, header in self.approved_columns}
        self.project_id_formula_rows: set[int] = set()
        self.observed: dict[str, dict[int, object]] = {letter: {} for letter in self.columns}

    def add_page(self, region: str, values: list[list], formulas: list[list]) -> None:
        match = _REGION.fullmatch(region)
        if not match or match["sheet"] != self.sheet_id or match["col"] not in self.columns:
            raise ValueError("lark_master_range_unapproved")
        col = match["col"]
        first, last = int(match["first"]), int(match["last"])
        if last < first or last > 5000 or len(values) > last - first + 1:
            raise ValueError("lark_master_range_incomplete")
        if formulas and (len(formulas) > last - first + 1
                         or any(len(row) > 1 for row in formulas)):
            raise ValueError("lark_master_formula_range_invalid")
        if any(not isinstance(row, list) or len(row) > 1 for row in values):
            raise ValueError("lark_master_value_shape_invalid")
        if self.stable_project_identity and col == "A":
            if any(not isinstance(row, list) for row in formulas):
                raise ValueError("lark_master_formula_range_invalid")
            self.project_id_formula_rows.update(
                first + offset for offset, cells in enumerate(formulas)
                if cells and isinstance(cells[0], str) and cells[0].lstrip().startswith("="))
        target = self.observed[col]
        for row_no in range(first, last + 1):
            if row_no in target:
                raise ValueError("lark_master_range_overlap")
            offset = row_no - first
            target[row_no] = values[offset][0] if offset < len(values) and values[offset] else None

    def candidates(self, *, previous_project_ids: dict[str, str] | None = None) -> tuple[dict, ...]:
        expected_rows = {frozenset(column) for column in self.observed.values()}
        if len(expected_rows) != 1 or not expected_rows or not next(iter(expected_rows)):
            raise ValueError("lark_master_columns_incomplete")
        rows = next(iter(expected_rows))
        if rows != frozenset(range(1, max(rows) + 1)):
            raise ValueError("lark_master_range_gap")
        for col, header in self.columns.items():
            if self.observed[col][1] != header:
                raise ValueError("lark_master_header_changed")
        if self.project_id_formula_rows:
            raise ValueError("lark_master_project_id_formula")
        entries = []
        project_ids = set()
        vendor_ids = set()
        name_counts: dict[str, int] = {}
        name_col = next(col for col, header in self.columns.items() if header == _NAME[self.source_id])
        for row_no in range(2, max(rows) + 1):
            name = self.observed[name_col][row_no]
            if name is None or name == "":
                if any(self.observed[col][row_no] not in (None, "") for col in self.columns
                       if col != "A" or self.stable_project_identity):
                    raise ValueError("lark_master_orphan_metadata")
                continue
            label = _sheet_name(name)
            if self.source_id == "vendor_master":
                try:
                    source_id = _sheet_name(self.observed["A"][row_no]).strip()
                except ValueError:
                    raise ValueError("lark_master_source_id_invalid") from None
                if len(source_id.encode("utf-8")) > 256 or source_id in vendor_ids:
                    raise ValueError("lark_master_source_id_missing_or_duplicate")
                vendor_ids.add(source_id)
                name_counts[name_key(label)] = name_counts.get(name_key(label), 0) + 1
                entries.append({"name": label, "source_id": source_id, "row_no": row_no})
            elif self.stable_project_identity:
                source_id = self.observed["A"][row_no]
                if (self.project_hierarchy and previous_project_ids
                        and (source_id is None or isinstance(source_id, str) and not source_id.strip())):
                    # The prior source binding is only for catalog continuity.
                    # Do not modify the raw grid or match expenses by number.
                    source_id = previous_project_ids.get(label)
                if not isinstance(source_id, str) or not source_id.strip():
                    raise ValueError("lark_master_source_id_invalid")
                if len(source_id.encode("utf-8")) > 256 or source_id in project_ids:
                    raise ValueError("lark_master_source_id_missing_or_duplicate")
                project_ids.add(source_id)
                entry = {"name": label, "source_id": "project-id:" + source_id}
                if self.project_hierarchy:
                    parent = self.observed["C"][row_no]
                    if parent is None:
                        parent = ""
                    if (not isinstance(parent, str) or parent != parent.strip()
                            or len(parent.encode("utf-8")) > 256
                            or any(ord(ch) < 32 for ch in parent)):
                        raise ValueError("lark_master_parent_id_invalid")
                    entry["parent_source_id"] = parent
                entries.append(entry)
            else:
                entries.append({"name": label})
        identity = (self.tenant, "international", self.document_token, self.sheet_id)
        if self.source_id == "project_master":
            resolved = directory_entries(
                entries, source_identity=identity, name_column="name",
                identity_column="source_id" if self.stable_project_identity else None)
            result = tuple({"identity": list(item.source_identity),
                            "values": {"project_name": item.name,
                                       "project_number": (item.source_identity[4][11:]
                                                          if self.stable_project_identity else "")}}
                           for item in resolved)
            if self.project_hierarchy:
                parents = {item["source_id"][11:]: item["parent_source_id"] for item in entries}
                validate_project_parent_ids(parents)
                for candidate in result:
                    candidate["parent_source_id"] = parents[candidate["identity"][4][11:]]
            return result
        # Vendor ID distinguishes source rows, not real-world business subjects.
        # Equal display names remain ambiguous for new name-only recognition;
        # existing entities need explicit, revision-checked adoption.
        return tuple({"identity": [*identity, "vendor-id:" + item["source_id"]],
                      "values": {"vendor_name": item["name"].strip(),
                                 "vendor_number": item["source_id"]},
                      "source_records": [{"sheet_row": item["row_no"],
                                          "source_vendor_id": item["source_id"]}],
                      "same_name_source_count": name_counts[name_key(item["name"])]}
                     for item in entries)


def validate_project_parent_ids(parents: dict[str, str]) -> None:
    """Validate explicit source relations; names and ID prefixes are never parents."""
    if any(parent and parent not in parents for parent in parents.values()):
        raise ValueError("lark_master_parent_missing")
    for child, parent in parents.items():
        seen = {child}
        while parent:
            if parent in seen:
                raise ValueError("lark_master_parent_cycle")
            seen.add(parent)
            parent = parents[parent]

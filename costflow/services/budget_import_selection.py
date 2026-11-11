"""Explicit workbook choices; local discovery never becomes financial authority."""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation

from .budget_workbook_reader import MAX_SELECTED_CELLS, validate_budget_selection


class BudgetProjectCatalogUnavailable(RuntimeError):
    """The local budget chooser has no verified project directory yet."""

    code = "budget_project_catalog_unavailable"


class BudgetImportBatchFailed(RuntimeError):
    """Keep the failed group's diagnostics and the confirmed batch progress."""

    def __init__(self, error, *, completed_groups: int, total_groups: int):
        super().__init__(
            f"{completed_groups}/{total_groups} groups completed; "
            f"stopped at group {completed_groups + 1}. "
            f"Completed groups remain imported. {error}"
        )
        self.completed_groups = completed_groups
        self.total_groups = total_groups
        self.code = str(getattr(error, "code", "") or type(error).__name__)
        self.status = int(getattr(error, "status", 0) or 0)
        self.operation_id = str(getattr(error, "operation_id", "") or "")
        self.diagnostics_id = str(getattr(error, "diagnostics_id", "") or "")
        self.retryable = bool(getattr(error, "retryable", False))


def _amount(value):
    try:
        result = Decimal(str(value).replace("$", "").replace(",", "").strip())
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


class BudgetImportSelection:
    def __init__(self, catalog, projects):
        self.catalog = catalog
        self.sheets = {row["sheet_name"]: row for row in catalog.get("sheets", [])}
        self.projects = {
            str(row["project_id"]): dict(row)
            for row in projects
            if row.get("project_id") and row.get("project_name")
        }
        self.chosen = []

    def summary_candidates(self, sheet_name, column):
        sheet = self.sheets[sheet_name]
        source = next(c for c in sheet["amount_columns"] if c["column"] == column)
        rows = {}

        def add(row, value, label):
            if (
                type(row) is int
                and row > sheet["header"]["header_row_number"]
                and _amount(value) is not None
            ):
                entry = rows.setdefault(row, {"row": row, "amount": str(value), "labels": []})
                if label and label not in entry["labels"]:
                    entry["labels"].append(label)

        for item in source.get("summary_row_candidates", []):
            add(item["row"], item["amount"], " | ".join(item.get("labels", [])))
        for item in source.get("source_rows", []):
            add(item["row"], item["amount"], str(item["cost_code"]))
        for ref in source.get("source_total_references", []):
            add(ref["target_row"], ref["target_value"], f"{ref['formula']} (source reference)")
        add(
            source.get("heuristic_summary_row"),
            source.get("heuristic_summary_amount"),
            "candidate; review source role",
        )
        return [rows[key] for key in sorted(rows)]

    def add(self, sheet_name, project_id, column, summary_row):
        if project_id not in self.projects:
            raise ValueError("budget_selection_choose_project")
        sheet = self.sheets.get(sheet_name)
        if not sheet or not sheet.get("amount_columns"):
            raise ValueError("budget_selection_choose_version")
        if not any(c["column"] == column for c in sheet["amount_columns"]):
            raise ValueError("budget_selection_choose_column")
        if not any(c["row"] == summary_row for c in self.summary_candidates(sheet_name, column)):
            raise ValueError("budget_selection_choose_summary")
        choice = {
            "sheet_name": sheet_name,
            "project_id": project_id,
            "budget_column": column,
            "summary_row": summary_row,
        }
        trial = [c for c in self.chosen if c["sheet_name"] != sheet_name] + [choice]
        self._validate(trial)
        self.chosen = trial

    def remove(self, sheet_name):
        self.chosen = [c for c in self.chosen if c["sheet_name"] != sheet_name]

    def _validate(self, choices):
        mapping = {"file_sha256": self.catalog["file_sha256"], "sheets": choices}
        validate_budget_selection(mapping)
        cells = sum(
            self.sheets[c["sheet_name"]]["rows"] * self.sheets[c["sheet_name"]]["columns"]
            for c in choices
        )
        if cells > MAX_SELECTED_CELLS:
            raise ValueError("budget_selected_cells_limit")
        if (
            len(json.dumps(mapping, ensure_ascii=True, separators=(",", ":")).encode("ascii"))
            > 8192
        ):
            raise ValueError("budget_selection_header_limit")
        return mapping

    def selection(self):
        return self._validate([dict(row) for row in self.chosen])

    def preview_text(self, english=False):
        lines = [
            "Local selection; not uploaded or imported."
            if english
            else "本地选择预览，尚未上传或导入。"
        ]
        lines.append(
            f"Selected versions: {len(self.chosen)}; other worksheets remain unselected."
            if english
            else f"本组选定 {len(self.chosen)} 个预算版本；其余页签未选择。"
        )
        for choice in self.chosen:
            sheet = self.sheets[choice["sheet_name"]]
            col = next(c for c in sheet["amount_columns"] if c["column"] == choice["budget_column"])
            total = next(
                c
                for c in self.summary_candidates(choice["sheet_name"], col["column"])
                if c["row"] == choice["summary_row"]
            )
            project = self.projects[choice["project_id"]]["project_name"]
            start, summary = sheet["header"]["header_row_number"] + 1, choice["summary_row"]
            if english:
                lines.extend(
                    [
                        f"{project} ← {choice['sheet_name']}",
                        f"Source total: row {summary}, column {col['column']} ({col['label']}): {total['amount']}",
                        f"Source body read range: {start}–{sheet['rows']}. Headers, the selected summary and qualified project footer/reference rows are excluded from detail recognition; later coded rows remain eligible.",
                    ]
                )
            else:
                lines.extend(
                    [
                        f"{project} ← {choice['sheet_name']}",
                        f"总额来源：第 {summary} 行、第 {col['column']} 列（{col['label']}）：{total['amount']}",
                        f"源表正文读取区间：{start}–{sheet['rows']} 行；表头、指定总额行和已识别的项目费用/参考行不作为科目明细；总额行之后的有码行仍参与识别。",
                    ]
                )
        lines.append(
            "Source parent/child and repeated-code rows are retained; no automatic deduplication, balancing or sum of overlapping scopes. The server verifies the source roles before confirmation."
            if english
            else "父项、子项及同码多行保留原值，不自动去重、平账或相加求项目总额；项目费用和参考行由云端按源表角色复核。"
        )
        return "\n".join(lines)


def format_budget_server_preview(label, preview, english=False):
    report = preview.get("report") or {}
    budget = report["budget"]
    lines = [
        (f"{label}: server preview; not imported" if english else f"{label}：云端预览，尚未导入"),
        (
            f"Budget versions: {budget['version_records']}; source coded rows: {budget['source_coded_rows']}"
            if english
            else f"预算版本 {budget['version_records']} 个；原表有码行 {budget['source_coded_rows']} 行（含层级和重复）"
        ),
    ]
    for sheet in budget.get("selected_sheets", []):
        lines.append(
            f"{sheet['sheet_name']} — "
            + (
                f"source row {sheet.get('selected_summary_row')}: {sheet.get('selected_summary_amount')}"
                if english
                else f"源总额行 {sheet.get('selected_summary_row')}：{sheet.get('selected_summary_amount')}"
            )
        )
        if sheet.get("budget_column") is not None:
            lines.append(
                f"Amount column: {sheet['budget_column']}"
                if english
                else f"金额列：第 {sheet['budget_column']} 列"
            )
        if sheet.get("detail_start_row") is not None:
            text = (
                f"Source body range {sheet['detail_start_row']}–{sheet['detail_end_row']}; selected summary excluded; project footer/reference rows excluded: "
                if english
                else f"源表正文区间 {sheet['detail_start_row']}–{sheet['detail_end_row']}；排除指定总额行及项目费用/参考行："
            )
            lines.append(text + ", ".join(map(str, sheet.get("excluded_project_footer_rows", []))))
        duplicate_count = len(sheet.get("repeated_codes", {}))
        lines.append(
            f"Repeated codes: {duplicate_count}; source rows retained, no automatic deduplication."
            if english
            else f"同码重复组 {duplicate_count} 个；保留源行，不自动去重。"
        )
    lines.append(
        "The source total is preserved independently of parent/detail differences. Confirmation is still required."
        if english
        else "项目预算保留指定源总额，父子及明细差额不自动平账。仍需另行确认。"
    )
    return "\n".join(lines)


def budget_selection_groups(model, choices):
    """Keep transport/parser limits internal to a single workbook selection."""
    if not choices:
        raise ValueError("budget_selection_empty")
    if len({c["project_id"] for c in choices}) != len(choices):
        raise ValueError("budget_selection_duplicate_project")
    if len({c["sheet_name"] for c in choices}) != len(choices):
        raise ValueError("budget_selection_duplicate_sheet")
    groups, pending = [], []
    for choice in choices:
        model._validate([choice])
        try:
            model._validate(pending + [choice])
        except ValueError:
            groups.append(model._validate(pending))
            pending = []
        pending.append(dict(choice))
    if pending:
        groups.append(model._validate(pending))
    return groups


def suggest_budget_choices(catalog, projects, file_stem=""):
    """Reuse project recognition for review suggestions, never write ownership."""
    import re

    from costflow.project_map import Project, ProjectIndex, ProjectResolver

    resolver = ProjectResolver(ProjectIndex([
        Project(project_id=str(p["project_id"]), name=p["project_name"])
        for p in projects
    ]))
    suggestions = {}
    for sheet in catalog.get("sheets", []):
        name = sheet["sheet_name"]
        match = resolver.resolve_token(name)
        if not match.project_id and file_stem:
            match = resolver.resolve_token(file_stem)
        columns = sheet.get("amount_columns", [])
        column = columns[0] if len(columns) == 1 else None
        summary = None
        if column:
            # Prefer a uniquely labelled source project total. Do not promote
            # the old "largest amount" heuristic into a financial total.
            labelled = [r["row"] for r in column.get("summary_row_candidates", [])
                        if any(re.fullmatch(r"(?:grand\s*total|project\s*total|total\s*budget|budget\s*total|total|项目总额|预算总额|预算合计|总计|合计)\s*[:：]?", str(v).strip(), re.I)
                               for v in r.get("labels", []))]
            references = {r["target_row"] for r in column.get("source_total_references", [])}
            if len(set(labelled)) == 1:
                summary = labelled[0]
            elif not labelled and len(references) == 1:
                summary = next(iter(references))
        suggestions[name] = {"project_id": match.project_id or "",
                             "budget_column": column["column"] if column else None,
                             "summary_row": summary}
    return suggestions


def budget_preview_matches_selection(preview, expected):
    """Confirm only the exact choices/amounts accepted in the workbook dialog."""
    raw_report = preview.get("report") or {}
    if (raw_report.get("identity_reconciliation") or {}).get("confirm_allowed") is False:
        return False
    report = raw_report.get("budget") or {}
    actual = report.get("selected_sheets") or []
    if report.get("version_records") != len(expected) or len(actual) != len(expected):
        return False
    by_name = {r["sheet_name"]: r for r in actual}
    if len(by_name) != len(expected):
        return False
    for row in expected:
        found = by_name.get(row["sheet_name"], {})
        if any(found.get(key) != row[key] for key in
               ("project_hint", "budget_column", "selected_summary_row")):
            return False
        amount = _amount(found.get("selected_summary_amount"))
        if amount is None or amount != _amount(row["selected_summary_amount"]):
            return False
    return True

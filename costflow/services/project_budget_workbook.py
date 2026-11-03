"""Thin service for the 项目预算 工作簿 import wizard + Excel-faithful render (Feature 2).

Reads each budget sheet with **openpyxl** so the FULL original layout is preserved
(every row incl. the top totals block / section-header / subtotal rows, plus per-cell
value, bold, font/fill color, alignment, number format, merged cells, column widths,
freeze panes and outline level).

Formula cells: openpyxl ``data_only`` only returns values Excel cached. Many shared
templates have no cache → those cells would import blank. So we dual-load (cached
values + formulas) and evaluate uncached formulas with a small dependency-free
calculator (cell refs, ranges, + - * / ^, SUM/AVERAGE/MIN/MAX/ROUND/ABS/IFERROR) —
covering budget math — so no numbers are lost.

Headless (no Qt) so it is unit-testable.
"""

from __future__ import annotations

import datetime as _dt
import os
import re
from decimal import ROUND_HALF_UP, Decimal

from openpyxl.utils import get_column_letter
from openpyxl.utils.cell import coordinate_to_tuple

from ..cost_code import CostCodeIndex
from .budget_import import _as_text
from .budget_recognition import recognize_budget_row
from .cost_code_utils import normalise_cost_code
from .project_budget_import import (
    ProjectBudgetImportService,
    _read_workbook_frames,
    detect_budget_header,
)
from .project_budget_projection import budget_footer_row_roles
from .project_budget_projection import field_index_map as _projection_field_index_map

# ---------------------------------------------------------------------------
# value / style helpers
# ---------------------------------------------------------------------------


def _to_float(value) -> float:
    s = str(value if value is not None else "").strip().replace(",", "").replace("$", "")
    if not s:
        return 0.0
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        f = float(s)
    except (TypeError, ValueError):
        return 0.0
    return -f if neg else f


def _as_num(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        s = value.strip().replace(",", "").replace("$", "")
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            return None
    return None


def _fmt_cell_value(v, number_format: str) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        nf = str(number_format or "")
        if "%" in nf:
            return f"{v * 100:g}%"
        money = "$" if ("$" in nf or "¥" in nf or "USD" in nf.upper()) else ""
        # Match decimal spreadsheet currency display, rather than binary float
        # tie rounding (e.g. 12.345 -> 12.35). Both acquisition paths use this.
        body = f"{int(v):,}" if float(v).is_integer() else f"{Decimal(str(v)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP):,.2f}"
        return money + body
    if isinstance(v, (_dt.datetime, _dt.date)):
        return v.strftime("%Y-%m-%d")
    return str(v)


# ---------------------------------------------------------------------------
# tiny formula calculator (dependency-free; budget math only)
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(
    r"""\s*(?:
        (?P<num>\d+\.?\d*(?:[eE][+-]?\d+)?)
      | (?P<range>\$?[A-Za-z]{1,3}\$?\d+\s*:\s*\$?[A-Za-z]{1,3}\$?\d+)
      | (?P<func>[A-Za-z_][A-Za-z0-9_.]*)\s*\(
      | (?P<ref>\$?[A-Za-z]{1,3}\$?\d+)
      | (?P<op>[+\-*/^&])
      | (?P<lp>\()
      | (?P<rp>\))
      | (?P<comma>,)
      | (?P<str>"(?:[^"]|"")*")
    )""",
    re.VERBOSE,
)
_AGG = {
    "SUM": lambda xs: sum(xs),
    "AVERAGE": lambda xs: (sum(xs) / len(xs)) if xs else None,
    "MIN": lambda xs: min(xs) if xs else None,
    "MAX": lambda xs: max(xs) if xs else None,
}


class _SheetFormulaCalc:
    """Evaluate a worksheet's cell values, computing uncached formulas."""

    def __init__(self, ws_data, ws_formula):
        self._data = ws_data
        self._form = ws_formula
        self._cache: dict[tuple[int, int], object] = {}
        self._busy: set[tuple[int, int]] = set()

    def value(self, r: int, c: int):  # 1-based
        key = (r, c)
        if key in self._cache:
            return self._cache[key]
        if key in self._busy:  # circular reference
            return None
        cached = self._data.cell(r, c).value
        if cached is not None and not (isinstance(cached, str) and cached.startswith("=")):
            self._cache[key] = cached
            return cached
        raw = self._form.cell(r, c).value
        if isinstance(raw, str) and raw.startswith("="):
            self._busy.add(key)
            try:
                out = self._eval(raw[1:])
            except Exception:
                out = None
            self._busy.discard(key)
            self._cache[key] = out
            return out
        self._cache[key] = raw
        return raw

    # ---- recursive-descent evaluator ----
    def _eval(self, expr: str):
        if "!" in expr:  # cross-sheet reference — unsupported
            return None
        toks, pos = [], 0
        while pos < len(expr):
            m = _TOKEN_RE.match(expr, pos)
            if not m or m.end() == pos:
                stripped = expr[pos:].strip()
                if not stripped:
                    break
                return None  # unparseable
            pos = m.end()
            kind = m.lastgroup
            toks.append((kind, m.group(kind)))
        # 解析器状态(_toks/_i)放在实例上, 而 _atom 解析单元格引用时会递归回调
        # value()→_eval() 求被引用格的公式, 那会冲掉**外层**正在解析的 _toks/_i,
        # 使外层公式只算到第一个引用就提前结束 —— 于是 =G8+G40+... 这类合计塌成
        # 只剩第一项(B1 那种只引用字面值的公式因不触发递归而侥幸正确)。这是 owner
        # 报障"公式单元格被清空 / 预算合计严重偏小"的真正根因。存档+恢复让 _eval
        # 可重入, 递归求值返回后外层继续读自己的 token 流。
        saved = (getattr(self, "_toks", None), getattr(self, "_i", 0))
        self._toks, self._i = toks, 0
        try:
            return self._expr()
        finally:
            self._toks, self._i = saved

    def _peek(self):
        return self._toks[self._i] if self._i < len(self._toks) else (None, None)

    def _adv(self):
        tok = self._peek()
        self._i += 1
        return tok

    def _expr(self):
        v = self._term()
        while True:
            k, val = self._peek()
            if k == "op" and val in "+-":
                self._adv()
                rhs = self._term()
                # Excel 把空单元格/空操作数当 0 参与加减(=A1+A2, A2 空 → =A1)。原实现
                # 只要任一操作数为 None 就整体变 None→显示 0, 导致"一个空格毁掉整笔求和":
                # 无缓存的合计公式(=G8+G40+...)里只要有一个空/不可解项, 总额就塌成 0
                # (owner 报障"公式单元格数据被清空"的真因)。这里两边皆 None 才保留 None
                # (整格为空→留空), 否则空操作数按 0 计。
                if v is None and rhs is None:
                    v = None
                else:
                    lv = v if v is not None else 0.0
                    rv = rhs if rhs is not None else 0.0
                    v = lv + rv if val == "+" else lv - rv
            else:
                return v

    def _term(self):
        v = self._factor()
        while True:
            k, val = self._peek()
            if k == "op" and val in "*/":
                self._adv()
                rhs = self._factor()
                if v is None and rhs is None:
                    v = None  # 整格为空 → 留空
                elif val == "*":
                    # Excel: 5 * 空 = 0
                    v = (v if v is not None else 0.0) * (rhs if rhs is not None else 0.0)
                else:
                    # 除法: 分子空当 0; 分母空/0 → 错误(留 None)
                    denom = rhs if rhs is not None else 0.0
                    v = ((v if v is not None else 0.0) / denom) if denom else None
            else:
                return v

    def _factor(self):
        k, val = self._peek()
        if k == "op" and val == "-":
            self._adv()
            v = self._factor()
            return None if v is None else -v
        if k == "op" and val == "+":
            self._adv()
            return self._factor()
        v = self._atom()
        k, val = self._peek()
        if k == "op" and val == "^":
            self._adv()
            rhs = self._factor()
            v = None if (v is None or rhs is None) else v ** rhs
        return v

    def _atom(self):
        k, val = self._adv()
        if k == "num":
            return float(val)
        if k == "ref":
            r, c = coordinate_to_tuple(val.replace("$", ""))
            return _as_num(self.value(r, c))
        if k == "lp":
            v = self._expr()
            if self._peek()[0] == "rp":
                self._adv()
            return v
        if k == "func":
            return self._func(val.rstrip("( ").upper())
        if k in ("range", "str", "comma", "rp", None):
            return None
        return None

    def _func(self, name: str):
        args = []
        if self._peek()[0] != "rp":
            args.append(self._arg())
            while self._peek()[0] == "comma":
                self._adv()
                args.append(self._arg())
        if self._peek()[0] == "rp":
            self._adv()
        nums: list[float] = []
        for a in args:
            if isinstance(a, list):
                nums.extend(x for x in a if isinstance(x, (int, float)))
            elif isinstance(a, (int, float)):
                nums.append(a)
        if name in _AGG:
            return _AGG[name](nums)
        if name == "ROUND":
            return round(nums[0], int(nums[1]) if len(nums) > 1 else 0) if nums else None
        if name == "ABS":
            return abs(nums[0]) if nums else None
        if name in ("IFERROR", "IFNA"):
            first = args[0] if args else None
            if isinstance(first, (int, float)):
                return first
            return args[1] if len(args) > 1 and isinstance(args[1], (int, float)) else None
        return None

    def _arg(self):
        k, val = self._peek()
        if k == "range":
            self._adv()
            a, b = val.split(":")
            r1, c1 = coordinate_to_tuple(a.replace("$", "").strip())
            r2, c2 = coordinate_to_tuple(b.replace("$", "").strip())
            out = []
            for r in range(min(r1, r2), max(r1, r2) + 1):
                for c in range(min(c1, c2), max(c1, c2) + 1):
                    out.append(_as_num(self.value(r, c)))
            return out
        return self._expr()


# ---------------------------------------------------------------------------
# style capture
# ---------------------------------------------------------------------------


def _argb_hex(rgb) -> str:
    if isinstance(rgb, str) and len(rgb) == 8 and re.fullmatch(r"[0-9A-Fa-f]{8}", rgb):
        return "#" + rgb[2:].upper()
    return ""


def _fill_hex(fill) -> str:
    try:
        if fill is not None and fill.patternType == "solid":
            return _argb_hex(getattr(fill.fgColor, "rgb", None))
    except Exception:
        pass
    return ""


def _font_hex(font) -> str:
    try:
        if font is not None and font.color is not None:
            hexv = _argb_hex(getattr(font.color, "rgb", None))
            return "" if hexv in ("", "#000000") else hexv
    except Exception:
        pass
    return ""


def _cell_style(cell) -> dict:
    st: dict = {}
    font = cell.font
    if font is not None and font.bold:
        st["b"] = 1
    fg = _font_hex(font)
    if fg:
        st["fg"] = fg
    bg = _fill_hex(cell.fill)
    if bg:
        st["bg"] = bg
    align = cell.alignment.horizontal if cell.alignment is not None else None
    if align in ("right", "center", "left"):
        st["a"] = align[0]
    return st


def _parse_freeze(freeze_panes) -> tuple[int, int]:
    if not freeze_panes:
        return 0, 0
    m = re.match(r"^([A-Za-z]+)(\d+)$", str(freeze_panes))
    if not m:
        return 0, 0
    from openpyxl.utils import column_index_from_string

    return int(m.group(2)) - 1, column_index_from_string(m.group(1).upper()) - 1


def _plain_grid(values: list[list[str]]) -> dict:
    n_rows = len(values)
    n_cols = max((len(r) for r in values), default=0)
    return {
        "values": [list(r) + [""] * (n_cols - len(r)) for r in values],
        "styles": {}, "merges": [], "col_widths": [0.0] * n_cols,
        "freeze_row": 0, "freeze_col": 0, "outline": [0] * n_rows,
        "recog_merges": [], "n_rows": n_rows, "n_cols": n_cols,
    }


def _source_code_runs_value(runs) -> tuple[str, str] | None:
    """Decode bounded source text and strike flags without choosing a cost code.

    Keep cancelled text for audit. In particular, do not regex-truncate the raw
    concatenation: ``...00`` + struck ``27`` + active ``28`` is code 0028.
    """
    if not isinstance(runs, list) or not 1 <= len(runs) <= 128:
        return None
    if any(not isinstance(part, dict) or set(part) != {"text", "strike_through"}
           or not isinstance(part["text"], str) or type(part["strike_through"]) is not bool
           for part in runs):
        return None
    raw = "".join(part["text"] for part in runs)
    if len(raw.encode("utf-8")) > 4096:
        return None
    active = "".join(part["text"] for part in runs if not part["strike_through"]).strip()
    return raw, active


def _normalize_source_code_grid(grid: dict, label_map: dict, header_row: int, summary_row: int) -> dict:
    """Apply Excel/API source formatting once, without undoing later cell edits."""
    code_column = field_index_map(label_map).get("cost_code")
    runs_by_cell = grid.get("source_code_runs") or {}
    if code_column is None or not isinstance(runs_by_cell, dict):
        return grid
    values = grid.get("values") or []
    normalized = None
    end = summary_row if summary_row >= header_row else len(values) - 1
    for r, row in enumerate(values):
        if not header_row <= r <= end or f"{r},{code_column}" not in runs_by_cell or code_column >= len(row):
            continue
        pair = _source_code_runs_value(runs_by_cell[f"{r},{code_column}"])
        if pair is None:
            raise ValueError("budget_source_code_runs_unqualified")
        raw, active = pair
        # The snapshot can carry original runs after a user changes the code.
        # Only the untouched original concatenation is acquisition metadata.
        if row[code_column] != raw:
            continue
        if not re.fullmatch(r"\d{2}-\d{2}-\d{4}", active):
            raise ValueError("budget_source_code_runs_unqualified")
        if raw != active:
            if normalized is None:
                normalized = [list(cells) for cells in values]
            normalized[r][code_column] = active
    return {**grid, "values": normalized} if normalized is not None else grid


def _grid_from_worksheet(ws_form, calc: _SheetFormulaCalc) -> dict:
    from openpyxl.cell.rich_text import CellRichText, TextBlock

    n_rows = ws_form.max_row or 0
    n_cols = ws_form.max_column or 0
    values = [["" for _ in range(n_cols)] for _ in range(n_rows)]
    styles: dict = {}
    code_runs = {}
    source_formulas = {}
    formula_bytes = 0
    for row in ws_form.iter_rows(min_row=1, max_row=n_rows, max_col=n_cols):
        for cell in row:
            r, c = cell.row - 1, cell.column - 1
            if r < 0 or c < 0:
                continue
            values[r][c] = _fmt_cell_value(calc.value(cell.row, cell.column), cell.number_format)
            if cell.data_type == "f" and isinstance(cell.value, str) and source_formulas is not None:
                formula_bytes += len(cell.value.encode("utf-8"))
                if formula_bytes <= 2 * 1024 * 1024 and len(cell.value) <= 16_384:
                    source_formulas[f"{r},{c}"] = cell.value
                else:
                    # An oversized formula set cannot serve as qualification
                    # evidence. Keep the evaluated grid and existing behavior.
                    source_formulas = None
            if isinstance(cell.value, CellRichText):
                runs = []
                for part in cell.value:
                    struck = part.font.strike if isinstance(part, TextBlock) else None
                    runs.append({"text": part.text if isinstance(part, TextBlock) else str(part),
                                 "strike_through": bool(cell.font.strike if struck is None else struck)})
                code_runs[f"{r},{c}"] = runs
            st = _cell_style(cell)
            if st:
                styles[f"{r},{c}"] = st
    merges = [
        [rng.min_row - 1, rng.min_col - 1, rng.max_row - 1, rng.max_col - 1]
        for rng in ws_form.merged_cells.ranges
    ]
    col_widths = []
    for c in range(1, n_cols + 1):
        dim = ws_form.column_dimensions.get(get_column_letter(c))
        col_widths.append(float(dim.width) if dim is not None and dim.width else 0.0)
    fr, fc = _parse_freeze(ws_form.freeze_panes)
    outline = []
    for r in range(1, n_rows + 1):
        dim = ws_form.row_dimensions.get(r)
        outline.append(int(dim.outline_level) if dim is not None and dim.outline_level else 0)
    return {
        "values": values, "styles": styles, "merges": merges, "col_widths": col_widths,
        "freeze_row": fr, "freeze_col": fc, "outline": outline, "recog_merges": [],
        "n_rows": n_rows, "n_cols": n_cols,
        **({"source_code_runs": code_runs} if code_runs else {}),
        **({"source_formulas": source_formulas} if source_formulas else {}),
    }


def _values_only_grid(ws) -> dict:
    """单 sheet「只读值」网格(扫描预览加速): 不抽逐格样式、不算公式(``cell.value`` 取 Excel
    缓存值), 仅保留值 + 合并区。供 ``read_styled_sheets(with_styles=False)`` 用。"""
    n_rows = ws.max_row or 0
    n_cols = ws.max_column or 0
    values = [["" for _ in range(n_cols)] for _ in range(n_rows)]
    for row in ws.iter_rows(min_row=1, max_row=n_rows, max_col=n_cols):
        for cell in row:
            r, c = cell.row - 1, cell.column - 1
            if r < 0 or c < 0:
                continue
            values[r][c] = _fmt_cell_value(cell.value, cell.number_format)
    merges = [
        [rng.min_row - 1, rng.min_col - 1, rng.max_row - 1, rng.max_col - 1]
        for rng in ws.merged_cells.ranges
    ]
    return {
        "values": values, "styles": {}, "merges": merges, "col_widths": [0.0] * n_cols,
        "freeze_row": 0, "freeze_col": 0, "outline": [0] * n_rows, "recog_merges": [],
        "n_rows": n_rows, "n_cols": n_cols,
    }


def read_styled_sheets(path, *, with_styles: bool = True, only_sheets=None) -> tuple[list[tuple[str, dict]], list[str]]:
    """Return ([(sheet_name, grid)], errors). xlsx → openpyxl; csv → values only.

    加速选项(owner 报障「sheet 多时很慢」):
      * ``with_styles=False``: 只 load 一次(data_only), 逐 sheet 走 :func:`_values_only_grid`
        (跳过逐格样式抽取 + 公式计算) —— 扫描预览阶段用, 比双 load+逐格样式快数倍。
      * ``only_sheets``: 仅解析这些 sheet 名(其余跳过) —— 导入选中 sheet 时用, 避免为没选的
        sheet 做昂贵的带样式解析。"""
    if not path or not os.path.isfile(str(path)):
        return [], ["文件不存在。"]
    want = None if only_sheets is None else {str(s) for s in only_sheets}
    ext = os.path.splitext(str(path))[1].casefold()
    if ext == ".csv":
        frames, errors = _read_workbook_frames(path)
        if errors:
            return [], errors
        out = []
        for name, df in frames.items():
            if want is not None and str(name) not in want:
                continue
            values = [[_as_text(v) for v in row] for row in df.itertuples(index=False, name=None)]
            out.append((str(name), _plain_grid(values)))
        return out, []
    try:
        from openpyxl import load_workbook

        wb_data = load_workbook(path, data_only=True, rich_text=True)
        wb_form = load_workbook(path, data_only=False, rich_text=True) if with_styles else None
    except Exception as exc:
        return [], [f"无法打开 Excel: {exc}"]
    out = []
    if with_styles:
        for ws_form in wb_form.worksheets:
            if want is not None and ws_form.title not in want:
                continue
            ws_data = wb_data[ws_form.title] if ws_form.title in wb_data.sheetnames else ws_form
            out.append((ws_form.title, _grid_from_worksheet(ws_form, _SheetFormulaCalc(ws_data, ws_form))))
    else:
        for ws in wb_data.worksheets:
            if want is not None and ws.title not in want:
                continue
            out.append((ws.title, _values_only_grid(ws)))
    return out, []


# ---------------------------------------------------------------------------
# scan + build
# ---------------------------------------------------------------------------

_DEFAULT_SHEET_RE = re.compile(r"^(sheet|工作表|sheet\d+|工作表\d+|\d+)$", re.IGNORECASE)


def _is_default_sheet_name(name: str) -> bool:
    return bool(_DEFAULT_SHEET_RE.match(str(name or "").strip()))


def scan_budget_files(db, paths, resolver=None, org_id: str = "local") -> list[dict]:
    """One scan dict per sheet across ``paths`` (rich grid + header detection +
    project suggestion). When a sheet has no usable name, the Excel FILE NAME is
    used to match the project instead (#3)."""
    import pandas as pd

    service = ProjectBudgetImportService(db, resolver, org_id=org_id)
    scans: list[dict] = []
    for path in paths:
        file_name = os.path.basename(str(path))
        file_stem = os.path.splitext(file_name)[0]
        # 扫描预览只读值(快); 导入选中 sheet 时再重读完整样式(见 _v2_import_project_budget)。
        sheets, errors = read_styled_sheets(path, with_styles=False)
        if errors:
            scans.append({
                "file_name": file_name, "path": str(path), "sheet_name": "",
                "sheet_scope": "whole_file",
                "grid": _plain_grid([]), "values_only": True,
                "header_row_number": 0, "original_columns": [], "column_label_map": {},
                "suggested_project_id": "", "suggested_project_name": "",
                "match_state": "unmatched", "error_code": "file_read_failed",
                "error": "; ".join(errors),
            })
            continue
        for sheet_name, grid in sheets:
            values = grid["values"]
            frame = pd.DataFrame(values) if values else pd.DataFrame()
            header_row, column_matches = (0, {})
            if not frame.empty:
                header_row, column_matches = detect_budget_header(frame)
            if header_row <= 0:
                header_row = 1
            header_idx = header_row - 1
            original_columns = list(values[header_idx]) if 0 <= header_idx < len(values) else []
            column_label_map = {str(m.source_index): field for field, m in column_matches.items()}
            sug_id, sug_name, state = _suggest_project(
                service, sheet_name, file_stem
            )
            scans.append({
                "file_name": file_name, "path": str(path), "sheet_name": sheet_name,
                "grid": grid, "values_only": True,
                "header_row_number": header_row, "original_columns": original_columns,
                "column_label_map": column_label_map,
                "suggested_project_id": sug_id, "suggested_project_name": sug_name,
                "match_state": state,
                "error_code": "" if "cost_code" in column_matches else "cost_code_missing",
                "error": "",
            })
    return scans


def _suggest_project(service, sheet_name, file_stem):
    """Match by sheet name; fall back to the file name when the sheet name is a
    default/blank placeholder or matched nothing (#3)."""
    try:
        m = service._match_project(sheet_name, single_project_id="")
    except Exception:
        m = None
    sug_id = getattr(m, "project_id", "") if m else ""
    if (not sug_id or _is_default_sheet_name(sheet_name)) and file_stem:
        try:
            alt = service._match_project(file_stem, single_project_id="")
        except Exception:
            alt = None
        if alt is not None and alt.project_id and (
            not sug_id or alt.score >= getattr(m, "score", 0.0)
        ):
            m = alt
            sug_id = alt.project_id
    if m is None:
        return "", "", "unmatched"
    return m.project_id, m.project_name, m.state


def auto_summary_row(values: list[list[str]], amount_col, data_start_row: int) -> int:
    """Among data rows (>= ``data_start_row``) pick the 汇总行: a row whose amount ≈
    the sum of the others, else the row with the largest amount, else -1 (full-sheet
    0-based row index)."""
    if amount_col is None or not values:
        return -1
    idx_amt = []
    for r in range(data_start_row, len(values)):
        row = values[r]
        a = _to_float(row[amount_col]) if 0 <= amount_col < len(row) else 0.0
        idx_amt.append((r, a))
    total = sum(a for _, a in idx_amt)
    best_row, best_amt = -1, 0.0
    for r, a in idx_amt:
        if a <= 0:
            continue
        others = total - a
        if others > 0 and abs(a - others) <= max(1.0, 0.01 * others) and a > best_amt:
            best_row, best_amt = r, a
    if best_row >= 0:
        return best_row
    if idx_amt:
        r, a = max(idx_amt, key=lambda t: t[1])
        if a > 0:
            return r
    return -1


def leaf_detail_sum(grid: dict, column_label_map: dict, header_row_number: int,
                    summary_row_index: int) -> float:
    """Cross-check total without double-counting subtotals.

    Budgets roll up: leaf line → subsection 小计 → section 小计 → grand total. Summing
    every row counts each amount 2-3×. So we sum only **leaf** rows — a row is a leaf
    iff nothing *below it in the hierarchy* carries an amount. The hierarchy level is the
    Cost Code level (L1 ``aa-00-0000`` / L2 ``aa-bb-0000`` / L3 ``aa-bb-cccc``); rows that
    OMIT the code (sub-items / merged) are treated as one level deeper than the coded row
    above them, so a 小计 row with amount-bearing sub-items is excluded and the sub-items
    counted. This makes 明细求和 ≈ the authoritative summary for a consistent budget."""
    values = (grid or {}).get("values") or []
    field_to_idx: dict[str, int] = {}
    for k, f in (column_label_map or {}).items():
        try:
            field_to_idx[f] = int(k)
        except (TypeError, ValueError):
            continue
    amt_i = field_to_idx.get("budget")
    if amt_i is None:
        return 0.0
    cc_i = field_to_idx.get("cost_code")
    rows: list[tuple] = []  # (level | None, amount, is_coded, has_content)
    last_coded_level = 0
    l1_sum = 0.0
    l1_count = 0
    for r in range(int(header_row_number), len(values)):
        if r == summary_row_index:
            continue
        row = values[r]
        amt = _to_float(row[amt_i]) if amt_i < len(row) else 0.0
        code = normalise_cost_code(row[cc_i]) if (cc_i is not None and cc_i < len(row)) else ""
        m = re.match(r"^(\d+)-(\d+)-(\d+)$", code)
        has_content = any(str(x).strip() for x in row)
        if m:
            _, b, i = int(m.group(1)), int(m.group(2)), int(m.group(3))
            level = 1 if (b == 0 and i == 0) else (2 if i == 0 else 3)
            last_coded_level = level
            if level == 1:  # L1 section code = a top-level 小计 (rollup)
                l1_sum += amt
                l1_count += 1
        elif has_content:
            level = (last_coded_level + 1) if last_coded_level else 1
        else:
            level = None  # blank spacer row
        rows.append((level, amt, bool(m), has_content))

    # L1 section codes are definitionally rollups → their sum IS the 小计 of all trades.
    # But some budgets append project-level markups (Contractor Overhead / Construction
    # Contingency) AFTER a bare "Total" subtotal row, OUTSIDE the L1 rollups (e.g. 61 Irving):
    # there l1_sum = the trade Total, and the grand total = Total + markups. So add any coded
    # amount rows that sit AFTER the bare-label "Total" row whose amount ≈ l1_sum. Markups
    # placed at the TOP inside an L1 (e.g. 560 Madrone) are already in l1_sum → not re-added.
    if l1_count > 0:
        return l1_sum + _tail_markup_after_total(rows, l1_sum)

    n = len(rows)
    total = 0.0
    for i, (level, amt, _is_coded, _has_content) in enumerate(rows):
        if level is None:
            continue
        has_amount_below = False
        for j in range(i + 1, n):
            lj, aj = rows[j][0], rows[j][1]
            if lj is None:
                continue
            if lj <= level:  # left this row's subtree
                break
            if aj != 0:
                has_amount_below = True
                break
        if not has_amount_below:
            total += amt
    return total


def _tail_markup_after_total(rows: list[tuple], l1_sum: float) -> float:
    """Sum coded amount rows that sit AFTER the bare-label「Total」subtotal row (the row with
    no Cost Code whose amount ≈ ``l1_sum``). These are project-level markups (Contractor
    Overhead / Construction Contingency) appended below the trade total, outside every L1
    rollup, so they must be added for the cross-check to match the authoritative grand total.

    No such「Total」row → 0.0 (markups, if any, were inside an L1 and already in ``l1_sum``).
    ``rows`` items = ``(level, amount, is_coded, has_content)``; the grand-total row is already
    excluded (skipped while building ``rows``)."""
    tol = max(1.0, 0.001 * abs(l1_sum))
    total_idx = None
    for i, (_level, amt, is_coded, has_content) in enumerate(rows):
        if (not is_coded) and has_content and abs(amt - l1_sum) <= tol:
            total_idx = i  # 取最后一个匹配的「Total」标签行(权威小计行)
    if total_idx is None:
        return 0.0
    return sum(amt for (_level, amt, is_coded, _hc) in rows[total_idx + 1 :] if is_coded)


def field_index_map(column_label_map: dict) -> dict[str, int]:
    """``{"0":"cost_code", ...}`` → ``{"cost_code": 0, ...}`` (last wins, bad keys skipped)."""
    return _projection_field_index_map(column_label_map)


def recompute_recognition(
    grid: dict, column_label_map: dict, header_row_number, summary_row_index,
    index: CostCodeIndex, prior: dict | None = None,
) -> tuple[dict[str, dict], list[list[int]]]:
    """Re-run Cost Code recognition over a grid → ``(recognized, recog_merges)``.

    Shared by the import path (:func:`build_version_payload`) and the live editor
    (cell / column-label / summary-row changes). ``prior`` is the existing
    ``recognized`` map: rows the user manually set (``override=True``) are kept verbatim
    and NOT recomputed. Rows that OMIT the code inherit the code from the row above (#6);
    each such run is recorded as a recognition-column merge (#5). The 汇总行 is skipped.
    """
    values = (grid or {}).get("values") or []
    n_rows = len(values)
    data_start = int(header_row_number or 1)
    f2i = field_index_map(column_label_map)
    cc_i = f2i.get("cost_code")
    name_i = f2i.get("item")
    desc_i = f2i.get("description")
    summary_idx = int(summary_row_index) if summary_row_index is not None else -1
    prior = prior or {}
    footer_roles = budget_footer_row_roles(values, f2i, data_start, summary_idx, (grid or {}).get("source_formulas"))
    recognized: dict[str, dict] = {}
    recog_merges: list[list[int]] = []
    cur: dict | None = None
    group_start: int | None = None
    group_end: int | None = None

    def _cell(row, i):
        return str(row[i]) if (i is not None and 0 <= i < len(row)) else ""

    def _flush():
        nonlocal cur, group_start, group_end
        if cur is not None and group_start is not None and group_end is not None and group_end > group_start:
            recog_merges.append([group_start, group_end])
        cur, group_start, group_end = None, None, None

    for r in range(data_start, n_rows):
        if summary_idx >= data_start and r >= summary_idx:
            _flush()
            # Keep an explicit historical manual decision for display/history,
            # but never infer new Cost Codes in notes or mapping rows after the
            # qualified terminal total. All acquisition channels share this.
            prev = prior.get(str(r)) or {}
            if prev.get("override"):
                recognized[str(r)] = dict(prev)
            continue
        row = values[r]
        has_content = any(str(x).strip() for x in row)
        prev = prior.get(str(r)) or {}
        if r in footer_roles:
            _flush()
            if prev.get("override"):
                recognized[str(r)] = dict(prev)
            continue
        if prev.get("override"):  # 用户手动选/清 → 保留, 不重算 (并作为继承锚点)
            _flush()
            cc = str(prev.get("cost_code", ""))
            dz = str(prev.get("desc_zh", ""))
            recognized[str(r)] = {"cost_code": cc, "desc_zh": dz, "override": True}
            if cc or dz:
                cur = {"cost_code": cc, "desc_zh": dz}
                group_start = group_end = r
            else:
                cur, group_start, group_end = None, None, None
            continue
        raw_code = _cell(row, cc_i).strip()
        if raw_code:
            _flush()
            code, desc_zh = recognize_budget_row(
                raw_code, _cell(row, name_i), _cell(row, desc_i), index
            )
            combined = ""
            if code and index is not None:
                entry = index.get(code)
                combined = entry.combined if entry is not None else code
            if combined or desc_zh:
                cur = {"cost_code": combined, "desc_zh": desc_zh}
                group_start = group_end = r
                recognized[str(r)] = dict(cur)
            else:
                cur, group_start, group_end = None, None, None
        elif cur is not None and has_content:
            recognized[str(r)] = dict(cur)  # 省略/合并的科目 → 继承上一行 (#6)
            group_end = r
        else:
            _flush()
    _flush()
    return recognized, recog_merges


def summary_amount(grid: dict, column_label_map: dict, summary_row_index) -> float | None:
    """权威预算金额 = 汇总行在「预算金额」列的值; 没有汇总行/金额列 → None。"""
    values = (grid or {}).get("values") or []
    amt_i = field_index_map(column_label_map).get("budget")
    si = int(summary_row_index) if summary_row_index is not None else -1
    if amt_i is None or not (0 <= si < len(values)):
        return None
    row = values[si]
    return _to_float(row[amt_i]) if amt_i < len(row) else None


def build_version_payload(
    scan: dict, project_id: str, project_name: str, index: CostCodeIndex, *,
    imported_by: str = "local", validated_summary_row: int | None = None,
) -> dict:
    """Assemble a version payload (sans version_id/tab_alias) from a confirmed scan.

    col 0 = '科目释义Cost Code 空格 Description' (combined), col 1 = 中文描述, filled on
    the detail rows. Rows that OMIT the cost code (blank cell / merged-over) inherit it
    from the row above (#6), and the recognition columns are merged across each such
    group (#5) — stored in ``snapshot.recog_merges``. Budget amount = the summary row's
    预算金额.
    """
    # 修复#1: 扫描预览只读值(快); 若该 scan 仍是「只读值」版(未被控制层按文件分组重读),
    # 这里按该 sheet 重读一次完整带样式网格 —— 取得计算后的公式值 + 富样式, 保证富快照/金额正确。
    if scan.get("values_only") and scan.get("path"):
        try:
            sheets, _err = read_styled_sheets(
                scan["path"], with_styles=True, only_sheets={scan.get("sheet_name")}
            )
            full = dict(sheets).get(str(scan.get("sheet_name")))
            if full is not None:
                scan = {**scan, "grid": full, "values_only": False}
        except Exception:
            pass
    header_row = int(scan.get("header_row_number") or 1)
    label_map = scan.get("column_label_map") or {}
    grid = scan.get("grid") or _plain_grid([])
    values = grid.get("values") or []
    amt_i = field_index_map(label_map).get("budget")
    summary_idx = auto_summary_row(values, amt_i, header_row)
    if validated_summary_row is not None:
        if type(validated_summary_row) is not int or not header_row <= validated_summary_row < len(values):
            raise ValueError("validated_budget_summary_invalid")
        summary_idx = validated_summary_row
    grid = _normalize_source_code_grid(grid, label_map, header_row, summary_idx)

    recognized, recog_merges = recompute_recognition(
        grid, label_map, header_row, summary_idx, index
    )
    grid = dict(grid)
    grid["recog_merges"] = recog_merges
    return {
        "imported_by": imported_by,
        "budget_amount": summary_amount(grid, label_map, summary_idx),
        "source_file_name": scan.get("file_name", ""),
        "source_sheet_name": scan.get("sheet_name", ""),
        "header_row_number": header_row,
        "summary_row_index": summary_idx,
        "summary_row_manual": int(validated_summary_row is not None),
        "original_columns": scan.get("original_columns") or [],
        "snapshot": grid,
        "column_label_map": label_map,
        "recognized": recognized,
    }


def _provider_budget_text(value: list) -> str:
    """Decode known Sheets display text, never attachment or mention identities."""
    if len(value) > 128:
        raise ValueError("provider_budget_cell_unreadable")
    allowed = {
        "text": {"type", "text", "cellPosition", "segmentStyle"},
        "url": {"type", "text", "texts", "link", "cellPosition", "segmentStyle"},
        "mention": {"type", "text", "link", "token", "mentionType", "mentionNotify", "cellPosition", "segmentStyle", "category", "en_name", "name", "not_notify"},
        "attachment": {"type", "text", "fileToken", "mimeType", "size"},
    }
    required = {"text": {"type", "text"}, "url": {"type", "text", "link"},
                "mention": {"type", "text", "link", "token", "mentionType", "mentionNotify"},
                "attachment": {"type", "text", "fileToken", "mimeType", "size"}}
    for part in value:
        if not isinstance(part, dict) or not isinstance(part.get("type"), str):
            raise ValueError("provider_budget_cell_unreadable")
        kind = part["type"]
        if kind not in allowed or not required[kind] <= set(part) <= allowed[kind] or not isinstance(part.get("text"), str):
            raise ValueError("provider_budget_cell_unreadable")
        if any(not isinstance(part[key], str) for key in ("link", "token", "fileToken", "mimeType", "category", "en_name", "name") if key in part):
            raise ValueError("provider_budget_cell_unreadable")
        if "segmentStyle" in part and not isinstance(part["segmentStyle"], dict):
            raise ValueError("provider_budget_cell_unreadable")
        if "texts" in part and (not isinstance(part["texts"], list) or len(part["texts"]) > 128):
            raise ValueError("provider_budget_cell_unreadable")
        if kind == "mention" and (type(part["mentionType"]) is not int or type(part["mentionNotify"]) is not bool):
            raise ValueError("provider_budget_cell_unreadable")
        if "not_notify" in part and type(part["not_notify"]) is not bool:
            raise ValueError("provider_budget_cell_unreadable")
        if kind == "attachment" and (type(part["size"]) is not int or not 0 <= part["size"] < 2**63):
            raise ValueError("provider_budget_cell_unreadable")
    return "".join(part["text"] for part in value)


def _provider_budget_display(value) -> str:
    """Known nonfinancial display values only; image metadata stays with caller."""
    if isinstance(value, list):
        return _provider_budget_text(value)
    if (
        isinstance(value, dict)
        and set(value) == {"type", "text", "fileToken", "link", "height", "width"}
        and value["type"] == "embed-image"
        and all(isinstance(value[k], str) for k in ("text", "fileToken", "link"))
        and all(type(value[k]) in (int, float) and 0 <= value[k] < 1_000_000 for k in ("height", "width"))
    ):
        return value["text"]  # No image retrieval, token or URL in business grid.
    raise ValueError("provider_budget_cell_unreadable")


def build_provider_budget_payload(
    rows: list[list],
    *,
    column_label_map: dict,
    header_row_number: int,
    summary_row_index: int,
    project_id: str,
    project_name: str,
    index: CostCodeIndex,
    currency: str,
    merges: list[list[int]] | None = None,
    amount_formulas: list | None = None,
    source_file_name: str = "",
    source_sheet_name: str = "",
) -> dict:
    """Adapt a qualified provider grid into the existing manual budget core.

    The caller qualifies source/sheet, columns and the explicit summary row.
    All rows are retained, including coded children omitted by a source total
    formula and zero-valued observations. Recognition, breakdown treatment and
    canonical hierarchy use the shared manual rules. A qualified source footer
    remains the authoritative project total; detail differences are diagnostic.
    Raw provider values/formulas stay in the caller's source snapshot. This
    function evaluates no formula, applies no manual overlay and writes no DB.
    """
    from .source_values import money_cell

    if (
        type(header_row_number) is not int
        or type(summary_row_index) is not int
        or not 1 <= header_row_number <= summary_row_index < len(rows) <= 100_000
        or sum(len(row) for row in rows) > 1_000_000
        or max((len(row) for row in rows), default=0) > 256
        or len(rows) * max((len(row) for row in rows), default=0) > 1_000_000
    ):
        raise ValueError("provider_budget_grid_bounds")
    labels = list(column_label_map.values())
    if labels.count("cost_code") != 1 or labels.count("budget") != 1:
        raise ValueError("provider_budget_column_mapping_unqualified")
    indexes = field_index_map(column_label_map)
    columns = [int(key) for key in column_label_map]
    if any(not 0 <= column < 256 for column in columns):
        raise ValueError("provider_budget_column_mapping_unqualified")
    amount_column = indexes["budget"]
    summary = rows[summary_row_index]
    raw_summary = summary[amount_column] if amount_column < len(summary) else None
    source_total = money_cell({"amount": raw_summary}, "amount", currency=currency)
    if source_total.presence != "value":
        raise ValueError("provider_budget_summary_missing")
    byte_count = 0
    protected_columns = {int(column) for column, field in column_label_map.items()
                         if field in {"cost_code", "budget", "quantity", "unit", "unit_price"}}
    normalized = []
    code_runs = {}
    for row_number, row in enumerate(rows):
        normalized_row = []
        for column, value in enumerate(row):
            byte_count += len(str(value).encode("utf-8"))
            if byte_count > 8 * 1024**2:
                raise ValueError("provider_budget_grid_byte_bound")
            if isinstance(value, list) and header_row_number <= row_number <= summary_row_index and column == indexes["cost_code"]:
                raw = _provider_budget_text(value)
                if any(part["type"] != "text" or type(part.get("segmentStyle", {}).get("strikeThrough", False)) is not bool
                       for part in value):
                    raise ValueError("provider_budget_cell_unreadable")
                runs = [{"text": part["text"], "strike_through": part.get("segmentStyle", {}).get("strikeThrough", False)}
                        for part in value]
                pair = _source_code_runs_value(runs)
                if pair is None or not re.fullmatch(r"\d{2}-\d{2}-\d{4}", pair[1]):
                    raise ValueError("provider_budget_cell_unreadable")
                code_runs[f"{row_number},{column}"] = runs
                value = raw
            elif isinstance(value, (dict, list)) and (not header_row_number <= row_number <= summary_row_index or column not in protected_columns):
                value = _provider_budget_display(value)
            if value is not None and not isinstance(value, (str, int, float)):
                raise ValueError("provider_budget_cell_unreadable")
            normalized_row.append(_fmt_cell_value(value, ""))
        normalized.append(normalized_row)
    grid = _plain_grid(normalized)
    if amount_formulas is not None:
        if not isinstance(amount_formulas, list) or len(amount_formulas) != len(rows):
            raise ValueError("provider_budget_formula_range_incomplete")
        source_formulas = {}
        formula_bytes = 0
        for row_number, item in enumerate(amount_formulas):
            if isinstance(item, list) and len(item) > 1:
                raise ValueError("provider_budget_formula_unreadable")
            formula = (item[0] if item else None) if isinstance(item, list) else item
            if formula in (None, ""):
                continue
            # Formula-rendered API ranges return ordinary entered numbers and
            # labels in nonformula cells. Only actual expressions are evidence.
            if type(formula) in (int, float) or (isinstance(formula, str) and not formula.startswith("=")):
                continue
            if not isinstance(formula, str):
                raise ValueError("provider_budget_formula_unreadable")
            formula_bytes += len(formula.encode("utf-8"))
            if len(formula) > 16_384 or formula_bytes > 2 * 1024 * 1024:
                raise ValueError("provider_budget_formula_byte_bound")
            source_formulas[f"{row_number},{amount_column}"] = formula
        grid["source_formulas"] = source_formulas
    if code_runs:
        grid["source_code_runs"] = code_runs
    grid = _normalize_source_code_grid(grid, column_label_map, header_row_number, summary_row_index)
    roles = budget_footer_row_roles(grid["values"], indexes, header_row_number, summary_row_index, grid.get("source_formulas"))
    for row_index in range(header_row_number, summary_row_index + 1):
        row = rows[row_index]
        raw = row[amount_column] if amount_column < len(row) else None
        code_column = indexes["cost_code"]
        code = row[code_column] if code_column < len(row) else None
        no_code = code is None or isinstance(code, str) and not code.strip()
        # The SFH template displays its formula legend inside the amount
        # column immediately below the header. It has no cost code and is not
        # a financial item; retain the source text in the snapshot.
        header_legend = (no_code and row_index <= header_row_number + 3
                         and raw == "(a=1+2+3)")
        # A labelled comparison is a check result, never a monetary amount.
        # Do not coerce True/False to 1/0, even though bool subclasses int.
        check_labels = {"difference between budget vs expense",
                        "summary-cost code comparison(0=match)"}
        labelled_check = (no_code and type(raw) is bool and any(
            isinstance(value, str) and " ".join(value.casefold().split()) in check_labels
            for value in row if value is not raw
        ))
        # A qualified terminal comparison can contain a boolean or error text.
        # Preserve it as a check result, never reinterpret it as budget money.
        if (not header_legend and not labelled_check
                and roles.get(row_index) != "project_check"
                and money_cell({"amount": raw}, "amount", currency=currency).presence == "unreadable"):
            raise ValueError("provider_budget_amount_unreadable")
    for merged in merges or []:
        if (
            len(merged) != 4
            or any(type(value) is not int for value in merged)
            or not 0 <= merged[0] <= merged[2] < len(rows)
            or not 0 <= merged[1] <= merged[3] < grid["n_cols"]
        ):
            raise ValueError("provider_budget_merge_bounds")
    grid["merges"] = [list(merged) for merged in merges or []]
    payload = build_version_payload(
        {
            "grid": grid,
            "values_only": False,
            "header_row_number": header_row_number,
            "column_label_map": dict(column_label_map),
            "original_columns": grid["values"][header_row_number - 1],
            "file_name": source_file_name,
            "sheet_name": source_sheet_name,
        },
        project_id,
        project_name,
        index,
        imported_by="api",
        validated_summary_row=summary_row_index,
    )
    # The shared display grid rounds numeric cells to cents. The API footer is
    # authoritative at its source precision; never turn a display rounding
    # difference into a financial qualification failure or alter the raw grid.
    payload["budget_amount"] = float(source_total.amount)
    return payload

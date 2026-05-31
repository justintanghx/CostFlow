"""Hierarchical 一级 / 二级 / 三级 row engine (item 1, bullets ①–⑭).

A record from ``Lark&Ramp_total`` may show up in the grid as either:
    * a single 无需拆分 row, or
    * a 一级 row plus N 二级 children, optionally with 三级 grandchildren.

The split is initially computed automatically on app start (``auto_split``)
based on the ``软件分析项目地址`` and ``软件分析COST CODE`` columns. Once
created, every operation goes through ``insert_child`` / ``delete_row`` /
``on_cell_changed`` so the invariants in user spec items ①–⑨ are preserved
and the SQLite ``split_rows`` table stays in sync.

Row id convention:
    L1:  "<rid>-L1"
    L2:  "<rid>-L2-<i>"
    L3:  "<rid>-L3-<i>-<j>"   where j is the L3 index within the parent L2

"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from . import amount_classifier as ac
from .cost_code import CostCodeIndex
from .project_map import ProjectIndex, ProjectMatch
from .schema import Record, split_multi_token


# Row-type labels written into 流程拆分行 column.
LABEL_NONE = "无需拆分"
LABEL_L1 = "一级行"
LABEL_L2 = "二级行"
LABEL_L3 = "三级行"

# Background hex colors per row level (Phase 4.2 / item 1.⑩).
# Use distinct hue families so a glance at the grid tells you the level
# regardless of saturation differences from theming.
COLOR_NONE = "#FFFFFF"   # 无需拆分: white
COLOR_L1 = "#E3F2FD"     # 一级: light blue
COLOR_L2 = "#FFF9C4"     # 二级: light yellow
COLOR_L3 = "#F8BBD0"     # 三级: light pink

# Cell warning red (item 1.②).
COLOR_WARN = "#FFCDD2"


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class SplitRow:
    row_id: str
    record_id: int
    parent_row_id: Optional[str]
    level: int                       # 1, 2, or 3 (0 = unsplit, treated as level 1 visually)
    sort_order: int
    project_name: str = ""
    cost_code: str = ""
    split_amount: float = 0.0
    split_basis: str = ""
    warning_flags: List[str] = field(default_factory=list)
    is_user_modified: bool = False
    # Volatile metadata (not persisted):
    is_synthetic: bool = False       # True for the unsplit primary row
    split_dim: str = ""              # "project" | "cost_code" | "both" | "none"

    @property
    def background(self) -> str:
        if self.level == 0:
            return COLOR_NONE
        if self.level == 1:
            return COLOR_L1
        if self.level == 2:
            return COLOR_L2
        return COLOR_L3

    @property
    def level_label(self) -> str:
        if self.level == 0:
            return LABEL_NONE
        if self.level == 1:
            return LABEL_L1
        if self.level == 2:
            return LABEL_L2
        return LABEL_L3


@dataclass
class Propagation:
    """One side-effect produced by ``on_cell_changed``.

    The grid uses ``op`` to decide whether to refresh a single cell, redraw
    rows, or show a warning popup.
    """
    op: str          # "update" | "delete" | "warn"
    row_id: str = ""
    column: str = ""
    value: str = ""
    message: str = ""


@dataclass
class Issue:
    row_id: str
    message: str


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class SplitEngine:
    """Manages the hierarchical splits for all records.

    Attributes:
        rows_by_record: ordered list of ``SplitRow`` per record_id.
        all_rows: flat dict ``row_id -> SplitRow`` for O(1) lookup.
    """

    def __init__(
        self,
        project_index: ProjectIndex,
        cost_code_index: CostCodeIndex,
        warn_callback: Optional[Callable[[str], None]] = None,
    ):
        self.project_index = project_index
        self.cost_code_index = cost_code_index
        self.rows_by_record: Dict[int, List[SplitRow]] = {}
        self.all_rows: Dict[str, SplitRow] = {}
        self.warn_callback = warn_callback or (lambda msg: None)

    # ---- public API --------------------------------------------------------
    def auto_split(self, record: Record) -> List[SplitRow]:
        """Build the initial tree for ``record`` (item 1, bullets ①–③).

        Fix 5: collapse duplicate tokens before deciding to split. A cell with
        ``"CC001 | CC001"`` represents a single cost code; we must not create
        spurious 二级行 for it.

        Phase 1.3 refinements:
          * Use ``flow_split_amount`` (not ``sw_split_amount``) as the "按流程拆分"
            source per item 1.⑭ point 3 — that column holds the original
            workbook-provided per-project amounts.
          * Item 16 fix: if both ``amount`` and ``flow_split_amount`` are
            empty AND there is at most one project + one cost code, emit a
            single empty row with ``cost_code=""``, ``split_amount=0`` and
            no basis label so the grid does not invent defaults.
        """
        projects = list(dict.fromkeys(split_multi_token(record.get("sw_project_addr"))))
        codes = list(dict.fromkeys(split_multi_token(record.get("sw_cost_code"))))
        total = ac._to_float(record.get("amount"))
        flow_split_amt = record.get("flow_split_amount", "")
        amount_blank = not (record.get("amount") or "").strip()

        # If neither has multiple unique tokens, this row doesn't need splitting.
        if len(projects) <= 1 and len(codes) <= 1:
            # Item 16 fix — neither Amount nor flow_split_amount populated:
            # leave the row blank so the user notices the missing data
            # instead of seeing a misleading 0.00 / default basis.
            if amount_blank and not (flow_split_amt or "").strip():
                row = SplitRow(
                    row_id=f"{record.record_id}-L1",
                    record_id=record.record_id,
                    parent_row_id=None,
                    level=0,
                    sort_order=0,
                    project_name=projects[0] if projects else "",
                    cost_code="",
                    split_amount=0.0,
                    split_basis="",
                    is_synthetic=True,
                    split_dim="none",
                )
            else:
                row = SplitRow(
                    row_id=f"{record.record_id}-L1",
                    record_id=record.record_id,
                    parent_row_id=None,
                    level=0,
                    sort_order=0,
                    project_name=projects[0] if projects else "",
                    cost_code=codes[0] if codes else "",
                    split_amount=total,
                    split_basis="",
                    is_synthetic=True,
                    split_dim="none",
                )
                self._mark_unknown_cost_codes(row)
            self._install(record.record_id, [row])
            return [row]

        # Build the L1 row that holds the aggregated values.
        l1 = SplitRow(
            row_id=f"{record.record_id}-L1",
            record_id=record.record_id,
            parent_row_id=None,
            level=1,
            sort_order=0,
            project_name=" | ".join(projects),
            cost_code=" | ".join(codes),
            split_amount=total,
            split_basis="",
        )
        children: List[SplitRow] = [l1]

        # Decide dimension.
        if len(projects) > 1 and len(codes) <= 1:
            # Bullet ①: split by project, share the single cost code.
            l1.split_dim = "project"
            amounts = ac.classify_and_split(
                record.get("desc_reason"), record.get("desc_details"),
                flow_split_amt, projects, total,
            )
            shared_code = codes[0] if codes else ""
            for i, p in enumerate(projects):
                amt = amounts[i].amount if i < len(amounts) else 0.0
                basis = amounts[i].basis if i < len(amounts) else ac.BASIS_AVERAGE
                child = SplitRow(
                    row_id=f"{record.record_id}-L2-{i}",
                    record_id=record.record_id,
                    parent_row_id=l1.row_id,
                    level=2,
                    sort_order=i + 1,
                    project_name=p,
                    cost_code=shared_code,
                    split_amount=amt,
                    split_basis=basis,
                    warning_flags=["split_amount_total_mismatch"] if i < len(amounts) and getattr(amounts[i], "note", "") == "sum_mismatch" else [],
                )
                self._mark_unknown_cost_codes(child)
                children.append(child)
            l1.split_basis = children[1].split_basis if len(children) > 1 else ""

        elif len(projects) > 1 and len(codes) > 1:
            # Bullet ②: multi project × multi cost code.
            l1.split_dim = "both"
            amounts = ac.classify_and_split(
                record.get("desc_reason"), record.get("desc_details"),
                flow_split_amt, projects, total,
            )
            if len(projects) == len(codes):
                pairs = list(zip(projects, codes))
                warn_codes = False
            else:
                # Split by project, mark cost-code red (bullet ②.2).
                pairs = [(p, " | ".join(codes)) for p in projects]
                warn_codes = True
            for i, (p, c) in enumerate(pairs):
                amt = amounts[i].amount if i < len(amounts) else 0.0
                basis = amounts[i].basis if i < len(amounts) else ac.BASIS_AVERAGE
                row = SplitRow(
                    row_id=f"{record.record_id}-L2-{i}",
                    record_id=record.record_id,
                    parent_row_id=l1.row_id,
                    level=2,
                    sort_order=i + 1,
                    project_name=p,
                    cost_code=c,
                    split_amount=amt,
                    split_basis=basis,
                )
                if i < len(amounts) and getattr(amounts[i], "note", "") == "sum_mismatch":
                    row.warning_flags.append("split_amount_total_mismatch")
                if warn_codes:
                    row.warning_flags.append("cost_code_count_mismatch")
                self._mark_unknown_cost_codes(row)
                children.append(row)
            l1.split_basis = children[1].split_basis if len(children) > 1 else ""

        else:
            # len(projects) <= 1 and len(codes) > 1 — bullet ③: split by cost code.
            l1.split_dim = "cost_code"
            amounts = ac.classify_and_split(
                record.get("desc_reason"), record.get("desc_details"),
                flow_split_amt, codes, total,
            )
            shared_proj = projects[0] if projects else ""
            for i, c in enumerate(codes):
                amt = amounts[i].amount if i < len(amounts) else 0.0
                basis = amounts[i].basis if i < len(amounts) else ac.BASIS_AVERAGE
                child = SplitRow(
                    row_id=f"{record.record_id}-L2-{i}",
                    record_id=record.record_id,
                    parent_row_id=l1.row_id,
                    level=2,
                    sort_order=i + 1,
                    project_name=shared_proj,
                    cost_code=c,
                    split_amount=amt,
                    split_basis=basis,
                    warning_flags=["split_amount_total_mismatch"] if i < len(amounts) and getattr(amounts[i], "note", "") == "sum_mismatch" else [],
                )
                self._mark_unknown_cost_codes(child)
                children.append(child)
            l1.split_basis = children[1].split_basis if len(children) > 1 else ""

        self._install(record.record_id, children)
        return children

    # ---- mutations --------------------------------------------------------
    def insert_child(self, parent_row_id: str) -> Optional[SplitRow]:
        parent = self.all_rows.get(parent_row_id)
        if not parent or parent.level >= 3:
            return None
        siblings = [r for r in self.rows_by_record.get(parent.record_id, [])
                    if r.parent_row_id == parent_row_id]
        if parent.level in (0, 1):
            if parent.level == 0:
                parent.level = 1
                parent.is_synthetic = False
                parent.is_user_modified = True
                parent.split_dim = parent.split_dim or "manual"
            idx = self._next_child_index(parent.record_id, "L2")
            row_id = f"{parent.record_id}-L2-{idx}"
            level = 2
        else:
            # L2 -> L3
            parent_idx = self._row_suffix_int(parent.row_id, default=parent.sort_order)
            idx = self._next_child_index(parent.record_id, "L3", parent_idx)
            row_id = f"{parent.record_id}-L3-{parent_idx}-{idx}"
            level = 3
        new_row = SplitRow(
            row_id=row_id,
            record_id=parent.record_id,
            parent_row_id=parent_row_id,
            level=level,
            sort_order=self._next_sort_order(parent.record_id),
            project_name=parent.project_name,
            cost_code=parent.cost_code,
            split_amount=0.0,
            split_basis=ac.BASIS_MANUAL,
            is_user_modified=True,
        )
        self.rows_by_record.setdefault(parent.record_id, []).append(new_row)
        self.all_rows[new_row.row_id] = new_row
        self._recompute_aggregate(parent.record_id)
        return new_row

    def delete_row(self, row_id: str) -> List[str]:
        warnings: List[str] = []
        row = self.all_rows.get(row_id)
        if not row:
            return warnings
        rid = row.record_id
        rows = self.rows_by_record.get(rid, [])
        descendants = self._collect_descendants(rows, row_id)
        survivors = [r for r in rows if r.row_id != row_id and r.row_id not in descendants]
        self.rows_by_record[rid] = survivors
        self.all_rows.pop(row_id, None)
        for d in descendants:
            self.all_rows.pop(d, None)
        if row.level == 2:
            remaining = [r for r in survivors if r.level == 2]
            if 0 < len(remaining) < 2:
                warnings.append(
                    f"流程编号 {rid} 的二级行数量少于 2，请补齐或删除所有二级行。"
                )
        return warnings

    def on_cell_changed(
        self,
        row_id: str,
        column: str,
        old_value: str,
        new_value: str,
    ) -> List[Propagation]:
        """Apply mutation rules ③ ④ ⑤ ⑥ ⑦ ⑨ from item 1."""
        out: List[Propagation] = []
        row = self.all_rows.get(row_id)
        if not row:
            return out

        # 手工 split amount edit
        if column == "split_amount":
            try:
                new_amount = float(str(new_value).replace(",", ""))
            except ValueError:
                return out
            limit = self._split_amount_limit(row)
            if limit is not None:
                rows = self.rows_by_record.get(row.record_id, [])
                siblings = [
                    r for r in rows
                    if r.parent_row_id == row.parent_row_id and r.row_id != row.row_id
                ]
                sibling_total = sum(float(r.split_amount or 0.0) for r in siblings)
                if sibling_total + new_amount > limit + 0.01:
                    out.append(Propagation(
                        op="warn",
                        message=f"拆分金额合计不能大于被拆分金额 {limit:,.2f}。",
                    ))
                    return out
            row.split_amount = new_amount
            row.split_basis = ac.BASIS_MANUAL
            row.is_user_modified = True
            self._recompute_aggregate(row.record_id)
            out.append(Propagation(op="update", row_id=row_id, column="split_basis",
                                   value=ac.BASIS_MANUAL))
            return out

        if column == "project_name":
            row.project_name = str(new_value or "")
            row.is_user_modified = True
            # Bullet ④: editing L3 propagates to L2 (same project name).
            if row.level == 3 and row.parent_row_id:
                parent = self.all_rows.get(row.parent_row_id)
                if parent:
                    parent.project_name = row.project_name
                    out.append(Propagation(op="update", row_id=parent.row_id,
                                           column="project_name", value=parent.project_name))
            # Bullet ⑤: L1 multi-project -> single -> auto-delete L2 children that
            # were created from project split.
            if row.level == 1:
                self._propagate_l1_collapse(row, out, dim="project")
            self._recompute_aggregate(row.record_id)
            return out

        if column == "cost_code":
            row.cost_code = str(new_value or "")
            row.warning_flags = [f for f in (row.warning_flags or []) if f != "unknown_cost_code"]
            self._mark_unknown_cost_codes(row)
            row.is_user_modified = True
            # Bullet ⑨ propagation upward.
            if row.level == 3 and row.parent_row_id:
                parent = self.all_rows.get(row.parent_row_id)
                if parent:
                    self._rebuild_parent_aggregate_str(parent, "cost_code")
                    out.append(Propagation(op="update", row_id=parent.row_id,
                                           column="cost_code", value=parent.cost_code))
            if row.level == 1:
                self._propagate_l1_collapse(row, out, dim="cost_code")
            if row.level == 2:
                self._propagate_l2_collapse(row, out)
            self._recompute_aggregate(row.record_id)
            return out

        if column == "remark":
            row.is_user_modified = True
            return out

        return out

    def validate_for_save(self) -> List[Issue]:
        issues: List[Issue] = []
        # Bullet ⑧: each L1 with children must have ≥ 2; each L2 with grandchildren must have ≥ 2.
        for rid, rows in self.rows_by_record.items():
            l1 = next((r for r in rows if r.level == 1), None)
            if not l1:
                continue
            l2 = [r for r in rows if r.level == 2]
            if l2 and len(l2) < 2:
                issues.append(Issue(row_id=l1.row_id,
                                    message=f"流程 {rid} 的二级行少于 2 个"))
            for parent in l2:
                kids = [r for r in rows if r.parent_row_id == parent.row_id]
                if kids and len(kids) < 2:
                    issues.append(Issue(row_id=parent.row_id,
                                        message=f"流程 {rid} 的二级行 {parent.row_id} 的三级行少于 2 个"))
        return issues

    # ---- "hide split rows" helper (bullet ⑪) ------------------------------
    def rows_to_hide_when_split_hidden(self) -> List[str]:
        """Return row_ids that should be hidden when the toolbar "隐藏被拆分行"
        toggle is on. Logic per spec:
          * If a 一级 row has 三级 grandchildren (via any child), hide
            the 一级 itself and any 二级 that has 三级 grandchildren.
          * If a 一级 has only 二级 children (no 三级), hide just the 一级.
        """
        out: List[str] = []
        for rows in self.rows_by_record.values():
            l1 = next((r for r in rows if r.level == 1), None)
            l2s = [r for r in rows if r.level == 2]
            l3s = [r for r in rows if r.level == 3]
            if not l1 or not l2s:
                continue
            out.append(l1.row_id)
            if l3s:
                parents_of_l3 = {r.parent_row_id for r in l3s if r.parent_row_id}
                for p in l2s:
                    if p.row_id in parents_of_l3:
                        out.append(p.row_id)
        return out

    # ---- internals --------------------------------------------------------
    def _install(self, record_id: int, rows: Sequence[SplitRow]) -> None:
        # Remove old rows for this record
        for r in self.rows_by_record.get(record_id, []):
            self.all_rows.pop(r.row_id, None)
        self.rows_by_record[record_id] = list(rows)
        for r in rows:
            self.all_rows[r.row_id] = r

    def _mark_unknown_cost_codes(self, row: SplitRow) -> None:
        codes = split_multi_token(row.cost_code)
        if not codes:
            return
        if any(self.cost_code_index.get(code) is None for code in codes):
            if "unknown_cost_code" not in row.warning_flags:
                row.warning_flags.append("unknown_cost_code")

    def _split_amount_limit(self, row: SplitRow) -> Optional[float]:
        if row.level <= 1:
            return None
        parent = self.all_rows.get(row.parent_row_id or "")
        if parent is None:
            return None
        if parent.level == 1:
            return float(parent.split_amount or 0.0)
        grand = self.all_rows.get(parent.parent_row_id or "")
        if grand is None:
            return float(parent.split_amount or 0.0)
        return float(parent.split_amount or 0.0)

    def _next_sort_order(self, record_id: int) -> int:
        rows = self.rows_by_record.get(record_id, [])
        return (max((r.sort_order for r in rows), default=0) + 1)

    def _collect_descendants(self, rows: Sequence[SplitRow], row_id: str) -> set:
        out = set()
        frontier = [row_id]
        while frontier:
            cur = frontier.pop()
            for r in rows:
                if r.parent_row_id == cur:
                    out.add(r.row_id)
                    frontier.append(r.row_id)
        return out

    def _next_child_index(self, record_id: int, level_tag: str, parent_idx: Optional[int] = None) -> int:
        """Return the next numeric suffix without reusing deleted row ids."""
        prefix = f"{record_id}-{level_tag}-"
        if level_tag == "L3" and parent_idx is not None:
            prefix = f"{record_id}-L3-{parent_idx}-"
        max_idx = -1
        for row_id in self.all_rows:
            if not row_id.startswith(prefix):
                continue
            try:
                max_idx = max(max_idx, int(row_id.rsplit("-", 1)[-1]))
            except ValueError:
                continue
        return max_idx + 1

    @staticmethod
    def _row_suffix_int(row_id: str, *, default: int = 0) -> int:
        try:
            return int(str(row_id).rsplit("-", 1)[-1])
        except (TypeError, ValueError):
            return int(default or 0)

    def _recompute_aggregate(self, record_id: int) -> None:
        rows = self.rows_by_record.get(record_id, [])
        l1 = next((r for r in rows if r.level == 1), None)
        if not l1:
            return
        l2s = [r for r in rows if r.level == 2]
        if l2s:
            l1.split_amount = round(sum(r.split_amount for r in l2s), 2)
            l1.project_name = " | ".join(dict.fromkeys(r.project_name for r in l2s if r.project_name))
            l1.cost_code = " | ".join(dict.fromkeys(r.cost_code for r in l2s if r.cost_code))
        # And L3 -> L2 aggregation
        for parent in l2s:
            kids = [r for r in rows if r.parent_row_id == parent.row_id]
            if not kids:
                continue
            parent.split_amount = round(sum(r.split_amount for r in kids), 2)
            parent.cost_code = " | ".join(dict.fromkeys(r.cost_code for r in kids if r.cost_code))

    def _rebuild_parent_aggregate_str(self, parent: SplitRow, attr: str) -> None:
        rows = self.rows_by_record.get(parent.record_id, [])
        kids = [getattr(r, attr) for r in rows if r.parent_row_id == parent.row_id and getattr(r, attr)]
        setattr(parent, attr, " | ".join(dict.fromkeys(kids)))

    def _propagate_l1_collapse(self, l1: SplitRow, out: List[Propagation], *, dim: str) -> None:
        """Bullets ⑤ ⑥: if L1's multi value collapsed to single, drop split rows."""
        tokens = split_multi_token(l1.project_name if dim == "project" else l1.cost_code)
        if len(tokens) <= 1:
            rows = self.rows_by_record.get(l1.record_id, [])
            l2_kids = [r for r in rows if r.level == 2]
            if l2_kids:
                for r in l2_kids:
                    self.delete_row(r.row_id)
                msg = (f"流程 {l1.record_id} 的多 {'项目' if dim == 'project' else 'Cost Code'} "
                       f"改为单 {'项目' if dim == 'project' else 'Cost Code'}，已自动删除二级 / 三级行。")
                self.warn_callback(msg)
                out.append(Propagation(op="warn", message=msg))

    def _propagate_l2_collapse(self, l2: SplitRow, out: List[Propagation]) -> None:
        """Bullet ⑦: L2's multi cost code collapsed to single -> drop its L3 children."""
        tokens = split_multi_token(l2.cost_code)
        if len(tokens) <= 1:
            rows = self.rows_by_record.get(l2.record_id, [])
            l3_kids = [r for r in rows if r.parent_row_id == l2.row_id]
            if l3_kids:
                for r in l3_kids:
                    self.delete_row(r.row_id)
                msg = (f"二级行 {l2.row_id} 的多 Cost Code 改为单 Cost Code，"
                       "已自动删除其三级行。")
                self.warn_callback(msg)
                out.append(Propagation(op="warn", message=msg))

    # ---- persistence helpers ----------------------------------------------
    def to_dict_rows(self, record_id: int) -> List[Dict]:
        out: List[Dict] = []
        for r in self.rows_by_record.get(record_id, []):
            out.append({
                "row_id": r.row_id,
                "record_id": r.record_id,
                "parent_row_id": r.parent_row_id,
                "level": r.level,
                "sort_order": r.sort_order,
                "project_name": r.project_name,
                "cost_code": r.cost_code,
                "split_amount": r.split_amount,
                "split_basis": r.split_basis,
                "warning_flags": list(r.warning_flags),
                "is_user_modified": r.is_user_modified,
            })
        return out

    def hydrate_from_db_rows(self, db_rows) -> None:
        """Restore previously persisted split rows."""
        groups: Dict[int, List[SplitRow]] = {}
        for r in db_rows:
            row = SplitRow(
                row_id=r["row_id"],
                record_id=r["record_id"],
                parent_row_id=r["parent_row_id"],
                level=r["level"],
                sort_order=r["sort_order"],
                project_name=r["project_name"] or "",
                cost_code=r["cost_code"] or "",
                split_amount=float(r["split_amount"] or 0.0),
                split_basis=r["split_basis"] or "",
                warning_flags=json.loads(r["warning_flags"] or "[]"),
                is_user_modified=bool(r["is_user_modified"]),
            )
            groups.setdefault(row.record_id, []).append(row)
        for rid, rows in groups.items():
            rows.sort(key=lambda r: r.sort_order)
            self._install(rid, rows)

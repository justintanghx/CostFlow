"""正确性裁判 (correctness oracle) —— 卡顿提速的「分毫不差」守门人。

# 大白话
提速修复(缓存/增量/单格更新/挪后台)绝不允许改动任何财务数字。本模块提供一个**裁判**:
把"从当前写模型**从头全量重算**"得到的各视角真值, 与"提速快路径"得到的同样的量**逐项精确比对**,
不一致就报第一处差异。任何提速改动配一条裁判断言, 错了机器先喊 —— 这样"假装修好"在结构上不可能。

# 用法
- ``load_headless(db_path)`` 无界面、只读地复刻 app 的加载管线(loader+识别+拆分+合同匹配),
  返回一个 ``OracleContext``(records/engine/cost_codes/contracts_by_row/project_resolver)。
- ``view_snapshot(ctx)`` 跑 ``build_rows``+``build_footer_row`` 各视角, 抽出**全部金额单元格**(各行 + 页脚)
  成一个可比对的 ``Snapshot``。
- ``snapshot_equal(a, b, tol)`` 逐项比, 返回 ``(相等?, 差异列表)``。

裁判**不改任何业务代码**, 只读地复算; 既可在 pytest 里跑真实库(无库则跳过), 也可被运行期守卫调用。
所有金额按与 presenter 同口径(float, round-trip 经字符串)取整, ``tol`` 默认 0.005 卡真实差异。
"""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

ORG_ID = "local"
DEFAULT_TOL = 0.005

# build_rows 各视角的「金额单元格」键(页脚/分组小计/明细都按这些键抽值比对)。
# owner 2026-06-24 大改造: subject_budget_surplus/fee_budget_surplus/pay_surplus/summary_budget_surplus
# 加入派生列白名单, 异步刷新落主线程时校验这几列不漂数字。
_AMOUNT_KEYS = (
    "flow_amount",
    "split_amount",
    "subject_incurred_dynamic_cost",
    "subject_unincurred_dynamic_cost",
    "subject_dynamic_cost",
    "subject_budget_overrun",
    "subject_budget_surplus",
    "subject_contract_amount",
    "fee_incurred_dynamic_cost",
    "fee_unincurred_dynamic_cost",
    "fee_dynamic_cost",
    "fee_budget_overrun",
    "fee_budget_surplus",
    "pay_overrun",
    "pay_surplus",
    "bg_amount",
    "summary_budget_amount",
    "summary_incurred_cost",
    "summary_dynamic_cost",
    "summary_pending_cost",
    "summary_paid_amount",
    "summary_remaining_payment",
    "summary_budget_overrun",
    "summary_budget_surplus",
)


def _to_amt(cell) -> Optional[float]:
    if cell is None or cell == "":
        return None
    try:
        return float(str(cell).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Snapshot type
# ---------------------------------------------------------------------------
@dataclass
class Snapshot:
    """各视角真值: view -> {(row_id, key) -> amount}。页脚 row_id='__totals__'。"""

    cells: Dict[str, Dict[Tuple[str, str], float]] = field(default_factory=dict)

    def total_cell_count(self) -> int:
        return sum(len(v) for v in self.cells.values())


def snapshot_equal(
    a: Snapshot, b: Snapshot, tol: float = DEFAULT_TOL
) -> Tuple[bool, List[str]]:
    """逐项比 a vs b; 返回 (相等?, 差异列表[最多前 50 条])。键集不同也算差异。"""
    diffs: List[str] = []
    views = set(a.cells) | set(b.cells)
    for view in sorted(views):
        ca = a.cells.get(view, {})
        cb = b.cells.get(view, {})
        keys = set(ca) | set(cb)
        for k in keys:
            va = ca.get(k)
            vb = cb.get(k)
            if va is None and vb is None:
                continue
            if va is None or vb is None:
                diffs.append(f"[{view}] {k[0]}::{k[1]}  a={va}  b={vb} (键缺失)")
            elif abs(va - vb) > tol:
                diffs.append(f"[{view}] {k[0]}::{k[1]}  a={va:,.4f}  b={vb:,.4f}  Δ={va - vb:,.4f}")
            if len(diffs) >= 50:
                return False, diffs
    return (len(diffs) == 0), diffs


# ---------------------------------------------------------------------------
# Headless load (mirrors the app; no MainWindow) — adapted from diag_view_consistency
# ---------------------------------------------------------------------------
@dataclass
class OracleContext:
    db: object
    records: list
    engine: object
    cost_codes: object
    projects: object
    vendors: object
    project_resolver: object
    contracts_by_row: dict


def _copy_db_readonly(src_path: str) -> Optional[str]:
    if not os.path.isfile(src_path):
        return None
    tmpdir = tempfile.mkdtemp(prefix="costflow_oracle_")
    dst = os.path.join(tmpdir, os.path.basename(src_path))
    for suffix in ("", "-wal", "-shm"):
        s = src_path + suffix
        if os.path.isfile(s):
            shutil.copy2(s, dst + suffix)
    return dst


def _build_contracts_by_row(db, records, engine, project_resolver) -> dict:
    from ..cost_code import load_cost_codes_from_db
    from ..db import ContractRowOverrideDAO
    from .contract_index import load_ledger_contracts
    from .contract_matching import LeafKey, match_contracts

    rec_by_id = {r.record_id: r for r in records}

    def _canon_project(tok) -> str:
        raw = str(tok or "").strip()
        if not raw:
            return raw
        try:
            return project_resolver.resolve_token(raw).project_name or raw
        except Exception:
            return raw

    leaves: list = []
    for sr in (engine.all_rows or {}).values():
        if getattr(sr, "level", None) not in (0, 3):
            continue
        if getattr(sr, "is_off_process", False):
            continue
        rec = rec_by_id.get(getattr(sr, "record_id", None))
        derived = (getattr(rec, "derived", None) or {}) if rec is not None else {}
        vendor = str(derived.get("recognized_vendor_name") or "")
        if (not vendor and rec is not None and derived.get("recognized_vendor_method") != "invalid_payee"
                and derived.get("vendor_recognition_schema_version") not in ("vendor_names.v8", "vendor_names.v9")):
            vendor = str(rec.get("payee") or "")
        detail = (
            " ".join(str(rec.get(k) or "") for k in ("desc_details", "desc_reason"))
            if rec is not None
            else ""
        )
        if "source_currency_unsupported_or_ambiguous" in (getattr(sr, "warning_flags", None) or []):
            continue
        leaves.append(
            LeafKey(
                row_id=sr.row_id,
                code=(getattr(sr, "recognized_cost_code", "") or getattr(sr, "cost_code", "") or ""),
                project=str(getattr(sr, "recognized_project_name", "") or ""),
                vendor=vendor,
                amount=float(getattr(sr, "split_amount", 0.0) or 0.0),
                detail=detail,
                project_id=sr.recognized_project_id,
                vendor_id=str(derived.get("recognized_vendor_id") or "") if derived.get("recognized_vendor_state") == "user" else str((sr.contract_allocation or {}).get("supplier_key") or (derived.get("recognized_vendor_id") if derived.get("recognized_vendor_state") == "confirmed" else "") or ""),
                        vendor_is_manual=derived.get("recognized_vendor_state") == "user",
                contract_allocation=dict(sr.contract_allocation),
            )
        )
    contracts = load_ledger_contracts(db, ORG_ID, _canon_project)
    overrides = ContractRowOverrideDAO(db).all_overrides(ORG_ID)
    result = match_contracts(leaves, contracts, overrides,
        cost_code_dictionary=frozenset(load_cost_codes_from_db(db, ORG_ID).by_code))
    return dict(result.contracts_by_row)


def load_headless(db_path: str, *, copy_first: bool = True) -> Optional[OracleContext]:
    """无界面、只读地复刻 app 加载管线。``copy_first`` 时拷副本(默认, 绝不碰线上库)。"""
    from ..cost_code import load_cost_codes_from_db
    from ..db import Database
    from ..loader import hydrate_recognition_from_db, load_flow_transactions
    from ..master_data_sync import load_projects_from_db, load_vendors_from_db
    from ..project_map import ProjectResolver
    from ..split_engine import SplitEngine
    from .split_cache import SplitCacheService

    path = _copy_db_readonly(db_path) if copy_first else db_path
    if path is None:
        return None
    db = Database(path)
    load_res = load_flow_transactions(db)
    records = load_res.records
    hydrate_recognition_from_db(db, records)
    cost_codes = load_cost_codes_from_db(db, ORG_ID)
    projects = load_projects_from_db(db, ORG_ID)
    vendors = load_vendors_from_db(db, ORG_ID)
    project_resolver = ProjectResolver(projects)
    engine = SplitEngine(projects, cost_codes)
    SplitCacheService(db).try_hydrate(engine, records)
    contracts_by_row = _build_contracts_by_row(db, records, engine, project_resolver)
    return OracleContext(
        db=db,
        records=records,
        engine=engine,
        cost_codes=cost_codes,
        projects=projects,
        vendors=vendors,
        project_resolver=project_resolver,
        contracts_by_row=contracts_by_row,
    )


# ---------------------------------------------------------------------------
# Snapshot builder
# ---------------------------------------------------------------------------
def view_snapshot(ctx: OracleContext, records: Optional[Sequence] = None) -> Snapshot:
    """跑 build_rows + build_footer_row 各视角, 抽全部金额单元格成可比对快照。

    ``records`` 缺省=全部(全量真值)。提速修复的「快路径」结果可用同函数取快照后与之比对。
    """
    from ..views.grid_columns import ViewMode, visible_columns
    from ..views.presenter import build_footer_row, build_rows

    recs = list(records if records is not None else ctx.records)
    snap = Snapshot()
    for vm in (ViewMode.FLOW, ViewMode.COST_CODE, ViewMode.SUPPLIER, ViewMode.FEE_CATEGORY):
        try:
            rows = build_rows(
                recs,
                ctx.engine,
                ctx.cost_codes,
                view_mode=vm,
                contracts_by_row=ctx.contracts_by_row,
                project_resolver=ctx.project_resolver,
            )
            footer = build_footer_row(rows, visible_columns(vm), vm)
        except Exception as e:  # noqa: BLE001 — 某视角构建失败不应中断其它视角的取证
            snap.cells[f"{vm.value}!ERROR"] = {("__error__", "msg"): float(len(str(e)))}
            continue
        view_cells: Dict[Tuple[str, str], float] = {}
        all_rows = list(rows) + ([footer] if footer else [])
        for row in all_rows:
            rid = str(getattr(row, "row_id", "") or "")
            cells = getattr(row, "cells", None) or getattr(row, "raw_cells", None) or {}
            for key in _AMOUNT_KEYS:
                if key in cells:
                    amt = _to_amt(cells.get(key))
                    if amt is not None:
                        view_cells[(rid, key)] = amt
        snap.cells[vm.value] = view_cells
    return snap


def snapshot_from_db(db_path: str) -> Optional[Snapshot]:
    """一步到位: 从 DB 路径(拷副本只读)算出全量真值快照。无库返回 None。"""
    ctx = load_headless(db_path)
    if ctx is None:
        return None
    return view_snapshot(ctx)

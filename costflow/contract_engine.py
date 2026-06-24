"""Contract bookkeeping for the 科目视角 contract columns (Phase 5).

(旧独立「合约视角」`ViewMode.CONTRACT` 已退役删除; 合同金额/规划等列现并入科目视角展示。)

The engine groups :class:`SplitRow` instances by a user-supplied
``contract_name`` so the grid can show:

* 合同金额合计  — total of the main contract + variations + standalone changes
* 主/变更合同金额 — same total with the change rows excluded if 单独执行=是
* 累计已付款    — sum of split_amount for the group
* 累计已付款比例
* 剩余未付款 / 比例
* 是否超付      — boolean

Storage lives in the existing ``contracts`` and ``contract_rows`` tables
(defined in costflow/db.py). This module sits between the raw split rows
and the presenter — the presenter consumes :class:`ContractAggregate`
objects produced here.

Phase 5.2 implements re-sorting (主合同 first, 变更合同 next, 单独执行
last) and Phase 5.3 surfaces the "needs confirmation" cell flag.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from .db import Database


KIND_PRIMARY = "主合同"
KIND_CHANGE = "变更合同"


@dataclass
class ContractMeta:
    """Per-contract metadata persisted via the ``contracts`` table."""
    contract_id: str
    project_key: str
    name: str
    cost_code: str = ""
    kind: str = KIND_PRIMARY
    standalone_change: bool = False
    amount_override: Optional[float] = None
    amount_confirmed: bool = False  # Phase 5.3 — true once user clicks 确认正确
    # 项目 8.2 — 合约规划金额（用户在合约视角第一栏填入的预算数字）。
    planned_no: str = ""
    planned_name: str = ""
    planned_amount: Optional[float] = None
    split_subject: str = ""
    split_amount: Optional[float] = None
    updated_at: float = 0.0


@dataclass
class ContractAggregate:
    """Result of summing one contract's rows."""
    contract_id: str
    name: str
    project_key: str
    cost_code: str
    kind: str
    standalone_change: bool
    total_amount: float = 0.0      # 合同金额合计 (all parts)
    primary_change_amount: float = 0.0  # 主 + 变更 (excludes 单独执行)
    cum_paid: float = 0.0
    cum_ratio: float = 0.0
    remaining: float = 0.0
    remaining_ratio: float = 0.0
    overpaid: bool = False
    amount_confirmed: bool = False
    # 项目 8.2 — 合约规划金额（pass-through，从 ContractMeta 取）。
    planned_no: str = ""
    planned_name: str = ""
    planned_amount: Optional[float] = None
    split_subject: str = ""
    split_amount: Optional[float] = None
    row_ids: List[str] = field(default_factory=list)


class ContractEngine:
    """Manages contract groupings + per-contract aggregation.

    Designed to be cheap to rebuild — call :meth:`reload` after any save
    instead of trying to keep in-memory state perfectly synced.
    """

    def __init__(self, db: Database):
        self.db = db
        self.meta_by_id: Dict[str, ContractMeta] = {}
        self.rows_by_contract: Dict[str, List[str]] = {}   # contract_id -> row_ids
        self.contract_for_row: Dict[str, str] = {}         # row_id -> contract_id
        self.splits_by_contract: Dict[str, List[Tuple[str, Optional[float]]]] = {}

    # ---- persistence ------------------------------------------------------
    def reload(self) -> None:
        self.meta_by_id.clear()
        self.rows_by_contract.clear()
        self.contract_for_row.clear()
        self.splits_by_contract.clear()
        for row in self.db.fetchall("SELECT * FROM contracts"):
            # planned_amount 列是 v3 才加的；旧库可能没有，sqlite Row 不支持
            # 默认值，所以走 try/except 兼容旧 schema。
            try:
                planned = row["planned_amount"]
            except (IndexError, KeyError):
                planned = None
            try:
                planned_no = row["planned_no"] or ""
            except (IndexError, KeyError):
                planned_no = ""
            try:
                planned_name = row["planned_name"] or ""
            except (IndexError, KeyError):
                planned_name = ""
            meta = ContractMeta(
                contract_id=row["contract_id"],
                project_key=row["project_key"],
                name=row["name"],
                cost_code=row["cost_code"] or "",
                kind=row["kind"] or KIND_PRIMARY,
                standalone_change=bool(row["standalone_change"]),
                amount_override=row["amount_override"],
                planned_no=planned_no,
                planned_name=planned_name,
                planned_amount=planned,
                updated_at=float(row["updated_at"] or 0.0),
            )
            self.meta_by_id[meta.contract_id] = meta
            self.rows_by_contract[meta.contract_id] = []
        for row in self.db.fetchall("SELECT * FROM contract_rows"):
            cid = row["contract_id"]
            rid = row["row_id"]
            self.rows_by_contract.setdefault(cid, []).append(rid)
            self.contract_for_row[rid] = cid
        try:
            for row in self.db.fetchall("SELECT * FROM contract_splits"):
                self.splits_by_contract.setdefault(row["contract_id"], []).append(
                    (row["split_subject"] or "", row["split_amount"])
                )
        except Exception:
            self.splits_by_contract = {}

    def assign(
        self,
        row_ids: Iterable[str],
        contract_name: str,
        *,
        project_key: str = "*",
        kind: str = KIND_PRIMARY,
        standalone_change: bool = False,
    ) -> str:
        """Assign ``row_ids`` to a contract; create the contract if absent.

        Returns the contract_id used.
        """
        contract_id = self._find_or_create(
            project_key=project_key, name=contract_name,
            kind=kind, standalone_change=standalone_change,
        )
        with self.db.transaction() as conn:
            for rid in row_ids:
                # Drop any prior assignment so move-between-contracts works.
                conn.execute("DELETE FROM contract_rows WHERE row_id=?", (rid,))
                conn.execute(
                    "INSERT OR REPLACE INTO contract_rows(contract_id, row_id) VALUES(?, ?)",
                    (contract_id, rid),
                )
        self.reload()
        return contract_id

    def unassign(self, row_ids: Iterable[str]) -> None:
        with self.db.transaction() as conn:
            for rid in row_ids:
                conn.execute("DELETE FROM contract_rows WHERE row_id=?", (rid,))
        self.reload()

    def set_kind(self, contract_id: str, kind: str) -> None:
        if kind not in {KIND_PRIMARY, KIND_CHANGE}:
            raise ValueError(f"Unknown contract kind: {kind}")
        self.db.execute(
            "UPDATE contracts SET kind=?, updated_at=? WHERE contract_id=?",
            (kind, time.time(), contract_id),
        )
        self.reload()

    def set_standalone(self, contract_id: str, value: bool) -> None:
        self.db.execute(
            "UPDATE contracts SET standalone_change=?, updated_at=? WHERE contract_id=?",
            (1 if value else 0, time.time(), contract_id),
        )
        self.reload()

    def set_amount_override(self, contract_id: str, amount: Optional[float]) -> None:
        self.db.execute(
            "UPDATE contracts SET amount_override=?, updated_at=? WHERE contract_id=?",
            (amount, time.time(), contract_id),
        )
        self.reload()

    def set_planned_amount(self, contract_id: str, amount: Optional[float]) -> None:
        """项目 8.2 — 合约规划金额回写（用户在第一栏填入的预算数字）。"""
        self.db.execute(
            "UPDATE contracts SET planned_amount=?, updated_at=? WHERE contract_id=?",
            (amount, time.time(), contract_id),
        )
        self.reload()

    def set_planned_no(self, contract_id: str, value: str) -> None:
        self.db.execute(
            "UPDATE contracts SET planned_no=?, updated_at=? WHERE contract_id=?",
            (str(value or "").strip(), time.time(), contract_id),
        )
        self.reload()

    def set_planned_name(self, contract_id: str, value: str) -> None:
        self.db.execute(
            "UPDATE contracts SET planned_name=?, updated_at=? WHERE contract_id=?",
            (str(value or "").strip(), time.time(), contract_id),
        )
        self.reload()

    def set_split(self, contract_id: str, subject: str, amount: Optional[float]) -> None:
        subject = str(subject or "").strip()
        if not subject:
            self.db.execute("DELETE FROM contract_splits WHERE contract_id=?", (contract_id,))
        else:
            self.db.execute(
                """
                INSERT INTO contract_splits(contract_id, split_subject, split_amount, updated_at)
                VALUES(?,?,?,?)
                ON CONFLICT(contract_id, split_subject) DO UPDATE SET
                    split_amount=excluded.split_amount,
                    updated_at=excluded.updated_at
                """,
                (contract_id, subject, amount, time.time()),
            )
        self.reload()

    def delete_split(self, contract_id: str, subject: str) -> None:
        self.db.execute(
            "DELETE FROM contract_splits WHERE contract_id=? AND split_subject=?",
            (contract_id, str(subject or "").strip()),
        )
        self.reload()

    # ---- aggregation -----------------------------------------------------
    def aggregate(self, split_rows_by_id: Dict[str, object]) -> List[ContractAggregate]:
        """Compute per-contract totals.

        ``split_rows_by_id`` should be ``SplitEngine.all_rows`` (a mapping
        from row_id to :class:`SplitRow`-like object with ``split_amount``).
        """
        out: List[ContractAggregate] = []
        for cid, meta in self.meta_by_id.items():
            row_ids = self.rows_by_contract.get(cid, [])
            rows = [split_rows_by_id[rid] for rid in row_ids if rid in split_rows_by_id]
            if not rows:
                # Still surface the empty contract so it shows up in the UI
                # with zero totals (helps users notice abandoned contracts).
                cum_paid = 0.0
            else:
                cum_paid = round(sum(float(getattr(r, "split_amount", 0.0) or 0.0)
                                     for r in rows), 2)
            # Total amount = override if set, else sum of split amounts.
            total = float(meta.amount_override) if meta.amount_override is not None else cum_paid
            # Primary/change amount excludes 单独执行 rows.
            primary_amt = total if not meta.standalone_change else 0.0
            splits = self.splits_by_contract.get(cid) or []
            split_subject = " | ".join(s for s, _ in splits if s)
            split_amount = round(sum(float(a or 0.0) for _, a in splits), 2) if splits else None
            ratio = cum_paid / total if total else 0.0
            remaining = total - cum_paid
            agg = ContractAggregate(
                contract_id=cid,
                name=meta.name,
                project_key=meta.project_key,
                cost_code=meta.cost_code,
                kind=meta.kind,
                standalone_change=meta.standalone_change,
                total_amount=total,
                primary_change_amount=primary_amt,
                cum_paid=cum_paid,
                cum_ratio=ratio,
                remaining=remaining,
                remaining_ratio=(1.0 - ratio) if total else 0.0,
                overpaid=remaining < 0,
                amount_confirmed=meta.amount_confirmed,
                planned_no=meta.planned_no,
                planned_name=meta.planned_name,
                planned_amount=meta.planned_amount,
                split_subject=split_subject,
                split_amount=split_amount,
                row_ids=row_ids,
            )
            out.append(agg)
        # Phase 5.2 — 主合同 → 变更合同 → 单独执行, then by name.
        out.sort(key=lambda a: (
            0 if a.kind == KIND_PRIMARY and not a.standalone_change else
            1 if a.kind == KIND_CHANGE and not a.standalone_change else 2,
            a.name,
        ))
        return out

    # ---- helpers ---------------------------------------------------------
    def _find_or_create(
        self,
        *,
        project_key: str,
        name: str,
        kind: str,
        standalone_change: bool,
    ) -> str:
        row = self.db.fetchone(
            "SELECT contract_id FROM contracts WHERE project_key=? AND name=? AND kind=?",
            (project_key, name, kind),
        )
        if row:
            return row["contract_id"]
        # uuid4 is collision-proof even for back-to-back calls within the same
        # millisecond (which broke the previous time-based scheme on fast loops).
        contract_id = f"ct-{uuid.uuid4().hex[:12]}"
        self.db.execute(
            """
            INSERT INTO contracts(contract_id, project_key, name, cost_code, kind,
                                  standalone_change, amount_override, updated_at)
            VALUES(?,?,?,?,?,?,?,?)
            """,
            (contract_id, project_key, name, "", kind,
             1 if standalone_change else 0, None, time.time()),
        )
        return contract_id

    def contract_for(self, row_id: str) -> Optional[ContractMeta]:
        cid = self.contract_for_row.get(row_id)
        if not cid:
            return None
        return self.meta_by_id.get(cid)

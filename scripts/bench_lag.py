"""卡顿提速实测台 (2026-06-24): 在真实库上逐项计时各热点操作, 用于科学评估改善幅度。

用法:  python scripts/bench_lag.py            # 默认全 flag ON
       COSTFLOW_BATCH_DB_PREFETCH=0 COSTFLOW_DEAD_CODE_CLEANUP=0 python scripts/bench_lag.py
两次跑(ON / OFF)对比即得每项实测提速。只读拷副本, 不碰线上库。
"""

from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass


def _t(fn, repeat=3):
    """跑 repeat 次取最小值(剔除抖动), 返回 (ms, 结果)。"""
    best = float("inf")
    res = None
    for _ in range(repeat):
        t0 = time.perf_counter()
        res = fn()
        best = min(best, (time.perf_counter() - t0) * 1000)
    return best, res


def main():
    from costflow.db import ContractLedgerDAO, ContractRowOverrideDAO
    from costflow.services.contract_index import load_ledger_contracts
    from costflow.services.contract_matching import LeafKey, match_contracts
    from costflow.services.correctness_oracle import load_headless
    from costflow.views.grid_columns import ViewMode
    from costflow.views.presenter import build_rows

    db_path = os.path.join(os.environ.get("APPDATA", ""), "CostFlow", "costflow.db")
    flags = {
        k: os.environ.get(k, "1")
        for k in ("COSTFLOW_BATCH_DB_PREFETCH", "COSTFLOW_DEAD_CODE_CLEANUP")
    }
    print(f"flags: {flags}")
    t_load, ctx = _t(lambda: load_headless(db_path), repeat=1)
    print(f"[load_headless]            {t_load:9.0f} ms   records={len(ctx.records):,}")

    # 1) ContractLedgerDAO.list_with_lines —— 修#9.1 N+1(1081 SQL → 2)
    dao = ContractLedgerDAO(ctx.db)
    t_lwl, contracts_rows = _t(lambda: dao.list_with_lines("local"))
    print(f"[list_with_lines #9.1]     {t_lwl:9.1f} ms   contracts={len(contracts_rows):,}")

    # 2) 全合同匹配(收叶子 + load_ledger + overrides + match) —— 修#1 缓存每次省的就是这一坨
    def _canon(tok):
        try:
            return ctx.project_resolver.resolve_token(str(tok or "")).project_name or str(tok or "")
        except Exception:
            return str(tok or "")

    def _full_match():
        leaves = []
        rec_by = {r.record_id: r for r in ctx.records}
        for sr in (ctx.engine.all_rows or {}).values():
            if getattr(sr, "level", None) not in (0, 3) or getattr(sr, "is_off_process", False):
                continue
            rec = rec_by.get(getattr(sr, "record_id", None))
            der = (getattr(rec, "derived", None) or {}) if rec else {}
            vendor = str(der.get("recognized_vendor_name") or (rec.get("payee") if rec else "") or "")
            leaves.append(
                LeafKey(
                    row_id=sr.row_id,
                    code=(getattr(sr, "recognized_cost_code", "") or getattr(sr, "cost_code", "") or ""),
                    project=str(getattr(sr, "recognized_project_name", "") or ""),
                    vendor=vendor,
                    amount=float(getattr(sr, "split_amount", 0.0) or 0.0),
                    detail="",
                )
            )
        contracts = load_ledger_contracts(ctx.db, "local", _canon)
        overrides = ContractRowOverrideDAO(ctx.db).all_overrides("local")
        return match_contracts(leaves, contracts, overrides)

    t_match, _ = _t(_full_match)
    print(f"[full contract match #1]   {t_match:9.1f} ms   (缓存命中时=~0ms)")

    # 3) build_rows COST_CODE 全量 —— 修#8 死代码清理影响这里
    def _build():
        return build_rows(
            ctx.records,
            ctx.engine,
            ctx.cost_codes,
            view_mode=ViewMode.COST_CODE,
            contracts_by_row=ctx.contracts_by_row,
            project_resolver=ctx.project_resolver,
        )

    t_build, rows = _t(_build)
    print(f"[build_rows COST_CODE #8]  {t_build:9.1f} ms   rows={len(rows):,}")

    # 4) build_rows FLOW(无合同/动态列, 看纯拆分铺行成本)
    def _build_flow():
        return build_rows(
            ctx.records,
            ctx.engine,
            ctx.cost_codes,
            view_mode=ViewMode.FLOW,
            contracts_by_row=ctx.contracts_by_row,
            project_resolver=ctx.project_resolver,
        )

    t_flow, frows = _t(_build_flow)
    print(f"[build_rows FLOW]          {t_flow:9.1f} ms   rows={len(frows):,}")

    print("-" * 60)
    print(
        f"一次冷刷新热点合计(match+build_cost_code): {t_match + t_build:9.1f} ms"
        f"  | 缓存命中后(仅 build): {t_build:9.1f} ms"
    )


if __name__ == "__main__":
    main()

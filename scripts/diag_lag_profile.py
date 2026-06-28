"""READ-ONLY 卡顿热点定位: 在真实库副本上 profile 四处秒级真凶, 把"该优化哪个内部函数"用数字钉死。

绝不碰线上库(拷副本)。不启动 Qt。对应 plan 的 P0-①(重识别)/P0-②(footer 锚)。

测:
  1. re_recognize_flows(全量)   —— 改合同/工人后的 33-50s 真凶; cProfile 看是 recognize_split_cost_code(字典模糊)还是 _align_to_contract。
  2. re_recognize_flows(单项目子集) —— 证明"按项目缩范围"能把 33-50s → 子秒(P0-① 的依据)。
  3. CostSummaryPresenter.build_view(include_unconfirmed=False) —— footer 已发生锚的 35s。
  4. 每项目 record 数分布 —— 缩范围收益估计。

用法: python scripts/diag_lag_profile.py [DB_PATH]
"""

from __future__ import annotations

import cProfile
import io
import os
import pstats
import shutil
import sys
import tempfile
import time

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
except Exception:
    pass

ORG_ID = "local"


def _copy_db(src):
    if not os.path.isfile(src):
        return None
    tmp = tempfile.mkdtemp(prefix="costflow_lag_")
    dst = os.path.join(tmp, os.path.basename(src))
    for suf in ("", "-wal", "-shm"):
        if os.path.isfile(src + suf):
            shutil.copy2(src + suf, dst + suf)
    return dst


def _ms(fn, *a, **k):
    t0 = time.perf_counter()
    r = fn(*a, **k)
    return (time.perf_counter() - t0) * 1000.0, r


def main(argv):
    appdata = os.environ.get("APPDATA", "")
    cands = argv or [
        os.path.join(appdata, "CostFlow", "costflow.db") if appdata else "",
        os.path.join(_REPO_ROOT, "data", "costflow.db"),
    ]
    src = next((p for p in cands if p and os.path.isfile(p)), None)
    if not src:
        print("No DB found.")
        return 1
    copy = _copy_db(src)
    print("=" * 80)
    print(f"SOURCE: {src}\nCOPY  : {copy}")
    print("=" * 80)

    from costflow.cost_code import load_cost_codes_from_db
    from costflow.db import Database
    from costflow.loader import hydrate_recognition_from_db, load_flow_transactions
    from costflow.master_data_sync import load_projects_from_db, load_vendors_from_db
    from costflow.project_map import ProjectResolver, VendorResolver
    from costflow.services.contract_index import build_contract_index
    from costflow.services.split_cache import SplitCacheService
    from costflow.split_engine import SplitEngine

    db = Database(copy)
    load_res = load_flow_transactions(db)
    records = load_res.records
    hydrate_recognition_from_db(db, records)
    cost_codes = load_cost_codes_from_db(db, ORG_ID)
    projects = load_projects_from_db(db, ORG_ID)
    vendors = load_vendors_from_db(db, ORG_ID)
    project_resolver = ProjectResolver(projects)
    engine = SplitEngine(projects, cost_codes)
    cache = SplitCacheService(db)
    cache.try_hydrate(engine, records)
    records_by_id = {r.record_id: r for r in records}
    print(f"records={len(records)} leaves={len(engine.all_rows or {})}")

    # 装合同识别索引(对齐需要), 与 app 同口径
    def _pcanon(tok):
        try:
            return project_resolver.resolve_token(str(tok or "")).project_name or str(tok or "")
        except Exception:
            return str(tok or "")

    vres = VendorResolver(vendors)
    ci = build_contract_index(db, ORG_ID, cost_codes, vres, _pcanon)
    if ci is not None:
        engine.set_contract_index(ci)
    print(f"contract_index attached: {ci is not None}")

    # 1) re_recognize_flows 全量 ×2
    print("\n--- ① re_recognize_flows 全量 (改合同/工人触发的 33-50s) ---")
    for i in range(2):
        ms, changed = _ms(engine.re_recognize_flows, records_by_id)
        print(f"  full #{i+1}: {ms:>9.1f} ms  changed={changed}  realigned_rids={len(engine.last_realigned_record_ids or ())}")

    # cProfile 看内部热点
    print("\n--- ① cProfile 内部热点 (top 15 by cumtime) ---")
    pr = cProfile.Profile()
    pr.enable()
    engine.re_recognize_flows(records_by_id)
    pr.disable()
    sbuf = io.StringIO()
    pstats.Stats(pr, stream=sbuf).sort_stats("cumulative").print_stats(15)
    print("\n".join(sbuf.getvalue().splitlines()[:30]))

    # 2) 每项目 record 数分布 + 单项目子集 realign
    print("\n--- ② 按项目缩范围的收益 (P0-①) ---")
    proj_to_rids: dict = {}
    for rid, rows in engine.rows_by_record.items():
        for sr in rows:
            pid = str(getattr(sr, "recognized_project_id", "") or "")
            if pid:
                proj_to_rids.setdefault(pid, set()).add(rid)
                break
    if proj_to_rids:
        sizes = sorted((len(v) for v in proj_to_rids.values()))
        print(f"  项目数={len(proj_to_rids)}  每项目 record 数: min={sizes[0]} 中位={sizes[len(sizes)//2]} max={sizes[-1]}")
        # 取最大项目, 模拟"只重识别该项目"(用临时子集引擎遍历模拟; 真实现会在 re_recognize_flows 加 only_record_ids)
        big_pid = max(proj_to_rids, key=lambda p: len(proj_to_rids[p]))
        subset = proj_to_rids[big_pid]
        saved = {rid: engine.rows_by_record[rid] for rid in subset}
        full_map = engine.rows_by_record
        try:
            engine.rows_by_record = saved  # 临时只看该项目 → 模拟 scoped
            ms, changed = _ms(engine.re_recognize_flows, records_by_id)
            print(f"  scoped(最大项目 {len(subset)} records): {ms:>9.1f} ms changed={changed}  ← 对比全量 33-50s")
        finally:
            engine.rows_by_record = full_map

    # 3) footer 已发生锚 (CostSummaryPresenter)
    print("\n--- ③ footer 已发生锚 CostSummaryPresenter.build_view(include_unconfirmed=False) (35s) ---")
    try:
        from costflow.services.project_views import CostSummaryPresenter

        pres = CostSummaryPresenter(db)
        for i in range(2):
            ms, view = _ms(pres.build_view, include_unconfirmed=False)
            n = len(getattr(view, "rows", ()) or ()) if view is not None else 0
            print(f"  build_view #{i+1}: {ms:>9.1f} ms  rows={n}")
    except Exception as e:
        print(f"  <err {e}>")

    print("=" * 80)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

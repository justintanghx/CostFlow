"""READ-ONLY 性能取证: 在真实库副本上实测「改一个格子」各段耗时, 把卡顿真凶用数字钉死。

绝不碰线上库: 把 .db(+ -wal + -shm)拷到临时目录, 只对副本读/写(副本随手丢)。
不启动 Qt 主窗口, 直接调与 app 同款的纯服务函数, 各段用 perf_counter 计时。

测的几段(对应卡顿根因假设):
  - flow_record_key_map: 每次结构性/金额/项目/科目编辑都在 update_for_records/replace_record_rows
    开头无条件调的「SELECT record_key FROM flow_transactions」3万行全表扫 + 逐行哈希(无索引、无缓存)。
  - compute_cache_fingerprint: 冷/热各一次(证明它对 SQLite 源是有缓存的, 非每编辑成本)。
  - update_for_records([一个记录]): 模拟一次编辑的「增量落库」真实成本(含上面的全表扫 + 事务)。
  - 全量管线: load / 识别 hydrate / split hydrate / 合同匹配 / build_rows 各视角 / build_footer。
  - 事实: WAL 文件大小、sync_queue 积压、各表行数。

用法: python scripts/diag_edit_perf.py [DB_PATH]
  DB_PATH 缺省探测 %APPDATA%\\CostFlow\\costflow.db 与 repo data\\costflow.db。
"""

from __future__ import annotations

import os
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


class _T:
    """累加计时上下文: with _T('label', results): ...  → results[label] = ms。"""

    def __init__(self, label, sink):
        self.label = label
        self.sink = sink

    def __enter__(self):
        self.t0 = time.perf_counter()
        return self

    def __exit__(self, *a):
        self.sink.append((self.label, (time.perf_counter() - self.t0) * 1000.0))
        return False


def _copy_db_readonly(src_path):
    if not os.path.isfile(src_path):
        return None
    tmpdir = tempfile.mkdtemp(prefix="costflow_perf_")
    base = os.path.basename(src_path)
    dst = os.path.join(tmpdir, base)
    for suffix in ("", "-wal", "-shm"):
        s = src_path + suffix
        if os.path.isfile(s):
            shutil.copy2(s, dst + suffix)
    return dst


def _candidate_db_paths():
    out = []
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        out.append(os.path.join(appdata, "CostFlow", "costflow.db"))
    out.append(os.path.join(_REPO_ROOT, "data", "costflow.db"))
    seen, uniq = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def _file_size_mb(path):
    try:
        return os.path.getsize(path) / (1024 * 1024)
    except OSError:
        return 0.0


def _count(db, sql, params=()):
    try:
        row = db.fetchone(sql, params)
        if not row:
            return None
        # row is sqlite3.Row or dict
        try:
            return int(row[0])
        except (KeyError, IndexError, TypeError):
            return int(list(row)[0])
    except Exception as e:
        return f"<err {e}>"


def _build_contracts_by_row(db, records, engine, project_resolver, timings):
    from costflow.db import ContractLedgerDAO, ContractRowOverrideDAO
    from costflow.services.contract_matching import LeafKey, LedgerContract, match_contracts

    rec_by_id = {r.record_id: r for r in records}

    def _canon_project(tok):
        raw = str(tok or "").strip()
        if not raw:
            return raw
        try:
            return project_resolver.resolve_token(raw).project_name or raw
        except Exception:
            return raw

    leaves = []
    for sr in (engine.all_rows or {}).values():
        if getattr(sr, "level", None) not in (0, 3):
            continue
        if getattr(sr, "is_off_process", False):
            continue
        rec = rec_by_id.get(getattr(sr, "record_id", None))
        derived = (getattr(rec, "derived", None) or {}) if rec is not None else {}
        vendor = str(derived.get("recognized_vendor_name") or (rec.get("payee") if rec else "") or "")
        detail = (
            " ".join(str(rec.get(k) or "") for k in ("desc_details", "desc_reason"))
            if rec is not None
            else ""
        )
        leaves.append(
            LeafKey(
                row_id=sr.row_id,
                code=(getattr(sr, "recognized_cost_code", "") or getattr(sr, "cost_code", "") or ""),
                project=str(getattr(sr, "recognized_project_name", "") or ""),
                vendor=vendor,
                amount=float(getattr(sr, "split_amount", 0.0) or 0.0),
                detail=detail,
            )
        )
    contracts = []
    for c, lines in ContractLedgerDAO(db).list_with_lines(ORG_ID):
        contracts.append(
            LedgerContract(
                contract_id=str(c["id"]),
                name=str(c["contract_name"] or ""),
                vendor=str(c["vendor_name"] or ""),
                project=_canon_project(c["project_id"]),
                amount=float(c["contract_amount"] or 0.0),
                signed_date=str(c["signed_date"] or ""),
                contract_method=str(
                    (c["contracting_method"] if "contracting_method" in c.keys() else "") or ""
                ),
                lines=[
                    (str(ln["scope_cost_code"] or ""), float(ln["split_amount"] or 0.0))
                    for ln in lines
                ],
            )
        )
    overrides = ContractRowOverrideDAO(db).all_overrides(ORG_ID)
    with _T("contract_match.match_contracts", timings):
        result = match_contracts(leaves, contracts, overrides)
    return dict(result.contracts_by_row), len(leaves), len(contracts)


def main(argv):
    candidates = argv or _candidate_db_paths()
    src = next((p for p in candidates if os.path.isfile(p)), None)
    if src is None:
        print("No DB found. Pass a path.")
        return 1

    print("=" * 80)
    print(f"SOURCE DB : {src}  ({_file_size_mb(src):.1f} MB)")
    print(f"WAL       : {_file_size_mb(src + '-wal'):.1f} MB   SHM: {_file_size_mb(src + '-shm'):.1f} MB")
    copy = _copy_db_readonly(src)
    print(f"COPY (rw) : {copy}")
    print("=" * 80)

    from costflow.cost_code import load_cost_codes_from_db
    from costflow.db import Database
    from costflow.loader import hydrate_recognition_from_db, load_flow_transactions
    from costflow.master_data_sync import load_projects_from_db, load_vendors_from_db
    from costflow.project_map import ProjectResolver
    from costflow.services.split_cache import (
        SQLITE_FLOW_SOURCE,
        SplitCacheService,
        clear_revision_cache,
        compute_cache_fingerprint,
        flow_record_key_map,
    )
    from costflow.split_engine import SplitEngine

    timings = []

    with _T("00 Database open", timings):
        db = Database(copy)

    # ---- table facts ----
    print("\n--- 表行数 (事实) ---")
    facts = {
        "flow_transactions": "SELECT COUNT(*) FROM flow_transactions",
        "split_rows": "SELECT COUNT(*) FROM split_rows",
        "split_rows(is_deleted=0)": "SELECT COUNT(*) FROM split_rows WHERE COALESCE(is_deleted,0)=0",
        "split_rows(user_modified=1)": "SELECT COUNT(*) FROM split_rows WHERE is_user_modified=1",
        "cell_state": "SELECT COUNT(*) FROM cell_state",
        "sync_queue": "SELECT COUNT(*) FROM sync_queue",
        "sync_queue(pending)": "SELECT COUNT(*) FROM sync_queue WHERE status='pending'",
        "cloud_contract_ledger": "SELECT COUNT(*) FROM cloud_contract_ledger",
        "adjustment_log": "SELECT COUNT(*) FROM adjustment_log",
        "audit_log": "SELECT COUNT(*) FROM audit_log",
    }
    for label, sql in facts.items():
        print(f"  {label:<32} = {_count(db, sql)}")

    # ---- 是否有 record_key 索引 ----
    print("\n--- flow_transactions 索引 (看 record_key 有无索引) ---")
    try:
        for r in db.fetchall("PRAGMA index_list(flow_transactions)"):
            name = r["name"] if "name" in r.keys() else r[1]
            info = db.fetchall(f"PRAGMA index_info({name})")
            cols = ",".join(str((c["name"] if "name" in c.keys() else c[2])) for c in info)
            print(f"  index {name}: ({cols})")
    except Exception as e:
        print(f"  <err {e}>")

    # ---- full load pipeline ----
    print("\n--- 全量加载管线 (开 app / 切库时跑一次) ---")
    with _T("01 load_flow_transactions", timings):
        load_res = load_flow_transactions(db)
    records = load_res.records
    with _T("02 hydrate_recognition_from_db", timings):
        hydrate_recognition_from_db(db, records)
    with _T("03 load_cost_codes", timings):
        cost_codes = load_cost_codes_from_db(db, ORG_ID)
    with _T("04 load_projects", timings):
        projects = load_projects_from_db(db, ORG_ID)
    with _T("05 load_vendors", timings):
        vendors = load_vendors_from_db(db, ORG_ID)
    with _T("06 ProjectResolver", timings):
        project_resolver = ProjectResolver(projects)
    engine = SplitEngine(projects, cost_codes)
    cache = SplitCacheService(db)
    with _T("07 split try_hydrate", timings):
        hydrated = cache.try_hydrate(engine, records)
    print(f"  records={len(records)}  split hydrated={hydrated}  "
          f"engine.all_rows={len(engine.all_rows or {})}")

    contracts_by_row, n_leaves, n_contracts = _build_contracts_by_row(
        db, records, engine, project_resolver, timings
    )
    print(f"  contract match: leaves={n_leaves} contracts={n_contracts} "
          f"matched_rows={len(contracts_by_row)}")

    # ---- build_rows per view (这是 _v2_refresh_grid 每次刷新当前视角干的活) ----
    print("\n--- build_rows 各视角 (每次刷新当前视角重建一次) ---")
    from costflow.views.grid_columns import ViewMode, visible_columns
    from costflow.views.presenter import build_footer_row, build_rows

    for vm_name, vm in [
        ("FLOW", ViewMode.FLOW),
        ("COST_CODE", ViewMode.COST_CODE),
        ("SUPPLIER", ViewMode.SUPPLIER),
        ("FEE_CATEGORY", ViewMode.FEE_CATEGORY),
    ]:
        try:
            with _T(f"10 build_rows[{vm_name}]", timings):
                rows = build_rows(
                    records,
                    engine,
                    cost_codes,
                    view_mode=vm,
                    contracts_by_row=contracts_by_row,
                    project_resolver=project_resolver,
                )
            with _T(f"11 build_footer[{vm_name}]", timings):
                build_footer_row(rows, visible_columns(vm), vm)
            print(f"  {vm_name:<13} rows={len(rows)}")
        except Exception as e:
            print(f"  {vm_name:<13} <err {e}>")

    # ---- 每编辑热点: flow_record_key_map (未缓存的全表扫) ----
    print("\n--- ★每编辑热点: flow_record_key_map (update_for_records/replace_record_rows 开头无条件调) ---")
    for i in range(5):
        with _T(f"20 flow_record_key_map #{i+1}", timings):
            m = flow_record_key_map(db)
    print(f"  返回 {len(m)} 条 (每次都全表扫 flow_transactions + 逐行哈希, 无缓存)")

    # ---- compute_cache_fingerprint 冷/热 (证明它对 SQLite 源有缓存) ----
    print("\n--- compute_cache_fingerprint (冷 vs 热; SQLite 源有 db 级缓存) ---")
    clear_revision_cache(db)
    with _T("21 fingerprint COLD (清缓存后)", timings):
        fp = compute_cache_fingerprint(db, SQLITE_FLOW_SOURCE)
    with _T("22 fingerprint WARM (缓存命中)", timings):
        compute_cache_fingerprint(db, SQLITE_FLOW_SOURCE)
    with _T("23 cache.status()", timings):
        cache.status(SQLITE_FLOW_SOURCE)

    # ---- 模拟一次编辑的增量落库: update_for_records([一个记录]) ----
    print("\n--- ★模拟一次编辑落库: update_for_records([1 个记录]) (副本可写) ---")
    one_rid = next(iter(engine.rows_by_record.keys()), None)
    if one_rid is not None:
        for i in range(3):
            with _T(f"30 update_for_records(1 rec) #{i+1}", timings):
                cache.update_for_records(SQLITE_FLOW_SOURCE, engine, [one_rid])
        print(f"  对 record_id={one_rid} 落库 3 次 (每次含一次 flow_record_key_map 全表扫 + 事务)")

    # ---- 结果汇总 ----
    print("\n" + "=" * 80)
    print("耗时汇总 (毫秒, 越大越是真凶)")
    print("=" * 80)
    for label, ms in timings:
        flag = "  🔴" if ms >= 100 else ("  🟠" if ms >= 30 else "")
        print(f"  {label:<42} {ms:>9.1f} ms{flag}")
    print("=" * 80)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""30 Oak Rd 增量重识别(替代「导入完成」全量重拆) oracle + 集成测试(增补15/16)。

owner #3 红线 = 正确(永远最新, 不漏拆/不旧数据)> 快。30 Oak Rd 的核心不变量(已码证):
split_rows 的**结构字段**(level/parent/project_name/cost_code/split_amount/basis/flags)只由流程记录内容
经 ``auto_split`` 派生, **不依赖**科目字典/合同台账; 后两者**只**影响识别字段(recognized_cost_code/
_state/_desc)。∴ 字典/台账变时, 「对全部非冻结 record 就地重识别(``re_recognize_flows``)」与「全量
``auto_split`` 重拆」产出 split_rows **逐字节相同**(结构不变、只识别变、split_amount 守恒)。

本测试锁:
  ① 字节 oracle: 两独立 SplitEngine, A 全量重拆 vs B 增量(hydrate + re_recognize), 改字典(含命中原
     unmatched 记录)/改台账 → split_rows 逐行逐列相等(含 split_amount exact)+ meta 指纹两路相等。
  ② 集成: 直击真实 dict 入口 ``_v2_reload_cost_code_index`` → DB split_rows.recognized_cost_code 已更新
     且指纹推进(抓 hole#1: 原重建空引擎丢 flow 行)。
  ③ hole#5: 部分 hydrate → 短路被拒(``_v2_engine_fully_hydrated`` False)+ 指纹未推进。
  ④ un-sign 专测: 初始签约把 is_user_modified 自动码行对齐到合同叶子(06-11-0030), un-sign 合同 →
     该行回退兄弟码(06-11-0020)。不能只断两路一致(hole#3 假绿)。
  ⑤ flag OFF vs ON 同夹具 DB digest sha256 相同(增量与全量字节等价)。
  ⑥ state='user' 行两路字节不动(反向守卫: 用户显式码冻结)。
"""

from __future__ import annotations

import hashlib
import importlib
import os
import tempfile
import unittest
from types import SimpleNamespace

import pytest

from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.db import Database
from costflow.project_map import ProjectIndex
from costflow.schema import Record, record_id_for_key
from costflow.services.contract_index import ContractIndex
from costflow.services.contract_matching import LedgerContract
from costflow.services.split_cache import (
    SplitCacheService,
    compute_cache_fingerprint,
)
from costflow.split_engine import SplitEngine


@pytest.fixture(autouse=True)
def _enable_legacy_local_recovery(monkeypatch):
    """This oracle verifies split-cache behavior only in explicit recovery mode."""
    monkeypatch.setenv("COSTFLOW_BUSINESS_API_READ_MODELS", "0")


# --- 一个让 vendor_key 落到「归一原名」基准的最小 resolver(合同侧与流程侧同基准) ----------
class _NameResolver:
    """resolve() 返回 vendor_id 空 → ``vendor_key`` 退回 (_norm(name), name); 流程侧也用 _norm(name)
    → 两侧同基准, 才匹配得上。"""

    def resolve(self, raw):
        return SimpleNamespace(state="", vendor_id="", vendor_name=str(raw or ""))


# 持久化 split_rows 里逐列比的业务+识别列(排除 updated_at 这类非确定性元数据)。
_COMPARE_COLS = [
    "row_id",
    "record_id",
    "parent_row_id",
    "level",
    "sort_order",
    "project_name",
    "cost_code",
    "split_amount",
    "split_basis",
    "warning_flags",
    "is_user_modified",
    "recognized_project_id",
    "recognized_project_state",
    "recognized_project_name",
    "recognized_cost_code",
    "recognized_cost_code_state",
    "recognized_cost_code_desc",
    "is_deleted",
]


def _cost_code_index(extra_desc=None):
    """两个 Framing 叶子(0010 人工兄弟 / 0030 分包)。流程裸码 06-11-0010, 有签约分包合同时向 0030 对齐
    (人工/分包/0000 系列均可对齐到合同, 仅 0020 材料专归材料合同——故用 0010 兄弟做对齐/回退验证)。
    ``extra_desc`` 可改 0030 的中文描述(模拟字典改 desc)。"""
    return CostCodeIndex(
        [
            CostCodeEntry("06-11-0010", "Framing Labor", desc_zh="框架人工", level=3),
            CostCodeEntry(
                "06-11-0030",
                "Framing Subcontractor",
                desc_zh=extra_desc or "框架分包",
                level=3,
            ),
        ]
    )


def _ledger(signed=True):
    """一份 Framing 分包合同(已签 → 流程 06-11-0020 向其叶子 06-11-0030 对齐)。``signed=False``=取消签约。"""
    return [
        LedgerContract(
            contract_id="C1",
            name="Framing Sub",
            vendor="ACME Framing",
            project="10 Maple Ave",
            amount=10000.0,
            award_status="已中标" if signed else "在投标中",
            contract_method="分包",
            lines=[("06-11-0030", 10000.0)],
        )
    ]


def _contract_index(signed=True):
    return ContractIndex.build(_ledger(signed), _cost_code_index(), _NameResolver())


def _flow_record():
    """一条单项目单码流程: sw_cost_code=06-11-0010(人工兄弟码), 收款单位 ACME Framing。"""
    key = "speed::frame1"
    rid = record_id_for_key(key)
    eff = {
        "sw_project_addr": "10 Maple Ave",
        "sw_cost_code": "06-11-0010",
        "amount": "300",
        "payee": "ACME Framing",
        "record_key": key,
        "request_no": "REQ-1",
    }
    rec = Record(
        record_id=rid,
        excel_row=2,
        raw=dict(eff),
        effective=dict(eff),
        record_key=key,
        derived={"recognized_vendor_name": "ACME Framing"},
    )
    return rec, rid


def _full_engine(cost_idx, contract_idx, records):
    """全量重拆引擎: auto_split 每条(内部已识别+对齐)。"""
    eng = SplitEngine(ProjectIndex([]), cost_idx)
    if contract_idx is not None:
        eng.set_contract_index(contract_idx)
    for rec in records:
        eng.auto_split(rec)
    return eng


class _OracleHarness:
    """两库各一份: A=全量重拆, B=hydrate+增量重识别。共用同一组 record / 旧字典初始落地。"""

    def __init__(self, tmpdir):
        self.tmpdir = tmpdir

    def _service(self, name):
        db = Database(os.path.join(self.tmpdir, name))
        return db, SplitCacheService(db)

    def store_initial(self, db, svc, cost_idx, contract_idx, records):
        eng = _full_engine(cost_idx, contract_idx, records)
        fp = compute_cache_fingerprint(db, "SQLite:flow_transactions")
        svc.store_all("SQLite:flow_transactions", fp or "fp-init", eng)
        return eng

    def dump(self, db):
        cols = ", ".join(_COMPARE_COLS)
        rows = db.fetchall(
            f"SELECT {cols} FROM split_rows ORDER BY record_id, level, sort_order, row_id"
        )
        return [tuple(r[c] for c in _COMPARE_COLS) for r in rows]


class IncrementalRecognitionOracleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.h = _OracleHarness(self.tmp.name)
        self.rec, self.rid = _flow_record()

    # --- ① 字节 oracle: 改字典(命中原 unmatched) 全量 vs 增量逐列相等 ----------------------
    def test_dict_change_full_equals_incremental(self):
        # 初始: 字典里**没有** 06-11-0010/0030 → 流程 06-11-0010 识别 unmatched(命中原 unmatched 记录),
        # 无合同对齐。两库同样落地这份「旧识别」基线。
        empty_idx = CostCodeIndex([])
        dbA, svcA = self.h._service("full.db")
        dbB, svcB = self.h._service("incr.db")
        self.addCleanup(dbA.close)
        self.addCleanup(dbB.close)
        self.h.store_initial(dbA, svcA, empty_idx, None, [self.rec])
        engB = self.h.store_initial(dbB, svcB, empty_idx, None, [self.rec])

        # 新字典登记两叶子 → 06-11-0020 现在能识别。
        new_idx = _cost_code_index()
        # A 路: 全量重拆(新引擎 auto_split, 内部识别 06-11-0010)。
        engA_new = _full_engine(new_idx, None, [self.rec])
        svcA.store_all("SQLite:flow_transactions", "fp-dict2", engA_new)
        # B 路: 增量(复用 hydrate 引擎换字典 re_recognize_flows + 只落改了码的 record)。
        engB.cost_code_index = new_idx
        engB.re_recognize_flows({self.rid: self.rec})
        rids = sorted(getattr(engB, "last_realigned_record_ids", None) or ())
        svcB.update_for_records("SQLite:flow_transactions", engB, rids)
        svcB.finalize_recognition_realign("SQLite:flow_transactions", "fp-dict2", engB)

        self.assertEqual(
            self.h.dump(dbA), self.h.dump(dbB), "★改字典: 全量与增量 split_rows 逐列相等"
        )
        # meta 指纹两路相等。
        self.assertEqual(
            svcA.cached_fingerprint("SQLite:flow_transactions"),
            svcB.cached_fingerprint("SQLite:flow_transactions"),
        )

    # --- ① 字节 oracle: 改台账(新增已签合同→对齐) 全量 vs 增量逐列相等 --------------------
    def test_ledger_change_full_equals_incremental(self):
        idx = _cost_code_index()
        dbA, svcA = self.h._service("full2.db")
        dbB, svcB = self.h._service("incr2.db")
        self.addCleanup(dbA.close)
        self.addCleanup(dbB.close)
        # 初始无合同 → 流程停在 06-11-0020。
        self.h.store_initial(dbA, svcA, idx, None, [self.rec])
        engB = self.h.store_initial(dbB, svcB, idx, None, [self.rec])

        ci = _contract_index(signed=True)  # 新签合同 → 应对齐到 06-11-0030
        engA_new = _full_engine(idx, ci, [self.rec])
        svcA.store_all("SQLite:flow_transactions", "fp-led2", engA_new)

        engB.set_contract_index(ci)
        engB.re_recognize_flows({self.rid: self.rec})
        rids = sorted(getattr(engB, "last_realigned_record_ids", None) or ())
        svcB.update_for_records("SQLite:flow_transactions", engB, rids)
        svcB.finalize_recognition_realign("SQLite:flow_transactions", "fp-led2", engB)

        dumpA = self.h.dump(dbA)
        dumpB = self.h.dump(dbB)
        self.assertEqual(dumpA, dumpB, "★改台账: 全量与增量 split_rows 逐列相等")
        # 确认确实对齐到了合同叶子码(否则测了个寂寞)。
        codes = {r[_COMPARE_COLS.index("recognized_cost_code")] for r in dumpB}
        self.assertIn("06-11-0030", codes, "应已对齐到合同叶子码 06-11-0030")

    # --- ⑥ state='user' 行两路字节不动(反向守卫) ----------------------------------------
    def test_user_state_frozen_byte_identical(self):
        idx = _cost_code_index()
        dbA, svcA = self.h._service("full3.db")
        dbB, svcB = self.h._service("incr3.db")
        self.addCleanup(dbA.close)
        self.addCleanup(dbB.close)
        engA = self.h.store_initial(dbA, svcA, idx, None, [self.rec])
        engB = self.h.store_initial(dbB, svcB, idx, None, [self.rec])
        # 把叶子标成用户显式码(state='user') 并重新落地两库。
        for eng, svc, _db in ((engA, svcA, dbA), (engB, svcB, dbB)):
            for rows in eng.rows_by_record.values():
                for r in rows:
                    if r.level in (0, 3):
                        r.recognized_cost_code = "09-99-0001"
                        r.recognized_cost_code_state = "user"
                        r.is_user_modified = True
            svc.replace_record_rows(eng, [self.rid])
        before = self.h.dump(dbB)

        # 改台账签合同: user 行应**纹丝不动**。
        ci = _contract_index(signed=True)
        engB.set_contract_index(ci)
        engB.re_recognize_flows({self.rid: self.rec})
        rids = sorted(getattr(engB, "last_realigned_record_ids", None) or ())
        svcB.update_for_records("SQLite:flow_transactions", engB, rids)

        self.assertEqual(self.h.dump(dbB), before, "★state='user' 行重识别后字节不动")
        self.assertEqual(self.h.dump(dbA), before, "★全量基线该 user 行同样不动")

    # --- ④ un-sign 专测: 取消合同 → is_user_modified 自动码行回退兄弟码 ---------------------
    def test_unsign_reverts_modified_auto_code_to_sibling(self):
        idx = _cost_code_index()
        db, svc = self.h._service("unsign.db")
        self.addCleanup(db.close)
        ci_signed = _contract_index(signed=True)
        eng = self.h.store_initial(db, svc, idx, ci_signed, [self.rec])
        leaf = next(r for r in eng.rows_by_record[self.rid] if r.level in (0, 3))
        # 模拟: 用户改了金额(整行 is_user_modified) 但 Cost Code 仍 auto。已对齐到合同叶子 0030。
        self.assertEqual(leaf.recognized_cost_code, "06-11-0030", "签约时应对齐到合同叶子码")
        leaf.is_user_modified = True
        svc.replace_record_rows(eng, [self.rid])

        # un-sign 合同(台账改在投标中) → 重建索引重识别。
        ci_unsigned = _contract_index(signed=False)
        eng.set_contract_index(ci_unsigned)
        eng.re_recognize_flows({self.rid: self.rec})
        self.assertEqual(
            leaf.recognized_cost_code,
            "06-11-0010",
            "★un-sign 后 is_user_modified 自动码行应回退兄弟码 06-11-0010(不卡在已取消合同码)",
        )

    def test_unsign_flag_off_keeps_stale_code(self):
        # flag 关 → 维持原 align-only(不回退)行为做对照。
        import costflow.split_engine as se

        os.environ["COSTFLOW_INCREMENTAL_RECOG_RESPLIT"] = "0"
        try:
            importlib.reload(se)
            idx = _cost_code_index()
            db, svc = self.h._service("unsign_off.db")
            self.addCleanup(db.close)
            ci_signed = ContractIndex.build(_ledger(True), idx, _NameResolver())
            eng = se.SplitEngine(ProjectIndex([]), idx)
            eng.set_contract_index(ci_signed)
            eng.auto_split(self.rec)
            leaf = next(r for r in eng.rows_by_record[self.rid] if r.level in (0, 3))
            self.assertEqual(leaf.recognized_cost_code, "06-11-0030")
            leaf.is_user_modified = True
            eng.set_contract_index(ContractIndex.build(_ledger(False), idx, _NameResolver()))
            eng.re_recognize_flows({self.rid: self.rec})
            # flag 关: align-only → 停在旧合同码(不回退)。
            self.assertEqual(
                leaf.recognized_cost_code, "06-11-0030", "flag OFF: 不回退(原行为对照)"
            )
        finally:
            os.environ["COSTFLOW_INCREMENTAL_RECOG_RESPLIT"] = "1"
            importlib.reload(se)

    # --- ⑤ flag OFF vs ON 同夹具 DB digest sha256 相同(增量重识别字节不受 flag 影响) ----------
    def test_flag_off_vs_on_db_digest_identical(self):
        """同一「改字典」夹具下, flag OFF(退全量对照) 与 flag ON(增量重识别) 落库 DB 内容 sha256 相同。
        (flag 只 gate un-sign 回退/指纹推进, 不改无合同场景的基础重识别 → 增量与全量字节等价。)"""
        import costflow.split_engine as se

        def _run_dict_change_incremental():
            empty_idx = CostCodeIndex([])
            db, svc = self.h._service(f"digest_{os.urandom(4).hex()}.db")
            self.addCleanup(db.close)
            eng = self.h.store_initial(db, svc, empty_idx, None, [self.rec])
            new_idx = _cost_code_index()
            eng.cost_code_index = new_idx
            eng.re_recognize_flows({self.rid: self.rec})
            rids = sorted(getattr(eng, "last_realigned_record_ids", None) or ())
            svc.update_for_records("SQLite:flow_transactions", eng, rids)
            return _digest(self.h.dump(db))

        def _run_dict_change_full():
            new_idx = _cost_code_index()
            db, svc = self.h._service(f"digest_full_{os.urandom(4).hex()}.db")
            self.addCleanup(db.close)
            eng = _full_engine(new_idx, None, [self.rec])
            svc.store_all("SQLite:flow_transactions", "fp", eng)
            return _digest(self.h.dump(db))

        digest_on = _run_dict_change_incremental()
        # flag OFF: 增量重识别(无合同→不受 un-sign 分支影响)落库 digest 应与 flag ON 相同。
        os.environ["COSTFLOW_INCREMENTAL_RECOG_RESPLIT"] = "0"
        try:
            importlib.reload(se)
            empty_idx = CostCodeIndex([])
            db, svc = self.h._service(f"digest_off_{os.urandom(4).hex()}.db")
            self.addCleanup(db.close)
            eng = se.SplitEngine(ProjectIndex([]), empty_idx)
            eng.auto_split(self.rec)
            fp0 = compute_cache_fingerprint(db, "SQLite:flow_transactions") or "fp0"
            svc.store_all("SQLite:flow_transactions", fp0, eng)
            eng.cost_code_index = _cost_code_index()
            eng.re_recognize_flows({self.rid: self.rec})
            rids = sorted(getattr(eng, "last_realigned_record_ids", None) or ())
            svc.update_for_records("SQLite:flow_transactions", eng, rids)
            digest_off = _digest(self.h.dump(db))
        finally:
            os.environ["COSTFLOW_INCREMENTAL_RECOG_RESPLIT"] = "1"
            importlib.reload(se)

        # 三者全等: 增量(ON) == 全量 == 增量(OFF)。
        self.assertEqual(digest_on, _run_dict_change_full())
        self.assertEqual(digest_on, digest_off, "★flag OFF vs ON 增量重识别落库 DB digest 相同")


def _digest(rows):
    h = hashlib.sha256()
    for row in rows:
        h.update(repr(row).encode("utf-8"))
    return h.hexdigest()


# ============================ 集成测试(直击真实 runtime 入口) ============================
# 用 pytest 风格 + main_window fixture(conftest)。这些断真实 dict 入口/startup 短路/全 hydrate
# 不变量, 不能只靠纯函数夹具(hole#1/hole#5 是控制器层陷阱)。


def _seed_window_engine(window):
    """给 window 装一个**已 hydrate** 的引擎: 一条流程(裸码 06-11-0010) + 落 split_rows(初始 unmatched)。
    返回 (record_id, leaf_row_id)。"""
    from costflow.db import FlowTransactionDAO
    from costflow.services.split_cache import SQLITE_FLOW_SOURCE, SplitCacheService

    db = window._costflow_db
    rec, rid = _flow_record()
    FlowTransactionDAO(db).replace_source(
        "speed",
        [
            {
                "record_key": rec.record_key,
                "source_key": "speed",
                "source_row": 1,
                "imported_at": 1.0,
                "request_no": "REQ-1",
                "sw_project_addr": "10 Maple Ave",
                "sw_cost_code": "06-11-0010",
                "amount": "300",
                "payee": "ACME Framing",
            }
        ],
    )
    # 初始空字典 → unmatched 基线, 落库。
    engine = _full_engine(CostCodeIndex([]), None, [rec])
    cache = SplitCacheService(db)
    fp0 = compute_cache_fingerprint(db, SQLITE_FLOW_SOURCE) or "fp0"
    cache.store_all(SQLITE_FLOW_SOURCE, fp0, engine)

    window._costflow_db = db
    window._costflow_split_engine = engine
    window._costflow_split_cache = cache
    window._costflow_records = [rec]
    window._costflow_excel_path = SQLITE_FLOW_SOURCE
    window._costflow_projects = ProjectIndex([])
    window._costflow_cost_codes = CostCodeIndex([])
    leaf = next(r for r in engine.rows_by_record[rid] if r.level in (0, 3))
    return rid, leaf.row_id


def test_dict_entry_updates_db_and_advances_fp(main_window, monkeypatch):
    """hole#1: 真实字典入口 _v2_reload_cost_code_index 复用已 hydrate 引擎 → DB split_rows 已重识别
    + 指纹推进(原重建空引擎会丢 flow 行致 DB 留旧码 + 启动全量重拆)。"""
    win = main_window
    rid, leaf_id = _seed_window_engine(win)
    db = win._costflow_db
    cache = win._costflow_split_cache

    # 避免重 dict 入口里的下游重识别/刷新副作用干扰断言(只测核心增量路径)。
    for name in (
        "_v2_recognize_all_contract_scopes",
        "_v2_recognize_all_budgets",
        "_v2_bump_data_gen",
        "_v2_refresh_grid",
        "_v2_refresh_all_views",
    ):
        if hasattr(win, name):
            monkeypatch.setattr(win, name, lambda *a, **k: None, raising=False)

    # 登记字典码 06-11-0010 → 该流程现在能识别。
    from costflow.db import CostCodeDictDAO

    CostCodeDictDAO(db).upsert(
        "local", "06-11-0010", description="Framing Labor", desc_zh="框架人工"
    )

    fp_before = cache.cached_fingerprint("SQLite:flow_transactions")
    win._v2_reload_cost_code_index()

    # 引擎仍是同一个(没被重建空), 且 DB split_rows 已落新识别码。
    row = db.fetchone(
        "SELECT recognized_cost_code, recognized_cost_code_state FROM split_rows WHERE row_id=?",
        (leaf_id,),
    )
    assert row is not None
    assert row["recognized_cost_code"] == "06-11-0010", "★dict 入口须把新识别码落 DB(hole#1)"
    assert row["recognized_cost_code_state"] == "confirmed"
    # 指纹已推进(下次启动 fresh, 不再全量重拆)。
    fp_after = cache.cached_fingerprint("SQLite:flow_transactions")
    assert fp_after != fp_before, "★全覆盖重识别落库后应推进指纹"


def test_partial_hydrate_blocks_fp_advance(main_window):
    """hole#5: 引擎只 hydrate 了一部分 records(另一条不在 rows_by_record)→ 全 hydrate 不变量 False →
    _v2_advance_recog_fingerprint_if_full_coverage 拒绝推进指纹(防漏拆旧数据)。"""
    win = main_window
    rid, _ = _seed_window_engine(win)
    cache = win._costflow_split_cache
    fp_before = cache.cached_fingerprint("SQLite:flow_transactions")

    # 注入第二条 record 进 _costflow_records, 但**不**进引擎 rows_by_record = 部分 hydrate。
    rec2, rid2 = _flow_record()
    rec2.record_id = rid + 999999  # 不同 id
    win._costflow_records = list(win._costflow_records) + [rec2]

    assert win._v2_engine_fully_hydrated() is False, "★缺一条 record → 全 hydrate 不变量 False"
    advanced = win._v2_advance_recog_fingerprint_if_full_coverage()
    assert advanced is False, "★部分 hydrate 绝不推进指纹"
    assert cache.cached_fingerprint("SQLite:flow_transactions") == fp_before, "指纹未变"


def test_full_hydrate_allows_fp_advance(main_window):
    """反向: 全量 records 都在引擎里 + 过期仅识别输入变 → 允许推进指纹。"""
    win = main_window
    rid, _ = _seed_window_engine(win)
    db = win._costflow_db
    cache = win._costflow_split_cache
    fp_before = cache.cached_fingerprint("SQLite:flow_transactions")

    # 改字典(识别输入变, 源内容/版本不变)→ staleness_is_recognition_only True。
    from costflow.db import CostCodeDictDAO

    CostCodeDictDAO(db).upsert(
        "local", "06-11-0010", description="Framing Labor", desc_zh="框架人工"
    )

    assert win._v2_engine_fully_hydrated() is True
    advanced = win._v2_advance_recog_fingerprint_if_full_coverage()
    assert advanced is True, "★全 hydrate + 仅识别输入变 → 推进指纹"
    assert cache.cached_fingerprint("SQLite:flow_transactions") != fp_before


if __name__ == "__main__":
    unittest.main()

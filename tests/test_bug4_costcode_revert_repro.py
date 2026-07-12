"""Bug#4 复现(owner 2026-06-27 报障): 拆分行「识别 Cost Code」手改后"过一会自己还原"。

owner 澄清(决定性): **单人改本项目**(非多机冲突)、下拉选与粘贴都还原、改后单元格**无紫色**(4e)。
→ 排除多机 LWW, 指向"存盘后被本地某条路径重新应用旧值"。本复现把 LOCAL 嫌疑路径逐条隔离锁死:
  ① 编辑→replace_record_rows 持久化往返: DB 是否留住 state='user'+新码。
  ② 后台重拆模拟: 新引擎从 DB ``try_hydrate`` 后, 用户码是否还在(还是丢回旧码=还原)。
  ③ ``re_recognize_flows`` 就地重识别: 是否尊重 state='user' 冻结(不覆盖)。
全 PASS → 本地干净, 还原来自 sync 路径(另写 sync 复现); 任一 FAIL → 抓到本地真凶。
"""

from __future__ import annotations

import os
import tempfile
import unittest

from costflow.cost_code import CostCodeIndex
from costflow.db import Database, SettingsDAO
from costflow.project_map import ProjectIndex
from costflow.services import business_api_read_models as read_models
from costflow.services.split_cache import SplitCacheService
from costflow.split_engine import SplitEngine, SplitRow

AUTO_CODE = "03-30-0000"
USER_CODE = "03-32-0000"


class Bug4CostCodeRevertRepro(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(os.path.join(self.tmp.name, "cache.db"))
        SettingsDAO(self.db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "0")
        self.addCleanup(self.db.close)
        self.svc = SplitCacheService(self.db)

    def _auto_engine(self):
        """一个取数叶子(L0)自动行: 确定性 row_id, 识别码=auto AUTO_CODE, 非手改。"""
        eng = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        row = SplitRow(
            "rec5-L1", 5, None, 0, 0, project_name="P", cost_code=AUTO_CODE, split_amount=100.0
        )
        row.recognized_cost_code = AUTO_CODE
        row.recognized_cost_code_state = "confirmed"  # auto-识别态
        row.is_user_modified = False
        eng.rows_by_record[5] = [row]
        eng.all_rows = {row.row_id: row}
        return eng

    def _db_row(self, row_id):
        return self.db.fetchone(
            "SELECT recognized_cost_code, recognized_cost_code_state, is_user_modified "
            "FROM split_rows WHERE row_id=?",
            (row_id,),
        )

    def _edit_costcode(self, eng):
        changed = eng.set_recognized_cost_code("rec5-L1", USER_CODE)
        self.assertIsNotNone(changed, "set_recognized_cost_code 应命中取数叶子行")
        self.assertEqual(eng.all_rows["rec5-L1"].recognized_cost_code, USER_CODE)
        self.assertEqual(eng.all_rows["rec5-L1"].recognized_cost_code_state, "user")
        self.assertTrue(eng.all_rows["rec5-L1"].is_user_modified)

    # ① 持久化往返 ----------------------------------------------------------------
    def test_costcode_edit_survives_persist_roundtrip(self):
        eng = self._auto_engine()
        self.svc.replace_record_rows(eng, [5])  # 初次落库(auto)
        self._edit_costcode(eng)
        self.svc.replace_record_rows(eng, [5])  # 落库手改
        r = self._db_row("rec5-L1")
        self.assertIsNotNone(r, "★手改行应在库(replace_record_rows 后)")
        self.assertEqual(r["recognized_cost_code"], USER_CODE, "★DB 应存用户码")
        self.assertEqual(r["recognized_cost_code_state"], "user", "★DB 应存 state='user'")
        self.assertEqual(r["is_user_modified"], 1)

    # ② 后台重拆: 从 DB 重新水合 --------------------------------------------------
    def test_costcode_edit_survives_rehydrate(self):
        eng = self._auto_engine()
        self.svc.replace_record_rows(eng, [5])
        self._edit_costcode(eng)
        self.svc.replace_record_rows(eng, [5])
        fresh = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        self.svc.try_hydrate(fresh)
        row = fresh.all_rows.get("rec5-L1")
        self.assertIsNotNone(row, "★hydrate 应恢复用户行")
        self.assertEqual(row.recognized_cost_code, USER_CODE, "★还原 bug: hydrate 后成本码丢回旧值")
        self.assertEqual(row.recognized_cost_code_state, "user")

    # ③ 就地重识别冻结 ------------------------------------------------------------
    def test_costcode_edit_survives_re_recognize(self):
        eng = self._auto_engine()
        self._edit_costcode(eng)
        eng.re_recognize_flows()
        self.assertEqual(
            eng.all_rows["rec5-L1"].recognized_cost_code,
            USER_CODE,
            "★re_recognize_flows 不应覆盖 state='user' 行",
        )

    # ④ 后台重拆真实顺序: auto_split 先放同 row_id 的 auto 行, 再 hydrate(碰撞) -----
    def test_costcode_edit_survives_autosplit_then_hydrate(self):
        """生产后台重拆顺序 = 新引擎先 auto_split(出同确定性 row_id 的 auto 行) → 再 try_hydrate
        从 DB 恢复用户行。若 hydrate 不盖过已存在的 auto 行 → 用户码丢回旧码 = 还原。"""
        eng = self._auto_engine()
        self.svc.replace_record_rows(eng, [5])
        self._edit_costcode(eng)
        self.svc.replace_record_rows(eng, [5])  # DB: rec5-L1 = USER_CODE, state='user'
        # 后台重拆: 新引擎 auto_split 先放一个同 row_id 的 auto 行(AUTO_CODE), 再 hydrate。
        fresh = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        auto = SplitRow(
            "rec5-L1", 5, None, 0, 0, project_name="P", cost_code=AUTO_CODE, split_amount=100.0
        )
        auto.recognized_cost_code = AUTO_CODE
        auto.recognized_cost_code_state = "confirmed"
        auto.is_user_modified = False
        fresh.rows_by_record[5] = [auto]
        fresh.all_rows = {auto.row_id: auto}
        self.svc.try_hydrate(fresh)  # 应让 DB 的用户行盖过引擎里的 auto 行
        row = fresh.all_rows.get("rec5-L1")
        self.assertIsNotNone(row)
        self.assertEqual(
            row.recognized_cost_code,
            USER_CODE,
            "★还原 bug: auto_split 先放 auto 行后 hydrate 没盖回用户码",
        )
        self.assertEqual(row.recognized_cost_code_state, "user")

    # ⑤ _recognize_cost_code_row 入口兜底: 冻结 state='user'(全软件 defense-in-depth) --------
    def test_recognize_cost_code_row_freezes_user_state(self):
        eng = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        row = SplitRow(
            "rec9-L1", 9, None, 0, 0, project_name="P", cost_code=AUTO_CODE, split_amount=100.0
        )
        row.recognized_cost_code = USER_CODE
        row.recognized_cost_code_state = "user"
        eng.rows_by_record[9] = [row]
        eng.all_rows = {row.row_id: row}
        eng._recognize_cost_code_row(row, None)
        self.assertEqual(row.recognized_cost_code, USER_CODE, "★直接调用不应覆盖 state='user' 的码")
        self.assertEqual(row.recognized_cost_code_state, "user")

    def test_recognize_cost_code_row_runs_for_non_user(self):
        # 反向守卫: 非 user 行照常重识别(入口闸不误伤)。
        eng = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        row = SplitRow(
            "rec9-L1", 9, None, 0, 0, project_name="P", cost_code=AUTO_CODE, split_amount=100.0
        )
        row.recognized_cost_code = "OLDVALUE"
        row.recognized_cost_code_state = "confirmed"
        eng.rows_by_record[9] = [row]
        eng.all_rows = {row.row_id: row}
        eng._recognize_cost_code_row(row, None)
        self.assertNotEqual(row.recognized_cost_code, "OLDVALUE", "★非 user 行应照常重识别")
        self.assertNotEqual(row.recognized_cost_code_state, "user")


if __name__ == "__main__":
    unittest.main()

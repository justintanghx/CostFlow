"""大改造III A2 (第10项): 流程状态变化后, 重新导入/刷新动态成本应自动重算。

场景: 一条流程上次「审批中(Under Review)」被计入动态成本, 几天后被打回/撤回(Recalled),
owner 重新导入最新数据。重导走 FlowTransactionDAO.replace_source(DELETE+INSERT, 刷新 imported_at),
成本汇总指纹随 MAX(imported_at) 变化而失效重建, 该流程按最新状态(Recalled)被排除出动态成本。

同时验证: 即使该流程的拆分行被用户改过(is_user_modified=1, 安全阀保护拆分内容),
「是否计入动态」仍按流程最新状态实时判定(用户未对该行设置 include_in_dynamic 覆盖时), 故 Recalled 仍被排除。
"""

import os
import tempfile
import unittest

from costflow.db import Database, FlowTransactionDAO, SettingsDAO
from costflow.schema import record_id_for_key
from costflow.services import business_api_read_models as read_models
from costflow.services.project_views import CostSummaryPresenter
from costflow.services.split_cache import invalidate_source_split_cache


class StatusRecomputeTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = Database(self.db_path)
        SettingsDAO(self.db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "0")
        self.addCleanup(self._cleanup)
        self.db.execute(
            """
            INSERT INTO cloud_project_master(
                org_id, project_id, project_name, created_at, updated_at
            ) VALUES('local', 'P1', 'Project One', '1', '1')
            """
        )
        self.db.execute(
            """
            INSERT INTO cloud_project_profile(
                org_id, project_id, show_in_cost_summary, created_at, updated_at
            ) VALUES('local', 'P1', '是', '1', '1')
            """
        )

    def _cleanup(self):
        try:
            self.db.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + suffix)
                except FileNotFoundError:
                    pass

    def _import_flow(self, *, status: str, imported_at: int):
        """模拟一次(重)导入, 与 source_ingestion.ingest_source_artifact 同口径:
        整源 DELETE+INSERT(刷新 imported_at) → invalidate_source_split_cache(清缓存指纹)。
        """
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "F1",
                    "source_key": "speed_lark",
                    "source_row": 1,
                    "sw_project_addr": "P1",
                    "amount": "100",
                    "recognized_project_id": "P1",
                    "recognized_project_name": "Project One",
                    "recognized_project_state": "confirmed",
                    "recognized_project_method": "exact_id",
                    "recognized_project_score": 1,
                    "imported_at": imported_at,
                    "updated_at": imported_at,
                }
            ],
        )
        # flow_type/status 决定是否计入动态(replace_source 后显式设定, 与既有测试同口径)。
        self.db.execute(
            "UPDATE flow_transactions SET flow_type='Speed Lark', status=? WHERE record_key='F1'",
            (status,),
        )
        # ★关键: 真实重导后 ingest 会清缓存指纹, 否则成本汇总指纹被 per-db memo 缓存,
        # 状态变化看不到(本测试正是为锁定这条不变量)。
        invalidate_source_split_cache(self.db)

    def _seed_leaf(self, *, user_modified: int = 0):
        self.db.execute(
            """
            INSERT INTO split_rows(
                row_id, record_id, record_key, parent_row_id, level, sort_order,
                project_name, split_amount, is_user_modified, updated_at
            ) VALUES('F1-L1', ?, 'F1', NULL, 0, 0, 'P1', 100, ?, 1)
            """,
            (record_id_for_key("F1"), user_modified),
        )

    def _paid(self, project_id="P1") -> float:
        view = CostSummaryPresenter(self.db).build_view()
        for row in view.confirmed_rows:
            if row.values["summary_project_id"] == project_id:
                return row.values["summary_paid_amount"]
        return 0.0

    def test_recalled_flow_drops_out_of_dynamic_on_reimport(self):
        # 1) 首次导入: 审批中 → 计入动态 → 已付款=100。
        self._import_flow(status="Under Review", imported_at=1)
        self._seed_leaf()
        self.assertEqual(self._paid(), 100)

        # 2) 几天后被撤回, owner 重新导入(imported_at 刷新为 2 → 指纹变 → 缓存失效重建)。
        self._import_flow(status="Recalled", imported_at=2)
        self.assertEqual(self._paid(), 0)

        # 3) 又被重新批准, 再次重导 → 重新计入。
        self._import_flow(status="Approved", imported_at=3)
        self.assertEqual(self._paid(), 100)

    def test_user_modified_split_still_follows_status(self):
        # 拆分行被用户改过(安全阀保护拆分内容), 但未对该行设「是否计入动态」覆盖 →
        # 计入动态仍随流程状态: 撤回后应排除。
        self._import_flow(status="Under Review", imported_at=1)
        self._seed_leaf(user_modified=1)
        self.assertEqual(self._paid(), 100)

        self._import_flow(status="Recalled", imported_at=2)
        self.assertEqual(self._paid(), 0)


if __name__ == "__main__":
    unittest.main()

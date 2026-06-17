"""同步硬化 Phase B·存量去重迁移 (2026-06-18): 把历史随机 uuid 主键的主数据收敛到确定性内容标识。

根因(见 [test_stable_ids]): 合同/明细/工人/无流程成本 历史行主键是导入时随机 uuid → 同一逻辑记录
在多台机各得不同 id → 同步互相当成新行 → 跨机重复(owner 实测合同台账翻倍)。Phase A 让**新**写入用
确定性 id; 本迁移把**存量**也归一。本测在内存/临时库里造出「旧式重复」(显式不同 uuid、同业务内容)再跑
``_dedup_stable_ids_once(force=True)``, 固化契约:
  ①真重复合并到一行(id==确定性 target, 余打软删墓碑); ②单行也归一到 target(跨机日后收敛);
  ③明细外键重指到幸存合同、无孤儿、明细级重复一并收敛; ④金额不同=不同合同, **绝不误并**(保守);
  ⑤字段级 survivorship: 幸存某列空则用副本非空值补全(不丢 signed_date/remark); ⑥幂等(再跑无操作);
  ⑦守卫: 构造后再调(无 force)即跳过; ⑧幸存 upsert + 旧 id 墓碑都入 sync_queue 待推; ⑨工人/无流程同理;
  ⑩有活儿才在线 backup() 留 .bak, 空库不留。
"""

from __future__ import annotations

import os
import tempfile
import unittest
import uuid

from costflow.db import ContractLedgerDAO, Database, OffProcessCostDAO, WorkerRosterDAO
from costflow.schema import contract_stable_id, off_process_stable_id, worker_stable_id

ORG = "local"


class DedupMigrationTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        # 构造时去重在空库上空转并置守卫; 测试随后造旧式重复 + force 重跑。
        self.db = Database(self.db_path)
        self.contracts = ContractLedgerDAO(self.db)
        self.workers = WorkerRosterDAO(self.db)
        self.off = OffProcessCostDAO(self.db)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.db.close()
        finally:
            for path in [self.db_path + s for s in ("", "-wal", "-shm")]:
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
            # 清掉测试可能产生的 .bak_before_dedup_* 备份件
            import glob

            for bak in glob.glob(self.db_path + ".bak_before_dedup_*"):
                try:
                    os.remove(bak)
                except FileNotFoundError:
                    pass

    # ---- 帮手: 直接以显式(随机)id 造「旧式」行, 模拟 Phase A 之前的随机主键 ----
    def _add_contract(self, *, name, vendor, amount, project="S1", cid=None, **kw):
        cid = cid or uuid.uuid4().hex
        return self.contracts.upsert_contract(
            ORG,
            cid,
            contract_name=name,
            vendor_name=vendor,
            contract_amount=amount,
            project_id=project,
            **kw,
        )

    def _active_ids(self, table):
        return [
            r["id"]
            for r in self.db.fetchall(
                f"SELECT id FROM {table} WHERE COALESCE(is_deleted,0)=0"  # noqa: S608 — 固定表名
            )
        ]

    def _queue_for(self, etype):
        return self.db.fetchall(
            "SELECT * FROM sync_queue WHERE entity_type=? AND status='pending'", (etype,)
        )

    # ---- ① 真重复合并到一行(id==target), 余打墓碑 ----
    def test_true_duplicate_contracts_merge_to_target(self):
        for _ in range(3):
            cid = self._add_contract(name="Framing", vendor="Acme", amount=77000)
            self.contracts.upsert_line(
                ORG, cid, scope_cost_code="06-11", split_amount=77000, project_id="S1"
            )
        stats = self.db._dedup_stable_ids_once(force=True)
        target = contract_stable_id("S1", "Framing", "Acme", 77000)
        active = self._active_ids("cloud_contract_ledger")
        self.assertEqual(active, [target])  # 仅一行幸存, 且 id == 确定性 target
        # 3 旧行(随机 id) 全成墓碑, 幸存写到 target → 3 墓碑 + 1 幸存
        self.assertEqual(stats["cloud_contract_ledger.tombstoned"], 3)
        self.assertEqual(stats["cloud_contract_ledger.survivors_written"], 1)
        self.assertEqual(stats["cloud_contract_ledger.active_after"], 1)

    # ---- ② 单行也归一到 target(无重复也改 id, 跨机日后才能收敛) ----
    def test_singleton_normalized_to_deterministic_id(self):
        random_id = uuid.uuid4().hex
        self._add_contract(name="Roofing", vendor="Keith", amount=4800, cid=random_id)
        self.db._dedup_stable_ids_once(force=True)
        target = contract_stable_id("S1", "Roofing", "Keith", 4800)
        self.assertNotEqual(random_id, target)
        self.assertEqual(self._active_ids("cloud_contract_ledger"), [target])
        # 旧随机 id 成墓碑(供云端按键删除旧重复)
        tomb = self.db.fetchall(
            "SELECT id FROM cloud_contract_ledger WHERE is_deleted=1 AND id=?", (random_id,)
        )
        self.assertEqual(len(tomb), 1)

    # ---- ③ 明细外键重指到幸存合同, 无孤儿, 明细级重复一并收敛 ----
    def test_lines_repointed_no_orphans_and_line_dups_merged(self):
        ids = []
        for _ in range(2):
            cid = self._add_contract(name="Drywall", vendor="Pena", amount=55325)
            # 两份重复合同各挂一条「同 cost code + 同额」明细 → 重指后应收敛成一条
            self.contracts.upsert_line(
                ORG,
                cid,
                line_id=uuid.uuid4().hex,
                scope_cost_code="09-29",
                split_amount=55325,
                project_id="S1",
            )
            ids.append(cid)
        self.db._dedup_stable_ids_once(force=True)
        survivor = contract_stable_id("S1", "Drywall", "Pena", 55325)
        # 活明细都指向活合同(无孤儿)
        orphans = self.db.fetchall(
            "SELECT 1 FROM cloud_contract_ledger_lines l WHERE COALESCE(l.is_deleted,0)=0 "
            "AND NOT EXISTS (SELECT 1 FROM cloud_contract_ledger h WHERE h.id=l.contract_id "
            "AND COALESCE(h.is_deleted,0)=0)"
        )
        self.assertEqual(orphans, [])
        active_lines = self.db.fetchall(
            "SELECT contract_id FROM cloud_contract_ledger_lines WHERE COALESCE(is_deleted,0)=0"
        )
        self.assertEqual(len(active_lines), 1)  # 两条重复明细收敛成一条
        self.assertEqual(active_lines[0]["contract_id"], survivor)

    # ---- ④ 金额不同 = 不同合同, 绝不误并(保守匹配) ----
    def test_distinct_amount_contracts_not_merged(self):
        self._add_contract(name="Framing", vendor="Acme", amount=77000)
        self._add_contract(name="Framing", vendor="Acme", amount=88000)
        self.db._dedup_stable_ids_once(force=True)
        active = self._active_ids("cloud_contract_ledger")
        self.assertEqual(len(active), 2)  # 同项目/名/供应商但金额不同 → 两份独立合同保留

    # ---- ⑤ 字段级 survivorship: 幸存空列用副本非空值补全(不丢 signed_date/remark) ----
    def test_field_level_survivorship_coalesces_metadata(self):
        # 富行(有 signed_date+remark) 先建; 空行后建(updated_at 更晚 → 纯 LWW 会挑空行)。
        self._add_contract(
            name="Plastering",
            vendor="WMO",
            amount=484678,
            signed_date="2025-11-20",
            remark="12/05 - Received Bid",
        )
        self._add_contract(
            name="Plastering", vendor="WMO", amount=484678, signed_date="", remark=""
        )
        self.db._dedup_stable_ids_once(force=True)
        target = contract_stable_id("S1", "Plastering", "WMO", 484678)
        row = self.db.fetchone("SELECT * FROM cloud_contract_ledger WHERE id=?", (target,))
        self.assertEqual(row["signed_date"], "2025-11-20")  # 富信息被补全保留
        self.assertEqual(row["remark"], "12/05 - Received Bid")

    # ---- ⑥ 幂等: 再跑无操作 ----
    def test_idempotent_second_run_is_noop(self):
        for _ in range(2):
            self._add_contract(name="Framing", vendor="Acme", amount=77000)
        self.db._dedup_stable_ids_once(force=True)
        before = sorted(self._active_ids("cloud_contract_ledger"))
        stats2 = self.db._dedup_stable_ids_once(force=True)
        self.assertEqual(stats2.get("reason"), "nothing-to-do")
        self.assertEqual(sorted(self._active_ids("cloud_contract_ledger")), before)

    # ---- ⑦ 守卫: 构造后(空库已置位)再调无 force 即跳过 ----
    def test_guard_runs_once(self):
        res = self.db._dedup_stable_ids_once()  # 无 force, 守卫已在构造时置位
        self.assertEqual(res["status"], "skipped")

    # ---- ⑧ 幸存 upsert + 旧 id 墓碑 都入 sync_queue 待推 ----
    def test_enqueues_survivor_and_tombstones(self):
        for _ in range(2):
            self._add_contract(name="Framing", vendor="Acme", amount=77000)
        self.db._dedup_stable_ids_once(force=True)
        q = self._queue_for("contract_ledger")
        actions = sorted(r["action"] for r in q)
        self.assertIn("upsert", actions)  # 幸存
        self.assertIn("delete", actions)  # 旧 id 墓碑
        self.assertEqual(len(q), 3)  # 1 幸存 upsert + 2 墓碑(2 旧随机 id)

    # ---- ⑨ 工人 / 无流程成本 同理收敛 ----
    def test_worker_and_off_process_dedup(self):
        for _ in range(2):
            self.workers.upsert(ORG, uuid.uuid4().hex, worker_name="张三", labor_trade="Framing")
        for _ in range(2):
            self.off.upsert(
                ORG,
                uuid.uuid4().hex,
                project_id="S1",
                cost_code="01-00",
                amount="240",
                pay_date="20260601",
                payee="Acme",
            )
        self.db._dedup_stable_ids_once(force=True)
        self.assertEqual(
            self._active_ids("cloud_worker_master"), [worker_stable_id("张三", "Framing")]
        )
        self.assertEqual(
            self._active_ids("cloud_off_process_cost"),
            [off_process_stable_id("S1", "01-00", "240", "20260601", "Acme")],
        )

    # ---- ⑩ 有活儿才在线备份留 .bak; 空库无活儿不留 ----
    def test_backup_created_only_when_work_pending(self):
        import glob

        # 空库 force: 无活儿 → 不备份
        res = self.db._dedup_stable_ids_once(force=True)
        self.assertEqual(res.get("reason"), "nothing-to-do")
        self.assertEqual(glob.glob(self.db_path + ".bak_before_dedup_*"), [])
        # 造重复后 force: 有活儿 → 备份一份
        for _ in range(2):
            self._add_contract(name="Framing", vendor="Acme", amount=77000)
        res2 = self.db._dedup_stable_ids_once(force=True)
        self.assertTrue(res2.get("backup"))
        self.assertEqual(len(glob.glob(self.db_path + ".bak_before_dedup_*")), 1)


if __name__ == "__main__":
    unittest.main()

"""卡顿根治 P2/P1 验证(无 Qt):

* P2 写库分批: 后台线程批量写 split 行时, 主线程查库的**最大阻塞时间**必须远小于整个写入
  时长(原先 ~35k 行一个事务持锁数十秒, 主线程一切查库排队 → owner 的 101 秒卡顿)。
* P1 SWR 配套: ``user_modified_record_ids`` 冻结集 + ``finalize_incremental`` 孤儿行清理 +
  分批 ``store_all``/``update_for_records`` 与原单事务语义一致(行数/内容不变)。
"""

import os
import sqlite3
import tempfile
import threading
import time
import unittest

from costflow.cost_code import CostCodeIndex
from costflow.db import Database, SettingsDAO
from costflow.project_map import ProjectIndex
from costflow.services import business_api_read_models as read_models
from costflow.services.split_cache import SplitCacheService
from costflow.split_engine import SplitEngine, SplitRow


def _bulk_engine(n_records: int, rows_per_record: int = 2) -> SplitEngine:
    engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
    for rid in range(1, n_records + 1):
        rows = [
            SplitRow(
                f"{rid}-L0-{i}",
                rid,
                None,
                0,
                i,
                project_name=f"P{rid % 7}",
                cost_code="04-02-0010",
                split_amount=float(rid),
            )
            for i in range(rows_per_record)
        ]
        engine.rows_by_record[rid] = rows
        for row in rows:
            engine.all_rows[row.row_id] = row
    return engine


class DbConcurrencyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(os.path.join(self.tmp.name, "cache.db"))
        SettingsDAO(self.db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "0")
        self.addCleanup(self.db.close)
        self.service = SplitCacheService(self.db)
        self.excel_path = os.path.join(self.tmp.name, "wb.xlsx")
        with open(self.excel_path, "wb") as fh:
            fh.write(b"v1")

    def test_main_thread_reads_not_starved_by_batched_writer(self):
        """后台线程分批写 4000 记录(8000 行)期间, 主线程 fetchone 最大单次阻塞 < 2 秒。

        (原单事务写法会把全部写入装进一个事务, 主线程单次阻塞≈整个写入时长 >>2s。)"""
        engine = _bulk_engine(4000)
        done = threading.Event()
        errors = []

        def writer():
            try:
                self.service.store_all(self.excel_path, "fp-batch", engine)
            except Exception as e:  # noqa: BLE001
                errors.append(e)
            finally:
                done.set()

        t = threading.Thread(target=writer, daemon=True)
        max_block = 0.0
        t.start()
        while not done.is_set():
            t0 = time.perf_counter()
            self.db.fetchone("SELECT COUNT(*) FROM split_rows")
            max_block = max(max_block, time.perf_counter() - t0)
        t.join(timeout=30)
        self.assertFalse(errors, f"writer failed: {errors}")
        # 单次读阻塞必须远小于写入总时长; 2s 为 CI 慢机余量(本机实测 ~毫秒级)。
        self.assertLess(max_block, 2.0, f"main-thread read blocked {max_block:.2f}s")
        # 语义不变: 全部行都写进去了。
        n = self.db.fetchone("SELECT COUNT(*) FROM split_rows")[0]
        self.assertEqual(n, 8000)

    def test_batched_store_all_same_semantics(self):
        # >1 批(500/批 → 3 批)后行数与内容仍正确; meta 指纹落盘。
        engine = _bulk_engine(1201, rows_per_record=1)
        written = self.service.store_all(self.excel_path, "fp-sem", engine)
        self.assertEqual(written, 1201)
        self.assertEqual(self.service.persisted_row_count(), 1201)
        status = self.service.status(self.excel_path)
        self.assertTrue(status.fingerprint)  # meta 已写

    def test_batched_update_for_records_same_semantics(self):
        engine = _bulk_engine(1100, rows_per_record=1)
        self.service.store_all(self.excel_path, "fp0", engine)
        # 改一半记录的金额后增量回写(>1 批)。
        for rid in range(1, 601):
            engine.rows_by_record[rid][0].split_amount = 999.0
        written = self.service.update_for_records(self.excel_path, engine, list(range(1, 601)))
        self.assertEqual(written, 600)
        row = self.db.fetchone("SELECT split_amount FROM split_rows WHERE record_id=5")
        self.assertEqual(float(row["split_amount"]), 999.0)

    def test_user_modified_record_ids(self):
        engine = _bulk_engine(3, rows_per_record=1)
        engine.rows_by_record[2][0].is_user_modified = True
        self.service.store_all(self.excel_path, "fp-u", engine)
        self.assertEqual(self.service.user_modified_record_ids(), {2})

    def test_finalize_incremental_prunes_orphans(self):
        """P1: 重拆完成收尾清掉「源头已不存在」的孤儿自动行(record_key 非空且不在
        flow_transactions); 用户手改行保留。"""
        from costflow.db import FlowTransactionDAO

        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "alive-1",
                    "source_key": "speed_lark",
                    "source_row": 1,
                    "imported_at": 1.0,
                    "amount": 10,
                }
            ],
        )
        engine = _bulk_engine(2, rows_per_record=1)
        self.service.store_all(self.excel_path, "fp-o", engine)
        # 手工把两行的 record_key 改成 孤儿/存活 两种。
        self.db.execute("UPDATE split_rows SET record_key='gone-1' WHERE record_id=1")
        self.db.execute("UPDATE split_rows SET record_key='alive-1' WHERE record_id=2")
        # 再造一行「孤儿但用户手改」的行 → 必须保留。
        eng2 = _bulk_engine(3, rows_per_record=1)
        eng2.rows_by_record[3][0].is_user_modified = True
        self.service.update_for_records(self.excel_path, eng2, [3])
        self.db.execute("UPDATE split_rows SET record_key='gone-2' WHERE record_id=3")

        self.service.finalize_incremental(self.excel_path, "fp-o2", engine)
        keys = {
            str(r["record_key"]): int(r["is_user_modified"] or 0)
            for r in self.db.fetchall("SELECT record_key, is_user_modified FROM split_rows")
        }
        self.assertNotIn("gone-1", keys)  # 孤儿自动行被清
        self.assertIn("alive-1", keys)  # 源头存活的保留
        self.assertIn("gone-2", keys)  # 孤儿但用户手改 → 保留
        self.assertEqual(keys["gone-2"], 1)
        status = self.service.status(self.excel_path)
        self.assertTrue(status.fingerprint)

    def test_close_closes_all_thread_ro_connections(self):
        """close() 必须关闭**所有线程**懒建的只读连接(不只调用线程那条)。

        后台线程(如 store_all 的 writer)事务外读时会为自己懒建一条 per-thread 只读连接;
        若 close() 不一并关闭, Windows 下它持有库文件句柄 → 临时库删不掉(WinError 32)。
        本守卫平台无关(Linux/CI 也跑): 关闭后登记表清空、那条后台连接确实不可再用。"""
        captured = []
        done = threading.Event()

        def reader():
            # 事务外读 → 触发为本(后台)线程懒建一条只读连接。
            self.db.fetchone("SELECT COUNT(*) FROM split_rows")
            captured.append(self.db._ro_local.conn)  # 本线程自己的 RO 连接
            done.set()

        t = threading.Thread(target=reader)
        t.start()
        t.join(timeout=10)
        self.assertTrue(done.is_set())
        bg_conn = captured[0]
        self.assertIsNotNone(bg_conn, "后台线程应已懒建只读连接")
        self.assertIn(bg_conn, self.db._ro_conns)  # 已登记

        self.db.close()
        self.assertEqual(self.db._ro_conns, [])  # 登记表已清空
        # 后台线程那条连接确实被关闭(再用应抛 ProgrammingError: closed database)。
        with self.assertRaises(sqlite3.ProgrammingError):
            bg_conn.execute("SELECT 1")


if __name__ == "__main__":
    unittest.main()

import os
import tempfile
import unittest

from costflow.cost_code import CostCodeIndex
from costflow.db import Database, FlowTransactionDAO, SettingsDAO, SplitRowDAO
from costflow.project_map import ProjectIndex
from costflow.schema import Record, record_id_for_key
from costflow.services import business_api_read_models as read_models
from costflow.services.split_cache import (
    SQLITE_FLOW_SOURCE,
    SplitCacheService,
    build_legacy_seq_to_source_row,
    compute_cache_fingerprint,
    compute_fingerprint,
    compute_source_revision,
)
from costflow.split_engine import SplitEngine, SplitRow


class SplitCacheServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Database(os.path.join(self.tmp.name, "cache.db"))
        SettingsDAO(self.db).set(read_models.SETTING_BUSINESS_API_READ_MODELS, "0")
        self.addCleanup(self.db.close)
        self.service = SplitCacheService(self.db)
        self.excel_path = os.path.join(self.tmp.name, "workbook.xlsx")
        with open(self.excel_path, "wb") as fh:
            fh.write(b"workbook-v1")

    def _engine_with_rows(self):
        engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        rows = [
            SplitRow(
                "1-L2-1",
                1,
                "1-L1",
                2,
                2,
                project_name="Project B",
                cost_code="04-02-0020",
                split_amount=200.0,
            ),
            SplitRow(
                "1-L1",
                1,
                None,
                1,
                0,
                project_name="Project A",
                cost_code="04-02-0010",
                split_amount=300.0,
            ),
            SplitRow(
                "1-L2-0",
                1,
                "1-L1",
                2,
                1,
                project_name="Project A",
                cost_code="04-02-0010",
                split_amount=100.0,
                warning_flags=["check"],
            ),
        ]
        engine.rows_by_record[1] = rows
        engine.all_rows = {row.row_id: row for row in rows}
        return engine

    def test_replace_record_rows_deletes_existing_user_rows(self):
        # C6: 全量替换删该 record 的全部行(含用户行)，避免撤销/返回初始后旧用户行残留。
        engine = self._engine_with_rows()
        engine.all_rows["1-L2-0"].is_user_modified = True  # 一条用户行
        self.service.replace_record_rows(engine, [1])
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM split_rows WHERE record_id=1").fetchone()[0],
            3,
        )
        # 收缩为单行(模拟合并回无需拆分行) → 旧的用户行也应被删掉，不残留
        only_l1 = engine.all_rows["1-L1"]
        engine.rows_by_record[1] = [only_l1]
        engine.all_rows = {"1-L1": only_l1}
        self.service.replace_record_rows(engine, [1])
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM split_rows WHERE record_id=1").fetchone()[0],
            1,
        )

    def test_compute_fingerprint_is_stable_and_missing_file_is_empty(self):
        first = compute_fingerprint(self.excel_path)
        second = compute_fingerprint(self.excel_path)

        self.assertEqual(first, second)
        self.assertTrue(first)
        self.assertEqual(compute_fingerprint(os.path.join(self.tmp.name, "missing.xlsx")), "")

    def test_status_tracks_fresh_and_stale_workbook_fingerprint(self):
        fingerprint = compute_fingerprint(self.excel_path)
        engine = self._engine_with_rows()

        self.assertFalse(self.service.status(self.excel_path).fresh)
        self.service.store_all(self.excel_path, fingerprint, engine)
        self.assertTrue(self.service.status(self.excel_path).fresh)

        with open(self.excel_path, "ab") as fh:
            fh.write(b"-changed")
        self.assertFalse(self.service.status(self.excel_path).fresh)

    def test_store_load_and_hydrate_round_trip_preserves_ordered_rows(self):
        fingerprint = compute_fingerprint(self.excel_path)
        engine = self._engine_with_rows()

        written = self.service.store_all(self.excel_path, fingerprint, engine)
        rows = self.service.load_all()
        restored = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        restored.hydrate_from_db_rows(rows)

        self.assertEqual(written, 3)
        self.assertEqual(
            [row.row_id for row in restored.rows_by_record[1]], ["1-L1", "1-L2-0", "1-L2-1"]
        )
        self.assertEqual(restored.all_rows["1-L2-0"].warning_flags, ["check"])
        self.assertEqual(restored.all_rows["1-L2-1"].split_amount, 200.0)

    def test_finalize_recognition_realign_advances_fp_without_touching_rows(self):
        # P3(增补16·P3-2): 增量重识别收口只把 meta 指纹推进到新值(下次启动判 fresh 不再全量重拆),
        # 且**绝不删/改任何 split_rows**(契约: 不写不删行)。
        engine = self._engine_with_rows()
        self.service.store_all(self.excel_path, "fp-old", engine)
        self.assertEqual(self.service.persisted_row_count(), 3)
        self.assertEqual(self.service.cached_fingerprint(self.excel_path), "fp-old")

        self.service.finalize_recognition_realign(self.excel_path, "fp-new-dict", engine)
        self.assertEqual(self.service.cached_fingerprint(self.excel_path), "fp-new-dict")
        self.assertEqual(
            self.service.persisted_row_count(),
            3,
            "★finalize_recognition_realign 不得动任何 split_rows",
        )

    def test_sqlite_source_revision_stable_and_changes_on_import(self):
        first = compute_source_revision(self.db, SQLITE_FLOW_SOURCE)
        self.assertTrue(first)
        self.assertEqual(first, compute_source_revision(self.db, SQLITE_FLOW_SOURCE))

        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "rev-test-1",
                    "source_key": "speed_lark",
                    "source_row": 1,
                    "imported_at": 100.0,
                    "amount": 10,
                }
            ],
        )
        second = compute_source_revision(self.db, SQLITE_FLOW_SOURCE)
        self.assertNotEqual(first, second)

        status = self.service.status(SQLITE_FLOW_SOURCE)
        self.assertTrue(status.fingerprint)
        self.assertFalse(status.fresh)

    def test_sqlite_revision_changes_when_cost_code_dict_changes(self):
        """科目释义字典是 Cost Code 识别的输入 → 变更必须使拆分指纹变化(v16 根因修复:
        否则字典在拆分后导入时, 旧库 hydrate 旧 unmatched, 科目视角预算挂不上)。"""
        from costflow.db import CostCodeDictDAO
        from costflow.services.split_cache import clear_revision_cache

        first = compute_source_revision(self.db, SQLITE_FLOW_SOURCE)
        CostCodeDictDAO(self.db).upsert("local", "99-99-9999", description="ZZZ Dict Test")
        clear_revision_cache(self.db)  # 字典变更不自动清拆分修订缓存, 手动清以重算
        second = compute_source_revision(self.db, SQLITE_FLOW_SOURCE)
        self.assertNotEqual(first, second)

    def test_status_uses_sqlite_revision_not_file_stat(self):
        fp = compute_cache_fingerprint(self.db, SQLITE_FLOW_SOURCE)
        self.assertTrue(fp)
        self.service.store_all(SQLITE_FLOW_SOURCE, fp, self._engine_with_rows())
        self.assertTrue(self.service.status(SQLITE_FLOW_SOURCE).fresh)

    def test_try_hydrate_loads_persisted_rows(self):
        fp = compute_cache_fingerprint(self.db, SQLITE_FLOW_SOURCE)
        engine = self._engine_with_rows()
        self.service.store_all(SQLITE_FLOW_SOURCE, fp, engine)
        restored = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        hydrated = self.service.try_hydrate(restored)
        self.assertEqual(hydrated, 3)
        self.assertIn(1, restored.rows_by_record)

    def test_store_all_clear_first_keeps_user_modified_rows(self):
        SplitRowDAO(self.db).upsert_one(
            {
                "row_id": "99-L1",
                "record_id": 99,
                "parent_row_id": None,
                "level": 1,
                "sort_order": 0,
                "project_name": "Manual",
                "cost_code": "manual",
                "split_amount": 1.0,
                "is_user_modified": True,
            }
        )

        self.service.store_all(
            self.excel_path, compute_fingerprint(self.excel_path), self._engine_with_rows()
        )
        row_ids = {row["row_id"] for row in self.service.load_all()}

        self.assertIn("99-L1", row_ids)
        self.assertIn("1-L1", row_ids)

    def test_clear_auto_rows_drops_auto_keeps_user_edits(self):
        # A user-edited row + auto rows from the engine.
        SplitRowDAO(self.db).upsert_one(
            {
                "row_id": "99-L1",
                "record_id": 99,
                "parent_row_id": None,
                "level": 1,
                "sort_order": 0,
                "project_name": "Manual",
                "cost_code": "manual",
                "split_amount": 1.0,
                "is_user_modified": True,
            }
        )
        self.service.store_all(
            self.excel_path, compute_fingerprint(self.excel_path), self._engine_with_rows()
        )
        before = {row["row_id"] for row in self.service.load_all()}
        self.assertIn("99-L1", before)
        self.assertIn("1-L1", before)

        removed = self.service.clear_auto_rows()

        self.assertGreaterEqual(removed, 1)
        # Stale auto rows gone (would otherwise mis-attach to wrong flow rows);
        # the user's manual edit is preserved.
        self.assertEqual({row["row_id"] for row in self.service.load_all()}, {"99-L1"})

    def test_try_hydrate_remaps_legacy_record_id_via_record_key(self):
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "legacy-key-1",
                    "source_key": "speed_lark",
                    "source_row": 1001,
                    "imported_at": 1.0,
                    "request_no": "REQ-1001",
                    "amount": 10,
                }
            ],
        )
        SplitRowDAO(self.db).upsert_one(
            {
                "row_id": "0-L1",
                "record_id": 0,
                "parent_row_id": None,
                "level": 1,
                "sort_order": 0,
                "project_name": "P1",
                "cost_code": "04-02-0010",
                "split_amount": 10.0,
            }
        )
        self.db.execute(
            "UPDATE split_rows SET record_key=? WHERE row_id=?",
            ("legacy-key-1", "0-L1"),
        )
        restored = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        rid = record_id_for_key("legacy-key-1")
        records = [
            Record(
                record_id=rid,
                excel_row=2,
                raw={"request_no": "REQ-1001"},
                effective={"request_no": "REQ-1001"},
                record_key="legacy-key-1",
            )
        ]
        hydrated = self.service.try_hydrate(restored, records)
        self.assertEqual(hydrated, 1)
        # The persisted row carried record_id=0 but record_key="legacy-key-1";
        # it must remap to the current hash-based id, not the stale 0.
        self.assertIn(rid, restored.rows_by_record)

    def test_build_legacy_seq_to_source_row_skips_blank_request_no(self):
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "skip-me",
                    "source_key": "speed_lark",
                    "source_row": 5,
                    "imported_at": 1.0,
                    "request_no": "",
                    "amount": 1,
                },
                {
                    "record_key": "keep-me",
                    "source_key": "speed_lark",
                    "source_row": 42,
                    "imported_at": 2.0,
                    "request_no": "REQ-42",
                    "amount": 2,
                },
            ],
        )
        seq_map = build_legacy_seq_to_source_row(self.db)
        self.assertEqual(seq_map.get(0), 42)
        self.assertNotIn(5, seq_map.values())

    # ---- 安全阀地基: 用户编辑/删除跨"重导/版本升级重建"必须存活 ----
    def _user_edit_flow_record(self):
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "speed_lark:request:UM1",
                    "source_key": "speed_lark",
                    "request_no": "UM1",
                    "sw_project_addr": "10 Maple Ave | 20 Pine St | 30 Oak Rd",
                    "sw_cost_code": "01-00-0000",
                    "amount": "300",
                    "flow_split_amount": "100|100|100",
                    "imported_at": 1,
                    "updated_at": 1,
                }
            ],
        )
        rid = record_id_for_key("speed_lark:request:UM1")
        eff = {
            "sw_project_addr": "10 Maple Ave | 20 Pine St | 30 Oak Rd",
            "sw_cost_code": "01-00-0000",
            "amount": "300",
            "flow_split_amount": "100|100|100",
            "record_key": "speed_lark:request:UM1",
            "request_no": "UM1",
        }
        rec = Record(
            record_id=rid,
            excel_row=2,
            raw=dict(eff),
            effective=dict(eff),
            record_key="speed_lark:request:UM1",
        )
        return rec, rid

    def _simulate_reimport_rebuild(self, records):
        """重导/版本升级 = 缓存 stale → clear_auto_rows + hydrate + 只重算 missing + store_all。"""
        self.service.clear_auto_rows()
        engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        self.service.try_hydrate(engine, records)
        present = set(engine.rows_by_record.keys())
        for r in records:
            if r.record_id not in present:
                engine.auto_split(r)
        self.service.store_all(self.excel_path, "fp-rebuild", engine)

    def _leaf_rows(self, rid):
        # 两层: 项目落在拆分科目行(level 3 叶子)。
        rows = self.db.fetchall(
            "SELECT project_name, split_amount FROM split_rows "
            "WHERE record_id=? AND level=3 ORDER BY sort_order",
            (rid,),
        )
        return [(r["project_name"], r["split_amount"]) for r in rows]

    def test_user_edit_survives_reimport_with_auto_siblings(self):
        rec, rid = self._user_edit_flow_record()
        engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        engine.auto_split(rec)
        self.service.store_all(self.excel_path, "fp1", engine)
        # 真实应用行为：只编辑 20 Pine St 金额（合法 50，合计 250<300），引擎只标记这一行。
        # 两层: 金额落在叶子(拆分科目行 L3); 改 20 Pine St 叶子, 流程行重算总额。
        engine.on_cell_changed(f"{rid}-L3-1", "split_amount", "100", "50")
        self.service.update_for_records(self.excel_path, engine, [rid])
        self._simulate_reimport_rebuild([rec])
        # 兄弟 10 Maple Ave/30 Oak Rd 必须保留，且 20 Pine St 的编辑值保留（不塌成只剩 20 Pine St）。
        self.assertEqual(self._leaf_rows(rid), [("10 Maple Ave", 100.0), ("20 Pine St", 50.0), ("30 Oak Rd", 100.0)])

    def test_user_delete_sticks_across_reimport(self):
        rec, rid = self._user_edit_flow_record()
        engine = SplitEngine(ProjectIndex([]), CostCodeIndex([]))
        engine.auto_split(rec)
        self.service.store_all(self.excel_path, "fp1", engine)
        engine.delete_row(f"{rid}-L3-2")  # 删除 30 Oak Rd 叶子
        self.service.update_for_records(self.excel_path, engine, [rid])
        self._simulate_reimport_rebuild([rec])
        # 30 Oak Rd 不复活。
        self.assertEqual([n for n, _ in self._leaf_rows(rid)], ["10 Maple Ave", "20 Pine St"])

    def test_v10_old_flat_user_rows_degrade_to_valid_leaves(self):
        # C9: v10 重算只清自动行(安全阀保留用户行); 旧扁平形态用户行(流程行+项目叶子带成本码,
        # 无科目行)在方案甲里 = 有效的"无子行叶子", 取数/识别均正确 → 无需破坏性迁移。
        from costflow.cost_rollup import leaf_items, project_recognition_row
        from costflow.split_engine import SplitRow

        class _Eng:
            all_rows = {}

        l1 = SplitRow("9-L1", 9, None, 1, 0, project_name="A | B", split_amount=300.0)
        a = SplitRow(
            "9-L2-0",
            9,
            "9-L1",
            2,
            1,
            project_name="A",
            cost_code="C1",
            split_amount=100.0,
            is_user_modified=True,
            recognized_project_id="P1",
        )
        b = SplitRow(
            "9-L2-1",
            9,
            "9-L1",
            2,
            2,
            project_name="B",
            cost_code="C2",
            split_amount=200.0,
            is_user_modified=True,
            recognized_project_id="P2",
        )
        eng = _Eng()
        eng.all_rows = {r.row_id: r for r in (l1, a, b)}
        bucket = [(None, l1), (None, a), (None, b)]
        leaves = leaf_items(bucket)
        self.assertEqual({sr.row_id for _r, sr in leaves}, {"9-L2-0", "9-L2-1"})  # 排除流程行
        self.assertEqual(round(sum(sr.split_amount for _r, sr in leaves), 2), 300.0)
        self.assertIs(project_recognition_row(a, eng), a)  # 项目识别取自身(项目行)


if __name__ == "__main__":
    unittest.main()

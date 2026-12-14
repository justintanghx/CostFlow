"""动态成本大改造 II — M1: 合同台账两层嵌套(合同→项目→Cost Code)。

DAO 往返 + build_contract_ledger_rows 嵌套渲染 + 编辑(项目名称多选触发重生成、
明细标 user_edited、改金额保留用户行、拆分合计≠合同金额标红)。
"""

import json
import os
import tempfile
import unittest

from costflow import ui_colors
from costflow.cost_code import CostCodeEntry, CostCodeIndex
from costflow.db import ContractLedgerDAO, MasterDataMirrorDAO, open_db
from costflow.project_map import VendorIndex, VendorResolver, make_vendor


def _index():
    return CostCodeIndex(
        [
            CostCodeEntry("03-31-0010", "Slab on grade Labor", desc_zh="板式基础 人工"),
            CostCodeEntry("03-31-0020", "Slab on grade Material", desc_zh="板式基础 材料"),
            CostCodeEntry("26-05-0010", "Electrical", desc_zh="电气"),
        ]
    )


class ContractLedgerDAOTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = open_db(self.db_path)
        self.dao = ContractLedgerDAO(self.db)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.db.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + suffix)
                except FileNotFoundError:
                    pass

    def test_upsert_contract_with_lines_and_list(self):
        cid = self.dao.upsert_contract(
            "local",
            contract_name="基础工程",
            vendor_name="ABC 建筑",
            contract_amount=300000,
            signed_date="2026-01-15",
            project_id="S0014",
            contracting_method="包工包料",
        )
        self.dao.upsert_line(
            "local", cid, scope_cost_code="03-31-0010", split_amount=200000, project_id="S0014"
        )
        self.dao.upsert_line(
            "local", cid, scope_cost_code="26-05-0010", split_amount=100000, project_id="S0014"
        )
        with_lines = self.dao.list_with_lines("local")
        self.assertEqual(len(with_lines), 1)
        contract, lines = with_lines[0]
        self.assertEqual(contract["contract_name"], "基础工程")
        self.assertEqual(contract["contracting_method"], "包工包料")
        self.assertEqual(len(lines), 2)
        self.assertEqual(
            {(ln["scope_cost_code"], ln["project_id"], float(ln["split_amount"])) for ln in lines},
            {("03-31-0010", "S0014", 200000.0), ("26-05-0010", "S0014", 100000.0)},
        )

    def test_soft_delete_contract_cascades_lines(self):
        cid = self.dao.upsert_contract("local", contract_name="待删")
        self.dao.upsert_line("local", cid, scope_cost_code="03-31-0010", split_amount=50)
        self.dao.soft_delete_contract("local", cid)
        self.assertEqual(self.dao.list_contracts("local"), [])
        self.assertEqual(self.dao.lines_for(cid), [])
        self.assertEqual(len(self.dao.list_contracts("local", include_deleted=True)), 1)

    def test_build_rows_nested_projects_and_spans(self):
        from costflow.views.presenter import build_contract_ledger_rows

        cid = self.dao.upsert_contract(
            "local",
            contract_name="基础合同",
            vendor_name="ABC",
            contract_amount=300000,
            contracting_method="包工包料",
            raw_json=json.dumps({"project_ids": ["S0014", "S0042"]}),
        )
        self.dao.upsert_line(
            "local", cid, scope_cost_code="03-31-0010", split_amount=100000, project_id="S0014"
        )
        self.dao.upsert_line(
            "local", cid, scope_cost_code="26-05-0010", split_amount=50000, project_id="S0014"
        )
        self.dao.upsert_line(
            "local", cid, scope_cost_code="03-31-0010", split_amount=100000, project_id="S0042"
        )
        rows = build_contract_ledger_rows(self.db)
        # 反馈4a: 有真实明细的合同不再附幽灵空白行 → 只 3 明细行(单项目单明细=1行)。
        self.assertEqual(len(rows), 3)
        first = rows[0]
        self.assertEqual(first.cells.get("led_seq"), "1")
        self.assertEqual(first.cells.get("led_projects"), "S0014 | S0042")
        self.assertEqual(first.cells.get("led_scope"), "基础合同")
        self.assertEqual(first.cells.get("led_contracting_method"), "包工包料")
        self.assertIn("led_scope", first.shared_columns)
        self.assertIn("led_projects", first.shared_columns)
        # 拆分项目: 前两行 S0014, 第三行 S0042(无插入行)
        self.assertEqual(rows[0].cells.get("led_split_project"), "S0014")
        self.assertEqual(rows[1].cells.get("led_split_project"), "S0014")
        self.assertEqual(rows[2].cells.get("led_split_project"), "S0042")
        # 同项目码行共享 span 子组, 不同项目不同
        self.assertEqual(
            rows[0].span_overrides.get("led_split_project"),
            rows[1].span_overrides.get("led_split_project"),
        )
        self.assertNotEqual(
            rows[1].span_overrides.get("led_split_project"),
            rows[2].span_overrides.get("led_split_project"),
        )
        # 拆分合计 250000 ≠ 合同 300000 → 合同金额标红
        self.assertEqual(first.cell_fg.get("led_contract_amount"), "#C62828")

    def test_build_rows_single_project_single_line_is_one_row(self):
        # owner 反馈4a: 一合同一项目应只显示一行(不再有幽灵空白第二行)。
        from costflow.views.presenter import build_contract_ledger_rows

        cid = self.dao.upsert_contract(
            "local", contract_name="单项目合同", contract_amount=100000, project_id="S0014"
        )
        self.dao.upsert_line(
            "local", cid, scope_cost_code="03-31-0010", split_amount=100000, project_id="S0014"
        )
        rows = build_contract_ledger_rows(self.db)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].cells.get("led_split_project"), "S0014")
        self.assertEqual(rows[0].cells.get("led_scope_split_amount"), "100,000.00")

    def test_build_rows_localizes_structured_award_status(self):
        from costflow.services.i18n import current_language, set_language
        from costflow.views.presenter import build_contract_ledger_rows

        self.dao.upsert_contract(
            "local",
            contract_name="Award status contract",
            award_status="中标",
        )
        previous = current_language()
        try:
            set_language("en")
            rows = build_contract_ledger_rows(self.db)
            self.assertEqual(rows[0].cells.get("led_award_status"), "Awarded")

            set_language("zh")
            rows = build_contract_ledger_rows(self.db)
            self.assertEqual(rows[0].cells.get("led_award_status"), "中标")
        finally:
            set_language(previous)

    def test_build_rows_scope_code_shows_combined_and_project_recognized(self):
        # 第二验收批 本批2: 合同拆分 Cost Code 显示 "码␠描述"; 本批3: 项目名按主数据识别,
        # 不再"有的带 S0042 编码前缀有的不带"。
        from costflow.project_map import ProjectIndex, ProjectResolver, make_project
        from costflow.views.presenter import build_contract_ledger_rows

        cid = self.dao.upsert_contract(
            "local",
            contract_name="基础合同",
            contract_amount=100000,
            project_id="S0042  560 Madrone Ave",
        )
        self.dao.upsert_line(
            "local",
            cid,
            scope_cost_code="03-31-0010",
            split_amount=100000,
            project_id="S0042  560 Madrone Ave",
        )
        projects = ProjectIndex([make_project("S0042", "560 Madrone Ave")])
        rows = build_contract_ledger_rows(
            self.db, cost_codes=_index(), project_resolver=ProjectResolver(projects)
        )
        self.assertEqual(rows[0].cells.get("led_scope_code"), "03-31-0010 Slab on grade Labor")
        self.assertEqual(rows[0].raw_cells.get("scope_cost_code"), "03-31-0010")
        # 项目识别成主数据规范名(去掉 S0042 编码前缀)。
        self.assertEqual(rows[0].cells.get("led_split_project"), "560 Madrone Ave")
        # #17(owner 2026-06-18): raw_cells 存**解析后的项目编码**(供项目级范围过滤匹配 {"S0042"}),
        # 不再存原始地址串; 显示列(上一行)仍是项目名。
        self.assertEqual(rows[0].raw_cells.get("split_project_raw"), "S0042")

    def test_build_rows_unmatched_scope_codes_keep_raw_identity_and_show_yellow(self):
        from costflow.views.presenter import build_contract_ledger_rows

        idx = CostCodeIndex([CostCodeEntry("07-00-0010", "")])
        cid = self.dao.upsert_contract(
            "local", contract_name="Unknown codes", contract_amount=2, project_id="S0014"
        )
        for code in ("99-99-9999", "07-00-0010"):
            self.dao.upsert_line(
                "local",
                cid,
                scope_cost_code=code,
                split_amount=1,
                project_id="S0014",
                raw_json=json.dumps({"user_edited": True}),
            )

        rows = build_contract_ledger_rows(self.db, cost_codes=idx)

        assert [row.cells["led_scope_code"] for row in rows] == [
            "99-99-9999",
            "07-00-0010",
        ]
        assert [row.raw_cells["scope_cost_code"] for row in rows] == [
            "99-99-9999",
            "07-00-0010",
        ]
        assert [row.cell_backgrounds.get("led_scope_code") for row in rows] == [
            ui_colors.RECOGNITION_UNMATCHED,
            ui_colors.RECOGNITION_UNMATCHED,
        ]

    def test_build_rows_resolves_address_to_project_code_for_scope_filter(self):
        # #17(owner 2026-06-18): 真实场景 —— 台账明细 project_id 存的是**纯地址串**(= S0042 的项目名),
        # 而项目级范围过滤拿的是编码 {"S0042"}。修复后 build 把地址解析成编码存进 split_project_raw/
        # projects_raw, 这样 'S0042' in {"S0042"} 命中, 项目级合同台账不再恒空。
        from costflow.project_map import ProjectIndex, ProjectResolver, make_project
        from costflow.views.presenter import build_contract_ledger_rows

        addr = "560 Madrone Ave, Sunnyvale, CA 94085"
        cid = self.dao.upsert_contract("local", contract_name="基础合同", project_id=addr)
        self.dao.upsert_line(
            "local", cid, scope_cost_code="03-31-0010", split_amount=5000, project_id=addr
        )
        projects = ProjectIndex([make_project("S0042", addr)])
        rows = build_contract_ledger_rows(self.db, project_resolver=ProjectResolver(projects))
        self.assertEqual(rows[0].cells.get("led_split_project"), addr)  # 显示列仍是项目名(地址)
        self.assertEqual(rows[0].raw_cells.get("split_project_raw"), "S0042")  # raw = 解析后编码
        self.assertEqual(rows[0].raw_cells.get("projects_raw"), "S0042")  # 头行多项目同理

    def test_build_rows_unresolved_address_falls_back_to_raw(self):
        # #17 边界: 解析不出的地址(无对应主数据项目)→ 回退原串(项目范围下当未识别, 不显示, 合理)。
        from costflow.project_map import ProjectIndex, ProjectResolver
        from costflow.views.presenter import build_contract_ledger_rows

        addr = "999 Nowhere Rd"
        cid = self.dao.upsert_contract("local", contract_name="孤儿合同", project_id=addr)
        self.dao.upsert_line(
            "local", cid, scope_cost_code="03-31-0010", split_amount=100, project_id=addr
        )
        rows = build_contract_ledger_rows(
            self.db, project_resolver=ProjectResolver(ProjectIndex([]))
        )
        self.assertEqual(rows[0].raw_cells.get("split_project_raw"), addr)  # 解析不出 → 回退原串

    def test_lookup_contracts_by_name_returns_head_and_lines(self):
        # 第二验收批·本批5: 右键「查看该笔合同」按合同范围(名)在台账查头+明细。
        from costflow.views.contract_view_dialog import lookup_contracts_by_name

        cid = self.dao.upsert_contract(
            "local", contract_name="Framing", contract_amount=100000, project_id="S0014"
        )
        self.dao.upsert_line(
            "local", cid, scope_cost_code="03-31-0010", split_amount=100000, project_id="S0014"
        )
        self.dao.upsert_contract("local", contract_name="别的合同", project_id="S0099")
        found = lookup_contracts_by_name(self.db, ["Framing", "不存在"])
        self.assertEqual(len(found), 1)
        head, lines = found[0]
        self.assertEqual(str(head["contract_name"]), "Framing")
        self.assertEqual(len(lines), 1)
        self.assertEqual(str(lines[0]["scope_cost_code"]), "03-31-0010")

    def test_build_rows_scope_code_shows_entered_code_not_method_leaf(self):
        # 显性所算(owner 2026-06-21): 合同台账「拆分Cost Code」显示**登记码本身**, 不再按承包方式
        # 挪到 -0030 叶子。存 section 06-11-0000 + 承包方式 Labor and Materials → 仍显示 06-11-0000。
        from costflow.views.presenter import build_contract_ledger_rows

        idx = CostCodeIndex(
            [
                CostCodeEntry("06-11-0000", "Framing", desc_zh="框架"),
                CostCodeEntry("06-11-0030", "Framing Subcontractor", desc_zh="框架分包"),
            ]
        )
        cid = self.dao.upsert_contract(
            "local",
            contract_name="Framing",
            contract_amount=1000,
            project_id="S0014",
            contracting_method="Labor and Materials",
        )
        self.dao.upsert_line(
            "local", cid, scope_cost_code="06-11-0000", split_amount=1000, project_id="S0014"
        )
        rows = build_contract_ledger_rows(self.db, cost_codes=idx)
        self.assertEqual(rows[0].cells.get("led_scope_code"), "06-11-0000 Framing")
        self.assertEqual(rows[0].raw_cells.get("scope_cost_code"), "06-11-0000")

    def test_build_rows_user_edited_code_not_re_recognized(self):
        # 手改安全阀: user_edited 行保留原码, 不自动识别成叶子。
        from costflow.views.presenter import build_contract_ledger_rows

        idx = CostCodeIndex(
            [
                CostCodeEntry("06-11-0000", "Framing", desc_zh="框架"),
                CostCodeEntry("06-11-0030", "Framing Subcontractor", desc_zh="框架分包"),
            ]
        )
        cid = self.dao.upsert_contract(
            "local",
            contract_name="Framing",
            contract_amount=1000,
            project_id="S0014",
            contracting_method="Labor and Materials",
        )
        self.dao.upsert_line(
            "local",
            cid,
            scope_cost_code="06-11-0000",
            split_amount=1000,
            project_id="S0014",
            raw_json=json.dumps({"user_edited": True}),
        )
        rows = build_contract_ledger_rows(self.db, cost_codes=idx)
        self.assertEqual(
            rows[0].cells.get("led_scope_code"), "06-11-0000 Framing"
        )  # 保留原 section

    def test_build_rows_recognized_vendor_column(self):
        # 识别供应商名称 = VendorResolver 归一标准供应商名(认出 → 标准名; 认不出 → 原名)。
        from costflow.views.presenter import build_contract_ledger_rows

        class _StubVRes:
            state = "confirmed"
            vendor_id = "acme-uid"
            vendor_name = "ACME Inc"

        class _StubVResolver:
            def resolve(self, raw):
                return (
                    _StubVRes()
                    if "acme" in str(raw).lower()
                    else type("R", (), {"state": "unmatched", "vendor_name": ""})()
                )

        cid = self.dao.upsert_contract(
            "local", contract_name="X", vendor_name="acme co", project_id="S0014"
        )
        self.dao.upsert_line(
            "local", cid, scope_cost_code="03-31-0010", split_amount=1, project_id="S0014"
        )
        rows = build_contract_ledger_rows(self.db, vendor_resolver=_StubVResolver())
        self.assertEqual(rows[0].cells.get("led_recognized_vendor"), "ACME Inc")

    def test_recognized_vendor_override_is_independent_and_unmatched_raw_name_is_yellow(self):
        from costflow.views.presenter import build_contract_ledger_rows

        MasterDataMirrorDAO(self.db).upsert_vendor(
            "local",
            "vendor-uid-1",
            "Cailong Li",
            vendor_number="VEN-0681",
        )
        vendors = VendorIndex(
            [make_vendor("vendor-uid-1", "Cailong Li", vendor_number="VEN-0681")]
        )
        resolved_id = self.dao.upsert_contract(
            "local",
            contract_name="Resolved contract",
            vendor_name="Raw Contract Supplier",
            project_id="S0014",
        )
        self.dao.upsert_contract(
            "local",
            contract_name="Unmatched contract",
            vendor_name="ABC",
            project_id="S0014",
        )
        self.db.execute(
            """
            INSERT INTO cloud_custom_cell_values(
                org_id,view_key,row_key,column_key,value,revision,is_deleted
            ) VALUES('local','contract_ledger',?,'recognized_vendor_id',?,1,0)
            """,
            (resolved_id, "vendor-uid-1"),
        )

        rows = build_contract_ledger_rows(
            self.db,
            vendor_resolver=VendorResolver(vendors),
        )
        by_scope = {row.cells.get("led_scope"): row for row in rows}
        resolved = by_scope["Resolved contract"]
        unmatched = by_scope["Unmatched contract"]

        self.assertEqual(resolved.cells["led_vendor_name"], "Raw Contract Supplier")
        self.assertEqual(resolved.cells["led_recognized_vendor"], "Cailong Li")
        self.assertNotIn("VEN-0681", resolved.cells["led_recognized_vendor"])
        self.assertEqual(resolved.raw_cells["recognized_vendor_id"], "vendor-uid-1")
        self.assertEqual(resolved.raw_cells["recognized_vendor_state"], "user")
        self.assertEqual(
            resolved.cell_backgrounds["led_recognized_vendor"],
            ui_colors.USER_MODIFIED,
        )

        self.assertEqual(unmatched.cells["led_recognized_vendor"], "ABC")
        self.assertEqual(
            unmatched.cell_backgrounds["led_recognized_vendor"],
            ui_colors.RECOGNITION_UNMATCHED,
        )

    def test_edit_recognized_vendor_saves_only_independent_master_identity(self):
        MasterDataMirrorDAO(self.db).upsert_vendor(
            "local",
            "vendor-uid-1",
            "Cailong Li",
            vendor_number="VEN-0681",
        )
        cid = self.dao.upsert_contract(
            "local",
            contract_name="Vendor override contract",
            vendor_name="Raw Contract Supplier",
            project_id="S0014",
        )
        w = self._stub_window()
        w._costflow_vendors = VendorIndex(
            [make_vendor("vendor-uid-1", "Cailong Li", vendor_number="VEN-0681")]
        )
        enqueued = []
        w._v2_enqueue_sync = lambda *args: enqueued.append(args)
        w._v2_log_field_edit = lambda **_kwargs: None

        w._v2_save_contract_ledger_field(
            f"ledger-{cid}::",
            "led_recognized_vendor",
            "Raw Contract Supplier",
            "Cailong Li",
        )

        contract = next(c for c in self.dao.list_contracts("local") if str(c["id"]) == cid)
        self.assertEqual(contract["vendor_name"], "Raw Contract Supplier")
        override = self.db.fetchone(
            """SELECT value FROM cloud_custom_cell_values
            WHERE org_id='local' AND view_key='contract_ledger'
              AND row_key=? AND column_key='recognized_vendor_id'""",
            (cid,),
        )
        self.assertIsNotNone(override)
        self.assertEqual(override["value"], "vendor-uid-1")
        self.assertTrue(enqueued)
        self.assertEqual(enqueued[-1][0], "custom_cell_value")

        from costflow.services.contract_index import load_ledger_contracts

        loaded = load_ledger_contracts(
            self.db,
            "local",
            project_canon=lambda value: str(value or ""),
        )
        self.assertEqual(loaded[0].vendor, "Cailong Li")

        # FieldEditCommand undo writes the previous displayed value back.  For
        # the first override that value is the unmatched source supplier, so
        # undo must clear the independent override instead of rejecting it or
        # rewriting the source contract field.
        w._v2_save_contract_ledger_field(
            f"ledger-{cid}::",
            "led_recognized_vendor",
            "Cailong Li",
            "Raw Contract Supplier",
        )
        cleared = self.db.fetchone(
            """SELECT is_deleted FROM cloud_custom_cell_values
            WHERE org_id='local' AND view_key='contract_ledger'
              AND row_key=? AND column_key='recognized_vendor_id'""",
            (cid,),
        )
        self.assertEqual(int(cleared["is_deleted"]), 1)
        contract = next(c for c in self.dao.list_contracts("local") if str(c["id"]) == cid)
        self.assertEqual(contract["vendor_name"], "Raw Contract Supplier")

    def test_build_rows_brand_new_contract_renders_single_editable_row(self):
        from costflow.views.presenter import build_contract_ledger_rows

        self.dao.upsert_contract("local", contract_name="空合同")
        rows = build_contract_ledger_rows(self.db)
        # 反馈4a: 没项目没明细 → 一行(既是头又是可编辑起步行), 不再额外附空白行。
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].cells.get("led_scope"), "空合同")
        self.assertIn("led_split_project", rows[0].editable_override)

    # ---- editing -----------------------------------------------------------
    def _stub_window(self):
        from costflow.app.main_window import MainWindow

        w = MainWindow.__new__(MainWindow)
        w._costflow_db = self.db
        w._costflow_cost_codes = _index()
        w._v2_refresh_grid = lambda *a, **k: None
        w._v2_recalc_and_refresh = lambda *a, **k: None  # R10: 单测 mock 刷新链
        return w

    def test_edit_projects_regenerates_lines_by_project_x_code(self):
        cid = self.dao.upsert_contract(
            "local",
            contract_name="Slab on grade Labor, Slab on grade Material",
            contract_amount=400,
            vendor_name="ACME",
        )
        w = self._stub_window()
        w._v2_save_contract_ledger_field(f"ledger-{cid}::", "led_projects", "", "S0001 | S0002")
        lines = self.dao.lines_for(cid)
        # 2 项目 × 2 识别码 = 4 行, 各平均 100
        self.assertEqual(len(lines), 4)
        self.assertEqual({str(ln["project_id"]) for ln in lines}, {"S0001", "S0002"})
        self.assertEqual({str(ln["scope_cost_code"]) for ln in lines}, {"03-31-0010", "03-31-0020"})
        self.assertTrue(all(abs(float(ln["split_amount"]) - 100.0) < 0.01 for ln in lines))

    def test_recognize_all_contract_scopes_populates_codes(self):
        # item10: 导入科目释义后 _v2_recognize_all_contract_scopes 用字典重识别所有合同范围→Cost Code。
        cid = self.dao.upsert_contract(
            "local",
            contract_name="Slab on grade Labor",
            contract_amount=100,
            project_id="S0001",
            vendor_name="ACME",
        )
        self.dao.upsert_line(
            "local", cid, scope_cost_code="", split_amount=None, project_id="S0001"
        )
        w = self._stub_window()
        # 重识别前: 拆分 Cost Code 空。
        self.assertEqual([str(ln["scope_cost_code"] or "") for ln in self.dao.lines_for(cid)], [""])
        n = w._v2_recognize_all_contract_scopes()
        self.assertGreaterEqual(n, 1)
        codes = [str(ln["scope_cost_code"] or "") for ln in self.dao.lines_for(cid)]
        self.assertIn("03-31-0010", codes)  # "Slab on grade Labor" → 03-31-0010

    def test_ledger_add_line_inserts_user_edited_blank(self):
        # 反馈4a: 右键「新增明细行」给合同补一条空明细(user_edited, 不被重建清掉)。
        cid = self.dao.upsert_contract(
            "local", contract_name="合同X", contract_amount=100, project_id="S0007"
        )
        self.dao.upsert_line(
            "local", cid, scope_cost_code="03-31-0010", split_amount=100, project_id="S0007"
        )
        w = self._stub_window()
        before = len(self.dao.lines_for(cid))
        w._v2_ledger_add_line(f"ledger-{cid}::")
        after = self.dao.lines_for(cid)
        self.assertEqual(len(after), before + 1)
        blanks = [ln for ln in after if not str(ln["scope_cost_code"] or "")]
        self.assertEqual(len(blanks), 1)
        self.assertEqual(str(blanks[0]["project_id"]), "S0007")  # 归属合同首项目
        self.assertTrue(json.loads(blanks[0]["raw_json"])["user_edited"])

    def test_just_added_contract_row_bypasses_active_filter(self):
        # 条 26: 合同台账筛选态下新增的合同行, 即使不匹配筛选也要补回显示供编辑。
        from costflow.views.grid import GridRow
        from costflow.views.grid_columns import ViewMode

        w = self._stub_window()
        w._v2_view_mode = ViewMode.CONTRACT_LEDGER
        w._v2_ledger_just_added = {
            "NEWCID"
        }  # 真实 app 由新增合同/明细时 _v2_ledger_mark_just_added 写入
        kept = GridRow("ledger-NEWCID::", -1, 0, raw_cells={"contract_id": "NEWCID"})
        other = GridRow("ledger-OLD::1", -1, 0, raw_cells={"contract_id": "OLD"})
        # 模拟筛选把新行(NEWCID)挡掉, 只剩 OLD。
        result = w._v2_keep_just_added_ledger_rows([other, kept], [other])
        ids = [r.row_id for r in result]
        self.assertIn("ledger-NEWCID::", ids)
        self.assertIn("ledger-OLD::1", ids)

    def test_just_added_line_placed_under_its_contract_not_at_end(self):
        # 条 26 修正(owner 2026-06-21): 新增明细行被筛掉补回时, 插在【它合同那一块之后】, 不甩到末尾。
        from costflow.views.grid import GridRow
        from costflow.views.grid_columns import ViewMode

        w = self._stub_window()
        w._v2_view_mode = ViewMode.CONTRACT_LEDGER
        w._v2_ledger_just_added = {"A"}
        a_head = GridRow("ledger-A::1", -1, 0, raw_cells={"contract_id": "A"})
        a_new = GridRow("ledger-A::new", -1, 0, raw_cells={"contract_id": "A"})  # 新增、被筛掉
        b_row = GridRow("ledger-B::1", -1, 0, raw_cells={"contract_id": "B"})
        result = w._v2_keep_just_added_ledger_rows([a_head, a_new, b_row], [a_head, b_row])
        # a_new 应紧跟 A 块(a_head 之后、b_row 之前), 不是追加到最末尾。
        self.assertEqual(
            [r.row_id for r in result], ["ledger-A::1", "ledger-A::new", "ledger-B::1"]
        )

    def test_edit_line_marks_user_edited_and_survives_amount_regen(self):
        cid = self.dao.upsert_contract(
            "local",
            contract_name="Slab on grade Labor, Slab on grade Material",
            contract_amount=400,
            vendor_name="ACME",
        )
        w = self._stub_window()
        w._v2_save_contract_ledger_field(f"ledger-{cid}::", "led_projects", "", "S0001 | S0002")
        target = next(
            ln
            for ln in self.dao.lines_for(cid)
            if str(ln["project_id"]) == "S0001" and str(ln["scope_cost_code"]) == "03-31-0010"
        )
        lid = str(target["id"])
        # 手改该行拆分金额 → user_edited
        w._v2_save_contract_ledger_field(
            f"ledger-{cid}::{lid}", "led_scope_split_amount", "", "250"
        )
        edited = next(ln for ln in self.dao.lines_for(cid) if str(ln["id"]) == lid)
        self.assertEqual(float(edited["split_amount"]), 250.0)
        self.assertTrue(json.loads(edited["raw_json"])["user_edited"])
        # 改合同金额触发重算 → 用户行 250 保留, 其余自动行只分剩余 550。
        # 不能继续按整份合同生成 3 x 200，否则合同会累计成 850。
        w._v2_save_contract_ledger_field(f"ledger-{cid}::", "led_contract_amount", "", "800")
        after = self.dao.lines_for(cid)
        survivor = next(ln for ln in after if str(ln["id"]) == lid)
        self.assertEqual(float(survivor["split_amount"]), 250.0)
        autos = [ln for ln in after if str(ln["id"]) != lid]
        auto_amounts = [round(float(ln["split_amount"]), 2) for ln in autos]
        self.assertEqual(len(auto_amounts), 3)
        self.assertAlmostEqual(sum(auto_amounts), 550.0, places=2)
        self.assertAlmostEqual(
            float(survivor["split_amount"]) + sum(auto_amounts),
            800.0,
            places=2,
        )

    def test_recognize_all_skips_user_edited_contract(self):
        # bug#4(owner 铁律 2026-06-27): 用户改过明细码的合同, 自动重识别(重算/切视角触发)不再从
        # 合同名重识别覆盖。"Slab on grade Labor" 自动→03-31-0010; 用户改成别码 99-99-9999(user_edited)。
        cid = self.dao.upsert_contract(
            "local",
            contract_name="Slab on grade Labor",
            contract_amount=100,
            project_id="S0001",
            vendor_name="ACME",
        )
        self.dao.upsert_line(
            "local",
            cid,
            scope_cost_code="99-99-9999",
            split_amount=100,
            project_id="S0001",
            raw_json=json.dumps({"user_edited": True}),
        )
        w = self._stub_window()
        before = [
            (str(ln["scope_cost_code"]), float(ln["split_amount"] or 0))
            for ln in self.dao.lines_for(cid)
        ]
        w._v2_recognize_all_contract_scopes()
        after = [
            (str(ln["scope_cost_code"]), float(ln["split_amount"] or 0))
            for ln in self.dao.lines_for(cid)
        ]
        # ★冻结: 用户行原样保留, 不被重识别补回 03-31-0010、不软删、不改金额(无旧值还原)。
        self.assertEqual(after, before)
        self.assertEqual(after, [("99-99-9999", 100.0)])

    def test_ledger_delete_line_persists_frozen(self):
        # bug#4 4d(owner): 右键删除明细行 → 软删 + user_edited 墓碑 → 合同冻结 → 重算/切视角不把删掉的码
        # 补回(删除持久, 治"删了又还原")。复用 is_deleted + user_edited, 不新增机制。
        cid = self.dao.upsert_contract(
            "local", contract_name="Slab on grade Labor", contract_amount=100, project_id="S0001"
        )
        self.dao.upsert_line(
            "local", cid, scope_cost_code="03-31-0010", split_amount=100, project_id="S0001"
        )
        lid = str(self.dao.lines_for(cid)[0]["id"])
        w = self._stub_window()
        w._v2_guard_edit = lambda *a, **k: True
        w._v2_ledger_mark_just_added = lambda *a, **k: None
        w._v2_ledger_delete_line(f"ledger-{cid}::{lid}")
        # 明细行已软删(active 不含); 墓碑带 user_edited=True + is_deleted=1。
        self.assertEqual(self.dao.lines_for(cid), [])
        tomb = self.db.fetchone(
            "SELECT is_deleted, raw_json FROM cloud_contract_ledger_lines WHERE id=?", (lid,)
        )
        self.assertEqual(int(tomb["is_deleted"]), 1)
        self.assertTrue(json.loads(tomb["raw_json"])["user_edited"])
        # ★重算不把删掉的码 03-31-0010 补回(合同冻结)= 删除持久。
        w._v2_recognize_all_contract_scopes()
        self.assertEqual(self.dao.lines_for(cid), [], "★删除的明细行不应被重识别补回(删除持久)")

    def test_ledger_delete_line_miss_is_visible_and_refreshes(self):
        from unittest.mock import patch

        w = self._stub_window()
        w._v2_guard_edit = lambda *a, **k: True
        refreshed = []
        w._v2_recalc_and_refresh = lambda *a, **k: refreshed.append(True)
        with patch("PyQt6.QtWidgets.QMessageBox.information") as info:
            w._v2_ledger_delete_line("ledger-MISSING::no-such-line")
        self.assertEqual(refreshed, [True])
        self.assertTrue(info.called)

    def test_ledger_add_line_accepts_contract_block_row_id(self):
        cid = self.dao.upsert_contract("local", contract_name="可新增", project_id="S0001")
        w = self._stub_window()
        w._v2_guard_edit = lambda *a, **k: True
        w._v2_ledger_mark_just_added = lambda *a, **k: None
        w._v2_ledger_add_line(f"ledger-ct-{cid}::some-line")
        lines = self.dao.lines_for(cid)
        self.assertEqual(len(lines), 1)
        self.assertTrue(json.loads(lines[0]["raw_json"])["user_edited"])

    def test_ledger_add_line_does_not_overwrite_filled_blank_line(self):
        cid = self.dao.upsert_contract(
            "local", contract_name="interior finishes", contract_amount=35100, project_id="S0042"
        )
        # 旧版右键新增会先产生一条“空码/空金额/同项目”的确定性 id 明细。
        old_lid = self.dao.upsert_line(
            "local",
            cid,
            scope_cost_code="",
            split_amount=None,
            project_id="S0042",
            raw_json=json.dumps({"user_edited": True}),
        )
        # 用户随后把这条空白行填成有效明细；行 id 仍是旧空白确定性 id。
        self.dao.upsert_line(
            "local",
            cid,
            line_id=old_lid,
            scope_cost_code="09-02-0010",
            split_amount=30600,
            project_id="S0042",
            raw_json=json.dumps({"user_edited": True}),
        )

        w = self._stub_window()
        w._v2_guard_edit = lambda *a, **k: True
        w._v2_ledger_mark_just_added = lambda *a, **k: None
        w._v2_ledger_add_line(f"ledger-{cid}::{old_lid}")

        lines = self.dao.lines_for(cid)
        self.assertEqual(len(lines), 2)
        edited = next(ln for ln in lines if str(ln["id"]) == old_lid)
        self.assertEqual(str(edited["scope_cost_code"]), "09-02-0010")
        self.assertEqual(float(edited["split_amount"]), 30600.0)
        blanks = [ln for ln in lines if not str(ln["scope_cost_code"] or "")]
        self.assertEqual(len(blanks), 1)
        self.assertNotEqual(str(blanks[0]["id"]), old_lid)
        self.assertEqual(str(blanks[0]["project_id"]), "S0042")

    def test_ledger_add_line_can_add_multiple_blank_rows(self):
        cid = self.dao.upsert_contract("local", contract_name="多空行", project_id="S0001")
        w = self._stub_window()
        w._v2_guard_edit = lambda *a, **k: True
        w._v2_ledger_mark_just_added = lambda *a, **k: None

        w._v2_ledger_add_line(f"ledger-{cid}::")
        w._v2_ledger_add_line(f"ledger-{cid}::")

        lines = self.dao.lines_for(cid)
        self.assertEqual(len(lines), 2)
        self.assertEqual(len({str(ln["id"]) for ln in lines}), 2)
        self.assertTrue(all(not str(ln["scope_cost_code"] or "") for ln in lines))

    def test_ledger_add_line_miss_is_visible_and_refreshes(self):
        from unittest.mock import patch

        w = self._stub_window()
        w._v2_guard_edit = lambda *a, **k: True
        refreshed = []
        w._v2_recalc_and_refresh = lambda *a, **k: refreshed.append(True)
        with patch("PyQt6.QtWidgets.QMessageBox.information") as info:
            w._v2_ledger_add_line("ledger-ct-MISSING::some-line")
        self.assertEqual(refreshed, [True])
        self.assertTrue(info.called)

    def test_recognize_all_still_runs_for_untouched_contract(self):
        # 反向守卫: 没被用户碰过的合同, 自动重识别照常(空码 → 识别成 03-31-0010), 冻结闸不误伤。
        cid = self.dao.upsert_contract(
            "local",
            contract_name="Slab on grade Labor",
            contract_amount=100,
            project_id="S0001",
            vendor_name="ACME",
        )
        self.dao.upsert_line(
            "local", cid, scope_cost_code="", split_amount=None, project_id="S0001"
        )
        w = self._stub_window()
        w._v2_recognize_all_contract_scopes()
        codes = [str(ln["scope_cost_code"] or "") for ln in self.dao.lines_for(cid)]
        self.assertIn("03-31-0010", codes)

    # ---- 稳定标识 / 跨机去重 (2026-06-18) ----------------------------------
    def test_create_same_contract_twice_is_idempotent_one_row(self):
        # 同内容合同创建两次(都不传 id)→ 确定性 id 相同 → 第二次 UPSERT 到同行, 不生成孪生。
        # 这是「多台机各自导入同一份合同」不再翻倍的根基。
        cid1 = self.dao.upsert_contract(
            "local",
            contract_name="Framing",
            vendor_name="Acme",
            contract_amount=6200,
            project_id="S0014",
        )
        cid2 = self.dao.upsert_contract(
            "local",
            contract_name="Framing",
            vendor_name="Acme",
            contract_amount=6200,
            project_id="S0014",
        )
        self.assertEqual(cid1, cid2)
        self.assertEqual(len(self.dao.list_contracts("local")), 1)

    def test_edit_contract_keeps_same_id_frozen(self):
        # 编辑(回传原 id)→ 号冻结、原地更新金额, 不新增行(引用不断链)。
        cid = self.dao.upsert_contract(
            "local",
            contract_name="Framing",
            vendor_name="Acme",
            contract_amount=6200,
            project_id="S0014",
        )
        cid2 = self.dao.upsert_contract(
            "local",
            cid,
            contract_name="Framing",
            vendor_name="Acme",
            contract_amount=9999,
            project_id="S0014",
        )
        self.assertEqual(cid, cid2)
        rows = self.dao.list_contracts("local")
        self.assertEqual(len(rows), 1)
        self.assertEqual(float(rows[0]["contract_amount"]), 9999.0)

    def test_blank_contracts_each_get_unique_id(self):
        # 身份全空(新建空白合同)→ stable_id 返 "" → 走 uuid 护栏 → 两个空合同是两行, 不撞成一条。
        a = self.dao.upsert_contract("local", contract_name="")
        b = self.dao.upsert_contract("local", contract_name="")
        self.assertNotEqual(a, b)
        self.assertEqual(len(self.dao.list_contracts("local")), 2)

    def test_different_amount_is_different_contract(self):
        # owner 口径: 金额不同 = 另一份合同 → 不同 id → 两行(保守, 绝不误并不同合同)。
        a = self.dao.upsert_contract(
            "local", contract_name="Framing", vendor_name="Acme", contract_amount=6200
        )
        b = self.dao.upsert_contract(
            "local", contract_name="Framing", vendor_name="Acme", contract_amount=8000
        )
        self.assertNotEqual(a, b)
        self.assertEqual(len(self.dao.list_contracts("local")), 2)


class ContractLinkColumnsTest(unittest.TestCase):
    """预览链接/下载链接两列(owner 2026-06-27·D4 有值更新/空白保留)。"""

    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = open_db(self.db_path)
        self.dao = ContractLedgerDAO(self.db)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.db.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + suffix)
                except FileNotFoundError:
                    pass

    def _row(self, cid):
        return self.db.fetchone(
            "SELECT preview_url, download_url, revision FROM cloud_contract_ledger WHERE id=?",
            (cid,),
        )

    def test_columns_exist(self):
        cols = set(self.db._table_columns("cloud_contract_ledger"))
        self.assertIn("preview_url", cols)
        self.assertIn("download_url", cols)

    def test_new_contract_stores_links(self):
        cid = self.dao.upsert_contract(
            "local",
            contract_name="A",
            vendor_name="V",
            contract_amount=100.0,
            project_id="P1",
            preview_url="http://prev/1",
            download_url="http://dl/1",
        )
        r = self._row(cid)
        self.assertEqual(r["preview_url"], "http://prev/1")
        self.assertEqual(r["download_url"], "http://dl/1")

    def test_blank_import_keeps_existing(self):
        """D4 空白保留: 重导链接列留空 → 绝不清空已有链接。"""
        cid = self.dao.upsert_contract(
            "local",
            contract_name="A",
            vendor_name="V",
            contract_amount=100.0,
            project_id="P1",
            preview_url="http://prev/1",
            download_url="http://dl/1",
        )
        r1 = self._row(cid)
        # 同一合同重导(链接留空), 其它字段不变。
        self.dao.upsert_contract(
            "local",
            contract_id=cid,
            contract_name="A",
            vendor_name="V",
            contract_amount=100.0,
            project_id="P1",
            preview_url="",
            download_url="",
        )
        r2 = self._row(cid)
        self.assertEqual(r2["preview_url"], "http://prev/1", "空白导入不应清空预览链接")
        self.assertEqual(r2["download_url"], "http://dl/1")
        self.assertEqual(r2["revision"], r1["revision"], "★全等(链接留空=保留)应 no-op 不写")

    def test_nonblank_import_updates(self):
        """D4 有值更新: 新表格链接非空 → 覆盖已有。"""
        cid = self.dao.upsert_contract(
            "local",
            contract_name="A",
            vendor_name="V",
            contract_amount=100.0,
            project_id="P1",
            preview_url="http://prev/1",
        )
        r1 = self._row(cid)
        self.dao.upsert_contract(
            "local",
            contract_id=cid,
            contract_name="A",
            vendor_name="V",
            contract_amount=100.0,
            project_id="P1",
            preview_url="http://prev/2",
        )
        r2 = self._row(cid)
        self.assertEqual(r2["preview_url"], "http://prev/2")
        self.assertEqual(r2["revision"], r1["revision"] + 1, "真改链接应写库+revision+1")

    def test_only_link_change_empty_to_value_writes(self):
        """老合同无链接(空) → 重导补上链接(空→非空)确实写库。"""
        cid = self.dao.upsert_contract(
            "local",
            contract_name="A",
            vendor_name="V",
            contract_amount=100.0,
            project_id="P1",
        )
        r1 = self._row(cid)
        self.assertIn(r1["preview_url"], (None, ""))
        self.dao.upsert_contract(
            "local",
            contract_id=cid,
            contract_name="A",
            vendor_name="V",
            contract_amount=100.0,
            project_id="P1",
            download_url="http://dl/new",
        )
        r2 = self._row(cid)
        self.assertEqual(r2["download_url"], "http://dl/new")
        self.assertEqual(r2["revision"], r1["revision"] + 1)

    def test_build_rows_shows_link_columns(self):
        """台账视角首行渲染出预览/下载链接两只读列(presenter 接线)。"""
        from costflow.views.presenter import build_contract_ledger_rows

        cid = self.dao.upsert_contract(
            "local",
            contract_name="A",
            vendor_name="V",
            contract_amount=100.0,
            project_id="P1",
            preview_url="http://prev/1",
            download_url="http://dl/1",
        )
        self.dao.upsert_line(
            "local", cid, scope_cost_code="03-31-0010", split_amount=100.0, project_id="P1"
        )
        rows = build_contract_ledger_rows(self.db)
        self.assertEqual(rows[0].cells.get("led_preview_link"), "http://prev/1")
        self.assertEqual(rows[0].cells.get("led_download_link"), "http://dl/1")
        # 老合同无链接 → 两列空字符串(不崩)。
        cid2 = self.dao.upsert_contract(
            "local", contract_name="B", contract_amount=5.0, project_id="P1"
        )
        self.dao.upsert_line(
            "local", cid2, scope_cost_code="03-31-0010", split_amount=5.0, project_id="P1"
        )
        rows2 = build_contract_ledger_rows(self.db)
        for r in rows2:
            self.assertIn("led_preview_link", r.cells)


if __name__ == "__main__":
    unittest.main()

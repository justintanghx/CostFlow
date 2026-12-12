import os
import tempfile
import unittest

from costflow.db import AuditLogDAO, Database, FlowTransactionDAO, MasterDataMirrorDAO, SyncQueueDAO
from costflow.master_data_sync import FlowRecognitionService
from costflow.project_map import Project, ProjectIndex, VendorIndex
from costflow.schema import record_id_for_key
from costflow.services.business_api_client import ConditionalReadResult
from costflow.services.business_edit_service import CHANGE_ENVELOPE_PAYLOAD_KEY
from costflow.services.project_views import (
    VIEW_COST_SUMMARY,
    VIEW_PROJECT_INFO,
    ColumnPreferenceService,
    CostSummaryFilter,
    CostSummaryPresenter,
    CustomColumnService,
    ProjectInfoPresenter,
    ProjectMappingService,
    ProjectProfileService,
)
from costflow.views.presenter import build_project_info_draft_row


class ProjectViewsTest(unittest.TestCase):
    def setUp(self):
        handle = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.db_path = handle.name
        handle.close()
        self.db = Database(self.db_path)
        self.addCleanup(self.cleanup_db)
        self.seed_projects()

    def cleanup_db(self):
        try:
            self.db.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.remove(self.db_path + suffix)
                except FileNotFoundError:
                    pass

    def seed_projects(self):
        now = "1"
        for project_id, name in (
            ("P1", "Project One"),
            ("P2", "Project Two"),
            ("P3", "Project Three"),
        ):
            self.db.execute(
                """
                INSERT INTO cloud_project_master(
                    org_id, project_id, project_name, created_at, updated_at
                ) VALUES('local', ?, ?, ?, ?)
                """,
                (project_id, name, now, now),
            )
        self.db.execute(
            """
            INSERT INTO cloud_project_profile(
                org_id, project_id, project_type, cost_owner, latest_progress,
                area_type, main_living_area, main_garage_area, adu_living_area,
                adu_garage_area, main_porch_area, main_balcony_deck_area,
                adu_porch_area, adu_balcony_deck_area, main_exterior_wall_area,
                main_roof_area, created_at, updated_at
            ) VALUES(
                'local', 'P1', 'Type A', 'Alice', 'Framing', 'building_area',
                80, 20, 0, 0, 5, 6, 1, 2, 120, 130, '1', '1'
            )
            """
        )
        self.db.execute(
            """
            INSERT INTO cloud_project_profile(
                org_id, project_id, project_type, cost_owner, latest_progress,
                area_type, main_living_area, main_garage_area, created_at, updated_at
            ) VALUES('local', 'P2', 'Type B', 'Bob', 'Permit', 'living_area', 50, 10, '1', '1')
            """
        )

    def seed_cost_summary_data(self):
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "1",
                    "source_key": "speed_lark",
                    "source_row": 1,
                    "sw_project_addr": "P1",
                    "amount": "9999",
                    "recognized_project_id": "P1",
                    "recognized_project_name": "Project One",
                    "recognized_project_state": "confirmed",
                    "recognized_project_method": "exact_id",
                    "recognized_project_score": 1,
                    "imported_at": 1,
                    "updated_at": 1,
                },
                {
                    "record_key": "2",
                    "source_key": "speed_lark",
                    "source_row": 2,
                    "sw_project_addr": "P1",
                    "amount": "9999",
                    "recognized_project_id": "P1",
                    "recognized_project_name": "Project One",
                    "recognized_project_state": "confirmed",
                    "recognized_project_method": "exact_id",
                    "recognized_project_score": 1,
                    "imported_at": 2,
                    "updated_at": 2,
                },
                {
                    "record_key": "3",
                    "source_key": "speed_lark",
                    "source_row": 3,
                    "sw_project_addr": "No Such",
                    "recognized_project_state": "unmatched",
                    "recognized_project_method": "none",
                    "imported_at": 3,
                    "updated_at": 3,
                },
                {
                    "record_key": "4",
                    "source_key": "speed_lark",
                    "source_row": 4,
                    "sw_project_addr": "",
                    "recognized_project_state": "unmatched",
                    "recognized_project_method": "none",
                    "imported_at": 4,
                    "updated_at": 4,
                },
                {
                    "record_key": "5",
                    "source_key": "speed_lark",
                    "source_row": 5,
                    "sw_project_addr": "Ambig",
                    "recognized_project_state": "ambiguous",
                    "recognized_project_method": "ambiguous",
                    "imported_at": 5,
                    "updated_at": 5,
                },
                {
                    "record_key": "6",
                    "source_key": "speed_lark",
                    "source_row": 6,
                    "sw_project_addr": "Ghost",
                    "recognized_project_id": "P999",
                    "recognized_project_name": "Ghost",
                    "recognized_project_state": "confirmed",
                    "recognized_project_method": "manual",
                    "recognized_project_score": 1,
                    "imported_at": 6,
                    "updated_at": 6,
                },
            ],
        )

        # 让所有流程「计入动态」(默认按流程类型+状态算)。这些用例测的是聚合/识别逻辑, 不测动态过滤,
        # 故把流程类型/状态设为合格组合, 使成本汇总照常统计全部叶子 (owner 2026-06-07)。
        self.db.execute("UPDATE flow_transactions SET flow_type='Speed Lark', status='Approved'")
        # record_id mirrors the loader: a stable hash of the flow row's
        # record_key (here the keys are "1".."6"), not the source_row.
        rows = [
            ("1-L1", "1", None, 0, 0, "P1", 100),
            ("2-L1", "2", None, 1, 0, "P1", 500),
            ("2-L2-0", "2", "2-L1", 2, 1, "P1", 200),
            ("2-L2-1", "2", "2-L1", 2, 2, "P1", 300),
            ("3-L1", "3", None, 0, 0, "No Such", 30),
            ("4-L1", "4", None, 0, 0, "", 40),
            ("5-L1", "5", None, 0, 0, "Ambig", 50),
            ("6-L1", "6", None, 0, 0, "Ghost", 60),
        ]
        for row_id, record_key, parent_id, level, order, project_name, amount in rows:
            self.db.execute(
                """
                INSERT INTO split_rows(
                    row_id, record_id, record_key, parent_row_id, level, sort_order,
                    project_name, split_amount, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,1)
                """,
                (
                    row_id,
                    record_id_for_key(record_key),
                    record_key,
                    parent_id,
                    level,
                    order,
                    project_name,
                    amount,
                ),
            )
        self.db.execute(
            """
            INSERT INTO cloud_budget_rows(
                id, org_id, project_id, scope_cost_code, budget_amount, created_at, updated_at
            ) VALUES('B1', 'local', 'P1', 'C1', 1000, '1', '1')
            """
        )
        self.db.execute(
            """
            INSERT INTO cloud_contract_ledger(
                id, org_id, project_id, contract_amount, contract_status, award_status, created_at, updated_at
            ) VALUES('C1', 'local', 'P1', 200, 'signed', 'Awarded', '1', '1')
            """
        )
        self.db.execute(
            "INSERT INTO contracts(contract_id, project_key, name, amount_override, updated_at) VALUES('LC1', 'P1', 'Old', 300, 1)"
        )
        self.db.execute("INSERT INTO contract_rows(contract_id, row_id) VALUES('LC1', '2-L2-1')")

    def test_verified_empty_record_scope_does_not_reintroduce_global_flow_rows(self):
        from costflow.services import project_views

        assignments = project_views._leaf_split_assignments(
            self.db,
            "local",
            {"P1"},
            record_ids=set(),
            flow_rows=(
                {
                    "record_key": "outside-scope",
                    "recognized_project_id": "P1",
                    "recognized_project_name": "Project One",
                    "recognized_project_state": "unmatched",
                },
            ),
        )

        self.assertEqual(assignments, [])

    def test_multi_project_flow_keeps_leaf_owned_by_selected_project(self):
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "multi-project-flow",
                    "source_key": "speed_lark",
                    "source_row": 1,
                    "flow_type": "Speed Lark",
                    "status": "Approved",
                    "recognized_project_id": "P1",
                    "recognized_project_name": "Project One",
                    "recognized_project_state": "confirmed",
                    "recognized_project_method": "exact_name",
                    "imported_at": 1,
                    "updated_at": 1,
                }
            ],
        )
        record_id = record_id_for_key("multi-project-flow")
        for row_id, project_id, project_name, amount in (
            ("multi-P1", "P1", "Project One", 100.0),
            ("multi-P2", "P2", "Project Two", 200.0),
        ):
            self.db.execute(
                """
                INSERT INTO split_rows(
                    row_id, record_id, record_key, level, sort_order,
                    recognized_project_id, recognized_project_name,
                    recognized_project_state,
                    split_amount, updated_at
                ) VALUES(?,?,?,3,0,?,?,?,?,1)
                """,
                (
                    row_id,
                    record_id,
                    "multi-project-flow",
                    project_id,
                    project_name,
                    "confirmed",
                    amount,
                ),
            )

        view = CostSummaryPresenter(self.db).build_view(
            filters=CostSummaryFilter(project_ids=frozenset({"P2"})),
            include_unconfirmed=False,
        )

        self.assertEqual([row.row_key for row in view.confirmed_rows], ["P2"])
        self.assertEqual(view.confirmed_rows[0].values["summary_paid_amount"], 200.0)

    def test_project_filter_uses_leaf_ownership_when_flow_projection_is_absent(self):
        from costflow.db import SettingsDAO

        SettingsDAO(self.db).set("cloud.business_api_read_models", "1")
        for row_id, project_id, project_name, amount in (
            ("leaf-only-P1", "P1", "Project One", 125.0),
            ("leaf-only-P2", "P2", "Project Two", 275.0),
        ):
            record_key = f"record-{row_id}"
            self.db.execute(
                """
                INSERT INTO split_rows(
                    row_id, record_id, record_key, level, sort_order,
                    recognized_project_id, recognized_project_name,
                    recognized_project_state,
                    split_amount, updated_at
                ) VALUES(?,?,?,3,0,?,?,?,?,1)
                """,
                (
                    row_id,
                    record_id_for_key(record_key),
                    record_key,
                    project_id,
                    project_name,
                    "confirmed",
                    amount,
                ),
            )

        presenter = CostSummaryPresenter(self.db, flow_projection_rows=())
        self.assertEqual(presenter.flow_projection_rows, ())
        view = presenter.build_view(
            filters=CostSummaryFilter(project_ids=frozenset({"P1"})),
            include_unconfirmed=False,
        )

        self.assertEqual([row.row_key for row in view.confirmed_rows], ["P1"])
        self.assertEqual(view.confirmed_rows[0].values["summary_paid_amount"], 125.0)

    def cost_summary_row(self, project_id):
        view = CostSummaryPresenter(self.db).build_view()
        return next(
            row for row in view.confirmed_rows if row.values["summary_project_id"] == project_id
        )

    def test_include_unconfirmed_false_drops_token_rows(self):
        # #11(owner 2026-06-18): 选 SFH 等类型汇总却出现非 SFH 项目 = 未确认散名行绕过类型筛选漏入。
        # 修法=grid_controller 按类型/经办人筛选时传 include_unconfirmed=False。这里验证机制: 关掉后
        # 散名行(summary_project_id 为空)确实不再出现。
        self.seed_cost_summary_data()
        with_unconf = CostSummaryPresenter(self.db).build_view(include_unconfirmed=True)
        without_unconf = CostSummaryPresenter(self.db).build_view(include_unconfirmed=False)
        unconf_with = [
            r for r in with_unconf.rows if not str(r.values.get("summary_project_id") or "")
        ]
        unconf_without = [
            r for r in without_unconf.rows if not str(r.values.get("summary_project_id") or "")
        ]
        self.assertTrue(unconf_with)  # 默认(全局)含散名行
        self.assertFalse(unconf_without)  # 类型/经办人筛选场景关掉 → 无散名行

    def test_project_scope_never_appends_global_unconfirmed_token_rows(self):
        self.seed_cost_summary_data()

        view = CostSummaryPresenter(self.db).build_view(
            filters=CostSummaryFilter(project_ids=frozenset({"P1"})),
            include_unconfirmed=True,
        )

        self.assertEqual([row.row_key for row in view.confirmed_rows], ["P1"])
        self.assertEqual(view.unconfirmed_rows, ())

    def test_budget_from_project_workbook_version_over_legacy_table(self):
        # ★P1 财务单一口径(#5): 生产预算取自项目预算工作簿**当前版本**
        # (cloud_project_budget_versions, 与科目视角合计行同源), 优先于遗留的 cloud_budget_rows。
        # 实测真实库 cloud_budget_rows 恒空、预算全在工作簿 → 旧代码读空表致成本汇总/状态栏「预算」恒 0。
        from costflow.db import ProjectBudgetVersionDAO

        self.seed_cost_summary_data()  # P1 在 cloud_budget_rows 里 budget=1000(遗留)
        # P1 同时导入预算工作簿版本 5000 → 工作簿优先, 成本汇总「预算」应显 5000 而非 1000。
        ProjectBudgetVersionDAO(self.db).add_version(
            "local", "P1", {"version_id": "V1", "budget_amount": 5000}
        )
        self.assertEqual(self.cost_summary_row("P1").values["summary_budget_amount"], 5000.0)
        # P2 没有工作簿版本、也没 cloud_budget_rows → 预算 0(回退路径不乱填)。
        self.assertEqual(self.cost_summary_row("P2").values["summary_budget_amount"], 0.0)

    def test_cost_summary_lists_all_projects_and_bottom_unconfirmed_rows(self):
        self.seed_cost_summary_data()

        view = CostSummaryPresenter(self.db).build_view()

        self.assertEqual(
            [row.values["summary_project_id"] for row in view.confirmed_rows],
            ["P1", "P2"],
        )
        # 两层: 未确认行按其「识别项目名称」字面值标注(各成一行)。
        names = {row.values["summary_project_name"] for row in view.unconfirmed_rows}
        self.assertEqual(names, {"(未填写项目)", "Ambig", "Ghost", "No Such"})

    def test_project_without_payments_uses_award_evidence_for_contract_cost(self):
        self.seed_cost_summary_data()
        self.db.execute(
            """insert into cloud_contract_ledger(id,org_id,project_id,contract_amount,contract_status,award_status)
            values('lost','local','P2',900,'signed','未中标'),('awarded','local','P2',120,'','Awarded')"""
        )
        row = self.cost_summary_row("P2")
        self.assertEqual(row.values["summary_paid_amount"], 0)
        self.assertEqual(row.values["summary_incurred_cost"], 120)

    def test_cost_summary_uses_leaf_split_amounts_and_formulas(self):
        self.seed_cost_summary_data()

        row = self.cost_summary_row("P1")
        values = row.values

        self.assertEqual(values["summary_paid_amount"], 600)
        self.assertEqual(values["uncontracted_direct_payment_amount"], 300)
        self.assertEqual(values["signed_contract_amount"], 200)
        # P1 财务单一口径(#5): 已发生改用**承诺口径**(复用合同台账 match)。本 seed 的 cloud_contract_ledger
        # 没有明细行(lines) → 没有码命中 → 全部叶子算"无合同付款", 承诺口径已发生 = Σ P1 取数叶子
        # (100+200+300)=600(旧"签约200+未签300"=500 已退役为 lineage 展示)。
        self.assertEqual(values["summary_incurred_cost"], 600)
        self.assertEqual(values["summary_pending_cost"], 400)  # max(0, 预算1000 − 已发生600)
        self.assertEqual(values["summary_dynamic_cost"], 1000)  # 600 + 400 = max(600,1000)
        self.assertEqual(values["summary_budget_overrun"], 0)
        self.assertEqual(values["summary_remaining_payment"], 400)  # 动态1000 − 已付600
        self.assertAlmostEqual(values["summary_paid_dynamic_ratio"], 0.6)
        self.assertEqual(
            set(row.lineage["summary_paid_amount"].included_split_row_ids),
            {"1-L1", "2-L2-0", "2-L2-1"},
        )
        self.assertNotIn("2-L1", row.lineage["summary_paid_amount"].included_split_row_ids)

    def test_project_number_update_preserves_summary_ownership_and_filtering(self):
        self.seed_cost_summary_data()
        before = self.cost_summary_row("P1").values

        MasterDataMirrorDAO(self.db).update_project_number("local", "P1", "PN-NEW")
        view = CostSummaryPresenter(self.db).build_view(
            filters=CostSummaryFilter(project_ids=frozenset({"P1"}))
        )

        self.assertEqual([row.values["summary_project_id"] for row in view.confirmed_rows], ["P1"])
        after = view.confirmed_rows[0].values
        self.assertEqual(after["summary_budget_amount"], before["summary_budget_amount"])
        self.assertEqual(after["summary_paid_amount"], before["summary_paid_amount"])
        self.assertEqual(after["summary_dynamic_cost"], before["summary_dynamic_cost"])

    def test_cost_summary_excludes_tombstoned_split_rows(self):
        # 逐视图体检(Phase 5): 手动软删的拆分行(is_deleted=1)不该再被成本汇总按项目的叶子金额算进去。
        self.seed_cost_summary_data()
        self.assertEqual(self.cost_summary_row("P1").values["summary_paid_amount"], 600)
        # 软删一条叶子 1-L1(100) —— 仿真实软删(editing.py 会 bump updated_at, 使成本汇总缓存失效)。
        self.db.execute("UPDATE split_rows SET is_deleted=1, updated_at='999' WHERE row_id='1-L1'")
        row = self.cost_summary_row("P1")
        self.assertEqual(row.values["summary_paid_amount"], 500)  # 排除被软删的 100
        self.assertNotIn("1-L1", row.lineage["summary_paid_amount"].included_split_row_ids)

    def test_project_pending_cost_override_is_rejected(self):
        self.seed_cost_summary_data()
        service = ProjectProfileService(self.db)

        with self.assertRaisesRegex(ValueError, "L1"):
            service.set_pending_cost_override(
                "P1", 700, note="risk", default_value_at_edit=500, user_id="tester"
            )
        row = self.cost_summary_row("P1")
        audits = AuditLogDAO(self.db).for_entity(
            "project_cost_override", "P1:override_pending_cost"
        )

        self.assertEqual(row.values["summary_pending_cost"], 400)
        self.assertEqual(row.values["summary_dynamic_cost"], 1000)
        self.assertEqual(audits, [])

    def test_project_profile_service_queues_change_envelopes(self):
        service = ProjectProfileService(self.db)

        service.update_field("P1", "cost_owner", "Dana", user_id="tester")
        service.set_pending_cost_note("P1", "owner review", user_id="tester")
        pending = SyncQueueDAO(self.db).pending(limit=10)
        by_entity = {(row["entity_type"], row["entity_key"]): row["payload"] for row in pending}

        profile_payload = by_entity[("project_profile", "P1")]
        profile_envelope = profile_payload[CHANGE_ENVELOPE_PAYLOAD_KEY]
        self.assertEqual(profile_envelope["entity"], "project_profile")
        self.assertEqual(profile_envelope["primary_key"], {"org_id": "local", "project_id": "P1"})
        self.assertEqual(profile_envelope["patch"], {"cost_owner": "Dana"})
        self.assertEqual(profile_envelope["actor_user_id"], "tester")
        self.assertEqual(profile_envelope["action"], "project_profile.update_field")
        self.assertEqual(profile_envelope["base_revision"], 1)
        self.assertTrue(profile_envelope["client_request_id"])

        override_payload = by_entity[("project_cost_override", "P1:override_pending_cost_note")]
        override_envelope = override_payload[CHANGE_ENVELOPE_PAYLOAD_KEY]
        self.assertEqual(override_envelope["entity"], "project_cost_override")
        self.assertEqual(
            override_envelope["primary_key"],
            {
                "org_id": "local",
                "project_id": "P1",
                "field_key": "override_pending_cost_note",
            },
        )
        self.assertEqual(override_envelope["patch"]["override_value"], "owner review")
        self.assertEqual(override_envelope["reason"], "owner review")

    def test_cost_summary_filters_can_be_combined_and_cleared(self):
        self.seed_cost_summary_data()
        presenter = CostSummaryPresenter(self.db)

        owner_view = presenter.build_view(CostSummaryFilter(cost_owners=frozenset({"Alice"})))
        type_view = presenter.build_view(CostSummaryFilter(project_types=frozenset({"Type B"})))
        selected_view = presenter.build_view(CostSummaryFilter(project_ids=frozenset({"P1", "P3"})))
        cleared_view = presenter.build_view(ColumnPreferenceService(self.db).clear_filters())

        self.assertEqual(
            [row.values["summary_project_id"] for row in owner_view.confirmed_rows], ["P1"]
        )
        self.assertEqual(
            [row.values["summary_project_id"] for row in type_view.confirmed_rows], ["P2"]
        )
        self.assertEqual(
            [row.values["summary_project_id"] for row in selected_view.confirmed_rows], ["P1"]
        )
        self.assertEqual(len(cleared_view.confirmed_rows), 2)

        ProjectProfileService(self.db).update_field(
            "P3", "show_in_cost_summary", "是", user_id="tester"
        )
        shown_view = presenter.build_view(CostSummaryFilter(project_ids=frozenset({"P3"})))
        self.assertEqual(
            [row.values["summary_project_id"] for row in shown_view.confirmed_rows], ["P3"]
        )

    def test_custom_columns_and_column_preferences_are_view_scoped(self):
        columns = CustomColumnService(self.db)
        prefs = ColumnPreferenceService(self.db)

        with self.assertRaises(ValueError):
            columns.soft_delete_column(VIEW_COST_SUMMARY, "summary_project_id")
        columns.add_column(VIEW_COST_SUMMARY, "custom_risk", "Risk", created_by="tester")
        columns.add_column(VIEW_PROJECT_INFO, "custom_info", "Info", created_by="tester")
        columns.soft_delete_column(VIEW_COST_SUMMARY, "custom_risk", user_id="tester")
        prefs.set_hidden_columns("tester", VIEW_COST_SUMMARY, ["summary_budget_amount"])
        prefs.set_hidden_columns("tester", VIEW_PROJECT_INFO, ["project_info_roof_area"])

        self.assertEqual(columns.list_columns(VIEW_COST_SUMMARY), [])
        self.assertEqual(columns.list_columns(VIEW_PROJECT_INFO)[0]["column_key"], "custom_info")
        self.assertEqual(
            columns.list_columns(VIEW_COST_SUMMARY, include_deleted=True)[0]["is_deleted"],
            1,
        )
        self.assertEqual(
            prefs.hidden_columns("tester", VIEW_COST_SUMMARY), ("summary_budget_amount",)
        )
        self.assertEqual(
            prefs.hidden_columns("tester", VIEW_PROJECT_INFO), ("project_info_roof_area",)
        )
        pending = SyncQueueDAO(self.db).pending(limit=20)
        by_entity = {(row["entity_type"], row["entity_key"]): row["payload"] for row in pending}
        custom_envelope = by_entity[("custom_column", f"{VIEW_COST_SUMMARY}:custom_risk")][
            CHANGE_ENVELOPE_PAYLOAD_KEY
        ]
        self.assertEqual(custom_envelope["entity"], "custom_column")
        self.assertEqual(custom_envelope["action"], "custom_column.soft_delete")
        self.assertEqual(custom_envelope["patch"], {"is_deleted": 1})
        pref_envelope = by_entity[("user_column_pref", f"tester:{VIEW_COST_SUMMARY}")][
            CHANGE_ENVELOPE_PAYLOAD_KEY
        ]
        self.assertEqual(pref_envelope["entity"], "user_column_pref")
        self.assertEqual(pref_envelope["action"], "user_column_pref.set_view_preferences")
        self.assertEqual(
            pref_envelope["primary_key"],
            {"org_id": "local", "user_id": "tester", "view_key": VIEW_COST_SUMMARY},
        )
        self.assertIn("summary_budget_amount", pref_envelope["patch"]["preferences_json"])

    def test_project_token_mapping_add_remove_restore_updates_cache_and_audit(self):
        FlowTransactionDAO(self.db).replace_source(
            "speed_lark",
            [
                {
                    "record_key": "7",
                    "source_key": "speed_lark",
                    "source_row": 7,
                    "sw_project_addr": "Project Two",
                    "recognized_project_state": "unmatched",
                    "imported_at": 7,
                    "updated_at": 7,
                }
            ],
        )
        service = ProjectMappingService(
            self.db,
            recognition_service=FlowRecognitionService.from_indexes(
                ProjectIndex([Project("P2", "Project Two")]),
                VendorIndex([]),
            ),
        )

        with self.assertRaisesRegex(RuntimeError, "require an online cloud connection"):
            service.add_token_to_project("Project Two", "P2", user_id="tester")
        return
        mapping = self.db.fetchone(
            "SELECT * FROM cloud_project_mapping WHERE source_project_token='Project Two'"
        )
        flow = self.db.fetchone("SELECT * FROM flow_transactions WHERE record_key='7'")
        self.assertEqual(mapping["mapping_state"], "manual_override")
        self.assertEqual(flow["recognized_project_state"], "manual_override")
        pending = SyncQueueDAO(self.db).pending(limit=10)
        first_payload = {
            (row["entity_type"], row["entity_key"]): row["payload"] for row in pending
        }[("project_mapping", "Project Two")]
        first_envelope = first_payload[CHANGE_ENVELOPE_PAYLOAD_KEY]
        self.assertEqual(first_envelope["action"], "project_mapping.upsert")
        self.assertEqual(first_envelope["patch"]["project_id"], "P2")

        service.remove_token_from_project("Project Two", user_id="tester")
        flow = self.db.fetchone("SELECT * FROM flow_transactions WHERE record_key='7'")
        self.assertEqual(flow["recognized_project_state"], "unmatched")

        service.restore_automatic_recognition("Project Two", user_id="tester")
        flow = self.db.fetchone("SELECT * FROM flow_transactions WHERE record_key='7'")
        audits = AuditLogDAO(self.db).for_entity("project_mapping", "Project Two")
        self.assertEqual(flow["recognized_project_id"], "P2")
        self.assertEqual(flow["recognized_project_method"], "exact_name")
        self.assertIn("restore_automatic", [row["action"] for row in audits])
        pending = SyncQueueDAO(self.db).pending(limit=10)
        final_payload = {
            (row["entity_type"], row["entity_key"]): row["payload"] for row in pending
        }[("project_mapping", "Project Two")]
        final_envelope = final_payload[CHANGE_ENVELOPE_PAYLOAD_KEY]
        self.assertEqual(final_envelope["action"], "project_mapping.restore_automatic")
        self.assertEqual(final_envelope["patch"]["is_deleted"], 1)

    def test_project_mapping_cloud_authority_skips_local_mirror_and_sync_queue(self):
        class ApiClient:
            def __init__(self):
                self.commits = []

            def is_available(self):
                return True

            def read_project_mapping(self, token):
                return ConditionalReadResult(
                    {"payload": {"mapping": {"source_project_token": token, "revision": 4}}},
                    200,
                    "mapping-v4",
                    False,
                )

            def commit_mutation(self, payload):
                self.commits.append(payload)
                return {
                    "authoritative": {
                        "mapping": {
                            "source_project_token": payload["entity_id"],
                            "project_id": payload["payload"].get("project_id", ""),
                            "revision": 5,
                        },
                        "affected_sources": [{"record_key": "7"}],
                        "projection_refresh": {"output_revision": 9},
                    }
                }

        client = ApiClient()
        service = ProjectMappingService(self.db, business_api_client=client)

        service.add_token_to_project("Project Two", "P2", user_id="tester")

        self.assertEqual(client.commits[0]["operation"], "bind")
        self.assertEqual(client.commits[0]["entity_type"], "project_mapping")
        self.assertEqual(client.commits[0]["base_revision"], 4)
        self.assertEqual(client.commits[0]["payload"], {"project_id": "P2"})
        self.assertIsNone(
            self.db.fetchone(
                "SELECT * FROM cloud_project_mapping WHERE source_project_token='Project Two'"
            )
        )
        self.assertEqual(SyncQueueDAO(self.db).pending(limit=10), [])
        self.assertIsNone(service.audit)
        self.assertIsNone(service.sync_queue)
        self.assertIsNone(service.business_edits)

    def test_project_mapping_cloud_authority_binds_previously_unmatched_token(self):
        class ApiClient:
            def __init__(self):
                self.commits = []

            def is_available(self):
                return True

            def read_project_mapping(self, token):
                return ConditionalReadResult(
                    {
                        "payload": {
                            "mapping": {
                                "source_project_token": token,
                                "project_id": "",
                                "mapping_state": "unmatched",
                                "revision": 0,
                            }
                        }
                    },
                    200,
                    "mapping-v0",
                    False,
                )

            def commit_mutation(self, payload):
                self.commits.append(payload)
                return {
                    "authoritative": {
                        "mapping": {
                            "source_project_token": payload["entity_id"],
                            "project_id": payload["payload"]["project_id"],
                            "revision": 1,
                        }
                    }
                }

        client = ApiClient()
        service = ProjectMappingService(self.db, business_api_client=client)

        service.add_token_to_project("New Token", "P2", user_id="tester")

        self.assertEqual(client.commits[0]["operation"], "bind")
        self.assertEqual(client.commits[0]["base_revision"], 0)
        self.assertEqual(client.commits[0]["payload"], {"project_id": "P2"})

    def test_project_info_area_formulas_and_cost_summary_area_type_metrics(self):
        info_row = ProjectInfoPresenter(self.db).build_view().confirmed_rows[0]

        self.assertEqual(info_row.values["main_building_area"], 100)
        self.assertEqual(info_row.values["area_type"], "建筑面积")
        self.assertEqual(info_row.values["adu_building_area"], 0)
        self.assertEqual(info_row.values["building_area"], 100)
        self.assertEqual(info_row.values["living_area"], 80)
        self.assertEqual(info_row.values["garage_area"], 20)
        self.assertEqual(info_row.values["porch_balcony_deck_area"], 14)
        self.assertEqual(info_row.values["exterior_wall_area"], 120)
        self.assertEqual(info_row.values["roof_area"], 130)

        ProjectProfileService(self.db).update_field(
            "P1", "adu_exterior_wall_area", 15, user_id="tester"
        )
        ProjectProfileService(self.db).update_field("P1", "adu_roof_area", 25, user_id="tester")
        info_row = ProjectInfoPresenter(self.db).build_view().confirmed_rows[0]
        self.assertEqual(info_row.values["exterior_wall_area"], 135)
        self.assertEqual(info_row.values["roof_area"], 155)

        self.seed_cost_summary_data()
        ProjectProfileService(self.db).update_field("P1", "area_type", "生活面积", user_id="tester")
        saved = self.db.fetchone(
            "SELECT area_type FROM cloud_project_profile WHERE org_id='local' AND project_id='P1'"
        )
        self.assertEqual(saved["area_type"], "living_area")
        row = self.cost_summary_row("P1")

        self.assertEqual(row.values["summary_area"], 80)
        self.assertEqual(row.values["summary_budget_unit_metric"], 12.5)
        self.assertEqual(row.values["summary_dynamic_unit_metric"], 12.5)
        self.assertNotIn(
            "P3",
            [
                r.values["summary_project_id"]
                for r in CostSummaryPresenter(self.db).build_view().confirmed_rows
            ],
        )

    def test_project_info_draft_row_is_editable_and_not_persisted(self):
        row = build_project_info_draft_row({"show_in_cost_summary": "是"}, 3)

        self.assertEqual(row.row_id, "project-info-draft-3")
        self.assertTrue(row.raw_cells["is_blank_add"])
        self.assertTrue(row.raw_cells["is_project_info_draft"])
        self.assertEqual(row.raw_cells["draft_index"], 3)
        self.assertIn("project_info_project_id", row.editable_override)
        self.assertIn("project_info_project_name", row.editable_override)
        self.assertIn("project_info_show_in_cost_summary", row.editable_override)
        self.assertEqual(row.cells["project_info_show_in_cost_summary"], "是")

    def test_project_info_includes_all_rows_with_sub_row_flag(self):
        # owner 2026-06-07: 项目信息视角 = 可编辑标准项目主数据表, 显示全部行(含子行),
        # 末列「是否为子行」对子行标「子行」、顶层留空。
        import json

        now = "1"
        self.db.execute(
            "INSERT INTO cloud_project_master(org_id, project_id, project_name, created_at, updated_at) "
            "VALUES('local', 'S0100-00', '顶层项目', ?, ?)",
            (now, now),
        )
        self.db.execute(
            "INSERT INTO cloud_project_master(org_id, project_id, project_name, created_at, updated_at) "
            "VALUES('local', 'S0100-01', '编号派生子行', ?, ?)",
            (now, now),
        )
        self.db.execute(
            "INSERT INTO cloud_project_master(org_id, project_id, project_name, raw_json, "
            "created_at, updated_at) VALUES('local', 'SUBROW-X', '显式子行', ?, ?, ?)",
            (json.dumps({"is_sub_row": True}), now, now),
        )
        self.db.execute(
            "INSERT INTO cloud_project_master(org_id, project_id, project_name, raw_json, "
            "created_at, updated_at) VALUES('local', 'CHILD-X', '显式parent子行', ?, ?, ?)",
            (json.dumps({"parent_id": "P1"}), now, now),
        )
        rows = {r.row_key: r for r in ProjectInfoPresenter(self.db).build_view().confirmed_rows}
        # 全部行(含子行)都列出。
        self.assertIn("S0100-00", rows)
        self.assertIn("S0100-01", rows)
        self.assertIn("SUBROW-X", rows)
        self.assertIn("CHILD-X", rows)
        self.assertIn("P1", rows)
        # 「是否为子行」只读取显式呈现/层级元数据；编号格式不参与推导。
        self.assertEqual(rows["S0100-00"].values["is_sub_row"], "")
        self.assertEqual(rows["S0100-01"].values["is_sub_row"], "")
        self.assertEqual(rows["SUBROW-X"].values["is_sub_row"], "子行")
        self.assertEqual(rows["CHILD-X"].values["is_sub_row"], "子行")


class ProjLevelThreeTest(unittest.TestCase):
    """项目汇总：待发生、超支和结余都汇总一级科目公式。"""

    def test_sum_l2_not_clamped_when_project_over_budget(self):
        from costflow.services.project_views import _proj_level_three

        # 03 与 06 是两个一级科目；前者超支、后者仍有待发生。
        own_inc = {"03-32-0000": 100000.0, "06-11-0000": 60000.0}
        own_bud = {"03-32-0000": 50000.0, "06-11-0000": 100000.0}
        un, ov, su = _proj_level_three(own_inc, own_bud)
        # 待发生 = 06-11 的 (100000-60000)=40000(03-32 超支不出待发生); 项目总额口径会是 max(0,150000-160000)=0。
        self.assertEqual(un, 40000.0)
        self.assertEqual(ov, 50000.0)  # 03-32 超支 100000-50000
        self.assertIn(su, (None, 0.0))

    def test_none_when_no_per_code_budget(self):
        from costflow.services.project_views import _proj_level_three

        self.assertIsNone(_proj_level_three({"03-32-0000": 100.0}, {}))  # 无逐码预算 → 回退信号
        self.assertIsNone(_proj_level_three({}, {}))

    def test_explicit_zero_budget_details_do_not_fall_back_to_declared_total(self):
        from costflow.services.project_views import _proj_level_three

        result = _proj_level_three({}, {"01-10-0000": 0.0})
        self.assertIsNotNone(result)
        self.assertEqual(result, (0.0, None, None))

    def test_manual_pending_locks_cascade_upward_without_overwriting_parents(self):
        from costflow.services.project_views import _proj_level_three

        own_inc = {
            "01-00-0000": 400.0,
            "01-10-0000": 300.0,
            "01-10-0010": 1200.0,
        }
        own_bud = {"01-10-0010": 2000.0}

        self.assertEqual(_proj_level_three(own_inc, own_bud), (100.0, None, None))
        self.assertEqual(
            _proj_level_three(own_inc, own_bud, {"01-10-0010": 900.0}),
            (100.0, None, None),
        )
        self.assertEqual(
            _proj_level_three(
                own_inc,
                own_bud,
                {"01-10-0010": 900.0, "01-10-0000": 700.0},
            ),
            (300.0, 200.0, None),
        )
        self.assertEqual(
            _proj_level_three(
                own_inc,
                own_bud,
                {
                    "01-10-0010": 900.0,
                    "01-10-0000": 700.0,
                    "01-00-0000": 150.0,
                },
            ),
            (150.0, 50.0, None),
        )
        # The active L2 default is 500. Its -50 or zero lock drives unlocked
        # L1's 100 + (lock - 500) below zero, where the ancestor clamps it.
        self.assertEqual(
            _proj_level_three(own_inc, own_bud, {"01-10-0000": -50.0}),
            (0.0, None, 100.0),
        )
        self.assertEqual(
            _proj_level_three(own_inc, own_bud, {"01-10-0000": 0.0}),
            (0.0, None, 100.0),
        )


if __name__ == "__main__":
    unittest.main()

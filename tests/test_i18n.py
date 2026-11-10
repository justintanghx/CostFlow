"""大改造III E 批: 界面中英切换核心(Qt 无关词条翻译器 + 词条表)。"""

import unittest
from unittest.mock import patch

from costflow.services.i18n import LANG_EN, LANG_ZH, Translator


class TranslatorTest(unittest.TestCase):
    def _tr(self):
        return Translator(
            {
                "view.flow": {"zh": "流程视角", "en": "Workflow"},
                "btn.only_zh": {"zh": "只有中文"},  # 迁移期缺 en
            },
            language=LANG_ZH,
        )

    def test_t_by_language(self):
        tr = self._tr()
        self.assertEqual(tr.t("view.flow"), "流程视角")
        tr.set_language(LANG_EN)
        self.assertEqual(tr.t("view.flow"), "Workflow")

    def test_missing_language_falls_back_to_other(self):
        tr = self._tr()
        tr.set_language(LANG_EN)
        # 缺 en → 回退 zh, 不空串。
        self.assertEqual(tr.t("btn.only_zh"), "只有中文")

    def test_unknown_key_returns_default_or_localized_safe_fallback(self):
        tr = self._tr()
        self.assertEqual(tr.t("nope"), "文案暂不可用")
        self.assertEqual(tr.t("nope", "缺省"), "缺省")
        tr.set_language("en")
        self.assertEqual(tr.t("still.missing"), "Text unavailable")
        self.assertEqual(
            tr.debug_snapshot(),
            {"missing_keys": ["nope", "still.missing"]},
        )

    def test_safe_error_detail_logs_raw_text_but_does_not_render_it(self):
        from costflow.services.i18n import current_language

        previous_language = current_language()
        from costflow.services.error_guard import safe_error_detail
        from costflow.services.i18n import set_language

        error = RuntimeError("secret backend response")
        with patch("costflow.services.error_guard.log_exception") as log:
            set_language("en")
            try:
                text = safe_error_detail(error, context="unit-test")
            finally:
                set_language(previous_language)
        self.assertIn("diagnostics ID", text)
        self.assertNotIn("secret backend response", text)
        log.assert_called_once()
        self.assertIs(log.call_args.args[0], error)

    def test_safe_error_message_sanitizes_legacy_error_placeholder(self):
        from costflow.services.i18n import current_language

        previous_language = current_language()
        from costflow.services.error_guard import safe_error_message
        from costflow.services.i18n import set_language

        error = RuntimeError("raw database response")
        with patch("costflow.services.error_guard.log_exception"):
            set_language("en")
            try:
                text = safe_error_message(
                    "common.delete_failed",
                    error,
                    context="unit-test-delete",
                )
            finally:
                set_language(previous_language)
        self.assertIn("Delete failed", text)
        self.assertIn("diagnostics ID", text)
        self.assertNotIn("raw database response", text)

    def test_toggle_and_invalid_language(self):
        tr = self._tr()
        self.assertEqual(tr.toggle(), LANG_EN)
        self.assertEqual(tr.toggle(), LANG_ZH)
        tr.set_language("fr")  # 非法 → 无操作(保持 zh)
        self.assertEqual(tr.language(), LANG_ZH)

    def test_listeners_fire_on_change_only(self):
        tr = self._tr()
        hits = []
        tr.add_listener(lambda: hits.append(1))
        tr.set_language(LANG_ZH)  # 同语言 → 不通知
        self.assertEqual(hits, [])
        tr.set_language(LANG_EN)  # 变 → 通知
        self.assertEqual(hits, [1])

    def test_remove_listener(self):
        tr = self._tr()
        hits = []
        cb = lambda: hits.append(1)  # noqa: E731
        tr.add_listener(cb)
        tr.remove_listener(cb)
        tr.remove_listener(cb)  # 再删不存在的不报错
        tr.set_language(LANG_EN)
        self.assertEqual(hits, [])

    def test_listener_exception_isolated(self):
        tr = self._tr()
        ok = []
        tr.add_listener(lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        tr.add_listener(lambda: ok.append(1))
        tr.set_language(LANG_EN)  # 第一个抛错不应阻断第二个
        self.assertEqual(ok, [1])

    def test_register_merges(self):
        tr = self._tr()
        tr.register({"view.flow": {"en": "Flow View"}, "new.key": {"zh": "新", "en": "New"}})
        tr.set_language(LANG_EN)
        self.assertEqual(tr.t("view.flow"), "Flow View")  # en 被覆盖
        self.assertEqual(tr.t("new.key"), "New")
        self.assertEqual(tr.t("view.flow", None), "Flow View")


class StringRegistryTest(unittest.TestCase):
    def test_registry_sections_have_no_conflicting_duplicate_keys(self):
        from costflow.i18n_strings import all_strings

        strings = all_strings()
        self.assertEqual(
            strings["view.off_process_cost"],
            {"zh": "无流程成本", "en": "Off-Process Cost"},
        )
        self.assertEqual(strings["view_subtitle.cost_code"]["zh"], "按科目代码的动态成本")
        self.assertEqual(strings["view_subtitle.cost_code_dict"]["zh"], "科目代码释义字典")

    def test_install_registers_view_names_into_singleton(self):
        import costflow.i18n_strings  # noqa: F401 — 导入即 install()
        from costflow.services.i18n import current_language, set_language, t

        self.addCleanup(set_language, current_language())
        set_language("zh")
        self.assertEqual(t("view.cost_report"), "成本报告")
        set_language("en")
        self.assertEqual(t("view.cost_report"), "Cost Report")
        self.assertEqual(t("view.flow"), "Workflow")

    def test_t_for_language_does_not_mutate_global_language(self):
        import costflow.i18n_strings  # noqa: F401
        from costflow.services.i18n import (
            current_language,
            set_language,
            t_for_language,
        )

        self.addCleanup(set_language, current_language())
        set_language("zh")
        self.assertEqual(current_language(), "zh")
        self.assertEqual(t_for_language("view.flow", "en"), "Workflow")
        self.assertEqual(current_language(), "zh")

    def test_all_grid_headers_and_presentation_contracts_resolve_stable_keys(self):
        import re

        import costflow.i18n_strings  # noqa: F401
        from costflow.services.i18n import t_for_language, translator
        from costflow.services.runtime_presentation import (
            VIEW_PRESENTATION_CONTRACTS,
            presentation_contract_payload,
        )
        from costflow.views.grid_columns import COLUMNS, GROUPS

        registry = translator()
        for column in COLUMNS:
            key = f"grid.column.{column.key}"
            self.assertTrue(registry.has(key), key)
            self.assertFalse(re.search(r"[\u4e00-\u9fff]", t_for_language(key, "en")), key)
        for group in GROUPS:
            key = f"grid.group.{group.group_id}"
            self.assertTrue(registry.has(key), key)
            self.assertFalse(re.search(r"[\u4e00-\u9fff]", t_for_language(key, "en")), key)
        for view_key, contract in VIEW_PRESENTATION_CONTRACTS.items():
            payload = presentation_contract_payload(view_key)
            self.assertTrue(registry.has(payload["title_key"]), view_key)
            self.assertEqual(
                set(payload["column_title_keys"]),
                set(payload["display_fields"]),
            )
            local_fields = set(contract.display_fields)
            wire_fields = set(payload["display_fields"])
            # Existing wire versions omit this already visible local column.
            # Verify both complete translation sets and the exact compatibility gap.
            self.assertEqual(wire_fields - local_fields, set(), view_key)
            self.assertEqual(
                local_fields - wire_fields,
                {"op_attributed_contract"} if view_key == "off_process_cost" else set(),
                view_key,
            )
            for field in contract.display_fields:
                key = f"column.{field}"
                self.assertTrue(registry.has(key), key)
            for key in payload["column_title_keys"].values():
                self.assertTrue(registry.has(key), key)

        dynamic_keys = {
            "view.data",
            "ui.chrome.project_info_columns",
            "menu.source_data.row",
            "menu.source_data.project",
            "menu.table.modify_details",
            "tb.master.add_project",
            "tb.master.delete_project",
            "tb.master.add_vendor",
            "tb.master.delete_vendor",
            "tb.master.add_cost_code",
            "tb.master.delete_cost_code",
            "tb.master.add_contract",
            "tb.master.delete_contract",
            "tb.master.add_off_process",
            "tb.master.delete_row",
            "tb.master.import_excel",
            "tb.master.import_project_vendor_tip",
            "tb.master.import_cost_code_dict",
            "tb.master.import_cost_code_dict_tip",
            "tb.master.import_contract_ledger",
            "tb.master.import_contract_ledger_tip",
            "tb.master.import_off_process",
            "tb.master.import_off_process_tip",
        }
        dynamic_keys.update(
            {
                f"dlg.table.{table}"
                for table in (
                    "cloud_project_profile",
                    "cloud_project_cost_overrides",
                    "cloud_project_mapping",
                    "cloud_project_master",
                    "cloud_vendor_master",
                    "cloud_vendor_mapping",
                    "cloud_cost_code_dict",
                    "cloud_custom_cell_values",
                    "cloud_contract_ledger",
                    "cloud_contract_ledger_lines",
                    "cloud_worker_master",
                    "cloud_permission_rules",
                    "split_rows",
                    "cell_state",
                )
            }
        )
        for key in dynamic_keys:
            self.assertTrue(registry.has(key), key)
            for language in ("zh", "en"):
                value = t_for_language(key, language)
                self.assertTrue(value, (key, language))
                self.assertNotEqual(value, key, (key, language))

    def test_recovery_dialog_keys_never_render_internal_identifiers(self):
        from costflow.i18n_strings import RECOVERY_DIALOG_STRINGS
        from costflow.services.i18n import t_for_language, translator

        registry = translator()
        self.assertEqual(len(RECOVERY_DIALOG_STRINGS), 124)
        for key in RECOVERY_DIALOG_STRINGS:
            self.assertTrue(registry.has(key), key)
            for language in ("zh", "en"):
                rendered = t_for_language(key, language)
                self.assertTrue(rendered, (key, language))
                self.assertNotEqual(rendered, key, (key, language))
                self.assertFalse(rendered.startswith("dlg."), (key, language, rendered))


class ExplicitPresentationKeyTest(unittest.TestCase):
    def test_login_dashboard_uses_explicit_bilingual_keys(self):
        from costflow.services.i18n import t_for_language
        from costflow.views.shell.sim_dashboard_panel import _CARDS

        expected_cards = {
            "login.dashboard.card.dynamic": ("动态成本", "Dynamic Cost"),
            "login.dashboard.card.monthly_payment": ("本月付款", "Paid This Month"),
            "login.dashboard.card.contracts": ("合同", "Contracts"),
            "login.dashboard.card.unit_cost": ("单方成本", "Cost per sq. ft."),
            "login.dashboard.card.cost_codes": ("成本科目", "Cost Codes"),
        }
        self.assertEqual(tuple(card[0] for card in _CARDS), tuple(expected_cards))
        for key, (zh, en) in expected_cards.items():
            self.assertEqual(t_for_language(key, "zh"), zh)
            self.assertEqual(t_for_language(key, "en"), en)

        expected_labels = {
            "login.dashboard.tagline": (
                "整理、分析和查看项目成本",
                "Organize, analyze, and review project costs",
            ),
            "login.dashboard.contract.signed": ("已签", "Signed"),
            "login.dashboard.contract.in_progress": ("进行中", "In progress"),
            "login.dashboard.contract.draft": ("草拟", "Draft"),
        }
        for key, (zh, en) in expected_labels.items():
            self.assertEqual(t_for_language(key, "zh"), zh)
            self.assertEqual(t_for_language(key, "en"), en)

        self.assertEqual(
            t_for_language("login.dashboard.delta_month", "zh").format(delta="5.6%"),
            "↑ 5.6% 较上月",
        )
        self.assertEqual(
            t_for_language("login.dashboard.delta_month", "en").format(delta="5.6%"),
            "↑ 5.6% vs last month",
        )

    def test_metrics_and_budget_system_headers_are_bilingual(self):
        from costflow.services.i18n import t_for_language

        expected = {
            "wd.metrics.column.mx_code": ("科目代码", "Cost Code"),
            "wd.metrics.column.mc_code": ("对应科目代码", "Mapped Cost Code"),
            "wd.budget.recognition.cost_code": ("科目代码", "Cost Code"),
            "wd.budget.field.cost_code": ("科目代码列", "Cost Code Column"),
        }
        for key, (zh, en) in expected.items():
            self.assertEqual(t_for_language(key, "zh"), zh)
            self.assertEqual(t_for_language(key, "en"), en)

    def test_cost_code_dictionary_headers_use_canonical_field_keys(self):
        from costflow.services.i18n import t_for_language

        expected = {
            "ccd_code": ("科目代码", "Cost Code"),
            "ccd_desc": ("英文描述", "Description"),
            "ccd_desc_zh": ("中文描述", "Description (CN)"),
            "ccd_scope_en": ("英文范围说明", "Explanation of Scope"),
            "ccd_scope_zh": ("范围", "Scope"),
        }
        for field_key, (zh, en) in expected.items():
            key = f"grid.column.{field_key}"
            self.assertEqual(t_for_language(key, "zh"), zh)
            self.assertEqual(t_for_language(key, "en"), en)

    def test_cloud_terminal_statuses_are_explicitly_bilingual(self):
        import costflow.i18n_strings  # noqa: F401
        from costflow.services.i18n import t_for_language

        assert t_for_language("status.cloud.data_incomplete", "zh") == (
            "云端数据不完整；请刷新重试。"
        )
        assert t_for_language("status.cloud.data_incomplete", "en") == (
            "Cloud data is incomplete; refresh to retry."
        )
        assert t_for_language("status.cloud.requirement_scope", "zh") == (
            "当前项目范围尚未完整"
        )
        assert t_for_language("status.cloud.requirement_scope", "en") == (
            "the current project scope is incomplete"
        )
        assert "已加载付款数据" in t_for_language(
            "status.cloud.authoritative_payment", "zh"
        ).format(count=2)
        assert "Payment data loaded" in t_for_language(
            "status.cloud.authoritative_payment", "en"
        ).format(count=2)
        assert t_for_language("status.cloud.authoritative_payment_one", "en") == (
            "Payment data loaded: 1 project"
        )
        assert t_for_language("status.cloud.flow_count_too_small", "zh") == (
            "流程数据不完整，请刷新后重试。"
        )
        assert t_for_language("status.cloud.flow_continuation_hash_mismatch", "en") == (
            "Workflow data validation failed. Refresh and try again."
        )
        assert t_for_language(
            "ui.view.budget_sheet.on_vheader_menu.action_2",
            "en",
        ) == "Set as Budget Total Row"
        assert t_for_language("status.cloud.flow_cursor_mismatch", "zh") == (
            "流程数据加载顺序异常，请刷新后重试。"
        )
        assert "published" not in t_for_language(
            "status.cloud.flow_query_invalid", "en"
        ).casefold()
        assert t_for_language(
            "ui.controller.grid_controller.v2_force_recalc.message", "en"
        ) == (
            "Recalculation is complete. All views are refreshed, and manual changes "
            "were preserved."
        )
        assert t_for_language("ui.view.app_widgets.search_all.item_3", "en") == (
            "Searching all results…"
        )
        assert t_for_language("status.cloud.scope_revalidating", "zh") == (
            "数据已更新，正在加载最新内容；完成前暂不显示旧数据。"
        )
        assert t_for_language("status.cloud.flow_loading", "en") == (
            "Preparing workflow data…"
        )
        assert t_for_language("status.cloud.missing_requirements", "zh") == (
            "数据尚未准备完整，请稍后刷新。"
        )
        assert t_for_language("login.cloud_authority_attach_failed", "en") == (
            "Sign-in succeeded, but project permissions could not be loaded. "
            "Try again; if it continues, contact your administrator."
        )
        assert t_for_language("workbook.import.lark_ramp_complete", "zh").format(
            record_count=3
        ) == "已导入 3 行 Lark/Ramp 数据。"

        from costflow.i18n_strings import all_strings

        machine_terms = (
            "权威",
            "自下而上",
            "全成本大盘",
            "本地回退",
            "流程投影",
            "authoritative",
            "bottom-up",
            "cockpit",
            "local fallback",
            "business api",
            "presentation contract",
            "mutation contract",
            "scoped-authority",
            "logical snapshot",
            "content hash",
            "verified first page",
            "legacy mirror",
            "current cloud service",
        )
        for key, translations in all_strings().items():
            for language, text in translations.items():
                lowered = str(text).casefold()
                assert not any(term.casefold() in lowered for term in machine_terms), (
                    key,
                    language,
                    text,
                )

    def test_batch4_change_log_and_master_actions_use_explicit_keys(self):
        import costflow.i18n_strings  # noqa: F401
        from costflow.services.i18n import current_language, set_language, t_for_language
        from costflow.views.change_log_dialog import _source_window_label

        previous_language = current_language()
        assert t_for_language("master.project.add.title", "zh") == "新增项目"
        assert t_for_language("master.project.add.title", "en") == "Add Project"
        assert t_for_language("master.delete.title", "en") == "Delete Selected Rows"
        assert t_for_language("permission.denied", "zh") == "当前用户没有执行此编辑的权限。"
        assert t_for_language("permission.denied", "en") == (
            "The current user is not permitted to perform this edit."
        )
        assert t_for_language("dlg.change_log.empty", "zh") == "暂无修改记录。"
        assert t_for_language("dlg.change_log.empty", "en") == "No change records."
        try:
            set_language("en")
            assert _source_window_label("project_info") == "Project Info"
            assert _source_window_label("Company Standard Ω") == "Company Standard Ω"
            set_language("zh")
            assert _source_window_label("project_info") == "项目信息"
            assert _source_window_label("Company Standard Ω") == "Company Standard Ω"
        finally:
            set_language(previous_language)


if __name__ == "__main__":
    unittest.main()

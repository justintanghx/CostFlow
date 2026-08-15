"""大改造III E 批: 界面中英切换核心(Qt 无关词条翻译器 + 词条表)。"""

import unittest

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

    def test_unknown_key_returns_default_or_key(self):
        tr = self._tr()
        self.assertEqual(tr.t("nope"), "nope")
        self.assertEqual(tr.t("nope", "缺省"), "缺省")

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
    def test_install_registers_view_names_into_singleton(self):
        import costflow.i18n_strings  # noqa: F401 — 导入即 install()
        from costflow.services.i18n import set_language, t

        set_language("zh")
        self.assertEqual(t("view.cost_report"), "成本报告")
        set_language("en")
        self.assertEqual(t("view.cost_report"), "Cost Report")
        self.assertEqual(t("view.flow"), "Workflow")
        set_language("zh")  # 复原, 不影响其它用例

    def test_t_for_language_and_label_for_language_do_not_mutate_global_language(self):
        import costflow.i18n_strings  # noqa: F401
        from costflow.services.i18n import (
            current_language,
            label_for_language,
            set_language,
            t_for_language,
        )

        set_language("zh")
        self.assertEqual(current_language(), "zh")
        self.assertEqual(t_for_language("view.flow", "en"), "Workflow")
        self.assertEqual(label_for_language("付款视角", "en"), "Payments")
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
                set(contract.display_fields),
            )
            for key in payload["column_title_keys"].values():
                self.assertTrue(registry.has(key), key)


class LabelTranslateTest(unittest.TestCase):
    """E-M2: 列名/分组名按中文原文反查英文(渲染期翻译, 免改列定义)。"""

    def test_label_only_translates_in_english(self):
        import costflow.i18n_strings  # noqa: F401
        from costflow.services.i18n import label, set_language

        set_language("zh")
        self.assertEqual(label("动态成本"), "动态成本")  # 中文界面原样
        set_language("en")
        self.assertEqual(label("动态成本"), "Dynamic Cost")
        self.assertEqual(label("合同范围"), "Contract Scope")
        self.assertEqual(label("识别Cost Code"), "Recognized Cost Code")
        self.assertEqual(label("未映射列xyz"), "未映射列xyz")  # 无映射原样
        set_language("zh")

    def test_explicit_system_label_translation_is_bidirectional(self):
        import costflow.i18n_strings  # noqa: F401
        from costflow.services.i18n import label_for_language

        assert label_for_language("Cost Code", "zh") == "科目代码"
        assert label_for_language("Description", "zh") == "英文描述"
        assert label_for_language("Explanation of Scope", "zh") == "英文范围说明"
        assert label_for_language("中文描述", "en") == "Description (CN)"
        assert label_for_language("范围", "en") == "Scope"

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
        assert "云端权威付款数据" in t_for_language(
            "status.cloud.authoritative_payment", "zh"
        ).format(count=2)
        assert "Cloud authoritative payment" in t_for_language(
            "status.cloud.authoritative_payment", "en"
        ).format(count=2)

    def test_batch4_change_log_and_master_actions_use_explicit_keys(self):
        import costflow.i18n_strings  # noqa: F401
        from costflow.services.i18n import set_language, t_for_language
        from costflow.views.change_log_dialog import _source_window_label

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
            set_language("zh")


if __name__ == "__main__":
    unittest.main()

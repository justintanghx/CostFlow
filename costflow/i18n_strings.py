"""界面词条表(大改造III req#4, E 批) —— ``key → {"zh", "en"}``。

owner 决策 4: 仅界面英文(数据值不译)。本表是单一来源, 按模块分段, 导入时自动注册进
``services.i18n`` 全局单例。迁移期可只补一种语言(取词会回退另一种, 不空串)。新加界面文字时:
① 在此表加 key+中英 ② UI 处把硬编码中文改成 ``i18n.t("key")``。术语英译初稿, 待 owner 过目修订。
"""

from __future__ import annotations

from typing import Dict

# 视角名(常用视角栏 + 视角切换)。key 用既有 action_id 同名后缀, 便于查找。
VIEW_NAMES: Dict[str, Dict[str, str]] = {
    "view.cost_summary": {"zh": "成本汇总", "en": "Cost Summary"},
    "view.project_info": {"zh": "项目信息", "en": "Project Info"},
    "view.project_budget": {"zh": "项目预算", "en": "Project Budget"},
    "view.flow": {"zh": "流程视角", "en": "Workflow"},
    "view.contract_ledger": {"zh": "合同台账", "en": "Contract Ledger"},
    "view.worker_roster": {"zh": "工人名单", "en": "Worker Roster"},
    "view.cost_code": {"zh": "科目视角", "en": "Cost Code"},
    "view.supplier": {"zh": "供应商视角", "en": "Suppliers"},
    "view.metrics": {"zh": "指标分析", "en": "Metrics"},
    "view.fee_category": {"zh": "费用类别视角", "en": "Fee Category"},
    "view.payment": {"zh": "付款视角", "en": "Payments"},
    "view.cost_report": {"zh": "成本报告", "en": "Cost Report"},
    "view.cost_code_dict": {"zh": "科目释义", "en": "Cost Code Dictionary"},
}

# 常用按钮 / 通用动作。
COMMON: Dict[str, Dict[str, str]] = {
    "common.views_label": {"zh": "常用视角：", "en": "Views:"},
    "common.import_excel": {"zh": "从 Excel 导入…", "en": "Import from Excel…"},
    "common.add_row": {"zh": "新增行", "en": "Add Row"},
    "common.delete_selected": {"zh": "删除选中行", "en": "Delete Selected"},
    "common.translate_cell": {"zh": "翻译当前选中的单元格", "en": "Translate selected cell"},
    "common.recalc": {"zh": "↻ 重算", "en": "↻ Recalculate"},
    "common.recognize_again": {"zh": "重新识别", "en": "Re-recognize"},
    "common.ok": {"zh": "确定", "en": "OK"},
    "common.cancel": {"zh": "取消", "en": "Cancel"},
    "common.yes": {"zh": "是", "en": "Yes"},
    "common.no": {"zh": "否", "en": "No"},
    "common.search": {"zh": "搜索", "en": "Search"},
    "common.export": {"zh": "导出", "en": "Export"},
    # 语言切换按钮自身(中文界面显示「EN」提示切到英文, 英文界面显示「中」)。
    "common.lang_toggle_to_en": {"zh": "EN", "en": "EN"},
    "common.lang_toggle_to_zh": {"zh": "中", "en": "中"},
    "common.lang_toggle_tip": {
        "zh": "切换界面语言（中 / English）",
        "en": "Switch UI language (中 / English)",
    },
}


def all_strings() -> Dict[str, Dict[str, str]]:
    merged: Dict[str, Dict[str, str]] = {}
    for section in (VIEW_NAMES, COMMON):
        merged.update(section)
    return merged


def install() -> None:
    """把全部词条注册进 i18n 全局单例(模块导入时自动调用一次)。"""
    from costflow.services.i18n import register_strings

    register_strings(all_strings())


install()

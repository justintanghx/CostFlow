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


# 顶部工具栏(E-M1): 按钮 + 下拉菜单项 + 计数器。emoji 字形保留(语言中性)。
TOOLBAR: Dict[str, Dict[str, str]] = {
    "tb.auto_update": {"zh": "⟳ 自动更新 ▾", "en": "⟳ Auto Update ▾"},
    "tb.import_help": {"zh": "⤓ 导入格式", "en": "⤓ Import Format"},
    "tb.import_help.tip": {
        "zh": "各表导入已在对应视角内的导入按钮；这里仅查看导入文件的格式说明",
        "en": "Each table imports from its own view; this only shows the file format guide.",
    },
    "tb.export": {"zh": "⤒ 导出 ▾", "en": "⤒ Export ▾"},
    "tb.export.current.xlsx": {"zh": "导出当前显示页面 (Excel)", "en": "Export Current View (Excel)"},
    "tb.export.current.csv": {"zh": "导出当前显示页面 (CSV)", "en": "Export Current View (CSV)"},
    "tb.export.selected.xlsx": {"zh": "导出选择项目 (Excel)", "en": "Export Selected (Excel)"},
    "tb.export.selected.csv": {"zh": "导出选择项目 (CSV)", "en": "Export Selected (CSV)"},
    "tb.export.all.xlsx": {"zh": "导出所有项目 (Excel)", "en": "Export All (Excel)"},
    "tb.export.all.csv": {"zh": "导出所有项目 (CSV)", "en": "Export All (CSV)"},
    "tb.save": {"zh": "◷ 保存/同步 ▾", "en": "◷ Save/Sync ▾"},
    "tb.save.local": {"zh": "保存至本地", "en": "Save Locally"},
    "tb.save.upload": {"zh": "上传修改至云端", "en": "Upload Changes to Cloud"},
    "tb.save.pull": {"zh": "从其他用户同步修改", "en": "Pull Changes from Others"},
    "tb.recalc": {"zh": "↻ 重算", "en": "↻ Recalculate"},
    "tb.recalc.tip": {
        "zh": "怀疑数据不对时点这里：可选「快速重算（秒级）」或「完整重新识别（重拆，约1-3分钟，不用重开软件）」",
        "en": "Click when data looks off: quick recalc (seconds) or full re-recognition (re-split, ~1-3 min, no restart).",
    },
    "tb.undo": {"zh": "↶ 撤销", "en": "↶ Undo"},
    "tb.undo.tip": {"zh": "撤销 (Ctrl+Z)", "en": "Undo (Ctrl+Z)"},
    "tb.redo": {"zh": "↷ 重做", "en": "↷ Redo"},
    "tb.redo.tip": {"zh": "重做 (Ctrl+Y)", "en": "Redo (Ctrl+Y)"},
    "tb.columns": {"zh": "☷ 列显示 ▾", "en": "☷ Columns ▾"},
    "tb.columns.tip": {"zh": "显示/隐藏列", "en": "Show/Hide Columns"},
    "tb.splits": {"zh": "⌐ 拆分页面 ▾", "en": "⌐ Split Rows ▾"},
    "tb.splits.tip": {
        "zh": "展示/隐藏被拆分行，或打开当前项目所有被拆分行",
        "en": "Show/hide split rows, or open all split rows of the current project.",
    },
    "tb.splits.show": {"zh": "展示被拆分行", "en": "Show Split Rows"},
    "tb.splits.hide": {"zh": "隐藏被拆分行", "en": "Hide Split Rows"},
    "tb.splits.open_parents": {
        "zh": "打开当前项目所有被拆分行",
        "en": "Open All Split Rows of Current Project",
    },
    "tb.splits.tip_hidden": {
        "zh": "当前：隐藏被拆分行。可在菜单中展示，或打开当前项目所有被拆分行。",
        "en": "Now: split rows hidden. Use the menu to show them or open the current project's.",
    },
    "tb.splits.tip_shown": {
        "zh": "当前：展示被拆分行。可在菜单中隐藏，或打开当前项目所有被拆分行。",
        "en": "Now: split rows shown. Use the menu to hide them or open the current project's.",
    },
    "tb.ai": {"zh": "✦ AI ▾", "en": "✦ AI ▾"},
    "tb.ai.tip": {"zh": "AI 分析功能", "en": "AI analysis"},
    "tb.ai.analyze_filtered": {"zh": "分析当前筛选项目", "en": "Analyze Filtered Projects"},
    "tb.ai.settings": {"zh": "配置 AI 模型 / API Key…", "en": "Configure AI Model / API Key…"},
    "tb.translate": {"zh": "⇄ 翻译", "en": "⇄ Translate"},
    "tb.master.add_row": {"zh": "新增行", "en": "Add Row"},
    "tb.master.add_row.tip": {
        "zh": "在当前主数据表(项目信息/供应商视角)新增一行",
        "en": "Add a row to the current master table (Project Info / Suppliers).",
    },
    "tb.master.del_row": {"zh": "删除选中行", "en": "Delete Selected"},
    "tb.master.del_row.tip": {
        "zh": "删除当前选中的标准项目/标准供应商行(软删除)",
        "en": "Soft-delete the selected master project / vendor row.",
    },
    "tb.master.import": {"zh": "从 Excel 导入…", "en": "Import from Excel…"},
    "tb.master.import.tip": {
        "zh": "从含 Project / Vendor 工作表的 Excel 批量导入标准项目与供应商",
        "en": "Bulk import master projects & vendors from an Excel with Project / Vendor sheets.",
    },
    "tb.counter": {
        "zh": "已加载 {all} / 通过筛选 {filtered} / 显示 {visible}",
        "en": "Loaded {all} / Filtered {filtered} / Shown {visible}",
    },
    # 顶栏旧版视角切换按钮(与常用视角栏并存): 复用视角名 + 合约(旧)。
    "view.contract": {"zh": "合约视角", "en": "Contracts (legacy)"},
    "tb.view.cost_summary.tip": {
        "zh": "跨项目大盘：按 Project 表汇总所有项目成本",
        "en": "Cross-project overview: total cost by Project.",
    },
}


def all_strings() -> Dict[str, Dict[str, str]]:
    merged: Dict[str, Dict[str, str]] = {}
    for section in (VIEW_NAMES, COMMON, TOOLBAR):
        merged.update(section)
    return merged


def install() -> None:
    """把全部词条注册进 i18n 全局单例(模块导入时自动调用一次)。"""
    from costflow.services.i18n import register_strings

    register_strings(all_strings())


install()

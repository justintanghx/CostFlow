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
    # 「软件信息」对话框: 标题 + 关闭按钮(正文中英内容在 costflow.about_content)。
    "about.title": {"zh": "软件信息", "en": "About"},
    "about.close": {"zh": "关闭", "en": "Close"},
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
    "tb.export.current.xlsx": {
        "zh": "导出当前显示页面 (Excel)",
        "en": "Export Current View (Excel)",
    },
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
    "tb.ai.local_settings": {"zh": "本地 AI 设置（Ollama）…", "en": "Local AI Settings (Ollama)…"},
    "tb.ai.health_check": {
        "zh": "本地体检 / 附件搜索…",
        "en": "Local Health Check / Search…",
    },
    "tb.ai.file_translate": {"zh": "文件翻译…", "en": "Translate File…"},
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


# 列名 / 分组名(E-M2): 已硬编码在 grid_columns.py 158 处, 按**中文原文 → 英文**反查翻译,
# 渲染期 grid 用 i18n.label() 转换, 免改列定义。英译初稿待 owner 过目。
COLUMN_LABELS: Dict[str, str] = {
    # 无流程成本视角 (off-process cost)
    "无流程成本": "Off-Process Cost",
    "费用所属Cost Code": "Cost Code",
    "费用金额": "Amount",
    "费用事项": "Cost Item",
    "费用描述": "Cost Description",
    "支付时间": "Payment Date",
    "ADU面积求和": "ADU Area Sum",
    "中文描述": "Description (CN)",
    "主合同/变更合同": "Main / Change Contract",
    "主合同/变更合同金额": "Main / Change Contract Amount",
    "主屋 1F": "Main House 1F",
    "主屋 2F": "Main House 2F",
    "主屋 3F": "Main House 3F",
    "主屋 Balcony/Deck": "Main House Balcony/Deck",
    "主屋 Garage": "Main House Garage",
    "主屋 Living": "Main House Living",
    "主屋 Porch": "Main House Porch",
    "主屋+ADU面积求和": "Main House + ADU Area Sum",
    "主屋外墙": "Main House Exterior Wall",
    "主屋屋顶": "Main House Roof",
    "主屋面积求和": "Main House Area Sum",
    "人工/材料/分包类别": "Labor / Material / Subcontract",
    "付款/动态比例": "Paid / Dynamic %",
    "供应商名称": "Vendor Name",
    "剩余未付款": "Remaining Unpaid",
    "剩余未付款比例": "Remaining Unpaid %",
    "动态单方指标": "Dynamic Unit-Area Metric",
    "动态成本": "Dynamic Cost",
    # 科目视角重做 5 大类合并表头(中→英草稿, 待 owner 过目修订); 仅 EN 界面转, CN 不变。
    "成本科目": "Cost Subject",
    "付款信息": "Payment Info",
    "流程信息": "Process Info",
    "预算": "Budget",
    "动态成本单价指标": "Dynamic Unit-Price Metric",
    "动态成本单方指标": "Dynamic Unit-Area Metric",
    "单价": "Unit Price",
    "单位": "Unit",
    "变更单独执行": "Change Executed Separately",
    "口径说明": "Basis Note",
    "各项目拆分金额": "Per-Project Split Amount",
    "各项目流程数": "Per-Project Flow Count",
    "各项目流程金额": "Per-Project Flow Amount",
    "合同名称": "Contract Name",
    "合同拆分Cost Code": "Contract Split Cost Code",
    "合同拆分科目": "Contract Split Subject",
    "合同拆分项目": "Contract Split Project",
    "合同范围": "Contract Scope",
    "合同金额": "Contract Amount",
    "合同金额合计": "Contract Amount Total",
    "合同金额拆分": "Contract Amount Split",
    "合约规划名称": "Contract Plan Name",
    "合约规划编号": "Contract Plan No.",
    "合约规划金额": "Contract Plan Amount",
    "地块面积(Lot Size)": "Lot Size",
    "备注": "Remark",
    "对应项目及Cost Code拆分合同金额": "Contract Amount Split by Project & Cost Code",
    "工人姓名": "Worker Name",
    "识别工人名称": "Recognized Worker Name",
    "工人对应Cost Code": "Worker Cost Code",
    "工种": "Trade",
    "工程量": "Quantity",
    "已发生成本": "Incurred Cost",
    "已申请支付金额": "Requested Payment",
    "序号": "No.",
    "归属合同": "Attributed Contract",
    "待发生成本": "Pending Cost",
    "待发生成本备注": "Pending Cost Remark",
    "成本经办人": "Cost Owner",
    "承包方式": "Contracting Method",
    "承包范围": "Contracting Scope",
    "投标状态": "Bid Status",
    "报价/签订日期": "Quote / Sign Date",
    "拆分金额依据": "Split Amount Basis",
    "指标单位": "Metric Unit",
    "指标工程量": "Metric Quantity",
    "收款单位": "Payee",
    "是否为子行": "Is Sub-row",
    "是否计入动态": "In Dynamic Cost",
    "是否超付": "Overpaid",
    "最新进度": "Latest Progress",
    "楼层数": "Floors",
    "流程Cost Code": "Flow Cost Code",
    "流程下载信息": "Flow Download Info",
    "流程付款单位": "Flow Payer",
    "流程拆分行": "Flow Split Row",
    "流程收款单位": "Flow Payee",
    "流程数量": "Flow Quantity",
    "流程状态": "Flow Status",
    "流程类型": "Flow Type",
    "流程编号或时间": "Flow No. / Time",
    "流程详情": "Flow Details",
    "流程金额": "Flow Amount",
    "流程附件及数量": "Flow Attachments & Count",
    "流程项目名称": "Flow Project Name",
    "清单说明": "Item Note",
    "科目中文描述": "Cost Code Description (CN)",
    "累计已付款": "Cumulative Paid",
    "累计已付款比例": "Cumulative Paid %",
    "范围": "Scope",
    "识别Cost Code": "Recognized Cost Code",
    "识别拆分金额": "Recognized Split Amount",
    "识别收款单位": "Recognized Payee",
    "识别项目名称": "Recognized Project",
    "调整记录": "Adjustment Log",
    "面积": "Area",
    "面积类型": "Area Type",
    "项目": "Project",
    "项目名称": "Project Name",
    "项目横向": "Projects (Columns)",
    "项目类型": "Project Type",
    "项目编号": "Project No.",
    "预算单价指标": "Budget Unit-Price Metric",
    "预算单方指标": "Budget Unit-Area Metric",
    "预算备注": "Budget Remark",
    "预算清单项": "Budget Line Item",
    "预算超支": "Budget Overrun",
    "预算金额": "Budget Amount",
    # 条28 补漏: 主网格的「分组/band 表头」(grid._draw_label 渲染期经 label() 翻, 故只需登记)。
    "科目代码栏": "Cost Code Band",
    "预算栏": "Budget Band",
    "动态成本汇总栏": "Dynamic Cost Summary Band",
    "合约规划栏": "Contract Plan Band",
    "合同栏": "Contract Band",
    "付款信息栏": "Payment Info Band",
    "付款比例栏": "Payment Ratio Band",
    "剩余未付款栏": "Remaining Unpaid Band",
    "下载信息栏": "Download Info Band",
    "指标分析": "Metrics",
    "供应商项目横向": "Vendor Projects (Columns)",
    "费用类别": "Fee Category",
    "动态成本栏": "Dynamic Cost Band",
    "项目信息": "Project Info",
    "成本汇总": "Cost Summary",
    "付款情况": "Payment Status",
    "映射/超支": "Mapping / Overrun",
    "项目基础信息": "Project Basic Info",
    "主屋面积录入": "Main House Area Entry",
    "ADU 面积录入": "ADU Area Entry",
    "面积求和": "Area Sum",
    "面积公式": "Area Formula",
    "子行标记": "Sub-row Flag",
    "合同台账": "Contract Ledger",
    "工人名单": "Worker Roster",
    # 条28 补漏: 两个未登记的列名(科目视角合同金额列 + 供应商视角流程拆分金额覆盖标题)。
    "合同金额(拆分合同额/已付)": "Contract Amount (Split / Paid)",
    "流程拆分金额": "Flow Split Amount",
}


# 右键 / 上下文菜单(E-M3, owner 特别强调)。菜单每次打开都重建 → 用 i18n.label() 按中文原文
# 翻译, 自动随当前语言, 无需 retranslate。英译初稿待 owner 过目。
MENU_LABELS: Dict[str, str] = {
    "查看修改详情 / 公式来源": "View Edit Details / Formula Source",
    "翻译所选单元格": "Translate Selected Cell",
    "下载所选行附件": "Download Selected Attachments",
    "AI 分析所选行…": "AI Analyze Selected Rows…",
    "复制单元格 (Ctrl+C)": "Copy Cell (Ctrl+C)",
    "粘贴 (Ctrl+V)": "Paste (Ctrl+V)",
    "隐藏所选列": "Hide Selected Columns",
    "下载此行附件": "Download This Row's Attachments",
    "删除此拆分行": "Delete This Split Row",
    "在独立窗口打开该项目": "Open Project in Separate Window",
    "打开上级完整行": "Open Parent Full Row",
    "打开下载文件夹": "Open Download Folder",
    "打开此行链接": "Open This Row's Link",
    "批量替换…": "Batch Replace…",
    "插入合同拆分行": "Insert Contract Split Row",
    "插入拆分行": "Insert Split Row",
    "显示科目详细解释": "Show Cost Code Explanation",
    "查看单元格历史": "View Cell History",
    "查看该笔合同": "View This Contract",
    "查看该码预算明细": "View Budget Detail",
    "调整项目映射…": "Adjust Project Mapping…",
    "跳转到该项目科目明细": "Go to Project's Cost Code Detail",
    "返回上一步": "Back One Step",
    "返回初始": "Reset to Start",
    "＋ 新增明细行": "＋ Add Detail Row",
    # 条23 交易行右键: 查看本项目修改记录(菜单自动经 label() 翻译)。
    "查看本项目修改记录…": "View Project Change Log…",
    # 条5 合同台账/指标 右键: 打开该合同涉及流程。
    "打开该合同涉及流程…": "Open Flows of This Contract…",
}


# 条28: 数据工具条上的两个合并下拉(筛选/排序 ▾, 保存/备份 ▾)+ 汇总筛选钮。这些 QToolButton/
# QAction 在 __init__ 建一次, 故用 t() key + 在 _v2_retranslate_ui 据 self._v2_menu_i18n 重设文字。
MENUS: Dict[str, Dict[str, str]] = {
    "menu.filter_sort": {"zh": "筛选/排序 ▾", "en": "Filter / Sort ▾"},
    "menu.view_filters": {"zh": "查看筛选…", "en": "View Filters…"},
    "menu.clear_all_filters": {"zh": "清空全部筛选", "en": "Clear All Filters"},
    "menu.clear_header_filters": {"zh": "清空表头筛选", "en": "Clear Header Filters"},
    "menu.clear_sorts": {"zh": "清空排序", "en": "Clear Sorts"},
    "menu.save_backup": {"zh": "保存/备份 ▾", "en": "Save / Backup ▾"},
    "menu.save_local": {"zh": "保存改动到本地", "en": "Save Changes Locally"},
    "menu.snapshot_now": {"zh": "生成可回滚备份快照", "en": "Create Rollback Snapshot"},
    "menu.export_snapshot": {"zh": "导出最近的备份…", "en": "Export Latest Backup…"},
    "menu.open_cache": {"zh": "查看缓存目录", "en": "Open Cache Folder"},
    "menu.protected_cells": {
        "zh": "查看被保护/冲突单元格…",
        "en": "View Protected / Conflicted Cells…",
    },
    "menu.summary_filter": {"zh": "筛选汇总展示项目 ▾", "en": "Filter Summary Projects ▾"},
}


# 主数据工具条按视角上下文化的增删/导入按钮 + 条23「查看修改记录」按钮 + 修改记录对话框
# (条28 i18n)。这些是渲染期经 i18n.label() 反查的硬编码中文(按钮在 _v2_update_master_edit_buttons
# 重设、对话框每次打开重建, 故 label() 自动随语言)。英译初稿待 owner 过目。
UI_LABELS: Dict[str, str] = {
    # 主数据增删按钮(各视角文案)。
    "＋新增项目": "＋ Add Project",
    "－删除选中项目": "－ Delete Selected Project",
    "＋新增供应商": "＋ Add Vendor",
    "－删除选中供应商": "－ Delete Selected Vendor",
    "＋新增科目": "＋ Add Cost Code",
    "－删除选中科目": "－ Delete Selected Cost Code",
    "＋新增合同": "＋ Add Contract",
    "－删除选中合同": "－ Delete Selected Contract",
    "＋新增工人": "＋ Add Worker",
    "－删除选中工人": "－ Delete Selected Worker",
    # 导入按钮(各视角文案)。
    "从 Excel 导入…": "Import from Excel…",
    "导入科目释义…": "Import Cost Code Dictionary…",
    "导入合同台账…": "Import Contract Ledger…",
    "导入工人名单…": "Import Worker Roster…",
    # 条4: 功能区标签页 + 顶部静态按钮(切 EN 随语言, 经 label() 反查 + retranslate 重设)。
    "开始": "Start",
    "数据源": "Data Source",
    "组合筛选": "Combined Filter",
    "下载": "Download",
    "自动读取 Lark&Ramp动态数据": "Auto-load Lark & Ramp Data",
    "从 Lark/Ramp 更新数据源": "Refresh Data from Lark/Ramp",
    "选择 Excel 文件": "Select Excel File",
    "格式说明": "Format Guide",
    "软件信息": "About",
    "项目信息列 ▾": "Project Info Columns ▾",
    # 条23 修改记录按钮 + 对话框。
    "查看修改记录…": "View Change Log…",
    "修改记录": "Change Log",
    "本项目修改记录": "Project Change Log",
    "修改记录（删除的行可点「恢复」找回）": "Change Log (deleted rows can be restored)",
    "本项目修改记录（删除的行可点「恢复」找回）": "Project Change Log (deleted rows can be restored)",
    "（暂无修改记录）": "(no change records)",
    # 修改记录列头。
    "时间": "Time",
    "用户": "User",
    "类型": "Type",
    "对象": "Object",
    "字段": "Field",
    "原值": "Old Value",
    "新值": "New Value",
    "状态": "Status",
    "操作": "Action",
    # 修改记录 动作 / 实体类型 / 状态 / 按钮。
    "新增": "Added",
    "修改": "Modified",
    "删除": "Deleted",
    "恢复": "Restore",
    "供应商": "Vendor",
    "科目释义": "Cost Code Dict",
    "合同": "Contract",
    "工人": "Worker",
    "可恢复": "Restorable",
    "已恢复": "Restored",
    "全局主数据": "Global Master Data",
    "未知用户": "Unknown User",
    # 审计重做(2026-06-16): 「视角」列 + 单元格统一并账 + 管理日志另开一页。
    "视角": "View",
    "单元格": "Cell",
    "管理日志": "Admin Log",
    "管理日志（删除的行可点「恢复」找回）": "Admin Log",
    "用户角色": "User Role",
    "权限规则": "Permission Rule",
    "项目权限": "Project Permission",
    "账号申请": "Account Request",
    "项目信息": "Project Info",
    "项目面积": "Project Area",
    "自定义单元格": "Custom Cell",
    "供应商范围": "Vendor Scope",
    "预算": "Budget",
    "合同明细": "Contract Line",
    "设置": "Set",
    "设角色": "Set Roles",
    "批准": "Approve",
    "提交": "Submit",
    "清除": "Clear",
    # 指标视角面积/单方列(条28 补漏)。
    "建筑面积": "Building Area",
    "生活面积": "Living Area",
    "预算建面单方": "Budget per Building Area",
    "预算生活面积单方": "Budget per Living Area",
    "动态建面单方": "Dynamic per Building Area",
    "动态生活面积单方": "Dynamic per Living Area",
    # 合同查看弹窗(contract_view_dialog, 条28)。
    "查看合同台账": "View Contract Ledger",
    "未在合同台账找到对应合同。": "No matching contract found in the ledger.",
    "拆分项目": "Split Project",
    "合同拆分 Cost Code": "Contract Split Cost Code",
    "拆分金额": "Split Amount",
    # 预算汇总表列头 + 预算标签右键菜单(budget_workbook, 条28)。
    "户型": "Unit Type",
    "层数": "Floors",
    "预算版本": "Budget Version",
    "查看版本历史…": "View Version History…",
    "重挂到其它项目…": "Reassign to Another Project…",
    "软删除此标签（可恢复）": "Soft-delete This Tab (recoverable)",
    "真删除此标签（不可恢复）": "Permanently Delete This Tab",
    # 预算版本历史弹窗列头 + 预算导入匹配弹窗列头(条28)。
    "导入时间": "Import Time",
    "导入用户": "Import User",
    "来源文件": "Source File",
    "文件": "File",
    "工作表": "Sheet",
    "匹配项目": "Matched Project",
    "导入": "Import",
    # ── 条28 全扫 Wave3: 次级对话框(标题 + 字段/按钮/说明)。弹窗每次打开重建 → label() 即随语言。 ──
    # 单元格历史
    "单元格历史": "Cell History",
    "该单元格的修改历史": "Edit history of this cell",
    "公式来源 / 覆盖 / 冲突：": "Formula source / override / conflict:",
    # 导入格式说明 / 列显示
    "导入文件格式说明": "Import File Format Guide",
    "列显示 / 隐藏": "Show / Hide Columns",
    "勾选要在表格中显示的列：": "Check the columns to show:",
    "全部显示": "Show All",
    "全部隐藏": "Hide All",
    # 列级别配置
    "配置「列」级别显示的列": "Configure Columns per Level",
    "列集": "Set",
    "勾选每个「列」级别要显示的列(第 4 级恒为全部列, 无需配置)。\n身份列恒勾不可取消。改完保存即生效并永久记住。": "Check the columns to show at each level (level 4 always shows all). Identity columns are always on. Saved changes apply immediately and persist.",
    # 报告版本选择
    "生成报告 — 选择分析版本": "Generate Report — Choose Version",
    "为每个项目选择用于本次报告的动态快照版本。\n（预算在拍照时已定格进该快照，选哪次快照即用那次的预算。）": "Choose the dynamic snapshot version for each project's report.\n(Budget is frozen into the snapshot at capture time.)",
    "本次动态快照：": "Current snapshot:",
    "上次对比快照：": "Compare-to snapshot:",
    "（无）": "(none)",
    # 本地 AI 设置
    "本地 AI 设置（Ollama）": "Local AI Settings (Ollama)",
    "纯本地、全离线运行——文档与数据不出本机。需先安装 Ollama 并拉取模型（见下方「检测」提示）。": "Fully local, offline — documents and data never leave this machine. Install Ollama and pull a model first (see Detect below).",
    "服务地址:": "Server URL:",
    "模型名:": "Model:",
    "如 phi4 或 phi4-mini（4G 显存建议 mini）": "e.g. phi4 or phi4-mini (mini for 4GB VRAM)",
    "🔍 检测": "🔍 Detect",
    "尚未检测。": "Not detected yet.",
    "启用本地 AI（识别复核 / 文档导入）": "Enable Local AI (recognition review / doc import)",
    # 云端登录
    "云端同步登录": "Cloud Sync Login",
    "登录后可将本地修改上传至云端，或拉取其他用户的修改。\n数据通过 Supabase 同步（仅同步 cell_state / split_rows / contracts / budgets）。": "After login you can upload local changes or pull others' changes.\nData syncs via Supabase (only cell_state / split_rows / contracts / budgets).",
    "邮箱:": "Email:",
    "密码:": "Password:",
    "下次自动登录": "Auto-login next time",
    "注册账号…": "Sign Up…",
    "登录": "Log In",
    # 启动检查
    "启动检查 — 数据库更新": "Startup Check — Database Update",
    "是否需要更新以下数据库？(可多选)": "Update these databases? (multi-select)",
    "导入 Excel/CSV…": "Import Excel/CSV…",
    "从其他用户同步修改 (云端)": "Pull changes from others (cloud)",
    "确认更新": "Confirm Update",
    "跳过": "Skip",
    # 预算导入匹配弹窗标题
    "确认项目预算匹配": "Confirm Budget Match",
    # 筛选浮层 / 搜索替换 / 独立窗口(app_widgets)
    "仅选此项": "Only This",
    "输入关键词，检索当前筛选结果": "Enter keyword to search current results",
    "检索全部": "Search All",
    "上一个": "Previous",
    "下一个": "Next",
    "替换为…": "Replace with…",
    "替换当前": "Replace",
    "全部替换": "Replace All",
    "搜索候选值；多个关键词用逗号/分号/换行分隔": "Search values; separate keywords with comma / semicolon / newline",
    "包含关键词，可输入空格和任意字符": "Include keyword (spaces and any chars allowed)",
    "不包含关键词，可输入一个或多个字符": "Exclude keyword (one or more chars)",
    "包含": "Include",
    "不包含": "Exclude",
    "时间筛选": "Date Filter",
    "至": "to",
    "不筛选时间": "No date filter",
    "按年": "By year",
    "按月": "By month",
    "按日": "By day",
    "按区间": "By range",
    "仅保留输入匹配项": "Keep Matches Only",
    "清空输入": "Clear Input",
    "全选": "Select All",
    "全不选": "Deselect All",
    "反选": "Invert",
    "筛选完成": "Apply Filter",
    "取消": "Cancel",
    "动态成本数据 - 独立窗口": "Dynamic Cost Data — Standalone Window",
    "数据展示栏 - 单独查看": "Data Panel — Standalone View",
    "自动调整行高": "Auto Row Height",
    "还原行高": "Reset Row Height",
}


# B-D 批新视图(付款/指标/成本报告)的持久化 tab 名 + 按钮 + 占位(E-M4)。
WIDGETS: Dict[str, Dict[str, str]] = {
    "wd.payment.gran_label": {"zh": "时间粒度：", "en": "Granularity:"},
    "wd.payment.summary_tab": {"zh": "汇总", "en": "Summary"},
    # 时间粒度项(下拉 + 图标题; {p} 占位粒度名, 中英结构不同各自模板)。
    "gran.month": {"zh": "月", "en": "Month"},
    "gran.week": {"zh": "周", "en": "Week"},
    "gran.half_month": {"zh": "半月", "en": "Half-month"},
    "gran.quarter": {"zh": "季度", "en": "Quarter"},
    "wd.payment.chart_title": {"zh": "按{p}支付额", "en": "Payment by {p}"},
    "wd.payment.chart_legend_bar": {"zh": "每{p}支付额", "en": "Per-{p} payment"},
    "wd.payment.chart_legend_line": {"zh": "波动", "en": "Trend"},
    "wd.payment.placeholder": {
        "zh": "当前没有付款数据（请先筛选含数据的项目）。",
        "en": "No payment data (filter projects with data first).",
    },
    "wd.metrics.tab_building": {"zh": "建面单方", "en": "Per Building Area"},
    "wd.metrics.tab_benchmark": {"zh": "基准单方", "en": "Per Benchmark"},
    "wd.metrics.tab_contract": {"zh": "合同单方", "en": "Per Contract"},
    "wd.metrics.placeholder": {
        "zh": "当前没有可显示的数据（请先筛选项目并导入预算/合同台账）。",
        "en": "No data to show (filter projects and import budget / contract ledger).",
    },
    "wd.report.tab_dynamic": {"zh": "动态成本报告", "en": "Dynamic Cost Report"},
    "wd.report.tab_post": {"zh": "成本后评估", "en": "Cost Post-Evaluation"},
    "wd.report.btn_capture": {"zh": "📷 拍照（生成成本快照）", "en": "📷 Snapshot"},
    "wd.report.btn_report": {"zh": "📑 生成报告（可多项目合并）", "en": "📑 Generate Report"},
    "wd.report.btn_history": {"zh": "📚 历次报告", "en": "📚 Report History"},
    "wd.report.btn_history_tip": {
        "zh": "查看已缓存/上传云端的历次报告版本（标题/时间/编制人）",
        "en": "View cached / cloud report versions (title / time / author).",
    },
    "wd.report.btn_pdf": {"zh": "导出 PDF", "en": "Export PDF"},
    "wd.report.btn_word": {"zh": "导出 Word", "en": "Export Word"},
    "wd.report.search_ph": {
        "zh": "检索拍照（项目/编制人/时间…）",
        "en": "Search snapshots (project / author / time…)",
    },
    "wd.report.del_snapshot": {"zh": "🗑 删除该拍照", "en": "🗑 Delete Snapshot"},
    "wd.report.placeholder": {
        "zh": "请选择左侧一条历史拍照查看报告，或点上方「拍照」生成新快照。",
        "en": "Pick a snapshot on the left, or click Snapshot above to capture one.",
    },
    # 项目预算工作簿(budget_workbook, 条28): 工具条按钮 + 汇总标签 + 状态文案。
    "wd.budget.import": {"zh": "导入预算…", "en": "Import Budget…"},
    "wd.budget.summary_btn": {"zh": "↩ 预算汇总表", "en": "↩ Budget Summary"},
    "wd.budget.jump": {"zh": "跳转项目 ▾", "en": "Jump to Project ▾"},
    "wd.budget.restore": {"zh": "已删标签…", "en": "Deleted Tabs…"},
    "wd.budget.summary_tab": {"zh": "预算汇总表", "en": "Budget Summary"},
    "wd.budget.status_count": {"zh": "共 {n} 个项目预算", "en": "{n} project budgets"},
    "wd.budget.status_empty": {
        "zh": "暂无项目预算，点「导入预算…」开始",
        "en": 'No project budgets — click "Import Budget…" to start',
    },
}


# 外壳 / 导航(UI 重构 Part1: 顶部菜单栏 + 左侧侧边栏 + 级联)。zh 与外壳代码默认值一致。
SHELL: Dict[str, Dict[str, str]] = {
    "view.off_process_cost": {"zh": "无流程付款", "en": "Off-process Payments"},
    # 顶部菜单栏(top_menu_bar / top_bar)。
    "menu.data": {"zh": "数据", "en": "Data"},
    "menu.auto_update": {"zh": "自动更新数据源", "en": "Auto-update Sources"},
    "menu.refresh_source": {"zh": "从 Lark/Ramp 更新数据源", "en": "Refresh from Lark/Ramp"},
    "menu.auto_excel": {"zh": "自动读取 Lark&Ramp 动态数据", "en": "Auto-load Lark&Ramp Data"},
    "menu.select_excel": {"zh": "选择 Excel 文件…", "en": "Choose Excel File…"},
    "menu.import_help": {"zh": "导入格式说明…", "en": "Import Format Help…"},
    "menu.export": {"zh": "导出", "en": "Export"},
    "menu.export.cur_xlsx": {"zh": "导出当前显示页 (Excel)", "en": "Export Current Page (Excel)"},
    "menu.export.cur_csv": {"zh": "导出当前显示页 (CSV)", "en": "Export Current Page (CSV)"},
    "menu.export.sel_xlsx": {"zh": "导出选择项目 (Excel)", "en": "Export Selected (Excel)"},
    "menu.export.sel_csv": {"zh": "导出选择项目 (CSV)", "en": "Export Selected (CSV)"},
    "menu.export.all_xlsx": {"zh": "导出所有项目 (Excel)", "en": "Export All Projects (Excel)"},
    "menu.export.all_csv": {"zh": "导出所有项目 (CSV)", "en": "Export All Projects (CSV)"},
    "menu.save": {"zh": "保存/同步", "en": "Save / Sync"},
    "menu.tools": {"zh": "工具", "en": "Tools"},
    "menu.splits": {"zh": "被拆分行", "en": "Split Rows"},
    "menu.legacy_panels": {
        "zh": "组合筛选 / 批量下载面板（开关）",
        "en": "Filter / Batch-download Panels (toggle)",
    },
    "menu.ai": {"zh": "AI", "en": "AI"},
    "menu.language": {"zh": "中 / EN", "en": "中 / EN"},
    # 左侧侧边栏 / 级联(primary_sidebar / navigation / secondary / narrow)。
    "nav.section": {"zh": "导航", "en": "Navigation"},
    "nav.expand": {"zh": "展开", "en": "Expand"},
    "nav.collapse": {"zh": "收起", "en": "Collapse"},
    "nav.dynamic_cost": {"zh": "动态成本", "en": "Dynamic Cost"},
    "nav.project_type": {"zh": "项目类型", "en": "Project Type"},
    "nav.cost_owner": {"zh": "成本经办人", "en": "Cost Owner"},
    "nav.supplier_list": {"zh": "供应商名单", "en": "Supplier List"},
    "nav.worker_list": {"zh": "工人名单", "en": "Worker List"},
    "nav.search_project": {"zh": "搜索项目…", "en": "Search projects…"},
    "cost_report.dynamic": {"zh": "成本报告·动态报告", "en": "Cost Report · Dynamic"},
    "cost_report.post_eval": {"zh": "成本报告·后评估", "en": "Cost Report · Post-eval"},
}


def all_strings() -> Dict[str, Dict[str, str]]:
    merged: Dict[str, Dict[str, str]] = {}
    for section in (VIEW_NAMES, COMMON, TOOLBAR, WIDGETS, MENUS, SHELL):
        merged.update(section)
    return merged


def install() -> None:
    """把全部词条 + 列名标签注册进 i18n 全局单例(模块导入时自动调用一次)。"""
    from costflow.services.i18n import register_labels, register_strings

    register_strings(all_strings())
    register_labels(COLUMN_LABELS)
    register_labels(MENU_LABELS)
    register_labels(UI_LABELS)


install()

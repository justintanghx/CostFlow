# CostFlow 英文界面与双语 Excel 导出实施审计

日期：2026-07-05

本审计只基于当前工作树、当前测试结果、当前文档与代码状态，不基于历史意图或口头判断。

## 1. 已有强证据的事项

### 1.1 前置交接文档存在

以下文件在当前树中存在：

- `docs/ARCHITECTURE_REFACTOR_HANDOFF.md`
- `docs/FEATURE_MAP.md`
- `docs/architecture/feature_map.json`
- `docs/architecture/direct_sql_allowlist.json`
- `docs/architecture/duplicate_paths.md`
- `docs/architecture/test_coverage_index.md`

### 1.2 i18n 覆盖索引文件存在

以下文件存在，且明确区分了 `system_text / business_data / user_input / source_data / diagnostic_only`：

- `docs/architecture/i18n_surface_map.md`

### 1.3 运行时英文界面与双语导出的当前波次定向测试为绿

本轮一体化定向测试结果：

- `210 passed, 2 warnings in 406.29s (0:06:46)`
- `68 passed, 2 warnings in 307.75s (0:05:07)` for `test_uitext_i18n.py + test_i18n_surface_scan.py + test_i18n.py + test_mainwindow_smoke.py`
- `75 passed in 116.43s (0:01:56)` for the full current `*_i18n.py` suite plus `test_i18n_surface_scan.py`
- `41 passed in 88.40s (0:01:28)` for the current export-focused suite (`test_export_wiring.py`, `test_project_export.py`, `test_report_export.py`, `test_grid_export_snapshot.py`, `test_excel_workbook_export.py`, `test_export_wysiwyg_fix.py`)
- `6 passed in 10.43s` for `tests/test_source_import_buttons.py`
- `1 passed, 31 deselected in 7.53s` for the English-mode project-mapping editor smoke in `tests/test_mainwindow_smoke.py -k project_mapping_editor_commits_service_layer`

涉及范围包括：

- `tests/test_i18n_surface_scan.py`
- `tests/test_i18n.py`
- `tests/test_uitext_i18n.py`
- `tests/test_account_dialogs_i18n.py`
- `tests/test_budget_detail_i18n.py`
- `tests/test_budget_version_history_i18n.py`
- `tests/test_change_log_i18n.py`
- `tests/test_conflict_inbox_i18n.py`
- `tests/test_cost_report_controller_i18n.py`
- `tests/test_cost_report_widget_i18n.py`
- `tests/test_dead_queue_i18n.py`
- `tests/test_local_rescue_dialog_i18n.py`
- `tests/test_project_budget_summary_i18n.py`
- `tests/test_report_version_dialog_i18n.py`
- `tests/test_user_management_i18n.py`
- `tests/test_mainwindow_smoke.py`
- `tests/test_ai_gateway_admin_dialog.py`
- `tests/test_export_wiring.py`
- `tests/test_grid_export_snapshot.py`
- `tests/test_metrics_widget.py`
- `tests/test_payment_widget.py`
- `tests/test_project_budget_workbook.py`
- `tests/test_project_export.py`
- `tests/test_report_export.py`

### 1.4 双语导出代码路径存在并有定向测试

从代码与测试可直接确认：

- 导出语言选择器存在：
  - `costflow/app/main_window.py`
  - 关键词：`export.lang.title`, `export.lang.prompt`, `export.lang.zh_option`, `export.lang.en_option`
- 导出期间存在 UI 语言临时切换与恢复：
  - `MainWindow._v2_apply_export_ui_language`
  - `MainWindow._v2_restore_export_ui_language`
- 付款 / 指标 / 报表 / 项目层级导出路径支持显式 `language`
- 相关测试存在并通过：
  - `tests/test_export_wiring.py`
  - `tests/test_grid_export_snapshot.py`
  - `tests/test_metrics_widget.py`
  - `tests/test_payment_widget.py`
  - `tests/test_project_export.py`
  - `tests/test_report_export.py`

### 1.5 autogen 文档已可运行

已确认：

- `python scripts/gen_docs.py` 通过
- `python scripts/gen_docs.py --check` 通过

期间发现并修复了一个非业务问题：

- `costflow/app/main_window.py` 存在 UTF-8 BOM，导致 `gen_docs.py` 在 Python 3.14 下解析失败

### 1.6 当前主 grid 动态 seam 已有专门强证据

已确认以下运行时模板类系统文案不再依赖逐点手工翻译：

- `筛选范围：全部 ▾`
- `筛选范围：{count} 个项目 ▾`
- `项目信息表：共 {count} 个 Project master 项目。`
- `无流程成本：共 {count} 条。`
- `成本汇总：Project master {confirmed} 行，未确认区域 {unconfirmed} 行。`
- `合同台账：共 {count} 行。`

证据：

- `costflow/services/uitext.py` 已在 `_label()` 入口前接入 `_translate_runtime_template()`
- `tests/test_uitext_i18n.py` 对运行时状态文案和计数字样有直接回归测试
- `tests/test_i18n_surface_scan.py` 的 `main_grid_views` seam 已通过

## 1.7 当前 Feature -> proof 状态矩阵

说明：

- `current-wave proven` = 当前波次已有直接 seam / feature 测试与断言级绿灯
- `partial proof` = 已有部分直接证据，但不足以宣称该 feature 全部入口/全部 surface 收口
- `unproven` = 当前波次没有足够直接证据

| Feature id | Current evidence | Status |
| --- | --- | --- |
| `project_master` | `tests/test_i18n_surface_scan.py` now covers `main_grid_views` plus `master_toolbar_contexts` for Project Info headers and master add/delete/import/change-log toolbar chrome | `partial proof` |
| `vendor_master` | `tests/test_i18n_surface_scan.py` now covers `main_grid_views` plus `master_toolbar_contexts` for Supplier headers and master add/delete/import/change-log toolbar chrome | `partial proof` |
| `recognition` | `tests/test_mainwindow_smoke.py -k project_mapping_editor_commits_service_layer` 已覆盖项目映射编辑器的英文标题、说明、搜索框与操作按钮；其余识别/映射入口仍未单独证明 | `partial proof` |
| `source_import` | `tests/test_source_import_buttons.py` 已覆盖启动弹窗/manual-import 入口的英文按钮、tooltip、状态行；browser refresh 主体仍未单独证明 | `partial proof` |
| `split_cache` | `tests/test_toolbar_i18n.py` 已覆盖 hide/show split chrome 的英文 tooltip；其余 split-cache 对话框/提示仍未单独证明 | `partial proof` |
| `cost_summary` | `test_i18n_surface_scan.py` 覆盖 `COST_SUMMARY` 视角与 scoped entry seam；`test_mainwindow_smoke.py` 有当前波次烟测 | `partial proof` |
| `project_info` | `tests/test_i18n_surface_scan.py` covers `PROJECT_INFO` view system text plus the contextual master-data toolbar seam | `partial proof` |
| `cost_code_view` | `test_i18n_surface_scan.py` 覆盖 `COST_CODE` 视角系统文案 | `partial proof` |
| `supplier_view` | `tests/test_i18n_surface_scan.py` covers `SUPPLIER` view system text plus the contextual master-data toolbar seam | `partial proof` |
| `payment_view` | `test_payment_widget.py`、`test_export_wiring.py`、`test_grid_export_snapshot.py` 已覆盖支付视角与导出语言路径 | `current-wave proven` |
| `metrics_view` | `test_metrics_widget.py`、`test_export_wiring.py`、`test_grid_export_snapshot.py` 已覆盖指标视角与导出语言路径 | `current-wave proven` |
| `project_budget` | `test_project_budget_workbook.py`、`test_project_budget_summary_i18n.py`、`test_budget_detail_i18n.py`、`test_budget_version_history_i18n.py` 已覆盖当前波次主要显示面 | `current-wave proven` |
| `contract_ledger` | `tests/test_i18n_surface_scan.py` covers `CONTRACT_LEDGER` view system text plus the contextual master-data toolbar seam | `partial proof` |
| `off_process_cost` | `tests/test_i18n_surface_scan.py` covers `OFF_PROCESS_COST` view system text plus the contextual master-data toolbar seam | `partial proof` |
| `reports_snapshots` | `test_cost_report_controller_i18n.py`、`test_cost_report_widget_i18n.py`、`test_cost_report_html.py`、`test_cost_report_charts.py`、`test_report_export.py`、`test_report_version_dialog_i18n.py` 已形成完整当前波次证明 | `current-wave proven` |
| `permissions_accounts` | `test_account_dialogs_i18n.py`、`test_user_management_i18n.py`、`test_i18n_surface_scan.py` 中 top-bar/account seam 已覆盖主要显示面 | `partial proof` |
| `sync_conflict_audit` | `test_conflict_inbox_i18n.py`、`test_dead_queue_i18n.py`、`test_local_rescue_dialog_i18n.py`、`test_restore_dialog.py`、`test_reconcile.py` 已覆盖多类对话框 | `partial proof` |
| `download_export` | `test_export_wiring.py`、`test_project_export.py`、`test_report_export.py`、`test_grid_export_snapshot.py`、`test_excel_workbook_export.py`、`test_export_wysiwyg_fix.py` 已覆盖当前波次导出行为 | `current-wave proven` |
| `ai_document_intel` | `test_ai_gateway_admin_dialog.py`、`test_i18n_surface_scan.py` 中 `ai_dialogs` / `ai_cost_actions` seam 已覆盖 AI 设置与分析主要显示面 | `current-wave proven` |
| `translation_i18n` | `test_i18n.py`、`test_uitext_i18n.py`、`test_i18n_surface_scan.py` 已覆盖词条、运行时重译、surface seam | `current-wave proven` |

## 2. 只能判为“部分完成”而不能判为“全部完成”的事项

### 2.1 “所有用户可见系统中文都已翻成英文”

当前没有足够强的证据证明这个要求已经 **100% 完成**。

原因：

- 现有 surface scan 已经系统化，但注册的 seam 仍是“当前波次覆盖”，不是整仓所有 UI seam 的完整枚举
- 很多 dialog / widget 已经有定向测试，但没有一份“全产品所有 user-visible system text 的总清单 + 全覆盖证明”

因此当前最准确的判定是：

- **大量关键面已覆盖并经自动化验证**
- **但“全软件全部系统中文已完成英文化”尚未被严格证明**

### 2.2 “计划中的所有主入口都已完成覆盖”

当前只能证明以下大类已有覆盖：

- toolbar / sidebar / top bar / account menu
- grid context menu
- AI gateway / AI quota / AI cost analysis
- payment widget
- metrics widget
- budget workbook / budget summary / version history
- report widget / report controller / report export / report HTML / report charts
- conflict / rescue / change log / user management / restore / reconcile
- cost summary scoped entry / scoped workbench

但计划里列出的“所有主入口”仍缺少一份逐功能逐入口的最终勾选表，因此不能宣称全部完成。

换句话说：

- `Feature Map` 现在已经有了完整父表
- `i18n_surface_map.md` 现在已经有了完整子表骨架
- 但“每个 feature 下每个 surface 都已被最终证明”的证据矩阵还没有完全收口

### 2.3 Narrative docs 已完成最终人工审计

当前 `docs/DEVELOPMENT.md` 的 autogen 部分已刷新并检查通过，但 narrative 是否已按最终 delta 完全人工收口，当前没有单独完成性证明。

## 3. 当前明确未完成 / 未执行的事项

### 3.1 完整质量门未执行

以下步骤没有作为最终交付证据完成：

- `powershell -File scripts/check.ps1`

原因不是代码失败，而是：

- 用户明确要求不要继续跑完整质量门
- 本机 PowerShell 执行策略还拦过脚本运行，需要 `ExecutionPolicy Bypass`

因此这一项当前状态只能是：

- **未执行，不可宣称完成**

### 3.2 Windows/Qt 非零退出异常未根治

虽然多轮 pytest 的断言输出是绿的，但仍出现过：

- 断言全绿，进程返回非零退出码
- 具体已记录的异常退出码包括 `1` 与 `-1073741819`

这已被记录，但还没有根因修复。

## 4. 审计结论

截至当前状态，最严格、最诚实的结论是：

1. **这批 i18n / 双语导出工作已经做了大量实质性实现，并且当前纳入自动化的关键波次是绿的。**
2. **但不能宣称“除完整质量门外全部完成”。**
3. 当前更准确的状态应表述为：
   - **关键实现已完成**
   - **关键定向自动化已通过**
   - **全量完成证明不足**
   - **完整质量门未执行**

